from app.services.technical_state_rules import (
    assess_bollinger_state,
    assess_macd_state,
    assess_rsi_state,
    get_technical_state,
)

TIMESTAMPS = [f"2026-01-{i:02d}" for i in range(1, 21)]


def macd(macd_value=0.5, signal_value=0.3, crossovers=None, divergences=None):
    return {
        "status": "success",
        "macd_line": [macd_value] * 20,
        "signal_line": [signal_value] * 20,
        "timestamps": TIMESTAMPS,
        "crossover_markers": crossovers or [],
        "divergence_markers": divergences or [],
    }


def rsi(value=55.0, bullish=None, bearish=None):
    return {
        "status": "success",
        "rsi": [value] * 20,
        "timestamps": TIMESTAMPS,
        "divergences": {"bullish": bullish or [], "bearish": bearish or []},
    }


def bollinger(bandwidth=0.05, squeeze=None, walking=None):
    return {
        "status": "success",
        "bollinger": {"timestamps": TIMESTAMPS},
        "bandwidth_data": {"bandwidth": [bandwidth] * 20},
        "squeeze_markers": squeeze or [],
        "walking_the_bands_markers": walking or [],
    }


def test_macd_position_relative_to_signal_and_zero():
    assert assess_macd_state(macd(0.5, 0.3))["macd_status"] == "bullish_above_zero"
    assert assess_macd_state(macd(-0.5, -0.3))["macd_status"] == "bearish_below_zero"


def test_macd_only_recent_crossovers_count():
    old = assess_macd_state(macd(crossovers=[{"time": TIMESTAMPS[2], "text": "Bearish Crossover"}]))
    assert old["recent_crossover"] is None
    assert old["macd_status"] == "bullish_above_zero"

    recent = assess_macd_state(macd(crossovers=[{"time": TIMESTAMPS[-2], "text": "Bearish Crossover"}]))
    assert recent["recent_crossover"] == "bearish"
    assert recent["macd_status"] == "bearish_crossover_above_zero"


def test_macd_divergences_are_recent_and_deduplicated():
    markers = [
        {"time": TIMESTAMPS[-1], "text": "Bullish Divergence"},
        {"time": TIMESTAMPS[-3], "text": "Bullish Divergence"},
        {"time": TIMESTAMPS[0], "text": "Bearish Divergence"},  # too old
    ]
    assert assess_macd_state(macd(divergences=markers))["divergences"] == ["bullish_macd_divergence"]


def test_macd_insufficient_data():
    assert assess_macd_state({"status": "insufficient_data"})["macd_status"] == "insufficient_data"


def test_rsi_levels_and_divergences():
    assert assess_rsi_state(rsi(75))["rsi_status"] == "overbought"
    assert assess_rsi_state(rsi(25))["rsi_status"] == "oversold"
    recent = {"price_end": {"time": TIMESTAMPS[-2]}}
    old = {"price_end": {"time": TIMESTAMPS[0]}}
    result = assess_rsi_state(rsi(50, bearish=[recent], bullish=[old]))
    assert result == {"rsi_status": "neutral", "divergences": ["bearish_rsi_divergence"]}


def test_bollinger_volatility_comes_from_bandwidth():
    assert assess_bollinger_state(bollinger(0.15))["volatility_assessment"] == "high"
    assert assess_bollinger_state(bollinger(0.01))["bollinger_status"] == "contracting"
    assert assess_bollinger_state(bollinger(0.05))["bollinger_status"] == "normal"


def test_bollinger_walking_band_overrides_squeeze():
    state = assess_bollinger_state(bollinger(
        squeeze=[{"time": TIMESTAMPS[-1], "text": "Squeeze"}],
        walking=[{"time": TIMESTAMPS[-1], "text": "Strong Uptrend (3 periods)"}],
    ))
    assert state["bollinger_status"] == "walking_upper_band"
    assert state["overall_trend"] == "strong_uptrend"
    assert state["volatility_assessment"] == "moderate"


def test_trend_from_recent_crossover():
    state = get_technical_state(macd(crossovers=[{"time": TIMESTAMPS[-1], "text": "Bearish Crossover"}]), rsi(), bollinger())
    assert (state.overall_trend, state.momentum_assessment) == ("downtrend", "strong_bearish")


def test_trend_mixed_when_strong_signals_conflict():
    state = get_technical_state(
        macd(crossovers=[{"time": TIMESTAMPS[-1], "text": "Bearish Crossover"}]),
        rsi(),
        bollinger(walking=[{"time": TIMESTAMPS[-1], "text": "Strong Uptrend (3 periods)"}]),
    )
    assert (state.overall_trend, state.momentum_assessment) == ("sideways", "mixed")


def test_trend_moderate_without_strong_signals():
    state = get_technical_state(macd(0.5, 0.3), rsi(), bollinger())
    assert (state.overall_trend, state.momentum_assessment) == ("uptrend", "moderate_bullish")

    state = get_technical_state(macd(0.5, 0.7), rsi(), bollinger())
    assert (state.overall_trend, state.momentum_assessment) == ("sideways", "neutral")
