import sqlite3
from datetime import date
from pathlib import Path

from models import JournalEntry, Message, PostOffice, ResourceUsage, User


DEFAULT_DATABASE_PATH = Path(__file__).resolve().parent / "instance" / "post_offices.sqlite3"


def connect(database_path: Path) -> sqlite3.Connection:
    raise NotImplementedError


def init_db(conn: sqlite3.Connection) -> None:
    raise NotImplementedError


def get_user_by_username(conn: sqlite3.Connection, username: str) -> User | None:
    raise NotImplementedError


def update_user(conn: sqlite3.Connection, user: User) -> None:
    raise NotImplementedError


def list_offices(
    conn: sqlite3.Connection,
    city: str | None = None,
    office_type: str | None = None,
) -> list[PostOffice]:
    raise NotImplementedError


def get_office(conn: sqlite3.Connection, office_id: int) -> PostOffice | None:
    raise NotImplementedError


def update_office(conn: sqlite3.Connection, office: PostOffice) -> None:
    raise NotImplementedError


def list_usage(
    conn: sqlite3.Connection, office_id: int, start: date, end: date
) -> list[ResourceUsage]:
    raise NotImplementedError


def add_usage(conn: sqlite3.Connection, usage: ResourceUsage) -> None:
    raise NotImplementedError


def list_journal_entries(
    conn: sqlite3.Connection, office_id: int, day: date | None = None
) -> list[JournalEntry]:
    raise NotImplementedError


def add_journal_entry(conn: sqlite3.Connection, entry: JournalEntry) -> None:
    raise NotImplementedError


def mark_completed(conn: sqlite3.Connection, office_id: int, entry_id: int) -> None:
    raise NotImplementedError


def list_messages(conn: sqlite3.Connection, recipient_id: int) -> list[Message]:
    raise NotImplementedError


def add_message(conn: sqlite3.Connection, message: Message) -> None:
    raise NotImplementedError