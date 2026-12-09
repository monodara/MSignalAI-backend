# backend/app/schemas/stock_state.py
from pydantic import BaseModel, Field
from typing import List, Optional

# Re-using FundamentalStateItem from fundamental_state_rules
class FundamentalStateItem(BaseModel):
    status: str
    color: str

class FundamentalState(BaseModel):
    profitability: FundamentalStateItem
    growth: FundamentalStateItem
    cashflow: FundamentalStateItem
    balanceSheet: FundamentalStateItem
    valuationContext: FundamentalStateItem

class TechnicalState(BaseModel):
    overall_trend: str = "unknown"
    momentum_assessment: str = "unknown"
    volatility_assessment: str = "unknown"
    macd_status: str = "unknown" # e.g., "bullish_crossover", "bearish_crossover", "above_zero", "below_zero"
    rsi_status: str = "unknown" # e.g., "overbought", "oversold", "neutral"
    bollinger_status: str = "unknown" # e.g., "squeezing", "expanding", "walking_upper", "walking_lower"
    divergences: List[str] = Field(default_factory=list) # e.g., ["bullish_macd_divergence", "bearish_rsi_divergence"]

class NewsState(BaseModel):
    overall_sentiment: str = "neutral" # e.g., "positive", "neutral", "negative"
    significant_headlines: List[str] = Field(default_factory=list)
    overall_impact: str = "unknown" # e.g., "high", "medium", "low"

class OutlookSignal(BaseModel):
    """History of one currently active signal: what happened over the next days after past occurrences."""
    signal: str
    occurrences: int
    too_few_occurrences: bool = False
    up_share: Optional[float] = None  # share of past occurrences followed by a rise
    median_return_pct: Optional[float] = None
    p_value: Optional[float] = None  # binomial test of up_share against the base rate
    q_value: Optional[float] = None  # p-value adjusted for testing many signals (Benjamini-Hochberg)

class OutlookState(BaseModel):
    """Statistical outlook from daily data. Historical statistics, not predictions."""
    horizon_trading_days: int = 5
    range_model: Optional[str] = None
    range_80_low_pct: Optional[float] = None  # 80% range at the horizon, in % from the last close
    range_80_high_pct: Optional[float] = None
    backtest_coverage_80: Optional[float] = None  # how often the 80% range held in the backtest
    backtest_independent_windows: Optional[int] = None
    base_up_share: Optional[float] = None  # share of all days followed by a rise over the horizon
    base_median_return_pct: Optional[float] = None
    active_signals: List[OutlookSignal] = Field(default_factory=list)

class StockState(BaseModel):
    symbol: str
    timeframe: str = "1day" # Default to 1day
    technical_state: TechnicalState = Field(default_factory=TechnicalState)
    fundamental_state: FundamentalState
    news_state: NewsState = Field(default_factory=NewsState)
    # Only computed for the daily timeframe.
    outlook: Optional[OutlookState] = None
