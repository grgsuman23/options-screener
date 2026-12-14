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
from .signals import ExitRule, index_vix_maps, make_vix_map, replay


def deep_merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_frames(cfg: dict) -> tuple[dict, dict, list]:
    """Indicator frames per index, IV maps per index, all session dates."""
    frames, raw = {}, {}
    vix = load_store("VIX")
    for idx in cfg["indices"]:
        b = load_store(idx)
        if len(b):
            raw[idx] = b
            frames[idx] = add_indicators(b, cfg)
    if "NIFTY" not in raw:
        raw["NIFTY"] = load_store("NIFTY")
    vmaps = index_vix_maps(cfg, vix, raw)
    dates = sorted(set().union(*[set(f["date"]) for f in frames.values()])) if frames else []
    return frames, vmaps, dates


HIST = ROOT / "data" / "history"


def load_long(cfg: dict, index: str = "NIFTY"):
    """Long history for one index (built by tools/fetch_long_history.py), or (None, None)."""
    p = HIST / f"{index}_5m_long.csv.gz"
    pv = HIST / "VIX_daily.csv"
    if not p.exists() or not pv.exists():
        return None, None
    b = pd.read_csv(p, parse_dates=["ts"])
    v = pd.read_csv(pv, parse_dates=["date"]).sort_values("date")
    # the option is priced with the previous session's closing VIX (known before the open)
    vf = pd.DataFrame({"ts": v["date"] + pd.Timedelta(days=1, hours=9), "close": v["close"]})
    rel = cfg["pricing"].get("iv_relative") or {}
    if index in rel:
        pn = HIST / "NIFTY_5m_long.csv.gz"
        nb = pd.read_csv(pn, parse_dates=["ts"]) if pn.exists() else None
        from .signals import scaled_vix
        vf = scaled_vix(vf, b, nb, float(rel[index]))
    return add_indicators(b, cfg), make_vix_map(vf)


def long_indices(cfg: dict) -> list:
    return [i for i in cfg["indices"] if (HIST / f"{i}_5m_long.csv.gz").exists()]


def long_stats(cfg: dict, df, vmap, rule: ExitRule | None = None, frac: float = 0.6, index: str = "NIFTY") -> dict:
    tdays = set(df["date"])
    tt = replay(df, cfg, index, vmap, tdays, rule=rule)
    dates = sorted(tdays)
    cut = split_date(dates, frac)
    a, b = period_stats(tt, cut)
    years = by(tt, lambda t: t["date"][:4])
    return {"all": stats(tt), "tuning": a, "holdout": b, "holdout_from": str(cut),
            "period": {"from": str(dates[0]), "to": str(dates[-1]), "sessions": len(dates)},
            "by_year": years, "by_setup": by(tt, "setup"),
            "by_setup_holdout": by([t for t in tt if t["date"] >= str(cut)], "setup"),
            "years_positive": sum(1 for y in years.values() if y.get("net_rs", 0) > 0), "years": len(years),
            "_trades": tt}


