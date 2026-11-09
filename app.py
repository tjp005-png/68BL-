import warnings
warnings.filterwarnings('ignore', category=UserWarning, module='openpyxl')
print("[DEBUG] 1. Importing python modules...")
import sys
import sqlite3
from datetime import date
from contextlib import closing
from flask import Flask, jsonify, render_template, request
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
print("[DEBUG] 2.9 All imports complete.")

if getattr(sys, 'frozen', False):
    template_folder = os.path.join(sys._MEIPASS, 'templates')
    static_folder = os.path.join(sys._MEIPASS, 'static')
    app = Flask(__name__, template_folder=template_folder, static_folder=static_folder)
else:
    app = Flask(__name__)

app.secret_key = 'clh-secret-session-key-2026'
app.config['TEMPLATES_AUTO_RELOAD'] = True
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

@app.context_processor
def inject_server_mode():
    is_test = is_running_test_server()
    return {
        'is_test_server': is_test,
        'active_git_branch': get_active_git_branch() if is_test else None,
    }

@app.after_request
def add_header(response):
    response.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, post-check=0, pre-check=0, max-age=0'
    response.headers['Pragma'] = 'no-cache'
    response.headers['Expires'] = '-1'

    if is_running_test_server() and response.status_code == 200 and 'text/html' in response.headers.get('Content-Type', ''):
        try:
            content = response.get_data(as_text=True)
            if '<body' in content:
                branch_name = get_active_git_branch()
                branch_safe = html.escape(branch_name)
                if branch_name.lower() == 'testing':
                    branch_badge = (
                        f'<span title="Active Git branch checked out in workspace" '
                        f'style="background: #dcfce7; color: #14532d; border: 1px solid #16a34a; '
                        f'font-weight: 900; font-size: 11px; padding: 2px 10px; border-radius: 4px; letter-spacing: 0.5px;">'
                        f'🌿 Branch: {branch_safe}</span>'
                    )
                else:
                    branch_badge = (
                        f'<span title="Workspace is NOT on testing branch! Run run_test_server.bat to switch to testing." '
                        f'style="background: #fee2e2; color: #991b1b; border: 1px solid #dc2626; '
                        f'font-weight: 900; font-size: 11px; padding: 2px 10px; border-radius: 4px; letter-spacing: 0.5px;">'
                        f'⚠️ Branch: {branch_safe} (NOT testing)</span>'
                    )
                banner_html = (
                    '<div class="d-print-none" style="background: repeating-linear-gradient(45deg, #b45309, #b45309 12px, #92400e 12px, #92400e 24px); '
                    'color: #ffffff; text-align: center; font-weight: 700; font-size: 13px; padding: 7px 16px; '
                    'position: sticky; top: 0; z-index: 999999; box-shadow: 0 3px 10px rgba(0,0,0,0.35); '
                    'display: flex; align-items: center; justify-content: center; gap: 10px; border-bottom: 2px solid #78350f; flex-wrap: wrap;">'
                    '<span style="background: #fef3c7; color: #92400e; font-weight: 900; font-size: 11px; padding: 2px 10px; border-radius: 4px; letter-spacing: 1px;">TEST SERVER</span>'
                    + branch_badge +
                    '<span>⚠️ Running on <b>Port 5002</b> &bull; Sandbox Database: <code>test_database.db</code> &bull; Changes will <b>NOT</b> affect Production</span>'
                    '<button type="button" id="btnPullLiveDb" onclick="pullLiveTestDb()" style="background: #fef3c7; color: #78350f; border: 1px solid #d97706; font-size: 11px; font-weight: 800; border-radius: 4px; padding: 3px 10px; cursor: pointer; display: inline-flex; align-items: center; gap: 4px; box-shadow: 0 1px 3px rgba(0,0,0,0.2); transition: all 0.2s;" onmouseover="this.style.background=\'#fde68a\'" onmouseout="this.style.background=\'#fef3c7\'">'
                    '🔄 Pull Live DB Data</button>'
                    '</div>'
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
                )
                content = re.sub(r'(<body[^>]*>)', lambda m: m.group(1) + banner_html, content, count=1, flags=re.IGNORECASE)
                content = re.sub(r'<title>', f'<title>[TEST SERVER - {branch_safe}] ', content, count=1, flags=re.IGNORECASE)
                response.set_data(content)
        except Exception:
            pass

    return response

@app.route('/api/test/pull_live_db', methods=['POST'])
def api_pull_live_db():
    if not is_running_test_server():
        return jsonify({'status': 'error', 'message': 'Operation forbidden: Endpoint restricted to test server instances.'}), 403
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


# ==========================================
#        CONFIGURATION & HELPER VARS
# ==========================================
TARGET_ROUTING_CODE = "BL"
PERMITTED_CODES = {'CBP', 'CNO', 'CBPS', 'CNOS', 'CNIA', 'CCS', 'CCSS', 'D23', 'D80L', 'LLF', 'CBPR'}

from shared_state import socketio, DB_PATH
from database import get_db_connection

def column_exists(cursor, table_name, column_name):
    cursor.execute(f"PRAGMA table_info({table_name})")
    columns = [row['name'] for row in cursor.fetchall()]
    return column_name in columns

