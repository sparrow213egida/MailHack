from calendar import monthrange
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from enum import IntEnum, StrEnum
from math import isfinite
from typing import Protocol

from models import ResourceUsage


class Resource(StrEnum):
    HOT_WATER = "hot_water"
    COLD_WATER = "cold_water"
    ELECTRICITY = "electricity"
    HEATING = "heating"
    GAS = "gas"


class ForecastHorizon(IntEnum):
    MONTH = 1
    YEAR = 12


@dataclass(frozen=True)
class ForecastPoint:
    day: date
    amount: float


class UsagePredictor(Protocol):
    def __call__(
        self,
        history: Sequence[ResourceUsage],
        resource: Resource,
        start: date,
        end: date,
    ) -> Sequence[ForecastPoint]:
        """Return dated predictions for one office and resource, from start through end."""


def predict_usage(
    history: Sequence[ResourceUsage],
    resource: Resource,
    start: date,
    end: date,
) -> Sequence[ForecastPoint]:
    """Точка подключения модели временных рядов."""
    raise NotImplementedError


def forecast_usage(
    history: Sequence[ResourceUsage],
    resource: Resource,
    horizon: ForecastHorizon,
    *,
    as_of: date,
    predictor: UsagePredictor = predict_usage,
) -> list[ForecastPoint]:
    observations = sorted(
        (
            row
            for row in history
            if row.recorded_at.date() <= as_of
            and getattr(row, resource) is not None
        ),
        key=lambda row: row.recorded_at,
    )
    if not observations:
        return []

    start = as_of + timedelta(days=1)
    year_offset, month_index = divmod(as_of.month - 1 + horizon, 12)
    year, month = as_of.year + year_offset, month_index + 1
    end = date(year, month, min(as_of.day, monthrange(year, month)[1]))

    points = sorted(predictor(observations, resource, start, end), key=lambda prediction: prediction.day)
    seen_days: set[date] = set()
    for point in points:
        if not start <= point.day <= end or not isfinite(point.amount):
            raise ValueError("Прогноз содержит дату вне периода или некорректное значение.")
        if point.day in seen_days:
            raise ValueError("Прогноз содержит несколько значений за одну дату.")
        seen_days.add(point.day)
    return points
