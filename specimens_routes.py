"""Specimen endpoints: duplicate check, register, edit, status changes, team queue.

The file is in two layers:
  1. PURE RULES (top): validation, who may edit, which status moves are allowed.
     These never touch the database, so they are easy to test.
  2. DATABASE + ROUTES (bottom): thin code that runs SQL and calls the rules.
"""
import datetime
import math
import re
import uuid
from decimal import Decimal

from flask import Blueprint, g, jsonify, request

from auth import login_required
from db import get_conn

bp = Blueprint("specimens", __name__)

# ═════════════════════════════════════════════════════════════════════════════
# 1. PURE RULES
# ═════════════════════════════════════════════════════════════════════════════
CLAIM_MINUTES = 30                      # a claim expires after this long without activity
STATUSES = ("processing", "needs_review", "processed", "exported",
            "in_brahms", "left_out", "failed")
CLAIMABLE = ("processing", "needs_review")   # states where one user "holds" the specimen
LOCKED = ("exported", "in_brahms")           # already sent to BRAHMS: no edits
CREATE_STATUSES = ("processing", "needs_review", "processed", "failed", "left_out")

# Allowed status moves. "exported" and "in_brahms" are only ever SET by the export
# and BRAHMS-import endpoints (export_routes.py, Step 8), never by these endpoints.
TRANSITIONS = {
    "processing":   {"needs_review", "processed", "failed", "left_out"},
    "needs_review": {"processed", "left_out", "processing"},
    "processed":    {"needs_review", "left_out", "processing"},
    "failed":       {"processing", "left_out"},
    "left_out":     {"needs_review"},
    "exported":     set(),
    "in_brahms":    set(),
}
ADMIN_TRANSITIONS = {"exported": {"processed"}, "in_brahms": {"processed"}}   # lets an admin re-open a bad export

TEXT_FIELDS = {   # field name -> max length
    "species": 300, "author": 300, "family": 200, "collector": 300,
    "field_number": 100, "collected_date": 100, "day": 10, "month": 10, "year": 10,
    "locality_raw": 2000, "locality_used": 2000, "geo_source": 200,
    "recorded_mgrs": 100, "final_mgrs": 100, "grid_scheme": 100,
    "habitat": 2000, "habit": 2000, "extraction_method": 100, "final_note": 2000,
    "original_name": 300, "image_filename": 200, "institute_code": 20,
}
NUMBER_FIELDS = {   # field name -> (min, max, decimals)
    "lat": (-90, 90, None), "lon": (-180, 180, None), "elevation_m": (-500, 9000, 1),
}
_PLACEHOLDER_DASHES = {"—", "–", "-", "−"}   # the results panel shows "—" for empty values
_BARCODE_RE = re.compile(r"^[A-Za-z0-9]{1,20}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_FILENAME_RE = re.compile(r'^[^\\/:*?"<>|\x00-\x1f]{1,150}\.[A-Za-z0-9]{2,5}$')


class ApiError(Exception):
    """A problem to report to the caller as JSON with an HTTP status."""

    def __init__(self, status, message, **extra):
        super().__init__(message)
        self.status = status
        self.payload = {"error": message, **extra}


@bp.app_errorhandler(ApiError)
def _handle_api_error(e):
    return jsonify(e.payload), e.status


def clean_text(value, max_len, field="field"):
    """Trim text; turn blanks and placeholder dashes into None."""
    if value is None:
        return None
    s = str(value).strip()
    if not s or s in _PLACEHOLDER_DASHES:
        return None
    if len(s) > max_len:
        raise ApiError(400, f"{field} is too long (max {max_len} characters)", field=field)
    return s


def clean_number(value, lo, hi, decimals, field):
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, bool):
        raise ApiError(400, f"{field} must be a number", field=field)
    text = str(value).strip()
    if "," in text:
        if "." in text or re.fullmatch(r"-?\d{1,3}(,\d{3})+", text):
            text = text.replace(",", "")      # "1,520" or "1,520.5": comma is a thousands separator
        else:
            text = text.replace(",", ".")     # "1520,5": comma is a decimal point
    try:
        n = float(text)
    except ValueError:
        raise ApiError(400, f"{field} must be a number (no units)", field=field)
    if not math.isfinite(n) or n < lo or n > hi:
        raise ApiError(400, f"{field} must be between {lo} and {hi}", field=field)
    return round(n, decimals) if decimals is not None else n


