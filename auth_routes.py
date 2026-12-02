"""HTTP endpoints for login and for admins managing team accounts."""
from flask import Blueprint, current_app, g, jsonify, request

from auth import (
    DUMMY_HASH, MIN_PASSWORD_LENGTH, VALID_ROLES, AuthConfigError, DuplicateEmail,
    admin_required, create_token, find_user_by_email, hash_password, insert_user,
    list_users, login_required, public_user, update_user, verify_password,
    find_user_by_id,
)

bp = Blueprint("auth", __name__)


def _bad(message, status=400):
    return jsonify({"error": message}), status


# ─── Login ──────────────────────────────────────────────────────────────────
@bp.post("/api/auth/login")
def login():
    data = request.get_json(silent=True) or {}
    email = str(data.get("email", "")).strip().lower()
    password = str(data.get("password", ""))
    if not email or not password:
        return _bad("Email and password are required")

    try:
        user = find_user_by_email(email)
    except Exception:
        current_app.logger.exception("Database error during login")
        return _bad("Database unavailable, try again in a moment", 503)

    # Always run one password check, even for unknown emails (see DUMMY_HASH).
    password_ok = verify_password(user["password_hash"] if user else DUMMY_HASH, password)
    if not user or not password_ok or not user["is_active"]:
        return _bad("Invalid email or password", 401)

    try:
        token = create_token(user)
    except AuthConfigError as e:
        current_app.logger.error("%s", e)
        return _bad("Server login is not configured", 500)

    return jsonify({"token": token, "user": public_user(user)})


@bp.get("/api/auth/me")
@login_required
def me():
    return jsonify({"user": public_user(g.user)})


@bp.post("/api/auth/change-password")
@login_required
def change_password():
    data = request.get_json(silent=True) or {}
    current = str(data.get("current_password", ""))
    new = str(data.get("new_password", ""))
    if not verify_password(g.user["password_hash"], current):
        return _bad("Current password is wrong", 400)   # not 401: the user IS signed in
    if len(new) < MIN_PASSWORD_LENGTH:
        return _bad(f"New password must be at least {MIN_PASSWORD_LENGTH} characters")
    update_user(g.user["id"], {"password_hash": hash_password(new)})
    return jsonify({"ok": True})


# ─── Admin: manage team accounts ────────────────────────────────────────────
@bp.get("/api/admin/users")
@admin_required
def admin_list_users():
    return jsonify({"users": [public_user(u) for u in list_users()]})


@bp.post("/api/admin/users")
@admin_required
def admin_create_user():
    data = request.get_json(silent=True) or {}
    email = str(data.get("email", "")).strip().lower()
    name = str(data.get("name", "")).strip()
    password = str(data.get("password", ""))
    role = str(data.get("role", "member"))

    if "@" not in email or "." not in email.split("@")[-1]:
        return _bad("A valid email is required")
    if not name:
        return _bad("Name is required")
    if len(password) < MIN_PASSWORD_LENGTH:
        return _bad(f"Password must be at least {MIN_PASSWORD_LENGTH} characters")
    if role not in VALID_ROLES:
        return _bad("Role must be 'admin' or 'member'")

    try:
        user = insert_user(email, name, hash_password(password), role)
    except DuplicateEmail:
        return _bad("An account with that email already exists", 409)
    return jsonify({"user": public_user(user)}), 201


@bp.patch("/api/admin/users/<uuid:user_id>")
@admin_required
def admin_update_user(user_id):
    data = request.get_json(silent=True) or {}
    fields = {}

    if "name" in data:
        name = str(data["name"]).strip()
        if not name:
            return _bad("Name cannot be empty")
        fields["name"] = name
    if "role" in data:
        if data["role"] not in VALID_ROLES:
            return _bad("Role must be 'admin' or 'member'")
        fields["role"] = data["role"]
    if "is_active" in data:
        if not isinstance(data["is_active"], bool):
            return _bad("is_active must be true or false")
        fields["is_active"] = data["is_active"]
    if "password" in data:
        if len(str(data["password"])) < MIN_PASSWORD_LENGTH:
            return _bad(f"Password must be at least {MIN_PASSWORD_LENGTH} characters")
        fields["password_hash"] = hash_password(str(data["password"]))

    if not fields:
        return _bad("Nothing to update")

    # An admin must not lock themselves out.
    if str(user_id) == str(g.user["id"]):
        if fields.get("is_active") is False or fields.get("role") == "member":
            return _bad("You cannot disable or demote your own account")

    user = update_user(user_id, fields)
    if not user:
        return _bad("User not found", 404)
    return jsonify({"user": public_user(user)})