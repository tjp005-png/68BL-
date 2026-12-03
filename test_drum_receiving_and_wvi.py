"""
Comprehensive isolated test suite for:
  1. Migration #21 (Drum WVI columns on profiles + label metadata on drum_inventory)
  2. Official Buttonwillow 4-Sheet Drum WVI (BLWVI) Template Engine
  3. D80L Visual-Only rule + Lab Bench Sheet Section 4 (1-in-10 CNIA & D80L reference)
  4. Multi-Manifest Landscape Waste Receiving Reports PDF (INTER safety, Page-1 checklists,
     Sample # ordering, smart stamps, multi-page pagination, Lab/VPI reprint auto-fill, ZIP bundling)
  5. Waste Acceptance Drum WVI Builder, WINWeb Sync Toggle & Batch Export APIs
"""
import io
import json
import os
import sqlite3
import tempfile
import unittest
import zipfile

import pdfplumber

# Configure isolated temp DB before importing app
_TMP_DIR = tempfile.mkdtemp(prefix="drum_rr_wvi_test_")
_TMP_DB = os.path.join(_TMP_DIR, "test_rr_wvi.db")
os.environ["DB_PATH"] = _TMP_DB
os.environ["TESTING"] = "1"

import database
import migrations
import stu_services
import drum_wvi_templates
import receiving_report_pdf
from app import app as flask_app


def _extract_pdf_pages_text(pdf_bytes):
    pages = []
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        for p in pdf.pages:
            pages.append(p.extract_text() or "")
    return pages


