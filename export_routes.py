"""Export batches (Step 8): turn 'processed' specimens into a BRAHMS export, then confirm the import.

Life of a specimen at the end of the pipeline:
    processed --(Export to BRAHMS)--> exported --(Confirm import)--> in_brahms

An export batch is one click of "Export to BRAHMS". Creating a batch marks every included
specimen 'exported' in ONE transaction and returns their rows, so the browser can build the
workbook. The workbook is not stored: GET /api/exports/<id> returns the same rows again, so it
can be downloaded again at any time. Photos are never on the server; each person zips the photos
that are on their own computer.

Who may do what: creating a batch and confirming the BRAHMS import are ADMIN ONLY. Listing and reading
batches is open to every signed-in user (members need it to zip their own photos for a batch).

Like specimens_routes.py, the file has two layers: pure rules first (easy to test), SQL after.
"""
import uuid

from flask import Blueprint, g, jsonify, request

from auth import admin_required, login_required
from db import get_conn
from specimens_routes import ApiError, _json_body, _now, clean_text, serialize

bp = Blueprint("exports", __name__)

# ═════════════════════════════════════════════════════════════════════════════
# 1. PURE RULES
# ═════════════════════════════════════════════════════════════════════════════
MAX_BATCH = 2000          # one workbook / one response stays a sensible size
MAX_BARCODES = 5000


def parse_id_list(value):
    """None means 'all processed specimens'. Otherwise a clean list of specimen ids."""
    if value is None:
        return None
    if not isinstance(value, list) or not value:
        raise ApiError(400, "specimen_ids must be a non-empty list (leave it out to export everything that is ready)",
                       field="specimen_ids")
    if len(value) > MAX_BATCH:
        raise ApiError(400, f"At most {MAX_BATCH} specimens can be exported at once", field="specimen_ids")
    out = []
    for item in value:
        try:
            out.append(str(uuid.UUID(str(item))))
        except ValueError:
            raise ApiError(400, "specimen_ids must contain specimen ids", field="specimen_ids")
    return list(dict.fromkeys(out))          # no repeats, original order kept


def parse_barcodes(value):
    """None means 'the whole batch'. Otherwise the barcodes to confirm, in capitals, without repeats."""
    if value is None:
        return None
    if not isinstance(value, list):
        raise ApiError(400, "barcodes must be a list", field="barcodes")
    cleaned = []
    for item in value:
        text = str(item or "").strip().upper()
        if text and len(text) <= 100:
            cleaned.append(text)
    cleaned = list(dict.fromkeys(cleaned))
    if not cleaned:
        raise ApiError(400, "barcodes is empty (leave it out to confirm the whole batch)", field="barcodes")
    if len(cleaned) > MAX_BARCODES:
        raise ApiError(400, f"At most {MAX_BARCODES} barcodes can be confirmed at once", field="barcodes")
    return cleaned


def plan_export(rows, requested_ids):
    """rows: the locked specimens {id, barcode, status}. Returns (ready, skipped, missing).

    Only 'processed' specimens can be exported; anything else is reported back, not silently dropped.
    """
    ready = [r for r in rows if r["status"] == "processed"]
    skipped = [{"id": str(r["id"]), "barcode": r["barcode"], "status": r["status"]}
               for r in rows if r["status"] != "processed"]
    found = {str(r["id"]) for r in rows}
    missing = [i for i in (requested_ids or []) if i not in found]
    return ready, skipped, missing


def plan_confirm(rows, barcodes):
    """rows: the batch's specimens {id, barcode, status}. Returns (to_confirm, unknown_barcodes, already_in_brahms)."""
    exported = [r for r in rows if r["status"] == "exported"]
    already = sum(1 for r in rows if r["status"] == "in_brahms")
    if barcodes is None:
        return exported, [], already
    wanted = set(barcodes)
    in_batch = {str(r["barcode"]).upper() for r in rows}
    chosen = [r for r in exported if str(r["barcode"]).upper() in wanted]
    unknown = sorted(b for b in wanted if b not in in_batch)
    return chosen, unknown, already


