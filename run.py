"""NIFTY / SENSEX intraday options scanner.

  python run.py scan                 one live scan (bars, option chain, calls, journal, dashboard data)
  python run.py live                 keep scanning just after every 5-minute bar close until 15:32 IST
  python run.py daily                after the close: 60 days of bars, settle the journal, backtest
  python run.py history              download the last 60 days of 5-minute bars
  python run.py backtest             backtest on stored bars → docs/data/backtest.json
  python run.py research [file]      run setting variants → research/results.json
  python run.py serve                open the dashboard at http://localhost:8000
  python run.py demo                 synthetic data, for testing without internet
  python run.py alert-test           send a test Telegram message
"""
from __future__ import annotations

import argparse
import sys
import time

import yaml

from scanner.config import ROOT, load_settings, log, now_ist, write_json


def _publish():
    """Commit and push the scan output (used by the all-day GitHub Actions session)."""
    import subprocess
    run_ = lambda *c: subprocess.run(list(c), capture_output=True, text=True)
    run_("git", "add", "data", "docs/data")
    if run_("git", "diff", "--cached", "--quiet").returncode == 0:
        return
    run_("git", "commit", "-m", f"Scan {now_ist():%H:%M} IST")
    for _ in range(3):
        if run_("git", "pull", "--rebase", "-X", "theirs", "--autostash").returncode != 0:
            run_("git", "rebase", "--abort")
        if run_("git", "push").returncode == 0:
            return
        time.sleep(5)
    log("push failed")


def _dispatch(workflow: str) -> None:
    """Start another workflow run (GitHub allows this from a workflow with its own token)."""
    import os
    import requests
    tok, repo = os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_REPOSITORY")
    if not tok or not repo:
        return
    r = requests.post(f"https://api.github.com/repos/{repo}/actions/workflows/{workflow}/dispatches",
                      headers={"Authorization": f"Bearer {tok}", "Accept": "application/vnd.github+json"},
                      json={"ref": "main"}, timeout=20)
    log(f"dispatch {workflow}: HTTP {r.status_code}")


def live(cfg, a):
    """Scan just after every 5-minute bar closes, from the open until 15:32 IST.

    --every N scans every N seconds instead of at bar closes."""
    import datetime as dt
    from scanner.pipeline import market_state, scan
    start = time.time()
    lag = 40                      # seconds after the bar close, so the data source has the bar
    while True:
        now = now_ist()
        if a.max_minutes and time.time() - start > a.max_minutes * 60:
            log("time limit reached: handing over to the next session run")
            if a.publish and not a.force:
                _dispatch("session.yml")          # the next run continues the day
            break
        if a.force and a.max_minutes and time.time() - start > 1 and getattr(a, "_done", False):
            break
        if (now.weekday() >= 5 or now.time() > dt.time(15, 32)) and not a.force:
            log("market closed for the day")
            if a.publish and now.weekday() < 5 and getattr(a, "_done", False):
                _dispatch("daily.yml")            # after-close job straight away
            break
        if market_state(now, cfg) == "open" or a.force:
            try:
                scan(cfg)
                if a.publish:
                    _publish()
                a._done = True
            except Exception as e:  # noqa: BLE001
                log(f"scan failed: {e}")
        now = now_ist()
        if a.every:
            wait = max(15, a.every)
        else:
            nxt = now.replace(second=0, microsecond=0) + dt.timedelta(minutes=5 - now.minute % 5)
            if now.time() < dt.time(9, 15):
                nxt = now.replace(hour=9, minute=20, second=0, microsecond=0)
            wait = max(5, (nxt - now).total_seconds() + lag)
            _b1_until(cfg, a, now + dt.timedelta(seconds=wait))   # paper B1 checks once a minute meanwhile
            wait = max(1, (now + dt.timedelta(seconds=wait) - now_ist()).total_seconds())
        time.sleep(wait)


