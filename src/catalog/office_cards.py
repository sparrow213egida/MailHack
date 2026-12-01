import re
from io import BytesIO
from math import isfinite

from flask import Response, abort, g, redirect, render_template, request, url_for
from PIL import Image, ImageOps

from accounts.auth import begin_upload_write, get_db, validate_csrf
from models import AccessLevel
from catalog.configurable import catalog_choice, catalog_options
from catalog.office_filters import LABELS, OFFICE_CATALOG_SQL, OFFICE_STATUSES, TERRITORIES
from accounts.permissions import require_office


MAX_PHOTO_BYTES = 4 * 1024 * 1024
MAX_PHOTOS = 10
MAX_PLAN_BYTES = 4 * 1024 * 1024
MAX_PLAN_IMAGES = 10
CARD_EDITORS = (AccessLevel.MANAGER, AccessLevel.ADMINISTRATOR)


def normalize_photo(content):
    if len(content) > MAX_PHOTO_BYTES:
        abort(413, "Фото должно занимать не более 4 МиБ.")
    try:
        with Image.open(BytesIO(content), formats=["JPEG", "PNG", "WEBP"]) as image:
            if image.width * image.height > 16_000_000:
                abort(400, "Размер фото не должен превышать 16 мегапикселей.")
            photo = ImageOps.exif_transpose(image).convert("RGB")
            photo.thumbnail((1600, 1600))
            buffer = BytesIO()
            photo.save(buffer, format="JPEG", quality=85)
            return buffer.getvalue()
    except (OSError, ValueError, Image.DecompressionBombError):
        abort(400, "Загрузите корректное фото в формате JPEG, PNG или WebP.")


def office_card(office_id: str):
    require_office(office_id)
    conn = get_db()
    can_edit = g.identity["role"] in CARD_EDITORS
    if request.method != "GET":
        if not can_edit:
            abort(403)
        request.max_content_length = MAX_PHOTO_BYTES + 128 * 1024
        validate_csrf()
        address = request.form.get("address", "").strip()
        area = request.form.get("area_m2", type=float)
        floors = request.form.get("floors", type=int)
        hours = request.form.get("opening_hours", "").strip()
        responsible = request.form.get("responsible", "").strip()
        if not (1 <= len(address) <= 300
                and area is not None and isfinite(area) and 0 < area <= 1_000_000
                and floors is not None and 1 <= floors <= 300
                and 1 <= len(hours) <= 2000 and len(responsible) <= 4000):
            abort(400, "Проверьте адрес, площадь, этажность и режим работы.")
        removal_ids = request.form.getlist("remove_photo", type=int)
        upload = request.files.get("photo")
        photo = normalize_photo(upload.read(MAX_PHOTO_BYTES + 1)) if upload and upload.filename else None

        conn = begin_upload_write()
        require_office(office_id)
        if g.identity["role"] not in CARD_EDITORS:
            abort(403)
        current_traits = conn.execute("SELECT territory, status, catalog_type_id FROM office_cards WHERE office=?", (office_id,)).fetchone()
        territory = request.form.get("territory", current_traits["territory"] if current_traits else None) or None
        status = request.form.get("status", current_traits["status"] if current_traits else None) or None
        if (territory is not None and territory not in TERRITORIES) or (status is not None and status not in OFFICE_STATUSES):
            abort(400, "Выберите территорию и статус из списка.")
        type_id = current_traits["catalog_type_id"] if current_traits else None
        if "catalog_type_id" in request.form:
            type_id = catalog_choice(conn, "office_type", request.form["catalog_type_id"], type_id)
        with conn:
            # The legacy type column is required by older databases.
            conn.execute(
                """INSERT INTO office_cards(office,address,office_type,area_m2,floors,opening_hours,
                   responsible,territory,status,catalog_type_id) VALUES (?,?,'',?,?,?,?,?,?,?)
                   ON CONFLICT(office) DO UPDATE SET address=excluded.address,
                   area_m2=excluded.area_m2,
                   floors=excluded.floors, opening_hours=excluded.opening_hours,
                   responsible=excluded.responsible, territory=excluded.territory, status=excluded.status,
                   catalog_type_id=excluded.catalog_type_id""",
                (office_id, address, area, floors, hours, responsible, territory, status, type_id),
            )
            conn.executemany("DELETE FROM office_photos WHERE office=? AND id=?",
                             ((office_id, photo_id) for photo_id in removal_ids))
            if photo is not None:
                count = conn.execute("SELECT COUNT(*) FROM office_photos WHERE office=?",
                                     (office_id,)).fetchone()[0]
                if count >= MAX_PHOTOS:
                    abort(400, "На карточке может быть до 10 фото.")
                conn.execute("INSERT INTO office_photos(office, content) VALUES (?, ?)", (office_id, photo))
        return redirect(url_for("postal.office_card", office_id=office_id), code=303)

    office = conn.execute(OFFICE_CATALOG_SQL + " WHERE o.office=?", (office_id,)).fetchone()
    card = conn.execute(
        """SELECT c.*, entry.name AS catalog_type_name FROM office_cards c
           LEFT JOIN custom_catalog entry ON entry.id=c.catalog_type_id WHERE c.office=?""", (office_id,),
    ).fetchone()
    office_types = catalog_options(conn, "office_type", card["catalog_type_id"] if card else None) if can_edit else ()
    photos = conn.execute("SELECT id FROM office_photos WHERE office=? ORDER BY id", (office_id,)).fetchall()
    plan = conn.execute(
        "SELECT position, mime FROM office_plan_files WHERE office=? ORDER BY position", (office_id,),
    ).fetchall()
    return render_template("office_card.html", office_id=office_id, office=office, card=card,
                           can_edit=can_edit, photos=photos, plan=plan, labels=LABELS,
                           territories=TERRITORIES, statuses=OFFICE_STATUSES, office_types=office_types)


