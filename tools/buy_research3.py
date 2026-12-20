"""Intraday option buying, round 3: Power of Stocks (Subasish Pani) models + professional / academic models.

All intraday, real option prices, all costs + 0.5% slippage per side. Signals on 5-minute bars (15-minute where the
model says so); premium-managed trades are managed on 1-minute prices (tools/research_1min.py); index-managed trades
(the model's own index stop/target) exit at the close of the 5-minute bar that touches the level.
Chosen on data before 2024 (NIFTY 2021-05→2023 + SENSEX 2023), tested on 2024–26.

Families
  pani_ema_sell  5 EMA, 5-minute: alert candle fully above the 5 EMA; break of its low → buy PE; stop alert high; target 1:R
  pani_ema_buy   5 EMA, 15-minute: alert candle fully below the 5 EMA; break of its high → buy CE; stop alert low; target 1:R
  pani_ema_both  both of the above, as he teaches them together
  pani_ib        initial balance (09:15–10:15) breakout; stop IB middle or opposite side; target 1× IB range or none
  pani_zero      expiry-day "zero to hero": after 12:30 a break of the day's high/low → buy a cheap OTM option;
                 optional filter: 09:20 straddle below its recent median
  intraday_mom   Gao-Han-Li-Zhou intraday momentum: return to 09:45 (incl. overnight) → buy late in the day, out 15:25
  nr7_orb        Crabel: 15-minute opening-range breakout only on days after a narrow-range (NR4 / NR7) day
  gex            dealer gamma (from OI at 09:20): premium-momentum and ORB buys on short-gamma vs long-gamma days
  imove          implied-move exceedance: index already moved k × the 09:20 straddle's implied move → buy that way
  vol_surge      option volume surge: call vs put volume near the money over 15 min, with the index confirming
  harrv          HAR-RV forecast of the day's realised volatility vs the 09:20 implied → long straddle when cheap
  trend_vwap     daily trend (20-day) + first intraday pullback to VWAP → buy with the trend
  python tools/buy_research3.py <family>|all
"""
from __future__ import annotations

import datetime as dt
import itertools
import json
import math
import sys
from multiprocessing import Pool
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import research_1min as R  # noqa: E402
from scanner import buysignals, realbt  # noqa: E402

B5 = R._bar5
IX5 = B5(dt.time(15, 15))
EXITS = R.EXITS
PREM_EXITS = [(sl, ex, itm) for sl, ex, itm in itertools.product([0.25, 0.4], ["plain", "trail", "trail_wide", "tgt100"], [0, 1])]


def T(h, m):
    return dt.time(h, m)


# ------------------------------------------------------------------ helpers on the 5-minute market
def ema(x, n):
    a, out, e = 2 / (n + 1), np.empty_like(x), np.nan
    for i, v in enumerate(x):
        if v == v:
            e = v if e != e else a * v + (1 - a) * e
        out[i] = e
    return out


def prep(m):
    """Continuous EMA5 on 5-minute and 15-minute closes, daily OHLC, daily realised vol."""
    ds = m.dates
    close = np.concatenate([pd.Series(m.days[d].spot["close"]).ffill().bfill().to_numpy() for d in ds])
    e5 = ema(close, 5)
    c15 = close.reshape(len(ds), 75)[:, 2::3].reshape(-1)          # 15-minute closes (bar 3g+2)
    e15 = ema(c15, 5).reshape(len(ds), 25)
    X = {}
    for i, d in enumerate(ds):
        s = m.days[d].spot
        hi, lo, cl = np.nanmax(s["high"]), np.nanmin(s["low"]), s["close"][~np.isnan(s["close"])]
        r = np.diff(np.log(cl)) if len(cl) > 2 else np.array([0.0])
        X[d] = {"e5": e5[i * 75:(i + 1) * 75], "e15": e15[i], "hi": hi, "lo": lo, "cl": cl[-1] if len(cl) else np.nan,
                "op": s["open"][0], "rv": float(np.sqrt(np.sum(r ** 2)))}
    return X


