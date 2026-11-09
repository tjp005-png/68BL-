"""
Unit test suite verifying the 68BL Facility Home Landing Page (/) redesign:
- Clean Harbors Workbench layout with pinned docked sidebar and offcanvas drawer
- Clean Harbors bird logo (CLH.png) and main logo (CLH_BIG.png)
- Weather instrument panel with Buttonwillow coordinates and sky-blue accent
- Rotating safety focus topics and editable shift safety bulletin
- POST /api/home/safety-bulletin persistence
- Option C's 4 department workbench panels with live metrics and operational shortcuts
"""
import unittest
import os
import tempfile
import sqlite3
from datetime import date

os.environ['TESTING'] = 'True'

class TestHomeLandingDesign(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp_dir = tempfile.TemporaryDirectory()
        cls.db_path = os.path.join(cls.tmp_dir.name, 'unit_test_home.db')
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

        # Run database upgrade on the test database
        app_mod.upgrade_db()

        # Seed test data for today's date
        from database import get_db_connection
        with get_db_connection() as conn:
            today_str = date.today().isoformat()
            conn.execute('''
                INSERT OR IGNORE INTO daily_schedule (schedule_date, start_time, profile_number, load_count, generator, waste_type)
                VALUES (?, '08:00', 'CH999999', 3, 'Test Gen', 'Solid')
            ''', (today_str,))
            conn.commit()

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

    def test_01_workbench_shell_and_logos(self):
        """Verifies that / returns 200 and renders the 68BL Workbench shell with Clean Harbors logos."""
        res = self.client.get('/')
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)

        # Layout Shell
        self.assertIn('schedule-app-container', html)
        self.assertIn('schedule-main', html)

        # Clean Harbors logos
        self.assertIn('CLH.png', html)
        self.assertIn('CLH_BIG.png', html)
        self.assertIn('Facility Overview', html)
        self.assertIn('68BL BUTTONWILLOW', html)

        # Permanent Docked Sidebar & Responsive Drawer
        self.assertIn('id="homeDockedSidebar"', html)
        self.assertIn('schedule-sidebar-docked', html)
        self.assertIn('id="homeNavOffcanvas"', html)
        self.assertIn('toggleSidebarPin', html)

    def test_02_weather_and_safety_instrument_strip(self):
        """Verifies that the weather instrument panel and safety tailgate card are rendered."""
        res = self.client.get('/')
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)

        # Weather panel
        self.assertIn('instrument-panel weather-accent', html)
        self.assertIn('SITE WEATHER &bull; BUTTONWILLOW, CA (35.40&deg;N, -119.47&deg;W)', html)
        self.assertIn('id="wTemp"', html)
        self.assertIn('id="wWind"', html)
        self.assertIn('Cal/OSHA Trigger:', html)
        self.assertIn('7-DAY BUTTONWILLOW FORECAST', html)
        self.assertIn('id="forecastGrid"', html)
        self.assertIn('renderForecastGrid', html)
        self.assertIn('weatherCodeToIcon', html)

        # Safety panel
        self.assertIn('DAILY TAILGATE SAFETY FOCUS', html)
        self.assertIn('id="safetyTitle"', html)
        self.assertIn('nextSafetyTip()', html)
        self.assertIn('openShiftNoteEditor()', html)
        self.assertIn('id="shiftBulletinText"', html)

    def test_03_four_department_panels(self):
        """Verifies that all 4 department cards are rendered as clean operational launchers with descriptions and Open links (no counts)."""
        res = self.client.get('/')
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)

        # Verify no counts / tables in department panels
        self.assertNotIn('<table class="dept-stat-table"', html)
        self.assertNotIn('1177', html)
        self.assertIn('Open &rarr;', html)

        # Dept 1: Logistics & Receiving
        self.assertIn('Logistics &amp; Receiving', html)
        self.assertIn('SCALE / SCHED', html)
        self.assertIn('/schedule?date=', html)
        self.assertIn('/reports?date=', html)
        self.assertIn('/receiving', html)
        self.assertIn('Inbound bulk and container scheduling', html)

        # Dept 2: Drum Processing
        self.assertIn('Drum Processing', html)
        self.assertIn('STU / VPI', html)
        self.assertIn('/stu/hub', html)
        self.assertIn('/stu/hub?view=disposals', html)
        self.assertIn('/stu/sampling', html)
        self.assertIn('STU container inventory tracking', html)

        # Dept 3: Laboratory
        self.assertIn('Laboratory', html)
        self.assertIn('ANALYTICAL', html)
        self.assertIn('/yellow_entry?date=', html)
        self.assertIn('/lab/inventory', html)
        self.assertIn('/profiles', html)
        self.assertIn('Chemist bulk fingerprint testing', html)

        # Dept 4: Acceptance & Approvals
        self.assertIn('Acceptance &amp; Approvals', html)
        self.assertIn('LAS / WVI', html)
        self.assertIn('/approvals', html)
        self.assertIn('/wvi', html)
        self.assertIn('/backups', html)
        self.assertIn('Land disposal restriction (LAS) sign-offs', html)

    def test_04_safety_bulletin_api_save(self):
        """Verifies that POST /api/home/safety-bulletin persists the shift bulletin."""
        test_note = "High wind precautions active - watch Cell 35 dust suppression."
        res = self.client.post('/api/home/safety-bulletin', json={'bulletin': test_note})
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertEqual(data.get('status'), 'success')
        self.assertEqual(data.get('bulletin'), test_note)

        # Subsequent GET / should display the updated bulletin
        res2 = self.client.get('/')
        html2 = res2.get_data(as_text=True)
        self.assertIn(test_note, html2)

        # Empty bulletin validation
        res_empty = self.client.post('/api/home/safety-bulletin', json={'bulletin': '   '})
        self.assertEqual(res_empty.status_code, 400)


if __name__ == '__main__':
    unittest.main()
