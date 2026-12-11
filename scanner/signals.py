"""Setups, entry rules and the trade simulator shared by the live scanner and the backtest.

A day is replayed bar by bar. At the close of each 5-minute bar the engine checks
the setups; a signal buys the ATM call (CE) or put (PE) of the nearest weekly expiry
at that bar's close and manages it with an exit plan on the index:
stop = entry -/+ stop_atr x ATR, target = stop distance x target_r, stop to breakeven
after trail_r, an option-premium stop, and a forced exit at the square-off time.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from . import bs
from .config import hm, lot_size
from .costs import round_trip
from .expiry import contract_expiry
from .indicators import score_row

TREND_SETUPS = ("orb", "pdh_pdl_break", "ema_cross", "vwap_pullback", "late_trend")
SETUP_ORDER = ("orb", "pdh_pdl_break", "ema_cross", "vwap_pullback", "late_trend", "vwap_reversion")
SETUP_LABEL = {
    "orb": "Opening-range breakout",
    "pdh_pdl_break": "Previous-day high/low break",
    "ema_cross": "9/21 EMA cross",
    "vwap_pullback": "Trend pullback to EMA/VWAP",
    "vwap_reversion": "Stretched-move reversion to VWAP",
    "late_trend": "Afternoon trend continuation",
}


@dataclass
class ExitRule:
    stop_atr: float = 1.0
    target_r: float = 2.0
    trail: bool = True
    trail_r: float = 1.0
    premium_stop: float = 0.35
    chandelier: float = 0.0          # >0: after trail_r, stop follows the best price minus this many ATRs

    @classmethod
    def from_cfg(cls, cfg: dict) -> "ExitRule":
        e = cfg["exits"]
        return cls(e["stop_atr"], e.get("target_r") or 0, e.get("trail_to_breakeven_r") is not None,
                   float(e.get("trail_to_breakeven_r") or 1.0), float(e.get("premium_stop") or 0),
                   float(e.get("chandelier_atr") or 0))

    @property
    def name(self) -> str:
        n = f"{self.stop_atr:g}xATR stop, " + (f"{self.target_r:g}R target" if self.target_r else "no target")
        if self.trail:
            n += f", trail {self.chandelier:g} ATR" if self.chandelier else ", breakeven trail"
        return n


def bar_end(ts: pd.Timestamp, minutes: int) -> dt.datetime:
    return (ts + pd.Timedelta(minutes=minutes)).to_pydatetime()


# ---------------------------------------------------------------- setups
def _nan(v) -> bool:
    return v is None or v != v


def detect_setups(rows, i: int, cfg: dict) -> list[tuple[str, str, str]]:
    """Setups that trigger on the close of bar i: (setup, side, reason).

    rows: list of dict records (or a DataFrame) from add_indicators."""
    if isinstance(rows, pd.DataFrame):
        r = rows.iloc[i].to_dict()
    else:
        r = rows[i]
    if _nan(r.get("p_close")) or r["bar_no"] < 3:
        return []
    sc = cfg["signals"]["setups"]
    sg = cfg["signals"]
    out = []
    a = r["atr"]
    mins = cfg["session"]["bar_minutes"]
    end_t = (r["ts"] + pd.Timedelta(minutes=mins)).time()

    if sc.get("orb") and not _nan(r["or_high"]) and r["bar_no"] >= cfg["session"]["opening_range_bars"] \
            and end_t <= hm(cfg["session"]["orb_valid_until"]):
        if r["close"] > r["or_high"] and r["p_close"] <= r["or_high"] and r["orb_up_before"] == 0:
            out.append(("orb", "CE", f"Closed above the opening-range high {r['or_high']:.0f}"))
        elif r["close"] < r["or_low"] and r["p_close"] >= r["or_low"] and r["orb_dn_before"] == 0:
            out.append(("orb", "PE", f"Closed below the opening-range low {r['or_low']:.0f}"))

    if sc.get("pdh_pdl_break") and not _nan(r["pdh"]):
        if r["close"] > r["pdh"] and r["p_close"] <= r["pdh"]:
            out.append(("pdh_pdl_break", "CE", f"Closed above yesterday's high {r['pdh']:.0f}"))
        elif r["close"] < r["pdl"] and r["p_close"] >= r["pdl"]:
            out.append(("pdh_pdl_break", "PE", f"Closed below yesterday's low {r['pdl']:.0f}"))

    if sc.get("ema_cross"):
        if r["p_ema_f"] <= r["p_ema_s"] and r["ema_f"] > r["ema_s"] and r["close"] > r["vwap"] and r["rsi"] > 55:
            out.append(("ema_cross", "CE", "9 EMA crossed above 21 EMA, above VWAP, RSI > 55"))
        elif r["p_ema_f"] >= r["p_ema_s"] and r["ema_f"] < r["ema_s"] and r["close"] < r["vwap"] and r["rsi"] < 45:
            out.append(("ema_cross", "PE", "9 EMA crossed below 21 EMA, below VWAP, RSI < 45"))

    if sc.get("vwap_pullback") and not _nan(r.get("touch_up3")):
        if r["st_dir"] == 1 and r["ema_f"] > r["ema_s"] and r["close"] > r["vwap"]:
            if r["touch_up3"] >= 1 and r["close"] > r["p_high"] and r["close"] > r["open"]:
                out.append(("vwap_pullback", "CE", "Uptrend dipped to the 21 EMA/VWAP and resumed"))
        elif r["st_dir"] == -1 and r["ema_f"] < r["ema_s"] and r["close"] < r["vwap"]:
            if r["touch_dn3"] >= 1 and r["close"] < r["p_low"] and r["close"] < r["open"]:
                out.append(("vwap_pullback", "PE", "Downtrend bounced to the 21 EMA/VWAP and rolled over"))

    if sc.get("late_trend") and end_t == hm(sg.get("late_trend_time", "14:15")):
        # intraday momentum: a strong move since the open tends to carry into the close
        exp_move = float(r.get("_iv") or 0.14) / np.sqrt(252)
        k = float(sg.get("late_trend_min_move", 0.5))
        if r["day_ret"] > k * exp_move and r["close"] > r["vwap"]:
            out.append(("late_trend", "CE", f"Up {r['day_ret'] * 100:.2f}% since the open, above VWAP, into the close"))
        elif r["day_ret"] < -k * exp_move and r["close"] < r["vwap"]:
            out.append(("late_trend", "PE", f"Down {abs(r['day_ret']) * 100:.2f}% since the open, below VWAP, into the close"))

    if sc.get("vwap_reversion") and end_t >= dt.time(10, 30):
        k = float(sg.get("reversion_stretch_atr", 2.0))
        if r["p_close"] < r["p_vwap"] - k * a and r["p_rsi"] < 30 and r["close"] > r["open"] and r["close"] > r["p_high"]:
            out.append(("vwap_reversion", "CE", f"Fell {k:g} ATR below VWAP, RSI < 30, bullish reversal bar"))
        elif r["p_close"] > r["p_vwap"] + k * a and r["p_rsi"] > 70 and r["close"] < r["open"] and r["close"] < r["p_low"]:
            out.append(("vwap_reversion", "PE", f"Rose {k:g} ATR above VWAP, RSI > 70, bearish reversal bar"))

    order = {s_: n for n, s_ in enumerate(SETUP_ORDER)}
    return sorted(out, key=lambda x: order[x[0]])


# ---------------------------------------------------------------- pricing helpers
def iv_at(vix_map: dict, ts: pd.Timestamp, cfg: dict, index: str) -> float:
    v = None
    if vix_map:
        v = vix_map.get(ts)
        if v is None:
            # last known VIX at or before ts
            keys = vix_map.get("_keys")
            if keys is not None:
                pos = keys.searchsorted(ts, side="right") - 1
                if pos >= 0:
                    v = vix_map["_vals"][pos]
    if v is None or not np.isfinite(v):
        v = 14.0
    p = cfg["pricing"]
    return max(float(p.get("min_iv", 0.08)), v / 100 * float(p.get("iv_multiplier", {}).get(index, 1.0)))


def make_vix_map(vix: pd.DataFrame | None) -> dict:
    if vix is None or vix.empty:
        return {}
    v = vix.sort_values("ts")
    m = dict(zip(v["ts"], v["close"]))
    m["_keys"] = pd.DatetimeIndex(v["ts"])
    m["_vals"] = v["close"].to_numpy()
    return m


def scaled_vix(vix: pd.DataFrame, idx_bars: pd.DataFrame | None, nifty_bars: pd.DataFrame | None,
               default: float) -> pd.DataFrame:
    """India VIX scaled for an index without its own VIX (Bank Nifty, FinNifty):
    VIX x (index's 20-day realised volatility / NIFTY's), using only earlier days."""
    if vix is None or vix.empty:
        return vix
    ratio = None
    if idx_bars is not None and nifty_bars is not None and len(idx_bars) and len(nifty_bars):
        a = idx_bars.groupby(idx_bars["ts"].dt.date)["close"].last()
        b = nifty_bars.groupby(nifty_bars["ts"].dt.date)["close"].last()
        j = pd.concat([a.rename("i"), b.rename("n")], axis=1).dropna()
        if len(j) > 10:
            r = np.log(j).diff()
            ratio = (r["i"].rolling(20, min_periods=8).std() / r["n"].rolling(20, min_periods=8).std()).shift(1)
            ratio = ratio.clip(0.7, 2.5)
    out = vix[["ts", "close"]].copy()
    d = out["ts"].dt.date
    out["close"] = out["close"] * (d.map(ratio).fillna(default).to_numpy() if ratio is not None else default)
    return out


def index_vix_maps(cfg: dict, vix: pd.DataFrame, bars: dict) -> dict:
    """One IV map per index: India VIX for NIFTY/SENSEX, scaled VIX for the others."""
    rel = cfg["pricing"].get("iv_relative") or {}
    base = make_vix_map(vix)
    out = {}
    for idx in cfg["indices"]:
        if idx in rel:
            out[idx] = make_vix_map(scaled_vix(vix, bars.get(idx), bars.get("NIFTY"), float(rel[idx])))
        else:
            out[idx] = base
    return out


def pick_strike(spot: float, step: int, side: str, choice: str) -> float:
    atm = round(spot / step) * step
    if choice == "itm1":
        return atm - step if side == "CE" else atm + step
    if choice == "otm1":
        return atm + step if side == "CE" else atm - step
    return atm


# ---------------------------------------------------------------- day replay
@dataclass
class DayState:
    trades: int = 0
    cooldown_until: int = -1
    open_trade: dict | None = None
    done: list = field(default_factory=list)


def replay(df: pd.DataFrame, cfg: dict, index: str, vix_map: dict, trading_days: set,
           rule: ExitRule | None = None, use_score_gate: bool = True,
           premium_override: dict | None = None, upto: int | None = None) -> list[dict]:
    """Replay every day in df (indicator frame) and return the trades.

    premium_override: {signal_key: (premium, iv)} live entry premiums from the option chain.
    upto: stop replay after this row (live mode: last closed bar); open trades stay open.
    """
    rule = rule or ExitRule.from_cfg(cfg)
    ic = cfg["indices"][index]
    s = cfg["session"]
    sig = cfg["signals"]
    mins = int(s["bar_minutes"])
    r_free = float(cfg["pricing"]["risk_free"])
    t_from, t_to = hm(s["no_entry_before"]), hm(s["no_entry_after"])
    t_sq = hm(s["square_off"])
    t_exp_cut = hm(s.get("expiry_day_no_entry_after", s["no_entry_after"]))
    holidays = {dt.date.fromisoformat(str(h)) for h in (cfg.get("holidays") or [])}
    trades: list[dict] = []
    state = DayState()
    cur_date = None
    last = len(df) - 1 if upto is None else min(upto, len(df) - 1)
    rows = df.to_dict("records")

    for i in range(last + 1):
        r = rows[i]
        if r["date"] != cur_date:
            if state.open_trade:                         # should not happen (square-off), but close safely
                _close(state.open_trade, rows[i - 1], "day end", rows[i - 1]["close"], cfg, vix_map, index, r_free, mins)
                trades.append(state.open_trade)
            cur_date, state = r["date"], DayState()
        end = bar_end(r["ts"], mins)
        end_t = end.time()

        # 1) manage the open trade on this bar
        t = state.open_trade
        if t is not None and t.get("_pending") and i > t["_entry_i"]:
            _fill_next_open(t, r, cfg, vix_map, index, r_free)
        if t is not None and i > t["_entry_i"]:
            if _step(t, r, i, cfg, vix_map, index, r_free, mins, rule, end_t >= t_sq):
                trades.append(t)
                state.open_trade = None
                state.cooldown_until = i + int(sig["cooldown_bars"])
        if end_t >= t_sq or state.open_trade is not None:
            continue

        # 2) look for a new entry at this bar's close
        if not (t_from <= end_t <= t_to) or state.trades >= int(sig["max_trades_per_day"]) or i < state.cooldown_until:
            continue
        expiry = contract_expiry(ic, r["date"], trading_days, holidays)
        is_exp = expiry == r["date"]
        if is_exp and end_t > t_exp_cut:
            continue
        r["_iv"] = iv_at(vix_map, r["ts"], cfg, index)
        setups = detect_setups(rows, i, cfg)
        if not setups:
            continue
        min_rv = float(sig.get("min_rv_iv") or 0)
        if min_rv:
            gated = set(sig.get("min_rv_iv_setups") or SETUP_ORDER)
            rv_ok = r.get("rv_day") == r.get("rv_day") and r["rv_day"] / r["_iv"] >= min_rv
            setups = [x for x in setups if rv_ok or x[0] not in gated]
            if not setups:
                continue
        score, parts = score_row(r, cfg["score_weights"])
        chosen = None
        for name, side, why in setups:
            direction = 1 if side == "CE" else -1
            if name in TREND_SETUPS and use_score_gate and score * direction < float(sig["min_score"]):
                continue
            chosen = (name, side, why)
            break
        if not chosen:
            continue
        name, side, why = chosen
        spot = float(r["close"])
        strike = pick_strike(spot, int(ic["strike_step"]), side, cfg["strike"]["choice"])
        tyr = bs.years_to_expiry(end, expiry)
        key = f"{index}|{end:%Y-%m-%d %H:%M}|{side}"
        src = "model"
        if premium_override and key in premium_override:
            prem, iv = premium_override[key]
            src = "option chain"
        else:
            iv = iv_at(vix_map, r["ts"], cfg, index)
            prem = bs.price(spot, strike, tyr, iv, r_free, side)
        if prem < 1:
            continue
        risk = rule.stop_atr * float(r["atr"])
        d = 1 if side == "CE" else -1
        lots = int(cfg.get("tracking", {}).get("lots", 1))
        qty = lot_size(cfg, index, expiry) * lots
        t = {
            "key": key, "index": index, "date": str(r["date"]), "time": f"{end:%H:%M}",
            "setup": name, "setup_label": SETUP_LABEL[name], "side": side, "why": why,
            "score": score, "parts": parts, "spot_entry": round(spot, 2), "atr": round(float(r["atr"]), 2),
            "strike": strike, "expiry": str(expiry), "expiry_day": is_exp, "iv": round(iv, 4),
            "prem_entry": round(prem, 2), "prem_source": src,
            "delta": round(bs.delta(spot, strike, tyr, iv, r_free, side), 3),
            "stop_u": round(spot - d * risk, 2),
            "target_u": round(spot + d * rule.target_r * risk, 2) if rule.target_r else None,
            "risk_pts": round(risk, 2), "prem_stop": round(prem * (1 - rule.premium_stop), 2) if rule.premium_stop else None,
            "qty": qty, "lot_size": lot_size(cfg, index, expiry), "exit_rule": rule.name,
            "vix": round(iv * 100 / float(cfg["pricing"].get("iv_multiplier", {}).get(index, 1.0)), 2),
            "status": "open", "mfe_pct": 0.0, "mae_pct": 0.0,
            "_entry_i": i, "_stop": spot - d * risk, "_d": d, "_trailed": False, "_best": spot,
        }
        t["prem_target_est"] = round(bs.price(t["target_u"], strike, max(tyr - 30 / bs.YEAR_MIN, 1 / bs.YEAR_MIN), iv, r_free, side), 2) \
            if t["target_u"] else None
        if sig.get("entry", "close") == "next_open":
            t["_pending"] = True
        state.open_trade = t
        state.trades += 1

    if state.open_trade is not None:
        trades.append(state.open_trade)                   # still open (live)
    for t in trades:
        for k in [k for k in t if k.startswith("_")]:
            t.pop(k)
    return trades


def _fill_next_open(t, r, cfg, vix_map, index, r_free):
    """Enter at the next bar's open instead of the signal bar's close (time to see the call and act)."""
    shift = float(r["open"]) - t["spot_entry"]
    t["spot_entry"] = round(float(r["open"]), 2)
    t["stop_u"] = round(t["stop_u"] + shift, 2)
    t["_stop"] += shift
    t["_best"] = t["spot_entry"]
    if t["target_u"]:
        t["target_u"] = round(t["target_u"] + shift, 2)
    if t["prem_source"] != "option chain":
        when = r["ts"].to_pydatetime() if hasattr(r["ts"], "to_pydatetime") else r["ts"]
        tyr = bs.years_to_expiry(when, dt.date.fromisoformat(t["expiry"]))
        iv = iv_at(vix_map, r["ts"], cfg, index)
        t["prem_entry"] = round(max(1.0, bs.price(t["spot_entry"], t["strike"], tyr, iv, r_free, t["side"])), 2)
        t["iv"] = round(iv, 4)
        if t.get("prem_stop") is not None:
            t["prem_stop"] = round(t["prem_entry"] * (1 - float(cfg["exits"].get("premium_stop") or 0)), 2)
    t["_pending"] = False


def _prem(t, spot, ts_end: dt.datetime, cfg, vix_map, index, r_free, bar_ts):
    tyr = bs.years_to_expiry(ts_end, dt.date.fromisoformat(t["expiry"]))
    if t["prem_source"] == "option chain":
        iv = t["iv"]                                       # hold the IV implied by the live entry price
    else:
        iv = iv_at(vix_map, bar_ts, cfg, index)
    return bs.price(spot, t["strike"], tyr, iv, r_free, t["side"])


def _step(t, r, i, cfg, vix_map, index, r_free, mins, rule: ExitRule, square_off: bool) -> bool:
    """Process bar r for open trade t. Returns True when the trade closed."""
    d = t["_d"]
    end = bar_end(r["ts"], mins)
    adverse = r["low"] if d == 1 else r["high"]
    favour = r["high"] if d == 1 else r["low"]
    p_adv = _prem(t, adverse, end, cfg, vix_map, index, r_free, r["ts"])
    p_fav = _prem(t, favour, end, cfg, vix_map, index, r_free, r["ts"])
    e = t["prem_entry"]
    t["mfe_pct"] = max(t["mfe_pct"], (p_fav - e) / e)

    stop = t["_stop"]
    # stop on the index (checked first: conservative when stop and target share a bar)
    if (d == 1 and r["low"] <= stop) or (d == -1 and r["high"] >= stop):
        px = min(r["open"], stop) if d == 1 else max(r["open"], stop)
        reason = ("trailing stop" if rule.chandelier else "breakeven stop") if t["_trailed"] else "stop"
        p_stop = _prem(t, px, end, cfg, vix_map, index, r_free, r["ts"])
        floor = e * (1 - rule.premium_stop) if rule.premium_stop else 0
        # the premium stop is reached first on the way down to the index stop, unless the bar opened beyond both
        p_open = _prem(t, r["open"], end, cfg, vix_map, index, r_free, r["ts"])
        if rule.premium_stop and p_stop < floor and p_open > floor:
            _close(t, r, "premium stop", None, cfg, vix_map, index, r_free, mins, prem=floor)
        else:
            _close(t, r, reason, px, cfg, vix_map, index, r_free, mins)
        return True
    if rule.premium_stop and p_adv <= e * (1 - rule.premium_stop):
        _close(t, r, "premium stop", None, cfg, vix_map, index, r_free, mins, prem=e * (1 - rule.premium_stop))
        return True
    tgt = t["target_u"]
    if tgt and ((d == 1 and r["high"] >= tgt) or (d == -1 and r["low"] <= tgt)):
        px = max(r["open"], tgt) if d == 1 else min(r["open"], tgt)
        _close(t, r, "target", px, cfg, vix_map, index, r_free, mins)
        return True
    t["mae_pct"] = min(t["mae_pct"], (p_adv - e) / e)      # no exit on this bar: the low point was held
    if square_off:
        _close(t, r, "time (square-off)", r["close"], cfg, vix_map, index, r_free, mins)
        return True
    t["_best"] = max(t["_best"], favour) if d == 1 else min(t["_best"], favour)
    if rule.trail:
        moved = (t["_best"] - t["spot_entry"]) * d
        if not t["_trailed"] and moved >= rule.trail_r * t["risk_pts"]:
            t["_stop"] = t["spot_entry"]
            t["_trailed"] = True
        if t["_trailed"] and rule.chandelier:
            ch = t["_best"] - d * rule.chandelier * t["atr"]
            t["_stop"] = max(t["_stop"], ch) if d == 1 else min(t["_stop"], ch)
    return False


def _close(t, r, reason, spot_px, cfg, vix_map, index, r_free, mins, prem=None):
    end = bar_end(r["ts"], mins)
    if prem is None:
        prem = _prem(t, float(spot_px), end, cfg, vix_map, index, r_free, r["ts"])
        t["spot_exit"] = round(float(spot_px), 2)
    else:
        t["spot_exit"] = None
    prem = max(0.05, prem)
    exch = cfg["indices"][index]["exchange"]
    c = round_trip(cfg, exch, t["qty"], t["prem_entry"], prem)
    t.update({
        "status": "closed", "exit_time": f"{end:%H:%M}", "exit_reason": reason,
        "prem_exit": round(prem, 2), "gross_rs": round(c["gross"], 2), "charges_rs": round(c["charges"] + c["slippage"], 2),
        "net_rs": round(c["net"], 2), "net_pct": round(c["net_pct"], 4),
    })
    t["mfe_pct"] = round(max(t["mfe_pct"], (prem - t["prem_entry"]) / t["prem_entry"]), 4)
    t["mae_pct"] = round(min(t["mae_pct"], (prem - t["prem_entry"]) / t["prem_entry"]), 4)
