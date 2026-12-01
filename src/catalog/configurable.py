import re
from datetime import date
from decimal import Decimal
from unicodedata import normalize

from flask import Response, abort, g, redirect, render_template, request, url_for

from accounts.auth import get_db, validate_csrf
from accounts.permissions import require_office
from metering.meter_files import export_file
from models import AccessLevel
from tasks.schedule import now


CATALOG_KINDS = {
    "office_type": "Типы отделений",
    "equipment_type": "Виды оборудования",
    "work_type": "Виды работ",
    "resource": "Дополнительные ресурсы",
    "parameter": "Пользовательские параметры",
}
VALUE_TYPES = {"text": "Текст", "number": "Число", "date": "Дата", "boolean": "Да / нет"}
MONTH_PATTERN = r"[0-9]{4}-(0[1-9]|1[0-2])"


def catalog_options(conn, kind, current_id=None):
    return conn.execute(
        """SELECT id, name, active FROM custom_catalog
           WHERE kind=? AND (active=1 OR id=?) ORDER BY name_key""",
        (kind, current_id),
    ).fetchall()


def catalog_choice(conn, kind, raw_id, current_id=None):
    if raw_id == "":
        return None
    if not re.fullmatch(r"[0-9]{1,18}", raw_id):
        abort(400, "Выберите значение из справочника.")
    entry_id = int(raw_id)
    row = conn.execute(
        "SELECT id FROM custom_catalog WHERE id=? AND kind=? AND (active=1 OR id=?)",
        (entry_id, kind, current_id),
    ).fetchone()
    if row is None:
        abort(400, "Выберите доступное значение из справочника.")
    return entry_id


def catalog_settings():
    if g.identity["role"] != AccessLevel.ADMINISTRATOR:
        abort(403)
    conn = get_db()
    if request.method == "POST":
        validate_csrf()
        action = request.form.get("action")
        if action in ("archive", "restore"):
            entry_id = request.form.get("entry_id", type=int)
            if entry_id is None or not 1 <= entry_id < 2**63:
                abort(400, "Выберите запись справочника.")
            with conn:
                result = conn.execute("UPDATE custom_catalog SET active=? WHERE id=?",
                                      (action == "restore", entry_id))
                if not result.rowcount:
                    abort(404)
        elif action == "add":
            kind = request.form.get("kind")
            name = request.form.get("name", "").strip()
            if kind not in CATALOG_KINDS or not 1 <= len(name) <= 120 or not name.isprintable():
                abort(400, "Выберите справочник и укажите название длиной до 120 символов.")
            unit = request.form.get("unit", "").strip() if kind == "resource" else ""
            value_type = request.form.get("value_type") if kind == "parameter" else None
            if kind == "resource":
                if not 1 <= len(unit) <= 32 or not unit.isprintable():
                    abort(400, "Укажите единицу измерения ресурса длиной до 32 символов.")
                value_type = "number"
            if kind == "parameter" and value_type not in VALUE_TYPES:
                abort(400, "Выберите тип параметра.")
            with conn:
                result = conn.execute(
                    """INSERT INTO custom_catalog(kind,name,name_key,value_type,unit) VALUES (?,?,?,?,?)
                       ON CONFLICT(kind,name_key) DO NOTHING""",
                    (kind, name, normalize("NFKC", name).casefold(), value_type, unit),
                )
                if not result.rowcount:
                    abort(409, "Такое название уже есть в этом справочнике. Проверьте и архивные записи.")
        else:
            abort(400, "Выберите действие со справочником.")
        return redirect(url_for("postal.catalog_settings"), code=303)
    entries = {kind: [] for kind in CATALOG_KINDS}
    for row in conn.execute("SELECT * FROM custom_catalog ORDER BY active DESC, name_key"):
        entries[row["kind"]].append(row)
    return render_template("custom_catalog.html", kinds=CATALOG_KINDS, entries=entries, value_types=VALUE_TYPES)


def monthly_value(definition, raw):
    value = raw.strip()
    value_type = definition["value_type"]
    if value_type == "text" and 1 <= len(value) <= 500:
        return value
    if value_type == "boolean" and value in ("yes", "no"):
        return value
    if value_type == "number" and re.fullmatch(r"[+-]?[0-9]{1,15}([.,][0-9]{1,9})?", value):
        number = Decimal(value.replace(",", "."))
        if definition["kind"] != "resource" or number >= 0:
            return format(number, "f")
    if value_type == "date" and re.fullmatch(r"[0-9]{2}\.[0-9]{2}\.[0-9]{4}", value):
        day, month, year = value.split(".")
        try:
            return date.fromisoformat(f"{year}-{month}-{day}").isoformat()
        except ValueError:
            pass
    return None


