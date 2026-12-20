"""B1 (PAPER ONLY): expiry-day premium momentum buy, NIFTY.

Rule (tested on 1-minute real prices 2021–26; 2024–26 PF 1.66 — see research/MODEL_NOTES.md):
  09:20  note the ATM CE and PE last prices (ATM from the index at 09:20).
  Then   buy the first leg whose price reaches +10% of its 09:20 price (a buy-stop order); ignore the other leg.
         Stop at −20% of the entry price. No target, no trail. Exit at 15:15. No new entry after 14:29.
Checked once a minute by the live session (run.py live calls tick() between bars). Paper tracking only:
entries and exits are the last traded prices seen at each check, and a real buy-stop order would fill at the trigger.
SENSEX is not tracked: its option chain is not reachable from GitHub.
"""
from __future__ import annotations

import datetime as dt

from .config import DATA, DOCS_DATA, log, read_json, write_json

STATE = DATA / "b1_journal.json"
OUT = DOCS_DATA / "b1.json"
INDEX = "NIFTY"
X, SL = 0.10, 0.20
REF_T, LAST_ENTRY, EXIT_T = dt.time(9, 20), dt.time(14, 29), dt.time(15, 15)


def _cost(entry: float, exit_: float, qty: int) -> float:
    """Round-trip charges for one long option leg (₹): brokerage, STT on the sale, exchange fees, GST, stamp, slippage."""
    buy, sell = entry * qty, exit_ * qty
    exch = (buy + sell) * 0.0003503
    gst = 0.18 * (40 + exch + (buy + sell) * 0.000001)
    return 40 + sell * 0.0015 + exch + gst + buy * 0.00003 + (max(0.005 * entry, 0.25) + max(0.005 * exit_, 0.25)) * qty


def _ltp(chain: dict, strike: float, side: str):
    from .chain import ltp
    return ltp(chain, strike, side)


def active_window(now: dt.datetime, expiry_today: bool) -> bool:
    return expiry_today and dt.time(9, 19) <= now.time() <= dt.time(15, 16)


def tick(cfg: dict, now: dt.datetime, chain: dict | None, lot: int, step: int) -> list:
    """One check. Returns (alerts, publish_now): alerts [(kind, record)] when a paper trade opens or closes."""
    jr = read_json(STATE, {"days": {}})
    d = str(now.date())
    day = jr["days"].get(d)
    t = now.time()
    alerts, changed = [], False
    if t < REF_T or chain is None or not chain.get("spot"):
        return alerts, False
    spot = float(chain["spot"])
    if day is None:
        if t > dt.time(9, 25):
            jr["days"][d] = {"date": d, "status": "missed", "note": f"live session started late ({now:%H:%M}); no 09:20 reference"}
        else:
            atm = round(spot / step) * step
            ce, pe = _ltp(chain, atm, "CE"), _ltp(chain, atm, "PE")
            if ce and pe:
                jr["days"][d] = {"date": d, "status": "waiting", "ref_time": f"{now:%H:%M:%S}", "spot": round(spot, 2), "strike": atm,
                                 "ref": {"CE": ce, "PE": pe}, "trigger": {"CE": round(ce * (1 + X), 2), "PE": round(pe * (1 + X), 2)},
                                 "lot_size": lot}
        write_json(STATE, jr)
        _publish_view(jr)
        return alerts, d in jr["days"]
    if day["status"] == "waiting":
        if t > LAST_ENTRY:
            day.update(status="no_trigger", note="neither leg rose 10% by 14:29")
            changed = True
        else:
            hits = []
            for side in ("CE", "PE"):
                px = _ltp(chain, day["strike"], side)
                if px and px >= day["trigger"][side]:
                    hits.append((px / day["trigger"][side], side, px))
            if hits:
                _, side, px = max(hits)
                day.update(status="open", side=side, entry=px, entry_time=f"{now:%H:%M}", stop=round(px * (1 - SL), 2), ltp=px)
                alerts.append(("b1_open", dict(day, index=INDEX)))
                changed = True
    elif day["status"] == "open":
        px = _ltp(chain, day["strike"], day["side"])
        if px is not None:
            day["ltp"] = px
            qty = day["lot_size"]
            day["mtm_rs"] = round((px - day["entry"]) * qty)
            reason = "stop" if px <= day["stop"] else ("15:15" if t >= EXIT_T else None)
            if reason:
                gross = (px - day["entry"]) * qty
                day.update(status="closed", exit=px, exit_time=f"{now:%H:%M}", reason=reason, gross_rs=round(gross),
                           net_rs=round(gross - _cost(day["entry"], px, qty)))
                alerts.append(("b1_close", dict(day, index=INDEX)))
            changed = True
    if changed:
        write_json(STATE, jr)
        _publish_view(jr)
    return alerts, changed and (bool(alerts) or day["status"] in ("no_trigger", "closed"))


def _publish_view(jr: dict) -> None:
    days = sorted(jr["days"].values(), key=lambda x: x["date"])
    closed = [x for x in days if x.get("status") == "closed"]
    nets = [x["net_rs"] for x in closed]
    w, lo = sum(n for n in nets if n > 0), -sum(n for n in nets if n < 0)
    write_json(OUT, {"name": "B1 · expiry-day premium momentum (PAPER)", "index": INDEX,
                     "rule": "At 09:20 note the ATM CE and PE prices. Buy the first to rise 10%; stop 20% below entry; exit 15:15. "
                             "Expiry days only. Paper tracking: not a trade recommendation.",
                     "backtest": {"period": "2024–26 (unseen)", "pf": 1.66, "win_rate": 0.15, "trades": 247,
                                  "note": "Most profit comes from a few big trend days; long losing runs are normal."},
                     "days": days[-60:],
                     "totals": {"trades": len(closed), "net_rs": sum(nets), "wins": sum(1 for n in nets if n > 0),
                                "pf": round(w / lo, 2) if lo else None}})


def refresh_view() -> None:
    _publish_view(read_json(STATE, {"days": {}}))


def fmt(kind: str, p: dict, url: str | None) -> str:
    qty = p.get("lot_size", 0)
    if kind == "b1_open":
        lines = [f"🧪 <b>PAPER · {p['index']} {int(p['strike'])} {p['side']}</b> · expiry-day momentum · {p['entry_time']} IST",
                 f"09:20 price ₹{p['ref'][p['side']]:.1f} → rose 10% (trigger ₹{p['trigger'][p['side']]:.1f}). Paper buy at ₹{p['entry']:.1f}, 1 lot ({qty} qty).",
                 f"Stop ₹{p['stop']:.1f} (−20%). No target. Exit by 15:15.",
                 "Paper signal under test — not a recommendation to trade."]
    else:
        lines = [f"🧪 <b>PAPER · {p['index']} {int(p['strike'])} {p['side']}</b> closed at {p['exit_time']} ({p['reason']}): "
                 f"₹{p['entry']:.1f} → ₹{p['exit']:.1f} · net ₹{p['net_rs']:,} (1 lot)"]
    if url:
        lines.append(url)
    return "\n".join(lines)
