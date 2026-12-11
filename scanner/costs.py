"""Charges for buying and then selling an index option (intraday)."""
from __future__ import annotations


def round_trip(cfg: dict, exchange: str, qty: int, buy_px: float, sell_px: float) -> dict:
    c = cfg["costs"]
    slip = float(c.get("slippage_pct", 0))
    buy_fill = buy_px * (1 + slip)
    sell_fill = max(0.05, sell_px * (1 - slip))
    buy_val, sell_val = buy_fill * qty, sell_fill * qty
    turnover = buy_val + sell_val
    brokerage = 2 * float(c["brokerage_per_order"])
    stt = sell_val * float(c["stt_sell"])
    exch = turnover * float(c["exchange_txn"][exchange])
    sebi = turnover * float(c["sebi_per_crore"]) / 1e7
    stamp = buy_val * float(c["stamp_buy"])
    gst = (brokerage + exch + sebi) * float(c["gst"])
    charges = brokerage + stt + exch + sebi + stamp + gst
    gross = (sell_px - buy_px) * qty
    net = sell_val - buy_val - charges
    return {
        "gross": gross,
        "slippage": (buy_fill - buy_px + sell_px - sell_fill) * qty,
        "charges": charges,
        "net": net,
        "net_pct": net / (buy_px * qty) if buy_px > 0 else 0.0,
    }
