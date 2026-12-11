"""Stop periodic workers and drain their synchronous cycles."""
import asyncio
import logging
from threading import Event
from typing import TypeVar

from redis.exceptions import ConnectionError

from app.core.redis_client import RedisLock

T = TypeVar("T")


class WorkerShutdown:
    def __init__(self) -> None:
        self._stop = Event()
        self._wake = asyncio.Event()

    def request(self) -> None:
        self._stop.set()
        self._wake.set()

    def is_set(self) -> bool:
        return self._stop.is_set()

    async def wait(self) -> None:
        await self._wake.wait()


async def wait_for_completion(task: asyncio.Future[T]) -> T:
    """Propagate cancellation after the task finishes, even if cancelled repeatedly."""
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            if task.cancelled():
                raise
            cancelled = True
    result = task.result()
    if cancelled:
        raise asyncio.CancelledError
    return result


def shutdown_requested(shutdown: WorkerShutdown | None) -> bool:
    return shutdown is not None and shutdown.is_set()


def expected_lock_disconnect(exc: Exception, shutdown: WorkerShutdown | None) -> bool:
    # AuthenticationError, BusyLoadingError and other subclasses have distinct
    # causes. Redis wraps socket resets and refusal in the base ConnectionError.
    return type(exc) is ConnectionError and shutdown_requested(shutdown)


def release_worker_lock(
    lock: RedisLock, shutdown: WorkerShutdown | None, log: logging.Logger, worker: str,
) -> None:
    try:
        lock.release(raise_on_error=True)
    except Exception as exc:
        if expected_lock_disconnect(exc, shutdown):
            log.info("%s: Redis disconnected during shutdown (lock release)", worker)
        else:
            log.exception("%s lock release failed", worker)
