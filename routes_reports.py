import os, glob, re, difflib, openpyxl, json, time, threading
from flask import Blueprint, render_template, request, redirect, url_for, send_file, jsonify, abort
from datetime import date, datetime, timedelta
from contextlib import closing
from io import BytesIO
import pandas as pd
from collections import defaultdict
from database import get_db_connection
from email_utils import compute_daily_eod_metrics, build_eod_digest_html, generate_and_send_las_digest, DEFAULT_RECIPIENT



reports_bp = Blueprint('reports_bp', __name__)

from excel_exports import build_2026voc_excel, generate_daily_styled_excel, generate_compliance_excel, generate_profile_variance_excel

@reports_bp.route('/export')
def export_excel():
    selected_date = request.args.get('date', date.today().isoformat())

    with closing(get_db_connection()) as conn:
        trucks_raw = conn.execute('''
            SELECT t.*, p.voc_percentage, p.win_code
            FROM truck_logs t
            LEFT JOIN profiles p ON p.rowid = (
                SELECT p2.rowid FROM profiles p2
                WHERE TRIM(UPPER(p2.profile_number)) = TRIM(UPPER(t.profile_number))
                ORDER BY COALESCE(p2.is_user_modified, 0) DESC, p2.rowid DESC
                LIMIT 1
            )
            WHERE t.date_received = ?
              AND UPPER(COALESCE(t.test_status, '')) NOT IN ('REJECTED', 'VOID', 'VOIDED')
            ORDER BY CAST(t.load_number AS INTEGER) ASC
        ''', (selected_date,)).fetchall()
        
    trucks = [dict(r) for r in trucks_raw]
    excel_stream = build_2026voc_excel(trucks, selected_date)
    
    try:
        dt = datetime.strptime(selected_date, '%Y-%m-%d')
        file_name = f"{dt.strftime('%m%d%Y')}VOC.xlsx"
    except Exception:
        file_name = f"Daily_VOC_Tracking_{selected_date}.xlsx"

    return send_file(
        excel_stream, 
        as_attachment=True, 
        download_name=file_name, 
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    )


@reports_bp.route('/export_daily_styled_excel')
def export_daily_styled_excel():
    selected_date = request.args.get('date', date.today().isoformat()).strip()
    output, filename = generate_daily_styled_excel(selected_date)
    return send_file(
        output,
        as_attachment=True,
        download_name=filename,
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    )


def is_valid_profile_entry(prof):
    import re
    if not prof: return False
    p = str(prof).strip().upper()
    # Strip trailing .0 from Excel float-converted numeric profile IDs
    if p.endswith('.0') and p[:-2].isdigit():
        p = p[:-2]
    if p in ['TOTAL', 'TOTALS', 'APPROVAL #', 'APPROVAL#', 'NONE', 'N/A', 'NULL', 'NAN', '']:
        return False
    if any(k in p for k in ['TONNAGE', 'FOAM', 'INFO', 'REPORT', 'RECEIVED', 'PPM', 'MANIFEST', 'WEIGHT', 'POUNDS', 'TONS', 'AVERAGE']):
        return False
    # Reject true decimal numbers (e.g., stray weights like "22.45" in Excel sheets)
    if re.match(r'^\d+\.\d+$', p):
        return False
    # Reject short stray integers (< 5 digits) if purely numeric, but allow 5+ digit numeric profile IDs
    if p.isdigit() and len(p) < 5:
        return False
    if len(p) < 4:
        return False
    return True

_VOC_CACHE_LOCK = threading.Lock()
_DAILY_VOC_COUNT_CACHE = {}
_DAILY_VOC_COUNT_TTL = 60.0

def _get_daily_voc_actual_counts(selected_date):
    voc_actual_dict = {}
    try:
        from tonnage_services import VOC_TONNAGE_BASE_DIR
        dt_obj = datetime.strptime(selected_date, '%Y-%m-%d')
        file_pattern = f"{dt_obj.strftime('%m%d%Y')}VOC.xlsx"
        voc_folder = os.path.join(VOC_TONNAGE_BASE_DIR, f'{dt_obj.year}VOC')
        target_fpath = os.path.join(voc_folder, file_pattern)
        now_m = time.monotonic()
        with _VOC_CACHE_LOCK:
            cached = _DAILY_VOC_COUNT_CACHE.get(target_fpath)
            if cached and (now_m - cached[0]) < _DAILY_VOC_COUNT_TTL:
                return dict(cached[2])
        if os.path.exists(target_fpath):
            mtime = os.path.getmtime(target_fpath)
            with _VOC_CACHE_LOCK:
                cached = _DAILY_VOC_COUNT_CACHE.get(target_fpath)
                if cached and cached[1] == mtime:
                    _DAILY_VOC_COUNT_CACHE[target_fpath] = (now_m, mtime, cached[2])
                    return dict(cached[2])
            wb = openpyxl.load_workbook(target_fpath, data_only=True, read_only=True)
            try:
                for sheet_name in ['35', 'NON-VOC']:
                    if sheet_name not in wb.sheetnames:
                        continue
                    ws = wb[sheet_name]
                    header_found = False
                    approval_col_idx = None
                    for r_vals in ws.iter_rows(values_only=True):
                        if not r_vals:
                            continue
                        r_str = [str(c or '').strip().upper() for c in r_vals]
                        if 'APPROVAL #' in r_str or 'APPROVAL#' in r_str:
                            header_found = True
                            approval_col_idx = r_str.index('APPROVAL #') if 'APPROVAL #' in r_str else r_str.index('APPROVAL#')
                            continue
                        if header_found and approval_col_idx is not None and len(r_vals) > approval_col_idx:
                            raw_prof = r_vals[approval_col_idx]
                            prof_clean = str(raw_prof or '').strip().upper()
                            if prof_clean.endswith('.0') and prof_clean[:-2].isdigit():
                                prof_clean = prof_clean[:-2]
                            if is_valid_profile_entry(prof_clean):
                                voc_actual_dict[prof_clean] = voc_actual_dict.get(prof_clean, 0) + 1
            finally:
                wb.close()
            with _VOC_CACHE_LOCK:
                _DAILY_VOC_COUNT_CACHE[target_fpath] = (now_m, mtime, dict(voc_actual_dict))
    except Exception:
        pass
    return voc_actual_dict


