"""Unit and integration tests for the 68BL Compliance Portal DTSC General Inspection Readiness Hub."""

import io
import json
import os
import tempfile
import unittest
import zipfile
from contextlib import closing
from datetime import date, timedelta

os.environ["TESTING"] = "True"


class TestDtscInspectionHub(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp_dir = tempfile.TemporaryDirectory()
        cls.db_path = os.path.join(cls.tmp_dir.name, "unit_test_dtsc.db")
        cls.uploads_dir = os.path.join(cls.tmp_dir.name, "uploads")
        os.makedirs(cls.uploads_dir, exist_ok=True)

        cls.prev_env_db = os.environ.get("DB_PATH")
        cls.prev_env_pwd = os.environ.get("BACKUP_ADMIN_PASSWORD")
        os.environ["DB_PATH"] = cls.db_path
        os.environ.pop("BACKUP_ADMIN_PASSWORD", None)

        import shared_state

        cls.prev_shared_db = shared_state.DB_PATH
        cls.prev_shared_uploads = shared_state.UPLOADS_DIR
        shared_state.DB_PATH = cls.db_path
        shared_state.UPLOADS_DIR = cls.uploads_dir

        import app as app_mod

        cls.app_mod = app_mod
        cls.flask_app = app_mod.app
        cls.flask_app.config["TESTING"] = True
        cls.client = cls.flask_app.test_client()

        app_mod.upgrade_db()
        cls._seed_operational_records()

    @classmethod
    def _seed_operational_records(cls):
        from database import get_db_connection

        today = date.today()
        d_recent = (today - timedelta(days=5)).isoformat()
        d_60 = (today - timedelta(days=60)).isoformat()

        with closing(get_db_connection()) as conn:
            # Master Profile + WVI
            conn.execute(
                """
                INSERT OR REPLACE INTO profiles (
                    profile_number, generator, waste_description, win_code, status,
                    ldr_required, ldr_option, federal_waste_code, state_waste_code, voc_percentage
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                ("CHDTSC01", "DTSC TEST GENERATOR", "METAL BEARING SLUDGE", "CCS", "ACTIVE", "Yes", "Stabilization", "D008", "181", 12),
            )
            conn.execute(
                """
                INSERT OR REPLACE INTO profile_wvi (profile, ldr, treatment_information, unloading_instructions)
                VALUES (?, ?, ?, ?)
                """,
                ("CHDTSC01", "LDR REQUIRED - STU", "15% Portland Cement", "Unload in STU Bay 2"),
            )

            # Receiving ticket (received) + Receiving ticket (REJECTED for Item #16)
            conn.execute(
                """
                INSERT INTO truck_logs (
                    date_received, manifest_number, profile_number, load_number, truck_id,
                    gross_weight, exit_weight, net_weight, cell_location, grid_location,
                    test_status, measured_voc, measured_ph, measured_flashpoint
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (d_recent, "012345678JJK", "CHDTSC01", "101", "TRK-10", 72000, 32000, 40000, "STU", "34-N-G1", "COMPLETED", 18.5, "8.2", ">140F"),
            )
            conn.execute(
                """
                INSERT INTO truck_logs (
                    date_received, manifest_number, profile_number, load_number, truck_id,
                    test_status, rejection_reason
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (d_60, "019999999REJ", "CHDTSC01", "202", "TRK-99", "REJECTED", "VOC exceeded 500 ppmw limit"),
            )

            # Active STU Put Pile pending lab (Item #1) + Retreated pile (Item #13) + Failed lab sample (Item #14)
            cur = conn.execute(
                """
                INSERT INTO stu_put_piles (
                    pad_name, slot_code, batch_number, batch_label, operator_initials,
                    track_no, weight_tons, manifests_json, waste_codes, status,
                    is_active_on_pad, retreat_count, landfill_grid, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "UNIT_34_NORTH_MAP_1",
                    "G1-R1",
                    "261115-001",
                    "261115-001-P1",
                    "JB",
                    "TRK-PP-01",
                    21.5,
                    json.dumps(["012345678JJK"]),
                    "D008, 181",
                    "PENDING_LAB",
                    1,
                    1,
                    "35-7-B4",
                    f"{d_recent} 09:30:00",
                    f"{d_recent} 14:00:00",
                ),
            )
            pile_id = cur.lastrowid

            conn.execute(
                """
                INSERT INTO put_pile_retreats (
                    track_no, retreat_date, recipe, notes, pile_id, batch_label,
                    failed_constituents, retreat_cycle, action_type
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                ("TRK-PP-01", d_recent, "+10% Cement", "Retreated in place", pile_id, "261115-001-P1", "Lead (TCLP)", 1, "IN_PLACE_RESAMPLE"),
            )
            conn.execute(
                """
                INSERT INTO stu_put_pile_lab_samples (
                    pile_id, attempt_num, sample_date, lab_name, sdg_number,
                    lab_sample_id, tclp_ph, overall_result, failed_constituents, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (pile_id, 1, d_recent, "WCL", "WCL-26-8801", "S-101", 10.4, "FAIL", "Lead 6.2 mg/L > 5.0", f"{d_recent} 12:00:00"),
            )

            # VPI STU disposal processing record (Item #12)
            conn.execute(
                """
                INSERT INTO vpi_disposal_log (
                    batch_id, track_no, processed_date, upload_timestamp, inb_prof, manifest,
                    process_type, item_category, weight_tons, voc_ppm, last_location
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                ("B1", "TRK-VPI-01", d_recent, f"{d_recent} 16:00:00", "CHDTSC01", "012345678JJK", "CCS STU", "BULK", 19.4, 15.0, "WMU 35"),
            )

            # DHSA Container Inventory (Item #11) including 1 drum >= 365 days to verify storage-limit gap alert
            conn.execute(
                """
                INSERT INTO drum_inventory (
                    track_no, inb_prof, process_type, weight, age, voc_ppm,
                    import_date, manifest, status, location
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                ("DRM-NEW-01", "CHDTSC01", "DRUM", 420.0, 45, 10.0, d_recent, "012345678JJK", "STORED", "DHSA SA-1"),
            )
            conn.execute(
                """
                INSERT INTO drum_inventory (
                    track_no, inb_prof, process_type, weight, age, voc_ppm,
                    import_date, manifest, status, location
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                ("DRM-OLD-370", "CHDTSC01", "DRUM", 380.0, 370, 5.0, d_60, "018888888OLD", "STORED", "DHSA SA-2"),
            )
            conn.commit()

    @classmethod
    def tearDownClass(cls):
        import shared_state

        shared_state.DB_PATH = cls.prev_shared_db
        shared_state.UPLOADS_DIR = cls.prev_shared_uploads
        if cls.prev_env_db is None:
            os.environ.pop("DB_PATH", None)
        else:
            os.environ["DB_PATH"] = cls.prev_env_db
        if cls.prev_env_pwd is None:
            os.environ.pop("BACKUP_ADMIN_PASSWORD", None)
        else:
            os.environ["BACKUP_ADMIN_PASSWORD"] = cls.prev_env_pwd
        try:
            cls.tmp_dir.cleanup()
        except Exception:
            pass

    def _admin_login(self):
        with self.client.session_transaction() as sess:
            sess["admin_logged_in"] = True
            sess["backups_logged_in"] = True

    def _admin_logout(self):
        with self.client.session_transaction() as sess:
            sess.pop("admin_logged_in", None)
            sess.pop("backups_logged_in", None)

    def test_01_21_items_seeded_and_item_2_omitted(self):
        """Exactly 21 non-PII DTSC items (#1, #3-#22) are seeded and Item #2 Personnel Training is omitted."""
        self._admin_logout()
        res = self.client.get("/api/compliance/dtsc/dashboard")
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        items = data["items"]
        nums = [it["item_num"] for it in items]
        self.assertEqual(len(items), 21)
        self.assertNotIn(2, nums)
        self.assertEqual(nums, [1, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22])

        # Verify Item #11 detects the 370-day drum 1-year storage gap alert
        item11 = next(it for it in items if it["item_num"] == 11)
        self.assertIn("365 days", item11["live_alert"])
        self.assertEqual(item11["effective_status"], "DUE_SOON")

        # Compliance page renders DTSC tab cleanly without Admin edit unlocked when signed out
        page_res = self.client.get("/compliance?tab=dtsc")
        self.assertEqual(page_res.status_code, 200)
        html = page_res.get_data(as_text=True)
        self.assertIn("DTSC Inspection Readiness", html)
        self.assertIn("Sign In as Admin to Edit", html)
        self.assertIn("dtscManifestLookupCard", html)

    def test_02_live_sqlite_items_and_csv_exports(self):
        """Live DTSC datasets (#1, #9, #11, #12, #13, #14, #16) return real rows and valid CSV downloads."""
        expected_min = {1: 1, 9: 1, 11: 2, 12: 2, 13: 1, 14: 1, 16: 1}
        for num, min_rows in expected_min.items():
            res = self.client.get(f"/api/compliance/dtsc/item/{num}/live")
            self.assertEqual(res.status_code, 200, f"Item #{num} live endpoint failed")
            payload = res.get_json()
            self.assertTrue(payload["success"])
            self.assertGreaterEqual(len(payload["rows"]), min_rows, f"Item #{num} missing expected seeded rows")

            csv_res = self.client.get(f"/api/compliance/dtsc/item/{num}/export")
            self.assertEqual(csv_res.status_code, 200)
            self.assertIn("text/csv", csv_res.content_type)
            csv_text = csv_res.get_data(as_text=True)
            self.assertGreater(len(csv_text.splitlines()), 1)

    def test_03_manifest_audit_lookup_item_5(self):
        """Item #5 Manifest Audit Lookup unites profile/LDR, receiving fingerprint, STU pile, TCLP lab, and DHSA drums."""
        res = self.client.get("/api/compliance/dtsc/manifest_lookup?q=012345678JJK")
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertEqual(data["total_matched_manifests"], 1)
        pkt = data["packets"][0]
        self.assertTrue(pkt["found"])
        self.assertTrue(pkt["completeness"]["has_profile"])
        self.assertTrue(pkt["completeness"]["has_receiving_fingerprint"])
        self.assertTrue(pkt["completeness"]["has_stu_processing"])
        self.assertTrue(pkt["completeness"]["has_post_treatment_lab"])
        self.assertTrue(pkt["completeness"]["has_disposal_location"])
        self.assertEqual(pkt["profiles"][0]["ldr_required"], "Yes")
        self.assertEqual(pkt["post_treatment_labs"][0]["sdg_number"], "WCL-26-8801")

        # CSV export works
        exp = self.client.get("/api/compliance/dtsc/manifest_lookup/export?q=012345678JJK")
        self.assertEqual(exp.status_code, 200)
        self.assertIn("012345678JJK", exp.get_data(as_text=True))

    def test_04_admin_lock_checklist_updates_due_alerts_and_uploads(self):
        """Edits/uploads/deletes require Admin auth (401 logged out), persist, calculate due alerts, and write audit logs."""
        self._admin_logout()

        # Unauthenticated mutations return 401
        self.assertEqual(self.client.post("/api/compliance/dtsc/item/8", json={"status": "READY"}).status_code, 401)
        self.assertEqual(
            self.client.post(
                "/api/compliance/dtsc/item/8/upload",
                data={"file": (io.BytesIO(b"%PDF-1.4 test"), "plan.pdf")},
                content_type="multipart/form-data",
            ).status_code,
            401,
        )

        # Sign in as Admin
        self._admin_login()

        # Update Item #8 with overdue due_date -> effective_status becomes OVERDUE
        past_due = (date.today() - timedelta(days=5)).isoformat()
        upd = self.client.post(
            "/api/compliance/dtsc/item/8",
            json={
                "status": "READY",
                "owner": "Compliance Lead",
                "doc_date": "2025-04-30",
                "due_date": past_due,
                "storage_location": "Compliance Office Binder #1",
                "notes": "2026 Contingency Plan review pending",
            },
        )
        self.assertEqual(upd.status_code, 200)
        item8 = next(it for it in upd.get_json()["dashboard"]["items"] if it["item_num"] == 8)
        self.assertEqual(item8["effective_status"], "OVERDUE")
        self.assertEqual(item8["storage_location"], "Compliance Office Binder #1")

        # Update Item #15 as Verified N/A
        upd_na = self.client.post(
            "/api/compliance/dtsc/item/15",
            json={"status": "NA_VERIFIED", "owner": "Receiving", "notes": "0 unresolved manifest discrepancies"},
        )
        self.assertEqual(upd_na.status_code, 200)

        # Reject disallowed file extension (.exe)
        bad_up = self.client.post(
            "/api/compliance/dtsc/item/8/upload",
            data={"file": (io.BytesIO(b"MZbad"), "malware.exe")},
            content_type="multipart/form-data",
        )
        self.assertEqual(bad_up.status_code, 400)

        # Valid PDF upload succeeds and can be viewed + downloaded
        ok_up = self.client.post(
            "/api/compliance/dtsc/item/8/upload",
            data={
                "file": (io.BytesIO(b"%PDF-1.4 Contingency Plan Sample"), "CH_BL_Contingency_2026.pdf"),
                "doc_label": "2026 Official Contingency Plan",
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(ok_up.status_code, 200)
        doc_id = ok_up.get_json()["document"]["id"]

        view_res = self.client.get(f"/compliance/dtsc/doc/{doc_id}")
        self.assertEqual(view_res.status_code, 200)
        self.assertIn(b"%PDF-1.4 Contingency Plan Sample", view_res.data)

        # 1-Click DTSC Inspection Packet (ZIP) contains Excel checklist + 7 live CSVs + uploaded PDF
        zip_res = self.client.get("/api/compliance/dtsc/export_packet_zip")
        self.assertEqual(zip_res.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(zip_res.data), "r") as zf:
            names = zf.namelist()
            self.assertIn("00_DTSC_Readiness_Checklist_Summary.xlsx", names)
            for num in (1, 9, 11, 12, 13, 14, 16):
                self.assertTrue(any(n.startswith(f"Live_Exports/DTSC_Item_{num:02d}_") for n in names), f"Missing live CSV for item #{num}")
            self.assertTrue(any("CH_BL_Contingency_2026.pdf" in n for n in names))

        # Audit log captured COMPLIANCE actions
        audit = self.client.get("/api/admin/audit-log?module=COMPLIANCE")
        self.assertEqual(audit.status_code, 200)
        actions = {e["action"] for e in audit.get_json()["logs"]}
        self.assertIn("DTSC_ITEM_UPDATED", actions)
        self.assertIn("DTSC_DOC_UPLOADED", actions)

        # Delete uploaded document (fails if logged out, succeeds if Admin)
        self._admin_logout()
        self.assertEqual(self.client.post(f"/api/compliance/dtsc/doc/{doc_id}/delete").status_code, 401)
        self._admin_login()
        del_res = self.client.post(f"/api/compliance/dtsc/doc/{doc_id}/delete")
        self.assertEqual(del_res.status_code, 200)
        self.assertEqual(self.client.get(f"/compliance/dtsc/doc/{doc_id}").status_code, 404)

    def test_05_2026_permit_citations_appeal_capacity_and_void_exclusion(self):
        """Verify 2026 Permit citations, Item #1 WMU 34 appeal READY state, Item #11 capacity/VOC, and Item #16 void filter."""
        from database import get_db_connection
        import dtsc_inspection_services as dis

        today = date.today()
        d_recent = (today - timedelta(days=3)).isoformat()

        # Verify idempotent upgrade of a legacy 1996 citation without clobbering user-edited owner/notes
        with closing(get_db_connection()) as conn:
            conn.execute(
                "UPDATE dtsc_inspection_items SET citation = '22 CCR 66264.73(b)(9), Permit Section II.Q', owner = 'Custom Owner', notes = 'Keep this note' WHERE item_num = 10"
            )
            # Seed a voided truck rejection and a non-rejected drum with historical reject_notes (both must be excluded from Item #16!)
            conn.execute(
                "INSERT INTO truck_logs (date_received, manifest_number, profile_number, truck_id, test_status, rejection_reason) VALUES (?, '019999998VOID', 'CHDTSC01', 'TRK-VOID', 'REJECTED', 'void')",
                (d_recent,),
            )
            conn.execute(
                "INSERT INTO drum_inventory (track_no, inb_prof, process_type, weight, age, voc_ppm, import_date, manifest, status, location, reject_notes) VALUES ('DRM-HIST-NOTE', 'CHDTSC01', 'DRUM', 300.0, 20, 550.0, ?, '017777777VOC', 'STORED', 'DHSA SA-3', 'Old resolved note')",
                (d_recent,),
            )
            conn.commit()
        dis._DTSC_INITIALIZED_DBS.clear()

        dash = self.client.get("/api/compliance/dtsc/dashboard").get_json()
        items = {it["item_num"]: it for it in dash["items"]}

        # Zero legacy 1996 permit citations remain anywhere
        legacy_substrings = ("Permit Section II.Q", "Permit I.L.", "Permit II.K.9", "Permit Section V.B.8", "Permit Requirement VII.D.5")
        for num, it in items.items():
            for bad in legacy_substrings:
                self.assertNotIn(bad, it["citation"], f"Item #{num} still has legacy 1996 citation: {it['citation']}")

        # Item #10 upgraded citation while keeping user-edited owner & notes intact
        self.assertIn("2026 Permit Part III Sec. 4", items[10]["citation"])
        self.assertEqual(items[10]["owner"], "Custom Owner")
        self.assertEqual(items[10]["notes"], "Keep this note")

        # Item #1 stays READY with WMU 34 appeal context (no false violation alert!)
        self.assertEqual(items[1]["effective_status"], "READY")
        self.assertEqual(items[1]["live_alert"], "")
        self.assertIn("Under Appeal", items[1]["citation"])
        self.assertIn("appeal", items[1]["live_summary"].lower())

        # Item #11 shows % of 1,670-drum cap and flags >=500 ppmw VOC drum
        self.assertIn("1,670-drum cap", items[11]["live_summary"])
        self.assertIn("500 ppmw VOC", items[11]["live_alert"])

        # Item #16 excludes void truck_logs & non-rejected drum_inventory rows
        ds16 = self.client.get("/api/compliance/dtsc/item/16/live").get_json()
        mfs_16 = {r["Manifest #"] for r in ds16["rows"]}
        tracks_16 = {r["Load / Track #"] for r in ds16["rows"]}
        self.assertIn("019999999REJ", mfs_16)
        self.assertNotIn("019999998VOID", mfs_16)
        self.assertNotIn("DRM-HIST-NOTE", tracks_16)


if __name__ == "__main__":
    unittest.main()
