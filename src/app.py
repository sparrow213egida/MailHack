from contextlib import closing
import os
from pathlib import Path

import click
from flask import Flask
from werkzeug.middleware.proxy_fix import ProxyFix

from models import AccessLevel

from accounts.auth import auth

from database import DEFAULT_DATABASE_PATH, DEFAULT_METRICS_CSV, connect, import_office_catalog, init_db
from routes import api
from metering.meters import meter_api


def create_app(config: dict | None = None) -> Flask:
    app = Flask(__name__, template_folder="web/templates", static_folder="web/static")
    app.config.from_mapping(
        DATABASE=DEFAULT_DATABASE_PATH,
        OFFICE_CATALOG=DEFAULT_METRICS_CSV,
        AUTH_COOKIE_SECURE=os.environ.get("AUTH_COOKIE_SECURE") == "1",
        METER_API_KEY=os.environ.get("METER_API_KEY", ""),
        METER_API_OFFICES=os.environ.get("METER_API_OFFICES", ""),
    )
    if config:
        app.config.update(config)
    database_path = Path(app.config["DATABASE"])
    database_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(connect(database_path)) as connection:
        init_db(connection)
        if app.config['OFFICE_CATALOG'] is not None:
            import_office_catalog(connection, Path(app.config['OFFICE_CATALOG']))
    if os.environ.get("MAILHACK_BEHIND_GATEWAY") == "1":
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1)
    app.register_blueprint(auth)
    app.register_blueprint(api)
    app.register_blueprint(meter_api)

    @app.get("/healthz")
    def health():
        return "", 204

    @app.cli.command("bootstrap-admin")
    @click.argument("username")
    def bootstrap_admin(username):
        """Grant the first administrator role to an existing local account."""
        with closing(connect(database_path)) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            if conn.execute("SELECT 1 FROM access_grants WHERE role=?",
                            (AccessLevel.ADMINISTRATOR,)).fetchone():
                raise click.ClickException("Администратор уже назначен.")
            user = conn.execute("SELECT id FROM users WHERE username=?", (username,)).fetchone()
            if user is None:
                raise click.ClickException("Сначала зарегистрируйте пользователя.")
            conn.execute("INSERT INTO access_grants(user_id,role) VALUES (?,?)",
                         (user["id"], AccessLevel.ADMINISTRATOR))
        click.echo("Доступ администратора назначен.")

    @app.errorhandler(NotImplementedError)
    def handle_stub(error: NotImplementedError) -> tuple[dict[str, str], int]:
        return {"message": "Этот раздел пока не реализован"}, 501

    return app


if __name__ == "__main__":
    create_app().run()