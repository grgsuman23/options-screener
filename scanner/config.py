"""Settings, paths and India-time helpers."""
from __future__ import annotations

import datetime as dt
import json
import math
import os
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
BARS = DATA / "bars"
DOCS_DATA = ROOT / "docs" / "data"
IST = ZoneInfo("Asia/Kolkata")
NPT = ZoneInfo("Asia/Kathmandu")


def load_settings(path: str | Path | None = None) -> dict:
    p = Path(path) if path else ROOT / "settings.yaml"
    with open(p, encoding="utf-8") as f:
        return yaml.safe_load(f)


def now_ist() -> dt.datetime:
    forced = os.environ.get("SCANNER_NOW")          # tests / replays: "2026-12-10 11:05"
    if forced:
        return dt.datetime.fromisoformat(forced).replace(tzinfo=IST)
    return dt.datetime.now(IST)


def hm(s: str) -> dt.time:
    h, m = s.split(":")
    return dt.time(int(h), int(m))


def log(*a):
    print(f"[{dt.datetime.now(IST):%H:%M:%S} IST]", *a, file=sys.stderr, flush=True)


def _clean(o):
    if isinstance(o, float):
        return None if (math.isnan(o) or math.isinf(o)) else round(o, 4)
    if isinstance(o, dict):
        return {k: _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    if hasattr(o, "item"):                    # numpy scalars
        return _clean(o.item())
    if isinstance(o, (dt.datetime, dt.date)):
        return o.isoformat()
    return o


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(_clean(obj), f, separators=(",", ":"), ensure_ascii=False)
    tmp.replace(path)


def read_json(path: Path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def lot_size(cfg: dict, index: str, expiry: dt.date) -> int:
    ic = cfg["indices"][index]
    size = int(ic["lot_size"])
    for start, new in sorted(ic.get("lot_size_changes") or []):
        if expiry >= dt.date.fromisoformat(str(start)):
            size = int(new)
    return size
