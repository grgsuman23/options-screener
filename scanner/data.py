"""Market data: 5-minute index bars and India VIX (Yahoo Finance), option chains (NSE / BSE)."""
from __future__ import annotations

import datetime as dt
import re
import time

import pandas as pd
import requests

from . import upstox
from .config import BARS, IST, log, now_ist

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")


# ---------------------------------------------------------------- Yahoo bars
def _yahoo_chart(symbol: str, interval: str, rng: str) -> pd.DataFrame:
    last_err = None
    for host in ("query1", "query2"):
        url = f"https://{host}.finance.yahoo.com/v8/finance/chart/{requests.utils.quote(symbol)}"
        try:
            r = requests.get(url, params={"interval": interval, "range": rng, "includePrePost": "false"},
                             headers={"User-Agent": UA}, timeout=20)
            if r.status_code != 200:
                last_err = f"HTTP {r.status_code}: {r.text[:150]}"
                continue
            res = r.json()["chart"]["result"][0]
            q = res["indicators"]["quote"][0]
            df = pd.DataFrame({"ts": pd.to_datetime(res["timestamp"], unit="s", utc=True),
                               "open": q["open"], "high": q["high"], "low": q["low"], "close": q["close"]})
            df["ts"] = df["ts"].dt.tz_convert(IST).dt.tz_localize(None)
            return df.dropna()
        except Exception as e:  # noqa: BLE001
            last_err = repr(e)
    raise RuntimeError(f"Yahoo {symbol} {interval} {rng}: {last_err}")


def _yfinance(symbol: str, interval: str, rng: str) -> pd.DataFrame:
    import yfinance as yf
    h = yf.Ticker(symbol).history(period=rng, interval=interval, auto_adjust=False)
    if h.empty:
        raise RuntimeError(f"yfinance {symbol}: no rows")
    h = h.reset_index()
    tcol = h.columns[0]
    df = pd.DataFrame({"ts": pd.to_datetime(h[tcol]), "open": h["Open"], "high": h["High"],
                       "low": h["Low"], "close": h["Close"]})
    if df["ts"].dt.tz is not None:
        df["ts"] = df["ts"].dt.tz_convert(IST).dt.tz_localize(None)
    return df.dropna()


def fetch_bars(symbol: str, interval: str = "5m", rng: str = "60d") -> pd.DataFrame:
    errs = []
    for fn, r_ in ((_yahoo_chart, rng), (_yahoo_chart, "59d" if rng == "60d" else rng), (_yfinance, rng)):
        try:
            df = fn(symbol, interval, r_)
            df = df[(df["ts"].dt.time >= dt.time(9, 15)) & (df["ts"].dt.time < dt.time(15, 30))]
            df = df[df["ts"].dt.weekday < 5]
            if interval == "5m":
                df = on_grid(df)
            return df.sort_values("ts").drop_duplicates("ts", keep="last").reset_index(drop=True)
        except Exception as e:  # noqa: BLE001
            errs.append(str(e)[:200])
    raise RuntimeError(" | ".join(errs))


def on_grid(df: pd.DataFrame) -> pd.DataFrame:
    """Keep true 5-minute bars only. Yahoo appends a live quote stamped mid-bar (e.g. 15:00:39); it is not a bar."""
    if df.empty:
        return df
    t = pd.to_datetime(df["ts"])
    return df[(t.dt.minute % 5 == 0) & (t.dt.second == 0)]


def store_path(name: str) -> "pd.Path":
    return BARS / f"{name}_5m.csv"


def load_store(name: str) -> pd.DataFrame:
    p = store_path(name)
    if not p.exists():
        return pd.DataFrame(columns=["ts", "open", "high", "low", "close"])
    return on_grid(pd.read_csv(p, parse_dates=["ts"])).reset_index(drop=True)


