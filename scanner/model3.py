"""Model 3.0 live: expiry-day option selling (NIFTY on its Tuesday expiry, SENSEX on its Thursday expiry).

  Iron fly, two tranches (09:20 and 10:15): sell the ATM CE and PE, buy the CE and PE `wing` strikes away.
      Stop on each short leg at +50% of its entry premium: close that leg and its hedge. Out at 15:15.
  Credit spread at 13:00 when the trend score is ≥ +40 (bull put) or ≤ −40 (bear call):
      sell 1 strike out of the money, buy 4 strikes further out. Stop when the spread costs 2× the
      credit, take profit at 20% of the credit. Out at 15:15.

Positions are tracked with live NSE option-chain prices (NIFTY). SENSEX has no reachable live chain,
so its plan is sent with strikes and stop rules, and the result is not tracked.
"""
from __future__ import annotations

import datetime as dt
import math

from .chain import ltp
from .config import DATA, hm, log, read_json, write_json

STATE = DATA / "model3_journal.json"


def _cfg(cfg):
    return cfg.get("model3") or {}


def _legs_fly(atm, step, wing):
    return [{"type": "CE", "strike": atm, "side": "sell"}, {"type": "PE", "strike": atm, "side": "sell"},
            {"type": "CE", "strike": atm + wing * step, "side": "buy"}, {"type": "PE", "strike": atm - wing * step, "side": "buy"}]


def _legs_spread(atm, step, bull, off, wing):
    if bull:
        return [{"type": "PE", "strike": atm - off * step, "side": "sell"}, {"type": "PE", "strike": atm - (off + wing) * step, "side": "buy"}]
    return [{"type": "CE", "strike": atm + off * step, "side": "sell"}, {"type": "CE", "strike": atm + (off + wing) * step, "side": "buy"}]


def _price(chain, leg):
    """Last traded price of a leg; a listed strike with no trade counts as ₹0.05 (deep out of the money)."""
    if not chain:
        return None
    px = ltp(chain, leg["strike"], leg["type"])
    if px is None and any(abs(r["strike"] - leg["strike"]) < 1e-6 for r in chain.get("rows", [])):
        return 0.05
    return px


def _cost_per_leg(price, qty, sell):
    """Rough round-trip charges for one leg (₹), for the tracked P&L."""
    if price is None:
        return 0.0
    turnover = 2 * price * qty
    return 40 + 0.0015 * price * qty * (1 if sell else 0) + turnover * 0.0004 + 0.18 * (40 + turnover * 0.00036) + 2 * max(0.005 * price, 0.25) * qty


