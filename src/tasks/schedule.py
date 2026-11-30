from calendar import monthrange
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone


MOSCOW = timezone(timedelta(hours=3))
FIRST_YEAR = 2
LAST_YEAR = 9998
UNITS = {"hours": "часы", "days": "дни", "weeks": "недели", "months": "месяцы", "years": "годы"}
FIXED_STEPS = {
    "hours": timedelta(hours=1),
    "days": timedelta(days=1),
    "weeks": timedelta(weeks=1),
}
WEEKDAYS = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")


def now() -> datetime:
    return datetime.now(MOSCOW).replace(tzinfo=None, second=0, microsecond=0)


def date_key(value: datetime) -> str:
    return value.isoformat(timespec="minutes")


@dataclass(frozen=True)
class Schedule:
    first: datetime
    interval: int = 1
    unit: str | None = None

    @property
    def month_step(self) -> int:
        return self.interval * (12 if self.unit == "years" else 1)

    def at(self, index: int) -> datetime:
        if self.unit is None:
            return self.first
        if self.unit in FIXED_STEPS:
            return self.first + FIXED_STEPS[self.unit] * (self.interval * index)
        year, month = divmod(self.first.year * 12 + self.first.month - 1 + self.month_step * index, 12)
        month += 1
        return self.first.replace(year=year, month=month, day=min(self.first.day, monthrange(year, month)[1]))

    def from_index(self, lower: datetime) -> int:
        if self.unit is None or lower <= self.first:
            return 0
        if self.unit in FIXED_STEPS:
            return (lower - self.first) // (FIXED_STEPS[self.unit] * self.interval)
        month_delta = (lower.year - self.first.year) * 12 + lower.month - self.first.month
        return month_delta // self.month_step

    def between(self, start: datetime, end: datetime) -> Iterator[datetime]:
        if self.unit is None:
            if start <= self.first < end:
                yield self.first
            return
        index = self.from_index(start)
        while True:
            try:
                value = self.at(index)
            except (ValueError, OverflowError):
                return
            if value >= end:
                return
            if value >= start:
                yield value
            index += 1


@dataclass(frozen=True)
class Period:
    view: str
    selected: date

    @property
    def start(self) -> date:
        if self.view == "week":
            return self.selected - timedelta(days=self.selected.weekday())
        return self.selected.replace(day=1)

    @property
    def end(self) -> date:
        if self.view == "week":
            return self.start + timedelta(days=7)
        return self.start + timedelta(days=monthrange(self.start.year, self.start.month)[1])

    @property
    def previous(self) -> date | None:
        previous = self.start - timedelta(days=1)
        return previous if previous.year >= FIRST_YEAR else None

    @property
    def following(self) -> date | None:
        following = self.end
        return following if following.year <= LAST_YEAR else None

    @property
    def days(self) -> list[date]:
        return [self.start + timedelta(days=offset) for offset in range((self.end - self.start).days)]