@reports_bp.route('/reports')
def reports():
    today_str = date.today().isoformat()
    selected_date = request.args.get('date', today_str)
    is_partial = request.args.get('partial') == '1'

    with closing(get_db_connection()) as conn:
        try:
            from tonnage_services import auto_sync_tonnage_report_if_modified, get_authoritative_vpi_disposals_by_date, is_tonnage_report_row
            auto_sync_tonnage_report_if_modified(conn=conn)
        except Exception:
            from tonnage_services import get_authoritative_vpi_disposals_by_date, is_tonnage_report_row

        eod_metrics = compute_daily_eod_metrics(conn, selected_date, skip_auto_sync=True, skip_history=is_partial)

        sched_data = conn.execute("SELECT profile_number, SUM(load_count) as sched_loads FROM daily_schedule WHERE schedule_date = ? GROUP BY profile_number", (selected_date,)).fetchall()
        schedule_dict = {}
        for row in sched_data:
            prof_clean = str(row['profile_number'] or '').strip().upper()
            if prof_clean.endswith('.0') and prof_clean[:-2].isdigit():
                prof_clean = prof_clean[:-2]
            schedule_dict[prof_clean] = schedule_dict.get(prof_clean, 0) + row['sched_loads']
        total_scheduled = sum(schedule_dict.values())

        # Pulls truck counts and exact tonnage sent to Unit 35 (excluding REJECTED and VOID; prioritizing measured_voc)
        actual_data = conn.execute('''
            SELECT 
                TRIM(UPPER(t.profile_number)) as profile_number, 
                COUNT(t.id) as total_trucks, 
                SUM(CASE WHEN t.cell_location LIKE '35%' THEN (CASE WHEN t.net_weight > 500 THEN t.net_weight / 2000.0 ELSE t.net_weight END) ELSE 0 END) as total_tons, 
                ROUND(AVG(COALESCE(t.measured_voc, p.voc_percentage, 0.0)), 2) as profile_voc 
            FROM truck_logs t 
            LEFT JOIN profiles p ON p.rowid = (
                SELECT p2.rowid FROM profiles p2
                WHERE TRIM(UPPER(p2.profile_number)) = TRIM(UPPER(t.profile_number))
                ORDER BY COALESCE(p2.is_user_modified, 0) DESC, p2.rowid DESC
                LIMIT 1
            )
            WHERE UPPER(COALESCE(t.test_status, '')) NOT IN ('REJECTED', 'VOID', 'VOIDED') AND t.date_received = ? 
            GROUP BY TRIM(UPPER(t.profile_number))
        ''', (selected_date,)).fetchall()

        # Pulls logs details, joining deduplicated profile row (excluding REJECTED/VOID/VOIDED while keeping NULL statuses)
        truck_logs_raw = conn.execute('''
            SELECT t.*, p.generator
            FROM truck_logs t
            LEFT JOIN profiles p ON p.rowid = (
                SELECT p2.rowid FROM profiles p2
                WHERE TRIM(UPPER(p2.profile_number)) = TRIM(UPPER(t.profile_number))
                ORDER BY COALESCE(p2.is_user_modified, 0) DESC, p2.rowid DESC
                LIMIT 1
            )
            WHERE t.date_received = ? AND UPPER(COALESCE(t.test_status, '')) NOT IN ('REJECTED', 'VOID', 'VOIDED')
            ORDER BY CAST(t.load_number AS INTEGER) ASC
        ''', (selected_date,)).fetchall()

        voc_actual_dict = _get_daily_voc_actual_counts(selected_date)

        # Collect only profiles referenced on selected_date instead of scanning all 33k+ master profiles
        needed_profiles = set(schedule_dict.keys()) | set(voc_actual_dict.keys())
        for a in actual_data:
            pk = str(a['profile_number'] or '').strip().upper()
            if pk.endswith('.0') and pk[:-2].isdigit():
                pk = pk[:-2]
            if pk:
                needed_profiles.add(pk)
        needed_profiles = sorted({p for p in needed_profiles if p and p not in ('NONE', 'N/A', 'VOID / NOT ISSUED', 'SYSTEM SAFEGUARD')})

        voc_dict = {}
        profile_gen_map = {}
        profile_win_map = {}
        if needed_profiles:
            for chunk_i in range(0, len(needed_profiles), 900):
                chunk = needed_profiles[chunk_i:chunk_i + 900]
                ph = ','.join(['?'] * len(chunk))
                prof_rows = conn.execute(
                    f'SELECT profile_number, voc_percentage, generator, win_code FROM profiles '
                    f'WHERE TRIM(UPPER(profile_number)) IN ({ph}) '
                    f'ORDER BY COALESCE(is_user_modified, 0) DESC, rowid DESC',
                    chunk,
                ).fetchall()
                for p in prof_rows:
                    pk = str(p['profile_number'] or '').strip().upper()
                    if pk.endswith('.0') and pk[:-2].isdigit():
                        pk = pk[:-2]
                    if pk not in profile_gen_map:
                        voc_dict[pk] = p['voc_percentage']
                        profile_gen_map[pk] = p['generator'] or '---'
                        profile_win_map[pk] = p['win_code'] or '---'

        from domain_metrics import compute_ticket_tons_and_lbs
        truck_logs = []
        for row in truck_logs_raw:
            t = dict(row)
            tons_val, lbs_val = compute_ticket_tons_and_lbs(
                t.get('net_weight'), t.get('gross_weight'), t.get('exit_weight'), t.get('test_status')
            )
            t['net_weight'] = tons_val

            wmu = str(t.get('cell_location') or '').strip().upper()
            win = str(t.get('win_code') or '').strip().upper()
            is_u31 = ('31' in wmu) or wmu.startswith('U31') or (win in ('CBPS', 'CNOS'))
            if is_u31:
                sg = float(t.get('specific_gravity') or 1.0) if t.get('specific_gravity') is not None else 1.0
                if sg <= 0:
                    sg = 1.0
                t['gallons'] = round(lbs_val / (sg * 8.33), 1)
            else:
                t['gallons'] = None

            truck_logs.append(t)

        vpi_items = []
        try:
            auth_day_vpi = get_authoritative_vpi_disposals_by_date(conn, selected_date, selected_date).get(selected_date, {})
            vpi_items = auth_day_vpi.get('rows', [])
        except Exception as vex:
            print(f"Warning fetching vpi_disposals for reports: {vex}")

    master_report, grand_trucks, grand_tons = [], 0, 0.0
    
    # --- TONNAGE-WEIGHTED TRACKING VARIABLES ---
    voc_x_tons_sum = 0.0
    unit_35_total_tons = 0.0
    
    actual_profiles = set()
    for a in actual_data:
        prof = str(a['profile_number'] or '').strip().upper()
        if prof.endswith('.0') and prof[:-2].isdigit():
            prof = prof[:-2]
        if not prof or prof in ['NONE', 'N/A', 'VOID / NOT ISSUED', 'SYSTEM SAFEGUARD']:
            continue

        actual_profiles.add(prof)
        sched = schedule_dict.get(prof, 0)
        
        # Use truck_logs count or fallback to VOC file count if truck_logs has 0
        actual_cnt = a['total_trucks'] or voc_actual_dict.get(prof, 0)

        try:
            safe_voc = float(a['profile_voc'])
        except (ValueError, TypeError):
            safe_voc = 0.0
            
        unit_35_tons = a['total_tons'] or 0.0
        
        master_report.append({
            'profile_number': prof, 
            'generator': profile_gen_map.get(prof, '---'),
            'win_code': profile_win_map.get(prof, '---'),
            'total_trucks': actual_cnt, 
            'total_tons': unit_35_tons, 
            'avg_voc_ppm': safe_voc, 
            'scheduled': sched, 
            'variance': actual_cnt - sched
        })
        
        grand_trucks += actual_cnt
        grand_tons += unit_35_tons
        
        if unit_35_tons > 0: 
            voc_x_tons_sum += (safe_voc * unit_35_tons) 
            unit_35_total_tons += unit_35_tons

    # Check profiles present in VOC file that were not in truck_logs
    for prof, voc_cnt in voc_actual_dict.items():
        if prof not in actual_profiles and is_valid_profile_entry(prof):
            actual_profiles.add(prof)
            sched = schedule_dict.get(prof, 0)
            try: safe_voc = float(voc_dict.get(prof, 0.0))
            except (ValueError, TypeError): safe_voc = 0.0

            master_report.append({
                'profile_number': prof,
                'generator': profile_gen_map.get(prof, '---'),
                'win_code': profile_win_map.get(prof, '---'),
                'total_trucks': voc_cnt,
                'total_tons': 0.0,
                'avg_voc_ppm': safe_voc,
                'scheduled': sched,
                'variance': voc_cnt - sched
            })
            grand_trucks += voc_cnt
            
    for prof, sched in schedule_dict.items():
        if prof not in actual_profiles and is_valid_profile_entry(prof): 
            try:
                safe_voc = float(voc_dict.get(prof, 0.0))
            except (ValueError, TypeError):
                safe_voc = 0.0
                
            master_report.append({
                'profile_number': prof, 
                'generator': profile_gen_map.get(prof, '---'),
                'win_code': profile_win_map.get(prof, '---'),
                'total_trucks': 0, 
                'total_tons': 0.0, 
                'avg_voc_ppm': safe_voc, 
                'scheduled': sched, 
                'variance': -sched
            })
            
    master_report.sort(key=lambda x: (x['scheduled'], x['total_trucks']), reverse=True)

    from tonnage_services import is_tonnage_report_row

    if vpi_items:
        drum_items = [x for x in vpi_items if x['item_category'] == 'DRUM']
        pile_items = [x for x in vpi_items if x['item_category'] == 'PUT_PILE']
        
        if drum_items:
            report_drums = [x for x in drum_items if is_tonnage_report_row(x.get('batch_id', ''), x.get('inb_prof', ''))]
            onsite_drums = [x for x in drum_items if not is_tonnage_report_row(x.get('batch_id', ''), x.get('inb_prof', ''))]

            if report_drums:
                r_tons = round(sum(x['weight_tons'] for x in report_drums), 2)
                master_report.append({
                    'profile_number': '~STU DRUMS TO 35',
                    'generator': 'STU Drum Transfer to Landfill 35 (Tonnage Report)',
                    'win_code': 'DRUM',
                    'total_trucks': len(report_drums),
                    'total_tons': r_tons,
                    'avg_voc_ppm': 0.0,
                    'scheduled': 0,
                    'variance': len(report_drums),
                    'is_estimated_vpi': True
                })

            if onsite_drums:
                d_tons = round(sum(x['weight_tons'] for x in onsite_drums), 2)
                d_voc_prod = sum(x['voc_weight_product'] for x in onsite_drums)
                d_avg_voc = round(d_voc_prod / d_tons, 2) if d_tons > 0 else 0.0
                master_report.append({
                    'profile_number': '~EST. VPI DRUMS',
                    'generator': 'WIN VPI Removed Containers (Estimated Landfill)',
                    'win_code': 'DRUM',
                    'total_trucks': len(onsite_drums),
                    'total_tons': d_tons,
                    'avg_voc_ppm': d_avg_voc,
                    'scheduled': 0,
                    'variance': len(onsite_drums),
                    'is_estimated_vpi': True
                })
        if pile_items:
            p_tons = round(sum(x['weight_tons'] for x in pile_items), 2)
            p_voc_prod = sum(x['voc_weight_product'] for x in pile_items)
            p_avg_voc = round(p_voc_prod / p_tons, 2) if p_tons > 0 else 0.0
            master_report.append({
                'profile_number': '~EST. PUT PILES',
                'generator': 'STU Cell 34 Put Piles (Estimated Landfill)',
                'win_code': 'PUT PILE',
                'total_trucks': len(pile_items),
                'total_tons': p_tons,
                'avg_voc_ppm': p_avg_voc,
                'scheduled': 0,
                'variance': len(pile_items),
                'is_estimated_vpi': True
            })

    # Calculate Final Tonnage-Weighted Average & Grand Totals
    final_avg_voc = eod_metrics['u35_weighted_voc_ppm'] if eod_metrics else ((voc_x_tons_sum / unit_35_total_tons) if unit_35_total_tons > 0 else 0.0)
    grand_tons = eod_metrics['u35_tons'] if eod_metrics else grand_tons
    grand_trucks = grand_trucks + (len(vpi_items) if vpi_items else 0)
    
    grand_totals = {
        'grand_trucks': grand_trucks, 
        'grand_tons': grand_tons, 
        'grand_avg_voc_ppm': final_avg_voc, 
        'grand_scheduled': total_scheduled
    }
    
    trucks_by_profile = defaultdict(list)
    for t in truck_logs:
        prof_clean = str(t['profile_number'] or '').strip().upper()
        trucks_by_profile[prof_clean].append(t)

    # ---------------------------------------------------------
    # GAP FILLING LOGIC FOR PRINTED COVER SHEET (SAFEGUARDED)
    # ---------------------------------------------------------
    filled_trucks = []
    if truck_logs:
        def get_load_int(t):
            try: return int(t['load_number'])
            except (ValueError, TypeError): return -1
            
        numbered_trucks = [t for t in truck_logs if get_load_int(t) > 0]
        
        if numbered_trucks:
            trucks_by_num = defaultdict(list)
            for t in numbered_trucks:
                trucks_by_num[get_load_int(t)].append(dict(t))
            sorted_load_nums = sorted(trucks_by_num.keys())

            for idx, current_num in enumerate(sorted_load_nums):
                # 1. Add all trucks sharing this load number (never overwrite duplicates)
                for tr_item in trucks_by_num[current_num]:
                    filled_trucks.append(tr_item)

                # 2. Check the gap to the NEXT truck
                if idx < len(sorted_load_nums) - 1:
                    next_num = sorted_load_nums[idx + 1]
                    gap = next_num - current_num - 1
                    
                    if 0 < gap <= 20:
                        # Safe to fill small missing gaps individually
                        for i in range(current_num + 1, next_num):
                            filled_trucks.append({
                                'load_number': str(i),
                                'manifest_number': '---',
                                'profile_number': 'VOID / NOT ISSUED',
                                'sales_order': '',
                                'generator': 'Awaiting Entry / Missing Ticket',
                                'gross_weight': None,
                                'exit_weight': None,
                                'net_weight': None,
                                'cell_location': '---',
                                'grid_location': '---',
                                'time_in': '',
                                'time_out': '',
                                'test_status': 'VOID'
                            })
                    elif gap > 20:
                        # Safeguard: a gap of more than 20 load numbers is likely a data entry error
                        # or test entry. Emit a single summary row to avoid rendering hundreds of empty rows.
                        filled_trucks.append({
                            'load_number': f"{current_num + 1} ➔ {next_num - 1}",
                            'manifest_number': '⚠️ LARGE GAP',
                            'profile_number': 'SYSTEM SAFEGUARD',
                            'sales_order': '',
                            'generator': 'Multiple load numbers skipped to prevent system lag.',
                            'gross_weight': None,
                            'exit_weight': None,
                            'net_weight': None,
                            'cell_location': '---',
                            'grid_location': '---',
                            'time_in': '',
                            'time_out': '',
                            'test_status': 'VOID'
                        })
                        
        # Add any letters/non-numbers (like "12A") at the very end just in case
        for t in truck_logs:
            if get_load_int(t) == -1:
                filled_trucks.append(dict(t))

    return render_template('reports.html', 
                           report_data=master_report, 
                           grand_totals=grand_totals, 
                           selected_date=selected_date, 
                           today_str=today_str, 
                           trucks_by_profile=trucks_by_profile, 
                           all_trucks=filled_trucks,
                           eod_metrics=eod_metrics,
                           vpi_disposals=vpi_items)


