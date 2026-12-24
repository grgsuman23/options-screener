"""Upstox market data (read-only Analytics Token): SENSEX option chain and today's 5-minute index bars.

The token comes only from the environment (GitHub secret UPSTOX_ANALYTICS_TOKEN) and is never logged or stored.
It cannot place orders. Without a token, or if a call fails, the scanner falls back to its previous sources.
"""
from __future__ import annotations

import datetime as dt
import os

import pandas as pd
import requests

KEYS = {"SENSEX": "BSE_INDEX|SENSEX", "NIFTY": "NSE_INDEX|Nifty 50"}
BASE = "https://api.upstox.com"


def enabled() -> bool:
    return bool(os.environ.get("UPSTOX_ANALYTICS_TOKEN", "").strip())


def _get(path: str, params: dict | None = None) -> dict | list:
    tok = os.environ["UPSTOX_ANALYTICS_TOKEN"].strip()
    r = requests.get(BASE + path, params=params, timeout=15,
                     headers={"Accept": "application/json", "Authorization": f"Bearer {tok}"})
    if r.status_code != 200:
        hint = " (token missing, wrong or expired)" if r.status_code == 401 else ""
        raise RuntimeError(f"Upstox HTTP {r.status_code}{hint}: {r.text[:120].replace(tok, '***')}")
    return r.json().get("data")


def expiries(index: str) -> list[dt.date]:
    d = _get("/v2/option/contract", {"instrument_key": KEYS[index]}) or []
    return sorted({dt.date.fromisoformat(str(x["expiry"])[:10]) for x in d})


def chain(index: str, expiry: dt.date) -> dict:
    data = _get("/v2/option/chain", {"instrument_key": KEYS[index], "expiry_date": str(expiry)}) or []
    rows, spot = [], None
    for x in data:
        row = {"strike": float(x["strike_price"])}
        for side, name in (("ce", "call_options"), ("pe", "put_options")):
            o = x.get(name) or {}
            m, g = o.get("market_data") or {}, o.get("option_greeks") or {}
            oi, prev = m.get("oi"), m.get("prev_oi")
            row.update({f"{side}_ltp": m.get("ltp"), f"{side}_oi": oi, f"{side}_vol": m.get("volume"), f"{side}_iv": g.get("iv"),
                        f"{side}_chg_oi": None if oi is None or prev is None else oi - prev})
        rows.append(row)
        spot = spot or x.get("underlying_spot_price")
    if not rows or not spot:
        raise RuntimeError(f"Upstox: empty {index} chain for {expiry}")
    return {"spot": float(spot), "expiry": str(expiry), "timestamp": None, "rows": sorted(rows, key=lambda r: r["strike"]), "source": "Upstox"}


def today_bars(index: str) -> pd.DataFrame:
    """Today's 5-minute bars, stamped with the bar's start in India time (same as the stored history)."""
    key = requests.utils.quote(KEYS[index], safe="")
    c = (_get(f"/v3/historical-candle/intraday/{key}/minutes/5") or {}).get("candles") or []
    df = pd.DataFrame([x[:5] for x in c], columns=["ts", "open", "high", "low", "close"])
    if df.empty:
        return df
    df["ts"] = pd.to_datetime([dt.datetime.fromisoformat(t).replace(tzinfo=None) for t in df["ts"]])
    return df.sort_values("ts").reset_index(drop=True)


def self_test() -> int:
    if not enabled():
        print("FAIL: the secret UPSTOX_ANALYTICS_TOKEN is not set")
        return 1
    try:
        ex = expiries("SENSEX")
        up = [e for e in ex if e >= dt.date.today()]
        print("SENSEX expiries:", [str(e) for e in up[:4]])
        ch = chain("SENSEX", up[0])
        r = min(ch["rows"], key=lambda q: abs(q["strike"] - ch["spot"]))
        print(f"SENSEX {ch['spot']}: {len(ch['rows'])} strikes; ATM {r['strike']:.0f} CE {r['ce_ltp']} PE {r['pe_ltp']}")
        b = today_bars("SENSEX")
        print(f"5-minute bars today: {len(b)}" + (f", last starts {b['ts'].iloc[-1]:%H:%M}" if len(b) else " (none: market closed today)"))
    except Exception as e:  # noqa: BLE001
        print("FAIL:", str(e)[:300])
        return 1
    print("OK: Upstox works from GitHub")
    return 0


if __name__ == "__main__":
    raise SystemExit(self_test())
