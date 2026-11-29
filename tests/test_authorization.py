import re
import sys
import unittest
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
                    "manager": ("office", "OFF-0001"), "facilities": ("office", "OFF-0001"),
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
