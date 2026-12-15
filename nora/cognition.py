from __future__ import annotations

from dataclasses import dataclass
from statistics import pstdev


@dataclass(frozen=True)
class MarketState:
    regime: str
    trend_return_24h: float | None
    trend_return_7d: float | None
    realized_volatility_24h: float | None
    data_quality: str
    quality_score: float


def infer_market_state(closes: list[float], *, bars_fresh: bool, book_fresh: bool) -> MarketState:
    """Produce a small, explainable state estimate from completed hourly closes."""
    if len(closes) < 169 or any(value <= 0 for value in closes[-169:]):
        return MarketState("unknown", None, None, None, "insufficient_history", 0.0)
    returns = [closes[index] / closes[index - 1] - 1 for index in range(len(closes) - 24, len(closes))]
    r24 = closes[-1] / closes[-25] - 1
    r7d = closes[-1] / closes[-169] - 1
    vol = pstdev(returns) * (24 ** 0.5)
    if not bars_fresh or not book_fresh:
        quality, score = "stale", 0.0
    else:
        quality = "good"
        score = min(1.0, max(0.0, 0.5 + min(len(closes), 200) / 400))
    if vol >= 0.08:
        regime = "high_volatility"
    elif r24 > 0.01 and r7d > 0:
        regime = "uptrend"
    elif r24 < -0.01 and r7d < 0:
        regime = "downtrend"
    else:
        regime = "range_or_transition"
    return MarketState(regime, r24, r7d, vol, quality, score)
