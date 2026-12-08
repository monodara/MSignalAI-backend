# backend/app/services/forecast.py
"""
Expected price range for the next few trading days, with a walk-forward backtest.

Three models are compared on the same history:
- random_walk: constant volatility from the last RW_WINDOW daily log returns, zero drift
- ewma: RiskMetrics exponentially weighted volatility (lambda 0.94), zero drift
- arima: ARIMA(p,1,q) on log prices, order chosen by AIC on the training window (benchmark)

The model with the lowest 80% interval score in the backtest provides the live bands.
These are statistical ranges, not price targets.
"""
import logging
import math
import warnings
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)

Z_50 = 0.6744897501960817  # two-sided 50% interval of a standard normal
Z_80 = 1.2815515655446004  # two-sided 80% interval
ALPHA_80 = 0.2

TRAIN_BARS = 250  # bars used to fit before the first backtest origin
MIN_BARS = TRAIN_BARS + 50  # below this the backtest is too short to be useful
RW_WINDOW = 250
EWMA_LAMBDA = 0.94
EWMA_SEED_RETURNS = 20
ARIMA_ORDERS = [(0, 1, 0), (1, 1, 0), (0, 1, 1), (1, 1, 1)]


@dataclass
class Forecast:
    """Forecast of log price for horizons 1..H: mean and standard deviation per horizon."""
    mean: np.ndarray  # log price
    std: np.ndarray


# --- Models -------------------------------------------------------------------------------

def log_returns(closes: np.ndarray) -> np.ndarray:
    return np.diff(np.log(closes))


def random_walk_forecast(log_prices: np.ndarray, horizon: int) -> Forecast:
    returns = np.diff(log_prices)[-RW_WINDOW:]
    sigma = float(np.std(returns, ddof=1))
    steps = np.arange(1, horizon + 1)
    return Forecast(mean=np.full(horizon, log_prices[-1]), std=sigma * np.sqrt(steps))


def ewma_variance(returns: np.ndarray, lam: float = EWMA_LAMBDA) -> np.ndarray:
    """
    v[t] is the variance forecast for the return after t, using returns up to and including t:
    v[t] = lam * v[t-1] + (1 - lam) * r[t]^2, seeded with the variance of the first returns.
    """
    variances = np.empty(len(returns))
    previous = float(np.var(returns[:EWMA_SEED_RETURNS], ddof=1))
    for i, r in enumerate(returns):
        previous = lam * previous + (1 - lam) * r * r
        variances[i] = previous
    return variances


def ewma_forecast(log_prices: np.ndarray, horizon: int) -> Forecast:
    sigma = math.sqrt(ewma_variance(np.diff(log_prices))[-1])
    steps = np.arange(1, horizon + 1)
    return Forecast(mean=np.full(horizon, log_prices[-1]), std=sigma * np.sqrt(steps))


class ArimaModel:
    """ARIMA on log prices. Fitted once, then moved forward one bar at a time without refitting."""

    def __init__(self, train_log_prices: np.ndarray):
        # Imported lazily: statsmodels takes about two seconds to import, which would otherwise
        # add to every cold start of the API.
        from statsmodels.tsa.arima.model import ARIMA

        best: Optional[Tuple[float, Tuple[int, int, int], Any]] = None
        for order in ARIMA_ORDERS:
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    result = ARIMA(train_log_prices, order=order).fit()
            except Exception as e:  # numerical problems: try the next order
                logger.debug(f"ARIMA{order} failed: {e}")
                continue
            if np.isfinite(result.aic) and (best is None or result.aic < best[0]):
                best = (result.aic, order, result)
        if best is None:
            raise RuntimeError("No ARIMA order could be fitted.")
        _, self.order, self.result = best

    def extend(self, new_log_prices: np.ndarray) -> None:
        if len(new_log_prices):
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                self.result = self.result.extend(new_log_prices)

    def forecast(self, horizon: int) -> Forecast:
        prediction = self.result.get_forecast(horizon)
        return Forecast(mean=np.asarray(prediction.predicted_mean), std=np.asarray(prediction.se_mean))


# --- Scoring ------------------------------------------------------------------------------

def interval(forecast: Forecast, z: float, step: int) -> Tuple[float, float]:
    """Price interval for a 1-based step."""
    m, s = forecast.mean[step - 1], forecast.std[step - 1]
    return math.exp(m - z * s), math.exp(m + z * s)


def interval_score(lower: float, upper: float, actual: float, alpha: float = ALPHA_80) -> float:
    """
    Winkler / interval score of a central (1 - alpha) interval: its width plus a penalty of
    2/alpha times the distance by which the actual value falls outside. Lower is better.
    """
    score = upper - lower
    if actual < lower:
        score += 2 / alpha * (lower - actual)
    elif actual > upper:
        score += 2 / alpha * (actual - upper)
    return score


def _summarize(rows: List[Tuple[bool, bool, float, float]]) -> Dict[str, float]:
    hits_50 = sum(r[0] for r in rows)
    hits_80 = sum(r[1] for r in rows)
    n = len(rows)
    return {
        "coverage_50": round(hits_50 / n, 4),
        "coverage_80": round(hits_80 / n, 4),
        "width_80_pct": round(float(np.mean([r[2] for r in rows])), 3),
        "interval_score": round(float(np.mean([r[3] for r in rows])), 3),
    }


