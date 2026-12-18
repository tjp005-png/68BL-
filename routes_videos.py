"""Flask blueprint for the 68BL Training & SOP Video Library (/training).

Provides:
- Read-only folder discovery & catalog APIs (`/api/videos`, `/api/videos/rescan`)
- Admin-authenticated metadata & folder settings APIs (`PUT /api/videos/<id>`, `DELETE`, `PUT /api/videos/settings`)
- Chunked HTTP 206 Partial Content video streaming (`/api/videos/<id>/stream`) with short-lived file handles
- Optional sidecar poster image and WebVTT closed-caption streaming
"""

from __future__ import annotations

import os
import re
import time
from contextlib import closing
from datetime import date

from flask import Blueprint, Response, abort, jsonify, render_template, request, send_file

from database import get_db_connection
from routes_admin import is_admin_authenticated
from video_services import (
    clear_missing_video_records,
    delete_missing_video_record,
    get_video_by_id,
    get_video_library_root,
    list_videos,
    record_video_view,
    resolve_safe_video_path,
    resolve_sidecar_path,
    set_video_library_root,
    sync_video_library,
    update_video_metadata,
)

videos_bp = Blueprint("videos_bp", __name__)

STREAM_CHUNK_BYTES = 1024 * 1024        # 1 MB per generator yield (reduces SMB I:\ read round-trips)
RANGE_WINDOW_BYTES = 16 * 1024 * 1024   # 16 MB max per open-ended HTTP 206 response (~6s buffer on 22 Mbps MOVs)
_PUBLIC_RESCAN_COOLDOWN_SEC = 10.0
_last_public_rescan_ts = 0.0

_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$", re.IGNORECASE)


def _today_context() -> tuple[str, str]:
    today_obj = date.today()
    return today_obj.isoformat(), today_obj.strftime("%a, %b %d, %Y").upper()


def _client_ip() -> str:
    fwd = request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
    return fwd or (request.remote_addr or "")


def _require_admin_json():
    if not is_admin_authenticated():
        return jsonify({
            "success": False,
            "error": "Admin authentication is required to manage training video metadata.",
            "login_url": "/admin/login",
        }), 401
    return None


def _parse_single_byte_range(range_header: str, file_size: int) -> tuple[int, int] | None:
    """Parse an HTTP `Range: bytes=start-end` header into inclusive `(start, end)` bounds."""
    if not range_header or file_size <= 0:
        return None
    raw = range_header.strip()
    if "," in raw:
        raw = raw.split(",", 1)[0].strip()
    m = _RANGE_RE.match(raw)
    if not m:
        return None
    start_s, end_s = m.group(1), m.group(2)
    if not start_s and not end_s:
        return None

    if not start_s:
        # Suffix range: bytes=-N
        suffix = int(end_s)
        if suffix <= 0:
            return None
        start = max(0, file_size - suffix)
        end = file_size - 1
        return start, end

    start = int(start_s)
    if start >= file_size:
        return None

    if end_s:
        end = min(int(end_s), file_size - 1)
        if end < start:
            return None
        return start, end

    # Open-ended range (bytes=start-): cap response window to 4 MB so I:\ handles close quickly
    end = min(start + RANGE_WINDOW_BYTES - 1, file_size - 1)
    return start, end


