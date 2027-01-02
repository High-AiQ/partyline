"""Pure 5-field cron expression evaluator with DST-safe IANA timezone handling."""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import UTC, datetime
import math
import os
from pathlib import Path
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

ALIASES: dict[str, str] = {
    "@hourly": "0 * * * *",
    "@daily": "0 0 * * *",
    "@weekly": "0 0 * * 0",
    "@monthly": "0 0 1 * *",
}

MONTH_NAMES: dict[str, int] = {
    name: idx
    for idx, name in enumerate(
        ("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"),
        start=1,
    )
}

DOW_NAMES: dict[str, int] = {
    name: idx for idx, name in enumerate(("SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT"))
}

_INT_RE = re.compile(r"^\d+$")
_MAX_SEARCH_YEARS = 100


@dataclass(frozen=True)
class CronSchedule:
    """Parsed 5-field cron schedule using Vixie DOM/DOW union semantics."""

    expression: str
    minutes: frozenset[int]
    hours: frozenset[int]
    days: frozenset[int]
    months: frozenset[int]
    weekdays: frozenset[int]
    dom_restricted: bool
    dow_restricted: bool

    def matches_day(self, year: int, month: int, day: int) -> bool:
        """Return True if the calendar date matches this schedule's DOM/DOW rules."""
        dom_ok = day in self.days
        # Python weekday(): Mon=0..Sun=6 -> cron DOW: Sun=0..Sat=6
        cron_dow = (datetime(year, month, day).weekday() + 1) % 7
        dow_ok = cron_dow in self.weekdays
        if self.dom_restricted and self.dow_restricted:
            return dom_ok or dow_ok
        return dom_ok and dow_ok


def _parse_atom(token: str, lo: int, hi: int, names: dict[str, int] | None, label: str) -> int:
    upper = token.upper()
    if names is not None and upper in names:
        return names[upper]
    if not _INT_RE.fullmatch(token):
        raise ValueError(f"invalid {label} value {token!r}")
    value = int(token)
    if value < lo or value > hi:
        raise ValueError(f"{label} value {value} out of range {lo}-{hi}")
    return value


def _parse_field(
    raw: str,
    lo: int,
    hi: int,
    *,
    label: str,
    names: dict[str, int] | None = None,
    wrap_seven_to_zero: bool = False,
) -> frozenset[int]:
    if not raw:
        raise ValueError(f"empty {label} field")
    values: set[int] = set()
    for part in raw.split(","):
        if not part:
            raise ValueError(f"empty item in {label} field {raw!r}")
        if part.count("/") > 1:
            raise ValueError(f"invalid step syntax in {label} field: {part!r}")
        step = 1
        base = part
        if "/" in part:
            base, step_raw = part.split("/", 1)
            if not _INT_RE.fullmatch(step_raw):
                raise ValueError(f"invalid step {step_raw!r} in {label} field")
            step = int(step_raw)
            if step < 1:
                raise ValueError(f"step must be >= 1 in {label} field: {part!r}")

        if base == "*":
            start, end = lo, hi
        elif "-" in base:
            if base.count("-") != 1:
                raise ValueError(f"invalid range {base!r} in {label} field")
            start_raw, end_raw = base.split("-", 1)
            start = _parse_atom(start_raw, lo, hi, names, label)
            end = _parse_atom(end_raw, lo, hi, names, label)
            if start > end:
                raise ValueError(f"range start > end ({start} > {end}) in {label} field: {part!r}")
        elif "/" in part:
            raise ValueError(f"step requires '*' or range 'a-b' in {label} field: {part!r}")
        else:
            val = _parse_atom(base, lo, hi, names, label)
            start, end = val, val

        for num in range(start, end + 1, step):
            values.add(0 if (wrap_seven_to_zero and num == 7) else num)

    if not values:
        raise ValueError(f"{label} field produced no values: {raw!r}")
    return frozenset(values)


def parse_cron(expr: str) -> CronSchedule:
    """Parse a 5-field cron expression or standard alias into a CronSchedule."""
    if not isinstance(expr, str):
        raise ValueError("cron expression must be a string")
    text = expr.strip()
    if not text:
        raise ValueError("cron expression must not be empty")
    if text.startswith("@"):
        alias = text.lower()
        if alias not in ALIASES:
            allowed = ", ".join(sorted(ALIASES))
            raise ValueError(f"unknown cron alias {text!r} (expected one of: {allowed})")
        expanded = ALIASES[alias]
    else:
        expanded = text

    fields = expanded.split()
    if len(fields) != 5:
        raise ValueError(
            f"cron expression must have exactly 5 fields (got {len(fields)}): {expr!r}"
        )
    min_raw, hour_raw, dom_raw, month_raw, dow_raw = fields
    return CronSchedule(
        expression=text,
        minutes=_parse_field(min_raw, 0, 59, label="minute"),
        hours=_parse_field(hour_raw, 0, 23, label="hour"),
        days=_parse_field(dom_raw, 1, 31, label="day-of-month"),
        months=_parse_field(month_raw, 1, 12, label="month", names=MONTH_NAMES),
        weekdays=_parse_field(
            dow_raw, 0, 7, label="day-of-week", names=DOW_NAMES, wrap_seven_to_zero=True
        ),
        dom_restricted=dom_raw != "*",
        dow_restricted=dow_raw != "*",
    )


