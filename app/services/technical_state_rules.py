# backend/app/services/technical_state_rules.py
from typing import Dict, Any, List, Optional
import logging

from app.schemas.stock_state import TechnicalState

logger = logging.getLogger(__name__)

# Number of most recent bars in which a signal still counts as "current".
RECENT_SIGNAL_BARS = 5
# Divergence markers are only confirmed several bars after the extremum, so use a wider window.
RECENT_DIVERGENCE_BARS = 10


def _recent_times(timestamps: List[str], bars: int) -> set:
    """Returns the set of the last `bars` timestamps."""
    return set(timestamps[-bars:]) if timestamps else set()


def _recent_markers(markers: List[Dict[str, Any]], timestamps: List[str], bars: int) -> List[Dict[str, Any]]:
    """Filters markers down to those that occurred within the last `bars` bars."""
    recent = _recent_times(timestamps, bars)
    return [m for m in markers if m.get("time") in recent]


def assess_macd_state(macd_data: Dict[str, Any]) -> Dict[str, Any]:
    """
    Assesses the MACD state based on MACD line, signal line, and recent crossovers/divergences.
    Returns macd_status (e.g. "bullish_above_zero", "bearish_crossover_below_zero"),
    the direction of a recent crossover (or None) and recent divergences.
    """
    if macd_data.get("status") != "success" or not macd_data.get("macd_line"):
        return {"macd_status": "insufficient_data", "recent_crossover": None, "divergences": []}

    macd_line = macd_data["macd_line"]
    signal_line = macd_data["signal_line"]
    timestamps = macd_data.get("timestamps", [])

    latest_macd = macd_line[-1]
    latest_signal = signal_line[-1]

    if latest_macd is None or latest_signal is None:
        return {"macd_status": "insufficient_data", "recent_crossover": None, "divergences": []}

    if latest_macd > latest_signal:
        macd_status = "bullish"
    elif latest_macd < latest_signal:
        macd_status = "bearish"
    else:
        macd_status = "neutral"

    # Only a crossover within the last few bars is considered current.
    recent_crossover: Optional[str] = None
    recent_crossovers = _recent_markers(macd_data.get("crossover_markers", []), timestamps, RECENT_SIGNAL_BARS)
    if recent_crossovers:
        text = recent_crossovers[-1].get("text", "")
        if "Bullish Crossover" in text:
            recent_crossover = "bullish"
        elif "Bearish Crossover" in text:
            recent_crossover = "bearish"
        if recent_crossover:
            macd_status = f"{recent_crossover}_crossover"

    # Position relative to the zero line
    if latest_macd > 0:
        macd_status += "_above_zero"
    elif latest_macd < 0:
        macd_status += "_below_zero"

    divergences: List[str] = []
    for div in _recent_markers(macd_data.get("divergence_markers", []), timestamps, RECENT_DIVERGENCE_BARS):
        text = div.get("text", "")
        if "Bullish Divergence" in text:
            divergences.append("bullish_macd_divergence")
        elif "Bearish Divergence" in text:
            divergences.append("bearish_macd_divergence")

    return {
        "macd_status": macd_status,
        "recent_crossover": recent_crossover,
        "divergences": sorted(set(divergences)),
    }


def assess_rsi_state(rsi_data: Dict[str, Any]) -> Dict[str, Any]:
    """
    Assesses the RSI state based on the latest RSI value and divergences.
    """
    if rsi_data.get("status") != "success" or not rsi_data.get("rsi"):
        return {"rsi_status": "insufficient_data", "divergences": []}

    latest_rsi = rsi_data["rsi"][-1]
    if latest_rsi is None:
        rsi_status = "unknown"
    elif latest_rsi > 70:
        rsi_status = "overbought"
    elif latest_rsi < 30:
        rsi_status = "oversold"
    else:
        rsi_status = "neutral"

    # The detector scans the last 60 bars; only divergences whose second price extreme falls in the
    # same recent window as MACD divergences count as current.
    rsi_divergences = rsi_data.get("divergences", {})
    recent = _recent_times(rsi_data.get("timestamps", []), RECENT_DIVERGENCE_BARS)
    divergences: List[str] = []
    for kind in ("bullish", "bearish"):
        if any(d.get("price_end", {}).get("time") in recent for d in rsi_divergences.get(kind, [])):
            divergences.append(f"{kind}_rsi_divergence")

    return {"rsi_status": rsi_status, "divergences": divergences}


