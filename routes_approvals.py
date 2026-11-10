from profile_services import calculate_sulfide_summary_stats, T_TABLE_90_CONFIDENCE, parse_ph_range, get_voc_ppm, get_merged_profile_data
from flask import Blueprint, render_template, request, redirect, url_for, jsonify, send_from_directory, send_file
import os
from werkzeug.utils import secure_filename
from datetime import date
from contextlib import closing
import pdfplumber
import re
import time
from database import get_db_connection
from shared_state import SCHEDULE_UPDATES

approvals_bp = Blueprint('approvals_bp', __name__)

def get_profile_registry_kpis():
    try:
        with closing(get_db_connection()) as conn:
            kpi_row = conn.execute('''
                SELECT 
                    COUNT(*) AS total,
                    SUM(CASE WHEN UPPER(TRIM(status)) IN ('ACTIVE', 'A', 'ACT') THEN 1 ELSE 0 END) AS active,
                    SUM(CASE WHEN UPPER(TRIM(status)) IN ('S', 'PENDING') OR UPPER(status) LIKE '%PENDING%' THEN 1 ELSE 0 END) AS pending_las,
                    SUM(CASE WHEN UPPER(TRIM(status)) IN ('EXPIRED', 'EXP') THEN 1 ELSE 0 END) AS expired,
                    SUM(CASE WHEN COALESCE(is_user_modified, 0) = 1 THEN 1 ELSE 0 END) AS hub_managed
                FROM profiles
                WHERE status != 'NOT FOUND'
            ''').fetchone()
            return {
                'total': kpi_row['total'] if kpi_row and kpi_row['total'] else 0,
                'active': kpi_row['active'] if kpi_row and kpi_row['active'] else 0,
                'pending_las': kpi_row['pending_las'] if kpi_row and kpi_row['pending_las'] else 0,
                'expired': kpi_row['expired'] if kpi_row and kpi_row['expired'] else 0,
                'hub_managed': kpi_row['hub_managed'] if kpi_row and kpi_row['hub_managed'] else 0
            }
    except Exception as e:
        print(f"[ERROR] Failed to fetch profile registry KPIs: {e}")
        return {'total': 0, 'active': 0, 'pending_las': 0, 'expired': 0, 'hub_managed': 0}

@approvals_bp.route('/approvals')
def approvals_portal():
    selected = request.args.get('selected_profile')
    if selected:
        return redirect(url_for('approvals_bp.approvals_profiles', selected_profile=selected))
    kpis = get_profile_registry_kpis()
    return render_template('approvals.html', show_view='log', today_str=date.today().isoformat(), kpis=kpis)

@approvals_bp.route('/approvals/profiles')
def approvals_profiles():
    kpis = get_profile_registry_kpis()
    return render_template('approvals.html', show_view='profiles', today_str=date.today().isoformat(), kpis=kpis)

@approvals_bp.route('/waste_acceptance')
def waste_acceptance():
    return redirect(url_for('stu_bp.stu_hub', view='pipeline'))

@approvals_bp.route('/waste_acceptance/checklist/<job_id>')
def waste_acceptance_checklist(job_id):
    with closing(get_db_connection()) as conn:
        # Fetch all labs for this job_id, joining with profile_wvi and profiles
        labs = conn.execute('''
            SELECT q.*, 
                   w.ph_min, w.ph_max, w.sulfides, w.cyanide, w.free_liquids, w.flashpoint, w.voc_ppm, w.color AS w_color,
                   w.treatment_information, w.notes_revisions, w.physical_description, w.handling_instruction,
                   w.generator_name, w.waste_name,
                   p.win_code, p.generator AS p_generator, p.waste_description AS p_waste_description,
                   p.ph_range AS p_ph_range, p.flash_point AS p_flash_point, p.voc_percentage AS p_voc_percentage,
                   p.special_handling AS p_special_handling, p.cyanide AS p_cyanide, p.sulfide AS p_sulfide,
                   p.free_liquids AS p_free_liquids, p.physical_appearance AS p_physical_appearance,
                   p.treatment_recipe AS p_treatment_recipe, p.color AS p_color
            FROM drum_lab_queue q
            LEFT JOIN profile_wvi w ON TRIM(UPPER(q.profile)) = TRIM(UPPER(w.profile))
            LEFT JOIN profiles p ON TRIM(UPPER(q.profile)) = TRIM(UPPER(p.profile_number))
            WHERE q.job_id = ?
        ''', (job_id,)).fetchall()
        
        # Fetch all related physical drums in drum_inventory for this job
        related_drums = conn.execute('''
            SELECT * FROM drum_inventory 
            WHERE job_id = ? AND process_type = 'PENDING SAMPLING'
        ''', (job_id,)).fetchall()

        # CP-1 Lab Stamp records for drums/profiles in this load (links to printable CP-1 report)
        cp1_by_drum, cp1_by_profile = {}, {}
        try:
            for sr in conn.execute('''
                SELECT id, drum_id, profile_number, lab_no FROM cp1_lab_stamps
                WHERE job_id = ? OR TRIM(UPPER(profile_number)) IN (
                    SELECT DISTINCT TRIM(UPPER(profile)) FROM drum_lab_queue WHERE job_id = ?
                )
                ORDER BY id DESC
            ''', (job_id, job_id)).fetchall():
                dk = str(sr['drum_id'] or '').strip().upper()
                pk = str(sr['profile_number'] or '').strip().upper()
                if dk and dk not in cp1_by_drum:
                    cp1_by_drum[dk] = sr
                if pk and pk not in cp1_by_profile:
                    cp1_by_profile[pk] = sr
        except Exception:
            pass
        
    labs_list = []
    for row in labs:
        lab = dict(row)
        
        # --- FALLBACK TO MASTER PROFILE REGISTRY (EXTRACTED PDF DATA) ---
        if not lab.get('generator_name') and lab.get('p_generator'):
            lab['generator_name'] = lab['p_generator']
        if not lab.get('waste_name') and lab.get('p_waste_description'):
            lab['waste_name'] = lab['p_waste_description']
        if not lab.get('flashpoint') and lab.get('p_flash_point'):
            lab['flashpoint'] = lab['p_flash_point']
            
        # Set color
        lab['color'] = lab.get('w_color') or lab.get('p_color') or ''
        
        if lab.get('ph_min') is None and lab.get('ph_max') is None and lab.get('p_ph_range'):
            import re
            ph_str = str(lab['p_ph_range']).strip().upper()
            if "7 (NEUTRAL)" in ph_str or ph_str == "7" or "7 NEUTRAL" in ph_str:
                lab['ph_min'] = 4.0
                lab['ph_max'] = 10.0
            else:
                m = re.findall(r'(\d+\.?\d*)', ph_str)
                if len(m) >= 2:
                    try:
                        lab['ph_min'] = float(m[0])
                        lab['ph_max'] = float(m[1])
                    except:
                        pass
                elif len(m) == 1:
                    try:
                        lab['ph_min'] = float(m[0])
                        lab['ph_max'] = float(m[0])
                    except:
                        pass
        if lab.get('voc_ppm') is None and lab.get('p_voc_percentage') is not None:
            try:
                val = float(lab['p_voc_percentage'])
                lab['voc_ppm'] = val
            except:
                pass
        if not lab.get('sulfides') and lab.get('p_sulfide'):
            lab['sulfides'] = lab['p_sulfide']
        lab['sulfide'] = lab.get('sulfides')
        if not lab.get('cyanide') and lab.get('p_cyanide'):
            lab['cyanide'] = lab['p_cyanide']
        if not lab.get('free_liquids') and lab.get('p_free_liquids'):
            lab['free_liquids'] = lab['p_free_liquids']
        if not lab.get('physical_description') and lab.get('p_physical_appearance'):
            lab['physical_description'] = lab['p_physical_appearance']
        if not lab.get('treatment_information') and lab.get('p_treatment_recipe'):
            lab['treatment_information'] = lab['p_treatment_recipe']
        if not lab.get('handling_instruction') and lab.get('p_special_handling'):
            lab['handling_instruction'] = lab['p_special_handling']

        stamp_match = cp1_by_drum.get(str(lab.get('drum_id') or '').strip().upper()) or cp1_by_profile.get(str(lab.get('profile') or '').strip().upper())
        lab['cp1_stamp_id'] = stamp_match['id'] if stamp_match else None
        lab['cp1_lab_no'] = stamp_match['lab_no'] if stamp_match else None
            
        labs_list.append(lab)
        
    drums_list = [dict(d) for d in related_drums]
    
    # Associate physical drums with their representing lab queue sample
    associated_track_nos = set()
    for lab in labs_list:
        lab_manifest = str(lab['manifest']).strip().upper()
        lab_profile = str(lab['profile']).strip().upper()
        
        batch_drums = []
        for drum in drums_list:
            drum_manifest = str(drum['manifest']).strip().upper() if drum.get('manifest') else ""
            drum_profile = str(drum['inb_prof']).strip().upper() if drum.get('inb_prof') else ""
            
            if drum_manifest == lab_manifest and drum_profile == lab_profile:
                batch_drums.append(drum)
                associated_track_nos.add(drum['track_no'])
                
        lab['batch_drums'] = batch_drums
        
    # Filter out unsampled drums (e.g., asbestos or other low-risk profiles)
    unsampled_drums = [d for d in drums_list if d['track_no'] not in associated_track_nos]
        
    # Drum Tagging Summary for Secondary Report integration
    from collections import defaultdict
    drum_tag_counts = defaultdict(int)
    final_coded_count = 0
    total_tag_drums = len(labs_list)
    for l in labs_list:
        t = l.get('final_tag_code') or l.get('auto_tag_code') or l.get('tag_code')
        if t:
            drum_tag_counts[t] += 1
        if l.get('coding_status') == 'FINAL CODED':
            final_coded_count += 1
            
    drum_tag_summary = {
        'total': total_tag_drums,
        'final_coded': final_coded_count,
        'is_all_final': (final_coded_count == total_tag_drums and total_tag_drums > 0),
        'tags': dict(drum_tag_counts)
    }

    return render_template('waste_acceptance.html', 
                           job_id=job_id, 
                           labs=labs_list, 
                           related_drums=drums_list,
                           unsampled_drums=unsampled_drums,
                           drum_tag_summary=drum_tag_summary,
                           today_str=date.today().isoformat())

