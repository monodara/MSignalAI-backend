# backend/app/cache/single_flight.py
import asyncio
from typing import Awaitable, Callable, Dict, TypeVar

T = TypeVar("T")

_in_flight: Dict[str, "asyncio.Future"] = {}


async def single_flight(key: str, factory: Callable[[], Awaitable[T]]) -> T:
    """
    Runs `factory()` once per key at a time. Callers that arrive while a call for the same key is
    still running wait for that call and share its result (or its exception) instead of starting
    a duplicate one.

    This avoids paying twice for the same slow, rate-limited work (data provider calls, LLM calls)
    when several requests ask for it before the first one has filled the cache, e.g. MACD, RSI and
    Bollinger Bands all needing the same prices, or the analysis page requesting the signals and the
    AI analysis at the same time.
    """
    task = _in_flight.get(key)
    if task is None:
        task = asyncio.ensure_future(factory())
        _in_flight[key] = task

        def _cleanup(done: "asyncio.Future") -> None:
            if _in_flight.get(key) is done:
                del _in_flight[key]

        task.add_done_callback(_cleanup)

    # shield: if one waiting caller is cancelled (e.g. the client disconnects), the shared call
    # keeps running for the others.
    return await asyncio.shield(task)
