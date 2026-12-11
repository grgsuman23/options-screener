"""Build a long NIFTY 5-minute history for robustness tests (runs on the GitHub runner).

Source: the public 1-minute NIFTY spot archive github.com/aeron7/nifty-banknifty-intraday-data
(organised by year / month / day), resampled to 5-minute bars, plus daily India VIX
from Yahoo. Output: data/history/NIFTY_5m_long.csv.gz and data/history/VIX_daily.csv.
A summary goes to research/long_history.txt.
"""
from __future__ import annotations

import io
import re
import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import requests

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "history"
LOG = ROOT / "research" / "long_history.txt"
SRC = Path("/tmp/nifty-1m")
lines = []


def say(*a):
    s = " ".join(str(x) for x in a)
    print(s)
    lines.append(s)


def parse(path: Path) -> pd.DataFrame | None:
    try:
        raw = pd.read_csv(path, header=None, dtype=str, on_bad_lines="skip")
    except Exception:  # noqa: BLE001
        return None
    if raw.empty:
        return None
    first = raw.iloc[0].tolist()
    if any(re.search(r"[A-Za-z]", str(v)) and str(v).lower() in ("date", "time", "open", "<date>", "<time>") for v in first):
        raw = raw.iloc[1:]
    dcol = tcol = None
    for c in raw.columns:
        v = str(raw[c].iloc[0]).strip()
        if dcol is None and re.fullmatch(r"\d{8}|\d{4}-\d{2}-\d{2}|\d{2}[-/]\d{2}[-/]\d{4}", v):
            dcol = c
        elif tcol is None and re.fullmatch(r"\d{1,2}:\d{2}(:\d{2})?", v):
            tcol = c
    if dcol is None or tcol is None:
        return None
    nums = [c for c in raw.columns if c not in (dcol, tcol) and pd.to_numeric(raw[c], errors="coerce").notna().mean() > 0.95]
    if len(nums) < 4:
        return None
    o, h, l, c = nums[:4]
    tick = next((c_ for c_ in raw.columns if c_ not in (dcol, tcol) and c_ not in nums), None)
    ds = raw[dcol].str.strip()
    fmt = "%Y%m%d" if re.fullmatch(r"\d{8}", ds.iloc[0]) else None
    ts = pd.to_datetime(ds + " " + raw[tcol].str.strip(), format=(fmt + " %H:%M" if fmt else None), errors="coerce") \
        if fmt and len(raw[tcol].iloc[0].strip()) <= 5 else pd.to_datetime(ds + " " + raw[tcol].str.strip(), errors="coerce", dayfirst=not fmt)
    df = pd.DataFrame({"ts": ts, "open": pd.to_numeric(raw[o], errors="coerce"), "high": pd.to_numeric(raw[h], errors="coerce"),
                       "low": pd.to_numeric(raw[l], errors="coerce"), "close": pd.to_numeric(raw[c], errors="coerce")}).dropna()
    df["sym"] = (raw[tick].str.strip().str.upper() if tick is not None else path.stem.upper()).reindex(df.index) \
        if tick is not None else path.stem.upper()
    df["file"] = path.name
    return df


