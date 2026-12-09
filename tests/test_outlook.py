import asyncio

from fastapi.testclient import TestClient

from app.main import app
from app.services import outlook_service as outlook
from app.services import price_service


FORECAST = {
    "status": "success", "horizon": 5, "last_close": 100.0, "model": "ewma", "variant": "calibrated",
    "bands": [{"date": "2026-12-15", "median": 100, "p10": 94.0, "p25": 97.0, "p75": 103.0, "p90": 106.5}],
    "backtest": {"origins": 245, "independent_windows": 49,
                 "models": {"ewma": {
                     "normal": {"coverage_50": 0.5, "coverage_80": 0.76, "width_80_pct": 9, "interval_score": 12},
                     "calibrated": {"coverage_50": 0.5, "coverage_80": 0.79, "width_80_pct": 9, "interval_score": 11},
                 }}},
}
STATS = {
    "status": "success", "horizon": 5,
    "base": {"n": 460, "up_share": 0.54, "median": 0.004, "p25": -0.02, "p75": 0.03},
    "signals": [
        {"key": "a", "label": "MACD bearish crossover", "active": True, "n": 14,
         "up_share": 0.43, "median": -0.006, "p25": -0.03, "p75": 0.02, "p_value": 0.41},
        {"key": "b", "label": "RSI enters oversold (<30)", "active": True, "n": 5, "too_few": True},
        {"key": "c", "label": "Bollinger squeeze starts", "active": False, "n": 12,
         "up_share": 0.6, "median": 0.01, "p25": 0, "p75": 0.02, "p_value": 0.5},
    ],
}


def test_outlook_state_summarizes_range_and_active_signals():
    state = outlook.build_outlook_state(FORECAST, STATS)
    assert state.range_model == "ewma (calibrated)"
    assert (state.range_80_low_pct, state.range_80_high_pct) == (-6.0, 6.5)
    assert state.backtest_coverage_80 == 0.79 and state.backtest_independent_windows == 49
    assert state.base_median_return_pct == 0.4
    assert [s.signal for s in state.active_signals] == ["MACD bearish crossover", "RSI enters oversold (<30)"]
    assert state.active_signals[0].median_return_pct == -0.6
    assert state.active_signals[1].too_few_occurrences and state.active_signals[1].up_share is None


def test_outlook_state_is_none_without_data():
    assert outlook.build_outlook_state({}, {"status": "insufficient_data"}) is None


def test_get_outlook_state_survives_failures(monkeypatch):
    async def failing(symbol, horizon=5):
        raise RuntimeError("provider down")

    async def ok_stats(symbol, horizon=5):
        return STATS

    monkeypatch.setattr(outlook, "get_forecast_service", failing)
    monkeypatch.setattr(outlook, "get_signal_stats_service", ok_stats)
    state = asyncio.run(outlook.get_outlook_state("X"))
    assert state.range_model is None and len(state.active_signals) == 2


def test_forecast_endpoint_caches_by_last_bar(monkeypatch):
    calls = []

    async def fake_price(symbol, interval="1day"):
        return {"data": {"close": [1.0, 2.0], "timestamps": ["2026-12-07", "2026-12-08"]}}

    def fake_compute(closes, timestamps, horizon):
        calls.append(horizon)
        return {"status": "success", "horizon": horizon}

    monkeypatch.setattr(outlook, "get_stock_price_service", fake_price)
    monkeypatch.setattr(outlook, "compute_forecast", fake_compute)
    client = TestClient(app)
    first = client.get("/stock/AAPL/forecast").json()
    client.get("/stock/AAPL/forecast")
    assert first == {"symbol": "AAPL", "status": "success", "horizon": 5}
    assert calls == [5]
    assert client.get("/stock/AAPL/forecast", params={"horizon": 30}).status_code == 422


def test_daily_prices_use_500_bars_and_intraday_200():
    assert price_service.price_outputsize("1day") == 500
    assert price_service.price_outputsize("15min") == 200
