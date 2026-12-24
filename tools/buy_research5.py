"""Round 5 (developer tool): classic algo-trading models, and stress tests of the noise-area algo from round 4.
  donchian  turtle channel break + opposite-channel exit     kalman   Kalman-filter trend slope
  linreg    rolling regression t-stat (time-series momentum) pair     NIFTY/SENSEX vs Bank Nifty spread z-score reversion
  leadlag   Bank Nifty moves first, index follows            volreg   realised-volatility jump + direction
  vote      ensemble: trend, VWAP, Supertrend, channel agree
  python tools/buy_research5.py algos|stress
"""
from __future__ import annotations
import datetime as dt, itertools, json, sys
from multiprocessing import Pool
import numpy as np, pandas as pd
import buy_research4 as Z
from buy_research4 import R, Q, B5, T, IX, LAST, BNF, XS, SIGS, EXITS
from scanner import realbt
P = itertools.product


def cat(m, f): return pd.Series(np.concatenate([m.days[d].spot[f] for d in m.dates])).ffill().bfill()


def from_state(m, st, maxn, lo=6):
    """state -1/0/+1 per bar → entry when it turns non-zero, exit when it leaves that state (new entries each day)."""
    S = np.asarray(st).reshape(len(m.dates), 75); out = {}
    for i, d in enumerate(m.dates):
        s, h, b = S[i], [], lo
        while b <= LAST and len(h) < maxn:
            if s[b] and s[b] != s[b-1]:
                xb = next((j for j in range(b+1, IX) if s[j] != s[b]), IX); h.append((b, "CE" if s[b] > 0 else "PE", {"xb": xb})); b = xb
            b += 1
        if h: out[d] = h
    return out


def donch(m, n, x):
    h, l, c = (cat(m, f) for f in ("high", "low", "close")); H, L = h.rolling(n).max().shift(), l.rolling(n).min().shift()
    h2, l2 = h.rolling(x).max().shift(), l.rolling(x).min().shift(); s = np.zeros(len(c)); cur = 0
    for i, (a, u, w, u2, w2) in enumerate(zip(c, H, L, h2, l2)):
        if cur > 0 and a < w2 or cur < 0 and a > u2: cur = 0
        if a > u: cur = 1
        elif a < w: cur = -1
        s[i] = cur
    return s


def kalman(m, q, thr):
    y = np.log(cat(m, "close").to_numpy())*1e4; x = np.array([y[0], 0.]); C = np.eye(2)*100; F = np.array([[1, 1], [0, 1.]]); s = np.zeros(len(y))
    r = float(np.var(np.diff(y[:5000]))); W = np.diag([r*q, r*q*q])
    for i, v in enumerate(y):
        x = F@x; C = F@C@F.T+W; S = C[0, 0]+r; K = C[:, 0]/S; x = x+K*(v-x[0]); C = C-np.outer(K, C[0])
        z = x[1]/np.sqrt(C[1, 1]); s[i] = np.sign(z) if abs(z) > thr else 0
    return s


def linreg(m, n, thr):
    y = np.log(cat(m, "close")); t = pd.Series(np.arange(len(y), dtype=float)); r = y.rolling(n).corr(t); tt = r*np.sqrt((n-2)/(1-r**2).clip(lower=1e-9))
    return np.where(tt > thr, 1, np.where(tt < -thr, -1, 0))


def bn(m):
    return pd.Series(np.concatenate([BNF[d]["close"] if d in BNF else np.full(75, np.nan) for d in m.dates])).ffill().bfill()


def pair(m, n, k):
    s = np.log(cat(m, "close"))-np.log(bn(m)); z = (s-s.rolling(n).mean())/s.rolling(n).std(); st = np.zeros(len(z)); cur = 0
    for i, v in enumerate(z):
        if cur and v*cur >= 0: cur = 0
        if v > k: cur = -1
        elif v < -k: cur = 1
        st[i] = cur
    return st


def lead(m, n, k):
    a, b = np.log(cat(m, "close")).diff(n), np.log(bn(m)).diff(n); vb = b.rolling(750).std().shift(); va = a.rolling(750).std().shift()
    return np.where((b/vb > k) & (a/va < k/2), 1, np.where((b/vb < -k) & (a/va > -k/2), -1, 0))