def _b1_until(cfg, a, until):
    """B1 paper signal (expiry-day momentum, NIFTY): check once a minute until the next scan is due."""
    import datetime as dt
    try:
        from scanner import b1
        from scanner.alerts import telegram
        from scanner.config import lot_size
        from scanner.data import fetch_chain
        from scanner.expiry import contract_expiry
        if not (cfg.get("b1") or {}).get("enabled"):
            return
        ic = cfg["indices"]["NIFTY"]
        hol = {dt.date.fromisoformat(str(h)) for h in (cfg.get("holidays") or [])}
        while True:
            now = now_ist()
            exp = contract_expiry(ic, now.date(), None, hol)
            if now >= until or exp != now.date() or now.time() > dt.time(15, 16):
                return
            if now.time() < dt.time(9, 19):      # wait for the B1 window (09:20 reference) instead of sleeping past it
                start = now.replace(hour=9, minute=19, second=30, microsecond=0)
                time.sleep(max(1, (min(start, until) - now).total_seconds()))
                continue
            chain = fetch_chain("NIFTY", exp, ic)
            alerts, changed = b1.tick(cfg, now, chain, lot_size(cfg, "NIFTY", exp), int(ic["strike_step"]))
            if alerts and cfg.get("alerts", {}).get("telegram"):
                telegram(alerts, cfg)
            if changed and a.publish:
                _publish()
            nxt = now.replace(second=8, microsecond=0) + dt.timedelta(minutes=1)
            if nxt >= until:
                return
            time.sleep(max(1, (nxt - now_ist()).total_seconds()))
    except Exception as e:  # noqa: BLE001
        log(f"b1 check failed: {e!r}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["scan", "live", "daily", "history", "backtest", "research", "serve", "demo", "alert-test"])
    ap.add_argument("arg", nargs="?")
    ap.add_argument("--every", type=int, default=0, help="live: scan every N seconds instead of at each bar close")
    ap.add_argument("--force", action="store_true", help="scan even when the market is closed")
    ap.add_argument("--publish", action="store_true", help="live: commit and push docs/data after every scan (GitHub Actions)")
    ap.add_argument("--max-minutes", type=int, default=0, help="live: stop after this many minutes (0 = until the close)")
    a = ap.parse_args(argv)
    cfg = load_settings()

    if a.cmd == "scan":
        from scanner.pipeline import market_state, scan
        st = market_state(now_ist(), cfg)
        if st != "open" and not a.force:
            log(f"market {st}: nothing to do (use --force)")
            return
        scan(cfg)
    elif a.cmd == "live":
        live(cfg, a)
    elif a.cmd == "daily":
        from scanner.pipeline import daily
        daily(cfg)
    elif a.cmd == "history":
        from scanner.pipeline import refresh_bars
        refresh_bars(cfg, now_ist(), "60d")
    elif a.cmd == "backtest":
        from scanner import backtest
        backtest.write(cfg)
    elif a.cmd == "research":
        from scanner import backtest
        path = ROOT / (a.arg or "research/variants.yaml")
        variants = yaml.safe_load(open(path, encoding="utf-8"))
        res = backtest.research(cfg, variants)
        write_json(ROOT / "research" / "results.json", res)
    elif a.cmd == "serve":
        import http.server
        import functools
        h = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(ROOT / "docs"))
        print("Dashboard: http://localhost:8000")
        http.server.ThreadingHTTPServer(("", 8000), h).serve_forever()
    elif a.cmd == "alert-test":
        import os
        import requests
        tok, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
        if not tok or not chat:
            sys.exit("TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID secret is missing")
        r = requests.post(f"https://api.telegram.org/bot{tok}/sendMessage", timeout=15, json={
            "chat_id": chat, "parse_mode": "HTML",
            "text": "✅ <b>Options Screener</b>: Telegram alerts are working.\nYou'll get a message for each new call and when it closes."})
        print(r.status_code, r.text[:300])
        if r.status_code != 200:
            sys.exit(1)
    elif a.cmd == "demo":
        from tools.make_demo_data import main as demo
        demo()


if __name__ == "__main__":
    sys.exit(main())
