import json
import os
import sqlite3
import time
import threading
from contextlib import closing
from datetime import datetime
from functools import wraps
from urllib.parse import urlparse
from flask import Blueprint, render_template, request, redirect, url_for, session, send_file, flash, current_app, jsonify

import shared_state
from shared_state import APP_DIR

_INITIAL_DB_PATH = shared_state.DB_PATH
DB_PATH = shared_state.DB_PATH


def _get_active_db_path():
    if DB_PATH != _INITIAL_DB_PATH:
        return DB_PATH
    return shared_state.DB_PATH

import re

backups_bp = Blueprint('backups_bp', __name__)

I_DRIVE_DIR = os.environ.get("I_DRIVE_DIR", r"I:\Buttonwillow\LAB\Operations App")
i_drive_backup_dir = os.path.join(I_DRIVE_DIR, "backups")
drive_part = os.path.splitdrive(I_DRIVE_DIR)[0]
drive_exists = os.path.exists(drive_part + "\\") if drive_part else os.path.exists(os.path.dirname(os.path.abspath(I_DRIVE_DIR)))

if shared_state.is_test_sandbox_mode() and "BACKUP_DIR" not in os.environ:
    BACKUP_DIR = os.path.join(APP_DIR, "test_backups")
elif drive_exists:
    BACKUP_DIR = os.environ.get("BACKUP_DIR", i_drive_backup_dir)
else:
    BACKUP_DIR = os.environ.get("BACKUP_DIR", os.path.join(APP_DIR, "backups"))

_INITIAL_BACKUP_DIR = BACKUP_DIR

_SAFE_BACKUP_FILENAME_RE = re.compile(r'^[A-Za-z0-9._-]+\.db$')


def _resolve_safe_backup_path(filename: str) -> str | None:
    """Validate backup filename and guarantee containment under BACKUP_DIR (blocks Windows C:foo.db bypass)."""
    if not filename or ':' in filename or '/' in filename or '\\' in filename or '..' in filename:
        return None
    if not _SAFE_BACKUP_FILENAME_RE.match(filename):
        return None
    base_dir = os.path.abspath(BACKUP_DIR)
    candidate = os.path.abspath(os.path.join(base_dir, filename))
    try:
        if os.path.commonpath([base_dir, candidate]) != base_dir:
            return None
    except ValueError:
        return None
    return candidate


def _is_safe_redirect_url(target: str | None) -> bool:
    if not target:
        return False
    if '\\' in target or target.startswith('//'):
        return False
    parsed = urlparse(target)
    return (not parsed.scheme) and (not parsed.netloc) and target.startswith('/')