@approvals_bp.route('/waste_acceptance/mark_coded', methods=['POST'])
def waste_acceptance_mark_coded():
    data = request.get_json() or {}
    lab_id = data.get('lab_id')
    coded = data.get('coded') # 1 or 0
    
    if lab_id is None or coded is None:
        return jsonify({'error': 'Missing lab_id or coded state'}), 400
        
    with closing(get_db_connection()) as conn:
        conn.execute('''
            UPDATE drum_lab_queue 
            SET coded_in_win = ? 
            WHERE id = ?
        ''', (int(coded), lab_id))
        
        # Fetch job_id to emit websocket update
        lab_row = conn.execute('SELECT job_id FROM drum_lab_queue WHERE id = ?', (lab_id,)).fetchone()
        job_id = lab_row['job_id'] if lab_row else None
        
        conn.commit()
        
        if job_id:
            from shared_state import socketio
            socketio.emit('drum_update', {'job_id': job_id})
            
    return jsonify({'success': True})

@approvals_bp.route('/waste_acceptance/finalize_load', methods=['POST'])
def waste_acceptance_finalize_load():
    job_id = request.form.get('job_id')
    if not job_id:
        return "Missing Load Number (job_id)", 400
        
    with closing(get_db_connection()) as conn:
        # Get all completed labs for this job_id
        labs = conn.execute('''
            SELECT * FROM drum_lab_queue 
            WHERE job_id = ? AND status = 'COMPLETED'
        ''', (job_id,)).fetchall()
        
        # 1. Update the drum_inventory drums that match the lab's manifest and profile
        for lab in labs:
            conn.execute('''
                UPDATE drum_inventory 
                SET process_type = 'TESTED', 
                    ph = ?, 
                    voc_ppm = ?, 
                    voc_weight = weight * ?
                WHERE job_id = ? AND manifest = ? AND inb_prof = ? AND process_type = 'PENDING SAMPLING'
            ''', (lab['ph_result'], lab['voc_result'], lab['voc_result'], job_id, lab['manifest'], lab['profile']))
            
        # 2. Update ALL remaining drums for this job_id that are PENDING SAMPLING to TESTED
        conn.execute('''
            UPDATE drum_inventory
            SET process_type = 'TESTED'
            WHERE job_id = ? AND process_type = 'PENDING SAMPLING'
        ''', (job_id,))
        
        # 3. Update the drum_lab_queue status to 'FINAL CODED' for this job_id
        conn.execute('''
            UPDATE drum_lab_queue 
            SET status = 'FINAL CODED' 
            WHERE job_id = ?
        ''', (job_id,))
        
        conn.commit()
        
        # Emit a socket update for the completed load
        from shared_state import socketio
        socketio.emit('drum_update', {'job_id': job_id})
        
    return redirect(url_for('stu_bp.stu_hub', view='pipeline'))

