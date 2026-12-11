from __future__ import annotations

import asyncio
import logging
import hashlib
from datetime import datetime, timedelta, timezone

from redis.exceptions import ConnectionError, TimeoutError as RedisTimeoutError
from sqlalchemy import func, select

from app.core import config as cfg
from app.core.db import SessionLocal
from app.core.redis_client import RedisLock
from app.core.worker_shutdown import (
    WorkerShutdown,
    expected_lock_disconnect,
    release_worker_lock,
    shutdown_requested,
    wait_for_completion,
)
from app.models.crypto import CryptoDepositRequest
from app.services.crypto_chain_service import CryptoChainService, CryptoScanInterrupted
from app.services.crypto_deposit_service import CryptoDepositService, OPEN_STATUSES
from app.services.crypto_destination_state import rotation_enabled
from app.services.crypto_scan_observation import record_scan_observation
from app.services.crypto_retired_destinations import retired_destinations, retired_destination
from app.services.crypto_late_transfer_review import (
    HISTORICAL_STATUSES, record_unmatched_historical_transfer,
)

log = logging.getLogger(__name__)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class CryptoDepositWorker:
    @staticmethod
    def run_once(shutdown: WorkerShutdown | None = None) -> dict[str, int]:
        stats = {"transfers": 0, "matched": 0, "credited": 0, "review": 0, "expired": 0, "late_review": 0}
        if shutdown_requested(shutdown):
            return stats
        lock = RedisLock(
            "davarna:crypto-deposit-worker",
            ttl_ms=max(30_000, int(cfg.CRYPTO_CONFIRM_INTERVAL_SEC) * 3_000),
        )
        lock_owned = False
        lock_available = True
        try:
            lock_owned = lock.acquire()
        except (ConnectionError, RedisTimeoutError) as exc:
            if expected_lock_disconnect(exc, shutdown):
                log.info("crypto worker: Redis disconnected during shutdown (lock acquisition)")
                return stats
            if type(exc) not in (ConnectionError, RedisTimeoutError):
                raise
            lock_available = False
            log.exception("crypto worker lock unavailable; relying on database idempotency")
        if lock_available and not lock_owned:
            return stats

        try:
            if shutdown_requested(shutdown):
                return stats
            return CryptoDepositWorker._process_cycle(stats, shutdown=shutdown)
        finally:
            if lock_owned:
                release_worker_lock(lock, shutdown, log, "crypto worker")

    @staticmethod
    def _process_cycle(
        stats: dict[str, int], *, shutdown: WorkerShutdown | None = None,
    ) -> dict[str, int]:
        cancellation = {"should_stop": shutdown.is_set} if shutdown is not None else {}
        for network in ("TRON", "TON"):
            if shutdown_requested(shutdown):
                return stats
            # Invoice destinations are immutable snapshots. A wallet rotation must
            # keep monitoring every outstanding invoice destination, not just env.
            destinations = CryptoDepositWorker._network_open_destinations(network)
            if not destinations:
                continue
            for address in destinations:
                if shutdown_requested(shutdown):
                    return stats
                retired = None
                if rotation_enabled():
                    with SessionLocal() as db:
                        retired = retired_destination(db, network, address)
                gaps_before = stats.get("historical_gaps", 0)
                since = (datetime.fromisoformat(retired['scan_since'].replace('Z', '+00:00')).replace(tzinfo=None)
                         if retired else CryptoDepositWorker._network_scan_since(network, destination_address=address, coverage_stats=stats))
                historical_gap = stats.get("historical_gaps", 0) > gaps_before
                try:
                    transfers = CryptoChainService.list_incoming(
                        network=network, since=since, destination_address=address,
                        **cancellation,
                        **({'until':_utcnow().replace(microsecond=0),'strict':True} if retired else {}),
                    )
                except CryptoScanInterrupted:
                    return stats
                except Exception as exc:
                    log.warning("crypto chain scan failed: network=%s address_hash=%s error_type=%s",
                                network, hashlib.sha256(address.encode()).hexdigest()[:12], type(exc).__name__)
                    CryptoDepositWorker._record_scan(network, address, since,
                        pages_complete=False, processing_complete=False,
                        historical_gap=historical_gap, transfer_count=0)
                    continue
                stats["transfers"] += len(transfers)
                processing_complete = True
                for transfer in transfers:
                    if shutdown_requested(shutdown):
                        # The next cycle must revisit this address. An incomplete
                        # set of transfers cannot advance scan coverage.
                        return stats
                    with SessionLocal() as db:
                        try:
                            if retired:
                                if record_unmatched_historical_transfer(db, transfer, retired=True):
                                    db.commit()
                                    stats['late_review'] = stats.get('late_review', 0) + 1
                                else:
                                    db.rollback()
                                continue
                            invoice = CryptoDepositService.process_transfer(db, transfer)
                            if invoice is None:
                                if record_unmatched_historical_transfer(db, transfer):
                                    db.commit()
                                    stats["late_review"] += 1
                                else:
                                    db.rollback()
                                continue
                            db.commit()
                            stats["matched"] += 1
                            if invoice.status == "CREDITED":
                                stats["credited"] += 1
                            elif invoice.status == "NEEDS_REVIEW":
                                stats["review"] += 1
                        except Exception as exc:
                            processing_complete = False
                            db.rollback()
                            log.exception(
                                "crypto transfer processing failed: network=%s tx_hash=%s error=%s",
                                transfer.network,
                                transfer.tx_hash,
                                exc,
                            )
                CryptoDepositWorker._record_scan(
                    network, address, since,
                    pages_complete=True, processing_complete=processing_complete,
                    historical_gap=historical_gap, transfer_count=len(transfers),
                )

        if shutdown_requested(shutdown):
            return stats
        with SessionLocal() as db:
            try:
                stats["expired"] = CryptoDepositService.expire_due(db)
                db.commit()
            except Exception:
                db.rollback()
                log.exception("crypto invoice expiration failed")
        return stats

    @staticmethod
    def _record_scan(
        network: str, address: str, since: datetime, *,
        pages_complete: bool, processing_complete: bool,
        historical_gap: bool, transfer_count: int,
    ) -> None:
        if not rotation_enabled():
            return
        try:
            with SessionLocal() as db:
                record_scan_observation(
                    db, network=network, address=address, since=since,
                    pages_complete=pages_complete,
                    processing_complete=processing_complete,
                    historical_gap=historical_gap,
                    transfer_count=transfer_count,
                )
                db.commit()
        except Exception:
            # Never make a monitoring failure a reason to skip processing a
            # different deposit address. Lack of an observation blocks any
            # future claim that historical coverage has been verified.
            log.exception(
                "crypto scan observation persistence failed: network=%s address_hash=%s",
                network, hashlib.sha256(address.encode()).hexdigest()[:12],
            )

    @staticmethod
    def _network_open_destinations(network: str) -> list[str]:
        """All distinct destinations with unsettled invoices for the network."""
        with SessionLocal() as db:
            watched_statuses = tuple(OPEN_STATUSES) + (
                HISTORICAL_STATUSES if rotation_enabled() else ()
            )
            rows = db.execute(
                select(CryptoDepositRequest.destination_address).where(
                    CryptoDepositRequest.network == network,
                    CryptoDepositRequest.status.in_(watched_statuses),
                ).distinct()
            ).scalars().all()
            retired = retired_destinations(db, network)
        return sorted({str(value).strip() for value in rows if str(value or "").strip()} |
                      {str(item['address']) for item in retired})

    @staticmethod
    def _network_has_open_invoices(network: str) -> bool:
        with SessionLocal() as db:
            count = db.execute(
                select(func.count(CryptoDepositRequest.id)).where(
                    CryptoDepositRequest.network == network,
                    CryptoDepositRequest.status.in_(OPEN_STATUSES),
                )
            ).scalar_one()
            return int(count or 0) > 0

    @staticmethod
    def _network_scan_since(
        network: str, *, destination_address: str | None = None,
        coverage_stats: dict[str, int] | None = None,
    ) -> datetime:
        floor = _utcnow() - timedelta(hours=int(cfg.CRYPTO_SCAN_LOOKBACK_HOURS))
        with SessionLocal() as db:
            watched_statuses = tuple(OPEN_STATUSES) + (
                HISTORICAL_STATUSES if rotation_enabled() else ()
            )
            earliest = db.execute(
                select(func.min(CryptoDepositRequest.created_at)).where(
                    CryptoDepositRequest.network == network,
                    CryptoDepositRequest.status.in_(watched_statuses),
                    *([CryptoDepositRequest.destination_address == destination_address]
                      if destination_address is not None else []),
                )
            ).scalar_one_or_none()
        if isinstance(earliest, datetime) and earliest < floor and rotation_enabled():
            # A bounded recent scan is NOT proof of historical completeness.
            # Preserve recent matching but surface the unscanned interval.
            # Never claim the old address is fully reconciled or clear the
            # rotation activation blockers from this scan.
            if coverage_stats is not None:
                coverage_stats["historical_gaps"] = coverage_stats.get("historical_gaps", 0) + 1
            log.error(
                "CRYPTO_HISTORICAL_SCAN_GAP network=%s address_hash=%s earliest_invoice=%s scan_floor=%s",
                network,
                hashlib.sha256(str(destination_address or "").encode()).hexdigest()[:12],
                earliest.isoformat(),
                floor.isoformat(),
            )
        if isinstance(earliest, datetime) and earliest > floor:
            return earliest - timedelta(minutes=2)
        return floor


async def run_crypto_worker_forever(stop_event: WorkerShutdown) -> None:
    interval = max(10, int(cfg.CRYPTO_CONFIRM_INTERVAL_SEC))
    while not stop_event.is_set():
        try:
            cycle = asyncio.create_task(asyncio.to_thread(CryptoDepositWorker.run_once, stop_event))
            stats = await wait_for_completion(cycle)
            if stats["matched"] or stats["expired"]:
                log.info("crypto worker cycle: %s", stats)
        except Exception:
            log.exception("crypto worker cycle failed")
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval)
        except asyncio.TimeoutError:
            pass
