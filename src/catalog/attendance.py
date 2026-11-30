from datetime import date

from flask import abort, g, redirect, render_template, request, url_for

from accounts.auth import get_db, validate_csrf
from accounts.permissions import require_office
from analytics.analytics_data import MAX_ANALYTICS_YEAR, MIN_ANALYTICS_YEAR
from metering.meters import WRITERS


def office_attendance(office_id):
    require_office(office_id)
    conn = get_db()
    can_edit = g.identity["role"] in WRITERS
    error = None
    status = 200
    values = {}
    if request.method == "POST":
        if not can_edit:
            abort(403)
        validate_csrf()
        values = {field: request.form.get(field, "") for field in ("start_date", "end_date", "visitor_count")}
        try:
            start = date.fromisoformat(values["start_date"])
            end = date.fromisoformat(values["end_date"])
        except ValueError:
            error = "Укажите корректные даты начала и конца периода."
        count = request.form.get("visitor_count", type=int)
        if error is None:
            if not (MIN_ANALYTICS_YEAR <= start.year <= MAX_ANALYTICS_YEAR
                    and start <= end and (start.year, start.month) == (end.year, end.month)):
                error = "Укажите период в пределах одного календарного месяца. Конец должен быть не раньше начала."
            elif count is None or not 0 <= count <= 1_000_000_000:
                error = "Укажите целое число посетителей от 0 до 1 000 000 000."
        if error is None:
            overlap = conn.execute(
                """SELECT 1 FROM office_attendance
                   WHERE office=? AND start_date<=? AND end_date>=?
                     AND NOT (start_date=? AND end_date=?)""",
                (office_id, end.isoformat(), start.isoformat(), start.isoformat(), end.isoformat()),
            ).fetchone()
            if overlap:
                error = "Период пересекается с другой записью. Для исправления количества укажите те же даты, что и в исходной записи."
                status = 409
            else:
                with conn:
                    conn.execute(
                        """INSERT INTO office_attendance(office, start_date, end_date, visitor_count)
                           VALUES (?, ?, ?, ?)
                           ON CONFLICT(office, start_date, end_date)
                           DO UPDATE SET visitor_count=excluded.visitor_count""",
                        (office_id, start.isoformat(), end.isoformat(), count),
                    )
                return redirect(url_for("postal.office_attendance", office_id=office_id), code=303)
        if status == 200:
            status = 400

    records = conn.execute(
        """SELECT start_date, end_date, visitor_count FROM office_attendance
           WHERE office=? ORDER BY start_date DESC, end_date DESC""", (office_id,),
    ).fetchall()
    return render_template(
        "attendance.html", office_id=office_id, can_edit=can_edit, records=records,
        error=error, values=values, min_date=f"{MIN_ANALYTICS_YEAR}-01-01",
        max_date=f"{MAX_ANALYTICS_YEAR}-12-31",
    ), status