@approvals_bp.route('/api/parse_profile_pdf', methods=['POST'])
def parse_profile_pdf():
    """Extract profile data fields from an uploaded WVI PDF using spatial coordinate matching.

    Uses pdfplumber bounding-box geometry to locate and extract field values based
    on their approximate x/y positions on the WVI form layout. Coordinate bounds
    are calibrated against the standard Clean Harbors WVI PDF template.
    Returns a JSON dict of extracted field values for pre-population of the profile form.
    """
    if 'pdf_file' not in request.files:
        return jsonify({'error': 'No file part'}), 400
    file = request.files['pdf_file']
    if file.filename == '':
        return jsonify({'error': 'No selected file'}), 400
        
    extracted_data = {
        'profile_number': '', 'generator_name': '', 'waste_description': '', 
        'special_handling': '', 'physical_appearance': '',
        'epa_id': '', 'dot_description': '', 'state_waste_code': '', 
        'federal_waste_code': '', 'ph_range': '', 'flash_point': '',
        'cyanide': 'No', 'sulfide': 'No', 'free_liquids': 'No', 'ldr_required': 'No',
        'color': '', 'shipping_container_type': 'Containerized'
    }
    try:
        import pdfplumber
        import re
        import math
        
        def get_distance(x1, y1, x2, y2):
            return math.sqrt((x1-x2)**2 + (y1-y2)**2)

        def find_nearest_word(page, cm, max_dist=100):
            cx = (cm['x0'] + cm['x1']) / 2
            cy = (cm['top'] + cm['bottom']) / 2
            words = page.extract_words()
            closest = None
            min_d = max_dist
            for w in words:
                wx = (w['x0'] + w['x1']) / 2
                wy = (w['top'] + w['bottom']) / 2
                dist = get_distance(cx, cy, wx, wy)
                if dist < min_d:
                    min_d = dist
                    closest = w
            return closest, min_d

        with pdfplumber.open(file) as pdf:
            full_text = "".join([page.extract_text() + "\n" for page in pdf.pages if page.extract_text()])
            
            # Profile Number (supports suffixes like -B, -A, -1, etc.)
            prof_match = re.search(r'Profile No\.\s*([A-Z0-9\-_]+)', full_text, re.IGNORECASE)
            if not prof_match:
                prof_match = re.search(r'(?:Profile\s+No\.|Profile\s+#|Profile\s+Number[:\.\s]*)\s*([A-Z0-9\-_]+)', full_text, re.IGNORECASE)
            if prof_match:
                extracted_data['profile_number'] = prof_match.group(1).strip()
                
            # Generator Name
            gen_match = re.search(r'GENERATOR\s+NAME:\s*(.*?)(?:\n|$)', full_text, re.IGNORECASE)
            if gen_match:
                extracted_data['generator_name'] = gen_match.group(1).strip()
                
            # EPA ID
            epa_match = re.search(r'EPA\s+ID\s*(?:#/REGISTRATION\s*#)?\s*([A-Z0-9]+)', full_text, re.IGNORECASE)
            if epa_match:
                extracted_data['epa_id'] = epa_match.group(1).strip()
                
            # Waste Description
            desc_match = re.search(r'CUSTOMER\s+WASTE\s+DESCRIPTION:\s*(.*?)(?:\n|$)', full_text, re.IGNORECASE)
            if desc_match:
                extracted_data['waste_description'] = desc_match.group(1).strip()
                
            # DOT Description
            dot_match = re.search(r'DOT/TDG\s+PROPER\s+SHIPPING\s+NAME:\s*\n\s*(.*?)(?:\n|$)', full_text, re.IGNORECASE)
            if dot_match:
                extracted_data['dot_description'] = dot_match.group(1).strip()
                
            # Color will be extracted using spatial logic later
            
            # State and Federal Waste Codes will be extracted from page 2 using spatial logic
            
            # LDR Required
            ldr_cat_match = re.search(r'LDR\s+CATEGORY:\s*(.*?)(?:\n|$)', full_text, re.IGNORECASE)
            if ldr_cat_match:
                cat_text = ldr_cat_match.group(1).strip().lower()
                if "not subject" in cat_text:
                    extracted_data['ldr_required'] = "No"
                else:
                    extracted_data['ldr_required'] = "Yes"
            else:
                if len(pdf.pages) >= 3:
                    p3 = pdf.pages[2]
                    checkmarks = [img for img in p3.images if 8 < img['width'] < 12 and 8 < img['height'] < 12]
                    checkmarks = sorted(checkmarks, key=lambda c: c['top'])
                    if checkmarks:
                        closest, d = find_nearest_word(p3, checkmarks[0])
                        if closest:
                            ans = closest['text'].strip().capitalize()
                            extracted_data['ldr_required'] = "Yes" if ans == "Yes" else "No"

            # Checkmarks on page 1 for Physical Appearance, pH, Flash Point, Free Liquids
            p1 = pdf.pages[0]
            p1_checkmarks = [img for img in p1.images if 8 < img['width'] < 12 and 8 < img['height'] < 12]
            
            physical_state = "Solid"
            free_liquids = "No"
            ph_val = ""
            fp_val = ""
            
            for cm in p1_checkmarks:
                # 1. Physical State Checkbox (y-coordinate/top is roughly between 250 and 350)
                if 200 < cm['top'] < 360:
                    line_words = [w['text'] for w in p1.extract_words() if abs(w['top'] - cm['top']) < 8 and w['x0'] >= cm['x0'] - 2]
                    line_text = " ".join(line_words).lower()
                    if "solid without free liquid" in line_text:
                        physical_state = "Solid"
                        free_liquids = "No"
                    elif "liquid" in line_text or "sludge" in line_text:
                        physical_state = "Liquid"
                        if "free liquid" in line_text:
                            free_liquids = "Yes"
                    elif "powder" in line_text or "monolithic" in line_text:
                        physical_state = "Solid"
                    
                    # Shipping Container Type Check
                    if "container" in line_text or "drum" in line_text:
                        extracted_data['shipping_container_type'] = "Containerized"
                    elif "bulk solid" in line_text:
                        extracted_data['shipping_container_type'] = "Bulk Solid"
                    elif "bulk liquid" in line_text:
                        extracted_data['shipping_container_type'] = "Bulk Liquid"
                
                # 2. pH Checkbox (top is roughly between 380 and 550, x is strictly in the pH column)
                elif 380 < cm['top'] < 550 and 80 < cm['x0'] < 140:
                    line_words_raw = [w for w in p1.extract_words() if abs(w['top'] - cm['top']) < 5 and w['x0'] >= cm['x0'] - 2 and w['x0'] < cm['x0'] + 60]
                    line_words_raw = sorted(line_words_raw, key=lambda x: x['x0'])
                    line_text = " ".join([w['text'] for w in line_words_raw])
                    m = re.search(r'(<=?\s*\d+(?:\.\d+)?|\d+(?:\.\d+)?\s*-\s*\d+(?:\.\d+)?|\d+\s*\(Neutral\)|>=?\s*\d+(?:\.\d+)?)', line_text)
                    if m:
                        ph_val = m.group(1)

                # 3. Flash Point Checkbox (top is roughly between 380 and 550, x is strictly in the Flash Point column)
                elif 380 < cm['top'] < 550 and cm['x0'] < 50:
                    line_words_raw = [w for w in p1.extract_words() if abs(w['top'] - cm['top']) < 5 and w['x0'] >= cm['x0'] - 2 and w['x0'] < cm['x0'] + 60]
                    line_words_raw = sorted(line_words_raw, key=lambda x: x['x0'])
                    line_text = " ".join([w['text'] for w in line_words_raw])
                    m = re.search(r'(<=?\s*\d+|73\s*-\s*100|\d+\s*-\s*\d+|\d+\s*-\s*\d+|>\s*\d+)', line_text)
                    if m:
                        fp_val = m.group(1)

            extracted_data['physical_appearance'] = physical_state
            extracted_data['free_liquids'] = free_liquids
            extracted_data['ph_range'] = ph_val if ph_val else "7 (Neutral)"
            
            if physical_state == "Solid" and not fp_val:
                extracted_data['flash_point'] = "Not Required"
            elif fp_val:
                extracted_data['flash_point'] = fp_val.replace(' ', '') if '>' in fp_val or '<' in fp_val else fp_val
            else:
                extracted_data['flash_point'] = ">140"

            # Cyanide and Sulfide (page 2 checkmarks)
            cyanide = "No"
            sulfide = "No"
            if len(pdf.pages) >= 2:
                p2 = pdf.pages[1]
                p2_checkmarks = [img for img in p2.images if 8 < img['width'] < 12 and 8 < img['height'] < 12]
                for cm in p2_checkmarks:
                    line_words = sorted([w for w in p2.extract_words() if abs(w['top'] - cm['top']) < 8], key=lambda x: x['x0'])
                    line_text = " ".join([w['text'] for w in line_words]).lower()
                    if "cyanide" in line_text:
                        if cm['x0'] < 500:
                            cyanide = "Yes"
                    elif "sulfide" in line_text:
                        if cm['x0'] < 500:
                            sulfide = "Yes"
                            
                # Extract EPA and State Waste Codes from Page 2
                p2_words = p2.extract_words()
                
                # USEPA HAZARDOUS WASTE?
                usepa_word = next((w for w in p2_words if "USEPA" in w['text'].upper()), None)
                if usepa_word:
                    # Find the word "WASTE?" or similar on the same line to know where the label ends
                    waste_word = next((w for w in p2_words if "WASTE" in w['text'].upper() and w['x0'] > usepa_word['x0'] and abs(w['top'] - usepa_word['top']) < 10), usepa_word)
                    # Extract text strictly to the right of the label
                    line_words = sorted([w for w in p2_words if abs(w['top'] - usepa_word['top']) < 10 and w['x0'] > waste_word['x1'] + 5], key=lambda x: x['x0'])
                    fed_codes = [w['text'].strip() for w in line_words if w['text'].strip().upper() not in ['YES', 'NO', '?', 'APPLY']]
                    if fed_codes:
                        extracted_data['federal_waste_code'] = " ".join(fed_codes)
                        
                # STATE WASTE CODES
                # Explicitly ignore "Texas Waste Code" based on user request, only look for generic "State Waste Code"
                state_code_word = next((w for w in p2_words if "WASTE" in w['text'].upper() and "CODE" in "".join([ww['text'].upper() for ww in p2_words if abs(ww['top'] - w['top']) < 10]) and "STATE" in "".join([ww['text'].upper() for ww in p2_words if abs(ww['top'] - w['top']) < 10]) and "TEXAS" not in "".join([ww['text'].upper() for ww in p2_words if abs(ww['top'] - w['top']) < 10])), None)
                
                if state_code_word:
                    # Find the word "CODE" or "CODES" on the same line to know where the label ends
                    code_word = next((w for w in p2_words if "CODE" in w['text'].upper() and w['x0'] >= state_code_word['x0'] and abs(w['top'] - state_code_word['top']) < 10), state_code_word)
                    
                    # Find words either to the right of the label on the same line, or on the line directly below (within 15px)
                    line_words = []
                    for w in p2_words:
                        v_diff = w['top'] - state_code_word['top']
                        if abs(v_diff) < 3: # Same line
                            if w['x0'] > code_word['x1'] + 5:
                                line_words.append(w)
                        elif 3 <= v_diff < 15: # Line below
                            if w['x0'] >= state_code_word['x0'] - 60:
                                line_words.append(w)
                                
                    line_words = sorted(line_words, key=lambda x: x['x0'])
                    st_codes = [w['text'].strip() for w in line_words if w['text'].strip().upper() not in ['YES', 'NO', 'CODE', 'CODES', 'TEXAS', 'STATE', 'APPLY', '?']]
                    if st_codes:
                        extracted_data['state_waste_code'] = " ".join(st_codes)

            extracted_data['cyanide'] = cyanide
            extracted_data['sulfide'] = sulfide
            
            # Extract Color from Page 1 using spatial logic
            color_word = next((w for w in p1.extract_words() if w['text'].strip().upper() == 'COLOR'), None)
            if color_word:
                cx0, cx1, cbottom = color_word['x0'] - 20, color_word['x1'] + 60, color_word['bottom']
                color_vals = [w for w in p1.extract_words() if cbottom < w['top'] < cbottom + 50 and cx0 <= w['x0'] <= cx1]
                if color_vals:
                    color_vals.sort(key=lambda x: (x['top'], x['x0']))
                    extracted_data['color'] = " ".join([w['text'] for w in color_vals]).strip()

            
        return jsonify(extracted_data)
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@approvals_bp.route('/add_master_profile', methods=['POST'])
def add_master_profile():
    profile_number = (request.form.get('profile_number') or '').strip().upper()
    if not profile_number:
        return "Profile Number is required", 400

    generator = (request.form.get('generator') or request.form.get('generator_name') or '').strip().upper()
    epa_id = request.form.get('epa_id', '').strip().upper()
    waste_description = request.form.get('waste_description', '').strip().upper()
    win_code = request.form.get('win_code', '').strip().upper()
    special_handling = request.form.get('special_handling', '').strip().upper()
    ph_range = request.form.get('ph_range', '').strip().upper()
    physical_appearance = request.form.get('physical_appearance', '').strip()
    flash_point = request.form.get('flash_point', '').strip().upper()
    expiration_date = request.form.get('expiration_date', '').strip()
    
    ldr_required = request.form.get('ldr_required', 'No').strip()
    ldr_option_str = request.form.get('ldr_option', '').strip()
    ldr_option = int(ldr_option_str) if ldr_option_str.isdigit() else None

    if win_code == 'CBPR':
        if ldr_required != 'Yes':
            return "For WIN Code CBPR, LDR Required must be set to 'Yes'", 400
        if ldr_option is None:
            return "For WIN Code CBPR, an LDR Option must be selected", 400
    state_waste_code = request.form.get('state_waste_code', '').strip().upper()
    federal_waste_code = request.form.get('federal_waste_code', '').strip().upper()
    dot_description = request.form.get('dot_description', '').strip().upper()
    cyanide = request.form.get('cyanide', 'No').strip()
    sulfide = request.form.get('sulfide', 'No').strip()
    free_liquids = request.form.get('free_liquids', 'No').strip()
    lab_number = request.form.get('lab_number', '').strip().upper()
    color = request.form.get('color', '').strip().upper()
    shipping_container_type = request.form.get('shipping_container_type', 'Containerized').strip()

    is_cnia_prof = ('CNIA' in win_code) or ('CNIA' in profile_number)
    raw_voc_input = str(request.form.get('voc_percentage', '')).strip().upper()
    if raw_voc_input in ['NONE', 'N/A', 'NA', '0', '0.0']:
        voc_pct = 0.0
    elif raw_voc_input in ['TBD', '?', '']:
        voc_pct = 0.0 if is_cnia_prof else None
    else:
        try:
            voc_pct = float(raw_voc_input)
        except (ValueError, TypeError):
            voc_pct = 0.0 if is_cnia_prof else None

    status = request.form.get('status', 'ACTIVE').strip().upper()
    if status in ['A', 'ACT', 'APPROVED']:
        status = 'ACTIVE'
    treatment_recipe = request.form.get('treatment_recipe', '').strip()
    sample_procedures = request.form.get('sample_procedures', '').strip()
    verification_procedures = request.form.get('verification_procedures', '').strip()
    unloading_instructions = request.form.get('unloading_instructions', '').strip()
    special_instructions = request.form.get('special_instructions', '').strip()

    import time
    import shared_state
    excel_path = shared_state.get_master_excel_path() if hasattr(shared_state, 'get_master_excel_path') else shared_state.MASTER_EXCEL_PATH
    excel_mtime = None
    try:
        if os.path.exists(excel_path):
            excel_mtime = os.path.getmtime(excel_path)
    except Exception:
        pass
    if not excel_mtime:
        excel_mtime = time.time()

    with closing(get_db_connection()) as conn:
        existing = conn.execute('SELECT profile_number FROM profiles WHERE TRIM(UPPER(profile_number)) = ?', (profile_number,)).fetchone()
        if existing:
            conn.execute('''
                UPDATE profiles 
                SET generator = ?, waste_description = ?, win_code = ?, voc_percentage = ?, 
                    special_handling = ?, ph_range = ?, physical_appearance = ?, flash_point = ?, 
                    expiration_date = ?, epa_id = ?, ldr_required = ?, ldr_option = ?, state_waste_code = ?, 
                    federal_waste_code = ?, dot_description = ?, cyanide = ?, sulfide = ?, 
                    free_liquids = ?, status = ?, lab_number = ?, color = ?, treatment_recipe = ?,
                    shipping_container_type = ?, sample_procedures = ?, verification_procedures = ?,
                    unloading_instructions = ?, special_instructions = ?, last_synced_mtime = ?,
                    is_user_modified = 1, last_modified_date = CURRENT_TIMESTAMP
                WHERE TRIM(UPPER(profile_number)) = ?
            ''', (generator, waste_description, win_code, voc_pct, 
                  special_handling, ph_range, physical_appearance, flash_point, 
                  expiration_date, epa_id, ldr_required, ldr_option, state_waste_code, 
                  federal_waste_code, dot_description, cyanide, sulfide, 
                  free_liquids, status, lab_number, color, treatment_recipe,
                  shipping_container_type, sample_procedures, verification_procedures,
                  unloading_instructions, special_instructions, excel_mtime, profile_number))
        else:
            conn.execute('''
                INSERT INTO profiles (profile_number, generator, waste_description, win_code, voc_percentage, 
                                      special_handling, ph_range, physical_appearance, flash_point, expiration_date, 
                                      epa_id, status, ldr_required, ldr_option, state_waste_code, federal_waste_code, 
                                      dot_description, cyanide, sulfide, free_liquids, lab_number, color, treatment_recipe,
                                      shipping_container_type, sample_procedures, verification_procedures,
                                      unloading_instructions, special_instructions, last_synced_mtime,
                                      is_user_modified, last_modified_date)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, CURRENT_TIMESTAMP)
            ''', (profile_number, generator, waste_description, win_code, voc_pct, 
                  special_handling, ph_range, physical_appearance, flash_point, expiration_date, 
                  epa_id, status, ldr_required, ldr_option, state_waste_code, federal_waste_code, 
                  dot_description, cyanide, sulfide, free_liquids, lab_number, color, treatment_recipe,
                  shipping_container_type, sample_procedures, verification_procedures,
                  unloading_instructions, special_instructions, excel_mtime))
        # Sync open Waste Acceptance Log entry and active schedule rows
        if status == 'ACTIVE':
            conn.execute('''
                UPDATE waste_acceptance_log
                SET status = 'Approved',
                    expiration_date = CASE WHEN ? != '' THEN ? ELSE expiration_date END,
                    last_updated = CURRENT_TIMESTAMP
                WHERE TRIM(UPPER(profile_number)) = ?
                  AND COALESCE(is_archived, 0) = 0
                  AND status IN ('Needs Review', 'Expired', 'INACTIVE', 'Approved (Pending LAS)', 'Approved - Pending LAS', 'Pending LAS')
            ''', (expiration_date, expiration_date, profile_number))
        elif status == 'S':
            conn.execute('''
                UPDATE waste_acceptance_log
                SET status = 'Approved (Pending LAS)',
                    last_updated = CURRENT_TIMESTAMP
                WHERE TRIM(UPPER(profile_number)) = ?
                  AND COALESCE(is_archived, 0) = 0
            ''', (profile_number,))
        elif status in ('PENDING', 'NOT APPROVED'):
            conn.execute('''
                UPDATE waste_acceptance_log
                SET status = 'Needs Review',
                    last_updated = CURRENT_TIMESTAMP
                WHERE TRIM(UPPER(profile_number)) = ?
                  AND COALESCE(is_archived, 0) = 0
            ''', (profile_number,))
        elif status == 'EXPIRED':
            conn.execute('''
                UPDATE waste_acceptance_log
                SET status = 'Expired',
                    last_updated = CURRENT_TIMESTAMP
                WHERE TRIM(UPPER(profile_number)) = ?
                  AND COALESCE(is_archived, 0) = 0
            ''', (profile_number,))

        sched_voc = '0' if (is_cnia_prof or voc_pct == 0.0) else (str(int(round(voc_pct))) if voc_pct is not None else 'TBD')
        conn.execute('''
            UPDATE daily_schedule
            SET routing_code = CASE WHEN ? != '' THEN ? ELSE routing_code END,
                generator = CASE WHEN ? != '' THEN ? ELSE generator END,
                voc_level = ?
            WHERE TRIM(UPPER(profile_number)) = ?
        ''', (win_code, win_code, generator, generator, sched_voc, profile_number))

        if special_instructions:
            conn.execute('''
                UPDATE daily_schedule
                SET special_notes = ?
                WHERE TRIM(UPPER(profile_number)) = ?
                  AND (special_notes IS NULL OR TRIM(special_notes) = '')
            ''', (special_instructions.upper(), profile_number))

        conn.commit()

    try:
        from shared_state import socketio
        socketio.emit('schedule_update', {'date': 'GLOBAL'})
    except Exception:
        pass
        
    return redirect(url_for('approvals_bp.approvals_portal', selected_profile=profile_number))

