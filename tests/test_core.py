from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from nora.agent import Agent
from nora.config import Config
from nora.evaluation import walk_forward_backtest
from nora.learning import StrategySelector
from nora.reconcile import HorizonReconciler
from nora.risk import RiskSupervisor
from nora.store import Store
from nora.strategy import Signal, evaluate, evaluate_candidates


class StrategyTests(unittest.TestCase):
    def test_strategy_abstains_on_incomplete_or_stale_history(self):
        self.assertEqual(evaluate([1.0] * 20, list(range(20)), 10_000_000, 3_600_000).action, "hold")
        ts = [i * 3_600_000 for i in range(60)]
        self.assertEqual(evaluate([1.0] * 60, ts, ts[-1] + 8_000_000, 3_600_000).action, "hold")

    def test_strategy_candidates_are_versioned_and_deterministic(self):
        prices = [100 + i * 0.1 for i in range(200)]
        times = [i * 3_600_000 for i in range(len(prices))]
        a = evaluate_candidates(prices, times, times[-1] + 3_600_000, 3_600_000)
        b = evaluate_candidates(prices, times, times[-1] + 3_600_000, 3_600_000)
        self.assertEqual([x.strategy_id for x in a], ["trend_pullback_v1", "momentum_continuation_v1"])
        self.assertEqual(a, b)


class RiskTests(unittest.TestCase):
    def setUp(self):
        self.config = SimpleNamespace(
            max_spread_bps=Decimal("100"), max_book_request_seconds=30,
            max_quote_per_trade=Decimal("10"), max_daily_quote_spend=Decimal("30"),
            min_quote_reserve=Decimal("5"), max_ask_depth_share=Decimal("0.10"),
            max_slippage_bps=Decimal("75"),
        )
        self.book = {"spread_bps": Decimal("20"), "request_latency_seconds": 1,
                     "ask": Decimal("0.10"), "asks": [{"price": "0.10", "amount": "10000"}]}
        self.signal = Signal("buy", "test", strategy_id="test", heuristic_score=0.5)

    def test_risk_gate_caps_spend_and_preserves_quote_reserve(self):
        result = RiskSupervisor(self.config).authorize(
            self.signal, book=self.book, quote_balance=Decimal("100"), daily_spent=Decimal("0"),
            cooldown_ok=True, pending_trade=False, data_quality_ok=True,
        )
        self.assertTrue(result.approved)
        self.assertEqual(result.quote_amount, Decimal("10"))

    def test_risk_gate_vetoes_uncertain_trade_and_stale_data(self):
        risk = RiskSupervisor(self.config)
        args = dict(book=self.book, quote_balance=Decimal("100"), daily_spent=Decimal("0"),
                    cooldown_ok=True, pending_trade=False, data_quality_ok=True)
        self.assertFalse(risk.authorize(self.signal, **{**args, "pending_trade": True}).approved)
        self.assertFalse(risk.authorize(self.signal, **{**args, "data_quality_ok": False}).approved)


class PersistenceAndLearningTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(str(Path(self.temp.name) / "nora.sqlite3"))

    def tearDown(self):
        self.temp.cleanup()

    def test_shadow_learning_only_uses_matured_outcomes(self):
        start = 1_000_000
        self.store.add_shadow_candidate(start, "trend_pullback_v1", "1", 0.5)
        self.assertEqual(self.store.strategy_performance("trend_pullback_v1")["samples"], 0)
        bars = [(start + i * 3_600_000, 1 + i * 0.01) for i in range(10)]
        self.assertEqual(self.store.mature_shadow_candidates(bars, horizon_ms=6 * 3_600_000, round_trip_cost_bps=10), 1)
        self.assertEqual(self.store.strategy_performance("trend_pullback_v1")["samples"], 1)

    def test_adaptive_selector_keeps_baseline_until_matched_evidence(self):
        selector = StrategySelector(self.store, minimum_samples=10)
        baseline = Signal("hold", "baseline", strategy_id="trend_pullback_v1")
        alternative = Signal("buy", "alt", strategy_id="momentum_continuation_v1")
        selected, _ = selector.select([baseline, alternative])
        self.assertEqual(selected.strategy_id, "trend_pullback_v1")

    def test_decision_trace_persists_without_secrets(self):
        self.store.record_decision(snapshot_id="abc", regime="uptrend", strategy_id="trend_pullback_v1",
                                  action="hold", reason="test", confidence=0.2,
                                  risk_result="vetoed", details=json.dumps({"safe": True}))
        row = self.store.recent_decisions()[0]
        self.assertEqual(row["snapshot_id"], "abc")
        self.assertNotIn("secret", row["details"].lower())


