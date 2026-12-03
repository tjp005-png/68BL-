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


if __name__ == '__main__':
    unittest.main()