def validate_timezone(tz_name: str) -> ZoneInfo:
    """Validate and return an IANA ZoneInfo instance."""
    if not isinstance(tz_name, str) or not tz_name.strip():
        raise ValueError("timezone must be a non-empty IANA timezone name")
    name = tz_name.strip()
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, KeyError) as exc:
        raise ValueError(f"unknown IANA timezone {name!r}") from exc


def default_timezone_name() -> str:
    """Return the host's local IANA timezone name, falling back to UTC."""
    env_tz = os.environ.get("TZ", "").strip()
    if env_tz.startswith(":"):
        env_tz = env_tz[1:].strip()
    if env_tz:
        try:
            validate_timezone(env_tz)
            return env_tz
        except ValueError:
            pass
    local_tz = datetime.now().astimezone().tzinfo
    key = getattr(local_tz, "key", None)
    if isinstance(key, str) and key:
        try:
            validate_timezone(key)
            return key
        except ValueError:
            pass
    for candidate in (Path("/etc/timezone"), Path("/etc/localtime")):
        try:
            if candidate.name == "timezone" and candidate.is_file():
                name = candidate.read_text(encoding="utf-8").strip()
                if name:
                    validate_timezone(name)
                    return name
            if candidate.is_symlink():
                target = str(candidate.resolve())
                if "zoneinfo/" in target:
                    name = target.split("zoneinfo/", 1)[1]
                    validate_timezone(name)
                    return name
        except (OSError, ValueError):
            continue
    return "UTC"


def _local_to_utc_if_valid(
    year: int, month: int, day: int, hour: int, minute: int, tz: ZoneInfo
) -> float | None:
    """Convert local wall-clock time to UTC epoch, skipping spring-forward gaps.

    Uses fold=0 so fall-back ambiguous times fire once on their first occurrence.
    """
    local_dt = datetime(year, month, day, hour, minute, 0, tzinfo=tz, fold=0)
    utc_dt = local_dt.astimezone(UTC)
    roundtrip = utc_dt.astimezone(tz)
    if (roundtrip.year, roundtrip.month, roundtrip.day, roundtrip.hour, roundtrip.minute) != (
        year,
        month,
        day,
        hour,
        minute,
    ):
        return None
    return utc_dt.timestamp()


def _next_run_for_schedule(schedule: CronSchedule, tz: ZoneInfo, after_ts: float) -> float:
    if not isinstance(after_ts, (int, float)) or not math.isfinite(after_ts):
        raise ValueError("after_ts must be a finite epoch timestamp")

    start_local = datetime.fromtimestamp(after_ts, tz=UTC).astimezone(tz)
    start_year, start_month, start_day = start_local.year, start_local.month, start_local.day
    start_hour, start_minute = start_local.hour, start_local.minute

    sorted_months = sorted(schedule.months)
    sorted_hours = sorted(schedule.hours)
    sorted_minutes = sorted(schedule.minutes)
    max_year = min(start_year + _MAX_SEARCH_YEARS, 9999)

    for year in range(start_year, max_year + 1):
        for month in sorted_months:
            if year == start_year and month < start_month:
                continue
            days_in_month = calendar.monthrange(year, month)[1]
            first_day = start_day if (year == start_year and month == start_month) else 1
            for day in range(first_day, days_in_month + 1):
                if not schedule.matches_day(year, month, day):
                    continue
                is_start_day = year == start_year and month == start_month and day == start_day
                for hour in sorted_hours:
                    if is_start_day and hour < start_hour:
                        continue
                    is_start_hour = is_start_day and hour == start_hour
                    for minute in sorted_minutes:
                        if is_start_hour and minute < start_minute:
                            continue
                        ts = _local_to_utc_if_valid(year, month, day, hour, minute, tz)
                        if ts is not None and ts > after_ts:
                            return ts

    raise ValueError(
        f"cron expression {schedule.expression!r} has no matching run within {_MAX_SEARCH_YEARS} years"
    )


def next_run_after(expr: str, tz_name: str, after_ts: float) -> float:
    """Return the next UTC epoch timestamp strictly after after_ts."""
    schedule = parse_cron(expr)
    tz = validate_timezone(tz_name)
    return _next_run_for_schedule(schedule, tz, after_ts)


def preview_next_runs(expr: str, tz_name: str, after_ts: float, count: int = 5) -> list[float]:
    """Return the next ``count`` UTC epoch timestamps strictly after after_ts."""
    if not isinstance(count, int) or isinstance(count, bool) or count < 0:
        raise ValueError("count must be a non-negative integer")
    schedule = parse_cron(expr)
    tz = validate_timezone(tz_name)
    runs: list[float] = []
    cursor = after_ts
    for _ in range(count):
        nxt = _next_run_for_schedule(schedule, tz, cursor)
        runs.append(nxt)
        cursor = nxt
    return runs
