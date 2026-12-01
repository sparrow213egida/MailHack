import json
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from itertools import islice

from flask import g, render_template, request, url_for

from accounts.auth import get_db, validate_csrf
from accounts.permissions import OFFICE_ROLES, visible_offices
from models import AccessLevel as Role
from tasks.schedule import MOSCOW, Schedule, date_key, now
from tasks.task_views import (
    TASK_QUERY, can_complete_task, can_reopen_task, needs_completion_confirmation, read_schedule,
)


MAX_OCCURRENCES_PER_GROUP = 50


@dataclass(frozen=True)
class Reminder:
    office: str
    title: str
    url: str
    due: datetime | None
    detail: str = ""
    task_id: int | None = None
    occurrence: str | None = None
    completed_by: str | None = None
    completed_at: datetime | None = None
    completion_version: str = ""
    notification_key: str = ""
    confirm_other: bool = False


def task_is_relevant(task, actor):
    if task["assignee"] == actor["user_id"]:
        return True
    if task["device_id"] is not None:
        return (actor["role"] == Role.MANAGER
                or task["assignee"] is None and actor["role"] == Role.FACILITIES_SERVICE
                or task["created_by"] == actor["user_id"] and actor["role"] == Role.ADMINISTRATOR)
    return task["assignee"] is None and (actor["role"] in OFFICE_ROLES or task["created_by"] == actor["user_id"])


def relevant_tasks(conn, office_ids, actor, *, include_history=False):
    own_completions = {
        row["task_id"] for row in conn.execute(
            "SELECT DISTINCT task_id FROM task_occurrence_completions WHERE completed_by=?", (actor["user_id"],),
        )
    } if include_history else set()
    return [
        task for task in conn.execute(
            TASK_QUERY + " WHERE t.office IN (SELECT value FROM json_each(?))",
            (json.dumps(office_ids),),
        ) if task_is_relevant(task, actor) or (
            include_history and (task["completed_by"] == actor["user_id"] or task["id"] in own_completions)
        )
    ]


def task_link(task, day):
    return url_for("postal.journal", office_id=task["office"], date=day, _anchor=f"task-{task['id']}")


def task_reminders(conn, tasks, actor, current, tomorrow, horizon):
    completed = defaultdict(set)
    recurring_ids = [task["id"] for task in tasks if task["unit"]]
    if recurring_ids:
        for row in conn.execute(
            """SELECT task_id, occurrence_at FROM task_occurrence_completions
               WHERE task_id IN (SELECT value FROM json_each(?)) AND occurrence_at < ?""",
            (json.dumps(recurring_ids), date_key(horizon)),
        ):
            completed[row["task_id"]].add(row["occurrence_at"])

    for task in tasks:
        if task["unit"]:
            schedule = read_schedule(task)
            windows = ((schedule.first, current), (current, tomorrow), (tomorrow, horizon))
            dates = [
                due
                for start, end in windows if start < end
                for due in islice(
                    (scheduled for scheduled in schedule.between(start, end)
                     if date_key(scheduled) not in completed[task["id"]]),
                    MAX_OCCURRENCES_PER_GROUP,
                )
            ]
        elif task["completed_by"] is None:
            dates = [datetime.fromisoformat(task["first_at"]) if task["first_at"] else None]
        else:
            continue

        can_complete = can_complete_task(task, actor)
        for due in dates:
            if due is not None and due >= horizon:
                continue
            occurrence = date_key(due) if task["unit"] else None
            key = f"task:{task['id']}"
            if occurrence is not None:
                key += f":{occurrence}"
            yield Reminder(
                task["office"], task["title"] or task["description"], task_link(task, (due or current).date()), due,
                task["device_name"] or "", task["id"] if can_complete else None,
                occurrence, notification_key=key,
                confirm_other=needs_completion_confirmation(task, actor),
            )


def completed_tasks(conn, tasks, current, actor):
    recurring = {task["id"]: task for task in tasks if task["unit"]}
    rows = conn.execute(
        """SELECT c.task_id, c.occurrence_at, c.completed_at, c.completed_by, u.username
           FROM task_occurrence_completions c JOIN users u ON u.id=c.completed_by
           WHERE c.task_id IN (SELECT value FROM json_each(?))""",
        (json.dumps(list(recurring)),),
    )
    entries = [
        (recurring[row["task_id"]], row["occurrence_at"], row["username"], row["completed_at"], row["completed_by"])
        for row in rows
    ]
    entries.extend(
        (task, task["first_at"], task["completed_name"], task["completed_at"], task["completed_by"])
        for task in tasks if task["unit"] is None and task["completed_by"] is not None
    )
    for task, due, name, finished, completed_by in entries:
        if completed_by != actor["user_id"] and not task_is_relevant(task, actor):
            continue
        deadline = datetime.fromisoformat(due) if due else None
        yield Reminder(
            task["office"], task["title"] or task["description"],
            task_link(task, (deadline or current).date()), deadline, task["device_name"] or "",
            task_id=task["id"] if can_reopen_task(task, actor, completed_by) else None,
            occurrence=due if task["unit"] else None,
            completed_by=name, completed_at=datetime.fromisoformat(finished) if finished else None,
            completion_version=finished or "",
        )


