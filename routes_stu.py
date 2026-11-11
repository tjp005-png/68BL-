from flask import Blueprint, render_template, request, redirect, url_for, send_file, jsonify, session, flash
from datetime import date, datetime
from contextlib import closing
from io import BytesIO
import pandas as pd
import uuid
import json
import os
import zipfile
from openpyxl.styles import Font, Alignment, Border, Side
import stu_services
from database import get_db_connection

import re as _re

stu_bp = Blueprint('stu_bp', __name__)

def _get_default_processed_date(conn, ref_date=None):
    from datetime import date, timedelta, datetime
    from email_utils import get_facility_holidays
    if ref_date is None:
        cur = date.today()
    elif isinstance(ref_date, str):
        try:
            cur = datetime.strptime(ref_date, "%Y-%m-%d").date()
        except Exception:
            cur = date.today()
    else:
        cur = ref_date

    db_inc_sat = 0
    try:
        r = conn.execute("SELECT config_val FROM tonnage_q4_config WHERE config_key = 'include_saturdays'").fetchone()
        if r and r[0] is not None:
            db_inc_sat = int(float(r[0]))
    except Exception:
        pass

    max_weekday = 5 if db_inc_sat else 4
    holidays = get_facility_holidays(cur.year)

    test_dt = cur - timedelta(days=1)
    while True:
        if test_dt.year != cur.year:
            holidays = get_facility_holidays(test_dt.year)
        if test_dt.weekday() <= max_weekday and test_dt.isoformat() not in holidays:
            return test_dt.isoformat()
        test_dt -= timedelta(days=1)

def _get_packet_filepath(job_id):
    safe_job = _re.sub(r'[^A-Za-z0-9._-]', '_', str(job_id or '').strip())
    return os.path.join('uploads', 'drum_packets', f"Drum_Sampling_{safe_job}.zip")


_NON_LANDFILL_COMPACT_CODES = {
    'UNCODED',
    'PENDINGSAMPLING',
    'TESTED',
    'STABSOLIDS13',
    'STAB13',
    'STABSOLIDS15',
    'STAB15',
}


def _normalize_vpi_process_type(raw_val) -> str:
    """Normalize WIN VPI Process Type safely across Pandas 1.x/2.x/3.x (nullable StringDtype / NaN)."""
    if raw_val is None:
        return 'UNCODED'
    try:
        if pd.isna(raw_val):
            return 'UNCODED'
    except Exception:
        pass
    cleaned = ' '.join(str(raw_val).strip().upper().split())
    if cleaned in ('', 'NAN', 'NONE', 'NULL', '<NA>', 'UNCODED'):
        return 'UNCODED'
    return cleaned


def _default_status_for_process_type(raw_val) -> str:
    """Uncoded, pending sampling, or lab-tested-pending-WIN drums default to PLANT RECEIVED."""
    pt = _normalize_vpi_process_type(raw_val)
    if pt in ('UNCODED', 'PENDING SAMPLING', 'TESTED'):
        return 'PLANT RECEIVED'
    return 'FINAL CODED'


def _is_eligible_for_landfill_disposal(drum_dict: dict) -> bool:
    """
    Return True only for Final Coded onsite drums & put piles with weight > 0.
    Excludes UNCODED / Plant Received, Stab 13 (Offsite), Stab 15 (Hold), Rejected, Deleted, Missing, Resample.
    """
    status_val = str(drum_dict.get('status') or '').strip().upper()
    if status_val not in ('FINAL CODED', 'PASS', 'FAIL'):
        return False
    pt = _normalize_vpi_process_type(drum_dict.get('process_type'))
    pt_compact = _re.sub(r'[\s_-]+', '', pt)
    if pt_compact in _NON_LANDFILL_COMPACT_CODES:
        return False
    try:
        wt_lbs = float(drum_dict.get('weight') or 0.0)
    except (ValueError, TypeError):
        wt_lbs = 0.0
    return wt_lbs > 0.0

