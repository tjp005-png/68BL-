import unittest
import sqlite3
import os
import json
from contextlib import closing

# Use test environment isolation
os.environ['DB_PATH'] = 'unit_test.db'
os.environ['PORT'] = '5099'

from app import app, upgrade_db
from database import get_db_connection

class TestClearLoads(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        upgrade_db()
        
    def setUp(self):
        self.client = app.test_client()
        with closing(get_db_connection()) as conn:
            # Clean up and seed test data
            conn.execute("DELETE FROM drum_lab_queue WHERE job_id LIKE 'TEST_CLEAR_%'")
            conn.execute("DELETE FROM drum_inventory WHERE job_id LIKE 'TEST_CLEAR_%'")
            
            # Load 1: to archive
            conn.execute('''
                INSERT INTO drum_lab_queue (job_id, drum_id, profile, manifest, tests_required, status)
                VALUES 
                ('TEST_CLEAR_ARCHIVE_1', 'DRUM-A1', 'PROF_TEST', 'MAN-01', 'FingerPrint', 'COMPLETED'),
                ('TEST_CLEAR_ARCHIVE_1', 'DRUM-A2', 'PROF_TEST', 'MAN-01', 'FingerPrint', 'PENDING')
            ''')
            conn.execute('''
                INSERT INTO drum_inventory (job_id, track_no, inb_prof, process_type, status)
                VALUES ('TEST_CLEAR_ARCHIVE_1', 'DRUM-A1', 'PROF_TEST', 'PENDING SAMPLING', 'PLANT RECEIVED')
            ''')
            
            # Load 2: to delete
            conn.execute('''
                INSERT INTO drum_lab_queue (job_id, drum_id, profile, manifest, tests_required, status)
                VALUES 
                ('TEST_CLEAR_DELETE_2', 'DRUM-D1', 'PROF_TEST2', 'MAN-02', 'FingerPrint', 'PENDING'),
                ('TEST_CLEAR_DELETE_2', 'DRUM-D2', 'PROF_TEST2', 'MAN-02', 'FingerPrint', 'PENDING')
            ''')
            conn.execute('''
                INSERT INTO drum_inventory (job_id, track_no, inb_prof, process_type, status)
                VALUES ('TEST_CLEAR_DELETE_2', 'DRUM-D1', 'PROF_TEST2', 'PENDING SAMPLING', 'PLANT RECEIVED')
            ''')

            # Load 3 & 4: for bulk clearing
            conn.execute('''
                INSERT INTO drum_lab_queue (job_id, drum_id, profile, manifest, tests_required, status)
                VALUES 
                ('TEST_CLEAR_BULK_3', 'DRUM-B1', 'PROF_TEST3', 'MAN-03', 'FingerPrint', 'PENDING'),
                ('TEST_CLEAR_BULK_4', 'DRUM-B2', 'PROF_TEST4', 'MAN-04', 'FingerPrint', 'PENDING')
            ''')
            conn.commit()

    def tearDown(self):
        with closing(get_db_connection()) as conn:
            conn.execute("DELETE FROM drum_lab_queue WHERE job_id LIKE 'TEST_CLEAR_%'")
            conn.execute("DELETE FROM drum_inventory WHERE job_id LIKE 'TEST_CLEAR_%'")
            conn.commit()

    def test_01_single_load_archive(self):
        # Archive TEST_CLEAR_ARCHIVE_1
        res = self.client.post('/api/stu/clear_load', json={
            'job_id': 'TEST_CLEAR_ARCHIVE_1',
            'action': 'archive'
        })
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertTrue(data['success'])
        self.assertEqual(data['action'], 'archive')

        with closing(get_db_connection()) as conn:
            # All samples in queue should be FINAL CODED
            rows = conn.execute("SELECT status FROM drum_lab_queue WHERE job_id = 'TEST_CLEAR_ARCHIVE_1'").fetchall()
            self.assertTrue(all(r['status'] == 'FINAL CODED' for r in rows))

            # Inventory drum process_type should be updated to TESTED
            inv = conn.execute("SELECT process_type FROM drum_inventory WHERE job_id = 'TEST_CLEAR_ARCHIVE_1'").fetchone()
            self.assertEqual(inv['process_type'], 'TESTED')

        # Verify it no longer appears in Active Loads in Progress on /stu/hub?view=pipeline
        res_hub = self.client.get('/stu/hub?view=pipeline')
        self.assertNotIn(b'TEST_CLEAR_ARCHIVE_1', res_hub.data)

        # Verify /chemist/drums redirects cleanly to /stu/hub?view=pipeline and omits archived load
        res_chem = self.client.get('/chemist/drums', follow_redirects=True)
        self.assertEqual(res_chem.status_code, 200)
        self.assertNotIn(b'TEST_CLEAR_ARCHIVE_1', res_chem.data)

        # Verify it DOES appear when ?show_archived=1 (both directly and via /chemist/drums redirect)
        res_archived = self.client.get('/chemist/drums?show_archived=1', follow_redirects=True)
        self.assertEqual(res_archived.status_code, 200)
        self.assertIn(b'TEST_CLEAR_ARCHIVE_1', res_archived.data)

    def test_02_single_load_delete(self):
        with self.client.session_transaction() as sess:
            sess['admin_logged_in'] = True
        # Delete TEST_CLEAR_DELETE_2
        res = self.client.post('/api/stu/clear_load', json={
            'job_id': 'TEST_CLEAR_DELETE_2',
            'action': 'delete'
        })
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertTrue(data['success'])
        self.assertEqual(data['action'], 'delete')

        with closing(get_db_connection()) as conn:
            # Lab queue rows should be completely gone
            q_count = conn.execute("SELECT COUNT(*) FROM drum_lab_queue WHERE job_id = 'TEST_CLEAR_DELETE_2'").fetchone()[0]
            self.assertEqual(q_count, 0)

            # Pending sampling drum inventory rows should be removed
            inv_count = conn.execute("SELECT COUNT(*) FROM drum_inventory WHERE job_id = 'TEST_CLEAR_DELETE_2'").fetchone()[0]
            self.assertEqual(inv_count, 0)

    def test_03_bulk_load_clear(self):
        # Bulk archive 3 and 4
        res = self.client.post('/api/stu/clear_load', json={
            'job_ids': ['TEST_CLEAR_BULK_3', 'TEST_CLEAR_BULK_4'],
            'action': 'archive'
        })
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertTrue(data['success'])
        self.assertEqual(data['cleared_count'], 2)

        with closing(get_db_connection()) as conn:
            rows = conn.execute("SELECT status FROM drum_lab_queue WHERE job_id IN ('TEST_CLEAR_BULK_3', 'TEST_CLEAR_BULK_4')").fetchall()
            self.assertEqual(len(rows), 2)
            self.assertTrue(all(r['status'] == 'FINAL CODED' for r in rows))

    def test_04_ui_elements_render(self):
        # Check consolidated /stu/hub?view=pipeline has checkboxes, clear dropdown, and Active/Off-VPI/Archived tabs
        res_hub = self.client.get('/stu/hub?view=pipeline')
        self.assertEqual(res_hub.status_code, 200)
        html_hub = res_hub.data.decode('utf-8')
        self.assertIn('selectAllLoads', html_hub)
        self.assertIn('clearSingleLoad', html_hub)
        self.assertIn('clearSelectedLoads', html_hub)
        self.assertIn('Archive / Complete', html_hub)
        self.assertIn('Delete Load', html_hub)
        self.assertIn('Active Yard', html_hub)
        self.assertIn('Off-VPI / Historical', html_hub)
        self.assertIn('Archived', html_hub)

        # Check /chemist/drums redirects cleanly to the consolidated pipeline view
        res_chem_redir = self.client.get('/chemist/drums', follow_redirects=False)
        self.assertEqual(res_chem_redir.status_code, 302)
        self.assertIn('/stu/hub?view=pipeline', res_chem_redir.headers['Location'])

    def test_05_new_load_drum_sync_not_zero_or_empty(self):
        # Verify that a newly created load with queued drums never shows 0 Drums or Empty Load
        from datetime import date
        today_iso = date.today().isoformat()
        with closing(get_db_connection()) as conn:
            conn.execute("DELETE FROM drum_inventory WHERE job_id = 'TEST_CLEAR_NEW_5'")
            conn.execute("DELETE FROM drum_lab_queue WHERE job_id = 'TEST_CLEAR_NEW_5'")
            # Insert 3 queued drums
            for i in range(1, 4):
                conn.execute('''
                    INSERT INTO drum_lab_queue (job_id, drum_id, profile, manifest, status, created_at)
                    VALUES ('TEST_CLEAR_NEW_5', ?, 'PROF_5', 'MAN_5', 'PENDING', ?)
                ''', (f'DRUM-NEW-{i}', today_iso))
            conn.commit()

        res = self.client.get('/stu/hub?view=pipeline')
        self.assertEqual(res.status_code, 200)
        html = res.data.decode('utf-8')
        self.assertIn('TEST_CLEAR_NEW_5', html)
        self.assertIn('3 Drums', html)
        self.assertNotIn('Empty Load', html)
        self.assertIn('Pending Lab Analysis', html)

if __name__ == '__main__':
    unittest.main()
