import uuid
from flask import Blueprint, render_template, request, redirect, url_for, jsonify, send_file
from datetime import date, datetime, timedelta

import time
import re
from contextlib import closing

# Import your database helper and utility functions
from database import get_db_connection 
from schedule_utils import calculate_las_status, calculate_las_tags, clean_display_notes, classify_schedule_load, sort_standard_schedule_loads, get_profile_historical_tonnage_map

# Create the Blueprint
schedule_bp = Blueprint('schedule_bp', __name__)

# Import shared multi-user sync tracker and socketio
from shared_state import SCHEDULE_UPDATES, socketio



# ---------------------------------------------------------
# SCHEDULE ROUTES
# ---------------------------------------------------------

@schedule_bp.route('/schedule')
def schedule_portal():
    """Render the daily schedule board for a given date.

    Joins daily_schedule with profiles and waste_acceptance_log in a single
    query so that WA-overridden expiration dates and statuses are applied
    without additional per-row lookups.
    """
    selected_date = request.args.get('date', date.today().isoformat())
    with closing(get_db_connection()) as conn:
        # Single query joins profile and WA log so WA status overrides MASTERPROFILE data.
        daily_loads_raw = conn.execute('''
            SELECT ds.*, 
                   COALESCE(NULLIF(TRIM(w.expiration_date), ''), p.expiration_date) AS expiration_date, 
                   CASE 
 
                       WHEN p.is_user_modified = 1 AND p.status IN ('S', 'PENDING', 'NOT APPROVED') THEN p.status
 
                       WHEN p.is_user_modified = 1 AND p.status = 'EXPIRED' THEN 'INACTIVE'
 
                       WHEN w.status IN ('Approved (Pending LAS)', 'Approved - Pending LAS', 'Pending LAS') THEN 'S'
                       WHEN w.status IN ('Approved', 'Approved (Active)', 'Recertified', 'Complete', 'Released', 'ACTIVE') THEN 'ACTIVE'
 
                       WHEN w.status IN ('Expired', 'Needs Review', 'Rejected', 'INACTIVE') THEN 'INACTIVE'
 
                       WHEN TRIM(UPPER(COALESCE(p.status, ''))) IN ('A', 'ACTIVE') THEN 'ACTIVE'
 
                       ELSE p.status 
 
                   END AS profile_status, 
                   p.special_handling,
                   p.voc_percentage AS profile_voc_percentage,
                   p.est_tons_per_load AS profile_est_tons_per_load
            FROM daily_schedule ds
            LEFT JOIN (
                SELECT TRIM(UPPER(profile_number)) AS norm_prof, expiration_date, status, special_handling, voc_percentage, is_user_modified, est_tons_per_load

                FROM profiles
                WHERE rowid IN (SELECT MAX(rowid) FROM profiles GROUP BY TRIM(UPPER(profile_number)))
            ) p ON TRIM(UPPER(ds.profile_number)) = p.norm_prof
            LEFT JOIN (
                SELECT TRIM(UPPER(profile_number)) AS norm_prof, expiration_date, status
                FROM waste_acceptance_log
                WHERE COALESCE(is_archived, 0) = 0
                  AND id IN (
                      SELECT MAX(id) FROM waste_acceptance_log 
                      WHERE COALESCE(is_archived, 0) = 0 
                      GROUP BY TRIM(UPPER(profile_number))
                  )
            ) w ON TRIM(UPPER(ds.profile_number)) = w.norm_prof
            WHERE ds.schedule_date = ? 
            ORDER BY ds.order_index ASC, ds.id ASC
        ''', (selected_date,)).fetchall()
        
        # Fetch received loads & net tonnage from truck_logs for selected_date
        received_rows = conn.execute('''
            SELECT t.id,
                   TRIM(UPPER(t.profile_number)) as norm_prof,
                   TRIM(UPPER(COALESCE(t.sales_order, ''))) as norm_so,
                   t.manifest_number,
                   t.load_number,
                   t.truck_id,
                   t.time_in,
                   t.time_out,
                   t.gross_weight,
                   t.exit_weight,
                   t.net_weight,
                   t.test_status,
                   t.cell_location,
                   t.measured_voc,
                   p.win_code,
                   p.voc_percentage,
                   t.container_type
            FROM truck_logs t
            LEFT JOIN (
                SELECT TRIM(UPPER(profile_number)) AS norm_prof, win_code, voc_percentage
                FROM profiles
                WHERE rowid IN (SELECT MAX(rowid) FROM profiles GROUP BY TRIM(UPPER(profile_number)))
            ) p ON TRIM(UPPER(t.profile_number)) = p.norm_prof
            WHERE t.date_received = ?
              AND UPPER(COALESCE(t.test_status, '')) NOT IN ('REJECTED', 'VOID', 'VOIDED')
            ORDER BY t.id ASC
        ''', (selected_date,)).fetchall()

    tickets_by_profile = {}
    unit_recv = {'UNIT35': 0, 'UNIT31': 0, 'STU': 0, 'DRUM': 0, 'total': len(received_rows)}
    unit_tons = {'UNIT35': 0.0, 'UNIT31': 0.0, 'STU': 0.0, 'DRUM': 0.0, 'SITE': 0.0, 'total': 0.0, 'in_yard': 0}
    site_voc_wt_sum = 0.0
    site_voc_arith_sum = 0.0
    site_recv_count = 0

    for r in received_rows:
        p_num = r['norm_prof'] or ''
        try:
            net_val = float(r['net_weight'] or 0.0)
        except (ValueError, TypeError):
            net_val = 0.0
        try:
            gross_val = float(r['gross_weight'] or 0.0)
        except (ValueError, TypeError):
            gross_val = 0.0
        try:
            exit_val = float(r['exit_weight'] or 0.0)
        except (ValueError, TypeError):
            exit_val = 0.0

        if net_val > 500:
            tons = net_val / 2000.0
        elif net_val > 0:
            tons = net_val
        elif exit_val > 0 and gross_val > exit_val:
            tons = (gross_val - exit_val) / 2000.0
        else:
            tons = 0.0

        status_upper = str(r['test_status'] or '').strip().upper()
        is_in_yard = (status_upper == 'WEIGHED IN') or (
            tons <= 0 and gross_val > 0 and exit_val <= 0 and status_upper not in ('COMPLETED',)
        )
        if is_in_yard:
            unit_tons['in_yard'] += 1

        unit_tons['total'] += tons

        win_str = str(r['win_code'] or '').strip().upper()
        cell_str = str(r['cell_location'] or '').strip().upper()
        c_type = str(r['container_type'] or '').strip().upper()

        if 'DRUM' in p_num or 'DRUM' in win_str or c_type == 'DRUM':
            bucket = 'DRUM'
        elif 'CCS' in p_num or 'CCS' in win_str or 'CSS' in p_num or 'CSS' in win_str or cell_str.startswith('STU') or cell_str.startswith('34') or cell_str in ['CCS', 'CCSF', 'CCSM']:
            bucket = 'STU'
        elif any(c in p_num or c in win_str for c in ('CNOS', 'CBPS')) or cell_str.startswith('31'):
            bucket = 'UNIT31'
        else:
            bucket = 'UNIT35'

        unit_recv[bucket] += 1
        unit_tons[bucket] += tons

        # Resolve ticket VOC: prefer measured_voc recorded at scale/lab, fallback to profile voc_percentage
        try:
            m_voc = float(r['measured_voc']) if r['measured_voc'] is not None else None
        except (ValueError, TypeError):
            m_voc = None

        try:
            p_voc = float(r['voc_percentage']) if r['voc_percentage'] is not None else None
        except (ValueError, TypeError):
            p_voc = None

        ticket_voc = m_voc if m_voc is not None else (p_voc if p_voc is not None else 0.0)

        # Unit 31 is liquid (evaporation ponds) and does NOT count toward site solid tonnage
        if bucket != 'UNIT31':
            unit_tons['SITE'] += tons
            site_voc_wt_sum += (ticket_voc * tons)
            site_voc_arith_sum += ticket_voc
            site_recv_count += 1

        tickets_by_profile.setdefault(p_num, []).append({
            'id': r['id'],
            'manifest': r['manifest_number'] or '',
            'load_num': r['load_number'] or '',
            'truck_id': r['truck_id'] or '',
            'time_in': r['time_in'] or '',
            'time_out': r['time_out'] or '',
            'tons': round(tons, 2),
            'voc': round(ticket_voc, 1),
            'unit': bucket,
            'cell': r['cell_location'] or '',
            'status': status_upper or 'RECEIVED',
            'in_yard': is_in_yard,
            'so': r['norm_so'] or '',
            'claimed': False
        })

    # Pre-count schedule occurrences per profile so duplicate profile rows on the same day
    # match by Sales Order first and never double-count tonnage.
    prof_sched_counts = {}
    sched_so_by_prof = {}
    for row in daily_loads_raw:
        np = str(row['profile_number'] or '').strip().upper()
        nso = str(row['sales_order'] or '').strip().upper()
        prof_sched_counts[np] = prof_sched_counts.get(np, 0) + 1
        if nso:
            sched_so_by_prof.setdefault(np, set()).add(nso)

    scheduled_profs = [r['profile_number'] for r in daily_loads_raw if r['profile_number']]
    with closing(get_db_connection()) as hist_conn:
        hist_tonnage_map = get_profile_historical_tonnage_map(hist_conn, scheduled_profs)

    seen_first_prof_row = set()
    daily_loads = []
    total_loads = 0
    unit35_loads = 0

    unit_est_tons = {'UNIT35': 0.0, 'UNIT31': 0.0, 'STU': 0.0, 'DRUM': 0.0, 'SITE': 0.0, 'total': 0.0}
    unit_est_remaining = {'UNIT35': 0.0, 'UNIT31': 0.0, 'STU': 0.0, 'DRUM': 0.0, 'SITE': 0.0, 'total': 0.0}
    new_profile_loads = 0
    new_profile_count = 0

    for row in daily_loads_raw:
        load = dict(row)

        # Accumulate load count totals in memory to avoid a separate COUNT query.
        try:
            count = int(load.get('load_count') or 1)
        except Exception:
            count = 1

        total_loads += count

        # Classify load into DRUM, STU, UNIT31, or UNIT35
        prof_str = str(load.get('profile_number', '')).upper()
        win_str = str(load.get('routing_code', '')).upper()
        load_bucket = classify_schedule_load(load)
        if load_bucket == 'UNIT35':
            unit35_loads += count

        # Resolve VOC level: use the schedule entry value if present, otherwise fall back to profile voc_percentage.
        voc_val = str(load.get('voc_level', '')).strip().upper()
        p_voc = load.get('profile_voc_percentage')
        p_voc_str = str(p_voc).strip().upper() if p_voc is not None else ''
        is_cnia = ('CNIA' in win_str) or ('CNIA' in prof_str)

        if voc_val in ['NONE', '', '?', 'TBD', 'NULL']:
            if p_voc_str not in ['', 'NONE', 'NAN', 'NULL', 'TBD', '?']:
                try:
                    load['voc_level'] = str(int(round(float(p_voc))))
                except (ValueError, TypeError):
                    load['voc_level'] = '0' if is_cnia else 'TBD'
            else:
                load['voc_level'] = '0' if is_cnia else 'TBD'
        else:
            load['voc_level'] = voc_val

        load['las_tags'] = calculate_las_tags(load)
        load['is_las'] = len(load['las_tags']) > 0
        load['clean_notes'] = clean_display_notes(load.get('special_notes'))
        norm_p = str(load.get('profile_number', '')).strip().upper()
        norm_so = str(load.get('sales_order', '')).strip().upper()

        all_prof_tickets = tickets_by_profile.get(norm_p, [])
        if prof_sched_counts.get(norm_p, 0) <= 1:
            row_tickets = all_prof_tickets
        else:
            known_sos = sched_so_by_prof.get(norm_p, set())
            is_first_for_prof = norm_p not in seen_first_prof_row
            seen_first_prof_row.add(norm_p)
            row_tickets = []
            for t in all_prof_tickets:
                if t['claimed']:
                    continue
                if norm_so and t['so'] == norm_so:
                    t['claimed'] = True
                    row_tickets.append(t)
                elif is_first_for_prof and (not t['so'] or t['so'] not in known_sos):
                    t['claimed'] = True
                    row_tickets.append(t)

        load['received_count'] = len(row_tickets)
        load['received_tons'] = round(sum(t['tons'] for t in row_tickets), 2)
        load['tons_u35'] = round(sum(t['tons'] for t in row_tickets if t.get('unit') == 'UNIT35'), 2)
        load['tons_u31'] = round(sum(t['tons'] for t in row_tickets if t.get('unit') == 'UNIT31'), 2)
        load['tons_stu'] = round(sum(t['tons'] for t in row_tickets if t.get('unit') == 'STU'), 2)
        load['tons_drum'] = round(sum(t['tons'] for t in row_tickets if t.get('unit') == 'DRUM'), 2)
        load['site_tons'] = round(load['tons_u35'] + load['tons_stu'] + load['tons_drum'], 2)
        load['is_u31_liquid'] = (load_bucket == 'UNIT31') or (load['tons_u31'] > 0 and load['site_tons'] == 0)
        load['received_voc_wt_sum'] = round(sum((t.get('voc') or 0.0) * t['tons'] for t in row_tickets), 2)
        load['received_avg_voc'] = round(load['received_voc_wt_sum'] / load['received_tons'], 1) if load['received_tons'] > 0 else 0.0
        load['in_yard_count'] = sum(1 for t in row_tickets if t['in_yard'])
        load['received_tickets'] = [
            {k: v for k, v in t.items() if k != 'claimed'}
            for t in row_tickets
        ]

        # Resolve Estimated Tonnage per load
        row_est_val = load.get('est_tons_per_load')
        try:
            row_est_val = float(row_est_val) if row_est_val is not None else 0.0
        except (ValueError, TypeError):
            row_est_val = 0.0

        p_est_val = load.get('profile_est_tons_per_load')
        try:
            p_est_val = float(p_est_val) if p_est_val is not None else 0.0
        except (ValueError, TypeError):
            p_est_val = 0.0

        hist_info = hist_tonnage_map.get(norm_p, {'hist_loads': 0, 'hist_avg_tons': 0.0, 'last_date': ''})
        h_loads = hist_info['hist_loads']
        h_avg = hist_info['hist_avg_tons']

        if row_est_val > 0:
            est_source = 'manual'
            est_per_ld = row_est_val
        elif h_loads > 0 and h_avg > 0:
            est_source = 'history'
            est_per_ld = h_avg
        elif p_est_val > 0:
            est_source = 'profile_est'
            est_per_ld = p_est_val
        else:
            est_source = 'none'
            est_per_ld = 0.0

        load['hist_loads'] = h_loads
        load['hist_avg_tons'] = h_avg
        load['est_source'] = est_source
        load['est_tons_per_load'] = round(est_per_ld, 2)
        load['est_total_tons'] = round(count * est_per_ld, 2)
        rem_count = max(0, count - load['received_count'])
        load['est_remaining_tons'] = round(rem_count * est_per_ld, 2)

        e_tons = load['est_total_tons']
        e_rem = load['est_remaining_tons']
        unit_est_tons[load_bucket] = round(unit_est_tons.get(load_bucket, 0.0) + e_tons, 2)
        unit_est_tons['total'] = round(unit_est_tons.get('total', 0.0) + e_tons, 2)
        unit_est_remaining[load_bucket] = round(unit_est_remaining.get(load_bucket, 0.0) + e_rem, 2)
        unit_est_remaining['total'] = round(unit_est_remaining.get('total', 0.0) + e_rem, 2)

        if load_bucket != 'UNIT31':
            unit_est_tons['SITE'] = round(unit_est_tons.get('SITE', 0.0) + e_tons, 2)
            unit_est_remaining['SITE'] = round(unit_est_remaining.get('SITE', 0.0) + e_rem, 2)

        if est_source == 'none':
            new_profile_loads += count
            new_profile_count += 1

        daily_loads.append(load)

    walkin_profiles = [
        {
            'profile_number': p_num,
            'count': len(t_list),
            'tons': round(sum(t['tons'] for t in t_list), 2),
            'unit': t_list[0].get('unit', 'UNIT35') if t_list else 'UNIT35',
            'site_tons': round(sum(t['tons'] for t in t_list if t.get('unit') != 'UNIT31'), 2),
            'u31_tons': round(sum(t['tons'] for t in t_list if t.get('unit') == 'UNIT31'), 2),
        }
        for p_num, t_list in tickets_by_profile.items()
        if p_num and p_num not in prof_sched_counts
    ]

    standard_loads = []
    blcb_loads = []

    for load in daily_loads:
        try: load['order_index'] = int(load.get('order_index') or 0)
        except Exception: load['order_index'] = 0

        try: load['id'] = int(load.get('id') or 0)
        except Exception: load['id'] = 0

        try: load['load_count'] = int(load.get('load_count') or 1)
        except Exception: load['load_count'] = 1

        try: load['is_pinned'] = int(load.get('is_pinned') or 0)
        except Exception: load['is_pinned'] = 0

        if str(load['profile_number']).strip().upper() == 'BLCBPNONEB':
            blcb_loads.append(load)
        else:
            standard_loads.append(load)

    # Sort standard loads while keeping Pinned (is_pinned == 1) rows locked in their exact slot index
    standard_loads = sort_standard_schedule_loads(standard_loads, force_auto_sort_unpinned=False)

    received_tons_rounded = {
        k: (round(v, 2) if isinstance(v, float) else v)
        for k, v in unit_tons.items()
    }

    site_solid_tons = unit_tons['SITE']
    site_avg_voc_ppm = round(site_voc_wt_sum / site_solid_tons, 1) if site_solid_tons > 0 else 0.0
    site_arithmetic_avg_voc = round(site_voc_arith_sum / site_recv_count, 1) if site_recv_count > 0 else 0.0

    return render_template(
        'schedule.html',
        daily_loads=standard_loads,
        blcb_loads=blcb_loads,
        selected_date=selected_date,
        total_loads=total_loads,
        unit35_loads=unit35_loads,
        total_received=unit_recv['total'],
        received_totals=unit_recv,
        site_received_tons=received_tons_rounded['SITE'],
        u31_received_tons=received_tons_rounded['UNIT31'],
        total_received_tons=received_tons_rounded['total'],
        received_tons_totals=received_tons_rounded,
        site_avg_voc_ppm=site_avg_voc_ppm,
        site_arithmetic_avg_voc=site_arithmetic_avg_voc,
        site_received_truck_count=site_recv_count,
        walkin_profiles=walkin_profiles,
        est_tons_totals=unit_est_tons,
        est_remaining_totals=unit_est_remaining,
        site_estimated_tons=unit_est_tons['SITE'],
        u31_estimated_tons=unit_est_tons['UNIT31'],
        new_profile_loads=new_profile_loads,
        new_profile_count=new_profile_count
    )


