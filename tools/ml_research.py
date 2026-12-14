"""Machine-learning trade selection on real option prices, with walk-forward testing (developer tool).

  python tools/ml_research.py build      # candidate trades + features + real after-cost results
  python tools/ml_research.py walk       # walk-forward predictions and evaluation

Candidates: every 15 minutes from 09:30 to 14:30, a call or a put (ATM), on NIFTY (2021–26) and
SENSEX (2023–26). Each is priced as the trade that would be run: buy at the bar close, 30% premium
stop, trail 25% below the best price after +40%, exit after 60 minutes or at 15:15. All costs.
Walk-forward: each quarter from Jul 2022 is predicted by a model trained only on earlier data
(with a one-week gap). Thresholds are chosen on Jul 2022 – Dec 2023 predictions; 2024–26 is the test.
"""
from __future__ import annotations

import datetime as dt
import pickle
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from scanner import mlfeatures, realbt  # noqa: E402

OUT = Path("/tmp/ml_buy.parquet")
POLICY = {"sl": 0.30, "trail_after": 0.40, "trail": 0.25, "itm": 0}
HOLD_BARS = 12


def build():
    rows = []
    for idx in ("NIFTY", "SENSEX"):
        m = pickle.load(open(f"/tmp/m_{idx.lower()}.pkl", "rb"))
        for d in m.dates:
            day = m.days[d]
            for b in range(2, 63, 3):
                for side in ("CE", "PE"):
                    f = mlfeatures.features(day, m.step, b, side)
                    if f is None:
                        continue
                    xb = min(b + HOLD_BARS, 70)
                    t = (9 * 60 + 15) + 5 * (xb + 1)
                    p = dict(POLICY, exit=dt.time(t // 60, t % 60))
                    r = realbt.buy_option(m, day, p, b, side)
                    if r is None:
                        continue
                    f.update({"date": str(d), "index": idx, "ret": r["ret_margin"], "net": r["net"], "cost": r["cost"],
                              "margin": r["margin"], "reason": r["reason"]})
                    rows.append(f)
        print(idx, "candidates so far", len(rows), flush=True)
    df = pd.DataFrame(rows)
    df["idx_nifty"] = (df["index"] == "NIFTY").astype(int)
    df.to_parquet(OUT)
    print(df.shape, "mean ret", round(df["ret"].mean(), 4), "share profitable", round((df["net"] > 0).mean(), 3))


FEATS = None


def walk(kind="reg"):
    from sklearn.ensemble import HistGradientBoostingClassifier, HistGradientBoostingRegressor
    df = pd.read_parquet(OUT)
    feats = [c for c in df.columns if c not in ("date", "index", "ret", "net", "cost", "margin", "reason")]
    df["y"] = df["ret"].clip(-1, 2)
    df["d"] = pd.to_datetime(df["date"])
    qs = pd.date_range("2022-07-01", "2026-07-01", freq="QS")
    preds = []
    for q0, q1 in zip(qs[:-1], qs[1:]):
        tr = df[df["d"] < q0 - pd.Timedelta(days=7)]
        te = df[(df["d"] >= q0) & (df["d"] < q1)]
        if te.empty:
            continue
        if kind == "reg":
            mdl = HistGradientBoostingRegressor(max_iter=250, learning_rate=0.04, max_leaf_nodes=15, min_samples_leaf=300,
                                                l2_regularization=1.0, random_state=0)
            mdl.fit(tr[feats], tr["y"])
            p = mdl.predict(te[feats])
        else:
            mdl = HistGradientBoostingClassifier(max_iter=250, learning_rate=0.04, max_leaf_nodes=15, min_samples_leaf=300,
                                                 l2_regularization=1.0, random_state=0)
            mdl.fit(tr[feats], (tr["net"] > 0).astype(int))
            p = mdl.predict_proba(te[feats])[:, 1]
        preds.append(te.assign(pred=p))
        print(f"  {q0:%Y-%m}: trained on {len(tr)}, predicted {len(te)}", flush=True)
    oos = pd.concat(preds)
    oos.to_parquet(f"/tmp/ml_oos_{kind}.parquet")
    return oos


def policy_eval(oos: pd.DataFrame, thr: float, top=1):
    """Each day and index, take the best-scored candidate(s) above the threshold."""
    x = oos[oos["pred"] >= thr].sort_values("pred", ascending=False).groupby(["date", "index"]).head(top)
    return x


def report(oos, label):
    dev = oos[oos["date"] < "2024-01-01"]
    test = oos[oos["date"] >= "2024-01-01"]
    qs = [0.5, 0.7, 0.8, 0.9, 0.95, 0.98]
    print(f"\n== {label}: OOS rank quality (Spearman pred vs ret) dev {dev[['pred','ret']].corr('spearman').iloc[0,1]:.3f}, "
          f"test {test[['pred','ret']].corr('spearman').iloc[0,1]:.3f}")
    best = None
    for q in qs:
        thr = float(dev["pred"].quantile(q))
        a, b = policy_eval(dev, thr), policy_eval(test, thr)
        sa, sb = realbt.summary(a), realbt.summary(b)
        print(f"  threshold = dev {q:.0%} quantile ({thr:+.3f}) | 2022H2–23: n={sa.get('n')} pf={sa.get('pf')} net={sa.get('net_rs')} "
              f"| 2024–26: n={sb.get('n')} pf={sb.get('pf')} net={sb.get('net_rs')} years={sb.get('years')}")
        if sa.get("n", 0) >= 40 and (best is None or (sa.get("pf") or 0) > best[1]):
            best = (q, sa.get("pf") or 0, thr)
    return best


if __name__ == "__main__":
    if sys.argv[1] == "build":
        build()
    else:
        for kind in ("reg", "clf"):
            oos = walk(kind)
            best = report(oos, kind)
            print("  chosen on 2022H2–23:", best)