def save_office_plan(office_id):
    require_office(office_id)
    if g.identity["role"] not in CARD_EDITORS:
        abort(403)
    request.max_content_length = MAX_PLAN_BYTES + 128 * 1024
    validate_csrf()
    uploads = [file for file in request.files.getlist("plan") if file.filename]
    if not 1 <= len(uploads) <= MAX_PLAN_IMAGES:
        abort(400, "Выберите до 10 изображений плана или один PDF.")

    files = []
    remaining = MAX_PLAN_BYTES
    for upload in uploads:
        content = upload.read(remaining + 1)
        remaining -= len(content)
        if remaining < 0:
            abort(413, "Все файлы плана вместе должны занимать не больше 4 МиБ.")
        if content.startswith(b"%PDF-") or upload.filename.lower().endswith(".pdf"):
            if len(uploads) != 1:
                abort(400, "Загрузите один PDF или несколько изображений одним набором.")
            if not re.match(rb"%PDF-(?:1\.[0-7]|2\.0)[\r\n]", content) or not content.rstrip().endswith(b"%%EOF"):
                abort(400, "Не удалось прочитать PDF. Проверьте файл плана.")
            files.append(("application/pdf", content))
        else:
            files.append(("image/jpeg", normalize_photo(content)))

    conn = begin_upload_write()
    require_office(office_id)
    if g.identity["role"] not in CARD_EDITORS:
        abort(403)
    with conn:
        conn.execute("DELETE FROM office_plan_files WHERE office=?", (office_id,))
        conn.executemany(
            "INSERT INTO office_plan_files(office, position, mime, content) VALUES (?,?,?,?)",
            ((office_id, position, mime, content) for position, (mime, content) in enumerate(files, 1)),
        )
    return redirect(url_for("postal.office_card", office_id=office_id, plan_saved=1, _anchor="office-plan"), code=303)


def office_plan_file(office_id, position):
    require_office(office_id)
    row = get_db().execute(
        "SELECT mime, content FROM office_plan_files WHERE office=? AND position=?", (office_id, position),
    ).fetchone()
    if row is None:
        abort(404)
    headers = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
    if row["mime"] == "application/pdf":
        headers["Content-Disposition"] = 'attachment; filename="office-plan.pdf"'
    return Response(row["content"], mimetype=row["mime"], headers=headers)


def office_photo(office_id: str, photo_id: int):
    require_office(office_id)
    row = get_db().execute("SELECT content FROM office_photos WHERE office=? AND id=?",
                           (office_id, photo_id)).fetchone()
    if row is None:
        abort(404)
    return Response(row["content"], mimetype="image/jpeg",
                    headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})
