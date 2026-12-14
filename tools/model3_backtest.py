"""Model 3.0 backtest on real option prices → docs/data/model3_backtest.json (developer tool; needs build/ panels).

Model 3.0 trades only on expiry day (NIFTY Tuesday, SENSEX Thursday):
  1. Iron fly in two tranches (09:20 and 10:15): sell ATM CE + PE, buy CE/PE 10 strikes away;
     stop on each short leg at +50% of its premium (closes that leg and its hedge); out at 15:15.
  2. Credit spread at 13:00 when the trend score is ≥ +40 (bull put) or ≤ −40 (bear call):
     sell 1 strike out of the money, buy 4 strikes further; stop when the spread costs 2× the credit,
     take profit when it is down to 20% of the credit; out at 15:15.
"""
from __future__ import annotations

import datetime as dt
import pickle
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from scanner import config, realbt  # noqa: E402

DEV = ("2021-05-01", "2023-12-31")
TEST = ("2024-01-01", "2026-12-31")
FLY = {"offset": 0, "sl": 0.5, "wing": 10, "sl_to_cost": False, "filter": {"dte_max": 0}}
FLY_TIMES = (dt.time(9, 20), dt.time(10, 15))
SPREAD = {"entry": dt.time(13, 0), "score": 40, "offset": 1, "wing": 4, "sl": 1.0, "tp": 0.8, "filter": {"dte_max": 0}}


def components(m):
    fl = [realbt.run(m, "sell", dict(FLY, entry=t)).assign(part=f"Iron fly {t:%H:%M}") for t in FLY_TIMES]
    sp = realbt.run(m, "spread", SPREAD).assign(part="Credit spread 13:00")
    return pd.concat(fl + [sp], ignore_index=True)


def per(df, a, b):
    return df[(df["date"] >= a) & (df["date"] <= b)]


def block(df, capital):
    d = df.groupby("date")[["net", "cost"]].sum().reset_index()
    d["margin"] = capital
    out = {"dev": realbt.summary(per(d, *DEV)), "test": realbt.summary(per(d, *TEST)), "all": realbt.summary(d)}
    yrs = d.assign(y=d["date"].str[:4]).groupby("y").agg(net=("net", "sum"), days=("net", "size"),
                                                          win=("net", lambda x: float((x > 0).mean())))
    out["years"] = [{"year": y, "net": round(r.net), "days": int(r.days), "win": round(r.win, 2),
                     "ret_capital": round(r.net / capital, 3)} for y, r in yrs.iterrows()]
    eq = d.sort_values("date").assign(cum=lambda x: x["net"].cumsum())
    out["equity"] = [{"date": r.date, "cum_rs": round(r.cum)} for r in eq.itertuples()][::2]
    return out


def main():
    cfg = config.load_settings()
    res = {"generated": dt.datetime.now().strftime("%Y-%m-%d %H:%M"), "model_version": "3.0",
           "periods": {"develop": DEV, "test": TEST}, "indices": {}, "notes": [
               "Real traded option prices (1-minute, from thetrademarkk/india-index-options-1m), managed on 5-minute bars.",
               "Costs: ₹20 brokerage per order per leg, STT 0.15% on sells, exchange/SEBI fees, stamp duty, GST, and slippage of max(0.5%, ₹0.25) on every leg each way.",
               "Capital per index = margin estimate: maximum loss of each hedged structure + 2% exposure margin on each short leg.",
               "Rules were chosen on NIFTY 2021–23 and SENSEX; NIFTY 2024–26 is the hold-out. Lots: NIFTY 65, SENSEX 20 (current sizes for all years).",
           ]}
    allparts = []
    for idx in ("NIFTY", "SENSEX"):
        p = Path(f"/tmp/m_{idx.lower()}.pkl")
        m = pickle.load(open(p, "rb")) if p.exists() else realbt.Market(idx, cfg)
        df = components(m)
        df["index"] = idx
        cap = float(df.groupby("part")["margin"].median().sum())
        r = {"capital_rs": round(cap), **block(df, cap), "parts": {}}
        for part, g in df.groupby("part"):
            gg = g.groupby("date")[["net", "cost"]].sum().reset_index()
            gg["margin"] = float(g["margin"].median())
            r["parts"][part] = {"dev": realbt.summary(per(gg, *DEV)), "test": realbt.summary(per(gg, *TEST))}
        r["trades"] = df.sort_values("date").tail(300).to_dict("records")
        res["indices"][idx] = r
        allparts.append((df, cap))
    both = pd.concat([d for d, _ in allparts])
    capb = sum(c for _, c in allparts)
    res["combined"] = {"capital_rs": round(capb), **block(both, capb)}
    # cost stress on the hold-out
    orig = realbt.leg_cost
    stress = {}
    for lab, kw in (("slippage 1%, min ₹0.5", dict(slip_pct=0.01, slip_min=0.5)),):
        realbt.leg_cost = lambda c, e, b, s, q, kw=kw: orig(c, e, b, s, q, **kw)
        dfs = []
        for idx in ("NIFTY", "SENSEX"):
            m = pickle.load(open(f"/tmp/m_{idx.lower()}.pkl", "rb"))
            dfs.append(components(m))
        realbt.leg_cost = orig
        d = pd.concat(dfs).groupby("date")[["net", "cost"]].sum().reset_index()
        d["margin"] = capb
        stress[lab] = {"test": realbt.summary(per(d, *TEST)), "all": realbt.summary(d)}
    res["cost_stress"] = stress
    config.write_json(config.DOCS_DATA / "model3_backtest.json", res)
    for k in ("NIFTY", "SENSEX"):
        r = res["indices"][k]
        print(k, "capital", r["capital_rs"], "| DEV pf", r["dev"]["pf"], "| TEST pf", r["test"]["pf"], r["test"]["net_rs"], "dd", r["test"]["max_dd_rs"])
        print("   years", [(y["year"], y["net"], y["ret_capital"]) for y in r["years"]])
    c = res["combined"]
    print("BOTH capital", c["capital_rs"], "| DEV", c["dev"]["pf"], "| TEST", c["test"]["pf"], c["test"]["net_rs"], "dd", c["test"]["max_dd_rs"], "win", c["test"]["win"])
    print("   years", [(y["year"], y["net"], y["ret_capital"], y["win"]) for y in c["years"]])
    print("stress", {k: (v["test"]["pf"], v["test"]["net_rs"]) for k, v in stress.items()})


if __name__ == "__main__":
    main()
