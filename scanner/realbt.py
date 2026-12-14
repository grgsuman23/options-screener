"""Backtest engine on real option prices (5-minute panel built from 1-minute traded prices).

Strategies (all intraday, everything closed by 15:15 IST):
  sell  — hedged short straddle / strangle (iron fly / iron condor) with a stop on each short leg,
          the classic intraday premium-selling set-up of Indian prop desks
  spread — directional credit spread (bull put / bear call) taken in the direction of the trend score
  buy   — the model-2 signals (trend pullback, afternoon trend) bought and managed on the option's
          own price: premium stop, then a trailing stop from the best premium

Risk and costs are what a desk would use: per-lot sizing, margin = defined maximum loss of the
hedged structure, brokerage, STT, exchange/SEBI fees, stamp duty, GST, and slippage of
max(0.5% of the price, ₹0.25) on every leg, each way. Fills at a stop are at the stop price, or at
the bar's open when it gapped through.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from .config import ROOT, lot_size
from .indicators import add_indicators, score_row

BARS = 75
T0 = dt.time(9, 15)


def bar_of(t: dt.time) -> int:
    """Index of the 5-minute bar that ENDS at time t (bar 0 = 09:15–09:20)."""
    return (t.hour * 60 + t.minute - (9 * 60 + 15)) // 5 - 1


# ---------------------------------------------------------------- data
@dataclass
class Day:
    date: dt.date
    expiry: dt.date
    dte: int                       # trading days to expiry (0 = expiry day)
    spot: dict                     # arrays per field, length BARS (NaN where missing)
    strikes: np.ndarray            # sorted strikes
    px: dict                       # 'o','h','l','c' -> array (2 types [CE, PE], n strikes, BARS)
    vix: float
    feats: dict = field(default_factory=dict)

    def k(self, strike: float) -> int | None:
        i = np.searchsorted(self.strikes, strike)
        return int(i) if i < len(self.strikes) and self.strikes[i] == strike else None


class Market:
    def __init__(self, index: str, cfg: dict, panel_path=None, start="2021-01-01"):
        self.index, self.cfg = index, cfg
        ic = cfg["indices"][index]
        self.step = int(ic["strike_step"])
        self.exchange = ic["exchange"]
        spot = pd.read_csv(ROOT / "data" / "history" / f"{index}_5m_long.csv.gz", parse_dates=["ts"])
        spot = spot[spot["ts"] >= pd.Timestamp(start) - pd.Timedelta(days=60)]
        self.sp = add_indicators(spot, cfg)
        v = pd.read_csv(ROOT / "data" / "history" / "VIX_daily.csv", parse_dates=["date"]).sort_values("date")
        self.vix_prev = dict(zip(v["date"].dt.date, v["close"].shift(1)))     # known before the open
        panel_path = panel_path or ROOT / "build" / f"options_{index}_5m.parquet"
        op = pd.read_parquet(panel_path)
        op["date"] = op["ts"].dt.date
        op = op[op["ts"] >= pd.Timestamp(start)]
        op["bi"] = ((op["ts"] - pd.to_datetime(op["date"]) - pd.Timedelta(hours=9, minutes=15)) / pd.Timedelta(minutes=5)).astype(int)
        op = op[(op["bi"] >= 0) & (op["bi"] < BARS)]
        self.days: dict[dt.date, Day] = {}
        sp_by_day = {d: g for d, g in self.sp.groupby("date")}
        expiries = sorted(op["expiry"].dt.date.unique())
        for d, g in op.groupby("date"):
            if d not in sp_by_day:
                continue
            e0 = g["expiry"].min()
            g = g[g["expiry"] == e0]
            strikes = np.sort(g["strike"].unique()).astype(float)
            pos = {s: i for i, s in enumerate(strikes)}
            arr = {f: np.full((2, len(strikes), BARS), np.nan, dtype=np.float32) for f in "ohlc"}
            ti = (g["type"].astype(str) == "PE").to_numpy().astype(int)
            si = g["strike"].map(pos).to_numpy()
            bi = g["bi"].to_numpy()
            for f in "ohlc":
                arr[f][ti, si, bi] = g[f].to_numpy()
            # carry the last price forward through bars with no trade (high/low = last close)
            c = pd.DataFrame(arr["c"].reshape(-1, BARS)).T.ffill().T.to_numpy().reshape(arr["c"].shape)
            for f in "ohl":
                a = arr[f]
                arr[f] = np.where(np.isnan(a), c, a)
            arr["c"] = c
            # open interest (carried forward) and traded volume per bar
            oi = np.full(c.shape, np.nan, dtype=np.float32)
            vol = np.zeros(c.shape, dtype=np.float32)
            if "oi" in g:
                oi[ti, si, bi] = g["oi"].to_numpy()
                oi = pd.DataFrame(oi.reshape(-1, BARS)).T.ffill().T.to_numpy().reshape(c.shape)
            if "v" in g:
                vol[ti, si, bi] = g["v"].to_numpy()
            arr["oi"], arr["v"] = oi, vol
            s = sp_by_day[d].sort_values("ts")
            sb = ((s["ts"] - pd.to_datetime(s["date"]) - pd.Timedelta(hours=9, minutes=15)) / pd.Timedelta(minutes=5)).astype(int).to_numpy()
            spot_arr = {}
            for f in ("open", "high", "low", "close", "vwap", "atr", "rsi", "ema_f", "ema_s", "st_dir", "rv_day", "day_ret",
                      "pdh", "pdl", "pdc", "cpr_top", "cpr_bot", "or_high", "or_low"):
                a = np.full(BARS, np.nan)
                ok = (sb >= 0) & (sb < BARS)
                a[sb[ok]] = s[f].to_numpy()[ok]
                spot_arr[f] = a
            score = np.full(BARS, np.nan)
            recs = s.to_dict("records")
            for r, b in zip(recs, sb):
                if 0 <= b < BARS and not np.isnan(r["atr"]):
                    score[b] = score_row(r, cfg["score_weights"])[0]
            spot_arr["score"] = score
            e = e0.date()
            dte = sum(1 for x in sp_by_day if d < x <= e) if e > d else 0
            self.days[d] = Day(d, e, dte, spot_arr, strikes, arr, float(self.vix_prev.get(d, np.nan)))
        for d, day in self.days.items():
            o, pdc = day.spot["open"][0], day.spot["pdc"][0]
            day.feats = {"gap": (o / pdc - 1) if pdc == pdc and pdc else 0.0, "weekday": d.weekday()}
        self.dates = sorted(self.days)

    def lot(self, d: dt.date) -> int:
        return lot_size(self.cfg, self.index, d)


# ---------------------------------------------------------------- costs
def leg_cost(cfg: dict, exchange: str, buy: float, sell: float, qty: int, slip_pct=0.005, slip_min=0.25) -> float:
    """All charges + slippage for one leg's round trip, in ₹."""
    c = cfg["costs"]
    sb, ss = max(buy * slip_pct, slip_min), max(sell * slip_pct, slip_min)
    bv, sv = (buy + sb) * qty, max(0.05, sell - ss) * qty
    turnover = bv + sv
    brokerage = 2 * float(c["brokerage_per_order"])
    stt = sv * float(c["stt_sell"])
    exch = turnover * float(c["exchange_txn"][exchange])
    sebi = turnover * float(c["sebi_per_crore"]) / 1e7
    stamp = bv * float(c["stamp_buy"])
    gst = (brokerage + exch + sebi) * float(c["gst"])
    return brokerage + stt + exch + sebi + stamp + gst + (sb + ss) * qty


