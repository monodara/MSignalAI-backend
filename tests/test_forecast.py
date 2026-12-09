import math

import numpy as np
import pytest

from app.services import forecast as fc


def random_walk_prices(n=500, sigma=0.015, seed=7):
    rng = np.random.default_rng(seed)
    return list(100 * np.exp(np.cumsum(rng.normal(0, sigma, n))))


def timestamps(n):
    import pandas as pd

    return [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2024-01-01", periods=n)]


def test_ewma_variance_matches_the_recursion():
    returns = np.array([0.01, -0.02, 0.015, 0.0] * 10)
    seed = np.var(returns[: fc.EWMA_SEED_RETURNS], ddof=1)
    expected = []
    v = seed
    for r in returns:
        v = 0.94 * v + 0.06 * r * r
        expected.append(v)
    assert np.allclose(fc.ewma_variance(returns), expected)


def test_ranges_widen_with_the_square_root_of_time():
    log_prices = np.log(random_walk_prices(300))
    forecast = fc.random_walk_forecast(log_prices, 5)
    assert forecast.std[3] == pytest.approx(forecast.std[0] * 2)
    assert np.all(forecast.mean == log_prices[-1])


def test_interval_score():
    assert fc.interval_score(90, 110, 100) == 20
    assert fc.interval_score(90, 110, 85) == pytest.approx(20 + 10 * 5)
    assert fc.interval_score(90, 110, 112) == pytest.approx(20 + 10 * 2)


def test_insufficient_history():
    result = fc.compute_forecast([100.0] * 100, timestamps(100))
    assert result["status"] == "insufficient_data"


@pytest.fixture(scope="module")
def simulated_forecast():
    prices = random_walk_prices()
    return prices, fc.compute_forecast(prices, timestamps(len(prices)), horizon=5)


def test_backtest_on_a_random_walk_is_close_to_nominal(simulated_forecast):
    _, result = simulated_forecast
    assert result["status"] == "success"
    backtest = result["backtest"]
    all_origins = 500 - 5 - (fc.TRAIN_BARS - 1)
    assert backtest["origins"] == all_origins - (fc.CALIBRATION_MIN_ERRORS + 5 - 1)
    assert backtest["independent_windows"] == backtest["origins"] // 5
    assert set(backtest["models"]) == {"random_walk", "ewma", "arima"}
    # On data that really is a Gaussian random walk, the 80% range should hold about 80% of the time.
    # Overlapping windows make this noisy, so the tolerance is wide.
    assert 0.65 <= backtest["models"]["random_walk"]["normal"]["coverage_80"] <= 0.95
    assert set(backtest["models"]["ewma"]) == {"normal", "calibrated"}
    assert backtest["models"]["arima"]["order"] in [list(o) for o in fc.ARIMA_ORDERS]


def test_live_bands_are_ordered_and_dated_on_weekdays(simulated_forecast):
    prices, result = simulated_forecast
    models = result["backtest"]["models"]
    best = min(((m, v) for m in models for v in fc.VARIANTS), key=lambda p: models[p[0]][p[1]]["interval_score"])
    assert (result["model"], result["variant"]) == best
    assert result["last_close"] == pytest.approx(prices[-1], rel=1e-6)
    bands = result["bands"]
    assert len(bands) == 5
    for band in bands:
        assert band["p10"] < band["p25"] < band["p75"] < band["p90"]
    assert bands[-1]["p90"] - bands[-1]["p10"] > bands[0]["p90"] - bands[0]["p10"]
    import pandas as pd

    assert all(pd.Timestamp(b["date"]).weekday() < 5 for b in bands)
    assert bands[0]["date"] > result["as_of"]


def test_arima_failure_keeps_the_other_models(monkeypatch):
    class Broken:
        def __init__(self, *args, **kwargs):
            raise RuntimeError("no fit")

    monkeypatch.setattr(fc, "ArimaModel", Broken)
    prices = random_walk_prices(320)
    result = fc.compute_forecast(prices, timestamps(320))
    assert set(result["backtest"]["models"]) == {"random_walk", "ewma"}


def test_interval_helper_uses_log_normal_bounds():
    forecast = fc.Forecast(mean=np.array([math.log(100)]), std=np.array([0.1]))
    low, high = fc.interval(forecast, fc.Z_80, 1)
    assert low == pytest.approx(100 * math.exp(-0.1 * fc.Z_80))
    assert high == pytest.approx(100 * math.exp(0.1 * fc.Z_80))


def test_live_arima_range_uses_recent_volatility():
    """Calm first year, volatile second year: the live ARIMA range must reflect the recent period."""
    rng = np.random.default_rng(11)
    returns = np.concatenate([rng.normal(0, 0.005, 250), rng.normal(0, 0.03, 250)])
    log_prices = np.log(100) + np.cumsum(returns)
    backtested = fc.ArimaModel(log_prices[: fc.TRAIN_BARS])
    live = fc._live_arima_forecast(backtested, log_prices, 5)
    recent_sigma = np.std(returns[-250:], ddof=1)
    # One-day standard deviation close to the recent volatility, far above the calm first year.
    assert live.std[0] == pytest.approx(recent_sigma, rel=0.3)
    assert live.std[0] > 3 * np.std(returns[:250], ddof=1)


def test_calibrated_quantiles_match_empirical_quantiles():
    errors = np.arange(-50, 51, dtype=float) / 10  # -5.0 .. 5.0, uniform
    q = fc.calibrated_quantiles(errors)
    assert q["p10"] == pytest.approx(-4.0) and q["p90"] == pytest.approx(4.0)
    assert q["p25"] == pytest.approx(-2.5) and q["p75"] == pytest.approx(2.5)


def fat_tailed_prices(n=500, seed=5):
    """Student-t returns (3 degrees of freedom): many more extreme days than a normal distribution."""
    rng = np.random.default_rng(seed)
    returns = 0.01 * rng.standard_t(3, n) / np.sqrt(3)  # unit variance before scaling
    return list(100 * np.exp(np.cumsum(returns)))


def test_calibration_corrects_the_coverage_of_fat_tailed_returns():
    prices = fat_tailed_prices()
    result = fc.compute_forecast(prices, timestamps(len(prices)))
    rw = result["backtest"]["models"]["random_walk"]
    # Normal ranges are too wide in the middle for t-distributed returns: the 50% range over-covers.
    # Calibrated ranges move both coverages towards their targets.
    assert abs(rw["calibrated"]["coverage_50"] - 0.5) < abs(rw["normal"]["coverage_50"] - 0.5) + 0.02
    assert abs(rw["calibrated"]["coverage_80"] - 0.8) <= 0.08
    assert result["calibration"]["errors"] == len(prices) - 5 - (fc.TRAIN_BARS - 1)


def test_calibration_only_uses_errors_known_at_each_origin(monkeypatch):
    """At evaluation index k, the calibration set must be errors[: k - horizon + 1]."""
    seen_sizes = []
    original = fc.calibrated_quantiles

    def spy(errors):
        seen_sizes.append(len(errors))
        return original(errors)

    monkeypatch.setattr(fc, "calibrated_quantiles", spy)
    monkeypatch.setattr(fc, "ArimaModel", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("skip")))
    prices = random_walk_prices(320)
    fc.compute_forecast(prices, timestamps(320))
    horizon = 5
    origins = 320 - horizon - (fc.TRAIN_BARS - 1)
    first_eval = fc.CALIBRATION_MIN_ERRORS + horizon - 1
    expected = [k - horizon + 1 for k in range(first_eval, origins)]
    # random_walk, then ewma, then one call for the live bands with all errors
    assert seen_sizes == expected + expected + [origins]
    assert min(seen_sizes) == fc.CALIBRATION_MIN_ERRORS


