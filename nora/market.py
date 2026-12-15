from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import time

import requests


class MarketDataError(RuntimeError):
    pass


class HorizonMarket:
    def __init__(self, base_url: str, quote_code: str, quote_issuer: str):
        self.base_url = base_url.rstrip("/")
        self.quote_code = quote_code
        self.quote_issuer = quote_issuer
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": "NORA-Stellar-Agent/1.0", "Accept": "application/json"})

    def _get(self, path: str, params: dict | None = None) -> tuple[dict, dict, float]:
        started = time.monotonic()
        try:
            response = self.session.get(f"{self.base_url}{path}", params=params, timeout=(5, 15))
            response.raise_for_status()
            payload = response.json()
        except (requests.RequestException, ValueError) as exc:
            raise MarketDataError(f"Horizon request failed for {path}: {type(exc).__name__}") from exc
        return payload, dict(response.headers), time.monotonic() - started

    @property
    def counter_type(self) -> str:
        return "credit_alphanum4" if len(self.quote_code) <= 4 else "credit_alphanum12"

    def order_book(self, limit: int = 50) -> dict:
        params = {
            "selling_asset_type": "native",
            "buying_asset_type": self.counter_type,
            "buying_asset_code": self.quote_code,
            "buying_asset_issuer": self.quote_issuer,
            "limit": limit,
        }
        data, headers, latency = self._get("/order_book", params)
        bids = data.get("bids", [])
        asks = data.get("asks", [])
        if not bids or not asks:
            raise MarketDataError("configured XLM/quote order book has no two-sided market")
        bid = Decimal(bids[0]["price"])
        ask = Decimal(asks[0]["price"])
        if bid <= 0 or ask < bid:
            raise MarketDataError("order book returned invalid or crossed prices")
        mid = (bid + ask) / 2
        spread_bps = (ask - bid) / mid * Decimal(10000)
        return {
            "bid": bid,
            "ask": ask,
            "mid": mid,
            "spread_bps": spread_bps,
            "bids": bids,
            "asks": asks,
            "ledger": headers.get("X-Ledger", headers.get("x-ledger")),
            "observed_at": datetime.now(timezone.utc).isoformat(),
            "request_latency_seconds": latency,
        }

    def hourly_bars(self, resolution_ms: int, lookback_bars: int = 200) -> list[dict]:
        now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        end_ms = now_ms - (now_ms % resolution_ms)
        start_ms = end_ms - resolution_ms * lookback_bars
        params = {
            "base_asset_type": "native",
            "counter_asset_type": self.counter_type,
            "counter_asset_code": self.quote_code,
            "counter_asset_issuer": self.quote_issuer,
            "start_time": start_ms,
            "end_time": end_ms,
            "resolution": resolution_ms,
            "offset": 0,
            "order": "asc",
            "limit": 200,
        }
        data, _, _ = self._get("/trade_aggregations", params)
        return data.get("_embedded", {}).get("records", [])

    def account_balances(self, public_key: str) -> dict[str, Decimal]:
        data, _, _ = self._get(f"/accounts/{public_key}")
        balances: dict[str, Decimal] = {}
        for item in data.get("balances", []):
            if item.get("asset_type") == "native":
                balances["XLM"] = Decimal(item.get("balance", "0"))
            else:
                identity = f"{item.get('asset_code')}:{item.get('asset_issuer')}"
                balances[identity] = Decimal(item.get("balance", "0"))
        return balances
