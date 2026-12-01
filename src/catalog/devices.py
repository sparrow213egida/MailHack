import json

from flask import abort, g, redirect, render_template, request, url_for

from accounts.auth import get_db, validate_csrf
from accounts.permissions import require_office
from catalog.configurable import catalog_choice, catalog_options
from tasks.schedule import UNITS
from tasks.task_views import DEVICE_EDITORS, OFFICE_TASK_QUERY, can_view_task, create_task, office_assignees


def can_edit_devices():
    return g.identity["role"] in DEVICE_EDITORS


def office_device(conn, office_id, device_id):
    device = conn.execute(
        """SELECT d.*, entry.name AS catalog_type_name FROM office_devices d
           LEFT JOIN custom_catalog entry ON entry.id=d.catalog_type_id WHERE d.office=? AND d.id=?""",
        (office_id, device_id),
    ).fetchone()
    if device is None:
        abort(404)
    return dict(device) | {"parameters": json.loads(device["parameters"])}


def device_fields(conn, current_type=None):
    name = request.form.get("name", "").strip()
    number = request.form.get("inventory_number", "").strip()
    location = request.form.get("location", "").strip()
    raw_parameters = request.form.get("parameters", "")
    if not 1 <= len(name) <= 120 or len(number) > 64 or len(location) > 200:
        abort(400, "Проверьте название, инвентарный номер и место установки.")
    if len(raw_parameters) > 4096:
        abort(400, "Дополнительные параметры должны занимать не больше 4096 символов.")
    parameters = {}
    seen = set()
    for line in raw_parameters.splitlines():
        if not line.strip():
            continue
        key, _, value = (part.strip() for part in line.partition(":"))
        if not 1 <= len(key) <= 64 or not 1 <= len(value) <= 200 or key.casefold() in seen:
            abort(400, "Укажите уникальные параметры в формате «Название: значение», по одному на строку.")
        seen.add(key.casefold())
        parameters[key] = value
    type_id = current_type
    if "catalog_type_id" in request.form:
        type_id = catalog_choice(conn, "equipment_type", request.form["catalog_type_id"], current_type)
    return name, number, location, json.dumps(parameters, ensure_ascii=False), type_id


def office_devices(office_id):
    require_office(office_id)
    conn = get_db()
    can_edit = can_edit_devices()
    if request.method == "POST":
        if not can_edit:
            abort(403)
        validate_csrf()
        values = device_fields(conn)
        with conn:
            cursor = conn.execute(
                """INSERT INTO office_devices(office, name, inventory_number, location, parameters, catalog_type_id)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (office_id, *values),
            )
        return redirect(url_for("postal.device_card", office_id=office_id, device_id=cursor.lastrowid), code=303)
    devices = conn.execute(
        """SELECT d.id, d.name, d.inventory_number, d.location, entry.name AS catalog_type_name
           FROM office_devices d LEFT JOIN custom_catalog entry ON entry.id=d.catalog_type_id
           WHERE d.office=? ORDER BY d.name, d.id""",
        (office_id,),
    ).fetchall()
    return render_template("devices.html", office_id=office_id, devices=devices, can_edit=can_edit,
                           equipment_types=catalog_options(conn, "equipment_type") if can_edit else ())


def device_card(office_id, device_id):
    require_office(office_id)
    conn = get_db()
    device = office_device(conn, office_id, device_id)
    can_edit = can_edit_devices()
    if request.method == "POST":
        if not can_edit:
            abort(403)
        validate_csrf()
        values = device_fields(conn, device["catalog_type_id"])
        with conn:
            conn.execute(
                """UPDATE office_devices SET name=?, inventory_number=?, location=?, parameters=?, catalog_type_id=?
                   WHERE office=? AND id=?""",
                (*values, office_id, device_id),
            )
        return redirect(url_for("postal.device_card", office_id=office_id, device_id=device_id), code=303)
    works = [
        work for work in conn.execute(
            OFFICE_TASK_QUERY + " AND d.id=? ORDER BY s.first_at, t.id", (office_id, device_id),
        ) if can_view_task(work, g.identity)
    ]
    return render_template(
        "device_card.html", office_id=office_id, device=device, works=works, can_edit=can_edit,
        people=office_assignees(conn, office_id) if can_edit else (), units=UNITS,
        equipment_types=catalog_options(conn, "equipment_type", device["catalog_type_id"]) if can_edit else (),
        work_types=catalog_options(conn, "work_type") if can_edit else (),
    )


def add_device_work(office_id, device_id):
    require_office(office_id)
    if not can_edit_devices():
        abort(403)
    validate_csrf()
    conn = get_db()
    office_device(conn, office_id, device_id)
    create_task(conn, office_id, device_id)
    return redirect(url_for("postal.device_card", office_id=office_id, device_id=device_id), code=303)
