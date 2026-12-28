"""The deployment-wide capture snapshot schedule and its UTC deadlines."""

from calendar import day_name
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.conf import settings

WEEKDAYS = tuple(range(7))
REFERENCE_DATE = date(2026, 1, 1)


@dataclass(frozen=True)
class SnapshotSchedule:
    daily: bool
    weekdays: tuple[int, ...]
    anchor_utc: datetime | None
    zone_name: str | None
    next_due: datetime | None = None
    revision: int = 0

    @property
    def zone(self):
        return ZoneInfo(self.zone_name or settings.CAPTURE_SNAPSHOT_TIME_ZONE)

    @property
    def local_time(self):
        if self.anchor_utc is None:
            return time.min
        return self.anchor_utc.astimezone(self.zone).time()

    @property
    def utc_anchor(self):
        return datetime.combine(REFERENCE_DATE, self.local_time, self.zone).astimezone(UTC)

    @property
    def days(self):
        return WEEKDAYS if self.daily else self.weekdays

    def editor(self):
        return {
            "daily": self.daily,
            "time": self.local_time.strftime("%H:%M"),
            "zone": self.zone.key,
            "days": [(day, day_name[day], day in self.days) for day in WEEKDAYS],
        }

    def occurrence(self, local_date):
        # fold=0 runs once on fall-back and shifts a nonexistent spring time
        # forward by the offset change.
        return datetime.combine(local_date, self.local_time, self.zone).astimezone(UTC)

    def next_after(self, now):
        today = now.astimezone(self.zone).date()
        for offset in range(8):
            day = today + timedelta(days=offset)
            if day.weekday() in self.days and (due := self.occurrence(day)) > now:
                return due
        raise ValueError("A snapshot schedule requires at least one weekday.")

    def stale_at_startup(self, measured_at, now):
        # The longest scheduled gap defines how old a snapshot can be between
        # runs. Compare local calendar days to account for DST.
        days = self.days
        gap = max(right - left for left, right in zip(days, (*days[1:], days[0] + 7)))
        local = now.astimezone(self.zone)
        cutoff = (local - timedelta(days=gap)).astimezone(UTC)
        return measured_at is None or measured_at < cutoff


def read_snapshot_schedule(cursor):
    cursor.execute("""
        SELECT daily, weekdays, anchor_utc, zone_name, next_due, revision
        FROM public.collector_snapshot_schedule
    """)
    daily, weekdays, anchor, zone, due, revision = cursor.fetchone()
    return SnapshotSchedule(daily, tuple(weekdays), anchor, zone, due, revision)


def edited_snapshot_schedule(daily, weekdays, value, zone):
    selected = tuple(day for day in WEEKDAYS if str(day) in weekdays)
    if not daily and not selected:
        raise ValueError("Select at least one day.")
    try:
        if len(value) != 5 or value[2] != ":":
            raise ValueError
        local_time = time.fromisoformat(value)
    except (TypeError, ValueError):
        raise ValueError("Enter a time of day.") from None
    # A winter reference date preserves the wall-clock value even if this
    # week's occurrence lands in the spring-forward gap.
    anchor = datetime.combine(REFERENCE_DATE, local_time, zone).astimezone(UTC)
    return SnapshotSchedule(daily, WEEKDAYS if daily else selected, anchor, zone.key)