@reports_bp.route('/compliance')
def compliance():
    from compliance_services import compute_tonnage_trend_data, get_compliance_overview
    from dtsc_inspection_services import get_dtsc_readiness_dashboard

    today = date.today()
    today_str = today.isoformat()
    today_display = today.strftime('%a, %b %d, %Y').upper()
    start_date = date(today.year, 1, 1).isoformat()
    end_date = today_str
    initial_tab = (request.args.get('tab') or 'tonnage').strip().lower()
    if initial_tab not in ('tonnage', 'search', 'permit', 'regulations', 'checker', 'dtsc'):
        initial_tab = 'tonnage'

    with closing(get_db_connection()) as conn:
        initial_trend = compute_tonnage_trend_data(conn, target_date=today_str)
        initial_overview = get_compliance_overview(conn)
        initial_dtsc = get_dtsc_readiness_dashboard(conn)

    return render_template(
        'compliance.html',
        start_date=start_date,
        end_date=end_date,
        today_str=today_str,
        today_display=today_display,
        active_dept='compliance',
        active_page='compliance',
        dept_title='COMPLIANCE PORTAL',
        primary_cta_url=f'/reports?date={today_str}',
        primary_cta_label='Daily Reports',
        initial_trend=initial_trend,
        initial_overview=initial_overview,
        initial_dtsc=initial_dtsc,
        initial_tab=initial_tab,
    )


@reports_bp.route('/api/compliance/tonnage_trend')
def api_compliance_tonnage_trend():
    from compliance_services import clear_excel_cache, compute_tonnage_trend_data

    target_date = request.args.get('date') or date.today().isoformat()
    inc_sat_arg = request.args.get('include_saturdays')
    annual_cap_arg = request.args.get('annual_cap')
    refresh_arg = str(request.args.get('refresh', '0')).strip().lower()

    if refresh_arg in ('1', 'true', 'yes'):
        clear_excel_cache()

    annual_cap_override = None
    if annual_cap_arg is not None and str(annual_cap_arg).strip() != '':
        try:
            annual_cap_override = float(annual_cap_arg)
        except (ValueError, TypeError):
            annual_cap_override = None

    with closing(get_db_connection()) as conn:
        payload = compute_tonnage_trend_data(
            conn,
            target_date=target_date,
            include_saturdays=inc_sat_arg,
            annual_cap_override=annual_cap_override,
        )
    return jsonify({'success': True, **payload})


@reports_bp.route('/api/compliance/overview')
def api_compliance_overview():
    from compliance_services import get_compliance_overview

    with closing(get_db_connection()) as conn:
        payload = get_compliance_overview(conn)
    return jsonify({'success': True, **payload})


@reports_bp.route('/api/compliance/waste_check')
def api_compliance_waste_check():
    from compliance_services import check_waste_codes

    q = request.args.get('q', '')
    return jsonify({'success': True, **check_waste_codes(q)})


@reports_bp.route('/api/compliance/search', methods=['GET'])
def api_compliance_range_search():
    from compliance_search_services import run_compliance_range_search

    with closing(get_db_connection()) as conn:
        payload = run_compliance_range_search(conn, request.args.to_dict())
    return jsonify({'success': True, **payload})


