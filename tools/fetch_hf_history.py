"""Add 2021–2026 index history from the Hugging Face dataset thetrademarkk/india-index-options-1m
(1-minute NIFTY, BANKNIFTY and SENSEX spot, plus per-expiry option files; licence CC BY-NC 4.0,
personal research only). Runs on the GitHub runner.

- Spot: resampled to 5-minute bars, checked against the official daily high/low (Yahoo),
  and merged with the older archive history (the newer source wins from its first day).
- Options: lists what is there and writes a sample, for the real-premium backtest.
Summary → research/hf_history.txt
"""
from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from fetch_long_history import OUT, yahoo_daily  # noqa: E402

REPO = "thetrademarkk/india-index-options-1m"
YAHOO = {"NIFTY": "^NSEI", "BANKNIFTY": "^NSEBANK", "SENSEX": "^BSESN"}
LOG = Path(__file__).resolve().parent.parent / "research" / "hf_history.txt"
lines: list[str] = []


def say(*a):
    s = " ".join(str(x) for x in a)
    print(s, flush=True)
    lines.append(s)


def to_5m(df: pd.DataFrame, ysym: str) -> pd.DataFrame:
    ts = pd.to_datetime(df["timestamp"])
    if ts.dt.tz is not None:
        ts = ts.dt.tz_convert("Asia/Kolkata").dt.tz_localize(None)
    m = pd.DataFrame({"ts": ts, "open": df["open"].astype(float), "high": df["high"].astype(float),
                      "low": df["low"].astype(float), "close": df["close"].astype(float)}).dropna()
    m = m[(m["ts"].dt.weekday < 5) & (m["ts"].dt.time >= pd.Timestamp("09:15").time())]
    first = m.groupby(m["ts"].dt.date)["ts"].transform("min").dt.strftime("%H:%M")
    say("  first stamp of day:", m.groupby(m["ts"].dt.date)["ts"].min().dt.strftime("%H:%M").value_counts().head(3).to_dict())
    m.loc[first == "09:16", "ts"] = m.loc[first == "09:16", "ts"] - pd.Timedelta(minutes=1)
    m = m[m["ts"].dt.time < pd.Timestamp("15:30").time()].sort_values("ts").drop_duplicates("ts")
    y = yahoo_daily(ysym)
    m["d"] = m["ts"].dt.normalize()
    m = m.merge(y.rename(columns={"open": "yo", "high": "yh", "low": "yl", "close": "yc"}), left_on="d", right_on="date", how="inner")
    ok = (m["low"] >= m["yl"] * 0.997) & (m["high"] <= m["yh"] * 1.003)
    say(f"  minutes inside the official daily range: {ok.mean():.2%} of {len(m)}")
    m = m[ok]
    m["b"] = m["ts"].dt.floor("5min")
    five = m.groupby("b").agg(open=("open", "first"), high=("high", "max"), low=("low", "min"), close=("close", "last"),
                               n=("close", "size"), yc=("yc", "last")).reset_index().rename(columns={"b": "ts"})
    five = five[five["n"] >= 2]
    day = five.groupby(five["ts"].dt.date).agg(n=("close", "size"), last=("close", "last"), yc=("yc", "last"))
    good = day[(day["n"] >= 60) & ((day["last"] / day["yc"] - 1).abs() <= 0.005)].index
    say(f"  days kept: {len(good)} of {len(day)}")
    five = five[five["ts"].dt.date.isin(good)].drop(columns=["n", "yc"])
    for c in ("open", "high", "low", "close"):
        five[c] = five[c].round(2)
    return five


def main():
    from huggingface_hub import HfApi, hf_hub_download
    LOG.parent.mkdir(exist_ok=True)
    files = HfApi().list_repo_files(REPO, repo_type="dataset")
    idx_files = [f for f in files if f.startswith("index/")]
    opt_files = [f for f in files if f.startswith("options/")]
    say(f"{len(files)} files; index files {idx_files}")
    for sym in YAHOO:
        of = sorted(f for f in opt_files if f.startswith(f"options/{sym}/"))
        say(f"options/{sym}: {len(of)} expiry files" + (f", {of[0]} … {of[-1]}" if of else ""))

    for sym, ysym in YAHOO.items():
        f = f"index/{sym}.parquet"
        if f not in idx_files:
            say(f"{sym}: no spot file")
            continue
        say(f"\n== {sym}")
        df = pd.read_parquet(hf_hub_download(REPO, f, repo_type="dataset"))
        say(f"  raw rows {len(df)}, columns {list(df.columns)}, {df['timestamp'].min()} → {df['timestamp'].max()}")
        five = to_5m(df, ysym)
        say(f"  5-minute bars {len(five)}, sessions {five['ts'].dt.date.nunique()}, {five['ts'].iloc[0]} → {five['ts'].iloc[-1]}")
        out = OUT / f"{sym}_5m_long.csv.gz"
        if out.exists():
            old = pd.read_csv(out, parse_dates=["ts"])
            start = five["ts"].iloc[0].normalize()
            merged = pd.concat([old[old["ts"] < start], five], ignore_index=True)
            say(f"  merged with older history: {old['ts'].iloc[0]} → {old['ts'].iloc[-1]} kept before {start.date()}")
        else:
            merged = five
        merged = merged.sort_values("ts").drop_duplicates("ts")
        merged.to_csv(out, index=False, compression="gzip")
        say(f"  saved {out.name}: {len(merged)} bars, {merged['ts'].dt.date.nunique()} sessions, "
            f"{merged['ts'].iloc[0].date()} → {merged['ts'].iloc[-1].date()}")
        say("  sessions per year:", merged.groupby(merged["ts"].dt.year)["ts"].apply(lambda s: s.dt.date.nunique()).to_dict())

        of = sorted(x for x in opt_files if x.startswith(f"options/{sym}/"))
        if of:
            sample = of[len(of) // 2]
            o = pd.read_parquet(hf_hub_download(REPO, sample, repo_type="dataset"))
            say(f"  options sample {sample}: rows {len(o)}, columns {list(o.columns)}, strikes {o['strike'].nunique()}, "
                f"days {pd.to_datetime(o['timestamp']).dt.date.nunique()}")
            say("  sample rows:", o.head(3).to_dict("records"))
    (OUT / "hf_spot.done").write_text("ok")
    LOG.write_text("\n".join(lines))


if __name__ == "__main__":
    main()
