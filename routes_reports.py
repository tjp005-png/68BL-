import os, glob, re, difflib, openpyxl, json
from flask import Blueprint, render_template, request, redirect, url_for, send_file, jsonify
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
            LEFT JOIN profiles p ON TRIM(UPPER(t.profile_number)) = TRIM(UPPER(p.profile_number))
            WHERE t.date_received = ? AND t.test_status != 'REJECTED'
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

@reports_bp.route('/voc_audit')
def voc_audit():
    import openpyxl, glob, os, re, difflib, json

    selected_date = request.args.get('date', '')
    filter_typos_only = request.args.get('typos_only', 'false').lower() == 'true'

    with closing(get_db_connection()) as conn:
        master_rows = conn.execute('SELECT profile_number, generator, win_code FROM profiles').fetchall()
        master_profiles = {str(r['profile_number']).strip().upper(): dict(r) for r in master_rows if r['profile_number']}
        master_list = list(master_profiles.keys())

        sched_query = 'SELECT schedule_date, profile_number, load_count FROM daily_schedule'
        params = ()
        if selected_date:
            sched_query += ' WHERE schedule_date = ?'
            params = (selected_date,)
            
        sched_rows = conn.execute(sched_query, params).fetchall()
        schedule_by_date = {}
        for r in sched_rows:
            sdate = str(r['schedule_date']).strip()
            prof = str(r['profile_number'] or '').strip().upper()
            if not sdate or not prof: continue
            if sdate not in schedule_by_date:
                schedule_by_date[sdate] = {}
            schedule_by_date[sdate][prof] = schedule_by_date[sdate].get(prof, 0) + (r['load_count'] or 1)

    voc_folder = r'I:\Buttonwillow\VOCs and TONNAGE  by YEAR\2026VOC'
    if os.path.exists(voc_folder):
        voc_files = glob.glob(os.path.join(voc_folder, '*VOC.xlsx'))
    else:
        voc_files = []

    audit_records = []
    total_files = len(voc_files)
    total_typos = 0

    profile_cache_path = os.path.join(os.path.dirname(__file__), 'voc_profile_cache.json')
    profile_cache = {}
    cache_dirty = False
    if os.path.exists(profile_cache_path):
        try:
            with open(profile_cache_path, 'r', encoding='utf-8') as f:
                profile_cache = json.load(f)
        except Exception:
            profile_cache = {}

    for fpath in sorted(voc_files, reverse=True):
        fname = os.path.basename(fpath)
        match = re.match(r'(\d{2})(\d{2})(\d{4})VOC\.xlsx', fname, re.IGNORECASE)
        if not match: continue
        mm, dd, yyyy = match.groups()
        iso_date = f"{yyyy}-{mm}-{dd}"

        if selected_date and iso_date != selected_date:
            continue

        try:
            mtime = os.path.getmtime(fpath)
        except OSError:
            continue

        cached_entry = profile_cache.get(fname)
        if cached_entry and cached_entry.get('mtime') == mtime:
            file_actual_counts = cached_entry.get('counts', {})
        else:
            try:
                wb = openpyxl.load_workbook(fpath, data_only=True, read_only=True)
            except Exception:
                continue

            file_actual_counts = {}

            for sheet_name in ['35', 'NON-VOC']:
                if sheet_name not in wb.sheetnames: continue
                ws = wb[sheet_name]
                
                header_found = False
                approval_col_idx = None
                
                for row in ws.iter_rows(values_only=True):
                    if not row: continue
                    row_str = [str(c or '').strip().upper() for c in row]
                    if 'APPROVAL #' in row_str or 'APPROVAL#' in row_str:
                        header_found = True
                        approval_col_idx = row_str.index('APPROVAL #') if 'APPROVAL #' in row_str else row_str.index('APPROVAL#')
                        continue
                    
                    if header_found and approval_col_idx is not None and len(row) > approval_col_idx:
                        raw_prof = row[approval_col_idx]
                        if not raw_prof or str(raw_prof).strip().upper() in ['TOTAL', 'APPROVAL #', 'NONE', '']:
                            continue
                        
                        prof_clean = str(raw_prof).strip().upper()
                        if is_valid_profile_entry(prof_clean):
                            file_actual_counts[prof_clean] = file_actual_counts.get(prof_clean, 0) + 1

            wb.close()
            profile_cache[fname] = {'mtime': mtime, 'counts': file_actual_counts}
            cache_dirty = True
        scheduled_for_date = schedule_by_date.get(iso_date, {})

        for prof, actual_cnt in file_actual_counts.items():
            if not is_valid_profile_entry(prof):
                continue

            if prof in master_profiles:
                is_exact = True
                suggested = prof
                score = 100.0
                gen_name = master_profiles[prof].get('generator', '---')
            else:
                is_exact = False
                matches = difflib.get_close_matches(prof, master_list, n=1, cutoff=0.55)
                if matches:
                    suggested = matches[0]
                    score = round(difflib.SequenceMatcher(None, prof, suggested).ratio() * 100, 1)
                    gen_name = master_profiles[suggested].get('generator', '---')
                else:
                    suggested = None
                    score = 0.0
                    gen_name = '---'

            if not is_exact:
                total_typos += 1

            if filter_typos_only and is_exact:
                continue

            sched_cnt = scheduled_for_date.get(prof, 0) or (scheduled_for_date.get(suggested, 0) if suggested else 0)

            audit_records.append({
                'date': iso_date,
                'file_name': fname,
                'file_profile': prof,
                'suggested_master': suggested or 'UNKNOWN',
                'is_exact': is_exact,
                'score': score,
                'generator': gen_name,
                'actual_count': actual_cnt,
                'scheduled_count': sched_cnt,
                'variance': actual_cnt - sched_cnt
            })

    if cache_dirty:
        try:
            with open(profile_cache_path, 'w', encoding='utf-8') as f:
                json.dump(profile_cache, f)
        except Exception:
            pass

    return render_template(
        'voc_audit.html',
        records=audit_records,
        selected_date=selected_date,
        filter_typos_only=filter_typos_only,
        total_files=total_files,
        total_typos=total_typos
    )

