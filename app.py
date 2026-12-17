import warnings
warnings.filterwarnings('ignore', category=UserWarning, module='openpyxl')
print("[DEBUG] 1. Importing python modules...")
import sys
import time
import sqlite3
from datetime import date, datetime, timedelta
from contextlib import closing
from flask import Flask, g, jsonify, redirect, render_template, request
from werkzeug.exceptions import HTTPException
print("[DEBUG] 2. Python standard/Flask modules imported.")

# Import Blueprints
print("[DEBUG] 2.1 Importing routes_receiving...")
from routes_receiving import receiving_bp
print("[DEBUG] 2.2 Importing routes_chemist...")
from routes_chemist import chemist_bp
print("[DEBUG] 2.3 Importing routes_reports...")
from routes_reports import reports_bp
print("[DEBUG] 2.4 Importing routes_schedule...")
from routes_schedule import schedule_bp
print("[DEBUG] 2.5 Importing routes_stu...")
from routes_stu import stu_bp
print("[DEBUG] 2.6 Importing routes_approvals...")
from routes_approvals import approvals_bp
print("[DEBUG] 2.7 Importing shared_state...")
from shared_state import socketio
import sys
import os

print("[DEBUG] 2.8 Importing routes_backups...")
from routes_backups import backups_bp, start_backup_scheduler
print("[DEBUG] 2.85 Importing routes_lab_inventory...")
from routes_lab_inventory import lab_inventory_bp
print("[DEBUG] 2.86 Importing routes_departments...")
from routes_departments import departments_bp
print("[DEBUG] 2.87 Importing routes_safety...")
from routes_safety import safety_bp
print("[DEBUG] 2.875 Importing routes_videos...")
from routes_videos import videos_bp
print("[DEBUG] 2.88 Importing routes_admin...")
from routes_admin import admin_bp, is_admin_authenticated
print("[DEBUG] 2.9 All imports complete.")

if getattr(sys, 'frozen', False):
    template_folder = os.path.join(sys._MEIPASS, 'templates')
    static_folder = os.path.join(sys._MEIPASS, 'static')
    app = Flask(__name__, template_folder=template_folder, static_folder=static_folder)
else:
    app = Flask(__name__)

import logging
from logging.handlers import RotatingFileHandler

def _init_logging(app_instance):
    try:
        import shared_state
        log_dir = os.path.join(getattr(shared_state, 'APP_DIR', os.getcwd()), 'logs')
        os.makedirs(log_dir, exist_ok=True)
        log_file = os.path.join(log_dir, 'app.log')
        file_handler = RotatingFileHandler(log_file, maxBytes=1024 * 1024, backupCount=5, encoding='utf-8')
        file_handler.setFormatter(logging.Formatter('[%(asctime)s] %(levelname)s in %(module)s: %(message)s'))
        file_handler.setLevel(logging.INFO)
        app_instance.logger.addHandler(file_handler)
        app_instance.logger.setLevel(logging.INFO)
    except Exception as e:
        print(f"Failed to configure file logging: {e}")

_init_logging(app)
_APP_START_MONOTONIC = time.monotonic()


@app.errorhandler(Exception)
def _handle_unhandled_exception(exc):
    if isinstance(exc, HTTPException):
        return exc
    try:
        app.logger.exception(
            "Unhandled 500 error on %s %s from %s",
            request.method,
            request.path,
            request.remote_addr,
        )
    except Exception:
        app.logger.exception("Unhandled 500 error")
    if request.path.lower().startswith('/api/'):
        return jsonify({
            'status': 'error',
            'error': 'Internal server error. Details have been recorded in logs/app.log.',
        }), 500
    return (
        "<!DOCTYPE html><html><head><meta charset='utf-8'><title>Server Error - 68BL</title></head>"
        "<body style='font-family:Segoe UI,Arial,sans-serif;max-width:600px;margin:48px auto;padding:24px;color:#111827;'>"
        "<h2 style='color:#970000;margin-top:0;'>68BL Operations Portal — Unexpected Error</h2>"
        "<p>An unexpected error occurred while processing your request. The full error details have been logged in "
        "<code>logs/app.log</code> (viewable under <strong>Admin Portal &rarr; System Logs</strong>).</p>"
        "<p><a href='/' style='color:#970000;font-weight:700;'>&larr; Return to Facility Overview</a></p>"
        "</body></html>"
    ), 500


@app.route('/api/health')
def api_health_check():
    import shared_state as _shared_state
    from database import get_db_connection as _get_db_conn
    db_ok = False
    journal_mode = 'UNKNOWN'
    try:
        with closing(_get_db_conn()) as conn:
            conn.execute('SELECT 1').fetchone()
            jm_row = conn.execute('PRAGMA journal_mode').fetchone()
            journal_mode = str(jm_row[0]).upper() if jm_row else 'UNKNOWN'
            db_ok = True
    except Exception as exc:
        app.logger.warning(f"Health check DB probe failed: {exc}")

    mp_path = _shared_state.get_master_excel_path()
    mp_connected = bool(mp_path and os.path.exists(mp_path))
    uptime_sec = max(0, int(time.monotonic() - _APP_START_MONOTONIC))
    payload = {
        'status': 'ok' if db_ok else 'degraded',
        'mode': 'sandbox' if is_running_test_server() else 'production',
        'uptime_seconds': uptime_sec,
        'database': {
            'ok': db_ok,
            'journal_mode': journal_mode,
        },
        'master_profile': {
            'connected': mp_connected,
        },
    }
    return jsonify(payload), (200 if db_ok else 503)

def _get_or_create_secret_key():
    env_key = os.environ.get('FLASK_SECRET_KEY')
    if env_key:
        return env_key
    try:
        import shared_state
        key_path = os.path.join(getattr(shared_state, 'APP_DIR', os.getcwd()), '.secret_key')
        if os.path.exists(key_path):
            with open(key_path, 'rb') as f:
                k = f.read().strip()
                if k:
                    return k
        import secrets
        new_k = secrets.token_hex(32).encode('utf-8')
        with open(key_path, 'wb') as f:
            f.write(new_k)
        return new_k
    except Exception:
        import secrets
        return secrets.token_hex(32).encode('utf-8')

app.secret_key = _get_or_create_secret_key()
app.config['MAX_CONTENT_LENGTH'] = 32 * 1024 * 1024  # 32 MB upload safety cap
app.config['SESSION_COOKIE_HTTPONLY'] = True
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
app.config['TEMPLATES_AUTO_RELOAD'] = (os.environ.get('FLASK_DEBUG', '0') == '1')


@app.after_request
def _set_security_headers(response):
    response.headers.setdefault('X-Content-Type-Options', 'nosniff')
    return response


socketio.init_app(app)

import html
import re

def is_running_test_server():
    port_env = os.environ.get('PORT', '')
    db_env = os.environ.get('DB_PATH', '')
    return (
        port_env == '5002' or 
        'test_database' in db_env.lower() or 
        'truck_log_app_dev' in os.getcwd().lower() or 
        os.environ.get('FLASK_ENV') == 'development'
    )

def get_active_git_branch():
    try:
        base_dir = os.path.dirname(os.path.abspath(__file__))
        head_path = os.path.join(base_dir, '.git', 'HEAD')
        if os.path.exists(head_path):
            with open(head_path, 'r', encoding='utf-8') as f:
                head_val = f.read().strip()
            if head_val.startswith('ref: refs/heads/'):
                return head_val[len('ref: refs/heads/'):]
            if head_val:
                return head_val[:8]
    except Exception:
        pass
    return os.environ.get('GIT_BRANCH', 'unknown')

def _get_request_nav_config():
    cached = getattr(g, '_nav_config', None)
    if cached is not None:
        return cached
    try:
        from admin_services import get_navigation_config
        cfg = get_navigation_config()
    except Exception:
        from admin_services import _clone_default_navigation_config
        cfg = _clone_default_navigation_config()
    g._nav_config = cfg
    return cfg


def _get_nav_request_args():
    try:
        return request.args
    except RuntimeError:
        return {}


def _get_nav_request_path():
    try:
        return request.path or ''
    except RuntimeError:
        return ''


def _get_nav_is_admin():
    try:
        return bool(is_admin_authenticated())
    except RuntimeError:
        return False


app.jinja_env.globals['get_portal_nav_config'] = _get_request_nav_config
app.jinja_env.globals['nav_request_args'] = _get_nav_request_args
app.jinja_env.globals['nav_request_path'] = _get_nav_request_path
app.jinja_env.globals['nav_is_admin_logged_in'] = _get_nav_is_admin


