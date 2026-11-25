from flask import Flask

from database import DEFAULT_DATABASE_PATH
from routes import api


def create_app() -> Flask:
    app = Flask(__name__)
    app.config["DATABASE"] = DEFAULT_DATABASE_PATH
    app.register_blueprint(api)

    @app.errorhandler(NotImplementedError)
    def handle_stub(error: NotImplementedError) -> tuple[dict[str, str], int]:
        return {"message": "Этот раздел пока не реализован"}, 501

    return app


if __name__ == "__main__":
    create_app().run()