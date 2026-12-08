from datetime import datetime, timezone
from fastapi import APIRouter, Query
from app.services.outlook_service import get_forecast_service, get_signal_stats_service
from app.services.stock_state_service import get_stock_state_for_analysis
from app.services.price_service import get_stock_price_service, summarize_daily_prices
from app.services.macd_service import get_macd_data_service
from app.services.rsi_service import get_rsi_data_service
from app.services.bollinger_service import get_bollinger_data_service
from app.services.news_service import get_stock_news_service
from app.services.fundamental_service import get_fundamental_data_service

router = APIRouter()

@router.get("/stock/{symbol}/price")
async def get_stock_data(symbol: str, interval: str = "1day"):
    return await get_stock_price_service(symbol, interval)


@router.get("/stock/{symbol}/macd")
async def get_macd_data(symbol: str, interval: str = "1day"):
    return await get_macd_data_service(symbol, interval)

@router.get("/stock/{symbol}/rsi")
async def get_rsi_data(symbol: str, interval: str = "1day", period: int = 14):
    return await get_rsi_data_service(symbol, interval, period)

@router.get("/stock/{symbol}/bollinger")
async def get_bollinger_data(symbol: str, interval: str = "1day", period: int = 20, num_std: int = 2):
    return await get_bollinger_data_service(symbol, interval, period, num_std)

@router.get("/stock/{symbol}/news")
async def get_stock_news(symbol: str, time_range_days: int = 7):
    return await get_stock_news_service(symbol, time_range_days)

@router.get("/stock/{symbol}/quote")
async def get_stock_quote(symbol: str):
    """
    Latest daily bar, change against the previous close and recent closes. Built from the cached
    daily price series, so it is end-of-day data rather than a real-time quote.
    """
    price_payload = await get_stock_price_service(symbol, "1day")
    return summarize_daily_prices(symbol, price_payload)

@router.get("/stock/{symbol}/forecast")
async def get_forecast(symbol: str, horizon: int = Query(5, ge=1, le=10, description="Trading days ahead")):
    """
    Expected price range for the next trading days (daily data), from the model with the best
    walk-forward backtest among random walk, EWMA volatility and ARIMA. A statistical range, not a
    price target.
    """
    return await get_forecast_service(symbol, horizon)

@router.get("/stock/{symbol}/signal_stats")
async def get_signal_stats(symbol: str, horizon: int = Query(5, ge=1, le=10, description="Trading days ahead")):
    """
    What the stock's price did over the next trading days after past occurrences of each signal,
    compared with the base rate over all days (daily data).
    """
    return await get_signal_stats_service(symbol, horizon)

@router.get("/stock/{symbol}/state")
async def get_stock_state(symbol: str, timeframe: str = "1day"):
    """
    Returns the rule-based technical, fundamental and news state that the AI analysis is based on.
    """
    stock_state = await get_stock_state_for_analysis(symbol, timeframe)
    return {
        **stock_state.model_dump(),
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }

@router.get("/stock/{symbol}/fundamental")
async def get_fundamental_data(symbol: str, period: str = "quarter", limit: int = 4):
    return await get_fundamental_data_service(symbol, period, limit)