@schedule_bp.route('/update_schedule_order', methods=['POST'])
def update_schedule_order():
    payload = request.get_json(silent=True) or {}
    order_data = payload.get('order', [])
    client_id = payload.get('client_id')
    date_str = request.args.get('date')
    new_timestamp = time.time()
    
    with closing(get_db_connection()) as conn:
        for item in order_data:
            # Shift order by 1 to lock it into Bucket A (Pinned)
            new_order = item['order'] + 1 
            conn.execute('UPDATE daily_schedule SET order_index = ? WHERE id = ?', (new_order, item['id']))
            
        conn.commit()
        
    if date_str:
        SCHEDULE_UPDATES[date_str] = new_timestamp
        socketio.emit('schedule_update', {'date': date_str, 'client_id': client_id})
    SCHEDULE_UPDATES['GLOBAL'] = new_timestamp
        
    return jsonify({
        'status': 'success',
        'new_date_timestamp': new_timestamp,
        'new_global_timestamp': new_timestamp
    })


@schedule_bp.route('/toggle_pin/<int:schedule_id>', methods=['POST'])
def toggle_pin(schedule_id):
    date_str = request.args.get('date')
    with closing(get_db_connection()) as conn:
        row = conn.execute('SELECT is_pinned, schedule_date, order_index FROM daily_schedule WHERE id = ?', (schedule_id,)).fetchone()
        if row:
            target_date = date_str or row['schedule_date']
            new_status = 0 if row['is_pinned'] == 1 else 1

            # If pinning a row while any row on this date still has order_index == 0,
            # snapshot the current visual slot order (1..N) first so the pinned slot is locked in place!
            if new_status == 1 and target_date:
                raw_rows = conn.execute('''
                    SELECT ds.id, ds.load_count, ds.profile_number, ds.routing_code, ds.order_index, ds.is_pinned,
                           ds.voc_level, ds.special_notes,
                           COALESCE(NULLIF(TRIM(w.expiration_date), ''), p.expiration_date) AS expiration_date,
                           CASE 

                               WHEN p.is_user_modified = 1 AND p.status IN ('S', 'PENDING', 'NOT APPROVED') THEN p.status

                               WHEN p.is_user_modified = 1 AND p.status = 'EXPIRED' THEN 'INACTIVE'

                               WHEN w.status IN ('Approved (Pending LAS)', 'Approved - Pending LAS', 'Pending LAS') THEN 'S'
                       WHEN w.status IN ('Approved', 'Approved (Active)', 'Recertified', 'Complete', 'Released', 'ACTIVE') THEN 'ACTIVE'

                               WHEN w.status IN ('Expired', 'Needs Review', 'Rejected', 'INACTIVE') THEN 'INACTIVE'

                               WHEN TRIM(UPPER(COALESCE(p.status, ''))) IN ('A', 'ACTIVE') THEN 'ACTIVE'

                               ELSE p.status 

                           END AS profile_status,
                           p.special_handling,
                           p.voc_percentage AS profile_voc_percentage
                    FROM daily_schedule ds
                    LEFT JOIN (
                        SELECT TRIM(UPPER(profile_number)) AS norm_prof, expiration_date, status, special_handling, voc_percentage, is_user_modified

                        FROM profiles
                        WHERE rowid IN (SELECT MAX(rowid) FROM profiles GROUP BY TRIM(UPPER(profile_number)))
                    ) p ON TRIM(UPPER(ds.profile_number)) = p.norm_prof
                    LEFT JOIN (
                        SELECT TRIM(UPPER(profile_number)) AS norm_prof, expiration_date, status
                        FROM waste_acceptance_log
                        WHERE COALESCE(is_archived, 0) = 0
                          AND id IN (
                              SELECT MAX(id) FROM waste_acceptance_log 
                              WHERE COALESCE(is_archived, 0) = 0 
                              GROUP BY TRIM(UPPER(profile_number))
                          )
                    ) w ON TRIM(UPPER(ds.profile_number)) = w.norm_prof
                    WHERE ds.schedule_date = ?
                ''', (target_date,)).fetchall()

                std_rows = []
                for r in raw_rows:
                    d = dict(r)
                    if str(d.get('profile_number', '')).strip().upper() == 'BLCBPNONEB':
                        continue
                    d['las_tags'] = calculate_las_tags(d)
                    d['is_las'] = len(d['las_tags']) > 0
                    std_rows.append(d)

                if any((r.get('order_index') or 0) == 0 for r in std_rows):
                    visual_rows = sort_standard_schedule_loads(std_rows, force_auto_sort_unpinned=False)
                    for idx, item in enumerate(visual_rows, start=1):
                        conn.execute('UPDATE daily_schedule SET order_index = ? WHERE id = ?', (idx, item['id']))

            conn.execute('UPDATE daily_schedule SET is_pinned = ? WHERE id = ?', (new_status, schedule_id))
            conn.commit()

    if date_str:
        SCHEDULE_UPDATES[date_str] = time.time()
        socketio.emit('schedule_update', {'date': date_str})
    SCHEDULE_UPDATES['GLOBAL'] = time.time()
    return jsonify({'status': 'success'})


