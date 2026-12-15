from __future__ import annotations

import asyncio
import hmac
import logging
import os
from datetime import datetime, timezone
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import FileResponse

from .agent import Agent
from .config import Config
from .store import Store

config = Config.from_env()
logging.basicConfig(level=getattr(logging, config.log_level, logging.INFO), format="%(asctime)s %(levelname)s %(name)s %(message)s")
store = Store(config.database_path)
agent = Agent(config, store)
agent_task: asyncio.Task | None = None


@asynccontextmanager
async def lifespan(_: FastAPI):
    global agent_task
    agent_task = asyncio.create_task(agent.run(), name="nora-agent")
    yield
    if agent_task:
        agent_task.cancel()
        try:
            await agent_task
        except asyncio.CancelledError:
            pass


app = FastAPI(title="NORA Stellar Agent", version="1.0.0", lifespan=lifespan, docs_url=None, redoc_url=None)


@app.get("/")
def dashboard() -> FileResponse:
    return FileResponse(os.path.join(os.path.dirname(__file__), "dashboard.html"), media_type="text/html")


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "agent_cycle_at": agent.last_cycle_at}


@app.get("/ready")
def ready() -> dict:
    result = config.readiness()
    cycle_at = agent.last_cycle_at
    fresh = False
    if cycle_at:
        try:
            elapsed = (datetime.now(timezone.utc) - datetime.fromisoformat(cycle_at)).total_seconds()
            fresh = elapsed <= max(180, config.poll_seconds * 3)
        except ValueError:
            fresh = False
    result.update({"agent_cycle_seen": bool(cycle_at), "agent_cycle_fresh": fresh})
    result["ready"] = result["ready"] and fresh and not agent.store.has_uncertain_trade()
    return result


@app.get("/summary")
def summary() -> dict:
    """Public, deliberately limited monitoring view; excludes balances and transaction details."""
    status = agent.status()
    signal = status.get("last_signal") or {}
    market = status.get("last_market") or {}
    return {
        "service": "NORA", "mode": config.readiness()["mode"],
        "market_scope": f"XLM/{config.quote_code}" if config.quote_code else "unconfigured",
        "multi_asset_discovery": False,
        "last_cycle_at": agent.last_cycle_at,
        "market": {key: market.get(key) for key in ("mid", "spread_bps", "ledger", "observed_at", "market_state")},
        "decision": {key: signal.get(key) for key in ("action", "strategy_id", "reason", "heuristic_score")},
        "risk": {key: (signal.get("risk") or {}).get(key) for key in ("approved", "reason")},
        "daily_quote_spend": status.get("daily_quote_spend"),
        "pending_transaction_count": status.get("pending_transaction_count"),
        "walk_forward_evaluation": status.get("walk_forward_evaluation"),
        "recent_events": [
            {key: row.get(key) for key in ("created_at", "kind")}
            for row in status.get("recent_events", [])[:12]
        ],
        "recent_decisions": [
            {key: row.get(key) for key in ("created_at", "regime", "strategy_id", "action", "reason", "risk_result")}
            for row in status.get("recent_decisions", [])[:10]
        ],
    }


@app.get("/status")
def status(x_status_token: str | None = Header(default=None)) -> dict:
    expected = os.getenv("STATUS_API_TOKEN", "")
    if not expected or not x_status_token or not hmac.compare_digest(expected, x_status_token):
        raise HTTPException(status_code=404, detail="Not found")
    return agent.status()
