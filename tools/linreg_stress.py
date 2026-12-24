"""Stress tests of the regression-trend buy (expiry days). Developer tool."""
import datetime as dt, sys
import numpy as np, pandas as pd
import buy_research5 as V
from buy_research5 import R, Q, XS, pf
from scanner import realbt
L = []
def say(s): print(s, flush=True); L.append(s)
def tr(sig, sl, itm, delay=0, rnd=None):
    rows = []; g = np.random.default_rng(rnd) if rnd is not None else None
    with R.resolution(1):
        for i, m in R.M1.items():
            for d, h in sig[i].items():
                if d not in m.days or m.days[d].dte: continue
                for b, sd, info in h:
                    if g is not None: sd = "CE" if g.random() < .5 else "PE"
                    day = m.days[d]; bb = R.to1(b)+delay; e = R.to1(info["xb"])+delay
                    if delay: day.spot["close"][bb] = day.spot["close"][R.to1(b)]
                    r = realbt.buy_option(m, day, {"sl": sl, "itm": itm, "trail_after": 9, "trail": 0, "exit": dt.time((556+e)//60, (556+e) % 60)}, bb, sd)
                    if r: r["index"] = i; r["b5"] = b; rows.append(r)
    t = pd.DataFrame(rows); return t[t.date >= "2021-05-01"]
R._init()
S = lambda n, k, mx: {i: V.from_state(m, V.linreg(m, n, k), mx) for i, m in R.M5.items()}
say("Regression trend, EXPIRY days, own exit, 25% stop, ITM1, 1 trade. PF before 2024 | 2024-26 (n)")
for n in (50, 60, 75, 90, 110, 150):
    z = []
    for k in (6, 8, 10, 12, 14, 17, 20):
        t = tr(S(n, k, 1), .25, 1); a = t.date < "2024"; z.append(f"t{k}: {pf(t.net[a]):.2f}|{pf(t.net[~a]):.2f}({(~a).sum()})")
    say(f"  n{n}: " + "  ".join(z))
s = S(75, 12, 1)
for lab, sl, itm, dl in [("base", .25, 1, 0), ("1 min late", .25, 1, 1), ("3 min late", .25, 1, 3), ("ATM", .25, 0, 0), ("ITM2", .25, 2, 0), ("stop 20%", .2, 1, 0), ("stop 40%", .4, 1, 0)]:
    t = tr(s, sl, itm, dl); u = t[t.date >= "2024"].sort_values("date"); c = u.net.cumsum(); k = len(u)
    lose = (u.net < 0).astype(int); st = lose.groupby((lose != lose.shift()).cumsum()).cumsum().max()
    say(f"  {lab}: before {pf(t.net[t.date < '2024']):.2f} | test {pf(u.net):.2f} n{k} win {(u.net > 0).mean():.0%} net {u.net.sum():.0f} dd {(c-c.cummax()).min():.0f} avgW {u.net[u.net > 0].mean():.0f} avgL {u.net[u.net < 0].mean():.0f} worst {u.net.min():.0f} outlay {u.margin.mean():.0f} streak {st}"
        f" | extra slip .5/1/2%: {pf(u.net-.01*u.margin):.2f}/{pf(u.net-.02*u.margin):.2f}/{pf(u.net-.04*u.margin):.2f} | no top 2%/5%: {pf(u.net.drop(u.net.nlargest(max(1, k//50)).index)):.2f}/{pf(u.net.drop(u.net.nlargest(k//20).index)):.2f} | t {u.net.mean()/u.net.std()*k**.5:.2f} | {u.groupby(['index', u.date.str[:4]]).net.sum().round().to_dict()}")
r = [pf(q.net[q.date >= "2024"]) for q in (tr(s, .25, 1, rnd=j) for j in range(200))]
say(f"  same times, random side, 200 runs: median {np.median(r):.2f}, 95th pct {np.percentile(r, 95):.2f}, max {max(r):.2f}")
t = tr(s, .25, 1); say("  entry clock (2024-26): " + str(((t[t.date >= '2024'].b5*5+560)//60).value_counts().sort_index().to_dict()))
b = pd.read_csv("research/mom_1min_trades.csv.gz"); import itertools
G = [dict(x=x, sl=q, re=e, itm=i, mode=o) for x, q, e, i, o in itertools.product([.1, .15, .2, .3], [.15, .2, .25, .35], [0, 1], [0, 1], ["base", "pess"])]
b = b[b.cfg == G.index(dict(x=.1, sl=.2, re=0, itm=0, mode="pess"))]
j = t.set_index(["date", "index"]).net.rename("LR").to_frame().join(b.set_index(["date", "index"]).net.rename("B1"), how="outer").fillna(0).reset_index()
j = j[j.date >= "2024"].sort_values("date")
for lab, x in (("LR", j.LR), ("B1", j.B1), ("LR+B1", j.LR+j.B1)):
    c = x.cumsum(); say(f"  {lab}: PF {pf(x):.2f} net {x.sum():.0f} dd {(c-c.cummax()).min():.0f}")
say(f"  correlation of LR and B1 per expiry day: {j.LR.corr(j.B1):.2f}")
open("research/linreg_stress.txt", "w").write("\n".join(L))