@schedule_bp.route('/clear_all_pins', methods=['POST'])
def clear_all_pins():
    date_str = request.form.get('schedule_date')
    if date_str:
        with closing(get_db_connection()) as conn:
            # Clear all pins for the selected date.
            conn.execute('UPDATE daily_schedule SET is_pinned = 0 WHERE schedule_date = ?', (date_str,))
            conn.commit()
            
        SCHEDULE_UPDATES[date_str] = time.time()
        SCHEDULE_UPDATES['GLOBAL'] = time.time()
        socketio.emit('schedule_update', {'date': date_str})
        
    return redirect(url_for('schedule_bp.schedule_portal', date=date_str))


import uuid

@schedule_bp.route('/add_schedule', methods=['POST'])
def add_schedule():
    selected_dates_raw = request.form.get('selected_dates', '')     
    final_dates = [d.strip() for d in selected_dates_raw.split(',') if d.strip()]

    if not final_dates:
        return redirect(url_for('schedule_bp.schedule_portal'))

    # Generate a unique series_id if this is a multi-date sequence
    series_id = uuid.uuid4().hex if len(final_dates) > 1 else None
    
    profile_number = request.form.get('profile_number', '').strip().upper()
    generator = request.form.get('generator', '').strip().upper()
    waste_type = request.form.get('waste_type', 'WASTE PICKUP').strip().upper()
    sales_order = request.form.get('sales_order', '').strip().upper()
    routing_code = request.form.get('routing_code', '').strip().upper()
    scheduler_initials = request.form.get('scheduler_initials', '').strip().upper()
    special_notes = request.form.get('special_notes', '').strip().upper()

    with closing(get_db_connection()) as conn:
        from database import ensure_profile_exists
        ensure_profile_exists(conn, profile_number)
        profile = conn.execute('SELECT * FROM profiles WHERE TRIM(UPPER(profile_number)) = ? ORDER BY COALESCE(is_user_modified, 0) DESC, rowid DESC LIMIT 1', (profile_number,)).fetchone()
        
        if not profile or profile['status'] == 'NOT FOUND':
            return f"Error: Profile {profile_number} is not an approved profile in the Master Profile list.", 400

        prof_spec = str(profile['special_instructions'] or '').strip() if (profile and 'special_instructions' in profile.keys() and profile['special_instructions']) else ''
        if prof_spec.lower() in ('none', 'null', 'nan'):
            prof_spec = ''
        if not prof_spec and routing_code == 'CNON':
            prof_spec = 'FOLLOW NORM PROTOCOL - TR TO ATTACH RAD READING TO WEIGHT TICKET'

        if prof_spec:
            prof_spec_upper = prof_spec.upper()
            if not special_notes:
                special_notes = prof_spec_upper
            elif prof_spec_upper not in special_notes:
                special_notes = f"{prof_spec_upper} - {special_notes}"

        is_cnia = ('CNIA' in routing_code) or ('CNIA' in profile_number)
        submitted_voc = str(request.form.get('voc_level', '')).strip().upper()
        if submitted_voc in ['', 'TBD', 'NONE', '?']:
            p_voc = profile['voc_percentage'] if (profile and 'voc_percentage' in profile.keys()) else None
            if p_voc is not None and str(p_voc).strip().upper() not in ['', 'NONE', 'NAN', 'NULL', 'TBD', '?']:
                try:
                    calc_voc = str(int(round(float(p_voc))))
                except (ValueError, TypeError):
                    calc_voc = '0' if is_cnia else 'TBD'
            else:
                calc_voc = '0' if is_cnia else 'TBD'
        else:
            calc_voc = submitted_voc

        raw_est = request.form.get('est_tons_per_load', '').strip()
        try:
            est_tons = float(raw_est) if raw_est else None
            if est_tons is not None and (est_tons < 0 or est_tons > 200):
                est_tons = None
        except (ValueError, TypeError):
            est_tons = None

        for date_str in final_dates:
            conn.execute('''
                INSERT INTO daily_schedule (
                    schedule_date, start_time, end_time, profile_number, load_count, 
                    generator, waste_type, sales_order, routing_code, scheduler_initials, special_notes, voc_level, order_index, is_pinned, series_id, est_tons_per_load
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?)
            ''', (
                date_str, 'TBD', 'TBD', 
                profile_number, int(request.form.get('load_count', 1)),
                generator, waste_type,
                sales_order, routing_code,
                scheduler_initials, special_notes,
                calc_voc, series_id,
                est_tons
            ))

        if est_tons is not None and est_tons > 0:
            conn.execute('''
                UPDATE profiles 
                SET est_tons_per_load = ? 
                WHERE TRIM(UPPER(profile_number)) = ? 
                  AND (est_tons_per_load IS NULL OR est_tons_per_load = 0)
            ''', (est_tons, profile_number))
        for date_str in final_dates:
            SCHEDULE_UPDATES[date_str] = time.time()
            socketio.emit('schedule_update', {'date': date_str})
        SCHEDULE_UPDATES['GLOBAL'] = time.time()
        conn.commit()
        
    redirect_date = final_dates[0] if final_dates else date.today().isoformat()
    return redirect(url_for('schedule_bp.schedule_portal', date=redirect_date))