@stu_bp.route('/stu/hub')
def stu_hub():
    view = request.args.get('view', 'pipeline')  # 'pipeline', 'inventory', or 'disposals'
    if view not in ('pipeline', 'inventory', 'disposals'):
        view = 'pipeline'
    category = request.args.get('category', 'All')
    vpi_summary = session.pop('vpi_import_summary', None)
    
    with closing(get_db_connection()) as conn:
        # Get active pipeline loads
        active_jobs = conn.execute('''
            SELECT DISTINCT job_id 
            FROM drum_lab_queue 
            WHERE status != 'FINAL CODED'
            UNION
            SELECT DISTINCT job_id
            FROM drum_inventory
            WHERE TRIM(UPPER(process_type)) = 'PENDING SAMPLING' AND job_id IS NOT NULL
        ''').fetchall()
        
        pipeline_loads = []
        for row in active_jobs:
            job_id = row['job_id']
            if not job_id: continue
            
            # Fetch total drums in inventory for this job
            total_inventory = conn.execute("SELECT COUNT(*) FROM drum_inventory WHERE job_id = ?", (job_id,)).fetchone()[0]
            
            # Fetch labs status
            total_labs = conn.execute("SELECT COUNT(*) FROM drum_lab_queue WHERE job_id = ?", (job_id,)).fetchone()[0]
            completed_labs = conn.execute("SELECT COUNT(*) FROM drum_lab_queue WHERE job_id = ? AND status IN ('COMPLETED', 'FINAL CODED')", (job_id,)).fetchone()[0]
            coded_labs = conn.execute("SELECT COUNT(*) FROM drum_lab_queue WHERE job_id = ? AND coded_in_win = 1", (job_id,)).fetchone()[0]
            
            # Effective total drums is inventory count, or queue count if inventory hasn't synced
            total_drums = max(total_inventory, total_labs)

            # Determine stage
            if total_drums == 0 and total_labs == 0:
                stage = "Empty Load"
            elif completed_labs < total_labs:
                stage = f"Pending Lab Analysis ({completed_labs}/{total_labs} tested)"
            elif coded_labs < total_labs:
                stage = f"Ready for WIN Coding ({coded_labs}/{total_labs} coded)"
            else:
                stage = "Ready for Finalization"
                
            pipeline_loads.append({
                'job_id': job_id,
                'total_drums': total_drums,
                'total_labs': total_labs,
                'completed_labs': completed_labs,
                'coded_labs': coded_labs,
                'stage': stage,
                'has_packet': os.path.exists(_get_packet_filepath(job_id))
            })
            
        # Build generator lookup map from profiles
        prof_gen_rows = conn.execute("SELECT TRIM(UPPER(profile_number)) AS p_num, generator FROM profiles WHERE generator IS NOT NULL").fetchall()
        prof_gen_map = {}
        for pr in prof_gen_rows:
            p_key = pr['p_num']
            g_val = str(pr['generator'] or '').strip()
            if p_key and g_val and g_val.lower() not in ('none', 'null', 'nan'):
                prof_gen_map[p_key] = g_val

        # Get all active inventory drums (including pending sampling)
        drums_raw = conn.execute("SELECT * FROM drum_inventory ORDER BY age DESC").fetchall()
        drums = []
        from datetime import datetime
        today = date.today()
        for row in drums_raw:
            d = dict(row)
            norm_pt = _normalize_vpi_process_type(d.get('process_type'))
            d['process_type'] = norm_pt
            if norm_pt == 'UNCODED' and str(d.get('status') or '').strip().upper() in ('', 'FINAL CODED'):
                d['status'] = 'PLANT RECEIVED'
            d['generator'] = prof_gen_map.get(str(d.get('inb_prof') or '').strip().upper(), '')
            d['last_scan_date_display'] = d.get('last_scan_date') or 'N/A'
            d['days_since_scanned'] = 'N/A'
            
            scan_date_str = d.get('last_scan_date')
            if scan_date_str:
                scan_date_str = str(scan_date_str).strip()
                if scan_date_str and scan_date_str.lower() != 'none' and scan_date_str.lower() != 'nan':
                    # Try parsing multiple date formats
                    for fmt in ('%m/%d/%Y', '%Y-%m-%d', '%d/%m/%Y', '%m/%d/%y'):
                        try:
                            scan_dt = datetime.strptime(scan_date_str, fmt).date()
                            delta = today - scan_dt
                            d['days_since_scanned'] = max(0, delta.days)
                            break
                        except ValueError:
                            continue
            drums.append(d)
        
        process_types = sorted(list(set([str(d['process_type']).strip().upper() for d in drums if d.get('process_type')])))
        locations = sorted(list(set([str(d['location']).strip() for d in drums if d.get('location') and str(d['location']).strip()])))

        last_upload_row = conn.execute('SELECT MAX(import_date) FROM drum_inventory').fetchone()
        last_upload = last_upload_row[0] if last_upload_row else 'NO DATA'
        
        # Get active LAS bulk trucks pending release (Load As Sample)
        las_trucks_raw = conn.execute('''
            SELECT tl.*, 
                   p.generator, p.waste_description, p.win_code, p.voc_percentage, p.special_handling,
                   p.ph_range, p.physical_appearance, p.flash_point, p.expiration_date,
                   COALESCE(w.cyanide, p.cyanide) AS wvi_cyanide,
                   COALESCE(w.sulfides, p.sulfide) AS wvi_sulfides,
                   COALESCE(w.free_liquids, p.free_liquids) AS wvi_free_liquids,
                   w.ph_min, w.ph_max, w.voc_ppm AS wvi_voc_ppm, w.flashpoint AS wvi_flashpoint,
                   w.generator_name, w.waste_name, w.handling_instruction, w.color AS w_color, p.color AS p_color
            FROM truck_logs tl
            LEFT JOIN profiles p ON TRIM(UPPER(tl.profile_number)) = TRIM(UPPER(p.profile_number))
            LEFT JOIN profile_wvi w ON TRIM(UPPER(tl.profile_number)) = TRIM(UPPER(w.profile))
            WHERE tl.test_assigned LIKE 'LAS%' AND tl.test_status = 'LAB COMPLETED'
            ORDER BY tl.id DESC
        ''').fetchall()
        
        import re
        las_trucks = []
        for row in las_trucks_raw:
            t = dict(row)
            
            # --- FALLBACK FOR SPECTABLE DISPLAY ---
            if t.get('generator_name'):
                t['generator'] = t['generator_name']
            if t.get('waste_name'):
                t['waste_description'] = t['waste_name']
            if t.get('wvi_flashpoint'):
                t['flash_point'] = t['wvi_flashpoint']
            if t.get('handling_instruction'):
                t['special_handling'] = t['handling_instruction']
                
            # Set color
            t['color'] = t.get('w_color') or t.get('p_color') or ''
                
            # If ph_min or ph_max is not set in WVI, try parsing from profile ph_range
            if t.get('ph_min') is None or t.get('ph_max') is None:
                if t.get('ph_range'):
                    ph_str = str(t['ph_range']).strip().upper()
                    if "7 (NEUTRAL)" in ph_str or ph_str == "7" or "7 NEUTRAL" in ph_str:
                        t['ph_min'] = 4.0
                        t['ph_max'] = 10.0
                    else:
                        m = re.findall(r'(\d+\.?\d*)', ph_str)
                        if len(m) >= 2:
                            try:
                                if t.get('ph_min') is None: t['ph_min'] = float(m[0])
                                if t.get('ph_max') is None: t['ph_max'] = float(m[1])
                            except:
                                pass
                        elif len(m) == 1:
                            try:
                                if t.get('ph_min') is None: t['ph_min'] = float(m[0])
                                if t.get('ph_max') is None: t['ph_max'] = float(m[0])
                            except:
                                pass
                            
            # Convert voc_percentage fallback to voc_ppm
            if t.get('wvi_voc_ppm') is not None:
                t['voc_ppm'] = t['wvi_voc_ppm']
            elif t.get('voc_percentage') is not None:
                try:
                    val = float(t['voc_percentage'])
                    t['voc_ppm'] = val
                except:
                    t['voc_ppm'] = None
            else:
                t['voc_ppm'] = None
                
            # Compute default pH for form field auto-fill
            ph_val = 7.0
            if t.get('ph_min') is not None and t.get('ph_max') is not None:
                ph_val = round((t['ph_min'] + t['ph_max']) / 2.0, 1)
            elif t.get('ph_range'):
                m = re.findall(r'(\d+\.?\d*)', str(t['ph_range']))
                if len(m) >= 2:
                    try:
                        ph_val = round((float(m[0]) + float(m[1])) / 2.0, 1)
                    except:
                        pass
                elif len(m) == 1:
                    try:
                        ph_val = float(m[0])
                    except:
                        pass
            t['default_ph'] = ph_val
            
            # Compute default VOC for form field auto-fill
            voc_val = 0.0
            if t.get('voc_ppm') is not None:
                voc_val = t['voc_ppm']
            t['default_voc'] = round(voc_val, 1)
            
            # Compute default sulfides
            t['default_sulfides'] = 'Positive' if str(t.get('wvi_sulfides') or '').strip().lower() in ['yes', 'true', 'pos', 'positive', 'y', 'neg or pos'] else 'Negative'
            
            # Compute default cyanide
            t['default_cyanide'] = 'Positive' if str(t.get('wvi_cyanide') or '').strip().lower() in ['yes', 'true', 'pos', 'positive', 'y', 'neg or pos'] else 'Negative'
            
            # Compute default free liquids
            t['default_free_liquids'] = 'Yes' if str(t.get('wvi_free_liquids') or '').strip().lower() in ['yes', 'true', 'y', 'free'] else 'No'
            
            # Compute default flashpoint
            fp = str(t.get('wvi_flashpoint') or t.get('flash_point') or 'Not Required').strip()
            t['default_flashpoint'] = fp
            
            las_trucks.append(t)

        default_processed_date = _get_default_processed_date(conn)
        month_prefix = date.today().strftime('%Y-%m-') + '%'
        try:
            mtd_row = conn.execute('''
                SELECT 
                    COUNT(CASE WHEN item_category='DRUM' THEN 1 END) as drum_cnt,
                    COALESCE(SUM(CASE WHEN item_category='DRUM' THEN weight_tons ELSE 0 END), 0.0) as drum_tons,
                    COUNT(CASE WHEN item_category='PUT_PILE' THEN 1 END) as pile_cnt,
                    COALESCE(SUM(CASE WHEN item_category='PUT_PILE' THEN weight_tons ELSE 0 END), 0.0) as pile_tons,
                    COUNT(1) as total_cnt,
                    COALESCE(SUM(weight_tons), 0.0) as total_tons
                FROM vpi_disposal_log 
                WHERE processed_date LIKE ?
            ''', (month_prefix,)).fetchone()
            mtd_disposals = dict(mtd_row) if mtd_row else {}
        except Exception as me:
            print(f"Warning loading mtd_disposals: {me}")
            mtd_disposals = {}

        try:
            recent_batches_raw = conn.execute('''
                SELECT 
                    batch_id, processed_date, upload_timestamp, vpi_filename,
                    COUNT(1) as total_items,
                    COUNT(CASE WHEN item_category='DRUM' THEN 1 END) as drum_count,
                    COALESCE(SUM(CASE WHEN item_category='DRUM' THEN weight_tons ELSE 0 END), 0.0) as drum_tons,
                    COUNT(CASE WHEN item_category='PUT_PILE' THEN 1 END) as pile_count,
                    COALESCE(SUM(CASE WHEN item_category='PUT_PILE' THEN weight_tons ELSE 0 END), 0.0) as pile_tons,
                    COALESCE(SUM(weight_tons), 0.0) as total_tons
                FROM vpi_disposal_log
                GROUP BY batch_id, processed_date, upload_timestamp, vpi_filename
                ORDER BY processed_date DESC, upload_timestamp DESC
                LIMIT 50
            ''').fetchall()
            recent_vpi_batches = [dict(r) for r in recent_batches_raw]
        except Exception as be:
            print(f"Warning loading recent_vpi_batches: {be}")
            recent_vpi_batches = []

    return render_template('stu_hub.html', 
                           pipeline_loads=pipeline_loads, 
                           drums=drums, 
                           view=view, 
                           category=category, 
                           last_upload=last_upload,
                           las_trucks=las_trucks,
                           process_types=process_types,
                           locations=locations,
                           vpi_summary=vpi_summary,
                           default_processed_date=default_processed_date,
                           mtd_disposals=mtd_disposals,
                           recent_vpi_batches=recent_vpi_batches)

