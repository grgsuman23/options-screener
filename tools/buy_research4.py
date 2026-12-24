"""Intraday option buying, round 4 (developer tool). Same data, costs and split as round 3:
settings chosen before 2024 (NIFTY 2021-05→2023 + SENSEX 2023), judged on 2024–26. Includes a PLACEBO family
(random entries at the same times) to show how many settings pass by luck alone.

  noise       Zarattini-Aziz-Barbon noise area: index leaves open ± k × 14-day average move for that time of day
  orb5        first 5-minute candle direction (Zarattini-Aziz)
  st_index    Supertrend flip on the index          ema_adx    9/21 EMA cross with a trending-day filter
  st_prem     Supertrend on the option's own chart  vwap_prem  option price crossing above its own VWAP
  cpr         narrow CPR day, break of the CPR/previous-day level
  open_hl     open = low / open = high after 15 minutes
  fade        stretched move from VWAP (in ATRs), buy the reversal   gapfade    fade the opening gap
  maxpain     expiry afternoon, buy toward max pain
  bnf         NIFTY/SENSEX 15-minute range break confirmed by Bank Nifty
  backspread  sell 1 ATM, buy 2 OTM in the direction of the 15-minute range break
  strangle    long OTM strangle on expiry day        placebo    random side and time
"""
from __future__ import annotations
import datetime as dt, itertools, json, sys
from multiprocessing import Pool
from pathlib import Path
import numpy as np, pandas as pd
sys.path.insert(0, str(Path(__file__).resolve().parent.parent)); sys.path.insert(0, str(Path(__file__).resolve().parent))
import research_1min as R, buy_research3 as Q  # noqa: E402
from scanner import buysignals, realbt  # noqa: E402
B5, T, EXITS = R._bar5, Q.T, R.EXITS
IX = B5(T(15, 15)); LAST = B5(T(14, 30))
SIGS, XS, BNF = {}, {}, {}


def supertrend(h, l, c, n, k):
    N = len(c); d = np.zeros(N, int); atr = np.nan; up = dn = np.nan; cur = 0
    for i in range(N):
        if c[i] != c[i] or h[i] != h[i]:
            d[i] = cur; continue
        pc = c[i-1] if i and c[i-1] == c[i-1] else c[i]
        tr = max(h[i]-l[i], abs(h[i]-pc), abs(l[i]-pc))
        atr = tr if atr != atr else atr + (tr-atr)/n
        mid = (h[i]+l[i])/2; u, w = mid+k*atr, mid-k*atr
        up = u if up != up or u < up or pc > up else up
        dn = w if dn != dn or w > dn or pc < dn else dn
        if cur >= 0 and c[i] < dn: cur = -1; up = u
        elif cur <= 0 and c[i] > up: cur = 1; dn = w
        d[i] = cur
    return d


def flips(d, lo, hi, maxn):
    """(entry bar, side, exit bar = next opposite flip) from a direction series."""
    f = [i for i in range(1, len(d)) if d[i] != d[i-1] and d[i] != 0]
    out = []
    for j, i in enumerate(f):
        if lo <= i <= hi:
            out.append((i, "CE" if d[i] > 0 else "PE", {"xb": min(f[j+1] if j+1 < len(f) else IX, IX)}))
        if len(out) >= maxn: break
    return out


def s_noise(m, X, k, every):
    out, hist = {}, []
    for d in m.dates:
        s = m.days[d].spot; op, c = s["open"][0], s["close"]
        mv = np.abs(c/op-1)
        if len(hist) >= 14 and op == op:
            sg = np.nanmean(hist[-14:], axis=0); pc = X[pd_]["cl"]
            hi, lo = max(op, pc)*(1+k*sg), min(op, pc)*(1-k*sg); vw = s["vwap"]; pos = None
            for b in range(5, LAST+1):
                if (b+1) % every or c[b] != c[b]: continue
                sd = "CE" if c[b] > hi[b] else "PE" if c[b] < lo[b] else None
                if sd:
                    xb = IX
                    for j in range(b+every, IX, every):
                        if c[j] == c[j] and ((sd == "CE" and c[j] < max(hi[j], vw[j])) or (sd == "PE" and c[j] > min(lo[j], vw[j]))): xb = j; break
                    out[d] = [(b, sd, {"xb": xb})]; break
        hist.append(mv); pd_ = d
    return out