@reports_bp.route('/api/compliance/search/detail', methods=['GET'])
def api_compliance_search_detail():
    from compliance_search_services import get_compliance_record_detail

    source_type = (request.args.get('source') or '').strip()
    record_id = (request.args.get('id') or '').strip()
    try:
        with closing(get_db_connection()) as conn:
            detail = get_compliance_record_detail(conn, source_type, record_id)
        return jsonify({'success': True, **detail})
    except ValueError as exc:
        return jsonify({'success': False, 'error': str(exc)}), 404


@reports_bp.route('/api/compliance/search/export_excel', methods=['GET'])
def api_compliance_search_export_excel():
    from compliance_search_services import export_compliance_search_excel

    with closing(get_db_connection()) as conn:
        output, filename = export_compliance_search_excel(conn, request.args.to_dict())
    return send_file(
        output,
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        as_attachment=True,
        download_name=filename,
    )


@reports_bp.route('/api/compliance/search/export_csv', methods=['GET'])
def api_compliance_search_export_csv():
    from compliance_search_services import export_compliance_search_csv

    view_mode = (request.args.get('view') or 'records').strip().lower()
    with closing(get_db_connection()) as conn:
        csv_bytes, filename = export_compliance_search_csv(conn, request.args.to_dict(), view_mode=view_mode)
    return send_file(
        BytesIO(csv_bytes),
        mimetype='text/csv; charset=utf-8',
        as_attachment=True,
        download_name=filename,
    )


@reports_bp.route('/compliance/permit_doc/<doc_id>')
def serve_compliance_permit_doc(doc_id):
    from compliance_services import resolve_permit_doc

    file_path, filename = resolve_permit_doc(doc_id)
    if not file_path:
        abort(404)
    return send_file(
        file_path,
        mimetype='application/pdf',
        as_attachment=False,
        download_name=filename,
    )


# ---------------------------------------------------------------------------
# DTSC GENERAL INSPECTION READINESS & AUDIT HUB ROUTES (21 non-PII items)
# ---------------------------------------------------------------------------

def _dtsc_client_ip():
    return (request.remote_addr or '').strip()


@reports_bp.route('/api/compliance/dtsc/dashboard', methods=['GET'])
def api_compliance_dtsc_dashboard():
    from dtsc_inspection_services import get_dtsc_readiness_dashboard

    with closing(get_db_connection()) as conn:
        dashboard = get_dtsc_readiness_dashboard(conn)
    return jsonify({'success': True, **dashboard})


@reports_bp.route('/api/compliance/dtsc/item/<int:item_num>/live', methods=['GET'])
def api_compliance_dtsc_live(item_num):
    from dtsc_inspection_services import get_live_item_dataset

    start_d = (request.args.get('start_date') or '').strip() or None
    end_d = (request.args.get('end_date') or '').strip() or None
    try:
        with closing(get_db_connection()) as conn:
            dataset = get_live_item_dataset(conn, item_num, start_date=start_d, end_date=end_d)
        return jsonify({'success': True, **dataset})
    except ValueError as exc:
        return jsonify({'success': False, 'error': str(exc)}), 400


@reports_bp.route('/api/compliance/dtsc/item/<int:item_num>/export', methods=['GET'])
def api_compliance_dtsc_export_csv(item_num):
    from dtsc_inspection_services import export_live_item_csv

    start_d = (request.args.get('start_date') or '').strip() or None
    end_d = (request.args.get('end_date') or '').strip() or None
    try:
        with closing(get_db_connection()) as conn:
            csv_bytes, filename = export_live_item_csv(conn, item_num, start_date=start_d, end_date=end_d)
        return send_file(
            BytesIO(csv_bytes),
            mimetype='text/csv; charset=utf-8',
            as_attachment=True,
            download_name=filename,
        )
    except ValueError as exc:
        return jsonify({'success': False, 'error': str(exc)}), 400


@reports_bp.route('/api/compliance/dtsc/manifest_lookup', methods=['GET'])
def api_compliance_dtsc_manifest_lookup():
    from dtsc_inspection_services import lookup_manifest_audit_packets

    q = (request.args.get('q') or '').strip()
    with closing(get_db_connection()) as conn:
        result = lookup_manifest_audit_packets(conn, q)
    return jsonify({'success': True, **result})


@reports_bp.route('/api/compliance/dtsc/manifest_lookup/export', methods=['GET'])
def api_compliance_dtsc_manifest_export():
    from dtsc_inspection_services import export_manifest_audit_csv

    q = (request.args.get('q') or '').strip()
    with closing(get_db_connection()) as conn:
        csv_bytes, filename = export_manifest_audit_csv(conn, q)
    return send_file(
        BytesIO(csv_bytes),
        mimetype='text/csv; charset=utf-8',
        as_attachment=True,
        download_name=filename,
    )


@reports_bp.route('/compliance/dtsc/doc/<int:doc_id>', methods=['GET'])
def serve_compliance_dtsc_doc(doc_id):
    import mimetypes
    from dtsc_inspection_services import resolve_dtsc_document_path

    with closing(get_db_connection()) as conn:
        row = conn.execute('SELECT * FROM dtsc_inspection_docs WHERE id = ?', (doc_id,)).fetchone()
    if not row:
        abort(404)
    file_path = resolve_dtsc_document_path(row['stored_rel_path'])
    if not file_path:
        abort(404)
    guessed_mime, _ = mimetypes.guess_type(row['original_filename'])
    mimetype = guessed_mime or row['mime_type'] or 'application/octet-stream'
    force_dl = str(request.args.get('download', '0')).strip().lower() in ('1', 'true', 'yes')
    return send_file(
        file_path,
        mimetype=mimetype,
        as_attachment=force_dl,
        download_name=row['original_filename'],
    )


@reports_bp.route('/api/compliance/dtsc/export_packet_zip', methods=['GET'])
def api_compliance_dtsc_export_packet_zip():
    from dtsc_inspection_services import build_dtsc_inspection_packet_zip

    with closing(get_db_connection()) as conn:
        zip_bytes, filename = build_dtsc_inspection_packet_zip(conn)
    return send_file(
        BytesIO(zip_bytes),
        mimetype='application/zip',
        as_attachment=True,
        download_name=filename,
    )


@reports_bp.route('/api/compliance/dtsc/item/<int:item_num>', methods=['POST'])
def api_compliance_dtsc_update_item(item_num):
    from routes_admin import is_admin_authenticated
    if not is_admin_authenticated():
        return jsonify({'success': False, 'error': 'Admin authentication required.'}), 401

    from dtsc_inspection_services import get_dtsc_readiness_dashboard, update_dtsc_item

    payload = request.get_json(silent=True) or request.form.to_dict()
    try:
        with closing(get_db_connection()) as conn:
            saved = update_dtsc_item(conn, item_num, payload, ip_address=_dtsc_client_ip())
            dashboard = get_dtsc_readiness_dashboard(conn)
        return jsonify({'success': True, 'item': saved, 'dashboard': dashboard})
    except ValueError as exc:
        return jsonify({'success': False, 'error': str(exc)}), 400


@reports_bp.route('/api/compliance/dtsc/item/<int:item_num>/upload', methods=['POST'])
def api_compliance_dtsc_upload_doc(item_num):
    from routes_admin import is_admin_authenticated
    if not is_admin_authenticated():
        return jsonify({'success': False, 'error': 'Admin authentication required.'}), 401

    from dtsc_inspection_services import get_dtsc_readiness_dashboard, upload_dtsc_document

    uploaded = request.files.get('file')
    if not uploaded or not uploaded.filename:
        return jsonify({'success': False, 'error': 'Please choose a document to upload.'}), 400
    raw_bytes = uploaded.read()
    doc_label = (request.form.get('doc_label') or '').strip()
    effective_date = (request.form.get('effective_date') or '').strip()
    try:
        with closing(get_db_connection()) as conn:
            doc = upload_dtsc_document(
                conn,
                item_num=item_num,
                filename=uploaded.filename,
                raw_bytes=raw_bytes,
                mime_type=uploaded.mimetype or 'application/pdf',
                doc_label=doc_label,
                effective_date=effective_date,
                ip_address=_dtsc_client_ip(),
            )
            dashboard = get_dtsc_readiness_dashboard(conn)
        return jsonify({'success': True, 'document': doc, 'dashboard': dashboard})
    except ValueError as exc:
        return jsonify({'success': False, 'error': str(exc)}), 400