def merge_store(name: str, new: pd.DataFrame, now: dt.datetime | None = None) -> pd.DataFrame:
    """Add new bars to the stored history. The bar in progress is never stored."""
    if now is not None:
        cutoff = now.replace(tzinfo=None) - dt.timedelta(minutes=5)
        new = new[new["ts"] <= cutoff]
    old = load_store(name)
    df = pd.concat([old, new], ignore_index=True)
    df = df.sort_values("ts").drop_duplicates("ts", keep="last").reset_index(drop=True)
    for c in ("open", "high", "low", "close"):
        df[c] = df[c].astype(float).round(2)
    BARS.mkdir(parents=True, exist_ok=True)
    df.to_csv(store_path(name), index=False)
    return df


def closed_bars(df: pd.DataFrame, now: dt.datetime, minutes: int = 5) -> pd.DataFrame:
    cutoff = now.replace(tzinfo=None) - dt.timedelta(minutes=minutes)
    return df[df["ts"] <= cutoff].reset_index(drop=True)


# ---------------------------------------------------------------- option chains
class NSE:
    BASE = "https://www.nseindia.com"

    def __init__(self):
        self.s = requests.Session()
        self.s.headers.update({"User-Agent": UA, "Accept": "application/json, text/plain, */*",
                               "Accept-Language": "en-US,en;q=0.9", "Referer": f"{self.BASE}/option-chain"})
        self._warm = False

    def _get(self, path, params=None):
        if not self._warm:
            self.s.get(f"{self.BASE}/option-chain", timeout=15)
            self._warm = True
        r = self.s.get(f"{self.BASE}{path}", params=params, timeout=15)
        if r.status_code != 200 or not r.text.strip().startswith("{"):
            raise RuntimeError(f"NSE {path}: HTTP {r.status_code} {r.text[:120]}")
        return r.json()

    def expiries(self, symbol="NIFTY") -> list[dt.date]:
        try:
            j = self._get("/api/option-chain-contract-info", {"symbol": symbol})
            raw = j.get("expiryDates") or []
        except Exception:  # noqa: BLE001
            j = self._get("/api/option-chain-indices", {"symbol": symbol})
            raw = j["records"]["expiryDates"]
        return sorted(dt.datetime.strptime(x, "%d-%b-%Y").date() for x in raw)

    def chain(self, symbol: str, expiry: dt.date) -> dict:
        exp = expiry.strftime("%d-%b-%Y")
        try:
            j = self._get("/api/option-chain-v3", {"type": "Indices", "symbol": symbol, "expiry": exp})
        except Exception:  # noqa: BLE001
            j = self._get("/api/option-chain-indices", {"symbol": symbol})
        rec = j.get("records", {})
        rows = []
        for d in rec.get("data", []):
            if d.get("expiryDate", d.get("expiryDates", exp)) not in (exp, None) and "expiryDate" in d:
                continue
            ce, pe = d.get("CE") or {}, d.get("PE") or {}
            rows.append({"strike": float(d["strikePrice"]),
                         "ce_oi": ce.get("openInterest"), "ce_chg_oi": ce.get("changeinOpenInterest"),
                         "ce_ltp": ce.get("lastPrice"), "ce_iv": ce.get("impliedVolatility"), "ce_vol": ce.get("totalTradedVolume"),
                         "pe_oi": pe.get("openInterest"), "pe_chg_oi": pe.get("changeinOpenInterest"),
                         "pe_ltp": pe.get("lastPrice"), "pe_iv": pe.get("impliedVolatility"), "pe_vol": pe.get("totalTradedVolume")})
        return {"spot": rec.get("underlyingValue"), "expiry": str(expiry), "timestamp": rec.get("timestamp"),
                "rows": rows, "source": "NSE"}


