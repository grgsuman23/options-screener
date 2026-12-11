"""Backtest on stored 5-minute bars, with option premiums priced by Black-Scholes from India VIX.

Option-chain history is not freely available, so premiums are modelled, not traded
prices. The split into a tuning period and a hold-out period guards against fitting
the rules to the sample.
"""
from __future__ import annotations

import copy
import datetime as dt
import itertools

import pandas as pd

from .config import DOCS_DATA, ROOT, log, now_ist, write_json
from .data import load_store
from .indicators import add_indicators
from .report import by, equity_curve, stats, time_bucket, vix_bucket
from .signals import ExitRule, make_vix_map, replay


def deep_merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_frames(cfg: dict) -> tuple[dict, dict, list]:
    frames, vix = {}, load_store("VIX")
    for idx in cfg["indices"]:
        b = load_store(idx)
        if len(b):
            frames[idx] = add_indicators(b, cfg)
    vmap = make_vix_map(vix)
    dates = sorted(set().union(*[set(f["date"]) for f in frames.values()])) if frames else []
    return frames, vmap, dates


def run(cfg: dict, frames: dict, vmap: dict, rule: ExitRule | None = None, gate: bool = True,
        indices: list | None = None) -> list[dict]:
    out = []
    for idx, df in frames.items():
        if indices and idx not in indices:
            continue
        tdays = set(df["date"])
        out += replay(df, cfg, idx, vmap, tdays, rule=rule, use_score_gate=gate)
    return sorted(out, key=lambda t: (t["date"], t["time"], t["index"]))


def split_date(dates: list, frac: float = 2 / 3):
    if not dates:
        return None
    return dates[min(len(dates) - 1, int(len(dates) * frac))]


def period_stats(trades, cut):
    ins = [t for t in trades if t["date"] < str(cut)]
    out = [t for t in trades if t["date"] >= str(cut)]
    return stats(ins), stats(out)


def full_report(cfg: dict) -> dict:
    frames, vmap, dates = load_frames(cfg)
    if not frames:
        raise RuntimeError("No stored bars: run `python run.py history` first")
    cut = split_date(dates)
    trades = run(cfg, frames, vmap)
    ins, hold = period_stats(trades, cut)

    grid = []
    g = cfg["exits"]["grid"]
    base = ExitRule.from_cfg(cfg)
    for sa, tr_, trail in itertools.product(g["stop_atr"], g["target_r"], g["trail"]):
        rule = ExitRule(sa, tr_, trail, base.trail_r, base.premium_stop)
        tt = run(cfg, frames, vmap, rule=rule)
        a, b = period_stats(tt, cut)
        grid.append({"rule": rule.name, "stop_atr": sa, "target_r": tr_, "trail": trail,
                     "current": (sa, tr_, trail) == (base.stop_atr, base.target_r, base.trail),
                     "all": stats(tt), "tuning": a, "holdout": b})

    ungated = run(cfg, frames, vmap, gate=False)
    rep = {
        "generated_at": now_ist().strftime("%Y-%m-%d %H:%M"),
        "model_version": cfg.get("model_version"),
        "period": {"from": str(dates[0]), "to": str(dates[-1]), "sessions": len(dates),
                   "holdout_from": str(cut)},
        "bars": {k: len(v) for k, v in frames.items()},
        "exit_rule": base.name,
        "overall": stats(trades),
        "tuning": ins, "holdout": hold,
        "by_index": by(trades, "index"),
        "by_setup": by(trades, "setup"),
        "by_setup_holdout": by([t for t in trades if t["date"] >= str(cut)], "setup"),
        "by_side": by(trades, "side"),
        "by_time": by(trades, time_bucket),
        "by_vix": by(trades, vix_bucket),
        "by_expiry_day": by(trades, lambda t: "Expiry day" if t["expiry_day"] else "Other days"),
        "by_index_setup": by(trades, lambda t: f"{t['index']} · {t['setup']}"),
        "without_score_gate": stats(ungated),
        "exit_grid": grid,
        "equity": {"all": equity_curve(trades),
                   **{k: equity_curve([t for t in trades if t["index"] == k]) for k in frames}},
        "trades": trades[-400:],
        "notes": [
            "Option premiums are modelled with Black-Scholes using India VIX as the implied volatility; real fills differ, most on expiry day.",
            "Results are per lot after brokerage, STT, exchange and SEBI fees, stamp duty, GST and 0.5% slippage each side.",
            f"Rules were tuned on sessions before {cut}; later sessions are the hold-out test.",
        ],
    }
    return rep


def research(cfg: dict, variants: dict) -> dict:
    """Run named setting variants and report tuning / hold-out / per-index results for each."""
    frames, vmap, dates = load_frames(cfg)
    cut = split_date(dates)
    res = {"generated_at": now_ist().strftime("%Y-%m-%d %H:%M"),
           "period": {"from": str(dates[0]), "to": str(dates[-1]), "sessions": len(dates), "holdout_from": str(cut)},
           "variants": {}}
    for name, over in variants.items():
        c = deep_merge(cfg, over)
        fr = {k: add_indicators(load_store(k), c) for k in frames} if over.get("indicators") else frames
        tt = run(c, fr, vmap)
        a, b = period_stats(tt, cut)
        res["variants"][name] = {
            "overrides": over, "all": stats(tt), "tuning": a, "holdout": b,
            "by_index": {k: v for k, v in by(tt, "index").items()},
            "by_setup": {k: {"all": v} for k, v in by(tt, "setup").items()},
            "by_setup_holdout": by([t for t in tt if t["date"] >= str(cut)], "setup"),
        }
        log(f"{name}: {stats(tt).get('trades')} trades, avg {stats(tt).get('avg_return')}")
    return res


def write(cfg: dict) -> dict:
    rep = full_report(cfg)
    write_json(DOCS_DATA / "backtest.json", rep)
    log(f"backtest: {rep['overall'].get('trades')} trades, made money {rep['overall'].get('made_money')}, "
        f"avg {rep['overall'].get('avg_return')}")
    return rep