# ═════════════════════════════════════════════════════════════════════════════
# 2. DATABASE + ROUTES
# ═════════════════════════════════════════════════════════════════════════════
# Everything the BRAHMS workbook needs (not the large 'extra' column).
_EXPORT_COLUMNS = """s.id, s.barcode, s.image_filename, s.institute_code, s.status, s.version,
  s.species, s.author, s.family, s.collector, s.field_number, s.collected_date, s.day, s.month, s.year,
  s.locality_raw, s.locality_used, s.geo_source, s.lat, s.lon, s.final_mgrs, s.elevation_m,
  s.habitat, s.habit, s.extraction_method, s.final_note"""
_BATCH_SELECT = """SELECT b.id, b.label, b.created_at, b.specimen_count, u.name AS created_by_name
                   FROM export_batches b LEFT JOIN users u ON u.id = b.created_by"""


def _in_clause(n):
    return ", ".join(["%s::uuid"] * n)


def _batch_specimens(conn, batch_id):
    return conn.execute(
        f"SELECT {_EXPORT_COLUMNS} FROM specimens s WHERE s.export_batch_id = %s::uuid "
        f"ORDER BY s.created_at, s.id", (str(batch_id),)).fetchall()


@bp.post("/api/exports")
@admin_required
def create_export():
    """ADMIN ONLY. {label?, specimen_ids?}  Export every processed specimen, or just the listed ones."""
    data = _json_body()
    label = clean_text(data.get("label"), 200, "label")
    requested = parse_id_list(data.get("specimen_ids"))

    with get_conn() as conn:
        # Lock the rows first: two people clicking Export at the same moment cannot take the same specimen.
        if requested is None:
            rows = conn.execute(
                "SELECT s.id, s.barcode, s.status FROM specimens s WHERE s.status = 'processed' "
                "ORDER BY s.created_at, s.id LIMIT %s FOR UPDATE OF s", (MAX_BATCH,)).fetchall()
        else:
            rows = conn.execute(
                f"SELECT s.id, s.barcode, s.status FROM specimens s WHERE s.id IN ({_in_clause(len(requested))}) "
                f"ORDER BY s.created_at, s.id FOR UPDATE OF s", requested).fetchall()

        ready, skipped, missing = plan_export(rows, requested)
        if not ready:
            raise ApiError(409, "There are no processed specimens to export", code="nothing_to_export",
                           skipped=skipped, missing=missing)

        batch_id = str(conn.execute(
            "INSERT INTO export_batches (created_by, label, specimen_count) VALUES (%s::uuid, %s, %s) RETURNING id",
            (str(g.user["id"]), label, len(ready))).fetchone()["id"])
        ids = [str(r["id"]) for r in ready]
        conn.execute(
            f"UPDATE specimens SET status = 'exported'::specimen_status, export_batch_id = %s::uuid, "
            f"claimed_by = NULL, claimed_at = NULL, updated_by = %s::uuid, version = version + 1 "
            f"WHERE id IN ({_in_clause(len(ids))}) AND status = 'processed'",
            [batch_id, str(g.user["id"])] + ids)
        conn.execute(
            "INSERT INTO specimen_events (specimen_id, user_id, from_status, to_status, note) "
            "SELECT id, %s::uuid, 'processed'::specimen_status, 'exported'::specimen_status, %s "
            "FROM specimens WHERE export_batch_id = %s::uuid",
            (str(g.user["id"]), f"Export batch: {label}" if label else "Export batch", batch_id))
        remaining = conn.execute(
            "SELECT count(*) AS n FROM specimens WHERE status = 'processed'").fetchone()["n"]
        specimens = _batch_specimens(conn, batch_id)
        batch = conn.execute(_BATCH_SELECT + " WHERE b.id = %s::uuid", (batch_id,)).fetchone()

    return jsonify({"batch": serialize(batch), "specimens": [serialize(r) for r in specimens],
                    "skipped": skipped, "missing": missing, "still_processed": remaining}), 201


