# Crypto signal bot, centralized management edition

Scans the top Binance USDT coins every 5 minutes, sends Telegram signals, tracks every trade to its stop-loss or target,
and publishes a dashboard. Analysis only: it never places orders and gives no financial advice.
Exchange trading is not implemented; `trading_enabled` is always forced off.

## Architecture
| Layer | Files |
|---|---|
| Configuration | `config.json` (your settings, may be sparse), `config.full.json` (every setting with its default), `config.schema.json` (ranges and descriptions), `config_manager.py` (validation, profiles, last-good fallback, versioning) |
| Signal engines | `signal_once.py` (legacy engine, alerts, trade tracking), `signal_quality.py` (Signal Quality Engine V2, run in `shadow` mode first) |
| Studies | `backtest.py` (1h crypto, fees, exit modes, concept scorecard), `history.py` (37 markets, daily, older vs newer, fair control) |
| Website | `index.html` (dashboard), `live.html` (scanner), `config.html` (Config Center), `help.html` |
| Automation | `.github/workflows/signals.yml` (every 5 minutes), `backtest.yml`, `history.yml`, `tests.yml` |
| Tests | `tests/test_system.py`, run with `python -m unittest discover -s tests -v` |

## Setup
1. Repository secrets: `TELEGRAM_TOKEN`, `TELEGRAM_CHAT_ID`. Optional: `TELEGRAM_STATUS_TOKEN`, `TELEGRAM_STATUS_CHAT_ID`,
   `TELEGRAM_SUMMARY_TOKEN`, `TELEGRAM_SUMMARY_CHAT_ID`, `TELEGRAM_TRADES_TOKEN`, `TELEGRAM_TRADES_CHAT_ID`, `TWELVEDATA_KEY` (history study).
   `config.json` only names which secret each alert uses, for example `"bot": "TELEGRAM_STATUS_TOKEN"`.
2. Settings > Pages: deploy from branch `main`, folder `/ (root)`.
3. Run **Crypto signals** once from the Actions tab. The `data` branch (record, dashboard data, config history) is created automatically.
4. Optional exact 5-minute timing: a cron-job.org job that POSTs `{"ref":"main"}` to
   `https://api.github.com/repos/<owner>/<repo>/actions/workflows/signals.yml/dispatches` with a fine-grained token (Actions read and write).

## Rules of the project
1. The legacy engine stays the default. V2 first runs in `shadow` mode and is compared trade by trade.
2. Live trading is never switched on automatically; paper signals only.
3. Secrets never appear in the repository or the website.
4. A change is trusted only after backtest, paper tracking and review. Win rate alone is not the measure: profit factor,
   expectancy, drawdown, fees and sample size count too.
5. Free GitHub limits apply: scheduled runs can be a few minutes late, and a static page cannot hold a login or a token.

## Roadmap
Done: Phase 1 audit, Phase 2 configuration, Phase 3 alerts and scheduling, Phase 4 Signal Quality Engine V2 (shadow comparison),
Config Center and engine comparison on the website, regression tests.
Next: richer exit management (TP1-3, partial profit, trailing stop, breakeven), per-indicator parameters, chart patterns,
risk limits (daily and weekly loss, drawdown), weekly and monthly reports, API health check workflow.
