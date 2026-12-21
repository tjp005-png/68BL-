# test_stu_redesign.py
import os
import unittest
import sqlite3
import json

import shared_state
original_db_path = shared_state.DB_PATH
original_env_db_path = os.environ.get('DB_PATH')

# Setup mock database path
TEST_DB_PATH = os.path.abspath('unit_test.db')
os.environ['DB_PATH'] = TEST_DB_PATH
shared_state.DB_PATH = TEST_DB_PATH

# Patch connect globally so the Flask app uses our test database
original_connect = sqlite3.connect
def mock_connect(database, *args, **kwargs):
    return original_connect(TEST_DB_PATH, *args, **kwargs)
sqlite3.connect = mock_connect

# Now import our app and route blueprints
from app import app, upgrade_db

class TestSTURedesignFlow(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        app.config['TESTING'] = True
        cls.client = app.test_client()

    @classmethod
    def tearDownClass(cls):
        sqlite3.connect = original_connect
        shared_state.DB_PATH = original_db_path
        if original_env_db_path is not None:
            os.environ['DB_PATH'] = original_env_db_path
        else:
            os.environ.pop('DB_PATH', None)

    def setUp(self):
        # Clear tables instead of deleting the DB file to avoid Windows lock issues
        conn = original_connect(TEST_DB_PATH)
        try:
            conn.execute("DELETE FROM profiles")
            conn.execute("DELETE FROM drum_inventory")
            conn.execute("DELETE FROM drum_lab_queue")
            conn.execute("DELETE FROM daily_schedule")
            conn.execute("DELETE FROM waste_acceptance_log")
            conn.commit()
        except sqlite3.OperationalError:
            pass
        finally:
            conn.close()

        upgrade_db()
        self.populate_base_data()

    def tearDown(self):
        # Connection close is handled, we don't force delete files on teardown
        pass

    def populate_base_data(self):
        conn = original_connect(TEST_DB_PATH)
        import os
        from shared_state import MASTER_EXCEL_PATH
        excel_mtime = None
        if os.path.exists(MASTER_EXCEL_PATH):
            try:
                excel_mtime = os.path.getmtime(MASTER_EXCEL_PATH)
            except:
                pass
        try:
            conn.execute('''
                INSERT OR REPLACE INTO profiles (profile_number, generator, status, waste_description, win_code, voc_percentage, special_handling, last_synced_mtime)
                VALUES ('P-STU-TEST', 'Test Generator', 'ACTIVE', 'STU Drum Waste Description', 'BL', 10.0, 'None', ?)
            ''', (excel_mtime,))
            conn.commit()
        finally:
            conn.close()

    def test_stu_hub_default_view_is_inventory(self):
        """Test default /stu/hub route lands on STU Yard Inventory"""
        response = self.client.get('/stu/hub')
        self.assertEqual(response.status_code, 200)
        html = response.data.decode('utf-8')
        self.assertIn('Active STU Inventory', html)
        self.assertIn('Active Inventory Queue', html)
        self.assertNotIn('<h2 class="workbench-card-title">Active Loads in Progress</h2>', html)

    def test_stu_hub_pipeline(self):
        """Test STU hub pipeline view"""
        response = self.client.get('/stu/hub?view=pipeline')
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'Active Sampling Pipeline', response.data)

    def test_end_to_end_stu_workflow(self):
        """Test complete flow: PDF sampling setup -> Chemist bulk -> WA Checklist -> Finalize"""
        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        
        # 1. Simulating generating sampling packet: create drum inventory and lab queue records
        job_id = "LOAD-999"
        
        # Insert 3 drums in inventory
        conn.execute('''
            INSERT INTO drum_inventory (track_no, inb_prof, manifest, process_type, weight, job_id, import_date)
            VALUES 
            ('DRUM-001', 'P-STU-TEST', 'MAN-999', 'PENDING SAMPLING', 400.0, ?, '2026-05-27'),
            ('DRUM-002', 'P-STU-TEST', 'MAN-999', 'PENDING SAMPLING', 410.0, ?, '2026-05-27'),
            ('DRUM-003', 'P-STU-TEST', 'MAN-999', 'PENDING SAMPLING', 390.0, ?, '2026-05-27')
        ''', (job_id, job_id, job_id))
        
        # Insert 1 lab record for DRUM-001
        conn.execute('''
            INSERT INTO drum_lab_queue (job_id, drum_id, profile, manifest, tests_required, status)
            VALUES (?, 'DRUM-001', 'P-STU-TEST', 'MAN-999', 'FingerPrint', 'PENDING')
        ''', (job_id,))
        conn.commit()

        # Let's verify they exist
        inv_count = conn.execute("SELECT COUNT(*) FROM drum_inventory WHERE job_id = ?", (job_id,)).fetchone()[0]
        self.assertEqual(inv_count, 3)
        lab_count = conn.execute("SELECT COUNT(*) FROM drum_lab_queue WHERE job_id = ?", (job_id,)).fetchone()[0]
        self.assertEqual(lab_count, 1)
        conn.close()

        # 2. Chemist bulk grid GET
        res_grid = self.client.get(f'/chemist/drums/bulk/{job_id}')
        self.assertEqual(res_grid.status_code, 200)
        self.assertTrue(b'CHEMIST DRUM ENTRY GRID' in res_grid.data or b'Chemist Hood' in res_grid.data)

        # 3. Chemist bulk submit POST
        # Fetch the lab record id from DB
        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        lab_row = conn.execute("SELECT id FROM drum_lab_queue WHERE job_id = ?", (job_id,)).fetchone()
        lab_db_id = lab_row['id']
        conn.close()

        # Submit data
        res_submit = self.client.post('/chemist/drums/bulk/submit', data={
            'job_id': job_id,
            'drum_db_id': [str(lab_db_id)],
            f'status_{lab_db_id}': 'COMPLETED',
            f'notes_{lab_db_id}': 'Looks clean',
            f'flashpoint_{lab_db_id}': '>200',
            f'cyanide_{lab_db_id}': 'No',
            f'sulfide_{lab_db_id}': 'Negative',
            f'oxidation_{lab_db_id}': 'No',
            f'ph_{lab_db_id}': '7.2',
            f'voc_{lab_db_id}': '4.5'
        })
        self.assertEqual(res_submit.status_code, 302) # Redirect to STU Hub

        # Verify database updated
        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        updated_lab = conn.execute("SELECT * FROM drum_lab_queue WHERE id = ?", (lab_db_id,)).fetchone()
        self.assertEqual(updated_lab['status'], 'COMPLETED')
        self.assertEqual(updated_lab['ph_result'], 7.2)
        self.assertEqual(updated_lab['voc_result'], 4.5)
        self.assertEqual(updated_lab['notes'], 'Looks clean')
        conn.close()

        # 4. Waste Acceptance Checklist GET
        res_checklist = self.client.get(f'/waste_acceptance/checklist/{job_id}')
        self.assertEqual(res_checklist.status_code, 200)
        self.assertIn(b'WIN ENTRY CHECKLIST', res_checklist.data)
        self.assertIn(b'DRUM-001', res_checklist.data)

        # 5. Waste Acceptance check off /mark_coded AJAX POST
        res_mark = self.client.post('/waste_acceptance/mark_coded', 
                                    data=json.dumps({'lab_id': lab_db_id, 'coded': 1}),
                                    content_type='application/json')
        self.assertEqual(res_mark.status_code, 200)
        mark_data = json.loads(res_mark.data.decode('utf-8'))
        self.assertTrue(mark_data['success'])

        # Verify DB coded state
        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        coded_lab = conn.execute("SELECT coded_in_win FROM drum_lab_queue WHERE id = ?", (lab_db_id,)).fetchone()
        self.assertEqual(coded_lab['coded_in_win'], 1)
        conn.close()

        # 6. Waste Acceptance Finalize Load POST
        res_finalize = self.client.post('/waste_acceptance/finalize_load', data={'job_id': job_id})
        self.assertEqual(res_finalize.status_code, 302) # Redirect to pipeline

        # Verify entire load is pushed to Active STU Inventory (process_type='TESTED')
        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        drums = conn.execute("SELECT * FROM drum_inventory WHERE job_id = ?", (job_id,)).fetchall()
        for d in drums:
            self.assertEqual(d['process_type'], 'TESTED')
            # Sampled drum should have result transferred
            if d['track_no'] == 'DRUM-001':
                self.assertEqual(d['ph'], 7.2)
                self.assertEqual(d['voc_ppm'], 4.5)
            else:
                # Non-sampled drums shouldn't have sample results, or at least they are now TESTED
                pass
                
        # Verify lab queue is FINAL CODED
        lab_row = conn.execute("SELECT status FROM drum_lab_queue WHERE job_id = ?", (job_id,)).fetchone()
        self.assertEqual(lab_row['status'], 'FINAL CODED')
        conn.close()

    def test_chemist_drums_queue_and_scan(self):
        """Test STU drum queue list view and barcode scanner check-in API"""
        job_id = "LOAD-777"
        from datetime import date
        conn = original_connect(TEST_DB_PATH)
        conn.execute('''
            INSERT INTO drum_lab_queue (job_id, drum_id, profile, manifest, tests_required, status, created_at)
            VALUES (?, 'DRUM-SCAN', 'P-STU-TEST', 'MAN-777', 'FingerPrint', 'PENDING', ?)
        ''', (job_id, date.today().isoformat()))
        conn.commit()
        conn.close()

        # Check consolidated queue view (/chemist/drums -> /stu/hub?view=pipeline)
        res = self.client.get('/chemist/drums', follow_redirects=True)
        self.assertEqual(res.status_code, 200)
        self.assertIn(b'LOAD-777', res.data)

        # Check-in scan API POST
        res_scan = self.client.post('/api/chemist/check_in_drum', 
                                    data=json.dumps({'drum_id': 'DRUM-SCAN'}),
                                    content_type='application/json')
        self.assertEqual(res_scan.status_code, 200)
        data = json.loads(res_scan.data.decode('utf-8'))
        self.assertTrue(data['success'])
        self.assertEqual(data['job_id'], job_id)

        # Verify DB state
        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        drum = conn.execute("SELECT status FROM drum_lab_queue WHERE drum_id = 'DRUM-SCAN'").fetchone()
        self.assertEqual(drum['status'], 'RECEIVED')
        conn.close()

    def test_permitted_codes(self):
        """Test that D80L, LLF, and CBPR are part of the permitted STU WIN codes"""
        from stu_services import PERMITTED_CODES as pc_services
        from app import PERMITTED_CODES as pc_app
        self.assertIn('D80L', pc_services)
        self.assertIn('D80L', pc_app)
        self.assertIn('LLF', pc_services)
        self.assertIn('LLF', pc_app)
        self.assertIn('CBPR', pc_services)
        self.assertIn('CBPR', pc_app)

    def test_add_schedule_dates(self):
        """Test that scheduling a profile via /add_schedule correctly parses dates and inserts them"""
        res = self.client.post('/add_schedule', data={
            'selected_dates': '2026-05-30, 2026-05-31',
            'profile_number': 'P-STU-TEST',
            'load_count': '2',
            'generator': 'Test Generator',
            'waste_type': 'WASTE PICKUP',
            'sales_order': 'SO-1234',
            'routing_code': 'BL',
            'scheduler_initials': 'TS',
            'special_notes': 'Testing schedule addition',
            'voc_level': '10'
        })
        self.assertEqual(res.status_code, 302) # Redirects to schedule portal

        # Verify DB entries
        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        rows = conn.execute("SELECT * FROM daily_schedule WHERE profile_number = 'P-STU-TEST' ORDER BY schedule_date ASC").fetchall()
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]['schedule_date'], '2026-05-30')
        self.assertEqual(rows[1]['schedule_date'], '2026-05-31')
        self.assertEqual(rows[0]['sales_order'], 'SO-1234')
        self.assertEqual(rows[0]['generator'].upper(), 'TEST GENERATOR')
        self.assertIsNotNone(rows[0]['series_id'])
        self.assertEqual(rows[0]['series_id'], rows[1]['series_id'])
        conn.close()

    def test_container_ba_parsing(self):
        """Test regex parsing of container quantity/size with 'BA' and '5 BA'"""
        import re
        regex = r'\b(?:(\d{1,4}\s?(?:DM|DF|DP|CF|TP|GAL|G|TT|FBIN|BIN|BA))|((?:PAL|BAG|BA|CTN|BOX|CY|YARD|YD|FBIN|BIN)))\b'
        
        # Test digit-preceded container size
        match1 = re.search(regex, "5 BA", re.IGNORECASE)
        self.assertIsNotNone(match1)
        size1 = (match1.group(1) if match1.group(1) else match1.group(2)).upper()
        self.assertEqual(size1, "5 BA")

        # Test standalone container size
        match2 = re.search(regex, "BA", re.IGNORECASE)
        self.assertIsNotNone(match2)
        size2 = (match2.group(1) if match2.group(1) else match2.group(2)).upper()
        self.assertEqual(size2, "BA")

        # Test another digit-preceded size
        match3 = re.search(regex, "12 DM", re.IGNORECASE)
        self.assertIsNotNone(match3)
        size3 = (match3.group(1) if match3.group(1) else match3.group(2)).upper()
        self.assertEqual(size3, "12 DM")

    def test_upload_vpi(self):
        """Test uploading a VPI CSV file and verifying database ingestion and pending preservation"""
        import io
        from datetime import date, timedelta
        
        today = date.today()
        scan_date_4_days_ago = (today - timedelta(days=4)).strftime('%m/%d/%Y')
        
        # 1. Insert a pending sampling drum received today to verify it gets preserved during upload
        conn = original_connect(TEST_DB_PATH)
        conn.execute('''
            INSERT INTO drum_inventory (track_no, inb_prof, manifest, process_type, weight, ph, age, voc_ppm, voc_weight, import_date, job_id, status)
            VALUES ('DRUM-PENDING', 'P-STU-TEST', 'MAN-111', 'PENDING SAMPLING', 100.0, 7.0, 10.0, 10.0, 1000.0, ?, 'JOB-111', 'PLANT RECEIVED')
        ''', (today.isoformat(),))
        # Insert a rejected drum that WILL be in the VPI file (case-insensitive test)
        conn.execute('''
            INSERT INTO drum_inventory (track_no, inb_prof, manifest, process_type, weight, ph, age, voc_ppm, voc_weight, import_date, job_id, status, reject_notes, outgoing_manifest)
            VALUES ('drum-rejected-in-vpi', 'P-STU-TEST', 'MAN-111', 'direct land haz', 300.0, 7.0, 5.0, 0.0, 0.0, '2026-06-01', 'JOB-111', 'REJECTED', 'Failed pH test', 'OUT-123')
        ''')
        # Insert an old rejected drum that WILL NOT be in the VPI file (older than 3 days, no active job -> cleaned out)
        conn.execute('''
            INSERT INTO drum_inventory (track_no, inb_prof, manifest, process_type, weight, ph, age, voc_ppm, voc_weight, import_date, job_id, status, reject_notes, outgoing_manifest)
            VALUES ('DRUM-REJECTED-MISSING', 'P-STU-TEST', 'MAN-111', 'direct land haz', 320.0, 7.0, 5.0, 0.0, 0.0, '2026-06-01', NULL, 'REJECTED', 'Leaking container', 'OUT-456')
        ''')
        # Insert an old PLANT RECEIVED drum that WILL NOT be in the VPI file (should be deleted)
        conn.execute('''
            INSERT INTO drum_inventory (track_no, inb_prof, manifest, process_type, weight, ph, age, voc_ppm, voc_weight, import_date, job_id, status)
            VALUES ('DRUM-PLANT-MISSING', 'P-STU-TEST', 'MAN-111', 'direct land haz', 100.0, 7.0, 10.0, 10.0, 1000.0, '2026-06-01', NULL, 'PLANT RECEIVED')
        ''')
        # Insert a FINAL CODED drum imported today that WILL NOT be in the VPI file (should be deleted upon fresh upload)
        conn.execute('''
            INSERT INTO drum_inventory (track_no, inb_prof, manifest, process_type, weight, ph, age, voc_ppm, voc_weight, import_date, job_id, status)
            VALUES ('DRUM-FINAL-CODED-MISSING', 'P-STU-TEST', 'MAN-111', 'direct land haz', 100.0, 7.0, 10.0, 10.0, 1000.0, ?, NULL, 'FINAL CODED')
        ''', (today.isoformat(),))
        # Insert a PLANT RECEIVED drum that WILL be in the VPI file (should change to FINAL CODED)
        conn.execute('''
            INSERT INTO drum_inventory (track_no, inb_prof, manifest, process_type, weight, ph, age, voc_ppm, voc_weight, import_date, job_id, status)
            VALUES ('DRUM-PLANT-FOUND', 'P-STU-TEST', 'MAN-111', 'direct land haz', 100.0, 7.0, 10.0, 10.0, 1000.0, '2026-06-01', 'JOB-111', 'PLANT RECEIVED')
        ''')
        conn.commit()
        conn.close()

        csv_data = (
            f"Track No,Process Type,Weight,pH,Inb Prof,Age,Type,Area,Last Scan Date\n"
            f"DRUM-NEW,direct land haz,450.0,6.5,P-STU-TEST,5.0,DM,Area-51,{scan_date_4_days_ago}\n"
            f"DRUM-PENDING-OVERWRITE,pending sampling,200.0,8.0,P-STU-TEST,2.0,DM,Area-52,{scan_date_4_days_ago}\n"
            f"DRUM-HEAVY-BULK,direct land nh,42000.0,7.0,P-STU-TEST,5.0,Roll-Off,Area-53,{scan_date_4_days_ago}\n"
            f"DRUM-HEAVY-PUT,put pile,35000.0,7.0,P-STU-TEST,5.0,Roll-Off,Cell 34 Open,{scan_date_4_days_ago}\n"
            f"DRUM-REJECTED-IN-VPI,direct land haz,300.0,7.0,P-STU-TEST,5.0,DM,Area-51,{scan_date_4_days_ago}\n"
            f"DRUM-PLANT-FOUND,direct land haz,100.0,7.0,P-STU-TEST,5.0,DM,Area-51,{scan_date_4_days_ago}\n"
        )
        
        data = {
            'vpi_file': (io.BytesIO(csv_data.encode('utf-8')), 'test_vpi.csv')
        }
        
        response = self.client.post('/upload_vpi', data=data, content_type='multipart/form-data')
        self.assertEqual(response.status_code, 302)

        # Verify DB contents
        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        
        # The new drum DRUM-NEW should be in inventory with status 'FINAL CODED'
        row_new = conn.execute("SELECT * FROM drum_inventory WHERE track_no = 'DRUM-NEW'").fetchone()
        self.assertIsNotNone(row_new)
        self.assertEqual(row_new['process_type'], 'DIRECT LAND HAZ')
        self.assertEqual(row_new['location'], 'Area-51')
        self.assertEqual(row_new['status'], 'FINAL CODED')
        self.assertEqual(row_new['last_scan_date'], scan_date_4_days_ago)

        # By default (preserve_pipeline=False), drums omitted from VPI are cleared out (coding situation not live yet)
        row_pending = conn.execute("SELECT * FROM drum_inventory WHERE track_no = 'DRUM-PENDING'").fetchone()
        self.assertIsNone(row_pending, "Omitted drum must be cleared out by default")

        # Verify that DRUM-HEAVY-BULK was excluded (since weight > 5000 and not put pile)
        row_heavy_bulk = conn.execute("SELECT * FROM drum_inventory WHERE track_no = 'DRUM-HEAVY-BULK'").fetchone()
        self.assertIsNone(row_heavy_bulk)

        # Verify that DRUM-HEAVY-PUT was imported (since it is a put pile)
        row_heavy_put = conn.execute("SELECT * FROM drum_inventory WHERE track_no = 'DRUM-HEAVY-PUT'").fetchone()
        self.assertIsNotNone(row_heavy_put)
        self.assertEqual(row_heavy_put['process_type'], 'PUT PILE')

        # Verify that drum-rejected-in-vpi preserved its REJECTED status and notes
        row_rejected_in = conn.execute("SELECT * FROM drum_inventory WHERE TRIM(UPPER(track_no)) = 'DRUM-REJECTED-IN-VPI'").fetchone()
        self.assertIsNotNone(row_rejected_in)
        self.assertEqual(row_rejected_in['status'], 'REJECTED')
        self.assertEqual(row_rejected_in['reject_notes'], 'Failed pH test')
        self.assertEqual(row_rejected_in['outgoing_manifest'], 'OUT-123')

        # Verify that DRUM-REJECTED-MISSING (omitted from CSV, old date, no active job) was cleaned out / deleted
        row_rejected_missing = conn.execute("SELECT * FROM drum_inventory WHERE TRIM(UPPER(track_no)) = 'DRUM-REJECTED-MISSING'").fetchone()
        self.assertIsNone(row_rejected_missing)

        # Verify that DRUM-PLANT-MISSING was deleted
        row_plant_missing = conn.execute("SELECT * FROM drum_inventory WHERE track_no = 'DRUM-PLANT-MISSING'").fetchone()
        self.assertIsNone(row_plant_missing)

        # Verify that DRUM-FINAL-CODED-MISSING was deleted (even though imported today, it dropped off VPI)
        row_final_missing = conn.execute("SELECT * FROM drum_inventory WHERE track_no = 'DRUM-FINAL-CODED-MISSING'").fetchone()
        self.assertIsNone(row_final_missing)

        # Verify that DRUM-PLANT-FOUND was changed to FINAL CODED
        row_plant_found = conn.execute("SELECT * FROM drum_inventory WHERE track_no = 'DRUM-PLANT-FOUND'").fetchone()
        self.assertIsNotNone(row_plant_found)
        self.assertEqual(row_plant_found['status'], 'FINAL CODED')

        conn.close()
        
        # Now verify the STU hub returns the scan date calculations
        hub_res = self.client.get('/stu/hub?view=inventory')
        self.assertEqual(hub_res.status_code, 200)
        self.assertIn(b'4 days', hub_res.data)
        self.assertIn(b'Last Scanned', hub_res.data)

    def test_manual_status_update(self):
        """Test manually updating drum status using the UPDATE_STATUS action (both Form POST and AJAX)"""
        conn = original_connect(TEST_DB_PATH)
        # Insert a drum
        conn.execute('''
            INSERT INTO drum_inventory (track_no, inb_prof, process_type, status, reject_notes, outgoing_manifest)
            VALUES ('DRUM-UPDATE-TEST', 'P-STU-TEST', 'direct land haz', 'FINAL CODED', 'Some old notes', 'OUT-OLD')
        ''')
        conn.commit()
        
        drum_row = conn.execute("SELECT id FROM drum_inventory WHERE track_no = 'DRUM-UPDATE-TEST'").fetchone()
        drum_id = drum_row[0]
        conn.close()
        
        # 1. Update status to MISSING via redirect POST
        response = self.client.post('/stu/drum_action', data={
            'drum_id': str(drum_id),
            'action': 'UPDATE_STATUS',
            'status': 'MISSING'
        })
        self.assertEqual(response.status_code, 302)
        
        # Verify status is updated and reject_notes/manifest are cleared
        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT * FROM drum_inventory WHERE id = ?", (drum_id,)).fetchone()
        self.assertEqual(row['status'], 'MISSING')
        self.assertIsNone(row['reject_notes'])
        self.assertIsNone(row['outgoing_manifest'])
        
        # 2. Update status to REJECTED via redirect POST
        response = self.client.post('/stu/drum_action', data={
            'drum_id': str(drum_id),
            'action': 'UPDATE_STATUS',
            'status': 'REJECTED',
            'reject_notes': 'Damaged seal',
            'outgoing_manifest': 'OUT-NEW'
        })
        self.assertEqual(response.status_code, 302)
        
        row = conn.execute("SELECT * FROM drum_inventory WHERE id = ?", (drum_id,)).fetchone()
        self.assertEqual(row['status'], 'REJECTED')
        self.assertEqual(row['reject_notes'], 'Damaged seal')
        self.assertEqual(row['outgoing_manifest'], 'OUT-NEW')
        conn.close()

        # 3. Update status to RESAMPLE via AJAX/XMLHttpRequest
        res = self.client.post('/stu/drum_action', data={
            'drum_id': drum_id,
            'action': 'UPDATE_STATUS',
            'status': 'RESAMPLE'
        }, headers={'X-Requested-With': 'XMLHttpRequest'})
        self.assertEqual(res.status_code, 200)
        data = json.loads(res.data.decode('utf-8'))
        self.assertTrue(data['status'] == 'success')

        # Verify DB updated and reject notes cleared
        conn = original_connect(TEST_DB_PATH)
        row = conn.execute("SELECT status, reject_notes, outgoing_manifest FROM drum_inventory WHERE id = ?", (drum_id,)).fetchone()
        self.assertEqual(row[0], 'RESAMPLE')
        self.assertIsNone(row[1])
        conn.close()

        # 4. Update status to REJECTED via AJAX/XMLHttpRequest
        res_reject = self.client.post('/stu/drum_action', data={
            'drum_id': drum_id,
            'action': 'UPDATE_STATUS',
            'status': 'REJECTED',
            'reject_notes': 'Drum is leaking',
            'outgoing_manifest': 'OUT-MAN-999'
        }, headers={'X-Requested-With': 'XMLHttpRequest'})
        self.assertEqual(res_reject.status_code, 200)
        data_rej = json.loads(res_reject.data.decode('utf-8'))
        self.assertTrue(data_rej['status'] == 'success')

        # Verify DB rejected fields
        conn = original_connect(TEST_DB_PATH)
        row_rej = conn.execute("SELECT status, reject_notes, outgoing_manifest FROM drum_inventory WHERE id = ?", (drum_id,)).fetchone()
        self.assertEqual(row_rej[0], 'REJECTED')
        self.assertEqual(row_rej[1], 'Drum is leaking')
        self.assertEqual(row_rej[2], 'OUT-MAN-999')
        conn.close()

        # 5. Update status to MISSING via AJAX/XMLHttpRequest
        res_missing = self.client.post('/stu/drum_action', data={
            'drum_id': drum_id,
            'action': 'UPDATE_STATUS',
            'status': 'MISSING'
        }, headers={'X-Requested-With': 'XMLHttpRequest'})
        self.assertEqual(res_missing.status_code, 200)

        # Verify status is MISSING
        conn = original_connect(TEST_DB_PATH)
        row_missing = conn.execute("SELECT status FROM drum_inventory WHERE id = ?", (drum_id,)).fetchone()
        self.assertEqual(row_missing[0], 'MISSING')
        conn.close()

        # 6. Verify that upload_vpi preserves a MISSING drum even if it's NOT in the upload CSV
        csv_data = (
            "Track No,Process Type,Weight,pH,Inb Prof,Age,Type,Area,Last Scan Date\n"
            "DRUM-NEW,direct land haz,450.0,6.5,P-STU-TEST,5.0,DM,Area-51,06/15/2026\n"
        )
        import io
        # Verify that upload_vpi preserves a MISSING drum when preserve_pipeline='1' is explicitly set
        data_upload = {
            'vpi_file': (io.BytesIO(csv_data.encode('utf-8')), 'test_vpi.csv'),
            'preserve_pipeline': '1'
        }
        res_upload = self.client.post('/upload_vpi', data=data_upload, content_type='multipart/form-data')
        self.assertEqual(res_upload.status_code, 302)

        # The MISSING drum should still be in the database when pipeline preservation is enabled
        conn = original_connect(TEST_DB_PATH)
        row_preserved = conn.execute("SELECT status FROM drum_inventory WHERE track_no = 'DRUM-UPDATE-TEST'").fetchone()
        self.assertIsNotNone(row_preserved)
        self.assertEqual(row_preserved[0], 'MISSING')
        conn.close()

    def test_waste_acceptance_log(self):
        """Test the waste acceptance active reviews log CRUD endpoints"""
        # Ensure profile exists for join testing
        conn = original_connect(TEST_DB_PATH)
        conn.execute("INSERT OR REPLACE INTO profiles (profile_number, generator) VALUES ('P-TEST-LOG', 'Log Test Gen')")
        conn.commit()
        conn.close()

        # Add to log
        res_add = self.client.post('/api/waste_acceptance/log/add', 
                                   data=json.dumps({'profile_number': 'P-TEST-LOG'}),
                                   content_type='application/json')
        self.assertEqual(res_add.status_code, 200)
        self.assertTrue(json.loads(res_add.data)['success'])

        # Get log
        res_get = self.client.get('/api/waste_acceptance/log')
        self.assertEqual(res_get.status_code, 200)
        logs = json.loads(res_get.data)
        self.assertEqual(len(logs), 1)
        self.assertEqual(logs[0]['profile_number'], 'P-TEST-LOG')
        self.assertEqual(logs[0]['generator'], 'Log Test Gen')
        self.assertEqual(logs[0]['status'], 'Needs Review')
        log_id = logs[0]['id']

        # Update log
        res_upd = self.client.post('/api/waste_acceptance/log/update', 
                                   data=json.dumps({'id': log_id, 'status': 'Pending Lab', 'assigned_to': 'TestUser', 'notes': 'Some notes'}),
                                   content_type='application/json')
        self.assertEqual(res_upd.status_code, 200)

        # Get log again to verify update
        res_get_upd = self.client.get('/api/waste_acceptance/log')
        logs_upd = json.loads(res_get_upd.data)
        self.assertEqual(logs_upd[0]['status'], 'Pending Lab')
        self.assertEqual(logs_upd[0]['assigned_to'], 'TestUser')
        self.assertEqual(logs_upd[0]['notes'], 'Some notes')

        # Archive log testing
        res_arch = self.client.post('/api/waste_acceptance/log/archive',
                                    data=json.dumps({'id': log_id, 'is_archived': 1}),
                                    content_type='application/json')
        self.assertEqual(res_arch.status_code, 200)
        self.assertTrue(json.loads(res_arch.data)['success'])

        # Verify it shows up in archived GET
        res_get_arch = self.client.get('/api/waste_acceptance/log?archived=1')
        logs_arch = json.loads(res_get_arch.data)
        self.assertEqual(len(logs_arch), 1)
        self.assertEqual(logs_arch[0]['profile_number'], 'P-TEST-LOG')

        # Verify it does NOT show up in active GET
        res_get_act = self.client.get('/api/waste_acceptance/log?archived=0')
        logs_act = json.loads(res_get_act.data)
        self.assertEqual(len(logs_act), 0)

        # Restore log testing (unarchive)
        res_rest = self.client.post('/api/waste_acceptance/log/archive',
                                    data=json.dumps({'id': log_id, 'is_archived': 0}),
                                    content_type='application/json')
        self.assertEqual(res_rest.status_code, 200)
        self.assertTrue(json.loads(res_rest.data)['success'])

        # Verify it's back in active GET
        res_get_act2 = self.client.get('/api/waste_acceptance/log?archived=0')
        logs_act2 = json.loads(res_get_act2.data)
        self.assertEqual(len(logs_act2), 1)

        # Delete log
        res_del = self.client.post('/api/waste_acceptance/log/delete', 
                                   data=json.dumps({'id': log_id}),
                                   content_type='application/json')
        self.assertEqual(res_del.status_code, 200)

        # Get log to verify deletion
        res_get_del = self.client.get('/api/waste_acceptance/log')
        logs_del = json.loads(res_get_del.data)
        self.assertEqual(len(logs_del), 0)

    def test_stu_audit_trail(self):
        """Test the STU audit trail endpoint renders without table errors"""
        conn = original_connect(TEST_DB_PATH)
        conn.execute("INSERT INTO put_pile_retreats (track_no, retreat_date, recipe, notes) VALUES ('TRACK-99', '2026-08-11', 'Recipe A', 'Test retreat')")
        conn.commit()
        conn.close()

        res = self.client.get('/stu/audit_trail')
        self.assertEqual(res.status_code, 200)
        self.assertIn(b'TRACK-99', res.data)

    def test_cnon_norm_win_code(self):
        """Test CNON WIN code handling and procedure generation"""
        conn = original_connect(TEST_DB_PATH)
        conn.execute('''
            INSERT OR REPLACE INTO profiles (profile_number, generator, status, win_code)
            VALUES ('P-NORM-TEST', 'NORM Generator', 'ACTIVE', 'CNON')
        ''')
        conn.commit()
        conn.close()

        res = self.client.get('/api/profile/search?q=P-NORM-TEST')
        self.assertEqual(res.status_code, 200)
        data = json.loads(res.data)
        self.assertTrue(any(p['win_code'] == 'CNON' for p in data))

    def test_custom_procedure_overrides(self):
        """Test one-off custom procedure overrides in profiles and WVI output"""
        conn = original_connect(TEST_DB_PATH)
        conn.execute('''
            INSERT OR REPLACE INTO profiles (profile_number, generator, status, win_code, sample_procedures, unloading_instructions)
            VALUES ('P-CUSTOM-TEST', 'Custom Generator', 'ACTIVE', 'CBP', 'CUSTOM SAMPLING SCOOP', 'CUSTOM UNLOAD BAYS')
        ''')
        conn.commit()
        conn.close()

        res = self.client.get('/api/profile/search?q=P-CUSTOM-TEST')
        self.assertEqual(res.status_code, 200)
        data = json.loads(res.data)
        match = next(p for p in data if p['profile_number'] == 'P-CUSTOM-TEST')
        self.assertEqual(match['sample_procedures'], 'CUSTOM SAMPLING SCOOP')
        self.assertEqual(match['unloading_instructions'], 'CUSTOM UNLOAD BAYS')

    def test_cbpr_win_code_ldr_validation(self):
        """Test that saving a master profile with WIN code CBPR requires LDR Required = Yes and an LDR option"""
        # Case 1: LDR Required = No -> Fail 400
        res = self.client.post('/add_master_profile', data={
            'profile_number': 'P-CBPR-FAIL1',
            'generator': 'Test Gen',
            'win_code': 'CBPR',
            'ldr_required': 'No',
            'ldr_option': '2',
            'status': 'ACTIVE'
        })
        self.assertEqual(res.status_code, 400)
        self.assertIn(b"LDR Required must be set to 'Yes'", res.data)

        # Case 2: LDR Option missing -> Fail 400
        res = self.client.post('/add_master_profile', data={
            'profile_number': 'P-CBPR-FAIL2',
            'generator': 'Test Gen',
            'win_code': 'CBPR',
            'ldr_required': 'Yes',
            'ldr_option': '',
            'status': 'ACTIVE'
        })
        self.assertEqual(res.status_code, 400)
        self.assertIn(b"an LDR Option must be selected", res.data)

        # Case 3: LDR Required = Yes & LDR Option = 2 -> Success 200/302
        res = self.client.post('/add_master_profile', data={
            'profile_number': 'P-CBPR-PASS',
            'generator': 'Test Gen',
            'win_code': 'CBPR',
            'ldr_required': 'Yes',
            'ldr_option': '2',
            'status': 'ACTIVE'
        })
        self.assertIn(res.status_code, [200, 302])

    def test_vpi_enhancements_and_hub_features(self):
        """Verify VPI Excel upload, operator status preservation (PASS, FAIL, RESAMPLE, MISSING, DELETED), KPI bar, and shared modals."""
        import io
        import pandas as pd
        from datetime import date

        # 1. Populate initial inventory with operator statuses
        conn = original_connect(TEST_DB_PATH)
        today_str = date.today().isoformat()
        conn.execute("INSERT INTO drum_inventory (track_no, inb_prof, process_type, weight, ph, age, voc_ppm, voc_weight, import_date, status, location, last_scan_date, reject_notes, outgoing_manifest) VALUES ('DRUM-PASS', 'PROF-1', 'PUT PILE', 450, 7.0, 5, 10, 4500, ?, 'PASS', 'PILE-A', '2026-10-10', NULL, NULL)", (today_str,))
        conn.execute("INSERT INTO drum_inventory (track_no, inb_prof, process_type, weight, ph, age, voc_ppm, voc_weight, import_date, status, location, last_scan_date, reject_notes, outgoing_manifest) VALUES ('DRUM-FAIL', 'PROF-1', 'PUT PILE', 450, 7.0, 5, 10, 4500, ?, 'FAIL', 'PILE-B', '2026-10-10', NULL, NULL)", (today_str,))
        conn.execute("INSERT INTO drum_inventory (track_no, inb_prof, process_type, weight, ph, age, voc_ppm, voc_weight, import_date, status, location, last_scan_date, reject_notes, outgoing_manifest) VALUES ('DRUM-RESAMPLE', 'PROF-2', 'STABSOLIDS 1', 500, 8.5, 35, 20, 10000, ?, 'RESAMPLE', 'BAY-1', '2026-10-01', NULL, NULL)", (today_str,))
        conn.execute("INSERT INTO drum_inventory (track_no, inb_prof, process_type, weight, ph, age, voc_ppm, voc_weight, import_date, status, location, last_scan_date, reject_notes, outgoing_manifest) VALUES ('DRUM-MISSING', 'PROF-2', 'STABSOLIDS 1', 500, 8.5, 12, 20, 10000, ?, 'MISSING', 'BAY-2', '2026-10-05', NULL, NULL)", (today_str,))
        conn.execute("INSERT INTO drum_inventory (track_no, inb_prof, process_type, weight, ph, age, voc_ppm, voc_weight, import_date, status, location, last_scan_date, reject_notes, outgoing_manifest) VALUES ('DRUM-DELETED', 'PROF-2', 'STABSOLIDS 1', 500, 8.5, 10, 20, 10000, ?, 'DELETED', 'BAY-3', '2026-10-08', NULL, NULL)", (today_str,))
        conn.commit()
        conn.close()

        # 2. Test uploading Excel (.xlsx) file with these tracks + a new container
        df_excel = pd.DataFrame([
            {'Track No': 'DRUM-PASS', 'Process Type': 'PUT PILE', 'Weight': 450, 'pH': 7.0, 'Inb Prof': 'PROF-1', 'Age': 6, 'Type': 'DM', 'Area': 'PILE-A', 'Last Scan Date': '2026-10-11'},
            {'Track No': 'DRUM-FAIL', 'Process Type': 'PUT PILE', 'Weight': 450, 'pH': 7.0, 'Inb Prof': 'PROF-1', 'Age': 6, 'Type': 'DM', 'Area': 'PILE-B', 'Last Scan Date': '2026-10-11'},
            {'Track No': 'DRUM-RESAMPLE', 'Process Type': 'STABSOLIDS 1', 'Weight': 500, 'pH': 8.5, 'Inb Prof': 'PROF-2', 'Age': 36, 'Type': 'DM', 'Area': 'BAY-1', 'Last Scan Date': '2026-10-02'},
            {'Track No': 'DRUM-MISSING', 'Process Type': 'STABSOLIDS 1', 'Weight': 500, 'pH': 8.5, 'Inb Prof': 'PROF-2', 'Age': 13, 'Type': 'DM', 'Area': 'BAY-2', 'Last Scan Date': '2026-10-06'},
            {'Track No': 'DRUM-DELETED', 'Process Type': 'STABSOLIDS 1', 'Weight': 500, 'pH': 8.5, 'Inb Prof': 'PROF-2', 'Age': 11, 'Type': 'DM', 'Area': 'BAY-3', 'Last Scan Date': '2026-10-09'},
            {'Track No': 'DRUM-BRAND-NEW', 'Process Type': 'SOLIDIFY NORMAL', 'Weight': 400, 'pH': 6.5, 'Inb Prof': 'PROF-3', 'Age': 1, 'Type': 'DM', 'Area': 'PAD-4', 'Last Scan Date': '2026-10-16'},
        ])
        excel_buf = io.BytesIO()
        df_excel.to_excel(excel_buf, index=False)
        excel_buf.seek(0)

        data = {'vpi_file': (excel_buf, 'daily_vpi.xlsx')}
        res = self.client.post('/upload_vpi', data=data, content_type='multipart/form-data')
        self.assertEqual(res.status_code, 302)

        # 3. Verify statuses were preserved across Excel import
        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        r_pass = conn.execute("SELECT status FROM drum_inventory WHERE track_no = 'DRUM-PASS'").fetchone()
        self.assertEqual(r_pass['status'], 'PASS', "Put pile PASS status must be preserved on VPI re-import")

        r_fail = conn.execute("SELECT status FROM drum_inventory WHERE track_no = 'DRUM-FAIL'").fetchone()
        self.assertEqual(r_fail['status'], 'FAIL', "Put pile FAIL status must be preserved on VPI re-import")

        r_resample = conn.execute("SELECT status FROM drum_inventory WHERE track_no = 'DRUM-RESAMPLE'").fetchone()
        self.assertEqual(r_resample['status'], 'RESAMPLE', "RESAMPLE status must be preserved on VPI re-import")

        r_missing = conn.execute("SELECT status FROM drum_inventory WHERE track_no = 'DRUM-MISSING'").fetchone()
        self.assertEqual(r_missing['status'], 'MISSING', "MISSING status must be preserved on VPI re-import")

        r_deleted = conn.execute("SELECT status FROM drum_inventory WHERE track_no = 'DRUM-DELETED'").fetchone()
        self.assertEqual(r_deleted['status'], 'DELETED', "DELETED status must be preserved on VPI re-import")

        r_new = conn.execute("SELECT status, process_type FROM drum_inventory WHERE track_no = 'DRUM-BRAND-NEW'").fetchone()
        self.assertEqual(r_new['status'], 'FINAL CODED')
        self.assertEqual(r_new['process_type'], 'SOLIDIFY NORMAL')
        conn.close()

        # 4. Verify STU Hub HTML renders the search bar, pills, KPI bar, and shared modals
        hub_res = self.client.get('/stu/hub?view=inventory')
        self.assertEqual(hub_res.status_code, 200)
        html = hub_res.data.decode('utf-8')

        self.assertIn('id="inventorySearch"', html, "Must render live search input")
        self.assertIn('id="groupPillsContainer"', html, "Must render operational group filter pills")
        self.assertIn('id="kpi-visible-count"', html, "Must render KPI visible count")
        self.assertIn('id="kpi-total-lbs"', html, "Must render KPI total lbs")
        self.assertIn('id="kpi-voc-weight"', html, "Must render KPI VOC weight")
        self.assertIn('id="kpi-aging-30"', html, "Must render KPI aging count")
        self.assertIn('id="sharedRejectDrumModal"', html, "Must render shared reject drum modal")
        self.assertIn('id="sharedFailPileModal"', html, "Must render shared fail put pile modal")
        self.assertIn('VPI Import Summary:', html, "Must render VPI summary alert banner")

        # 5. Verify shared AJAX modal endpoints
        # A) Reject Drum AJAX
        rej_res = self.client.post('/stu/drum_action', data={
            'drum_id': r_new['id'] if 'id' in r_new.keys() else 1,
            'action': 'REJECT',
            'outgoing_manifest': 'MAN-999888',
            'reject_notes': 'High solids / damaged bung'
        }, headers={'X-Requested-With': 'XMLHttpRequest'})
        self.assertEqual(rej_res.status_code, 200)
        rej_json = rej_res.get_json()
        self.assertEqual(rej_json['status'], 'success')
        self.assertEqual(rej_json['new_status'], 'REJECTED')
        self.assertEqual(rej_json['outgoing_manifest'], 'MAN-999888')

        # B) Fail Put Pile AJAX
        fail_res = self.client.post('/stu/put_pile_action', data={
            'drum_id': 1,
            'action': 'FAIL',
            'recipe': 'Add 20% cement + 5% fly ash',
            'notes': 'Free liquids observed on perimeter'
        }, headers={'X-Requested-With': 'XMLHttpRequest'})
        self.assertEqual(fail_res.status_code, 200)
        fail_json = fail_res.get_json()
        self.assertEqual(fail_json['status'], 'success')
        self.assertEqual(fail_json['action'], 'FAIL')

    def test_clear_stale_drums(self):
        """Verify POST /clear_stale_drums purges containers from earlier upload dates and keeps only latest snapshot."""
        conn = original_connect(TEST_DB_PATH)
        conn.execute("INSERT INTO drum_inventory (track_no, inb_prof, process_type, weight, ph, age, voc_ppm, voc_weight, import_date, status) VALUES ('OLD-1', 'PROF', 'HAZ', 100, 7, 10, 0, 0, '2026-10-20', 'FINAL CODED')")
        conn.execute("INSERT INTO drum_inventory (track_no, inb_prof, process_type, weight, ph, age, voc_ppm, voc_weight, import_date, status) VALUES ('OLD-DEL', 'PROF', 'HAZ', 100, 7, 10, 0, 0, '2026-10-29', 'DELETED')")
        conn.execute("INSERT INTO drum_inventory (track_no, inb_prof, process_type, weight, ph, age, voc_ppm, voc_weight, import_date, status) VALUES ('NEW-1', 'PROF', 'HAZ', 100, 7, 10, 0, 0, '2026-10-29', 'FINAL CODED')")
        conn.commit()
        conn.close()

        with self.client.session_transaction() as sess:
            sess['admin_logged_in'] = True
        res = self.client.post('/clear_stale_drums')
        self.assertEqual(res.status_code, 302)

        conn = original_connect(TEST_DB_PATH)
        rows = conn.execute("SELECT track_no FROM drum_inventory").fetchall()
        tracks = [r[0] for r in rows]
        self.assertIn('NEW-1', tracks)
        self.assertNotIn('OLD-1', tracks)
        self.assertNotIn('OLD-DEL', tracks)
        conn.close()


    def test_create_lab_sheet_pdf_redesign(self):
        """Verify lab bench sheet PDF redesign: compact layout, free liquids col, VOC GC/Analyzer distinction, dedicated CP1 lab col, unified table."""
        import io
        import pdfplumber
        import stu_services

        sample_drums = []
        for i in range(1, 37):
            if i in (1, 4, 8):
                trig = 'EXPIRED PROFILE RECERT / VOC (CP: ________)'
            elif i in (7, 12, 18, 21):
                trig = 'NEW PROFILE CP1 / VOC (CP: ________)'
            elif i == 14:
                trig = 'FingerPrint'
            else:
                trig = 'Fingerprint / VOC Test'

            sample_drums.append({
                'sample_num': f'#{i}',
                'drum_id': f'A00X{i:04d}',
                'profile': f'PROF-{i}',
                'display_profile': f'PROF-{i}',
                'waste_code': 'CNO',
                'voc_testing_trigger': trig,
                'is_sampled': 'Yes'
            })

        out = io.BytesIO()
        stu_services.create_lab_sheet_pdf(out, 'W28602', sample_drums)
        out.seek(0)

        pdf_bytes = out.getvalue()
        self.assertGreater(len(pdf_bytes), 1000)

        with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
            # 36 drums must easily fit within 2 pages
            self.assertLessEqual(len(pdf.pages), 2)

            page1_text = pdf.pages[0].extract_text()
            self.assertIn('Lab Bench Sheet - W28602', page1_text)
            self.assertIn("Chemist's Name:", page1_text)
            self.assertIn('NEW PROFILE & RECERTIFICATION', page1_text)
            self.assertIn('GC REQUIRED', page1_text)
            self.assertIn('COMPLIANCE FINGERPRINT with VOC TEST', page1_text)
            self.assertIn('VOCA', page1_text)

            t0 = pdf.pages[0].extract_tables()[0]
            header = t0[0]
            self.assertEqual(len(header), 12)
            self.assertIn('Sample #', header[0])
            self.assertIn('Drum ID', header[1])
            self.assertIn('Profile', header[2])
            self.assertIn('Code', header[3])
            self.assertIn('Tests Required', header[4])
            self.assertIn('FP Result', header[5])
            self.assertIn('pH Result', header[6])
            self.assertIn('Flash Point', header[7])
            self.assertIn('Free Liquids', header[8])
            self.assertIn('VOC (ppm)', header[9])
            self.assertIn('[CP1: GC | Recert/FP: VOCA]', header[9])
            self.assertIn('Treatment', header[10])
            self.assertIn('CP-1 Lab #', header[11])

            for col in header:
                self.assertNotIn('Notes', str(col))

    def test_interactive_sampling_preview_and_manual_picks(self):
        """Test dry-run process_drums preview (commit_audit=False) and manual sample pick override (respect_manual_picks=True)."""
        import stu_services

        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row

        raw_drums = [
            {'drum_id': 'DRM-101', 'profile': 'P-STU-TEST', 'manifest': 'MAN-500', 'manifest_line': '1', 'container_size': '1 DM', 'waste_code': 'BL', 'page_index': 0, 'raw_lines': []},
            {'drum_id': 'DRM-102', 'profile': 'P-STU-TEST', 'manifest': 'MAN-500', 'manifest_line': '1', 'container_size': '1 DM', 'waste_code': 'BL', 'page_index': 0, 'raw_lines': []},
            {'drum_id': 'DRM-103', 'profile': 'P-STU-TEST', 'manifest': 'MAN-500', 'manifest_line': '1', 'container_size': '1 DM', 'waste_code': 'BL', 'page_index': 0, 'raw_lines': []},
        ]

        # 1. Dry-run preview: 1-in-10 picks first drum, attaches generator and potential_trigger to all
        preview, total_samples = stu_services.process_drums(conn, [dict(d) for d in raw_drums], commit_audit=False, respect_manual_picks=False)
        self.assertEqual(len(preview), 3)
        self.assertEqual(total_samples, 1)
        self.assertEqual(preview[0]['is_sampled'], 'Yes')
        self.assertEqual(preview[0]['sample_num'], '#1')
        self.assertEqual(preview[1]['is_sampled'], 'No')
        self.assertEqual(preview[2]['is_sampled'], 'No')
        for d in preview:
            self.assertEqual(d['generator'], 'Test Generator')
            self.assertTrue(len(d.get('potential_trigger', '')) > 0)

        # 2. Manual pick override: unselect DRM-101, select DRM-102 and DRM-103
        manual_drums = [dict(d) for d in raw_drums]
        manual_drums[0]['is_sampled'] = 'No'
        manual_drums[1]['is_sampled'] = 'Yes'
        manual_drums[2]['is_sampled'] = 'Yes'

        overridden, total_manual = stu_services.process_drums(conn, manual_drums, commit_audit=True, respect_manual_picks=True)
        self.assertEqual(total_manual, 2)
        self.assertEqual(overridden[0]['is_sampled'], 'No')
        self.assertEqual(overridden[0]['sample_num'], '')
        self.assertEqual(overridden[1]['is_sampled'], 'Yes')
        self.assertEqual(overridden[1]['sample_num'], '#1')
        self.assertEqual(overridden[2]['is_sampled'], 'Yes')
        self.assertEqual(overridden[2]['sample_num'], '#2')
        conn.close()

    def test_persistent_packet_and_smart_vpi_reconciliation(self):
        """Test persistent packet ZIP generation/download and smart VPI reconciliation preserving job_id, manifest, and lab results."""
        import io
        from pypdf import PdfWriter

        os.makedirs('temp_uploads', exist_ok=True)
        temp_pdf_name = 'test_packet_labels.pdf'
        temp_pdf_path = os.path.join('temp_uploads', temp_pdf_name)
        writer = PdfWriter()
        writer.add_blank_page(width=612, height=792)
        with open(temp_pdf_path, 'wb') as f:
            writer.write(f)

        job_id = 'LD-SMART-88'
        drums_payload = [
            {
                'drum_id': 'DRM-SM-1',
                'profile': 'P-STU-TEST',
                'manifest': 'MAN-SM-88',
                'manifest_line': '1',
                'container_size': '1 DM',
                'waste_code': 'BL',
                'page_index': 0,
                'is_sampled': 'Yes',
                'raw_lines': ['DRM-SM-1', 'P-STU-TEST', 'MAN-SM-88']
            },
            {
                'drum_id': 'DRM-SM-2',
                'profile': 'P-STU-TEST',
                'manifest': 'MAN-SM-88',
                'manifest_line': '1',
                'container_size': '1 DM',
                'waste_code': 'BL',
                'page_index': 0,
                'is_sampled': 'No',
                'raw_lines': ['DRM-SM-2', 'P-STU-TEST', 'MAN-SM-88']
            }
        ]

        # 1. Generate sampling packet with manual pick support
        res_gen = self.client.post('/generate_sampling_packet', data={
            'load_number': job_id,
            'pdf_filename': temp_pdf_name,
            'selected_drums': json.dumps(drums_payload)
        })
        self.assertEqual(res_gen.status_code, 200)
        self.assertEqual(res_gen.mimetype, 'application/zip')

        # 2. Verify persistent packet download endpoint works
        res_dl = self.client.get(f'/stu/packet/{job_id}')
        self.assertEqual(res_dl.status_code, 200)
        self.assertEqual(res_dl.mimetype, 'application/zip')
        res_dl.close()

        # 3. Verify pipeline view shows the Packet (.zip) button
        res_pipe = self.client.get('/stu/hub?view=pipeline')
        self.assertEqual(res_pipe.status_code, 200)
        self.assertIn(f'/stu/packet/{job_id}'.encode('utf-8'), res_pipe.data)

        # 4. Simulate lab completion on DRM-SM-1 (pH=7.4, VOC=18.5) while WIN VPI still has pH=0
        conn = original_connect(TEST_DB_PATH)
        conn.execute("UPDATE drum_inventory SET ph = 7.4, voc_ppm = 18.5 WHERE track_no = 'DRM-SM-1'")
        conn.commit()
        conn.close()

        # 5. Upload Daily VPI containing DRM-SM-1 with PENDING SAMPLING from WIN, but updated weight/location/age
        csv_data = (
            "Track No,Process Type,Weight,pH,Inb Prof,Age,Type,Area,Last Scan Date\n"
            "DRM-SM-1,pending sampling,485.0,0.0,P-STU-TEST,3.0,DM,BAY-9,11/05/2026\n"
        )
        res_vpi = self.client.post('/upload_vpi', data={
            'vpi_file': (io.BytesIO(csv_data.encode('utf-8')), 'smart_vpi.csv'),
            'preserve_pipeline': '1'
        }, content_type='multipart/form-data')
        self.assertEqual(res_vpi.status_code, 302)

        # 6. Verify smart reconciliation: DRM-SM-1 keeps job_id, manifest, and lab pH/VOC while gaining WIN weight/location/age
        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        d1 = conn.execute("SELECT * FROM drum_inventory WHERE track_no = 'DRM-SM-1'").fetchone()
        self.assertIsNotNone(d1)
        self.assertEqual(d1['job_id'], job_id)
        self.assertEqual(d1['manifest'], 'MAN-SM-88')
        self.assertEqual(d1['weight'], 485.0)
        self.assertEqual(d1['location'], 'BAY-9')
        self.assertEqual(d1['ph'], 7.4)
        self.assertEqual(d1['voc_ppm'], 18.5)

        # DRM-SM-2 (not yet on VPI export) was preserved because preserve_pipeline='1'
        d2 = conn.execute("SELECT * FROM drum_inventory WHERE track_no = 'DRM-SM-2'").fetchone()
        self.assertIsNotNone(d2)
        self.assertEqual(d2['job_id'], job_id)
        conn.close()

        # Clean up packet file via delete load API (admin-protected)
        with self.client.session_transaction() as sess:
            sess['admin_logged_in'] = True
        self.client.post('/api/stu/clear_load', json={'job_ids': [job_id], 'action': 'delete'})

    def test_15_area3_flammables_rejects_location(self):
        """Verify Area-3 (Flammables / Rejects) is always available in STU Yard Inventory, inline editable, and default on Reject."""
        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        cur = conn.execute("""
            INSERT INTO drum_inventory (track_no, inb_prof, process_type, weight, ph, age, voc_ppm, voc_weight, import_date, status, location)
            VALUES ('DRM-AREA3-01', 'P-STU-TEST', 'STABSOLIDS 1', 410.0, 7.2, 2.0, 15.0, 6150.0, '2026-12-01', 'FINAL CODED', 'A-1')
        """)
        drum_id = cur.lastrowid
        conn.commit()
        conn.close()

        # 1. Area-3 always rendered in #locationFilter and Reject modal even before any drum is placed there
        res = self.client.get('/stu/hub?view=inventory')
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        self.assertIn('value="AREA-3"', html)
        self.assertIn('Area-3 — Flammables / Rejects', html)
        self.assertIn('id="sharedRejectLocation"', html)

        # 2. Inline UPDATE_LOCATION moves drum to Area-3
        upd_res = self.client.post('/stu/drum_action', data={
            'drum_id': drum_id,
            'action': 'UPDATE_LOCATION',
            'location': 'Area-3',
        }, headers={'X-Requested-With': 'XMLHttpRequest'})
        self.assertEqual(upd_res.status_code, 200)
        upd_json = json.loads(upd_res.data.decode('utf-8'))
        self.assertEqual(upd_json['status'], 'success')
        self.assertEqual(upd_json['location'], 'Area-3')

        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT location FROM drum_inventory WHERE id = ?", (drum_id,)).fetchone()
        self.assertEqual(row['location'], 'Area-3')
        conn.close()

        # 3. REJECT with location='Area-3' updates status and location together
        rej_res = self.client.post('/stu/drum_action', data={
            'drum_id': drum_id,
            'action': 'REJECT',
            'outgoing_manifest': 'OUT-A3-999',
            'location': 'Area-3',
            'reject_notes': 'Flashpoint < 140F flammable reject',
        }, headers={'X-Requested-With': 'XMLHttpRequest'})
        self.assertEqual(rej_res.status_code, 200)
        rej_json = json.loads(rej_res.data.decode('utf-8'))
        self.assertEqual(rej_json['new_status'], 'REJECTED')
        self.assertEqual(rej_json['location'], 'Area-3')

        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        row2 = conn.execute("SELECT status, location, outgoing_manifest FROM drum_inventory WHERE id = ?", (drum_id,)).fetchone()
        self.assertEqual(row2['status'], 'REJECTED')
        self.assertEqual(row2['location'], 'Area-3')
        self.assertEqual(row2['outgoing_manifest'], 'OUT-A3-999')
        conn.execute("DELETE FROM drum_inventory WHERE id = ?", (drum_id,))
        conn.commit()
        conn.close()

    def test_chemist_bench_flush_ledger_and_pipeline_reopen(self):
        """Verify Chemist Drum Bench uses Flush Ledger styling (48px+ targets preserved, zero emojis,
        packet PDF links, no btn-outline-light bug) and STU Hub Pipeline keeps Re-open Bench for completed loads."""
        job_id = 'LOAD_BENCH_FLUSH_99'
        conn = original_connect(TEST_DB_PATH)
        conn.execute("DELETE FROM drum_lab_queue WHERE job_id = ?", (job_id,))
        conn.execute("DELETE FROM drum_inventory WHERE job_id = ?", (job_id,))
        conn.execute(
            """INSERT INTO drum_inventory
               (track_no, inb_prof, manifest, process_type, weight, ph, age, voc_ppm, voc_weight, import_date, job_id, status)
               VALUES ('BENCH-DM-01', 'PROF-BENCH', '02220001FLE', 'PENDING SAMPLING', 400, 7.0, 1, 0, 0, '2026-12-02', ?, 'PLANT RECEIVED')""",
            (job_id,),
        )
        conn.execute(
            """INSERT INTO drum_lab_queue
               (job_id, drum_id, profile, manifest, tests_required, status, sample_num, waste_code, ph_result)
               VALUES (?, 'BENCH-DM-01', 'PROF-BENCH', '02220001FLE', 'FingerPrint', 'COMPLETED', '#1', 'CBP', 7.2)""",
            (job_id,),
        )
        conn.commit()
        conn.close()

        # 1. Completed load in STU Hub Pipeline still shows 'Re-open Bench'
        res_pipe = self.client.get('/stu/hub?view=pipeline')
        self.assertEqual(res_pipe.status_code, 200)
        pipe_html = res_pipe.get_data(as_text=True)
        self.assertIn(job_id, pipe_html)
        self.assertIn('Re-open Bench', pipe_html)
        self.assertIn(f'/chemist/drums/bulk/{job_id}', pipe_html)

        # 2. Chemist Drum Bench renders Flush Ledger header, packet PDF links, preserved 48px+ targets, no emojis
        res_bench = self.client.get(f'/chemist/drums/bulk/{job_id}')
        self.assertEqual(res_bench.status_code, 200)
        bench_html = res_bench.get_data(as_text=True)
        self.assertIn(f'/stu/receiving_reports/{job_id}', bench_html)
        self.assertIn(f'/stu/bench_sheet/{job_id}', bench_html)
        self.assertIn('bench-flush-card', bench_html)
        self.assertIn('height: 48px;', bench_html)
        self.assertIn('height: 52px;', bench_html)
        self.assertIn('height: 64px;', bench_html)
        # Mode toggle JS must NOT use white-on-white btn-outline-light
        sw_fn = bench_html[bench_html.index('function switchMode'):bench_html.index('function jumpToJarById')]
        self.assertNotIn('btn-outline-light', sw_fn)
        for emoji in ('💾', '⏳', '🧪', '🗿', '💮', '🚀'):
            self.assertNotIn(emoji, bench_html)

        conn = original_connect(TEST_DB_PATH)
        conn.execute("DELETE FROM drum_lab_queue WHERE job_id = ?", (job_id,))
        conn.execute("DELETE FROM drum_inventory WHERE job_id = ?", (job_id,))
        conn.commit()
        conn.close()

    def test_unified_coding_bridge_vpi_reconciliation_and_missed_in_win(self):
        """Verify unified coding bridge: partial sync, multi-jar safety, Reject->Area-3,
        zero fake disposals on pre-VPI drums, MISSED_IN_WIN detection & reset, VPI confirmation,
        off-VPI historical guard, and secondary report redirect."""
        from datetime import date
        import io
        today_iso = date.today().isoformat()
        job_id = 'LOAD_BRIDGE_VPI_01'
        old_job = '05-07-2026_HIST_GUARD'

        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        for j in (job_id, old_job):
            conn.execute("DELETE FROM drum_lab_queue WHERE job_id = ?", (j,))
            conn.execute("DELETE FROM drum_inventory WHERE job_id = ?", (j,))
        conn.execute("DELETE FROM vpi_disposal_log WHERE track_no LIKE 'BRG-%'")
        conn.execute("DELETE FROM profiles WHERE profile_number IN ('PROF-BRG', 'PROF-ASB-BRG')")
        conn.execute(
            "INSERT INTO profiles (profile_number, win_code, waste_description, status) VALUES ('PROF-BRG', 'CBP', 'Contaminated Solids', 'A')"
        )
        conn.execute(
            "INSERT INTO profiles (profile_number, win_code, waste_description, status) VALUES ('PROF-ASB-BRG', 'CNIA', 'Asbestos Debris', 'A')"
        )

        # Seed pre-VPI drums (vpi_confirmed = 0)
        for trk, prof, man, lbl_wt in [
            ('BRG-01', 'PROF-BRG', '09990001FLE', 420.0),
            ('BRG-02', 'PROF-BRG', '09990001FLE', 410.0),
            ('BRG-03', 'PROF-BRG', '09990001FLE', 405.0),  # Non-sampled batch member
            ('BRG-04', 'PROF-BRG', '09990002FLE', 380.0),  # Pending at lab
            ('BRG-05', 'PROF-BRG', '09990003FLE', 390.0),  # Reject drum
            ('BRG-ASB-06', 'PROF-ASB-BRG', '09990004FLE', 350.0),  # Unsampled Asbestos
        ]:
            conn.execute(
                """INSERT INTO drum_inventory
                   (track_no, inb_prof, manifest, process_type, weight, label_weight, ph, age, voc_ppm, voc_weight,
                    import_date, job_id, status, vpi_confirmed, local_coded, win_sync_flag)
                   VALUES (?, ?, ?, 'PENDING SAMPLING', 0, ?, 0, 0, 0, 0, ?, ?, 'PLANT RECEIVED', 0, 0, '')""",
                (trk, prof, man, lbl_wt, today_iso, job_id),
            )

        # Seed 4 lab jars (BRG-01 & BRG-02 share manifest+profile; BRG-04 still PENDING; BRG-05 completed)
        conn.execute(
            """INSERT INTO drum_lab_queue (job_id, drum_id, profile, manifest, status, sample_num, ph_result, voc_result)
               VALUES (?, 'BRG-01', 'PROF-BRG', '09990001FLE', 'COMPLETED', '#1', 7.2, 5.0),
                      (?, 'BRG-02', 'PROF-BRG', '09990001FLE', 'COMPLETED', '#2', 1.5, 0.0),
                      (?, 'BRG-04', 'PROF-BRG', '09990002FLE', 'PENDING', '#3', NULL, NULL),
                      (?, 'BRG-05', 'PROF-BRG', '09990003FLE', 'COMPLETED', '#4', 7.0, 0.0)""",
            (job_id, job_id, job_id, job_id),
        )
        # Seed off-VPI historical load (0 rows in drum_inventory)
        conn.execute(
            """INSERT INTO drum_lab_queue (job_id, drum_id, profile, manifest, status, sample_num, ph_result, voc_result)
               VALUES (?, 'HIST-DM-99', 'PROF-BRG', '08880001FLE', 'COMPLETED', '#1', 7.1, 0.0)""",
            (old_job,),
        )
        conn.commit()
        q_rows = {r['drum_id']: r['id'] for r in conn.execute("SELECT id, drum_id FROM drum_lab_queue WHERE job_id = ?", (job_id,)).fetchall()}
        conn.close()

        # 1. Legacy secondary_report URL redirects cleanly to unified checklist
        res_redir = self.client.get(f'/chemist/secondary_report/{job_id}')
        self.assertEqual(res_redir.status_code, 302)
        self.assertIn(f'/waste_acceptance/checklist/{job_id}', res_redir.headers.get('Location', ''))

        # 2. Unified checklist renders inline tag overrides, Check All Tested, and off-VPI guard on historical load
        res_chk = self.client.get(f'/waste_acceptance/checklist/{job_id}')
        self.assertEqual(res_chk.status_code, 200)
        chk_html = res_chk.get_data(as_text=True)
        self.assertIn('Check All Tested', chk_html)
        self.assertIn('tag-override-select', chk_html)
        self.assertIn('BRG-ASB-06', chk_html)

        res_old = self.client.get(f'/waste_acceptance/checklist/{old_job}')
        self.assertEqual(res_old.status_code, 200)
        self.assertIn('Off-VPI Historical Load', res_old.get_data(as_text=True))

        # 3. Partial unified sync (BRG-04 still pending at lab)
        res_sync = self.client.post('/api/waste_acceptance/sync_load', json={
            'job_id': job_id,
            'sync_unsampled': True,
            'close_if_complete': True,
            'items': [
                {'lab_id': q_rows['BRG-01'], 'drum_id': 'BRG-01', 'coded_in_win': 1, 'final_tag_code': 'T', 'final_process_desc': 'Stabsolids1'},
                {'lab_id': q_rows['BRG-02'], 'drum_id': 'BRG-02', 'coded_in_win': 1, 'final_tag_code': 'TA', 'final_process_desc': 'Stabsolids5'},
                {'lab_id': q_rows['BRG-04'], 'drum_id': 'BRG-04', 'coded_in_win': 0, 'final_tag_code': 'T', 'final_process_desc': 'Stabsolids1'},
                {'lab_id': q_rows['BRG-05'], 'drum_id': 'BRG-05', 'coded_in_win': 1, 'final_tag_code': 'R', 'final_process_desc': 'Stabsolids15'},
            ]
        })
        self.assertEqual(res_sync.status_code, 200)
        sync_data = res_sync.get_json()
        self.assertTrue(sync_data['success'])
        self.assertFalse(sync_data['load_closed'])  # Partial sync keeps load open while BRG-04 is PENDING

        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        inv_map = {r['track_no']: dict(r) for r in conn.execute("SELECT * FROM drum_inventory WHERE job_id = ?", (job_id,)).fetchall()}
        # Multi-jar safety: BRG-01 gets STABSOLIDS 1, BRG-02 gets STABSOLIDS 5, unsampled BRG-03 gets majority non-outlier STABSOLIDS 1
        self.assertEqual(inv_map['BRG-01']['process_type'], 'STABSOLIDS 1')
        self.assertEqual(inv_map['BRG-02']['process_type'], 'STABSOLIDS 5')
        self.assertEqual(inv_map['BRG-03']['process_type'], 'STABSOLIDS 1')
        self.assertEqual(inv_map['BRG-01']['vpi_confirmed'], 0)
        self.assertEqual(inv_map['BRG-01']['local_coded'], 1)
        self.assertEqual(inv_map['BRG-01']['win_sync_flag'], 'PRE_VPI_CODED')
        self.assertEqual(inv_map['BRG-01']['status'], 'PLANT RECEIVED')
        # Reject tag 'R' routes to status=REJECTED + location=Area-3
        self.assertEqual(inv_map['BRG-05']['status'], 'REJECTED')
        self.assertEqual(inv_map['BRG-05']['location'], 'Area-3')
        # Unsampled Asbestos auto-tagged to DIRECTLANDASBES
        self.assertEqual(inv_map['BRG-ASB-06']['process_type'], 'DIRECTLANDASBES')
        conn.close()

        # 4. Upload unrelated VPI CSV (BRG-01..06 absent, preserve_pipeline=1):
        #    Must preserve pre-VPI locally coded drums AND log 0 fake Unit 35 landfill disposals!
        vpi_csv_1 = (
            "Track No,Process Type,Weight,pH,Inb Prof,Age,Type,Area,Last Scan Date\n"
            f"UNRELATED-99,STABSOLIDS 1,400.0,7.0,PROF-BRG,1,DM,A-1,{today_iso}\n"
        ).encode('utf-8')
        res_vpi1 = self.client.post('/upload_vpi', data={
            'vpi_file': (io.BytesIO(vpi_csv_1), 'vpi1.csv'),
            'preserve_pipeline': '1',
        }, content_type='multipart/form-data')
        self.assertEqual(res_vpi1.status_code, 302)

        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        brg1_after_vpi1 = conn.execute("SELECT * FROM drum_inventory WHERE track_no = 'BRG-01'").fetchone()
        self.assertIsNotNone(brg1_after_vpi1)
        self.assertEqual(brg1_after_vpi1['process_type'], 'STABSOLIDS 1')
        self.assertEqual(brg1_after_vpi1['vpi_confirmed'], 0)
        fake_disposals = conn.execute("SELECT COUNT(*) FROM vpi_disposal_log WHERE track_no LIKE 'BRG-%'").fetchone()[0]
        self.assertEqual(fake_disposals, 0)
        conn.close()

        # 5. Upload VPI CSV where BRG-01 arrives with real weight 445 lbs, STILL UNCODED -> triggers MISSED_IN_WIN!
        vpi_csv_2 = (
            "Track No,Process Type,Weight,pH,Inb Prof,Age,Type,Area,Last Scan Date\n"
            f"BRG-01,UNCODED,445.0,0.0,PROF-BRG,1,DM,BAY-4,{today_iso}\n"
        ).encode('utf-8')
        res_vpi2 = self.client.post('/upload_vpi', data={
            'vpi_file': (io.BytesIO(vpi_csv_2), 'vpi2.csv'),
            'preserve_pipeline': '1',
        }, content_type='multipart/form-data')
        self.assertEqual(res_vpi2.status_code, 302)

        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        brg1_missed = conn.execute("SELECT * FROM drum_inventory WHERE track_no = 'BRG-01'").fetchone()
        self.assertEqual(brg1_missed['vpi_confirmed'], 1)
        self.assertEqual(brg1_missed['weight'], 445.0)
        self.assertEqual(brg1_missed['win_sync_flag'], 'MISSED_IN_WIN')
        self.assertEqual(brg1_missed['process_type'], 'STABSOLIDS 1')
        q1_missed = conn.execute("SELECT win_sync_flag FROM drum_lab_queue WHERE id = ?", (q_rows['BRG-01'],)).fetchone()
        self.assertEqual(q1_missed['win_sync_flag'], 'MISSED_IN_WIN')
        conn.close()

        # 6. Re-confirming on unified sync clears MISSED_IN_WIN -> PRE_VPI_CODED immediately
        res_fix = self.client.post('/api/waste_acceptance/sync_load', json={
            'job_id': job_id,
            'sync_unsampled': False,
            'close_if_complete': False,
            'items': [
                {'lab_id': q_rows['BRG-01'], 'drum_id': 'BRG-01', 'coded_in_win': 1, 'final_tag_code': 'T', 'final_process_desc': 'Stabsolids1'},
            ]
        })
        self.assertEqual(res_fix.status_code, 200)
        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        self.assertEqual(conn.execute("SELECT win_sync_flag FROM drum_inventory WHERE track_no = 'BRG-01'").fetchone()['win_sync_flag'], 'PRE_VPI_CODED')
        self.assertEqual(conn.execute("SELECT win_sync_flag FROM drum_lab_queue WHERE id = ?", (q_rows['BRG-01'],)).fetchone()['win_sync_flag'], '')
        conn.close()

        # 7. Next VPI CSV confirms official STABSOLIDS 1 -> clears bridge flags & closes lab row
        vpi_csv_3 = (
            "Track No,Process Type,Weight,pH,Inb Prof,Age,Type,Area,Last Scan Date\n"
            f"BRG-01,STABSOLIDS 1,445.0,0.0,PROF-BRG,2,DM,BAY-4,{today_iso}\n"
        ).encode('utf-8')
        self.client.post('/upload_vpi', data={
            'vpi_file': (io.BytesIO(vpi_csv_3), 'vpi3.csv'),
            'preserve_pipeline': '1',
        }, content_type='multipart/form-data')

        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        brg1_final = conn.execute("SELECT * FROM drum_inventory WHERE track_no = 'BRG-01'").fetchone()
        self.assertEqual(brg1_final['vpi_confirmed'], 1)
        self.assertEqual(brg1_final['local_coded'], 0)
        self.assertEqual(brg1_final['win_sync_flag'], '')
        self.assertEqual(brg1_final['status'], 'FINAL CODED')
        self.assertEqual(conn.execute("SELECT status, win_sync_flag FROM drum_lab_queue WHERE id = ?", (q_rows['BRG-01'],)).fetchone()['status'], 'FINAL CODED')
        conn.close()

        # 8. Off-VPI historical load sync never re-injects old drums into drum_inventory
        res_hist_sync = self.client.post('/api/waste_acceptance/sync_load', json={
            'job_id': old_job,
            'items': [{'drum_id': 'HIST-DM-99', 'coded_in_win': 1, 'final_tag_code': 'T', 'final_process_desc': 'Stabsolids1'}],
        })
        self.assertEqual(res_hist_sync.status_code, 200)
        h_data = res_hist_sync.get_json()
        self.assertTrue(h_data['is_off_vpi'])
        self.assertEqual(h_data['synced_drums'], 0)
        self.assertTrue(h_data['load_closed'])

        conn = original_connect(TEST_DB_PATH)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM drum_inventory WHERE track_no = 'HIST-DM-99'").fetchone()[0], 0)
        # Cleanup test rows
        for j in (job_id, old_job):
            conn.execute("DELETE FROM drum_lab_queue WHERE job_id = ?", (j,))
            conn.execute("DELETE FROM drum_inventory WHERE job_id = ?", (j,))
        conn.execute("DELETE FROM drum_inventory WHERE track_no IN ('UNRELATED-99', 'BRG-01')")
        conn.execute("DELETE FROM vpi_disposal_log WHERE track_no IN ('UNRELATED-99', 'BRG-01')")
        conn.commit()
        conn.close()

    def test_pipeline_active_vs_off_vpi_tabs_and_bulk_archive(self):
        """Verify Active Yard vs. Off-VPI Historical tab separation and 1-click Archive All Off-VPI endpoint."""
        from datetime import date
        import io
        today_iso = date.today().isoformat()
        act_job = 'LOAD_ACT_YARD_01'
        old_off_job = '05-07-2026_OFFVPI_99'

        conn = original_connect(TEST_DB_PATH)
        for j in (act_job, old_off_job):
            conn.execute("DELETE FROM drum_lab_queue WHERE job_id = ?", (j,))
            conn.execute("DELETE FROM drum_inventory WHERE job_id = ?", (j,))
        conn.execute(
            """INSERT INTO drum_inventory
               (track_no, inb_prof, manifest, process_type, weight, ph, age, voc_ppm, voc_weight, import_date, job_id, status, vpi_confirmed)
               VALUES ('ACT-DM-01', 'PROF-ACT', '07770001FLE', 'UNCODED', 400, 0, 1, 0, 0, ?, ?, 'PLANT RECEIVED', 1)""",
            (today_iso, act_job),
        )
        conn.execute(
            """INSERT INTO drum_lab_queue (job_id, drum_id, profile, manifest, status, sample_num, created_at)
               VALUES (?, 'ACT-DM-01', 'PROF-ACT', '07770001FLE', 'PENDING', '#1', ?)""",
            (act_job, today_iso),
        )
        conn.execute(
            """INSERT INTO drum_lab_queue (job_id, drum_id, profile, manifest, status, sample_num, created_at)
               VALUES (?, 'OLD-DM-99', 'PROF-OLD', '06660001FLE', 'PENDING', '#1', '2026-05-07 10:00:00')""",
            (old_off_job,),
        )
        conn.commit()
        conn.close()

        # Active Yard tab shows act_job + Manifest, excludes old_off_job
        res_act = self.client.get('/stu/hub?view=pipeline&tab=active')
        self.assertEqual(res_act.status_code, 200)
        act_html = res_act.get_data(as_text=True)
        self.assertIn(act_job, act_html)
        self.assertIn('07770001FLE', act_html)
        self.assertNotIn(old_off_job, act_html)

        # Off-VPI tab shows old_off_job + 1-click Archive All button
        res_off = self.client.get('/stu/hub?view=pipeline&tab=off_vpi')
        self.assertEqual(res_off.status_code, 200)
        off_html = res_off.get_data(as_text=True)
        self.assertIn(old_off_job, off_html)
        self.assertIn('Archive All Off-VPI Loads', off_html)

        # 1-click Archive All Off-VPI closes old_off_job without touching act_job or drum_inventory
        res_arc = self.client.post('/api/stu/archive_off_vpi_loads', json={})
        self.assertEqual(res_arc.status_code, 200)
        arc_data = res_arc.get_json()
        self.assertTrue(arc_data['success'])
        self.assertIn(old_off_job, arc_data['job_ids'])
        self.assertNotIn(act_job, arc_data['job_ids'])

        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        self.assertEqual(conn.execute("SELECT status FROM drum_lab_queue WHERE job_id = ?", (old_off_job,)).fetchone()['status'], 'FINAL CODED')
        self.assertEqual(conn.execute("SELECT status FROM drum_lab_queue WHERE job_id = ?", (act_job,)).fetchone()['status'], 'PENDING')
        for j in (act_job, old_off_job):
            conn.execute("DELETE FROM drum_lab_queue WHERE job_id = ?", (j,))
            conn.execute("DELETE FROM drum_inventory WHERE job_id = ?", (j,))
        conn.commit()
        conn.close()

    def test_upload_vpi_winweb_unescaped_quotes_and_odd_quotes(self):
        """WinWeb VPI CSVs with unescaped interior double quotes (quoted commas or odd quotes) must upload cleanly."""
        import io
        import drum_wvi_templates
        import routes_stu

        # 1. Exact WinWeb all-quoted CSV with unescaped quotes around a comma-containing clause + odd quotes (2" bung)
        winweb_csv = (
            '"Status","Track No","SO Branch","Job #","Sequence #","Final Code","Process Type","Age","Net Age",'
            '"Area","Last Scan Date","Weight","Tracking Qty","Size","Type","Lot","Load","pH","Inb UNNA","HC",'
            '"OSD","Inb Prof","Orig Profile","Drum IMBW Indicator","Lab Comments & Instructions"\r\n'
            '"FC","A00Y6MX8  ","SAE","","","CBP","Direct Land HAZ","3","3","\'A-6","12/10/2026","200","150","55","DM",'
            '"57150705","120726TRW14009","7.5","NONE  ","N/A","","2054699","2054699","Yes",'
            '"BLWVI: Exp 12/09/2027. Special Handling: "Use Water Truck to control dust while crushing, compacting and covering containers of this waste." CP-1: 134169"\r\n'
            '"FC","A00ODDQ1  ","WI","","","CBP","Direct Land HAZ","2","5","\'A-4","12/10/2026","310","280","55","DM",'
            '"57150706","120726TRW14009","7.1","NONE","N/A","","2054699","2054699","No","2" bung cap loose"\r\n'
            '"FC","A00MIDDL  ","WI","","","CBPS","Solidify Normal","4","8","\'A-2","12/10/2026","400","350","55","DF",'
            '"57150707","120726TRW14009","6.8","NONE","N/A","","CBPS-INTER","CH301465","NA","Normal drum in between"\r\n'
            '"FC","A00ODDQ2  ","WI","","","CBP","Direct Land HAZ","1","4","\'A-6","12/10/2026","250","220","55","DM",'
            '"57150708","120726TRW14009","7.2","NONE","N/A","","2054699","2054699","No","4" hose residue"\r\n'
        ).encode('utf-8')

        parsed = routes_stu._read_vpi_csv_dataframe(winweb_csv)
        self.assertEqual(len(parsed), 4)
        self.assertEqual(len(parsed.columns), 25)
        self.assertEqual(
            [str(t).strip() for t in parsed['Track No'].tolist()],
            ['A00Y6MX8', 'A00ODDQ1', 'A00MIDDL', 'A00ODDQ2']
        )

        # 2. Full /upload_vpi endpoint imports all 4 rows cleanly without ParserError or silent row loss
        res = self.client.post('/upload_vpi', data={
            'vpi_file': (io.BytesIO(winweb_csv), 'winweb_unescaped_quotes.csv'),
        }, content_type='multipart/form-data')
        self.assertIn(res.status_code, (200, 302))

        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        imported = {
            r['track_no']: dict(r)
            for r in conn.execute(
                "SELECT track_no, inb_prof, weight, ph FROM drum_inventory "
                "WHERE track_no IN ('A00Y6MX8', 'A00ODDQ1', 'A00MIDDL', 'A00ODDQ2')"
            ).fetchall()
        }
        conn.execute("DELETE FROM drum_inventory WHERE track_no IN ('A00Y6MX8', 'A00ODDQ1', 'A00MIDDL', 'A00ODDQ2')")
        conn.execute("DELETE FROM vpi_disposal_log WHERE track_no IN ('A00Y6MX8', 'A00ODDQ1', 'A00MIDDL', 'A00ODDQ2')")
        conn.commit()
        conn.close()

        self.assertEqual(set(imported.keys()), {'A00Y6MX8', 'A00ODDQ1', 'A00MIDDL', 'A00ODDQ2'})
        self.assertEqual(imported['A00Y6MX8']['inb_prof'], '2054699')
        self.assertAlmostEqual(float(imported['A00Y6MX8']['weight']), 200.0, places=2)
        self.assertAlmostEqual(float(imported['A00Y6MX8']['ph']), 7.5, places=2)

        # 3. Built-in Drum WVI templates should not emit raw double quotes into WinWeb
        catalog = drum_wvi_templates.get_drum_wvi_catalog()
        for tpl in catalog.get('templates', []):
            self.assertNotIn('"', tpl.get('template', ''), f"Template {tpl.get('key')} contains raw double quote")

    def test_25_on_hold_flips_uncoded_to_offc_and_vpi_graduation(self):
        """Setting ON HOLD flips UNCODED -> OFFC, keeps lab queue open, excludes from landfill disposal, and graduates when WIN codes it."""
        import io
        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        conn.execute("DELETE FROM drum_inventory WHERE track_no LIKE 'HOLDTEST%'")
        conn.execute("DELETE FROM drum_lab_queue WHERE drum_id LIKE 'HOLDTEST%'")
        conn.execute("DELETE FROM vpi_disposal_log WHERE track_no LIKE 'HOLDTEST%'")
        conn.execute("""
            INSERT INTO drum_inventory (track_no, inb_prof, process_type, weight, ph, age, voc_ppm, voc_weight, import_date, status, location, last_scan_date, job_id, vpi_confirmed)
            VALUES ('HOLDTEST01', 'P100', 'UNCODED', 420.0, 0, 2, 0, 0, '2026-12-10', 'PLANT RECEIVED', 'A-1', '2026-12-10', 'JOB-HOLD-1', 1),
                   ('HOLDTEST02', 'P100', 'UNCODED', 450.0, 0, 2, 0, 0, '2026-12-10', 'PLANT RECEIVED', 'A-1', '2026-12-10', 'JOB-HOLD-1', 1)
        """)
        conn.execute("""
            INSERT INTO drum_lab_queue (job_id, drum_id, profile, status, coded_in_win)
            VALUES ('JOB-HOLD-1', 'HOLDTEST01', 'P100', 'PENDING', 0)
        """)
        conn.commit()
        d1_id = conn.execute("SELECT id FROM drum_inventory WHERE track_no = 'HOLDTEST01'").fetchone()['id']
        d2_id = conn.execute("SELECT id FROM drum_inventory WHERE track_no = 'HOLDTEST02'").fetchone()['id']
        conn.close()

        # 1. Set HOLDTEST01 and HOLDTEST02 -> ON HOLD: process_type must flip UNCODED -> OFFC
        for did in (d1_id, d2_id):
            r = self.client.post('/stu/drum_action', data={
                'drum_id': str(did),
                'action': 'UPDATE_STATUS',
                'status': 'ON HOLD',
            }, headers={'X-Requested-With': 'XMLHttpRequest'})
            self.assertEqual(r.status_code, 200)
            payload = r.get_json()
            self.assertEqual(payload['new_status'], 'ON HOLD')
            self.assertEqual(payload['new_process_type'], 'OFFC')

        # 2. Next VPI still shows HOLDTEST01 UNCODED, drops HOLDTEST02 -> HOLDTEST01 stays ON HOLD/OFFC, lab queue stays open, HOLDTEST02 NOT logged as landfill disposal
        csv_still_uncoded = (
            "Track No,Process Type,Weight,pH,Inb Prof,Age,Type,Area,Last Scan Date\n"
            "HOLDTEST01,,420,0,P100,3,DM,A-1,12/11/2026\n"
        )
        r_vpi1 = self.client.post('/upload_vpi', data={
            'vpi_file': (io.BytesIO(csv_still_uncoded.encode('utf-8')), 'vpi_hold1.csv'),
            'processed_date': '2026-12-11',
            'preserve_pipeline': '0',
        }, content_type='multipart/form-data')
        self.assertIn(r_vpi1.status_code, (200, 302))

        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        row1 = dict(conn.execute("SELECT status, process_type FROM drum_inventory WHERE track_no = 'HOLDTEST01'").fetchone())
        lq1 = dict(conn.execute("SELECT status, coded_in_win FROM drum_lab_queue WHERE drum_id = 'HOLDTEST01'").fetchone())
        disp_cnt = conn.execute("SELECT COUNT(*) FROM vpi_disposal_log WHERE track_no = 'HOLDTEST02'").fetchone()[0]
        conn.close()
        self.assertEqual(row1['status'], 'ON HOLD')
        self.assertEqual(row1['process_type'], 'OFFC')
        self.assertEqual(lq1['status'], 'PENDING', "OFFC/ON HOLD drum must not prematurely close drum_lab_queue")
        self.assertEqual(int(lq1['coded_in_win'] or 0), 0)
        self.assertEqual(disp_cnt, 0, "OFFC/ON HOLD drum must never be logged as Unit 35 landfill disposal")

        # 3. Taking HOLDTEST01 off ON HOLD back to PLANT RECEIVED reverts OFFC -> UNCODED
        conn = original_connect(TEST_DB_PATH)
        d1_new_id = conn.execute("SELECT id FROM drum_inventory WHERE track_no = 'HOLDTEST01'").fetchone()[0]
        conn.close()
        r_clear = self.client.post('/stu/drum_action', data={
            'drum_id': str(d1_new_id),
            'action': 'UPDATE_STATUS',
            'status': 'PLANT RECEIVED',
        }, headers={'X-Requested-With': 'XMLHttpRequest'})
        self.assertEqual(r_clear.get_json()['new_process_type'], 'UNCODED')

        # 4. Put back ON HOLD, then upload VPI with official non-hold code -> auto-graduates to FINAL CODED
        self.client.post('/stu/drum_action', data={'drum_id': str(d1_new_id), 'action': 'UPDATE_STATUS', 'status': 'ON HOLD'}, headers={'X-Requested-With': 'XMLHttpRequest'})
        csv_coded = (
            "Track No,Process Type,Weight,pH,Inb Prof,Age,Type,Area,Last Scan Date\n"
            "HOLDTEST01,SOLIDIFY NORMAL,420,7,P100,4,DM,A-1,12/12/2026\n"
        )
        self.client.post('/upload_vpi', data={
            'vpi_file': (io.BytesIO(csv_coded.encode('utf-8')), 'vpi_hold2.csv'),
            'processed_date': '2026-12-12',
            'preserve_pipeline': '1',
        }, content_type='multipart/form-data')

        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        row1_grad = dict(conn.execute("SELECT status, process_type FROM drum_inventory WHERE track_no = 'HOLDTEST01'").fetchone())
        conn.execute("DELETE FROM drum_inventory WHERE track_no LIKE 'HOLDTEST%'")
        conn.execute("DELETE FROM drum_lab_queue WHERE drum_id LIKE 'HOLDTEST%'")
        conn.commit()
        conn.close()
        self.assertEqual(row1_grad['status'], 'FINAL CODED')
        self.assertEqual(row1_grad['process_type'], 'SOLIDIFY NORMAL')

    def test_26_chemist_lab_entry_promotes_sampled_and_vpi_graduation(self):
        """Chemist check-in and lab result save promote PLANT RECEIVED -> SAMPLED; VPI preserves while uncoded and graduates once coded."""
        import io
        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        conn.execute("DELETE FROM drum_inventory WHERE track_no LIKE 'SAMPTEST%'")
        conn.execute("DELETE FROM drum_lab_queue WHERE drum_id LIKE 'SAMPTEST%'")
        conn.execute("""
            INSERT INTO drum_inventory (track_no, inb_prof, process_type, weight, ph, age, voc_ppm, voc_weight, import_date, status, location, last_scan_date, job_id, vpi_confirmed)
            VALUES ('SAMPTEST01', 'P100', 'UNCODED', 390.0, 0, 1, 0, 0, '2026-12-10', 'PLANT RECEIVED', 'A-1', '2026-12-10', 'JOB-SAMP-1', 1),
                   ('SAMPTEST02', 'P100', 'UNCODED', 410.0, 0, 1, 0, 0, '2026-12-10', 'PLANT RECEIVED', 'A-1', '2026-12-10', 'JOB-SAMP-1', 1)
        """)
        conn.execute("""
            INSERT INTO drum_lab_queue (job_id, drum_id, profile, manifest, status, tests_required)
            VALUES ('JOB-SAMP-1', 'SAMPTEST01', 'P100', 'MAN-S1', 'PENDING', 'pH, Visual'),
                   ('JOB-SAMP-1', 'SAMPTEST02', 'P100', 'MAN-S1', 'RECEIVED', 'pH, Visual')
        """)
        conn.commit()
        q2_id = conn.execute("SELECT id FROM drum_lab_queue WHERE drum_id = 'SAMPTEST02'").fetchone()['id']
        conn.close()

        # 1. Chemist check-in promotes SAMPTEST01 -> SAMPLED
        r_chk = self.client.post('/api/chemist/check_in_drum', json={'drum_id': 'SAMPTEST01'})
        self.assertEqual(r_chk.status_code, 200)

        # 2. Chemist single-drum save promotes SAMPTEST02 -> SAMPLED
        r_save = self.client.post('/api/chemist/save_single_drum', json={
            'drum_db_id': q2_id, 'status': 'COMPLETED', 'ph': '7.2', 'voc': '5', 'flashpoint': '>140',
        })
        self.assertEqual(r_save.status_code, 200)

        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        sts = {r['track_no']: r['status'] for r in conn.execute("SELECT track_no, status FROM drum_inventory WHERE track_no LIKE 'SAMPTEST%'").fetchall()}
        conn.close()
        self.assertEqual(sts.get('SAMPTEST01'), 'SAMPLED')
        self.assertEqual(sts.get('SAMPTEST02'), 'SAMPLED')

        # 3. VPI upload: SAMPTEST01 stays uncoded -> stays SAMPLED; SAMPTEST02 gets coded -> graduates to FINAL CODED
        csv_mix = (
            "Track No,Process Type,Weight,pH,Inb Prof,Age,Type,Area,Last Scan Date\n"
            "SAMPTEST01,,390,0,P100,2,DM,A-1,12/11/2026\n"
            "SAMPTEST02,STABSOLIDS 1,410,7.2,P100,2,DM,A-1,12/11/2026\n"
        )
        self.client.post('/upload_vpi', data={
            'vpi_file': (io.BytesIO(csv_mix.encode('utf-8')), 'vpi_samp.csv'),
            'processed_date': '2026-12-11',
            'preserve_pipeline': '1',
        }, content_type='multipart/form-data')

        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        sts_after = {r['track_no']: r['status'] for r in conn.execute("SELECT track_no, status FROM drum_inventory WHERE track_no LIKE 'SAMPTEST%'").fetchall()}
        conn.execute("DELETE FROM drum_inventory WHERE track_no LIKE 'SAMPTEST%'")
        conn.execute("DELETE FROM drum_lab_queue WHERE drum_id LIKE 'SAMPTEST%'")
        conn.commit()
        conn.close()
        self.assertEqual(sts_after.get('SAMPTEST01'), 'SAMPLED')
        self.assertEqual(sts_after.get('SAMPTEST02'), 'FINAL CODED')

    def test_27_picklist_export_marks_final_coded_on_picklist_and_disposal_eligible(self):
        """Export Picklist marks only FINAL CODED selected drums as ON PICKLIST, preserves across VPI, and credits Unit 35 on removal."""
        import io
        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        conn.execute("DELETE FROM drum_inventory WHERE track_no LIKE 'PICKTEST%'")
        conn.execute("DELETE FROM vpi_disposal_log WHERE track_no LIKE 'PICKTEST%'")
        conn.execute("""
            INSERT INTO drum_inventory (track_no, inb_prof, process_type, weight, ph, age, voc_ppm, voc_weight, import_date, status, location, last_scan_date, vpi_confirmed)
            VALUES ('PICKTEST01', 'P100', 'SOLIDIFY NORMAL', 800.0, 7.0, 5, 10.0, 8000.0, '2026-12-10', 'FINAL CODED', 'A-2', '2026-12-10', 1),
                   ('PICKTEST02', 'P100', 'UNCODED', 400.0, 0.0, 2, 0.0, 0.0, '2026-12-10', 'PLANT RECEIVED', 'A-2', '2026-12-10', 1)
        """)
        conn.commit()
        ids = {r['track_no']: str(r['id']) for r in conn.execute("SELECT id, track_no FROM drum_inventory WHERE track_no LIKE 'PICKTEST%'").fetchall()}
        conn.close()

        # 1. Read-only export (mark_picklist=0) leaves statuses unchanged
        r_ro = self.client.post('/export_stu', data={
            'selected_drums': [ids['PICKTEST01'], ids['PICKTEST02']],
            'category_name': 'ReadOnlyCheck',
            'mark_picklist': '0',
        })
        self.assertEqual(r_ro.status_code, 200)
        self.assertEqual(r_ro.headers.get('X-Picklist-Updated-Count'), '0')

        # 2. Picklist export (mark_picklist=1) promotes ONLY FINAL CODED PICKTEST01 -> ON PICKLIST
        r_pl = self.client.post('/export_stu', data={
            'selected_drums': [ids['PICKTEST01'], ids['PICKTEST02']],
            'category_name': 'Solidification',
            'mark_picklist': '1',
        })
        self.assertEqual(r_pl.status_code, 200)
        self.assertEqual(r_pl.headers.get('X-Picklist-Updated-Count'), '1')
        self.assertEqual(r_pl.headers.get('X-Picklist-Updated-Ids'), ids['PICKTEST01'])

        # 3. Next VPI still contains PICKTEST01 -> preserves ON PICKLIST
        csv_stay = (
            "Track No,Process Type,Weight,pH,Inb Prof,Age,Type,Area,Last Scan Date\n"
            "PICKTEST01,SOLIDIFY NORMAL,800,7,P100,6,DM,A-2,12/11/2026\n"
            "PICKTEST02,,400,0,P100,3,DM,A-2,12/11/2026\n"
        )
        self.client.post('/upload_vpi', data={
            'vpi_file': (io.BytesIO(csv_stay.encode('utf-8')), 'vpi_pick_stay.csv'),
            'processed_date': '2026-12-11',
            'preserve_pipeline': '1',
        }, content_type='multipart/form-data')

        conn = original_connect(TEST_DB_PATH)
        st_stay = conn.execute("SELECT status FROM drum_inventory WHERE track_no = 'PICKTEST01'").fetchone()[0]
        conn.close()
        self.assertEqual(st_stay, 'ON PICKLIST')

        # 4. Subsequent VPI removes PICKTEST01 -> credited to vpi_disposal_log (Unit 35 landfill)
        csv_gone = (
            "Track No,Process Type,Weight,pH,Inb Prof,Age,Type,Area,Last Scan Date\n"
            "PICKTEST02,,400,0,P100,4,DM,A-2,12/12/2026\n"
        )
        self.client.post('/upload_vpi', data={
            'vpi_file': (io.BytesIO(csv_gone.encode('utf-8')), 'vpi_pick_gone.csv'),
            'processed_date': '2026-12-12',
            'preserve_pipeline': '1',
        }, content_type='multipart/form-data')

        conn = original_connect(TEST_DB_PATH)
        disp_row = conn.execute("SELECT track_no, weight_tons FROM vpi_disposal_log WHERE track_no = 'PICKTEST01'").fetchone()
        conn.execute("DELETE FROM drum_inventory WHERE track_no LIKE 'PICKTEST%'")
        conn.execute("DELETE FROM vpi_disposal_log WHERE track_no LIKE 'PICKTEST%'")
        conn.commit()
        conn.close()
        self.assertIsNotNone(disp_row, "ON PICKLIST drum leaving VPI must be credited to Unit 35 landfill")
        self.assertAlmostEqual(float(disp_row[1]), 0.4, places=3)

    def test_28_bulk_status_updates_and_offc_sync(self):
        """POST /stu/bulk_status updates multiple drums at once and enforces ON HOLD <-> OFFC sync."""
        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        conn.execute("DELETE FROM drum_inventory WHERE track_no LIKE 'BULKST%'")
        conn.execute("""
            INSERT INTO drum_inventory (track_no, inb_prof, process_type, weight, ph, age, voc_ppm, voc_weight, import_date, status, location, last_scan_date, vpi_confirmed)
            VALUES ('BULKST01', 'P100', 'UNCODED', 300.0, 0, 1, 0, 0, '2026-12-10', 'PLANT RECEIVED', 'A-1', '2026-12-10', 1),
                   ('BULKST02', 'P100', 'SOLIDIFY NORMAL', 500.0, 7, 2, 0, 0, '2026-12-10', 'FINAL CODED', 'A-2', '2026-12-10', 1)
        """)
        conn.commit()
        ids = [str(r['id']) for r in conn.execute("SELECT id FROM drum_inventory WHERE track_no LIKE 'BULKST%' ORDER BY track_no").fetchall()]
        conn.close()

        r = self.client.post('/stu/bulk_status', json={'selected_drums': ids, 'status': 'ON HOLD'})
        self.assertEqual(r.status_code, 200)
        upd = {u['id']: u for u in r.get_json()['updated']}
        self.assertEqual(upd[ids[0]]['new_status'], 'ON HOLD')
        self.assertEqual(upd[ids[0]]['new_process_type'], 'OFFC')
        self.assertEqual(upd[ids[1]]['new_status'], 'ON HOLD')
        self.assertEqual(upd[ids[1]]['new_process_type'], 'SOLIDIFY NORMAL')

        # Unsupported bulk status returns 400
        r_bad = self.client.post('/stu/bulk_status', json={'selected_drums': ids, 'status': 'DELETED'})
        self.assertEqual(r_bad.status_code, 400)

        conn = original_connect(TEST_DB_PATH)
        conn.execute("DELETE FROM drum_inventory WHERE track_no LIKE 'BULKST%'")
        conn.commit()
        conn.close()

    def test_29_drum_status_ui_banner_separated_dropdowns_and_chips(self):
        """Verify DHSA STU pill, non-clipping .st-sel width, separated Drum/Put Pile lists, no Deleted option, Bulk Status, Export Picklist, and chips."""
        resp = self.client.get('/stu/hub?view=inventory')
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn('DHSA STU', html)
        self.assertNotIn('>UNIT 34 STU<', html)
        self.assertIn('min-width: 126px; width: 128px;', html)
        self.assertIn('PUT_PILE_STATUS_OPTIONS', html)
        self.assertIn('DRUM_STATUS_OPTIONS', html)
        self.assertNotIn('<option value="DELETED">', html)
        self.assertIn('Bulk Status', html)
        self.assertIn('Export Picklist .xlsx', html)
        self.assertIn('pill-offc-hold-btn', html)
        self.assertIn('pill-on-picklist-btn', html)
        self.assertIn('pill-rejected-btn', html)
        self.assertIn("'OFFC_HOLD', 'ON_PICKLIST', 'REJECTED_ONLY'", html)

    def test_30_delete_restore_drums_and_vpi_exclusion(self):
        """Single/bulk delete archives drums to Recently Deleted, excludes from VPI re-import & disposal log, and restores cleanly."""
        import io
        conn = original_connect(TEST_DB_PATH)
        conn.row_factory = sqlite3.Row
        conn.execute("DELETE FROM drum_inventory WHERE track_no LIKE 'DELTEST%'")
        conn.execute("DELETE FROM vpi_disposal_log WHERE track_no LIKE 'DELTEST%'")
        try:
            conn.execute("DELETE FROM deleted_records_bin WHERE source_table = 'drum_inventory'")
        except sqlite3.OperationalError:
            pass
        conn.execute("""
            INSERT INTO drum_inventory (track_no, inb_prof, process_type, weight, ph, age, voc_ppm, voc_weight, import_date, status, location, last_scan_date, vpi_confirmed)
            VALUES ('DELTEST01', 'P100', 'SOLIDIFY NORMAL', 400.0, 7, 1, 0, 0, '2026-12-10', 'FINAL CODED', 'A-1', '2026-12-10', 1),
                   ('DELTEST02', 'P100', 'UNCODED', 350.0, 0, 1, 0, 0, '2026-12-10', 'PLANT RECEIVED', 'A-2', '2026-12-10', 1),
                   ('DELTEST03', 'P100', 'SOLIDIFY NORMAL', 500.0, 7, 2, 0, 0, '2026-12-10', 'FINAL CODED', 'A-1', '2026-12-10', 1),
                   ('DELTEST04', 'P100', 'SOLIDIFY NORMAL', 420.0, 7, 2, 0, 0, '2026-12-10', 'FINAL CODED', 'A-1', '2026-12-10', 1)
        """)
        conn.commit()
        rows = {
            r['track_no']: str(r['id'])
            for r in conn.execute("SELECT id, track_no FROM drum_inventory WHERE track_no LIKE 'DELTEST%'").fetchall()
        }
        conn.close()

        # 1. Single delete removes DELTEST01 and archives it
        r1 = self.client.post('/stu/delete_drums', json={'drum_ids': [rows['DELTEST01']]})
        self.assertEqual(r1.status_code, 200)
        d1 = r1.get_json()
        self.assertEqual(d1['status'], 'success')
        self.assertEqual(d1['deleted_count'], 1)
        self.assertEqual(d1['deleted_tracks'], ['DELTEST01'])
        self.assertEqual(d1['deleted_bin_count'], 1)

        # 2. Bulk delete removes DELTEST02 & DELTEST03 with shared batch_token
        r2 = self.client.post('/stu/delete_drums', json={'drum_ids': [rows['DELTEST02'], rows['DELTEST03']]})
        self.assertEqual(r2.status_code, 200)
        d2 = r2.get_json()
        self.assertEqual(d2['deleted_count'], 2)
        self.assertTrue(d2['batch_token'])
        self.assertEqual(d2['deleted_bin_count'], 3)

        # 3. Validation checks
        self.assertEqual(self.client.post('/stu/delete_drums', json={'drum_ids': []}).status_code, 400)

        # 4. Deleted bin list contains all 3
        r_bin = self.client.get('/api/stu/inventory/deleted_bin')
        self.assertEqual(r_bin.status_code, 200)
        bin_data = r_bin.get_json()
        self.assertEqual(bin_data['count'], 3)
        del1_bin_id = next(item['id'] for item in bin_data['items'] if 'DELTEST01' in item['summary'])

        # 5. Inventory page renders Delete controls and bin count
        r_page = self.client.get('/stu/hub?view=inventory')
        self.assertEqual(r_page.status_code, 200)
        html = r_page.get_data(as_text=True)
        self.assertIn('Delete Selected Drums', html)
        self.assertIn('Recently Deleted', html)
        self.assertIn('deleteSingleDrum(', html)
        self.assertIn('drumDeletedBinModal', html)

        # 6. Upload VPI containing DELTEST01, DELTEST02, DELTEST03, and DELTEST04:
        #    deleted tracks must NOT reappear and must NOT be logged to vpi_disposal_log
        csv_reupload = (
            "Track No,Process Type,Weight,pH,Inb Prof,Age,Type,Area,Last Scan Date\n"
            "DELTEST01,SOLIDIFY NORMAL,400,7,P100,2,DM,A-1,12/12/2026\n"
            "DELTEST02,UNCODED,350,0,P100,2,DM,A-2,12/12/2026\n"
            "DELTEST03,SOLIDIFY NORMAL,500,7,P100,3,DM,A-1,12/12/2026\n"
            "DELTEST04,SOLIDIFY NORMAL,420,7,P100,3,DM,A-1,12/12/2026\n"
        )
        r_vpi = self.client.post('/upload_vpi', data={
            'vpi_file': (io.BytesIO(csv_reupload.encode('utf-8')), 'vpi_del_guard.csv'),
            'processed_date': '2026-12-12',
            'preserve_pipeline': '1',
        }, content_type='multipart/form-data')
        self.assertIn(r_vpi.status_code, (200, 302))

        conn = original_connect(TEST_DB_PATH)
        inv_tracks = {r[0] for r in conn.execute("SELECT track_no FROM drum_inventory WHERE track_no LIKE 'DELTEST%'").fetchall()}
        disp_tracks = {r[0] for r in conn.execute("SELECT track_no FROM vpi_disposal_log WHERE track_no LIKE 'DELTEST%'").fetchall()}
        conn.close()
        self.assertEqual(inv_tracks, {'DELTEST04'})
        self.assertEqual(disp_tracks, set())

        # 7. Restore single drum (DELTEST01) via bin_id and bulk batch (DELTEST02 & DELTEST03) via batch_token
        r_res1 = self.client.post('/api/stu/inventory/restore_deleted', json={'bin_id': del1_bin_id})
        self.assertEqual(r_res1.status_code, 200)
        self.assertEqual(r_res1.get_json()['count'], 2)

        r_res2 = self.client.post('/api/stu/inventory/restore_deleted', json={'batch_token': d2['batch_token']})
        self.assertEqual(r_res2.status_code, 200)
        self.assertEqual(r_res2.get_json()['count'], 0)

        conn = original_connect(TEST_DB_PATH)
        inv_tracks_after = {r[0] for r in conn.execute("SELECT track_no FROM drum_inventory WHERE track_no LIKE 'DELTEST%'").fetchall()}
        conn.close()
        self.assertEqual(inv_tracks_after, {'DELTEST01', 'DELTEST02', 'DELTEST03', 'DELTEST04'})

        # 8. After restore, VPI upload includes DELTEST01 again
        r_vpi2 = self.client.post('/upload_vpi', data={
            'vpi_file': (io.BytesIO(csv_reupload.encode('utf-8')), 'vpi_after_restore.csv'),
            'processed_date': '2026-12-12',
            'preserve_pipeline': '1',
        }, content_type='multipart/form-data')
        self.assertIn(r_vpi2.status_code, (200, 302))

        conn = original_connect(TEST_DB_PATH)
        inv_tracks_final = {r[0] for r in conn.execute("SELECT track_no FROM drum_inventory WHERE track_no LIKE 'DELTEST%'").fetchall()}
        conn.execute("DELETE FROM drum_inventory WHERE track_no LIKE 'DELTEST%'")
        conn.execute("DELETE FROM vpi_disposal_log WHERE track_no LIKE 'DELTEST%'")
        conn.execute("DELETE FROM deleted_records_bin WHERE source_table = 'drum_inventory'")
        conn.commit()
        conn.close()
        self.assertEqual(inv_tracks_final, {'DELTEST01', 'DELTEST02', 'DELTEST03', 'DELTEST04'})

if __name__ == '__main__':
    unittest.main()
