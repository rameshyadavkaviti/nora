from __future__ import annotations

import sqlite3
from contextlib import contextmanager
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

    @contextmanager
    def connection(self):
        conn = self.connect()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _initialize(self) -> None:
        with self.connection() as conn:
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
                CREATE TABLE IF NOT EXISTS decisions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    snapshot_id TEXT NOT NULL,
                    regime TEXT NOT NULL,
                    strategy_id TEXT,
                    action TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    confidence REAL NOT NULL,
                    risk_result TEXT NOT NULL,
                    details TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS shadow_candidates (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    candle_timestamp_ms INTEGER NOT NULL,
                    strategy_id TEXT NOT NULL,
                    entry_price TEXT NOT NULL,
                    confidence REAL NOT NULL,
                    outcome_return REAL,
                    outcome_timestamp_ms INTEGER,
                    UNIQUE(candle_timestamp_ms, strategy_id)
                );
                CREATE INDEX IF NOT EXISTS idx_shadow_pending ON shadow_candidates(outcome_return, candle_timestamp_ms);
            """)

    def add_bars(self, bars: list[dict[str, Any]]) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self.connection() as conn:
            conn.executemany(
                "INSERT OR IGNORE INTO bars(timestamp_ms, close, volume, captured_at) VALUES (?, ?, ?, ?)",
                [(int(b["timestamp"]), str(b["close"]), str(b.get("base_volume", "0")), now) for b in bars],
            )

    def get_closes(self, limit: int = 2000) -> list[tuple[int, float]]:
        with self.connection() as conn:
            rows = conn.execute("SELECT timestamp_ms, close FROM bars ORDER BY timestamp_ms DESC LIMIT ?", (limit,)).fetchall()
        return [(int(row["timestamp_ms"]), float(row["close"])) for row in reversed(rows)]

    def log_event(self, kind: str, *, quote: str | None = None, xlm: str | None = None, price: str | None = None, detail: str = "") -> int:
        with self.connection() as conn:
            cursor = conn.execute(
                "INSERT INTO events(created_at, kind, quote_amount, xlm_amount, price, detail) VALUES (?, ?, ?, ?, ?, ?)",
                (datetime.now(timezone.utc).isoformat(), kind, quote, xlm, price, detail[:1000]),
            )
            return int(cursor.lastrowid)

    def resolve_trade_event(self, event_id: int, kind: str, *, xlm: str | None = None, detail: str = "") -> None:
        with self.connection() as conn:
            conn.execute("UPDATE events SET kind=?, xlm_amount=?, detail=? WHERE id=?", (kind, xlm, detail[:1000], event_id))

    def has_uncertain_trade(self) -> bool:
        with self.connection() as conn:
            row = conn.execute("SELECT 1 FROM events WHERE kind IN ('trade_uncertain','trade_pending') LIMIT 1").fetchone()
        return row is not None

    def pending_trades(self) -> list[dict[str, Any]]:
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT id,created_at,kind,quote_amount,detail FROM events WHERE kind IN ('trade_uncertain','trade_pending') ORDER BY id"
            ).fetchall()
        return [dict(row) for row in rows]

    def daily_spend(self) -> Decimal:
        day = datetime.now(timezone.utc).date().isoformat()
        with self.connection() as conn:
            row = conn.execute(
                "SELECT quote_amount FROM events WHERE kind IN ('trade_submitted','paper_trade') AND created_at >= ? AND quote_amount IS NOT NULL",
                (day,),
            ).fetchall()
        return sum((Decimal(item["quote_amount"]) for item in row), Decimal("0"))

    def last_trade_at(self) -> str | None:
        with self.connection() as conn:
            row = conn.execute("SELECT created_at FROM events WHERE kind IN ('trade_submitted','paper_trade') ORDER BY id DESC LIMIT 1").fetchone()
        return str(row[0]) if row else None

    def recent_events(self, limit: int = 20) -> list[dict[str, Any]]:
        with self.connection() as conn:
            rows = conn.execute("SELECT created_at,kind,quote_amount,xlm_amount,price,detail FROM events ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(row) for row in rows]

    def record_decision(self, *, snapshot_id: str, regime: str, strategy_id: str | None,
                        action: str, reason: str, confidence: float, risk_result: str,
                        details: str) -> int:
        with self.connection() as conn:
            cur = conn.execute(
                "INSERT INTO decisions(created_at,snapshot_id,regime,strategy_id,action,reason,confidence,risk_result,details) VALUES (?,?,?,?,?,?,?,?,?)",
                (datetime.now(timezone.utc).isoformat(), snapshot_id, regime, strategy_id, action,
                 reason[:500], float(confidence), risk_result, details[:4000]),
            )
            return int(cur.lastrowid)

    def recent_decisions(self, limit: int = 20) -> list[dict[str, Any]]:
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT created_at,snapshot_id,regime,strategy_id,action,reason,confidence,risk_result,details FROM decisions ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def add_shadow_candidate(self, candle_timestamp_ms: int, strategy_id: str,
                             entry_price: str, confidence: float) -> None:
        with self.connection() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO shadow_candidates(candle_timestamp_ms,strategy_id,entry_price,confidence) VALUES (?,?,?,?)",
                (int(candle_timestamp_ms), strategy_id, entry_price, float(confidence)),
            )

    def mature_shadow_candidates(self, bars: list[tuple[int, float]], *, horizon_ms: int,
                                 round_trip_cost_bps: float) -> int:
        """Score shadow entries only after a future completed bar is observable."""
        matured = 0
        if not bars:
            return matured
        with self.connection() as conn:
            pending = conn.execute(
                "SELECT id,candle_timestamp_ms,entry_price FROM shadow_candidates WHERE outcome_return IS NULL"
            ).fetchall()
            for row in pending:
                target = int(row["candle_timestamp_ms"]) + horizon_ms
                future = next(((ts, close) for ts, close in bars if ts >= target), None)
                if future is None or float(row["entry_price"]) <= 0:
                    continue
                gross = future[1] / float(row["entry_price"]) - 1
                net = gross - round_trip_cost_bps / 10000
                conn.execute(
                    "UPDATE shadow_candidates SET outcome_return=?,outcome_timestamp_ms=? WHERE id=? AND outcome_return IS NULL",
                    (net, int(future[0]), int(row["id"])),
                )
                matured += 1
        return matured

    def strategy_performance(self, strategy_id: str, limit: int = 250) -> dict[str, float | int]:
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT outcome_return FROM shadow_candidates WHERE strategy_id=? AND outcome_return IS NOT NULL ORDER BY candle_timestamp_ms DESC LIMIT ?",
                (strategy_id, limit),
            ).fetchall()
        values = [float(row[0]) for row in rows]
        if not values:
            return {"samples": 0, "mean_net_return": 0.0, "win_rate": 0.0, "lower_confidence_bound": 0.0}
        mean = sum(values) / len(values)
        # A conservative, shrinkage-style score: the live selector remains on the
        # baseline until evidence exists, then penalizes noisy/small samples.
        variance = sum((x - mean) ** 2 for x in values) / max(1, len(values) - 1)
        standard_error = (variance / len(values)) ** 0.5
        return {
            "samples": len(values), "mean_net_return": mean,
            "win_rate": sum(1 for x in values if x > 0) / len(values),
            "lower_confidence_bound": mean - 1.28 * standard_error,
        }

    def set_state(self, key: str, value: str) -> None:
        with self.connection() as conn:
            conn.execute("INSERT INTO state(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

    def get_state(self, key: str) -> str | None:
        with self.connection() as conn:
            row = conn.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
        return str(row[0]) if row else None
