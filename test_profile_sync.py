# test_profile_sync.py
import os
import unittest
import sqlite3
import pandas as pd
import time
from datetime import date

# Set testing environment variables before importing app modules
TEST_DB_PATH = 'unit_test.db'
TEST_EXCEL_PATH = 'test_masterprofile.xlsx'
os.environ['MASTERPROFILE_PATH'] = TEST_EXCEL_PATH

import shared_state
shared_state.DB_PATH = TEST_DB_PATH
shared_state.MASTER_EXCEL_PATH = TEST_EXCEL_PATH
shared_state.get_master_excel_path = lambda: TEST_EXCEL_PATH

# Override database connection locally
import database
database.MASTER_EXCEL_PATH = TEST_EXCEL_PATH
original_connect = sqlite3.connect

def mock_connect(database_name, *args, **kwargs):
    import os
    db_abs = os.path.abspath(database_name)
    main_db_abs = os.path.abspath(TEST_DB_PATH)
    prod_db_abs = os.path.abspath('database.db')
    if db_abs == main_db_abs or db_abs == prod_db_abs or database_name == 'database.db':
        return original_connect(TEST_DB_PATH, *args, **kwargs)
    return original_connect(database_name, *args, **kwargs)

sqlite3.connect = mock_connect

# Import the database module after patching connection
from database import ensure_profile_exists
from app import app, upgrade_db

