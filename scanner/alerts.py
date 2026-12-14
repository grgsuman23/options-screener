"""Telegram alerts for new calls and exits (optional: needs TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID)."""
from __future__ import annotations

import os

import requests

from .config import log


def _fmt(kind: str, t: dict, url: str | None) -> str:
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
    if kind == "new" and cfg.get("model_warning"):
        lines.append("⚠️ " + cfg["model_warning"])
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
