import csv
import json
import re
from collections import defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal
from io import StringIO
from math import isfinite

from catalog.office_filters import OFFICE_CATALOG_SQL, OFFICE_ID_HELP, OFFICE_ID_PATTERN
from metering.meter_data import OFFICE_TOTAL_METER
from metering.tariff_schedule import effective_tariff, tariff_changes


RESOURCE_COLUMNS = {
    "electricity": "электроэнергии",
    "heating": "тепла",
    "cold_water": "холодной воды",
    "hot_water": "горячей воды",
    "gas": "газа",
}
LEGACY_FIELDS = {
    "Кол-во посетителей", "Площадь участка", "Городское или сельское", "Открытые и закрытые",
}
MAX_MONTHLY_IMPORT_ROWS = 10_000
MIN_ANALYTICS_YEAR = 1678
MAX_ANALYTICS_YEAR = 2261


def usage_column(resource):
    return f"Кол-во {RESOURCE_COLUMNS[resource]}"


def tariff_column(resource):
    return f"Стоимость {RESOURCE_COLUMNS[resource]} в регионе"


def legacy_number(value):
    value = (value or "").strip().replace(" ", "").replace("\u00a0", "").replace(",", ".")
    if not value:
        return None
    try:
        number = float(value)
    except ValueError:
        raise ValueError("Вместо числа указано другое значение. Проверьте расход, тариф, площадь и число посетителей.") from None
    if not isfinite(number) or not 0 <= number <= 10**15:
        raise ValueError("Значения расхода, тарифа, площади и посетителей должны быть конечными неотрицательными числами.")
    return number


def parse_monthly_csv(content):
    text = content.decode("utf-8-sig")
    header_line = text.partition("\n")[0]
    delimiter = ";" if ";" in header_line else ","
    reader = csv.DictReader(StringIO(text, newline=""), delimiter=delimiter, strict=True)
    header = reader.fieldnames or []
    if len(header) != len(set(header)) or not {"id", "Дата замера", "Регион"}.issubset(header):
        raise ValueError("В CSV нужны уникальные заголовки id, Дата замера и Регион.")
    resources = [resource for resource in RESOURCE_COLUMNS if usage_column(resource) in header]
    if not resources:
        raise ValueError("В CSV нет колонок расхода из исходного формата.")
    entries = {}
    office_regions = {}
    for number, row in enumerate(reader, 2):
        if number > MAX_MONTHLY_IMPORT_ROWS + 1:
            raise ValueError(f"В одном CSV допускается до {MAX_MONTHLY_IMPORT_ROWS} строк.")
        try:
            if None in row:
                raise ValueError("В строке есть лишние столбцы.")
            office = (row["id"] or "").strip()
            region = (row["Регион"] or "").strip()
            if not re.fullmatch(OFFICE_ID_PATTERN, office):
                raise ValueError(f"Проверьте ID отделения. {OFFICE_ID_HELP}")
            if not 1 <= len(region) <= 128 or not region.isprintable():
                raise ValueError("Некорректный регион.")
            if office_regions.setdefault(office, region) != region:
                raise ValueError(f"Для отделения {office} указано несколько регионов.")
            date_text = (row["Дата замера"] or "").strip()
            try:
                measured = date.fromisoformat(date_text)
            except ValueError:
                try:
                    measured = datetime.strptime(date_text, "%d.%m.%Y").date()
                except ValueError:
                    raise ValueError("Укажите дату замера в формате ГГГГ-ММ-ДД или ДД.ММ.ГГГГ.") from None
            month = measured.replace(day=1).isoformat()
            if (office, month) in entries:
                raise ValueError("Повторяются отделение и месяц.")
            payload = {field: row.get(field) for field in LEGACY_FIELDS}
            for field in ("Городское или сельское", "Открытые и закрытые"):
                payload[field] = (payload[field] or "").strip().casefold() or None
            for field in ("Площадь участка", "Кол-во посетителей"):
                payload[field] = legacy_number(payload[field])
            for resource in resources:
                for field in (usage_column(resource), tariff_column(resource)):
                    payload[field] = legacy_number(row.get(field))
            if all(payload[usage_column(resource)] is None for resource in resources):
                raise ValueError("Нет ни одного значения расхода.")
            entries[office, month] = payload
        except ValueError as error:
            raise ValueError(f"Строка {number}. {error}") from error
    if not entries:
        raise ValueError("В CSV нет данных.")
    return office_regions, entries


def office_catalog(conn):
    return {row["office"]: dict(row) for row in conn.execute(OFFICE_CATALOG_SQL)}


def scoped_office_ids(catalog, scope, requested_office):
    kind, value = scope
    if kind == "all":
        allowed = set(catalog)
    elif kind == "region":
        allowed = {office for office, item in catalog.items() if item["region"] == value}
    elif kind == "office":
        allowed = {value} & catalog.keys()
    elif kind == "offices":
        allowed = set(value) & catalog.keys()
    else:
        allowed = set()
    return allowed & {requested_office} if requested_office is not None else allowed