# --- Backtest and live forecast -----------------------------------------------------------

def _next_weekdays(last_date: str, count: int) -> List[str]:
    start = pd.Timestamp(last_date[:10]) + pd.Timedelta(days=1)
    return [d.strftime("%Y-%m-%d") for d in pd.bdate_range(start=start, periods=count)]


def _bands(forecast: Forecast, dates: List[str]) -> List[Dict[str, Any]]:
    bands = []
    for step, date in enumerate(dates, start=1):
        p25, p75 = interval(forecast, Z_50, step)
        p10, p90 = interval(forecast, Z_80, step)
        bands.append({
            "date": date,
            "median": round(math.exp(forecast.mean[step - 1]), 4),
            "p10": round(p10, 4), "p25": round(p25, 4), "p75": round(p75, 4), "p90": round(p90, 4),
        })
    return bands


def _live_arima_forecast(backtested: "ArimaModel", log_prices: np.ndarray, horizon: int) -> Forecast:
    """
    The backtest keeps the parameters fitted on the first TRAIN_BARS bars. For the live range the
    selected order is refitted on the most recent TRAIN_BARS bars, so its volatility reflects the
    current period instead of the start of the history. Falls back to the backtested model if the
    refit fails.
    """
    from statsmodels.tsa.arima.model import ARIMA

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            result = ARIMA(log_prices[-TRAIN_BARS:], order=backtested.order).fit()
        prediction = result.get_forecast(horizon)
        return Forecast(mean=np.asarray(prediction.predicted_mean), std=np.asarray(prediction.se_mean))
    except Exception as e:
        logger.warning(f"Forecast: ARIMA refit failed, using the backtested parameters: {e}")
        backtested.extend(log_prices[len(log_prices) - horizon:])  # bars after the last backtest origin
        return backtested.forecast(horizon)


def compute_forecast(closes: List[float], timestamps: List[str], horizon: int = 5) -> Dict[str, Any]:
    """
    Runs the walk-forward backtest for all models and returns the live bands of the best one.

    Backtest origins are every bar from TRAIN_BARS - 1 to len - 1 - horizon. At each origin a model
    only sees prices up to that bar, and its `horizon`-day interval is checked against the actual
    close `horizon` bars later. Interval widths and scores are expressed in percent of the origin
    price so that periods with different price levels are comparable.
    """
    closes_arr = np.asarray(closes, dtype=float)
    n = len(closes_arr)
    if n < MIN_BARS or np.any(closes_arr <= 0):
        return {"status": "insufficient_data", "bars": n, "min_bars": MIN_BARS, "horizon": horizon}

    log_prices = np.log(closes_arr)
    origins = range(TRAIN_BARS - 1, n - horizon)

    simple_models: Dict[str, Callable[[np.ndarray, int], Forecast]] = {
        "random_walk": random_walk_forecast,
        "ewma": ewma_forecast,
    }
    rows: Dict[str, List[Tuple[bool, bool, float, float]]] = {name: [] for name in simple_models}

    try:
        arima: Optional[ArimaModel] = ArimaModel(log_prices[:TRAIN_BARS])
        rows["arima"] = []
    except Exception as e:
        logger.warning(f"Forecast: ARIMA benchmark unavailable: {e}")
        arima = None

    def record(name: str, forecast: Forecast, origin: int) -> None:
        base = closes_arr[origin]
        actual = closes_arr[origin + horizon]
        lo50, hi50 = interval(forecast, Z_50, horizon)
        lo80, hi80 = interval(forecast, Z_80, horizon)
        rows[name].append((
            lo50 <= actual <= hi50,
            lo80 <= actual <= hi80,
            (hi80 - lo80) / base * 100,
            interval_score(lo80 / base * 100, hi80 / base * 100, actual / base * 100),
        ))

    for origin in origins:
        history = log_prices[: origin + 1]
        for name, model in simple_models.items():
            record(name, model(history, horizon), origin)
        if arima is not None:
            if origin > TRAIN_BARS - 1:
                arima.extend(log_prices[origin: origin + 1])
            try:
                record("arima", arima.forecast(horizon), origin)
            except Exception as e:
                logger.warning(f"Forecast: dropping ARIMA after a failed forecast: {e}")
                arima = None
                rows.pop("arima", None)

    models = {name: _summarize(model_rows) for name, model_rows in rows.items() if model_rows}
    if arima is not None and "arima" in models:
        models["arima"]["order"] = list(arima.order)
    selected = min(models, key=lambda name: models[name]["interval_score"])

    # Live forecast from the last bar with the selected model.
    if selected == "arima" and arima is not None:
        live = _live_arima_forecast(arima, log_prices, horizon)
    else:
        live = simple_models[selected](log_prices, horizon)

    origin_count = len(origins)
    return {
        "status": "success",
        "horizon": horizon,
        "as_of": timestamps[-1][:10],
        "last_close": round(float(closes_arr[-1]), 4),
        "model": selected,
        "bands": _bands(live, _next_weekdays(timestamps[-1], horizon)),
        "backtest": {
            "origins": origin_count,
            # Consecutive windows overlap by horizon - 1 bars.
            "independent_windows": origin_count // horizon,
            "models": models,
        },
    }
