from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class Signal:
    action: str
    reason: str
    close: float | None = None
    sma50: float | None = None
    rsi14: float | None = None
    momentum_6h: float | None = None
    strategy_id: str = "trend_pullback_v1"
    heuristic_score: float = 0.0


def rsi(closes: list[float], period: int = 14) -> float | None:
    if len(closes) < period + 1:
        return None
    changes = [closes[i] - closes[i - 1] for i in range(len(closes) - period, len(closes))]
    gains = sum(max(value, 0) for value in changes) / period
    losses = sum(max(-value, 0) for value in changes) / period
    if losses == 0:
        return 100.0 if gains > 0 else 50.0
    return 100 - 100 / (1 + gains / losses)


def evaluate(closes: list[float], timestamps: list[int], now_ms: int, bar_resolution_ms: int) -> Signal:
    if len(closes) < 50:
        return Signal("hold", f"need 50 hourly bars; have {len(closes)}")
    # Exclude an incomplete or stale last aggregate; use only completed hourly candles.
    valid = [(ts, close) for ts, close in zip(timestamps, closes) if ts + bar_resolution_ms <= now_ms]
    if len(valid) < 50:
        return Signal("hold", f"need 50 completed hourly bars; have {len(valid)}")
    latest_ts, _ = valid[-1]
    if now_ms - (latest_ts + bar_resolution_ms) > bar_resolution_ms * 2:
        return Signal("hold", "latest completed candle is stale")
    values = [close for _, close in valid]
    last = values[-1]
    sma50 = sum(values[-50:]) / 50
    momentum = last / values[-7] - 1 if len(values) >= 7 and values[-7] > 0 else 0.0
    rsi14 = rsi(values, 14)
    if rsi14 is None:
        return Signal("hold", "insufficient prices for RSI", last, sma50)
    if last > sma50 and 28 <= rsi14 <= 45 and momentum > 0:
        return Signal("buy", "uptrend with pullback recovery and positive 6-hour momentum", last, sma50, rsi14, momentum,
                      "trend_pullback_v1", 0.65)
    return Signal("hold", "entry conditions not met", last, sma50, rsi14, momentum)


def evaluate_candidates(closes: list[float], timestamps: list[int], now_ms: int,
                        bar_resolution_ms: int) -> list[Signal]:
    """Return deterministic, versioned strategy hypotheses plus the incumbent baseline."""
    baseline = evaluate(closes, timestamps, now_ms, bar_resolution_ms)
    if len(closes) < 25:
        return [baseline]
    valid = [(ts, close) for ts, close in zip(timestamps, closes) if ts + bar_resolution_ms <= now_ms]
    if len(valid) < 25 or now_ms - (valid[-1][0] + bar_resolution_ms) > bar_resolution_ms * 2:
        return [baseline]
    values = [close for _, close in valid]
    last = values[-1]
    rsi14 = rsi(values, 14)
    ret6h = last / values[-7] - 1 if len(values) >= 7 and values[-7] > 0 else 0.0
    ret24h = last / values[-25] - 1 if values[-25] > 0 else 0.0
    sma20 = sum(values[-20:]) / 20
    if rsi14 is not None and last > sma20 and ret6h >= 0.005 and ret24h > 0:
        momentum = Signal("buy", "positive 6-hour and 24-hour momentum above the 20-hour mean",
                          last, sma20, rsi14, ret6h, "momentum_continuation_v1", 0.55)
    else:
        momentum = Signal("hold", "momentum continuation conditions not met", last, sma20,
                          rsi14, ret6h, "momentum_continuation_v1", 0.0)
    return [baseline, momentum]


def execution_budget(
    quote_balance: Decimal,
    daily_spent: Decimal,
    max_per_trade: Decimal,
    daily_cap: Decimal,
    reserve: Decimal,
    ask: Decimal,
    asks: list[dict],
    depth_share: Decimal,
    slippage_bps: Decimal,
) -> Decimal:
    available = min(max_per_trade, daily_cap - daily_spent, quote_balance - reserve)
    if available <= 0:
        return Decimal("0")
    max_price = ask * (1 + slippage_bps / Decimal(10000))
    depth_xlm = sum((Decimal(row["amount"]) for row in asks if Decimal(row["price"]) <= max_price), Decimal("0"))
    capacity = depth_xlm * depth_share * ask
    return max(Decimal("0"), min(available, capacity))
