from urllib.parse import urlencode

from flask import Blueprint, Response, abort, g, redirect, render_template, request, url_for

from accounts import permissions
from accounts.access import dashboard_scope
from analytics import analytics_import
from catalog import attendance, catalog_admin, configurable, devices, office_cards
from catalog.office_filters import OFFICE_FILTERS
from metering import meters, tariffs
from tasks import reminders, task_views

api = Blueprint("postal", __name__)
api.app_context_processor(reminders.reminder_nav)


CABINET_ERROR_FORMS = {
    "postal.add_region": ("region", ("name",)),
    "postal.add_office": ("office", ("office", "region")),
    "postal.manage_access": ("access", ("username",)),
    "postal.import_monthly": ("monthly-import", ()),
}
ERROR_RETURN_VIEWS = {
    "postal.journal": ("journal", ("office_id",)),
    "postal.complete_entry": ("journal", ("office_id",)),
    "postal.reopen_entry": ("journal", ("office_id",)),
    "postal.device_work_history": ("journal", ("office_id",)),
    "postal.task_calendar": ("task_calendar", ("office_id",)),
    "postal.office_card": ("office_card", ("office_id",)),
    "postal.save_office_plan": ("office_card", ("office_id",)),
    "postal.office_devices": ("office_devices", ("office_id",)),
    "postal.device_card": ("device_card", ("office_id", "device_id")),
    "postal.add_device_work": ("device_card", ("office_id", "device_id")),
    "postal.delete_device": ("device_card", ("office_id", "device_id")),
    "postal.office_attendance": ("office_attendance", ("office_id",)),
    "postal.office_custom_data": ("office_custom_data", ("office_id",)),
    "postal.export_office_custom_data": ("office_custom_data", ("office_id",)),
    "postal.catalog_settings": ("catalog_settings", ()),
    "postal.delete_office": ("office_card", ("office_id",)),
    "postal.office_tariffs": ("office_tariffs", ("office_id",)),
    "postal.resource_usage": ("resource_usage", ("office_id",)),
    "postal.import_meter_readings": ("resource_usage", ("office_id",)),
    "postal.meter_reading": ("meter_reading", ("office_id", "reading_id")),
    "postal.delete_meter_reading": ("meter_reading", ("office_id", "reading_id")),
    "postal.rollback_meter_reading": ("meter_reading", ("office_id", "reading_id")),
}
ERROR_MESSAGES = {
    400: "Проверьте заполненные поля и повторите действие.",
    403: "У вашей роли нет доступа к этой странице или действию. Если доступ должен быть, откройте нужный раздел заново из личного кабинета.",
    404: "Страница или запись не найдена.",
    409: "Данные уже изменились. Откройте страницу заново и проверьте актуальные значения.",
    413: "Файл слишком большой для загрузки.",
}


@api.errorhandler(400)
@api.errorhandler(403)
@api.errorhandler(404)
@api.errorhandler(409)
@api.errorhandler(413)
def show_request_error(error):
    custom_message = error.description if error.description != type(error).description else None
    message = custom_message or ERROR_MESSAGES[error.code]
    cabinet_form = CABINET_ERROR_FORMS.get(request.endpoint)
    if cabinet_form and (error.code in (400, 409, 413) or error.code == 403 and custom_message):
        section, fields = cabinet_form
        values = {field: request.form.get(field, "") for field in fields} if error.code != 413 else {}
        return permissions.home(message, section, values), error.code

    if request.method == "POST" and error.code in (400, 409, 413) and request.endpoint in (
        "postal.resource_usage", "postal.import_meter_readings",
    ):
        import_error = request.endpoint == "postal.import_meter_readings"
        form_values = {} if import_error or error.code == 413 else {
            field: request.form.get(field, "")
            for field in ("resource", "kind", "period_start", "measured_at", "value")
        }
        return meters.render_meter_journal(
            request.view_args["office_id"], form_error=message, import_error=import_error,
            form_values=form_values,
        ), error.code

    endpoint, keys = ERROR_RETURN_VIEWS.get(request.endpoint, ("choose_office", ()))
    if error.code in (403, 404):
        endpoint, keys = "choose_office", ()
    back_url = url_for(f"postal.{endpoint}", **{key: request.view_args[key] for key in keys})
    return render_template("request_error.html", message=message, back_url=back_url), error.code


@api.route("/profile", methods=["GET", "PATCH"])
def profile() -> Response:
    raise NotImplementedError


@api.get("/")
def choose_office() -> Response:
    return permissions.home()