@app.before_request
def enforce_module_visibility():
    from admin_services import get_effective_home_url, resolve_module_key_for_path
    mod_key = resolve_module_key_for_path(request.path, request.method)
    if not mod_key:
        return None
    nav_cfg = _get_request_nav_config()
    mod = next((m for m in nav_cfg.get('modules', []) if m.get('key') == mod_key), None)
    if not mod or mod.get('enabled', True) or mod.get('locked_enabled', False):
        return None
    if is_admin_authenticated():
        g.hidden_module_preview = True
        g.hidden_module_label = mod.get('label') or mod_key
        g.hidden_module_key = mod_key
        return None
    if request.path.lower().startswith('/api/'):
        return jsonify({
            'status': 'error',
            'message': f"Module '{mod.get('label', mod_key)}' is currently disabled by administrator.",
        }), 403
    target_home = get_effective_home_url(nav_cfg)
    if target_home and target_home.rstrip('/') != request.path.rstrip('/'):
        return redirect(target_home, code=302)
    return redirect('/admin/login', code=302)


@app.context_processor
def inject_server_mode():
    is_test = is_running_test_server()
    nav_cfg = _get_request_nav_config()
    enabled_map = {m['key']: bool(m.get('enabled', True)) for m in nav_cfg.get('modules', [])}
    from admin_services import get_effective_home_url
    return {
        'is_test_server': is_test,
        'active_git_branch': get_active_git_branch() if is_test else None,
        'is_admin_logged_in': is_admin_authenticated(),
        'nav_config': nav_cfg,
        'enabled_modules': enabled_map,
        'effective_home_url': get_effective_home_url(nav_cfg),
        'hidden_module_preview': bool(getattr(g, 'hidden_module_preview', False)),
        'wb_asset_v': get_workbench_asset_version(),
    }

_WB_ASSET_VERSION_CACHE = {}

def get_workbench_asset_version():
    """Short content hash of the shared hub CSS/JS. Changes automatically on every deploy so
    browsers fetch fresh files instead of reusing a stale cached copy (no Ctrl+F5 needed)."""
    if 'v' in _WB_ASSET_VERSION_CACHE:
        return _WB_ASSET_VERSION_CACHE['v']
    import hashlib
    h = hashlib.md5()
    try:
        static_dir = app.static_folder or os.path.join(os.path.dirname(__file__), 'static')
        for rel in ('css/workbench.css', 'js/workbench.js'):
            fp = os.path.join(static_dir, rel)
            if os.path.exists(fp):
                with open(fp, 'rb') as fh:
                    h.update(fh.read())
        ver = h.hexdigest()[:10]
    except Exception:
        ver = str(int(time.time()))
    _WB_ASSET_VERSION_CACHE['v'] = ver
    return ver

@app.url_defaults
def hashed_url_for_static_file(endpoint, values):
    if 'static' in endpoint:
        filename = values.get('filename')
        if filename:
            try:
                static_dir = app.static_folder or os.path.join(os.path.dirname(__file__), 'static')
                file_path = os.path.join(static_dir, filename)
                if os.path.exists(file_path):
                    values['v'] = int(os.path.getmtime(file_path))
            except Exception:
                pass

@app.after_request
def add_header(response):
    if request.path in ('/static/css/workbench.css', '/static/js/workbench.js'):
        response.headers['Cache-Control'] = 'public, no-cache'
    elif request.path.startswith('/static/'):
        response.headers['Cache-Control'] = 'public, max-age=86400'
        if 'Pragma' in response.headers:
            del response.headers['Pragma']
        if 'Expires' in response.headers:
            del response.headers['Expires']
    else:
        response.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, post-check=0, pre-check=0, max-age=0'
        response.headers['Pragma'] = 'no-cache'
        response.headers['Expires'] = '-1'

    show_test_banner = is_running_test_server()
    show_hidden_banner = bool(getattr(g, 'hidden_module_preview', False))
    if (show_test_banner or show_hidden_banner) and response.status_code == 200 and 'text/html' in response.headers.get('Content-Type', ''):
        try:
            content = response.get_data(as_text=True)
            if '<body' in content:
                injected_html = ''
                if show_test_banner:
                    branch_name = get_active_git_branch()
                    branch_safe = html.escape(branch_name)
                    if branch_name.lower() == 'testing':
                        branch_badge = (
                            f'<span title="Active Git branch checked out in workspace" '
                            f'style="background: rgba(34, 197, 94, 0.16); color: #86EFAC; border: 1px solid rgba(34, 197, 94, 0.35); '
                            f'font-weight: 700; font-size: 10.5px; padding: 1px 7px; border-radius: 4px; font-family: ui-monospace, monospace;">'
                            f'branch: {branch_safe}</span>'
                        )
                    else:
                        branch_badge = (
                            f'<span title="Workspace is NOT on testing branch! Run run_test_server.bat to switch to testing." '
                            f'style="background: rgba(239, 68, 68, 0.22); color: #FCA5A5; border: 1px solid rgba(239, 68, 68, 0.45); '
                            f'font-weight: 700; font-size: 10.5px; padding: 1px 7px; border-radius: 4px; font-family: ui-monospace, monospace;">'
                            f'branch: {branch_safe} (NOT testing)</span>'
                        )
                    remote_ip = (request.remote_addr or '').strip()
                    can_pull_live_db = (remote_ip in ('127.0.0.1', '::1', 'localhost', '')) or is_admin_authenticated()
                    pull_btn_html = (
                        '<button type="button" id="btnPullLiveDb" onclick="pullLiveTestDb()" style="background: rgba(147, 197, 253, 0.14); color: #93C5FD; border: 1px solid rgba(147, 197, 253, 0.35); font-size: 10.5px; font-weight: 700; border-radius: 4px; padding: 1px 8px; cursor: pointer; display: inline-flex; align-items: center; gap: 4px; white-space: nowrap; transition: background 0.15s;" onmouseover="this.style.background=\'rgba(147, 197, 253, 0.25)\'" onmouseout="this.style.background=\'rgba(147, 197, 253, 0.14)\'">'
                        'Pull Live DB Data</button>'
                        if can_pull_live_db else ''
                    )
                    pull_script_html = (
                        '<script>'
                        'window.pullLiveTestDb = function() {'
                        '  var confirmMsg = "Pull a fresh snapshot of the live production database into test_database.db? This will update test profiles, schedule, truck logs, and drums with live data. Production is completely untouched.";'
                        '  if (!window.confirm(confirmMsg)) return;'
                        '  var btn = document.getElementById("btnPullLiveDb");'
                        '  if (btn) { btn.innerText = "⏳ Pulling Live Data..."; btn.disabled = true; btn.style.opacity = "0.7"; }'
                        '  fetch("/api/test/pull_live_db", { method: "POST", headers: { "Content-Type": "application/json" } })'
                        '    .then(function(r) { return r.json(); })'
                        '    .then(function(data) {'
                        '      if (data.status === "success") {'
                        '        if (btn) btn.innerText = "✅ DB Pulled! Reloading...";'
                        '        alert("✅ " + data.message);'
                        '        window.location.reload();'
                        '      } else {'
                        '        alert("❌ Error: " + (data.message || "Unknown error"));'
                        '        if (btn) { btn.innerText = "🔄 Pull Live DB Data"; btn.disabled = false; btn.style.opacity = "1"; }'
                        '      }'
                        '    })'
                        '    .catch(function(err) {'
                        '      alert("❌ Request failed: " + err);'
                        '      if (btn) { btn.innerText = "🔄 Pull Live DB Data"; btn.disabled = false; btn.style.opacity = "1"; }'
                        '    });'
                        '};'
                        '</script>'
                        if can_pull_live_db else ''
                    )
                    injected_html += (
                        '<div class="d-print-none" style="background: #1E293B; color: #E2E8F0; '
                        'font-weight: 600; font-size: 11px; padding: 3px 14px; min-height: 26px; '
                        'position: sticky; top: 0; z-index: 1025; border-bottom: 2px solid #F59E0B; '
                        'display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap;">'
                        '<div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap;">'
                        '<span style="background: rgba(245, 158, 11, 0.16); color: #FCD34D; border: 1px solid rgba(245, 158, 11, 0.35); '
                        'font-weight: 800; font-size: 10px; padding: 1px 6px; border-radius: 4px; letter-spacing: 0.04em;">TEST SANDBOX</span>'
                        + branch_badge +
                        '<span style="white-space: nowrap; color: #CBD5E1; font-family: ui-monospace, monospace;">Port <b>5002</b> &bull; DB: test_database.db</span>'
                        '</div>'
                        '<div style="display: flex; align-items: center; gap: 10px;">'
                        '<span style="white-space: nowrap; color: #94A3B8;" class="d-none d-md-inline">Production (Port 5000) isolated</span>'
                        + pull_btn_html +
                        '</div>'
                        '</div>'
                        + pull_script_html
                    )
                    content = re.sub(r'<title>', f'<title>[TEST SERVER - {branch_safe}] ', content, count=1, flags=re.IGNORECASE)
                if show_hidden_banner:
                    mod_label_safe = html.escape(str(getattr(g, 'hidden_module_label', 'Hidden Module')))
                    injected_html += (
                        '<div id="hiddenModuleAdminBanner" class="d-print-none" style="background: #FFFBEB; color: #78350F; '
                        'font-size: 11.5px; font-weight: 600; padding: 4px 14px; border-bottom: 1px solid #F59E0B; '
                        'display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap;">'
                        '<div style="display: flex; align-items: center; gap: 8px;">'
                        '<span style="background: #FEF3C7; color: #92400E; border: 1px solid #F59E0B; font-size: 10px; font-weight: 800; '
                        'padding: 1px 6px; letter-spacing: 0.04em;">HIDDEN MODULE — ADMIN PREVIEW</span>'
                        f'<span><b>{mod_label_safe}</b> is hidden from standard users and redirects them to the home page.</span>'
                        '</div>'
                        '<a href="/admin?tab=modules" style="color: #970000; font-weight: 700; text-decoration: none; white-space: nowrap;">'
                        'Manage in Admin &rarr;</a>'
                        '</div>'
                    )
                content = re.sub(r'(<body[^>]*>)', lambda m: m.group(1) + injected_html, content, count=1, flags=re.IGNORECASE)
                response.set_data(content)
        except Exception:
            pass

    return response