def validate_fields(data):
    """Pick the editable fields present in `data`, clean them, return {column: value}."""
    out = {}
    for name, max_len in TEXT_FIELDS.items():
        if name in data:
            out[name] = clean_text(data[name], max_len, name)
    for name, (lo, hi, dec) in NUMBER_FIELDS.items():
        if name in data:
            out[name] = clean_number(data[name], lo, hi, dec, name)
    if "extra" in data:
        if not isinstance(data["extra"], dict):
            raise ApiError(400, "extra must be an object", field="extra")
        if len(repr(data["extra"])) > 100_000:
            raise ApiError(400, "extra is too large", field="extra")
        out["extra"] = data["extra"]
    if "barcode" in data:   # allowed so a printed barcode can replace the generated one
        barcode = str(data["barcode"] or "").strip().upper()
        if not _BARCODE_RE.match(barcode):
            raise ApiError(400, "barcode must be 1-20 letters or digits", field="barcode")
        out["barcode"] = barcode
    if "image_filename" in out:
        fn = out["image_filename"]
        if fn is None or not _FILENAME_RE.match(fn):
            raise ApiError(400, "image_filename must look like NAME.jpg and contain no / \\ : * ? \" < > |",
                           field="image_filename")
    if out.get("institute_code") is None and "institute_code" in out:
        del out["institute_code"]   # never blank the institute code
    return out


def valid_sha256(value):
    s = str(value or "").strip().lower()
    if not _SHA256_RE.match(s):
        raise ApiError(400, "sha256 must be 64 hex characters", field="sha256")
    return s


def claim_active(row, now):
    claimed_at = row.get("claimed_at")
    if not row.get("claimed_by") or not claimed_at:
        return False
    return now - claimed_at < datetime.timedelta(minutes=CLAIM_MINUTES)


def _claimed_error(row):
    who = row.get("claimed_by_name") or "another user"
    return ApiError(409, f"Being worked on by {who}", code="claimed",
                    claimed_by=str(row["claimed_by"]), claimed_by_name=who)


def plan_change(row, user, fields, new_status, note_given, note, version, now):
    """Decide what an edit/status change does. Returns (updates, event, bump_version).

    Raises ApiError if the change is not allowed. `row` is the CURRENT database row.
    """
    is_admin = user["role"] == "admin"
    cur = row["status"]

    # Already sent to BRAHMS: only an admin may re-open it, and only to 'processed'.
    if cur in LOCKED:
        if not (is_admin and new_status in ADMIN_TRANSITIONS.get(cur, ())):
            raise ApiError(409, f"This specimen is already {cur.replace('_', ' ')} and cannot be edited",
                           code="locked")
        if fields:
            raise ApiError(400, "Change the status first, then edit the fields")

    # Someone else is working on it right now.
    if cur in CLAIMABLE and claim_active(row, now) and str(row["claimed_by"]) != str(user["id"]) \
            and not is_admin:
        raise _claimed_error(row)

    # Optimistic locking: refuse to overwrite a newer save.
    if version != row["version"]:
        raise ApiError(409, "This specimen was changed by someone else. Reload it first.",
                       code="version_conflict", current_version=row["version"],
                       updated_by_name=row.get("updated_by_name"))

    status_changes = new_status is not None and new_status != cur
    if status_changes:
        allowed = set(TRANSITIONS.get(cur, ()))
        if is_admin:
            allowed |= ADMIN_TRANSITIONS.get(cur, set())
        if new_status not in allowed:
            raise ApiError(400, f"Cannot move a specimen from '{cur}' to '{new_status}'",
                           code="bad_transition")
    eff = new_status if status_changes else cur

    updates = dict(fields)
    note_changes = status_changes or note_given
    if note_changes:
        updates["status_note"] = note
    final_note = note if note_changes else row.get("status_note")
    if eff == "left_out" and not final_note:
        raise ApiError(400, "A note explaining why the specimen was left out is required",
                       field="note", code="note_required")

    if status_changes:
        updates["status"] = eff
    if eff in CLAIMABLE:
        updates["claimed_by"] = str(user["id"])
        updates["claimed_at"] = now
    else:
        updates["claimed_by"] = None
        updates["claimed_at"] = None
    if cur in LOCKED and eff == "processed":      # re-opened by an admin: it leaves its export batch
        updates["export_batch_id"] = None

    event = (cur, eff, note) if status_changes else None
    bump = bool(fields) or status_changes or note_changes
    return updates, event, bump