def reporting_reminders(conn, offices, horizon, show_completed):
    active = [office["office"] for office in offices if office["status"] != "закрытое"]
    if not active:
        return
    scope = json.dumps(active)
    first_months = conn.execute(
        "SELECT office, first_month FROM office_reporting_start WHERE office IN (SELECT value FROM json_each(?))",
        (scope,),
    ).fetchall()
    if not first_months:
        return
    first_month = min(row["first_month"] for row in first_months)
    utc_start = (datetime.fromisoformat(first_month).replace(tzinfo=MOSCOW)
                 .astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"))
    readings = {
        (row["office"], row["month"])
        for row in conn.execute(
            """SELECT DISTINCT office, date(measured_at, '+3 hours', 'start of month') AS month
               FROM meter_readings
               WHERE office IN (SELECT value FROM json_each(?))
                 AND kind='reading' AND deleted=0 AND measured_at>=?""",
            (scope, utc_start),
        )
    }
    attendance = {
        (row["office"], row["month"])
        for row in conn.execute(
            """SELECT office, date(start_date, 'start of month') AS month
               FROM office_attendance
               WHERE office IN (SELECT value FROM json_each(?)) AND start_date>=?
               GROUP BY office, month
               HAVING SUM(julianday(end_date) - julianday(start_date) + 1)
                      = julianday(date(month, '+1 month')) - julianday(month)""",
            (scope, first_month),
        )
    }

    kinds = (
        (readings, "Показания счётчиков" if show_completed else "Сдать показания счётчиков", "postal.resource_usage"),
        (attendance, "Посещаемость" if show_completed else "Внести посещаемость", "postal.office_attendance"),
    )
    for row in first_months:
        office = row["office"]
        start = datetime.fromisoformat(row["first_month"])
        schedule = Schedule(start, unit="months")
        for index, month in enumerate(schedule.between(start, horizon)):
            due = schedule.at(index + 1) - timedelta(minutes=1)
            if due >= horizon:
                break
            for completed, title, endpoint in kinds:
                if ((office, month.date().isoformat()) in completed) == show_completed:
                    yield Reminder(
                        office, title, url_for(endpoint, office_id=office), due,
                        f"За {month.strftime('%m.%Y')}",
                        notification_key=f"report:{office}:{month.date()}:{endpoint}",
                    )


def current_reminders(current):
    if "current_reminders" not in g:
        actor = g.identity
        conn = get_db()
        tomorrow = datetime.combine(current.date() + timedelta(days=1), time.min)
        horizon = tomorrow + timedelta(days=7)
        offices = visible_offices()
        tasks = relevant_tasks(conn, [office["office"] for office in offices], actor)
        items = list(task_reminders(conn, tasks, actor, current, tomorrow, horizon))
        if actor["role"] in OFFICE_ROLES:
            items.extend(reporting_reminders(conn, offices, horizon, show_completed=False))
        g.current_reminders = items
    return g.current_reminders


def has_unread(conn, items, user_id):
    keys = {item.notification_key for item in items}
    if not keys:
        return False
    viewed = conn.execute(
        """SELECT COUNT(*) FROM task_reminder_seen
           WHERE user_id=? AND reminder_key IN (SELECT value FROM json_each(?))""",
        (user_id, json.dumps(sorted(keys))),
    ).fetchone()[0]
    return viewed < len(keys)


def reminder_nav():
    actor = g.get("identity")
    unread = bool(actor and actor["user_id"] and has_unread(get_db(), current_reminders(now()), actor["user_id"]))
    return {"has_unread_tasks": unread}


def notifications():
    if request.method == "POST":
        validate_csrf()
    conn = get_db()
    user_id = g.identity["user_id"]
    items = current_reminders(now())
    if request.method == "POST":
        rendered_keys = set(request.form.getlist("key"))
        with conn:
            conn.executemany(
                """INSERT INTO task_reminder_seen(user_id, office, reminder_key)
                   VALUES (?, ?, ?) ON CONFLICT(user_id, reminder_key) DO NOTHING""",
                ((user_id, item.office, item.notification_key) for item in items
                 if item.notification_key in rendered_keys),
            )
    return {"unread": has_unread(conn, items, user_id)}, 200, {"Cache-Control": "no-store"}


def inbox():
    actor = g.identity
    conn = get_db()
    current = now()
    tomorrow = datetime.combine(current.date() + timedelta(days=1), time.min)
    show_completed = request.args.get("view") == "completed"
    if show_completed:
        offices = visible_offices()
        tasks = relevant_tasks(conn, [office["office"] for office in offices], actor, include_history=True)
        items = list(completed_tasks(conn, tasks, current, actor))
        if actor["role"] in OFFICE_ROLES:
            month_start = datetime.combine(current.date().replace(day=1), time.min)
            next_month = Schedule(month_start, unit="months").at(1)
            items.extend(reporting_reminders(conn, offices, next_month, show_completed=True))
        items.sort(key=lambda item: item.completed_at or item.due or datetime.min, reverse=True)
        return render_template("inbox.html", groups={"Выполненное": items}, current=current,
                               has_items=bool(items), show_completed=True)

    items = current_reminders(current)

    groups = {
        "Просрочено": [], "Сегодня": [], "Скоро": [], "Без срока": [],
    }
    for item in sorted(items, key=lambda item: (item.due or datetime.max, item.office, item.title)):
        if item.due is None:
            groups["Без срока"].append(item)
        elif item.due < current:
            groups["Просрочено"].append(item)
        elif item.due < tomorrow:
            groups["Сегодня"].append(item)
        else:
            groups["Скоро"].append(item)
    return render_template("inbox.html", groups=groups, current=current,
                           has_items=bool(items), show_completed=False)