@app.route('/api/test/pull_live_db', methods=['POST'])
def api_pull_live_db():
    if not is_running_test_server():
        return jsonify({'status': 'error', 'message': 'Operation forbidden: Endpoint restricted to test server instances.'}), 403
    remote_ip = (request.remote_addr or '').strip()
    is_local = remote_ip in ('127.0.0.1', '::1', 'localhost', '')
    if not is_local:
        from routes_admin import is_admin_authenticated
        if not is_admin_authenticated():
            return jsonify({'status': 'error', 'message': 'Admin authentication required for remote DB pull.'}), 401
    try:
        from database import pull_live_database_snapshot
        import shared_state
        success, message = pull_live_database_snapshot(shared_state.DB_PATH, force=True)
        if success:
            return jsonify({'status': 'success', 'message': message})
        else:
            return jsonify({'status': 'error', 'message': message}), 400
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500



# Register Blueprints
app.register_blueprint(receiving_bp)
app.register_blueprint(chemist_bp)
app.register_blueprint(reports_bp)
app.register_blueprint(schedule_bp)
app.register_blueprint(stu_bp)
app.register_blueprint(approvals_bp)
app.register_blueprint(backups_bp)
app.register_blueprint(lab_inventory_bp)
app.register_blueprint(departments_bp)
app.register_blueprint(safety_bp)
app.register_blueprint(videos_bp)
app.register_blueprint(admin_bp)


# ==========================================
#        CONFIGURATION & HELPER VARS
# ==========================================
TARGET_ROUTING_CODE = "BL"
PERMITTED_CODES = {'CBP', 'CNO', 'CBPS', 'CNOS', 'CNIA', 'CCS', 'CCSS', 'D23', 'D80L', 'LLF', 'CBPR'}

from shared_state import socketio, DB_PATH
from database import get_db_connection
from domain_metrics import compute_ticket_tons_and_lbs, sql_normalized_tons_expr

from migrations import upgrade_db, column_exists

# Capture pre-upgrade existence & mtime so fresh installs can still detect a newer I: drive DB in __main__
_LOCAL_DB_EXISTED_AT_IMPORT = os.path.exists(DB_PATH)
_LOCAL_DB_MTIME_AT_IMPORT = os.path.getmtime(DB_PATH) if _LOCAL_DB_EXISTED_AT_IMPORT else 0

print("[DEBUG] 3. Running upgrade_db()...")
upgrade_db()
print("[DEBUG] 4. upgrade_db() completed successfully.")

# ==========================================
#        ROUTES (PORTAL / HUB)
# ==========================================