def assess_bollinger_state(bollinger_data: Dict[str, Any]) -> Dict[str, Any]:
    """
    Assesses the Bollinger Bands state based on recent markers and bandwidth.
    """
    if bollinger_data.get("status") != "success" or not bollinger_data.get("bollinger"):
        return {"bollinger_status": "insufficient_data", "volatility_assessment": "unknown", "overall_trend": "unknown"}

    timestamps = bollinger_data["bollinger"].get("timestamps", [])
    bollinger_status = "unknown"
    volatility_assessment = "unknown"
    overall_trend = "unknown"

    # Volatility from the latest bandwidth (bandwidth = (upper - lower) / middle).
    # Thresholds are heuristic and may need tuning.
    bandwidth_values = bollinger_data.get("bandwidth_data", {}).get("bandwidth", [])
    latest_bandwidth = bandwidth_values[-1] if bandwidth_values else None
    if latest_bandwidth is not None:
        if latest_bandwidth > 0.10:
            volatility_assessment = "high"
        elif latest_bandwidth < 0.02:
            volatility_assessment = "low"
        else:
            volatility_assessment = "moderate"

    # Squeeze (recent only)
    if _recent_markers(bollinger_data.get("squeeze_markers", []), timestamps, RECENT_SIGNAL_BARS):
        bollinger_status = "squeezing"
        if volatility_assessment == "unknown":
            volatility_assessment = "low"

    # Walking the bands (recent only); takes precedence over squeeze
    recent_walking = _recent_markers(bollinger_data.get("walking_the_bands_markers", []), timestamps, RECENT_SIGNAL_BARS)
    if recent_walking:
        text = recent_walking[-1].get("text", "")
        if "Uptrend" in text:
            bollinger_status = "walking_upper_band"
            overall_trend = "strong_uptrend"
        elif "Downtrend" in text:
            bollinger_status = "walking_lower_band"
            overall_trend = "strong_downtrend"
        if volatility_assessment == "unknown":
            volatility_assessment = "expanding"

    # No marker: fall back to volatility
    if bollinger_status == "unknown":
        if volatility_assessment == "low":
            bollinger_status = "contracting"
        elif volatility_assessment == "high":
            bollinger_status = "expanding"
        elif volatility_assessment == "moderate":
            bollinger_status = "normal"

    return {
        "bollinger_status": bollinger_status,
        "volatility_assessment": volatility_assessment,
        "overall_trend": overall_trend,
    }


def get_technical_state(
    macd_data: Dict[str, Any],
    rsi_data: Dict[str, Any],
    bollinger_data: Dict[str, Any]
) -> TechnicalState:
    """
    Combines assessments from MACD, RSI, and Bollinger Bands into a comprehensive TechnicalState.
    """
    macd_assessment = assess_macd_state(macd_data)
    rsi_assessment = assess_rsi_state(rsi_data)
    bollinger_assessment = assess_bollinger_state(bollinger_data)

    technical_state = TechnicalState(
        macd_status=macd_assessment["macd_status"],
        rsi_status=rsi_assessment["rsi_status"],
        bollinger_status=bollinger_assessment["bollinger_status"],
        volatility_assessment=bollinger_assessment["volatility_assessment"]
    )

    technical_state.divergences.extend(macd_assessment["divergences"])
    technical_state.divergences.extend(rsi_assessment["divergences"])

    # Strong signals: Bollinger band walking or a recent MACD crossover.
    macd_status = macd_assessment["macd_status"]
    band_trend = bollinger_assessment["overall_trend"]
    strong_up = band_trend == "strong_uptrend" or macd_assessment["recent_crossover"] == "bullish"
    strong_down = band_trend == "strong_downtrend" or macd_assessment["recent_crossover"] == "bearish"

    if strong_up and not strong_down:
        technical_state.overall_trend = "uptrend"
        technical_state.momentum_assessment = "strong_bullish"
    elif strong_down and not strong_up:
        technical_state.overall_trend = "downtrend"
        technical_state.momentum_assessment = "strong_bearish"
    elif strong_up and strong_down:
        technical_state.overall_trend = "sideways"
        technical_state.momentum_assessment = "mixed"
    elif macd_status.startswith("bullish") and macd_status.endswith("above_zero"):
        technical_state.overall_trend = "uptrend"
        technical_state.momentum_assessment = "moderate_bullish"
    elif macd_status.startswith("bearish") and macd_status.endswith("below_zero"):
        technical_state.overall_trend = "downtrend"
        technical_state.momentum_assessment = "moderate_bearish"
    elif macd_status != "insufficient_data":
        technical_state.overall_trend = "sideways"
        technical_state.momentum_assessment = "neutral"

    return technical_state
