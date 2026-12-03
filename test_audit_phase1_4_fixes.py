"""Comprehensive regression tests for Phases 1-4 audit improvements."""

import json
import os
import shutil
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import date, datetime, timedelta
from unittest.mock import patch

import shared_state
from app import app
import database
from database import get_db_connection
from migrations import upgrade_db, SCHEMA_VERSION
import domain_metrics
import profile_services
import admin_services
import drum_tagging_rules
import tonnage_services
import dtsc_inspection_services
import drum_wvi_templates
import lab_inventory_services
import safety_services
import routes_backups


class TestAuditPhase1To4Fixes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp_dir = tempfile.TemporaryDirectory()
        cls.test_db = os.path.join(cls.tmp_dir.name, 'audit_phase1_4_test.db')
        cls.orig_db = shared_state.DB_PATH
        cls.orig_backups_db = routes_backups.DB_PATH
        shared_state.DB_PATH = cls.test_db
        routes_backups.DB_PATH = cls.test_db
        database.clear_db_connection_caches()
        tonnage_services._TONNAGE_INITIALIZED_DBS.clear()
        upgrade_db(force=True)
        app.testing = True
        cls.client = app.test_client()

    @classmethod
    def tearDownClass(cls):
        database.clear_db_connection_caches(cls.test_db)
        shared_state.DB_PATH = cls.orig_db
        routes_backups.DB_PATH = cls.orig_backups_db
        tonnage_services._TONNAGE_INITIALIZED_DBS.clear()
        cls.tmp_dir.cleanup()

    def test_01_scalehouse_weights_and_las_completion(self):
        # Completed LAS truck with exit_weight populated must release WA 'WAITING FOR LAS'
        with closing(get_db_connection()) as conn:
            conn.execute("DELETE FROM truck_logs")
            conn.execute("DELETE FROM waste_acceptance_log")
            conn.execute(
                "INSERT INTO waste_acceptance_log (profile_number, status, is_archived) VALUES ('LAS-DONE-1', 'Approved (Pending LAS)', 0)"
            )
            conn.execute(
                """INSERT INTO truck_logs (date_received, truck_id, load_number, profile_number, gross_weight, exit_weight, net_weight, test_assigned, test_status)
                   VALUES ('2026-11-24', 'TRK-LAS', '101', 'LAS-DONE-1', 64000, 24000, 20.0, 'LAS', 'COMPLETED')"""
            )
            # Second open non-LAS load for same profile should NOT show WAITING FOR LAS
            conn.execute(
                """INSERT INTO truck_logs (date_received, truck_id, load_number, profile_number, gross_weight, test_status)
                   VALUES ('2026-11-24', 'TRK-NEXT', '103', 'LAS-DONE-1', 55000, 'WEIGHED IN')"""
            )
            conn.commit()
        res_rec = self.client.get('/receiving')
        self.assertEqual(res_rec.status_code, 200)
        html = res_rec.data.decode('utf-8', errors='ignore')
        self.assertIn('LAS-DONE-1', html)
        self.assertNotIn('WAITING FOR LAS', html)

        # Reject invalid checkout where exit_weight >= gross_weight
        with closing(get_db_connection()) as conn:
            cur = conn.execute(
                """INSERT INTO truck_logs (date_received, truck_id, load_number, profile_number, gross_weight, test_status)
                   VALUES ('2026-11-24', 'TRK-OPEN', '102', 'PROF-SCALE', 50000, 'WEIGHED IN')"""
            )
            tid = cur.lastrowid
            conn.commit()

        res = self.client.post('/checkout_truck', data={'log_id': str(tid), 'exit_weight': '52000'})
        self.assertEqual(res.status_code, 400)
        res_eq = self.client.post(f'/edit_truck/{tid}', data={
            'date_received': '2026-11-24', 'gross_weight': '50000', 'exit_weight': '50000',
            'test_status': 'COMPLETED', 'profile_number': 'PROF-SCALE'
        })
        self.assertEqual(res_eq.status_code, 400)

    def test_02_ph_inequalities_pad_override_and_drum_tagging(self):
        self.assertEqual(profile_services.parse_ph_range('<= 4.5'), (0.0, 4.5))
        self.assertEqual(profile_services.parse_ph_range('> 10.5'), (10.5, 14.0))

        # Expired override must reset overall_status to NORMAL
        with closing(get_db_connection()) as conn:
            admin_services.get_pad_conditions(conn)
            expired_iso = (datetime.now() - timedelta(hours=2)).strftime('%Y-%m-%d %H:%M')
            cfg = {
                'mode': 'MANUAL',
                'overall_status': 'MUDDY / RESTRICTED',
                'expires_at': expired_iso,
                'advisory_note': 'Expired test',
                'zones': {},
            }
            conn.execute(
                "INSERT OR REPLACE INTO app_settings (key, value) VALUES ('pad_conditions_config', ?)",
                (json.dumps(cfg),),
            )
            conn.commit()
            pad = admin_services.get_pad_conditions(conn)
            self.assertTrue(pad['override_expired'])
            self.assertEqual(pad['overall_status'], 'NORMAL')

        # Drum tagging: D001 federal code must NOT trigger flashpoint <140; FLY ASH in treatment_info ignored; 591 anchored to state_code
        res_d001 = drum_tagging_rules.evaluate_drum_coding({
            'wcc': 'CCS', 'federal_waste_codes': 'D001', 'state_waste_codes': '214', 'ph': 7.0
        })
        self.assertNotIn('Flashpoint', ' '.join(res_d001.get('warnings', [])))

        res_fly = drum_tagging_rules.evaluate_drum_coding({
            'wcc': 'CCS', 'waste_name': 'Soil with copper', 'treatment_information': 'Stabilize with fly ash', 'ph': 7.0
        })
        self.assertNotIn('FLY ASH', ' '.join(res_fly.get('warnings', [])).upper())

        res_591 = drum_tagging_rules.evaluate_drum_coding({
            'wcc': 'CCS', 'waste_name': 'Lab ID 5912', 'federal_waste_codes': 'D008', 'state_waste_codes': '', 'ph': 7.0
        })
        self.assertEqual(res_591['tag_code'], 'T')

    def test_03_db_pragmas_schema_version_and_batched_dtsc_lookup(self):
        with closing(get_db_connection()) as conn:
            sync_val = conn.execute("PRAGMA synchronous").fetchone()[0]
            uv = conn.execute("PRAGMA user_version").fetchone()[0]
            self.assertEqual(sync_val, 1)  # NORMAL
            self.assertEqual(uv, SCHEMA_VERSION)

            conn.execute(
                "INSERT INTO truck_logs (date_received, manifest_number, profile_number, test_status) VALUES ('2026-11-20', 'MNF-BATCH-1', 'P1', 'COMPLETED')"
            )
            conn.execute(
                "INSERT INTO drum_inventory (track_no, manifest, inb_prof, process_type, weight) VALUES ('TRK-B1', 'MNF-BATCH-2', 'P2', 'HAZ', 400.0)"
            )
            conn.commit()
            pkts = dtsc_inspection_services.lookup_manifest_audit_packets(conn, "MNF-BATCH-1, MNF-BATCH-2")
            self.assertEqual(pkts['total_matched_manifests'], 2)
            by_q = {p['query_token']: p for p in pkts['packets']}
            self.assertEqual(len(by_q['MNF-BATCH-1']['receiving_tickets']), 1)
            self.assertEqual(len(by_q['MNF-BATCH-2']['dhsa_drums']), 1)

        # auto_sync skips external I:\ workbook in temp DB
        sync_res = tonnage_services.auto_sync_tonnage_report_if_modified()
        self.assertEqual(sync_res.get('reason'), 'skipped_in_test_db')

    def test_04_tonnage_intraday_blend_carryover_and_voc_product(self):
        today_dt = date.today()
        today_str = today_dt.isoformat()
        ym = today_dt.strftime('%Y-%m')
        with closing(get_db_connection()) as conn:
            tonnage_services.init_tonnage_budget_tables(conn)
            conn.execute(
                "INSERT OR REPLACE INTO tonnage_budget_groups (group_code, group_name, bucket_category, budget_period, budget_tons, display_order) VALUES ('GRP_INTRA', 'Intraday Test', 'BASE', 'MONTHLY', 1000.0, 1)"
            )
            conn.execute(
                "INSERT OR REPLACE INTO tonnage_budget_profiles (profile_number, group_code, customer_label, est_tons_per_load, display_order) VALUES ('P-INTRA', 'GRP_INTRA', 'Customer X', 20.0, 1)"
            )
            conn.execute("DELETE FROM daily_schedule WHERE profile_number = 'P-INTRA'")
            conn.execute("DELETE FROM truck_logs WHERE profile_number = 'P-INTRA'")
            conn.execute(
                "INSERT INTO daily_schedule (schedule_date, profile_number, load_count, routing_code) VALUES (?, 'P-INTRA', 2, 'CBP')",
                (today_str,),
            )
            conn.execute(
                "INSERT INTO truck_logs (date_received, profile_number, net_weight, cell_location, test_status) VALUES (?, 'P-INTRA', 18.0, '35-7', 'COMPLETED')",
                (today_str,),
            )
            conn.commit()

        if today_dt.weekday() < 5:
            matrix = tonnage_services.get_month_matrix_data(year_month=ym, include_carryover=False)
            grp = next(g for g in matrix['groups'] if g['group_code'] == 'GRP_INTRA')
            prof = next(p for p in grp['profiles'] if p['profile_number'] == 'P-INTRA')
            cell = prof['cells'][today_str]
            self.assertEqual(cell['tons'], 38.0)  # 18t actual + 1 remaining * 20t
            self.assertFalse(cell['is_purple'])

        # Dynamic Q4 carryover works for 2027-11
        with closing(get_db_connection()) as conn:
            conn.execute("DELETE FROM truck_logs WHERE date_received LIKE '2027-%'")
            conn.commit()
        mat_2027_nov = tonnage_services.get_month_matrix_data(year_month='2027-11', include_carryover=True)
        grp_nov = next(g for g in mat_2027_nov['groups'] if g['group_code'] == 'GRP_INTRA')
        self.assertEqual(grp_nov['prior_carryover'], 1000.0)

        # TONNAGE-REPORT keeps tonnage precedence while preserving vpi_rows voc_product when report row has 0 ppm
        with closing(get_db_connection()) as conn:
            conn.execute("DELETE FROM vpi_disposal_log WHERE processed_date = '2026-11-12'")
            conn.execute(
                """INSERT INTO vpi_disposal_log (batch_id, track_no, processed_date, upload_timestamp, inb_prof, manifest, item_category, weight_tons, voc_ppm, voc_weight_product)
                   VALUES ('TONNAGE-REPORT-2026', 'STU-DRUMS-2026-11-12', '2026-11-12', '2026-11-12T12:00:00', 'STU-DRUMS', '2026-TONNAGE-REPORT', 'DRUM', 25.0, 0.0, 0.0)"""
            )
            conn.execute(
                """INSERT INTO vpi_disposal_log (batch_id, track_no, processed_date, upload_timestamp, inb_prof, manifest, item_category, weight_tons, voc_ppm, voc_weight_product)
                   VALUES ('VPI-1', 'PP-1', '2026-11-12', '2026-11-12T12:00:00', 'P-VOC', 'MNF-1', 'PUT_PILE', 10.0, 120.0, 1200.0)"""
            )
            conn.commit()
            auth = tonnage_services.get_authoritative_vpi_disposals_by_date(conn, '2026-11-12', '2026-11-12')
            self.assertEqual(auth['2026-11-12']['total_tons'], 25.0)
            self.assertEqual(auth['2026-11-12']['voc_product'], 1200.0)

    def test_05_export_null_status_reports_partial_and_date_fixes(self):
        # /export must include tickets where test_status IS NULL
        with closing(get_db_connection()) as conn:
            conn.execute("DELETE FROM truck_logs WHERE date_received = '2026-11-19'")
            conn.execute(
                """INSERT INTO truck_logs (date_received, truck_id, load_number, manifest_number, profile_number, gross_weight, exit_weight, net_weight, cell_location, test_status)
                   VALUES ('2026-11-19', 'T-NULL', '1', 'M-NULL', 'PROF-NULL', 60000, 20000, 20.0, '35-7', NULL)"""
            )
            conn.commit()
        res_exp = self.client.get('/export?date=2026-11-19')
        self.assertEqual(res_exp.status_code, 200)
        self.assertGreater(len(res_exp.data), 100)

        res_rep = self.client.get('/reports?date=2026-11-19&partial=1')
        self.assertEqual(res_rep.status_code, 200)

        # Single-digit dates & depleted lot expired cleanup
        self.assertEqual(drum_wvi_templates.format_exp_date_for_wvi('5/4/2026'), '05/04/2026')
        self.assertTrue(drum_wvi_templates.is_profile_expired_for_wvi({'expiration_date': '1/2/2020'}))
        self.assertEqual(lab_inventory_services._parse_iso_date('5/4/2026'), date(2026, 5, 4))

        with closing(get_db_connection()) as conn:
            safety_services.init_safety_sds_tables(conn)
            lab_inventory_services.init_lab_inventory_tables(conn)
            item = lab_inventory_services.upsert_lab_item({
                'category': 'REAGENTS & STANDARDS',
                'item_description': 'Test Reagent AutoSync XYZ',
                'vendor_name': 'Fisher Scientific',
                'catalog_id': 'CAT-SYNC-99',
                'hazard_class': 'Corrosive',
                'qty_on_hand': 2,
                'uom': 'BTL',
                'tracks_expiration': 1,
                'expiration_date': '2020-01-01',
            }, chemist_initials='TP', conn=conn)
            item_id = item['id']
            # Verify auto-sync created row in safety_sds_chemicals
            sds = conn.execute("SELECT id, chemical_name FROM safety_sds_chemicals WHERE lab_inventory_item_id = ?", (item_id,)).fetchone()
            self.assertIsNotNone(sds)

            # Create one active lot, then deplete it -> stale item expiration_date should be cleared
            lot = lab_inventory_services.upsert_or_transition_lot({
                'item_id': item_id,
                'lot_number': 'LOT-DEP-1',
                'expiration_date': '2020-01-01',
                'status': 'IN USE',
            }, chemist_initials='TP', conn=conn)
            created_lot_id = lot['lots'][0]['id']
            lab_inventory_services.upsert_or_transition_lot({
                'lot_id': created_lot_id,
                'item_id': item_id,
                'status': 'DEPLETED',
            }, chemist_initials='TP', conn=conn)
            row_after = conn.execute("SELECT expiration_date FROM lab_inventory_items WHERE id = ?", (item_id,)).fetchone()
            self.assertEqual(row_after['expiration_date'], '')

    def test_06_phase4_restore_migrations_weather_backoff_and_ajax_lab(self):
        # Weather offline 60s backoff
        import app as app_mod
        with app_mod._WEATHER_CACHE_LOCK:
            app_mod._WEATHER_CACHE['payload'] = None
            app_mod._WEATHER_CACHE['ts'] = 0.0
            app_mod._WEATHER_CACHE['fail_ts'] = 0.0

        with patch('app._fetch_open_meteo_buttonwillow', side_effect=RuntimeError("offline")) as mock_w:
            r1 = self.client.get('/api/weather/buttonwillow').get_json()
            r2 = self.client.get('/api/weather/buttonwillow').get_json()
            self.assertFalse(r1['ok'])
            self.assertTrue(r1['offline'])
            self.assertTrue(r2.get('cached'))
            self.assertEqual(mock_w.call_count, 1)

        # Restore runs upgrade_db(force=True) against isolated test DB
        orig_backup_dir = routes_backups.BACKUP_DIR
        bkp_dir = os.path.join(self.tmp_dir.name, 'bkps')
        os.makedirs(bkp_dir, exist_ok=True)
        routes_backups.BACKUP_DIR = bkp_dir
        try:
            snap_path = os.path.join(bkp_dir, 'database_backup_20260101_000000.db')
            shutil.copy2(self.test_db, snap_path)
            with closing(sqlite3.connect(snap_path)) as sc:
                sc.execute("PRAGMA user_version = 10")
                sc.commit()
            ok, _msg = routes_backups.run_restore_logic('database_backup_20260101_000000.db')
            self.assertTrue(ok)
            with closing(get_db_connection()) as conn:
                self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
        finally:
            routes_backups.BACKUP_DIR = orig_backup_dir

        # AJAX /update_lab returns JSON without redirect
        with closing(get_db_connection()) as conn:
            cur = conn.execute(
                "INSERT INTO truck_logs (date_received, truck_id, profile_number, test_status) VALUES ('2026-11-24', 'TRK-AJAX', 'P-AJAX', 'WEIGHED IN')"
            )
            lid = cur.lastrowid
            conn.commit()
        r_ajax = self.client.post(
            '/update_lab',
            data={'log_id': str(lid), 'measured_ph': '7.2', 'measured_flashpoint': '>200 (PASS)'},
            headers={'X-Requested-With': 'XMLHttpRequest', 'Accept': 'application/json'},
        )
        self.assertEqual(r_ajax.status_code, 200)
        self.assertTrue(r_ajax.get_json()['success'])

    def test_07_pull_live_db_evicts_dtsc_schema_cache_for_compliance(self):
        # Populate _DTSC_INITIALIZED_DBS cache for self.test_db
        resp_before = self.client.get('/compliance')
        self.assertEqual(resp_before.status_code, 200)
        self.assertTrue(
            any(k.startswith(os.path.abspath(self.test_db)) for k in dtsc_inspection_services._DTSC_INITIALIZED_DBS)
        )

        # Simulate an older production DB without dtsc_inspection_items being pulled in-place over self.test_db
        older_live_db = os.path.join(self.tmp_dir.name, 'older_live_prod.db')
        shutil.copy2(self.test_db, older_live_db)
        with closing(sqlite3.connect(older_live_db)) as lc:
            lc.execute("DROP TABLE IF EXISTS dtsc_inspection_items")
            lc.execute("DROP TABLE IF EXISTS dtsc_inspection_docs")
            lc.execute("PRAGMA user_version = 0")
            lc.commit()

        with patch('database.get_live_database_path', return_value=older_live_db):
            ok, msg = database.pull_live_database_snapshot(self.test_db, force=True)
        self.assertTrue(ok, msg)

        # /compliance must succeed with HTTP 200 and recreated dtsc_inspection_items
        resp_after = self.client.get('/compliance')
        self.assertEqual(resp_after.status_code, 200)
        with closing(get_db_connection()) as conn:
            cnt = conn.execute("SELECT COUNT(*) FROM dtsc_inspection_items").fetchone()[0]
            self.assertGreaterEqual(cnt, 20)


if __name__ == '__main__':
    unittest.main()
