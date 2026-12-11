from __future__ import annotations

import asyncio
import logging
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import Mock

import pytest
from redis import Redis
from redis.exceptions import AuthenticationError, ConnectionError

os.environ.setdefault("DATABASE_URL", "sqlite+pysqlite:///:memory:")
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:1/0")

from app import main
from app.core import redis_client
from app.core.redis_client import RedisLock
from app.core.worker_shutdown import WorkerShutdown
from app.server import DavarnaServer
from app.services import crypto_worker, game_auto_draw_worker, game_autopilot_worker


@pytest.fixture
def disposable_redis(monkeypatch):
    executable = os.getenv("DAVARNA_TEST_REDIS_SERVER") or shutil.which("redis-server")
    if not executable or os.name != "posix":
        pytest.skip("requires a local redis-server with Unix socket support")

    redis_client.close_redis()
    with tempfile.TemporaryDirectory(prefix="davarna-redis-") as directory:
        socket = Path(directory) / "redis.sock"
        url = f"unix://{socket}?socket_connect_timeout=0.2&socket_timeout=0.5"
        process = subprocess.Popen(
            [executable, "--port", "0", "--unixsocket", str(socket), "--unixsocketperm", "700",
             "--dir", directory, "--save", "", "--appendonly", "no"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            with Redis.from_url(url) as probe:
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline and process.poll() is None:
                    try:
                        if probe.ping():
                            break
                    except ConnectionError:
                        time.sleep(0.02)
                else:
                    pytest.fail("disposable Redis did not start")

            monkeypatch.setattr(redis_client, "REDIS_URL", url)
            yield process
        finally:
            redis_client.close_redis()
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5)


@pytest.fixture
def disable_workers(monkeypatch):
    for flag in ("CRYPTO_PAYMENTS_ENABLED", "GAME_AUTO_DRAW_ENABLED", "GAME_AUTOPILOT_RUNTIME_ENABLED"):
        monkeypatch.setattr(main.cfg, flag, False)


@pytest.mark.parametrize("stopping", [False, True])
def test_real_redis_disconnect_at_lock_acquisition(disposable_redis, stopping, monkeypatch, caplog):
    async def exercise():
        shutdown = WorkerShutdown()
        loop = asyncio.get_running_loop()
        entered = asyncio.Event()
        resume = threading.Event()
        original_acquire = RedisLock.acquire

        def acquire(lock):
            loop.call_soon_threadsafe(entered.set)
            assert resume.wait(5)
            return original_acquire(lock)

        monkeypatch.setattr(RedisLock, "acquire", acquire)
        database = Mock()
        monkeypatch.setattr(game_auto_draw_worker, "SessionLocal", database)
        assert redis_client.get_redis().ping()
        cycle = asyncio.create_task(
            asyncio.to_thread(game_auto_draw_worker.GameAutoDrawWorker.run_once, shutdown)
        )
        try:
            await asyncio.wait_for(entered.wait(), 5)
            if stopping:
                shutdown.request()
            disposable_redis.terminate()
            await asyncio.to_thread(disposable_redis.wait, 5)
        finally:
            resume.set()
        await cycle
        database.assert_not_called()

    with caplog.at_level(logging.INFO):
        asyncio.run(exercise())
    if stopping:
        assert "Redis disconnected during shutdown (lock acquisition)" in caplog.text
        assert all(record.exc_info is None for record in caplog.records)
    else:
        assert "auto draw worker lock unavailable" in caplog.text
        assert any(record.exc_info and isinstance(record.exc_info[1], ConnectionError)
                   for record in caplog.records)


@pytest.mark.parametrize("failure,expected", [(ConnectionError, True), (AuthenticationError, False),
                                             (RuntimeError, False)])
def test_shutdown_lock_release_keeps_unexpected_errors_visible(monkeypatch, caplog, failure, expected):
    async def exercise():
        shutdown = WorkerShutdown()
        lock = Mock()

        def acquire():
            shutdown.request()
            return True

        lock.acquire.side_effect = acquire
        lock.release.side_effect = failure("lock release test")
        monkeypatch.setattr(game_auto_draw_worker, "RedisLock", Mock(return_value=lock))
        database = Mock()
        monkeypatch.setattr(game_auto_draw_worker, "SessionLocal", database)
        game_auto_draw_worker.GameAutoDrawWorker.run_once(shutdown)
        database.assert_not_called()
        lock.release.assert_called_once_with(raise_on_error=True)

    with caplog.at_level(logging.INFO):
        asyncio.run(exercise())
    assert ("Redis disconnected during shutdown" in caplog.text) is expected
    assert any(record.exc_info for record in caplog.records) is not expected


def test_backend_startup_and_redis_pool_lifecycle(disposable_redis, disable_workers, monkeypatch):
    monkeypatch.setattr(main, "REDIS_STARTUP_RETRY_SECONDS", 0)
    async def exercise():
        async with main.lifespan(main.app):
            initial_client = redis_client.get_redis()
            assert initial_client.ping()
        assert redis_client.get_redis() is not initial_client

        disposable_redis.terminate()
        await asyncio.to_thread(disposable_redis.wait, 5)
        with pytest.raises(ConnectionError):
            async with main.lifespan(main.app):
                pytest.fail("backend became ready without Redis")
        assert redis_client._client is None

    asyncio.run(exercise())


def test_delayed_redis_socket_holds_startup(disposable_redis, disable_workers, monkeypatch):
    socket = Path(redis_client.REDIS_URL.removeprefix("unix://").split("?")[0])
    hidden = socket.with_name("pending.sock")
    socket.rename(hidden)
    attempted = threading.Event()
    original = Redis.ping

    def ping(client):
        try:
            return original(client)
        except ConnectionError:
            attempted.set()
            raise

    monkeypatch.setattr(Redis, "ping", ping)

    async def exercise():
        context = main.lifespan(main.app)
        startup = asyncio.create_task(context.__aenter__())
        try:
            assert await asyncio.to_thread(attempted.wait, 5)
            assert not startup.done()
        finally:
            hidden.rename(socket)
        await asyncio.wait_for(startup, 5)
        await context.__aexit__(None, None, None)

    asyncio.run(exercise())


@pytest.mark.parametrize("redis_first", [False, True])
def test_uvicorn_process_handles_sigterm(disposable_redis, redis_first):
    env = {
        **os.environ,
        "DATABASE_URL": "sqlite+pysqlite:///:memory:",
        "REDIS_URL": redis_client.REDIS_URL,
        "CRYPTO_PAYMENTS_ENABLED": "false",
        "GAME_AUTO_DRAW_ENABLED": "false",
        "GAME_AUTOPILOT_RUNTIME_ENABLED": "false",
    }
    with tempfile.TemporaryDirectory(prefix="davarna-uvicorn-") as directory:
        socket = Path(directory) / "uvicorn.sock"
        log_path = Path(directory) / "uvicorn.log"
        with log_path.open("wb") as output:
            process = subprocess.Popen(
                [sys.executable, "-c",
                 "import sys, uvicorn; from app.server import DavarnaServer, app; "
                 "DavarnaServer(uvicorn.Config(app, uds=sys.argv[1])).run()", str(socket)],
                env=env, stdout=output, stderr=subprocess.STDOUT,
            )
            try:
                deadline = time.monotonic() + 10
                while not socket.exists() and process.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.02)
                assert socket.exists(), log_path.read_text(encoding="utf-8")
                if redis_first:
                    disposable_redis.terminate()
                    assert disposable_redis.wait(timeout=5) == 0
                started = time.monotonic()
                process.terminate()
                if not redis_first:
                    disposable_redis.terminate()
                assert process.wait(timeout=10) in (0, -signal.SIGTERM)
                print(f"Uvicorn SIGTERM to exit (Redis first={redis_first}): {time.monotonic() - started:.3f}s")
                logs = log_path.read_text(encoding="utf-8")
                assert "Application shutdown complete." in logs
                assert "Traceback" not in logs
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=5)


