import sqlite3
import sys
import unittest
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from analytics.analytics_data import active_meter_rows, office_catalog, parse_monthly_csv, real_data_rows, scoped_office_ids
from database import init_db


class AnalyticsDataTests(unittest.TestCase):
    def test_existing_tariffs_are_preserved_by_migration(self):
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            init_db(conn)
            conn.execute("ALTER TABLE office_cards DROP COLUMN catalog_type_id")
            conn.execute("ALTER TABLE tasks DROP COLUMN work_type_id")
            conn.execute("DROP TABLE office_custom_values")
            conn.execute("DROP TABLE office_tariffs")
            conn.execute("""CREATE TABLE office_tariffs (
                office TEXT NOT NULL REFERENCES access_offices(office) ON DELETE CASCADE,
                month TEXT NOT NULL, resource TEXT NOT NULL, rate TEXT NOT NULL,
                PRIMARY KEY (office, month, resource)
            )""")
            conn.execute("INSERT INTO access_offices VALUES ('A', 'north')")
            conn.execute("INSERT INTO office_tariffs VALUES ('A', '2026-01-01', 'gas', '9.25')")
            conn.execute("DROP TABLE task_reminder_seen")
            conn.execute("DROP TRIGGER start_office_reporting")
            conn.execute("DROP TABLE office_reporting_start")
            conn.execute("DROP TABLE device_tasks")
            conn.execute("DROP TABLE office_devices")
            conn.execute("DROP TABLE custom_catalog")
            conn.execute("ALTER TABLE tasks DROP COLUMN completed_at")
            conn.execute("ALTER TABLE task_occurrence_completions DROP COLUMN completed_at")
            conn.execute("PRAGMA user_version = 8")
            conn.commit()
            init_db(conn)
            self.assertEqual(conn.execute("SELECT rate FROM office_tariffs").fetchone()["rate"], "9.25")
            conn.execute("INSERT INTO office_tariffs VALUES ('A', '2026-02-01', 'gas', NULL)")
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 12)

    def test_original_csv_format(self):
        sample = (
            "id,Дата замера,Регион,Кол-во газа,Стоимость газа в регионе,Площадь участка\n"
            "OFF-1,2024-01-31,Москва,1.5,7.0,150\n"
        ).encode()
        offices, rows = parse_monthly_csv(sample)
        self.assertEqual(offices, {"OFF-1": "Москва"})
        self.assertEqual(rows["OFF-1", "2024-01-01"]["Кол-во газа"], 1.5)
        self.assertEqual(rows["OFF-1", "2024-01-01"]["Стоимость газа в регионе"], 7)
        with self.assertRaisesRegex(ValueError, "Повторяются"):
            parse_monthly_csv(sample + sample.splitlines()[1] + b"\n")

    def test_meter_intervals_and_authorized_scope(self):
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            init_db(conn)
            conn.executemany("INSERT INTO access_offices VALUES (?,?)", [("A", "north"), ("B", "south")])
            conn.execute("""INSERT INTO dashboard_monthly_import VALUES
                ('A','2024-01-01','{"Кол-во газа": 1000, "Стоимость газа в регионе": 7}')""")
            conn.executemany(
                """INSERT INTO meter_readings(office,meter_id,resource,kind,period_start,measured_at,value,revision,deleted)
                   VALUES (?,?,'gas',?,?,?,?,1,?)""",
                [
                    ("A","M","reading","","2024-01-01T00:00:00Z","100",0),
                    ("A","M","reading","","2024-02-01T00:00:00Z","131",0),
                    ("A","M","consumption","2024-01-01T00:00:00Z","2024-01-11T00:00:00Z","25",0),
                    ("A","M","consumption","2024-02-01T00:00:00Z","2024-03-01T00:00:00Z","40",1),
                    ("A","M","reading","","2024-02-28T00:00:00Z","1",0),
                    ("B","M","consumption","2024-01-01T00:00:00Z","2024-01-11T00:00:00Z","88",0),
                    ("A","M2","consumption","2024-01-31T00:00:00Z","2024-02-02T00:00:00Z","10",0),
                    ("A","M3","consumption","1112-12-15T15:15:15Z","1441-12-15T14:14:14Z","21",0),
                ],
            )
            catalog = office_catalog(conn)
            self.assertEqual(scoped_office_ids(catalog, ("region", "north"), "B"), set())
            allowed = scoped_office_ids(catalog, ("region", "north"), None)
            result = real_data_rows(conn, allowed, active_meter_rows(conn, allowed))
            by_date = {row["Дата замера"]: row for row in result}
            self.assertEqual(set(by_date), {"2024-01-01", "2024-02-01"})
            self.assertEqual({row["id"] for row in result}, {"A"})
            self.assertAlmostEqual(by_date["2024-01-01"]["Кол-во газа"], 51)
            self.assertEqual(by_date["2024-01-01"]["Стоимость газа в регионе"], 7)
            self.assertAlmostEqual(by_date["2024-02-01"]["Кол-во газа"], 5)
            self.assertIsNone(by_date["2024-02-01"]["Стоимость газа в регионе"])
