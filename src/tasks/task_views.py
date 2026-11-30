import re
from collections import defaultdict
from datetime import date, datetime, time

from flask import abort, g, redirect, render_template, request, url_for

from accounts.auth import get_db, validate_csrf
from accounts.permissions import require_office
from models import AccessLevel
from tasks.schedule import FIRST_YEAR, LAST_YEAR, UNITS, WEEKDAYS, Period, Schedule, date_key, now


TASK_QUERY = """
    SELECT t.*, a.username AS assigned_name, c.username AS completed_name,
           s.first_at, s.interval, s.unit
    FROM tasks t
    LEFT JOIN task_schedules s ON s.task_id=t.id
    LEFT JOIN users a ON a.id=t.assignee
    LEFT JOIN users c ON c.id=t.completed_by
    WHERE t.office=?
"""


def parse_time(value):
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}", value):
        try:
            parsed = datetime.fromisoformat(value)
            if FIRST_YEAR <= parsed.year <= LAST_YEAR:
                return parsed
        except ValueError:
            pass
    abort(400, "Укажите корректные дату и время.")


def selected_period(default_view):
    view = request.args.get("view", default_view)
    raw_date = request.args.get("date")
    if view not in ("month", "week"):
        abort(400, "Выберите месяц или неделю.")
    if raw_date is None:
        return Period(view, now().date())
    if re.fullmatch(r"[0-9]{2}\.[0-9]{2}\.[0-9]{4}", raw_date):
        day, month, year = raw_date.split(".")
        raw_date = f"{year}-{month}-{day}"
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", raw_date):
        abort(400, "Укажите корректную дату календаря.")
    try:
        selected = date.fromisoformat(raw_date)
    except ValueError:
        abort(400, "Укажите корректную дату календаря.")
    if not FIRST_YEAR <= selected.year <= LAST_YEAR:
        abort(400, "Дата календаря вне допустимого диапазона.")
    return Period(view, selected)


def read_schedule(task):
    return Schedule(datetime.fromisoformat(task["first_at"]), task["interval"], task["unit"])


def create_task(conn, office_id):
    title = request.form.get("title", "").strip()
    description = request.form.get("description", "").strip()
    if len(title) > 120:
        abort(400, "Название должно содержать не больше 120 символов.")
    assignee_value = request.form.get("assignee", "").strip()
    assignee = request.form.get("assignee", type=int)
    if assignee_value and (assignee is None or not 0 < assignee < 2**63):
        abort(400, "Выберите исполнителя из списка.")
    if not 1 <= len(description) <= 2000:
        abort(400, "Описание должно содержать от 1 до 2000 символов.")
    if assignee is not None and not conn.execute(
        """SELECT 1 FROM access_grants WHERE user_id=:user AND office=:office
           UNION ALL SELECT 1 FROM facility_offices WHERE user_id=:user AND office=:office""",
        {"user": assignee, "office": office_id},
    ).fetchone():
        abort(400, "Исполнитель должен быть из этого отделения.")
    unit = request.form.get("unit") or None
    first_at = request.form.get("first_at", "")
    interval = 1
    if unit is not None:
        interval = request.form.get("interval", type=int)
        if unit not in UNITS or interval is None or not 1 <= interval <= 9999:
            abort(400, "Выберите единицу повторения и интервал от 1 до 9999.")
        if not first_at:
            abort(400, "Укажите дату и время первого исполнения.")
    if re.fullmatch(r"[0-9]{2}\.[0-9]{2}\.[0-9]{4} [0-9]{2}:[0-9]{2}", first_at):
        date_text, time_text = first_at.split()
        day, month, year = date_text.split(".")
        first_at = f"{year}-{month}-{day}T{time_text}"
    due = parse_time(first_at) if first_at else now()
    with conn:
        result = conn.execute(
            "INSERT INTO tasks(office, title, description, assignee, created_by) VALUES (?, ?, ?, ?, ?)",
            (office_id, title, description, assignee, g.identity["user_id"]),
        )
        conn.execute("INSERT INTO task_schedules(task_id, first_at, interval, unit) VALUES (?, ?, ?, ?)",
                     (result.lastrowid, date_key(due), interval, unit))
    return due


