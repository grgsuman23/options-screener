"""Intraday option buying, round 2: the methods Indian algo platforms use (developer tool; needs /tmp/m_*.pkl).

Families (all intraday, out by 15:15, real traded option prices, all costs + 0.5% slippage per side):
  mom   premium momentum: note ATM CE/PE prices at a reference time; buy a leg when it rises x% above that
        (buy-stop fill), stop sl%, optional trail / target, optional one re-entry, optional "first leg only".
  strad long straddle at a fixed time with a stop on each leg and a trail on the winner.
  sbrk  straddle-chart breakout: buy the leg in the index's direction once the ATM straddle has risen z% off
        its intraday low (volatility expanding).
  oi    OI build-up: over 30 min, index up + put OI building + call OI unwinding → buy CE (mirror for PE).
  gamma gamma scalping: buy N ATM straddles and hedge delta with futures (spot proxy) in whole lots.

Selection is on data before 2024 only (NIFTY 2021-05→2023 + SENSEX 2023); 2024–26 (both indices) is the test.
  python tools/buy_research2.py mom|strad|sbrk|oi|gamma
"""
from __future__ import annotations

import datetime as dt
import itertools
import json
import pickle
import sys
from multiprocessing import Pool
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from scanner import realbt  # noqa: E402
from scanner.realbt import bar_of, leg_cost  # noqa: E402

M = {i: pickle.load(open(f"/tmp/m_{i.lower()}.pkl", "rb")) for i in ("NIFTY", "SENSEX")}
IX = bar_of(dt.time(15, 15))
SPLIT = "2024-01-01"


def T(s):
    h, mm = s.split(":")
    return dt.time(int(h), int(mm))


def rec(m, day, side, b, e, x, reason, qty=None, extra=None):
    qty = qty or m.lot(day.date)
    gross = (x - e) * qty
    cost = leg_cost(m.cfg, m.exchange, e, x, qty)
    r = {"date": str(day.date), "index": m.index, "dte": day.dte, "side": side, "entry_bar": b, "prem": e, "exit": x,
         "reason": reason, "gross": gross, "cost": cost, "net": gross - cost, "margin": e * qty}
    if extra:
        r.update(extra)
    return r


def manage(day, t, k, e, b_in, p, ix=IX):
    """Long option entered at price e during bar b_in. Stop first if a bar touches both (conservative)."""
    px = day.px
    stop = e * (1 - p["sl"])
    c0 = px["c"][t, k, b_in]
    if c0 == c0 and c0 <= stop:
        return stop, "stop", b_in
    best = max(e, c0) if c0 == c0 else e
    tr, arm, tp = p.get("trail", 0), 1 + p.get("arm", 9), p.get("tp")
    for b in range(b_in + 1, ix + 1):
        o, h, l = px["o"][t, k, b], px["h"][t, k, b], px["l"][t, k, b]
        if l != l:
            continue
        if l <= stop:
            return (min(o, stop) if o == o else stop), "stop", b
        if tp and h >= e * (1 + tp):
            return (max(o, e * (1 + tp)) if o == o else e * (1 + tp)), "target", b
        best = max(best, h)
        if tr and best >= e * arm:
            stop = max(stop, best * (1 - tr))
    c = px["c"][t, k, ix]
    if c != c:
        c = np.nanmax(px["c"][t, k, :ix + 1][~np.isnan(px["c"][t, k, :ix + 1])][-1:]) if np.any(~np.isnan(px["c"][t, k, :ix + 1])) else e
    return float(c), "time", ix


def strike_k(m, day, b, t, itm):
    sp = day.spot["close"][b]
    if sp != sp:
        return None, None
    atm = round(sp / m.step) * m.step
    s = atm - itm * m.step if t == 0 else atm + itm * m.step
    return s, day.k(s)


# ------------------------------------------------------------------ families
def fam_mom(m, day, p):
    b0, last = bar_of(T(p["ref"])), bar_of(T("14:30"))
    out, legs = [], []
    for t, side in ((0, "CE"), (1, "PE")):
        s, k = strike_k(m, day, b0, t, p["itm"])
        if k is None:
            continue
        ref = day.px["c"][t, k, b0]
        if ref != ref or ref < 5:
            continue
        legs.append((t, side, k, ref * (1 + p["x"])))
    first_bar = None
    for t, side, k, trig in legs:
        b, n = b0 + 1, 0
        while b <= last and n <= p["re"]:
            h, o = day.px["h"][t, k, b], day.px["o"][t, k, b]
            if h == h and h >= trig:
                e = max(trig, o) if o == o else trig
                x, why, xb = manage(day, t, k, e, b, p)
                out.append(rec(m, day, side, b, e, x, why))
                n += 1
                if why != "stop":
                    break
                b = xb + 1
                continue
            b += 1
    if p["one"] and out:  # first leg to trigger only (the other leg's order is cancelled)
        fb = min(r["entry_bar"] for r in out)
        side = [r for r in out if r["entry_bar"] == fb][0]["side"]
        out = [r for r in out if r["side"] == side]
    return out


