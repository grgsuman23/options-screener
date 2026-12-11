"""Indicators on 5-minute index bars.

Input: DataFrame with columns ts (IST, tz-naive), open, high, low, close, sorted by ts.
EMA / RSI / ATR / Supertrend run continuously across days (as on a trading chart);
session average price, opening range, previous-day levels and CPR reset each day.
Every value on a row uses only that bar and earlier bars.
"""
from __future__ import annotations

import numpy as np
import pandas as pd


def ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False).mean()


def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    d = close.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    rs = up / dn.replace(0, np.nan)
    return (100 - 100 / (1 + rs)).fillna(50)


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    pc = df["close"].shift()
    tr = pd.concat([df["high"] - df["low"], (df["high"] - pc).abs(), (df["low"] - pc).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False).mean()


def supertrend(df: pd.DataFrame, n: int = 10, mult: float = 3.0) -> tuple[pd.Series, pd.Series]:
    a = atr(df, n).to_numpy()
    h, l, c = df["high"].to_numpy(), df["low"].to_numpy(), df["close"].to_numpy()
    mid = (h + l) / 2
    ub, lb = mid + mult * a, mid - mult * a
    fu, fl = ub.copy(), lb.copy()
    direction = np.ones(len(df), dtype=int)
    line = np.zeros(len(df))
    for i in range(1, len(df)):
        fu[i] = ub[i] if (ub[i] < fu[i - 1] or c[i - 1] > fu[i - 1]) else fu[i - 1]
        fl[i] = lb[i] if (lb[i] > fl[i - 1] or c[i - 1] < fl[i - 1]) else fl[i - 1]
        if direction[i - 1] == 1:
            direction[i] = -1 if c[i] < fl[i] else 1
        else:
            direction[i] = 1 if c[i] > fu[i] else -1
        line[i] = fl[i] if direction[i] == 1 else fu[i]
    line[0] = lb[0]
    return pd.Series(direction, index=df.index), pd.Series(line, index=df.index)


def clean_bars(df: pd.DataFrame) -> pd.DataFrame:
    """Remove bad ticks: wicks far outside the bar body and intraday opens that jump away from the last close.

    Yahoo's SENSEX feed has stray prints, mostly in the last minutes of the day."""
    df = df.copy()
    # isolated spikes: a bar that jumps >2% and the next bar is back near the earlier level
    pc0, nc0 = df["close"].shift(), df["close"].shift(-1)
    spike = ((df["close"] / pc0 - 1).abs() > 0.02) & ((nc0 / pc0 - 1).abs() < 0.005)
    for c in ("open", "high", "low", "close"):
        df.loc[spike, c] = pc0[spike]
    pc = df["close"].shift()
    same_day = df["ts"].dt.date == df["ts"].shift().dt.date
    jump = same_day & ((df["open"] - pc).abs() / pc > 0.004)
    df.loc[jump, "open"] = pc[jump]
    body_hi = df[["open", "close"]].max(axis=1)
    body_lo = df[["open", "close"]].min(axis=1)
    rng = (df["high"] - df["low"]).rolling(50, min_periods=5).median().bfill()
    cap = 4 * rng
    df["high"] = np.minimum(df["high"], body_hi + cap)
    df["low"] = np.maximum(df["low"], body_lo - cap)
    df["high"] = np.maximum(df["high"], body_hi)
    df["low"] = np.minimum(df["low"], body_lo)
    return df


def add_indicators(bars: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    ic = cfg["indicators"]
    s = cfg["session"]
    df = clean_bars(bars.sort_values("ts").reset_index(drop=True))
    df["date"] = df["ts"].dt.date
    df["ema_f"] = ema(df["close"], ic["ema_fast"])
    df["ema_s"] = ema(df["close"], ic["ema_slow"])
    df["rsi"] = rsi(df["close"], ic["rsi"])
    df["atr"] = atr(df, ic["atr"])
    df["st_dir"], df["st"] = supertrend(df, ic["supertrend_period"], ic["supertrend_mult"])

    g = df.groupby("date", sort=False)
    typ = (df["high"] + df["low"] + df["close"]) / 3
    df["vwap"] = typ.groupby(df["date"]).cumsum() / (g.cumcount() + 1)   # time-weighted: index has no volume
    df["bar_no"] = g.cumcount()                                          # 0 = 09:15 bar
    df["day_open"] = g["open"].transform("first")

    k = int(s["opening_range_bars"])
    or_h = df[df["bar_no"] < k].groupby("date")["high"].max()
    or_l = df[df["bar_no"] < k].groupby("date")["low"].min()
    df["or_high"] = df["date"].map(or_h)
    df["or_low"] = df["date"].map(or_l)
    df.loc[df["bar_no"] < k - 1, ["or_high", "or_low"]] = np.nan          # not known until the range closes

    daily = g.agg(dh=("high", "max"), dl=("low", "min"), dc=("close", "last"))
    prev = daily.shift(1)
    df["pdh"] = df["date"].map(prev["dh"])
    df["pdl"] = df["date"].map(prev["dl"])
    df["pdc"] = df["date"].map(prev["dc"])
    pivot = (prev["dh"] + prev["dl"] + prev["dc"]) / 3
    bc = (prev["dh"] + prev["dl"]) / 2
    tc = 2 * pivot - bc
    df["cpr_p"] = df["date"].map(pivot)
    df["cpr_top"] = df["date"].map(np.maximum(tc, bc))
    df["cpr_bot"] = df["date"].map(np.minimum(tc, bc))

    # previous-bar values and running flags used by the setups (same day only)
    sd = df["date"] == df["date"].shift()
    for c in ("open", "high", "low", "close", "ema_f", "ema_s", "vwap", "rsi"):
        df["p_" + c] = df[c].shift().where(sd)
    above = (df["close"] > df["or_high"]).astype(int)
    below = (df["close"] < df["or_low"]).astype(int)
    df["orb_up_before"] = above.groupby(df["date"]).cumsum() - above
    df["orb_dn_before"] = below.groupby(df["date"]).cumsum() - below
    t_up = (df["low"] <= np.maximum(df["ema_s"], df["vwap"]) + 0.1 * df["atr"]).astype(int)
    t_dn = (df["high"] >= np.minimum(df["ema_s"], df["vwap"]) - 0.1 * df["atr"]).astype(int)
    df["touch_up3"] = t_up.groupby(df["date"]).transform(lambda x: x.shift(1).rolling(3, min_periods=3).max())
    df["touch_dn3"] = t_dn.groupby(df["date"]).transform(lambda x: x.shift(1).rolling(3, min_periods=3).max())
    lr = np.log(df["close"]).diff().where(sd)
    # realised volatility of today's 5-minute returns so far, annualised (75 bars a day, 252 days)
    df["rv_day"] = lr.groupby(df["date"]).transform(lambda x: x.expanding(min_periods=4).std()) * np.sqrt(75 * 252)
    df["day_ret"] = df["close"] / df["day_open"] - 1
    df["day_range_so_far"] = df.groupby("date")["high"].cummax() - df.groupby("date")["low"].cummin()
    return df


def score_row(r, w: dict) -> tuple[float, dict]:
    """Trend score -100 … +100 and its parts, from one indicator row."""
    a = r["atr"] if r["atr"] and r["atr"] > 0 else 1.0
    parts = {}
    parts["vwap"] = float(np.clip((r["close"] - r["vwap"]) / a, -1, 1))
    parts["supertrend"] = float(r["st_dir"])
    if r["ema_f"] > r["ema_s"]:
        parts["ema"] = 1.0 if r["close"] > r["ema_f"] else 0.5
    elif r["ema_f"] < r["ema_s"]:
        parts["ema"] = -1.0 if r["close"] < r["ema_f"] else -0.5
    else:
        parts["ema"] = 0.0
    parts["rsi"] = float(np.clip((r["rsi"] - 50) / 20, -1, 1))
    if pd.isna(r.get("cpr_top")):
        parts["cpr"] = 0.0
    elif r["close"] > r["cpr_top"]:
        parts["cpr"] = 1.0
    elif r["close"] < r["cpr_bot"]:
        parts["cpr"] = -1.0
    else:
        parts["cpr"] = 0.0
    total = sum(w.get(k, 0) for k in parts) or 1
    score = 100 * sum(parts[k] * w.get(k, 0) for k in parts) / total
    return round(score, 1), {k: round(v, 2) for k, v in parts.items()}
