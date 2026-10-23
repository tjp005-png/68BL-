import os
import sys
import unittest
import json
import sqlite3
import io
import openpyxl

# Add repo to sys.path
sys.path.insert(0, os.path.abspath(os.path.dirname(__file__)))

from app import app, get_db_connection, upgrade_db

class TestCP1StampAndReport(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app.config['TESTING'] = True
        cls.client = app.test_client()

        # Run upgrade_db to ensure schema exists
        upgrade_db()

        # Seed test profile, drum queue, and waste acceptance log
        cls.test_prof = "TEST-CP1-PROF-99"
        cls.test_drum = "DRUM-CP1-001"
        cls.test_job = "JOB-CP1-TEST"
        cls.test_manifest = "MAN-CP1-999"

        with get_db_connection() as conn:
            # Clean up old test artifacts if any
            conn.execute("DELETE FROM cp1_lab_stamps WHERE profile_number = ?", (cls.test_prof,))
            conn.execute("DELETE FROM profiles WHERE profile_number = ?", (cls.test_prof,))
            conn.execute("DELETE FROM drum_lab_queue WHERE job_id = ?", (cls.test_job,))
            conn.execute("DELETE FROM waste_acceptance_log WHERE profile_number = ?", (cls.test_prof,))

            # Insert test profile
            conn.execute('''
                INSERT INTO profiles (profile_number, generator, waste_description, win_code, ph_range, physical_appearance, color)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            ''', (cls.test_prof, "Acme Chemical Corp", "Heavy Oil & Soil Mix", "LFBG", "6 - 8", "Coarse Soil", "Dark Gray"))

            # Insert test drum in queue
            cur = conn.execute('''
                INSERT INTO drum_lab_queue (job_id, drum_id, profile, manifest, tests_required, status, sample_num, waste_code)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ''', (cls.test_job, cls.test_drum, cls.test_prof, cls.test_manifest, "CP1 NEW PROFILE", "PENDING", "#1", "LFBG"))
            cls.drum_db_id = cur.lastrowid

            # Insert waste acceptance entry
            conn.execute('''
                INSERT INTO waste_acceptance_log (profile_number, status, assigned_to)
                VALUES (?, ?, ?)
            ''', (cls.test_prof, "PENDING", "Chemist") )

            conn.commit()

    def test_01_schema_exists(self):
        with get_db_connection() as conn:
            cols = [r[1] for r in conn.execute("PRAGMA table_info(cp1_lab_stamps)").fetchall()]
            self.assertIn('profile_number', cols)
            self.assertIn('lab_no', cols)
            self.assertIn('drum_id', cols)
            self.assertIn('texture', cols)
            self.assertIn('spec_gravity', cols)
            self.assertIn('reviewed_by', cols)

    def test_02_api_save_cp1_stamp_and_sync(self):
        payload = {
            'drum_db_id': self.drum_db_id,
            'profile_number': self.test_prof,
            'drum_id': self.test_drum,
            'job_id': self.test_job,
            'manifest_number': self.test_manifest,
            'lab_no': '134016',
            'texture': 'Coarse Soil',
            'color': 'Dark Gray',
            'ph_value': '7.01',
            'ph_dilution': '1:10',
            'ph_temp_c': '20.0',
            'spec_gravity': '0.184',
            'total_sulfides_ppm': '-',
            'reactive_sulfides_ppm': '-',
            'voc_ppm': '',  # Left blank per chemist instructions
            'voc_by': '',  # No default initials per chemist instructions
            'reviewed_by': '',  # No default initials per chemist instructions
            'reviewed_date': '10-23-26',
            'weight_lbs': '255'
        }
        res = self.client.post('/api/chemist/save_cp1_stamp',
                               data=json.dumps(payload),
                               content_type='application/json')
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertTrue(data['success'])
        self.assertIn('stamp_id', data)
        self.assertIn('report_url', data)
        self.assertEqual(data['stamp']['reviewed_by'], '')
        self.assertEqual(data['stamp']['voc_by'], '')
        self.assertEqual(data['stamp']['voc_ppm'], '')
        TestCP1StampAndReport.stamp_id = data['stamp_id']

        # Verify auto-sync to profiles and waste_acceptance_log
        with get_db_connection() as conn:
            p = conn.execute("SELECT lab_number FROM profiles WHERE profile_number = ?", (self.test_prof,)).fetchone()
            self.assertEqual(p['lab_number'], '134016')

            wa = conn.execute("SELECT cp1_lab_number FROM waste_acceptance_log WHERE profile_number = ?", (self.test_prof,)).fetchone()
            self.assertEqual(wa['cp1_lab_number'], '134016')

            # Verify queue note has CP1 tag
            q = conn.execute("SELECT notes FROM drum_lab_queue WHERE id = ?", (self.drum_db_id,)).fetchone()
            self.assertIn('CP1: 134016', q['notes'])

    def test_03_cp1_report_view_html(self):
        res = self.client.get(f'/chemist/cp1_report/{self.stamp_id}')
        self.assertEqual(res.status_code, 200)
        html = res.data.decode('utf-8')
        self.assertIn('Waste Receiving Report &amp; CP-1 Analytical Record', html)
        self.assertIn(self.test_prof, html)
        self.assertIn('134016', html)
        self.assertIn('0.184', html)
        self.assertIn('id="f-reviewed_by"', html)

    def test_04_profile_cp1_report_route(self):
        res = self.client.get(f'/profile/{self.test_prof}/cp1_report')
        self.assertEqual(res.status_code, 200)
        html = res.data.decode('utf-8')
        self.assertIn(self.test_prof, html)
        self.assertIn('134016', html)

    def test_05_update_report_fields_api(self):
        update_payload = {
            'spec_gravity': '0.195',
            'texture': 'Fine Gravel',
            'sampled_by': 'J. Smith',
            'relinquished_by': 'A. Davis'
        }
        res = self.client.post(f'/api/chemist/cp1_report/{self.stamp_id}/update',
                               data=json.dumps(update_payload),
                               content_type='application/json')
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertTrue(data['success'])
        self.assertEqual(data['stamp']['spec_gravity'], '0.195')
        self.assertEqual(data['stamp']['texture'], 'Fine Gravel')
        self.assertEqual(data['stamp']['sampled_by'], 'J. Smith')

    def test_06_excel_export_download(self):
        res = self.client.get(f'/chemist/cp1_report/{self.stamp_id}/excel')
        self.assertEqual(res.status_code, 200)
        self.assertIn('spreadsheetml', res.content_type)
        wb = openpyxl.load_workbook(io.BytesIO(res.data))
        self.assertIn("CP-1 Receiving Report", wb.sheetnames)
        ws = wb["CP-1 Receiving Report"]
        self.assertIn(self.test_prof, ws['A1'].value)

    def test_07_single_drum_bench_save_with_cp1_stamp(self):
        bench_payload = {
            'job_id': self.test_job,
            'drum_db_ids': [self.drum_db_id],
            'ph_result': 7.15,
            'flashpoint': 'N/A - Solid',
            'voc_result': 0,
            'voc_mode': 'GC',
            'cp1_number': '134016',
            'cp1_stamp': {
                'id': self.stamp_id,
                'lab_no': '134016',
                'drum_id': self.test_drum,
                'spec_gravity': '0.201',
                'texture': 'Refined Powder'
            },
            'status': 'COMPLETED'
        }
        res = self.client.post('/api/chemist/save_single_drum',
                               data=json.dumps(bench_payload),
                               content_type='application/json')
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertTrue(data['success'])
        self.assertEqual(data['cp1_stamp_id'], self.stamp_id)

        # Check DB reflects updated spec gravity and texture
        with get_db_connection() as conn:
            stamp = conn.execute("SELECT * FROM cp1_lab_stamps WHERE id = ?", (self.stamp_id,)).fetchone()
            self.assertEqual(stamp['spec_gravity'], '0.201')
            self.assertEqual(stamp['texture'], 'Refined Powder')

    def test_08_profile_audit_integration(self):
        # Test HTML export
        res_html = self.client.get(f'/api/profile/{self.test_prof}/audit_export?format=html')
        self.assertEqual(res_html.status_code, 200)
        html = res_html.data.decode('utf-8')
        self.assertIn('5. CP-1 NEW PROFILE ANALYTICAL LAB STAMP', html)
        self.assertIn('134016', html)
        self.assertIn(f'/chemist/cp1_report/{self.stamp_id}', html)

        # Test Excel export
        res_xlsx = self.client.get(f'/api/profile/{self.test_prof}/audit_export?format=excel')
        self.assertEqual(res_xlsx.status_code, 200)
        self.assertIn('spreadsheetml', res_xlsx.content_type)
        wb = openpyxl.load_workbook(io.BytesIO(res_xlsx.data))
        self.assertIn("Profile Audit Summary", wb.sheetnames)
        ws = wb["Profile Audit Summary"]
        # Search for CP-1 stamp section in sheet
        found_cp1_header = False
        for row in ws.iter_rows(values_only=True):
            if any('CP-1 NEW PROFILE ANALYTICAL LAB STAMP' in str(v) for v in row if v):
                found_cp1_header = True
                break
        self.assertTrue(found_cp1_header)

    def test_09_waste_acceptance_checklist_integration(self):
        res = self.client.get(f'/waste_acceptance/checklist/{self.test_job}')
        self.assertEqual(res.status_code, 200)
        html = res.data.decode('utf-8')
        self.assertIn(f'/chemist/cp1_report/{self.stamp_id}', html)
        self.assertIn('💮 CP-1 Stamp #134016', html)

    def test_10_voc_defaults_blank_and_preset_buttons_removed(self):
        res = self.client.get(f'/chemist/drums/bulk/{self.test_job}')
        self.assertEqual(res.status_code, 200)
        html = res.data.decode('utf-8')

        # 1. Quick VOC Preset buttons are completely removed from UI
        self.assertNotIn('Quick VOC Presets', html)
        self.assertNotIn("selectStampChip('voc_ppm'", html)

        # 2. Bench VOC display defaults to blank (rendered as --)
        self.assertIn('id="hood-voc-val" style="min-width: 80px; text-align: right;">--', html)

        # 3. Reviewed by and By inputs default to blank (no initials)
        self.assertIn('id="stamp-reviewed-by" value="" placeholder="(blank)"', html)
        self.assertIn('id="stamp-voc-by" value="" placeholder="(blank)"', html)
        self.assertNotIn("selectStampChip('reviewed_by'", html)

        # 4. Stamp VOC input defaults to blank
        self.assertIn('id="stamp-voc-ppm" value="" placeholder="(blank)"', html)

if __name__ == '__main__':
    unittest.main()
