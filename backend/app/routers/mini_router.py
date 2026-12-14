from __future__ import annotations
from app.services.crypto_address_change import proposal_key, validate_crypto_destination, same_crypto_destination
from app.services.crypto_rotation_readiness import assess_rotation
from app.services.crypto_history_review import review_destination_history
from app.services.crypto_retired_destinations import retain_retired_destination, retired_destination
from app.services.crypto_destination_state import (rotation_enabled, disposable_rotation_enabled, production_rotation_enabled, rotate_locked, lock_destination_state, seed_destination_state, state_key)
from app.services.crypto_chain_service import CryptoChainService
from app.utils.card_render import read_card_cells
from app.utils.messages import stored_rule, RULE_LINES, RULE_ERROR

import asyncio
import json
import os
import base64
import hashlib
import logging
import time
from html import escape as html_escape
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse
from urllib import error as urllib_error
from urllib import request as urllib_request
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core import config as cfg
from app.core.admin_guard import AdminIdentity, AdminScope
from app.core.config import (
    ADMIN_TG_USER_IDS,
    ADMIN_TOKEN_MAP,
    ADMIN_TOKEN_ROLE_MAP,
    DEFAULT_TG_GROUP_ID,
    DEPOSIT_ACCOUNT_NUMBER,
    DEPOSIT_BANK_NAME,
    DEPOSIT_CARD_NUMBER,
    DEPOSIT_DESTINATIONS,
    DEPOSIT_IBAN,
    DEPOSIT_OWNER_NAME,
    RECEIPTS_DIR,
    RBAC_OWNER_USER_ID,
    SUPER_ADMIN_TG_USER_IDS,
    TELEGRAM_INITDATA_HEADER,
    USER_FORUM_CHAT_ID,
    USER_TOPIC_GAME_HIGH_ID,
    USER_TOPIC_GAME_LOW_ID,
    USER_TOPIC_GAME_MEDIUM_ID,
)
from app.core.db import SessionLocal, get_db
from app.utils.numerals import clean_numeric, normalize_digits
from app.core.redis_client import get_redis
from app.core.mini_security import (
    enforce_events_rate_limit,
    enforce_write_rate_limit,
    exchange_init_data_for_session,
    get_mini_user_id,
    issue_session_token,
    verify_session_token,
)
from app.models.finance import DepositRequest, WithdrawRequest
from app.models.crypto import CryptoDepositRequest
from app.models.game import Game, GameCalledNumber, GameCard, GamePurchase
from app.services.game_autopilot_worker import GameAutopilotWorker
from app.models.game_event import GameEvent
from app.models.admin_audit import AdminAuditLog
from app.models.settings import AppSetting
from app.models.user import User
from app.models.wallet import Wallet, WalletTx
from app.models.rbac import Role, UserRole
from app.schemas.mini import (
    MiniAuthExchangeIn,
    MiniAuthExchangeOut,
    MiniBuyIn,
    MiniBuyOut,
    MiniCardOut,
    MiniDepositCreateIn,
    MiniDepositReceiptIn,
    MiniDepositDestinationListOut,
    MiniDepositDestinationOut,
    MiniDepositListOut,
    MiniDepositOut,
    MiniDashboardInsightsOut,
    MiniEventOut,
    MiniGameItemOut,
    MiniGameListOut,
    MiniGameSnapshotOut,
    MiniLatestWinOut,
    MiniNearestToWinOut,
    MiniRecentGameStatOut,
    MiniTrustStatsOut,
    MiniUserCardItemOut,
    MiniUserCardListOut,
    MiniWalletOut,
    MiniWalletTxOut,
    MiniWithdrawCreateIn,
    MiniWithdrawListOut,
    MiniWithdrawOut,
)
from app.schemas.crypto import (
    CryptoAdminRejectIn,
    CryptoDepositCreateIn,
    CryptoDepositListOut,
    CryptoDepositOut,
    CryptoOptionsOut,
    CryptoTxClaimIn,
    CryptoWalletEventIn,
    crypto_deposit_dict,
)
from app.services.finance_service import FinanceService
from app.services.game_event_service import GameEventService
from app.services.game_service import GameService
from app.services.game_auto_draw_service import AUTO_DRAW_INTERVALS, GameAutoDrawService
from app.services.game_automation_timeline import automation_timeline
from app.services.game_draw_mode_service import GameDrawModeService
from app.services.game_autopilot_config_service import GameAutopilotConfigService
from app.services.wallet_service import WalletService
from app.services import deposit_destination_admin as bankdest_admin
from app.services.admin_audit_service import AdminAuditService
from app.services.crypto_deposit_service import (
    CRYPTO_RUNTIME_SETTING_KEY,
    CryptoDepositService,
)
from app.services.crypto_qr_service import CryptoQrService
from app.services.crypto_health_service import CryptoHealthService
from app.services.crypto_preflight_service import CryptoPreflightService
from app.services.crypto_reconciliation_service import CryptoReconciliationService
from app.services.user_restriction_service import require_not_restricted, require_user_id_not_restricted
from app.routers import admin_users_router

router = APIRouter(prefix="/mini-api", tags=["mini"])
log = logging.getLogger("mini.router")

DEPOSIT_DESTINATIONS_SETTING_KEY = "deposit_destinations"
BANK_DEPOSIT_RUNTIME_SETTING_KEY = "bank_deposit_enabled"
DEPOSIT_REQUEST_DESTINATION_KEY_PREFIX = "deposit_request_destination:"
WITHDRAW_REQUEST_SOURCE_KEY_PREFIX = "withdraw_request_source:"
WITHDRAW_PAID_PROOF_KEY_PREFIX = "withdraw_paid_proof:"
GAME_LIVE_LINK_KEY_PREFIX = "game_live_link:"


def _clean_numeric(value: object) -> str:
    return clean_numeric(value)


def _default_destination_title(bank_name: str, card_number: str, idx: int) -> str:
    bn = str(bank_name or "").strip()
    card = _clean_numeric(card_number)
    tail = card[-4:] if len(card) >= 4 else str(idx + 1)
    if bn:
        return f"{bn} ({tail})"
    return f"کارت {idx + 1} ({tail})"


def _setting_get_json(db: Session, key: str) -> object | None:
    row = db.get(AppSetting, str(key))
    if not row:
        return None
    return getattr(row, "v_json", None)


def _setting_set_json(db: Session, key: str, value: object) -> None:
    row = db.get(AppSetting, str(key))
    if not row:
        row = AppSetting(k=str(key), v_json=value)
        db.add(row)
        return
    row.v_json = value
    db.add(row)


def _bank_deposit_enabled(db: Session) -> bool:
    raw = _setting_get_json(db, BANK_DEPOSIT_RUNTIME_SETTING_KEY)
    if raw is None:
        return True
    if isinstance(raw, bool):
        return bool(raw)
    if isinstance(raw, str):
        return raw.strip().lower() not in {"0", "false", "no", "off", "disabled"}
    return bool(raw)


def _normalize_destination_payload(
    payload: dict[str, object],
    *,
    idx: int,
    fallback_id: str | None = None,
) -> dict[str, object]:
    card_number = _clean_numeric(payload.get("card_number"))
    if not card_number or (not card_number.isdigit()) or len(card_number) < 16 or len(card_number) > 19:
        raise HTTPException(status_code=400, detail="شماره کارت مقصد نامعتبر است.")

    dest_id = str(payload.get("id") or "").strip()
    if not dest_id:
        dest_id = str(fallback_id or f"dst_{idx + 1}").strip()
    if len(dest_id) > 64:
        raise HTTPException(status_code=400, detail="شناسه کارت مقصد بیش از حد مجاز است.")

    title = str(payload.get("title") or "").strip()
    bank_name = str(payload.get("bank_name") or "").strip()
    if not title:
        title = _default_destination_title(bank_name=bank_name, card_number=card_number, idx=idx)

    return {
        "id": dest_id,
        "title": title,
        "account_name": str(payload.get("account_name") or "").strip(),
        "bank_name": bank_name,
        "iban": normalize_digits(payload.get("iban")).strip().upper(),
        "card_number": card_number,
        "account_number": _clean_numeric(payload.get("account_number")),
        "is_active": bool(payload.get("is_active", True)),
    }


def _normalize_destination_list(items: list[dict[str, object]]) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    used_ids: set[str] = set()
    for idx, item in enumerate(items):
        try:
            normalized = _normalize_destination_payload(item, idx=idx)
        except HTTPException:
            continue
        base_id = str(normalized["id"])
        if base_id in used_ids:
            suffix = 2
            cand = f"{base_id}_{suffix}"
            while cand in used_ids:
                suffix += 1
                cand = f"{base_id}_{suffix}"
            normalized["id"] = cand
        used_ids.add(str(normalized["id"]))
        out.append(normalized)
    return out


def _load_destinations_from_settings(db: Session) -> list[dict[str, object]]:
    raw = _setting_get_json(db, DEPOSIT_DESTINATIONS_SETTING_KEY)
    if not isinstance(raw, list):
        return []
    parsed: list[dict[str, object]] = []
    for item in raw:
        if isinstance(item, dict):
            parsed.append({str(k): v for k, v in item.items()})
    return _normalize_destination_list(parsed)


def _fallback_destinations_from_env() -> list[dict[str, object]]:
    pool = list(DEPOSIT_DESTINATIONS or [])
    if not pool:
        single = {
            "account_name": str(DEPOSIT_OWNER_NAME or "").strip(),
            "bank_name": str(DEPOSIT_BANK_NAME or "").strip(),
            "iban": str(DEPOSIT_IBAN or "").strip(),
            "card_number": str(DEPOSIT_CARD_NUMBER or "").strip(),
            "account_number": str(DEPOSIT_ACCOUNT_NUMBER or "").strip(),
        }
        if single.get("card_number"):
            pool = [single]

    out: list[dict[str, object]] = []
    for idx, item in enumerate(pool):
        raw = dict(item)
        raw.setdefault("id", f"env_{idx + 1}")
        raw.setdefault("title", _default_destination_title(str(raw.get("bank_name") or ""), str(raw.get("card_number") or ""), idx))
        raw.setdefault("is_active", True)
        try:
            out.append(_normalize_destination_payload(raw, idx=idx))
        except HTTPException:
            continue
    return out


def _deposit_destination_pool(db: Session, *, include_inactive: bool = False) -> list[dict[str, object]]:
    pool = _load_destinations_from_settings(db)
    if not pool:
        pool = _fallback_destinations_from_env()
    if include_inactive:
        return list(pool)
    return [it for it in pool if bool(it.get("is_active", True))]


def _find_destination_by_id(destinations: list[dict[str, object]], destination_id: str | None) -> dict[str, object] | None:
    needle = str(destination_id or "").strip()
    if not needle:
        return None
    for item in destinations:
        if str(item.get("id") or "").strip() == needle:
            return item
    return None


def _request_destination_setting_key(request_id: int) -> str:
    return f"{DEPOSIT_REQUEST_DESTINATION_KEY_PREFIX}{int(request_id)}"


def _withdraw_source_setting_key(request_id: int) -> str:
    return f"{WITHDRAW_REQUEST_SOURCE_KEY_PREFIX}{int(request_id)}"


def _withdraw_paid_proof_setting_key(request_id: int) -> str:
    return f"{WITHDRAW_PAID_PROOF_KEY_PREFIX}{int(request_id)}"


def _game_live_link_setting_key(game_id: int) -> str:
    return f"{GAME_LIVE_LINK_KEY_PREFIX}{int(game_id)}"


def _read_game_live_link(db: Session, *, game_id: int) -> tuple[str | None, str | None]:
    raw = _setting_get_json(db, _game_live_link_setting_key(int(game_id)))
    if not isinstance(raw, dict):
        return None, None

    url = str(raw.get("url") or "").strip()
    if not url:
        return None, None

    updated_at_raw = raw.get("updated_at")
    updated_at = str(updated_at_raw).strip() if updated_at_raw is not None else None
    if updated_at == "":
        updated_at = None
    return url, updated_at


def _save_request_destination(db: Session, *, request_id: int, destination: dict[str, object]) -> None:
    payload = {
        "destination_id": str(destination.get("id") or "").strip(),
        "snapshot": destination,
    }
    _setting_set_json(db, _request_destination_setting_key(request_id), payload)


def _read_request_destination(db: Session, *, request_id: int) -> tuple[str | None, str | None]:
    raw = _setting_get_json(db, _request_destination_setting_key(request_id))
    if not isinstance(raw, dict):
        return None, None
    destination_id = str(raw.get("destination_id") or "").strip() or None
    snap = raw.get("snapshot")
    if not isinstance(snap, dict):
        return destination_id, None
    title = str(snap.get("title") or "").strip() or None
    return destination_id, title


def _to_game_out(g: Game) -> MiniGameItemOut:
    return MiniGameItemOut(
        display_code=getattr(g, "display_code", None),
        id=int(g.id),
        tg_group_id=int(g.tg_group_id),
        tg_topic_id=int(g.tg_topic_id) if g.tg_topic_id is not None else None,
        status=str(g.status),
        card_price=int(g.card_price),
        game_level=str(g.game_level) if getattr(g, "game_level", None) else None,
        card_layout_version=int(g.card_layout_version or 1),
        game_rule=str(g.game_rule or "LEGACY"),
        execution_source=str(getattr(g, "execution_source", "ADMIN") or "ADMIN"),
        draw_mode=str(g.draw_mode) if g.draw_mode is not None else None,
        commission_rate=float(g.commission_rate or 0),
        scheduled_start_at=str(g.scheduled_start_at) if getattr(g, "scheduled_start_at", None) else None,
        sold_amount=int(g.sold_amount),
        prize_pool=int(g.prize_pool),
        col_prize_amount=int(g.col_prize_amount),
        row_prize_amount=int(g.row_prize_amount),
        created_at=str(g.created_at) if g.created_at else None,
    )


def _game_list_items(db: Session, games: list[Game]) -> list[MiniGameItemOut]:
    items = [_to_game_out(game) for game in games]
    durations = GameAutopilotWorker.countdowns_for_games(db, {
        item.id: item.game_level for item in items
        if item.status == "LOBBY" and item.execution_source == "SYSTEM"
        and item.scheduled_start_at and item.game_level
    })
    for item in items:
        if item.id in durations:
            item.countdown_enabled = True
            item.countdown_seconds = durations[item.id]
    return items


def _parse_status_filter(raw: str | None) -> list[str]:
    text = str(raw or "LOBBY|RUNNING|ENDED").strip().upper().replace(",", "|")
    allowed = {"LOBBY", "RUNNING", "ENDED"}
    out: list[str] = []
    for item in [p.strip() for p in text.split("|") if p.strip()]:
        if item not in allowed:
            raise HTTPException(status_code=400, detail=f"وضعیت نامعتبر است: {item}")
        if item not in out:
            out.append(item)
    return out or ["LOBBY", "RUNNING", "ENDED"]


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        if value is None:
            return int(default)
        if isinstance(value, bool):
            return int(value)
        if isinstance(value, (int, float)):
            return int(value)
        cleaned = str(value).strip().replace(",", "")
        if cleaned == "":
            return int(default)
        return int(float(cleaned))
    except Exception:
        return int(default)


def _dt_text(value: Any) -> str | None:
    if value is None:
        return None
    return str(value)


def _receipt_tracking(prefix: str, value: int) -> str:
    return f"DAV-{prefix}-{int(value):06d}"


def _crypto_explorer_url(network: str, tx_hash: str | None) -> str | None:
    tx = str(tx_hash or "").strip()
    if not tx:
        return None
    from urllib.parse import quote

    base = (
        cfg.CRYPTO_TRON_EXPLORER_TX_BASE
        if str(network or "").upper() == "TRON"
        else cfg.CRYPTO_TON_EXPLORER_TX_BASE
    )
    return f"{base}/{quote(tx, safe='')}"


def _mini_notification(
    *,
    key: str,
    kind: str,
    title: str,
    body: str,
    status: str,
    created_at: Any,
    severity: str = "info",
    target_view: str = "wallet",
    target_section: str | None = None,
    target_type: str | None = None,
    target_id: int | None = None,
    action: str | None = None,
    route_meta: dict[str, Any] | None = None,
    receipt_kind: str | None = None,
    receipt_id: int | None = None,
) -> dict[str, Any]:
    route = {
        "view": str(target_view),
        "section": str(target_section or ""),
        "target_type": str(target_type or ""),
        "target_id": int(target_id) if target_id is not None else None,
        "action": str(action or ""),
        "meta": route_meta if isinstance(route_meta, dict) else {},
    }
    return {
        "id": str(key),
        "kind": str(kind),
        "title": str(title),
        "body": str(body),
        "status": str(status),
        "severity": str(severity),
        "created_at": _dt_text(created_at),
        "target_view": str(target_view),
        "target_section": str(target_section or ""),
        "target_type": str(target_type or ""),
        "target_id": int(target_id) if target_id is not None else None,
        "action": str(action or ""),
        "route": route,
        "receipt_kind": receipt_kind,
        "receipt_id": int(receipt_id) if receipt_id is not None else None,
    }


def _mini_prize_card_id_from_tx(tx: WalletTx) -> int | None:
    raw = str(getattr(tx, "idempotency_key", "") or "")
    marker = ":card:"
    if marker not in raw:
        return None
    tail = raw.split(marker, 1)[1].split(":", 1)[0].strip()
    return int(tail) if tail.isdigit() else None


def _safe_user_count(values: Any) -> int:
    if not isinstance(values, list):
        return 0
    out: set[int] = set()
    for v in values:
        n = _safe_int(v, 0)
        if n > 0:
            out.add(int(n))
    return len(out)


def _numbers_from_json(raw: Any) -> list[int]:
    try:
        values = json.loads(raw) if isinstance(raw, str) else raw
        return [int(x) for x in values] if isinstance(values, list) else []
    except (TypeError, ValueError, OverflowError):
        return []

def _card_call_progress(numbers: list[int], called_set: set[int]) -> tuple[int, int, int, int]:
    """Return (valid_count, called_count, missing_count, percentage).

    Tambola V2 cards store twelve zero placeholders; only positive card numbers
    count toward progress. This also preserves legacy 20-number behavior.
    """
    valid = [int(n) for n in numbers if int(n) > 0]
    total = len(valid)
    called = sum(1 for n in valid if n in called_set)
    missing = max(0, total - called)
    percent = int(round(called * 100 / total)) if total else 0
    return total, called, missing, percent




def _winner_ids_from_payload_state(raw_state: Any, key: str) -> list[int]:
    if not isinstance(raw_state, dict):
        return []
    item = raw_state.get(key)
    if not isinstance(item, dict):
        return []
    vals = item.get("winner_user_ids")
    if isinstance(vals, list):
        return [int(x) for x in vals if str(x).strip()]
    return []


def _prize_label_for_rule(reason: str, game_rule: str = "LEGACY") -> str:
    """Label a wallet prize using the rule snapshotted on its own game."""
    reason = str(reason or "").upper()
    game_rule = str(game_rule or "UNKNOWN").upper()
    if game_rule not in {"LEGACY", "LINE", "FULL_CARD"}:
        return "جایزه با قانون نامشخص"
    if reason == "PRIZE_COL" and game_rule == "FULL_CARD":
        return "رویداد جایزه با قانون پرکردنی ناسازگار است"
    if reason == "PRIZE_COL":
        return "برد تورنا (۳ عدد از یک ردیف)" if game_rule == "LINE" else "برد ستونی(تورنا)"
    if reason == "PRIZE_ROW":
        if game_rule == "FULL_CARD":
            return "برد پرکردنی (۱۵ عدد)"
        if game_rule == "LINE":
            return "برد خطی (۵ عدد از یک ردیف)"
        return "برد سطری(تمام)"
    return "برد"


def _guess_win_pattern(
    row_winners: set[int], col_winners: set[int], game_rule: str = "LEGACY"
) -> str:
    labels = []
    if row_winners:
        labels.append(_prize_label_for_rule("PRIZE_ROW", game_rule))
    if col_winners:
        labels.append(_prize_label_for_rule("PRIZE_COL", game_rule))
    return " + ".join(labels) if labels else "نامشخص"


def _user_alias(user: User | None) -> str:
    if user is None:
        return "کاربر"
    username = str(user.username or "").strip()
    if username:
        return f"@{username}"
    first_name = str(user.first_name or "").strip()
    if first_name:
        return first_name
    return f"کاربر {int(user.tg_user_id)}"


ADMIN_ROLE_NAMES: tuple[str, ...] = ("ADMIN", "SUPER_ADMIN", "GAME_OPERATOR", "FINANCE_ADMIN")
MINI_ADMIN_ACCESS_ROLES: set[str] = {"ADMIN", "SUPER_ADMIN", "GAME_OPERATOR", "FINANCE_ADMIN"}


class MiniAdminIdentity:
    def __init__(self, *, user_id: int, tg_user_id: int | None, roles: list[str]):
        self.user_id = int(user_id)
        self.tg_user_id = int(tg_user_id) if tg_user_id is not None else None
        self.roles = sorted({str(r).upper() for r in roles if str(r).strip()})
        self.is_super_admin = "SUPER_ADMIN" in self.roles
        self.is_admin = self.is_super_admin or bool(MINI_ADMIN_ACCESS_ROLES.intersection(self.roles))
        self.scope = "SUPER_ADMIN" if self.is_super_admin else ("ADMIN" if self.is_admin else "USER")


class MiniAdminMeOut(BaseModel):
    user_id: int
    tg_user_id: int | None = None
    scope: str
    roles: list[str]
    is_admin: bool
    is_super_admin: bool
    can_manage_super_settings: bool = False


class MiniAdminActionIn(BaseModel):
    idempotency_key: str = Field(min_length=6)


class MiniAdminCallIn(BaseModel):
    number: int = Field(ge=1, le=99)
    idempotency_key: str = Field(min_length=6)


class MiniAdminDrawModeIn(BaseModel):
    draw_mode: str
    interval_seconds: int | None = Field(default=None, strict=True)


class MiniAdminAutoDrawStartIn(BaseModel):
    interval_seconds: int = Field(default=10, strict=True)


class MiniAutopilotMaintenanceIn(BaseModel):
    paused: bool = Field(strict=True)


class MiniAutopilotConfigUpdateIn(BaseModel):
    enabled: bool | None = None
    scheduler_mode: str | None = None
    start_mode: str | None = None
    draw_mode: str | None = None
    card_price: int | None = None
    commission_rate: float | None = None
    announce_before_seconds: int | None = None
    countdown_seconds: int | None = None
    repeat_interval_seconds: int | None = None
    draw_interval_seconds: int | None = Field(default=None, strict=True)
    cooldown_seconds: int | None = None
    min_unique_players: int | None = Field(default=None, strict=True)
    start_requirement: str | None = None
    min_cards_sold: int | None = Field(default=None, strict=True, ge=1, le=10000)


def _audit_auto_draw(
    db: Session,
    *,
    ident: MiniAdminIdentity,
    request: Request,
    game_id: int,
    action: str,
    state: dict,
) -> None:
    AdminAuditService.record(
        db,
        admin=_mini_to_admin_identity(ident),
        action=f"game.auto_draw.{action}",
        target_type="game",
        target_id=int(game_id),
        request=request,
        details=dict(state),
    )


class MiniAdminCreateGameIn(BaseModel):
    card_price: int = Field(gt=0, le=1_000_000_000)
    commission_rate: float = Field(default=0.10, ge=0, lt=1)
    tg_group_id: int | None = Field(default=None)
    tg_topic_id: int | None = Field(default=None)
    source_game_id: int | None = Field(default=None, gt=0)
    idempotency_key: str = Field(min_length=6)


class MiniAdminCreateTopicOut(BaseModel):
    key: str
    title: str
    topic_id: int


class MiniAdminCreateOptionsOut(BaseModel):
    group_id: int | None = None
    topics: list[MiniAdminCreateTopicOut]
    enforce_topic: bool


class MiniAdminCloseLobbyIn(BaseModel):
    cancel_reason: str = Field(min_length=3, max_length=500)
    idempotency_key: str = Field(min_length=6)


class MiniAdminLiveLinkIn(BaseModel):
    url: str = Field(min_length=8, max_length=512)


class MiniAdminDepositApproveIn(BaseModel):
    idempotency_key: str = Field(min_length=6)


class MiniAdminWithdrawApproveIn(BaseModel):
    idempotency_key: str = Field(min_length=6)


class MiniAdminDepositRejectIn(BaseModel):
    reason: str = Field(min_length=3, max_length=500)


class MiniAdminWithdrawPaidIn(BaseModel):
    paid_tracking: str = Field(min_length=2, max_length=128)


class MiniAdminWithdrawProofIn(BaseModel):
    proof_text: str | None = Field(default=None, max_length=1000)
    filename: str | None = Field(default=None, max_length=255)
    content_type: str | None = Field(default=None, max_length=100)
    data_base64: str | None = None


class MiniAdminWithdrawRejectIn(BaseModel):
    reason: str = Field(min_length=3, max_length=500)


class MiniSuperGrantIn(BaseModel):
    tg_user_id: int = Field(gt=0)
    role: Literal["ADMIN", "SUPER_ADMIN", "GAME_OPERATOR", "FINANCE_ADMIN"] = "ADMIN"


class MiniSuperRevokeIn(BaseModel):
    tg_user_id: int = Field(gt=0)
    role: Literal["ADMIN", "SUPER_ADMIN", "GAME_OPERATOR", "FINANCE_ADMIN", "ALL"] = "ALL"


class MiniSuperCryptoUpdateIn(BaseModel):
    enabled: bool


class MiniSuperBankDepositUpdateIn(BaseModel):
    enabled: bool

class MiniSuperBankDestinationIn(BaseModel):
    expected_revision: str = Field(min_length=64, max_length=64)
    title: str = Field(default="", max_length=100)
    account_name: str = Field(default="", max_length=100)
    bank_name: str = Field(default="", max_length=100)
    iban: str = Field(default="", max_length=40)
    card_number: str = Field(min_length=16, max_length=32)
    account_number: str = Field(default="", max_length=40)
    # None is accepted only for creation (which always stays inactive).
    # Updates must explicitly specify their target state.
    is_active: bool | None = None


class MiniSuperBankDestinationDeleteIn(BaseModel):
    expected_revision: str = Field(min_length=64, max_length=64)


def _normalize_live_url(raw: str) -> str:
    s = str(raw or "").strip()
    if not s:
        raise HTTPException(status_code=400, detail="live_url is required")
    if s.startswith("t.me/") or s.startswith("telegram.me/") or s.startswith("www."):
        s = f"https://{s}"
    if not (s.startswith("http://") or s.startswith("https://")):
        raise HTTPException(status_code=400, detail="invalid live_url")
    if len(s) > 512:
        raise HTTPException(status_code=400, detail="live_url is too long")
    p = urlparse(s)
    if p.scheme not in {"http", "https"} or not p.netloc:
        raise HTTPException(status_code=400, detail="invalid live_url")
    return s


def _mini_role_names_for_user(db: Session, user_id: int) -> list[str]:
    rows = db.execute(
        select(Role.name)
        .select_from(Role)
        .join(UserRole, UserRole.role_id == Role.id)
        .where(UserRole.user_id == int(user_id))
    ).scalars().all()
    return [str(r).upper() for r in rows if str(r).strip()]


def _mini_config_roles_for_user(user_id: int, tg_user_id: int | None = None) -> list[str]:
    roles: set[str] = set()
    uid = int(user_id)

    if RBAC_OWNER_USER_ID is not None and uid == int(RBAC_OWNER_USER_ID):
        roles.add("SUPER_ADMIN")
        roles.add("ADMIN")

    if tg_user_id is not None:
        tgid = int(tg_user_id)
        if tgid in (SUPER_ADMIN_TG_USER_IDS or set()):
            roles.add("SUPER_ADMIN")
            roles.add("ADMIN")
        if tgid in (ADMIN_TG_USER_IDS or set()):
            roles.add("ADMIN")

    for token, mapped_uid in (ADMIN_TOKEN_MAP or {}).items():
        try:
            mid = int(mapped_uid)
        except Exception:
            continue
        if mid != uid:
            continue
        role = str((ADMIN_TOKEN_ROLE_MAP or {}).get(str(token), "ADMIN")).strip().upper()
        if role == "SUPER_ADMIN":
            roles.add("SUPER_ADMIN")
            roles.add("ADMIN")
        else:
            roles.add("ADMIN")

    return sorted(roles)


def _mini_admin_identity_for_user(db: Session, user_id: int) -> MiniAdminIdentity:
    tg_user_id = db.execute(
        select(User.tg_user_id).where(User.id == int(user_id))
    ).scalar_one_or_none()
    roles = set(_mini_role_names_for_user(db, int(user_id)))
    roles.update(
        _mini_config_roles_for_user(
            int(user_id),
            int(tg_user_id) if tg_user_id is not None else None,
        )
    )
    identity = MiniAdminIdentity(
        user_id=int(user_id),
        tg_user_id=int(tg_user_id) if tg_user_id is not None else None,
        roles=sorted(roles),
    )
    if not identity.is_admin:
        raise HTTPException(status_code=403, detail="دسترسی مجاز نیست.")
    return identity


def get_mini_admin_identity(
    user_id: int = Depends(get_mini_user_id),
    db: Session = Depends(get_db),
) -> MiniAdminIdentity:
    return _mini_admin_identity_for_user(db, int(user_id))


def get_mini_super_admin_identity(
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
) -> MiniAdminIdentity:
    if not ident.is_super_admin:
        raise HTTPException(status_code=403, detail="برای این عملیات دسترسی سوپرادمین لازم است.")
    if RBAC_OWNER_USER_ID is not None and int(ident.user_id) != int(RBAC_OWNER_USER_ID):
        raise HTTPException(status_code=403, detail="این عملیات فقط برای مالک اصلی سوپرادمین مجاز است.")
    return ident


def _mini_to_admin_identity(ident: MiniAdminIdentity) -> AdminIdentity:
    scope = AdminScope.SUPER_ADMIN if bool(ident.is_super_admin) else AdminScope.ADMIN
    return AdminIdentity(scope=scope, token="MINI", user_id=int(ident.user_id), roles=set(ident.roles))


def _mini_has_role(ident: MiniAdminIdentity, *roles: str) -> bool:
    wanted = {str(role).strip().upper() for role in roles if str(role).strip()}
    if not wanted:
        return True
    if ident.is_super_admin or "SUPER_ADMIN" in ident.roles:
        return True
    if "ADMIN" in ident.roles and "ADMIN" in wanted:
        return True
    return bool(set(ident.roles).intersection(wanted))


def _mini_require_game_role(ident: MiniAdminIdentity) -> None:
    if _mini_has_role(ident, "ADMIN", "SUPER_ADMIN", "GAME_OPERATOR"):
        return
    raise HTTPException(status_code=403, detail="برای این عملیات دسترسی اپراتور بازی لازم است.")


def _mini_require_finance_role(ident: MiniAdminIdentity) -> None:
    if _mini_has_role(ident, "ADMIN", "SUPER_ADMIN", "FINANCE_ADMIN"):
        return
    raise HTTPException(status_code=403, detail="finance برای این بخش دسترسی ادمین لازم است.")


def _mini_require_user_role(ident: MiniAdminIdentity) -> None:
    if _mini_has_role(ident, "ADMIN", "SUPER_ADMIN"):
        return
    raise HTTPException(status_code=403, detail="user برای این بخش دسترسی ادمین لازم است.")


