"""Option-buying entry signals computed from one day's 5-minute index bars (realbt.Day.spot arrays).

Each function returns a list of (bar_index, side) — the bar whose close triggers the buy, and CE/PE.
Only information up to that bar's close is used.
"""
from __future__ import annotations

import numpy as np

BARS = 75


def _b(hh, mm):
    return (hh * 60 + mm - 555) // 5 - 1          # bar that ends at hh:mm


def orb(day, minutes=15, until=(12, 0), confirm_vwap=True):
    """First close beyond the opening range (09:15 + minutes)."""
    s = day.spot
    k = minutes // 5
    hi, lo = np.nanmax(s["high"][:k]), np.nanmin(s["low"][:k])
    if np.isnan(hi):
        return []
    for b in range(k, min(_b(*until) + 1, BARS)):
        c, v = s["close"][b], s["vwap"][b]
        if np.isnan(c):
            continue
        if c > hi and (not confirm_vwap or c > v):
            return [(b, "CE")]
        if c < lo and (not confirm_vwap or c < v):
            return [(b, "PE")]
    return []


def expiry_breakout(day, after=(13, 30), until=(14, 45)):
    """Expiry-day afternoon: first close beyond the day's high/low so far ('gamma move')."""
    if day.dte != 0:
        return []
    s = day.spot
    for b in range(_b(*after), min(_b(*until) + 1, BARS)):
        hi, lo = np.nanmax(s["high"][:b]), np.nanmin(s["low"][:b])
        c = s["close"][b]
        if np.isnan(c):
            continue
        if c > hi:
            return [(b, "CE")]
        if c < lo:
            return [(b, "PE")]
    return []


def gap_go(day, gap=0.004, at=(9, 30)):
    """Gap of at least `gap` that holds through the first 15 minutes: trade in the gap's direction."""
    g = day.feats.get("gap", 0)
    b = _b(*at)
    s = day.spot
    c, o = s["close"][b], s["open"][0]
    if np.isnan(c):
        return []
    if g >= gap and c > o:
        return [(b, "CE")]
    if g <= -gap and c < o:
        return [(b, "PE")]
    return []


def squeeze(day, first=(10, 15), ratio=0.5, until=(13, 30)):
    """Narrow first hour (range < ratio × average day range proxy 4×ATR·√bars) then a breakout."""
    s = day.spot
    k = _b(*first) + 1
    hi, lo = np.nanmax(s["high"][:k]), np.nanmin(s["low"][:k])
    atr = s["atr"][k - 1]
    if np.isnan(hi) or np.isnan(atr) or (hi - lo) > ratio * atr * np.sqrt(75):
        return []
    for b in range(k, min(_b(*until) + 1, BARS)):
        c = s["close"][b]
        if c > hi:
            return [(b, "CE")]
        if c < lo:
            return [(b, "PE")]
    return []


def vwap_trend(day, start=(10, 0), until=(13, 0), score=40):
    """First VWAP cross after `start` with Supertrend and the trend score agreeing."""
    s = day.spot
    for b in range(_b(*start), min(_b(*until) + 1, BARS)):
        c, pc, v, pv = s["close"][b], s["close"][b - 1], s["vwap"][b], s["vwap"][b - 1]
        sc, st = s["score"][b], s["st_dir"][b]
        if np.isnan(c) or np.isnan(sc):
            continue
        if pc <= pv and c > v and st == 1 and sc >= score:
            return [(b, "CE")]
        if pc >= pv and c < v and st == -1 and sc <= -score:
            return [(b, "PE")]
    return []


def pdh_break(day, until=(13, 0)):
    """First close beyond the previous day's high/low."""
    s = day.spot
    h, l = s["pdh"][0], s["pdl"][0]
    if np.isnan(h):
        return []
    for b in range(1, min(_b(*until) + 1, BARS)):
        c, pc = s["close"][b], s["close"][b - 1]
        if pc <= h < c:
            return [(b, "CE")]
        if pc >= l > c:
            return [(b, "PE")]
    return []


def late_trend(day, at=(14, 15), k=0.5):
    """Strong day into the close (model 2's afternoon trend)."""
    s = day.spot
    b = _b(*at)
    c, o, v = s["close"][b], s["open"][0], s["vwap"][b]
    vix = day.vix / 100 if day.vix == day.vix else 0.14
    move = c / o - 1
    if np.isnan(c):
        return []
    if move > k * vix / np.sqrt(252) and c > v:
        return [(b, "CE")]
    if move < -k * vix / np.sqrt(252) and c < v:
        return [(b, "PE")]
    return []


SIGNALS = {"orb15": lambda d: orb(d, 15), "orb30": lambda d: orb(d, 30), "expiry_breakout": expiry_breakout,
           "gap_go": gap_go, "squeeze": squeeze, "vwap_trend": vwap_trend, "pdh_break": pdh_break, "late_trend": late_trend}


def signals_for(market, name, **kw):
    fn = SIGNALS[name]
    out = {}
    for d in market.dates:
        r = fn(market.days[d], **kw) if kw else fn(market.days[d])
        if r:
            out[d] = r
    return out