@pytest.mark.parametrize("variant", fc.VARIANTS)
def test_live_bands_use_the_selected_variant(monkeypatch, variant):
    # Make the chosen variant win by scoring the other one badly.
    original = fc._summarize
    calls = {"n": 0}

    def rigged(rows):
        summary = original(rows)
        calls["n"] += 1
        is_calibrated = calls["n"] % 2 == 0  # normal is summarized first, then calibrated
        if (variant == "calibrated") != is_calibrated:
            summary["interval_score"] += 1000
        return summary

    monkeypatch.setattr(fc, "_summarize", rigged)
    prices = fat_tailed_prices()
    result = fc.compute_forecast(prices, timestamps(len(prices)))
    assert result["variant"] == variant
    expected = result["calibration"]["quantiles" if variant == "calibrated" else "normal_quantiles"]
    band = result["bands"][0]
    ratio = math.log(band["p90"] / band["median"]) / math.log(band["p10"] / band["median"])
    assert ratio == pytest.approx(expected["p90"] / expected["p10"], rel=1e-2)


def test_calibration_block_is_ordered():
    prices = fat_tailed_prices()
    result = fc.compute_forecast(prices, timestamps(len(prices)))
    q = result["calibration"]["quantiles"]
    assert q["p10"] < q["p25"] < q["p75"] < q["p90"]
    band = result["bands"][-1]
    assert band["p10"] < band["p25"] < band["p75"] < band["p90"]
    assert result["calibration"]["normal_quantiles"]["p90"] == pytest.approx(fc.Z_80, abs=1e-4)
