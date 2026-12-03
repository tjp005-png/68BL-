"""Unit & integration tests for 68BL Safety Portal: HazCom Chemical Inventory & 30-Yr SDS Archive."""

import io
import os
import sqlite3
import tempfile
import unittest
from datetime import date

import openpyxl
from reportlab.pdfgen import canvas

os.environ["TESTING"] = "True"


def _make_sds_pdf_bytes(lines: list[str]) -> bytes:
    """Create a real readable multi-line PDF in memory using reportlab."""
    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    y = 760
    for ln in lines:
        c.drawString(50, y, ln)
        y -= 18
    c.showPage()
    c.save()
    return buf.getvalue()


class TestSafetySdsPortal(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp_dir = tempfile.TemporaryDirectory()
        cls.db_path = os.path.join(cls.tmp_dir.name, "unit_test_safety.db")
        cls.local_vault = os.path.join(cls.tmp_dir.name, "sds_local")
        cls.mirror_vault = os.path.join(cls.tmp_dir.name, "sds_mirror")
        cls.mock_i_drive = os.path.join(cls.tmp_dir.name, "mock_i_drive")
        os.makedirs(cls.mock_i_drive, exist_ok=True)

        cls.prev_env = {
            "DB_PATH": os.environ.get("DB_PATH"),
            "SAFETY_SDS_LOCAL_DIR": os.environ.get("SAFETY_SDS_LOCAL_DIR"),
            "SAFETY_SDS_MIRROR_DIR": os.environ.get("SAFETY_SDS_MIRROR_DIR"),
            "SAFETY_I_DRIVE_MSDS_ROOT": os.environ.get("SAFETY_I_DRIVE_MSDS_ROOT"),
        }
        os.environ["DB_PATH"] = cls.db_path
        os.environ["SAFETY_SDS_LOCAL_DIR"] = cls.local_vault
        os.environ["SAFETY_SDS_MIRROR_DIR"] = cls.mirror_vault
        os.environ["SAFETY_I_DRIVE_MSDS_ROOT"] = cls.mock_i_drive

        import shared_state

        cls.prev_shared_db = shared_state.DB_PATH
        shared_state.DB_PATH = cls.db_path

        # Populate a realistic synthetic mock I:\ drive inside tmp_dir
        cls._build_mock_i_drive(cls.mock_i_drive)

        import app as app_mod

        app_mod.upgrade_db()
        cls.app = app_mod.app
        cls.app.config["TESTING"] = True
        cls.client = cls.app.test_client()

    @classmethod
    def _build_mock_i_drive(cls, root: str):
        # 1. Sample matched PDF for pH 13 buffer (16251 -> FSH162532...)
        ph13_bytes = _make_sds_pdf_bytes([
            "SAFETY DATA SHEET",
            "Section 1. Identification: Buffer, Reference Standard, pH 13.00",
            "Hazard(s) Identification",
            "Signal Word: DANGER",
            "H290 H314 H318",
            "Composition/Information on Ingredients: CAS 1310-73-2",
            "First-Aid Measures | Accidental Release Measures",
            "Revision Date: 2022-07-07",
        ])
        with open(os.path.join(root, "FSH162532_MTR_AGHS_EN_070722_001056_Buffer_pH_13.pdf"), "wb") as f:
            f.write(ph13_bytes)

        # 2. Sample orphaned historical PDF in MSDS DOCUMENTS subfolder
        os.makedirs(os.path.join(root, "MSDS DOCUMENTS"), exist_ok=True)
        orphan_bytes = _make_sds_pdf_bytes([
            "MATERIAL SAFETY DATA SHEET",
            "Product Name: Mercury Calibration Standard",
            "CAS 7439-97-6",
            "Prepared: 2009-07-20",
        ])
        with open(os.path.join(root, "MSDS DOCUMENTS", "Mercury_Legacy_2009.pdf"), "wb") as f:
            f.write(orphan_bytes)

        # 3. Synthetic BL HazCom MSDS Chemical Inventory LABORATORY_SITE.xlsx
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "MSDS INVENTORY"
        ws.cell(6, 1, "Chemical Name")
        ws.cell(6, 2, "Manufacturer")
        ws.cell(6, 3, "MSDS Date")
        ws.cell(6, 5, "GHS")
        ws.cell(6, 6, "Location")
        ws.cell(6, 7, "Signal Word")
        ws.cell(6, 8, "H")
        ws.cell(6, 9, "F")
        ws.cell(6, 10, "R")
        ws.cell(6, 11, "O")
        ws.cell(6, 12, "AMOUNT")
        ws.cell(6, 13, "Quantity")

        ws.append(["Glacial Acetic Acid (Legacy)", "Fisher Scientific", "2008-02-08", None, "", "Removed from service", "DANGER", 3, 2, 0, "", "2.5 L", 0])
        ws.append(["Buffer Solution, pH 13 (1625-1)", "Ricca Chemical", "2015-05-01", None, "Y", "Lab A", "DANGER", 3, 0, 0, "", "4 L", 1])
        wb.save(os.path.join(root, "BL HazCom MSDS Chemical Inventory LABORATORY_SITE.xlsx"))

    @classmethod
    def tearDownClass(cls):
        import shared_state

        shared_state.DB_PATH = cls.prev_shared_db
        for k, v in cls.prev_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        try:
            cls.tmp_dir.cleanup()
        except Exception:
            pass

    def _conn(self):
        c = sqlite3.connect(self.db_path)
        c.row_factory = sqlite3.Row
        return c

    def test_01_seed_coverage_excludes_ppe_keeps_zero_qty_and_flags_articles(self):
        resp = self.client.get("/api/safety/sds")
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertTrue(data["success"])

        active = data["active"]
        names = [c["chemical_name"] for c in active]
        cats = {c["catalog_number"] for c in active}

        # Non-chemical PPE / cups / jars must NOT appear
        joined = " | ".join(names).upper()
        self.assertNotIn("BOOT", joined)
        self.assertNotIn("GLOVE", joined)
        self.assertNotIn("SAFETY GLASSES", joined)
        self.assertNotIn("SPECIMEN CUP", joined)

        # Zero-stock active chemicals from 2026-10-31 MUST be retained in ACTIVE
        self.assertIn("AC423790025", cats)  # HCl 2.5 L Qty 0 Weekly
        self.assertIn("790032", cats)       # Sodium Thiosulfate Qty 0 Weekly
        self.assertIn("CALGASBWT-HCN", cats)

        # Multi-department coverage
        depts = {c["department"] for c in active}
        self.assertTrue({"LAB", "STU", "TR", "LANDFILL", "SAFETY"}.issubset(depts))

        # Drager tube & pH strip accurately tracked as OSHA HCS Article
        drager = next(c for c in active if c["catalog_number"] == "TUBEDRAHYCA")
        self.assertEqual(drager["is_article"], 1)
        self.assertEqual(drager["sds_state"], "ARTICLE_INFO")

        # Linked Lab Inventory item check (Acetone A181 or Sulfuric Acid)
        h2so4 = next(c for c in active if c["catalog_number"] == "AC424520025")
        self.assertTrue(h2so4["has_lab_link"])

    def test_02_upload_pypdf_parsing_mirroring_and_non_destructive_supersede(self):
        data = self.client.get("/api/safety/sds").get_json()
        h2so4 = next(c for c in data["active"] if c["catalog_number"] == "AC424520025")
        chem_id = h2so4["id"]

        # Upload Rev 1 (2024 GHS PDF)
        rev1_bytes = _make_sds_pdf_bytes([
            "SAFETY DATA SHEET",
            "Section 1. Sulfuric Acid 95-98%",
            "2. Hazard(s) Identification",
            "Signal Word: DANGER",
            "H290 H314 H318",
            "Composition/Information on Ingredients CAS 7664-93-9",
            "First-Aid Measures | Accidental Release Measures",
            "Revision Date: 2024-03-15",
        ])
        up1 = self.client.post(
            f"/api/safety/sds/{chem_id}/upload",
            data={
                "file": (io.BytesIO(rev1_bytes), "H2SO4_2024.pdf"),
                "uploaded_by": "TP",
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(up1.status_code, 200)
        u1_json = up1.get_json()
        self.assertTrue(u1_json["success"])
        doc1_id = u1_json["upload"]["document_id"]
        self.assertEqual(u1_json["upload"]["sds_revision_date"], "2024-03-15")
        self.assertEqual(u1_json["upload"]["is_ghs_16_section"], 1)

        # Dual-mirror verification on disk
        self.assertGreaterEqual(len(os.listdir(self.local_vault)), 1)
        self.assertGreaterEqual(len(os.listdir(self.mirror_vault)), 1)

        # Stream PDF back inline
        with self.client.get(f"/safety/sds/file/{doc1_id}") as pdf_res:
            self.assertEqual(pdf_res.status_code, 200)
            self.assertEqual(pdf_res.data[:5], b"%PDF-")

        # Upload Rev 2 (2026 GHS PDF) -> must NOT delete Rev 1, must mark Rev 1 SUPERSEDED
        rev2_bytes = _make_sds_pdf_bytes([
            "SAFETY DATA SHEET",
            "Section 1. Sulfuric Acid 95-98% Updated",
            "Hazard(s) Identification",
            "Signal Word: DANGER",
            "Composition/Information on Ingredients CAS 7664-93-9",
            "Revision Date: 2026-06-01",
        ])
        up2 = self.client.post(
            f"/api/safety/sds/{chem_id}/upload",
            data={
                "file": (io.BytesIO(rev2_bytes), "H2SO4_2026.pdf"),
                "uploaded_by": "TP",
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(up2.status_code, 200)
        detail = self.client.get(f"/api/safety/sds/{chem_id}").get_json()["chemical"]
        self.assertEqual(len(detail["docs"]), 2)
        current_docs = [d for d in detail["docs"] if d["is_current"] == 1]
        superseded_docs = [d for d in detail["docs"] if d["is_current"] == 0]
        self.assertEqual(len(current_docs), 1)
        self.assertEqual(len(superseded_docs), 1)
        self.assertEqual(current_docs[0]["sds_revision_date"], "2026-06-01")
        self.assertEqual(superseded_docs[0]["id"], doc1_id)
        self.assertTrue(bool(superseded_docs[0]["retention_until_date"]))

        # Historical superseded PDF must remain viewable forever
        with self.client.get(f"/safety/sds/file/{doc1_id}") as old_pdf_res:
            self.assertEqual(old_pdf_res.status_code, 200)
            self.assertEqual(old_pdf_res.data[:5], b"%PDF-")

        # Duplicate SHA upload should be idempotently deduplicated
        dup_res = self.client.post(
            f"/api/safety/sds/{chem_id}/upload",
            data={"file": (io.BytesIO(rev2_bytes), "H2SO4_2026_dup.pdf")},
            content_type="multipart/form-data",
        ).get_json()
        self.assertTrue(dup_res["upload"]["duplicate"])

        # Section-16 Last Revision Date & Revision Date priority over Date of Issue (Ricca/MAGOX formats)
        from safety_services import extract_sds_pdf_metadata

        buf = io.BytesIO()
        cv = canvas.Canvas(buf)
        for p_idx in range(1, 5):
            if p_idx == 1:
                cv.drawString(50, 760, "SAFETY DATA SHEET")
                cv.drawString(50, 740, "Date of Issue: 12/02/2014   Revision Date: 0 5/18/2026")
                cv.drawString(50, 720, "Hazard(s) Identification | First-Aid Measures")
            elif p_idx == 4:
                cv.drawString(50, 760, "SECTION 16: Other Information")
            cv.showPage()
        cv.save()
        parsed = extract_sds_pdf_metadata(buf.getvalue(), "magox.pdf")
        self.assertEqual(parsed["sds_revision_date"], "2026-05-18")
        self.assertEqual(parsed["is_ghs_16_section"], 1)

    def test_03_archive_30_year_retention_and_restore(self):
        data = self.client.get("/api/safety/sds").get_json()
        target = next(c for c in data["active"] if c["catalog_number"] == "AC418770250")
        chem_id = target["id"]

        # Test leap-day handling (+30 years on 2024-02-29 -> 2054-02-28)
        arch_res = self.client.post(
            f"/api/safety/sds/{chem_id}/archive",
            json={"last_used_date": "2024-02-29", "notes": "Method discontinued"},
        )
        self.assertEqual(arch_res.status_code, 200)
        aj = arch_res.get_json()
        self.assertEqual(aj["status"], "ARCHIVED")
        self.assertEqual(aj["retention_until_date"], "2054-02-28")

        refreshed = self.client.get("/api/safety/sds").get_json()
        self.assertTrue(any(c["id"] == chem_id for c in refreshed["archived"]))
        self.assertFalse(any(c["id"] == chem_id for c in refreshed["active"]))

        # Restore back to active
        rest_res = self.client.post(f"/api/safety/sds/{chem_id}/restore", json={})
        self.assertEqual(rest_res.status_code, 200)
        refreshed2 = self.client.get("/api/safety/sds").get_json()
        self.assertTrue(any(c["id"] == chem_id for c in refreshed2["active"]))

    def test_04_import_mock_i_drive_preserves_legacy_and_matches_active(self):
        with self.client.session_transaction() as sess:
            sess['admin_logged_in'] = True
        res = self.client.post("/api/safety/sds/import_i_drive", json={"actor_initials": "TEST"})
        self.assertEqual(res.status_code, 200)
        body = res.get_json()
        self.assertTrue(body["available"])
        self.assertGreaterEqual(body["active_matched_docs"], 1)
        self.assertGreaterEqual(body["archived_chemicals_added"], 2)  # Acetic Acid + Orphan Mercury PDF

        dash = self.client.get("/api/safety/sds").get_json()
        ph13 = next(c for c in dash["active"] if c["catalog_number"] == "16251")
        self.assertIsNotNone(ph13["current_doc"])
        self.assertIn("Buffer_pH_13", ph13["current_doc"]["filename"])

        archived_names = " | ".join(c["chemical_name"] for c in dash["archived"])
        self.assertIn("Glacial Acetic Acid", archived_names)
        self.assertIn("Mercury Legacy 2009", archived_names)

        # Idempotent re-run creates 0 duplicates
        res2 = self.client.post("/api/safety/sds/import_i_drive", json={"actor_initials": "TEST"}).get_json()
        self.assertEqual(res2["active_matched_docs"], 0)
        self.assertEqual(res2["archived_chemicals_added"], 0)

    def test_05_sync_new_lab_chemical_and_manual_upsert(self):
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO lab_inventory_items (
                    line_no, category, item_description, vendor_name, catalog_id,
                    qty_on_hand, uom, lab_zone, usage_freq, hazard_class
                ) VALUES (99, 'LAB CHEMICALS', 'Nitric Acid 70% ACS', 'Fisher', 'A200-212', 2, 'EA', 'A LAB', 'Weekly', 'Corrosive Oxidizer')
                """
            )
            conn.commit()

        with self.client.session_transaction() as sess:
            sess['admin_logged_in'] = True
        sync_res = self.client.post("/api/safety/sds/sync_lab").get_json()
        self.assertTrue(sync_res["success"])
        self.assertGreaterEqual(sync_res["added"], 1)

        dash = self.client.get("/api/safety/sds").get_json()
        self.assertTrue(any(c["catalog_number"] == "A200-212" for c in dash["active"]))

        # Manual add validation & success
        bad_res = self.client.post("/api/safety/sds/item", json={"chemical_name": "   "})
        self.assertEqual(bad_res.status_code, 400)

        good_res = self.client.post(
            "/api/safety/sds/item",
            json={
                "chemical_name": "Diesel Fuel #2 Tank",
                "department": "SAFETY",
                "location_detail": "Generator Pad",
                "cas_number": "68476-34-6",
                "signal_word": "WARNING",
            },
        )
        self.assertEqual(good_res.status_code, 200)
        self.assertEqual(good_res.get_json()["chemical"]["chemical_name"], "Diesel Fuel #2 Tank")

    def test_06_path_traversal_blocked_and_html_and_excel_binder(self):
        # Attempt path traversal in DB document record
        with self._conn() as conn:
            chem_id = conn.execute("SELECT id FROM safety_sds_chemicals LIMIT 1").fetchone()["id"]
            cur = conn.execute(
                """
                INSERT INTO safety_sds_documents (chemical_id, filename, stored_rel_path, source_legacy_path, is_current)
                VALUES (?, 'evil.pdf', '../../app.py', '', 0)
                """,
                (chem_id,),
            )
            bad_doc_id = cur.lastrowid
            conn.commit()

        self.assertEqual(self.client.get(f"/safety/sds/file/{bad_doc_id}").status_code, 404)

        # Page HTML renders cleanly with SOP Library placeholder intact
        html_res = self.client.get("/safety")
        self.assertEqual(html_res.status_code, 200)
        html = html_res.get_data(as_text=True)
        self.assertIn("Safety Portal", html)
        self.assertIn("Safety SOP Library Ready", html)
        self.assertIn("+ Add Chemical", html)

        # Excel export binder contains all 4 compliance tabs
        xl_res = self.client.get("/api/safety/sds/export_excel")
        self.assertEqual(xl_res.status_code, 200)
        self.assertIn("spreadsheetml", xl_res.headers.get("Content-Type", ""))
        wb = openpyxl.load_workbook(io.BytesIO(xl_res.data), data_only=True)
        self.assertEqual(
            wb.sheetnames,
            [
                "Active Inventory",
                "Not In Use - 30 Yr Archive",
                "SDS Revision Vault (30-Yr)",
                "Regulatory Audit Log",
            ],
        )
        self.assertGreater(wb["Active Inventory"].max_row, 30)
        self.assertGreater(wb["Not In Use - 30 Yr Archive"].max_row, 2)

    def test_07_manifest_hydration_idempotent_and_mirror_dir_fallback(self):
        import hashlib
        import json
        import shared_state
        from safety_services import get_sds_mirror_dir, hydrate_sds_library_from_manifest

        pdf_bytes = _make_sds_pdf_bytes([
            "SAFETY DATA SHEET",
            "Hydrochloric Acid 37% ACS",
            "Signal Word: DANGER",
            "Revision Date: 2025-08-01",
        ])
        rel_name = "hydrated_hcl_test.pdf"
        with open(os.path.join(self.local_vault, rel_name), "wb") as fh:
            fh.write(pdf_bytes)
        sha = hashlib.sha256(pdf_bytes).hexdigest()

        manifest_file = os.path.join(self.tmp_dir.name, "test_manifest.json")
        with open(manifest_file, "w", encoding="utf-8") as fh:
            json.dump({
                "version": 1,
                "archived_chemicals": [
                    {
                        "chemical_name": "Archived Test Solvent 1999",
                        "catalog_number": "OLD-SOLV-99",
                        "cas_number": "67-64-1",
                        "manufacturer": "Legacy Corp",
                        "department": "LAB",
                        "location_detail": "Removed from service",
                        "qty_on_hand": "0",
                        "uom": "L",
                        "signal_word": "DANGER",
                        "ghs_compliant": 0,
                        "first_used_date": "1999-05-01",
                        "last_used_date": "2010-06-01",
                        "retention_until_date": "2040-06-01",
                        "source_system": "I_DRIVE_HAZCOM",
                    }
                ],
                "documents": [
                    {
                        "chem_name": "Hydrochloric Acid (2.5 L)",
                        "chem_catalog_number": "AC423790025",
                        "chem_status": "ACTIVE",
                        "chem_source_system": "INVENTORY_2026_10_31",
                        "filename": "Fisher_HCl_2025.pdf",
                        "stored_rel_path": rel_name,
                        "source_legacy_path": "",
                        "sha256_hash": sha,
                        "file_size_bytes": len(pdf_bytes),
                        "mime_type": "application/pdf",
                        "sds_revision_date": "2025-08-01",
                        "document_type": "SDS",
                        "is_ghs_16_section": 1,
                        "is_current": 1,
                        "uploaded_by": "ManifestSync",
                    },
                    {
                        "chem_name": "Archived Test Solvent 1999",
                        "chem_catalog_number": "OLD-SOLV-99",
                        "chem_status": "ARCHIVED",
                        "chem_source_system": "I_DRIVE_HAZCOM",
                        "filename": "Legacy_Solvent_1999.pdf",
                        "stored_rel_path": rel_name,
                        "source_legacy_path": "",
                        "sha256_hash": sha,
                        "file_size_bytes": len(pdf_bytes),
                        "mime_type": "application/pdf",
                        "sds_revision_date": "1999-05-01",
                        "document_type": "LEGACY_MSDS",
                        "is_ghs_16_section": 0,
                        "is_current": 1,
                        "uploaded_by": "Seeder",
                    },
                    {
                        "chem_name": "Acetone, Certified ACS (1 L)",
                        "chem_catalog_number": "A181",
                        "chem_status": "ACTIVE",
                        "chem_source_system": "INVENTORY_2026_10_31",
                        "filename": "Missing_On_Disk.pdf",
                        "stored_rel_path": "does_not_exist_on_disk.pdf",
                        "source_legacy_path": "",
                        "sha256_hash": "deadbeef",
                        "file_size_bytes": 123,
                        "document_type": "SDS",
                        "is_ghs_16_section": 1,
                        "is_current": 1,
                    },
                ],
            }, fh)

        with self._conn() as conn:
            r1 = hydrate_sds_library_from_manifest(conn, manifest_path=manifest_file)
            self.assertEqual(r1["archived_restored"], 1)
            self.assertEqual(r1["documents_restored"], 2)

            # Second run must be completely idempotent
            r2 = hydrate_sds_library_from_manifest(conn, manifest_path=manifest_file)
            self.assertEqual(r2["archived_restored"], 0)
            self.assertEqual(r2["documents_restored"], 0)

        hcl_doc = self.client.get("/api/safety/sds").get_json()
        hcl_row = next(c for c in hcl_doc["active"] if c["catalog_number"] == "AC423790025")
        self.assertEqual(hcl_row["sds_state"], "CURRENT")
        with self.client.get(f"/safety/sds/file/{hcl_row['current_doc']['id']}") as res:
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.data[:5], b"%PDF-")

        # Verify mirror fallback uses shared_state.UPLOADS_DIR when outside APP_DIR
        prev_testing = os.environ.get("TESTING")
        prev_mirror_env = os.environ.get("SAFETY_SDS_MIRROR_DIR")
        prev_uploads = getattr(shared_state, "UPLOADS_DIR", None)
        try:
            os.environ["TESTING"] = "false"
            os.environ.pop("SAFETY_SDS_MIRROR_DIR", None)
            external_uploads = os.path.abspath(os.path.join(self.tmp_dir.name, "external_uploads"))
            shared_state.UPLOADS_DIR = external_uploads
            self.assertEqual(get_sds_mirror_dir(), os.path.join(external_uploads, "sds_library"))
        finally:
            if prev_testing is not None:
                os.environ["TESTING"] = prev_testing
            else:
                os.environ.pop("TESTING", None)
            if prev_mirror_env is not None:
                os.environ["SAFETY_SDS_MIRROR_DIR"] = prev_mirror_env
            shared_state.UPLOADS_DIR = prev_uploads

    def test_08_preview_endpoint_and_dotted_and_short_slash_date_parsing(self):
        from safety_services import extract_sds_pdf_metadata

        # 1. MilliporeSigma dotted DMY format (Revision Date 25.08.2026) -> /api/safety/sds/preview
        buf_dot = io.BytesIO()
        cv1 = canvas.Canvas(buf_dot)
        cv1.drawString(50, 760, "SAFETY DATA SHEET")
        cv1.drawString(50, 740, "Version 8.5   Revision Date 25.08.2026   Print Date 26.08.2026")
        cv1.drawString(50, 720, "Hazard(s) Identification | First-Aid Measures")
        cv1.showPage()
        cv1.save()

        prev_res = self.client.post(
            "/api/safety/sds/preview",
            data={"file": (io.BytesIO(buf_dot.getvalue()), "110024_SET_SDS_SG_EN.pdf")},
            content_type="multipart/form-data",
        )
        self.assertEqual(prev_res.status_code, 200)
        prev_json = prev_res.get_json()
        self.assertTrue(prev_json["success"])
        self.assertEqual(prev_json["metadata"]["sds_revision_date"], "2026-08-25")
        self.assertEqual(prev_json["metadata"]["document_type"], "SDS")

        # Invalid extension blocked with HTTP 400
        bad_res = self.client.post(
            "/api/safety/sds/preview",
            data={"file": (io.BytesIO(b"hello"), "bad.exe")},
            content_type="multipart/form-data",
        )
        self.assertEqual(bad_res.status_code, 400)

        # 2. Short single-digit month slash format followed by newline ("Revised: 5/21/2015\n")
        buf_short = io.BytesIO()
        cv2 = canvas.Canvas(buf_short)
        cv2.drawString(50, 760, "SAFETY DATA SHEET")
        cv2.drawString(50, 740, "Page 1 of 5 Revised: 5/21/2015")
        cv2.drawString(50, 720, "Poison Control System | First-Aid Measures")
        cv2.showPage()
        cv2.save()
        parsed_short = extract_sds_pdf_metadata(buf_short.getvalue(), "akp.pdf")
        self.assertEqual(parsed_short["sds_revision_date"], "2015-05-21")

        # 3. Uploading an undated PDF, then re-uploading duplicate with date fills in sds_revision_date
        chem_id = self.client.get("/api/safety/sds").get_json()["gaps"][0]["id"]
        buf_undated = io.BytesIO()
        cv3 = canvas.Canvas(buf_undated)
        cv3.drawString(50, 760, "SAFETY DATA SHEET")
        cv3.drawString(50, 740, "Blank Rev Sheet | First-Aid Measures")
        cv3.showPage()
        cv3.save()
        undated_pdf = buf_undated.getvalue()
        up1 = self.client.post(
            f"/api/safety/sds/{chem_id}/upload",
            data={"file": (io.BytesIO(undated_pdf), "undated_test.pdf")},
            content_type="multipart/form-data",
        ).get_json()
        self.assertTrue(up1["success"])
        self.assertEqual(up1["upload"]["sds_revision_date"], "")

        up_dup = self.client.post(
            f"/api/safety/sds/{chem_id}/upload",
            data={
                "file": (io.BytesIO(undated_pdf), "undated_test.pdf"),
                "sds_revision_date": "2026-09-01",
            },
            content_type="multipart/form-data",
        ).get_json()
        self.assertTrue(up_dup["success"])
        self.assertTrue(up_dup["upload"]["duplicate"])
        detail = self.client.get(f"/api/safety/sds/{chem_id}").get_json()["chemical"]
        self.assertEqual(detail["current_doc"]["sds_revision_date"], "2026-09-01")


if __name__ == "__main__":
    unittest.main(verbosity=2)
