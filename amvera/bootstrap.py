import os
import subprocess
import sys
from contextlib import closing

from app import create_app
from database import connect
from models import AccessLevel


def main():
    login = os.environ["MAILHACK_BOOTSTRAP_ADMIN"]
    app = create_app()
    with closing(connect(app.config["DATABASE"])) as connection:
        existing_admin = connection.execute(
            "SELECT 1 FROM access_grants WHERE role = ?", (AccessLevel.ADMINISTRATOR,)
        ).fetchone()
    if existing_admin:
        print("MailHack: первый администратор уже назначен.")
        return

    subprocess.run([sys.executable, "-m", "flask", "--app", "app", "bootstrap-admin", "--", login], check=True)


if __name__ == "__main__":
    main()
