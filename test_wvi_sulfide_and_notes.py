"""Unit tests for dual-layout WVI sulfide parsing, WVI mtime/unpoison sync, and editable WVI notes_revisions."""

from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from contextlib import closing

import openpyxl

os.environ["TESTING"] = "True"


def _write_legacy_style_wvi_xlsx(path: str, profile: str, col2_sulfide: str | None, col4_quant: str | None = None, notes: str | None = None):
    """Create a workbook matching the legacy .xls row/column layout for isolated unit tests."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "WVI"
    ws.cell(row=4, column=1, value="PROFILE")
    ws.cell(row=4, column=2, value=profile)
    ws.cell(row=6, column=1, value="GENERATOR NAME")
    ws.cell(row=6, column=2, value="LEGACY TEST GEN")
    ws.cell(row=8, column=1, value="WASTE NAME")
    ws.cell(row=8, column=2, value="LEGACY FILTERCAKE")
    ws.cell(row=24, column=2, value="pH Range")
    ws.cell(row=24, column=3, value=4.0)
    ws.cell(row=24, column=4, value="TO")
    ws.cell(row=24, column=5, value=10.0)
    ws.cell(row=25, column=2, value="SULFIDES")
    if col2_sulfide is not None:
        ws.cell(row=25, column=3, value=col2_sulfide)
    if col4_quant is not None:
        ws.cell(row=25, column=5, value=col4_quant)
    ws.cell(row=26, column=2, value="CYANIDE")
    ws.cell(row=26, column=3, value="NEG")
    ws.cell(row=27, column=2, value="FREE LIQUIDS")
    ws.cell(row=27, column=3, value="NEG")
    if notes:
        ws.cell(row=40, column=1, value="NOTES/REVISIONS")
        ws.cell(row=40, column=2, value=notes)
    wb.save(path)


class TestWviSulfideAndNotes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp_dir = tempfile.TemporaryDirectory()
        cls.db_path = os.path.join(cls.tmp_dir.name, "unit_wvi_notes.db")
        cls.wvi_dir = os.path.join(cls.tmp_dir.name, "wvi_folder")
        os.makedirs(cls.wvi_dir, exist_ok=True)

        cls.prev_env = {
            "DB_PATH": os.environ.get("DB_PATH"),
            "WVI_DIR": os.environ.get("WVI_DIR"),
        }
        os.environ["DB_PATH"] = cls.db_path
        os.environ["WVI_DIR"] = cls.wvi_dir

        import shared_state
        cls.shared_state = shared_state
        cls.prev_shared_db = shared_state.DB_PATH
        shared_state.DB_PATH = cls.db_path

        import app as app_mod
        import database as db_mod
        cls.app_mod = app_mod
        cls.db_mod = db_mod

        cls.flask_app = app_mod.app
        cls.flask_app.config["TESTING"] = True
        cls.client = cls.flask_app.test_client()

        app_mod.upgrade_db(force=True)
        db_mod.clear_excel_cache()

    @classmethod
    def tearDownClass(cls):
        for k, v in cls.prev_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        cls.shared_state.DB_PATH = cls.prev_shared_db
        cls.db_mod.clear_excel_cache()
        try:
            cls.tmp_dir.cleanup()
        except Exception:
            pass

    def _clear_wvi_dir(self):
        for fn in os.listdir(self.wvi_dir):
            try:
                os.remove(os.path.join(self.wvi_dir, fn))
            except OSError:
                pass
        self.db_mod.clear_excel_cache()

    def test_01_legacy_layout_parses_no_quant_required_and_enriches_profile(self):
        from database import enrich_profile_from_wvi, get_db_connection
        from profile_services import get_merged_profile_data

        self._clear_wvi_dir()
        prof = "WVI-LEG-NQ"
        _write_legacy_style_wvi_xlsx(
            os.path.join(self.wvi_dir, f"{prof}.xlsx"),
            prof,
            col2_sulfide="POS",
            col4_quant="NO QUANT. REQUIRED",
            notes="Legacy sulfide quant exempted",
        )

        with closing(get_db_connection()) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO profiles (profile_number, generator, win_code, sulfide, is_user_modified, status) VALUES (?, ?, ?, 'No', 0, 'ACTIVE')",
                (prof, "ACME", "CBP"),
            )
            conn.commit()
            enrich_profile_from_wvi(conn, prof, commit=True)
            p_row = conn.execute("SELECT sulfide FROM profiles WHERE profile_number = ?", (prof,)).fetchone()
            w_row = conn.execute("SELECT sulfides, notes_revisions FROM profile_wvi WHERE profile = ?", (prof,)).fetchone()
            merged = get_merged_profile_data(conn, prof)

        self.assertEqual(w_row["sulfides"], "No Quant Required")
        self.assertEqual(p_row["sulfide"], "No Quant Required")
        self.assertEqual(merged["sulfide"], "No Quant Required")
        self.assertEqual(merged["notes_revisions"], "Legacy sulfide quant exempted")

    def test_02_modern_xlsx_layout_round_trip_with_generate_wvi_excel(self):
        from database import enrich_profile_from_wvi, get_db_connection
        from excel_exports import generate_wvi_excel

        self._clear_wvi_dir()
        prof = "WVI-MOD-XLSX"
        with closing(get_db_connection()) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO profiles
                    (profile_number, generator, waste_description, win_code, voc_percentage, ph_range,
                     sulfide, cyanide, free_liquids, notes_revisions, is_user_modified, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 'ACTIVE')
                """,
                (prof, "MODERN GEN", "SLUDGE", "CBP", 216.0, "4.0 - 10.0", "No Quant Required", "No", "No", "SULFIDE TESTING COMPLETE 7.31.26 - CHANGED TO NO QUANT REQUIRED"),
            )
            conn.commit()

        buf, fname = generate_wvi_excel(prof)
        self.assertIsNotNone(buf)
        xlsx_path = os.path.join(self.wvi_dir, fname)
        with open(xlsx_path, "wb") as fh:
            fh.write(buf.getvalue())

        # Clear profile fields & reset user-mod flag to prove modern .xlsx WVI sync restores everything cleanly
        with closing(get_db_connection()) as conn:
            conn.execute("DELETE FROM profile_wvi WHERE profile = ?", (prof,))
            conn.execute(
                "UPDATE profiles SET sulfide = 'No', ph_range = NULL, voc_percentage = 0.0, notes_revisions = NULL, is_user_modified = 0 WHERE profile_number = ?",
                (prof,),
            )
            conn.commit()
            self.db_mod.clear_excel_cache()
            enrich_profile_from_wvi(conn, prof, commit=True)

            w_row = conn.execute("SELECT * FROM profile_wvi WHERE profile = ?", (prof,)).fetchone()
            p_row = conn.execute("SELECT sulfide, ph_range, voc_percentage FROM profiles WHERE profile_number = ?", (prof,)).fetchone()

        self.assertEqual(w_row["sulfides"], "No Quant Required")
        self.assertEqual(w_row["ph_min"], 4.0)
        self.assertEqual(w_row["ph_max"], 10.0)
        self.assertEqual(w_row["voc_ppm"], 216.0)
        self.assertIn("CHANGED TO NO QUANT REQUIRED", w_row["notes_revisions"])
        self.assertEqual(p_row["sulfide"], "No Quant Required")

    def test_03_newest_mtime_wins_and_unpoisons_missing_cache(self):
        from database import enrich_profile_from_wvi, get_db_connection

        self._clear_wvi_dir()
        prof = "WVI-DUP-MTIME"
        old_xls = os.path.join(self.wvi_dir, f"{prof}.xls")
        new_xlsx = os.path.join(self.wvi_dir, f"{prof}.xlsx")

        _write_legacy_style_wvi_xlsx(old_xls, prof, col2_sulfide="NEG")
        _write_legacy_style_wvi_xlsx(new_xlsx, prof, col2_sulfide="NEG", col4_quant="QUANT REQUIRED", notes="Updated WVI")

        # Set explicit mtimes so .xlsx is newer than .xls
        os.utime(old_xls, (1700000000, 1700000000))
        os.utime(new_xlsx, (1700005000, 1700005000))

        with closing(get_db_connection()) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO profiles (profile_number, generator, win_code, sulfide, is_user_modified, status) VALUES (?, ?, ?, 'No', 0, 'ACTIVE')",
                (prof, "DUP GEN", "CBP"),
            )
            # Simulate legacy poisoned row (is_synced=1 with NULL filename)
            conn.execute(
                "INSERT OR REPLACE INTO profile_wvi (profile, filename, is_synced) VALUES (?, NULL, 1)",
                (prof,),
            )
            conn.commit()
            self.db_mod.clear_excel_cache()

            enrich_profile_from_wvi(conn, prof, commit=True)
            w_row = conn.execute("SELECT filename, sulfides, file_mtime FROM profile_wvi WHERE profile = ?", (prof,)).fetchone()
            p_row = conn.execute("SELECT sulfide FROM profiles WHERE profile_number = ?", (prof,)).fetchone()

        self.assertEqual(w_row["filename"], f"{prof}.xlsx")
        self.assertEqual(w_row["sulfides"], "Quant Required")
        self.assertIsNotNone(w_row["file_mtime"])
        self.assertEqual(p_row["sulfide"], "Quant Required")

        # Now update new_xlsx content and advance mtime -> next search/enrich refreshes automatically
        _write_legacy_style_wvi_xlsx(new_xlsx, prof, col2_sulfide="POS", col4_quant="NO QUANT REQUIRED")
        os.utime(new_xlsx, (1700009000, 1700009000))
        self.db_mod.clear_excel_cache()

        res = self.client.get(f"/api/profile/search?q={prof}")
        self.assertEqual(res.status_code, 200)
        items = res.get_json()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["sulfide"], "No Quant Required")

    def test_04_blank_wvi_sulfide_resolves_to_not_specified(self):
        from database import enrich_profile_from_wvi, get_db_connection

        self._clear_wvi_dir()
        prof = "WVI-BLANK-SULF"
        _write_legacy_style_wvi_xlsx(os.path.join(self.wvi_dir, f"{prof}.xlsx"), prof, col2_sulfide=None)

        with closing(get_db_connection()) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO profiles (profile_number, generator, win_code, sulfide, is_user_modified, status) VALUES (?, ?, ?, 'No', 0, 'ACTIVE')",
                (prof, "CNIA GEN", "CNIA"),
            )
            conn.commit()
            enrich_profile_from_wvi(conn, prof, commit=True)
            p_row = conn.execute("SELECT sulfide FROM profiles WHERE profile_number = ?", (prof,)).fetchone()

        self.assertEqual(p_row["sulfide"], "Not Specified")

    def test_05_editable_notes_revisions_saves_searches_and_exports(self):
        from database import get_db_connection
        from profile_services import get_merged_profile_data
        import io

        self._clear_wvi_dir()
        prof = "WVI-EDIT-NOTES"
        note_text = "Lab revised 12/01/26: Sulfide changed to NO QUANT REQUIRED."

        res_post = self.client.post(
            "/add_master_profile",
            data={
                "profile_number": prof,
                "generator": "NOTES TEST GEN",
                "waste_description": "FILTER CAKE",
                "win_code": "CBP",
                "voc_percentage": "15",
                "status": "ACTIVE",
                "cyanide": "No",
                "sulfide": "No Quant Required",
                "free_liquids": "No",
                "ldr_required": "No",
                "shipping_container_type": "Bulk Solid",
                "notes_revisions": note_text,
            },
            follow_redirects=False,
        )
        self.assertIn(res_post.status_code, (200, 302))

        with closing(get_db_connection()) as conn:
            row = conn.execute("SELECT notes_revisions, sulfide, is_user_modified FROM profiles WHERE profile_number = ?", (prof,)).fetchone()
            merged = get_merged_profile_data(conn, prof)

        self.assertEqual(row["notes_revisions"], note_text)
        self.assertEqual(row["sulfide"], "No Quant Required")
        self.assertEqual(row["is_user_modified"], 1)
        self.assertEqual(merged["notes_revisions"], note_text)

        search_res = self.client.get(f"/api/profile/search?q={prof}")
        self.assertEqual(search_res.status_code, 200)
        self.assertEqual(search_res.get_json()[0]["notes_revisions"], note_text)

        wvi_dl = self.client.get(f"/api/profile/{prof}/wvi")
        self.assertEqual(wvi_dl.status_code, 200)
        wb = openpyxl.load_workbook(io.BytesIO(wvi_dl.data), data_only=True)
        ws = wb.active
        all_cells = [str(cell or "") for row_vals in ws.iter_rows(values_only=True) for cell in row_vals if cell is not None]
        joined_text = "\n".join(all_cells).upper()
        self.assertIn("SULFIDE CHANGED TO NO QUANT REQUIRED", joined_text)
        self.assertIn("NO QUANT REQUIRED", joined_text)

        # Workspace HTML exposes the new editable field & Not Specified option
        ws_html = self.client.get("/approvals").get_data(as_text=True)
        self.assertIn('id="form-notes-revisions"', ws_html)
        self.assertIn('value="Not Specified"', ws_html)

    def test_06_wvi_export_ph_inequality_and_conglomerated_unloading_handling(self):
        import io
        from database import enrich_profile_from_wvi, get_db_connection
        from excel_exports import generate_wvi_excel

        self._clear_wvi_dir()
        prof_acid = "WVI-ACID-LT2"
        prof_base = "WVI-BASE-GE125"
        with closing(get_db_connection()) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO profiles
                    (profile_number, generator, waste_description, win_code, voc_percentage, ph_range,
                     unloading_instructions, special_handling, is_user_modified, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, 'ACTIVE')
                """,
                (prof_acid, "ACID GEN", "ACIDIC LIQUID", "CBPS", 0.0, "<2.0", "DIRECT TO BAY 3", "DUST CONTROL"),
            )
            conn.execute(
                """
                INSERT OR REPLACE INTO profiles
                    (profile_number, generator, waste_description, win_code, voc_percentage, ph_range,
                     unloading_instructions, special_handling, is_user_modified, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, 'ACTIVE')
                """,
                (prof_base, "BASE GEN", "CAUSTIC SOLID", "CBP", 0.0, ">=12.5", "", ""),
            )
            conn.commit()

        # 1. Verify <2.0 pH exports as '<2.0' (NOT '2.0 - 2.0') and Unloading & Handling conglomerates on ONE row
        buf, fname = generate_wvi_excel(prof_acid)
        self.assertIsNotNone(buf)
        wb = openpyxl.load_workbook(io.BytesIO(buf.getvalue()), data_only=True)
        ws = wb.active

        kv_map = {}
        labels = []
        for r in ws.iter_rows(values_only=True):
            if r and r[0]:
                lbl = str(r[0]).strip()
                labels.append(lbl)
                kv_map[lbl] = str(r[1] or "").strip() if len(r) > 1 else ""
            if r and len(r) > 3 and r[2]:
                lbl2 = str(r[2]).strip()
                labels.append(lbl2)
                kv_map[lbl2] = str(r[3] or "").strip()

        self.assertEqual(kv_map.get("pH Range:"), "<2.0")
        self.assertIn("Unloading & Handling Instructions:", kv_map)
        self.assertEqual(kv_map["Unloading & Handling Instructions:"], "DIRECT TO BAY 3 (DUST CONTROL)")
        self.assertNotIn("Handling Instructions:", labels)
        self.assertNotIn("Unloading Instructions:", labels)

        # Round-trip re-import via sync_profile_from_wvi_file parses '<2.0' -> (0.0, 2.0) and restores conglomerated line
        xlsx_path = os.path.join(self.wvi_dir, fname)
        with open(xlsx_path, "wb") as fh:
            fh.write(buf.getvalue())
        with closing(get_db_connection()) as conn:
            conn.execute("DELETE FROM profile_wvi WHERE profile = ?", (prof_acid,))
            conn.execute("UPDATE profiles SET is_user_modified = 0 WHERE profile_number = ?", (prof_acid,))
            conn.commit()
            self.db_mod.clear_excel_cache()
            enrich_profile_from_wvi(conn, prof_acid, commit=True)
            w_row = conn.execute("SELECT ph_min, ph_max, unloading_instructions FROM profile_wvi WHERE profile = ?", (prof_acid,)).fetchone()
        self.assertEqual(w_row["ph_min"], 0.0)
        self.assertEqual(w_row["ph_max"], 2.0)
        self.assertEqual(w_row["unloading_instructions"], "DIRECT TO BAY 3 (DUST CONTROL)")

        # 2. Verify >=12.5 pH and default CBP unloading instruction match data screen
        buf2, _ = generate_wvi_excel(prof_base)
        wb2 = openpyxl.load_workbook(io.BytesIO(buf2.getvalue()), data_only=True)
        ws2 = wb2.active
        kv2 = {}
        for r in ws2.iter_rows(values_only=True):
            if r and r[0]:
                kv2[str(r[0]).strip()] = str(r[1] or "").strip() if len(r) > 1 else ""
            if r and len(r) > 3 and r[2]:
                kv2[str(r[2]).strip()] = str(r[3] or "").strip()
        self.assertEqual(kv2.get("pH Range:"), ">=12.5")
        self.assertEqual(kv2.get("Unloading & Handling Instructions:"), "DIRECT WASTE TO LANDFILL")

    def test_07_sulfide_reactive_required_at_500ppm(self):
        """Reactive sulfide must be required at >= 500 mg/kg (not 1000 mg/kg) across UI, API, and stats."""
        from profile_services import calculate_sulfide_summary_stats, REACTIVE_SULFIDE_TRIGGER_PPM

        self.assertEqual(REACTIVE_SULFIDE_TRIGGER_PPM, 500.0)
        prof = "SULFIDE-500-TEST"

        # 1. Total < 500 saves cleanly without reactive sulfide
        res_ok_low = self.client.post(
            f"/api/profile/{prof}/sulfide_log",
            json={"total_sulfide": 499.9, "reactive_sulfide": None, "lab_number": "LAB-1"},
        )
        self.assertEqual(res_ok_low.status_code, 200)
        self.assertTrue(res_ok_low.get_json()["success"])

        # 2. Total == 500 without reactive sulfide is rejected (400)
        res_block_500 = self.client.post(
            f"/api/profile/{prof}/sulfide_log",
            json={"total_sulfide": 500.0, "reactive_sulfide": None, "lab_number": "LAB-2"},
        )
        self.assertEqual(res_block_500.status_code, 400)
        self.assertIn("500", res_block_500.get_json().get("error", ""))

        # 3. Total == 650 (previously <= 1000!) without reactive sulfide is rejected (400)
        res_block_650 = self.client.post(
            f"/api/profile/{prof}/sulfide_log",
            json={"total_sulfide": 650.0, "reactive_sulfide": "", "lab_number": "LAB-3"},
        )
        self.assertEqual(res_block_650.status_code, 400)

        # 4. Total == 650 WITH reactive sulfide saves cleanly (200)
        res_ok_650 = self.client.post(
            f"/api/profile/{prof}/sulfide_log",
            json={"total_sulfide": 650.0, "reactive_sulfide": 210.0, "lab_number": "LAB-3"},
        )
        self.assertEqual(res_ok_650.status_code, 200)
        body_650 = res_ok_650.get_json()
        self.assertTrue(body_650["success"])
        log_650_id = body_650["logs"][-1]["id"]

        # 5. PUT trying to clear reactive_sulfide on a >= 500 row is rejected (400)
        res_put_bad = self.client.put(
            f"/api/profile/sulfide_log/{log_650_id}",
            json={"total_sulfide": 650.0, "reactive_sulfide": None},
        )
        self.assertEqual(res_put_bad.status_code, 400)

        # 6. Stats safeguard: 5 legacy samples with one >= 500 missing reactive must NOT approve
        stats_missing = calculate_sulfide_summary_stats([
            {"total_sulfide": 300.0, "reactive_sulfide": None},
            {"total_sulfide": 350.0, "reactive_sulfide": None},
            {"total_sulfide": 400.0, "reactive_sulfide": None},
            {"total_sulfide": 450.0, "reactive_sulfide": None},
            {"total_sulfide": 600.0, "reactive_sulfide": None},
        ])
        self.assertEqual(stats_missing["missing_reactive_count"], 1)
        self.assertFalse(stats_missing["reactive_pass"])
        self.assertEqual(stats_missing["approval_status"], "MISSING_REACTIVE")

        # 5 samples all < 500 with no reactive still approve cleanly
        stats_all_low = calculate_sulfide_summary_stats([
            {"total_sulfide": 300.0, "reactive_sulfide": None},
            {"total_sulfide": 350.0, "reactive_sulfide": None},
            {"total_sulfide": 400.0, "reactive_sulfide": None},
            {"total_sulfide": 450.0, "reactive_sulfide": None},
            {"total_sulfide": 499.0, "reactive_sulfide": None},
        ])
        self.assertEqual(stats_all_low["missing_reactive_count"], 0)
        self.assertTrue(stats_all_low["reactive_pass"])
        self.assertEqual(stats_all_low["approval_status"], "APPROVED")

        # 7. UI renders 500 ppm threshold and zero stale 1000 ppm sulfide labels
        html = self.client.get("/approvals").get_data(as_text=True)
        self.assertIn("const REACTIVE_SULFIDE_TRIGGER_PPM = 500;", html)
        self.assertIn("N/A (&lt;500)", html)
        self.assertNotIn("<=1000", html)
        self.assertNotIn("≤1000", html)
        self.assertNotIn("exceeds 1000 mg/kg", html)

    def test_08_voc_log_gc_dual_entry_edit_delete_and_compliance(self):
        """VOC Log supports Analyzer-only, GC-only, both on same CP1, edit/admin-delete, GC=0.0 WVI precedence, and compliance watchlist."""
        import io
        from database import get_db_connection
        from excel_exports import generate_wvi_excel

        prof = "VOC-GC-TEST-1"
        with closing(get_db_connection()) as conn:
            conn.execute("DELETE FROM voc_analyzer_logs WHERE profile_number = ?", (prof,))
            conn.execute(
                "INSERT OR REPLACE INTO profiles (profile_number, generator, win_code, voc_percentage, status, is_user_modified) "
                "VALUES (?, 'GC GEN', 'CBP', 25.0, 'ACTIVE', 1)",
                (prof,),
            )
            conn.commit()

        # 1. Rejects POST with neither Analyzer VOC nor GC VOC
        res_empty = self.client.post(
            f"/api/profile/{prof}/voc_analyzer",
            json={"cp1_number": "134900", "voc_analyzer_value": "", "gc_voc_value": None, "notes": "Missing"},
        )
        self.assertEqual(res_empty.status_code, 400)

        # 2. GC-only entry succeeds (even with 0.0 or decimal)
        res_gc_only = self.client.post(
            f"/api/profile/{prof}/voc_analyzer",
            json={"cp1_number": "134901", "voc_analyzer_value": None, "gc_voc_value": 612.5, "notes": "GC confirmation"},
        )
        self.assertEqual(res_gc_only.status_code, 200)
        gc_only_id = res_gc_only.get_json()["id"]

        # 3. Analyzer-only entry succeeds, then PUT adds GC confirmation (0.0 non-detect) onto same row
        res_an = self.client.post(
            f"/api/profile/{prof}/voc_analyzer",
            json={"cp1_number": "134902", "voc_analyzer_value": 120.0, "gc_voc_value": None, "notes": "Initial screen"},
        )
        self.assertEqual(res_an.status_code, 200)
        an_id = res_an.get_json()["id"]

        res_put = self.client.put(
            f"/api/profile/voc_analyzer/{an_id}",
            json={"cp1_number": "134902", "voc_analyzer_value": 120.0, "gc_voc_value": 0.0, "notes": "GC confirmed ND"},
        )
        self.assertEqual(res_put.status_code, 200)

        # Verify GET returns both rows with gc_voc_value intact
        rows = self.client.get(f"/api/profile/{prof}/voc_analyzer").get_json()
        by_cp1 = {r["cp1_number"]: r for r in rows}
        self.assertIsNone(by_cp1["134901"]["voc_analyzer_value"])
        self.assertEqual(by_cp1["134901"]["gc_voc_value"], 612.5)
        self.assertEqual(by_cp1["134902"]["voc_analyzer_value"], 120.0)
        self.assertEqual(by_cp1["134902"]["gc_voc_value"], 0.0)

        # 4. Compliance watchlist detects GC-only >= 500 ppmw as violation with Lab VOC Log (GC) source
        ov_res = self.client.get("/api/compliance/overview")
        self.assertEqual(ov_res.status_code, 200)
        wl = ov_res.get_json()["watchlist"]
        gc_alerts = [a for a in wl["voc_alerts"] if a.get("profile") == prof and a.get("ref_id") == "CP1 #134901"]
        self.assertEqual(len(gc_alerts), 1)
        self.assertEqual(gc_alerts[0]["source"], "Lab VOC Log (GC)")
        self.assertTrue(gc_alerts[0]["is_violation"])
        self.assertAlmostEqual(gc_alerts[0]["voc_ppm"], 612.5, places=1)

        # 5. DELETE requires Admin auth (401 unauthenticated, 200 when Admin)
        res_del_unauth = self.client.delete(f"/api/profile/voc_analyzer/{gc_only_id}")
        self.assertEqual(res_del_unauth.status_code, 401)

        with self.client.session_transaction() as sess:
            sess["admin_logged_in"] = True
        res_del_ok = self.client.delete(f"/api/profile/voc_analyzer/{gc_only_id}")
        self.assertEqual(res_del_ok.status_code, 200)
        rows_after = self.client.get(f"/api/profile/{prof}/voc_analyzer").get_json()
        self.assertEqual(len(rows_after), 1)
        self.assertEqual(rows_after[0]["cp1_number"], "134902")

        # 6. WVI Excel export prefers newest row's confirmatory GC=0.0 over 120.0 Analyzer screen (uses profile 25 ppm, never 120 ppm)
        buf, _ = generate_wvi_excel(prof)
        wb = openpyxl.load_workbook(io.BytesIO(buf.getvalue()), data_only=True)
        ws = wb.active
        all_text = " ".join(str(c) for r in ws.iter_rows(values_only=True) for c in r if c is not None)
        self.assertNotIn("120", all_text)


if __name__ == "__main__":
    unittest.main()
