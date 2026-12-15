from __future__ import annotations

from dataclasses import asdict, dataclass

from .strategy import evaluate_candidates


@dataclass(frozen=True)
class BacktestResult:
    strategy_id: str
    observations: int
    trades: int
    net_total_return: float
    mean_trade_return: float
    win_rate: float
    max_drawdown: float
    cost_bps: float
    warmup_bars: int
    test_start_timestamp_ms: int | None

    def as_dict(self) -> dict:
        return asdict(self)


def walk_forward_backtest(timestamps: list[int], closes: list[float], *, strategy_id: str,
                          cost_bps: float = 50.0, holding_bars: int = 6,
                          train_fraction: float = 0.7) -> BacktestResult:
    """Chronological out-of-sample event test with next-bar entry and no random splits."""
    n = min(len(timestamps), len(closes))
    timestamps, closes = timestamps[-n:], closes[-n:]
    warmup = max(50, int(n * train_fraction))
    if n < warmup + holding_bars + 1:
        return BacktestResult(strategy_id, 0, 0, 0.0, 0.0, 0.0, 0.0, cost_bps, warmup, None)
    returns: list[float] = []
    equity, peak, max_drawdown = 1.0, 1.0, 0.0
    last_exit = warmup
    for i in range(warmup, n - holding_bars - 1):
        if i < last_exit:
            continue
        signals = evaluate_candidates(closes[:i + 1], timestamps[:i + 1],
                                      timestamps[i] + 3_600_000, 3_600_000)
        candidate = next((signal for signal in signals if signal.strategy_id == strategy_id), None)
        if candidate is None or candidate.action != "buy":
            continue
        entry_index = i + 1  # Avoid assuming a fill at the decision candle's close.
        exit_index = entry_index + holding_bars
        gross = closes[exit_index] / closes[entry_index] - 1 if closes[entry_index] > 0 else 0.0
        net = gross - cost_bps / 10_000
        returns.append(net)
        equity *= max(0.0, 1 + net)
        peak = max(peak, equity)
        if peak > 0:
            max_drawdown = max(max_drawdown, (peak - equity) / peak)
        last_exit = exit_index
    return BacktestResult(
        strategy_id=strategy_id, observations=max(0, n - warmup - holding_bars - 1),
        trades=len(returns), net_total_return=equity - 1,
        mean_trade_return=sum(returns) / len(returns) if returns else 0.0,
        win_rate=sum(1 for value in returns if value > 0) / len(returns) if returns else 0.0,
        max_drawdown=max_drawdown, cost_bps=cost_bps, warmup_bars=warmup,
        test_start_timestamp_ms=timestamps[warmup] if warmup < n else None,
    )


def evaluate_library(timestamps: list[int], closes: list[float], *, cost_bps: float = 50.0) -> list[dict]:
    ids = ("trend_pullback_v1", "momentum_continuation_v1")
    return [walk_forward_backtest(timestamps, closes, strategy_id=item, cost_bps=cost_bps).as_dict() for item in ids]