def test_signal_stops_workers_and_cancellation_does_not_close_pool_early(monkeypatch, disable_workers):
    async def exercise():
        loop = asyncio.get_running_loop()
        entered = asyncio.Event()
        finish = threading.Event()
        completed = threading.Event()
        client = Mock()
        monkeypatch.setattr(main, "get_redis", lambda: client)
        close = Mock(side_effect=lambda: assert_completed(completed))
        monkeypatch.setattr(main, "close_redis", close)
        monkeypatch.setattr(main.cfg, "GAME_AUTO_DRAW_ENABLED", True)

        def cycle(shutdown):
            loop.call_soon_threadsafe(entered.set)
            assert finish.wait(5)
            assert shutdown.is_set()
            completed.set()
            return {"drawn": 0, "failed": 0}

        run_once = Mock(side_effect=cycle)
        monkeypatch.setattr(game_auto_draw_worker.GameAutoDrawWorker, "run_once", run_once)
        context = main.lifespan(main.app)
        await context.__aenter__()
        task = main.app.state.game_auto_draw_worker_task
        try:
            await asyncio.wait_for(entered.wait(), 5)
            server = DavarnaServer(Mock())
            server.handle_exit(signal.SIGTERM, None)
            await asyncio.wait_for(main.app.state.worker_shutdown.wait(), 5)
            assert server.should_exit
            task.cancel()
            await asyncio.sleep(0)
            task.cancel()
            exit_lifespan = asyncio.create_task(context.__aexit__(None, None, None))
            await asyncio.sleep(0)
            exit_lifespan.cancel()
            assert not task.done()
            close.assert_not_called()
        finally:
            finish.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(exit_lifespan, 5)
        assert task.cancelled()
        close.assert_called_once()
        run_once.assert_called_once()

    asyncio.run(exercise())