def _iter_file_slice(abs_path: str, start: int, length: int):
    remaining = length
    with open(abs_path, "rb") as fh:
        if start > 0:
            fh.seek(start)
        while remaining > 0:
            chunk = fh.read(min(STREAM_CHUNK_BYTES, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk


@videos_bp.route("/training")
@videos_bp.route("/videos")
def training_videos_page():
    today_str, today_display = _today_context()
    is_admin = is_admin_authenticated()
    deep_v = request.args.get("v", "").strip()
    initial_video_id = int(deep_v) if deep_v.isdigit() else None
    with closing(get_db_connection()) as conn:
        catalog = list_videos(
            conn,
            include_hidden=is_admin,
            include_missing=is_admin,
            force_sync=False,
        )
    return render_template(
        "training_videos.html",
        active_dept="training",
        active_page="training_videos",
        dept_title="Training & SOP Videos",
        primary_cta_url="#library",
        primary_cta_label="Browse Library",
        today_str=today_str,
        today_display=today_display,
        initial_catalog=catalog,
        initial_video_id=initial_video_id,
    )


@videos_bp.route("/api/videos", methods=["GET"])
def api_list_videos():
    is_admin = is_admin_authenticated()
    category = request.args.get("category", "")
    search = request.args.get("search", "")
    with closing(get_db_connection()) as conn:
        catalog = list_videos(
            conn,
            include_hidden=is_admin,
            include_missing=is_admin,
            category=category,
            search=search,
            force_sync=False,
        )
    return jsonify({"success": True, "is_admin": is_admin, **catalog})


@videos_bp.route("/api/videos/rescan", methods=["POST"])
def api_rescan_videos():
    global _last_public_rescan_ts
    is_admin = is_admin_authenticated()
    now_mono = time.monotonic()
    force = True
    if not is_admin:
        if (now_mono - _last_public_rescan_ts) < _PUBLIC_RESCAN_COOLDOWN_SEC:
            force = False
        else:
            _last_public_rescan_ts = now_mono

    with closing(get_db_connection()) as conn:
        sync_info = sync_video_library(conn, force=force)
        catalog = list_videos(
            conn,
            include_hidden=is_admin,
            include_missing=is_admin,
            force_sync=False,
        )
    return jsonify({
        "success": True,
        "is_admin": is_admin,
        "scanned_count": sync_info.get("scanned_count", 0),
        "added_count": sync_info.get("added_count", 0),
        "missing_count": sync_info.get("missing_count", 0),
        **catalog,
    })


@videos_bp.route("/api/videos/<int:video_id>", methods=["PUT"])
def api_update_video(video_id: int):
    auth_err = _require_admin_json()
    if auth_err:
        return auth_err
    payload = request.get_json(silent=True) or {}
    try:
        with closing(get_db_connection()) as conn:
            updated = update_video_metadata(conn, video_id, payload, ip_address=_client_ip())
        return jsonify({"success": True, "video": updated})
    except ValueError as exc:
        return jsonify({"success": False, "error": str(exc)}), 400


@videos_bp.route("/api/videos/missing", methods=["DELETE"])
def api_clear_missing_videos():
    auth_err = _require_admin_json()
    if auth_err:
        return auth_err
    with closing(get_db_connection()) as conn:
        deleted_count = clear_missing_video_records(conn, ip_address=_client_ip())
        catalog = list_videos(
            conn,
            include_hidden=True,
            include_missing=True,
            force_sync=False,
        )
    return jsonify({"success": True, "deleted_count": deleted_count, **catalog})


@videos_bp.route("/api/videos/<int:video_id>", methods=["DELETE"])
def api_delete_missing_video(video_id: int):
    auth_err = _require_admin_json()
    if auth_err:
        return auth_err
    try:
        with closing(get_db_connection()) as conn:
            delete_missing_video_record(conn, video_id, ip_address=_client_ip())
        return jsonify({"success": True, "deleted_id": video_id})
    except ValueError as exc:
        return jsonify({"success": False, "error": str(exc)}), 400


@videos_bp.route("/api/videos/settings", methods=["PUT"])
def api_update_video_settings():
    auth_err = _require_admin_json()
    if auth_err:
        return auth_err
    payload = request.get_json(silent=True) or {}
    new_root = str(payload.get("root_path") or "").strip()
    with closing(get_db_connection()) as conn:
        res = set_video_library_root(conn, new_root, ip_address=_client_ip())
        catalog = list_videos(
            conn,
            include_hidden=True,
            include_missing=True,
            force_sync=True,
        )
    return jsonify({"success": True, **res, **catalog})


@videos_bp.route("/api/videos/<int:video_id>/view", methods=["POST"])
def api_record_video_view(video_id: int):
    payload = request.get_json(silent=True) or {}
    dur_raw = payload.get("duration_seconds")
    dur_val = None
    if dur_raw is not None:
        try:
            d = float(dur_raw)
            if d > 0:
                dur_val = d
        except (TypeError, ValueError):
            dur_val = None
    with closing(get_db_connection()) as conn:
        video = get_video_by_id(conn, video_id)
        if not video or not video["is_available"] or (video["is_hidden"] and not is_admin_authenticated()):
            return jsonify({"success": False, "error": "Video not found."}), 404
        views = record_video_view(conn, video_id, duration_seconds=dur_val)
    return jsonify({"success": True, "view_count": views})


def _resolve_authorized_video(video_id: int) -> tuple[dict, str, str]:
    is_admin = is_admin_authenticated()
    with closing(get_db_connection()) as conn:
        video = get_video_by_id(conn, video_id)
        if not video or not video["is_available"]:
            abort(404)
        if video["is_hidden"] and not is_admin:
            abort(404)
        root_dir = get_video_library_root(conn)
    abs_path = resolve_safe_video_path(root_dir, video["rel_path"])
    if not abs_path:
        abort(404)
    return video, root_dir, abs_path


@videos_bp.route("/api/videos/<int:video_id>/stream", methods=["GET"])
def api_stream_video(video_id: int):
    video, _root_dir, abs_path = _resolve_authorized_video(video_id)
    try:
        st = os.stat(abs_path)
    except OSError:
        abort(404)
    file_size = int(st.st_size)
    if file_size <= 0:
        abort(404)

    mime_type = video.get("mime_type") or "video/mp4"
    etag = f'"{file_size:x}-{int(st.st_mtime):x}"'
    safe_name = os.path.basename(abs_path).replace('"', "")
    range_header = request.headers.get("Range")

    if range_header:
        parsed = _parse_single_byte_range(range_header, file_size)
        if parsed is None:
            resp = Response(status=416)
            resp.headers["Content-Range"] = f"bytes */{file_size}"
            resp.headers["Accept-Ranges"] = "bytes"
            return resp
        start, end = parsed
        length = (end - start) + 1
        resp = Response(
            _iter_file_slice(abs_path, start, length),
            status=206,
            mimetype=mime_type,
            direct_passthrough=True,
        )
        resp.headers["Content-Range"] = f"bytes {start}-{end}/{file_size}"
        resp.headers["Content-Length"] = str(length)
    else:
        resp = Response(
            _iter_file_slice(abs_path, 0, file_size),
            status=200,
            mimetype=mime_type,
            direct_passthrough=True,
        )
        resp.headers["Content-Length"] = str(file_size)

    resp.headers["Accept-Ranges"] = "bytes"
    resp.headers["ETag"] = etag
    resp.headers["Cache-Control"] = "private, max-age=3600"
    resp.headers["Content-Disposition"] = f'inline; filename="{safe_name}"'
    return resp


@videos_bp.route("/api/videos/<int:video_id>/poster", methods=["GET"])
def api_video_poster(video_id: int):
    video, root_dir, _abs_path = _resolve_authorized_video(video_id)
    poster_path, mime = resolve_sidecar_path(root_dir, video["rel_path"], "poster")
    if not poster_path:
        abort(404)
    return send_file(poster_path, mimetype=mime, conditional=True)


@videos_bp.route("/api/videos/<int:video_id>/captions.vtt", methods=["GET"])
def api_video_captions(video_id: int):
    video, root_dir, _abs_path = _resolve_authorized_video(video_id)
    vtt_path, mime = resolve_sidecar_path(root_dir, video["rel_path"], "captions")
    if not vtt_path:
        abort(404)
    return send_file(vtt_path, mimetype=mime, conditional=True)
