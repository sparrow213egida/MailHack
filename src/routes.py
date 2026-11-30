from urllib.parse import urlencode

from flask import Blueprint, Response, abort, g, redirect, request

from accounts import permissions
from accounts.access import dashboard_scope
from analytics import analytics_import
from catalog import catalog_admin, office_cards
from catalog.office_filters import OFFICE_FILTERS
from metering import meters, tariffs
from tasks import task_views

api = Blueprint("postal", __name__)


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
api.add_url_rule("/offices/<office_id>/journal/<int:entry_id>/complete",
                 view_func=task_views.complete_entry, methods=["POST"])
api.add_url_rule("/offices/<office_id>/calendar", view_func=task_views.task_calendar)


@api.get("/inbox")
def inbox() -> Response:
    """Входящие сообщения и напоминания."""
    raise NotImplementedError