@approvals_bp.route('/api/auto_sync_profiles', methods=['POST'])
def auto_sync_profiles():
    date_str = request.form.get('schedule_date')
    updates_made = False
    synced_count = 0
    
    import shared_state
    from database import ensure_profile_exists
    
    # Rely on _load_excel_dataframe's mtime check so we only re-parse MASTERPROFILE.xlsx when it actually changed on disk
    excel_path = shared_state.get_master_excel_path()
    local_app_excel = os.path.join(shared_state.APP_DIR, 'MASTERPROFILE.xlsx')
    is_live = bool(excel_path and os.path.exists(excel_path) and os.path.abspath(excel_path) != os.path.abspath(local_app_excel))
    
    if date_str:
        excel_mtime = None
        try:
            if excel_path and os.path.exists(excel_path):
                excel_mtime = os.path.getmtime(excel_path)
        except Exception:
            pass

        def _norm_voc(v, is_cnia_flag=False):
            if v is not None and str(v).strip().upper() not in ['', 'NONE', 'NAN', 'NULL', 'TBD', '?']:
                try:
                    return str(int(round(float(v))))
                except (ValueError, TypeError):
                    return '0' if is_cnia_flag else 'TBD'
            return '0' if is_cnia_flag else 'TBD'

        with closing(get_db_connection()) as conn:
            schedules = conn.execute('SELECT id, profile_number, voc_level, generator, routing_code FROM daily_schedule WHERE schedule_date = ?', (date_str,)).fetchall()
            
            distinct_profiles = {str(s['profile_number']).strip().upper() for s in schedules if s['profile_number'] and str(s['profile_number']).strip().upper() != 'BLCBPNONEB'}
            prof_cache = {}
            needs_commit = False
            for prof_num in distinct_profiles:
                prof_row = conn.execute('''
                    SELECT voc_percentage, generator, win_code, status, last_synced_mtime 
                    FROM profiles 
                    WHERE TRIM(UPPER(profile_number)) = ?
                ''', (prof_num,)).fetchone()
                
                if not prof_row or (excel_mtime and prof_row['last_synced_mtime'] != excel_mtime):
                    try:
                        ensure_profile_exists(conn, prof_num, force_refresh=False, commit=False)
                        needs_commit = True
                    except Exception:
                        pass
                    prof_row = conn.execute('''
                        SELECT voc_percentage, generator, win_code, status, last_synced_mtime 
                        FROM profiles 
                        WHERE TRIM(UPPER(profile_number)) = ?
                    ''', (prof_num,)).fetchone()
                if prof_row and prof_row['status'] != 'NOT FOUND':
                    prof_cache[prof_num] = prof_row

            for s in schedules:
                prof_num = str(s['profile_number']).strip().upper()
                prof = prof_cache.get(prof_num)
                
                if prof:
                    prof_win = str(prof['win_code'] or '').strip().upper()
                    prof_gen = str(prof['generator'] or '').strip().upper()
                    if 'HISTORIC' in prof_gen:
                        continue
                    is_cnia = ('CNIA' in prof_win) or ('CNIA' in prof_num)
                    new_voc = _norm_voc(prof['voc_percentage'], is_cnia)
                    cur_voc = _norm_voc(s['voc_level'], is_cnia)
                    cur_gen = str(s['generator'] or '').strip().upper()
                    cur_win = str(s['routing_code'] or '').strip().upper()
                    target_gen = prof_gen or cur_gen
                    target_win = prof_win or cur_win

                    # Only update the database IF the normalized values are actually different
                    if new_voc != cur_voc or target_gen != cur_gen or target_win != cur_win:
                        conn.execute('''
                            UPDATE daily_schedule 
                            SET voc_level = ?, generator = ?, routing_code = ?
                            WHERE id = ?
                        ''', (new_voc, target_gen, target_win, s['id']))
                        updates_made = True
                        needs_commit = True
                        synced_count += 1
                        
            if needs_commit:
                conn.commit()
                
        # Broadcast real-time update to all connected users
        if updates_made:
            now_ts = time.time()
            SCHEDULE_UPDATES[date_str] = now_ts
            SCHEDULE_UPDATES['GLOBAL'] = now_ts
            try:
                from shared_state import socketio
                socketio.emit('schedule_update', {'date': date_str})
            except Exception:
                pass
            
    return jsonify({
        'updated': updates_made,
        'synced_count': synced_count,
        'excel_path': excel_path,
        'is_live_onedrive': is_live
    })

from shared_state import UPLOADS_DIR
UPLOAD_FOLDER = UPLOADS_DIR