@reports_bp.route('/reports')
def reports():
    today_str = date.today().isoformat()
    selected_date = request.args.get('date', today_str)
    
    with closing(get_db_connection()) as conn:
        all_profiles = conn.execute('SELECT profile_number, voc_percentage, generator, win_code FROM profiles').fetchall()
        voc_dict = {}
        profile_gen_map = {}
        profile_win_map = {}
        for p in all_profiles:
            pk = str(p['profile_number'] or '').strip().upper()
            if pk.endswith('.0') and pk[:-2].isdigit():
                pk = pk[:-2]
            voc_dict[pk] = p['voc_percentage']
            profile_gen_map[pk] = p['generator'] or '---'
            profile_win_map[pk] = p['win_code'] or '---'
            
        eod_metrics = compute_daily_eod_metrics(conn, selected_date)
        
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
            LEFT JOIN profiles p ON TRIM(UPPER(t.profile_number)) = TRIM(UPPER(p.profile_number)) 
            WHERE UPPER(COALESCE(t.test_status, '')) NOT IN ('REJECTED', 'VOID', 'VOIDED') AND t.date_received = ? 
            GROUP BY TRIM(UPPER(t.profile_number))
        ''', (selected_date,)).fetchall()
        
        # Pulls logs details, joining case-insensitively
        truck_logs_raw = conn.execute('''
            SELECT t.*, p.generator
            FROM truck_logs t
            LEFT JOIN profiles p ON TRIM(UPPER(t.profile_number)) = TRIM(UPPER(p.profile_number))
            WHERE t.date_received = ? AND t.test_status != 'REJECTED'
            ORDER BY CAST(t.load_number AS INTEGER) ASC
        ''', (selected_date,)).fetchall()
        
        truck_logs = []
        for row in truck_logs_raw:
            t = dict(row)
            gross = float(t.get('gross_weight') or 0)
            tare = float(t.get('exit_weight') or 0)
            net_val = float(t.get('net_weight') or 0)
            
            # Ensure net_weight is always in Tons
            if net_val > 500:
                t['net_weight'] = net_val / 2000.0
                lbs_val = net_val
            elif net_val == 0 and gross > 0:
                t['net_weight'] = (gross - tare) / 2000.0
                lbs_val = gross - tare
            else:
                lbs_val = net_val * 2000.0

            wmu = str(t.get('cell_location') or '').strip().upper()
            win = str(t.get('win_code') or '').strip().upper()
            is_u31 = ('31' in wmu) or wmu.startswith('U31') or (win in ('CBPS', 'CNOS'))
            if is_u31:
                sg = float(t.get('specific_gravity') or 1.0) if t.get('specific_gravity') is not None else 1.0
                if sg <= 0: sg = 1.0
                t['gallons'] = round(lbs_val / (sg * 8.33), 1)
            else:
                t['gallons'] = None
                
            truck_logs.append(t)
        
        # Check for matching 2026VOC file for selected_date to supplement variance tracking
        voc_actual_dict = {}
        try:
            dt_obj = datetime.strptime(selected_date, '%Y-%m-%d')
            file_pattern = f"{dt_obj.strftime('%m%d%Y')}VOC.xlsx"
            voc_folder = r'I:\Buttonwillow\VOCs and TONNAGE  by YEAR\2026VOC'
            target_fpath = os.path.join(voc_folder, file_pattern)
            if os.path.exists(target_fpath):
                wb = openpyxl.load_workbook(target_fpath, data_only=True, read_only=True)
                for sheet_name in ['35', 'NON-VOC']:
                    if sheet_name not in wb.sheetnames: continue
                    ws = wb[sheet_name]
                    header_found = False
                    approval_col_idx = None
                    for r_vals in ws.iter_rows(values_only=True):
                        if not r_vals: continue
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
                wb.close()
        except Exception:
            pass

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

    # Automatically sync official 2026 Tonnage Report if updated on disk
    try:
        from tonnage_services import auto_sync_tonnage_report_if_modified
        auto_sync_tonnage_report_if_modified()
    except Exception:
        pass

    # Fetch VPI Disposals for selected_date to display alongside bulk tickets (official Tonnage Report STU drum transfers)
    vpi_items = []
    try:
        with closing(get_db_connection()) as conn_vpi:
            vpi_rows = conn_vpi.execute('''
                SELECT id, batch_id, track_no, processed_date, upload_timestamp, inb_prof, 
                       manifest, job_id, process_type, item_category, weight_lbs, weight_tons, 
                       voc_ppm, voc_weight_product, last_location, vpi_filename
                FROM vpi_disposal_log
                WHERE processed_date = ? AND batch_id = 'TONNAGE-REPORT-2026'
                ORDER BY item_category DESC, weight_lbs DESC
            ''', (selected_date,)).fetchall()
            vpi_items = [dict(r) for r in vpi_rows]
    except Exception as vex:
        print(f"Warning fetching vpi_disposals for reports: {vex}")

    if vpi_items:
        drum_items = [x for x in vpi_items if x['item_category'] == 'DRUM']
        pile_items = [x for x in vpi_items if x['item_category'] == 'PUT_PILE']
        
        if drum_items:
            report_drums = [x for x in drum_items if x.get('inb_prof') == 'STU-DRUMS' or 'TONNAGE-REPORT' in str(x.get('batch_id', ''))]
            onsite_drums = [x for x in drum_items if x not in report_drums]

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
            except: return -1
            
        numbered_trucks = [t for t in truck_logs if get_load_int(t) > 0]
        
        if numbered_trucks:
            truck_dict = {get_load_int(t): dict(t) for t in numbered_trucks}
            sorted_load_nums = sorted(truck_dict.keys())
            
            for idx, current_num in enumerate(sorted_load_nums):
                # 1. Add the actual truck
                filled_trucks.append(truck_dict[current_num])
                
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
    today = date.today()
    # Default date range: Jan 1st of current year to today
    start_date = date(today.year, 1, 1).isoformat()
    end_date = today.isoformat()
    return render_template('compliance.html', start_date=start_date, end_date=end_date)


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
    
    if not force_refresh and _VOC_FILE_CACHE:
        return _VOC_FILE_CACHE
        
    if not force_refresh and os.path.exists(cache_path):
        try:
            with open(cache_path, 'r', encoding='utf-8') as f:
                data = json.load(f)
                _VOC_FILE_CACHE = data.get('counts_by_date', {})
                _VOC_CACHE_TIME = now
                if _VOC_FILE_CACHE:
                    return _VOC_FILE_CACHE
        except Exception:
            pass

    counts_by_date = {}
    voc_folder = r'I:\Buttonwillow\VOCs and TONNAGE  by YEAR\2026VOC'
    if os.path.exists(voc_folder):
        voc_files = glob.glob(os.path.join(voc_folder, '*'))
        for fpath in voc_files:
            fname = os.path.basename(fpath)
            if fname.startswith('~$') or not (fname.lower().endswith('.xlsx') or fname.lower().endswith('.xls')):
                continue
            iso_date = parse_voc_filename_date(fname)
            if not iso_date:
                continue
            try:
                wb = openpyxl.load_workbook(fpath, data_only=True, read_only=True)
                cnt = 0
                for sname in ['35', 'NON-VOC']:
                    if sname not in wb.sheetnames: continue
                    ws = wb[sname]
                    h_found = False
                    app_idx = None
                    for r in ws.iter_rows(values_only=True):
                        if not r: continue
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
            except Exception:
                pass

    _VOC_FILE_CACHE = counts_by_date
    _VOC_CACHE_TIME = now
    try:
        with open(cache_path, 'w', encoding='utf-8') as f:
            json.dump({'counts_by_date': _VOC_FILE_CACHE, 'last_updated': now.isoformat()}, f, indent=2)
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
            
            # Known facility holidays (0/0 days that are NOT weekends)
            FACILITY_HOLIDAYS = {
                '2026-01-01',  # New Year's Day
                '2026-01-02',  # New Year's (observed)
                '2026-05-25',  # Memorial Day
                '2026-05-26',  # Memorial Day (observed)
                '2026-07-03',  # Independence Day (observed)
                '2026-07-04',  # Independence Day
                '2026-09-07',  # Labor Day
                '2026-11-26',  # Thanksgiving
                '2026-11-27',  # Day after Thanksgiving
                '2026-12-24',  # Christmas Eve
                '2026-12-25',  # Christmas Day
                '2026-12-26',  # Day after Christmas
            }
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
            # Aggregation query
            rows = conn.execute('''
                SELECT date_received, cell_location, SUM(net_weight) as tons
                FROM truck_logs
                WHERE date_received BETWEEN ? AND ? AND exit_weight IS NOT NULL AND UPPER(COALESCE(test_status, '')) NOT IN ('REJECTED', 'VOID', 'VOIDED')
                GROUP BY date_received, cell_location
                ORDER BY date_received ASC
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
                tons = float(r['tons'] or 0.0)
                
                is_stu = wmu.startswith('34') or wmu.startswith('STU') or 'BAY' in wmu or wmu in ['CCS', 'CCSF', 'CCSM']
                
                if wmu.startswith('35'):
                    daily_wmu35[d] += tons
                elif wmu.startswith('31'):
                    daily_wmu31[d] += tons
                elif is_stu:
                    daily_stu[d] += tons
                else:
                    daily_landfill[d] += tons
            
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
                
            grand_total = round(sum35 + sum31 + sum_s + sum_l, 2)
            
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
                    'total': f"{(cum_wmu35[i] + cum_wmu31[i] + cum_stu[i] + cum_landfill[i]):,.2f}"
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
                except:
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
            # Retrieve NORM loads (profiles with win_code = 'CNON')
            rows = conn.execute('''
                SELECT t.id, t.date_received, t.profile_number, t.load_number, t.manifest_number, 
                       t.net_weight, t.cell_location, p.generator
                FROM truck_logs t
                INNER JOIN profiles p ON TRIM(UPPER(t.profile_number)) = TRIM(UPPER(p.profile_number))
                WHERE p.win_code = 'CNON'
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
                total_tons += float(r['net_weight'] or 0.0)
                
                table_data.append({
                    'date': d,
                    'profile_number': r['profile_number'],
                    'load_number': r['load_number'],
                    'manifest_number': r['manifest_number'] or '---',
                    'generator': r['generator'] or 'Unknown Generator',
                    'weight': f"{float(r['net_weight'] or 0.0):.2f}",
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
        
    output, filename = generate_compliance_excel(
        report_type=report_type, start_str=start_str, end_str=end_str,
        include_weekends=include_weekends, exclude_holidays=exclude_holidays,
        force_refresh=force_refresh, get_voc_file_counts_fn=get_voc_file_counts
    )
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
    start_date = request.args.get('start_date', '2026-05-11')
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
    return jsonify({
        'success': True,
        'date': target_date,
        'subject': subject,
        'html': html_body,
        'default_recipients': DEFAULT_RECIPIENT,
        'metrics': metrics
    })


@reports_bp.route('/api/eod_digest/send', methods=['POST'])
def api_eod_digest_send():
    data = request.get_json(silent=True) or request.form.to_dict()
    target_date = data.get('date') or date.today().isoformat()
    recipient = data.get('recipient') or DEFAULT_RECIPIENT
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
    data = request.get_json(silent=True) or request.form.to_dict() or {}
    report_path = data.get('report_path')
    target_date = data.get('date', date.today().isoformat())

    from tonnage_services import sync_tonnage_from_excel_report
    try:
        summary = sync_tonnage_from_excel_report(report_path=report_path)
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
