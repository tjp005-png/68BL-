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

    def test_09_special_instructions_carry_over_to_schedule_notes(self):
        from database import get_db_connection
        test_prof = 'CHSPECINST99'
        with closing(get_db_connection()) as conn:
            conn.execute('''
                INSERT OR REPLACE INTO profiles (
                    profile_number, generator, win_code, status, voc_percentage, special_instructions
                ) VALUES (?, ?, ?, ?, ?, ?)
            ''', (test_prof, 'TEST SPEC GEN', 'CBP', 'ACTIVE', 10, 'CALL DISPATCH 1 HR PRIOR TO ARRIVAL'))
            conn.commit()

        # 1. Verify /api/get_profile_details returns special_instructions
        res_api = self.client.get(f'/api/get_profile_details/{test_prof}')
        self.assertEqual(res_api.status_code, 200)
        data = res_api.get_json()
        self.assertEqual(data.get('special_instructions'), 'CALL DISPATCH 1 HR PRIOR TO ARRIVAL')

        # 2. Add schedule with blank special_notes -> should carry over special_instructions
        sched_date = '2099-11-10'
        res_add = self.client.post('/add_schedule', data={
            'selected_dates': sched_date,
            'profile_number': test_prof,
            'generator': 'TEST SPEC GEN',
            'waste_type': 'TEST WASTE',
            'sales_order': 'SO9901',
            'routing_code': 'CBP',
            'scheduler_initials': 'TP',
            'special_notes': '',
            'load_count': 1
        })
        self.assertEqual(res_add.status_code, 302)

        with closing(get_db_connection()) as conn:
            row = conn.execute(
                "SELECT special_notes FROM daily_schedule WHERE schedule_date = ? AND profile_number = ?",
                (sched_date, test_prof)
            ).fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row['special_notes'], 'CALL DISPATCH 1 HR PRIOR TO ARRIVAL')

        # 3. Add schedule with custom notes -> should merge without duplicating
        sched_date_2 = '2099-11-11'
        res_add_custom = self.client.post('/add_schedule', data={
            'selected_dates': sched_date_2,
            'profile_number': test_prof,
            'generator': 'TEST SPEC GEN',
            'waste_type': 'TEST WASTE',
            'sales_order': 'SO9902',
            'routing_code': 'CBP',
            'scheduler_initials': 'TP',
            'special_notes': '2 BINS DELIVER AFTER 2PM',
            'load_count': 1
        })
        self.assertEqual(res_add_custom.status_code, 302)

        with closing(get_db_connection()) as conn:
            row2 = conn.execute(
                "SELECT special_notes FROM daily_schedule WHERE schedule_date = ? AND profile_number = ?",
                (sched_date_2, test_prof)
            ).fetchone()
            self.assertIsNotNone(row2)
            self.assertEqual(row2['special_notes'], 'CALL DISPATCH 1 HR PRIOR TO ARRIVAL - 2 BINS DELIVER AFTER 2PM')

        # 4. Add schedule where frontend already filled special instructions + custom note -> should not double-prepend
        sched_date_3 = '2099-11-12'
        already_merged = 'CALL DISPATCH 1 HR PRIOR TO ARRIVAL - ROLLED OVER LOAD'
        res_add_already = self.client.post('/add_schedule', data={
            'selected_dates': sched_date_3,
            'profile_number': test_prof,
            'generator': 'TEST SPEC GEN',
            'waste_type': 'TEST WASTE',
            'sales_order': 'SO9903',
            'routing_code': 'CBP',
            'scheduler_initials': 'TP',
            'special_notes': already_merged,
            'load_count': 1
        })
        self.assertEqual(res_add_already.status_code, 302)

        with closing(get_db_connection()) as conn:
            row3 = conn.execute(
                "SELECT special_notes FROM daily_schedule WHERE schedule_date = ? AND profile_number = ?",
                (sched_date_3, test_prof)
            ).fetchone()
            self.assertIsNotNone(row3)
            self.assertEqual(row3['special_notes'], already_merged)

    def test_10_add_master_profile_syncs_special_instructions_to_empty_schedule_notes(self):
        from database import get_db_connection
        sync_prof = 'CHSYNCPROF99'
        sched_date = '2099-11-15'

        # Schedule load before special instructions are added in profile management
        with closing(get_db_connection()) as conn:
            conn.execute('''
                INSERT OR REPLACE INTO profiles (
                    profile_number, generator, win_code, status, voc_percentage
                ) VALUES (?, ?, ?, ?, ?)
            ''', (sync_prof, 'SYNC GEN', 'CBP', 'ACTIVE', 0))
            conn.execute('''
                INSERT INTO daily_schedule (
                    schedule_date, start_time, end_time, profile_number, load_count,
                    generator, waste_type, sales_order, routing_code, scheduler_initials,
                    special_notes, voc_level, order_index, is_pinned
                ) VALUES (?, 'TBD', 'TBD', ?, 1, 'SYNC GEN', 'BULK', 'SO100', 'CBP', 'TP', '', '0', 1, 0)
            ''', (sched_date, sync_prof))
            conn.commit()

        # Update profile in Profile Management (/add_master_profile) with special_instructions
        res_mp = self.client.post('/add_master_profile', data={
            'profile_number': sync_prof,
            'generator': 'SYNC GEN',
            'win_code': 'CBP',
            'status': 'ACTIVE',
            'special_instructions': 'FOLLOW NORM PROTOCOL - ATTACH RAD TICKET'
        })
        self.assertEqual(res_mp.status_code, 302)

        # Scheduled load with blank notes should now be synced
        with closing(get_db_connection()) as conn:
            row = conn.execute(
                "SELECT special_notes FROM daily_schedule WHERE schedule_date = ? AND profile_number = ?",
                (sched_date, sync_prof)
            ).fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row['special_notes'], 'FOLLOW NORM PROTOCOL - ATTACH RAD TICKET')

    def test_11_norm_detection_and_protocol_helpers(self):
        from schedule_utils import is_norm_schedule_load, has_norm_protocol_note

        # Positive NORM detections
        self.assertTrue(is_norm_schedule_load({'routing_code': 'CNON'}))
        self.assertTrue(is_norm_schedule_load({'routing_code': 'CNONS'}))
        self.assertTrue(is_norm_schedule_load({'routing_code': 'CBP_NORM'}))
        self.assertTrue(is_norm_schedule_load({'routing_code': 'CBP', 'profile_win_code': 'CNON'}))
        self.assertTrue(is_norm_schedule_load({'routing_code': 'CBP', 'profile_number': '13802-B-NORM1'}))
        self.assertTrue(is_norm_schedule_load({'routing_code': 'CBP', 'profile_waste_description': 'NORM SOLIDS'}))
        self.assertTrue(is_norm_schedule_load({'routing_code': 'CBP', 'waste_description': 'FCC CATALYST FINES W/ NORM'}))
        self.assertTrue(is_norm_schedule_load({'routing_code': 'CBP', 'waste_description': 'TENORM SCALE'}))
        self.assertTrue(is_norm_schedule_load({'routing_code': 'CBP', 'special_notes': '***NORM***'}))

        # Negative (must NOT false-match)
        self.assertFalse(is_norm_schedule_load({'routing_code': 'CBP'}))
        self.assertFalse(is_norm_schedule_load({'routing_code': 'CNIA'}))
        self.assertFalse(is_norm_schedule_load({'routing_code': 'CNOS'}))
        self.assertFalse(is_norm_schedule_load({'routing_code': 'CNO'}))
        self.assertFalse(is_norm_schedule_load({'routing_code': 'CBP', 'waste_type': 'NORM SMITH'}))
        self.assertFalse(is_norm_schedule_load({'routing_code': 'CBP', 'special_notes': 'SOLIDIFY NORMAL'}))
        self.assertFalse(is_norm_schedule_load({'routing_code': 'CBP', 'special_notes': 'UNLOAD NORMALLY'}))
        self.assertFalse(is_norm_schedule_load({'routing_code': 'CBP', 'profile_waste_description': 'NON-NORM SOIL'}))
        self.assertFalse(is_norm_schedule_load({'routing_code': 'CBP', 'special_notes': 'NOT NORM'}))

        # Protocol detection
        self.assertTrue(has_norm_protocol_note('***FOLLOW NORM PROTOCOL***'))
        self.assertTrue(has_norm_protocol_note('***USE NORM PROTOCOL***'))
        self.assertTrue(has_norm_protocol_note('FOLLOW NORM PROTOCOL - TR TO ATTACH RAD READING TO WEIGHT TICKET'))
        self.assertTrue(has_norm_protocol_note('follow norm protocal'))
        self.assertFalse(has_norm_protocol_note(''))
        self.assertFalse(has_norm_protocol_note('***PNEUMATIC***'))
        self.assertFalse(has_norm_protocol_note('***NORM***'))

    def test_12_schedule_printout_auto_adds_follow_norm_protocol_in_notes(self):
        import re
        from database import get_db_connection

        sched_date = '2099-11-20'
        with closing(get_db_connection()) as conn:
            profiles_data = [
                ('CHNORMBLANK', 'NORM BLANK GEN', 'CNON', 'ACTIVE', 0, 'GEOTHERMAL SCALE'),
                ('CHNORMPNEU', 'NORM PNEU GEN', 'CNON', 'ACTIVE', 0, 'FCC CATALYST FINES W/ NORM'),
                ('CHNORMCBP', 'CBP NORM GEN', 'CBP_NORM', 'ACTIVE', 0, 'NORM SOLIDS'),
                ('CHNORMEXIST', 'NORM EXIST GEN', 'CNON', 'ACTIVE', 0, 'NORM SOLIDS'),
                ('CHNORMUSE', 'NORM USE GEN', 'CNON', 'ACTIVE', 0, 'SPENT RESIN'),
                ('CHREGULAR01', 'REGULAR GEN', 'CBP', 'ACTIVE', 0, 'STANDARD SOIL'),
            ]
            for p_num, gen, win, st, voc, desc in profiles_data:
                conn.execute('''
                    INSERT OR REPLACE INTO profiles (
                        profile_number, generator, win_code, status, voc_percentage, waste_description
                    ) VALUES (?, ?, ?, ?, ?, ?)
                ''', (p_num, gen, win, st, voc, desc))

            sched_rows = [
                ('CHNORMBLANK', 'NORM BLANK GEN', 'WASTE PICKUP', 'SO-NB', 'CNON', ''),
                ('CHNORMPNEU', 'NORM PNEU GEN', 'D VALENCIA', 'SO-NP', 'CNON', '***PNEUMATIC***'),
                ('CHNORMCBP', 'CBP NORM GEN', 'WASTE PICKUP', 'SO-NC', 'CBP_NORM', ''),
                ('CHNORMEXIST', 'NORM EXIST GEN', 'WASTE PICKUP', 'SO-NE', 'CNON', '***FOLLOW NORM PROTOCOL***'),
                ('CHNORMUSE', 'NORM USE GEN', 'WASTE PICKUP', 'SO-NU', 'CNON', '***USE NORM PROTOCOL***'),
                ('CHREGULAR01', 'REGULAR GEN', 'NORM SMITH', 'SO-RG', 'CBP', 'UNLOAD NORMALLY'),
            ]
            for idx, (p_num, gen, wtype, so, win, notes) in enumerate(sched_rows, start=1):
                conn.execute('''
                    INSERT INTO daily_schedule (
                        schedule_date, start_time, end_time, profile_number, load_count,
                        generator, waste_type, sales_order, routing_code, scheduler_initials,
                        special_notes, voc_level, order_index, is_pinned
                    ) VALUES (?, 'TBD', 'TBD', ?, 1, ?, ?, ?, ?, 'TP', ?, '0', ?, 0)
                ''', (sched_date, p_num, gen, wtype, so, win, notes, idx))
            conn.commit()

        res = self.client.get(f'/schedule?date={sched_date}')
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)

        # Print CSS must reveal .print-norm-protocol-note in @media print
        self.assertIn('.print-norm-protocol-note { display: block !important;', html)

        def get_row_html(profile_num):
            m = re.search(rf'<tr[^>]*data-profile="{re.escape(profile_num)}"[^>]*>.*?</tr>', html, re.S)
            self.assertIsNotNone(m, f'Row for {profile_num} not found in /schedule HTML')
            return m.group(0)

        # 1. CNON with blank notes -> gets print-only FOLLOW NORM PROTOCOL in Notes column
        row_blank = get_row_html('CHNORMBLANK')
        self.assertIn('data-is-norm="1"', row_blank)
        self.assertIn('<div class="print-norm-protocol-note">***FOLLOW NORM PROTOCOL***</div>', row_blank)

        # 2. CNON with other notes -> preserves existing note AND adds print-only FOLLOW NORM PROTOCOL
        row_pneu = get_row_html('CHNORMPNEU')
        self.assertIn('***PNEUMATIC***', row_pneu)
        self.assertIn('<div class="print-norm-protocol-note">***FOLLOW NORM PROTOCOL***</div>', row_pneu)

        # 3. CBP_NORM with blank notes -> gets NORM print badge AND print-only FOLLOW NORM PROTOCOL
        row_cbp_norm = get_row_html('CHNORMCBP')
        self.assertIn('data-is-norm="1"', row_cbp_norm)
        self.assertIn('>NORM</span>', row_cbp_norm)
        self.assertIn('<div class="print-norm-protocol-note">***FOLLOW NORM PROTOCOL***</div>', row_cbp_norm)

        # 4. CNON already containing FOLLOW NORM PROTOCOL -> must NOT duplicate
        row_exist = get_row_html('CHNORMEXIST')
        self.assertIn('***FOLLOW NORM PROTOCOL***', row_exist)
        self.assertNotIn('print-norm-protocol-note', row_exist)

        # 5. CNON already containing USE NORM PROTOCOL -> must NOT duplicate
        row_use = get_row_html('CHNORMUSE')
        self.assertIn('***USE NORM PROTOCOL***', row_use)
        self.assertNotIn('print-norm-protocol-note', row_use)

        # 6. Regular CBP load (even with requestor "NORM SMITH" & note "UNLOAD NORMALLY") -> NO NORM note
        row_reg = get_row_html('CHREGULAR01')
        self.assertIn('data-is-norm="0"', row_reg)
        self.assertNotIn('print-norm-protocol-note', row_reg)
        self.assertNotIn('FOLLOW NORM PROTOCOL', row_reg)

    def test_13_norm_profile_auto_fill_on_add_and_details_api(self):
        from database import get_db_connection
        norm_prof = 'CHnormAPI99'.upper()
        with closing(get_db_connection()) as conn:
            conn.execute('''
                INSERT OR REPLACE INTO profiles (
                    profile_number, generator, win_code, status, voc_percentage, waste_description, special_instructions
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ''', (norm_prof, 'NORM API GEN', 'CBP_NORM', 'ACTIVE', 0, 'NORM SOLIDS', ''))
            conn.commit()

        # 1. /api/get_profile_details auto-populates NORM protocol instructions for CBP_NORM
        res_api = self.client.get(f'/api/get_profile_details/{norm_prof}')
        self.assertEqual(res_api.status_code, 200)
        data = res_api.get_json()
        self.assertIn('FOLLOW NORM PROTOCOL', data.get('special_instructions', ''))

        # 2. /add_schedule with blank notes auto-adds NORM protocol note
        d1 = '2099-11-21'
        res_add1 = self.client.post('/add_schedule', data={
            'selected_dates': d1,
            'profile_number': norm_prof,
            'generator': 'NORM API GEN',
            'waste_type': 'WASTE PICKUP',
            'sales_order': 'SO-NA1',
            'routing_code': 'CBP_NORM',
            'scheduler_initials': 'TP',
            'special_notes': '',
            'load_count': 1
        })
        self.assertEqual(res_add1.status_code, 302)
        with closing(get_db_connection()) as conn:
            r1 = conn.execute(
                "SELECT special_notes FROM daily_schedule WHERE schedule_date = ? AND profile_number = ?",
                (d1, norm_prof)
            ).fetchone()
            self.assertIn('FOLLOW NORM PROTOCOL', r1['special_notes'])

        # 3. /add_schedule where user already typed ***USE NORM PROTOCOL*** -> does NOT double-prepend
        d2 = '2099-11-22'
        res_add2 = self.client.post('/add_schedule', data={
            'selected_dates': d2,
            'profile_number': norm_prof,
            'generator': 'NORM API GEN',
            'waste_type': 'WASTE PICKUP',
            'sales_order': 'SO-NA2',
            'routing_code': 'CBP_NORM',
            'scheduler_initials': 'TP',
            'special_notes': '***USE NORM PROTOCOL***',
            'load_count': 1
        })
        self.assertEqual(res_add2.status_code, 302)
        with closing(get_db_connection()) as conn:
            r2 = conn.execute(
                "SELECT special_notes FROM daily_schedule WHERE schedule_date = ? AND profile_number = ?",
                (d2, norm_prof)
            ).fetchone()
            self.assertEqual(r2['special_notes'], '***USE NORM PROTOCOL***')

    def test_14_print_so_pending_exempts_intercompany_and_drum_loads(self):
        from database import get_db_connection
        import re
        sched_date = '2099-11-25'
        with closing(get_db_connection()) as conn:
            conn.execute("DELETE FROM daily_schedule WHERE schedule_date = ?", (sched_date,))
            conn.executemany('''
                INSERT INTO daily_schedule (
                    schedule_date, profile_number, generator, waste_type,
                    sales_order, routing_code, voc_level, scheduler_initials,
                    special_notes, load_count, order_index
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', [
                (sched_date, 'CHBULKPEND', 'BULK PENDING GEN', 'WASTE PICKUP', 'SO PENDING', 'CBP', '0', 'TP', '', 2, 1),
                (sched_date, 'CHDRUMLOAD', 'CHES', 'WASTE PICKUP', 'SO PENDING', 'CBP', '0', 'TP', '80 DRUMS', 1, 2),
                (sched_date, 'BLCBPNONEB', 'CLEAN HARBORS ENV', 'WASTE PICKUP', 'SO PENDING', 'CBP', '0', 'TP', '', 6, 3),
            ])
            conn.commit()

        res = self.client.get(f'/schedule?date={sched_date}')
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)

        # Print rule exempts Drum loads (data-unit="DRUM") and Intercompany transfers (.blcb-row)
        self.assertIn('.so-pending-row:not([data-unit="DRUM"]):not(.blcb-row) { display: none !important; }', html)
        self.assertIn('id="blcbTransfersCard" class="card shadow-sm border-0 mb-4 bg-white overflow-hidden mt-3"', html)

        def get_row(prof):
            m = re.search(rf'<tr[^>]*data-profile="{re.escape(prof)}"[^>]*>', html, re.S)
            self.assertIsNotNone(m, f'Row for {prof} missing')
            return m.group(0)

        bulk_tr = get_row('CHBULKPEND')
        self.assertIn('so-pending-row', bulk_tr)
        self.assertIn('data-unit="U35"', bulk_tr)
        self.assertNotIn('blcb-row', bulk_tr)

        drum_tr = get_row('CHDRUMLOAD')
        self.assertIn('so-pending-row', drum_tr)
        self.assertIn('data-unit="DRUM"', drum_tr)

        blcb_tr = get_row('BLCBPNONEB')
        self.assertIn('so-pending-row', blcb_tr)
        self.assertIn('blcb-row', blcb_tr)

    def test_15_profile_details_include_wvi_flag(self):
        from database import get_db_connection
        test_prof = 'CHWVIEDIT99'
        with closing(get_db_connection()) as conn:
            conn.execute('''
                INSERT OR REPLACE INTO profiles (
                    profile_number, generator, win_code, status, voc_percentage,
                    physical_appearance, ph_range, color, flash_point, cyanide, sulfide,
                    free_liquids, ldr_required, federal_waste_code, state_waste_code,
                    dot_description, epa_id, lab_number, unloading_instructions,
                    verification_procedures, sample_procedures, special_instructions,
                    treatment_recipe, notes_revisions, drum_wvi_text, is_user_modified
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
            ''', (
                test_prof, 'WVI TEST GENERATOR', 'CSDU', 'ACTIVE', 120.0,
                'SLUDGE / FILTER CAKE', '7.0 - 9.2', 'BLACK', '165 F', '< 10 PPM', '15 PPM',
                'NO', 'YES - UTS', 'D018, F037', '222',
                'UN3077, HAZARDOUS WASTE SOLID, N.O.S., 9, PG III', 'CAD009114919', 'LAB-26-7788',
                'ROUTE DIRECTLY TO STU BAY 2', 'PID CHECK + H2S METER AT SCALE',
                '8 OZ VOC VIAL EVERY LOAD', 'HIGH VOC >= 50 PPMW - TARP SEALED ONLY',
                '12% PORTLAND CEMENT + 6% FERROUS SULFATE', 'Lab verified Nov 2026',
                'BLWVI-TEST: STAGE AREA 3 ROW B'
            ))
            conn.commit()

        # Default lookup (Yellow Entry path) must NOT pay WVI payload overhead
        res_default = self.client.get(f'/api/get_profile_details/{test_prof}')
        self.assertEqual(res_default.status_code, 200)
        default_data = res_default.get_json()
        self.assertNotIn('wvi', default_data)

        # Schedule Edit / WVI lookup with ?include_wvi=1 returns full merged WVI specs
        res_wvi = self.client.get(f'/api/get_profile_details/{test_prof}?include_wvi=1')
        self.assertEqual(res_wvi.status_code, 200)
        data = res_wvi.get_json()
        self.assertIn('wvi', data)
        wvi = data['wvi']
        self.assertTrue(wvi['has_wvi_record'])
        self.assertEqual(wvi['physical_appearance'], 'SLUDGE / FILTER CAKE')
        self.assertEqual(wvi['ph_range'], '7.0 - 9.2')
        self.assertEqual(wvi['color'], 'BLACK')
        self.assertEqual(wvi['flash_point'], '165 F')
        self.assertEqual(wvi['cyanide'], '< 10 PPM')
        self.assertEqual(wvi['sulfide'], '15 PPM')
        self.assertEqual(wvi['free_liquids'], 'NO')
        self.assertEqual(wvi['ldr_required'], 'YES - UTS')
        self.assertEqual(wvi['federal_waste_code'], 'D018, F037')
        self.assertEqual(wvi['state_waste_code'], '222')
        self.assertEqual(wvi['epa_id'], 'CAD009114919')
        self.assertEqual(wvi['lab_number'], 'LAB-26-7788')
        self.assertEqual(wvi['unloading_instructions'], 'ROUTE DIRECTLY TO STU BAY 2')
        self.assertEqual(wvi['verification_procedures'], 'PID CHECK + H2S METER AT SCALE')
        self.assertEqual(wvi['sample_procedures'], '8 OZ VOC VIAL EVERY LOAD')
        self.assertEqual(wvi['special_instructions'], 'HIGH VOC >= 50 PPMW - TARP SEALED ONLY')
        self.assertEqual(wvi['treatment_recipe'], '12% PORTLAND CEMENT + 6% FERROUS SULFATE')
        self.assertEqual(wvi['notes_revisions'], 'Lab verified Nov 2026')
        self.assertEqual(wvi['drum_wvi_text'], 'BLWVI-TEST: STAGE AREA 3 ROW B')
        self.assertEqual(wvi['master_profile_url'], f'/approvals/profiles?selected_profile={test_prof}')
        self.assertEqual(wvi['wvi_download_url'], f'/api/profile/{test_prof}/wvi')
        self.assertEqual(wvi['voc_ppm'], 120.0)
        self.assertFalse(wvi['voc_is_tbd'])

        # Canonical profiles.voc_percentage must override stale profile_wvi.voc_ppm (0.0) even when is_user_modified=0
        stale_prof = 'TEST-WVI-STALE-VOC'
        with closing(get_db_connection()) as conn:
            conn.execute('DELETE FROM profiles WHERE profile_number = ?', (stale_prof,))
            conn.execute('DELETE FROM profile_wvi WHERE profile = ?', (stale_prof,))
            conn.execute(
                'INSERT INTO profiles (profile_number, generator, win_code, status, voc_percentage, is_user_modified) VALUES (?, ?, ?, ?, ?, 0)',
                (stale_prof, 'STALE WVI GEN', 'CBP', 'ACTIVE', 63.0),
            )
            conn.execute(
                'INSERT INTO profile_wvi (profile, voc_ppm, physical_description) VALUES (?, ?, ?)',
                (stale_prof, 0.0, 'SOIL'),
            )
            conn.commit()
        stale_data = self.client.get(f'/api/get_profile_details/{stale_prof}?include_wvi=1').get_json()
        self.assertEqual(stale_data['wvi']['voc_ppm'], 63.0)
        self.assertFalse(stale_data['wvi']['voc_is_tbd'])

    def test_16_edit_modal_wvi_viewer_and_hover_pill_markup(self):
        resp = self.client.get(f'/schedule?date={self.TEST_DATE_1}')
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)

        # Upgraded modal container & Variant C1 tab/WVI controls
        self.assertIn('modal-dialog modal-lg modal-dialog-centered modal-dialog-scrollable edit-modal-dialog', html)
        self.assertIn('id="btnEditModalTabEdit"', html)
        self.assertIn('id="btnEditModalTabWvi"', html)
        self.assertIn('id="editModalPaneEdit"', html)
        self.assertIn('id="editModalPaneWvi"', html)
        self.assertIn('id="editModalHeaderMasterLink"', html)
        self.assertIn('id="editModalWviDownloadBtn"', html)
        self.assertNotIn('id="editModalWviMasterBtn"', html)
        self.assertIn('id="btnEditToggleUnscheduled"', html)
        self.assertIn('id="addFormMasterProfileLink"', html)

        # Hover-only WVI pill trigger on Schedule table rows
        self.assertIn('class="inline-edit-zone sched-wvi-pill d-print-none"', html)
        self.assertIn('openScheduleWviModal(this.closest(\'tr\'))', html)

        # All original Edit Load form IDs preserved for POST & copyEditLoadToForm compatibility
        for elem_id in (
            'editForm', 'edit_date', 'edit_profile', 'edit_count', 'edit_voc',
            'edit_est_tons', 'edit_generator', 'edit_waste', 'edit_sales',
            'edit_win', 'edit_initials', 'edit_notes', 'editScheduleLasAlert',
            'seriesCheckboxWrapper', 'applyToSeriesCheckbox', 'unscheduledForm', 'deleteForm'
        ):
            self.assertIn(f'id="{elem_id}"', html, f'Missing preserved element id="{elem_id}"')

    def test_17_edit_schedule_form_post_single_and_series(self):
        from database import get_db_connection
        with closing(get_db_connection()) as conn:
            conn.executemany('''
                INSERT OR REPLACE INTO profiles (
                    profile_number, generator, win_code, status, voc_percentage
                ) VALUES (?, ?, ?, 'ACTIVE', ?)
            ''', [
                ('CHTEST001', 'TEST GEN A', 'CBP', 12),
                ('CHTEST002', 'TEST GEN B', 'CBP', 0),
            ])
            conn.commit()

        # 1. Single load edit via POST /edit_schedule/<id>
        res_single = self.client.post(f'/edit_schedule/{self.single_id}', data={
            'schedule_date': self.TEST_DATE_1,
            'profile_number': 'CHTEST001',
            'load_count': '4',
            'generator': 'TEST GEN A',
            'waste_type': 'R. DELGADO',
            'sales_order': 'SO-551122',
            'routing_code': 'CBP',
            'voc_level': '12',
            'scheduler_initials': 'TP',
            'special_notes': 'TARP SEALED',
            'est_tons_per_load': '21.5',
        })
        self.assertEqual(res_single.status_code, 302)
        with closing(get_db_connection()) as conn:
            row = conn.execute(
                'SELECT load_count, generator, waste_type, sales_order, routing_code, voc_level, special_notes, est_tons_per_load FROM daily_schedule WHERE id = ?',
                (self.single_id,)
            ).fetchone()
            self.assertEqual(row['load_count'], 4)
            self.assertEqual(row['generator'], 'TEST GEN A')
            self.assertEqual(row['waste_type'], 'R. DELGADO')
            self.assertEqual(row['sales_order'], 'SO-551122')
            self.assertEqual(row['routing_code'], 'CBP')
            self.assertAlmostEqual(float(row['voc_level']), 12.0, places=2)
            self.assertEqual(row['special_notes'], 'TARP SEALED')
            self.assertAlmostEqual(row['est_tons_per_load'], 21.5, places=2)

        # 2. Multi-day series edit with apply_to_series=on
        res_series = self.client.post(f'/edit_schedule/{self.series_row_ids[0]}', data={
            'schedule_date': self.TEST_DATE_1,
            'profile_number': 'CHTEST002',
            'load_count': '5',
            'generator': 'TEST GEN B',
            'waste_type': 'K. MARTINEZ',
            'sales_order': 'SO-778899',
            'routing_code': 'CBP',
            'voc_level': '0',
            'scheduler_initials': 'LM',
            'special_notes': 'SERIES UPDATED',
            'est_tons_per_load': '19.25',
            'apply_to_series': 'on',
        })
        self.assertEqual(res_series.status_code, 302)
        with closing(get_db_connection()) as conn:
            rows = conn.execute(
                'SELECT sales_order, waste_type, special_notes FROM daily_schedule WHERE series_id = ? ORDER BY schedule_date ASC',
                (self.TEST_SERIES_ID,)
            ).fetchall()
            self.assertEqual(len(rows), 3)
            self.assertEqual([r['sales_order'] for r in rows], ['SO-778899'] * 3)
            self.assertEqual([r['waste_type'] for r in rows], ['K. MARTINEZ'] * 3)
            self.assertEqual([r['special_notes'] for r in rows], ['SERIES UPDATED'] * 3)


if __name__ == '__main__':
    unittest.main()
