import os
import tempfile
import unittest
from contextlib import closing
from datetime import date, datetime, timedelta
from unittest.mock import patch

import openpyxl

from app import app, upgrade_db
from compliance_services import (
    check_waste_codes,
    clear_excel_cache,
    compute_tonnage_trend_data,
    parse_multi_year_tonnage_history,
)
from database import get_db_connection
from email_utils import get_facility_holidays


class TestComplianceHub(unittest.TestCase):
    """Comprehensive tests for the redesigned 68BL Compliance, Permit & Tonnage Hub."""

    @classmethod
    def setUpClass(cls):
        cls.tmp_dir = tempfile.TemporaryDirectory()
        cls.db_path = os.path.join(cls.tmp_dir.name, 'test_compliance_hub.db')

        import shared_state
        cls.prev_shared_db = shared_state.DB_PATH
        cls.prev_env_db = os.environ.get('DB_PATH')

        shared_state.DB_PATH = cls.db_path
        os.environ['DB_PATH'] = cls.db_path
        os.environ['TESTING'] = 'true'
        app.config['TESTING'] = True
        upgrade_db()
        cls.client = app.test_client()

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

    def _clear_tables(self):
        with closing(get_db_connection()) as conn:
            for tbl in (
                'truck_logs', 'vpi_disposal_log', 'daily_schedule',
                'compliance_tracker', 'voc_analyzer_logs',
                'drum_inventory', 'drum_lab_queue', 'tonnage_q4_config',
            ):
                conn.execute(f"DELETE FROM {tbl}")
            conn.commit()

    def test_01_compliance_page_renders_new_hub(self):
        res = self.client.get('/compliance')
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        self.assertIn('COMPLIANCE PORTAL', html)
        self.assertIn('id="compliance-chart"', html)
        self.assertIn('Tonnage vs. Permit Cap', html)
        self.assertIn('Our Permit &amp; Binder', html)
        self.assertIn('Regulations &amp; Watchlist', html)
        self.assertIn('Waste Code &amp; Unit Checker', html)
        self.assertIn('2025/26-HWM-10', html)
        self.assertNotIn('Select Analysis Report', html)

    def test_02_tonnage_trend_stu_dedup_and_forecast_over_cap(self):
        self._clear_tables()
        with closing(get_db_connection()) as conn:
            conn.execute("INSERT OR REPLACE INTO tonnage_q4_config VALUES ('annual_cap', 352100.0, 'Cap')")
            conn.execute("INSERT OR REPLACE INTO tonnage_q4_config VALUES ('q1_q3_actual', 262500.0, 'Q1-Q3')")
            conn.execute("INSERT OR REPLACE INTO tonnage_q4_config VALUES ('include_saturdays', 0.0, '5-day')")

            # Seed every Mon-Fri non-holiday operating day in Q4 up through 2026-11-12
            # at 2,500 t/day to U35 (4,800,000 lbs = 2,400t + 100t STU->35), plus inbound STU & U31 loads
            holidays = get_facility_holidays(2026)
            days = []
            cur = date(2026, 10, 1)
            end_d = date(2026, 11, 12)
            while cur <= end_d:
                d_s = cur.isoformat()
                if cur.weekday() <= 4 and d_s not in holidays:
                    days.append(d_s)
                cur += timedelta(days=1)

            for i, d in enumerate(days):
                conn.execute(
                    """
                    INSERT INTO truck_logs (truck_id, profile_number, net_weight, cell_location, date_received, test_status)
                    VALUES (?, 'P-U35', 4800000.0, '35-7', ?, 'COMPLETED')
                    """,
                    (f'T35-{i}', d),
                )
                # Inbound STU load (must NOT count into U35 tonnage)
                conn.execute(
                    """
                    INSERT INTO truck_logs (truck_id, profile_number, net_weight, cell_location, date_received, test_status)
                    VALUES (?, 'P-STU', 600000.0, '34', ?, 'COMPLETED')
                    """,
                    (f'TSTU-{i}', d),
                )
                # Unit 31 liquid load (must NOT count into U35 tonnage)
                conn.execute(
                    """
                    INSERT INTO truck_logs (truck_id, profile_number, net_weight, cell_location, date_received, test_status)
                    VALUES (?, 'P-U31', 300000.0, '31', ?, 'COMPLETED')
                    """,
                    (f'TU31-{i}', d),
                )
                # Put pile transferred from STU to 35 (counts ONCE!)
                conn.execute(
                    """
                    INSERT INTO vpi_disposal_log (batch_id, track_no, processed_date, upload_timestamp, inb_prof, item_category, weight_lbs, weight_tons)
                    VALUES ('VPI-1', ?, ?, '2026-11-13 10:00:00', 'P-STU', 'PUT_PILE', 200000.0, 100.0)
                    """,
                    (f'PP-{i}', d),
                )

            # Scheduled lookahead: 3 U35 loads (3 * 20 = 60t) and 2 CNOS loads (excluded from U35)
            conn.execute(
                """
                INSERT INTO daily_schedule (schedule_date, profile_number, load_count, generator, routing_code, est_tons_per_load)
                VALUES ('2026-11-16', 'P-U35', 3, 'Acme Soil', 'CBP', 20.0),
                       ('2026-11-16', 'P-LIQ', 2, 'Wet Customer', 'CNOS', 20.0)
                """
            )
            conn.commit()

            trend_5d = compute_tonnage_trend_data(conn, target_date='2026-11-13', include_saturdays=False, report_path=False)
            s5 = trend_5d['summary']
            expected_ytd = 262500.0 + len(days) * 2500.0
            # Q1-Q3 + operating_days * (2400 + 100 STU->35), excluding inbound STU & U31
            self.assertAlmostEqual(s5['ytd_u35_tons'], expected_ytd, places=2)
            self.assertAlmostEqual(s5['remaining_cap'], 352100.0 - expected_ytd, places=2)
            self.assertAlmostEqual(s5['trailing_30_pace'], 2500.0, places=1)
            self.assertAlmostEqual(s5['trailing_10_pace'], 2500.0, places=1)
            self.assertGreater(s5['proj_eoy_30d'], 352100.0)
            self.assertEqual(s5['status_level'], 'PROJECTED_OVER')
            self.assertIsNotNone(s5['crossing_date_30d'])

            # Check lookahead filter excluded CNOS
            la = trend_5d['scheduled_lookahead']
            self.assertEqual(len(la), 1)
            self.assertEqual(la[0]['u35_loads'], 3)
            self.assertAlmostEqual(la[0]['u35_est_tons'], 60.0, places=2)
            self.assertEqual(la[0]['other_loads'], 2)

            # Adding Saturdays increases remaining operating days & lowers safe daily pace
            trend_6d = compute_tonnage_trend_data(conn, target_date='2026-11-13', include_saturdays=True, report_path=False)
            self.assertGreater(trend_6d['summary']['remaining_operating_days'], s5['remaining_operating_days'])
            self.assertLess(trend_6d['summary']['safe_daily_pace'], s5['safe_daily_pace'])

    def test_03_excel_multi_year_parser_and_live_blend(self):
        self._clear_tables()
        clear_excel_cache()
        wb_path = os.path.join(self.tmp_dir.name, 'sample_tonnage_report.xlsx')
        wb = openpyxl.Workbook()
        # Rename default sheet to JAN
        ws_jan = wb.active
        ws_jan.title = 'JAN'
        ws_jan.append(['BUTTONWILLOW 2026'])
        ws_jan.append([])
        ws_jan.append(['DATE', 'DIRECT TONNAGE TO 35', 'STU TONNAGE TO 35', 'TOTAL TONNAGE TO 35', '31 WASTE', 'TOTAL INCOMING WASTE', 'STU WASTE RECEIVED', 'GALLONS TO 31'])
        ws_jan.append([datetime(2026, 1, 2), 1000.0, 50.0, 1050.0, 20.0, 1070.0, 15.0, 4000.0])

        # NOV sheet ending at 2026-11-12
        ws_nov = wb.create_sheet('NOV')
        ws_nov.append(['BUTTONWILLOW 2026'])
        ws_nov.append([])
        ws_nov.append(['DATE', 'DIRECT TONNAGE TO 35', 'STU TONNAGE TO 35', 'TOTAL TONNAGE TO 35', '31 WASTE', 'TOTAL INCOMING WASTE', 'STU WASTE RECEIVED', 'GALLONS TO 31'])
        ws_nov.append([datetime(2026, 11, 12), 500.0, 25.0, 525.0, 10.0, 535.0, 0.0, 2000.0])
        ws_nov.append([datetime(2026, 11, 13), 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0])

        # 2026 Year to Date
        ws_y26 = wb.create_sheet('2026 Year to Date')
        ws_y26.append(['BUTTONWILLOW 2026'])
        ws_y26.append([])
        ws_y26.append(['MONTH', 'DIRECT TONNAGE TO 35', 'STU TONNAGE TO 35', 'TOTAL TONNAGE TO 35', '31 WASTE', 'GALS TO 31', 'TOTAL BUTTONWILLOW TONNAGE'])
        ws_y26.append(['JAN', 1000.0, 50.0, 1050.0, 20.0, 4000.0, 1070.0])
        ws_y26.append(['NOV', 500.0, 25.0, 525.0, 10.0, 2000.0, 535.0])
        ws_y26.append(['DEC', 0.0, 0.0, 0.0, 0.0, 0.0, 0.0])
        ws_y26.append(['TOTAL TO DATE', 1500.0, 75.0, 1575.0, 30.0, 6000.0, 1605.0])

        # 2025 Year to Date (older column layout)
        ws_y25 = wb.create_sheet('2025 Year to Date')
        ws_y25.append(['BUTTONWILLOW 2025'])
        ws_y25.append([])
        ws_y25.append(['MONTH', 'UNIT 35-7', '31 WASTE', 'UNIT 35 TOTALS ', 'TOTAL TONS', 'STU WASTE', 'GALS TO 31'])
        ws_y25.append(['JAN', 20000.0, 500.0, 20000.0, 20500.0, 100.0, 100000.0])
        ws_y25.append(['DEC', 10000.0, 250.0, 10000.0, 10250.0, 50.0, 50000.0])
        ws_y25.append(['TOTAL TO DATE', 30000.0, 750.0, 30000.0, 30750.0, 150.0, 150000.0])

        # 2015 TOTAL (oldest column layout)
        ws_y15 = wb.create_sheet('2015 TOTAL')
        ws_y15.append([])
        ws_y15.append(['BUTTONWILLOW 2015'])
        ws_y15.append([])
        ws_y15.append([])
        ws_y15.append(['MONTH', 'UNIT 35-4', '23 WASTE', '27 WASTE', '31 WASTE', 'TOTAL TONS', 'STU WASTE'])
        ws_y15.append(['JAN', 38899.0, 0.0, 0.0, 100.0, 38999.0, 200.0])
        ws_y15.append(['DEC', 313079.0, 0.0, 0.0, 0.0, 313079.0, 0.0])

        wb.save(wb_path)
        wb.close()

        # Verify multi-year schema handling
        history = parse_multi_year_tonnage_history(report_path=wb_path)
        by_yr = {h['year']: h for h in history}
        self.assertEqual(set(by_yr.keys()), {2015, 2025, 2026})
        self.assertAlmostEqual(by_yr[2015]['annual_u35'], 351978.0, places=1)
        self.assertAlmostEqual(by_yr[2025]['annual_u35'], 30000.0, places=1)
        self.assertAlmostEqual(by_yr[2026]['annual_u35'], 1575.0, places=1)

        # Verify live blend: DB row on 2026-11-12 (Excel covered) is ignored, while DB row on 2026-11-13 (400,000 lbs = 200t) IS added!
        with closing(get_db_connection()) as conn:
            conn.execute(
                "INSERT INTO truck_logs (truck_id, profile_number, net_weight, cell_location, date_received, test_status) VALUES ('EX-DUP', 'P1', 1998000.0, '35-7', '2026-11-12', 'COMPLETED')"
            )
            conn.execute(
                "INSERT INTO truck_logs (truck_id, profile_number, net_weight, cell_location, date_received, test_status) VALUES ('LIVE-NEW', 'P1', 400000.0, '35-7', '2026-11-13', 'COMPLETED')"
            )
            conn.commit()
            blended = compute_tonnage_trend_data(conn, target_date='2026-11-13', report_path=wb_path)
            self.assertEqual(blended['data_source'], 'EXCEL_PLUS_LIVE_DB')
            self.assertEqual(blended['last_excel_date'], '2026-11-12')
            # 1050 (Jan 2) + 525 (Nov 12) + 200 (live Nov 13) = 1775.0
            self.assertAlmostEqual(blended['summary']['ytd_u35_tons'], 1775.0, places=2)

    def test_04_overview_watchlist_and_permit_doc_security(self):
        self._clear_tables()
        with closing(get_db_connection()) as conn:
            conn.execute("INSERT INTO compliance_tracker (profile, last_voc_test_date, drums_since_last_test) VALUES ('VOC-PROF-1', '2026-10-01', 12)")
            conn.execute("INSERT INTO voc_analyzer_logs (profile_number, cp1_number, voc_analyzer_value, original_voc_value, tested_by, test_date) VALUES ('VOC-PROF-1', 'CP1-99', 540.0, 490.0, 'Chemist', '2026-11-13 09:00:00')")
            conn.execute("INSERT INTO drum_inventory (track_no, inb_prof, status, reject_notes, import_date) VALUES ('DRM-HOLD-1', 'P-HLD', 'HOLD - LAB', 'Sulfide trigger', '2026-11-13')")
            conn.execute("INSERT INTO truck_logs (truck_id, profile_number, manifest_number, gross_weight, cell_location, date_received, test_status) VALUES ('OPEN-1', 'P-OPEN', 'MAN-999', 62000.0, '35-7', '2026-11-13', 'WEIGHED IN')")
            conn.commit()

        res = self.client.get('/api/compliance/overview')
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertTrue(data['success'])
        self.assertEqual(len(data['units']), 11)
        counts = data['watchlist']['counts']
        self.assertEqual(counts['batch_10_overdue'], 1)
        self.assertGreaterEqual(counts['voc_alerts'], 1)
        self.assertGreaterEqual(counts['holds_rejects'], 1)
        self.assertEqual(counts['open_gate_loads'], 1)

        # Security check on permit_doc route: path traversal / unknown ID / 0-byte file must 404
        self.assertEqual(self.client.get('/compliance/permit_doc/unknown_doc').status_code, 404)
        self.assertEqual(self.client.get('/compliance/permit_doc/..%2Fapp.py').status_code, 404)

        empty_pdf = os.path.join(self.tmp_dir.name, 'empty.pdf')
        with open(empty_pdf, 'wb') as f:
            pass
        valid_pdf = os.path.join(self.tmp_dir.name, 'valid.pdf')
        with open(valid_pdf, 'wb') as f:
            f.write(b'%PDF-1.4 sample test permit pdf')

        with patch('compliance_services.PERMIT_DOCUMENT_CATALOG', [
            {'doc_id': 'empty_doc', 'category': 'Test', 'title': 'Empty', 'subtitle': '', 'paths': [empty_pdf]},
            {'doc_id': 'test_permit', 'category': 'Test', 'title': 'Valid', 'subtitle': '', 'paths': [valid_pdf]},
        ]):
            self.assertEqual(self.client.get('/compliance/permit_doc/empty_doc').status_code, 404)
            ok_res = self.client.get('/compliance/permit_doc/test_permit')
            self.assertEqual(ok_res.status_code, 200)
            self.assertEqual(ok_res.mimetype, 'application/pdf')
            self.assertIn(b'%PDF-1.4', ok_res.data)
            ok_res.close()

    def test_05_waste_code_and_unit_checker(self):
        # Prohibited facility-wide codes
        for code in ('F020', 'F027', 'U133', '321', 'PCB'):
            res = check_waste_codes(code)
            self.assertEqual(res['overall_verdict'], 'PROHIBITED', f"Expected PROHIBITED for {code}")

        # Liquid washwater F001 + 132 permitted on DWTS/TWS, CONDITIONAL on WMU 35 (must solidify free liquids), closed on WMU 28/33
        res_liq = self.client.get('/api/compliance/waste_check?q=F001,%20132').get_json()
        self.assertEqual(res_liq['overall_verdict'], 'PERMITTED')
        units_liq = {u['code']: u['verdict'] for u in res_liq['unit_summary']}
        self.assertEqual(units_liq['DWTS'], 'PERMITTED')
        self.assertEqual(units_liq['TWS'], 'PERMITTED')
        self.assertEqual(units_liq['WMU 35'], 'CONDITIONAL')
        self.assertEqual(units_liq['TTB'], 'PROPOSED_PERMITTED')
        self.assertEqual(units_liq['DSB'], 'PROPOSED_PERMITTED')
        self.assertEqual(units_liq['WMU 28'], 'CLOSED')
        self.assertEqual(units_liq['WMU 33'], 'CLOSED')

        # Solid/metal waste D008 + 181 NOT permitted on washwater tanks DWTS/TWS; Proposed units return PROPOSED_PERMITTED
        res_sol = check_waste_codes('D008, 181')
        self.assertEqual(res_sol['overall_verdict'], 'PERMITTED')
        units_sol = {u['code']: u['verdict'] for u in res_sol['unit_summary']}
        self.assertEqual(units_sol['DWTS'], 'NOT_PERMITTED')
        self.assertEqual(units_sol['TWS'], 'NOT_PERMITTED')
        self.assertEqual(units_sol['WMU 35'], 'PERMITTED')
        self.assertEqual(units_sol['CSA'], 'PROPOSED_PERMITTED')
        self.assertEqual(units_sol['TTB'], 'PROPOSED_PERMITTED')
        self.assertEqual(units_sol['DSB'], 'PROPOSED_PERMITTED')

        # Ignitable/reactive D001/D003 NOT permitted on proposed CSA
        res_ign = check_waste_codes('D001, D003')
        self.assertEqual(res_ign['overall_verdict'], 'CONDITIONAL')
        units_ign = {u['code']: u['verdict'] for u in res_ign['unit_summary']}
        self.assertEqual(units_ign['CSA'], 'NOT_PERMITTED')
        self.assertEqual(units_ign['WMU 35'], 'CONDITIONAL')
        self.assertEqual(units_ign['STU'], 'PERMITTED')

        # Invalid/unassigned RCRA P/U codes must return NOT_LISTED (never PERMITTED)
        for fake in ('P999', 'U999', 'P500'):
            r_fake = check_waste_codes(fake)
            self.assertEqual(r_fake['overall_verdict'], 'NOT_LISTED', f"Expected NOT_LISTED for {fake}")

        # Valid P/U codes: P001 permitted, U002 (Acetone, Ignitable) blocked on CSA & conditional on WMU 35, P071/U028 incineration-BDAT conditional
        r_p001 = check_waste_codes('P001')
        self.assertEqual(r_p001['overall_verdict'], 'PERMITTED')
        r_u002 = check_waste_codes('U002')
        self.assertEqual(r_u002['overall_verdict'], 'CONDITIONAL')
        u002_map = {u['code']: u['verdict'] for u in r_u002['unit_summary']}
        self.assertEqual(u002_map['CSA'], 'NOT_PERMITTED')
        self.assertEqual(u002_map['WMU 35'], 'CONDITIONAL')
        for bdat_code in ('P071', 'U028'):
            r_bdat = check_waste_codes(bdat_code)
            self.assertEqual(r_bdat['overall_verdict'], 'CONDITIONAL')

        # CA 614 description = Treated wood waste; CA 711 = DHSA/DSB container/lab-pack ONLY
        r_614 = check_waste_codes('614')
        self.assertEqual(r_614['tokens'][0]['description'], 'Treated wood waste')
        r_711 = check_waste_codes('711')
        self.assertEqual(r_711['overall_verdict'], 'CONDITIONAL')
        u711 = {u['code']: u['verdict'] for u in r_711['unit_summary']}
        self.assertEqual(u711['DHSA'], 'CONDITIONAL')
        self.assertEqual(u711['DSB'], 'PROPOSED_PERMITTED')
        for banned_u in ('WMU 34', 'WMU 35', 'STU', 'TTB', 'CSA', 'DWTS', 'TWS'):
            self.assertEqual(u711[banned_u], 'NOT_PERMITTED', f"CA 711 should be NOT_PERMITTED on {banned_u}")

        # Multi-token + punctuation/prefix parsing + CERCLA keyword
        r_multi = check_waste_codes('D008, 611., CWC 231, compressed gas')
        self.assertEqual(r_multi['overall_verdict'], 'PROHIBITED')
        parsed_codes = {t['code'] for t in r_multi['tokens']}
        self.assertEqual(parsed_codes, {'COMPRESSED GAS', 'D008', '611', '231'})
        r_cercla = check_waste_codes('CERCLA')
        self.assertEqual(r_cercla['overall_verdict'], 'CONDITIONAL')
        self.assertIn('Cell 5', r_cercla['tokens'][0]['reason'])

    def test_06_scheduled_lookahead_uses_historical_avg_and_excludes_u31_stu_drums(self):
        from compliance_services import _query_scheduled_lookahead

        self._clear_tables()
        with closing(get_db_connection()) as conn:
            # Historical scale tickets for lightweight profile LIGHT-P1: 2 loads @ 10,000 lbs (5.0 t/load)
            conn.executemany(
                """
                INSERT INTO truck_logs (truck_id, profile_number, net_weight, cell_location, date_received, test_status)
                VALUES (?, 'LIGHT-P1', 10000.0, '35-7', ?, 'COMPLETED')
                """,
                [('LH-1', '2026-11-01'), ('LH-2', '2026-11-02')],
            )
            # Upcoming schedule:
            #  - 4 loads of LIGHT-P1 (no row est_tons -> must use 5.0 t/load = 20.0 t, NOT 4 * 20 = 80 t!)
            #  - 1 load of NEW-U35 (brand new, no history -> 0.0 t + unweighted_loads=1, NOT fake 20 t!)
            #  - 9 loads of CNOS liquid (U31 -> excluded into other_loads)
            #  - 2 loads of CHDRUMLOAD with routing CBP (DRUM -> excluded into other_loads)
            conn.executemany(
                """
                INSERT INTO daily_schedule (schedule_date, profile_number, load_count, generator, routing_code, est_tons_per_load)
                VALUES ('2026-12-10', ?, ?, ?, ?, NULL)
                """,
                [
                    ('LIGHT-P1', 4, 'Light Customer', 'CBP'),
                    ('NEW-U35', 1, 'New Stream', 'CBP'),
                    ('LIQ-U31', 9, 'Heritage', 'CNOS'),
                    ('CHDRUMLOAD', 2, 'CHES', 'CBP'),
                ],
            )
            conn.commit()

            _, la = _query_scheduled_lookahead(conn, '2026-12-10', max_days=5)
            self.assertEqual(len(la), 1)
            row = la[0]
            self.assertEqual(row['u35_loads'], 5)
            self.assertAlmostEqual(row['u35_est_tons'], 20.0, places=2)
            self.assertEqual(row['unweighted_loads'], 1)
            self.assertEqual(row['other_loads'], 11)  # 9 U31 + 2 Drum

    def test_07_intraday_partial_day_pace_and_drum_exclusion(self):
        self._clear_tables()
        today_d = date.today()
        holidays = get_facility_holidays(today_d.year)
        # Find 5 completed operating days strictly before today
        prior_days = []
        probe = today_d - timedelta(days=1)
        while len(prior_days) < 5:
            if probe.weekday() <= 4 and probe.isoformat() not in holidays:
                prior_days.append(probe.isoformat())
            probe -= timedelta(days=1)
        prior_days.reverse()

        with closing(get_db_connection()) as conn:
            conn.execute("INSERT OR REPLACE INTO tonnage_q4_config VALUES ('annual_cap', 352100.0, 'Cap')")
            conn.execute("INSERT OR REPLACE INTO tonnage_q4_config VALUES ('q1_q3_actual', 0.0, 'None')")
            conn.execute("INSERT OR REPLACE INTO tonnage_q4_config VALUES ('include_saturdays', 0.0, '5-day')")
            # Seed 5 completed days at 2,000 t/day (4,000,000 lbs each)
            for idx, d_s in enumerate(prior_days):
                conn.execute(
                    "INSERT INTO truck_logs (truck_id, profile_number, net_weight, cell_location, date_received, test_status) VALUES (?, 'P-U35', 4000000.0, '35-7', ?, 'COMPLETED')",
                    (f'PRIOR-{idx}', d_s),
                )
            # Today: 1 morning weigh-out (64,000 lbs = 32.0 t), plus an OPEN 'WEIGHED IN' ticket (must count 0t),
            # plus an inbound CHDRUMLOAD drum truck (must count 0t toward direct_u35_tons!)
            t_str = today_d.isoformat()
            conn.execute(
                "INSERT INTO truck_logs (truck_id, profile_number, net_weight, cell_location, date_received, test_status) VALUES ('MORN-1', 'P-U35', 64000.0, '35-7', ?, 'COMPLETED')",
                (t_str,),
            )
            conn.execute(
                "INSERT INTO truck_logs (truck_id, profile_number, net_weight, gross_weight, cell_location, date_received, test_status) VALUES ('OPEN-IN', 'P-U35', 40000.0, 72000.0, '35-7', ?, 'WEIGHED IN')",
                (t_str,),
            )
            conn.execute(
                "INSERT INTO truck_logs (truck_id, profile_number, net_weight, cell_location, date_received, test_status) VALUES ('DRM-IN', 'CHDRUMLOAD', 30000.0, '35-7', ?, 'COMPLETED')",
                (t_str,),
            )
            conn.commit()

            trend = compute_tonnage_trend_data(
                conn,
                target_date=t_str,
                include_saturdays=False,
                report_path=False,
                use_q1_q3_baseline=False,
            )
            s = trend['summary']
            # Only 5 * 2000 + 32 = 10,032.0 t (WEIGHED IN & CHDRUMLOAD excluded!)
            self.assertAlmostEqual(s['ytd_u35_tons'], 10032.0, places=2)
            # If today is an operating day, morning 32t must NOT dilute trailing 10d/30d pace below 2000.0!
            if today_d.weekday() <= 4 and t_str not in holidays:
                self.assertTrue(s['is_intraday_partial'])
                self.assertAlmostEqual(s['trailing_10_pace'], 2000.0, places=1)
                self.assertAlmostEqual(s['trailing_30_pace'], 2000.0, places=1)
                expected_eoy = 10032.0 + (2000.0 - 32.0) + (s['remaining_operating_days'] * 2000.0)
                self.assertAlmostEqual(s['proj_eoy_30d'], expected_eoy, places=1)

    def test_08_watchlist_separates_u35_exempt_from_actionable_voc_violations(self):
        self._clear_tables()
        today_d = date.today()
        stale_15d = (today_d - timedelta(days=15)).isoformat()
        old_voc_400d = (today_d - timedelta(days=400)).isoformat()
        with closing(get_db_connection()) as conn:
            # 30 legal Subpart CC exempt WMU 35 tickets >= 500 ppmw (must NOT crowd out non-exempt alerts!)
            for i in range(30):
                conn.execute(
                    "INSERT INTO truck_logs (truck_id, profile_number, cell_location, date_received, test_status, measured_voc, voc_pass_fail) VALUES (?, 'P-EXEMPT', '35-7', ?, 'COMPLETED', 900.0, 'PASS')",
                    (f'EX-{i}', today_d.isoformat()),
                )
            # 1 true non-exempt STU violation >= 500 ppmw
            conn.execute(
                "INSERT INTO truck_logs (truck_id, profile_number, cell_location, date_received, test_status, measured_voc, voc_pass_fail) VALUES ('STU-VIOL', 'P-STU-V', 'STU-BAY1', ?, 'COMPLETED', 620.0, 'FAIL')",
                (today_d.isoformat(),),
            )
            # 1 Lab VOC Analyzer violation >= 500 ppmw
            conn.execute(
                "INSERT INTO voc_analyzer_logs (profile_number, cp1_number, voc_analyzer_value, original_voc_value, tested_by, test_date) VALUES ('P-LAB-V', 'CP1-55', 540.0, 510.0, 'Chemist', ?)",
                (f"{today_d.isoformat()} 08:30:00",),
            )
            # 1 stale open gate ticket (>10 days old)
            conn.execute(
                "INSERT INTO truck_logs (truck_id, profile_number, manifest_number, gross_weight, cell_location, date_received, test_status) VALUES ('OPEN-OLD', 'P-OPEN', 'MAN-OLD', 60000.0, '35-7', ?, 'WEIGHED IN')",
                (stale_15d,),
            )
            # 1 compliance_tracker profile with 9 drums (<10) but >365d annual review overdue
            conn.execute(
                "INSERT INTO compliance_tracker (profile, last_voc_test_date, drums_since_last_test) VALUES ('P-ANN-OLD', ?, 9)",
                (old_voc_400d,),
            )
            conn.commit()

        data = self.client.get('/api/compliance/overview').get_json()
        wl = data['watchlist']
        cnts = wl['counts']
        # Actionable voc_alerts contains ONLY the 2 non-exempt violations (no 35-7 exempt crowding!)
        self.assertEqual(cnts['voc_alerts'], 2)
        self.assertEqual(cnts['voc_violations'], 2)
        self.assertEqual(cnts['u35_exempt_voc'], 25)
        self.assertTrue(all(not r.get('is_exempt') for r in wl['voc_alerts']))
        # Annual review overdue flagged on >365d tracker item -> counts as OVERDUE
        self.assertEqual(cnts['batch_10_overdue'], 1)
        self.assertTrue(wl['batch_10_queue'][0]['annual_review_overdue'])
        # Open gate ticket flagged > 10D OVERDUE
        self.assertEqual(wl['open_gate_loads'][0]['staging_alert'], '> 10D OVERDUE')
        # Total attention reconciles 1-to-1 with 4 KPI subtitle components
        self.assertEqual(
            cnts['total_attention'],
            cnts['voc_violations'] + cnts['batch_10_overdue'] + cnts['holds_rejects'] + cnts['open_gate_loads'],
        )

    def test_09_norm_endpoint_deduplicates_duplicate_profiles(self):
        self._clear_tables()
        from excel_exports import generate_profile_variance_excel

        with closing(get_db_connection()) as conn:
            conn.execute("DELETE FROM profiles WHERE TRIM(UPPER(profile_number)) = 'CH2129196'")
            # Seed 2 case/whitespace-variant duplicate CNON rows (matching real DB duplicates that bypass UNIQUE)
            conn.execute(
                "INSERT INTO profiles (profile_number, generator, waste_description, win_code, is_user_modified) VALUES ('ch2129196 ', 'NORM GEN A', 'NORM Scale', 'CNON', 0)"
            )
            conn.execute(
                "INSERT INTO profiles (profile_number, generator, waste_description, win_code, is_user_modified) VALUES ('CH2129196', 'NORM GEN A', 'NORM Scale Updated', 'CNON', 1)"
            )
            conn.execute(
                "INSERT INTO truck_logs (truck_id, profile_number, load_number, manifest_number, net_weight, cell_location, date_received, test_status) VALUES ('N-1', 'CH2129196', '1', 'MAN-N1', 40000.0, '35-7', '2026-11-10', 'COMPLETED')"
            )
            conn.execute(
                "INSERT INTO daily_schedule (schedule_date, profile_number, load_count, generator, routing_code) VALUES ('2026-11-10', 'CH2129196', 3, 'NORM GEN A', 'CNON')"
            )
            conn.commit()

        res = self.client.get('/api/compliance/data?report_type=norm&start_date=2026-11-01&end_date=2026-11-30')
        self.assertEqual(res.status_code, 200)
        payload = res.get_json()
        # Must count 1 load & 20.00 Tons (NOT 2x inflated!)
        self.assertEqual(payload['summary']['kpi1_val'], 1)
        self.assertEqual(payload['summary']['kpi3_val'], '20.00 Tons')
        self.assertEqual(len(payload['table_data']), 1)

        # Verify generate_profile_variance_excel deduplicates CH2129196 (1 row, not 2)
        xl_res = generate_profile_variance_excel('2026-11-01', '2026-11-30', limit=20)
        xl_buf = xl_res[0] if isinstance(xl_res, tuple) else xl_res
        wb = openpyxl.load_workbook(xl_buf, data_only=True)
        ws = wb.active
        matches = [
            ws.cell(row=r, column=2).value
            for r in range(1, ws.max_row + 1)
            if str(ws.cell(row=r, column=2).value or '').strip().upper() == 'CH2129196'
        ]
        self.assertEqual(len(matches), 1)


if __name__ == '__main__':
    unittest.main()
