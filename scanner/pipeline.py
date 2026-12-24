"""Live scan, daily settle and publishing to docs/data."""
from __future__ import annotations

import csv
import datetime as dt
import os

import pandas as pd

from . import bs, chain as chainmod
from . import model3, upstox
from .alerts import telegram
from .config import DATA, DOCS_DATA, IST, NPT, hm, log, lot_size, now_ist, read_json, write_json
from .data import closed_bars, fetch_bars, fetch_chain, load_store, merge_store
from .expiry import contract_expiry
from .indicators import add_indicators, score_row
from .report import by, stats, time_bucket
from .signals import SETUP_LABEL, detect_setups, index_vix_maps, make_vix_map, replay

JOURNAL = DATA / "journal.json"
CHAIN_LOG = DATA / "chain_log.csv"


def market_state(now: dt.datetime, cfg: dict) -> str:
    s = cfg["session"]
    if now.weekday() >= 5:
        return "closed"
    t = now.time()
    if t < hm(s["open"]):
        return "pre-open"
    if t <= dt.time(15, 35):
        return "open"
    return "closed"


def _upstox_today(name: str, df: pd.DataFrame) -> pd.DataFrame:
    """Replace today's delayed Yahoo bars with Upstox's when a token is set."""
    if not upstox.enabled():
        return df
    try:
        u = upstox.today_bars(name)
        if u.empty:
            return df
        return pd.concat([df[df["ts"].dt.date < u["ts"].iloc[0].date()], u], ignore_index=True)
    except Exception as e:  # noqa: BLE001
        log(f"{name}: Upstox bars failed, using Yahoo ({str(e)[:160]})")
        return df


def refresh_bars(cfg: dict, now: dt.datetime, rng: str = "5d") -> dict:
    out = {}
    names = {**{k: v["yahoo"] for k, v in cfg["indices"].items()}, "VIX": cfg["vix_symbol"]}
    for name, sym in names.items():
        try:
            df = fetch_bars(sym, "5m", rng)
            if (cfg["indices"].get(name) or {}).get("exchange") == "BSE" or name == "SENSEX":
                df = _upstox_today(name, df)
            out[name] = merge_store(name, df, now)
            log(f"{name}: {len(df)} bars fetched, {len(out[name])} stored, last {out[name]['ts'].iloc[-1]}")
        except Exception as e:  # noqa: BLE001
            log(f"{name}: fetch failed ({str(e)[:200]})")
            out[name] = load_store(name)
    return out


def _holidays(cfg):
    return {dt.date.fromisoformat(str(h)) for h in (cfg.get("holidays") or [])}


def _journal() -> dict:
    return read_json(JOURNAL, {"entries": []})


