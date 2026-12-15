from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from decimal import Decimal, ROUND_UP
from typing import Any

from .config import Config
from .execution import ExecutionError, StellarExecutor
from .market import HorizonMarket, MarketDataError
from .store import Store
from .strategy import evaluate, execution_budget

log = logging.getLogger("nora.agent")
MIN_XLM = Decimal("0.0000001")


def _jsonable(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {key: _jsonable(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_jsonable(item) for item in value]
    return value


class Agent:
    def __init__(self, config: Config, store: Store):
        self.config = config
        self.store = store
        self.market = HorizonMarket(config.horizon_url, config.quote_code, config.quote_issuer) if config.quote_issuer else None
        self.executor = (
            StellarExecutor(config.horizon_url, config.network, config.secret_key, config.quote_code, config.quote_issuer)
            if config.is_live and config.secret_key and config.quote_issuer
            else None
        )
        self.last_snapshot: dict | None = None
        self.last_signal: dict | None = None
        self.last_error: str | None = None
        self.last_cycle_at: str | None = None
        self.balances: dict[str, str] = {}

    async def run(self) -> None:
        while True:
            try:
                await asyncio.to_thread(self.cycle)
            except Exception as exc:
                self.last_error = type(exc).__name__
                log.exception("Agent cycle failed (%s)", type(exc).__name__)
            await asyncio.sleep(self.config.poll_seconds)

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
        signal = evaluate([item[1] for item in history], [item[0] for item in history], now_ms, self.config.bar_resolution_ms)
        self.last_snapshot = {
            "bid": book["bid"], "ask": book["ask"], "mid": book["mid"], "spread_bps": book["spread_bps"],
            "ledger": book["ledger"], "observed_at": book["observed_at"],
            "request_latency_seconds": book["request_latency_seconds"],
            "bars": len(history),
        }
        self.last_signal = {
            "action": signal.action, "reason": signal.reason, "close": signal.close,
            "sma50": signal.sma50, "rsi14": signal.rsi14, "momentum_6h": signal.momentum_6h,
        }
        self.last_error = None
        if signal.action != "buy":
            return
        if self.store.has_uncertain_trade():
            self.last_signal.update(action="hold", reason="an earlier live transaction has an uncertain outcome; reconcile it before resuming")
            return
        if book["spread_bps"] > self.config.max_spread_bps:
            self.last_signal.update(action="hold", reason="spread exceeds configured limit")
            return
        # A book fetch is a snapshot; request latency is used as a basic freshness guard.
        if book["request_latency_seconds"] > self.config.max_book_request_seconds:
            self.last_signal.update(action="hold", reason="order-book request was too slow")
            return
        last_trade_at = self.store.last_trade_at()
        if last_trade_at:
            elapsed = (datetime.now(timezone.utc) - datetime.fromisoformat(last_trade_at)).total_seconds()
            if elapsed < self.config.cooldown_minutes * 60:
                self.last_signal.update(action="hold", reason="cooldown active")
                return
        quote_balance = Decimal("0")
        if self.executor:
            self.balances = {key: str(value) for key, value in self.market.account_balances(self.executor.public_key).items()}
            quote_balance = Decimal(self.balances.get(f"{self.config.quote_code}:{self.config.quote_issuer}", "0"))
        elif self.config.paper_trading:
            # Paper observations never represent fills. Use only a synthetic balance ceiling for sizing.
            quote_balance = self.config.max_quote_per_trade + self.config.min_quote_reserve
        else:
            self.last_signal.update(action="hold", reason="live executor is not initialized")
            return
        quote_amount = execution_budget(
            quote_balance=quote_balance,
            daily_spent=Decimal(str(self.store.daily_spend())),
            max_per_trade=self.config.max_quote_per_trade,
            daily_cap=self.config.max_daily_quote_spend,
            reserve=self.config.min_quote_reserve,
            ask=book["ask"], asks=book["asks"], depth_share=self.config.max_ask_depth_share,
            slippage_bps=self.config.max_slippage_bps,
        )
        if quote_amount <= 0:
            self.last_signal.update(action="hold", reason="no spendable quote balance or ask depth")
            return
        minimum_xlm = (quote_amount / (book["ask"] * (1 + self.config.max_slippage_bps / Decimal(10000)))).quantize(MIN_XLM, rounding=ROUND_UP)
        if minimum_xlm <= 0:
            self.last_signal.update(action="hold", reason="order is below Stellar's amount precision")
            return
        self.last_signal.update(quote_amount=quote_amount, minimum_xlm=minimum_xlm)
        if not self.config.is_live:
            self.store.log_event("paper_trade", quote=str(quote_amount), xlm=str(minimum_xlm), price=str(book["ask"]), detail="candidate only; no fill assumed")
            self.last_signal.update(action="paper_buy_candidate", reason="paper mode; no transaction submitted")
            return
        if self.config.live_blockers() or self.executor is None:
            self.last_signal.update(action="hold", reason="live trading configuration is incomplete")
            return
        event_id = self.store.log_event(
            "trade_pending", quote=str(quote_amount), price=str(book["ask"]),
            detail="submission started; reconcile this order before retrying if the process stops",
        )
        try:
            result = self.executor.buy_xlm_strict_send(quote_amount, minimum_xlm)
            xlm_received = result.get("amount") or result.get("destination_amount")
            self.store.resolve_trade_event(
                event_id, "trade_submitted", xlm=str(xlm_received or ""),
                detail=f"hash={result.get('hash', '')}; ledger={book['ledger'] or ''}",
            )
            self.last_signal.update(action="live_buy_submitted", transaction_hash=result.get("hash"), xlm_received=xlm_received)
            log.info("Strict-send trade submitted; hash=%s", result.get("hash", "unknown"))
        except ExecutionError as exc:
            self.store.resolve_trade_event(event_id, "trade_uncertain", detail=f"{exc}; check the account and Horizon transaction history before clearing this record")
            self.last_error = str(exc)
            self.last_signal.update(action="trade_uncertain", reason="submission outcome may be unknown; reconcile the account before resuming")
            log.warning("Trade outcome is uncertain; automatic entries are now paused")

    def status(self) -> dict:
        return _jsonable({
            "running": True,
            "configuration": self.config.readiness(),
            "last_cycle_at": self.last_cycle_at,
            "last_market": self.last_snapshot,
            "last_signal": self.last_signal,
            "balances": self.balances,
            "daily_quote_spend": self.store.daily_spend(),
            "last_error": self.last_error,
            "recent_events": self.store.recent_events(),
        })
