import asyncio
import time

import pytest
import redis

from app.cache import redis_cache as rc
from app.cache.single_flight import single_flight


class BrokenRedis:
    def __init__(self):
        self.calls = 0

    def _fail(self, *args, **kwargs):
        self.calls += 1
        raise redis.ConnectionError("unreachable")

    get = setex = delete = _fail


def test_falls_back_to_memory_and_skips_redis_after_a_failure(monkeypatch):
    broken = BrokenRedis()
    monkeypatch.setattr(rc, "redis_client", broken)
    rc._redis_down_until = 0.0

    assert rc.get_cached_data("k") is None  # first call hits Redis and fails
    assert broken.calls == 1

    rc.set_cached_data("k", {"a": 1}, ex=60)
    assert rc.get_cached_data("k") == {"a": 1}
    assert broken.calls == 1  # Redis is skipped while marked down


def test_memory_entries_expire(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(rc.time, "monotonic", lambda: now[0])
    rc.set_cached_data("k", {"a": 1}, ex=10)
    assert rc.get_cached_data("k") == {"a": 1}
    now[0] += 11
    assert rc.get_cached_data("k") is None


def test_memory_cache_is_bounded():
    for i in range(rc._MEMORY_CACHE_MAX_ENTRIES + 50):
        rc.set_cached_data(f"k{i}", {"i": i}, ex=60)
    assert len(rc._memory_cache) == rc._MEMORY_CACHE_MAX_ENTRIES


def test_clear_cache():
    rc.set_cached_data("k", {"a": 1}, ex=60)
    rc.clear_cache("k")
    assert rc.get_cached_data("k") is None


def test_single_flight_shares_one_call():
    calls = []

    async def work():
        calls.append(1)
        await asyncio.sleep(0.05)
        return 42

    async def main():
        return await asyncio.gather(*[single_flight("key", work) for _ in range(5)])

    assert asyncio.run(main()) == [42] * 5
    assert len(calls) == 1


def test_single_flight_shares_errors_and_releases_the_key():
    async def fail():
        await asyncio.sleep(0.01)
        raise ValueError("boom")

    async def ok():
        return "ok"

    async def main():
        results = await asyncio.gather(*[single_flight("key", fail) for _ in range(3)], return_exceptions=True)
        assert all(isinstance(r, ValueError) for r in results)
        return await single_flight("key", ok)

    assert asyncio.run(main()) == "ok"


def test_single_flight_runs_different_keys_concurrently():
    async def work():
        await asyncio.sleep(0.2)
        return 1

    async def main():
        start = time.monotonic()
        await asyncio.gather(single_flight("a", work), single_flight("b", work))
        return time.monotonic() - start

    assert asyncio.run(main()) < 0.35


@pytest.mark.parametrize("raw,expected", [
    (None, ["http://localhost:3000", "https://monodara.github.io"]),
    ('["https://a.com", "https://b.com"]', ["https://a.com", "https://b.com"]),
    ("['http://localhost:3000']", ["http://localhost:3000"]),
    ("https://a.com, https://b.com", ["https://a.com", "https://b.com"]),
])
def test_cors_origins_parsing(raw, expected):
    from app.config.settings import _parse_cors_origins

    assert _parse_cors_origins(raw) == expected
