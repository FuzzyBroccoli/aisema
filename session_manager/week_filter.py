from __future__ import annotations

from datetime import date, datetime, timedelta

WEEKDAYS = (
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
)


def week_bounds(
    first_day_of_week: str,
    week_limit: int,
    today: date | None = None,
) -> tuple[date, date] | None:
    if week_limit <= 0:
        return None
    try:
        first_weekday = WEEKDAYS.index(first_day_of_week.casefold())
    except ValueError:
        first_weekday = 0
    current = today or date.today()
    days_since_start = (current.weekday() - first_weekday) % 7
    current_start = current - timedelta(days=days_since_start)
    return current_start - timedelta(days=7 * (week_limit - 1)), current


def timestamp_in_week(
    timestamp_ns: int,
    first_day_of_week: str,
    week_limit: int,
    today: date | None = None,
) -> bool:
    bounds = week_bounds(first_day_of_week, week_limit, today)
    if bounds is None:
        return True
    if not timestamp_ns:
        return False
    try:
        session_day = datetime.fromtimestamp(timestamp_ns / 1_000_000_000).date()
    except (OverflowError, OSError, ValueError):
        return False
    start, end = bounds
    return start <= session_day <= end
