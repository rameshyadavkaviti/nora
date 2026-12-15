from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import requests


class HorizonReconciler:
    """Resolve an uncertain intent only when Horizon exposes one exact matching payment."""

    def __init__(self, base_url: str, timeout: tuple[int, int] = (5, 15)):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.session = requests.Session()

    def match_payment(self, *, public_key: str, quote_code: str, quote_issuer: str,
                      quote_amount: Decimal, created_at: datetime) -> dict | None:
        try:
            response = self.session.get(
                f"{self.base_url}/accounts/{public_key}/payments",
                params={"limit": 100, "order": "desc"}, timeout=self.timeout,
            )
            response.raise_for_status()
            records = response.json().get("_embedded", {}).get("records", [])
        except (requests.RequestException, ValueError, TypeError):
            return None
        lower_bound = created_at.astimezone(timezone.utc) - timedelta(seconds=30)
        matches = []
        for item in records:
            try:
                when = datetime.fromisoformat(item["created_at"].replace("Z", "+00:00"))
                if when < lower_bound:
                    continue
                if item.get("type") != "path_payment_strict_send":
                    continue
                if item.get("from") != public_key or item.get("to") != public_key:
                    continue
                if item.get("source_asset_code") != quote_code or item.get("source_asset_issuer") != quote_issuer:
                    continue
                if item.get("asset_type") != "native":
                    continue
                if abs(Decimal(item["source_amount"]) - quote_amount) > Decimal("0.0000001"):
                    continue
                matches.append(item)
            except (KeyError, ValueError, TypeError):
                continue
        return matches[0] if len(matches) == 1 else None
