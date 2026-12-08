# backend/tests/conftest.py
import os
import sys
from pathlib import Path

import pytest

# Tests must never reach real services. Set dummy configuration before the app is imported.
os.environ["GEMINI_API_KEY"] = "test-key"
os.environ["TWELVE_DATA_API_KEY"] = "test-key"
os.environ["FMP_API_KEY"] = "test-key"
os.environ["TAVILY_API_KEY"] = "test-key"
os.environ["REDIS_URL"] = "redis://127.0.0.1:1/0"
os.environ.pop("REDIS_HOST", None)

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.cache import redis_cache  # noqa: E402


@pytest.fixture(autouse=True)
def memory_cache_only():
    """Run every test against the in-memory cache, starting empty."""
    redis_cache._memory_cache.clear()
    redis_cache._redis_down_until = float("inf")
    yield
    redis_cache._memory_cache.clear()
    redis_cache._redis_down_until = 0.0