@bp.get("/api/exports")
@login_required
def list_exports():
    """Newest batches first, with live counts of how many are still 'exported' and how many are 'in_brahms'."""
    try:
        limit = min(100, max(1, int(request.args.get("limit", 20))))
    except ValueError:
        raise ApiError(400, "limit must be a whole number", field="limit")
    with get_conn() as conn:
        rows = conn.execute(
            """SELECT b.id, b.label, b.created_at, b.specimen_count, u.name AS created_by_name,
                      count(s.id) AS current_count,
                      count(s.id) FILTER (WHERE s.status = 'exported') AS exported_count,
                      count(s.id) FILTER (WHERE s.status = 'in_brahms') AS in_brahms_count
               FROM export_batches b
               LEFT JOIN users u ON u.id = b.created_by
               LEFT JOIN specimens s ON s.export_batch_id = b.id
               GROUP BY b.id, u.name
               ORDER BY b.created_at DESC, b.id
               LIMIT %s""", (limit,)).fetchall()
    return jsonify({"items": [serialize(r) for r in rows]})


@bp.get("/api/exports/<uuid:batch_id>")
@login_required
def get_export(batch_id):
    """One batch with its specimens: everything needed to build the workbook again.
    Any signed-in user may read it: members need it to zip the photos on their own computer."""
    with get_conn() as conn:
        batch = conn.execute(_BATCH_SELECT + " WHERE b.id = %s::uuid", (str(batch_id),)).fetchone()
        if not batch:
            raise ApiError(404, "Export batch not found")
        specimens = _batch_specimens(conn, batch_id)
    return jsonify({"batch": serialize(batch), "specimens": [serialize(r) for r in specimens]})


@bp.post("/api/exports/<uuid:batch_id>/confirm")
@admin_required
def confirm_export(batch_id):
    """ADMIN ONLY. The batch was imported into BRAHMS. {barcodes?}: only these (the rest stay 'exported'), or the whole batch."""
    data = _json_body()
    barcodes = parse_barcodes(data.get("barcodes"))
    with get_conn() as conn:
        batch = conn.execute(_BATCH_SELECT + " WHERE b.id = %s::uuid", (str(batch_id),)).fetchone()
        if not batch:
            raise ApiError(404, "Export batch not found")
        rows = conn.execute(
            "SELECT s.id, s.barcode, s.status FROM specimens s WHERE s.export_batch_id = %s::uuid "
            "ORDER BY s.created_at, s.id FOR UPDATE OF s", (str(batch_id),)).fetchall()
        chosen, unknown, already = plan_confirm(rows, barcodes)
        if chosen:
            ids = [str(r["id"]) for r in chosen]
            conn.execute(
                f"UPDATE specimens SET status = 'in_brahms'::specimen_status, updated_by = %s::uuid, "
                f"version = version + 1 WHERE id IN ({_in_clause(len(ids))}) AND status = 'exported'",
                [str(g.user["id"])] + ids)
            label = batch["label"]
            conn.execute(
                f"INSERT INTO specimen_events (specimen_id, user_id, from_status, to_status, note) "
                f"SELECT id, %s::uuid, 'exported'::specimen_status, 'in_brahms'::specimen_status, %s "
                f"FROM specimens WHERE id IN ({_in_clause(len(ids))})",
                [str(g.user["id"]), f"Imported into BRAHMS (batch: {label})" if label else "Imported into BRAHMS"] + ids)
    still = sum(1 for r in rows if r["status"] == "exported") - len(chosen)
    return jsonify({"confirmed": len(chosen), "already_in_brahms": already,
                    "still_exported": still, "unknown_barcodes": unknown})