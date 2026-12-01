import csv
import re
import sys
import unittest
from io import BytesIO, StringIO

from PIL import Image
from openpyxl import load_workbook
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from accounts.access import COOKIE, dashboard_scope, session_identity
from analytics.analytics_data import active_meter_rows, parse_monthly_csv, real_data_rows
from app import create_app
from database import connect


class AuthorizationTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "auth.db"
        self.app = create_app({"TESTING": True, "DATABASE": self.path, "OFFICE_CATALOG": None})
        self.clients = {}
        self.tokens = {}
        self.ids = {}
        for name in ("admin", "regional", "manager", "employee", "facilities", "other"):
            client = self.app.test_client()
            form = client.get("/register").data
            token = re.search(rb'name="csrf" value="([^"]+)"', form)[1].decode()
            data = {"username": name, "password": "ExamplePassword1!", "csrf": token}
            self.assertEqual(client.post("/register", data=data).status_code, 303)
            self.assertEqual(client.post("/login", data=data).status_code, 303)
            with closing(connect(self.path)) as conn:
                user = session_identity(conn, client.get_cookie(COOKIE).value)
            self.clients[name] = client
            self.tokens[name] = user["csrf"]
            self.ids[name] = user["user_id"]
        result = self.app.test_cli_runner().invoke(args=["bootstrap-admin", "admin"])
        self.assertEqual(result.exit_code, 0, result.output)
        for office, region in [("OFF-0001", "north"), ("002", "north"), ("003", "south")]:
            self.assertEqual(self.post("admin", "/access/offices", office=office, region=region), 303)
        self.assertEqual(self.grant("admin", "regional", 3, region="north"), 303)
        self.assertEqual(self.grant("regional", "manager", 1, office="OFF-0001"), 303)
        self.assertEqual(self.grant("manager", "employee", 0, office="OFF-0001"), 303)
        self.assertEqual(self.grant("manager", "facilities", 2, office="OFF-0001"), 303)

    def post(self, actor, path, **fields):
        return self.clients[actor].post(path, data={"csrf": self.tokens[actor], **fields}).status_code

    def grant(self, actor, target, role, **scope):
        return self.post(actor, "/access", username=target, role=role, **scope)

    def test_employee_cabinet_ignores_office_filters(self):
        for url in ("/", "/?office=003&region=south&status=unknown"):
            response = self.clients["employee"].get(url)
            self.assertEqual(response.status_code, 200)
            self.assertIn(b'href="/offices/OFF-0001"', response.data)
            self.assertNotIn(b'class="filter-grid"', response.data)
            self.assertNotIn(b'href="/offices/003"', response.data)
        self.assertIn(b'class="filter-grid"', self.clients["regional"].get("/").data)

    def test_login_after_reopening_with_or_without_session_cookie(self):
        active_client = self.clients["employee"]
        self.assertEqual(active_client.get("/login", follow_redirects=True).status_code, 200)

        fresh_client = self.app.test_client()
        form = fresh_client.get("/login")
        csrf = re.search(rb'name="csrf" value="([^"]+)"', form.data)[1].decode()
        data = {"username": "employee", "password": "ExamplePassword1!", "csrf": csrf}
        self.assertEqual(fresh_client.post("/login", data=data).status_code, 303)

    def test_stale_login_form_can_be_resubmitted_with_a_fresh_token(self):
        original_form = self.app.test_client().get("/login")
        old_csrf = re.search(rb'name="csrf" value="([^"]+)"', original_form.data)[1].decode()
        reopened_client = self.app.test_client()
        data = {"username": "employee", "password": "ExamplePassword1!", "csrf": old_csrf}

        response = reopened_client.post("/login", data=data)
        self.assertEqual(response.status_code, 403)
        self.assertIn("Форма входа устарела", response.get_data(as_text=True))
        new_csrf = re.search(rb'name="csrf" value="([^"]+)"', response.data)[1].decode()
        self.assertNotEqual(old_csrf, new_csrf)
        self.assertEqual(reopened_client.post("/login", data={**data, "csrf": new_csrf}).status_code, 303)

    def test_monthly_import_parses_before_acquiring_write_lock(self):
        def parse_without_write_lock(content):
            with closing(connect(self.path)) as writer:
                writer.execute("PRAGMA busy_timeout = 0")
                writer.execute("BEGIN IMMEDIATE")
                writer.rollback()
            return parse_monthly_csv(content)

        sample = (
            "id;Дата замера;Регион;Кол-во газа\nOFF-0001;2026-02-28;north;10\n"
        ).encode()
        with patch("analytics.analytics_import.parse_monthly_csv", side_effect=parse_without_write_lock):
            response = self.post("admin", "/dashboard/import", file=(BytesIO(sample), "monthly.csv"))
        self.assertEqual(response, 200)

    def test_busy_database_returns_retry_message(self):
        def connect_with_short_timeout(path):
            conn = connect(path)
            conn.execute("PRAGMA busy_timeout = 1")
            return conn

        guest = self.app.test_client()
        with closing(connect(self.path)) as writer, patch("accounts.auth.connect", connect_with_short_timeout):
            writer.execute("BEGIN IMMEDIATE")
            response = guest.get("/login")
            writer.rollback()
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.headers["Retry-After"], "3")
        self.assertIn("База данных занята", response.get_data(as_text=True))
        self.assertEqual(guest.get("/login").status_code, 200)

    def test_reopening_a_task_requires_permission_and_the_current_completion(self):
        office = "/offices/OFF-0001"
        employee = self.clients["employee"]
        self.assertEqual(self.post(
            "manager", office + "/journal", title="Проверить показания", description="Сверить журнал",
            first_at="2026-12-01T18:00",
        ), 303)
        with closing(connect(self.path)) as conn:
            task_id = conn.execute("SELECT id FROM tasks WHERE title='Проверить показания'").fetchone()[0]
        task_url = f"{office}/journal/{task_id}"
        with patch("tasks.reminders.now", return_value=datetime(2026, 12, 1, 12)):
            self.assertEqual(self.post("employee", task_url + "/complete"), 303)
            history = employee.get("/inbox?view=completed").get_data(as_text=True)
            version = re.search(r'name="expected_completed_at" value="([^"]+)"', history)[1]
            self.assertIn("Отменить выполнение", history)
            self.assertEqual(self.post(
                "facilities", task_url + "/reopen", expected_completed_at=version,
            ), 403)
            response = employee.post(task_url + "/reopen", data={
                "csrf": self.tokens["employee"], "expected_completed_at": version, "return_to": "completed",
            })
            self.assertEqual(response.status_code, 303)
            self.assertEqual(response.headers["Location"], "/inbox?view=completed")
            self.assertNotIn("Проверить показания", employee.get("/inbox?view=completed").get_data(as_text=True))
            self.assertIn("Проверить показания", employee.get("/inbox").get_data(as_text=True))
            self.assertEqual(self.post("employee", task_url + "/complete"), 303)
            self.assertEqual(self.post(
                "manager", task_url + "/reopen", expected_completed_at=version,
            ), 409)
            self.assertIn("Проверить показания", employee.get("/inbox?view=completed").get_data(as_text=True))

    def test_reminder_badge_only_clears_the_current_items_seen_by_that_user(self):
        office = "/offices/OFF-0001"
        status_url = "/inbox/notifications"
        manager = self.clients["manager"]
        employee = self.clients["employee"]
        with patch("tasks.reminders.now", return_value=datetime(2026, 12, 1, 12)):
            self.assertEqual(self.post(
                "manager", office + "/journal", description="Первая задача", first_at="2026-12-01T18:00",
            ), 303)
            self.assertEqual(manager.get(status_url).json, {"unread": True})
            self.assertIn('aria-label="Мои задачи, есть новые уведомления"', manager.get("/").get_data(as_text=True))
            completed = manager.get("/inbox?view=completed").get_data(as_text=True)
            self.assertNotIn("data-reminder-key", completed)
            current = manager.get("/inbox").get_data(as_text=True)
            first_key, = re.findall(r'data-reminder-key="([^"]+)"', current)
            self.assertEqual(manager.get(status_url).json, {"unread": True})
            self.assertEqual(manager.post(status_url, data={"key": first_key}).status_code, 403)

            self.assertEqual(self.post(
                "manager", office + "/journal", description="Вторая задача", first_at="2026-12-02T18:00",
            ), 303)
            self.assertEqual(manager.post(status_url, data={
                "csrf": self.tokens["manager"], "key": first_key,
            }).json, {"unread": True})
            current = manager.get("/inbox").get_data(as_text=True)
            keys = re.findall(r'data-reminder-key="([^"]+)"', current)
            self.assertEqual(len(keys), 2)
            self.assertEqual(manager.post(status_url, data={
                "csrf": self.tokens["manager"], "key": keys,
            }).json, {"unread": False})
            self.assertEqual(employee.get(status_url).json, {"unread": True})
            self.assertNotIn('aria-label="Мои задачи, есть новые уведомления"', manager.get("/").get_data(as_text=True))
            self.assertIn("Первая задача", manager.get("/inbox").get_data(as_text=True))

    def test_device_work_uses_the_shared_calendar_and_completion(self):
        office = "/offices/OFF-0001"
        devices = office + "/devices"
        manager = self.clients["manager"]
        response = manager.post(devices, data={
            "csrf": self.tokens["manager"], "name": "Счётчик Э-042",
            "inventory_number": "Э-042", "location": "Щитовая",
            "parameters": "Модель: Меркурий 230\nМощность: 2 кВт",
        })
        self.assertEqual(response.status_code, 303)
        device_url = response.headers["Location"]
        self.assertIn('placeholder="С учётной наклейки', manager.get(devices).get_data(as_text=True))
        self.assertIn("Мощность", manager.get(device_url).get_data(as_text=True))
        self.assertEqual(self.clients["other"].get(device_url).status_code, 403)
        self.assertEqual(self.post("employee", devices, name="Чужой прибор"), 403)
        self.assertEqual(self.post(
            "manager", device_url + "/work", title="Осмотреть счётчик",
            first_at="2026-12-28T10:00", unit="months",
        ), 303)
        with closing(connect(self.path)) as conn:
            task_id = conn.execute("SELECT task_id FROM device_tasks").fetchone()[0]
        complete_url = f"{office}/journal/{task_id}/complete"
        self.assertIn("Осмотреть счётчик", manager.get(
            office + "/calendar?date=2026-12-28",
        ).get_data(as_text=True))
        self.assertEqual(self.post("employee", complete_url, occurrence_at="2026-12-28T10:00"), 400)
        self.assertEqual(self.post("regional", complete_url, occurrence_at="2026-12-28T10:00"), 403)
        with patch("tasks.reminders.now", return_value=datetime(2026, 12, 29, 12)):
            facilities = self.clients["facilities"]
            for client in (manager, facilities):
                self.assertIn("Осмотреть счётчик", client.get("/inbox").get_data(as_text=True))
            self.assertNotIn("Осмотреть счётчик", self.clients["employee"].get("/inbox").get_data(as_text=True))
            response = facilities.post(complete_url, data={
                "csrf": self.tokens["facilities"], "occurrence_at": "2026-12-28T10:00",
                "return_to": "inbox",
            })
            self.assertEqual(response.status_code, 303)
            self.assertEqual(response.headers["Location"], "/inbox")
            for client in (manager, facilities):
                self.assertNotIn("Осмотреть счётчик", client.get("/inbox").get_data(as_text=True))
                completed = client.get("/inbox?view=completed").get_data(as_text=True)
                self.assertIn("Осмотреть счётчик", completed)
                self.assertIn("Выполнил: facilities", completed)
                self.assertIn("28.12.2026 10:00", completed)
                self.assertNotIn("28.01.2027", completed)
            self.assertNotIn("Осмотреть счётчик", self.clients["employee"].get(
                "/inbox?view=completed",
            ).get_data(as_text=True))
        journal = manager.get(office + "/journal?date=2026-12-28").get_data(as_text=True)
        self.assertIn("facilities", journal)
        with closing(connect(self.path)) as conn:
            self.assertIsNotNone(conn.execute(
                "SELECT completed_at FROM task_occurrence_completions WHERE task_id=?", (task_id,),
            ).fetchone()[0])
        self.assertIn("Осмотреть счётчик", manager.get(
            office + "/calendar?date=2027-01-28",
        ).get_data(as_text=True))
        with closing(connect(self.path)) as conn:
            completed_at = conn.execute(
                "SELECT completed_at FROM task_occurrence_completions WHERE task_id=?", (task_id,),
            ).fetchone()[0]
        self.assertEqual(self.post("facilities", complete_url, occurrence_at="2027-01-28T10:00"), 303)
        reopen_url = f"{office}/journal/{task_id}/reopen"
        self.assertIn("Отменить выполнение", journal)
        self.assertEqual(self.post("manager", reopen_url, occurrence_at="2026-12-28T10:00",
                                   expected_completed_at=completed_at), 303)
        with closing(connect(self.path)) as conn:
            remaining = conn.execute(
                "SELECT occurrence_at FROM task_occurrence_completions WHERE task_id=?", (task_id,),
            ).fetchall()
            self.assertEqual([row["occurrence_at"] for row in remaining], ["2027-01-28T10:00"])
        self.assertEqual(self.post("admin", office + "/delete", confirm="yes"), 303)

    def test_device_journal_shows_next_pending_and_three_latest_completions(self):
        office = "/offices/OFF-0001"
        manager = self.clients["manager"]
        facilities = self.clients["facilities"]
        created = manager.post(office + "/devices", data={
            "csrf": self.tokens["manager"], "name": "Фильтр",
        })
        self.assertEqual(created.status_code, 303)
        device_url = created.headers["Location"]
        self.assertEqual(self.post(
            "manager", device_url + "/work", title="Заменить фильтр",
            first_at="11.09.2026 08:46", unit="weeks",
        ), 303)
        with closing(connect(self.path)) as conn:
            task_id = conn.execute("SELECT task_id FROM device_tasks").fetchone()[0]
        task_url = f"{office}/journal/{task_id}"
        journal_url = office + "/journal?date=2026-12-01"
        first = datetime(2026, 9, 11, 8, 46)
        dates = [(first + timedelta(weeks=week)).isoformat(timespec="minutes") for week in range(8)]
        checkbox = r'type="checkbox" name="occurrence_at" value="([^"]+)"'

        def journal():
            return facilities.get(journal_url).get_data(as_text=True)

        def complete(index):
            self.assertEqual(self.post(
                "facilities", task_url + "/complete?date=2026-12-01", occurrence_at=dates[index],
            ), 303)

        self.assertEqual(re.findall(checkbox, journal()), dates[:1])
        complete(1)
        self.assertEqual(re.findall(checkbox, journal()), dates[:1])
        for index in (0, 2, 3, 4, 5, 6):
            complete(index)
        page = journal()
        self.assertEqual(re.findall(checkbox, page), dates[7:])
        self.assertEqual(page.count('checked disabled aria-label="Выполнено'), 3)
        self.assertIn("до 3 последних отметок", page)
        self.assertNotIn(f'<time datetime="{dates[0]}">', page)
        self.assertIn(task_url + "/history", page)

        history = facilities.get(task_url + "/history").get_data(as_text=True)
        for occurrence in dates[:7]:
            self.assertIn(f'<time datetime="{occurrence}+03:00">', history)
        self.assertNotIn(f'<time datetime="{dates[7]}+03:00">', history)
        self.assertEqual(self.clients["other"].get(task_url + "/history").status_code, 403)

    def test_device_weekly_backlog_confirmation_and_deletion(self):
        office = "/offices/OFF-0001"
        manager = self.clients["manager"]
        employee = self.clients["employee"]
        created = manager.post(office + "/devices", data={
            "csrf": self.tokens["manager"], "name": "Фильтр",
        })
        self.assertEqual(created.status_code, 303)
        device_url = created.headers["Location"]
        card = manager.get(device_url).get_data(as_text=True)
        self.assertIn('data-date-mask="minutes" maxlength="16"', card)

        work = {"title": "Заменить фильтр", "unit": "weeks"}
        self.assertEqual(self.post("manager", device_url + "/work", **work, first_at="11.09.200167 08:46"), 400)
        self.assertEqual(self.post("manager", device_url + "/work", **work, first_at="06.11.2026 08:46"), 303)
        with closing(connect(self.path)) as conn:
            task_id = conn.execute("SELECT task_id FROM device_tasks").fetchone()[0]
        task_url = f"{office}/journal/{task_id}"
        with patch("catalog.devices.now", return_value=datetime(2026, 12, 1, 12)):
            card = manager.get(device_url).get_data(as_text=True)
            self.assertIn("date=2026-12-04", card)
            self.assertIn("view=month", card)
        journal = employee.get(office + "/journal?view=month&date=2026-11-06").get_data(as_text=True)
        self.assertIn(f'id="task-{task_id}"', journal)
        self.assertIn('name="confirm_other"', journal)

        with patch("tasks.reminders.now", return_value=datetime(2026, 12, 1, 12)):
            inbox = manager.get("/inbox").get_data(as_text=True)
            for day in ("06", "13", "20", "27"):
                self.assertIn(f"{day}.11.2026 08:46", inbox)
            self.assertIn("04.12.2026 08:46", inbox)
            self.assertIn('name="confirm_other"', inbox)
            first = "2026-11-06T08:46"
            self.assertEqual(self.post("employee", task_url + "/complete", occurrence_at=first), 400)
            self.assertEqual(self.post("employee", task_url + "/complete", occurrence_at=first, confirm_other="yes"), 303)
            inbox = manager.get("/inbox").get_data(as_text=True)
            self.assertNotIn("06.11.2026 08:46", inbox)
            self.assertIn("13.11.2026 08:46", inbox)
            history = employee.get("/inbox?view=completed").get_data(as_text=True)
            self.assertIn("Заменить фильтр", history)
            self.assertIn("Выполнил: employee", history)

        delete_url = device_url + "/delete"
        self.assertEqual(employee.get(delete_url).status_code, 403)
        self.assertEqual(manager.get(delete_url).status_code, 200)
        self.assertEqual(self.post("manager", delete_url), 400)
        self.assertEqual(manager.get(device_url).status_code, 200)
        self.assertEqual(self.post("manager", delete_url, confirm="yes"), 303)
        self.assertEqual(manager.get(device_url).status_code, 404)
        with closing(connect(self.path)) as conn:
            self.assertIsNone(conn.execute("SELECT id FROM tasks WHERE id=?", (task_id,)).fetchone())
            self.assertIsNone(conn.execute(
                "SELECT task_id FROM task_occurrence_completions WHERE task_id=?", (task_id,),
            ).fetchone())

    def test_personal_and_monthly_reminders_follow_assignments_and_actual_records(self):
        office = "/offices/OFF-0001"
        with closing(connect(self.path)) as conn, conn:
            conn.execute("UPDATE office_reporting_start SET first_month='2026-12-01'")
        self.assertEqual(self.post(
            "manager", office + "/journal", title="Личная задача", description="Описание",
            assignee=str(self.ids["employee"]), first_at="2026-12-29T18:00",
        ), 303)
        employee = self.clients["employee"]
        with patch("tasks.reminders.now", return_value=datetime(2026, 12, 29, 12)):
            page = employee.get("/inbox").get_data(as_text=True)
            for text in ("Личная задача", "Сдать показания счётчиков", "Внести посещаемость"):
                self.assertIn(text, page)
            self.assertNotIn("Личная задача", self.clients["facilities"].get("/inbox").get_data(as_text=True))
            self.assertNotIn("Внести посещаемость", self.clients["other"].get("/inbox").get_data(as_text=True))
            self.assertNotIn("Личная задача", employee.get("/inbox?view=completed").get_data(as_text=True))
            with closing(connect(self.path)) as conn:
                task_id = conn.execute("SELECT id FROM tasks WHERE title='Личная задача'").fetchone()[0]
            self.assertEqual(self.post("employee", f"{office}/journal/{task_id}/complete"), 303)
            self.assertEqual(self.post(
                "employee", office + "/usage", resource="gas", kind="reading",
                value="123.45", measured_at="28.12.2026 10:00:00",
            ), 303)
            self.assertEqual(self.post(
                "employee", office + "/attendance", start_date="2026-12-01",
                end_date="2026-12-20", visitor_count=0,
            ), 303)
            page = employee.get("/inbox").get_data(as_text=True)
            self.assertNotIn("Сдать показания счётчиков", page)
            self.assertIn("Внести посещаемость", page)
            self.assertEqual(self.post(
                "employee", office + "/attendance", start_date="2026-12-21",
                end_date="2026-12-31", visitor_count=0,
            ), 303)
            self.assertNotIn("Внести посещаемость", employee.get("/inbox").get_data(as_text=True))
            completed = employee.get("/inbox?view=completed").get_data(as_text=True)
            for text in ("Личная задача", "Показания счётчиков", "Посещаемость", "Данные внесены"):
                self.assertIn(text, completed)

    def test_monthly_example_and_inline_form_errors(self):
        admin = self.clients["admin"]
        cabinet = admin.get("/").get_data(as_text=True)
        self.assertIn("Скачать пример CSV", cabinet)
        sample_url = "/static/monthly-data-example.csv"
        self.assertIn(sample_url, cabinet)
        with admin.get(sample_url) as sample:
            self.assertEqual(sample.status_code, 200)
            self.assertEqual(self.post("admin", "/dashboard/import",
                                       file=(BytesIO(sample.data), "example.csv")), 200)

        invalid_csv = "id;Дата замера;Регион;Кол-во газа\nOFF-0101;31.02.2026;Пример региона;2\n".encode()
        response = admin.post("/dashboard/import", data={
            "csrf": self.tokens["admin"], "file": (BytesIO(invalid_csv), "invalid.csv"),
        })
        page = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 400)
        self.assertIn("Строка 2. Укажите дату замера", page)
        self.assertIn("Скачать пример CSV", page)

        response = admin.post("/access/offices", data={
            "csrf": self.tokens["admin"], "office": "Отделение 1", "region": "north",
        })
        page = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 400)
        self.assertIn("Проверьте ID отделения", page)
        self.assertIn('value="Отделение 1"', page)

        employee = self.clients["employee"]
        response = employee.post("/offices/OFF-0001/usage", data={
            "csrf": self.tokens["employee"], "resource": "gas", "kind": "consumption",
            "value": "123.45", "measured_at": "31.02.2026 10:00:00",
        })
        page = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 400)
        self.assertIn("Накопительное показание", page)
        self.assertIn('value="123.45"', page)

    def test_office_attendance_requires_full_month_and_preserves_zero(self):
        office = "OFF-0001"
        url = f"/offices/{office}/attendance"
        employee = self.clients["employee"]
        regional = self.clients["regional"]
        sample = (
            "id;Дата замера;Регион;Кол-во газа;Стоимость газа в регионе;Кол-во посетителей\n"
            "OFF-0001;2026-02-28;north;10;5;50\n"
        ).encode()
        self.assertEqual(self.post("admin", "/dashboard/import", file=(BytesIO(sample), "monthly.csv")), 200)

        def visitor_total():
            with closing(connect(self.path)) as conn:
                return real_data_rows(conn, {office}, [])[0]["Кол-во посетителей"]

        first = {"start_date": "2026-02-01", "end_date": "2026-02-14", "visitor_count": "0"}
        last = {"start_date": "2026-02-15", "end_date": "2026-02-28", "visitor_count": "0"}
        self.assertEqual(regional.get(url).status_code, 200)
        self.assertEqual(self.post("regional", url, **first), 403)
        self.assertEqual(employee.get("/offices/002/attendance").status_code, 403)
        self.assertEqual(self.post("employee", url, **{**first, "end_date": "2026-03-01"}), 400)
        self.assertEqual(self.post("employee", url, **first), 303)
        self.assertEqual(visitor_total(), 50)
        self.assertEqual(self.post("employee", url, **{**last, "start_date": "2026-02-14"}), 409)
        self.assertEqual(self.post("employee", url, **last), 303)
        self.assertEqual(visitor_total(), 0)
        self.assertEqual(self.post("employee", url, **{**last, "visitor_count": "12"}), 303)
        self.assertEqual(visitor_total(), 12)
        self.assertIn("15.02.2026", employee.get(url).get_data(as_text=True))

    def test_configurable_catalog_and_monthly_office_data(self):
        admin = self.clients["admin"]
        employee = self.clients["employee"]
        regional = self.clients["regional"]
        office = "/offices/OFF-0001"
        data_url = office + "/custom-data"
        self.assertEqual(employee.get("/catalog").status_code, 403)

        def add(kind, name, **fields):
            self.assertEqual(self.post("admin", "/catalog", action="add", kind=kind, name=name, **fields), 303)
            with closing(connect(self.path)) as conn:
                return conn.execute("SELECT id FROM custom_catalog WHERE kind=? AND name=?", (kind, name)).fetchone()[0]

        resource = add("resource", "Нефть", unit="л")
        count = add("parameter", "Мухи", value_type="number")
        text = add("parameter", "Комментарий", value_type="text")
        day = add("parameter", "Дата осмотра", value_type="date")
        flag = add("parameter", "Осмотр выполнен", value_type="boolean")
        office_type = add("office_type", "Склад")
        equipment = add("equipment_type", "Фильтр")
        work_type = add("work_type", "Замена")
        self.assertEqual(self.post(
            "admin", "/catalog", action="add", kind="resource", name="НЕФТЬ", unit="л",
        ), 409)
        self.assertIn("Пользовательские параметры", admin.get("/catalog").get_data(as_text=True))

        month = "2026-11"
        page_url = data_url + "?month=" + month
        self.assertIn("Не заполнено", employee.get(page_url).get_data(as_text=True))
        self.assertEqual(employee.get("/offices/002/custom-data").status_code, 403)
        self.assertEqual(self.post("regional", data_url, month=month, definition_id=resource, value="3"), 403)
        self.assertEqual(self.post("employee", data_url, month=month, definition_id=resource, value="-1"), 400)
        self.assertEqual(self.post("employee", data_url, month=month, definition_id=day, value="31.11.2026"), 400)
        values = {resource: "2,50", count: "0", text: "Без замечаний", day: "29.11.2026", flag: "no"}
        for definition_id, value in values.items():
            self.assertEqual(self.post("employee", data_url, month=month, definition_id=definition_id, value=value), 303)
        self.assertEqual(self.post("employee", data_url, month="12.2026", definition_id=count, **{
            f"value_{count}": "5", f"value_{resource}": "999",
        }), 303)
        self.assertEqual(self.post(
            "employee", data_url, month=month, definition_id=text, **{f"value_{text}": "=1+1"},
        ), 303)
        self.assertEqual(self.post("admin", "/catalog", action="archive", entry_id=resource), 303)
        export_url = data_url + "/export/"
        response = regional.get(export_url + "csv")
        self.assertEqual(response.status_code, 200)
        exported = list(csv.DictReader(StringIO(response.data.decode("utf-8-sig"))))
        self.assertEqual({row["Месяц"] for row in exported}, {month, "2026-12"})
        self.assertIn(("Нефть", "2.50"), [(row["Показатель"], row["Значение"]) for row in exported])
        self.assertIn(("Мухи", "5"), [(row["Показатель"], row["Значение"]) for row in exported])
        self.assertIn(("Мухи", "0"), [(row["Показатель"], row["Значение"]) for row in exported])
        self.assertIn(("Комментарий", "'=1+1"), [(row["Показатель"], row["Значение"]) for row in exported])
        xlsx = regional.get(export_url + "xlsx")
        self.assertEqual(xlsx.status_code, 200)
        workbook = load_workbook(BytesIO(xlsx.data))
        try:
            sheet = workbook["Дополнительные данные"]
            data = list(sheet.iter_rows(min_row=2))
            self.assertEqual({row[1].value for row in data}, {month, "2026-12"})
            notes = next(row[-1] for row in data if row[3].value == "Комментарий")
            self.assertEqual((notes.value, notes.data_type), ("=1+1", "s"))
        finally:
            workbook.close()
        self.assertEqual(employee.get(export_url + "csv").data, response.data)
        self.assertEqual(self.clients["other"].get(export_url + "csv").status_code, 403)
        self.assertEqual(self.post("employee", data_url, month=month, definition_id=resource, value="8"), 409)
        historical_page = regional.get(page_url).get_data(as_text=True)
        for value in ("Нефть", "2.50", "=1+1", "29.11.2026", "Нет", "Показатель в архиве"):
            self.assertIn(value, historical_page)
        self.assertNotIn('name="definition_id"', historical_page)
        self.assertNotIn("Нефть", employee.get(data_url + "?month=2026-12").get_data(as_text=True))
        with closing(connect(self.path)) as conn:
            self.assertEqual(conn.execute(
                "SELECT value FROM office_custom_values WHERE definition_id=? AND month=?", (count, month),
            ).fetchone()[0], "0")

        self.assertEqual(self.post(
            "manager", office, address="Тестовая 1", area_m2="42", floors="1", opening_hours="9–18",
            catalog_type_id=office_type,
        ), 303)
        self.assertIn("Склад", employee.get(office).get_data(as_text=True))
        self.assertEqual(self.post("manager", office + "/devices", name="Ф-7", catalog_type_id=work_type), 400)
        device = self.clients["manager"].post(office + "/devices", data={
            "csrf": self.tokens["manager"], "name": "Ф-7", "catalog_type_id": equipment,
        })
        self.assertEqual(device.status_code, 303)
        self.assertIn("Фильтр", employee.get(device.location).get_data(as_text=True))
        self.assertEqual(self.post(
            "manager", device.location + "/work", title="Поменять фильтр", first_at="2026-12-01T10:00",
            work_type_id=work_type,
        ), 303)
        journal = self.clients["manager"].get(office + "/journal?date=2026-12-01").get_data(as_text=True)
        self.assertIn("Вид работы · Замена", journal)

    def test_scopes_and_delegation(self):
        self.assertEqual(self.app.test_client().get("/internal/dashboard-access").status_code, 401)
        expected = {"admin": ("all", ""), "regional": ("region", "north"),
                    "manager": ("office", "OFF-0001"), "facilities": ("offices", ("OFF-0001",)),
                    "employee": None, "other": None}
        for actor, scope in expected.items():
            client = self.clients[actor]
            with closing(connect(self.path)) as conn:
                identity = session_identity(conn, client.get_cookie(COOKIE).value)
                self.assertEqual(dashboard_scope(identity), scope)
            self.assertEqual(client.get("/internal/dashboard-access").status_code, 204 if scope else 403)
            self.assertEqual(client.get("/").status_code, 200)
        self.assertEqual(self.grant("employee", "other", 0, office="OFF-0001"), 403)
        self.assertEqual(self.grant("facilities", "other", 0, office="OFF-0001"), 403)
        self.assertEqual(self.grant("manager", "manager", 4), 403)
        self.assertEqual(self.grant("manager", "other", 0, office="002"), 403)
        self.assertEqual(self.grant("regional", "other", 1, office="003"), 403)
        self.assertEqual(self.clients["regional"].get("/offices/003/dashboard").status_code, 403)
        employee = self.clients["employee"]
        for path in ("/dashboard", "/offices/OFF-0001/dashboard", "/offices/002/dashboard"):
            self.assertEqual(employee.get(path).status_code, 403, path)
        for path in ("/", "/offices/OFF-0001/usage", "/offices/OFF-0001/tariffs"):
            self.assertNotIn(b"/dashboard", employee.get(path).data, path)
        self.assertIn(b'action="/logout"', employee.get("/offices/OFF-0001").data)
        self.assertEqual(self.grant("admin", "other", 0, office="003"), 303)
        self.assertEqual(self.grant("manager", "other", 0, office="OFF-0001"), 403)
        self.assertEqual(self.grant("manager", "facilities", "revoke"), 303)
        self.assertEqual(self.clients["facilities"].get("/internal/dashboard-access").status_code, 403)
        self.assertEqual(self.post("manager", "/logout"), 303)
        self.assertEqual(self.clients["manager"].get("/internal/dashboard-access").status_code, 401)

    def test_task_completion(self):
        journal = "/offices/OFF-0001/journal"
        data = {"description": "Проверить счётчик", "assignee": self.ids["facilities"]}
        self.assertEqual(self.post("employee", journal, **data), 403)
        self.assertEqual(self.post("facilities", journal, **data), 303)
        self.assertEqual(self.clients["manager"].post(journal, data=data).status_code, 403)
        self.assertEqual(self.clients["other"].get(journal).status_code, 403)
        self.assertEqual(self.clients["employee"].get("/offices/002/journal").status_code, 403)
        finish = journal + "/1/complete"
        self.assertEqual(self.post("employee", finish), 400)
        self.assertEqual(self.post("employee", finish, confirm_other="yes"), 303)
        self.assertEqual(self.post("facilities", finish), 303)
        with closing(connect(self.path)) as conn:
            done = conn.execute("SELECT assignee, completed_by FROM tasks").fetchone()
            self.assertEqual(tuple(done), (self.ids["facilities"], self.ids["employee"]))
        self.assertIn(b"employee", self.clients["manager"].get(journal).data)

    def test_recurring_tasks_and_office_calendar(self):
        office = "/offices/OFF-0001"
        journal = office + "/journal"
        calendar = office + "/calendar"
        task = {"description": "Проверить журнал", "assignee": self.ids["facilities"],
                "first_at": "31.01.2027 10:00", "unit": "months", "interval": "1"}
        self.assertEqual(self.post("employee", journal, **task), 403)
        for fields in ({"first_at": ""}, {"interval": "0"}, {"unit": "invalid"}):
            self.assertEqual(self.post("manager", journal, **{**task, **fields}), 400)
        self.assertEqual(self.post("manager", journal, **task), 303)
        self.assertEqual(self.post("manager", journal, description="Разовая задача",
                                   first_at="2027-02-25T12:00"), 303)
        with closing(connect(self.path)) as conn:
            conn.execute("INSERT INTO tasks(office, description, created_by) VALUES (?, ?, ?)",
                         ("OFF-0001", "Старая задача", self.ids["manager"]))
            conn.commit()

        february = "?view=month&date=2027-02-20"
        january = "?view=month&date=2027-01-01"
        march = "?view=month&date=2027-03-01"
        client = self.clients["employee"]
        self.assertEqual(self.clients["other"].get(calendar + february).status_code, 403)
        self.assertEqual(client.get(calendar + "?view=week&date=30.02.2027").status_code, 400)
        self.assertEqual(client.get(calendar + "?view=week&date=28.02.2027").status_code, 200)
        first = "2027-01-31T10:00"
        second = "2027-02-28T10:00"
        page = client.get(journal + february)
        self.assertEqual(page.status_code, 200)
        self.assertIn(second.encode(), page.data)
        self.assertNotIn(f'value="{first}"'.encode(), page.data)
        self.assertIn(b'2027-03-31T10:00', client.get(journal + march).data)
        finish = journal + "/1/complete" + february
        self.assertEqual(self.post("employee", finish, occurrence_at="2027-02-27T10:00",
                                   confirm_other="yes"), 400)
        self.assertEqual(self.post("employee", finish, occurrence_at=second), 400)
        self.assertEqual(self.post("employee", finish, occurrence_at=second, confirm_other="yes"), 303)
        self.assertEqual(self.post("facilities", finish, occurrence_at=second), 303)

        with closing(connect(self.path)) as conn:
            rows = conn.execute("SELECT occurrence_at, completed_by FROM task_occurrence_completions").fetchall()
            self.assertEqual([tuple(row) for row in rows], [(second, self.ids["employee"])])
            self.assertIsNone(conn.execute("SELECT completed_by FROM tasks WHERE id=1").fetchone()[0])

        week = client.get(calendar + "?view=week&date=2027-02-28").data
        self.assertIn("✓ employee".encode(), week)
        self.assertIn("Разовая задача".encode(), week)
        self.assertIn("Старая задача".encode(), week)
        self.assertIn("Без срока".encode(), week)
        self.assertNotIn("Разовая задача".encode(), client.get(calendar + january).data)
        self.assertIn("Не выполнено".encode(), client.get(calendar + january).data)

        self.assertEqual(self.post("manager", journal, title="Уборка", description="Протереть стойку",
                                   assignee=self.ids["facilities"], first_at="2027-02-28T10:00",
                                   unit="hours", interval="1"), 303)
        hourly = journal + "/4/complete" + february
        hours = ["2027-02-28T10:00", "2027-02-28T11:00"]
        self.assertEqual(self.post("employee", hourly, occurrence_at=hours), 400)
        self.assertEqual(self.post("employee", hourly, occurrence_at=[*hours, "2027-02-28T12:30"],
                                   confirm_other="yes"), 400)
        with closing(connect(self.path)) as conn:
            self.assertEqual(conn.execute(
                "SELECT COUNT(*) FROM task_occurrence_completions WHERE task_id=4",
            ).fetchone()[0], 0)
        self.assertEqual(self.post("employee", hourly, occurrence_at=hours, confirm_other="yes"), 303)
        table = client.get(journal + february).data.split(b'<article id="task-4">', 1)[1].split(b'</article>', 1)[0]
        self.assertIn("Уборка".encode(), table)
        self.assertIn("Протереть стойку".encode(), table)
        self.assertEqual(table.count(b'name="confirm_other"'), 1)
        self.assertEqual(table.count(b'checked disabled'), 2)
        self.assertIn(b'name="occurrence_at" value="2027-02-28T12:00"', table)
        self.assertIn("Уборка".encode(), client.get(calendar + february).data)
        with closing(connect(self.path)) as conn:
            rows = conn.execute("""SELECT occurrence_at, completed_by FROM task_occurrence_completions
                                   WHERE task_id=4 ORDER BY occurrence_at""").fetchall()
            self.assertEqual([tuple(row) for row in rows], [(key, self.ids["employee"]) for key in hours])

        self.assertEqual(self.post("admin", office + "/delete", confirm="yes"), 303)
        with closing(connect(self.path)) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM task_schedules").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM task_occurrence_completions").fetchone()[0], 0)

    def test_office_plan_accepts_images_or_one_private_pdf(self):
        office = "/offices/OFF-0001"
        url = office + "/plan"
        manager = self.clients["manager"]
        employee = self.clients["employee"]
        image = Image.new("RGB", (8, 8), "white")
        png = BytesIO()
        pdf = BytesIO()
        image.save(png, format="PNG")
        image.save(pdf, format="PDF")
        photo_bytes = png.getvalue()
        pdf_bytes = pdf.getvalue()

        self.assertEqual(self.post("employee", url, plan=(BytesIO(pdf_bytes), "floor.pdf")), 403)
        self.assertEqual(self.post("manager", "/offices/002/plan", plan=(BytesIO(pdf_bytes), "floor.pdf")), 403)
        result = manager.post(url, data={
            "csrf": self.tokens["manager"], "plan": [
                (BytesIO(photo_bytes), "first.png"), (BytesIO(photo_bytes), "second.png"),
            ],
        }, follow_redirects=True)
        self.assertEqual(result.status_code, 200)
        page = result.get_data(as_text=True)
        self.assertIn("План отделения сохранён", page)
        self.assertIn(url + "/1", page)
        self.assertIn(url + "/2", page)
        self.assertEqual(employee.get(url + "/2").mimetype, "image/jpeg")
        self.assertEqual(self.clients["other"].get(url + "/2").status_code, 403)

        mixed = manager.post(url, data={
            "csrf": self.tokens["manager"], "plan": [
                (BytesIO(photo_bytes), "floor.png"), (BytesIO(pdf_bytes), "floor.pdf"),
            ],
        })
        self.assertEqual(mixed.status_code, 400)
        self.assertEqual(self.post("manager", url, plan=(BytesIO(b"bad pdf"), "bad.pdf")), 400)
        self.assertEqual(employee.get(url + "/2").status_code, 200)

        self.assertEqual(self.post("manager", url, plan=(BytesIO(pdf_bytes), "floor.pdf")), 303)
        download = employee.get(url + "/1")
        self.assertEqual(download.mimetype, "application/pdf")
        self.assertTrue(download.headers["Content-Disposition"].startswith("attachment;"))
        self.assertEqual(download.data, pdf_bytes)
        self.assertEqual(employee.get(url + "/2").status_code, 404)
        self.assertEqual(self.post("admin", office + "/delete", confirm="yes"), 303)
        with closing(connect(self.path)) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM office_plan_files").fetchone()[0], 0)

    def test_office_card_and_private_photo(self):
        office = "/offices/OFF-0001"
        details = {"address": "Почтовая, 1",
                   "area_m2": "81.25", "floors": "2", "opening_hours": "Пн–Пт 9–18",
                   "responsible": "Начальник — Иванов"}
        self.assertEqual(self.post("employee", office, **details), 403)
        self.assertEqual(self.post("manager", "/offices/002", **details), 403)
        self.assertEqual(self.post("manager", office, **details), 303)
        self.assertIn("Начальник — Иванов".encode(), self.clients["employee"].get(office).data)
        self.assertEqual(self.post("manager", office, **{**details, "floors": "3"}), 303)
        self.assertIn("Почтовая, 1".encode(), self.clients["admin"].get(
            "/", query_string={"region": "north"}).data)
        self.assertNotIn("Почтовая, 1".encode(), self.clients["admin"].get(
            "/", query_string={"region": "south"}).data)
        photo = BytesIO()
        Image.new("RGB", (32, 32), "red").save(photo, "PNG")
        photo.seek(0)
        self.assertEqual(self.clients["manager"].post(office, data={
            "csrf": self.tokens["manager"], **details, "photo": (photo, "test.png")
        }).status_code, 303)
        photo_url = office + "/photos/1"
        self.assertEqual(self.clients["employee"].get(photo_url).mimetype, "image/jpeg")
        self.assertEqual(self.clients["other"].get(photo_url).status_code, 403)
        self.assertEqual(self.post("manager", office, **details, remove_photo="1"), 303)
        self.assertEqual(self.clients["manager"].get(photo_url).status_code, 404)

    def test_multiple_facility_offices(self):
        form = self.clients["regional"].get("/").data
        self.assertIn(b'data-select-region', form)
        self.assertIn(b'type="checkbox" name="office" value="002"', form)
        self.assertNotIn(b'type="checkbox" name="office" value="003"', form)
        self.assertEqual(self.grant("regional", "facilities", 2, office=["OFF-0001", "002"]), 303)
        self.assertEqual(self.grant("manager", "facilities", 2, office="003"), 403)
        facility = self.clients["facilities"]
        self.assertEqual(facility.get("/offices/002").status_code, 200)
        self.assertEqual(facility.get("/offices/003").status_code, 403)
        self.assertEqual(self.post("facilities", "/offices/002/journal",
                                   description="Задача", assignee=self.ids["facilities"]), 303)
        with closing(connect(self.path)) as conn:
            identity = session_identity(conn, facility.get_cookie(COOKIE).value)
            self.assertEqual(dashboard_scope(identity), ("offices", ("002", "OFF-0001")))
        self.assertEqual(self.grant("manager", "facilities", "revoke"), 303)
        self.assertEqual(facility.get("/offices/OFF-0001").status_code, 403)
        self.assertEqual(facility.get("/offices/002").status_code, 200)

    def test_empty_office_accepts_unassigned_tasks(self):
        journal = "/offices/003/journal"
        self.assertIn(b'name="assignee"', self.clients["admin"].get(journal).data)
        self.assertEqual(self.post("admin", journal, description="Проверить счётчик", assignee=""), 303)
        self.assertEqual(self.post("admin", journal, description="Некорректный исполнитель",
                                   assignee="abc"), 400)
        self.assertEqual(self.post("admin", journal, description="Исполнитель из другого отделения",
                                   assignee=self.ids["employee"]), 400)
        self.assertEqual(self.grant("admin", "other", 0, office="003"), 303)
        page = self.clients["other"].get(journal).data
        self.assertIn("Без исполнителя".encode(), page)
        self.assertNotIn(b'name="confirm_other"', page)
        self.assertEqual(self.post("other", journal, description="Сотрудник не может ставить задачи"), 403)
        self.assertEqual(self.post("other", journal + "/1/complete"), 303)
        with closing(connect(self.path)) as conn:
            task = conn.execute("SELECT assignee, completed_by FROM tasks").fetchone()
            self.assertEqual(tuple(task), (None, self.ids["other"]))

    def test_office_tariff_overrides_import_and_can_be_reset(self):
        url = "/offices/OFF-0001/tariffs"
        january = {"month": "2026-01", "resource": "gas"}
        edit = {**january, "action": "save", "rate": "9,25"}
        self.assertEqual(self.post("employee", url, **edit), 403)
        self.assertEqual(self.post("facilities", url, **edit), 403)
        self.assertEqual(self.post("manager", "/offices/002/tariffs", **edit), 403)
        self.assertEqual(self.post("regional", "/offices/003/tariffs", **edit), 403)
        for invalid in ({"month": "202601-01"}, {"resource": "unknown"}, {"rate": "-1"}):
            self.assertEqual(self.post("manager", url, **{**edit, **invalid}), 400)

        # Enter the tariff before the first readings arrive.
        self.assertEqual(self.post("manager", url, **edit), 303)
        with closing(connect(self.path)) as conn:
            self.assertEqual(real_data_rows(conn, {"OFF-0001"}, []), [])
        csv = ("id,Дата замера,Регион,Кол-во газа,Стоимость газа в регионе\n"
               "OFF-0001,2026-01-01,north,10,7\nOFF-0001,2026-02-01,north,15,8\n").encode()
        self.assertEqual(self.post("regional", "/dashboard/import", file=(BytesIO(csv), "rates.csv")), 200)
        self.assertEqual(self.post("employee", "/offices/OFF-0001/usage", resource="gas", kind="consumption",
                                   period_start="01.01.2026 00:00:00", measured_at="01.02.2026 00:00:00",
                                   value="120"), 303)

        def values():
            with closing(connect(self.path)) as conn:
                scoped = {"OFF-0001"}
                return {row["Дата замера"]: (row["Кол-во газа"], row["Стоимость газа в регионе"])
                        for row in real_data_rows(conn, scoped, active_meter_rows(conn, scoped))}

        self.assertEqual(values(), {"2026-01-01": (120, 9.25), "2026-02-01": (15, 9.25)})
        february = {**january, "month": "2026-02"}
        manager = self.clients["manager"]
        saved = manager.post(url, data={
            **february, "action": "save", "rate": "10", "csrf": self.tokens["manager"],
        }, follow_redirects=True)
        self.assertEqual(saved.status_code, 200)
        self.assertIn("Тариф 10 ₽ за м³ сохранён", saved.get_data(as_text=True))
        self.assertEqual(values(), {"2026-01-01": (120, 9.25), "2026-02-01": (15, 10)})
        self.assertEqual(self.post("manager", url, **february, action="delete"), 303)
        self.assertEqual(values()["2026-02-01"], (15, 9.25))
        self.assertEqual(self.post("manager", url, **february, action="reset"), 303)
        self.assertEqual(values(), {"2026-01-01": (120, 9.25), "2026-02-01": (15, 8)})
        picker = manager.get(url, query_string={"year": "2026", "month_number": "02"})
        self.assertEqual(picker.status_code, 200)
        self.assertIn("Февраль 2026", picker.get_data(as_text=True))
        self.assertEqual(manager.get(url, query_string={"year": "-----", "month_number": "02"}).status_code, 400)
        page = self.clients["manager"].get(url, query_string={"month": "2026-01"})
        self.assertIn(b'value="9.25"', page.data)
        self.assertIn(b'value="reset"', page.data)
        readonly = self.clients["employee"].get(url, query_string={"month": "2026-01"})
        self.assertNotIn(b'name="rate"', readonly.data)
        self.assertEqual(self.post("regional", url, **{**edit, "rate": "0"}), 303)
        self.assertEqual(values()["2026-01-01"], (120, 0))
        self.assertEqual(self.post("manager", url, **january, action="reset"), 303)
        self.assertEqual(values()["2026-01-01"], (120, 7))

    def test_manual_office_total_reaches_office_statistics(self):
        meter_url = "/offices/OFF-0001/usage"
        client = self.clients["employee"]
        page = client.get(meter_url).data
        self.assertNotIn(b'name="meter_id"', page)
        self.assertIn(b'data-date-mask="seconds"', page)
        totals = {"resource": "gas", "kind": "consumption",
                  "period_start": "11.01.2026 00:00:00", "measured_at": "21.01.2026 00:00:00"}
        self.assertEqual(self.post("employee", meter_url, **totals, value="100"), 303)
        legacy = {**totals, "period_start": "01.01.2026 00:00:00", "meter_id": "M1"}
        self.assertEqual(self.post("manager", meter_url, **legacy, value="40"), 303)
        self.assertEqual(self.post("employee", meter_url, **{**totals, "measured_at": "21.01.202626 00:00:00"},
                                   value="7"), 400)
        self.assertIn("Сумма по отделению".encode(), client.get(meter_url).data)
        dashboard = self.clients["manager"].get("/offices/OFF-0001/dashboard?source=real")
        self.assertEqual(dashboard.status_code, 302)
        self.assertIn("source=real", dashboard.location)
        with closing(connect(self.path)) as conn:
            offices = {"OFF-0001"}
            rows = real_data_rows(conn, offices, active_meter_rows(conn, offices))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["Кол-во газа"], 120)

    def test_meter_history_import_export_and_api(self):
        self.assertEqual(self.grant("admin", "facilities", 2, office="002"), 303)
        journal = "/offices/OFF-0001/usage"
        detail = journal + "/1"
        row = {"meter_id": "M-001", "resource": "gas", "kind": "reading",
               "period_start": "", "measured_at": "2026-11-29T10:00:00+03:00", "value": "400.125"}
        self.assertEqual(self.post("regional", journal, **row), 403)
        self.assertEqual(self.post("employee", "/offices/002/usage", **row), 403)
        self.assertEqual(self.post("employee", journal, **row), 303)
        self.assertEqual(self.post("employee", journal, **{
            **row, "measured_at": "29.11.202020 07:00:00",
        }), 400)
        self.assertEqual(self.post("facilities", detail, **{
            **row, "value": "412.3", "measured_at": "29.11.2026 07:00:00",
        }, revision=1), 303)
        self.assertEqual(self.post("employee", detail, **row, revision=1), 409)
        rollback = detail + "/rollback/1"
        self.assertEqual(self.post("admin", rollback, revision=2), 403)
        self.assertEqual(self.post("manager", rollback, revision=2), 303)
        self.assertEqual(self.post("regional", rollback, revision=3), 403)
        page = self.clients["regional"].get(detail)
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"412.3", page.data)
        self.assertIn(b"400.125", page.data)
        self.assertIn(b"29.11.2026 07:00:00 UTC", page.data)
        self.assertIn(b"29.11.2026 07:00:00 UTC", self.clients["regional"].get(journal).data)

        regional = self.clients["regional"]
        csv_file = regional.get(journal + "/export/csv")
        self.assertEqual(csv_file.status_code, 200)
        self.assertIn(b"M-001,gas,reading,,2026-11-29T07:00:00Z,400.125", csv_file.data)
        self.assertEqual(regional.get("/offices/003/usage/export/xlsx").status_code, 403)
        xlsx = self.clients["employee"].get(journal + "/export/xlsx")
        self.assertEqual(xlsx.status_code, 200)
        self.assertEqual(self.post("facilities", "/offices/002/usage/import",
                                   file=(BytesIO(xlsx.data), "roundtrip.xlsx")), 303)
        self.assertIn(b"400.125", regional.get("/offices/002/usage/export/csv").data)

        header = b"meter_id,resource,kind,period_start,measured_at,value\n"
        consumption = b"M-001,gas,consumption,2026-11-01T00:00Z,2026-11-29T07:00Z,25.5\n"
        invalid = b"M-002,gas,reading,,2026-11-29T07:00:00Z,-1\n"
        self.assertEqual(self.post("manager", journal + "/import",
                                   file=(BytesIO(header + consumption + invalid), "bad.csv")), 400)
        self.assertNotIn(b"consumption", regional.get(journal + "/export/csv").data)
        self.assertEqual(self.post("manager", journal + "/import",
                                   file=(BytesIO(header + consumption), "valid.csv")), 303)

        self.app.config.update(METER_API_KEY="x" * 32, METER_API_OFFICES="OFF-0001")
        endpoint = "/api/v1/offices/OFF-0001/readings"
        external = self.app.test_client()
        self.assertEqual(external.get(endpoint).status_code, 401)
        auth = {"Authorization": "Bearer " + "x" * 32}
        self.assertEqual(external.get("/api/v1/offices/002/readings", headers=auth).status_code, 403)
        self.assertEqual(external.get(endpoint + "?page=bad", headers=auth).status_code, 400)
        payload = external.get(endpoint, headers=auth).json
        self.assertEqual({item["kind"] for item in payload["readings"]}, {"reading", "consumption"})
        self.assertTrue(all("username" not in item for item in payload["readings"]))
        with closing(connect(self.path)) as conn:
            history = conn.execute("SELECT action FROM meter_reading_history WHERE reading_id=1 ORDER BY revision")
            self.assertEqual([r[0] for r in history], ["manual", "manual", "rollback"])

        delete = detail + "/delete"
        self.assertEqual(self.post("regional", delete, revision=3), 403)
        self.assertEqual(self.post("employee", delete, revision=2), 409)
        self.assertEqual(self.post("employee", delete, revision=3), 303)
        self.assertNotIn(b"M-001,gas,reading", regional.get(journal + "/export/csv").data)
        archive = regional.get(journal + "?archived=1")
        self.assertEqual(archive.status_code, 200)
        self.assertIn(detail.encode(), archive.data)
        self.assertIn("Удаление".encode(), regional.get(detail).data)
        self.assertEqual([row["kind"] for row in external.get(endpoint, headers=auth).json["readings"]],
                         ["consumption"])
        self.assertEqual(self.post("employee", detail, **row, revision=4), 409)
        self.assertEqual(self.post("employee", journal, **row), 409)
        self.assertEqual(self.post("employee", rollback, revision=4), 403)
        self.assertEqual(self.post("manager", rollback, revision=4), 303)
        self.assertIn(b"M-001,gas,reading", regional.get(journal + "/export/csv").data)
        self.assertIn("Восстановление".encode(), regional.get(detail).data)


    def test_bulk_import_scope_and_shared_office_filters(self):
        header = ("id,Дата замера,Регион,Кол-во газа,Городское или сельское,Открытые и закрытые\n").encode()
        north = "OFF-0001,2024-01-31,north,10,город,открытое\n002,2024-01-31,north,20,село,закрытое\n".encode()
        def upload(actor, payload):
            return self.post(actor, "/dashboard/import", file=(BytesIO(header + payload), "monthly.csv"))
        self.assertEqual(upload("manager", north), 403)
        self.assertEqual(upload("regional", north + "003,2024-01-31,north,30,город,открытое\n".encode()), 403)
        self.assertEqual(upload("regional", north + "NEW,2024-01-31,north,30,город,открытое\n".encode()), 403)
        with closing(connect(self.path)) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM dashboard_monthly_import").fetchone()[0], 0)
        self.assertEqual(upload("regional", north), 200)
        self.assertEqual(upload("admin", "NEW,2024-01-31,east,40,город,открытое\n".encode()), 200)
        self.assertEqual(self.post("regional", "/offices/002/usage", description="unused"), 403)
        with closing(connect(self.path)) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM dashboard_monthly_import").fetchone()[0], 3)
        regional = self.clients["regional"]
        page = regional.get("/", query_string={"territory": "село", "status": "закрытое"}).data
        self.assertIn(b'href="/offices/002"', page)
        self.assertNotIn(b'href="/offices/OFF-0001"', page)
        self.assertEqual(self.post("manager", "/offices/OFF-0001", address="Post Street 1",
                                   area_m2="100", floors="1", opening_hours="9-17",
                                   territory="село", status="закрытое"), 303)
        page = regional.get("/", query_string={"territory": "село", "status": "закрытое"}).data
        self.assertIn(b'href="/offices/OFF-0001"', page)
        self.assertIn(b'href="/offices/002"', page)
        self.assertNotIn(b'name="type"', page)
        redirected = regional.get("/dashboard", query_string={"territory": "село", "status": "закрытое"})
        self.assertEqual(redirected.status_code, 302)
        self.assertIn("territory=", redirected.location)
        self.assertIn("status=", redirected.location)


    def test_catalog_delete_requires_confirmation_and_scope(self):
        office_url = "/offices/OFF-0001/delete"
        outsider_url = "/offices/003/delete"
        region_url = "/access/regions/delete?region=north"
        regional = self.clients["regional"]
        admin = self.clients["admin"]
        self.assertEqual(self.clients["manager"].get(office_url).status_code, 403)
        self.assertEqual(regional.get(outsider_url).status_code, 403)
        self.assertEqual(self.post("regional", outsider_url, confirm="yes"), 403)
        self.assertEqual(regional.get(region_url).status_code, 403)
        self.assertEqual(self.post("regional", region_url, confirm="yes"), 403)
        self.assertIn(b'name="confirm"', regional.get(office_url).data)
        self.assertIn(b'name="confirm"', admin.get(region_url).data)
        self.assertEqual(regional.post(office_url, data={"confirm": "yes"}).status_code, 403)
        self.assertEqual(self.post("regional", office_url), 400)
        self.assertEqual(self.post("admin", region_url), 400)

        self.assertEqual(self.grant("regional", "facilities", 2, office="002"), 303)
        with closing(connect(self.path)) as conn, conn:
            conn.execute("""INSERT INTO office_cards(office,address,office_type,area_m2,floors,opening_hours,responsible)
                            VALUES ('OFF-0001','address','type',50,1,'9-17','')""")
            conn.execute("INSERT INTO office_photos(office,content) VALUES ('OFF-0001',X'01')")
            conn.execute("INSERT INTO dashboard_monthly_import VALUES ('OFF-0001','2026-01-01','{}')")
            conn.execute("INSERT INTO office_reference_traits VALUES ('OFF-0001',NULL,NULL)")
            conn.execute("INSERT INTO office_tariffs VALUES ('OFF-0001','2026-01-01','gas','9.25')")
            conn.execute("INSERT INTO tasks(office,description,created_by) VALUES ('OFF-0001','task',?)",
                         (self.ids["admin"],))
            conn.execute("""INSERT INTO meter_readings(office,meter_id,resource,kind,measured_at,value,revision)
                            VALUES('OFF-0001','1','gas','reading','2026-01-01T00:00:00Z','5',1)""")
            conn.execute("""INSERT INTO meter_reading_history VALUES
                            (1,1,?,'2026-01-01T00:00:00Z','manual',NULL,'{}')""", (self.ids["admin"],))
        self.assertEqual(self.post("regional", office_url, confirm="yes"), 303)
        with closing(connect(self.path)) as conn:
            for table in ("office_cards", "office_photos", "dashboard_monthly_import", "office_reference_traits",
                          "office_tariffs", "tasks", "meter_readings", "meter_reading_history"):
                self.assertEqual(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0, table)
            self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(self.clients["facilities"].get("/offices/002").status_code, 200)
        self.assertEqual(self.clients["facilities"].get("/offices/OFF-0001").status_code, 403)
        self.assertEqual(self.clients["manager"].get("/offices/OFF-0001").status_code, 403)
        self.assertEqual(self.post("admin", region_url, confirm="yes"), 303)
        self.assertEqual(self.clients["regional"].get("/internal/dashboard-access").status_code, 403)
        self.assertEqual(admin.get("/offices/003").status_code, 200)

        source = self.path.parent / "catalog.csv"
        content = ("id,Регион,Дата замера,Кол-во газа\nOFF-0001,north,2026-01-01,10\n"
                   "002,north,2026-01-01,20\nNEW,north,2026-01-01,30\n").encode()
        source.write_bytes(content)
        create_app({"TESTING": True, "DATABASE": self.path, "OFFICE_CATALOG": source})
        with closing(connect(self.path)) as conn:
            self.assertEqual([row[0] for row in conn.execute("SELECT office FROM access_offices")], ["003"])
            self.assertEqual([row[0] for row in conn.execute("SELECT name FROM regions")], ["south"])
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM users").fetchone()[0], len(self.ids))
        self.assertEqual(self.post("admin", "/dashboard/import", file=(BytesIO(content), "old.csv")), 409)
        self.assertEqual(self.post("admin", "/access/regions", name="north"), 303)
        self.assertEqual(self.post("admin", "/access/offices", office="OFF-0001", region="north"), 303)
        self.assertEqual(admin.get("/offices/OFF-0001").status_code, 200)
