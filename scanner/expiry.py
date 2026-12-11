"""Weekly expiry dates: NIFTY on Tuesday, SENSEX on Thursday; a holiday moves expiry to the previous trading day."""
from __future__ import annotations

import datetime as dt


def weekly_expiry(day: dt.date, weekday: int, trading_days: set | None = None,
                  holidays: set | None = None) -> dt.date:
    holidays = holidays or set()
    last_known = max(trading_days) if trading_days else None

    def is_open(x: dt.date) -> bool:
        if x.weekday() >= 5 or x in holidays:
            return False
        if trading_days and last_known and x <= last_known:
            return x in trading_days
        return True

    cand = day + dt.timedelta(days=(weekday - day.weekday()) % 7)
    for _ in range(10):
        e = cand
        while not is_open(e):
            e -= dt.timedelta(days=1)
        if e >= day:
            return e
        cand += dt.timedelta(days=7)
    return cand


def next_expiry_after(exp: dt.date, weekday: int, trading_days=None, holidays=None) -> dt.date:
    return weekly_expiry(exp + dt.timedelta(days=1), weekday, trading_days, holidays)