def run(cfg: dict, frames: dict, vmaps: dict, rule: ExitRule | None = None, gate: bool = True,
        indices: list | None = None) -> list[dict]:
    out = []
    for idx, df in frames.items():
        if indices and idx not in indices:
            continue
        tdays = set(df["date"])
        out += replay(df, cfg, idx, vmaps[idx], tdays, rule=rule, use_score_gate=gate)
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
    calls_on = [k for k, v in cfg["indices"].items() if v.get("calls", True) and k in frames] or list(frames)
    trades_all = run(cfg, frames, vmap)
    trades = [t for t in trades_all if t["index"] in calls_on]       # headline figures: indices with calls on
    ins, hold = period_stats(trades, cut)

    grid = []
    base = ExitRule.from_cfg(cfg)
    for sa, tr_, ch in cfg["exits"]["grid"]:
        rule = ExitRule(float(sa), float(tr_), True, base.trail_r, base.premium_stop, float(ch))
        tt = run(cfg, frames, vmap, rule=rule, indices=calls_on)
        a, b = period_stats(tt, cut)
        grid.append({"rule": rule.name, "stop_atr": sa, "target_r": tr_, "chandelier": ch,
                     "current": (float(sa), float(tr_), float(ch)) == (base.stop_atr, base.target_r, base.chandelier),
                     "all": stats(tt), "tuning": a, "holdout": b})

    ungated = run(cfg, frames, vmap, gate=False, indices=calls_on)
    long, long_by_index = None, {}
    from . import realprice
    real = {}
    for li in long_indices(cfg):
        ldf_, lv_ = load_long(cfg, li)
        ls_ = long_stats(cfg, ldf_, lv_, index=li)
        lt_ = ls_.pop("_trades")
        if realprice.available() and li in realprice.SYMBOL:
            try:
                rt, rs_ = realprice.reprice([t for t in lt_ if t["date"] >= "2021-05-01"], li, cfg,
                                            float(cfg["exits"].get("premium_stop") or 0))
                rs_["equity"] = equity_curve(rt)[::3]
                rs_["trades"] = rt[-300:]
                real[li] = rs_
                log(f"real premiums {li}: {rs_['priced']} of {rs_['trades_model']} trades priced")
            except Exception as e:  # noqa: BLE001
                log(f"real premiums {li} failed: {e!r}")
        ls_["equity"] = equity_curve(lt_)[::5]
        ls_["by_expiry_day"] = by(lt_, lambda t: "Expiry day" if t["expiry_day"] else "Other days")
        long_by_index[li] = ls_
    long_df, long_v = load_long(cfg, "NIFTY")
    if long_df is not None:
        long = long_stats(cfg, long_df, long_v)
        lt = long.pop("_trades")
        long["equity"] = equity_curve(lt)[::5]
        long["by_time"] = by(lt, time_bucket)
        long["by_vix"] = by(lt, vix_bucket)
        long["by_side"] = by(lt, "side")
        long["by_expiry_day"] = by(lt, lambda t: "Expiry day" if t["expiry_day"] else "Other days")
        for row in grid:
            rr = ExitRule(float(row["stop_atr"]), float(row["target_r"]), True, base.trail_r, base.premium_stop, float(row["chandelier"]))
            ls = long_stats(cfg, long_df, long_v, rule=rr)
            row["long"] = {"all": ls["all"], "holdout": ls["holdout"], "years_positive": ls["years_positive"], "years": ls["years"]}
    rep = {
        "generated_at": now_ist().strftime("%Y-%m-%d %H:%M"),
        "model_version": cfg.get("model_version"),
        "period": {"from": str(dates[0]), "to": str(dates[-1]), "sessions": len(dates),
                   "holdout_from": str(cut)},
        "bars": {k: len(v) for k, v in frames.items()},
        "exit_rule": base.name,
        "overall": stats(trades),
        "tuning": ins, "holdout": hold,
        "by_index": by(trades_all, "index"),
        "by_index_period": {k: dict(zip(("tuning", "holdout"), period_stats([t for t in trades_all if t["index"] == k], cut)))
                            for k in frames},
        "by_setup": by(trades, "setup"),
        "by_setup_holdout": by([t for t in trades if t["date"] >= str(cut)], "setup"),
        "by_side": by(trades, "side"),
        "by_time": by(trades, time_bucket),
        "by_vix": by(trades, vix_bucket),
        "by_expiry_day": by(trades, lambda t: "Expiry day" if t["expiry_day"] else "Other days"),
        "by_index_setup": by(trades_all, lambda t: f"{t['index']} · {t['setup']}"),
        "without_score_gate": stats(ungated),
        "exit_grid": grid,
        "equity": {"all": equity_curve(trades),
                   **{k: equity_curve([t for t in trades_all if t["index"] == k]) for k in frames}},
        "trades": trades[-400:],
        "long": long,
        "long_by_index": long_by_index,
        "real_premiums": real,
        "calls_on": calls_on,
        "notes": [
            "Option premiums are modelled with Black-Scholes using India VIX as the implied volatility (Bank Nifty and FinNifty: VIX scaled by their 20-day volatility relative to NIFTY); real fills differ, most on expiry day.",
            "Results are per lot after brokerage, STT, exchange and SEBI fees, stamp duty, GST and 0.5% slippage each side.",
            f"Rules were tuned on sessions before {cut}; later sessions are the hold-out test.",
        ],
    }
    return rep


def research(cfg: dict, variants: dict) -> dict:
    """Run named setting variants and report tuning / hold-out / per-index results for each."""
    frames, vmap, dates = load_frames(cfg)
    cut = split_date(dates)
    longs = {li: load_long(cfg, li) for li in long_indices(cfg)}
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
        res["variants"][name]["by_index_period"] = {
            k: dict(zip(("tuning", "holdout"), period_stats([t for t in tt if t["index"] == k], cut))) for k in fr}
        for li, (ldf, lv) in longs.items():
            if over.get("indicators"):
                ldf = add_indicators(pd.read_csv(HIST / f"{li}_5m_long.csv.gz", parse_dates=["ts"]), c)
            ls = long_stats(c, ldf, lv, index=li)
            ls.pop("_trades")
            ls.pop("by_setup_holdout", None)
            res["variants"][name].setdefault("long_by_index", {})[li] = ls
            if li == "NIFTY":
                res["variants"][name]["long"] = ls
        log(f"{name}: {stats(tt).get('trades')} trades, avg {stats(tt).get('avg_return')}")
    return res


def write(cfg: dict) -> dict:
    rep = full_report(cfg)
    write_json(DOCS_DATA / "backtest.json", rep)
    log(f"backtest: {rep['overall'].get('trades')} trades, made money {rep['overall'].get('made_money')}, "
        f"avg {rep['overall'].get('avg_return')}")
    return rep
