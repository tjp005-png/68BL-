"""Flask blueprint for 68BL Safety Portal: HazCom Chemical Inventory & 30-Year SDS Archive."""

from __future__ import annotations

import mimetypes
import os
from contextlib import closing
from datetime import date

from flask import Blueprint, abort, jsonify, render_template, request, send_file, make_response

from database import get_db_connection
from safety_services import (
    SUPPORTED_DOC_EXTENSIONS,
    archive_chemical,
    attach_sds_document_bytes,
    export_safety_sds_excel,
    extract_sds_pdf_metadata,
    get_chemical_detail,
    get_safety_sds_dashboard_data,
    import_i_drive_msds_archive,
    resolve_sds_document_path,
    restore_chemical_to_active,
    sync_lab_inventory_chemicals,
    upsert_chemical,
)

safety_bp = Blueprint("safety_bp", __name__)

MAX_SDS_UPLOAD_BYTES = 25 * 1024 * 1024  # 25 MB max per uploaded SDS file


def _today_context() -> tuple[str, str]:
    today_obj = date.today()
    return today_obj.isoformat(), today_obj.strftime("%a, %b %d, %Y").upper()


@safety_bp.route("/safety")
def dept_safety():
    today_str, today_display = _today_context()
    with closing(get_db_connection()) as conn:
        dashboard = get_safety_sds_dashboard_data(conn)
    return render_template(
        "safety.html",
        active_dept="safety",
        active_page="safety",
        dept_title="Safety Portal",
        primary_cta_url="#add-chemical",
        primary_cta_label="+ Add Chemical",
        today_str=today_str,
        today_display=today_display,
        initial_dashboard=dashboard,
    )


@safety_bp.route("/api/safety/sds", methods=["GET"])
def api_safety_sds_list():
    search = request.args.get("search", "")
    dept = request.args.get("dept", "ALL")
    state = request.args.get("state", "ALL")
    with closing(get_db_connection()) as conn:
        dashboard = get_safety_sds_dashboard_data(conn, search=search, dept=dept, state=state)
    return jsonify({"success": True, **dashboard})


@safety_bp.route("/api/safety/sds/<int:chem_id>", methods=["GET"])
def api_safety_sds_detail(chem_id: int):
    with closing(get_db_connection()) as conn:
        detail = get_chemical_detail(conn, chem_id)
    if not detail:
        return jsonify({"success": False, "error": "Chemical record not found."}), 404
    return jsonify({"success": True, "chemical": detail})


@safety_bp.route("/api/safety/sds/item", methods=["POST"])
def api_safety_sds_upsert():
    payload = request.get_json(silent=True) or {}
    actor = (payload.get("actor_initials") or "User").strip()
    try:
        with closing(get_db_connection()) as conn:
            result = upsert_chemical(conn, payload, actor_initials=actor)
            detail = get_chemical_detail(conn, result["id"])
        return jsonify({"success": True, "chemical": detail})
    except ValueError as exc:
        return jsonify({"success": False, "error": str(exc)}), 400


_SAFE_SDS_UPLOAD_EXTS = {'.pdf', '.doc', '.docx', '.jpg', '.jpeg', '.png'}
_SAFE_SDS_INLINE_EXTS = {'.pdf', '.jpg', '.jpeg', '.png'}


def _read_and_validate_sds_upload(uploaded) -> tuple[bytes | None, str | None]:
    """Validate uploaded SDS filename extension and byte size (blocks executable HTML/SVG uploads)."""
    if not uploaded or not uploaded.filename:
        return None, "Please select an SDS PDF or document to upload."

    ext = ""
    if "." in uploaded.filename:
        ext = "." + uploaded.filename.rsplit(".", 1)[1].lower()
    if ext not in _SAFE_SDS_UPLOAD_EXTS:
        return None, f"Unsupported file extension '{ext}'. Use PDF, DOC, DOCX, JPG, or PNG."

    raw_bytes = uploaded.read()
    if not raw_bytes:
        return None, "Uploaded file is empty."
    if len(raw_bytes) > MAX_SDS_UPLOAD_BYTES:
        return None, "File exceeds 25 MB limit."
    return raw_bytes, None


@safety_bp.route("/api/safety/sds/preview", methods=["POST"])
def api_safety_sds_preview():
    """Extract PDF metadata (revision date, doc type, signal word) prior to upload submission."""
    uploaded = request.files.get("file")
    raw_bytes, err = _read_and_validate_sds_upload(uploaded)
    if err:
        return jsonify({"success": False, "error": err}), 400
    meta = extract_sds_pdf_metadata(raw_bytes, filename=uploaded.filename)
    return jsonify({"success": True, "metadata": meta})


