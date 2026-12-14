"""Build a compact panel of real option prices for research (runs on the GitHub runner).

For every trading day, the nearest weekly expiry (and the next one on expiry day), every strike
within 12 strike steps beyond that day's index range: 5-minute OHLC, volume and open interest
from the 1-minute files of thetrademarkk/india-index-options-1m (CC BY-NC 4.0, personal research).

Output: build/options_{INDEX}_5m.parquet, uploaded as a GitHub release asset (data-options-v1),
not committed. Summary → research/option_panel.txt
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
REPO = "thetrademarkk/india-index-options-1m"
STEP = {"NIFTY": 50, "SENSEX": 100, "BANKNIFTY": 100}
PAD = 12
OUT = ROOT / "build"
LOG = ROOT / "research" / "option_panel.txt"
lines = []


def say(*a):
    s = " ".join(str(x) for x in a)
    print(s, flush=True)
    lines.append(s)


def to_naive(ts: pd.Series) -> pd.Series:
    ts = pd.to_datetime(ts)
    if ts.dt.tz is not None:
        ts = ts.dt.tz_convert("Asia/Kolkata").dt.tz_localize(None)
    return ts


def build(index: str, files: list) -> None:
    from huggingface_hub import hf_hub_download
    spot = pd.read_csv(ROOT / "data" / "history" / f"{index}_5m_long.csv.gz", parse_dates=["ts"])
    spot = spot[spot["ts"] >= "2021-01-01"]
    rng = spot.groupby(spot["ts"].dt.date).agg(lo=("low", "min"), hi=("high", "max"))
    exp_files = sorted(f for f in files if f.startswith(f"options/{index}/"))
    expiries = sorted(pd.to_datetime(Path(f).stem).date() for f in exp_files)
    say(f"\n== {index}: {len(expiries)} expiry files, {expiries[0]} → {expiries[-1]}")
    # which expiries each day needs: nearest, plus the next one on expiry day
    need: dict = {}
    for d in rng.index:
        later = [e for e in expiries if e >= d]
        if not later:
            continue
        need.setdefault(later[0], set()).add(d)
        if later[0] == d and len(later) > 1:
            need.setdefault(later[1], set()).add(d)
    step = STEP[index]
    parts, rows = [], 0
    for k, (exp, days) in enumerate(sorted(need.items())):
        f = f"options/{index}/{exp}.parquet"
        try:
            o = pd.read_parquet(hf_hub_download(REPO, f, repo_type="dataset"),
                                columns=["timestamp", "open", "high", "low", "close", "volume", "open_interest", "strike", "option_type"])
        except Exception as e:  # noqa: BLE001
            say(f"  {exp}: {e!r}"[:200])
            continue
        o["ts"] = to_naive(o["timestamp"])
        o["date"] = o["ts"].dt.date
        o = o[o["date"].isin(days)]
        if o.empty:
            continue
        lo = o["date"].map(rng["lo"])
        hi = o["date"].map(rng["hi"])
        o = o[(o["strike"] >= lo - PAD * step) & (o["strike"] <= hi + PAD * step)]
        o = o[(o["ts"].dt.time >= pd.Timestamp("09:15").time()) & (o["ts"].dt.time < pd.Timestamp("15:30").time())]
        o["b"] = o["ts"].dt.floor("5min")
        g = o.sort_values("ts").groupby(["b", "strike", "option_type"], sort=False)
        p = g.agg(o=("open", "first"), h=("high", "max"), l=("low", "min"), c=("close", "last"),
                  v=("volume", "sum"), oi=("open_interest", "last")).reset_index()
        p["expiry"] = pd.Timestamp(exp)
        parts.append(p)
        rows += len(p)
        if k % 25 == 0:
            say(f"  {exp}: {len(p)} rows (total {rows})")
    df = pd.concat(parts, ignore_index=True).rename(columns={"b": "ts", "option_type": "type"})
    df["strike"] = df["strike"].astype("int32")
    df["type"] = df["type"].astype("category")
    for c in ("o", "h", "l", "c"):
        df[c] = df[c].astype("float32")
    df["v"] = df["v"].fillna(0).astype("int64")
    df["oi"] = df["oi"].fillna(0).astype("int64")
    df = df.sort_values(["ts", "expiry", "strike", "type"]).reset_index(drop=True)
    OUT.mkdir(exist_ok=True)
    path = OUT / f"options_{index}_5m.parquet"
    df.to_parquet(path, compression="zstd", index=False)
    say(f"  saved {path.name}: {len(df)} rows, {df['ts'].dt.date.nunique()} days, "
        f"{df['ts'].min()} → {df['ts'].max()}, {path.stat().st_size / 1e6:.1f} MB")


def main():
    from huggingface_hub import HfApi
    files = HfApi().list_repo_files(REPO, repo_type="dataset")
    for idx in (sys.argv[1:] or ["NIFTY", "SENSEX"]):
        build(idx, files)
    LOG.parent.mkdir(exist_ok=True)
    LOG.write_text("\n".join(lines))


if __name__ == "__main__":
    main()
