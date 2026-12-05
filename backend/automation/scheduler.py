"""Har 30 second me ghadi dekho: waqt ho gaya ho aur aaj ka run na
hua ho to chala do.

App der se start ho (PC/WSL band tha) to bhi aaj ka run catch-up ho
jata hai — shart bas itni hai: waqt nikal chuka ho + aaj ka run na
hua ho = abhi chalao. Waqt machine ke local time se banta hai (WSL
ki ghadi = IST)."""
from __future__ import annotations

import threading
import time as _time
from datetime import datetime

from . import store
from .runner import run_daily

_STARTED = False


def is_due(cfg: dict, now: datetime) -> bool:
    if not cfg.get("enabled"):
        return False
    if cfg.get("last_run_date") == now.date().isoformat():
        return False
    try:
        hh, mm = str(cfg.get("daily_time") or "11:00").split(":")
        due = now.replace(hour=int(hh), minute=int(mm), second=0, microsecond=0)
    except Exception:
        return False
    return now >= due


def _loop() -> None:
    while True:
        try:
            if is_due(store.load(), datetime.now()):
                run_daily()
        except Exception:
            pass  # scheduler kabhi marna nahi chahiye — agla tick phir koshish
        _time.sleep(30)


def start_scheduler() -> None:
    global _STARTED
    if _STARTED:
        return
    _STARTED = True
    threading.Thread(target=_loop, daemon=True,
                     name="automation-scheduler").start()