def bars15(s):
    h, l = s["high"].reshape(25, 3), s["low"].reshape(25, 3)
    return np.nanmax(h, axis=1), np.nanmin(l, axis=1)


def straddle(m, day, b):
    sp = day.spot["close"][b]
    if sp != sp:
        return None, None
    atm = round(sp / m.step) * m.step
    k = day.k(atm)
    if k is None:
        return None, None
    v = day.px["c"][0, k, b] + day.px["c"][1, k, b]
    return (v if v == v else None), sp


# ------------------------------------------------------------------ index-managed execution (the model's own levels)
def index_trade(m, day, b, side, stop, tgt, itm=0, exit_t=T(15, 15), prem_sl=None):
    ix = B5(exit_t)
    sp = day.spot["close"][b]
    if sp != sp or b >= ix:
        return None
    t = 0 if side == "CE" else 1
    atm = round(sp / m.step) * m.step
    k = day.k(atm - itm * m.step if t == 0 else atm + itm * m.step)
    if k is None:
        return None
    c = day.px["c"][t, k]
    e = c[b]
    if e != e or e < 5:
        return None
    xb, why = ix, "time"
    for j in range(b + 1, ix + 1):
        hi, lo = day.spot["high"][j], day.spot["low"][j]
        if hi != hi:
            continue
        hit_stop = (lo <= stop) if side == "CE" else (hi >= stop)
        hit_tgt = tgt is not None and ((hi >= tgt) if side == "CE" else (lo <= tgt))
        if prem_sl and day.px["l"][t, k, j] == day.px["l"][t, k, j] and day.px["l"][t, k, j] <= e * (1 - prem_sl):
            xb, why = j, "prem_stop"
            break
        if hit_stop:
            xb, why = j, "stop"
            break
        if hit_tgt:
            xb, why = j, "target"
            break
    x = c[xb]
    if x != x:
        return None
    if why == "prem_stop":
        x = min(x, e * (1 - prem_sl))
    qty = m.lot(day.date)
    gross = (x - e) * qty
    cost = realbt.leg_cost(m.cfg, m.exchange, e, x, qty)
    return {"date": str(day.date), "dte": day.dte, "side": side, "entry_bar": b, "prem": e, "exit": float(x), "reason": why,
            "gross": gross, "cost": cost, "net": gross - cost, "margin": e * qty}


# ------------------------------------------------------------------ signals: {date: [(bar, side, info)]}
def sig_pani_sell(m, X, maxn):
    out = {}
    for d in m.dates:
        s, e5 = m.days[d].spot, X[d]["e5"]
        alert, hits = None, []
        for b in range(0, B5(T(14, 30)) + 1):
            if s["low"][b] != s["low"][b]:
                continue
            if alert is not None and s["low"][b] < s["low"][alert] and b >= 1:
                ah, al = s["high"][alert], s["low"][alert]
                hits.append((b, "PE", {"stop": ah, "ref": al, "risk": ah - al}))
                alert = None
                if len(hits) >= maxn:
                    break
                continue
            if s["low"][b] > e5[b]:
                alert = b
        if hits:
            out[d] = hits
    return out


def sig_pani_buy(m, X, maxn):
    out = {}
    for d in m.dates:
        s, e15 = m.days[d].spot, X[d]["e15"]
        h15, l15 = bars15(s)
        alert, hits = None, []
        for b in range(0, B5(T(14, 30)) + 1):
            if s["high"][b] != s["high"][b]:
                continue
            if alert is not None and b > 3 * alert + 2 and s["high"][b] > h15[alert]:
                hits.append((b, "CE", {"stop": l15[alert], "ref": h15[alert], "risk": h15[alert] - l15[alert]}))
                alert = None
                if len(hits) >= maxn:
                    break
                continue
            if b % 3 == 2:
                g = b // 3
                if h15[g] < e15[g]:
                    alert = g
        if hits:
            out[d] = hits
    return out