def _build_home_schedule_snapshot(conn, today_str):
    """Build today's inbound schedule progress and initial WVI inspector profile for the home page."""
    from schedule_utils import (
        calculate_las_tags,
        clean_display_notes,
        classify_schedule_load,
        get_profile_historical_tonnage_map,
    )
    from profile_services import (
        EFFECTIVE_EXPIRATION_DATE_SQL,
        EFFECTIVE_PROFILE_STATUS_SQL,
    )

    daily_loads_raw = conn.execute(f'''
        SELECT ds.*,
               {EFFECTIVE_EXPIRATION_DATE_SQL} AS expiration_date,
               {EFFECTIVE_PROFILE_STATUS_SQL} AS profile_status,
               p.generator AS p_generator,
               p.waste_description AS p_waste_description,
               p.win_code AS p_win_code,
               p.ph_range AS p_ph_range,
               p.flash_point AS p_flash_point,
               p.voc_percentage AS profile_voc_percentage,
               p.sulfide AS p_sulfide,
               p.cyanide AS p_cyanide,
               p.free_liquids AS p_free_liquids,
               p.physical_appearance AS p_physical_appearance,
               p.special_handling,
               p.treatment_recipe AS p_treatment_recipe,
               p.shipping_container_type AS p_container_type,
               p.est_tons_per_load AS profile_est_tons_per_load,
               p.is_user_modified AS p_is_user_modified,
               pw.unloading_instructions AS wvi_unloading_instructions,
               pw.notes_revisions AS wvi_notes_revisions,
               pw.treatment_information AS wvi_treatment_information,
               pw.sulfides AS wvi_sulfides,
               pw.cyanide AS wvi_cyanide,
               pw.free_liquids AS wvi_free_liquids,
               pw.filename AS wvi_filename
        FROM daily_schedule ds
        LEFT JOIN profiles p ON p.rowid = (
            SELECT p2.rowid FROM profiles p2
            WHERE TRIM(UPPER(p2.profile_number)) = TRIM(UPPER(ds.profile_number))
            ORDER BY COALESCE(p2.is_user_modified, 0) DESC, p2.rowid DESC
            LIMIT 1
        )
        LEFT JOIN waste_acceptance_log w ON w.id = (
            SELECT w2.id FROM waste_acceptance_log w2
            WHERE COALESCE(w2.is_archived, 0) = 0
              AND TRIM(UPPER(w2.profile_number)) = TRIM(UPPER(ds.profile_number))
            ORDER BY w2.id DESC
            LIMIT 1
        )
        LEFT JOIN profile_wvi pw ON pw.rowid = (
            SELECT pw2.rowid FROM profile_wvi pw2
            WHERE TRIM(UPPER(pw2.profile)) = TRIM(UPPER(ds.profile_number))
            ORDER BY pw2.rowid DESC
            LIMIT 1
        )
        WHERE ds.schedule_date = ?
        ORDER BY ds.order_index ASC, ds.id ASC
    ''', (today_str,)).fetchall()

    received_rows = conn.execute('''
        SELECT id,
               TRIM(UPPER(profile_number)) AS norm_prof,
               TRIM(UPPER(COALESCE(sales_order, ''))) AS norm_so,
               gross_weight,
               exit_weight,
               net_weight,
               test_status,
               cell_location,
               measured_voc,
               shipping_mode,
               container_type,
               job_type
        FROM truck_logs
        WHERE date_received = ?
          AND UPPER(COALESCE(test_status, '')) NOT IN ('REJECTED', 'VOID', 'VOIDED')
        ORDER BY id ASC
    ''', (today_str,)).fetchall()

    # Batch-fetch profile win_code / VOC and WVI VOC for today's received tickets (matches Yellow Entry Unit 35 VOC logic)
    recv_prof_set = {r['norm_prof'] for r in received_rows if r['norm_prof']}
    recv_prof_meta = {}
    recv_wvi_voc = {}
    if recv_prof_set:
        ph_r = ','.join('?' for _ in recv_prof_set)
        for pr in conn.execute(
            f'''SELECT TRIM(UPPER(profile_number)) AS p_key, win_code, voc_percentage
                FROM profiles
                WHERE TRIM(UPPER(profile_number)) IN ({ph_r})
                ORDER BY COALESCE(is_user_modified, 0) ASC, rowid ASC''',
            tuple(recv_prof_set),
        ).fetchall():
            recv_prof_meta[pr['p_key']] = {'win_code': pr['win_code'], 'voc_percentage': pr['voc_percentage']}
        for wr in conn.execute(
            f'''SELECT TRIM(UPPER(profile)) AS p_key, voc_ppm
                FROM profile_wvi
                WHERE TRIM(UPPER(profile)) IN ({ph_r}) AND voc_ppm IS NOT NULL
                ORDER BY rowid ASC''',
            tuple(recv_prof_set),
        ).fetchall():
            recv_wvi_voc[wr['p_key']] = wr['voc_ppm']

    def _parse_voc_num(val):
        if val is None:
            return None
        s = str(val).strip().upper()
        if s in ('', '?', 'NONE', 'TBD', 'NAN', 'NULL'):
            return None
        try:
            return float(s)
        except (ValueError, TypeError):
            return None

    tickets_by_profile = {}
    actual_tons_total = 0.0
    in_yard_count = 0
    u35_loads = 0
    u35_tons = 0.0
    u35_voc_x_tons = 0.0
    u35_voc_tons = 0.0
    u35_voc_loads = 0
    u35_non_voc_tons = 0.0
    drum_scale_loads = 0

    for r in received_rows:
        p_num = r['norm_prof'] or ''
        try:
            net_val = float(r['net_weight'] or 0.0)
        except (ValueError, TypeError):
            net_val = 0.0
        try:
            gross_val = float(r['gross_weight'] or 0.0)
        except (ValueError, TypeError):
            gross_val = 0.0
        try:
            exit_val = float(r['exit_weight'] or 0.0)
        except (ValueError, TypeError):
            exit_val = 0.0

        tons, _ = compute_ticket_tons_and_lbs(net_val, gross_val, exit_val, r['test_status'])

        status_upper = str(r['test_status'] or '').strip().upper()
        if status_upper == 'WEIGHED IN' or (tons <= 0 and gross_val > 0 and exit_val <= 0 and status_upper != 'COMPLETED'):
            in_yard_count += 1

        actual_tons_total += tons
        tickets_by_profile.setdefault(p_num, []).append({
            'id': r['id'],
            'tons': round(tons, 2),
            'so': r['norm_so'] or '',
            'claimed': False,
        })

        # Unit 35 VOC & drum-load classification (exact parity with Yellow Entry / Reports)
        p_meta = recv_prof_meta.get(p_num, {})
        cell = str(r['cell_location'] or '').strip().upper()
        win = str(p_meta.get('win_code') or '').strip().upper()
        mode = str(r['shipping_mode'] or r['container_type'] or r['job_type'] or '').strip().upper()

        prof_voc_raw = p_meta.get('voc_percentage')
        prof_voc_parsed = _parse_voc_num(prof_voc_raw)
        if prof_voc_parsed is None and str(prof_voc_raw or '').strip().upper() not in ('TBD', '?'):
            prof_voc_parsed = _parse_voc_num(recv_wvi_voc.get(p_num))
        meas_voc_parsed = _parse_voc_num(r['measured_voc'])
        eff_voc = meas_voc_parsed if meas_voc_parsed is not None else (prof_voc_parsed if prof_voc_parsed is not None else 0.0)

        if 'DRUM' in cell or 'DRUM' in p_num or 'DRUM' in win or 'DRUM' in mode or 'TOTE' in mode or 'BOX' in mode:
            drum_scale_loads += 1
        elif 'STU' in cell or cell.startswith('34') or 'CCS' in p_num or 'CSS' in p_num or 'CCS' in win or 'CSS' in win:
            pass
        elif ('31' in cell) or ('U31' in cell) or ('CNOS' in p_num) or ('CBPS' in p_num) or ('CNOS' in win) or ('CBPS' in win) or ('TANKER' in mode) or ('VAC' in mode):
            pass
        else:
            u35_loads += 1
            u35_tons += tons
            if tons > 0:
                u35_voc_x_tons += (eff_voc * tons)
                if eff_voc > 0:
                    u35_voc_tons += tons
                    u35_voc_loads += 1
                else:
                    u35_non_voc_tons += tons

    prof_sched_counts = {}
    sched_so_by_prof = {}
    for row in daily_loads_raw:
        np = str(row['profile_number'] or '').strip().upper()
        nso = str(row['sales_order'] or '').strip().upper()
        prof_sched_counts[np] = prof_sched_counts.get(np, 0) + 1
        if nso:
            sched_so_by_prof.setdefault(np, set()).add(nso)

    scheduled_profs = [r['profile_number'] for r in daily_loads_raw if r['profile_number']]
    hist_tonnage_map = get_profile_historical_tonnage_map(conn, scheduled_profs) if scheduled_profs else {}

    seen_first_prof_row = set()
    schedule_rows = []
    sched_loads_total = 0
    sched_recv_loads = 0
    est_tons_total = 0.0
    rem_tons_total = 0.0
    las_flagged_count = 0
    profile_specs_map = {}

    for row in daily_loads_raw:
        load = dict(row)
        try:
            count = int(load.get('load_count') or 1)
        except Exception:
            count = 1
        sched_loads_total += count

        norm_p = str(load.get('profile_number') or '').strip().upper()
        norm_so = str(load.get('sales_order') or '').strip().upper()
        load_bucket = classify_schedule_load(load)

        # Resolve VOC level
        raw_sched_voc = load.get('voc_level')
        voc_val = str(raw_sched_voc).strip().upper() if raw_sched_voc is not None else ''
        p_voc = load.get('profile_voc_percentage')
        p_voc_str = str(p_voc).strip().upper() if p_voc is not None else ''
        win_str = str(load.get('routing_code') or load.get('p_win_code') or '').strip().upper()
        is_cnia = ('CNIA' in win_str) or ('CNIA' in norm_p)

        if voc_val in ['NONE', '', '?', 'TBD', 'NULL']:
            if p_voc_str not in ['', 'NONE', 'NAN', 'NULL', 'TBD', '?']:
                try:
                    load['voc_level'] = str(int(round(float(p_voc))))
                except (ValueError, TypeError):
                    load['voc_level'] = '0' if is_cnia else 'TBD'
            else:
                load['voc_level'] = '0' if is_cnia else 'TBD'
        else:
            load['voc_level'] = voc_val

        las_tags = calculate_las_tags(load, reference_date=today_str)
        is_las = len(las_tags) > 0
        if is_las or str(load.get('profile_status') or 'ACTIVE').upper() != 'ACTIVE':
            las_flagged_count += 1

        all_prof_tickets = tickets_by_profile.get(norm_p, [])
        if prof_sched_counts.get(norm_p, 0) <= 1:
            row_tickets = all_prof_tickets
        else:
            known_sos = sched_so_by_prof.get(norm_p, set())
            is_first_for_prof = norm_p not in seen_first_prof_row
            seen_first_prof_row.add(norm_p)
            row_tickets = []
            for t in all_prof_tickets:
                if t['claimed']:
                    continue
                if norm_so and t['so'] == norm_so:
                    t['claimed'] = True
                    row_tickets.append(t)
                elif is_first_for_prof and (not t['so'] or t['so'] not in known_sos):
                    t['claimed'] = True
                    row_tickets.append(t)

        recv_cnt = len(row_tickets)
        sched_recv_loads += min(count, recv_cnt)
        recv_tons = round(sum(t['tons'] for t in row_tickets), 2)
        rem_cnt = max(0, count - recv_cnt)

        # Estimate tons per load
        try:
            row_est = float(load.get('est_tons_per_load') or 0.0)
        except (ValueError, TypeError):
            row_est = 0.0
        try:
            p_est = float(load.get('profile_est_tons_per_load') or 0.0)
        except (ValueError, TypeError):
            p_est = 0.0

        hist_info = hist_tonnage_map.get(norm_p, {'hist_loads': 0, 'hist_avg_tons': 0.0})
        if row_est > 0:
            est_per_ld = row_est
        elif hist_info['hist_loads'] > 0 and hist_info['hist_avg_tons'] > 0:
            est_per_ld = hist_info['hist_avg_tons']
        elif p_est > 0:
            est_per_ld = p_est
        else:
            est_per_ld = 0.0

        row_est_total = round(count * est_per_ld, 2)
        row_est_rem = round(rem_cnt * est_per_ld, 2)
        est_tons_total += row_est_total
        rem_tons_total += row_est_rem

        gen_display = (load.get('generator') or load.get('p_generator') or load.get('customer_name') or 'Unknown Generator').strip()
        waste_display = (load.get('p_waste_description') or load.get('waste_type') or '').strip()
        clean_notes = clean_display_notes(load.get('special_notes'))
        raw_status = str(load.get('profile_status') or 'ACTIVE').strip().upper()
        norm_status = 'NEW' if raw_status == 'S' else raw_status

        spec = {
            'profile_number': norm_p,
            'generator': (load.get('p_generator') or gen_display),
            'waste_description': (load.get('p_waste_description') or waste_display or 'N/A'),
            'win_code': (load.get('p_win_code') or win_str or 'CBP'),
            'status': norm_status,
            'expiration_date': (load.get('expiration_date') or 'N/A'),
            'ph_range': (load.get('p_ph_range') or 'N/A'),
            'flash_point': (load.get('p_flash_point') or 'N/A'),
            'voc_percentage': load.get('profile_voc_percentage') if load.get('profile_voc_percentage') is not None else load.get('voc_level', 'N/A'),
            'sulfide': (
                load.get('wvi_sulfides')
                or ('Not Specified' if (load.get('wvi_filename') and not load.get('p_is_user_modified')) else (load.get('p_sulfide') or 'No'))
            ),
            'cyanide': (load.get('wvi_cyanide') or load.get('p_cyanide') or 'No'),
            'free_liquids': (load.get('wvi_free_liquids') or load.get('p_free_liquids') or 'No'),
            'physical_appearance': (load.get('p_physical_appearance') or 'Standard solid / debris stream'),
            'special_handling': (load.get('special_handling') or clean_notes or 'Standard PPE (Hard Hat, Safety Glasses, Steel Toes)'),
            'treatment_recipe': (load.get('wvi_treatment_information') or load.get('p_treatment_recipe') or 'None required'),
            'shipping_container_type': (load.get('p_container_type') or load_bucket),
            'est_tons_per_load': round(est_per_ld, 2),
            'las_tags': las_tags,
        }
        if norm_p and norm_p not in profile_specs_map:
            profile_specs_map[norm_p] = spec

        schedule_rows.append({
            'id': load.get('id'),
            'profile_number': norm_p,
            'generator': gen_display,
            'waste_description': waste_display,
            'routing_code': (win_str or load_bucket),
            'load_bucket': load_bucket,
            'load_count': count,
            'received_count': recv_cnt,
            'remaining_count': rem_cnt,
            'is_complete': recv_cnt >= count,
            'est_tons_per_load': round(est_per_ld, 2),
            'est_total_tons': row_est_total,
            'received_tons': recv_tons,
            'est_remaining_tons': row_est_rem,
            'profile_status': norm_status,
            'expiration_date': (load.get('expiration_date') or ''),
            'las_tags': las_tags,
            'is_las': is_las,
            'clean_notes': clean_notes,
        })

    recv_loads_total = len(received_rows)
    rem_loads_total = max(0, sched_loads_total - sched_recv_loads)
    loads_pct = min(100, int(round((recv_loads_total / sched_loads_total) * 100))) if sched_loads_total > 0 else (100 if recv_loads_total > 0 else 0)
    tons_pct = min(100, int(round((actual_tons_total / est_tons_total) * 100))) if est_tons_total > 0 else (100 if actual_tons_total > 0 else 0)
    u35_weighted_voc_ppm = round(u35_voc_x_tons / u35_tons, 2) if u35_tons > 0 else 0.0

    # Drums received today: authoritative drum_receipt_history (received_date = today) + any new drum_inventory rows not yet in history
    drums_received_count = 0
    drums_received_jobs = 0
    drums_received_tons = 0.0
    try:
        drum_tbls = {
            r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('drum_receipt_history', 'drum_inventory')"
            ).fetchall()
        }
        seen_tracks = {}
        if 'drum_receipt_history' in drum_tbls:
            for dr in conn.execute('''
                SELECT TRIM(UPPER(track_no)) AS tno,
                       TRIM(COALESCE(job_id, '')) AS jid,
                       COALESCE(NULLIF(weight_lbs, 0), label_weight, 0) AS wt_lbs
                FROM drum_receipt_history
                WHERE SUBSTR(TRIM(COALESCE(received_date, '')), 1, 10) = ?
                  AND UPPER(COALESCE(status, '')) NOT IN ('DELETED', 'VOID', 'VOIDED')
            ''', (today_str,)).fetchall():
                tno = dr['tno'] or f"HIST_{len(seen_tracks)}"
                seen_tracks[tno] = (dr['jid'], float(dr['wt_lbs'] or 0.0))
        if 'drum_inventory' in drum_tbls:
            has_hist_tbl = 'drum_receipt_history' in drum_tbls
            inv_sql = '''
                SELECT TRIM(UPPER(di.track_no)) AS tno,
                       TRIM(COALESCE(di.job_id, '')) AS jid,
                       COALESCE(NULLIF(di.weight, 0), di.label_weight, 0) AS wt_lbs
                FROM drum_inventory di
                WHERE SUBSTR(TRIM(COALESCE(di.import_date, '')), 1, 10) = ?
                  AND UPPER(COALESCE(di.status, '')) NOT IN ('DELETED', 'VOID', 'VOIDED')
            '''
            if has_hist_tbl:
                inv_sql += '''
                  AND NOT EXISTS (
                      SELECT 1 FROM drum_receipt_history h
                      WHERE TRIM(UPPER(h.track_no)) = TRIM(UPPER(di.track_no))
                  )
                '''
            for dr in conn.execute(inv_sql, (today_str,)).fetchall():
                tno = dr['tno'] or f"INV_{len(seen_tracks)}"
                if tno not in seen_tracks:
                    seen_tracks[tno] = (dr['jid'], float(dr['wt_lbs'] or 0.0))
        drums_received_count = len(seen_tracks)
        drums_received_jobs = len({j for j, _ in seen_tracks.values() if j})
        drums_received_tons = round(sum(wt for _, wt in seen_tracks.values()) / 2000.0, 1)
    except Exception:
        pass

    drum_loads_sched = sum(
        int(sr.get('load_count') or 0)
        for sr in schedule_rows
        if sr.get('load_bucket') == 'DRUM' or 'DRUM' in str(sr.get('profile_number') or '').upper()
    )

    summary = {
        'sched_loads': sched_loads_total,
        'recv_loads': recv_loads_total,
        'rem_loads': rem_loads_total,
        'loads_pct': loads_pct,
        'est_tons': round(est_tons_total, 1),
        'recv_tons': round(actual_tons_total, 1),
        'rem_tons': round(rem_tons_total, 1),
        'tons_pct': tons_pct,
        'u35_weighted_voc_ppm': u35_weighted_voc_ppm,
        'u35_tons': round(u35_tons, 1),
        'u35_loads': u35_loads,
        'u35_voc_tons': round(u35_voc_tons, 1),
        'u35_voc_loads': u35_voc_loads,
        'u35_non_voc_tons': round(u35_non_voc_tons, 1),
        'drums_received_count': drums_received_count,
        'drums_received_jobs': drums_received_jobs,
        'drums_received_tons': drums_received_tons,
        'drum_loads_sched': drum_loads_sched,
        'drum_loads_recv': drum_scale_loads,
        'las_flagged_count': las_flagged_count,
        'in_yard_count': in_yard_count,
        'line_items_count': len(schedule_rows),
    }

    initial_profile = None
    if schedule_rows:
        first_p = schedule_rows[0]['profile_number']
        initial_profile = profile_specs_map.get(first_p)

    if not initial_profile:
        fallback_row = conn.execute('''
            SELECT p.*, w.treatment_information AS wvi_treatment_information
            FROM profiles p
            LEFT JOIN profile_wvi w ON TRIM(UPPER(p.profile_number)) = TRIM(UPPER(w.profile))
            WHERE COALESCE(p.status, '') != 'NOT FOUND'
            ORDER BY p.rowid DESC LIMIT 1
        ''').fetchone()
        if fallback_row:
            fb = dict(fallback_row)
            p_key = str(fb.get('profile_number') or '').strip().upper()
            initial_profile = {
                'profile_number': p_key,
                'generator': fb.get('generator') or 'Unknown Generator',
                'waste_description': fb.get('waste_description') or 'N/A',
                'win_code': fb.get('win_code') or 'CBP',
                'status': str(fb.get('status') or 'ACTIVE').upper(),
                'expiration_date': fb.get('expiration_date') or 'N/A',
                'ph_range': fb.get('ph_range') or 'N/A',
                'flash_point': fb.get('flash_point') or 'N/A',
                'voc_percentage': fb.get('voc_percentage') if fb.get('voc_percentage') is not None else 'N/A',
                'sulfide': fb.get('sulfide') or 'No',
                'cyanide': fb.get('cyanide') or 'No',
                'free_liquids': fb.get('free_liquids') or 'No',
                'physical_appearance': fb.get('physical_appearance') or 'Standard solid / debris stream',
                'special_handling': fb.get('special_handling') or 'Standard PPE',
                'treatment_recipe': fb.get('wvi_treatment_information') or fb.get('treatment_recipe') or 'None required',
                'shipping_container_type': fb.get('shipping_container_type') or 'Bulk Solid',
                'est_tons_per_load': fb.get('est_tons_per_load') or 0.0,
                'las_tags': [],
            }
            if p_key:
                profile_specs_map[p_key] = initial_profile

    return schedule_rows, summary, profile_specs_map, initial_profile


