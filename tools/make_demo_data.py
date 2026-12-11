"""Synthetic 5-minute bars + option chain, to test the pipeline without internet.

Writes to a temporary data folder unless DEMO_INTO_REPO=1, so real data is never overwritten.
"""
from __future__ import annotations

import datetime as dt
import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def synth(start: float, days: int, seed: int, vol_day=0.009) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    rows, px = [], start
    d = dt.date(2026, 9, 14)
    n = 0
    while n < days:
        d += dt.timedelta(days=1)
        if d.weekday() >= 5:
            continue
        n += 1
        px *= 1 + rng.normal(0, 0.004)                     # overnight gap
        drift = rng.normal(0, 0.004) / 75                    # trend of the day
        t = dt.datetime.combine(d, dt.time(9, 15))
        for k in range(75):
            sig = vol_day / np.sqrt(75) * (1.8 if k < 6 else 1.0)
            r = drift + rng.normal(0, sig)
            o = px
            c = px * (1 + r)
            h = max(o, c) * (1 + abs(rng.normal(0, sig / 2)))
            l = min(o, c) * (1 - abs(rng.normal(0, sig / 2)))
            rows.append((t, o, h, l, c))
            px = c
            t += dt.timedelta(minutes=5)
    return pd.DataFrame(rows, columns=["ts", "open", "high", "low", "close"])


def main():
    from scanner import config
    if os.environ.get("DEMO_INTO_REPO") != "1":
        tmp = Path(os.environ.get("DEMO_DIR", "/tmp/nos-demo"))
        config.DATA = tmp / "data"
        config.BARS = config.DATA / "bars"
    from scanner import data as dmod, pipeline
    dmod.BARS = config.BARS
    pipeline.JOURNAL = config.DATA / "journal.json"
    pipeline.CHAIN_LOG = config.DATA / "chain_log.csv"
    config.BARS.mkdir(parents=True, exist_ok=True)
    for f in config.BARS.glob("*.csv"):
        f.unlink()
    cfg = config.load_settings()
    nifty = synth(25900, 45, 1)
    sensex = nifty.copy()
    for c in ("open", "high", "low", "close"):
        sensex[c] = nifty[c] * 3.28 * (1 + np.random.default_rng(2).normal(0, 0.0004, len(nifty)))
    vix = nifty[["ts"]].copy()
    v = 13 + np.cumsum(np.random.default_rng(3).normal(0, 0.05, len(vix)))
    vix["open"] = vix["high"] = vix["low"] = vix["close"] = np.clip(v, 9, 25)
    for name, df in (("NIFTY", nifty), ("SENSEX", sensex), ("VIX", vix)):
        dmod.merge_store(name, df)
    last_day = nifty["ts"].dt.date.iloc[-1]
    os.environ["SCANNER_NOW"] = f"{last_day} 13:42"

    def fake_chain(spot, step, expiry):
        atm = round(spot / step) * step
        rows = []
        rng = np.random.default_rng(7)
        for k in range(-15, 16):
            s = atm + k * step
            rows.append({"strike": s, "ce_oi": float(rng.integers(2e4, 2e5)), "ce_chg_oi": float(rng.integers(-3e4, 5e4)),
                         "ce_ltp": max(0.5, spot - s) + 60 * np.exp(-abs(k) / 4), "ce_iv": 12.5,
                         "pe_oi": float(rng.integers(2e4, 2e5)), "pe_chg_oi": float(rng.integers(-3e4, 5e4)),
                         "pe_ltp": max(0.5, s - spot) + 60 * np.exp(-abs(k) / 4), "pe_iv": 13.1, "ce_vol": 0, "pe_vol": 0})
        return {"spot": spot, "expiry": str(expiry), "rows": rows, "source": "demo"}

    from scanner.expiry import contract_expiry
    chains = {}
    cfg["indices"] = {k: v for k, v in cfg["indices"].items() if k in ("NIFTY", "SENSEX")}
    for idx, src in (("NIFTY", nifty), ("SENSEX", sensex)):
        ic = cfg["indices"][idx]
        spot = float(src[src["ts"] <= pd.Timestamp(os.environ["SCANNER_NOW"])]["close"].iloc[-1])
        chains[idx] = fake_chain(spot, ic["strike_step"], contract_expiry(ic, last_day))
    # replay a few scans through the day so the journal fills like a live day
    for hhmm in ("10:02", "11:07", "12:31", "13:42"):
        os.environ["SCANNER_NOW"] = f"{last_day} {hhmm}"
        snap = pipeline.scan(cfg, fetch=False, chains=chains)
    snap["demo"] = True
    config.write_json(config.DOCS_DATA / "latest.json", snap)
    from scanner import backtest
    rep = backtest.full_report(cfg)
    rep["demo"] = True
    config.write_json(config.DOCS_DATA / "backtest.json", rep)
    print("demo:", rep["overall"])


if __name__ == "__main__":
    main()
