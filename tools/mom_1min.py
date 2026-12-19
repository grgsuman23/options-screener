"""1-minute check of the expiry-day premium momentum buy (runs on the GitHub runner, where the 1-minute data is).

The same rule as tools/buy_research2.py (family "mom", expiry days only, first leg only), but simulated minute by minute:
  * ATM strike from the index at 09:20 (close of the 09:15 five-minute bar); reference = option close of the 09:19 minute.
  * From 09:20 to 14:29, the first leg whose minute high reaches ref × (1 + x) is bought at max(trigger, minute open).
  * Stop at entry × (1 − sl): checked on every later minute's low; exit at min(open, stop). Out at the 15:14 close.
  * Entry minute: "base" counts it stopped only if the minute closes below the stop; "pess" counts any touch of the stop.
All costs + 0.5% slippage per side (scanner.realbt.leg_cost). Source: thetrademarkk/india-index-options-1m (CC BY-NC 4.0).
Output: research/mom_1min.txt and research/mom_1min_trades.csv.gz
"""
from __future__ import annotations

import datetime as dt
import itertools
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from scanner import config  # noqa: E402
from scanner.realbt import leg_cost  # noqa: E402

REPO = "thetrademarkk/india-index-options-1m"
STEP = {"NIFTY": 50, "SENSEX": 100}
N = 375                      # minutes 09:15 … 15:29
REF, FIRST, LAST, EXIT = 4, 5, 314, 359  # 09:19, 09:20, 14:29, 15:14
SPLIT = "2024-01-01"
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


def day_arrays(index, exp, spot0):
    from huggingface_hub import hf_hub_download
    o = pd.read_parquet(hf_hub_download(REPO, f"options/{index}/{exp}.parquet", repo_type="dataset"),
                        columns=["timestamp", "open", "high", "low", "close", "strike", "option_type"])
    o["ts"] = to_naive(o["timestamp"])
    o = o[o["ts"].dt.date == exp]
    if o.empty:
        return None
    atm = round(spot0 / STEP[index]) * STEP[index]
    o = o[(o["strike"] >= atm - 3 * STEP[index]) & (o["strike"] <= atm + 3 * STEP[index])]
    o["mi"] = (o["ts"].dt.hour * 60 + o["ts"].dt.minute - 555).astype(int)
    o = o[(o["mi"] >= 0) & (o["mi"] < N)]
    strikes = sorted(o["strike"].unique())
    pos = {s: i for i, s in enumerate(strikes)}
    raw = {f: np.full((2, len(strikes), N), np.nan) for f in "ohlc"}
    ti = (o["option_type"].astype(str) == "PE").to_numpy().astype(int)
    si = o["strike"].map(pos).to_numpy()
    mi = o["mi"].to_numpy()
    for f, col in zip("ohlc", ("open", "high", "low", "close")):
        raw[f][ti, si, mi] = o[col].to_numpy()
    cff = pd.DataFrame(raw["c"].reshape(-1, N)).T.ffill().T.to_numpy().reshape(raw["c"].shape)
    return atm, {float(s): i for s, i in pos.items()}, raw, cff