def _build_home_weekly_schedule(conn, anchor_date_str=None):
    """Aggregate Mon-Sun scheduled trucks (broken down by unit) and received loads for the Facility Overview weekly toggle."""
    from schedule_utils import classify_schedule_load

    today_obj = date.today()
    anchor_obj = today_obj
    if anchor_date_str:
        try:
            anchor_obj = datetime.strptime(str(anchor_date_str).strip()[:10], '%Y-%m-%d').date()
        except ValueError:
            anchor_obj = today_obj

    mon = anchor_obj - timedelta(days=anchor_obj.weekday())
    sun = mon + timedelta(days=6)
    sat = mon + timedelta(days=5)
    cur_mon = today_obj - timedelta(days=today_obj.weekday())

    mon_str = mon.isoformat()
    sun_str = sun.isoformat()

    sched_rows = conn.execute('''
        SELECT ds.schedule_date, ds.profile_number, ds.routing_code, ds.load_count,
               p.win_code AS p_win_code
        FROM daily_schedule ds
        LEFT JOIN profiles p ON p.rowid = (
            SELECT p2.rowid FROM profiles p2
            WHERE TRIM(UPPER(p2.profile_number)) = TRIM(UPPER(ds.profile_number))
            ORDER BY COALESCE(p2.is_user_modified, 0) DESC, p2.rowid DESC
            LIMIT 1
        )
        WHERE ds.schedule_date BETWEEN ? AND ?
        ORDER BY ds.schedule_date ASC, ds.order_index ASC, ds.id ASC
    ''', (mon_str, sun_str)).fetchall()

    recv_rows = conn.execute('''
        SELECT date_received, COUNT(*) AS cnt
        FROM truck_logs
        WHERE date_received BETWEEN ? AND ?
          AND UPPER(COALESCE(test_status, '')) NOT IN ('REJECTED', 'VOID', 'VOIDED')
        GROUP BY date_received
    ''', (mon_str, sun_str)).fetchall()
    recv_by_date = {str(r['date_received']): int(r['cnt'] or 0) for r in recv_rows if r['date_received']}

    day_names = ['MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT', 'SUN']
    days_map = {}
    for offset in range(7):
        d_obj = mon + timedelta(days=offset)
        d_iso = d_obj.isoformat()
        days_map[d_iso] = {
            'date': d_iso,
            'day_short': day_names[offset],
            'date_short': f"{d_obj.strftime('%b')} {d_obj.day}",
            'is_today': d_obj == today_obj,
            'is_past': d_obj < today_obj,
            'is_weekend': offset >= 5,
            'total_loads': 0,
            'received_loads': recv_by_date.get(d_iso, 0),
            'line_items_count': 0,
            'units': {'UNIT35': 0, 'UNIT31': 0, 'STU': 0, 'DRUM': 0},
        }

    for r in sched_rows:
        d_iso = str(r['schedule_date'] or '').strip()[:10]
        entry = days_map.get(d_iso)
        if not entry:
            continue
        try:
            lc = max(1, int(r['load_count'] or 1))
        except (ValueError, TypeError):
            lc = 1
        eff_routing = str(r['routing_code'] or r['p_win_code'] or '').strip()
        bucket = classify_schedule_load({
            'profile_number': r['profile_number'],
            'routing_code': eff_routing,
        })
        if bucket not in entry['units']:
            bucket = 'UNIT35'
        entry['total_loads'] += lc
        entry['line_items_count'] += 1
        entry['units'][bucket] += lc

    days_list = [days_map[(mon + timedelta(days=i)).isoformat()] for i in range(7)]
    include_sunday = bool(days_list[6]['total_loads'] > 0 or days_list[6]['received_loads'] > 0)

    total_loads = sum(d['total_loads'] for d in days_list)
    total_recv = sum(d['received_loads'] for d in days_list)
    week_units = {
        k: sum(d['units'][k] for d in days_list)
        for k in ('UNIT35', 'UNIT31', 'STU', 'DRUM')
    }
    active_days = sum(1 for d in days_list if d['total_loads'] > 0)
    avg_per_day = round(total_loads / active_days, 1) if active_days > 0 else 0.0

    end_display_obj = sun if include_sunday else sat
    if mon.year != end_display_obj.year:
        week_label = f"{mon.strftime('%b')} {mon.day}, {mon.year} – {end_display_obj.strftime('%b')} {end_display_obj.day}, {end_display_obj.year}"
    elif mon.month != end_display_obj.month:
        week_label = f"{mon.strftime('%b')} {mon.day} – {end_display_obj.strftime('%b')} {end_display_obj.day}, {mon.year}"
    else:
        week_label = f"{mon.strftime('%b')} {mon.day} – {end_display_obj.day}, {mon.year}"

    return {
        'week_start': mon_str,
        'week_end': sun_str,
        'workweek_end': sat.isoformat(),
        'week_label': week_label,
        'prev_week_start': (mon - timedelta(days=7)).isoformat(),
        'next_week_start': (mon + timedelta(days=7)).isoformat(),
        'current_week_start': cur_mon.isoformat(),
        'is_current_week': mon == cur_mon,
        'include_sunday': include_sunday,
        'days': days_list,
        'totals': {
            'total_loads': total_loads,
            'received_loads': total_recv,
            'active_days': active_days,
            'avg_per_active_day': avg_per_day,
            'units': week_units,
        },
    }


