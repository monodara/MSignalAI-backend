# backend/app/services/stock_state_service.py
import logging
import asyncio
from typing import Any, Dict, Optional
from fastapi import HTTPException

from app.cache.single_flight import single_flight
from app.schemas.stock_state import StockState, TechnicalState, FundamentalState, NewsState, FundamentalStateItem, OutlookState
from app.services.outlook_service import get_outlook_state
from app.services.macd_service import get_macd_data_service
from app.services.rsi_service import get_rsi_data_service
from app.services.bollinger_service import get_bollinger_data_service
from app.services.news_service import get_stock_news_service
from app.services.fundamental_service import get_fundamental_data_service
from app.services.technical_state_rules import get_technical_state
from app.services.news_state_rules import get_news_state

logger = logging.getLogger(__name__)

UNKNOWN_ITEM = {"status": "Unknown", "color": "#9CA3AF"}


async def _load_fundamental_state(symbol: str) -> FundamentalState:
    fundamental_data_raw = await get_fundamental_data_service(symbol, period="quarter", limit=4)
    state: Dict[str, Any] = fundamental_data_raw.get("fundamentalState", {})
    return FundamentalState(
        profitability=FundamentalStateItem(**state.get("profitability", UNKNOWN_ITEM)),
        growth=FundamentalStateItem(**state.get("growth", UNKNOWN_ITEM)),
        cashflow=FundamentalStateItem(**state.get("cashflow", UNKNOWN_ITEM)),
        balanceSheet=FundamentalStateItem(**state.get("balanceSheet", UNKNOWN_ITEM)),
        valuationContext=FundamentalStateItem(**state.get("valuationContext", UNKNOWN_ITEM)),
    )


async def _load_technical_state(symbol: str, timeframe: str) -> TechnicalState:
    # The three indicators share one price request (see single_flight in the price service).
    macd_data, rsi_data, bollinger_data = await asyncio.gather(
        get_macd_data_service(symbol, timeframe),
        get_rsi_data_service(symbol, timeframe),
        get_bollinger_data_service(symbol, timeframe),
    )
    return get_technical_state(macd_data, rsi_data, bollinger_data)


async def _load_news_state(symbol: str) -> NewsState:
    # News is a nice-to-have input: if it cannot be fetched or formatted, continue without it
    # instead of failing the whole analysis.
    try:
        news_data = await get_stock_news_service(symbol, time_range_days=7)
    except HTTPException as e:
        logger.warning(f"Stock state: continuing without news for {symbol}: {e.detail}")
        news_data = []
    return get_news_state(news_data)


async def _load_outlook(symbol: str, timeframe: str) -> Optional[OutlookState]:
    # The 5-day range and signal history are built from daily bars only.
    if timeframe != "1day":
        return None
    return await get_outlook_state(symbol)


async def _build_stock_state(symbol: str, timeframe: str) -> StockState:
    # Fundamentals, technicals, news and the outlook are independent, so load them in parallel.
    # return_exceptions=True lets every branch finish, so no failure is left unobserved.
    fundamental, technical, news, outlook = await asyncio.gather(
        _load_fundamental_state(symbol),
        _load_technical_state(symbol, timeframe),
        _load_news_state(symbol),
        _load_outlook(symbol, timeframe),
        return_exceptions=True,
    )

    # Fundamentals and technicals are required; news and the outlook handle their own errors.
    for result in (fundamental, technical, news):
        if isinstance(result, BaseException):
            raise result
    if isinstance(outlook, BaseException):
        logger.warning(f"Stock state: continuing without outlook for {symbol}: {outlook}")
        outlook = None

    return StockState(
        symbol=symbol,
        timeframe=timeframe,
        technical_state=technical,
        fundamental_state=fundamental,
        news_state=news,
        outlook=outlook,
    )


async def get_stock_state_for_analysis(symbol: str, timeframe: str = "1day") -> StockState:
    """
    Aggregates all necessary data (technical, fundamental, news) to construct a StockState object.

    The analysis page asks for the signals and for the AI analysis at the same time and both need
    this state, so concurrent calls for the same symbol and timeframe share one computation.
    """
    return await single_flight(f"stock_state:{symbol}:{timeframe}", lambda: _build_stock_state(symbol, timeframe))