def uncovered(start, end, covered):
    cursor = start
    for left, right in covered:
        if right <= cursor:
            continue
        if left >= end:
            break
        if cursor < left:
            yield cursor, left
        cursor = max(cursor, right)
        if cursor >= end:
            return
    if cursor < end:
        yield cursor, end


def cover_interval(covered, start, end):
    # Keep a sorted, non-overlapping union so later intervals only fill gaps.
    merged = []
    for left, right in sorted([*covered, (start, end)]):
        if merged and left <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(right, merged[-1][1]))
        else:
            merged.append((left, right))
    return merged


def accumulate_months(totals, start, end, full_duration, value):
    while start < end:
        if start.year == 9999 and start.month == 12:
            boundary = end
        else:
            year, month = divmod(start.year * 12 + start.month, 12)
            boundary = min(end, datetime(year, month + 1, 1, tzinfo=timezone.utc))
        month_key = start.date().replace(day=1).isoformat()
        totals[month_key] += value * ((boundary - start).total_seconds() / full_duration)
        start = boundary


def meter_date_supported(row):
    # Meter storage uses fixed-width ISO UTC timestamps. Leave older records in the journal.
    first = row["period_start"] or row["measured_at"]
    return MIN_ANALYTICS_YEAR <= int(first[:4]) <= int(row["measured_at"][:4]) <= MAX_ANALYTICS_YEAR


def measured_months(rows, suppressed=()):
    totals = defaultdict(float)
    covered = list(suppressed)
    explicit = sorted((row for row in rows if row["kind"] == "consumption"),
                      key=lambda row: (row["measured_at"], row["id"]), reverse=True)
    for row in explicit:
        start = datetime.fromisoformat(row["period_start"])
        end = datetime.fromisoformat(row["measured_at"])
        for left, right in uncovered(start, end, covered):
            accumulate_months(totals, left, right, (end - start).total_seconds(), float(row["value"]))
        covered = cover_interval(covered, start, end)
    readings = sorted((row for row in rows if row["kind"] == "reading"), key=lambda row: row["measured_at"])
    for previous, row in zip(readings, readings[1:]):
        increase = Decimal(row["value"]) - Decimal(previous["value"])
        if increase < 0:
            continue
        start = datetime.fromisoformat(previous["measured_at"])
        end = datetime.fromisoformat(row["measured_at"])
        for left, right in uncovered(start, end, covered):
            accumulate_months(totals, left, right, (end - start).total_seconds(), float(increase))
        covered = cover_interval(covered, start, end)
    return totals, covered


def active_meter_rows(conn, allowed):
    return [
        row for row in conn.execute(
            """SELECT id, office, meter_id, resource, kind, period_start, measured_at, value
               FROM meter_readings WHERE deleted=0 ORDER BY measured_at DESC, id DESC"""
        )
        if row["office"] in allowed and row["resource"] in RESOURCE_COLUMNS
    ] if allowed else []


def real_data_rows(conn, allowed, readings):
    if not allowed:
        return []
    months = {
        (row["office"], row["month"]): json.loads(row["payload"])
        for row in conn.execute("SELECT office, month, payload FROM dashboard_monthly_import")
        if row["office"] in allowed
    }
    meters = defaultdict(lambda: defaultdict(list))
    for row in readings:
        if meter_date_supported(row):
            meters[row["office"], row["resource"]][row["meter_id"]].append(row)
    for (office, resource), by_meter in meters.items():
        totals, aggregate_periods = measured_months(by_meter.pop(OFFICE_TOTAL_METER, ()))
        for rows in by_meter.values():
            individual, _ = measured_months(rows, suppressed=aggregate_periods)
            for month, value in individual.items():
                totals[month] += value
        for month, value in totals.items():
            data = months.setdefault((office, month), {})
            data[usage_column(resource)] = value
            data.setdefault(tariff_column(resource), None)
    changes = tariff_changes(conn, allowed)
    for (office, month), data in months.items():
        for resource in RESOURCE_COLUMNS:
            if data.get(usage_column(resource)) is None:
                continue
            _, rate = effective_tariff(changes.get((office, resource), ()), month)
            if rate is not None:
                data[tariff_column(resource)] = float(rate)
    # The journal contributes a monthly total only when its periods cover every day.
    for attendance in conn.execute(
        """SELECT office, date(start_date, 'start of month') AS month, SUM(visitor_count) AS total
           FROM office_attendance GROUP BY office, month
           HAVING SUM(julianday(end_date) - julianday(start_date) + 1)
                  = julianday(date(month, '+1 month')) - julianday(month)"""
    ):
        data = months.get((attendance["office"], attendance["month"]))
        if data is not None:
            data["Кол-во посетителей"] = attendance["total"]
    return [{"id": office, "Дата замера": month, **data} for (office, month), data in months.items()]