def sig_ib(m, X, filt):
    out = {}
    ib_end = B5(T(10, 15))
    rng = {d: np.nanmax(m.days[d].spot["high"][:ib_end + 1]) - np.nanmin(m.days[d].spot["low"][:ib_end + 1]) for d in m.dates}
    rel = {d: rng[d] / m.days[d].spot["close"][ib_end] for d in m.dates}
    hist = []
    for d in m.dates:
        s = m.days[d].spot
        hi, lo = np.nanmax(s["high"][:ib_end + 1]), np.nanmin(s["low"][:ib_end + 1])
        ok = True
        if filt == "narrow":
            ok = len(hist) >= 20 and rel[d] < np.median(hist[-60:])
        hist.append(rel[d])
        if not ok or hi != hi:
            continue
        for b in range(ib_end + 1, B5(T(14, 0)) + 1):
            c = s["close"][b]
            if c != c:
                continue
            if c > hi:
                out[d] = [(b, "CE", {"hi": hi, "lo": lo})]
                break
            if c < lo:
                out[d] = [(b, "PE", {"hi": hi, "lo": lo})]
                break
    return out


def sig_zero(m, X, filt):
    out, hist = {}, []
    for d in m.dates:
        day = m.days[d]
        st, sp = straddle(m, day, B5(T(9, 20)))
        rel = st / sp if st else None
        if day.dte != 0 or rel is None:
            if rel is not None and day.dte == 0:
                hist.append(rel)
            continue
        ok = filt == "all" or (len(hist) >= 10 and rel < np.median(hist[-20:]))
        hist.append(rel)
        if not ok:
            continue
        s = day.spot
        b0 = B5(T(12, 30))
        hi, lo = np.nanmax(s["high"][:b0 + 1]), np.nanmin(s["low"][:b0 + 1])
        for b in range(b0 + 1, B5(T(14, 45)) + 1):
            c = s["close"][b]
            if c != c:
                continue
            if c > hi:
                out[d] = [(b, "CE", {})]
                break
            if c < lo:
                out[d] = [(b, "PE", {})]
                break
            hi, lo = max(hi, s["high"][b]), min(lo, s["low"][b])
    return out


def sig_intraday_mom(m, X, thr, t_in):
    out, prev = {}, None
    b45, bi = B5(T(9, 45)), B5(t_in)
    for d in m.dates:
        s = m.days[d].spot
        if prev is not None and X[prev]["cl"] == X[prev]["cl"] and s["close"][b45] == s["close"][b45]:
            r = s["close"][b45] / X[prev]["cl"] - 1
            if abs(r) >= thr:
                out[d] = [(bi, "CE" if r > 0 else "PE", {})]
        prev = d
    return out


def sig_nr_orb(m, X, n):
    orb = buysignals.signals_for(m, "orb15")
    out, ds = {}, m.dates
    for i, d in enumerate(ds):
        if i < n or d not in orb:
            continue
        rngs = [X[ds[j]]["hi"] - X[ds[j]]["lo"] for j in range(i - n, i)]
        if rngs[-1] <= min(rngs):
            out[d] = [(b, sd, {}) for b, sd in orb[d]]
    return out


def gex_sign(m, day):
    """Sign of dealer gamma at 09:20: dealers assumed long call OI and short put OI (common convention)."""
    oi = day.px.get("oi")
    b = B5(T(9, 20))
    st, sp = straddle(m, day, b)
    if oi is None or not st:
        return None
    Ty = max(day.dte + 0.9, 0.3) / 252
    sig = st / (0.8 * sp * math.sqrt(Ty))
    g = 0.0
    for k, K in enumerate(day.strikes):
        if abs(K / sp - 1) > 0.05:
            continue
        d1 = (math.log(sp / K) + 0.5 * sig * sig * Ty) / (sig * math.sqrt(Ty))
        gam = math.exp(-0.5 * d1 * d1) / (math.sqrt(2 * math.pi) * sp * sig * math.sqrt(Ty))
        ce, pe = oi[0, k, b], oi[1, k, b]
        g += ((ce if ce == ce else 0) - (pe if pe == pe else 0)) * gam
    return 1 if g > 0 else -1