@schedule_bp.route('/delete_schedule/<int:schedule_id>', methods=['POST'])
def delete_schedule(schedule_id):
    apply_to_series = request.form.get('apply_to_series')
    schedule_date = request.form.get('schedule_date')
    
    with closing(get_db_connection()) as conn:
        if apply_to_series:
            row = conn.execute("SELECT series_id FROM daily_schedule WHERE id = ?", (schedule_id,)).fetchone()
            if row and row['series_id']:
                conn.execute("DELETE FROM daily_schedule WHERE series_id = ?", (row['series_id'],))
                SCHEDULE_UPDATES['GLOBAL'] = time.time()
            else:
                conn.execute("DELETE FROM daily_schedule WHERE id = ?", (schedule_id,))
        else:
            conn.execute("DELETE FROM daily_schedule WHERE id = ?", (schedule_id,))
            
        conn.commit()
        
    if schedule_date:
        SCHEDULE_UPDATES[schedule_date] = time.time()
        socketio.emit('schedule_update', {'date': schedule_date})
        
    return redirect(url_for('schedule_bp.schedule_portal', date=schedule_date))


@schedule_bp.route('/edit_schedule/<int:id>', methods=['POST'])
def edit_schedule(id):
    new_date = request.form.get('schedule_date')
    notes = request.form.get('special_notes', '').strip().upper()
    initials = request.form.get('scheduler_initials', '').strip().upper()
    submitted_voc = request.form.get('voc_level', '').strip().upper() 
    apply_to_series = request.form.get('apply_to_series') == 'on'
    
    profile_number = request.form.get('profile_number', '').strip().upper()
    waste_type = request.form.get('waste_type', '').strip().upper()
    sales_order = request.form.get('sales_order', '').strip().upper()
    generator = request.form.get('generator', '').strip().upper()
    routing_code = request.form.get('routing_code', '').strip().upper()
    
    try: load_count = int(request.form.get('load_count') or 1)
    except: load_count = 1

    with closing(get_db_connection()) as conn:
        from database import ensure_profile_exists
        ensure_profile_exists(conn, profile_number)
        profile = conn.execute('SELECT * FROM profiles WHERE TRIM(UPPER(profile_number)) = ?', (profile_number,)).fetchone()
        
        if not profile or profile['status'] == 'NOT FOUND':
            return f"Error: Profile {profile_number} is not an approved profile in the Master Profile list.", 400

        # Auto-resolve generator, win_code (routing_code), voc_level if missing or if profile updated
        if not generator and profile and 'generator' in profile.keys():
            generator = str(profile['generator'] or '').strip().upper()
        if not routing_code and profile and 'win_code' in profile.keys():
            routing_code = str(profile['win_code'] or '').strip().upper()

        is_cnia = ('CNIA' in routing_code) or ('CNIA' in profile_number)
        if submitted_voc in ['', 'TBD', 'NONE', '?']:
            p_voc = profile['voc_percentage'] if (profile and 'voc_percentage' in profile.keys()) else None
            if p_voc is not None and str(p_voc).strip().upper() not in ['', 'NONE', 'NAN', 'NULL', 'TBD', '?']:
                try:
                    voc_level = str(int(round(float(p_voc))))
                except (ValueError, TypeError):
                    voc_level = '0' if is_cnia else 'TBD'
            else:
                voc_level = '0' if is_cnia else 'TBD'
        else:
            voc_level = submitted_voc

        old_entry = conn.execute('SELECT schedule_date, series_id, order_index, generator, routing_code FROM daily_schedule WHERE id = ?', (id,)).fetchone()
        fallback_date = old_entry['schedule_date'] if old_entry else date.today().isoformat()
        
        if not generator and old_entry:
            generator = old_entry['generator'] or ''
        if not routing_code and old_entry:
            routing_code = old_entry['routing_code'] or ''

        if not new_date:
            new_date = fallback_date

        new_order_index = old_entry['order_index'] if (old_entry and new_date == fallback_date) else 0

        raw_est = request.form.get('est_tons_per_load', '').strip()
        try:
            est_tons = float(raw_est) if raw_est else None
            if est_tons is not None and (est_tons < 0 or est_tons > 200):
                est_tons = None
        except (ValueError, TypeError):
            est_tons = None

        if apply_to_series and old_entry and old_entry['series_id']:
            conn.execute('''
                UPDATE daily_schedule 
                SET special_notes = ?, scheduler_initials = ?, voc_level = ?, profile_number = ?, load_count = ?, waste_type = ?, sales_order = ?, generator = ?, routing_code = ?, order_index = ?, est_tons_per_load = ?
                WHERE series_id = ?
            ''', (notes, initials, voc_level, profile_number, load_count, waste_type, sales_order, generator, routing_code, new_order_index, est_tons, old_entry['series_id']))
            
            conn.execute('''
                UPDATE daily_schedule 
                SET schedule_date = ?, order_index = ?
                WHERE id = ?
            ''', (new_date, new_order_index, id))
        else:
            conn.execute('''
                UPDATE daily_schedule 
                SET schedule_date = ?, special_notes = ?, scheduler_initials = ?, voc_level = ?, profile_number = ?, load_count = ?, waste_type = ?, sales_order = ?, generator = ?, routing_code = ?, order_index = ?, est_tons_per_load = ?
                WHERE id = ?
            ''', (new_date, notes, initials, voc_level, profile_number, load_count, waste_type, sales_order, generator, routing_code, new_order_index, est_tons, id))

        if est_tons is not None and est_tons > 0:
            conn.execute('''
                UPDATE profiles 
                SET est_tons_per_load = ? 
                WHERE TRIM(UPPER(profile_number)) = ? 
                  AND (est_tons_per_load IS NULL OR est_tons_per_load = 0)
            ''', (est_tons, profile_number))
            
        SCHEDULE_UPDATES['GLOBAL'] = time.time()
        SCHEDULE_UPDATES[new_date] = time.time()
        socketio.emit('schedule_update', {'date': new_date})
        if new_date != fallback_date:
            SCHEDULE_UPDATES[fallback_date] = time.time() 
            socketio.emit('schedule_update', {'date': fallback_date})
            
        conn.commit()

    return redirect(url_for('schedule_bp.schedule_portal', date=new_date))


