"""Automation ki persistent setting + state — data/automation.json.

Dashboard ki runtime settings (/api/settings) sirf memory me rehti
hain; automation ko restart ke baad bhi wahi setting chahiye, isliye
iski apni JSON file hai. Ek hi file me config (user ki setting) aur
state (last run, processed video ids) — koi DB migration nahi."""
from __future__ import annotations

import json
import threading
from pathlib import Path

from ..config import DATA_DIR

_LOCK = threading.RLock()

DEFAULTS = {
    "enabled": False,
    "daily_time": "11:00",
    "sources": [],            # channel / playlist / video URLs, ek per line (UI me)
    "uploads_per_day": 1,     # roz kitne Shorts upload hon
    "last_run_date": None,    # "YYYY-MM-DD" — aaj ka run ho gaya ya nahi
    "last_run": None,         # aakhri run ka pura result (status UI me dikhta hai)
    "processed_video_ids": [],  # jo video ek baar process ho gaya, dobara nahi
}


def _path() -> Path:
    return DATA_DIR / "automation.json"


def load() -> dict:
    with _LOCK:
        cfg = dict(DEFAULTS)
        p = _path()
        if p.exists():
            try:
                saved = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(saved, dict):
                    cfg.update(saved)
            except Exception:
                pass  # kharab file par defaults — scheduler kabhi atke nahi
        return cfg


def save(cfg: dict) -> dict:
    with _LOCK:
        p = _path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        return cfg


def update(**fields) -> dict:
    cfg = load()
    cfg.update(fields)
    return save(cfg)


def mark_processed(video_id: str) -> None:
    if not video_id:
        return
    cfg = load()
    ids = list(cfg.get("processed_video_ids") or [])
    if video_id not in ids:
        ids.append(video_id)
    cfg["processed_video_ids"] = ids[-500:]  # list behisab badi na ho
    save(cfg)
