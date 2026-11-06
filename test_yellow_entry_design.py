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

        # Standard Navigation Module Links in Drawer
        self.assertIn('href="/schedule?date=', html)
        self.assertIn('href="/reports?date=', html)
        self.assertIn('href="/receiving"', html)
        self.assertIn('href="/stu/hub"', html)
        self.assertIn('href="/lab/inventory"', html)
        self.assertIn('href="/approvals"', html)

        # Active Yellow Entry Group in Drawer
        self.assertIn('border-left: 3px solid #EAB308;', html)
        self.assertIn('Daily Tickets Log', html)
        self.assertIn('Add New Ticket', html)
        self.assertIn('Move / Copy Tickets', html)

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
        self.assertIn('Unit 35 Direct:', html)
        self.assertIn('STU Stabilization:', html)
        self.assertIn('U31 Liquid (Excl.):', html)
        self.assertIn('Workstation Prefix:', html)

    def test_03_refined_add_yellow_entry_form(self):
        """Verifies modernized form styling, clean sections, .btn-crimson, and scale calculations."""
        res = self.client.get(f'/yellow_entry?date={self.TEST_DATE}')
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)

        # Form Container & Action
        self.assertIn('id="yellowEntryForm"', html)
        self.assertIn('action="/submit_yellow_entry"', html)
        self.assertIn('btn-crimson', html)
        self.assertNotIn('border-top: 4px solid #ffc107', html) # Old harsh yellow border gone

        # Fields & Validations
        self.assertIn('id="ticketNumberInput"', html)
        self.assertIn('id="ticketPrefixBadge"', html)
        self.assertIn('id="profile-search"', html)
        self.assertIn('id="generator_name"', html)
        self.assertIn('id="cell_location"', html)
        self.assertIn('id="grid_location"', html)
        self.assertIn('id="gross_weight"', html)
        self.assertIn('id="exit_weight"', html)
        self.assertIn('id="net_weight"', html)
        self.assertIn('id="tonsBadge"', html)
        self.assertIn('name="measured_ph"', html)
        self.assertIn('name="measured_flashpoint"', html)
        self.assertIn('name="measured_voc"', html)
        self.assertIn('name="specific_gravity"', html)
        self.assertIn('name="measured_sulfides"', html)
        self.assertIn('name="measured_cyanide"', html)
        self.assertIn('name="measured_free_liquids"', html)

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

if __name__ == '__main__':
    unittest.main()
