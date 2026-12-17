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

class TestChemistDrumEntry(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        upgrade_db()
        
    def setUp(self):
        self.client = app.test_client()
        with closing(get_db_connection()) as conn:
            # Clean up and seed test drum lab queue
            conn.execute("DELETE FROM drum_lab_queue WHERE job_id = 'TEST_JOB_BENCH'")
            conn.execute("DELETE FROM voc_analyzer_logs WHERE profile_number IN ('PROF_CP1', 'PROF_VOC', 'PROF_STD')")
            from datetime import date
            today_iso = date.today().isoformat()
            conn.execute('''
                INSERT INTO drum_lab_queue (job_id, drum_id, profile, manifest, tests_required, status, sample_num, waste_code, created_at)
                VALUES 
                ('TEST_JOB_BENCH', 'DRUM-001', 'PROF_CP1', 'MAN-101', 'NEW PROFILE CP1 VOC', 'PENDING', '#1', 'CBP-1', ?),
                ('TEST_JOB_BENCH', 'DRUM-002', 'PROF_VOC', 'MAN-101', 'VOC TEST 1-IN-10', 'PENDING', '#2', 'CNOS', ?),
                ('TEST_JOB_BENCH', 'DRUM-003', 'PROF_STD', 'MAN-101', 'FingerPrint', 'PENDING', '#3', 'CBP-1', ?),
                ('TEST_JOB_BENCH', 'DRUM-004', 'PROF_STD', 'MAN-101', 'FingerPrint', 'PENDING', '#4', 'CBP-1', ?)
            ''', (today_iso, today_iso, today_iso, today_iso))
            conn.commit()

    def tearDown(self):
        with closing(get_db_connection()) as conn:
            conn.execute("DELETE FROM drum_lab_queue WHERE job_id = 'TEST_JOB_BENCH'")
            conn.execute("DELETE FROM voc_analyzer_logs WHERE profile_number IN ('PROF_CP1', 'PROF_VOC', 'PROF_STD')")
            conn.commit()

    def test_01_chemist_dashboard_shows_pending_drum_counter(self):
        res = self.client.get('/chemist')
        self.assertEqual(res.status_code, 200)
        self.assertIn(b'Drum Lab Queue', res.data)

    def test_02_chemist_drums_queue_displays_progress(self):
        res = self.client.get('/chemist/drums', follow_redirects=True)
        self.assertEqual(res.status_code, 200)
        self.assertIn(b'TEST_JOB_BENCH', res.data)
        self.assertIn(b'0/4', res.data)

    def test_03_knuckle_tapper_hood_mode_and_table_overview_render(self):
        res = self.client.get('/chemist/drums/bulk/TEST_JOB_BENCH')
        self.assertEqual(res.status_code, 200)
        html = res.data.decode('utf-8')
        
        # Verify Hood Mode (Knuckle Tapper) elements
        self.assertIn('Jar-by-Jar Hood Mode', html)
        self.assertIn('Table Overview (3 Tiers)', html)
        self.assertIn('SAVE &amp; NEXT JAR', html)
        self.assertIn('PASS (&gt;140&deg;F)', html)
        self.assertIn('FAIL (&lt;140&deg;F)', html)
        self.assertIn('pH Reading (Decimal Pad)', html)
        self.assertIn('Compliance pass: &lt; 500 ppm', html)
        self.assertIn('passAllRemainingFingerprints', html)
        
        # Verify 3 tiered headers in Table Overview
        self.assertIn('1. NEW PROFILE (VOC GC) &amp; RECERTIFICATION (VOC ANALYZER)', html)
        self.assertIn('2. COMPLIANCE FINGERPRINT with VOC ANALYZER (1-in-10 Rule)', html)
        self.assertIn('3. STANDARD FINGERPRINT ONLY', html)
        
        # Verify Sample # and Drum IDs in DRUMS_DATA JSON & Table
        self.assertIn('#1', html)
        self.assertIn('DRUM-001', html)
        self.assertIn('DRUM-002', html)
        self.assertIn('DRUM-003', html)
        self.assertIn('DRUM-004', html)

    def test_04_api_save_single_drum_and_batch_profile_sync(self):
        with closing(get_db_connection()) as conn:
            r1 = conn.execute("SELECT id FROM drum_lab_queue WHERE drum_id = 'DRUM-001'").fetchone()
            r2 = conn.execute("SELECT id FROM drum_lab_queue WHERE drum_id = 'DRUM-002'").fetchone()
            r3 = conn.execute("SELECT id FROM drum_lab_queue WHERE drum_id = 'DRUM-003'").fetchone()
            r4 = conn.execute("SELECT id FROM drum_lab_queue WHERE drum_id = 'DRUM-004'").fetchone()

        # 1. Save Liquid VOC Jar (#2 - CNOS) with pH 7.0, Flash PASS (>140), VOC Analyzer 12.5 ppm
        res_liq = self.client.post('/api/chemist/save_single_drum', json={
            'job_id': 'TEST_JOB_BENCH',
            'drum_db_id': r2['id'],
            'ph_result': '7.0',
            'flashpoint': '>140 (PASS)',
            'voc_result': '12.5',
            'voc_mode': 'ANALYZER',
            'status': 'COMPLETED',
            'notes': 'Liquid VOC Pass'
        })
        self.assertEqual(res_liq.status_code, 200)
        data_liq = res_liq.get_json()
        self.assertTrue(data_liq['success'])

        # 2. Batch Save Solid Standard Fingerprint Profile (DRUM-003 & DRUM-004) with pH='N/A' and Flash='N/A - Solid'
        res_batch = self.client.post('/api/chemist/save_single_drum', json={
            'job_id': 'TEST_JOB_BENCH',
            'drum_db_ids': [r3['id'], r4['id']],
            'ph_result': 'N/A',
            'flashpoint': 'N/A - Solid',
            'voc_result': '',
            'status': 'COMPLETED',
            'notes': '[Solid Debris] Match'
        })
        self.assertEqual(res_batch.status_code, 200)
        data_batch = res_batch.get_json()
        self.assertTrue(data_batch['success'])
        self.assertEqual(len(data_batch['saved_ids']), 2)

        with closing(get_db_connection()) as conn:
            d2 = conn.execute("SELECT * FROM drum_lab_queue WHERE id = ?", (r2['id'],)).fetchone()
            d3 = conn.execute("SELECT * FROM drum_lab_queue WHERE id = ?", (r3['id'],)).fetchone()
            d4 = conn.execute("SELECT * FROM drum_lab_queue WHERE id = ?", (r4['id'],)).fetchone()
            voc_log = conn.execute("SELECT * FROM voc_analyzer_logs WHERE profile_number = 'PROF_VOC'").fetchone()

            self.assertEqual(d2['ph_result'], 7.0)
            self.assertEqual(d2['flashpoint'], '>140 (PASS)')
            self.assertEqual(d2['voc_result'], 12.5)
            self.assertEqual(d2['status'], 'COMPLETED')
            self.assertIsNotNone(voc_log)
            self.assertEqual(voc_log['voc_analyzer_value'], 12.5)

            self.assertIsNone(d3['ph_result'])
            self.assertEqual(d3['flashpoint'], 'N/A - Solid')
            self.assertEqual(d3['status'], 'COMPLETED')
            self.assertEqual(d4['status'], 'COMPLETED')

    def test_05_bulk_table_submit_persists_and_redirects_to_chemist_drums(self):
        with closing(get_db_connection()) as conn:
            row1 = conn.execute("SELECT id FROM drum_lab_queue WHERE drum_id = 'DRUM-001'").fetchone()
            row2 = conn.execute("SELECT id FROM drum_lab_queue WHERE drum_id = 'DRUM-003'").fetchone()

        post_data = {
            'job_id': 'TEST_JOB_BENCH',
            'drum_db_id': [str(row1['id']), str(row2['id'])],
            f'ph_{row1["id"]}': '7.4',
            f'voc_{row1["id"]}': '2.1',
            f'flashpoint_{row1["id"]}': '>140 (PASS)',
            f'notes_{row1["id"]}': 'CP1 pass',
            f'status_{row1["id"]}': 'COMPLETED',
            
            f'ph_{row2["id"]}': '6.8',
            f'flashpoint_{row2["id"]}': 'N/A - Solid',
            f'notes_{row2["id"]}': 'Fingerprint routine'
        }
        
        res = self.client.post('/chemist/drums/bulk/submit', data=post_data, follow_redirects=False)
        self.assertEqual(res.status_code, 302)
        self.assertIn('/chemist/drums', res.headers['Location'])
        
        with closing(get_db_connection()) as conn:
            d1 = conn.execute("SELECT * FROM drum_lab_queue WHERE id = ?", (row1['id'],)).fetchone()
            d2 = conn.execute("SELECT * FROM drum_lab_queue WHERE id = ?", (row2['id'],)).fetchone()
            
            self.assertEqual(d1['ph_result'], 7.4)
            self.assertEqual(d1['voc_result'], 2.1)
            self.assertEqual(d1['flashpoint'], '>140 (PASS)')
            self.assertEqual(d1['notes'], 'CP1 pass')
            self.assertEqual(d1['status'], 'COMPLETED')
            
            self.assertEqual(d2['ph_result'], 6.8)
            self.assertEqual(d2['flashpoint'], 'N/A - Solid')
            self.assertEqual(d2['status'], 'COMPLETED')

    def test_06_voc_analyzer_threshold_500_ppm_pass(self):
        with closing(get_db_connection()) as conn:
            r2 = conn.execute("SELECT id FROM drum_lab_queue WHERE drum_id = 'DRUM-002'").fetchone()

        # VOC Analyzer <= 500 ppm is Pass
        res_pass = self.client.post('/api/chemist/save_single_drum', json={
            'job_id': 'TEST_JOB_BENCH',
            'drum_db_id': r2['id'],
            'ph_result': '8.2',
            'flashpoint': '>140 (PASS)',
            'voc_result': '490',
            'voc_mode': 'ANALYZER',
            'status': 'COMPLETED',
            'notes': 'VOC Pass Compliance'
        })
        self.assertEqual(res_pass.status_code, 200)

        with closing(get_db_connection()) as conn:
            d2 = conn.execute("SELECT voc_result, status FROM drum_lab_queue WHERE id = ?", (r2['id'],)).fetchone()
            self.assertEqual(d2['voc_result'], 490.0)
            self.assertEqual(d2['status'], 'COMPLETED')
            vlog = conn.execute("SELECT voc_analyzer_value FROM voc_analyzer_logs WHERE profile_number = 'PROF_VOC'").fetchone()
            self.assertEqual(vlog['voc_analyzer_value'], 490.0)

    def test_07_parameter_workflow_inter_jar_caching_and_all_sample_ph(self):
        with closing(get_db_connection()) as conn:
            r1 = conn.execute("SELECT id FROM drum_lab_queue WHERE drum_id = 'DRUM-001'").fetchone()
            r2 = conn.execute("SELECT id FROM drum_lab_queue WHERE drum_id = 'DRUM-002'").fetchone()
            r3 = conn.execute("SELECT id FROM drum_lab_queue WHERE drum_id = 'DRUM-003'").fetchone()

        # Step 1: Chemist does Flashpoint pass first across jars (pH not yet entered)
        # Background auto-save persists partial progress with status 'PENDING SAMPLING'
        res_fp1 = self.client.post('/api/chemist/save_single_drum', json={
            'job_id': 'TEST_JOB_BENCH',
            'drum_db_id': r1['id'],
            'ph_result': None,
            'flashpoint': '>140 (PASS)',
            'status': 'PENDING SAMPLING',
            'notes': ''
        })
        self.assertEqual(res_fp1.status_code, 200)

        res_fp2 = self.client.post('/api/chemist/save_single_drum', json={
            'job_id': 'TEST_JOB_BENCH',
            'drum_db_id': r2['id'],
            'ph_result': None,
            'flashpoint': '>140 (PASS)',
            'status': 'PENDING SAMPLING',
            'notes': ''
        })
        self.assertEqual(res_fp2.status_code, 200)

        # Verify flashpoints are cached in DB while keeping PENDING status
        with closing(get_db_connection()) as conn:
            d1_fp = conn.execute("SELECT flashpoint, ph_result, status FROM drum_lab_queue WHERE id = ?", (r1['id'],)).fetchone()
            d2_fp = conn.execute("SELECT flashpoint, ph_result, status FROM drum_lab_queue WHERE id = ?", (r2['id'],)).fetchone()
            self.assertEqual(d1_fp['flashpoint'], '>140 (PASS)')
            self.assertIsNone(d1_fp['ph_result'])
            self.assertEqual(d1_fp['status'], 'PENDING SAMPLING')
            self.assertEqual(d2_fp['flashpoint'], '>140 (PASS)')
            self.assertIsNone(d2_fp['ph_result'])
            self.assertEqual(d2_fp['status'], 'PENDING SAMPLING')

        # Step 2: Chemist does pH pass next across jars (including SOLID sample r3)
        # All samples regardless of state receive an actual measured pH via numpad
        res_ph1 = self.client.post('/api/chemist/save_single_drum', json={
            'job_id': 'TEST_JOB_BENCH',
            'drum_db_id': r1['id'],
            'ph_result': '7.8',
            'flashpoint': '>140 (PASS)',
            'voc_result': '0.5',
            'voc_mode': 'GC',
            'status': 'COMPLETED',
            'notes': 'Jar 1 Done'
        })
        self.assertEqual(res_ph1.status_code, 200)

        res_ph3_solid = self.client.post('/api/chemist/save_single_drum', json={
            'job_id': 'TEST_JOB_BENCH',
            'drum_db_id': r3['id'],
            'ph_result': '9.1',
            'flashpoint': 'N/A - Solid',
            'status': 'COMPLETED',
            'notes': 'Solid Sample Measured pH'
        })
        self.assertEqual(res_ph3_solid.status_code, 200)

        with closing(get_db_connection()) as conn:
            d1_fin = conn.execute("SELECT flashpoint, ph_result, status FROM drum_lab_queue WHERE id = ?", (r1['id'],)).fetchone()
            d3_fin = conn.execute("SELECT flashpoint, ph_result, status FROM drum_lab_queue WHERE id = ?", (r3['id'],)).fetchone()
            self.assertEqual(d1_fin['ph_result'], 7.8)
            self.assertEqual(d1_fin['flashpoint'], '>140 (PASS)')
            self.assertEqual(d1_fin['status'], 'COMPLETED')
            # Solid sample now has real measured pH from large numpad
            self.assertEqual(d3_fin['ph_result'], 9.1)
            self.assertEqual(d3_fin['flashpoint'], 'N/A - Solid')
            self.assertEqual(d3_fin['status'], 'COMPLETED')

    def test_08_monolith_no_sample_possible_defaults_to_visual(self):
        # 1. Verify Monolith UI controls are rendered in bulk chemist bench template
        res = self.client.get('/chemist/drums/bulk/TEST_JOB_BENCH')
        self.assertEqual(res.status_code, 200)
        html = res.data.decode('utf-8')
        self.assertIn('btn-toggle-monolith', html)
        self.assertIn('Monolith / No Sample', html)
        self.assertIn('MONOLITH — NO SAMPLE POSSIBLE', html)
        self.assertIn('btn-table-monolith', html)

        # 2. Save a drum as Monolith (No Sample Possible -> Defaults to Visual)
        with closing(get_db_connection()) as conn:
            r4 = conn.execute("SELECT id FROM drum_lab_queue WHERE drum_id = 'DRUM-004'").fetchone()

        res_save = self.client.post('/api/chemist/save_single_drum', json={
            'job_id': 'TEST_JOB_BENCH',
            'drum_db_id': r4['id'],
            'is_monolith': True,
            'ph_result': 'Visual',
            'flashpoint': 'N/A - Monolith',
            'voc_result': None,
            'status': 'COMPLETED',
            'notes': 'Solid concrete core - no jar sample possible'
        })
        self.assertEqual(res_save.status_code, 200)
        data = res_save.get_json()
        self.assertTrue(data['success'])

        # 3. Verify in database: ph_result is None (visual verification), flashpoint is 'N/A - Monolith', notes tagged, status COMPLETED
        with closing(get_db_connection()) as conn:
            d4 = conn.execute("SELECT * FROM drum_lab_queue WHERE id = ?", (r4['id'],)).fetchone()
            self.assertIsNone(d4['ph_result'])
            self.assertEqual(d4['flashpoint'], 'N/A - Monolith')
            self.assertEqual(d4['status'], 'COMPLETED')
            self.assertIn('MONOLITH', d4['notes'])

        # 4. Verify bulk page loads this drum as Monolith / Visual
        res_reload = self.client.get('/chemist/drums/bulk/TEST_JOB_BENCH')
        self.assertEqual(res_reload.status_code, 200)
        html_reload = res_reload.data.decode('utf-8')
        self.assertIn('DRUM-004', html_reload)

    def test_09_gc_mode_routes_to_gc_voc_value_preserving_analyzer(self):
        with closing(get_db_connection()) as conn:
            r2 = conn.execute("SELECT id FROM drum_lab_queue WHERE drum_id = 'DRUM-002'").fetchone()

        # First log an Analyzer reading on DRUM-002
        res_an = self.client.post('/api/chemist/save_single_drum', json={
            'job_id': 'TEST_JOB_BENCH',
            'drum_db_id': r2['id'],
            'ph_result': '8.2',
            'flashpoint': '>140 (PASS)',
            'voc_result': '490',
            'voc_mode': 'ANALYZER',
            'status': 'COMPLETED',
            'notes': 'Analyzer screen'
        })
        self.assertEqual(res_an.status_code, 200)

        # Follow up with confirmatory GC result on DRUM-002 — must preserve voc_analyzer_value
        res_gc = self.client.post('/api/chemist/save_single_drum', json={
            'job_id': 'TEST_JOB_BENCH',
            'drum_db_id': r2['id'],
            'ph_result': '8.2',
            'flashpoint': '>140 (PASS)',
            'voc_result': '38.5',
            'voc_mode': 'GC',
            'cp1_number': 'CP1-GC99',
            'status': 'COMPLETED',
            'notes': 'GC confirmation'
        })
        self.assertEqual(res_gc.status_code, 200)

        with closing(get_db_connection()) as conn:
            q_row = conn.execute("SELECT voc_mode, voc_result FROM drum_lab_queue WHERE id = ?", (r2['id'],)).fetchone()
            self.assertEqual(q_row['voc_mode'], 'GC')
            self.assertEqual(q_row['voc_result'], 38.5)
            vlog = conn.execute(
                "SELECT voc_analyzer_value, gc_voc_value, cp1_number FROM voc_analyzer_logs WHERE profile_number = 'PROF_VOC' ORDER BY id DESC LIMIT 1"
            ).fetchone()
            self.assertEqual(vlog['voc_analyzer_value'], 490.0)
            self.assertEqual(vlog['gc_voc_value'], 38.5)
            self.assertEqual(vlog['cp1_number'], 'CP1-GC99')

if __name__ == '__main__':
    unittest.main()
