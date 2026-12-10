import json
import logging
import uuid
from threading import Lock

import redis
from redis.exceptions import RedisError

from app.core.config import REDIS_URL

log = logging.getLogger(__name__)
_client: redis.Redis | None = None
_client_lock = Lock()


def get_redis() -> redis.Redis:
    global _client
    with _client_lock:
        if _client is None:
            _client = redis.Redis.from_url(
                REDIS_URL, decode_responses=True, socket_connect_timeout=3, socket_timeout=3,
            )
        return _client


def close_redis() -> None:
    global _client
    with _client_lock:
        if _client is not None:
            client, _client = _client, None
            client.close()


class RedisLock:
    """
    Lock ساده با SET NX PX
    """
    def __init__(self, key: str, ttl_ms: int = 5000):
        self.key = key
        self.ttl_ms = ttl_ms
        self.token = uuid.uuid4().hex
        self.r = get_redis()

    def acquire(self) -> bool:
        return bool(self.r.set(self.key, self.token, nx=True, px=self.ttl_ms))

    def release(self, *, raise_on_error: bool = False) -> None:
        # آزادسازی امن (فقط اگر توکن خودش باشد)
        lua = """
        if redis.call("GET", KEYS[1]) == ARGV[1] then
          return redis.call("DEL", KEYS[1])
        else
          return 0
        end
        """
        try:
            self.r.eval(lua, 1, self.key, self.token)
        except RedisError:
            if raise_on_error:
                raise
            # A request may already have committed. Report the failure and
            # let the lock expire under its existing TTL.
            log.exception("Redis lock release failed: key=%s", self.key)


def idem_get(key: str) -> dict | None:
    r = get_redis()
    v = r.get(key)
    if not v:
        return None
    try:
        return json.loads(v)
    except Exception:
        return None


def idem_set(key: str, value: dict, ttl_sec: int = 3600) -> None:
    r = get_redis()
    r.setex(key, ttl_sec, json.dumps(value, ensure_ascii=False, separators=(",", ":")))
