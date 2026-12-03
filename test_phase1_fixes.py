"""Regression tests for Phase 1 Audit Fixes (Operational, Safety & Compliance)."""

import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from unittest.mock import patch

import shared_state
from app import app
from database import get_db_connection
from migrations import upgrade_db
import domain_metrics
import compliance_services
import stu_services
import profile_services
import admin_services
import routes_backups
import excel_exports


class TestPhase1Fixes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp_dir = tempfile.TemporaryDirectory()
        cls.test_db = os.path.join(cls.tmp_dir.name, 'phase1_test.db')
        cls.orig_db = shared_state.DB_PATH
        shared_state.DB_PATH = cls.test_db
        upgrade_db()
        app.testing = True
        cls.client = app.test_client()

    @classmethod
    def tearDownClass(cls):
        shared_state.DB_PATH = cls.orig_db
        cls.tmp_dir.cleanup()

    def test_01_domain_metrics_weights_and_holidays(self):
        # Open truck (WEIGHED IN) or missing exit_weight must NEVER count full gross weight
        self.assertEqual(domain_metrics.compute_ticket_tons_and_lbs(0, 64000, None, 'WEIGHED IN'), (0.0, 0.0))
        self.assertEqual(domain_metrics.compute_ticket_tons_and_lbs(None, 64000, 0, 'PENDING'), (0.0, 0.0))
        self.assertEqual(domain_metrics.compute_ticket_tons_and_lbs(20.0, 64000, 24000, 'VOID'), (0.0, 0.0))
        self.assertEqual(domain_metrics.compute_ticket_tons_and_lbs(20.0, 64000, 24000, 'REJECTED'), (0.0, 0.0))
        # Valid lbs (>500) -> tons conversion
        self.assertEqual(domain_metrics.compute_ticket_tons_and_lbs(40000.0, 64000, 24000, 'COMPLETED'), (20.0, 40000.0))
        # Valid net tons
        self.assertEqual(domain_metrics.compute_ticket_tons_and_lbs(18.5, 0, 0, 'COMPLETED'), (18.5, 37000.0))
        # Gross - exit when both present
        self.assertEqual(domain_metrics.compute_ticket_tons_and_lbs(0, 64000, 24000, 'COMPLETED'), (20.0, 40000.0))

        # Algorithmic facility holidays for 2026 & 2027
        h26 = domain_metrics.get_facility_holidays(2026)
        self.assertIn('2026-05-25', h26)  # Memorial Day 2026
        self.assertIn('2026-09-07', h26)  # Labor Day 2026
        self.assertIn('2026-11-26', h26)  # Thanksgiving 2026
        h27 = domain_metrics.get_facility_holidays(2027)
        self.assertIn('2027-05-31', h27)  # Memorial Day 2027
        self.assertIn('2027-09-06', h27)  # Labor Day 2027
        self.assertIn('2027-11-25', h27)  # Thanksgiving 2027

        # Sheet title sanitization & formula neutralization
        self.assertEqual(domain_metrics.sanitize_excel_sheet_title('WVI CH/12:34?*[]' + 'X' * 30), 'WVI CH_12_34____' + 'X' * 15)
        self.assertEqual(domain_metrics.neutralize_excel_formula('=CMD()'), "'=CMD()")
        self.assertEqual(domain_metrics.neutralize_excel_formula('-12.5'), '-12.5')
        self.assertEqual(domain_metrics.neutralize_excel_formula('Normal text'), 'Normal text')

    def test_02_subpart_cc_watchlist_excludes_non_voc_and_cnia(self):
        with closing(get_db_connection()) as conn:
            conn.execute("DELETE FROM compliance_tracker")
            conn.execute("DELETE FROM profiles")
            conn.execute("INSERT INTO profiles (profile_number, status, voc_percentage) VALUES ('LOWVOC1', 'ACTIVE', 0.0)")
            conn.execute("INSERT INTO profiles (profile_number, status, voc_percentage) VALUES ('HIGHVOC1', 'ACTIVE', 250.0)")
            conn.execute("INSERT INTO profiles (profile_number, status, voc_percentage) VALUES ('BL-CNIA', 'ACTIVE', 0.0)")
            conn.execute("INSERT INTO compliance_tracker (profile, last_voc_test_date, drums_since_last_test) VALUES ('LOWVOC1', '2026-10-01', 42)")
            conn.execute("INSERT INTO compliance_tracker (profile, last_voc_test_date, drums_since_last_test) VALUES ('BL-CNIA', '2026-10-01', 321)")
            conn.execute("INSERT INTO compliance_tracker (profile, last_voc_test_date, drums_since_last_test) VALUES ('HIGHVOC1', '2026-10-01', 11)")
            conn.execute("INSERT INTO compliance_tracker (profile, last_voc_test_date, drums_since_last_test) VALUES ('UNKNOWNVOC', '2026-10-01', 9)")
            conn.commit()

            wl = compliance_services.get_operational_watchlist(conn)
            flagged_profiles = {item['profile'] for item in wl['batch_10_queue']}
            self.assertNotIn('LOWVOC1', flagged_profiles)
            self.assertNotIn('BL-CNIA', flagged_profiles)
            self.assertIn('HIGHVOC1', flagged_profiles)
            self.assertIn('UNKNOWNVOC', flagged_profiles)

            # Evaluating a low-VOC drum must keep drums_since_last_test at 0 (not increment forever)
            trig = stu_services.evaluate_and_update_voc_requirement(conn, 'LOWVOC1', 'D1', 'M1', 'VALID', commit_audit=True)
            self.assertEqual(trig, 'FingerPrint')
            cnt = conn.execute("SELECT drums_since_last_test FROM compliance_tracker WHERE profile = 'LOWVOC1'").fetchone()[0]
            self.assertEqual(cnt, 0)

    def test_03_weather_api_offline_fallback_never_fabricates_72f(self):
        import app as app_mod
        with app_mod._WEATHER_CACHE_LOCK:
            app_mod._WEATHER_CACHE['ts'] = 0.0
            app_mod._WEATHER_CACHE['payload'] = None

        with patch('app._fetch_open_meteo_buttonwillow', side_effect=OSError('LAN offline')):
            res = self.client.get('/api/weather/buttonwillow')
            self.assertEqual(res.status_code, 200)
            data = res.get_json()
            self.assertFalse(data['ok'])
            self.assertTrue(data['offline'])

        # Home template must NOT contain fake 72°F fallback
        home_html = self.client.get('/').get_data(as_text=True)
        self.assertNotIn("temp.innerHTML = '72&deg;F'", home_html)
        self.assertIn('/api/weather/buttonwillow', home_html)
        self.assertIn('WEATHER OFFLINE', home_html)

    def test_04_backup_scheduler_starts_in_non_debug_mode(self):
        class DummyApp:
            debug = False
            _background_scheduler_started = False

        dummy = DummyApp()
        with patch.dict(os.environ, {'FLASK_DEBUG': '0'}, clear=False):
            os.environ.pop('WERKZEUG_RUN_MAIN', None)
            with patch('threading.Thread') as mock_thread:
                routes_backups.start_backup_scheduler(dummy)
                self.assertTrue(dummy._background_scheduler_started)
                mock_thread.return_value.start.assert_called_once()

    def test_05_templates_polling_fix_and_yellow_entry_eod_endpoints(self):
        with open('templates/approvals.html', 'r', encoding='utf-8') as f:
            approvals_src = f.read()
        self.assertIn('valSec * 1000', approvals_src)

        with open('templates/yellow_entry.html', 'r', encoding='utf-8') as f:
            yellow_src = f.read()
        self.assertNotIn('/api/eod_email_preview', yellow_src)
        self.assertNotIn('/api/send_eod_email', yellow_src)
        self.assertIn('/api/eod_digest/preview', yellow_src)
        self.assertIn('/api/eod_digest/send', yellow_src)
        self.assertNotIn('flatpickr.min.css', yellow_src)

    def test_06_receiving_validation_redirect_and_reject_none_safe(self):
        # Negative gross weight triggers ValidationError -> must redirect to /receiving (302), NOT 500 BuildError
        res = self.client.post('/submit_truck', data={
            'profile_number': 'TESTP1',
            'manifest_number': 'MAN1',
            'load_number': '1',
            'gross_weight': '-50',
        })
        self.assertEqual(res.status_code, 302)
        self.assertIn('/receiving', res.location)

        # Reject without rejection_reason must not crash with AttributeError
        res2 = self.client.post('/reject_truck', data={'log_id': '999999'})
        self.assertEqual(res2.status_code, 302)

    def test_07_copy_schedule_day_series_id_per_profile(self):
        with closing(get_db_connection()) as conn:
            conn.execute("DELETE FROM daily_schedule")
            conn.execute(
                "INSERT INTO daily_schedule (schedule_date, profile_number, load_count) VALUES ('2026-11-10', 'PROFA', 2)"
            )
            id_a = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            conn.execute(
                "INSERT INTO daily_schedule (schedule_date, profile_number, load_count) VALUES ('2026-11-10', 'PROFB', 3)"
            )
            id_b = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            conn.commit()

        res = self.client.post('/api/copy_schedule_day', json={
            'source_ids': [id_a, id_b],
            'target_dates': ['2026-11-11', '2026-11-12'],
        })
        self.assertEqual(res.status_code, 200)
        with closing(get_db_connection()) as conn:
            rows_a = conn.execute("SELECT series_id FROM daily_schedule WHERE profile_number = 'PROFA' AND schedule_date IN ('2026-11-11', '2026-11-12')").fetchall()
            rows_b = conn.execute("SELECT series_id FROM daily_schedule WHERE profile_number = 'PROFB' AND schedule_date IN ('2026-11-11', '2026-11-12')").fetchall()
        self.assertEqual(len(rows_a), 2)
        self.assertEqual(len(rows_b), 2)
        # Same profile shares one series_id across target dates
        self.assertEqual(rows_a[0][0], rows_a[1][0])
        self.assertEqual(rows_b[0][0], rows_b[1][0])
        # Distinct profiles MUST NOT share a series_id
        self.assertNotEqual(rows_a[0][0], rows_b[0][0])

    def test_08_profile_w_color_and_sulfide_t_table(self):
        with closing(get_db_connection()) as conn:
            conn.execute("DELETE FROM profiles WHERE profile_number = 'P_COLOR_1'")
            conn.execute("DELETE FROM profile_wvi WHERE profile = 'P_COLOR_1'")
            conn.execute("INSERT INTO profiles (profile_number, status, is_user_modified) VALUES ('P_COLOR_1', 'ACTIVE', 0)")
            conn.execute("INSERT INTO profile_wvi (profile, color, is_synced) VALUES ('P_COLOR_1', 'Amber Brown', 1)")
            conn.commit()
            merged = profile_services.get_merged_profile_data(conn, 'P_COLOR_1')
        self.assertEqual(merged['color'], 'Amber Brown')

        # df=22 should interpolate between df=20 (1.325) and df=25 (1.316), NOT fall back to 1.476
        t22 = profile_services._lookup_t_90(22)
        self.assertLess(t22, 1.325)
        self.assertGreater(t22, 1.316)
        self.assertEqual(profile_services._lookup_t_90(200), 1.282)

    def test_09_delete_last_safety_bulletin_clears_legacy_setting(self):
        with closing(get_db_connection()) as conn:
            conn.execute("DELETE FROM safety_bulletins")
            conn.commit()
            b = admin_services.upsert_safety_bulletin(conn, {'title': 'Test', 'message': 'Temporary alert message'})
            val_before = conn.execute("SELECT value FROM app_settings WHERE key = 'shift_safety_bulletin'").fetchone()[0]
            self.assertEqual(val_before, 'Temporary alert message')
            admin_services.delete_safety_bulletin(conn, b['id'])
            val_after = conn.execute("SELECT value FROM app_settings WHERE key = 'shift_safety_bulletin'").fetchone()[0]
            self.assertEqual(val_after, '')

    def test_10_compliance_excel_bad_date_returns_400(self):
        res = self.client.get('/api/compliance/export_excel?start_date=not-a-date&end_date=2026-11-19')
        self.assertEqual(res.status_code, 400)


if __name__ == '__main__':
    unittest.main()
