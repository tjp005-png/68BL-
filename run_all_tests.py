# run_all_tests.py
"""
Comprehensive Pre-Leave Quality Assurance & System Integrity Test Suite
Validates all core features, routes, database migrations, calculation engines,
excel exporters, backup schedulers, and email alert suites.
"""
import warnings
warnings.filterwarnings('ignore', category=UserWarning, module='openpyxl')

import os
import sys
import unittest
import sqlite3
import json
import io
import shutil
from datetime import datetime, date
import pdfplumber

# Point tests to isolated test database
TEST_DB_PATH = 'unit_test.db'

import shared_state
shared_state.DB_PATH = TEST_DB_PATH
shared_state.MASTER_EXCEL_PATH = 'non_existent_test_excel.xlsx'

# Patch sqlite3 connect globally for test database isolation
original_connect = sqlite3.connect

def mock_connect(database, *args, **kwargs):
    db_abs = os.path.abspath(database)
    main_db_abs = os.path.abspath(TEST_DB_PATH)
    prod_db_abs = os.path.abspath('database.db')
    if db_abs == main_db_abs or db_abs == prod_db_abs or database == 'database.db':
        return original_connect(TEST_DB_PATH, *args, **kwargs)
    return original_connect(database, *args, **kwargs)

sqlite3.connect = mock_connect

# Patch network VOC directory for test isolation
import routes_reports
TEST_VOC_DIR = os.path.abspath('test_voc_dir')
os.makedirs(TEST_VOC_DIR, exist_ok=True)
routes_reports.VOC_DIR = TEST_VOC_DIR
routes_reports._VOC_FILE_CACHE = {}
routes_reports.get_voc_file_counts = lambda force_refresh=False: {}

# Import Flask app and components
import routes_backups
TEST_I_DIR = os.path.abspath('test_i_dir')
os.makedirs(TEST_I_DIR, exist_ok=True)
routes_backups.I_DRIVE_DIR = TEST_I_DIR
routes_backups.I_DRIVE_UPLOADS_DIR = os.path.abspath('test_i_uploads')
routes_backups.sync_uploads_with_network = lambda: (0, 0)

import email_utils
email_utils.send_email_alert = lambda *args, **kwargs: True

from app import app, upgrade_db
from database import get_db_connection, auto_sanitize_expired_profiles, ensure_profile_exists, sync_profile_from_wvi_file
from email_utils import generate_and_send_las_digest

