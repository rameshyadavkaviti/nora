from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any


class Store:
    def __init__(self, path: str):
        self.path = path
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    def _initialize(self) -> None:
        with self.connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS bars (
                    timestamp_ms INTEGER PRIMARY KEY,
                    close TEXT NOT NULL,
                    volume TEXT NOT NULL,
                    captured_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    quote_amount TEXT,
                    xlm_amount TEXT,
                    price TEXT,
                    detail TEXT
                );
                CREATE TABLE IF NOT EXISTS state (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
            """)

    def add_bars(self, bars: list[dict[str, Any]]) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self.connect() as conn:
            conn.executemany(
                "INSERT OR IGNORE INTO bars(timestamp_ms, close, volume, captured_at) VALUES (?, ?, ?, ?)",
                [(int(b["timestamp"]), str(b["close"]), str(b.get("base_volume", "0")), now) for b in bars],
            )

    def get_closes(self, limit: int = 100) -> list[tuple[int, float]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT timestamp_ms, close FROM bars ORDER BY timestamp_ms DESC LIMIT ?", (limit,)).fetchall()
        return [(int(row["timestamp_ms"]), float(row["close"])) for row in reversed(rows)]

    def log_event(self, kind: str, *, quote: str | None = None, xlm: str | None = None, price: str | None = None, detail: str = "") -> int:
        with self.connect() as conn:
            cursor = conn.execute(
                "INSERT INTO events(created_at, kind, quote_amount, xlm_amount, price, detail) VALUES (?, ?, ?, ?, ?, ?)",
                (datetime.now(timezone.utc).isoformat(), kind, quote, xlm, price, detail[:1000]),
            )
            return int(cursor.lastrowid)

    def resolve_trade_event(self, event_id: int, kind: str, *, xlm: str | None = None, detail: str = "") -> None:
        with self.connect() as conn:
            conn.execute("UPDATE events SET kind=?, xlm_amount=?, detail=? WHERE id=?", (kind, xlm, detail[:1000], event_id))

    def has_uncertain_trade(self) -> bool:
        with self.connect() as conn:
            row = conn.execute("SELECT 1 FROM events WHERE kind IN ('trade_uncertain','trade_pending') LIMIT 1").fetchone()
        return row is not None

    def daily_spend(self) -> Decimal:
        day = datetime.now(timezone.utc).date().isoformat()
        with self.connect() as conn:
            row = conn.execute(
                "SELECT quote_amount FROM events WHERE kind IN ('trade_submitted','paper_trade') AND created_at >= ? AND quote_amount IS NOT NULL",
                (day,),
            ).fetchall()
        return sum((Decimal(item["quote_amount"]) for item in row), Decimal("0"))

    def last_trade_at(self) -> str | None:
        with self.connect() as conn:
            row = conn.execute("SELECT created_at FROM events WHERE kind IN ('trade_submitted','paper_trade') ORDER BY id DESC LIMIT 1").fetchone()
        return str(row[0]) if row else None

    def recent_events(self, limit: int = 20) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT created_at,kind,quote_amount,xlm_amount,price,detail FROM events ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(row) for row in rows]

    def set_state(self, key: str, value: str) -> None:
        with self.connect() as conn:
            conn.execute("INSERT INTO state(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

    def get_state(self, key: str) -> str | None:
        with self.connect() as conn:
            row = conn.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
        return str(row[0]) if row else None