@schedule_bp.route('/api/inline_edit_schedule/<int:schedule_id>', methods=['POST'])
def inline_edit_schedule(schedule_id):
    """Fast AJAX inline update for load_count, sales_order, or special_notes on a schedule row.

    Updates the single row by default while returning multi-day series metadata so the UI
    can offer a 1-click follow-up to apply the edit across the entire sequence.
    """
    payload = request.get_json(silent=True) or {}
    field = str(payload.get('field') or '').strip()
    raw_value = payload.get('value')
    apply_to_series = bool(payload.get('apply_to_series', False))
    client_id = payload.get('client_id')

    allowed_columns = {
        'load_count': 'load_count',
        'sales_order': 'sales_order',
        'special_notes': 'special_notes',
        'est_tons_per_load': 'est_tons_per_load',
    }
    if field not in allowed_columns:
        return jsonify({'status': 'error', 'message': f'Unsupported inline edit field: {field}'}), 400

    if field == 'load_count':
        try:
            norm_val = int(raw_value)
        except (ValueError, TypeError):
            return jsonify({'status': 'error', 'message': 'Load count must be a whole number.'}), 400
        if norm_val < 1 or norm_val > 999:
            return jsonify({'status': 'error', 'message': 'Load count must be between 1 and 999.'}), 400
    elif field == 'est_tons_per_load':
        if raw_value is None or str(raw_value).strip().lower() in ('', 'none', 'null', '0', '-'):
            norm_val = None
        else:
            try:
                norm_val = round(float(raw_value), 2)
                if norm_val < 0 or norm_val > 200:
                    return jsonify({'status': 'error', 'message': 'Estimated tons per load must be between 0 and 200.'}), 400
            except (ValueError, TypeError):
                return jsonify({'status': 'error', 'message': 'Invalid number for estimated tons.'}), 400
    else:
        norm_val = str(raw_value if raw_value is not None else '').strip().upper()

    col_sql = allowed_columns[field]
    new_ts = time.time()

    with closing(get_db_connection()) as conn:
        row = conn.execute(
            'SELECT id, schedule_date, series_id, profile_number, load_count FROM daily_schedule WHERE id = ?',
            (schedule_id,)
        ).fetchone()
        if not row:
            return jsonify({'status': 'error', 'message': 'Schedule row not found.'}), 404

        target_date = row['schedule_date'] or date.today().isoformat()
        raw_series = str(row['series_id'] or '').strip()
        series_id = raw_series if (raw_series and raw_series.lower() != 'none') else ''
        series_dates = []
        if series_id:
            s_rows = conn.execute(
                'SELECT schedule_date FROM daily_schedule WHERE series_id = ? ORDER BY schedule_date ASC',
                (series_id,)
            ).fetchall()
            series_dates = [r['schedule_date'] for r in s_rows if r['schedule_date']]

        series_count = len(series_dates) if series_dates else 1

        if apply_to_series and series_id and series_count > 1:
            conn.execute(
                f'UPDATE daily_schedule SET {col_sql} = ? WHERE series_id = ?',
                (norm_val, series_id)
            )
            conn.commit()
            for d_str in series_dates:
                SCHEDULE_UPDATES[d_str] = new_ts
            SCHEDULE_UPDATES['GLOBAL'] = new_ts
            socketio.emit('schedule_update', {'date': 'GLOBAL', 'client_id': client_id})
            did_apply_series = True
        else:
            conn.execute(
                f'UPDATE daily_schedule SET {col_sql} = ? WHERE id = ?',
                (norm_val, schedule_id)
            )
            if field == 'est_tons_per_load' and norm_val is not None and norm_val > 0:
                p_clean = str(row['profile_number'] or '').strip().upper()
                conn.execute('''
                    UPDATE profiles 
                    SET est_tons_per_load = ? 
                    WHERE TRIM(UPPER(profile_number)) = ? 
                      AND (est_tons_per_load IS NULL OR est_tons_per_load = 0)
                ''', (norm_val, p_clean))
            conn.commit()
            SCHEDULE_UPDATES[target_date] = new_ts
            SCHEDULE_UPDATES['GLOBAL'] = new_ts
            socketio.emit('schedule_update', {'date': target_date, 'client_id': client_id})
            did_apply_series = False

    return jsonify({
        'status': 'success',
        'id': schedule_id,
        'field': field,
        'value': norm_val,
        'clean_notes': clean_display_notes(norm_val) if field == 'special_notes' else None,
        'est_tons_per_load': norm_val if field == 'est_tons_per_load' else None,
        'est_total_tons': round((int(row['load_count'] or 1) * (norm_val or 0.0)), 2) if (field == 'est_tons_per_load' and norm_val is not None) else None,
        'schedule_date': target_date,
        'series_id': series_id if series_count > 1 else '',
        'series_count': series_count,
        'applied_to_series': did_apply_series,
        'new_date_timestamp': new_ts,
        'new_global_timestamp': new_ts,
    })


