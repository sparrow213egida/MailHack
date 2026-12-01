import hmac
import secrets
import time
import unicodedata
from pathlib import Path

from flask import (
    Blueprint, abort, current_app, g, make_response, redirect, render_template,
    request, url_for,
)
from markdown_it import MarkdownIt
from markupsafe import Markup
from werkzeug.security import check_password_hash, generate_password_hash

from accounts.access import COOKIE, dashboard_scope, session_identity, token_digest
from database import connect
from models import AccessLevel


auth = Blueprint("auth", __name__)
REGISTRATION_NOTICE = "mailhack_registered"
SESSION_SECONDS = 60 * 60
DEFERRED_POSTAL_WRITES = {
    "postal.import_monthly", "postal.import_meter_readings", "postal.office_card", "postal.save_office_plan",
}
DUMMY_HASH = generate_password_hash(secrets.token_urlsafe(32), method="scrypt")


MANUAL_DIRECTORY = Path(__file__).resolve().parents[1] / "web" / "manual"
MANUAL_BY_ROLE = {
    AccessLevel.BRANCH_EMPLOYEE: "employee.md",
    AccessLevel.MANAGER: "manager.md",
    AccessLevel.FACILITIES_SERVICE: "facilities.md",
    AccessLevel.REGIONAL_MANAGER: "regional.md",
    AccessLevel.ADMINISTRATOR: "admin.md",
}


@auth.get("/manual")
def manual():
    authenticated = signed_in()
    role = g.identity["role"] if authenticated else None
    role_file = MANUAL_BY_ROLE.get(role)
    markdown = MarkdownIt("commonmark", {"html": False})

    def render_guide(filename):
        return Markup(markdown.render((MANUAL_DIRECTORY / filename).read_text(encoding="utf-8")))

    return render_template(
        "manual.html",
        role_guide=render_guide(role_file) if role_file else None,
        start_guide=None if authenticated else render_guide("start.md"),
    )


def get_db():
    if "auth_db" not in g:
        g.auth_db = connect(current_app.config["DATABASE"])
    return g.auth_db


@auth.teardown_app_request
def close_db(_error):
    connection = g.pop("auth_db", None)
    if connection is not None:
        connection.close()


@auth.before_app_request
def load_identity():
    if request.blueprint not in {"auth", "postal"}:
        return
    if request.blueprint == "auth":
        request.max_content_length = 32 * 1024
    if (request.blueprint == "postal" and request.method in {"POST", "PATCH"}
            and request.endpoint not in DEFERRED_POSTAL_WRITES):
        # Check membership and update under the same transaction.
        get_db().execute("BEGIN IMMEDIATE")
    token = request.cookies.get(COOKIE, "")
    g.identity = session_identity(get_db(), token)
    if request.blueprint == "postal" and not signed_in():
        return redirect(url_for("auth.login"))


def begin_upload_write():
    """Recheck the session and CSRF under the write lock after parsing the upload."""
    conn = get_db()
    conn.execute("BEGIN IMMEDIATE")
    g.identity = session_identity(conn, request.cookies.get(COOKIE, ""))
    if not signed_in():
        abort(403)
    validate_csrf()
    return conn


def signed_in() -> bool:
    return g.identity is not None and g.identity["username"] is not None


def start_session(user_id: int | None):
    token = secrets.token_urlsafe(32)
    csrf = secrets.token_urlsafe(32)
    now = int(time.time())
    with get_db() as conn:
        conn.execute("DELETE FROM auth_sessions WHERE expires <= ?", (now,))
        if g.identity is not None:
            conn.execute("DELETE FROM auth_sessions WHERE digest = ?", (g.identity["digest"],))
        conn.execute(
            "INSERT INTO auth_sessions(digest, csrf, user_id, expires) VALUES (?, ?, ?, ?)",
            (token_digest(token), csrf, user_id, now + SESSION_SECONDS),
        )
    g.new_token = token
    return csrf


@auth.after_request
def protect_response(response):
    if "new_token" in g:
        response.set_cookie(
            COOKIE, g.new_token, max_age=SESSION_SECONDS, httponly=True,
            secure=current_app.config["AUTH_COOKIE_SECURE"] or request.is_secure,
            samesite="Lax",
        )
    response.headers["Cache-Control"] = "no-store"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'"
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def csrf_matches() -> bool:
    supplied = request.form.get("csrf", "").encode()
    return g.identity is not None and hmac.compare_digest(g.identity["csrf"].encode(), supplied)


def validate_csrf():
    if not csrf_matches():
        abort(403)


