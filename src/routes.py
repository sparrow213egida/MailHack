from flask import Blueprint, Response

api = Blueprint("postal", __name__)


@api.route("/login", methods=["GET", "POST"])
def login() -> Response:
    raise NotImplementedError


@api.route("/profile", methods=["GET", "PATCH"])
def profile() -> Response:
    raise NotImplementedError


@api.get("/")
def choose_office() -> Response:
    """Выбор отделения или переход к общей статистике."""
    raise NotImplementedError


@api.get("/dashboard")
def network_dashboard() -> Response:
    """Статистика по отделениям с фильтрами по городу и типу."""
    raise NotImplementedError


@api.get("/offices/<int:office_id>/dashboard")
def office_dashboard(office_id: int) -> Response:
    raise NotImplementedError


@api.route("/offices/<int:office_id>", methods=["GET", "PATCH"])
def office_card(office_id: int) -> Response:
    """Карточка отделения. Изменение параметров доступно администратору."""
    raise NotImplementedError


@api.route("/offices/<int:office_id>/usage", methods=["GET", "POST"])
def resource_usage(office_id: int) -> Response:
    """История расхода ресурсов и добавление записи."""
    raise NotImplementedError


@api.route("/offices/<int:office_id>/journal", methods=["GET", "POST"])
def journal(office_id: int) -> Response:
    """Журналы и графики. Выбор дня, просмотр и добавление записей."""
    raise NotImplementedError


@api.post("/offices/<int:office_id>/journal/<int:entry_id>/complete")
def complete_entry(office_id: int, entry_id: int) -> Response:
    raise NotImplementedError


@api.get("/inbox")
def inbox() -> Response:
    """Входящие сообщения и напоминания."""
    raise NotImplementedError