"""Re-test the models with 1-minute trade management (developer tool).

Signals stay on 5-minute bars, as each strategy was designed; entries, stops, targets, trails and exits use
1-minute real option prices (build/options_{INDEX}_1m_{YEAR}.parquet from tools/build_option_panel_1m.py).
Every family runs the same code at both resolutions, so differences come from price resolution only.

Split: chosen on data before 2024 (NIFTY 2021-05→2023 + SENSEX 2023), tested on 2024–26 (both indices).
  python tools/research_1min.py build            # 1-minute day arrays → /tmp/m1_{index}.pkl
  python tools/research_1min.py model3|buy1|strad|sbrk|oi
"""
from __future__ import annotations

import copy
import datetime as dt
import glob
import itertools
import json
import pickle
import sys
from contextlib import contextmanager
from multiprocessing import Pool
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from scanner import buysignals, realbt  # noqa: E402

N1 = 375
_bar5 = realbt.bar_of


def _bar1(t: dt.time) -> int:
    return t.hour * 60 + t.minute - 555 - 1        # minute that ENDS at t (09:20 → 4, 15:15 → 359)


@contextmanager
def resolution(minutes: int):
    realbt.bar_of = _bar1 if minutes == 1 else _bar5
    try:
        yield
    finally:
        realbt.bar_of = _bar5


def to1(b: int) -> int:
    return 5 * b + 4


# ------------------------------------------------------------------ data
def build():
    for idx in ("NIFTY", "SENSEX"):
        out = {}
        for f in sorted(glob.glob(f"build/options_{idx}_1m_*.parquet")):
            df = pd.read_parquet(f)
            df["date"] = df["ts"].dt.date
            df["mi"] = (df["ts"].dt.hour * 60 + df["ts"].dt.minute - 555).astype(np.int16)
            for d, g in df.groupby("date"):
                strikes = np.sort(g["strike"].unique()).astype(float)
                pos = {s: i for i, s in enumerate(strikes)}
                ti = (g["type"].astype(str) == "PE").to_numpy().astype(int)
                si = g["strike"].map(pos).to_numpy()
                mi = g["mi"].to_numpy()
                arr = {c: np.full((2, len(strikes), N1), np.nan, dtype=np.float32) for c in "ohlc"}
                for c in "ohlc":
                    arr[c][ti, si, mi] = g[c].to_numpy()
                cc = pd.DataFrame(arr["c"].reshape(-1, N1)).T.ffill().T.to_numpy().reshape(arr["c"].shape).astype(np.float32)
                arr["c"] = cc      # minutes with no trade: no open/high/low (stops and triggers need a real trade)
                out[d] = (strikes, arr)
            print(f, len(out), flush=True)
            del df
        pickle.dump(out, open(f"/tmp/m1_{idx.lower()}.pkl", "wb"), protocol=4)


def markets():
    m5 = {i: pickle.load(open(f"/tmp/m_{i.lower()}.pkl", "rb")) for i in ("NIFTY", "SENSEX")}
    m1 = {}
    for i, m in m5.items():
        raw = pickle.load(open(f"/tmp/m1_{i.lower()}.pkl", "rb"))
        mm = copy.copy(m)
        days = {}
        for d in m.dates:
            if d not in raw:
                continue
            day = m.days[d]
            strikes, px = raw[d]
            spot = {}
            for f, a in day.spot.items():
                x = np.full(N1, np.nan)
                x[4::5][:len(a)] = a
                spot[f] = x
            days[d] = realbt.Day(d, day.expiry, day.dte, spot, strikes, px, day.vix, dict(day.feats))
        mm.days, mm.dates = days, sorted(days)
        m1[i] = mm
        # keep the 5-minute set to the same days, so both resolutions see identical days
        m5[i].dates = [d for d in m.dates if d in days]
    return m5, m1


M5, M1 = (None, None)


def _init():
    global M5, M1
    M5, M1 = markets()


# ------------------------------------------------------------------ evaluation
SPLIT = "2024-01-01"


def stats(df):
    if df is None or df.empty:
        return {"n": 0}
    w, lo = df.net[df.net > 0].sum(), -df.net[df.net < 0].sum()
    s = df.sort_values("date").net.cumsum()
    return {"n": len(df), "pf": round(w / lo, 2) if lo else None, "net": round(float(df.net.sum())),
            "win": round(float((df.net > 0).mean()), 2), "dd": round(float((s - s.cummax()).min())),
            "years": {k: int(v) for k, v in df.groupby(df.date.str[:4]).net.sum().items()}}


def views(df):
    if df.empty:
        return {}
    out = {}
    for v, x in (("all", df), ("expiry", df[df.dte == 0]), ("non_exp", df[df.dte > 0])):
        dev, test = x[(x.date < SPLIT) & (x.date >= "2021-05-01")], x[x.date >= SPLIT]
        out[v] = {"dev": stats(dev), "test": stats(test),
                  "dev_n": stats(dev[dev["index"] == "NIFTY"]).get("pf"),
                  "test_idx": {i: stats(test[test["index"] == i]).get("pf") for i in ("NIFTY", "SENSEX")}}
    return out


