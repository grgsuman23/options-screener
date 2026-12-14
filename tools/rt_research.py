"""Research driver for the real-price engine (developer tool).

  python tools/rt_research.py NIFTY sell      # grid for one strategy family
Periods: develop 2021-05 → 2023-12, test 2024-01 → latest.
"""
from __future__ import annotations

import datetime as dt
import itertools
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from scanner import backtest, config, realbt  # noqa: E402

DEV = ("2021-05-01", "2023-12-31")
TEST = ("2024-01-01", "2026-12-31")


def fmt(s):
    if not s.get("n"):
        return "no trades"
    return (f"n={s['n']:4d} win={s['win']*100:3.0f}% avg={s['avg_rs']:+7.0f} pf={s['pf'] or 0:4.2f} "
            f"net={s['net_rs']:+9.0f} dd={s['max_dd_rs']:+8.0f} mo+={s['months_pos']:.2f} rom/yr={s['ret_on_margin_yr'] or 0:+.2f}")


def evaluate(m, kind, p, signals=None):
    d = realbt.run(m, kind, p, *DEV, signals=signals)
    t = realbt.run(m, kind, p, *TEST, signals=signals)
    return realbt.summary(d), realbt.summary(t), t


def model2_signals(cfg, index):
    ldf, lv = backtest.load_long(cfg, index)
    tt = backtest.replay(ldf[ldf["ts"] >= "2021-04-01"], cfg, index, lv, set(ldf["date"]))
    sig = {}
    for t in tt:
        hh, mm = map(int, t["time"].split(":"))
        sig.setdefault(dt.date.fromisoformat(t["date"]), []).append((realbt.bar_of(dt.time(hh, mm)), t["side"]))
    return sig


if __name__ == "__main__":
    idx, fam = sys.argv[1], sys.argv[2]
    cfg = config.load_settings()
    m = realbt.Market(idx, cfg)
    print(idx, len(m.dates), "days", m.dates[0], "→", m.dates[-1], flush=True)
    res = []
    if fam == "sell":
        grid = itertools.product(["09:20", "09:45", "10:30", "12:00", "13:30"], [0, 1], [0.25, 0.4, 0.6], [4, 8], [False, True])
        for e, off, sl, w, cost in grid:
            p = {"entry": dt.time(*map(int, e.split(":"))), "offset": off, "sl": sl, "wing": w, "sl_to_cost": cost}
            a, b, _ = evaluate(m, "sell", p)
            res.append((p, a, b))
            print(f"{e} off{off} sl{sl} w{w} c{int(cost)} | DEV {fmt(a)} | TEST {fmt(b)}", flush=True)
    json.dump([(str(p), a, b) for p, a, b in res], open(f"/tmp/rt_{idx}_{fam}.json", "w"), default=str)
