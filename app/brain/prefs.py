"""Push schedule the owner sets on the settings page (design §13.6-2).

Stored in brain_settings under "push"; missing keys fall back to the defaults, so
new options never need a migration. Weekdays count from Monday = 0.
"""
from __future__ import annotations

from copy import deepcopy

from app.data_access import brain_wake

KEY = "push"
DEFAULTS = {
    "daily": {"enabled": True, "hour": 21},                    # new-link digest, every day
    "weekly": {"enabled": True, "weekday": 6, "hour": 20},     # weekly summary, Sunday
    "actions": {"enabled": True, "weekdays": [2, 5], "hour": 12},  # action reminders, Wednesday and Saturday
}


def push() -> dict:
    stored = brain_wake.get_setting(KEY, {}) or {}
    out = deepcopy(DEFAULTS)
    for name, values in stored.items():
        if name in out and isinstance(values, dict):
            out[name].update({k: v for k, v in values.items() if k in out[name]})
    return out


def _int(value, message: str) -> int:
    try:
        return int(value)
    except OverflowError:  # e.g. 1e999 in the JSON body: not a number of hours, not a server error
        raise ValueError(message) from None


def _hour(value) -> int:
    hour = _int(value, "小时要在 0–23 之间")
    if not 0 <= hour <= 23:
        raise ValueError("小时要在 0–23 之间")
    return hour


def _weekday(value) -> int:
    day = _int(value, "星期要在 0–6 之间")
    if not 0 <= day <= 6:
        raise ValueError("星期要在 0–6 之间")
    return day


def update_push(changes: dict) -> dict:
    """Validate and store a partial update, e.g. {"daily": {"hour": 22}}."""
    current = push()
    for name, values in (changes or {}).items():
        if name not in current or not isinstance(values, dict):
            raise ValueError(f"未知的推送：{name}")
        for key, value in values.items():
            if key == "enabled":
                current[name]["enabled"] = bool(value)
            elif key == "hour":
                current[name]["hour"] = _hour(value)
            elif key == "weekday" and "weekday" in current[name]:
                current[name]["weekday"] = _weekday(value)
            elif key == "weekdays" and "weekdays" in current[name]:
                days = sorted({_weekday(v) for v in value or []})
                if not days:
                    raise ValueError("至少选一天")
                current[name]["weekdays"] = days
            else:
                raise ValueError(f"未知的设置：{name}.{key}")
    brain_wake.set_setting(KEY, current)
    return current
