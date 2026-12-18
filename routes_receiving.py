from flask import Blueprint, render_template, request, redirect, url_for, jsonify, flash
from datetime import date, datetime
from contextlib import closing
import os
import re
import random
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote
from database import get_db_connection
from shared_state import socketio
from parsing_utils import parse_number, safe_float, ValidationError


receiving_bp = Blueprint('receiving_bp', __name__)

_BG_PROFILE_REFRESH_LOCK = threading.Lock()
_BG_PROFILE_REFRESH_TS = {}
_BG_PROFILE_REFRESH_INFLIGHT = set()
_BG_PROFILE_REFRESH_TTL_SECONDS = 300.0
_BG_PROFILE_REFRESH_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix='bg_profile_refresh')


def _schedule_bg_profile_refresh(clean_profile):
    """Refresh an existing SQLite profile from Excel/WVI asynchronously on a bounded 2-worker pool."""
    if not clean_profile:
        return
    if os.environ.get('TESTING', '').strip().lower() == 'true' or 'unittest' in sys.modules:
        return
    now_mono = time.monotonic()
    with _BG_PROFILE_REFRESH_LOCK:
        if clean_profile in _BG_PROFILE_REFRESH_INFLIGHT:
            return
        last_ts = _BG_PROFILE_REFRESH_TS.get(clean_profile)
        if last_ts is not None and (now_mono - last_ts) < _BG_PROFILE_REFRESH_TTL_SECONDS:
            return
        _BG_PROFILE_REFRESH_TS[clean_profile] = now_mono
        _BG_PROFILE_REFRESH_INFLIGHT.add(clean_profile)

    def _worker():
        try:
            from database import ensure_profile_exists
            with closing(get_db_connection()) as bg_conn:
                ensure_profile_exists(bg_conn, clean_profile)
        except Exception:
            pass
        finally:
            with _BG_PROFILE_REFRESH_LOCK:
                _BG_PROFILE_REFRESH_INFLIGHT.discard(clean_profile)

    try:
        _BG_PROFILE_REFRESH_EXECUTOR.submit(_worker)
    except Exception:
        with _BG_PROFILE_REFRESH_LOCK:
            _BG_PROFILE_REFRESH_INFLIGHT.discard(clean_profile)


def _resolve_db_voc_ppm(conn, profile_row, clean_profile):
    """Resolve numeric VOC ppm from profiles.voc_percentage with profile_wvi.voc_ppm fallback.

    Returns (voc_float_or_none, is_tbd_bool). Preserves explicit 0.0 as known numeric VOC
    while returning (None, True) only when VOC is genuinely TBD/unknown in both tables.
    """
    raw_val = profile_row['voc_percentage'] if (profile_row and 'voc_percentage' in profile_row.keys()) else None
    raw_str = str(raw_val).strip().upper() if raw_val is not None else ''
    explicit_tbd = raw_str in ('TBD', '?')

    if raw_val is not None and raw_str not in ('', '?', 'NONE', 'TBD', 'NAN', 'NULL'):
        try:
            return float(raw_val), False
        except (ValueError, TypeError):
            pass

    if clean_profile and conn is not None:
        try:
            wvi_row = conn.execute(
                'SELECT voc_ppm FROM profile_wvi WHERE TRIM(UPPER(profile)) = ? AND voc_ppm IS NOT NULL LIMIT 1',
                (clean_profile,)
            ).fetchone()
            if wvi_row and wvi_row['voc_ppm'] is not None:
                wvi_str = str(wvi_row['voc_ppm']).strip().upper()
                if wvi_str not in ('', '?', 'NONE', 'TBD', 'NAN', 'NULL'):
                    return float(wvi_row['voc_ppm']), False
        except Exception:
            pass

    return None, (explicit_tbd or raw_val is None or raw_str in ('', '?', 'NONE', 'TBD', 'NAN', 'NULL'))

@receiving_bp.route('/receiving')
def home():
    today_str = date.today().isoformat() 
    with closing(get_db_connection()) as conn:
        pending_trucks_raw = conn.execute("SELECT * FROM truck_logs WHERE exit_weight IS NULL AND UPPER(COALESCE(test_status, '')) NOT IN ('REJECTED', 'VOID', 'VOIDED') ORDER BY id DESC").fetchall()
        
        # Get active (in-yard unreleased) LAS profile numbers
        active_las_profiles = {row['profile_number'].strip().upper() for row in conn.execute(
            "SELECT DISTINCT profile_number FROM truck_logs "
            "WHERE test_assigned LIKE 'LAS%' AND exit_weight IS NULL "
            "AND UPPER(COALESCE(test_status, '')) NOT IN ('RELEASED', 'COMPLETED', 'REJECTED', 'VOID', 'VOIDED')"
        ).fetchall() if row['profile_number']}
        
        # Get released (RELEASED or checked-out COMPLETED) LAS profile numbers
        released_las_profiles = {row['profile_number'].strip().upper() for row in conn.execute(
            "SELECT DISTINCT profile_number FROM truck_logs "
            "WHERE test_assigned LIKE 'LAS%' AND UPPER(COALESCE(test_status, '')) IN ('RELEASED', 'COMPLETED')"
        ).fetchall() if row['profile_number']}

        pending_trucks = []
        for row in pending_trucks_raw:
            truck = dict(row)
            prof_upper = str(truck['profile_number']).strip().upper()
            is_las_truck = str(truck['test_assigned']).startswith('LAS')

            if is_las_truck:
                if truck['test_status'] == 'RELEASED':
                    truck['display_status'] = 'RELEASED'
                    truck['badge_class'] = 'bg-success text-white'
                elif truck['test_status'] == 'LAB COMPLETED':
                    truck['display_status'] = 'PENDING WA RELEASE'
                    truck['badge_class'] = 'bg-warning text-dark'
                else:
                    truck['display_status'] = truck['test_assigned']
                    truck['badge_class'] = 'bg-danger text-white'
            else:
                if truck['test_status'] == 'LAB COMPLETED':
                    if prof_upper in active_las_profiles:
                        truck['display_status'] = 'WAITING FOR LAS'
                        truck['badge_class'] = 'bg-warning text-dark'
                    elif prof_upper in released_las_profiles:
                        truck['display_status'] = 'OK TO RELEASE'
                        truck['badge_class'] = 'bg-success text-white'
                    else:
                        truck['display_status'] = 'LAB COMPLETED'
                        truck['badge_class'] = 'bg-info text-dark'
                else:
                    # WEIGHED IN: Always show standard test assignment first so it undergoes testing
                    ta_val = str(truck.get('test_assigned') or '')
                    truck['display_status'] = ta_val
                    if 'FINGERPRINT' in ta_val.upper():
                        truck['badge_class'] = 'bg-warning text-dark'
                    else:
                        truck['badge_class'] = 'bg-success text-white'
            pending_trucks.append(truck)

        flagged_query = conn.execute("SELECT DISTINCT profile_number FROM daily_schedule WHERE schedule_date = ? AND is_unscheduled = 1", (today_str,)).fetchall()
        scheduled_query = conn.execute("SELECT DISTINCT profile_number FROM daily_schedule WHERE schedule_date = ?", (today_str,)).fetchall()

        today_schedule_picker = _build_today_schedule_picker(conn, today_str)

    return render_template(
        'receiving_log.html',
        pending_trucks=pending_trucks,
        flagged_profiles=[row['profile_number'] for row in flagged_query],
        scheduled_profiles=[row['profile_number'] for row in scheduled_query],
        today_schedule_picker=today_schedule_picker,
        today_str=today_str,
    )


