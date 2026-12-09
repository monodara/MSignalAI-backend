# backend/app/services/outlook_service.py
"""
Service layer for the 5-day expected range (forecast.py) and the signal history stats
(signal_stats.py). Both use daily prices only, are cached until the next daily bar, and run their
CPU-bound work in a worker thread so they do not block other requests.
"""
import asyncio
import logging
from typing import Any, Dict, Optional

from app.cache.redis_cache import get_cached_data, set_cached_data
from app.cache.single_flight import single_flight
from app.schemas.stock_state import OutlookSignal, OutlookState
from app.services.forecast import compute_forecast
from app.services.price_service import get_stock_price_service
from app.services.signal_stats import compute_signal_stats

logger = logging.getLogger(__name__)

DEFAULT_HORIZON = 5
CACHE_SECONDS = 86400  # daily data: results only change with a new bar


async def _cached_daily_computation(kind: str, symbol: str, horizon: int, compute) -> Dict[str, Any]:
    price = await get_stock_price_service(symbol, "1day")
    closes = price["data"]["close"]
    timestamps = price["data"]["timestamps"]
    # Keyed by the last bar, so a new daily bar produces a new result.
    # v3: calibrated ranges and Benjamini-Hochberg q-values.
    cache_key = f"{kind}:v3:{symbol}:{horizon}:{timestamps[-1][:10] if timestamps else 'none'}"

    cached = get_cached_data(cache_key)
    if cached:
        return cached

    async def run() -> Dict[str, Any]:
        result = await asyncio.to_thread(compute, closes, timestamps, horizon)
        result = {"symbol": symbol, **result}
        if result.get("status") == "success":
            set_cached_data(cache_key, result, ex=CACHE_SECONDS)
        return result

    return await single_flight(cache_key, run)


async def get_forecast_service(symbol: str, horizon: int = DEFAULT_HORIZON) -> Dict[str, Any]:
    return await _cached_daily_computation("forecast", symbol, horizon, compute_forecast)


async def get_signal_stats_service(symbol: str, horizon: int = DEFAULT_HORIZON) -> Dict[str, Any]:
    return await _cached_daily_computation("signal_stats", symbol, horizon, compute_signal_stats)


def build_outlook_state(forecast: Dict[str, Any], stats: Dict[str, Any]) -> Optional[OutlookState]:
    """Compact summary of both results for the AI analysis input."""
    if forecast.get("status") != "success" and stats.get("status") != "success":
        return None

    outlook = OutlookState(horizon_trading_days=forecast.get("horizon") or stats.get("horizon") or DEFAULT_HORIZON)

    if forecast.get("status") == "success":
        last_close = forecast["last_close"]
        final = forecast["bands"][-1]
        variant = forecast.get("variant", "normal")
        model = forecast["backtest"]["models"][forecast["model"]][variant]
        outlook.range_model = forecast["model"] if variant == "normal" else f"{forecast['model']} (calibrated)"
        outlook.range_80_low_pct = round((final["p10"] / last_close - 1) * 100, 2)
        outlook.range_80_high_pct = round((final["p90"] / last_close - 1) * 100, 2)
        outlook.backtest_coverage_80 = model["coverage_80"]
        outlook.backtest_independent_windows = forecast["backtest"]["independent_windows"]

    if stats.get("status") == "success":
        outlook.base_up_share = stats["base"]["up_share"]
        outlook.base_median_return_pct = round(stats["base"]["median"] * 100, 2)
        for row in stats["signals"]:
            if not row["active"]:
                continue
            outlook.active_signals.append(OutlookSignal(
                signal=row["label"],
                occurrences=row["n"],
                too_few_occurrences=bool(row.get("too_few")),
                up_share=row.get("up_share"),
                median_return_pct=round(row["median"] * 100, 2) if "median" in row else None,
                p_value=row.get("p_value"),
                q_value=row.get("q_value"),
            ))
    return outlook


async def get_outlook_state(symbol: str) -> Optional[OutlookState]:
    """Outlook for the AI analysis. Failures are logged and return None instead of failing the analysis."""
    forecast, stats = await asyncio.gather(
        get_forecast_service(symbol), get_signal_stats_service(symbol), return_exceptions=True
    )
    if isinstance(forecast, BaseException):
        logger.warning(f"Outlook: forecast unavailable for {symbol}: {forecast}")
        forecast = {}
    if isinstance(stats, BaseException):
        logger.warning(f"Outlook: signal stats unavailable for {symbol}: {stats}")
        stats = {}
    return build_outlook_state(forecast, stats)
