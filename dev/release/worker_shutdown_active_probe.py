"""Isolated subprocess fixture for Core's enabled-worker drain test."""
import logging
import os
import runpy
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from sqlalchemy import text

from app import main
from app.core import config as cfg
from app.core.db import SessionLocal, engine
from app.core.worker_shutdown import WorkerShutdown
from app.models.game import GameAutoDraw
from app.models.game_autopilot import GameAutopilotConfig
from app.services import crypto_worker, game_auto_draw_worker, game_autopilot_worker

MARKERS = Path("/tmp/davarna-worker-fixture")
DATABASE = "sqlite+pysqlite:////tmp/davarna-worker-fixture.db"
REDIS = "redis://qa-redis:6379/0"


def gate(name):
    (MARKERS / name).touch()
    deadline = time.monotonic() + 10
    while not (MARKERS / "release").is_file():
        if time.monotonic() >= deadline:
            raise TimeoutError(f"fixture timed out in {name}")
        time.sleep(0.02)


def gated_session(name):
    @contextmanager
    def open_session():
        with SessionLocal() as db:
            db.execute(text("SELECT 1"))
            gate(name)
            yield db
    return open_session


class Provider(BaseHTTPRequestHandler):
    def do_GET(self):
        if (MARKERS / "crypto").exists():
            (MARKERS / "extra-provider-request").touch()
        gate("crypto")
        response = b'{"data":[],"meta":{"fingerprint":"second-page"}}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)


def exercise():
    if (os.getenv("DAVARNA_WORKER_FIXTURE") != "DISPOSABLE_ONLY"
            or cfg.DATABASE_URL != DATABASE or cfg.REDIS_URL != REDIS):
        raise SystemExit("fixture requires its disposable database and Redis alias")
    if not all((cfg.GAME_AUTO_DRAW_ENABLED, cfg.GAME_AUTOPILOT_RUNTIME_ENABLED,
                cfg.CRYPTO_PAYMENTS_ENABLED, cfg.CRYPTO_AUTO_CONFIRM_ENABLED)):
        raise SystemExit("all three worker lifecycles must be enabled")

    logging.basicConfig(level=logging.INFO)
    MARKERS.mkdir()
    GameAutoDraw.__table__.create(engine)
    GameAutopilotConfig.__table__.create(engine)
    game_auto_draw_worker.SessionLocal = gated_session("auto-draw")
    game_autopilot_worker.SessionLocal = gated_session("autopilot")
    # Use a loopback provider and a test watch address with no ledger writes.
    main.CryptoDepositService.configured_options = staticmethod(lambda: [{"network": "TRON"}])
    worker = crypto_worker.CryptoDepositWorker
    worker._network_open_destinations = staticmethod(lambda network: ["fixture-tron"] if network == "TRON" else [])
    worker._network_scan_since = staticmethod(lambda *args, **kwargs: crypto_worker._utcnow())

    request_stop = WorkerShutdown.request
    close_redis = main.close_redis

    def observe_stop(shutdown):
        request_stop(shutdown)
        (MARKERS / "shutdown").touch()

    def verify_close():
        for name in ("game_auto_draw_worker_task", "game_autopilot_worker_task", "crypto_worker_task"):
            task = getattr(main.app.state, name)
            if not task.done() or task.cancelled() or task.exception():
                raise RuntimeError(f"Redis close preceded successful worker termination: {name}")
        if (MARKERS / "extra-provider-request").exists():
            raise RuntimeError("crypto fetched an additional page after explicit shutdown")
        close_redis()
        print("FIXTURE_ALL_WORKERS_FINISHED_BEFORE_REDIS_CLOSE", flush=True)

    WorkerShutdown.request = observe_stop
    main.close_redis = verify_close
    with ThreadingHTTPServer(("127.0.0.1", 0), Provider) as provider:
        cfg.CRYPTO_TRONGRID_BASE_URL = f"http://127.0.0.1:{provider.server_port}"
        thread = threading.Thread(target=provider.serve_forever, daemon=True)
        thread.start()
        try:
            runpy.run_module("app.server", run_name="__main__")
        finally:
            provider.shutdown()
            thread.join(timeout=3)


if __name__ == "__main__":
    exercise()