@stu_bp.route('/stu/inventory')
def stu_inventory():
    return redirect(url_for('stu_bp.stu_hub', view='inventory', category=request.args.get('category', 'All')))

@stu_bp.route('/stu/sampling', methods=['GET', 'POST'])
def stu_sampling():
    if request.method == 'POST':
        load_number = request.form.get('load_number', '').strip()
        if not load_number: return "No Load Number entered", 400
        
        if 'label_pdf' not in request.files: return "No file uploaded", 400
        file = request.files['label_pdf']
        if file.filename == '': return "No file selected", 400

        file_bytes = file.read()
        
        raw_drums = stu_services.parse_drum_labels_from_pdf(BytesIO(file_bytes))
        if not raw_drums:
            return "<script>alert('No valid drums found in PDF.'); window.history.back();</script>"

        if not os.path.exists('temp_uploads'):
            os.makedirs('temp_uploads')
            
        temp_filename = f"{uuid.uuid4().hex}.pdf"
        temp_filepath = os.path.join('temp_uploads', temp_filename)
        
        with open(temp_filepath, 'wb') as f:
            f.write(file_bytes)

        with closing(get_db_connection()) as conn:
            preview_drums, total_samples = stu_services.process_drums(conn, raw_drums, commit_audit=False)
        
        return render_template(
            'stu_sampling.html',
            drums=preview_drums,
            total_samples=total_samples,
            pdf_filename=temp_filename,
            raw_drums_json=json.dumps(preview_drums),
            load_number=load_number
        )
        
    return render_template('stu_sampling.html', drums=None)

@stu_bp.route('/generate_sampling_packet', methods=['POST'])
def generate_sampling_packet():
    pdf_filename = request.form.get('pdf_filename')
    selected_drums_json = request.form.get('selected_drums')
    load_number = request.form.get('load_number', '').strip()

    if not pdf_filename or not selected_drums_json or not load_number:
        return f"Error: Data dropped.", 400

    temp_filepath = os.path.join('temp_uploads', pdf_filename)
    try:
        with open(temp_filepath, 'rb') as f:
            file_bytes = f.read()
    except FileNotFoundError:
        return "Temporary file lost. Please start over and re-upload the PDF.", 400

    raw_drums = json.loads(selected_drums_json)
    job_name = load_number
    respect_manual = any('is_sampled' in d for d in raw_drums)

    with closing(get_db_connection()) as conn:
        picklist_data, total_samples = stu_services.process_drums(
            conn, raw_drums, commit_audit=True, respect_manual_picks=respect_manual
        )
        
        for d in raw_drums:
            existing = conn.execute("SELECT id FROM drum_inventory WHERE track_no = ?", (d['drum_id'],)).fetchone()
            if not existing:
                conn.execute("INSERT INTO drum_inventory (track_no, inb_prof, manifest, process_type, weight, ph, age, voc_ppm, voc_weight, import_date, job_id, status) VALUES (?, ?, ?, 'PENDING SAMPLING', 0, 0, 0, 0, 0, ?, ?, 'PLANT RECEIVED')",
                             (d['drum_id'], d['profile'], d['manifest'], date.today().isoformat(), job_name))
            else:
                conn.execute('''
                    UPDATE drum_inventory 
                    SET job_id = ?, 
                        process_type = 'PENDING SAMPLING',
                        manifest = COALESCE(NULLIF(manifest, ''), ?),
                        inb_prof = COALESCE(NULLIF(inb_prof, ''), ?)
                    WHERE id = ?
                ''', (job_name, d.get('manifest'), d.get('profile'), existing['id']))
                
        for p in picklist_data:
            if p.get('is_sampled') == 'Yes':
                
                existing_lab = conn.execute("SELECT id FROM drum_lab_queue WHERE drum_id = ? AND status != 'COMPLETED'", (p['drum_id'],)).fetchone()
                if not existing_lab:
                    conn.execute('''
                        INSERT INTO drum_lab_queue (job_id, drum_id, profile, manifest, tests_required, status, sample_num, waste_code)
                        VALUES (?, ?, ?, ?, ?, 'PENDING', ?, ?)
                    ''', (job_name, p['drum_id'], p['profile'], p['manifest'], p.get('voc_testing_trigger', 'FingerPrint'), p.get('sample_num', ''), p.get('waste_code', '')))
                else:
                    conn.execute('''
                        UPDATE drum_lab_queue 
                        SET job_id = ?,
                            status = 'PENDING',
                            sample_num = COALESCE(NULLIF(sample_num, ''), ?),
                            waste_code = COALESCE(NULLIF(waste_code, ''), ?)
                        WHERE id = ?
                    ''', (job_name, p.get('sample_num', ''), p.get('waste_code', ''), existing_lab['id']))
                
        conn.commit()

    memory_zip = BytesIO()
    with zipfile.ZipFile(memory_zip, 'w', zipfile.ZIP_DEFLATED) as zf:
        picklist_buffer = BytesIO()
        stu_services.create_pdf_report(picklist_buffer, f"Drum Sampling Pick List - {job_name}", picklist_data, total_samples)
        zf.writestr(f"Picklist_{job_name}.pdf", picklist_buffer.getvalue())

        lab_buffer = BytesIO()
        stu_services.create_lab_sheet_pdf(lab_buffer, job_name, picklist_data)
        zf.writestr(f"LabBenchSheet_{job_name}.pdf", lab_buffer.getvalue())

        df = pd.DataFrame(picklist_data)
        excel_io = BytesIO()
        with pd.ExcelWriter(excel_io, engine='openpyxl') as writer:
            cols = ["sample_num", "drum_id", "manifest", "manifest_line", "profile", "display_profile", "waste_code", "accumulation_date", "is_sampled"]
            exist_cols = [c for c in cols if c in df.columns]
            df[exist_cols].to_excel(writer, index=False, sheet_name='Data')
            ws = writer.sheets['Data']
            ws.page_setup.fitToPage = True
            ws.page_setup.fitToWidth = 1
            ws.page_setup.fitToHeight = 0
            ws.page_setup.orientation = 'landscape'
        zf.writestr(f"Data_{job_name}.xlsx", excel_io.getvalue())

        annotated_buffer = BytesIO()
        stu_services.create_annotated_pdf(BytesIO(file_bytes), annotated_buffer, picklist_data)
        if annotated_buffer.getvalue():
            zf.writestr(f"LABELS_{job_name}_Marked.pdf", annotated_buffer.getvalue())

    if os.path.exists(temp_filepath):
        os.remove(temp_filepath)

    # Persist packet ZIP for later re-download from the Active Pipeline
    try:
        packet_path = _get_packet_filepath(job_name)
        os.makedirs(os.path.dirname(packet_path), exist_ok=True)
        with open(packet_path, 'wb') as pf:
            pf.write(memory_zip.getvalue())
    except Exception as e:
        print(f"Warning saving persistent sampling packet: {e}")

    memory_zip.seek(0)
    return send_file(memory_zip, mimetype='application/zip', as_attachment=True, download_name=f"Drum_Sampling_{job_name}.zip")