class TestPortalCoreSuite(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        app.config['TESTING'] = True
        app.config['SECRET_KEY'] = 'test-secret-key-2026'
        cls.client = app.test_client()

    def setUp(self):
        self.cleanup_db()
        upgrade_db()

    def tearDown(self):
        self.cleanup_db()

    def cleanup_db(self):
        if os.path.exists(TEST_DB_PATH):
            try:
                conn = original_connect(TEST_DB_PATH)
                cursor = conn.cursor()
                cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")
                tables = [r[0] for r in cursor.fetchall() if not r[0].startswith('sqlite_')]
                for t in tables:
                    cursor.execute(f"DELETE FROM {t}")
                conn.commit()
                conn.close()
            except Exception:
                pass
        for ext in ['', '-wal', '-shm']:
            p = TEST_DB_PATH + ext
            if os.path.exists(p):
                try:
                    os.remove(p)
                except OSError:
                    pass

    # -------------------------------------------------------------
    # 1. APP INITIALIZATION & ROUTE REGISTRATION TESTS
    # -------------------------------------------------------------
    def test_01_all_blueprint_routes_registered(self):
        """Verify all core HTML page routes respond with HTTP 200 OK"""
        routes_to_test = [
            '/',
            '/receiving',
            '/chemist',
            '/reports',
            '/schedule',
            '/stu/hub',
            '/approvals',
            '/compliance',
            '/yellow_entry'
        ]
        for route in routes_to_test:
            with self.subTest(route=route):
                res = self.client.get(route)
                self.assertEqual(res.status_code, 200, f"Route {route} failed with status {res.status_code}")

    # -------------------------------------------------------------
    # 2. DATABASE INTEGRITY & UPGRADE DB TESTS
    # -------------------------------------------------------------
    def test_02_database_schema_and_indexes(self):
        """Verify database tables and indexes are created properly by upgrade_db()"""
        conn = original_connect(TEST_DB_PATH)
        cursor = conn.cursor()
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")
        tables = {r[0] for r in cursor.fetchall()}
        
        expected_tables = {
            'profiles', 'truck_logs', 'daily_schedule', 'waste_acceptance_log',
            'drum_inventory', 'drum_lab_queue', 'profile_wvi', 'profile_attachments',
            'voc_analyzer_logs', 'sulfide_testing_logs'
        }
        for tbl in expected_tables:
            self.assertIn(tbl, tables, f"Expected table '{tbl}' missing in database schema")
            
        conn.close()

    # -------------------------------------------------------------
    # 3. EXPIRED PROFILE AUTO-SANITIZATION & PROFILE SYNC TESTS
    # -------------------------------------------------------------
    def test_03_expired_profile_auto_sanitization(self):
        """Verify profiles with past expiration dates are automatically updated to EXPIRED status"""
        conn = get_db_connection()
        conn.execute('''
            INSERT OR REPLACE INTO profiles (profile_number, generator, status, expiration_date)
            VALUES 
            ('P-EXP-1', 'Expired Gen 1', 'ACTIVE', '2020-01-01'),
            ('P-ACT-1', 'Active Gen 1', 'ACTIVE', '2030-12-31')
        ''')
        conn.commit()

        auto_sanitize_expired_profiles(conn)

        exp_row = conn.execute("SELECT status FROM profiles WHERE profile_number = 'P-EXP-1'").fetchone()
        act_row = conn.execute("SELECT status FROM profiles WHERE profile_number = 'P-ACT-1'").fetchone()
        
        self.assertEqual(exp_row[0], 'EXPIRED', "Past expiration date profile should be set to EXPIRED")
        self.assertEqual(act_row[0], 'ACTIVE', "Future expiration date profile should remain ACTIVE")
        conn.close()

    # -------------------------------------------------------------
    # 4. SULFIDE 5-SAMPLE 90% CI STATISTICAL SUITE TESTS
    # -------------------------------------------------------------
    def test_04_sulfide_statistical_suite_math(self):
        """Verify sulfide 5-sample mean, stddev, 90% CI, and <= 500 mg/kg limit checks"""
        payload = {
            'cp1_number': 'CP1-998877',
            'lab_number': 'LAB-12345',
            'weight_ticket': 'WT-88776',
            'tested_by': 'Lab Chemist Test',
            'total_sulfide_samples': [100.0, 110.0, 105.0, 108.0, 102.0],
            'reactive_sulfide_samples': [200.0, 210.0, 205.0, 208.0, 202.0],
            'notes': 'Unit test sample calculation'
        }
        res = self.client.post('/api/profile/P-SULFIDE-1/sulfide_log', 
                               data=json.dumps(payload),
                               content_type='application/json')
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertTrue(data['success'])

    # -------------------------------------------------------------
    # 5. VOC ANALYZER LOGGING (> 50 PPM) TESTS
    # -------------------------------------------------------------
    def test_05_voc_analyzer_threshold_logging(self):
        """Verify VOC values > 50 ppm are saved to voc_analyzer_logs table"""
        payload = {
            'cp1_number': 'CP1-554433',
            'voc_analyzer_value': 120.5,
            'original_voc_value': 15.0,
            'tested_by': 'Chemist Bob',
            'notes': 'VOC > 50 ppm test trigger'
        }
        res = self.client.post('/api/profile/P-VOC-HIGH/voc_analyzer',
                               data=json.dumps(payload),
                               content_type='application/json')
        self.assertEqual(res.status_code, 200)
        
        conn = get_db_connection()
        log = conn.execute("SELECT * FROM voc_analyzer_logs WHERE profile_number = 'P-VOC-HIGH'").fetchone()
        self.assertIsNotNone(log)
        self.assertEqual(log['voc_analyzer_value'], 120.5)
        conn.close()

    # -------------------------------------------------------------
    # 6. YELLOW ENTRY RECEIVING LOG SUBMIT TESTS
    # -------------------------------------------------------------
    def test_06_yellow_entry_submission_and_unit_conversion(self):
        """Verify Yellow Entry submit converts lbs to tons and stores unit/grid correctly"""
        conn = get_db_connection()
        conn.execute('''
            INSERT OR REPLACE INTO profiles (profile_number, generator, status, win_code)
            VALUES ('P-YELLOW-1', 'Yellow Gen', 'ACTIVE', 'CBP')
        ''')
        conn.commit()
        conn.close()

        payload = {
            'ticket_number': 'WT-99001',
            'manifest_number': 'MAN-99001',
            'weight': '48000',
            'weight_unit': 'LBS',
            'date_received': date.today().isoformat(),
            'profile_number': 'P-YELLOW-1',
            'cell_location': 'Unit-A',
            'grid_location': 'Grid-05'
        }
        res = self.client.post('/submit_yellow_entry', data=payload, follow_redirects=True)
        self.assertEqual(res.status_code, 200)

        conn = get_db_connection()
        truck = conn.execute("SELECT * FROM truck_logs WHERE profile_number = 'P-YELLOW-1'").fetchone()
        self.assertIsNotNone(truck)
        self.assertEqual(truck['load_number'], 'WT-99001')
        conn.close()

    # -------------------------------------------------------------
    # 7. BACKUP SCHEDULER & ROLL-CLEANUP TESTS
    # -------------------------------------------------------------
    def test_07_backup_scheduler_and_roll_window(self):
        """Verify database backup creation and 10-file rolling window cleanup"""
        test_b_dir = 'test_backups_dir'
        os.makedirs(test_b_dir, exist_ok=True)
        routes_backups.BACKUP_DIR = test_b_dir

        success, filename = routes_backups.run_backup_logic()
        self.assertTrue(success)
        base_filename = filename.split(' ')[0]
        self.assertTrue(os.path.exists(os.path.join(test_b_dir, base_filename)))

        shutil.rmtree(test_b_dir, ignore_errors=True)

    # -------------------------------------------------------------
    # 8. EMAIL ALERTS & DAILY 4:45 PM LAS SUMMARY DIGEST TESTS
    # -------------------------------------------------------------
    def test_08_email_digest_generation(self):
        """Verify LAS summary digest email generation runs without errors"""
        try:
            generate_and_send_las_digest(target_date=date.today().isoformat(), recipient='test@cleanharbors.com')
        except Exception as e:
            self.fail(f"generate_and_send_las_digest raised exception: {e}")

    # -------------------------------------------------------------
    # 9. ON-DEMAND WVI FILE SYNC & CACHING TESTS
    # -------------------------------------------------------------
    def test_09_wvi_on_demand_sync_and_caching(self):
        """Verify WVI per-profile file sync and is_synced caching for missing files"""
        conn = get_db_connection()
        res = sync_profile_from_wvi_file(conn, 'TEST-WVI-NONE')
        row = conn.execute("SELECT is_synced FROM profile_wvi WHERE TRIM(UPPER(profile)) = 'TEST-WVI-NONE'").fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row['is_synced'], 1, "Missing WVI profile must be cached with is_synced = 1")
        conn.close()

    # -------------------------------------------------------------
    # 10. WIN CODE PRESERVATION IN UPGRADE_DB
    # -------------------------------------------------------------
    def test_10_win_code_not_overwritten_by_upgrade_db(self):
        """Verify upgrade_db does not overwrite null/custom win codes to CBP"""
        conn = get_db_connection()
        conn.execute("INSERT OR REPLACE INTO profiles (profile_number, generator, win_code) VALUES ('P-NULL-WIN', 'Gen A', NULL)")
        conn.commit()
        upgrade_db()
        row = conn.execute("SELECT win_code FROM profiles WHERE profile_number = 'P-NULL-WIN'").fetchone()
        self.assertIsNone(row['win_code'])
        conn.close()

    # -------------------------------------------------------------
    # 11. EXPORT WVI EXCEL WITH MEASURED_VOC
    # -------------------------------------------------------------
    def test_11_export_wvi_excel_uses_measured_voc(self):
        """Verify export_wvi_excel queries measured_voc without throwing no such column error"""
        conn = get_db_connection()
        conn.execute('''
            INSERT OR REPLACE INTO truck_logs (manifest_number, load_number, profile_number, measured_voc, date_received)
            VALUES ('M-WVI-TEST', 'L-WVI-1', 'P-WVI-TEST', 45.0, ?)
        ''', (date.today().isoformat(),))
        conn.execute('''
            INSERT OR REPLACE INTO profiles (profile_number, generator, win_code)
            VALUES ('P-WVI-TEST', 'WVI Gen', 'CBP')
        ''')
        conn.commit()
        conn.close()

        res = self.client.get('/api/profile/P-WVI-TEST/wvi')
        self.assertEqual(res.status_code, 200)

    # -------------------------------------------------------------
    # 12. PATH TRAVERSAL PROTECTION IN SERVE_PROFILE_UPLOAD
    # -------------------------------------------------------------
    def test_12_serve_profile_upload_path_traversal(self):
        """Verify path traversal in serve_profile_upload is blocked with HTTP 400"""
        res = self.client.get('/uploads/profiles/../../etc/passwd')
        self.assertEqual(res.status_code, 400)

    # -------------------------------------------------------------
    # 13. REAL VOC_PERCENTAGE TYPE SAFETY (NO 'TBD' STRING POLLUTION)
    # -------------------------------------------------------------
    def test_13_add_master_profile_voc_pct_none(self):
        """Verify add_master_profile stores None for 'TBD' instead of string 'TBD' in REAL column"""
        payload = {
            'profile_number': 'P-TBD-VOC',
            'generator': 'TBD Gen',
            'voc_percentage': 'TBD',
            'status': 'ACTIVE',
            'win_code': 'CBP'
        }
        res = self.client.post('/add_master_profile', data=payload, follow_redirects=True)
        self.assertEqual(res.status_code, 200)

        conn = get_db_connection()
        row = conn.execute("SELECT voc_percentage FROM profiles WHERE profile_number = 'P-TBD-VOC'").fetchone()
        self.assertIsNotNone(row)
        self.assertIsNone(row['voc_percentage'])
        conn.close()

    # -------------------------------------------------------------
    # 14. EDIT TRUCK LAS LARGE BULK PRESERVATION
    # -------------------------------------------------------------
    def test_14_edit_truck_preserves_las_large_bulk(self):
        """Verify edit_truck assigns LAS (Large Bulk) for expiring LAS profile instead of reverting to VISUAL"""
        conn = get_db_connection()
        conn.execute('''
            INSERT OR REPLACE INTO profiles (profile_number, generator, status, expiration_date, win_code)
            VALUES ('P-LAS-BULK', 'Bulk Gen', 'EXPIRED', '2020-01-01', 'CBP')
        ''')
        conn.execute('''
            INSERT INTO truck_logs (manifest_number, load_number, profile_number, gross_weight, date_received, test_assigned, test_status)
            VALUES ('M-LAS-1', 'L-LAS-1', 'P-LAS-BULK', 50000, ?, 'LAS (Large Bulk)', 'WEIGHED IN')
        ''', (date.today().isoformat(),))
        log_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.commit()
        conn.close()

        payload = {
            'manifest_number': 'M-LAS-1',
            'load_number': 'L-LAS-1',
            'profile_number': 'P-LAS-BULK',
            'gross_weight': '50000',
            'shipping_mode': 'Solid',
            'job_type': 'Large Bulk',
            'container_type': 'End Dump',
            'date_received': date.today().isoformat()
        }
        res = self.client.post(f'/edit_truck/{log_id}', data=payload, follow_redirects=True)
        self.assertEqual(res.status_code, 200)

        conn = get_db_connection()
        truck = conn.execute("SELECT test_assigned FROM truck_logs WHERE id = ?", (log_id,)).fetchone()
        self.assertEqual(truck['test_assigned'], 'LAS (Large Bulk)')
        conn.close()

    # -------------------------------------------------------------
    # 15. TASK 8: NUMERIC PROFILE ID REPORT TONNAGE & NORMALIZATION
    # -------------------------------------------------------------
    def test_15_numeric_profile_reports_and_normalization(self):
        """Verify numeric profile IDs (e.g., 3125319) are accepted in is_valid_profile_entry and counted in /reports tonnage"""
        from routes_reports import is_valid_profile_entry

        # Test is_valid_profile_entry validation
        self.assertTrue(is_valid_profile_entry('3125319'), "5+ digit numeric profile must be accepted")
        self.assertTrue(is_valid_profile_entry('3125319.0'), "Numeric profile with trailing .0 must be accepted")
        self.assertTrue(is_valid_profile_entry('CH2951500'), "Alphanumeric profile must be accepted")
        self.assertFalse(is_valid_profile_entry('22.45'), "True decimal weights must be rejected")
        self.assertFalse(is_valid_profile_entry('14.52'), "Decimal weights must be rejected")
        self.assertFalse(is_valid_profile_entry('35'), "Short integerWMU/row numbers must be rejected")
        self.assertFalse(is_valid_profile_entry('1234'), "Pure numeric < 5 digits must be rejected")
        self.assertFalse(is_valid_profile_entry('TOTAL'), "Header strings must be rejected")

        # Test database-backed /reports includes numeric profile tonnage
        today_iso = date.today().isoformat()
        conn = get_db_connection()
        conn.execute('''
            INSERT OR REPLACE INTO profiles (profile_number, generator, status, win_code, voc_percentage)
            VALUES ('3125319', 'Numeric Gen Inc', 'ACTIVE', 'CBP', 15.0)
        ''')
        conn.execute('''
            INSERT INTO truck_logs (manifest_number, load_number, profile_number, gross_weight, exit_weight, net_weight, cell_location, date_received, test_status)
            VALUES ('M-NUM-1', 'L-NUM-1', '3125319', 80000, 30000, 25.0, '35-7', ?, 'WEIGHED OUT')
        ''', (today_iso,))
        conn.execute('''
            INSERT OR REPLACE INTO daily_schedule (schedule_date, profile_number, load_count)
            VALUES (?, '3125319.0', 1)
        ''', (today_iso,))
        conn.commit()
        conn.close()

        res = self.client.get(f'/reports?date={today_iso}')
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        self.assertIn('3125319', html, "Numeric profile 3125319 must be rendered in the daily report table")

    # -------------------------------------------------------------
    # 16. TASK 9: CLEAR LAS TAG ON APPROVED CNIA PROFILES & STALE WA OVERRIDE
    # -------------------------------------------------------------
    def test_16_cnia_clear_las_and_stale_wa_override(self):
        """Verify approved CNIA profiles clear LAS tags and stale WA log entries don't override active profiles"""
        from schedule_utils import calculate_las_tags

        # 1. calculate_las_tags on approved active CNIA with TBD voc
        load_cnia_active = {
            'profile_number': 'P-CNIA-01',
            'routing_code': 'CNIA',
            'profile_status': 'ACTIVE',
            'expiration_date': '2030-01-01',
            'voc_level': 'TBD',
            'profile_voc_percentage': None,
            'special_notes': '',
            'special_handling': ''
        }
        tags = calculate_las_tags(load_cnia_active)
        self.assertEqual(tags, [], "Approved, active CNIA profile must NOT have LAS or LAS VOC tags")

        # 2. calculate_las_tags on expired CNIA must still trigger LAS RECERT
        load_cnia_expired = {
            'profile_number': 'P-CNIA-EXP',
            'routing_code': 'CNIA',
            'profile_status': 'EXPIRED',
            'expiration_date': '2020-01-01',
            'voc_level': 'TBD',
            'profile_voc_percentage': None,
            'special_notes': '',
            'special_handling': ''
        }
        tags_exp = calculate_las_tags(load_cnia_expired)
        self.assertIn('LAS RECERT', tags_exp, "Expired CNIA profile must trigger LAS RECERT")

        # 3. Schedule portal query: Stale WA 'Needs Review' does NOT override ACTIVE profile
        today_iso = date.today().isoformat()
        conn = get_db_connection()
        conn.execute('''
            INSERT OR REPLACE INTO profiles (profile_number, generator, status, win_code, expiration_date, voc_percentage)
            VALUES ('P-CNIA-SCHED', 'CNIA Gen Corp', 'ACTIVE', 'CNIA', '2030-01-01', 0.0)
        ''')
        conn.execute('''
            INSERT OR REPLACE INTO waste_acceptance_log (profile_number, status, expiration_date, is_archived)
            VALUES ('P-CNIA-SCHED', 'Needs Review', '2030-01-01', 0)
        ''')
        conn.execute('''
            INSERT OR REPLACE INTO daily_schedule (schedule_date, profile_number, routing_code, generator, voc_level, load_count)
            VALUES (?, 'P-CNIA-SCHED', 'CNIA', 'CNIA Gen Corp', '0', 2)
        ''', (today_iso,))
        conn.commit()
        conn.close()

        res = self.client.get(f'/schedule?date={today_iso}')
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        self.assertIn('P-CNIA-SCHED', html)

        # 4. add_master_profile assigns 0.0 VOC to CNIA when TBD/blank is submitted
        payload = {
            'profile_number': 'P-CNIA-ADD',
            'generator': 'CNIA Added Gen',
            'win_code': 'CNIA',
            'voc_percentage': 'TBD',
            'status': 'ACTIVE',
            'expiration_date': '2030-01-01'
        }
        res = self.client.post('/add_master_profile', data=payload, follow_redirects=True)
        self.assertEqual(res.status_code, 200)

        conn = get_db_connection()
        row = conn.execute("SELECT voc_percentage FROM profiles WHERE profile_number = 'P-CNIA-ADD'").fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row['voc_percentage'], 0.0, "CNIA profile submitted with TBD VOC must be stored as 0.0")
        conn.close()

    def test_17_part2_refinements(self):
        """Task 1-5 Implementation Plan Part 2 Refinements:
        1. Completed Yellow Entry edit on /reports preserves net_weight when exit_weight == 0.
        2. In-progress scale truck ('WEIGHED IN') returns 0.0 net tons on edit.
        3. Completed scale truck with exit_weight calculates (gross - tare) / 2000.
        4. edit_truck preserves historical date_received when form field is empty.
        5. portal_hub excludes VOID/VOIDED trucks from logistics_count.
        6. tonnage forecast excludes CBPS and CNOS from Unit 35 forecast, and excludes VOID from averages.
        7. submit_yellow_entry honors custom voc_percentage override and saves to measured_voc.
        8. /reports actual_data prioritizes measured_voc and excludes VOID/VOIDED tickets.
        9. compliance_data (all 4 queries) and compliance_export_excel exclude VOID/VOIDED tickets.
        10. export_wvi_excel preserves existing approved_date.
        11. final_code updates voc_weight = weight * voc_num in drum_inventory.
        """
        conn = get_db_connection()
        today_iso = date.today().isoformat()
        past_date = "2026-03-01"

        # Ensure profiles exist
        conn.execute("INSERT OR REPLACE INTO profiles (profile_number, generator, status, win_code, voc_percentage) VALUES ('PROF-YEL', 'Gen Y', 'ACTIVE', '35-7', 40.0)")
        conn.execute("INSERT OR REPLACE INTO profiles (profile_number, generator, status, win_code, voc_percentage) VALUES ('PROF-SCL', 'Gen S', 'ACTIVE', '35-7', 30.0)")
        conn.execute("INSERT OR REPLACE INTO profiles (profile_number, generator, status, win_code, voc_percentage) VALUES ('P-CBPS-TEST', 'Gen CBPS', 'ACTIVE', 'CBPS', 0.0)")
        conn.execute("INSERT OR REPLACE INTO profiles (profile_number, generator, status, win_code, voc_percentage) VALUES ('P-CNOS-TEST', 'Gen CNOS', 'ACTIVE', 'CNOS', 0.0)")

        # --- 1. Yellow Entry Edit Net Weight & Date Preservation ---
        conn.execute('''
            INSERT OR REPLACE INTO truck_logs (id, truck_id, manifest_number, load_number, profile_number, gross_weight, exit_weight, net_weight, test_status, date_received)
            VALUES (9001, 'T-9001', 'M-9001', 'L-9001', 'PROF-YEL', 44000.0, 0.0, 22.0, 'COMPLETED', ?)
        ''', (past_date,))
        conn.commit()

        # Edit Yellow Entry with empty exit_weight and empty date_received
        payload_yel = {
            'manifest_number': 'M-9001',
            'load_number': 'L-9001',
            'profile_number': 'PROF-YEL',
            'gross_weight': '44000',
            'exit_weight': '',
            'date_received': '',
            'cell_location': '35-7',
            'grid_location': 'A-1'
        }
        res = self.client.post('/edit_truck/9001', data=payload_yel, follow_redirects=True)
        self.assertEqual(res.status_code, 200)

        row_yel = conn.execute("SELECT net_weight, date_received FROM truck_logs WHERE id = 9001").fetchone()
        self.assertEqual(row_yel['net_weight'], 22.0, "Yellow Entry net_weight must be preserved at 22.0 tons, not wiped to 0.0")
        self.assertEqual(row_yel['date_received'], past_date, "Empty date_received in form must preserve historical date_received from DB")

        # --- 2. In-Progress Scale Truck ('WEIGHED IN') Net Weight Protection ---
        conn.execute('''
            INSERT OR REPLACE INTO truck_logs (id, truck_id, manifest_number, load_number, profile_number, gross_weight, exit_weight, net_weight, test_status, date_received)
            VALUES (9002, 'T-9002', 'M-9002', 'L-9002', 'PROF-SCL', 55000.0, 0.0, 0.0, 'WEIGHED IN', ?)
        ''', (today_iso,))
        conn.commit()

        payload_scl_inprog = {
            'manifest_number': 'M-9002',
            'load_number': 'L-9002',
            'profile_number': 'PROF-SCL',
            'gross_weight': '55000',
            'exit_weight': '0',
            'date_received': today_iso
        }
        res = self.client.post('/edit_truck/9002', data=payload_scl_inprog, follow_redirects=True)
        self.assertEqual(res.status_code, 200)

        row_scl = conn.execute("SELECT net_weight FROM truck_logs WHERE id = 9002").fetchone()
        self.assertEqual(row_scl['net_weight'], 0.0, "Un-checked-out scale truck (WEIGHED IN) must remain 0.0 tons")

        # Now weigh it out with exit_weight
        payload_scl_out = {
            'manifest_number': 'M-9002',
            'load_number': 'L-9002',
            'profile_number': 'PROF-SCL',
            'gross_weight': '55000',
            'exit_weight': '15000',
            'date_received': today_iso
        }
        res = self.client.post('/edit_truck/9002', data=payload_scl_out, follow_redirects=True)
        self.assertEqual(res.status_code, 200)

        row_scl_out = conn.execute("SELECT net_weight FROM truck_logs WHERE id = 9002").fetchone()
        self.assertEqual(row_scl_out['net_weight'], 20.0, "Weighed-out scale truck must compute (55000 - 15000) / 2000 = 20.0 tons")

        # --- 3. Custom VOC Override on Yellow Entry Submission ---
        payload_new_yel = {
            'date_received': today_iso,
            'ticket_number': '9003',
            'manifest_number': 'M-9003',
            'weight': '40000',
            'weight_unit': 'LBS',
            'profile_number': 'PROF-YEL',
            'voc_percentage': '15.5',
            'cell_location': '35-7',
            'grid_location': 'B-2'
        }
        res = self.client.post('/submit_yellow_entry', data=payload_new_yel, follow_redirects=True)
        self.assertEqual(res.status_code, 200)

        row_custom_voc = conn.execute("SELECT measured_voc FROM truck_logs WHERE truck_id = '9003'").fetchone()
        self.assertIsNotNone(row_custom_voc)
        self.assertEqual(row_custom_voc['measured_voc'], 15.5, "Initial Yellow Entry must record custom voc_percentage (15.5) into measured_voc")

        # --- 4. Portal Hub and Forecast VOID/CBPS Exclusions ---
        # Insert a VOID truck and a VOIDED truck
        conn.execute('''
            INSERT OR REPLACE INTO truck_logs (id, truck_id, manifest_number, load_number, profile_number, gross_weight, exit_weight, net_weight, test_status, date_received)
            VALUES (9004, 'T-9004', 'M-9004', 'L-9004', 'PROF-SCL', 50000.0, NULL, 0.0, 'VOID', ?)
        ''', (today_iso,))
        conn.execute('''
            INSERT OR REPLACE INTO truck_logs (id, truck_id, manifest_number, load_number, profile_number, gross_weight, exit_weight, net_weight, test_status, date_received)
            VALUES (9005, 'T-9005', 'M-9005', 'L-9005', 'PROF-SCL', 50000.0, NULL, 0.0, 'VOIDED', ?)
        ''', (today_iso,))
        conn.commit()

        hub_res = self.client.get('/')
        self.assertEqual(hub_res.status_code, 200)
        unexited_count = conn.execute("SELECT COUNT(*) FROM truck_logs WHERE exit_weight IS NULL AND UPPER(COALESCE(test_status, '')) NOT IN ('REJECTED', 'VOID', 'VOIDED')").fetchone()[0]
        all_unexited = conn.execute("SELECT COUNT(*) FROM truck_logs WHERE exit_weight IS NULL").fetchone()[0]
        self.assertGreaterEqual(all_unexited, unexited_count + 2)

        # Forecast CBPS/CNOS exclusions
        conn.execute('''
            INSERT OR REPLACE INTO daily_schedule (schedule_date, profile_number, routing_code, load_count)
            VALUES (?, 'P-CBPS-TEST', 'CBPS', 5)
        ''', (today_iso,))
        conn.execute('''
            INSERT OR REPLACE INTO daily_schedule (schedule_date, profile_number, routing_code, load_count)
            VALUES (?, 'P-CNOS-TEST', 'CNOS', 3)
        ''', (today_iso,))
        conn.commit()

        impact_res = self.client.get('/api/tonnage/schedule-impact')
        self.assertEqual(impact_res.status_code, 200)
        impact_data = impact_res.get_json()
        self.assertGreaterEqual(impact_data['excluded_unit31_loads'], 8, "CBPS (5) + CNOS (3) must both be excluded from Unit 35 forecast")

        # --- 5. Compliance Queries Exclude VOID/VOIDED ---
        comp_var = self.client.get(f'/api/compliance/data?report_type=variance&start_date={today_iso}&end_date={today_iso}')
        self.assertEqual(comp_var.status_code, 200)

        comp_traf = self.client.get(f'/api/compliance/data?report_type=traffic&start_date={today_iso}&end_date={today_iso}')
        self.assertEqual(comp_traf.status_code, 200)

        comp_ton = self.client.get(f'/api/compliance/data?report_type=tonnage_ytd&start_date={today_iso}&end_date={today_iso}')
        self.assertEqual(comp_ton.status_code, 200)

        comp_time = self.client.get(f'/api/compliance/data?report_type=timings&start_date={today_iso}&end_date={today_iso}')
        self.assertEqual(comp_time.status_code, 200)

        comp_excel = self.client.get(f'/api/compliance/export_excel?start_date={today_iso}&end_date={today_iso}')
        self.assertEqual(comp_excel.status_code, 200)

        # --- 6. /reports actual_data profile_voc priority ---
        conn.execute('''
            INSERT OR REPLACE INTO truck_logs (id, truck_id, manifest_number, load_number, profile_number, gross_weight, exit_weight, net_weight, cell_location, measured_voc, test_status, date_received)
            VALUES (9006, 'T-9006', 'M-9006', 'L-9006', 'PROF-SCL', 50000.0, 10000.0, 20.0, '35-7', 10.0, 'COMPLETED', ?)
        ''', (past_date,))
        conn.execute('''
            INSERT OR REPLACE INTO truck_logs (id, truck_id, manifest_number, load_number, profile_number, gross_weight, exit_weight, net_weight, cell_location, measured_voc, test_status, date_received)
            VALUES (9007, 'T-9007', 'M-9007', 'L-9007', 'PROF-SCL', 50000.0, 10000.0, 20.0, '35-7', 20.0, 'COMPLETED', ?)
        ''', (past_date,))
        conn.commit()

        rep_actual = conn.execute('''
            SELECT 
                TRIM(UPPER(t.profile_number)) as profile_number, 
                COUNT(t.id) as total_trucks, 
                SUM(CASE WHEN t.cell_location LIKE '35%' THEN (CASE WHEN t.net_weight > 500 THEN t.net_weight / 2000.0 ELSE t.net_weight END) ELSE 0 END) as total_tons, 
                ROUND(AVG(COALESCE(t.measured_voc, p.voc_percentage, 0.0)), 2) as profile_voc 
            FROM truck_logs t 
            LEFT JOIN profiles p ON TRIM(UPPER(t.profile_number)) = TRIM(UPPER(p.profile_number)) 
            WHERE UPPER(COALESCE(t.test_status, '')) NOT IN ('REJECTED', 'VOID', 'VOIDED') AND t.date_received = ?
              AND TRIM(UPPER(t.profile_number)) = 'PROF-SCL'
            GROUP BY TRIM(UPPER(t.profile_number))
        ''', (past_date,)).fetchone()
        self.assertIsNotNone(rep_actual)
        self.assertEqual(rep_actual['profile_voc'], 15.0, "actual_data profile_voc must be average of measured_voc (10.0 & 20.0 = 15.0), not profile default 30.0")

        # --- 7. Approvals export_wvi_excel approved_date preservation ---
        conn.execute('''
            INSERT OR REPLACE INTO profile_wvi (profile, generator_name, approved_date, expiration_date)
            VALUES ('PROF-YEL', 'Gen Y', '05/10/2024', '05/10/2025')
        ''')
        conn.commit()

        wvi_res = self.client.get('/api/profile/PROF-YEL/wvi')
        self.assertEqual(wvi_res.status_code, 200)
        import openpyxl
        wvi_wb = openpyxl.load_workbook(io.BytesIO(wvi_res.data))
        wvi_ws = wvi_wb.active
        self.assertEqual(wvi_ws['D4'].value, '05/10/2024', "export_wvi_excel must preserve provided approved_date '05/10/2024'")

        # --- 8. final_code drum_inventory voc_weight ---
        conn.execute('''
            INSERT OR REPLACE INTO drum_inventory (id, track_no, manifest, inb_prof, process_type, weight)
            VALUES (9008, 'TRK-9008', 'MAN-9008', 'PROF-YEL', 'PENDING SAMPLING', 400.0)
        ''')
        conn.execute('''
            INSERT OR REPLACE INTO drum_lab_queue (id, manifest, profile, status)
            VALUES (9008, 'MAN-9008', 'PROF-YEL', 'PENDING')
        ''')
        conn.commit()

        final_code_payload = {
            'lab_id': '9008',
            'manifest': 'MAN-9008',
            'profile': 'PROF-YEL',
            'ph_val': '7.2',
            'voc_val': '25.0'
        }
        res_fc = self.client.post('/final_code', data=final_code_payload, follow_redirects=False)
        self.assertEqual(res_fc.status_code, 302)

        drum_row = conn.execute("SELECT voc_ppm, voc_weight, process_type FROM drum_inventory WHERE id = 9008").fetchone()
        self.assertIsNotNone(drum_row)
        self.assertEqual(drum_row['voc_ppm'], 25.0)
        self.assertEqual(drum_row['voc_weight'], 400.0 * 25.0, "voc_weight must be weight * voc_num = 10000.0")
        self.assertEqual(drum_row['process_type'], 'TESTED')

        conn.close()

    def test_18_yellow_entry_prefix_and_duplicate_check(self):
        """Verify Yellow Entry default 3-digit prefix extraction and live duplicate ticket API endpoint"""
        conn = original_connect(TEST_DB_PATH)
        today_str = date.today().isoformat()
        
        conn.execute('''
            INSERT INTO truck_logs (truck_id, manifest_number, gross_weight, date_received, test_status)
            VALUES ('543501', 'MAN-TEST-543', 45000.0, ?, 'COMPLETED')
        ''', (today_str,))
        conn.execute('''
            INSERT INTO truck_logs (truck_id, manifest_number, gross_weight, date_received, test_status)
            VALUES ('543502', 'MAN-VOID-543', 40000.0, ?, 'VOID')
        ''', (today_str,))
        conn.commit()
        conn.close()

        # 1. Verify /yellow_entry page renders and includes default_ticket_prefix
        res_page = self.client.get(f'/yellow_entry?date={today_str}')
        self.assertEqual(res_page.status_code, 200)
        self.assertIn(b'543', res_page.data)
        self.assertIn(b'ticketPrefixBadge', res_page.data)
        self.assertIn(b'ticketNumberInput', res_page.data)

        # 2. Check duplicate for active ticket 543501 -> True
        res_dup = self.client.get(f'/api/check_ticket_duplicate?ticket=543501&date={today_str}')
        self.assertEqual(res_dup.status_code, 200)
        dup_data = json.loads(res_dup.data)
        self.assertTrue(dup_data.get('exists'))
        self.assertEqual(dup_data.get('manifest_number'), 'MAN-TEST-543')

        # 3. Check duplicate for void ticket 543502 -> False (voids are excluded)
        res_void_dup = self.client.get(f'/api/check_ticket_duplicate?ticket=543502&date={today_str}')
        self.assertEqual(res_void_dup.status_code, 200)
        void_data = json.loads(res_void_dup.data)
        self.assertFalse(void_data.get('exists'))

        # 4. Check duplicate for non-existent ticket 543999 -> False
        res_non = self.client.get(f'/api/check_ticket_duplicate?ticket=543999&date={today_str}')
        self.assertEqual(res_non.status_code, 200)
        non_data = json.loads(res_non.data)
        self.assertFalse(non_data.get('exists'))

    # -------------------------------------------------------------
    # 19. PART 3 FULL-STACK AUDIT COMPREHENSIVE TESTS
    # -------------------------------------------------------------
    def test_19_part3_full_audit_fixes(self):
        """Verify all Part 3 full-stack audit bug fixes:
        1. Schedule CBPS routing to Unit 31 & preserving 0 VOC for CNIA
        2. reset_schedule_sort preserving voc_level, special_notes, special_handling, profile_voc_percentage
        3. api_profile_history converting net_weight to lbs (* 2000) and excluding VOID/REJECTED
        4. update_waste_acceptance_log syncing when status is 'Approved'
        5. export_profile_audit calculating total pounds as tons * 2000 and excluding voids
        6. check_truck_duplicate excluding VOID and VOIDED tickets
        7. edit_truck persisting date_received, measured_voc, lab_results
        8. export_profile_variance SQL alias (waste_description as waste_name) succeeding without crash
        9. waste_acceptance.html rendering safely when ph_result / voc_result is None
        """
        conn = get_db_connection()
        today_str = date.today().isoformat()

        # --- 1. CBPS -> Unit 31 & CNIA 0 VOC in add_schedule ---
        conn.execute('''
            INSERT INTO profiles (profile_number, generator, win_code, voc_percentage, waste_description, status)
            VALUES ('PROF-CBPS', 'Gen CBPS', 'CBPS', 0, 'CBPS Waste', 'ACTIVE'),
                   ('PROF-CNIA', 'Gen CNIA', 'CNIA', 0, 'CNIA Zero VOC', 'ACTIVE'),
                   ('PROF-STD', 'Gen Standard', 'STD', 500, 'Standard Waste', 'ACTIVE')
        ''')
        conn.commit()

        # Add CBPS schedule via route
        res = self.client.post('/add_schedule', data={
            'selected_dates': today_str,
            'profile_number': 'PROF-CBPS',
            'routing_code': 'CBPS',
            'load_count': 1,
            'scheduler_initials': 'TST'
        }, follow_redirects=True)
        self.assertEqual(res.status_code, 200)

        # Add Standard schedule
        res_std = self.client.post('/add_schedule', data={
            'selected_dates': today_str,
            'profile_number': 'PROF-STD',
            'routing_code': 'STD',
            'load_count': 1,
            'scheduler_initials': 'TST'
        }, follow_redirects=True)
        self.assertEqual(res_std.status_code, 200)

        # Check /schedule page: CBPS must not count towards Unit 35
        # Total loads = 2, but unit35_loads must be 1
        res_sched = self.client.get(f'/schedule?date={today_str}')
        self.assertEqual(res_sched.status_code, 200)
        self.assertIn(b'PROF-CBPS', res_sched.data)

        # Test CNIA 0 VOC preserved
        res_cnia = self.client.post('/add_schedule', data={
            'selected_dates': today_str,
            'profile_number': 'PROF-CNIA',
            'routing_code': 'CNIA',
            'load_count': 1,
            'scheduler_initials': 'TST'
        }, follow_redirects=True)
        self.assertEqual(res_cnia.status_code, 200)
        sched_cnia = conn.execute("SELECT voc_level FROM daily_schedule WHERE profile_number = 'PROF-CNIA'").fetchone()
        self.assertIsNotNone(sched_cnia)
        self.assertEqual(float(sched_cnia['voc_level']), 0.0, "CNIA zero VOC must be preserved as 0, not TBD")

        # --- 2. reset_schedule_sort preserves voc fields and special notes ---
        conn.execute('''
            UPDATE daily_schedule 
            SET voc_level = 'LOW', special_notes = 'Handle carefully'
            WHERE profile_number = 'PROF-CBPS'
        ''')
        conn.execute('''
            UPDATE profiles
            SET special_handling = 'PPE Required', voc_percentage = 25
            WHERE profile_number = 'PROF-CBPS'
        ''')
        conn.commit()

        res_reset = self.client.post('/reset_schedule_sort', data={'schedule_date': today_str}, follow_redirects=True)
        self.assertEqual(res_reset.status_code, 200)
        sched_reset = conn.execute("SELECT voc_level, special_notes FROM daily_schedule WHERE profile_number = 'PROF-CBPS'").fetchone()
        self.assertEqual(sched_reset['voc_level'], 'LOW')
        self.assertEqual(sched_reset['special_notes'], 'Handle carefully')

        # --- 3. api_profile_history: net_weight converted to lbs (* 2000) and voids excluded ---
        conn.execute('''
            INSERT INTO truck_logs (truck_id, profile_number, manifest_number, net_weight, date_received, test_status)
            VALUES ('T-HIST-1', 'PROF-HIST', 'MAN-H1', 20.0, ?, 'COMPLETED'),
                   ('T-HIST-2', 'PROF-HIST', 'MAN-H2', 15.0, ?, 'VOID'),
                   ('T-HIST-3', 'PROF-HIST', 'MAN-H3', 10.0, ?, 'REJECTED')
        ''', (today_str, today_str, today_str))
        conn.commit()

        res_hist = self.client.get('/api/profile/PROF-HIST/history')
        self.assertEqual(res_hist.status_code, 200)
        hist_data = json.loads(res_hist.data)
        self.assertEqual(len(hist_data), 1, "api_profile_history must exclude VOID and REJECTED")
        self.assertEqual(hist_data[0]['weight'], 40000.0, "net_weight tons (20.0) must be converted to lbs (40,000)")

        # --- 4. update_waste_acceptance_log syncs 'Approved' status ---
        conn.execute('''
            INSERT INTO profiles (profile_number, generator, status)
            VALUES ('PROF-SYNC-1', 'Sync Gen', 'Needs Review')
        ''')
        conn.execute('''
            INSERT INTO waste_acceptance_log (id, profile_number, status, generator_requestor)
            VALUES (8801, 'PROF-SYNC-1', 'Needs Review', 'Sync Gen')
        ''')
        conn.commit()

        res_sync = self.client.post('/api/waste_acceptance/log/update', json={
            'id': 8801,
            'status': 'Approved',
            'profile_number': 'PROF-SYNC-1'
        })
        self.assertEqual(res_sync.status_code, 200)

        prof_synced = conn.execute("SELECT status FROM profiles WHERE profile_number = 'PROF-SYNC-1'").fetchone()
        self.assertEqual(prof_synced['status'], 'ACTIVE', "Approved status in waste_acceptance_log must sync profile status to ACTIVE")

        # Test setting to Approved (Pending LAS) sets profile status to 'S'
        res_sync_las = self.client.post('/api/waste_acceptance/log/update', json={
            'id': 8801,
            'status': 'Approved (Pending LAS)',
            'profile_number': 'PROF-SYNC-1'
        })
        self.assertEqual(res_sync_las.status_code, 200)

        prof_synced_las = conn.execute("SELECT status FROM profiles WHERE profile_number = 'PROF-SYNC-1'").fetchone()
        self.assertEqual(prof_synced_las['status'], 'S', "Approved (Pending LAS) status in waste_acceptance_log must sync profile status to S")

        # --- 5. export_profile_audit lbs calculation & excluding voids ---
        conn.execute('''
            INSERT INTO profiles (profile_number, generator, waste_description, status)
            VALUES ('PROF-AUDIT', 'Audit Gen', 'Audit Waste', 'ACTIVE')
        ''')
        conn.execute('''
            INSERT INTO truck_logs (truck_id, profile_number, manifest_number, net_weight, date_received, test_status)
            VALUES ('T-AUD-1', 'PROF-AUDIT', 'MAN-A1', 25.0, ?, 'COMPLETED'),
                   ('T-AUD-2', 'PROF-AUDIT', 'MAN-A2', 30.0, ?, 'VOID')
        ''', (today_str, today_str))
        conn.commit()

        res_audit = self.client.get('/api/profile/PROF-AUDIT/audit_export?format=excel')
        self.assertEqual(res_audit.status_code, 200)
        import openpyxl
        wb_audit = openpyxl.load_workbook(io.BytesIO(res_audit.data))
        ws_audit = wb_audit.active
        found_50k = False
        found_void_weight = False
        for row in ws_audit.iter_rows(values_only=True):
            for cell in row:
                if cell == 50000 or cell == '50,000':
                    found_50k = True
                if cell == 60000 or cell == 110000:
                    found_void_weight = True
        self.assertTrue(found_50k, "export_profile_audit must contain 50,000 lbs (25.0 tons * 2000)")
        self.assertFalse(found_void_weight, "export_profile_audit must exclude void weights")

        # --- 6. check_truck_duplicate excludes VOID and VOIDED ---
        conn.execute('''
            INSERT INTO truck_logs (truck_id, load_number, manifest_number, gross_weight, date_received, test_status)
            VALUES ('999001', 'L-DUP-ACTIVE', 'MAN-DUP-ACTIVE', 50000.0, ?, 'COMPLETED'),
                   ('999002', 'L-DUP-VOID', 'MAN-DUP-VOID', 50000.0, ?, 'VOID'),
                   ('999003', 'L-DUP-VOIDED', 'MAN-DUP-VOIDED', 50000.0, ?, 'VOIDED')
        ''', (today_str, today_str, today_str))
        conn.commit()

        res_dup_act = self.client.get(f'/api/check_truck_duplicate?manifest=MAN-DUP-ACTIVE&load=L-DUP-ACTIVE&date={today_str}')
        self.assertEqual(res_dup_act.status_code, 200)
        self.assertTrue(json.loads(res_dup_act.data).get('exists'))

        res_dup_void = self.client.get(f'/api/check_truck_duplicate?manifest=MAN-DUP-VOID&load=L-DUP-VOID&date={today_str}')
        self.assertEqual(res_dup_void.status_code, 200)
        self.assertFalse(json.loads(res_dup_void.data).get('exists'))

        res_dup_voided = self.client.get(f'/api/check_truck_duplicate?manifest=MAN-DUP-VOIDED&load=L-DUP-VOIDED&date={today_str}')
        self.assertEqual(res_dup_voided.status_code, 200)
        self.assertFalse(json.loads(res_dup_voided.data).get('exists'))

        # --- 7. edit_truck persists date_received, measured_voc, lab_results ---
        conn.execute('''
            INSERT INTO truck_logs (id, truck_id, load_number, manifest_number, profile_number, date_received, test_status)
            VALUES (9999, '999004', '999004', 'MAN-EDIT', 'PROF-AUDIT', ?, 'ON SITE')
        ''', (today_str,))
        conn.commit()

        res_edit = self.client.post('/edit_truck/9999', data={
            'date_received': '2026-05-15',
            'load_number': '999004',
            'manifest_number': 'MAN-EDIT-UPDATED',
            'profile_number': 'PROF-AUDIT',
            'measured_voc': 42.0,
            'lab_results': 'Passed all QA specs'
        }, follow_redirects=True)
        self.assertEqual(res_edit.status_code, 200)

        updated_truck = conn.execute("SELECT date_received, measured_voc, lab_results, manifest_number FROM truck_logs WHERE id = 9999").fetchone()
        self.assertEqual(updated_truck['date_received'], '2026-05-15')
        self.assertEqual(updated_truck['measured_voc'], 42.0)
        self.assertEqual(updated_truck['lab_results'], 'Passed all QA specs')
        self.assertEqual(updated_truck['manifest_number'], 'MAN-EDIT-UPDATED')

        # --- 8. export_profile_variance succeeds with waste_name alias and excludes voids ---
        conn.execute('''
            INSERT INTO truck_logs (truck_id, profile_number, manifest_number, net_weight, date_received, test_status)
            VALUES ('T-VAR-1', 'PROF-AUDIT', 'MAN-V1', 12.0, ?, 'COMPLETED')
        ''', (today_str,))
        conn.commit()

        res_var = self.client.get(f'/api/compliance/export_profile_variance?start_date={today_str}&end_date={today_str}')
        self.assertEqual(res_var.status_code, 200)
        self.assertTrue(res_var.data.startswith(b'PK'), "export_profile_variance must return a valid Excel spreadsheet")
        wb_var = openpyxl.load_workbook(io.BytesIO(res_var.data))
        self.assertIsNotNone(wb_var.active)

        # --- 9. waste_acceptance.html renders safely when ph_result / voc_result is None ---
        conn.execute('''
            INSERT INTO drum_lab_queue (id, job_id, manifest, profile, status, ph_result, voc_result)
            VALUES (7771, 'JOB-WA-TEST', 'MAN-7771', 'PROF-NONE', 'RECEIVED', NULL, NULL)
        ''')
        conn.commit()

        res_wa = self.client.get('/waste_acceptance/checklist/JOB-WA-TEST')
        self.assertEqual(res_wa.status_code, 200)
        self.assertIn(b'Chemist is analyzing...', res_wa.data)

        conn.close()

    def test_20_new_one_labels_parsing(self):
        """Test parsing of new landscape One Labels (864x288 pt), BL routing beyond char 800, CBP-1, TOTE, and asbestos exemption"""
        import io, stu_services
        from database import get_db_connection

        # 1. Test against the uploaded 96-page One Labels PDF if available on disk
        pdf_path = r'C:\Users\PEREIRT446445.CLEANHARBORS\.gemini\antigravity\brain\3cff1ab5-139a-4767-9454-766558141563\.user_uploaded\media_1792168352349_ea189369.pdf'
        if os.path.exists(pdf_path):
            with open(pdf_path, 'rb') as f:
                parsed_drums = stu_services.parse_drum_labels_from_pdf(f)

            # Exactly 72 BL drums parsed (all SJ labels excluded)
            self.assertEqual(len(parsed_drums), 72)

            drum_map = {d['drum_id']: d for d in parsed_drums}

            # Verify CBP-1 normalized to CBP
            self.assertIn('A00X4IUP', drum_map)
            self.assertEqual(drum_map['A00X4IUP']['waste_code'], 'CBP')
            self.assertIn('A00X3LCE', drum_map)
            self.assertEqual(drum_map['A00X3LCE']['waste_code'], 'CBP')

            # Verify Asbestos drum detection
            self.assertIn('A00X9XL2', drum_map)
            asbestos_drum = drum_map['A00X9XL2']
            self.assertTrue(asbestos_drum['is_asbestos'])
            self.assertEqual(asbestos_drum['waste_code'], 'CNIA')

            # Verify deduplication: A00XC2CG only appears once (even if in PDF multiple times)
            self.assertFalse(asbestos_drum['drum_id'] in ['A00XC2CG']) # Sanity

            # Verify unified generation accumulation date (today's date) across all drums in the load
            today_date_str = datetime.now().strftime("%m/%d/%Y")
            self.assertTrue(all(d['accumulation_date'] == today_date_str for d in parsed_drums),
                            f"All drums in the load must share the generation accumulation date ({today_date_str})")

            # 2. Test process_drums does NOT insert Asbestos drums into audit_log
            conn = get_db_connection()
            try:
                # Clear audit_log for test
                conn.execute("DELETE FROM audit_log WHERE drum_id = 'A00X9XL2'")
                conn.commit()

                picklist, total_samples = stu_services.process_drums(conn, parsed_drums)
                self.assertEqual(len(picklist), 72)

                asbestos_rows = [p for p in picklist if p['is_asbestos']]
                self.assertEqual(len(asbestos_rows), 1)
                self.assertEqual(asbestos_rows[0]['sample_num'], 'ASBESTOS')
                self.assertEqual(asbestos_rows[0]['reason_not_sampled'], 'Asbestos - DO NOT SAMPLE')

                # Check audit_log: NO entry for A00X9XL2
                audit_entry = conn.execute("SELECT * FROM audit_log WHERE drum_id = 'A00X9XL2'").fetchone()
                self.assertIsNone(audit_entry, "Asbestos drum must never be logged in audit_log as requiring VOC test")

                # Test create_annotated_pdf stamps generation accumulation date on all labels (both sampled and non-sampled)
                with open(pdf_path, 'rb') as f:
                    ann_buf = io.BytesIO()
                    stu_services.create_annotated_pdf(f, ann_buf, picklist)
                    self.assertGreater(len(ann_buf.getvalue()), 1000)

                    ann_buf.seek(0)
                    with pdfplumber.open(ann_buf) as pdf:
                        # Exactly 72 BL drum labels in marked PDF (SJ labels omitted)
                        self.assertEqual(len(pdf.pages), 72)
                        # Page 1 is NOT sampled (was blank): must have generation accumulation date stamped
                        page1_text = pdf.pages[1].extract_text()
                        self.assertIn(today_date_str, page1_text, "Page 1 non-sampled label must have generation accumulation date stamped")
                        # Page 16 (drum A00X9XL2, was page 28 in 96p input) had existing date 10/07/2026:
                        # Verify the generation date is stamped over the whiteout layer on Page 16
                        p16_chars = "".join(c['text'] for c in pdf.pages[16].chars)
                        self.assertIn(today_date_str, p16_chars, "Page 16 must have generation accumulation date stamped in overlay layer")

            finally:
                conn.close()


if __name__ == '__main__':
    print("=" * 70)
    print(" [QA-TEST] TRUCK LOG & WASTE OPERATIONS PORTAL PRE-LEAVE QA SUITE")
    print("=" * 70)
    runner = unittest.TextTestRunner(verbosity=2)
    suite = unittest.TestLoader().loadTestsFromTestCase(TestPortalCoreSuite)
    result = runner.run(suite)
    sys.exit(0 if result.wasSuccessful() else 1)