# ═════════════════════════════════════════════════════════════════════════════
# 2. DATABASE + ROUTES
# ═════════════════════════════════════════════════════════════════════════════
_JOINS = """
FROM specimens s
LEFT JOIN users cu ON cu.id = s.claimed_by
LEFT JOIN users cr ON cr.id = s.created_by
LEFT JOIN users up ON up.id = s.updated_by
"""
_NAMES = "cu.name AS claimed_by_name, cr.name AS created_by_name, up.name AS updated_by_name"
_LIST_COLUMNS = """s.id, s.barcode, s.image_filename, s.original_name, s.status, s.status_note,
  s.species, s.collector, s.field_number, s.collected_date, s.lat, s.lon, s.final_mgrs,
  s.elevation_m, s.version, s.created_at, s.updated_at, s.claimed_by, s.claimed_at,
  s.created_by, s.updated_by, s.upload_id"""
_CONSTRAINT_TO_FIELD = {
    "specimens_barcode_key": "barcode",
    "specimens_sha256_key": "sha256",
    "specimens_image_filename_key": "image_filename",
}


def _now():
    return datetime.datetime.now(datetime.timezone.utc)


def _json_body():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ApiError(400, "Expected a JSON object")
    return data


def serialize(row):
    """Make a database row safe for jsonify: ids to text, dates to ISO, Decimal to float."""
    if row is None:
        return None
    out = {}
    for k, v in row.items():
        if isinstance(v, uuid.UUID):
            v = str(v)
        elif isinstance(v, (datetime.datetime, datetime.date)):
            v = v.isoformat()
        elif isinstance(v, Decimal):
            v = float(v)
        out[k] = v
    return out


def serialize_with_claim(row, now=None):
    out = serialize(row)
    out["claim_active"] = claim_active(row, now or _now())
    return out


def _jsonb(value):
    from psycopg.types.json import Jsonb   # imported here so the pure rules need no database library
    return Jsonb(value)


def _fetch_full(conn, specimen_id):
    return conn.execute(
        f"SELECT s.*, {_NAMES} {_JOINS} WHERE s.id = %s::uuid", (str(specimen_id),)
    ).fetchone()


def _lock_row(conn, specimen_id):
    """Fetch a specimen and lock it until this transaction ends (stops two saves colliding)."""
    return conn.execute(
        f"SELECT s.*, {_NAMES} {_JOINS} WHERE s.id = %s::uuid FOR UPDATE OF s",
        (str(specimen_id),),
    ).fetchone()


def _add_event(conn, specimen_id, user_id, from_status, to_status, note):
    conn.execute(
        """INSERT INTO specimen_events (specimen_id, user_id, from_status, to_status, note)
           VALUES (%s::uuid, %s::uuid, %s::specimen_status, %s::specimen_status, %s)""",
        (str(specimen_id), str(user_id), from_status, to_status, note),
    )


def _apply_plan(conn, specimen_id, user, updates, bump):
    parts, values = [], []
    for column, value in updates.items():
        if column == "status":
            parts.append("status = %s::specimen_status")
        elif column in ("claimed_by", "export_batch_id"):
            parts.append(f"{column} = %s::uuid")
        elif column == "extra":
            parts.append("extra = %s")
            value = _jsonb(value)
        else:
            parts.append(f"{column} = %s")   # column names come only from our whitelists
        values.append(value)
    parts.append("updated_by = %s::uuid")
    values.append(str(user["id"]))
    if bump:
        parts.append("version = version + 1")
    values.append(str(specimen_id))
    conn.execute(f"UPDATE specimens SET {', '.join(parts)} WHERE id = %s::uuid", values)


def _summary_by_where(where_sql, params):
    with get_conn() as conn:
        return conn.execute(
            f"SELECT {_LIST_COLUMNS}, {_NAMES} {_JOINS} WHERE {where_sql}", params
        ).fetchall()


