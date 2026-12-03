"""
Unit test suite verifying the 3 Department landing pages (/departments/lab,
/departments/receiving, /departments/landfill), sidebar navigation consistency
across main workbenches, live metrics queries, and shortcut redirects.
"""
import os
import re
import tempfile
import unittest
from datetime import date

os.environ['TESTING'] = 'True'


class TestDepartmentLandingPages(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp_dir = tempfile.TemporaryDirectory()
        cls.db_path = os.path.join(cls.tmp_dir.name, 'unit_test_departments.db')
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

        from database import get_db_connection
        today_str = date.today().isoformat()
        with get_db_connection() as conn:
            conn.execute('''
                INSERT OR IGNORE INTO profiles (profile_number, generator, status, win_code, voc_percentage)
                VALUES ('DEPT-PROF-1', 'Test Dept Generator', 'ACTIVE', 'CBP', 120.0)
            ''')
            conn.execute('''
                INSERT INTO truck_logs (load_number, profile_number, manifest_number, gross_weight, net_weight, cell_location, test_assigned, test_status, date_received)
                VALUES ('901', 'DEPT-PROF-1', 'MAN-DEPT-1', 45000, 42000, '35-7', 'FINGERPRINT', 'WEIGHED IN', ?)
            ''', (today_str,))
            conn.execute('''
                INSERT INTO drum_lab_queue (job_id, drum_id, status)
                VALUES ('JOB-DEPT-01', 'DRM-DEPT-1', 'PENDING')
            ''')
            conn.execute('''
                INSERT INTO waste_acceptance_log (profile_number, generator_requestor, status, is_archived)
                VALUES ('DEPT-PROF-1', 'Test Dept Generator', 'Approved (Pending LAS)', 0)
            ''')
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

    def _assert_no_dead_links(self, html, page_name):
        hrefs = set(re.findall(r'<a[^>]+href=["\'](/[^"\']*)["\']', html))
        self.assertGreater(len(hrefs), 5, f"Expected navigation links on {page_name}")
        for href in sorted(hrefs):
            res = self.client.get(href)
            self.assertNotEqual(res.status_code, 404, f"Dead link {href} on {page_name}")
            self.assertLess(res.status_code, 500, f"Server error {res.status_code} on {href} from {page_name}")

    def test_01_lab_department_page(self):
        res = self.client.get('/departments/lab')
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        self.assertIn('Lab Department', html)
        self.assertIn('Bulk Lab Queue', html)
        self.assertIn('Drum Lab Queue', html)
        self.assertIn('Reagents &amp; Supplies', html)
        self.assertIn('Drum PDF Sampling', html)
        self.assertIn('DEPT-PROF-1', html)
        self.assertIn('JOB-DEPT-01', html)
        self._assert_no_dead_links(html, '/departments/lab')

    def test_02_receiving_department_page(self):
        res = self.client.get('/departments/receiving')
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        self.assertIn('Truck Receiving', html)
        self.assertIn('Gate &amp; Scale Log', html)
        self.assertIn('Daily Schedule', html)
        self.assertIn('Yellow Entry Log', html)
        self.assertIn('Waste Acceptance', html)
        self.assertIn('MAN-DEPT-1', html)
        self.assertIn('Approved (Pending LAS)', html)
        self.assertNotIn('<!-- Center: Department Switcher Tabs -->', html)
        self._assert_no_dead_links(html, '/departments/receiving')

    def test_03_compliance_and_safety_workbench_pages(self):
        res_comp = self.client.get('/compliance')
        self.assertEqual(res_comp.status_code, 200)
        comp_html = res_comp.get_data(as_text=True)
        self.assertIn('COMPLIANCE PORTAL', comp_html)
        self.assertIn('id="deptNavOffcanvas"', comp_html)
        self.assertIn('id="deptDockedSidebar"', comp_html)
        self.assertIn('id="compliance-chart"', comp_html)
        self.assertNotIn('<!-- Center: Department Switcher Tabs -->', comp_html)
        self._assert_no_dead_links(comp_html, '/compliance')

        res_safety = self.client.get('/safety')
        self.assertEqual(res_safety.status_code, 200)
        safety_html = res_safety.get_data(as_text=True)
        self.assertIn('Safety Portal', safety_html)
        self.assertIn('Safety SOP Library Ready', safety_html)
        self.assertIn('id="deptNavOffcanvas"', safety_html)
        self.assertIn('id="deptDockedSidebar"', safety_html)
        self._assert_no_dead_links(safety_html, '/safety')

    def test_04_shortcuts_redirects_and_existing_receiving_preserved(self):
        res_lab = self.client.get('/lab')
        self.assertEqual(res_lab.status_code, 302)
        self.assertIn('/departments/lab', res_lab.headers['Location'])

        res_lf = self.client.get('/landfill')
        self.assertEqual(res_lf.status_code, 302)
        self.assertIn('/compliance', res_lf.headers['Location'])

        res_dept_lf = self.client.get('/departments/landfill')
        self.assertEqual(res_dept_lf.status_code, 302)
        self.assertIn('/compliance', res_dept_lf.headers['Location'])

        res_rec_direct = self.client.get('/receiving')
        self.assertEqual(res_rec_direct.status_code, 200)

    def test_05_home_row2_compliance_safety_and_hierarchical_sidebar(self):
        res_home = self.client.get('/')
        self.assertEqual(res_home.status_code, 200)
        home_html = res_home.get_data(as_text=True)
        self.assertNotIn('id="homeComplianceSafetyStrip"', home_html)
        self.assertNotIn('Site Weather &amp; Forecast', home_html)
        self.assertNotIn('⚙️ Tools', home_html)
        self.assertNotIn('📅 Daily Schedule &rarr;', home_html)
        self.assertNotIn('🛢️ STU Hub', home_html)
        self.assertNotIn('🏔️ Landfill', home_html)
        self.assertNotIn('Dedicated Module Quick-Switch Strip', home_html)

        all_routes = [
            '/', '/schedule', '/reports', '/stu/hub', '/stu/sampling',
            '/yellow_entry', '/approvals', '/compliance', '/safety',
            '/departments/lab', '/departments/receiving',
        ]
        for route in all_routes:
            res = self.client.get(route)
            self.assertEqual(res.status_code, 200, f"Failed GET {route}")
            html = res.get_data(as_text=True)
            self.assertNotIn('Lab &amp; Facility Portals', html, f"Stale section found on {route}")
            self.assertNotIn('/departments/landfill', html, f"Retired landfill link found on {route}")
            self.assertIn('/departments/lab', html, f"Missing Lab department link on {route}")
            self.assertIn('/departments/receiving', html, f"Missing Truck Receiving link on {route}")
            self.assertIn('/receiving', html, f"Missing Gate & Scale Receiving link on {route}")
            self.assertIn('/approvals', html, f"Missing Waste Acceptance link on {route}")
            self.assertIn('/compliance', html, f"Missing Compliance link on {route}")
            self.assertIn('/reports', html, f"Missing Daily Reports link on {route}")
            self.assertIn('/safety', html, f"Missing Safety link on {route}")


if __name__ == '__main__':
    unittest.main()
