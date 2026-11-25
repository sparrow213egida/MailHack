import sqlite3
from datetime import date
from pathlib import Path

from models import JournalEntry, Message, PostOffice, ResourceUsage, User


DEFAULT_DATABASE_PATH = Path(__file__).resolve().parent / "instance" / "post_offices.sqlite3"


def connect(database_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(database_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    with conn:
        conn.executescript("""
            BEGIN IMMEDIATE;
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY,
                username TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS auth_sessions (
                digest BLOB PRIMARY KEY,
                csrf TEXT NOT NULL,
                user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
                expires INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS auth_sessions_expiry ON auth_sessions(expires);
            CREATE TABLE IF NOT EXISTS auth_attempts (
                bucket INTEGER NOT NULL,
                address TEXT NOT NULL,
                action TEXT NOT NULL,
                attempts INTEGER NOT NULL,
                PRIMARY KEY (bucket, address, action)
            );
        """)
        if conn.execute("PRAGMA user_version").fetchone()[0] == 0:
            # Existing sessions stored an absolute deadline eight hours after issue.
            conn.execute("UPDATE auth_sessions SET expires = expires - ?", (7 * 60 * 60,))
            conn.execute("PRAGMA user_version = 1")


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