# ---------------------------------------------------------------- strategies
def _px(day: Day, f: str, t: int, k: int, b: int) -> float:
    return float(day.px[f][t, k, b])


def sell_structure(m: Market, day: Day, p: dict) -> dict | None:
    """Hedged short straddle/strangle with per-leg stops."""
    ib = bar_of(p["entry"])
    ix = bar_of(p.get("exit", dt.time(15, 15)))
    sp = day.spot["close"][ib]
    if np.isnan(sp):
        return None
    atm = round(sp / m.step) * m.step
    off, w = int(p.get("offset", 0)), int(p.get("wing", 6))
    legs = [  # (type, strike, side): side -1 = short, +1 = long hedge
        (0, atm + off * m.step, -1), (1, atm - off * m.step, -1),
        (0, atm + (off + w) * m.step, +1), (1, atm - (off + w) * m.step, +1),
    ]
    ks = [day.k(s) for _, s, _ in legs]
    if any(k is None for k in ks):
        return None
    entry = [_px(day, "c", t, k, ib) for (t, _, _), k in zip(legs, ks)]
    if any(np.isnan(x) or x <= 0 for x in entry):
        return None
    if min(entry[0], entry[1]) < p.get("min_premium", 5):
        return None
    qty = m.lot(day.date)
    sl = float(p.get("sl", 0.3))
    stop = [entry[i] * (1 + sl) if legs[i][2] < 0 else None for i in range(4)]
    exit_px = [None] * 4
    exit_bar = [None] * 4
    reason = "time"
    max_loss = p.get("max_loss_rs")
    target = p.get("target_rs")
    for b in range(ib + 1, ix + 1):
        for i in (0, 1):                                  # short legs: stop on the bar's high
            if exit_px[i] is None:
                hi, op = _px(day, "h", legs[i][0], ks[i], b), _px(day, "o", legs[i][0], ks[i], b)
                if hi >= stop[i]:
                    exit_px[i] = max(op, stop[i]) if op == op else stop[i]
                    exit_bar[i] = b
                    if p.get("close_wing_on_stop", True):
                        j = i + 2
                        exit_px[j] = _px(day, "c", legs[j][0], ks[j], b)
                        exit_bar[j] = b
                    o = 1 - i                              # other short leg: stop to its entry price
                    if p.get("sl_to_cost") and exit_px[o] is None:
                        stop[o] = min(stop[o], entry[o])
        if all(x is not None for x in exit_px[:2]):
            reason = "both stopped"
            break
        if max_loss or target:                            # whole-position MTM on closes
            mtm = 0.0
            for i, (t, _, side) in enumerate(legs):
                cur = exit_px[i] if exit_px[i] is not None else _px(day, "c", t, ks[i], b)
                mtm += (cur - entry[i]) * side * qty
            if max_loss and mtm <= -max_loss:
                reason = "max loss"
                for i, (t, _, _) in enumerate(legs):
                    if exit_px[i] is None:
                        exit_px[i], exit_bar[i] = _px(day, "c", t, ks[i], b), b
                break
            if target and mtm >= target:
                reason = "target"
                for i, (t, _, _) in enumerate(legs):
                    if exit_px[i] is None:
                        exit_px[i], exit_bar[i] = _px(day, "c", t, ks[i], b), b
                break
    for i, (t, _, _) in enumerate(legs):
        if exit_px[i] is None:
            exit_px[i], exit_bar[i] = _px(day, "c", t, ks[i], ix), ix
    gross, cost = 0.0, 0.0
    for i, (t, s, side) in enumerate(legs):
        e, x = entry[i], exit_px[i]
        gross += (x - e) * side * qty
        buy, sell = (e, x) if side > 0 else (x, e)
        cost += leg_cost(m.cfg, m.exchange, buy, sell, qty)
    credit = (entry[0] + entry[1] - entry[2] - entry[3])
    # margin ≈ defined maximum loss + exposure margin (2% of notional on each short leg)
    margin = max(1.0, (w * m.step - credit) * qty) + 2 * 0.02 * sp * qty
    net = gross - cost
    stopped = sum(1 for i in (0, 1) if exit_bar[i] is not None and exit_bar[i] < ix and reason != "max loss" and reason != "target")
    return {"date": str(day.date), "dte": day.dte, "entry": p["entry"].strftime("%H:%M"), "spot": sp, "atm": atm,
            "credit": round(credit, 2), "gross": gross, "cost": cost, "net": net, "margin": margin,
            "ret_margin": net / margin, "reason": reason, "legs_stopped": stopped, "vix": day.vix}