@stu_bp.route('/stu/packet/<path:job_id>')
def download_saved_sampling_packet(job_id):
    packet_path = _get_packet_filepath(job_id)
    if not os.path.exists(packet_path):
        return "Sampling packet not found for this load.", 404
    return send_file(packet_path, mimetype='application/zip', as_attachment=True, download_name=os.path.basename(packet_path))

@stu_bp.route('/upload_vpi', methods=['POST'])
def upload_vpi():
    if 'vpi_file' not in request.files: return "No file uploaded", 400
    file = request.files['vpi_file']
    if file.filename == '': return "No file selected", 400
    
    filename = file.filename.lower()
    try:
        if filename.endswith('.csv'):
            try:
                df = pd.read_csv(file, encoding='utf-8')
            except UnicodeDecodeError:
                file.seek(0)
                df = pd.read_csv(file, encoding='latin1')
        elif filename.endswith(('.xlsx', '.xls')):
            df = pd.read_excel(file)
        else:
            return "Error: Unsupported file format. Please upload a .csv, .xlsx, or .xls file.", 400
            
        df.columns = [str(c).strip() for c in df.columns]
        
        required = ['Track No', 'Process Type', 'Weight', 'pH', 'Inb Prof', 'Age', 'Type']
        if not all(col in df.columns for col in required): 
            return "Error: Uploaded file is missing required columns from WIN.", 400
            
        df['Track No'] = df['Track No'].fillna('').astype(str).str.strip().str.upper()
        df = df[~df['Track No'].isin(['', '=', 'NAN', 'NONE', '<NA>'])]

        raw_pt_upper = df['Process Type'].fillna('').astype(str).str.strip().str.upper()
        df = df[raw_pt_upper != '=']
        df['Process Type'] = [_normalize_vpi_process_type(v) for v in df['Process Type']]
        df['Inb Prof'] = df['Inb Prof'].fillna('').astype(str).str.strip().str.upper()
        df['Type'] = df['Type'].fillna('').astype(str).str.strip().str.upper()
        
        with closing(get_db_connection()) as conn:
            df['Weight'] = pd.to_numeric(df['Weight'], errors='coerce').fillna(0)
            
            # Exclude bulk loads (weight > 5000 lbs) EXCEPT if it is a put pile
            is_heavy = df['Weight'] > 5000
            is_put_pile = df['Process Type'].str.contains('PUT', na=False)
            
            df = df[~(is_heavy & ~is_put_pile)]
            
            df['pH'] = pd.to_numeric(df['pH'], errors='coerce').fillna(0)
            df['Age'] = pd.to_numeric(df['Age'], errors='coerce').fillna(0)
            
            df = df.drop_duplicates(subset=['Track No'], keep='last')
            
            # Determine active pipeline jobs (loads that are not yet final coded)
            active_jobs_rows = conn.execute('''
                SELECT DISTINCT job_id FROM drum_lab_queue WHERE status != 'FINAL CODED' AND job_id IS NOT NULL
                UNION
                SELECT DISTINCT job_id FROM drum_inventory WHERE TRIM(UPPER(process_type)) = 'PENDING SAMPLING' AND job_id IS NOT NULL
            ''').fetchall()
            active_job_ids = {row[0] for row in active_jobs_rows if row[0]}

            # Fetch existing drums from inventory prior to wiping
            try:
                existing_drums_raw = conn.execute("SELECT * FROM drum_inventory").fetchall()
                existing_drums = [dict(d) for d in existing_drums_raw]
            except Exception as ex:
                print(f"Error fetching existing drums: {ex}")
                existing_drums = []
                
            existing_map = {str(d['track_no']).strip().upper(): d for d in existing_drums if d.get('track_no')}
            existing_tracks_upper = set(existing_map.keys())

            conn.execute('DELETE FROM drum_inventory')
            
            # Query profiles database to map voc_percentage
            profiles_df = pd.read_sql_query("SELECT TRIM(UPPER(profile_number)) as profile_number, voc_percentage FROM profiles", conn)
            voc_dict = dict(zip(profiles_df['profile_number'], profiles_df['voc_percentage']))
            df['voc_ppm'] = pd.to_numeric(df['Inb Prof'].map(voc_dict), errors='coerce').fillna(0.0)
            df['voc_weight'] = df['Weight'] * df['voc_ppm']
            
            if 'Area' in df.columns:
                raw_locs = df['Area'].fillna('').astype(str).str.strip().str.replace("'", "")
                df['location'] = [v if v and v.upper() not in ('NAN', 'NONE', '<NA>') else None for v in raw_locs]
            else:
                df['location'] = None

            if 'Last Scan Date' in df.columns:
                raw_scans = df['Last Scan Date'].fillna('').astype(str).str.strip()
                df['last_scan_date'] = [v if v and v.upper() not in ('NAN', 'NONE', '<NA>') else '' for v in raw_scans]
            else:
                df['last_scan_date'] = None
                
            statuses = [_default_status_for_process_type(pt) for pt in df['Process Type']]
            cleaned_data = list(zip(df['Track No'], df['Inb Prof'], df['Process Type'], df['Weight'], df['pH'], df['Age'], df['voc_ppm'], df['voc_weight'], [date.today().isoformat()]*len(df), statuses, df['location'], df['last_scan_date']))
            conn.executemany("INSERT INTO drum_inventory (track_no, inb_prof, process_type, weight, ph, age, voc_ppm, voc_weight, import_date, status, location, last_scan_date) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", cleaned_data)

            # Auto-complete matching lab queue entries for containers that WIN VPI shows as coded:
            # If the VPI has them coded, we assume they were checked by the chemists and remove them from the active lab queue.
            try:
                conn.execute("""
                    UPDATE drum_lab_queue
                    SET status = 'FINAL CODED', coded_in_win = 1
                    WHERE TRIM(UPPER(drum_id)) IN (
                        SELECT TRIM(UPPER(track_no)) FROM drum_inventory 
                        WHERE status = 'FINAL CODED' OR process_type NOT IN ('UNCODED', 'PENDING SAMPLING', 'TESTED')
                    ) AND status != 'FINAL CODED'
                """)
                conn.execute("""
                    UPDATE drum_lab_queue
                    SET status = 'FINAL CODED', coded_in_win = 1
                    WHERE job_id IN (
                        SELECT job_id FROM drum_inventory 
                        GROUP BY job_id 
                        HAVING COUNT(1) > 0 AND COUNT(CASE WHEN status != 'FINAL CODED' THEN 1 END) = 0
                    ) AND status != 'FINAL CODED'
                """)
            except Exception as q_ex:
                print(f"Warning syncing lab queue with coded VPI inventory: {q_ex}")

            # Re-apply preserved statuses for containers present in the uploaded feed
            imported_tracks_upper = {str(t).strip().upper() for t in df['Track No']}
            preserve_pipeline = request.form.get('preserve_pipeline') == '1'
            merged_pipeline_count = 0
            
            for track_upper, p in existing_map.items():
                if track_upper in imported_tracks_upper:
                    # 1. Preserve job_id, manifest, and lab-measured pH/VOC if drum was already linked to a load
                    if p.get('job_id') or p.get('manifest'):
                        merged_pipeline_count += 1
                        prev_ph = p.get('ph') or 0
                        prev_voc = p.get('voc_ppm') or 0
                        prev_pt = str(p.get('process_type') or '').strip().upper()
                        curr_row = conn.execute("SELECT process_type, weight, ph, voc_ppm FROM drum_inventory WHERE TRIM(UPPER(track_no)) = ?", (track_upper,)).fetchone()
                        if curr_row:
                            curr_pt = str(curr_row['process_type'] or '').strip().upper()
                            curr_wt = float(curr_row['weight'] or 0)
                            curr_ph = float(curr_row['ph'] or 0)
                            curr_voc = float(curr_row['voc_ppm'] or 0)
                            final_ph = prev_ph if (curr_ph == 0 and prev_ph > 0) else curr_ph
                            final_voc = prev_voc if (prev_voc > 0 and (prev_pt == 'TESTED' or p.get('job_id'))) else curr_voc
                            final_voc_wt = curr_wt * final_voc
                            # Keep TESTED process_type if WIN still shows PENDING SAMPLING or UNCODED
                            final_pt = 'TESTED' if (prev_pt == 'TESTED' and curr_pt in ('PENDING SAMPLING', 'UNCODED')) else curr_pt
                            conn.execute("""
                                UPDATE drum_inventory 
                                SET job_id = COALESCE(?, job_id),
                                    manifest = COALESCE(?, manifest),
                                    ph = ?,
                                    voc_ppm = ?,
                                    voc_weight = ?,
                                    process_type = ?
                                WHERE TRIM(UPPER(track_no)) = ?
                            """, (p.get('job_id'), p.get('manifest'), final_ph, final_voc, final_voc_wt, final_pt, track_upper))

                    # 2. Preserve operator status:
                    prev_status = p.get('status')
                    if prev_status == 'REJECTED':
                        conn.execute("""
                            UPDATE drum_inventory 
                            SET status = 'REJECTED', reject_notes = ?, outgoing_manifest = ? 
                            WHERE TRIM(UPPER(track_no)) = ?
                        """, (p.get('reject_notes'), p.get('outgoing_manifest'), track_upper))
                    elif prev_status in ('PASS', 'FAIL'):
                        conn.execute("""
                            UPDATE drum_inventory SET status = ? WHERE TRIM(UPPER(track_no)) = ?
                        """, (prev_status, track_upper))
                    elif prev_status in ('RESAMPLE', 'MISSING'):
                        # If drum was uncoded / pending sampling and has now transitioned to a coded WIN process type,
                        # allow it to graduate to FINAL CODED; otherwise keep the RESAMPLE/MISSING flag.
                        curr_row = conn.execute("SELECT process_type FROM drum_inventory WHERE TRIM(UPPER(track_no)) = ?", (track_upper,)).fetchone()
                        curr_pt = _normalize_vpi_process_type(curr_row[0]) if curr_row else 'UNCODED'
                        prev_pt = _normalize_vpi_process_type(p.get('process_type'))
                        was_uncoded = prev_pt in ('PENDING SAMPLING', 'UNCODED', 'TESTED')
                        is_now_coded = curr_pt not in ('PENDING SAMPLING', 'UNCODED', 'TESTED')
                        if not (was_uncoded and is_now_coded):
                            conn.execute("""
                                UPDATE drum_inventory SET status = ? WHERE TRIM(UPPER(track_no)) = ?
                            """, (prev_status, track_upper))
                    elif prev_status == 'DELETED':
                        conn.execute("""
                            UPDATE drum_inventory SET status = 'DELETED' WHERE TRIM(UPPER(track_no)) = ?
                        """, (track_upper,))
                elif preserve_pipeline:
                    # Drum was NOT in the newly uploaded VPI feed, but user explicitly enabled pipeline preservation
                    job_id = p.get('job_id')
                    status_val = str(p.get('status') or '').strip().upper()
                    if status_val in ('DELETED', 'FINAL CODED'):
                        # Final Coded drums that drop off the VPI have been processed/disposed in WIN;
                        # they are no longer in the active sampling pipeline.
                        continue
                    norm_pt = _normalize_vpi_process_type(p.get('process_type'))
                    is_flagged_status = status_val in ('MISSING', 'RESAMPLE')
                    if norm_pt not in ('PENDING SAMPLING', 'UNCODED', 'TESTED') and not is_flagged_status:
                        # If the drum already has a final disposition process type and is not flagged missing/resample,
                        # it is not an active un-sampled pipeline drum.
                        continue
                    is_pending_sampling = norm_pt in ('PENDING SAMPLING', 'UNCODED')
                    is_active_pipeline = bool(is_pending_sampling or (job_id and job_id in active_job_ids))
                    is_flagged_status = status_val in ('MISSING', 'RESAMPLE')
                    
                    # Only preserve drums that are actually part of an active sampling pipeline load or flagged MISSING/RESAMPLE
                    if is_active_pipeline or is_flagged_status:
                        loc_val = p.get('location')
                        final_status = status_val if status_val else 'PLANT RECEIVED'
                        conn.execute("""
                            INSERT INTO drum_inventory (
                                track_no, inb_prof, manifest, process_type, weight, ph, age, 
                                voc_ppm, voc_weight, import_date, job_id, status, reject_notes, 
                                outgoing_manifest, location, last_scan_date
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """, (
                            p['track_no'], p['inb_prof'], p.get('manifest'), p['process_type'], 
                            p['weight'], p['ph'], p['age'], p['voc_ppm'], p['voc_weight'], 
                            p['import_date'], p.get('job_id'), final_status, p.get('reject_notes'), 
                            p.get('outgoing_manifest'), loc_val, p.get('last_scan_date')
                        ))

            # Store import summary metrics in session for the UI banner
            new_tracks_count = len(imported_tracks_upper - existing_tracks_upper)
            cleared_count = len(existing_tracks_upper - imported_tracks_upper)
            preserved_count = 0
            if preserve_pipeline:
                def _is_preserved_pipe(t):
                    dp = existing_map[t]
                    s_val = str(dp.get('status') or '').strip().upper()
                    if s_val in ('DELETED', 'FINAL CODED'):
                        return False
                    pt_val = _normalize_vpi_process_type(dp.get('process_type'))
                    if pt_val not in ('PENDING SAMPLING', 'UNCODED', 'TESTED'):
                        return False
                    return (
                        pt_val in ('PENDING SAMPLING', 'UNCODED') or
                        s_val in ('MISSING', 'RESAMPLE') or
                        (dp.get('job_id') and dp.get('job_id') in active_job_ids)
                    )
                preserved_count = len([t for t in existing_tracks_upper if t not in imported_tracks_upper and _is_preserved_pipe(t)])
                cleared_count = max(0, cleared_count - preserved_count)

            # VPI Landfill Disposal Logging & Reconciliation
            raw_proc_date = request.form.get('processed_date', '').strip()
            processed_date = raw_proc_date if raw_proc_date else _get_default_processed_date(conn)
            batch_id = f"VPI_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
            now_iso = datetime.now().isoformat()

            # Self-healing reconciliation: if any container previously marked as disposed reappears in WIN VPI,
            # remove it from vpi_disposal_log so it is never double-counted.
            reconciled_returned = 0
            try:
                conn.execute("CREATE TEMP TABLE IF NOT EXISTS _tmp_vpi_imported (track_no TEXT PRIMARY KEY)")
                conn.execute("DELETE FROM _tmp_vpi_imported")
                conn.executemany("INSERT OR IGNORE INTO _tmp_vpi_imported (track_no) VALUES (?)", [(t,) for t in imported_tracks_upper])
                rec_row = conn.execute("SELECT COUNT(1) FROM vpi_disposal_log v JOIN _tmp_vpi_imported t ON TRIM(UPPER(v.track_no)) = t.track_no").fetchone()
                reconciled_returned = rec_row[0] if rec_row else 0
                if reconciled_returned > 0:
                    conn.execute("DELETE FROM vpi_disposal_log WHERE TRIM(UPPER(track_no)) IN (SELECT track_no FROM _tmp_vpi_imported)")
                conn.execute("DROP TABLE IF EXISTS _tmp_vpi_imported")
            except Exception as rx:
                print(f"Warning during VPI self-healing reconciliation: {rx}")

            # Capture qualifying removed containers and put piles
            removed_tracks = existing_tracks_upper - imported_tracks_upper
            disposed_records = []
            disposed_drums_count = 0
            disposed_drums_tons = 0.0
            disposed_piles_count = 0
            disposed_piles_tons = 0.0

            for track_upper in removed_tracks:
                p = existing_map[track_upper]
                # Check if preserved in pipeline
                if preserve_pipeline:
                    job_id = p.get('job_id')
                    status_val = str(p.get('status') or '').strip().upper()
                    if status_val not in ('DELETED', 'FINAL CODED'):
                        norm_pt = _normalize_vpi_process_type(p.get('process_type'))
                        if norm_pt in ('PENDING SAMPLING', 'UNCODED', 'TESTED'):
                            is_pending_sampling = norm_pt in ('PENDING SAMPLING', 'UNCODED')
                            is_active_pipeline = bool(is_pending_sampling or (job_id and job_id in active_job_ids))
                            is_flagged_status = status_val in ('MISSING', 'RESAMPLE')
                            if is_active_pipeline or is_flagged_status:
                                continue  # Retained in facility drum inventory, not disposed

                # Only Final Coded onsite drums & put piles with weight > 0 qualify for Unit 35 landfill estimation
                # (Excludes UNCODED / Plant Received, Stab 13 Offsite, Stab 15 Hold, Rejected, Deleted, Missing, Resample)
                if not _is_eligible_for_landfill_disposal(p):
                    continue

                wt_lbs = float(p.get('weight') or 0.0)
                pt = _normalize_vpi_process_type(p.get('process_type'))
                item_cat = 'PUT_PILE' if 'PUT' in pt else 'DRUM'
                wt_tons = round(wt_lbs / 2000.0, 4)

                try:
                    voc_ppm = float(p.get('voc_ppm') or 0.0)
                except (ValueError, TypeError):
                    voc_ppm = 0.0
                if voc_ppm <= 0.0:
                    prof_key = str(p.get('inb_prof') or '').strip().upper()
                    voc_ppm = float(voc_dict.get(prof_key, 0.0) or 0.0)
                voc_product = round(voc_ppm * wt_tons, 4)

                disposed_records.append((
                    batch_id,
                    str(p.get('track_no') or track_upper).strip(),
                    processed_date,
                    now_iso,
                    p.get('inb_prof'),
                    p.get('manifest'),
                    p.get('job_id'),
                    p.get('process_type'),
                    item_cat,
                    wt_lbs,
                    wt_tons,
                    voc_ppm,
                    voc_product,
                    p.get('location'),
                    file.filename
                ))

                if item_cat == 'DRUM':
                    disposed_drums_count += 1
                    disposed_drums_tons += wt_tons
                else:
                    disposed_piles_count += 1
                    disposed_piles_tons += wt_tons

            if disposed_records:
                conn.executemany('''
                    INSERT OR REPLACE INTO vpi_disposal_log (
                        batch_id, track_no, processed_date, upload_timestamp,
                        inb_prof, manifest, job_id, process_type,
                        item_category, weight_lbs, weight_tons, voc_ppm,
                        voc_weight_product, last_location, vpi_filename
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ''', disposed_records)

            total_active = conn.execute("SELECT COUNT(*) FROM drum_inventory WHERE status != 'DELETED'").fetchone()[0]
            session['vpi_import_summary'] = {
                'total_imported': len(df),
                'new_drums': new_tracks_count,
                'merged_pipeline': merged_pipeline_count,
                'cleared_drums': cleared_count,
                'preserved_pipeline': preserved_count,
                'total_active': total_active,
                'disposed_drums_count': disposed_drums_count,
                'disposed_drums_tons': round(disposed_drums_tons, 2),
                'disposed_piles_count': disposed_piles_count,
                'disposed_piles_tons': round(disposed_piles_tons, 2),
                'disposed_total_tons': round(disposed_drums_tons + disposed_piles_tons, 2),
                'processed_date': processed_date,
                'reconciled_returned': reconciled_returned,
                'batch_id': batch_id
            }
                
            conn.commit()

            try:
                from shared_state import socketio
                socketio.emit('truck_update', {
                    'date': processed_date,
                    'action': 'vpi_disposal_logged',
                    'disposed_tons': round(disposed_drums_tons + disposed_piles_tons, 2)
                })
            except Exception:
                pass
    except Exception as e: 
        return f"Critical Error processing file: {e}", 500
    
    return redirect(url_for('stu_bp.stu_hub', view='inventory'))