def _mini_require_finance_or_game_role(ident: MiniAdminIdentity) -> None:
    if _mini_has_role(ident, "ADMIN", "SUPER_ADMIN", "FINANCE_ADMIN", "GAME_OPERATOR"):
        return
    raise HTTPException(status_code=403, detail="برای این بخش دسترسی ادمین لازم است.")


@router.get("/admin/autopilot/readiness")
def mini_admin_autopilot_readiness(
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
    db: Session = Depends(get_db),
):
    """Read-only snapshot; NEVER advances the scheduler or starts a round."""
    _mini_require_game_role(ident)
    group_id = cfg.USER_FORUM_CHAT_ID or cfg.DEFAULT_TG_GROUP_ID
    system_user_id = cfg.GAME_AUTOPILOT_SYSTEM_USER_ID
    system_user_ok = bool(system_user_id is not None and db.get(User, int(system_user_id)))
    maintenance_paused = GameAutopilotConfigService.maintenance_paused(db)
    levels = []
    for config in GameAutopilotConfigService.list(db):
        level = str(config.level).upper()
        topic_id = GameAutopilotConfigService.topic_id_for_level(level)
        conditions = {
            "level_enabled": bool(int(config.enabled or 0)),
            "runtime_enabled": bool(cfg.GAME_AUTOPILOT_RUNTIME_ENABLED),
            "maintenance_clear": not maintenance_paused,
            "auto_draw_worker": bool(cfg.GAME_AUTO_DRAW_ENABLED),
            "group_configured": group_id is not None,
            "topic_configured": topic_id is not None,
            "system_user_valid": system_user_ok,
            "card_price_valid": config.card_price is not None and int(config.card_price) >= 1000,
            "scheduler_auto": str(config.scheduler_mode).upper() == "AUTO",
            "start_auto": str(config.start_mode).upper() == "AUTO",
            "draw_auto": str(config.draw_mode).upper() == "AUTO",
        }
        active = None
        if group_id is not None and topic_id is not None:
            active = db.execute(
                select(Game).where(
                    Game.tg_group_id == int(group_id),
                    Game.status.in_(("LOBBY", "RUNNING")),
                    or_(Game.game_level == level,
                        and_(Game.game_level.is_(None), Game.tg_topic_id == int(topic_id))),
                ).order_by(Game.id.desc()).limit(1)
            ).scalar_one_or_none()
        levels.append({
            "level": level,
            "ready_to_generate": all(conditions.values()) and active is None,
            "existing_system_game": bool(
                active and str(active.execution_source or "ADMIN").upper() == "SYSTEM"
            ),
            "checks": conditions,
            "active_game_id": int(active.id) if active else None,
            "active_game_status": str(active.status) if active else None,
            "active_execution_source": str(active.execution_source or "ADMIN") if active else None,
            "blocked_by_manual_game": bool(active and str(active.execution_source or "ADMIN").upper() != "SYSTEM"),
        })
    return {"server_now": datetime.now(timezone.utc).isoformat(), "levels": levels,
            "maintenance_paused": maintenance_paused, "this_endpoint_starts_games": False}


@router.get("/admin/autopilot/runtime")
def mini_admin_autopilot_runtime(
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
    db: Session = Depends(get_db),
):
    _mini_require_game_role(ident)
    return {
        "runtime_enabled": bool(cfg.GAME_AUTOPILOT_RUNTIME_ENABLED),
        "auto_draw_enabled": bool(cfg.GAME_AUTO_DRAW_ENABLED),
        "maintenance_paused": GameAutopilotConfigService.maintenance_paused(db),
        "can_manage_maintenance": bool(ident.is_super_admin),
    }


@router.put("/admin/autopilot/maintenance")
def mini_admin_set_autopilot_maintenance(
    payload: MiniAutopilotMaintenanceIn,
    request: Request,
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
    db: Session = Depends(get_db),
):
    if not ident.is_super_admin:
        raise HTTPException(status_code=403, detail="super admin required")
    result = GameAutopilotConfigService.set_maintenance(db, paused=payload.paused)
    AdminAuditService.record(
        db,
        admin=_mini_to_admin_identity(ident),
        action="autopilot.maintenance.update",
        target_type="autopilot",
        target_id=None,
        request=request,
        details=result,
    )
    db.commit()
    return {"ok": True, **result}


@router.get("/admin/autopilot/config")
def mini_admin_autopilot_config(
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
    db: Session = Depends(get_db),
):
    _mini_require_game_role(ident)
    items = [
        GameAutopilotConfigService.serialize(row)
        for row in GameAutopilotConfigService.list(db)
    ]
    return {
        "items": items,
        "can_edit_commission": bool(ident.is_super_admin),
    }


@router.put("/admin/autopilot/config/{level}")
def mini_admin_update_autopilot_config(
    level: str,
    payload: MiniAutopilotConfigUpdateIn,
    request: Request,
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
    db: Session = Depends(get_db),
):
    _mini_require_game_role(ident)
    values = payload.model_dump(exclude_unset=True)
    before, after = GameAutopilotConfigService.update(
        db,
        level=level,
        values=values,
        updated_by=int(ident.user_id),
        allow_commission_change=bool(ident.is_super_admin),
    )
    changed = {
        key: {"before": before.get(key), "after": after.get(key)}
        for key in after.keys()
        if before.get(key) != after.get(key)
    }
    AdminAuditService.record(
        db,
        admin=_mini_to_admin_identity(ident),
        action="autopilot.config.update",
        target_type="game_level",
        target_id=None,
        request=request,
        details={
            "level": str(after.get("level") or level).upper(),
            "changed": changed,
            "commission_changed": "commission_rate" in changed,
        },
    )
    db.commit()
    return {"ok": True, "item": after}


def _mini_get_game_or_404(db: Session, game_id: int) -> Game:
    game = db.execute(select(Game).where(Game.id == int(game_id))).scalar_one_or_none()
    if not game:
        raise HTTPException(status_code=404, detail="game not found")
    return game


def _mini_require_game_manage_access(db: Session, game_id: int, ident: MiniAdminIdentity) -> Game:
    _mini_require_game_role(ident)
    game = _mini_get_game_or_404(db, int(game_id))
    if ident.is_super_admin:
        return game
    if int(game.admin_user_id) != int(ident.user_id):
        raise HTTPException(status_code=403, detail="فقط ادمین همین بازی می‌تواند این بازی را مدیریت کند.")
    return game


def _mini_default_group_id() -> int | None:
    if USER_FORUM_CHAT_ID is not None:
        return int(USER_FORUM_CHAT_ID)
    if DEFAULT_TG_GROUP_ID is not None:
        return int(DEFAULT_TG_GROUP_ID)
    return None


def _mini_configured_game_topics() -> list[tuple[str, str, int]]:
    raw: list[tuple[str, str, int | None]] = [
        ("game_low", "🎯 بازی ۱ (مبلغ پایین)", USER_TOPIC_GAME_LOW_ID),
        ("game_medium", "🎯 بازی ۲ (مبلغ متوسط)", USER_TOPIC_GAME_MEDIUM_ID),
        ("game_high", "🎯 بازی ۳ (مبلغ بالا)", USER_TOPIC_GAME_HIGH_ID),
    ]
    out: list[tuple[str, str, int]] = []
    seen: set[int] = set()
    for key, title, topic_id in raw:
        if topic_id is None:
            continue
        tid = int(topic_id)
        if tid <= 0 or tid in seen:
            continue
        seen.add(tid)
        out.append((key, title, tid))
    return out


def _mini_game_topic_title(topic_id: int | None) -> str:
    if topic_id is None:
        return "دسته عمومی"
    tid = int(topic_id)
    for _key, title, configured_topic_id in _mini_configured_game_topics():
        if int(configured_topic_id) == tid:
            return str(title)
    return f"تاپیک {tid}"


def _mini_parse_optional_topic_id(raw: str | None) -> int | None:
    text = str(raw or "").strip()
    if not text:
        return None
    if text.startswith("+"):
        text = text[1:]
    if not text.isdigit():
        return None
    value = int(text)
    if value <= 0:
        return None
    return value