def fam_strad(m, day, p):
    b0 = bar_of(T(p["entry"]))
    out = []
    for t, side in ((0, "CE"), (1, "PE")):
        s, k = strike_k(m, day, b0, t, 0)
        if k is None:
            return []
        e = day.px["c"][t, k, b0]
        if e != e or e < 5:
            return []
        x, why, xb = manage_from_close(day, t, k, e, b0, p)
        out.append(rec(m, day, side, b0, e, x, why))
    return out


def manage_from_close(day, t, k, e, b0, p):
    """Entered at the close of b0: management starts on the next bar."""
    px = day.px
    stop, best = e * (1 - p["sl"]), e
    tr, arm, tp = p.get("trail", 0), 1 + p.get("arm", 9), p.get("tp")
    for b in range(b0 + 1, IX + 1):
        o, h, l = px["o"][t, k, b], px["h"][t, k, b], px["l"][t, k, b]
        if l != l:
            continue
        if l <= stop:
            return (min(o, stop) if o == o else stop), "stop", b
        if tp and h >= e * (1 + tp):
            return (max(o, e * (1 + tp)) if o == o else e * (1 + tp)), "target", b
        best = max(best, h)
        if tr and best >= e * arm:
            stop = max(stop, best * (1 - tr))
    c = px["c"][t, k, IX]
    return (float(c) if c == c else e), "time", IX


def fam_sbrk(m, day, p):
    b0, last = bar_of(T("09:20")), bar_of(T("14:30"))
    sp0 = day.spot["close"][b0]
    if sp0 != sp0:
        return []
    atm = round(sp0 / m.step) * m.step
    k = day.k(atm)
    if k is None:
        return []
    S = day.px["c"][0, k, :] + day.px["c"][1, k, :]
    lo = S[b0]
    if lo != lo:
        return []
    for b in range(b0 + 1, last + 1):
        if S[b] != S[b]:
            continue
        lo = min(lo, S[b])
        mv = day.spot["close"][b] / sp0 - 1
        if S[b] >= lo * (1 + p["z"]) and abs(mv) >= p["mv"]:
            side = "CE" if mv > 0 else "PE"
            r = realbt.buy_option(m, day, {"sl": p["sl"], "trail_after": p.get("arm", 9), "trail": p.get("trail", 0),
                                           "tp": p.get("tp"), "itm": p["itm"]}, b, side)
            if r:
                r["index"] = m.index
                return [r]
            return []
    return []


def fam_oi(m, day, p):
    oi = day.px.get("oi")
    if oi is None:
        return []
    out = []
    for b in range(bar_of(T("09:45")), bar_of(T("14:00")) + 1, 3):
        sp, sp6 = day.spot["close"][b], day.spot["close"][b - 6]
        if sp != sp or sp6 != sp6:
            continue
        atm = round(sp / m.step) * m.step
        ks = [day.k(atm + j * m.step) for j in range(-2, 3)]
        ks = [k for k in ks if k is not None]
        if len(ks) < 3:
            continue
        ce1, ce0 = np.nansum(oi[0, ks, b]), np.nansum(oi[0, ks, b - 6])
        pe1, pe0 = np.nansum(oi[1, ks, b]), np.nansum(oi[1, ks, b - 6])
        if min(ce0, pe0) <= 0:
            continue
        dce, dpe, r = ce1 / ce0 - 1, pe1 / pe0 - 1, sp / sp6 - 1
        side = None
        if r >= p["r"] and dpe >= p["a"] and dce <= -p["a"] * p["c"]:
            side = "CE"
        elif r <= -p["r"] and dce >= p["a"] and dpe <= -p["a"] * p["c"]:
            side = "PE"
        if side:
            x = realbt.buy_option(m, day, {"sl": p["sl"], "trail_after": p.get("arm", 9), "trail": p.get("trail", 0),
                                           "tp": p.get("tp"), "itm": p["itm"]}, b, side)
            if x:
                x["index"] = m.index
                out.append(x)
            if len(out) >= p["max"]:
                break
    return out


