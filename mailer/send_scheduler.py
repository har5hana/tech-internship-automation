from __future__ import annotations
from datetime import datetime
from zoneinfo import ZoneInfo
from config import TIMEZONE
from .safety_checks import next_business_time

def business_window_status(now: datetime | None = None) -> dict:
    now = now or datetime.now(ZoneInfo(TIMEZONE))
    next_time = next_business_time(now)
    return {"now": now.astimezone(ZoneInfo(TIMEZONE)).isoformat(),
            "next_send_window": next_time.isoformat(), "ready_now": next_time == now.replace(minute=0, second=0, microsecond=0)}