def yahoo_daily(sym: str) -> pd.DataFrame:
    r = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{requests.utils.quote(sym)}",
                     params={"interval": "1d", "period1": 1167609600, "period2": int(pd.Timestamp.utcnow().timestamp())},
                     headers={"User-Agent": "Mozilla/5.0"}, timeout=30)
    res = r.json()["chart"]["result"][0]
    q = res["indicators"]["quote"][0]
    d = pd.DataFrame({"date": pd.to_datetime(res["timestamp"], unit="s", utc=True).tz_convert("Asia/Kolkata").tz_localize(None).normalize(),
                      "open": q["open"], "high": q["high"], "low": q["low"], "close": q["close"]}).dropna()
    return d.drop_duplicates("date")


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    LOG.parent.mkdir(exist_ok=True)
    if not SRC.exists():
        subprocess.run(["git", "clone", "--depth", "1", "https://github.com/aeron7/nifty-banknifty-intraday-data.git", str(SRC)], check=True)
    # spot index files only: no Bank Nifty, no futures (NIFTY_F1 …)
    files = sorted(p for p in SRC.rglob("*") if p.is_file() and re.search(r"nifty", p.name, re.I)
                   and not re.search(r"bank|_f\d|fut", p.name, re.I))
    say(f"{len(files)} NIFTY files; first {[str(p.relative_to(SRC)) for p in files[:3]]}; last {[str(p.relative_to(SRC)) for p in files[-3:]]}")
    if files:
        say("sample lines:", files[0].read_text(errors="ignore").splitlines()[:3])
    frames, bad = [], 0
    for p in files:
        d = parse(p)
        if d is None or d.empty:
            bad += 1
            continue
        frames.append(d)
    say(f"parsed {len(frames)} files, skipped {bad}")
    if not frames:
        LOG.write_text("\n".join(lines))
        sys.exit(1)
    m = pd.concat(frames)
    m = m[(m["ts"] >= "2010-01-04") & (m["ts"].dt.weekday < 5)]          # 09:15 open since Jan 2010
    m = m[(m[["open", "high", "low", "close"]] > 100).all(axis=1)]
    # Validate every minute against NIFTY's official daily range (Yahoo ^NSEI): the archive mixes in
    # other indices' files and stray prints. A minute must sit inside that day's high-low (0.3% slack).
    y = yahoo_daily("^NSEI")
    m["d"] = m["ts"].dt.normalize()
    m = m.merge(y.rename(columns={"open": "yo", "high": "yh", "low": "yl", "close": "yc"}), left_on="d", right_on="date", how="inner")
    ok = (m["low"] >= m["yl"] * 0.997) & (m["high"] <= m["yh"] * 1.003)
    say(f"minutes inside the official daily range: {ok.mean():.1%} of {len(m)}")
    # keep only symbols that are NIFTY itself: nearly all their minutes sit inside NIFTY's daily range
    m["ok"] = ok
    by_sym = m.groupby("sym")["ok"].agg(["mean", "size"]).sort_values("size", ascending=False)
    say("symbols (share inside range, minutes):", by_sym.head(15).round(3).to_dict("index"))
    keep = by_sym[(by_sym["mean"] > 0.97) & (by_sym["size"] > 20000)].index.tolist()
    if not keep:
        keep = by_sym.index[:1].tolist()
    say("symbols kept:", keep)
    m = m[m["sym"].isin(keep) & m["ok"]][["ts", "open", "high", "low", "close", "yc"]]
    m = m.drop_duplicates("ts").sort_values("ts")
    m = m[m["ts"].dt.time >= pd.Timestamp("09:15").time()]               # drop pre-open prints
    # label convention per day: a day whose first minute is 09:16 is stamped at the minute's end
    first = m.groupby(m["ts"].dt.date)["ts"].transform("min").dt.strftime("%H:%M")
    say("first stamp of day:", m.groupby(m["ts"].dt.date)["ts"].min().dt.strftime("%H:%M").value_counts().head(4).to_dict())
    m.loc[first == "09:16", "ts"] = m.loc[first == "09:16", "ts"] - pd.Timedelta(minutes=1)
    m = m[(m["ts"].dt.time >= pd.Timestamp("09:15").time()) & (m["ts"].dt.time < pd.Timestamp("15:30").time())]
    m["b"] = m["ts"].dt.floor("5min")
    five = m.groupby("b").agg(open=("open", "first"), high=("high", "max"), low=("low", "min"), close=("close", "last"),
                               n=("close", "size"), yc=("yc", "last"))
    five = five[five["n"] >= 2].reset_index().rename(columns={"b": "ts"})
    day = five.groupby(five["ts"].dt.date).agg(n=("close", "size"), last=("close", "last"), yc=("yc", "last"))
    # keep complete days whose last 5-minute close is within 0.5% of the official close
    good = day[(day["n"] >= 60) & ((day["last"] / day["yc"] - 1).abs() <= 0.005)].index
    say(f"days kept: {len(good)} of {len(day)}")
    five = five[five["ts"].dt.date.isin(good)].drop(columns=["n", "yc"])
    for c in ("open", "high", "low", "close"):
        five[c] = five[c].round(2)
    five.to_csv(OUT / "NIFTY_5m_long.csv.gz", index=False, compression="gzip")
    say(f"5-minute bars: {len(five)}, sessions {five['ts'].dt.date.nunique()}, {five['ts'].iloc[0]} → {five['ts'].iloc[-1]}")
    say("sessions per year:", five.groupby(five["ts"].dt.year)["ts"].apply(lambda s: s.dt.date.nunique()).to_dict())

    r = requests.get("https://query1.finance.yahoo.com/v8/finance/chart/%5EINDIAVIX",
                     params={"interval": "1d", "period1": 1199145600, "period2": int(pd.Timestamp.utcnow().timestamp())}, headers={"User-Agent": "Mozilla/5.0"}, timeout=30)
    res = r.json()["chart"]["result"][0]
    v = pd.DataFrame({"date": pd.to_datetime(res["timestamp"], unit="s", utc=True).tz_convert("Asia/Kolkata").date,
                      "close": res["indicators"]["quote"][0]["close"]}).dropna()
    v.to_csv(OUT / "VIX_daily.csv", index=False)
    say(f"VIX daily: {len(v)} rows {v['date'].iloc[0]} → {v['date'].iloc[-1]}")
    LOG.write_text("\n".join(lines))


if __name__ == "__main__":
    main()
