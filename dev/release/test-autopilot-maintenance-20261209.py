"""Disposable MySQL integration for PR72. NEVER run against a production DB.

The runner requires an empty database named davarna_pr72_test on the private
Docker-network alias mysql-pr72. No migrations, external Telegram calls, Redis
connections or production environment are used. SQLite cannot prove row locks.
"""
from __future__ import annotations

import os
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from unittest.mock import patch

from sqlalchemy.engine import make_url

url = os.environ.get("DATABASE_URL", "")
parsed = make_url(url)
assert os.environ.get("DAVARNA_PR72_DISPOSABLE") == "YES", "Disposable test marker missing"
assert parsed.drivername == "mysql+pymysql" and parsed.host == "mysql-pr72"
assert parsed.database == "davarna_pr72_test" and parsed.username == "pr72_test"
assert os.environ.get("REDIS_URL") == "redis://127.0.0.1:1/0"

from app.core import config as cfg

# dotenv loading must never redirect this test to another database.
assert cfg.DATABASE_URL == url and cfg.REDIS_URL == os.environ["REDIS_URL"]

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import inspect, select, func
from app.core.db import Base, SessionLocal, engine, get_db
from app.models import (
    User, Wallet, WalletTx, AppSetting, Game, GamePurchase, GameCard,
    GameCalledNumber, GameAutoDraw, GameAutopilotConfig, GameEvent, AdminAuditLog,
)
from app.routers import mini_router as mini
from app.services.admin_audit_service import AdminAuditService
from app.services.game_autopilot_config_service import (
    AUTOPILOT_LEVELS, AUTOPILOT_MAINTENANCE_KEY, GameAutopilotConfigService as Config,
)
from app.services.game_autopilot_worker import GameAutopilotWorker as Worker
from app.services.game_service import GameService
from app.services.wallet_service import WalletService

assert not inspect(engine).get_table_names(), "STOP: test database is not empty"
assert cfg.GAME_AUTOPILOT_RUNTIME_ENABLED and cfg.GAME_AUTO_DRAW_ENABLED
assert cfg.GAME_AUTOPILOT_SYSTEM_USER_ID == 1
assert cfg.USER_FORUM_CHAT_ID == -100123
assert Config.topic_id_for_level("LOW") == 6

# Test-only schema from models. The disposable container is removed by the
# runner. This does not substitute for testing the full Alembic migration chain.
models = [
    User, Wallet, WalletTx, AppSetting, Game, GamePurchase, GameCard,
    GameCalledNumber, GameAutoDraw, GameAutopilotConfig, GameEvent, AdminAuditLog,
]
Base.metadata.create_all(engine, tables=[model.__table__ for model in models])

now = datetime.now().replace(microsecond=0)
deadline = now + timedelta(seconds=30)

def configs():
    with SessionLocal() as db:
        return {row.level: Config.serialize(row) for row in Config.list(db)}

def balance():
    with SessionLocal() as db:
        return int(db.execute(select(Wallet.balance).where(Wallet.user_id == 3)).scalar_one())

def game_snapshot(gid):
    with SessionLocal() as db:
        g = db.get(Game, gid)
        return (g.status, g.sold_amount, g.commission_amount, g.prize_pool,
                g.autopilot_ready_at, g.scheduled_start_at)

def maintenance_state():
    with SessionLocal() as db:
        return Config.maintenance_paused(db)