def volreg(m, n, k):
    r = np.log(cat(m, "close")).diff(); v = r.rolling(n).std(); j = v/v.rolling(750).median().shift(); mv = r.rolling(n).sum()
    return np.where(j > k, np.sign(mv), 0)


def vote(m, need):
    c = cat(m, "close"); st = Z.supertrend(cat(m, "high").to_numpy(), cat(m, "low").to_numpy(), c.to_numpy(), 10, 3)
    e = np.sign(Q.ema(c.to_numpy(), 9)-Q.ema(c.to_numpy(), 21)); v = np.sign(c-cat(m, "vwap")).to_numpy(); s = e+v+st+np.sign(donch(m, 20, 10))+linreg(m, 24, 2)
    return np.where(s >= need, 1, np.where(s <= -need, -1, 0))


GRID = {"donchian": (donch, [(20, 10), (40, 20), (55, 20), (75, 38)]), "kalman": (kalman, [(.01, 2), (.05, 2), (.05, 3), (.2, 2)]),
        "linreg": (linreg, [(12, 4), (24, 6), (36, 8), (75, 12)]), "pair": (pair, [(75, 2), (150, 2), (375, 2), (375, 2.5)]),
        "leadlag": (lead, [(1, 2), (1, 3), (3, 2), (3, 3)]), "volreg": (volreg, [(6, 1.5), (6, 2), (12, 1.5), (12, 2)]), "vote": (vote, [(4,), (5,)])}


def pf(x):
    a, b = x[x > 0].sum(), -x[x < 0].sum(); return a/b if b else float("nan")


def noise(m, X, k, every, look):
    out, hist, pd_ = {}, [], None
    for d in m.dates:
        s = m.days[d].spot; op, c, vw = s["open"][0], s["close"], s["vwap"]
        if len(hist) >= look and op == op:
            sg = np.nanmean(hist[-look:], axis=0); pc = X[pd_]["cl"]; hi, lo = max(op, pc)*(1+k*sg), min(op, pc)*(1-k*sg)
            for b in range(5, LAST+1):
                if (b+1) % every or not (c[b] > hi[b] or c[b] < lo[b]): continue
                sd = "CE" if c[b] > hi[b] else "PE"
                xb = next((j for j in range(b+every, IX, every) if (c[j] < max(hi[j], vw[j]) if sd == "CE" else c[j] > min(lo[j], vw[j]))), IX)
                out[d] = [(b, sd, {"xb": xb})]; break
        hist.append(np.abs(c/op-1)); pd_ = d
    return out