def simulate(index, d, atm, pos, raw, cff, p, cfg):
    st = STEP[index]
    legs = []
    for t, side in ((0, "CE"), (1, "PE")):
        s = atm - p["itm"] * st if t == 0 else atm + p["itm"] * st
        k = pos.get(float(s))
        if k is None:
            continue
        ref = cff[t, k, REF]
        if ref != ref or ref < 5:
            continue
        legs.append((t, side, k, ref * (1 + p["x"])))
    if not legs:
        return []
    # first trigger decides the side
    first = None
    for j in range(FIRST, LAST + 1):
        hits = [(raw["h"][t, k, j] / trig, t, side, k, trig) for t, side, k, trig in legs
                if raw["h"][t, k, j] == raw["h"][t, k, j] and raw["h"][t, k, j] >= trig]
        if hits:
            first = max(hits)
            break
    if first is None:
        return []
    _, t, side, k, trig = first
    qty = config.lot_size(cfg, index, d)
    exch = cfg["indices"][index]["exchange"]
    out, j, n = [], FIRST, 0
    while j <= LAST and n <= p["re"]:
        h = raw["h"][t, k, j]
        if h == h and h >= trig:
            o = raw["o"][t, k, j]
            e = max(trig, o) if o == o else trig
            stop = e * (1 - p["sl"])
            c, lo = raw["c"][t, k, j], raw["l"][t, k, j]
            x, why, xj = None, "time", EXIT
            if (p["mode"] == "base" and c == c and c <= stop) or (p["mode"] == "pess" and lo == lo and lo <= stop):
                x, why, xj = stop, "stop", j
            else:
                for q in range(j + 1, EXIT + 1):
                    lq = raw["l"][t, k, q]
                    if lq == lq and lq <= stop:
                        oq = raw["o"][t, k, q]
                        x, why, xj = (min(oq, stop) if oq == oq else stop), "stop", q
                        break
            if x is None:
                x = cff[t, k, EXIT]
                if x != x:
                    x = e
            gross = (x - e) * qty
            cost = leg_cost(cfg, exch, e, x, qty)
            out.append({"date": str(d), "index": index, "side": side, "entry_min": j, "exit_min": xj, "prem": round(e, 2),
                        "exit": round(float(x), 2), "reason": why, "gross": round(gross, 1), "cost": round(cost, 1),
                        "net": round(gross - cost, 1), "margin": round(e * qty, 1)})
            n += 1
            if why != "stop":
                break
            j = xj + 1
            continue
        j += 1
    return out


def pf(x):
    w, l = x.net[x.net > 0].sum(), -x.net[x.net < 0].sum()
    return round(w / l, 2) if l else None


def main():
    from huggingface_hub import HfApi
    cfg = config.load_settings()
    files = set(HfApi().list_repo_files(REPO, repo_type="dataset"))
    grid = [dict(x=x, sl=sl, re=re, itm=itm, mode=mode) for x, sl, re, itm, mode in
            itertools.product([0.1, 0.15, 0.2, 0.3], [0.15, 0.2, 0.25, 0.35], [0, 1], [0, 1], ["base", "pess"])]
    rows = []
    for index in ("NIFTY", "SENSEX"):
        spot = pd.read_csv(ROOT / "data" / "history" / f"{index}_5m_long.csv.gz", parse_dates=["ts"])
        spot = spot[spot["ts"] >= "2021-05-01"]
        b915 = spot[spot["ts"].dt.time == dt.time(9, 15)]
        s920 = dict(zip(b915["ts"].dt.date, b915["close"]))
        exps = sorted(pd.to_datetime(Path(f).stem).date() for f in files if f.startswith(f"options/{index}/"))
        exps = [e for e in exps if e in s920]
        say(f"== {index}: {len(exps)} expiry days with data, {exps[0]} → {exps[-1]}")
        for i, e in enumerate(exps):
            try:
                a = day_arrays(index, e, s920[e])
            except Exception as ex:  # noqa: BLE001
                say(f"  {e}: {ex!r}"[:160])
                continue
            if a is None:
                continue
            atm, pos, raw, cff = a
            for g, p in enumerate(grid):
                for r in simulate(index, e, atm, pos, raw, cff, p, cfg):
                    rows.append({**r, "cfg": g})
            if i % 40 == 0:
                say(f"  {e}: done ({i + 1}/{len(exps)})")
    df = pd.DataFrame(rows)
    (ROOT / "research").mkdir(exist_ok=True)
    df.to_csv(ROOT / "research" / "mom_1min_trades.csv.gz", index=False)
    say("\nPF by setting (2021–23 | 2024–26), first leg only, ref 09:20")
    for g, p in enumerate(grid):
        x = df[df.cfg == g]
        dv, ts = x[x.date < SPLIT], x[x.date >= SPLIT]
        yrs = ts.groupby(ts.date.str[:4]).net.sum().round(0).astype(int).to_dict()
        say(f"  x{p['x']:.2f} sl{p['sl']:.2f} re{p['re']} itm{p['itm']} {p['mode']:4s}: DEV {pf(dv)} n{len(dv)} | TEST {pf(ts)} n{len(ts)} "
            f"net {ts.net.sum():,.0f} | NIFTY {pf(ts[ts['index'] == 'NIFTY'])} SENSEX {pf(ts[ts['index'] == 'SENSEX'])} | {yrs}")
    (ROOT / "research" / "mom_1min.txt").write_text("\n".join(lines))


if __name__ == "__main__":
    main()