def seed():
    with SessionLocal() as db:
        db.add_all([User(id=i, tg_user_id=10000+i) for i in range(1, 6)])
        db.flush()
        for level in AUTOPILOT_LEVELS:
            db.add(GameAutopilotConfig(
                level=level, enabled=int(level != "MEDIUM"), scheduler_mode="AUTO",
                start_mode="AUTO", draw_mode="AUTO", card_price=5000,
                commission_rate="0.1000", min_unique_players=2,
            ))
        def game(gid, level, status, source, topic, sold=0):
            return Game(
                id=gid, tg_group_id=-100123, tg_topic_id=topic, admin_user_id=1,
                status=status, game_level=level, execution_source=source,
                card_price=5000, draw_mode="AUTO", draw_interval_seconds=5,
                sold_amount=sold, commission_amount=sold//10, prize_pool=sold-sold//10,
                autopilot_ready_at=now, scheduled_start_at=deadline,
            )
        db.add_all([
            game(101, "LOW", "LOBBY", "SYSTEM", 6, 15000),
            game(102, "MEDIUM", "RUNNING", "SYSTEM", 7),
            game(103, "HIGH", "LOBBY", "ADMIN", 8),
            game(104, "HIGH", "ENDED", "SYSTEM", 8),
        ])
        db.flush()
        db.add(GameAutoDraw(
            game_id=102, status="RUNNING", interval_seconds=5,
            sequence_json=[1, 2, 3], cursor=1, started_by=1,
        ))
        WalletService.credit(
            db, user_id=3, amount=16000, reason="ADJUST",
            idempotency_key="pr72-test-seed",
        )
        for pid, qty in [(201, 1), (202, 2)]:
            tx = WalletService.debit(
                db, user_id=3, amount=5000*qty, reason="BUY_CARDS",
                idempotency_key=f"pr72-test-buy-{pid}", ref_type="GAME", ref_id=101,
            )
            db.add(GamePurchase(id=pid, game_id=101, user_id=3, qty=qty,
                unit_price=5000, total_price=5000*qty, wallet_tx_id=tx.id))
        db.flush()
        for cid, pid in [(301, 201), (302, 202), (303, 202)]:
            db.add(GameCard(id=cid, game_id=101, user_id=3, purchase_id=pid,
                numbers_json={"test": cid}, fingerprint=f"pr72-{cid}", display_serial=cid))
        db.commit()

seed()
original_configs = configs()
original_games = {gid: game_snapshot(gid) for gid in range(101, 105)}
assert not maintenance_state() and balance() == 1000

# Only authentication is replaced; the real route, permission checks, service,
# transaction, audit log and database are exercised. No application lifespan
# is started, so background workers/Telegram cannot run.
app = FastAPI()
app.include_router(mini.router)
actor = {"roles": ["SUPER_ADMIN"], "id": 2}

def identity():
    return mini.MiniAdminIdentity(user_id=actor["id"], tg_user_id=10000+actor["id"], roles=actor["roles"])

def test_db():
    with SessionLocal() as db:
        yield db

app.dependency_overrides[mini.get_mini_admin_identity] = identity
app.dependency_overrides[get_db] = test_db

client = TestClient(app, raise_server_exceptions=False)
runtime_url = "/mini-api/admin/autopilot/runtime"
maintenance_url = "/mini-api/admin/autopilot/maintenance"
readiness_url = "/mini-api/admin/autopilot/readiness"

def checked(response, status=200):
    assert response.status_code == status, f"HTTP {response.status_code}, expected {status}: {response.text[:400]}"
    # Expected HTTP errors may have a plain-text body (e.g. intentional 500).
    # Keep successful response JSON assertions strict.
    if status >= 400:
        return None
    return response.json()

assert checked(client.get(runtime_url))["maintenance_paused"] is False
actor.update(roles=["GAME_OPERATOR"], id=4)
assert checked(client.get(runtime_url))["can_manage_maintenance"] is False
checked(client.put(maintenance_url, json={"paused": True}), 403)
actor.update(roles=["FINANCE_ADMIN"], id=5)
checked(client.get(runtime_url), 403)
checked(client.put(maintenance_url, json={"paused": True}), 403)
actor.update(roles=["SUPER_ADMIN"], id=2)
checked(client.put(maintenance_url, json={"paused": "true"}), 422)
assert not maintenance_state() and configs() == original_configs
print("MAINTENANCE_RBAC_AND_VALIDATION=PASS", flush=True)

