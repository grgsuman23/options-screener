"""Round 6 (developer tool): the two "unicorn" setups. Same data, costs and split as earlier rounds.
  ict   ICT Unicorn: liquidity sweep → structure break → breaker block overlapping a fair value gap → buy the retest
  sall  Amrit Sall ("The Unicorn Sniper", Unknown Market Wizards) mechanical proxy: scheduled event → trade the
        reaction, exit if the index gives the whole move back, else hold. His own trades are discretionary.
"""
from __future__ import annotations
import datetime as dt, itertools, sys
from multiprocessing import Pool
import numpy as np, pandas as pd
import research_1min as R, buy_research3 as Q
from scanner import realbt
B5, T, EXITS = R._bar5, Q.T, R.EXITS; P = itertools.product
SIGS = {}


def pivots(x, L, high):
    """index of confirmed swing points (strictly highest/lowest of ±L bars)"""
    s = pd.Series(x if high else -x); w = s.rolling(2*L+1, center=True).max()
    return np.where((s == w).to_numpy())[0]


def bull(o, h, l, c, L, day0, n, retest, wait):
    """Bullish unicorns on one continuous series. Returns [(entry bar, stop level)]. Uses only bars ≤ entry bar."""
    PH, PL = pivots(h, L, True), pivots(l, L, False); out = []; used = set()
    for iB in PH:
        a = PL[(PL < iB)]
        if not len(a): continue
        A = l[a[-1]]; lo, iC = np.inf, None
        for i in range(iB+1, min(iB+1+n, len(c))):
            if l[i] < lo: lo, iC = l[i], i
            if c[i] > h[iB]: break
        else: continue
        if i < iB+L+1 or lo >= A or iC is None or iC >= i or day0[iC] != day0[i]: continue
        up = [j for j in range(iB+1, max(a[-1], iB-6), -1) if c[j] > o[j]]
        if not up: continue
        k = up[0]; bl, bh = l[k], h[k]; z = None
        for j in range(iC+2, min(i+2, len(c))):                       # gap from the displacement leg
            if day0[j] != day0[j-2] or not l[j] > h[j-2]: continue
            g0, g1 = max(bl, h[j-2]), min(bh, l[j])
            if g1 > g0 and (z is None or g1 > z[1]): z = (g0, g1, j)
        if z is None: continue
        for e in range(max(i, z[2])+1, min(i+1+wait, len(c))):
            if day0[e] != day0[i] or c[e] < bl: break
            if l[e] <= z[1] and (not retest or c[e] > z[0]):
                if (e, iC) not in used: used.add((e, iC)); out.append((e, bl if retest else lo, lo))
                break
    return out