def _collect_home_overview_data(conn, today_str, week_start=None, *, include_specs=True, stu_enabled=True):
    """Collect authoritative Facility Overview data shared by GET / and GET /api/home/live-snapshot."""
    from admin_services import (
        get_active_safety_bulletins,
        get_active_tailgate_topics,
        get_pad_conditions,
        get_safety_ppe_chips,
    )

    active_bulletins = get_active_safety_bulletins(conn)
    tailgate_topics = get_active_tailgate_topics(conn)
    safety_ppe_chips = get_safety_ppe_chips(conn)
    pad_conditions = get_pad_conditions(conn)

    if active_bulletins:
        shift_safety_bulletin = active_bulletins[0]['message']
        shift_safety_updated = active_bulletins[0].get('updated_at') or 'Today'
    else:
        bulletin_row = conn.execute(
            "SELECT value, updated_at FROM app_settings WHERE key = 'shift_safety_bulletin'"
        ).fetchone()
        shift_safety_bulletin = (
            bulletin_row['value']
            if bulletin_row and bulletin_row['value']
            else "No active shift safety advisories."
        )
        shift_safety_updated = (
            bulletin_row['updated_at']
            if bulletin_row and bulletin_row['updated_at']
            else "Today"
        )

    schedule_rows, schedule_summary, profile_specs_map, initial_profile = _build_home_schedule_snapshot(conn, today_str)
    weekly_schedule = _build_home_weekly_schedule(conn, week_start or today_str)
    if stu_enabled:
        from routes_stu import compute_drum_aging_alerts
        drum_alerts = compute_drum_aging_alerts(conn)
    else:
        drum_alerts = None

    result = {
        'shift_safety_bulletin': shift_safety_bulletin,
        'shift_safety_updated': shift_safety_updated,
        'active_bulletins': active_bulletins,
        'tailgate_topics': tailgate_topics,
        'safety_ppe_chips': safety_ppe_chips,
        'pad_conditions': pad_conditions,
        'schedule_rows': schedule_rows,
        'schedule_summary': schedule_summary,
        'weekly_schedule': weekly_schedule,
        'drum_alerts': drum_alerts,
    }
    if include_specs:
        result['profile_specs_map'] = profile_specs_map
        result['initial_profile'] = initial_profile
    return result


@app.route('/')
def portal_hub(): 
    today_str = date.today().isoformat()
    today_display = date.today().strftime('%a, %b %d, %Y').upper()

    with closing(get_db_connection()) as conn:
        home_data = _collect_home_overview_data(conn, today_str, include_specs=True, stu_enabled=True)

    return render_template('index.html', 
                           today_str=today_str,
                           today_display=today_display,
                           **home_data)


@app.route('/api/home/live-snapshot')
def api_home_live_snapshot():
    """Return live Facility Overview KPIs, schedule rows, weekly grid, drum alerts, bulletins, and pad status."""
    today_obj = date.today()
    today_str = today_obj.isoformat()
    today_display = today_obj.strftime('%a, %b %d, %Y').upper()
    week_start = (request.args.get('week_start') or '').strip()

    nav_cfg = _get_request_nav_config()
    enabled_map = {m['key']: bool(m.get('enabled', True)) for m in nav_cfg.get('modules', [])}
    stu_enabled = bool(enabled_map.get('stu_hub', True))

    with closing(get_db_connection()) as conn:
        home_data = _collect_home_overview_data(
            conn,
            today_str,
            week_start=week_start or None,
            include_specs=False,
            stu_enabled=stu_enabled,
        )

    now_dt = datetime.now()
    updated_time = now_dt.strftime('%I:%M %p').lstrip('0')
    return jsonify({
        'success': True,
        'today_str': today_str,
        'today_display': today_display,
        'updated_time': updated_time,
        'stu_enabled': stu_enabled,
        'is_admin_logged_in': is_admin_authenticated(),
        **home_data,
    })


@app.route('/api/home/weekly-schedule')
def api_home_weekly_schedule():
    week_start = (request.args.get('week_start') or request.args.get('date') or '').strip()
    with closing(get_db_connection()) as conn:
        payload = _build_home_weekly_schedule(conn, week_start or None)
    return jsonify({'success': True, **payload})