def sig_prem_mom5(m, X, x, days):
    """5-minute version of the premium-momentum trigger (for filter studies): first bar whose option high ≥ ref×(1+x)."""
    out = {}
    b0 = B5(T(9, 20))
    for d in m.dates:
        day = m.days[d]
        if days == "expiry" and day.dte != 0 or days == "non_exp" and day.dte == 0:
            continue
        sp = day.spot["close"][b0]
        if sp != sp:
            continue
        k = day.k(round(sp / m.step) * m.step)
        if k is None:
            continue
        ref = [day.px["c"][t, k, b0] for t in (0, 1)]
        for b in range(b0 + 1, B5(T(14, 30)) + 1):
            hit = [t for t in (0, 1) if ref[t] == ref[t] and ref[t] >= 5 and day.px["h"][t, k, b] >= ref[t] * (1 + x)]
            if hit:
                out[d] = [(b, "CE" if hit[0] == 0 else "PE", {})]
                break
    return out


def sig_imove(m, X, k_, until):
    out = {}
    for d in m.dates:
        day = m.days[d]
        st, sp = straddle(m, day, B5(T(9, 20)))
        if not st:
            continue
        im, op = st / sp, day.spot["open"][0]
        for b in range(B5(T(9, 45)), B5(until) + 1):
            c = day.spot["close"][b]
            if c != c:
                continue
            mv = c / op - 1
            if abs(mv) >= k_ * im:
                out[d] = [(b, "CE" if mv > 0 else "PE", {})]
                break
    return out


def sig_vol_surge(m, X, ratio, mv):
    out = {}
    for d in m.dates:
        day = m.days[d]
        v = day.px.get("v")
        if v is None:
            continue
        for b in range(B5(T(9, 45)), B5(T(14, 0)) + 1):
            sp, sp3 = day.spot["close"][b], day.spot["close"][b - 3]
            if sp != sp or sp3 != sp3:
                continue
            atm = round(sp / m.step) * m.step
            ks = [k for k in (day.k(atm + j * m.step) for j in range(-2, 3)) if k is not None]
            if len(ks) < 3:
                continue
            cv, pv = np.nansum(v[0, ks, b - 2:b + 1]), np.nansum(v[1, ks, b - 2:b + 1])
            r = sp / sp3 - 1
            if pv > 0 and cv / pv >= ratio and r >= mv:
                out[d] = [(b, "CE", {})]
                break
            if cv > 0 and pv / cv >= ratio and r <= -mv:
                out[d] = [(b, "PE", {})]
                break
    return out


def harrv_scores(m, X):
    ds = m.dates
    rv = np.array([X[d]["rv"] for d in ds])
    rows = []
    for i in range(22, len(ds)):
        rows.append((ds[i], rv[i - 1], rv[i - 5:i].mean(), rv[i - 22:i].mean(), rv[i]))
    df = pd.DataFrame(rows, columns=["d", "r1", "r5", "r22", "y"])
    dev = df[df.d.astype(str) < R.SPLIT]
    A = np.c_[np.ones(len(dev)), dev[["r1", "r5", "r22"]].to_numpy()]
    beta = np.linalg.lstsq(A, dev["y"].to_numpy(), rcond=None)[0]
    df["f"] = np.c_[np.ones(len(df)), df[["r1", "r5", "r22"]].to_numpy()] @ beta
    out = {}
    for r in df.itertuples():
        day = m.days[r.d]
        st, sp = straddle(m, day, B5(T(9, 20)))
        if not st:
            continue
        iv_day = st / (0.8 * sp * math.sqrt(day.dte + 1))
        out[r.d] = r.f / iv_day
    return out