@reports_bp.route('/api/compliance/dtsc/doc/<int:doc_id>/delete', methods=['POST'])
def api_compliance_dtsc_delete_doc(doc_id):
    from routes_admin import is_admin_authenticated
    if not is_admin_authenticated():
        return jsonify({'success': False, 'error': 'Admin authentication required.'}), 401

    from dtsc_inspection_services import delete_dtsc_document, get_dtsc_readiness_dashboard

    try:
        with closing(get_db_connection()) as conn:
            deleted = delete_dtsc_document(conn, doc_id, ip_address=_dtsc_client_ip())
            dashboard = get_dtsc_readiness_dashboard(conn)
        return jsonify({'success': True, 'deleted': deleted, 'dashboard': dashboard})
    except ValueError as exc:
        return jsonify({'success': False, 'error': str(exc)}), 404


def parse_voc_filename_date(fname):
    if fname.startswith('~$') or fname.startswith('.'):
        return None
    base = re.sub(r'\.+[xX][lL][sS][xX]?$', '', fname).strip().upper()
    base = re.sub(r'[\s_]*VOC$', '', base).strip()
    
    m_emb = re.search(r'(\d{1,2})[\-_/](\d{1,2})[\-_/](20\d{2})', base)
    if m_emb:
        m, d, yyyy = m_emb.groups()
        return f"{yyyy}-{int(m):02d}-{int(d):02d}"

    m_emb8 = re.search(r'(\d{2})(\d{2})(20\d{2})', base)
    if m_emb8:
        mm, dd, yyyy = m_emb8.groups()
        return f"{yyyy}-{mm}-{dd}"

    m2 = re.match(r'^(\d{1})(\d{2})(20\d{2})$', base)
    if m2:
        m, dd, yyyy = m2.groups()
        return f"{yyyy}-0{m}-{dd}"
        
    m3 = re.match(r'^(\d{2})(\d{2})(\d{2})$', base)
    if m3:
        mm, dd, yy = m3.groups()
        return f"20{yy}-{mm}-{dd}"

    return None

_VOC_FILE_CACHE = {}
_VOC_CACHE_TIME = None

def get_voc_file_counts(force_refresh=False):
    global _VOC_FILE_CACHE, _VOC_CACHE_TIME
    now = datetime.now()
    cache_path = os.path.join(os.path.dirname(__file__), 'voc_cache.json')

    if not force_refresh and _VOC_FILE_CACHE and _VOC_CACHE_TIME and (now - _VOC_CACHE_TIME).total_seconds() < 300:
        return _VOC_FILE_CACHE

    existing_counts = {}
    existing_mtimes = {}
    if os.path.exists(cache_path):
        try:
            with open(cache_path, 'r', encoding='utf-8') as f:
                data = json.load(f) or {}
                existing_counts = data.get('counts_by_date', {}) or {}
                existing_mtimes = data.get('mtimes_by_file', {}) or {}
                if not force_refresh and existing_counts:
                    last_upd = data.get('last_updated')
                    try:
                        if last_upd and (now - datetime.fromisoformat(last_upd)).total_seconds() < 300:
                            _VOC_FILE_CACHE = existing_counts
                            _VOC_CACHE_TIME = now
                            return _VOC_FILE_CACHE
                    except Exception:
                        pass
        except Exception:
            pass

    counts_by_date = dict(existing_counts) if not force_refresh else {}
    mtimes_by_file = dict(existing_mtimes) if not force_refresh else {}
    from tonnage_services import VOC_TONNAGE_BASE_DIR
    cur_yr = date.today().year
    voc_folders = [os.path.join(VOC_TONNAGE_BASE_DIR, f'{yr}VOC') for yr in (cur_yr - 1, cur_yr)]
    for voc_folder in voc_folders:
        if not os.path.isdir(voc_folder):
            continue
        try:
            with os.scandir(voc_folder) as it:
                for entry in it:
                    fname = entry.name
                    if fname.startswith('~$') or not (fname.lower().endswith('.xlsx') or fname.lower().endswith('.xls')):
                        continue
                    iso_date = parse_voc_filename_date(fname)
                    if not iso_date:
                        continue
                    try:
                        mtime = entry.stat().st_mtime
                    except OSError:
                        continue
                    if not force_refresh and mtimes_by_file.get(fname) == mtime and iso_date in counts_by_date:
                        continue
                    try:
                        wb = openpyxl.load_workbook(entry.path, data_only=True, read_only=True)
                        cnt = 0
                        for sname in ['35', 'NON-VOC']:
                            if sname not in wb.sheetnames:
                                continue
                            ws = wb[sname]
                            h_found = False
                            app_idx = None
                            for r in ws.iter_rows(values_only=True):
                                if not r:
                                    continue
                                r_str = [str(cell or '').strip().upper() for cell in r]
                                if 'APPROVAL #' in r_str or 'APPROVAL#' in r_str:
                                    h_found = True
                                    app_idx = r_str.index('APPROVAL #') if 'APPROVAL #' in r_str else r_str.index('APPROVAL#')
                                    continue
                                if h_found and app_idx is not None and len(r) > app_idx:
                                    p = str(r[app_idx] or '').strip().upper()
                                    if is_valid_profile_entry(p):
                                        cnt += 1
                        wb.close()
                        if cnt > 0:
                            counts_by_date[iso_date] = cnt
                        mtimes_by_file[fname] = mtime
                    except Exception:
                        pass
        except OSError:
            pass

    _VOC_FILE_CACHE = counts_by_date
    _VOC_CACHE_TIME = now
    try:
        with open(cache_path, 'w', encoding='utf-8') as f:
            json.dump({'counts_by_date': _VOC_FILE_CACHE, 'mtimes_by_file': mtimes_by_file, 'last_updated': now.isoformat()}, f, indent=2)
    except Exception:
        pass
    return _VOC_FILE_CACHE

