import io
import os
import sqlite3
import tempfile
import unittest
from datetime import date, timedelta

import openpyxl


class TestLabInventoryHub(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp_dir = tempfile.TemporaryDirectory()
        cls.db_path = os.path.join(cls.tmp_dir.name, "test_lab_inv_unit.db")
        os.environ["DB_PATH"] = cls.db_path
        os.environ["PORT"] = "5002"

        import shared_state
        shared_state.DB_PATH = cls.db_path

        import app as flask_app
        flask_app.upgrade_db()
        cls.app = flask_app.app
        cls.client = cls.app.test_client()

    @classmethod
    def tearDownClass(cls):
        try:
            cls.tmp_dir.cleanup()
        except Exception:
            pass

    def _conn(self):
        c = sqlite3.connect(self.db_path)
        c.row_factory = sqlite3.Row
        return c

    def test_01_seeded_54_lab_items_and_zero_cost_leak_in_ui(self):
        resp = self.client.get("/api/lab/inventory")
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertTrue(data["success"])
        self.assertEqual(len(data["items"]), 54)
        self.assertEqual(data["kpi"]["total_items"], 54)
        self.assertEqual(data["kpi"]["out_of_stock"], 5)

        # Ensure no $ cost/tax fields leak into UI JSON
        sample = data["items"][0]
        self.assertNotIn("unit_price_usd", sample)
        self.assertNotIn("tax_rate", sample)

        # Check vendor parsing for Webstaurant & Home Depot & reusable Orion probe par=1
        by_line = {it["line_no"]: it for it in data["items"]}
        self.assertEqual(by_line[3]["vendor_name"], "Webstaurant Store")
        self.assertEqual(by_line[3]["catalog_id"], "127P550C")
        self.assertEqual(by_line[37]["vendor_name"], "Home Depot")
        self.assertEqual(by_line[37]["catalog_id"], "313442041")
        self.assertEqual(by_line[17]["reused"], "Y")
        self.assertEqual(by_line[17]["min_par_qty"], 1)
        self.assertEqual(by_line[17]["stock_status"], "IN_STOCK")

    def test_02_silent_cost_parity_and_3_tab_excel_export(self):
        with self._conn() as conn:
            rows = conn.execute("SELECT qty_on_hand, unit_price_usd, tax_rate FROM lab_inventory_items").fetchall()
            total_taxed = sum(r["qty_on_hand"] * r["unit_price_usd"] * (1.0 + r["tax_rate"]) for r in rows)
            self.assertAlmostEqual(total_taxed, 6538.31125, places=4)

        resp = self.client.get("/api/lab/inventory/export_excel")
        self.assertEqual(resp.status_code, 200)
        wb = openpyxl.load_workbook(io.BytesIO(resp.data), data_only=False)
        self.assertEqual(
            wb.sheetnames,
            ["BL Inventory-Other Non-ATC.", "Lab QA-QC Expirations & Lots", "Vendor Reorder List"],
        )
        ws1 = wb["BL Inventory-Other Non-ATC."]
        self.assertEqual(ws1["D2"].value, "68BL")
        self.assertAlmostEqual(float(ws1["J3"].value), 0.075, places=4)

    def test_03_quick_stock_adjust_and_audit_trail(self):
        resp_get = self.client.get("/api/lab/inventory").get_json()
        hcl = next(i for i in resp_get["items"] if i["line_no"] == 24)
        self.assertEqual(hcl["qty_on_hand"], 0)

        adj = self.client.post("/api/lab/inventory/adjust", json={
            "item_id": hcl["id"],
            "mode": "delta",
            "value": 2,
            "chemist_initials": "tp",
            "reason_notes": "Fisher shipment arrived",
        }).get_json()
        self.assertTrue(adj["success"])
        self.assertEqual(adj["item"]["qty_on_hand"], 2)
        self.assertEqual(adj["item"]["stock_status"], "IN_STOCK")

        adj2 = self.client.post("/api/lab/inventory/adjust", json={
            "item_id": hcl["id"],
            "mode": "delta",
            "value": -2,
            "chemist_initials": "TP",
        }).get_json()
        self.assertEqual(adj2["item"]["qty_on_hand"], 0)

        aud = self.client.get(f"/api/lab/inventory/audit?item_id={hcl['id']}").get_json()
        self.assertTrue(aud["success"])
        self.assertGreaterEqual(len(aud["logs"]), 2)
        self.assertEqual(aud["logs"][0]["chemist_initials"], "TP")

    def test_04_hybrid_inline_expiration_and_multi_lot_tracking(self):
        items = self.client.get("/api/lab/inventory").get_json()["items"]
        cn_std = next(i for i in items if i["line_no"] == 28)
        start_qty = cn_std["qty_on_hand"]

        soon_date = (date.today() + timedelta(days=12)).isoformat()
        later_date = (date.today() + timedelta(days=120)).isoformat()

        r_inline = self.client.post("/api/lab/inventory/inline_dates", json={
            "item_id": cn_std["id"],
            "expiration_date": later_date,
            "chemist_initials": "JA",
        }).get_json()
        self.assertTrue(r_inline["success"])
        self.assertEqual(r_inline["item"]["effective_expiration_date"], later_date)
        self.assertEqual(r_inline["item"]["exp_status"], "OK")

        r_lot = self.client.post("/api/lab/inventory/lot", json={
            "item_id": cn_std["id"],
            "lot_number": "RICCA-2610A",
            "bottle_label": "Bottle #2",
            "qty": 1,
            "expiration_date": soon_date,
            "opened_date": date.today().isoformat(),
            "status": "IN USE",
            "adjust_parent_stock": True,
            "chemist_initials": "JA",
        }).get_json()
        self.assertTrue(r_lot["success"])
        self.assertEqual(r_lot["item"]["qty_on_hand"], start_qty + 1)
        self.assertEqual(r_lot["item"]["effective_expiration_date"], soon_date)
        self.assertEqual(r_lot["item"]["exp_status"], "EXPIRING_SOON")
        self.assertEqual(r_lot["item"]["active_lot_count"], 1)

        lot_id = r_lot["item"]["lots"][0]["id"]
        r_dep = self.client.post("/api/lab/inventory/lot", json={
            "item_id": cn_std["id"],
            "lot_id": lot_id,
            "status": "DEPLETED",
            "adjust_parent_stock": True,
            "chemist_initials": "JA",
        }).get_json()
        self.assertTrue(r_dep["success"])
        self.assertEqual(r_dep["item"]["qty_on_hand"], start_qty)
        self.assertEqual(r_dep["item"]["active_lot_count"], 0)

    def test_05_walk_the_lab_zone_verification_and_portal_pages(self):
        r_ver = self.client.post("/api/lab/inventory/verify_zone", json={
            "lab_zone": "FP LAB",
            "chemist_initials": "JP",
        }).get_json()
        self.assertTrue(r_ver["success"])
        self.assertEqual(r_ver["verified_count"], 5)

        hub_resp = self.client.get("/")
        self.assertEqual(hub_resp.status_code, 200)
        hub_html = hub_resp.get_data(as_text=True)
        self.assertIn("/lab/inventory", hub_html)
        self.assertIn("Lab Inventory", hub_html)

        page_resp = self.client.get("/lab/inventory")
        self.assertEqual(page_resp.status_code, 200)
        page_html = page_resp.get_data(as_text=True)
        self.assertIn("LAB INVENTORY &amp; REAGENT HUB", page_html)
        self.assertIn("Walk-the-Lab Bench Count", page_html)

    def test_06_excel_import_ignores_non_lab_rows(self):
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "BL Inventory-Other Non-ATC."
        ws.cell(8, 2, "LAB CHEMICALS")
        # Update existing Lab item #24 HCl to qty 4
        ws.cell(9, 1, 24)
        ws.cell(9, 2, "HYDROCHLORIC ACID, 2.5 L")
        ws.cell(9, 3, "N")
        ws.cell(9, 6, "AC423790025")
        ws.cell(9, 7, 4)
        ws.cell(9, 8, "EA")
        ws.cell(9, 10, 75.96)
        ws.cell(9, 12, "A LAB")
        ws.cell(9, 13, "Weekly")
        # Non-Lab rows that must be ignored
        ws.cell(10, 1, 55)
        ws.cell(10, 2, "3M STABILIZER- I CONTAINER= 5 GALLONS")
        ws.cell(10, 7, 30)
        ws.cell(10, 12, "LANDFILL")
        ws.cell(11, 1, 63)
        ws.cell(11, 2, "SODIUM META BISULFITE REAGENT")
        ws.cell(11, 7, 1300)
        ws.cell(11, 12, "STU - REAGENT")

        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)

        resp = self.client.post(
            "/api/lab/inventory/import_excel",
            data={"file": (buf, "68BL_Count.xlsx"), "chemist_initials": "TP"},
            content_type="multipart/form-data",
        ).get_json()
        self.assertTrue(resp["success"])
        self.assertEqual(resp["updated"], 1)
        self.assertEqual(resp["added"], 0)
        self.assertEqual(len(resp["items"]), 54)
        hcl = next(i for i in resp["items"] if i["line_no"] == 24)
        self.assertEqual(hcl["qty_on_hand"], 4)


    def test_07_slow_use_bench_bottle_and_legacy_policies(self):
        dash0 = self.client.get("/api/lab/inventory").get_json()
        oos_before = dash0["kpi"]["out_of_stock"]

        # 1) Mark #38 Quinhydrone 25g (qty 0) as LEGACY -> no longer OUT_OF_STOCK or on Reorder List
        quinhydrone = next(i for i in dash0["items"] if i["line_no"] == 38)
        self.assertEqual(quinhydrone["qty_on_hand"], 0)
        self.assertEqual(quinhydrone["stock_status"], "OUT_OF_STOCK")

        r_leg = self.client.post("/api/lab/inventory/stock_policy", json={
            "item_id": quinhydrone["id"],
            "action": "SET_LEGACY",
            "chemist_initials": "TP",
        }).get_json()
        self.assertTrue(r_leg["success"])
        self.assertEqual(r_leg["item"]["stock_policy"], "LEGACY")
        self.assertEqual(r_leg["item"]["stock_status"], "LEGACY")
        self.assertEqual(r_leg["item"]["suggested_order_qty"], 0)
        self.assertEqual(r_leg["item"]["exp_status"], "NONE")

        # 2) Mark #42 pH 12 Buffer 20L (qty 0) as IN_USE_SLOW (main bottle open on bench)
        ph12 = next(i for i in dash0["items"] if i["line_no"] == 42)
        self.assertEqual(ph12["qty_on_hand"], 0)
        self.assertEqual(ph12["stock_status"], "OUT_OF_STOCK")

        r_slow = self.client.post("/api/lab/inventory/stock_policy", json={
            "item_id": ph12["id"],
            "action": "SET_IN_USE_SLOW",
            "chemist_initials": "TP",
        }).get_json()
        self.assertTrue(r_slow["success"])
        self.assertEqual(r_slow["item"]["stock_policy"], "IN_USE_SLOW")
        self.assertEqual(r_slow["item"]["open_bottle_in_use"], 1)
        self.assertEqual(r_slow["item"]["stock_status"], "IN_USE_SLOW")
        self.assertEqual(r_slow["item"]["suggested_order_qty"], 0)

        # Expiration dates MUST still be tracked on an IN_USE_SLOW open bench bottle
        soon_exp = (date.today() + timedelta(days=10)).isoformat()
        r_exp = self.client.post("/api/lab/inventory/inline_dates", json={
            "item_id": ph12["id"],
            "expiration_date": soon_exp,
            "chemist_initials": "TP",
        }).get_json()
        self.assertEqual(r_exp["item"]["stock_status"], "IN_USE_SLOW")
        self.assertEqual(r_exp["item"]["exp_status"], "EXPIRING_SOON")

        dash1 = self.client.get("/api/lab/inventory").get_json()
        self.assertEqual(dash1["kpi"]["out_of_stock"], oos_before - 2)
        self.assertEqual(dash1["kpi"]["legacy_count"], 1)
        self.assertEqual(dash1["kpi"]["in_use_slow"], 1)

        # Verify Excel export keeps all 54 items on Sheet 1, omits LEGACY on Sheet 2 & 3, and annotates Col P
        xl_resp = self.client.get("/api/lab/inventory/export_excel")
        wb = openpyxl.load_workbook(io.BytesIO(xl_resp.data), data_only=False)
        ws1 = wb["BL Inventory-Other Non-ATC."]
        ws2 = wb["Lab QA-QC Expirations & Lots"]
        ws3 = wb["Vendor Reorder List"]

        s1_descs = [ws1.cell(r, 2).value for r in range(8, ws1.max_row + 1) if isinstance(ws1.cell(r, 1).value, int)]
        self.assertEqual(len(s1_descs), 54)
        s1_statuses = {ws1.cell(r, 2).value: ws1.cell(r, 16).value for r in range(8, ws1.max_row + 1) if isinstance(ws1.cell(r, 1).value, int)}
        self.assertEqual(s1_statuses[quinhydrone["item_description"]], "Legacy / Not Stocked")
        self.assertEqual(s1_statuses[ph12["item_description"]], "Bottle In Use (Slow-Move)")

        s2_descs = [ws2.cell(r, 2).value for r in range(2, ws2.max_row + 1)]
        self.assertNotIn(quinhydrone["item_description"], s2_descs)
        self.assertIn(ph12["item_description"], s2_descs)

        s3_descs = [ws3.cell(r, 3).value for r in range(2, ws3.max_row + 1)]
        self.assertNotIn(quinhydrone["item_description"], s3_descs)
        self.assertNotIn(ph12["item_description"], s3_descs)

        # 3) When bench bottle is finished (BENCH_BOTTLE_EMPTY), IN_USE_SLOW item automatically flags OUT_OF_STOCK
        r_empty = self.client.post("/api/lab/inventory/stock_policy", json={
            "item_id": ph12["id"],
            "action": "BENCH_BOTTLE_EMPTY",
            "chemist_initials": "TP",
        }).get_json()
        self.assertTrue(r_empty["success"])
        self.assertEqual(r_empty["item"]["open_bottle_in_use"], 0)
        self.assertEqual(r_empty["item"]["stock_status"], "OUT_OF_STOCK")
        self.assertGreaterEqual(r_empty["item"]["suggested_order_qty"], 1)

        # 4) OPEN_SEALED_TO_BENCH on an item with 1 sealed bottle decrements sealed qty to 0 -> IN_USE_SLOW
        item_qty1 = next(i for i in dash1["items"] if i["line_no"] == 29)  # Sulfide Std 1000 ppm (qty=1)
        self.assertEqual(item_qty1["qty_on_hand"], 1)
        r_open = self.client.post("/api/lab/inventory/stock_policy", json={
            "item_id": item_qty1["id"],
            "action": "OPEN_SEALED_TO_BENCH",
            "chemist_initials": "TP",
        }).get_json()
        self.assertTrue(r_open["success"])
        self.assertEqual(r_open["item"]["qty_on_hand"], 0)
        self.assertEqual(r_open["item"]["open_bottle_in_use"], 1)
        self.assertEqual(r_open["item"]["stock_status"], "IN_USE_SLOW")
        self.assertEqual(r_open["item"]["opened_date"], date.today().isoformat())


if __name__ == "__main__":
    unittest.main()
