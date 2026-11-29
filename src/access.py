import hashlib
import time

from models import AccessLevel


COOKIE = "mailhack_session"
ROLE_NAMES = {
    AccessLevel.BRANCH_EMPLOYEE: "Сотрудник отделения",
    AccessLevel.MANAGER: "Руководитель",
    AccessLevel.FACILITIES_SERVICE: "Служба эксплуатации",
    AccessLevel.REGIONAL_MANAGER: "Региональный менеджер",
    AccessLevel.ADMINISTRATOR: "Администратор",
}


def token_digest(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def session_identity(conn, token):
    if not token:
        return None
    return conn.execute(
        """SELECT s.digest, s.csrf, u.id AS user_id, u.username,
                  a.role, a.office, COALESCE(o.region, a.region) AS region
           FROM auth_sessions s LEFT JOIN users u ON u.id = s.user_id
           LEFT JOIN access_grants a ON a.user_id = u.id
           LEFT JOIN access_offices o ON o.office = a.office
           WHERE s.digest = ? AND s.expires > ?""",
        (token_digest(token), int(time.time())),
    ).fetchone()


def dashboard_scope(identity):
    if identity is None:
        return None
    role = identity["role"]
    if role == AccessLevel.ADMINISTRATOR:
        return ("all", "")
    if role == AccessLevel.REGIONAL_MANAGER and identity["region"]:
        return ("region", identity["region"])
    if role in (AccessLevel.MANAGER, AccessLevel.FACILITIES_SERVICE) and identity["office"]:
        return ("office", identity["office"])
    return None
