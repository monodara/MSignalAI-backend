# backend/app/services/gemini_formatter.py
import asyncio
import json
import logging
import random
from typing import List, Dict, Any
import uuid
from fastapi import HTTPException
from google import genai
from google.genai import errors, types
from pydantic import BaseModel

from app.config.settings import GEMINI_API_KEY, GEMINI_MODEL

logger = logging.getLogger(__name__)

# Without a timeout a stuck Gemini call can hold a request for minutes. The value is in milliseconds.
GEMINI_TIMEOUT_MS = 60_000

client = (
    genai.Client(api_key=GEMINI_API_KEY, http_options=types.HttpOptions(timeout=GEMINI_TIMEOUT_MS))
    if GEMINI_API_KEY
    else None
)

EVENT_SCHEMA = {
    "type": "ARRAY",
    "items": {
        "type": "OBJECT",
        "properties": {
            # 事件来源文章在输入中的序号 (Python 层据此匹配来源链接)
            "article_index": {"type": "INTEGER"},
            # 基础分类
            "type": {
                "type": "STRING", 
                "enum": ["earnings", "company_event", "macro", "sector", "regulatory", "sentiment", "unknown"]
            },
            "headline": {"type": "STRING"},
            "summary": {"type": "STRING"},
            
            # 情感与信心
            "sentiment": {"type": "STRING", "enum": ["positive", "neutral", "negative", "unknown"]},
            "confidence": {"type": "NUMBER"}, # 0.0 到 1.0 之间
            
            # 影响评估
            "impact": {
                "type": "OBJECT",
                "properties": {
                    "level": {"type": "STRING", "enum": ["low", "medium", "high", "unknown"]},
                    "reason": {"type": "STRING"}
                },
                "required": ["level", "reason"]
            },
            "time_horizon": {"type": "STRING", "enum": ["immediate", "short", "mid", "long", "unknown"]},
            "directional_bias": {"type": "STRING", "enum": ["bullish", "bearish", "mixed", "unknown"]},
            
            # 价格风险 (金融建模核心)
            "price_relevance": {
                "type": "OBJECT",
                "properties": {
                    "gap_risk": {"type": "BOOLEAN"},
                    "volatility_risk": {"type": "STRING", "enum": ["low", "medium", "high", "unknown"]},
                    "trend_risk": {"type": "STRING", "enum": ["continuation", "reversal", "unclear", "unknown"]}
                },
                "required": ["gap_risk", "volatility_risk", "trend_risk"]
            },
            
            # 标签
            "tags": {"type": "ARRAY", "items": {"type": "STRING"}}
        },
        # 只要求 AI 必须生成它能从文字中推断出的东西
        "required": [
            "article_index", "type", "headline", "summary", "sentiment", "confidence", 
            "impact", "time_horizon", "directional_bias", "price_relevance"
        ]
    }
}

# Gemini regularly answers 503 "model is overloaded" or 429 for a few seconds. These are worth retrying.
TRANSIENT_STATUS_CODES = {429, 500, 502, 503, 504}
RETRY_DELAYS_SECONDS = (1.0, 3.0)


def is_quota_exhausted(error: Exception) -> bool:
    """True for a 429 caused by a daily quota (e.g. the free tier's requests per day), not a short burst."""
    return (
        isinstance(error, errors.APIError)
        and getattr(error, "code", None) == 429
        and "PerDay" in str(error)
    )


def is_transient_gemini_error(error: Exception) -> bool:
    """True for Gemini API errors that usually go away when the request is repeated within seconds."""
    return (
        isinstance(error, errors.APIError)
        and getattr(error, "code", None) in TRANSIENT_STATUS_CODES
        and not is_quota_exhausted(error)
    )


async def generate_content_with_retry(**kwargs: Any) -> Any:
    """
    Calls client.aio.models.generate_content and retries transient failures (overload, rate limit)
    with a short backoff. Non-transient errors, and transient ones that persist, are re-raised.
    """
    if client is None:
        raise RuntimeError("Gemini client is not configured.")

    for attempt in range(len(RETRY_DELAYS_SECONDS) + 1):
        try:
            return await client.aio.models.generate_content(**kwargs)
        except errors.APIError as e:
            if not is_transient_gemini_error(e) or attempt == len(RETRY_DELAYS_SECONDS):
                raise
            delay = RETRY_DELAYS_SECONDS[attempt] + random.uniform(0, 0.5)
            logger.warning(f"Gemini returned {e.code}, retrying in {delay:.1f}s (attempt {attempt + 1}).")
            await asyncio.sleep(delay)