def fam_gamma(m, day, p):
    """N straddle lots bought at the close of the entry bar, futures hedge in whole lots when |net delta| > band lots.
    Delta of each leg from the market's own strike slope (dC/dK, dP/dK of neighbouring strikes)."""
    b0, n = bar_of(T(p["entry"])), p["n"]
    sp0 = day.spot["close"][b0]
    if sp0 != sp0:
        return []
    atm = round(sp0 / m.step) * m.step
    k, ku, kd = day.k(atm), day.k(atm + m.step), day.k(atm - m.step)
    if None in (k, ku, kd):
        return []
    c = day.px["c"]
    ce0, pe0 = c[0, k, b0], c[1, k, b0]
    if ce0 != ce0 or pe0 != pe0:
        return []
    lot = m.lot(day.date)
    fut, fpnl, fcost, nh = 0, 0.0, 0.0, 0
    last_sp = sp0
    stop_val = (ce0 + pe0) * (1 - p["sl"]) if p.get("sl") else -1
    xb = IX
    for b in range(b0 + 1, IX + 1):
        sp = day.spot["close"][b]
        if sp != sp:
            continue
        fpnl += fut * lot * (sp - last_sp)
        last_sp = sp
        if c[0, k, b] + c[1, k, b] <= stop_val:
            xb = b
            break
        dce = -(c[0, ku, b] - c[0, kd, b]) / (2 * m.step)
        dpe = -(c[1, ku, b] - c[1, kd, b]) / (2 * m.step)
        if dce != dce or dpe != dpe:
            continue
        net_lots = n * (dce + dpe) + fut
        if abs(net_lots) > p["band"]:
            trade = -int(round(net_lots))
            if trade:
                fut += trade
                nh += 1
                fcost += fut_cost(m, sp, abs(trade) * lot, trade < 0, day.date)
    # close futures at exit
    if fut:
        fcost += fut_cost(m, last_sp, abs(fut) * lot, fut > 0, day.date)
    ce1, pe1 = c[0, k, xb], c[1, k, xb]
    if ce1 != ce1 or pe1 != pe1:
        return []
    qty = n * lot
    opt = (ce1 - ce0 + pe1 - pe0) * qty
    ocost = leg_cost(m.cfg, m.exchange, ce0, ce1, qty) + leg_cost(m.cfg, m.exchange, pe0, pe1, qty)
    gross = opt + fpnl
    cost = ocost + fcost
    return [{"date": str(day.date), "index": m.index, "dte": day.dte, "side": "STRAD", "entry_bar": b0, "prem": ce0 + pe0,
             "exit": ce1 + pe1, "reason": "time" if xb == IX else "stop", "gross": gross, "cost": cost,
             "net": gross - cost, "margin": (ce0 + pe0) * qty, "hedges": nh, "opt_pnl": opt, "fut_pnl": fpnl,
             "imove": (ce0 + pe0) / sp0}]


def fut_cost(m, price, qty, sell, d):
    turnover = price * qty
    stt = turnover * (0.0002 if d >= dt.date(2024, 10, 1) else 0.000125) if sell else 0.0
    exch = turnover * (0.0000173 if m.exchange == "NSE" else 0.0)
    stamp = 0 if sell else turnover * 0.00002
    slip = turnover * 0.0001
    return 20 + stt + exch + stamp + (20 + exch) * 0.18 + slip


FAMS = {"mom": fam_mom, "strad": fam_strad, "sbrk": fam_sbrk, "oi": fam_oi, "gamma": fam_gamma}

EXITS = {"plain": {}, "trail": {"arm": 0.3, "trail": 0.2}, "tgt100": {"tp": 1.0}, "trail_wide": {"arm": 0.5, "trail": 0.3}}


def grid(fam):
    g = []
    if fam == "mom":
        for ref, x, sl, ex, re, itm, one in itertools.product(["09:20", "09:30", "10:00", "11:00", "12:30"], [0.1, 0.2, 0.3, 0.5],
                                                             [0.15, 0.25, 0.35], ["plain", "trail", "tgt100"], [0, 1], [0, 1], [0, 1]):
            g.append(dict(ref=ref, x=x, sl=sl, re=re, itm=itm, one=one, ex=ex, **EXITS[ex]))
    elif fam == "strad":
        for en, sl, ex in itertools.product(["09:20", "09:30", "10:00", "10:30", "11:30", "13:00", "14:00"], [0.2, 0.3, 0.4, 0.5],
                                            ["plain", "trail", "tgt100", "trail_wide"]):
            g.append(dict(entry=en, sl=sl, ex=ex, **EXITS[ex]))
    elif fam == "sbrk":
        for z, mv, sl, ex, itm in itertools.product([0.03, 0.06, 0.1, 0.15], [0.001, 0.002, 0.004], [0.2, 0.3, 0.4],
                                                    ["plain", "trail", "tgt100", "trail_wide"], [0, 1]):
            g.append(dict(z=z, mv=mv, sl=sl, itm=itm, ex=ex, **EXITS[ex]))
    elif fam == "oi":
        for r, a, cc, sl, ex, itm, mx in itertools.product([0.001, 0.002, 0.003], [0.03, 0.08, 0.15], [0, 0.5], [0.25, 0.35],
                                                           ["plain", "trail", "tgt100"], [0, 1], [1, 2]):
            g.append(dict(r=r, a=a, c=cc, sl=sl, itm=itm, max=mx, ex=ex, **EXITS[ex]))
    elif fam == "gamma":
        for en, band, sl in itertools.product(["09:20", "09:45", "10:30", "11:30", "13:00"], [0.5, 1.0, 1.5], [0, 0.25, 0.4]):
            g.append(dict(entry=en, band=band, sl=sl, n=4))
    return g


