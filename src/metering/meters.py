import hmac
import json
import re
from datetime import datetime

from flask import (
    Blueprint, Response, abort, current_app, g, jsonify, redirect, render_template,
    request, url_for,
)

from accounts.access import dashboard_scope
from accounts.auth import begin_upload_write, get_db, validate_csrf
from metering.meter_data import (
    FIELDS, KINDS, OFFICE_TOTAL_METER, READING_FIELDS, RESOURCES,
    find_reading, parse_reading, reading_by_id, save_reading,
)
from metering.meter_files import MAX_UPLOAD_BYTES, export_file, read_rows
from models import AccessLevel
from accounts.permissions import require_office


meter_api = Blueprint("meter_api", __name__, url_prefix="/api/v1")
WRITERS = {AccessLevel.BRANCH_EMPLOYEE, AccessLevel.MANAGER, AccessLevel.FACILITIES_SERVICE, AccessLevel.ADMINISTRATOR}
PAGE_SIZE = 50
DISPLAY_FORMAT = "%d.%m.%Y %H:%M:%S"
DISPLAY_DATE = re.compile(r"[0-9]{2}\.[0-9]{2}\.[0-9]{4} [0-9]{2}:[0-9]{2}:[0-9]{2}")


@meter_api.app_template_filter("meter_datetime")
def format_meter_datetime(value):
    if not value:
        return ""
    timestamp = datetime.fromisoformat(value)
    return f"{timestamp.day:02d}.{timestamp.month:02d}.{timestamp.year:04d} {timestamp:%H:%M:%S}"


def page_number():
    value = request.args.get("page", "1")
    if not (value.isascii() and value.isdecimal() and len(value) <= 7):
        return None
    page = int(value)
    return page if 1 <= page <= 1_000_000 else None


def list_rows(conn, office_id, limit=-1, offset=0, *, archived=False):
    return conn.execute(
        f"""SELECT {READING_FIELDS} FROM meter_readings WHERE office=? AND deleted=?
            ORDER BY measured_at DESC, id DESC LIMIT ? OFFSET ?""",
        (office_id, archived, limit, offset),
    ).fetchall()


def display_context(office_id):
    return {"office_id": office_id, "resources": RESOURCES, "kinds": KINDS,
            "office_total_meter": OFFICE_TOTAL_METER, "can_write": g.identity["role"] in WRITERS,
            "can_view_dashboard": bool(dashboard_scope(g.identity)),
            "can_rollback": g.identity["role"] == AccessLevel.MANAGER}


def can_write(office_id):
    require_office(office_id)
    if g.identity["role"] not in WRITERS:
        abort(403)
    validate_csrf()


def parsed_form(meter_id=OFFICE_TOTAL_METER):
    try:
        fields = request.form.to_dict()
        fields.setdefault("meter_id", meter_id)
        for name in ("period_start", "measured_at"):
            value = fields.get(name, "").strip()
            if DISPLAY_DATE.fullmatch(value):
                try:
                    value = datetime.strptime(value, DISPLAY_FORMAT).isoformat(timespec="seconds")
                except ValueError:
                    raise ValueError("Укажите существующую дату и время.") from None
            elif "." in value:
                raise ValueError("Укажите дату в формате ДД.ММ.ГГГГ ЧЧ:ММ:СС с четырёхзначным годом.")
            fields[name] = value
        return parse_reading(fields)
    except ValueError as error:
        abort(400, str(error))


def back_to_list(office_id):
    return redirect(url_for("postal.resource_usage", office_id=office_id), code=303)


def back_to_reading(office_id, reading_id):
    return redirect(url_for("postal.meter_reading", office_id=office_id, reading_id=reading_id), code=303)


def resource_usage(office_id):
    require_office(office_id)
    conn = get_db()
    if request.method == "POST":
        can_write(office_id)
        reading = parsed_form()
        existing = find_reading(conn, office_id, reading)
        if existing and existing['deleted']:
            abort(409, "Запись с такими данными в архиве. Руководитель может восстановить её.")
        if existing:
            abort(409, "Такая запись уже есть. Откройте её в журнале для редактирования.")
        with conn:
            save_reading(conn, office_id, reading, g.identity["user_id"], "manual")
        return back_to_list(office_id)

    page = page_number()
    if page is None:
        abort(400, "Некорректный номер страницы.")
    return render_meter_journal(office_id, page, archived=request.args.get("archived") == "1")


def render_meter_journal(office_id, page=1, archived=False, form_error=None, import_error=False, form_values=None):
    rows = list_rows(get_db(), office_id, PAGE_SIZE + 1, (page - 1) * PAGE_SIZE, archived=archived)
    return render_template("meters.html", **display_context(office_id), rows=rows[:PAGE_SIZE],
                           page=page, has_next=len(rows) > PAGE_SIZE, archived=archived,
                           form_error=form_error, import_error=import_error, form_values=form_values or {})


def check_revision(current):
    if request.form.get("revision", type=int) != current["revision"]:
        abort(409, "Запись уже изменена. Обновите страницу и повторите действие.")


def update_reading(conn, office_id, current, reading, action):
    conflict = find_reading(conn, office_id, reading)
    if conflict and conflict["id"] != current["id"]:
        abort(409, "В этом отделении уже есть запись с такими счётчиком и датами.")
    with conn:
        save_reading(conn, office_id, reading, g.identity["user_id"], action, current)
    return back_to_reading(office_id, current["id"])


