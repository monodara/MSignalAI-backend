import asyncio
import logging
from typing import Any, Dict
from fastapi import HTTPException
from datetime import datetime, timezone
from app.cache.redis_cache import get_cached_data, set_cached_data
from app.cache.single_flight import single_flight
from app.database.crud import insert_stock_data
from app.services.twelve_data import fetch_time_series, search_symbols
from app.config.settings import MARKET_ETFS

logger = logging.getLogger(__name__)

# Daily data covers about two years, which the 5-day range backtest and the signal history stats
# need. Twelve Data charges one credit per request regardless of size. Intraday stays smaller.
DAILY_OUTPUTSIZE = 500
INTRADAY_OUTPUTSIZE = 200


def price_outputsize(interval: str) -> int:
    return DAILY_OUTPUTSIZE if interval == "1day" else INTRADAY_OUTPUTSIZE


def price_cache_key(symbol: str, interval: str) -> str:
    # v2: daily series grew from 200 to 500 bars.
    return f"price:v2:{symbol}:{interval}"


async def get_stock_price_service(symbol: str, interval: str = "1day"):
    cache_key = price_cache_key(symbol, interval)
    cached_data = get_cached_data(cache_key)
    if cached_data:
        return cached_data

    # MACD, RSI and Bollinger Bands all ask for the same prices at the same time. Share one provider
    # call between them instead of spending the (rate-limited) data provider quota three times.
    return await single_flight(cache_key, lambda: _load_stock_price(symbol, interval))


async def _load_stock_price(symbol: str, interval: str = "1day"):
    cache_key = price_cache_key(symbol, interval)
    cached_data = get_cached_data(cache_key)
    if cached_data:
        return cached_data

    try:
        # Fetch historical data
        data = await fetch_time_series(symbol, interval, outputsize=price_outputsize(interval))

        if not data or not data.get("values"):
            raise HTTPException(status_code=502, detail="Failed to fetch price data: No values returned from data provider.")

        # Process data
        timestamps = [v["datetime"] for v in data["values"]]
        open_prices = [float(v["open"]) for v in data["values"]]
        high_prices = [float(v["high"]) for v in data["values"]]
        low_prices = [float(v["low"]) for v in data["values"]]
        close_prices = [float(v["close"]) for v in data["values"]]
        volumes = [int(v["volume"]) for v in data["values"]]

        # Reverse to chronological order
        timestamps.reverse()
        open_prices.reverse()
        high_prices.reverse()
        low_prices.reverse()
        close_prices.reverse()
        volumes.reverse()

        # Create cached payload
        cached_payload = {
            "meta": {
                "symbol": symbol,
                "interval": interval,
                "currency": data.get("meta", {}).get("currency"),
                "exchange": data.get("meta", {}).get("exchange"),
                "source": "twelve_data",
                "last_updated": datetime.now(timezone.utc).isoformat(),
            },
            "data": {
                "timestamps": timestamps,
                "open": open_prices,
                "high": high_prices,
                "low": low_prices,
                "close": close_prices,
                "volume": volumes,
            }
        }
        logger.info(f"Price Service: Successfully processed {len(timestamps)} data points for {symbol}-{interval}.")

        # Store into database
        rows = [
        {
            "datetime": ts,
            "open": open_,
            "high": high,
            "low": low,
            "close": close,
            "volume": volume,
        }
        for ts, open_, high, low, close, volume in zip(
            timestamps,
            open_prices,
            high_prices,
            low_prices,
            close_prices,
            volumes,
        )
    ]
        await insert_stock_data(symbol, interval, rows)
        logger.info(f"Price Service: Stored data for {symbol}-{interval} in DB.")

        # Store into Redis
        ttl = 86400 if interval == "1day" else 300  # Update everyday / every 5 minutes
        set_cached_data(cache_key, cached_payload, ex=ttl)
        logger.info(f"Price Service: Cached data for {symbol}-{interval} with TTL {ttl}.")

        return cached_payload
    except HTTPException:
        # Re-raise HTTPExceptions that were already generated
        raise
    except Exception as e:
        logger.error(f"Price Service: Unexpected error during processing for {symbol}-{interval}: {e}")
        raise HTTPException(status_code=500, detail=f"An unexpected error occurred while processing price data: {e}")

# Number of recent daily closes returned for the home page sparklines.
ETF_HISTORY_POINTS = 30


def summarize_daily_prices(symbol: str, price_payload: Dict[str, Any]) -> Dict[str, Any]:
    """
    Builds a compact summary (latest bar, change against the previous close, recent closes)
    from a daily price payload.
    """
    data = price_payload["data"]
    meta = price_payload["meta"]
    closes = data["close"]

    close = closes[-1]
    previous_close = closes[-2] if len(closes) >= 2 else None
    change = close - previous_close if previous_close is not None else None
    change_percent = (change / previous_close * 100) if previous_close else None

    return {
        "symbol": symbol,
        "close": close,
        "open": data["open"][-1],
        "high": data["high"][-1],
        "low": data["low"][-1],
        "volume": data["volume"][-1],
        "datetime": data["timestamps"][-1],
        "currency": meta.get("currency"),
        "exchange": meta.get("exchange"),
        "previous_close": previous_close,
        "change": round(change, 4) if change is not None else None,
        "change_percent": round(change_percent, 4) if change_percent is not None else None,
        "history": closes[-ETF_HISTORY_POINTS:],
    }


async def _load_etf_summary(symbol: str) -> Dict[str, Any]:
    info = MARKET_ETFS[symbol]
    base = {"symbol": symbol, "name": info["name"], "display_name": info["display_name"]}
    try:
        price_payload = await get_stock_price_service(symbol, interval="1day")
        logger.info(f"Market ETFs Service: Fetched data for ETF {symbol}.")
        return {**summarize_daily_prices(symbol, price_payload), **base}
    except HTTPException as e:
        logger.warning(f"Market ETFs Service: Failed to fetch data for ETF {symbol}: {e.detail}")
        return {**base, "error": e.detail}
    except Exception as e:
        logger.error(f"Market ETFs Service: Unexpected error for ETF {symbol}: {e}")
        return {**base, "error": f"Unexpected error: {e}"}


async def get_market_etfs_service():
    cache_key = "market_etfs:summary:v2"  # v2: adds change, history and display_name
    cached = get_cached_data(cache_key)
    if cached:
        logger.debug("Market ETFs Service: Cache hit.")
        return cached

    logger.debug("Market ETFs Service: Cache miss. Fetching ETF data...")
    summaries = await asyncio.gather(*[_load_etf_summary(symbol) for symbol in MARKET_ETFS])
    result = {summary["symbol"]: summary for summary in summaries}

    set_cached_data(cache_key, result, ex=300)
    logger.info("Market ETFs Service: Cached market ETFs summary.")
    return result




async def search_stock_service(keyword: str):
    cache_key = f"search_stock:{keyword}"
    cached_data = get_cached_data(cache_key)
    if cached_data:
        logger.debug(f"Search Service: Cache hit for {keyword}")
        return cached_data

    logger.debug(f"Search Service: Cache miss for {keyword}. Searching symbols...")
    data = await search_symbols(keyword)
    
    set_cached_data(cache_key, data, ex=3600) # Cache for 1 hour
    logger.info(f"Search Service: Cached search results for {keyword}.")
    return data