@safety_bp.route("/api/safety/sds/<int:chem_id>/upload", methods=["POST"])
def api_safety_sds_upload(chem_id: int):
    uploaded = request.files.get("file")
    raw_bytes, err = _read_and_validate_sds_upload(uploaded)
    if err:
        return jsonify({"success": False, "error": err}), 400

    rev_date = (request.form.get("sds_revision_date") or "").strip()
    doc_type = (request.form.get("document_type") or "").strip()
    actor = (request.form.get("uploaded_by") or "User").strip()
    notes = (request.form.get("notes") or "").strip()

    try:
        with closing(get_db_connection()) as conn:
            res = attach_sds_document_bytes(
                conn,
                chemical_id=chem_id,
                filename=uploaded.filename,
                raw_bytes=raw_bytes,
                sds_revision_date=rev_date,
                document_type=doc_type,
                uploaded_by=actor,
                notes=notes,
            )
            detail = get_chemical_detail(conn, chem_id)
        return jsonify({"success": True, "upload": res, "chemical": detail})
    except ValueError as exc:
        return jsonify({"success": False, "error": str(exc)}), 404


@safety_bp.route("/api/safety/sds/<int:chem_id>/archive", methods=["POST"])
def api_safety_sds_archive(chem_id: int):
    payload = request.get_json(silent=True) or {}
    last_used = (payload.get("last_used_date") or "").strip()
    actor = (payload.get("actor_initials") or "User").strip()
    notes = (payload.get("notes") or "").strip()
    try:
        with closing(get_db_connection()) as conn:
            res = archive_chemical(conn, chem_id, last_used_date=last_used, actor_initials=actor, notes=notes)
        return jsonify({"success": True, **res})
    except ValueError as exc:
        return jsonify({"success": False, "error": str(exc)}), 404


@safety_bp.route("/api/safety/sds/<int:chem_id>/restore", methods=["POST"])
def api_safety_sds_restore(chem_id: int):
    payload = request.get_json(silent=True) or {}
    actor = (payload.get("actor_initials") or "User").strip()
    notes = (payload.get("notes") or "").strip()
    try:
        with closing(get_db_connection()) as conn:
            res = restore_chemical_to_active(conn, chem_id, actor_initials=actor, notes=notes)
        return jsonify({"success": True, **res})
    except ValueError as exc:
        return jsonify({"success": False, "error": str(exc)}), 404


@safety_bp.route("/api/safety/sds/sync_lab", methods=["POST"])
def api_safety_sds_sync_lab():
    from routes_admin import is_admin_authenticated
    if not is_admin_authenticated():
        return jsonify({"status": "error", "success": False, "error": "Admin authentication required.", "login_url": "/admin/login"}), 401
    with closing(get_db_connection()) as conn:
        res = sync_lab_inventory_chemicals(conn, commit=True)
    return jsonify({"success": True, **res})


@safety_bp.route("/api/safety/sds/import_i_drive", methods=["POST"])
def api_safety_sds_import_i_drive():
    from routes_admin import is_admin_authenticated
    if not is_admin_authenticated():
        return jsonify({"status": "error", "success": False, "error": "Admin authentication required.", "login_url": "/admin/login"}), 401
    payload = request.get_json(silent=True) or {}
    actor = (payload.get("actor_initials") or "User").strip()
    with closing(get_db_connection()) as conn:
        res = import_i_drive_msds_archive(conn, i_drive_root=None, copy_docs=True, actor_initials=actor, commit=True)
    return jsonify({"success": True, **res})


@safety_bp.route("/safety/sds/file/<int:doc_id>", methods=["GET"])
def serve_safety_sds_file(doc_id: int):
    with closing(get_db_connection()) as conn:
        doc = conn.execute("SELECT * FROM safety_sds_documents WHERE id = ?", (doc_id,)).fetchone()
    if not doc:
        abort(404)

    file_path = resolve_sds_document_path(doc["stored_rel_path"], doc["source_legacy_path"])
    if not file_path:
        abort(404)

    ext = os.path.splitext(doc["filename"] or file_path)[1].lower()
    inline_safe = ext in _SAFE_SDS_INLINE_EXTS
    guessed_mime, _ = mimetypes.guess_type(doc["filename"])
    mimetype = (guessed_mime or doc["mime_type"] or "application/pdf") if inline_safe else "application/octet-stream"
    return send_file(
        file_path,
        mimetype=mimetype,
        as_attachment=not inline_safe,
        download_name=doc["filename"],
    )


@safety_bp.route("/api/safety/sds/export_excel", methods=["GET"])
def api_safety_sds_export_excel():
    with closing(get_db_connection()) as conn:
        xl_bytes = export_safety_sds_excel(conn)
    resp = make_response(xl_bytes)
    resp.headers["Content-Type"] = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    resp.headers["Content-Disposition"] = (
        f'attachment; filename="68BL_Safety_HazCom_Compliance_Binder_{date.today().isoformat()}.xlsx"'
    )
    return resp
