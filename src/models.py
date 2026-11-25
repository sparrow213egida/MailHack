from dataclasses import dataclass, field
from datetime import date, datetime, time
from enum import IntEnum
from typing import Literal


JournalKind = Literal["cleaning", "maintenance", "meter_readings", "repairs"]


class AccessLevel(IntEnum):
    BRANCH_EMPLOYEE = 0
    MANAGER = 1
    FACILITIES_SERVICE = 2
    REGIONAL_MANAGER = 3
    ADMINISTRATOR = 4


@dataclass
class User:
    id: int
    username: str
    access_level: AccessLevel
    office_id: int = 0  # 0 — пользователь не привязан к отделению

    def __post_init__(self) -> None:
        self.access_level = AccessLevel(self.access_level)


@dataclass
class BranchEmployee(User):
    access_level: AccessLevel = field(default=AccessLevel.BRANCH_EMPLOYEE, init=False)


@dataclass
class Manager(User):
    access_level: AccessLevel = field(default=AccessLevel.MANAGER, init=False)


@dataclass
class FacilitiesServiceUser(User):
    access_level: AccessLevel = field(default=AccessLevel.FACILITIES_SERVICE, init=False)


@dataclass
class RegionalManager(User):
    access_level: AccessLevel = field(default=AccessLevel.REGIONAL_MANAGER, init=False)


@dataclass
class Administrator(User):
    access_level: AccessLevel = field(default=AccessLevel.ADMINISTRATOR, init=False)


@dataclass
class PostOffice:
    id: int
    address: str
    city: str
    office_type: str
    area_m2: float
    floor_count: int
    # День недели -> список интервалов работы.
    opening_hours: dict[str, list[tuple[time, time]]] = field(default_factory=dict)
    # Должность -> ФИО.
    responsible_people: dict[str, str] = field(default_factory=dict)
    photo_links: list[str] = field(default_factory=list)
    document_links: list[str] = field(default_factory=list)


@dataclass
class ResourceUsage:
    office_id: int
    recorded_at: datetime
    hot_water: float | None = None
    cold_water: float | None = None
    electricity: float | None = None
    heating: float | None = None
    gas: float | None = None


@dataclass
class JournalEntry:
    id: int
    office_id: int
    kind: JournalKind
    description: str
    due_date: date
    responsible_user_id: int
    completed: bool = False
    reminder_at: datetime | None = None


@dataclass
class Message:
    id: int
    recipient_id: int
    sender_id: int | None  # None для системного напоминания
    body: str
    created_at: datetime