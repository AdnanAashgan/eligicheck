"""Users, password hashing, sessions and role checks."""
from __future__ import annotations

import hashlib
import hmac
import secrets
import time

from . import config, db
from .audit import ApiError

_ITERATIONS = 200_000


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), _ITERATIONS).hex()
    return f"pbkdf2${_ITERATIONS}${salt}${digest}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, iterations, salt, digest = stored.split("$")
    except ValueError:
        return False
    check = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), int(iterations)).hex()
    return hmac.compare_digest(check, digest)


def create_user(username: str, password: str, role: str, full_name: str = "", external_id: str | None = None,
                budget_usd: float | None = None) -> int:
    if role not in ("applicant", "admin"):
        raise ApiError(400, "INVALID_ROLE", "Role must be 'applicant' or 'admin'.")
    if not username or len(password) < 6:
        raise ApiError(400, "INVALID_USER", "Username is required and password must be at least 6 characters.")
    if db.query_one("SELECT id FROM users WHERE username = ?", (username,)):
        raise ApiError(409, "USER_EXISTS", f"User '{username}' already exists.")
    cur = db.execute(
        "INSERT INTO users(username, password_hash, role, full_name, external_id, budget_usd, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            username,
            hash_password(password),
            role,
            full_name,
            external_id,
            config.DEFAULT_USER_BUDGET_USD if budget_usd is None else float(budget_usd),
            db.now_iso(),
        ),
    )
    return cur.lastrowid


def login(username: str, password: str) -> dict:
    user = db.query_one("SELECT * FROM users WHERE username = ?", (username,))
    if not user or not verify_password(password, user["password_hash"]):
        raise ApiError(401, "LOGIN_FAILED", "Wrong username or password.")
    token = secrets.token_urlsafe(32)
    db.execute(
        "INSERT INTO sessions(token, user_id, expires_at) VALUES (?, ?, ?)",
        (token, user["id"], time.time() + config.SESSION_HOURS * 3600),
    )
    return {"token": token, "user": public_user(user)}


def user_from_token(token: str | None) -> dict:
    if not token:
        raise ApiError(401, "NOT_LOGGED_IN", "Please log in.")
    row = db.query_one(
        "SELECT u.* FROM sessions s JOIN users u ON u.id = s.user_id WHERE s.token = ? AND s.expires_at > ?",
        (token, time.time()),
    )
    if not row:
        raise ApiError(401, "SESSION_EXPIRED", "Session expired. Please log in again.")
    return row


def require_admin(user: dict) -> None:
    if user["role"] != "admin":
        raise ApiError(403, "FORBIDDEN", "Only an admin can do this.")


def public_user(user: dict) -> dict:
    return {
        "id": user["id"],
        "username": user["username"],
        "role": user["role"],
        "full_name": user["full_name"],
        "external_id": user["external_id"],
        "budget_usd": user["budget_usd"],
    }
