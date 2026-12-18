import os
import sys
import unittest
import sqlite3

# Point tests to isolated test database
TEST_DB_PATH = 'unit_test.db'
import shared_state
shared_state.DB_PATH = TEST_DB_PATH

from app import app

class TestWasteAcceptanceDesignConsistency(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app.config['TESTING'] = True
        cls.client = app.test_client()

    def test_01_approvals_portal_render(self):
        """Verify Waste Acceptance portal (/approvals) renders with 68BL Industrial Workbench shell & components."""
        response = self.client.get('/approvals')
        self.assertEqual(response.status_code, 200)
        html = response.data.decode('utf-8')

        # 1. Shell & Navigation
        self.assertIn('schedule-app-container', html)
        self.assertIn('approvalsNavOffcanvas', html)
        self.assertIn('approvalsDockedSidebar', html)
        self.assertIn('schedule_sidebar_pinned', html)
        self.assertIn('toggleSidebarPin', html)
        self.assertIn('closeNavDrawer', html)

        # 2. Master Header Strip & Command Bar
        self.assertIn('topWorkbenchHeader', html)
        self.assertIn('btnMenuToggle', html)
        self.assertIn('ajaxSearchInput', html)
        self.assertIn('searchResults', html)
        self.assertIn('tabBtnReviewsLog', html)
        self.assertIn('tabBtnMasterRegistry', html)
        self.assertIn('btnBackLog', html)
        self.assertIn('dropdownApprovalsTools', html)
        self.assertIn('profileModeIndicator', html)
        self.assertIn('navActiveProfileChip', html)

        # 3. Telemetry KPI Strip
        self.assertIn('kpiTotalProfiles', html)
        self.assertIn('kpiActiveProfiles', html)
        self.assertIn('kpiPendingProfiles', html)
        self.assertIn('kpiExpiredProfiles', html)
        self.assertIn('kpiHubManagedProfiles', html)
        self.assertIn('logLastUpdated', html)

        # 4. Reviews Log Panel
        self.assertIn('reviewsLogPanel', html)
        self.assertIn('reviewLogBody', html)
        self.assertIn('logModeActive', html)
        self.assertIn('logModeArchived', html)
        self.assertIn('logRefreshSelect', html)
        self.assertIn('addLogInput', html)
        self.assertIn('logFilterSearch', html)
        self.assertIn('logFilterStatus', html)
        self.assertIn('logClearFiltersBtn', html)
        self.assertIn('resetLogFilters()', html)
        self.assertIn('wa-status-select', html)
        self.assertIn('wa-status-pending-las', html)
        self.assertIn('wa-status-pending-lab', html)
        self.assertIn('getReviewLogStatusClass', html)

        # 5. Master Registry Panel
        self.assertIn('masterRegistryPanel', html)
        self.assertIn('masterRegistryTableBody', html)
        self.assertIn('registryFilterSearch', html)
        self.assertIn('registryFilterStatus', html)
        self.assertIn('registryFilterWin', html)
        self.assertIn('registryFilterContainer', html)
        self.assertIn('registryFilterSource', html)
        self.assertIn('registryMatchCountText', html)
        self.assertIn('registryPaginationInfo', html)
        self.assertIn('registryPageSizeSelect', html)
        self.assertIn('registryPrevBtn', html)
        self.assertIn('registryNextBtn', html)
        self.assertIn('registryPageNumberText', html)

    def test_02_approvals_profiles_workspace(self):
        """Verify Master Profiles Workspace (/approvals/profiles) renders with all form & dashboard elements."""
        response = self.client.get('/approvals/profiles')
        self.assertEqual(response.status_code, 200)
        html = response.data.decode('utf-8')

        # Main Workspace container
        self.assertIn('mainWorkspace', html)
        self.assertIn('sticky-form-col', html)

        # Left: Profile Entry Form & PDF Extractor
        self.assertIn('wa-card-header', html)
        self.assertIn('formModeBadge', html)
        self.assertIn('profileEntryForm', html)
        self.assertIn('profileAuditExportBtn', html)
        self.assertIn('pdfUpload', html)
        self.assertIn('extractBtn', html)
        self.assertIn('loadingSpinner', html)
        self.assertIn('form-profile', html)
        self.assertIn('form-lab', html)
        self.assertIn('form-expiration', html)
        self.assertIn('form-generator', html)
        self.assertIn('form-epa-id', html)
        self.assertIn('form-description', html)
        self.assertIn('form-shipping-container', html)
        self.assertIn('form-state', html)
        self.assertIn('form-ph', html)
        self.assertIn('form-fp', html)
        self.assertIn('form-color', html)
        self.assertIn('form-cyanide', html)
        self.assertIn('form-sulfide', html)
        self.assertIn('form-free-liquids', html)
        self.assertIn('form-ldr', html)
        self.assertIn('form-win', html)
        self.assertIn('form-voc', html)
        self.assertIn('form-status', html)
        self.assertIn('formSubmitBtn', html)

        # Right: Dashboard & Spec panels
        self.assertIn('noSelectionCard', html)
        self.assertIn('profileDashboard', html)
        self.assertIn('dashProfileNum', html)
        self.assertIn('dashContainerTypeBadge', html)
        self.assertIn('dashGenerator', html)
        self.assertIn('dashEpaIdBadge', html)
        self.assertIn('dashStatus', html)
        self.assertIn('dashExp', html)
        self.assertIn('dashWin', html)
        self.assertIn('dashLab', html)
        self.assertIn('btnSyncProfile', html)
        self.assertIn('btnExportWvi', html)

        # Specs
        self.assertIn('dashState', html)
        self.assertIn('dashPh', html)
        self.assertIn('dashColor', html)
        self.assertIn('dashFp', html)
        self.assertIn('dashVoc', html)
        self.assertIn('dashCyanide', html)
        self.assertIn('dashSulfide', html)
        self.assertIn('dashFreeLiquids', html)
        self.assertIn('dashLdr', html)
        self.assertIn('dashDot', html)
        self.assertIn('dashVerProc', html)
        self.assertIn('dashSampleProc', html)
        self.assertIn('dashUnloading', html)

        # Cabinet & Shipment History
        self.assertIn('fileUploader', html)
        self.assertIn('btnUpload', html)
        self.assertIn('attachmentList', html)
        self.assertIn('historyTableBody', html)

        # Drum Audit & VOC Log (Analyzer + GC) & Sulfide Suite
        self.assertIn('drumAuditCard', html)
        self.assertIn('drumHistoryTableBody', html)
        self.assertIn('vocAnalyzerCard', html)
        self.assertIn('<span>VOC Log</span>', html)
        self.assertIn('vocLogCollapse', html)
        self.assertIn('vocCp1Number', html)
        self.assertIn('vocAnalyzerValue', html)
        self.assertIn('vocGcValue', html)
        self.assertIn('vocAnalyzerNotes', html)
        self.assertIn('GC VOC (ppm)', html)
        self.assertIn('sulfideSuiteCard', html)
        self.assertIn('calcTot90CI', html)
        self.assertIn('calcReact90CI', html)
        self.assertIn('sulfideSampleDate', html)
        self.assertIn('sulfideSampleTot', html)
        self.assertIn('sulfideSampleReact', html)
        self.assertIn('btnSaveSulfideSample', html)

        # Tested By ("Lab Chemist") column removed from both VOC Log and Sulfide Acceptance Suite
        self.assertNotIn('<th>Tested By</th>', html)

        # Review Notes Modal
        self.assertIn('reviewNotesModal', html)
        self.assertIn('modalLogId', html)
        self.assertIn('modalLogNotes', html)

        # Sulfide Acceptance Suite gating: shown for every option except 'No'
        self.assertIn('requiresSulfideAcceptanceLog', html)
        self.assertIn("norm !== 'NO'", html)
        self.assertIn('clearSulfideHistoryDisplay', html)

        # Drum WVI New Profile 1-click promotion into #profileEntryForm + status normalization
        self.assertIn('id="labelPromotionBanner"', html)
        self.assertIn('Promote &rarr; Profile', html)
        self.assertIn('NEW FROM LABEL', html)
        self.assertIn('normalizedFormStatus', html)

    def test_03_waste_acceptance_checklist_render(self):
        """Verify WIN Entry Checklist (/waste_acceptance/checklist/<job_id>) renders Flush Ledger UI cleanly."""
        response = self.client.get('/waste_acceptance/checklist/05-07-2026_1304')
        self.assertEqual(response.status_code, 200)
        html = response.data.decode('utf-8')

        self.assertIn('topWorkbenchHeader', html)
        self.assertIn('WIN ENTRY CHECKLIST', html)
        self.assertIn('win-ledger-table', html)
        self.assertIn('/stu/receiving_reports/05-07-2026_1304', html)
        self.assertIn('/stu/bench_sheet/05-07-2026_1304', html)
        self.assertIn('total-samples-badge', html)
        self.assertIn('win-progress-bar', html)
        self.assertIn('coded-count-text', html)
        self.assertIn('finalize-btn', html)
        self.assertIn('finalize-form', html)
        self.assertIn('mono-num', html)
        self.assertIn('toggleCoded', html)
        self.assertIn('updateProgress', html)
        # Flush Ledger polish: legacy emojis removed
        for emoji in ('🚀', '📈', '🏷️', '💮', '📋'):
            self.assertNotIn(emoji, html)

if __name__ == '__main__':
    unittest.main()
