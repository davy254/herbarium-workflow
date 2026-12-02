"""Authentication helpers: password hashing, login tokens (JWT), user queries.

Accounts are created by an admin. There is no public sign-up.
"""
import datetime
import functools
import os

import jwt
from flask import g, jsonify, request
from werkzeug.security import check_password_hash, generate_password_hash

from db import get_conn

TOKEN_HOURS = 12
MIN_PASSWORD_LENGTH = 8
VALID_ROLES = ("admin", "member")

# Used to waste the same time on unknown emails as on real ones,
# so an attacker cannot discover which emails exist by timing.
DUMMY_HASH = generate_password_hash("not-a-real-password")

_PUBLIC_COLUMNS = "id, email, name, role, is_active, created_at"


class DuplicateEmail(Exception):
    """Raised when an account with that email already exists."""


class AuthConfigError(Exception):
    """Raised when JWT_SECRET is missing or too short."""


# ─── Passwords ──────────────────────────────────────────────────────────────
def hash_password(password: str) -> str:
    return generate_password_hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    return check_password_hash(password_hash, password)


# ─── Tokens ─────────────────────────────────────────────────────────────────
def _secret() -> str:
    secret = os.environ.get("JWT_SECRET", "")
    if len(secret) < 32:
        raise AuthConfigError("JWT_SECRET is missing or shorter than 32 characters")
    return secret


def create_token(user) -> str:
    now = datetime.datetime.now(datetime.timezone.utc)
    payload = {
        "sub": str(user["id"]),
        "iat": now,
        "exp": now + datetime.timedelta(hours=TOKEN_HOURS),
    }
    return jwt.encode(payload, _secret(), algorithm="HS256")


def public_user(user) -> dict:
    """The safe-to-send version of a user row (never includes the password hash)."""
    created = user.get("created_at")
    return {
        "id": str(user["id"]),
        "email": user["email"],
        "name": user["name"],
        "role": user["role"],
        "is_active": user["is_active"],
        "created_at": created.isoformat() if hasattr(created, "isoformat") else created,
    }


# ─── User queries (kept small so they are easy to find and to test) ─────────
def find_user_by_email(email: str):
    with get_conn() as conn:
        return conn.execute(
            f"SELECT {_PUBLIC_COLUMNS}, password_hash FROM users WHERE lower(email) = lower(%s)",
            (email,),
        ).fetchone()


def find_user_by_id(user_id):
    with get_conn() as conn:
        return conn.execute(
            f"SELECT {_PUBLIC_COLUMNS}, password_hash FROM users WHERE id = %s::uuid",
            (str(user_id),),
        ).fetchone()


def list_users():
    with get_conn() as conn:
        return conn.execute(
            f"SELECT {_PUBLIC_COLUMNS} FROM users ORDER BY created_at"
        ).fetchall()


def insert_user(email: str, name: str, password_hash: str, role: str):
    try:
        with get_conn() as conn:
            return conn.execute(
                f"""INSERT INTO users (email, name, password_hash, role)
                    VALUES (%s, %s, %s, %s) RETURNING {_PUBLIC_COLUMNS}""",
                (email, name, password_hash, role),
            ).fetchone()
    except Exception as e:
        if getattr(e, "sqlstate", None) == "23505":  # unique_violation
            raise DuplicateEmail() from e
        raise


def update_user(user_id, fields: dict):
    """Update only whitelisted columns. Returns the updated row, or None if not found."""
    allowed = {"name", "role", "is_active", "password_hash"}
    cols = [c for c in fields if c in allowed]
    if not cols:
        return None
    set_sql = ", ".join(f"{c} = %s" for c in cols)
    values = [fields[c] for c in cols] + [str(user_id)]
    with get_conn() as conn:
        return conn.execute(
            f"UPDATE users SET {set_sql} WHERE id = %s::uuid RETURNING {_PUBLIC_COLUMNS}",
            values,
        ).fetchone()


# ─── Checking who is calling ────────────────────────────────────────────────
def authenticate():
    """Return (user, None) if the request carries a valid login token,
    otherwise (None, error_response)."""
    header = request.headers.get("Authorization", "")
    if not header.startswith("Bearer "):
        return None, (jsonify({"error": "Login required"}), 401)
    token = header[7:].strip()

    try:
        claims = jwt.decode(
            token, _secret(), algorithms=["HS256"], options={"require": ["exp", "sub"]}
        )
    except AuthConfigError:
        return None, (jsonify({"error": "Server login is not configured"}), 500)
    except jwt.ExpiredSignatureError:
        return None, (jsonify({"error": "Session expired, please log in again"}), 401)
    except jwt.PyJWTError:
        return None, (jsonify({"error": "Invalid login token"}), 401)

    # Look the user up on every request so a disabled account loses access at once.
    user = find_user_by_id(claims["sub"])
    if not user or not user["is_active"]:
        return None, (jsonify({"error": "Account not found or disabled"}), 401)
    return user, None


def login_required(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        user, err = authenticate()
        if err:
            return err
        g.user = user
        return fn(*args, **kwargs)
    return wrapper


def admin_required(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        user, err = authenticate()
        if err:
            return err
        if user["role"] != "admin":
            return jsonify({"error": "Admin access required"}), 403
        g.user = user
        return fn(*args, **kwargs)
    return wrapper
