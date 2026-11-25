from contextlib import closing
import os
from pathlib import Path

from flask import Flask

from auth import auth

from database import DEFAULT_DATABASE_PATH, connect, init_db
from routes import api


def create_app(config: dict | None = None) -> Flask:
    app = Flask(__name__, template_folder="web/templates", static_folder="web/static")
    app.config.from_mapping(
        DATABASE=DEFAULT_DATABASE_PATH,
        AUTH_COOKIE_SECURE=os.environ.get("AUTH_COOKIE_SECURE") == "1",
    )
    if config:
        app.config.update(config)
    database_path = Path(app.config["DATABASE"])
    database_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(connect(database_path)) as connection:
        init_db(connection)
    app.register_blueprint(auth)
    app.register_blueprint(api)

    @app.errorhandler(NotImplementedError)
    def handle_stub(error: NotImplementedError) -> tuple[dict[str, str], int]:
        return {"message": "Этот раздел пока не реализован"}, 501

    return app


if __name__ == "__main__":
    create_app().run()