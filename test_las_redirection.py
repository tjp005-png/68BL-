# test_las_redirection.py
import os
import unittest
import sqlite3
from datetime import date, datetime, timedelta

# Override the database connection globally at sqlite3 level
TEST_DB_PATH = 'unit_test.db'

import shared_state
shared_state.DB_PATH = TEST_DB_PATH
shared_state.MASTER_EXCEL_PATH = 'nonexistent_test.xlsx'

import database
database.MASTER_EXCEL_PATH = 'nonexistent_test.xlsx'

original_connect = sqlite3.connect

def mock_connect(database, *args, **kwargs):
    import os
    db_abs = os.path.abspath(database)
    main_db_abs = os.path.abspath(TEST_DB_PATH)
    prod_db_abs = os.path.abspath('database.db')
    if db_abs == main_db_abs or db_abs == prod_db_abs or database == 'database.db':
        return original_connect(TEST_DB_PATH, *args, **kwargs)
    return original_connect(database, *args, **kwargs)

sqlite3.connect = mock_connect

# Import app now that sqlite3.connect is patched
from app import app, upgrade_db

class TestLASRedirection(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app.config['TESTING'] = True
        cls.client = app.test_client()

    def setUp(self):
        self.cleanup_db()
        upgrade_db()
        self.populate_test_data()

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

    def populate_test_data(self):
        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        try:
            # Insert Master Profiles:
            # 1. PLAS: non-CCS profile that triggers LAS (e.g. status='INACTIVE' or similar, we will assign test_assigned = 'LAS')
            # 2. PCCS: CCS profile that triggers LAS
            # 3. PNORMAL: active profile, standard fingerprint
            conn.execute('''
                INSERT OR REPLACE INTO profiles (profile_number, generator, waste_description, win_code, voc_percentage, status, expiration_date)
                VALUES 
                ('PLAS', 'LAS Generator', 'LAS Waste description', 'WINLAS', 10.0, 'INACTIVE', '2020-01-01'),
                ('PCCS', 'CCS Generator', 'CCS Waste description', 'CCS-WIN', 20.0, 'INACTIVE', '2020-01-01'),
                ('PNORMAL', 'Normal Gen', 'Fingerprint waste', 'WINNORMAL', 0.0, 'ACTIVE', '2030-01-01')
            ''')

            # Insert daily schedule entries
            today_str = date.today().isoformat()
            conn.execute('''
                INSERT INTO daily_schedule (schedule_date, start_time, end_time, profile_number, load_count, generator, routing_code)
                VALUES 
                (?, '08:00', '12:00', 'PLAS', 2, 'LAS Generator', 'BL'),
                (?, '09:00', '15:00', 'PCCS', 2, 'CCS Generator', 'BL'),
                (?, '10:00', '16:00', 'PNORMAL', 1, 'Normal Gen', 'BL')
            ''', (today_str, today_str, today_str))

            # Insert weighed-in truck logs:
            # Truck 1: First load of PLAS profile, flagged as LAS
            # Truck 2: Second load of PLAS profile (subsequent load, standard test like FINGERPRINT)
            # Truck 3: First load of PCCS profile, flagged as LAS (high voc check test)
            # Truck 4: Normal truck, assigned FINGERPRINT
            conn.execute('''
                INSERT INTO truck_logs (
                    truck_id, profile_number, manifest_number, load_number,
                    gross_weight, test_assigned, test_status, date_received
                ) VALUES 
                ('TRK1', 'PLAS', 'M-LAS-1', 'L1', 50000.0, 'LAS', 'WEIGHED IN', ?),
                ('TRK2', 'PLAS', 'M-LAS-2', 'L2', 51000.0, 'FINGERPRINT', 'WEIGHED IN', ?),
                ('TRK3', 'PCCS', 'M-CCS-1', 'L3', 52000.0, 'LAS', 'WEIGHED IN', ?),
                ('TRK4', 'PNORMAL', 'M-NORM-1', 'L4', 48000.0, 'FINGERPRINT', 'WEIGHED IN', ?)
            ''', (today_str, today_str, today_str, today_str))

            conn.commit()
        finally:
            conn.close()

    def test_chemist_dashboard_includes_las_trucks(self):
        """Verify that LAS bulk trucks are included in the chemist's pending list"""
        response = self.client.get('/chemist')
        self.assertEqual(response.status_code, 200)
        # Should show the LAS truck logs (TRK1 / M-LAS-1 and TRK3 / M-CCS-1)
        self.assertIn(b'M-LAS-1', response.data)
        self.assertIn(b'M-CCS-1', response.data)
        # Should show the normal fingerprint load (TRK4 / M-NORM-1)
        self.assertIn(b'M-NORM-1', response.data)

    def test_waste_acceptance_dashboard_includes_las_trucks(self):
        """Verify that LAS bulk trucks appear in the STU hub pipeline when lab is completed"""
        conn = original_connect(TEST_DB_PATH)
        conn.execute("UPDATE truck_logs SET test_status = 'LAB COMPLETED' WHERE test_assigned LIKE 'LAS%'")
        conn.commit()
        conn.close()

        response = self.client.get('/stu/hub?view=pipeline')
        self.assertEqual(response.status_code, 200)
        # Should show pending LAS trucks
        self.assertIn(b'M-LAS-1', response.data)
        self.assertIn(b'M-CCS-1', response.data)

    def test_release_las_truck_non_ccs(self):
        """Verify successful release of a non-CCS LAS truck and check DB values"""
        # Get truck ID for TRK1
        conn = original_connect(TEST_DB_PATH)
        row = conn.execute("SELECT id FROM truck_logs WHERE truck_id = 'TRK1'").fetchone()
        truck_log_id = row[0]
        conn.close()

        response = self.client.post('/release_las_truck', data={
            'log_id': truck_log_id,
            'measured_ph': '6.8',
            'measured_voc': '15.5',
            'measured_sulfides': 'Negative',
            'measured_cyanide': 'Negative',
            'measured_free_liquids': 'No',
            'notes': 'Verified profile and released.'
        }, follow_redirects=True)

        self.assertEqual(response.status_code, 200)

        # Check DB updates
        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        updated_truck = conn.execute("SELECT * FROM truck_logs WHERE truck_id = 'TRK1'").fetchone()
        conn.close()

        self.assertEqual(updated_truck['test_status'], 'RELEASED')
        self.assertEqual(updated_truck['measured_ph'], 6.8)
        self.assertEqual(updated_truck['measured_voc'], 15.5)
        self.assertEqual(updated_truck['measured_sulfides'], 'Negative')
        self.assertEqual(updated_truck['measured_cyanide'], 'Negative')
        self.assertEqual(updated_truck['measured_free_liquids'], 'No')
        self.assertEqual(updated_truck['voc_pass_fail'], 'N/A')  # Non-CCS should be N/A
        self.assertEqual(updated_truck['lab_results'], 'Released by Waste Acceptance. Verified profile and released.')

    def test_release_las_truck_ccs_pass(self):
        """Verify successful release of a CCS LAS truck with VOC <= 500 ppm (PASS)"""
        conn = original_connect(TEST_DB_PATH)
        row = conn.execute("SELECT id FROM truck_logs WHERE truck_id = 'TRK3'").fetchone()
        truck_log_id = row[0]
        conn.close()

        response = self.client.post('/release_las_truck', data={
            'log_id': truck_log_id,
            'measured_ph': '7.5',
            'measured_voc': '350.0',
            'measured_sulfides': 'Negative',
            'measured_cyanide': 'Negative',
            'measured_free_liquids': 'No',
            'measured_flashpoint': '>200F',
            'notes': 'CCS passes.'
        }, follow_redirects=True)

        self.assertEqual(response.status_code, 200)

        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        updated_truck = conn.execute("SELECT * FROM truck_logs WHERE truck_id = 'TRK3'").fetchone()
        conn.close()

        self.assertEqual(updated_truck['test_status'], 'RELEASED')
        self.assertEqual(updated_truck['measured_voc'], 350.0)
        self.assertEqual(updated_truck['measured_flashpoint'], '>200F')
        self.assertEqual(updated_truck['voc_pass_fail'], 'PASS')  # CCS <= 500 should be PASS

    def test_release_las_truck_ccs_fail(self):
        """Verify release of a CCS LAS truck with VOC > 500 ppm results in FAIL"""
        conn = original_connect(TEST_DB_PATH)
        row = conn.execute("SELECT id FROM truck_logs WHERE truck_id = 'TRK3'").fetchone()
        truck_log_id = row[0]
        conn.close()

        response = self.client.post('/release_las_truck', data={
            'log_id': truck_log_id,
            'measured_ph': '7.5',
            'measured_voc': '600.0',
            'measured_sulfides': 'Negative',
            'measured_cyanide': 'Negative',
            'measured_free_liquids': 'No',
            'measured_flashpoint': '>200F',
            'notes': 'CCS fails VOC limit.'
        }, follow_redirects=True)

        self.assertEqual(response.status_code, 200)

        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        updated_truck = conn.execute("SELECT * FROM truck_logs WHERE truck_id = 'TRK3'").fetchone()
        conn.close()

        self.assertEqual(updated_truck['test_status'], 'RELEASED')
        self.assertEqual(updated_truck['measured_voc'], 600.0)
        self.assertEqual(updated_truck['voc_pass_fail'], 'FAIL')  # CCS > 500 should be FAIL

    def test_weighmaster_receiving_badges_progression(self):
        """Verify the progression of Weighmaster badges for LAS and subsequent loads"""
        # Step 1: Query receiving log initial state.
        # - Truck 1 (PLAS, first load, LAS, weighed in) -> Should show test_assigned badge ('LAS')
        # - Truck 2 (PLAS, second load, FINGERPRINT, weighed in) -> Should show standard 'FINGERPRINT'
        response = self.client.get('/receiving')
        self.assertEqual(response.status_code, 200)
        
        # Should show: <span class="badge bg-danger text-white shadow-sm">LAS</span>
        self.assertIn(b'bg-danger text-white shadow-sm">LAS', response.data)
        # Should show: <span class="badge bg-warning text-dark shadow-sm">FINGERPRINT</span>
        self.assertIn(b'bg-warning text-dark shadow-sm">FINGERPRINT', response.data)
        self.assertNotIn(b'WAITING FOR LAS', response.data)

        # Step 2: Complete the laboratory test for Truck 2 (subsequent load)
        conn = original_connect(TEST_DB_PATH)
        conn.execute("UPDATE truck_logs SET test_status = 'LAB COMPLETED' WHERE truck_id = 'TRK2'")
        conn.commit()
        conn.close()

        # Re-query receiving log: now Truck 2 should show 'WAITING FOR LAS'
        response_step2 = self.client.get('/receiving')
        self.assertEqual(response_step2.status_code, 200)
        self.assertIn(b'bg-warning text-dark shadow-sm">WAITING FOR LAS', response_step2.data)

        # Step 3: Release the first load (TRK1)
        conn = original_connect(TEST_DB_PATH)
        row = conn.execute("SELECT id FROM truck_logs WHERE truck_id = 'TRK1'").fetchone()
        truck_log_id = row[0]
        conn.close()

        self.client.post('/release_las_truck', data={
            'log_id': truck_log_id,
            'measured_ph': '7.0',
            'measured_voc': '0.0',
            'measured_sulfides': 'Negative',
            'measured_cyanide': 'Negative',
            'measured_free_liquids': 'No'
        })

        # Step 4: Re-query receiving log.
        # - Truck 1 (PLAS, first load, released) -> Should show 'RELEASED' with green badge (bg-success text-white)
        # - Truck 2 (PLAS, second load, subsequent) -> Should now show 'OK TO RELEASE' with green badge (bg-success text-white)
        response2 = self.client.get('/receiving')
        self.assertEqual(response2.status_code, 200)
        
        # Truck 1: Released
        self.assertIn(b'bg-success text-white shadow-sm">RELEASED', response2.data)
        # Truck 2: OK to release
        self.assertIn(b'bg-success text-white shadow-sm">OK TO RELEASE', response2.data)

    def test_large_bulk_las_assignment(self):
        """Verify that a Large Bulk job type does not bypass LAS assignment on first check-in"""
        # Create a new profile that triggers LAS
        conn = original_connect(TEST_DB_PATH)
        conn.execute('''
            INSERT INTO profiles (profile_number, generator, waste_description, win_code, voc_percentage, status, expiration_date)
            VALUES ('PLAS-LB', 'Gen', 'Desc', 'WIN-LB', 0.0, 'INACTIVE', '2020-01-01')
        ''')
        # Insert a schedule entry with 10 loads to force Large Bulk
        today_str = date.today().isoformat()
        conn.execute('''
            INSERT INTO daily_schedule (schedule_date, start_time, end_time, profile_number, load_count, generator, routing_code)
            VALUES (?, '08:00', '12:00', 'PLAS-LB', 10, 'Gen', 'BL')
        ''', (today_str,))
        conn.commit()
        conn.close()

        # Submit the first truck for this profile
        response = self.client.post('/submit_truck', data={
            'profile_number': 'PLAS-LB',
            'manifest_number': 'M-LB-1',
            'load_number': 'L-LB-1',
            'gross_weight': '50000',
            'container_type': 'End Dump',
            'shipping_mode': 'Solid',
            'job_type': 'Large Bulk'
        }, follow_redirects=True)

        self.assertEqual(response.status_code, 200)

        # Retrieve from DB and verify that test_assigned is 'LAS (Large Bulk)'
        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        truck = conn.execute("SELECT * FROM truck_logs WHERE profile_number = 'PLAS-LB' AND manifest_number = 'M-LB-1'").fetchone()
        conn.close()

        self.assertIsNotNone(truck)
        self.assertEqual(truck['test_assigned'], 'LAS (Large Bulk)')

    def test_calculate_las_tags_future_schedule_date_friday_for_monday(self):
        """Profiles expiring between scheduling day (Friday) and arrival date (Monday) must trigger LAS RECERT."""
        from schedule_utils import calculate_las_tags

        today_d = date.today()
        tomorrow_d = today_d + timedelta(days=1)
        monday_d = today_d + timedelta(days=3)
        tuesday_d = today_d + timedelta(days=4)

        load_exp_weekend = {
            'profile_number': 'P-WKND-EXP',
            'routing_code': 'CBP',
            'profile_status': 'ACTIVE',
            'expiration_date': tomorrow_d.isoformat(),
            'voc_level': '0',
            'profile_voc_percentage': 0.0,
            'special_notes': '',
            'special_handling': '',
        }

        # Evaluated as of today: still active -> NO LAS RECERT
        self.assertEqual(calculate_las_tags(load_exp_weekend), [])

        # Evaluated for Monday schedule_date (via row dict or explicit reference_date): LAS RECERT
        self.assertEqual(
            calculate_las_tags({**load_exp_weekend, 'schedule_date': monday_d.isoformat()}),
            ['LAS RECERT'],
        )
        self.assertEqual(
            calculate_las_tags(load_exp_weekend, reference_date=monday_d.isoformat()),
            ['LAS RECERT'],
        )

        # Profile expiring ON Monday itself is still valid through Monday, expired Tuesday
        load_exp_monday = {
            **load_exp_weekend,
            'expiration_date': monday_d.isoformat(),
            'schedule_date': monday_d.isoformat(),
        }
        self.assertEqual(calculate_las_tags(load_exp_monday), [])
        self.assertEqual(
            calculate_las_tags({**load_exp_monday, 'schedule_date': tuesday_d.isoformat()}),
            ['LAS RECERT'],
        )

        # Intercompany exemption still holds on future schedule dates
        self.assertEqual(
            calculate_las_tags({
                'profile_number': 'BLCBPNONEB',
                'profile_status': 'EXPIRED',
                'expiration_date': '2020-01-01',
                'schedule_date': monday_d.isoformat(),
            }),
            [],
        )

    def test_future_schedule_page_and_sort_shows_las_recert_on_printout(self):
        """Friday printout/view of Monday's schedule must display LAS RECERT and sort LAS loads to top."""
        today_str = date.today().isoformat()
        tomorrow_str = (date.today() + timedelta(days=1)).isoformat()
        monday_str = (date.today() + timedelta(days=3)).isoformat()

        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        conn.execute('''
            INSERT OR REPLACE INTO profiles (profile_number, generator, waste_description, win_code, voc_percentage, status, expiration_date)
            VALUES
            ('PFUT-EXP', 'Weekend Expiring Gen', 'Soil', 'CBP', 0.0, 'ACTIVE', ?),
            ('PFUT-OK', 'Long Term Active Gen', 'Soil', 'CBP', 0.0, 'ACTIVE', '2035-01-01'),
            ('PFUT-WA-EXP', 'WA Override Gen', 'Soil', 'CBP', 0.0, 'ACTIVE', '2035-01-01')
        ''', (tomorrow_str,))
        conn.execute('''
            INSERT OR REPLACE INTO waste_acceptance_log (profile_number, status, expiration_date, is_archived)
            VALUES ('PFUT-WA-EXP', 'Approved', ?, 0)
        ''', (tomorrow_str,))
        # Insert PFUT-OK with 5 loads first, then PFUT-EXP with 1 load, then PFUT-WA-EXP with 2 loads on both today and Monday
        conn.execute('''
            INSERT INTO daily_schedule (schedule_date, start_time, end_time, profile_number, load_count, generator, routing_code)
            VALUES
            (?, '08:00', '12:00', 'PFUT-OK', 5, 'Long Term Active Gen', 'CBP'),
            (?, '08:00', '12:00', 'PFUT-EXP', 1, 'Weekend Expiring Gen', 'CBP'),
            (?, '08:00', '12:00', 'PFUT-OK', 5, 'Long Term Active Gen', 'CBP'),
            (?, '08:00', '12:00', 'PFUT-EXP', 1, 'Weekend Expiring Gen', 'CBP'),
            (?, '08:00', '12:00', 'PFUT-WA-EXP', 2, 'WA Override Gen', 'CBP')
        ''', (today_str, today_str, monday_str, monday_str, monday_str))
        conn.commit()
        conn.close()

        # On today's schedule, neither PFUT-EXP nor PFUT-OK has LAS RECERT yet
        res_today = self.client.get(f'/schedule?date={today_str}')
        self.assertEqual(res_today.status_code, 200)
        html_today = res_today.get_data(as_text=True)
        self.assertIn('PFUT-EXP', html_today)
        # Only PLAS and PCCS (which have past 2020-01-01 exp) show LAS RECERT today; PFUT-EXP sorts after PFUT-OK
        self.assertLess(html_today.index('data-profile="PFUT-OK"'), html_today.index('data-profile="PFUT-EXP"'))

        # On Monday's schedule viewed/printed today (Friday): BOTH PFUT-EXP and PFUT-WA-EXP show LAS RECERT
        # and automatically sort ahead of non-LAS PFUT-OK (5 loads)
        res_monday = self.client.get(f'/schedule?date={monday_str}')
        self.assertEqual(res_monday.status_code, 200)
        html_monday = res_monday.get_data(as_text=True)
        self.assertIn('LAS RECERT', html_monday)
        self.assertLess(html_monday.index('data-profile="PFUT-EXP"'), html_monday.index('data-profile="PFUT-OK"'))
        self.assertLess(html_monday.index('data-profile="PFUT-WA-EXP"'), html_monday.index('data-profile="PFUT-OK"'))

        # Re-Sort endpoint on Monday must preserve LAS-first ordering even before Monday arrives
        sort_res = self.client.post('/reset_schedule_sort', json={'schedule_date': monday_str})
        self.assertEqual(sort_res.status_code, 200)
        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            'SELECT profile_number, order_index FROM daily_schedule WHERE schedule_date = ? ORDER BY order_index ASC',
            (monday_str,),
        ).fetchall()
        conn.close()
        ordered_profs = [r['profile_number'] for r in rows]
        self.assertLess(ordered_profs.index('PFUT-EXP'), ordered_profs.index('PFUT-OK'))
        self.assertLess(ordered_profs.index('PFUT-WA-EXP'), ordered_profs.index('PFUT-OK'))

    def test_future_las_warning_in_schedule_apis_and_check_in(self):
        """Verify /api/get_profile_details, /api/check_schedule_duplicate, and assign_wap_sample_type handle future dates."""
        today_str = date.today().isoformat()
        tomorrow_str = (date.today() + timedelta(days=1)).isoformat()
        monday_str = (date.today() + timedelta(days=3)).isoformat()

        conn = original_connect(TEST_DB_PATH)
        conn.execute('''
            INSERT OR REPLACE INTO profiles (profile_number, generator, waste_description, win_code, voc_percentage, status, expiration_date)
            VALUES ('PFUT-API', 'API Gen', 'Soil', 'CBP', 0.0, 'ACTIVE', ?)
        ''', (tomorrow_str,))
        conn.commit()
        conn.close()

        # 1. /api/get_profile_details as of today -> ACTIVE, no LAS
        res_today = self.client.get(f'/api/get_profile_details/PFUT-API?date={today_str}')
        self.assertEqual(res_today.status_code, 200)
        d_today = res_today.get_json()
        self.assertEqual(d_today['status'], 'ACTIVE')
        self.assertEqual(d_today['las_tags'], [])
        self.assertFalse(d_today['is_las'])

        # 2. /api/get_profile_details with multi-date span (today + Monday) -> FUTURE LAS RECERT warning
        res_multi = self.client.get(f'/api/get_profile_details/PFUT-API?dates={today_str},{monday_str}')
        self.assertEqual(res_multi.status_code, 200)
        d_multi = res_multi.get_json()
        self.assertTrue(d_multi['is_las'])
        self.assertIn('LAS RECERT', d_multi['las_tags'])
        self.assertEqual(d_multi['las_status']['future_recert_dates'], [monday_str])
        self.assertIn('FUTURE LAS RECERT TRIGGER', d_multi['las_status']['warning_message'])

        # 3. /api/get_profile_details for Monday only -> status EXPIRED
        res_mon = self.client.get(f'/api/get_profile_details/PFUT-API?date={monday_str}')
        self.assertEqual(res_mon.status_code, 200)
        d_mon = res_mon.get_json()
        self.assertEqual(d_mon['status'], 'EXPIRED')
        self.assertEqual(d_mon['las_tags'], ['LAS RECERT'])

        # 4. /api/check_schedule_duplicate includes future-date las_status
        res_chk = self.client.post('/api/check_schedule_duplicate', json={
            'profile_number': 'PFUT-API',
            'routing_code': 'CBP',
            'selected_dates': f'{today_str}, {monday_str}',
            'load_count': 2,
        })
        self.assertEqual(res_chk.status_code, 200)
        chk = res_chk.get_json()
        self.assertTrue(chk['las_status']['is_las'])
        self.assertFalse(chk['las_status']['is_las_today'])
        self.assertEqual(chk['las_status']['tags'], ['LAS RECERT'])
        self.assertEqual(chk['las_status']['future_recert_dates'], [monday_str])

        # 5. assign_wap_sample_type evaluates expiration against target received_date
        from profile_services import assign_wap_sample_type
        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        test_today, is_las_today, _ = assign_wap_sample_type(conn, 'PFUT-API', today_str, 'Solid', 'Standard', 'End Dump')
        test_monday, is_las_monday, _ = assign_wap_sample_type(conn, 'PFUT-API', monday_str, 'Solid', 'Standard', 'End Dump')
        conn.close()
        self.assertFalse(is_las_today)
        self.assertTrue(test_today.startswith('FINGERPRINT'))
        self.assertTrue(is_las_monday)
        self.assertTrue(test_monday.startswith('LAS'))

        # 6. /yellow_entry on Monday shows LAS RECERT badge even when viewed earlier
        conn = original_connect(TEST_DB_PATH)
        conn.execute('''
            INSERT INTO truck_logs (truck_id, profile_number, manifest_number, load_number, gross_weight, net_weight, test_assigned, test_status, date_received)
            VALUES ('543999', 'PFUT-API', 'M-FUT-1', '543999', 40000, 40000, 'LAS', 'COMPLETED', ?)
        ''', (monday_str,))
        conn.commit()
        conn.close()
        res_yel = self.client.get(f'/yellow_entry?date={monday_str}')
        self.assertEqual(res_yel.status_code, 200)
        self.assertIn('LAS RECERT', res_yel.get_data(as_text=True))

if __name__ == '__main__':
    unittest.main()
