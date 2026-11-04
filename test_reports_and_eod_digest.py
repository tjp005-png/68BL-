import os
import tempfile
import unittest
from contextlib import closing

class TestReportsAndEodDigest(unittest.TestCase):
    TEST_DATE = '2099-11-04'

    @classmethod
    def setUpClass(cls):
        cls.tmp_dir = tempfile.TemporaryDirectory()
        cls.db_path = os.path.join(cls.tmp_dir.name, 'test_reports_eod_unit.db')
        cls.prev_env_db = os.environ.get('DB_PATH')
        os.environ['DB_PATH'] = cls.db_path
        os.environ['PORT'] = '5098'

        import shared_state
        cls.prev_shared_db = shared_state.DB_PATH
        shared_state.DB_PATH = cls.db_path

        import app as flask_app
        flask_app.upgrade_db()
        cls.app = flask_app.app

    @classmethod
    def tearDownClass(cls):
        import shared_state
        shared_state.DB_PATH = cls.prev_shared_db
        if cls.prev_env_db is None:
            os.environ.pop('DB_PATH', None)
        else:
            os.environ['DB_PATH'] = cls.prev_env_db
        try:
            cls.tmp_dir.cleanup()
        except Exception:
            pass

    def setUp(self):
        from database import get_db_connection
        self.client = self.app.test_client()

        with closing(get_db_connection()) as conn:
            # Clean up test rows
            conn.execute("DELETE FROM profiles WHERE profile_number LIKE 'TEST-%'")
            conn.execute("DELETE FROM daily_schedule WHERE schedule_date = ?", (self.TEST_DATE,))
            conn.execute("DELETE FROM truck_logs WHERE date_received = ?", (self.TEST_DATE,))

            # 1. Seed profiles
            conn.execute('''
                INSERT INTO profiles (profile_number, generator, win_code, voc_percentage, status, expiration_date)
                VALUES ('TEST-U35-VOC', 'TESORO REFINING', 'CBP', 200.0, 'ACTIVE', '2099-12-31')
            ''')
            conn.execute('''
                INSERT INTO profiles (profile_number, generator, win_code, voc_percentage, status, expiration_date)
                VALUES ('TEST-U35-NONVOC', 'CH LOGISTICS', 'CBP', 0.0, 'ACTIVE', '2099-12-31')
            ''')
            conn.execute('''
                INSERT INTO profiles (profile_number, generator, win_code, voc_percentage, status, expiration_date)
                VALUES ('TEST-U31-LIQ', 'BAKERSFIELD WATER', 'CBPS', 0.0, 'ACTIVE', '2099-12-31')
            ''')
            conn.execute('''
                INSERT INTO profiles (profile_number, generator, win_code, voc_percentage, status, expiration_date)
                VALUES ('TEST-STU-BAY', 'VALLEY SOILS', 'CCS', 0.0, 'ACTIVE', '2099-12-31')
            ''')

            # 2. Seed daily_schedule
            conn.execute('''
                INSERT INTO daily_schedule (schedule_date, start_time, end_time, profile_number, load_count, generator, routing_code)
                VALUES (?, '08:00', '09:00', 'TEST-U35-VOC', 2, 'TESORO REFINING', 'CBP')
            ''', (self.TEST_DATE,))
            conn.execute('''
                INSERT INTO daily_schedule (schedule_date, start_time, end_time, profile_number, load_count, generator, routing_code)
                VALUES (?, '09:00', '10:00', 'TEST-U31-LIQ', 1, 'BAKERSFIELD WATER', 'CBPS')
            ''', (self.TEST_DATE,))

            # 3. Seed truck_logs
            # Unit 35 VOC Load: 50,000 lbs = 25.0 Tons, measured VOC = 200.0 ppm
            conn.execute('''
                INSERT INTO truck_logs (date_received, load_number, manifest_number, profile_number, gross_weight, exit_weight, net_weight, cell_location, measured_voc, test_status)
                VALUES (?, '1', 'MNF001', 'TEST-U35-VOC', 85000, 35000, 50000, '35A', 200.0, 'COMPLETED')
            ''', (self.TEST_DATE,))

            # Unit 35 Non-VOC Load: 40,000 lbs = 20.0 Tons, measured VOC = 0.0 ppm
            conn.execute('''
                INSERT INTO truck_logs (date_received, load_number, manifest_number, profile_number, gross_weight, exit_weight, net_weight, cell_location, measured_voc, test_status)
                VALUES (?, '2', 'MNF002', 'TEST-U35-NONVOC', 75000, 35000, 40000, '35B', 0.0, 'COMPLETED')
            ''', (self.TEST_DATE,))

            # Unit 31 Pond Load: 40,000 lbs = 20.0 Tons, SG = 1.25 -> Gal = 40000 / (1.25 * 8.33) = ~3841.5 gal
            conn.execute('''
                INSERT INTO truck_logs (date_received, load_number, manifest_number, profile_number, gross_weight, exit_weight, net_weight, cell_location, specific_gravity, test_status)
                VALUES (?, '3', 'MNF003', 'TEST-U31-LIQ', 65000, 25000, 40000, '31', 1.25, 'COMPLETED')
            ''', (self.TEST_DATE,))

            # STU Treatment Bay Load: 30,000 lbs = 15.0 Tons
            conn.execute('''
                INSERT INTO truck_logs (date_received, load_number, manifest_number, profile_number, gross_weight, exit_weight, net_weight, cell_location, test_status)
                VALUES (?, '4', 'MNF004', 'TEST-STU-BAY', 65000, 35000, 30000, '34STU', 'COMPLETED')
            ''', (self.TEST_DATE,))

            # Voided ticket: Should be ignored in active tonnage calculations
            conn.execute('''
                INSERT INTO truck_logs (date_received, load_number, manifest_number, profile_number, gross_weight, exit_weight, net_weight, cell_location, test_status)
                VALUES (?, '5', 'MNF005', 'TEST-U35-VOC', 0, 0, 0, '35A', 'VOID')
            ''', (self.TEST_DATE,))

            conn.commit()

    def test_compute_daily_eod_metrics(self):
        from database import get_db_connection
        from email_utils import compute_daily_eod_metrics

        with closing(get_db_connection()) as conn:
            m = compute_daily_eod_metrics(conn, self.TEST_DATE)

        # 1. Multi-unit volumes
        self.assertEqual(m['total_received_loads'], 4)
        self.assertEqual(m['void_count'], 1)
        self.assertEqual(m['u35_loads'], 2)
        self.assertEqual(m['u35_tons'], 45.0)

        self.assertEqual(m['u31_loads'], 1)
        self.assertEqual(m['u31_tons'], 20.0)
        self.assertAlmostEqual(m['u31_gallons'], 3841.5, delta=1.0)
        self.assertEqual(m['u31_avg_sg'], 1.25)

        self.assertEqual(m['stu_loads'], 1)
        self.assertEqual(m['stu_tons'], 15.0)
        self.assertEqual(m['total_site_tons'], 80.0)

        # 2. Unit 35 VOC compliance
        # (25 tons * 200 ppm + 20 tons * 0 ppm) / 45 tons = 5000 / 45 = 111.11 ppm
        self.assertEqual(m['u35_weighted_voc_ppm'], 111.11)
        self.assertEqual(m['u35_voc_tons'], 25.0)
        self.assertEqual(m['u35_voc_loads'], 1)
        self.assertEqual(m['u35_non_voc_tons'], 20.0)
        self.assertEqual(m['u35_non_voc_loads'], 1)

        # 3. Top VOC drivers
        self.assertEqual(len(m['top_voc_drivers']), 1)
        top = m['top_voc_drivers'][0]
        self.assertEqual(top['profile_number'], 'TEST-U35-VOC')
        self.assertEqual(top['share_pct'], 100.0)
        self.assertEqual(top['avg_voc_ppm'], 200.0)

        # 4. Permit Cap Burndown, Safe Daily Pace & Annual Cap Space
        self.assertGreaterEqual(m['ytd_u35_tons'], 298962.68)
        self.assertEqual(m['annual_cap'], 352100.0)
        self.assertAlmostEqual(m['ytd_u35_tons'] + m['ytd_cap_remaining'], 352100.0, places=1)
        self.assertIn('month_safe_target', m)
        self.assertGreater(m['month_safe_target'], 0)
        self.assertIn('daily_safe_pace', m)
        self.assertGreater(m['daily_safe_pace'], 0)
        self.assertIn('remaining_operating_days', m)
        self.assertGreater(m['remaining_operating_days'], 0)

        # 5. Historical trend list
        self.assertIsInstance(m['historical_trend'], list)
        self.assertGreater(len(m['historical_trend']), 0)

    def test_build_eod_digest_html(self):
        from email_utils import build_eod_digest_html

        subject, html, m = build_eod_digest_html(self.TEST_DATE)
        self.assertIn('[EOD REPORT]', subject)
        self.assertIn(self.TEST_DATE, subject)
        self.assertIn('80.00 Tons', subject)
        self.assertIn('111.11 ppm', subject)

        # Check all 5 HTML sections
        self.assertIn('1. 🚛 Daily Operations & Multi-Unit Volume', html)
        self.assertIn('2. 📈 Permit Cap Burndown', html)
        self.assertIn('3. 🧪 Unit 35 VOC Compliance & Drivers', html)
        self.assertIn('4. 📋 Daily Profile Receipt Summary', html)
        self.assertIn('5. ⚠️ Daily LAS Summary & Action Items', html)

        # Check specific values
        self.assertIn('352,100', html)
        self.assertIn('TEST-U35-VOC', html)
        self.assertIn('Unit 31 Pond Liquids', html)
        self.assertIn('3,842', html)  # Formatted gallons (~3,842 gal)
        self.assertIn('Daily Safe Pace', html)

    def test_reports_route_rendering(self):
        res = self.client.get(f'/reports?date={self.TEST_DATE}')
        self.assertEqual(res.status_code, 200)
        text = res.get_data(as_text=True)

        # Executive KPI dashboard
        self.assertIn('Daily Yellow Ticket Operations & Historical Compliance Dashboard', text)
        self.assertIn('Unit 35 Landfill', text)
        self.assertIn('Unit 31 Pond Liquids', text)
        self.assertIn('STU / Treatment Bays', text)
        self.assertIn('Top VOC Drivers Today', text)
        self.assertIn('Allowable Daily Safe Pace', text)
        self.assertIn('Cap Allocation', text)
        self.assertIn('Q4 & Annual Permit Cap', text)

        # Profile History & Details modal and buttons
        self.assertIn('openProfileHistoryModal', text)
        self.assertIn('id="profileHistoryModal"', text)
        self.assertIn('📜 History', text)

        # EOD email modal and buttons
        self.assertIn('openEodEmailModal', text)
        self.assertIn('id="eodEmailModal"', text)
        self.assertIn('📧 EOD Summary Email', text)

        # Chart canvases
        self.assertIn('chartHistoricalTrend', text)
        self.assertIn('chartVocDrivers', text)

    def test_eod_digest_preview_api(self):
        res = self.client.get(f'/api/eod_digest/preview?date={self.TEST_DATE}')
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertTrue(data['success'])
        self.assertEqual(data['date'], self.TEST_DATE)
        self.assertIn('[EOD REPORT]', data['subject'])
        self.assertIn('Clean Harbors Buttonwillow', data['html'])
        self.assertIn('metrics', data)
        self.assertEqual(data['metrics']['total_site_tons'], 80.0)

    def test_eod_digest_send_api(self):
        from unittest.mock import patch
        with patch('routes_reports.generate_and_send_las_digest', return_value=True):
            res = self.client.post('/api/eod_digest/send', json={
                'date': self.TEST_DATE,
                'recipient': 'test.recipient@cleanharbors.com'
            })
            self.assertEqual(res.status_code, 200)
            data = res.get_json()
            self.assertTrue(data['success'])
            self.assertIn('recipient', data)
            self.assertEqual(data['recipient'], 'test.recipient@cleanharbors.com')

    def test_profile_history_api(self):
        res = self.client.get('/api/profile/TEST-U35-VOC/history')
        self.assertEqual(res.status_code, 200)
        loads = res.get_json()
        self.assertIsInstance(loads, list)
        self.assertGreaterEqual(len(loads), 1)
        self.assertEqual(loads[0]['job_id'], '1')
        self.assertEqual(loads[0]['manifest'], 'MNF001')
        self.assertEqual(loads[0]['weight'], 50000.0)

    def test_yellow_entry_eod_button(self):
        res = self.client.get(f'/yellow_entry?date={self.TEST_DATE}')
        self.assertEqual(res.status_code, 200)
        text = res.get_data(as_text=True)
        self.assertIn('📧 EOD Summary Email', text)
        self.assertIn('openEodEmailModal', text)
        self.assertIn('id="eodEmailModal"', text)

if __name__ == '__main__':
    unittest.main()
