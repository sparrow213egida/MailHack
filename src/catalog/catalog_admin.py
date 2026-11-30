from flask import abort, g, redirect, render_template, request, url_for

from accounts.auth import get_db, validate_csrf
from models import AccessLevel


OFFICE_DELETE_ROLES = {AccessLevel.ADMINISTRATOR, AccessLevel.REGIONAL_MANAGER}


def delete_office_records(conn, office_id):
    # Delete dependent data in the same transaction as the catalog row.
    facility_users = conn.execute(
        "SELECT user_id FROM facility_offices WHERE office=?", (office_id,),
    ).fetchall()
    conn.execute("INSERT OR IGNORE INTO deleted_offices(office) VALUES (?)", (office_id,))
    conn.execute("DELETE FROM access_grants WHERE office=?", (office_id,))
    conn.execute("DELETE FROM facility_offices WHERE office=?", (office_id,))
    conn.executemany(
        """DELETE FROM access_grants WHERE user_id=? AND role=?
           AND NOT EXISTS (SELECT 1 FROM facility_offices WHERE user_id=access_grants.user_id)""",
        ((row["user_id"], AccessLevel.FACILITIES_SERVICE) for row in facility_users),
    )
    conn.execute("""DELETE FROM meter_reading_history WHERE reading_id IN
                    (SELECT id FROM meter_readings WHERE office=?)""", (office_id,))
    conn.execute("DELETE FROM meter_readings WHERE office=?", (office_id,))
    conn.execute("DELETE FROM tasks WHERE office=?", (office_id,))
    conn.execute("DELETE FROM dashboard_monthly_import WHERE office=?", (office_id,))
    conn.execute("DELETE FROM office_reference_traits WHERE office=?", (office_id,))
    conn.execute("DELETE FROM office_cards WHERE office=?", (office_id,))
    conn.execute("DELETE FROM access_offices WHERE office=?", (office_id,))


def require_confirmation():
    validate_csrf()
    if request.form.get("confirm") != "yes":
        abort(400, "Подтвердите удаление.")


def delete_office(office_id):
    actor = g.identity
    if actor["role"] not in OFFICE_DELETE_ROLES:
        abort(403)
    conn = get_db()
    office = conn.execute("SELECT region FROM access_offices WHERE office=?", (office_id,)).fetchone()
    if office is None:
        abort(404)
    if actor["role"] == AccessLevel.REGIONAL_MANAGER and office["region"] != actor["region"]:
        abort(403)
    cancel_url = url_for("postal.office_card", office_id=office_id)
    if request.method == "GET":
        return render_template("catalog_delete.html", office_id=office_id, region=office["region"],
                               cancel_url=cancel_url)
    require_confirmation()
    with conn:
        delete_office_records(conn, office_id)
    return redirect(url_for("postal.choose_office", region=office["region"]), code=303)


def delete_region():
    if g.identity["role"] != AccessLevel.ADMINISTRATOR:
        abort(403)
    region = request.args.get("region", "").strip()
    conn = get_db()
    if not conn.execute("SELECT 1 FROM regions WHERE name=?", (region,)).fetchone():
        abort(404)
    offices = conn.execute("SELECT office FROM access_offices WHERE region=? ORDER BY office", (region,)).fetchall()
    if request.method == "GET":
        return render_template("catalog_delete.html", office_id=None, region=region,
                               offices=offices, cancel_url=url_for("postal.choose_office", region=region))
    require_confirmation()
    with conn:
        conn.execute("INSERT OR IGNORE INTO deleted_regions(name) VALUES (?)", (region,))
        conn.execute("DELETE FROM access_grants WHERE region=? AND role=?",
                     (region, AccessLevel.REGIONAL_MANAGER))
        for office in offices:
            delete_office_records(conn, office["office"])
        conn.execute("DELETE FROM regions WHERE name=?", (region,))
    return redirect(url_for("postal.choose_office"), code=303)
