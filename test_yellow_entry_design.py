"""
Unit test suite verifying that Yellow Entry Log matches the 68BL Industrial Workbench
design language with universal navigation drawer, pinned docked sidebar, top command bar,
telemetry strip, refined form/table, and updated modals.
"""
import unittest
import os
import sqlite3
from datetime import date

os.environ['TESTING'] = 'True'

from app import app
from database import get_db_connection

class TestYellowEntryDesign(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = app.test_client()
        cls.TEST_DATE = '2026-11-04'
        with get_db_connection() as conn:
            conn.execute('''
                INSERT INTO truck_logs (truck_id, manifest_number, profile_number, cell_location, grid_location, net_weight, gross_weight, date_received, test_status)
                VALUES ('544991', 'MANU31', 'CH530741B-01', '31', '', 45000, 45000, '2026-11-04', 'COMPLETE'),
                       ('544992', 'MANU35', 'CH2546079', '35-7', '54-M-13', 52000, 52000, '2026-11-04', 'COMPLETE')
            ''')
            conn.commit()

    @classmethod
    def tearDownClass(cls):
        with get_db_connection() as conn:
            conn.execute("DELETE FROM truck_logs WHERE truck_id IN ('544991', '544992')")
            conn.commit()

    def test_01_workbench_shell_and_drawers(self):
        """Verifies that the page renders the universal 68BL Workbench layout shell, offcanvas drawer, and docked sidebar."""
        res = self.client.get(f'/yellow_entry?date={self.TEST_DATE}')
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)

        # Layout Shell
        self.assertIn('schedule-app-container', html)
        self.assertIn('schedule-main', html)

        # Offcanvas Navigation Drawer
        self.assertIn('id="yellowNavOffcanvas"', html)
        self.assertIn('linear-gradient(135deg, var(--wb-accent, #970000) 0%, var(--wb-accent-dark, #6B0000) 100%)', html)
        self.assertIn('CLEAN HARBORS', html)
        self.assertIn('68BL Buttonwillow Ops', html)
        self.assertIn('toggleSidebarPin(true)', html)

        # Standard Navigation Module Links in Drawer (Unified Option A Sidebar)
        self.assertIn('href="/schedule?date=', html)
        self.assertIn('href="/reports?date=', html)
        self.assertIn('href="/stu/hub?view=inventory"', html)
        self.assertIn('href="/approvals"', html)

        # Active Yellow Entry Link in Drawer (no shape-shifting action shortcuts)
        self.assertIn('href="/yellow_entry?date=', html)
        self.assertIn('class="side-subtab-link active"', html)
        self.assertNotIn('Daily Tickets Log', html)

        # Pinned Docked Sidebar
        self.assertIn('id="yellowDockedSidebar"', html)
        self.assertIn('schedule-sidebar-docked', html)
        self.assertIn('toggleSidebarPin(false)', html)

        # JavaScript Drawer Persistence
        self.assertIn("localStorage.getItem('schedule_sidebar_pinned')", html)
        self.assertIn('function toggleSidebarPin(', html)
        self.assertIn('function closeNavDrawer(', html)

    def test_02_top_command_bar_and_telemetry_strip(self):
        """Verifies the top command bar, integrated date navigator, action triggers, and telemetry KPI strip."""
        res = self.client.get(f'/yellow_entry?date={self.TEST_DATE}')
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)

        # Top Command Bar
        self.assertIn('id="topWorkbenchHeader"', html)
        self.assertIn('id="topCommandBar"', html)
        self.assertIn('id="btnMenuToggle"', html)
        self.assertIn('Yellow Entry Log', html)

        # Integrated Date Navigator
        self.assertIn('id="navDateInput"', html)
        self.assertIn('Previous Day', html)
        self.assertIn('Next Day', html)
        self.assertIn('Today', html)

        # Primary Action Buttons
        self.assertIn('copyPreviousTicketInfo()', html)
        self.assertIn('openTransferYellowModal()', html)
        self.assertIn('openEodEmailModal(', html)
        self.assertIn('href="/export?date=', html)

        # Telemetry KPI Strip
        self.assertIn('id="kpiTotalTons"', html)
        self.assertIn('Total Inbound (U35 + U31 + STU + Drums):', html)
        self.assertIn('Unit 35 Direct:', html)
        self.assertIn('STU Stabilization:', html)
        self.assertIn('U31 Liquid:', html)
        self.assertIn('Workstation Prefix:', html)

    def test_03_refined_add_yellow_entry_form(self):
        """Verifies modernized form styling, basic entry fields matching live server, .btn-crimson, and scale calculations."""
        res = self.client.get(f'/yellow_entry?date={self.TEST_DATE}')
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)

        # Form Container & Action
        self.assertIn('id="yellowEntryForm"', html)
        self.assertIn('action="/submit_yellow_entry"', html)
        self.assertIn('btn-crimson', html)
        self.assertNotIn('border-top: 4px solid #ffc107', html) # Old harsh yellow border gone

        # Basic Entry Fields & Validations matching live server
        self.assertIn('name="ticket_number"', html)
        self.assertIn('id="ticketNumberInput"', html)
        self.assertIn('id="ticketPrefixBadge"', html)
        self.assertIn('name="manifest_number"', html)
        self.assertIn('name="weight"', html)
        self.assertIn('name="weight_unit"', html)
        self.assertIn('id="tonsBadge"', html)
        self.assertIn('name="profile_number"', html)
        self.assertIn('id="profile-search"', html)
        self.assertIn('name="specific_gravity"', html)
        self.assertIn('name="cell_location"', html)
        self.assertIn('name="grid_location"', html)
        self.assertIn('name="voc_percentage"', html)

    def test_04_industrial_log_table_and_filtering(self):
        """Verifies dark slate industrial table headers, search and unit filters, Shift+Click selection, and summary footer."""
        res = self.client.get(f'/yellow_entry?date={self.TEST_DATE}')
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)

        # Table Structure
        self.assertIn('id="yellowLogTable"', html)
        self.assertIn('schedule-table', html)
        self.assertIn('th class="text-nowrap sortable"', html)
        self.assertNotIn('<th class="text-center text-nowrap">pH</th>', html)
        self.assertNotIn('<th class="text-center text-nowrap">Flash</th>', html)

        # Toolbar Filter Controls
        self.assertIn('id="yellowTableSearch"', html)
        self.assertIn('filterYellowTableLive()', html)
        self.assertIn('setYellowUnitFilter(', html)
        self.assertIn('data-unit="U35"', html)
        self.assertIn('data-unit="STU"', html)
        self.assertIn('data-unit="U31"', html)
        self.assertIn('data-bucket="U31"', html)
        self.assertIn('data-bucket="U35"', html)

        # Selection & Shift-Click
        self.assertIn('id="checkAllTickets"', html)
        self.assertIn('handleTicketRowSelect(', html)
        self.assertIn('ticket-select-cb', html)
        self.assertIn('id="btnBulkMoveAction"', html)

        # Summary Footer
        self.assertIn('id="footSummaryLabel"', html)
        self.assertIn('id="footTotalLbs"', html)
        self.assertIn('id="footTotalTons"', html)
        self.assertIn('id="footAvgVoc"', html)

    def test_05_modal_headers_and_integrity(self):
        """Verifies that edit, transfer, and EOD modals are present with modernized dark slate headers."""
        res = self.client.get(f'/yellow_entry?date={self.TEST_DATE}')
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)

        # Edit Ticket Modal
        self.assertIn('id="editYellowModal"', html)
        self.assertIn('id="editYellowForm"', html)
        self.assertIn('linear-gradient(135deg, #15181E 0%, #232834 100%)', html)
        self.assertNotIn('modal-header bg-dark text-warning', html)

        # Transfer / Move Tickets Modal
        self.assertIn('id="transferYellowModal"', html)
        self.assertIn('id="transferTargetDate"', html)
        self.assertIn('id="btnSubmitTransfer"', html)
        self.assertIn('executeTransferYellowTickets()', html)

        # EOD Summary Modal
        self.assertIn('id="eodEmailModal"', html)
        self.assertIn('id="btnSendEodEmail"', html)
        self.assertIn('loadEodEmailPreview(', html)

    def test_06_unit35_voc_only_kpi_and_math(self):
        """Verifies Unit 35 VOC Only KPI & footer exclude U31, STU, Drum, and VOID tickets and match EOD math."""
        vocab_date = '2026-11-05'
        try:
            with get_db_connection() as conn:
                conn.execute("DELETE FROM truck_logs WHERE date_received = ?", (vocab_date,))
                conn.execute('''
                    INSERT INTO truck_logs (truck_id, manifest_number, profile_number, cell_location, grid_location, net_weight, gross_weight, measured_voc, date_received, test_status)
                    VALUES
                        ('545901', 'MAN-U35-A', 'CH2546079', '35-7', '54-M-13', 40000, 40000, 200.0, ?, 'COMPLETED'),
                        ('545902', 'MAN-U35-B', 'CH2546079', '35-7', '54-M-13', 40000, 40000, 0.0,   ?, 'COMPLETED'),
                        ('545903', 'MAN-U31',   'CH530741B-01', '31', '',       60000, 60000, 900.0, ?, 'COMPLETED'),
                        ('545904', 'MAN-STU',   'CH-STU-TEST', 'STU', 'BAY 1',  30000, 30000, 450.0, ?, 'COMPLETED'),
                        ('545905', 'MAN-VOID',  'CH2546079', '35-7', '54-M-13', 50000, 50000, 1500.0, ?, 'VOID')
                ''', (vocab_date, vocab_date, vocab_date, vocab_date, vocab_date))
                conn.commit()

            res = self.client.get(f'/yellow_entry?date={vocab_date}')
            self.assertEqual(res.status_code, 200)
            html = res.get_data(as_text=True)

            # Unit 35 only: (200*20 + 0*20) / (20 + 20) = 100.00 ppm across 40.00 t
            self.assertIn('id="kpiU35VocBadge"', html)
            self.assertIn('id="kpiU35VocPpm"', html)
            self.assertIn('100.00 ppm', html)
            self.assertIn('(40.00 t)', html)
            self.assertIn('id="footU35Voc"', html)
            # Print closeout header also includes Unit 35 VOC
            self.assertIn('Unit 35 VOC: <strong>100.00 ppm</strong> (40.00 t)', html)
        finally:
            with get_db_connection() as conn:
                conn.execute("DELETE FROM truck_logs WHERE date_received = ?", (vocab_date,))
                conn.commit()

    def test_07_submit_redirect_stays_on_yellow_entry_when_chemist_hidden(self):
        """Submitting a ticket must stay on /yellow_entry (never bounce to /) even when Lab Entry (/chemist) is hidden."""
        import admin_services
        from unittest.mock import patch

        test_date = '2026-11-06'
        prof_code = 'YE-REDIR-PROF'
        with get_db_connection() as conn:
            conn.execute("DELETE FROM truck_logs WHERE date_received = ?", (test_date,))
            conn.execute(
                "INSERT OR REPLACE INTO profiles (profile_number, generator, status, win_code, voc_percentage) "
                "VALUES (?, 'Redir Gen', 'ACTIVE', 'CBP', 25.0)",
                (prof_code,)
            )
            conn.commit()

        # Simulate live production navigation config where Lab Entry ('chemist') is disabled while 'yellow_entry' is enabled
        base_cfg = admin_services._clone_default_navigation_config()
        for m in base_cfg['modules']:
            if m['key'] == 'chemist':
                m['enabled'] = False
            elif m['key'] == 'yellow_entry':
                m['enabled'] = True

        self.assertEqual(admin_services.resolve_module_key_for_path('/yellow_entry'), 'yellow_entry')
        self.assertEqual(admin_services.resolve_module_key_for_path('/chemist/yellow_entry'), 'yellow_entry')

        try:
            with patch('admin_services.get_navigation_config', return_value=base_cfg):
                res = self.client.post(
                    '/submit_yellow_entry',
                    data={
                        'date_received': test_date,
                        'ticket_number': '549901',
                        'manifest_number': 'MAN-REDIR-1',
                        'weight': '40000',
                        'weight_unit': 'LBS',
                        'profile_number': prof_code,
                        'cell_location': '35',
                        'grid_location': 'A-1',
                        'sort_mode': 'entry',
                    },
                    follow_redirects=False,
                )
                self.assertEqual(res.status_code, 302)
                loc = res.headers['Location']
                self.assertIn('/yellow_entry?', loc)
                self.assertNotIn('/chemist/yellow_entry', loc)

                # Following the redirect as an unauthenticated user must land on Yellow Entry (200), NOT '/'
                follow_res = self.client.get(loc, follow_redirects=False)
                self.assertEqual(follow_res.status_code, 200)
                self.assertIn('Yellow Entry Log', follow_res.get_data(as_text=True))
                self.assertIn('549901', follow_res.get_data(as_text=True))
        finally:
            with get_db_connection() as conn:
                conn.execute("DELETE FROM truck_logs WHERE date_received = ?", (test_date,))
                conn.execute("DELETE FROM profiles WHERE profile_number = ?", (prof_code,))
                conn.commit()

    def test_08_voc_imported_from_db_and_wvi_while_preserving_tbd_and_override(self):
        """Blank VOC on Yellow Entry pulls DB/WVI numeric VOC into measured_voc, keeps TBD as NULL, and honors overrides."""
        test_date = '2026-11-07'
        profs = ('YE-VOC-POS', 'YE-VOC-ZERO', 'YE-VOC-WVI', 'YE-VOC-TBD')
        try:
            with get_db_connection() as conn:
                conn.execute("DELETE FROM truck_logs WHERE date_received = ?", (test_date,))
                conn.execute("INSERT OR REPLACE INTO profiles (profile_number, generator, status, win_code, voc_percentage) VALUES ('YE-VOC-POS', 'Gen Pos', 'ACTIVE', 'CBP', 330.0)")
                conn.execute("INSERT OR REPLACE INTO profiles (profile_number, generator, status, win_code, voc_percentage) VALUES ('YE-VOC-ZERO', 'Gen Zero', 'ACTIVE', 'CBP', 0.0)")
                conn.execute("INSERT OR REPLACE INTO profiles (profile_number, generator, status, win_code, voc_percentage) VALUES ('YE-VOC-WVI', 'Gen WVI', 'ACTIVE', 'CBP', NULL)")
                conn.execute("INSERT OR REPLACE INTO profile_wvi (profile, voc_ppm, is_synced) VALUES ('YE-VOC-WVI', 215.0, 1)")
                conn.execute("INSERT OR REPLACE INTO profiles (profile_number, generator, status, win_code, voc_percentage) VALUES ('YE-VOC-TBD', 'Gen TBD', 'ACTIVE', 'CBP', 'TBD')")
                conn.commit()

            # Check /api/get_profile_details VOC fields
            d_pos = self.client.get('/api/get_profile_details/YE-VOC-POS').get_json()
            self.assertEqual(d_pos['voc_db_value'], 330.0)
            self.assertFalse(d_pos['voc_is_tbd'])

            d_wvi = self.client.get('/api/get_profile_details/YE-VOC-WVI').get_json()
            self.assertEqual(d_wvi['voc_db_value'], 215.0)
            self.assertFalse(d_wvi['voc_is_tbd'])

            d_tbd = self.client.get('/api/get_profile_details/YE-VOC-TBD').get_json()
            self.assertIsNone(d_tbd['voc_db_value'])
            self.assertTrue(d_tbd['voc_is_tbd'])

            # Submit tickets with blank voc_percentage + one custom override
            cases = [
                ('549911', 'MAN-V1', 'YE-VOC-POS', '', 330.0),
                ('549912', 'MAN-V2', 'YE-VOC-ZERO', '', 0.0),
                ('549913', 'MAN-V3', 'YE-VOC-WVI', '', 215.0),
                ('549914', 'MAN-V4', 'YE-VOC-TBD', '', None),
                ('549915', 'MAN-V5', 'YE-VOC-POS', '412.5', 412.5),
            ]
            for tid, man, prof, voc_in, expected in cases:
                r = self.client.post('/submit_yellow_entry', data={
                    'date_received': test_date,
                    'ticket_number': tid,
                    'manifest_number': man,
                    'weight': '40000',
                    'weight_unit': 'LBS',
                    'profile_number': prof,
                    'voc_percentage': voc_in,
                    'cell_location': '35',
                    'grid_location': 'B-1',
                }, follow_redirects=False)
                self.assertEqual(r.status_code, 302)

            with get_db_connection() as conn:
                for tid, _, _, _, expected in cases:
                    row = conn.execute("SELECT measured_voc FROM truck_logs WHERE truck_id = ? AND date_received = ?", (tid, test_date)).fetchone()
                    self.assertIsNotNone(row)
                    self.assertEqual(row['measured_voc'], expected, f"Mismatch for ticket {tid}")
        finally:
            with get_db_connection() as conn:
                conn.execute("DELETE FROM truck_logs WHERE date_received = ?", (test_date,))
                conn.execute("DELETE FROM profiles WHERE profile_number IN ('YE-VOC-POS', 'YE-VOC-ZERO', 'YE-VOC-WVI', 'YE-VOC-TBD')")
                conn.execute("DELETE FROM profile_wvi WHERE profile = 'YE-VOC-WVI'")
                conn.commit()

    def test_09_row_level_copy_and_straight_delete_with_undo(self):
        """Every row renders individual Copy & Delete buttons, and standard operators can delete straight into Undo bin."""
        test_date = '2026-11-08'
        try:
            with get_db_connection() as conn:
                conn.execute("DELETE FROM truck_logs WHERE date_received = ?", (test_date,))
                cur = conn.execute(
                    "INSERT INTO truck_logs (truck_id, manifest_number, profile_number, load_number, cell_location, grid_location, net_weight, gross_weight, measured_voc, date_received, test_status) "
                    "VALUES ('549921', 'MAN-DEL-1', 'CH2546079', '549921', '35', 'A-9', 20.0, 40000, 120.0, ?, 'COMPLETED')",
                    (test_date,)
                )
                log_id = cur.lastrowid
                conn.commit()

            # Logged out (standard floor user) sees Copy + Delete buttons directly on the row
            self.client.post('/admin/logout')
            page = self.client.get(f'/yellow_entry?date={test_date}')
            self.assertEqual(page.status_code, 200)
            html = page.get_data(as_text=True)
            self.assertIn('onclick="copyTicketData(', html)
            self.assertIn(f'action="/delete_yellow_entry/{log_id}"', html)
            self.assertIn('confirmHardDeleteFromEditModal()', html)

            # Standard floor user can delete directly -> redirects to /yellow_entry with undo_token
            del_res = self.client.post(
                f'/delete_yellow_entry/{log_id}',
                data={'date_received': test_date, 'sort_mode': 'entry'},
                follow_redirects=False,
            )
            self.assertEqual(del_res.status_code, 302)
            self.assertIn('/yellow_entry?', del_res.headers['Location'])
            self.assertIn('undo_token=', del_res.headers['Location'])
            undo_token = del_res.headers['Location'].split('undo_token=')[1].split('&')[0]

            with get_db_connection() as conn:
                self.assertIsNone(conn.execute("SELECT id FROM truck_logs WHERE id = ?", (log_id,)).fetchone())

            # Undo restores deleted ticket cleanly
            rest = self.client.post('/api/yellow_entry/restore_deleted', json={'batch_token': undo_token})
            self.assertEqual(rest.status_code, 200)
            with get_db_connection() as conn:
                row = conn.execute("SELECT truck_id FROM truck_logs WHERE id = ?", (log_id,)).fetchone()
                self.assertIsNotNone(row)
                self.assertEqual(row['truck_id'], '549921')
        finally:
            with get_db_connection() as conn:
                conn.execute("DELETE FROM truck_logs WHERE date_received = ?", (test_date,))
                conn.commit()

    def test_10_fast_indexed_profile_search_and_no_sync_stall(self):
        """Profile search uses prefix-first ranking with metadata and existing profiles skip blocking Excel sync."""
        from unittest.mock import patch

        profs = ('ZZFAST-01', 'ZZFAST-02', 'MID-ZZFAST-03')
        try:
            with get_db_connection() as conn:
                for p in profs:
                    conn.execute(
                        "INSERT OR REPLACE INTO profiles (profile_number, generator, status, win_code, voc_percentage) "
                        "VALUES (?, 'Speed Gen', 'ACTIVE', 'CBP', 77.0)",
                        (p,)
                    )
                conn.commit()

            res = self.client.get('/api/search_profiles?q=ZZFAST')
            self.assertEqual(res.status_code, 200)
            items = res.get_json()
            vals = [it['value'] for it in items]
            # Prefix matches come before mid-string match
            self.assertIn('ZZFAST-01', vals)
            self.assertIn('ZZFAST-02', vals)
            self.assertIn('MID-ZZFAST-03', vals)
            self.assertLess(vals.index('ZZFAST-01'), vals.index('MID-ZZFAST-03'))
            first = next(it for it in items if it['value'] == 'ZZFAST-01')
            self.assertEqual(first['win_code'], 'CBP')
            self.assertEqual(first['voc_percentage'], 77.0)

            # /api/get_profile_details for an existing DB profile must NOT invoke ensure_profile_exists synchronously
            with patch('database.ensure_profile_exists', side_effect=AssertionError('Should not block on Excel sync')):
                det = self.client.get('/api/get_profile_details/ZZFAST-01')
                self.assertEqual(det.status_code, 200)
                self.assertEqual(det.get_json()['voc_db_value'], 77.0)
        finally:
            with get_db_connection() as conn:
                conn.execute("DELETE FROM profiles WHERE profile_number IN ('ZZFAST-01', 'ZZFAST-02', 'MID-ZZFAST-03')")
                conn.commit()

    def test_11_voc_inputs_accept_multi_decimal_values(self):
        """Yellow Entry add/edit VOC inputs allow multi-decimal ppm values like 0.133 via step='any' and persist cleanly."""
        import re
        from database import get_db_connection

        html = self.client.get('/yellow_entry').get_data(as_text=True)
        add_tag = re.search(r'<input[^>]*id="voc_percentage"[^>]*>', html)
        edit_tag = re.search(r'<input[^>]*id="edit_voc_percentage"[^>]*>', html)
        self.assertIsNotNone(add_tag)
        self.assertIsNotNone(edit_tag)
        self.assertIn('step="any"', add_tag.group(0))
        self.assertIn('step="any"', edit_tag.group(0))

        prof = 'ZZDEC-VOC-01'
        test_date = '2026-12-22'
        try:
            with get_db_connection() as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO profiles (profile_number, generator, status, win_code, voc_percentage) "
                    "VALUES (?, 'Decimal Liquid Gen', 'ACTIVE', 'CNOS', 0.133)",
                    (prof,)
                )
                conn.commit()

            res_add = self.client.post('/submit_yellow_entry', data={
                'date_received': test_date,
                'ticket_number': 'T-DEC-133',
                'manifest_number': 'M-DEC-133',
                'profile_number': prof,
                'weight': '42000',
                'weight_unit': 'LBS',
                'cell_location': '31',
                'voc_percentage': '0.133',
            })
            self.assertIn(res_add.status_code, (200, 302))

            with get_db_connection() as conn:
                row = conn.execute(
                    "SELECT id, measured_voc FROM truck_logs WHERE truck_id = 'T-DEC-133' AND date_received = ?",
                    (test_date,)
                ).fetchone()
            self.assertIsNotNone(row)
            self.assertAlmostEqual(float(row['measured_voc']), 0.133, places=4)

            res_edit = self.client.post(f"/edit_yellow_entry/{row['id']}", data={
                'date_received': test_date,
                'ticket_number': 'T-DEC-133',
                'manifest_number': 'M-DEC-133',
                'profile_number': prof,
                'weight': '42000',
                'weight_unit': 'LBS',
                'cell_location': '31',
                'voc_percentage': '0.245',
            })
            self.assertIn(res_edit.status_code, (200, 302))

            with get_db_connection() as conn:
                row2 = conn.execute("SELECT measured_voc FROM truck_logs WHERE id = ?", (row['id'],)).fetchone()
            self.assertAlmostEqual(float(row2['measured_voc']), 0.245, places=4)
        finally:
            with get_db_connection() as conn:
                conn.execute("DELETE FROM truck_logs WHERE truck_id = 'T-DEC-133' AND date_received = ?", (test_date,))
                conn.execute("DELETE FROM profiles WHERE profile_number = ?", (prof,))
                conn.commit()

    def test_12_unit_31_locks_grid_in_ui_and_clears_grid_on_backend(self):
        """Unit 31 ('31', 'U31', 'UNIT 31') greys out/locks Grid in Yellow Entry UI and forces '-' on submit/edit."""
        from database import get_db_connection

        html = self.client.get('/yellow_entry').get_data(as_text=True)
        self.assertIn('function isNoGridUnit(', html)
        self.assertIn("val === '31' || val === 'U31' || val === 'UNIT31'", html)

        prof = 'ZZU31-NOGRID'
        test_date = '2026-12-23'
        try:
            with get_db_connection() as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO profiles (profile_number, generator, status, win_code, voc_percentage) "
                    "VALUES (?, 'Liquid Gen', 'ACTIVE', 'CNOS', 0.133)",
                    (prof,)
                )
                conn.commit()

            res_add = self.client.post('/submit_yellow_entry', data={
                'date_received': test_date,
                'ticket_number': 'T-U31-GRID',
                'manifest_number': 'M-U31-GRID',
                'profile_number': prof,
                'weight': '40000',
                'weight_unit': 'LBS',
                'cell_location': '31',
                'grid_location': 'A-4',
                'voc_percentage': '0.133',
            })
            self.assertIn(res_add.status_code, (200, 302))

            with get_db_connection() as conn:
                row = conn.execute(
                    "SELECT id, cell_location, grid_location FROM truck_logs WHERE truck_id = 'T-U31-GRID' AND date_received = ?",
                    (test_date,)
                ).fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row['grid_location'], '-')

            res_edit = self.client.post(f"/edit_yellow_entry/{row['id']}", data={
                'date_received': test_date,
                'ticket_number': 'T-U31-GRID',
                'manifest_number': 'M-U31-GRID',
                'profile_number': prof,
                'weight': '40000',
                'weight_unit': 'LBS',
                'cell_location': 'UNIT 31',
                'grid_location': 'B-9',
                'voc_percentage': '0.133',
            })
            self.assertIn(res_edit.status_code, (200, 302))

            with get_db_connection() as conn:
                row2 = conn.execute("SELECT grid_location FROM truck_logs WHERE id = ?", (row['id'],)).fetchone()
            self.assertEqual(row2['grid_location'], '-')
        finally:
            with get_db_connection() as conn:
                conn.execute("DELETE FROM truck_logs WHERE truck_id = 'T-U31-GRID' AND date_received = ?", (test_date,))
                conn.execute("DELETE FROM profiles WHERE profile_number = ?", (prof,))
                conn.commit()

if __name__ == '__main__':
    unittest.main()