@schedule_bp.route('/reset_schedule_sort', methods=['POST'])
def reset_schedule_sort():
    # Support both Javascript (Fetch) and standard Form data
    if request.is_json:
        date_str = request.json.get('schedule_date')
    else:
        date_str = request.form.get('schedule_date')
        
    if date_str:
        with closing(get_db_connection()) as conn:
            daily_loads_raw = conn.execute('''
                SELECT ds.id, ds.load_count, ds.profile_number, ds.routing_code, ds.order_index, ds.is_pinned, 
                       ds.voc_level, ds.special_notes,
                       COALESCE(NULLIF(TRIM(w.expiration_date), ''), p.expiration_date) AS expiration_date, 
                       CASE 
 
                           WHEN p.is_user_modified = 1 AND p.status IN ('S', 'PENDING', 'NOT APPROVED') THEN p.status
 
                           WHEN p.is_user_modified = 1 AND p.status = 'EXPIRED' THEN 'INACTIVE'
 
                           WHEN w.status IN ('Approved (Pending LAS)', 'Approved - Pending LAS', 'Pending LAS') THEN 'S'
                       WHEN w.status IN ('Approved', 'Approved (Active)', 'Recertified', 'Complete', 'Released', 'ACTIVE') THEN 'ACTIVE'
 
                           WHEN w.status IN ('Expired', 'Needs Review', 'Rejected', 'INACTIVE') THEN 'INACTIVE'
 
                           WHEN TRIM(UPPER(COALESCE(p.status, ''))) IN ('A', 'ACTIVE') THEN 'ACTIVE'
 
                           ELSE p.status 
 
                       END AS profile_status,
                       p.special_handling,
                       p.voc_percentage AS profile_voc_percentage
                FROM daily_schedule ds
                LEFT JOIN (
                    SELECT TRIM(UPPER(profile_number)) AS norm_prof, expiration_date, status, special_handling, voc_percentage, is_user_modified

                    FROM profiles
                    WHERE rowid IN (SELECT MAX(rowid) FROM profiles GROUP BY TRIM(UPPER(profile_number)))
                ) p ON TRIM(UPPER(ds.profile_number)) = p.norm_prof
                LEFT JOIN (
                    SELECT TRIM(UPPER(profile_number)) AS norm_prof, expiration_date, status
                    FROM waste_acceptance_log
                    WHERE COALESCE(is_archived, 0) = 0
                      AND id IN (
                          SELECT MAX(id) FROM waste_acceptance_log 
                          WHERE COALESCE(is_archived, 0) = 0 
                          GROUP BY TRIM(UPPER(profile_number))
                      )
                ) w ON TRIM(UPPER(ds.profile_number)) = w.norm_prof
                WHERE ds.schedule_date = ? 
            ''', (date_str,)).fetchall()
            
            standard_loads = []
            for row in daily_loads_raw:
                t = dict(row)
                if str(t.get('profile_number', '')).strip().upper() == 'BLCBPNONEB':
                    continue
                t['las_tags'] = calculate_las_tags(t)
                t['is_las'] = len(t['las_tags']) > 0
                standard_loads.append(t)

            # Sort unpinned items (LAS first, then Load Count high-to-low) around locked Pinned slots
            sorted_loads = sort_standard_schedule_loads(standard_loads, force_auto_sort_unpinned=True)

            # Lock in the new exact 1..N visual order
            for index, truck in enumerate(sorted_loads, start=1):
                conn.execute('UPDATE daily_schedule SET order_index = ? WHERE id = ?', (index, truck['id']))
                
            conn.commit()
        
        SCHEDULE_UPDATES[date_str] = time.time()
        SCHEDULE_UPDATES['GLOBAL'] = time.time()
        socketio.emit('schedule_update', {'date': date_str})
        
    # If the request came from our new Javascript button, send JSON back
    if request.is_json:
        return jsonify({'status': 'success'})
        
    # Fallback for old forms
    return redirect(url_for('schedule_bp.schedule_portal', date=date_str))


