import unittest
import os
import io
import json
import sqlite3
from datetime import date, datetime, timedelta
from unittest.mock import patch

# Configure test environment
os.environ['TESTING'] = 'True'
os.environ['DB_PATH'] = os.path.join(os.path.dirname(__file__), 'test_database.db')

import app
from app import app as flask_app
from database import get_db_connection
from routes_stu import _get_default_processed_date
from email_utils import compute_daily_eod_metrics, build_eod_digest_html


class TestVpiLandfillEstimation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        flask_app.config['TESTING'] = True
        flask_app.config['WTF_CSRF_ENABLED'] = False
        cls.client = flask_app.test_client()

    def setUp(self):
        with flask_app.app_context():
            app.upgrade_db()
        with get_db_connection() as conn:
            # Clean up test tables
            conn.execute("DELETE FROM vpi_disposal_log")
            conn.execute("DELETE FROM drum_inventory")
            conn.execute("DELETE FROM drum_lab_queue")
            conn.execute("DELETE FROM truck_logs")
            conn.execute("DELETE FROM daily_schedule")
            conn.commit()

    def test_default_processed_date_logic(self):
        """Test prior operating day selection (skips weekends and facility holidays)."""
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
        Verify that qualifying removed drums and put piles are inserted into vpi_disposal_log
        with 1:1 weight conversion (lbs / 2000.0) and exclusions are respected.
        """
        target_date = "2026-11-05"
        with get_db_connection() as conn:
            # Populate profiles for VOC lookup
            conn.execute("INSERT OR REPLACE INTO profiles (profile_number, voc_percentage, generator, win_code) VALUES ('P100', 250.0, 'Gen A', 'DIRECT')")
            conn.execute("INSERT OR REPLACE INTO profiles (profile_number, voc_percentage, generator, win_code) VALUES ('P200', 50.0, 'Gen B', 'PUT PILE')")
            conn.execute("INSERT OR REPLACE INTO profiles (profile_number, voc_percentage, generator, win_code) VALUES ('P300', 0.0, 'Gen C', 'DIRECT')")

            # Seed existing drum inventory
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
                # Kept container (present in new VPI)
                ('KEPT-001', 'P300', 'DIRECT LAND HAZ', 500.0, 7.0, 10, 0.0, 0.0, '2026-11-01', 'FINAL CODED', 'Yard-A', '2026-11-04'),
            ]
            conn.executemany("""
                INSERT INTO drum_inventory (track_no, inb_prof, process_type, weight, ph, age, voc_ppm, voc_weight, import_date, status, location, last_scan_date)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, existing)
            conn.commit()

        # Simulate upload of a new VPI file that only contains KEPT-001 and a NEW-001 container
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

        # Verify vpi_disposal_log contents
        with get_db_connection() as conn:
            disposals = conn.execute("SELECT track_no, item_category, weight_lbs, weight_tons, voc_ppm, voc_weight_product, processed_date FROM vpi_disposal_log ORDER BY track_no").fetchall()
            tracks = [d['track_no'] for d in disposals]

            # DRUM-001 and PILE-001 must be present
            self.assertIn('DRUM-001', tracks)
            self.assertIn('PILE-001', tracks)

            # Excluded items must NOT be present
            self.assertNotIn('REJ-001', tracks, "REJECTED drums must be excluded from disposal log")
            self.assertNotIn('DEL-001', tracks, "DELETED drums must be excluded from disposal log")
            self.assertNotIn('ZERO-001', tracks, "0 lb drums must be excluded from disposal log")
            self.assertNotIn('KEPT-001', tracks, "Containers still in VPI must not be logged as disposed")

            # Verify accurate weights and conversions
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
            self.assertEqual(p_row['voc_ppm'], 50.0)
            self.assertAlmostEqual(p_row['voc_weight_product'], 1000.0, places=2)

    def test_self_healing_reconciliation(self):
        """If a drum previously dropped off and logged as disposed reappears on a later VPI upload, it is deleted from disposal log."""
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

            # Confirm it exists in vpi_disposal_log
            count = conn.execute("SELECT COUNT(*) FROM vpi_disposal_log WHERE track_no = 'RETURN-DRUM-99'").fetchone()[0]
            self.assertEqual(count, 1)

        # Upload a new VPI file that contains RETURN-DRUM-99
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

        # Confirm self-healing deleted RETURN-DRUM-99 from disposal log
        with get_db_connection() as conn:
            count = conn.execute("SELECT COUNT(*) FROM vpi_disposal_log WHERE track_no = 'RETURN-DRUM-99'").fetchone()[0]
            self.assertEqual(count, 0, "Reappearing drum must be automatically removed from vpi_disposal_log")

    def test_daily_metrics_and_permit_cap_rollup(self):
        """Test compute_daily_eod_metrics integration with VPI drums and put piles."""
        target_date = "2026-11-05"
        with get_db_connection() as conn:
            # 1. Bulk scale truck: 20 tons to Unit 35
            conn.execute("""
                INSERT INTO truck_logs (date_received, load_number, cell_location, net_weight, profile_number, measured_voc)
                VALUES (?, '1', '35-7', 40000.0, 'BULK-PROF', 20.0)
            """, (target_date,))

            # 2. VPI Disposals on target_date:
            # Drum: 2.5 tons (5000 lbs), 100 ppm VOC
            # Put Pile: 10.0 tons (20000 lbs), 50 ppm VOC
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

            # Bulk vs VPI breakdown
            self.assertEqual(metrics['u35_bulk_tons'], 20.0)
            self.assertEqual(metrics['u35_bulk_loads'], 1)
            self.assertEqual(metrics['vpi_drum_tons'], 2.5)
            self.assertEqual(metrics['vpi_drum_count'], 1)
            self.assertEqual(metrics['vpi_put_pile_tons'], 10.0)
            self.assertEqual(metrics['vpi_put_pile_count'], 1)
            self.assertEqual(metrics['vpi_total_est_tons'], 12.5)
            self.assertEqual(metrics['vpi_items_count'], 2)

            # Combined Unit 35 totals: 20.0 (bulk) + 12.5 (VPI) = 32.5 tons
            self.assertAlmostEqual(metrics['u35_tons'], 32.5, places=2)

            # Weighted VOC check:
            # Bulk: 20.0 tons * 20 ppm = 400
            # VPI Drum: 2.5 tons * 100 ppm = 250
            # VPI Pile: 10.0 tons * 50 ppm = 500
            # Total VOC prod = 1150 / 32.5 tons = ~35.38 ppm
            expected_weighted_voc = round(1150.0 / 32.5, 2)
            self.assertAlmostEqual(metrics['u35_weighted_voc_ppm'], expected_weighted_voc, places=2)

            # EOD Digest HTML output contains estimated breakdown
            subj, html, _ = build_eod_digest_html(target_date, metrics=metrics)
            self.assertIn("~12.50 t Est.", html)
            self.assertIn("1 drums", html)
            self.assertIn("1 piles", html)

    def test_batch_management_endpoints(self):
        """Test updating batch processed date and deleting a batch."""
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

        # Test batch details
        resp = self.client.get('/api/stu/vpi_disposals/batch_details/BATCH-EDIT-TEST')
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertEqual(data['total_items'], 2)

        # Test batch date update
        resp = self.client.post('/api/stu/vpi_disposals/update_date', json={
            'batch_id': 'BATCH-EDIT-TEST',
            'new_date': '2026-11-05'
        })
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.get_json()['success'])

        with get_db_connection() as conn:
            updated_date = conn.execute("SELECT processed_date FROM vpi_disposal_log WHERE batch_id = 'BATCH-EDIT-TEST' LIMIT 1").fetchone()[0]
            self.assertEqual(updated_date, '2026-11-05')

        # Test batch deletion (undo)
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
        target_date = "2026-11-05"
        with get_db_connection() as conn:
            # Add a bulk truck
            conn.execute("""
                INSERT INTO truck_logs (date_received, load_number, cell_location, net_weight, profile_number, measured_voc)
                VALUES (?, '1', '35-7', 40000.0, 'BULK-PROF', 25.0)
            """, (target_date,))
            # Add VPI Drum and Put Pile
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

        # 1. Test /reports page HTML rendering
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

        # 2. Test /export_daily_styled_excel
        resp_excel = self.client.get(f'/export_daily_styled_excel?date={target_date}')
        self.assertEqual(resp_excel.status_code, 200)
        self.assertIn('application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', resp_excel.content_type)

        wb = openpyxl.load_workbook(io.BytesIO(resp_excel.data))
        self.assertIn('Est. VPI Disposals', wb.sheetnames)
        self.assertIn('Profile Breakdown & Variance', wb.sheetnames)

        # Check Est. VPI Disposals sheet
        ws_vpi = wb['Est. VPI Disposals']
        self.assertEqual(ws_vpi['A2'].value, f"ESTIMATED VPI DRUM & PUT PILE LANDFILL DISPOSALS — {target_date}")
        tracks_in_sheet = [ws_vpi.cell(row=r, column=1).value for r in range(5, 5 + 2)]
        self.assertIn('T-EXP-D', tracks_in_sheet)
        self.assertIn('T-EXP-P', tracks_in_sheet)

        wb.close()


if __name__ == '__main__':
    unittest.main()