api.add_url_rule("/access", view_func=permissions.manage_access, methods=["POST"])
api.add_url_rule("/access/offices", view_func=permissions.add_office, methods=["POST"])
api.add_url_rule("/access/regions", view_func=permissions.add_region, methods=["POST"])
api.add_url_rule("/access/regions/delete", view_func=catalog_admin.delete_region, methods=["GET", "POST"])
api.add_url_rule("/offices/<office_id>/delete", view_func=catalog_admin.delete_office, methods=["GET", "POST"])
api.add_url_rule("/dashboard/import", view_func=analytics_import.import_monthly, methods=["POST"])


@api.get("/dashboard")
def network_dashboard() -> Response:
    if not dashboard_scope(g.identity):
        abort(403)
    filters = {key: request.args[key] for key in ("office", *(item[0] for item in OFFICE_FILTERS))
               if request.args.get(key)}
    return redirect("/analytics/?" + urlencode(filters) if filters else "/analytics/")


@api.get("/offices/<office_id>/dashboard")
def office_dashboard(office_id: str) -> Response:
    permissions.require_office(office_id)
    if not dashboard_scope(g.identity):
        abort(403)
    params = {"office": office_id}
    if request.args.get("source") == "real":
        params["source"] = "real"
    return redirect("/analytics/?" + urlencode(params))


api.add_url_rule("/offices/<office_id>", view_func=office_cards.office_card, methods=["GET", "POST", "PATCH"])
api.add_url_rule("/offices/<office_id>/photos/<int:photo_id>", view_func=office_cards.office_photo)
api.add_url_rule("/offices/<office_id>/plan", view_func=office_cards.save_office_plan, methods=["POST"])
api.add_url_rule("/offices/<office_id>/plan/<int:position>", view_func=office_cards.office_plan_file)
api.add_url_rule("/offices/<office_id>/devices", view_func=devices.office_devices, methods=["GET", "POST"])
api.add_url_rule("/offices/<office_id>/devices/<int:device_id>", view_func=devices.device_card, methods=["GET", "POST"])
api.add_url_rule("/offices/<office_id>/devices/<int:device_id>/work", view_func=devices.add_device_work, methods=["POST"])
api.add_url_rule("/offices/<office_id>/devices/<int:device_id>/delete", view_func=devices.delete_device, methods=["GET", "POST"])


api.add_url_rule("/offices/<office_id>/attendance", view_func=attendance.office_attendance, methods=["GET", "POST"])
api.add_url_rule("/offices/<office_id>/custom-data", view_func=configurable.office_custom_data, methods=["GET", "POST"])
api.add_url_rule("/offices/<office_id>/custom-data/export/<file_type>", view_func=configurable.export_office_custom_data)
api.add_url_rule("/catalog", view_func=configurable.catalog_settings, methods=["GET", "POST"])
api.add_url_rule("/offices/<office_id>/tariffs", view_func=tariffs.office_tariffs, methods=["GET", "POST"])
api.add_url_rule("/offices/<office_id>/usage", view_func=meters.resource_usage, methods=["GET", "POST"])
api.add_url_rule("/offices/<office_id>/usage/import", view_func=meters.import_meter_readings, methods=["POST"])
api.add_url_rule("/offices/<office_id>/usage/export/<file_type>", view_func=meters.export_meter_readings)
api.add_url_rule("/offices/<office_id>/usage/<int:reading_id>", view_func=meters.meter_reading, methods=["GET", "POST"])
api.add_url_rule("/offices/<office_id>/usage/<int:reading_id>/delete",
                 view_func=meters.delete_meter_reading, methods=["POST"])
api.add_url_rule("/offices/<office_id>/usage/<int:reading_id>/rollback/<int:revision>",
                 view_func=meters.rollback_meter_reading, methods=["POST"])


api.add_url_rule("/offices/<office_id>/journal", view_func=task_views.journal, methods=["GET", "POST"])
api.add_url_rule("/offices/<office_id>/journal/<int:entry_id>/history", view_func=task_views.device_work_history)
api.add_url_rule("/offices/<office_id>/journal/<int:entry_id>/complete",
                 view_func=task_views.complete_entry, methods=["POST"])
api.add_url_rule("/offices/<office_id>/journal/<int:entry_id>/reopen",
                 view_func=task_views.reopen_entry, methods=["POST"])
api.add_url_rule("/offices/<office_id>/calendar", view_func=task_views.task_calendar)


api.add_url_rule("/inbox", view_func=reminders.inbox)
api.add_url_rule("/inbox/notifications", view_func=reminders.notifications, methods=["GET", "POST"])