# ─── Duplicate check ────────────────────────────────────────────────────────
@bp.post("/api/specimens/check")
@login_required
def check_duplicates():
    """Single: {sha256, collector?, field_number?}  -> {exact, soft}
       Many:   {hashes: [...]}                       -> {matches: {hash: specimen}}"""
    data = _json_body()
    now = _now()

    if "hashes" in data:
        hashes = data["hashes"]
        if not isinstance(hashes, list) or len(hashes) > 200:
            raise ApiError(400, "hashes must be a list of at most 200 items")
        hashes = sorted({valid_sha256(h) for h in hashes})
        if not hashes:
            return jsonify({"matches": {}})
        marks = ", ".join(["%s"] * len(hashes))
        with get_conn() as conn:
            rows = conn.execute(
                f"SELECT {_LIST_COLUMNS}, s.sha256, {_NAMES} {_JOINS} WHERE s.sha256 IN ({marks})",
                hashes,
            ).fetchall()
        return jsonify({"matches": {r["sha256"]: serialize_with_claim(r, now) for r in rows}})

    sha = valid_sha256(data.get("sha256"))
    exact_rows = _summary_by_where("s.sha256 = %s", (sha,))
    exact = serialize_with_claim(exact_rows[0], now) if exact_rows else None

    soft = []
    collector = clean_text(data.get("collector"), 300, "collector")
    field_number = clean_text(data.get("field_number"), 100, "field_number")
    if collector and field_number:
        rows = _summary_by_where(
            "lower(s.collector) = lower(%s) AND lower(s.field_number) = lower(%s) AND s.sha256 <> %s "
            "ORDER BY s.updated_at DESC LIMIT 5",
            (collector, field_number, sha),
        )
        soft = [serialize_with_claim(r, now) for r in rows]
    return jsonify({"exact": exact, "soft": soft})


# ─── Register a new specimen (claims it for the caller) ─────────────────────
@bp.post("/api/specimens")
@login_required
def create_specimen():
    data = _json_body()
    sha = valid_sha256(data.get("sha256"))
    barcode = str(data.get("barcode", "")).strip().upper()
    if not _BARCODE_RE.match(barcode):
        raise ApiError(400, "barcode must be 1-20 letters or digits", field="barcode")
    fields = validate_fields(data)
    if not fields.get("image_filename"):
        raise ApiError(400, "image_filename is required", field="image_filename")

    status = data.get("status", "processing")
    if status not in CREATE_STATUSES:
        raise ApiError(400, f"status must be one of {', '.join(CREATE_STATUSES)}", field="status")
    note = clean_text(data.get("note"), 2000, "note")
    if status == "left_out" and not note:
        raise ApiError(400, "A note explaining why the specimen was left out is required",
                       field="note", code="note_required")

    now = _now()
    user_id = str(g.user["id"])
    columns = {"barcode": barcode, "sha256": sha, "status": status, "status_note": note,
               "created_by": user_id, "updated_by": user_id}
    columns.update(fields)
    upload_id = data.get("upload_id")
    if upload_id not in (None, ""):                 # which drop / file selection the photo came from (row colours)
        try:
            columns["upload_id"] = str(uuid.UUID(str(upload_id)))
        except ValueError:
            raise ApiError(400, "upload_id must be an id", field="upload_id")
    if status in CLAIMABLE:
        columns["claimed_by"], columns["claimed_at"] = user_id, now

    names, placeholders, values = [], [], []
    for column, value in columns.items():
        names.append(column)
        if column == "status":
            placeholders.append("%s::specimen_status")
        elif column in ("created_by", "updated_by", "claimed_by", "upload_id"):
            placeholders.append("%s::uuid")
        elif column == "extra":
            placeholders.append("%s")
            value = _jsonb(value)
        else:
            placeholders.append("%s")
        values.append(value)

    try:
        with get_conn() as conn:
            new_id = conn.execute(
                f"INSERT INTO specimens ({', '.join(names)}) VALUES ({', '.join(placeholders)}) RETURNING id",
                values,
            ).fetchone()["id"]
            _add_event(conn, new_id, user_id, None, status, note or "registered")
            row = _fetch_full(conn, new_id)
    except Exception as e:
        if getattr(e, "sqlstate", None) != "23505":
            raise
        constraint = getattr(getattr(e, "diag", None), "constraint_name", None)
        field = _CONSTRAINT_TO_FIELD.get(constraint, "unknown")
        payload = {"conflict": field, "code": "duplicate"}
        if field == "sha256":
            existing = _summary_by_where("s.sha256 = %s", (sha,))
            if existing:
                payload["existing"] = serialize_with_claim(existing[0], now)
        raise ApiError(409, f"A specimen with this {field.replace('_', ' ')} already exists", **payload)

    return jsonify({"specimen": serialize_with_claim(row, now)}), 201


# ─── Read ───────────────────────────────────────────────────────────────────
@bp.get("/api/specimens/<uuid:specimen_id>")
@login_required
def get_specimen(specimen_id):
    with get_conn() as conn:
        row = _fetch_full(conn, specimen_id)
    if not row:
        raise ApiError(404, "Specimen not found")
    return jsonify({"specimen": serialize_with_claim(row)})


