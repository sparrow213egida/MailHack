import re
from collections import defaultdict
from datetime import date, datetime, time

from flask import abort, g, redirect, render_template, request, url_for

from accounts.auth import get_db, validate_csrf
from accounts.permissions import require_office
from catalog.configurable import catalog_choice, catalog_options
from models import AccessLevel
from tasks.schedule import FIRST_YEAR, LAST_YEAR, MOSCOW, UNITS, WEEKDAYS, Period, Schedule, date_key, now


TASK_QUERY = """
    SELECT t.*, a.username AS assigned_name, c.username AS completed_name,
           s.first_at, s.interval, s.unit, d.id AS device_id, d.name AS device_name, kind.name AS work_type_name
    FROM tasks t
    LEFT JOIN task_schedules s ON s.task_id=t.id
    LEFT JOIN users a ON a.id=t.assignee
    LEFT JOIN users c ON c.id=t.completed_by
    LEFT JOIN device_tasks dt ON dt.task_id=t.id
    LEFT JOIN office_devices d ON d.id=dt.device_id
    LEFT JOIN custom_catalog kind ON kind.id=t.work_type_id
"""
OFFICE_TASK_QUERY = TASK_QUERY + " WHERE t.office=?"
DEVICE_EDITORS = (AccessLevel.MANAGER, AccessLevel.FACILITIES_SERVICE, AccessLevel.ADMINISTRATOR)


def parse_time(value):
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}", value):
        try:
            parsed = datetime.fromisoformat(value)
            if FIRST_YEAR <= parsed.year <= LAST_YEAR:
                return parsed
        except ValueError:
            pass
    abort(400, "Укажите корректные дату и время. В формате ДД.ММ.ГГГГ ЧЧ:ММ год должен содержать четыре цифры.")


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


def office_assignees(conn, office_id):
    return conn.execute(
        """SELECT id, username FROM users WHERE id IN (
               SELECT user_id FROM access_grants WHERE office=:office
               UNION SELECT user_id FROM facility_offices WHERE office=:office
           ) ORDER BY username""", {"office": office_id},
    ).fetchall()


def can_complete_task(task, actor):
    return (task["device_id"] is None or actor["role"] in DEVICE_EDITORS
            or actor["role"] == AccessLevel.BRANCH_EMPLOYEE
            or task["assignee"] == actor["user_id"])


def needs_completion_confirmation(task, actor):
    if task["assignee"] is not None:
        return task["assignee"] != actor["user_id"]
    return task["device_id"] is not None and actor["role"] != AccessLevel.FACILITIES_SERVICE


def can_reopen_task(task, actor, completed_by):
    return (completed_by is not None and can_complete_task(task, actor)
            and (completed_by == actor["user_id"] or actor["role"] in
                 (AccessLevel.MANAGER, AccessLevel.ADMINISTRATOR)))


def office_tasks(conn, office_id, order):
    return conn.execute(OFFICE_TASK_QUERY + order, (office_id,)).fetchall()


