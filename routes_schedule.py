import uuid
from flask import Blueprint, render_template, request, redirect, url_for, jsonify, send_file
from datetime import date, datetime, timedelta

import time
import re
from contextlib import closing

# Import your database helper and utility functions
from database import get_db_connection 
from profile_services import (
    EFFECTIVE_EXPIRATION_DATE_SQL,
    EFFECTIVE_PROFILE_STATUS_SQL,
    evaluate_profile_las_for_dates,
)
from schedule_utils import (
    calculate_las_status,
    calculate_las_tags,
    clean_display_notes,
    classify_schedule_load,
    sort_standard_schedule_loads,
    get_profile_historical_tonnage_map,
    resolve_expected_voc_ppm,
    is_norm_schedule_load,
    has_norm_protocol_note,
)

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
        daily_loads_raw = conn.execute(f'''
            SELECT ds.*, 
                   {EFFECTIVE_EXPIRATION_DATE_SQL} AS expiration_date, 
                   {EFFECTIVE_PROFILE_STATUS_SQL} AS profile_status, 
                   p.special_handling,
                   p.win_code AS profile_win_code,
                   p.waste_description AS profile_waste_description,
                   p.voc_percentage AS profile_voc_percentage,
                   p.est_tons_per_load AS profile_est_tons_per_load
            FROM daily_schedule ds
            LEFT JOIN profiles p ON p.rowid = (
                SELECT p2.rowid FROM profiles p2
                WHERE TRIM(UPPER(p2.profile_number)) = TRIM(UPPER(ds.profile_number))
                ORDER BY COALESCE(p2.is_user_modified, 0) DESC, p2.rowid DESC
                LIMIT 1
            )
            LEFT JOIN waste_acceptance_log w ON w.id = (
                SELECT w2.id FROM waste_acceptance_log w2
                WHERE COALESCE(w2.is_archived, 0) = 0
                  AND TRIM(UPPER(w2.profile_number)) = TRIM(UPPER(ds.profile_number))
                ORDER BY w2.id DESC
                LIMIT 1
            )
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
            LEFT JOIN profiles p ON p.rowid = (
                SELECT p2.rowid FROM profiles p2
                WHERE TRIM(UPPER(p2.profile_number)) = TRIM(UPPER(t.profile_number))
                ORDER BY COALESCE(p2.is_user_modified, 0) DESC, p2.rowid DESC
                LIMIT 1
            )
            WHERE t.date_received = ?
              AND UPPER(COALESCE(t.test_status, '')) NOT IN ('REJECTED', 'VOID', 'VOIDED')
            ORDER BY t.id ASC
        ''', (selected_date,)).fetchall()

        from deleted_bin_services import count_deleted_records
        deleted_schedule_count = count_deleted_records(conn, 'daily_schedule')

    tickets_by_profile = {}
    unit_recv = {'UNIT35': 0, 'UNIT31': 0, 'STU': 0, 'DRUM': 0, 'total': len(received_rows)}
    unit_tons = {'UNIT35': 0.0, 'UNIT31': 0.0, 'STU': 0.0, 'DRUM': 0.0, 'SITE': 0.0, 'total': 0.0, 'in_yard': 0}
    site_voc_wt_sum = 0.0
    site_voc_arith_sum = 0.0
    site_recv_count = 0
    u35_voc_wt_sum = 0.0
    u35_recv_count = 0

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

        from domain_metrics import compute_ticket_tons_and_lbs
        tons, _ = compute_ticket_tons_and_lbs(net_val, gross_val, exit_val, r['test_status'])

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
        if bucket == 'UNIT35':
            u35_voc_wt_sum += (ticket_voc * tons)
            u35_recv_count += 1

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
    u35_est_voc_wt_sum = 0.0
    u35_est_voc_tons = 0.0
    site_est_voc_wt_sum = 0.0
    site_est_voc_tons = 0.0
    u31_est_voc_wt_sum = 0.0
    u31_est_voc_tons = 0.0
    u35_rem_voc_wt_sum = 0.0
    u35_rem_voc_tons = 0.0
    est_voc_tbd_loads = 0
    u35_est_voc_tbd_loads = 0
    u35_driver_agg = {}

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
        raw_sched_voc = load.get('voc_level')
        voc_val = str(raw_sched_voc).strip().upper() if raw_sched_voc is not None else ''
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

        load['las_tags'] = calculate_las_tags(load, reference_date=selected_date)
        load['is_las'] = len(load['las_tags']) > 0
        load['clean_notes'] = clean_display_notes(load.get('special_notes'))
        load['is_norm_profile'] = is_norm_schedule_load(load, include_notes=False)
        load['is_norm'] = load['is_norm_profile'] or is_norm_schedule_load(load, include_notes=True)
        load['needs_print_norm_note'] = load['is_norm'] and not has_norm_protocol_note(load['clean_notes'])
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
        load['u35_received_voc_wt_sum'] = round(sum((t.get('voc') or 0.0) * t['tons'] for t in row_tickets if t.get('unit') == 'UNIT35'), 2)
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

        hist_info = hist_tonnage_map.get(norm_p, {
            'hist_loads': 0,
            'hist_avg_tons': 0.0,
            'last_date': '',
            'hist_voc_loads': 0,
            'hist_avg_voc': None,
        })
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
        load['hist_voc_loads'] = hist_info.get('hist_voc_loads', 0)
        load['hist_avg_voc'] = hist_info.get('hist_avg_voc')
        load['est_source'] = est_source
        load['est_tons_per_load'] = round(est_per_ld, 2)
        load['est_total_tons'] = round(count * est_per_ld, 2)
        rem_count = max(0, count - load['received_count'])
        load['est_remaining_tons'] = round(rem_count * est_per_ld, 2)

        est_voc_ppm, est_voc_source = resolve_expected_voc_ppm(
            raw_sched_voc, p_voc, load['hist_avg_voc'], is_cnia=is_cnia
        )
        load['est_voc_ppm'] = est_voc_ppm
        load['est_voc_source'] = est_voc_source

        e_tons = load['est_total_tons']
        e_rem = load['est_remaining_tons']
        load['est_voc_wt_sum'] = round(e_tons * est_voc_ppm, 2) if (est_voc_ppm is not None and e_tons > 0) else 0.0

        unit_est_tons[load_bucket] = round(unit_est_tons.get(load_bucket, 0.0) + e_tons, 2)
        unit_est_tons['total'] = round(unit_est_tons.get('total', 0.0) + e_tons, 2)
        unit_est_remaining[load_bucket] = round(unit_est_remaining.get(load_bucket, 0.0) + e_rem, 2)
        unit_est_remaining['total'] = round(unit_est_remaining.get('total', 0.0) + e_rem, 2)

        if load_bucket != 'UNIT31':
            unit_est_tons['SITE'] = round(unit_est_tons.get('SITE', 0.0) + e_tons, 2)
            unit_est_remaining['SITE'] = round(unit_est_remaining.get('SITE', 0.0) + e_rem, 2)

        if est_voc_ppm is None:
            est_voc_tbd_loads += count
            if load_bucket == 'UNIT35':
                u35_est_voc_tbd_loads += count
        elif e_tons > 0:
            row_vxt = est_voc_ppm * e_tons
            if load_bucket == 'UNIT35':
                u35_est_voc_wt_sum += row_vxt
                u35_est_voc_tons += e_tons
                site_est_voc_wt_sum += row_vxt
                site_est_voc_tons += e_tons
                if e_rem > 0:
                    u35_rem_voc_wt_sum += (est_voc_ppm * e_rem)
                    u35_rem_voc_tons += e_rem
                if row_vxt > 0 and norm_p:
                    drv = u35_driver_agg.setdefault(norm_p, {
                        'profile_number': norm_p,
                        'loads': 0,
                        'est_tons': 0.0,
                        'voc_wt_sum': 0.0,
                    })
                    drv['loads'] += count
                    drv['est_tons'] += e_tons
                    drv['voc_wt_sum'] += row_vxt
            elif load_bucket == 'UNIT31':
                u31_est_voc_wt_sum += row_vxt
                u31_est_voc_tons += e_tons
            else:
                site_est_voc_wt_sum += row_vxt
                site_est_voc_tons += e_tons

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

    u35_avg_voc_ppm = round(u35_voc_wt_sum / unit_tons['UNIT35'], 2) if unit_tons['UNIT35'] > 0 else 0.0
    u35_expected_voc_ppm = round(u35_est_voc_wt_sum / u35_est_voc_tons, 2) if u35_est_voc_tons > 0 else 0.0
    site_expected_voc_ppm = round(site_est_voc_wt_sum / site_est_voc_tons, 2) if site_est_voc_tons > 0 else 0.0
    u31_expected_voc_ppm = round(u31_est_voc_wt_sum / u31_est_voc_tons, 2) if u31_est_voc_tons > 0 else 0.0

    u35_projected_tons = round(unit_tons['UNIT35'] + unit_est_remaining['UNIT35'], 2)
    proj_u35_vxt = u35_voc_wt_sum + u35_rem_voc_wt_sum
    proj_u35_den = unit_tons['UNIT35'] + u35_rem_voc_tons
    u35_projected_voc_ppm = round(proj_u35_vxt / proj_u35_den, 2) if proj_u35_den > 0 else u35_expected_voc_ppm

    top_est_voc_drivers = []
    for drv in sorted(u35_driver_agg.values(), key=lambda x: x['voc_wt_sum'], reverse=True)[:3]:
        top_est_voc_drivers.append({
            'profile_number': drv['profile_number'],
            'loads': drv['loads'],
            'est_tons': round(drv['est_tons'], 1),
            'voc_ppm': round(drv['voc_wt_sum'] / drv['est_tons'], 1) if drv['est_tons'] > 0 else 0.0,
            'share_pct': round((drv['voc_wt_sum'] / u35_est_voc_wt_sum) * 100.0, 1) if u35_est_voc_wt_sum > 0 else 0.0,
        })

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
        u35_received_truck_count=u35_recv_count,
        u35_avg_voc_ppm=u35_avg_voc_ppm,
        walkin_profiles=walkin_profiles,
        est_tons_totals=unit_est_tons,
        est_remaining_totals=unit_est_remaining,
        site_estimated_tons=unit_est_tons['SITE'],
        u35_estimated_tons=unit_est_tons['UNIT35'],
        u31_estimated_tons=unit_est_tons['UNIT31'],
        total_estimated_tons=unit_est_tons['total'],
        u35_expected_voc_ppm=u35_expected_voc_ppm,
        site_expected_voc_ppm=site_expected_voc_ppm,
        u31_expected_voc_ppm=u31_expected_voc_ppm,
        u35_est_voc_tons=round(u35_est_voc_tons, 2),
        u35_projected_tons=u35_projected_tons,
        u35_projected_voc_ppm=u35_projected_voc_ppm,
        est_voc_tbd_loads=est_voc_tbd_loads,
        u35_est_voc_tbd_loads=u35_est_voc_tbd_loads,
        top_est_voc_drivers=top_est_voc_drivers,
        new_profile_loads=new_profile_loads,
        new_profile_count=new_profile_count,
        deleted_schedule_count=deleted_schedule_count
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
                raw_rows = conn.execute(f'''
                    SELECT ds.id, ds.schedule_date, ds.load_count, ds.profile_number, ds.routing_code, ds.order_index, ds.is_pinned,
                           ds.voc_level, ds.special_notes,
                           {EFFECTIVE_EXPIRATION_DATE_SQL} AS expiration_date,
                           {EFFECTIVE_PROFILE_STATUS_SQL} AS profile_status,
                           p.special_handling,
                           p.voc_percentage AS profile_voc_percentage
                    FROM daily_schedule ds
                    LEFT JOIN profiles p ON p.rowid = (
                        SELECT p2.rowid FROM profiles p2
                        WHERE TRIM(UPPER(p2.profile_number)) = TRIM(UPPER(ds.profile_number))
                        ORDER BY COALESCE(p2.is_user_modified, 0) DESC, p2.rowid DESC
                        LIMIT 1
                    )
                    LEFT JOIN waste_acceptance_log w ON w.id = (
                        SELECT w2.id FROM waste_acceptance_log w2
                        WHERE COALESCE(w2.is_archived, 0) = 0
                          AND TRIM(UPPER(w2.profile_number)) = TRIM(UPPER(ds.profile_number))
                        ORDER BY w2.id DESC
                        LIMIT 1
                    )
                    WHERE ds.schedule_date = ?
                ''', (target_date,)).fetchall()

                std_rows = []
                for r in raw_rows:
                    d = dict(r)
                    if str(d.get('profile_number', '')).strip().upper() == 'BLCBPNONEB':
                        continue
                    d['las_tags'] = calculate_las_tags(d, reference_date=target_date)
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
        profile = conn.execute('SELECT * FROM profiles WHERE TRIM(UPPER(profile_number)) = ? ORDER BY COALESCE(is_user_modified, 0) DESC, rowid DESC LIMIT 1', (profile_number,)).fetchone()
        if not profile or profile['status'] == 'NOT FOUND':
            from database import ensure_profile_exists
            ensure_profile_exists(conn, profile_number, allow_network_stat=False)
            profile = conn.execute('SELECT * FROM profiles WHERE TRIM(UPPER(profile_number)) = ? ORDER BY COALESCE(is_user_modified, 0) DESC, rowid DESC LIMIT 1', (profile_number,)).fetchone()
        else:
            from routes_receiving import _schedule_bg_profile_refresh
            _schedule_bg_profile_refresh(profile_number)
        
        if not profile or profile['status'] == 'NOT FOUND':
            return f"Error: Profile {profile_number} is not an approved profile in the Master Profile list.", 400

        prof_spec = str(profile['special_instructions'] or '').strip() if (profile and 'special_instructions' in profile.keys() and profile['special_instructions']) else ''
        if prof_spec.lower() in ('none', 'null', 'nan'):
            prof_spec = ''
        profile_dict = dict(profile) if profile else {}
        is_norm_add = is_norm_schedule_load({
            'routing_code': routing_code,
            'profile_win_code': profile_dict.get('win_code'),
            'profile_number': profile_number,
            'profile_waste_description': profile_dict.get('waste_description'),
            'special_handling': profile_dict.get('special_handling'),
        }, include_notes=False)
        if not prof_spec and is_norm_add:
            prof_spec = 'FOLLOW NORM PROTOCOL - TR TO ATTACH RAD READING TO WEIGHT TICKET'

        if prof_spec:
            prof_spec_upper = prof_spec.upper()
            if not special_notes:
                special_notes = prof_spec_upper
            elif prof_spec_upper not in special_notes:
                if not (is_norm_add and has_norm_protocol_note(prof_spec_upper) and has_norm_protocol_note(special_notes)):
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

        try:
            load_count_val = max(1, int(request.form.get('load_count') or 1))
        except (ValueError, TypeError):
            load_count_val = 1

        for date_str in final_dates:
            conn.execute('''
                INSERT INTO daily_schedule (
                    schedule_date, start_time, end_time, profile_number, load_count, 
                    generator, waste_type, sales_order, routing_code, scheduler_initials, special_notes, voc_level, order_index, is_pinned, series_id, est_tons_per_load
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?)
            ''', (
                date_str, 'TBD', 'TBD', 
                profile_number, load_count_val,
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
        SCHEDULE_UPDATES['GLOBAL'] = time.time()
        conn.commit()
        for date_str in final_dates:
            SCHEDULE_UPDATES[date_str] = time.time()
            socketio.emit('schedule_update', {'date': date_str})
        
    redirect_date = final_dates[0] if final_dates else date.today().isoformat()
    return redirect(url_for('schedule_bp.schedule_portal', date=redirect_date))


@schedule_bp.route('/delete_schedule/<int:schedule_id>', methods=['POST'])
def delete_schedule(schedule_id):
    apply_to_series = request.form.get('apply_to_series')
    schedule_date = request.form.get('schedule_date')
    batch_token = None
    
    with closing(get_db_connection()) as conn:
        from deleted_bin_services import archive_rows_before_delete
        if apply_to_series:
            row = conn.execute("SELECT series_id FROM daily_schedule WHERE id = ?", (schedule_id,)).fetchone()
            if row and row['series_id']:
                target_rows = conn.execute("SELECT * FROM daily_schedule WHERE series_id = ?", (row['series_id'],)).fetchall()
                batch_token = archive_rows_before_delete(conn, 'daily_schedule', target_rows, request.remote_addr or '')
                conn.execute("DELETE FROM daily_schedule WHERE series_id = ?", (row['series_id'],))
                SCHEDULE_UPDATES['GLOBAL'] = time.time()
            else:
                target_rows = conn.execute("SELECT * FROM daily_schedule WHERE id = ?", (schedule_id,)).fetchall()
                batch_token = archive_rows_before_delete(conn, 'daily_schedule', target_rows, request.remote_addr or '')
                conn.execute("DELETE FROM daily_schedule WHERE id = ?", (schedule_id,))
        else:
            target_rows = conn.execute("SELECT * FROM daily_schedule WHERE id = ?", (schedule_id,)).fetchall()
            batch_token = archive_rows_before_delete(conn, 'daily_schedule', target_rows, request.remote_addr or '')
            conn.execute("DELETE FROM daily_schedule WHERE id = ?", (schedule_id,))
            
        conn.commit()
        
    if schedule_date:
        SCHEDULE_UPDATES[schedule_date] = time.time()
        socketio.emit('schedule_update', {'date': schedule_date})
    SCHEDULE_UPDATES['GLOBAL'] = time.time()
        
    redirect_kwargs = {'date': schedule_date}
    if batch_token:
        redirect_kwargs['undo_token'] = batch_token
    return redirect(url_for('schedule_bp.schedule_portal', **redirect_kwargs))


@schedule_bp.route('/api/schedule/deleted_bin', methods=['GET'])
def api_schedule_deleted_bin():
    from deleted_bin_services import count_deleted_records, list_deleted_records
    with closing(get_db_connection()) as conn:
        items = list_deleted_records(conn, 'daily_schedule', limit=50)
        count = count_deleted_records(conn, 'daily_schedule')
    return jsonify({'status': 'success', 'items': items, 'count': count})


@schedule_bp.route('/api/schedule/restore_deleted', methods=['POST'])
def api_schedule_restore_deleted():
    from deleted_bin_services import count_deleted_records, restore_deleted_records
    payload = request.get_json(silent=True) or {}
    bin_id = payload.get('bin_id')
    batch_token = payload.get('batch_token')
    try:
        parsed_bin_id = int(bin_id) if bin_id is not None else None
    except (TypeError, ValueError):
        return jsonify({'status': 'error', 'message': 'Invalid deleted record ID.'}), 400

    with closing(get_db_connection()) as conn:
        ok, msg, restored = restore_deleted_records(
            conn,
            'daily_schedule',
            bin_id=parsed_bin_id,
            batch_token=str(batch_token).strip() if batch_token else None,
        )
        remaining_count = count_deleted_records(conn, 'daily_schedule')

    if not ok:
        return jsonify({'status': 'error', 'message': msg, 'remaining_count': remaining_count}), 404

    now_ts = time.time()
    SCHEDULE_UPDATES['GLOBAL'] = now_ts
    for d in {r.get('record_date') for r in restored if r.get('record_date')}:
        SCHEDULE_UPDATES[d] = now_ts
        socketio.emit('schedule_update', {'date': d})

    return jsonify({
        'status': 'success',
        'message': msg,
        'restored': restored,
        'remaining_count': remaining_count,
    })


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
        profile = conn.execute(
            'SELECT * FROM profiles WHERE TRIM(UPPER(profile_number)) = ? '
            'ORDER BY COALESCE(is_user_modified, 0) DESC, rowid DESC LIMIT 1',
            (profile_number,),
        ).fetchone()
        if not profile or profile['status'] == 'NOT FOUND':
            from database import ensure_profile_exists
            ensure_profile_exists(conn, profile_number, allow_network_stat=False)
            profile = conn.execute(
                'SELECT * FROM profiles WHERE TRIM(UPPER(profile_number)) = ? '
                'ORDER BY COALESCE(is_user_modified, 0) DESC, rowid DESC LIMIT 1',
                (profile_number,),
            ).fetchone()
        else:
            from routes_receiving import _schedule_bg_profile_refresh
            _schedule_bg_profile_refresh(profile_number)
        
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

        # Inject NORM protocol note consistently on edit_schedule as well as add_schedule
        profile_dict_edit = dict(profile) if profile else {}
        is_norm_edit = is_norm_schedule_load({
            'routing_code': routing_code,
            'profile_win_code': profile_dict_edit.get('win_code'),
            'profile_number': profile_number,
            'profile_waste_description': profile_dict_edit.get('waste_description'),
            'special_handling': profile_dict_edit.get('special_handling'),
        }, include_notes=False)
        if is_norm_edit and not has_norm_protocol_note(notes):
            norm_default = 'FOLLOW NORM PROTOCOL - TR TO ATTACH RAD READING TO WEIGHT TICKET'
            notes = f"{norm_default} - {notes}" if notes else norm_default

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
            # Preserve each target day's own order_index instead of overwriting it across dates
            conn.execute('''
                UPDATE daily_schedule 
                SET special_notes = ?, scheduler_initials = ?, voc_level = ?, profile_number = ?, load_count = ?, waste_type = ?, sales_order = ?, generator = ?, routing_code = ?, est_tons_per_load = ?
                WHERE series_id = ?
            ''', (notes, initials, voc_level, profile_number, load_count, waste_type, sales_order, generator, routing_code, est_tons, old_entry['series_id']))
            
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
            
        affected_dates = set()
        if apply_to_series and old_entry and old_entry['series_id']:
            for sd_row in conn.execute('SELECT DISTINCT schedule_date FROM daily_schedule WHERE series_id = ?', (old_entry['series_id'],)).fetchall():
                if sd_row['schedule_date']:
                    affected_dates.add(sd_row['schedule_date'])
        if new_date:
            affected_dates.add(new_date)
        if fallback_date:
            affected_dates.add(fallback_date)

        SCHEDULE_UPDATES['GLOBAL'] = time.time()
        conn.commit()
        for d_emit in affected_dates:
            SCHEDULE_UPDATES[d_emit] = time.time()
            socketio.emit('schedule_update', {'date': d_emit})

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
            daily_loads_raw = conn.execute(f'''
                SELECT ds.id, ds.schedule_date, ds.load_count, ds.profile_number, ds.routing_code, ds.order_index, ds.is_pinned, 
                       ds.voc_level, ds.special_notes,
                       {EFFECTIVE_EXPIRATION_DATE_SQL} AS expiration_date, 
                       {EFFECTIVE_PROFILE_STATUS_SQL} AS profile_status,
                       p.special_handling,
                       p.voc_percentage AS profile_voc_percentage
                FROM daily_schedule ds
                LEFT JOIN profiles p ON p.rowid = (
                    SELECT p2.rowid FROM profiles p2
                    WHERE TRIM(UPPER(p2.profile_number)) = TRIM(UPPER(ds.profile_number))
                    ORDER BY COALESCE(p2.is_user_modified, 0) DESC, p2.rowid DESC
                    LIMIT 1
                )
                LEFT JOIN waste_acceptance_log w ON w.id = (
                    SELECT w2.id FROM waste_acceptance_log w2
                    WHERE COALESCE(w2.is_archived, 0) = 0
                      AND TRIM(UPPER(w2.profile_number)) = TRIM(UPPER(ds.profile_number))
                    ORDER BY w2.id DESC
                    LIMIT 1
                )
                WHERE ds.schedule_date = ? 
            ''', (date_str,)).fetchall()
            
            standard_loads = []
            for row in daily_loads_raw:
                t = dict(row)
                if str(t.get('profile_number', '')).strip().upper() == 'BLCBPNONEB':
                    continue
                t['las_tags'] = calculate_las_tags(t, reference_date=date_str)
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

        las_status = evaluate_profile_las_for_dates(
            conn,
            profile_number,
            target_dates=dates or [date.today().isoformat()],
            routing_code=routing_code,
        )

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
        'budget_status': budget_status,
        'las_status': las_status,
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
        # Generate one series_id per source schedule row across dates (never shared across distinct profiles)
        series_by_source = {
            s_id: (uuid.uuid4().hex if len(target_dates) > 1 else None)
            for s_id in source_ids
        }
        for t_date in target_dates:
            for s_id in source_ids:
                series_id = series_by_source.get(s_id)
                row = conn.execute('SELECT * FROM daily_schedule WHERE id = ?', (s_id,)).fetchone()
                if not row:
                    continue
                prof = str(row['profile_number'] or '').strip().upper()
                so_val = str(row['sales_order'] or '').strip().upper()
                
                # Check duplicate on target date (match Sales Order too so multi-SO loads copy cleanly)
                existing = conn.execute(
                    "SELECT id FROM daily_schedule WHERE schedule_date = ? AND TRIM(UPPER(profile_number)) = ? AND TRIM(UPPER(COALESCE(sales_order, ''))) = ?",
                    (t_date, prof, so_val)
                ).fetchone()
                
                if existing:
                    skipped_count += 1
                    if prof not in skipped_profiles:
                        skipped_profiles.append(prof)
                    continue
                    
                voc_copy = row['voc_level'] if ('voc_level' in row.keys() and row['voc_level'] is not None and str(row['voc_level']).strip() != '') else None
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
                    voc_copy,
                    series_id,
                    row['est_tons_per_load'] if ('est_tons_per_load' in row.keys() and row['est_tons_per_load'] is not None) else None
                ))
                copied_count += 1
                
        SCHEDULE_UPDATES['GLOBAL'] = time.time()
        conn.commit()
        for t_date in target_dates:
            SCHEDULE_UPDATES[t_date] = time.time()
            socketio.emit('schedule_update', {'date': t_date})
        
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
    import math
    payload = request.get_json(silent=True) or {}
    prof = str(payload.get('profile_number') or '').strip()
    if not prof:
        return jsonify({'success': False, 'error': 'profile_number is required.'}), 400
    est_tons = payload.get('est_tons_per_load')
    if est_tons is not None and str(est_tons).strip() != '':
        try:
            est_val = float(est_tons)
            if not math.isfinite(est_val) or est_val < 0 or est_val > 500:
                return jsonify({'success': False, 'error': 'est_tons_per_load must be between 0 and 500.'}), 400
            est_tons = est_val
        except (TypeError, ValueError):
            return jsonify({'success': False, 'error': 'est_tons_per_load must be numeric.'}), 400
    group_code = payload.get('group_code')
    cust_lbl = payload.get('customer_label')
    res = update_profile_tonnage_config(prof, est_tons_per_load=est_tons, group_code=group_code, customer_label=cust_lbl)
    return jsonify(res)


@schedule_bp.route('/api/tonnage_budget/override_cell', methods=['POST'])
def api_tonnage_budget_override_cell():
    from tonnage_services import set_cell_override
    import math, re as _re
    payload = request.get_json(silent=True) or {}
    prof = str(payload.get('profile_number') or '').strip()
    d_str = str(payload.get('date_str') or '').strip()
    if not prof or not _re.match(r'^\d{4}-\d{2}-\d{2}$', d_str):
        return jsonify({'success': False, 'error': 'Valid profile_number and YYYY-MM-DD date_str are required.'}), 400
    val = payload.get('override_tons')
    if val is not None and str(val).strip() != '':
        try:
            num_val = float(val)
            if not math.isfinite(num_val) or num_val < 0 or num_val > 50000:
                return jsonify({'success': False, 'error': 'override_tons must be a finite number between 0 and 50,000.'}), 400
            val = num_val
        except (TypeError, ValueError):
            return jsonify({'success': False, 'error': 'override_tons must be numeric.'}), 400
    notes = str(payload.get('notes', '') or '')[:500]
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
