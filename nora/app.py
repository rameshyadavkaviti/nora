from __future__ import annotations

import asyncio
import hmac
import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException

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


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/ready")
def ready() -> dict:
    return config.readiness()


@app.get("/status")
def status(x_status_token: str | None = Header(default=None)) -> dict:
    expected = os.getenv("STATUS_API_TOKEN", "")
    if not expected or not x_status_token or not hmac.compare_digest(expected, x_status_token):
        raise HTTPException(status_code=404, detail="Not found")
    return agent.status()