def assert_completed(completed: threading.Event) -> None:
    assert completed.is_set(), "Redis close preceded completion of the worker thread"


def test_active_crypto_scan_stops_before_next_page(disposable_redis, monkeypatch, caplog):
    worker = crypto_worker.CryptoDepositWorker
    reads = Mock()
    observations = Mock()
    monkeypatch.setattr(crypto_worker, "rotation_enabled", lambda: False)
    monkeypatch.setattr(worker, "_network_open_destinations", lambda _: ["test-ton-wallet"])
    monkeypatch.setattr(worker, "_network_scan_since", lambda *args, **kwargs: crypto_worker._utcnow())
    monkeypatch.setattr(worker, "_record_scan", observations)
    monkeypatch.setattr(crypto_worker, "SessionLocal", Mock(side_effect=AssertionError("unexpected transaction")))

    async def exercise():
        shutdown = WorkerShutdown()
        loop = asyncio.get_running_loop()
        entered = asyncio.Event()
        finish = threading.Event()
        response = Mock()
        response.json.return_value = {"data": [], "meta": {"fingerprint": "page-two"}}
        client = Mock()
        client.__enter__ = Mock(return_value=client)
        client.__exit__ = Mock(return_value=False)

        def first_page(*args, **kwargs):
            reads(*args, **kwargs)
            loop.call_soon_threadsafe(entered.set)
            assert finish.wait(5)
            return response

        client.get = first_page
        monkeypatch.setattr(crypto_worker.CryptoChainService, "_client", lambda: client)
        task = asyncio.create_task(crypto_worker.run_crypto_worker_forever(shutdown))
        try:
            await asyncio.wait_for(entered.wait(), 5)
            shutdown.request()
            disposable_redis.terminate()
            await asyncio.to_thread(disposable_redis.wait, 5)
        finally:
            finish.set()
        started = time.monotonic()
        await asyncio.wait_for(task, 5)
        print(f"Crypto scan drain after in-flight response: {time.monotonic() - started:.3f}s")
        reads.assert_called_once()
        observations.assert_not_called()

    with caplog.at_level(logging.INFO):
        asyncio.run(exercise())
    assert "Redis disconnected during shutdown (lock release)" in caplog.text
    assert not any(record.exc_info for record in caplog.records)


@pytest.mark.parametrize("module,worker",
                         [(crypto_worker, crypto_worker.CryptoDepositWorker),
                          (game_autopilot_worker, game_autopilot_worker.GameAutopilotWorker)])
def test_other_workers_skip_queued_cycles_after_stop(monkeypatch, module, worker):
    shutdown = WorkerShutdown()
    shutdown.request()
    lock = Mock()
    monkeypatch.setattr(module, "RedisLock", lock)
    monkeypatch.setattr(main.cfg, "GAME_AUTOPILOT_RUNTIME_ENABLED", True)
    worker.run_once(shutdown)
    lock.assert_not_called()
