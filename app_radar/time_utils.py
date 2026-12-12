from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional
from zoneinfo import ZoneInfo


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def to_iso(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def from_iso(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    normalized = value.strip().replace("Z", "+00:00")
    parsed = datetime.fromisoformat(normalized)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def scheduled_slot_for(
    value: datetime,
    timezone_name: str = "Asia/Shanghai",
    interval_hours: int = 6,
) -> datetime:
    """Return the UTC instant for the local scheduling slot containing ``value``.

    The radar's product-level rounds are the Shanghai-time 00/06/12/18 slots.
    Actual executions at :00, :15 and :45 are attempts inside the same slot.
    Storing the slot in UTC keeps comparisons stable while preserving that local
    scheduling meaning.
    """
    if interval_hours <= 0 or 24 % interval_hours:
        raise ValueError("interval_hours 必须是 24 的正整数因子")
    aware = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
    local = aware.astimezone(ZoneInfo(timezone_name))
    slot_hour = (local.hour // interval_hours) * interval_hours
    slot_local = local.replace(hour=slot_hour, minute=0, second=0, microsecond=0)
    return slot_local.astimezone(timezone.utc)


def parse_apple_date(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        return from_iso(value)
    except ValueError:
        try:
            return datetime.strptime(value[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except ValueError:
            return None
