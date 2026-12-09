# backend/app/services/signal_stats.py
"""
Signal history stats ("event study"): for each signal type, what the stock's own price did over
the next few trading days after past occurrences, compared with its base rate over all days.

p-values are adjusted for testing many signals at once (Benjamini-Hochberg q-values).

Every event is dated on the first day the signal could have been known with the data available
on that day, so the stats contain no look-ahead:
- crossovers, zero crosses, RSI zones and band events use indicators built from past prices only;
- MACD divergences need 5 bars after the price extreme to be confirmed, so they are dated 5 bars
  after the marker;
- RSI divergences are found by replaying the detector on every prefix of the history.

These are descriptive statistics on small samples, not predictions.
"""
from typing import Any, Dict, List, Optional

import numpy as np
from scipy.stats import binomtest

from app.services.bollinger_bands import calculate_bollinger_bands, detect_bollinger_band_squeeze, detect_walking_the_bands
from app.services.macd import calculate_macd, detect_macd_divergences
from app.services.rsi import calculate_rsi, detect_rsi_divergence_events
from app.services.technical_state_rules import RECENT_DIVERGENCE_BARS, RECENT_SIGNAL_BARS

MIN_OCCURRENCES = 8
MACD_DIVERGENCE_CONFIRMATION_BARS = 5  # lookback_window of detect_macd_divergences
WARMUP_BARS = 34  # first bars where MACD is not meaningful yet; excluded from the base rate too

SIGNALS: List[Dict[str, str]] = [
    {"key": "macd_bullish_crossover", "label": "MACD bullish crossover", "group": "MACD"},
    {"key": "macd_bearish_crossover", "label": "MACD bearish crossover", "group": "MACD"},
    {"key": "macd_cross_above_zero", "label": "MACD crosses above zero", "group": "MACD"},
    {"key": "macd_cross_below_zero", "label": "MACD crosses below zero", "group": "MACD"},
    {"key": "macd_bullish_divergence", "label": "MACD bullish divergence", "group": "MACD"},
    {"key": "macd_bearish_divergence", "label": "MACD bearish divergence", "group": "MACD"},
    {"key": "rsi_overbought", "label": "RSI enters overbought (>70)", "group": "RSI"},
    {"key": "rsi_oversold", "label": "RSI enters oversold (<30)", "group": "RSI"},
    {"key": "rsi_bullish_divergence", "label": "RSI bullish divergence", "group": "RSI"},
    {"key": "rsi_bearish_divergence", "label": "RSI bearish divergence", "group": "RSI"},
    {"key": "bb_squeeze", "label": "Bollinger squeeze starts", "group": "Bollinger Bands"},
    {"key": "bb_walk_upper", "label": "Starts walking the upper band", "group": "Bollinger Bands"},
    {"key": "bb_walk_lower", "label": "Starts walking the lower band", "group": "Bollinger Bands"},
    {"key": "bb_close_above_upper", "label": "Closes above the upper band", "group": "Bollinger Bands"},
    {"key": "bb_close_below_lower", "label": "Closes below the lower band", "group": "Bollinger Bands"},
]
DIVERGENCE_KEYS = {s["key"] for s in SIGNALS if "divergence" in s["key"]}


def onsets(condition: List[bool]) -> List[int]:
    """Indices where a condition becomes true (true today, false or missing the day before)."""
    return [i for i, active in enumerate(condition) if active and (i == 0 or not condition[i - 1])]


def _crossings(a: List[Optional[float]], b: List[Optional[float]]) -> Dict[str, List[int]]:
    """Indices where series a crosses above / below series b (strict, like detect_macd_crossovers)."""
    up, down = [], []
    for i in range(1, len(a)):
        values = (a[i - 1], a[i], b[i - 1], b[i])
        if any(v is None for v in values):
            continue
        prev_a, cur_a, prev_b, cur_b = values
        if prev_a < prev_b and cur_a > cur_b:
            up.append(i)
        elif prev_a > prev_b and cur_a < cur_b:
            down.append(i)
    return {"up": up, "down": down}


