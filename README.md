# Options Screener: NIFTY & SENSEX intraday

**Model 3.0 (current):** expiry-day option selling on NIFTY (Tuesday) and SENSEX (Thursday). It opens an iron fly at 09:20 and 10:15 and a trend credit spread at 13:00, with every position out by 15:15. It was built and tested on real traded option prices for 2021–2026; see `research/MODEL_NOTES.md`. The earlier option-buying model is retired.
It is built like the NEPSE Screener: a Python engine run by GitHub Actions, a dashboard on GitHub Pages, a call journal that tracks every signal's real outcome, and a backtest judged on absolute results after costs.

**Dashboard:** https://grgsuman23.github.io/options-screener/ (after Pages is switched on, see Setup)

## What it does

One GitHub Actions job (`session.yml`) runs through each trading day and scans about 40 seconds after every 5-minute bar closes (09:15–15:30 IST, which is 09:30–15:45 Nepal time). No outside timer is needed. Each scan:

1. Pulls 5-minute bars for NIFTY, SENSEX and India VIX (Yahoo Finance) and the NIFTY option chain (NSE).
2. Works out the indicators: the session average price (a VWAP proxy, because an index has no volume), 9/21 EMA, RSI, ATR, Supertrend, opening range, the previous day's high/low/close and its pivot range (CPR).
3. Replays the day bar by bar with the model and records any call: buy the ATM CE or PE of the nearest weekly expiry, with a stop, a target or trailing stop, and a time limit.
4. Reads the option chain: PCR, max pain, call and put OI walls, ATM IV, and the OI-change bias near the money. Each call records whether the chain agreed. The chain doesn't filter calls yet, because it can't be backtested.
5. Updates the journal and the dashboard, and sends Telegram alerts if they are set up.

After the close, the daily job stores the day's bars, settles the journal on complete bars, and re-runs the backtest on the longer history.

## Model

See `settings.yaml`; every rule is a setting. Model history and test results are in `research/MODEL_NOTES.md`.

## Backtest

`python run.py backtest` writes `docs/data/backtest.json` (Backtest page):

- **Recent:** the last 60 sessions of real 5-minute NIFTY and SENSEX bars. The first two-thirds tune the rules, the last third is the hold-out test.
- **Long:** about ten years of NIFTY bars, built once from a public 1-minute archive (`tools/fetch_long_history.py`). Results are shown per year.
- **Option premiums are modelled** with Black-Scholes, using India VIX as the implied volatility. There is no free history of option prices.
- **Costs:** ₹20 brokerage per order, STT 0.15% of the sell premium, exchange and SEBI fees, stamp duty, 18% GST, and 0.5% slippage each side.
- **Measures:** made money, average return on premium, average best and worst point while held, Win : loss, break-even success rate, profit factor, net ₹ per lot and drawdown.

## Setup

1. **Pages:** Settings → Pages → Build and deployment → Source: *Deploy from a branch* → Branch `main`, folder `/docs` → Save.
2. **Actions write access:** Settings → Actions → General → Workflow permissions → *Read and write permissions* → Save.
3. **Schedule:** nothing to do. `session.yml` starts at 09:00 IST, and backup start times every 30 minutes cover late or skipped GitHub timers. `apps_script/ScannerKicker.gs` is an optional extra backup.
4. **Telegram alerts (optional):** create a bot with @BotFather, then add the repository secrets `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`.
5. **On your own computer (optional):** run `pip install -r requirements.txt`, then `python run.py live` and `python run.py serve`, and open http://localhost:8000.

## Commands

```
python run.py scan          one live scan
python run.py live          scan after every 5-minute bar until 15:32 IST (--publish commits each scan)
python run.py daily         after-close job
python run.py history       60 days of 5-minute bars
python run.py backtest      backtest → docs/data/backtest.json
python run.py research      run research/variants.yaml → research/results.json
python tools/explore.py recent|long [variants.yaml]   quick comparison table
```

## Limits

- Premiums in the backtest are modelled, not traded prices; expiry-day prices differ most.
- A call can reach the dashboard a few minutes after its bar closed. Check the live premium before acting.
- The BSE option chain is not reachable from GitHub's servers, so SENSEX premiums are model estimates.
- Personal research tool, not investment advice.