@app.route('/api/quick-schedule')
def api_quick_schedule():
    req_date = (request.args.get('date') or '').strip()
    target_date = date.today().isoformat()
    if req_date:
        try:
            target_date = datetime.strptime(req_date[:10], '%Y-%m-%d').date().isoformat()
        except ValueError:
            target_date = date.today().isoformat()
    try:
        date_display = datetime.strptime(target_date, '%Y-%m-%d').strftime('%a, %b %d, %Y').upper()
    except ValueError:
        date_display = target_date

    with closing(get_db_connection()) as conn:
        schedule_rows, summary, _, _ = _build_home_schedule_snapshot(conn, target_date)

    compact_rows = [
        {
            'id': r.get('id'),
            'profile_number': r.get('profile_number') or '',
            'generator': r.get('generator') or 'Unknown Generator',
            'load_bucket': r.get('load_bucket') or 'UNIT35',
            'routing_code': r.get('routing_code') or '',
            'load_count': int(r.get('load_count') or 0),
            'received_count': int(r.get('received_count') or 0),
            'remaining_count': int(r.get('remaining_count') or 0),
            'est_total_tons': float(r.get('est_total_tons') or 0.0),
            'received_tons': float(r.get('received_tons') or 0.0),
            'in_yard': bool(r.get('in_yard')),
            'is_las': bool(r.get('is_las')),
            'las_tags': r.get('las_tags') or [],
            'clean_notes': r.get('clean_notes') or '',
        }
        for r in schedule_rows
    ]
    return jsonify({
        'success': True,
        'date': target_date,
        'date_display': date_display,
        'summary': summary,
        'rows': compact_rows,
    })

@app.route('/api/home/safety-bulletin', methods=['POST'])
def save_safety_bulletin():
    if not is_admin_authenticated():
        return jsonify({'status': 'error', 'message': 'Admin authentication required.'}), 401
    data = request.get_json(silent=True) or request.form
    bulletin_text = (data.get('bulletin') or '').strip()
    if not bulletin_text:
        return jsonify({'status': 'error', 'message': 'Bulletin text cannot be empty'}), 400
    from admin_services import update_primary_shift_bulletin
    with closing(get_db_connection()) as conn:
        try:
            saved = update_primary_shift_bulletin(conn, bulletin_text, ip_address=request.remote_addr or '')
        except ValueError as exc:
            return jsonify({'status': 'error', 'message': str(exc)}), 400
    try:
        socketio.emit('home_update', {'source': 'safety_bulletin'})
    except Exception:
        pass
    return jsonify({'status': 'success', 'bulletin': saved['bulletin'], 'updated_at': saved['updated_at']})


import threading as _weather_threading
import time as _weather_time
_WEATHER_CACHE_LOCK = _weather_threading.Lock()
_WEATHER_CACHE = {'ts': 0.0, 'fail_ts': 0.0, 'payload': None}
_WEATHER_CACHE_TTL_SECONDS = 300.0
_WEATHER_OFFLINE_BACKOFF_SECONDS = 60.0
_OPEN_METEO_BUTTONWILLOW_URL = (
    'https://api.open-meteo.com/v1/forecast'
    '?latitude=35.4005&longitude=-119.4696'
    '&current=temperature_2m,relative_humidity_2m,weather_code,wind_speed_10m,wind_direction_10m,wind_gusts_10m'
    '&daily=weather_code,temperature_2m_max,temperature_2m_min,wind_speed_10m_max,wind_gusts_10m_max'
    '&temperature_unit=fahrenheit&wind_speed_unit=mph&timezone=America%2FLos_Angeles'
)


