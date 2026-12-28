"""Strict interpretation of explicit timestamps used by both calendars and callers."""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from .contracts import Conflict


def zone(name):
    try:
        return ZoneInfo(name)
    except (ValueError, KeyError):
        raise Conflict("invalid_zone", zone=name) from None


def instant(value: str, zone) -> datetime:
    try:
        stamp = datetime.fromisoformat(value)
        if stamp.tzinfo:
            return stamp.astimezone(timezone.utc)
        options = {stamp.replace(tzinfo=zone, fold=i).astimezone(timezone.utc) for i in (0, 1)}
        valid = [t for t in options if t.astimezone(zone).replace(tzinfo=None) == stamp]
        if len(valid) != 1:
            raise Conflict("ambiguous_time" if valid else "nonexistent_time", at=value, timezone=str(zone))
        return valid[0]
    except (ValueError, OverflowError):
        raise Conflict("invalid_time", at=value) from None


TIME_ERRORS = {"invalid_zone": "Use an IANA zone.", "ambiguous_time": "Include the UTC offset.",
               "nonexistent_time": "The local wall time is in a clock gap.", "invalid_time": "Supply an ISO time."}