def credit_spread(m: Market, day: Day, p: dict) -> dict | None:
    """Bull put spread when the trend score is strongly up, bear call spread when strongly down."""
    ib = bar_of(p["entry"])
    ix = bar_of(p.get("exit", dt.time(15, 15)))
    sc, sp = day.spot["score"][ib], day.spot["close"][ib]
    if np.isnan(sc) or np.isnan(sp):
        return None
    thr = p.get("score", 50)
    if sc >= thr:
        t, d = 1, -1          # sell puts below
    elif sc <= -thr:
        t, d = 0, +1          # sell calls above
    else:
        return None
    atm = round(sp / m.step) * m.step
    off, w = int(p.get("offset", 0)), int(p.get("wing", 4))
    k_s = day.k(atm + d * off * m.step)
    k_l = day.k(atm + d * (off + w) * m.step)
    if k_s is None or k_l is None:
        return None
    es, el = _px(day, "c", t, k_s, ib), _px(day, "c", t, k_l, ib)
    if np.isnan(es) or np.isnan(el) or es - el < p.get("min_credit", 3):
        return None
    qty = m.lot(day.date)
    credit = es - el
    sl = credit * (1 + float(p.get("sl", 1.0)))       # stop when the spread costs (1+sl) x the credit
    tgt = credit * (1 - float(p.get("tp", 0.7)))
    xs, xl, reason = None, None, "time"
    for b in range(ib + 1, ix + 1):
        val = _px(day, "c", t, k_s, b) - _px(day, "c", t, k_l, b)
        if val >= sl:
            xs, xl, reason = _px(day, "c", t, k_s, b), _px(day, "c", t, k_l, b), "stop"
            break
        if val <= tgt:
            xs, xl, reason = _px(day, "c", t, k_s, b), _px(day, "c", t, k_l, b), "target"
            break
    if xs is None:
        xs, xl = _px(day, "c", t, k_s, ix), _px(day, "c", t, k_l, ix)
    gross = ((es - xs) + (xl - el)) * qty
    cost = leg_cost(m.cfg, m.exchange, xs, es, qty) + leg_cost(m.cfg, m.exchange, el, xl, qty)
    margin = max(1.0, (w * m.step - credit) * qty) + 0.02 * sp * qty
    net = gross - cost
    return {"date": str(day.date), "dte": day.dte, "entry": p["entry"].strftime("%H:%M"), "side": "bull put" if t else "bear call",
            "credit": round(credit, 2), "gross": gross, "cost": cost, "net": net, "margin": margin,
            "ret_margin": net / margin, "reason": reason, "score": sc, "vix": day.vix}