@reports_bp.route('/api/compliance/data')
def compliance_data():
    report_type = request.args.get('report_type', 'variance')
    start_str = request.args.get('start_date')
    end_str = request.args.get('end_date')
    include_weekends = request.args.get('include_weekends', 'false').lower() == 'true'
    force_refresh = request.args.get('refresh', 'false').lower() == 'true'
    
    if not start_str or not end_str:
        return jsonify({'error': 'Missing dates'}), 400
        
    try:
        start_dt = datetime.strptime(start_str, '%Y-%m-%d').date()
        end_dt = datetime.strptime(end_str, '%Y-%m-%d').date()
    except ValueError:
        return jsonify({'error': 'Invalid date format'}), 400
        
    # Generate all dates in range
    date_list = []
    curr = start_dt
    while curr <= end_dt:
        date_list.append(curr.isoformat())
        curr += timedelta(days=1)
        
    with closing(get_db_connection()) as conn:
        if report_type == 'variance':
            # 1. Scheduled
            sched_rows = conn.execute('''
                SELECT schedule_date, SUM(load_count) as scheduled
                FROM daily_schedule
                WHERE schedule_date BETWEEN ? AND ?
                GROUP BY schedule_date
            ''', (start_str, end_str)).fetchall()
            sched_map = {r['schedule_date']: r['scheduled'] for r in sched_rows}
            
            # 2. Actual
            actual_rows = conn.execute('''
                SELECT date_received, COUNT(id) as actual
                FROM truck_logs
                WHERE date_received BETWEEN ? AND ? AND UPPER(COALESCE(test_status, '')) NOT IN ('REJECTED', 'VOID', 'VOIDED')
                GROUP BY date_received
            ''', (start_str, end_str)).fetchall()
            actual_map = {r['date_received']: r['actual'] for r in actual_rows}
            
            # Merge 2026VOC file counts — use the HIGHER of truck_logs vs VOC file
            voc_file_counts = get_voc_file_counts(force_refresh=force_refresh)
            for iso_date in date_list:
                voc_cnt = voc_file_counts.get(iso_date, 0)
                db_cnt = actual_map.get(iso_date, 0)
                if voc_cnt > db_cnt:
                    actual_map[iso_date] = voc_cnt
            
            # Known facility holidays computed dynamically across requested year span
            from domain_metrics import get_facility_holidays
            FACILITY_HOLIDAYS = set()
            for _yr in range(start_dt.year, end_dt.year + 1):
                FACILITY_HOLIDAYS.update(get_facility_holidays(_yr))
            exclude_holidays = request.args.get('exclude_holidays', 'false').lower() == 'true'
            
            raw_labels = date_list
            raw_scheduled = [sched_map.get(d, 0) for d in raw_labels]
            raw_actual = [actual_map.get(d, 0) for d in raw_labels]
            raw_variance = [raw_actual[i] - raw_scheduled[i] for i in range(len(raw_labels))]
            
            labels = []
            scheduled_data = []
            actual_data = []
            variance_data = []
            table_data = []

            for i, d in enumerate(raw_labels):
                s = raw_scheduled[i]
                a = raw_actual[i]
                v = raw_variance[i]
                
                # Exclude 0/0 weekend or non-operating days if include_weekends is false
                if not include_weekends and s == 0 and a == 0:
                    continue
                
                # Exclude holidays if toggle is on
                if exclude_holidays and d in FACILITY_HOLIDAYS:
                    continue
                    
                labels.append(d)
                scheduled_data.append(s)
                actual_data.append(a)
                variance_data.append(v)
                table_data.append({
                    'date': d, 'scheduled': s, 'actual': a, 'variance': f"{v:+d}"
                })

            # Summary Metrics
            total_sched = sum(raw_scheduled)
            total_act = sum(raw_actual)
            net_variance = total_act - total_sched
            
            avg_variance = round(net_variance / len(labels), 1) if labels else 0
            
            summary = {
                'kpi1_val': total_sched, 'kpi1_label': 'Total Scheduled',
                'kpi2_val': total_act, 'kpi2_label': 'Total Actual Weighed',
                'kpi3_val': f"{net_variance:+d}", 'kpi3_label': 'Net Variance',
                'kpi4_val': avg_variance, 'kpi4_label': 'Avg Daily Variance' + ('' if include_weekends else ' (Active Days)')
            }
            
            return jsonify({
                'labels': labels,
                'datasets': [
                    {'label': 'Scheduled Loads', 'data': scheduled_data},
                    {'label': 'Actual Loads', 'data': actual_data},
                    {'label': 'Variance', 'data': variance_data}
                ],
                'summary': summary,
                'table_data': table_data
            })
            
        elif report_type == 'traffic':
            traffic_rows = conn.execute('''
                SELECT date_received, COUNT(id) as traffic
                FROM truck_logs
                WHERE date_received BETWEEN ? AND ? AND UPPER(COALESCE(test_status, '')) NOT IN ('REJECTED', 'VOID', 'VOIDED')
                GROUP BY date_received
            ''', (start_str, end_str)).fetchall()
            traffic_map = {r['date_received']: r['traffic'] for r in traffic_rows}
            
            labels = date_list
            counts = [traffic_map.get(d, 0) for d in labels]
            
            # Summary metrics
            total_trucks = sum(counts)
            avg_daily = round(total_trucks / len(labels), 1) if labels else 0
            max_daily = max(counts) if counts else 0
            
            # Find busiest day
            busiest_day = 'N/A'
            if counts:
                busiest_idx = counts.index(max_daily)
                busiest_day = labels[busiest_idx]
                
            summary = {
                'kpi1_val': total_trucks, 'kpi1_label': 'Total Trucks Weighed',
                'kpi2_val': avg_daily, 'kpi2_label': 'Avg Daily Trucks',
                'kpi3_val': max_daily, 'kpi3_label': 'Busiest Day Traffic',
                'kpi4_val': busiest_day, 'kpi4_label': 'Busiest Day Date'
            }
            
            table_data = [{'date': d, 'count': counts[i]} for i, d in enumerate(labels)]
            
            return jsonify({
                'labels': labels,
                'datasets': [
                    {'label': 'Total Checked-in Trucks', 'data': counts}
                ],
                'summary': summary,
                'table_data': table_data
            })
            
        elif report_type == 'tonnage_ytd':
            from tonnage_services import auto_sync_tonnage_report_if_modified, get_authoritative_vpi_disposals_by_date
            try:
                auto_sync_tonnage_report_if_modified(conn=conn)
            except Exception as sync_ex:
                print(f"Warning auto-syncing Tonnage Report in tonnage_ytd: {sync_ex}")

            # Aggregation query (normalized lbs -> tons, open WEIGHED IN excluded, deduplicated profiles join)
            from domain_metrics import classify_wmu_bucket, sql_normalized_tons_expr
            tons_sql = sql_normalized_tons_expr('t')
            rows = conn.execute(f'''
                SELECT t.date_received, t.cell_location, t.profile_number, p.win_code, SUM({tons_sql}) as tons
                FROM truck_logs t
                LEFT JOIN profiles p ON p.rowid = (
                    SELECT p2.rowid FROM profiles p2
                    WHERE TRIM(UPPER(p2.profile_number)) = TRIM(UPPER(t.profile_number))
                    ORDER BY COALESCE(p2.is_user_modified, 0) DESC, p2.rowid DESC
                    LIMIT 1
                )
                WHERE t.date_received BETWEEN ? AND ?
                  AND t.exit_weight IS NOT NULL
                  AND UPPER(COALESCE(t.test_status, '')) NOT IN ('REJECTED', 'VOID', 'VOIDED')
                GROUP BY t.date_received, t.cell_location, t.profile_number, p.win_code
                ORDER BY t.date_received ASC
            ''', (start_str, end_str)).fetchall()
            
            labels = date_list
            # Pre-populate daily bins
            daily_wmu35 = {d: 0.0 for d in labels}
            daily_wmu31 = {d: 0.0 for d in labels}
            daily_stu = {d: 0.0 for d in labels}
            daily_landfill = {d: 0.0 for d in labels}
            
            for r in rows:
                d = r['date_received']
                if d not in daily_wmu35:
                    continue
                wmu = str(r['cell_location'] or '').strip().upper()
                prof_up = str(r['profile_number'] or '').strip().upper()
                tons = float(r['tons'] or 0.0)
                bucket = classify_wmu_bucket(r['cell_location'], win_code=r['win_code'], include_drum=True)
                if bucket == 'U35' and (
                    prof_up in ('CHDRUMLOAD', 'EMDRUMLOAD', 'GEDRUMLOAD')
                    or 'DHSA' in wmu
                    or 'LABPACK' in wmu
                ):
                    bucket = 'DRUM'

                if bucket == 'U31':
                    daily_wmu31[d] += tons
                elif bucket == 'STU':
                    daily_stu[d] += tons
                elif bucket == 'DRUM':
                    # Inbound DHSA drum loads counted upon VPI disposal into WMU 35, not at gate arrival
                    continue
                elif wmu.startswith('35') or wmu == '':
                    daily_wmu35[d] += tons
                else:
                    daily_landfill[d] += tons

            # Add authoritative STU->35 / VPI disposal tonnage to WMU 35 (Tonnage Report takes precedence over VPI estimates)
            try:
                auth_vpi_ytd = get_authoritative_vpi_disposals_by_date(conn, start_str, end_str, end_exclusive=False)
                for v_date, v_info in auth_vpi_ytd.items():
                    if v_date in daily_wmu35:
                        daily_wmu35[v_date] += v_info['total_tons']
            except Exception as vex:
                print(f"Warning aggregating authoritative VPI disposals for tonnage_ytd: {vex}")
            
            # Compute running cumulative sums (YTD Curves)
            cum_wmu35, cum_wmu31, cum_stu, cum_landfill = [], [], [], []
            sum35, sum31, sum_s, sum_l = 0.0, 0.0, 0.0, 0.0
            
            for d in labels:
                sum35 += daily_wmu35[d]
                sum31 += daily_wmu31[d]
                sum_s += daily_stu[d]
                sum_l += daily_landfill[d]
                cum_wmu35.append(round(sum35, 2))
                cum_wmu31.append(round(sum31, 2))
                cum_stu.append(round(sum_s, 2))
                cum_landfill.append(round(sum_l, 2))
                
            # Exclude inbound STU / Decon (sum_s) from Total YTD so STU waste is counted once when transferred to WMU 35
            grand_total = round(sum35 + sum31 + sum_l, 2)
            
            summary = {
                'kpi1_val': f"{grand_total:,.2f} Tons", 'kpi1_label': 'Total YTD Tonnage',
                'kpi2_val': f"{sum35:,.2f} Tons", 'kpi2_label': 'WMU 35 Total',
                'kpi3_val': f"{sum31:,.2f} Tons", 'kpi3_label': 'WMU 31 Total',
                'kpi4_val': f"{sum_s:,.2f} Tons", 'kpi4_label': 'STU / Decon Total'
            }
            
            table_data = []
            for i, d in enumerate(labels):
                table_data.append({
                    'date': d,
                    'wmu35': f"{cum_wmu35[i]:,.2f}",
                    'wmu31': f"{cum_wmu31[i]:,.2f}",
                    'stu': f"{cum_stu[i]:,.2f}",
                    'landfill': f"{cum_landfill[i]:,.2f}",
                    'total': f"{(cum_wmu35[i] + cum_wmu31[i] + cum_landfill[i]):,.2f}"
                })
                
            return jsonify({
                'labels': labels,
                'datasets': [
                    {'label': 'WMU 35 Cumulative', 'data': cum_wmu35},
                    {'label': 'WMU 31 Cumulative', 'data': cum_wmu31},
                    {'label': 'STU / Decon Cumulative', 'data': cum_stu},
                    {'label': 'Landfill / Other Cumulative', 'data': cum_landfill}
                ],
                'summary': summary,
                'table_data': table_data
            })
            
        elif report_type == 'timings':
            rows = conn.execute('''
                SELECT time_in, COUNT(id) as count
                FROM truck_logs
                WHERE date_received BETWEEN ? AND ? AND time_in IS NOT NULL AND time_in != '' AND UPPER(COALESCE(test_status, '')) NOT IN ('REJECTED', 'VOID', 'VOIDED')
                GROUP BY time_in
            ''', (start_str, end_str)).fetchall()
            
            # Map hours 00 to 23
            hourly_counts = {f"{h:02d}": 0 for h in range(24)}
            for r in rows:
                time_str = r['time_in']
                try:
                    hour_part = time_str.split(':')[0].strip()
                    if hour_part.isdigit():
                        h_int = int(hour_part)
                        if 0 <= h_int < 24:
                            hourly_counts[f"{h_int:02d}"] += r['count']
                except (ValueError, TypeError, AttributeError):
                    pass
            
            # Select working hours range to show in chart for clean design (e.g. 06:00 to 18:00)
            hours_keys = [f"{h:02d}" for h in range(6, 19)]
            labels = [f"{h}:00" for h in hours_keys]
            counts = [hourly_counts[h] for h in hours_keys]
            
            total_weighed = sum(hourly_counts.values())
            
            # Find peak hour
            peak_val = max(counts) if counts else 0
            peak_hour = 'N/A'
            if peak_val > 0:
                peak_idx = counts.index(peak_val)
                peak_hour = labels[peak_idx]
                
            summary = {
                'kpi1_val': total_weighed, 'kpi1_label': 'Total Checked-in Trucks',
                'kpi2_val': peak_hour, 'kpi2_label': 'Busiest Hour (Peak)',
                'kpi3_val': peak_val, 'kpi3_label': 'Peak Hour Truck Volume',
                'kpi4_val': f"{round((peak_val/total_weighed*100) if total_weighed > 0 else 0)}%", 'kpi4_label': 'Peak Hour Traffic Ratio'
            }
            
            table_data = [{'hour': labels[i], 'count': counts[i]} for i, h in enumerate(labels)]
            
            return jsonify({
                'labels': labels,
                'datasets': [
                    {'label': 'Truck Entry Count', 'data': counts}
                ],
                'summary': summary,
                'table_data': table_data
            })
            
        elif report_type == 'norm':
            # Retrieve NORM loads (profiles with win_code = 'CNON') using canonical deduplicated profiles join
            from domain_metrics import compute_ticket_tons_and_lbs
            rows = conn.execute('''
                SELECT t.id, t.date_received, t.profile_number, t.load_number, t.manifest_number, 
                       t.net_weight, t.gross_weight, t.exit_weight, t.test_status, t.cell_location, p.generator
                FROM truck_logs t
                INNER JOIN profiles p ON p.rowid = (
                    SELECT p2.rowid FROM profiles p2
                    WHERE TRIM(UPPER(p2.profile_number)) = TRIM(UPPER(t.profile_number))
                    ORDER BY COALESCE(p2.is_user_modified, 0) DESC, p2.rowid DESC
                    LIMIT 1
                )
                WHERE UPPER(COALESCE(p.win_code, '')) = 'CNON'
                  AND t.date_received BETWEEN ? AND ?
                  AND UPPER(COALESCE(t.test_status, '')) NOT IN ('REJECTED', 'VOID', 'VOIDED')
                ORDER BY t.date_received ASC, CAST(t.load_number AS INTEGER) ASC
            ''', (start_str, end_str)).fetchall()

            labels = date_list
            daily_counts = {d: 0 for d in labels}
            total_tons = 0.0
            unique_profiles = set()
            
            table_data = []
            for r in rows:
                d = r['date_received']
                if d in daily_counts:
                    daily_counts[d] += 1
                unique_profiles.add(r['profile_number'])
                r_tons, _ = compute_ticket_tons_and_lbs(r['net_weight'], r['gross_weight'], r['exit_weight'], r['test_status'])
                total_tons += r_tons
                
                table_data.append({
                    'date': d,
                    'profile_number': r['profile_number'],
                    'load_number': r['load_number'],
                    'manifest_number': r['manifest_number'] or '---',
                    'generator': r['generator'] or 'Unknown Generator',
                    'weight': f"{r_tons:.2f}",
                    'cell_location': r['cell_location'] or '---'
                })

            counts = [daily_counts[d] for d in labels]
            total_norm_loads = len(rows)
            
            busiest_day = 'N/A'
            max_daily = max(counts) if counts else 0
            if max_daily > 0:
                busiest_idx = counts.index(max_daily)
                busiest_day = labels[busiest_idx]

            summary = {
                'kpi1_val': total_norm_loads, 'kpi1_label': 'Total NORM Loads',
                'kpi2_val': len(unique_profiles), 'kpi2_label': 'Unique Profiles',
                'kpi3_val': f"{total_tons:,.2f} Tons", 'kpi3_label': 'Total NORM Tonnage',
                'kpi4_val': busiest_day if max_daily > 0 else 'None', 'kpi4_label': 'Busiest NORM Day'
            }

            return jsonify({
                'labels': labels,
                'datasets': [
                    {'label': 'NORM Loads Checked-in', 'data': counts}
                ],
                'summary': summary,
                'table_data': table_data
            })
            
    return jsonify({'error': 'Invalid report type'}), 400


