"""Black-Scholes pricing for European index options (NIFTY / SENSEX are European, cash-settled)."""
from __future__ import annotations

import datetime as dt
import math

YEAR_MIN = 365 * 24 * 60


def _ncdf(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def years_to_expiry(now: dt.datetime, expiry: dt.date, close: dt.time = dt.time(15, 30)) -> float:
    exp = dt.datetime.combine(expiry, close)
    mins = (exp - now.replace(tzinfo=None)).total_seconds() / 60
    return max(mins, 1.0) / YEAR_MIN


def price(spot: float, strike: float, t: float, vol: float, r: float, kind: str) -> float:
    vol = max(vol, 1e-4)
    if spot <= 0 or strike <= 0:
        return 0.0
    if t <= 0:
        return max(0.0, spot - strike) if kind == "CE" else max(0.0, strike - spot)
    sq = vol * math.sqrt(t)
    d1 = (math.log(spot / strike) + (r + vol * vol / 2) * t) / sq
    d2 = d1 - sq
    if kind == "CE":
        return spot * _ncdf(d1) - strike * math.exp(-r * t) * _ncdf(d2)
    return strike * math.exp(-r * t) * _ncdf(-d2) - spot * _ncdf(-d1)


def delta(spot: float, strike: float, t: float, vol: float, r: float, kind: str) -> float:
    vol = max(vol, 1e-4)
    if spot <= 0 or strike <= 0:
        return 0.0
    sq = vol * math.sqrt(max(t, 1e-9))
    d1 = (math.log(spot / strike) + (r + vol * vol / 2) * t) / sq
    return _ncdf(d1) if kind == "CE" else _ncdf(d1) - 1


def implied_vol(premium: float, spot: float, strike: float, t: float, r: float, kind: str) -> float | None:
    intrinsic = max(0.0, spot - strike) if kind == "CE" else max(0.0, strike - spot)
    if premium is None or premium <= intrinsic + 0.05:
        return None
    lo, hi = 0.01, 3.0
    for _ in range(80):
        mid = (lo + hi) / 2
        if price(spot, strike, t, mid, r, kind) > premium:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2