def ict(m, X, tf, L, hours, trend):
    f = {k: np.concatenate([pd.Series(m.days[d].spot[k]).ffill().bfill().to_numpy() for d in m.dates]) for k in ("open", "high", "low", "close")}
    nb = 75//tf; r = lambda a: a.reshape(-1, tf)
    o, h, l, c = r(f["open"])[:, 0], r(f["high"]).max(1), r(f["low"]).min(1), r(f["close"])[:, -1]
    day0 = np.repeat(np.arange(len(m.dates)), nb); S = {}
    for sgn, sd in ((1, "CE"), (-1, "PE")):
        z = bull(o, h, l, c, L, day0, 60, True, 24//tf+6) if sgn > 0 else bull(-o, -l, -h, -c, L, day0, 60, True, 24//tf+6)
        for e, bl, lo in z:
            d = m.dates[day0[e]]; b = (e % nb)*tf+tf-1
            if not B5(T(9, 25)) <= b <= B5(hours): continue
            if trend:
                i = day0[e]
                if i < 6: continue
                up = X[m.dates[i-1]]["cl"] > np.mean([X[m.dates[j]]["cl"] for j in range(i-6, i-1)])
                if up != (sd == "CE"): continue
            S.setdefault(d, []).append((b, sd, {"brk": sgn*bl, "ext": sgn*lo, "px": f["close"][day0[e]*75+b]}))
    return {d: sorted(v, key=lambda x: x[0])[:2] for d, v in S.items()}


def job(z):
    mode, key, p = z; s = SIGS[key]
    if mode == "prem": return key, p, R.views(R.run_trades("buy", p, Q.strip(s), 1))
    rows = []
    for i, m in R.M5.items():
        for d, hits in s[i].items():
            for b, sd, x in hits:
                stop = x[p["stop"]]; risk = abs(x["px"]-stop)
                if risk <= 0: continue
                tg = None if p["rr"] is None else x["px"]+(1 if sd == "CE" else -1)*p["rr"]*risk
                q = Q.index_trade(m, m.days[d], b, sd, stop, tg, p["itm"])
                if q: q["index"] = i; rows.append(q)
    return key, p, R.views(pd.DataFrame(rows))


RBI = """2021-06-04 2021-08-06 2021-10-08 2021-12-08 2022-02-10 2022-04-08 2022-06-08 2022-08-05 2022-09-30 2022-12-07 2023-02-08 2023-04-06
2023-06-08 2023-08-10 2023-10-06 2023-12-08 2024-02-08 2024-04-05 2024-06-07 2024-08-08 2024-10-09 2024-12-06 2025-02-07 2025-04-09 2025-06-06
2025-08-06 2025-10-01 2025-12-05 2026-02-06 2026-04-08 2026-06-05""".split()
EV = {**{d: T(10, 0) for d in RBI}, "2022-05-04": T(14, 0), **{d: T(11, 0) for d in "2022-02-01 2023-02-01 2024-02-01 2024-07-23 2025-02-01 2026-02-01".split()},
      "2022-03-10": T(9, 20), "2022-12-08": T(9, 20), "2024-06-04": T(9, 20)}


def sall(m, wait, mv, itm, ev):
    rows = []
    for d in m.dates:
        t0 = ev(str(d))
        if t0 is None: continue
        s = m.days[d].spot; b0 = B5(t0); b = b0+wait; p0, px = s["close"][b0], s["close"][b]
        if p0 != p0 or px != px or abs(px/p0-1) < mv: continue
        sd = "CE" if px > p0 else "PE"
        q = Q.index_trade(m, m.days[d], b, sd, p0, None, itm)
        if q: q["index"] = m.index; rows.append(q)
    return pd.DataFrame(rows)


if __name__ == "__main__":
    R._init(); XS = {i: Q.prep(R.M5[i]) for i in R.M5}; L_ = []
    def say(x): print(x, flush=True); L_.append(x)
    TT = []
    for tf, L, h, tr in P([1, 3], [2, 3, 5], [T(11, 30), T(14, 30)], [0, 1]):
        key = f"{tf*5}m swing{L} to{h:%H:%M}{' trend' if tr else ''}"; SIGS[key] = {i: ict(R.M5[i], XS[i], tf, L, h, tr) for i in R.M5}
        TT += [("idx", key, {"stop": s, "rr": r, "itm": q, "ex": f"stop {s} target {r}R"}) for s, r, q in P(["brk", "ext"], [2, 3, None], [0, 1])]
        TT += [("prem", key, {"sl": sl, "itm": q, "ex": ex, **EXITS[ex]}) for sl, ex, q in Q.PREM_EXITS]
    say("ICT unicorn signals per setting (both indices): " + str({k: sum(len(v) for x in s.values() for v in x.values()) for k, s in SIGS.items()}))
    with Pool(2) as pool: res = list(pool.imap_unordered(job, TT, chunksize=4))
    A = [(k, p, v, r[v]) for k, p, r in res for v in r]; ok = [x for x in A if R.dev_pass(x[3])]
    big = [x[3]["test"]["pf"] for x in A if x[2] == "all" and x[3]["test"].get("n", 0) >= 60 and x[3]["test"]["pf"]]
    say(f"{len(TT)} settings, {len(ok)}/{len(A)} pass before 2024. All settings, all days, 2024-26 PF: median {np.median(big):.2f}, best {max(big):.2f}, share>1 {np.mean(np.array(big)>1):.0%}")
    f = lambda x: f"{x[2]:7s} {x[0]} | {x[1]['ex']} itm{x[1]['itm']} sl{x[1].get('sl')} | DEV {x[3]['dev'].get('pf')} n{x[3]['dev'].get('n')} | TEST {x[3]['test'].get('pf')} n{x[3]['test'].get('n')} win {x[3]['test'].get('win')} net {x[3]['test'].get('net')} dd {x[3]['test'].get('dd')} {x[3]['test_idx']} {x[3]['test'].get('years')}"
    for x in sorted(ok, key=lambda x: -x[3]["dev"]["pf"])[:10]: say("  PASS " + f(x))
    for x in sorted([x for x in A if x[3]["dev"].get("n", 0) >= 60], key=lambda x: -(x[3]["dev"]["pf"] or 0))[:4]: say("  best on 2021-23: " + f(x))
    say("\nSALL proxy, NIFTY (events: RBI, Budget, election counting)")
    m = R.M5["NIFTY"]; n = R.M5["SENSEX"]; have = [d for d in EV if dt.date.fromisoformat(d) in m.days]; say(f"  events in the data: {len(have)} of {len(EV)}; missing {sorted(set(EV)-set(have))}")
    ctl = lambda d: None if d in EV else T(10, 0)
    for w, mv, q in P([1, 3, 6], [0, .0015, .003], [0, 1]):
        a, b, c = sall(m, w, mv, q, EV.get), sall(n, w, mv, q, EV.get), sall(m, w, mv, q, ctl); s, u, z = R.stats(a), R.stats(b), R.stats(c)
        top = a.net.nlargest(2).sum() if len(a) else 0
        say(f"  enter {w*5}min after, move≥{mv:.2%}, itm{q}: PF {s.get('pf')} n{s['n']} win {s.get('win')} net {s.get('net')} (without best 2: {round(s.get('net', 0)-top)}) | <2024 {R.stats(a[a.date < '2024']).get('pf') if len(a) else None}, 2024+ {R.stats(a[a.date >= '2024']).get('pf') if len(a) else None} | SENSEX PF {u.get('pf')} n{u['n']} | ordinary days PF {z.get('pf')} n{z['n']}")
    open("research/buy_research6.txt", "w").write("\n".join(L_))