@approvals_bp.route('/api/profile/search')
def api_profile_search():
    query = request.args.get('q', '').strip()
    if not query:
        return jsonify([])
        
    with closing(get_db_connection()) as conn:
        like_query = f"%{query}%"
        exact_query = query.upper()
        rows = conn.execute('''
            SELECT p.*, 
                   w.verification_procedures AS wvi_verification_procedures, 
                   w.sample_procedures AS wvi_sample_procedures, 
                   w.unloading_instructions AS wvi_unloading_instructions, 
                   w.notes_revisions, 
                   w.treatment_information
            FROM profiles p
            LEFT JOIN profile_wvi w ON TRIM(UPPER(p.profile_number)) = TRIM(UPPER(w.profile))
            WHERE (p.profile_number LIKE ? OR p.generator LIKE ? OR p.lab_number LIKE ? OR p.win_code LIKE ? OR p.epa_id LIKE ?) AND p.status != 'NOT FOUND'
            ORDER BY CASE WHEN TRIM(UPPER(p.profile_number)) = ? THEN 0 ELSE 1 END, p.profile_number ASC
            LIMIT 50
        ''', (like_query, like_query, like_query, like_query, like_query, exact_query)).fetchall()
        
        # If no direct match in SQLite and query looks like a profile number, attempt lazy-load from Master Excel
        if not rows and len(query) >= 3:
            try:
                from database import ensure_profile_exists
                lazy_row = ensure_profile_exists(conn, query.upper())
                if lazy_row:
                    rows = conn.execute('''
                        SELECT p.*, 
                               w.verification_procedures AS wvi_verification_procedures, 
                               w.sample_procedures AS wvi_sample_procedures, 
                               w.unloading_instructions AS wvi_unloading_instructions, 
                               w.notes_revisions, 
                               w.treatment_information
                        FROM profiles p
                        LEFT JOIN profile_wvi w ON TRIM(UPPER(p.profile_number)) = TRIM(UPPER(w.profile))
                        WHERE TRIM(UPPER(p.profile_number)) = ?
                    ''', (exact_query,)).fetchall()
            except Exception:
                pass
        
    return jsonify([dict(r) for r in rows])

@approvals_bp.route('/api/profile/delete', methods=['POST'])
def api_profile_delete():
    data = request.json
    profile_number = data.get('profile_number')
    if not profile_number:
        return jsonify({'success': False, 'error': 'No profile number provided.'}), 400
        
    with closing(get_db_connection()) as conn:
        conn.execute('DELETE FROM profiles WHERE profile_number = ?', (profile_number,))
        conn.commit()
    
    return jsonify({'success': True})

@approvals_bp.route('/api/profile/<path:profile_number>/history')
def api_profile_history(profile_number):
    clean_profile = str(profile_number).strip().upper()
    with closing(get_db_connection()) as conn:
        drum_loads = conn.execute('''
            SELECT 
                manifest, 
                job_id, 
                import_date, 
                SUM(COALESCE(weight, 0)) AS weight, 
                COALESCE(process_type, 'Containerized') AS process_type, 
                MAX(ph) AS ph,
                MAX(voc_ppm) AS voc_ppm,
                'Drum' AS load_source
            FROM drum_inventory
            WHERE TRIM(UPPER(inb_prof)) = ?
            GROUP BY COALESCE(job_id, manifest), import_date
        ''', (clean_profile,)).fetchall()

        truck_loads = conn.execute('''
            SELECT 
                COALESCE(manifest_number, '---') AS manifest,
                COALESCE(truck_id, load_number, '---') AS job_id,
                COALESCE(date_received, time_in, '---') AS import_date,
                CASE
                    WHEN net_weight IS NOT NULL AND net_weight > 0 THEN
                        (CASE WHEN net_weight > 500 THEN net_weight ELSE net_weight * 2000.0 END)
                    WHEN gross_weight > 0 AND exit_weight > 0 AND gross_weight > exit_weight THEN
                        (gross_weight - exit_weight)
                    ELSE COALESCE(gross_weight, 0)
                END AS weight,
                COALESCE(container_type, shipping_mode, 'Yellow Entry') AS process_type,
                measured_ph AS ph,
                measured_voc AS voc_ppm,
                'Yellow / Bulk' AS load_source
            FROM truck_logs
            WHERE TRIM(UPPER(profile_number)) = ?
              AND UPPER(COALESCE(test_status, '')) NOT IN ('REJECTED', 'VOID', 'VOIDED')
        ''', (clean_profile,)).fetchall()

        all_loads = [dict(l) for l in drum_loads] + [dict(l) for l in truck_loads]
        all_loads.sort(key=lambda x: str(x.get('import_date') or ''), reverse=True)

    return jsonify(all_loads)
@approvals_bp.route('/api/profile/<path:profile_number>/drum_history')
def api_profile_drum_history(profile_number):
    profile_clean = str(profile_number).strip().upper()
    with closing(get_db_connection()) as conn:
        drums = conn.execute('''
            SELECT q.drum_id, q.job_id, q.manifest, q.tests_required, q.status, MAX(i.import_date) AS import_date
            FROM drum_lab_queue q
            LEFT JOIN drum_inventory i ON TRIM(UPPER(q.drum_id)) = TRIM(UPPER(i.track_no))
            WHERE TRIM(UPPER(q.profile)) = ?
            GROUP BY q.id
            ORDER BY import_date DESC, q.id DESC
        ''', (profile_clean,)).fetchall()
    return jsonify([dict(d) for d in drums])

@approvals_bp.route('/api/profile/<path:profile_number>/sync', methods=['POST'])
def api_profile_sync(profile_number):
    profile_clean = str(profile_number).strip().upper()
    with closing(get_db_connection()) as conn:
        # Clear last_synced_mtime to force a fresh sync
        conn.execute('UPDATE profiles SET last_synced_mtime = NULL WHERE TRIM(UPPER(profile_number)) = ?', (profile_clean,))
        conn.commit()
        
        # Trigger ensure_profile_exists
        from database import ensure_profile_exists
        row = ensure_profile_exists(conn, profile_clean, force_refresh=True, force_overwrite_user=True)
        if not row:
            return jsonify({'error': 'Profile not found in Excel.'}), 404
            
        joined = conn.execute('''
            SELECT p.*, 
                   w.verification_procedures AS wvi_verification_procedures, 
                   w.sample_procedures AS wvi_sample_procedures, 
                   w.unloading_instructions AS wvi_unloading_instructions, 
                   w.notes_revisions, 
                   w.treatment_information
            FROM profiles p
            LEFT JOIN profile_wvi w ON TRIM(UPPER(p.profile_number)) = TRIM(UPPER(w.profile))
            WHERE TRIM(UPPER(p.profile_number)) = ?
        ''', (profile_clean,)).fetchone()
            
    return jsonify(dict(joined or row))

@approvals_bp.route('/api/master_profile/status')
def api_master_profile_status():
    import shared_state
    excel_path = shared_state.get_master_excel_path() if hasattr(shared_state, 'get_master_excel_path') else shared_state.MASTER_EXCEL_PATH
    exists = os.path.exists(excel_path) if excel_path else False
    size = os.path.getsize(excel_path) if exists else 0
    mtime = os.path.getmtime(excel_path) if exists else 0
    import datetime
    mtime_str = datetime.datetime.fromtimestamp(mtime).strftime('%Y-%m-%d %H:%M:%S') if mtime else 'N/A'
    return jsonify({
        'path': excel_path,
        'exists': exists,
        'size_bytes': size,
        'last_modified': mtime_str
    })

@approvals_bp.route('/api/master_profile/seed_missing', methods=['POST'])
def api_seed_missing_profiles():
    try:
        from profile_services import seed_missing_profiles_from_excel
        with closing(get_db_connection()) as conn:
            result = seed_missing_profiles_from_excel(conn)
        return jsonify(result)
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

