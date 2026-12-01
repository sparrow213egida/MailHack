import re

from flask import abort, g, redirect, render_template, request, url_for

from accounts.access import ROLE_NAMES, dashboard_scope, facility_offices
from accounts.auth import get_db, validate_csrf
from models import AccessLevel as Role
from catalog.office_filters import LABELS, OFFICE_CATALOG_SQL, OFFICE_FILTERS, OFFICE_ID_HELP, OFFICE_ID_PATTERN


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
    sql = OFFICE_CATALOG_SQL
    params = ()
    if actor["role"] == Role.REGIONAL_MANAGER:
        sql += " WHERE o.region = ?"
        params = (actor["region"],)
    elif actor["role"] == Role.FACILITIES_SERVICE:
        sql += " WHERE o.office IN (SELECT office FROM facility_offices WHERE user_id = ?)"
        params = (actor["user_id"],)
    elif actor["role"] != Role.ADMINISTRATOR:
        sql += " WHERE o.office = ?"
        params = (actor["office"],)
    return get_db().execute(sql + " ORDER BY o.region, o.office", params).fetchall()


def require_office(office):
    if not any(row["office"] == office for row in visible_offices()):
        abort(403)


def reporting_staff(conn, actor):
    scopes = {
        Role.ADMINISTRATOR: (Role.REGIONAL_MANAGER, "", ()),
        Role.REGIONAL_MANAGER: (Role.MANAGER, " AND o.region = ?", (actor["region"],)),
        Role.MANAGER: (Role.BRANCH_EMPLOYEE, " AND o.office = ?", (actor["office"],)),
    }
    scope = scopes.get(actor["role"])
    if scope is None:
        return None
    report_role, predicate, parameters = scope
    staff = conn.execute(
        """SELECT u.username, g.role, g.region AS assigned_region, o.office, o.region
           FROM access_grants g
           JOIN users u ON u.id = g.user_id
           LEFT JOIN facility_offices f ON f.user_id = g.user_id AND g.role = ?
           LEFT JOIN access_offices o ON o.office = COALESCE(f.office, g.office)
           WHERE (g.role = ? OR (g.role = ? AND o.office IS NOT NULL))"""
        + predicate + " ORDER BY u.username COLLATE NOCASE, o.region, o.office",
        (Role.FACILITIES_SERVICE, report_role, Role.FACILITIES_SERVICE, *parameters),
    ).fetchall()
    return report_role, [row for row in staff if row["role"] == report_role], [
        row for row in staff if row["role"] == Role.FACILITIES_SERVICE
    ]