def _fetch_open_meteo_buttonwillow(timeout=4.5):
    import json as _json
    import urllib.request
    req = urllib.request.Request(
        _OPEN_METEO_BUTTONWILLOW_URL,
        headers={'User-Agent': 'CleanHarbors-68BL-OpsPortal/1.0'},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return _json.loads(resp.read().decode('utf-8'))


@app.route('/api/weather/buttonwillow')
def api_weather_buttonwillow():
    """Server-side 5-minute cached Buttonwillow weather feed (never fabricates fake readings)."""
    now_ts = _weather_time.time()
    force = str(request.args.get('refresh', '')).strip().lower() in ('1', 'true', 'yes')
    with _WEATHER_CACHE_LOCK:
        cached_payload = _WEATHER_CACHE.get('payload')
        cached_ts = _WEATHER_CACHE.get('ts', 0.0)
        fail_ts = _WEATHER_CACHE.get('fail_ts', 0.0)
        if not force and cached_payload and (now_ts - cached_ts) < _WEATHER_CACHE_TTL_SECONDS:
            return jsonify({'ok': True, 'offline': False, 'cached': True, 'data': cached_payload})
        if not force and fail_ts and (now_ts - fail_ts) < _WEATHER_OFFLINE_BACKOFF_SECONDS:
            return jsonify({
                'ok': False,
                'offline': True,
                'cached': True,
                'error': 'Live weather service unreachable. Verify local thermometer and anemometer.',
            }), 200

    try:
        data = _fetch_open_meteo_buttonwillow(timeout=4.5)
        if not isinstance(data, dict) or not data.get('current'):
            raise ValueError('Weather API returned incomplete payload')
        with _WEATHER_CACHE_LOCK:
            _WEATHER_CACHE['payload'] = data
            _WEATHER_CACHE['ts'] = _weather_time.time()
            _WEATHER_CACHE['fail_ts'] = 0.0
        return jsonify({'ok': True, 'offline': False, 'cached': False, 'data': data})
    except Exception as exc:
        app.logger.warning(f"Buttonwillow weather fetch failed (offline fallback): {exc}")
        with _WEATHER_CACHE_LOCK:
            _WEATHER_CACHE['fail_ts'] = _weather_time.time()
        return jsonify({
            'ok': False,
            'offline': True,
            'error': 'Live weather service unreachable. Verify local thermometer and anemometer.',
        }), 200


@app.route('/tonnage')
def tonnage_dashboard():
    return render_template('tonnage_dashboard.html')

@app.route('/api/tonnage/schedule-impact')
def tonnage_schedule_impact():
    try:
        forecast_year = int(request.args.get('year', date.today().year))
    except (TypeError, ValueError):
        forecast_year = date.today().year

    start_date = max(date.today(), date(forecast_year, 1, 1))
    end_date = date(forecast_year, 12, 31)
    if start_date > end_date:
        return jsonify({
            'year': forecast_year,
            'as_of': date.today().isoformat(),
            'scheduled_loads': 0,
            'estimated_tons': 0,
            'matched_loads': 0,
            'fallback_loads': 0,
            'excluded_unit31_loads': 0,
            'monthly': []
        })

    tons_sql = sql_normalized_tons_expr()
    with closing(get_db_connection()) as conn:
        grouped_rows = conn.execute(f'''
            SELECT
                TRIM(UPPER(profile_number)) AS profile_number,
                SUM({tons_sql}) AS sum_tons,
                COUNT(*) AS sample_size
            FROM truck_logs
            WHERE exit_weight IS NOT NULL
              AND ({tons_sql}) > 0
              AND UPPER(COALESCE(test_status, '')) NOT IN ('REJECTED', 'VOID', 'VOIDED')
              AND COALESCE(cell_location, '') NOT LIKE '31%'
            GROUP BY TRIM(UPPER(profile_number))
        ''').fetchall()

        total_tons_all = sum(float(r['sum_tons'] or 0.0) for r in grouped_rows)
        total_samples_all = sum(int(r['sample_size'] or 0) for r in grouped_rows)
        facility_average = (total_tons_all / total_samples_all) if total_samples_all > 0 else 20.0

        profile_averages = {
            str(row['profile_number'] or '').strip().upper(): {
                'avg_tons': float(row['sum_tons']) / int(row['sample_size']),
                'sample_size': int(row['sample_size'])
            }
            for row in grouped_rows
            if int(row['sample_size'] or 0) > 0
        }

        schedule_rows = conn.execute('''
            SELECT schedule_date, profile_number, routing_code, SUM(COALESCE(load_count, 1)) AS load_count
            FROM daily_schedule
            WHERE schedule_date BETWEEN ? AND ?
            GROUP BY schedule_date, TRIM(UPPER(profile_number)), TRIM(UPPER(routing_code))
            ORDER BY schedule_date
        ''', (start_date.isoformat(), end_date.isoformat())).fetchall()

    monthly = {}
    scheduled_loads = 0
    estimated_tons = 0.0
    matched_loads = 0
    fallback_loads = 0
    excluded_unit31_loads = 0

    for row in schedule_rows:
        loads = max(0, int(row['load_count'] or 0))
        profile_number = str(row['profile_number'] or '').strip().upper()
        routing_code = str(row['routing_code'] or '').strip().upper()

        if 'CNOS' in profile_number or 'CNOS' in routing_code or 'CBPS' in profile_number or 'CBPS' in routing_code:
            excluded_unit31_loads += loads
            continue

        profile_average = profile_averages.get(profile_number)
        if profile_average and profile_average['sample_size'] >= 3:
            tons_per_load = profile_average['avg_tons']
            matched_loads += loads
        else:
            tons_per_load = facility_average
            fallback_loads += loads

        row_tons = loads * tons_per_load
        month_key = row['schedule_date'][:7]
        month = monthly.setdefault(month_key, {'month': month_key, 'loads': 0, 'estimated_tons': 0.0})
        month['loads'] += loads
        month['estimated_tons'] += row_tons
        scheduled_loads += loads
        estimated_tons += row_tons

    for month in monthly.values():
        month['estimated_tons'] = round(month['estimated_tons'], 1)

    return jsonify({
        'year': forecast_year,
        'as_of': date.today().isoformat(),
        'through': end_date.isoformat(),
        'scheduled_loads': scheduled_loads,
        'estimated_tons': round(estimated_tons, 1),
        'matched_loads': matched_loads,
        'fallback_loads': fallback_loads,
        'excluded_unit31_loads': excluded_unit31_loads,
        'facility_average_tons_per_load': round(facility_average, 2),
        'monthly': list(monthly.values())
    })

if __name__ == '__main__':
    # -------------------------------------------------------------
    # STARTUP SYNC: Pull latest database from I: drive if newer
    # -------------------------------------------------------------
    try:
        import shutil
        import time
        from shared_state import DB_PATH
        
        i_drive_dir = os.environ.get("I_DRIVE_DIR", r"I:\Buttonwillow\LAB\Operations App")
        i_db_path = os.path.join(i_drive_dir, "database.db")
        drive_letter = os.path.splitdrive(i_drive_dir)[0] + "\\"
        
        if is_running_test_server():
            print("\n" + "="*70)
            print("  [TEST SERVER] Checking sandbox test database status...")
            from database import pull_live_database_snapshot, get_live_database_path
            pull_env = os.environ.get('PULL_LIVE_DB', '').strip().lower() in ['1', 'true', 'yes']
            
            needs_pull = False
            if pull_env:
                needs_pull = True
            elif not os.path.exists(DB_PATH) or os.path.getsize(DB_PATH) < 500000:
                needs_pull = True
            else:
                try:
                    conn = sqlite3.connect(DB_PATH)
                    p_cnt = conn.execute("SELECT count(*) FROM profiles").fetchone()[0]
                    t_cnt = conn.execute("SELECT count(*) FROM truck_logs").fetchone()[0]
                    conn.close()
                    if p_cnt == 0 and t_cnt == 0:
                        needs_pull = True
                except Exception:
                    needs_pull = True
                    
            if needs_pull:
                print("  [TEST SERVER] Sandbox database is empty or refresh requested.")
                print("  [TEST SERVER] Pulling fresh snapshot from live production database...")
                ok, msg = pull_live_database_snapshot(DB_PATH, force=True)
                if ok:
                    print(f"  [TEST SERVER] {msg}")
                else:
                    print(f"  [TEST SERVER] Warning: {msg}")
            else:
                print(f"  [TEST SERVER] Sandbox database verified with existing data: {DB_PATH}")
                print("  [TEST SERVER] Tip: Click '[Refresh] Pull Live DB Data' on the top banner or set PULL_LIVE_DB=1 to refresh.")
            print("="*70 + "\n")
        elif os.path.exists(drive_letter) and os.path.exists(i_db_path):
            if os.path.abspath(DB_PATH) != os.path.abspath(i_db_path):
                network_mtime = os.path.getmtime(i_db_path)
                local_exists = _LOCAL_DB_EXISTED_AT_IMPORT
                local_mtime = _LOCAL_DB_MTIME_AT_IMPORT
                
                if network_mtime > local_mtime:
                    print("\n" + "="*70)
                    print("  [DATABASE SYNC] A newer database was found on the network I: drive!")
                    print(f"  Network version: {time.ctime(network_mtime)}")
                    print(f"  Local version:   {time.ctime(local_mtime) if local_exists else 'None (New Install)'}")
                    print("="*70)
                    
                    # Auto-sync ONLY on new installation (local_exists is False).
                    # If a local database already exists, NEVER auto-overwrite in non-interactive mode to protect local data.
                    is_interactive = sys.stdin and sys.stdin.isatty()
                    
                    choice = "n"
                    if not local_exists:
                        choice = "y"
                        print("  [DATABASE SYNC] New installation detected. Auto-syncing from network...")
                    elif is_interactive:
                        try:
                            choice = input("  Would you like to sync the latest database from I: drive locally? (y/n) [default: n]: ").strip().lower()
                        except (KeyboardInterrupt, EOFError):
                            choice = "n"
                    else:
                        print("  [DATABASE SYNC] Local database exists. Auto-sync skipped in non-interactive mode to prevent overwriting local data.")
                        choice = "n"
                        
                    if choice in ['y', 'yes']:
                        print("  Syncing database from I: drive... please wait...")
                        if local_exists:
                            try:
                                shutil.copy2(DB_PATH, DB_PATH + ".bak")
                            except Exception as backup_err:
                                print(f"  Warning: Could not create local database backup: {backup_err}")
                        try:
                            shutil.copy2(i_db_path, DB_PATH)
                            print("  Sync complete! Running database upgrades...")
                            upgrade_db()
                        except Exception as copy_err:
                            print(f"  Error copying database from network: {copy_err}")
                    else:
                        print("  Sync skipped. Proceeding with local database.")
    except Exception as e:
        print(f"  [DATABASE SYNC] Sync check failed: {e}")

    print("[DEBUG] 5. Starting backup scheduler...")
    start_backup_scheduler(app)
    print("[DEBUG] 6. Backup scheduler initialized.")
    try:
        from database import start_master_excel_watcher
        start_master_excel_watcher(poll_interval_seconds=60.0)
    except Exception as _xl_watch_err:
        print(f"  [PERF] Could not start Master Excel background watcher: {_xl_watch_err}")
    
    # Launch network compliance uploads sync asynchronously in background to keep server startup instant
    def _async_startup_upload_sync():
        if is_running_test_server():
            return
        try:
            from routes_backups import sync_uploads_with_network
            s_count, r_count = sync_uploads_with_network()
            if s_count > 0 or r_count > 0:
                print(f"  [UPLOADS SYNC] Background network upload sync complete: {s_count} backed up to I: drive, {r_count} restored locally.")
        except Exception as uploads_sync_err:
            print(f"  [UPLOADS SYNC] Background upload sync warning: {uploads_sync_err}")

    import threading
    threading.Thread(target=_async_startup_upload_sync, daemon=True).start()
    
    # Dev runs on 5002, Live/Production runs on 5000 (override via PORT env var)
    port = int(os.environ.get('PORT', 5002 if 'Truck_Log_App_Dev' in os.getcwd() else 5000))
    
    # -------------------------------------------------------------
    # MASTER PROFILE & DATABASE STARTUP DIAGNOSTICS BANNER
    # -------------------------------------------------------------
    import shared_state
    from datetime import datetime
    excel_path = shared_state.get_master_excel_path()
    local_app_excel = os.path.join(shared_state.APP_DIR, 'MASTERPROFILE.xlsx')
    
    print("\n" + "=" * 70)
    print("  TRUCK LOG OPERATIONS PORTAL - STARTUP SYSTEM CHECK")
    print("=" * 70)
    print(f"  [DATABASE]       Active DB: {shared_state.DB_PATH}")
    
    if excel_path and os.path.exists(excel_path):
        size_kb = round(os.path.getsize(excel_path) / 1024, 1)
        mtime = datetime.fromtimestamp(os.path.getmtime(excel_path)).strftime('%Y-%m-%d %H:%M:%S')
        is_live_onedrive = (os.path.abspath(excel_path) != os.path.abspath(local_app_excel))
        
        if is_live_onedrive:
            print("  [MASTER PROFILE] Status:    CONNECTED TO LIVE ONEDRIVE")
        else:
            print("  [MASTER PROFILE] Status:    USING LOCAL FALLBACK COPY")
            
        print(f"  [MASTER PROFILE] Path:      {excel_path}")
        print(f"  [MASTER PROFILE] Metadata:  {size_kb} KB | Last Modified: {mtime}")
    else:
        print("  [MASTER PROFILE] Status:    WARNING: MASTERPROFILE.xlsx not found")
        
    print("=" * 70)
    print(f"  Production Server Running on: http://localhost:{port}")
    print("  Keep this window open. Press Ctrl+C to stop the server.")
    print("=" * 70 + "\n")
    
    if getattr(sys, 'frozen', False):
        import logging
        log = logging.getLogger('werkzeug')
        log.setLevel(logging.ERROR)
        
    print("[DEBUG] 7. Starting socketio.run()...")
    if getattr(sys, 'frozen', False):
        socketio.run(app, host='0.0.0.0', port=port, allow_unsafe_werkzeug=True)
    else:
        debug_mode = os.environ.get('FLASK_DEBUG', '0') == '1'
        socketio.run(app, host='0.0.0.0', port=port, allow_unsafe_werkzeug=True, debug=debug_mode)


