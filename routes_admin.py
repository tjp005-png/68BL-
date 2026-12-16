"""Flask blueprint for the password-protected 68BL Administrator Portal (/admin)."""

from __future__ import annotations

from contextlib import closing
from datetime import date
from functools import wraps
from urllib.parse import urlparse

from flask import Blueprint, flash, jsonify, redirect, render_template, request, session, url_for

from admin_services import (
    ALLOWED_BULLETIN_SEVERITIES,
    ALLOWED_PAD_STATUSES,
    ALLOWED_ZONE_STATUSES,
    PAD_STATUS_META,
    change_admin_password,
    delete_safety_bulletin,
    delete_tailgate_topic,
    get_active_safety_bulletins,
    get_admin_audit_logs,
    get_email_digest_settings,
    get_navigation_config,
    get_pad_conditions,
    get_password_source_info,
    get_safety_ppe_chips,
    get_system_health_snapshot,
    list_all_safety_bulletins,
    list_all_tailgate_topics,
    log_admin_action,
    reset_navigation_config,
    reset_pad_conditions,
    save_email_digest_settings,
    save_navigation_config,
    save_pad_conditions,
    save_safety_ppe_chips,
    set_featured_tailgate_topic,
    tail_log_file,
    upsert_safety_bulletin,
    upsert_tailgate_topic,
    verify_admin_password,
)
from database import get_db_connection

admin_bp = Blueprint("admin_bp", __name__)

VALID_ADMIN_TABS = ("backups", "safety", "pad", "email", "modules", "system", "security")


import threading as _auth_threading
import time as _auth_time
_LOGIN_FAILURES_LOCK = _auth_threading.Lock()
_LOGIN_FAILURES: dict[str, list[float]] = {}
_LOGIN_RATE_WINDOW_SECONDS = 300.0
_LOGIN_RATE_MAX_ATTEMPTS = 10


def check_login_rate_limit(ip_address: str) -> tuple[bool, int]:
    """Return (is_limited, retry_after_seconds) for failed admin login attempts from ip_address."""
    key = (ip_address or "local").strip()
    now = _auth_time.time()
    cutoff = now - _LOGIN_RATE_WINDOW_SECONDS
    with _LOGIN_FAILURES_LOCK:
        recent = [ts for ts in _LOGIN_FAILURES.get(key, []) if ts >= cutoff]
        if recent:
            _LOGIN_FAILURES[key] = recent
        else:
            _LOGIN_FAILURES.pop(key, None)
        if len(recent) >= _LOGIN_RATE_MAX_ATTEMPTS:
            retry_after = max(1, int(_LOGIN_RATE_WINDOW_SECONDS - (now - recent[0])))
            return True, retry_after
    return False, 0


def record_login_failure(ip_address: str) -> None:
    key = (ip_address or "local").strip()
    now = _auth_time.time()
    cutoff = now - _LOGIN_RATE_WINDOW_SECONDS
    with _LOGIN_FAILURES_LOCK:
        recent = [ts for ts in _LOGIN_FAILURES.get(key, []) if ts >= cutoff]
        recent.append(now)
        _LOGIN_FAILURES[key] = recent


def clear_login_failures(ip_address: str) -> None:
    key = (ip_address or "local").strip()
    with _LOGIN_FAILURES_LOCK:
        _LOGIN_FAILURES.pop(key, None)


def is_admin_authenticated() -> bool:
    return bool(session.get("admin_logged_in") or session.get("backups_logged_in"))


def _is_safe_next_url(target: str | None) -> bool:
    if not target:
        return False
    if "\\" in target or target.startswith("//"):
        return False
    parsed = urlparse(target)
    return (not parsed.scheme) and (not parsed.netloc) and target.startswith("/")


