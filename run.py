"""NIFTY / SENSEX intraday options scanner.

  python run.py scan                 one live scan (bars, option chain, calls, journal, dashboard data)
  python run.py live --every 60      keep scanning every N seconds while the market is open (run on your PC)
  python run.py daily                after the close: 60 days of bars, settle the journal, backtest
  python run.py history              download the last 60 days of 5-minute bars
  python run.py backtest             backtest on stored bars → docs/data/backtest.json
  python run.py research [file]      run setting variants → research/results.json
  python run.py serve                open the dashboard at http://localhost:8000
  python run.py demo                 synthetic data, for testing without internet
"""
from __future__ import annotations

import argparse
import sys
import time

import yaml

from scanner.config import ROOT, load_settings, log, now_ist, write_json


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["scan", "live", "daily", "history", "backtest", "research", "serve", "demo"])
    ap.add_argument("arg", nargs="?")
    ap.add_argument("--every", type=int, default=60)
    ap.add_argument("--force", action="store_true", help="scan even when the market is closed")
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
        from scanner.pipeline import market_state, scan
        while True:
            st = market_state(now_ist(), cfg)
            if st == "open" or a.force:
                try:
                    scan(cfg)
                except Exception as e:  # noqa: BLE001
                    log(f"scan failed: {e}")
            elif st == "closed" and now_ist().hour >= 15:
                log("market closed for the day")
                break
            time.sleep(max(15, a.every))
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
    elif a.cmd == "demo":
        from tools.make_demo_data import main as demo
        demo()


if __name__ == "__main__":
    sys.exit(main())
