import asyncio
import types

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from google.genai import errors

from app.cache.redis_cache import set_cached_data
from app.main import app
from app.schemas.stock_state import FundamentalState, FundamentalStateItem, StockState
from app.services import ai_agent_service as agent
from app.services import price_service
from app.services import stock_state_service as state_service
import app.api.endpoints.stock as stock_endpoint


def price_payload(closes):
    n = len(closes)
    return {
        "meta": {"currency": "USD", "exchange": "NYSE"},
        "data": {
            "timestamps": [f"2026-01-{i + 1:02d}" for i in range(n)],
            "open": closes, "high": closes, "low": closes, "close": closes, "volume": [100] * n,
        },
    }


def test_summarize_daily_prices():
    summary = price_service.summarize_daily_prices("X", price_payload([100.0 + i for i in range(40)]))
    assert summary["close"] == 139.0 and summary["previous_close"] == 138.0
    assert summary["change"] == 1.0 and summary["change_percent"] == pytest.approx(0.7246, abs=1e-4)
    assert len(summary["history"]) == price_service.ETF_HISTORY_POINTS


def test_summarize_single_bar_has_no_change():
    summary = price_service.summarize_daily_prices("X", price_payload([5.0]))
    assert summary["change"] is None and summary["change_percent"] is None


def test_concurrent_price_requests_share_one_provider_call(monkeypatch):
    calls = []

    async def fake_fetch(symbol, interval, outputsize=None):
        calls.append(symbol)
        await asyncio.sleep(0.05)
        return {"meta": {}, "values": [
            {"datetime": f"2026-01-{i:02d}", "open": "1", "high": "1", "low": "1", "close": "1", "volume": "1"}
            for i in range(1, 10)
        ]}

    async def fake_insert(*args, **kwargs):
        return None

    monkeypatch.setattr(price_service, "fetch_time_series", fake_fetch)
    monkeypatch.setattr(price_service, "insert_stock_data", fake_insert)

    async def main():
        await asyncio.gather(*[price_service.get_stock_price_service("ZZ") for _ in range(3)])

    asyncio.run(main())
    assert calls == ["ZZ"]


def test_market_etfs_and_quote_endpoints(monkeypatch):
    async def fake_price(symbol, interval="1day"):
        if symbol == "IWM":
            raise HTTPException(status_code=429, detail="rate limited")
        return price_payload([100.0, 101.0])

    monkeypatch.setattr(price_service, "get_stock_price_service", fake_price)
    monkeypatch.setattr(stock_endpoint, "get_stock_price_service", fake_price)
    client = TestClient(app)

    etfs = client.get("/market_etfs").json()
    assert etfs["SPY"]["display_name"] == "S&P 500" and etfs["SPY"]["change"] == 1.0
    assert etfs["IWM"]["error"] == "rate limited"

    quote = client.get("/stock/AAPL/quote").json()
    assert quote["close"] == 101.0 and quote["exchange"] == "NYSE"


def fundamental_state():
    item = FundamentalStateItem(status="Healthy", color="#fff")
    return FundamentalState(profitability=item, growth=item, cashflow=item, balanceSheet=item, valuationContext=item)


@pytest.fixture
def fake_state_inputs(monkeypatch):
    calls = {"fundamental": 0, "news": 0}

    async def fundamental(symbol, period="quarter", limit=4):
        calls["fundamental"] += 1
        await asyncio.sleep(0.1)
        return {"fundamentalState": {}}

    async def indicator(symbol, timeframe, *args):
        await asyncio.sleep(0.1)
        return {"status": "insufficient_data"}

    async def news(symbol, time_range_days=7):
        calls["news"] += 1
        await asyncio.sleep(0.1)
        return []

    monkeypatch.setattr(state_service, "get_fundamental_data_service", fundamental)
    monkeypatch.setattr(state_service, "get_macd_data_service", indicator)
    monkeypatch.setattr(state_service, "get_rsi_data_service", indicator)
    monkeypatch.setattr(state_service, "get_bollinger_data_service", indicator)
    monkeypatch.setattr(state_service, "get_stock_news_service", news)
    return calls


def test_stock_state_is_built_once_for_concurrent_callers(fake_state_inputs):
    async def main():
        return await asyncio.gather(
            state_service.get_stock_state_for_analysis("AAA"),
            state_service.get_stock_state_for_analysis("AAA"),
        )

    first, second = asyncio.run(main())
    assert first is second
    assert fake_state_inputs == {"fundamental": 1, "news": 1}


def test_stock_state_tolerates_news_failure(fake_state_inputs, monkeypatch):
    async def failing_news(symbol, time_range_days=7):
        raise HTTPException(status_code=503, detail="down")

    monkeypatch.setattr(state_service, "get_stock_news_service", failing_news)
    state = asyncio.run(state_service.get_stock_state_for_analysis("BBB"))
    assert state.news_state.overall_sentiment == "neutral"


def test_stock_state_fails_when_fundamentals_fail(fake_state_inputs, monkeypatch):
    async def failing_fundamental(symbol, period="quarter", limit=4):
        raise HTTPException(status_code=404, detail="no data")

    monkeypatch.setattr(state_service, "get_fundamental_data_service", failing_fundamental)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(state_service.get_stock_state_for_analysis("CCC"))
    assert exc.value.status_code == 404


def test_analysis_falls_back_when_the_analysis_model_quota_is_used_up(monkeypatch):
    async def fake_state(symbol, timeframe="1day"):
        return StockState(symbol=symbol, timeframe=timeframe, fundamental_state=fundamental_state())

    used_models = []
    analysis = {"overall_bias": "Neutral", "technical_summary": "t", "fundamental_summary": "f", "risk_factors": []}

    async def fake_generate(model, **kwargs):
        used_models.append(model)
        if model == agent.GEMINI_ANALYSIS_MODEL:
            raise errors.APIError(429, {"error": {"code": 429, "message": "GenerateRequestsPerDay", "status": "X"}})
        return types.SimpleNamespace(parsed=dict(analysis), text="")

    monkeypatch.setattr(agent, "get_stock_state_for_analysis", fake_state)
    monkeypatch.setattr(agent, "generate_content_with_retry", fake_generate)
    monkeypatch.setattr(agent, "GEMINI_ANALYSIS_MODEL", "analysis-model")
    monkeypatch.setattr(agent, "GEMINI_MODEL", "general-model")

    result = asyncio.run(agent.analyze_stock_with_gemini("DDD"))
    assert used_models == ["analysis-model", "general-model"]
    assert result["overall_bias"] == "Neutral" and "generated_at" in result


def test_cached_analysis_endpoint_never_generates():
    set_cached_data(agent.analysis_cache_key("AAPL", "1day"),
                    {"overall_bias": "Bullish", "generated_at": "2026-12-08T10:00:00+00:00"}, ex=60)
    response = TestClient(app).get("/agent/cached_analysis", params={"symbols": "AAPL, MSFT"})
    assert response.json() == {"AAPL": {"overall_bias": "Bullish", "generated_at": "2026-12-08T10:00:00+00:00"}}
