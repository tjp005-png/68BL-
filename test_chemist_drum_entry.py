import unittest
import sqlite3
import os
from contextlib import closing

# Use test environment isolation
os.environ['DB_PATH'] = 'unit_test.db'
os.environ['PORT'] = '5099'

from app import app, upgrade_db
from database import get_db_connection

class TestChemistDrumEntry(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        upgrade_db()
        
    def setUp(self):
        self.client = app.test_client()
        with closing(get_db_connection()) as conn:
            # Clean up and seed test drum lab queue
            conn.execute("DELETE FROM drum_lab_queue WHERE job_id = 'TEST_JOB_BENCH'")
            conn.execute('''
                INSERT INTO drum_lab_queue (job_id, drum_id, profile, manifest, tests_required, status, sample_num, waste_code)
                VALUES 
                ('TEST_JOB_BENCH', 'DRUM-001', 'PROF_CP1', 'MAN-101', 'CP1 RECERT VOC', 'PENDING', '#1', 'CBP-1'),
                ('TEST_JOB_BENCH', 'DRUM-002', 'PROF_VOC', 'MAN-101', 'VOC TEST 1-IN-10', 'PENDING', '#2', 'CNOS'),
                ('TEST_JOB_BENCH', 'DRUM-003', 'PROF_STD', 'MAN-101', 'FingerPrint', 'PENDING', '#3', 'CBP-1'),
                ('TEST_JOB_BENCH', 'DRUM-004', 'PROF_STD', 'MAN-101', 'FingerPrint', 'PENDING', '#4', 'CBP-1')
            ''')
            conn.commit()

    def tearDown(self):
        with closing(get_db_connection()) as conn:
            conn.execute("DELETE FROM drum_lab_queue WHERE job_id = 'TEST_JOB_BENCH'")
            conn.commit()

    def test_01_chemist_dashboard_shows_pending_drum_counter(self):
        res = self.client.get('/chemist')
        self.assertEqual(res.status_code, 200)
        self.assertIn(b'Drum Lab Queue', res.data)

    def test_02_chemist_drums_queue_displays_progress(self):
        res = self.client.get('/chemist/drums')
        self.assertEqual(res.status_code, 200)
        self.assertIn(b'TEST_JOB_BENCH', res.data)
        self.assertIn(b'4 Samples', res.data)

    def test_03_bulk_grid_segments_into_three_tiers_and_ipad_attrs(self):
        res = self.client.get('/chemist/drums/bulk/TEST_JOB_BENCH')
        self.assertEqual(res.status_code, 200)
        html = res.data.decode('utf-8')
        
        # Verify 3 tiered headers
        self.assertIn('1. NEW PROFILE & RECERTIFICATION', html)
        self.assertIn('2. COMPLIANCE FINGERPRINT with VOC TEST', html)
        self.assertIn('3. STANDARD FINGERPRINT ONLY', html)
        
        # Verify Sample # and Drum ID
        self.assertIn('#1', html)
        self.assertIn('DRUM-001', html)
        self.assertIn('DRUM-002', html)
        self.assertIn('DRUM-003', html)
        self.assertIn('DRUM-004', html)
        
        # Verify iPad optimization: inputmode="decimal" and sticky classes
        self.assertIn('inputmode="decimal"', html)
        self.assertIn('sticky-col-sample', html)
        self.assertIn('sticky-col-drum', html)
        self.assertIn('fixed-bottom-bar', html)
        self.assertIn('applyToBatch', html)

    def test_04_submit_results_persists_and_redirects_to_chemist_drums(self):
        with closing(get_db_connection()) as conn:
            row1 = conn.execute("SELECT id FROM drum_lab_queue WHERE drum_id = 'DRUM-001'").fetchone()
            row2 = conn.execute("SELECT id FROM drum_lab_queue WHERE drum_id = 'DRUM-003'").fetchone()

        post_data = {
            'job_id': 'TEST_JOB_BENCH',
            'drum_db_id': [str(row1['id']), str(row2['id'])],
            f'ph_{row1["id"]}': '7.4',
            f'voc_{row1["id"]}': '2.1',
            f'flashpoint_{row1["id"]}': '>200',
            f'notes_{row1["id"]}': 'CP1 pass',
            f'status_{row1["id"]}': 'COMPLETED',
            
            f'ph_{row2["id"]}': '6.8',
            f'flashpoint_{row2["id"]}': '>200',
            f'notes_{row2["id"]}': 'Fingerprint routine'
        }
        
        res = self.client.post('/chemist/drums/bulk/submit', data=post_data, follow_redirects=False)
        # Verify redirect is to /chemist/drums, NOT /stu/hub
        self.assertEqual(res.status_code, 302)
        self.assertIn('/chemist/drums', res.headers['Location'])
        
        # Check database persistence
        with closing(get_db_connection()) as conn:
            d1 = conn.execute("SELECT * FROM drum_lab_queue WHERE id = ?", (row1['id'],)).fetchone()
            d2 = conn.execute("SELECT * FROM drum_lab_queue WHERE id = ?", (row2['id'],)).fetchone()
            
            self.assertEqual(d1['ph_result'], 7.4)
            self.assertEqual(d1['voc_result'], 2.1)
            self.assertEqual(d1['flashpoint'], '>200')
            self.assertEqual(d1['notes'], 'CP1 pass')
            self.assertEqual(d1['status'], 'COMPLETED')
            
            self.assertEqual(d2['ph_result'], 6.8)
            self.assertEqual(d2['flashpoint'], '>200')
            self.assertEqual(d2['status'], 'COMPLETED')

if __name__ == '__main__':
    unittest.main()
