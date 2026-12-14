"""Re-price backtest trades with real traded option prices (1-minute bars).

Source: Hugging Face dataset thetrademarkk/india-index-options-1m (NIFTY, BANKNIFTY, SENSEX,
about 2021–2026, one file per expiry; licence CC BY-NC 4.0, personal research only).

The trade's timing comes from the model (entry at the signal bar's close, exit when the index
stop, trailing stop or 15:15 is hit). Prices come from the option itself:
  entry  = last traded price of that strike in the minute before the signal bar closed
  exit   = last traded price in the minute before the model's exit; if the option's own
           low falls through the 35% premium stop first, the trade exits there
  best / worst while held = the option's own minute highs and lows
Trades whose contract has no trade in the 5 minutes before entry are left out (counted).
"""
from __future__ import annotations

import datetime as dt
import os
from pathlib import Path

import pandas as pd

from .costs import round_trip
from .report import by, stats

REPO = "thetrademarkk/india-index-options-1m"
SYMBOL = {"NIFTY": "NIFTY", "BANKNIFTY": "BANKNIFTY", "SENSEX": "SENSEX"}
_files: list | None = None


def available() -> bool:
    try:
        import huggingface_hub  # noqa: F401
        import pyarrow  # noqa: F401
    except ImportError:
        return False
    return bool(os.environ.get("REAL_PREMIUMS"))


def _list() -> list:
    global _files
    if _files is None:
        from huggingface_hub import HfApi
        _files = HfApi().list_repo_files(REPO, repo_type="dataset")
    return _files


def _load_expiry(sym: str, expiry: str, wanted: set) -> dict:
    """{(strike, type): DataFrame indexed by minute (IST, naive)} for the wanted contracts."""
    from huggingface_hub import hf_hub_download
    f = f"options/{sym}/{expiry}.parquet"
    if f not in set(_list()):
        return {}
    df = pd.read_parquet(hf_hub_download(REPO, f, repo_type="dataset"),
                         columns=["timestamp", "high", "low", "close", "strike", "option_type"])
    df["strike"] = df["strike"].astype(float)
    keys = pd.Series(list(zip(df["strike"], df["option_type"])))
    df = df[keys.isin(wanted).to_numpy()]
    ts = pd.to_datetime(df["timestamp"])
    if ts.dt.tz is not None:
        ts = ts.dt.tz_convert("Asia/Kolkata").dt.tz_localize(None)
    df = df.assign(ts=ts.to_numpy())
    out = {}
    for k, g in df.groupby(["strike", "option_type"]):
        out[(float(k[0]), k[1])] = g.set_index("ts").sort_index()[["high", "low", "close"]]
    return out


def reprice(trades: list[dict], index: str, cfg: dict, premium_stop: float) -> tuple[list[dict], dict]:
    sym = SYMBOL.get(index)
    exch = cfg["indices"][index]["exchange"]
    if not sym:
        return [], {}
    todo = [t for t in trades if t.get("status") == "closed"]
    by_exp: dict = {}
    for t in todo:
        by_exp.setdefault(t["expiry"], []).append(t)
    out, miss_file, miss_px = [], 0, 0
    for exp, ts_ in sorted(by_exp.items()):
        wanted = {(float(t["strike"]), t["side"]) for t in ts_}
        try:
            series = _load_expiry(sym, exp, wanted)
        except Exception:  # noqa: BLE001
            series = {}
        if not series:
            miss_file += len(ts_)
            continue
        for t in ts_:
            s = series.get((float(t["strike"]), t["side"]))
            if s is None:
                miss_px += 1
                continue
            t_in = dt.datetime.fromisoformat(f"{t['date']} {t['time']}")
            t_out = dt.datetime.fromisoformat(f"{t['date']} {t['exit_time']}")
            before = s.loc[t_in - dt.timedelta(minutes=5): t_in - dt.timedelta(minutes=1)]
            if before.empty:
                miss_px += 1
                continue
            e = float(before["close"].iloc[-1])
            if e < 1:
                miss_px += 1
                continue
            held = s.loc[t_in: t_out - dt.timedelta(minutes=1)]
            reason = t["exit_reason"]
            floor = e * (1 - premium_stop) if premium_stop else None
            x = None
            if floor is not None and not held.empty:
                hit = held[held["low"] <= floor]
                if not hit.empty:
                    x, reason = floor, "premium stop"
                    held = held.loc[: hit.index[0]]
            if x is None:
                last = s.loc[: t_out - dt.timedelta(minutes=1)]
                x = float(last["close"].iloc[-1]) if not last.empty else e
                if reason == "premium stop":          # model hit its stop, the real option didn't
                    reason = "premium stop (model)"
            hi = float(held["high"].max()) if not held.empty else max(e, x)
            lo = float(held["low"].min()) if not held.empty else min(e, x)
            if reason == "premium stop":
                lo = x                                # filled at the stop level
            c = round_trip(cfg, exch, t["qty"], e, x)
            r = dict(t)
            r.update({"prem_entry_model": t["prem_entry"], "prem_exit_model": t["prem_exit"], "net_pct_model": t["net_pct"],
                      "prem_entry": round(e, 2), "prem_exit": round(x, 2), "exit_reason": reason,
                      "gross_rs": round(c["gross"], 2), "charges_rs": round(c["charges"] + c["slippage"], 2),
                      "net_rs": round(c["net"], 2), "net_pct": round(c["net_pct"], 4),
                      "mfe_pct": round(max(hi, x) / e - 1, 4), "mae_pct": round(min(lo, x) / e - 1, 4),
                      "prem_source": "real (1-min)"})
            out.append(r)
    model_same = [t for t in todo if any(o["key"] == t["key"] for o in out)] if len(out) < 5000 else []
    if len(out) >= 5000:
        keys = {o["key"] for o in out}
        model_same = [t for t in todo if t["key"] in keys]
    summary = {
        "trades_model": len(todo), "priced": len(out), "no_file": miss_file, "no_price": miss_px,
        "period": {"from": min((o["date"] for o in out), default=None), "to": max((o["date"] for o in out), default=None)},
        "real": stats(out), "model_same_trades": stats(model_same),
        "by_year_real": by(out, lambda x: x["date"][:4]),
        "by_year_model": by(model_same, lambda x: x["date"][:4]),
        "by_setup_real": by(out, "setup"),
        "entry_gap_pct": round(float(pd.Series([o["prem_entry"] / o["prem_entry_model"] - 1 for o in out]).median()), 4) if out else None,
    }
    return out, summary
