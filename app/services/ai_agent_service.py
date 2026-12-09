# backend/app/services/ai_agent_service.py
import logging
from datetime import datetime, timezone
from typing import Dict, Any, Optional, List
from fastapi import HTTPException
from google.genai import errors
from pydantic import BaseModel

from app.config.settings import GEMINI_MODEL, GEMINI_ANALYSIS_MODEL
from app.services.gemini_formatter import client, generate_content_with_retry, is_quota_exhausted, is_transient_gemini_error
from app.services.stock_state_service import get_stock_state_for_analysis
from app.cache.redis_cache import get_cached_data, set_cached_data # Import caching utilities

logger = logging.getLogger(__name__)

OUTLOOK_INSTRUCTIONS = (
    "The `outlook` field holds historical statistics from daily data, not predictions. "
    "Write `outlook_summary` from it in 2-3 short sentences, rounding percentages to whole numbers "
    "(one decimal for returns) and q-values to two decimals: state the 80% range for the horizon in percent "
    "together with how often that range held in the backtest, and for each active signal compare how often "
    "the price rose afterwards with the base rate, always giving the number of occurrences. "
    "Judge significance by q_value, the p-value adjusted for testing many signals at once: call a difference "
    "not statistically significant when q_value is 0.05 or higher or occurrences are too few. "
    "Never turn these numbers into a price target, a forecast of direction or a recommendation. "
    "If `outlook` is null, set `outlook_summary` to an empty string."
)


def analysis_cache_key(symbol: str, timeframe: str) -> str:
    # v4: the outlook uses calibrated ranges and q-values.
    return f"ai_analysis:v4:{symbol}:{timeframe}"


def get_cached_analysis(symbol: str, timeframe: str = "1day") -> Optional[Dict[str, Any]]:
    """Returns a previously generated analysis if it is still cached. Never calls the model."""
    return get_cached_data(analysis_cache_key(symbol, timeframe))


async def analyze_stock_with_gemini(symbol: str, timeframe: str = "1day") -> Optional[Dict[str, Any]]:
    """
    Analyzes the stock state using the Gemini AI model and returns a structured analysis.
    The stock state is now calculated on the backend.
    """
    if not client:
        logger.error("Gemini client is not configured, cannot analyze stock.")
        return None

    cache_key = analysis_cache_key(symbol, timeframe)
    cached_analysis = get_cached_data(cache_key)
    if cached_analysis:
        logger.info(f"AI Agent Service: Cache hit for {symbol}-{timeframe}.")
        return cached_analysis

    logger.info(f"AI Agent Service: Cache miss for {symbol}-{timeframe}. Generating new analysis.")

    # Get the complete stock state from the new service
    stock_state = await get_stock_state_for_analysis(symbol, timeframe)

    # Define the expected response schema for the AI agent's analysis
    AGENT_ANALYSIS_SCHEMA = {
        "type": "OBJECT",
        "properties": {
            "overall_bias": {
                "type": "STRING",
                "enum": ["Bullish", "Bearish", "Neutral", "Bullish (Cautious)", "Bearish (Cautious)"]
            },
            "technical_summary": {"type": "STRING"},
            "fundamental_summary": {"type": "STRING"},
            "outlook_summary": {"type": "STRING"},
            "risk_factors": {"type": "ARRAY", "items": {"type": "STRING"}}
        },
        "required": ["overall_bias", "technical_summary", "fundamental_summary", "outlook_summary", "risk_factors"]
    }

    # Construct a detailed prompt for the Gemini model
    user_content: List[Any] = [
        "You are an expert financial analyst AI. Your task is to analyze the provided stock's state across technical, fundamental, and news aspects, and generate a concise, structured analysis.",
        f"Here is the stock's current state:\n{stock_state.model_dump_json(indent=2)}",
        OUTLOOK_INSTRUCTIONS,
        "Based on this information, provide an analysis in the following JSON format:"
    ]

    try:
        logger.info(f"Invoking Gemini for stock analysis: {stock_state.symbol}")
        logger.debug(f"Prompt sent to Gemini: {user_content}")
        
        config = {
            "response_mime_type": "application/json",
            "response_schema": AGENT_ANALYSIS_SCHEMA,
        }
        try:
            response = await generate_content_with_retry(
                model=GEMINI_ANALYSIS_MODEL, contents=user_content, config=config
            )
        except errors.APIError as e:
            # The analysis model has a small free daily quota. When it is used up, fall back to the
            # general model so the feature keeps working.
            if not is_quota_exhausted(e) or GEMINI_ANALYSIS_MODEL == GEMINI_MODEL:
                raise
            logger.warning(
                f"{GEMINI_ANALYSIS_MODEL} daily quota exhausted, falling back to {GEMINI_MODEL} for {symbol}."
            )
            response = await generate_content_with_retry(
                model=GEMINI_MODEL, contents=user_content, config=config
            )
        
        analysis = response.parsed
        
        if analysis:
            if isinstance(analysis, BaseModel):
                analysis_dict = analysis.model_dump()
            elif isinstance(analysis, dict):
                analysis_dict = analysis
            else:
                logger.warning(f"Gemini returned unexpected analysis type for {stock_state.symbol}: {type(analysis)}")
                return None
            
            analysis_dict["generated_at"] = datetime.now(timezone.utc).isoformat()
            set_cached_data(cache_key, analysis_dict, ex=3600) # Cache for 1 hour
            logger.info(f"AI Agent Service: Cached analysis for {symbol}-{timeframe}.")
            return analysis_dict
        else:
            logger.warning(f"Gemini returned no parsed analysis for {stock_state.symbol}. Raw text: {response.text}")
            return None

    except errors.APIError as e:
        logger.error(f"Gemini API error while analyzing {symbol}: {e}")
        if is_quota_exhausted(e):
            raise HTTPException(
                status_code=503,
                detail="The AI analysis has reached its daily usage limit. Please try again tomorrow.",
            )
        if is_transient_gemini_error(e):
            raise HTTPException(
                status_code=503,
                detail="The AI service is busy right now. Please try again in a few seconds.",
            )
        return None
    except Exception as e:
        logger.error(f"Error analyzing stock with Gemini for {symbol}: {e}")
        return None