def s_orb5(m, X, mn):
    out = {}
    for d in m.dates:
        s = m.days[d].spot; o, c = s["open"][0], s["close"][0]
        if o == o and c == c and abs(c/o-1) >= mn: out[d] = [(0, "CE" if c > o else "PE", {"xb": IX})]
    return out


def s_st(m, X, n, k, maxn):
    cat = {f: np.concatenate([m.days[d].spot[f] for d in m.dates]) for f in ("high", "low", "close")}
    D = supertrend(cat["high"], cat["low"], cat["close"], n, k).reshape(len(m.dates), 75)
    return {d: v for i, d in enumerate(m.dates) if (v := flips(D[i], 3, LAST, maxn))}


def s_ema(m, X, thr, maxn):
    c = np.concatenate([pd.Series(m.days[d].spot["close"]).ffill().bfill().to_numpy() for d in m.dates])
    g = np.sign(Q.ema(c, 9)-Q.ema(c, 21)).astype(int).reshape(len(m.dates), 75); out = {}
    for i, d in enumerate(m.dates):
        s = m.days[d].spot
        v = [x for x in flips(g[i], 6, LAST, 99) if abs(s["close"][x[0]]-s["vwap"][x[0]]) >= thr*s["atr"][x[0]]
             and (s["close"][x[0]] > s["vwap"][x[0]]) == (x[1] == "CE")][:maxn]
        if v: out[d] = v
    return out


def s_prem(m, X, kind, a, maxn):
    out = {}
    for d in m.dates:
        day = m.days[d]; sp = day.spot["close"][1]
        if sp != sp or (k := day.k(round(sp/m.step)*m.step)) is None: continue
        hits = []
        for t, sd in ((0, "CE"), (1, "PE")):
            h, l, c = (day.px[f][t, k] for f in "hlc")
            if kind == "st":
                hits += [(b, sd, i) for b, z, i in flips(supertrend(h, l, c, 10, a), 6, LAST, 99) if z == "CE"]
            else:
                v = np.nan_to_num(day.px["v"][t, k]); vw = np.nancumsum((h+l+c)/3*v)/np.maximum(np.cumsum(v), 1)
                for b in range(6, LAST+1):
                    if c[b-1] <= vw[b-1] and c[b] > vw[b]*(1+a):
                        xb = next((j for j in range(b+1, IX) if c[j] < vw[j]), IX); hits.append((b, sd, {"xb": xb}))
        if hits: out[d] = sorted(hits, key=lambda x: x[0])[:maxn]
    return out


def s_cpr(m, X, narrow):
    out, w = {}, []
    for d in m.dates:
        s = m.days[d].spot; tc, bc = s["cpr_top"][0], s["cpr_bot"][0]
        if tc != tc: continue
        x = abs(tc-bc)/s["close"][2]; ok = len(w) >= 20 and x < np.quantile(w[-60:], narrow); w.append(x)
        if not ok: continue
        hi, lo = max(tc, bc, np.nanmax(s["high"][:3])), min(tc, bc, np.nanmin(s["low"][:3]))
        for b in range(3, B5(T(13, 0))+1):
            c = s["close"][b]
            if c > hi or c < lo: out[d] = [(b, "CE" if c > hi else "PE", {"xb": IX})]; break
    return out


def s_openhl(m, X, tol):
    out = {}
    for d in m.dates:
        s = m.days[d].spot; o, h, l, c = s["open"][0], np.nanmax(s["high"][:3]), np.nanmin(s["low"][:3]), s["close"][2]
        if o-l <= tol*o and c > o: out[d] = [(2, "CE", {"xb": IX})]
        elif h-o <= tol*o and c < o: out[d] = [(2, "PE", {"xb": IX})]
    return out


