"""Timezone and recurrence tools accept explicit values only."""
from datetime import datetime, timezone
import re

from dateutil.rrule import WEEKLY, rrule

from ..contracts import Conflict, Schedule, Search
from . import memory, retime, when


def line(value: str):
    if not value.strip() or len(value) > memory.MAX_LINE or value.splitlines() != [value] or "\x00" in value:
        raise Conflict("invalid_line", limit=memory.MAX_LINE)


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


def bounds(plan: Search, zone) -> dict:
    if any(not word.strip() for word in plan.keywords):
        raise Conflict("empty_keyword")
    start, end = (instant(x, zone) if x is not None else None for x in (plan.start, plan.end))
    if start and end and start >= end:
        raise Conflict("invalid_range", start=plan.start, end=plan.end)
    return {"keywords": plan.keywords, "from": start, "to": end}


def schedule(spec: Schedule, now: datetime) -> when.When:
    try:
        zone = when.zone(spec.zone)
    except ValueError:
        raise Conflict("invalid_zone", zone=spec.zone) from None
    due = instant(spec.at, zone).astimezone(zone)
    if due.timestamp() <= now.timestamp():
        raise Conflict("past", at=spec.at, now=now.isoformat())
    if due.microsecond % 1000 or "T" not in spec.at:
        raise Conflict("invalid_precision", at=spec.at)
    repeat = None
    if spec.repeat is None:
        if spec.first_at is not None:
            raise Conflict("first_without_recurrence", first_at=spec.first_at)
        if spec.until is not None:
            raise Conflict("until_without_recurrence")
    else:
        until = instant(spec.until, zone).astimezone(zone) if spec.until is not None else None
        if until and (until.timestamp() < due.timestamp() or until.microsecond or until.fold):
            raise Conflict("invalid_until", until=spec.until)
        if due.microsecond or due.fold:
            raise Conflict("invalid_recurrence_start", at=spec.at)
        if re.fullmatch(r"weekly:[1-7](,[1-7])*", spec.repeat):
            days = [int(x) - 1 for x in spec.repeat[7:].split(",")]
            if due.weekday() not in days:
                raise Conflict("off_schedule", at=spec.at)
            rule = rrule(WEEKLY, dtstart=due.replace(tzinfo=None), byweekday=days,
                         until=until and until.replace(tzinfo=None))
            repeat = when.repeat_obj(rule, due)
        elif spec.repeat in ("daily", "weekdays", "weekly", "monthly") or re.fullmatch(r"[1-9][0-9]{0,3}[mhdw]", spec.repeat):
            if spec.repeat == "weekdays" and due.weekday() > 4:
                raise Conflict("off_schedule", at=spec.at)
            repeat = when.cli_repeat(spec.repeat, due, until)
        else:
            raise Conflict("invalid_repeat", repeat=spec.repeat)
        if spec.first_at is not None:
            first = instant(spec.first_at, zone).astimezone(zone)
            if first.timestamp() <= now.timestamp():
                raise Conflict("past", at=spec.first_at, now=now.isoformat())
            if "T" not in spec.first_at or first.microsecond or first.fold:
                raise Conflict("invalid_first", first_at=spec.first_at)
            if until and first.timestamp() > until.timestamp():
                raise Conflict("invalid_until", first_at=spec.first_at, until=spec.until)
            if first != due:
                following = when.next_time(repeat, spec.zone, due)
                if following and first.timestamp() >= following.timestamp():
                    raise Conflict("occurrence_exists" if first.timestamp() == following.timestamp() else "invalid_first",
                                   first_at=spec.first_at, next_at=following.isoformat())
                repeat = retime.replace_first(repeat, due, first)
                due = first
    return when.When(due, {"planner": True}, repeat)
