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

        # Facility Conditions 4-zone strip
        self.assertIn('id="homePadZonesStrip"', html)
        self.assertIn('FACILITY CONDITIONS &bull; SITE ZONES', html)
        self.assertIn('Admin Facility Controls', html)
        self.assertIn('NORMAL FACILITY CONDITIONS', html)
        self.assertNotIn('PAD CONDITIONS', html)
        self.assertNotIn('Admin Pad Controls', html)

        # Safety panel
        self.assertIn('DAILY TAILGATE SAFETY FOCUS', html)
        self.assertIn('id="safetyTitle"', html)
        self.assertIn('nextSafetyTip()', html)
        self.assertIn('/admin?tab=safety', html)
        self.assertIn('id="shiftBulletinText"', html)

    def test_03_at_a_glance_schedule_and_tonnage_progress(self):
        """Verifies the full-width Today's Inbound Schedule & Tonnage Progress panel (and absence of Quick Profile inspector)."""
        res = self.client.get('/')
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)

        # Full-Width Panel: Today's Inbound Schedule & Tonnage Progress
        self.assertIn('id="homeSchedulePanel"', html)
        self.assertIn("Today's Inbound Schedule &amp; Tonnage Progress", html)
        self.assertIn('Loads (Recv / Sched)', html)
        self.assertIn('Tonnage (Actual / Est.)', html)
        self.assertIn('Remaining Expected', html)
        self.assertIn('LAS / Flagged Streams', html)
        self.assertIn('filterHomeSchedule(', html)
        self.assertIn('openHomeScheduleRow(event,', html)
        self.assertIn('id="homeScheduleFilterEmptyRow"', html)
        self.assertIn('id="homeScheduleTable"', html)
        # Filter toggle JS must match light subcard header (never white-on-white btn-outline-light)
        sched_fn = html[html.index('function filterHomeSchedule'):]
        self.assertNotIn('btn-outline-light', sched_fn)
        self.assertIn("'btn btn-xs btn-dark fw-bold'", sched_fn)
        self.assertIn("'btn btn-xs btn-outline-secondary bg-white text-dark fw-semibold'", sched_fn)
        self.assertIn('homeScheduleFilterEmptyRow', sched_fn)

        # Quick Profile & WVI Inspector card is removed
        self.assertNotIn('id="homeProfileInspector"', html)
        self.assertNotIn('Quick Profile &amp; WVI Inspector', html)

    def test_04_safety_bulletin_api_save(self):
        """Verifies POST /api/home/safety-bulletin requires Admin auth and persists when signed in."""
        test_note = "High wind precautions active - watch Cell 35 dust suppression."

        # Unauthenticated request must be rejected with 401
        res_unauth = self.client.post('/api/home/safety-bulletin', json={'bulletin': test_note})
        self.assertEqual(res_unauth.status_code, 401)

        # Authenticate as Admin via /admin/login
        with self.client.session_transaction() as sess:
            sess['admin_logged_in'] = True
            sess['backups_logged_in'] = True

        # Home page now shows inline Edit Shift Note button for signed-in Admin
        res_admin_home = self.client.get('/')
        self.assertIn('openShiftNoteEditor()', res_admin_home.get_data(as_text=True))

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

        # Sign out so subsequent tests start unauthenticated
        self.client.post('/admin/logout')

    def test_05_menu_button_and_no_dead_links(self):
        """Verifies the Menu button is visible, the drawer is not permanently out, and all links resolve (no 404s)."""
        import re
        res = self.client.get('/')
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)

        # 1. Menu button (#btnMenuToggle) is visible (not hidden by d-lg-none)
        btn_match = re.search(r'<button[^>]*id="btnMenuToggle"[^>]*>', html)
        self.assertIsNotNone(btn_match, "#btnMenuToggle button must exist")
        self.assertNotIn('d-lg-none', btn_match.group(0), "#btnMenuToggle must not be hidden on desktop via d-lg-none")

        # 2. Offcanvas drawer (#homeNavOffcanvas) is available on all screen sizes
        offcanvas_match = re.search(r'<div[^>]*id="homeNavOffcanvas"[^>]*>', html)
        self.assertIsNotNone(offcanvas_match, "#homeNavOffcanvas must exist")
        self.assertNotIn('d-lg-none', offcanvas_match.group(0), "#homeNavOffcanvas must not have d-lg-none")

        # 3. Docked sidebar (#homeDockedSidebar) is hidden by default (has d-none)
        docked_match = re.search(r'<aside[^>]*id="homeDockedSidebar"[^>]*>', html)
        self.assertIsNotNone(docked_match, "#homeDockedSidebar must exist")
        self.assertIn('d-none', docked_match.group(0), "#homeDockedSidebar must be hidden by default (d-none)")

        # 4. Every <a href="..."> on / must resolve without 404
        hrefs = set(re.findall(r'<a[^>]+href=["\'](/[^"\']*)["\']', html))
        self.assertGreater(len(hrefs), 5, "Should find multiple internal navigation links on /")
        for href in sorted(hrefs):
            link_res = self.client.get(href)
            self.assertNotEqual(
                link_res.status_code, 404,
                f"Dead link detected on Home page: {href} returned HTTP 404"
            )
            self.assertLess(
                link_res.status_code, 500,
                f"Server error on link {href}: returned HTTP {link_res.status_code}"
            )


if __name__ == '__main__':
    unittest.main()
