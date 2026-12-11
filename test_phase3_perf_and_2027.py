"""Regression tests for Phase 3 Audit Fixes (Offline Plant-LAN Vendoring, SQLite Performance, 2027 Rollover & Packaging)."""

import glob
import os
import re
import tempfile
import unittest
from contextlib import closing

import shared_state
from app import app
from database import get_db_connection
from migrations import upgrade_db
import domain_metrics
import tonnage_services
import compliance_services
import admin_services
import dtsc_inspection_services
import email_utils


class TestPhase3PerfAnd2027(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp_dir = tempfile.TemporaryDirectory()
        cls.test_db = os.path.join(cls.tmp_dir.name, 'phase3_test.db')
        cls.orig_db = shared_state.DB_PATH
        shared_state.DB_PATH = cls.test_db
        upgrade_db()
        app.testing = True
        cls.client = app.test_client()

    @classmethod
    def tearDownClass(cls):
        shared_state.DB_PATH = cls.orig_db
        cls.tmp_dir.cleanup()

    def test_01_zero_external_cdn_links_and_vendor_files_served(self):
        cdn_re = re.compile(r'https?://(cdn\.|cdnjs\.|fonts\.|unpkg\.)', re.IGNORECASE)
        for path in sorted(glob.glob('templates/*.html')) + sorted(glob.glob('templates/macros/*.html')):
            with open(path, 'r', encoding='utf-8') as f:
                content = f.read()
            self.assertIsNone(cdn_re.search(content), f"External CDN/font URL found in {path}")
            # Ensure no bare unguarded `socket = io();` remains
            self.assertIsNone(re.search(r'=\s*io\(\s*\)\s*;', content), f"Unguarded io() call in {path}")

        # Verify every vendored asset is served cleanly with HTTP 200
        vendor_urls = [
            '/static/vendor/bootstrap-5.3.0/bootstrap.min.css',
            '/static/vendor/bootstrap-5.3.0/bootstrap.bundle.min.js',
            '/static/vendor/bootstrap-icons-1.11.1/bootstrap-icons.css',
            '/static/vendor/bootstrap-icons-1.11.1/fonts/bootstrap-icons.woff2',
            '/static/vendor/chartjs-4.4.1/chart.umd.min.js',
            '/static/vendor/flatpickr-4.6.13/flatpickr.min.css',
            '/static/vendor/flatpickr-4.6.13/flatpickr.min.js',
            '/static/vendor/sortablejs-1.15.2/Sortable.min.js',
            '/static/vendor/tom-select-2.2.2/tom-select.bootstrap5.min.css',
            '/static/vendor/tom-select-2.2.2/tom-select.complete.min.js',
            '/static/vendor/socketio-4.7.5/socket.io.min.js',
            '/static/vendor/html2pdf-0.10.1/html2pdf.bundle.min.js',
            '/static/js/workbench.js',
        ]
        for url in vendor_urls:
            res = self.client.get(url)
            self.assertEqual(res.status_code, 200, f"Vendor asset missing or erroring: {url}")
            self.assertGreater(len(res.data), 100, f"Vendor asset empty: {url}")
            res.close()

        # Verify live rendered pages contain zero CDN URLs
        for page_url in ['/', '/schedule', '/receiving', '/yellow_entry', '/approvals', '/compliance', '/reports', '/safety', '/admin/login', '/stu/hub']:
            res = self.client.get(page_url)
            self.assertEqual(res.status_code, 200, f"Page failed to render: {page_url}")
            body = res.get_data(as_text=True)
            self.assertIsNone(cdn_re.search(body), f"Rendered HTML for {page_url} still contains CDN URL")

    def test_02_2027_rollover_paths_holidays_and_email_labels(self):
        # Dynamic Tonnage Report path for 2027
        p27 = tonnage_services.get_tonnage_report_path(2027)
        self.assertIn('2027VOC', p27)
        self.assertTrue(p27.endswith('BUTTONWILLOW 2027 Tonnage Report.xlsx'))

        # Algorithmic holidays for 2027 and 2028
        h27 = domain_metrics.get_facility_holidays(2027)
        self.assertIn('2027-05-31', h27)
        self.assertIn('2027-09-06', h27)
        self.assertIn('2027-11-25', h27)
        h28 = domain_metrics.get_facility_holidays(2028)
        self.assertIn('2028-05-29', h28)
        self.assertIn('2028-09-04', h28)
        self.assertIn('2028-11-23', h28)

        # No hardcoded developer username in compliance_services.py
        with open('compliance_services.py', 'r', encoding='utf-8') as f:
            comp_src = f.read()
        self.assertNotIn('PEREIRT446445', comp_src)

        # No ephemeral agent scratch path in tonnage_services.py
        with open('tonnage_services.py', 'r', encoding='utf-8') as f:
            ton_src = f.read()
        self.assertNotIn('media_1792612489749', ton_src)

        # EOD HTML uses target year dynamically (e.g. 2027), never hardcoded "Remaining 2026 Cap Space"
        with closing(get_db_connection()) as conn:
            m27 = email_utils.compute_daily_eod_metrics(conn, target_date='2027-11-15')
        _, html27, _ = email_utils.build_eod_digest_html('2027-11-15', metrics=m27)
        self.assertIn('Remaining 2027 Cap Space', html27)
        self.assertNotIn('Remaining 2026 Cap Space', html27)

    def test_03_pyinstaller_spec_and_orphan_cleanup(self):
        with open('Truck_Log_App.spec', 'r', encoding='utf-8') as f:
            spec = f.read()
        for mod in (
            'domain_metrics', 'compliance_services', 'dtsc_inspection_services',
            'safety_services', 'admin_services', 'lab_inventory_services',
            'routes_admin', 'routes_backups', 'routes_departments', 'routes_safety',
        ):
            self.assertIn(f"'{mod}'", spec, f"Truck_Log_App.spec missing hiddenimport: {mod}")
        self.assertNotIn("'routes_yellow'", spec)

        # Orphan schedule text files removed
        self.assertFalse(os.path.exists('templates/scheduleBlankRoom.txt'))
        self.assertFalse(os.path.exists('templates/scheduleTally.txt'))

    def test_04_sqlite_indexes_schema_caching_and_fresh_tonnage_groups(self):
        with closing(get_db_connection()) as conn:
            # Ensure fresh DB gets HUB_DRUM_POOL and MISC_UNASSIGNED without seed Excel
            tonnage_services.init_tonnage_budget_tables(conn)
            grp_codes = {r[0] for r in conn.execute("SELECT group_code FROM tonnage_budget_groups").fetchall()}
            self.assertIn('HUB_DRUM_POOL', grp_codes)
            self.assertIn('MISC_UNASSIGNED', grp_codes)

            # Verify new high-value indexes exist
            indexes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()}
            for expected_idx in (
                'idx_truck_logs_manifest_upper',
                'idx_truck_logs_status_date',
                'idx_drum_inv_manifest_date',
                'idx_cp1_stamps_manifest',
                'idx_audit_log_drum_id',
                'idx_tonnage_overrides_date',
            ):
                self.assertIn(expected_idx, indexes, f"Missing expected SQLite index: {expected_idx}")

            # Verify per-DB schema init caches are populated after initialization
            db_abs = os.path.abspath(self.test_db)
            admin_services._ensure_admin_schema(conn)
            dtsc_inspection_services.ensure_dtsc_schema_and_seed(conn, commit=False)
            self.assertTrue(any(k.startswith(db_abs) for k in admin_services._ADMIN_SCHEMA_INITIALIZED_DBS))
            self.assertTrue(any(k.startswith(db_abs) for k in dtsc_inspection_services._DTSC_INITIALIZED_DBS))
            self.assertTrue(any(k.startswith(db_abs) for k in tonnage_services._TONNAGE_INITIALIZED_DBS))

            # Verify DTSC ZIP export succeeds cleanly with single-pass dataset preload
            zip_bytes, zip_name = dtsc_inspection_services.build_dtsc_inspection_packet_zip(conn)
            self.assertGreater(len(zip_bytes), 1000)
            self.assertTrue(zip_name.endswith('.zip'))

    def test_05_nonblocking_schedule_approvals_wvi_and_fast_excel(self):
        import time
        from unittest.mock import patch
        import openpyxl
        import database

        # 1. Fast openpyxl read_only loader parses .xlsx workbooks cleanly with _NORM_PROF_
        xl_path = os.path.join(self.tmp_dir.name, 'fast_mp.xlsx')
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = 'Data'
        ws.append(['PROFILE #', 'GENERATOR', 'STATUS', 'EXP DATE', 'WIN CODE', 'VOC #'])
        ws.append(['FAST-001', 'ACME TEST', 'ACTIVE', '2028-12-31', 'CNBS', 42])
        ws.append(['FAST-002', 'BETA TEST', 'E', '2025-01-01', 'CNOS', 0])
        wb.save(xl_path)
        wb.close()

        database.clear_excel_cache()
        df = database._load_excel_dataframe(xl_path)
        self.assertEqual(len(df), 2)
        self.assertIn('_NORM_PROF_', df.columns)
        matches = database._find_excel_profile_matches(df, 'FAST-001')
        self.assertEqual(len(matches), 1)
        self.assertEqual(str(matches.iloc[0]['GENERATOR']), 'ACME TEST')

        # 2. Direct WVI stat lookup finds newest file without scanning the full WVI directory
        wvi_dir = os.path.join(self.tmp_dir.name, 'wvi_direct')
        os.makedirs(wvi_dir, exist_ok=True)
        xls_p = os.path.join(wvi_dir, 'FAST-001.xls')
        xlsx_p = os.path.join(wvi_dir, 'FAST-001.xlsx')
        with open(xls_p, 'wb') as f:
            f.write(b'old')
        with open(xlsx_p, 'wb') as f:
            f.write(b'new')
        now_t = time.time()
        os.utime(xls_p, (now_t - 100, now_t - 100))
        os.utime(xlsx_p, (now_t, now_t))

        database.clear_excel_cache()
        with patch.dict(os.environ, {'WVI_DIR': wvi_dir}):
            with patch('database._get_wvi_dir_map', side_effect=AssertionError('Must not full-scan WVI dir')):
                reachable, cand = database._find_single_wvi_file('FAST-001')
                self.assertTrue(reachable)
                self.assertIsNotNone(cand)
                self.assertEqual(cand[1].upper(), 'FAST-001.XLSX')
                self.assertTrue(database.wvi_needs_refresh('FAST-001', 'FAST-001.xls', now_t - 100, 1))
                self.assertFalse(database.wvi_needs_refresh('FAST-001', 'FAST-001.xlsx', now_t, 1))

        # 3. /add_schedule and /edit_schedule on cached SQLite profiles must NOT block on ensure_profile_exists
        with closing(get_db_connection()) as conn:
            conn.execute(
                """INSERT OR REPLACE INTO profiles (profile_number, generator, status, win_code, voc_percentage)
                   VALUES ('FAST-001', 'ACME TEST', 'ACTIVE', 'CNBS', 42)"""
            )
            conn.commit()

        with patch('database.ensure_profile_exists', side_effect=AssertionError('Must not block on Excel/WVI sync')):
            res_add = self.client.post('/add_schedule', data={
                'selected_dates': '2026-12-20',
                'profile_number': 'FAST-001',
                'generator': 'ACME TEST',
                'routing_code': 'CNBS',
                'load_count': '1',
            })
            self.assertIn(res_add.status_code, (200, 302))

            with closing(get_db_connection()) as conn:
                sched_row = conn.execute(
                    "SELECT id FROM daily_schedule WHERE profile_number = 'FAST-001' ORDER BY id DESC LIMIT 1"
                ).fetchone()
                self.assertIsNotNone(sched_row)
                sched_id = sched_row['id']

            res_edit = self.client.post(f'/edit_schedule/{sched_id}', data={
                'schedule_date': '2026-12-20',
                'profile_number': 'FAST-001',
                'generator': 'ACME TEST',
                'routing_code': 'CNBS',
                'load_count': '2',
            })
            self.assertIn(res_edit.status_code, (200, 302))

        # 4. /api/waste_acceptance/log/update must resolve baseline with allow_blocking_load=False BEFORE acquiring write lock
        with closing(get_db_connection()) as conn:
            cur = conn.execute(
                "INSERT INTO waste_acceptance_log (profile_number, status, assigned_to, notes) VALUES ('FAST-001', 'Needs Review', 'TP', '')"
            )
            wa_id = cur.lastrowid
            conn.commit()

        spy_calls = []
        orig_snap = database.get_excel_baseline_snapshot

        def _spy_snap(prof_num, excel_path=None, allow_blocking_load=True):
            # Verify no SQLite write lock is held and WA log has NOT been updated yet
            with closing(get_db_connection()) as check_conn:
                st_row = check_conn.execute("SELECT status FROM waste_acceptance_log WHERE id = ?", (wa_id,)).fetchone()
                spy_calls.append((prof_num, allow_blocking_load, st_row['status'] if st_row else None))
            return orig_snap(prof_num, excel_path=xl_path, allow_blocking_load=allow_blocking_load)

        with patch('database.get_excel_baseline_snapshot', side_effect=_spy_snap):
            res_wa = self.client.post('/api/waste_acceptance/log/update', json={
                'id': wa_id,
                'status': 'Approved (Pending LAS)',
                'expiration_date': '2028-12-31',
            })
            self.assertEqual(res_wa.status_code, 200)
            self.assertTrue(res_wa.get_json().get('success'))

        self.assertEqual(len(spy_calls), 1)
        self.assertEqual(spy_calls[0], ('FAST-001', False, 'Needs Review'))

        with closing(get_db_connection()) as conn:
            p_after = conn.execute("SELECT status, expiration_date FROM profiles WHERE profile_number = 'FAST-001'").fetchone()
            self.assertEqual(p_after['status'], 'S')
            self.assertEqual(p_after['expiration_date'], '2028-12-31')


if __name__ == '__main__':
    unittest.main()
