import re

from flask import abort, g, redirect, render_template, request, url_for

from access import ROLE_NAMES, dashboard_scope
from auth import get_db, validate_csrf
from models import AccessLevel as Role


DELEGATES = {
    Role.MANAGER: (Role.BRANCH_EMPLOYEE, Role.FACILITIES_SERVICE),
    Role.REGIONAL_MANAGER: (Role.BRANCH_EMPLOYEE, Role.FACILITIES_SERVICE, Role.MANAGER),
    Role.ADMINISTRATOR: (Role.BRANCH_EMPLOYEE, Role.FACILITIES_SERVICE, Role.MANAGER, Role.REGIONAL_MANAGER),
}
OFFICE_ROLES = (Role.BRANCH_EMPLOYEE, Role.FACILITIES_SERVICE, Role.MANAGER)


def visible_offices():
    actor = g.identity
    if actor["role"] is None:
        return []
    sql = "SELECT office, region FROM access_offices"
    params = ()
    if actor["role"] == Role.REGIONAL_MANAGER:
        sql += " WHERE region = ?"
        params = (actor["region"],)
    elif actor["role"] != Role.ADMINISTRATOR:
        sql += " WHERE office = ?"
        params = (actor["office"],)
    return get_db().execute(sql + " ORDER BY region, office", params).fetchall()


def require_office(office):
    if not any(row["office"] == office for row in visible_offices()):
        abort(403)


def home():
    actor = g.identity
    offices = visible_offices()
    return render_template(
        "signed_in.html", actor=actor, offices=offices, roles=ROLE_NAMES,
        delegates=DELEGATES.get(actor["role"], ()), can_view=bool(dashboard_scope(actor)),
    )


def manage_access():
    validate_csrf()
    actor = g.identity
    delegates = DELEGATES.get(actor["role"], ())
    if not delegates:
        abort(403)
    role_id = request.form.get("role", type=int)
    revoke = request.form.get("role") == "revoke"
    if not revoke and role_id not in delegates:
        abort(403)
    office = request.form.get("office", "").strip()
    region = request.form.get("region", "").strip()
    conn = get_db()
    target = conn.execute(
        """SELECT u.id, a.role, a.office, a.region FROM users u
           LEFT JOIN access_grants a ON a.user_id = u.id WHERE u.username = ?""",
        (request.form.get("username", "").strip(),),
    ).fetchone()
    if target is None:
        abort(400, "Аккаунт с таким логином не найден.")
    if target["role"] is not None:
        if target["role"] not in delegates:
            abort(403)
        if actor["role"] != Role.ADMINISTRATOR:
            require_office(target["office"])
    if revoke:
        if target["role"] is None:
            abort(400, "У пользователя пока нет доступа.")
        with conn:
            conn.execute("DELETE FROM access_grants WHERE user_id = ?", (target["id"],))
        return redirect(url_for("postal.choose_office"), code=303)
    if role_id in OFFICE_ROLES:
        require_office(office)
        region = None
    else:
        if not conn.execute("SELECT 1 FROM access_offices WHERE region = ?", (region,)).fetchone():
            abort(400, "Сначала добавьте отделение в этот регион.")
        office = None
    with conn:
        conn.execute(
            """INSERT INTO access_grants(user_id, role, office, region) VALUES (?, ?, ?, ?)
               ON CONFLICT(user_id) DO UPDATE SET role=excluded.role,
               office=excluded.office, region=excluded.region""",
            (target["id"], role_id, office, region),
        )
    return redirect(url_for("postal.choose_office"), code=303)


def add_office():
    validate_csrf()
    if g.identity["role"] != Role.ADMINISTRATOR:
        abort(403)
    office = request.form.get("office", "").strip()
    region = request.form.get("region", "").strip()
    if not (re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", office) and 1 <= len(region) <= 128):
        abort(400, "Укажите ID отделения и регион из источника статистики.")
    with get_db() as conn:
        result = conn.execute("INSERT INTO access_offices VALUES (?, ?) ON CONFLICT(office) DO NOTHING",
                              (office, region))
        if result.rowcount == 0:
            abort(409, "Отделение уже существует.")
    return redirect(url_for("postal.choose_office"), code=303)


def journal(office_id):
    require_office(office_id)
    conn = get_db()
    can_create = g.identity["role"] != Role.BRANCH_EMPLOYEE
    if request.method == "POST":
        validate_csrf()
        if not can_create:
            abort(403)
        description = request.form.get("description", "").strip()
        assignee = request.form.get("assignee", type=int)
        if not 1 <= len(description) <= 2000:
            abort(400, "Описание должно содержать от 1 до 2000 символов.")
        if not conn.execute("SELECT 1 FROM access_grants WHERE user_id=? AND office=?",
                            (assignee, office_id)).fetchone():
            abort(400, "Исполнитель должен быть из этого отделения.")
        with conn:
            conn.execute("INSERT INTO tasks(office, description, assignee, created_by) VALUES (?, ?, ?, ?)",
                         (office_id, description, assignee, g.identity["user_id"]))
        return redirect(url_for("postal.journal", office_id=office_id), code=303)
    tasks = conn.execute(
        """SELECT t.*, a.username AS assigned_name, c.username AS completed_name FROM tasks t
           JOIN users a ON a.id=t.assignee LEFT JOIN users c ON c.id=t.completed_by
           WHERE t.office=? ORDER BY t.id DESC""", (office_id,),
    ).fetchall()
    people = conn.execute(
        """SELECT u.id, u.username FROM access_grants a JOIN users u ON u.id=a.user_id
           WHERE a.office=? ORDER BY u.username""", (office_id,),
    ).fetchall() if can_create else []
    return render_template("tasks.html", tasks=tasks, office=office_id, people=people, can_create=can_create)


def complete_entry(office_id, entry_id):
    require_office(office_id)
    validate_csrf()
    conn = get_db()
    task = conn.execute("SELECT assignee, completed_by FROM tasks WHERE id=? AND office=?",
                        (entry_id, office_id)).fetchone()
    if task is None:
        abort(404)
    if task["completed_by"] is None:
        actor_id = g.identity["user_id"]
        if task["assignee"] != actor_id and request.form.get("confirm_other") != "yes":
            abort(400, "Это чужая задача. Подтвердите выполнение в журнале.")
        with conn:
            conn.execute("UPDATE tasks SET completed_by=? WHERE id=? AND office=? AND completed_by IS NULL",
                         (actor_id, entry_id, office_id))
    return redirect(url_for("postal.journal", office_id=office_id), code=303)