# A failed audit must roll back both the maintenance flag and cleared deadlines.
with patch.object(AdminAuditService, "record", side_effect=RuntimeError("test rollback")):
    response = client.put(maintenance_url, json={"paused": True})
    assert response.status_code == 500
assert not maintenance_state() and game_snapshot(101) == original_games[101]
print("MAINTENANCE_TRANSACTION_ROLLBACK=PASS", flush=True)

# Real MySQL row-lock barrier: hold a worker tick after it acquired its lane
# and maintenance setting locks, then issue pause in another transaction.
entered, release, pause_started, pause_finished = (threading.Event() for _ in range(4))

def held_tick(*args, **kwargs):
    entered.set()
    if not release.wait(12):
        raise AssertionError("test worker release timed out")
    return "waiting_players"

def request_pause():
    pause_started.set()
    try:
        with TestClient(app, raise_server_exceptions=False) as other:
            return checked(other.put(maintenance_url, json={"paused": True}))
    finally:
        pause_finished.set()

with patch.object(Worker, "_manage_active", side_effect=held_tick):
    with ThreadPoolExecutor(max_workers=2) as pool:
        tick = pool.submit(Worker._run_level, "LOW")
        try:
            assert entered.wait(8), "worker did not reach active game"
            pause = pool.submit(request_pause)
            assert pause_started.wait(3)
            assert not pause_finished.wait(0.5), "pause returned while worker transaction was still open"
        finally:
            release.set()
        assert tick.result(timeout=15) == "waiting_players"
        result = pause.result(timeout=15)
assert result["ok"] and result["paused"] is True and result["reset_lobbies"] == 1
assert maintenance_state()
assert checked(client.get(runtime_url))["maintenance_paused"] is True
assert configs() == original_configs
assert game_snapshot(101) == ("LOBBY", 15000, 1500, 13500, None, None)
for gid in (102, 103, 104):
    assert game_snapshot(gid) == original_games[gid]
with SessionLocal() as db:
    auto = db.get(GameAutoDraw, 102)
    assert auto.status == "RUNNING" and auto.cursor == 1
    assert Worker.countdowns_for_games(db, {101: "LOW"}) == {}
    audits = db.execute(select(AdminAuditLog).where(AdminAuditLog.action == "autopilot.maintenance.update")).scalars().all()
    assert len(audits) == 1 and audits[0].actor_user_id == 2 and audits[0].details_json["paused"] is True
assert balance() == 1000
with patch.object(Worker, "_active_game", side_effect=AssertionError("paused tick reached game operations")):
    assert Worker._run_level("LOW") == "maintenance_paused"
    assert Worker._run_level("HIGH") == "maintenance_paused"
    assert Worker._run_level("MEDIUM") == "disabled"
readiness = checked(client.get(readiness_url))
assert readiness["maintenance_paused"] and all(
    not item["checks"]["maintenance_clear"] and not item["ready_to_generate"]
    for item in readiness["levels"]
)
print("MAINTENANCE_MYSQL_LOCK_BARRIER=PASS", flush=True)
print("MAINTENANCE_PERSISTENCE_AND_RUNNING_GAME=PASS", flush=True)

# Repeat pause is idempotent and keeps unrelated level configurations intact.
repeat = checked(client.put(maintenance_url, json={"paused": True}))
assert repeat["before"] is True and repeat["reset_lobbies"] == 0
assert configs() == original_configs

# Level switch is independent of every other configuration and removes stale deadlines.
with SessionLocal() as db:
    g = db.get(Game, 101)
    g.autopilot_ready_at = now
    g.scheduled_start_at = deadline
    db.commit()
level_url = "/mini-api/admin/autopilot/config/LOW"
off = checked(client.put(level_url, json={"enabled": False}))
assert off["item"]["enabled"] is False
changed = configs()
assert changed["MEDIUM"] == original_configs["MEDIUM"] and changed["HIGH"] == original_configs["HIGH"]
for key, value in original_configs["LOW"].items():
    if key not in {"enabled", "updated_by", "updated_at"}:
        assert changed["LOW"][key] == value, key