def dev_pass(v):
    d = v["dev"]
    if d.get("n", 0) < 60 or (d.get("pf") or 0) < 1.2 or (v["dev_n"] or 0) < 1.1:
        return False
    return all(n > 0 for y, n in d["years"].items() if y in ("2021", "2022", "2023"))


# ------------------------------------------------------------------ signals (computed once, on 5-minute bars)
def sig_buy1(m, name):
    return buysignals.signals_for(m, name)


def sig_sbrk(m, z, mv):
    out = {}
    b0, last = _bar5(dt.time(9, 20)), _bar5(dt.time(14, 30))
    for d in m.dates:
        day = m.days[d]
        sp0 = day.spot["close"][b0]
        if sp0 != sp0:
            continue
        k = day.k(round(sp0 / m.step) * m.step)
        if k is None:
            continue
        S = day.px["c"][0, k, :] + day.px["c"][1, k, :]
        lo = S[b0]
        if lo != lo:
            continue
        for b in range(b0 + 1, last + 1):
            if S[b] != S[b]:
                continue
            lo = min(lo, S[b])
            r = day.spot["close"][b] / sp0 - 1
            if S[b] >= lo * (1 + z) and abs(r) >= mv:
                out[d] = [(b, "CE" if r > 0 else "PE")]
                break
    return out


def sig_oi(m, r_, a, c, mx):
    out = {}
    for d in m.dates:
        day = m.days[d]
        oi = day.px.get("oi")
        if oi is None:
            continue
        hits = []
        for b in range(_bar5(dt.time(9, 45)), _bar5(dt.time(14, 0)) + 1, 3):
            sp, sp6 = day.spot["close"][b], day.spot["close"][b - 6]
            if sp != sp or sp6 != sp6:
                continue
            atm = round(sp / m.step) * m.step
            ks = [k for k in (day.k(atm + j * m.step) for j in range(-2, 3)) if k is not None]
            if len(ks) < 3:
                continue
            ce1, ce0 = np.nansum(oi[0, ks, b]), np.nansum(oi[0, ks, b - 6])
            pe1, pe0 = np.nansum(oi[1, ks, b]), np.nansum(oi[1, ks, b - 6])
            if min(ce0, pe0) <= 0:
                continue
            dce, dpe, r = ce1 / ce0 - 1, pe1 / pe0 - 1, sp / sp6 - 1
            if r >= r_ and dpe >= a and dce <= -a * c:
                hits.append((b, "CE"))
            elif r <= -r_ and dce >= a and dpe <= -a * c:
                hits.append((b, "PE"))
            if len(hits) >= mx:
                break
        if hits:
            out[d] = hits
    return out


def sig_strad(m, t):
    b = _bar5(t)
    return {d: [(b, "CE"), (b, "PE")] for d in m.dates}


EXITS = {"plain": {"trail_after": 9, "trail": 0}, "trail": {"trail_after": 0.3, "trail": 0.2},
         "trail_wide": {"trail_after": 0.6, "trail": 0.3}, "trail_100": {"trail_after": 1.0, "trail": 0.3},
         "tgt100": {"trail_after": 9, "trail": 0, "tp": 1.0}}


def run_trades(kind, p, sigs, res):
    rows = []
    mk = M1 if res == 1 else M5
    with resolution(res):
        for idx, m in mk.items():
            s = sigs[idx]
            for d in m.dates:
                if d not in s:
                    continue
                day = m.days[d]
                for b, side in s[d]:
                    bb = to1(b) if res == 1 else b
                    r = realbt.buy_option(m, day, p, bb, side) if kind == "buy" else realbt.debit_spread(m, day, p, bb, side)
                    if r:
                        r["index"] = idx
                        rows.append(r)
    return pd.DataFrame(rows)


def job(args):
    fam, key, p, kind = args
    sigs = SIGS[key]
    out = {}
    for res in (5, 1):
        out[res] = views(run_trades(kind, p, sigs, res))
    return fam, key, p, out


SIGS = {}