def _mini_send_topic_message(
    *,
    chat_id: int,
    topic_id: int | None,
    text: str,
    parse_mode: str = "HTML",
    reply_markup: dict[str, Any] | None = None,
) -> bool:
    bot_token = str(os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    if not bot_token:
        return False
    if int(chat_id) == 0:
        return False

    payload: dict[str, Any] = {
        "chat_id": int(chat_id),
        "text": str(text),
        "parse_mode": str(parse_mode),
        "disable_web_page_preview": True,
        "disable_notification": False,
    }
    if topic_id is not None and int(topic_id) > 0:
        payload["message_thread_id"] = int(topic_id)
    if reply_markup:
        payload["reply_markup"] = reply_markup

    req = urllib_request.Request(
        url=f"https://api.telegram.org/bot{bot_token}/sendMessage",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib_request.urlopen(req, timeout=10) as resp:
            body_raw = resp.read().decode("utf-8", errors="replace")
        body = json.loads(body_raw)
        return bool(body.get("ok", False))
    except (urllib_error.HTTPError, urllib_error.URLError, TimeoutError, json.JSONDecodeError):
        return False
    except Exception:
        return False


def _mini_parse_env_int(name: str) -> int | None:
    raw = str(os.getenv(name) or "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def _mini_fmt_toman(amount: object) -> str:
    try:
        return f"{int(amount or 0):,} تومان"
    except Exception:
        return "0 تومان"


def _mini_user_title(user: User | None, *, user_id: int) -> str:
    if user is None:
        return f"کاربر #{int(user_id)}"
    username = str(getattr(user, "username", "") or "").strip()
    tg_user_id = getattr(user, "tg_user_id", None)
    if username:
        return f"@{html_escape(username)}"
    if tg_user_id is not None:
        return f"TG <code>{int(tg_user_id)}</code>"
    return f"کاربر #{int(user_id)}"


def _mini_mask_card(value: object) -> str:
    raw = _clean_numeric(value)
    return html_escape(raw or "-")


def _mini_admin_deposit_keyboard(*, deposit_id: int, tg_user_id: int | None) -> dict[str, Any]:
    uid = int(tg_user_id or 0)
    buttons = [
        [
            {"text": "👁 مشاهده درخواست", "callback_data": f"admin:deposits:view:{int(deposit_id)}:0"},
            {"text": "🧾 مشاهده رسید", "callback_data": f"admin:deposit:receipt:{int(deposit_id)}"},
        ],
        [
            {"text": "✅ تایید واریز", "callback_data": f"admin:deposit:approve:{int(deposit_id)}:o:0"},
            {"text": "❌ رد واریز", "callback_data": f"admin:deposit:reject:{int(deposit_id)}:o:0"},
        ],
    ]
    if uid > 0:
        buttons.insert(
            1,
            [
                {"text": "👤 مشاهده پروفایل کاربر", "callback_data": f"admin:users:profile:{uid}"},
                {"text": "🔄 تازه‌سازی موجودی", "callback_data": f"admin:deposit:live:{int(deposit_id)}:{uid}"},
            ],
        )
    return {"inline_keyboard": buttons}


def _mini_admin_withdraw_keyboard(*, withdraw_id: int, tg_user_id: int | None) -> dict[str, Any]:
    uid = int(tg_user_id or 0)
    buttons = [
        [{"text": "👁 مشاهده برداشت", "callback_data": f"admin:withdraws:view:{int(withdraw_id)}:PENDING:0"}],
        [
            {"text": "✅ تایید برداشت", "callback_data": f"admin:withdraw:approve:{int(withdraw_id)}:PENDING:0"},
            {"text": "❌ رد برداشت", "callback_data": f"admin:withdraw:reject:{int(withdraw_id)}:PENDING:0"},
        ],
    ]
    if uid > 0:
        buttons.insert(
            1,
            [
                {"text": "👤 مشاهده پروفایل کاربر", "callback_data": f"admin:users:profile:{uid}"},
                {"text": "🔄 تازه‌سازی موجودی", "callback_data": f"admin:withdraw:live:{int(withdraw_id)}:{uid}"},
            ],
        )
    return {"inline_keyboard": buttons}


def _mini_send_admin_topic_notice(*, topic_env: str, text: str, reply_markup: dict[str, Any] | None = None) -> bool:
    chat_id = _mini_parse_env_int("ADMIN_FORUM_CHAT_ID")
    topic_id = _mini_parse_env_int(topic_env)
    if chat_id is None:
        log.warning("mini admin topic notice skipped: missing ADMIN_FORUM_CHAT_ID")
        return False
    if topic_id is None:
        log.warning("mini admin topic notice fallback: missing %s; sending to ADMIN_FORUM_CHAT_ID", topic_env)

    sent = _mini_send_topic_message(
        chat_id=int(chat_id),
        topic_id=int(topic_id) if topic_id is not None else None,
        text=str(text),
        parse_mode="HTML",
        reply_markup=reply_markup,
    )
    if not sent:
        log.warning("mini admin topic notice failed: topic_env=%s chat_id=%s topic_id=%s", topic_env, chat_id, topic_id)
    return bool(sent)


def _mini_notify_admin_deposit_pending(*, db: Session, dr: DepositRequest) -> bool:
    user = db.get(User, int(dr.user_id))
    destination_id, destination_title = _read_request_destination(db, request_id=int(dr.id))
    dest_line = html_escape(str(destination_title or destination_id or "-"))
    tg_user_id = int(getattr(user, "tg_user_id", 0) or 0) if user is not None else 0

    text = (
        "📥 <b>درخواست واریز جدید از Mini App</b>\n"
        "#واریز #مینی_اپ #درخواست_جدید\n"
        f"🧾 شماره درخواست: <b>{int(dr.id)}</b>\n"
        f"👤 کاربر: {_mini_user_title(user, user_id=int(dr.user_id))}\n"
        f"💵 مبلغ: <b>{_mini_fmt_toman(dr.amount)}</b>\n"
        f"🏦 مقصد: <b>{dest_line}</b>\n"
        f"📎 رسید: <b>{'آپلود شده' if bool(dr.receipt_path or dr.receipt_file_id) else 'ندارد'}</b>\n"
        f"📌 وضعیت: <b>{html_escape(str(dr.status))}</b>\n\n"
        "دکمه‌های زیر مخصوص همین درخواست هستند."
    )
    return _mini_send_admin_topic_notice(
        topic_env="ADMIN_TOPIC_DEPOSIT_ID",
        text=text,
        reply_markup=_mini_admin_deposit_keyboard(deposit_id=int(dr.id), tg_user_id=tg_user_id),
    )


def _mini_notify_admin_withdraw_pending(*, db: Session, wr: WithdrawRequest) -> bool:
    user = db.get(User, int(wr.user_id))
    tg_user_id = int(getattr(user, "tg_user_id", 0) or 0) if user is not None else 0
    wallet_balance_raw = db.execute(
        select(Wallet.balance).where(Wallet.user_id == int(wr.user_id))
    ).scalar_one_or_none()
    wallet_balance = int(wallet_balance_raw or 0)

    text = (
        "📤 <b>درخواست برداشت جدید از Mini App</b>\n"
        "#برداشت #مینی_اپ #درخواست_جدید\n"
        f"🧾 شماره برداشت: <b>{int(wr.id)}</b>\n"
        f"👤 کاربر: {_mini_user_title(user, user_id=int(wr.user_id))}\n"
        f"💵 مبلغ: <b>{_mini_fmt_toman(wr.amount)}</b>\n"
        f"👛 موجودی کیف پول: <b>{_mini_fmt_toman(wallet_balance)}</b>\n"
        f"👥 نام صاحب حساب: <b>{html_escape(str(wr.full_name or '-'))}</b>\n"
        f"💳 کارت: <code>{_mini_mask_card(wr.card_number)}</code>\n"
        f"🏦 شبا: <code>{html_escape(str(wr.iban or '-'))}</code>\n"
        f"📌 وضعیت: <b>{html_escape(str(wr.status))}</b>\n\n"
        "دکمه‌های زیر مخصوص همین درخواست هستند."
    )
    return _mini_send_admin_topic_notice(
        topic_env="ADMIN_TOPIC_WITHDRAW_ID",
        text=text,
        reply_markup=_mini_admin_withdraw_keyboard(withdraw_id=int(wr.id), tg_user_id=tg_user_id),
    )


def _mini_game_rule_announcement_line(rule: str | None, layout: int | None = None) -> str:
    return RULE_LINES.get(stored_rule(rule, layout), "⚠️ " + RULE_ERROR + "\n")


def _mini_send_game_created_notice(*, game: Game) -> bool:
    """Single compact user announcement; never duplicate into the game thread."""
    group_id = int(getattr(game, "tg_group_id", 0) or 0)
    if group_id == 0:
        return False

    game_topic_id = int(game.tg_topic_id) if getattr(game, "tg_topic_id", None) is not None else None
    game_topic_title = _mini_game_topic_title(game_topic_id)
    text = (
        f"🎮 <b>بازی #{getattr(game, 'display_code', None) or int(game.id)} | خرید کارت باز است</b>\n"
        f"🎯 {html_escape(game_topic_title)}\n"
        f"💳 قیمت هر کارت: <b>{int(game.card_price):,} تومان</b>\n"
        f"{_mini_game_rule_announcement_line(getattr(game, 'game_rule', None), getattr(game, 'card_layout_version', None))}"
        "👥 شروع بازی منوط به حضور دست‌کم ۲ بازیکن متمایز است.\n"
        "⏳ شروع واقعی جداگانه اعلام می‌شود.\n"
        "🛒 برای خرید، ربات را خصوصی باز کنید."
    )
    # Announcements have exactly one owner. Fall back to its actual game
    # topic only when the announcement thread has not been configured.
    announce_id = _mini_parse_optional_topic_id(os.getenv("USER_TOPIC_ANNOUNCE_ID"))
    destination_id = announce_id if announce_id is not None else game_topic_id

    # A topic deep link can be built only for normal private supergroups.
    topic_url = None
    group_raw = str(group_id)
    if (
        game_topic_id is not None
        and game_topic_id > 0
        and group_raw.startswith("-100")
        and group_raw[4:].isdigit()
    ):
        topic_url = f"https://t.me/c/{group_raw[4:]}/{game_topic_id}"
    markup = (
        {"inline_keyboard": [[{"text": "🎮 رفتن به تاپیک بازی", "url": topic_url}]]}
        if topic_url else None
    )

    sent = _mini_send_topic_message(
        chat_id=group_id,
        topic_id=destination_id,
        text=text,
        reply_markup=markup,
    )
    if not sent:
        log.warning(
            "mini game created announcement failed: game_id=%s group_id=%s topic_id=%s",
            int(game.id), group_id, destination_id,
        )
    return bool(sent)


def _mini_latest_lobby_closed_payload(db: Session, *, game_id: int) -> dict[str, Any]:
    ev = (
        db.execute(
            select(GameEvent)
            .where(
                GameEvent.game_id == int(game_id),
                GameEvent.kind == "GAME_LOBBY_CLOSED",
            )
            .order_by(GameEvent.id.desc())
            .limit(1)
        )
        .scalars()
        .first()
    )
    if ev is None or not isinstance(ev.payload_json, dict):
        return {}
    payload = dict(ev.payload_json)
    return payload if isinstance(payload, dict) else {}


def _mini_notify_lobby_cancel_refunds(
    db: Session,
    *,
    game_id: int,
    cancel_reason: str,
) -> dict[str, int]:
    marker_key = f"mini_lobby_refund_notice_sent:{int(game_id)}"
    marker = _setting_get_json(db, marker_key)
    if isinstance(marker, dict) and bool(marker.get("sent")):
        return {
            "notified_ok": int(marker.get("notified_ok", 0) or 0),
            "notify_failed": int(marker.get("notify_failed", 0) or 0),
            "no_tg_count": int(marker.get("no_tg_count", 0) or 0),
            "refund_total": int(marker.get("refund_total", 0) or 0),
            "refund_users_count": int(marker.get("refund_users_count", 0) or 0),
        }

    payload = _mini_latest_lobby_closed_payload(db, game_id=int(game_id))
    refunds_raw = payload.get("refunds")
    refunds = refunds_raw if isinstance(refunds_raw, list) else []

    reason_text = str(payload.get("cancel_reason") or "").strip() or str(cancel_reason or "").strip()
    reason_html = html_escape(reason_text) if reason_text else "بدون توضیح"

    notified_ok = 0
    notify_failed = 0
    no_tg_count = 0
    refund_total = 0
    refund_users_count = 0

    for item in refunds:
        if not isinstance(item, dict):
            continue
        amount = int(item.get("amount") or 0)
        purchase_count = int(item.get("purchase_count") or 0)
        if amount <= 0 and purchase_count <= 0:
            continue

        refund_users_count += 1
        refund_total += max(0, int(amount))

        tg_user_id = int(item.get("tg_user_id") or 0)
        if tg_user_id <= 0:
            no_tg_count += 1
            continue

        text = (
            "🟦 <b>دبرنای طوفان | کنسل بازی</b>\n\n"
            f"🎮 بازی: <b>#{int(game_id)}</b>\n"
            f"📝 علت کنسل: <b>{reason_html}</b>\n"
            f"🃏 تعداد کارت شما: <b>{int(purchase_count)}</b>\n"
            f"💰 مبلغ برگشتی به کیف پول: <b>{int(amount):,}</b> تومان\n\n"
            "✅ مبلغ به کیف پول شما برگشت داده شد."
        )

        delivered = False
        for _ in range(3):
            if _mini_send_topic_message(chat_id=int(tg_user_id), topic_id=None, text=text):
                delivered = True
                break

        if delivered:
            notified_ok += 1
        else:
            notify_failed += 1

    _setting_set_json(
        db,
        marker_key,
        {
            "sent": True,
            "sent_at": datetime.utcnow().isoformat(timespec="seconds"),
            "notified_ok": int(notified_ok),
            "notify_failed": int(notify_failed),
            "no_tg_count": int(no_tg_count),
            "refund_total": int(refund_total),
            "refund_users_count": int(refund_users_count),
        },
    )

    return {
        "notified_ok": int(notified_ok),
        "notify_failed": int(notify_failed),
        "no_tg_count": int(no_tg_count),
        "refund_total": int(refund_total),
        "refund_users_count": int(refund_users_count),
    }


def _mini_mark_created_event_notice_sent(db: Session, *, game_id: int, sent: bool) -> None:
    if not sent:
        return
    ev = (
        db.execute(
            select(GameEvent)
            .where(
                GameEvent.game_id == int(game_id),
                GameEvent.kind == "GAME_CREATED",
            )
            .order_by(GameEvent.id.desc())
            .limit(1)
        )
        .scalars()
        .first()
    )
    if ev is None:
        return

    payload = ev.payload_json if isinstance(ev.payload_json, dict) else {}
    payload = dict(payload)
    payload["mini_created_notice_sent"] = True
    payload["mini_created_notice_source"] = "mini_api"
    ev.payload_json = payload
    db.add(ev)


def _mini_find_active_game(
    db: Session,
    *,
    tg_group_id: int,
    tg_topic_id: int | None,
) -> Game | None:
    q = (
        select(Game)
        .where(
            Game.tg_group_id == int(tg_group_id),
            Game.status.in_(["LOBBY", "RUNNING"]),
        )
        .order_by(Game.id.desc())
        .limit(1)
    )
    if tg_topic_id is None:
        q = q.where(Game.tg_topic_id.is_(None))
    else:
        q = q.where(Game.tg_topic_id == int(tg_topic_id))
    return db.execute(q).scalar_one_or_none()


def _mini_role_id_map(db: Session) -> dict[str, int]:
    rows = db.execute(
        select(Role.name, Role.id).where(Role.name.in_(ADMIN_ROLE_NAMES))
    ).all()
    out = {str(name): int(role_id) for name, role_id in rows}
    for needed in ADMIN_ROLE_NAMES:
        if needed not in out:
            role = Role(name=needed)
            db.add(role)
            db.flush()
            out[needed] = int(role.id)
    return out


def _mini_super_admin_count(db: Session, role_ids: dict[str, int]) -> int:
    rows = db.execute(
        select(UserRole.user_id).where(UserRole.role_id == int(role_ids["SUPER_ADMIN"]))
    ).scalars().all()
    return len({int(uid) for uid in rows})


def _mini_get_or_create_user_by_tg(db: Session, tg_user_id: int) -> User:
    user = db.execute(
        select(User).where(User.tg_user_id == int(tg_user_id))
    ).scalar_one_or_none()
    if user:
        return user
    user = User(tg_user_id=int(tg_user_id))
    db.add(user)
    db.flush()
    return user


def _mini_admin_account_items(db: Session) -> list[dict[str, Any]]:
    rows = db.execute(
        select(
            User.id,
            User.tg_user_id,
            User.username,
            User.first_name,
            User.last_name,
            Role.name,
        )
        .select_from(User)
        .join(UserRole, UserRole.user_id == User.id)
        .join(Role, Role.id == UserRole.role_id)
        .where(Role.name.in_(ADMIN_ROLE_NAMES))
        .order_by(User.id.asc(), Role.name.asc())
    ).all()
    grouped: dict[int, dict[str, Any]] = {}
    for user_id, tg_user_id, username, first_name, last_name, role_name in rows:
        uid = int(user_id)
        rec = grouped.get(uid)
        if rec is None:
            rec = {
                "user_id": uid,
                "tg_user_id": int(tg_user_id) if tg_user_id is not None else None,
                "username": username,
                "first_name": first_name,
                "last_name": last_name,
                "roles": set(),
            }
            grouped[uid] = rec
        rec["roles"].add(str(role_name))

    items = []
    for rec in grouped.values():
        items.append(
            {
                "user_id": int(rec["user_id"]),
                "tg_user_id": int(rec["tg_user_id"]) if rec["tg_user_id"] is not None else None,
                "username": rec["username"],
                "first_name": rec["first_name"],
                "last_name": rec["last_name"],
                "roles": sorted(rec["roles"]),
            }
        )
    return items


@router.post("/auth/exchange", response_model=MiniAuthExchangeOut)
def exchange_auth(
    payload: MiniAuthExchangeIn,
    db: Session = Depends(get_db),
    x_tg_init_data: str | None = Header(default=None, alias=TELEGRAM_INITDATA_HEADER),
):
    init_data = str(payload.init_data or x_tg_init_data or "").strip()
    result = exchange_init_data_for_session(init_data, db)
    db.commit()
    return MiniAuthExchangeOut(**result)


@router.post("/auth/refresh", response_model=MiniAuthExchangeOut)
def refresh_auth(user_id: int = Depends(get_mini_user_id)):
    token, exp = issue_session_token(int(user_id))
    return MiniAuthExchangeOut(
        access_token=token,
        token_type="Bearer",
        expires_at=int(exp),
        expires_in=max(0, int(exp - int(time.time()))),
        user_id=int(user_id),
    )


@router.get("/games", response_model=MiniGameListOut)
def list_games(
    status: str | None = Query(default="LOBBY|RUNNING"),
    tg_group_id: int | None = Query(default=None),
    limit: int = Query(default=30, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    user_id: int = Depends(get_mini_user_id),
    db: Session = Depends(get_db),
):
    require_user_id_not_restricted(db, int(user_id), "ACTIVE_GAMES")
    statuses = _parse_status_filter(status)
    where = [Game.status.in_(statuses)]
    if tg_group_id is not None:
        where.append(Game.tg_group_id == int(tg_group_id))

    total = db.execute(
        select(func.count()).select_from(Game).where(*where)
    ).scalar_one()

    rows = (
        db.execute(
            select(Game)
            .where(*where)
            .order_by(Game.id.desc())
            .limit(int(limit))
            .offset(int(offset))
        )
        .scalars()
        .all()
    )
    items = _game_list_items(db, rows)
    return MiniGameListOut(
        total=int(total or 0), limit=int(limit), offset=int(offset), items=items,
        server_time_utc=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        automation=automation_timeline(db),
    )


@router.get("/automation/timeline")
def mini_automation_timeline(user_id: int = Depends(get_mini_user_id), db: Session = Depends(get_db)):
    require_user_id_not_restricted(db, int(user_id), "ACTIVE_GAMES")
    return {"automation":automation_timeline(db),"server_time_utc":datetime.now(timezone.utc).isoformat()}


@router.get("/dashboard/insights", response_model=MiniDashboardInsightsOut)
def dashboard_insights(
    user_id: int = Depends(get_mini_user_id),
    db: Session = Depends(get_db),
):
    now_local = datetime.now()
    day_start = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
    win_recent_since = now_local - timedelta(hours=24)

    hot_threshold_cards = 10

    active_hot = (
        db.execute(
            select(Game)
            .where(Game.status.in_(["LOBBY", "RUNNING"]))
            .order_by(Game.sold_amount.desc(), Game.id.desc())
            .limit(1)
        )
        .scalars()
        .first()
    )

    hot_game_id: int | None = None
    if active_hot and int(active_hot.card_price or 0) > 0:
        sold_cards = int(active_hot.sold_amount) // int(active_hot.card_price)
        if sold_cards >= int(hot_threshold_cards):
            hot_game_id = int(active_hot.id)

    recent_rows = (
        db.execute(
            select(Game)
            .where(Game.status.in_(["RUNNING", "ENDED"]))
            .order_by(Game.id.desc())
            .limit(5)
        )
        .scalars()
        .all()
    )

    recent_games: list[MiniRecentGameStatOut] = []
    for g in recent_rows:
        payout_state = g.payout_state_json if isinstance(g.payout_state_json, dict) else {}
        row_winner_ids = set(_winner_ids_from_payload_state(payout_state, "row"))
        col_winner_ids = set(_winner_ids_from_payload_state(payout_state, "col"))
        all_winners = set(row_winner_ids)
        all_winners.update(col_winner_ids)

        row_info = payout_state.get("row", {}) if isinstance(payout_state.get("row"), dict) else {}
        col_info = payout_state.get("col", {}) if isinstance(payout_state.get("col"), dict) else {}

        row_prize_total = int(getattr(g, "row_prize_amount", 0) or 0)
        col_prize_total = int(getattr(g, "col_prize_amount", 0) or 0)
        row_payout_total = int(_safe_int(row_info.get("amount_total", 0), 0))
        col_payout_total = int(_safe_int(col_info.get("amount_total", 0), 0))
        if row_prize_total <= 0 and row_payout_total > 0:
            row_prize_total = row_payout_total
        if col_prize_total <= 0 and col_payout_total > 0:
            col_prize_total = col_payout_total

        card_count = int(
            db.execute(
                select(func.count(GameCard.id)).where(GameCard.game_id == int(g.id))
            ).scalar_one()
            or 0
        )
        buy_tx_total = int(
            db.execute(
                select(func.coalesce(func.sum(WalletTx.amount), 0)).where(
                    WalletTx.direction == "DEBIT",
                    WalletTx.reason == "BUY_CARDS",
                    WalletTx.ref_type == "GAME",
                    WalletTx.ref_id == int(g.id),
                )
            ).scalar_one()
            or 0
        )

        sold_cards = int(card_count)
        if sold_cards <= 0 and int(g.card_price or 0) > 0:
            sold_cards = int(g.sold_amount) // int(g.card_price)

        sold_amount = int(g.sold_amount or 0)
        if sold_amount <= 0 and buy_tx_total > 0:
            sold_amount = int(buy_tx_total)

        commission_rate_raw = getattr(g, "commission_rate", None)
        commission_rate = float(0.10 if commission_rate_raw is None else commission_rate_raw)
        commission_amount = int(g.commission_amount or 0)
        if commission_amount <= 0 and sold_amount > 0:
            commission_amount = int(round(sold_amount * commission_rate))

        prize_pool = int(g.prize_pool or 0)
        if prize_pool <= 0 and sold_amount > 0:
            prize_pool = max(0, int(sold_amount) - int(commission_amount))

        row_winners_count = len(row_winner_ids)
        if row_winners_count <= 0:
            row_winners_count = _safe_user_count(row_info.get("winner_user_ids"))
        if row_winners_count <= 0 and row_prize_total > 0:
            row_winners_count = 1

        col_winners_count = len(col_winner_ids)
        if col_winners_count <= 0:
            col_winners_count = _safe_user_count(col_info.get("winner_user_ids"))
        if col_winners_count <= 0 and col_prize_total > 0:
            col_winners_count = 1

        row_winner_amount = int(row_prize_total // row_winners_count) if row_winners_count > 0 else 0
        col_winner_amount = int(col_prize_total // col_winners_count) if col_winners_count > 0 else 0
        if row_prize_total <= 0 and prize_pool > 0 and row_winners_count > 0:
            row_prize_total = int(prize_pool) - int(col_prize_total or 0)
            row_winner_amount = int(row_prize_total // row_winners_count) if row_winners_count > 0 else 0
        if col_prize_total <= 0 and prize_pool > 0 and col_winners_count > 0:
            col_prize_total = int(round(prize_pool / 3))
            col_winner_amount = int(col_prize_total // col_winners_count) if col_winners_count > 0 else 0

        tx_rows = (
            db.execute(
                select(WalletTx.reason, func.coalesce(func.sum(WalletTx.amount), 0), func.count(func.distinct(Wallet.user_id)))
                .select_from(WalletTx)
                .join(Wallet, Wallet.id == WalletTx.wallet_id)
                .where(
                    WalletTx.direction == "CREDIT",
                    WalletTx.reason.in_(["PRIZE_COL", "PRIZE_ROW"]),
                    WalletTx.ref_type == "GAME",
                    WalletTx.ref_id == int(g.id),
                )
                .group_by(WalletTx.reason)
            ).all()
        )
        prize_user_count = int(
            db.execute(
                select(func.count(func.distinct(Wallet.user_id)))
                .select_from(WalletTx)
                .join(Wallet, Wallet.id == WalletTx.wallet_id)
                .where(
                    WalletTx.direction == "CREDIT",
                    WalletTx.reason.in_(["PRIZE_COL", "PRIZE_ROW"]),
                    WalletTx.ref_type == "GAME",
                    WalletTx.ref_id == int(g.id),
                )
            ).scalar_one()
            or 0
        )
        for reason, amount_total, user_count in tx_rows:
            reason_key = str(reason or "").upper()
            amount_val = int(amount_total or 0)
            count_val = int(user_count or 0)
            if reason_key == "PRIZE_ROW":
                if row_prize_total <= 0:
                    row_prize_total = amount_val
                if row_winners_count <= 0:
                    row_winners_count = count_val
                if row_winner_amount <= 0 and row_winners_count > 0:
                    row_winner_amount = int(row_prize_total // row_winners_count)
            elif reason_key == "PRIZE_COL":
                if col_prize_total <= 0:
                    col_prize_total = amount_val
                if col_winners_count <= 0:
                    col_winners_count = count_val
                if col_winner_amount <= 0 and col_winners_count > 0:
                    col_winner_amount = int(col_prize_total // col_winners_count)

        winners_count = len(all_winners)
        if winners_count <= 0:
            winners_count = int(prize_user_count) if prize_user_count > 0 else int(row_winners_count) + int(col_winners_count)

        recent_games.append(
            MiniRecentGameStatOut(
                game_id=int(g.id),
                status=str(g.status or ""),
                card_price=int(g.card_price or 0),
                sold_cards=int(sold_cards),
                sold_amount=int(sold_amount),
                commission_rate=float(commission_rate),
                commission_amount=int(commission_amount),
                prize_pool=int(prize_pool),
                winners_count=int(winners_count),
                col_prize_total=int(col_prize_total),
                row_prize_total=int(row_prize_total),
                col_winners_count=int(col_winners_count),
                row_winners_count=int(row_winners_count),
                col_winner_amount=int(col_winner_amount),
                row_winner_amount=int(row_winner_amount),
                win_pattern=_guess_win_pattern(row_winner_ids, col_winner_ids, str(g.game_rule or "LEGACY")),
                game_rule=str(g.game_rule or "LEGACY"),
            )
        )

    prize_filters = [
        WalletTx.direction == "CREDIT",
        WalletTx.reason.in_(["PRIZE_COL", "PRIZE_ROW"]),
        WalletTx.created_at >= day_start,
    ]

    total_paid_today = db.execute(
        select(func.coalesce(func.sum(WalletTx.amount), 0))
        .select_from(WalletTx)
        .join(Wallet, Wallet.id == WalletTx.wallet_id)
        .where(*prize_filters)
    ).scalar_one()

    winners_today = db.execute(
        select(func.count(func.distinct(Wallet.user_id)))
        .select_from(WalletTx)
        .join(Wallet, Wallet.id == WalletTx.wallet_id)
        .where(*prize_filters)
    ).scalar_one()

    latest_win_row = db.execute(
        select(WalletTx, User)
        .join(Wallet, Wallet.id == WalletTx.wallet_id)
        .join(User, User.id == Wallet.user_id)
        .where(
            WalletTx.direction == "CREDIT",
            WalletTx.reason.in_(["PRIZE_COL", "PRIZE_ROW"]),
        )
        .order_by(WalletTx.id.desc())
        .limit(1)
    ).first()

    latest_win: MiniLatestWinOut | None = None
    if latest_win_row:
        tx, user = latest_win_row
        latest_win = MiniLatestWinOut(
            user_alias=_user_alias(user),
            amount=int(tx.amount),
            game_id=int(tx.ref_id) if tx.ref_id is not None else None,
            at=str(tx.created_at) if tx.created_at else None,
        )

    in_game_count = db.execute(
        select(func.count())
        .select_from(GameCard)
        .join(Game, Game.id == GameCard.game_id)
        .where(
            GameCard.user_id == int(user_id),
            Game.status.in_(["LOBBY", "RUNNING"]),
        )
    ).scalar_one()

    recent_winner_count = db.execute(
        select(func.count())
        .select_from(WalletTx)
        .join(Wallet, Wallet.id == WalletTx.wallet_id)
        .where(
            Wallet.user_id == int(user_id),
            WalletTx.direction == "CREDIT",
            WalletTx.reason.in_(["PRIZE_COL", "PRIZE_ROW"]),
            WalletTx.created_at >= win_recent_since,
        )
    ).scalar_one()

    return MiniDashboardInsightsOut(
        hot_game_id=hot_game_id,
        hot_threshold_cards=int(hot_threshold_cards),
        in_game=bool(int(in_game_count or 0) > 0),
        recent_winner=bool(int(recent_winner_count or 0) > 0),
        recent_games=recent_games,
        trust=MiniTrustStatsOut(
            total_paid_today=int(total_paid_today or 0),
            winners_today=int(winners_today or 0),
            latest_win=latest_win,
        ),
    )


@router.get("/me/active-games")
def my_active_games(user_id: int = Depends(get_mini_user_id), db: Session = Depends(get_db)):
    require_user_id_not_restricted(db, int(user_id), "ACTIVE_GAMES")
    owned = (
        select(GameCard.game_id, func.count(GameCard.id).label("card_count"))
        .where(GameCard.user_id == user_id)
        .group_by(GameCard.game_id)
        .subquery()
    )
    last_number = (
        select(GameCalledNumber.number)
        .where(GameCalledNumber.game_id == Game.id)
        .order_by(GameCalledNumber.id.desc())
        .limit(1)
        .scalar_subquery()
    )
    rows = db.execute(
        select(Game.id.label("game_id"), Game.display_code, Game.status,
               owned.c.card_count, last_number.label("last_number"))
        .join(owned, owned.c.game_id == Game.id)
        .where(Game.status.in_(["LOBBY", "RUNNING"]))
        .order_by((Game.status == "RUNNING").desc(), Game.id.desc())
    ).mappings()
    return {"items": [dict(row) for row in rows]}


@router.get("/me/cards", response_model=MiniUserCardListOut)
def list_my_cards(
    game_id: int | None = Query(default=None),
    limit: int = Query(default=30, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user_id: int = Depends(get_mini_user_id),
    db: Session = Depends(get_db),
):
    where = [GameCard.user_id == int(user_id)]
    if game_id is not None:
        where.append(GameCard.game_id == int(game_id))

    total = db.execute(
        select(func.count()).select_from(GameCard).where(*where)
    ).scalar_one()

    rows = db.execute(
        select(GameCard, Game)
        .join(Game, Game.id == GameCard.game_id)
        .where(*where)
        .order_by(GameCard.id.desc())
        .limit(int(limit))
        .offset(int(offset))
    ).all()

    items: list[MiniUserCardItemOut] = []
    for card, game in rows:
        items.append(
            MiniUserCardItemOut(
                display_code=game.display_code, display_serial=card.display_serial,
                game_id=int(card.game_id),
                card_id=int(card.id),
                fingerprint=str(card.fingerprint),
                card_layout_version=game.card_layout_version,
                numbers=read_card_cells(card.numbers_json, card_id=card.id, fingerprint=card.fingerprint,
                                        layout=game.card_layout_version),
                game_status=str(game.status),
                card_price=int(game.card_price),
                created_at=str(card.created_at) if card.created_at else None,
            )
        )

    return MiniUserCardListOut(
        total=int(total or 0),
        limit=int(limit),
        offset=int(offset),
        items=items,
    )


def _live_tourna(db: Session, game: Game, viewer_id: int) -> list[dict]:
    if game.status != "RUNNING" or stored_rule(game.game_rule, game.card_layout_version) not in {"LINE", "LEGACY"} or not game.col_paid:
        return []
    payout = game.payout_state_json if isinstance(game.payout_state_json, dict) else {}
    col = payout.get("col")
    if not isinstance(col, dict) or col.get("absorbed_into_row"):
        return []
    card_ids, user_ids = col.get("winner_card_ids"), col.get("winner_user_ids")
    if not isinstance(card_ids, list) or not isinstance(user_ids, list) or len(card_ids) != len(user_ids):
        return []
    owners = {cid: uid for cid, uid in zip(card_ids, user_ids)
              if type(cid) is int and cid > 0 and type(uid) is int and uid > 0}
    if not owners:
        return []
    rows = db.execute(
        select(GameCard.id, GameCard.user_id, GameCard.display_serial, User.username, User.first_name)
        .join(User, User.id == GameCard.user_id)
        .where(GameCard.game_id == game.id, GameCard.id.in_(owners))
        .order_by(GameCard.display_serial, GameCard.id)
    )
    winners = []
    for cid, owner, serial, username, first_name in rows:
        if owners[cid] != owner:
            continue
        name = str(username or first_name or "").strip()
        winners.append({"alias": name[:2] + "•••" if name else "•••", "card": serial or cid,
                        "my_card_id": cid if owner == viewer_id else None})
    return winners


@router.get("/games/{game_id}/snapshot", response_model=MiniGameSnapshotOut)
def game_snapshot(
    game_id: int,
    events_limit: int = Query(default=20, ge=1, le=100),
    user_id: int = Depends(get_mini_user_id),
    db: Session = Depends(get_db),
):
    game = db.execute(select(Game).where(Game.id == int(game_id))).scalar_one_or_none()
    if not game:
        raise HTTPException(status_code=404, detail="بازی موردنظر پیدا نشد.")

    # A V2 FULL_CARD winner requires all 15 called numbers; the snapshot
    # must include the full 1..90 draw history, not only the last 50 calls.
    state = GameService.get_state(db, game_id=int(game_id), last_n=90)
    live_link_url, live_link_updated_at = _read_game_live_link(db, game_id=int(game_id))
    cards = GameService.get_user_cards(db, game_id=int(game_id), user_id=int(user_id), layout=game.card_layout_version)
    my_cards = [
        MiniCardOut(
            display_serial=c.get("display_serial"),
            card_id=int(c["card_id"]),
            fingerprint=str(c["fingerprint"]),
            numbers=[int(x) for x in c["numbers"]],
        )
        for c in cards
    ]

    all_cards_rows = db.execute(
        select(GameCard.id, GameCard.user_id, GameCard.numbers_json).where(GameCard.game_id == int(game_id))
    ).all()
    players: set[int] = set()
    called_numbers = [int(x) for x in (state.get("called_numbers") or [])]
    called_set = set(called_numbers)
    nearest_card: dict[str, int | None] = {
        "card_id": None,
        "user_id": None,
        "called_count": 0,
        "total_numbers": 0,
        "percent": 0,
        "missing": 0,
    }

    best_missing: int | None = None
    for card_id, card_user_id, numbers_json in all_cards_rows:
        players.add(int(card_user_id))
        numbers = _numbers_from_json(numbers_json)
        total, called_count, missing, percent = _card_call_progress(numbers, called_set)
        if total <= 0:
            continue
        if best_missing is None or missing < best_missing or (
            missing == best_missing and percent > int(nearest_card["percent"] or 0)
        ):
            best_missing = missing
            nearest_card = {
                "card_id": int(card_id),
                "user_id": int(card_user_id),
                "called_count": int(called_count),
                "total_numbers": int(total),
                "percent": int(percent),
                "missing": int(missing),
            }

    winner_user_ids = set(int(x) for x in (state.get("row_winner_user_ids") or []))
    winner_user_ids.update(int(x) for x in (state.get("col_winner_user_ids") or []))
    players_count = int(len(players))
    winners_count = int(len(winner_user_ids))
    remaining_players = max(0, players_count - winners_count)
    max_number = int(GameService._get_setting(db, GameService.KEY_MAX_NUMBER, 90))
    max_number = max(1, max_number)
    called_progress_pct = int(round((len(called_numbers) / max_number) * 100)) if called_numbers else 0

    state = dict(state)
    state.update(
        {
            "players_count": players_count,
            "sold_cards_count": int(len(all_cards_rows)),
            "my_cards_count": int(len(my_cards)),
            "winners_count": winners_count,
            "remaining_players_estimate": int(remaining_players),
            "called_count": int(len(called_numbers)),
            "called_progress_pct": int(min(100, max(0, called_progress_pct))),
            "nearest_to_win": MiniNearestToWinOut(**nearest_card).model_dump(),
            "live_link_url": live_link_url,
            "live_tourna": _live_tourna(db, game, user_id),
            "live_link_updated_at": live_link_updated_at,
        }
    )

    last_event_id = db.execute(
        select(func.coalesce(func.max(GameEvent.id), 0)).where(GameEvent.game_id == int(game_id))
    ).scalar_one()

    ev_rows = (
        db.execute(
            select(GameEvent)
            .where(GameEvent.game_id == int(game_id))
            .order_by(GameEvent.id.desc())
            .limit(int(events_limit))
        )
        .scalars()
        .all()
    )

    recent_events = [
        MiniEventOut(
            id=int(e.id),
            game_id=int(e.game_id),
            kind=str(e.kind),
            payload=e.payload_json if isinstance(e.payload_json, dict) else None,
            created_at=str(e.created_at),
        )
        for e in reversed(ev_rows)
    ]

    return MiniGameSnapshotOut(
        game=_to_game_out(game),
        state=state,
        my_cards=my_cards,
        last_event_id=int(last_event_id or 0),
        recent_events=recent_events,
    )


@router.get("/games/{game_id}/events", response_model=list[MiniEventOut])
def list_game_events(
    game_id: int,
    after_id: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    user_id: int = Depends(get_mini_user_id),
    db: Session = Depends(get_db),
):
    enforce_events_rate_limit(int(user_id))
    rows = GameEventService.list_events(db, game_id=int(game_id), after_id=int(after_id), limit=int(limit))
    return [
        MiniEventOut(
            id=int(r.id),
            game_id=int(r.game_id),
            kind=str(r.kind),
            payload=r.payload_json if isinstance(r.payload_json, dict) else None,
            created_at=str(r.created_at),
        )
        for r in rows
    ]


def _mini_ws_game_snapshot_dict(*, user_id: int, game_id: int, events_limit: int = 20) -> dict[str, Any]:
    with SessionLocal() as db:
        out = game_snapshot(
            game_id=int(game_id),
            events_limit=int(events_limit),
            user_id=int(user_id),
            db=db,
        )
        return out.model_dump(mode="json")


def _mini_ws_admin_finance_state_dict(*, user_id: int) -> dict[str, Any]:
    with SessionLocal() as db:
        ident = _mini_admin_identity_for_user(db, int(user_id))
        if not ident.is_admin:
            raise HTTPException(status_code=403, detail="دسترسی مدیریت لازم است.")

        pending_deposit_count = db.execute(
            select(func.count(DepositRequest.id)).where(DepositRequest.status == "PENDING_REVIEW")
        ).scalar_one()
        latest_pending_deposit_id = db.execute(
            select(func.coalesce(func.max(DepositRequest.id), 0)).where(DepositRequest.status == "PENDING_REVIEW")
        ).scalar_one()
        pending_withdraw_count = db.execute(
            select(func.count(WithdrawRequest.id)).where(WithdrawRequest.status == "PENDING")
        ).scalar_one()
        latest_pending_withdraw_id = db.execute(
            select(func.coalesce(func.max(WithdrawRequest.id), 0)).where(WithdrawRequest.status == "PENDING")
        ).scalar_one()
        approved_withdraw_count = db.execute(
            select(func.count(WithdrawRequest.id)).where(WithdrawRequest.status == "APPROVED")
        ).scalar_one()

    return {
        "pending_deposit_count": int(pending_deposit_count or 0),
        "latest_pending_deposit_id": int(latest_pending_deposit_id or 0),
        "pending_withdraw_count": int(pending_withdraw_count or 0),
        "latest_pending_withdraw_id": int(latest_pending_withdraw_id or 0),
        "approved_withdraw_count": int(approved_withdraw_count or 0),
        "server_time": datetime.now().isoformat(timespec="seconds"),
    }


def _mini_ws_live_key(snapshot: dict[str, Any]) -> str:
    game = snapshot.get("game") if isinstance(snapshot.get("game"), dict) else {}
    st = snapshot.get("state") if isinstance(snapshot.get("state"), dict) else {}
    return ":".join(
        [
            str(snapshot.get("last_event_id") or 0),
            str(game.get("status") or ""),
            str(game.get("sold_amount") or 0),
            str(st.get("called_count") or 0),
            str(st.get("sold_cards_count") or 0),
            str(st.get("my_cards_count") or 0),
        ]
    )


def _mini_ws_crypto_invoice_dict(*, user_id: int, invoice_id: int) -> dict[str, Any]:
    with SessionLocal() as db:
        invoice = CryptoDepositService.get_owned(
            db,
            invoice_id=int(invoice_id),
            user_id=int(user_id),
        )
        return crypto_deposit_dict(invoice)


@router.websocket("/ws")
async def mini_ws(websocket: WebSocket):
    await websocket.accept()
    user_id: int | None = None

    try:
        raw = await asyncio.wait_for(websocket.receive_text(), timeout=6.0)
        first = json.loads(raw)
        if not isinstance(first, dict) or first.get("type") != "auth":
            await websocket.send_json({"type": "error", "detail": "پیام احراز هویت WebSocket نامعتبر است."})
            await websocket.close(code=1008)
            return
        user_id = verify_session_token(str(first.get("token") or ""))
    except WebSocketDisconnect:
        return
    except Exception as exc:
        await websocket.send_json({"type": "error", "detail": str(getattr(exc, "detail", None) or "احراز هویت WebSocket انجام نشد.")})
        await websocket.close(code=1008)
        return

    await websocket.send_json(
        {
            "type": "connected",
            "user_id": int(user_id),
            "server_time": datetime.now().isoformat(timespec="seconds"),
        }
    )

    subscribed_game_id = 0
    subscribed_admin = False
    last_live_key = ""
    last_finance_key = ""
    last_finance_check = 0.0
    subscribed_crypto_invoice_id = 0
    last_crypto_key = ""
    last_crypto_check = 0.0
    last_heartbeat = 0.0

    while True:
        now = asyncio.get_running_loop().time()
        try:
            raw = await asyncio.wait_for(websocket.receive_text(), timeout=1.4)
            try:
                msg = json.loads(raw)
            except Exception:
                msg = {}
            msg_type = str(msg.get("type") or "").strip()
            if msg_type == "subscribe_live":
                subscribed_game_id = max(0, int(msg.get("game_id") or 0))
                last_live_key = ""
            elif msg_type == "unsubscribe_live":
                subscribed_game_id = 0
                last_live_key = ""
            elif msg_type == "subscribe_crypto":
                subscribed_crypto_invoice_id = max(0, int(msg.get("invoice_id") or 0))
                last_crypto_key = ""
                last_crypto_check = 0.0
            elif msg_type == "unsubscribe_crypto":
                subscribed_crypto_invoice_id = 0
                last_crypto_key = ""
            elif msg_type == "subscribe_admin":
                want_admin = bool(msg.get("enabled", True))
                if want_admin:
                    try:
                        state = await asyncio.to_thread(_mini_ws_admin_finance_state_dict, user_id=int(user_id))
                        subscribed_admin = True
                        last_finance_key = json.dumps(state, sort_keys=True, separators=(",", ":"))
                        last_finance_check = now
                        await websocket.send_json({"type": "finance_status", "state": state})
                    except Exception as exc:
                        subscribed_admin = False
                        await websocket.send_json({"type": "admin_denied", "detail": str(getattr(exc, "detail", None) or "دسترسی مدیریت تایید نشد.")})
                else:
                    subscribed_admin = False
                    last_finance_key = ""
            elif msg_type == "ping":
                await websocket.send_json({"type": "pong", "server_time": datetime.now().isoformat(timespec="seconds")})
        except asyncio.TimeoutError:
            pass
        except WebSocketDisconnect:
            return
        except Exception as exc:
            log.warning("mini websocket receive failed: %s", exc)

        if subscribed_game_id > 0:
            try:
                snapshot = await asyncio.to_thread(
                    _mini_ws_game_snapshot_dict,
                    user_id=int(user_id),
                    game_id=int(subscribed_game_id),
                    events_limit=20,
                )
                live_key = _mini_ws_live_key(snapshot)
                if live_key != last_live_key:
                    last_live_key = live_key
                    await websocket.send_json(
                        {
                            "type": "live_snapshot",
                            "game_id": int(subscribed_game_id),
                            "snapshot": snapshot,
                        }
                    )
            except HTTPException as exc:
                await websocket.send_json({"type": "live_error", "game_id": int(subscribed_game_id), "detail": str(exc.detail)})
                subscribed_game_id = 0
            except Exception as exc:
                log.warning("mini websocket live snapshot failed: %s", exc)

        if subscribed_admin and (now - last_finance_check) >= 4.0:
            last_finance_check = now
            try:
                state = await asyncio.to_thread(_mini_ws_admin_finance_state_dict, user_id=int(user_id))
                finance_key = json.dumps(state, sort_keys=True, separators=(",", ":"))
                if finance_key != last_finance_key:
                    last_finance_key = finance_key
                    await websocket.send_json({"type": "finance_status", "state": state})
            except HTTPException as exc:
                subscribed_admin = False
                await websocket.send_json({"type": "admin_denied", "detail": str(exc.detail)})
            except Exception as exc:
                log.warning("mini websocket finance status failed: %s", exc)

        if subscribed_crypto_invoice_id > 0 and (now - last_crypto_check) >= 2.0:
            last_crypto_check = now
            try:
                invoice = await asyncio.to_thread(
                    _mini_ws_crypto_invoice_dict,
                    user_id=int(user_id),
                    invoice_id=int(subscribed_crypto_invoice_id),
                )
                crypto_key = json.dumps(
                    {
                        "status": invoice.get("status"),
                        "tx_hash": invoice.get("tx_hash"),
                        "confirmation_count": invoice.get("confirmation_count"),
                        "failure_reason": invoice.get("failure_reason"),
                        "updated": invoice.get("credited_at")
                        or invoice.get("confirmed_at")
                        or invoice.get("detected_at"),
                    },
                    sort_keys=True,
                    separators=(",", ":"),
                )
                if crypto_key != last_crypto_key:
                    last_crypto_key = crypto_key
                    await websocket.send_json(
                        {
                            "type": "crypto_invoice",
                            "invoice_id": int(subscribed_crypto_invoice_id),
                            "invoice": invoice,
                        }
                    )
                if str(invoice.get("status") or "") not in ("WAITING_PAYMENT", "CONFIRMING"):
                    subscribed_crypto_invoice_id = 0
            except HTTPException as exc:
                await websocket.send_json(
                    {
                        "type": "crypto_error",
                        "invoice_id": int(subscribed_crypto_invoice_id),
                        "detail": str(exc.detail),
                    }
                )
                subscribed_crypto_invoice_id = 0
            except Exception as exc:
                log.warning("mini websocket crypto invoice failed: %s", exc)

        if (now - last_heartbeat) >= 25.0:
            last_heartbeat = now
            try:
                await websocket.send_json({"type": "heartbeat", "server_time": datetime.now().isoformat(timespec="seconds")})
            except WebSocketDisconnect:
                return


@router.post("/games/{game_id}/buy", response_model=MiniBuyOut)
def buy_cards(
    game_id: int,
    payload: MiniBuyIn,
    user_id: int = Depends(get_mini_user_id),
    db: Session = Depends(get_db),
):
    require_user_id_not_restricted(db, int(user_id), "BUY")
    enforce_write_rate_limit(int(user_id))
    try:
        purchase, _cards, prize_pool = GameService.buy_cards(
            db=db,
            game_id=int(game_id),
            user_id=int(user_id),
            qty=int(payload.qty),
            idempotency_key=str(payload.idempotency_key),
        )
    except HTTPException as exc:
        detail = str(exc.detail or "").strip().lower()
        if detail in {"insufficient balance", "wallet not found"}:
            db.rollback()
            game = db.execute(select(Game).where(Game.id == int(game_id))).scalar_one_or_none()
            wallet_balance = db.execute(
                select(Wallet.balance).where(Wallet.user_id == int(user_id))
            ).scalar_one_or_none()
            requested_amount = int(getattr(game, "card_price", 0) or 0) * int(payload.qty)
            AdminAuditService.record_user(
                db,
                user_id=int(user_id),
                action="risk.buy.insufficient_balance",
                target_type="game",
                target_id=int(game_id),
                details={
                    "game_id": int(game_id),
                    "qty": int(payload.qty),
                    "card_price": int(getattr(game, "card_price", 0) or 0),
                    "requested_amount": int(requested_amount),
                    "wallet_balance": int(wallet_balance or 0),
                    "source": "mini_app",
                },
            )
            db.commit()
            raise HTTPException(status_code=400, detail="موجودی کیف پول برای خرید کارت کافی نیست.") from exc
        raise
    db.commit()
    return MiniBuyOut(
        game_id=int(game_id),
        purchase_id=int(purchase.id),
        qty=int(purchase.qty),
        total_price=int(purchase.total_price),
        wallet_tx_id=int(purchase.wallet_tx_id),
        prize_pool=int(prize_pool),
    )


@router.get("/me/wallet", response_model=MiniWalletOut)
def my_wallet(
    user_id: int = Depends(get_mini_user_id),
    db: Session = Depends(get_db),
):
    wallet = WalletService.get_or_create_wallet(db, int(user_id))
    db.flush()
    return MiniWalletOut(
        user_id=int(user_id),
        balance=int(wallet.balance),
        updated_at=str(wallet.updated_at) if wallet.updated_at else None,
    )


@router.get("/me/wallet/txs", response_model=list[MiniWalletTxOut])
def my_wallet_txs(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user_id: int = Depends(get_mini_user_id),
    db: Session = Depends(get_db),
):
    wallet = db.execute(select(Wallet).where(Wallet.user_id == int(user_id))).scalar_one_or_none()
    if not wallet:
        return []

    rows = (
        db.execute(
            select(WalletTx)
            .where(WalletTx.wallet_id == int(wallet.id))
            .order_by(WalletTx.id.desc())
            .limit(int(limit))
            .offset(int(offset))
        )
        .scalars()
        .all()
    )
    prize_game_ids = {
        int(tx.ref_id)
        for tx in rows
        if str(tx.ref_type or "").upper() == "GAME"
        and str(tx.reason or "").upper() in {"PRIZE_COL", "PRIZE_ROW"}
        and tx.ref_id is not None
    }
    game_rules: dict[int, str] = {}
    if prize_game_ids:
        game_rules = {
            int(game_id): stored_rule(rule, layout)
            for game_id, rule, layout in db.execute(
                select(Game.id, Game.game_rule, Game.card_layout_version).where(Game.id.in_(prize_game_ids))
            ).all()
        }

    return [
        MiniWalletTxOut(
            id=int(tx.id),
            direction=str(tx.direction),
            amount=int(tx.amount),
            reason=str(tx.reason),
            ref_type=str(tx.ref_type) if tx.ref_type else None,
            ref_id=int(tx.ref_id) if tx.ref_id is not None else None,
            game_rule=game_rules.get(int(tx.ref_id)) if tx.ref_id is not None else None,
            created_at=str(tx.created_at),
        )
        for tx in rows
    ]


@router.get("/me/notifications")
def mini_my_notifications(
    limit: int = Query(default=40, ge=1, le=100),
    user_id: int = Depends(get_mini_user_id),
    db: Session = Depends(get_db),
):
    notifications: list[dict[str, Any]] = []
    wallet = db.execute(select(Wallet).where(Wallet.user_id == int(user_id))).scalar_one_or_none()

    if wallet:
        tx_rows = db.execute(
            select(WalletTx)
            .where(WalletTx.wallet_id == int(wallet.id))
            .where(WalletTx.reason.in_(["PRIZE_COL", "PRIZE_ROW", "ADJUST"]))
            .order_by(WalletTx.id.desc())
            .limit(int(limit))
        ).scalars().all()
        prize_game_ids = {
            int(tx.ref_id)
            for tx in tx_rows
            if str(tx.ref_type or "").upper() == "GAME"
            and tx.ref_id is not None
            and str(tx.reason or "").upper() in ("PRIZE_COL", "PRIZE_ROW")
        }
        game_rules = {
            int(gid): stored_rule(rule, layout)
            for gid, rule, layout in db.execute(
                select(Game.id, Game.game_rule, Game.card_layout_version).where(Game.id.in_(prize_game_ids))
            ).all()
        } if prize_game_ids else {}
        for tx in tx_rows:
            reason = str(tx.reason)
            if reason in ("PRIZE_COL", "PRIZE_ROW"):
                game_id = int(tx.ref_id) if str(tx.ref_type or "").upper() == "GAME" and tx.ref_id is not None else None
                card_id = _mini_prize_card_id_from_tx(tx)
                notifications.append(
                    _mini_notification(
                        key=f"prize:{int(tx.id)}",
                        kind="win",
                        title="جایزه به کیف پول اضافه شد",
                        body=f"{_prize_label_for_rule(reason, game_rules.get(game_id, 'LEGACY'))} | مبلغ {int(tx.amount):,} تومان",
                        status="DONE",
                        severity="success",
                        created_at=tx.created_at,
                        target_view="cards",
                        target_section="wins",
                        target_type="game",
                        target_id=game_id,
                        action="open_winning_card",
                        route_meta={"wallet_tx_id": int(tx.id), "card_id": card_id, "reason": reason},
                        receipt_kind="prize",
                        receipt_id=int(tx.id),
                    )
                )
            elif reason == "ADJUST":
                notifications.append(
                    _mini_notification(
                        key=f"admin-message:{int(tx.id)}",
                        kind="admin_message",
                        title="پیام مالی مدیریت",
                        body=f"اصلاح کیف پول | مبلغ {int(tx.amount):,} تومان",
                        status="DONE",
                        severity="info",
                        created_at=tx.created_at,
                        target_view="wallet",
                        target_section="wallet_history",
                        target_type="wallet_tx",
                        target_id=int(tx.id),
                        action="open_receipt",
                        receipt_kind="wallet_tx",
                        receipt_id=int(tx.id),
                    )
                )

    deposit_rows = db.execute(
        select(DepositRequest)
        .where(DepositRequest.user_id == int(user_id))
        .order_by(DepositRequest.id.desc())
        .limit(int(limit))
    ).scalars().all()
    for row in deposit_rows:
        status = str(row.status)
        severity = "success" if status == "APPROVED" else "danger" if status == "REJECTED" else "pending"
        title = "واریز تایید شد" if status == "APPROVED" else "واریز رد شد" if status == "REJECTED" else "واریز در انتظار بررسی"
        notifications.append(
            _mini_notification(
                key=f"deposit:{int(row.id)}:{status}",
                kind="deposit",
                title=title,
                body=f"درخواست #{int(row.id)} | مبلغ {int(row.amount):,} تومان",
                status=status,
                severity=severity,
                created_at=row.reviewed_at or row.created_at,
                target_view="wallet",
                target_section="bank_deposits",
                target_type="deposit_request",
                target_id=int(row.id),
                action="open_receipt",
                receipt_kind="bank_deposit",
                receipt_id=int(row.id),
            )
        )

    withdraw_rows = db.execute(
        select(WithdrawRequest)
        .where(WithdrawRequest.user_id == int(user_id))
        .order_by(WithdrawRequest.id.desc())
        .limit(int(limit))
    ).scalars().all()
    for row in withdraw_rows:
        status = str(row.status)
        severity = "success" if status == "PAID" else "danger" if status == "REJECTED" else "pending"
        title = "برداشت پرداخت شد" if status == "PAID" else "برداشت رد شد" if status == "REJECTED" else "برداشت در حال رسیدگی"
        notifications.append(
            _mini_notification(
                key=f"withdraw:{int(row.id)}:{status}",
                kind="withdraw",
                title=title,
                body=f"درخواست #{int(row.id)} | مبلغ {int(row.amount):,} تومان",
                status=status,
                severity=severity,
                created_at=row.reviewed_at or row.created_at,
                target_view="wallet",
                target_section="withdraws",
                target_type="withdraw_request",
                target_id=int(row.id),
                action="open_receipt",
                receipt_kind="withdraw",
                receipt_id=int(row.id),
            )
        )

    crypto_rows = db.execute(
        select(CryptoDepositRequest)
        .where(CryptoDepositRequest.user_id == int(user_id))
        .order_by(CryptoDepositRequest.id.desc())
        .limit(int(limit))
    ).scalars().all()
    for row in crypto_rows:
        status = str(row.status)
        failed = status in ("EXPIRED", "REJECTED", "NEEDS_REVIEW")
        severity = "success" if status == "CREDITED" else "danger" if failed else "pending"
        title = "واریز رمزارز شارژ شد" if status == "CREDITED" else "واریز رمزارز نیازمند توجه است" if failed else "فاکتور رمزارز در جریان است"
        body = f"فاکتور #{int(row.id)} | {int(row.amount_toman):,} تومان | {row.asset}/{row.network}"
        reason = str(row.failure_reason or "").strip()
        if reason:
            body = f"{body} | {reason}"
        notifications.append(
            _mini_notification(
                key=f"crypto:{int(row.id)}:{status}",
                kind="crypto",
                title=title,
                body=body,
                status=status,
                severity=severity,
                created_at=row.credited_at or row.confirmed_at or row.updated_at or row.created_at,
                target_view="wallet",
                target_section="crypto_deposits",
                target_type="crypto_deposit_request",
                target_id=int(row.id),
                action="open_receipt",
                route_meta={"network": str(row.network), "asset": str(row.asset)},
                receipt_kind="crypto_deposit",
                receipt_id=int(row.id),
            )
        )

    if RBAC_OWNER_USER_ID is not None and int(user_id) == int(RBAC_OWNER_USER_ID):
        # Both the Bot and Mini App record successful activation in this transaction log.
        rotations = db.execute(
            select(AdminAuditLog.id, AdminAuditLog.created_at)
            .where(
                AdminAuditLog.action == "settings.update",
                AdminAuditLog.target_type == "app_setting",
                AdminAuditLog.details_json["operation"].as_string()
                == "activate_production_crypto_destination",
            )
            .order_by(AdminAuditLog.id.desc())
            .limit(int(limit))
        )
        for audit_id, activated_at in rotations:
            notifications.append(_mini_notification(
                key=f"destination-change:{audit_id}",
                kind="system",
                title="آدرس دریافت رمزارز تغییر کرد",
                body="تغییر مقصد واریز ثبت شد. جزئیات عملیات را در گزارش مدیریت ببینید.",
                status="DONE",
                severity="danger",
                created_at=activated_at,
                target_view="admin",
                target_section="audit",
                target_type="admin_audit_log",
                target_id=audit_id,
            ))

    notifications.sort(key=lambda item: str(item.get("created_at") or ""), reverse=True)
    return {"total": len(notifications), "items": notifications[: int(limit)]}


@router.get("/me/receipts/{kind}/{item_id}")
def mini_my_receipt(
    kind: str,
    item_id: int,
    user_id: int = Depends(get_mini_user_id),
    db: Session = Depends(get_db),
):
    normalized = str(kind or "").strip().lower().replace("-", "_")
    if normalized in ("wallet_tx", "prize"):
        wallet = db.execute(select(Wallet).where(Wallet.user_id == int(user_id))).scalar_one_or_none()
        if not wallet:
            raise HTTPException(status_code=404, detail="کیف پول پیدا نشد.")
        tx = db.execute(
            select(WalletTx).where(
                WalletTx.id == int(item_id),
                WalletTx.wallet_id == int(wallet.id),
            )
        ).scalar_one_or_none()
        if not tx:
            raise HTTPException(status_code=404, detail="رسید تراکنش پیدا نشد.")
        if normalized == "prize" and str(tx.reason) not in ("PRIZE_COL", "PRIZE_ROW"):
            raise HTTPException(status_code=404, detail="این تراکنش رسید جایزه نیست.")
        title_map = {
            "PRIZE_COL": "رسید جایزه ستونی(تورنا)",
            "PRIZE_ROW": "رسید جایزه سطری(تمام)",
            "DEPOSIT_MANUAL": "رسید شارژ کیف پول",
            "DEPOSIT_GATEWAY": "رسید درگاه پرداخت",
            "DEPOSIT_CRYPTO": "رسید واریز رمزارز",
            "WITHDRAW": "رسید برداشت",
            "BUY_CARDS": "رسید خرید کارت",
            "ADJUST": "رسید اصلاح کیف پول",
        }
        return {
            "kind": normalized,
            "id": int(tx.id),
            "title": (
                "رسید " + _prize_label_for_rule(
                    str(tx.reason),
                    (
                        str(db.execute(select(Game.game_rule).where(Game.id == int(tx.ref_id))).scalar_one_or_none() or "LEGACY")
                        if str(tx.ref_type or "").upper() == "GAME" and tx.ref_id is not None
                        else "LEGACY"
                    ),
                )
                if str(tx.reason) in ("PRIZE_COL", "PRIZE_ROW")
                else title_map.get(str(tx.reason), "رسید تراکنش کیف پول")
            ),
            "status": "ثبت شده",
            "amount": int(tx.amount),
            "direction": str(tx.direction),
            "tracking_code": _receipt_tracking("WTX", int(tx.id)),
            "created_at": _dt_text(tx.created_at),
            "completed_at": _dt_text(tx.created_at),
            "items": [
                {"label": "نوع تراکنش", "value": str(tx.reason)},
                {"label": "شناسه مرجع", "value": f"{tx.ref_type or '-'} #{tx.ref_id or '-'}"},
                {"label": "شناسه کیف پول", "value": str(wallet.id)},
            ],
        }

    if normalized in ("bank_deposit", "deposit"):
        row = db.execute(
            select(DepositRequest).where(
                DepositRequest.id == int(item_id),
                DepositRequest.user_id == int(user_id),
            )
        ).scalar_one_or_none()
        if not row:
            raise HTTPException(status_code=404, detail="رسید واریز پیدا نشد.")
        _destination_id, destination_title = _read_request_destination(db, request_id=int(row.id))
        return {
            "kind": "bank_deposit",
            "id": int(row.id),
            "title": "رسید واریز کارت بانکی",
            "status": str(row.status),
            "amount": int(row.amount),
            "direction": "CREDIT",
            "tracking_code": _receipt_tracking("DEP", int(row.id)),
            "created_at": _dt_text(row.created_at),
            "completed_at": _dt_text(row.reviewed_at),
            "items": [
                {"label": "کارت مقصد", "value": destination_title or "-"},
                {"label": "شناسه تراکنش کیف پول", "value": str(row.wallet_tx_id or "-")},
                {"label": "رسید آپلود شده", "value": "بله" if bool(row.receipt_path or row.receipt_file_id) else "خیر"},
            ],
        }

    if normalized == "withdraw":
        row = db.execute(
            select(WithdrawRequest).where(
                WithdrawRequest.id == int(item_id),
                WithdrawRequest.user_id == int(user_id),
            )
        ).scalar_one_or_none()
        if not row:
            raise HTTPException(status_code=404, detail="رسید برداشت پیدا نشد.")
        return {
            "kind": "withdraw",
            "id": int(row.id),
            "title": "رسید برداشت از کیف پول",
            "status": str(row.status),
            "amount": int(row.amount),
            "direction": "DEBIT",
            "tracking_code": str(row.paid_tracking or "") or _receipt_tracking("WDR", int(row.id)),
            "created_at": _dt_text(row.created_at),
            "completed_at": _dt_text(row.reviewed_at),
            "items": [
                {"label": "نام صاحب حساب", "value": str(row.full_name or "-")},
                {"label": "شماره کارت", "value": str(row.card_number or "-")},
                {"label": "شناسه تراکنش کیف پول", "value": str(row.wallet_tx_id or "-")},
            ],
        }

    if normalized == "crypto_deposit":
        row = db.execute(
            select(CryptoDepositRequest).where(
                CryptoDepositRequest.id == int(item_id),
                CryptoDepositRequest.user_id == int(user_id),
            )
        ).scalar_one_or_none()
        if not row:
            raise HTTPException(status_code=404, detail="رسید رمزارز پیدا نشد.")
        return {
            "kind": "crypto_deposit",
            "id": int(row.id),
            "title": "رسید واریز ارز دیجیتال",
            "status": str(row.status),
            "amount": int(row.amount_toman),
            "direction": "CREDIT",
            "tracking_code": (
                str(row.public_id).upper()
                if str(row.public_id).upper().startswith("DAV-")
                else f"DAV-{str(row.public_id).upper()}"
            ),
            "created_at": _dt_text(row.created_at),
            "completed_at": _dt_text(row.credited_at or row.confirmed_at),
            "explorer_url": _crypto_explorer_url(str(row.network), row.tx_hash),
            "items": [
                {"label": "شبکه", "value": str(row.network)},
                {"label": "ارز", "value": str(row.asset)},
                {"label": "مبلغ رمزارز", "value": str(row.paid_amount_crypto or row.amount_crypto)},
                {"label": "نرخ قفل‌شده", "value": str(row.rate_toman_per_asset)},
                {"label": "تایید شبکه", "value": f"{int(row.confirmation_count or 0)} از {int(row.required_confirmations or 1)}"},
                {"label": "هش تراکنش", "value": str(row.tx_hash or "-")},
            ],
        }

    raise HTTPException(status_code=404, detail="نوع رسید پشتیبانی نمی‌شود.")


@router.get("/crypto/options", response_model=CryptoOptionsOut)
def mini_crypto_options(
    request: Request,
    user_id: int = Depends(get_mini_user_id),
    db: Session = Depends(get_db),
):
    _ = user_id
    status = CryptoDepositService.runtime_status(db)
    options: list[dict[str, object]] = []
    for spec in list(status["options"]):
        check = CryptoPreflightService.check(spec, use_cache=True)
        quote = check.get("quote")
        network = str(spec["network"])
        direct_available = bool(cfg.CRYPTO_DIRECT_WALLET_PAYMENTS_ENABLED)
        direct_reason = None
        if network == "TRON" and not cfg.CRYPTO_WALLETCONNECT_PROJECT_ID:
            direct_available = False
            direct_reason = "اتصال مستقیم TRON هنوز روی سرور پیکربندی نشده است."
        checked_at = check.get("checked_at")
        if isinstance(checked_at, datetime):
            checked_at = checked_at.replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z")
        options.append(
            {
                **spec,
                "healthy": bool(check.get("healthy")),
                "unavailable_reason": check.get("reason"),
                "rate_toman": str(quote.rate_toman) if quote is not None else None,
                "rate_provider": str(quote.provider) if quote is not None else None,
                "checked_at": checked_at,
                "direct_payment_available": direct_available,
                "direct_payment_reason": direct_reason,
                "estimated_network_fee": str(check.get("estimated_network_fee")),
                "estimated_network_fee_asset": check.get("estimated_network_fee_asset"),
            }
        )
    public_url = cfg.CRYPTO_PUBLIC_APP_URL or str(request.base_url).rstrip("/")
    return CryptoOptionsOut(
        enabled=bool(status["enabled"]),
        min_toman_amount=int(cfg.CRYPTO_MIN_TOMAN_AMOUNT),
        max_toman_amount=int(cfg.CRYPTO_MAX_TOMAN_AMOUNT),
        invoice_expire_minutes=int(cfg.CRYPTO_INVOICE_EXPIRE_MINUTES),
        daily_user_max_count=int(cfg.CRYPTO_DAILY_USER_MAX_COUNT),
        daily_user_max_toman=int(cfg.CRYPTO_DAILY_USER_MAX_TOMAN),
        walletconnect_project_id=cfg.CRYPTO_WALLETCONNECT_PROJECT_ID or None,
        ton_manifest_url=f"{public_url}/tonconnect-manifest.json",
        tron_usdt_contract=cfg.CRYPTO_TRON_USDT_CONTRACT,
        trongrid_base_url=cfg.CRYPTO_TRONGRID_BASE_URL,
        options=options if bool(status["enabled"]) else [],
    )


@router.post("/crypto/deposits", response_model=CryptoDepositOut)
def mini_create_crypto_deposit(
    payload: CryptoDepositCreateIn,
    user_id: int = Depends(get_mini_user_id),
    db: Session = Depends(get_db),
):
    require_user_id_not_restricted(db, int(user_id), "DEPOSIT")
    enforce_write_rate_limit(int(user_id))
    try:
        invoice = CryptoDepositService.create_invoice(
            db,
            user_id=int(user_id),
            amount_toman=int(payload.amount_toman),
            network=payload.network,
        )
        db.commit()
        db.refresh(invoice)
        return CryptoDepositOut(**crypto_deposit_dict(invoice))
    except HTTPException:
        db.rollback()
        raise
    except IntegrityError:
        db.rollback()
        active = CryptoDepositService.get_active_owned(db, user_id=int(user_id))
        detail = (
            f"فاکتور #{int(active.id)} هنوز فعال است."
            if active is not None
            else "یک فاکتور فعال دیگر برای این کاربر وجود دارد."
        )
        raise HTTPException(status_code=409, detail=detail)
    except Exception:
        db.rollback()
        raise HTTPException(status_code=500, detail="صدور فاکتور ارز دیجیتال ناموفق بود.")


@router.get("/crypto/deposits", response_model=CryptoDepositListOut)
def mini_list_crypto_deposits(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    user_id: int = Depends(get_mini_user_id),
    db: Session = Depends(get_db),
):
    total = db.execute(
        select(func.count(CryptoDepositRequest.id)).where(
            CryptoDepositRequest.user_id == int(user_id)
        )
    ).scalar_one()
    rows = CryptoDepositService.list_owned(
        db,
        user_id=int(user_id),
        limit=int(limit),
        offset=int(offset),
    )
    return CryptoDepositListOut(
        total=int(total or 0),
        limit=int(limit),
        offset=int(offset),
        items=[CryptoDepositOut(**crypto_deposit_dict(row)) for row in rows],
    )


@router.get("/crypto/deposits/active", response_model=CryptoDepositOut | None)
def mini_get_active_crypto_deposit(
    user_id: int = Depends(get_mini_user_id),
    db: Session = Depends(get_db),
):
    invoice = CryptoDepositService.get_active_owned(db, user_id=int(user_id))
    return CryptoDepositOut(**crypto_deposit_dict(invoice)) if invoice is not None else None


@router.get("/crypto/deposits/{invoice_id}", response_model=CryptoDepositOut)
def mini_get_crypto_deposit(
    invoice_id: int,
    user_id: int = Depends(get_mini_user_id),
    db: Session = Depends(get_db),
):
    invoice = CryptoDepositService.get_owned(
        db,
        invoice_id=int(invoice_id),
        user_id=int(user_id),
    )
    return CryptoDepositOut(**crypto_deposit_dict(invoice))


@router.post("/crypto/deposits/{invoice_id}/cancel", response_model=CryptoDepositOut)
def mini_cancel_crypto_deposit(
    invoice_id: int,
    request: Request,
    user_id: int = Depends(get_mini_user_id),
    db: Session = Depends(get_db),
):
    enforce_write_rate_limit(int(user_id))
    try:
        invoice = CryptoDepositService.cancel_owned(
            db,
            invoice_id=int(invoice_id),
            user_id=int(user_id),
        )
        AdminAuditService.record_user(
            db,
            user_id=int(user_id),
            action="crypto.invoice.cancelled",
            target_type="crypto_deposit_request",
            target_id=int(invoice.id),
            request=request,
        )
        db.commit()
        db.refresh(invoice)
        return CryptoDepositOut(**crypto_deposit_dict(invoice))
    except HTTPException:
        db.rollback()
        raise


@router.post("/crypto/wallet-events")
def mini_crypto_wallet_event(
    payload: CryptoWalletEventIn,
    request: Request,
    user_id: int = Depends(get_mini_user_id),
    db: Session = Depends(get_db),
):
    enforce_write_rate_limit(int(user_id))
    event = str(payload.event or "").strip().upper()
    allowed = {
        "CONNECTED": "crypto.wallet.connected",
        "PAYMENT_REQUESTED": "crypto.payment.requested",
        "PAYMENT_SUBMITTED": "crypto.payment.submitted",
        "PAYMENT_FAILED": "crypto.payment.failed",
    }
    if event not in allowed:
        raise HTTPException(status_code=400, detail="رویداد اتصال کیف پول نامعتبر است.")
    invoice = None
    if payload.invoice_id is not None:
        invoice = CryptoDepositService.record_wallet_event(
            db,
            invoice_id=int(payload.invoice_id),
            user_id=int(user_id),
            provider=payload.provider,
            wallet_address=payload.wallet_address,
            # Opening/connecting a wallet must not lock the invoice.
            # Lock only after the wallet SDK reports an actual submitted transaction.
            payment_requested=event == "PAYMENT_SUBMITTED",
            clear_payment_requested=event == "PAYMENT_FAILED",
        )
    AdminAuditService.record_user(
        db,
        user_id=int(user_id),
        action=allowed[event],
        target_type="crypto_deposit_request" if invoice is not None else "crypto_wallet",
        target_id=int(invoice.id) if invoice is not None else None,
        details={
            "provider": str(payload.provider).strip().upper(),
            "wallet_address": str(payload.wallet_address or "").strip() or None,
            "client_event_id": payload.client_event_id,
            "detail": payload.detail,
        },
        request=request,
    )
    db.commit()
    return {"ok": True}


@router.get("/crypto/deposits/{invoice_id}/qr")
def mini_get_crypto_deposit_qr(
    invoice_id: int,
    user_id: int = Depends(get_mini_user_id),
    db: Session = Depends(get_db),
):
    invoice = CryptoDepositService.get_owned(
        db,
        invoice_id=int(invoice_id),
        user_id=int(user_id),
    )
    return Response(
        content=CryptoQrService.png_bytes(invoice),
        media_type="image/png",
        headers={"Cache-Control": "private, no-store"},
    )


@router.post("/crypto/deposits/{invoice_id}/tx-hash", response_model=CryptoDepositOut)
def mini_claim_crypto_tx_hash(
    invoice_id: int,
    payload: CryptoTxClaimIn,
    user_id: int = Depends(get_mini_user_id),
    db: Session = Depends(get_db),
):
    enforce_write_rate_limit(int(user_id))
    try:
        invoice = CryptoDepositService.claim_tx_hash(
            db,
            invoice_id=int(invoice_id),
            user_id=int(user_id),
            tx_hash=payload.tx_hash,
        )
        db.commit()
        db.refresh(invoice)
        return CryptoDepositOut(**crypto_deposit_dict(invoice))
    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise HTTPException(status_code=500, detail="ثبت هش تراکنش ناموفق بود.")


@router.get("/deposit-destinations", response_model=MiniDepositDestinationListOut)
def list_deposit_destinations(
    user_id: int = Depends(get_mini_user_id),
    db: Session = Depends(get_db),
):
    require_user_id_not_restricted(db, int(user_id), "DEPOSIT")
    _ = user_id
    if not _bank_deposit_enabled(db):
        return MiniDepositDestinationListOut(
            total=0,
            items=[],
            instructions="واریز کارت بانکی موقتاً غیرفعال است.",
        )
    pool = _deposit_destination_pool(db, include_inactive=False)
    items = [
        MiniDepositDestinationOut(
            id=str(it.get("id") or ""),
            title=str(it.get("title") or ""),
            account_name=str(it.get("account_name") or ""),
            bank_name=str(it.get("bank_name") or ""),
            iban=str(it.get("iban") or ""),
            card_number=str(it.get("card_number") or ""),
            account_number=str(it.get("account_number") or ""),
            is_active=bool(it.get("is_active", True)),
        )
        for it in pool
    ]
    return MiniDepositDestinationListOut(
        total=len(items),
        items=items,
        instructions="یکی از حساب‌های فعال را انتخاب کن و سپس درخواست واریز را ثبت کن.",
    )


@router.post("/deposits", response_model=MiniDepositOut)
def create_deposit(
    payload: MiniDepositCreateIn,
    user_id: int = Depends(get_mini_user_id),
    db: Session = Depends(get_db),
):
    require_user_id_not_restricted(db, int(user_id), "DEPOSIT")
    enforce_write_rate_limit(int(user_id))
    if not _bank_deposit_enabled(db):
        raise HTTPException(status_code=503, detail="واریز کارت بانکی توسط مدیریت غیرفعال شده است.")
    pool = _deposit_destination_pool(db, include_inactive=False)
    selected = _find_destination_by_id(pool, payload.destination_id)
    if payload.destination_id and selected is None:
        raise HTTPException(status_code=400, detail="کارت مقصد انتخابی معتبر نیست.")
    if selected is None and pool:
        selected = pool[0]

    dr = FinanceService.create_deposit_request(db, int(user_id), int(payload.amount))
    if selected is not None:
        _save_request_destination(db, request_id=int(dr.id), destination=selected)
    db.commit()

    destination_id, destination_title = _read_request_destination(db, request_id=int(dr.id))
    # RELAXED_RECEIPT_PENDING_REVIEW_PATCH
    # Bank deposits should reach admin review even if the receipt upload fails.
    # Receipt is supporting evidence; final verification is done against bank balance.
    if str(getattr(dr, "status", "")) == "AWAITING_RECEIPT":
        dr.status = "PENDING_REVIEW"
        db.flush()
        db.commit()
        db.refresh(dr)

    return MiniDepositOut(
        id=int(dr.id),
        amount=int(dr.amount),
        status=str(dr.status),
        rejection_reason=str(dr.rejection_reason or "") or None,
        receipt_uploaded=bool(dr.receipt_path),
        destination_id=destination_id,
        destination_title=destination_title,
        created_at=str(dr.created_at) if dr.created_at else None,
    )


@router.get("/me/deposits", response_model=MiniDepositListOut)
def list_my_deposits(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    user_id: int = Depends(get_mini_user_id),
    db: Session = Depends(get_db),
):
    where = [DepositRequest.user_id == int(user_id)]
    total = db.execute(select(func.count()).select_from(DepositRequest).where(*where)).scalar_one()
    rows = (
        db.execute(
            select(DepositRequest)
            .where(*where)
            .order_by(DepositRequest.id.desc())
            .limit(int(limit))
            .offset(int(offset))
        )
        .scalars()
        .all()
    )
    items = [
        MiniDepositOut(
            id=int(dr.id),
            amount=int(dr.amount),
            status=str(dr.status),
            rejection_reason=str(dr.rejection_reason or "") or None,
            receipt_uploaded=bool(dr.receipt_path),
            destination_id=_read_request_destination(db, request_id=int(dr.id))[0],
            destination_title=_read_request_destination(db, request_id=int(dr.id))[1],
            created_at=str(dr.created_at) if dr.created_at else None,
        )
        for dr in rows
    ]
    return MiniDepositListOut(total=int(total or 0), limit=int(limit), offset=int(offset), items=items)



@router.post("/deposits/with-receipt", response_model=MiniDepositOut)
async def create_deposit_with_receipt(
    request: Request,
    user_id: int = Depends(get_mini_user_id),
    db: Session = Depends(get_db),
):
    """
    One-shot bank deposit flow for Telegram Mini App:
    create deposit request and upload receipt in the same multipart request.
    This avoids creating AWAITING_RECEIPT rows when the second upload request fails.
    """
    require_user_id_not_restricted(db, int(user_id), "DEPOSIT")
    if not _bank_deposit_enabled(db):
        raise HTTPException(status_code=503, detail="واریز کارت بانکی توسط مدیریت غیرفعال شده است.")
    form = await request.form()

    amount_raw = str(form.get("amount") or "").strip()
    destination_id = str(form.get("destination_id") or "").strip() or None
    receipt_file = form.get("receipt") or form.get("file")

    try:
        amount = int(amount_raw)
    except Exception as exc:
        raise HTTPException(status_code=400, detail="مبلغ واریز نامعتبر است.") from exc

    if amount <= 0:
        raise HTTPException(status_code=400, detail="مبلغ واریز نامعتبر است.")
    if not destination_id:
        raise HTTPException(status_code=400, detail="کارت مقصد را انتخاب کنید.")
    if receipt_file is None or not hasattr(receipt_file, "filename"):
        raise HTTPException(status_code=400, detail="فایل رسید پیدا نشد.")

    original_name = str(getattr(receipt_file, "filename", "") or "receipt").strip()
    content_type = str(getattr(receipt_file, "content_type", "") or "").lower()
    blob = await receipt_file.read()

    if not blob:
        raise HTTPException(status_code=400, detail="فایل رسید خالی است.")
    if len(blob) > 50 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="حجم فایل رسید بیش از حد مجاز است. حداکثر ۵۰ مگابایت.")

    ext = os.path.splitext(original_name)[1].lower()

    if content_type == "image/jpg":
        content_type = "image/jpeg"

    if not content_type or content_type == "application/octet-stream":
        if ext == ".pdf":
            content_type = "application/pdf"
        elif ext in {".jpg", ".jpeg"}:
            content_type = "image/jpeg"
        elif ext == ".png":
            content_type = "image/png"
        elif ext == ".webp":
            content_type = "image/webp"
        elif ext == ".heic":
            content_type = "image/heic"
        elif ext == ".heif":
            content_type = "image/heif"
        elif ext == ".gif":
            content_type = "image/gif"

    if not (content_type.startswith("image/") or content_type in {"application/pdf", "application/octet-stream"}):
        raise HTTPException(status_code=400, detail="نوع فایل رسید معتبر نیست. عکس، PDF یا فایل رسید معتبر ارسال کنید.")

    if ext not in {".jpg", ".jpeg", ".png", ".webp", ".pdf", ".heic", ".heif", ".gif", ".bmp", ".tif", ".tiff", ".bin"}:
        if content_type == "application/pdf":
            ext = ".pdf"
        elif content_type == "image/png":
            ext = ".png"
        elif content_type == "image/webp":
            ext = ".webp"
        elif content_type == "image/heic":
            ext = ".heic"
        elif content_type == "image/heif":
            ext = ".heif"
        elif content_type == "image/gif":
            ext = ".gif"
        elif content_type == "application/octet-stream":
            ext = ext if ext else ".bin"
        else:
            ext = ".jpg"

    # Reuse the existing deposit creation function to preserve current business rules,
    # destination storage, rate limits, and response format.
    payload = MiniDepositCreateIn(amount=int(amount), destination_id=destination_id)
    created = create_deposit(payload=payload, user_id=user_id, db=db)

    deposit_id = int(getattr(created, "id", 0) or 0)
    if deposit_id <= 0:
        raise HTTPException(status_code=500, detail="درخواست واریز ایجاد نشد.")

    dr = db.execute(
        select(DepositRequest).where(
            DepositRequest.id == int(deposit_id),
            DepositRequest.user_id == int(user_id),
        )
    ).scalar_one_or_none()

    if not dr:
        raise HTTPException(status_code=404, detail="درخواست واریز پیدا نشد.")

    receipt_dir = Path(RECEIPTS_DIR)
    receipt_dir.mkdir(parents=True, exist_ok=True)
    dest = receipt_dir / f"mini_{int(deposit_id)}_{uuid4().hex}{ext}"

    with dest.open("wb") as out:
        out.write(blob)

    dr.receipt_path = str(dest.resolve())
    dr.receipt_file_id = None
    dr.status = "PENDING_REVIEW"

    db.flush()
    db.commit()
    db.refresh(dr)

    _mini_notify_admin_deposit_pending(db=db, dr=dr)

    destination_id_out, destination_title = _read_request_destination(db, request_id=int(dr.id))

    return MiniDepositOut(
        id=int(dr.id),
        amount=int(dr.amount),
        status=str(dr.status),
        rejection_reason=str(dr.rejection_reason or "") or None,
        receipt_uploaded=True,
        destination_id=destination_id_out or destination_id,
        destination_title=destination_title,
        created_at=str(dr.created_at) if dr.created_at else None,
    )


@router.post("/deposits/{deposit_id}/receipt", response_model=MiniDepositOut)
async def upload_deposit_receipt(
    deposit_id: int,
    request: Request,
    user_id: int = Depends(get_mini_user_id),
    db: Session = Depends(get_db),
):
    require_user_id_not_restricted(db, int(user_id), "DEPOSIT")
    enforce_write_rate_limit(int(user_id))

    dr = db.execute(
        select(DepositRequest).where(
            DepositRequest.id == int(deposit_id),
            DepositRequest.user_id == int(user_id),
        )
    ).scalar_one_or_none()
    if not dr:
        raise HTTPException(status_code=404, detail="درخواست واریز پیدا نشد.")
    if str(dr.status) not in {"AWAITING_RECEIPT", "PENDING_REVIEW"}:
        raise HTTPException(status_code=400, detail="وضعیت درخواست واریز معتبر نیست.")

    max_receipt_bytes = 10 * 1024 * 1024
    request_content_type = str(request.headers.get("content-type") or "").lower()

    original_name = "receipt"
    content_type = ""
    blob = b""

    if request_content_type.startswith("multipart/form-data"):
        form = await request.form()
        receipt_file = form.get("receipt") or form.get("file")
        if receipt_file is None or not hasattr(receipt_file, "filename"):
            raise HTTPException(status_code=400, detail="فایل رسید پیدا نشد.")

        original_name = str(getattr(receipt_file, "filename", "") or "receipt").strip()
        content_type = str(getattr(receipt_file, "content_type", "") or "").lower()
        blob = await receipt_file.read()

    else:
        # سازگاری با نسخه قبلی که JSON/Base64 می‌فرستاد.
        try:
            payload_dict = await request.json()
            payload = MiniDepositReceiptIn(**payload_dict)
        except Exception as exc:
            raise HTTPException(status_code=400, detail="اطلاعات رسید معتبر نیست.") from exc

        original_name = str(payload.filename or "receipt").strip()
        content_type = str(payload.content_type or "").lower()

        raw_b64 = str(payload.data_base64 or "").strip()
        if not raw_b64:
            raise HTTPException(status_code=400, detail="فایل رسید خالی است.")
        if "," in raw_b64:
            raw_b64 = raw_b64.split(",", 1)[1]
        try:
            blob = base64.b64decode(raw_b64, validate=True)
        except Exception as exc:
            raise HTTPException(status_code=400, detail="فرمت فایل رسید نامعتبر است.") from exc

    if not blob:
        raise HTTPException(status_code=400, detail="فایل رسید خالی است.")
    if len(blob) > max_receipt_bytes:
        raise HTTPException(status_code=400, detail="حجم فایل رسید بیش از حد مجاز است. حداکثر ۵۰ مگابایت.")

    original_name = original_name or "receipt"
    ext = os.path.splitext(original_name)[1].lower()

    if content_type == "image/jpg":
        content_type = "image/jpeg"

    if not content_type or content_type == "application/octet-stream":
        if ext == ".pdf":
            content_type = "application/pdf"
        elif ext in {".jpg", ".jpeg"}:
            content_type = "image/jpeg"
        elif ext == ".png":
            content_type = "image/png"
        elif ext == ".webp":
            content_type = "image/webp"
        elif ext == ".heic":
            content_type = "image/heic"
        elif ext == ".heif":
            content_type = "image/heif"
        elif ext == ".gif":
            content_type = "image/gif"

    if not (content_type.startswith("image/") or content_type in {"application/pdf", "application/octet-stream"}):
        raise HTTPException(status_code=400, detail="نوع فایل رسید معتبر نیست. عکس، PDF یا فایل رسید معتبر ارسال کنید.")

    if ext not in {".jpg", ".jpeg", ".png", ".webp", ".pdf", ".heic", ".heif", ".gif", ".bmp", ".tif", ".tiff", ".bin"}:
        if content_type == "application/pdf":
            ext = ".pdf"
        elif content_type == "image/png":
            ext = ".png"
        elif content_type == "image/webp":
            ext = ".webp"
        elif content_type == "image/heic":
            ext = ".heic"
        elif content_type == "image/heif":
            ext = ".heif"
        elif content_type == "image/gif":
            ext = ".gif"
        elif content_type == "application/octet-stream":
            ext = ext if ext else ".bin"
        else:
            ext = ".jpg"

    receipt_dir = Path(RECEIPTS_DIR)
    receipt_dir.mkdir(parents=True, exist_ok=True)
    dest = receipt_dir / f"mini_{int(deposit_id)}_{uuid4().hex}{ext}"

    with dest.open("wb") as out:
        out.write(blob)

    dr.receipt_path = str(dest.resolve())
    dr.receipt_file_id = None
    dr.status = "PENDING_REVIEW"
    db.flush()
    db.commit()
    _mini_notify_admin_deposit_pending(db=db, dr=dr)

    destination_id, destination_title = _read_request_destination(db, request_id=int(dr.id))

    return MiniDepositOut(
        id=int(dr.id),
        amount=int(dr.amount),
        status=str(dr.status),
        rejection_reason=str(dr.rejection_reason or "") or None,
        receipt_uploaded=True,
        destination_id=destination_id,
        destination_title=destination_title,
        created_at=str(dr.created_at) if dr.created_at else None,
    )


@router.post("/withdraws", response_model=MiniWithdrawOut)
def create_withdraw(
    payload: MiniWithdrawCreateIn,
    user_id: int = Depends(get_mini_user_id),
    db: Session = Depends(get_db),
):
    require_user_id_not_restricted(db, int(user_id), "WITHDRAW")
    enforce_write_rate_limit(int(user_id))
    body = payload.model_dump()
    body["user_id"] = int(user_id)
    wr = FinanceService.create_withdraw_request(db, body)
    _setting_set_json(
        db,
        _withdraw_source_setting_key(int(wr.id)),
        {"source": "mini"},
    )
    db.commit()
    _mini_notify_admin_withdraw_pending(db=db, wr=wr)

    return MiniWithdrawOut(
        id=int(wr.id),
        amount=int(wr.amount),
        status=str(wr.status),
        rejection_reason=str(wr.rejection_reason or "") or None,
        created_at=str(wr.created_at) if wr.created_at else None,
    )


@router.get("/me/withdraws", response_model=MiniWithdrawListOut)
def list_my_withdraws(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    user_id: int = Depends(get_mini_user_id),
    db: Session = Depends(get_db),
):
    where = [WithdrawRequest.user_id == int(user_id)]
    total = db.execute(select(func.count()).select_from(WithdrawRequest).where(*where)).scalar_one()
    rows = (
        db.execute(
            select(WithdrawRequest)
            .where(*where)
            .order_by(WithdrawRequest.id.desc())
            .limit(int(limit))
            .offset(int(offset))
        )
        .scalars()
        .all()
    )
    items = [
        MiniWithdrawOut(
            id=int(wr.id),
            amount=int(wr.amount),
            status=str(wr.status),
            rejection_reason=str(wr.rejection_reason or "") or None,
            created_at=str(wr.created_at) if wr.created_at else None,
        )
        for wr in rows
    ]
    return MiniWithdrawListOut(total=int(total or 0), limit=int(limit), offset=int(offset), items=items)


# ==================== MINI ADMIN ====================

@router.get("/admin/me", response_model=MiniAdminMeOut)
def mini_admin_me(
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
):
    return MiniAdminMeOut(
        user_id=int(ident.user_id),
        tg_user_id=int(ident.tg_user_id) if ident.tg_user_id is not None else None,
        scope=str(ident.scope),
        roles=list(ident.roles),
        is_admin=bool(ident.is_admin),
        is_super_admin=bool(ident.is_super_admin),
        can_manage_super_settings=bool(
            ident.is_super_admin
            and (RBAC_OWNER_USER_ID is None or int(ident.user_id) == int(RBAC_OWNER_USER_ID))
        ),
    )


def _mini_admin_user_label(user: User | None) -> str:
    if user is None:
        return "-"
    username = str(user.username or "").strip()
    if username:
        return f"@{username}"
    name = " ".join(
        x
        for x in [
            str(user.first_name or "").strip(),
            str(user.last_name or "").strip(),
        ]
        if x
    )
    return name or f"کاربر {int(user.tg_user_id)}"


def _mini_system_health(db: Session) -> dict[str, Any]:
    services: list[dict[str, Any]] = [
        {"key": "backend", "title": "Backend", "ok": True, "status": "OK", "detail": "API فعال است."}
    ]
    try:
        db.execute(select(func.now())).scalar_one_or_none()
        services.append({"key": "mysql", "title": "MySQL", "ok": True, "status": "OK", "detail": "اتصال دیتابیس سالم است."})
    except Exception as exc:
        services.append({"key": "mysql", "title": "MySQL", "ok": False, "status": "FAIL", "detail": str(exc)[:180]})

    try:
        redis_ok = bool(get_redis().ping())
        services.append({"key": "redis", "title": "Redis", "ok": redis_ok, "status": "OK" if redis_ok else "FAIL", "detail": "Redis پاسخ داد." if redis_ok else "Redis پاسخ نداد."})
    except Exception as exc:
        services.append({"key": "redis", "title": "Redis", "ok": False, "status": "FAIL", "detail": str(exc)[:180]})

    services.append(
        {
            "key": "bot",
            "title": "Telegram Bot",
            "ok": None,
            "status": "MONITORED",
            "detail": "وضعیت bot از مانیتور سرور و Docker health بررسی می‌شود.",
        }
    )
    return {"services": services, "checked_at": datetime.utcnow().isoformat(timespec="seconds")}


@router.get("/admin/ops-dashboard")
def mini_admin_ops_dashboard(
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
    db: Session = Depends(get_db),
):
    active_games_filter = [Game.status.in_(["LOBBY", "RUNNING"])]
    if not ident.is_super_admin:
        active_games_filter.append(Game.admin_user_id == int(ident.user_id))
    active_games_total = int(
        db.execute(select(func.count(Game.id)).where(*active_games_filter)).scalar_one() or 0
    )
    game_query = select(Game).where(*active_games_filter).order_by(Game.id.desc()).limit(6)
    games = db.execute(game_query).scalars().all()

    active_games: list[dict[str, Any]] = []
    for g in games:
        last_number = db.execute(
            select(GameCalledNumber.number).where(GameCalledNumber.game_id == int(g.id)).order_by(GameCalledNumber.id.desc()).limit(1)
        ).scalar_one_or_none()
        called_count = db.execute(
            select(func.count(GameCalledNumber.id)).where(GameCalledNumber.game_id == int(g.id))
        ).scalar_one()
        cards_count = db.execute(
            select(func.count(GameCard.id)).where(GameCard.game_id == int(g.id))
        ).scalar_one()
        players_count = db.execute(
            select(func.count(func.distinct(GameCard.user_id))).where(GameCard.game_id == int(g.id))
        ).scalar_one()
        active_games.append(
            {
                "id": int(g.id),
                "status": str(g.status),
                "card_price": int(g.card_price),
                "sold_amount": int(g.sold_amount),
                "prize_pool": int(g.prize_pool),
                "called_count": int(called_count or 0),
                "last_number": int(last_number) if last_number is not None else None,
                "cards_count": int(cards_count or 0),
                "players_count": int(players_count or 0),
            }
        )

    # Do not query or expose global finance metrics to game-only/admin roles.
    # Keep zero-valued keys for the existing Mini App dashboard contract.
    can_view_finance = ident.is_super_admin or "FINANCE_ADMIN" in ident.roles
    counts = {
        "pending_deposits": 0,
        "pending_withdraws": 0,
        "approved_withdraws": 0,
        "crypto_needs_review": 0,
        "game_errors": int(
            db.execute(
                select(func.count(GameEvent.id)).where(
                    GameEvent.kind == "ERROR",
                    *([] if ident.is_super_admin else [
                        GameEvent.game_id.in_(
                            select(Game.id).where(Game.admin_user_id == int(ident.user_id))
                        )
                    ]),
                )
            ).scalar_one() or 0
        ),
        "risk_events_24h": 0,
    }
    if can_view_finance:
        counts.update({
            "pending_deposits": int(db.execute(select(func.count(DepositRequest.id)).where(DepositRequest.status == "PENDING_REVIEW")).scalar_one() or 0),
            "pending_withdraws": int(db.execute(select(func.count(WithdrawRequest.id)).where(WithdrawRequest.status == "PENDING")).scalar_one() or 0),
            "approved_withdraws": int(db.execute(select(func.count(WithdrawRequest.id)).where(WithdrawRequest.status == "APPROVED")).scalar_one() or 0),
            "crypto_needs_review": int(db.execute(select(func.count(CryptoDepositRequest.id)).where(CryptoDepositRequest.status == "NEEDS_REVIEW")).scalar_one() or 0),
            "risk_events_24h": int(
                db.execute(
                    select(func.count(AdminAuditLog.id)).where(
                        AdminAuditLog.action.like("risk.%"),
                        AdminAuditLog.created_at >= datetime.utcnow() - timedelta(hours=24),
                    )
                ).scalar_one()
                or 0
            ),
        })
    return {
        "active_games": active_games,
        "active_games_total": active_games_total,
        "counts": counts,
        "finance_visible": can_view_finance,
        "system": _mini_system_health(db),
        "server_time": datetime.utcnow().isoformat(timespec="seconds"),
    }



def _audit_category_prefixes(category: str) -> list[str]:
    c = str(category or "").strip().lower()
    mapping = {
        "finance": ["wallet.", "deposit.", "withdraw.", "crypto."],
        "game": ["game."],
        "users": ["user."],
        "user": ["user."],
        "risk": ["risk."],
        "admin": ["admin."],
        "settings": ["settings."],
    }
    return mapping.get(c, [])


def _audit_action_category(action: str) -> str:
    a = str(action or "").strip().lower()
    if a.startswith(("wallet.", "deposit.", "withdraw.", "crypto.")):
        return "finance"
    if a.startswith("game."):
        return "game"
    if a.startswith("user."):
        return "users"
    if a.startswith("risk."):
        return "risk"
    if a.startswith("admin."):
        return "admin"
    if a.startswith("settings."):
        return "settings"
    return "other"


def _audit_category_label(category: str) -> str:
    return {
        "finance": "مالی",
        "game": "بازی",
        "users": "کاربران",
        "user": "کاربران",
        "risk": "ریسک",
        "admin": "مدیریت نقش‌ها",
        "settings": "تنظیمات",
        "other": "سایر",
    }.get(str(category or "").lower(), "سایر")


def _mini_audit_allowed_categories(ident: MiniAdminIdentity) -> set[str]:
    roles = {str(r).upper() for r in getattr(ident, "roles", [])}
    if bool(getattr(ident, "is_super_admin", False)) or "SUPER_ADMIN" in roles:
        return {"finance", "game", "users", "risk", "admin", "settings", "other"}
    allowed: set[str] = set()
    if "ADMIN" in roles:
        allowed.update({"finance", "game", "users", "risk"})
    if "FINANCE_ADMIN" in roles:
        allowed.update({"finance", "risk"})
    if "GAME_OPERATOR" in roles:
        allowed.update({"game", "risk"})
    return allowed


@router.get("/admin/audit/logs")
def mini_admin_audit_logs(
    limit: int = Query(default=60, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    category: str | None = Query(default=None),
    action: str | None = Query(default=None),
    log_id: int | None = Query(default=None),
    target_id: int | None = Query(default=None),
    tg_user_id: int | None = Query(default=None),
    q: str | None = Query(default=None),
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
    db: Session = Depends(get_db),
):
    _mini_require_finance_or_game_role(ident)

    allowed = _mini_audit_allowed_categories(ident)
    requested_category = str(category or "").strip().lower()
    if requested_category and requested_category not in allowed:
        return {"total": 0, "limit": int(limit), "offset": int(offset), "items": [], "allowed_categories": sorted(allowed)}

    categories = {requested_category} if requested_category else set(allowed)
    prefix_conditions = []
    for cat in sorted(categories):
        for prefix in _audit_category_prefixes(cat):
            prefix_conditions.append(AdminAuditLog.action.like(f"{prefix}%"))

    filters = []
    if prefix_conditions:
        from sqlalchemy import or_
        filters.append(or_(*prefix_conditions))
    elif requested_category:
        filters.append(AdminAuditLog.action == "__never__")

    if action:
        filters.append(AdminAuditLog.action == str(action).strip())
    if log_id is not None:
        filters.append(AdminAuditLog.id == int(log_id))
    if target_id is not None:
        filters.append(AdminAuditLog.target_id == int(target_id))
    if tg_user_id is not None:
        from sqlalchemy import or_
        tgid = str(int(tg_user_id))
        filters.append(or_(
            User.tg_user_id == int(tg_user_id),
            func.json_unquote(func.json_extract(AdminAuditLog.details_json, "$.target_tg_user_id")) == tgid,
            func.json_unquote(func.json_extract(AdminAuditLog.details_json, "$.tg_user_id")) == tgid,
            func.json_unquote(func.json_extract(AdminAuditLog.details_json, "$.actor_tg_user_id")) == tgid,
        ))

    query_text = str(q or "").strip()
    if query_text:
        from sqlalchemy import or_
        like = f"%{query_text}%"
        q_filters = [
            AdminAuditLog.action.like(like),
            AdminAuditLog.target_type.like(like),
            User.username.like(like),
        ]
        if query_text.isdigit():
            n = int(query_text)
            q_filters.extend([
                AdminAuditLog.id == n,
                AdminAuditLog.target_id == n,
                User.tg_user_id == n,
                func.json_unquote(func.json_extract(AdminAuditLog.details_json, "$.target_tg_user_id")) == str(n),
                func.json_unquote(func.json_extract(AdminAuditLog.details_json, "$.tg_user_id")) == str(n),
            ])
        filters.append(or_(*q_filters))

    base = (
        select(AdminAuditLog, User)
        .outerjoin(User, User.id == AdminAuditLog.actor_user_id)
    )
    count_stmt = select(func.count(AdminAuditLog.id)).outerjoin(User, User.id == AdminAuditLog.actor_user_id)
    if filters:
        base = base.where(*filters)
        count_stmt = count_stmt.where(*filters)

    total = int(db.execute(count_stmt).scalar_one() or 0)
    rows = db.execute(
        base.order_by(AdminAuditLog.id.desc()).limit(int(limit)).offset(int(offset))
    ).all()

    items = []
    for log_row, user in rows:
        details = log_row.details_json if isinstance(log_row.details_json, dict) else {}
        cat = _audit_action_category(str(log_row.action))
        items.append({
            "id": int(log_row.id),
            "actor_user_id": int(log_row.actor_user_id) if log_row.actor_user_id is not None else None,
            "actor_tg_user_id": int(user.tg_user_id) if user and user.tg_user_id is not None else details.get("actor_tg_user_id"),
            "actor_label": _mini_admin_user_label(user),
            "actor_scope": str(log_row.actor_scope),
            "action": str(log_row.action),
            "category": cat,
            "category_label": _audit_category_label(cat),
            "target_type": str(log_row.target_type),
            "target_id": int(log_row.target_id) if log_row.target_id is not None else None,
            "details": details,
            "details_json": details,
            "created_at": str(log_row.created_at) if log_row.created_at else None,
        })
    return {
        "total": total,
        "limit": int(limit),
        "offset": int(offset),
        "items": items,
        "allowed_categories": sorted(allowed),
        "filters": {
            "category": requested_category or None,
            "action": action,
            "log_id": log_id,
            "target_id": target_id,
            "tg_user_id": tg_user_id,
            "q": query_text or None,
        },
    }


@router.get("/admin/risk-alerts")
def mini_admin_risk_alerts(
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
    db: Session = Depends(get_db),
):
    _mini_require_finance_or_game_role(ident)
    alerts: list[dict[str, Any]] = []
    now = datetime.utcnow()

    purchase_rows = db.execute(
        select(
            GamePurchase.user_id,
            GamePurchase.game_id,
            func.count(GamePurchase.id).label("purchase_count"),
            func.coalesce(func.sum(GamePurchase.qty), 0).label("qty_sum"),
            func.coalesce(func.sum(GamePurchase.total_price), 0).label("amount_sum"),
            func.max(GamePurchase.created_at).label("last_at"),
        )
        .where(GamePurchase.created_at >= now - timedelta(minutes=30))
        .group_by(GamePurchase.user_id, GamePurchase.game_id)
        .order_by(func.max(GamePurchase.created_at).desc())
        .limit(40)
    ).all()
    for user_id, game_id, purchase_count, qty_sum, amount_sum, last_at in purchase_rows:
        if int(qty_sum or 0) < 10 and int(purchase_count or 0) < 3:
            continue
        user = db.get(User, int(user_id))
        alerts.append(
            {
                "type": "rapid_purchase",
                "severity": "warning",
                "title": "خرید پرتکرار کارت",
                "body": f"{_mini_admin_user_label(user)} در ۳۰ دقیقه اخیر {int(qty_sum or 0)} کارت در بازی #{int(game_id)} خریده است.",
                "target_type": "game",
                "target_id": int(game_id),
                "created_at": str(last_at) if last_at else None,
                "meta": {"user_id": int(user_id), "amount_sum": int(amount_sum or 0), "purchase_count": int(purchase_count or 0)},
            }
        )

    insufficient_logs = db.execute(
        select(AdminAuditLog, User)
        .outerjoin(User, User.id == AdminAuditLog.actor_user_id)
        .where(
            AdminAuditLog.action == "risk.buy.insufficient_balance",
            AdminAuditLog.created_at >= now - timedelta(hours=24),
        )
        .order_by(AdminAuditLog.id.desc())
        .limit(20)
    ).all()
    for log_row, user in insufficient_logs:
        details = log_row.details_json if isinstance(log_row.details_json, dict) else {}
        alerts.append(
            {
                "type": "insufficient_balance",
                "severity": "warning",
                "title": "تلاش خرید با موجودی ناکافی",
                "body": f"{_mini_admin_user_label(user)} برای بازی #{details.get('game_id') or log_row.target_id or '-'} موجودی کافی نداشت.",
                "target_type": str(log_row.target_type),
                "target_id": int(log_row.target_id) if log_row.target_id is not None else None,
                "created_at": str(log_row.created_at) if log_row.created_at else None,
                "meta": details,
            }
        )

    crypto_rows = db.execute(
        select(CryptoDepositRequest, User)
        .join(User, User.id == CryptoDepositRequest.user_id)
        .where(
            CryptoDepositRequest.status.in_(["NEEDS_REVIEW", "CONFIRMING"]),
        )
        .order_by(CryptoDepositRequest.id.desc())
        .limit(20)
    ).all()
    for invoice, user in crypto_rows:
        variance = str(invoice.payment_variance or "")
        severity = "danger" if str(invoice.status) == "NEEDS_REVIEW" or variance in {"UNDERPAID", "OVERPAID"} else "info"
        alerts.append(
            {
                "type": "crypto_review",
                "severity": severity,
                "title": "پرداخت کریپتو نیازمند توجه",
                "body": f"فاکتور #{int(invoice.id)} برای {_mini_admin_user_label(user)} در وضعیت {str(invoice.status)} است.",
                "target_type": "crypto_deposit_request",
                "target_id": int(invoice.id),
                "created_at": str(invoice.updated_at or invoice.created_at),
                "meta": {
                    "network": str(invoice.network),
                    "asset": str(invoice.asset),
                    "payment_variance": variance or None,
                    "tx_hash": invoice.tx_hash,
                    "amount_toman": int(invoice.amount_toman),
                },
            }
        )

    try:
        health = CryptoHealthService.check()
        if not bool(health.get("ok", False)) or bool(health.get("degraded", False)):
            alerts.append(
                {
                    "type": "crypto_provider",
                    "severity": "warning" if bool(health.get("degraded", False)) else "danger",
                    "title": "اختلال provider کریپتو",
                    "body": "یکی از مسیرهای نرخ یا شبکه کریپتو نیازمند بررسی است.",
                    "target_type": "crypto_health",
                    "target_id": None,
                    "created_at": now.isoformat(timespec="seconds"),
                    "meta": health,
                }
            )
    except Exception as exc:
        alerts.append(
            {
                "type": "crypto_provider",
                "severity": "danger",
                "title": "خطای بررسی سلامت کریپتو",
                "body": str(exc)[:220],
                "target_type": "crypto_health",
                "target_id": None,
                "created_at": now.isoformat(timespec="seconds"),
                "meta": {},
            }
        )

    alerts.sort(key=lambda item: str(item.get("created_at") or ""), reverse=True)
    return {"total": len(alerts), "items": alerts[:80], "generated_at": now.isoformat(timespec="seconds")}


@router.get("/admin/role-presets")
def mini_admin_role_presets(
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
):
    _ = ident
    return {
        "items": [
            {"role": "GAME_OPERATOR", "title": "اپراتور بازی", "description": "مناسب ایجاد بازی، شروع بازی و اعلام عدد."},
            {"role": "FINANCE_ADMIN", "title": "ادمین مالی", "description": "مناسب بررسی واریز، برداشت، کریپتو و تسویه."},
            {"role": "ADMIN", "title": "ادمین کامل", "description": "دسترسی کامل عملیاتی داخل پنل مدیریت."},
            {"role": "SUPER_ADMIN", "title": "سوپرادمین", "description": "مدیریت نقش‌ها و تنظیمات حساس."},
        ]
    }


@router.get("/admin/users/search")
def mini_admin_users_search(
    tg_user_id: int | None = Query(default=None),
    username: str | None = Query(default=None),
    game_id: int | None = Query(default=None),
    deposit_id: int | None = Query(default=None),
    withdraw_id: int | None = Query(default=None),
    limit: int = Query(default=30, ge=1, le=200),
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
    db: Session = Depends(get_db),
):
    _mini_require_finance_or_game_role(ident)
    return admin_users_router.admin_user_search(
        tg_user_id=tg_user_id,
        username=username,
        game_id=game_id,
        deposit_id=deposit_id,
        withdraw_id=withdraw_id,
        limit=int(limit),
        admin=_mini_to_admin_identity(ident),
        db=db,
    )


@router.get("/admin/users/{tg_user_id}/profile")
def mini_admin_user_profile(
    tg_user_id: int,
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
    db: Session = Depends(get_db),
):
    _mini_require_finance_or_game_role(ident)
    return admin_users_router.admin_user_profile(
        tg_user_id=int(tg_user_id),
        admin=_mini_to_admin_identity(ident),
        db=db,
    )


@router.get("/admin/users/{tg_user_id}/financial-history")
def mini_admin_user_financial_history(
    tg_user_id: int,
    limit: int = Query(default=30, ge=1, le=200),
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
    db: Session = Depends(get_db),
):
    _mini_require_finance_role(ident)
    return admin_users_router.admin_user_financial_history(
        tg_user_id=int(tg_user_id),
        limit=int(limit),
        admin=_mini_to_admin_identity(ident),
        db=db,
    )


@router.get("/admin/users/{tg_user_id}/games-history")
def mini_admin_user_games_history(
    tg_user_id: int,
    limit: int = Query(default=30, ge=1, le=200),
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
    db: Session = Depends(get_db),
):
    _mini_require_finance_or_game_role(ident)
    return admin_users_router.admin_user_games_history(
        tg_user_id=int(tg_user_id),
        limit=int(limit),
        admin=_mini_to_admin_identity(ident),
        db=db,
    )


@router.post("/admin/users/{tg_user_id}/restrict")
def mini_admin_user_restrict(
    tg_user_id: int,
    payload: admin_users_router.RestrictIn,
    request: Request,
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
    db: Session = Depends(get_db),
):
    _mini_require_user_role(ident)
    enforce_write_rate_limit(int(ident.user_id))
    return admin_users_router.admin_user_restrict(
        tg_user_id=int(tg_user_id),
        payload=payload,
        request=request,
        admin=_mini_to_admin_identity(ident),
        db=db,
    )


@router.post("/admin/users/{tg_user_id}/unrestrict")
def mini_admin_user_unrestrict(
    tg_user_id: int,
    payload: admin_users_router.UnrestrictIn,
    request: Request,
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
    db: Session = Depends(get_db),
):
    _mini_require_user_role(ident)
    enforce_write_rate_limit(int(ident.user_id))
    return admin_users_router.admin_user_unrestrict(
        tg_user_id=int(tg_user_id),
        payload=payload,
        request=request,
        admin=_mini_to_admin_identity(ident),
        db=db,
    )


@router.post("/admin/users/{tg_user_id}/wallet-adjust")
def mini_admin_user_wallet_adjust(
    tg_user_id: int,
    payload: admin_users_router.WalletAdjustIn,
    request: Request,
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
    db: Session = Depends(get_db),
):
    _mini_require_finance_role(ident)
    enforce_write_rate_limit(int(ident.user_id))
    return admin_users_router.admin_user_wallet_adjust(
        tg_user_id=int(tg_user_id),
        payload=payload,
        request=request,
        admin=_mini_to_admin_identity(ident),
        db=db,
    )


@router.post("/admin/users/{tg_user_id}/notify")
def mini_admin_user_notify(
    tg_user_id: int,
    payload: admin_users_router.NotifyIn,
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
    db: Session = Depends(get_db),
):
    _mini_require_user_role(ident)
    enforce_write_rate_limit(int(ident.user_id))
    return admin_users_router.admin_user_notify(
        tg_user_id=int(tg_user_id),
        payload=payload,
        admin=_mini_to_admin_identity(ident),
        db=db,
    )


@router.post("/admin/users/{tg_user_id}/compose-message")
def mini_admin_user_compose_message(
    tg_user_id: int,
    payload: admin_users_router.ComposeIn,
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
    db: Session = Depends(get_db),
):
    _mini_require_finance_or_game_role(ident)
    return admin_users_router.admin_user_compose_message(
        tg_user_id=int(tg_user_id),
        payload=payload,
        admin=_mini_to_admin_identity(ident),
        db=db,
    )


@router.get("/admin/games/create-options", response_model=MiniAdminCreateOptionsOut)
def mini_admin_create_options(
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
):
    _mini_require_game_role(ident)
    topics = [
        MiniAdminCreateTopicOut(key=key, title=title, topic_id=int(topic_id))
        for key, title, topic_id in _mini_configured_game_topics()
    ]
    return MiniAdminCreateOptionsOut(
        group_id=_mini_default_group_id(),
        topics=topics,
        enforce_topic=bool(topics),
    )


@router.get("/admin/games")
def mini_admin_games(
    status: str | None = Query(default="LOBBY|RUNNING"),
    tg_group_id: int | None = Query(default=None),
    limit: int = Query(default=40, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
    db: Session = Depends(get_db),
):
    _mini_require_game_role(ident)
    statuses = _parse_status_filter(status)
    where = [Game.status.in_(statuses)]
    if tg_group_id is not None:
        where.append(Game.tg_group_id == int(tg_group_id))
    if not ident.is_super_admin:
        where.append(Game.admin_user_id == int(ident.user_id))

    total = db.execute(
        select(func.count()).select_from(Game).where(*where)
    ).scalar_one()
    rows = (
        db.execute(
            select(Game)
            .where(*where)
            .order_by(Game.id.desc())
            .limit(int(limit))
            .offset(int(offset))
        )
        .scalars()
        .all()
    )
    items: list[dict[str, Any]] = []
    for g, game_out in zip(rows, _game_list_items(db, rows)):
        url, updated_at = _read_game_live_link(db, game_id=int(g.id))
        item = game_out.model_dump()
        item["admin_user_id"] = int(g.admin_user_id)
        item["can_manage"] = bool(ident.is_super_admin or int(g.admin_user_id) == int(ident.user_id))
        item["live_link_url"] = url
        item["live_link_updated_at"] = updated_at
        items.append(item)

    return {
        "total": int(total or 0),
        "limit": int(limit),
        "offset": int(offset),
        "items": items,
        "server_now": datetime.now(timezone.utc).isoformat(),
    }


@router.post("/admin/games/create")
def mini_admin_create_game(
    payload: MiniAdminCreateGameIn,
    request: Request,
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
    db: Session = Depends(get_db),
):
    _mini_require_game_role(ident)
    idem_key = str(payload.idempotency_key or "").strip()
    if len(idem_key) < 6:
        raise HTTPException(status_code=400, detail="کلید یکتای عملیات نامعتبر است.")

    # app_settings.k is intentionally short in production; keep this idempotency key below the DB column limit.
    idem_digest = hashlib.sha256(idem_key.encode("utf-8")).hexdigest()[:40]
    idem_setting_key = f"mini_acg:{idem_digest}"
    existing = _setting_get_json(db, idem_setting_key)
    if isinstance(existing, dict):
        game_id_raw = existing.get("game_id")
        try:
            game_id = int(game_id_raw)
        except Exception:
            game_id = 0
        if game_id > 0:
            g = db.execute(select(Game).where(Game.id == game_id)).scalar_one_or_none()
            if g is not None:
                return {
                    "ok": True,
                    "game": _to_game_out(g),
                    "idempotent": True,
                    "reused_active": bool(existing.get("reused_active", False)),
                    "requested_card_price": int(payload.card_price),
                }

    source_game = None
    if payload.source_game_id is not None:
        source_game = _mini_require_game_manage_access(db, int(payload.source_game_id), ident)

    tg_group_id = payload.tg_group_id
    if tg_group_id is None and source_game is not None:
        tg_group_id = int(source_game.tg_group_id)
    if tg_group_id is None:
        tg_group_id = _mini_default_group_id()
    if tg_group_id is None:
        raise HTTPException(
            status_code=400,
            detail="شناسه گروه بازی مشخص نیست. مقدار USER_FORUM_CHAT_ID یا DEFAULT_TG_GROUP_ID را تنظیم کنید.",
        )
    # Telegram supergroup/chat IDs are usually negative; only zero is invalid.
    if int(tg_group_id) == 0:
        raise HTTPException(status_code=400, detail="شناسه گروه بازی نامعتبر است.")

    tg_topic_id = payload.tg_topic_id
    if tg_topic_id is None and source_game is not None and source_game.tg_topic_id is not None:
        tg_topic_id = int(source_game.tg_topic_id)
    if tg_topic_id is not None and int(tg_topic_id) <= 0:
        raise HTTPException(status_code=400, detail="شناسه تاپیک نامعتبر است.")

    configured_topics = _mini_configured_game_topics()
    allowed_topic_ids = {int(topic_id) for _, _, topic_id in configured_topics}
    if source_game is None and allowed_topic_ids:
        if tg_topic_id is None:
            raise HTTPException(status_code=400, detail="ابتدا یکی از تاپیک‌های بازی را انتخاب کنید.")
        if int(tg_topic_id) not in allowed_topic_ids:
            raise HTTPException(status_code=400, detail="این تاپیک در تنظیمات ربات برای بازی تعریف نشده است.")

    card_price = int(payload.card_price)
    if card_price <= 0:
        raise HTTPException(status_code=400, detail="مبلغ کارت باید بیشتر از صفر باشد.")

    active = _mini_find_active_game(
        db,
        tg_group_id=int(tg_group_id),
        tg_topic_id=int(tg_topic_id) if tg_topic_id is not None else None,
    )
    if active is not None:
        _setting_set_json(
            db,
            idem_setting_key,
            {"game_id": int(active.id), "created_by": int(ident.user_id), "reused_active": True},
        )
        AdminAuditService.record(
            db,
            admin=_mini_to_admin_identity(ident),
            action="game.create",
            target_type="game",
            target_id=int(active.id),
            request=request,
            details={
                "game_id": int(active.id),
                "tg_group_id": int(active.tg_group_id),
                "tg_topic_id": int(active.tg_topic_id) if active.tg_topic_id is not None else None,
                "card_price": int(active.card_price),
                "commission_rate": float(active.commission_rate or 0),
                "requested_card_price": int(card_price),
                "requested_commission_rate": float(payload.commission_rate),
                "status": str(active.status),
                "reused_active": True,
                "idempotency_key": idem_key,
            },
        )
        db.commit()
        return {
            "ok": True,
            "game": _to_game_out(active),
            "idempotent": False,
            "reused_active": True,
            "requested_card_price": int(card_price),
        }

    g = GameService.create_game(
        db=db,
        admin_user_id=int(ident.user_id),
        tg_group_id=int(tg_group_id),
        tg_topic_id=int(tg_topic_id) if tg_topic_id is not None else None,
        card_price=int(card_price),
        commission_rate=float(payload.commission_rate),
    )
    db.flush()
    _setting_set_json(
        db,
        idem_setting_key,
        {"game_id": int(g.id), "created_by": int(ident.user_id), "reused_active": False},
    )
    AdminAuditService.record(
        db,
        admin=_mini_to_admin_identity(ident),
        action="game.create",
        target_type="game",
        target_id=int(g.id),
        request=request,
        details={
            "game_id": int(g.id),
            "tg_group_id": int(g.tg_group_id),
            "tg_topic_id": int(g.tg_topic_id) if g.tg_topic_id is not None else None,
            "card_price": int(g.card_price),
            "commission_rate": float(g.commission_rate or 0),
            "status": str(g.status),
            "reused_active": False,
            "source_game_id": int(payload.source_game_id) if payload.source_game_id is not None else None,
            "idempotency_key": idem_key,
        },
    )
    db.commit()
    db.refresh(g)
    notice_sent = False
    try:
        notice_sent = _mini_send_game_created_notice(game=g)
    except Exception:
        log.exception("failed to send mini game-created announcement for game_id=%s", int(g.id))
    try:
        _mini_mark_created_event_notice_sent(db, game_id=int(g.id), sent=bool(notice_sent))
        if notice_sent:
            db.commit()
    except Exception:
        log.exception("failed to mark mini game-created notice flag for game_id=%s", int(g.id))
    return {
        "ok": True,
        "game": _to_game_out(g),
        "idempotent": False,
        "reused_active": False,
        "requested_card_price": int(card_price),
    }


@router.post("/admin/games/{game_id}/start")
def mini_admin_start_game(
    game_id: int,
    payload: MiniAdminActionIn,
    request: Request,
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
    db: Session = Depends(get_db),
):
    _mini_require_game_manage_access(db, int(game_id), ident)
    before = db.execute(select(Game.status).where(Game.id == int(game_id))).scalar_one_or_none()
    game = GameService.start_game(
        db=db,
        game_id=int(game_id),
        admin_user_id=int(ident.user_id),
        idempotency_key=str(payload.idempotency_key),
        can_manage_any=bool(ident.is_super_admin),
    )
    AdminAuditService.record(
        db,
        admin=_mini_to_admin_identity(ident),
        action="game.start",
        target_type="game",
        target_id=int(game.id),
        request=request,
        details={
            "game_id": int(game.id),
            "status_before": str(before) if before is not None else None,
            "status_after": str(game.status),
            "sold_amount": int(game.sold_amount),
            "prize_pool": int(game.prize_pool),
            "col_prize_amount": int(game.col_prize_amount),
            "row_prize_amount": int(game.row_prize_amount),
            "idempotency_key": str(payload.idempotency_key),
        },
    )
    db.commit()
    db.refresh(game)
    return {"ok": True, "game": _to_game_out(game)}


@router.post("/admin/games/{game_id}/call")
def mini_admin_call_number(
    game_id: int,
    payload: MiniAdminCallIn,
    request: Request,
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
    db: Session = Depends(get_db),
):
    _mini_require_game_manage_access(db, int(game_id), ident)
    out = GameService.call_number(
        db=db,
        game_id=int(game_id),
        number=int(payload.number),
        admin_user_id=int(ident.user_id),
        idempotency_key=str(payload.idempotency_key),
        can_manage_any=bool(ident.is_super_admin),
    )
    AdminAuditService.record(
        db,
        admin=_mini_to_admin_identity(ident),
        action="game.call",
        target_type="game",
        target_id=int(game_id),
        request=request,
        details={
            "game_id": int(game_id),
            "number": int(payload.number),
            "called_count": int(out.get("called_count") or 0),
            "col_paid": int(out.get("col_paid") or 0),
            "row_paid": int(out.get("row_paid") or 0),
            "row_winner_user_ids": [int(x) for x in (out.get("row_winner_user_ids") or [])],
            "row_winner_card_ids": [int(x) for x in (out.get("row_winner_card_ids") or [])],
            "idempotency_key": str(payload.idempotency_key),
        },
    )
    db.commit()
    return {"ok": True, "result": out}


@router.get("/admin/games/{game_id}/draw-mode")
def mini_admin_draw_mode_state(
    game_id: int,
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
    db: Session = Depends(get_db),
):
    _mini_require_game_manage_access(db, int(game_id), ident)
    return GameDrawModeService.state(db, int(game_id))


@router.put("/admin/games/{game_id}/draw-mode")
def mini_admin_set_draw_mode(
    game_id: int,
    payload: MiniAdminDrawModeIn,
    request: Request,
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
    db: Session = Depends(get_db),
):
    _mini_require_game_manage_access(db, int(game_id), ident)
    max_number = int(GameService._get_setting(db, GameService.KEY_MAX_NUMBER, 90))
    try:
        state = GameDrawModeService.select_mode(
            db,
            game_id=int(game_id),
            admin_user_id=int(ident.user_id),
            draw_mode=str(payload.draw_mode),
            interval_seconds=payload.interval_seconds,
            max_number=max_number,
            can_manage_any=bool(ident.is_super_admin),
        )
        AdminAuditService.record(
            db,
            admin=_mini_to_admin_identity(ident),
            action="game.draw_mode.select",
            target_type="game",
            target_id=int(game_id),
            request=request,
            details={
                "game_id": int(game_id),
                "draw_mode": state.get("draw_mode"),
                "interval_seconds": state.get("interval_seconds"),
                "sequence_commitment": state.get("sequence_commitment"),
                "locked": bool(state.get("locked")),
            },
        )
        db.commit()
        return state
    except HTTPException:
        db.rollback()
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"انتخاب روش شماره‌خوانی ناموفق بود: {exc}")


@router.get("/admin/games/{game_id}/auto-draw")
def mini_admin_auto_draw_state(
    game_id: int,
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
    db: Session = Depends(get_db),
):
    _mini_require_game_manage_access(db, int(game_id), ident)
    return GameAutoDrawService.get(db, int(game_id))


@router.post("/admin/games/{game_id}/auto-draw/start")
def mini_admin_auto_draw_start(
    game_id: int,
    payload: MiniAdminAutoDrawStartIn,
    request: Request,
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
    db: Session = Depends(get_db),
):
    _mini_require_game_manage_access(db, int(game_id), ident)
    if int(payload.interval_seconds) not in AUTO_DRAW_INTERVALS:
        raise HTTPException(status_code=400, detail="فاصله اعلام اعداد نامعتبر است.")
    max_number = int(GameService._get_setting(db, GameService.KEY_MAX_NUMBER, 90))
    state = GameAutoDrawService.start(
        db,
        game_id=int(game_id),
        admin_user_id=int(ident.user_id),
        interval_seconds=int(payload.interval_seconds),
        max_number=max_number,
        can_manage_any=bool(ident.is_super_admin),
    )
    _audit_auto_draw(
        db,
        ident=ident,
        request=request,
        game_id=game_id,
        action="start",
        state=state,
    )
    db.commit()
    return {"ok": True, "auto_draw": state}


@router.post("/admin/games/{game_id}/auto-draw/pause")
def mini_admin_auto_draw_pause(
    game_id: int,
    request: Request,
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
    db: Session = Depends(get_db),
):
    _mini_require_game_manage_access(db, int(game_id), ident)
    state = GameAutoDrawService.pause(
        db,
        game_id=int(game_id),
        admin_user_id=int(ident.user_id),
        can_manage_any=bool(ident.is_super_admin),
    )
    _audit_auto_draw(db, ident=ident, request=request, game_id=game_id, action="pause", state=state)
    db.commit()
    return {"ok": True, "auto_draw": state}


@router.post("/admin/games/{game_id}/auto-draw/resume")
def mini_admin_auto_draw_resume(
    game_id: int,
    request: Request,
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
    db: Session = Depends(get_db),
):
    _mini_require_game_manage_access(db, int(game_id), ident)
    max_number = int(GameService._get_setting(db, GameService.KEY_MAX_NUMBER, 90))
    state = GameAutoDrawService.resume(
        db,
        game_id=int(game_id),
        admin_user_id=int(ident.user_id),
        max_number=max_number,
        can_manage_any=bool(ident.is_super_admin),
    )
    _audit_auto_draw(db, ident=ident, request=request, game_id=game_id, action="resume", state=state)
    db.commit()
    return {"ok": True, "auto_draw": state}


@router.post("/admin/games/{game_id}/auto-draw/stop")
def mini_admin_auto_draw_stop(
    game_id: int,
    request: Request,
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
    db: Session = Depends(get_db),
):
    _mini_require_game_manage_access(db, int(game_id), ident)
    state = GameAutoDrawService.stop(
        db,
        game_id=int(game_id),
        admin_user_id=int(ident.user_id),
        can_manage_any=bool(ident.is_super_admin),
    )
    _audit_auto_draw(db, ident=ident, request=request, game_id=game_id, action="stop", state=state)
    db.commit()
    return {"ok": True, "auto_draw": state}


@router.post("/admin/games/{game_id}/undo-last-call")
def mini_admin_undo_call(
    game_id: int,
    payload: MiniAdminActionIn,
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
    db: Session = Depends(get_db),
):
    _mini_require_game_manage_access(db, int(game_id), ident)
    out = GameService.undo_last_call(
        db=db,
        game_id=int(game_id),
        admin_user_id=int(ident.user_id),
        idempotency_key=str(payload.idempotency_key),
        can_manage_any=bool(ident.is_super_admin),
    )
    db.commit()
    return {"ok": True, "result": out}


@router.post("/admin/games/{game_id}/close-lobby")
def mini_admin_close_lobby(
    game_id: int,
    payload: MiniAdminCloseLobbyIn,
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
    db: Session = Depends(get_db),
):
    _mini_require_game_role(ident)
    # Lock and refresh before checking status: a concurrent close must see the
    # committed ENDED state even if the request has an older read snapshot.
    locked = db.execute(
        select(Game).where(Game.id == int(game_id))
        .with_for_update().execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if locked is None:
        raise HTTPException(status_code=404, detail="game not found")
    if not ident.is_super_admin and int(locked.admin_user_id) != int(ident.user_id):
        raise HTTPException(status_code=403, detail="فقط ادمین همین بازی می‌تواند این بازی را مدیریت کند.")

    cancel_reason = str(payload.cancel_reason or "").strip()
    if len(cancel_reason) < 3:
        raise HTTPException(status_code=400, detail="cancel_reason is required")
    was_lobby = str(locked.status) == "LOBBY"
    game = GameService.close_lobby_game(
        db=db,
        game_id=int(game_id),
        admin_user_id=int(ident.user_id),
        idempotency_key=str(payload.idempotency_key),
        cancel_reason=cancel_reason,
        can_manage_any=bool(ident.is_super_admin),
    )
    # Use a current read for the cancellation event in both the first call
    # and concurrent replays. A normally finished game is not a cancellation.
    event = db.execute(
        select(GameEvent).where(
            GameEvent.game_id == int(game_id),
            GameEvent.kind == "GAME_LOBBY_CLOSED",
        ).order_by(GameEvent.id.desc()).limit(1).with_for_update()
    ).scalar_one_or_none()
    if event is None or not isinstance(event.payload_json, dict):
        if was_lobby:
            raise HTTPException(status_code=500, detail="lobby close event not recorded")
        raise HTTPException(status_code=409, detail="game was not cancelled in lobby")

    refund_payload = dict(event.payload_json)
    if was_lobby:
        AdminAuditService.record(
            db,
            admin=_mini_to_admin_identity(ident),
            action="game.lobby.close",
            target_type="game",
            target_id=int(game_id),
            details={
                "cancel_reason": refund_payload.get("cancel_reason"),
                "refund_total": int(refund_payload.get("refund_total", 0) or 0),
                "refund_users_count": int(refund_payload.get("refund_users_count", 0) or 0),
            },
        )

    # Commit money, game state and audit before telling any player that a refund
    # happened. Notification is best-effort, in a separate transaction.
    db.commit()

    notify_stats = {
        "notified_ok": 0,
        "notify_failed": 0,
        "no_tg_count": 0,
        "refund_total": int(refund_payload.get("refund_total", 0) or 0),
        "refund_users_count": int(refund_payload.get("refund_users_count", 0) or 0),
        "notification_status_unknown": True,
    }
    try:
        # Serialize normal simultaneous notification attempts using the
        # game row; the existing persistent marker handles committed replays.
        db.execute(
            select(Game).where(Game.id == int(game_id))
            .with_for_update().execution_options(populate_existing=True)
        ).scalar_one()
        stats = _mini_notify_lobby_cancel_refunds(
            db,
            game_id=int(game_id),
            cancel_reason=str(refund_payload.get("cancel_reason") or ""),
        )
        db.commit()
        notify_stats = {**stats, "notification_status_unknown": False}
    except Exception:
        db.rollback()
        log.exception("failed to notify users for committed lobby-close refunds game_id=%s", int(game_id))

    db.refresh(game)
    return {"ok": True, "game": _to_game_out(game), "refund_notify": notify_stats}


@router.get("/admin/games/{game_id}/live-link")
def mini_admin_get_live_link(
    game_id: int,
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
    db: Session = Depends(get_db),
):
    _mini_require_game_manage_access(db, int(game_id), ident)
    url, updated_at = _read_game_live_link(db, game_id=int(game_id))
    participants_count = db.execute(
        select(func.count(func.distinct(GameCard.user_id))).where(GameCard.game_id == int(game_id))
    ).scalar_one()
    return {
        "game_id": int(game_id),
        "url": url,
        "updated_at": updated_at,
        "participants_count": int(participants_count or 0),
    }


@router.get("/admin/games/{game_id}/cards/{card_id}")
def mini_admin_get_game_card(
    game_id: int,
    card_id: int,
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
    db: Session = Depends(get_db),
):
    game = _mini_require_game_manage_access(db, int(game_id), ident)
    row = db.execute(
        select(GameCard, User)
        .join(User, User.id == GameCard.user_id)
        .where(
            GameCard.game_id == int(game_id),
            GameCard.id == int(card_id),
        )
    ).first()
    if not row:
        raise HTTPException(status_code=404, detail="کارت موردنظر در این بازی پیدا نشد.")

    card, user = row
    display_name = " ".join(
        part
        for part in [
            str(getattr(user, "first_name", "") or "").strip(),
            str(getattr(user, "last_name", "") or "").strip(),
        ]
        if part
    )
    return {
        "game_id": int(game.id),
        "game_status": str(game.status),
        "display_code": game.display_code, "display_serial": card.display_serial,
        "card_id": int(card.id),
        "fingerprint": str(card.fingerprint),
        "numbers": read_card_cells(card.numbers_json, card_id=card.id, fingerprint=card.fingerprint,
                                   layout=game.card_layout_version),
        "created_at": str(card.created_at) if card.created_at else None,
        "user": {
            "user_id": int(user.id),
            "tg_user_id": int(user.tg_user_id),
            "username": str(user.username) if user.username else None,
            "display_name": display_name or None,
        },
    }


@router.put("/admin/games/{game_id}/live-link")
def mini_admin_set_live_link(
    game_id: int,
    payload: MiniAdminLiveLinkIn,
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
    db: Session = Depends(get_db),
):
    _mini_require_game_manage_access(db, int(game_id), ident)
    url = _normalize_live_url(payload.url)
    now = datetime.utcnow().isoformat(timespec="seconds")
    _setting_set_json(
        db,
        _game_live_link_setting_key(int(game_id)),
        {
            "url": url,
            "updated_by": int(ident.user_id),
            "updated_at": now,
        },
    )
    db.commit()
    return {"ok": True, "game_id": int(game_id), "url": url, "updated_at": now}


@router.post("/admin/games/{game_id}/live-link/send")
def mini_admin_send_live_link(
    game_id: int,
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
    db: Session = Depends(get_db),
):
    _ = _mini_require_game_manage_access(db, int(game_id), ident)
    url, updated_at = _read_game_live_link(db, game_id=int(game_id))
    if not url:
        raise HTTPException(status_code=400, detail="live_url is required")

    rows = db.execute(
        select(
            User.id,
            User.tg_user_id,
            func.count(GameCard.id).label("cards_count"),
        )
        .select_from(GameCard)
        .join(User, User.id == GameCard.user_id)
        .where(GameCard.game_id == int(game_id))
        .group_by(User.id, User.tg_user_id)
    ).all()

    participants_count = len(rows)
    notified_ok = 0
    notify_failed = 0
    no_tg_count = 0
    failed_tg_ids: list[int] = []

    safe_url = html_escape(str(url), quote=True)
    for row in rows:
        tg_user_id = int(row.tg_user_id or 0)
        cards_count = int(row.cards_count or 0)
        if tg_user_id <= 0:
            no_tg_count += 1
            continue

        text = (
            "🎥 <b>لینک پخش زنده بازی آماده است</b>\n\n"
            f"🎮 بازی: <b>#{int(game_id)}</b>\n"
            f"🃏 تعداد کارت‌های شما در این بازی: <b>{cards_count}</b>\n\n"
            "برای مشاهده پخش زنده روی لینک زیر بزنید:\n"
            f'<a href="{safe_url}">مشاهده پخش زنده بازی #{int(game_id)}</a>\n\n'
            "این لینک فقط برای بازیکنانی ارسال شده که در همین بازی کارت خریداری کرده‌اند."
        )

        delivered = False
        for _ in range(3):
            if _mini_send_topic_message(chat_id=tg_user_id, topic_id=None, text=text):
                delivered = True
                break

        if delivered:
            notified_ok += 1
        else:
            notify_failed += 1
            if len(failed_tg_ids) < 10:
                failed_tg_ids.append(tg_user_id)

    return {
        "ok": True,
        "game_id": int(game_id),
        "url": str(url),
        "updated_at": updated_at,
        "participants_count": int(participants_count),
        "notified_ok": int(notified_ok),
        "notify_failed": int(notify_failed),
        "no_tg_count": int(no_tg_count),
        "failed_tg_ids": failed_tg_ids,
    }


@router.delete("/admin/games/{game_id}/live-link")
def mini_admin_clear_live_link(
    game_id: int,
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
    db: Session = Depends(get_db),
):
    _mini_require_game_manage_access(db, int(game_id), ident)
    now = datetime.utcnow().isoformat(timespec="seconds")
    _setting_set_json(
        db,
        _game_live_link_setting_key(int(game_id)),
        {
            "url": "",
            "updated_by": int(ident.user_id),
            "updated_at": now,
        },
    )
    db.commit()
    return {"ok": True, "game_id": int(game_id), "url": None, "updated_at": now}


@router.get("/admin/crypto/deposits", response_model=CryptoDepositListOut)
def mini_admin_list_crypto_deposits(
    status: str | None = Query(default="NEEDS_REVIEW"),
    limit: int = Query(default=40, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
    db: Session = Depends(get_db),
):
    _mini_require_finance_role(ident)
    query = select(CryptoDepositRequest)
    count_query = select(func.count(CryptoDepositRequest.id))
    if status:
        normalized = str(status).strip().upper()
        query = query.where(CryptoDepositRequest.status == normalized)
        count_query = count_query.where(CryptoDepositRequest.status == normalized)
    total = db.execute(count_query).scalar_one()
    rows = db.execute(
        query.order_by(CryptoDepositRequest.id.desc()).offset(int(offset)).limit(int(limit))
    ).scalars().all()
    return CryptoDepositListOut(
        total=int(total or 0),
        limit=int(limit),
        offset=int(offset),
        items=[CryptoDepositOut(**crypto_deposit_dict(row)) for row in rows],
    )


@router.post("/admin/crypto/deposits/{invoice_id}/approve", response_model=CryptoDepositOut)
def mini_admin_approve_crypto_deposit(
    invoice_id: int,
    request: Request,
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
    db: Session = Depends(get_db),
):
    _mini_require_finance_role(ident)
    try:
        invoice, tx = CryptoDepositService.approve_review(db, invoice_id=int(invoice_id))
        invoice.admin_notified_at = datetime.utcnow()
        AdminAuditService.record(
            db,
            admin=_mini_to_admin_identity(ident),
            action="crypto.deposit.approve",
            target_type="crypto_deposit_request",
            target_id=int(invoice.id),
            request=request,
            details={
                "user_id": int(invoice.user_id),
                "amount_toman": int(invoice.amount_toman),
                "tx_hash": invoice.tx_hash,
                "wallet_tx_id": int(tx.id),
            },
        )
        db.commit()
        db.refresh(invoice)
        return CryptoDepositOut(**crypto_deposit_dict(invoice))
    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise HTTPException(status_code=500, detail="تایید واریز ارز دیجیتال ناموفق بود.")


@router.post("/admin/crypto/deposits/{invoice_id}/reject", response_model=CryptoDepositOut)
def mini_admin_reject_crypto_deposit(
    invoice_id: int,
    payload: CryptoAdminRejectIn,
    request: Request,
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
    db: Session = Depends(get_db),
):
    _mini_require_finance_role(ident)
    try:
        invoice = CryptoDepositService.reject_review(
            db,
            invoice_id=int(invoice_id),
            reason=payload.reason,
        )
        invoice.admin_notified_at = datetime.utcnow()
        AdminAuditService.record(
            db,
            admin=_mini_to_admin_identity(ident),
            action="crypto.deposit.reject",
            target_type="crypto_deposit_request",
            target_id=int(invoice.id),
            request=request,
            details={
                "user_id": int(invoice.user_id),
                "amount_toman": int(invoice.amount_toman),
                "tx_hash": invoice.tx_hash,
                "reason": invoice.failure_reason,
            },
        )
        db.commit()
        db.refresh(invoice)
        return CryptoDepositOut(**crypto_deposit_dict(invoice))
    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise HTTPException(status_code=500, detail="رد واریز ارز دیجیتال ناموفق بود.")


@router.get("/admin/deposits")
def mini_admin_list_deposits(
    status: str | None = Query(default="PENDING_REVIEW"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
    db: Session = Depends(get_db),
):
    _mini_require_finance_role(ident)
    query = (
        select(DepositRequest, User)
        .join(User, User.id == DepositRequest.user_id)
        .order_by(DepositRequest.id.desc())
    )
    if status:
        s = str(status).strip().upper()
        if s != "ALL":
            query = query.where(DepositRequest.status == s)

    total = db.execute(
        select(func.count()).select_from(query.subquery())
    ).scalar_one()
    rows = db.execute(query.limit(int(limit)).offset(int(offset))).all()

    items: list[dict[str, Any]] = []
    for dr, user in rows:
        destination_id, destination_title = _read_request_destination(db, request_id=int(dr.id))
        items.append(
            {
                "id": int(dr.id),
                "user_id": int(dr.user_id),
                "tg_user_id": int(user.tg_user_id) if user and user.tg_user_id is not None else None,
                "tg_username": str(user.username) if user and user.username else None,
                "amount": int(dr.amount),
                "status": str(dr.status),
                "rejection_reason": str(dr.rejection_reason or "") or None,
                "receipt_uploaded": bool(dr.receipt_path or dr.receipt_file_id),
                "receipt_url": f"/mini-api/admin/deposits/{int(dr.id)}/receipt",
                "destination_id": destination_id,
                "destination_title": destination_title,
                "created_at": str(dr.created_at) if dr.created_at else None,
            }
        )

    return {"total": int(total or 0), "limit": int(limit), "offset": int(offset), "items": items}


@router.get("/admin/deposits/{deposit_id}/receipt")
def mini_admin_get_deposit_receipt(
    deposit_id: int,
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
    db: Session = Depends(get_db),
):
    _mini_require_finance_role(ident)
    dr = db.execute(
        select(DepositRequest).where(DepositRequest.id == int(deposit_id))
    ).scalar_one_or_none()
    if not dr:
        raise HTTPException(status_code=404, detail="deposit_request not found")
    p = Path(str(dr.receipt_path or "")).expanduser()
    if not p.exists() or not p.is_file():
        raise HTTPException(status_code=404, detail="receipt file not found")
    suffix = p.suffix.lower()
    media_type = {
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".webp": "image/webp",
        ".pdf": "application/pdf",
    }.get(suffix, "application/octet-stream")
    return FileResponse(str(p.resolve()), media_type=media_type, filename=f"deposit_{int(deposit_id)}_receipt{suffix or ''}")


@router.post("/admin/deposits/{deposit_id}/approve")
def mini_admin_approve_deposit(
    deposit_id: int,
    payload: MiniAdminDepositApproveIn,
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
    db: Session = Depends(get_db),
):
    _mini_require_finance_role(ident)
    dr, tx = FinanceService.approve_deposit(
        db=db,
        deposit_id=int(deposit_id),
        admin_user_id=int(ident.user_id),
        idempotency_key=str(payload.idempotency_key),
    )
    deposit_id_int = int(dr.id)
    wallet_tx_id = int(tx.id)
    db.commit()
    notify_result = _mini_notify_deposit_final_to_user(db, deposit_id=deposit_id_int, approved=True)
    return {
        "ok": True,
        "deposit_id": deposit_id_int,
        "status": "APPROVED",
        "wallet_tx_id": wallet_tx_id,
        "user_notify": notify_result,
    }


@router.post("/admin/deposits/{deposit_id}/reject")
def mini_admin_reject_deposit(
    deposit_id: int,
    payload: MiniAdminDepositRejectIn,
    request: Request,
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
    db: Session = Depends(get_db),
):
    _mini_require_finance_role(ident)
    reason = str(payload.reason or "").strip()
    if len(reason) < 3 or len(reason) > 500:
        raise HTTPException(status_code=400, detail="دلیل رد واریز باید بین ۳ تا ۵۰۰ کاراکتر باشد.")

    # Lock and reject only a pending request. The reason and audit must be
    # committed atomically with the status; no wallet transaction is created.
    dr = FinanceService.reject_deposit(
        db=db,
        deposit_id=int(deposit_id),
        admin_user_id=int(ident.user_id),
    )
    dr.rejection_reason = reason
    dr.reviewed_at = datetime.utcnow()
    AdminAuditService.record(
        db,
        admin=_mini_to_admin_identity(ident),
        action="deposit.reject",
        target_type="deposit_request",
        target_id=int(dr.id),
        request=request,
        details={
            "deposit_id": int(dr.id),
            "user_id": int(dr.user_id),
            "amount": int(dr.amount),
            "status": str(dr.status),
            "reason": reason,
        },
    )
    deposit_id_int = int(dr.id)
    db.commit()

    # Telegram failure never retries the financial operation. The reason is
    # available durably in deposit_requests and the admin audit history.
    notify_result = _mini_notify_deposit_final_to_user(
        db,
        deposit_id=deposit_id_int,
        approved=False,
        reason=reason,
    )
    return {
        "ok": True,
        "deposit_id": deposit_id_int,
        "status": "REJECTED",
        "rejection_reason": reason,
        "user_notify": notify_result,
    }

@router.get("/admin/withdraws")
def mini_admin_list_withdraws(
    status: str | None = Query(default="PENDING|APPROVED"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
    db: Session = Depends(get_db),
):
    _mini_require_finance_role(ident)
    query = (
        select(WithdrawRequest, User)
        .join(User, User.id == WithdrawRequest.user_id)
        .order_by(WithdrawRequest.id.desc())
    )

    raw = str(status or "").strip().upper().replace(",", "|")
    if raw and raw != "ALL":
        allowed = {"PENDING", "APPROVED", "PAID", "REJECTED"}
        selected = [x.strip() for x in raw.split("|") if x.strip()]
        for s in selected:
            if s not in allowed:
                raise HTTPException(status_code=400, detail=f"invalid withdraw status: {s}")
        if selected:
            query = query.where(WithdrawRequest.status.in_(selected))

    total = db.execute(
        select(func.count()).select_from(query.subquery())
    ).scalar_one()
    rows = db.execute(query.limit(int(limit)).offset(int(offset))).all()

    items: list[dict[str, Any]] = []
    for wr, user in rows:
        items.append(
            {
                "id": int(wr.id),
                "user_id": int(wr.user_id),
                "tg_user_id": int(user.tg_user_id) if user and user.tg_user_id is not None else None,
                "tg_username": str(user.username) if user and user.username else None,
                "amount": int(wr.amount),
                "status": str(wr.status),
                "full_name": str(wr.full_name),
                "card_number": str(wr.card_number),
                "iban": str(wr.iban or ""),
                "account_number": str(wr.account_number or ""),
                "paid_tracking": str(wr.paid_tracking or ""),
                "rejection_reason": str(wr.rejection_reason or ""),
                "created_at": str(wr.created_at) if wr.created_at else None,
            }
        )

    return {"total": int(total or 0), "limit": int(limit), "offset": int(offset), "items": items}


@router.get("/admin/withdraws/{withdraw_id}/wallet-status")
def mini_admin_withdraw_wallet_status(
    withdraw_id: int,
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
    db: Session = Depends(get_db),
):
    _mini_require_finance_role(ident)
    wr = db.execute(
        select(WithdrawRequest).where(WithdrawRequest.id == int(withdraw_id))
    ).scalar_one_or_none()
    if not wr:
        raise HTTPException(status_code=404, detail="withdraw_request not found")

    user = db.get(User, int(wr.user_id))
    wallet_balance_raw = db.execute(
        select(Wallet.balance).where(Wallet.user_id == int(wr.user_id))
    ).scalar_one_or_none()
    wallet_balance = int(wallet_balance_raw or 0)

    pending_total_raw = db.execute(
        select(func.coalesce(func.sum(WithdrawRequest.amount), 0)).where(
            WithdrawRequest.user_id == int(wr.user_id),
            WithdrawRequest.status == "PENDING",
        )
    ).scalar_one()
    pending_total = int(pending_total_raw or 0)

    pending_other_raw = db.execute(
        select(func.coalesce(func.sum(WithdrawRequest.amount), 0)).where(
            WithdrawRequest.user_id == int(wr.user_id),
            WithdrawRequest.status == "PENDING",
            WithdrawRequest.id != int(wr.id),
        )
    ).scalar_one()
    pending_other = int(pending_other_raw or 0)

    request_amount = int(wr.amount or 0)
    available_for_this = max(0, int(wallet_balance) - int(pending_other))
    can_approve = str(wr.status).upper() == "PENDING" and available_for_this >= request_amount

    return {
        "ok": True,
        "withdraw_id": int(wr.id),
        "user_id": int(wr.user_id),
        "tg_user_id": int(user.tg_user_id) if user and user.tg_user_id is not None else None,
        "tg_username": str(user.username) if user and user.username else None,
        "status": str(wr.status),
        "request_amount": int(request_amount),
        "wallet_balance": int(wallet_balance),
        "pending_total": int(pending_total),
        "pending_other": int(pending_other),
        "available_for_this": int(available_for_this),
        "can_approve": bool(can_approve),
    }


@router.post("/admin/withdraws/{withdraw_id}/approve")
def mini_admin_approve_withdraw(
    withdraw_id: int,
    payload: MiniAdminWithdrawApproveIn,
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
    db: Session = Depends(get_db),
):
    _mini_require_finance_role(ident)
    wr, tx = FinanceService.approve_withdraw(
        db=db,
        withdraw_id=int(withdraw_id),
        admin_user_id=int(ident.user_id),
        idempotency_key=str(payload.idempotency_key),
    )
    db.commit()
    return {"ok": True, "withdraw_id": int(wr.id), "status": str(wr.status), "wallet_tx_id": int(tx.id)}


@router.post("/admin/withdraws/{withdraw_id}/proof")
def mini_admin_save_withdraw_proof(
    withdraw_id: int,
    payload: MiniAdminWithdrawProofIn,
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
    db: Session = Depends(get_db),
):
    _mini_require_finance_role(ident)
    enforce_write_rate_limit(int(ident.user_id))
    wr = db.execute(
        select(WithdrawRequest).where(WithdrawRequest.id == int(withdraw_id))
    ).scalar_one_or_none()
    if not wr:
        raise HTTPException(status_code=404, detail="withdraw_request not found")
    if str(wr.status) not in {"APPROVED", "PAID"}:
        raise HTTPException(status_code=400, detail="withdraw_request not approved")

    proof_text = str(payload.proof_text or "").strip()
    filename = str(payload.filename or "").strip()
    content_type = str(payload.content_type or "").strip().lower()
    raw_b64 = str(payload.data_base64 or "").strip()

    if not proof_text and not raw_b64:
        raise HTTPException(status_code=400, detail="withdraw proof is required")

    image_path: str | None = None
    image_filename: str | None = None
    image_content_type: str | None = None

    if raw_b64:
        if "," in raw_b64:
            raw_b64 = raw_b64.split(",", 1)[1]
        if not content_type.startswith("image/"):
            raise HTTPException(status_code=400, detail="withdraw proof image type is invalid")

        original_name = filename or "withdraw-proof.jpg"
        ext = os.path.splitext(original_name)[1].lower()
        if ext not in {".jpg", ".jpeg", ".png", ".webp"}:
            if content_type == "image/png":
                ext = ".png"
            elif content_type == "image/webp":
                ext = ".webp"
            else:
                ext = ".jpg"

        try:
            blob = base64.b64decode(raw_b64, validate=True)
        except Exception as exc:
            raise HTTPException(status_code=400, detail="withdraw proof image is invalid") from exc
        if not blob:
            raise HTTPException(status_code=400, detail="withdraw proof image is empty")
        if len(blob) > 6 * 1024 * 1024:
            raise HTTPException(status_code=400, detail="withdraw proof image is too large")

        proof_dir = Path(RECEIPTS_DIR)
        proof_dir.mkdir(parents=True, exist_ok=True)
        dest = proof_dir / f"withdraw_paid_{int(withdraw_id)}_{uuid4().hex}{ext}"
        with dest.open("wb") as out:
            out.write(blob)

        image_path = str(dest.resolve())
        image_filename = original_name
        image_content_type = content_type

    existing = _setting_get_json(db, _withdraw_paid_proof_setting_key(int(withdraw_id)))
    if not isinstance(existing, dict):
        existing = {}

    proof = {
        "proof_text": proof_text,
        "image_path": image_path or existing.get("image_path"),
        "image_filename": image_filename or existing.get("image_filename"),
        "image_content_type": image_content_type or existing.get("image_content_type"),
        "updated_at": datetime.utcnow().isoformat(),
        "updated_by": int(ident.user_id),
    }
    _setting_set_json(db, _withdraw_paid_proof_setting_key(int(withdraw_id)), proof)
    db.commit()

    return {
        "ok": True,
        "withdraw_id": int(withdraw_id),
        "proof_text": str(proof.get("proof_text") or ""),
        "image_uploaded": bool(proof.get("image_path")),
        "image_url": f"/mini-api/admin/withdraws/{int(withdraw_id)}/proof/file" if proof.get("image_path") else None,
    }


@router.get("/admin/withdraws/{withdraw_id}/proof")
def mini_admin_get_withdraw_proof(
    withdraw_id: int,
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
    db: Session = Depends(get_db),
):
    _mini_require_finance_role(ident)
    wr = db.execute(
        select(WithdrawRequest).where(WithdrawRequest.id == int(withdraw_id))
    ).scalar_one_or_none()
    if not wr:
        raise HTTPException(status_code=404, detail="withdraw_request not found")

    proof = _setting_get_json(db, _withdraw_paid_proof_setting_key(int(withdraw_id)))
    if not isinstance(proof, dict):
        proof = {}

    return {
        "ok": True,
        "withdraw_id": int(withdraw_id),
        "status": str(wr.status),
        "paid_tracking": str(wr.paid_tracking or ""),
        "proof_text": str(proof.get("proof_text") or ""),
        "image_uploaded": bool(proof.get("image_path")),
        "image_url": f"/mini-api/admin/withdraws/{int(withdraw_id)}/proof/file" if proof.get("image_path") else None,
        "updated_at": proof.get("updated_at"),
    }


@router.get("/admin/withdraws/{withdraw_id}/proof/file")
def mini_admin_get_withdraw_proof_file(
    withdraw_id: int,
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
    db: Session = Depends(get_db),
):
    _mini_require_finance_role(ident)
    proof = _setting_get_json(db, _withdraw_paid_proof_setting_key(int(withdraw_id)))
    if not isinstance(proof, dict):
        raise HTTPException(status_code=404, detail="withdraw proof not found")
    p = Path(str(proof.get("image_path") or "")).expanduser()
    if not p.exists() or not p.is_file():
        raise HTTPException(status_code=404, detail="withdraw proof file not found")
    return FileResponse(str(p.resolve()))




def _mini_multipart_field(name: str, value: str, boundary: str) -> bytes:
    return (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
        f"{value}\r\n"
    ).encode("utf-8")


def _mini_multipart_file(
    *,
    field_name: str,
    filename: str,
    content_type: str,
    data: bytes,
    boundary: str,
) -> bytes:
    head = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'
        f"Content-Type: {content_type}\r\n\r\n"
    ).encode("utf-8")
    return head + data + b"\r\n"


def _mini_image_content_type(path: Path) -> str:
    ext = path.suffix.lower()
    if ext == ".png":
        return "image/png"
    if ext == ".webp":
        return "image/webp"
    return "image/jpeg"


def _mini_send_photo_message(
    *,
    chat_id: int,
    photo_path: str,
    caption: str,
    parse_mode: str = "HTML",
) -> bool:
    bot_token = str(os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    if not bot_token or int(chat_id or 0) <= 0:
        return False

    p = Path(str(photo_path or "")).expanduser()
    if not p.exists() or not p.is_file():
        return False

    try:
        data = p.read_bytes()
    except Exception:
        return False
    if not data:
        return False

    boundary = f"----davarna{uuid4().hex}"
    filename = p.name or "withdraw-proof.jpg"
    parts: list[bytes] = [
        _mini_multipart_field("chat_id", str(int(chat_id)), boundary),
        _mini_multipart_field("caption", str(caption), boundary),
        _mini_multipart_field("parse_mode", str(parse_mode), boundary),
        _mini_multipart_field("disable_notification", "false", boundary),
        _mini_multipart_file(
            field_name="photo",
            filename=filename,
            content_type=_mini_image_content_type(p),
            data=data,
            boundary=boundary,
        ),
        f"--{boundary}--\r\n".encode("utf-8"),
    ]

    req = urllib_request.Request(
        url=f"https://api.telegram.org/bot{bot_token}/sendPhoto",
        data=b"".join(parts),
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    try:
        with urllib_request.urlopen(req, timeout=20) as resp:
            body_raw = resp.read().decode("utf-8", errors="replace")
        body = json.loads(body_raw)
        return bool(body.get("ok", False))
    except (urllib_error.HTTPError, urllib_error.URLError, TimeoutError, json.JSONDecodeError):
        return False
    except Exception:
        return False


def _mini_send_plain_user_message(*, chat_id: int, text: str) -> bool:
    # Reuse existing backend Telegram sender if available.
    try:
        return bool(_mini_send_topic_message(chat_id=int(chat_id), topic_id=None, text=str(text)))
    except TypeError:
        try:
            return bool(_mini_send_topic_message(chat_id=int(chat_id), text=str(text)))
        except Exception:
            return False
    except Exception:
        return False


def _mini_tg_user_id_for_user(db: Session, user_id: int) -> int:
    user = db.execute(select(User).where(User.id == int(user_id))).scalar_one_or_none()
    return int(getattr(user, "tg_user_id", 0) or 0) if user is not None else 0


def _mini_notify_deposit_final_to_user(
    db: Session,
    *,
    deposit_id: int,
    approved: bool,
    reason: str | None = None,
) -> dict[str, Any]:
    dr = db.get(DepositRequest, int(deposit_id))
    if dr is None:
        return {"sent": False, "reason": "deposit_not_found"}

    tg_user_id = _mini_tg_user_id_for_user(db, int(dr.user_id))
    if tg_user_id <= 0:
        return {"sent": False, "reason": "user_has_no_tg_user_id"}

    if approved:
        text = (
            "🟦 <b>دبرنای طوفان | واریز تایید شد</b>\n\n"
            f"🧾 شماره واریز: <b>{int(dr.id)}</b>\n"
            f"💵 مبلغ: <b>{int(dr.amount):,}</b> تومان\n\n"
            "✅ واریز شما تایید شد و کیف پول شارژ شد."
        )
    else:
        reason_text = html_escape(str(reason or "").strip() or "رد توسط ادمین")
        text = (
            "🟦 <b>دبرنای طوفان | واریز رد شد</b>\n\n"
            f"🧾 شماره واریز: <b>{int(dr.id)}</b>\n"
            f"💵 مبلغ: <b>{int(dr.amount):,}</b> تومان\n"
            f"📌 دلیل رد: <b>{reason_text}</b>\n\n"
            "در صورت نیاز، با اصلاح اطلاعات و ثبت رسید معتبر دوباره درخواست ثبت کنید."
        )

    sent = _mini_send_plain_user_message(chat_id=int(tg_user_id), text=text)
    return {"sent": bool(sent), "tg_user_id": int(tg_user_id), "kind": "text"}


def _mini_notify_withdraw_rejected_to_user(
    db: Session,
    *,
    withdraw_id: int,
    reason: str | None,
) -> dict[str, Any]:
    wr = db.get(WithdrawRequest, int(withdraw_id))
    if wr is None:
        return {"sent": False, "reason": "withdraw_not_found"}

    tg_user_id = _mini_tg_user_id_for_user(db, int(wr.user_id))
    if tg_user_id <= 0:
        return {"sent": False, "reason": "user_has_no_tg_user_id"}

    reason_text = html_escape(str(reason or "").strip() or "رد توسط ادمین")
    text = (
        "🟦 <b>دبرنای طوفان | برداشت رد شد</b>\n\n"
        f"🧾 شماره برداشت: <b>{int(wr.id)}</b>\n"
        f"💵 مبلغ: <b>{int(wr.amount):,}</b> تومان\n"
        f"📌 دلیل رد: <b>{reason_text}</b>\n\n"
        "در صورت نیاز می‌توانید اطلاعات را اصلاح کنید و دوباره درخواست برداشت ثبت کنید."
    )

    sent = _mini_send_plain_user_message(chat_id=int(tg_user_id), text=text)
    return {"sent": bool(sent), "tg_user_id": int(tg_user_id), "kind": "text"}


def _mini_withdraw_paid_user_message(
    *,
    withdraw_id: int,
    amount: int,
    paid_tracking: str,
    proof_text: str,
    has_image: bool,
) -> str:
    tracking_text = html_escape(str(paid_tracking or "").strip() or "-")
    proof_text_clean = html_escape(str(proof_text or "").strip())
    proof_line = f"\n🧾 متن رسید: <b>{proof_text_clean}</b>" if proof_text_clean else ""
    image_line = "\n🖼 تصویر فیش پرداخت پیوست شد." if has_image else ""
    return (
        "🟦 <b>دبرنای طوفان | برداشت پرداخت شد</b>\n\n"
        f"🧾 شماره برداشت: <b>{int(withdraw_id)}</b>\n"
        f"💵 مبلغ: <b>{int(amount):,}</b> تومان\n"
        f"🔖 پیگیری پرداخت: <code>{tracking_text}</code>"
        f"{proof_line}"
        f"{image_line}\n\n"
        "✅ پرداخت برداشت شما توسط ادمین ثبت شد."
    )


def _mini_notify_withdraw_paid_to_user(
    db: Session,
    *,
    withdraw_id: int,
    paid_tracking: str,
) -> dict[str, Any]:
    wr = db.get(WithdrawRequest, int(withdraw_id))
    if wr is None:
        return {"sent": False, "reason": "withdraw_not_found"}

    tg_user_id = _mini_tg_user_id_for_user(db, int(wr.user_id))
    if tg_user_id <= 0:
        return {"sent": False, "reason": "user_has_no_tg_user_id"}

    proof = _setting_get_json(db, _withdraw_paid_proof_setting_key(int(wr.id)))
    if not isinstance(proof, dict):
        proof = {}

    proof_text = str(proof.get("proof_text") or "").strip()
    image_path = str(proof.get("image_path") or "").strip()
    has_image = bool(image_path)
    text = _mini_withdraw_paid_user_message(
        withdraw_id=int(wr.id),
        amount=int(wr.amount),
        paid_tracking=str(paid_tracking or wr.paid_tracking or ""),
        proof_text=proof_text,
        has_image=has_image,
    )

    sent = False
    sent_kind = "text"

    if has_image:
        sent = _mini_send_photo_message(
            chat_id=int(tg_user_id),
            photo_path=image_path,
            caption=text,
        )
        sent_kind = "photo"
        if not sent:
            fallback_text = text + "\n\n⚠️ تصویر فیش در سیستم ثبت شد، اما ارسال تصویر به تلگرام ناموفق بود."
            sent = _mini_send_plain_user_message(chat_id=int(tg_user_id), text=fallback_text)
            sent_kind = "text_fallback"

    if not has_image:
        sent = _mini_send_plain_user_message(chat_id=int(tg_user_id), text=text)
        sent_kind = "text"

    return {
        "sent": bool(sent),
        "kind": sent_kind,
        "tg_user_id": int(tg_user_id),
        "has_image": bool(has_image),
    }


@router.post("/admin/withdraws/{withdraw_id}/paid")
def mini_admin_paid_withdraw(
    withdraw_id: int,
    payload: MiniAdminWithdrawPaidIn,
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
    db: Session = Depends(get_db),
):
    _mini_require_finance_role(ident)
    wr = FinanceService.mark_withdraw_paid(
        db=db,
        withdraw_id=int(withdraw_id),
        admin_user_id=int(ident.user_id),
        paid_tracking=str(payload.paid_tracking),
    )
    withdraw_id_int = int(wr.id)
    paid_tracking = str(wr.paid_tracking or payload.paid_tracking or "")
    db.commit()

    notify_result = _mini_notify_withdraw_paid_to_user(
        db,
        withdraw_id=withdraw_id_int,
        paid_tracking=paid_tracking,
    )

    return {
        "ok": True,
        "withdraw_id": withdraw_id_int,
        "status": "PAID",
        "paid_tracking": paid_tracking,
        "user_notify": notify_result,
    }

@router.post("/admin/withdraws/{withdraw_id}/reject")
def mini_admin_reject_withdraw(
    withdraw_id: int,
    payload: MiniAdminWithdrawRejectIn,
    request: Request,
    ident: MiniAdminIdentity = Depends(get_mini_admin_identity),
    db: Session = Depends(get_db),
):
    _mini_require_finance_role(ident)
    wr = FinanceService.reject_withdraw(
        db=db,
        withdraw_id=int(withdraw_id),
        admin_user_id=int(ident.user_id),
        reason=payload.reason,
    )
    AdminAuditService.record(
        db,
        admin=_mini_to_admin_identity(ident),
        action="withdraw.reject",
        target_type="withdraw_request",
        target_id=int(wr.id),
        request=request,
        details={
            "withdraw_id": int(wr.id),
            "user_id": int(wr.user_id),
            "amount": int(wr.amount),
            "status": str(wr.status),
            "reason": str(wr.rejection_reason or ""),
        },
    )
    withdraw_id_int = int(wr.id)
    rejection_reason = str(wr.rejection_reason or "")
    db.commit()
    notify_result = _mini_notify_withdraw_rejected_to_user(
        db,
        withdraw_id=withdraw_id_int,
        reason=rejection_reason,
    )
    return {
        "ok": True,
        "withdraw_id": withdraw_id_int,
        "status": "REJECTED",
        "rejection_reason": rejection_reason,
        "user_notify": notify_result,
    }


@router.get("/admin/super/admins")
def mini_super_admin_list(
    ident: MiniAdminIdentity = Depends(get_mini_super_admin_identity),
    db: Session = Depends(get_db),
):
    _ = ident
    items = _mini_admin_account_items(db)
    return {"total": len(items), "items": items}


def _mini_super_crypto_status(db: Session) -> dict[str, Any]:
    status = CryptoDepositService.runtime_status(db)
    options = list(status.get("options") or [])
    return {
        "master_enabled": bool(status.get("master_enabled")),
        "runtime_enabled": bool(status.get("runtime_enabled")),
        "configured": bool(status.get("configured")),
        "enabled": bool(status.get("enabled")),
        "production_rotation_enabled": production_rotation_enabled(),
        "address_management_enabled": production_rotation_enabled(),
        "networks": [
            {
                "network": str(item.get("network") or ""),
                "asset": str(item.get("asset") or ""),
                "address": str(item.get("address") or ""),
                "destination_version": item.get("destination_version"),
                "requires_bootstrap": bool(item.get("requires_bootstrap")),
                "address_source": (
                    "versioned_production_database"
                    if production_rotation_enabled() else
                    ("versioned_disposable_database"
                     if disposable_rotation_enabled() else "server_environment")
                ),
                "address_editable": False,
            }
            for item in options
        ] + [
            {
                "network": network,
                "asset": "USDT" if network == "TRON" else "TON",
                "address": "",
                "destination_version": None,
                "requires_bootstrap": False,
                "address_source": "unconfigured",
                "address_editable": bool(production_rotation_enabled()),
            }
            for network in ("TRON", "TON")
            if network not in {str(item.get("network") or "") for item in options}
        ],
    }


@router.get("/admin/super/crypto-settings")
def mini_super_crypto_settings(
    ident: MiniAdminIdentity = Depends(get_mini_super_admin_identity),
    db: Session = Depends(get_db),
):
    _ = ident
    return _mini_super_crypto_status(db)


@router.put("/admin/super/crypto-settings")
def mini_super_update_crypto_settings(
    payload: MiniSuperCryptoUpdateIn,
    request: Request,
    ident: MiniAdminIdentity = Depends(get_mini_super_admin_identity),
    db: Session = Depends(get_db),
):
    status_before = CryptoDepositService.runtime_status(db)
    if payload.enabled and not bool(status_before["master_enabled"]):
        raise HTTPException(
            status_code=409,
            detail="ابتدا CRYPTO_PAYMENTS_ENABLED=true را در .env.prod تنظیم و سرویس backend را بازسازی کنید.",
        )
    if payload.enabled and not bool(status_before["configured"]):
        raise HTTPException(
            status_code=409,
            detail="هیچ آدرس معتبر TRON یا TON در .env.prod تنظیم نشده است.",
        )

    previous = bool(status_before["runtime_enabled"])
    # Serialize runtime enable/disable with owner-only production activation.
    # On enabling, verify versioned state for every configured network.
    row = db.execute(
        select(AppSetting).where(
            AppSetting.k == CRYPTO_RUNTIME_SETTING_KEY
        ).with_for_update()
    ).scalar_one_or_none()
    # Always acquire locks in the same order as activation: runtime first,
    # then versioned destinations. Prevent cross-endpoint deadlocks.
    if production_rotation_enabled() and payload.enabled:
        for item in status_before["options"]:
            lock_destination_state(db, str(item["network"]))
    if row is None:
        db.add(AppSetting(k=CRYPTO_RUNTIME_SETTING_KEY, v_json=bool(payload.enabled)))
    else:
        row.v_json = bool(payload.enabled)
        db.add(row)
    AdminAuditService.record(
        db,
        admin=_mini_to_admin_identity(ident),
        action="settings.update",
        target_type="app_setting",
        target_id=None,
        request=request,
        details={
            "key": CRYPTO_RUNTIME_SETTING_KEY,
            "previous_enabled": previous,
            "new_enabled": bool(payload.enabled),
        },
    )
    db.commit()
    return _mini_super_crypto_status(db)


def _mini_super_bank_deposit_status(db: Session) -> dict[str, Any]:
    all_destinations = _deposit_destination_pool(db, include_inactive=True)
    active_destinations = [it for it in all_destinations if bool(it.get("is_active", True))]
    runtime_enabled = _bank_deposit_enabled(db)
    return {
        "runtime_enabled": bool(runtime_enabled),
        "enabled": bool(runtime_enabled and active_destinations),
        "total_destinations_count": int(len(all_destinations)),
        "active_destinations_count": int(len(active_destinations)),
    }


@router.get("/admin/super/bank-deposit-settings")
def mini_super_bank_deposit_settings(
    ident: MiniAdminIdentity = Depends(get_mini_super_admin_identity),
    db: Session = Depends(get_db),
):
    _ = ident
    return _mini_super_bank_deposit_status(db)


@router.put("/admin/super/bank-deposit-settings")
def mini_super_update_bank_deposit_settings(
    payload: MiniSuperBankDepositUpdateIn,
    request: Request,
    ident: MiniAdminIdentity = Depends(get_mini_super_admin_identity),
    db: Session = Depends(get_db),
):
    previous = _bank_deposit_enabled(db)
    if bool(payload.enabled):
        all_destinations = _deposit_destination_pool(db, include_inactive=True)
        active_destinations = [it for it in all_destinations if bool(it.get("is_active", True))]
        if not active_destinations:
            raise HTTPException(status_code=409, detail="برای فعال‌سازی واریز کارت بانکی حداقل یک کارت فعال لازم است.")

    _setting_set_json(db, BANK_DEPOSIT_RUNTIME_SETTING_KEY, bool(payload.enabled))
    AdminAuditService.record(
        db,
        admin=_mini_to_admin_identity(ident),
        action="settings.update",
        target_type="app_setting",
        target_id=None,
        request=request,
        details={
            "key": BANK_DEPOSIT_RUNTIME_SETTING_KEY,
            "previous_enabled": bool(previous),
            "new_enabled": bool(payload.enabled),
        },
    )
    db.commit()
    return _mini_super_bank_deposit_status(db)



def _mini_bank_destination_snapshot(db: Session, *, lock: bool = False):
    stmt = select(AppSetting).where(AppSetting.k == DEPOSIT_DESTINATIONS_SETTING_KEY)
    row = db.execute(stmt.with_for_update() if lock else stmt).scalar_one_or_none()
    items = _deposit_destination_pool(db, include_inactive=True)
    if row is not None:
        raw = row.v_json
        # Never overwrite partly corrupt persisted data via permissive filtering.
        if not isinstance(raw, list) or len(raw) != len(items):
            raise HTTPException(status_code=409, detail="فهرست فعلی کارت‌ها نیازمند بازبینی دستی است.")
        ids = [str(it.get("id")) for it in items]
        if len(set(ids)) != len(ids):
            raise HTTPException(status_code=409, detail="شناسه کارت‌های مقصد تکراری است.")
    return row, items, bankdest_admin.revision(items)


def _mini_bank_destination_pending(db: Session, dest_id: str) -> bool:
    # Each deposit is snapshotted under a stable app_settings key.
    # Safeguard in-flight requests before altering/removing a destination.
    entries = db.execute(
        select(AppSetting.k, AppSetting.v_json)
        .where(AppSetting.k.like("deposit_request_destination:%"))
    ).all()
    referenced_ids = set()
    snapshotted_ids = set()
    for key, value in entries:
        request_id = str(key).removeprefix(DEPOSIT_REQUEST_DESTINATION_KEY_PREFIX)
        if not request_id.isdigit() or not isinstance(value, dict):
            raise HTTPException(status_code=409, detail="ساختار ارجاع واریز نامعتبر است؛ بازبینی دستی لازم است.")
        snapshotted_ids.add(int(request_id))
        if str(value.get("destination_id") or "") == dest_id:
            referenced_ids.add(int(request_id))
    pending_ids = {
        int(x) for x in db.execute(
            select(DepositRequest.id).where(
                DepositRequest.status.in_(("AWAITING_RECEIPT", "PENDING_REVIEW")),
            )
        ).scalars().all()
    }
    # Legacy pending deposits without a destination snapshot are ambiguous.
    # Block edits/deletes until those requests are reviewed.
    if pending_ids.difference(snapshotted_ids):
        return True
    return bool(pending_ids.intersection(referenced_ids))


def _mini_bank_destination_commit(
    db: Session, *,
    ident: MiniAdminIdentity,
    request: Request,
    expected_revision: str,
    action: str,
    item_id: str | None = None,
    data: dict[str, object] | None = None,
) -> dict[str, object]:
    row, items, current_revision = _mini_bank_destination_snapshot(db, lock=True)
    if expected_revision != current_revision:
        raise HTTPException(status_code=409, detail="فهرست کارت‌ها تغییر کرده؛ دوباره بارگذاری کنید.")
    # Create immutable settings key on first use; unique key fails closed if
    # another writer seeds it simultaneously. No money-related writes here.
    if row is None:
        row = AppSetting(k=DEPOSIT_DESTINATIONS_SETTING_KEY, v_json=list(items))
        db.add(row)
        db.flush()

    if action == "create":
        updated = bankdest_admin.add_destination(items, data or {})
        affected = updated[-1]
    elif action == "update":
        if not item_id:
            raise HTTPException(status_code=422, detail="شناسه کارت لازم است.")
        before = next((x for x in items if str(x.get("id")) == item_id), None)
        if before is None:
            raise HTTPException(status_code=404, detail="کارت پیدا نشد.")
        if _mini_bank_destination_pending(db, item_id):
            raise HTTPException(status_code=409, detail="این کارت درخواست واریز باز دارد؛ ابتدا درخواست‌ها را تعیین تکلیف کنید.")
        updated = bankdest_admin.update_destination(
            items, item_id, data or {}, bank_enabled=_bank_deposit_enabled(db)
        )
        affected = next(x for x in updated if str(x.get("id")) == item_id)
    elif action == "delete":
        if not item_id:
            raise HTTPException(status_code=422, detail="شناسه کارت لازم است.")
        if _mini_bank_destination_pending(db, item_id):
            raise HTTPException(status_code=409, detail="این کارت درخواست واریز باز دارد؛ حذف مجاز نیست.")
        before = next((x for x in items if str(x.get("id")) == item_id), None)
        updated = bankdest_admin.remove_destination(items, item_id)
        affected = before
    else:
        raise HTTPException(status_code=400, detail="عملیات نامعتبر است.")

    row.v_json = list(updated)
    db.add(row)
    AdminAuditService.record(
        db,
        admin=_mini_to_admin_identity(ident),
        action="settings.update",
        target_type="app_setting",
        target_id=None,
        request=request,
        details={
            "key": DEPOSIT_DESTINATIONS_SETTING_KEY,
            "operation": action,
            "destination_id": str(affected.get("id") or ""),
            "card_last4": str(affected.get("card_number") or "")[-4:],
            "active": bool(affected.get("is_active", False)),
            "total_destinations": len(updated),
        },
    )
    db.commit()
    return {
        "items": updated,
        "total": len(updated),
        "revision": bankdest_admin.revision(updated),
    }


@router.get("/admin/super/deposit-destinations")
def mini_super_deposit_destination_list(
    ident: MiniAdminIdentity = Depends(get_mini_super_admin_identity),
    db: Session = Depends(get_db),
):
    _, items, revision = _mini_bank_destination_snapshot(db)
    return {"items": items, "total": len(items), "revision": revision}


@router.post("/admin/super/deposit-destinations")
def mini_super_deposit_destination_add(
    payload: MiniSuperBankDestinationIn,
    request: Request,
    ident: MiniAdminIdentity = Depends(get_mini_super_admin_identity),
    db: Session = Depends(get_db),
):
    return _mini_bank_destination_commit(
        db, ident=ident, request=request,
        expected_revision=payload.expected_revision,
        action="create", data=payload.model_dump(exclude={"expected_revision"}),
    )


@router.put("/admin/super/deposit-destinations/{destination_id}")
def mini_super_deposit_destination_update(
    destination_id: str,
    payload: MiniSuperBankDestinationIn,
    request: Request,
    ident: MiniAdminIdentity = Depends(get_mini_super_admin_identity),
    db: Session = Depends(get_db),
):
    return _mini_bank_destination_commit(
        db, ident=ident, request=request,
        expected_revision=payload.expected_revision,
        action="update", item_id=destination_id,
        data=payload.model_dump(exclude={"expected_revision"}),
    )


@router.delete("/admin/super/deposit-destinations/{destination_id}")
def mini_super_deposit_destination_delete(
    destination_id: str,
    payload: MiniSuperBankDestinationDeleteIn,
    request: Request,
    ident: MiniAdminIdentity = Depends(get_mini_super_admin_identity),
    db: Session = Depends(get_db),
):
    return _mini_bank_destination_commit(
        db, ident=ident, request=request,
        expected_revision=payload.expected_revision,
        action="delete", item_id=destination_id,
    )


@router.get("/admin/super/crypto-health")
def mini_super_crypto_health(
    ident: MiniAdminIdentity = Depends(get_mini_super_admin_identity),
):
    _ = ident
    return CryptoHealthService.check()


@router.get("/admin/super/crypto-reconciliation")
def mini_super_crypto_reconciliation(
    ident: MiniAdminIdentity = Depends(get_mini_super_admin_identity),
    db: Session = Depends(get_db),
):
    _ = ident
    end_at = datetime.utcnow()
    start_at = end_at - timedelta(hours=int(cfg.CRYPTO_RECONCILIATION_LOOKBACK_HOURS))
    return CryptoReconciliationService.run(db, start_at=start_at, end_at=end_at)


@router.post("/admin/super/admins/grant")
def mini_super_admin_grant(
    payload: MiniSuperGrantIn,
    request: Request,
    ident: MiniAdminIdentity = Depends(get_mini_super_admin_identity),
    db: Session = Depends(get_db),
):
    _ = ident
    role_ids = _mini_role_id_map(db)
    role_id = int(role_ids[str(payload.role)])
    user = _mini_get_or_create_user_by_tg(db, int(payload.tg_user_id))
    exists = db.execute(
        select(UserRole)
        .where(UserRole.user_id == int(user.id))
        .where(UserRole.role_id == int(role_id))
    ).scalar_one_or_none()
    already_had_role = exists is not None
    if exists is None:
        db.add(UserRole(user_id=int(user.id), role_id=int(role_id)))
        db.flush()
    AdminAuditService.record(
        db,
        admin=_mini_to_admin_identity(ident),
        action="admin.grant",
        target_type="user",
        target_id=int(user.id),
        request=request,
        details={
            "user_id": int(user.id),
            "tg_user_id": int(user.tg_user_id),
            "role": str(payload.role),
            "already_had_role": bool(already_had_role),
        },
    )
    db.commit()
    items = _mini_admin_account_items(db)
    item = next((x for x in items if int(x.get("tg_user_id") or 0) == int(payload.tg_user_id)), None)
    return {"ok": True, "item": item}


@router.post("/admin/super/admins/revoke")
def mini_super_admin_revoke(
    payload: MiniSuperRevokeIn,
    request: Request,
    ident: MiniAdminIdentity = Depends(get_mini_super_admin_identity),
    db: Session = Depends(get_db),
):
    role_ids = _mini_role_id_map(db)
    user = db.execute(
        select(User).where(User.tg_user_id == int(payload.tg_user_id))
    ).scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=404, detail="user not found")

    if payload.role == "ALL":
        target_role_ids = [int(role_id) for role_id in role_ids.values()]
    else:
        target_role_ids = [int(role_ids[str(payload.role)])]

    user_role_rows = db.execute(
        select(UserRole.role_id)
        .where(UserRole.user_id == int(user.id))
        .where(UserRole.role_id.in_(target_role_ids))
    ).scalars().all()
    role_set = {int(x) for x in user_role_rows}
    role_names_by_id = {int(v): str(k) for k, v in role_ids.items()}
    removed_roles = [role_names_by_id.get(int(x), str(x)) for x in sorted(role_set)]
    if not role_set:
        AdminAuditService.record(
            db,
            admin=_mini_to_admin_identity(ident),
            action="admin.revoke",
            target_type="user",
            target_id=int(user.id),
            request=request,
            details={
                "user_id": int(user.id),
                "tg_user_id": int(user.tg_user_id),
                "requested_role": str(payload.role),
                "removed": 0,
                "removed_roles": [],
            },
        )
        db.commit()
        return {"ok": True, "removed": 0, "user_id": int(user.id), "tg_user_id": int(user.tg_user_id)}

    removing_super = int(role_ids["SUPER_ADMIN"]) in role_set
    if removing_super:
        if int(ident.user_id) == int(user.id):
            raise HTTPException(status_code=409, detail="cannot revoke your own super admin role")
        if _mini_super_admin_count(db, role_ids) <= 1:
            raise HTTPException(status_code=409, detail="cannot revoke last super admin")

    res = db.execute(
        delete(UserRole)
        .where(UserRole.user_id == int(user.id))
        .where(UserRole.role_id.in_(list(role_set)))
    )
    AdminAuditService.record(
        db,
        admin=_mini_to_admin_identity(ident),
        action="admin.revoke",
        target_type="user",
        target_id=int(user.id),
        request=request,
        details={
            "user_id": int(user.id),
            "tg_user_id": int(user.tg_user_id),
            "requested_role": str(payload.role),
            "removed": int(res.rowcount or 0),
            "removed_roles": removed_roles,
        },
    )
    db.commit()
    return {
        "ok": True,
        "removed": int(res.rowcount or 0),
        "user_id": int(user.id),
        "tg_user_id": int(user.tg_user_id),
    }


class MiniSuperCryptoAddressProposalIn(BaseModel):
    network: Literal["TRON", "TON"]
    address: str = Field(min_length=1, max_length=128)
    expected_current_address: str = Field(min_length=1, max_length=128)
    confirmation: Literal["REQUEST_ADDRESS_CHANGE"]


class MiniSuperCryptoAddressActivateIn(BaseModel):
    network: Literal["TRON", "TON"]
    expected_version: int = Field(ge=1)
    expected_current_address: str = Field(min_length=1, max_length=128)
    proposed_address: str = Field(min_length=1, max_length=128)
    confirmation: Literal["ACTIVATE_CRYPTO_ADDRESS_DISPOSABLE_ONLY"]


class MiniSuperCryptoProductionInitialAddressIn(BaseModel):
    network: Literal["TRON", "TON"]
    address: str = Field(min_length=1, max_length=128)
    confirmation: Literal["ADD_NEW_CRYPTO_DESTINATION_WITH_PAYMENTS_OFF"]


class MiniSuperCryptoProductionSeedIn(BaseModel):
    network: Literal["TRON", "TON"]
    expected_current_address: str = Field(min_length=1, max_length=128)
    confirmation: Literal["PREPARE_PRODUCTION_CRYPTO_DESTINATION"]


class MiniSuperCryptoProductionActivateIn(BaseModel):
    network: Literal["TRON", "TON"]
    expected_version: int = Field(ge=1)
    expected_current_address: str = Field(min_length=1, max_length=128)
    proposed_address: str = Field(min_length=1, max_length=128)
    confirmation: Literal["ACTIVATE_PRODUCTION_CRYPTO_DESTINATION"]


def _mini_current_crypto_destination(db: Session, network: str) -> str | None:
    """Use the persisted active version in experimental mode, not stale .env.

    For Production, retain the current environment-based behavior. This
    helper never enables wallet rotation or writes any setting.
    """
    options = (
        CryptoDepositService.runtime_status(db).get("options", [])
        if rotation_enabled()
        else CryptoDepositService.configured_options()
    )
    return next(
        (str(item["address"]) for item in options if item["network"] == network),
        None,
    )


def get_mini_crypto_owner_identity(
    ident: MiniAdminIdentity = Depends(get_mini_super_admin_identity),
) -> MiniAdminIdentity:
    if RBAC_OWNER_USER_ID is None:
        raise HTTPException(status_code=503, detail="مالک اصلی برای مدیریت مقصد رمزارز تنظیم نشده است.")
    if int(ident.user_id) != int(RBAC_OWNER_USER_ID):
        raise HTTPException(status_code=403, detail="این عملیات فقط برای مالک اصلی مجاز است.")
    return ident


@router.get("/admin/super/crypto-address-proposals")
def mini_super_crypto_address_proposals(
    ident: MiniAdminIdentity = Depends(get_mini_crypto_owner_identity),
    db: Session = Depends(get_db),
):
    _ = ident
    items = []
    experimental = disposable_rotation_enabled()
    production = production_rotation_enabled()
    versioned_options = (
        CryptoDepositService.runtime_status(db).get("options", [])
        if experimental or production else []
    )
    for network in ("TRON", "TON"):
        raw = _setting_get_json(db, proposal_key(network))
        if isinstance(raw, dict) and raw.get("status") == "PENDING_REVIEW":
            active = next(
                (item for item in versioned_options if item.get("network") == network),
                None,
            )
            entry = {
                "network": network,
                "address": str(raw.get("address") or ""),
                "status": "PENDING_REVIEW",
                "created_at": str(raw.get("created_at") or ""),
            }
            if ((experimental or production) and active is not None
                    and active.get("destination_version") is not None):
                entry["expected_current_address"] = str(active["address"])
                entry["expected_version"] = int(active["destination_version"])
            items.append(entry)
    return {
        "items": items,
        "activation_supported": experimental,
        "production_activation_supported": production,
    }


@router.get("/admin/super/crypto-address-readiness")
def mini_super_crypto_address_readiness(
    network: Literal["TRON", "TON"],
    ident: MiniAdminIdentity = Depends(get_mini_crypto_owner_identity),
    db: Session = Depends(get_db),
):
    _ = ident
    current = _mini_current_crypto_destination(db, network)
    if current is None:
        raise HTTPException(status_code=409, detail="این شبکه روی سرور پیکربندی نشده است.")
    proposal = _setting_get_json(db, proposal_key(network))
    if not isinstance(proposal, dict) or proposal.get("status") != "PENDING_REVIEW":
        raise HTTPException(status_code=404, detail="درخواست تغییر آدرس باز وجود ندارد.")
    return assess_rotation(
        db, network=network, current_address=current,
        proposed_address=str(proposal.get("address") or ""),
    )


@router.get("/admin/super/crypto-address-history-review")
def mini_super_crypto_address_history_review(
    network: Literal["TRON", "TON"],
    ident: MiniAdminIdentity = Depends(get_mini_crypto_owner_identity),
    db: Session = Depends(get_db),
):
    enforce_write_rate_limit(int(ident.user_id))
    current = _mini_current_crypto_destination(db, network)
    if current is None:
        raise HTTPException(status_code=409, detail="آدرس این شبکه تنظیم نشده است.")
    # Provider GETs and database SELECTs only. No activation or accounting call.
    return review_destination_history(db, network=network, address=current)


@router.post("/admin/super/crypto-address-proposals", status_code=201)
def mini_super_propose_crypto_address(
    payload: MiniSuperCryptoAddressProposalIn,
    request: Request,
    ident: MiniAdminIdentity = Depends(get_mini_crypto_owner_identity),
    db: Session = Depends(get_db),
):
    """Record an audited proposal only; invoice generation and chain scanners remain unchanged."""
    enforce_write_rate_limit(int(ident.user_id))
    network = payload.network
    current = _mini_current_crypto_destination(db, network)
    if not current or current != payload.expected_current_address:
        raise HTTPException(status_code=409, detail="آدرس فعلی تغییر کرده یا شبکه تنظیم نیست؛ دوباره بارگذاری کنید.")
    try:
        normalized = validate_crypto_destination(network, payload.address)
    except ValueError:
        raise HTTPException(status_code=422, detail="آدرس شبکه نامعتبر است.") from None
    try:
        same_destination = same_crypto_destination(network, normalized, current)
    except ValueError:
        raise HTTPException(status_code=409, detail="آدرس فعلی معتبر نیست؛ تنظیمات شبکه نیازمند بررسی است.") from None
    if same_destination:
        raise HTTPException(status_code=409, detail="آدرس پیشنهادی با آدرس فعلی یکسان است.")

    key = proposal_key(network)
    row = db.execute(select(AppSetting).where(AppSetting.k == key).with_for_update()).scalar_one_or_none()
    if row is not None and isinstance(row.v_json, dict) and row.v_json.get("status") == "PENDING_REVIEW":
        raise HTTPException(status_code=409, detail="برای این شبکه یک درخواست باز وجود دارد؛ ابتدا آن را تعیین تکلیف کنید.")
    proposal = {
        "network": network,
        "address": normalized,
        "previous_address_sha256": hashlib.sha256(current.encode()).hexdigest(),
        "status": "PENDING_REVIEW",
        "created_at": datetime.utcnow().isoformat(timespec="microseconds"),
        "requested_by": int(ident.user_id),
    }
    if row is None:
        db.add(AppSetting(k=key, v_json=proposal))
        db.flush()
    else:
        row.v_json = proposal
        db.add(row)
    AdminAuditService.record(
        db,
        admin=_mini_to_admin_identity(ident),
        action="settings.update",
        target_type="app_setting",
        target_id=None,
        request=request,
        details={
            "key": key,
            "operation": "propose_only",
            "network": network,
            "destination_sha256": hashlib.sha256(normalized.encode()).hexdigest(),
            "activation": False,
        },
    )
    db.commit()
    return {
        "network": network,
        "status": "PENDING_REVIEW",
        "activation_supported": False,
        "message": "درخواست ذخیره شد؛ آدرس فعال و اسکنر تغییر نکردند.",
    }


class MiniSuperCryptoCancelProposalIn(BaseModel):
    network: Literal["TRON", "TON"]
    expected_address: str = Field(min_length=1, max_length=128)
    expected_created_at: str = Field(min_length=1, max_length=64)
    confirmation: Literal["CANCEL_PENDING_CRYPTO_ADDRESS"]


@router.post("/admin/super/crypto-address-proposals/cancel")
def mini_super_cancel_crypto_proposal(
    payload: MiniSuperCryptoCancelProposalIn,
    request: Request,
    ident: MiniAdminIdentity = Depends(get_mini_crypto_owner_identity),
    db: Session = Depends(get_db),
):
    enforce_write_rate_limit(int(ident.user_id))
    key = proposal_key(payload.network)
    row = db.execute(select(AppSetting).where(AppSetting.k == key).with_for_update()).scalar_one_or_none()
    proposal = row.v_json if row is not None and isinstance(row.v_json, dict) else {}
    if (proposal.get("status") != "PENDING_REVIEW"
            or proposal.get("address") != payload.expected_address
            or proposal.get("created_at") != payload.expected_created_at):
        raise HTTPException(status_code=409, detail="درخواست تغییر کرده یا بسته شده است؛ دوباره بارگذاری کنید.")
    row.v_json = {**proposal, "status": "CANCELLED", "cancelled_by": int(ident.user_id),
                  "cancelled_at": datetime.utcnow().isoformat(timespec="microseconds")}
    AdminAuditService.record(
        db, admin=_mini_to_admin_identity(ident), action="settings.update",
        target_type="app_setting", target_id=None, request=request,
        details={"key": key, "operation": "cancel_proposal", "network": payload.network,
                 "activation": False},
    )
    db.commit()
    return {"network": payload.network, "status": "CANCELLED", "activation": False}


@router.get("/admin/super/crypto-late-review-experimental")
def mini_super_crypto_late_review_experimental(
    ident: MiniAdminIdentity = Depends(get_mini_crypto_owner_identity),
    db: Session = Depends(get_db),
):
    """Read-only inbox; entries cannot be auto-approved or auto-credited."""
    _ = ident
    if not disposable_rotation_enabled():
        raise HTTPException(status_code=409, detail="صف بررسی آزمایشی فقط روی دیتابیس مستقل در دسترس است.")
    rows = db.execute(
        select(AppSetting).where(AppSetting.k.like("crypto_late_review_v1:%"))
        .order_by(AppSetting.updated_at.desc()).limit(100)
    ).scalars().all()
    items = [dict(row.v_json) for row in rows if isinstance(row.v_json, dict)]
    return {"items": items, "auto_credit_supported": False, "total_returned": len(items)}


@router.get("/admin/super/crypto-late-review-production")
def mini_super_crypto_late_review_production(
    ident: MiniAdminIdentity = Depends(get_mini_crypto_owner_identity),
    db: Session = Depends(get_db),
):
    """Read-only historical transfer inbox, without manual/automatic credit."""
    _ = ident
    if not production_rotation_enabled():
        raise HTTPException(status_code=409, detail="صف بررسی عملیاتی فعال نیست.")
    rows = db.execute(
        select(AppSetting).where(AppSetting.k.like("crypto_late_review_v1:%"))
        .order_by(AppSetting.updated_at.desc()).limit(100)
    ).scalars().all()
    entries = [dict(row.v_json) for row in rows if isinstance(row.v_json, dict)]
    return {
        "items": entries,
        "returned": len(entries),
        "auto_credit_supported": False,
        "manual_credit_supported": False,
    }


@router.post("/admin/super/crypto-address-activate-experimental")
def mini_super_crypto_address_activate_experimental(
    payload: MiniSuperCryptoAddressActivateIn,
    request: Request,
    ident: MiniAdminIdentity = Depends(get_mini_crypto_owner_identity),
    db: Session = Depends(get_db),
):
    """An atomic activation rehearsal; physically impossible on production DB.

    No production enablement flag is provided by this endpoint. It can only
    run in the disposable MySQL test environment enforced by rotation_enabled.
    """
    if not disposable_rotation_enabled():
        raise HTTPException(status_code=409, detail="فعال‌سازی فقط در پایگاه داده آزمایشی مستقل امکان‌پذیر است.")
    enforce_write_rate_limit(int(ident.user_id))
    network = payload.network
    pending_key = proposal_key(network)
    proposal_row = db.execute(
        select(AppSetting).where(AppSetting.k == pending_key).with_for_update()
    ).scalar_one_or_none()
    if (proposal_row is None or not isinstance(proposal_row.v_json, dict)
            or proposal_row.v_json.get("status") != "PENDING_REVIEW"):
        raise HTTPException(status_code=409, detail="درخواست در انتظار تأیید وجود ندارد.")
    proposal = dict(proposal_row.v_json)
    proposed = validate_crypto_destination(network, payload.proposed_address)
    if proposed != str(proposal.get("address") or ""):
        raise HTTPException(status_code=409, detail="آدرس پیشنهادی با درخواست ثبت‌شده یکسان نیست.")
    current = lock_destination_state(db, network)
    if (current["address"] != payload.expected_current_address
            or current["version"] != payload.expected_version):
        raise HTTPException(status_code=409, detail="نسخه آدرس تغییر کرده است؛ دوباره بررسی کنید.")
    if hashlib.sha256(current["address"].encode()).hexdigest() != proposal.get("previous_address_sha256"):
        raise HTTPException(status_code=409, detail="درخواست به نسخه قبلی آدرس تعلق دارد.")
    readiness = assess_rotation(
        db, network=network, current_address=str(current["address"]),
        proposed_address=proposed,
    )
    if (readiness["open_invoices"] or readiness["recent_closed_invoices"]
            or readiness["needs_manual_review"]):
        raise HTTPException(status_code=409, detail="فاکتور یا مورد بررسی حل‌نشده وجود دارد.")
    # A historical invoice may still receive a late transfer. Until the
    # historical-address scanner/review queue ships, require ZERO historical
    # invoices referencing the former address (not merely zero open ones).
    historical_count = int(db.execute(select(func.count(CryptoDepositRequest.id)).where(
        CryptoDepositRequest.network == network,
        CryptoDepositRequest.destination_address == str(current["address"]),
    )).scalar_one() or 0)
    if historical_count:
        raise HTTPException(status_code=409, detail="برای آدرس قبلی سابقه فاکتور وجود دارد؛ اسکن قدیمی هنوز آماده نیست.")
    updated = rotate_locked(
        db, network=network, expected_version=int(payload.expected_version),
        expected_address=str(current["address"]), new_address=proposed,
    )
    proposal_row.v_json = {**proposal, "status": "ACTIVATED_TEST_ONLY",
                           "activated_by": int(ident.user_id),
                           "activated_at": datetime.utcnow().isoformat(timespec="seconds"),
                           "activated_version": updated["version"]}
    db.add(proposal_row)
    AdminAuditService.record(
        db, admin=_mini_to_admin_identity(ident),
        action="settings.update", target_type="app_setting", target_id=None,
        request=request,
        details={"operation": "experimental_crypto_address_rotation",
                 "network": network, "old_version": current["version"],
                 "new_version": updated["version"],
                 "old_hash": hashlib.sha256(str(current["address"]).encode()).hexdigest(),
                 "new_hash": hashlib.sha256(proposed.encode()).hexdigest(),
                 "production_activation": False},
    )
    db.commit()
    return {"ok": True, "network": network, "version": updated["version"],
            "address": updated["address"], "production_activation": False}


def _lock_frozen_production_crypto_runtime(db: Session) -> None:
    """Lock the same setting used by the owner payment toggle."""
    row = db.execute(
        select(AppSetting).where(
            AppSetting.k == CRYPTO_RUNTIME_SETTING_KEY
        ).with_for_update()
    ).scalar_one_or_none()
    # A missing row has no lockable identity; require explicit disabled state.
    if row is None:
        raise HTTPException(
            status_code=409,
            detail="ابتدا واریز رمزارزی را از پنل مدیریت صریحاً خاموش کنید.",
        )
    value = row.v_json
    if isinstance(value, dict):
        value = value.get("enabled")
    is_on = value.strip().lower() in {"1", "true", "yes", "on"} if isinstance(value, str) else bool(value)
    if is_on:
        raise HTTPException(
            status_code=409,
            detail="پیش از تغییر آدرس باید صدور فاکتور رمزارزی را غیرفعال کنید.",
        )


@router.post("/admin/super/crypto-address-prepare-production")
def mini_super_crypto_address_prepare_production(
    payload: MiniSuperCryptoProductionSeedIn,
    request: Request,
    ident: MiniAdminIdentity = Depends(get_mini_crypto_owner_identity),
    db: Session = Depends(get_db),
):
    """Explicit bootstrap of the env destination into locked versioned state.

    No switching occurs here; issuance stays paused throughout preparation.
    """
    if not production_rotation_enabled():
        raise HTTPException(status_code=409, detail="حالت عملیاتی تغییر آدرس فعال نشده است.")
    enforce_write_rate_limit(int(ident.user_id))
    _lock_frozen_production_crypto_runtime(db)
    current = next(
        (str(item["address"]) for item in CryptoDepositService.configured_options()
         if item["network"] == payload.network), None,
    )
    if current is None or current != payload.expected_current_address:
        raise HTTPException(status_code=409, detail="آدرس اولیه سرور تغییر کرده است.")
    # First bootstrap is immutable; a second request must not reset the version.
    record = seed_destination_state(db, network=payload.network, address=current)
    AdminAuditService.record(
        db, admin=_mini_to_admin_identity(ident),
        action="settings.update", target_type="app_setting", target_id=None,
        request=request,
        details={"operation": "prepare_production_crypto_destination",
                 "network": payload.network, "version": 1,
                 "address_sha256": hashlib.sha256(current.encode()).hexdigest()},
    )
    db.commit()
    return {"ok": True, "network": payload.network, "version": record["version"],
            "address": current, "activated": False}


@router.post("/admin/super/crypto-address-initialize-production")
def mini_super_crypto_address_initialize_production(
    payload: MiniSuperCryptoProductionInitialAddressIn,
    request: Request,
    ident: MiniAdminIdentity = Depends(get_mini_crypto_owner_identity),
    db: Session = Depends(get_db),
):
    """Owner-only first-time ADD, not rotation; only while payments are frozen.

    Requires an exact production DB gate. Never writes an env file and never
    enables invoicing, which reads this same versioned destination in runtime_status.
    """
    if not production_rotation_enabled():
        raise HTTPException(status_code=409, detail="مدیریت آدرس‌های عملیاتی در سرور فعال نشده است.")
    enforce_write_rate_limit(int(ident.user_id))
    # On a truly blank launch, the runtime toggle setting does not exist yet.
    # Create an explicitly OFF lockable row only when NO old invoice and NO
    # env-configured receiving address exists. Otherwise require the owner
    # to freeze issuance using the existing toggle first.
    if db.get(AppSetting, CRYPTO_RUNTIME_SETTING_KEY) is None:
        if CryptoDepositService.configured_options():
            raise HTTPException(status_code=409, detail="ابتدا پرداخت رمزارزی را از پنل مدیریت خاموش کنید.")
        any_invoice = int(db.execute(select(func.count(CryptoDepositRequest.id))).scalar_one() or 0)
        if any_invoice:
            raise HTTPException(status_code=409, detail="سابقه فاکتور وجود دارد؛ ابتدا پرداخت را صریحاً خاموش کنید.")
        db.add(AppSetting(k=CRYPTO_RUNTIME_SETTING_KEY, v_json=False))
        db.flush()
    _lock_frozen_production_crypto_runtime(db)
    network = payload.network
    if (network == "TRON" and not cfg.CRYPTO_TRON_USDT_ENABLED
            or network == "TON" and not cfg.CRYPTO_TON_ENABLED):
        raise HTTPException(status_code=409, detail="شبکه انتخابی از تنظیمات سرور غیرفعال است.")
    existing = db.execute(select(AppSetting).where(
        AppSetting.k == state_key(network)
    ).with_for_update()).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(status_code=409, detail="آدرس این شبکه قبلاً اضافه شده؛ از مسیر تغییر آدرس استفاده کنید.")
    historical = int(db.execute(select(func.count(CryptoDepositRequest.id)).where(
        CryptoDepositRequest.network == network
    )).scalar_one() or 0)
    if historical:
        raise HTTPException(status_code=409, detail="این شبکه سابقه فاکتور دارد؛ افزودن اولیه مجاز نیست.")
    try:
        address = validate_crypto_destination(network, payload.address)
    except ValueError:
        raise HTTPException(status_code=422, detail="آدرس واردشده با شبکه انتخابی مطابقت ندارد.") from None
    # Validate the receiving address is queryable before it can be selected.
    try:
        CryptoChainService.list_incoming(
            network=network, destination_address=address,
            since=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=5),
            include_pending=False,
        )
    except Exception as exc:
        log.warning("first destination provider preflight failed: network=%s error_type=%s", network, type(exc).__name__)
        raise HTTPException(status_code=503, detail="بررسی شبکه برای این آدرس موفق نبود؛ تغییری ثبت نشد.") from None
    record = seed_destination_state(db, network=network, address=address)
    AdminAuditService.record(
        db, admin=_mini_to_admin_identity(ident),
        action="settings.update", target_type="app_setting", request=request,
        details={
            "operation": "add_production_crypto_destination",
            "network": network, "version": 1,
            "address_sha256": hashlib.sha256(address.encode()).hexdigest(),
            "payments_remain_disabled": True,
        },
    )
    db.commit()
    return {"ok": True, "network": network, "address": address,
            "version": record["version"], "payments_enabled": False}


@router.post("/admin/super/crypto-address-activate-production")
def mini_super_crypto_address_activate_production(
    payload: MiniSuperCryptoProductionActivateIn,
    request: Request,
    ident: MiniAdminIdentity = Depends(get_mini_crypto_owner_identity),
    db: Session = Depends(get_db),
):
    """Frozen issuance, locked state and freshly reconciled history; no credits."""
    if not production_rotation_enabled():
        raise HTTPException(status_code=409, detail="تغییر آدرس عملیاتی فعال نیست.")
    enforce_write_rate_limit(int(ident.user_id))
    _lock_frozen_production_crypto_runtime(db)
    network = payload.network
    proposal_row = db.execute(
        select(AppSetting).where(
            AppSetting.k == proposal_key(network)
        ).with_for_update()
    ).scalar_one_or_none()
    if (proposal_row is None or not isinstance(proposal_row.v_json, dict)
            or proposal_row.v_json.get("status") != "PENDING_REVIEW"):
        raise HTTPException(status_code=409, detail="درخواست تأییدنشده‌ای وجود ندارد.")
    proposal = dict(proposal_row.v_json)
    try:
        proposed = validate_crypto_destination(network, payload.proposed_address)
    except ValueError:
        raise HTTPException(status_code=422, detail="آدرس پیشنهادی نامعتبر است.") from None
    if proposed != str(proposal.get("address") or ""):
        raise HTTPException(status_code=409, detail="آدرس پیشنهادی با درخواست یکسان نیست.")
    current = lock_destination_state(db, network)
    if (current["version"] != payload.expected_version
            or current["address"] != payload.expected_current_address
            or proposal.get("previous_address_sha256")
            != hashlib.sha256(str(current["address"]).encode()).hexdigest()):
        raise HTTPException(status_code=409, detail="نسخه یا آدرس مبنا تغییر کرده است.")
    readiness = assess_rotation(
        db, network=network, current_address=str(current["address"]),
        proposed_address=proposed,
    )
    if (readiness["open_invoices"] or readiness["recent_closed_invoices"]
            or readiness["needs_manual_review"]):
        raise HTTPException(
            status_code=409,
            detail="فاکتور باز یا حل‌نشده وجود دارد؛ قبل از فعال‌سازی باید بررسی شود.",
        )
    if retired_destination(db, network, proposed) is not None:
        raise HTTPException(status_code=409, detail="استفاده مجدد از مقصد بازنشسته مجاز نیست.")
    history = review_destination_history(db, network=network, address=str(current['address']), lock=True)
    if history['status'] not in {'NO_HISTORY', 'REVIEWED_NO_DISCREPANCY'}:
        raise HTTPException(status_code=409, detail="تطبیق سابقه کامل نشد یا مغایرت دارد؛ مقصد تغییر نکرد.")
    # Verify the live provider can query the NEW account before committing
    # its active destination. This is read-only and never credits a wallet.
    try:
        CryptoChainService.list_incoming(
            network=network,
            since=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=5),
            destination_address=proposed,
            include_pending=False,
        )
    except Exception as exc:
        log.warning("crypto destination provider preflight failed: network=%s error_type=%s", network, type(exc).__name__)
        raise HTTPException(
            status_code=503,
            detail="بررسی سرویس بلاک‌چین برای آدرس جدید ناموفق بود؛ آدرس تغییر نکرد.",
        ) from None
    retain_retired_destination(db, network=network, address=str(current['address']),
        version=int(current['version']), scan_since=history.get('scan_since') or
        (datetime.now(timezone.utc)-timedelta(minutes=5)).isoformat())
    updated = rotate_locked(
        db, network=network, expected_version=payload.expected_version,
        expected_address=payload.expected_current_address, new_address=proposed,
    )
    proposal_row.v_json = {
        **proposal, "status": "ACTIVATED_PRODUCTION",
        "activated_by": int(ident.user_id),
        "activated_at": datetime.utcnow().isoformat(timespec="seconds"),
        "activated_version": updated["version"],
    }
    db.add(proposal_row)
    AdminAuditService.record(
        db, admin=_mini_to_admin_identity(ident),
        action="settings.update", target_type="app_setting", target_id=None,
        request=request,
        details={
            "operation": "activate_production_crypto_destination",
            "network": network, "old_version": current["version"],
            "new_version": updated["version"],
            "old_address_sha256": hashlib.sha256(str(current["address"]).encode()).hexdigest(),
            "new_address_sha256": hashlib.sha256(proposed.encode()).hexdigest(),
            "runtime_remained_disabled": True,
        },
    )
    db.commit()
    return {"ok": True, "network": network, "version": updated["version"],
            "address": updated["address"], "production_activation": True,
            "runtime_enabled": False}
