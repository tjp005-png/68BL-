"""
Automated unit and integration test suite for Schedule Estimated Tonnage feature.
Tests:
- Historical tonnage computation from truck_logs and drum_inventory
- Schedule portal rendering of actual vs. estimated tonnages
- Inline editing of est_tons_per_load
- Add and Edit schedule routes handling est_tons_per_load
- /api/get_profile_details returning historical load stats and estimates
"""
import unittest
import sqlite3
import json
import os
import shutil
from datetime import datetime

# Set test environment
os.environ['TESTING'] = 'True'

import shared_state
from app import app
from schedule_utils import get_profile_historical_tonnage_map

class TestScheduleEstimatedTonnage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.orig_db_path = shared_state.DB_PATH
        cls.test_db_path = 'test_est_tonnage.db'
        if os.path.exists(cls.test_db_path):
            os.remove(cls.test_db_path)
        
        # Copy schema/data from test_database.db if exists, otherwise create
        if os.path.exists('test_database.db'):
            shutil.copy('test_database.db', cls.test_db_path)
        else:
            conn = sqlite3.connect(cls.test_db_path)
            conn.close()

        os.environ['DB_PATH'] = os.path.abspath(cls.test_db_path)
        shared_state.DB_PATH = os.path.abspath(cls.test_db_path)
        app.config['DATABASE'] = os.path.abspath(cls.test_db_path)
        app.config['TESTING'] = True
        cls.client = app.test_client()

        # Seed specific test profiles, logs, and schedule entries
        conn = sqlite3.connect(cls.test_db_path)
        c = conn.cursor()

        # Ensure tables have est_tons_per_load column
        for tbl in ['profiles', 'daily_schedule']:
            cols = [info[1] for info in c.execute(f"PRAGMA table_info({tbl})").fetchall()]
            if 'est_tons_per_load' not in cols:
                c.execute(f"ALTER TABLE {tbl} ADD COLUMN est_tons_per_load REAL")

        # 1. Profile with real truck_logs history: TESTHIST01
        c.execute("DELETE FROM profiles WHERE profile_number = 'TESTHIST01'")
        c.execute("""
            INSERT INTO profiles (profile_number, generator, win_code, status, voc_percentage, is_user_modified)
            VALUES ('TESTHIST01', 'Test Generator Hist', 'CNIA', 'ACTIVE', '10', 1)
        """)

        # Add truck logs with various weights (some tons < 500, some lbs > 500)
        c.execute("DELETE FROM truck_logs WHERE profile_number = 'TESTHIST01'")
        # Ticket 1: 18.5 tons directly
        c.execute("""
            INSERT INTO truck_logs (manifest_number, profile_number, net_weight, date_received)
            VALUES ('M1001', 'TESTHIST01', 18.5, '2026-11-01')
        """)
        # Ticket 2: 41,000 lbs (20.5 tons)
        c.execute("""
            INSERT INTO truck_logs (manifest_number, profile_number, net_weight, date_received)
            VALUES ('M1002', 'TESTHIST01', 41000.0, '2026-11-02')
        """)
        # Ticket 3: 39,000 lbs (19.5 tons)
        c.execute("""
            INSERT INTO truck_logs (manifest_number, profile_number, net_weight, date_received)
            VALUES ('M1003', 'TESTHIST01', 39000.0, '2026-11-03')
        """)
        # Expected average = (18.5 + 20.5 + 19.5) / 3 = 19.5 tons/load

        # 2. Brand new profile: TESTNEW01 (0 history, no fallback)
        c.execute("DELETE FROM profiles WHERE profile_number = 'TESTNEW01'")
        c.execute("""
            INSERT INTO profiles (profile_number, generator, win_code, status, voc_percentage, is_user_modified)
            VALUES ('TESTNEW01', 'Test Generator New', 'CNIA', 'ACTIVE', '0', 1)
        """)
        c.execute("DELETE FROM truck_logs WHERE profile_number = 'TESTNEW01'")

        # 3. Profile with saved fallback: TESTFALLBACK01 (0 truck logs, but has profiles.est_tons_per_load = 22.0)
        c.execute("DELETE FROM profiles WHERE profile_number = 'TESTFALLBACK01'")
        c.execute("""
            INSERT INTO profiles (profile_number, generator, win_code, status, voc_percentage, est_tons_per_load, is_user_modified)
            VALUES ('TESTFALLBACK01', 'Test Fallback Gen', 'CNIA', 'ACTIVE', '5', 22.0, 1)
        """)
        c.execute("DELETE FROM truck_logs WHERE profile_number = 'TESTFALLBACK01'")

        # 4. Schedule rows for test date '2026-12-15'
        c.execute("DELETE FROM daily_schedule WHERE schedule_date = '2026-12-15'")
        
        # Row 1: TESTHIST01 with 2 scheduled loads, 0 received, no row manual override -> should use history (19.5 t/ld -> 39.0 t)
        c.execute("""
            INSERT INTO daily_schedule (schedule_date, profile_number, generator, load_count, routing_code, voc_level, scheduler_initials, order_index)
            VALUES ('2026-12-15', 'TESTHIST01', 'Test Generator Hist', 2, 'CNIA', '10', 'TP', 1)
        """)
        cls.row_hist_id = c.lastrowid

        # Row 2: TESTNEW01 with 1 scheduled load, no manual override -> should have est_source = none, est_total_tons = 0
        c.execute("""
            INSERT INTO daily_schedule (schedule_date, profile_number, generator, load_count, routing_code, voc_level, scheduler_initials, order_index)
            VALUES ('2026-12-15', 'TESTNEW01', 'Test Generator New', 1, 'CNIA', '0', 'TP', 2)
        """)
        cls.row_new_id = c.lastrowid

        # Row 3: TESTFALLBACK01 with 3 scheduled loads -> should use profile fallback (22.0 t/ld -> 66.0 t)
        c.execute("""
            INSERT INTO daily_schedule (schedule_date, profile_number, generator, load_count, routing_code, voc_level, scheduler_initials, order_index)
            VALUES ('2026-12-15', 'TESTFALLBACK01', 'Test Fallback Gen', 3, 'CNIA', '5', 'TP', 3)
        """)
        cls.row_fallback_id = c.lastrowid

        # Row 4: Row with manual override: 2 loads @ 15.0 t/ld override
        c.execute("""
            INSERT INTO daily_schedule (schedule_date, profile_number, generator, load_count, routing_code, voc_level, scheduler_initials, order_index, est_tons_per_load)
            VALUES ('2026-12-15', 'TESTHIST01', 'Test Generator Hist', 2, 'CNIA', '10', 'TP', 4, 15.0)
        """)
        cls.row_manual_id = c.lastrowid

        # Row 5: Multi-day series for testing apply_to_series
        c.execute("DELETE FROM daily_schedule WHERE schedule_date IN ('2026-12-16', '2026-12-17')")
        series_uuid = 'test-series-uuid-tonnage'
        c.execute("""
            INSERT INTO daily_schedule (schedule_date, profile_number, generator, load_count, routing_code, voc_level, scheduler_initials, series_id)
            VALUES ('2026-12-15', 'TESTHIST01', 'Test Generator Hist', 1, 'CNIA', '10', 'TP', ?)
        """, (series_uuid,))
        cls.series_row_1 = c.lastrowid

        c.execute("""
            INSERT INTO daily_schedule (schedule_date, profile_number, generator, load_count, routing_code, voc_level, scheduler_initials, series_id)
            VALUES ('2026-12-16', 'TESTHIST01', 'Test Generator Hist', 1, 'CNIA', '10', 'TP', ?)
        """, (series_uuid,))
        cls.series_row_2 = c.lastrowid

        c.execute("""
            INSERT INTO daily_schedule (schedule_date, profile_number, generator, load_count, routing_code, voc_level, scheduler_initials, series_id)
            VALUES ('2026-12-17', 'TESTHIST01', 'Test Generator Hist', 1, 'CNIA', '10', 'TP', ?)
        """, (series_uuid,))
        cls.series_row_3 = c.lastrowid

        conn.commit()
        conn.close()

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, 'orig_db_path') and cls.orig_db_path:
            shared_state.DB_PATH = cls.orig_db_path
            os.environ['DB_PATH'] = cls.orig_db_path
        if os.path.exists(cls.test_db_path):
            try:
                os.remove(cls.test_db_path)
            except Exception:
                pass

    def test_01_historical_tonnage_map_calculation(self):
        """Test get_profile_historical_tonnage_map computes exact averages from scale receipts."""
        conn = sqlite3.connect(self.test_db_path)
        hist_map = get_profile_historical_tonnage_map(conn, ['TESTHIST01', 'TESTNEW01', 'TESTFALLBACK01'])
        conn.close()

        self.assertIn('TESTHIST01', hist_map)
        self.assertEqual(hist_map['TESTHIST01']['hist_loads'], 3)
        self.assertAlmostEqual(hist_map['TESTHIST01']['hist_avg_tons'], 19.5, places=2)

        # New profile has 0 loads and 0.0 avg
        self.assertIn('TESTNEW01', hist_map)
        self.assertEqual(hist_map['TESTNEW01']['hist_loads'], 0)
        self.assertEqual(hist_map['TESTNEW01']['hist_avg_tons'], 0.0)

    def test_02_get_profile_details_api(self):
        """Test /api/get_profile_details/<profile> returns historical stats and fallback estimates."""
        # Check historical profile
        res = self.client.get('/api/get_profile_details/TESTHIST01')
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertEqual(data['hist_loads'], 3)
        self.assertAlmostEqual(data['hist_avg_tons'], 19.5, places=2)

        # Check fallback profile
        res2 = self.client.get('/api/get_profile_details/TESTFALLBACK01')
        self.assertEqual(res2.status_code, 200)
        data2 = res2.get_json()
        self.assertEqual(data2['hist_loads'], 0)
        self.assertEqual(data2['est_tons_per_load'], 22.0)

        # Check new profile
        res3 = self.client.get('/api/get_profile_details/TESTNEW01')
        self.assertEqual(res3.status_code, 200)
        data3 = res3.get_json()
        self.assertEqual(data3['hist_loads'], 0)
        self.assertIsNone(data3['est_tons_per_load'])

    def test_03_schedule_portal_estimated_tonnage_rendering(self):
        """Test /schedule?date=2026-12-15 renders estimated tonnages and badges correctly."""
        res = self.client.get('/schedule?date=2026-12-15')
        self.assertEqual(res.status_code, 200)
        html = res.data.decode('utf-8')

        # Check top telemetry ribbon contains estimated tons span
        self.assertIn('id="count-site-est-tons"', html)
        self.assertIn('Tons (Recv / Est)', html)

        # Check Row 1 (History based): 2 loads @ 19.5 = 39.0 t est
        self.assertIn('data-est-source="history"', html)
        self.assertIn('>39.0</span>', html)

        # Check Row 2 (New / No Hist)
        self.assertIn('New / No Hist', html)
        self.assertIn('+ Est t/ld', html)

        # Check Row 3 (Fallback based): 3 loads @ 22.0 = 66.0 t est
        self.assertIn('data-est-source="profile_est"', html)
        self.assertIn('>66.0</span>', html)

        # Check Row 4 (Manual override based): 2 loads @ 15.0 = 30.0 t est
        self.assertIn('data-est-source="manual"', html)
        self.assertIn('>30.0</span>', html)

    def test_04_inline_edit_est_tons_single_and_profile_fallback(self):
        """Test inline editing est_tons_per_load updates schedule row and profile fallback."""
        # Inline edit Row 2 (TESTNEW01) to 18.0 t/ld
        payload = {
            'field': 'est_tons_per_load',
            'value': 18.0,
            'apply_to_series': False,
            'client_id': 'test-client-123'
        }
        res = self.client.post(f'/api/inline_edit_schedule/{self.row_new_id}',
                               data=json.dumps(payload),
                               content_type='application/json')
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertEqual(data['status'], 'success')
        self.assertEqual(data['est_tons_per_load'], 18.0)
        self.assertEqual(data['est_total_tons'], 18.0) # 1 load * 18.0

        # Verify database daily_schedule row
        conn = sqlite3.connect(self.test_db_path)
        c = conn.cursor()
        c.execute("SELECT est_tons_per_load FROM daily_schedule WHERE id = ?", (self.row_new_id,))
        row_val = c.fetchone()[0]
        self.assertEqual(row_val, 18.0)

        # Verify profiles fallback was updated
        c.execute("SELECT est_tons_per_load FROM profiles WHERE profile_number = 'TESTNEW01'")
        prof_val = c.fetchone()[0]
        self.assertEqual(prof_val, 18.0)
        conn.close()

    def test_05_inline_edit_est_tons_apply_to_series(self):
        """Test inline editing est_tons_per_load with apply_to_series updates all days in the series."""
        payload = {
            'field': 'est_tons_per_load',
            'value': 21.5,
            'apply_to_series': True,
            'client_id': 'test-client-series'
        }
        res = self.client.post(f'/api/inline_edit_schedule/{self.series_row_1}',
                               data=json.dumps(payload),
                               content_type='application/json')
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertEqual(data['status'], 'success')
        self.assertTrue(data['applied_to_series'])
        self.assertEqual(data['series_count'], 3)

        # Verify all 3 rows in the series were updated
        conn = sqlite3.connect(self.test_db_path)
        c = conn.cursor()
        c.execute("SELECT id, est_tons_per_load FROM daily_schedule WHERE id IN (?, ?, ?)",
                  (self.series_row_1, self.series_row_2, self.series_row_3))
        rows = c.fetchall()
        conn.close()

        self.assertEqual(len(rows), 3)
        for _, val in rows:
            self.assertEqual(val, 21.5)

if __name__ == '__main__':
    unittest.main()