def buy_option(m: Market, day: Day, p: dict, b_entry: int, side: str) -> dict | None:
    """Buy the ATM (or ITM) option at a signal; premium stop, then trail from the best premium."""
    ix = bar_of(p.get("exit", dt.time(15, 15)))
    sp = day.spot["close"][b_entry]
    if np.isnan(sp) or b_entry >= ix:
        return None
    t = 0 if side == "CE" else 1
    atm = round(sp / m.step) * m.step
    itm = int(p.get("itm", 0))
    strike = atm - itm * m.step if t == 0 else atm + itm * m.step
    k = day.k(strike)
    if k is None:
        return None
    e = _px(day, "c", t, k, b_entry)
    if np.isnan(e) or e < 5:
        return None
    qty = m.lot(day.date)
    stop = e * (1 - p.get("sl", 0.25))
    best, x, reason, xb = e, None, "time", ix
    arm, trail = 1 + p.get("trail_after", 0.3), p.get("trail", 0.2)
    for b in range(b_entry + 1, ix + 1):
        lo, hi, op = _px(day, "l", t, k, b), _px(day, "h", t, k, b), _px(day, "o", t, k, b)
        if lo <= stop:
            x, reason, xb = (min(op, stop) if op == op else stop), "stop", b
            break
        best = max(best, hi)
        if best >= e * arm:
            stop = max(stop, best * (1 - trail))
        if p.get("tp") and hi >= e * (1 + p["tp"]):
            x, reason, xb = e * (1 + p["tp"]), "target", b
            break
    if x is None:
        x = _px(day, "c", t, k, ix)
    gross = (x - e) * qty
    cost = leg_cost(m.cfg, m.exchange, e, x, qty)
    net = gross - cost
    return {"date": str(day.date), "dte": day.dte, "entry_bar": b_entry, "side": side, "strike": strike, "prem": e,
            "exit": x, "gross": gross, "cost": cost, "net": net, "margin": e * qty, "ret_margin": net / (e * qty),
            "reason": reason, "vix": day.vix}