@stu_bp.route('/clear_stale_drums', methods=['GET', 'POST'])
@stu_bp.route('/stu/clear_stale_drums', methods=['GET', 'POST'])
def clear_stale_drums():
    with closing(get_db_connection()) as conn:
        latest_date_row = conn.execute("SELECT MAX(import_date) FROM drum_inventory").fetchone()
        latest_date = latest_date_row[0] if latest_date_row else None
        if latest_date:
            res = conn.execute("DELETE FROM drum_inventory WHERE import_date != ? OR status = 'DELETED'", (latest_date,))
            conn.commit()
            total_active = conn.execute("SELECT COUNT(*) FROM drum_inventory WHERE status != 'DELETED'").fetchone()[0]
            session['vpi_import_summary'] = {
                'total_imported': total_active,
                'new_drums': 0,
                'cleared_drums': res.rowcount,
                'preserved_pipeline': 0,
                'total_active': total_active
            }
            flash(f"Successfully cleared {res.rowcount} stale/deleted containers from previous uploads (kept latest {latest_date} inventory).", "success")
        else:
            flash("No inventory records found to clean.", "info")
    return redirect(url_for('stu_bp.stu_hub', view='inventory'))

@stu_bp.route('/export_stu', methods=['POST'])
def export_stu():
    selected_ids = request.form.getlist('selected_drums')
    category = request.form.get('category_name', 'Custom')
    if not selected_ids: return "No drums selected for export", 400
        
    placeholders = ','.join('?' for _ in selected_ids)
    with closing(get_db_connection()) as conn:
        df = pd.read_sql_query(f"SELECT track_no, inb_prof, process_type, location, weight, ph, age, voc_ppm, voc_weight FROM drum_inventory WHERE id IN ({placeholders}) ORDER BY age DESC", conn, params=selected_ids)
        
    if df.empty: return "No data found", 400
    df.rename(columns={'track_no': 'Track No', 'inb_prof': 'Inb Prof', 'process_type': 'Process Type', 'location': 'Location', 'weight': 'Weight', 'ph': 'pH', 'age': 'Age', 'voc_ppm': 'VOC', 'voc_weight': 'VOC Weight'}, inplace=True)
    df.insert(0, ' ', '')
    
    output = BytesIO()
    clean_category = category.replace('_', ' ')
    date_str = date.today().strftime('%m-%d-%Y')
    
    with pd.ExcelWriter(output, engine='openpyxl') as writer:
        df.to_excel(writer, index=False, startrow=1, sheet_name=f"{category[:31]}")
        worksheet = writer.sheets[f"{category[:31]}"]
        worksheet.page_setup.fitToPage = True
        worksheet.page_setup.fitToWidth = 1
        worksheet.page_setup.fitToHeight = 0
        worksheet.page_setup.orientation = 'landscape'
        last_row = len(df) + 2  
        
        title_cell = worksheet.cell(row=1, column=1, value=f"{clean_category} - Generated On - {date.today().strftime('%m/%d/%Y')}")
        worksheet.merge_cells('A1:J1')
        title_cell.font = Font(size=18, bold=True)
        title_cell.alignment = Alignment(horizontal='center', vertical='center')
        
        for col_num in range(1, 11):
            worksheet.cell(row=2, column=col_num).font = Font(size=16, bold=True, underline='double')
            worksheet.cell(row=2, column=col_num).alignment = Alignment(horizontal='center')
            
        worksheet.column_dimensions['A'].width = 6
        thin_border = Border(left=Side(style='thin'), right=Side(style='thin'), top=Side(style='thin'), bottom=Side(style='thin'))
        
        for r in range(3, last_row + 1): 
            worksheet.cell(row=r, column=1).border = thin_border
            worksheet.cell(row=r, column=6).number_format = '0.00' 
            worksheet.cell(row=r, column=9).number_format = '0.00' 
            worksheet.cell(row=r, column=10).number_format = '0.00' 
            
        worksheet.cell(row=last_row + 2, column=4, value="Total Weight (lbs):").font = Font(bold=True)
        wt_tot = worksheet.cell(row=last_row + 2, column=5, value=f"=SUM(F3:F{last_row})")
        wt_tot.font = Font(bold=True)
        wt_tot.number_format = '#,##0.00'
        
        worksheet.cell(row=last_row + 3, column=4, value="Total Weight (tons):").font = Font(bold=True)
        wt_tons = worksheet.cell(row=last_row + 3, column=5, value=f"=E{last_row + 2}/2000")
        wt_tons.font = Font(bold=True)
        wt_tons.number_format = '#,##0.00'
        
        worksheet.cell(row=last_row + 2, column=8, value="Total VOC Weight:").font = Font(bold=True)
        voc_tot = worksheet.cell(row=last_row + 2, column=9, value=f"=SUM(J3:J{last_row})")
        voc_tot.font = Font(bold=True)
        voc_tot.number_format = '#,##0.00'
        
        worksheet.cell(row=last_row + 3, column=8, value="Average VOC:").font = Font(bold=True)
        voc_avg = worksheet.cell(row=last_row + 3, column=9, value=f"=AVERAGE(I3:I{last_row})")
        voc_avg.font = Font(bold=True)
        voc_avg.number_format = '0.00'
        
        for col_idx, col in enumerate(worksheet.columns, start=1):
            if col_idx == 1: continue 
            max_length = 0
            for cell in col:
                if cell.value is not None:
                    max_length = max(max_length, len(str(cell.value)))
            col_letter = worksheet.cell(row=2, column=col_idx).column_letter
            worksheet.column_dimensions[col_letter].width = max_length + 3

    output.seek(0)
    export_filename = f"{clean_category} {date_str}.xlsx"
    return send_file(output, as_attachment=True, download_name=export_filename, mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')

@stu_bp.route('/drum_action', methods=['POST'])
@stu_bp.route('/stu/drum_action', methods=['POST'])
def drum_action():
    drum_id = request.form.get('drum_id')
    action = request.form.get('action') # 'RESAMPLE' or 'REJECT'
    notes = request.form.get('reject_notes', '')
    manifest = request.form.get('outgoing_manifest', '')
    
    new_status = None
    with closing(get_db_connection()) as conn:
        if action == 'RESAMPLE':
            drum = conn.execute("SELECT status, process_type FROM drum_inventory WHERE id = ?", (drum_id,)).fetchone()
            if drum:
                if drum['status'] == 'RESAMPLE':
                    new_status = _default_status_for_process_type(drum['process_type'])
                else:
                    new_status = 'RESAMPLE'
                conn.execute("UPDATE drum_inventory SET status = ? WHERE id = ?", (new_status, drum_id))
        elif action == 'REJECT':
            conn.execute("UPDATE drum_inventory SET status = 'REJECTED', reject_notes = ?, outgoing_manifest = ? WHERE id = ?", (notes, manifest, drum_id))
            new_status = 'REJECTED'
        elif action == 'UPDATE_STATUS':
            target_status = request.form.get('status')
            if target_status == 'REJECTED':
                conn.execute("UPDATE drum_inventory SET status = 'REJECTED', reject_notes = ?, outgoing_manifest = ? WHERE id = ?", 
                             (notes, manifest, drum_id))
            else:
                conn.execute("UPDATE drum_inventory SET status = ?, reject_notes = NULL, outgoing_manifest = NULL WHERE id = ?", 
                             (target_status, drum_id))
            new_status = target_status
        conn.commit()
        
    if request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return jsonify({
            "status": "success", 
            "drum_id": drum_id, 
            "action": action, 
            "new_status": new_status,
            "reject_notes": notes,
            "outgoing_manifest": manifest
        })
    return redirect(url_for('stu_bp.stu_hub', view='inventory'))

@stu_bp.route('/stu/put_pile_action', methods=['POST'])
def put_pile_action():
    drum_id = request.form.get('drum_id')
    action = request.form.get('action') # 'PASS' or 'FAIL'
    recipe = request.form.get('recipe', '')
    notes = request.form.get('notes', '')
    
    with closing(get_db_connection()) as conn:
        drum = conn.execute("SELECT track_no FROM drum_inventory WHERE id = ?", (drum_id,)).fetchone()
        track_no = drum['track_no'] if drum else 'UNKNOWN'
        
        if action == 'PASS':
            conn.execute("UPDATE drum_inventory SET status = 'PASS' WHERE id = ?", (drum_id,))
        elif action == 'FAIL':
            conn.execute("UPDATE drum_inventory SET status = 'FAIL' WHERE id = ?", (drum_id,))
            conn.execute("INSERT INTO put_pile_retreats (track_no, retreat_date, recipe, notes) VALUES (?, ?, ?, ?)", 
                         (track_no, date.today().isoformat(), recipe, notes))
        conn.commit()
        
    if request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return jsonify({"status": "success", "drum_id": drum_id, "action": action, "new_status": action})
    return redirect(url_for('stu_bp.stu_hub', view='inventory'))

@stu_bp.route('/stu/bulk_resample', methods=['POST'])
def bulk_resample():
    if request.is_json:
        data = request.get_json()
        drum_ids = data.get('selected_drums', [])
    else:
        drum_ids = request.form.getlist('selected_drums')
        
    if not drum_ids:
        if request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return jsonify({"status": "success", "updated": []})
        return redirect(url_for('stu_bp.stu_hub', view='inventory'))
        
    updated = []
    with closing(get_db_connection()) as conn:
        for d_id in drum_ids:
            drum = conn.execute("SELECT status, process_type FROM drum_inventory WHERE id = ?", (d_id,)).fetchone()
            if drum:
                current_status = drum['status']
                process_type = drum['process_type']
                
                if current_status == 'RESAMPLE':
                    new_status = _default_status_for_process_type(process_type)
                else:
                    new_status = 'RESAMPLE'
                    
                conn.execute("UPDATE drum_inventory SET status = ? WHERE id = ?", (new_status, d_id))
                updated.append({"id": d_id, "status": new_status})
        conn.commit()
        
    if request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return jsonify({"status": "success", "updated": updated})
    return redirect(url_for('stu_bp.stu_hub', view='inventory'))

@stu_bp.route('/stu/audit_trail')
def stu_audit_trail():
    with closing(get_db_connection()) as conn:
        retreats = conn.execute("SELECT * FROM put_pile_retreats ORDER BY id DESC").fetchall()
    return render_template('stu_audit_trail.html', retreats=[dict(r) for r in retreats])

@stu_bp.route('/api/stu/clear_load', methods=['POST'])
@stu_bp.route('/api/drum_loads/clear', methods=['POST'])
def api_clear_load():
    data = request.get_json(silent=True) or {}
    if not data and request.form:
        job_ids = request.form.getlist('job_ids') or ([request.form.get('job_id')] if request.form.get('job_id') else [])
        action = request.form.get('action', 'archive')
    else:
        job_ids = data.get('job_ids') or ([data.get('job_id')] if data.get('job_id') else [])
        action = data.get('action', 'archive')

    job_ids = [str(j).strip() for j in job_ids if j and str(j).strip()]
    if not job_ids:
        if request.is_json:
            return jsonify({'error': 'No job_id provided'}), 400
        return redirect(request.referrer or url_for('stu_bp.stu_hub', view='pipeline'))

    action = str(action).strip().lower()
    if action not in ('archive', 'delete'):
        action = 'archive'

    with closing(get_db_connection()) as conn:
        placeholders = ','.join(['?'] * len(job_ids))
        if action == 'archive':
            # Update drum_inventory: mark pending sampling drums as TESTED
            conn.execute(f"""
                UPDATE drum_inventory
                SET process_type = 'TESTED'
                WHERE job_id IN ({placeholders}) AND TRIM(UPPER(process_type)) = 'PENDING SAMPLING'
            """, job_ids)
            # Update drum_lab_queue: mark status as 'FINAL CODED'
            conn.execute(f"""
                UPDATE drum_lab_queue
                SET status = 'FINAL CODED'
                WHERE job_id IN ({placeholders})
            """, job_ids)
        elif action == 'delete':
            # Delete lab queue records
            conn.execute(f"""
                DELETE FROM drum_lab_queue
                WHERE job_id IN ({placeholders})
            """, job_ids)
            # Delete pending sampling inventory drums created for this job
            conn.execute(f"""
                DELETE FROM drum_inventory
                WHERE job_id IN ({placeholders}) AND TRIM(UPPER(process_type)) = 'PENDING SAMPLING'
            """, job_ids)
            # Unlink job_id from any other remaining inventory drums
            conn.execute(f"""
                UPDATE drum_inventory
                SET job_id = NULL
                WHERE job_id IN ({placeholders})
            """, job_ids)

            for jid in job_ids:
                p_path = _get_packet_filepath(jid)
                if os.path.exists(p_path):
                    try:
                        os.remove(p_path)
                    except Exception:
                        pass

        conn.commit()

    try:
        from shared_state import socketio
        socketio.emit('drum_update', {'cleared_jobs': job_ids, 'action': action})
    except Exception as sock_e:
        print(f"Warning emitting socket drum_update: {sock_e}")

    if request.is_json:
        return jsonify({
            'success': True,
            'action': action,
            'cleared_count': len(job_ids),
            'job_ids': job_ids
        })
    return redirect(request.referrer or url_for('stu_bp.stu_hub', view='pipeline'))

@stu_bp.route('/api/stu/vpi_disposals/update_date', methods=['POST'])
def api_stu_vpi_disposals_update_date():
    data = request.get_json(silent=True) or request.form
    batch_id = (data.get('batch_id') or '').strip()
    new_date = (data.get('new_date') or '').strip()
    if not batch_id or not new_date:
        return jsonify({'success': False, 'error': 'batch_id and new_date are required'}), 400
    try:
        datetime.strptime(new_date, '%Y-%m-%d')
    except ValueError:
        return jsonify({'success': False, 'error': 'Invalid date format. Use YYYY-MM-DD'}), 400

    with closing(get_db_connection()) as conn:
        cursor = conn.cursor()
        cursor.execute("UPDATE vpi_disposal_log SET processed_date = ? WHERE batch_id = ?", (new_date, batch_id))
        affected = cursor.rowcount
        conn.commit()

    if affected == 0:
        return jsonify({'success': False, 'error': 'Batch not found'}), 404

    try:
        from shared_state import socketio
        socketio.emit('truck_update', {'date': new_date, 'action': 'vpi_disposal_date_updated', 'batch_id': batch_id})
    except Exception:
        pass

    return jsonify({'success': True, 'affected_items': affected, 'new_date': new_date})


@stu_bp.route('/api/stu/vpi_disposals/delete_batch', methods=['POST'])
def api_stu_vpi_disposals_delete_batch():
    data = request.get_json(silent=True) or request.form
    batch_id = (data.get('batch_id') or '').strip()
    if not batch_id:
        return jsonify({'success': False, 'error': 'batch_id is required'}), 400

    with closing(get_db_connection()) as conn:
        cursor = conn.cursor()
        # Fetch date prior to deletion so we can notify reports
        row = cursor.execute("SELECT processed_date FROM vpi_disposal_log WHERE batch_id = ? LIMIT 1", (batch_id,)).fetchone()
        proc_date = row[0] if row else None
        cursor.execute("DELETE FROM vpi_disposal_log WHERE batch_id = ?", (batch_id,))
        affected = cursor.rowcount
        conn.commit()

    if affected == 0:
        return jsonify({'success': False, 'error': 'Batch not found'}), 404

    try:
        from shared_state import socketio
        socketio.emit('truck_update', {'date': proc_date, 'action': 'vpi_disposal_deleted', 'batch_id': batch_id})
    except Exception:
        pass

    return jsonify({'success': True, 'deleted_items': affected, 'batch_id': batch_id})


@stu_bp.route('/api/stu/vpi_disposals/batch_details/<batch_id>', methods=['GET'])
def api_stu_vpi_disposals_batch_details(batch_id):
    batch_id = (batch_id or '').strip()
    with closing(get_db_connection()) as conn:
        rows = conn.execute('''
            SELECT id, track_no, processed_date, upload_timestamp, inb_prof, manifest, 
                   job_id, process_type, item_category, weight_lbs, weight_tons, voc_ppm, 
                   voc_weight_product, last_location, vpi_filename
            FROM vpi_disposal_log
            WHERE batch_id = ?
            ORDER BY item_category DESC, weight_lbs DESC
        ''', (batch_id,)).fetchall()
        items = [dict(r) for r in rows]
    return jsonify({'batch_id': batch_id, 'total_items': len(items), 'items': items})