@bp.get("/api/specimens/<uuid:specimen_id>/events")
@login_required
def get_events(specimen_id):
    with get_conn() as conn:
        rows = conn.execute(
            """SELECT e.id, e.from_status, e.to_status, e.note, e.created_at, u.name AS user_name
               FROM specimen_events e LEFT JOIN users u ON u.id = e.user_id
               WHERE e.specimen_id = %s::uuid ORDER BY e.created_at, e.id""",
            (str(specimen_id),),
        ).fetchall()
    return jsonify({"events": [serialize(r) for r in rows]})


# ─── Edit and change status ─────────────────────────────────────────────────
def _update_specimen(specimen_id, data):
    version = data.get("version")
    if not isinstance(version, int) or isinstance(version, bool):
        raise ApiError(400, "version is required (the version you last loaded)", field="version")

    new_status = data.get("status")
    if new_status is not None and new_status not in STATUSES:
        raise ApiError(400, f"status must be one of {', '.join(STATUSES)}", field="status")
    note_given = "note" in data
    note = clean_text(data.get("note"), 2000, "note")
    fields = validate_fields(data)
    now = _now()

    try:
        with get_conn() as conn:
            row = _lock_row(conn, specimen_id)
            if not row:
                raise ApiError(404, "Specimen not found")
            updates, event, bump = plan_change(
                row, g.user, fields, new_status, note_given, note, version, now)
            _apply_plan(conn, specimen_id, g.user, updates, bump)
            if event:
                _add_event(conn, specimen_id, g.user["id"], event[0], event[1], event[2])
            fresh = _fetch_full(conn, specimen_id)
    except ApiError:
        raise
    except Exception as e:
        if getattr(e, "sqlstate", None) == "23505":
            constraint = getattr(getattr(e, "diag", None), "constraint_name", None)
            field = _CONSTRAINT_TO_FIELD.get(constraint, "unknown")
            raise ApiError(409, f"Another specimen already uses this {field.replace('_', ' ')}",
                           conflict=field, code="duplicate")
        raise
    return jsonify({"specimen": serialize_with_claim(fresh, now)})


@bp.patch("/api/specimens/<uuid:specimen_id>")
@login_required
def patch_specimen(specimen_id):
    """Save edits. May also move the status in the same call: {version, ...fields, status?, note?}"""
    return _update_specimen(specimen_id, _json_body())


@bp.post("/api/specimens/<uuid:specimen_id>/status")
@login_required
def change_status(specimen_id):
    """Move to a new status: {version, status, note?}. 'left_out' requires a note."""
    data = _json_body()
    if "status" not in data:
        raise ApiError(400, "status is required", field="status")
    return _update_specimen(specimen_id, data)


@bp.post("/api/specimens/<uuid:specimen_id>/claim")
@login_required
def claim_specimen(specimen_id):
    """Take over a specimen from the queue (or refresh your own claim)."""
    now = _now()
    with get_conn() as conn:
        row = _lock_row(conn, specimen_id)
        if not row:
            raise ApiError(404, "Specimen not found")
        if row["status"] not in CLAIMABLE:
            raise ApiError(400, f"A specimen that is '{row['status']}' cannot be claimed", code="not_claimable")
        if claim_active(row, now) and str(row["claimed_by"]) != str(g.user["id"]) \
                and g.user["role"] != "admin":
            raise _claimed_error(row)
        conn.execute(
            "UPDATE specimens SET claimed_by = %s::uuid, claimed_at = %s WHERE id = %s::uuid",
            (str(g.user["id"]), now, str(specimen_id)),
        )
        fresh = _fetch_full(conn, specimen_id)
    return jsonify({"specimen": serialize_with_claim(fresh, now)})


@bp.delete("/api/specimens/<uuid:specimen_id>")
@login_required
def delete_specimen(specimen_id):
    """Delete a specimen and its history (events). An admin may delete any specimen; a member only the ones
    they added themselves, and not while someone else is working on it. Exported specimens can never be deleted.
    Photos are not on the server, so there is nothing else to remove."""
    is_admin = g.user["role"] == "admin"
    with get_conn() as conn:
        row = _lock_row(conn, specimen_id)
        if not row:
            raise ApiError(404, "Specimen not found")
        if row["status"] in LOCKED:
            raise ApiError(409, "Exported specimens cannot be deleted", code="locked")
        if not is_admin:
            if str(row.get("created_by")) != str(g.user["id"]):
                raise ApiError(403, "Only an admin or the person who added a specimen can delete it")
            if row["status"] in CLAIMABLE and claim_active(row, _now()) and str(row["claimed_by"]) != str(g.user["id"]):
                raise _claimed_error(row)
        conn.execute("DELETE FROM specimen_events WHERE specimen_id = %s::uuid", (str(specimen_id),))
        conn.execute("DELETE FROM specimens WHERE id = %s::uuid", (str(specimen_id),))
    return jsonify({"ok": True})