def s_fade(m, X, k, maxn):
    out = {}
    for d in m.dates:
        s = m.days[d].spot; c, vw, at = s["close"], s["vwap"], s["atr"]; hits, nxt = [], 0
        for b in range(6, LAST+1):
            z, z0 = (c[b]-vw[b])/at[b], (c[b-1]-vw[b-1])/at[b-1]
            if b < nxt or z != z or z0 != z0 or abs(z0) < k or abs(z) >= abs(z0) or z*z0 < 0: continue
            sd = "PE" if z0 > 0 else "CE"
            xb = next((j for j in range(b+1, IX) if (c[j]-vw[j])*z0 <= 0), IX); hits.append((b, sd, {"xb": xb})); nxt = xb+1
            if len(hits) >= maxn: break
        if hits: out[d] = hits
    return out


def s_gapfade(m, X, g):
    out = {}; p = None
    for d in m.dates:
        s = m.days[d].spot
        if p:
            pc = X[p]["cl"]; gap = s["open"][0]/pc-1; c = s["close"][2]
            if gap >= g and c < s["open"][0] or gap <= -g and c > s["open"][0]:
                sd = "PE" if gap > 0 else "CE"
                xb = next((j for j in range(3, IX) if (s["close"][j] <= pc if gap > 0 else s["close"][j] >= pc)), IX); out[d] = [(2, sd, {"xb": xb})]
        p = d
    return out


def s_maxpain(m, X, t, dist):
    out = {}; b = B5(t)
    for d in m.dates:
        day = m.days[d]
        if day.dte: continue
        sp = day.spot["close"][b]; oi = np.nan_to_num(day.px["oi"][:, :, b]); K = np.asarray(day.strikes, float)
        if sp != sp or oi.sum() <= 0: continue
        pain = [(oi[0]*np.maximum(s-K, 0)).sum()+(oi[1]*np.maximum(K-s, 0)).sum() for s in K]; mp = K[int(np.argmin(pain))]
        if abs(mp/sp-1) >= dist: out[d] = [(b, "CE" if mp > sp else "PE", {"xb": IX})]
    return out


def s_bnf(m, X, n, mx):
    out = {}
    for d in m.dates:
        s = m.days[d].spot; z = BNF.get(d)
        if z is None: continue
        hi, lo, zh, zl = np.nanmax(s["high"][:n]), np.nanmin(s["low"][:n]), np.nanmax(z["high"][:n]), np.nanmin(z["low"][:n])
        for b in range(n, B5(mx)+1):
            c, y = s["close"][b], z["close"][b]
            if c > hi and y > zh: out[d] = [(b, "CE", {"xb": IX})]; break
            if c < lo and y < zl: out[d] = [(b, "PE", {"xb": IX})]; break
    return out


def s_placebo(m, X, seed):
    r = np.random.default_rng(seed); return {d: [(int(r.integers(1, LAST)), "CE" if r.random() < .5 else "PE", {"xb": IX})] for d in m.dates}


def s_b920(m, X):
    return {d: [(0, "CE", {"xb": IX}), (0, "PE", {"xb": IX})] for d in m.dates if m.days[d].dte == 0}


def add(key, fn): SIGS[key] = {i: fn(R.M5[i], XS[i]) for i in R.M5}