@reports_bp.route('/api/compliance/export_excel')
def compliance_export_excel():
    report_type = request.args.get('report_type', 'variance')
    start_str = request.args.get('start_date')
    end_str = request.args.get('end_date')
    include_weekends = request.args.get('include_weekends', 'false').lower() == 'true'
    exclude_holidays = request.args.get('exclude_holidays', 'false').lower() == 'true'
    force_refresh = request.args.get('refresh', 'false').lower() == 'true'
    
    if not start_str or not end_str:
        return jsonify({'error': 'Missing dates'}), 400
        
    try:
        output, filename = generate_compliance_excel(
            report_type=report_type, start_str=start_str, end_str=end_str,
            include_weekends=include_weekends, exclude_holidays=exclude_holidays,
            force_refresh=force_refresh, get_voc_file_counts_fn=get_voc_file_counts
        )
    except ValueError as ve:
        return jsonify({'error': str(ve)}), 400
    return send_file(
        output,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name=filename
    )


@reports_bp.route('/api/compliance/export_profile_variance')
@reports_bp.route('/api/compliance/export_profile_variance_excel')
def export_profile_variance():
    limit = request.args.get('limit', 20, type=int)
    default_start = f"{date.today().year}-01-01"
    start_date = request.args.get('start_date', default_start)
    end_date = request.args.get('end_date', datetime.now().strftime('%Y-%m-%d'))
    output, filename = generate_profile_variance_excel(start_date=start_date, end_date=end_date, limit=limit)
    return send_file(
        output,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name=filename
    )


@reports_bp.route('/api/eod_digest/preview')
def api_eod_digest_preview():
    target_date = request.args.get('date', date.today().isoformat())
    subject, html_body, metrics = build_eod_digest_html(target_date)
    try:
        from admin_services import get_email_digest_settings
        configured_recip = get_email_digest_settings().get('recipients') or DEFAULT_RECIPIENT
    except Exception:
        configured_recip = DEFAULT_RECIPIENT
    return jsonify({
        'success': True,
        'date': target_date,
        'subject': subject,
        'html': html_body,
        'default_recipients': configured_recip,
        'metrics': metrics
    })


