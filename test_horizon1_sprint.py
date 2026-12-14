"""
Unit test suite covering all 5 Horizon 1 Sprint deliverables:
1.1 Per-User Hub Customization (CSS tokens, themes + custom hex picker, pinned header shortcuts,
    Left/Right Schedule drawer, and GET /api/quick-schedule)
1.2 Yellow Entry <-> Daily Schedule 1-click profile picker & TomSelect pre-seeding
1.3 Schedule 1280px laptop responsive table column fit
1.4 STU / Drum storage clock & action alert chips (3d uncoded, 60d/90d aging, Area-3 open, Missed in WIN)
1.5 Live Port 5000 auto-start/reboot watchdog + deploy/rollback pause handshake
"""
import os
import tempfile
import unittest
from contextlib import closing
from datetime import date

os.environ['TESTING'] = 'True'


class TestHorizon1Sprint(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp_dir = tempfile.TemporaryDirectory()
        cls.db_path = os.path.join(cls.tmp_dir.name, 'unit_test_horizon1.db')
        cls.prev_env_db = os.environ.get('DB_PATH')
        os.environ['DB_PATH'] = cls.db_path

        import shared_state
        cls.prev_shared_db = shared_state.DB_PATH
        shared_state.DB_PATH = cls.db_path

        import app as app_mod
        cls.app_mod = app_mod
        cls.flask_app = app_mod.app
        cls.flask_app.config['TESTING'] = True
        cls.client = cls.flask_app.test_client()

        app_mod.upgrade_db()

        cls.today_str = date.today().isoformat()
        from database import get_db_connection
        with closing(get_db_connection()) as conn:
            # Seed profiles
            conn.execute('''
                INSERT OR IGNORE INTO profiles (profile_number, generator, win_code, voc_percentage, status)
                VALUES ('H1-U35-001', 'Alpha Refinery', 'CBP', '12.5', 'ACTIVE')
            ''')
            conn.execute('''
                INSERT OR IGNORE INTO profiles (profile_number, generator, win_code, voc_percentage, status)
                VALUES ('H1-U31-002', 'Beta Liquids', 'CNOS', '0.133', 'ACTIVE')
            ''')
            # Seed today's schedule
            conn.execute('''
                INSERT INTO daily_schedule (schedule_date, start_time, profile_number, load_count, generator, waste_type, routing_code, voc_level)
                VALUES (?, '07:00', 'H1-U35-001', 3, 'Alpha Refinery', 'Soil', 'CBP', '12.5')
            ''', (cls.today_str,))
            conn.execute('''
                INSERT INTO daily_schedule (schedule_date, start_time, profile_number, load_count, generator, waste_type, routing_code, voc_level)
                VALUES (?, '08:00', 'H1-U31-002', 2, 'Beta Liquids', 'Liquid', 'CNOS', '0.133')
            ''', (cls.today_str,))
            # Seed 1 logged ticket for H1-U35-001 so Yellow Entry chip shows 1/3
            conn.execute('''
                INSERT INTO truck_logs (date_received, truck_id, manifest_number, profile_number, cell_location, grid_location, net_weight, test_status)
                VALUES (?, '543001', '012345678JJK', 'H1-U35-001', '35', 'G12', 40000, 'COMPLETED')
            ''', (cls.today_str,))

            # Seed drum_inventory rows for 3d uncoded, 60d amber, 90d red, Area-3 open, Missed in WIN
            drum_rows = [
                ('A00H10001', 'H1-U35-001', 'STAB 1', 450, 95, 'FINAL CODED', 'A-1', '', ''),
                ('A00H10002', 'H1-U35-001', 'STAB 1', 420, 65, 'FINAL CODED', 'A-2', '', ''),
                ('A00H10003', 'H1-U35-001', 'UNCODED', 400, 5, 'PLANT RECEIVED', 'A-1', '', ''),
                ('A00H10004', 'H1-U35-001', 'UNCODED', 400, 1, 'PLANT RECEIVED', 'A-1', '', ''),
                ('A00H10005', 'H1-U35-001', 'STAB 15', 380, 12, 'REJECTED', 'Area-3', '', ''),
                ('A00H10006', 'H1-U35-001', 'STAB 1', 410, 10, 'FINAL CODED', 'A-2', '', 'MISSED_IN_WIN'),
                # Should be excluded from alerts: disposed / deleted / Area-3 with outgoing manifest
                ('A00H10007', 'H1-U35-001', 'STAB 15', 380, 14, 'REJECTED', 'Area-3', '099887766JJK', ''),
                ('A00H10008', 'H1-U35-001', 'STAB 1', 410, 120, 'DELETED', 'A-1', '', ''),
            ]
            for trk, prof, pt, wt, age, st, loc, out_m, wsf in drum_rows:
                conn.execute('''
                    INSERT INTO drum_inventory (
                        track_no, inb_prof, process_type, weight, age, status, location,
                        outgoing_manifest, win_sync_flag, import_date, vpi_confirmed
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
                ''', (trk, prof, pt, wt, age, st, loc, out_m, wsf, cls.today_str))
            conn.commit()

    @classmethod
    def tearDownClass(cls):
        import shared_state
        shared_state.DB_PATH = cls.prev_shared_db
        if cls.prev_env_db is None:
            os.environ.pop('DB_PATH', None)
        else:
            os.environ['DB_PATH'] = cls.prev_env_db
        cls.tmp_dir.cleanup()

    def test_01_customization_css_js_and_cache_headers(self):
        repo_root = os.path.dirname(os.path.abspath(__file__))
        with open(os.path.join(repo_root, 'static', 'css', 'workbench.css'), encoding='utf-8') as f:
            css = f.read()
        for token in (
            '--wb-accent: #970000;',
            '--wb-accent-dark: #7A0000;',
            '--wb-accent-rgb: 151, 0, 0;',
            '--wb-accent-contrast: #FFFFFF;',
            'html[data-wb-theme="ocean"]',
            'html[data-wb-theme="emerald"]',
            'html[data-wb-theme="department"][data-wb-page="schedule"]',
            'html[data-wb-theme="vivid"]',
            'html[data-wb-canvas="soft"]',
            'html[data-wb-density="compact"]',
            'html[data-wb-scale="large"]',
            '.wb-shortcuts-bar',
            '#wbPinnedShortcutsBar',
            '@media print',
        ):
            self.assertIn(token, css)

        with open(os.path.join(repo_root, 'static', 'js', 'workbench.js'), encoding='utf-8') as f:
            js = f.read()
        for token in (
            'window.WorkbenchPrefs',
            'wb_user_prefs_v1',
            'wbCustomHexColor',
            'wbCustomHexText',
            '_contrastForHex',
            'wbPinnedShortcutsBar',
            'wbQuickPeekDrawer',
            '/api/quick-schedule',
        ):
            self.assertIn(token, js)

        # Ensure app-owned workbench assets use ETag revalidation (public, no-cache)
        r_css = self.client.get('/static/css/workbench.css')
        try:
            self.assertEqual(r_css.status_code, 200)
            self.assertEqual(r_css.headers.get('Cache-Control'), 'public, no-cache')
        finally:
            r_css.close()
        r_js = self.client.get('/static/js/workbench.js')
        try:
            self.assertEqual(r_js.status_code, 200)
            self.assertEqual(r_js.headers.get('Cache-Control'), 'public, no-cache')
        finally:
            r_js.close()

    def test_02_sidebar_customization_triggers_and_filtered_catalog(self):
        for route, expected_page in (
            ('/', 'home'),
            ('/schedule', 'schedule'),
            ('/yellow_entry', 'yellow_entry'),
            ('/stu/hub?view=inventory', 'stu_hub'),
        ):
            resp = self.client.get(route)
            self.assertEqual(resp.status_code, 200, f"Route {route} failed")
            html = resp.get_data(as_text=True)
            self.assertIn('Customize Display', html)
            self.assertIn("Today's Schedule Peek", html)
            self.assertIn('window.__WB_SHORTCUT_CATALOG', html)
            self.assertIn(f'data-wb-active-page="{expected_page}"', html)
            # Disabled default module ('tonnage') must not appear in shortcut catalog
            self.assertNotIn('"tonnage"', html.split('window.__WB_SHORTCUT_CATALOG')[1][:2000])

        home_html = self.client.get('/').get_data(as_text=True)
        self.assertIn('id="btnHomeCustomizeDisplay"', home_html)

    def test_03_quick_schedule_api_endpoint(self):
        resp = self.client.get(f'/api/quick-schedule?date={self.today_str}')
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertTrue(data.get('success'))
        self.assertEqual(data.get('date'), self.today_str)
        self.assertGreaterEqual(data['summary']['sched_loads'], 5)
        profs = {r['profile_number'] for r in data['rows']}
        self.assertIn('H1-U35-001', profs)
        self.assertIn('H1-U31-002', profs)

    def test_04_schedule_left_right_drawer_and_1280px_columns(self):
        html = self.client.get(f'/schedule?date={self.today_str}').get_data(as_text=True)
        for token in (
            'id="btnAddFormFlipSide"',
            'applyScheduleAddDrawerSide',
            '#addScheduleOffcanvas.is-pinned.wb-side-left',
            'data-wb-add-pinned',
            'sched-col-lock',
            'sched-col-loads',
            'sched-col-profile',
            'sched-col-generator',
            'sched-col-requestor',
            'sched-col-tons',
            '@media (max-width: 1519.98px)',
        ):
            self.assertIn(token, html)

    def test_05_yellow_entry_scheduled_profile_picker(self):
        html = self.client.get(f'/yellow_entry?date={self.today_str}').get_data(as_text=True)
        self.assertIn('id="yellowScheduledChipsWrap"', html)
        self.assertIn('data-sched-profile="H1-U35-001"', html)
        self.assertIn('data-sched-unit="35"', html)
        self.assertIn('1/3', html)
        self.assertIn('data-sched-profile="H1-U31-002"', html)
        self.assertIn('data-sched-unit="31"', html)
        self.assertIn('0/2', html)
        self.assertIn('pickScheduledYellowProfile', html)
        self.assertIn("Today's Scheduled Loads", html)

    def test_06_stu_drum_aging_alerts_and_home_deep_links(self):
        from database import get_db_connection
        from routes_stu import compute_drum_aging_alerts
        with closing(get_db_connection()) as conn:
            alerts = compute_drum_aging_alerts(conn)
        self.assertEqual(alerts['aging_90_plus'], 1)
        self.assertEqual(alerts['aging_60_89'], 1)
        self.assertEqual(alerts['aging_60_plus'], 2)
        self.assertEqual(alerts['uncoded_3_plus'], 1)
        self.assertEqual(alerts['area3_open'], 1)
        self.assertEqual(alerts['missed_in_win'], 1)
        self.assertEqual(alerts['total_alerts'], 5)

        stu_html = self.client.get('/stu/hub?view=inventory').get_data(as_text=True)
        for token in (
            'id="pill-uncoded-3-btn"',
            'id="pill-aging-60-btn"',
            'id="pill-aging-90-btn"',
            'id="pill-area3-open-btn"',
            'id="pill-missed-win-btn"',
            'data-outgoing-manifest=',
            'SPECIAL_ALERT_PILLS',
        ):
            self.assertIn(token, stu_html)

        home_html = self.client.get('/').get_data(as_text=True)
        self.assertIn('id="homeDrumAlertsStrip"', home_html)
        for alert_key in ('AGING_90', 'AGING_60', 'UNCODED_3', 'AREA3_OPEN', 'MISSED_IN_WIN'):
            self.assertIn(f'/stu/hub?view=inventory&alert={alert_key}', home_html)

    def test_07_live_5000_watchdog_and_deploy_handshake(self):
        repo_root = os.path.dirname(os.path.abspath(__file__))
        wd_path = os.path.join(repo_root, 'start_live_5000_watchdog.bat')
        self.assertTrue(os.path.isfile(wd_path))
        with open(wd_path, encoding='utf-8') as f:
            wd = f.read()
        for token in ('Truck_Log_App.exe', '/api/health', '.watchdog_paused', '--install-startup', '--remove-startup'):
            self.assertIn(token, wd)

        for bat_name in ('deploy_live_5000.bat', 'rollback_live_5000.bat'):
            with open(os.path.join(repo_root, bat_name), encoding='utf-8') as f:
                txt = f.read()
            self.assertIn('.watchdog_paused', txt, f"{bat_name} missing watchdog pause handshake")

    def test_08_decluttered_mode_and_compact_print_schedule(self):
        repo_root = os.path.dirname(os.path.abspath(__file__))
        with open(os.path.join(repo_root, 'static', 'js', 'workbench.js'), encoding='utf-8') as f:
            js = f.read()
        for token in (
            'simplifiedView: false',
            'html.dataset.wbSimplified',
            'data-wb-seg="simplifiedView:true"',
            'wbSimplifiedIndicatorPill',
            'Decluttered &bull; Show Full',
        ):
            self.assertIn(token, js)

        with open(os.path.join(repo_root, 'static', 'css', 'workbench.css'), encoding='utf-8') as f:
            css = f.read()
        # Decluttered rules must live strictly inside @media screen so printing is unaffected
        self.assertIn('@media screen {', css)
        screen_part = css.split('@media screen {', 1)[1].split('@media print {', 1)[0]
        for token in (
            'html[data-wb-simplified="true"] .wb-declutter-hide',
            '#homeTodayKpiStrip.home-kpi-strip-6',
            '#scheduleTable thead tr > th:nth-child(5)',
            ':not([colspan])',
            '#yellowLogTable thead tr > th:nth-child(6)',
            '#inventoryTable thead tr > th:nth-child(3)',
        ):
            self.assertIn(token, screen_part)

        # Home keeps Shift Bulletins & Pad Advisory outside wb-declutter-hide
        home_html = self.client.get('/').get_data(as_text=True)
        self.assertIn('wb-declutter-kpi', home_html)
        self.assertIn('id="homeBulletinsStack"', home_html)
        self.assertNotIn('id="homeBulletinsStack" class="d-flex flex-column gap-2 mt-3 wb-declutter-hide"', home_html)

        # Schedule renders break-out Print button + compact high-density print styles
        sched_html = self.client.get(f'/schedule?date={self.today_str}').get_data(as_text=True)
        for token in (
            'id="btnPrintScheduleTop"',
            'onclick="window.print()"',
            'margin: 0.32in 0.35in;',
            'font-size: 7.6pt !important;',
            '.table tbody td .inline-loads-val',
            'font-size: 8.5pt !important;',
        ):
            self.assertIn(token, sched_html)

    def test_09_master_profile_under_review_status(self):
        # 1. Save a profile with status='UNDER REVIEW' through /add_master_profile
        save_resp = self.client.post('/add_master_profile', data={
            'profile_number': 'H1-UR-999',
            'generator': 'Under Review Generator',
            'waste_description': 'Pending Review Soil',
            'win_code': 'CBP',
            'voc_percentage': '5',
            'status': 'UNDER REVIEW',
            'expiration_date': '2027-12-31',
        }, follow_redirects=False)
        self.assertIn(save_resp.status_code, (200, 302))

        # 2. Verify registry filter & KPI rollup return UNDER REVIEW cleanly
        reg_resp = self.client.get('/api/master_profile/registry?status=UNDER%20REVIEW')
        self.assertEqual(reg_resp.status_code, 200)
        reg_data = reg_resp.get_json()
        self.assertGreaterEqual(reg_data['kpis'].get('under_review', 0), 1)
        matching = [p for p in reg_data['profiles'] if p['profile_number'] == 'H1-UR-999']
        self.assertEqual(len(matching), 1)
        self.assertEqual(matching[0]['status'], 'UNDER REVIEW')

        # 3. Verify LAS tag logic flags UNDER REVIEW profiles as LAS (never silently approved)
        from schedule_utils import calculate_las_tags
        tags = calculate_las_tags({
            'profile_number': 'H1-UR-999',
            'routing_code': 'CBP',
            'profile_status': 'UNDER REVIEW',
            'expiration_date': '2027-12-31',
            'voc_level': '5',
        }, reference_date=self.today_str)
        self.assertIn('LAS', tags)

        # 4. Verify approvals template renders UNDER REVIEW in form, filter, and KPI strip
        app_html = self.client.get('/approvals?view=registry').get_data(as_text=True)
        for token in (
            '<option value="UNDER REVIEW">Under Review</option>',
            'id="kpiUnderReviewProfiles"',
            'id="kpiUnderReviewProfilesVal"',
            'wa-tag-blue',
        ):
            self.assertIn(token, app_html)

        # 5. Verify Excel sync protection & Reviews Log 'Under Review' mapping
        from database import _map_wa_override_status, resolve_profile_sync_state
        from profile_services import resolve_effective_profile_state
        self.assertEqual(_map_wa_override_status('Under Review'), 'UNDER REVIEW')
        eff_st, _ = resolve_effective_profile_state(
            {'status': 'ACTIVE', 'is_user_modified': 0},
            {'status': 'Under Review', 'expiration_date': '2027-12-31'},
        )
        self.assertEqual(eff_st, 'UNDER REVIEW')
        sync_res = resolve_profile_sync_state(
            existing_row={
                'profile_number': 'H1-UR-999',
                'status': 'UNDER REVIEW',
                'expiration_date': '2024-01-01',
                'is_user_modified': 1,
                'last_modified_epoch': 1000.0,
                'last_excel_status': 'EXPIRED',
                'last_excel_exp_date': '2024-01-01',
            },
            excel_fields={
                'excel_status_raw': 'EXPIRED',
                'excel_exp_date': '2024-01-01',
                'excel_effective_status': 'EXPIRED',
                'generator': 'Under Review Generator',
                'waste_name': 'Pending Review Soil',
                'win_code': 'CBP',
                'voc_percentage': '5',
                'lab_number': '',
                'haz': '',
                'rcra': '',
                'comments': '',
                'epa_id': '',
                'container_type': 'Bulk Solid',
            },
            excel_mtime=2000.0,
            wa_override=None,
        )
        self.assertEqual(sync_res['status_val'], 'UNDER REVIEW')


if __name__ == '__main__':
    unittest.main()