def validate_month(month):
    if re.fullmatch(r"[0-9]{2}\.[0-9]{4}", month):
        number, year = month.split(".")
        month = f"{year}-{number}"
    if not re.fullmatch(MONTH_PATTERN, month) or month.startswith("0000"):
        abort(400, "Укажите месяц и год в формате ММ.ГГГГ.")
    return month


def office_fields(conn, office_id, month):
    return conn.execute(
        """SELECT c.*, v.value FROM custom_catalog c
           LEFT JOIN office_custom_values v ON v.definition_id=c.id AND v.office=? AND v.month=?
           WHERE c.kind IN ('resource','parameter') AND (c.active=1 OR v.value IS NOT NULL)
           ORDER BY c.kind DESC, c.name_key""", (office_id, month),
    ).fetchall()


def csv_text(value):
    return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) else value


def export_office_custom_data(office_id, file_type):
    require_office(office_id)
    if file_type not in ("csv", "xlsx"):
        abort(404)
    fields = ("Отделение", "Месяц", "Раздел", "Показатель", "Тип", "Единица измерения", "Значение")
    saved_values = get_db().execute(
        """SELECT v.month, v.value, c.kind, c.name, c.unit, c.value_type
           FROM office_custom_values v JOIN custom_catalog c ON c.id=v.definition_id
           WHERE v.office=? AND c.kind IN ('resource','parameter')
           ORDER BY v.month DESC, c.kind DESC, c.name_key""", (office_id,),
    )
    rows = []
    for field in saved_values:
        value = field["value"]
        name, unit = field["name"], field["unit"]
        if field["value_type"] == "boolean":
            value = "Да" if value == "yes" else "Нет"
        if file_type == "csv":
            name, unit = csv_text(name), csv_text(unit)
            if field["value_type"] == "text":
                value = csv_text(value)
        rows.append((office_id, field["month"], CATALOG_KINDS[field["kind"]], name,
                     VALUE_TYPES[field["value_type"]], unit, value))
    payload, mime_type = export_file(
        file_type, fields, rows, sheet_name="Дополнительные данные", strings_as_text=True,
    )
    return Response(payload, content_type=mime_type, headers={
        "Content-Disposition": f'attachment; filename="office-extra.{file_type}"',
        "Cache-Control": "private, no-store",
    })


def office_custom_data(office_id):
    require_office(office_id)
    conn = get_db()
    can_edit = g.identity["role"] != AccessLevel.REGIONAL_MANAGER
    month = validate_month(request.form.get("month", "") if request.method == "POST"
                           else request.args.get("month", now().strftime("%Y-%m")))
    error = None
    invalid_id = None
    raw = ""
    if request.method == "POST":
        if not can_edit:
            abort(403)
        validate_csrf()
        definition_id = request.form.get("definition_id", type=int)
        if definition_id is None or not 1 <= definition_id < 2**63:
            abort(400, "Выберите показатель.")
        definition = conn.execute(
            "SELECT * FROM custom_catalog WHERE id=? AND active=1 AND kind IN ('resource','parameter')",
            (definition_id,),
        ).fetchone()
        if definition is None:
            abort(409, "Показатель недоступен. Обновите список.")
        raw = request.form.get(f"value_{definition_id}", request.form.get("value", ""))
        value = monthly_value(definition, raw)
        if value is None:
            invalid_id = definition_id
            error = "Проверьте значение. Ресурс должен быть неотрицательным числом." if definition["kind"] == "resource" else (
                f"Проверьте значение для типа «{VALUE_TYPES[definition['value_type']]}»."
            )
        else:
            with conn:
                conn.execute(
                    """INSERT INTO office_custom_values(office, definition_id, month, value) VALUES (?,?,?,?)
                       ON CONFLICT(office,definition_id,month) DO UPDATE SET value=excluded.value""",
                    (office_id, definition_id, month, value),
                )
            return redirect(url_for("postal.office_custom_data", office_id=office_id, month=month,
                                    saved=definition_id, _anchor=f"indicator-{definition_id}"), code=303)
    fields = office_fields(conn, office_id, month)
    return render_template(
        "office_custom_data.html", office_id=office_id, month=month, fields=fields,
        can_edit=can_edit, invalid_id=invalid_id, error=error,
        attempted=raw if error else "",
        saved=request.args.get("saved", type=int) if not error else None, value_types=VALUE_TYPES,
    ), 400 if error else 200