def home(form_error=None, error_section=None, values=None):
    actor = g.identity
    offices = visible_offices()
    filters = (*OFFICE_FILTERS, ("office", "Отделение", "office", "id"))
    if actor["role"] == Role.BRANCH_EMPLOYEE:
        filters = ()
    selected = {key: request.args[key] for key, _, _, _ in filters if request.args.get(key)}
    catalog_regions = (
        [row["name"] for row in get_db().execute("SELECT name FROM regions ORDER BY name")]
        if actor["role"] == Role.ADMINISTRATOR else []
    )
    matching_offices = [
        item for item in offices
        if all(not selected.get(key) or (item[field] or "Не указано") == selected[key]
               for key, _, field, _ in filters)
    ]
    options = [
        (key, label, catalog_regions if key == "region" and actor["role"] == Role.ADMINISTRATOR
         else sorted({item[field] or "Не указано" for item in offices}))
        for key, label, field, _ in filters
    ]
    return render_template(
        "signed_in.html", actor=actor, offices=offices, matching_offices=matching_offices,
        filters=options, selected=selected, labels=LABELS, roles=ROLE_NAMES,
        form_error=form_error, error_section=error_section, values=values or {},
        office_id_pattern=OFFICE_ID_PATTERN, office_id_help=OFFICE_ID_HELP,
        catalog_regions=catalog_regions, team=reporting_staff(get_db(), actor),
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
    selected_offices = {value.strip() for value in request.form.getlist("office") if value.strip()}
    region = request.form.get("region", "").strip()
    conn = get_db()
    target = conn.execute(
        """SELECT u.id, a.role, a.office, a.region FROM users u
           LEFT JOIN access_grants a ON a.user_id = u.id WHERE u.username = ?""",
        (request.form.get("username", "").strip(),),
    ).fetchone()
    if target is None:
        abort(400, "Аккаунт с таким логином не найден.")
    permitted = {row["office"] for row in visible_offices()}
    target_id = target["id"]
    is_facility = target["role"] == Role.FACILITIES_SERVICE
    assigned = set(facility_offices(conn, target_id)) if is_facility else set()
    if target["role"] is not None:
        if target["role"] not in delegates:
            abort(403)
        if actor["role"] != Role.ADMINISTRATOR:
            if is_facility:
                if role_id != Role.FACILITIES_SERVICE and not revoke and not assigned <= permitted:
                    abort(403)
            else:
                require_office(target["office"])
    if revoke and is_facility:
        removing = assigned & permitted
        if not removing:
            abort(403)
        with conn:
            conn.executemany("DELETE FROM facility_offices WHERE user_id=? AND office=?",
                             ((target_id, office) for office in removing))
            if removing == assigned:
                conn.execute("DELETE FROM access_grants WHERE user_id = ?", (target_id,))
        return redirect(url_for("postal.choose_office"), code=303)
    if revoke:
        if target["role"] is None:
            abort(400, "У пользователя пока нет доступа.")
        with conn:
            conn.execute("DELETE FROM access_grants WHERE user_id = ?", (target["id"],))
        return redirect(url_for("postal.choose_office"), code=303)
    office = None
    if role_id in OFFICE_ROLES:
        if not selected_offices or (role_id != Role.FACILITIES_SERVICE and len(selected_offices) != 1):
            abort(400, "Выберите отделение для этой роли.")
        if not selected_offices <= permitted:
            abort(403)
        if role_id != Role.FACILITIES_SERVICE:
            office = next(iter(selected_offices))
        region = None
    else:
        if not conn.execute("SELECT 1 FROM regions WHERE name = ?", (region,)).fetchone():
            abort(400, "Выберите регион из справочника.")
    with conn:
        conn.execute(
            """INSERT INTO access_grants(user_id, role, office, region) VALUES (?, ?, ?, ?)
               ON CONFLICT(user_id) DO UPDATE SET role=excluded.role,
               office=excluded.office, region=excluded.region""",
            (target_id, role_id, office, region),
        )
        if role_id == Role.FACILITIES_SERVICE:
            conn.executemany(
                "INSERT OR IGNORE INTO facility_offices(user_id, office) VALUES (?, ?)",
                ((target_id, item) for item in selected_offices),
            )
        elif is_facility:
            conn.execute("DELETE FROM facility_offices WHERE user_id = ?", (target_id,))
    return redirect(url_for("postal.choose_office"), code=303)


def add_office():
    validate_csrf()
    if g.identity["role"] != Role.ADMINISTRATOR:
        abort(403)
    office = request.form.get("office", "").strip()
    region = request.form.get("region", "").strip()
    if not re.fullmatch(OFFICE_ID_PATTERN, office):
        abort(400, f"Проверьте ID отделения. {OFFICE_ID_HELP}")
    if not 1 <= len(region) <= 128:
        abort(400, "Укажите регион длиной до 128 символов.")
    with get_db() as conn:
        if conn.execute("SELECT 1 FROM deleted_regions WHERE name=?", (region,)).fetchone():
            abort(409, "Этот регион удалён. Сначала добавьте его заново в справочник.")
        conn.execute("INSERT OR IGNORE INTO regions(name) VALUES (?)", (region,))
        result = conn.execute("INSERT INTO access_offices VALUES (?, ?) ON CONFLICT(office) DO NOTHING",
                              (office, region))
        if result.rowcount == 0:
            abort(409, "Отделение уже существует.")
        conn.execute("DELETE FROM deleted_offices WHERE office=?", (office,))
    return redirect(url_for("postal.office_card", office_id=office), code=303)


def add_region():
    validate_csrf()
    if g.identity["role"] != Role.ADMINISTRATOR:
        abort(403)
    name = request.form.get("name", "").strip()
    if not (1 <= len(name) <= 128 and name.isprintable()):
        abort(400, "Укажите название региона длиной до 128 символов.")
    with get_db() as conn:
        result = conn.execute("INSERT OR IGNORE INTO regions(name) VALUES (?)", (name,))
        if result.rowcount == 0:
            abort(409, "Этот регион уже есть.")
        conn.execute("DELETE FROM deleted_regions WHERE name=?", (name,))
    return redirect(url_for("postal.choose_office", region=name, _anchor="add-office"), code=303)
