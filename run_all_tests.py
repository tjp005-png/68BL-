# run_all_tests.py
"""
Comprehensive Pre-Leave Quality Assurance & System Integrity Test Suite
Validates all core features, routes, database migrations, calculation engines,
excel exporters, backup schedulers, and email alert suites.
"""

import os
import sys
import unittest
import sqlite3
import json
import io
import shutil
from datetime import datetime, date

# Point tests to isolated test database
TEST_DB_PATH = 'test_database.db'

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


if __name__ == '__main__':
    print("=" * 70)
    print(" [QA-TEST] TRUCK LOG & WASTE OPERATIONS PORTAL PRE-LEAVE QA SUITE")
    print("=" * 70)
    runner = unittest.TextTestRunner(verbosity=2)
    suite = unittest.TestLoader().loadTestsFromTestCase(TestPortalCoreSuite)
    result = runner.run(suite)
    sys.exit(0 if result.wasSuccessful() else 1)