def fast_thinking_config(model: str) -> Dict[str, Any]:
    """
    Generation config for extraction-style tasks that do not need deep reasoning.
    Gemini 3 models think at a high level by default, which took ~75s for a batch of news articles
    (vs ~6s with level "low"). Older models do not accept `thinking_level`, so nothing is added for them.
    """
    if "gemini-3" in model:
        return {"thinking_config": {"thinking_level": "low"}}
    return {}


def attach_article_metadata(events: List[Any], articles: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    Adds an id, timestamp and source to each event. IDs and sources are injected here instead of
    being generated by the model, which is more reliable.

    The model returns its own number of events (an article can yield zero or several), so an event
    is matched to its article through the `article_index` the model reports, never by list position.
    Events without a valid index are kept but get no source.
    """
    final_output: List[Dict[str, Any]] = []
    for item in events:
        if isinstance(item, BaseModel):
            event_dict = item.model_dump()
        elif isinstance(item, dict):
            event_dict = item.copy()
        else:
            logger.warning(f"Unexpected item type: {type(item)}")
            continue

        article_index = event_dict.pop("article_index", None)
        event_dict["id"] = str(uuid.uuid4())

        valid_index = (
            isinstance(article_index, int)
            and not isinstance(article_index, bool)
            and 0 <= article_index < len(articles)
        )
        if valid_index:
            article = articles[article_index]
            event_dict["timestamp"] = article.get("published_at")
            event_dict["raw_sources"] = [{
                "source": article.get("source"),
                "url": article.get("url"),
                "published_at": article.get("published_at"),
            }]
        else:
            logger.warning(f"News event has no valid article_index ({article_index!r}); leaving it without a source.")
            event_dict["timestamp"] = None
            event_dict["raw_sources"] = []

        final_output.append(event_dict)

    return final_output


async def format_news_with_gemini(raw_news_article_content: List[Dict[str, Any]], symbol: str) -> List[Dict[str, Any]]:
    """
    Formats raw news articles into structured Event objects using the Gemini LLM.
    Each event carries the source of the article it was extracted from.
    """
    if not client:
        logger.error("Gemini API key is not configured.")
        raise HTTPException(status_code=500, detail="Gemini API key is not configured.")

    if not raw_news_article_content:
        return []

    articles_input = "\n---\n".join([
        f"Article Index: {i}\nTitle: {a['title']}\nContent: {a['content']}"
        for i, a in enumerate(raw_news_article_content)
    ])
    user_content: List[Any] = [
        f"Stock Symbol: {symbol}",
        "Please analyze the following news articles individually and return an array of event objects. "
        "For every event, set article_index to the Article Index of the article it was extracted from:",
        articles_input
    ]

    try:
        logger.info(f"Invoking Gemini for symbol {symbol} with a single article.")
        
        response = await generate_content_with_retry(
            model=GEMINI_MODEL,
            contents=user_content,
            config={
                "system_instruction": (
                    "You are a financial analyst. Analyze each provided article and extract stock-related events "
                    "into a JSON array. Only include events that are materially about the given stock symbol or "
                    "its company. Skip articles that are unrelated to it, such as general news, other companies, "
                    "weather or lifestyle content, and articles that merely mention the company in passing. "
                    "If no article is relevant, return an empty array."
                ),
                "response_mime_type": "application/json",
                "response_schema": EVENT_SCHEMA,
                **fast_thinking_config(GEMINI_MODEL),
            }
        )
        
        raw_output = response.parsed if response.parsed is not None else json.loads(response.text or "[]")
        
        # 类型窄化与数据补全
        events = raw_output if isinstance(raw_output, list) else [raw_output]
        
        return attach_article_metadata(events, raw_news_article_content)

    except json.JSONDecodeError as je:
        # Failures raise instead of returning [], because [] is a valid result ("no relevant news")
        # that callers cache.
        logger.error(f"Gemini returned invalid JSON for news articles: {je}")
        raise HTTPException(status_code=502, detail="News analysis returned an invalid response.")
    except errors.APIError as e:
        logger.error(f"Gemini formatting error for news articles: {e}")
        status = 503 if is_transient_gemini_error(e) else 502
        raise HTTPException(status_code=status, detail="News analysis is temporarily unavailable.")
    except Exception as e:
        logger.error(f"Gemini formatting error for news articles: {str(e)}")
        raise HTTPException(status_code=502, detail="News analysis failed.")