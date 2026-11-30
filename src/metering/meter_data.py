import json
import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from flask import abort

OFFICE_TOTAL_METER = "office-total"
FIELDS = ("meter_id", "resource", "kind", "period_start", "measured_at", "value")
KINDS = {"reading": "Накопительное показание", "consumption": "Расход за период"}
RESOURCES = {
    "electricity": ("Электроэнергия", "кВт·ч"),
    "cold_water": ("Холодная вода", "м³"),
    "hot_water": ("Горячая вода", "м³"),
    "heating": ("Тепло", "Гкал"),
    "gas": ("Газ", "м³"),
}
READING_FIELDS = ", ".join(("id", *FIELDS, "revision", "deleted"))


def parse_timestamp(raw):
    try:
        value = str(raw or "").strip()
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:\d{2})?", value):
            raise ValueError
        timestamp = datetime.fromisoformat(value)
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=timezone.utc)
        return timestamp.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    except (ValueError, OverflowError):
        raise ValueError("Укажите дату и время в формате ГГГГ-ММ-ДДTЧЧ:ММ (UTC) или с часовым поясом.") from None


def parse_reading(data):
    meter_id = str(data.get("meter_id") or "").strip()
    resource = str(data.get("resource") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", meter_id):
        raise ValueError("Номер счётчика должен содержать от 1 до 64 латинских букв, цифр, точек, дефисов или подчёркиваний. Первый символ — буква или цифра.")
    if resource not in RESOURCES:
        raise ValueError("Выберите допустимый ресурс.")
    kind = str(data.get("kind") or "").strip()
    if kind not in KINDS:
        raise ValueError("Выберите показание счётчика или расход за период.")
    timestamp = parse_timestamp(data.get("measured_at"))
    period = data.get("period_start")
    if kind == "consumption":
        period_start = parse_timestamp(period)
        if period_start >= timestamp:
            raise ValueError("Начало периода должно быть раньше конца.")
    elif period:
        raise ValueError("Для показания счётчика оставьте начало периода пустым.")
    else:
        period_start = ""
    try:
        raw_value = str(data.get("value") if data.get("value") is not None else "").strip().replace(",", ".")
        if not raw_value or len(raw_value) > 32:
            raise InvalidOperation
        value = Decimal(raw_value)
        if not value.is_finite() or not 0 <= value <= 10**15 or value.as_tuple().exponent < -6:
            raise InvalidOperation
        value_text = "0" if not value else format(value.normalize(), "f")
    except InvalidOperation:
        raise ValueError("Введите неотрицательное число до 10¹⁵, с точностью до шести знаков после запятой.") from None
    return dict(zip(FIELDS, (meter_id, resource, kind, period_start, timestamp, value_text)))


def reading_by_id(conn, office, reading_id):
    row = conn.execute(
        f"SELECT {READING_FIELDS} FROM meter_readings WHERE office=? AND id=?",
        (office, reading_id),
    ).fetchone()
    if row is None:
        abort(404)
    return row


def find_reading(conn, office, data):
    return conn.execute(
        f"""SELECT {READING_FIELDS} FROM meter_readings
            WHERE office=? AND meter_id=? AND resource=? AND kind=? AND period_start=? AND measured_at=?""",
        (office, *(data[field] for field in FIELDS if field != "value")),
    ).fetchone()


def save_reading(conn, office, data, actor_id, action, previous=None, *, deleted=False):
    old = {field: previous[field] for field in FIELDS} if previous else None
    if old is not None:
        old["deleted"] = bool(previous["deleted"])
    snapshot = {**data, "deleted": deleted}
    if old == snapshot:
        return False
    values = tuple(data[field] for field in FIELDS)
    if previous is None:
        reading_id = conn.execute(
            "INSERT INTO meter_readings(office,meter_id,resource,kind,period_start,measured_at,value,revision) VALUES (?,?,?,?,?,?,?,1)",
            (office, *values),
        ).lastrowid
        revision = 1
    else:
        reading_id = previous["id"]
        revision = previous["revision"] + 1
        conn.execute(
            """UPDATE meter_readings SET meter_id=?,resource=?,kind=?,period_start=?,
               measured_at=?,value=?,revision=?,deleted=? WHERE id=?""",
            (*values, revision, deleted, reading_id),
        )
    conn.execute(
        """INSERT INTO meter_reading_history(reading_id,revision,actor_id,changed_at,action,before_json,after_json)
           VALUES (?,?,?,?,?,?,?)""",
        (reading_id, revision, actor_id, datetime.now(timezone.utc).isoformat(timespec="seconds"), action,
         json.dumps(old) if old is not None else None, json.dumps(snapshot)),
    )
    return True
