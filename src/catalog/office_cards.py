from io import BytesIO
from math import isfinite

from flask import Response, abort, g, redirect, render_template, request, url_for
from PIL import Image, ImageOps

from accounts.auth import begin_upload_write, get_db, validate_csrf
from models import AccessLevel
from catalog.office_filters import LABELS, OFFICE_CATALOG_SQL, OFFICE_STATUSES, TERRITORIES
from accounts.permissions import require_office


MAX_PHOTO_BYTES = 4 * 1024 * 1024
MAX_PHOTOS = 10


def normalize_photo(upload):
    content = upload.read(MAX_PHOTO_BYTES + 1)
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
    can_edit = g.identity["role"] in (AccessLevel.MANAGER, AccessLevel.ADMINISTRATOR)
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
        photo = normalize_photo(upload) if upload and upload.filename else None

        conn = begin_upload_write()
        require_office(office_id)
        if g.identity["role"] not in (AccessLevel.MANAGER, AccessLevel.ADMINISTRATOR):
            abort(403)
        current_traits = conn.execute("SELECT territory, status FROM office_cards WHERE office=?", (office_id,)).fetchone()
        territory = request.form.get("territory", current_traits["territory"] if current_traits else None) or None
        status = request.form.get("status", current_traits["status"] if current_traits else None) or None
        if (territory is not None and territory not in TERRITORIES) or (status is not None and status not in OFFICE_STATUSES):
            abort(400, "Выберите территорию и статус из списка.")
        with conn:
            # The legacy type column is required by older databases.
            conn.execute(
                """INSERT INTO office_cards(office,address,office_type,area_m2,floors,opening_hours,
                   responsible,territory,status) VALUES (?,?,'',?,?,?,?,?,?)
                   ON CONFLICT(office) DO UPDATE SET address=excluded.address,
                   area_m2=excluded.area_m2,
                   floors=excluded.floors, opening_hours=excluded.opening_hours,
                   responsible=excluded.responsible, territory=excluded.territory, status=excluded.status""",
                (office_id, address, area, floors, hours, responsible, territory, status),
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
    card = conn.execute("SELECT * FROM office_cards WHERE office=?", (office_id,)).fetchone()
    photos = conn.execute("SELECT id FROM office_photos WHERE office=? ORDER BY id", (office_id,)).fetchall()
    return render_template("office_card.html", office_id=office_id, office=office, card=card,
                           can_edit=can_edit, photos=photos, labels=LABELS,
                           territories=TERRITORIES, statuses=OFFICE_STATUSES)


def office_photo(office_id: str, photo_id: int):
    require_office(office_id)
    row = get_db().execute("SELECT content FROM office_photos WHERE office=? AND id=?",
                           (office_id, photo_id)).fetchone()
    if row is None:
        abort(404)
    return Response(row["content"], mimetype="image/jpeg",
                    headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})
