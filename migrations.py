"""Database schema migrations and upgrades for 68BL Workbench."""

from contextlib import closing
from datetime import date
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
        for col, col_def in [
            ('profile_number', 'TEXT'),
            ('cp1_number', 'TEXT'),
            ('voc_analyzer_value', 'REAL'),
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

        conn.commit()