@schedule_bp.route('/toggle_unscheduled/<int:id>', methods=['POST'])
def toggle_unscheduled(id):
    date_str = request.form.get('schedule_date')
    
    with closing(get_db_connection()) as conn:
        row = conn.execute('SELECT is_unscheduled FROM daily_schedule WHERE id = ?', (id,)).fetchone()
        
        if row:
            new_status = 0 if row['is_unscheduled'] == 1 else 1
            conn.execute('UPDATE daily_schedule SET is_unscheduled = ? WHERE id = ?', (new_status, id))
            conn.commit()

    if date_str:
        SCHEDULE_UPDATES[date_str] = time.time()
        socketio.emit('schedule_update', {'date': date_str})
    SCHEDULE_UPDATES['GLOBAL'] = time.time()

    return redirect(url_for('schedule_bp.schedule_portal', date=date_str))


@schedule_bp.route('/api/search_schedule')
def search_schedule():
    query = request.args.get('q', '').strip()
    if not query:
        return jsonify([])

    with closing(get_db_connection()) as conn:
        results = conn.execute('''
            SELECT schedule_date, profile_number, sales_order, generator, load_count
            FROM daily_schedule
            WHERE profile_number LIKE ? OR sales_order LIKE ? OR generator LIKE ?
            ORDER BY schedule_date DESC
            LIMIT 50
        ''', (f'%{query}%', f'%{query}%', f'%{query}%')).fetchall()

    return jsonify([dict(r) for r in results])


@schedule_bp.route('/api/check_schedule_duplicate', methods=['POST'])
def check_schedule_duplicate():
    payload = request.get_json(silent=True) or {}
    profile_number = str(payload.get('profile_number', '')).strip().upper()
    routing_code = str(payload.get('routing_code', '')).strip().upper()
    selected_dates_raw = str(payload.get('selected_dates', ''))
    try:
        requested_loads = int(payload.get('load_count') or 1)
    except (ValueError, TypeError):
        requested_loads = 1
    
    dates = [d.strip() for d in selected_dates_raw.split(',') if d.strip()]
    if not dates and payload.get('schedule_date'):
        dates = [str(payload.get('schedule_date')).strip()]

    new_bucket = classify_schedule_load({'profile_number': profile_number, 'routing_code': routing_code})
    duplicate_dates = []
    over_capacity_dates = []

    with closing(get_db_connection()) as conn:
        for d in dates:
            dup = conn.execute('''
                SELECT id FROM daily_schedule 
                WHERE schedule_date = ? AND TRIM(UPPER(profile_number)) = ?
            ''', (d, profile_number)).fetchone()
            if dup:
                duplicate_dates.append(d)

            if new_bucket == 'UNIT35':
                day_rows = conn.execute('''
                    SELECT profile_number, routing_code, load_count
                    FROM daily_schedule
                    WHERE schedule_date = ?
                ''', (d,)).fetchall()
                day_u35 = 0
                for r in day_rows:
                    if classify_schedule_load(dict(r)) == 'UNIT35':
                        try:
                            day_u35 += int(r['load_count'] or 1)
                        except (ValueError, TypeError):
                            day_u35 += 1
                if day_u35 + requested_loads > 170:
                    over_capacity_dates.append({'date': d, 'new_total': day_u35 + requested_loads})

    # Enrich with live budget status
    budget_status = None
    try:
        from tonnage_services import get_profile_budget_status
        budget_status = get_profile_budget_status(profile_number, requested_loads=requested_loads)
    except Exception as be:
        print(f"Warning in check_schedule_duplicate budget check: {be}")

    return jsonify({
        'duplicate': len(duplicate_dates) > 0,
        'date': ', '.join(duplicate_dates) if duplicate_dates else None,
        'duplicate_dates': duplicate_dates,
        'over_capacity': len(over_capacity_dates) > 0,
        'over_capacity_dates': over_capacity_dates,
        'budget_status': budget_status
    })