def require_admin_page(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not is_admin_authenticated():
            next_target = request.full_path if request.query_string else request.path
            return redirect(url_for("admin_bp.admin_login", next=next_target))
        return f(*args, **kwargs)

    return decorated


def require_admin_api(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not is_admin_authenticated():
            return jsonify({
                "status": "error",
                "success": False,
                "error": "Admin authentication required.",
                "message": "Admin authentication required.",
                "login_url": "/admin/login",
            }), 401
        return f(*args, **kwargs)

    return decorated


def _client_ip() -> str:
    return (request.remote_addr or "").strip()


# ---------------------------------------------------------------------------
# AUTHENTICATION
# ---------------------------------------------------------------------------

@admin_bp.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    raw_next = request.args.get("next") or request.form.get("next")
    safe_next = raw_next if _is_safe_next_url(raw_next) else url_for("admin_bp.admin_portal")

    if is_admin_authenticated() and request.method == "GET":
        return redirect(safe_next)

    if request.method == "POST":
        client_ip = _client_ip()
        is_limited, retry_after = check_login_rate_limit(client_ip)
        if is_limited:
            flash(f"Too many failed login attempts. Please wait {retry_after} seconds and try again.", "danger")
            return render_template("admin_login.html", next_url=raw_next if _is_safe_next_url(raw_next) else ""), 429

        password = request.form.get("password") or ""
        with closing(get_db_connection()) as conn:
            if verify_admin_password(password, conn=conn):
                clear_login_failures(client_ip)
                session["admin_logged_in"] = True
                session["backups_logged_in"] = True
                log_admin_action(
                    conn,
                    module="AUTH",
                    action="LOGIN_SUCCESS",
                    summary="Signed in to 68BL Administrator Portal",
                    ip_address=client_ip,
                )
                return redirect(safe_next)
            record_login_failure(client_ip)
            log_admin_action(
                conn,
                module="AUTH",
                action="LOGIN_FAILED",
                summary="Failed admin password attempt on /admin/login",
                ip_address=client_ip,
            )
        flash("Incorrect admin password. Please try again.", "danger")

    return render_template("admin_login.html", next_url=raw_next if _is_safe_next_url(raw_next) else "")


@admin_bp.route("/admin/logout", methods=["POST"])
def admin_logout():
    was_logged_in = is_admin_authenticated()
    session.pop("admin_logged_in", None)
    session.pop("backups_logged_in", None)
    if was_logged_in:
        try:
            with closing(get_db_connection()) as conn:
                log_admin_action(
                    conn,
                    module="AUTH",
                    action="LOGOUT",
                    summary="Signed out of 68BL Administrator Portal",
                    ip_address=_client_ip(),
                )
        except Exception:
            pass
    flash("You have been signed out of the Administrator Portal.", "info")
    return redirect(url_for("admin_bp.admin_login"))


# ---------------------------------------------------------------------------
# MAIN ADMINISTRATOR PORTAL WORKSPACE
# ---------------------------------------------------------------------------

@admin_bp.route("/admin")
@require_admin_page
def admin_portal():
    active_tab = (request.args.get("tab") or "backups").strip().lower()
    if active_tab not in VALID_ADMIN_TABS:
        active_tab = "backups"

    from routes_backups import list_backup_files_summary

    backup_summary = list_backup_files_summary()
    today_str = date.today().isoformat()

    with closing(get_db_connection()) as conn:
        bulletins = list_all_safety_bulletins(conn)
        active_bulletins = get_active_safety_bulletins(conn)
        tailgate_topics = list_all_tailgate_topics(conn)
        ppe_chips = get_safety_ppe_chips(conn)
        pad_conditions = get_pad_conditions(conn)
        email_settings = get_email_digest_settings(conn)
        nav_config = get_navigation_config(conn, bypass_cache=True)
        system_health = get_system_health_snapshot(conn)
        password_info = get_password_source_info(conn)
        audit_logs = get_admin_audit_logs(conn, limit=120)

    app_log = tail_log_file("app", max_lines=100)
    email_log = tail_log_file("email", max_lines=100)

    return render_template(
        "admin.html",
        active_page="admin",
        active_tab=active_tab,
        today_str=today_str,
        backup_summary=backup_summary,
        bulletins=bulletins,
        active_bulletins_count=len(active_bulletins),
        tailgate_topics=tailgate_topics,
        ppe_chips=ppe_chips,
        pad_conditions=pad_conditions,
        pad_status_options=ALLOWED_PAD_STATUSES,
        pad_status_meta=PAD_STATUS_META,
        zone_status_options=ALLOWED_ZONE_STATUSES,
        severity_options=ALLOWED_BULLETIN_SEVERITIES,
        email_settings=email_settings,
        nav_config=nav_config,
        system_health=system_health,
        password_info=password_info,
        audit_logs=audit_logs,
        app_log=app_log,
        email_log=email_log,
    )


def _emit_home_update(source: str) -> None:
    try:
        from shared_state import socketio
        socketio.emit("home_update", {"source": source})
    except Exception:
        pass


# ---------------------------------------------------------------------------
# SAFETY BULLETINS, TAILGATE TOPICS & PPE CHIPS API
# ---------------------------------------------------------------------------

@admin_bp.route("/api/admin/bulletins", methods=["GET", "POST"])
@require_admin_api
def api_admin_bulletins():
    with closing(get_db_connection()) as conn:
        if request.method == "GET":
            return jsonify({"status": "success", "bulletins": list_all_safety_bulletins(conn)})
        payload = request.get_json(silent=True) or request.form.to_dict()
        try:
            saved = upsert_safety_bulletin(conn, payload, ip_address=_client_ip())
            _emit_home_update("bulletins")
            return jsonify(
                {
                    "status": "success",
                    "bulletin": saved,
                    "bulletins": list_all_safety_bulletins(conn),
                    "active_count": len(get_active_safety_bulletins(conn)),
                }
            )
        except ValueError as exc:
            return jsonify({"status": "error", "message": str(exc)}), 400


@admin_bp.route("/api/admin/bulletins/<int:bulletin_id>/delete", methods=["POST"])
@require_admin_api
def api_admin_delete_bulletin(bulletin_id: int):
    with closing(get_db_connection()) as conn:
        try:
            delete_safety_bulletin(conn, bulletin_id, ip_address=_client_ip())
            _emit_home_update("bulletins")
            return jsonify(
                {
                    "status": "success",
                    "bulletins": list_all_safety_bulletins(conn),
                    "active_count": len(get_active_safety_bulletins(conn)),
                }
            )
        except ValueError as exc:
            return jsonify({"status": "error", "message": str(exc)}), 404


@admin_bp.route("/api/admin/tailgate-topics", methods=["GET", "POST"])
@require_admin_api
def api_admin_tailgate_topics():
    with closing(get_db_connection()) as conn:
        if request.method == "GET":
            return jsonify({"status": "success", "topics": list_all_tailgate_topics(conn)})
        payload = request.get_json(silent=True) or request.form.to_dict()
        try:
            saved = upsert_tailgate_topic(conn, payload, ip_address=_client_ip())
            _emit_home_update("tailgate_topics")
            return jsonify(
                {
                    "status": "success",
                    "topic": saved,
                    "topics": list_all_tailgate_topics(conn),
                }
            )
        except ValueError as exc:
            return jsonify({"status": "error", "message": str(exc)}), 400


@admin_bp.route("/api/admin/tailgate-topics/<int:topic_id>/feature", methods=["POST"])
@require_admin_api
def api_admin_feature_topic(topic_id: int):
    payload = request.get_json(silent=True) or {}
    featured = payload.get("featured", True)
    with closing(get_db_connection()) as conn:
        try:
            updated = set_featured_tailgate_topic(conn, topic_id, featured=bool(featured), ip_address=_client_ip())
            _emit_home_update("tailgate_topics")
            return jsonify(
                {
                    "status": "success",
                    "topic": updated,
                    "topics": list_all_tailgate_topics(conn),
                }
            )
        except ValueError as exc:
            return jsonify({"status": "error", "message": str(exc)}), 404


@admin_bp.route("/api/admin/tailgate-topics/<int:topic_id>/delete", methods=["POST"])
@require_admin_api
def api_admin_delete_topic(topic_id: int):
    with closing(get_db_connection()) as conn:
        try:
            delete_tailgate_topic(conn, topic_id, ip_address=_client_ip())
            _emit_home_update("tailgate_topics")
            return jsonify({"status": "success", "topics": list_all_tailgate_topics(conn)})
        except ValueError as exc:
            return jsonify({"status": "error", "message": str(exc)}), 404


@admin_bp.route("/api/admin/safety-chips", methods=["POST"])
@require_admin_api
def api_admin_safety_chips():
    payload = request.get_json(silent=True) or {}
    chips = payload.get("chips")
    if isinstance(chips, str):
        chips = [line.strip() for line in chips.splitlines() if line.strip()]
    with closing(get_db_connection()) as conn:
        try:
            saved = save_safety_ppe_chips(conn, chips or [], ip_address=_client_ip())
            _emit_home_update("safety_chips")
            return jsonify({"status": "success", "chips": saved})
        except ValueError as exc:
            return jsonify({"status": "error", "message": str(exc)}), 400


# ---------------------------------------------------------------------------
# PAD CONDITIONS & PER-ZONE STATUS API
# ---------------------------------------------------------------------------

@admin_bp.route("/api/admin/pad-conditions", methods=["GET", "POST"])
@require_admin_api
def api_admin_pad_conditions():
    with closing(get_db_connection()) as conn:
        if request.method == "GET":
            return jsonify({"status": "success", "pad_conditions": get_pad_conditions(conn)})
        payload = request.get_json(silent=True) or {}
        try:
            saved = save_pad_conditions(conn, payload, ip_address=_client_ip())
            _emit_home_update("pad_conditions")
            return jsonify({"status": "success", "pad_conditions": saved})
        except ValueError as exc:
            return jsonify({"status": "error", "message": str(exc)}), 400


@admin_bp.route("/api/admin/pad-conditions/reset", methods=["POST"])
@require_admin_api
def api_admin_pad_conditions_reset():
    with closing(get_db_connection()) as conn:
        saved = reset_pad_conditions(conn, ip_address=_client_ip())
    _emit_home_update("pad_conditions")
    return jsonify({"status": "success", "pad_conditions": saved})


# ---------------------------------------------------------------------------
# EMAIL DIGEST & LOGS API
# ---------------------------------------------------------------------------

@admin_bp.route("/api/admin/email-settings", methods=["GET", "POST"])
@require_admin_api
def api_admin_email_settings():
    with closing(get_db_connection()) as conn:
        if request.method == "GET":
            return jsonify({"status": "success", "email_settings": get_email_digest_settings(conn)})
        payload = request.get_json(silent=True) or request.form.to_dict()
        recipients = payload.get("recipients", "")
        raw_enabled = payload.get("enabled", True)
        enabled = raw_enabled is True or str(raw_enabled).strip().lower() in ("1", "true", "on", "yes")
        try:
            saved = save_email_digest_settings(conn, recipients, enabled=enabled, ip_address=_client_ip())
            return jsonify({"status": "success", "email_settings": saved})
        except ValueError as exc:
            return jsonify({"status": "error", "message": str(exc)}), 400


@admin_bp.route("/api/admin/email-digest/send-now", methods=["POST"])
@require_admin_api
def api_admin_send_digest_now():
    payload = request.get_json(silent=True) or request.form.to_dict()
    target_date = (payload.get("date") or date.today().isoformat()).strip()
    with closing(get_db_connection()) as conn:
        cfg = get_email_digest_settings(conn)
        recipient = (payload.get("recipient") or cfg.get("recipients") or "").strip()
        from email_utils import generate_and_send_las_digest

        sent = generate_and_send_las_digest(target_date=target_date, recipient=recipient)
        log_admin_action(
            conn,
            module="EMAIL",
            action="DIGEST_SENT" if sent else "DIGEST_LOGGED_FALLBACK",
            summary=f"Manual EOD/LAS digest triggered for {target_date}",
            details=f"recipients={recipient}",
            ip_address=_client_ip(),
        )
    return jsonify(
        {
            "status": "success",
            "sent": bool(sent),
            "message": (
                f"EOD/LAS Digest dispatched for {target_date}."
                if sent
                else f"Digest for {target_date} written to local fallback log (email_alerts.log)."
            ),
            "recipient": recipient,
            "date": target_date,
        }
    )


@admin_bp.route("/api/admin/logs/<log_kind>", methods=["GET"])
@require_admin_api
def api_admin_logs(log_kind: str):
    if log_kind not in ("app", "email"):
        return jsonify({"status": "error", "message": "Invalid log type."}), 400
    max_lines = request.args.get("lines", default=120, type=int)
    return jsonify({"status": "success", "log": tail_log_file(log_kind, max_lines=max_lines)})


# ---------------------------------------------------------------------------
# SYSTEM HEALTH & MAINTENANCE API
# ---------------------------------------------------------------------------

@admin_bp.route("/api/admin/system/health", methods=["GET"])
@require_admin_api
def api_admin_system_health():
    with closing(get_db_connection()) as conn:
        snapshot = get_system_health_snapshot(conn)
    return jsonify({"status": "success", "health": snapshot})


@admin_bp.route("/api/admin/system/sync-master-profile", methods=["POST"])
@require_admin_api
def api_admin_sync_master_profile():
    from database import auto_sanitize_expired_profiles, clear_excel_cache, ensure_profile_exists
    import shared_state

    clear_excel_cache()
    today_str = date.today().isoformat()
    synced = 0
    mp_path = shared_state.get_master_excel_path()
    with closing(get_db_connection()) as conn:
        rows = conn.execute(
            "SELECT DISTINCT TRIM(UPPER(profile_number)) AS p FROM daily_schedule WHERE schedule_date >= ?",
            (today_str,),
        ).fetchall()
        for r in rows:
            prof = r["p"]
            if prof and prof != "BLCBPNONEB":
                try:
                    ensure_profile_exists(conn, prof, force_refresh=False, commit=False)
                    synced += 1
                except Exception:
                    pass
        conn.commit()
        auto_sanitize_expired_profiles(conn)
        log_admin_action(
            conn,
            module="SYSTEM",
            action="MASTER_PROFILE_SYNC",
            summary=f"Cleared Master Profile cache & refreshed {synced} upcoming scheduled profile(s)",
            details=f"excel_path={mp_path or 'not found'}",
            ip_address=_client_ip(),
        )
        health = get_system_health_snapshot(conn)
    return jsonify(
        {
            "status": "success",
            "message": f"Master Profile cache reloaded and {synced} upcoming profile(s) synchronized.",
            "synced_count": synced,
            "health": health,
        }
    )


@admin_bp.route("/api/admin/system/sync-uploads", methods=["POST"])
@require_admin_api
def api_admin_sync_uploads():
    from routes_backups import sync_uploads_with_network

    synced_to_net, restored_from_net = sync_uploads_with_network()
    with closing(get_db_connection()) as conn:
        log_admin_action(
            conn,
            module="SYSTEM",
            action="UPLOADS_SYNC",
            summary=f"Network uploads sync complete ({synced_to_net} pushed, {restored_from_net} restored)",
            ip_address=_client_ip(),
        )
        health = get_system_health_snapshot(conn)
    return jsonify(
        {
            "status": "success",
            "message": f"Uploads sync finished: {synced_to_net} pushed to I: drive, {restored_from_net} restored locally.",
            "synced_to_net": synced_to_net,
            "restored_from_net": restored_from_net,
            "health": health,
        }
    )


@admin_bp.route("/api/admin/system/sync-sds-lab", methods=["POST"])
@require_admin_api
def api_admin_sync_sds_lab():
    from safety_services import sync_lab_inventory_chemicals

    with closing(get_db_connection()) as conn:
        res = sync_lab_inventory_chemicals(conn, commit=True)
        log_admin_action(
            conn,
            module="SYSTEM",
            action="SDS_LAB_SYNC",
            summary=f"Synced Lab Inventory chemicals into Safety SDS registry (added={res.get('added', 0)}, updated={res.get('updated', 0)})",
            ip_address=_client_ip(),
        )
        health = get_system_health_snapshot(conn)
    return jsonify(
        {
            "status": "success",
            "message": f"Lab Inventory -> Safety SDS sync complete ({res.get('added', 0)} added, {res.get('updated', 0)} updated).",
            "result": res,
            "health": health,
        }
    )


# ---------------------------------------------------------------------------
# SECURITY & AUDIT LOG API
# ---------------------------------------------------------------------------

@admin_bp.route("/api/admin/security/change-password", methods=["POST"])
@require_admin_api
def api_admin_change_password():
    payload = request.get_json(silent=True) or request.form.to_dict()
    current_pwd = payload.get("current_password") or ""
    new_pwd = payload.get("new_password") or ""
    confirm_pwd = payload.get("confirm_password") or ""
    with closing(get_db_connection()) as conn:
        try:
            res = change_admin_password(
                conn,
                current_password=current_pwd,
                new_password=new_pwd,
                confirm_password=confirm_pwd,
                ip_address=_client_ip(),
            )
            return jsonify(
                {
                    "status": "success",
                    "message": "Admin password updated successfully.",
                    "updated_at": res["updated_at"],
                    "password_info": get_password_source_info(conn),
                }
            )
        except ValueError as exc:
            return jsonify({"status": "error", "message": str(exc)}), 400


@admin_bp.route("/api/admin/audit-log", methods=["GET"])
@require_admin_api
def api_admin_audit_log():
    module_filter = (request.args.get("module") or "ALL").strip().upper()
    limit = request.args.get("limit", default=120, type=int)
    with closing(get_db_connection()) as conn:
        logs = get_admin_audit_logs(conn, module_filter=module_filter, limit=limit)
    return jsonify({"status": "success", "logs": logs})


# ---------------------------------------------------------------------------
# PORTAL MODULES & NAVIGATION API
# ---------------------------------------------------------------------------

@admin_bp.route("/api/admin/navigation", methods=["GET", "POST"])
@require_admin_api
def api_admin_navigation():
    with closing(get_db_connection()) as conn:
        if request.method == "GET":
            cfg = get_navigation_config(conn, bypass_cache=True)
            return jsonify({"status": "success", "navigation": cfg})
        payload = request.get_json(silent=True) or {}
        try:
            saved = save_navigation_config(conn, payload, ip_address=_client_ip())
            return jsonify({
                "status": "success",
                "message": "Navigation layout and module visibility saved.",
                "navigation": saved,
            })
        except ValueError as exc:
            return jsonify({"status": "error", "message": str(exc)}), 400


@admin_bp.route("/api/admin/navigation/reset", methods=["POST"])
@require_admin_api
def api_admin_navigation_reset():
    with closing(get_db_connection()) as conn:
        cfg = reset_navigation_config(conn, ip_address=_client_ip())
    return jsonify({
        "status": "success",
        "message": "Portal modules and navigation restored to defaults.",
        "navigation": cfg,
    })

