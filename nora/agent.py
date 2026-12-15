from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from dataclasses import asdict
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from .cognition import infer_market_state
from .config import Config
from .evaluation import evaluate_library
from .execution import ExecutionError, StellarExecutor
from .learning import StrategySelector
from .market import HorizonMarket
from .reconcile import HorizonReconciler
from .risk import RiskSupervisor
from .store import Store
from .strategy import evaluate_candidates

log = logging.getLogger("nora.agent")
HOUR_MS = 3_600_000


def _jsonable(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {key: _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value


class Agent:
    def __init__(self, config: Config, store: Store):
        self.config = config
        self.store = store
        self.market = HorizonMarket(config.horizon_url, config.quote_code, config.quote_issuer) if config.quote_issuer else None
        self.executor = (
            StellarExecutor(config.horizon_url, config.network, config.secret_key, config.quote_code, config.quote_issuer)
            if config.is_live and config.secret_key and config.quote_issuer else None
        )
        self.reconciler = HorizonReconciler(config.horizon_url)
        self.selector = StrategySelector(store, config.adaptive_min_samples)
        self.risk = RiskSupervisor(config)
        self.last_snapshot: dict | None = None
        self.last_signal: dict | None = None
        self.last_error: str | None = None
        self.last_cycle_at: str | None = None
        self.balances: dict[str, str] = {}
        self.evaluation: list[dict] = []

    async def run(self) -> None:
        while True:
            try:
                await asyncio.to_thread(self.cycle)
            except Exception as exc:
                self.last_error = type(exc).__name__
                log.exception("Agent cycle failed (%s)", type(exc).__name__)
            await asyncio.sleep(self.config.poll_seconds)

    def _reconcile_pending(self) -> bool:
        pending = self.store.pending_trades()
        if not pending or not self.executor:
            return bool(pending)
        for event in pending:
            try:
                intent = json.loads(event["detail"])
                created_at = datetime.fromisoformat(intent["created_at"])
                match = self.reconciler.match_payment(
                    public_key=self.executor.public_key, quote_code=self.config.quote_code,
                    quote_issuer=self.config.quote_issuer, quote_amount=Decimal(event["quote_amount"]),
                    created_at=created_at,
                )
                if match:
                    self.store.resolve_trade_event(
                        int(event["id"]), "trade_submitted", xlm=match.get("amount"),
                        detail=f"reconciled_by_horizon hash={match.get('transaction_hash', '')}; ledger={match.get('ledger', '')}",
                    )
                    log.info("Reconciled pending Stellar payment from Horizon")
            except (ValueError, KeyError, TypeError):
                log.warning("Pending transaction intent could not be parsed; retaining trading halt")
        return self.store.has_uncertain_trade()

    def cycle(self) -> None:
        self.last_cycle_at = datetime.now(timezone.utc).isoformat()
        if not self.config.quote_issuer or self.market is None:
            self.last_signal = {"action": "hold", "reason": "QUOTE_ASSET_ISSUER is required"}
            return

        book = self.market.order_book()
        raw_bars = self.market.hourly_bars(self.config.bar_resolution_ms)
        self.store.add_bars(raw_bars)
        history = self.store.get_closes()
        now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        timestamps = [item[0] for item in history]
        closes = [item[1] for item in history]
        latest_bar_ms = timestamps[-1] if timestamps else 0
        bars_fresh = bool(timestamps and now_ms - (latest_bar_ms + self.config.bar_resolution_ms) <= self.config.bar_resolution_ms * 2)
        book_fresh = float(book["request_latency_seconds"]) <= self.config.max_book_request_seconds
        state = infer_market_state(closes, bars_fresh=bars_fresh, book_fresh=book_fresh)
        candidates = evaluate_candidates(closes, timestamps, now_ms, self.config.bar_resolution_ms)
        cost_bps = float(self.config.max_spread_bps + 2 * self.config.max_slippage_bps)
        self.store.mature_shadow_candidates(
            history, horizon_ms=self.config.shadow_horizon_hours * HOUR_MS,
            round_trip_cost_bps=cost_bps,
        )
        if latest_bar_ms:
            for candidate in candidates:
                if candidate.action == "buy":
                    self.store.add_shadow_candidate(latest_bar_ms, candidate.strategy_id, str(book["ask"]), candidate.heuristic_score)
        chosen, strategy_metrics = self.selector.select(candidates)
        self.evaluation = evaluate_library(timestamps, closes, cost_bps=cost_bps)

        self.last_snapshot = {
            "bid": book["bid"], "ask": book["ask"], "mid": book["mid"],
            "spread_bps": book["spread_bps"], "ledger": book["ledger"],
            "observed_at": book["observed_at"], "request_latency_seconds": book["request_latency_seconds"],
            "bars": len(history), "market_state": asdict(state),
        }
        pending_trade = self._reconcile_pending()
        cooldown_ok = True
        last_trade_at = self.store.last_trade_at()
        if last_trade_at:
            elapsed = (datetime.now(timezone.utc) - datetime.fromisoformat(last_trade_at)).total_seconds()
            cooldown_ok = elapsed >= self.config.cooldown_minutes * 60

        if self.executor:
            self.balances = {key: str(value) for key, value in self.market.account_balances(self.executor.public_key).items()}
            quote_balance = Decimal(self.balances.get(f"{self.config.quote_code}:{self.config.quote_issuer}", "0"))
        elif self.config.paper_trading:
            quote_balance = self.config.max_quote_per_trade + self.config.min_quote_reserve
        else:
            quote_balance = Decimal("0")

        risk = self.risk.authorize(
            chosen, book=book, quote_balance=quote_balance,
            daily_spent=self.store.daily_spend(), cooldown_ok=cooldown_ok,
            pending_trade=pending_trade, data_quality_ok=state.data_quality == "good",
        )
        snapshot_id = hashlib.sha256(
            f"{book.get('ledger')}|{latest_bar_ms}|{book['observed_at']}".encode("utf-8")
        ).hexdigest()[:24]
        decision_payload = {
            "selected": asdict(chosen), "candidates": [asdict(candidate) for candidate in candidates],
            "strategy_metrics": strategy_metrics, "walk_forward": self.evaluation,
            "market_state": asdict(state), "risk_reason": risk.reason,
        }
        self.store.record_decision(
            snapshot_id=snapshot_id, regime=state.regime, strategy_id=chosen.strategy_id,
            action=chosen.action, reason=chosen.reason, confidence=chosen.heuristic_score,
            risk_result="approved" if risk.approved else "vetoed", details=json.dumps(_jsonable(decision_payload)),
        )
        self.last_signal = _jsonable({
            "action": chosen.action, "strategy_id": chosen.strategy_id, "reason": chosen.reason,
            "heuristic_score": chosen.heuristic_score, "market_state": asdict(state),
            "candidates": [asdict(candidate) for candidate in candidates],
            "strategy_metrics": strategy_metrics, "walk_forward": self.evaluation,
            "risk": {"approved": risk.approved, "reason": risk.reason,
                     "quote_amount": risk.quote_amount, "minimum_xlm": risk.minimum_xlm},
            "snapshot_id": snapshot_id,
        })
        self.last_error = None
        if not risk.approved:
            self.last_signal["action"] = "hold"
            self.last_signal["reason"] = risk.reason
            return

        if not self.config.is_live:
            # Modeled paper fill at the observed ask with configured worst-case slippage.
            modeled_price = Decimal(book["ask"]) * (1 + self.config.max_slippage_bps / Decimal(10000))
            modeled_xlm = risk.quote_amount / modeled_price
            self.store.log_event(
                "paper_trade", quote=str(risk.quote_amount), xlm=str(modeled_xlm),
                price=str(modeled_price), detail=f"modeled_only strategy={chosen.strategy_id}; snapshot={snapshot_id}",
            )
            self.last_signal.update(action="paper_buy", reason="risk-approved modeled paper fill; no Stellar transaction submitted")
            return

        if self.config.live_blockers() or self.executor is None:
            self.last_signal.update(action="hold", reason="live trading configuration is incomplete")
            return

        intent_created_at = datetime.now(timezone.utc).isoformat()
        intent = {"created_at": intent_created_at, "strategy_id": chosen.strategy_id, "snapshot_id": snapshot_id}
        event_id = self.store.log_event(
            "trade_pending", quote=str(risk.quote_amount), price=str(book["ask"]),
            detail=json.dumps(intent),
        )
        try:
            result = self.executor.buy_xlm_strict_send(risk.quote_amount, risk.minimum_xlm)
            xlm_received = result.get("amount") or result.get("destination_amount")
            tx_hash = result.get("hash", "")
            self.store.resolve_trade_event(
                event_id, "trade_submitted", xlm=str(xlm_received or ""),
                detail=f"hash={tx_hash}; ledger={book['ledger'] or ''}; strategy={chosen.strategy_id}",
            )
            self.last_signal.update(action="live_buy_submitted", transaction_hash=tx_hash, xlm_received=xlm_received)
            log.info("Risk-approved Stellar payment submitted; strategy=%s", chosen.strategy_id)
        except ExecutionError as exc:
            self.store.resolve_trade_event(
                event_id, "trade_uncertain", detail=json.dumps(intent),
            )
            self.last_error = str(exc)
            self.last_signal.update(action="trade_uncertain", reason="submission outcome unknown; reconciliation now blocks new orders")
            log.warning("Stellar transaction outcome is uncertain; automatic entries paused")

    def status(self) -> dict:
        return _jsonable({
            "running": True, "configuration": self.config.readiness(),
            "last_cycle_at": self.last_cycle_at, "last_market": self.last_snapshot,
            "last_signal": self.last_signal, "balances": self.balances,
            "daily_quote_spend": self.store.daily_spend(), "last_error": self.last_error,
            "recent_events": self.store.recent_events(), "recent_decisions": self.store.recent_decisions(),
            "walk_forward_evaluation": self.evaluation,
            "pending_transaction_count": len(self.store.pending_trades()),
        })
