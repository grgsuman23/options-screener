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


def _is_open_fn(trading_days, holidays):
    last_known = max(trading_days) if trading_days else None

    def is_open(x: dt.date) -> bool:
        if x.weekday() >= 5 or x in (holidays or set()):
            return False
        if trading_days and last_known and x <= last_known:
            return x in trading_days
        return True
    return is_open


def monthly_expiry(day: dt.date, weekday: int, trading_days: set | None = None,
                   holidays: set | None = None) -> dt.date:
    """Last <weekday> of the month (moved to the previous trading day on a holiday);
    once this month's expiry has passed, next month's."""
    is_open = _is_open_fn(trading_days, holidays)
    y, m = day.year, day.month
    for _ in range(3):
        nxt = dt.date(y + (m == 12), m % 12 + 1, 1)
        last = nxt - dt.timedelta(days=1)
        e = last - dt.timedelta(days=(last.weekday() - weekday) % 7)
        while not is_open(e):
            e -= dt.timedelta(days=1)
        if e >= day:
            return e
        y, m = nxt.year, nxt.month
    return e


def expiry_weekday(ic: dict, day: dt.date) -> int:
    wd = int(ic["expiry_weekday"])
    for start, w in sorted(ic.get("expiry_weekday_history") or [], key=lambda x: str(x[0])):
        if day < dt.date.fromisoformat(str(start)):
            return int(w)
    return wd


def contract_expiry(ic: dict, day: dt.date, trading_days: set | None = None, holidays: set | None = None) -> dt.date:
    """Nearest expiry of the contract the screener trades for this index."""
    wd = expiry_weekday(ic, day)
    if ic.get("expiry", "weekly") == "monthly":
        return monthly_expiry(day, wd, trading_days, holidays)
    return weekly_expiry(day, wd, trading_days, holidays)
