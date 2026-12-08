# backend/app/api/endpoints/agent.py
from fastapi import APIRouter, HTTPException, Query
from typing import Dict, Any
import logging

from app.services.ai_agent_service import analyze_stock_with_gemini, get_cached_analysis

logger = logging.getLogger(__name__)

router = APIRouter()

@router.get("/cached_analysis")
async def cached_analysis(
    symbols: str = Query(..., description="Comma-separated stock symbols, at most 50"),
    timeframe: str = Query("1day", description="Timeframe of the analysis"),
) -> Dict[str, Any]:
    """
    Returns the AI analyses that are still cached for the given symbols, without generating new ones.
    Symbols without a cached analysis are omitted. Used by the watchlist, so opening it costs no model calls.
    """
    # Symbols are used as given: the analysis cache is keyed by the symbol exactly as it was requested.
    requested = [s.strip() for s in symbols.split(",") if s.strip()][:50]
    result: Dict[str, Any] = {}
    for symbol in requested:
        analysis = get_cached_analysis(symbol, timeframe)
        if analysis:
            result[symbol] = {
                "overall_bias": analysis.get("overall_bias"),
                "generated_at": analysis.get("generated_at"),
            }
    return result


@router.get("/analyze") # Changed to GET, or could be POST with query params
async def analyze_stock(
    symbol: str = Query(..., description="Stock symbol to analyze"),
    timeframe: str = Query("1day", description="Timeframe for technical analysis (e.g., '1day', '1hour')")
):
    """
    Endpoint to receive stock symbol and timeframe, and return AI agent's analysis.
    The stock state is now calculated on the backend.
    """
    logger.info(f"Received request for AI analysis for symbol: {symbol}, timeframe: {timeframe}")
    
    analysis_result = await analyze_stock_with_gemini(symbol, timeframe)
    
    if analysis_result is None:
        raise HTTPException(status_code=500, detail="Failed to get analysis from AI agent.")
    
    return analysis_result