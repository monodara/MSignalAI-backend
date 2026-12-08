import json
import logging
import time
from typing import Any, Dict, Optional, Tuple, cast

import redis

from app.config.settings import REDIS_URL, REDIS_HOST, REDIS_PORT, REDIS_DB, REDIS_PASSWORD

logger = logging.getLogger(__name__)

# Fail fast instead of hanging a request when Redis is unreachable.
_REDIS_TIMEOUT_SECONDS = 2
# After a Redis failure, skip Redis for this long and use the in-memory cache instead.
_REDIS_RETRY_AFTER_SECONDS = 30
# Upper bound for the in-memory fallback cache.
_MEMORY_CACHE_MAX_ENTRIES = 500

if REDIS_URL:
    redis_client = redis.Redis.from_url(
        REDIS_URL,
        decode_responses=True,
        socket_connect_timeout=_REDIS_TIMEOUT_SECONDS,
        socket_timeout=_REDIS_TIMEOUT_SECONDS,
    )
else:
    redis_kwargs: Dict[str, Any] = {
        "host": REDIS_HOST,
        "port": REDIS_PORT,
        "db": REDIS_DB,
        "decode_responses": True,
        "socket_connect_timeout": _REDIS_TIMEOUT_SECONDS,
        "socket_timeout": _REDIS_TIMEOUT_SECONDS,
    }
    if REDIS_PASSWORD:
        redis_kwargs["password"] = REDIS_PASSWORD
    redis_client = redis.Redis(**redis_kwargs)

# key -> (expires_at (monotonic seconds), JSON string)
_memory_cache: Dict[str, Tuple[float, str]] = {}
_redis_down_until = 0.0


def _redis_available() -> bool:
    return time.monotonic() >= _redis_down_until


def _mark_redis_down(error: Exception) -> None:
    global _redis_down_until
    if _redis_available():
        logger.warning(
            f"Redis unavailable, falling back to in-memory cache for {_REDIS_RETRY_AFTER_SECONDS}s: {error}"
        )
    _redis_down_until = time.monotonic() + _REDIS_RETRY_AFTER_SECONDS


def _memory_get(key: str) -> Optional[str]:
    entry = _memory_cache.get(key)
    if entry is None:
        return None
    expires_at, value = entry
    if expires_at <= time.monotonic():
        _memory_cache.pop(key, None)
        return None
    return value


def _memory_set(key: str, value: str, ex: int) -> None:
    now = time.monotonic()
    if len(_memory_cache) >= _MEMORY_CACHE_MAX_ENTRIES:
        # Drop expired entries first; if still full, drop the entries that expire soonest.
        for k in [k for k, (exp, _) in _memory_cache.items() if exp <= now]:
            _memory_cache.pop(k, None)
        while len(_memory_cache) >= _MEMORY_CACHE_MAX_ENTRIES:
            oldest = min(_memory_cache, key=lambda k: _memory_cache[k][0])
            _memory_cache.pop(oldest, None)
    _memory_cache[key] = (now + ex, value)


def get_cached_data(key: str) -> Optional[Dict[str, Any]]:
    """
    Retrieves cached data. Uses Redis when it is reachable, otherwise an in-memory cache.
    Parses from JSON string.
    """
    if _redis_available():
        try:
            cached_data = redis_client.get(key)
            if cached_data:
                return json.loads(cast(str, cached_data))
            return None
        except redis.RedisError as e:
            _mark_redis_down(e)

    cached = _memory_get(key)
    return json.loads(cached) if cached else None


def set_cached_data(key: str, data: Dict[str, Any], ex: int = 60) -> None:
    """
    Caches data. Writes to Redis when it is reachable, otherwise to an in-memory cache.
    Serializes to JSON string.
    """
    payload = json.dumps(data)
    if _redis_available():
        try:
            redis_client.setex(key, ex, payload)
            return
        except redis.RedisError as e:
            _mark_redis_down(e)

    _memory_set(key, payload, ex)


def clear_cache(key: str) -> None:
    """
    Deletes a key from the cache.
    """
    _memory_cache.pop(key, None)
    if _redis_available():
        try:
            redis_client.delete(key)
        except redis.RedisError as e:
            _mark_redis_down(e)
