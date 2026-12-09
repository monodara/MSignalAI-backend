import numpy as np
import pandas as pd
import pytest

from app.services import signal_stats as ss
from app.services.rsi import calculate_rsi, detect_rsi_divergence_events, detect_rsi_divergences


def timestamps(n):
    return [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2024-01-01", periods=n)]


def wave_prices(n=500, seed=3):
    """A noisy oscillating series that produces crossovers, RSI extremes and band events."""
    rng = np.random.default_rng(seed)
    t = np.arange(n)
    return list(100 + 8 * np.sin(t / 9) + 3 * np.sin(t / 23) + np.cumsum(rng.normal(0, 0.6, n)))


def test_onsets_count_consecutive_days_once():
    assert ss.onsets([False, True, True, False, True, False, False, True]) == [1, 4, 7]
    assert ss.onsets([True, True]) == [0]


def test_rsi_divergence_events_are_dated_without_hindsight():
    closes = wave_prices(300, seed=1)  # a seed that produces divergences
    ts = timestamps(300)
    rsi = calculate_rsi(closes)["rsi"]
    events = detect_rsi_divergence_events(closes, rsi, ts)
    assert events, "the synthetic series should produce some divergences"
    for event in events:
        t = event["confirmed_index"]
        # The divergence must already be visible with data up to its confirmation day...
        visible = detect_rsi_divergences(closes[: t + 1], rsi[: t + 1], ts[: t + 1])
        assert any(d["price_end"]["time"] == event["price_end_time"] for d in visible[event["type"]])
        # ...and not on the day before.
        before = detect_rsi_divergences(closes[:t], rsi[:t], ts[:t]) if t > 0 else {"bullish": [], "bearish": []}
        assert not any(d["price_end"]["time"] == event["price_end_time"] for d in before[event["type"]])
        assert event["price_end_time"] <= event["confirmed_time"]
    # Each divergence is counted once.
    keys = [(e["type"], e["price_end_time"]) for e in events]
    assert len(keys) == len(set(keys))


def test_macd_divergences_are_shifted_to_their_confirmation_day(monkeypatch):
    closes = wave_prices(200)
    ts = timestamps(200)
    monkeypatch.setattr(ss, "detect_macd_divergences", lambda *a: [
        {"time": ts[100], "text": "Bullish Divergence"},
        {"time": ts[197], "text": "Bearish Divergence"},  # not confirmed within the data
    ])
    events = ss.find_signal_events(closes, ts)
    assert events["macd_bullish_divergence"] == [100 + ss.MACD_DIVERGENCE_CONFIRMATION_BARS]
    assert events["macd_bearish_divergence"] == []


def test_events_before_the_warmup_are_ignored():
    events = ss.find_signal_events(wave_prices(300), timestamps(300))
    assert all(i >= ss.WARMUP_BARS for indices in events.values() for i in indices)


@pytest.fixture(scope="module")
def stats():
    closes = wave_prices()
    return closes, ss.compute_signal_stats(closes, timestamps(len(closes)), horizon=5)


def test_signal_stats_shape_and_base_rate(stats):
    closes, result = stats
    assert result["status"] == "success"
    assert {row["key"] for row in result["signals"]} == {s["key"] for s in ss.SIGNALS}
    log_prices = np.log(closes)
    forward = log_prices[5:] - log_prices[:-5]
    base_returns = forward[ss.WARMUP_BARS:]
    assert result["base"]["n"] == len(base_returns)
    assert result["base"]["up_share"] == pytest.approx(np.mean(base_returns > 0), abs=1e-4)


def test_signal_rows_follow_the_minimum_sample_rule(stats):
    _, result = stats
    for row in result["signals"]:
        if row["n"] < ss.MIN_OCCURRENCES:
            assert row.get("too_few") and "up_share" not in row
        else:
            assert 0 <= row["up_share"] <= 1 and 0 <= row["p_value"] <= 1
            assert row["p25"] <= row["median"] <= row["p75"]
    assert any(not row.get("too_few") for row in result["signals"])


def test_forward_returns_exclude_the_last_bars(monkeypatch):
    closes = wave_prices(200)
    ts = timestamps(200)
    fake = {s["key"]: [] for s in ss.SIGNALS}
    fake["macd_bullish_crossover"] = [50, 60, 70, 80, 90, 100, 110, 120, 198]  # 198 has no 5-day future
    monkeypatch.setattr(ss, "find_signal_events", lambda *a: fake)
    row = next(r for r in ss.compute_signal_stats(closes, ts)["signals"] if r["key"] == "macd_bullish_crossover")
    assert row["n"] == 8
    assert row["active"] is True and row["last_seen"] == ts[198]


def test_short_history():
    assert ss.compute_signal_stats([100.0] * 30, timestamps(30))["status"] == "insufficient_data"


def test_benjamini_hochberg_matches_statsmodels():
    from statsmodels.stats.multitest import multipletests

    p = [0.01, 0.04, 0.03, 0.2, 0.5, 0.002, 0.9]
    expected = multipletests(p, method="fdr_bh")[1]
    assert ss.benjamini_hochberg(p) == pytest.approx(list(expected))
    assert ss.benjamini_hochberg([]) == []


def test_q_values_are_added_to_evaluated_rows(stats):
    _, result = stats
    for row in result["signals"]:
        if "p_value" in row:
            assert row["p_value"] <= row["q_value"] <= 1
        else:
            assert "q_value" not in row
