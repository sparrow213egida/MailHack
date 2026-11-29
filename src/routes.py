from urllib.parse import urlencode

from flask import Blueprint, Response, abort, g, redirect, request

import permissions
from access import dashboard_scope
from models import AccessLevel

api = Blueprint("postal", __name__)


@api.route("/profile", methods=["GET", "PATCH"])
def profile() -> Response:
    raise NotImplementedError


@api.get("/")
def choose_office() -> Response:
    return permissions.home()


api.add_url_rule("/access", view_func=permissions.manage_access, methods=["POST"])
api.add_url_rule("/access/offices", view_func=permissions.add_office, methods=["POST"])


@api.get("/dashboard")
def network_dashboard() -> Response:
    if not dashboard_scope(g.identity):
        abort(403)
    return redirect("/analytics/")


@api.get("/offices/<office_id>/dashboard")
def office_dashboard(office_id: str) -> Response:
    permissions.require_office(office_id)
    if not dashboard_scope(g.identity):
        abort(403)
    return redirect("/analytics/?" + urlencode({"office": office_id}))


@api.route("/offices/<office_id>", methods=["GET", "PATCH"])
def office_card(office_id: str) -> Response:
    permissions.require_office(office_id)
    if request.method == "PATCH" and g.identity["role"] != AccessLevel.ADMINISTRATOR:
        abort(403)
    raise NotImplementedError


@api.route("/offices/<office_id>/usage", methods=["GET", "POST"])
def resource_usage(office_id: str) -> Response:
    permissions.require_office(office_id)
    if not dashboard_scope(g.identity) or (request.method == "POST" and g.identity["role"] != AccessLevel.ADMINISTRATOR):
        abort(403)
    raise NotImplementedError


api.add_url_rule("/offices/<office_id>/journal", view_func=permissions.journal, methods=["GET", "POST"])


api.add_url_rule("/offices/<office_id>/journal/<int:entry_id>/complete", view_func=permissions.complete_entry, methods=["POST"])


@api.get("/inbox")
def inbox() -> Response:
    """Входящие сообщения и напоминания."""
    raise NotImplementedError