def sig_harrv(m, X, thr, scores):
    b = B5(T(9, 20))
    return {d: [(b, "CE", {}), (b, "PE", {})] for d, s in scores.items() if s >= thr}


def sig_trend_vwap(m, X):
    out, ds = {}, m.dates
    for i, d in enumerate(ds):
        if i < 21:
            continue
        cl = [X[ds[j]]["cl"] for j in range(i - 20, i)]
        sma20, sma5, last = np.mean(cl), np.mean(cl[-5:]), cl[-1]
        bull, bear = last > sma20 and sma5 > sma20, last < sma20 and sma5 < sma20
        if not (bull or bear):
            continue
        s = m.days[d].spot
        for b in range(B5(T(10, 0)), B5(T(14, 0)) + 1):
            lo, hi, c, vw = s["low"][b], s["high"][b], s["close"][b], s["vwap"][b]
            if c != c or vw != vw:
                continue
            if bull and lo <= vw < c:
                out[d] = [(b, "CE", {})]
                break
            if bear and hi >= vw > c:
                out[d] = [(b, "PE", {})]
                break
    return out


# ------------------------------------------------------------------ task building
SIGS, XS = {}, {}


def add(key, fn):
    SIGS[key] = {i: fn(R.M5[i], XS[i]) for i in R.M5}


def strip(s):
    return {i: {d: [(b, sd) for b, sd, _ in v] for d, v in x.items()} for i, x in s.items()}