def _build_today_schedule_picker(conn, target_date):
    """Return today's scheduled streams with live arrived & remaining counts for one-click Gate Check-In."""
    sched_rows = conn.execute('''
        SELECT TRIM(UPPER(ds.profile_number)) AS prof_key,
               ds.profile_number AS profile_number,
               SUM(COALESCE(ds.load_count, 1)) AS scheduled_loads,
               MAX(COALESCE(ds.is_unscheduled, 0)) AS is_unscheduled,
               GROUP_CONCAT(DISTINCT NULLIF(TRIM(COALESCE(ds.special_notes, '')), '')) AS notes,
               COALESCE(
                   NULLIF(TRIM(MAX(ds.generator)), ''),
                   (SELECT p.generator FROM profiles p
                    WHERE TRIM(UPPER(p.profile_number)) = TRIM(UPPER(ds.profile_number))
                    ORDER BY COALESCE(p.is_user_modified, 0) DESC, p.rowid DESC LIMIT 1),
                   ''
               ) AS generator,
               COALESCE(
                   NULLIF(TRIM(MAX(ds.routing_code)), ''),
                   (SELECT p.win_code FROM profiles p
                    WHERE TRIM(UPPER(p.profile_number)) = TRIM(UPPER(ds.profile_number))
                    ORDER BY COALESCE(p.is_user_modified, 0) DESC, p.rowid DESC LIMIT 1),
                   ''
               ) AS win_code
        FROM daily_schedule ds
        WHERE ds.schedule_date = ?
          AND ds.profile_number IS NOT NULL
          AND TRIM(ds.profile_number) != ''
        GROUP BY TRIM(UPPER(ds.profile_number))
        ORDER BY MIN(COALESCE(ds.order_index, 9999)), ds.profile_number
    ''', (target_date,)).fetchall()

    arrived_rows = conn.execute('''
        SELECT TRIM(UPPER(profile_number)) AS prof_key, COUNT(*) AS cnt
        FROM truck_logs
        WHERE date_received = ?
          AND UPPER(COALESCE(test_status, '')) NOT IN ('REJECTED', 'VOID', 'VOIDED')
          AND profile_number IS NOT NULL
        GROUP BY TRIM(UPPER(profile_number))
    ''', (target_date,)).fetchall()
    arrived_map = {r['prof_key']: int(r['cnt'] or 0) for r in arrived_rows}

    items = []
    for r in sched_rows:
        prof_key = r['prof_key']
        sched_cnt = int(r['scheduled_loads'] or 0)
        arr_cnt = arrived_map.get(prof_key, 0)
        rem_cnt = max(sched_cnt - arr_cnt, 0)
        notes = str(r['notes'] or '').strip()
        items.append({
            'profile_number': str(r['profile_number'] or '').strip(),
            'generator': str(r['generator'] or '').strip(),
            'win_code': str(r['win_code'] or '').strip(),
            'notes': notes,
            'scheduled_loads': sched_cnt,
            'arrived_loads': arr_cnt,
            'remaining_loads': rem_cnt,
            'is_bin': ('BIN' in notes.upper() or 'ROLL-OFF' in notes.upper() or 'ROLLOFF' in notes.upper()),
            'is_unscheduled': bool(r['is_unscheduled']),
        })
    # Show streams with remaining loads first, completed streams below
    items.sort(key=lambda x: (0 if x['remaining_loads'] > 0 else 1, -x['remaining_loads'], x['profile_number']))
    return items


@receiving_bp.route('/api/receiving/today_schedule')
def api_receiving_today_schedule():
    target_date = (request.args.get('date') or date.today().isoformat()).strip()
    with closing(get_db_connection()) as conn:
        items = _build_today_schedule_picker(conn, target_date)
    return jsonify({'date': target_date, 'items': items})

