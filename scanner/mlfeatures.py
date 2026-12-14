"""Features for machine-learning trade selection (meta-labelling), from realbt.Day data.

Every feature uses only information up to the close of the entry bar. Directional features are
signed for the trade's side (positive = in favour of the trade), so one model serves calls and puts.
"""
from __future__ import annotations

import numpy as np

BARS = 75


def _nan(x):
    return x != x


def atm_k(day, step, spot, shift=0):
    return day.k(round(spot / step) * step + shift * step)


def option_block(day, step, b):
    """Option-market features at bar b (side-neutral)."""
    s = day.spot["close"][b]
    out = {}
    k0 = atm_k(day, step, s)
    if k0 is None:
        return None
    ce, pe = day.px["c"][0, k0, b], day.px["c"][1, k0, b]
    if _nan(ce) or _nan(pe) or ce <= 0 or pe <= 0:
        return None
    strad = ce + pe
    mins_left = max(5, (15 * 60 + 30) - (9 * 60 + 15 + 5 * (b + 1)) + day.dte * 375)
    out["implied_move"] = strad / s                                      # % move the straddle prices in
    out["implied_vol"] = strad / s / np.sqrt(mins_left / (375 * 252)) / 0.8
    b3 = max(0, b - 6)
    ce3, pe3 = day.px["c"][0, k0, b3], day.px["c"][1, k0, b3]
    out["straddle_chg_30m"] = (strad / (ce3 + pe3) - 1) if ce3 + pe3 > 0 else 0.0
    # skew: OTM put vs OTM call, 3 strikes out
    kc, kp = atm_k(day, step, s, 3), atm_k(day, step, s, -3)
    if kc is not None and kp is not None:
        oc, op = day.px["c"][0, kc, b], day.px["c"][1, kp, b]
        out["skew"] = (op - oc) / strad if not (_nan(oc) or _nan(op)) else 0.0
    else:
        out["skew"] = 0.0
    # open interest: put/call ratio near the money and today's change in it
    lo, hi = max(0, k0 - 5), min(len(day.strikes), k0 + 6)
    oi = day.px["oi"]
    ce_oi, pe_oi = np.nansum(oi[0, lo:hi, b]), np.nansum(oi[1, lo:hi, b])
    ce_oi0, pe_oi0 = np.nansum(oi[0, lo:hi, 0]), np.nansum(oi[1, lo:hi, 0])
    out["pcr_near"] = pe_oi / ce_oi if ce_oi > 0 else 1.0
    d_ce, d_pe = ce_oi - ce_oi0, pe_oi - pe_oi0
    out["oi_bias"] = (d_pe - d_ce) / (abs(d_pe) + abs(d_ce)) if abs(d_pe) + abs(d_ce) > 0 else 0.0   # + = put writing (bullish)
    v = day.px["v"]
    vc, vp = np.nansum(v[0, lo:hi, max(0, b - 5):b + 1]), np.nansum(v[1, lo:hi, max(0, b - 5):b + 1])
    out["vol_bias"] = (vc - vp) / (vc + vp) if vc + vp > 0 else 0.0                                   # + = call volume heavier
    out["_ce"], out["_pe"], out["_k0"] = float(ce), float(pe), k0
    return out


def features(day, step, b, side, extra: dict | None = None):
    sp = day.spot
    c = sp["close"][b]
    if _nan(c) or _nan(sp["atr"][b]):
        return None
    ob = option_block(day, step, b)
    if ob is None:
        return None
    d = 1.0 if side == "CE" else -1.0
    o = sp["open"][0]
    atr = sp["atr"][b]

    def ret(n):
        j = max(0, b - n)
        return (c / sp["close"][j] - 1) if not _nan(sp["close"][j]) else 0.0

    hi, lo = np.nanmax(sp["high"][:b + 1]), np.nanmin(sp["low"][:b + 1])
    vix = day.vix / 100 if not _nan(day.vix) else 0.14
    t = ob["_ce"] if side == "CE" else ob["_pe"]
    k0 = ob["_k0"]
    ti = 0 if side == "CE" else 1
    t3 = day.px["c"][ti, k0, max(0, b - 3)]
    f = {
        "bar": b, "dte": min(day.dte, 6), "expiry_day": int(day.dte == 0), "weekday": day.date.weekday(),
        "vix": vix, "gap": d * day.feats.get("gap", 0.0),
        "ret_open": d * (c / o - 1), "ret_15m": d * ret(3), "ret_30m": d * ret(6), "ret_60m": d * ret(12),
        "vwap_dist": d * (c - sp["vwap"][b]) / atr, "score": d * (sp["score"][b] if not _nan(sp["score"][b]) else 0),
        "supertrend": d * sp["st_dir"][b], "rsi": d * (sp["rsi"][b] - 50),
        "ema_gap": d * (sp["ema_f"][b] - sp["ema_s"][b]) / atr,
        "rv_iv": (sp["rv_day"][b] / vix) if not _nan(sp["rv_day"][b]) else 1.0,
        "range_atr": (hi - lo) / atr, "pos_in_range": d * (((c - lo) / (hi - lo) if hi > lo else 0.5) - 0.5),
        "or_break": d * ((c - sp["or_high"][b]) / atr if c > (sp["or_high"][b] if not _nan(sp["or_high"][b]) else 9e9)
                         else (c - sp["or_low"][b]) / atr if c < (sp["or_low"][b] if not _nan(sp["or_low"][b]) else -9e9) else 0.0),
        "pdh_dist": d * (c - (sp["pdh"][0] if d > 0 else sp["pdl"][0])) / atr if not _nan(sp["pdh"][0]) else 0.0,
        "implied_move": ob["implied_move"], "implied_vol": ob["implied_vol"], "iv_vix": ob["implied_vol"] / vix,
        "straddle_chg_30m": ob["straddle_chg_30m"], "skew": d * ob["skew"],
        "pcr_near": ob["pcr_near"], "oi_bias": d * ob["oi_bias"], "vol_bias": d * ob["vol_bias"],
        "opt_mom_15m": (t / t3 - 1) if t3 and t3 > 0 else 0.0, "prem_pct": t / c,
        "side": int(side == "CE"),
    }
    if extra:
        f.update(extra)
    return f
