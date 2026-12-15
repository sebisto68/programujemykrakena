# td-bot (Kraken Futures)

Separate bot by the Trading Director. Default **PAPER** mode (real data, simulated orders). See docs/STRATEGY.md and docs/INTERFERENCE.md.

- Code: td_bot/ (config, strategy, risk, state, lock, broker, main). Tests: python -m pytest tests
- Research: research/fetch_data.py, backtest.py, grid.py, walkforward.py, robust.py (data/ is gitignored, re-fetch with fetch_data.py)
- Mac deploy: deploy/ (run_loop.sh, start.sh, stop.sh, status.sh, nl.baas.tdbot.plist) -> /Users/bas/td-bot-live
- Safeguards: allocation 250 USD, leverage <= 3, risk 1%/trade, max 2 positions, notional cap 150, daily loss 3% halt,
  kill switch -12% (persisted), clientOrderId prefix "tdb-" + check-before-retry, single-instance lock, exchange-side SL/TP
  reduceOnly (close at once if SL fails), never cancel_all/close_all, never trades the old bot's symbols.
- LIVE needs TD_MODE=live and TD_LIVE_CONFIRM=NO_INTERFERENCE_FIX_DEPLOYED in .env; the live order path has NOT yet been exercised on the exchange.