@reports_bp.route('/api/eod_digest/send', methods=['POST'])
def api_eod_digest_send():
    data = request.get_json(silent=True) or request.form.to_dict()
    target_date = data.get('date') or date.today().isoformat()
    requested_recipient = (data.get('recipient') or '').strip()
    try:
        from admin_services import get_email_digest_settings
        configured_recip = (get_email_digest_settings().get('recipients') or DEFAULT_RECIPIENT).strip()
    except Exception:
        configured_recip = DEFAULT_RECIPIENT

    if requested_recipient and requested_recipient.lower() != configured_recip.lower():
        from routes_admin import is_admin_authenticated
        if not is_admin_authenticated():
            return jsonify({
                'status': 'error',
                'success': False,
                'error': 'Admin authentication required to send to custom recipients.',
                'message': 'Admin authentication required to send to custom recipients.',
                'login_url': '/admin/login',
            }), 401
        recipient = requested_recipient
    else:
        recipient = configured_recip

    sent = generate_and_send_las_digest(target_date=target_date, recipient=recipient)
    return jsonify({
        'success': bool(sent),
        'message': 'EOD Operations & LAS Digest email dispatched successfully!' if sent else 'Email logged to local fallback log (email_alerts.log)',
        'recipient': recipient,
        'date': target_date
    })


@reports_bp.route('/api/reports/live_metrics', methods=['GET'])
def api_live_metrics():
    target_date = request.args.get('date', date.today().isoformat())
    inc_sat_param = request.args.get('include_saturdays')
    inc_sat = None
    if inc_sat_param is not None and str(inc_sat_param).strip() != '':
        inc_sat = str(inc_sat_param).lower() in ('1', 'true', 'yes')

    with closing(get_db_connection()) as conn:
        metrics = compute_daily_eod_metrics(conn, target_date, include_saturdays=inc_sat)

    return jsonify({
        'success': True,
        'date': target_date,
        'metrics': metrics
    })


@reports_bp.route('/api/reports/cap_config', methods=['POST'])
def api_cap_config():
    from routes_admin import is_admin_authenticated
    if not is_admin_authenticated():
        return jsonify({'status': 'error', 'success': False, 'error': 'Admin authentication required.', 'message': 'Admin authentication required.', 'login_url': '/admin/login'}), 401
    data = request.get_json(silent=True) or request.form.to_dict()
    target_date = data.get('date', date.today().isoformat())

    with closing(get_db_connection()) as conn:
        # Check current config values
        cur_annual = 352100.0
        cur_q1_q3 = 300142.77
        for row in conn.execute("SELECT config_key, config_val FROM tonnage_q4_config").fetchall():
            if row['config_key'] == 'annual_cap': cur_annual = float(row['config_val'])
            elif row['config_key'] == 'q1_q3_actual': cur_q1_q3 = float(row['config_val'])

        annual_cap = data.get('annual_cap')
        if annual_cap is not None and str(annual_cap).strip() != '':
            try:
                cur_annual = float(annual_cap)
                conn.execute("INSERT OR REPLACE INTO tonnage_q4_config (config_key, config_val, description) VALUES ('annual_cap', ?, 'Unit 35 Annual Permit Cap')", (cur_annual,))
            except (ValueError, TypeError):
                pass

        q1_q3_actual = data.get('q1_q3_actual')
        if q1_q3_actual is not None and str(q1_q3_actual).strip() != '':
            try:
                cur_q1_q3 = float(q1_q3_actual)
                conn.execute("INSERT OR REPLACE INTO tonnage_q4_config (config_key, config_val, description) VALUES ('q1_q3_actual', ?, 'Total processed Unit 35 Q1-Q3')", (cur_q1_q3,))
            except (ValueError, TypeError):
                pass

        # Update q4_initial_cap_space
        q4_cap_space = round(cur_annual - cur_q1_q3, 2)
        conn.execute("INSERT OR REPLACE INTO tonnage_q4_config (config_key, config_val, description) VALUES ('q4_initial_cap_space', ?, 'Remaining Q4 Cap Space')", (q4_cap_space,))

        # Update include_saturdays if provided
        inc_sat = data.get('include_saturdays')
        if inc_sat is not None:
            inc_val = 1.0 if str(inc_sat).lower() in ('1', 'true', 'yes') else 0.0
            conn.execute("INSERT OR REPLACE INTO tonnage_q4_config (config_key, config_val, description) VALUES ('include_saturdays', ?, 'Whether 6-day Mon-Sat workweek is active (1) or 5-day Mon-Fri (0)')", (inc_val,))

        # Month Cap Allocation & Buffer Space Handling
        try:
            dt_obj = datetime.strptime(target_date, "%Y-%m-%d")
        except Exception:
            dt_obj = date.today()
        month_alloc_key = f"month_alloc_{dt_obj.year}_{dt_obj.month:02d}"

        reset_alloc = data.get('reset_month_alloc')
        if reset_alloc:
            conn.execute("DELETE FROM tonnage_q4_config WHERE config_key = ?", (month_alloc_key,))
            if data.get('reset_buffer', True):
                conn.execute("INSERT OR REPLACE INTO tonnage_q4_config (config_key, config_val, description) VALUES ('buffer_space_tons', 0.0, 'Contingency Buffer Space Tons')")
        else:
            if 'month_alloc_target' in data:
                raw_alloc = data.get('month_alloc_target')
                if raw_alloc is not None and str(raw_alloc).strip() != '':
                    try:
                        val_alloc = max(0.0, float(raw_alloc))
                        conn.execute("INSERT OR REPLACE INTO tonnage_q4_config (config_key, config_val, description) VALUES (?, ?, 'Custom Month Cap Allocation Target')", (month_alloc_key, val_alloc))
                    except (ValueError, TypeError):
                        pass
                else:
                    conn.execute("DELETE FROM tonnage_q4_config WHERE config_key = ?", (month_alloc_key,))

            if 'buffer_space_tons' in data:
                raw_buf = data.get('buffer_space_tons')
                if raw_buf is not None and str(raw_buf).strip() != '':
                    try:
                        val_buf = max(0.0, float(raw_buf))
                        conn.execute("INSERT OR REPLACE INTO tonnage_q4_config (config_key, config_val, description) VALUES ('buffer_space_tons', ?, 'Contingency Buffer Space Tons')", (val_buf,))
                    except (ValueError, TypeError):
                        pass

        conn.commit()

        # Recompute metrics
        metrics = compute_daily_eod_metrics(conn, target_date)

    # Emit socketio truck_update
    try:
        from shared_state import socketio
        if socketio:
            socketio.emit('truck_update', {'date': target_date, 'action': 'cap_config_updated'})
    except Exception as sock_err:
        print(f"Warning emitting socket update for cap_config: {sock_err}")

    return jsonify({
        'success': True,
        'message': 'Permit cap and schedule configuration updated successfully.',
        'date': target_date,
        'metrics': metrics
    })

@reports_bp.route('/api/tonnage/sync_report', methods=['POST'])
@reports_bp.route('/api/reports/sync_tonnage_report', methods=['POST'])
def api_sync_tonnage_report():
    from routes_admin import is_admin_authenticated
    if not is_admin_authenticated():
        return jsonify({'status': 'error', 'success': False, 'error': 'Admin authentication required.', 'message': 'Admin authentication required.', 'login_url': '/admin/login'}), 401
    data = request.get_json(silent=True) or request.form.to_dict() or {}
    # Reject arbitrary user-supplied filesystem/UNC report_path; always sync from server-configured path
    if data.get('report_path'):
        return jsonify({'success': False, 'error': 'Custom report_path overrides are disabled for security.'}), 400
    target_date = data.get('date', date.today().isoformat())

    from tonnage_services import sync_tonnage_from_excel_report
    try:
        summary = sync_tonnage_from_excel_report(report_path=None)
    except FileNotFoundError as fnf:
        return jsonify({'success': False, 'error': str(fnf)}), 404
    except Exception as ex:
        return jsonify({'success': False, 'error': f"Failed to sync tonnage report: {str(ex)}"}), 500

    with closing(get_db_connection()) as conn:
        metrics = compute_daily_eod_metrics(conn, target_date)

    return jsonify({
        'success': True,
        'message': f"Synchronized {summary['total_stu_records']} STU drum disposal records ({summary['total_stu_tons']:,.2f} Tons) and baseline actuals from {summary['report_filename']}.",
        'summary': summary,
        'metrics': metrics
    })
