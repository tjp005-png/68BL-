"""Regression tests for Phase 2 Audit Fixes (Security, File-Path Containment & Admin Boundaries)."""

import io
import os
import tempfile
import unittest
from contextlib import closing
from unittest.mock import patch

import shared_state
from app import app
from database import get_db_connection
from migrations import upgrade_db
import routes_admin
import routes_backups
import email_utils


class TestPhase2Security(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp_dir = tempfile.TemporaryDirectory()
        cls.test_db = os.path.join(cls.tmp_dir.name, 'phase2_sec.db')
        cls.orig_db = shared_state.DB_PATH
        shared_state.DB_PATH = cls.test_db
        upgrade_db()
        app.testing = True

    @classmethod
    def tearDownClass(cls):
        shared_state.DB_PATH = cls.orig_db
        cls.tmp_dir.cleanup()

    def setUp(self):
        self.client = app.test_client()
        routes_admin.clear_login_failures('127.0.0.1')

    def test_01_stu_generate_sampling_packet_blocks_path_traversal_delete(self):
        # Create a sentinel file outside temp_uploads and try to delete it via pdf_filename traversal
        sentinel = os.path.join(self.tmp_dir.name, 'do_not_delete.txt')
        with open(sentinel, 'w', encoding='utf-8') as f:
            f.write('precious')

        for bad_name in ('../database.db', '..\\database.db', sentinel, 'C:secret.pdf', 'sub/evil.pdf'):
            res = self.client.post('/generate_sampling_packet', data={
                'pdf_filename': bad_name,
                'selected_drums': '[]',
                'load_number': 'LOAD-SEC',
            })
            self.assertEqual(res.status_code, 400, f"Expected 400 for {bad_name}")
        self.assertTrue(os.path.exists(sentinel))

    def test_02_approvals_serve_upload_blocks_db_secrets_and_traversal(self):
        for bad_path in ('database.db', '.secret_key', 'app_config.json', 'C:database.db', '../app.py'):
            res = self.client.get(f'/uploads/profiles/{bad_path}')
            self.assertIn(res.status_code, (400, 403, 404), f"Unexpected status {res.status_code} for {bad_path}")

    def test_03_upload_blocks_html_svg_xss(self):
        # Approvals profile upload blocks .html and .svg
        for bad_ext in ('xss.html', 'xss.svg', 'evil.htm'):
            res = self.client.post('/api/profile/TESTPROF1/upload', data={
                'file': (io.BytesIO(b'<script>alert(1)</script>'), bad_ext),
            }, content_type='multipart/form-data')
            self.assertEqual(res.status_code, 400, f"Expected 400 for {bad_ext}")

        # Safety SDS upload blocks .html/.htm
        res_sds = self.client.post('/api/safety/sds/preview', data={
            'file': (io.BytesIO(b'<html><script>alert(1)</script></html>'), 'bad.html'),
        }, content_type='multipart/form-data')
        self.assertEqual(res_sds.status_code, 400)

    def test_04_backups_blocks_windows_drive_relative_path(self):
        self.assertIsNone(routes_backups._resolve_safe_backup_path('C:database.db'))
        self.assertIsNone(routes_backups._resolve_safe_backup_path('../database.db'))
        self.assertIsNone(routes_backups._resolve_safe_backup_path('..\\database.db'))
        self.assertIsNotNone(routes_backups._resolve_safe_backup_path('database_backup_20261119_120000.db'))

    def test_05_admin_protected_routes_require_auth_while_floor_stays_open(self):
        # Unauthenticated calls to protected config/sync/delete endpoints must return 401
        protected_post_endpoints = [
            ('/api/reports/cap_config', {'annual_cap': 999999}),
            ('/api/tonnage/sync_report', {'report_path': '\\\\evil\\share\\x.xlsx'}),
            ('/api/safety/sds/sync_lab', {}),
            ('/api/safety/sds/import_i_drive', {}),
            ('/api/profile/delete', {'profile_number': 'NONEXISTENT'}),
            ('/api/waste_acceptance/log/delete', {'id': 999999}),
            ('/api/stu/vpi_disposals/delete_batch', {'batch_id': 'NOPE'}),
            ('/api/stu/put_piles/delete', {'pile_id': 999999}),
            ('/api/stu/put_piles/undo_green_map', {'snapshot_id': 999999}),
            ('/api/stu/clear_load', {'job_id': 'J1', 'action': 'delete'}),
        ]
        for url, payload in protected_post_endpoints:
            res = self.client.post(url, json=payload)
            self.assertEqual(res.status_code, 401, f"Expected 401 for unauthenticated POST {url}")
            body = res.get_json()
            self.assertEqual(body.get('login_url'), '/admin/login')

        # /api/send_las_digest must reject GET (405)
        self.assertEqual(self.client.get('/api/send_las_digest').status_code, 405)

        # Custom email recipient override requires Admin auth (401)
        res_custom_eod = self.client.post('/api/eod_digest/send', json={
            'date': '2026-11-19',
            'recipient': 'attacker@external.example',
        })
        self.assertEqual(res_custom_eod.status_code, 401)

        # Default-recipient floor EOD digest send stays password-free (200)
        with patch('routes_reports.generate_and_send_las_digest', return_value=True):
            res_default_eod = self.client.post('/api/eod_digest/send', json={'date': '2026-11-19'})
            self.assertEqual(res_default_eod.status_code, 200)

        # Floor archive (non-delete) on /api/stu/clear_load stays password-free (200)
        res_archive = self.client.post('/api/stu/clear_load', json={'job_id': 'NOPE', 'action': 'archive'})
        self.assertEqual(res_archive.status_code, 200)

        # Authenticated Admin is still blocked from supplying arbitrary report_path (400)
        with self.client.session_transaction() as sess:
            sess['admin_logged_in'] = True
        res_bad_path = self.client.post('/api/tonnage/sync_report', json={'report_path': 'C:\\Windows\\win.ini'})
        self.assertEqual(res_bad_path.status_code, 400)

    def test_06_open_redirect_backslash_and_login_rate_limit(self):
        self.assertFalse(routes_admin._is_safe_next_url('/\\evil.com'))
        self.assertFalse(routes_admin._is_safe_next_url('//evil.com'))
        self.assertTrue(routes_admin._is_safe_next_url('/admin?tab=backups'))
        self.assertFalse(routes_backups._is_safe_redirect_url('/\\evil.com'))

        # Trigger 10 failed attempts -> 11th must return 429
        for _ in range(10):
            r = self.client.post('/admin/login', data={'password': 'wrong-password'})
            self.assertEqual(r.status_code, 200)
        r_limited = self.client.post('/admin/login', data={'password': 'wrong-password'})
        self.assertEqual(r_limited.status_code, 429)

    def test_07_security_headers_and_email_escaping(self):
        res = self.client.get('/')
        self.assertEqual(res.headers.get('X-Content-Type-Options'), 'nosniff')
        self.assertEqual(app.config.get('SESSION_COOKIE_HTTPONLY'), True)
        self.assertEqual(app.config.get('SESSION_COOKIE_SAMESITE'), 'Lax')
        self.assertEqual(app.config.get('MAX_CONTENT_LENGTH'), 32 * 1024 * 1024)

        # SMTP header CR/LF sanitization
        self.assertNotIn('\r', email_utils._sanitize_header_value('Hello\r\nBcc: evil@x.com'))
        self.assertNotIn('\n', email_utils._sanitize_header_value('Hello\nBcc: evil@x.com'))

        # HTML escaping inside build_eod_digest_html
        metrics_stub = {
            'target_date': '2026-11-19', 'total_received_loads': 1, 'total_scheduled_loads': 1,
            'total_site_tons': 10.0, 'void_count': 0, 'u35_tons': 10.0, 'u35_loads': 1,
            'u35_bulk_tons': 10.0, 'u35_bulk_loads': 1, 'vpi_total_est_tons': 0.0,
            'vpi_drum_count': 0, 'vpi_put_pile_count': 0, 'u31_gallons': 0.0, 'u31_tons': 0.0,
            'u31_loads': 0, 'u31_avg_sg': 1.0, 'stu_tons': 0.0, 'stu_loads': 0,
            'month_name': 'November', 'remaining_months': 2, 'mtd_u35_tons': 10.0,
            'month_safe_target': 1000.0, 'monthly_budget': 1000.0, 'month_pct': 1.0, 'mtd_pct': 1.0,
            'month_remaining': 990.0, 'mtd_remaining': 990.0, 'daily_safe_pace': 500.0,
            'today_pace_diff': -490.0, 'remaining_operating_days': 25, 'workweek_label': '5-Day',
            'ytd_u35_tons': 300010.0, 'ytd_cap_pct': 85.2, 'annual_cap': 352100.0,
            'ytd_cap_remaining': 52090.0, 'q4_u35_tons': 10.0, 'q4_initial_cap': 51957.23,
            'q4_burned_pct': 0.0, 'u35_weighted_voc_ppm': 0.0, 'u35_voc_tons': 0.0,
            'u35_voc_loads': 0, 'u35_non_voc_tons': 10.0, 'u35_non_voc_loads': 1,
            'top_voc_drivers': [],
            'profile_summary': [{
                'profile_number': '<script>x</script>', 'generator': '<img src=x onerror=alert(1)>',
                'win_code': 'CBP', 'loads': 1, 'total_tons': 10.0, 'u35_tons': 10.0,
                'gallons': 0.0, 'avg_voc_ppm': 0.0,
            }],
            'received_untested': [], 'scheduled_unreceived': [],
        }
        _, html_body, _ = email_utils.build_eod_digest_html('2026-11-19', metrics=metrics_stub)
        self.assertNotIn('<script>x</script>', html_body)
        self.assertIn('&lt;script&gt;x&lt;/script&gt;', html_body)


if __name__ == '__main__':
    unittest.main()
