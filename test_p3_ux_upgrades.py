import os
import json
import sqlite3
import tempfile
import unittest
from datetime import date

TEST_DB_PATH = os.path.join(tempfile.gettempdir(), 'test_p3_ux_upgrades.db')
os.environ['DB_PATH'] = TEST_DB_PATH
os.environ['BACKUP_ADMIN_PASSWORD'] = 'CleanHarbors2026!'

import shared_state
shared_state.DB_PATH = TEST_DB_PATH

from app import app, upgrade_db


class TestP3UxUpgrades(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app.config['TESTING'] = True
        app.config['SECRET_KEY'] = 'test-p3-secret'
        cls.client = app.test_client()

    def setUp(self):
        shared_state.DB_PATH = TEST_DB_PATH
        for ext in ('', '-wal', '-shm'):
            p = TEST_DB_PATH + ext
            if os.path.exists(p):
                try:
                    os.remove(p)
                except OSError:
                    pass
        upgrade_db()
        self.today = date.today().isoformat()

    def tearDown(self):
        for ext in ('', '-wal', '-shm'):
            p = TEST_DB_PATH + ext
            if os.path.exists(p):
                try:
                    os.remove(p)
                except OSError:
                    pass

    def _conn(self):
        c = sqlite3.connect(TEST_DB_PATH)
        c.row_factory = sqlite3.Row
        return c

    def test_01_receiving_schedule_picker_and_live_net_summary(self):
        conn = self._conn()
        conn.execute(
            "INSERT INTO profiles (profile_number, generator, win_code, status) VALUES (?, ?, ?, ?)",
            ('CH9001', 'ACME REFINERY', 'CBP', 'Approved')
        )
        conn.execute(
            "INSERT INTO daily_schedule (schedule_date, profile_number, load_count, special_notes) VALUES (?, ?, ?, ?)",
            (self.today, 'CH9001', 4, 'Roll-off Bin loads')
        )
        conn.execute(
            "INSERT INTO truck_logs (date_received, load_number, manifest_number, profile_number, gross_weight, test_assigned, test_status) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (self.today, '101', 'MAN001', 'CH9001', 62000, 'FINGERPRINT', 'WEIGHED IN')
        )
        conn.commit()
        conn.close()

        api_res = self.client.get(f'/api/receiving/today_schedule?date={self.today}')
        self.assertEqual(api_res.status_code, 200)
        payload = api_res.get_json()
        self.assertEqual(len(payload['items']), 1)
        item = payload['items'][0]
        self.assertEqual(item['profile_number'], 'CH9001')
        self.assertEqual(item['scheduled_loads'], 4)
        self.assertEqual(item['arrived_loads'], 1)
        self.assertEqual(item['remaining_loads'], 3)
        self.assertTrue(item['is_bin'])

        page = self.client.get('/receiving')
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertIn("Pull from Today's Schedule", html)
        self.assertIn('3/4 left', html)
        self.assertIn('live-net-summary', html)
        self.assertIn('inputmode="decimal"', html)
        self.assertIn('attachUnsavedChangesGuard', html)

    def test_02_yellow_entry_prefix_popover_post_las_and_print(self):
        res = self.client.get(f'/yellow_entry?date={self.today}')
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        self.assertIn('id="prefixEditorPopover"', html)
        self.assertNotIn("prompt('Set 3-digit prefix", html)
        self.assertIn('Repeat Profile/Grid', html)
        self.assertIn('sendLasDigestFromYellow', html)
        self.assertNotIn('href="/api/send_las_digest', html)
        self.assertIn('@media print', html)
        self.assertIn('Print Shift Closeout', html)
        self.assertIn('attachUnsavedChangesGuard', html)

    def test_03_chemist_unified_modal_json_queue_and_drum_bench_drafts(self):
        conn = self._conn()
        # Insert two case-variant profile rows to confirm deduplication in /api/chemist/queue
        conn.execute("INSERT INTO profiles (profile_number, generator, win_code, ph_range, flash_point, status, is_user_modified) VALUES ('ch777', 'GEN A', 'CCS', '5-9', '>200', 'Approved', 0)")
        conn.execute("INSERT INTO profiles (profile_number, generator, win_code, ph_range, flash_point, status, is_user_modified) VALUES ('CH777', 'GEN A MOD', 'CCS', '6-8', '>200', 'Approved', 1)")
        conn.execute(
            "INSERT INTO truck_logs (date_received, load_number, manifest_number, profile_number, gross_weight, test_assigned, test_status) VALUES (?, '55', 'MAN55', 'CH777', 54000, 'FINGERPRINT + VOC TEST', 'WEIGHED IN')",
            (self.today,)
        )
        conn.execute(
            "INSERT INTO drum_lab_queue (job_id, drum_id, profile, manifest, tests_required, status) VALUES ('JOB-P3-1', 'D-01', 'CH777', 'MAN55', 'FingerPrint', 'PENDING')"
        )
        conn.commit()
        conn.close()

        q_res = self.client.get('/api/chemist/queue')
        self.assertEqual(q_res.status_code, 200)
        q_data = q_res.get_json()
        self.assertEqual(len(q_data['pending_trucks']), 1)
        self.assertEqual(q_data['kpi']['voc'], 1)
        self.assertEqual(q_data['kpi']['drum_packets'], 1)

        c_res = self.client.get('/chemist')
        self.assertEqual(c_res.status_code, 200)
        c_html = c_res.get_data(as_text=True)
        self.assertIn('id="unifiedLabModal"', c_html)
        self.assertIn('evaluateChemistSpecs', c_html)
        self.assertNotIn('id="labModal1"', c_html)

        # Consolidated Drum Queue (/chemist/drums -> /stu/hub?view=pipeline) has no barcode scanner
        d_res = self.client.get('/chemist/drums', follow_redirects=True)
        self.assertEqual(d_res.status_code, 200)
        d_html = d_res.get_data(as_text=True)
        self.assertNotIn('id="barcodeScanner"', d_html)
        self.assertIn('Pending Lab Analysis', d_html)

        # Drum bulk bench has debounced draft auto-save + restore banner
        b_res = self.client.get('/chemist/drums/bulk/JOB-P3-1')
        self.assertEqual(b_res.status_code, 200)
        b_html = b_res.get_data(as_text=True)
        self.assertIn('id="draftAutoSaveBadge"', b_html)
        self.assertIn('id="draftRestoreBanner"', b_html)
        self.assertIn('BENCH_DRAFT_KEY', b_html)

    def test_04_stu_put_piles_live_socket_tablet_toggle_and_print(self):
        res = self.client.get('/stu/hub?view=put_piles')
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        self.assertIn('id="putPilesLiveRoot"', html)
        self.assertIn('id="unit34MapPanel"', html)
        self.assertIn('id="unit34TabletPanel"', html)
        self.assertIn('setPutPileViewMode', html)
        self.assertIn('refreshPutPilesViewInPlace', html)
        self.assertIn("ppSocket.on('put_pile_update'", html)
        self.assertIn('size: landscape', html)

    def test_05_schedule_reports_print_safety_and_backups_redirect(self):
        sched_html = self.client.get(f'/schedule?date={self.today}').get_data(as_text=True)
        self.assertIn('@media (max-width: 1400px)', sched_html)
        self.assertIn('patchScheduleBoardInPlace', sched_html)

        rep_html = self.client.get(f'/reports?date={self.today}').get_data(as_text=True)
        self.assertIn('refreshReportsTablesInPlace', rep_html)
        self.assertNotIn("if (!document.body.classList.contains('modal-open') && viewedDate ==", rep_html)

        comp_html = self.client.get('/compliance?tab=dtsc').get_data(as_text=True)
        self.assertIn('@media print', comp_html)
        self.assertIn('Print Checklist', comp_html)

        appr_html = self.client.get('/approvals').get_data(as_text=True)
        self.assertIn('@media print', appr_html)
        self.assertIn("attachUnsavedChangesGuard('#profileEntryForm')", appr_html)

        safe_html = self.client.get('/safety').get_data(as_text=True)
        self.assertIn('Open SDS PDF Fullscreen', safe_html)

        # /backups redirects cleanly to /admin?tab=backups
        bk_res = self.client.get('/backups', follow_redirects=False)
        self.assertEqual(bk_res.status_code, 302)
        self.assertIn('/admin?tab=backups', bk_res.headers['Location'])


if __name__ == '__main__':
    unittest.main()
