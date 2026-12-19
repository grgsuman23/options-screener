"""Build a 1-minute panel of real option prices for research (runs on the GitHub runner).

For every trading day: the nearest expiry only, strikes within 11 strike steps beyond that day's index range,
1-minute OHLC from thetrademarkk/india-index-options-1m (CC BY-NC 4.0, personal research).
Used by tools/research_1min.py to manage trades (stops, targets, trails, exits) minute by minute.

Output: build/options_{INDEX}_1m_{YEAR}.parquet, uploaded as release assets (tag data-options-v1), not committed.
Summary → research/option_panel_1m.txt
"""
from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
REPO = "thetrademarkk/india-index-options-1m"
STEP = {"NIFTY": 50, "SENSEX": 100}
PAD = 11
OUT = ROOT / "build"
LOG = ROOT / "research" / "option_panel_1m.txt"
lines = []


def say(*a):
    s = " ".join(str(x) for x in a)
    print(s, flush=True)
    lines.append(s)


def to_naive(ts):
    ts = pd.to_datetime(ts)
    if ts.dt.tz is not None:
        ts = ts.dt.tz_convert("Asia/Kolkata").dt.tz_localize(None)
    return ts


def build(index: str, files: list) -> None:
    from huggingface_hub import hf_hub_download
    spot = pd.read_csv(ROOT / "data" / "history" / f"{index}_5m_long.csv.gz", parse_dates=["ts"])
    spot = spot[spot["ts"] >= "2021-01-01"]
    rng = spot.groupby(spot["ts"].dt.date).agg(lo=("low", "min"), hi=("high", "max"))
    expiries = sorted(pd.to_datetime(Path(f).stem).date() for f in files if f.startswith(f"options/{index}/"))
    need: dict = {}
    for d in rng.index:
        later = [e for e in expiries if e >= d]
        if later:
            need.setdefault(later[0], set()).add(d)
    step = STEP[index]
    by_year: dict = {}
    say(f"\n== {index}: {len(need)} expiries")
    for k, (exp, days) in enumerate(sorted(need.items())):
        try:
            o = pd.read_parquet(hf_hub_download(REPO, f"options/{index}/{exp}.parquet", repo_type="dataset"),
                                columns=["timestamp", "open", "high", "low", "close", "strike", "option_type"])
        except Exception as e:  # noqa: BLE001
            say(f"  {exp}: {e!r}"[:200])
            continue
        o["ts"] = to_naive(o["timestamp"]).dt.floor("1min")
        o["date"] = o["ts"].dt.date
        o = o[o["date"].isin(days)]
        if o.empty:
            continue
        lo, hi = o["date"].map(rng["lo"]), o["date"].map(rng["hi"])
        o = o[(o["strike"] >= lo - PAD * step) & (o["strike"] <= hi + PAD * step)]
        t = o["ts"].dt.hour * 60 + o["ts"].dt.minute
        o = o[(t >= 555) & (t < 930)]
        o = (o.sort_values("ts").groupby(["ts", "strike", "option_type"], sort=False)
             .agg(o=("open", "first"), h=("high", "max"), l=("low", "min"), c=("close", "last")).reset_index())
        o = o.rename(columns={"option_type": "type"})
        o["strike"] = o["strike"].astype("int32")
        for c in "ohlc":
            o[c] = o[c].astype("float32")
        o["expiry"] = pd.Timestamp(exp)
        by_year.setdefault(exp.year, []).append(o)
        if k % 30 == 0:
            say(f"  {exp}: {len(o)} rows")
    OUT.mkdir(exist_ok=True)
    for y, parts in sorted(by_year.items()):
        df = pd.concat(parts, ignore_index=True)
        df["type"] = df["type"].astype("category")
        df = df.sort_values(["ts", "strike", "type"]).reset_index(drop=True)
        path = OUT / f"options_{index}_1m_{y}.parquet"
        df.to_parquet(path, compression="zstd", index=False)
        say(f"  saved {path.name}: {len(df):,} rows, {df['ts'].dt.date.nunique()} days, {path.stat().st_size / 1e6:.1f} MB")


def main():
    from huggingface_hub import HfApi
    files = HfApi().list_repo_files(REPO, repo_type="dataset")
    for idx in (sys.argv[1:] or ["NIFTY", "SENSEX"]):
        build(idx, files)
    LOG.parent.mkdir(exist_ok=True)
    LOG.write_text("\n".join(lines))


if __name__ == "__main__":
    main()
