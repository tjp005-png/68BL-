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
from schedule_utils import get_profile_historical_tonnage_map, resolve_expected_voc_ppm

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

        # Add truck logs with various weights (some tons < 500, some lbs > 500) and VOC readings
        c.execute("DELETE FROM truck_logs WHERE profile_number = 'TESTHIST01'")
        # Ticket 1: 18.5 tons, VOC 200 ppm
        c.execute("""
            INSERT INTO truck_logs (manifest_number, profile_number, net_weight, measured_voc, date_received, test_status)
            VALUES ('M1001', 'TESTHIST01', 18.5, 200.0, '2026-11-01', 'COMPLETED')
        """)
        # Ticket 2: 41,000 lbs (20.5 tons), VOC 400 ppm
        c.execute("""
            INSERT INTO truck_logs (manifest_number, profile_number, net_weight, measured_voc, date_received, test_status)
            VALUES ('M1002', 'TESTHIST01', 41000.0, 400.0, '2026-11-02', 'COMPLETED')
        """)
        # Ticket 3: 39,000 lbs (19.5 tons), VOC 0 ppm
        c.execute("""
            INSERT INTO truck_logs (manifest_number, profile_number, net_weight, measured_voc, date_received, test_status)
            VALUES ('M1003', 'TESTHIST01', 39000.0, 0.0, '2026-11-03', 'COMPLETED')
        """)
        # Voided outlier ticket should be excluded from historical avg tons & VOC
        c.execute("""
            INSERT INTO truck_logs (manifest_number, profile_number, net_weight, measured_voc, date_received, test_status)
            VALUES ('M1004V', 'TESTHIST01', 5.0, 9999.0, '2026-11-03', 'VOID')
        """)
        # Expected avg tons = (18.5 + 20.5 + 19.5) / 3 = 19.5 tons/load
        # Expected weighted avg VOC = (18.5*200 + 20.5*400 + 19.5*0) / 58.5 = 11900 / 58.5 = 203.42 ppm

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
        """Test get_profile_historical_tonnage_map computes exact avg tons and weighted avg VOC from scale receipts."""
        conn = sqlite3.connect(self.test_db_path)
        hist_map = get_profile_historical_tonnage_map(conn, ['TESTHIST01', 'TESTNEW01', 'TESTFALLBACK01'])
        conn.close()

        self.assertIn('TESTHIST01', hist_map)
        self.assertEqual(hist_map['TESTHIST01']['hist_loads'], 3)
        self.assertAlmostEqual(hist_map['TESTHIST01']['hist_avg_tons'], 19.5, places=2)
        self.assertEqual(hist_map['TESTHIST01']['hist_voc_loads'], 3)
        self.assertAlmostEqual(hist_map['TESTHIST01']['hist_avg_voc'], 203.42, places=2)

        # New profile has 0 loads and 0.0 avg
        self.assertIn('TESTNEW01', hist_map)
        self.assertEqual(hist_map['TESTNEW01']['hist_loads'], 0)
        self.assertEqual(hist_map['TESTNEW01']['hist_avg_tons'], 0.0)
        self.assertEqual(hist_map['TESTNEW01']['hist_voc_loads'], 0)
        self.assertIsNone(hist_map['TESTNEW01']['hist_avg_voc'])

        # Verify resolve_expected_voc_ppm priority order
        self.assertEqual(resolve_expected_voc_ppm('120', '50', 300.0), (120.0, 'schedule'))
        self.assertEqual(resolve_expected_voc_ppm('TBD', '75.5', 300.0), (75.5, 'profile'))
        self.assertEqual(resolve_expected_voc_ppm('TBD', None, 203.42, is_cnia=True), (0.0, 'cnia'))
        self.assertEqual(resolve_expected_voc_ppm('TBD', None, 203.42, is_cnia=False), (203.42, 'history'))
        self.assertEqual(resolve_expected_voc_ppm('TBD', None, None, is_cnia=False), (None, 'tbd'))

    def test_02_get_profile_details_api(self):
        """Test /api/get_profile_details/<profile> returns historical stats and fallback estimates."""
        # Check historical profile
        res = self.client.get('/api/get_profile_details/TESTHIST01')
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertEqual(data['hist_loads'], 3)
        self.assertAlmostEqual(data['hist_avg_tons'], 19.5, places=2)
        self.assertEqual(data['hist_voc_loads'], 3)
        self.assertAlmostEqual(data['hist_avg_voc'], 203.42, places=2)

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

    def test_06_schedule_expected_voc_and_unit_split(self):
        """Verify Unit 35 Expected VOC excludes U31/STU/TBD, uses hist VOC fallback on TBD, and alerts at >=500 ppm."""
        test_date = '2026-12-22'
        conn = sqlite3.connect(self.test_db_path)
        c = conn.cursor()
        try:
            c.execute("DELETE FROM daily_schedule WHERE schedule_date = ?", (test_date,))
            c.execute("DELETE FROM truck_logs WHERE date_received = ? OR profile_number LIKE 'TESTVOC_%'", (test_date,))
            c.execute("DELETE FROM profiles WHERE profile_number LIKE 'TESTVOC_%'")

            # High VOC Unit 35 profile (hist avg 20t/ld, 800 ppm)
            c.execute("""
                INSERT INTO profiles (profile_number, generator, win_code, status, voc_percentage, is_user_modified)
                VALUES ('TESTVOC_HIGH', 'High VOC Gen', 'CBP', 'ACTIVE', '800', 1)
            """)
            c.execute("""
                INSERT INTO truck_logs (manifest_number, profile_number, net_weight, measured_voc, date_received, test_status)
                VALUES ('MH1', 'TESTVOC_HIGH', 40000.0, 800.0, '2026-11-10', 'COMPLETED')
            """)

            # TBD-profile with historical VOC fallback (hist avg 10t/ld, hist VOC 200 ppm, master profile TBD)
            c.execute("""
                INSERT INTO profiles (profile_number, generator, win_code, status, voc_percentage, is_user_modified)
                VALUES ('TESTVOC_HISTFB', 'Hist Fallback Gen', 'CBP', 'ACTIVE', 'TBD', 1)
            """)
            c.execute("""
                INSERT INTO truck_logs (manifest_number, profile_number, net_weight, measured_voc, date_received, test_status)
                VALUES ('MH2', 'TESTVOC_HISTFB', 20000.0, 200.0, '2026-11-10', 'COMPLETED')
            """)

            # True TBD Unit 35 profile with est override 10t/ld but NO VOC history
            c.execute("""
                INSERT INTO profiles (profile_number, generator, win_code, status, voc_percentage, is_user_modified)
                VALUES ('TESTVOC_TBD', 'Unknown VOC Gen', 'CBP', 'ACTIVE', 'TBD', 1)
            """)

            # Unit 31 high-VOC pond profile (25t/ld, 5000 ppm — MUST NOT affect Unit 35 Expected VOC!)
            c.execute("""
                INSERT INTO profiles (profile_number, generator, win_code, status, voc_percentage, is_user_modified)
                VALUES ('TESTVOC_U31', 'Liquid Pond Gen', 'CNOS', 'ACTIVE', '5000', 1)
            """)
            c.execute("""
                INSERT INTO truck_logs (manifest_number, profile_number, net_weight, measured_voc, cell_location, date_received, test_status)
                VALUES ('MU31', 'TESTVOC_U31', 50000.0, 5000.0, '31', '2026-11-10', 'COMPLETED')
            """)

            # STU profile (15t/ld, 100 ppm — included in Site Solid & STU, excluded from U35 Expected VOC)
            c.execute("""
                INSERT INTO profiles (profile_number, generator, win_code, status, voc_percentage, is_user_modified)
                VALUES ('TESTVOC_STU', 'STU Gen', 'CCS', 'ACTIVE', '100', 1)
            """)
            c.execute("""
                INSERT INTO truck_logs (manifest_number, profile_number, net_weight, measured_voc, cell_location, date_received, test_status)
                VALUES ('MSTU1', 'TESTVOC_STU', 30000.0, 100.0, 'STU', '2026-11-10', 'COMPLETED')
            """)

            # Schedule 2026-12-22:
            # - 2 loads TESTVOC_HIGH @ 20t = 40t @ 800 ppm -> 32,000
            # - 2 loads TESTVOC_HISTFB @ 10t = 20t @ 200 ppm -> 4,000
            #   Combined U35 covered = 60t, weighted U35 Expected VOC = 36000/60 = 600.0 ppm (>= 500 red alert)
            # - 1 load TESTVOC_TBD @ 10t, TBD VOC -> +1 TBD VOC badge, does NOT dilute 600.0 ppm
            # - 1 load TESTVOC_STU @ 15t @ 100 ppm -> Site Solid = 40+20+10+15 = 85.0 t
            # - 2 loads TESTVOC_U31 @ 25t = 50t @ 5000 ppm -> U31 = 50.0 t, All-In = 135.0 t
            c.execute("""
                INSERT INTO daily_schedule (schedule_date, profile_number, generator, load_count, routing_code, voc_level, scheduler_initials, order_index)
                VALUES (?, 'TESTVOC_HIGH',   'High VOC Gen',      2, 'CBP',  '800', 'TP', 1),
                       (?, 'TESTVOC_HISTFB', 'Hist Fallback Gen', 2, 'CBP',  'TBD', 'TP', 2),
                       (?, 'TESTVOC_U31',    'Liquid Pond Gen',   2, 'CNOS', '5000','TP', 3),
                       (?, 'TESTVOC_STU',    'STU Gen',           1, 'CCS',  '100', 'TP', 4)
            """, (test_date, test_date, test_date, test_date))
            c.execute("""
                INSERT INTO daily_schedule (schedule_date, profile_number, generator, load_count, routing_code, voc_level, scheduler_initials, order_index, est_tons_per_load)
                VALUES (?, 'TESTVOC_TBD', 'Unknown VOC Gen', 1, 'CBP', 'TBD', 'TP', 5, 10.0)
            """, (test_date,))
            conn.commit()
        finally:
            conn.close()

        res = self.client.get(f'/schedule?date={test_date}')
        self.assertEqual(res.status_code, 200)
        html = res.data.decode('utf-8')

        # Solid expected = 85.0t, U31 expected = 50.0t, All-In expected = 135.0t
        self.assertIn('id="count-site-est-tons">85.0<', html)
        self.assertIn('id="count-u31-est-tons">50.0<', html)
        self.assertIn('id="count-total-est-tons">135.0<', html)
        # STU broken out accurately when 0 received
        self.assertIn('STU: ~<span id="count-stu-est-sub">15.0<', html)
        # Unit 35 Expected VOC = 600.0 ppm in crimson (>=500 ppm) + TBD badge preserved
        self.assertIn('id="count-u35-est-voc">600.0<', html)
        self.assertIn('#FEE2E2', html)
        self.assertIn('id="badgeTbdVocLoads"', html)
        self.assertIn('+1 TBD VOC', html)
        # Top Driver tooltip includes TESTVOC_HIGH and preserves LAS VOC badge on TBD load
        self.assertIn('TESTVOC_HIGH', html)
        self.assertIn('LAS VOC', html)
        # Printout layout header includes daily estimated tonnage & Unit 35 expected VOC
        self.assertIn('id="schedulePrintHeader"', html)
        self.assertIn('id="printEstSiteTons">~85.0 t<', html)
        self.assertIn('id="printEstU31Tons">~50.0 t<', html)
        self.assertIn('id="printEstAllTons">~135.0 t<', html)
        self.assertIn('id="printEstVocVal">~600.0 ppm<', html)
        self.assertIn('(+1 TBD)', html)

        # Now simulate 1 load of TESTVOC_HIGH arriving at 20t with 700 ppm -> Mid-Day Act / Est + EOD Projection
        conn = sqlite3.connect(self.test_db_path)
        c = conn.cursor()
        c.execute("""
            INSERT INTO truck_logs (manifest_number, profile_number, net_weight, measured_voc, cell_location, date_received, test_status)
            VALUES ('MACT1', 'TESTVOC_HIGH', 40000.0, 700.0, '35-7', ?, 'COMPLETED')
        """, (test_date,))
        conn.commit()
        conn.close()

        res2 = self.client.get(f'/schedule?date={test_date}')
        self.assertEqual(res2.status_code, 200)
        html2 = res2.data.decode('utf-8')
        self.assertIn('id="count-site-avg-voc"', html2)
        self.assertIn('700.0', html2)
        self.assertIn('/ ~<span id="count-u35-est-voc">600.0</span> est', html2)
        self.assertIn('Mid-Day EOD Projection', html2)
        self.assertIn('~566.67 ppm', html2)

        # Cleanup test rows
        conn = sqlite3.connect(self.test_db_path)
        conn.execute("DELETE FROM daily_schedule WHERE schedule_date = ?", (test_date,))
        conn.execute("DELETE FROM truck_logs WHERE date_received = ? OR profile_number LIKE 'TESTVOC_%'", (test_date,))
        conn.execute("DELETE FROM profiles WHERE profile_number LIKE 'TESTVOC_%'")
        conn.commit()
        conn.close()

if __name__ == '__main__':
    unittest.main()
