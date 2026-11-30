import json
import re
from datetime import date, datetime, timezone

from flask import abort, g, redirect, render_template, request, url_for

from accounts.access import dashboard_scope
from accounts.auth import get_db, validate_csrf
from accounts.permissions import require_office
from analytics.analytics_data import MAX_ANALYTICS_YEAR, MIN_ANALYTICS_YEAR, tariff_column
from metering.meter_data import RESOURCES
from metering.tariff_schedule import effective_tariff, tariff_changes
from models import AccessLevel


TARIFF_EDITORS = {AccessLevel.MANAGER, AccessLevel.REGIONAL_MANAGER, AccessLevel.ADMINISTRATOR}
MONTHS = (
    "Январь", "Февраль", "Март", "Апрель", "Май", "Июнь",
    "Июль", "Август", "Сентябрь", "Октябрь", "Ноябрь", "Декабрь",
)


def month_label(month):
    return f"{MONTHS[int(month[5:7]) - 1]} {month[:4]}"


def parse_month(value):
    try:
        if re.fullmatch(r"[0-9]{4}-[0-9]{2}", value):
            month = date.fromisoformat(value + "-01")
            if MIN_ANALYTICS_YEAR <= month.year <= MAX_ANALYTICS_YEAR:
                return month.isoformat()
    except ValueError:
        pass
    abort(400, f"Укажите месяц с {MIN_ANALYTICS_YEAR} по {MAX_ANALYTICS_YEAR} год.")


def office_tariffs(office_id):
    require_office(office_id)
    conn = get_db()
    can_edit = g.identity["role"] in TARIFF_EDITORS
    if request.method == "POST":
        if not can_edit:
            abort(403)
        validate_csrf()
        month = parse_month(request.form.get("month", ""))
        resource = request.form.get("resource", "")
        action = request.form.get("action")
        if resource not in RESOURCES or action not in ("save", "reset", "delete"):
            abort(400, "Выберите ресурс и действие.")
        rate = None
        if action == "save":
            rate = request.form.get("rate", "").strip().replace(",", ".")
            if not re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,6})?", rate):
                abort(400, "Укажите неотрицательный тариф: до 9 цифр до запятой и до 6 после.")
        with conn:
            if action == "delete":
                conn.execute("DELETE FROM office_tariffs WHERE office=? AND month=? AND resource=?",
                             (office_id, month, resource))
            else:
                conn.execute(
                    """INSERT INTO office_tariffs(office, month, resource, rate) VALUES (?, ?, ?, ?)
                       ON CONFLICT(office, month, resource) DO UPDATE SET rate=excluded.rate""",
                    (office_id, month, resource, rate),
                )
        return redirect(url_for("postal.office_tariffs", office_id=office_id, month=month[:7],
                                notice=action, resource=resource, _anchor=f"tariff-{resource}"), code=303)

    year = request.args.get("year")
    month_number = request.args.get("month_number")
    if year is not None or month_number is not None:
        month = parse_month(f"{year or ''}-{month_number or ''}")
    else:
        month = parse_month(request.args.get("month", datetime.now(timezone.utc).strftime("%Y-%m")))
    changes = tariff_changes(conn, {office_id})
    history = {resource: changes.get((office_id, resource), ()) for resource in RESOURCES}
    effective = {resource: effective_tariff(entries, month) for resource, entries in history.items()}
    original = conn.execute(
        "SELECT payload FROM dashboard_monthly_import WHERE office=? AND month=?", (office_id, month),
    ).fetchone()
    payload = json.loads(original["payload"]) if original else {}
    imported = {resource: payload.get(tariff_column(resource)) for resource in RESOURCES}
    return render_template("tariffs.html", office_id=office_id, month=month[:7], resources=RESOURCES,
                           can_edit=can_edit, can_view_dashboard=bool(dashboard_scope(g.identity)),
                           effective=effective, history=history, imported=imported,
                           selected_month=month_label(month), month_label=month_label,
                           month_options=enumerate(MONTHS, 1),
                           years=range(MAX_ANALYTICS_YEAR, MIN_ANALYTICS_YEAR - 1, -1),
                           notice=request.args.get("notice") if can_edit else None,
                           notice_resource=request.args.get("resource"))
