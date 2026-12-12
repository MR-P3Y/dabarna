"""Opt-in real migration regression. Requires a NEW disposable MySQL schema."""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

if os.getenv("DAVARNA_FRESH_MIGRATION_TEST") != "I_ACK_DISPOSABLE_DB":
    raise unittest.SkipTest("disposable migration database required")
RECOVER = Path(__file__).resolve().parents[2] / "dev/release/recover-pr77-ddl.py"
url = make_url(os.environ["DATABASE_URL"])
if url.host != "davarna-mysql" or url.database != "davarna_fresh_release_regression":
    raise RuntimeError("unexpected migration test destination")


class FreshMigrationTests(unittest.TestCase):
    def test_fresh_upgrade_and_repeat_preserve_records(self):
        engine = create_engine(url)
        self.addCleanup(engine.dispose)
        self.assertEqual(inspect(engine).get_table_names(), [])
        def upgrade(target, **extra):
            subprocess.run([sys.executable, "-m", "alembic", "upgrade", target],
                           env={**os.environ, **extra}, check=True)
        upgrade("20261128_0015")
        with engine.begin() as conn:
            conn.execute(text("INSERT INTO users (id,tg_user_id,first_name) VALUES (9001,9001,'fixture')"))
            conn.execute(text("INSERT INTO wallets (user_id,balance) VALUES (9001,12345)"))
            conn.execute(text("INSERT INTO roles (name) VALUES ('PR77_FIXTURE_ADMIN')"))
            conn.execute(text("INSERT INTO user_roles (user_id,role_id) SELECT 9001,id FROM roles "
                              "WHERE name='PR77_FIXTURE_ADMIN'"))
            conn.execute(text("INSERT INTO app_settings (k,v_json) VALUES ('pr77_preservation_fixture',:value)"),
                         {"value": '{"keep":true}'})
            before = self._protected_rows(conn)
        with tempfile.TemporaryDirectory(prefix="pr77-ddl-") as directory:
            self._verify_pr77_recovery(engine, Path(directory))
            journal = str(Path(directory) / "upgrade.json")
            upgrade("head", DAVARNA_PR77_DDL_JOURNAL=journal)
            subprocess.run([sys.executable, str(RECOVER), "--journal", journal, "--verify-upgraded"], check=True)
        with engine.begin() as conn:
            self.assertEqual(conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one(), "20261211_0016")
            self.assertEqual(self._protected_rows(conn), before)
        upgrade("head")
        with engine.connect() as conn:
            self.assertEqual(self._protected_rows(conn), before)
            self.assertEqual(len(conn.execute(text("SHOW TRIGGERS")).all()), 5)
        cols={c["name"] for c in inspect(engine).get_columns("games")}
        self.assertTrue({"draw_mode","game_rule","card_layout_version","scheduled_start_at","autopilot_ready_at"} <= cols)
        self._verify_draw_intervals(engine)

    @staticmethod
    def _protected_rows(conn):
        return tuple(conn.execute(text(query)).all() for query in (
            "SELECT id,tg_user_id,first_name FROM users ORDER BY id",
            "SELECT user_id,role_id FROM user_roles ORDER BY id",
            "SELECT user_id,balance FROM wallets ORDER BY user_id",
            "SELECT k,v_json FROM app_settings ORDER BY k",
            "SELECT level,enabled,start_mode,game_rule,draw_interval_seconds FROM game_autopilot_configs ORDER BY level",
        ))

    def _verify_pr77_recovery(self, engine, directory):
        source = Path(__file__).resolve().parents[1] / "alembic/versions/20261211_0016_draw_intervals.py"
        spec = importlib.util.spec_from_file_location("pr77_migration", source)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        with engine.begin() as bind:
            guard = migration._triggers(bind)[migration.GUARD]
            changes = {**guard, "SQL_MODE": "NO_ENGINE_SUBSTITUTION", "CHARACTER_SET_CLIENT": "latin1",
                       "COLLATION_CONNECTION": "latin1_swedish_ci"}
            bind.exec_driver_sql(f"DROP TRIGGER {migration.GUARD}")
            migration._create(bind, changes, {migration.GUARD: changes})
            bind.exec_driver_sql("CREATE TRIGGER pr77_test_peer BEFORE UPDATE ON games FOR EACH ROW SET @pr77_test_peer=1")
            before = migration._snapshot(bind)
            self.assertEqual(before["triggers"][migration.GUARD]["SQL_MODE"], "NO_ENGINE_SUBSTITUTION")
            original_create = migration._create
            original_precision = migration._precision

            def failing_create(connection, trigger, triggers):
                if trigger["TRIGGER_NAME"] == migration.ACTIVATE and "UTC_TIMESTAMP(6)" in trigger["ACTION_STATEMENT"]:
                    raise OSError("injected CREATE failure")
                original_create(connection, trigger, triggers)

            def failing_alter(connection, digits):
                original_precision(connection, digits)
                if digits == 6:
                    raise OSError("injected failure after committed ALTER")

            for label, method, replacement in (("create", "_create", failing_create),
                                                ("alter", "_precision", failing_alter)):
                journal = directory / f"{label}.json"
                with patch.dict(os.environ, {"DAVARNA_PR77_DDL_JOURNAL": str(journal)}), \
                        patch.object(migration, method, replacement):
                    with self.assertRaisesRegex(OSError, "injected"):
                        migration._migrate(bind)
                self.assertEqual(migration._snapshot(bind), before)
            bind.exec_driver_sql(f"DROP TRIGGER {migration.GUARD}")

        args = [sys.executable, str(RECOVER), "--journal", str(journal)]
        subprocess.run(args + ["--restore", "--writers-stopped"], check=True)
        subprocess.run(args, check=True)
        with engine.begin() as bind:
            self.assertEqual(migration._snapshot(bind), before)
            bind.exec_driver_sql("DROP TRIGGER pr77_test_peer")

    def _verify_draw_intervals(self, engine):
        from app.services.game_draw_mode_service import sequence_commitment

        sequence = list(range(1, 91))
        one_second = []
        with engine.begin() as conn:
            for index, level in enumerate(("LOW", "MEDIUM", "HIGH")):
                # Exercise the actual trigger at every speed, including legacy manual-created AUTO games.
                for seconds in (*range(1, 11), 15, 11):
                    game_id = 10000 + index * 100 + seconds
                    params = {"gid": game_id, "level": level, "seconds": seconds,
                              "sequence": json.dumps(sequence), "commitment": sequence_commitment(sequence)}
                    conn.execute(text("INSERT INTO games (id,tg_group_id,status,admin_user_id,card_price,"
                                      "game_level,draw_mode,draw_interval_seconds) "
                                      "VALUES (:gid,1,'LOBBY',9001,5000,:level,'AUTO',:seconds)"), params)
                    conn.execute(text("INSERT INTO game_auto_draws "
                                      "(game_id,status,interval_seconds,sequence_json,sequence_commitment,started_by) "
                                      "VALUES (:gid,'ARMED',:seconds,:sequence,:commitment,9001)"), params)
                    start = text("UPDATE games SET status='RUNNING' WHERE id=:gid")
                    if seconds == 11:
                        with self.assertRaisesRegex(DBAPIError, "valid auto draw interval"):
                            conn.execute(start, params)
                        continue
                    conn.execute(start, params)
                    result = conn.execute(text("SELECT status, TIMESTAMPDIFF(MICROSECOND, started_at,next_draw_at) "
                                               "FROM game_auto_draws WHERE game_id=:gid"), params).one()
                    self.assertEqual(tuple(result), ("RUNNING", seconds * 1_000_000))
                    with self.assertRaisesRegex(DBAPIError, "permanently locked"):
                        conn.execute(text("UPDATE games SET draw_interval_seconds=:different WHERE id=:gid"),
                                     {**params, "different": 10 if seconds == 15 else 15})
                    if seconds == 1:
                        one_second.append(game_id)
                    else:
                        conn.execute(text("UPDATE game_auto_draws SET status='STOPPED' WHERE game_id=:gid"), params)
            conn.execute(text("UPDATE game_auto_draws SET next_draw_at=UTC_TIMESTAMP(6) WHERE interval_seconds=1"))
        self._measure_worker(engine, one_second)

    def _measure_worker(self, engine, game_ids):
        from app.core import redis_client
        from app.services.game_auto_draw_worker import DRAW_POLL_SECONDS, GameAutoDrawWorker
        import redis

        with tempfile.TemporaryDirectory(prefix="pr77-redis-") as directory:
            socket = Path(directory) / "redis.sock"
            process = subprocess.Popen(
                ["redis-server", "--port", "0", "--unixsocket", str(socket), "--save", "",
                 "--appendonly", "no", "--dir", directory],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            try:
                for _ in range(100):
                    if socket.exists():
                        break
                    time.sleep(0.02)
                url = f"unix://{socket}"
                with redis.Redis.from_url(url) as probe:
                    self.assertTrue(probe.ping())
                redis_client.close_redis()
                last_seen = {}
                gaps = []
                with patch.object(redis_client, "REDIS_URL", url):
                    until = time.monotonic() + 15
                    while time.monotonic() < until:
                        stats = GameAutoDrawWorker.run_once()
                        self.assertEqual(stats["failed"], 0)
                        with engine.connect() as conn:
                            counts = dict(conn.execute(text(
                                "SELECT game_id, COUNT(*) FROM game_called_numbers GROUP BY game_id"
                            )).all())
                        now = time.monotonic()
                        for gid, count in counts.items():
                            previous, at = last_seen.get(gid, (0, now))
                            if count > previous:
                                self.assertEqual(count, previous + 1)
                                if previous:
                                    gaps.append(now - at)
                                last_seen[gid] = (count, now)
                        if all(counts.get(gid, 0) >= 3 for gid in game_ids):
                            break
                        time.sleep(DRAW_POLL_SECONDS)
                self.assertEqual(set(last_seen), set(game_ids))
                self.assertEqual(len(gaps), 6)
                self.assertLess(max(gaps), 2)
                with engine.connect() as conn:
                    for game_id in game_ids:
                        params = {"gid": game_id}
                        numbers = conn.execute(text("SELECT number FROM game_called_numbers WHERE game_id=:gid "
                                                    "ORDER BY id"), params).scalars().all()
                        self.assertEqual(numbers, [1, 2, 3])
                        events = conn.execute(text("SELECT COUNT(*) FROM game_events WHERE game_id=:gid "
                                                   "AND kind='NUMBER_CALLED'"), params).scalar_one()
                        self.assertEqual(events, len(numbers))
                print("Three concurrent AUTO lanes, observed 1s gaps:", [round(gap, 3) for gap in gaps])
            finally:
                redis_client.close_redis()
                process.terminate()
                process.wait(timeout=5)