def step(cfg: dict, idx: str, ic: dict, now: dt.datetime, bar_end: str, spot: float, score: float,
         expiry: dt.date, chain: dict | None, lot: int, alerts: list) -> dict:
    """Called on every scan for one index. Returns the day's model-3 view for the dashboard."""
    m3 = _cfg(cfg)
    if not m3.get("enabled") or idx not in (m3.get("indices") or []):
        return {}
    today = now.date()
    jr = read_json(STATE, {"positions": []})
    pos = [p for p in jr["positions"] if p["index"] == idx and p["date"] == str(today)]
    view = {"expiry_today": expiry == today, "next_expiry": str(expiry), "positions": pos,
            "plan": f"Trades only on expiry day ({expiry:%a %d %b})."}
    if expiry != today:
        return view
    step_ = int(ic["strike_step"])
    lots = m3.get("lots", {})
    have = {p["tranche"] for p in pos}
    changed = False

    def open_pos(tranche, kind, legs, extra=None):
        prices = [_price(chain, lg) for lg in legs]
        p = {"index": idx, "date": str(today), "tranche": tranche, "kind": kind, "opened": bar_end, "spot": round(spot, 2),
             "lots": int(lots.get(kind, 1)), "lot_size": lot, "legs": [], "status": "open", "tracked": chain is not None}
        late = now.hour * 60 + now.minute - (hm(bar_end).hour * 60 + hm(bar_end).minute)
        if late >= 5:            # Yahoo's SENSEX feed runs about 10 minutes behind
            p["delay_min"] = late
        for lg, px in zip(legs, prices):
            lg = dict(lg, entry=px, exit=None, closed=None)
            if lg["side"] == "sell" and kind == "fly":
                lg["stop"] = round(px * (1 + float(m3.get("fly_stop", 0.5))), 2) if px else None
                lg["stop_rule"] = f"+{int(float(m3.get('fly_stop', 0.5)) * 100)}% of entry premium"
            p["legs"].append(lg)
        if kind == "spread" and all(x is not None for x in prices):
            credit = prices[0] - prices[1]
            p["credit"] = round(credit, 2)
            p["stop_value"] = round(credit * 2, 2)
            p["target_value"] = round(credit * 0.2, 2)
        if extra:
            p.update(extra)
        jr["positions"].append(p)
        pos.append(p)
        alerts.append(("m3_open", p))
        return p

    t_bar = hm(bar_end)

    def due(tr):                 # the planned bar, or the next one if the feed skipped a bar
        x = hm(tr)
        return 0 <= (t_bar.hour * 60 + t_bar.minute) - (x.hour * 60 + x.minute) <= 5

    for tr in m3.get("fly_times", ["09:20", "10:15"]):
        if due(tr) and tr not in have:
            atm = round(spot / step_) * step_
            open_pos(tr, "fly", _legs_fly(atm, step_, int(m3.get("fly_wing", 10))))
            changed = True
    sp_t = m3.get("spread_time", "13:00")
    if due(sp_t) and sp_t not in have:
        thr = float(m3.get("spread_score", 40))
        if not math.isnan(score) and abs(score) >= thr:
            atm = round(spot / step_) * step_
            open_pos(sp_t, "spread", _legs_spread(atm, step_, score > 0, int(m3.get("spread_offset", 1)), int(m3.get("spread_wing", 4))),
                     {"score": round(score, 1), "direction": "bull put" if score > 0 else "bear call"})
        else:
            jr["positions"].append({"index": idx, "date": str(today), "tranche": sp_t, "kind": "spread", "status": "skipped",
                                    "note": f"trend score {score:+.0f}: no spread (needs ±{thr:.0f})", "legs": []})
        changed = True

    # manage open positions with live prices
    square = t_bar >= hm(m3.get("square_off", "15:15"))
    for p in pos:
        if p.get("status") != "open":
            continue
        qty = p["lots"] * p["lot_size"]
        cur = {(lg["type"], lg["strike"]): _price(chain, lg) for lg in p["legs"]}
        if p["kind"] == "fly" and p["tracked"]:
            for i, lg in enumerate(p["legs"][:2]):
                px = cur[(lg["type"], lg["strike"])]
                if lg["closed"] is None and lg.get("stop") and px is not None and px >= lg["stop"]:
                    lg.update(exit=px, closed=bar_end)
                    hedge = p["legs"][i + 2]
                    hedge.update(exit=cur[(hedge["type"], hedge["strike"])], closed=bar_end)
                    alerts.append(("m3_stop", {**p, "leg": lg}))
                    changed = True
        if p["kind"] == "spread" and p["tracked"] and p.get("credit") is not None:
            a, b = (cur[(lg["type"], lg["strike"])] for lg in p["legs"])
            if a is not None and b is not None:
                val = a - b
                if val >= p["stop_value"] or val <= p["target_value"]:
                    for lg, px in zip(p["legs"], (a, b)):
                        lg.update(exit=px, closed=bar_end)
                    p["exit_reason"] = "stop" if val >= p["stop_value"] else "target"
        if square:
            for lg in p["legs"]:
                if lg["closed"] is None:
                    lg.update(exit=cur[(lg["type"], lg["strike"])], closed=bar_end)
        if all(lg["closed"] for lg in p["legs"]):
            p["status"] = "closed"
            p.setdefault("exit_reason", "15:15" if square else "stops")
            if p["tracked"] and all(lg["entry"] is not None and lg["exit"] is not None for lg in p["legs"]):
                gross = sum((lg["entry"] - lg["exit"]) * qty if lg["side"] == "sell" else (lg["exit"] - lg["entry"]) * qty for lg in p["legs"])
                cost = sum(_cost_per_leg(lg["entry"], qty, lg["side"] == "sell") for lg in p["legs"])
                p["gross_rs"], p["net_rs"] = round(gross), round(gross - cost)
            alerts.append(("m3_close", p))
            changed = True
        elif p["tracked"]:
            mtm = 0.0
            for lg in p["legs"]:
                px = lg["exit"] if lg["closed"] else cur[(lg["type"], lg["strike"])]
                if px is None or lg["entry"] is None:
                    mtm = None
                    break
                mtm += (lg["entry"] - px) * qty if lg["side"] == "sell" else (px - lg["entry"]) * qty
            p["mtm_rs"] = None if mtm is None else round(mtm)
            for lg in p["legs"]:
                lg["ltp"] = cur[(lg["type"], lg["strike"])]
            changed = True
    if changed:
        write_json(STATE, jr)
    view["positions"] = [p for p in jr["positions"] if p["index"] == idx and p["date"] == str(today)]
    view["plan"] = "Expiry day: iron fly at " + " and ".join(m3.get("fly_times", ["09:20", "10:15"])) + \
                   f", credit spread at {sp_t} if the trend score is beyond ±{m3.get('spread_score', 40)}."
    return view


def summary() -> dict:
    jr = read_json(STATE, {"positions": []})
    closed = [p for p in jr["positions"] if p.get("status") == "closed" and p.get("net_rs") is not None]
    if not closed:
        return {"positions": jr["positions"][-60:], "closed": 0}
    nets = [p["net_rs"] for p in closed]
    w = [x for x in nets if x > 0]
    l_ = [-x for x in nets if x <= 0]
    return {"positions": jr["positions"][-60:], "closed": len(closed), "net_rs": sum(nets),
            "win": round(len(w) / len(nets), 2), "pf": round(sum(w) / sum(l_), 2) if l_ else None}