def trades(sig, sl, itm, delay=0, rnd=None):
    rows = []; g = np.random.default_rng(rnd) if rnd is not None else None
    with R.resolution(1):
        for i, m in R.M1.items():
            for d, h in sig[i].items():
                if d not in m.days or m.days[d].dte == 0: continue
                for b, sd, info in h:
                    if g is not None: sd = "CE" if g.random() < .5 else "PE"
                    day = m.days[d]; bb = R.to1(b); e = R.to1(info["xb"])+delay
                    if delay: day.spot["close"][bb+delay] = day.spot["close"][bb]
                    r = realbt.buy_option(m, day, {"sl": sl, "itm": itm, "trail_after": 9, "trail": 0, "exit": dt.time((556+e)//60, (556+e) % 60)}, bb+delay, sd)
                    if r: r["index"] = i; rows.append(r)
    return pd.DataFrame(rows)


if __name__ == "__main__":
    R._init()
    for i in R.M5: XS[i] = Q.prep(R.M5[i])
    x = pd.read_csv("data/history/BANKNIFTY_5m_long.csv.gz", parse_dates=["ts"]); x = x[x.ts >= "2021-05-01"]; x["b"] = (x.ts.dt.hour*60+x.ts.dt.minute-555)//5; x = x[(x.b >= 0) & (x.b < 75)]
    for d, g in x.groupby(x.ts.dt.date):
        BNF[d] = {"close": np.full(75, np.nan)}; BNF[d]["close"][g.b] = g["close"]
    L = []
    def say(s): print(s, flush=True); L.append(s)
    if sys.argv[1] == "algos":
        for fam, (fn, ps) in GRID.items():
            SIGS.clear(); TT = []
            for a, mx in P(ps, [1, 3]):
                key = f"{fam}{a} max{mx}"; SIGS[key] = {i: from_state(m, fn(m, *a), mx) for i, m in R.M5.items()}
                TT += [("prem", key, {"sl": sl, "itm": q, "ex": ex, **EXITS[ex]}) for sl, ex, q in Q.PREM_EXITS]
                TT += [("xbar", key, {"sl": sl, "itm": q, "ex": "model's own exit"}) for sl, q in P([.25, .4, .99], [0, 1])]
            with Pool(2) as pool: res = list(pool.imap_unordered(Z.job, TT, chunksize=4))
            ps_ = [(k, p, v, r[v]) for k, p, r in res for v in r if R.dev_pass(r[v])]; tp = np.array([q[3]["test"].get("pf") or 0 for q in ps_]); nv = sum(len(r) for *_, r in res)
            say(f"\n## {fam}: {len(TT)} settings, {len(ps_)}/{nv} pass pre-2024" + (f"; 2024-26 PF median {np.median(tp):.2f}, >1.2: {(tp > 1.2).mean():.0%}" if len(tp) else ""))
            for k, p, v, r in sorted(ps_, key=lambda q: -q[3]["dev"]["pf"])[:5]:
                b = r["test"]; say(f"  {v:7s} {k} | {p['ex']} sl{p['sl']} itm{p['itm']} | DEV {r['dev']['pf']:.2f} n{r['dev']['n']} | TEST {b['pf']:.2f} n{b['n']} net {b['net']} dd {b['dd']} N {r['test_idx']['NIFTY']:.2f} S {r['test_idx']['SENSEX'] or 0:.2f} {b['years']}")
        open("research/buy_research5.txt", "w").write("\n".join(L))
    else:
        S = lambda k, e, n: {i: noise(m, XS[i], k, e, n) for i, m in R.M5.items()}
        say("Noise area, NON-EXPIRY days, own exit, 25% stop, ITM1. PF before 2024 | 2024-26")
        for e, n in P([3, 6], [10, 14, 20]):
            z = []
            for k in (1, 1.25, 1.5, 1.75, 2, 2.5):
                t = trades(S(k, e, n), .25, 1); a = t.date < "2024"; z.append(f"k{k}: {pf(t.net[a]):.2f}|{pf(t.net[~a]):.2f}")
            say(f"  every{e*5}m lookback{n}: " + "  ".join(z))
        s = S(1.5, 3, 14)
        for lab, sl, itm, dl in [("base", .25, 1, 0), ("entry+exit 1 min late", .25, 1, 1), ("3 min late", .25, 1, 3), ("ATM", .25, 0, 0), ("ITM2", .25, 2, 0), ("stop 15%", .15, 1, 0)]:
            t = trades(s, sl, itm, dl); u = t[t.date >= "2024"].sort_values("date"); c = u.net.cumsum(); top = u.net.nlargest(len(u)//20).index
            say(f"  {lab}: before {pf(t.net[t.date < '2024']):.2f} | test {pf(u.net):.2f} n{len(u)} win {(u.net > 0).mean():.0%} net {u.net.sum():.0f} dd {(c-c.cummax()).min():.0f} avgW {u.net[u.net > 0].mean():.0f} avgL {u.net[u.net < 0].mean():.0f} worst {u.net.min():.0f} outlay {u.margin.mean():.0f}"
                f" | extra slip .5/1%: {pf(u.net-.01*u.margin):.2f}/{pf(u.net-.02*u.margin):.2f} | no top5% {pf(u.net.drop(top)):.2f} | t-stat {u.net.mean()/u.net.std()*len(u)**.5:.2f} | " + str(u.groupby(["index", u.date.str[:4]]).net.sum().round().to_dict()))
        r = [pf(q.net[q.date >= "2024"]) for q in (trades(s, .25, 1, rnd=j) for j in range(100))]
        say(f"  same times, random side, 100 runs: test PF median {np.median(r):.2f}, 95th pct {np.percentile(r, 95):.2f}, max {max(r):.2f}")
        open("research/noise_area_stress.txt", "w").write("\n".join(L))