def meter_reading(office_id, reading_id):
    require_office(office_id)
    conn = get_db()
    current = reading_by_id(conn, office_id, reading_id)
    if request.method == "POST":
        can_write(office_id)
        check_revision(current)
        if current["deleted"]:
            abort(409, "Запись в архиве. Сначала восстановите её.")
        return update_reading(conn, office_id, current, parsed_form(current["meter_id"]), "manual")

    history = [
        {**row, "before": json.loads(row["before_json"] or "null"), "after": json.loads(row["after_json"])}
        for row in conn.execute(
            """SELECT h.*, u.username FROM meter_reading_history h JOIN users u ON u.id=h.actor_id
               WHERE h.reading_id=? ORDER BY h.revision DESC""",
            (reading_id,),
        )
    ]
    return render_template("meter_reading.html", **display_context(office_id), current=current, history=history)


def rollback_meter_reading(office_id, reading_id, revision):
    require_office(office_id)
    if g.identity["role"] != AccessLevel.MANAGER:
        abort(403)
    validate_csrf()
    conn = get_db()
    current = reading_by_id(conn, office_id, reading_id)
    check_revision(current)
    snapshot = conn.execute(
        "SELECT after_json FROM meter_reading_history WHERE reading_id=? AND revision=?",
        (reading_id, revision),
    ).fetchone()
    if snapshot is None:
        abort(404)
    restored = json.loads(snapshot["after_json"])
    if restored.get("deleted"):
        abort(400, "Для восстановления выберите версию до удаления.")
    return update_reading(conn, office_id, current, {field: restored[field] for field in FIELDS}, "rollback")


def delete_meter_reading(office_id, reading_id):
    can_write(office_id)
    conn = get_db()
    current = reading_by_id(conn, office_id, reading_id)
    check_revision(current)
    if not current["deleted"]:
        with conn:
            save_reading(conn, office_id, {field: current[field] for field in FIELDS},
                         g.identity["user_id"], "manual", current, deleted=True)
    return back_to_reading(office_id, reading_id)


def import_meter_readings(office_id):
    request.max_content_length = MAX_UPLOAD_BYTES + 128 * 1024
    can_write(office_id)
    file = request.files.get("file")
    if file is None or not file.filename:
        abort(400, "Выберите файл с показаниями.")
    content = file.read(MAX_UPLOAD_BYTES + 1)
    if len(content) > MAX_UPLOAD_BYTES:
        abort(413, "Файл должен занимать не более 2 МиБ.")

    entries = {}
    try:
        for line, fields in read_rows(file.filename, content, FIELDS):
            try:
                reading = parse_reading(fields)
                key = tuple(reading[name] for name in FIELDS if name != "value")
                if key in entries:
                    raise ValueError("Такая запись уже встречалась в этом файле.")
                entries[key] = reading
            except ValueError as error:
                raise ValueError(f"Строка {line}. {error}") from error
        if not entries:
            raise ValueError("В файле нет показаний.")
    except ValueError as error:
        abort(400, str(error))

    conn = begin_upload_write()
    can_write(office_id)
    with conn:
        for reading in entries.values():
            old = find_reading(conn, office_id, reading)
            if old and old["deleted"]:
                abort(409, "В файле есть запись, которая находится в архиве. Руководитель может её восстановить.")
            save_reading(conn, office_id, reading, g.identity["user_id"], "import", old)
    return back_to_list(office_id)


def export_meter_readings(office_id, file_type):
    require_office(office_id)
    if file_type not in ("csv", "xlsx"):
        abort(404)
    rows = list_rows(get_db(), office_id)
    payload, mime_type = export_file(file_type, FIELDS, (tuple(row[name] for name in FIELDS) for row in rows))
    return Response(payload, content_type=mime_type, headers={
        "Content-Disposition": f"attachment; filename=meter-readings.{file_type}",
        "Cache-Control": "private, no-store",
    })


@meter_api.get("/offices/<office_id>/readings")
def api_readings(office_id):
    key = current_app.config.get("METER_API_KEY", "")
    configured_offices = current_app.config.get("METER_API_OFFICES", "")
    allowed = {office.strip() for office in configured_offices.split(",") if office.strip()}
    if len(key) < 32 or not allowed:
        return jsonify(error="meter_api_disabled"), 503
    supplied = request.headers.get("Authorization", "")
    if not hmac.compare_digest(supplied.encode(), ("Bearer " + key).encode()):
        return jsonify(error="invalid_api_key"), 401, {"WWW-Authenticate": "Bearer"}
    if office_id not in allowed and "*" not in allowed:
        return jsonify(error="office_out_of_scope"), 403
    conn = get_db()
    if not conn.execute("SELECT 1 FROM access_offices WHERE office=?", (office_id,)).fetchone():
        return jsonify(error="office_not_found"), 404
    page = page_number()
    if page is None:
        return jsonify(error="invalid_page"), 400
    results = list_rows(conn, office_id, PAGE_SIZE + 1, (page - 1) * PAGE_SIZE)
    return jsonify(
        office_id=office_id,
        readings=[{name: row[name] for name in FIELDS} for row in results[:PAGE_SIZE]],
        next_page=page + 1 if len(results) > PAGE_SIZE else None,
    )


@meter_api.after_request
def api_no_store(response):
    response.headers["Cache-Control"] = "no-store"
    return response