def upgrade_db():
    with closing(get_db_connection()) as conn:
        cursor = conn.cursor()
        
        # 1. TRUCK LOGS
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS truck_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                truck_id TEXT, profile_number TEXT, manifest_number TEXT, load_number TEXT,
                gross_weight REAL, test_assigned TEXT, test_status TEXT, exit_weight REAL,
                net_weight REAL, cell_location TEXT, grid_location TEXT
            )
        ''')
        if not column_exists(cursor, 'truck_logs', 'lab_results'): cursor.execute('ALTER TABLE truck_logs ADD COLUMN lab_results TEXT')
        if not column_exists(cursor, 'truck_logs', 'manifest_weight'): cursor.execute('ALTER TABLE truck_logs ADD COLUMN manifest_weight REAL')
        if not column_exists(cursor, 'truck_logs', 'manifest_units'): cursor.execute('ALTER TABLE truck_logs ADD COLUMN manifest_units TEXT')
        if not column_exists(cursor, 'truck_logs', 'date_received'):
            cursor.execute('ALTER TABLE truck_logs ADD COLUMN date_received TEXT')
            cursor.execute("UPDATE truck_logs SET date_received = ? WHERE date_received IS NULL", (date.today().isoformat(),))
        if not column_exists(cursor, 'truck_logs', 'rejection_reason'): cursor.execute('ALTER TABLE truck_logs ADD COLUMN rejection_reason TEXT')
        if not column_exists(cursor, 'truck_logs', 'extra_fees'): cursor.execute('ALTER TABLE truck_logs ADD COLUMN extra_fees TEXT DEFAULT "None"')
        if not column_exists(cursor, 'truck_logs', 'sales_order'): cursor.execute('ALTER TABLE truck_logs ADD COLUMN sales_order TEXT DEFAULT ""')
        if not column_exists(cursor, 'truck_logs', 'time_in'): cursor.execute('ALTER TABLE truck_logs ADD COLUMN time_in TEXT DEFAULT ""')
        if not column_exists(cursor, 'truck_logs', 'time_out'): cursor.execute('ALTER TABLE truck_logs ADD COLUMN time_out TEXT DEFAULT ""')
        if not column_exists(cursor, 'truck_logs', 'specific_gravity'): cursor.execute('ALTER TABLE truck_logs ADD COLUMN specific_gravity REAL')
        if not column_exists(cursor, 'truck_logs', 'measured_ph'): cursor.execute('ALTER TABLE truck_logs ADD COLUMN measured_ph REAL')
        if not column_exists(cursor, 'truck_logs', 'measured_flashpoint'): cursor.execute('ALTER TABLE truck_logs ADD COLUMN measured_flashpoint TEXT')
        if not column_exists(cursor, 'truck_logs', 'measured_sulfides'): cursor.execute('ALTER TABLE truck_logs ADD COLUMN measured_sulfides TEXT')
        if not column_exists(cursor, 'truck_logs', 'measured_cyanide'): cursor.execute('ALTER TABLE truck_logs ADD COLUMN measured_cyanide TEXT')
        if not column_exists(cursor, 'truck_logs', 'measured_free_liquids'): cursor.execute('ALTER TABLE truck_logs ADD COLUMN measured_free_liquids TEXT')
        if not column_exists(cursor, 'truck_logs', 'measured_voc'): cursor.execute('ALTER TABLE truck_logs ADD COLUMN measured_voc REAL')
        if not column_exists(cursor, 'truck_logs', 'voc_pass_fail'): cursor.execute('ALTER TABLE truck_logs ADD COLUMN voc_pass_fail TEXT DEFAULT "N/A"')
        if not column_exists(cursor, 'truck_logs', 'shipping_mode'): cursor.execute("ALTER TABLE truck_logs ADD COLUMN shipping_mode TEXT DEFAULT 'Solid'")
        if not column_exists(cursor, 'truck_logs', 'job_type'): cursor.execute("ALTER TABLE truck_logs ADD COLUMN job_type TEXT DEFAULT 'Standard'")
        if not column_exists(cursor, 'truck_logs', 'container_type'): cursor.execute("ALTER TABLE truck_logs ADD COLUMN container_type TEXT DEFAULT 'End Dump'")

        # 2. MASTER PROFILES 
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS profiles (
                profile_number TEXT PRIMARY KEY, generator TEXT, 
                waste_description TEXT, win_code TEXT, voc_percentage REAL DEFAULT 0.0,
                special_handling TEXT, last_synced_mtime REAL
            )
        ''')
        if not column_exists(cursor, 'profiles', 'generator'): cursor.execute('ALTER TABLE profiles ADD COLUMN generator TEXT')
        if not column_exists(cursor, 'profiles', 'waste_description'): cursor.execute('ALTER TABLE profiles ADD COLUMN waste_description TEXT')
        if not column_exists(cursor, 'profiles', 'win_code'): cursor.execute('ALTER TABLE profiles ADD COLUMN win_code TEXT')
        if not column_exists(cursor, 'profiles', 'special_handling'): cursor.execute('ALTER TABLE profiles ADD COLUMN special_handling TEXT')
        if not column_exists(cursor, 'profiles', 'ph_range'): cursor.execute('ALTER TABLE profiles ADD COLUMN ph_range TEXT')
        if not column_exists(cursor, 'profiles', 'physical_appearance'): cursor.execute('ALTER TABLE profiles ADD COLUMN physical_appearance TEXT')
        if not column_exists(cursor, 'profiles', 'flash_point'): cursor.execute('ALTER TABLE profiles ADD COLUMN flash_point TEXT')
        if not column_exists(cursor, 'profiles', 'expiration_date'): cursor.execute('ALTER TABLE profiles ADD COLUMN expiration_date TEXT')
        if not column_exists(cursor, 'profiles', 'expiration_date'):
            cursor.execute('ALTER TABLE profiles ADD COLUMN expiration_date TEXT')
        if not column_exists(cursor, 'profiles', 'status'):
            cursor.execute('ALTER TABLE profiles ADD COLUMN status TEXT DEFAULT "A"')
        if not column_exists(cursor, 'profiles', 'last_synced_mtime'):
            cursor.execute('ALTER TABLE profiles ADD COLUMN last_synced_mtime REAL')
        if not column_exists(cursor, 'profiles', 'epa_id'):
            cursor.execute('ALTER TABLE profiles ADD COLUMN epa_id TEXT')
        if not column_exists(cursor, 'profiles', 'lab_number'):
            cursor.execute('ALTER TABLE profiles ADD COLUMN lab_number TEXT')
        if not column_exists(cursor, 'profiles', 'haz'):
            cursor.execute('ALTER TABLE profiles ADD COLUMN haz TEXT')
        if not column_exists(cursor, 'profiles', 'rcra'):
            cursor.execute('ALTER TABLE profiles ADD COLUMN rcra TEXT')
        if not column_exists(cursor, 'profiles', 'comments'):
            cursor.execute('ALTER TABLE profiles ADD COLUMN comments TEXT')
        if not column_exists(cursor, 'profiles', 'ldr_required'):
            cursor.execute('ALTER TABLE profiles ADD COLUMN ldr_required TEXT DEFAULT "No"')
        if not column_exists(cursor, 'profiles', 'ldr_option'):
            cursor.execute('ALTER TABLE profiles ADD COLUMN ldr_option INTEGER')
        if not column_exists(cursor, 'profiles', 'shipping_container_type'):
            cursor.execute('ALTER TABLE profiles ADD COLUMN shipping_container_type TEXT')
        if not column_exists(cursor, 'profiles', 'sample_procedures'):
            cursor.execute('ALTER TABLE profiles ADD COLUMN sample_procedures TEXT')
        if not column_exists(cursor, 'profiles', 'verification_procedures'):
            cursor.execute('ALTER TABLE profiles ADD COLUMN verification_procedures TEXT')
        if not column_exists(cursor, 'profiles', 'unloading_instructions'):
            cursor.execute('ALTER TABLE profiles ADD COLUMN unloading_instructions TEXT')
        if not column_exists(cursor, 'profiles', 'special_instructions'):
            cursor.execute('ALTER TABLE profiles ADD COLUMN special_instructions TEXT')
            
        # WIN code must reflect actual profile data from WVI/Master Profile; do not overwrite unknown codes with 'CBP'
        if not column_exists(cursor, 'profiles', 'state_waste_code'):
            cursor.execute('ALTER TABLE profiles ADD COLUMN state_waste_code TEXT')
        if not column_exists(cursor, 'profiles', 'federal_waste_code'):
            cursor.execute('ALTER TABLE profiles ADD COLUMN federal_waste_code TEXT')
        if not column_exists(cursor, 'profiles', 'dot_description'):
            cursor.execute('ALTER TABLE profiles ADD COLUMN dot_description TEXT')
        if not column_exists(cursor, 'profiles', 'cyanide'):
            cursor.execute('ALTER TABLE profiles ADD COLUMN cyanide TEXT DEFAULT "No"')
        if not column_exists(cursor, 'profiles', 'sulfide'):
            cursor.execute('ALTER TABLE profiles ADD COLUMN sulfide TEXT DEFAULT "No"')
        if not column_exists(cursor, 'profiles', 'free_liquids'):
            cursor.execute('ALTER TABLE profiles ADD COLUMN free_liquids TEXT DEFAULT "No"')
        if not column_exists(cursor, 'profiles', 'color'):
            cursor.execute('ALTER TABLE profiles ADD COLUMN color TEXT')
        if not column_exists(cursor, 'profiles', 'treatment_recipe'):
            cursor.execute('ALTER TABLE profiles ADD COLUMN treatment_recipe TEXT')
        if not column_exists(cursor, 'profiles', 'is_user_modified'):
            cursor.execute('ALTER TABLE profiles ADD COLUMN is_user_modified INTEGER DEFAULT 0')
        if not column_exists(cursor, 'profiles', 'last_modified_date'):
            cursor.execute('ALTER TABLE profiles ADD COLUMN last_modified_date DATETIME')
        if not column_exists(cursor, 'profiles', 'est_tons_per_load'):
            cursor.execute('ALTER TABLE profiles ADD COLUMN est_tons_per_load REAL')

        # 3. DAILY SCHEDULE 
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS daily_schedule (
                id INTEGER PRIMARY KEY AUTOINCREMENT, schedule_date TEXT, start_time TEXT,
                end_time TEXT, profile_number TEXT, load_count INTEGER, generator TEXT,
                waste_type TEXT, sales_order TEXT, routing_code TEXT, scheduler_initials TEXT, special_notes TEXT
            )
        ''')
        if not column_exists(cursor, 'daily_schedule', 'voc_level'): cursor.execute('ALTER TABLE daily_schedule ADD COLUMN voc_level REAL')
        if not column_exists(cursor, 'daily_schedule', 'is_unscheduled'): cursor.execute('ALTER TABLE daily_schedule ADD COLUMN is_unscheduled INTEGER DEFAULT 0')
        if not column_exists(cursor, 'daily_schedule', 'order_index'): cursor.execute('ALTER TABLE daily_schedule ADD COLUMN order_index INTEGER DEFAULT 0')
        if not column_exists(cursor, 'daily_schedule', 'series_id'): cursor.execute('ALTER TABLE daily_schedule ADD COLUMN series_id TEXT')
        if not column_exists(cursor, 'daily_schedule', 'is_pinned'): cursor.execute('ALTER TABLE daily_schedule ADD COLUMN is_pinned INTEGER DEFAULT 0')
        if not column_exists(cursor, 'daily_schedule', 'est_tons_per_load'): cursor.execute('ALTER TABLE daily_schedule ADD COLUMN est_tons_per_load REAL')

        # 4. CREATE STU DRUM INVENTORY TABLE
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS drum_inventory (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                track_no TEXT,
                inb_prof TEXT,
                process_type TEXT,
                weight REAL,
                ph REAL,
                age REAL,
                voc_ppm REAL,
                voc_weight REAL,
                import_date TEXT
            )
        ''')
        if not column_exists(cursor, 'drum_inventory', 'manifest'): cursor.execute('ALTER TABLE drum_inventory ADD COLUMN manifest TEXT')
        if not column_exists(cursor, 'drum_inventory', 'job_id'): cursor.execute('ALTER TABLE drum_inventory ADD COLUMN job_id TEXT')
        if not column_exists(cursor, 'drum_inventory', 'status'): 
            cursor.execute("ALTER TABLE drum_inventory ADD COLUMN status TEXT DEFAULT 'FINAL CODED'")
        else:
            # Fix legacy PENDING status values to FINAL CODED
            cursor.execute("UPDATE drum_inventory SET status = 'FINAL CODED' WHERE status = 'PENDING'")
        if not column_exists(cursor, 'drum_inventory', 'location'): cursor.execute('ALTER TABLE drum_inventory ADD COLUMN location TEXT')
        if not column_exists(cursor, 'drum_inventory', 'reject_notes'): cursor.execute('ALTER TABLE drum_inventory ADD COLUMN reject_notes TEXT')
        if not column_exists(cursor, 'drum_inventory', 'outgoing_manifest'): cursor.execute('ALTER TABLE drum_inventory ADD COLUMN outgoing_manifest TEXT')
        if not column_exists(cursor, 'drum_inventory', 'last_scan_date'): cursor.execute('ALTER TABLE drum_inventory ADD COLUMN last_scan_date TEXT')

        # 5. DRUM SAMPLING COMPLIANCE TABLES
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS compliance_tracker (
                profile TEXT PRIMARY KEY,
                last_voc_test_date DATE,
                drums_since_last_test INTEGER
            );
        ''')
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS audit_log (
                log_id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp DATETIME,
                profile TEXT,
                drum_id TEXT,
                manifest TEXT,
                trigger_reason TEXT,
                chemist_name TEXT,
                voc_result REAL
            );
        ''')
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS put_pile_retreats (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                track_no TEXT,
                retreat_date TEXT,
                recipe TEXT,
                notes TEXT
            );
        ''')

        # 6. DRUM LAB QUEUE
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS drum_lab_queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id TEXT, drum_id TEXT, profile TEXT, manifest TEXT,
                tests_required TEXT, status TEXT DEFAULT 'PENDING',
                fp_result TEXT, ph_result REAL, voc_result REAL, notes TEXT
            )
        ''')
        if not column_exists(cursor, 'drum_lab_queue', 'flashpoint'): cursor.execute('ALTER TABLE drum_lab_queue ADD COLUMN flashpoint TEXT')
        if not column_exists(cursor, 'drum_lab_queue', 'cyanide'): cursor.execute('ALTER TABLE drum_lab_queue ADD COLUMN cyanide TEXT')
        if not column_exists(cursor, 'drum_lab_queue', 'sulfide'): cursor.execute('ALTER TABLE drum_lab_queue ADD COLUMN sulfide TEXT')
        if not column_exists(cursor, 'drum_lab_queue', 'oxidation'): cursor.execute('ALTER TABLE drum_lab_queue ADD COLUMN oxidation TEXT')
        if not column_exists(cursor, 'drum_lab_queue', 'coded_in_win'): cursor.execute('ALTER TABLE drum_lab_queue ADD COLUMN coded_in_win INTEGER DEFAULT 0')
        if not column_exists(cursor, 'drum_lab_queue', 'sample_num'): cursor.execute('ALTER TABLE drum_lab_queue ADD COLUMN sample_num TEXT')
        if not column_exists(cursor, 'drum_lab_queue', 'waste_code'): cursor.execute('ALTER TABLE drum_lab_queue ADD COLUMN waste_code TEXT')
        
        # 7. WVI PROFILE CACHE (Prevent JOIN crashes)
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS profile_wvi (
                profile TEXT PRIMARY KEY,
                filename TEXT,
                generator_name TEXT,
                waste_name TEXT,
                physical_description TEXT,
                ldr TEXT,
                state_waste_codes TEXT,
                federal_waste_codes TEXT,
                dot_description TEXT,
                handling_instruction TEXT,
                sample_procedures TEXT,
                verification_procedures TEXT,
                ph_min REAL,
                ph_max REAL,
                sulfides TEXT,
                cyanide TEXT,
                free_liquids TEXT,
                flashpoint TEXT,
                unloading_instructions TEXT,
                reactivity_codes TEXT,
                approved_date TEXT,
                expiration_date TEXT,
                lab_num TEXT,
                voc_ppm REAL,
                treatment_information TEXT,
                notes_revisions TEXT,
                is_synced INTEGER DEFAULT 0
            )
        ''')
        if not column_exists(cursor, 'profile_wvi', 'is_synced'):
            cursor.execute('ALTER TABLE profile_wvi ADD COLUMN is_synced INTEGER DEFAULT 0')
        if not column_exists(cursor, 'profile_wvi', 'color'):
            cursor.execute('ALTER TABLE profile_wvi ADD COLUMN color TEXT')
            
        # 8. WASTE ACCEPTANCE ACTIVE REVIEWS LOG
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS waste_acceptance_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                profile_number TEXT UNIQUE,
                status TEXT DEFAULT 'Needs Review',
                assigned_to TEXT,
                notes TEXT,
                date_added DATETIME DEFAULT CURRENT_TIMESTAMP,
                last_updated DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        if not column_exists(cursor, 'waste_acceptance_log', 'generator_requestor'):
            cursor.execute('ALTER TABLE waste_acceptance_log ADD COLUMN generator_requestor TEXT')
        if not column_exists(cursor, 'waste_acceptance_log', 'is_archived'):
            cursor.execute('ALTER TABLE waste_acceptance_log ADD COLUMN is_archived INTEGER DEFAULT 0')
        if not column_exists(cursor, 'waste_acceptance_log', 'date_added'):
            cursor.execute('ALTER TABLE waste_acceptance_log ADD COLUMN date_added DATETIME')
            cursor.execute('UPDATE waste_acceptance_log SET date_added = last_updated WHERE date_added IS NULL')
        if not column_exists(cursor, 'waste_acceptance_log', 'expiration_date'):
            cursor.execute('ALTER TABLE waste_acceptance_log ADD COLUMN expiration_date TEXT')
        if not column_exists(cursor, 'waste_acceptance_log', 'cp1_lab_number'):
            cursor.execute('ALTER TABLE waste_acceptance_log ADD COLUMN cp1_lab_number TEXT')
        
        # 9. PROFILE ATTACHMENTS TABLE
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS profile_attachments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                profile_number TEXT,
                filename TEXT,
                file_path TEXT,
                upload_date DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        # 10. VOC ANALYZER LOGS TABLE (> 50 PPM)
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS voc_analyzer_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                profile_number TEXT,
                cp1_number TEXT,
                voc_analyzer_value REAL,
                original_voc_value REAL,
                tested_by TEXT,
                test_date DATETIME DEFAULT CURRENT_TIMESTAMP,
                notes TEXT
            )
        ''')

        # Automated Priority Task: Enforce EXPIRED status on all profiles whose expiration date has passed
        try:
            from database import auto_sanitize_expired_profiles
            auto_sanitize_expired_profiles(conn)
        except Exception as auto_exp_e:
            print(f"Startup auto_sanitize_expired_profiles warning: {auto_exp_e}")

        # 11. SULFIDE TESTING LOGS TABLE (5-SAMPLE 90% CI STATISTICAL SUITE)
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS sulfide_testing_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                profile_number TEXT,
                cp1_number TEXT,
                lab_number TEXT,
                weight_ticket TEXT,
                sample_count INTEGER,
                total_sulfide_samples TEXT,
                reactive_sulfide_samples TEXT,
                total_sulfide_mean REAL,
                total_sulfide_stddev REAL,
                total_sulfide_90ci REAL,
                reactive_sulfide_mean REAL,
                reactive_sulfide_stddev REAL,
                reactive_sulfide_90ci REAL,
                degrees_of_freedom INTEGER,
                t_value REAL,
                reactive_pass INTEGER,
                tested_by TEXT,
                test_date DATETIME DEFAULT CURRENT_TIMESTAMP,
                notes TEXT
            )
        ''')
        if not column_exists(cursor, 'sulfide_testing_logs', 'sample_metadata'):
            cursor.execute('ALTER TABLE sulfide_testing_logs ADD COLUMN sample_metadata TEXT')
        if not column_exists(cursor, 'sulfide_testing_logs', 'total_sulfide'):
            cursor.execute('ALTER TABLE sulfide_testing_logs ADD COLUMN total_sulfide REAL')
        if not column_exists(cursor, 'sulfide_testing_logs', 'reactive_sulfide'):
            cursor.execute('ALTER TABLE sulfide_testing_logs ADD COLUMN reactive_sulfide REAL')
        if not column_exists(cursor, 'sulfide_testing_logs', 'tested_by'):
            cursor.execute("ALTER TABLE sulfide_testing_logs ADD COLUMN tested_by TEXT DEFAULT 'Lab Chemist'")

        # Add performance indexes
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_profiles_win_code ON profiles (win_code)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_truck_logs_profile_number ON truck_logs (profile_number)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_truck_logs_date_received ON truck_logs (date_received)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_daily_schedule_schedule_date ON daily_schedule (schedule_date)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_daily_schedule_profile_number ON daily_schedule (profile_number)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_profile_wvi_profile ON profile_wvi (profile)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_profile_attachments_profile ON profile_attachments (profile_number)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_voc_analyzer_profile ON voc_analyzer_logs (profile_number)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_sulfide_logs_profile ON sulfide_testing_logs (profile_number)")

        # Add expression indexes for case-insensitive TRIM(UPPER(...)) queries
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_profiles_upper_prof ON profiles (TRIM(UPPER(profile_number)))")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_truck_logs_upper_prof ON truck_logs (TRIM(UPPER(profile_number)))")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_daily_schedule_upper_prof ON daily_schedule (TRIM(UPPER(profile_number)))")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_profile_wvi_upper_prof ON profile_wvi (TRIM(UPPER(profile)))")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_wa_log_upper_prof ON waste_acceptance_log (TRIM(UPPER(profile_number)))")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_voc_analyzer_upper_prof ON voc_analyzer_logs (TRIM(UPPER(profile_number)))")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_sulfide_logs_upper_prof ON sulfide_testing_logs (TRIM(UPPER(profile_number)))")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_drum_inv_upper_prof ON drum_inventory (TRIM(UPPER(inb_prof)))")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_drum_queue_upper_prof ON drum_lab_queue (TRIM(UPPER(profile)))")
        
        # 12. Unit 35 Tonnage Budget & Cap Space Tables
        try:
            from tonnage_services import init_tonnage_budget_tables
            init_tonnage_budget_tables(conn)
        except Exception as te:
            print(f"Warning initializing tonnage budget tables: {te}")

        # 13. CP-1 New Profile Lab Stamp & Receiving Report Records
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS cp1_lab_stamps (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                profile_number TEXT NOT NULL,
                lab_no TEXT,
                drum_id TEXT,
                job_id TEXT,
                manifest_number TEXT,
                generator_name TEXT,
                waste_description TEXT,
                date_received TEXT,
                -- Right Stamp (Lab Analytical Results)
                texture TEXT,
                color TEXT,
                ph_value TEXT,
                ph_dilution TEXT DEFAULT '1:10',
                ph_temp_c TEXT DEFAULT '20.0',
                spec_gravity TEXT,
                total_sulfides_ppm TEXT DEFAULT '-',
                reactive_sulfides_ppm TEXT DEFAULT '-',
                voc_ppm TEXT DEFAULT '',
                voc_by TEXT DEFAULT '',
                reviewed_by TEXT DEFAULT '',
                reviewed_date TEXT,
                -- Drum Screening Row Extras
                final_code TEXT,
                cont_size TEXT DEFAULT '55',
                cont_type TEXT DEFAULT 'DM',
                chlorine_res TEXT DEFAULT '-',
                btu_res TEXT DEFAULT '-',
                cc_insp TEXT DEFAULT 'Pass',
                cyanide_res TEXT DEFAULT '-',
                ign_res TEXT DEFAULT '-',
                oxid_res TEXT DEFAULT '-',
                pcb_ppm TEXT DEFAULT '-',
                rad_res TEXT DEFAULT '-',
                h2o_mix_res TEXT DEFAULT '-',
                weight_lbs TEXT,
                screening_comments TEXT,
                -- Left Stamp (Chain of Custody - Editable on Report)
                sampled_by TEXT,
                sampled_date TEXT,
                relinquished_by TEXT,
                relinquished_date TEXT,
                received_by TEXT,
                received_date TEXT,
                test_cp1 INTEGER DEFAULT 1,
                test_voc INTEGER DEFAULT 1,
                test_fp INTEGER DEFAULT 1,
                test_other TEXT,
                free_liquids TEXT DEFAULT 'NO',
                custody_notes TEXT,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_cp1_stamps_profile ON cp1_lab_stamps (TRIM(UPPER(profile_number)))")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_cp1_stamps_drum ON cp1_lab_stamps (drum_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_cp1_stamps_lab_no ON cp1_lab_stamps (lab_no)")

        # 14. DRUM AUTO-CODING & SECONDARY RECEIVING REPORT SCHEMA
        auto_coding_columns = [
            ('auto_tag_code', 'TEXT'),
            ('auto_process_desc', 'TEXT'),
            ('rule_id_triggered', 'TEXT'),
            ('rule_explanation', 'TEXT'),
            ('final_tag_code', 'TEXT'),
            ('final_process_desc', 'TEXT'),
            ('tag_code', 'TEXT'),
            ('process_description', 'TEXT'),
            ('tag_override_reason', 'TEXT'),
            ('storage_location_suggested', 'TEXT'),
            ('has_discrepancy_warning', 'INTEGER DEFAULT 0'),
            ('discrepancy_warnings_json', 'TEXT'),
            ('coding_status', "TEXT DEFAULT 'PENDING'"),
            ('tag_committed_by', 'TEXT'),
            ('tag_committed_at', 'TEXT'),
        ]
        for tbl in ('drum_inventory', 'drum_lab_queue', 'cp1_lab_stamps'):
            for col_name, col_def in auto_coding_columns:
                if not column_exists(cursor, tbl, col_name):
                    cursor.execute(f"ALTER TABLE {tbl} ADD COLUMN {col_name} {col_def}")

        # 15. Lab Inventory & Reagent Hub Tables (68BL Lab Items)
        try:
            from lab_inventory_services import init_lab_inventory_tables
            init_lab_inventory_tables(conn)
        except Exception as lie:
            print(f"Warning initializing lab inventory tables: {lie}")

        # 16. VPI Disposal & Landfill Estimation Log (Drums & Put Piles removed from VPI)
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS vpi_disposal_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                batch_id TEXT NOT NULL,
                track_no TEXT NOT NULL UNIQUE,
                processed_date TEXT NOT NULL,
                upload_timestamp TEXT NOT NULL,
                inb_prof TEXT,
                manifest TEXT,
                job_id TEXT,
                process_type TEXT,
                item_category TEXT NOT NULL,
                weight_lbs REAL DEFAULT 0.0,
                weight_tons REAL DEFAULT 0.0,
                voc_ppm REAL DEFAULT 0.0,
                voc_weight_product REAL DEFAULT 0.0,
                last_location TEXT,
                vpi_filename TEXT
            )
        ''')
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_vpi_disp_date ON vpi_disposal_log (processed_date)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_vpi_disp_batch ON vpi_disposal_log (batch_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_vpi_disp_track ON vpi_disposal_log (TRIM(UPPER(track_no)))")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_vpi_disp_prof ON vpi_disposal_log (TRIM(UPPER(inb_prof)))")

        # Normalize any legacy uncoded VPI drums (NULL / blank / NaN process_type) to UNCODED + PLANT RECEIVED
        cursor.execute("""
            UPDATE drum_inventory
            SET process_type = 'UNCODED',
                status = CASE
                    WHEN status IS NULL OR TRIM(UPPER(status)) = 'FINAL CODED' THEN 'PLANT RECEIVED'
                    ELSE status
                END
            WHERE process_type IS NULL
               OR TRIM(UPPER(process_type)) IN ('', 'NAN', 'NONE', 'NULL', '<NA>', 'UNCODED')
        """)

        # Safeguard: ensure uncoded or offsite/hold containers are never counted in Unit 35 landfill estimation
        cursor.execute("""
            DELETE FROM vpi_disposal_log
            WHERE process_type IS NULL
               OR TRIM(UPPER(process_type)) IN (
                   '', 'NAN', 'NONE', 'NULL', '<NA>', 'UNCODED', 'PENDING SAMPLING', 'TESTED',
                   'STABSOLIDS 13', 'STABSOLIDS13', 'STAB 13', 'STAB13',
                   'STABSOLIDS 15', 'STABSOLIDS15', 'STAB 15', 'STAB15'
               )
        """)

        # 16. APP SETTINGS (key-value store for site-wide settings like shift bulletin)
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS app_settings (
                key TEXT PRIMARY KEY,
                value TEXT,
                updated_at TEXT
            )
        ''')
        default_bulletin = "Contractors working near Scale 2 until 14:00 — use spotters when backing roll-offs."
        cursor.execute('''
            INSERT OR IGNORE INTO app_settings (key, value, updated_at)
            VALUES ('shift_safety_bulletin', ?, datetime('now', 'localtime'))
        ''', (default_bulletin,))

        conn.commit()

print("[DEBUG] 3. Running upgrade_db()...")
upgrade_db()
print("[DEBUG] 4. upgrade_db() completed successfully.")

# ==========================================
#        ROUTES (PORTAL / HUB)
# ==========================================

@app.route('/')
def portal_hub(): 
    today_str = date.today().isoformat()
    today_display = date.today().strftime('%a, %b %d, %Y').upper()
    month_prefix = date.today().strftime('%Y-%m-') + '%'

    with closing(get_db_connection()) as conn:
        # 1. Scheduled Loads Today
        sched_row = conn.execute("SELECT COALESCE(SUM(load_count), 0) FROM daily_schedule WHERE schedule_date = ?", (today_str,)).fetchone()
        scheduled_today_count = sched_row[0] if sched_row else 0

        # 2. Logistics & Active Scale
        logistics_count = conn.execute("SELECT COUNT(*) FROM truck_logs WHERE exit_weight IS NULL AND UPPER(COALESCE(test_status, '')) NOT IN ('REJECTED', 'VOID', 'VOIDED')").fetchone()[0]

        # 3. Drum Processing & VPI Landfill Disposals
        stu_active_count = conn.execute("SELECT COUNT(*) FROM drum_inventory WHERE UPPER(COALESCE(status, '')) NOT IN ('DISPOSED', 'OFFSITE', 'DELETED', 'MISSING', 'REJECTED')").fetchone()[0]
        stu_uncoded_count = conn.execute("SELECT COUNT(*) FROM drum_inventory WHERE UPPER(COALESCE(process_type, '')) IN ('', 'UNCODED', 'NONE', 'NULL', 'NAN') OR UPPER(COALESCE(status, '')) = 'PLANT RECEIVED'").fetchone()[0]
        drums_count = conn.execute("SELECT COUNT(*) FROM drum_inventory WHERE process_type = 'PENDING SAMPLING'").fetchone()[0]

        try:
            mtd_row = conn.execute('''
                SELECT 
                    COUNT(CASE WHEN item_category='DRUM' THEN 1 END) as drum_cnt,
                    COALESCE(SUM(CASE WHEN item_category='DRUM' THEN weight_tons ELSE 0 END), 0.0) as drum_tons,
                    COUNT(1) as total_cnt,
                    COALESCE(SUM(weight_tons), 0.0) as total_tons
                FROM vpi_disposal_log 
                WHERE processed_date LIKE ?
            ''', (month_prefix,)).fetchone()
            mtd_disposed_drums = mtd_row['drum_cnt'] if mtd_row and mtd_row['drum_cnt'] else 0
            mtd_disposed_tons = round(mtd_row['total_tons'], 2) if mtd_row and mtd_row['total_tons'] else 0.0
        except Exception:
            mtd_disposed_drums = 0
            mtd_disposed_tons = 0.0
        
        # 4. Laboratory
        lab_bulk = conn.execute("SELECT COUNT(*) FROM truck_logs WHERE test_status = 'WEIGHED IN' AND test_assigned NOT LIKE 'LAS%'").fetchone()[0]
        lab_drums = conn.execute("SELECT COUNT(*) FROM drum_lab_queue WHERE status = 'PENDING'").fetchone()[0]
        lab_total = lab_bulk + lab_drums
        
        # 5. Approvals
        las_count = conn.execute("SELECT COUNT(*) FROM truck_logs WHERE test_assigned LIKE 'LAS%' AND test_status = 'WEIGHED IN'").fetchone()[0]
        drum_jobs_count = conn.execute("SELECT COUNT(DISTINCT job_id) FROM drum_lab_queue WHERE status != 'FINAL CODED' AND job_id IS NOT NULL").fetchone()[0]
        approvals_total = las_count + drum_jobs_count

        from lab_inventory_services import get_lab_hub_alert_summary
        lab_inv_alerts = get_lab_hub_alert_summary(conn) or {}
        if isinstance(lab_inv_alerts, dict):
            lab_inv_alerts['total_alerts'] = (
                lab_inv_alerts.get('expired', 0) +
                lab_inv_alerts.get('expiring_soon', 0) +
                lab_inv_alerts.get('out_of_stock', 0) +
                lab_inv_alerts.get('low_stock', 0)
            )

        # 6. Shift Safety Bulletin
        bulletin_row = conn.execute("SELECT value, updated_at FROM app_settings WHERE key = 'shift_safety_bulletin'").fetchone()
        shift_safety_bulletin = bulletin_row['value'] if bulletin_row and bulletin_row['value'] else "Contractors working near Scale 2 until 14:00 — use spotters when backing roll-offs."
        shift_safety_updated = bulletin_row['updated_at'] if bulletin_row and bulletin_row['updated_at'] else "Today"
        
    return render_template('index.html', 
                           today_str=today_str,
                           today_display=today_display,
                           scheduled_today_count=scheduled_today_count,
                           logistics_count=logistics_count, 
                           stu_active_count=stu_active_count,
                           stu_uncoded_count=stu_uncoded_count,
                           mtd_disposed_drums=mtd_disposed_drums,
                           mtd_disposed_tons=mtd_disposed_tons,
                           drums_count=drums_count, 
                           lab_bulk=lab_bulk,
                           lab_drums=lab_drums,
                           lab_total=lab_total, 
                           lab_inv_alerts=lab_inv_alerts,
                           approvals_total=approvals_total,
                           las_count=las_count,
                           drum_jobs_count=drum_jobs_count,
                           shift_safety_bulletin=shift_safety_bulletin,
                           shift_safety_updated=shift_safety_updated)

@app.route('/api/home/safety-bulletin', methods=['POST'])
def save_safety_bulletin():
    data = request.get_json(silent=True) or request.form
    bulletin_text = (data.get('bulletin') or '').strip()
    if not bulletin_text:
        return jsonify({'status': 'error', 'message': 'Bulletin text cannot be empty'}), 400
    with closing(get_db_connection()) as conn:
        conn.execute('''
            INSERT OR REPLACE INTO app_settings (key, value, updated_at)
            VALUES ('shift_safety_bulletin', ?, datetime('now', 'localtime'))
        ''', (bulletin_text,))
        conn.commit()
    return jsonify({'status': 'success', 'bulletin': bulletin_text})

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

    with closing(get_db_connection()) as conn:
        facility_average_row = conn.execute('''
            SELECT AVG(net_weight) AS avg_tons
            FROM truck_logs
            WHERE exit_weight IS NOT NULL
              AND net_weight > 0
              AND UPPER(COALESCE(test_status, '')) NOT IN ('REJECTED', 'VOID', 'VOIDED')
              AND COALESCE(cell_location, '') NOT LIKE '31%'
        ''').fetchone()
        facility_average = float(facility_average_row['avg_tons'] or 20.0)

        profile_averages = {
            str(row['profile_number'] or '').strip().upper(): {
                'avg_tons': float(row['avg_tons']),
                'sample_size': int(row['sample_size'])
            }
            for row in conn.execute('''
                SELECT
                    TRIM(UPPER(profile_number)) AS profile_number,
                    AVG(net_weight) AS avg_tons,
                    COUNT(*) AS sample_size
                FROM truck_logs
                WHERE exit_weight IS NOT NULL
                  AND net_weight > 0
                  AND UPPER(COALESCE(test_status, '')) NOT IN ('REJECTED', 'VOID', 'VOIDED')
                  AND COALESCE(cell_location, '') NOT LIKE '31%'
                GROUP BY TRIM(UPPER(profile_number))
            ''').fetchall()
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
                local_exists = os.path.exists(DB_PATH)
                local_mtime = os.path.getmtime(DB_PATH) if local_exists else 0
                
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
    
    # Launch network compliance uploads sync asynchronously in background to keep server startup instant
    def _async_startup_upload_sync():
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


