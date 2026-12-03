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
        self.assertIn('linear-gradient(135deg, #970000 0%, #6B0000 100%)', html)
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

if __name__ == '__main__':
    unittest.main()