assert game_snapshot(101)[4:] == (None, None)
checked(client.put(level_url, json={"enabled": True, "scheduler_mode": "AUTO", "start_mode": "AUTO", "draw_mode": "AUTO"}))
assert maintenance_state() and Worker._run_level("LOW") == "maintenance_paused"
print("AUTOPILOT_LEVEL_SWITCH_API=PASS", flush=True)

# Actual wallet credits and existing refund notification path (Telegram mocked).
# Cancel while maintenance is active; a running game or unrelated operator is denied.
close_url = "/mini-api/admin/games/101/close-lobby"
payload = {"cancel_reason": "PR72 isolated test", "idempotency_key": "pr72-close-test-101"}
actor.update(roles=["GAME_OPERATOR"], id=4)
checked(client.post(close_url, json=payload), 403)
actor.update(roles=["SUPER_ADMIN"], id=2)
checked(client.post("/mini-api/admin/games/102/close-lobby", json=payload), 400)
# Failed audit must leave both the wallet and the game unchanged, and send
# no premature refund notification.
with patch.object(AdminAuditService, "record", side_effect=RuntimeError("test close rollback")), \
     patch.object(mini, "_mini_send_topic_message", return_value=True) as send:
    checked(client.post(close_url, json=payload), 500)
    send.assert_not_called()
assert balance() == 1000 and game_snapshot(101)[:4] == ("LOBBY", 15000, 1500, 13500)
print("SYSTEM_LOBBY_CLOSE_ROLLBACK_NO_NOTICE=PASS", flush=True)

# Two requests with DIFFERENT keys race on the same game. Deliberately hold
# the first notification; a new session must already see committed refunds.
notice_entered, release_notice, second_started, second_finished = (threading.Event() for _ in range(4))

def held_notice(*args, **kwargs):
    assert balance() == 16000
    assert game_snapshot(101)[:4] == ("ENDED", 0, 0, 0)
    notice_entered.set()
    if not release_notice.wait(12):
        raise AssertionError("test notification timed out")
    return True

def close_request(body, started=None):
    if started is not None:
        started.set()
    try:
        with TestClient(app, raise_server_exceptions=False) as other:
            return checked(other.post(close_url, json=body))
    finally:
        if started is not None:
            second_finished.set()

with patch.object(mini, "_mini_send_topic_message", side_effect=held_notice) as send:
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(close_request, payload)
        try:
            assert notice_entered.wait(8), "notification did not begin"
            second = pool.submit(close_request, {**payload, "idempotency_key": "pr72-concurrent-close-101"}, second_started)
            assert second_started.wait(3)
            assert not second_finished.wait(0.5), "concurrent close escaped the notification lock"
        finally:
            release_notice.set()
        closed = first.result(timeout=15)
        concurrent = second.result(timeout=15)
    replay = checked(client.post(close_url, json=payload))
    for result in (closed, concurrent, replay):
        assert result["game"]["status"] == "ENDED"
        assert result["refund_notify"]["refund_total"] == 15000
        assert result["refund_notify"]["notification_status_unknown"] is False
    assert send.call_count == 1, "duplicate buyer notification"
print("SYSTEM_LOBBY_CONCURRENT_CLOSE_AND_COMMIT_FIRST=PASS", flush=True)
assert balance() == 16000
assert game_snapshot(101)[:4] == ("ENDED", 0, 0, 0)
with SessionLocal() as db:
    refunds = db.execute(select(WalletTx).where(
        WalletTx.direction == "CREDIT", WalletTx.ref_type == "GAME", WalletTx.ref_id == 101
    )).scalars().all()
    assert {(tx.idempotency_key, tx.amount) for tx in refunds} == {
        ("LOBBY_REFUND:game:101:purchase:201", 5000),
        ("LOBBY_REFUND:game:101:purchase:202", 10000),
    }
    assert len(refunds) == 2
    assert db.execute(select(func.count(GameCard.id)).where(GameCard.game_id == 101)).scalar_one() == 3
    assert db.execute(select(func.count(GameEvent.id)).where(GameEvent.game_id == 101, GameEvent.kind == "GAME_LOBBY_CLOSED")).scalar_one() == 1
    assert db.execute(select(func.count(AdminAuditLog.id)).where(
        AdminAuditLog.action == "game.lobby.close", AdminAuditLog.target_id == 101
    )).scalar_one() == 1
