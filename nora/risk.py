from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_UP

from .config import Config
from .strategy import Signal, execution_budget

MIN_XLM = Decimal("0.0000001")


@dataclass(frozen=True)
class RiskDecision:
    approved: bool
    reason: str
    quote_amount: Decimal = Decimal("0")
    minimum_xlm: Decimal = Decimal("0")


class RiskSupervisor:
    """Single authority for trade-size and market-quality invariants."""

    def __init__(self, config: Config):
        self.config = config

    def authorize(self, signal: Signal, *, book: dict, quote_balance: Decimal,
                  daily_spent: Decimal, cooldown_ok: bool, pending_trade: bool,
                  data_quality_ok: bool) -> RiskDecision:
        if signal.action != "buy":
            return RiskDecision(False, "strategy abstained")
        if pending_trade:
            return RiskDecision(False, "unresolved transaction blocks new orders")
        if not data_quality_ok:
            return RiskDecision(False, "market data failed freshness or quality checks")
        if not cooldown_ok:
            return RiskDecision(False, "cooldown active")
        if Decimal(book["spread_bps"]) > self.config.max_spread_bps:
            return RiskDecision(False, "spread exceeds configured limit")
        if float(book["request_latency_seconds"]) > self.config.max_book_request_seconds:
            return RiskDecision(False, "order-book request was too slow")
        amount = execution_budget(
            quote_balance=quote_balance, daily_spent=daily_spent,
            max_per_trade=self.config.max_quote_per_trade,
            daily_cap=self.config.max_daily_quote_spend,
            reserve=self.config.min_quote_reserve, ask=Decimal(book["ask"]),
            asks=book["asks"], depth_share=self.config.max_ask_depth_share,
            slippage_bps=self.config.max_slippage_bps,
        )
        if amount <= 0:
            return RiskDecision(False, "no spendable quote balance or ask depth")
        ask = Decimal(book["ask"])
        minimum_xlm = (amount / (ask * (1 + self.config.max_slippage_bps / Decimal(10000)))).quantize(
            MIN_XLM, rounding=ROUND_UP
        )
        if minimum_xlm <= 0:
            return RiskDecision(False, "order is below Stellar amount precision")
        return RiskDecision(True, "all hard risk checks passed", amount, minimum_xlm)
