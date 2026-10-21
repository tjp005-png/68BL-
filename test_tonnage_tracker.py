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

    def test_02_purple_cells_for_past_dates(self):
        """Verifies that past dates have is_purple=True for received tonnage."""
        data = tonnage_services.get_month_matrix_data('2026-10')
        # Check Oct 2 for Phibrotech CH2749491
        g = next((g for g in data['groups'] if g['group_code'] == 'PH9792'), None)
        self.assertIsNotNone(g)
        p = next((p for p in g['profiles'] if p['profile_number'] == 'CH2749491'), None)
        self.assertIsNotNone(p)
        cell_oct2 = p['cells'].get('2026-10-02')
        self.assertIsNotNone(cell_oct2)
        self.assertTrue(cell_oct2['is_purple'])
        self.assertAlmostEqual(cell_oct2['tons'], 16.99, places=2)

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
