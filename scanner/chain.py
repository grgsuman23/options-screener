"""Option-chain read-out: PCR, max pain, OI walls, OI-change bias, ATM IV."""
from __future__ import annotations

import math


def _f(v):
    try:
        v = float(v)
        return 0.0 if math.isnan(v) else v
    except (TypeError, ValueError):
        return 0.0


def analyse(chain: dict, spot: float, step: int, width: int = 10) -> dict:
    rows = sorted(chain["rows"], key=lambda r: r["strike"])
    if not rows:
        return {}
    atm = round(spot / step) * step
    near = [r for r in rows if abs(r["strike"] - atm) <= width * step]
    ce_oi = sum(_f(r["ce_oi"]) for r in rows)
    pe_oi = sum(_f(r["pe_oi"]) for r in rows)
    pcr = pe_oi / ce_oi if ce_oi else None

    # max pain: strike where option writers pay the least at expiry
    strikes = [r["strike"] for r in rows]
    best, pain = None, None
    for k in strikes:
        tot = sum(_f(r["ce_oi"]) * max(0, k - r["strike"]) + _f(r["pe_oi"]) * max(0, r["strike"] - k) for r in rows)
        if pain is None or tot < pain:
            best, pain = k, tot

    above = [r for r in near if r["strike"] >= atm]
    below = [r for r in near if r["strike"] <= atm]
    call_wall = max(above, key=lambda r: _f(r["ce_oi"]))["strike"] if above else None
    put_wall = max(below, key=lambda r: _f(r["pe_oi"]))["strike"] if below else None

    d_ce = sum(_f(r["ce_chg_oi"]) for r in near if abs(r["strike"] - atm) <= 5 * step)
    d_pe = sum(_f(r["pe_chg_oi"]) for r in near if abs(r["strike"] - atm) <= 5 * step)
    denom = abs(d_ce) + abs(d_pe)
    # puts being written faster than calls near the money = support building (bullish)
    oi_bias = (d_pe - d_ce) / denom if denom else 0.0

    atm_row = min(rows, key=lambda r: abs(r["strike"] - atm))
    ivs = [_f(atm_row.get("ce_iv")), _f(atm_row.get("pe_iv"))]
    ivs = [v for v in ivs if v > 0]
    atm_iv = sum(ivs) / len(ivs) if ivs else None

    if pcr is None:
        bias = 0.0
    else:
        pcr_part = max(-1.0, min(1.0, (pcr - 1.0) / 0.4))
        bias = round(0.5 * pcr_part + 0.5 * oi_bias, 2)
    label = "bullish" if bias > 0.25 else "bearish" if bias < -0.25 else "neutral"
    return {
        "atm": atm, "pcr": round(pcr, 2) if pcr else None, "max_pain": best,
        "call_wall": call_wall, "put_wall": put_wall, "atm_iv": round(atm_iv, 2) if atm_iv else None,
        "oi_bias": round(oi_bias, 2), "bias": bias, "bias_label": label,
        "ce_oi_total": ce_oi, "pe_oi_total": pe_oi,
        "rows": [{k: r.get(k) for k in ("strike", "ce_oi", "ce_chg_oi", "ce_ltp", "ce_iv", "pe_ltp", "pe_iv", "pe_chg_oi", "pe_oi")}
                 for r in near],
    }


def ltp(chain: dict, strike: float, side: str) -> float | None:
    for r in chain.get("rows", []):
        if abs(r["strike"] - strike) < 1e-6:
            v = r.get("ce_ltp" if side == "CE" else "pe_ltp")
            try:
                v = float(v)
                return v if v > 0 else None
            except (TypeError, ValueError):
                return None
    return None