@receiving_bp.route('/api/search_profiles')
def search_profiles():
    query = request.args.get('q', '').strip()
    if not query:
        return jsonify([])
    query_up = query.upper()
    max_results = 30

    with closing(get_db_connection()) as conn:
        # 1. Fast indexed B-tree prefix range scan on idx_profiles_upper_prof (< 1 ms)
        prefix_rows = conn.execute('''
            SELECT profile_number, generator, win_code, voc_percentage, status, COALESCE(is_user_modified, 0) AS is_user_mod
            FROM profiles
            WHERE TRIM(UPPER(profile_number)) >= ?
              AND TRIM(UPPER(profile_number)) < ?
              AND COALESCE(status, '') != 'NOT FOUND'
            ORDER BY TRIM(UPPER(profile_number)) ASC, COALESCE(is_user_modified, 0) DESC, rowid DESC
            LIMIT 60
        ''', (query_up, query_up + '\uffff')).fetchall()

        seen = set()
        items = []
        for row in prefix_rows:
            prof = str(row['profile_number'] or '').strip()
            key = prof.upper()
            if not key or key in seen:
                continue
            seen.add(key)
            items.append({
                'value': prof,
                'text': prof,
                'generator': str(row['generator'] or '').strip(),
                'win_code': str(row['win_code'] or '').strip(),
                'voc_percentage': row['voc_percentage'],
                'status': str(row['status'] or '').strip(),
            })
            if len(items) >= max_results:
                break

        # 2. Substring fallback only when prefix search yields few matches and query has >= 2 chars
        if len(items) < max_results and len(query_up) >= 2:
            remaining = max_results - len(items)
            sub_rows = conn.execute('''
                SELECT profile_number, generator, win_code, voc_percentage, status
                FROM profiles
                WHERE rowid IN (
                    SELECT rowid FROM profiles
                    WHERE TRIM(UPPER(profile_number)) LIKE ?
                    LIMIT ?
                )
                  AND COALESCE(status, '') != 'NOT FOUND'
                ORDER BY COALESCE(is_user_modified, 0) DESC, rowid DESC
            ''', ('%' + query_up + '%', remaining * 3)).fetchall()
            for row in sub_rows:
                prof = str(row['profile_number'] or '').strip()
                key = prof.upper()
                if not key or key in seen:
                    continue
                seen.add(key)
                items.append({
                    'value': prof,
                    'text': prof,
                    'generator': str(row['generator'] or '').strip(),
                    'win_code': str(row['win_code'] or '').strip(),
                    'voc_percentage': row['voc_percentage'],
                    'status': str(row['status'] or '').strip(),
                })
                if len(items) >= max_results:
                    break

    return jsonify(items)

