from __future__ import annotations

from .store import Store
from .strategy import Signal


class StrategySelector:
    """Evidence-gated selector; learning ranks candidates but never changes risk policy."""

    baseline_id = "trend_pullback_v1"
    def __init__(self, store: Store, minimum_samples: int = 30):
        self.store = store
        self.minimum_samples = minimum_samples

    def select(self, candidates: list[Signal]) -> tuple[Signal, dict[str, dict[str, float | int]]]:
        available = {signal.strategy_id: signal for signal in candidates}
        metrics = {strategy: self.store.strategy_performance(strategy) for strategy in available}
        baseline = available.get(self.baseline_id)
        if baseline is None:
            baseline = candidates[0]
        qualified = [
            signal for signal in candidates
            if int(metrics[signal.strategy_id]["samples"]) >= self.minimum_samples
        ]
        if not qualified:
            return baseline, metrics
        best = max(qualified, key=lambda signal: float(metrics[signal.strategy_id]["lower_confidence_bound"]))
        baseline_stats = metrics.get(self.baseline_id, {})
        if best.strategy_id != self.baseline_id:
            if int(baseline_stats.get("samples", 0)) < self.minimum_samples:
                return baseline, metrics
            baseline_score = float(baseline_stats["lower_confidence_bound"])
            best_score = float(metrics[best.strategy_id]["lower_confidence_bound"])
            if best_score <= baseline_score:
                return baseline, metrics
        return best, metrics