def create_task(conn, office_id, device_id=None):
    title = request.form.get("title", "").strip()
    description = request.form.get("description", "").strip()
    if len(title) > 120:
        abort(400, "Название должно содержать не больше 120 символов.")
    if device_id is not None and not title:
        abort(400, "Укажите название работы.")
    assignee_value = request.form.get("assignee", "").strip()
    assignee = request.form.get("assignee", type=int)
    if assignee_value and (assignee is None or not 0 < assignee < 2**63):
        abort(400, "Выберите исполнителя из списка.")
    if len(description) > 2000 or (device_id is None and not description):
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
        if device_id is None or request.form.get("interval"):
            interval = request.form.get("interval", type=int)
        if unit not in UNITS or interval is None or not 1 <= interval <= 9999:
            abort(400, "Выберите единицу повторения и интервал от 1 до 9999.")
        if not first_at:
            abort(400, "Укажите дату и время первого исполнения.")
    if re.fullmatch(r"[0-9]{2}\.[0-9]{2}\.[0-9]{4} [0-9]{2}:[0-9]{2}", first_at):
        date_text, time_text = first_at.split()
        day, month, year = date_text.split(".")
        first_at = f"{year}-{month}-{day}T{time_text}"
    if device_id is not None and not first_at:
        abort(400, "Укажите срок работы.")
    due = parse_time(first_at) if first_at else now()
    work_type_id = catalog_choice(conn, "work_type", request.form.get("work_type_id", ""))
    with conn:
        result = conn.execute(
            """INSERT INTO tasks(office, title, description, assignee, created_by, work_type_id)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (office_id, title, description, assignee, g.identity["user_id"], work_type_id),
        )
        conn.execute("INSERT INTO task_schedules(task_id, first_at, interval, unit) VALUES (?, ?, ?, ?)",
                     (result.lastrowid, date_key(due), interval, unit))
        if device_id is not None:
            conn.execute("INSERT INTO device_tasks(task_id, device_id) VALUES (?, ?)",
                         (result.lastrowid, device_id))
    return due


def task_occurrences(conn, office_id, period, tasks):
    start = datetime.combine(period.start, time.min)
    end = datetime.combine(period.end, time.min)
    completions = {
        (row["task_id"], row["occurrence_at"]): (row["username"], row["completed_at"], row["completed_by"])
        for row in conn.execute(
            """SELECT c.task_id, c.occurrence_at, u.username, c.completed_at, c.completed_by
               FROM task_occurrence_completions c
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
            completed, completed_at, completed_by = (
                completions.get((task["id"], date_key(due)), (None, None, None)) if task["unit"]
                else (task["completed_name"], task["completed_at"], task["completed_by"])
            )
            occurrences[task["id"]].append({
                "due": due, "key": date_key(due), "completed": completed, "completed_at": completed_at,
                "can_reopen": can_reopen_task(task, g.identity, completed_by),
            })
    return occurrences


def device_completion_history(conn, task_id, limit, offset=0):
    return conn.execute(
        """SELECT c.occurrence_at, c.completed_at, c.completed_by, u.username
           FROM task_occurrence_completions c JOIN users u ON u.id=c.completed_by
           WHERE c.task_id=?
           ORDER BY c.completed_at DESC, c.occurrence_at DESC
           LIMIT ? OFFSET ?""",
        (task_id, limit, offset),
    ).fetchall()


def next_pending_occurrence(conn, task):
    schedule = read_schedule(task)
    dates = schedule.between(schedule.first, datetime(LAST_YEAR + 1, 1, 1))
    due = next(dates, None)
    for row in conn.execute(
        "SELECT occurrence_at FROM task_occurrence_completions WHERE task_id=? ORDER BY occurrence_at",
        (task["id"],),
    ):
        if due is None or row["occurrence_at"] > date_key(due):
            break
        if row["occurrence_at"] == date_key(due):
            due = next(dates, None)
    return due


def device_journal_rows(conn, task, actor):
    due = next_pending_occurrence(conn, task)
    rows = [{"due": due, "key": date_key(due), "completed": None}] if due is not None else []
    for completion in device_completion_history(conn, task["id"], 3):
        rows.append({
            "due": datetime.fromisoformat(completion["occurrence_at"]),
            "key": completion["occurrence_at"],
            "completed": completion["username"],
            "completed_at": completion["completed_at"],
            "can_reopen": can_reopen_task(task, actor, completion["completed_by"]),
        })
    return rows


def device_work_history(office_id, entry_id):
    require_office(office_id)
    conn = get_db()
    task = conn.execute(OFFICE_TASK_QUERY + " AND t.id=?", (office_id, entry_id)).fetchone()
    if task is None or task["device_id"] is None or not task["unit"]:
        abort(404)
    page = request.args.get("page", 1, type=int)
    if not 1 <= page <= 2**31 - 1:
        abort(400, "Укажите корректный номер страницы.")
    page_size = 50
    rows = device_completion_history(conn, entry_id, page_size + 1, (page - 1) * page_size)
    return render_template(
        "device_work_history.html", office=office_id, task=task, page=page,
        rows=rows[:page_size], has_next=len(rows) > page_size,
    )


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
    tasks = office_tasks(conn, office_id, " ORDER BY t.id DESC")
    people = office_assignees(conn, office_id) if can_create else []
    recurring_devices = [task for task in tasks if task["unit"] and task["device_id"] is not None]
    recurring_tasks = [task for task in tasks if task["unit"] and task["device_id"] is None]
    occurrences = task_occurrences(conn, office_id, period, recurring_tasks) if recurring_tasks else {}
    occurrences.update({task["id"]: device_journal_rows(conn, task, g.identity) for task in recurring_devices})
    return render_template(
        "tasks.html", tasks=tasks, office=office_id, people=people, can_create=can_create,
        period=period, units=UNITS, occurrences=occurrences, show_period=bool(recurring_tasks),
        work_types=catalog_options(conn, "work_type") if can_create else (),
        can_complete={task["id"] for task in tasks if can_complete_task(task, g.identity)},
        confirm_other={task["id"] for task in tasks if needs_completion_confirmation(task, g.identity)},
        can_reopen={task["id"] for task in tasks if can_reopen_task(task, g.identity, task["completed_by"])},
    )


def task_calendar(office_id):
    require_office(office_id)
    conn = get_db()
    period = selected_period("month")
    tasks = office_tasks(conn, office_id, " ORDER BY t.id")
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


def require_scheduled_occurrence(schedule, timestamp):
    due = parse_time(timestamp)
    if schedule.at(schedule.from_index(due)) != due:
        abort(400, "Эта дата не входит в расписание задачи.")


def pending_occurrences(conn, task, selected):
    schedule = read_schedule(task)
    pending = []
    for timestamp in dict.fromkeys(selected):
        require_scheduled_occurrence(schedule, timestamp)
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
    task = conn.execute(OFFICE_TASK_QUERY + " AND t.id=?", (office_id, entry_id)).fetchone()
    if task is None:
        abort(404)
    if not can_complete_task(task, g.identity):
        abort(403)
    selected = request.form.getlist("occurrence_at")
    pending = pending_occurrences(conn, task, selected) if task["unit"] is not None else []
    if task["unit"] is None and selected:
        abort(400, "У разовой задачи только одна отметка выполнения.")
    completing_single = task["unit"] is None and task["completed_by"] is None
    if pending or completing_single:
        actor_id = g.identity["user_id"]
        completed_at = datetime.now(MOSCOW).replace(tzinfo=None).isoformat(timespec="microseconds")
        if needs_completion_confirmation(task, g.identity) and request.form.get("confirm_other") != "yes":
            abort(400, "Это чужая задача. Подтвердите выполнение в журнале.")
        with conn:
            if completing_single:
                conn.execute("""UPDATE tasks SET completed_by=?, completed_at=?
                                WHERE id=? AND office=? AND completed_by IS NULL""",
                             (actor_id, completed_at, entry_id, office_id))
            else:
                conn.executemany(
                    """INSERT INTO task_occurrence_completions(task_id, occurrence_at, completed_by, completed_at)
                       VALUES (?, ?, ?, ?) ON CONFLICT(task_id, occurrence_at) DO NOTHING""",
                    ((entry_id, timestamp, actor_id, completed_at) for timestamp in pending),
                )
    if request.form.get("return_to") == "inbox":
        return redirect(url_for("postal.inbox"), code=303)
    return redirect(url_for("postal.journal", office_id=office_id, view=period.view, date=period.selected,
                            _anchor=f"task-{entry_id}"), code=303)


def reopen_entry(office_id, entry_id):
    require_office(office_id)
    validate_csrf()
    period = selected_period("week")
    conn = get_db()
    task = conn.execute(OFFICE_TASK_QUERY + " AND t.id=?", (office_id, entry_id)).fetchone()
    if task is None:
        abort(404)
    if not can_complete_task(task, g.identity):
        abort(403)

    occurrence = request.form.get("occurrence_at", "")
    if task["unit"] is not None:
        require_scheduled_occurrence(read_schedule(task), occurrence)
        completion = conn.execute(
            """SELECT completed_by, completed_at FROM task_occurrence_completions
               WHERE task_id=? AND occurrence_at=?""", (entry_id, occurrence),
        ).fetchone()
    else:
        if occurrence:
            abort(400, "У разовой задачи только одна отметка выполнения.")
        completion = task

    if completion is not None and completion["completed_by"] is not None:
        if not can_reopen_task(task, g.identity, completion["completed_by"]):
            abort(403)
        if request.form.get("expected_completed_at") != (completion["completed_at"] or ""):
            abort(409, "Отметка выполнения изменилась. Откройте задачу заново.")
        with conn:
            if occurrence:
                conn.execute(
                    "DELETE FROM task_occurrence_completions WHERE task_id=? AND occurrence_at=?",
                    (entry_id, occurrence),
                )
            else:
                conn.execute("UPDATE tasks SET completed_by=NULL, completed_at=NULL WHERE id=?", (entry_id,))

    if request.form.get("return_to") == "completed":
        return redirect(url_for("postal.inbox", view="completed"), code=303)
    return redirect(url_for("postal.journal", office_id=office_id, view=period.view, date=period.selected,
                            _anchor=f"task-{entry_id}"), code=303)
