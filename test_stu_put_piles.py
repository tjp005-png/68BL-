import unittest
import os
import io
import json
import sqlite3
import tempfile
from datetime import date
from pypdf import PdfReader
from reportlab.pdfgen import canvas


class TestStuPutPiles(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp_dir = tempfile.TemporaryDirectory()
        cls.db_path = os.path.join(cls.tmp_dir.name, 'unit_test_put_piles.db')
        cls.prev_env_db = os.environ.get('DB_PATH')
        os.environ['TESTING'] = 'True'
        os.environ['DB_PATH'] = cls.db_path

        import shared_state
        cls.prev_shared_db = shared_state.DB_PATH
        shared_state.DB_PATH = cls.db_path

        import app as app_mod
        cls.app_mod = app_mod
        cls.flask_app = app_mod.app
        cls.flask_app.config['TESTING'] = True
        cls.flask_app.config['WTF_CSRF_ENABLED'] = False
        cls.client = cls.flask_app.test_client()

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
        with self.flask_app.app_context():
            self.app_mod.upgrade_db()
        with get_db_connection() as conn:
            for tbl in (
                'stu_put_pile_lab_samples',
                'stu_put_pile_map_snapshots',
                'stu_put_piles',
                'put_pile_retreats',
                'vpi_disposal_log',
                'drum_inventory',
                'truck_logs',
                'profiles',
            ):
                conn.execute(f"DELETE FROM {tbl}")
            conn.commit()

    def tearDown(self):
        from database import get_db_connection
        try:
            with get_db_connection() as conn:
                rows = conn.execute("SELECT pdf_stored_path FROM stu_put_pile_lab_samples WHERE pdf_stored_path IS NOT NULL AND pdf_stored_path != ''").fetchall()
                for r in rows:
                    p = r['pdf_stored_path']
                    if p and os.path.exists(p):
                        try:
                            os.remove(p)
                        except Exception:
                            pass
        except Exception:
            pass

    @staticmethod
    def _build_digital_lab_pdf_bytes(sdg='WCL2026-1386', client_id='261014-001 1-6', lab_id='WCL262310', cd_val='0.106'):
        buf = io.BytesIO()
        c = canvas.Canvas(buf)
        c.setFont('Helvetica', 10)
        c.drawString(50, 760, 'Clean Harbors Analytical Services')
        c.drawString(50, 740, f'SDG: {sdg}')
        c.drawString(50, 725, f'Lab ID: {lab_id}')
        c.drawString(50, 710, f'Client ID: {client_id}')
        c.drawString(50, 680, 'pH 1 12.1 1.00 13.0 N/A <2.0 | >12.5')
        c.drawString(50, 660, 'Arsenic (As) 7440-38-2 10 ND 0.100 0.00520 mg/L TCLP 5 mg/L')
        c.drawString(50, 645, f'Cadmium (Cd) 7440-43-9 10 {cd_val} 0.100 0.00640 mg/L TCLP 1 mg/L')
        c.drawString(50, 630, 'Chromium (Cr) 7440-47-3 10 0.153 0.100 0.00590 mg/L TCLP 5 mg/L')
        c.drawString(50, 615, 'Nickel (Ni) 7440-02-0 10 4.87 0.100 0.00590 mg/L TCLP')
        c.showPage()
        c.save()
        buf.seek(0)
        return buf.getvalue()

    def test_place_pile_manifest_search_and_vpi_tray(self):
        """Test placing Put Piles on Unit 34 slots, searching manifests, and assigning unplaced VPI Put Piles."""
        from database import get_db_connection
        with get_db_connection() as conn:
            conn.execute('''
                INSERT INTO profiles (profile_number, generator, federal_waste_code, state_waste_code, voc_percentage)
                VALUES ('PROF-CHEM', 'PHIBROTECH', 'D007, D008', '352', 10.0)
            ''')
            conn.execute('''
                INSERT INTO truck_logs (manifest_number, profile_number, load_number, date_received, gross_weight, net_weight)
                VALUES ('CH2749491', 'PROF-CHEM', '101', '2026-11-16', 42000, 38000)
            ''')
            conn.execute('''
                INSERT INTO drum_inventory (track_no, inb_prof, process_type, weight, ph, age, import_date, status, location)
                VALUES ('A00X8AWC', 'PROF-CHEM', 'put pile', 33981.0, 7.0, 5, '2026-11-16', 'FINAL CODED', 'Cell 34 Open')
            ''')
            conn.commit()

        # 1. Manifest search endpoint finds CH2749491 with waste codes & generator
        s_resp = self.client.get('/api/stu/put_piles/search_manifests?q=CH274')
        self.assertEqual(s_resp.status_code, 200)
        s_results = s_resp.get_json()['results']
        self.assertEqual(len(s_results), 1)
        self.assertEqual(s_results[0]['manifest_number'], 'CH2749491')
        self.assertEqual(s_results[0]['generator'], 'PHIBROTECH')
        self.assertIn('D007', s_results[0]['waste_codes'])

        # 2. Place a pile manually in slot G-1-1 (4-G-15)
        res_save = self.client.post('/api/stu/put_piles/save', json={
            'slot_code': 'G-1-1',
            'batch_number': '261116-001',
            'pile_seq': 1,
            'skip_range': '1-6',
            'operator_initials': 'SA',
            'track_no': 'A00XF70L',
            'weight_tons': 5.47,
            'source_type': 'T_DRUMS',
            'manifests': [s_results[0], {'manifest_number': 'T DRUMS'}],
        })
        self.assertEqual(res_save.status_code, 200)
        pile1 = res_save.get_json()['pile']
        self.assertEqual(pile1['batch_label'], '261116-001 1-6')
        self.assertEqual(pile1['grid_location'], '4-G-15')
        self.assertEqual(pile1['status'], 'PENDING_LAB')
        self.assertIn('CH2749491', pile1['manifests_display'])

        # 3. Attempting to overwrite occupied slot G-1-1 cleanly returns 409 Conflict
        res_dup = self.client.post('/api/stu/put_piles/save', json={
            'slot_code': 'G-1-1',
            'batch_number': '261116-999',
        })
        self.assertEqual(res_dup.status_code, 409)

        # 4. Verify STU Hub Put Pile tab renders map, G-1-1 batch, and unplaced VPI track A00X8AWC
        hub_res = self.client.get('/stu/hub?view=put_piles')
        self.assertEqual(hub_res.status_code, 200)
        html = hub_res.get_data(as_text=True)
        self.assertIn('STU FORM UNIT 34', html)
        self.assertIn('261116-001', html)
        self.assertIn('A00X8AWC', html)

        # 5. Assign A00X8AWC from Unplaced VPI tray onto slot E-1-4 (5-E-15)
        res_assign = self.client.post('/api/stu/put_piles/assign_vpi', json={
            'track_no': 'A00X8AWC',
            'slot_code': 'E-1-4',
            'batch_number': '261116-002',
            'skip_range': '1-7',
            'operator_initials': 'CN',
        })
        self.assertEqual(res_assign.status_code, 200)
        assigned = res_assign.get_json()['pile']
        self.assertEqual(assigned['track_no'], 'A00X8AWC')
        self.assertEqual(assigned['grid_location'], '5-E-15')
        self.assertAlmostEqual(assigned['weight_tons'], 16.99, places=2)

        # Verify A00X8AWC no longer shows in unplaced_vpi_piles
        st_json = self.client.get('/api/stu/put_piles/state').get_json()
        self.assertEqual(st_json['kpis']['unplaced_vpi_count'], 0)
        self.assertEqual(st_json['kpis']['active_count'], 2)

    def test_lab_pass_fail_retreat_and_pdf_parser(self):
        """Test COC & TCLP evaluation (Pass -> Yellow, Fail -> Blue RT + put_pile_retreats), retreat modes, and PDF parsing."""
        from database import get_db_connection
        with get_db_connection() as conn:
            conn.execute('''
                INSERT INTO drum_inventory (track_no, inb_prof, process_type, weight, ph, age, import_date, status)
                VALUES ('A00RT001', 'PROF-RT', 'PUT PILE', 40000.0, 7.0, 2, '2026-11-16', 'FINAL CODED')
            ''')
            conn.commit()

        pile = self.client.post('/api/stu/put_piles/save', json={
            'slot_code': 'F-2-2',
            'batch_number': '261117-001',
            'skip_range': '1-5',
            'operator_initials': 'SA',
            'track_no': 'A00RT001',
            'weight_tons': 20.0,
        }).get_json()['pile']
        pid = pile['id']

        # 1. Test digital PDF parser on a synthetic WCL lab report
        pdf_bytes = self._build_digital_lab_pdf_bytes(sdg='WCL2026-1444', client_id='261117-001 1-5', lab_id='WCL262310', cd_val='0.106')
        parse_res = self.client.post('/api/stu/put_piles/parse_lab_pdf', data={
            'lab_pdf': (io.BytesIO(pdf_bytes), 'wcl_report.pdf'),
        }, content_type='multipart/form-data')
        self.assertEqual(parse_res.status_code, 200)
        parsed = parse_res.get_json()
        self.assertFalse(parsed['is_scanned'])
        self.assertEqual(parsed['sdg_number'], 'WCL2026-1444')
        self.assertEqual(len(parsed['extracted_samples']), 1)
        self.assertEqual(parsed['extracted_samples'][0]['overall_result'], 'PASS')

        # 2. Submit FAILING TCLP result (Cd=1.43 > 1.0, Ni=15.0 > 11.0) -> Flips to RETREAT (Blue RT)
        fail_res = self.client.post('/api/stu/put_piles/lab_sample', data={
            'pile_id': str(pid),
            'sample_date': '2026-11-16',
            'sampled_by': 'SA',
            'lab_name': 'Pace Analytical',
            'sdg_number': '2613978',
            'lab_sample_id': '2613978-01',
            'tclp_ph': '4.92',
            'overall_result': 'AUTO',
            'reviewer_1': 'DH',
            'reviewer_2': 'JP',
            'analytes_json': json.dumps([
                {'symbol': 'Cd', 'result': '1.43'},
                {'symbol': 'Ni', 'result': '15.0'},
            ]),
            'lab_pdf': (io.BytesIO(pdf_bytes), 'fail_report.pdf'),
        }, content_type='multipart/form-data')
        self.assertEqual(fail_res.status_code, 200)
        fj = fail_res.get_json()
        self.assertEqual(fj['overall_result'], 'FAIL')
        self.assertEqual(fj['pile']['status'], 'RETREAT')
        self.assertEqual(fj['pile']['retreat_count'], 1)
        self.assertIn('Cd', fj['pile']['failed_constituents'])
        self.assertIn('Ni', fj['pile']['failed_constituents'])

        # Attached PDF downloadable
        sample_id = fj['sample_id']
        pdf_dl = self.client.get(f'/stu/put_piles/lab_pdf/{sample_id}')
        self.assertEqual(pdf_dl.status_code, 200)
        self.assertEqual(pdf_dl.mimetype, 'application/pdf')
        pdf_dl.close()

        with get_db_connection() as conn:
            d_st = conn.execute("SELECT status FROM drum_inventory WHERE track_no = 'A00RT001'").fetchone()[0]
            self.assertEqual(d_st, 'FAIL')
            ret_row = conn.execute("SELECT * FROM put_pile_retreats WHERE pile_id = ?", (pid,)).fetchone()
            self.assertIsNotNone(ret_row)
            self.assertEqual(ret_row['action_type'], 'LAB_FAIL')

        # 3. Log In-Place Retreatment -> resets to PENDING_LAB while preserving RT-1 cycle
        rt_in = self.client.post('/api/stu/put_piles/retreat_action', json={
            'pile_id': pid,
            'mode': 'IN_PLACE_RESAMPLE',
            'recipe': 'Add 15% Portland Cement',
            'notes': 'Mixed in place & resampled',
        })
        self.assertEqual(rt_in.status_code, 200)
        self.assertEqual(rt_in.get_json()['pile']['status'], 'PENDING_LAB')
        self.assertEqual(rt_in.get_json()['pile']['retreat_count'], 1)

        # 4. Log PASSING resample -> flips Yellow (READY_TO_RELEASE)
        pass_res = self.client.post('/api/stu/put_piles/lab_sample', json={
            'pile_id': pid,
            'sample_date': '2026-11-17',
            'lab_name': 'WCL',
            'sdg_number': 'WCL2026-1500',
            'tclp_ph': 11.4,
            'overall_result': 'AUTO',
            'analytes': [
                {'symbol': 'Cd', 'result': 'ND'},
                {'symbol': 'Cr', 'result': '0.153'},
                {'symbol': 'Ni', 'result': '4.87'},
            ],
        })
        self.assertEqual(pass_res.status_code, 200)
        self.assertEqual(pass_res.get_json()['overall_result'], 'PASS')
        self.assertEqual(pass_res.get_json()['pile']['status'], 'READY_TO_RELEASE')

        # 5. Also verify RELEASE_TO_STU mode frees pad slot cleanly
        pile2 = self.client.post('/api/stu/put_piles/save', json={
            'slot_code': 'E-3-1',
            'batch_number': '261117-002',
            'skip_range': '1-8',
            'weight_tons': 14.0,
        }).get_json()['pile']
        rt_stu = self.client.post('/api/stu/put_piles/retreat_action', json={
            'pile_id': pile2['id'],
            'mode': 'RELEASE_TO_STU',
            'retreat_date': '2026-11-17',
            'recipe': 'Haul back to STU pugmill',
        })
        self.assertEqual(rt_stu.status_code, 200)
        self.assertEqual(rt_stu.get_json()['pile']['status'], 'RELEASED_TO_STU')
        self.assertEqual(rt_stu.get_json()['pile']['is_active_on_pad'], 0)

        # Audit trail page renders all logged retreat actions cleanly
        audit_res = self.client.get('/stu/audit_trail')
        self.assertEqual(audit_res.status_code, 200)
        self.assertIn(b'261117-001 1-5', audit_res.data)
        self.assertIn(b'261117-002 1-8', audit_res.data)

    def test_green_map_release_vpi_deduplication_and_pdf_export(self):
        """Test Green Map Unit 35-7 release, pad clearing, VPI double-count prevention, undo, and 2-page PDF export."""
        from database import get_db_connection
        with get_db_connection() as conn:
            conn.execute('''
                INSERT INTO drum_inventory (track_no, inb_prof, process_type, weight, ph, age, import_date, status)
                VALUES ('A00GM001', 'PROF-GM', 'PUT PILE', 48240.0, 11.2, 4, '2026-11-16', 'FINAL CODED')
            ''')
            conn.commit()

        p1 = self.client.post('/api/stu/put_piles/save', json={
            'slot_code': 'G-1-1',
            'batch_number': '261116-010',
            'pile_seq': 1,
            'skip_range': '1-6',
            'operator_initials': 'SA',
            'track_no': 'A00GM001',
            'weight_tons': 24.12,
        }).get_json()['pile']

        # Attach lab PDF + mark PASS -> Yellow
        pdf_bytes = self._build_digital_lab_pdf_bytes(client_id='261116-010 1-6')
        self.client.post('/api/stu/put_piles/lab_sample', data={
            'pile_id': str(p1['id']),
            'sdg_number': 'WCL2026-1600',
            'tclp_ph': '11.2',
            'overall_result': 'PASS',
            'lab_pdf': (io.BytesIO(pdf_bytes), 'gm_lab.pdf'),
        }, content_type='multipart/form-data')

        # 1. Release Map PDF download (2 pages + optional merged lab PDF = 3 pages)
        rel_pdf = self.client.get('/stu/put_piles/export_pdf?mode=RELEASE_MAP&include_labs=1')
        self.assertEqual(rel_pdf.status_code, 200)
        self.assertEqual(rel_pdf.mimetype, 'application/pdf')
        reader = PdfReader(io.BytesIO(rel_pdf.data))
        rel_pdf.close()
        self.assertGreaterEqual(len(reader.pages), 3)
        p1_txt = reader.pages[0].extract_text()
        p2_txt = reader.pages[1].extract_text()
        self.assertIn('STU FORM UNIT 34', p1_txt)
        self.assertIn('261116-010', p1_txt)
        self.assertIn('A00GM001', p2_txt)

        # 2. Complete Green Map release to Unit 35-7 Grid 52-L-13
        gm_res = self.client.post('/api/stu/put_piles/release_green_map', json={
            'pile_ids': [p1['id']],
            'map_date': '2026-11-17',
            'released_date': '2026-11-17',
            'covered_time': '2:00 PM',
            'final_map_by': 'SA',
            'landfill_grid': '52-L-13',
            'notes': '1 pile move to 35-7',
        })
        self.assertEqual(gm_res.status_code, 200)
        gm_data = gm_res.get_json()
        self.assertEqual(gm_data['released_count'], 1)
        self.assertAlmostEqual(gm_data['total_tonnage_moved'], 24.12, places=2)
        snap_id = gm_data['snapshot_id']

        # Verify pad cleared & vpi_disposal_log credited under GREEN_MAP_<id>
        with get_db_connection() as conn:
            row = conn.execute("SELECT status, is_active_on_pad, landfill_grid FROM stu_put_piles WHERE id = ?", (p1['id'],)).fetchone()
            self.assertEqual(row['status'], 'RELEASED_TO_LANDFILL')
            self.assertEqual(row['is_active_on_pad'], 0)
            self.assertEqual(row['landfill_grid'], '52-L-13')

            disp = conn.execute("SELECT batch_id, processed_date, weight_tons, item_category FROM vpi_disposal_log WHERE track_no = 'A00GM001'").fetchall()
            self.assertEqual(len(disp), 1)
            self.assertEqual(disp[0]['batch_id'], f'GREEN_MAP_{snap_id}')
            self.assertEqual(disp[0]['processed_date'], '2026-11-17')
            self.assertEqual(disp[0]['item_category'], 'PUT_PILE')
            self.assertAlmostEqual(disp[0]['weight_tons'], 24.12, places=2)

        # 3. Upload same-day VPI still listing A00GM001 -> Green Map row stays intact
        csv1 = "Track No,Process Type,Weight,pH,Inb Prof,Age,Type,Area\nA00GM001,PUT PILE,48240,11.2,PROF-GM,4,RO,Cell 34\n"
        self.client.post('/upload_vpi', data={'vpi_file': (io.BytesIO(csv1.encode('utf-8')), 'vpi1.csv'), 'processed_date': '2026-11-18'})
        with get_db_connection() as conn:
            disp1 = conn.execute("SELECT batch_id FROM vpi_disposal_log WHERE track_no = 'A00GM001'").fetchone()
            self.assertIsNotNone(disp1)
            self.assertEqual(disp1['batch_id'], f'GREEN_MAP_{snap_id}')

        # 4. Upload next-day VPI dropping A00GM001 -> Green Map attribution date/batch NOT overwritten/double-counted
        csv2 = "Track No,Process Type,Weight,pH,Inb Prof,Age,Type,Area\nOTHER-DRUM,SOLIDIFY NORMAL,450,7.0,PROF-GM,1,DM,Bay 1\n"
        self.client.post('/upload_vpi', data={'vpi_file': (io.BytesIO(csv2.encode('utf-8')), 'vpi2.csv'), 'processed_date': '2026-11-18'})
        with get_db_connection() as conn:
            disp2 = conn.execute("SELECT batch_id, processed_date, weight_tons FROM vpi_disposal_log WHERE track_no = 'A00GM001'").fetchall()
            self.assertEqual(len(disp2), 1)
            self.assertEqual(disp2[0]['batch_id'], f'GREEN_MAP_{snap_id}')
            self.assertEqual(disp2[0]['processed_date'], '2026-11-17')

        # 5. Re-export historical Green Map snapshot PDF
        gm_pdf = self.client.get(f'/stu/put_piles/export_pdf?snapshot_id={snap_id}')
        self.assertEqual(gm_pdf.status_code, 200)
        gm_reader = PdfReader(io.BytesIO(gm_pdf.data))
        gm_pdf.close()
        self.assertIn('52-L-13', gm_reader.pages[0].extract_text())
        self.assertIn('24.12', gm_reader.pages[0].extract_text())

        # 6. Undo Green Map restores pile onto G-1-1 as Yellow READY_TO_RELEASE & cleans disposal row (admin-protected)
        with self.client.session_transaction() as sess:
            sess['admin_logged_in'] = True
        undo_res = self.client.post('/api/stu/put_piles/undo_green_map', json={'snapshot_id': snap_id})
        self.assertEqual(undo_res.status_code, 200)
        with get_db_connection() as conn:
            restored = conn.execute("SELECT status, is_active_on_pad FROM stu_put_piles WHERE id = ?", (p1['id'],)).fetchone()
            self.assertEqual(restored['status'], 'READY_TO_RELEASE')
            self.assertEqual(restored['is_active_on_pad'], 1)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM vpi_disposal_log WHERE track_no = 'A00GM001'").fetchone()[0], 0)

    def test_uts_nonwastewater_limits_40_cfr_268_48(self):
        """Verify 40 CFR 268.48 UTS nonwastewater standards replace TC designation limits."""
        import stu_services

        expected_limits = {
            'As': 5.0, 'Ba': 21.0, 'Cd': 0.11, 'Cr': 0.60, 'Pb': 0.75,
            'Hg': 0.025, 'Ni': 11.0, 'Se': 5.7, 'Ag': 0.14, 'Tl': 0.20,
            'Sb': 1.15, 'Be': 1.22, 'V': 1.6, 'Zn': 4.3,
            'CN': 30.0, 'CN_TOT': 590.0,
            'Co': None, 'Cu': None, 'Mo': None,
        }
        actual_limits = {item['symbol']: item['limit'] for item in stu_services.DEFAULT_TCLP_LIMITS}
        self.assertEqual(actual_limits, expected_limits)

        # Values that previously passed under TC designation limits must now FAIL under UTS:
        overall, failed, _ = stu_services.evaluate_tclp_analytes([
            {'symbol': 'Ba', 'result': '25.0'},
            {'symbol': 'Cd', 'result': '0.50'},
            {'symbol': 'Cr', 'result': '1.20'},
            {'symbol': 'Pb', 'result': '1.50'},
            {'symbol': 'Hg', 'result': '0.050'},
            {'symbol': 'Ag', 'result': '0.50'},
            {'symbol': 'Sb', 'result': '1.50'},
            {'symbol': 'Be', 'result': '1.50'},
            {'symbol': 'V', 'result': '2.00'},
            {'symbol': 'Zn', 'result': '5.00'},
            {'symbol': 'CN', 'result': '35.0'},
            {'symbol': 'CN_TOT', 'result': '600.0'},
            {'symbol': 'Se', 'result': '6.0'},
        ], tclp_ph=9.5)
        self.assertEqual(overall, 'FAIL')
        for sym in ('Ba', 'Cd', 'Cr', 'Pb', 'Hg', 'Ag', 'Sb', 'Be', 'V', 'Zn', 'CN', 'CN_TOT', 'Se'):
            self.assertIn(sym, failed)

        # Selenium 3.0 mg/L (old TC limit was 1.0, UTS is 5.7) + exact boundary equality PASSES:
        overall_pass, failed_pass, _ = stu_services.evaluate_tclp_analytes([
            {'symbol': 'Se', 'result': '3.0'},
            {'symbol': 'Pb', 'result': '0.75'},
            {'symbol': 'Hg', 'result': '0.025'},
            {'symbol': 'Cd', 'result': '0.11'},
            {'symbol': 'Cr', 'result': '0.60'},
            {'symbol': 'Ba', 'result': '21.0'},
            {'symbol': 'Zn', 'result': '4.3'},
        ], tclp_ph=11.0)
        self.assertEqual(overall_pass, 'PASS')
        self.assertEqual(failed_pass, [])

        # End-to-end lab submission with Pb=1.0 (> 0.75 UTS) flips pile to RETREAT:
        pile = self.client.post('/api/stu/put_piles/save', json={
            'slot_code': 'G-2-1',
            'batch_number': '261123-001',
            'weight_tons': 15.0,
        }).get_json()['pile']
        lab_res = self.client.post('/api/stu/put_piles/lab_sample', json={
            'pile_id': pile['id'],
            'sdg_number': 'WCL2026-UTS1',
            'tclp_ph': 10.5,
            'overall_result': 'AUTO',
            'analytes': [{'symbol': 'Pb', 'result': '1.0'}],
        })
        self.assertEqual(lab_res.status_code, 200)
        self.assertEqual(lab_res.get_json()['overall_result'], 'FAIL')
        self.assertEqual(lab_res.get_json()['pile']['status'], 'RETREAT')
        self.assertIn('Pb', lab_res.get_json()['pile']['failed_constituents'])

    def test_move_put_pile_slot_and_drag_markup(self):
        """Verify dragging/moving placed Put Piles across circles and presence of drag-and-drop + UTS markup."""
        import stu_services
        from database import get_db_connection

        with get_db_connection() as conn:
            conn.execute('''
                INSERT INTO drum_inventory (track_no, inb_prof, process_type, weight, ph, age, import_date, status, location)
                VALUES ('A00DRAG1', 'PROF-DND', 'PUT PILE', 24000.0, 7.0, 2, '2026-11-23', 'FINAL CODED', 'Cell 34')
            ''')
            conn.commit()

        p1 = self.client.post('/api/stu/put_piles/save', json={
            'slot_code': 'G-1-1',
            'batch_number': '261123-010',
            'weight_tons': 12.0,
        }).get_json()['pile']
        p2 = self.client.post('/api/stu/put_piles/save', json={
            'slot_code': 'E-3-2',
            'batch_number': '261123-011',
            'weight_tons': 14.0,
        }).get_json()['pile']

        # Move p1 from G-1-1 to F-2-3
        mv_res = self.client.post('/api/stu/put_piles/move_slot', json={
            'pile_id': p1['id'],
            'slot_code': 'F-2-3',
        })
        self.assertEqual(mv_res.status_code, 200)
        mv_pile = mv_res.get_json()['pile']
        self.assertEqual(mv_pile['slot_code'], 'F-2-3')
        self.assertEqual(mv_pile['grid_location'], stu_services.UNIT_34_SLOT_MAP['F-2-3']['grid_location'])

        # Moving into occupied slot E-3-2 returns 409 Conflict
        occ_res = self.client.post('/api/stu/put_piles/move_slot', json={
            'pile_id': p1['id'],
            'slot_code': 'E-3-2',
        })
        self.assertEqual(occ_res.status_code, 409)

        # Invalid slot returns 400
        bad_res = self.client.post('/api/stu/put_piles/move_slot', json={
            'pile_id': p1['id'],
            'slot_code': 'INVALID-99',
        })
        self.assertEqual(bad_res.status_code, 400)

        # Render /stu/hub?view=put_piles and assert drag attributes + 268.48 UTS limit payload
        hub = self.client.get('/stu/hub?view=put_piles')
        self.assertEqual(hub.status_code, 200)
        html = hub.get_data(as_text=True)
        self.assertIn('draggable="true"', html)
        self.assertIn('data-drag-kind="vpi"', html)
        self.assertIn('pp-drop-target', html)
        self.assertIn('268.48', html)
        self.assertIn('0.025', html)
        self.assertIn('Mix Range', html)
        self.assertNotIn('Skip Range', html)

    def test_mix_range_alias_and_cross_tab_counts(self):
        """Verify Mix Range label/alias and accurate navbar tab counts under view-scoped queries."""
        from database import get_db_connection

        with get_db_connection() as conn:
            conn.execute('''
                INSERT INTO drum_inventory (track_no, inb_prof, process_type, weight, ph, age, import_date, job_id, status)
                VALUES ('A00MIX1', 'PROF-MIX', 'PENDING SAMPLING', 0.0, 7.0, 1, '2026-11-23', 'MIXJOB01', 'PLANT RECEIVED'),
                       ('A00MIX2', 'PROF-MIX', 'PUT PILE', 30000.0, 7.0, 2, '2026-11-23', 'MIXJOB01', 'FINAL CODED')
            ''')
            conn.execute('''
                INSERT INTO drum_lab_queue (job_id, drum_id, profile, manifest, tests_required, status)
                VALUES ('MIXJOB01', 'A00MIX1', 'PROF-MIX', '010000001SKS', 'FingerPrint', 'PENDING')
            ''')
            conn.commit()

        # Test mix_range alias on save and assign_vpi
        s_res = self.client.post('/api/stu/put_piles/save', json={
            'slot_code': 'F-1-2',
            'batch_number': '261123-020',
            'mix_range': '1-8',
            'weight_tons': 10.5,
        })
        self.assertEqual(s_res.status_code, 200)
        p_saved = s_res.get_json()['pile']
        self.assertEqual(p_saved['skip_range'], '1-8')
        self.assertEqual(p_saved['batch_label'], '261123-020 1-8')

        a_res = self.client.post('/api/stu/put_piles/assign_vpi', json={
            'track_no': 'A00MIX2',
            'slot_code': 'G-2-2',
            'batch_number': '261123-021',
            'mix_range': '2-5',
        })
        self.assertEqual(a_res.status_code, 200)
        self.assertEqual(a_res.get_json()['pile']['skip_range'], '2-5')

        # Cross-tab counts on view=put_piles match view=inventory & view=pipeline
        pp_html = self.client.get('/stu/hub?view=put_piles').get_data(as_text=True)
        disp_html = self.client.get('/stu/hub?view=disposals').get_data(as_text=True)
        self.assertIn('Active STU Inventory', pp_html)
        self.assertIn('(2)', pp_html)
        self.assertIn('(1)', pp_html)
        self.assertIn('Back to Active STU Inventory (2)', disp_html)
        self.assertIn('Mix Range', pp_html)
        self.assertNotIn('Skip Range', pp_html)

        with get_db_connection() as conn:
            conn.execute("DELETE FROM drum_lab_queue WHERE job_id = 'MIXJOB01'")
            conn.commit()


if __name__ == '__main__':
    unittest.main()
