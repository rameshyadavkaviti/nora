from __future__ import annotations

import os
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation


def _decimal(name: str, default: str) -> Decimal:
    try:
        value = Decimal(os.getenv(name, default))
    except InvalidOperation as exc:
        raise ValueError(f"{name} must be a decimal number") from exc
    if not value.is_finite():
        raise ValueError(f"{name} must be finite")
    return value


def _bool(name: str, default: str = "false") -> bool:
    value = os.getenv(name, default).strip().lower()
    if value not in {"true", "false", "1", "0", "yes", "no"}:
        raise ValueError(f"{name} must be true or false")
    return value in {"true", "1", "yes"}


@dataclass(frozen=True)
class Config:
    network: str
    horizon_url: str
    quote_code: str
    quote_issuer: str
    paper_trading: bool
    live_trading: bool
    live_ack: str
    secret_key: str
    poll_seconds: int
    bar_resolution_ms: int
    database_path: str
    log_level: str
    max_quote_per_trade: Decimal
    max_daily_quote_spend: Decimal
    min_quote_reserve: Decimal
    max_spread_bps: Decimal
    max_slippage_bps: Decimal
    max_book_request_seconds: int
    max_ask_depth_share: Decimal
    cooldown_minutes: int
    shadow_horizon_hours: int
    adaptive_min_samples: int

    @classmethod
    def from_env(cls) -> "Config":
        network = os.getenv("STELLAR_NETWORK", "public").strip().lower()
        if network not in {"public", "testnet"}:
            raise ValueError("STELLAR_NETWORK must be public or testnet")
        default_horizon = "https://horizon.stellar.org" if network == "public" else "https://horizon-testnet.stellar.org"
        horizon_url = os.getenv("HORIZON_URL", default_horizon).rstrip("/")
        if not horizon_url.startswith("https://"):
            raise ValueError("HORIZON_URL must use HTTPS")
        quote_code = os.getenv("QUOTE_ASSET_CODE", "USDC").strip()
        quote_issuer = os.getenv("QUOTE_ASSET_ISSUER", "").strip()
        if not quote_code or quote_code == "XLM":
            raise ValueError("QUOTE_ASSET_CODE must name a credit asset; XLM is the base asset")
        if not re.fullmatch(r"[A-Za-z0-9]{1,12}", quote_code):
            raise ValueError("QUOTE_ASSET_CODE must be 1–12 alphanumeric characters")
        if quote_issuer and not re.fullmatch(r"G[A-Z2-7]{55}", quote_issuer):
            raise ValueError("QUOTE_ASSET_ISSUER must be a Stellar account public key beginning with G")
        if os.getenv("BAR_RESOLUTION_MS", "3600000") != "3600000":
            raise ValueError("BAR_RESOLUTION_MS must remain 3600000 (hourly candles)")

        cfg = cls(
            network=network, horizon_url=horizon_url, quote_code=quote_code, quote_issuer=quote_issuer,
            paper_trading=_bool("PAPER_TRADING", "true"), live_trading=_bool("LIVE_TRADING", "false"),
            live_ack=os.getenv("LIVE_TRADING_ACK", "").strip(), secret_key=os.getenv("STELLAR_SECRET_KEY", "").strip(),
            poll_seconds=int(os.getenv("POLL_INTERVAL_SECONDS", "60")),
            bar_resolution_ms=int(os.getenv("BAR_RESOLUTION_MS", "3600000")),
            database_path=os.getenv("DATABASE_PATH", "/data/nora.sqlite3"),
            log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
            max_quote_per_trade=_decimal("MAX_QUOTE_PER_TRADE", "10"),
            max_daily_quote_spend=_decimal("MAX_DAILY_QUOTE_SPEND", "30"),
            min_quote_reserve=_decimal("MIN_QUOTE_RESERVE", "5"),
            max_spread_bps=_decimal("MAX_SPREAD_BPS", "100"),
            max_slippage_bps=_decimal("MAX_SLIPPAGE_BPS", "75"),
            max_book_request_seconds=int(os.getenv("MAX_BOOK_REQUEST_SECONDS", "30")),
            max_ask_depth_share=_decimal("MAX_ASK_DEPTH_SHARE", "0.10"),
            cooldown_minutes=int(os.getenv("COOLDOWN_MINUTES", "240")),
            shadow_horizon_hours=int(os.getenv("SHADOW_HORIZON_HOURS", "6")),
            adaptive_min_samples=int(os.getenv("ADAPTIVE_MIN_SAMPLES", "30")),
        )
        if min(cfg.poll_seconds, cfg.bar_resolution_ms, cfg.max_book_request_seconds) <= 0:
            raise ValueError("poll interval, bar resolution, and request time limit must be positive")
        if min(cfg.max_quote_per_trade, cfg.max_daily_quote_spend, cfg.min_quote_reserve) < 0:
            raise ValueError("quote limits cannot be negative")
        if cfg.max_quote_per_trade <= 0 or cfg.max_daily_quote_spend <= 0:
            raise ValueError("trade and daily quote limits must be positive")
        if not (0 < cfg.max_ask_depth_share <= 1):
            raise ValueError("MAX_ASK_DEPTH_SHARE must be in (0, 1]")
        if cfg.max_spread_bps < 0 or not (0 <= cfg.max_slippage_bps < 10000):
            raise ValueError("spread/slippage limits are invalid")
        if cfg.cooldown_minutes < 0 or cfg.shadow_horizon_hours <= 0 or cfg.adaptive_min_samples < 10:
            raise ValueError("cooldown, shadow horizon, or adaptive evidence threshold is invalid")
        return cfg

    @property
    def is_live(self) -> bool:
        return self.live_trading and not self.paper_trading

    def live_blockers(self) -> list[str]:
        blockers: list[str] = []
        if not self.quote_issuer:
            blockers.append("QUOTE_ASSET_ISSUER is not set")
        if self.is_live:
            if not self.secret_key:
                blockers.append("STELLAR_SECRET_KEY is not set")
            if self.live_ack != "I_UNDERSTAND_MAINNET_TRADES":
                blockers.append("LIVE_TRADING_ACK is not set")
            if self.network != "public":
                blockers.append("live trading is restricted to the public network")
        return blockers

    def readiness(self) -> dict:
        blockers = self.live_blockers()
        return {
            "ready": not blockers,
            "mode": "live" if self.is_live else "paper",
            "network": self.network,
            "pair": f"XLM/{self.quote_code or 'UNCONFIGURED'}",
            "configuration_blockers": blockers,
        }
