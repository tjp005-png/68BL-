import os
import tempfile
import unittest
from contextlib import closing

class TestReportsAndEodDigest(unittest.TestCase):
    TEST_DATE = '2099-11-04'

    @classmethod
    def setUpClass(cls):
        cls.tmp_dir = tempfile.TemporaryDirectory()
        cls.db_path = os.path.join(cls.tmp_dir.name, 'test_reports_eod_unit.db')
        cls.prev_env_db = os.environ.get('DB_PATH')
        os.environ['DB_PATH'] = cls.db_path
        os.environ['PORT'] = '5098'

        import shared_state
        cls.prev_shared_db = shared_state.DB_PATH
        shared_state.DB_PATH = cls.db_path

        import app as flask_app
        flask_app.upgrade_db()
        cls.app = flask_app.app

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
        self.client = self.app.test_client()

        with closing(get_db_connection()) as conn:
            # Clean up test rows
            conn.execute("DELETE FROM profiles WHERE profile_number LIKE 'TEST-%'")
            conn.execute("DELETE FROM daily_schedule WHERE schedule_date = ?", (self.TEST_DATE,))
            conn.execute("DELETE FROM truck_logs WHERE date_received = ?", (self.TEST_DATE,))

            # 1. Seed profiles
            conn.execute('''
                INSERT INTO profiles (profile_number, generator, win_code, voc_percentage, status, expiration_date)
                VALUES ('TEST-U35-VOC', 'TESORO REFINING', 'CBP', 200.0, 'ACTIVE', '2099-12-31')
            ''')
            conn.execute('''
                INSERT INTO profiles (profile_number, generator, win_code, voc_percentage, status, expiration_date)
                VALUES ('TEST-U35-NONVOC', 'CH LOGISTICS', 'CBP', 0.0, 'ACTIVE', '2099-12-31')
            ''')
            conn.execute('''
                INSERT INTO profiles (profile_number, generator, win_code, voc_percentage, status, expiration_date)
                VALUES ('TEST-U31-LIQ', 'BAKERSFIELD WATER', 'CBPS', 0.0, 'ACTIVE', '2099-12-31')
            ''')
            conn.execute('''
                INSERT INTO profiles (profile_number, generator, win_code, voc_percentage, status, expiration_date)
                VALUES ('TEST-STU-BAY', 'VALLEY SOILS', 'CCS', 0.0, 'ACTIVE', '2099-12-31')
            ''')

            # 2. Seed daily_schedule
            conn.execute('''
                INSERT INTO daily_schedule (schedule_date, start_time, end_time, profile_number, load_count, generator, routing_code)
                VALUES (?, '08:00', '09:00', 'TEST-U35-VOC', 2, 'TESORO REFINING', 'CBP')
            ''', (self.TEST_DATE,))
            conn.execute('''
                INSERT INTO daily_schedule (schedule_date, start_time, end_time, profile_number, load_count, generator, routing_code)
                VALUES (?, '09:00', '10:00', 'TEST-U31-LIQ', 1, 'BAKERSFIELD WATER', 'CBPS')
            ''', (self.TEST_DATE,))

            # 3. Seed truck_logs
            # Unit 35 VOC Load: 50,000 lbs = 25.0 Tons, measured VOC = 200.0 ppm
            conn.execute('''
                INSERT INTO truck_logs (date_received, load_number, manifest_number, profile_number, gross_weight, exit_weight, net_weight, cell_location, measured_voc, test_status)
                VALUES (?, '1', 'MNF001', 'TEST-U35-VOC', 85000, 35000, 50000, '35A', 200.0, 'COMPLETED')
            ''', (self.TEST_DATE,))

            # Unit 35 Non-VOC Load: 40,000 lbs = 20.0 Tons, measured VOC = 0.0 ppm
            conn.execute('''
                INSERT INTO truck_logs (date_received, load_number, manifest_number, profile_number, gross_weight, exit_weight, net_weight, cell_location, measured_voc, test_status)
                VALUES (?, '2', 'MNF002', 'TEST-U35-NONVOC', 75000, 35000, 40000, '35B', 0.0, 'COMPLETED')
            ''', (self.TEST_DATE,))

            # Unit 31 Pond Load: 40,000 lbs = 20.0 Tons, SG = 1.25 -> Gal = 40000 / (1.25 * 8.33) = ~3841.5 gal
            conn.execute('''
                INSERT INTO truck_logs (date_received, load_number, manifest_number, profile_number, gross_weight, exit_weight, net_weight, cell_location, specific_gravity, test_status)
                VALUES (?, '3', 'MNF003', 'TEST-U31-LIQ', 65000, 25000, 40000, '31', 1.25, 'COMPLETED')
            ''', (self.TEST_DATE,))

            # STU Treatment Bay Load: 30,000 lbs = 15.0 Tons
            conn.execute('''
                INSERT INTO truck_logs (date_received, load_number, manifest_number, profile_number, gross_weight, exit_weight, net_weight, cell_location, test_status)
                VALUES (?, '4', 'MNF004', 'TEST-STU-BAY', 65000, 35000, 30000, '34STU', 'COMPLETED')
            ''', (self.TEST_DATE,))

            # Voided ticket: Should be ignored in active tonnage calculations
            conn.execute('''
                INSERT INTO truck_logs (date_received, load_number, manifest_number, profile_number, gross_weight, exit_weight, net_weight, cell_location, test_status)
                VALUES (?, '5', 'MNF005', 'TEST-U35-VOC', 0, 0, 0, '35A', 'VOID')
            ''', (self.TEST_DATE,))

            conn.commit()

    def test_compute_daily_eod_metrics(self):
        from database import get_db_connection
        from email_utils import compute_daily_eod_metrics

        with closing(get_db_connection()) as conn:
            m = compute_daily_eod_metrics(conn, self.TEST_DATE)

        # 1. Multi-unit volumes
        self.assertEqual(m['total_received_loads'], 4)
        self.assertEqual(m['void_count'], 1)
        self.assertEqual(m['u35_loads'], 2)
        self.assertEqual(m['u35_tons'], 45.0)

        self.assertEqual(m['u31_loads'], 1)
        self.assertEqual(m['u31_tons'], 20.0)
        self.assertAlmostEqual(m['u31_gallons'], 3841.5, delta=1.0)
        self.assertEqual(m['u31_avg_sg'], 1.25)

        self.assertEqual(m['stu_loads'], 1)
        self.assertEqual(m['stu_tons'], 15.0)
        self.assertEqual(m['total_site_tons'], 65.0)
        self.assertEqual(m['mtd_site_tons'], 65.0)

        # 2. Unit 35 VOC compliance
        # (25 tons * 200 ppm + 20 tons * 0 ppm) / 45 tons = 5000 / 45 = 111.11 ppm
        self.assertEqual(m['u35_weighted_voc_ppm'], 111.11)
        self.assertEqual(m['u35_voc_tons'], 25.0)
        self.assertEqual(m['u35_voc_loads'], 1)
        self.assertEqual(m['u35_non_voc_tons'], 20.0)
        self.assertEqual(m['u35_non_voc_loads'], 1)

        # 3. Top VOC drivers
        self.assertEqual(len(m['top_voc_drivers']), 1)
        top = m['top_voc_drivers'][0]
        self.assertEqual(top['profile_number'], 'TEST-U35-VOC')
        self.assertEqual(top['share_pct'], 100.0)
        self.assertEqual(top['avg_voc_ppm'], 200.0)

        # 4. Permit Cap Burndown, Safe Daily Pace & Annual Cap Space
        self.assertGreaterEqual(m['ytd_u35_tons'], 298962.68)
        self.assertEqual(m['annual_cap'], 352100.0)
        self.assertAlmostEqual(m['ytd_u35_tons'] + m['ytd_cap_remaining'], 352100.0, places=1)
        self.assertIn('month_safe_target', m)
        self.assertGreater(m['month_safe_target'], 0)
        self.assertIn('daily_safe_pace', m)
        self.assertGreater(m['daily_safe_pace'], 0)
        self.assertIn('remaining_operating_days', m)
        self.assertGreater(m['remaining_operating_days'], 0)

        # 5. Historical trend list (total_tons excludes inbound STU)
        self.assertIsInstance(m['historical_trend'], list)
        self.assertGreater(len(m['historical_trend']), 0)
        self.assertEqual(m['historical_trend'][-1]['total_tons'], 65.0)
        self.assertEqual(m['historical_trend'][-1]['stu_tons'], 15.0)

    def test_build_eod_digest_html(self):
        from email_utils import build_eod_digest_html

        subject, html, m = build_eod_digest_html(self.TEST_DATE)
        self.assertIn('[EOD REPORT]', subject)
        self.assertIn(self.TEST_DATE, subject)
        self.assertIn('65.00 Tons', subject)
        self.assertIn('111.11 ppm', subject)

        # Check all 5 HTML sections (68BL Flush Ledger Design)
        self.assertIn('1. Daily Operations &amp; Multi-Unit Volume', html)
        self.assertIn('2. Permit Cap Burndown, Safe Daily Operating Pace &amp; Annual Limit', html)
        self.assertIn('3. Unit 35 VOC Compliance &amp; Drivers', html)
        self.assertIn('4. Daily Profile Receipt Summary', html)
        self.assertIn('5. Daily LAS Summary &amp; Action Items', html)
        self.assertIn('#1B202A', html)
        self.assertNotIn('#00126b', html)
        self.assertNotIn('🚛', html)
        self.assertNotIn("'Segoe UI'", html)
        self.assertNotIn("'Courier New'", html)

        # Check specific values
        self.assertIn('352,100', html)
        self.assertIn('TEST-U35-VOC', html)
        self.assertIn('Unit 31 Pond Liquids', html)
        self.assertIn('3,842', html)  # Formatted gallons (~3,842 gal)
        self.assertIn('Daily Safe Pace', html)

    def test_reports_route_rendering(self):
        res = self.client.get(f'/reports?date={self.TEST_DATE}')
        self.assertEqual(res.status_code, 200)
        text = res.get_data(as_text=True)

        # Executive KPI dashboard
        self.assertIn('Daily Yellow Ticket Operations & Historical Compliance Dashboard', text)
        self.assertIn('Unit 35 Landfill', text)
        self.assertIn('Unit 31 Pond Liquids', text)
        self.assertIn('STU / Treatment Bays', text)
        self.assertIn('Top VOC Drivers Today', text)
        self.assertIn('Allowable Daily Safe Pace', text)
        self.assertIn('Cap Allocation', text)
        self.assertIn('Q4 & Annual Permit Cap', text)

        # Profile History & Details modal and buttons
        self.assertIn('openProfileHistoryModal', text)
        self.assertIn('id="profileHistoryModal"', text)
        self.assertIn('📜 History', text)
        self.assertIn('phmAvgLoadWeightTons', text)
        self.assertIn('phmAvgLoadWeightLbs', text)
        self.assertIn('phmTableFoot', text)
        self.assertNotIn('/voc_audit', text)
        self.assertNotIn('<th class="text-center">pH</th>', text)

        # EOD email modal and buttons
        self.assertIn('openEodEmailModal', text)
        self.assertIn('id="eodEmailModal"', text)
        self.assertIn('EOD Summary Email', text)

        # Chart canvases
        self.assertIn('chartHistoricalTrend', text)
        self.assertIn('chartVocDrivers', text)

    def test_eod_digest_preview_api(self):
        res = self.client.get(f'/api/eod_digest/preview?date={self.TEST_DATE}')
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertTrue(data['success'])
        self.assertEqual(data['date'], self.TEST_DATE)
        self.assertIn('[EOD REPORT]', data['subject'])
        self.assertIn('Clean Harbors Buttonwillow', data['html'])
        self.assertIn('metrics', data)
        self.assertEqual(data['metrics']['total_site_tons'], 65.0)

    def test_eod_digest_send_api(self):
        from unittest.mock import patch
        with self.client.session_transaction() as sess:
            sess['admin_logged_in'] = True
        with patch('routes_reports.generate_and_send_las_digest', return_value=True):
            res = self.client.post('/api/eod_digest/send', json={
                'date': self.TEST_DATE,
                'recipient': 'test.recipient@cleanharbors.com'
            })
            self.assertEqual(res.status_code, 200)
            data = res.get_json()
            self.assertTrue(data['success'])
            self.assertIn('recipient', data)
            self.assertEqual(data['recipient'], 'test.recipient@cleanharbors.com')

    def test_profile_history_api(self):
        res = self.client.get('/api/profile/TEST-U35-VOC/history')
        self.assertEqual(res.status_code, 200)
        loads = res.get_json()
        self.assertIsInstance(loads, list)
        self.assertGreaterEqual(len(loads), 1)
        self.assertEqual(loads[0]['job_id'], '1')
        self.assertEqual(loads[0]['manifest'], 'MNF001')
        self.assertEqual(loads[0]['weight'], 50000.0)

    def test_yellow_entry_eod_button(self):
        res = self.client.get(f'/yellow_entry?date={self.TEST_DATE}')
        self.assertEqual(res.status_code, 200)
        text = res.get_data(as_text=True)
        self.assertIn('EOD Summary Email', text)
        self.assertIn('openEodEmailModal', text)
        self.assertIn('id="eodEmailModal"', text)

    def test_live_metrics_api(self):
        res = self.client.get('/api/reports/live_metrics?date=2026-11-04')
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertTrue(data['success'])
        self.assertEqual(data['date'], '2026-11-04')
        m = data['metrics']
        self.assertIn('u35_tons', m)
        self.assertIn('u31_gallons', m)
        self.assertIn('stu_tons', m)
        self.assertIn('annual_cap', m)
        self.assertIn('ytd_cap_remaining', m)
        self.assertIn('daily_safe_pace', m)
        self.assertIn('remaining_operating_days', m)
        self.assertIn('workweek_label', m)
        self.assertIn('schedule_mode', m)

    def test_cap_config_api_and_workweek_toggle(self):
        with self.client.session_transaction() as sess:
            sess['admin_logged_in'] = True
        # 1. Toggle to 6-day Mon-Sat
        res = self.client.post('/api/reports/cap_config', json={
            'date': '2026-11-04',
            'include_saturdays': 1
        })
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertTrue(data['success'])
        m = data['metrics']
        self.assertEqual(m['include_saturdays'], 1)
        self.assertEqual(m['schedule_mode'], '6day')
        self.assertEqual(m['remaining_operating_days'], 45) # 45 days Mon-Sat Nov 4 - Dec 31 2026

        # 2. Toggle back to 5-day Mon-Fri
        res = self.client.post('/api/reports/cap_config', json={
            'date': '2026-11-04',
            'include_saturdays': 0
        })
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertTrue(data['success'])
        m = data['metrics']
        self.assertEqual(m['include_saturdays'], 0)
        self.assertEqual(m['schedule_mode'], '5day')
        self.assertEqual(m['remaining_operating_days'], 38) # 38 days Mon-Fri Nov 4 - Dec 31 2026 (closed Nov 26-27, Dec 24-25; open Dec 31)

        # 3. Adjust annual cap and verify Q4 cap space recalculation
        res = self.client.post('/api/reports/cap_config', json={
            'date': '2026-11-04',
            'annual_cap': 355000.0,
            'q1_q3_actual': 300000.0
        })
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        m = data['metrics']
        self.assertEqual(m['annual_cap'], 355000.0)
        self.assertEqual(m['q1_q3_actual'], 300000.0)
        self.assertEqual(m['q4_initial_cap'], 55000.0) # 355000 - 300000

        # Reset back to base values
        self.client.post('/api/reports/cap_config', json={
            'date': '2026-11-04',
            'annual_cap': 352100.0,
            'q1_q3_actual': 300142.77,
            'include_saturdays': 0
        })

    def test_cap_allocation_and_buffer_space(self):
        with self.client.session_transaction() as sess:
            sess['admin_logged_in'] = True
        # 1. Baseline: Auto Even Split
        res = self.client.get('/api/reports/live_metrics?date=2026-11-04')
        self.assertEqual(res.status_code, 200)
        base_m = res.get_json()['metrics']
        base_target = base_m['month_safe_target']
        base_cap_start = base_m['cap_at_start_of_month']
        self.assertFalse(base_m['is_custom_alloc'])
        self.assertEqual(base_m['buffer_space_tons'], 0.0)

        # 2. Configure Contingency Buffer Space = 2,000 Tons
        res = self.client.post('/api/reports/cap_config', json={
            'date': '2026-11-04',
            'buffer_space_tons': 2000.0
        })
        self.assertEqual(res.status_code, 200)
        buf_m = res.get_json()['metrics']
        self.assertFalse(buf_m['is_custom_alloc'])
        self.assertEqual(buf_m['buffer_space_tons'], 2000.0)
        # Target should be (cap_at_start - 2000) / 2
        expected_target = round((base_cap_start - 2000.0) / 2, 2)
        self.assertEqual(buf_m['month_safe_target'], expected_target)
        self.assertIn("2,000t buffer reserved", buf_m['month_alloc_subtext'])
        # Daily safe pace should be strictly lower than baseline due to reserved buffer
        self.assertLess(buf_m['daily_safe_pace'], base_m['daily_safe_pace'])

        # 3. Configure Custom Month Target = 14,500 Tons
        res = self.client.post('/api/reports/cap_config', json={
            'date': '2026-11-04',
            'month_alloc_target': 14500.0
        })
        self.assertEqual(res.status_code, 200)
        custom_m = res.get_json()['metrics']
        self.assertTrue(custom_m['is_custom_alloc'])
        self.assertEqual(custom_m['month_safe_target'], 14500.0)
        self.assertEqual(custom_m['custom_month_target'], 14500.0)
        self.assertIn("Custom target", custom_m['month_alloc_subtext'])

        # 4. Reset to Auto Even Split
        res = self.client.post('/api/reports/cap_config', json={
            'date': '2026-11-04',
            'reset_month_alloc': True
        })
        self.assertEqual(res.status_code, 200)
        reset_m = res.get_json()['metrics']
        self.assertFalse(reset_m['is_custom_alloc'])
        self.assertEqual(reset_m['buffer_space_tons'], 0.0)
        self.assertEqual(reset_m['month_safe_target'], base_target)
        self.assertEqual(reset_m['daily_safe_pace'], base_m['daily_safe_pace'])

    def test_rolling_date_math(self):
        from database import get_db_connection
        from email_utils import compute_daily_eod_metrics

        with closing(get_db_connection()) as conn:
            # October 2026: 3 remaining months
            m_oct = compute_daily_eod_metrics(conn, '2026-10-15')
            self.assertEqual(m_oct['month_name'], 'October')
            self.assertEqual(m_oct['remaining_months'], 3)

            # November 2026: 2 remaining months
            m_nov = compute_daily_eod_metrics(conn, '2026-11-04')
            self.assertEqual(m_nov['month_name'], 'November')
            self.assertEqual(m_nov['remaining_months'], 2)

            # December 2026: 1 remaining month
            m_dec = compute_daily_eod_metrics(conn, '2026-12-10')
            self.assertEqual(m_dec['month_name'], 'December')
            self.assertEqual(m_dec['remaining_months'], 1)

    def test_dynamic_tonnage_burndown(self):
        from database import get_db_connection
        from email_utils import compute_daily_eod_metrics

        with closing(get_db_connection()) as conn:
            m_before = compute_daily_eod_metrics(conn, self.TEST_DATE)
            prev_u35 = m_before['u35_tons']
            prev_rem = m_before['ytd_cap_remaining']

            # Insert a new 20.0 Ton Unit 35 load
            conn.execute('''
                INSERT INTO truck_logs (date_received, load_number, manifest_number, profile_number, gross_weight, exit_weight, net_weight, cell_location, test_status)
                VALUES (?, '99', 'MNF-NEW', 'TEST-U35-NONVOC', 75000, 35000, 40000, '35A', 'COMPLETED')
            ''', (self.TEST_DATE,))
            conn.commit()

            m_after = compute_daily_eod_metrics(conn, self.TEST_DATE)
            self.assertAlmostEqual(m_after['u35_tons'], prev_u35 + 20.0, places=2)
            self.assertAlmostEqual(m_after['ytd_cap_remaining'], prev_rem - 20.0, places=2)

    def test_reports_template_dynamic_controls(self):
        res = self.client.get(f'/reports?date={self.TEST_DATE}')
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)

        # Workweek toggle buttons
        self.assertIn('id="btnWorkweek5"', html)
        self.assertIn('id="btnWorkweek6"', html)
        self.assertIn('setWorkweekMode', html)

        # Cap config modal and settings button
        self.assertIn('id="capConfigModal"', html)
        self.assertIn('openCapConfigModal', html)
        self.assertIn('saveCapConfig', html)

        # Reactive refresh & Filter view badge
        self.assertIn('refreshLiveMetrics', html)
        self.assertIn('id="kpiFilterBadge"', html)
        self.assertIn('kpiDailySafePace', html)
        self.assertIn('kpiPaceDiff', html)
        self.assertIn('kpiMonthAllocHeader', html)
        self.assertIn('kpiYtdRemaining', html)

    def test_reports_workbench_design_language(self):
        res = self.client.get(f'/reports?date={self.TEST_DATE}')
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)

        # 68BL Industrial Workbench Shell & Sidebar
        self.assertIn('schedule-app-container', html)
        self.assertIn('id="reportsNavOffcanvas"', html)
        self.assertIn('id="reportsDockedSidebar"', html)
        self.assertIn('id="topWorkbenchHeader"', html)
        self.assertIn('id="topCommandBar"', html)
        self.assertIn('id="topTelemetryRibbon"', html)
        self.assertIn('id="permitCapWorkbenchStrip"', html)
        self.assertIn('setReportsPortalView', html)
        self.assertIn('toggleSidebarPin', html)
        self.assertIn('navReportsDate', html)

        # Verify Schedule Portal links back to Daily Reports in its sidebar
        res_sched = self.client.get(f'/schedule?date={self.TEST_DATE}')
        self.assertEqual(res_sched.status_code, 200)
        sched_html = res_sched.get_data(as_text=True)
        self.assertIn('Daily Reports', sched_html)

    def test_yellow_entry_transfer_move(self):
        from database import get_db_connection
        source_date = '2026-11-20'
        target_date = '2026-11-21'

        with closing(get_db_connection()) as conn:
            cur1 = conn.execute('''
                INSERT INTO truck_logs (date_received, truck_id, load_number, manifest_number, profile_number, gross_weight, exit_weight, net_weight, cell_location, test_status)
                VALUES (?, 'T-MOVE-1', 'T-MOVE-1', 'MNF-M1', 'TEST-U35-VOC', 60000, 0, 30.0, '35', 'COMPLETED')
            ''', (source_date,))
            cur2 = conn.execute('''
                INSERT INTO truck_logs (date_received, truck_id, load_number, manifest_number, profile_number, gross_weight, exit_weight, net_weight, cell_location, test_status)
                VALUES (?, 'T-MOVE-2', 'T-MOVE-2', 'MNF-M2', 'TEST-U35-NONVOC', 50000, 0, 25.0, '35', 'COMPLETED')
            ''', (source_date,))
            conn.commit()
            id1 = cur1.lastrowid
            id2 = cur2.lastrowid

        res = self.client.post('/api/yellow_entry/transfer_date', json={
            'source_date': source_date,
            'target_date': target_date,
            'mode': 'move',
            'log_ids': [id1]
        })
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertTrue(data['success'])
        self.assertEqual(data['transferred_count'], 1)
        self.assertEqual(data['transferred_ids'], [id1])

        # Verify id1 is now on target_date and id2 remains on source_date
        with closing(get_db_connection()) as conn:
            row1 = conn.execute("SELECT date_received FROM truck_logs WHERE id = ?", (id1,)).fetchone()
            row2 = conn.execute("SELECT date_received FROM truck_logs WHERE id = ?", (id2,)).fetchone()
            self.assertEqual(row1['date_received'], target_date)
            self.assertEqual(row2['date_received'], source_date)

    def test_yellow_entry_transfer_duplicate_guard(self):
        from database import get_db_connection
        source_date = '2026-11-22'
        target_date = '2026-11-23'

        with closing(get_db_connection()) as conn:
            # Existing ticket on target_date
            conn.execute('''
                INSERT INTO truck_logs (date_received, truck_id, load_number, manifest_number, profile_number, gross_weight, exit_weight, net_weight, cell_location, test_status)
                VALUES (?, 'DUP-TICKET-99', 'DUP-TICKET-99', 'MNF-TARGET', 'TEST-U35-VOC', 40000, 0, 20.0, '35', 'COMPLETED')
            ''', (target_date,))
            # Ticket on source_date with identical truck_id
            cur = conn.execute('''
                INSERT INTO truck_logs (date_received, truck_id, load_number, manifest_number, profile_number, gross_weight, exit_weight, net_weight, cell_location, test_status)
                VALUES (?, 'DUP-TICKET-99', 'DUP-TICKET-99', 'MNF-SOURCE', 'TEST-U35-VOC', 40000, 0, 20.0, '35', 'COMPLETED')
            ''', (source_date,))
            conn.commit()
            source_id = cur.lastrowid

        res = self.client.post('/api/yellow_entry/transfer_date', json={
            'source_date': source_date,
            'target_date': target_date,
            'mode': 'move',
            'log_ids': [source_id]
        })
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertTrue(data['success'])
        self.assertEqual(data['transferred_count'], 0)
        self.assertEqual(data['skipped_count'], 1)
        self.assertIn('DUP-TICKET-99', data['skipped_tickets'][0])

    def test_yellow_entry_transfer_copy(self):
        from database import get_db_connection
        source_date = '2026-11-24'
        target_date = '2026-11-25'

        with closing(get_db_connection()) as conn:
            cur = conn.execute('''
                INSERT INTO truck_logs (date_received, truck_id, load_number, manifest_number, profile_number, gross_weight, exit_weight, net_weight, cell_location, test_status)
                VALUES (?, 'CPY-TICKET-1', 'CPY-TICKET-1', 'MNF-CPY', 'TEST-U35-VOC', 70000, 0, 35.0, '35', 'COMPLETED')
            ''', (source_date,))
            conn.commit()
            orig_id = cur.lastrowid

        res = self.client.post('/api/yellow_entry/transfer_date', json={
            'source_date': source_date,
            'target_date': target_date,
            'mode': 'copy',
            'log_ids': [orig_id]
        })
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertTrue(data['success'])
        self.assertEqual(data['transferred_count'], 1)

        # Verify original ticket remains on source_date and a clone exists on target_date
        with closing(get_db_connection()) as conn:
            orig = conn.execute("SELECT * FROM truck_logs WHERE id = ?", (orig_id,)).fetchone()
            self.assertEqual(orig['date_received'], source_date)
            clones = conn.execute("SELECT * FROM truck_logs WHERE date_received = ? AND truck_id = 'CPY-TICKET-1'", (target_date,)).fetchall()
            self.assertEqual(len(clones), 1)

    def test_yellow_entry_template_transfer_controls(self):
        res = self.client.get(f'/yellow_entry?date={self.TEST_DATE}')
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)

        self.assertIn('openTransferYellowModal', html)
        self.assertIn('id="transferYellowModal"', html)
        self.assertIn('id="transferTargetDate"', html)
        self.assertIn('transferModeMove', html)
        self.assertIn('transferModeCopy', html)
        self.assertIn('btnSubmitTransfer', html)
        self.assertIn('executeTransferYellowTickets', html)

    def test_las_report_email_skips_saturday_and_sunday(self):
        from datetime import datetime
        from unittest.mock import patch
        from routes_backups import should_trigger_scheduled_las_digest
        from email_utils import is_weekend_date, generate_and_send_las_digest

        # Friday 2026-11-06 @ 16:45 -> triggers once
        fri_1645 = datetime(2026, 11, 6, 16, 45)
        self.assertTrue(should_trigger_scheduled_las_digest(fri_1645, None))
        self.assertFalse(should_trigger_scheduled_las_digest(fri_1645, '2026-11-06'))

        # Saturday 2026-11-07 @ 16:45 & Sunday 2026-11-08 @ 16:45 -> must NOT trigger
        sat_1645 = datetime(2026, 11, 7, 16, 45)
        sun_1645 = datetime(2026, 11, 8, 16, 45)
        self.assertFalse(should_trigger_scheduled_las_digest(sat_1645, None))
        self.assertFalse(should_trigger_scheduled_las_digest(sun_1645, None))
        self.assertTrue(is_weekend_date('2026-11-07'))
        self.assertTrue(is_weekend_date('2026-11-08'))
        self.assertFalse(is_weekend_date('2026-11-09'))

        # Monday 2026-11-09 @ 16:45 -> triggers
        mon_1645 = datetime(2026, 11, 9, 16, 45)
        self.assertTrue(should_trigger_scheduled_las_digest(mon_1645, '2026-11-06'))

        # Direct call with skip_weekends=True on Saturday/Sunday returns False without sending
        with patch('email_utils.send_email_alert') as mock_send:
            self.assertFalse(generate_and_send_las_digest(target_date='2026-11-07', skip_weekends=True))
            self.assertFalse(generate_and_send_las_digest(target_date='2026-11-08', skip_weekends=True))
            mock_send.assert_not_called()

    def test_tonnage_report_precedence_and_stu_single_count_across_reports(self):
        """
        Verify:
        1. Tonnage Report STU->35 row supersedes same-date VPI PUT_PILE estimate (no double count).
        2. Unsynced dates with only PUT_PILE still include PUT_PILE in U35 totals.
        3. Inbound STU bay scale loads are excluded from total_site_tons, mtd_site_tons,
           historical_trend total_tons, and compliance tonnage_ytd Total YTD.
        """
        from database import get_db_connection
        from email_utils import compute_daily_eod_metrics

        d1, d2, d3 = '2099-12-10', '2099-12-11', '2099-12-12'
        try:
            with closing(get_db_connection()) as conn:
                conn.execute("DELETE FROM truck_logs WHERE date_received IN (?, ?, ?)", (d1, d2, d3))
                conn.execute("DELETE FROM vpi_disposal_log WHERE processed_date IN (?, ?, ?)", (d1, d2, d3))

                # Dec 10: 20t U35 + 12t inbound STU scale load (exit_weight set so tonnage_ytd includes)
                conn.execute('''
                    INSERT INTO truck_logs (date_received, truck_id, load_number, manifest_number, profile_number, gross_weight, exit_weight, net_weight, cell_location, test_status)
                    VALUES (?, 'DEC10-U35', '1', 'M10-1', 'TEST-U35-NONVOC', 75000, 35000, 20.0, '35A', 'COMPLETED')
                ''', (d1,))
                conn.execute('''
                    INSERT INTO truck_logs (date_received, truck_id, load_number, manifest_number, profile_number, gross_weight, exit_weight, net_weight, cell_location, test_status)
                    VALUES (?, 'DEC10-STU', '2', 'M10-2', 'TEST-STU-BAY', 59000, 35000, 12.0, '34', 'COMPLETED')
                ''', (d1,))

                # Dec 11: 30t U35 bulk + 10t VPI Put Pile + 14.5t Tonnage Report STU->35 (14.5t must supersede 10t)
                conn.execute('''
                    INSERT INTO truck_logs (date_received, truck_id, load_number, manifest_number, profile_number, gross_weight, exit_weight, net_weight, cell_location, test_status)
                    VALUES (?, 'DEC11-U35', '3', 'M11-1', 'TEST-U35-NONVOC', 95000, 35000, 30.0, '35B', 'COMPLETED')
                ''', (d2,))
                conn.execute('''
                    INSERT INTO vpi_disposal_log (batch_id, track_no, processed_date, upload_timestamp, inb_prof, process_type, item_category, weight_lbs, weight_tons, voc_ppm, voc_weight_product)
                    VALUES ('PUTPILE-DEC11', 'PP-11', ?, '2099-12-11T12:00:00', 'STU-PUT-PILE', 'PUT_PILE', 'PUT_PILE', 20000.0, 10.0, 0.0, 0.0)
                ''', (d2,))
                conn.execute('''
                    INSERT INTO vpi_disposal_log (batch_id, track_no, processed_date, upload_timestamp, inb_prof, process_type, item_category, weight_lbs, weight_tons, voc_ppm, voc_weight_product)
                    VALUES ('TONNAGE-REPORT-2099', 'STU-TR-20991211', ?, '2099-12-11T16:00:00', 'STU-DRUMS', 'DRUM', 'DRUM', 29000.0, 14.5, 0.0, 0.0)
                ''', (d2,))

                # Dec 12: 8.25t VPI Put Pile ONLY (no Tonnage Report row -> fallback applies)
                conn.execute('''
                    INSERT INTO vpi_disposal_log (batch_id, track_no, processed_date, upload_timestamp, inb_prof, process_type, item_category, weight_lbs, weight_tons, voc_ppm, voc_weight_product)
                    VALUES ('PUTPILE-DEC12', 'PP-12', ?, '2099-12-12T12:00:00', 'STU-PUT-PILE', 'PUT_PILE', 'PUT_PILE', 16500.0, 8.25, 0.0, 0.0)
                ''', (d3,))
                conn.commit()

                m_d2 = compute_daily_eod_metrics(conn, target_date=d2)
                self.assertEqual(m_d2['u35_tons'], 44.5)
                self.assertEqual(m_d2['total_site_tons'], 44.5)
                self.assertEqual(m_d2['vpi_drum_tons'], 14.5)
                self.assertEqual(m_d2['vpi_put_pile_tons'], 0.0)

                m_d3 = compute_daily_eod_metrics(conn, target_date=d3)
                self.assertEqual(m_d3['u35_tons'], 8.25)
                self.assertEqual(m_d3['vpi_put_pile_tons'], 8.25)
                # MTD across Dec 10-12: 20 + (30 + 14.5) + 8.25 = 72.75 (excludes 12t inbound STU)
                self.assertEqual(m_d3['mtd_u35_tons'], 72.75)
                self.assertEqual(m_d3['mtd_site_tons'], 72.75)

                trend_by_date = {row['date']: row for row in m_d3['historical_trend']}
                self.assertEqual(trend_by_date[d1]['total_tons'], 20.0)
                self.assertEqual(trend_by_date[d1]['stu_tons'], 12.0)
                self.assertEqual(trend_by_date[d2]['u35_tons'], 44.5)
                self.assertEqual(trend_by_date[d3]['u35_tons'], 8.25)

            # /reports page on Dec 11 shows Tonnage Report STU->35 and omits superseded Put Pile
            res_rep = self.client.get(f'/reports?date={d2}')
            self.assertEqual(res_rep.status_code, 200)
            rep_html = res_rep.get_data(as_text=True)
            self.assertIn('STU Drum Transfer to Landfill 35 (Tonnage Report)', rep_html)
            self.assertNotIn('STU Cell 34 Put Piles', rep_html)

            # /api/compliance/data tonnage_ytd across Dec 10-12 excludes inbound STU (12t) and includes STU->35 + fallback
            res_comp = self.client.get(f'/api/compliance/data?report_type=tonnage_ytd&start_date={d1}&end_date={d3}')
            self.assertEqual(res_comp.status_code, 200)
            comp_data = res_comp.get_json()
            self.assertEqual(comp_data['summary']['kpi2_val'], '72.75 Tons')
            self.assertEqual(comp_data['summary']['kpi4_val'], '12.00 Tons')
            self.assertEqual(comp_data['summary']['kpi1_val'], '72.75 Tons')
        finally:
            with closing(get_db_connection()) as conn:
                conn.execute("DELETE FROM truck_logs WHERE date_received IN (?, ?, ?)", (d1, d2, d3))
                conn.execute("DELETE FROM vpi_disposal_log WHERE processed_date IN (?, ?, ?)", (d1, d2, d3))
                conn.commit()

if __name__ == '__main__':
    unittest.main()