@receiving_bp.route('/api/get_profile_details/<path:profile_number>')
def get_profile_details(profile_number):
    clean_profile = profile_number.strip().upper()
    force_refresh = request.args.get('refresh', '').strip() == '1'
    include_wvi = request.args.get('include_wvi', '').strip().lower() in ('1', 'true', 'yes')

    with closing(get_db_connection()) as conn:
        profile = conn.execute(
            'SELECT * FROM profiles WHERE TRIM(UPPER(profile_number)) = ? '
            'ORDER BY COALESCE(is_user_modified, 0) DESC, rowid DESC LIMIT 1',
            (clean_profile,)
        ).fetchone()

        if profile is None or force_refresh:
            from database import ensure_profile_exists
            ensure_profile_exists(conn, clean_profile, force_refresh=force_refresh)
            profile = conn.execute(
                'SELECT * FROM profiles WHERE TRIM(UPPER(profile_number)) = ? '
                'ORDER BY COALESCE(is_user_modified, 0) DESC, rowid DESC LIMIT 1',
                (clean_profile,)
            ).fetchone()
        else:
            # Keep local cache fresh asynchronously without stalling the interactive UI lookup
            _schedule_bg_profile_refresh(clean_profile)

        if profile and profile['status'] != 'NOT FOUND' and 'HISTORIC' not in str(profile['generator'] or '').upper():
            p_dict = dict(profile)

            voc_db_val, voc_is_tbd = _resolve_db_voc_ppm(conn, profile, clean_profile)
            p_dict['voc_percentage'] = voc_db_val if voc_db_val is not None else 0.0
            p_dict['voc_db_value'] = voc_db_val
            p_dict['voc_is_tbd'] = voc_is_tbd
                
            win_raw = str(p_dict.get('win_code', '') or '').strip()
            if not win_raw or win_raw.upper() in ['NONE', 'N/A', 'NULL', '']:
                wvi = conn.execute('SELECT unloading_instructions, handling_instruction, sample_procedures FROM profile_wvi WHERE TRIM(UPPER(profile)) = ?', (clean_profile,)).fetchone()
                if wvi:
                    unloading = str(wvi['unloading_instructions'] or '').upper()
                    handling = str(wvi['handling_instruction'] or '').upper()
                    sample = str(wvi['sample_procedures'] or '').upper()
                    if 'ASBESTOS' in handling or 'ASBESTOS' in unloading:
                        win_raw = 'CNIA'
                    elif 'UNIT 31' in unloading or 'COLIWASA' in sample:
                        win_raw = 'CBPS'
                    elif 'BAYS' in unloading or 'RED FOLDER' in handling:
                        win_raw = 'CCS'
                    else:
                        win_raw = 'CBP'
                else:
                    win_raw = 'CBP'
            p_dict['win_code'] = win_raw

            exp_raw = str(p_dict.get('expiration_date', '')).strip().lower()
            if exp_raw == 'none':
                p_dict['expiration_date'] = ''
                
            notes = p_dict.get('special_handling') or ""
            notes = re.sub(r'(?i)\bNOT CERCLA\b', '', notes)
            notes = re.sub(r'(?i)\bCERCLA\b', '', notes)
            notes = re.sub(r'^[,\s]+|[,\s]+$', '', notes) 
            p_dict['special_handling'] = notes.strip()

            raw_spec = str(p_dict.get('special_instructions') or '').strip()
            if raw_spec.lower() in ('none', 'null', 'nan'):
                raw_spec = ''
            from schedule_utils import is_norm_schedule_load
            if not raw_spec and is_norm_schedule_load(p_dict, include_notes=False):
                raw_spec = 'FOLLOW NORM PROTOCOL - TR TO ATTACH RAD READING TO WEIGHT TICKET'
            p_dict['special_instructions'] = raw_spec
            
            gen = p_dict.get('generator')
            p_dict['generator'] = str(gen).strip() if gen and str(gen).strip().lower() != 'none' else ''

            from schedule_utils import get_profile_historical_tonnage_map
            hist_map = get_profile_historical_tonnage_map(conn, [clean_profile])
            h_stat = hist_map.get(clean_profile, {
                'hist_loads': 0,
                'hist_avg_tons': 0.0,
                'hist_voc_loads': 0,
                'hist_avg_voc': None,
            })
            p_dict['hist_loads'] = h_stat['hist_loads']
            p_dict['hist_avg_tons'] = h_stat['hist_avg_tons']
            p_dict['hist_voc_loads'] = h_stat.get('hist_voc_loads', 0)
            p_dict['hist_avg_voc'] = h_stat.get('hist_avg_voc')
            p_dict['est_tons_per_load'] = float(profile['est_tons_per_load']) if ('est_tons_per_load' in profile.keys() and profile['est_tons_per_load'] is not None) else None

            req_dates_raw = (request.args.get('dates') or request.args.get('date') or '').strip()
            target_dates = [d.strip() for d in req_dates_raw.split(',') if d.strip()] if req_dates_raw else None
            from profile_services import evaluate_profile_las_for_dates
            las_info = evaluate_profile_las_for_dates(
                conn,
                clean_profile,
                target_dates=target_dates,
                routing_code=win_raw,
                profile_row=profile,
            )
            p_dict['raw_status'] = p_dict.get('status')
            p_dict['status'] = las_info['display_status']
            p_dict['effective_status'] = las_info['effective_status']
            eff_exp = str(las_info.get('expiration_date') or '').strip()
            p_dict['expiration_date'] = '' if eff_exp.lower() in ('none', 'no date', 'null', 'nan') else eff_exp
            p_dict['las_tags'] = las_info['tags']
            p_dict['is_las'] = las_info['is_las']
            p_dict['las_status'] = las_info

            if include_wvi:
                from profile_services import get_merged_profile_data
                merged = get_merged_profile_data(conn, clean_profile) or {}
                has_wvi_sheet = conn.execute(
                    'SELECT 1 FROM profile_wvi WHERE TRIM(UPPER(profile)) = ? LIMIT 1',
                    (clean_profile,)
                ).fetchone() is not None

                def _clean_wvi_str(val):
                    s = str(val or '').strip()
                    return '' if s.lower() in ('none', 'null', 'nan') else s

                ph_min = merged.get('ph_min')
                ph_max = merged.get('ph_max')
                ph_range = _clean_wvi_str(merged.get('ph_range'))
                if not ph_range and ph_min is not None and ph_max is not None:
                    ph_range = f"{ph_min:g} - {ph_max:g}" if isinstance(ph_min, (int, float)) and isinstance(ph_max, (int, float)) else f"{ph_min} - {ph_max}"

                resolved_drum = merged.get('resolved_drum_wvi')
                drum_wvi_text = _clean_wvi_str(merged.get('drum_wvi_text'))
                if not drum_wvi_text and isinstance(resolved_drum, dict) and resolved_drum.get('is_drum_profile'):
                    drum_wvi_text = _clean_wvi_str(resolved_drum.get('text'))

                from profile_services import get_voc_ppm
                db_voc_val = p_dict.get('voc_db_value')
                merged_voc_val = get_voc_ppm(merged.get('voc_ppm'))
                resolved_wvi_voc = db_voc_val if db_voc_val is not None else merged_voc_val
                resolved_wvi_voc_tbd = (resolved_wvi_voc is None) and bool(p_dict.get('voc_is_tbd'))

                encoded_prof = quote(clean_profile, safe='')
                p_dict['wvi'] = {
                    'profile_number': clean_profile,
                    'generator': _clean_wvi_str(merged.get('generator') or p_dict.get('generator')),
                    'waste_description': _clean_wvi_str(merged.get('waste_description')),
                    'win_code': _clean_wvi_str(merged.get('win_code') or p_dict.get('win_code')),
                    'status': _clean_wvi_str(p_dict.get('status') or merged.get('status')),
                    'expiration_date': _clean_wvi_str(p_dict.get('expiration_date') or merged.get('expiration_date')),
                    'approved_date': _clean_wvi_str(merged.get('approved_date')),
                    'physical_appearance': _clean_wvi_str(merged.get('physical_appearance')),
                    'ph_range': ph_range,
                    'ph_min': ph_min,
                    'ph_max': ph_max,
                    'color': _clean_wvi_str(merged.get('color')),
                    'flash_point': _clean_wvi_str(merged.get('flash_point')),
                    'voc_ppm': resolved_wvi_voc,
                    'voc_is_tbd': resolved_wvi_voc_tbd,
                    'cyanide': _clean_wvi_str(merged.get('cyanide')),
                    'sulfide': _clean_wvi_str(merged.get('sulfide')),
                    'free_liquids': _clean_wvi_str(merged.get('free_liquids')),
                    'ldr_required': _clean_wvi_str(merged.get('ldr_required')),
                    'ldr_option': merged.get('ldr_option'),
                    'federal_waste_code': _clean_wvi_str(merged.get('federal_waste_code')),
                    'state_waste_code': _clean_wvi_str(merged.get('state_waste_code')),
                    'dot_description': _clean_wvi_str(merged.get('dot_description')),
                    'epa_id': _clean_wvi_str(merged.get('epa_id')),
                    'lab_number': _clean_wvi_str(merged.get('lab_number')),
                    'shipping_container_type': _clean_wvi_str(merged.get('shipping_container_type')),
                    'unloading_instructions': _clean_wvi_str(merged.get('unloading_instructions')),
                    'verification_procedures': _clean_wvi_str(merged.get('verification_procedures')),
                    'sample_procedures': _clean_wvi_str(merged.get('sample_procedures')),
                    'special_instructions': _clean_wvi_str(merged.get('special_instructions') or p_dict.get('special_instructions')),
                    'special_handling': _clean_wvi_str(merged.get('special_handling')),
                    'treatment_recipe': _clean_wvi_str(merged.get('treatment_recipe')),
                    'notes_revisions': _clean_wvi_str(merged.get('notes_revisions')),
                    'drum_wvi_text': drum_wvi_text,
                    'has_static_wvi_sheet': has_wvi_sheet,
                    'has_wvi_record': bool(
                        has_wvi_sheet
                        or _clean_wvi_str(merged.get('unloading_instructions'))
                        or _clean_wvi_str(merged.get('verification_procedures'))
                        or _clean_wvi_str(merged.get('sample_procedures'))
                        or _clean_wvi_str(merged.get('physical_appearance'))
                        or drum_wvi_text
                    ),
                    'master_profile_url': f"/approvals/profiles?selected_profile={encoded_prof}",
                    'wvi_download_url': f"/api/profile/{encoded_prof}/wvi",
                }
                
            return jsonify(p_dict)
            
    return jsonify({'error': 'Profile not found'}), 404