class BSE:
    BASE = "https://api.bseindia.com/BseIndiaAPI/api"

    def __init__(self):
        self.s = requests.Session()
        self.s.headers.update({"User-Agent": UA, "Accept": "application/json, text/plain, */*",
                               "Referer": "https://www.bseindia.com/", "Origin": "https://www.bseindia.com"})

    def expiries(self, scrip_cd="1") -> list[dt.date]:
        r = self.s.get(f"{self.BASE}/ddlExpiry_IV/w", params={"ProductType": "IO", "scrip_cd": scrip_cd}, timeout=15)
        j = r.json()
        items = j.get("Table1") or j.get("Table") or []
        out = []
        for it in items:
            v = it.get("ExpiryDate") or next(iter(it.values()))
            for fmt in ("%d %b %Y", "%d-%b-%Y", "%Y-%m-%d"):
                try:
                    out.append(dt.datetime.strptime(str(v).strip(), fmt).date())
                    break
                except ValueError:
                    pass
        return sorted(set(out))

    def chain(self, expiry: dt.date, scrip_cd="1") -> dict:
        r = self.s.get(f"{self.BASE}/DerivOptionChain_IV/w",
                       params={"Expiry": expiry.strftime("%d %b %Y"), "scrip_cd": scrip_cd, "strprice": "0"}, timeout=15)
        j = r.json()
        table = j.get("Table") or []
        rows = []

        def num(v):
            try:
                return float(str(v).replace(",", "").strip() or "nan")
            except ValueError:
                return None

        def pick(d, pats):
            for k in d:
                kl = k.lower()
                if all(re.search(p, kl) for p in pats):
                    return d[k]
            return None

        spot = None
        for d in table:
            strike = num(pick(d, [r"strike"]))
            if not strike:
                continue
            rows.append({
                "strike": strike,
                "ce_oi": num(pick(d, [r"^c_", r"open_?int"])), "ce_chg_oi": num(pick(d, [r"^c_", r"(chng|change|chg)"])),
                "ce_ltp": num(pick(d, [r"^c_", r"(ltp|last)"])), "ce_iv": num(pick(d, [r"^c_", r"iv"])),
                "ce_vol": num(pick(d, [r"^c_", r"vol"])),
                "pe_oi": num(pick(d, [r"^(?!c_)", r"open_?int"])), "pe_chg_oi": num(pick(d, [r"^(?!c_)", r"(chng|change|chg)"])),
                "pe_ltp": num(pick(d, [r"^(?!c_)", r"(ltp|last)"])), "pe_iv": num(pick(d, [r"^(?!c_)", r"iv"])),
                "pe_vol": num(pick(d, [r"^(?!c_)", r"vol"])),
            })
            spot = spot or num(pick(d, [r"(ul_?price|underlying)"]))
        return {"spot": spot, "expiry": str(expiry), "timestamp": None, "rows": rows, "source": "BSE"}


def fetch_chain(index: str, expiry: dt.date | None, ic: dict | None = None) -> dict | None:
    """Live option chain, or None if the exchange refuses (common from cloud servers)."""
    ic = ic or {}
    try:
        if ic.get("exchange", "NSE" if index != "SENSEX" else "BSE") == "NSE":
            sym = ic.get("chain_symbol", index)
            nse = NSE()
            exps = nse.expiries(sym)
            exp = expiry if expiry in exps else next((e for e in exps if e >= dt.date.today()), exps[0])
            out = nse.chain(sym, exp)
            out["expiries"] = [str(e) for e in exps[:6]]
        elif upstox.enabled() and index in upstox.KEYS:
            exps = [e for e in upstox.expiries(index) if e >= now_ist().date()]
            out = upstox.chain(index, expiry if expiry in exps else exps[0])
            out["expiries"] = [str(e) for e in exps[:6]]
        else:
            bse = BSE()
            exps = bse.expiries()
            exp = expiry if expiry in exps else (exps[0] if exps else expiry)
            out = bse.chain(exp)
            out["expiries"] = [str(e) for e in exps[:6]]
        if not out["rows"]:
            raise RuntimeError("empty chain")
        return out
    except Exception as e:  # noqa: BLE001
        log(f"option chain {index}: unavailable ({str(e)[:160]})")
        return None


def retry(fn, tries=3, wait=3):
    for k in range(tries):
        try:
            return fn()
        except Exception:  # noqa: BLE001
            if k == tries - 1:
                raise
            time.sleep(wait)
