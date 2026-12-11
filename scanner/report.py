"""Track-record statistics in absolute terms (per lot, after charges)."""
from __future__ import annotations

from collections import Counter

import numpy as np


def stats(trades: list[dict]) -> dict:
    tr = [t for t in trades if t.get("status") == "closed"]
    n = len(tr)
    if n == 0:
        return {"trades": 0}
    pct = np.array([t["net_pct"] for t in tr])
    rs = np.array([t["net_rs"] for t in tr])
    wins, losses = rs[rs > 0], rs[rs <= 0]
    avg_w = float(wins.mean()) if len(wins) else 0.0
    avg_l = float(-losses.mean()) if len(losses) else 0.0
    payoff = avg_w / avg_l if avg_l > 0 else None
    eq = np.cumsum(rs)
    dd = float((eq - np.maximum.accumulate(np.concatenate([[0], eq]))[1:]).min())
    days = len({t["date"] for t in tr})
    return {
        "trades": n,
        "days": days,
        "made_money": round(float((rs > 0).mean()), 3),
        "avg_return": round(float(pct.mean()), 4),
        "median_return": round(float(np.median(pct)), 4),
        "avg_win_pct": round(float(pct[rs > 0].mean()), 4) if len(wins) else None,
        "avg_loss_pct": round(float(pct[rs <= 0].mean()), 4) if len(losses) else None,
        "best_trade": round(float(pct.max()), 4),
        "worst_trade": round(float(pct.min()), 4),
        "avg_best_held": round(float(np.mean([t["mfe_pct"] for t in tr])), 4),
        "avg_worst_held": round(float(np.mean([t["mae_pct"] for t in tr])), 4),
        "win_loss": round(payoff, 2) if payoff else None,
        "breakeven_rate": round(1 / (1 + payoff), 3) if payoff else None,
        "profit_factor": round(float(wins.sum() / -losses.sum()), 2) if losses.sum() < 0 else None,
        "net_rs": round(float(rs.sum()), 0),
        "per_trade_rs": round(float(rs.mean()), 0),
        "charges_rs": round(float(sum(t["charges_rs"] for t in tr)), 0),
        "max_drawdown_rs": round(dd, 0),
        "exits": dict(Counter(t["exit_reason"] for t in tr)),
        # robustness: result without the best 1% of trades (is the edge broad or a few outliers?)
        "net_ex_top1pct_rs": round(float(np.sort(rs)[: max(0, n - max(1, n // 100))].sum()), 0),
        "avg_ex_top1pct": round(float(np.sort(pct)[: max(1, n - max(1, n // 100))].mean()), 4),
    }


def by(trades: list[dict], key) -> dict:
    groups: dict = {}
    for t in trades:
        k = key(t) if callable(key) else t.get(key)
        groups.setdefault(str(k), []).append(t)
    return {k: stats(v) for k, v in sorted(groups.items())}


def time_bucket(t: dict) -> str:
    hh = t["time"]
    if hh < "11:00":
        return "09:30–11:00"
    if hh < "13:00":
        return "11:00–13:00"
    return "13:00–14:30"


def vix_bucket(t: dict) -> str:
    v = t.get("vix") or 0
    return "VIX < 12" if v < 12 else "VIX 12–16" if v < 16 else "VIX 16+"


def equity_curve(trades: list[dict]) -> list[dict]:
    daily: dict = {}
    for t in trades:
        if t.get("status") == "closed":
            daily[t["date"]] = daily.get(t["date"], 0) + t["net_rs"]
    out, cum = [], 0.0
    for d in sorted(daily):
        cum += daily[d]
        out.append({"date": d, "day_rs": round(daily[d], 0), "cum_rs": round(cum, 0)})
    return out