@receiving_bp.route('/api/check_truck_duplicate')
def check_truck_duplicate():
    manifest = request.args.get('manifest', '').strip()
    load = request.args.get('load', '').strip()
    check_date = request.args.get('date', date.today().isoformat())

    with closing(get_db_connection()) as conn:
        existing = conn.execute('''
            SELECT load_number, manifest_number 
            FROM truck_logs 
            WHERE date_received = ? AND UPPER(COALESCE(test_status, '')) NOT IN ('REJECTED', 'VOID', 'VOIDED')
              AND TRIM(UPPER(manifest_number)) = TRIM(UPPER(?)) 
              AND TRIM(UPPER(load_number)) = TRIM(UPPER(?))
        ''', (check_date, manifest, load)).fetchone()

        if existing:
            return jsonify({'exists': True, 'load': existing['load_number'], 'manifest': existing['manifest_number']})
        return jsonify({'exists': False})

def determine_wap_parameters(profile_number, received_date, conn):
    shipping_mode = 'Solid'
    job_type = 'Standard'
    
    profile_number = str(profile_number or '').strip().upper()
    existing_prof = conn.execute(
        'SELECT win_code, physical_appearance, special_handling, waste_description '
        'FROM profiles WHERE TRIM(UPPER(profile_number)) = ? '
        'ORDER BY COALESCE(is_user_modified, 0) DESC, rowid DESC LIMIT 1',
        (profile_number,)
    ).fetchone()
    if existing_prof is None:
        from database import ensure_profile_exists
        ensure_profile_exists(conn, profile_number, commit=False, allow_network_stat=False)
        existing_prof = conn.execute(
            'SELECT win_code, physical_appearance, special_handling, waste_description '
            'FROM profiles WHERE TRIM(UPPER(profile_number)) = ? '
            'ORDER BY COALESCE(is_user_modified, 0) DESC, rowid DESC LIMIT 1',
            (profile_number,)
        ).fetchone()
    
    # 1. Check if CNOS profile (Liquid)
    is_cnos = False
    if 'CNOS' in profile_number:
        is_cnos = True
    elif existing_prof and existing_prof['win_code'] and 'CNOS' in str(existing_prof['win_code']).upper():
        is_cnos = True
            
    if is_cnos:
        shipping_mode = 'Liquid'
    else:
        # 2. Check for Pneumatic
        is_pneumatic = False
        
        schedule_entries = conn.execute('''
            SELECT special_notes FROM daily_schedule 
            WHERE TRIM(UPPER(profile_number)) = ? AND schedule_date = ?
        ''', (profile_number, received_date)).fetchall()
        
        for row in schedule_entries:
            notes = str(row['special_notes'] or '').lower()
            if 'pneumatic' in notes or 'pneum' in notes:
                is_pneumatic = True
                break
                
        if not is_pneumatic:
            profile = conn.execute('SELECT physical_appearance, special_handling, waste_description FROM profiles WHERE TRIM(UPPER(profile_number)) = ?', (profile_number,)).fetchone()
            if profile:
                for col in ['physical_appearance', 'special_handling', 'waste_description']:
                    val = str(profile[col] or '').lower()
                    if 'pneumatic' in val or 'pneum' in val:
                        is_pneumatic = True
                        break
                        
        if is_pneumatic:
            shipping_mode = 'Pneumatic'
            
    # 3. Determine Job Type from total load count scheduled
    schedule_entries = conn.execute('''
        SELECT load_count FROM daily_schedule 
        WHERE TRIM(UPPER(profile_number)) = ? AND schedule_date = ?
    ''', (profile_number, received_date)).fetchall()
    
    total_loads = 0
    for row in schedule_entries:
        try:
            total_loads += int(row['load_count'] or 0)
        except (ValueError, TypeError):
            pass
            
    if total_loads >= 10:
        job_type = 'Large Bulk'
        
    return shipping_mode, job_type