assert Worker._run_level("LOW") == "maintenance_paused"
print("SYSTEM_LOBBY_REFUND_LEDGER_AND_REPLAY=PASS", flush=True)

# A normally finished game must not masquerade as a cancelled lobby.
checked(client.post("/mini-api/admin/games/104/close-lobby", json=payload), 409)
# Seed a second test lobby and buy one card with a real test-wallet debit.
with SessionLocal() as db:
    db.add(Game(id=105, tg_group_id=-100123, tg_topic_id=8, admin_user_id=1,
        status="LOBBY", game_level="HIGH", execution_source="SYSTEM",
        card_price=5000, sold_amount=5000, commission_amount=500, prize_pool=4500))
    db.flush()
    tx = WalletService.debit(db, user_id=3, amount=5000, reason="BUY_CARDS",
        idempotency_key="pr72-test-buy-203", ref_type="GAME", ref_id=105)
    db.add(GamePurchase(id=203, game_id=105, user_id=3, qty=1,
        unit_price=5000, total_price=5000, wallet_tx_id=tx.id))
    db.commit()
assert balance() == 11000
# A notification exception after financial commit must not reverse the refund
# or make the API falsely claim delivery. The subsequent replay may deliver.
close2 = "/mini-api/admin/games/105/close-lobby"
payload2 = {"cancel_reason": "PR72 notification failure", "idempotency_key": "pr72-close-test-105"}
with patch.object(mini, "_mini_notify_lobby_cancel_refunds", side_effect=RuntimeError("test notification failure")):
    result = checked(client.post(close2, json=payload2))
assert result["game"]["status"] == "ENDED"
assert result["refund_notify"]["notification_status_unknown"] is True
assert result["refund_notify"]["refund_total"] == 5000
assert balance() == 16000
with patch.object(mini, "_mini_send_topic_message", return_value=False) as send:
    result = checked(client.post(close2, json=payload2))
    assert result["refund_notify"]["notify_failed"] == 1
    assert result["refund_notify"]["notification_status_unknown"] is False
    assert result["refund_notify"]["refund_total"] == 5000
    assert send.call_count == 3
assert balance() == 16000
with SessionLocal() as db:
    assert db.execute(select(func.count(WalletTx.id)).where(
        WalletTx.direction == "CREDIT", WalletTx.ref_type == "GAME", WalletTx.ref_id == 105
    )).scalar_one() == 1
print("SYSTEM_LOBBY_NOTIFICATION_FAILURE_SAFE=PASS", flush=True)


# Resuming preserves each saved configuration and permits the creation branch.
# Creation itself is mocked here: only the worker's gate/control flow is tested.
before_resume = configs()
resumed = checked(client.put(maintenance_url, json={"paused": False}))
assert resumed["before"] is True and resumed["paused"] is False
assert not maintenance_state() and configs() == before_resume
assert checked(client.get(runtime_url))["maintenance_paused"] is False
with patch.object(Worker, "_latest_ended_game", return_value=None), \
     patch.object(GameService, "create_game", return_value=object()) as create, \
     patch.object(Worker, "_ensure_draw_mode"):
    assert Worker._run_level("LOW") == "created"
    create.assert_called_once()
assert game_snapshot(102) == original_games[102]
assert balance() == 16000
print("MAINTENANCE_RESUME=PASS", flush=True)
print("PR72_DISPOSABLE_MYSQL_INTEGRATION=PASS", flush=True)
client.close()
engine.dispose()
