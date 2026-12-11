"""Check every data source from the GitHub runner and write what came back to research/probe.txt."""
from __future__ import annotations

import datetime as dt
import json
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scanner import data  # noqa: E402

out = [f"Probe {dt.datetime.utcnow():%Y-%m-%d %H:%M} UTC"]


def section(name, fn):
    out.append(f"\n== {name}")
    try:
        res = fn()
        out.append(res if isinstance(res, str) else json.dumps(res, default=str)[:1500])
    except Exception:  # noqa: BLE001
        out.append("FAILED: " + traceback.format_exc()[-600:])


def bars(sym):
    def f():
        df = data.fetch_bars(sym, "5m", "60d")
        return f"{len(df)} bars, {df['ts'].iloc[0]} → {df['ts'].iloc[-1]}, sessions {df['ts'].dt.date.nunique()}\n{df.tail(3).to_string()}"
    return f


for s in ("^NSEI", "^BSESN", "^INDIAVIX"):
    section(f"Yahoo 5m {s}", bars(s))


def nse():
    n = data.NSE()
    ex = n.expiries("NIFTY")
    c = n.chain("NIFTY", ex[0])
    return f"expiries {ex[:4]}  spot {c['spot']}  rows {len(c['rows'])}\nsample {c['rows'][len(c['rows']) // 2] if c['rows'] else None}"


def bse():
    b = data.BSE()
    r = b.s.get(f"{b.BASE}/ddlExpiry_IV/w", params={"ProductType": "IO", "scrip_cd": "1"}, timeout=15)
    out.append(f"expiry HTTP {r.status_code} {r.headers.get('content-type')}: {r.text[:300]!r}")
    for u in ("https://api.bseindia.com/BseIndiaAPI/api/ddlExpiry_IV/w?ProductType=IO&scrip_cd=1",
              "https://api.bseindia.com/BseIndiaAPI/api/ddlExpiry_Opt/w?scrip_cd=1",
              "https://www.bseindia.com/markets/Derivatives/DeriReports/DeriOptionchain.html"):
        try:
            rr = b.s.get(u, timeout=15)
            out.append(f"{u} -> {rr.status_code} {rr.text[:200]!r}")
        except Exception as e:  # noqa: BLE001
            out.append(f"{u} -> {e!r}")
    raw = ""
    ex = b.expiries()
    rr = b.s.get(f"{b.BASE}/DerivOptionChain_IV/w",
                 params={"Expiry": ex[0].strftime("%d %b %Y"), "scrip_cd": "1", "strprice": "0"}, timeout=15)
    j = rr.json()
    t = (j.get("Table") or [{}])
    c = b.chain(ex[0])
    return (f"{raw}\nexpiries {ex[:4]}\nchain HTTP {rr.status_code}, keys {list(j.keys())}\nfirst row keys {list(t[0].keys())}\n"
            f"mid raw row {t[len(t) // 2] if t else None}\nparsed rows {len(c['rows'])} spot {c['spot']}\n"
            f"parsed mid {c['rows'][len(c['rows']) // 2] if c['rows'] else None}")


section("NSE option chain", nse)
section("BSE option chain", bse)
p = ROOT / "research" / "probe.txt"
p.parent.mkdir(exist_ok=True)
p.write_text("\n".join(out), encoding="utf-8")
print("\n".join(out))