class TestDrumReceivingAndWvi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        database.DB_PATH = _TMP_DB
        migrations.upgrade_db()
        cls.client = flask_app.test_client()

        with sqlite3.connect(_TMP_DB) as conn:
            conn.row_factory = sqlite3.Row
            # Seed realistic profiles across all test scenarios
            seed_profiles = [
                # 1. Expired profile -> triggers CP-1 / Recert (BOTH stamps)
                ("2462853", "SAIA TRUCKING", "EXPIRED", "2026-11-18", "ABSORBENTS W/ DIESEL", 31.0, "CNO", "133120", "3-12", "Solid", "No", "352", "", "NON-RCRA SOLID", "CAR000075440", "Containerized"),
                # 2. Active high-VOC profile (isolated from OneDrive Excel) -> FP / VOC (COC stamp only), ASSUMED CURRENT in WINWeb!
                ("TESTACT888", "WALMART", "ACTIVE", "2027-11-03", "DRAINED OIL FILTERS", 278.0, "CBP", "134067", "3-12", "Solid", "No", "223", "", "NON-RCRA OIL FILTERS", "CAL000381924", "Containerized"),
                # 3. Active known profile referenced inside CHINTER (Orig: 1505988) -> MUST STILL GO TO PAGE 1 MANUAL WINWEB!
                ("1505988", "CHEVRON REFINERY", "ACTIVE", "2027-09-15", "OILY RAGS & DEBRIS", 40.0, "CBP", "133900", "3-12", "Solid", "No", "352", "", "NON-RCRA SOLIDS", "CAD000123456", "Containerized"),
                # 4. Asbestos (CNIA) profile -> Visual only, back of packet, NO lab stamp
                ("BL-CNIA", "PACIFIC ABATEMENT", "ACTIVE", "2027-09-30", "ASBESTOS DEBRIS", 0.0, "CNIA", "", "", "Solid", "No", "151", "", "RQ NA2212 ASBESTOS", "CAC003198442", "Containerized"),
                # 5. D80L profile -> Visual only, back of packet, NO lab stamp
                ("2890111", "PACIFIC UTILITIES", "ACTIVE", "2027-08-20", "INERT DEBRIS D80L", 0.0, "D80L", "", "7", "Solid", "No", "181", "", "NON-RCRA D80L DEBRIS", "CAL000999888", "Containerized"),
                # 6. RCRA Liquid CCSS profile -> for Drum WVI template testing
                ("3100555", "ACME CHEMICALS", "ACTIVE", "2027-12-01", "CAUSTIC RINSE WATER", 120.0, "CCSS", "134500", "13.0", "Liquid", "Yes", "122", "D002", "UN1760 CORROSIVE LIQUID", "CAD987654321", "Containerized"),
            ]
            for sp in seed_profiles:
                conn.execute("""
                    INSERT INTO profiles (
                        profile_number, generator, status, expiration_date, waste_description,
                        voc_percentage, win_code, lab_number, ph_range, physical_appearance,
                        free_liquids, state_waste_code, federal_waste_code, dot_description,
                        epa_id, shipping_container_type
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, sp)
            conn.commit()

    def test_01_migration_columns_and_index(self):
        # Running upgrade_db again must be strictly idempotent
        migrations.upgrade_db()
        with sqlite3.connect(_TMP_DB) as conn:
            p_cols = {r[1] for r in conn.execute("PRAGMA table_info(profiles)").fetchall()}
            d_cols = {r[1] for r in conn.execute("PRAGMA table_info(drum_inventory)").fetchall()}
            idx_names = {r[1] for r in conn.execute("PRAGMA index_list(profiles)").fetchall()}

        for col in ("drum_wvi_text", "drum_wvi_template_key", "drum_wvi_winweb_synced", "drum_wvi_synced_at", "drum_wvi_special_flags"):
            self.assertIn(col, p_cols)
        for col in ("manifest_line", "container_size", "display_profile", "raw_profile", "is_inter"):
            self.assertIn(col, d_cols)
        self.assertIn("idx_profiles_drum_wvi_sync", idx_names)

    def test_02_drum_wvi_template_catalog_and_recommender(self):
        cat = drum_wvi_templates.get_drum_wvi_catalog()
        self.assertEqual(len(cat["categories"]), 4)
        self.assertGreaterEqual(len(cat["templates"]), 60)
        self.assertEqual(len(cat["special_flags"]), 2)

        # Smart template recommendations across all 4 sheets & specialty keywords
        self.assertEqual(drum_wvi_templates.recommend_drum_wvi_template({"win_code": "CBPS", "ph_range": "7"}), "nrl_cbps_ph7_neutral")
        self.assertEqual(drum_wvi_templates.recommend_drum_wvi_template({"win_code": "CBP", "ph_range": "7"}), "nrs_cbp_ph7_neutral")
        self.assertEqual(drum_wvi_templates.recommend_drum_wvi_template({"win_code": "CBP", "ph_range": "3-12"}), "nrs_cbp_ph7_neutral")
        self.assertEqual(drum_wvi_templates.recommend_drum_wvi_template({"win_code": "CBP", "ph_range": "7.1-12.4"}), "nrs_cbp_ph_71_124_neutral")
        self.assertEqual(drum_wvi_templates.recommend_drum_wvi_template({"win_code": "CCSS", "ph_range": "13.0"}), "rl_ccss_ph_gt125_d002")
        self.assertEqual(drum_wvi_templates.recommend_drum_wvi_template({"win_code": "CCSM", "waste_description": "ELECTRONIC SCRAP"}), "rs_ccsm_electronics")
        self.assertEqual(drum_wvi_templates.recommend_drum_wvi_template({"win_code": "CBPR", "waste_description": "SOIL CHARACTERISTIC"}), "rs_cbpr_soil_char")
        self.assertEqual(drum_wvi_templates.recommend_drum_wvi_template({"win_code": "CCSF", "physical_appearance": "Solid"}), "rs_ccsf_ph7")
        self.assertEqual(drum_wvi_templates.recommend_drum_wvi_template({"win_code": "CNIA", "state_waste_code": "151"}), "nrs_asbestos_151")
        self.assertEqual(drum_wvi_templates.recommend_drum_wvi_template({"win_code": "D80L"}), "nrs_d80l_visual")
        self.assertEqual(drum_wvi_templates.recommend_drum_wvi_template({"win_code": "CBP", "waste_description": "KMNO4 OXIDIZER"}), "nrs_cbp_kmno4")
        self.assertEqual(drum_wvi_templates.recommend_drum_wvi_template({"win_code": "CBP", "waste_description": "APHIS FOREIGN SOILS"}), "nrs_cbp_aphis")

        # Placeholder rendering + both Special Instructions toggles
        rendered = drum_wvi_templates.render_drum_wvi_text(
            "nrs_cbp_ph7_neutral",
            exp_date="2027-11-03",
            voc=278.4,
            cp1_lab="134067",
            special_flags=["wa_hold", "cp1_next_shipment"],
        )
        self.assertIn("Exp 11/03/2027", rendered)
        self.assertIn("VOC: 278.", rendered)
        self.assertIn("CP-1: 134067", rendered)
        self.assertIn("DO NOT RELEASE, DO NOT FINAL CODE UNTIL W.A. APPROVAL!!", rendered)
        self.assertIn("RUN CP-1 + VOC ON NEXT SHIPMENT", rendered)

    def test_03_d80l_visual_only_and_bench_sheet_section4(self):
        # Mix of: 1 expired CP-1, 3 FP/VOC, 28 Asbestos CNIA, 4 D80L Visual Only
        raw_drums = [
            {"drum_id": "A00CP101", "profile": "2462853", "raw_profile": "2462853", "display_profile": "2462853", "manifest": "010003973SKS", "manifest_line": "1", "container_size": "55 DM", "waste_code": "CNO"},
            {"drum_id": "A00FP001", "profile": "TESTACT888", "raw_profile": "TESTACT888", "display_profile": "TESTACT888", "manifest": "009975124SKS", "manifest_line": "1", "container_size": "55 DM", "waste_code": "CBP"},
            {"drum_id": "A00FP002", "profile": "TESTACT888", "raw_profile": "TESTACT888", "display_profile": "TESTACT888", "manifest": "009975124SKS", "manifest_line": "1", "container_size": "55 DM", "waste_code": "CBP"},
        ]
        # 28 CNIA asbestos drums -> ceil(28/10) = 3 bench sheet reference rows!
        for i in range(1, 29):
            raw_drums.append({
                "drum_id": f"A00ASB{i:02d}", "profile": "BL-CNIA", "raw_profile": "BL-CNIA", "display_profile": "BL-CNIA",
                "manifest": "022297244FLE", "manifest_line": "1", "container_size": "55 DM", "waste_code": "CNIA", "is_asbestos": True,
            })
        # 4 D80L drums -> ceil(4/10) = 1 bench sheet reference row, NEVER sampled!
        for i in range(1, 5):
            raw_drums.append({
                "drum_id": f"A00D80{i:02d}", "profile": "2890111", "raw_profile": "2890111", "display_profile": "2890111",
                "manifest": "022299999FLE", "manifest_line": "1", "container_size": "55 DM", "waste_code": "D80L",
            })

        with sqlite3.connect(_TMP_DB) as conn:
            conn.row_factory = sqlite3.Row
            picklist, total_samples = stu_services.process_drums(conn, raw_drums, commit_audit=False)

        # Only 2 physical samples (1 for 2462853, 1 for 2752819); 0 for CNIA, 0 for D80L!
        self.assertEqual(total_samples, 2)
        d80_rows = [r for r in picklist if r["profile"] == "2890111"]
        self.assertEqual(len(d80_rows), 4)
        self.assertTrue(all(r["is_sampled"] == "No" and r["is_d80l"] and r["sample_num"] == "VISUAL ONLY" for r in d80_rows))

        # Lab Bench Sheet Section 4 condensation: 3 CNIA rows + 1 D80L row = 4 total visual-only ref rows
        ref_rows = stu_services.build_visual_only_bench_rows(picklist)
        asb_refs = [r for r in ref_rows if r["waste_code"] == "CNIA"]
        d80_refs = [r for r in ref_rows if r["waste_code"] == "D80L"]
        self.assertEqual(len(asb_refs), 3)
        self.assertEqual(len(d80_refs), 1)
        self.assertEqual(asb_refs[0]["sample_num"], "ASB (1/28)")
        self.assertEqual(asb_refs[2]["sample_num"], "ASB (3/28)")
        self.assertEqual(d80_refs[0]["sample_num"], "D80L (1/4)")

        # Render Lab Bench Sheet PDF and confirm Section 4 text is present
        bench_buf = io.BytesIO()
        stu_services.create_lab_sheet_pdf(bench_buf, "TEST_LOAD_01", picklist)
        bench_text = "\n".join(_extract_pdf_pages_text(bench_buf.getvalue()))
        self.assertIn("VISUAL ONLY", bench_text)
        self.assertIn("A00ASB01", bench_text)
        self.assertIn("(1/28)", bench_text)
        self.assertIn("(3/28)", bench_text)
        self.assertNotIn("(4/28)", bench_text)
        self.assertIn("A00D8001", bench_text)
        self.assertIn("(1/4)", bench_text)

    def test_04_receiving_reports_inter_safety_ordering_stamps_and_reprint_autofill(self):
        job_id = "TESTLOAD_RR_01"
        picklist_input = [
            # Sample #2 (Active non-expired FP/VOC -> COC Stamp ONLY, ASSUMED CURRENT in WINWeb!)
            {"drum_id": "A00RR_FP1", "profile": "TESTACT888", "raw_profile": "TESTACT888", "display_profile": "TESTACT888",
             "manifest": "009975124SKS", "manifest_line": "1", "container_size": "55 DM", "waste_code": "CBP",
             "is_sampled": "Yes", "sample_num": "#2", "voc_testing_trigger": "Fingerprint / VOC Test"},
            {"drum_id": "A00RR_FP2", "profile": "TESTACT888", "raw_profile": "TESTACT888", "display_profile": "TESTACT888",
             "manifest": "009975124SKS", "manifest_line": "1", "container_size": "55 DM", "waste_code": "CBP",
             "is_sampled": "No", "sample_num": "", "voc_testing_trigger": "FingerPrint"},
            # Sample #1 (CP-1 / Recert -> BOTH Stamps; intentionally placed AFTER #2 in input to test sorting!)
            {"drum_id": "A00RR_CP1", "profile": "2462853", "raw_profile": "2462853", "display_profile": "2462853",
             "manifest": "010003973SKS", "manifest_line": "1", "container_size": "55 DM", "waste_code": "CNO",
             "is_sampled": "Yes", "sample_num": "#1", "voc_testing_trigger": "EXPIRED PROFILE RECERT / VOC (CP: ________)"},
            # INTER batch referencing KNOWN profile 1505988 -> MUST GO TO PAGE 1 MANUAL WINWEB LIST!
            {"drum_id": "A00RR_INT1", "profile": "1505988", "raw_profile": "CHINTER", "display_profile": "CHINTER (Orig: 1505988)",
             "is_inter": True, "manifest": "010404127SKS", "manifest_line": "1", "container_size": "55 DM", "waste_code": "CBP",
             "is_sampled": "Yes", "sample_num": "#3", "voc_testing_trigger": "FingerPrint"},
            # NOT FOUND profile -> MUST GO TO PAGE 1 MANUAL WINWEB LIST!
            {"drum_id": "A00RR_NF1", "profile": "9998887", "raw_profile": "9998887", "display_profile": "9998887",
             "manifest": "010499999SKS", "manifest_line": "1", "container_size": "55 DM", "waste_code": "CBP",
             "is_sampled": "Yes", "sample_num": "#4", "voc_testing_trigger": "NEW PROFILE CP1 / VOC"},
            # Asbestos CNIA (22 drums to test multi-sheet pagination cleanly!) -> Back of packet, NO lab stamp
            *[
                {"drum_id": f"A00RR_ASB{i:02d}", "profile": "BL-CNIA", "raw_profile": "BL-CNIA", "display_profile": "BL-CNIA",
                 "manifest": "022297244FLE", "manifest_line": "1", "container_size": "55 DM", "waste_code": "CNIA",
                 "is_asbestos": True, "is_sampled": "No", "sample_num": "ASBESTOS", "voc_testing_trigger": "ASBESTOS - DO NOT SAMPLE"}
                for i in range(1, 23)
            ],
            # D80L Visual Only -> Back of packet, NO lab stamp
            {"drum_id": "A00RR_D801", "profile": "2890111", "raw_profile": "2890111", "display_profile": "2890111",
             "manifest": "022299999FLE", "manifest_line": "1", "container_size": "55 DM", "waste_code": "D80L",
             "is_d80l": True, "is_sampled": "No", "sample_num": "VISUAL ONLY", "voc_testing_trigger": "D80L - VISUAL ONLY (NO SAMPLE)"},
        ]

        # Seed drum_inventory & drum_lab_queue as /generate_sampling_packet does
        with sqlite3.connect(_TMP_DB) as conn:
            conn.row_factory = sqlite3.Row
            for d in picklist_input:
                conn.execute("""
                    INSERT INTO drum_inventory (
                        track_no, inb_prof, manifest, process_type, weight, ph, age, voc_ppm, voc_weight,
                        import_date, job_id, status, manifest_line, container_size, display_profile, raw_profile, is_inter
                    ) VALUES (?, ?, ?, 'PENDING SAMPLING', 0, 0, 0, 0, 0, '2026-11-20', ?, 'PLANT RECEIVED', ?, ?, ?, ?, ?)
                """, (
                    d["drum_id"], d["profile"], d["manifest"], job_id,
                    d["manifest_line"], d["container_size"], d["display_profile"], d["raw_profile"],
                    1 if d.get("is_inter") else 0,
                ))
                if d["is_sampled"] == "Yes":
                    conn.execute("""
                        INSERT INTO drum_lab_queue (job_id, drum_id, profile, manifest, tests_required, status, sample_num, waste_code)
                        VALUES (?, ?, ?, ?, ?, 'PENDING', ?, ?)
                    """, (job_id, d["drum_id"], d["profile"], d["manifest"], d["voc_testing_trigger"], d["sample_num"], d["waste_code"]))
            conn.commit()

            rr_data = receiving_report_pdf.build_load_receiving_reports_data(conn, job_id, picklist_data=picklist_input)

        # Verify strict INTER routing to Page 1 Section A; New Profile 9998887 auto-builds from label with CP1_BOTH!
        manual_manifests = {m["manifest"] for m in rr_data["manual_winweb_list"]}
        self.assertEqual(manual_manifests, {"010404127SKS"})
        report_manifests = [r["manifest"] for r in rr_data["report_pages"]]
        self.assertNotIn("010404127SKS", report_manifests)
        self.assertIn("010499999SKS", report_manifests)

        # Verify Page Ordering: #1 (010003973SKS) -> #2 (009975124SKS) -> #4 NEW (010499999SKS) -> CNIA (022297244FLE) -> D80L (022299999FLE)
        self.assertEqual(report_manifests, ["010003973SKS", "009975124SKS", "010499999SKS", "022297244FLE", "022299999FLE"])

        # Verify Smart Stamp Modes
        stamp_by_manifest = {r["manifest"]: r["stamp_mode"] for r in rr_data["report_pages"]}
        self.assertEqual(stamp_by_manifest["010003973SKS"], "CP1_BOTH")
        self.assertEqual(stamp_by_manifest["009975124SKS"], "COC_ONLY")
        self.assertEqual(stamp_by_manifest["010499999SKS"], "CP1_BOTH")
        self.assertEqual(stamp_by_manifest["022297244FLE"], "NONE_ASBESTOS")
        self.assertEqual(stamp_by_manifest["022299999FLE"], "NONE_D80L")

        # Generate Arrival PDF via live route /stu/receiving_reports/<job_id>
        resp = self.client.get(f"/stu/receiving_reports/{job_id}")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.mimetype, "application/pdf")
        pages_text = _extract_pdf_pages_text(resp.data)

        # Page 1 Cover Sheet: Section A has CHINTER; Section B has EXPIRED 2462853 & NEW 9998887, NOT active TESTACT888!
        self.assertIn("SECTION A", pages_text[0])
        self.assertIn("CHINTER (Orig: 1505988)", pages_text[0])
        self.assertIn("9998887", pages_text[0])
        self.assertIn("SECTION B", pages_text[0])
        self.assertIn("2462853", pages_text[0])
        self.assertNotIn("TESTACT888", pages_text[0])

        # Page 2 (#1 CP-1/Recert, EXPIRED): BOTH stamps present + UPDATE WVI IN WINWEB flag!
        self.assertIn("010003973SKS", pages_text[1])
        self.assertIn("SAMPLE CHAIN OF CUSTODY STAMP", pages_text[1])
        self.assertIn("CP-1 ANALYTICAL LAB STAMP", pages_text[1])
        self.assertIn("UPDATE WVI IN WINWEB", pages_text[1])

        # Page 3 (#2 FP/VOC, ACTIVE): COC stamp present, NO CP-1 stamp, ASSUMED CURRENT in WINWeb!
        self.assertIn("009975124SKS", pages_text[2])
        self.assertIn("SAMPLE CHAIN OF CUSTODY STAMP", pages_text[2])
        self.assertNotIn("CP-1 ANALYTICAL LAB STAMP", pages_text[2])
        self.assertIn("CURRENT BLWVI (ACTIVE PROFILE)", pages_text[2])

        # Page 4 (#4 NEW PROFILE 9998887): Built from label with BOTH stamps + PROVISIONAL BLWVI + W.A. HOLD!
        self.assertIn("010499999SKS", pages_text[3])
        self.assertIn("SAMPLE CHAIN OF CUSTODY STAMP", pages_text[3])
        self.assertIn("CP-1 ANALYTICAL LAB STAMP", pages_text[3])
        self.assertIn("PROVISIONAL BLWVI", pages_text[3])

        # Asbestos (22 drums -> spans 2 sheets cleanly!) + D80L page: NO lab stamps!
        full_tail_text = "\n".join(pages_text[4:])
        self.assertIn("ASBESTOS (CNIA) — DO NOT OPEN", full_tail_text)
        self.assertIn("D80L — VISUAL INSPECTION ONLY", full_tail_text)
        self.assertNotIn("SAMPLE CHAIN OF CUSTODY STAMP", full_tail_text)
        self.assertNotIn("CP-1 ANALYTICAL LAB STAMP", full_tail_text)

        # Now populate Lab readings, VPI Weight & CP-1 Lab Stamp -> verify REPRINT AUTO-FILL!
        with sqlite3.connect(_TMP_DB) as conn:
            conn.execute("UPDATE drum_inventory SET weight = 415.0 WHERE track_no = 'A00RR_CP1'")
            conn.execute("""
                UPDATE drum_lab_queue
                SET ph_result = 7.4, voc_result = 22.0, flashpoint = '>140', sulfide = 'Neg', cyanide = 'Neg',
                    final_tag_code = 'LFBG', chemist = 'JP', status = 'COMPLETED'
                WHERE drum_id = 'A00RR_CP1'
            """)
            conn.execute("""
                INSERT INTO cp1_lab_stamps (
                    job_id, drum_id, profile_number, manifest_number, lab_no, texture, color,
                    ph_value, ph_dilution, ph_temp_c, spec_gravity, total_sulfides_ppm,
                    reactive_sulfides_ppm, voc_ppm, voc_by, reviewed_by, reviewed_date,
                    sampled_by, sampled_date, final_code, weight_lbs
                ) VALUES (?, 'A00RR_CP1', '2462853', '010003973SKS', '134999', 'Coarse', 'Dark Brown',
                          '7.4', '1:10', '21.0', '0.950', 'ND', 'ND', '22', 'JP', 'T. Pereira', '11/20/2026',
                          'C. Nino', '11/20/2026', 'LFBG', '415')
            """, (job_id,))
            conn.commit()

        reprint_resp = self.client.get(f"/stu/receiving_reports/{job_id}")
        self.assertEqual(reprint_resp.status_code, 200)
        reprint_pages = _extract_pdf_pages_text(reprint_resp.data)
        cp1_reprint_text = reprint_pages[1]
        for expected_val in ("134999", "LFBG", "415", "7.4", "22", "Coarse", "Dark Brown", "T. Pereira", "C. Nino"):
            self.assertIn(expected_val, cp1_reprint_text)

    def test_05_waste_acceptance_drum_wvi_apis_sync_and_batch_export(self):
        # 1. Fetch catalog
        r_cat = self.client.get("/api/drum_wvi/templates")
        self.assertEqual(r_cat.status_code, 200)
        cat_data = r_cat.get_json()
        self.assertEqual(len(cat_data["categories"]), 4)

        # 2. Active untouched profile (TESTACT888) -> ASSUMED CURRENT with WINWeb!
        r_get_act = self.client.get("/api/profile/TESTACT888/drum_wvi")
        self.assertEqual(r_get_act.status_code, 200)
        d_act = r_get_act.get_json()
        self.assertTrue(d_act["success"])
        self.assertTrue(d_act["drum_wvi_winweb_synced"])
        self.assertTrue(d_act["drum_wvi_assumed_current"])
        self.assertFalse(d_act["resolved_drum_wvi"]["needs_winweb_update"])

        # Expired untouched profile (2462853) -> NEEDS WINWEB UPDATE!
        r_get_exp = self.client.get("/api/profile/2462853/drum_wvi")
        self.assertEqual(r_get_exp.status_code, 200)
        d_exp = r_get_exp.get_json()
        self.assertFalse(d_exp["drum_wvi_winweb_synced"])
        self.assertFalse(d_exp["drum_wvi_assumed_current"])
        self.assertTrue(d_exp["resolved_drum_wvi"]["needs_winweb_update"])

        # 3. Editing & saving a custom BLWVI on Active TESTACT888 flags it for WINWeb paste until Mark Synced
        custom_blwvi = "BLWVI: Exp 11/03/2027. Sample: Scoop; Testing: Visual: OK; Color: Various; pH: 3-12; Sulfide: Neg; Cyanide: Neg; Free Liquids: No; LDR: None; Unloading: Landfill; Treatment: N/A, VOC: 278. CP-1: 134067. DO NOT RELEASE, DO NOT FINAL CODE UNTIL W.A. APPROVAL!!"
        r_save = self.client.post(
            "/api/profile/TESTACT888/drum_wvi",
            json={
                "drum_wvi_text": custom_blwvi,
                "drum_wvi_template_key": "nrs_cbp_ph7_neutral",
                "drum_wvi_special_flags": ["wa_hold"],
            },
        )
        self.assertEqual(r_save.status_code, 200)
        d_save = r_save.get_json()
        self.assertTrue(d_save["success"])
        self.assertEqual(d_save["drum_wvi_text"], custom_blwvi)
        self.assertFalse(d_save["drum_wvi_winweb_synced"])
        self.assertTrue(d_save["resolved_drum_wvi"]["needs_winweb_update"])

        # 4. Mark Synced to WINWeb -> immediately clears WVI update flag on future Receiving Reports!
        r_sync = self.client.post(
            "/api/profile/TESTACT888/drum_wvi/mark_synced",
            json={"synced": True},
        )
        self.assertEqual(r_sync.status_code, 200)
        d_sync = r_sync.get_json()
        self.assertTrue(d_sync["drum_wvi_winweb_synced"])
        self.assertFalse(d_sync["drum_wvi_assumed_current"])
        self.assertTrue(bool(d_sync["drum_wvi_synced_at"]))
        self.assertFalse(d_sync["resolved_drum_wvi"]["needs_winweb_update"])

        # Confirm Receiving Report for TESTLOAD_RR_01 shows VERIFIED BLWVI (SYNCED) on TESTACT888 & does NOT list it on Page 1 Section B!
        resp_after = self.client.get("/stu/receiving_reports/TESTLOAD_RR_01")
        pages_after = _extract_pdf_pages_text(resp_after.data)
        self.assertNotIn("TESTACT888", pages_after[0])
        self.assertIn("2462853", pages_after[0])
        page2_flat = " ".join(pages_after[2].split())
        self.assertIn("VERIFIED BLWVI (SYNCED WITH WINWEB)", page2_flat)
        self.assertIn("DO NOT RELEASE, DO NOT FINAL CODE UNTIL W.A. APPROVAL!!", page2_flat)
        self.assertIn("11/20/2026", page2_flat)

        # 5. Needs WINWeb Queue filtered by job_id & Batch Exports (.TXT and .CSV)
        r_q = self.client.get("/api/drum_wvi/needs_winweb_queue?job_id=TESTLOAD_RR_01&scope=recent_loads")
        self.assertEqual(r_q.status_code, 200)
        q_data = r_q.get_json()
        q_profs = {row["profile_number"] for row in q_data["rows"]}
        self.assertNotIn("TESTACT888", q_profs)  # Explicitly synced!
        self.assertNotIn("BL-CNIA", q_profs)     # Active non-expired -> assumed current!
        self.assertIn("2462853", q_profs)        # Expired -> needs WINWeb update!
        self.assertNotIn("1505988", q_profs)     # Excluded because it was INTER on this load!

        r_txt = self.client.get("/api/drum_wvi/export_batch?format=txt&job_id=TESTLOAD_RR_01&scope=recent_loads")
        self.assertEqual(r_txt.status_code, 200)
        txt_body = r_txt.data.decode("utf-8")
        self.assertIn("PROFILE: 2462853", txt_body)
        self.assertIn("BLWVI:", txt_body)

        r_csv = self.client.get("/api/drum_wvi/export_batch?format=csv&job_id=TESTLOAD_RR_01&scope=recent_loads")
        self.assertEqual(r_csv.status_code, 200)
        csv_body = r_csv.data.decode("utf-8-sig")
        self.assertIn("Profile Number,Generator,WIN Code", csv_body)
        self.assertIn("2462853", csv_body)

    def test_06_generate_sampling_packet_bundles_receiving_reports_zip(self):
        """Verify /generate_sampling_packet bundles ReceivingReports_<Load>.pdf & LabBenchSheet Section 4 in ZIP."""
        import routes_stu
        from reportlab.pdfgen import canvas as rl_canvas

        temp_dir = routes_stu._get_temp_uploads_dir()
        fake_pdf_name = "test_labels_bundle_check.pdf"
        fake_pdf_path = os.path.join(temp_dir, fake_pdf_name)
        buf = io.BytesIO()
        c = rl_canvas.Canvas(buf)
        c.drawString(72, 720, "MOCK LABEL PAGE")
        c.showPage()
        c.save()
        with open(fake_pdf_path, "wb") as f:
            f.write(buf.getvalue())

        selected_drums = [
            {
                "drum_id": "A00ZIP001", "profile": "TESTACT888", "raw_profile": "TESTACT888",
                "display_profile": "TESTACT888", "is_inter": False, "manifest": "009991111SKS",
                "manifest_line": "1", "container_size": "55 DM", "waste_code": "CBP",
                "is_asbestos": False, "is_d80l": False, "is_sampled": "Yes",
                "sample_num": "#1", "page_index": 0, "coord_x": 100, "coord_y": 700,
                "page_width": 612.0, "page_height": 792.0, "accumulation_date": "11/20/2026",
            },
            {
                "drum_id": "A00ZIP002", "profile": "2890111", "raw_profile": "2890111",
                "display_profile": "2890111", "is_inter": False, "manifest": "009992222SKS",
                "manifest_line": "1", "container_size": "55 DM", "waste_code": "D80L",
                "is_asbestos": False, "is_d80l": True, "is_sampled": "No",
                "sample_num": "VISUAL ONLY", "page_index": 0, "coord_x": 100, "coord_y": 650,
                "page_width": 612.0, "page_height": 792.0, "accumulation_date": "11/20/2026",
            },
            {
                "drum_id": "A00ZIP003", "profile": "1505988", "raw_profile": "CHINTER",
                "display_profile": "CHINTER (Orig: 1505988)", "is_inter": True,
                "manifest": "009993333SKS", "manifest_line": "1", "container_size": "55 DM",
                "waste_code": "CBP", "is_asbestos": False, "is_d80l": False, "is_sampled": "Yes",
                "sample_num": "#2", "page_index": 0, "coord_x": 100, "coord_y": 600,
                "page_width": 612.0, "page_height": 792.0, "accumulation_date": "11/20/2026",
            },
        ]

        resp = self.client.post(
            "/generate_sampling_packet",
            data={
                "pdf_filename": fake_pdf_name,
                "selected_drums": json.dumps(selected_drums),
                "load_number": "ZIPLOAD99",
            },
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.mimetype, "application/zip")

        with zipfile.ZipFile(io.BytesIO(resp.data)) as zf:
            names = set(zf.namelist())
            self.assertIn("Picklist_ZIPLOAD99.pdf", names)
            self.assertIn("LabBenchSheet_ZIPLOAD99.pdf", names)
            self.assertIn("ReceivingReports_ZIPLOAD99.pdf", names)
            self.assertIn("Data_ZIPLOAD99.xlsx", names)

            rr_pages = _extract_pdf_pages_text(zf.read("ReceivingReports_ZIPLOAD99.pdf"))
            self.assertGreaterEqual(len(rr_pages), 3)
            self.assertIn("CHINTER (Orig: 1505988)", rr_pages[0])  # Page 1 manual WINWeb list
            self.assertIn("009991111SKS", rr_pages[1])              # Sample #1
            self.assertIn("D80L — VISUAL INSPECTION ONLY", rr_pages[2])  # D80L at back

            bench_text = "\n".join(_extract_pdf_pages_text(zf.read("LabBenchSheet_ZIPLOAD99.pdf")))
            self.assertIn("A00ZIP002", bench_text)
            self.assertIn("(1/1)", bench_text)
            self.assertIn("Visual Only — D80L", bench_text)

        # Verify drum_inventory persisted manifest_line, container_size, raw_profile, is_inter
        with sqlite3.connect(_TMP_DB) as conn:
            conn.row_factory = sqlite3.Row
            inter_row = conn.execute("SELECT * FROM drum_inventory WHERE track_no = 'A00ZIP003'").fetchone()
            self.assertEqual(inter_row["is_inter"], 1)
            self.assertEqual(inter_row["raw_profile"], "CHINTER")
            self.assertEqual(inter_row["container_size"], "55 DM")
            self.assertEqual(inter_row["manifest_line"], "1")

    def test_07_many_samples_formatting_and_no_overlap(self):
        """Verify _format_sample_num_summary collapses ranges and renders Section A & header pill without overflow."""
        fmt = receiving_report_pdf._format_sample_num_summary
        self.assertEqual(fmt(["#1"]), "#1")
        self.assertEqual(fmt(["#1", "#2"], compact_header=False), "#1, #2")
        self.assertEqual(fmt(["#1", "#2"], compact_header=True), "#1-#2")
        self.assertEqual(fmt([f"#{i}" for i in range(1, 7)]), "#1-#6")
        self.assertEqual(fmt([f"#{i}" for i in range(1, 16)]), "#1-#15")
        self.assertEqual(fmt(["#1", "#2", "#3", "#5", "#7", "#8", "#9", "#10"]), "#1-#3, #5, #7-#10")
        self.assertEqual(
            fmt(["#1", "#3", "#5", "#7", "#9", "#11", "#13", "#15"], compact_header=False),
            "#1, #3, #5, #7, #9, #11, #13, #15",
        )
        self.assertEqual(
            fmt(["#1", "#3", "#5", "#7", "#9", "#11", "#13", "#15"], compact_header=True),
            "#1-#15 (8)",
        )

        # Build a realistic multi-sample load matching the 52-drum CBP-INTER manifest + 60-drum non-contiguous + 52-drum BL profile
        picklist = []
        # 1. 52 drums CBP-INTER with 6 contiguous samples (#1..#6)
        for i in range(52):
            picklist.append({
                "drum_id": f"A00Y2K{i:02d}",
                "manifest": "022297263FLE",
                "manifest_line": "1",
                "profile": "CBP-INTER",
                "raw_profile": "CBP-INTER",
                "display_profile": "CBP-INTER",
                "is_inter": True,
                "is_asbestos": False,
                "is_d80l": False,
                "container_size": "55 DM",
                "waste_code": "CBP",
                "is_sampled": "Yes" if i < 6 else "No",
                "sample_num": f"#{i + 1}" if i < 6 else "",
                "voc_testing_trigger": "FP / VOC",
            })
        # 2. 60 drums CHINTER with 8 non-contiguous samples (#1, #3, #5, #7, #9, #11, #13, #15)
        non_contig = [1, 3, 5, 7, 9, 11, 13, 15]
        for i in range(60):
            s_label = f"#{non_contig[i]}" if i < len(non_contig) else ""
            picklist.append({
                "drum_id": f"A00Y3M{i:02d}",
                "manifest": "022297264FLE",
                "manifest_line": "1",
                "profile": "CHINTER",
                "raw_profile": "CHINTER",
                "display_profile": "CHINTER",
                "is_inter": True,
                "is_asbestos": False,
                "is_d80l": False,
                "container_size": "55 DM",
                "waste_code": "CBP",
                "is_sampled": "Yes" if s_label else "No",
                "sample_num": s_label,
                "voc_testing_trigger": "FP / VOC",
            })
        # 3. 52 drums known BL profile (TESTACT888) with 6 contiguous samples (#1..#6)
        for i in range(52):
            picklist.append({
                "drum_id": f"A00BL52_{i:02d}",
                "manifest": "022297265FLE",
                "manifest_line": "1",
                "profile": "TESTACT888",
                "raw_profile": "TESTACT888",
                "display_profile": "TESTACT888",
                "is_inter": False,
                "is_asbestos": False,
                "is_d80l": False,
                "container_size": "55 DM",
                "waste_code": "CBP",
                "is_sampled": "Yes" if i < 6 else "No",
                "sample_num": f"#{i + 1}" if i < 6 else "",
                "voc_testing_trigger": "Fingerprint / VOC Test",
            })

        with sqlite3.connect(_TMP_DB) as conn:
            conn.row_factory = sqlite3.Row
            rr_data = receiving_report_pdf.build_load_receiving_reports_data(conn, "MANYSAMPLES01", picklist_data=picklist)

        self.assertEqual(len(rr_data["manual_winweb_list"]), 2)
        self.assertEqual(rr_data["manual_winweb_list"][0]["sample_num"], "#1-#6")
        self.assertEqual(rr_data["manual_winweb_list"][1]["sample_num"], "#1, #3, #5, #7, #9, #11, #13, #15")
        self.assertEqual(rr_data["report_pages"][0]["right_badge"]["text"], "#1-#6")

        pdf_buf = io.BytesIO()
        receiving_report_pdf.generate_receiving_reports_pdf(pdf_buf, rr_data)
        pages = _extract_pdf_pages_text(pdf_buf.getvalue())
        self.assertIn("#1-#6", pages[0])
        self.assertIn("#1, #3, #5, #7, #9,", pages[0])
        self.assertIn("#11, #13, #15", pages[0])
        self.assertIn("#1-#6", pages[1])

    def test_08_vpi_weight_and_received_date_persist_in_profile_history(self):
        """Verify VPI upload updates drum weights, keeps original arrival date, preserves RR metadata, and retains disposed history."""
        import pandas as pd
        import routes_stu

        temp_dir = routes_stu._get_temp_uploads_dir()
        fake_pdf_name = "test_hist_bundle.pdf"
        from reportlab.pdfgen import canvas as rl_canvas
        pdf_buf = io.BytesIO()
        c = rl_canvas.Canvas(pdf_buf)
        c.drawString(72, 720, "MOCK")
        c.showPage()
        c.save()
        with open(os.path.join(temp_dir, fake_pdf_name), "wb") as f:
            f.write(pdf_buf.getvalue())

        # Step 1: Scan arrival packet on a 2-drum load with job_id carrying arrival date 11/17/2026
        drums_pkt = [
            {
                "drum_id": "A00HIST01", "profile": "TESTACT888", "raw_profile": "CBP-INTER",
                "display_profile": "CBP-INTER (Orig: TESTACT888)", "is_inter": True,
                "manifest": "010099988SKS", "manifest_line": "2", "container_size": "85 DM",
                "waste_code": "CBP", "is_asbestos": False, "is_d80l": False,
                "is_sampled": "Yes", "sample_num": "#1", "page_index": 0,
                "coord_x": 100, "coord_y": 700, "page_width": 612.0, "page_height": 792.0,
            },
            {
                "drum_id": "A00HIST02", "profile": "TESTACT888", "raw_profile": "CBP-INTER",
                "display_profile": "CBP-INTER (Orig: TESTACT888)", "is_inter": True,
                "manifest": "010099988SKS", "manifest_line": "2", "container_size": "85 DM",
                "waste_code": "CBP", "is_asbestos": False, "is_d80l": False,
                "is_sampled": "No", "sample_num": "", "page_index": 0,
                "coord_x": 100, "coord_y": 650, "page_width": 612.0, "page_height": 792.0,
            },
        ]
        res_pkt = self.client.post(
            "/generate_sampling_packet",
            data={"pdf_filename": fake_pdf_name, "selected_drums": json.dumps(drums_pkt), "load_number": "11172026TR9901"},
        )
        self.assertEqual(res_pkt.status_code, 200)

        h0 = [r for r in self.client.get("/api/profile/TESTACT888/history").get_json() if r["manifest"] == "010099988SKS"]
        self.assertEqual(len(h0), 1)
        self.assertEqual(h0[0]["weight"], 0.0)
        self.assertEqual(h0[0]["drum_count"], 2)
        self.assertEqual(h0[0]["import_date"], "2026-11-17")

        # Step 2: Upload VPI CSV giving weights (140.3 & 200.0 = 340.3 lbs) and Last Scan Date 11/17/2026
        vpi_df1 = pd.DataFrame([
            {
                "Track No": "A00HIST01", "Inb Prof": "TESTACT888", "Process Type": "DIRECT LAND HAZ",
                "Weight": 140.3, "pH": 7.0, "Age": 6, "Type": "DM",
                "Area": "A-2", "Last Scan Date": "11/17/2026",
            },
            {
                "Track No": "A00HIST02", "Inb Prof": "TESTACT888", "Process Type": "DIRECT LAND HAZ",
                "Weight": 200.0, "pH": 7.0, "Age": 6, "Type": "DM",
                "Area": "A-2", "Last Scan Date": "11/17/2026",
            },
        ])
        csv_bytes1 = vpi_df1.to_csv(index=False).encode("utf-8")
        res_vpi1 = self.client.post(
            "/upload_vpi",
            data={"vpi_file": (io.BytesIO(csv_bytes1), "vpi_hist_1.csv"), "preserve_pipeline": "1"},
            content_type="multipart/form-data",
        )
        self.assertIn(res_vpi1.status_code, (200, 302))

        h1 = [r for r in self.client.get("/api/profile/TESTACT888/history").get_json() if r["manifest"] == "010099988SKS"]
        self.assertEqual(len(h1), 1)
        self.assertAlmostEqual(h1[0]["weight"], 340.3, places=1)
        self.assertEqual(h1[0]["drum_count"], 2)
        self.assertEqual(h1[0]["import_date"], "2026-11-17")

        # Verify Receiving Report metadata was preserved across /upload_vpi!
        with sqlite3.connect(_TMP_DB) as conn:
            conn.row_factory = sqlite3.Row
            inv_row = conn.execute("SELECT * FROM drum_inventory WHERE track_no = 'A00HIST01'").fetchone()
            self.assertEqual(inv_row["manifest_line"], "2")
            self.assertEqual(inv_row["container_size"], "85 DM")
            self.assertEqual(inv_row["raw_profile"], "CBP-INTER")
            self.assertEqual(inv_row["is_inter"], 1)

        # Step 3: Upload next VPI CSV where A00HIST01 & A00HIST02 are gone (disposed in WIN) -> Profile History MUST keep them!
        vpi_df2 = pd.DataFrame([
            {
                "Track No": "A00OTHER99", "Inb Prof": "TESTACT888", "Process Type": "DIRECT LAND HAZ",
                "Weight": 50.0, "pH": 7.0, "Age": 1, "Type": "DM",
                "Area": "A-1", "Last Scan Date": "11/23/2026",
            },
        ])
        csv_bytes2 = vpi_df2.to_csv(index=False).encode("utf-8")
        res_vpi2 = self.client.post(
            "/upload_vpi",
            data={"vpi_file": (io.BytesIO(csv_bytes2), "vpi_hist_2.csv"), "preserve_pipeline": "1", "processed_date": "2026-11-23"},
            content_type="multipart/form-data",
        )
        self.assertIn(res_vpi2.status_code, (200, 302))

        h2 = [r for r in self.client.get("/api/profile/TESTACT888/history").get_json() if r["manifest"] == "010099988SKS"]
        self.assertEqual(len(h2), 1)
        self.assertAlmostEqual(h2[0]["weight"], 340.3, places=1)
        self.assertEqual(h2[0]["drum_count"], 2)
        self.assertEqual(h2[0]["import_date"], "2026-11-17")

    def test_09_manual_drum_weight_mark_processed_and_auto_vpi_detection(self):
        """Verify inline manual weight entry, mark processed (no wt), reset, schedule fallback, and auto VPI detection."""
        from datetime import date, timedelta
        import pandas as pd
        import routes_stu
        import schedule_utils

        today_d = date.today()
        today_iso = today_d.isoformat()
        older_d = today_d - timedelta(days=6)
        older_iso = older_d.isoformat()
        older_job = older_d.strftime("%m%d%Y") + "TR7701"
        today_job = today_d.strftime("%m%d%Y") + "TR7702"

        temp_dir = routes_stu._get_temp_uploads_dir()
        fake_pdf_name = "test_manual_disp_bundle_1.pdf"
        fake_pdf_name_2 = "test_manual_disp_bundle_2.pdf"
        from reportlab.pdfgen import canvas as rl_canvas
        pdf_buf = io.BytesIO()
        c = rl_canvas.Canvas(pdf_buf)
        c.drawString(72, 720, "MOCK")
        c.showPage()
        c.save()
        for fname in (fake_pdf_name, fake_pdf_name_2):
            with open(os.path.join(temp_dir, fname), "wb") as f:
                f.write(pdf_buf.getvalue())

        # Create a dedicated test profile so tonnage math stays isolated
        prof = "TESTMAN09"
        with sqlite3.connect(_TMP_DB) as conn:
            conn.execute("""
                INSERT OR REPLACE INTO profiles (
                    profile_number, generator, status, expiration_date, waste_description,
                    voc_percentage, win_code, lab_number, ph_range, physical_appearance,
                    free_liquids, state_waste_code, federal_waste_code, dot_description,
                    epa_id, shipping_container_type
                ) VALUES (?, 'MANUAL TEST GEN', 'ACTIVE', '2027-12-31', 'TEST DRUMS',
                          10.0, 'CBP', '134999', '7', 'Solid', 'No', '352', '', 'NON-RCRA', 'CAD000111222', 'Containerized')
            """, (prof,))
            conn.commit()

        # 1. Scan 2-drum older shipment (A00MAN01 sampled, A00MAN02 unsampled) + 1-drum today shipment (A00PROC01)
        pkt_old = [
            {
                "drum_id": "A00MAN01", "profile": prof, "raw_profile": prof, "display_profile": prof,
                "is_inter": False, "manifest": "010077711SKS", "manifest_line": "1", "container_size": "55 DM",
                "waste_code": "CBP", "is_asbestos": False, "is_d80l": False, "is_sampled": "Yes", "sample_num": "#1",
                "page_index": 0, "coord_x": 100, "coord_y": 700, "page_width": 612.0, "page_height": 792.0,
            },
            {
                "drum_id": "A00MAN02", "profile": prof, "raw_profile": prof, "display_profile": prof,
                "is_inter": False, "manifest": "010077711SKS", "manifest_line": "1", "container_size": "55 DM",
                "waste_code": "CBP", "is_asbestos": False, "is_d80l": False, "is_sampled": "No", "sample_num": "",
                "page_index": 0, "coord_x": 100, "coord_y": 650, "page_width": 612.0, "page_height": 792.0,
            },
        ]
        res1 = self.client.post(
            "/generate_sampling_packet",
            data={"pdf_filename": fake_pdf_name, "selected_drums": json.dumps(pkt_old), "load_number": older_job},
        )
        self.assertEqual(res1.status_code, 200)

        pkt_today = [
            {
                "drum_id": "A00PROC01", "profile": prof, "raw_profile": prof, "display_profile": prof,
                "is_inter": False, "manifest": "010077733SKS", "manifest_line": "1", "container_size": "55 DM",
                "waste_code": "CBP", "is_asbestos": False, "is_d80l": False, "is_sampled": "No", "sample_num": "",
                "page_index": 0, "coord_x": 100, "coord_y": 600, "page_width": 612.0, "page_height": 792.0,
            },
        ]
        res2 = self.client.post(
            "/generate_sampling_packet",
            data={"pdf_filename": fake_pdf_name_2, "selected_drums": json.dumps(pkt_today), "load_number": today_job},
        )
        self.assertEqual(res2.status_code, 200)

        # Verify A00PROC01 (today) starts as pending_vpi with has_pending_zero_inv=True
        hist_init = {r["manifest"]: r for r in self.client.get(f"/api/profile/{prof}/history").get_json()}
        self.assertEqual(hist_init["010077733SKS"]["weight_status"], "pending_vpi")
        self.assertTrue(hist_init["010077733SKS"]["has_pending_zero_inv"])

        # 2. Save manual weight 450.5 lbs across 2-drum shipment & clear stale 0-lb pending inventory
        upd_wt = self.client.post(
            f"/api/profile/{prof}/drum_shipment_update",
            json={
                "action": "set_weight",
                "track_nos": ["A00MAN01", "A00MAN02"],
                "manifest": "010077711SKS",
                "job_id": older_job,
                "weight_lbs": 450.5,
                "clear_from_inventory": True,
            },
        )
        self.assertEqual(upd_wt.status_code, 200)
        self.assertEqual(upd_wt.get_json()["updated_tracks"], 2)
        self.assertEqual(upd_wt.get_json()["cleared_inventory_rows"], 2)

        hist_after_wt = {r["manifest"]: r for r in self.client.get(f"/api/profile/{prof}/history").get_json()}
        m_old = hist_after_wt["010077711SKS"]
        self.assertAlmostEqual(m_old["weight"], 450.5, places=2)
        self.assertEqual(m_old["weight_status"], "manual")
        self.assertFalse(m_old["has_pending_zero_inv"])

        with sqlite3.connect(_TMP_DB) as conn:
            conn.row_factory = sqlite3.Row
            # Stale inventory rows removed, vpi_disposal_log NOT polluted, lab audit queue kept intact
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM drum_inventory WHERE track_no IN ('A00MAN01', 'A00MAN02')").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM vpi_disposal_log WHERE track_no IN ('A00MAN01', 'A00MAN02')").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM drum_lab_queue WHERE drum_id = 'A00MAN01'").fetchone()[0], 1)

        # Manual weight MUST survive migrations.upgrade_db() and a VPI upload even if track reappears with different weight!
        migrations.upgrade_db()
        with sqlite3.connect(_TMP_DB) as conn:
            tmap = schedule_utils.get_profile_historical_tonnage_map(conn, [prof])
            self.assertEqual(tmap[prof]["hist_loads"], 1)
            self.assertAlmostEqual(tmap[prof]["hist_avg_tons"], round(450.5 / 2000.0, 2), places=2)

        # 3. Test mark_processed_no_wt, reset_pending, and self-healing if VPI later brings real weight
        upd_proc = self.client.post(
            f"/api/profile/{prof}/drum_shipment_update",
            json={
                "action": "mark_processed_no_wt",
                "track_nos": ["A00PROC01"],
                "manifest": "010077733SKS",
                "job_id": today_job,
                "clear_from_inventory": True,
            },
        )
        self.assertEqual(upd_proc.status_code, 200)
        hist_proc = {r["manifest"]: r for r in self.client.get(f"/api/profile/{prof}/history").get_json()}
        self.assertEqual(hist_proc["010077733SKS"]["weight"], 0.0)
        self.assertEqual(hist_proc["010077733SKS"]["weight_status"], "processed_no_wt")
        self.assertEqual(hist_proc["010077733SKS"]["processed_reason"], "manual")
        self.assertFalse(hist_proc["010077733SKS"]["has_pending_zero_inv"])

        # Reset back to pending_vpi
        upd_rst = self.client.post(
            f"/api/profile/{prof}/drum_shipment_update",
            json={
                "action": "reset_pending",
                "track_nos": ["A00PROC01"],
                "manifest": "010077733SKS",
                "job_id": today_job,
            },
        )
        self.assertEqual(upd_rst.status_code, 200)
        hist_rst = {r["manifest"]: r for r in self.client.get(f"/api/profile/{prof}/history").get_json()}
        self.assertEqual(hist_rst["010077733SKS"]["weight_status"], "pending_vpi")
        self.assertEqual(hist_rst["010077733SKS"]["processed_reason"], "")

        # Mark processed again, then upload VPI where A00PROC01 appears with real 310 lb weight & A00MAN01 has 100 lb:
        # -> A00PROC01 self-heals to 310 lb ('vpi'), A00MAN01 KEEPS manual 450.5 lb ('manual')!
        self.client.post(
            f"/api/profile/{prof}/drum_shipment_update",
            json={"action": "mark_processed_no_wt", "track_nos": ["A00PROC01"], "clear_from_inventory": True},
        )

        # Also seed two zero-weight drums to verify automatic VPI absence detection on /upload_vpi:
        # A00OLDZERO (older_iso < today_iso) vs A00TODAYZERO (today_iso)
        with sqlite3.connect(_TMP_DB) as conn:
            stu_services.upsert_drum_receipt_history(conn, [
                {
                    "track_no": "A00OLDZERO", "inb_prof": prof, "manifest": "010077744SKS",
                    "job_id": older_job, "weight_lbs": 0.0, "received_date": older_iso,
                    "process_type": "PENDING SAMPLING", "status": "PLANT RECEIVED",
                },
                {
                    "track_no": "A00TODAYZERO", "inb_prof": prof, "manifest": "010077755SKS",
                    "job_id": today_job, "weight_lbs": 0.0, "received_date": today_iso,
                    "process_type": "PENDING SAMPLING", "status": "PLANT RECEIVED",
                },
            ])
            conn.commit()

        vpi_df = pd.DataFrame([
            {
                "Track No": "A00MAN01", "Inb Prof": prof, "Process Type": "DIRECT LAND HAZ",
                "Weight": 100.0, "pH": 7.0, "Age": 7, "Type": "DM",
                "Area": "A-1", "Last Scan Date": older_d.strftime("%m/%d/%Y"),
            },
            {
                "Track No": "A00PROC01", "Inb Prof": prof, "Process Type": "DIRECT LAND HAZ",
                "Weight": 310.0, "pH": 7.0, "Age": 1, "Type": "DM",
                "Area": "A-1", "Last Scan Date": today_d.strftime("%m/%d/%Y"),
            },
        ])
        res_vpi = self.client.post(
            "/upload_vpi",
            data={"vpi_file": (io.BytesIO(vpi_df.to_csv(index=False).encode("utf-8")), "vpi_auto_check.csv"), "preserve_pipeline": "1"},
            content_type="multipart/form-data",
        )
        self.assertIn(res_vpi.status_code, (200, 302))

        with sqlite3.connect(_TMP_DB) as conn:
            conn.row_factory = sqlite3.Row
            old_row = conn.execute("SELECT weight_source, status FROM drum_receipt_history WHERE track_no = 'A00OLDZERO'").fetchone()
            new_row = conn.execute("SELECT weight_source, status FROM drum_receipt_history WHERE track_no = 'A00TODAYZERO'").fetchone()
            self.assertEqual(old_row["weight_source"], "PROCESSED_NO_WT")
            self.assertEqual(old_row["status"], "DISPOSED")
            self.assertEqual(new_row["weight_source"], "")
            self.assertEqual(new_row["status"], "PLANT RECEIVED")

        hist_final = {r["manifest"]: r for r in self.client.get(f"/api/profile/{prof}/history").get_json()}
        self.assertAlmostEqual(hist_final["010077711SKS"]["weight"], 450.5, places=2)
        self.assertEqual(hist_final["010077711SKS"]["weight_status"], "manual")
        self.assertAlmostEqual(hist_final["010077733SKS"]["weight"], 310.0, places=2)
        self.assertEqual(hist_final["010077733SKS"]["weight_status"], "vpi")
        self.assertEqual(hist_final["010077744SKS"]["weight_status"], "processed_no_wt")
        self.assertEqual(hist_final["010077744SKS"]["processed_reason"], "auto_vpi")
        self.assertEqual(hist_final["010077755SKS"]["weight_status"], "pending_vpi")

    def test_10_section_a_manifest_dedup_label_weights_and_line_volume(self):
        """Verify manifest-level Section A (Option A), label weight parsing, Weight/Volume columns, and pending_vpi safety."""
        from reportlab.pdfgen import canvas as rl_canvas

        # 1. Verify parse_drum_labels_from_pdf extracts WEIGHT (multiline LBS, inline LBS, KG->LBS) & ignores WEIGHT REQD.
        lbl_buf = io.BytesIO()
        c = rl_canvas.Canvas(lbl_buf, pagesize=(864, 288))
        pages_spec = [
            ("A00WTP01", "010900001SKS", "1", "TESTACT888", "CNO", "55DM", ["EPA WASTE #: 352 WEIGHT: 126.6", "LBS"]),
            ("A00WTP02", "010900001SKS", "1", "TESTACT888", "CNO", "55CF", ["EPA WASTE #: 352 WEIGHT: 85 LBS"]),
            ("A00WTP03", "010900002SKS", "1", "TESTACT888", "CNO", "05DF", ["EPA WASTE #: 181 WEIGHT REQD."]),
            ("A00WTP04", "010900003SKS", "1", "TESTACT888", "CNO", "FBIN", ["EPA WASTE #: 352 WEIGHT: 100 KG"]),
        ]
        for did, man, line_no, prof, wc, sz, wt_lines in pages_spec:
            c.setFont("Helvetica-Bold", 10)
            c.drawString(40, 240, f"PROFILE#: {prof} {wc}")
            c.drawString(40, 220, f"LINE#: {line_no}")
            c.drawString(40, 200, f"MANIFEST TRACKING #: {man}")
            c.drawString(40, 180, f"CUST. CONTROL#: {did}")
            y_wt = 155
            for wl in wt_lines:
                c.drawString(40, y_wt, wl)
                y_wt -= 14
            c.drawString(40, 120, f"{did} {sz}")
            c.drawString(620, 90, "BL")
            c.showPage()
        c.save()

        parsed = stu_services.parse_drum_labels_from_pdf(io.BytesIO(lbl_buf.getvalue()))
        by_id = {d["drum_id"]: d for d in parsed}
        self.assertAlmostEqual(by_id["A00WTP01"]["label_weight"], 126.6, places=2)
        self.assertAlmostEqual(by_id["A00WTP02"]["label_weight"], 85.0, places=2)
        self.assertEqual(by_id["A00WTP03"]["label_weight"], 0.0)
        self.assertAlmostEqual(by_id["A00WTP04"]["label_weight"], 220.5, places=1)

        # 2. Verify _summarize_line_containers_weight_volume across full, partial, WT REQD, GAL, CY, mixed
        cs1, ws1, vs1 = receiving_report_pdf._summarize_line_containers_weight_volume([
            {"cont_size": "55", "cont_type": "DM", "weight": "442"},
            {"cont_size": "55", "cont_type": "DM", "weight": "442"},
            {"cont_size": "55", "cont_type": "DM", "weight": "442"},
        ])
        self.assertEqual(cs1, "3 DM")
        self.assertEqual(ws1, "1,326 LBS")
        self.assertEqual(vs1, "165 GAL")

        cs2, ws2, vs2 = receiving_report_pdf._summarize_line_containers_weight_volume([
            {"cont_size": "05", "cont_type": "DF", "weight": ""},
            {"cont_size": "05", "cont_type": "DF", "weight": ""},
        ])
        self.assertEqual(cs2, "2 DF")
        self.assertEqual(ws2, "WT REQD")
        self.assertEqual(vs2, "10 GAL")

        cs3, ws3, vs3 = receiving_report_pdf._summarize_line_containers_weight_volume([
            {"cont_size": "55", "cont_type": "CF", "weight": "85"},
            {"cont_size": "", "cont_type": "FBIN", "weight": ""},
        ])
        self.assertEqual(cs3, "1 CF, 1 FBIN")
        self.assertEqual(ws3, "85+ LBS (1/2)")
        self.assertEqual(vs3, "55 GAL + 1 CY")

        # 3. Verify Option A whole-manifest Section A dedup + Section B preservation on a mixed manifest
        job_id = "TESTLOAD_MIXED_10"
        picklist_mixed = [
            # Mixed manifest 022297322FLE: Lines 1 & 8 INTER + Line 3 EXPIRED known profile 2462853 + Line 5 CNIA
            {"drum_id": "A00MX01", "manifest": "022297322FLE", "manifest_line": "1",
             "profile": "CBP-INTER", "raw_profile": "CBP-INTER", "display_profile": "CBP-INTER",
             "is_inter": True, "container_size": "55 DM", "waste_code": "CBP",
             "is_sampled": "Yes", "sample_num": "#1", "voc_testing_trigger": "FingerPrint", "label_weight": 400.0},
            {"drum_id": "A00MX02", "manifest": "022297322FLE", "manifest_line": "8",
             "profile": "CBPS-INTER", "raw_profile": "CBPS-INTER", "display_profile": "CBPS-INTER",
             "is_inter": True, "container_size": "55 DM", "waste_code": "CBPS",
             "is_sampled": "Yes", "sample_num": "#2", "voc_testing_trigger": "FingerPrint", "label_weight": 500.0},
            {"drum_id": "A00MX03", "manifest": "022297322FLE", "manifest_line": "3",
             "profile": "2462853", "raw_profile": "2462853", "display_profile": "2462853",
             "is_inter": False, "container_size": "55 DM", "waste_code": "CNO",
             "is_sampled": "Yes", "sample_num": "#3", "voc_testing_trigger": "EXPIRED PROFILE RECERT / VOC", "label_weight": 350.0},
            {"drum_id": "A00MX04", "manifest": "022297322FLE", "manifest_line": "5",
             "profile": "BL-CNIA", "raw_profile": "BL-CNIA", "display_profile": "BL-CNIA",
             "is_inter": False, "is_asbestos": True, "container_size": "55 DM", "waste_code": "CNIA",
             "is_sampled": "No", "sample_num": "ASBESTOS", "voc_testing_trigger": "ASBESTOS - DO NOT SAMPLE", "label_weight": 210.0},
            # Clean known BL manifest with arrival label weights (3 x 55DM @ 442 LBS -> 1,326 LBS & 165 GAL, NOT marked REPRINT)
            {"drum_id": "A00OK01", "manifest": "010308512SKS", "manifest_line": "1",
             "profile": "TESTACT888", "raw_profile": "TESTACT888", "display_profile": "TESTACT888",
             "is_inter": False, "container_size": "55 DM", "waste_code": "CNO",
             "is_sampled": "Yes", "sample_num": "#4", "voc_testing_trigger": "Fingerprint / VOC Test", "label_weight": 442.0},
            {"drum_id": "A00OK02", "manifest": "010308512SKS", "manifest_line": "1",
             "profile": "TESTACT888", "raw_profile": "TESTACT888", "display_profile": "TESTACT888",
             "is_inter": False, "container_size": "55 DM", "waste_code": "CNO",
             "is_sampled": "No", "sample_num": "", "voc_testing_trigger": "FingerPrint", "label_weight": 442.0},
            {"drum_id": "A00OK03", "manifest": "010308512SKS", "manifest_line": "1",
             "profile": "TESTACT888", "raw_profile": "TESTACT888", "display_profile": "TESTACT888",
             "is_inter": False, "container_size": "55 DM", "waste_code": "CNO",
             "is_sampled": "No", "sample_num": "", "voc_testing_trigger": "FingerPrint", "label_weight": 442.0},
        ]

        with sqlite3.connect(_TMP_DB) as conn:
            conn.row_factory = sqlite3.Row
            rr_data = receiving_report_pdf.build_load_receiving_reports_data(conn, job_id, picklist_data=picklist_mixed)

        # Mixed manifest collapses to 1 single Section A row with all 4 drums and merged samples; zero partial pages for 022297322FLE!
        self.assertEqual(len(rr_data["manual_winweb_list"]), 1)
        sec_a = rr_data["manual_winweb_list"][0]
        self.assertEqual(sec_a["manifest"], "022297322FLE")
        self.assertEqual(sec_a["drum_count"], 4)
        self.assertEqual(sec_a["sample_num"], "#1-#3, ASB")
        self.assertTrue(sec_a["is_mixed_manifest"])
        self.assertEqual([r["manifest"] for r in rr_data["report_pages"]], ["010308512SKS"])

        # Expired known profile 2462853 on the mixed manifest is STILL captured in Section B!
        wvi_profs = {w["profile_number"] for w in rr_data["wvi_update_list"]}
        self.assertIn("2462853", wvi_profs)

        # Clean manifest carries arrival label weight (1,326 LBS) & volume (165 GAL) WITHOUT triggering false REPRINT flag!
        ok_page = rr_data["report_pages"][0]
        self.assertEqual(ok_page["cont_summary"], "3 DM")
        self.assertEqual(ok_page["weight_summary"], "1,326 LBS")
        self.assertEqual(ok_page["volume_summary"], "165 GAL")
        self.assertFalse(ok_page["is_reprint_filled"])
        self.assertNotIn("REPRINT", ok_page["footer_note"])
        self.assertEqual(ok_page["drums"][0]["weight"], "442")
        self.assertFalse(ok_page["drums"][0]["weight_is_plant"])

        pdf_buf = io.BytesIO()
        receiving_report_pdf.generate_receiving_reports_pdf(pdf_buf, rr_data)
        pages = _extract_pdf_pages_text(pdf_buf.getvalue())
        self.assertEqual(len(pages), 2)  # 1 Cover Sheet + 1 Report page
        self.assertIn("Profiles on Manifest", pages[0])
        self.assertNotIn("Done Manifest # Line", " ".join(pages[0].split()))
        self.assertEqual(pages[0].count("022297322FLE"), 1)
        self.assertIn("#1-#3, ASB", pages[0])
        self.assertIn("2462853", pages[0])  # Present in Section B
        p1_flat = " ".join(pages[1].split())
        self.assertIn("3 DM", p1_flat)
        self.assertIn("1,326 LBS", p1_flat)
        self.assertIn("165 GAL", p1_flat)
        self.assertNotIn("REPRINT — AUTO-FILLED", p1_flat)

        # 4. Verify /generate_sampling_packet persists label_weight without affecting pending_vpi in Profile History
        import routes_stu
        temp_dir = routes_stu._get_temp_uploads_dir()
        fake_pdf_name = "test_lbl_wt_packet.pdf"
        with open(os.path.join(temp_dir, fake_pdf_name), "wb") as f:
            f.write(lbl_buf.getvalue())

        pkt_drums = [
            {
                "drum_id": "A00LWK01", "profile": "TESTACT888", "raw_profile": "TESTACT888",
                "display_profile": "TESTACT888", "is_inter": False, "manifest": "010888111SKS",
                "manifest_line": "1", "container_size": "55 DM", "label_weight": 312.5,
                "waste_code": "CNO", "is_asbestos": False, "is_d80l": False, "is_sampled": "Yes",
                "sample_num": "#1", "page_index": 0, "coord_x": 100, "coord_y": 180,
                "page_width": 864.0, "page_height": 288.0,
            }
        ]
        res_pkt = self.client.post(
            "/generate_sampling_packet",
            data={"pdf_filename": fake_pdf_name, "selected_drums": json.dumps(pkt_drums), "load_number": "LOAD_LW_10"},
        )
        self.assertEqual(res_pkt.status_code, 200)

        # Profile history must still treat A00LWK01 as pending_vpi (0.0 VPI weight), while reprint PDF shows 312.5 LBS!
        hist_lw = [r for r in self.client.get("/api/profile/TESTACT888/history").get_json() if r["manifest"] == "010888111SKS"]
        self.assertEqual(len(hist_lw), 1)
        self.assertEqual(hist_lw[0]["weight"], 0.0)
        self.assertEqual(hist_lw[0]["weight_status"], "pending_vpi")

        rr_live = self.client.get("/stu/receiving_reports/LOAD_LW_10")
        self.assertEqual(rr_live.status_code, 200)
        rr_live_pages = _extract_pdf_pages_text(rr_live.data)
        self.assertIn("312.5 LBS", " ".join(rr_live_pages[1].split()))
        self.assertIn("55 GAL", " ".join(rr_live_pages[1].split()))

        # Clear drum_inventory (simulating post-disposal) and verify reprint STILL succeeds via drum_receipt_history fallback!
        with sqlite3.connect(_TMP_DB) as conn:
            conn.execute("UPDATE drum_receipt_history SET weight_lbs = 340.0, weight_source = 'VPI' WHERE track_no = 'A00LWK01'")
            conn.execute("DELETE FROM drum_inventory WHERE track_no = 'A00LWK01'")
            conn.commit()
        rr_after_disp = self.client.get("/stu/receiving_reports/LOAD_LW_10")
        self.assertEqual(rr_after_disp.status_code, 200)
        rr_after_pages = _extract_pdf_pages_text(rr_after_disp.data)
        p_disp_flat = " ".join(rr_after_pages[1].split())
        self.assertIn("340 LBS", p_disp_flat)
        self.assertIn("55 GAL", p_disp_flat)
        self.assertIn("REPRINT — AUTO-FILLED FROM LAB & VPI", p_disp_flat)

    def test_11_new_profile_label_built_receiving_report_and_wvi_queue(self):
        """Verify New (NOT FOUND) drum profiles parse rich label metadata, auto-build Receiving Reports, and flow to Drum WVI Queue."""
        from reportlab.pdfgen import canvas as rl_canvas
        import routes_stu

        # 1. Build a 2-page PDF covering One-Label (GENERATOR + EPA ID + DOT + DESCRIPTION + CA Code) and Shipper + Portrait 08 Label
        lbl_buf = io.BytesIO()
        c = rl_canvas.Canvas(lbl_buf, pagesize=(864, 288))
        # Page 1: Landscape One-Label for New Profile NEWPROF11 (Solid CNO with CA 352)
        c.setFont("Helvetica-Bold", 10)
        c.drawString(40, 250, "PROFILE#: NEWPROF11 CNO")
        c.drawString(40, 232, "LINE#: 1  PROFILE#: NEWPROF11")
        c.drawString(40, 214, "MANIFEST TRACKING #: 010991111SKS  PHYSICAL STATE: SOLID")
        c.drawString(40, 196, "CUST. CONTROL#: A00NP11A")
        c.drawString(40, 178, "U.S. D.O.T. SHIPPING DESCRIPTION:")
        c.drawString(40, 164, "NONE, NON-RCRA HAZARDOUS WASTE, SOLIDS (OIL AND RAGS), N/A, NONE CNO")
        c.drawString(40, 146, "EPA WASTE #/CA WASTE #: 352  WEIGHT: 442 LBS")
        c.drawString(40, 128, "A00NP11A 55DM")
        c.drawString(40, 110, "GENERATOR: Assured Aggregates  GENERATOR'S EPA ID#: CAL000224418")
        c.drawString(40, 92, "EPA HAZARD NAME:  DESCRIPTION: SPILL CLEANUP - OIL AND RAGS  PPE LEVEL: LEVEL C")
        c.drawString(620, 90, "BL")
        c.showPage()

        # Page 2: Landscape Non-Haz One-Label using SHIPPER: for New Profile NEWPROF12 (Liquid CBPS)
        c.setFont("Helvetica-Bold", 10)
        c.drawString(40, 250, "PROFILE#: NEWPROF12 CBPS")
        c.drawString(40, 232, "LINE#: 1  PROFILE#: NEWPROF12")
        c.drawString(40, 214, "MANIFEST TRACKING / SHIPPING DOCUMENT #: BOL998877  PHYSICAL STATE: LIQUID")
        c.drawString(40, 196, "CUST. CONTROL#: A00NP12A")
        c.drawString(40, 178, "U.S. D.O.T. SHIPPING DESCRIPTION:")
        c.drawString(40, 164, "NONE, NON-RCRA HAZARDOUS WASTE LIQUID (HYDRAULIC OIL WATER), N/A CBPS")
        c.drawString(40, 146, "EPA WASTE #/CA WASTE #: 181,D008  WEIGHT: 380 LBS")
        c.drawString(40, 128, "A00NP12A 55DF")
        c.drawString(40, 110, "SHIPPER: Mandela Gateway Apartments  GENERATOR'S EPA ID#: CAC003409544")
        c.drawString(40, 92, "DESCRIPTION: Oily water & absorbent  PPE LEVEL: LEVEL B")
        c.drawString(620, 90, "BL")
        c.showPage()

        # Page 3: Portrait 08 Drum Label format
        c.setPageSize((288, 504))
        c.setFont("Helvetica-Bold", 9)
        c.drawString(20, 460, "08 Drum Labels  BL")
        c.drawString(20, 440, "PPE Level: Level C")
        c.drawString(20, 415, "Profile: NEWPROF13 CNO")
        c.drawString(20, 395, "Const: Fertilizers")
        c.drawString(20, 370, "A00NP13A")
        c.drawString(20, 345, "WEIGHT REQD.")
        c.drawString(20, 320, "021599999FLE 1 FBIN CNO")
        c.drawString(20, 295, "Generator Name: Geodis")
        c.drawString(20, 275, "UN / NA: NONE")
        c.showPage()
        c.save()

        parsed = stu_services.parse_drum_labels_from_pdf(io.BytesIO(lbl_buf.getvalue()))
        by_id = {d["drum_id"]: d for d in parsed}
        self.assertEqual(by_id["A00NP11A"]["label_meta"]["generator"], "Assured Aggregates")
        self.assertEqual(by_id["A00NP11A"]["label_meta"]["epa_id"], "CAL000224418")
        self.assertEqual(by_id["A00NP11A"]["label_meta"]["waste_description"], "SPILL CLEANUP - OIL AND RAGS")
        self.assertEqual(by_id["A00NP11A"]["label_meta"]["state_waste_code"], "352")
        self.assertEqual(by_id["A00NP11A"]["label_meta"]["federal_waste_code"], "")
        self.assertEqual(by_id["A00NP11A"]["label_meta"]["physical_state"], "SOLID")

        self.assertEqual(by_id["A00NP12A"]["label_meta"]["generator"], "Mandela Gateway Apartments")
        self.assertEqual(by_id["A00NP12A"]["label_meta"]["state_waste_code"], "181")
        self.assertEqual(by_id["A00NP12A"]["label_meta"]["federal_waste_code"], "D008")
        self.assertEqual(by_id["A00NP12A"]["label_meta"]["ppe_level"], "LEVEL B")

        self.assertEqual(by_id["A00NP13A"]["label_meta"]["generator"], "Geodis")
        self.assertEqual(by_id["A00NP13A"]["label_meta"]["waste_description"], "Fertilizers")

        # 2. Generate packet via /generate_sampling_packet and verify ReceivingReports PDF inside ZIP + live reprint!
        temp_dir = routes_stu._get_temp_uploads_dir()
        pdf_fname = "test_new_prof_labels_11.pdf"
        with open(os.path.join(temp_dir, pdf_fname), "wb") as f:
            f.write(lbl_buf.getvalue())

        with sqlite3.connect(_TMP_DB) as conn:
            conn.row_factory = sqlite3.Row
            preview, _ = stu_services.process_drums(conn, parsed, commit_audit=False)
        # Verify preview keeps NOT FOUND status for compliance triggers while populating Generator from label!
        prev_by_id = {d["drum_id"]: d for d in preview}
        self.assertEqual(prev_by_id["A00NP11A"]["prof_status"], "NOT FOUND")
        self.assertEqual(prev_by_id["A00NP11A"]["generator"], "Assured Aggregates")

        resp_zip = self.client.post(
            "/generate_sampling_packet",
            data={"pdf_filename": pdf_fname, "selected_drums": json.dumps(preview), "load_number": "LOAD_NEWPROF_11"},
        )
        self.assertEqual(resp_zip.status_code, 200)

        with zipfile.ZipFile(io.BytesIO(resp_zip.data)) as zf:
            rr_pages = _extract_pdf_pages_text(zf.read("ReceivingReports_LOAD_NEWPROF_11.pdf"))

        # Page 1 Cover: ALL CLEAR in Section A (0 INTER manifests); all 3 new profiles listed in Section B!
        p0_flat = " ".join(rr_pages[0].split())
        self.assertIn("ALL CLEAR: 0 INTER / SBND", p0_flat)
        self.assertIn("NEWPROF11", p0_flat)
        self.assertIn("NEWPROF12", p0_flat)
        self.assertIn("NEWPROF13", p0_flat)
        self.assertEqual(len(rr_pages), 4)  # 1 cover + 3 auto-generated new-profile receiving reports!

        # Verify Report pages carry Generator, EPA ID, Waste Codes, Weight/Volume, Provisional BLWVI, W.A. Hold, and BOTH stamps!
        all_reports_flat = " ".join(" ".join(p.split()) for p in rr_pages[1:])
        for expected_tok in (
            "Assured Aggregates", "CAL000224418", "CA: 352", "442 LBS", "55 GAL",
            "Mandela Gateway Apartments", "CAC003409544", "Fed: D008", "PPE: LEVEL B",
            "Geodis", "Fertilizers", "1 CY", "WT REQD",
            "NEW PROFILE — CP-1 & W.A. APPROVAL REQUIRED",
            "PROVISIONAL BLWVI", "DO NOT RELEASE, DO NOT FINAL CODE UNTIL W.A. APPROVAL!!",
            "SAMPLE CHAIN OF CUSTODY STAMP", "CP-1 ANALYTICAL LAB STAMP",
        ):
            self.assertIn(expected_tok, all_reports_flat)

        # 3. Verify live reprint (/stu/receiving_reports/LOAD_NEWPROF_11) retains label_meta_json from SQLite!
        r_reprint = self.client.get("/stu/receiving_reports/LOAD_NEWPROF_11")
        self.assertEqual(r_reprint.status_code, 200)
        reprint_flat = " ".join(" ".join(p.split()) for p in _extract_pdf_pages_text(r_reprint.data)[1:])
        self.assertIn("Assured Aggregates", reprint_flat)
        self.assertIn("CAL000224418", reprint_flat)
        self.assertIn("Mandela Gateway Apartments", reprint_flat)

        # 4. Verify Waste Acceptance Drum WVI Queue surfaces NEWPROF11 & supports GET/POST mark_synced without 404!
        r_q = self.client.get("/api/drum_wvi/needs_winweb_queue?job_id=LOAD_NEWPROF_11&scope=recent_loads")
        self.assertEqual(r_q.status_code, 200)
        q_profs = {r["profile_number"]: r for r in r_q.get_json()["rows"]}
        self.assertIn("NEWPROF11", q_profs)
        self.assertEqual(q_profs["NEWPROF11"]["status"], "NEW PROFILE")
        self.assertEqual(q_profs["NEWPROF11"]["generator"], "Assured Aggregates")

        r_get_wvi = self.client.get("/api/profile/NEWPROF11/drum_wvi")
        self.assertEqual(r_get_wvi.status_code, 200)
        self.assertTrue(r_get_wvi.get_json()["is_new_from_label"])

        r_sync = self.client.post(
            "/api/profile/NEWPROF11/drum_wvi/mark_synced",
            json={"synced": True, "drum_wvi_text": "BLWVI: Exp 12/01/2027. Approved Custom WVI for NEWPROF11."},
        )
        self.assertEqual(r_sync.status_code, 200)
        self.assertTrue(r_sync.get_json()["drum_wvi_winweb_synced"])

        # After W.A. marks NEWPROF11 synced, Section B on reprint no longer flags NEWPROF11!
        r_reprint2 = self.client.get("/stu/receiving_reports/LOAD_NEWPROF_11")
        rep2_pages = _extract_pdf_pages_text(r_reprint2.data)
        self.assertNotIn("NEWPROF11", rep2_pages[0])
        self.assertIn("Approved Custom WVI for NEWPROF11.", " ".join(" ".join(p.split()) for p in rep2_pages[1:]))

    def test_12_refreshed_picklist_excel_and_live_packet_routes(self):
        """Verify Flush Ledger Picklist PDF (strictly pre-testing data, zero storage/flammable claims),
        enriched Data Excel columns, live /stu/bench_sheet & /stu/picklist routes, and Drum WVI is_new_from_label flag."""
        import io
        import json
        import zipfile
        import pandas as pd
        from database import get_db_connection
        import stu_services

        job_id = "LOAD_PICKLIST_12"
        label_meta = {
            "generator": "APPLIED MATERIALS INC",
            "epa_id": "CAD042728840",
            "dot_description": "NON-RCRA HAZARDOUS WASTE SOLID",
            "physical_state": "SOLID",
            "state_waste_code": "181",
            "waste_code": "CBP",
        }
        picklist_rows = [
            {
                "drum_id": "770001",
                "manifest": "022297901FLE",
                "manifest_line": "1",
                "profile": "NEWPICK12",
                "display_profile": "NEWPICK12",
                "raw_profile": "NEWPICK12",
                "waste_code": "CBP",
                "generator": "APPLIED MATERIALS INC",
                "container_size": "55G DF",
                "label_weight": 412.0,
                "label_meta": label_meta,
                "accumulation_date": "12/02/2026",
                "is_sampled": "Yes",
                "sample_num": "#1",
                "prof_status": "NOT FOUND",
                "voc_testing_trigger": "NEW PROFILE - CP1 REQUIRED",
                "is_asbestos": False,
                "is_d80l": False,
                "is_visual_only": False,
            },
            {
                "drum_id": "770002",
                "manifest": "022297901FLE",
                "manifest_line": "2",
                "profile": "D80LVIS12",
                "display_profile": "D80LVIS12",
                "raw_profile": "D80LVIS12",
                "waste_code": "D80L",
                "generator": "LAM RESEARCH CORP",
                "container_size": "55G DM",
                "label_weight": 350.0,
                "accumulation_date": "12/02/2026",
                "is_sampled": "No",
                "sample_num": "VISUAL ONLY",
                "prof_status": "VALID",
                "voc_testing_trigger": "D80L - VISUAL ONLY (NO SAMPLE)",
                "is_asbestos": False,
                "is_d80l": True,
                "is_visual_only": True,
            },
        ]

        # 1. Verify refreshed Picklist PDF directly
        buf = io.BytesIO()
        stu_services.create_pdf_report(buf, f"Drum Sampling Pick List - {job_id}", picklist_rows, 1)
        pick_text = " ".join(" ".join(p.split()) for p in _extract_pdf_pages_text(buf.getvalue()))
        self.assertIn("TRAILER SAMPLING PICKLIST", pick_text)
        self.assertIn("TOTAL DRUMS ON TRAILER", pick_text)
        self.assertIn("SAMPLES TO PULL", pick_text)
        self.assertIn("VISUAL-ONLY (NO JAR)", pick_text)
        self.assertIn("NEW / RECERT (CP-1)", pick_text)
        self.assertIn("APPLIED MATERIALS INC", pick_text)
        self.assertIn("55G DF", pick_text)
        self.assertIn("412 LBS", pick_text)
        self.assertIn("[NEW]", pick_text)
        self.assertIn("VISUAL-ONLY REFERENCE", pick_text)
        self.assertIn("770002", pick_text)
        # Strict domain constraint: storage area and flammable claims must NOT appear on Picklist
        self.assertNotIn("Area-3", pick_text)
        self.assertNotIn("AREA-3", pick_text.upper())
        self.assertNotIn("FLAMMABLE", pick_text.upper())

        # 2. Seed SQLite for live /stu/picklist, /stu/bench_sheet, and Drum WVI queue checks
        with get_db_connection() as conn:
            conn.execute("DELETE FROM drum_inventory WHERE job_id = ?", (job_id,))
            conn.execute("DELETE FROM drum_lab_queue WHERE job_id = ?", (job_id,))
            conn.execute("DELETE FROM profiles WHERE TRIM(UPPER(profile_number)) = 'NEWPICK12'")
            conn.execute(
                """INSERT INTO drum_inventory
                   (track_no, inb_prof, raw_profile, display_profile, manifest, manifest_line,
                    process_type, weight, ph, age, voc_ppm, voc_weight, import_date, job_id, status,
                    container_size, label_weight, label_meta_json, is_inter)
                   VALUES ('770001', 'NEWPICK12', 'NEWPICK12', 'NEWPICK12', '022297901FLE', '1',
                           'PENDING SAMPLING', 0, 0, 0, 0, 0, '2026-12-02', ?, 'PLANT RECEIVED',
                           '55G DF', 412.0, ?, 0)""",
                (job_id, json.dumps(label_meta)),
            )
            conn.execute(
                """INSERT INTO drum_inventory
                   (track_no, inb_prof, raw_profile, display_profile, manifest, manifest_line,
                    process_type, weight, ph, age, voc_ppm, voc_weight, import_date, job_id, status,
                    container_size, label_weight, label_meta_json, is_inter)
                   VALUES ('770002', 'D80LVIS12', 'D80LVIS12', 'D80LVIS12', '022297901FLE', '2',
                           'PENDING SAMPLING', 0, 0, 0, 0, 0, '2026-12-02', ?, 'PLANT RECEIVED',
                           '55G DM', 350.0, '{"waste_code":"D80L"}', 0)""",
                (job_id,),
            )
            conn.execute(
                """INSERT INTO drum_lab_queue
                   (job_id, drum_id, profile, manifest, tests_required, status, sample_num, waste_code)
                   VALUES (?, '770001', 'NEWPICK12', '022297901FLE', 'NEW PROFILE - CP1 REQUIRED', 'PENDING', '#1', 'CBP')""",
                (job_id,),
            )
            conn.commit()

        # Live /stu/picklist/<job_id>
        r_pick = self.client.get(f"/stu/picklist/{job_id}")
        self.assertEqual(r_pick.status_code, 200)
        self.assertEqual(r_pick.mimetype, "application/pdf")
        live_pick_text = " ".join(" ".join(p.split()) for p in _extract_pdf_pages_text(r_pick.data))
        self.assertIn("770001", live_pick_text)
        self.assertIn("APPLIED MATERIALS INC", live_pick_text)
        self.assertNotIn("AREA-3", live_pick_text.upper())

        # Live /stu/bench_sheet/<job_id>
        r_bench = self.client.get(f"/stu/bench_sheet/{job_id}")
        self.assertEqual(r_bench.status_code, 200)
        self.assertEqual(r_bench.mimetype, "application/pdf")
        live_bench_text = " ".join(" ".join(p.split()) for p in _extract_pdf_pages_text(r_bench.data))
        self.assertIn("770001", live_bench_text)
        self.assertIn("NEWPICK12", live_bench_text)

        # Drum WVI Queue exposes is_new_from_label & latest_load for New Profile promotion
        r_q = self.client.get(f"/api/drum_wvi/needs_winweb_queue?job_id={job_id}&scope=all_in_load")
        self.assertEqual(r_q.status_code, 200)
        q_rows = r_q.get_json()["rows"]
        new_row = next((r for r in q_rows if r["profile_number"] == "NEWPICK12"), None)
        self.assertIsNotNone(new_row)
        self.assertTrue(new_row["is_new_from_label"])
        self.assertEqual(new_row["latest_load"], job_id)


if __name__ == "__main__":
    unittest.main(verbosity=2)