def tasks(fam):
    t = []

    def prem(key, label=None, extra=None):
        for sl, ex, itm in PREM_EXITS:
            t.append(("prem", key, {"sl": sl, "itm": itm, "ex": ex, **EXITS[ex], **(extra or {})}, label or key))

    if fam.startswith("pani_ema"):
        for maxn in (1, 2, 4):
            if fam in ("pani_ema_sell", "pani_ema_both"):
                add(f"sell n{maxn}", lambda m, X, n=maxn: sig_pani_sell(m, X, n))
            if fam in ("pani_ema_buy", "pani_ema_both"):
                add(f"buy n{maxn}", lambda m, X, n=maxn: sig_pani_buy(m, X, n))
            if fam == "pani_ema_both":
                key = f"both n{maxn}"
                SIGS[key] = {i: {d: sorted(SIGS[f'sell n{maxn}'][i].get(d, []) + SIGS[f'buy n{maxn}'][i].get(d, []))
                                 for d in set(SIGS[f'sell n{maxn}'][i]) | set(SIGS[f'buy n{maxn}'][i])} for i in R.M5}
                keys = [key]
            else:
                keys = [f"{'sell' if fam == 'pani_ema_sell' else 'buy'} n{maxn}"]
            for key in keys:
                for rr, itm, psl in itertools.product([2, 3, 4, None], [0, 1], [None, 0.4]):
                    t.append(("index", key, {"rr": rr, "itm": itm, "prem_sl": psl, "ex": f"index 1:{rr}" if rr else "index stop, hold"}, key))
                prem(key)
    elif fam == "pani_ib":
        for filt in ("all", "narrow"):
            key = f"ib {filt}"
            add(key, lambda m, X, f=filt: sig_ib(m, X, f))
            for stop, tgt, itm in itertools.product(["mid", "opp"], [1.0, None], [0, 1]):
                t.append(("ib", key, {"stop": stop, "tgt": tgt, "itm": itm, "ex": f"stop {stop}, target {tgt}"}, key))
            prem(key)
    elif fam == "pani_zero":
        for filt in ("all", "cheap_straddle"):
            key = f"zero {filt}"
            add(key, lambda m, X, f=filt: sig_zero(m, X, f))
            for otm, sl, ex in itertools.product([1, 2, 3, 4], [0.3, 0.5], ["plain", "tgt100", "trail_wide"]):
                t.append(("prem", key, {"sl": sl, "itm": -otm, "ex": ex, **EXITS[ex]}, key))
            for otm, sl in itertools.product([1, 2, 3, 4], [0.3, 0.5]):
                t.append(("prem", key, {"sl": sl, "itm": -otm, "ex": "tgt200", "trail_after": 9, "trail": 0, "tp": 2.0}, key))
                t.append(("prem", key, {"sl": sl, "itm": -otm, "ex": "tgt300", "trail_after": 9, "trail": 0, "tp": 3.0}, key))
    elif fam == "intraday_mom":
        for thr, tin in itertools.product([0.0, 0.002, 0.005], [T(14, 30), T(14, 45), T(15, 0)]):
            key = f"imom thr{thr} {tin:%H:%M}"
            add(key, lambda m, X, a=thr, b=tin: sig_intraday_mom(m, X, a, b))
            for sl, itm in itertools.product([0.15, 0.25, 0.4], [0, 1]):
                t.append(("prem", key, {"sl": sl, "itm": itm, "ex": "plain to 15:25", "trail_after": 9, "trail": 0, "exit": T(15, 25)}, key))
    elif fam == "nr7_orb":
        for n in (4, 7):
            key = f"NR{n} orb15"
            add(key, lambda m, X, k=n: sig_nr_orb(m, X, k))
            prem(key)
    elif fam == "gex":
        for x, days in itertools.product([0.1, 0.2], ["all", "non_exp"]):
            base = f"prem-mom5 x{x} {days}"
            add(base, lambda m, X, a=x, dd=days: sig_prem_mom5(m, X, a, dd))
        add("orb15", lambda m, X: {d: [(b, sd, {}) for b, sd in v] for d, v in buysignals.signals_for(m, "orb15").items()})
        gx = {i: {d: gex_sign(R.M5[i], R.M5[i].days[d]) for d in R.M5[i].dates} for i in R.M5}
        for base in [k for k in list(SIGS) if k.startswith("prem-mom5") or k == "orb15"]:
            for sgn, lab in ((-1, "short gamma"), (1, "long gamma")):
                key = f"{base} | {lab}"
                SIGS[key] = {i: {d: v for d, v in SIGS[base][i].items() if gx[i].get(d) == sgn} for i in R.M5}
                prem(key)
    elif fam == "imove":
        for k_, until in itertools.product([0.3, 0.5, 0.75], [T(11, 30), T(13, 0), T(14, 0)]):
            key = f"imove k{k_} by {until:%H:%M}"
            add(key, lambda m, X, a=k_, b=until: sig_imove(m, X, a, b))
            prem(key)
    elif fam == "vol_surge":
        for ratio, mv in itertools.product([1.5, 2.0, 3.0], [0.0005, 0.001, 0.002]):
            key = f"volsurge r{ratio} mv{mv}"
            add(key, lambda m, X, a=ratio, b=mv: sig_vol_surge(m, X, a, b))
            prem(key)
    elif fam == "harrv":
        sc = {i: harrv_scores(R.M5[i], XS[i]) for i in R.M5}
        for thr in (0.8, 1.0, 1.2, 1.5):
            key = f"harrv ≥{thr}"
            SIGS[key] = {i: sig_harrv(R.M5[i], XS[i], thr, sc[i]) for i in R.M5}
            for sl, ex in itertools.product([0.2, 0.3, 0.5, 0.99], ["plain", "trail", "trail_wide"]):
                t.append(("prem", key, {"sl": sl, "itm": 0, "ex": ex, **EXITS[ex]}, key))
    elif fam == "trend_vwap":
        add("trend+vwap", sig_trend_vwap)
        prem("trend+vwap")
    return t


