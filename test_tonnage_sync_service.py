import unittest
import sqlite3
import os
from contextlib import closing
from app import app
from tonnage_services import sync_tonnage_from_excel_report, DEFAULT_TONNAGE_REPORT_PATH
from email_utils import compute_daily_eod_metrics

class TestTonnageSyncService(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()

    def test_sync_from_excel_report(self):
        """Verify synchronization of baseline actuals and STU drum records from official 2026 Tonnage Report."""
        if not os.path.exists(DEFAULT_TONNAGE_REPORT_PATH):
            self.skipTest("Tonnage report file not accessible on current environment.")

        summary = sync_tonnage_from_excel_report()
        self.assertTrue(summary['success'])
        self.assertEqual(summary['annual_cap'], 352100.0)
        self.assertEqual(summary['q1_q3_actual'], 300142.77)
        self.assertEqual(summary['q4_initial_cap_space'], 51957.23)
        self.assertGreater(summary['total_stu_records'], 100)
        self.assertEqual(summary['total_stu_tons'], 3965.73)
        self.assertEqual(summary['monthly_stu_totals']['OCT'], 565.41)
        self.assertEqual(summary['monthly_stu_totals']['NOV'], 46.38)

    def test_api_sync_tonnage_endpoint(self):
        """Verify POST /api/tonnage/sync_report returns 200 OK and updated metrics."""
        if not os.path.exists(DEFAULT_TONNAGE_REPORT_PATH):
            self.skipTest("Tonnage report file not accessible on current environment.")

        with self.client.session_transaction() as sess:
            sess['admin_logged_in'] = True
        res = self.client.post('/api/tonnage/sync_report', json={'date': '2026-11-06'})
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertTrue(data['success'])
        self.assertIn('summary', data)
        self.assertIn('metrics', data)
        m = data['metrics']
        self.assertEqual(m['annual_cap'], 352100.0)
        self.assertEqual(m['q1_q3_actual'], 300142.77)
        self.assertEqual(m['ytd_cap_remaining'], round(352100.0 - m['ytd_u35_tons'], 2))

    def test_auto_sync_persists_mtime_in_config_val_and_skips_unchanged(self):
        """Verify auto_sync_tonnage_report_if_modified uses config_val/description without schema errors."""
        if not os.path.exists(DEFAULT_TONNAGE_REPORT_PATH):
            self.skipTest("Tonnage report file not accessible on current environment.")

        from tonnage_services import auto_sync_tonnage_report_if_modified
        from database import get_db_connection

        with closing(get_db_connection()) as conn:
            conn.execute("DELETE FROM tonnage_q4_config WHERE config_key = 'last_report_mtime'")
            conn.commit()
            res1 = auto_sync_tonnage_report_if_modified(DEFAULT_TONNAGE_REPORT_PATH, conn=conn)
            self.assertTrue(res1.get('success'))
            self.assertTrue(res1.get('synced'))
            row = conn.execute(
                "SELECT config_val, description FROM tonnage_q4_config WHERE config_key = 'last_report_mtime'"
            ).fetchone()
            self.assertIsNotNone(row)
            self.assertGreater(float(row['config_val']), 0.0)

            res2 = auto_sync_tonnage_report_if_modified(DEFAULT_TONNAGE_REPORT_PATH, conn=conn)
            self.assertFalse(res2.get('synced', True))
            self.assertEqual(res2.get('reason'), 'up_to_date')

if __name__ == '__main__':
    unittest.main()
