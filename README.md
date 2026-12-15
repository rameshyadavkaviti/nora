# NORA — Stellar XLM Accumulation Agent

NORA is a small, auditable quantitative agent for accumulating XLM through Stellar's native market. It reads the configured XLM/quote order book and hourly trade aggregates, applies a deterministic trend-and-pullback entry rule, enforces trade and daily spend limits, and submits a bounded strict-send payment when live trading is explicitly enabled.

This repository started empty. The implementation is a production-oriented baseline, not evidence that the strategy has an edge. It does not claim to maximize returns, and it has no backtest results. Run paper mode first and evaluate live fills before considering any scale-up.

## Safety and strategy

- Paper mode is the default. Live trading requires both `PAPER_TRADING=false` and `LIVE_TRADING=true`, a valid Stellar secret, a configured quote asset issuer, and explicit acknowledgement with `LIVE_TRADING_ACK=I_UNDERSTAND_MAINNET_TRADES`.
- Mainnet is the default network. Use a dedicated Stellar account, fund only the intended quote budget plus a small XLM fee/reserve balance, and do not reuse a wallet containing unrelated assets.
- NORA only buys XLM with the configured quote asset. It never sells XLM, withdraws, changes trustlines, or moves funds to another account. This favors accumulation and limits signing authority, but it does not protect the value of XLM inventory during a drawdown.
- The signal is an unvalidated hypothesis: price above its 50-hour simple moving average, hourly RSI(14) between 28 and 45, and positive 6-hour momentum. The book must be fresh, the spread narrow enough, and displayed ask depth sufficient. One-hour aggregates are sampled from Horizon and can be incomplete or delayed.
- Orders use Stellar strict-send path payments with a minimum acceptable XLM amount derived from the observed ask and configured slippage cap. The ledger may still reject a transaction or the route may not fill.
- Signals are rules, not an AI forecast. No historical performance, profitability, or optimal sizing is asserted.

## Railway

Deploy this repository as a Railway service from GitHub. Railway detects the `Dockerfile`. Add a persistent volume mounted at `/data` so the SQLite ledger survives redeploys. The entrypoint makes the mount directory writable, then runs the service as an unprivileged user. The service listens on Railway's `PORT` and exposes `/health`, `/ready`, and `/status`. Set a random `STATUS_API_TOKEN` in Railway to access the private status endpoint with the `X-Status-Token` header; without it, `/status` is hidden.

Copy `.env.example` into Railway variables and review every value. Keep paper mode on initially. To permit live trades, change the three explicit live switches and add `STELLAR_SECRET_KEY` in Railway's secret variable editor. Never commit the secret or put it in a build argument.

Required for market data: `QUOTE_ASSET_CODE`, `QUOTE_ASSET_ISSUER`.

Required for live trading: the market data settings, `STELLAR_SECRET_KEY`, `PAPER_TRADING=false`, `LIVE_TRADING=true`, and `LIVE_TRADING_ACK=I_UNDERSTAND_MAINNET_TRADES`.

## Configuration

See [.env.example](.env.example). Important risk settings:

- `MAX_QUOTE_PER_TRADE`: maximum quote balance sent in one order.
- `MAX_DAILY_QUOTE_SPEND`: cap on successfully submitted quote spend per UTC day.
- `MIN_QUOTE_RESERVE`: quote balance preserved for manual control.
- `MAX_SPREAD_BPS`, `MAX_SLIPPAGE_BPS`: market quality and execution bounds.
- `COOLDOWN_MINUTES`: minimum interval between trade attempts.
- `MAX_BOOK_REQUEST_SECONDS`: reject slow market-data responses.

The bot cannot infer whether the quote asset is safe or redeemable. Verify its issuer and authorization controls yourself. Stellar assets are identified by both code and issuer.

## Operations

- `GET /health`: process health.
- `GET /ready`: configuration and market-data readiness (does not reveal secret material).
- `GET /status`: current operational state, balances when available, last market snapshot, signal and recent outcomes.
- Stop trading by setting `LIVE_TRADING=false` or `PAPER_TRADING=true` in Railway.
- A persistent volume is strongly recommended; without it, cooldown, daily spend accounting, and candle history reset on redeploy.

## Known limitations before increasing capital

This first version has no out-of-sample backtest, durable external alerting, independent price oracle, automatic sell/stop logic, or multi-venue routing. Horizon is used because the Stellar Classic order book and submission endpoints are available there; confirm current service lifecycle and provider limits for the chosen Horizon host. The bot fails closed when it cannot read the account, market, or configuration.

## Development

Python 3.12 is used in the container. Run locally with `pip install -r requirements.txt` then `uvicorn nora.app:app --host 0.0.0.0 --port 8000`. Configure `.env` values in your shell; the application does not load secret files automatically.