def job(task):
    mode, key, p, label = task
    s = SIGS[key]
    if mode == "prem":
        df = R.run_trades("buy", p, strip(s), 1)
    else:
        rows = []
        for idx, m in R.M5.items():
            for d, hits in s[idx].items():
                day = m.days[d]
                for b, side, info in hits:
                    if mode == "index":
                        risk = info["risk"]
                        if not risk or risk <= 0:
                            continue
                        tgt = None if p["rr"] is None else (info["ref"] + p["rr"] * risk if side == "CE" else info["ref"] - p["rr"] * risk)
                        r = index_trade(m, day, b, side, info["stop"], tgt, p["itm"], prem_sl=p["prem_sl"])
                    else:  # ib
                        hi, lo = info["hi"], info["lo"]
                        stop = (hi + lo) / 2 if p["stop"] == "mid" else (lo if side == "CE" else hi)
                        tgt = None if p["tgt"] is None else (hi + p["tgt"] * (hi - lo) if side == "CE" else lo - p["tgt"] * (hi - lo))
                        r = index_trade(m, day, b, side, stop, tgt, p["itm"])
                    if r:
                        r["index"] = idx
                        rows.append(r)
        df = pd.DataFrame(rows)
    return label, p, R.views(df)


def report(fam, res):
    lines = [f"\n######## {fam}: {len(res)} settings × 3 day views"]
    passed = [(k, p, v, r[v]) for k, p, r in res for v in r if R.dev_pass(r[v])]
    tp = [x[3]["test"].get("pf") or 0 for x in passed]
    lines.append(f"  {len(passed)} pass the pre-2024 screen" + (f"; their 2024–26 PF median {np.median(tp):.2f}, share > 1.0 {np.mean([x > 1 for x in tp]):.0%}, "
                                                                 f"share > 1.2 {np.mean([x > 1.2 for x in tp]):.0%}" if passed else ""))
    for k, p, v, r in sorted(passed, key=lambda x: -(x[3]["test"].get("pf") or 0))[:8]:
        lines.append(f"     {v:8s} {k} | {p.get('ex')} sl{p.get('sl', p.get('prem_sl'))} itm{p.get('itm')} | DEV pf {r['dev']['pf']} n{r['dev']['n']} | "
                     f"TEST pf {r['test'].get('pf')} n{r['test'].get('n')} net {r['test'].get('net')} dd {r['test'].get('dd')} idx {r['test_idx']} yrs {r['test'].get('years')}")
    best_all = sorted([(k, p, v, r[v]) for k, p, r in res for v in r if r[v]["dev"].get("n", 0) >= 60],
                      key=lambda x: -(x[3]["dev"].get("pf") or 0))[:3]
    for k, p, v, r in best_all:
        lines.append(f"     best on 2021–23 regardless of screen: {v} {k} | {p.get('ex')} | DEV pf {r['dev']['pf']} n{r['dev']['n']} {r['dev']['years']} | TEST pf {r['test'].get('pf')} n{r['test'].get('n')}")
    s = "\n".join(lines)
    print(s, flush=True)
    with open("research/buy_research3.txt", "a") as f:
        f.write(s + "\n")


FAMS = ["pani_ema_sell", "pani_ema_buy", "pani_ema_both", "pani_ib", "pani_zero", "intraday_mom", "nr7_orb", "gex", "imove",
        "vol_surge", "harrv", "trend_vwap"]

if __name__ == "__main__":
    R._init()
    for i in R.M5:
        XS[i] = prep(R.M5[i])
    fams = FAMS if sys.argv[1] == "all" else sys.argv[1:]
    for fam in fams:
        SIGS.clear()
        T_ = tasks(fam)
        n_sig = {k: sum(len(v) for x in s.values() for v in x.values()) for k, s in SIGS.items()}
        print(f"{fam}: {len(T_)} settings; signals per set (all days, both indices): min {min(n_sig.values())}, max {max(n_sig.values())}", flush=True)
        with Pool(2) as pool:
            res = list(pool.imap_unordered(job, T_, chunksize=2))
        json.dump([[k, p, r] for k, p, r in res], open(f"/tmp/br3_{fam}.json", "w"), default=str)
        report(fam, res)
