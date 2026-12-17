"""Database schema migrations and upgrades for 68BL Workbench."""

from contextlib import closing
from datetime import date
from database import get_db_connection

def column_exists(cursor, table_name, column_name):
    cursor.execute(f"PRAGMA table_info({table_name})")
    columns = [row['name'] for row in cursor.fetchall()]
    return column_name in columns

SCHEMA_VERSION = 31

def upgrade_db(force=False):
    with closing(get_db_connection()) as conn:
        cursor = conn.cursor()
        try:
            cur_ver = int(cursor.execute("PRAGMA user_version").fetchone()[0] or 0)
        except Exception:
            cur_ver = 0
        if not force and cur_ver >= SCHEMA_VERSION:
            return
        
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
        if not column_exists(cursor, 'profiles', 'last_modified_epoch'):
            cursor.execute('ALTER TABLE profiles ADD COLUMN last_modified_epoch REAL')
        if not column_exists(cursor, 'profiles', 'last_excel_status'):
            cursor.execute('ALTER TABLE profiles ADD COLUMN last_excel_status TEXT')
        if not column_exists(cursor, 'profiles', 'last_excel_exp_date'):
            cursor.execute('ALTER TABLE profiles ADD COLUMN last_excel_exp_date TEXT')
        if not column_exists(cursor, 'profiles', 'est_tons_per_load'):
            cursor.execute('ALTER TABLE profiles ADD COLUMN est_tons_per_load REAL')
        if not column_exists(cursor, 'profiles', 'notes_revisions'):
            cursor.execute('ALTER TABLE profiles ADD COLUMN notes_revisions TEXT')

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
        for col, col_def in [
            ('profile', 'TEXT'),
            ('profile_number', 'TEXT'),
            ('manifest', 'TEXT'),
            ('tests_required', 'TEXT'),
            ('fp_result', 'TEXT'),
            ('ph_result', 'REAL'),
            ('voc_result', 'REAL'),
            ('notes', 'TEXT'),
            ('flashpoint', 'TEXT'),
            ('cyanide', 'TEXT'),
            ('sulfide', 'TEXT'),
            ('oxidation', 'TEXT'),
            ('coded_in_win', 'INTEGER DEFAULT 0'),
            ('sample_num', 'TEXT'),
            ('waste_code', 'TEXT'),
            ('voc_mode', "TEXT DEFAULT 'GC'"),
            ('cp1_stamp_id', 'INTEGER'),
            ('date_tested', 'TEXT'),
            ('chemist', 'TEXT'),
        ]:
            if not column_exists(cursor, 'drum_lab_queue', col):
                cursor.execute(f"ALTER TABLE drum_lab_queue ADD COLUMN {col} {col_def}")

        cursor.execute("UPDATE drum_lab_queue SET profile = profile_number WHERE profile IS NULL AND profile_number IS NOT NULL")
        cursor.execute("UPDATE drum_lab_queue SET profile_number = profile WHERE profile_number IS NULL AND profile IS NOT NULL")
        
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
                is_synced INTEGER DEFAULT 0,
                file_mtime REAL
            )
        ''')
        if not column_exists(cursor, 'profile_wvi', 'is_synced'):
            cursor.execute('ALTER TABLE profile_wvi ADD COLUMN is_synced INTEGER DEFAULT 0')
        if not column_exists(cursor, 'profile_wvi', 'color'):
            cursor.execute('ALTER TABLE profile_wvi ADD COLUMN color TEXT')
        if not column_exists(cursor, 'profile_wvi', 'file_mtime'):
            cursor.execute('ALTER TABLE profile_wvi ADD COLUMN file_mtime REAL')
            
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
        if not column_exists(cursor, 'waste_acceptance_log', 'status_updated_at'):
            cursor.execute('ALTER TABLE waste_acceptance_log ADD COLUMN status_updated_at DATETIME')
            cursor.execute('UPDATE waste_acceptance_log SET status_updated_at = COALESCE(last_updated, date_added) WHERE status_updated_at IS NULL')
        if not column_exists(cursor, 'waste_acceptance_log', 'status_updated_epoch'):
            cursor.execute('ALTER TABLE waste_acceptance_log ADD COLUMN status_updated_epoch REAL')
        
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

        # 10. VOC LOGS TABLE (ANALYZER & GC)
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS voc_analyzer_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                profile_number TEXT,
                cp1_number TEXT,
                voc_analyzer_value REAL,
                gc_voc_value REAL,
                original_voc_value REAL,
                tested_by TEXT,
                test_date DATETIME DEFAULT CURRENT_TIMESTAMP,
                notes TEXT
            )
        ''')
        for col, col_def in [
            ('profile_number', 'TEXT'),
            ('cp1_number', 'TEXT'),
            ('voc_analyzer_value', 'REAL'),
            ('gc_voc_value', 'REAL'),
            ('original_voc_value', 'REAL'),
            ('tested_by', 'TEXT'),
            ('test_date', 'DATETIME DEFAULT CURRENT_TIMESTAMP'),
            ('notes', 'TEXT'),
        ]:
            if not column_exists(cursor, 'voc_analyzer_logs', col):
                cursor.execute(f"ALTER TABLE voc_analyzer_logs ADD COLUMN {col} {col_def}")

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
        if column_exists(cursor, 'drum_lab_queue', 'profile'):
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_drum_queue_upper_prof ON drum_lab_queue (TRIM(UPPER(profile)))")
        
        # 12. Unit 35 Tonnage Budget & Cap Space Tables
        try:
            from tonnage_services import init_tonnage_budget_tables
            init_tonnage_budget_tables(conn)
            if column_exists(cursor, 'tonnage_budget_profiles', 'profile_number'):
                for col, col_def in [
                    ('win_code_override', 'TEXT'),
                    ('display_order', 'INTEGER DEFAULT 0'),
                    ('est_tons_per_load', 'REAL DEFAULT 20.0'),
                    ('customer_label', 'TEXT'),
                    ('group_code', 'TEXT'),
                ]:
                    if not column_exists(cursor, 'tonnage_budget_profiles', col):
                        cursor.execute(f"ALTER TABLE tonnage_budget_profiles ADD COLUMN {col} {col_def}")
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

        # 16. Safety Portal: HazCom Chemical Inventory & 30-Yr SDS Archive Tables
        try:
            from safety_services import init_safety_sds_tables
            init_safety_sds_tables(conn)
        except Exception as sse:
            print(f"Warning initializing safety SDS tables: {sse}")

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

        # Auto-complete lab queue records for containers that have already been Final Coded in inventory:
        cursor.execute("""
            UPDATE drum_lab_queue
            SET status = 'FINAL CODED', coded_in_win = 1
            WHERE status != 'FINAL CODED' AND (
                TRIM(UPPER(drum_id)) IN (
                    SELECT TRIM(UPPER(track_no)) FROM drum_inventory 
                    WHERE status = 'FINAL CODED' OR process_type NOT IN ('UNCODED', 'PENDING SAMPLING', 'TESTED')
                )
                OR job_id IN (
                    SELECT job_id FROM drum_inventory 
                    GROUP BY job_id 
                    HAVING COUNT(1) > 0 AND COUNT(CASE WHEN status != 'FINAL CODED' THEN 1 END) = 0
                )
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

        # 17. STU PUT PILE MAP, LAB RELEASE & GREEN MAP TRACKING TABLES
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS stu_put_piles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                pad_name TEXT DEFAULT 'UNIT_34_NORTH_MAP_1',
                slot_code TEXT,
                grid_location TEXT,
                batch_number TEXT NOT NULL,
                pile_seq INTEGER DEFAULT 1,
                skip_range TEXT,
                batch_label TEXT,
                operator_initials TEXT,
                track_no TEXT,
                weight_tons REAL DEFAULT 0.0,
                weight_lbs REAL DEFAULT 0.0,
                source_type TEXT DEFAULT 'BULK',
                manifests_json TEXT,
                waste_codes TEXT,
                generator_summary TEXT,
                status TEXT DEFAULT 'PENDING_LAB',
                is_active_on_pad INTEGER DEFAULT 1,
                retreat_count INTEGER DEFAULT 0,
                parent_pile_id INTEGER,
                released_to_stu_date TEXT,
                landfill_release_id INTEGER,
                landfill_release_date TEXT,
                landfill_grid TEXT,
                notes TEXT,
                created_at TEXT,
                updated_at TEXT
            )
        ''')
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS stu_put_pile_lab_samples (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                pile_id INTEGER NOT NULL,
                attempt_num INTEGER DEFAULT 1,
                sample_date TEXT,
                sample_time TEXT,
                sampled_by TEXT DEFAULT 'SA',
                lab_name TEXT DEFAULT 'WCL',
                sdg_number TEXT,
                lab_sample_id TEXT,
                client_sample_id TEXT,
                requested_tests TEXT,
                tclp_ph REAL,
                analytes_json TEXT,
                overall_result TEXT DEFAULT 'PENDING',
                failed_constituents TEXT,
                reviewer_1 TEXT,
                reviewer_1_date TEXT,
                reviewer_2 TEXT,
                reviewer_2_date TEXT,
                pdf_filename TEXT,
                pdf_stored_path TEXT,
                notes TEXT,
                created_at TEXT
            )
        ''')
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS stu_put_pile_map_snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                map_type TEXT NOT NULL,
                map_date TEXT NOT NULL,
                covered_time TEXT,
                final_map_by TEXT,
                released_to_landfill_date TEXT,
                landfill_grid TEXT,
                released_to_stu_date TEXT,
                total_tonnage_moved REAL DEFAULT 0.0,
                pile_count INTEGER DEFAULT 0,
                notes TEXT,
                snapshot_json TEXT,
                created_at TEXT
            )
        ''')
        for col, col_def in [
            ('pile_id', 'INTEGER'),
            ('batch_label', 'TEXT'),
            ('failed_constituents', 'TEXT'),
            ('retreat_cycle', 'INTEGER DEFAULT 1'),
            ('released_to_stu_date', 'TEXT'),
            ('action_type', "TEXT DEFAULT 'RETREAT'"),
        ]:
            if not column_exists(cursor, 'put_pile_retreats', col):
                cursor.execute(f"ALTER TABLE put_pile_retreats ADD COLUMN {col} {col_def}")

        cursor.execute("CREATE INDEX IF NOT EXISTS idx_stu_put_piles_active ON stu_put_piles (is_active_on_pad, slot_code)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_stu_put_piles_track ON stu_put_piles (TRIM(UPPER(track_no)))")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_stu_put_piles_status ON stu_put_piles (status)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_stu_pile_labs_pile ON stu_put_pile_lab_samples (pile_id, attempt_num)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_stu_pile_maps_date ON stu_put_pile_map_snapshots (map_date, map_type)")

        # 18. ADMINISTRATOR PORTAL: SAFETY BULLETINS, DAILY TAILGATE TOPICS, PAD CONDITIONS & AUDIT LOG
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS safety_bulletins (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT DEFAULT '',
                message TEXT NOT NULL,
                severity TEXT DEFAULT 'INFO',
                is_pinned INTEGER DEFAULT 0,
                is_active INTEGER DEFAULT 1,
                expires_at TEXT DEFAULT '',
                created_at TEXT,
                updated_at TEXT
            )
        ''')
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS safety_tailgate_topics (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                body TEXT NOT NULL,
                category TEXT DEFAULT 'General',
                is_active INTEGER DEFAULT 1,
                is_featured INTEGER DEFAULT 0,
                sort_order INTEGER DEFAULT 0,
                created_at TEXT,
                updated_at TEXT
            )
        ''')
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS admin_audit_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                actor TEXT DEFAULT 'Admin',
                module TEXT NOT NULL,
                action TEXT NOT NULL,
                summary TEXT NOT NULL,
                details TEXT DEFAULT '',
                ip_address TEXT DEFAULT ''
            )
        ''')

        # Seed safety_bulletins from existing shift_safety_bulletin if table is empty
        b_cnt = cursor.execute("SELECT COUNT(*) FROM safety_bulletins").fetchone()[0]
        if b_cnt == 0:
            existing_b = cursor.execute(
                "SELECT value, updated_at FROM app_settings WHERE key = 'shift_safety_bulletin'"
            ).fetchone()
            seed_msg = (
                existing_b[0]
                if (existing_b and existing_b[0])
                else default_bulletin
            )
            seed_ts = existing_b[1] if (existing_b and existing_b[1]) else None
            if seed_ts:
                cursor.execute('''
                    INSERT INTO safety_bulletins (title, message, severity, is_pinned, is_active, expires_at, created_at, updated_at)
                    VALUES ('Shift Bulletin', ?, 'INFO', 1, 1, '', ?, ?)
                ''', (seed_msg, seed_ts, seed_ts))
            else:
                cursor.execute('''
                    INSERT INTO safety_bulletins (title, message, severity, is_pinned, is_active, expires_at, created_at, updated_at)
                    VALUES ('Shift Bulletin', ?, 'INFO', 1, 1, '', datetime('now', 'localtime'), datetime('now', 'localtime'))
                ''', (seed_msg,))

        # Seed safety_tailgate_topics with default 68BL topics if table is empty
        t_cnt = cursor.execute("SELECT COUNT(*) FROM safety_tailgate_topics").fetchone()[0]
        if t_cnt == 0:
            default_topics = [
                (
                    '4-Gas / H2S & VOC Personal Monitor Bump Check Before Entering STU & Unloading Bays',
                    'Verify calibration and perform a morning bump test on all personal multi-gas monitors prior to opening bulk tankers, sampling roll-off boxes, or working in the STU stabilization bays. Report any low-alarm readings immediately to the Shift Supervisor.',
                    'STU / Gas',
                    1,
                ),
                (
                    'Cal/OSHA Heat Illness Prevention — Water, Rest & Shade Protocol',
                    'In Buttonwillow high-heat conditions (>=80°F shade trigger / >=95°F high-heat trigger), drink water frequently (at least 1 quart per hour), utilize recovery shade areas, and maintain buddy-system checks.',
                    'Heat Safety',
                    2,
                ),
                (
                    'Cell 35 & STU High-Wind Dust / Vapor Control (>=20 mph)',
                    'Check wind direction before dumping dusty bulk loads or opening Stab 11 / Stab 14 special handling drums. Always position upwind during sampling and coordinate water-truck suppression.',
                    'Wind / Dust',
                    3,
                ),
                (
                    'Scale House & Receiving Pad Traffic — 3-Point Contact & Spotter Rules',
                    'Maintain 3 points of contact on sampling racks and roll-off ladders. High-visibility vests, hard hats, and side-shield safety glasses are required in all active truck lanes.',
                    'Traffic / Pad',
                    4,
                ),
                (
                    'Special Handling Drums (Stab 11 & Stab 14) PPE & Bonding/Grounding Verification',
                    'Ensure chemical-resistant aprons and face shields are worn when sampling or opening Stab 11 / Stab 14 drums. Confirm bonding wires and ground clamps are secure before liquid transfers.',
                    'Drum / PPE',
                    5,
                ),
                (
                    'Laboratory Acid/Base Fume Hood Sash Height & Eyewash Weekly Verification',
                    'Keep fume hood sashes at or below certified arrows during composite preparation. Ensure emergency eye wash stations and safety showers have clean paths and current inspection tags.',
                    'Lab Safety',
                    6,
                ),
            ]
            for title, body, category, sort_order in default_topics:
                cursor.execute('''
                    INSERT INTO safety_tailgate_topics (
                        title, body, category, is_active, is_featured, sort_order, created_at, updated_at
                    ) VALUES (?, ?, ?, 1, 0, ?, datetime('now', 'localtime'), datetime('now', 'localtime'))
                ''', (title, body, category, sort_order))

        # Seed default Pad Conditions, Safety PPE Chips, and EOD Digest settings in app_settings
        import json as _json
        import os as _os
        default_pad_cfg = _json.dumps({
            'mode': 'AUTO',
            'overall_status': 'NORMAL',
            'advisory_note': '',
            'expires_at': '',
            'zones': {
                'receiving_pad': {'label': 'Receiving / Scale Pad', 'status': 'OPEN', 'note': ''},
                'unit35_landfill': {'label': 'Unit 35 Landfill', 'status': 'OPEN', 'note': ''},
                'stu_pad': {'label': 'STU Pad', 'status': 'OPEN', 'note': ''},
                'unit31_ponds': {'label': 'Unit 31 Ponds', 'status': 'OPEN', 'note': ''},
            },
            'updated_at': '',
        })
        default_ppe_chips = _json.dumps([
            'PPE: Hard Hat • Glasses • Steel Toes',
            'Multi-Gas Bump Tested',
            'Hydration Station Ready',
        ])
        default_digest_recip = _os.environ.get(
            'DEFAULT_ALERT_RECIPIENT',
            'pereira.taylor@cleanharbors.com, pruett.jacob@cleanharbors.com',
        )
        for s_key, s_val in (
            ('pad_conditions_config', default_pad_cfg),
            ('safety_ppe_chips', default_ppe_chips),
            ('eod_digest_recipients', default_digest_recip),
            ('eod_digest_enabled', '1'),
        ):
            cursor.execute('''
                INSERT OR IGNORE INTO app_settings (key, value, updated_at)
                VALUES (?, ?, datetime('now', 'localtime'))
            ''', (s_key, s_val))

        cursor.execute("CREATE INDEX IF NOT EXISTS idx_safety_bulletins_active ON safety_bulletins (is_active, is_pinned, id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_safety_topics_active ON safety_tailgate_topics (is_active, is_featured, sort_order)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_admin_audit_created ON admin_audit_log (id DESC)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_admin_audit_module ON admin_audit_log (module, id DESC)")

        # High-value operational & compliance query indexes
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_truck_logs_manifest_upper ON truck_logs (TRIM(UPPER(manifest_number)))")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_truck_logs_status_date ON truck_logs (test_status, date_received)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_drum_inv_manifest_date ON drum_inventory (manifest, import_date, status)")
        if cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='drum_lab_queue'").fetchone():
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_drum_queue_status_drum ON drum_lab_queue (status, drum_id, manifest)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_cp1_stamps_manifest ON cp1_lab_stamps (manifest_number)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_audit_log_drum_id ON audit_log (drum_id)")
        if cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='tonnage_cell_overrides'").fetchone():
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_tonnage_overrides_date ON tonnage_cell_overrides (date_str)")

        # 19. COMPLIANCE PORTAL: DTSC GENERAL INSPECTION READINESS CHECKLIST & DOCUMENT VAULT (21 non-PII items)
        from dtsc_inspection_services import ensure_dtsc_schema_and_seed
        ensure_dtsc_schema_and_seed(conn, commit=False)

        # 20. SUBPART CC WATCHLIST HYGIENE: Reset stale non-VOC (<=50 ppmw) and CNIA/D80L visual-only counters
        cursor.execute('''
            UPDATE compliance_tracker
            SET drums_since_last_test = 0
            WHERE COALESCE(drums_since_last_test, 0) > 0
              AND (
                  UPPER(COALESCE(profile, '')) LIKE '%CNIA%'
                  OR UPPER(COALESCE(profile, '')) LIKE '%D80L%'
                  OR EXISTS (
                      SELECT 1 FROM profiles p
                      WHERE TRIM(UPPER(p.profile_number)) = TRIM(UPPER(compliance_tracker.profile))
                        AND (
                            UPPER(TRIM(COALESCE(p.win_code, ''))) IN ('CNIA', 'D80L')
                            OR (p.voc_percentage IS NOT NULL AND p.voc_percentage <= 50.0)
                        )
                  )
              )
        ''')

        # 21. DRUM RECEIVING REPORTS & OFFICIAL BUTTONWILLOW DRUM WVI (BLWVI) MANAGEMENT
        for col, col_def in [
            ('drum_wvi_text', 'TEXT'),
            ('drum_wvi_template_key', 'TEXT'),
            ('drum_wvi_winweb_synced', 'INTEGER DEFAULT 0'),
            ('drum_wvi_synced_at', 'TEXT'),
            ('drum_wvi_special_flags', 'TEXT'),
        ]:
            if not column_exists(cursor, 'profiles', col):
                cursor.execute(f"ALTER TABLE profiles ADD COLUMN {col} {col_def}")

        for col, col_def in [
            ('manifest_line', 'TEXT'),
            ('container_size', 'TEXT'),
            ('display_profile', 'TEXT'),
            ('raw_profile', 'TEXT'),
            ('is_inter', 'INTEGER DEFAULT 0'),
            ('label_weight', 'REAL DEFAULT 0.0'),
            ('label_meta_json', "TEXT DEFAULT ''"),
        ]:
            if not column_exists(cursor, 'drum_inventory', col):
                cursor.execute(f"ALTER TABLE drum_inventory ADD COLUMN {col} {col_def}")

        cursor.execute("CREATE INDEX IF NOT EXISTS idx_profiles_drum_wvi_sync ON profiles (shipping_container_type, drum_wvi_winweb_synced)")

        # 22. PERSISTENT DRUM RECEIPT HISTORY (retains VPI weights & original arrival dates across refreshes & disposal)
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS drum_receipt_history (
                track_no TEXT PRIMARY KEY,
                inb_prof TEXT,
                raw_profile TEXT,
                display_profile TEXT,
                manifest TEXT,
                manifest_line TEXT,
                job_id TEXT,
                weight_lbs REAL DEFAULT 0.0,
                label_weight REAL DEFAULT 0.0,
                label_meta_json TEXT DEFAULT '',
                received_date TEXT,
                last_vpi_date TEXT,
                process_type TEXT,
                ph REAL DEFAULT 0.0,
                voc_ppm REAL DEFAULT 0.0,
                status TEXT,
                container_size TEXT,
                is_inter INTEGER DEFAULT 0,
                weight_source TEXT DEFAULT '',
                processed_manually INTEGER DEFAULT 0,
                updated_at TEXT
            )
        ''')
        for col, col_def in [
            ('weight_source', "TEXT DEFAULT ''"),
            ('processed_manually', 'INTEGER DEFAULT 0'),
            ('label_weight', 'REAL DEFAULT 0.0'),
            ('label_meta_json', "TEXT DEFAULT ''"),
        ]:
            if not column_exists(cursor, 'drum_receipt_history', col):
                cursor.execute(f"ALTER TABLE drum_receipt_history ADD COLUMN {col} {col_def}")

        cursor.execute("""
            UPDATE drum_receipt_history
            SET weight_source = 'VPI'
            WHERE COALESCE(weight_lbs, 0) > 0 AND COALESCE(weight_source, '') = ''
        """)

        cursor.execute("CREATE INDEX IF NOT EXISTS idx_drum_receipt_hist_prof ON drum_receipt_history (TRIM(UPPER(inb_prof)))")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_drum_receipt_hist_job_man ON drum_receipt_history (job_id, manifest)")

        # Idempotently backfill from disposed drum logs first, then live drum_inventory
        from stu_services import resolve_drum_received_date, upsert_drum_receipt_history
        backfill_rows = []
        if cursor.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='vpi_disposal_log'").fetchone():
            for vr in cursor.execute('''
                SELECT track_no, inb_prof, manifest, job_id, process_type, item_category, weight_lbs, voc_ppm, processed_date
                FROM vpi_disposal_log
                WHERE COALESCE(item_category, 'DRUM') = 'DRUM'
                  AND track_no IS NOT NULL AND TRIM(track_no) != ''
            ''').fetchall():
                rec_dt = resolve_drum_received_date(None, vr[3], vr[8])
                wt_disp = float(vr[6] or 0.0)
                backfill_rows.append({
                    'track_no': vr[0],
                    'inb_prof': vr[1],
                    'manifest': vr[2],
                    'job_id': vr[3],
                    'process_type': vr[4],
                    'item_category': vr[5],
                    'weight_lbs': wt_disp,
                    'weight_source': 'VPI' if wt_disp > 0 else 'PROCESSED_NO_WT',
                    'voc_ppm': vr[7],
                    'received_date': rec_dt,
                    'last_vpi_date': vr[8],
                    'status': 'DISPOSED',
                })

        if cursor.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='drum_inventory'").fetchone():
            for dr in cursor.execute('''
                SELECT track_no, inb_prof, raw_profile, display_profile, manifest, manifest_line,
                       job_id, weight, import_date, last_scan_date, process_type, ph, voc_ppm,
                       status, container_size, is_inter, COALESCE(label_weight, 0.0),
                       COALESCE(label_meta_json, '')
                FROM drum_inventory
                WHERE UPPER(COALESCE(process_type, '')) NOT LIKE '%PUT%'
                  AND track_no IS NOT NULL AND TRIM(track_no) != ''
            ''').fetchall():
                rec_dt = resolve_drum_received_date(dr[9], dr[6], dr[8])
                wt_inv = float(dr[7] or 0.0)
                backfill_rows.append({
                    'track_no': dr[0],
                    'inb_prof': dr[1],
                    'raw_profile': dr[2],
                    'display_profile': dr[3],
                    'manifest': dr[4],
                    'manifest_line': dr[5],
                    'job_id': dr[6],
                    'weight_lbs': wt_inv,
                    'label_weight': float(dr[16] or 0.0),
                    'label_meta_json': str(dr[17] or ''),
                    'weight_source': 'VPI' if wt_inv > 0 else '',
                    'received_date': rec_dt,
                    'last_vpi_date': dr[8],
                    'process_type': dr[10],
                    'ph': dr[11],
                    'voc_ppm': dr[12],
                    'status': dr[13],
                    'container_size': dr[14],
                    'is_inter': dr[15],
                })

        if backfill_rows:
            upsert_drum_receipt_history(conn, backfill_rows)

        # 23. HIGH-TRAFFIC DRUM, BUDGET MATRIX & SCALEHOUSE PARTIAL INDEXES
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_drum_inv_upper_track ON drum_inventory (TRIM(UPPER(track_no)))")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_drum_inv_job_pt ON drum_inventory (job_id, process_type)")
        if cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='drum_lab_queue'").fetchone():
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_drum_queue_job_status ON drum_lab_queue (job_id, status)")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_drum_queue_upper_drum ON drum_lab_queue (TRIM(UPPER(drum_id)))")
        if cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='cp1_lab_stamps'").fetchone():
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_cp1_stamps_job ON cp1_lab_stamps (job_id)")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_cp1_stamps_upper_drum ON cp1_lab_stamps (TRIM(UPPER(drum_id)))")
        if cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='tonnage_budget_profiles'").fetchone():
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_tbp_upper_prof ON tonnage_budget_profiles (TRIM(UPPER(profile_number)))")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_truck_logs_open_yard ON truck_logs (id DESC) WHERE exit_weight IS NULL")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_daily_schedule_series ON daily_schedule (series_id) WHERE series_id IS NOT NULL")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_truck_logs_upper_truck_id ON truck_logs (TRIM(UPPER(truck_id)))")
        if cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='vpi_disposal_log'").fetchone():
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_vpi_disp_manifest_upper ON vpi_disposal_log (TRIM(UPPER(manifest)))")
        if cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='drum_receipt_history'").fetchone():
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_drum_receipt_hist_date ON drum_receipt_history (received_date)")

        # 24. RECENTLY DELETED & UNDO RESTORE BIN FOR SCHEDULE / YELLOW ENTRY
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS deleted_records_bin (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                batch_token TEXT NOT NULL,
                source_table TEXT NOT NULL,
                original_id INTEGER,
                record_date TEXT DEFAULT '',
                profile_number TEXT DEFAULT '',
                summary TEXT NOT NULL,
                row_json TEXT NOT NULL,
                deleted_at TEXT NOT NULL,
                deleted_by_ip TEXT DEFAULT ''
            )
        ''')
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_deleted_bin_table_date ON deleted_records_bin(source_table, deleted_at DESC)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_deleted_bin_token ON deleted_records_bin(batch_token)")

        # 25. WVI CACHE REPAIR FOR POISONED MISSING ROWS & XLSX / SULFIDE RE-PARSE
        if cursor.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='profile_wvi'").fetchone():
            cursor.execute("DELETE FROM profile_wvi WHERE filename IS NULL OR TRIM(filename) = ''")
            cursor.execute('''
                UPDATE profile_wvi
                SET is_synced = 0
                WHERE LOWER(COALESCE(filename, '')) LIKE '%.xlsx'
                   OR sulfides LIKE '%ATIVE%'
                   OR sulfides LIKE '%ITIVE%'
                   OR sulfides IS NULL
                   OR file_mtime IS NULL
            ''')

        # 26. PRE-VPI INVENTORY BRIDGE & MISSED-IN-WIN TRACKING
        if cursor.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='drum_inventory'").fetchone():
            if not column_exists(cursor, 'drum_inventory', 'vpi_confirmed'):
                cursor.execute("ALTER TABLE drum_inventory ADD COLUMN vpi_confirmed INTEGER DEFAULT 0")
                # One-time backfill strictly when column is newly added so future restarts never flip pre-VPI drums
                cursor.execute("""
                    UPDATE drum_inventory
                    SET vpi_confirmed = 1
                    WHERE UPPER(TRIM(COALESCE(process_type, ''))) != 'PENDING SAMPLING'
                """)
            for col, col_def in [
                ('local_coded', 'INTEGER DEFAULT 0'),
                ('win_sync_flag', "TEXT DEFAULT ''"),
            ]:
                if not column_exists(cursor, 'drum_inventory', col):
                    cursor.execute(f"ALTER TABLE drum_inventory ADD COLUMN {col} {col_def}")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_drum_inv_win_sync ON drum_inventory (win_sync_flag)")

        if cursor.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='drum_lab_queue'").fetchone():
            for col, col_def in [
                ('win_sync_flag', "TEXT DEFAULT ''"),
                ('coded_at', "TEXT DEFAULT ''"),
                ('created_at', "TEXT DEFAULT ''"),
            ]:
                if not column_exists(cursor, 'drum_lab_queue', col):
                    cursor.execute(f"ALTER TABLE drum_lab_queue ADD COLUMN {col} {col_def}")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_drum_queue_win_sync ON drum_lab_queue (win_sync_flag)")

        # 27. TRAINING & SOP VIDEO LIBRARY (Read-Only I:\ Media Metadata)
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS training_videos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                rel_path TEXT NOT NULL UNIQUE,
                filename TEXT NOT NULL,
                title TEXT NOT NULL,
                description TEXT DEFAULT '',
                category TEXT DEFAULT 'General',
                tags TEXT DEFAULT '',
                chapters_json TEXT DEFAULT '[]',
                duration_seconds REAL,
                file_size INTEGER DEFAULT 0,
                file_mtime REAL DEFAULT 0,
                mime_type TEXT DEFAULT 'video/mp4',
                has_poster INTEGER DEFAULT 0,
                has_captions INTEGER DEFAULT 0,
                is_pinned INTEGER DEFAULT 0,
                is_hidden INTEGER DEFAULT 0,
                is_available INTEGER DEFAULT 1,
                sort_order INTEGER DEFAULT 0,
                view_count INTEGER DEFAULT 0,
                last_viewed_at TEXT,
                created_at TEXT,
                updated_at TEXT
            )
        ''')
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_training_videos_cat_avail ON training_videos (is_available, is_hidden, category)")

        cursor.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        conn.commit()