@receiving_bp.route('/submit_truck', methods=['POST'])
def submit_truck():
    """Handle truck weigh-in submission.

    Evaluates LAS status, assigns WAP sample type based on shipping mode,
    container type, job type, and load count. Applies VOC force-test override
    for profiles with VOC >= 50 ppm every 10 loads.
    """
    # truck_id field was removed from the UI; default to empty string for backward compatibility.
    truck_id = request.form.get('truck_id', '') 
    profile_number = request.form.get('profile_number', '').strip().upper()
    manifest_number = request.form.get('manifest_number')
    load_number = request.form.get('load_number')
    
    try:
        gross_weight = parse_number(request.form.get('gross_weight'), 'Gross Weight', default=0.0, min_val=0.0) or 0.0
    except ValidationError as ve:
        flash(f"Invalid input: {ve}", "danger")
        return redirect(url_for('receiving_bp.home'))
    
    received_date = request.form.get('date_received')
    if not received_date:
        received_date = date.today().isoformat()
        
    is_retroactive = request.form.get('is_retroactive') in ['true', 'on', True]
    
    if is_retroactive:
        time_in = request.form.get('time_in', '').strip()
        if not time_in:
            time_in = datetime.now().strftime('%H:%M')
    else:
        # Capture the exact check-in time
        time_in = datetime.now().strftime('%H:%M')
        
    shipping_mode_req = request.form.get('shipping_mode', '').strip()
    job_type_req = request.form.get('job_type', '').strip()
    container_type = request.form.get('container_type', 'End Dump').strip()
    
    with closing(get_db_connection()) as conn:
        # Check for duplicates on check-in
        duplicate = conn.execute('''
            SELECT id FROM truck_logs 
            WHERE date_received = ? AND UPPER(COALESCE(test_status, '')) NOT IN ('REJECTED', 'VOID', 'VOIDED')
              AND TRIM(UPPER(manifest_number)) = TRIM(UPPER(?)) 
              AND TRIM(UPPER(load_number)) = TRIM(UPPER(?))
        ''', (received_date, manifest_number, load_number)).fetchone()
        if duplicate:
            return f"Error: A truck with Manifest {manifest_number} and Load {load_number} has already been checked in today.", 400

        if not shipping_mode_req or not job_type_req:
            shipping_mode, job_type = determine_wap_parameters(profile_number, received_date, conn)
            if shipping_mode_req:
                shipping_mode = shipping_mode_req
            if job_type_req:
                job_type = job_type_req
        else:
            shipping_mode = shipping_mode_req
            job_type = job_type_req

        profile = conn.execute(
            'SELECT * FROM profiles WHERE TRIM(UPPER(profile_number)) = ? '
            'ORDER BY COALESCE(is_user_modified, 0) DESC, rowid DESC LIMIT 1',
            (profile_number,)
        ).fetchone()
        if profile is None:
            from database import ensure_profile_exists
            ensure_profile_exists(conn, profile_number, commit=False, allow_network_stat=False)
            profile = conn.execute(
                'SELECT * FROM profiles WHERE TRIM(UPPER(profile_number)) = ? '
                'ORDER BY COALESCE(is_user_modified, 0) DESC, rowid DESC LIMIT 1',
                (profile_number,)
            ).fetchone()
        
        if not profile or profile['status'] == 'NOT FOUND':
            return f"Error: Profile {profile_number} is not an approved profile in the Master Profile list.", 400

        # Auto-fetch the Sales Order from today's schedule (case-insensitive, prioritizing non-blank)
        schedule_entry = conn.execute('''
            SELECT sales_order FROM daily_schedule 
            WHERE TRIM(UPPER(profile_number)) = TRIM(UPPER(?)) AND schedule_date = ?
            ORDER BY CASE WHEN TRIM(COALESCE(sales_order, '')) != '' THEN 0 ELSE 1 END
            LIMIT 1
        ''', (profile_number, received_date)).fetchone()
        sales_order = schedule_entry['sales_order'] if schedule_entry else 'UNSCHEDULED'
        
        custom_voc = request.form.get('voc_percentage', '').strip()
        from profile_services import assign_wap_sample_type
        test_assigned, is_las_profile, voc_percentage = assign_wap_sample_type(
            conn, profile_number, received_date, shipping_mode, job_type, container_type, custom_voc=custom_voc
        )

        if is_retroactive:
            try:
                exit_weight = parse_number(request.form.get('exit_weight'), 'Exit / Tare Weight', default=0.0, min_val=0.0) or 0.0
                manifest_weight = parse_number(request.form.get('manifest_weight'), 'Manifest Weight', default=0.0, min_val=0.0) or 0.0
            except ValidationError as ve:
                flash(f"Invalid input: {ve}", "danger")
                return redirect(url_for('receiving_bp.home'))
            
            if exit_weight >= gross_weight and exit_weight > 0:
                return "Critical Error: Tare weight cannot be greater than or equal to Gross weight.", 400
                
            net_weight_tons = (gross_weight - exit_weight) / 2000.0
            
            cell_location = request.form.get('cell_location', '')
            grid_location = request.form.get('grid_location', '')
            manifest_units = request.form.get('manifest_units', 'Pounds')
            
            extra_fees_list = request.form.getlist('extra_fees')
            extra_fees = ", ".join(extra_fees_list) if extra_fees_list else "None"
            
            time_out = request.form.get('time_out', '').strip()
            if not time_out:
                time_out = datetime.now().strftime('%H:%M')
                
            specific_gravity_val = request.form.get('specific_gravity', '').strip()
            sg_num = None
            if specific_gravity_val:
                try:
                    sg_num = float(specific_gravity_val)
                except ValueError:
                    sg_num = None

            if custom_voc != '':
                try:
                    custom_voc_measured = float(custom_voc)
                except (ValueError, TypeError):
                    custom_voc_measured = None
            else:
                db_voc_val, db_voc_is_tbd = _resolve_db_voc_ppm(conn, profile, profile_number)
                custom_voc_measured = db_voc_val if (db_voc_val is not None and not db_voc_is_tbd) else None

            conn.execute('''
                INSERT INTO truck_logs (
                    truck_id, profile_number, manifest_number, load_number, 
                    gross_weight, exit_weight, net_weight, cell_location, grid_location,
                    manifest_weight, manifest_units, extra_fees, test_assigned, test_status, 
                    date_received, sales_order, time_in, time_out, shipping_mode, job_type, container_type,
                    measured_voc, specific_gravity
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'COMPLETED', ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (truck_id, profile_number, manifest_number, load_number, 
                  gross_weight, exit_weight, net_weight_tons, cell_location, grid_location,
                  manifest_weight, manifest_units, extra_fees, test_assigned, 
                  received_date, sales_order, time_in, time_out, shipping_mode, job_type, container_type,
                  custom_voc_measured, sg_num))
        else:
            # Added sales_order and time_in to the INSERT statement
            conn.execute('''
                INSERT INTO truck_logs (
                    truck_id, profile_number, manifest_number, load_number, 
                    gross_weight, test_assigned, test_status, date_received, 
                    sales_order, time_in, shipping_mode, job_type, container_type
                )
                VALUES (?, ?, ?, ?, ?, ?, 'WEIGHED IN', ?, ?, ?, ?, ?, ?)
            ''', (truck_id, profile_number, manifest_number, load_number, gross_weight, test_assigned, received_date, sales_order, time_in, shipping_mode, job_type, container_type))
            
        conn.commit()
        socketio.emit('truck_update', {'date': received_date})
        
    return redirect(url_for('receiving_bp.home'))

@receiving_bp.route('/checkout_truck', methods=['POST'])
def checkout_truck():
    log_id = request.form.get('log_id')
    extra_fees_list = request.form.getlist('extra_fees')
    extra_fees = ", ".join(extra_fees_list) if extra_fees_list else "None"
    
    # Record check-out timestamp at the moment of submission.
    time_out = datetime.now().strftime('%H:%M')
    
    try:
        exit_weight = parse_number(request.form.get('exit_weight'), 'Exit / Tare Weight', default=0.0, min_val=0.0) or 0.0
        manifest_weight = parse_number(request.form.get('manifest_weight'), 'Manifest Weight', default=0.0, min_val=0.0) or 0.0
    except ValidationError as ve:
        flash(f"Invalid input: {ve}", "danger")
        return redirect(url_for('receiving_bp.home'))

    cell_location = request.form.get('cell_location', '')
    grid_location = request.form.get('grid_location', '')
    manifest_units = request.form.get('manifest_units', 'Pounds')

    with closing(get_db_connection()) as conn:
        truck = conn.execute('SELECT gross_weight, date_received FROM truck_logs WHERE id = ?', (log_id,)).fetchone()
        gross_weight = float(truck['gross_weight']) if truck and truck['gross_weight'] else 0.0
        received_date = truck['date_received'] if truck else date.today().isoformat()
        
        # Tare weight must be positive and less than gross weight to produce a valid net tonnage.
        if gross_weight > 0 and (exit_weight <= 0 or exit_weight >= gross_weight):
            return "Critical Error: Exit / Tare weight must be greater than 0 and less than Gross weight.", 400
            
        net_weight_tons = (gross_weight - exit_weight) / 2000.0
        
        conn.execute('''
            UPDATE truck_logs 
            SET exit_weight = ?, net_weight = ?, cell_location = ?, grid_location = ?,
                manifest_weight = ?, manifest_units = ?, extra_fees = ?, test_status = 'COMPLETED', time_out = ? 
            WHERE id = ?
        ''', (exit_weight, net_weight_tons, cell_location, grid_location, manifest_weight, manifest_units, extra_fees, time_out, log_id))
        conn.commit()
        socketio.emit('truck_update', {'date': received_date})
        
    return redirect(url_for('receiving_bp.home'))

@receiving_bp.route('/reject_truck', methods=['POST'])
def reject_truck():
    with closing(get_db_connection()) as conn:
        truck = conn.execute('SELECT date_received FROM truck_logs WHERE id = ?', (request.form.get('log_id'),)).fetchone()
        received_date = truck['date_received'] if truck else date.today().isoformat()
        rejection_reason = (request.form.get('rejection_reason') or '').strip()
        conn.execute("UPDATE truck_logs SET exit_weight = NULL, net_weight = 0, test_status = 'REJECTED', rejection_reason = ? WHERE id = ?", (rejection_reason, request.form.get('log_id')))
        conn.commit()
        socketio.emit('truck_update', {'date': received_date})
    return redirect(url_for('receiving_bp.home'))

@receiving_bp.route('/edit_truck/<int:log_id>', methods=['POST'])
def edit_truck(log_id):
    manifest_number = request.form.get('manifest_number', '').strip()
    load_number = request.form.get('load_number', '').strip()
    profile_number = request.form.get('profile_number', '').strip().upper()
    time_in = request.form.get('time_in', '').strip()
    time_out = request.form.get('time_out', '').strip()
    
    shipping_mode_req = request.form.get('shipping_mode', '').strip()
    job_type_req = request.form.get('job_type', '').strip()
    container_type = request.form.get('container_type', 'End Dump').strip()
    
    try: gross_weight = float(request.form.get('gross_weight', '0').replace(',', ''))
    except (ValueError, TypeError): gross_weight = 0.0
    
    source = request.form.get('source', 'reports')
    
    with closing(get_db_connection()) as conn:
        if source == 'receiving':
            # --- ACTIVE TRUCK EDIT (RECEIVING SCREEN) ---
            truck = conn.execute('SELECT date_received, profile_number FROM truck_logs WHERE id = ?', (log_id,)).fetchone()
            received_date = truck['date_received'] if truck else date.today().isoformat()
            old_profile = truck['profile_number'] if truck else ''
            
            # Check for duplicates on edit
            duplicate = conn.execute('''
                SELECT id FROM truck_logs 
                WHERE date_received = ? AND UPPER(COALESCE(test_status, '')) NOT IN ('REJECTED', 'VOID', 'VOIDED')
                  AND TRIM(UPPER(manifest_number)) = TRIM(UPPER(?)) 
                  AND TRIM(UPPER(load_number)) = TRIM(UPPER(?))
                  AND id != ?
            ''', (received_date, manifest_number, load_number, log_id)).fetchone()
            if duplicate:
                return f"Error: A truck with Manifest {manifest_number} and Load {load_number} has already been checked in today.", 400
                
            if profile_number != old_profile:
                shipping_mode, job_type = determine_wap_parameters(profile_number, received_date, conn)
            else:
                shipping_mode = shipping_mode_req if shipping_mode_req else 'Solid'
                job_type = job_type_req if job_type_req else 'Standard'
            
            # Re-evaluate WAP logic for test_assigned (SQLite-first, refresh asynchronously if cached)
            profile = conn.execute(
                'SELECT * FROM profiles WHERE TRIM(UPPER(profile_number)) = ? '
                'ORDER BY COALESCE(is_user_modified, 0) DESC, rowid DESC LIMIT 1',
                (profile_number,)
            ).fetchone()
            if not profile or profile['status'] == 'NOT FOUND':
                from database import ensure_profile_exists
                ensure_profile_exists(conn, profile_number, commit=False, allow_network_stat=False)
                profile = conn.execute(
                    'SELECT * FROM profiles WHERE TRIM(UPPER(profile_number)) = ? '
                    'ORDER BY COALESCE(is_user_modified, 0) DESC, rowid DESC LIMIT 1',
                    (profile_number,)
                ).fetchone()
            else:
                _schedule_bg_profile_refresh(profile_number)
            
            if not profile or profile['status'] == 'NOT FOUND':
                return f"Error: Profile {profile_number} is not an approved profile in the Master Profile list.", 400

            
            overall_count = conn.execute('''
                SELECT COUNT(*) FROM truck_logs 
                WHERE TRIM(UPPER(profile_number)) = TRIM(UPPER(?))
                  AND UPPER(COALESCE(test_status, '')) NOT IN ('REJECTED', 'VOID', 'VOIDED')
                  AND id != ?
            ''', (profile_number, log_id)).fetchone()[0]
            
            daily_count = conn.execute('''
                SELECT COUNT(*) FROM truck_logs 
                WHERE TRIM(UPPER(profile_number)) = TRIM(UPPER(?)) 
                  AND date_received = ? 
                  AND UPPER(COALESCE(test_status, '')) NOT IN ('REJECTED', 'VOID', 'VOIDED')
                  AND id != ?
            ''', (profile_number, received_date, log_id)).fetchone()[0]
            
            from profile_services import assign_wap_sample_type
            test_assigned, is_las_profile, voc_percentage = assign_wap_sample_type(
                conn, profile_number, received_date, shipping_mode, job_type, container_type, custom_voc='', exclude_log_id=log_id
            )

            conn.execute('''
                UPDATE truck_logs 
                SET manifest_number = ?, load_number = ?, profile_number = ?, gross_weight = ?, time_in = ?,
                    shipping_mode = ?, job_type = ?, container_type = ?, test_assigned = ?
                WHERE id = ?
            ''', (manifest_number, load_number, profile_number, gross_weight, time_in, shipping_mode, job_type, container_type, test_assigned, log_id))
            conn.commit()
            socketio.emit('truck_update', {'date': received_date})
            return redirect(url_for('receiving_bp.home'))
            
        else:
            # --- COMPLETED TRUCK EDIT (REPORTS SCREEN) ---
            truck = conn.execute('SELECT date_received, profile_number, test_status FROM truck_logs WHERE id = ?', (log_id,)).fetchone()
            date_received_db = truck['date_received'] if truck else date.today().isoformat()
            old_profile = truck['profile_number'] if truck else ''
            current_status = str(truck['test_status'] or '').upper() if truck else ''
            
            exit_weight_raw = request.form.get('exit_weight', '0')
            try: exit_weight = float(exit_weight_raw.replace(',', '')) if exit_weight_raw.strip() else 0.0
            except (ValueError, TypeError): exit_weight = 0.0
            
            cell_location = request.form.get('cell_location', '')
            grid_location = request.form.get('grid_location', '')
            date_received = request.form.get('date_received', '').strip() or date_received_db
            
            # Check for duplicates on edit
            duplicate = conn.execute('''
                SELECT id FROM truck_logs 
                WHERE date_received = ? AND UPPER(COALESCE(test_status, '')) NOT IN ('REJECTED', 'VOID', 'VOIDED')
                  AND TRIM(UPPER(manifest_number)) = TRIM(UPPER(?)) 
                  AND TRIM(UPPER(load_number)) = TRIM(UPPER(?))
                  AND id != ?
            ''', (date_received, manifest_number, load_number, log_id)).fetchone()
            if duplicate:
                return f"Error: A truck with Manifest {manifest_number} and Load {load_number} has already been checked in today.", 400
                
            if profile_number != old_profile:
                shipping_mode, job_type = determine_wap_parameters(profile_number, date_received_db, conn)
            else:
                shipping_mode = shipping_mode_req if shipping_mode_req else 'Solid'
                job_type = job_type_req if job_type_req else 'Standard'
            
            # Unified weight calculation:
            # 1. Scale truck with both weights: (gross - tare) / 2000
            # 2. Invalid tare >= gross: reject with 400
            # 3. In-progress / open / rejected / voided scale statuses without tare: 0.0 tons (prevent chassis weight as waste)
            # 4. Yellow Entry / Retroactive ticket (COMPLETED with exit_weight == 0): gross_weight IS net pounds
            if exit_weight > 0 and gross_weight > 0 and exit_weight >= gross_weight:
                return "Critical Error: Tare weight cannot be greater than or equal to Gross weight.", 400
            elif exit_weight > 0 and gross_weight > exit_weight:
                net_weight_tons = (gross_weight - exit_weight) / 2000.0
            elif current_status in ('WEIGHED IN', 'LAB COMPLETED', 'RELEASED', 'PENDING', 'REJECTED', 'VOID', 'VOIDED'):
                net_weight_tons = 0.0
            else:
                net_weight_tons = gross_weight / 2000.0
            
            # Extract lab values
            specific_gravity = request.form.get('specific_gravity')
            measured_ph = request.form.get('measured_ph')
            measured_voc = request.form.get('measured_voc')
            measured_flashpoint = request.form.get('measured_flashpoint', '')
            measured_sulfides = request.form.get('measured_sulfides', '')
            measured_cyanide = request.form.get('measured_cyanide', '')
            measured_free_liquids = request.form.get('measured_free_liquids', '')
            lab_results = request.form.get('lab_results')
            
            try:
                specific_gravity = float(specific_gravity) if specific_gravity else None
            except ValueError:
                specific_gravity = None
                
            try:
                measured_ph = float(measured_ph) if measured_ph else None
            except ValueError:
                measured_ph = None

            try:
                measured_voc = float(measured_voc) if (measured_voc is not None and str(measured_voc).strip() != '') else None
            except ValueError:
                measured_voc = None
                
            conn.execute('''
                UPDATE truck_logs 
                SET manifest_number = ?, load_number = ?, profile_number = ?, date_received = ?,
                    gross_weight = ?, exit_weight = ?, net_weight = ?, cell_location = ?, grid_location = ?,
                    time_in = ?, time_out = ?,
                    specific_gravity = ?, measured_ph = ?, measured_voc = COALESCE(?, measured_voc),
                    measured_flashpoint = ?, measured_sulfides = ?, measured_cyanide = ?, measured_free_liquids = ?,
                    lab_results = COALESCE(?, lab_results),
                    shipping_mode = ?, job_type = ?, container_type = ?
                WHERE id = ?
            ''', (manifest_number, load_number, profile_number, date_received,
                  gross_weight, exit_weight, net_weight_tons, 
                  cell_location, grid_location, time_in, time_out, 
                  specific_gravity, measured_ph, measured_voc,
                  measured_flashpoint, measured_sulfides, measured_cyanide, measured_free_liquids,
                  lab_results,
                  shipping_mode, job_type, container_type, log_id))
            conn.commit()
            socketio.emit('truck_update', {'date': date_received})
            return redirect(url_for('reports_bp.reports', date=date_received))

@receiving_bp.route('/delete_truck/<int:log_id>', methods=['POST'])
def delete_truck(log_id):
    from routes_admin import is_admin_authenticated
    if not is_admin_authenticated():
        if request.is_json:
            return jsonify({'status': 'error', 'success': False, 'error': 'Admin authentication required.', 'login_url': '/admin/login'}), 401
        flash("Admin authentication required to permanently delete scale tickets.", "warning")
        return redirect(url_for('admin_bp.admin_login', next=url_for('reports_bp.reports')))
    date_received = request.form.get('date_received', date.today().isoformat())
    with closing(get_db_connection()) as conn:
        from deleted_bin_services import archive_rows_before_delete
        target_rows = conn.execute('SELECT * FROM truck_logs WHERE id = ?', (log_id,)).fetchall()
        archive_rows_before_delete(conn, 'truck_logs', target_rows, request.remote_addr or '')
        conn.execute('DELETE FROM truck_logs WHERE id = ?', (log_id,))
        conn.commit()
        socketio.emit('truck_update', {'date': date_received})
    return redirect(url_for('reports_bp.reports', date=date_received))