def tasks(fam):
    t = []
    if fam == "buy1":
        for name in buysignals.SIGNALS:
            SIGS[name] = {i: sig_buy1(M5[i], name) for i in M5}
            for sl, ex, itm in itertools.product([0.25, 0.4], ["plain", "trail", "trail_wide", "trail_100"], [-1, 0, 1]):
                t.append((fam, name, {"sl": sl, "itm": itm, "ex": ex, **EXITS[ex]}, "buy"))
            for w in (2, 4):
                t.append((fam, name, {"width": w, "sl": 0.4, "tp": 0.6, "ex": f"debit w{w}"}, "debit"))
    elif fam == "strad":
        for tm in ["09:20", "09:30", "10:00", "10:30", "11:30", "13:00", "14:00"]:
            key = f"strad {tm}"
            SIGS[key] = {i: sig_strad(M5[i], dt.time(*map(int, tm.split(":")))) for i in M5}
            for sl, ex in itertools.product([0.2, 0.3, 0.4, 0.5], ["plain", "trail", "tgt100", "trail_wide"]):
                t.append((fam, key, {"sl": sl, "itm": 0, "ex": ex, **EXITS[ex]}, "buy"))
    elif fam == "sbrk":
        for z, mv in itertools.product([0.03, 0.06, 0.1, 0.15], [0.001, 0.002, 0.004]):
            key = f"sbrk z{z} mv{mv}"
            SIGS[key] = {i: sig_sbrk(M5[i], z, mv) for i in M5}
            for sl, ex, itm in itertools.product([0.2, 0.3, 0.4], ["plain", "trail", "tgt100", "trail_wide"], [0, 1]):
                t.append((fam, key, {"sl": sl, "itm": itm, "ex": ex, **EXITS[ex]}, "buy"))
    elif fam == "oi":
        for r_, a, c, mx in itertools.product([0.001, 0.002, 0.003], [0.03, 0.08, 0.15], [0, 0.5], [1, 2]):
            key = f"oi r{r_} a{a} c{c} max{mx}"
            SIGS[key] = {i: sig_oi(M5[i], r_, a, c, mx) for i in M5}
            for sl, ex, itm in itertools.product([0.25, 0.35], ["plain", "trail", "tgt100"], [0, 1]):
                t.append((fam, key, {"sl": sl, "itm": itm, "ex": ex, **EXITS[ex]}, "buy"))
    return t


def report(fam, res_list):
    lines = [f"\n######## {fam}: {len(res_list)} settings × 3 day views"]
    for res in (5, 1):
        passed = [(k, p, v, r[res][v]) for _, k, p, r in res_list for v in r[res] if dev_pass(r[res][v])]
        tp = [x[3]["test"].get("pf") or 0 for x in passed]
        lines.append(f"  {res}-minute: {len(passed)} pass the pre-2024 screen" +
                     (f"; their 2024–26 PF median {np.median(tp):.2f}, share > 1.0 {np.mean([x > 1 for x in tp]):.0%}, "
                      f"share > 1.2 {np.mean([x > 1.2 for x in tp]):.0%}" if passed else ""))
        for k, p, v, r in sorted(passed, key=lambda x: -(x[3]["test"].get("pf") or 0))[:6]:
            lines.append(f"     {v:8s} {k} {p.get('ex')} sl{p.get('sl')} itm{p.get('itm')} | DEV pf {r['dev']['pf']} n{r['dev']['n']} | "
                         f"TEST pf {r['test'].get('pf')} n{r['test'].get('n')} net {r['test'].get('net')} dd {r['test'].get('dd')} "
                         f"idx {r['test_idx']} yrs {r['test'].get('years')}")
    # paired change in TEST PF for every setting×view
    d = [(r[1][v]["test"].get("pf") or 0) - (r[5][v]["test"].get("pf") or 0) for _, _, _, r in res_list for v in r[5] if v in r[1]]
    lines.append(f"  1-minute minus 5-minute TEST PF, all settings: median {np.median(d):+.2f}, mean {np.mean(d):+.2f}")
    s = "\n".join(lines)
    print(s, flush=True)
    with open("research/research_1min.txt", "a") as f:
        f.write(s + "\n")


def model3():
    import model3_backtest as M3
    lines = ["\n######## Model 3.0 (expiry-day selling), same rules, 5-minute vs 1-minute management"]
    for res, mk in ((5, M5), (1, M1)):
        parts = []
        with resolution(res):
            for i, m in mk.items():
                t = M3.components(m)
                t["index"] = i
                parts.append(t)
        df = pd.concat(parts)
        df = df[df.date >= "2021-05-01"]
        dd = df.groupby("date")[["net"]].sum().reset_index()
        for lab, x in (("2021–23", dd[dd.date < SPLIT]), ("2024–26", dd[dd.date >= SPLIT])):
            s = stats(x)
            lines.append(f"  {res}-min {lab}: PF {s['pf']} days {s['n']} net ₹{s['net']:,} worst drawdown ₹{s['dd']:,} win days {s['win']:.0%} years {s['years']}")
        by = df[df.date >= SPLIT].groupby("part").apply(lambda x: stats(x)["pf"]).to_dict()
        lines.append(f"     2024–26 PF by part: {by}")
        df.to_csv(f"/tmp/model3_{res}m.csv", index=False)
    s = "\n".join(lines)
    print(s, flush=True)
    with open("research/research_1min.txt", "a") as f:
        f.write(s + "\n")


if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd == "build":
        build()
        sys.exit()
    _init()
    if cmd == "model3":
        model3()
        sys.exit()
    T = tasks(cmd)
    print(cmd, len(T), "settings", flush=True)
    with Pool(2) as pool:
        res = list(pool.imap_unordered(job, T, chunksize=2))
    json.dump([[f, k, p, r] for f, k, p, r in res], open(f"/tmp/r1m_{cmd}.json", "w"), default=str)
    report(cmd, res)