def tasks(fam):
    P = itertools.product; t = []
    if fam == "noise":
        for k, e in P([.75, 1, 1.25, 1.5], [3, 6]): add(f"noise k{k} every{e*5}m", lambda m, X: s_noise(m, X, k, e))
    elif fam == "orb5":
        for a in (0, .001, .002): add(f"orb5 min{a}", lambda m, X: s_orb5(m, X, a))
    elif fam == "st_index":
        for (n, k), x in P([(10, 2), (10, 3), (7, 3), (14, 4)], [1, 2]): add(f"st {n},{k} max{x}", lambda m, X: s_st(m, X, n, k, x))
    elif fam == "ema_adx":
        for a, x in P([0, 1, 2], [1, 2]): add(f"ema9/21 dist{a}atr max{x}", lambda m, X: s_ema(m, X, a, x))
    elif fam == "st_prem":
        for a, x in P([2, 3, 4], [1, 2]): add(f"prem-st k{a} max{x}", lambda m, X: s_prem(m, X, "st", a, x))
    elif fam == "vwap_prem":
        for a, x in P([0, .03, .08], [1, 2]): add(f"prem-vwap +{a} max{x}", lambda m, X: s_prem(m, X, "vw", a, x))
    elif fam == "cpr":
        for a in (.25, .5): add(f"cpr narrow{a}", lambda m, X: s_cpr(m, X, a))
    elif fam == "open_hl":
        for a in (0, .0003, .0008): add(f"open=hl tol{a}", lambda m, X: s_openhl(m, X, a))
    elif fam == "fade":
        for a, x in P([3, 4, 6], [1, 3]): add(f"fade {a}atr max{x}", lambda m, X: s_fade(m, X, a, x))
    elif fam == "gapfade":
        for a in (.002, .004, .007): add(f"gapfade {a}", lambda m, X: s_gapfade(m, X, a))
    elif fam == "maxpain":
        for h, a in P([T(11, 0), T(12, 30), T(13, 30), T(14, 15)], [.001, .003]): add(f"maxpain {h:%H:%M} dist{a}", lambda m, X: s_maxpain(m, X, h, a))
    elif fam == "bnf":
        for n, h in P([3, 6], [T(11, 0), T(14, 0)]): add(f"bnf range{n*5}m by{h:%H:%M}", lambda m, X: s_bnf(m, X, n, h))
    elif fam == "placebo":
        for a in range(20): add(f"random seed{a}", lambda m, X: s_placebo(m, X, a))
    elif fam == "strangle":
        add("strangle 09:20", s_b920)
        return [("prem", "strangle 09:20", {"sl": sl, "itm": -o, "ex": ex, **EXITS[ex]}) for sl, o, ex in P([.2, .3, .5], [1, 2, 3, 4], ["plain", "trail_wide"])]
    elif fam == "backspread":
        add("orb15", lambda m, X: {d: [(b, s, {}) for b, s in v] for d, v in buysignals.signals_for(m, "orb15").items()})
        return [("back", "orb15", {"w": w, "sl": sl, "ex": f"1x2 width{w}"}) for w, sl in P([2, 3, 4, 6], [.01, .02, 9])]
    for key in SIGS:
        t += [("prem", key, {"sl": sl, "itm": i, "ex": ex, **EXITS[ex]}) for sl, ex, i in Q.PREM_EXITS]
        if fam != "placebo" and any(i.get("xb", IX) != IX for s in SIGS[key].values() for v in s.values() for _, _, i in v):
            t += [("xbar", key, {"sl": sl, "itm": i, "ex": "model's own exit"}) for sl, i in P([.25, .4, .99], [0, 1])]
    return t