@approvals_bp.route('/api/master_profile/registry')
def api_master_profile_registry():
    q = request.args.get('q', '').strip()
    status_filter = request.args.get('status', 'ALL').strip().upper()
    win_filter = request.args.get('win_code', 'ALL').strip().upper()
    container_filter = request.args.get('container_type', 'ALL').strip()
    source_filter = request.args.get('source', 'ALL').strip().upper()
    page = max(1, request.args.get('page', 1, type=int))
    page_size_arg = request.args.get('page_size', '100').strip().upper()
    page_size = 100 if page_size_arg not in ['50', '100', '250', 'ALL'] else (100000 if page_size_arg == 'ALL' else int(page_size_arg))
    sort_key = request.args.get('sort', 'profile_number').strip().lower()
    sort_dir = request.args.get('dir', 'asc').strip().lower()

    valid_sorts = {
        'profile_number': 'p.profile_number',
        'generator': 'p.generator',
        'win_code': 'p.win_code',
        'status': 'p.status',
        'expiration_date': 'p.expiration_date',
        'last_modified_date': 'p.last_modified_date'
    }
    order_col = valid_sorts.get(sort_key, 'p.profile_number')
    order_direction = 'DESC' if sort_dir == 'desc' else 'ASC'

    where_clauses = ["p.status != 'NOT FOUND'"]
    params = []

    if q:
        like_q = f"%{q}%"
        where_clauses.append("(p.profile_number LIKE ? OR p.generator LIKE ? OR p.waste_description LIKE ? OR p.epa_id LIKE ? OR p.win_code LIKE ? OR p.lab_number LIKE ?)")
        params.extend([like_q, like_q, like_q, like_q, like_q, like_q])

    if status_filter != 'ALL':
        if status_filter == 'ACTIVE':
            where_clauses.append("UPPER(TRIM(p.status)) IN ('ACTIVE', 'A', 'ACT')")
        elif status_filter == 'S':
            where_clauses.append("(UPPER(TRIM(p.status)) IN ('S', 'PENDING') OR UPPER(p.status) LIKE '%PENDING%')")
        elif status_filter == 'EXPIRED':
            where_clauses.append("UPPER(TRIM(p.status)) IN ('EXPIRED', 'EXP')")
        elif status_filter == 'NOT APPROVED':
            where_clauses.append("UPPER(TRIM(p.status)) IN ('NOT APPROVED', 'REJECTED', 'INACTIVE')")

    if win_filter != 'ALL':
        where_clauses.append("(UPPER(TRIM(p.win_code)) = ? OR UPPER(TRIM(p.win_code)) LIKE ?)")
        params.extend([win_filter, f"{win_filter}%"])

    if container_filter != 'ALL':
        if container_filter == 'Containerized':
            where_clauses.append("(p.shipping_container_type = 'Containerized' OR (p.shipping_container_type IS NULL AND (UPPER(COALESCE(p.comments, '')) LIKE '%SIP%' OR UPPER(COALESCE(p.comments, '')) LIKE '%TREA%')))")
        elif container_filter == 'Bulk Liquid':
            where_clauses.append("(p.shipping_container_type = 'Bulk Liquid' OR (p.shipping_container_type IS NULL AND UPPER(p.win_code) IN ('CNOS', 'CBPS')))")
        elif container_filter == 'Bulk Solid':
            where_clauses.append("(p.shipping_container_type = 'Bulk Solid' OR (p.shipping_container_type IS NULL AND UPPER(COALESCE(p.win_code, '')) NOT IN ('CNOS', 'CBPS') AND UPPER(COALESCE(p.comments,'')) NOT LIKE '%SIP%' AND UPPER(COALESCE(p.comments,'')) NOT LIKE '%TREA%'))")

    if source_filter != 'ALL':
        if source_filter == 'HUB':
            where_clauses.append("COALESCE(p.is_user_modified, 0) = 1")
        elif source_filter == 'EXCEL':
            where_clauses.append("COALESCE(p.is_user_modified, 0) = 0")

    where_sql = " AND ".join(where_clauses)

    with closing(get_db_connection()) as conn:
        kpi_row = conn.execute('''
            SELECT 
                COUNT(*) AS total,
                SUM(CASE WHEN UPPER(TRIM(status)) IN ('ACTIVE', 'A', 'ACT') THEN 1 ELSE 0 END) AS active,
                SUM(CASE WHEN UPPER(TRIM(status)) IN ('S', 'PENDING') OR UPPER(status) LIKE '%PENDING%' THEN 1 ELSE 0 END) AS pending_las,
                SUM(CASE WHEN UPPER(TRIM(status)) IN ('EXPIRED', 'EXP') THEN 1 ELSE 0 END) AS expired,
                SUM(CASE WHEN COALESCE(is_user_modified, 0) = 1 THEN 1 ELSE 0 END) AS hub_managed
            FROM profiles
            WHERE status != 'NOT FOUND'
        ''').fetchone()

        kpis = {
            'total': kpi_row['total'] if kpi_row else 0,
            'active': kpi_row['active'] if kpi_row else 0,
            'pending_las': kpi_row['pending_las'] if kpi_row else 0,
            'expired': kpi_row['expired'] if kpi_row else 0,
            'hub_managed': kpi_row['hub_managed'] if kpi_row else 0
        }

        count_sql = f"SELECT COUNT(*) FROM profiles p WHERE {where_sql}"
        total_matches = conn.execute(count_sql, params).fetchone()[0]

        offset = (page - 1) * page_size
        query_sql = f'''
            SELECT p.*, 
                   w.verification_procedures AS wvi_verification_procedures, 
                   w.sample_procedures AS wvi_sample_procedures, 
                   w.unloading_instructions AS wvi_unloading_instructions, 
                   w.notes_revisions, 
                   w.treatment_information
            FROM profiles p
            LEFT JOIN profile_wvi w ON TRIM(UPPER(p.profile_number)) = TRIM(UPPER(w.profile))
            WHERE {where_sql}
            ORDER BY {order_col} {order_direction}
            LIMIT ? OFFSET ?
        '''
        rows = conn.execute(query_sql, params + [page_size, offset]).fetchall()

        profiles_list = []
        for r in rows:
            p_dict = dict(r)
            if not p_dict.get('shipping_container_type'):
                comments = str(p_dict.get('comments') or '').upper()
                win = str(p_dict.get('win_code') or '').upper()
                if 'SIP' in comments or 'TREA' in comments:
                    p_dict['shipping_container_type'] = 'Containerized'
                elif win in ['CNOS', 'CBPS']:
                    p_dict['shipping_container_type'] = 'Bulk Liquid'
                else:
                    p_dict['shipping_container_type'] = 'Bulk Solid'
            profiles_list.append(p_dict)

    return jsonify({
        'profiles': profiles_list,
        'kpis': kpis,
        'total_matches': total_matches,
        'page': page,
        'page_size': page_size if page_size_arg != 'ALL' else 'ALL',
        'total_pages': max(1, (total_matches + page_size - 1) // page_size) if page_size_arg != 'ALL' else 1
    })

@approvals_bp.route('/api/master_profile/export_excel')
def api_master_profile_export_excel():
    from excel_exports import generate_master_profile_excel
    with closing(get_db_connection()) as conn:
        buf = generate_master_profile_excel(conn)
    
    filename = f"MASTERPROFILE_HUB_EXPORT_{date.today().isoformat()}.xlsx"
    return send_file(
        buf,
        as_attachment=True,
        download_name=filename,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )

@approvals_bp.route('/api/profile/<path:profile_number>/upload', methods=['POST'])
def api_profile_upload(profile_number):
    if 'file' not in request.files:
        return jsonify({'error': 'No file part'}), 400
    
    files = request.files.getlist('file')
    if not files or all(file.filename == '' for file in files):
        return jsonify({'error': 'No selected files'}), 400
        
    uploaded_files = []
    with closing(get_db_connection()) as conn:
        for file in files:
            if file and file.filename != '':
                import time
                filename = secure_filename(file.filename)
                
                # Create a subfolder for the profile
                profile_dir_name = secure_filename(profile_number)
                profile_dir_path = os.path.join(UPLOAD_FOLDER, profile_dir_name)
                if not os.path.exists(profile_dir_path):
                    os.makedirs(profile_dir_path)
                
                # Append a timestamp to the original filename to prevent overwrites
                save_name = f"{int(time.time())}_{filename}"
                relative_path = f"{profile_dir_name}/{save_name}"
                file_path = os.path.join(profile_dir_path, save_name)
                
                file.save(file_path)
                
                # Real-time backup to network I: drive if mounted (runs with retries to prevent WinError 32 file lock crashes)
                try:
                    import shutil
                    import time
                    i_dirs = [
                        r"I:\Buttonwillow\LAB\Operations App\uploads",
                        r"I:\Buttonwillow\LAB\Operations App\uploads_backup"
                    ]
                    if os.path.exists(r"I:\\") or os.path.exists(r"I:\Buttonwillow"):
                        for i_dir in i_dirs:
                            net_dest = os.path.join(i_dir, relative_path)
                            os.makedirs(os.path.dirname(net_dest), exist_ok=True)
                            for attempt in range(3):
                                try:
                                    shutil.copy2(file_path, net_dest)
                                    break
                                except Exception as copy_attempt_err:
                                    time.sleep(0.3)
                except Exception as net_e:
                    print(f"Real-time network upload backup warning: {net_e}")

                conn.execute('''
                    INSERT INTO profile_attachments (profile_number, filename, file_path)
                    VALUES (?, ?, ?)
                ''', (profile_number, filename, relative_path))
                uploaded_files.append(filename)
        conn.commit()
        
    return jsonify({'success': True, 'filenames': uploaded_files})

@approvals_bp.route('/api/profile/attachment/<int:attachment_id>/delete', methods=['POST'])
def api_delete_attachment(attachment_id):
    with closing(get_db_connection()) as conn:
        attachment = conn.execute('SELECT file_path FROM profile_attachments WHERE id = ?', (attachment_id,)).fetchone()
        if not attachment:
            return jsonify({'error': 'Attachment not found'}), 404
        
        file_path = attachment['file_path']
        full_path = os.path.join(UPLOAD_FOLDER, file_path)
        
        # Delete from database
        conn.execute('DELETE FROM profile_attachments WHERE id = ?', (attachment_id,))
        conn.commit()
        
        # Delete physical local file
        if os.path.exists(full_path):
            try:
                os.remove(full_path)
            except Exception as e:
                print(f"Error deleting file {full_path}: {e}")
                
        # Also remove from network backup if mounted
        try:
            i_uploads_dir = os.environ.get("I_DRIVE_UPLOADS_DIR", r"I:\Buttonwillow\LAB\Operations App\uploads_backup")
            net_full = os.path.join(i_uploads_dir, file_path)
            if os.path.exists(net_full):
                os.remove(net_full)
        except Exception:
            pass
                
    return jsonify({'success': True})

@approvals_bp.route('/api/profile/<path:profile_number>/attachments')
def api_profile_attachments(profile_number):
    with closing(get_db_connection()) as conn:
        attachments = conn.execute('''
            SELECT id, filename, file_path, upload_date 
            FROM profile_attachments
            WHERE profile_number = ?
            ORDER BY upload_date DESC
        ''', (profile_number,)).fetchall()
    return jsonify([dict(a) for a in attachments])

# ==========================================
# VOC ANALYZER & SULFIDE STATISTICAL TESTING LOGS
# ==========================================

T_TABLE_90_CONFIDENCE = {
    1: 3.078,
    2: 1.886,
    3: 1.638,
    4: 1.533
}

@approvals_bp.route('/api/profile/<path:profile_number>/voc_analyzer', methods=['GET', 'POST'])
def api_profile_voc_analyzer(profile_number):
    profile_clean = str(profile_number).strip().upper()
    with closing(get_db_connection()) as conn:
        if request.method == 'POST':
            data = request.json or request.form
            cp1_number = str(data.get('cp1_number', '')).strip().upper()
            try:
                voc_val = float(data.get('voc_analyzer_value'))
            except (ValueError, TypeError):
                return jsonify({'error': 'Invalid VOC Analyzer reading'}), 400
                
            orig_voc = data.get('original_voc_value')
            try:
                orig_voc = float(orig_voc) if orig_voc is not None else None
            except:
                orig_voc = None
                
            tested_by = str(data.get('tested_by', 'Lab Chemist')).strip()
            notes = str(data.get('notes', '')).strip()
            
            conn.execute('''
                INSERT INTO voc_analyzer_logs (
                    profile_number, cp1_number, voc_analyzer_value, original_voc_value, tested_by, notes
                ) VALUES (?, ?, ?, ?, ?, ?)
            ''', (profile_clean, cp1_number, voc_val, orig_voc, tested_by, notes))
            conn.commit()
            return jsonify({'success': True})
            
        else:
            logs = conn.execute('''
                SELECT id, cp1_number, voc_analyzer_value, original_voc_value, tested_by, test_date, notes
                FROM voc_analyzer_logs
                WHERE TRIM(UPPER(profile_number)) = ?
                ORDER BY test_date DESC
            ''', (profile_clean,)).fetchall()
            return jsonify([dict(l) for l in logs])


from profile_services import calculate_sulfide_summary_stats

@approvals_bp.route('/api/profile/<path:profile_number>/sulfide_log', methods=['GET', 'POST'])
def api_profile_sulfide_log(profile_number):
    profile_clean = str(profile_number).strip().upper()
    import json, math
    with closing(get_db_connection()) as conn:
        if request.method == 'POST':
            data = request.json or request.form
            cp1_number = str(data.get('cp1_number', '')).strip().upper()
            lab_number = str(data.get('lab_number', '')).strip().upper()
            weight_ticket = str(data.get('weight_ticket', '')).strip().upper()
            tested_by = str(data.get('tested_by', 'Lab Chemist')).strip()
            notes = str(data.get('notes', '')).strip()
            test_date_input = data.get('test_date')
            
            tot_val = data.get('total_sulfide')
            react_val = data.get('reactive_sulfide')
            
            # Single sample validation
            if tot_val is None or str(tot_val).strip() == '':
                # Check legacy array input fallback
                tot_raw = data.get('total_sulfide_samples', [])
                if not tot_raw:
                    return jsonify({'error': 'Total Sulfide (mg/kg) is required.'}), 400
                tot_val = tot_raw[0] if isinstance(tot_raw, list) else float(tot_raw)
                
            tot_num = float(tot_val)
            react_num = float(react_val) if (react_val is not None and str(react_val).strip() != '') else None
            
            if test_date_input:
                conn.execute('''
                    INSERT INTO sulfide_testing_logs (
                        profile_number, cp1_number, lab_number, weight_ticket,
                        total_sulfide, reactive_sulfide, tested_by, test_date, notes
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ''', (
                    profile_clean, cp1_number, lab_number, weight_ticket,
                    tot_num, react_num, tested_by, test_date_input, notes
                ))
            else:
                conn.execute('''
                    INSERT INTO sulfide_testing_logs (
                        profile_number, cp1_number, lab_number, weight_ticket,
                        total_sulfide, reactive_sulfide, tested_by, notes
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ''', (
                    profile_clean, cp1_number, lab_number, weight_ticket,
                    tot_num, react_num, tested_by, notes
                ))
            conn.commit()
            
            # Fetch all logs to compute summary
            rows = conn.execute('''
                SELECT * FROM sulfide_testing_logs
                WHERE TRIM(UPPER(profile_number)) = ?
                ORDER BY test_date ASC, id ASC
            ''', (profile_clean,)).fetchall()
            logs = [dict(r) for r in rows]
            stats = calculate_sulfide_summary_stats(logs)
            
            return jsonify({
                'success': True,
                'stats': stats,
                'logs': logs
            })
        else:
            rows = conn.execute('''
                SELECT * FROM sulfide_testing_logs
                WHERE TRIM(UPPER(profile_number)) = ?
                ORDER BY test_date ASC, id ASC
            ''', (profile_clean,)).fetchall()
            logs = [dict(r) for r in rows]
            stats = calculate_sulfide_summary_stats(logs)
            return jsonify({'logs': logs, 'stats': stats})


@approvals_bp.route('/api/profile/sulfide_log/<int:log_id>', methods=['PUT', 'DELETE'])
def api_profile_sulfide_log_item(log_id):
    with closing(get_db_connection()) as conn:
        log = conn.execute('SELECT * FROM sulfide_testing_logs WHERE id = ?', (log_id,)).fetchone()
        if not log:
            return jsonify({'error': 'Log entry not found'}), 404
            
        profile_clean = log['profile_number']
        
        if request.method == 'DELETE':
            conn.execute('DELETE FROM sulfide_testing_logs WHERE id = ?', (log_id,))
            conn.commit()
        elif request.method == 'PUT':
            data = request.json or request.form
            cp1_number = str(data.get('cp1_number', '')).strip().upper()
            lab_number = str(data.get('lab_number', '')).strip().upper()
            weight_ticket = str(data.get('weight_ticket', '')).strip().upper()
            tested_by = str(data.get('tested_by', log['tested_by'] or 'Lab Chemist')).strip()
            notes = str(data.get('notes', '')).strip()
            test_date_input = data.get('test_date')
            
            tot_val = data.get('total_sulfide')
            react_val = data.get('reactive_sulfide')
            
            tot_num = float(tot_val) if (tot_val is not None and str(tot_val).strip() != '') else log['total_sulfide']
            react_num = float(react_val) if (react_val is not None and str(react_val).strip() != '') else None
            
            conn.execute('''
                UPDATE sulfide_testing_logs
                SET cp1_number = ?, lab_number = ?, weight_ticket = ?,
                    total_sulfide = ?, reactive_sulfide = ?, tested_by = ?,
                    test_date = COALESCE(?, test_date), notes = ?
                WHERE id = ?
            ''', (
                cp1_number, lab_number, weight_ticket,
                tot_num, react_num, tested_by, test_date_input, notes, log_id
            ))
            conn.commit()
            
        # Re-fetch updated logs & stats for profile
        rows = conn.execute('''
            SELECT * FROM sulfide_testing_logs
            WHERE TRIM(UPPER(profile_number)) = ?
            ORDER BY test_date ASC, id ASC
        ''', (profile_clean,)).fetchall()
        logs = [dict(r) for r in rows]
        stats = calculate_sulfide_summary_stats(logs)
        return jsonify({'success': True, 'stats': stats, 'logs': logs})

@approvals_bp.route('/uploads/profiles/<path:filename>')
def serve_profile_upload(filename):
    clean_fn = filename.replace('\\', '/').strip('/')
    if '..' in clean_fn.split('/'):
        return jsonify({'error': 'Invalid filename path'}), 400
    basename = os.path.basename(clean_fn)
    
    # Candidate search paths in priority order (I: Drive FIRST!)
    i_drive_primary = os.environ.get("I_DRIVE_UPLOADS_DIR", r"I:\Buttonwillow\LAB\Operations App\uploads")
    i_drive_backup = r"I:\Buttonwillow\LAB\Operations App\uploads_backup"
    i_drive_base = r"I:\Buttonwillow\LAB\Operations App"
    wvi_base = r"I:\Buttonwillow\WAP\WVI"
    
    from shared_state import UPLOADS_DIR, APP_DIR
    local_dir = UPLOADS_DIR
    fallback_local = os.path.join(APP_DIR, 'uploads', 'profiles')

    candidate_paths = [
        os.path.join(i_drive_primary, clean_fn),
        os.path.join(i_drive_backup, clean_fn),
        os.path.join(local_dir, clean_fn),
        os.path.join(fallback_local, clean_fn),
        os.path.join(i_drive_base, clean_fn),
        
        # Basename fallbacks in upload folders
        os.path.join(i_drive_primary, basename),
        os.path.join(i_drive_backup, basename),
        os.path.join(local_dir, basename),
        os.path.join(fallback_local, basename),
        
        # WVI Folder Fallbacks for profile documents
        os.path.join(wvi_base, basename),
        os.path.join(wvi_base, "2026 WVI", basename),
        os.path.join(wvi_base, "2025 WVI", basename),
        os.path.join(wvi_base, "2024 WVI", basename),
        os.path.join(wvi_base, "2023 WVI", basename),
    ]

    for path in candidate_paths:
        if os.path.exists(path) and os.path.isfile(path):
            # Auto-restore/cache to local folder if missing locally
            try:
                local_dest = os.path.join(local_dir, clean_fn)
                if not os.path.exists(local_dest):
                    os.makedirs(os.path.dirname(local_dest), exist_ok=True)
                    import shutil
                    shutil.copy2(path, local_dest)
            except Exception:
                pass
            return send_file(path)

    return jsonify({'error': f'Attachment file {filename} not found on I: drive or local server.'}), 404

@approvals_bp.route('/release_las_truck', methods=['POST'])
def release_las_truck():
    from shared_state import socketio
    log_id = request.form.get('log_id')
    measured_ph = request.form.get('measured_ph')
    measured_voc = request.form.get('measured_voc')
    measured_sulfides = request.form.get('measured_sulfides', 'Negative')
    measured_cyanide = request.form.get('measured_cyanide', 'Negative')
    measured_free_liquids = request.form.get('measured_free_liquids', 'No')
    measured_flashpoint = request.form.get('measured_flashpoint', '')
    notes = request.form.get('notes', '')

    # Safely convert to float
    try:
        ph_val = float(measured_ph) if measured_ph else None
    except ValueError:
        ph_val = None

    try:
        voc_val = float(measured_voc) if measured_voc else None
    except ValueError:
        voc_val = None

    with closing(get_db_connection()) as conn:
        # Get the truck details to find profile number and date_received
        truck = conn.execute('SELECT profile_number, date_received FROM truck_logs WHERE id = ?', (log_id,)).fetchone()
        if not truck:
            return "Truck log not found", 404
        
        profile_number = truck['profile_number']
        received_date = truck['date_received'] or date.today().isoformat()

        # Find the profile details
        from database import ensure_profile_exists
        ensure_profile_exists(conn, profile_number)
        profile = conn.execute('SELECT win_code FROM profiles WHERE TRIM(UPPER(profile_number)) = TRIM(UPPER(?))', (profile_number,)).fetchone()
        
        is_ccs = False
        if profile_number and 'CCS' in profile_number.upper():
            is_ccs = True
        elif profile and profile['win_code'] and 'CCS' in str(profile['win_code']).upper():
            is_ccs = True

        # CCS check
        if is_ccs:
            if voc_val is not None and voc_val > 500:
                voc_pass_fail = 'FAIL'
            else:
                voc_pass_fail = 'PASS'
        else:
            voc_pass_fail = 'N/A'

        release_note = f"Released by Waste Acceptance. {notes}".strip() if notes else "Released by Waste Acceptance."

        conn.execute('''
            UPDATE truck_logs
            SET measured_ph = ?,
                measured_voc = ?,
                measured_sulfides = ?,
                measured_cyanide = ?,
                measured_free_liquids = ?,
                measured_flashpoint = ?,
                voc_pass_fail = ?,
                lab_results = ?,
                test_status = 'RELEASED'
            WHERE id = ?
        ''', (ph_val, voc_val, measured_sulfides, measured_cyanide, measured_free_liquids, measured_flashpoint, voc_pass_fail, release_note, log_id))
        
        conn.commit()

        # Emit websocket updates to keep queues in sync
        socketio.emit('lab_update', {'date': received_date})
        socketio.emit('truck_update', {'date': received_date})

    return redirect(url_for('stu_bp.stu_hub', view='pipeline'))

# --- WASTE ACCEPTANCE ACTIVE REVIEWS LOG API ---

@approvals_bp.route('/api/waste_acceptance/log', methods=['GET'])
def get_waste_acceptance_log():
    archived = request.args.get('archived', '0')
    archived_val = 1 if archived == '1' else 0
    with closing(get_db_connection()) as conn:
        logs = conn.execute('''
            SELECT w.*, COALESCE(w.generator_requestor, p.generator) AS generator 
            FROM waste_acceptance_log w
            LEFT JOIN profiles p ON TRIM(UPPER(w.profile_number)) = TRIM(UPPER(p.profile_number))
            WHERE COALESCE(w.is_archived, 0) = ?
            ORDER BY w.last_updated DESC
        ''', (archived_val,)).fetchall()
    return jsonify([dict(row) for row in logs])

@approvals_bp.route('/api/waste_acceptance/log/add', methods=['POST'])
def add_waste_acceptance_log():
    data = request.get_json() or {}
    profile_number = data.get('profile_number', '').strip().upper()
    if not profile_number:
        return jsonify({'error': 'Profile number is required'}), 400
        
    with closing(get_db_connection()) as conn:
        # Check if the profile already exists in the log (active or archived)
        existing = conn.execute('''
            SELECT id, is_archived FROM waste_acceptance_log 
            WHERE TRIM(UPPER(profile_number)) = ?
        ''', (profile_number,)).fetchone()
        
        if existing:
            if existing['is_archived'] == 1:
                # Reactivate the archived profile and reset status/notes
                conn.execute('''
                    UPDATE waste_acceptance_log
                    SET is_archived = 0,
                        status = 'Needs Review',
                        assigned_to = '',
                        notes = '',
                        date_added = CURRENT_TIMESTAMP,
                        last_updated = CURRENT_TIMESTAMP
                    WHERE id = ?
                ''', (existing['id'],))
                conn.commit()
                return jsonify({'success': True})
            else:
                return jsonify({'error': f"Profile {profile_number} is already active in the review log."}), 400
        
        try:
            conn.execute('''
                INSERT INTO waste_acceptance_log (profile_number, status, assigned_to, notes, date_added)
                VALUES (?, 'Needs Review', '', '', CURRENT_TIMESTAMP)
            ''', (profile_number,))
            conn.commit()
            return jsonify({'success': True})
        except Exception as e:
            return jsonify({'error': str(e)}), 400

@approvals_bp.route('/api/waste_acceptance/log/update', methods=['POST'])
def update_waste_acceptance_log():
    data = request.get_json() or {}
    log_id = data.get('id')
    status = data.get('status')
    assigned_to = data.get('assigned_to')
    notes = data.get('notes')
    generator_requestor = data.get('generator_requestor')
    profile_number = data.get('profile_number')
    expiration_date = data.get('expiration_date')
    
    if profile_number is not None:
        profile_number = profile_number.strip().upper()
        if not profile_number:
            return jsonify({'success': False, 'error': 'Profile number cannot be empty'}), 400
            
    if not log_id:
        return jsonify({'success': False, 'error': 'Log ID is required'}), 400
        
    with closing(get_db_connection()) as conn:
        try:
            conn.execute('''
                UPDATE waste_acceptance_log 
                SET status = COALESCE(?, status),
                    assigned_to = COALESCE(?, assigned_to),
                    notes = COALESCE(?, notes),
                    generator_requestor = COALESCE(?, generator_requestor),
                    profile_number = COALESCE(?, profile_number),
                    expiration_date = COALESCE(?, expiration_date),
                    last_updated = CURRENT_TIMESTAMP
                WHERE id = ?
            ''', (status, assigned_to, notes, generator_requestor, profile_number, expiration_date, log_id))
            
            row_prof = conn.execute('SELECT profile_number FROM waste_acceptance_log WHERE id = ?', (log_id,)).fetchone()
            prof_key = str(row_prof['profile_number'] if row_prof else profile_number or '').strip().upper()
            if prof_key:
                excel_mtime = None
                try:
                    import shared_state
                    excel_path = shared_state.get_master_excel_path() if hasattr(shared_state, 'get_master_excel_path') else shared_state.MASTER_EXCEL_PATH
                    if os.path.exists(excel_path):
                        excel_mtime = os.path.getmtime(excel_path)
                except Exception:
                    pass
                if not excel_mtime:
                    import time
                    excel_mtime = time.time()

                conn.execute('''
                    UPDATE profiles 
                    SET expiration_date = CASE WHEN ? IS NOT NULL AND TRIM(?) != '' THEN ? ELSE expiration_date END,
                        status = CASE 
                            WHEN ? IN ('Approved (Pending LAS)', 'Approved - Pending LAS', 'Pending LAS') THEN 'S'
                            WHEN ? IN ('Approved', 'Approved (Active)', 'Recertified', 'Complete', 'Released', 'ACTIVE') THEN 'ACTIVE' 
                            WHEN ? = 'Expired' THEN 'EXPIRED'
                            WHEN ? IN ('Needs Review', 'INACTIVE', 'Rejected') THEN 'INACTIVE'
                            ELSE status 
                        END,
                        last_synced_mtime = ?,
                        is_user_modified = 1,
                        last_modified_date = CURRENT_TIMESTAMP
                    WHERE TRIM(UPPER(profile_number)) = ?
                ''', (expiration_date, expiration_date, expiration_date, status, status, status, status, excel_mtime, prof_key))
            
            conn.commit()
            
            # Emit schedule update so schedule UI refreshes LAS badges immediately
            try:
                from shared_state import socketio
                socketio.emit('schedule_update', {'date': 'GLOBAL'})
            except Exception:
                pass
                
            return jsonify({'success': True})
        except Exception as e:
            return jsonify({'success': False, 'error': 'Profile number must be unique in the log.'}), 400

@approvals_bp.route('/api/waste_acceptance/log/delete', methods=['POST'])
def delete_waste_acceptance_log():
    data = request.get_json() or {}
    log_id = data.get('id')
    if not log_id:
        return jsonify({'error': 'Log ID is required'}), 400
        
    with closing(get_db_connection()) as conn:
        conn.execute('DELETE FROM waste_acceptance_log WHERE id = ?', (log_id,))
        conn.commit()
    return jsonify({'success': True})

@approvals_bp.route('/api/waste_acceptance/log/archive', methods=['POST'])
def archive_waste_acceptance_log():
    data = request.get_json() or {}
    log_id = data.get('id')
    is_archived = data.get('is_archived', 1)
    if not log_id:
        return jsonify({'error': 'Log ID is required'}), 400
        
    archived_val = 1 if is_archived else 0
    with closing(get_db_connection()) as conn:
        conn.execute('''
            UPDATE waste_acceptance_log 
            SET is_archived = ?, last_updated = CURRENT_TIMESTAMP 
            WHERE id = ?
        ''', (archived_val, log_id))
        conn.commit()
    return jsonify({'success': True})

LDR_OPTIONS_MAP = {
    1: 'Not subject to LDR',
    2: 'This is subject to LDR.',
    3: 'Alternate Debris Standard',
    4: 'Meets LDR Standards',
    5: 'Alternate Soil Std-meets std. (with listed and characteristic hazardous waste)',
    6: 'Alternate Soil Std-meets std. (with characteristic hazardous waste only)',
    7: 'Alternate Soil Std-meets std. (with listed hazardous waste only)',
    8: 'Alternate Soil Std-does not meet std. (with listed and characteristic hazardous waste)',
    9: 'Alternate Soil Std-does not meet std. (with listed hazardous waste only)',
    10: 'Alternate Soil Std-does not meet std. (with characteristic hazardous waste only)',
    11: 'Labpack Alternate Standard',
    12: 'Subject to a variance or exemption',
    13: 'Partially meets LDR standards',
    14: 'Treatment Technology & Process certification',
    15: 'Contaminated Soil Treatment Tech. And Process Cert.',
    16: 'Concentration-based Certification for combustion residues',
    17: 'Waste treated to remove characteristic, but not UHCs',
    18: 'Waste treated to remove characteristic and UHCs',
    19: 'Treated Debris under 268.45',
    20: 'Generator chooses not to make the determination of whether the waste must be treated.'
}
@approvals_bp.route('/api/profile/<path:profile_number>/wvi')
def export_wvi_excel(profile_number):
    from excel_exports import generate_wvi_excel
    output, filename = generate_wvi_excel(profile_number)
    if not output:
        return "Profile not found in database", 404
    return send_file(
        output,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name=filename
    )


@approvals_bp.route('/api/profile/<path:profile_number>/audit_export')
def export_profile_audit(profile_number):
    from excel_exports import generate_profile_audit_response
    export_format = request.args.get('format', 'html').lower()
    return generate_profile_audit_response(profile_number, export_format)