def debit_spread(m: Market, day: Day, p: dict, b_entry: int, side: str) -> dict | None:
    """Buy the ATM option and sell one `width` strikes further out (bull call / bear put spread).
    Stop when the spread loses `sl` of its cost; take profit at `tp` of the maximum profit."""
    ix = bar_of(p.get("exit", dt.time(15, 15)))
    sp = day.spot["close"][b_entry]
    if np.isnan(sp) or b_entry >= ix:
        return None
    t = 0 if side == "CE" else 1
    d = 1 if side == "CE" else -1
    atm = round(sp / m.step) * m.step
    w = int(p.get("width", 3))
    kb, ks = day.k(atm), day.k(atm + d * w * m.step)
    if kb is None or ks is None:
        return None
    eb, es = _px(day, "c", t, kb, b_entry), _px(day, "c", t, ks, b_entry)
    if np.isnan(eb) or np.isnan(es):
        return None
    debit = eb - es
    if debit < 3:
        return None
    qty = m.lot(day.date)
    maxp = w * m.step - debit
    stop, tgt = debit * (1 - p.get("sl", 0.4)), debit + p.get("tp", 0.6) * maxp
    xb_, xs_, reason = None, None, "time"
    for b in range(b_entry + 1, ix + 1):
        val = _px(day, "c", t, kb, b) - _px(day, "c", t, ks, b)
        if val <= stop or val >= tgt:
            xb_, xs_, reason = _px(day, "c", t, kb, b), _px(day, "c", t, ks, b), ("stop" if val <= stop else "target")
            break
    if xb_ is None:
        xb_, xs_ = _px(day, "c", t, kb, ix), _px(day, "c", t, ks, ix)
    gross = ((xb_ - eb) + (es - xs_)) * qty
    cost = leg_cost(m.cfg, m.exchange, eb, xb_, qty) + leg_cost(m.cfg, m.exchange, xs_, es, qty)
    net = gross - cost
    return {"date": str(day.date), "dte": day.dte, "entry_bar": b_entry, "side": side, "debit": round(debit, 2),
            "gross": gross, "cost": cost, "net": net, "margin": debit * qty, "ret_margin": net / (debit * qty),
            "reason": reason, "vix": day.vix}


# ---------------------------------------------------------------- running and scoring
def day_filter(day: Day, f: dict) -> bool:
    if not f:
        return True
    if "dte_max" in f and day.dte > f["dte_max"]:
        return False
    if "dte_min" in f and day.dte < f["dte_min"]:
        return False
    v = day.vix
    if v == v:
        if "vix_min" in f and v < f["vix_min"]:
            return False
        if "vix_max" in f and v > f["vix_max"]:
            return False
    if "max_gap" in f and abs(day.feats["gap"]) > f["max_gap"]:
        return False
    if "weekdays" in f and day.date.weekday() not in f["weekdays"]:
        return False
    return True


def run(m: Market, kind: str, p: dict, start=None, end=None, signals=None) -> pd.DataFrame:
    out = []
    for d in m.dates:
        s = str(d)
        if (start and s < start) or (end and s > end):
            continue
        day = m.days[d]
        if not day_filter(day, p.get("filter", {})):
            continue
        if kind == "sell":
            r = sell_structure(m, day, p)
            if r:
                out.append(r)
        elif kind == "spread":
            r = credit_spread(m, day, p)
            if r:
                out.append(r)
        elif kind in ("buy", "debit"):
            for b, side in (signals or {}).get(d, []):
                r = buy_option(m, day, p, b, side) if kind == "buy" else debit_spread(m, day, p, b, side)
                if r:
                    out.append(r)
    return pd.DataFrame(out)


def summary(df: pd.DataFrame) -> dict:
    if df is None or df.empty:
        return {"n": 0}
    n = df["net"].to_numpy()
    w, l_ = n[n > 0], n[n <= 0]
    daily = df.groupby("date")["net"].sum()
    eq = daily.cumsum()
    dd = float((eq - eq.cummax()).min())
    months = df.assign(m=df["date"].str[:7]).groupby("m")["net"].sum()
    years = df.assign(y=df["date"].str[:4]).groupby("y")["net"].sum()
    margin = float(df["margin"].median())
    days = df["date"].nunique()
    return {
        "n": len(df), "days": days, "win": round(float((n > 0).mean()), 3),
        "avg_rs": round(float(n.mean()), 0), "net_rs": round(float(n.sum()), 0),
        "pf": round(float(w.sum() / -l_.sum()), 2) if l_.sum() < 0 else None,
        "win_loss": round(float(w.mean() / -l_.mean()), 2) if len(w) and len(l_) and l_.mean() < 0 else None,
        "worst_rs": round(float(n.min()), 0), "best_rs": round(float(n.max()), 0),
        "max_dd_rs": round(dd, 0), "margin_rs": round(margin, 0),
        "ret_on_margin_yr": round(float(n.sum()) / margin / max(days, 1) * 248, 3) if margin else None,
        "months_pos": round(float((months > 0).mean()), 2), "years": {k: round(float(v), 0) for k, v in years.items()},
        "cost_rs": round(float(df["cost"].sum()), 0),
    }