def xtrade(m, day, b, side, info, p):
    """Premium stop minute by minute until the model's own exit bar (1-minute market)."""
    e_min = R.to1(info["xb"]); q = dt.time((556+e_min)//60, (556+e_min) % 60)
    return realbt.buy_option(m, day, {"sl": p["sl"], "itm": p["itm"], "trail_after": 9, "trail": 0, "exit": q}, R.to1(b), side)


def back(m, day, b, side, p):
    sp = day.spot["close"][b]
    if sp != sp: return None
    t, g = (0, 1) if side == "CE" else (1, -1); a = round(sp/m.step)*m.step; k0, k1 = day.k(a), day.k(a+g*p["w"]*m.step)
    if k0 is None or k1 is None: return None
    c0, c1 = day.px["c"][t, k0], day.px["c"][t, k1]; q = m.lot(day.date); v = 2*c1-c0; xb = IX
    if v[b] != v[b] or c1[b] < 1: return None
    for j in range(b+1, IX):
        if v[j] == v[j] and v[b]-v[j] >= p["sl"]*sp/10: xb = j; break
    if v[xb] != v[xb]: return None
    gross = (v[xb]-v[b])*q; L = realbt.leg_cost
    cost = L(m.cfg, m.exchange, c0[xb], c0[b], q)+L(m.cfg, m.exchange, c1[b], c1[xb], 2*q)
    return {"date": str(day.date), "dte": day.dte, "gross": gross, "cost": cost, "net": gross-cost, "margin": p["w"]*m.step*q}


def job(z):
    mode, key, p = z; s = SIGS[key]
    if mode == "prem": df = R.run_trades("buy", p, Q.strip(s), 1)
    else:
        rows = []; MK = R.M1 if mode == "xbar" else R.M5
        with R.resolution(1 if mode == "xbar" else 5):
            for i, m in MK.items():
                for d, hits in s[i].items():
                    if d not in m.days: continue
                    for b, sd, info in hits:
                        r = xtrade(m, m.days[d], b, sd, info, p) if mode == "xbar" else back(m, m.days[d], b, sd, p)
                        if r: r["index"] = i; rows.append(r)
        df = pd.DataFrame(rows)
    return key, p, R.views(df)


FAMS = ["placebo", "noise", "orb5", "st_index", "ema_adx", "st_prem", "vwap_prem", "cpr", "open_hl", "fade", "gapfade", "maxpain", "bnf", "backspread", "strangle"]
if __name__ == "__main__":
    R._init()
    for i in R.M5: XS[i] = Q.prep(R.M5[i])
    bn = pd.read_csv("data/history/BANKNIFTY_5m_long.csv.gz", parse_dates=["ts"]); bn = bn[bn.ts >= "2021-05-01"]
    bn["b"] = (bn.ts.dt.hour*60+bn.ts.dt.minute-555)//5; bn = bn[(bn.b >= 0) & (bn.b < 75)]
    for d, g in bn.groupby(bn.ts.dt.date):
        BNF[d] = {f: np.full(75, np.nan) for f in ("high", "low", "close")}
        for f in BNF[d]: BNF[d][f][g.b] = g[f]
    out = open("research/buy_research4.txt", "w")
    for fam in (FAMS if sys.argv[1] == "all" else sys.argv[1:]):
        SIGS.clear(); TT = tasks(fam)
        with Pool(2) as pool: res = list(pool.imap_unordered(job, TT, chunksize=4))
        json.dump(res, open(f"/tmp/br4_{fam}.json", "w"), default=float)
        ps = [(k, p, v, r[v]) for k, p, r in res for v in r if R.dev_pass(r[v])]; tp = [x[3]["test"].get("pf") or 0 for x in ps]
        nv = sum(len(r) for _, _, r in res)
        L = [f"\n## {fam}: {len(TT)} settings, {nv} setting-views, {len(ps)} pass pre-2024 ({len(ps)/max(nv,1):.1%})" + (f"; 2024-26 PF median {np.median(tp):.2f}, >1: {np.mean(np.array(tp)>1):.0%}, >1.2: {np.mean(np.array(tp)>1.2):.0%}" if ps else "")]
        for k, p, v, r in sorted(ps, key=lambda x: -x[3]["dev"]["pf"])[:6]:
            a, b = r["dev"], r["test"]
            L.append(f"  {v:7s} {k} | {p['ex']} sl{p['sl']} itm{p.get('itm')} | DEV {a['pf']:.2f} n{a['n']} | TEST {b.get('pf') or 0:.2f} n{b.get('n')} net {b.get('net')} dd {b.get('dd')} N {r['test_idx']['NIFTY'] or 0:.2f} S {r['test_idx']['SENSEX'] or 0:.2f} {b.get('years')}")
        s = "\n".join(L); print(s, flush=True); out.write(s+"\n"); out.flush()
