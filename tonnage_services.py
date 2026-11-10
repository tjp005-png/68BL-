import os
import re
import json
import sqlite3
import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter
from datetime import datetime, date, timedelta
from io import BytesIO
from database import get_db_connection

SPECIAL_EST_TONS = {
    'SMF00431-0': 15.0,
    'CH533005B-SOL': 15.0,
    'CH1799110': 25.0,
    'CH2227496': 25.0,
    'CH3269198': 25.0,
    'CH583439B': 10.0,
    '13750-BDC0102BB': 10.0,
    'CH3250437': 10.0,
    'CH3303507': 10.0,
    'CH3094043': 5.0,
    'CH3270289': 15.0,
    'CH261702B1': 25.0,
    'CH3225173': 22.0
}

PURPLE_HEX = 'F26DEE'

def init_tonnage_budget_tables(conn=None):
    """Initializes tables and indexes for the Tonnage & Cap Space Tracker."""
    should_close = False
    if conn is None:
        conn = get_db_connection()
        should_close = True

    try:
        cursor = conn.cursor()
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS tonnage_budget_groups (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                group_code TEXT UNIQUE,
                group_name TEXT,
                bucket_category TEXT, -- 'BASE', 'LUIS', 'DRUM', 'FS', 'EVENT', 'BUFFER', 'MISC'
                budget_period TEXT DEFAULT 'MONTHLY', -- 'MONTHLY' or 'QUARTERLY'
                budget_tons REAL DEFAULT 0.0,
                display_order INTEGER DEFAULT 0
            )
        ''')

        cursor.execute('''
            CREATE TABLE IF NOT EXISTS tonnage_budget_profiles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                profile_number TEXT UNIQUE,
                group_code TEXT,
                customer_label TEXT,
                win_code_override TEXT,
                est_tons_per_load REAL DEFAULT 20.0,
                display_order INTEGER DEFAULT 0,
                FOREIGN KEY (group_code) REFERENCES tonnage_budget_groups (group_code)
            )
        ''')

        cursor.execute('''
            CREATE TABLE IF NOT EXISTS tonnage_cell_overrides (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                profile_number TEXT,
                date_str TEXT,
                override_tons REAL,
                notes TEXT,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(profile_number, date_str)
            )
        ''')

        cursor.execute('''
            CREATE TABLE IF NOT EXISTS tonnage_q4_config (
                config_key TEXT PRIMARY KEY,
                config_val REAL,
                description TEXT
            )
        ''')

        cursor.execute("CREATE INDEX IF NOT EXISTS idx_tb_prof_upper ON tonnage_budget_profiles (TRIM(UPPER(profile_number)))")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_tb_prof_group ON tonnage_budget_profiles (group_code)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_tb_group_cat ON tonnage_budget_groups (bucket_category)")

        # Populate defaults if empty
        row_cnt = cursor.execute("SELECT COUNT(*) FROM tonnage_budget_groups").fetchone()[0]
        if row_cnt == 0:
            cursor.execute("INSERT OR REPLACE INTO tonnage_q4_config VALUES ('annual_cap', 352100.0, 'Unit 35 2026 Annual Permit Cap')")
            cursor.execute("INSERT OR REPLACE INTO tonnage_q4_config VALUES ('q1_q3_actual', 300142.77, 'Total processed Unit 35 Q1-Q3')")
            cursor.execute("INSERT OR REPLACE INTO tonnage_q4_config VALUES ('q4_initial_cap_space', 51957.23, 'Remaining Q4 Cap Space (352100 - 300142.77)')")
            cursor.execute("INSERT OR IGNORE INTO tonnage_q4_config VALUES ('include_saturdays', 0.0, 'Whether 6-day Mon-Sat workweek is active (1) or 5-day Mon-Fri (0)')")
            _seed_from_excel_or_defaults(cursor)

        cursor.execute("INSERT OR IGNORE INTO tonnage_q4_config VALUES ('include_saturdays', 0.0, 'Whether 6-day Mon-Sat workweek is active (1) or 5-day Mon-Fri (0)')")
        conn.commit()
    finally:
        if should_close:
            conn.close()

def _seed_from_excel_or_defaults(cursor):
    """Seeds initial groups & profiles from the uploaded Excel file if found, otherwise sets base defaults."""
    seed_path = r'C:\Users\PEREIRT446445.CLEANHARBORS\.gemini\antigravity\brain\3cff1ab5-139a-4767-9454-766558141563\.user_uploaded\media_1792612489749_aa1c20e0.xlsx'
    if not os.path.exists(seed_path):
        return

    try:
        wb_v = openpyxl.load_workbook(seed_path, data_only=True)
        if 'Scheduling list (Oct)' not in wb_v.sheetnames:
            return
        ws = wb_v['Scheduling list (Oct)']

        groups = []
        profiles = []

        luis_pool = {
            'group_code': 'LUIS_POOL',
            'group_name': "Luis's Budget (E&P Shared Pool)",
            'bucket_category': 'LUIS',
            'budget_period': 'MONTHLY',
            'budget_tons': 3000.0,
            'display_order': 100
        }
        groups.append(luis_pool)

        drum_pool = {
            'group_code': 'HUB_DRUM_POOL',
            'group_name': 'Hub Drum Budget',
            'bucket_category': 'DRUM',
            'budget_period': 'MONTHLY',
            'budget_tons': 300.0,
            'display_order': 200
        }
        groups.append(drum_pool)

        fs_pool = {
            'group_code': 'FS_SK_HEPACO_POOL',
            'group_name': 'FS / SK / HEPACO / ETC Budget',
            'bucket_category': 'FS',
            'budget_period': 'MONTHLY',
            'budget_tons': 800.0,
            'display_order': 300
        }
        groups.append(fs_pool)

        buffer_pool = {
            'group_code': 'BUFFER_SHARED',
            'group_name': '"Buffer" for Dirt Shop, Carole\'s Naman Caltrans job, etc.',
            'bucket_category': 'BUFFER',
            'budget_period': 'QUARTERLY',
            'budget_tons': 1885.0,
            'display_order': 400
        }
        groups.append(buffer_pool)

        misc_pool = {
            'group_code': 'MISC_UNASSIGNED',
            'group_name': 'MISC / Unassigned Unit 35 Budget',
            'bucket_category': 'MISC',
            'budget_period': 'MONTHLY',
            'budget_tons': 0.0,
            'display_order': 999
        }
        groups.append(misc_pool)

        current_group = None
        current_category = 'BASE'
        current_customer_label = ''

        for r in range(2, 213):
            col_a = str(ws.cell(r, 1).value or '').strip()
            col_b = str(ws.cell(r, 2).value or '').strip()
            col_c = str(ws.cell(r, 3).value or '').strip()
            col_d = str(ws.cell(r, 4).value or '').strip()
            col_e = str(ws.cell(r, 5).value or '').strip()
            col_f = ws.cell(r, 6).value

            if col_b:
                current_customer_label = col_b

            if 'CUSTOMER BASE BUDGET' in col_b.upper():
                continue
            if "LUIS'S BUDGET" in col_b.upper() or col_e == 'Luis':
                current_category = 'LUIS'
                current_group = luis_pool
            elif 'HUB DRUM BUDGET' in col_b.upper():
                current_category = 'DRUM'
                current_group = drum_pool
            elif 'FS/SK/HEPACO' in col_b.upper() or (134 <= r <= 163):
                current_category = 'FS'
                current_group = fs_pool
            elif 'REMAINING TONNAGE FOR EVENTS' in col_b.upper() or (171 <= r <= 181):
                current_category = 'EVENT'
            elif ('BUFFER' in col_b.upper() and 'DIRT SHOP' in col_b.upper()) or (182 <= r <= 210):
                current_category = 'BUFFER'
            elif col_a == 'MISC' or 'BUDGET SOURCE UNKNOWN' in col_b.upper() or r >= 211:
                current_category = 'MISC'
                current_group = misc_pool

            if current_category == 'EVENT' and isinstance(col_f, (int, float)) and col_f > 0:
                g_name = col_b if col_b else (col_a if col_a else 'Event Group')
                g_code = re.sub(r'[^A-Z0-9]', '_', g_name.upper())[:30]
                current_group = {
                    'group_code': g_code,
                    'group_name': g_name,
                    'bucket_category': 'EVENT',
                    'budget_period': 'QUARTERLY',
                    'budget_tons': float(col_f),
                    'display_order': len(groups) + 1
                }
                groups.append(current_group)
            elif current_category == 'BUFFER' and isinstance(col_f, (int, float)) and col_f > 0 and 'DIRT SHOP' not in col_b.upper():
                g_name = col_b if col_b else (col_a if col_a else 'Buffer Group')
                g_code = re.sub(r'[^A-Z0-9]', '_', g_name.upper())[:30]
                current_group = {
                    'group_code': g_code,
                    'group_name': g_name,
                    'bucket_category': 'BUFFER',
                    'budget_period': 'QUARTERLY',
                    'budget_tons': float(col_f),
                    'display_order': len(groups) + 1
                }
                groups.append(current_group)
            elif current_category == 'BASE':
                if col_a:
                    g_name = col_b if col_b else col_a
                    b_tons = float(col_f) if isinstance(col_f, (int, float)) else 0.0
                    current_group = {
                        'group_code': col_a,
                        'group_name': g_name,
                        'bucket_category': 'BASE',
                        'budget_period': 'MONTHLY',
                        'budget_tons': b_tons,
                        'display_order': len(groups) + 1
                    }
                    groups.append(current_group)
                elif col_b and isinstance(col_f, (int, float)) and col_f > 0 and not col_c:
                    g_code = re.sub(r'[^A-Z0-9]', '_', col_b.upper())[:30]
                    current_group = {
                        'group_code': g_code,
                        'group_name': col_b,
                        'bucket_category': 'BASE',
                        'budget_period': 'MONTHLY',
                        'budget_tons': float(col_f),
                        'display_order': len(groups) + 1
                    }
                    groups.append(current_group)

            if col_c and col_c.upper() not in ['PROFILE_NO', 'PROFILE #', 'NONE', 'TOTAL']:
                norm_prof = col_c.upper().strip()
                est_multiplier = SPECIAL_EST_TONS.get(norm_prof, 20.0)
                profiles.append({
                    'profile_number': norm_prof,
                    'group_code': current_group['group_code'] if current_group else 'MISC_UNASSIGNED',
                    'customer_label': col_b if col_b else current_customer_label,
                    'win_code_override': col_d,
                    'est_tons_per_load': est_multiplier,
                    'row_num': r
                })

        for g in groups:
            cursor.execute('''
                INSERT OR REPLACE INTO tonnage_budget_groups (group_code, group_name, bucket_category, budget_period, budget_tons, display_order)
                VALUES (?, ?, ?, ?, ?, ?)
            ''', (g['group_code'], g['group_name'], g['bucket_category'], g['budget_period'], g['budget_tons'], g['display_order']))

        for p in profiles:
            cursor.execute('''
                INSERT OR REPLACE INTO tonnage_budget_profiles (profile_number, group_code, customer_label, win_code_override, est_tons_per_load, display_order)
                VALUES (?, ?, ?, ?, ?, ?)
            ''', (p['profile_number'], p['group_code'], p['customer_label'], p['win_code_override'], p['est_tons_per_load'], p['row_num']))
    except Exception as e:
        print(f"Warning: Failed to seed tonnage tables from Excel: {e}")

def get_month_dates(year_month):
    """Returns a sorted list of date strings (Monday to Friday) for the specified year_month (YYYY-MM)."""
    try:
        y, m = [int(x) for x in year_month.split('-')]
    except Exception:
        y, m = datetime.now().year, datetime.now().month

    start_date = date(y, m, 1)
    if m == 12:
        end_date = date(y + 1, 1, 1) - timedelta(days=1)
    else:
        end_date = date(y, m + 1, 1) - timedelta(days=1)

    dates = []
    curr = start_date
    while curr <= end_date:
        if curr.weekday() < 5:  # Monday through Friday
            dates.append(curr.isoformat())
        curr += timedelta(days=1)
    return dates

def get_month_matrix_data(year_month=None, include_carryover=True, search='', bucket_filter=''):
    """
    Computes the full monthly tonnage matrix, groups, profiles, cell states, carryover balances,
    unmapped profiles, and executive KPIs.
    """
    if not year_month:
        year_month = datetime.now().strftime('%Y-%m')

    conn = get_db_connection()
    try:
        init_tonnage_budget_tables(conn)
        today_str = datetime.now().strftime('%Y-%m-%d')
        month_dates = get_month_dates(year_month)

        # 1. Fetch all groups
        group_rows = conn.execute('''
            SELECT id, group_code, group_name, bucket_category, budget_period, budget_tons, display_order
            FROM tonnage_budget_groups
            ORDER BY display_order ASC, id ASC
        ''').fetchall()
        groups_by_code = {r['group_code']: dict(r) for r in group_rows}

        # 2. Fetch all mapped profiles
        prof_rows = conn.execute('''
            SELECT id, profile_number, group_code, customer_label, win_code_override, est_tons_per_load, display_order
            FROM tonnage_budget_profiles
            ORDER BY display_order ASC, id ASC
        ''').fetchall()
        profiles_by_num = {r['profile_number']: dict(r) for r in prof_rows}

        # 3. Fetch overrides for this month
        override_rows = conn.execute('''
            SELECT profile_number, date_str, override_tons, notes
            FROM tonnage_cell_overrides
            WHERE date_str LIKE ?
        ''', (f"{year_month}-%",)).fetchall()
        overrides_map = {}
        for r in override_rows:
            p = str(r['profile_number']).strip().upper()
            d = r['date_str']
            if p not in overrides_map: overrides_map[p] = {}
            overrides_map[p][d] = {'tons': float(r['override_tons']), 'notes': r['notes']}

        # 4. Fetch actual scale weights from truck_logs (Unit 35 and CCS STU)
        actual_query = '''
            SELECT TRIM(UPPER(t.profile_number)) as profile_number,
                   t.date_received,
                   SUM(CASE WHEN t.net_weight > 500 THEN t.net_weight / 2000.0 ELSE t.net_weight END) as total_tons,
                   COUNT(*) as truck_count
            FROM truck_logs t
            LEFT JOIN profiles p ON TRIM(UPPER(t.profile_number)) = TRIM(UPPER(p.profile_number))
            WHERE t.date_received LIKE ?
              AND UPPER(COALESCE(t.test_status, '')) NOT IN ('REJECTED', 'VOID', 'VOIDED')
              AND (
                  t.cell_location LIKE '35%'
                  OR UPPER(COALESCE(t.cell_location, '')) IN ('STU', 'CCS', 'CCSF', 'CCSM')
                  OR UPPER(COALESCE(p.win_code, '')) = 'CCS'
              )
            GROUP BY TRIM(UPPER(t.profile_number)), t.date_received
        '''
        actual_map = {}
        for r in conn.execute(actual_query, (f"{year_month}-%",)).fetchall():
            p = r['profile_number']
            d = r['date_received']
            if not p: continue
            if p not in actual_map: actual_map[p] = {}
            actual_map[p][d] = {'tons': round(r['total_tons'] or 0.0, 2), 'trucks': r['truck_count']}

        # 5. Fetch scheduled loads from daily_schedule
        sched_query = '''
            SELECT TRIM(UPPER(profile_number)) as profile_number,
                   schedule_date,
                   SUM(load_count) as loads
            FROM daily_schedule
            WHERE schedule_date LIKE ?
            GROUP BY TRIM(UPPER(profile_number)), schedule_date
        '''
        sched_map = {}
        for r in conn.execute(sched_query, (f"{year_month}-%",)).fetchall():
            p = r['profile_number']
            d = r['schedule_date']
            if not p: continue
            if p not in sched_map: sched_map[p] = {}
            sched_map[p][d] = r['loads'] or 0

        # 6. Fetch historical average tons per load across all truck_logs
        hist_query = '''
            SELECT TRIM(UPPER(profile_number)) as profile_number,
                   COUNT(*) as total_trucks,
                   SUM(CASE WHEN net_weight > 500 THEN net_weight / 2000.0 ELSE net_weight END) as sum_tons
            FROM truck_logs
            WHERE net_weight > 0
              AND UPPER(COALESCE(test_status, '')) NOT IN ('REJECTED', 'VOID', 'VOIDED')
            GROUP BY TRIM(UPPER(profile_number))
            HAVING COUNT(*) >= 2
        '''
        hist_avg_map = {}
        for r in conn.execute(hist_query).fetchall():
            if r['total_trucks'] > 0:
                hist_avg_map[r['profile_number']] = round(r['sum_tons'] / r['total_trucks'], 1)

        # 7. Auto-detect Unmapped Profiles (present in actual or scheduled this month, but not in tonnage_budget_profiles)
        active_prof_keys = set(actual_map.keys()) | set(sched_map.keys())
        unmapped_profs = []
        for prof in active_prof_keys:
            if not prof or prof in ['NONE', 'N/A', 'TOTAL', 'VOID / NOT ISSUED']:
                continue
            if prof not in profiles_by_num:
                # Retrieve generator from profiles table if possible
                gen_row = conn.execute("SELECT generator, win_code FROM profiles WHERE TRIM(UPPER(profile_number)) = ?", (prof,)).fetchone()
                gen_name = gen_row['generator'] if gen_row and gen_row['generator'] else 'Unassigned Generator'
                win_c = gen_row['win_code'] if gen_row and gen_row['win_code'] else 'CBP'
                unmapped_profs.append({
                    'id': None,
                    'profile_number': prof,
                    'group_code': 'MISC_UNASSIGNED',
                    'customer_label': gen_name,
                    'win_code_override': win_c,
                    'est_tons_per_load': 20.0,
                    'display_order': 9999,
                    'is_unmapped': True
                })

        # Group profiles under their parent groups
        group_profiles_dict = {code: [] for code in groups_by_code}
        for prof_dict in profiles_by_num.values():
            g_code = prof_dict.get('group_code') or 'MISC_UNASSIGNED'
            if g_code in group_profiles_dict:
                prof_dict['is_unmapped'] = False
                group_profiles_dict[g_code].append(prof_dict)
            else:
                prof_dict['is_unmapped'] = True
                group_profiles_dict['MISC_UNASSIGNED'].append(prof_dict)

        for u in unmapped_profs:
            group_profiles_dict['MISC_UNASSIGNED'].append(u)

        # 8. Compute Prior Month Carryover if requested
        prior_carryover_by_group = {}
        if include_carryover:
            try:
                y, m = [int(x) for x in year_month.split('-')]
                prior_dt = date(y, m, 1) - timedelta(days=1)
                prior_ym = prior_dt.strftime('%Y-%m')
                # If prior month is within Q4 (e.g. October for November), compute its balance
                if prior_ym.startswith('2026-10') or prior_ym.startswith('2026-11'):
                    prior_data = get_month_matrix_data(year_month=prior_ym, include_carryover=False)
                    for pg in prior_data.get('groups', []):
                        if pg.get('budget_period') == 'MONTHLY':
                            prior_carryover_by_group[pg['group_code']] = pg.get('budget_remaining', 0.0)
            except Exception as pe:
                print(f"Warning computing prior carryover: {pe}")

        # 9. Build Matrix Rows, Cell Values, and Totals
        rendered_groups = []
        daily_col_totals = {d: 0.0 for d in month_dates}
        daily_base_totals = {d: 0.0 for d in month_dates}
        daily_fs_totals = {d: 0.0 for d in month_dates}
        daily_event_totals = {d: 0.0 for d in month_dates}
        daily_buffer_totals = {d: 0.0 for d in month_dates}
        daily_misc_totals = {d: 0.0 for d in month_dates}

        search_term = (search or '').strip().upper()
        filter_cat = (bucket_filter or '').strip().upper()

        for g_code, g_info in groups_by_code.items():
            cat = g_info['bucket_category']
            if filter_cat and filter_cat != 'ALL' and cat != filter_cat:
                continue

            g_profs = group_profiles_dict.get(g_code, [])

            # Filter by search
            filtered_profs = []
            for p in g_profs:
                p_num = p['profile_number']
                c_lbl = p['customer_label'] or ''
                g_lbl = g_info['group_name'] or ''
                if search_term:
                    if search_term not in p_num and search_term not in c_lbl.upper() and search_term not in g_lbl.upper() and search_term not in g_code:
                        continue
                filtered_profs.append(p)

            # If search is active and group name doesn't match and no profiles match, skip
            if search_term and not filtered_profs and search_term not in g_info['group_name'].upper() and search_term not in g_code:
                continue

            profs_to_render = filtered_profs if search_term else g_profs

            g_month_actual_tons = 0.0
            g_month_sched_tons = 0.0
            g_month_total_tons = 0.0

            rendered_profs = []
            for p in profs_to_render:
                p_num = p['profile_number']
                est_multiplier = float(p.get('est_tons_per_load') or 20.0)
                hist_avg = hist_avg_map.get(p_num)
                is_divergent = False
                if hist_avg is not None and abs(hist_avg - est_multiplier) >= 3.0:
                    is_divergent = True

                p_cells = {}
                p_month_total = 0.0

                for d in month_dates:
                    is_past = (d < today_str)
                    has_override = (p_num in overrides_map and d in overrides_map[p_num])
                    cell_val = 0.0
                    is_purple = False
                    tooltip = ""

                    if has_override:
                        cell_val = overrides_map[p_num][d]['tons']
                        is_purple = is_past
                        tooltip = f"Manual Override: {cell_val:,.2f}t ({overrides_map[p_num][d].get('notes') or 'User set'})"
                    elif is_past:
                        # Confirmed Actual from truck_logs
                        act_entry = actual_map.get(p_num, {}).get(d)
                        if act_entry:
                            cell_val = act_entry['tons']
                            is_purple = True
                            tooltip = f"Confirmed Received: {cell_val:,.2f}t ({act_entry['trucks']} truck(s) weighed)"
                    else:
                        # Scheduled Estimate
                        loads = sched_map.get(p_num, {}).get(d, 0)
                        if loads > 0:
                            cell_val = round(loads * est_multiplier, 2)
                            tooltip = f"Scheduled Estimate: {loads} load(s) × {est_multiplier}t/load = {cell_val:,.2f}t"

                    p_cells[d] = {
                        'tons': cell_val,
                        'is_purple': is_purple,
                        'is_override': has_override,
                        'tooltip': tooltip,
                        'trucks': actual_map.get(p_num, {}).get(d, {}).get('trucks', 0) if is_past else 0,
                        'loads': sched_map.get(p_num, {}).get(d, 0) if not is_past else 0
                    }

                    p_month_total += cell_val
                    daily_col_totals[d] += cell_val

                    # Bin into category sums
                    if cat in ['BASE', 'LUIS', 'DRUM']:
                        daily_base_totals[d] += cell_val
                    elif cat == 'FS':
                        daily_fs_totals[d] += cell_val
                    elif cat == 'EVENT':
                        daily_event_totals[d] += cell_val
                    elif cat == 'BUFFER':
                        daily_buffer_totals[d] += cell_val
                    else:
                        daily_misc_totals[d] += cell_val

                p_copy = dict(p)
                p_copy['hist_avg'] = hist_avg
                p_copy['is_divergent'] = is_divergent
                p_copy['month_total'] = round(p_month_total, 2)
                p_copy['cells'] = p_cells
                rendered_profs.append(p_copy)

                g_month_total_tons += p_month_total

            # Compute group budget & carryover
            base_budget = float(g_info['budget_tons'] or 0.0)
            prior_carry = prior_carryover_by_group.get(g_code, 0.0) if include_carryover else 0.0
            effective_budget = round(base_budget + prior_carry, 2)
            rem_budget = round(effective_budget - g_month_total_tons, 2)

            rendered_groups.append({
                'group_code': g_code,
                'group_name': g_info['group_name'],
                'bucket_category': cat,
                'budget_period': g_info['budget_period'],
                'budget_tons': base_budget,
                'prior_carryover': prior_carry,
                'effective_budget': effective_budget,
                'month_total_tons': round(g_month_total_tons, 2),
                'budget_remaining': rem_budget,
                'is_over_budget': rem_budget < 0.0,
                'profiles': rendered_profs
            })

        # 10. Compute Cumulative Rows and True/False Balance Check
        cum_base = 0.0
        cum_fs = 0.0
        cum_event = 0.0
        cum_buffer = 0.0
        cum_misc = 0.0
        cum_total = 0.0

        cumulative_base_dict = {}
        cumulative_fs_dict = {}
        cumulative_event_dict = {}
        cumulative_buffer_dict = {}
        cumulative_misc_dict = {}
        cumulative_total_dict = {}
        balance_check_dict = {}

        for d in month_dates:
            d_total = daily_col_totals[d]
            cum_base += daily_base_totals[d]
            cum_fs += daily_fs_totals[d]
            cum_event += daily_event_totals[d]
            cum_buffer += daily_buffer_totals[d]
            cum_misc += daily_misc_totals[d]
            cum_total += d_total

            cumulative_base_dict[d] = round(cum_base, 2)
            cumulative_fs_dict[d] = round(cum_fs, 2)
            cumulative_event_dict[d] = round(cum_event, 2)
            cumulative_buffer_dict[d] = round(cum_buffer, 2)
            cumulative_misc_dict[d] = round(cum_misc, 2)
            cumulative_total_dict[d] = round(cum_total, 2)

            check_sum = round(cum_base + cum_fs + cum_event + cum_buffer + cum_misc, 2)
            balance_check_dict[d] = (abs(check_sum - round(cum_total, 2)) < 0.05)

        # 11. Compute Executive Q4 KPIs
        annual_cap = 352100.0
        q1_q3_actual = 300142.77
        q4_initial_cap = 51957.23
        try:
            for c_row in conn.execute("SELECT config_key, config_val FROM tonnage_q4_config").fetchall():
                ck = c_row['config_key'] if hasattr(c_row, 'keys') else c_row[0]
                cv = float(c_row['config_val'] if hasattr(c_row, 'keys') else c_row[1])
                if ck == 'annual_cap': annual_cap = cv
                elif ck == 'q1_q3_actual': q1_q3_actual = cv
                elif ck == 'q4_initial_cap_space': q4_initial_cap = cv
        except Exception:
            pass
        month_grand_total = round(sum(daily_col_totals.values()), 2)
        q4_cap_space_remaining = round(q4_initial_cap - month_grand_total, 2)

        # Category-level remaining totals
        base_pool_rem = round(sum(g['budget_remaining'] for g in rendered_groups if g['bucket_category'] == 'BASE'), 2)
        luis_pool_rem = round(sum(g['budget_remaining'] for g in rendered_groups if g['bucket_category'] == 'LUIS'), 2)
        fs_pool_rem = round(sum(g['budget_remaining'] for g in rendered_groups if g['bucket_category'] == 'FS'), 2)
        event_pool_rem = round(sum(g['budget_remaining'] for g in rendered_groups if g['bucket_category'] == 'EVENT'), 2)
        buffer_pool_rem = round(sum(g['budget_remaining'] for g in rendered_groups if g['bucket_category'] == 'BUFFER'), 2)

        return {
            'success': True,
            'year_month': year_month,
            'today_str': today_str,
            'dates': month_dates,
            'groups': rendered_groups,
            'summary': {
                'daily_totals': {d: round(daily_col_totals[d], 2) for d in month_dates},
                'cumulative_base': cumulative_base_dict,
                'cumulative_fs': cumulative_fs_dict,
                'cumulative_event': cumulative_event_dict,
                'cumulative_buffer': cumulative_buffer_dict,
                'cumulative_misc': cumulative_misc_dict,
                'cumulative_total': cumulative_total_dict,
                'balance_checks': balance_check_dict
            },
            'kpis': {
                'annual_cap': annual_cap,
                'q1_q3_actual': q1_q3_actual,
                'q4_initial_cap_space': q4_initial_cap,
                'month_grand_total': month_grand_total,
                'q4_cap_space_remaining': q4_cap_space_remaining,
                'base_pool_remaining': base_pool_rem,
                'luis_pool_remaining': luis_pool_rem,
                'fs_pool_remaining': fs_pool_rem,
                'event_pool_remaining': event_pool_rem,
                'buffer_pool_remaining': buffer_pool_rem,
                'unassigned_count': len(unmapped_profs)
            }
        }
    finally:
        conn.close()

def get_profile_budget_status(profile_number, requested_loads=1):
    """
    Checks the real-time budget status of a profile for the Add Load form and duplicate check API.
    Returns:
        group_name, group_code, bucket_category, budget_remaining, est_tons_for_load, is_over_budget, warning_message
    """
    if not profile_number:
        return None

    clean_p = str(profile_number).strip().upper()
    conn = get_db_connection()
    try:
        init_tonnage_budget_tables(conn)
        row = conn.execute('''
            SELECT p.profile_number, p.group_code, p.customer_label, p.est_tons_per_load,
                   g.group_name, g.bucket_category, g.budget_tons, g.budget_period
            FROM tonnage_budget_profiles p
            LEFT JOIN tonnage_budget_groups g ON p.group_code = g.group_code
            WHERE TRIM(UPPER(p.profile_number)) = ?
        ''', (clean_p,)).fetchone()

        if not row:
            return {
                'is_tracked': False,
                'profile_number': clean_p,
                'group_name': 'MISC / Unassigned',
                'bucket_category': 'MISC',
                'est_tons_per_load': 20.0,
                'est_tons_for_load': requested_loads * 20.0,
                'budget_remaining': 0.0,
                'is_over_budget': False,
                'warning_message': None
            }

        est_t = float(row['est_tons_per_load'] or 20.0)
        est_load_tons = float(requested_loads or 1) * est_t

        # Quick check of group's current month remaining
        curr_ym = datetime.now().strftime('%Y-%m')
        matrix = get_month_matrix_data(year_month=curr_ym, include_carryover=True)
        g_data = next((g for g in matrix.get('groups', []) if g['group_code'] == row['group_code']), None)

        curr_rem = g_data.get('budget_remaining', 0.0) if g_data else float(row['budget_tons'] or 0.0)
        new_rem = round(curr_rem - est_load_tons, 2)
        is_over = new_rem < 0.0

        warn_msg = None
        if curr_rem < 0.0:
            warn_msg = f"⚠️ Budget Alert: {row['group_name']} is currently over budget by {abs(curr_rem):,.1f} tons (Remaining: {curr_rem:,.1f}t). Adding {est_load_tons:,.1f}t will bring balance to {new_rem:,.1f}t."
        elif new_rem < 0.0:
            warn_msg = f"⚠️ Budget Alert: {row['group_name']} has only {curr_rem:,.1f} tons remaining. Adding {est_load_tons:,.1f}t will exceed allotment by {abs(new_rem):,.1f} tons."
        elif curr_rem <= 50.0:
            warn_msg = f"ℹ️ Budget Notice: {row['group_name']} is running low on budget ({curr_rem:,.1f}t left)."

        return {
            'is_tracked': True,
            'profile_number': clean_p,
            'group_code': row['group_code'],
            'group_name': row['group_name'],
            'bucket_category': row['bucket_category'],
            'est_tons_per_load': est_t,
            'est_tons_for_load': est_load_tons,
            'budget_remaining': curr_rem,
            'new_remaining': new_rem,
            'is_over_budget': is_over,
            'warning_message': warn_msg
        }
    finally:
        conn.close()

def update_profile_tonnage_config(profile_number, est_tons_per_load=None, group_code=None, customer_label=None):
    """Updates a profile's est_tons_per_load, budget group assignment, or customer label."""
    if not profile_number:
        return {'success': False, 'error': 'Profile number is required'}

    clean_p = str(profile_number).strip().upper()
    conn = get_db_connection()
    try:
        init_tonnage_budget_tables(conn)
        existing = conn.execute("SELECT id FROM tonnage_budget_profiles WHERE TRIM(UPPER(profile_number)) = ?", (clean_p,)).fetchone()

        if existing:
            updates = []
            params = []
            if est_tons_per_load is not None:
                updates.append("est_tons_per_load = ?")
                params.append(float(est_tons_per_load))
            if group_code is not None:
                updates.append("group_code = ?")
                params.append(group_code)
            if customer_label is not None:
                updates.append("customer_label = ?")
                params.append(customer_label)

            if updates:
                params.append(clean_p)
                conn.execute(f"UPDATE tonnage_budget_profiles SET {', '.join(updates)} WHERE TRIM(UPPER(profile_number)) = ?", params)
        else:
            g_code = group_code or 'MISC_UNASSIGNED'
            c_lbl = customer_label or clean_p
            e_tons = float(est_tons_per_load) if est_tons_per_load is not None else 20.0
            conn.execute('''
                INSERT INTO tonnage_budget_profiles (profile_number, group_code, customer_label, win_code_override, est_tons_per_load, display_order)
                VALUES (?, ?, ?, 'CBP', ?, 9999)
            ''', (clean_p, g_code, c_lbl, e_tons))

        conn.commit()
        return {'success': True, 'profile_number': clean_p}
    finally:
        conn.close()

def set_cell_override(profile_number, date_str, override_tons, notes=''):
    """Sets a manual tonnage override for a specific profile and date."""
    if not profile_number or not date_str:
        return {'success': False, 'error': 'Missing profile or date'}

    clean_p = str(profile_number).strip().upper()
    conn = get_db_connection()
    try:
        init_tonnage_budget_tables(conn)
        if override_tons is None or str(override_tons).strip() == '':
            conn.execute("DELETE FROM tonnage_cell_overrides WHERE TRIM(UPPER(profile_number)) = ? AND date_str = ?", (clean_p, date_str))
        else:
            val = float(override_tons)
            conn.execute('''
                INSERT INTO tonnage_cell_overrides (profile_number, date_str, override_tons, notes, updated_at)
                VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(profile_number, date_str) DO UPDATE SET
                    override_tons = excluded.override_tons,
                    notes = excluded.notes,
                    updated_at = CURRENT_TIMESTAMP
            ''', (clean_p, date_str, val, notes))
        conn.commit()
        return {'success': True, 'profile_number': clean_p, 'date_str': date_str}
    finally:
        conn.close()

def export_tonnage_excel(year_month=None, include_carryover=True):
    """
    Builds a multi-tab Excel workbook replicating the layout of the Unit 35 Tonnage Sheet,
    including Purple cell highlights (#F26DEE), customer budget rollups, daily totals, and formulas.
    """
    matrix_data = get_month_matrix_data(year_month=year_month, include_carryover=include_carryover)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = f"Scheduling list ({year_month})"

    dates = matrix_data['dates']
    groups = matrix_data['groups']
    summary = matrix_data['summary']

    # Fills & Fonts
    header_fill = PatternFill(start_color="00126B", end_color="00126B", fill_type="solid")
    header_font = Font(name="Arial", size=10, bold=True, color="FFFFFF")
    purple_fill = PatternFill(start_color=f"FF{PURPLE_HEX}", end_color=f"FF{PURPLE_HEX}", fill_type="solid")
    group_header_fill = PatternFill(start_color="F2F4F7", end_color="F2F4F7", fill_type="solid")
    group_header_font = Font(name="Arial", size=10, bold=True)
    summary_fill = PatternFill(start_color="FFF2CC", end_color="FFF2CC", fill_type="solid")
    summary_font = Font(name="Arial", size=10, bold=True)
    thin_border = Border(
        left=Side(style='thin', color='D0D5DD'),
        right=Side(style='thin', color='D0D5DD'),
        top=Side(style='thin', color='D0D5DD'),
        bottom=Side(style='thin', color='D0D5DD')
    )

    # 1. Header Row
    headers = ['Group ID', 'Customer / Pool Name', 'Profile #', 'WIN', 'Bucket', 'Est. t/Load', 'Budgeted Tons', 'Budget Remaining'] + dates
    ws.append(headers)
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    curr_row = 2
    for g in groups:
        # Group Header Row
        g_row_vals = [
            g['group_code'],
            g['group_name'],
            f"({len(g['profiles'])} profiles)",
            '',
            g['bucket_category'],
            '',
            g['budget_tons'],
            g['budget_remaining']
        ] + [''] * len(dates)
        ws.append(g_row_vals)

        for col_idx in range(1, len(headers) + 1):
            cell = ws.cell(row=curr_row, column=col_idx)
            cell.fill = group_header_fill
            cell.font = group_header_font
            cell.border = thin_border
            if col_idx in [7, 8]:
                cell.number_format = '#,##0.00'
        curr_row += 1

        # Profile Rows
        for p in g['profiles']:
            p_cells = p['cells']
            p_row_vals = [
                '',
                p['customer_label'],
                p['profile_number'],
                p.get('win_code_override') or 'CBP',
                g['bucket_category'],
                p['est_tons_per_load'],
                '',
                ''
            ]
            for d in dates:
                c_data = p_cells.get(d, {})
                t_val = c_data.get('tons') or 0.0
                p_row_vals.append(t_val if t_val > 0 else '')

            ws.append(p_row_vals)

            for col_idx in range(1, len(headers) + 1):
                cell = ws.cell(row=curr_row, column=col_idx)
                cell.border = thin_border
                cell.font = Font(name="Arial", size=9)

                if col_idx >= 9:
                    d_str = dates[col_idx - 9]
                    c_info = p_cells.get(d_str, {})
                    if c_info.get('is_purple') and c_info.get('tons', 0) > 0:
                        cell.fill = purple_fill
                    if isinstance(cell.value, (int, float)):
                        cell.number_format = '#,##0.00'
            curr_row += 1

    # Empty spacer
    ws.append([])
    curr_row += 1

    # Daily Summary Rows
    summary_rows = [
        ('Actual Daily Tonnage', summary['daily_totals']),
        ('Cumulative Base Tonnage', summary['cumulative_base']),
        ('Cumulative FS Budget Tonnage', summary['cumulative_fs']),
        ('Cumulative Event Tonnage', summary['cumulative_event']),
        ('Cumulative Buffer Tonnage', summary['cumulative_buffer']),
        ('Cumulative Misc Tonnage', summary['cumulative_misc']),
        ('Cumulative Total Tonnage', summary['cumulative_total']),
        ('Balance Verification (True)', summary['balance_checks'])
    ]

    for label, val_map in summary_rows:
        row_vals = ['', label, '', '', '', '', '', '']
        for d in dates:
            v = val_map.get(d)
            row_vals.append(v)
        ws.append(row_vals)

        for col_idx in range(1, len(headers) + 1):
            cell = ws.cell(row=curr_row, column=col_idx)
            cell.fill = summary_fill
            cell.font = summary_font
            cell.border = thin_border
            if col_idx >= 9 and isinstance(cell.value, (int, float)):
                cell.number_format = '#,##0.00'
        curr_row += 1

    # Auto-adjust column widths
    for col in ws.columns:
        col_letter = get_column_letter(col[0].column)
        max_len = max(len(str(cell.value or '')) for cell in col[:30])
        ws.column_dimensions[col_letter].width = max(max_len + 3, 11)
    ws.column_dimensions['A'].width = 16
    ws.column_dimensions['B'].width = 32
    ws.column_dimensions['C'].width = 18

    output = BytesIO()
    wb.save(output)
    output.seek(0)
    return output


DEFAULT_TONNAGE_REPORT_PATH = r'I:\Buttonwillow\VOCs and TONNAGE  by YEAR\2026VOC\BUTTONWILLOW 2026 Tonnage Report.xlsx'

def sync_tonnage_from_excel_report(report_path=None, conn=None):
    """
    Synchronizes facility permit baseline actuals and daily STU drum transfer tonnage
    from the official BUTTONWILLOW Tonnage Report Excel workbook.

    Updates:
      - tonnage_q4_config:
          'annual_cap' -> 352,100.00 (from sheet)
          'q1_q3_actual' -> sum of Q1-Q3 Total Tonnage to 35 (300,142.77)
          'q4_initial_cap_space' -> annual_cap - q1_q3_actual (51,957.23)
          'last_report_sync' -> timestamp & sync summary
      - vpi_disposal_log:
          Inserts all daily STU drum tonnage rows across all monthly sheets (e.g. 565.41t in Oct, 46.38t in Nov)
          tagged with batch_id 'TONNAGE-REPORT-2026' and vpi_filename 'BUTTONWILLOW 2026 Tonnage Report.xlsx'.
    """
    if not report_path:
        report_path = DEFAULT_TONNAGE_REPORT_PATH

    if not os.path.exists(report_path):
        raise FileNotFoundError(f"Tonnage report file not found at: {report_path}")

    wb = openpyxl.load_workbook(report_path, data_only=True)

    # 1. Inspect '2026 Year to Date'
    ytd_sheet_name = '2026 Year to Date'
    if ytd_sheet_name not in wb.sheetnames:
        # Fallback to any sheet with 'Year to Date'
        candidates = [s for s in wb.sheetnames if 'year to date' in s.lower()]
        if not candidates:
            raise ValueError(f"Could not find '2026 Year to Date' sheet in {report_path}")
        ytd_sheet_name = candidates[0]

    ws_ytd = wb[ytd_sheet_name]
    ytd_rows = list(ws_ytd.iter_rows(values_only=True))

    annual_cap = 352100.0
    report_total_processed = 0.0
    report_subtotal_remaining = 0.0

    # Locate cap and reported totals if present in table annotations
    for r in ytd_rows:
        num_candidates = [c for c in r if isinstance(c, (int, float))]
        for cell in r:
            if isinstance(cell, str):
                clower = cell.strip().lower()
                if 'total capacity 35' in clower:
                    val = r[8] if len(r) > 8 and isinstance(r[8], (int, float)) else (num_candidates[-1] if num_candidates else None)
                    if val is not None: annual_cap = float(val)
                elif 'total processed 35' in clower:
                    val = r[8] if len(r) > 8 and isinstance(r[8], (int, float)) else (num_candidates[-1] if num_candidates else None)
                    if val is not None: report_total_processed = float(val)
                elif 'subtotal remaining tonnage' in clower or 'total remaining tonnage' in clower:
                    val = r[8] if len(r) > 8 and isinstance(r[8], (int, float)) else (num_candidates[-1] if num_candidates else None)
                    if val is not None and report_subtotal_remaining == 0.0: report_subtotal_remaining = float(val)

    # Monthly breakdown from YTD sheet
    q1_q3_actual = 0.0
    q1_q3_direct = 0.0
    q1_q3_stu = 0.0
    q1_q3_months = ['JAN', 'FEB', 'MAR', 'APRIL', 'APR', 'MAY', 'JUNE', 'JUN', 'JULY', 'JUL', 'AUGUST', 'AUG', 'SEPT', 'SEP']

    for r in ytd_rows[3:]:
        if not r or r[0] is None:
            continue
        m_label = str(r[0]).strip().upper()
        if m_label == 'TOTAL TO DATE' or m_label == 'TOTALS':
            break
        if any(m_label == qm or m_label.startswith(qm) for qm in q1_q3_months):
            direct_t = float(r[1] or 0.0) if len(r) > 1 and r[1] is not None else 0.0
            stu_t = float(r[2] or 0.0) if len(r) > 2 and r[2] is not None else 0.0
            tot_t = float(r[3] or 0.0) if len(r) > 3 and r[3] is not None else (direct_t + stu_t)
            q1_q3_direct += direct_t
            q1_q3_stu += stu_t
            q1_q3_actual += tot_t

    q1_q3_actual = round(q1_q3_actual, 2)
    q4_initial_cap = round(annual_cap - q1_q3_actual, 2)

    # 2. Extract daily STU drum transfers from monthly sheets
    monthly_sheet_keys = ['JAN', 'FEB', 'MAR', 'APR', 'MAY', 'JUN', 'JUL', 'AUG', 'SEP', 'OCT', 'NOV', 'DEC']
    stu_records = []
    monthly_stu_totals = {}
    now_iso = datetime.now().isoformat()
    filename_base = os.path.basename(report_path)

    for ms_name in monthly_sheet_keys:
        if ms_name not in wb.sheetnames:
            continue
        ws_m = wb[ms_name]
        m_rows = list(ws_m.iter_rows(values_only=True))
        m_stu_sum = 0.0

        for r in m_rows[3:]:
            if not r or r[0] is None:
                continue
            date_cell = r[0]
            if str(date_cell).strip().upper() == 'TOTALS':
                break

            if isinstance(date_cell, datetime):
                d_str = date_cell.strftime('%Y-%m-%d')
            else:
                d_str = str(date_cell).strip()[:10]

            # Validate date format YYYY-MM-DD
            if len(d_str) == 10 and d_str[4] == '-' and d_str[7] == '-':
                stu_tons = float(r[2] or 0.0) if len(r) > 2 and r[2] is not None else 0.0
                if stu_tons > 0:
                    stu_tons = round(stu_tons, 2)
                    m_stu_sum += stu_tons
                    stu_records.append((
                        f'TONNAGE-REPORT-2026',
                        f'STU-DRUMS-{d_str}',
                        d_str,
                        now_iso,
                        'STU-DRUMS',
                        '2026-TONNAGE-REPORT',
                        'STU-DISPOSAL',
                        'STU Drum Transfer to 35',
                        'DRUM',
                        round(stu_tons * 2000.0, 2),
                        stu_tons,
                        0.0,
                        0.0,
                        'STU',
                        filename_base
                    ))

        monthly_stu_totals[ms_name] = round(m_stu_sum, 2)

    # 3. Persist to Database
    should_close = False
    if conn is None:
        from database import get_db_connection
        conn = get_db_connection()
        should_close = True

    try:
        # Update tonnage_q4_config
        conn.execute("INSERT OR REPLACE INTO tonnage_q4_config (config_key, config_val, description) VALUES ('annual_cap', ?, 'Unit 35 2026 Annual Permit Cap')", (annual_cap,))
        conn.execute("INSERT OR REPLACE INTO tonnage_q4_config (config_key, config_val, description) VALUES ('q1_q3_actual', ?, 'Total processed Unit 35 Q1-Q3')", (q1_q3_actual,))
        conn.execute("INSERT OR REPLACE INTO tonnage_q4_config (config_key, config_val, description) VALUES ('q4_initial_cap_space', ?, 'Remaining Q4 Cap Space')", (q4_initial_cap,))
        conn.execute("INSERT OR REPLACE INTO tonnage_q4_config (config_key, config_val, description) VALUES ('last_report_sync', 1.0, ?)", (f"Synced from {filename_base} on {now_iso}",))

        # Replace prior report records in vpi_disposal_log
        conn.execute('''
            DELETE FROM vpi_disposal_log
            WHERE vpi_filename = ?
               OR batch_id = 'TONNAGE-REPORT-2026'
               OR track_no LIKE 'STU-DRUMS-%'
        ''', (filename_base,))

        if stu_records:
            conn.executemany('''
                INSERT OR REPLACE INTO vpi_disposal_log (
                    batch_id, track_no, processed_date, upload_timestamp,
                    inb_prof, manifest, job_id, process_type,
                    item_category, weight_lbs, weight_tons, voc_ppm,
                    voc_weight_product, last_location, vpi_filename
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', stu_records)

        conn.commit()
    finally:
        if should_close:
            conn.close()

    # 4. Socket broadcast notification
    try:
        from shared_state import socketio
        if socketio:
            socketio.emit('truck_update', {
                'date': date.today().isoformat(),
                'action': 'tonnage_report_synced',
                'q1_q3_actual': q1_q3_actual,
                'q4_initial_cap_space': q4_initial_cap,
                'drum_records_count': len(stu_records)
            })
    except Exception:
        pass

    total_stu_tons = round(sum(r[10] for r in stu_records), 2)
    return {
        'success': True,
        'report_filename': filename_base,
        'report_path': report_path,
        'annual_cap': annual_cap,
        'q1_q3_actual': q1_q3_actual,
        'q1_q3_direct': round(q1_q3_direct, 2),
        'q1_q3_stu': round(q1_q3_stu, 2),
        'q4_initial_cap_space': q4_initial_cap,
        'total_stu_records': len(stu_records),
        'total_stu_tons': total_stu_tons,
        'monthly_stu_totals': monthly_stu_totals,
        'report_total_processed_35': report_total_processed or round(q1_q3_actual + sum(monthly_stu_totals.get(m, 0.0) for m in ['OCT', 'NOV', 'DEC']), 2),
        'report_subtotal_remaining_35': report_subtotal_remaining or round(annual_cap - (report_total_processed or (q1_q3_actual + sum(monthly_stu_totals.get(m, 0.0) for m in ['OCT', 'NOV', 'DEC']))), 2),
        'synced_at': now_iso
    }


def auto_sync_tonnage_report_if_modified(report_path=None, conn=None):
    """
    Checks the file modification timestamp (mtime) of the official 2026 Tonnage Report.
    If the file has been modified since the last recorded sync (or has never been synced),
    automatically executes sync_tonnage_from_excel_report() and persists the new mtime in
    tonnage_q4_config ('last_report_mtime').
    """
    if not report_path:
        report_path = DEFAULT_TONNAGE_REPORT_PATH
    if not os.path.exists(report_path):
        return {'synced': False, 'reason': f'File not found: {report_path}'}

    try:
        current_mtime = str(int(os.path.getmtime(report_path)))
    except Exception as me:
        return {'synced': False, 'reason': f'Error reading mtime: {me}'}

    close_after = False
    if conn is None:
        from database import get_db_connection
        conn = get_db_connection()
        close_after = True

    try:
        row = conn.execute("SELECT config_value FROM tonnage_q4_config WHERE config_key = 'last_report_mtime'").fetchone()
        last_mtime = row[0] if row else None

        if last_mtime == current_mtime:
            return {'synced': False, 'reason': 'up_to_date', 'mtime': current_mtime}

        result = sync_tonnage_from_excel_report(report_path=report_path, conn=conn)
        conn.execute('''
            INSERT OR REPLACE INTO tonnage_q4_config (config_key, config_value, updated_at)
            VALUES ('last_report_mtime', ?, CURRENT_TIMESTAMP)
        ''', (current_mtime,))
        conn.commit()
        result['synced'] = True
        return result
    except Exception as ex:
        return {'synced': False, 'reason': f'Error during sync: {ex}'}
    finally:
        if close_after and conn:
            conn.close()
