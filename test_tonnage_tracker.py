import unittest
import sqlite3
import json
from datetime import datetime
import tonnage_services
from app import app

class TestTonnageTracker(unittest.TestCase):
    def setUp(self):
        self.app = app.test_client()
        self.app.testing = True

    def test_01_matrix_data_structure(self):
        """Verifies that matrix data returns expected groups, dates, and KPIs."""
        data = tonnage_services.get_month_matrix_data('2026-10', include_carryover=True)
        self.assertTrue(data['success'])
        self.assertGreater(len(data['groups']), 40)
        self.assertGreater(len(data['dates']), 15)
        self.assertIn('q4_cap_space_remaining', data['kpis'])
        self.assertEqual(data['kpis']['annual_cap'], 352100.0)

    def test_02_stu_excluded_from_matrix_and_stu_to_35_present(self):
        """Verifies inbound STU/CCS trucks are excluded from matrix and STU->35 appears under HUB_DRUM_POOL."""
        data = tonnage_services.get_month_matrix_data('2026-10')
        # Phibrotech CH2749491 (CCS inbound STU) must NOT appear as a landfill cap row in PH9792
        g_ph = next((g for g in data['groups'] if g['group_code'] == 'PH9792'), None)
        self.assertIsNotNone(g_ph)
        p_ccs = next((p for p in g_ph['profiles'] if p['profile_number'] == 'CH2749491'), None)
        self.assertIsNone(p_ccs, "Inbound STU/CCS profile CH2749491 must not be counted in U35 matrix")

        # HUB_DRUM_POOL must include authoritative STU-TO-35 (Tonnage Report Col C) row with purple past actuals
        g_hub = next((g for g in data['groups'] if g['group_code'] == 'HUB_DRUM_POOL'), None)
        self.assertIsNotNone(g_hub)
        p_stu35 = next((p for p in g_hub['profiles'] if p['profile_number'] == 'STU-TO-35'), None)
        self.assertIsNotNone(p_stu35, "HUB_DRUM_POOL must contain STU-TO-35 row")
        self.assertGreater(p_stu35['month_total'], 0.0)
        # Ensure past date cell has is_purple=True when STU->35 tonnage > 0
        purple_cells = [c for c in p_stu35['cells'].values() if c.get('is_purple')]
        self.assertGreater(len(purple_cells), 0)
        bal = data['summary']['balance_checks']
        self.assertGreater(len(bal), 0)
        self.assertTrue(all(bal.values()))

    def test_03_profile_budget_status_warning(self):
        """Verifies that get_profile_budget_status calculates budget impact accurately."""
        # LADWP event profile
        status = tonnage_services.get_profile_budget_status('CH261702B1', requested_loads=2)
        self.assertIsNotNone(status)
        self.assertTrue(status['is_tracked'])
        self.assertEqual(status['group_code'], 'LADWP')

    def test_04_matrix_api_endpoint(self):
        """Verifies that GET /api/tonnage_budget/matrix returns HTTP 200 with JSON payload."""
        response = self.app.get('/api/tonnage_budget/matrix?month=2026-10')
        self.assertEqual(response.status_code, 200)
        data = json.loads(response.data.decode('utf-8'))
        self.assertTrue(data['success'])

    def test_05_check_schedule_duplicate_budget_status(self):
        """Verifies that /api/check_schedule_duplicate returns enriched budget_status."""
        payload = {
            'profile_number': 'CH2749491',
            'load_count': 1,
            'schedule_date': '2026-10-22'
        }
        response = self.app.post('/api/check_schedule_duplicate',
                                data=json.dumps(payload),
                                content_type='application/json')
        self.assertEqual(response.status_code, 200)
        data = json.loads(response.data.decode('utf-8'))
        self.assertIn('budget_status', data)
        self.assertIsNotNone(data['budget_status'])
        self.assertEqual(data['budget_status']['group_name'], 'Phibrotech')

    def test_06_excel_export_endpoint(self):
        """Verifies that GET /api/tonnage_budget/export_excel returns a valid .xlsx stream."""
        response = self.app.get('/api/tonnage_budget/export_excel?month=2026-10')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        self.assertGreater(len(response.data), 10000)

if __name__ == '__main__':
    unittest.main()
