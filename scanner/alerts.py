"""Telegram alerts for new calls and exits (optional: needs TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID)."""
from __future__ import annotations

import os

import requests

from .config import log


def _legs(p):
    out = []
    for lg in p["legs"]:
        px = f" @ ₹{lg['entry']:.1f}" if lg.get("entry") else ""
        stop = f" (stop ₹{lg['stop']:.1f})" if lg.get("stop") else (f" (stop {lg['stop_rule']})" if lg.get("stop_rule") else "")
        out.append(f"{'SELL' if lg['side'] == 'sell' else 'BUY '} {int(lg['strike'])} {lg['type']}{px}{stop}")
    return "\n".join(out)


def _fmt_m3(kind: str, p: dict, url: str | None) -> str:
    qty = p.get("lots", 1) * p.get("lot_size", 0)
    if kind == "m3_open":
        head = f"🟦 <b>{p['index']} expiry-day {'iron fly' if p['kind'] == 'fly' else p.get('direction', 'credit spread')}</b> · {p['opened']} IST · {p.get('lots', 1)} lot ({qty} qty)"
        rule = ("Each short leg: stop at +50% of its premium (close that leg and its hedge). Exit all by 15:15."
                if p["kind"] == "fly" else
                f"Credit ₹{p.get('credit', 0):.1f}. Stop when the spread costs ₹{p.get('stop_value', 0):.1f}, take profit at ₹{p.get('target_value', 0):.1f}. Exit by 15:15.")
        if p["kind"] != "fly" and p.get("credit") is None:
            rule = "Stop when the spread costs 2× the credit you received, take profit at 20% of it. Exit by 15:15."
        lines = [head, _legs(p), rule]
        if p.get("delay_min"):
            lines.append(f"⚠️ Index feed is {p['delay_min']} min late: check that the sold strike still fits the current index level.")
        if not p.get("tracked"):
            lines.append("Live prices for this index aren't available to the screener: check premiums in your broker app.")
    elif kind == "m3_stop":
        lg = p["leg"]
        lines = [f"⛔ <b>{p['index']} {p['tranche']} fly</b>: {int(lg['strike'])} {lg['type']} hit its stop at ₹{lg['exit']:.1f}. "
                 f"Close it and its hedge; keep the other side with its own stop."]
    else:
        res = f"net ₹{p['net_rs']:,} ({p['lots']} lot)" if p.get("net_rs") is not None else "result not tracked"
        lines = [f"⏹ <b>{p['index']} {p['tranche']} {p['kind']}</b> closed ({p.get('exit_reason')}): {res}"]
    if url:
        lines.append(url)
    return "\n".join(lines)


def _fmt(kind: str, t: dict, url: str | None) -> str:
    if kind.startswith("m3_"):
        return _fmt_m3(kind, t, url)
    if kind.startswith("b1_"):
        from .b1 import fmt
        return fmt(kind, t, url)
    arrow = "🟢" if t["side"] == "CE" else "🔴"
    if kind == "new":
        lines = [
            f"{arrow} <b>{t['index']} {int(t['strike'])} {t['side']}</b> · expiry {t['expiry']}",
            f"{t['setup_label']} at {t['time']} IST: {t['why']}",
            f"Buy near ₹{t['prem_entry']:.1f} ({t['prem_source']}) · lot {t['lot_size']}",
            f"Index stop {t['stop_u']:.0f} · " + (f"target {t['target_u']:.0f}" if t.get("target_u") else "then trail 3 ATR behind the best price")
            + f" · premium stop ₹{t['prem_stop'] or 0:.1f}",
            f"Score {t['score']:+.0f}" + ("" if t.get("chain_agrees") is None else
                                         f" · option chain {'agrees' if t['chain_agrees'] else 'does not agree'}"),
            "Exit by 15:15 IST at the latest.",
        ]
    else:
        lines = [f"⏹ <b>{t['index']} {int(t['strike'])} {t['side']}</b> closed at {t['exit_time']}: {t['exit_reason']}",
                 f"₹{t['prem_entry']:.1f} → ₹{t['prem_exit']:.1f} · net ₹{t['net_rs']:,.0f} per lot ({t['net_pct'] * 100:+.1f}%)"]
    if url:
        lines.append(url)
    return "\n".join(lines)


def telegram(items: list, cfg: dict) -> None:
    tok, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not tok or not chat:
        return
    for kind, t in items:
        try:
            requests.post(f"https://api.telegram.org/bot{tok}/sendMessage",
                          json={"chat_id": chat, "text": _fmt(kind, t, cfg.get("dashboard_url")), "parse_mode": "HTML",
                                "disable_web_page_preview": True}, timeout=15)
        except Exception as e:  # noqa: BLE001
            log(f"telegram failed: {e}")