def task_occurrences(conn, office_id, period, tasks):
    start = datetime.combine(period.start, time.min)
    end = datetime.combine(period.end, time.min)
    completions = {
        (row["task_id"], row["occurrence_at"]): row["username"]
        for row in conn.execute(
            """SELECT c.task_id, c.occurrence_at, u.username FROM task_occurrence_completions c
               JOIN tasks t ON t.id=c.task_id JOIN users u ON u.id=c.completed_by
               WHERE t.office=? AND c.occurrence_at>=? AND c.occurrence_at<?""",
            (office_id, date_key(start), date_key(end)),
        )
    }
    occurrences = defaultdict(list)
    for task in tasks:
        if task["first_at"] is None:
            continue
        for due in read_schedule(task).between(start, end):
            completed = (completions.get((task["id"], date_key(due))) if task["unit"]
                         else task["completed_name"])
            occurrences[task["id"]].append({"due": due, "key": date_key(due), "completed": completed})
    return occurrences


def journal(office_id):
    require_office(office_id)
    conn = get_db()
    can_create = g.identity["role"] != AccessLevel.BRANCH_EMPLOYEE
    period = selected_period("week")
    if request.method == "POST":
        validate_csrf()
        if not can_create:
            abort(403)
        due = create_task(conn, office_id)
        return redirect(url_for("postal.journal", office_id=office_id, view=period.view, date=due.date()), code=303)
    tasks = conn.execute(TASK_QUERY + " ORDER BY t.id DESC", (office_id,)).fetchall()
    people = conn.execute(
        """SELECT id, username FROM users WHERE id IN (
               SELECT user_id FROM access_grants WHERE office=:office
               UNION SELECT user_id FROM facility_offices WHERE office=:office
           ) ORDER BY username""", {"office": office_id},
    ).fetchall() if can_create else []
    return render_template(
        "tasks.html", tasks=tasks, office=office_id, people=people, can_create=can_create,
        period=period, units=UNITS, occurrences=task_occurrences(conn, office_id, period, tasks),
    )


def task_calendar(office_id):
    require_office(office_id)
    conn = get_db()
    period = selected_period("month")
    tasks = conn.execute(TASK_QUERY + " ORDER BY t.id", (office_id,)).fetchall()
    occurrences = task_occurrences(conn, office_id, period, tasks)
    entries = defaultdict(list)
    for task in tasks:
        for occurrence in occurrences.get(task["id"], ()):
            entries[occurrence["due"].date()].append((task, occurrence))
    for day_entries in entries.values():
        day_entries.sort(key=lambda entry: entry[1]["due"])
    return render_template(
        "task_calendar.html", office=office_id, period=period, entries=entries,
        weekdays=WEEKDAYS, undated=[task for task in tasks if task["first_at"] is None],
    )


def pending_occurrences(conn, task, selected):
    schedule = read_schedule(task)
    pending = []
    for timestamp in dict.fromkeys(selected):
        due = parse_time(timestamp)
        if schedule.at(schedule.from_index(due)) != due:
            abort(400, "Эта дата не входит в расписание задачи.")
        if not conn.execute(
            "SELECT 1 FROM task_occurrence_completions WHERE task_id=? AND occurrence_at=?",
            (task["id"], timestamp),
        ).fetchone():
            pending.append(timestamp)
    return pending


def complete_entry(office_id, entry_id):
    require_office(office_id)
    validate_csrf()
    period = selected_period("week")
    conn = get_db()
    task = conn.execute(TASK_QUERY + " AND t.id=?", (office_id, entry_id)).fetchone()
    if task is None:
        abort(404)
    selected = request.form.getlist("occurrence_at")
    pending = pending_occurrences(conn, task, selected) if task["unit"] is not None else []
    if task["unit"] is None and selected:
        abort(400, "У разовой задачи только одна отметка выполнения.")
    completing_single = task["unit"] is None and task["completed_by"] is None
    if pending or completing_single:
        actor_id = g.identity["user_id"]
        if task["assignee"] not in (None, actor_id) and request.form.get("confirm_other") != "yes":
            abort(400, "Это чужая задача. Подтвердите выполнение в журнале.")
        with conn:
            if completing_single:
                conn.execute("UPDATE tasks SET completed_by=? WHERE id=? AND office=? AND completed_by IS NULL",
                             (actor_id, entry_id, office_id))
            else:
                conn.executemany(
                    """INSERT INTO task_occurrence_completions(task_id, occurrence_at, completed_by)
                       VALUES (?, ?, ?) ON CONFLICT(task_id, occurrence_at) DO NOTHING""",
                    ((entry_id, timestamp, actor_id) for timestamp in pending),
                )
    return redirect(url_for("postal.journal", office_id=office_id, view=period.view, date=period.selected,
                            _anchor=f"task-{entry_id}"), code=303)