def scan(cfg: dict, fetch: bool = True, chains: dict | None = None) -> dict:
    now = now_ist()
    state = market_state(now, cfg)
    stores = refresh_bars(cfg, now) if fetch else {k: load_store(k) for k in [*cfg["indices"], "VIX"]}
    vmaps = index_vix_maps(cfg, stores.get("VIX"), {k: v for k, v in stores.items() if k != "VIX"})
    jr = _journal()
    known = {e["key"]: e for e in jr["entries"]}
    mins = int(cfg["session"]["bar_minutes"])
    snapshot = {"generated_at": now.strftime("%Y-%m-%d %H:%M:%S"),
                "generated_npt": now.astimezone(NPT).strftime("%H:%M"),
                "market": state, "model_version": cfg.get("model_version"),
                "model_warning": cfg.get("model_warning"), "indices": {}}
    vix = stores.get("VIX")
    if vix is not None and len(vix):
        vt = vix[vix["ts"].dt.date == vix["ts"].iloc[-1].date()]
        prev = vix[vix["ts"].dt.date < vix["ts"].iloc[-1].date()]
        snapshot["vix"] = {"value": float(vt["close"].iloc[-1]),
                           "prev": float(prev["close"].iloc[-1]) if len(prev) else None}
    new_alerts = []

    for idx, ic in cfg["indices"].items():
        bars = stores.get(idx)
        if bars is None or bars.empty:
            continue
        bars = closed_bars(bars, now, mins).tail(1600)
        df = add_indicators(bars, cfg)
        day = df["date"].iloc[-1]
        today = df[df["date"] == day].reset_index(drop=True)
        tdays = set(df["date"])
        expiry = contract_expiry(ic, day, tdays, _holidays(cfg))
        ch = (chains or {}).get(idx) if chains is not None else (fetch_chain(idx, expiry, ic) if state == "open" and fetch else None)
        spot = float(today["close"].iloc[-1])
        cview = chainmod.analyse(ch, spot, int(ic["strike_step"])) if ch else None
        if ch and ch.get("expiry"):
            try:
                expiry = dt.date.fromisoformat(ch["expiry"])
            except ValueError:
                pass

        # entry premiums taken from the live chain the first time a signal was seen
        override = {k: (e["prem_entry"], e["iv"]) for k, e in known.items()
                    if e["index"] == idx and e.get("prem_source") == "option chain"}
        calls_on = ic.get("calls", True)
        trades = replay(today, cfg, idx, vmaps[idx], tdays, premium_override=override) if calls_on else []
        last_end = (today["ts"].iloc[-1] + pd.Timedelta(minutes=mins)).strftime("%H:%M")
        fresh_keys = []
        for t in trades:
            if t["key"] not in known and t["date"] == str(day) and t["time"] == last_end and ch:
                px = chainmod.ltp(ch, t["strike"], t["side"])
                if px:
                    tyr = bs.years_to_expiry(dt.datetime.fromisoformat(f"{t['date']} {t['time']}"), dt.date.fromisoformat(t["expiry"]))
                    iv = bs.implied_vol(px, t["spot_entry"], t["strike"], tyr, float(cfg["pricing"]["risk_free"]), t["side"])
                    if iv:
                        override[t["key"]] = (px, iv)
                        fresh_keys.append(t["key"])
        if fresh_keys:
            trades = replay(today, cfg, idx, vmaps[idx], tdays, premium_override=override)

        for t in trades:
            old = known.get(t["key"])
            t["chain_bias"] = (old or {}).get("chain_bias", cview["bias"] if cview else None)
            t["chain_agrees"] = None if t["chain_bias"] is None else (t["chain_bias"] * (1 if t["side"] == "CE" else -1) > 0.25)
            if old is None:
                t["first_seen"] = now.strftime("%H:%M")
                t["seen_live"] = t["time"] == last_end and state == "open"
                t["model_version"] = cfg.get("model_version")
                if t["seen_live"]:
                    new_alerts.append(("new", t))
            else:
                t["first_seen"], t["seen_live"] = old.get("first_seen"), old.get("seen_live")
                t["model_version"] = old.get("model_version", cfg.get("model_version"))
                if old.get("status") == "open" and t["status"] == "closed" and old.get("seen_live"):
                    new_alerts.append(("exit", t))
            known[t["key"]] = t

        r = df.iloc[-1]
        score, parts = score_row(r, cfg["score_weights"])
        pending = [{"setup": s, "label": SETUP_LABEL[s], "side": side, "why": why}
                   for s, side, why in detect_setups(df, len(df) - 1, cfg)]
        snapshot["indices"][idx] = {
            "spot": spot, "prev_close": None if pd.isna(r["pdc"]) else float(r["pdc"]),
            "day_open": float(r["day_open"]), "day_high": float(today["high"].max()), "day_low": float(today["low"].min()),
            "last_bar": last_end, "date": str(day), "expiry": str(expiry), "expiry_day": expiry == day,
            "score": score, "parts": parts, "atr": float(r["atr"]), "rsi": float(r["rsi"]),
            "supertrend": int(r["st_dir"]),
            "levels": {k: (None if pd.isna(r[c]) else round(float(r[c]), 2)) for k, c in
                       [("vwap", "vwap"), ("or_high", "or_high"), ("or_low", "or_low"), ("pdh", "pdh"), ("pdl", "pdl"),
                        ("pdc", "pdc"), ("cpr_top", "cpr_top"), ("cpr_bot", "cpr_bot"), ("ema_fast", "ema_f"), ("ema_slow", "ema_s"),
                        ("supertrend_line", "st")]},
            "bars": [{"t": f"{b.ts:%H:%M}", "o": b.open, "h": b.high, "l": b.low, "c": b.close,
                      "v": round(b.vwap, 2), "e9": round(b.ema_f, 2), "e21": round(b.ema_s, 2), "st": round(b.st, 2), "sd": int(b.st_dir)}
                     for b in today.itertuples()],
            "setups_now": pending,
            "chain": cview, "chain_source": ch.get("source") if ch else None,
            "lot_size": lot_size(cfg, idx, expiry),
            "calls": calls_on, "expiry_type": ic.get("expiry", "weekly"),
            "signals_today": [t for t in trades],
        }
        if cview:
            _log_chain(now, idx, spot, cview)
        if ch and ch.get("source") != "Upstox":      # broker data is not archived in this public repo
            _snapshot(now, idx, spot, ch, int(ic["strike_step"]))
        try:
            snapshot["indices"][idx]["model3"] = model3.step(
                cfg, idx, ic, now, last_end, spot, float(score), expiry, ch, lot_size(cfg, idx, expiry), new_alerts)
        except Exception as e:  # noqa: BLE001
            log(f"model3 {idx}: {e!r}")

    jr["entries"] = sorted(known.values(), key=lambda e: (e["date"], e["time"], e["index"]))
    jr["updated"] = now.strftime("%Y-%m-%d %H:%M")
    write_json(JOURNAL, jr)
    snapshot["active"] = [e for e in jr["entries"] if e["status"] == "open"]
    write_json(DOCS_DATA / "latest.json", snapshot)
    publish_journal(cfg, jr)
    if new_alerts and cfg.get("alerts", {}).get("telegram"):
        telegram(new_alerts, cfg)
    log(f"scan {now:%H:%M} ({state}): {len(snapshot['indices'])} indices, {len(new_alerts)} alerts")
    return snapshot


