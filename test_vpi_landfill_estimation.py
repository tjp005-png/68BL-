import unittest
import os
import io
import json
import sqlite3
import tempfile
from datetime import date, datetime, timedelta
from unittest.mock import patch


class TestVpiLandfillEstimation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp_dir = tempfile.TemporaryDirectory()
        cls.db_path = os.path.join(cls.tmp_dir.name, 'unit_test_vpi_landfill.db')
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
            conn.execute("DELETE FROM vpi_disposal_log")
            conn.execute("DELETE FROM drum_inventory")
            conn.execute("DELETE FROM drum_lab_queue")
            conn.execute("DELETE FROM truck_logs")
            conn.execute("DELETE FROM daily_schedule")
            conn.commit()

    def test_default_processed_date_logic(self):
        """Test prior operating day selection (skips weekends and facility holidays)."""
        from database import get_db_connection
        from routes_stu import _get_default_processed_date
        with get_db_connection() as conn:
            # Monday should step back to Friday under 5-day schedule
            mon = "2026-11-09"
            prev = _get_default_processed_date(conn, ref_date=mon)
            self.assertEqual(prev, "2026-11-06", "Monday should default to prior Friday")

            # Wednesday should step back to Tuesday
            wed = "2026-11-11"
            prev = _get_default_processed_date(conn, ref_date=wed)
            self.assertEqual(prev, "2026-11-10", "Wednesday should default to Tuesday")

            # After Thanksgiving (Monday 2026-11-30, with Thu 26 & Fri 27 holiday)
            mon_post_tg = "2026-11-30"
            prev = _get_default_processed_date(conn, ref_date=mon_post_tg)
            self.assertEqual(prev, "2026-11-25", "Monday after Thanksgiving should step back to Wednesday before holiday")

    def test_vpi_diff_ingestion_and_filtering(self):
        """
        Verify that qualifying Final Coded onsite drums and put piles are inserted into vpi_disposal_log
        with 1:1 weight conversion (lbs / 2000.0) and exclusions (UNCODED, Stab 13, Stab 15, REJECTED, DELETED, 0 lb) are respected.
        """
        from database import get_db_connection
        target_date = date.today().strftime("%Y-%m-05")
        with get_db_connection() as conn:
            conn.execute("INSERT OR REPLACE INTO profiles (profile_number, voc_percentage, generator, win_code) VALUES ('P100', 250.0, 'Gen A', 'DIRECT')")
            conn.execute("INSERT OR REPLACE INTO profiles (profile_number, voc_percentage, generator, win_code) VALUES ('P200', 50.0, 'Gen B', 'PUT PILE')")
            conn.execute("INSERT OR REPLACE INTO profiles (profile_number, voc_percentage, generator, win_code) VALUES ('P300', 0.0, 'Gen C', 'DIRECT')")

            existing = [
                # Qualifying drum 1
                ('DRUM-001', 'P100', 'DIRECT LAND HAZ', 800.0, 7.0, 10, 250.0, 200000.0, '2026-11-01', 'FINAL CODED', 'Yard-A', '2026-11-04'),
                # Qualifying put pile
                ('PILE-001', 'P200', 'PUT PILE CELL 34', 40000.0, 8.5, 5, 50.0, 2000000.0, '2026-11-01', 'FINAL CODED', 'Cell 34', '2026-11-04'),
                # Excluded: REJECTED
                ('REJ-001', 'P100', 'DIRECT LAND HAZ', 600.0, 7.0, 10, 0.0, 0.0, '2026-11-01', 'REJECTED', 'Yard-B', '2026-11-04'),
                # Excluded: DELETED
                ('DEL-001', 'P100', 'DIRECT LAND HAZ', 700.0, 7.0, 10, 0.0, 0.0, '2026-11-01', 'DELETED', 'Yard-B', '2026-11-04'),
                # Excluded: 0 lb weight
                ('ZERO-001', 'P100', 'DIRECT LAND HAZ', 0.0, 7.0, 10, 0.0, 0.0, '2026-11-01', 'FINAL CODED', 'Yard-C', '2026-11-04'),
                # Excluded: UNCODED / PLANT RECEIVED even with weight > 0
                ('UNC-001', 'P100', 'UNCODED', 450.0, 7.0, 3, 0.0, 0.0, '2026-11-01', 'PLANT RECEIVED', 'Yard-A', '2026-11-04'),
                # Excluded: STABSOLIDS 13 (Offsite Grassy Mountain)
                ('OFFSITE-13', 'P100', 'STABSOLIDS 13', 520.0, 7.0, 4, 0.0, 0.0, '2026-11-01', 'FINAL CODED', 'Dock', '2026-11-04'),
                # Excluded: STABSOLIDS 15 (Quarantine Hold)
                ('HOLD-15', 'P100', 'STABSOLIDS 15', 490.0, 7.0, 4, 0.0, 0.0, '2026-11-01', 'FINAL CODED', 'Hold', '2026-11-04'),
                # Kept container (present in new VPI)
                ('KEPT-001', 'P300', 'DIRECT LAND HAZ', 500.0, 7.0, 10, 0.0, 0.0, '2026-11-01', 'FINAL CODED', 'Yard-A', '2026-11-04'),
            ]
            conn.executemany("""
                INSERT INTO drum_inventory (track_no, inb_prof, process_type, weight, ph, age, voc_ppm, voc_weight, import_date, status, location, last_scan_date, vpi_confirmed)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
            """, existing)
            conn.commit()

        csv_data = (
            "Track No,Process Type,Weight,pH,Inb Prof,Age,Type,Area,Last Scan Date\n"
            "KEPT-001,DIRECT LAND HAZ,500,7,P300,10,DM,Yard-A,2026-11-05\n"
            "NEW-001,DIRECT LAND HAZ,650,7,P100,1,DM,Yard-A,2026-11-05\n"
        )
        data = {
            'vpi_file': (io.BytesIO(csv_data.encode('utf-8')), 'WIN_VPI_20261106.csv'),
            'processed_date': target_date,
            'preserve_pipeline': '1'
        }

        resp = self.client.post('/upload_vpi', data=data, content_type='multipart/form-data', follow_redirects=True)
        self.assertEqual(resp.status_code, 200)

        with get_db_connection() as conn:
            disposals = conn.execute("SELECT track_no, item_category, weight_lbs, weight_tons, voc_ppm, voc_weight_product, processed_date FROM vpi_disposal_log ORDER BY track_no").fetchall()
            tracks = [d['track_no'] for d in disposals]

            self.assertEqual(tracks, ['DRUM-001', 'PILE-001'])
            self.assertNotIn('REJ-001', tracks)
            self.assertNotIn('DEL-001', tracks)
            self.assertNotIn('ZERO-001', tracks)
            self.assertNotIn('UNC-001', tracks, "UNCODED / Plant Received drums must never be logged as Unit 35 landfill disposals")
            self.assertNotIn('OFFSITE-13', tracks, "Stab 13 Offsite drums must be excluded from Unit 35 landfill disposals")
            self.assertNotIn('HOLD-15', tracks, "Stab 15 Hold drums must be excluded from Unit 35 landfill disposals")
            self.assertNotIn('KEPT-001', tracks)

            d_row = next(d for d in disposals if d['track_no'] == 'DRUM-001')
            self.assertEqual(d_row['item_category'], 'DRUM')
            self.assertEqual(d_row['weight_lbs'], 800.0)
            self.assertAlmostEqual(d_row['weight_tons'], 0.40, places=3)
            self.assertEqual(d_row['voc_ppm'], 250.0)
            self.assertAlmostEqual(d_row['voc_weight_product'], 100.0, places=2)
            self.assertEqual(d_row['processed_date'], target_date)

            p_row = next(d for d in disposals if d['track_no'] == 'PILE-001')
            self.assertEqual(p_row['item_category'], 'PUT_PILE')
            self.assertEqual(p_row['weight_lbs'], 40000.0)
            self.assertAlmostEqual(p_row['weight_tons'], 20.00, places=3)

    def test_uncoded_drums_status_and_graduation(self):
        """
        Verify WIN VPI rows with blank/missing Process Type are retained as process_type='UNCODED'
        with status='PLANT RECEIVED' (never FINAL CODED), revert to PLANT RECEIVED after resample toggle,
        and graduate to FINAL CODED once WIN assigns a code.
        """
        from database import get_db_connection
        csv_day1 = (
            "Track No,Process Type,Weight,pH,Inb Prof,Age,Type,Area,Last Scan Date\n"
            "BLANK-WT0,,0,0,P100,1,DM,Area-1,11/05/2026\n"
            "BLANK-WT440,,440,0,P100,2,DM,Area-1,11/05/2026\n"
            "CODED-STAB11,STABSOLIDS 11,380,7,P100,3,DM,Area-2,11/05/2026\n"
            "CODED-STAB14,STABSOLIDS 14,510,7,P100,3,DM,Area-2,11/05/2026\n"
        )
        resp = self.client.post('/upload_vpi', data={
            'vpi_file': (io.BytesIO(csv_day1.encode('utf-8')), 'vpi_day1.csv'),
            'processed_date': '2026-11-05',
            'preserve_pipeline': '1'
        }, content_type='multipart/form-data', follow_redirects=True)
        self.assertEqual(resp.status_code, 200)

        with get_db_connection() as conn:
            rows = {
                r['track_no']: dict(r)
                for r in conn.execute("SELECT id, track_no, process_type, status, weight FROM drum_inventory").fetchall()
            }
            self.assertEqual(len(rows), 4, "Blank Process Type drums must not be dropped from inventory")
            self.assertEqual(rows['BLANK-WT0']['process_type'], 'UNCODED')
            self.assertEqual(rows['BLANK-WT0']['status'], 'PLANT RECEIVED')
            self.assertEqual(rows['BLANK-WT440']['process_type'], 'UNCODED')
            self.assertEqual(rows['BLANK-WT440']['status'], 'PLANT RECEIVED')
            self.assertEqual(rows['CODED-STAB11']['status'], 'FINAL CODED')
            self.assertEqual(rows['CODED-STAB14']['status'], 'FINAL CODED')
            uncoded_id = rows['BLANK-WT440']['id']

        # Toggle RESAMPLE on and off on an UNCODED drum -> must revert to PLANT RECEIVED (not FINAL CODED)
        r_on = self.client.post('/stu/drum_action', data={'drum_id': uncoded_id, 'action': 'RESAMPLE'}, headers={'X-Requested-With': 'XMLHttpRequest'})
        self.assertEqual(r_on.get_json()['new_status'], 'RESAMPLE')
        r_off = self.client.post('/stu/drum_action', data={'drum_id': uncoded_id, 'action': 'RESAMPLE'}, headers={'X-Requested-With': 'XMLHttpRequest'})
        self.assertEqual(r_off.get_json()['new_status'], 'PLANT RECEIVED')

        # Day 2 VPI: BLANK-WT440 graduates to STABSOLIDS 1; BLANK-WT0 stays blank; CODED-STAB14 drops off (landfilled)
        csv_day2 = (
            "Track No,Process Type,Weight,pH,Inb Prof,Age,Type,Area,Last Scan Date\n"
            "BLANK-WT0,,0,0,P100,2,DM,Area-1,11/06/2026\n"
            "BLANK-WT440,STABSOLIDS 1,440,7,P100,3,DM,Area-1,11/06/2026\n"
            "CODED-STAB11,STABSOLIDS 11,380,7,P100,4,DM,Area-2,11/06/2026\n"
        )
        resp2 = self.client.post('/upload_vpi', data={
            'vpi_file': (io.BytesIO(csv_day2.encode('utf-8')), 'vpi_day2.csv'),
            'processed_date': '2026-11-06',
            'preserve_pipeline': '1'
        }, content_type='multipart/form-data', follow_redirects=True)
        self.assertEqual(resp2.status_code, 200)

        with get_db_connection() as conn:
            grad = conn.execute("SELECT process_type, status FROM drum_inventory WHERE track_no = 'BLANK-WT440'").fetchone()
            self.assertEqual(grad['process_type'], 'STABSOLIDS 1')
            self.assertEqual(grad['status'], 'FINAL CODED')

            disp = conn.execute("SELECT track_no, weight_tons FROM vpi_disposal_log").fetchall()
            self.assertEqual([d['track_no'] for d in disp], ['CODED-STAB14'])
            self.assertAlmostEqual(disp[0]['weight_tons'], 0.255, places=3)

    def test_stu_hub_disposals_tab_and_special_handling_filter_markup(self):
        """
        Regression test:
        1. stu_hub() queries mtd_disposals and recent_vpi_batches BEFORE closing DB connection,
           displaying non-zero MTD tonnage on both ?view=inventory and ?view=disposals.
        2. Special Handling filter maps strictly Stab 11 & Stab 14 (never re-checking proc-all on 0 matches).
        """
        from database import get_db_connection
        cur_month_date = date.today().strftime("%Y-%m-05")
        with get_db_connection() as conn:
            conn.execute("""
                INSERT INTO vpi_disposal_log (
                    batch_id, track_no, processed_date, upload_timestamp,
                    inb_prof, process_type, item_category, weight_lbs, weight_tons, voc_ppm, voc_weight_product, vpi_filename
                ) VALUES (
                    'VPI_TEST_BATCH_01', 'DISP-DRUM-71', ?, '2026-11-06T16:06:41',
                    'P100', 'DIRECT LAND HAZ', 'DRUM', 52565.2, 26.2826, 0.0, 0.0, 'vpi (1).csv'
                )
            """, (cur_month_date,))
            conn.execute("""
                INSERT INTO drum_inventory (track_no, inb_prof, process_type, weight, ph, age, voc_ppm, voc_weight, import_date, status, location)
                VALUES ('UNC-YARD-1', 'P100', 'UNCODED', 300.0, 0.0, 2, 0.0, 0.0, '2026-11-06', 'PLANT RECEIVED', 'B4')
            """)
            conn.commit()

        # 1. Inventory tab shows non-zero MTD (~26.28t Est.) + updated pills & filter JS
        resp_inv = self.client.get('/stu/hub?view=inventory')
        self.assertEqual(resp_inv.status_code, 200)
        inv_html = resp_inv.get_data(as_text=True)
        self.assertIn('26.28', inv_html, "MTD Landfill Disposals badge must reflect logged tonnage (no closed-DB fallback)")
        self.assertIn("setGroupPill('Pending / Uncoded', this)", inv_html)
        self.assertIn("setGroupPill('Special Handling', this)", inv_html)
        self.assertIn("setGroupPill('Hold / Offsite', this)", inv_html)
        self.assertIn("['STABSOLIDS11', 'STAB11', 'STABSOLIDS14', 'STAB14'].includes(compact)) return 'Special Handling'", inv_html)
        self.assertIn("['STABSOLIDS13', 'STAB13', 'STABSOLIDS15', 'STAB15', 'OFFC'].includes(compact)) return 'Hold / Offsite'", inv_html)
        self.assertNotIn("if (!anyChecked && procAll) procAll.checked = true;", inv_html)

        # 2. Dedicated Landfill Disposals tab (?view=disposals) renders full batch table & metrics
        resp_disp = self.client.get('/stu/hub?view=disposals')
        self.assertEqual(resp_disp.status_code, 200)
        disp_html = resp_disp.get_data(as_text=True)
        self.assertIn('Logged VPI Landfill Disposal Batches (~Estimated)', disp_html)
        self.assertIn('VPI_TEST_BATCH_01', disp_html)
        self.assertIn('vpi (1).csv', disp_html)
        self.assertIn('~26.28 t Est.', disp_html)
        self.assertIn(f'/reports?date={cur_month_date}', disp_html)

    def test_self_healing_reconciliation(self):
        """If a drum previously dropped off and logged as disposed reappears on a later VPI upload, it is deleted from disposal log."""
        from database import get_db_connection
        with get_db_connection() as conn:
            conn.execute("""
                INSERT INTO vpi_disposal_log (
                    batch_id, track_no, processed_date, upload_timestamp,
                    inb_prof, manifest, job_id, process_type, item_category,
                    weight_lbs, weight_tons, voc_ppm, voc_weight_product, last_location, vpi_filename
                ) VALUES (
                    'BATCH-PREV', 'RETURN-DRUM-99', '2026-11-04', '2026-11-05T08:00:00',
                    'P100', 'MAN-99', 'JOB-99', 'DIRECT LAND HAZ', 'DRUM',
                    600.0, 0.30, 100.0, 30.0, 'Yard-A', 'WIN_old.csv'
                )
            """)
            conn.commit()
            count = conn.execute("SELECT COUNT(*) FROM vpi_disposal_log WHERE track_no = 'RETURN-DRUM-99'").fetchone()[0]
            self.assertEqual(count, 1)

        csv_data = (
            "Track No,Process Type,Weight,pH,Inb Prof,Age,Type,Area,Last Scan Date\n"
            "RETURN-DRUM-99,DIRECT LAND HAZ,600,7,P100,5,DM,Yard-A,2026-11-06\n"
        )
        data = {
            'vpi_file': (io.BytesIO(csv_data.encode('utf-8')), 'WIN_VPI_Reconciled.csv'),
            'processed_date': '2026-11-05',
            'preserve_pipeline': '1'
        }
        resp = self.client.post('/upload_vpi', data=data, content_type='multipart/form-data', follow_redirects=True)
        self.assertEqual(resp.status_code, 200)

        with get_db_connection() as conn:
            count = conn.execute("SELECT COUNT(*) FROM vpi_disposal_log WHERE track_no = 'RETURN-DRUM-99'").fetchone()[0]
            self.assertEqual(count, 0, "Reappearing drum must be automatically removed from vpi_disposal_log")

    def test_daily_metrics_and_permit_cap_rollup(self):
        """Test compute_daily_eod_metrics integration with VPI drums and put piles."""
        from database import get_db_connection
        from email_utils import compute_daily_eod_metrics, build_eod_digest_html
        target_date = "2026-11-05"
        with get_db_connection() as conn:
            conn.execute("""
                INSERT INTO truck_logs (date_received, load_number, cell_location, net_weight, profile_number, measured_voc)
                VALUES (?, '1', '35-7', 40000.0, 'BULK-PROF', 20.0)
            """, (target_date,))
            conn.execute("""
                INSERT INTO vpi_disposal_log (
                    batch_id, track_no, processed_date, upload_timestamp,
                    inb_prof, process_type, item_category, weight_lbs, weight_tons,
                    voc_ppm, voc_weight_product
                ) VALUES 
                ('B1', 'T-DRUM-1', ?, '2026-11-06T08:00:00', 'VPI-PROF-1', 'DIRECT', 'DRUM', 5000.0, 2.5, 100.0, 250.0),
                ('B1', 'T-PILE-1', ?, '2026-11-06T08:00:00', 'VPI-PROF-2', 'PUT PILE', 'PUT_PILE', 20000.0, 10.0, 50.0, 500.0)
            """, (target_date, target_date))
            conn.commit()

            metrics = compute_daily_eod_metrics(conn, target_date)
            self.assertEqual(metrics['u35_bulk_tons'], 20.0)
            self.assertEqual(metrics['u35_bulk_loads'], 1)
            self.assertEqual(metrics['vpi_drum_tons'], 2.5)
            self.assertEqual(metrics['vpi_drum_count'], 1)
            self.assertEqual(metrics['vpi_put_pile_tons'], 10.0)
            self.assertEqual(metrics['vpi_put_pile_count'], 1)
            self.assertEqual(metrics['vpi_total_est_tons'], 12.5)
            self.assertEqual(metrics['vpi_items_count'], 2)
            self.assertAlmostEqual(metrics['u35_tons'], 32.5, places=2)

            expected_weighted_voc = round(1150.0 / 32.5, 2)
            self.assertAlmostEqual(metrics['u35_weighted_voc_ppm'], expected_weighted_voc, places=2)

            subj, html, _ = build_eod_digest_html(target_date, metrics=metrics)
            self.assertIn("~12.50 t Est.", html)
            self.assertIn("1 drums", html)
            self.assertIn("1 piles", html)

    def test_batch_management_endpoints(self):
        """Test updating batch processed date and deleting a batch."""
        from database import get_db_connection
        with get_db_connection() as conn:
            conn.execute("""
                INSERT INTO vpi_disposal_log (
                    batch_id, track_no, processed_date, upload_timestamp,
                    inb_prof, process_type, item_category, weight_lbs, weight_tons, voc_ppm, voc_weight_product
                ) VALUES 
                ('BATCH-EDIT-TEST', 'T-EDIT-1', '2026-11-04', '2026-11-05T08:00:00', 'P1', 'DIRECT', 'DRUM', 600.0, 0.3, 0.0, 0.0),
                ('BATCH-EDIT-TEST', 'T-EDIT-2', '2026-11-04', '2026-11-05T08:00:00', 'P1', 'DIRECT', 'DRUM', 800.0, 0.4, 0.0, 0.0)
            """)
            conn.commit()

        resp = self.client.get('/api/stu/vpi_disposals/batch_details/BATCH-EDIT-TEST')
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertEqual(data['total_items'], 2)

        resp = self.client.post('/api/stu/vpi_disposals/update_date', json={
            'batch_id': 'BATCH-EDIT-TEST',
            'new_date': '2026-11-05'
        })
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.get_json()['success'])

        with get_db_connection() as conn:
            updated_date = conn.execute("SELECT processed_date FROM vpi_disposal_log WHERE batch_id = 'BATCH-EDIT-TEST' LIMIT 1").fetchone()[0]
            self.assertEqual(updated_date, '2026-11-05')

        with self.client.session_transaction() as sess:
            sess['admin_logged_in'] = True
        resp = self.client.post('/api/stu/vpi_disposals/delete_batch', json={
            'batch_id': 'BATCH-EDIT-TEST'
        })
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.get_json()['success'])

        with get_db_connection() as conn:
            cnt = conn.execute("SELECT COUNT(*) FROM vpi_disposal_log WHERE batch_id = 'BATCH-EDIT-TEST'").fetchone()[0]
            self.assertEqual(cnt, 0)

    def test_reports_web_view_and_excel_export_with_vpi_disposals(self):
        """Test /reports and /export_daily_styled_excel with VPI estimated disposals."""
        import openpyxl
        from database import get_db_connection
        target_date = "2026-11-05"
        with get_db_connection() as conn:
            conn.execute("""
                INSERT INTO truck_logs (date_received, load_number, cell_location, net_weight, profile_number, measured_voc)
                VALUES (?, '1', '35-7', 40000.0, 'BULK-PROF', 25.0)
            """, (target_date,))
            conn.execute("""
                INSERT INTO vpi_disposal_log (
                    batch_id, track_no, processed_date, upload_timestamp,
                    inb_prof, process_type, item_category, weight_lbs, weight_tons,
                    voc_ppm, voc_weight_product
                ) VALUES 
                ('B_EXP', 'T-EXP-D', ?, '2026-11-06T08:00:00', 'PROF-DRUM', 'DIRECT', 'DRUM', 6000.0, 3.0, 80.0, 240.0),
                ('B_EXP', 'T-EXP-P', ?, '2026-11-06T08:00:00', 'PROF-PILE', 'PUT PILE', 'PUT_PILE', 30000.0, 15.0, 40.0, 600.0)
            """, (target_date, target_date))
            conn.commit()

        resp = self.client.get(f'/reports?date={target_date}')
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)

        self.assertIn('~EST. VPI DRUMS', html)
        self.assertIn('~EST. PUT PILES', html)
        self.assertIn('kpiU35EstTons', html)
        self.assertIn('18.00', html)
        self.assertIn('collapseVpiDisposals', html)
        self.assertIn('T-EXP-D', html)
        self.assertIn('T-EXP-P', html)

        resp_excel = self.client.get(f'/export_daily_styled_excel?date={target_date}')
        self.assertEqual(resp_excel.status_code, 200)
        self.assertIn('application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', resp_excel.content_type)

        wb = openpyxl.load_workbook(io.BytesIO(resp_excel.data))
        self.assertIn('Est. VPI Disposals', wb.sheetnames)
        self.assertIn('Profile Breakdown & Variance', wb.sheetnames)

        ws_vpi = wb['Est. VPI Disposals']
        self.assertEqual(ws_vpi['A2'].value, f"ESTIMATED VPI DRUM & PUT PILE LANDFILL DISPOSALS — {target_date}")
        tracks_in_sheet = [ws_vpi.cell(row=r, column=1).value for r in range(5, 5 + 2)]
        self.assertIn('T-EXP-D', tracks_in_sheet)
        self.assertIn('T-EXP-P', tracks_in_sheet)
        wb.close()

    def test_same_day_multiple_vpi_uploads_date_and_no_double_counting(self):
        """
        Verify multiple VPI uploads in the same day:
        - 1st upload defaults to prior operating day
        - 2nd upload (even submitted from a stale morning tab) shifts cleanly to today instead of stacking onto prior day
        - 3rd identical upload logs 0 duplicates and preserves exact counts
        """
        from database import get_db_connection
        from routes_stu import _get_default_processed_date
        today_iso = date.today().isoformat()
        with get_db_connection() as conn:
            prior_op = _get_default_processed_date(conn, ref_date=today_iso, check_same_day_upload=False)
            # Seed yesterday's inventory with 3 Final Coded drums
            conn.executemany("""
                INSERT INTO drum_inventory (track_no, inb_prof, process_type, weight, ph, age, voc_ppm, voc_weight, import_date, status, location, last_scan_date, vpi_confirmed)
                VALUES (?, 'P100', 'SOLIDIFY NORMAL', 1000.0, 7.0, 5, 10.0, 10000.0, ?, 'FINAL CODED', 'A-1', ?, 1)
            """, [
                ('SD-DRUM-1', prior_op, prior_op),
                ('SD-DRUM-2', prior_op, prior_op),
                ('SD-DRUM-3', prior_op, prior_op),
            ])
            conn.commit()
            self.assertEqual(_get_default_processed_date(conn, ref_date=today_iso), prior_op)

        # 1st upload today: SD-DRUM-1 was removed -> attributed to prior operating day
        csv_1 = (
            "Track No,Process Type,Weight,pH,Inb Prof,Age,Type,Area,Last Scan Date\n"
            f"SD-DRUM-2,SOLIDIFY NORMAL,1000,7,P100,5,DM,A-1,{today_iso}\n"
            f"SD-DRUM-3,SOLIDIFY NORMAL,1000,7,P100,5,DM,A-1,{today_iso}\n"
        )
        r1 = self.client.post('/upload_vpi', data={
            'vpi_file': (io.BytesIO(csv_1.encode('utf-8')), 'vpi_am.csv'),
            'processed_date': prior_op,
            'auto_default_date': prior_op,
            'preserve_pipeline': '1',
        }, content_type='multipart/form-data', follow_redirects=True)
        self.assertEqual(r1.status_code, 200)

        with get_db_connection() as conn:
            # Now _get_default_processed_date must switch to today for same-day refreshes
            self.assertEqual(_get_default_processed_date(conn, ref_date=today_iso), today_iso)
            rows1 = conn.execute("SELECT track_no, processed_date FROM vpi_disposal_log ORDER BY track_no").fetchall()
            self.assertEqual([(r['track_no'], r['processed_date']) for r in rows1], [('SD-DRUM-1', prior_op)])

        # 2nd upload today (simulating stale morning tab that still sends prior_op as default):
        # SD-DRUM-2 was cleared in WIN during the day -> MUST shift to today_iso, NOT stack onto prior_op!
        csv_2 = (
            "Track No,Process Type,Weight,pH,Inb Prof,Age,Type,Area,Last Scan Date\n"
            f"SD-DRUM-3,SOLIDIFY NORMAL,1000,7,P100,5,DM,A-1,{today_iso}\n"
        )
        r2 = self.client.post('/upload_vpi', data={
            'vpi_file': (io.BytesIO(csv_2.encode('utf-8')), 'vpi_pm.csv'),
            'processed_date': prior_op,
            'auto_default_date': prior_op,
            'preserve_pipeline': '1',
        }, content_type='multipart/form-data', follow_redirects=True)
        self.assertEqual(r2.status_code, 200)

        # 3rd identical upload today -> 0 new disposals, no duplicates
        r3 = self.client.post('/upload_vpi', data={
            'vpi_file': (io.BytesIO(csv_2.encode('utf-8')), 'vpi_pm_again.csv'),
            'processed_date': today_iso,
            'auto_default_date': today_iso,
            'preserve_pipeline': '1',
        }, content_type='multipart/form-data', follow_redirects=True)
        self.assertEqual(r3.status_code, 200)
        self.assertIn('0 New Disposals (No Duplicates)', r3.get_data(as_text=True))

        with get_db_connection() as conn:
            rows_final = conn.execute("SELECT track_no, processed_date FROM vpi_disposal_log ORDER BY track_no").fetchall()
            self.assertEqual(
                [(r['track_no'], r['processed_date']) for r in rows_final],
                [('SD-DRUM-1', prior_op), ('SD-DRUM-2', today_iso)],
            )

    def test_case_insensitive_track_no_never_double_logged(self):
        """A track already logged under different casing must never be inserted a second time."""
        from database import get_db_connection
        today_iso = date.today().isoformat()
        with get_db_connection() as conn:
            conn.execute("""
                INSERT INTO vpi_disposal_log (
                    batch_id, track_no, processed_date, upload_timestamp,
                    inb_prof, process_type, item_category, weight_lbs, weight_tons, voc_ppm, voc_weight_product
                ) VALUES ('VPI_PRIOR', 'a00case99', '2026-11-04', '2026-11-05T08:00:00', 'P100', 'SOLIDIFY NORMAL', 'DRUM', 800.0, 0.4, 0.0, 0.0)
            """)
            conn.execute("""
                INSERT INTO drum_inventory (track_no, inb_prof, process_type, weight, ph, age, voc_ppm, voc_weight, import_date, status, location, last_scan_date, vpi_confirmed)
                VALUES ('A00CASE99', 'P100', 'SOLIDIFY NORMAL', 800.0, 7.0, 5, 0.0, 0.0, '2026-11-05', 'FINAL CODED', 'A-1', '2026-11-05', 1)
            """)
            conn.commit()

        csv_new = (
            "Track No,Process Type,Weight,pH,Inb Prof,Age,Type,Area,Last Scan Date\n"
            f"OTHER-001,SOLIDIFY NORMAL,500,7,P100,1,DM,A-1,{today_iso}\n"
        )
        resp = self.client.post('/upload_vpi', data={
            'vpi_file': (io.BytesIO(csv_new.encode('utf-8')), 'vpi_case.csv'),
            'processed_date': today_iso,
            'preserve_pipeline': '1',
        }, content_type='multipart/form-data', follow_redirects=True)
        self.assertEqual(resp.status_code, 200)

        with get_db_connection() as conn:
            cnt = conn.execute("SELECT COUNT(*) FROM vpi_disposal_log WHERE TRIM(UPPER(track_no)) = 'A00CASE99'").fetchone()[0]
            self.assertEqual(cnt, 1, "Same track_no with different casing must never be double-logged")

    def test_stu_hub_mtd_disposals_gives_tonnage_report_precedence(self):
        """STU Hub MTD disposals KPI must not double-count dates covered by TONNAGE-REPORT."""
        from database import get_db_connection
        mtd_date = date.today().strftime("%Y-%m-02")
        with get_db_connection() as conn:
            conn.execute("""
                INSERT INTO vpi_disposal_log (
                    batch_id, track_no, processed_date, upload_timestamp,
                    inb_prof, process_type, item_category, weight_lbs, weight_tons, voc_ppm, voc_weight_product, vpi_filename
                ) VALUES
                ('VPI_20261203_080000_aaa111', 'EST-DRUM-1', ?, '2026-12-03T08:00:00', 'P100', 'SOLIDIFY NORMAL', 'DRUM', 20000.0, 10.0, 0.0, 0.0, 'vpi.csv'),
                ('TONNAGE-REPORT-2026', 'TR-2026-12-02', ?, '2026-12-04T09:00:00', 'STU-DRUMS', 'STU TO 35', 'DRUM', 24000.0, 12.0, 0.0, 0.0, 'BUTTONWILLOW 2026 Tonnage Report.xlsx')
            """, (mtd_date, mtd_date))
            conn.commit()

        resp = self.client.get('/stu/hub?view=disposals')
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn('~12.00', html)
        self.assertNotIn('~22.00', html)
        self.assertIn('Superseded by Report', html)

    def test_retreat_and_fail_put_piles_excluded_from_landfill_disposal(self):
        """
        Verify Put Piles marked FAIL in drum_inventory or RETREAT / RELEASED_TO_STU on stu_put_piles
        are automatically excluded from vpi_disposal_log when they drop off WIN VPI, while a PASS
        put pile and normal SOLIDIFY NORMAL drum ARE credited.
        """
        from database import get_db_connection
        today_iso = date.today().isoformat()
        with get_db_connection() as conn:
            conn.execute("DELETE FROM stu_put_piles")
            conn.execute("DELETE FROM put_pile_retreats")
            conn.executemany("""
                INSERT INTO drum_inventory (track_no, inb_prof, process_type, weight, ph, age, voc_ppm, voc_weight, import_date, status, location, last_scan_date, vpi_confirmed)
                VALUES (?, 'P200', ?, ?, 8.0, 4, 0.0, 0.0, '2026-11-01', ?, 'Cell 34 Open', '2026-11-04', 1)
            """, [
                ('PILE-FAIL-01', 'PUT PILE', 32000.0, 'FAIL'),
                ('PILE-RET-02', 'PUT PILE', 30000.0, 'FINAL CODED'),
                ('PILE-REL-03', 'PUT PILE', 28000.0, 'FINAL CODED'),
                ('PILE-PASS-04', 'PUT PILE', 34000.0, 'PASS'),
                ('DRUM-SOLID-05', 'SOLIDIFY NORMAL', 800.0, 'FINAL CODED'),
            ])
            conn.executemany("""
                INSERT INTO stu_put_piles (batch_number, track_no, weight_tons, weight_lbs, status, is_active_on_pad)
                VALUES (?, ?, ?, ?, ?, ?)
            """, [
                ('B-RET-2', 'PILE-RET-02', 15.0, 30000.0, 'RETREAT', 1),
                ('B-REL-3', 'PILE-REL-03', 14.0, 28000.0, 'RELEASED_TO_STU', 0),
                ('B-PASS-4', 'PILE-PASS-04', 17.0, 34000.0, 'READY_TO_RELEASE', 1),
            ])
            conn.commit()

        csv_after = (
            "Track No,Process Type,Weight,pH,Inb Prof,Age,Type,Area,Last Scan Date\n"
            f"KEPT-NEW-01,SOLIDIFY NORMAL,500,7,P200,1,DM,A-1,{today_iso}\n"
        )
        resp = self.client.post('/upload_vpi', data={
            'vpi_file': (io.BytesIO(csv_after.encode('utf-8')), 'vpi_retreat_check.csv'),
            'processed_date': today_iso,
            'preserve_pipeline': '1',
        }, content_type='multipart/form-data', follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn('3 Retreated Pile(s) Auto-Excluded', html)

        with get_db_connection() as conn:
            logged = [r['track_no'] for r in conn.execute("SELECT track_no FROM vpi_disposal_log ORDER BY track_no").fetchall()]
            self.assertEqual(logged, ['DRUM-SOLID-05', 'PILE-PASS-04'])

    def test_exclude_single_retreated_put_pile_from_batch(self):
        """
        Verify POST /api/stu/vpi_disposals/exclude_item removes only the single retreated Put Pile
        (keeping remaining drums in the batch intact), logs a put_pile_retreats audit entry,
        recalculates Daily Report metrics, and blocks per-item deletion of official Tonnage Report rows.
        """
        from database import get_db_connection
        from email_utils import compute_daily_eod_metrics
        target_date = "2026-11-05"
        with get_db_connection() as conn:
            conn.execute("DELETE FROM put_pile_retreats")
            conn.execute("""
                INSERT INTO vpi_disposal_log (
                    batch_id, track_no, processed_date, upload_timestamp,
                    inb_prof, process_type, item_category, weight_lbs, weight_tons, voc_ppm, voc_weight_product
                ) VALUES
                ('VPI_RET_BATCH', 'A00YC66K', ?, '2026-11-06T08:00:00', '', 'PUT PILE', 'PUT_PILE', 23241.0, 11.6205, 0.0, 0.0),
                ('VPI_RET_BATCH', 'A00YC66L', ?, '2026-11-06T08:00:00', '', 'PUT PILE', 'PUT_PILE', 23241.0, 11.6205, 0.0, 0.0),
                ('VPI_RET_BATCH', 'A00Y539Q', ?, '2026-11-06T08:00:00', 'CBPS-INTER', 'SOLIDIFY NORMAL', 'DRUM', 500.0, 0.25, 0.0, 0.0),
                ('TONNAGE-REPORT-2026', 'TR-2026-11-01', '2026-11-01', '2026-11-02T08:00:00', 'STU-DRUMS', 'STU TO 35', 'DRUM', 20000.0, 10.0, 0.0, 0.0)
            """, (target_date, target_date, target_date))
            conn.commit()
            pile_id = conn.execute("SELECT id FROM vpi_disposal_log WHERE track_no = 'A00YC66K'").fetchone()['id']
            rep_id = conn.execute("SELECT id FROM vpi_disposal_log WHERE track_no = 'TR-2026-11-01'").fetchone()['id']

        # Official Tonnage Report row must be protected
        r_block = self.client.post('/api/stu/vpi_disposals/exclude_item', json={'item_id': rep_id})
        self.assertEqual(r_block.status_code, 400)

        # Exclude just A00YC66K as a Retreat
        r_excl = self.client.post('/api/stu/vpi_disposals/exclude_item', json={
            'item_id': pile_id,
            'reason': 'Retreated in STU',
            'log_retreat': True,
        })
        self.assertEqual(r_excl.status_code, 200)
        payload = r_excl.get_json()
        self.assertTrue(payload['success'])
        self.assertTrue(payload['logged_retreat'])
        self.assertEqual(payload['remaining_items'], 2)
        self.assertAlmostEqual(payload['remaining_tons'], 11.87, places=2)

        with get_db_connection() as conn:
            rem_tracks = [r['track_no'] for r in conn.execute("SELECT track_no FROM vpi_disposal_log WHERE batch_id = 'VPI_RET_BATCH' ORDER BY track_no").fetchall()]
            self.assertEqual(rem_tracks, ['A00Y539Q', 'A00YC66L'])
            ret_row = conn.execute("SELECT track_no, retreat_date, action_type FROM put_pile_retreats WHERE track_no = 'A00YC66K'").fetchone()
            self.assertIsNotNone(ret_row)
            self.assertEqual(ret_row['retreat_date'], target_date)
            self.assertEqual(ret_row['action_type'], 'RETREAT')
            metrics = compute_daily_eod_metrics(conn, target_date)
            self.assertEqual(metrics['vpi_put_pile_count'], 1)
            self.assertEqual(metrics['vpi_drum_count'], 1)


if __name__ == '__main__':
    unittest.main()
