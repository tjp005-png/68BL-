import io
import os
import tempfile
import unittest
from contextlib import closing

import openpyxl

from app import app, upgrade_db
from database import get_db_connection


class TestComplianceRangeSearch(unittest.TestCase):
    """Regression suite for Compliance Portal 'Records & Range Search' (/compliance?tab=search)."""

    @classmethod
    def setUpClass(cls):
        cls.tmp_dir = tempfile.TemporaryDirectory()
        cls.db_path = os.path.join(cls.tmp_dir.name, "test_compliance_search.db")

        import shared_state
        cls.prev_shared_db = shared_state.DB_PATH
        cls.prev_env_db = os.environ.get("DB_PATH")

        shared_state.DB_PATH = cls.db_path
        os.environ["DB_PATH"] = cls.db_path
        os.environ["TESTING"] = "true"
        app.config["TESTING"] = True
        upgrade_db()
        cls.client = app.test_client()
        cls._seed_fixture_data()

    @classmethod
    def tearDownClass(cls):
        import shared_state
        shared_state.DB_PATH = cls.prev_shared_db
        if cls.prev_env_db is None:
            os.environ.pop("DB_PATH", None)
        else:
            os.environ["DB_PATH"] = cls.prev_env_db
        try:
            cls.tmp_dir.cleanup()
        except Exception:
            pass

    @classmethod
    def _seed_fixture_data(cls):
        with closing(get_db_connection()) as conn:
            # Master Profiles + WVI
            conn.executemany(
                """
                INSERT OR REPLACE INTO profiles (
                    profile_number, generator, status, expiration_date, win_code,
                    waste_description, voc_percentage, federal_waste_code, state_waste_code,
                    ldr_required, ph_range, flash_point, treatment_recipe, is_user_modified
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
                """,
                [
                    ("CH1001", "ACME REFINING", "ACTIVE", "2027-06-30", "CBP", "Contaminated Soil", 20.0, "D008", "181", "Yes", "6-9", ">200F", "Direct U35"),
                    ("CH2002", "HERITAGE LIQUIDS", "ACTIVE", "2027-05-01", "CNOS", "Industrial Wash Water", 10.0, "D002", "132", "No", "7-8", ">200F", "Unit 31 Pond"),
                    ("CH3003", "SOLAR DRUM CORP", "ACTIVE", "2027-08-15", "CCS", "Lab Pack Solids", 120.0, "D008", "181", "Yes", "5-8", ">140F", "STU Cement"),
                    ("CH9999", "=HYPERLINK('http://evil')", "ACTIVE", "2027-01-01", "CBP", "Formula Test", 0.0, "", "", "No", "7", ">200F", "None"),
                ],
            )
            conn.execute(
                """
                INSERT OR REPLACE INTO profile_wvi (profile, voc_ppm, ldr, treatment_information, unloading_instructions)
                VALUES ('CH1001', 20.0, 'LDR Cert Required', 'Direct U35 placement', 'Tarped end-dump')
                """
            )

            # 1. Yellow / Scale Tickets (truck_logs)
            conn.executemany(
                """
                INSERT INTO truck_logs (
                    truck_id, profile_number, manifest_number, load_number,
                    net_weight, cell_location, grid_location, date_received,
                    test_status, sales_order, measured_voc, measured_ph, measured_flashpoint
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    # In-range U35 direct (20.0 t @ 40 ppm)
                    ("545101", "CH1001", "011111111JJK", "LD-1", 40000.0, "35-7", "54-H-14", "2026-11-10", "COMPLETED", "SO-100", 40.0, "7.1", ">200"),
                    # In-range U35 direct (10.0 t @ 10 ppm -> U35 weighted avg = (20*40 + 10*10)/30 = 30.0 ppm)
                    ("545102", "CH1001", "011111112JJK", "LD-2", 20000.0, "35-7", "54-H-15", "2026-11-12", "COMPLETED", "SO-100", 10.0, "7.4", ">200"),
                    # In-range U31 Liquid (15.0 t, CNOS)
                    ("545201", "CH2002", "022222222FLE", "LD-3", 30000.0, "31", "POND-2", "2026-11-12", "COMPLETED", "SO-200", 5.0, "7.0", ">200"),
                    # In-range STU inbound (12.0 t, CCS) — must NOT double-count into Permit U35!
                    ("545301", "CH3003", "033333333ABC", "LD-4", 24000.0, "34-STU", "BAY-2", "2026-11-14", "COMPLETED", "SO-300", 120.0, "6.5", ">140"),
                    # VOID ticket in-range (must be excluded by default; zero tons when included)
                    ("545999", "CH1001", "011111999JJK", "LD-V", 50000.0, "35-7", "54-H-14", "2026-11-15", "VOID", "SO-100", 200.0, "7.0", ">200"),
                    # Older ticket outside Nov window (for out-of-range detection!)
                    ("541005", "CH1001", "011110005OLD", "LD-OLD", 36000.0, "35-7", "52-A-01", "2026-06-05", "COMPLETED", "SO-OLD", 15.0, "7.2", ">200"),
                    # Formula-injection check ticket
                    ("545777", "CH9999", "099999999XYZ", "LD-F", 10000.0, "35-7", "54-H-20", "2026-11-16", "COMPLETED", "SO-F", 0.0, "7.0", ">200"),
                ],
            )

            # 2. Drums (drum_inventory + drum_receipt_history with 1 duplicate track_no)
            conn.execute(
                """
                INSERT INTO drum_inventory (
                    track_no, inb_prof, display_profile, manifest, job_id,
                    process_type, final_tag_code, weight, ph, voc_ppm, import_date, location, status
                ) VALUES ('DRM-1001', 'CH3003', 'CH3003', '033333333ABC', 'JOB-300', 'CCS', 'CCS', 400.0, '6.5', 110.0, '2026-11-14', 'DHSA-2', 'FINAL_CODED')
                """
            )
            # Duplicate track_no in history (must dedup) + unique historical drum
            conn.executemany(
                """
                INSERT INTO drum_receipt_history (
                    track_no, inb_prof, display_profile, manifest, job_id,
                    weight_lbs, received_date, process_type, ph, voc_ppm, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    ("DRM-1001", "CH3003", "CH3003", "033333333ABC", "JOB-300", 400.0, "2026-11-14", "CCS", "6.5", 110.0, "DISPOSED"),
                    ("DRM-1002", "CH3003", "CH3003", "033333334ABC", "JOB-301", 600.0, "2026-11-15", "CCS", "6.8", 95.0, "DISPOSED"),
                ],
            )

            # 3. STU-to-35 Disposal (vpi_disposal_log = 8.0 t -> counts in permit_u35_tons!)
            conn.execute(
                """
                INSERT INTO vpi_disposal_log (
                    batch_id, track_no, processed_date, upload_timestamp, inb_prof,
                    manifest, job_id, process_type, item_category, weight_lbs, weight_tons,
                    voc_ppm, last_location, vpi_filename
                ) VALUES ('VPI-B1', 'PP-2001', '2026-11-16', '2026-11-16 14:00:00', 'CH3003', '033333333ABC', 'JOB-300', 'CCS', 'PUT_PILE', 16000.0, 8.0, 45.0, '35-CELL-7', 'vpi_nov.xlsx')
                """
            )

            # 4. Scheduled Inbound Load (must NOT inflate actual received tonnage)
            conn.execute(
                """
                INSERT INTO daily_schedule (
                    schedule_date, profile_number, load_count, generator, routing_code,
                    sales_order, est_tons_per_load, voc_level
                ) VALUES ('2026-11-18', 'CH1001', 3, 'ACME REFINING', 'CBP', 'SO-100', 18.0, '20')
                """
            )

            # 5. Waste Acceptance Review
            conn.execute(
                """
                INSERT INTO waste_acceptance_log (
                    profile_number, status, assigned_to, notes, date_added, last_updated,
                    generator_requestor, is_archived, expiration_date, cp1_lab_number
                ) VALUES ('CH3003', 'Approved', 'TP', 'Verified LDR & VOC', '2026-11-13', '2026-11-13', 'SOLAR DRUM CORP', 0, '2027-08-15', 'LAB-901')
                """
            )
            conn.commit()

    def test_01_compliance_search_tab_renders_html(self):
        res = self.client.get("/compliance?tab=search")
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        self.assertIn('id="tabBtnSearch"', html)
        self.assertIn('id="panelSearch"', html)
        self.assertIn('id="compRecordDetailModal"', html)
        self.assertIn('href="/compliance?tab=search"', html)

    def test_02_range_search_all_sources_dedup_and_math(self):
        res = self.client.get("/api/compliance/search?start_date=2026-11-01&end_date=2026-11-30")
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertTrue(data["success"])
        s = data["summary"]

        # 5 active tickets in Nov (545999 VOID excluded, 541005 June excluded)
        self.assertEqual(s["source_counts"]["TICKET"], 5)
        # 2 drums total (DRM-1001 deduplicated between inventory & history + DRM-1002)
        self.assertEqual(s["source_counts"]["DRUM"], 2)
        self.assertEqual(s["source_counts"]["STU_DISPOSAL"], 1)
        self.assertEqual(s["source_counts"]["SCHEDULE"], 1)
        self.assertEqual(s["source_counts"]["WA_REVIEW"], 1)

        # Tonnage math:
        # U35 direct = 20.0 + 10.0 + 5.0 (CH9999) = 35.0 t
        # STU->35 disposal = 8.0 t -> Permit U35 = 43.0 t (STU inbound 12.0 t NOT double-counted!)
        self.assertAlmostEqual(s["u35_direct_tons"], 35.0, places=2)
        self.assertAlmostEqual(s["stu_to_35_tons"], 8.0, places=2)
        self.assertAlmostEqual(s["permit_u35_tons"], 43.0, places=2)
        self.assertAlmostEqual(s["stu_inbound_tons"], 12.0, places=2)
        self.assertAlmostEqual(s["u31_tons"], 15.0, places=2)
        self.assertAlmostEqual(s["drum_tons"], 0.5, places=2)  # (400 + 600) / 2000 = 0.5 t
        # Scheduled est tons kept strictly separate (3 * 18 = 54.0 t)
        self.assertEqual(s["scheduled_loads"], 3)
        self.assertAlmostEqual(s["scheduled_est_tons"], 54.0, places=2)

        # U35 Weighted VOC across CH1001 (20t@40, 10t@10) + CH9999 (5t@0) = 900 / 35 = 25.71 ppm
        self.assertAlmostEqual(s["u35_weighted_voc_ppm"], round(900.0 / 35.0, 2), places=2)
        self.assertAlmostEqual(s["max_voc_ppm"], 120.0, places=2)

    def test_03_filter_by_profile_manifest_ticket_win_and_batch_paste(self):
        # 1. Filter by WIN code CNOS
        r_win = self.client.get("/api/compliance/search?start_date=2026-11-01&end_date=2026-11-30&win_code=CNOS").get_json()
        self.assertEqual(r_win["summary"]["total_records"], 1)
        self.assertEqual(r_win["records"][0]["ticket_or_track"], "545201")
        self.assertEqual(r_win["records"][0]["win_code"], "CNOS")

        # 2. Filter by Weight Ticket #
        r_tkt = self.client.get("/api/compliance/search?start_date=2026-11-01&end_date=2026-11-30&ticket=545102").get_json()
        self.assertEqual(r_tkt["summary"]["total_records"], 1)
        self.assertEqual(r_tkt["records"][0]["manifest_number"], "011111112JJK")

        # 3. Filter by Manifest # across multiple sources (ticket + drum + STU disposal all share 033333333ABC!)
        r_man = self.client.get("/api/compliance/search?start_date=2026-11-01&end_date=2026-11-30&manifest=033333333ABC").get_json()
        src_types = {r["source_type"] for r in r_man["records"]}
        self.assertEqual(src_types, {"TICKET", "DRUM", "STU_DISPOSAL"})

        # 4. Pasted comma-separated batch ID list in omni-search
        r_batch = self.client.get("/api/compliance/search?start_date=2026-11-01&end_date=2026-11-30&q=545101,+545201").get_json()
        tkts = {r["ticket_or_track"] for r in r_batch["records"]}
        self.assertEqual(tkts, {"545101", "545201"})

        # 5. Profile filter + Unit 35 weighted VOC check (CH1001 only -> (20*40 + 10*10)/30 = 30.0 ppm)
        r_prof = self.client.get("/api/compliance/search?start_date=2026-11-01&end_date=2026-11-30&profile=CH1001&sources=TICKET").get_json()
        self.assertEqual(r_prof["summary"]["total_records"], 2)
        self.assertAlmostEqual(r_prof["summary"]["u35_weighted_voc_ppm"], 30.0, places=2)

    def test_04_void_toggle_and_out_of_range_hint(self):
        # Searching older June ticket inside Nov window gives 0 in-range + 1 out-of-range hint
        r_oor = self.client.get("/api/compliance/search?start_date=2026-11-01&end_date=2026-11-30&ticket=541005").get_json()
        self.assertEqual(r_oor["summary"]["total_records"], 0)
        self.assertEqual(r_oor["out_of_range"]["count"], 1)
        self.assertEqual(r_oor["out_of_range"]["min_date"], "2026-06-05")

        # Expanding to All Dates finds it immediately
        r_all = self.client.get("/api/compliance/search?all_dates=1&ticket=541005").get_json()
        self.assertEqual(r_all["summary"]["total_records"], 1)
        self.assertEqual(r_all["records"][0]["date"], "2026-06-05")

        # VOID ticket 545999 excluded by default, included when include_void=1 without adding tonnage
        r_no_void = self.client.get("/api/compliance/search?start_date=2026-11-01&end_date=2026-11-30&ticket=545999").get_json()
        self.assertEqual(r_no_void["summary"]["total_records"], 0)

        r_with_void = self.client.get("/api/compliance/search?start_date=2026-11-01&end_date=2026-11-30&ticket=545999&include_void=1").get_json()
        self.assertEqual(r_with_void["summary"]["total_records"], 1)
        self.assertTrue(r_with_void["records"][0]["is_void_or_rejected"])
        self.assertEqual(r_with_void["summary"]["void_rejected_count"], 1)
        self.assertAlmostEqual(r_with_void["summary"]["u35_direct_tons"], 0.0, places=2)

    def test_05_record_detail_modal_traceability(self):
        # Fetch ticket 545301 ID (shares manifest 033333333ABC with drum & STU disposal)
        r_man = self.client.get("/api/compliance/search?all_dates=1&ticket=545301&sources=TICKET").get_json()
        tid = r_man["records"][0]["record_id"]

        res = self.client.get(f"/api/compliance/search/detail?source=TICKET&id={tid}")
        self.assertEqual(res.status_code, 200)
        detail = res.get_json()
        self.assertTrue(detail["success"])
        self.assertEqual(detail["profile_spec"]["profile_number"], "CH3003")
        self.assertEqual(detail["profile_spec"]["win_code"], "CCS")
        linked_sources = {lr["source_type"] for lr in detail["linked_records"]}
        self.assertIn("DRUM", linked_sources)
        self.assertIn("STU_DISPOSAL", linked_sources)
        self.assertTrue(any("/yellow_entry?date=2026-11-14" in lnk["url"] for lnk in detail["deep_links"]))

    def test_06_excel_4_sheet_and_csv_exports(self):
        # Excel workbook export
        res_xl = self.client.get("/api/compliance/search/export_excel?start_date=2026-11-01&end_date=2026-11-30")
        self.assertEqual(res_xl.status_code, 200)
        self.assertIn("spreadsheetml", res_xl.headers.get("Content-Type", ""))
        wb = openpyxl.load_workbook(io.BytesIO(res_xl.data))
        self.assertEqual(wb.sheetnames, ["Summary & KPIs", "By Profile & WIN", "Daily Rollup", "Detailed Records"])
        # Verify formula neutralization on CH9999 generator cell in Detailed Records
        ws_det = wb["Detailed Records"]
        gen_vals = [ws_det.cell(row=r, column=7).value for r in range(3, ws_det.max_row + 1)]
        self.assertTrue(any(isinstance(v, str) and v.startswith("'=HYPERLINK") for v in gen_vals))

        # CSV export across all 3 views
        for vm, expected_hdr in (("records", "Ticket / Track #"), ("profiles", "Profile #"), ("daily", "Permit U35 Total")):
            res_csv = self.client.get(f"/api/compliance/search/export_csv?start_date=2026-11-01&end_date=2026-11-30&view={vm}")
            self.assertEqual(res_csv.status_code, 200)
            txt = res_csv.data.decode("utf-8-sig")
            self.assertIn(expected_hdr, txt)

    def test_07_vpi_report_dedup_unreleased_piles_and_schedule_parity(self):
        with closing(get_db_connection()) as conn:
            # Official Tonnage Report row on 2026-11-16 (same date as existing VPI-B1 8.0 t -> must supersede VPI-B1!)
            conn.execute(
                """
                INSERT INTO vpi_disposal_log (
                    batch_id, track_no, processed_date, upload_timestamp, inb_prof,
                    manifest, job_id, process_type, item_category, weight_lbs, weight_tons,
                    voc_ppm, last_location, vpi_filename
                ) VALUES ('TONNAGE-REPORT-2026', 'STU-DRUMS-2026-11-16', '2026-11-16', '2026-11-17 08:00:00', 'STU-DRUMS', '', '', 'STU->35', 'TONNAGE_REPORT', 37000.0, 18.5, 0.0, 'WMU 35', 'BUTTONWILLOW 2026 Tonnage Report.xlsx')
                """
            )
            # Unreleased PENDING_LAB put pile on WMU 34 pad (25.0 t -> must classify as STU, NOT inflate permit_u35_tons!)
            conn.execute(
                """
                INSERT INTO stu_put_piles (
                    pad_name, slot_code, batch_number, batch_label, operator_initials,
                    track_no, weight_tons, manifests_json, waste_codes, status,
                    is_active_on_pad, created_at
                ) VALUES ('WMU 34', 'S-1', 'B-PEND', 'B-PEND-1', 'TP', 'PP-PEND-99', 25.0, '["033333333ABC"]', 'D008', 'PENDING_LAB', 1, '2026-11-17 10:00:00')
                """
            )
            # CHDRUMLOAD scheduled row with routing CBP -> must classify as DRUM (NOT U35!)
            conn.execute(
                """
                INSERT INTO daily_schedule (
                    schedule_date, profile_number, load_count, generator, routing_code, est_tons_per_load
                ) VALUES ('2026-11-19', 'CHDRUMLOAD', 2, 'CHES', 'CBP', NULL)
                """
            )
            conn.commit()

        # Full Nov range search: STU->35 uses official 18.5 t (NOT 18.5 + 8.0 + 25.0 = 51.5 t!)
        r_full = self.client.get("/api/compliance/search?start_date=2026-11-01&end_date=2026-11-30").get_json()
        s = r_full["summary"]
        self.assertAlmostEqual(s["stu_to_35_tons"], 18.5, places=2)
        self.assertAlmostEqual(s["permit_u35_tons"], 35.0 + 18.5, places=2)

        # Unreleased put pile appears as unit_bucket='STU', NOT 'STU_TO_35'
        pend_rows = [r for r in r_full["records"] if r["ticket_or_track"] == "PP-PEND-99"]
        self.assertEqual(len(pend_rows), 1)
        self.assertEqual(pend_rows[0]["unit_bucket"], "STU")

        # Targeted manifest lookup STILL surfaces VPI-B1 (033333333ABC) for traceability!
        r_man = self.client.get("/api/compliance/search?start_date=2026-11-01&end_date=2026-11-30&manifest=033333333ABC").get_json()
        tracks_man = {r["ticket_or_track"] for r in r_man["records"]}
        self.assertIn("PP-2001", tracks_man)

        # CHDRUMLOAD schedule row classifies as DRUM, not U35
        drum_sched = [r for r in r_full["records"] if r["source_type"] == "SCHEDULE" and r["profile_number"] == "CHDRUMLOAD"]
        self.assertEqual(len(drum_sched), 1)
        self.assertEqual(drum_sched[0]["unit_bucket"], "DRUM")


if __name__ == "__main__":
    unittest.main()