@schedule_bp.route('/api/check_schedule_updates')
def check_schedule_updates():
    check_date = request.args.get('date')
    return jsonify({
        'date_updated': SCHEDULE_UPDATES.get(check_date, 0),
        'global_updated': SCHEDULE_UPDATES.get('GLOBAL', 0)
    })

@schedule_bp.route('/api/copy_schedule_day', methods=['POST'])
def copy_schedule_day():
    payload = request.get_json(silent=True) or {}
    source_ids = payload.get('source_ids', [])
    target_dates_raw = payload.get('target_dates', '')
    scheduler_initials = str(payload.get('scheduler_initials', '')).strip().upper()
    
    if isinstance(target_dates_raw, list):
        target_dates = [str(d).strip() for d in target_dates_raw if str(d).strip()]
    else:
        target_dates = [d.strip() for d in str(target_dates_raw).split(',') if d.strip()]
        
    if not source_ids:
        return jsonify({'status': 'error', 'message': 'No loads selected to copy.'}), 400
    if not target_dates:
        return jsonify({'status': 'error', 'message': 'No target dates selected.'}), 400
        
    copied_count = 0
    skipped_count = 0
    skipped_profiles = []
    
    with closing(get_db_connection()) as conn:
        for t_date in target_dates:
            series_id = uuid.uuid4().hex if len(target_dates) > 1 else None
            for s_id in source_ids:
                row = conn.execute('SELECT * FROM daily_schedule WHERE id = ?', (s_id,)).fetchone()
                if not row:
                    continue
                prof = str(row['profile_number'] or '').strip().upper()
                
                # Check duplicate on target date
                existing = conn.execute(
                    'SELECT id FROM daily_schedule WHERE schedule_date = ? AND TRIM(UPPER(profile_number)) = ?',
                    (t_date, prof)
                ).fetchone()
                
                if existing:
                    skipped_count += 1
                    if prof not in skipped_profiles:
                        skipped_profiles.append(prof)
                    continue
                    
                conn.execute('''
                    INSERT INTO daily_schedule (
                        schedule_date, start_time, end_time, profile_number, load_count,
                        generator, waste_type, sales_order, routing_code, scheduler_initials,
                        special_notes, voc_level, order_index, is_pinned, series_id, is_unscheduled,
                        est_tons_per_load
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?, 0, ?)
                ''', (
                    t_date,
                    row['start_time'] or 'TBD',
                    row['end_time'] or 'TBD',
                    row['profile_number'],
                    row['load_count'] or 1,
                    row['generator'] or '',
                    row['waste_type'] or '',
                    row['sales_order'] or '',
                    row['routing_code'] or '',
                    scheduler_initials or row['scheduler_initials'] or '',
                    row['special_notes'] or '',
                    row['voc_level'] or '0',
                    series_id,
                    row['est_tons_per_load'] if ('est_tons_per_load' in row.keys() and row['est_tons_per_load'] is not None) else None
                ))
                copied_count += 1
                
            SCHEDULE_UPDATES[t_date] = time.time()
            socketio.emit('schedule_update', {'date': t_date})
            
        SCHEDULE_UPDATES['GLOBAL'] = time.time()
        conn.commit()
        
    return jsonify({
        'status': 'success',
        'copied_count': copied_count,
        'skipped_count': skipped_count,
        'skipped_profiles': skipped_profiles,
        'first_target_date': target_dates[0]
    })



# =========================================================================
# UNIT 35 TONNAGE BUDGET & CAP SPACE TRACKER API ENDPOINTS
# =========================================================================

@schedule_bp.route('/api/tonnage_budget/matrix')
def api_tonnage_budget_matrix():
    from tonnage_services import get_month_matrix_data
    month = request.args.get('month', datetime.now().strftime('%Y-%m'))
    include_carryover = request.args.get('carryover', 'true').lower() == 'true'
    search = request.args.get('search', '')
    bucket_filter = request.args.get('bucket', 'ALL')
    data = get_month_matrix_data(year_month=month, include_carryover=include_carryover, search=search, bucket_filter=bucket_filter)
    return jsonify(data)


@schedule_bp.route('/api/tonnage_budget/update_profile', methods=['POST'])
def api_tonnage_budget_update_profile():
    from tonnage_services import update_profile_tonnage_config
    payload = request.get_json(silent=True) or {}
    prof = payload.get('profile_number')
    est_tons = payload.get('est_tons_per_load')
    group_code = payload.get('group_code')
    cust_lbl = payload.get('customer_label')
    res = update_profile_tonnage_config(prof, est_tons_per_load=est_tons, group_code=group_code, customer_label=cust_lbl)
    return jsonify(res)


@schedule_bp.route('/api/tonnage_budget/override_cell', methods=['POST'])
def api_tonnage_budget_override_cell():
    from tonnage_services import set_cell_override
    payload = request.get_json(silent=True) or {}
    prof = payload.get('profile_number')
    d_str = payload.get('date_str')
    val = payload.get('override_tons')
    notes = payload.get('notes', '')
    res = set_cell_override(prof, d_str, val, notes)
    return jsonify(res)


@schedule_bp.route('/api/tonnage_budget/export_excel')
def api_tonnage_budget_export_excel():
    from tonnage_services import export_tonnage_excel
    month = request.args.get('month', datetime.now().strftime('%Y-%m'))
    include_carryover = request.args.get('carryover', 'true').lower() == 'true'
    excel_stream = export_tonnage_excel(year_month=month, include_carryover=include_carryover)
    return send_file(
        excel_stream,
        as_attachment=True,
        download_name=f"Unit35_Tonnage_Cap_Tracker_{month}.xlsx",
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    )