class ReconciliationTests(unittest.TestCase):
    def test_ambiguous_or_nonmatching_payments_are_not_reconciled(self):
        reconciler = HorizonReconciler("https://example.invalid")
        when = datetime.now(timezone.utc)
        class Response:
            def raise_for_status(self): pass
            def json(self): return {"_embedded": {"records": []}}
        with patch.object(reconciler.session, "get", return_value=Response()):
            result = reconciler.match_payment(public_key="G" + "A" * 55, quote_code="USDC",
                                              quote_issuer="G" + "B" * 55,
                                              quote_amount=Decimal("5"), created_at=when)
        self.assertIsNone(result)


class BacktestTests(unittest.TestCase):
    def test_backtest_requires_chronological_warmup_and_is_cost_sensitive(self):
        ts = [i * 3_600_000 for i in range(100)]
        prices = [100 + i * 0.1 for i in range(100)]
        short = walk_forward_backtest(ts[:50], prices[:50], strategy_id="momentum_continuation_v1")
        self.assertEqual(short.trades, 0)
        low_cost = walk_forward_backtest(ts, prices, strategy_id="momentum_continuation_v1", cost_bps=0)
        high_cost = walk_forward_backtest(ts, prices, strategy_id="momentum_continuation_v1", cost_bps=100)
        self.assertGreater(low_cost.observations, 0)
        self.assertGreaterEqual(high_cost.net_total_return, -1.0)
        self.assertLessEqual(high_cost.net_total_return, low_cost.net_total_return)


class PaperIntegrationTests(unittest.TestCase):
    def test_integrated_cycle_records_paper_fill_and_never_initializes_signer(self):
        with tempfile.TemporaryDirectory() as temp:
            env = {
                "QUOTE_ASSET_CODE": "USDC", "QUOTE_ASSET_ISSUER": "G" + "A" * 55,
                "PAPER_TRADING": "true", "LIVE_TRADING": "false", "STELLAR_SECRET_KEY": "",
                "DATABASE_PATH": str(Path(temp) / "nora.sqlite3"), "MAX_QUOTE_PER_TRADE": "10",
                "MAX_DAILY_QUOTE_SPEND": "30", "MIN_QUOTE_RESERVE": "5",
                "MAX_ASK_DEPTH_SHARE": "0.1", "MAX_SPREAD_BPS": "100", "MAX_SLIPPAGE_BPS": "75",
            }
            with patch.dict(os.environ, env, clear=False):
                config = Config.from_env()
            store = Store(config.database_path)
            agent = Agent(config, store)
            now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
            last = (now_ms // 3_600_000) * 3_600_000 - 3_600_000
            bars = [{"timestamp": last - i * 3_600_000, "close": "1.0", "base_volume": "100"} for i in reversed(range(200))]
            class FakeMarket:
                def order_book(self):
                    return {"bid": Decimal("0.099"), "ask": Decimal("0.1"), "mid": Decimal("0.0995"),
                            "spread_bps": Decimal("20"), "asks": [{"price": "0.1", "amount": "10000"}],
                            "ledger": "123", "observed_at": datetime.now(timezone.utc).isoformat(),
                            "request_latency_seconds": 0.01}
                def hourly_bars(self, _): return bars
            agent.market = FakeMarket()
            buy = Signal("buy", "paper test", 1, 1, 40, 0.01, "trend_pullback_v1", 0.6)
            with patch("nora.agent.evaluate_candidates", return_value=[buy]):
                agent.cycle()
            self.assertIsNone(agent.executor)
            self.assertEqual(store.recent_events()[0]["kind"], "paper_trade")
            self.assertEqual(store.recent_decisions()[0]["risk_result"], "approved")


if __name__ == "__main__":
    unittest.main()