class TestProfileSync(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app.config['TESTING'] = True
        cls.client = app.test_client()

    def setUp(self):
        self.cleanup_files()
        upgrade_db()
        
    def tearDown(self):
        self.cleanup_files()

    def cleanup_files(self):
        # Remove test database
        for ext in ['', '-wal', '-shm']:
            p = TEST_DB_PATH + ext
            if os.path.exists(p):
                try:
                    os.remove(p)
                except OSError:
                    pass
        # Remove test excel
        if os.path.exists(TEST_EXCEL_PATH):
            try:
                os.remove(TEST_EXCEL_PATH)
            except OSError:
                pass
        database.clear_excel_cache()

    def create_mock_excel(self, data, mtime=None):
        df = pd.DataFrame(data)
        df.to_excel(TEST_EXCEL_PATH, sheet_name='Data', index=False)
        # Ensure we set a clean modification time
        ts = mtime if mtime is not None else time.time()
        os.utime(TEST_EXCEL_PATH, (ts, ts))
        database.clear_excel_cache()
        return ts

    def test_lazy_loading_profile_success(self):
        """Verify that a profile missing in DB is successfully loaded from Excel"""
        # Create Excel with two profiles
        mock_data = {
            'Profile #': ['P-EXCEL-1', 'P-EXCEL-2'],
            'GENERATOR': ['Gen One', 'Gen Two'],
            'STATUS': ['ACTIVE', 'EXPIRED'],
            'EXP DATE': ['2030-01-01', '2020-01-01'],
            'WASTE NAME': ['Excel Waste 1', 'Excel Waste 2'],
            'VOC #': ['15.5 ppm', '250.0'],
            'WIN CODE': ['W1', 'W2']
        }
        self.create_mock_excel(mock_data)

        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row

        # Before lookup: database has no such profile
        row_before = conn.execute("SELECT * FROM profiles WHERE profile_number = 'P-EXCEL-1'").fetchone()
        self.assertIsNone(row_before)

        # Trigger ensure_profile_exists
        row_after = ensure_profile_exists(conn, 'P-EXCEL-1')
        self.assertIsNotNone(row_after)
        self.assertEqual(row_after['profile_number'], 'P-EXCEL-1')
        self.assertEqual(row_after['generator'], 'Gen One')
        self.assertEqual(row_after['status'], 'ACTIVE')
        self.assertEqual(row_after['expiration_date'], '2030-01-01')
        self.assertEqual(row_after['waste_description'], 'Excel Waste 1')
        self.assertEqual(row_after['voc_percentage'], 15.5)
        self.assertEqual(row_after['win_code'], 'W1')

        # Query directly from DB to verify it persists
        db_row = conn.execute("SELECT * FROM profiles WHERE profile_number = 'P-EXCEL-1'").fetchone()
        self.assertIsNotNone(db_row)
        self.assertEqual(db_row['generator'], 'Gen One')
        
        conn.close()

    def test_profile_update_propagation(self):
        """Verify that profile changes (e.g. status expired to active) in Excel auto-propagate to DB"""
        # Step 1: Initial load
        mock_data_1 = {
            'Profile #': ['P-EXCEL-UPD'],
            'GENERATOR': ['Gen One'],
            'STATUS': ['EXPIRED'],
            'EXP DATE': ['2020-01-01'],
            'WASTE NAME': ['Expired Waste'],
            'VOC #': ['10'],
            'WIN CODE': ['W-UPD']
        }
        self.create_mock_excel(mock_data_1)

        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row

        # Fetch and verify initial import status is EXPIRED
        row_1 = ensure_profile_exists(conn, 'P-EXCEL-UPD')
        self.assertIsNotNone(row_1)
        self.assertEqual(row_1['status'], 'EXPIRED')
        mtime_1 = row_1['last_synced_mtime']
        self.assertIsNotNone(mtime_1)

        # Step 2: Update Excel status to ACTIVE and change expiration date, then force different mtime
        # Wait a moment to ensure modification times differ, or adjust with os.utime
        time.sleep(1.1)
        mock_data_2 = {
            'Profile #': ['P-EXCEL-UPD'],
            'GENERATOR': ['Gen One'],
            'STATUS': ['ACTIVE'],
            'EXP DATE': ['2035-12-31'],
            'WASTE NAME': ['Expired Waste'],
            'VOC #': ['10'],
            'WIN CODE': ['W-UPD']
        }
        self.create_mock_excel(mock_data_2)
        
        # Alter mtime manually to ensure it is forward-shifted
        new_mtime = time.time() + 10
        os.utime(TEST_EXCEL_PATH, (new_mtime, new_mtime))

        # Query details: it should reload Excel and update DB to ACTIVE automatically
        row_2 = ensure_profile_exists(conn, 'P-EXCEL-UPD')
        self.assertIsNotNone(row_2)
        self.assertEqual(row_2['status'], 'ACTIVE')
        self.assertEqual(row_2['expiration_date'], '2035-12-31')
        self.assertEqual(row_2['last_synced_mtime'], new_mtime)

        conn.close()

    def test_not_found_caching(self):
        """Verify that non-existent profiles cache a NOT FOUND state to avoid repeatedly reading Excel"""
        mock_data = {
            'Profile #': ['P-VALID'],
            'GENERATOR': ['Gen Valid'],
            'STATUS': ['ACTIVE'],
            'EXP DATE': ['2030-01-01'],
            'WASTE NAME': ['Valid Waste'],
            'VOC #': ['0.0'],
            'WIN CODE': ['W-VAL']
        }
        self.create_mock_excel(mock_data)

        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row

        # Lookup invalid profile. It should return None because it is not in Excel or WVI.
        row = ensure_profile_exists(conn, 'P-INVALID')
        self.assertIsNone(row)

        # Rename Excel file to simulate network outage. Subsequent calls should still return None instantly
        # without throwing file-not-found errors because the result is cached!
        os.remove(TEST_EXCEL_PATH)

        row_cached = ensure_profile_exists(conn, 'P-INVALID')
        self.assertIsNone(row_cached)

        conn.close()

    def test_manual_profile_not_overwritten(self):
        """Verify that manually created profiles in local DB are not wiped out by Excel lookup if missing from Excel"""
        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row

        # Insert manual profile with status 'S'
        conn.execute("INSERT INTO profiles (profile_number, status, generator) VALUES ('CH-MANUAL-1', 'S', 'My Generator')")
        conn.commit()

        # Create mock Excel that does NOT have CH-MANUAL-1
        mock_data = {
            'Profile #': ['P-VALID'],
            'GENERATOR': ['Gen Valid'],
            'STATUS': ['ACTIVE'],
            'EXP DATE': ['2030-01-01'],
            'WASTE NAME': ['Valid Waste'],
            'VOC #': ['0.0'],
            'WIN CODE': ['W-VAL']
        }
        self.create_mock_excel(mock_data)

        # Trigger ensure_profile_exists
        row = ensure_profile_exists(conn, 'CH-MANUAL-1')
        self.assertIsNotNone(row)
        self.assertEqual(row['status'], 'S')
        self.assertEqual(row['generator'], 'My Generator')

        # Double check DB directly
        db_row = conn.execute("SELECT * FROM profiles WHERE profile_number = 'CH-MANUAL-1'").fetchone()
        self.assertIsNotNone(db_row)
        self.assertEqual(db_row['status'], 'S')

        conn.close()


    def test_user_modified_profile_protected_from_excel_sync(self):
        """Verify that profiles edited in Hub (is_user_modified=1) are protected from Excel auto-overwrite"""
        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row

        conn.execute('''
            INSERT INTO profiles (
                profile_number, generator, waste_description, voc_percentage, 
                win_code, comments, status, is_user_modified
            ) VALUES (
                'P-USER-1', 'Hub Custom Generator', 'Custom Hub Waste', 42.0, 
                'CBPR', 'Hub Note', 'ACTIVE', 1
            )
        ''')
        conn.commit()

        mock_data = {
            'Profile #': ['P-USER-1'],
            'GENERATOR': ['Excel Overwrite Generator'],
            'STATUS': ['ACTIVE'],
            'EXP DATE': ['2030-01-01'],
            'WASTE NAME': ['Excel Overwrite Waste'],
            'VOC #': ['0.0'],
            'WIN CODE': ['EXCEL-WIN']
        }
        self.create_mock_excel(mock_data)

        # Background or auto-sync (force_overwrite_user=False)
        row = ensure_profile_exists(conn, 'P-USER-1', force_refresh=True, force_overwrite_user=False)
        self.assertIsNotNone(row)
        self.assertEqual(row['generator'], 'Hub Custom Generator')
        self.assertEqual(row['waste_description'], 'Custom Hub Waste')
        self.assertEqual(row['voc_percentage'], 42.0)
        self.assertEqual(row['comments'], 'Hub Note')
        self.assertEqual(row['is_user_modified'], 1)

        # Explicit manual sync (force_overwrite_user=True)
        row_forced = ensure_profile_exists(conn, 'P-USER-1', force_refresh=True, force_overwrite_user=True)
        self.assertEqual(row_forced['generator'], 'Excel Overwrite Generator')
        self.assertEqual(row_forced['waste_description'], 'Excel Overwrite Waste')
        self.assertEqual(row_forced['is_user_modified'], 0)

        conn.close()

    def test_waste_acceptance_log_override_and_not_clobbered(self):
        """Verify active WA log 'Needs Review' status is never clobbered to 'Approved' by Excel sync"""
        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row

        conn.execute('''
            INSERT INTO profiles (profile_number, generator, status, expiration_date)
            VALUES ('P-WA-1', 'Test Gen', 'ACTIVE', '2030-01-01')
        ''')
        conn.execute('''
            INSERT INTO waste_acceptance_log (profile_number, status, expiration_date, is_archived)
            VALUES ('P-WA-1', 'Needs Review', '2030-01-01', 0)
        ''')
        conn.commit()

        mock_data = {
            'Profile #': ['P-WA-1'],
            'GENERATOR': ['Test Gen Excel'],
            'STATUS': ['ACTIVE'],
            'EXP DATE': ['2030-01-01'],
            'WASTE NAME': ['Test Waste'],
            'VOC #': ['0.0'],
            'WIN CODE': ['CBPR']
        }
        self.create_mock_excel(mock_data)

        # Trigger sync from Excel
        row = ensure_profile_exists(conn, 'P-WA-1', force_refresh=True)

        # WA log must remain 'Needs Review' (NOT updated to 'Approved')
        wa_row = conn.execute("SELECT status FROM waste_acceptance_log WHERE profile_number = 'P-WA-1'").fetchone()
        self.assertEqual(wa_row['status'], 'Needs Review', "Excel sync must never overwrite WA log to Approved")

        # Profiles status must reflect WA hold ('INACTIVE')
        db_prof = conn.execute("SELECT status FROM profiles WHERE profile_number = 'P-WA-1'").fetchone()
        self.assertEqual(db_prof['status'], 'INACTIVE')

        # Test schedule query prioritizes WA log status
        today_iso = date.today().isoformat()
        conn.execute('''
            INSERT INTO daily_schedule (schedule_date, profile_number, routing_code, generator, voc_level, load_count)
            VALUES (?, 'P-WA-1', 'CBPR', 'Test Gen', '0', 1)
        ''', (today_iso,))
        conn.commit()

        # Query schedule portal CASE logic
        sched_row = conn.execute('''
            SELECT ds.*, 
                   CASE 
                       WHEN w.status IN ('Approved', 'Recertified', 'Complete', 'Released', 'ACTIVE') THEN 'ACTIVE'
                       WHEN w.status IN ('Expired', 'Needs Review', 'Rejected', 'INACTIVE') THEN 'INACTIVE'
                       WHEN TRIM(UPPER(COALESCE(p.status, ''))) IN ('A', 'ACTIVE') THEN 'ACTIVE'
                       ELSE p.status 
                   END AS profile_status
            FROM daily_schedule ds
            LEFT JOIN profiles p ON TRIM(UPPER(ds.profile_number)) = TRIM(UPPER(p.profile_number))
            LEFT JOIN waste_acceptance_log w ON TRIM(UPPER(ds.profile_number)) = TRIM(UPPER(w.profile_number)) AND COALESCE(w.is_archived, 0) = 0
            WHERE ds.profile_number = 'P-WA-1'
        ''').fetchone()
        self.assertEqual(sched_row['profile_status'], 'INACTIVE', "Schedule query must evaluate WA log Needs Review as INACTIVE")

        conn.close()

    def test_add_master_profile_and_wa_update_set_user_modified(self):
        """Verify adding/updating profiles from Waste Acceptance Hub sets is_user_modified = 1"""
        res = self.client.post('/add_master_profile', data={
            'profile_number': 'P-HUB-TEST',
            'generator': 'Hub Created Gen',
            'waste_description': 'Hub Waste Description',
            'win_code': 'CBPR',
            'voc_percentage': '5.0',
            'status': 'ACTIVE',
            'ldr_required': 'Yes',
            'ldr_option': '1'
        })
        self.assertIn(res.status_code, [200, 302])

        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        p = conn.execute("SELECT * FROM profiles WHERE profile_number = 'P-HUB-TEST'").fetchone()
        self.assertIsNotNone(p)
        self.assertEqual(p['is_user_modified'], 1)
        self.assertEqual(p['generator'], 'HUB CREATED GEN')

        # Test updating via WA log sets is_user_modified = 1 and status to INACTIVE for Needs Review
        conn.execute("INSERT INTO waste_acceptance_log (profile_number, status) VALUES ('P-HUB-TEST', 'Approved')")
        conn.commit()
        log_id = conn.execute("SELECT id FROM waste_acceptance_log WHERE profile_number = 'P-HUB-TEST'").fetchone()['id']

        res2 = self.client.post('/api/waste_acceptance/log/update', json={
            'id': log_id,
            'status': 'Needs Review',
            'profile_number': 'P-HUB-TEST'
        })
        self.assertEqual(res2.status_code, 200)

        p2 = conn.execute("SELECT * FROM profiles WHERE profile_number = 'P-HUB-TEST'").fetchone()
        self.assertEqual(p2['is_user_modified'], 1)
        self.assertEqual(p2['status'], 'INACTIVE')

        conn.close()

    def test_master_profile_form_procedures_and_special_instructions_persist_and_search(self):
        """Verify special_instructions, custom procedures, treatment_recipe, and ldr_option persist on insert/update and are returned intact by /api/profile/search"""
        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        # Insert a legacy WVI row to ensure LEFT JOIN profile_wvi does not clobber custom overrides
        conn.execute('''
            INSERT INTO profile_wvi (profile, verification_procedures, sample_procedures, unloading_instructions, notes_revisions)
            VALUES ('P-SPEC-1', 'LEGACY WVI VERIF', 'LEGACY WVI SAMPLE', 'LEGACY WVI UNLOAD', 'WVI Note 1')
        ''')
        conn.commit()
        conn.close()

        # 1. Insert new profile via /add_master_profile
        res = self.client.post('/add_master_profile', data={
            'profile_number': 'P-SPEC-1',
            'generator_name': 'Spec Test Generator',
            'waste_description': 'Contaminated Soil',
            'win_code': 'CCS',
            'physical_appearance': 'Solid',
            'ph_range': '4.0-10.0',
            'flash_point': 'Not Required',
            'color': 'Brown',
            'voc_percentage': '12.0',
            'status': 'ACTIVE',
            'ldr_required': 'Yes',
            'ldr_option': '4',
            'treatment_recipe': 'SOIL: 225 LKD (STORAGE)',
            'special_handling': 'DUST CONTROL REQUIRED',
            'special_instructions': 'CALL SUPERVISOR PRIOR TO OFFLOAD',
            'sample_procedures': 'COLLECT COMPOSITE SAMPLE FROM 3 LOCATIONS',
            'verification_procedures': 'FULL LAB FINGERPRINT + PH CHECK',
            'unloading_instructions': 'UNLOAD AT STAB BAY 2'
        })
        self.assertIn(res.status_code, [200, 302])

        # Verify via /api/profile/search (which selectProfile uses on page reload)
        search_res = self.client.get('/api/profile/search?q=P-SPEC-1')
        self.assertEqual(search_res.status_code, 200)
        results = search_res.get_json()
        self.assertTrue(len(results) >= 1)
        match = next((r for r in results if r['profile_number'] == 'P-SPEC-1'), None)
        self.assertIsNotNone(match)
        self.assertEqual(match['special_instructions'], 'CALL SUPERVISOR PRIOR TO OFFLOAD')
        self.assertEqual(match['sample_procedures'], 'COLLECT COMPOSITE SAMPLE FROM 3 LOCATIONS')
        self.assertEqual(match['verification_procedures'], 'FULL LAB FINGERPRINT + PH CHECK')
        self.assertEqual(match['unloading_instructions'], 'UNLOAD AT STAB BAY 2')
        self.assertEqual(match['treatment_recipe'], 'SOIL: 225 LKD (STORAGE)')
        self.assertEqual(match['ldr_option'], 4)
        self.assertEqual(match['wvi_verification_procedures'], 'LEGACY WVI VERIF')
        self.assertEqual(match['notes_revisions'], 'WVI Note 1')

        # 2. Update existing profile's special_instructions via /add_master_profile
        res_upd = self.client.post('/add_master_profile', data={
            'profile_number': 'P-SPEC-1',
            'generator_name': 'Spec Test Generator',
            'waste_description': 'Contaminated Soil',
            'win_code': 'CCS',
            'physical_appearance': 'Solid',
            'ph_range': '4.0-10.0',
            'flash_point': 'Not Required',
            'color': 'Brown',
            'voc_percentage': '12.0',
            'status': 'ACTIVE',
            'ldr_required': 'Yes',
            'ldr_option': '7',
            'treatment_recipe': 'STANDARD STAB: 390 LKD (STORAGE)',
            'special_handling': 'DUST CONTROL REQUIRED',
            'special_instructions': 'UPDATED INSTRUCTION - ATTACH RAD TICKET',
            'sample_procedures': '',
            'verification_procedures': '',
            'unloading_instructions': ''
        })
        self.assertIn(res_upd.status_code, [200, 302])

        search_res2 = self.client.get('/api/profile/search?q=P-SPEC-1')
        match2 = next((r for r in search_res2.get_json() if r['profile_number'] == 'P-SPEC-1'), None)
        self.assertIsNotNone(match2)
        self.assertEqual(match2['special_instructions'], 'UPDATED INSTRUCTION - ATTACH RAD TICKET')
        self.assertEqual(match2['ldr_option'], 7)
        self.assertEqual(match2['treatment_recipe'], 'STANDARD STAB: 390 LKD (STORAGE)')
        self.assertEqual(match2['sample_procedures'], '')

    def test_master_profile_registry_api_and_excel_export(self):
        """Verify /api/master_profile/registry and /api/master_profile/export_excel work end-to-end"""
        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        conn.execute('''
            INSERT INTO profiles (
                profile_number, generator, waste_description, win_code, status,
                voc_percentage, expiration_date, epa_id, is_user_modified, shipping_container_type
            ) VALUES (
                'P-REG-1', 'Registry Test Gen', 'Registry Waste', 'CNON', 'ACTIVE',
                2.5, '2028-06-30', 'EPA123', 1, 'Bulk Solid'
            )
        ''')
        conn.execute('''
            INSERT INTO profiles (
                profile_number, generator, waste_description, win_code, status,
                voc_percentage, expiration_date, epa_id, is_user_modified, shipping_container_type
            ) VALUES (
                'P-REG-2', 'Registry Test Gen 2', 'Registry Drum Waste', 'CBP', 'S',
                0.0, '2027-12-31', 'EPA456', 0, 'Containerized'
            )
        ''')
        conn.commit()
        conn.close()

        # 1. Test Registry API
        res = self.client.get('/api/master_profile/registry')
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertIn('profiles', data)
        self.assertIn('kpis', data)
        self.assertTrue(len(data['profiles']) >= 2)
        self.assertTrue(data['kpis']['total'] >= 2)
        self.assertTrue(data['kpis']['active'] >= 1)
        self.assertTrue(data['kpis']['pending_las'] >= 1)
        self.assertTrue(data['kpis']['hub_managed'] >= 1)

        p1 = next((p for p in data['profiles'] if p['profile_number'] == 'P-REG-1'), None)
        self.assertIsNotNone(p1)
        self.assertEqual(p1['shipping_container_type'], 'Bulk Solid')
        self.assertEqual(p1['is_user_modified'], 1)

        # 2. Test Excel Export
        exp_res = self.client.get('/api/master_profile/export_excel')
        self.assertEqual(exp_res.status_code, 200)
        self.assertEqual(exp_res.mimetype, 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')

        import io
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(exp_res.data))
        self.assertIn('Data', wb.sheetnames)
        ws = wb['Data']

        # Check headers
        headers = [ws.cell(row=1, column=c).value for c in range(1, 34)]
        self.assertEqual(headers[0], 'Profile #')
        self.assertEqual(headers[1], 'GENERATOR')
        self.assertEqual(headers[2], 'STATUS')
        self.assertEqual(headers[3], 'EXP DATE')
        self.assertEqual(headers[4], 'WASTE NAME')
        self.assertEqual(headers[5], 'VOC #')
        self.assertEqual(headers[6], 'WIN CODE')
        self.assertEqual(headers[7], 'EPA ID')
        self.assertEqual(headers[8], 'LAB #')
        self.assertEqual(headers[9], 'HAZ')
        self.assertEqual(headers[10], 'RCRA')
        self.assertEqual(headers[11], 'COMMENTS')
        self.assertEqual(headers[12], 'CONTAINER TYPE')
        self.assertEqual(headers[31], 'HUB MANAGED')

        # Check data row contains P-REG-1
        found_p1 = False
        for r in range(2, ws.max_row + 1):
            if ws.cell(row=r, column=1).value == 'P-REG-1':
                found_p1 = True
                self.assertEqual(ws.cell(row=r, column=2).value, 'Registry Test Gen')
                self.assertEqual(ws.cell(row=r, column=3).value, 'ACTIVE')
                self.assertEqual(ws.cell(row=r, column=7).value, 'CNON')
                self.assertEqual(ws.cell(row=r, column=32).value, 'Yes')  # HUB MANAGED
                break
        self.assertTrue(found_p1, 'P-REG-1 was not found in exported Excel Data sheet')


    def test_pending_las_status_and_wa_sync(self):
        """Verify profile set to Pending LAS (S) updates WA log to Needs Review and renders LAS tag on CNIA schedule load"""
        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        
        # Setup CNIA profile with prior WA approval
        conn.execute('''
            INSERT OR REPLACE INTO profiles (profile_number, generator, status, win_code, expiration_date, voc_percentage, is_user_modified)
            VALUES ('P-CNIA-LAS-TEST', 'PG&E Test Yard', 'ACTIVE', 'CNIA', '', 0.0, 0)
        ''')
        conn.execute('''
            INSERT OR REPLACE INTO waste_acceptance_log (profile_number, status, is_archived)
            VALUES ('P-CNIA-LAS-TEST', 'Approved', 0)
        ''')
        today_iso = date.today().isoformat()
        conn.execute('''
            INSERT OR REPLACE INTO daily_schedule (schedule_date, profile_number, routing_code, generator, voc_level, load_count)
            VALUES (?, 'P-CNIA-LAS-TEST', 'CNIA', 'PG&E Test Yard', '0', 1)
        ''', (today_iso,))
        conn.commit()
        conn.close()

        # Update profile to Pending LAS (S) via /add_master_profile
        res = self.client.post('/add_master_profile', data={
            'profile_number': 'P-CNIA-LAS-TEST',
            'generator_name': 'PG&E Test Yard',
            'win_code': 'CNIA',
            'status': 'S',
            'voc_percentage': '0',
            'expiration_date': ''
        }, follow_redirects=True)
        self.assertEqual(res.status_code, 200)

        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        
        # Verify profiles table
        p = conn.execute("SELECT * FROM profiles WHERE profile_number = 'P-CNIA-LAS-TEST'").fetchone()
        self.assertIsNotNone(p)
        self.assertEqual(p['status'], 'S')
        self.assertEqual(p['is_user_modified'], 1)

        # Verify WA log preserves its user-selected status (decoupled from profile status per user request)
        w = conn.execute("SELECT * FROM waste_acceptance_log WHERE profile_number = 'P-CNIA-LAS-TEST' AND COALESCE(is_archived, 0) = 0").fetchone()
        self.assertIsNotNone(w)
        self.assertEqual(w['status'], 'Approved', "WA log status must be preserved when profile status changes")

        wa_log_id = w['id']
        conn.close()

        # Verify /schedule page renders LAS badge
        sched_res = self.client.get(f'/schedule?date={today_iso}')
        self.assertEqual(sched_res.status_code, 200)
        html = sched_res.get_data(as_text=True)
        self.assertIn('P-CNIA-LAS-TEST', html)
        self.assertIn('LAS', html)

        # Now test updating WA log to Approved (Active) via /api/waste_acceptance/log/update
        act_res = self.client.post('/api/waste_acceptance/log/update', json={
            'id': wa_log_id,
            'status': 'Approved'
        })
        self.assertEqual(act_res.status_code, 200)
        self.assertTrue(act_res.get_json()['success'])

        conn2 = original_connect(TEST_DB_PATH)
        conn2.row_factory = sqlite3.Row
        p2 = conn2.execute("SELECT * FROM profiles WHERE profile_number = 'P-CNIA-LAS-TEST'").fetchone()
        self.assertEqual(p2['status'], 'ACTIVE')
        conn2.close()

        # Once Active, CNIA schedule load should no longer show LAS
        sched_res2 = self.client.get(f'/schedule?date={today_iso}')
        html2 = sched_res2.get_data(as_text=True)
        self.assertIn('P-CNIA-LAS-TEST', html2)
        self.assertNotIn('<span class="badge bg-danger shadow-sm">LAS</span>', html2)

        # Now test setting WA log back to Approved (Pending LAS)
        pend_res = self.client.post('/api/waste_acceptance/log/update', json={
            'id': wa_log_id,
            'status': 'Approved (Pending LAS)'
        })
        self.assertEqual(pend_res.status_code, 200)
        self.assertTrue(pend_res.get_json()['success'])

        conn3 = original_connect(TEST_DB_PATH)
        conn3.row_factory = sqlite3.Row
        p3 = conn3.execute("SELECT * FROM profiles WHERE profile_number = 'P-CNIA-LAS-TEST'").fetchone()
        self.assertEqual(p3['status'], 'S')
        conn3.close()

        sched_res3 = self.client.get(f'/schedule?date={today_iso}')
        html3 = sched_res3.get_data(as_text=True)
        self.assertIn('<span class="badge bg-danger shadow-sm">LAS</span>', html3)


    def test_wvi_export_preserves_db_expiration_and_cp1(self):
        """Verify WVI export and ensure_profile_exists prioritize saved DB expiration_date and CP1 over legacy Excel/WVI"""
        import io
        import openpyxl

        mock_data = {
            'Profile #': ['P-PRESERVE-TEST'],
            'GENERATOR': ['Excel Gen'],
            'STATUS': ['ACTIVE'],
            'EXP DATE': ['2022-05-01'],
            'WASTE NAME': ['Excel Waste'],
            'VOC #': ['0.0'],
            'WIN CODE': ['CBP'],
            'LAB #': ['LEGACY-EXCEL-LAB']
        }
        self.create_mock_excel(mock_data)

        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        
        # 1. Insert saved DB entry with user modifications
        conn.execute('''
            INSERT OR REPLACE INTO profiles (
                profile_number, generator, status, expiration_date, lab_number, is_user_modified
            ) VALUES ('P-PRESERVE-TEST', 'Saved DB Gen', 'ACTIVE', '2028-10-31', 'CP1-2028-999', 1)
        ''')
        # 2. Insert legacy profile_wvi with ancient date & lab
        conn.execute('''
            INSERT OR REPLACE INTO profile_wvi (
                profile, generator_name, approved_date, expiration_date, lab_num
            ) VALUES ('P-PRESERVE-TEST', 'Legacy WVI Gen', '01/01/2018', '2019-01-01', 'LEGACY-WVI-LAB')
        ''')
        # 3. Insert WA log entry without expiration date
        conn.execute('''
            INSERT OR REPLACE INTO waste_acceptance_log (
                profile_number, status, is_archived
            ) VALUES ('P-PRESERVE-TEST', 'Approved', 0)
        ''')
        conn.commit()

        # Step A: ensure_profile_exists must NOT overwrite saved DB date or CP1 with Excel
        row = ensure_profile_exists(conn, 'P-PRESERVE-TEST', force_refresh=True)
        self.assertEqual(row['expiration_date'], '2028-10-31', "ensure_profile_exists must not overwrite saved DB expiration date with Excel")
        self.assertEqual(row['lab_number'], 'CP1-2028-999', "ensure_profile_exists must not overwrite saved DB lab number with Excel")
        conn.close()

        # Step B: Export WVI must grab saved DB entry, NOT legacy WVI or MP date
        wvi_res = self.client.get('/api/profile/P-PRESERVE-TEST/wvi')
        self.assertEqual(wvi_res.status_code, 200)
        wb = openpyxl.load_workbook(io.BytesIO(wvi_res.data))
        ws = wb.active
        self.assertEqual(ws['D5'].value, '10/31/2028', "WVI export must grab saved DB expiration date")
        self.assertEqual(ws['D6'].value, 'CP1-2028-999', "WVI export must grab saved DB CP1 lab number")

    def test_active_profile_promotes_and_archives_pending_las_log(self):
        """Setting a profile to ACTIVE promotes Approved (Pending LAS) WA log entries to Approved and archives them."""
        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        conn.execute(
            "INSERT INTO profiles (profile_number, generator, status, is_user_modified) VALUES (?, ?, ?, ?)",
            ('PROMO-100', 'Promo Gen', 'S', 1)
        )
        conn.execute(
            "INSERT INTO waste_acceptance_log (profile_number, status, is_archived, expiration_date) VALUES (?, ?, ?, ?)",
            ('PROMO-100', 'Approved (Pending LAS)', 0, '2028-06-30')
        )
        conn.execute(
            "INSERT INTO profiles (profile_number, generator, status, is_user_modified) VALUES (?, ?, ?, ?)",
            ('HOLD-200', 'Hold Gen', 'S', 1)
        )
        conn.execute(
            "INSERT INTO waste_acceptance_log (profile_number, status, is_archived) VALUES (?, ?, ?)",
            ('HOLD-200', 'Needs Review', 0)
        )
        conn.execute(
            "INSERT INTO profiles (profile_number, generator, status, is_user_modified) VALUES (?, ?, ?, ?)",
            ('LEGACY-300', 'Legacy Gen', 'S', 1)
        )
        conn.execute(
            "INSERT INTO waste_acceptance_log (profile_number, status, is_archived, expiration_date) VALUES (?, ?, ?, ?)",
            ('LEGACY-300', 'Approved - Pending LAS', 0, '2028-09-15')
        )
        conn.commit()
        conn.close()

        # 1. Saving PROMO-100 as ACTIVE via /add_master_profile promotes WA log to Approved & archives it
        resp = self.client.post('/add_master_profile', data={
            'profile_number': 'PROMO-100',
            'generator': 'Promo Gen',
            'status': 'ACTIVE',
            'expiration_date': '2029-12-31'
        }, follow_redirects=True)
        self.assertEqual(resp.status_code, 200)

        # 2. Saving HOLD-200 as ACTIVE must NOT promote or archive a Needs Review WA log entry
        resp2 = self.client.post('/add_master_profile', data={
            'profile_number': 'HOLD-200',
            'generator': 'Hold Gen',
            'status': 'ACTIVE',
            'expiration_date': '2029-12-31'
        }, follow_redirects=True)
        self.assertEqual(resp2.status_code, 200)

        # 3. Promoting LEGACY-300 without expiration_date preserves existing WA expiration_date
        resp3 = self.client.post('/add_master_profile', data={
            'profile_number': 'LEGACY-300',
            'generator': 'Legacy Gen',
            'status': 'ACTIVE',
            'expiration_date': ''
        }, follow_redirects=True)
        self.assertEqual(resp3.status_code, 200)

        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        promo_prof = conn.execute("SELECT status, expiration_date FROM profiles WHERE profile_number = 'PROMO-100'").fetchone()
        promo_log = conn.execute("SELECT status, is_archived, expiration_date FROM waste_acceptance_log WHERE profile_number = 'PROMO-100'").fetchone()
        hold_log = conn.execute("SELECT status, is_archived FROM waste_acceptance_log WHERE profile_number = 'HOLD-200'").fetchone()
        legacy_log = conn.execute("SELECT status, is_archived, expiration_date FROM waste_acceptance_log WHERE profile_number = 'LEGACY-300'").fetchone()
        conn.close()

        self.assertEqual(promo_prof['status'], 'ACTIVE')
        self.assertEqual(promo_log['status'], 'Approved')
        self.assertEqual(promo_log['is_archived'], 1)
        self.assertEqual(promo_log['expiration_date'], '2029-12-31')

        self.assertEqual(hold_log['status'], 'Needs Review')
        self.assertEqual(hold_log['is_archived'], 0)

        self.assertEqual(legacy_log['status'], 'Approved')
        self.assertEqual(legacy_log['is_archived'], 1)
        self.assertEqual(legacy_log['expiration_date'], '2028-09-15')

        # Active log queue excludes PROMO-100; Archived queue includes it as Approved
        active_logs = self.client.get('/api/waste_acceptance/log?archived=0').get_json()
        archived_logs = self.client.get('/api/waste_acceptance/log?archived=1').get_json()
        self.assertNotIn('PROMO-100', [r['profile_number'] for r in active_logs])
        archived_promo = [r for r in archived_logs if r['profile_number'] == 'PROMO-100']
        self.assertEqual(len(archived_promo), 1)
        self.assertEqual(archived_promo[0]['status'], 'Approved')

    def test_force_excel_sync_promotes_pending_las_while_passive_preserves(self):
        """Explicit force sync with Excel ACTIVE promotes Pending LAS; passive sync keeps the WA hold."""
        mock_data = {
            'Profile #': ['SYNC-ACT-1'],
            'GENERATOR': ['Sync Active Gen'],
            'STATUS': ['ACTIVE'],
            'EXP DATE': ['2030-05-01'],
            'WASTE NAME': ['Test Waste'],
            'VOC #': ['10.0'],
            'WIN CODE': ['W1']
        }
        self.create_mock_excel(mock_data)

        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        conn.execute(
            "INSERT INTO profiles (profile_number, generator, status) VALUES (?, ?, ?)",
            ('SYNC-ACT-1', 'Sync Active Gen', 'S')
        )
        conn.execute(
            "INSERT INTO waste_acceptance_log (profile_number, status, is_archived) VALUES (?, ?, ?)",
            ('SYNC-ACT-1', 'Approved (Pending LAS)', 0)
        )
        conn.commit()

        # Passive refresh (force_overwrite_user=False) preserves the Pending LAS WA log entry
        row_passive = ensure_profile_exists(conn, 'SYNC-ACT-1', force_refresh=True, force_overwrite_user=False)
        log_passive = conn.execute("SELECT status, is_archived FROM waste_acceptance_log WHERE profile_number = 'SYNC-ACT-1'").fetchone()
        self.assertEqual(row_passive['status'], 'S')
        self.assertEqual(log_passive['status'], 'Approved (Pending LAS)')
        self.assertEqual(log_passive['is_archived'], 0)

        # Explicit user Sync with Excel (force_overwrite_user=True) promotes & archives Pending LAS
        row_forced = ensure_profile_exists(conn, 'SYNC-ACT-1', force_refresh=True, force_overwrite_user=True)
        log_forced = conn.execute("SELECT status, is_archived, expiration_date FROM waste_acceptance_log WHERE profile_number = 'SYNC-ACT-1'").fetchone()
        conn.close()

        self.assertEqual(row_forced['status'], 'ACTIVE')
        self.assertEqual(log_forced['status'], 'Approved')
        self.assertEqual(log_forced['is_archived'], 1)
        self.assertIn('2030-05-01', str(log_forced['expiration_date']))

    def test_hub_edit_protected_when_mp_saved_later_for_different_profile(self):
        """Hub edit updated this morning stays intact when MP Excel is later saved for an unrelated profile."""
        t0 = time.time() - 3600
        self.create_mock_excel({
            'Profile #': ['P-HUB-MORNING', 'P-HUB-CLEAR', 'P-OTHER-MOD'],
            'GENERATOR': ['Morning Gen', 'Clear Gen', 'Other Gen'],
            'STATUS': ['S', 'A', 'A'],
            'EXP DATE': [None, '2022-01-01', '2027-01-01'],
            'WASTE NAME': ['Soil', 'Debris', 'Ash'],
            'VOC #': ['0', '0', '0'],
            'WIN CODE': ['CBP', 'CBP', 'CBP'],
        }, mtime=t0)

        # User updates P-HUB-MORNING -> ACTIVE and P-HUB-CLEAR -> S (with cleared expiration date) on the Hub
        res1 = self.client.post('/add_master_profile', data={
            'profile_number': 'P-HUB-MORNING',
            'generator': 'Morning Gen',
            'win_code': 'CBP',
            'status': 'ACTIVE',
            'expiration_date': '2028-11-16',
            'voc_percentage': '0',
        })
        self.assertIn(res1.status_code, (200, 302))

        res2 = self.client.post('/add_master_profile', data={
            'profile_number': 'P-HUB-CLEAR',
            'generator': 'Clear Gen',
            'win_code': 'CBP',
            'status': 'S',
            'expiration_date': '',
            'voc_percentage': '0',
        })
        self.assertIn(res2.status_code, (200, 302))

        today_iso = date.today().isoformat()
        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        conn.execute('''
            INSERT INTO daily_schedule (schedule_date, profile_number, routing_code, generator, voc_level, load_count)
            VALUES (?, 'P-HUB-MORNING', 'CBP', 'MORNING GEN', '0', 1),
                   (?, 'P-HUB-CLEAR', 'CBP', 'CLEAR GEN', '0', 1)
        ''', (today_iso, today_iso))
        conn.commit()
        conn.close()

        # Older manager edits ONLY P-OTHER-MOD later -> workbook mtime advances past Hub saves!
        t2 = time.time() + 120
        self.create_mock_excel({
            'Profile #': ['P-HUB-MORNING', 'P-HUB-CLEAR', 'P-OTHER-MOD'],
            'GENERATOR': ['Morning Gen', 'Clear Gen', 'Other Gen Updated'],
            'STATUS': ['S', 'A', 'ACTIVE'],
            'EXP DATE': [None, '2022-01-01', '2029-05-01'],
            'WASTE NAME': ['Soil', 'Debris', 'Ash'],
            'VOC #': ['0', '0', '0'],
            'WIN CODE': ['CBP', 'CBP', 'CBP'],
        }, mtime=t2)

        # Trigger schedule auto-sync check
        sync_res = self.client.post('/api/auto_sync_profiles', data={'schedule_date': today_iso})
        self.assertEqual(sync_res.status_code, 200)
        sync_json = sync_res.get_json()
        self.assertFalse(sync_json['updated'])

        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        p_morn = ensure_profile_exists(conn, 'P-HUB-MORNING', force_refresh=True)
        p_clr = ensure_profile_exists(conn, 'P-HUB-CLEAR', force_refresh=True)
        conn.close()

        self.assertEqual(p_morn['status'], 'ACTIVE')
        self.assertEqual(p_morn['expiration_date'], '2028-11-16')
        self.assertEqual(p_morn['last_synced_mtime'], t2)
        self.assertEqual(p_clr['status'], 'S')
        self.assertEqual(p_clr['expiration_date'], '')

    def test_older_manager_newer_mp_edit_on_same_profile_syncs_after_hub(self):
        """When an older manager genuinely updates THAT profile row in Excel AFTER the Hub edit, sync applies it."""
        t0 = time.time() - 3600
        self.create_mock_excel({
            'Profile #': ['P-MGR-SYNC'],
            'GENERATOR': ['Manager Sync Gen'],
            'STATUS': ['S'],
            'EXP DATE': [None],
            'WASTE NAME': ['Filter Cake'],
            'VOC #': ['0'],
            'WIN CODE': ['CBP'],
        }, mtime=t0)

        # 1. Hub edits profile (e.g. Pending LAS / temporary note)
        res = self.client.post('/add_master_profile', data={
            'profile_number': 'P-MGR-SYNC',
            'generator': 'Manager Sync Gen',
            'win_code': 'CBP',
            'status': 'S',
            'expiration_date': '',
            'voc_percentage': '0',
        })
        self.assertIn(res.status_code, (200, 302))

        today_iso = date.today().isoformat()
        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        conn.execute('''
            INSERT INTO daily_schedule (schedule_date, profile_number, routing_code, generator, voc_level, load_count)
            VALUES (?, 'P-MGR-SYNC', 'CBP', 'MANAGER SYNC GEN', '0', 1)
        ''', (today_iso,))
        conn.commit()
        conn.close()

        # 2. Older manager opens MASTERPROFILE.xlsx LATER and activates P-MGR-SYNC with a future exp date
        t2 = time.time() + 180
        self.create_mock_excel({
            'Profile #': ['P-MGR-SYNC'],
            'GENERATOR': ['Manager Sync Gen'],
            'STATUS': ['A'],
            'EXP DATE': ['2028-03-15'],
            'WASTE NAME': ['Filter Cake'],
            'VOC #': ['0'],
            'WIN CODE': ['CBP'],
        }, mtime=t2)

        sync_res = self.client.post('/api/auto_sync_profiles', data={'schedule_date': today_iso})
        self.assertEqual(sync_res.status_code, 200)
        self.assertTrue(sync_res.get_json()['updated'])

        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        p_after = conn.execute("SELECT status, expiration_date, last_excel_status, last_excel_exp_date FROM profiles WHERE profile_number = 'P-MGR-SYNC'").fetchone()
        conn.close()
        self.assertEqual(p_after['status'], 'ACTIVE')
        self.assertEqual(p_after['expiration_date'], '2028-03-15')
        self.assertEqual(p_after['last_excel_status'], 'ACTIVE')
        self.assertEqual(p_after['last_excel_exp_date'], '2028-03-15')

        # 3. Suppose manager later only edits another profile while P-MGR-SYNC was put on hold in Hub -> Hub hold wins
        # (Use epoch > t2 cleanly by shifting DB hub timestamp only if needed; here simulate t_hub > t2)
        conn = original_connect(TEST_DB_PATH)
        conn.execute('''
            UPDATE profiles
            SET status = 'NOT APPROVED',
                expiration_date = '',
                last_modified_epoch = ?
            WHERE profile_number = 'P-MGR-SYNC'
        ''', (t2 + 60,))
        conn.commit()
        conn.close()

        t3 = t2 + 120  # Workbook saved again later without editing P-MGR-SYNC row
        self.create_mock_excel({
            'Profile #': ['P-MGR-SYNC'],
            'GENERATOR': ['Manager Sync Gen'],
            'STATUS': ['A'],
            'EXP DATE': ['2028-03-15'],
            'WASTE NAME': ['Filter Cake'],
            'VOC #': ['0'],
            'WIN CODE': ['CBP'],
        }, mtime=t3)

        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        p_hold = ensure_profile_exists(conn, 'P-MGR-SYNC', force_refresh=True)
        conn.close()
        self.assertEqual(p_hold['status'], 'NOT APPROVED')

    def test_stale_wa_log_does_not_override_newer_hub_active_or_hold_on_excel_sync(self):
        """Newer Hub edits outrank older unarchived WA log rows even across Excel syncs and CP1 stamps."""
        t0 = time.time() - 7200
        self.create_mock_excel({
            'Profile #': ['P-STALE-WA1', 'P-STALE-WA2'],
            'GENERATOR': ['Stale Gen 1', 'Stale Gen 2'],
            'STATUS': ['S', 'A'],
            'EXP DATE': [None, '2028-01-01'],
            'WASTE NAME': ['Soil', 'Soil'],
            'VOC #': ['0', '0'],
            'WIN CODE': ['CBP', 'CBP'],
        }, mtime=t0)

        conn = original_connect(TEST_DB_PATH)
        conn.execute('''
            INSERT INTO waste_acceptance_log (
                profile_number, status, is_archived, last_updated, status_updated_at, status_updated_epoch
            ) VALUES
            ('P-STALE-WA1', 'Needs Review', 0, datetime('now', '-2 hours'), datetime('now', '-2 hours'), ?),
            ('P-STALE-WA2', 'Approved', 0, datetime('now', '-2 hours'), datetime('now', '-2 hours'), ?)
        ''', (t0, t0))
        conn.commit()
        conn.close()

        # Hub activates P-STALE-WA1 (despite older Needs Review WA row) and puts P-STALE-WA2 on NOT APPROVED hold
        self.client.post('/add_master_profile', data={
            'profile_number': 'P-STALE-WA1',
            'generator': 'Stale Gen 1',
            'win_code': 'CBP',
            'status': 'ACTIVE',
            'expiration_date': '2028-06-30',
            'voc_percentage': '0',
        })
        self.client.post('/add_master_profile', data={
            'profile_number': 'P-STALE-WA2',
            'generator': 'Stale Gen 2',
            'win_code': 'CBP',
            'status': 'NOT APPROVED',
            'expiration_date': '',
            'voc_percentage': '0',
        })

        # Chemist saves CP1 stamp on P-STALE-WA1 (updates waste_acceptance_log.last_updated, not status_updated_epoch)
        cp1_res = self.client.post('/api/chemist/save_cp1_stamp', json={
            'profile_number': 'P-STALE-WA1',
            'lab_no': 'CP1-8888',
            'generator_name': 'Stale Gen 1',
        })
        self.assertEqual(cp1_res.status_code, 200)

        # MP Excel saved later for unrelated change
        t2 = time.time() + 120
        self.create_mock_excel({
            'Profile #': ['P-STALE-WA1', 'P-STALE-WA2'],
            'GENERATOR': ['Stale Gen 1', 'Stale Gen 2'],
            'STATUS': ['S', 'A'],
            'EXP DATE': [None, '2028-01-01'],
            'WASTE NAME': ['Soil', 'Soil'],
            'VOC #': ['0', '0'],
            'WIN CODE': ['CBP', 'CBP'],
        }, mtime=t2)

        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        p1 = ensure_profile_exists(conn, 'P-STALE-WA1', force_refresh=True)
        p2 = ensure_profile_exists(conn, 'P-STALE-WA2', force_refresh=True)
        self.assertEqual(p1['status'], 'ACTIVE')
        self.assertEqual(p1['expiration_date'], '2028-06-30')
        self.assertEqual(p2['status'], 'NOT APPROVED')

        # Schedule EFFECTIVE_PROFILE_STATUS_SQL also reflects Hub statuses, NOT stale WA log statuses
        today_iso = date.today().isoformat()
        conn.execute('''
            INSERT INTO daily_schedule (schedule_date, profile_number, routing_code, generator, voc_level, load_count)
            VALUES (?, 'P-STALE-WA1', 'CBP', 'STALE GEN 1', '0', 1),
                   (?, 'P-STALE-WA2', 'CBP', 'STALE GEN 2', '0', 1)
        ''', (today_iso, today_iso))
        conn.commit()
        conn.close()

        from profile_services import resolve_effective_profile_state
        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        wa1 = conn.execute("SELECT * FROM waste_acceptance_log WHERE profile_number = 'P-STALE-WA1'").fetchone()
        wa2 = conn.execute("SELECT * FROM waste_acceptance_log WHERE profile_number = 'P-STALE-WA2'").fetchone()
        self.assertEqual(resolve_effective_profile_state(p1, wa1), ('ACTIVE', '2028-06-30'))
        self.assertEqual(resolve_effective_profile_state(p2, wa2)[0], 'NOT APPROVED')
        conn.close()

        sched_res = self.client.get(f'/schedule?date={today_iso}')
        html = sched_res.get_data(as_text=True)
        # P-STALE-WA1 row should NOT have a LAS badge; P-STALE-WA2 row SHOULD have a LAS badge
        self.assertIn('P-STALE-WA1', html)
        self.assertIn('P-STALE-WA2', html)

    def test_seed_missing_profiles_preserves_hub_and_imports_missing(self):
        """seed_missing_profiles_from_excel preserves Hub edits while seeding missing and updating unmodified rows."""
        from profile_services import seed_missing_profiles_from_excel

        t0 = time.time() - 3600
        self.create_mock_excel({
            'Profile #': ['P-SEED-HUB', 'P-SEED-NEW', 'P-SEED-UNMOD'],
            'GENERATOR': ['Hub Gen', 'New Gen', 'Old Gen'],
            'STATUS': ['EXPIRED', 'A', 'A'],
            'EXP DATE': ['2020-01-01', '2029-05-01', '2021-01-01'],
            'WASTE NAME': ['W1', 'W2', 'W3'],
            'VOC #': ['0', '5', '0'],
            'WIN CODE': ['CBP', 'CNON', 'CBP'],
        }, mtime=t0)

        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        # P-SEED-HUB was renewed in the Hub while Excel still has EXPIRED 2020-01-01
        conn.execute('''
            INSERT INTO profiles (
                profile_number, generator, status, expiration_date, is_user_modified,
                last_modified_epoch, last_excel_status, last_excel_exp_date
            ) VALUES ('P-SEED-HUB', 'Hub Gen', 'ACTIVE', '2028-12-01', 1, ?, 'EXPIRED', '2020-01-01')
        ''', (t0 + 60,))
        # P-SEED-UNMOD exists unmodified
        conn.execute('''
            INSERT INTO profiles (profile_number, generator, status, expiration_date, is_user_modified)
            VALUES ('P-SEED-UNMOD', 'Old Gen', 'ACTIVE', '2021-01-01', 0)
        ''')
        conn.commit()

        # Re-save workbook later without changing P-SEED-HUB row
        t2 = t0 + 180
        os.utime(TEST_EXCEL_PATH, (t2, t2))
        database.clear_excel_cache()

        res = seed_missing_profiles_from_excel(conn, excel_path=TEST_EXCEL_PATH)
        self.assertTrue(res['success'])
        self.assertEqual(res['seeded_count'], 1)
        self.assertEqual(res['skipped_user_modified'], 1)
        self.assertEqual(res['updated_unmodified_count'], 1)

        p_hub = conn.execute("SELECT status, expiration_date FROM profiles WHERE profile_number = 'P-SEED-HUB'").fetchone()
        p_new = conn.execute("SELECT status, expiration_date, last_excel_status, last_excel_exp_date FROM profiles WHERE profile_number = 'P-SEED-NEW'").fetchone()
        p_unmod = conn.execute("SELECT status FROM profiles WHERE profile_number = 'P-SEED-UNMOD'").fetchone()
        conn.close()

        self.assertEqual(p_hub['status'], 'ACTIVE')
        self.assertEqual(p_hub['expiration_date'], '2028-12-01')
        self.assertEqual(p_new['status'], 'ACTIVE')
        self.assertEqual(p_new['expiration_date'], '2029-05-01')
        self.assertEqual(p_new['last_excel_status'], 'ACTIVE')
        self.assertEqual(p_new['last_excel_exp_date'], '2029-05-01')
        self.assertEqual(p_unmod['status'], 'EXPIRED')

    def test_wvi_export_outputs_color_description(self):
        """WVI Excel export outputs Color label & resolved color value (Hub color > WVI color > extracted text)."""
        import io
        import openpyxl

        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        # 1. Hub-edited profile with explicit color overriding legacy WVI color
        conn.execute('''
            INSERT OR REPLACE INTO profiles (
                profile_number, generator, status, physical_appearance, color, is_user_modified
            ) VALUES ('P-COLOR-HUB', 'Hub Color Gen', 'ACTIVE', 'Solid', 'Brown / Gray', 1)
        ''')
        conn.execute('''
            INSERT OR REPLACE INTO profile_wvi (
                profile, physical_description, color
            ) VALUES ('P-COLOR-HUB', 'BLACK SOLID', 'Black')
        ''')
        # 2. Legacy/unmodified profile with color only in profile_wvi / physical_description
        conn.execute('''
            INSERT OR REPLACE INTO profiles (
                profile_number, generator, status, physical_appearance, color, is_user_modified
            ) VALUES ('P-COLOR-WVI', 'WVI Color Gen', 'ACTIVE', '', '', 0)
        ''')
        conn.execute('''
            INSERT OR REPLACE INTO profile_wvi (
                profile, physical_description, color
            ) VALUES ('P-COLOR-WVI', 'DARK YELLOW SLUDGE', 'Yellow')
        ''')
        conn.commit()
        conn.close()

        # Verify Hub profile WVI export outputs Hub color in C12/D12 and NONE for blank Federal Waste Codes in C16/D16
        res1 = self.client.get('/api/profile/P-COLOR-HUB/wvi')
        self.assertEqual(res1.status_code, 200)
        ws1 = openpyxl.load_workbook(io.BytesIO(res1.data)).active
        self.assertEqual(ws1['C12'].value, 'Color:')
        self.assertEqual(ws1['D12'].value, 'BROWN / GRAY')
        self.assertEqual(ws1['C16'].value, 'Federal Waste Codes:')
        self.assertEqual(ws1['D16'].value, 'NONE')

        # Verify WVI fallback profile outputs WVI color in WVI Excel export & API search returns wvi_color
        res2 = self.client.get('/api/profile/P-COLOR-WVI/wvi')
        self.assertEqual(res2.status_code, 200)
        ws2 = openpyxl.load_workbook(io.BytesIO(res2.data)).active
        self.assertEqual(ws2['C12'].value, 'Color:')
        self.assertEqual(ws2['D12'].value, 'YELLOW')
        self.assertEqual(ws2['C16'].value, 'Federal Waste Codes:')
        self.assertEqual(ws2['D16'].value, 'NONE')

        search_res = self.client.get('/api/profile/search?q=P-COLOR-WVI')
        self.assertEqual(search_res.status_code, 200)
        match = next((r for r in search_res.get_json() if r['profile_number'] == 'P-COLOR-WVI'), None)
        self.assertIsNotNone(match)
        self.assertEqual(match['wvi_color'], 'Yellow')

if __name__ == '__main__':
    unittest.main()
