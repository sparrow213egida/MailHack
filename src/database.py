import csv
import sqlite3
from datetime import date
from pathlib import Path

from models import JournalEntry, Message, PostOffice, ResourceUsage, User


DEFAULT_METRICS_CSV = Path(__file__).resolve().parent / "synt_df.csv"
DEFAULT_DATABASE_PATH = Path(__file__).resolve().parent / "instance" / "post_offices.sqlite3"


def connect(database_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(database_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


TASKS_SCHEMA = """
    CREATE TABLE IF NOT EXISTS tasks (
        id INTEGER PRIMARY KEY, office TEXT NOT NULL REFERENCES access_offices(office),
        description TEXT NOT NULL, assignee INTEGER REFERENCES users(id),
        created_by INTEGER NOT NULL REFERENCES users(id), completed_by INTEGER REFERENCES users(id)
    )
"""
TASKS_INDEX = "CREATE INDEX IF NOT EXISTS tasks_office ON tasks(office, assignee)"


def init_db(conn: sqlite3.Connection) -> None:
    with conn:
        conn.executescript(f"""
            BEGIN IMMEDIATE;
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY,
                username TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS regions (
                name TEXT PRIMARY KEY
            );
            CREATE TABLE IF NOT EXISTS access_offices (
                office TEXT PRIMARY KEY, region TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS deleted_regions (name TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS deleted_offices (office TEXT PRIMARY KEY);
            INSERT OR IGNORE INTO regions(name) SELECT DISTINCT region FROM access_offices;
            CREATE TABLE IF NOT EXISTS dashboard_monthly_import (
                office TEXT NOT NULL REFERENCES access_offices(office),
                month TEXT NOT NULL,
                payload TEXT NOT NULL,
                PRIMARY KEY (office, month)
            );
            CREATE TABLE IF NOT EXISTS office_attendance (
                office TEXT NOT NULL REFERENCES access_offices(office) ON DELETE CASCADE,
                start_date TEXT NOT NULL,
                end_date TEXT NOT NULL,
                visitor_count INTEGER NOT NULL CHECK(visitor_count BETWEEN 0 AND 1000000000),
                CHECK(start_date <= end_date AND substr(start_date, 1, 7) = substr(end_date, 1, 7)),
                PRIMARY KEY (office, start_date, end_date)
            );
            CREATE TABLE IF NOT EXISTS access_grants (
                user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
                role INTEGER NOT NULL CHECK(role BETWEEN 0 AND 4),
                office TEXT REFERENCES access_offices(office), region TEXT
            );
            CREATE TABLE IF NOT EXISTS facility_offices (
                user_id INTEGER NOT NULL REFERENCES access_grants(user_id) ON DELETE CASCADE,
                office TEXT NOT NULL REFERENCES access_offices(office),
                PRIMARY KEY(user_id, office)
            );
            CREATE TABLE IF NOT EXISTS office_reference_traits (
                office TEXT PRIMARY KEY REFERENCES access_offices(office),
                territory TEXT,
                status TEXT
            );
            CREATE TABLE IF NOT EXISTS office_cards (
                office TEXT PRIMARY KEY REFERENCES access_offices(office),
                address TEXT NOT NULL,
                office_type TEXT NOT NULL,
                area_m2 REAL NOT NULL CHECK(area_m2 > 0),
                floors INTEGER NOT NULL CHECK(floors > 0),
                opening_hours TEXT NOT NULL,
                responsible TEXT NOT NULL,
                territory TEXT,
                status TEXT
            );
            CREATE TABLE IF NOT EXISTS office_photos (
                id INTEGER PRIMARY KEY,
                office TEXT NOT NULL REFERENCES office_cards(office) ON DELETE CASCADE,
                content BLOB NOT NULL
            );
            CREATE INDEX IF NOT EXISTS office_photos_office ON office_photos(office);
            CREATE TABLE IF NOT EXISTS office_plan_files (
                office TEXT NOT NULL REFERENCES access_offices(office) ON DELETE CASCADE,
                position INTEGER NOT NULL,
                mime TEXT NOT NULL CHECK(mime IN ('application/pdf','image/jpeg')),
                content BLOB NOT NULL,
                PRIMARY KEY (office, position)
            );
            {TASKS_SCHEMA};
            {TASKS_INDEX};
            CREATE TABLE IF NOT EXISTS meter_readings (
                id INTEGER PRIMARY KEY,
                office TEXT NOT NULL REFERENCES access_offices(office),
                meter_id TEXT NOT NULL,
                resource TEXT NOT NULL,
                kind TEXT NOT NULL CHECK(kind IN ('reading','consumption')),
                period_start TEXT NOT NULL DEFAULT '',
                measured_at TEXT NOT NULL,
                value TEXT NOT NULL,
                revision INTEGER NOT NULL CHECK(revision > 0),
                deleted INTEGER NOT NULL DEFAULT 0 CHECK(deleted IN (0, 1)),
                CHECK((kind = 'reading' AND period_start = '')
                      OR (kind = 'consumption' AND period_start < measured_at AND period_start <> '')),
                UNIQUE(office, meter_id, resource, kind, period_start, measured_at)
            );
            CREATE TABLE IF NOT EXISTS meter_reading_history (
                reading_id INTEGER NOT NULL REFERENCES meter_readings(id),
                revision INTEGER NOT NULL,
                actor_id INTEGER NOT NULL REFERENCES users(id),
                changed_at TEXT NOT NULL,
                action TEXT NOT NULL CHECK(action IN ('manual','import','rollback')),
                before_json TEXT,
                after_json TEXT NOT NULL,
                PRIMARY KEY(reading_id, revision)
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
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            # Existing sessions stored an absolute deadline eight hours after issue.
            conn.execute("UPDATE auth_sessions SET expires = expires - ?", (7 * 60 * 60,))
        if version < 2:
            conn.execute("""INSERT OR IGNORE INTO facility_offices(user_id, office)
                            SELECT user_id, office FROM access_grants WHERE role = 2 AND office IS NOT NULL""")
            conn.execute("UPDATE access_grants SET office = NULL WHERE role = 2")
        if version < 3:
            migrate_task_assignee(conn)
        if version < 4:
            columns = {column["name"] for column in conn.execute("PRAGMA table_info(meter_readings)")}
            if "deleted" not in columns:
                conn.execute("""ALTER TABLE meter_readings ADD COLUMN deleted INTEGER
                                NOT NULL DEFAULT 0 CHECK(deleted IN (0, 1))""")
        if version < 5:
            columns = {column["name"] for column in conn.execute("PRAGMA table_info(office_cards)")}
            if "territory" not in columns:
                conn.execute("ALTER TABLE office_cards ADD COLUMN territory TEXT")
            if "status" not in columns:
                conn.execute("ALTER TABLE office_cards ADD COLUMN status TEXT")
        if version < 6:
            conn.execute("""
                CREATE TABLE task_schedules (
                    task_id INTEGER PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
                    first_at TEXT NOT NULL,
                    interval INTEGER NOT NULL CHECK(interval BETWEEN 1 AND 9999),
                    unit TEXT CHECK(unit IN ('hours','days','weeks','months','years'))
                )
            """)
            conn.execute("""
                CREATE TABLE task_occurrence_completions (
                    task_id INTEGER NOT NULL REFERENCES task_schedules(task_id) ON DELETE CASCADE,
                    occurrence_at TEXT NOT NULL,
                    completed_by INTEGER NOT NULL REFERENCES users(id),
                    PRIMARY KEY (task_id, occurrence_at)
                )
            """)
        if version < 7:
            conn.execute("ALTER TABLE tasks ADD COLUMN title TEXT NOT NULL DEFAULT ''")
        if version < 9:
            if version == 8:
                conn.execute("ALTER TABLE office_tariffs RENAME TO office_tariffs_before_v9")
            conn.execute("""
                CREATE TABLE office_tariffs (
                    office TEXT NOT NULL REFERENCES access_offices(office) ON DELETE CASCADE,
                    month TEXT NOT NULL,
                    resource TEXT NOT NULL,
                    rate TEXT,
                    PRIMARY KEY (office, month, resource)
                )
            """)
            if version == 8:
                conn.execute("""INSERT INTO office_tariffs(office, month, resource, rate)
                                SELECT office, month, resource, rate FROM office_tariffs_before_v9""")
                conn.execute("DROP TABLE office_tariffs_before_v9")
            conn.execute("PRAGMA user_version = 9")
        if version < 10:
            conn.execute("ALTER TABLE tasks ADD COLUMN completed_at TEXT")
            conn.execute("ALTER TABLE task_occurrence_completions ADD COLUMN completed_at TEXT")
            conn.execute("""
                CREATE TABLE office_devices (
                    id INTEGER PRIMARY KEY,
                    office TEXT NOT NULL REFERENCES access_offices(office) ON DELETE CASCADE,
                    name TEXT NOT NULL,
                    inventory_number TEXT NOT NULL,
                    location TEXT NOT NULL,
                    parameters TEXT NOT NULL
                )
            """)
            conn.execute("CREATE INDEX office_devices_office ON office_devices(office)")
            conn.execute("""
                CREATE TABLE device_tasks (
                    task_id INTEGER PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
                    device_id INTEGER NOT NULL REFERENCES office_devices(id)
                )
            """)
            conn.execute("CREATE INDEX device_tasks_device ON device_tasks(device_id)")
            conn.execute("""
                CREATE TABLE office_reporting_start (
                    office TEXT PRIMARY KEY REFERENCES access_offices(office) ON DELETE CASCADE,
                    first_month TEXT NOT NULL
                )
            """)
            conn.execute("""
                INSERT INTO office_reporting_start
                SELECT office, date('now', '+3 hours', 'start of month') FROM access_offices
            """)
            conn.execute("""
                CREATE TRIGGER start_office_reporting AFTER INSERT ON access_offices
                BEGIN
                    INSERT INTO office_reporting_start
                    VALUES (NEW.office, date('now', '+3 hours', 'start of month'));
                END
            """)
            conn.execute("PRAGMA user_version = 10")
        if version < 11:
            conn.execute("""
                CREATE TABLE task_reminder_seen (
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    office TEXT NOT NULL REFERENCES access_offices(office) ON DELETE CASCADE,
                    reminder_key TEXT NOT NULL,
                    PRIMARY KEY (user_id, reminder_key)
                )
            """)
            conn.execute("CREATE INDEX task_reminder_seen_office ON task_reminder_seen(office)")
            conn.execute("PRAGMA user_version = 11")
        if version < 12:
            conn.execute("""
                CREATE TABLE custom_catalog (
                    id INTEGER PRIMARY KEY,
                    kind TEXT NOT NULL CHECK(kind IN ('office_type','equipment_type','work_type','resource','parameter')),
                    name TEXT NOT NULL,
                    name_key TEXT NOT NULL,
                    value_type TEXT CHECK(value_type IN ('text','number','date','boolean')),
                    unit TEXT NOT NULL DEFAULT '',
                    active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)),
                    CHECK((kind='resource' AND value_type IS 'number' AND unit <> '')
                          OR (kind='parameter' AND value_type IS NOT NULL AND unit='')
                          OR (kind IN ('office_type','equipment_type','work_type') AND value_type IS NULL AND unit='')),
                    UNIQUE(kind, name_key)
                )
            """)
            conn.execute("""
                CREATE TABLE office_custom_values (
                    office TEXT NOT NULL REFERENCES access_offices(office) ON DELETE CASCADE,
                    definition_id INTEGER NOT NULL REFERENCES custom_catalog(id),
                    month TEXT NOT NULL,
                    value TEXT NOT NULL,
                    PRIMARY KEY(office, definition_id, month)
                )
            """)
            conn.execute("ALTER TABLE office_cards ADD COLUMN catalog_type_id INTEGER REFERENCES custom_catalog(id)")
            conn.execute("ALTER TABLE office_devices ADD COLUMN catalog_type_id INTEGER REFERENCES custom_catalog(id)")
            conn.execute("ALTER TABLE tasks ADD COLUMN work_type_id INTEGER REFERENCES custom_catalog(id)")
            conn.execute("PRAGMA user_version = 12")


def migrate_task_assignee(conn: sqlite3.Connection) -> None:
    for column in conn.execute("PRAGMA table_info(tasks)"):
        if column["name"] == "assignee" and not column["notnull"]:
            return

    conn.execute("ALTER TABLE tasks RENAME TO tasks_before_v3")
    conn.execute(TASKS_SCHEMA)
    conn.execute("""INSERT INTO tasks(id, office, description, assignee, created_by, completed_by)
                    SELECT id, office, description, assignee, created_by, completed_by
                    FROM tasks_before_v3""")
    conn.execute("DROP TABLE tasks_before_v3")
    conn.execute(TASKS_INDEX)


def import_office_catalog(conn: sqlite3.Connection, path: Path) -> None:
    if not path.is_file():
        return
    offices: dict[str, str] = {}
    traits: dict[str, tuple[str, str | None, str | None]] = {}
    with path.open(encoding="utf-8-sig", newline="") as source:
        rows = csv.DictReader(source)
        if not {"id", "Регион"}.issubset(rows.fieldnames or ()):
            raise ValueError("Для справочника отделений нужны колонки id и Регион.")
        for row in rows:
            office = (row["id"] or "").strip()
            region = (row["Регион"] or "").strip()
            if office and region:
                if office in offices and offices[office] != region:
                    raise ValueError(f"У отделения {office} указано несколько регионов.")
                offices[office] = region
                date_text = (row.get("Дата замера") or "").strip()
                territory = (row.get("Городское или сельское") or "").strip().casefold() or None
                status = (row.get("Открытые и закрытые") or "").strip().casefold() or None
                if (territory or status) and (office not in traits or date_text >= traits[office][0]):
                    traits[office] = (date_text, territory, status)

    with conn:
        conn.executemany(
            """INSERT OR IGNORE INTO regions(name) SELECT :name
               WHERE NOT EXISTS (SELECT 1 FROM deleted_regions WHERE name=:name)""",
            ({"name": region} for region in set(offices.values())),
        )
        conn.executemany(
            """INSERT OR IGNORE INTO access_offices(office, region) SELECT :office, :region
               WHERE NOT EXISTS (SELECT 1 FROM deleted_offices WHERE office=:office)
                 AND NOT EXISTS (SELECT 1 FROM deleted_regions WHERE name=:region)""",
            ({"office": office, "region": region} for office, region in offices.items()),
        )
        conn.executemany(
            """INSERT INTO office_reference_traits(office, territory, status) SELECT :office, :territory, :status
               WHERE EXISTS (SELECT 1 FROM access_offices WHERE office=:office)
               ON CONFLICT(office) DO UPDATE SET territory=excluded.territory, status=excluded.status""",
            ({"office": office, "territory": territory, "status": status}
             for office, (_, territory, status) in traits.items()),
        )


def get_user_by_username(conn: sqlite3.Connection, username: str) -> User | None:
    raise NotImplementedError


def update_user(conn: sqlite3.Connection, user: User) -> None:
    raise NotImplementedError


def list_offices(
    conn: sqlite3.Connection,
    city: str | None = None,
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
