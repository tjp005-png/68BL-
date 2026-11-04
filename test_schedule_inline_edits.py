import os
import tempfile
import unittest
from contextlib import closing


class TestScheduleInlineEdits(unittest.TestCase):
    TEST_SERIES_ID = 'test_inline_series_9911'
    TEST_DATE_1 = '2099-11-02'
    TEST_DATE_2 = '2099-11-03'
    TEST_DATE_3 = '2099-11-04'

    @classmethod
    def setUpClass(cls):
        cls.tmp_dir = tempfile.TemporaryDirectory()
        cls.db_path = os.path.join(cls.tmp_dir.name, 'test_schedule_inline_unit.db')
        cls.prev_env_db = os.environ.get('DB_PATH')
        os.environ['DB_PATH'] = cls.db_path
        os.environ['PORT'] = '5099'

        import shared_state
        cls.prev_shared_db = shared_state.DB_PATH
        shared_state.DB_PATH = cls.db_path

        import app as flask_app
        flask_app.upgrade_db()
        cls.app = flask_app.app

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

    def setUp(self):
        from database import get_db_connection
        self.client = self.app.test_client()
        with closing(get_db_connection()) as conn:
            conn.execute("DELETE FROM daily_schedule WHERE schedule_date LIKE '2099-11-%'")
            cur = conn.execute('''
                INSERT INTO daily_schedule (
                    schedule_date, start_time, end_time, profile_number, load_count,
                    generator, waste_type, sales_order, routing_code, scheduler_initials,
                    special_notes, voc_level, order_index, is_pinned, series_id
                ) VALUES (?, 'TBD', 'TBD', 'CHTEST001', 2, 'TEST GEN A', 'PICKUP', 'SOPENDING', 'CBP', 'TP', '', '12', 4, 1, NULL)
            ''', (self.TEST_DATE_1,))
            self.single_id = cur.lastrowid

            self.series_row_ids = []
            for d_str in (self.TEST_DATE_1, self.TEST_DATE_2, self.TEST_DATE_3):
                c2 = conn.execute('''
                    INSERT INTO daily_schedule (
                        schedule_date, start_time, end_time, profile_number, load_count,
                        generator, waste_type, sales_order, routing_code, scheduler_initials,
                        special_notes, voc_level, order_index, is_pinned, series_id
                    ) VALUES (?, 'TBD', 'TBD', 'CHTEST002', 3, 'TEST GEN B', 'BULK', 'SOPENDING', 'CBP', 'LM', 'HOLD GATE', '0', 0, 0, ?)
                ''', (d_str, self.TEST_SERIES_ID))
                self.series_row_ids.append(c2.lastrowid)
            conn.commit()

    def tearDown(self):
        from database import get_db_connection
        with closing(get_db_connection()) as conn:
            conn.execute("DELETE FROM daily_schedule WHERE schedule_date LIKE '2099-11-%'")
            conn.commit()

    def test_01_inline_load_count_and_preservation(self):
        from database import get_db_connection
        res = self.client.post(f'/api/inline_edit_schedule/{self.single_id}', json={
            'field': 'load_count',
            'value': 7,
            'client_id': 'client_abc'
        })
        self.assertEqual(res.status_code, 200)
        body = res.get_json()
        self.assertEqual(body['status'], 'success')
        self.assertEqual(body['value'], 7)
        self.assertEqual(body['series_count'], 1)
        self.assertEqual(body['series_id'], '')

        with closing(get_db_connection()) as conn:
            row = conn.execute(
                'SELECT load_count, order_index, is_pinned, scheduler_initials FROM daily_schedule WHERE id = ?',
                (self.single_id,)
            ).fetchone()
            self.assertEqual(row['load_count'], 7)
            self.assertEqual(row['order_index'], 4)
            self.assertEqual(row['is_pinned'], 1)
            self.assertEqual(row['scheduler_initials'], 'TP')

    def test_02_inline_load_count_validation(self):
        for bad_val in (0, -3, 1005, 'abc', None):
            res = self.client.post(f'/api/inline_edit_schedule/{self.single_id}', json={
                'field': 'load_count',
                'value': bad_val
            })
            self.assertEqual(res.status_code, 400)

    def test_03_inline_sales_order_clears_sopending(self):
        from database import get_db_connection
        res = self.client.post(f'/api/inline_edit_schedule/{self.single_id}', json={
            'field': 'sales_order',
            'value': '  so-2608841  '
        })
        self.assertEqual(res.status_code, 200)
        body = res.get_json()
        self.assertEqual(body['value'], 'SO-2608841')

        with closing(get_db_connection()) as conn:
            row = conn.execute('SELECT sales_order FROM daily_schedule WHERE id = ?', (self.single_id,)).fetchone()
            self.assertEqual(row['sales_order'], 'SO-2608841')

    def test_04_inline_special_notes_returns_clean_notes(self):
        res = self.client.post(f'/api/inline_edit_schedule/{self.single_id}', json={
            'field': 'special_notes',
            'value': 'not cercla, call lab on arrival'
        })
        self.assertEqual(res.status_code, 200)
        body = res.get_json()
        self.assertEqual(body['value'], 'NOT CERCLA, CALL LAB ON ARRIVAL')
        self.assertEqual(body['clean_notes'], 'CALL LAB ON ARRIVAL')

    def test_05_multi_day_series_single_vs_full_sequence(self):
        from database import get_db_connection
        first_id = self.series_row_ids[0]

        res1 = self.client.post(f'/api/inline_edit_schedule/{first_id}', json={
            'field': 'sales_order',
            'value': '26077777',
            'apply_to_series': False
        })
        self.assertEqual(res1.status_code, 200)
        b1 = res1.get_json()
        self.assertEqual(b1['series_count'], 3)
        self.assertFalse(b1['applied_to_series'])

        with closing(get_db_connection()) as conn:
            rows = conn.execute(
                'SELECT id, sales_order FROM daily_schedule WHERE series_id = ? ORDER BY schedule_date ASC',
                (self.TEST_SERIES_ID,)
            ).fetchall()
            self.assertEqual([r['sales_order'] for r in rows], ['26077777', 'SOPENDING', 'SOPENDING'])

        res2 = self.client.post(f'/api/inline_edit_schedule/{first_id}', json={
            'field': 'sales_order',
            'value': '26077777',
            'apply_to_series': True
        })
        self.assertEqual(res2.status_code, 200)
        b2 = res2.get_json()
        self.assertTrue(b2['applied_to_series'])

        with closing(get_db_connection()) as conn:
            rows = conn.execute(
                'SELECT sales_order FROM daily_schedule WHERE series_id = ?',
                (self.TEST_SERIES_ID,)
            ).fetchall()
            self.assertEqual([r['sales_order'] for r in rows], ['26077777', '26077777', '26077777'])

    def test_06_field_whitelist_and_not_found(self):
        bad_field = self.client.post(f'/api/inline_edit_schedule/{self.single_id}', json={
            'field': 'profile_number',
            'value': 'HACK'
        })
        self.assertEqual(bad_field.status_code, 400)

        missing = self.client.post('/api/inline_edit_schedule/99999999', json={
            'field': 'sales_order',
            'value': '12345'
        })
        self.assertEqual(missing.status_code, 404)

    def test_07_schedule_page_renders_inline_affordances_and_cleanup(self):
        resp = self.client.get(f'/schedule?date={self.TEST_DATE_1}')
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)

        self.assertIn('inline-loads-box', html)
        self.assertIn('startInlineSoEdit', html)
        self.assertIn('startInlineNotesEdit', html)
        self.assertIn('inlineSeriesToast', html)
        self.assertIn("socket.on('truck_update', handleLiveBoardRefresh)", html)
        self.assertIn("socket.on('lab_update', handleLiveBoardRefresh)", html)

        self.assertIn('id="dockedNavTabTonnage" class="side-subtab-link cursor-pointer d-flex justify-content-between align-items-center side-tab-tonnage d-none"', html)
        self.assertNotIn("fetch('/api/tonnage_budget/matrix?month=2026-10&page_size=1')", html)
        self.assertNotIn("setSchedulePortalView('daily')", html)

    def test_08_schedule_registry_and_tonnage_modals_rendered(self):
        resp = self.client.get(f'/schedule?date={self.TEST_DATE_1}&tab=registry')
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)

        # 1. Master Profile Details Modal & JS handlers
        self.assertIn('id="masterProfileDetailsModal"', html)
        self.assertIn('id="mpmProfileNumber"', html)
        self.assertIn('id="mpmGeneratorSubtitle"', html)
        self.assertIn('id="mpmModalBody"', html)
        self.assertIn('id="mpmScheduleBtn"', html)
        self.assertIn('id="mpmApprovalsLink"', html)
        self.assertIn('id="mpmWviBtn"', html)
        self.assertIn('function openProfileDetailsModal(profileNumber)', html)
        self.assertIn('window.lookupMasterProfileDetails = function(prof)', html)
        self.assertIn("onclick=\"openProfileDetailsModal('${safeProf}')\"", html)

        # 2. Companion Tonnage Modals
        self.assertIn('id="assignBucketModal"', html)
        self.assertIn('id="cellOverrideModal"', html)


if __name__ == '__main__':
    unittest.main()