def require_auth(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not (session.get('backups_logged_in') or session.get('admin_logged_in')):
            return redirect(url_for('backups_bp.login', next=request.full_path if request.query_string else request.path))
        return f(*args, **kwargs)
    return decorated


def _record_backup_audit(action: str, summary: str, details: str = "") -> None:
    try:
        from database import get_db_connection
        from admin_services import log_admin_action
        ip_addr = request.remote_addr if request else ""
        with closing(get_db_connection()) as conn:
            log_admin_action(conn, module="BACKUPS", action=action, summary=summary, details=details, ip_address=ip_addr)
    except Exception:
        pass


def list_backup_files_summary() -> dict:
    """Return structured list and KPI summary of available database backup snapshots."""
    os.makedirs(BACKUP_DIR, exist_ok=True)
    files = []
    total_size = 0
    backup_files = sorted(
        [f for f in os.listdir(BACKUP_DIR) if f.startswith('database_backup_') and f.endswith('.db')],
        reverse=True
    )
    for f in backup_files:
        path = os.path.join(BACKUP_DIR, f)
        size_bytes = os.path.getsize(path)
        total_size += size_bytes
        try:
            ts_str = f.replace('database_backup_', '').replace('.db', '')
            dt = datetime.strptime(ts_str, '%Y%m%d_%H%M%S')
            formatted_date = dt.strftime('%Y-%m-%d %H:%M:%S')
        except Exception:
            formatted_date = datetime.fromtimestamp(os.path.getmtime(path)).strftime('%Y-%m-%d %H:%M:%S')
        files.append({
            'filename': f,
            'size': f"{size_bytes / 1024:.1f} KB",
            'date': formatted_date,
        })
    return {
        'backups': files,
        'total_backups': len(files),
        'total_size': f"{total_size / 1024:.1f} KB",
        'backup_dir': os.path.abspath(BACKUP_DIR),
        'last_backup_time': files[0]['date'] if files else "Never",
    }

SECONDARY_BACKUP_DIR = os.environ.get("SECONDARY_BACKUP_DIR", r"F:\Truck_Log_Backups")
I_DRIVE_DIR = os.environ.get("I_DRIVE_DIR", r"I:\Buttonwillow\LAB\Operations App")
I_DRIVE_UPLOADS_DIR = os.environ.get("I_DRIVE_UPLOADS_DIR", os.path.join(I_DRIVE_DIR, "uploads_backup"))
_BACKUP_LOCK = threading.Lock()

def sync_uploads_with_network():
    import shutil
    from shared_state import UPLOADS_DIR

    local_uploads_dir = UPLOADS_DIR
    if not local_uploads_dir or os.path.abspath(local_uploads_dir) == os.path.abspath(I_DRIVE_UPLOADS_DIR):
        local_uploads_dir = os.path.join(APP_DIR, "uploads", "profiles")

    if not os.path.exists(local_uploads_dir):
        try:
            os.makedirs(local_uploads_dir, exist_ok=True)
        except Exception:
            pass

    synced_to_net = 0
    restored_from_net = 0
    
    drive_part = os.path.splitdrive(I_DRIVE_UPLOADS_DIR)[0]
    drive_exists = os.path.exists(drive_part + "\\") if drive_part else os.path.exists(os.path.dirname(os.path.abspath(I_DRIVE_UPLOADS_DIR)))
    if not drive_exists:
        return synced_to_net, restored_from_net
        
    try:
        os.makedirs(I_DRIVE_UPLOADS_DIR, exist_ok=True)
        
        # 1. Sync local uploads to network I: drive
        if os.path.exists(local_uploads_dir):
            for root, dirs, files in os.walk(local_uploads_dir):
                for f in files:
                    local_path = os.path.join(root, f)
                    rel_path = os.path.relpath(local_path, local_uploads_dir)
                    net_path = os.path.join(I_DRIVE_UPLOADS_DIR, rel_path)
                    
                    if not os.path.exists(net_path) or os.path.getmtime(local_path) > os.path.getmtime(net_path):
                        os.makedirs(os.path.dirname(net_path), exist_ok=True)
                        shutil.copy2(local_path, net_path)
                        synced_to_net += 1
                        
        # 2. Restore network uploads to local machine (if local is missing them)
        if os.path.exists(I_DRIVE_UPLOADS_DIR):
            for root, dirs, files in os.walk(I_DRIVE_UPLOADS_DIR):
                for f in files:
                    net_path = os.path.join(root, f)
                    rel_path = os.path.relpath(net_path, I_DRIVE_UPLOADS_DIR)
                    local_path = os.path.join(local_uploads_dir, rel_path)
                    
                    if not os.path.exists(local_path):
                        os.makedirs(os.path.dirname(local_path), exist_ok=True)
                        shutil.copy2(net_path, local_path)
                        restored_from_net += 1
    except Exception as e:
        print(f"Warning syncing uploads with I: drive: {e}")
        
    return synced_to_net, restored_from_net

def run_backup_logic():
    active_db_path = _get_active_db_path()
    if not os.path.exists(active_db_path):
        return False, "Database file not found."

    with _BACKUP_LOCK:
        os.makedirs(BACKUP_DIR, exist_ok=True)
        
        timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        filename = f"database_backup_{timestamp}.db"
        dest_path = os.path.join(BACKUP_DIR, filename)
        
        from contextlib import closing
        secondary_msg = ""
        try:
            with closing(sqlite3.connect(active_db_path, timeout=30)) as src:
                with closing(sqlite3.connect(dest_path, timeout=30)) as dest:
                    with dest:
                        src.backup(dest)

                sandbox_local_only = shared_state.is_test_sandbox_mode() and (BACKUP_DIR == _INITIAL_BACKUP_DIR)
                if sandbox_local_only:
                    secondary_msg = " (Sandbox local backup only)"
                else:
                    # Attempt secondary backup to thumbdrive
                    if os.path.exists("F:\\"):
                        try:
                            os.makedirs(SECONDARY_BACKUP_DIR, exist_ok=True)
                            thumb_dest_path = os.path.join(SECONDARY_BACKUP_DIR, filename)
                            with closing(sqlite3.connect(thumb_dest_path, timeout=30)) as dest_thumb:
                                with dest_thumb:
                                    src.backup(dest_thumb)
                            secondary_msg += " (Also saved to F: drive)"
                            
                            # Maintain rolling window of 10 backups on thumbdrive
                            all_thumb = sorted([f for f in os.listdir(SECONDARY_BACKUP_DIR) if f.startswith('database_backup_') and f.endswith('.db')])
                            if len(all_thumb) > 10:
                                for old_file in all_thumb[:-10]:
                                    try:
                                        os.remove(os.path.join(SECONDARY_BACKUP_DIR, old_file))
                                    except OSError:
                                        pass
                        except Exception as e:
                            secondary_msg += f" (F: drive save failed: {e})"
                            
                    # Attempt I: drive sync (if the drive of I_DRIVE_DIR is mounted and we are not running directly from it)
                    i_db_path = os.path.join(I_DRIVE_DIR, "database.db")
                    drive_part = os.path.splitdrive(I_DRIVE_DIR)[0]
                    drive_exists = os.path.exists(drive_part + "\\") if drive_part else os.path.exists(os.path.dirname(os.path.abspath(I_DRIVE_DIR)))
                    if drive_exists and os.path.abspath(active_db_path) != os.path.abspath(i_db_path):
                        try:
                            os.makedirs(I_DRIVE_DIR, exist_ok=True)
                            
                            # 1. Hot backup to I:\Buttonwillow\LAB\Inventory\database.db for startup sync
                            with closing(sqlite3.connect(i_db_path, timeout=30)) as dest_i_db:
                                with dest_i_db:
                                    src.backup(dest_i_db)
                            
                            # 2. Rolling timestamped backup in I:\Buttonwillow\LAB\Inventory\backups\
                            # Skip duplicate write when primary BACKUP_DIR already points to I:\...\backups
                            i_backup_dir = os.path.join(I_DRIVE_DIR, "backups")
                            os.makedirs(i_backup_dir, exist_ok=True)
                            i_timestamped_path = os.path.join(i_backup_dir, filename)
                            if os.path.abspath(i_timestamped_path) != os.path.abspath(dest_path):
                                with closing(sqlite3.connect(i_timestamped_path, timeout=30)) as dest_i_timestamped:
                                    with dest_i_timestamped:
                                        src.backup(dest_i_timestamped)
                            
                            secondary_msg += " (Also synced to I: drive)"
                            
                            # Maintain rolling window of 10 backups on I: drive
                            all_i_backups = sorted([f for f in os.listdir(i_backup_dir) if f.startswith('database_backup_') and f.endswith('.db')])
                            if len(all_i_backups) > 10:
                                for old_file in all_i_backups[:-10]:
                                    try:
                                        os.remove(os.path.join(i_backup_dir, old_file))
                                    except OSError:
                                        pass
                        except Exception as e:
                            secondary_msg += f" (I: drive sync failed: {e})"
                            
                    # Also sync profile attachment uploads to I: drive
                    try:
                        s_count, r_count = sync_uploads_with_network()
                        if s_count > 0 or r_count > 0:
                            secondary_msg += f" (Synced {s_count} uploads to network, restored {r_count})"
                    except Exception as upload_sync_err:
                        print(f"Uploads sync error: {upload_sync_err}")
            
            # Maintain rolling window of maximum 10 backups on primary
            all_files = sorted([f for f in os.listdir(BACKUP_DIR) if f.startswith('database_backup_') and f.endswith('.db')])
            if len(all_files) > 10:
                for old_file in all_files[:-10]:
                    try:
                        os.remove(os.path.join(BACKUP_DIR, old_file))
                    except OSError:
                        pass
                        
            return True, filename + secondary_msg
        except Exception as e:
            return False, str(e)

def run_restore_logic(filename):
    from contextlib import closing
    src_path = os.path.join(BACKUP_DIR, filename)
    active_db_path = _get_active_db_path()
    
    if not os.path.exists(src_path):
        return False, "Backup file not found."
        
    with _BACKUP_LOCK:
        try:
            # Pre-restore safety snapshot so current live state is preserved before overwrite
            if os.path.exists(active_db_path):
                pre_restore_name = f"pre_restore_{datetime.now().strftime('%Y%m%d_%H%M%S')}.db"
                pre_restore_path = os.path.join(BACKUP_DIR, pre_restore_name)
                try:
                    with closing(sqlite3.connect(active_db_path, timeout=30)) as cur_live:
                        with closing(sqlite3.connect(pre_restore_path, timeout=30)) as pre_dest:
                            with pre_dest:
                                cur_live.backup(pre_dest)
                except Exception as snap_err:
                    print(f"[WARN] Failed to create pre-restore snapshot: {snap_err}")

            # SQLite online backup in reverse to restore hot
            with closing(sqlite3.connect(src_path, timeout=30)) as src:
                with closing(sqlite3.connect(active_db_path, timeout=30)) as dest:
                    with dest:
                        src.backup(dest)

            # Flush cached DB/Excel/Tonnage setup states and apply any missing migrations
            try:
                from database import clear_db_connection_caches, clear_excel_cache
                clear_db_connection_caches(active_db_path)
                clear_excel_cache()
            except Exception:
                pass
            try:
                from tonnage_services import _TONNAGE_INITIALIZED_DBS
                _TONNAGE_INITIALIZED_DBS.clear()
            except Exception:
                pass
            try:
                from migrations import upgrade_db
                upgrade_db(force=True)
            except Exception as mig_err:
                print(f"[WARN] Post-restore upgrade_db warning: {mig_err}")

            return True, "Database restored successfully (pre-restore safety backup created)."
        except Exception as e:
            return False, str(e)

def should_trigger_scheduled_las_digest(now_dt: datetime, last_digest_date: str = None) -> bool:
    """
    Return True on Monday-Friday (weekday < 5) at or after 4:45 PM (16:45)
    when the daily LAS/EOD digest has not yet been sent for that calendar date.
    Explicitly skips Saturday (weekday == 5) and Sunday (weekday == 6).
    """
    if now_dt.weekday() >= 5:
        return False
    today_str = now_dt.strftime('%Y-%m-%d')
    if last_digest_date == today_str:
        return False
    return (now_dt.hour > 16) or (now_dt.hour == 16 and now_dt.minute >= 45)


def start_backup_scheduler(app):
    import sys
    # Only skip parent process when Flask's debug auto-reloader is actually enabled.
    # In non-debug source mode (FLASK_DEBUG=0) or frozen .exe mode, WERKZEUG_RUN_MAIN is unset
    # and the scheduler MUST start so hourly backups and the 4:45 PM digest run reliably.
    debug_reloader_active = bool(app.debug or os.environ.get('FLASK_DEBUG', '0') == '1')
    if debug_reloader_active and not getattr(sys, 'frozen', False) and os.environ.get('WERKZEUG_RUN_MAIN') != 'true':
        return
    if getattr(app, '_background_scheduler_started', False):
        return
    app._background_scheduler_started = True

    def scheduler_loop():
        # Wait 5 seconds on startup to make sure system is fully initialized
        time.sleep(5)
        last_backup_time = 0
        last_digest_date = None
        while True:
            current_time = time.time()
            # Run hourly backup (every 3600 seconds)
            if current_time - last_backup_time >= 3600:
                with app.app_context():
                    try:
                        success, result = run_backup_logic()
                        if success:
                            app.logger.info(f"Automatic startup/periodic backup created: {result}")
                            last_backup_time = current_time
                        else:
                            app.logger.error(f"Automatic backup failed: {result}")
                    except Exception as e:
                        app.logger.error(f"Error running automatic backup: {e}")

            # Check for 4:45 PM (16:45) Daily LAS Summary Digest trigger (Mon-Fri only; off on Sat/Sun)
            with app.app_context():
                try:
                    now = datetime.now()
                    today_str = now.strftime('%Y-%m-%d')
                    if last_digest_date is None:
                        try:
                            from database import get_db_connection
                            with closing(get_db_connection()) as _c_dig:
                                _row_dig = _c_dig.execute("SELECT value FROM app_settings WHERE key = 'last_las_digest_date'").fetchone()
                                if _row_dig and _row_dig[0]:
                                    last_digest_date = str(_row_dig[0]).strip()
                        except Exception:
                            pass
                    if should_trigger_scheduled_las_digest(now, last_digest_date):
                        if shared_state.is_test_sandbox_mode():
                            app.logger.info("Scheduled 4:45PM LAS digest skipped automatically in test sandbox mode.")
                        else:
                            from admin_services import get_email_digest_settings
                            from email_utils import generate_and_send_las_digest
                            digest_cfg = get_email_digest_settings()
                            if digest_cfg.get('enabled', True):
                                generate_and_send_las_digest(
                                    target_date=today_str,
                                    recipient=digest_cfg.get('recipients') or None,
                                    skip_weekends=True,
                                )
                            else:
                                app.logger.info("Scheduled 4:45PM LAS digest skipped (disabled in Admin Portal).")
                        last_digest_date = today_str
                        try:
                            from database import get_db_connection
                            with closing(get_db_connection()) as _c_dig:
                                _c_dig.execute(
                                    "INSERT OR REPLACE INTO app_settings (key, value) VALUES ('last_las_digest_date', ?)",
                                    (today_str,),
                                )
                                _c_dig.commit()
                        except Exception:
                            pass
                except Exception as digest_err:
                    app.logger.error(f"Error running 4:45PM LAS digest: {digest_err}")

            # Sleep for 5 minutes between checks
            time.sleep(300)
              
    t = threading.Thread(target=scheduler_loop, daemon=True)
    t.start()

@backups_bp.route('/backups/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        from routes_admin import check_login_rate_limit, record_login_failure, clear_login_failures
        client_ip = (request.remote_addr or '').strip()
        is_limited, retry_after = check_login_rate_limit(client_ip)
        if is_limited:
            flash(f"Too many failed login attempts. Please wait {retry_after} seconds and try again.", "danger")
            return render_template('admin_login.html'), 429

        password = request.form.get('password') or ''
        from admin_services import verify_admin_password, log_admin_action
        from database import get_db_connection
        if verify_admin_password(password):
            clear_login_failures(client_ip)
            session['backups_logged_in'] = True
            session['admin_logged_in'] = True
            try:
                with closing(get_db_connection()) as conn:
                    log_admin_action(conn, module="AUTH", action="LOGIN_SUCCESS", summary="Signed in via /backups/login", ip_address=client_ip)
            except Exception:
                pass
            raw_next = request.args.get('next')
            next_url = raw_next if _is_safe_redirect_url(raw_next) else url_for('admin_bp.admin_portal', tab='backups')
            return redirect(next_url)
        else:
            record_login_failure(client_ip)
            try:
                with closing(get_db_connection()) as conn:
                    log_admin_action(conn, module="AUTH", action="LOGIN_FAILED", summary="Failed admin password attempt on /backups/login", ip_address=client_ip)
            except Exception:
                pass
            flash("Incorrect admin password. Please try again.", "danger")
            return redirect(url_for('admin_bp.admin_login', next=url_for('admin_bp.admin_portal', tab='backups')))
    raw_next = request.args.get('next')
    safe_next = raw_next if _is_safe_redirect_url(raw_next) else url_for('admin_bp.admin_portal', tab='backups')
    return redirect(url_for('admin_bp.admin_login', next=safe_next))

@backups_bp.route('/backups/logout', methods=['POST'])
@require_auth
def logout():
    session.pop('backups_logged_in', None)
    session.pop('admin_logged_in', None)
    try:
        from admin_services import log_admin_action
        from database import get_db_connection
        with closing(get_db_connection()) as conn:
            log_admin_action(conn, module="AUTH", action="LOGOUT", summary="Signed out via /backups/logout", ip_address=request.remote_addr or "")
    except Exception:
        pass
    flash("You have been logged out of the Administrator Portal.", "info")
    return redirect(url_for('admin_bp.admin_login'))

@backups_bp.route('/backups')
def backups_dashboard():
    return redirect(url_for('admin_bp.admin_portal', tab='backups'))


def _post_backup_redirect():
    return redirect(url_for('admin_bp.admin_portal', tab='backups'))


@backups_bp.route('/backups/create', methods=['POST'])
@require_auth
def create_backup():
    success, result = run_backup_logic()
    if success:
        _record_backup_audit("BACKUP_CREATED", f"Created hot backup: {result}")
        flash(f"Hot backup created successfully: {result}", "success")
    else:
        _record_backup_audit("BACKUP_FAILED", f"Hot backup failed: {result}")
        flash(f"Failed to create database backup: {result}", "danger")
    return _post_backup_redirect()

@backups_bp.route('/api/send_las_digest', methods=['POST'])
def api_send_las_digest():
    payload = request.get_json(silent=True) or {}
    target_date = payload.get('date') or request.form.get('date') or request.args.get('date')
    custom_recipient = (payload.get('recipient') or request.form.get('recipient') or request.args.get('recipient') or '').strip()

    from admin_services import get_email_digest_settings
    from routes_admin import is_admin_authenticated
    from email_utils import DEFAULT_RECIPIENT, generate_and_send_las_digest

    configured_recip = (get_email_digest_settings().get('recipients') or DEFAULT_RECIPIENT).strip()
    if custom_recipient and custom_recipient.lower() != configured_recip.lower():
        if not is_admin_authenticated():
            return jsonify({
                'success': False,
                'status': 'error',
                'error': 'Admin authentication required to send to custom recipients.',
                'message': 'Admin authentication required to send to custom recipients.',
                'login_url': '/admin/login',
            }), 401
        recipient = custom_recipient
    else:
        recipient = configured_recip

    res = generate_and_send_las_digest(target_date=target_date, recipient=recipient)
    if request.is_json or request.args.get('format') == 'json':
        return jsonify({'success': res, 'message': 'LAS summary digest sent.' if res else 'Failed or logged to fallback.'})
    
    msg_type = "success" if res else "info"
    msg_text = "LAS summary digest email sent successfully." if res else "LAS summary digest logged to fallback log (email_alerts.log)."
    flash(msg_text, msg_type)
    
    if target_date:
        redirect_url = url_for('chemist_bp.yellow_entry', date=target_date)
    else:
        redirect_url = url_for('backups_bp.backups_dashboard')
        
    return redirect(redirect_url)

@backups_bp.route('/backups/download/<filename>')
@require_auth
def download_backup(filename):
    path = _resolve_safe_backup_path(filename)
    if not path:
        return "Invalid filename", 400
        
    if not os.path.exists(path):
        return "File not found", 404

    _record_backup_audit("BACKUP_DOWNLOADED", f"Downloaded backup snapshot: {filename}")
    return send_file(path, as_attachment=True, download_name=os.path.basename(path))

@backups_bp.route('/backups/restore/<filename>', methods=['POST'])
@require_auth
def restore_backup(filename):
    path = _resolve_safe_backup_path(filename)
    if not path:
        flash("Invalid backup file.", "danger")
        return _post_backup_redirect()
        
    success, message = run_restore_logic(os.path.basename(path))
    if success:
        _record_backup_audit("BACKUP_RESTORED", f"Restored database from {filename}", details=message)
        flash(message, "success")
    else:
        _record_backup_audit("BACKUP_RESTORE_FAILED", f"Restore failed for {filename}", details=message)
        flash(message, "danger")
    return _post_backup_redirect()

@backups_bp.route('/backups/delete/<filename>', methods=['POST'])
@require_auth
def delete_backup(filename):
    path = _resolve_safe_backup_path(filename)
    if not path:
        flash("Invalid backup file.", "danger")
        return _post_backup_redirect()
        
    if os.path.exists(path):
        try:
            os.remove(path)
            _record_backup_audit("BACKUP_DELETED", f"Deleted backup snapshot: {filename}")
            flash(f"Backup {filename} deleted successfully.", "success")
        except OSError as e:
            flash(f"Failed to delete backup file: {e}", "danger")
    else:
        flash("Backup file not found.", "danger")
        
    return _post_backup_redirect()
