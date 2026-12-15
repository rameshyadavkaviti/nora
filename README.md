# NORA — Stellar XLM Accumulation Agent

NORA is an auditable, risk-supervised trading agent for Stellar's native XLM markets. It combines market-state estimation, versioned strategy candidates, evidence-gated strategy selection, hard risk supervision, bounded Stellar execution, persistent decision memory, reconciliation, and chronological evaluation.

The system's objective is to improve long-term XLM accumulation after execution costs. This objective is not a promise of profit. The included strategy rules are hypotheses; empirical evaluation is required before treating them as useful.

## Architecture

Each cycle follows one traceable path:

1. Read the configured Stellar Classic order book, trade aggregates, and (in live mode) account balances.
2. Validate freshness and construct a market state: uptrend, downtrend, range/transition, high volatility, or unknown.
3. Generate candidates from a versioned trend-pullback baseline and momentum-continuation hypothesis.
4. Select using matured shadow outcomes only after `ADAPTIVE_MIN_SAMPLES` observations. Until then, retain the baseline. Updates rank policies; they cannot change risk limits.
5. Apply an independent risk supervisor for unresolved transactions, data quality, cooldown, spread, request latency, balance reserve, per-trade/daily caps, ask depth, slippage, and amount precision.
6. Either record a modeled paper fill or submit a self-destination strict-send payment. The signing key is never returned by APIs or included in logs.
7. Reconcile uncertain submissions against Horizon payments. An ambiguous outcome remains a trading halt; NORA does not retry blindly.
8. Persist the decision, inputs, strategy/risk versions, candidate outcomes, events, and walk-forward evaluation in SQLite.

Persistent data is required for continuity and adaptation. Mount a Railway volume at `/data`.

## What adaptation means

NORA records candidate entries once per completed candle. After the configured forward horizon is observable, it marks outcomes against later hourly bars after a conservative cost allowance. It estimates sample count, mean net return, win rate, and a lower-confidence-bound score. A non-baseline strategy is considered only after the minimum sample count and must beat the baseline score. Missing or immature evidence cannot promote a strategy.

This is bounded strategy selection, not automatic model training. The displayed heuristic score is not a calibrated probability. The walk-forward evaluator uses chronological holdout data and next-bar entries; its price-bar cost model is a proxy, not a guarantee of Stellar fill prices. Results are exploratory until confirmed against reconciled live fills.

## Safety and execution

- Paper mode is the default: `PAPER_TRADING=true`, `LIVE_TRADING=false`.
- Live mode requires `PAPER_TRADING=false`, `LIVE_TRADING=true`, a valid `STELLAR_SECRET_KEY`, the configured quote-asset issuer, and `LIVE_TRADING_ACK=I_UNDERSTAND_MAINNET_TRADES`.
- Live execution is restricted to Stellar Public Network and the configured pair. NORA only buys XLM with the quote asset. It does not sell, withdraw, change trustlines, or send funds to another account.
- Keep the quote asset identity exact: code **and** issuer. Verify issuer controls and redemption independently.
- Never commit the secret or place it in a build argument. Set it in Railway's secret variable editor.
- Existing default caps are `MAX_QUOTE_PER_TRADE=10`, `MAX_DAILY_QUOTE_SPEND=30`, and `MIN_QUOTE_RESERVE=5` in quote-asset units. These are hard limits, not recommended personal allocations.
- A pending or uncertain transaction blocks further entries until uniquely reconciled.

## Railway deployment

Railway builds the included Dockerfile. Configure the service to use the repository's `main` branch, listen on Railway's `PORT`, and mount a persistent volume at `/data`. Configure `QUOTE_ASSET_CODE` and `QUOTE_ASSET_ISSUER` for the intended market. Set `STATUS_API_TOKEN` to a strong random value for private diagnostics.

Endpoints:

- `GET /health` — process health and last cycle time.
- `GET /ready` — configuration, recent cycle freshness, and unresolved-transaction gate.
- `GET /summary` — public, reduced operational and market summary; excludes account balances and transaction details.
- `GET /status` — private detailed status; requires `X-Status-Token` matching `STATUS_API_TOKEN`.

Set paper mode before building or testing. Live mode must only be enabled after validation and with explicit operator authorization. Setting `LIVE_TRADING=false` or `PAPER_TRADING=true` stops new trade submissions after the service restarts with that configuration.

## Evaluation

Run the local test suite with:

```powershell
python -m unittest discover -s tests -v
```

Run chronological evaluation against bars already stored in the configured SQLite database with:

```powershell
python -m nora.cli
```

The report includes trade count, cumulative and mean net return, win rate, drawdown, assumed costs, warmup length, and test-period start. Always compare against passive XLM and quote-asset benchmarks before making performance claims.

## Known limitations

NORA uses one Horizon market-data source and the Stellar Classic order book. Its strategies are intentionally simple and not proven profitable. The backtest does not model exact path-payment routes, order-book queue position, partial fills, or changing liquidity. NORA only buys XLM and therefore does not manage drawdowns by selling. External news research, multi-venue routing, and automatic risk-limit changes are not part of this implementation.
