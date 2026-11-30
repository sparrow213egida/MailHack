import csv
import json

from flask import abort, g, render_template, request

from analytics.analytics_data import parse_monthly_csv
from accounts.auth import begin_upload_write, validate_csrf
from models import AccessLevel


MAX_CSV_BYTES = 4 * 1024 * 1024
MONTHLY_IMPORT_ROLES = {AccessLevel.ADMINISTRATOR, AccessLevel.REGIONAL_MANAGER}


def import_monthly():
    actor = g.identity
    if actor["role"] not in MONTHLY_IMPORT_ROLES:
        abort(403)
    request.max_content_length = MAX_CSV_BYTES + 128 * 1024
    validate_csrf()
    upload = request.files.get("file")
    if upload is None or not upload.filename or not upload.filename.lower().endswith(".csv"):
        abort(400, "Выберите CSV в исходном формате дашборда.")
    content = upload.read(MAX_CSV_BYTES + 1)
    if len(content) > MAX_CSV_BYTES:
        abort(413, "CSV должен занимать не более 4 МиБ.")
    try:
        office_regions, entries = parse_monthly_csv(content)
    except UnicodeError:
        abort(400, "CSV должен быть в UTF-8.")
    except csv.Error:
        abort(400, "Не удалось прочитать CSV. Проверьте разделители и кавычки по примеру файла.")
    except ValueError as error:
        abort(400, str(error))

    payloads = [(office, month, json.dumps(payload, ensure_ascii=False))
                for (office, month), payload in entries.items()]
    conn = begin_upload_write()
    actor = g.identity
    if actor["role"] not in MONTHLY_IMPORT_ROLES:
        abort(403)
    with conn:
        for office, region in office_regions.items():
            registered = conn.execute("SELECT region FROM access_offices WHERE office = ?", (office,)).fetchone()
            if actor["role"] == AccessLevel.REGIONAL_MANAGER and (
                not registered or registered["region"] != actor["region"] or region != actor["region"]
            ):
                abort(403, "Загрузите только строки зарегистрированных отделений своего региона. Файл не сохранён.")
            deleted = conn.execute(
                """SELECT 1 FROM deleted_offices WHERE office=?
                   UNION ALL SELECT 1 FROM deleted_regions WHERE name=?""",
                (office, region),
            ).fetchone()
            if deleted:
                abort(409, f"Отделение {office} или его регион удалены. Администратор может добавить их заново.")
            if registered and registered["region"] != region:
                abort(409, f"Регион отделения {office} отличается от региона в справочнике.")
        if actor["role"] == AccessLevel.ADMINISTRATOR:
            conn.executemany(
                "INSERT OR IGNORE INTO regions(name) VALUES (?)",
                ((name,) for name in set(office_regions.values())),
            )
            conn.executemany("INSERT OR IGNORE INTO access_offices(office,region) VALUES (?,?)",
                             office_regions.items())
        conn.executemany(
            """INSERT INTO dashboard_monthly_import(office,month,payload) VALUES (?,?,?)
               ON CONFLICT(office,month) DO UPDATE SET payload=excluded.payload""",
            payloads,
        )
    return render_template("analytics_imported.html", months=len(entries), offices=len(office_regions))
