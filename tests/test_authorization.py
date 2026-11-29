import re
import sys
import unittest
from io import BytesIO

from PIL import Image
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from access import COOKIE, dashboard_scope, session_identity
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

    def test_office_card_and_private_photo(self):
        office = "/offices/OFF-0001"
        details = {"address": "Почтовая, 1", "office_type": "Городское",
                   "area_m2": "81.25", "floors": "2", "opening_hours": "Пн–Пт 9–18",
                   "responsible": "Начальник — Иванов"}
        self.assertEqual(self.post("employee", office, **details), 403)
        self.assertEqual(self.post("manager", "/offices/002", **details), 403)
        self.assertEqual(self.post("manager", office, **details), 303)
        self.assertIn("Начальник — Иванов".encode(), self.clients["employee"].get(office).data)
        self.assertEqual(self.post("manager", office, **{**details, "floors": "3"}), 303)
        self.assertIn("Почтовая, 1".encode(), self.clients["admin"].get(
            "/", query_string={"region": "north", "type": "Городское"}).data)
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