def find_signal_events(closes: List[float], timestamps: List[str]) -> Dict[str, List[int]]:
    """Index of every event day per signal key."""
    n = len(closes)
    index_of = {t: i for i, t in enumerate(timestamps)}
    events: Dict[str, List[int]] = {s["key"]: [] for s in SIGNALS}

    macd = calculate_macd(closes, timestamps)
    if macd.get("status") == "success" and len(macd["macd_line"]) == n:
        line, signal = macd["macd_line"], macd["signal_line"]
        crosses = _crossings(line, signal)
        events["macd_bullish_crossover"] = crosses["up"]
        events["macd_bearish_crossover"] = crosses["down"]
        zero = _crossings(line, [0.0] * n)
        events["macd_cross_above_zero"] = zero["up"]
        events["macd_cross_below_zero"] = zero["down"]
        for marker in detect_macd_divergences(closes, line, timestamps):
            i = index_of.get(marker["time"])
            if i is None or i + MACD_DIVERGENCE_CONFIRMATION_BARS >= n:
                continue
            key = "macd_bullish_divergence" if "Bullish" in marker["text"] else "macd_bearish_divergence"
            events[key].append(i + MACD_DIVERGENCE_CONFIRMATION_BARS)

    rsi = calculate_rsi(closes).get("rsi", [])
    if len(rsi) == n:
        events["rsi_overbought"] = onsets([v is not None and v > 70 for v in rsi])
        events["rsi_oversold"] = onsets([v is not None and v < 30 for v in rsi])
        for event in detect_rsi_divergence_events(closes, rsi, timestamps):
            events[f"rsi_{event['type']}_divergence"].append(event["confirmed_index"])

    bands = calculate_bollinger_bands(closes)
    if bands.get("status") == "success" and len(bands["middle"]) == n:
        upper, lower, middle = bands["upper"], bands["lower"], bands["middle"]
        squeeze_days = {index_of[m["time"]] for m in detect_bollinger_band_squeeze(upper, lower, middle, timestamps)}
        events["bb_squeeze"] = onsets([i in squeeze_days for i in range(n)])
        upper_walk, lower_walk = set(), set()
        for marker in detect_walking_the_bands(closes, upper, lower, timestamps):
            (upper_walk if "Uptrend" in marker["text"] else lower_walk).add(index_of[marker["time"]])
        events["bb_walk_upper"] = onsets([i in upper_walk for i in range(n)])
        events["bb_walk_lower"] = onsets([i in lower_walk for i in range(n)])
        events["bb_close_above_upper"] = onsets([u is not None and c > u for c, u in zip(closes, upper)])
        events["bb_close_below_lower"] = onsets([lo is not None and c < lo for c, lo in zip(closes, lower)])

    return {key: sorted(set(i for i in indices if i >= WARMUP_BARS)) for key, indices in events.items()}


def _describe(returns: np.ndarray) -> Dict[str, float]:
    return {
        "up_share": round(float(np.mean(returns > 0)), 4),
        "median": round(float(np.median(returns)), 5),
        "p25": round(float(np.percentile(returns, 25)), 5),
        "p75": round(float(np.percentile(returns, 75)), 5),
    }


def benjamini_hochberg(p_values: List[float]) -> List[float]:
    """
    Benjamini-Hochberg adjusted p-values (q-values), in the input order. A q-value below 0.05 keeps
    the expected share of false positives among the "significant" results under 5%.
    """
    m = len(p_values)
    if m == 0:
        return []
    order = sorted(range(m), key=lambda i: p_values[i])
    adjusted = [0.0] * m
    running_min = 1.0
    for rank in range(m, 0, -1):  # from the largest p-value down
        i = order[rank - 1]
        running_min = min(running_min, p_values[i] * m / rank)
        adjusted[i] = running_min
    return adjusted


def compute_signal_stats(closes: List[float], timestamps: List[str], horizon: int = 5) -> Dict[str, Any]:
    """
    Forward `horizon`-day log returns after each signal's events, next to the base rate over all
    days. Rows with fewer than MIN_OCCURRENCES events carry `too_few` and no statistics.
    `active` marks signals with an event in the same recent window the technical rules use.
    """
    n = len(closes)
    if n < WARMUP_BARS + horizon + MIN_OCCURRENCES:
        return {"status": "insufficient_data", "bars": n, "horizon": horizon}

    log_prices = np.log(np.asarray(closes, dtype=float))
    forward = np.full(n, np.nan)
    forward[: n - horizon] = log_prices[horizon:] - log_prices[: n - horizon]

    base_returns = forward[WARMUP_BARS: n - horizon]
    base = {"n": int(len(base_returns)), **_describe(base_returns)}

    rows = []
    events = find_signal_events(closes, timestamps)
    for signal in SIGNALS:
        indices = events[signal["key"]]
        window = RECENT_DIVERGENCE_BARS if signal["key"] in DIVERGENCE_KEYS else RECENT_SIGNAL_BARS
        last_index = indices[-1] if indices else None
        row: Dict[str, Any] = {
            **signal,
            "active": last_index is not None and last_index >= n - window,
            "last_seen": timestamps[last_index][:10] if last_index is not None else None,
        }
        measurable = [i for i in indices if i < n - horizon]
        row["n"] = len(measurable)
        if len(measurable) < MIN_OCCURRENCES:
            row["too_few"] = True
        else:
            returns = forward[measurable]
            row.update(_describe(returns))
            ups = int(np.sum(returns > 0))
            row["p_value"] = round(float(binomtest(ups, len(returns), base["up_share"]).pvalue), 4)
        rows.append(row)

    # Many signals are tested at once, so some would look significant by chance. Adjust the p-values
    # with Benjamini-Hochberg (false discovery rate) over the rows that were evaluated.
    evaluated = [row for row in rows if "p_value" in row]
    for row, q_value in zip(evaluated, benjamini_hochberg([row["p_value"] for row in evaluated])):
        row["q_value"] = round(q_value, 4)

    return {
        "status": "success",
        "horizon": horizon,
        "bars": n,
        "from": timestamps[WARMUP_BARS][:10],
        "to": timestamps[-1][:10],
        "min_occurrences": MIN_OCCURRENCES,
        "base": base,
        "signals": rows,
    }