def _log_chain(now, idx, spot, c):
    new = not CHAIN_LOG.exists()
    with open(CHAIN_LOG, "a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["ts", "index", "spot", "pcr", "max_pain", "call_wall", "put_wall", "atm_iv", "oi_bias", "bias"])
        w.writerow([now.strftime("%Y-%m-%d %H:%M"), idx, spot, c["pcr"], c["max_pain"], c["call_wall"], c["put_wall"],
                    c["atm_iv"], c["oi_bias"], c["bias"]])


def _snapshot(now, idx, spot, ch, step, width=10):
    """Keep real option prices near the money from every scan, to build our own history."""
    d = DATA / "chain_snapshots"
    d.mkdir(parents=True, exist_ok=True)
    f = d / f"{idx}_{now:%Y-%m}.csv"
    new = not f.exists()
    atm = round(spot / step) * step
    with open(f, "a", newline="") as fh:
        w = csv.writer(fh)
        if new:
            w.writerow(["ts", "expiry", "spot", "strike", "ce_ltp", "pe_ltp", "ce_oi", "pe_oi", "ce_iv", "pe_iv"])
        for r in ch.get("rows", []):
            if abs(r["strike"] - atm) <= width * step:
                w.writerow([now.strftime("%Y-%m-%d %H:%M"), ch.get("expiry"), round(spot, 2), r["strike"], r.get("ce_ltp"), r.get("pe_ltp"),
                            r.get("ce_oi"), r.get("pe_oi"), r.get("ce_iv"), r.get("pe_iv")])


def publish_journal(cfg: dict, jr: dict | None = None):
    jr = jr or _journal()
    e = jr["entries"]
    live = [x for x in e if x.get("seen_live")]
    out = {
        "updated": jr.get("updated"),
        "entries": e[-500:],
        "stats": {
            "all": stats(e), "seen_live": stats(live),
            "by_setup": by(e, "setup"), "by_index": by(e, "index"), "by_side": by(e, "side"),
            "by_time": by(e, time_bucket),
            "model3": model3.summary(),
            "by_chain": by([x for x in e if x.get("chain_agrees") is not None],
                           lambda x: "Option chain agreed" if x["chain_agrees"] else "Option chain did not agree"),
        },
    }
    write_json(DOCS_DATA / "journal.json", out)


def daily(cfg: dict, fetch: bool = True):
    from . import backtest
    now = now_ist()
    if fetch:
        refresh_bars(cfg, now, "60d")
    os.environ.setdefault("SCANNER_SETTLE", "1")
    scan(cfg, fetch=False, chains={})          # final replay of today on complete bars (no chain)
    backtest.write(cfg)