def run_one(args):
    fam, p = args
    rows = []
    for idx, m in M.items():
        for d in m.dates:
            if str(d) < "2021-05-01":
                continue
            rows += FAMS[fam](m, m.days[d], p)
    return p, pd.DataFrame(rows)


def stats(df):
    if df is None or df.empty:
        return {"n": 0}
    w, lo = df.net[df.net > 0].sum(), -df.net[df.net < 0].sum()
    yrs = df.groupby(df.date.str[:4]).net.sum().round(0).to_dict()
    s = df.sort_values("date").net.cumsum()
    return {"n": len(df), "pf": round(w / lo, 2) if lo else None, "net": round(df.net.sum(), 0), "win": round((df.net > 0).mean(), 2),
            "avg_ret": round((df.net / df.margin).mean(), 4), "dd": round(float((s - s.cummax()).min()), 0), "years": yrs,
            "pf_slip": round(((df.net - 0.01 * df.margin).clip(lower=0).sum()) / max(1e-9, -(df.net - 0.01 * df.margin).clip(upper=0).sum()), 2)}


def evaluate(df, split_dte=True):
    """Views: all days, expiry day only, non-expiry; DEV (<2024) and TEST (≥2024)."""
    out = {}
    views = {"all": df}
    if split_dte and not df.empty:
        views["expiry"] = df[df.dte == 0]
        views["non_exp"] = df[df.dte > 0]
    for v, x in views.items():
        dev, test = x[x.date < SPLIT], x[x.date >= SPLIT]
        out[v] = {"dev": stats(dev), "test": stats(test),
                  "dev_idx": {i: stats(dev[dev["index"] == i]).get("pf") for i in ("NIFTY", "SENSEX")},
                  "test_idx": {i: stats(test[test["index"] == i]).get("pf") for i in ("NIFTY", "SENSEX")}}
    return out


def dev_pass(v):
    d = v["dev"]
    if d.get("n", 0) < 60 or (d.get("pf") or 0) < 1.2:
        return False
    yrs = {y: n for y, n in d["years"].items() if y in ("2021", "2022", "2023")}
    return all(n > 0 for n in yrs.values()) and (v["dev_idx"].get("NIFTY") or 0) >= 1.1


if __name__ == "__main__":
    fam = sys.argv[1]
    g = grid(fam)
    print(fam, len(g), "settings", flush=True)
    res = []
    with Pool(2) as pool:
        for i, (p, df) in enumerate(pool.imap_unordered(run_one, [(fam, p) for p in g], chunksize=4)):
            ev = evaluate(df)
            for v, r in ev.items():
                res.append({"fam": fam, "view": v, "p": p, **r})
            if (i + 1) % 100 == 0:
                print(f"  {i + 1}/{len(g)}", flush=True)
    json.dump(res, open(f"/tmp/br2_{fam}.json", "w"), default=str)
    passed = [r for r in res if dev_pass(r)]
    print(f"\n{fam}: {len(res)} setting×view combinations; {len(passed)} pass the pre-2024 screen")
    if passed:
        tp = [r["test"].get("pf") or 0 for r in passed]
        print(f"  their 2024–26 PF: median {np.median(tp):.2f}, share > 1.0: {np.mean([x > 1 for x in tp]):.0%}, "
              f"share > 1.2: {np.mean([x > 1.2 for x in tp]):.0%}")
        for r in sorted(passed, key=lambda r: -(r["dev"]["pf"] or 0))[:12]:
            print(f"  {r['view']:8s} {json.dumps({k: v for k, v in r['p'].items() if k not in ('arm', 'trail', 'tp')})}\n"
                  f"     DEV pf {r['dev']['pf']} n{r['dev']['n']} {r['dev']['years']} | TEST pf {r['test'].get('pf')} n{r['test'].get('n')} "
                  f"net {r['test'].get('net')} dd {r['test'].get('dd')} slip-pf {r['test'].get('pf_slip')} idx {r['test_idx']} yrs {r['test'].get('years')}")