def allow_attempt() -> bool:
    # Один счётчик на адрес и операцию, общий для всех процессов приложения.
    now = int(time.time())
    bucket = now // 300
    with get_db() as conn:
        conn.execute("DELETE FROM auth_attempts WHERE bucket < ?", (bucket,))
        cursor = conn.execute(
            """INSERT INTO auth_attempts(address, action, bucket, attempts) VALUES (?, ?, ?, 1)
               ON CONFLICT(address, action, bucket) DO UPDATE SET attempts = attempts + 1
               WHERE attempts < 20""",
            (request.remote_addr or "", request.endpoint, bucket),
        )
        return cursor.rowcount == 1


def form_page(registering: bool, error: str = "", status: int = 200):
    csrf = g.identity["csrf"] if g.identity is not None else start_session(None)
    return render_template(
        "auth.html", csrf=csrf, registering=registering, error=error,
        registered=(not registering and request.method == "GET"
                    and request.cookies.get(REGISTRATION_NOTICE) == "1"),
    ), status


@auth.route("/register", methods=["GET", "POST"])
def register():
    if signed_in():
        return redirect(url_for("auth.login"))
    if request.method == "GET":
        return form_page(True)
    validate_csrf()
    if not allow_attempt():
        return form_page(True, "Слишком много попыток. Попробуйте через пять минут.", 429)
    username = request.form.get("username", "").strip()
    password = request.form.get("password", "")
    if not 1 <= len(username) <= 64 or not username.isprintable():
        return form_page(True, "Введите логин длиной от 1 до 64 печатных символов.", 400)
    if not (
        12 <= len(password) <= 256
        and any(char.isalpha() for char in password)
        and any(char.isdecimal() for char in password)
        and any(unicodedata.category(char)[0] in {"P", "S"} for char in password)
    ):
        return form_page(True, "Пароль должен соответствовать требованиям под полем ввода.", 400)
    password_hash = generate_password_hash(password, method="scrypt")
    with get_db() as conn:
        result = conn.execute(
            """INSERT INTO users(username, password_hash) VALUES (?, ?)
               ON CONFLICT(username) DO NOTHING""",
            (username, password_hash),
        )
    if result.rowcount == 0:
        return form_page(True, "Этот логин уже занят. Выберите другой.", 409)
    login_path = url_for("auth.login")
    response = redirect(login_path, code=303)
    response.set_cookie(
        REGISTRATION_NOTICE, "1", max_age=60, path=login_path, httponly=True,
        secure=current_app.config["AUTH_COOKIE_SECURE"] or request.is_secure, samesite="Lax",
    )
    return response


@auth.route("/login", methods=["GET", "POST"])
def login():
    if signed_in():
        return redirect(url_for("postal.choose_office"))
    if request.method == "GET":
        response = make_response(form_page(False))
        if REGISTRATION_NOTICE in request.cookies:
            response.delete_cookie(REGISTRATION_NOTICE, path=url_for("auth.login"))
        return response
    if not csrf_matches():
        return form_page(False, "Форма входа устарела. Введите логин и пароль ещё раз.", 403)
    if not allow_attempt():
        return form_page(False, "Слишком много попыток. Попробуйте через пять минут.", 429)
    username = request.form.get("username", "").strip()
    password = request.form.get("password", "")
    row = get_db().execute(
        "SELECT id, password_hash FROM users WHERE username = ?", (username,)
    ).fetchone()
    valid = len(password) <= 256 and check_password_hash(row["password_hash"] if row else DUMMY_HASH, password)
    if not valid or row is None:
        return form_page(False, "Неверный логин или пароль.", 401)
    start_session(row["id"])
    return redirect(url_for("auth.after_login"), code=303)


@auth.get("/after-login")
def after_login():
    if not signed_in():
        return redirect(url_for("auth.login"))
    if dashboard_scope(g.identity):
        return redirect(url_for("postal.network_dashboard"))
    return redirect(url_for("postal.choose_office"))


@auth.get("/internal/dashboard-access")
def dashboard_access():
    if not signed_in():
        return "", 401
    return ("", 204) if dashboard_scope(g.identity) else ("", 403)


@auth.post("/logout")
def logout():
    validate_csrf()
    with get_db() as conn:
        conn.execute("DELETE FROM auth_sessions WHERE digest = ?", (g.identity["digest"],))
    response = make_response(redirect(url_for("auth.login"), code=303))
    response.delete_cookie(COOKIE, httponly=True, samesite="Lax",
                           secure=current_app.config["AUTH_COOKIE_SECURE"] or request.is_secure)
    return response