# ─── Team queue ─────────────────────────────────────────────────────────────
_SORTS = {"updated_at": "s.updated_at", "created_at": "s.created_at",
          "species": "lower(s.species)", "collector": "lower(s.collector)"}


@bp.get("/api/specimens")
@login_required
def list_specimens():
    """?status=a,b &user=<uuid|me> &claimed_by=<uuid|me> &batch=<uuid> &q=text
       &sort=updated_at &dir=desc &page=1 &page_size=50"""
    args = request.args
    where, params = ["TRUE"], []

    if args.get("status"):
        wanted = [s.strip() for s in args["status"].split(",") if s.strip()]
        bad = [s for s in wanted if s not in STATUSES]
        if bad:
            raise ApiError(400, f"Unknown status: {', '.join(bad)}", field="status")
        if wanted:
            where.append("s.status IN (" + ", ".join(["%s::specimen_status"] * len(wanted)) + ")")
            params.extend(wanted)

    for arg, column in (("user", "s.created_by"), ("claimed_by", "s.claimed_by")):
        if args.get(arg):
            value = str(g.user["id"]) if args[arg] == "me" else args[arg]
            try:
                value = str(uuid.UUID(value))
            except ValueError:
                raise ApiError(400, f"{arg} must be a user id or 'me'", field=arg)
            where.append(f"{column} = %s::uuid")
            params.append(value)

    if args.get("batch"):
        try:
            params.append(str(uuid.UUID(args["batch"])))
        except ValueError:
            raise ApiError(400, "batch must be an id", field="batch")
        where.append("s.export_batch_id = %s::uuid")

    q = (args.get("q") or "").strip()
    if q:
        like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        cols = ["s.species", "s.collector", "s.field_number", "s.barcode",
                "s.original_name", "s.locality_raw", "s.status_note"]
        where.append("(" + " OR ".join(f"{c} ILIKE %s" for c in cols) + ")")
        params.extend([like] * len(cols))

    sort = _SORTS.get(args.get("sort", "updated_at"))
    if not sort:
        raise ApiError(400, f"sort must be one of {', '.join(_SORTS)}", field="sort")
    direction = "ASC" if args.get("dir", "desc").lower() == "asc" else "DESC"

    try:
        page = max(1, int(args.get("page", 1)))
        page_size = min(200, max(1, int(args.get("page_size", 50))))
    except ValueError:
        raise ApiError(400, "page and page_size must be whole numbers")

    where_sql = " AND ".join(where)
    now = _now()
    with get_conn() as conn:
        total = conn.execute(f"SELECT count(*) AS n {_JOINS} WHERE {where_sql}", params).fetchone()["n"]
        rows = conn.execute(
            f"SELECT {_LIST_COLUMNS}, {_NAMES} {_JOINS} WHERE {where_sql} "
            f"ORDER BY {sort} {direction}, s.id LIMIT %s OFFSET %s",
            params + [page_size, (page - 1) * page_size],
        ).fetchall()
    return jsonify({"items": [serialize_with_claim(r, now) for r in rows],
                    "total": total, "page": page, "page_size": page_size})


@bp.get("/api/specimens/summary")
@login_required
def summary():
    """Counts per status for the queue tabs, plus 'stale' processing items."""
    cutoff = _now() - datetime.timedelta(minutes=CLAIM_MINUTES)
    with get_conn() as conn:
        rows = conn.execute("SELECT status, count(*) AS n FROM specimens GROUP BY status").fetchall()
        extra = conn.execute(
            """SELECT
                 count(*) FILTER (WHERE status = 'processing'
                                  AND (claimed_at IS NULL OR claimed_at < %s)) AS stale_processing,
                 count(*) FILTER (WHERE claimed_by = %s::uuid
                                  AND status IN ('processing', 'needs_review')) AS my_open
               FROM specimens""",
            (cutoff, str(g.user["id"])),
        ).fetchone()
    counts = {s: 0 for s in STATUSES}
    counts.update({r["status"]: r["n"] for r in rows})
    return jsonify({"counts": counts, "total": sum(counts.values()),
                    "stale_processing": extra["stale_processing"], "my_open": extra["my_open"]})