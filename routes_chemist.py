from profile_services import parse_ph_range, get_voc_ppm
from flask import Blueprint, render_template, request, redirect, url_for, jsonify, flash
from datetime import date
from contextlib import closing
import re
import os
import pandas as pd
from collections import defaultdict
from database import get_db_connection, sync_profile_from_wvi_file
from shared_state import socketio


chemist_bp = Blueprint('chemist_bp', __name__)

@chemist_bp.route('/chemist')
def chemist_dashboard():
    with closing(get_db_connection()) as conn:
        pending_lab_trucks = conn.execute('''
            SELECT tl.*, 
                   w.ph_min, w.ph_max, w.sulfides, w.cyanide, w.free_liquids, w.flashpoint, w.voc_ppm, w.color AS w_color,
                   w.treatment_information, w.notes_revisions, w.physical_description, w.handling_instruction,
                   w.generator_name, w.waste_name, w.approved_date, w.expiration_date, w.is_synced,
                   p.win_code, p.generator AS p_generator, p.waste_description AS p_waste_description,
                   p.ph_range AS p_ph_range, p.flash_point AS p_flash_point, p.voc_percentage AS p_voc_percentage,
                   p.special_handling AS p_special_handling, p.cyanide AS p_cyanide, p.sulfide AS p_sulfide,
                   p.free_liquids AS p_free_liquids, p.physical_appearance AS p_physical_appearance,
                   p.treatment_recipe AS p_treatment_recipe, p.color AS p_color, p.is_user_modified AS p_is_user_modified
            FROM truck_logs tl
            LEFT JOIN profile_wvi w ON TRIM(UPPER(tl.profile_number)) = TRIM(UPPER(w.profile))
            LEFT JOIN profiles p ON TRIM(UPPER(tl.profile_number)) = TRIM(UPPER(p.profile_number))
            WHERE (tl.test_assigned LIKE '%FINGERPRINT%' OR tl.test_assigned LIKE '%VOC TEST%' OR tl.test_assigned LIKE 'LAS%') 
              AND tl.test_status = 'WEIGHED IN'
        ''').fetchall()
        
        pending_list = []
        for row in pending_lab_trucks:
            truck = dict(row)
            # If this profile has never been attempted to sync, run fast on-demand parser
            if truck.get('profile_number') and not truck.get('is_synced'):
                parsed_data = sync_profile_from_wvi_file(conn, truck['profile_number'])
                if parsed_data:
                    # Update dictionary values in memory for immediate UI display
                    for k, v in parsed_data.items():
                        if k == 'profile':
                            continue
                        truck[k] = v
                    truck['is_synced'] = 1
                else:
                    # Mark in memory so we don't query again during this page load
                    truck['is_synced'] = 1
                    
            # Check if profile was user modified in Hub: if so, Hub values take priority
            is_user_mod = bool(truck.get('p_is_user_modified'))
            if is_user_mod:
                if truck.get('p_generator'):
                    truck['generator_name'] = truck['p_generator']
                if truck.get('p_waste_description'):
                    truck['waste_name'] = truck['p_waste_description']
                if truck.get('p_flash_point'):
                    truck['flashpoint'] = truck['p_flash_point']
                truck['color'] = truck.get('p_color') or truck.get('w_color') or ''
                if truck.get('p_ph_range'):
                    import re
                    ph_str = str(truck['p_ph_range']).strip().upper()
                    if "7 (NEUTRAL)" in ph_str or ph_str == "7" or "7 NEUTRAL" in ph_str:
                        truck['ph_min'] = 4.0
                        truck['ph_max'] = 10.0
                    else:
                        m = re.findall(r'(\d+\.?\d*)', ph_str)
                        if len(m) >= 2:
                            try:
                                truck['ph_min'] = float(m[0])
                                truck['ph_max'] = float(m[1])
                            except:
                                pass
                        elif len(m) == 1:
                            try:
                                truck['ph_min'] = float(m[0])
                                truck['ph_max'] = float(m[0])
                            except:
                                pass
                if truck.get('p_voc_percentage') is not None:
                    try:
                        truck['voc_ppm'] = float(truck['p_voc_percentage'])
                    except:
                        pass
                if truck.get('p_sulfide'):
                    truck['sulfides'] = truck['p_sulfide']
                if truck.get('p_cyanide'):
                    truck['cyanide'] = truck['p_cyanide']
                if truck.get('p_free_liquids'):
                    truck['free_liquids'] = truck['p_free_liquids']
                if truck.get('p_physical_appearance'):
                    truck['physical_description'] = truck['p_physical_appearance']
                if truck.get('p_treatment_recipe'):
                    truck['treatment_information'] = truck['p_treatment_recipe']
                if truck.get('p_special_handling'):
                    truck['handling_instruction'] = truck['p_special_handling']
            else:
                # Fall back to MASTERPROFILE values if WVI-sourced fields are empty.
                if not truck.get('generator_name') and truck.get('p_generator'):
                    truck['generator_name'] = truck['p_generator']
                if not truck.get('waste_name') and truck.get('p_waste_description'):
                    truck['waste_name'] = truck['p_waste_description']
                if not truck.get('flashpoint') and truck.get('p_flash_point'):
                    truck['flashpoint'] = truck['p_flash_point']
                
                # Resolve color: WVI data takes priority over MASTERPROFILE.
                truck['color'] = truck.get('w_color') or truck.get('p_color') or ''
                
                if truck.get('ph_min') is None and truck.get('ph_max') is None and truck.get('p_ph_range'):
                    import re
                    ph_str = str(truck['p_ph_range']).strip().upper()
                    if "7 (NEUTRAL)" in ph_str or ph_str == "7" or "7 NEUTRAL" in ph_str:
                        truck['ph_min'] = 4.0
                        truck['ph_max'] = 10.0
                    else:
                        m = re.findall(r'(\d+\.?\d*)', ph_str)
                        if len(m) >= 2:
                            try:
                                truck['ph_min'] = float(m[0])
                                truck['ph_max'] = float(m[1])
                            except:
                                pass
                        elif len(m) == 1:
                            try:
                                truck['ph_min'] = float(m[0])
                                truck['ph_max'] = float(m[0])
                            except:
                                pass
                if truck.get('voc_ppm') is None and truck.get('p_voc_percentage') is not None:
                    try:
                        val = float(truck['p_voc_percentage'])
                        truck['voc_ppm'] = val
                    except:
                        pass
                if not truck.get('sulfides') and truck.get('p_sulfide'):
                    truck['sulfides'] = truck['p_sulfide']
                if not truck.get('cyanide') and truck.get('p_cyanide'):
                    truck['cyanide'] = truck['p_cyanide']
                if not truck.get('free_liquids') and truck.get('p_free_liquids'):
                    truck['free_liquids'] = truck['p_free_liquids']
                if not truck.get('physical_description') and truck.get('p_physical_appearance'):
                    truck['physical_description'] = truck['p_physical_appearance']
                if not truck.get('treatment_information') and truck.get('p_treatment_recipe'):
                    truck['treatment_information'] = truck['p_treatment_recipe']
                if not truck.get('handling_instruction') and truck.get('p_special_handling'):
                    truck['handling_instruction'] = truck['p_special_handling']
                
            pending_list.append(truck)
            
        pending_drum_loads = conn.execute('''
            SELECT COUNT(DISTINCT job_id) 
            FROM drum_lab_queue 
            WHERE status NOT IN ('FINAL CODED', 'COMPLETED')
              AND job_id IS NOT NULL AND TRIM(job_id) != ''
        ''').fetchone()[0]
        
    return render_template('chemist.html', pending_trucks=pending_list, pending_drum_loads=pending_drum_loads)

@chemist_bp.route('/update_lab', methods=['POST'])
def update_lab():
    log_id = request.form.get('log_id')
    lab_results = request.form.get('lab_results', '')
    
    # Extract new fields
    specific_gravity = request.form.get('specific_gravity')
    measured_ph = request.form.get('measured_ph')
    measured_flashpoint = request.form.get('measured_flashpoint', '')
    measured_sulfides = request.form.get('measured_sulfides', '')
    measured_cyanide = request.form.get('measured_cyanide', '')
    measured_free_liquids = request.form.get('measured_free_liquids', '')
    
    # Extract broken-out VOC fields
    measured_voc = request.form.get('measured_voc')
    voc_pass_fail = request.form.get('voc_pass_fail', 'N/A')
    
    # Handle optional float numbers safely
    try:
        specific_gravity = float(specific_gravity) if specific_gravity else None
    except ValueError:
        specific_gravity = None
        
    try:
        measured_ph = float(measured_ph) if measured_ph else None
    except ValueError:
        measured_ph = None

    try:
        measured_voc = float(measured_voc) if measured_voc else None
    except ValueError:
        measured_voc = None
        
    with closing(get_db_connection()) as conn:
        truck = conn.execute('SELECT date_received FROM truck_logs WHERE id = ?', (log_id,)).fetchone()
        received_date = truck['date_received'] if truck else date.today().isoformat()
        
        conn.execute('''
            UPDATE truck_logs 
            SET lab_results = ?, 
                specific_gravity = ?,
                measured_ph = ?,
                measured_flashpoint = ?,
                measured_sulfides = ?,
                measured_cyanide = ?,
                measured_free_liquids = ?,
                measured_voc = ?,
                voc_pass_fail = ?,
                test_status = 'LAB COMPLETED' 
            WHERE id = ?
        ''', (lab_results, specific_gravity, measured_ph, measured_flashpoint, 
              measured_sulfides, measured_cyanide, measured_free_liquids, 
              measured_voc, voc_pass_fail, log_id))
        conn.commit()
        socketio.emit('lab_update', {'date': received_date})
    return redirect(url_for('chemist_bp.chemist_dashboard'))

@chemist_bp.route('/chemist/drums')
def chemist_drums():
    with closing(get_db_connection()) as conn:
        rows = conn.execute('''
            SELECT job_id,
                   COUNT(*) AS total_samples,
                   SUM(CASE WHEN status = 'PENDING' THEN 1 ELSE 0 END) AS pending_samples,
                   SUM(CASE WHEN status = 'RECEIVED' THEN 1 ELSE 0 END) AS received_samples,
                   SUM(CASE WHEN status IN ('COMPLETED', 'FINAL CODED') THEN 1 ELSE 0 END) AS completed_samples
            FROM drum_lab_queue
            WHERE job_id IS NOT NULL AND TRIM(job_id) != ''
            GROUP BY job_id
            ORDER BY (CASE WHEN SUM(CASE WHEN status NOT IN ('FINAL CODED', 'COMPLETED') THEN 1 ELSE 0 END) > 0 THEN 0 ELSE 1 END), job_id DESC
        ''').fetchall()
        jobs_list = []
        for r in rows:
            j = dict(r)
            tot = j.get('total_samples') or 0
            comp = j.get('completed_samples') or 0
            j['percent_complete'] = int(round((comp / tot) * 100)) if tot > 0 else 0
            jobs_list.append(j)
            
    return render_template('chemist_drums.html', jobs=jobs_list)

@chemist_bp.route('/api/chemist/check_in_drum', methods=['POST'])
def api_chemist_check_in_drum():
    data = request.get_json() or {}
    drum_id = data.get('drum_id', '').strip().upper()
    
    if not drum_id:
        return jsonify({'error': 'Missing Drum ID'}), 400
        
    with closing(get_db_connection()) as conn:
        # Check if the drum exists in the lab queue and is pending check-in
        drum = conn.execute('''
            SELECT * FROM drum_lab_queue 
            WHERE TRIM(UPPER(drum_id)) = ? AND status = 'PENDING'
        ''', (drum_id,)).fetchone()
        
        if not drum:
            return jsonify({'error': f'Drum {drum_id} not found or already checked in.'}), 404
            
        conn.execute('''
            UPDATE drum_lab_queue 
            SET status = 'RECEIVED' 
            WHERE id = ?
        ''', (drum['id'],))
        conn.commit()
        
        # Notify all connected clients that this drum job has been updated.
        socketio.emit('drum_update', {'job_id': drum['job_id']})
        
    return jsonify({'success': True, 'job_id': drum['job_id']})

@chemist_bp.route('/chemist/drums/update', methods=['POST'])
def update_drum_lab():
    job_id = request.form.get('job_id')
    drum_db_ids = request.form.getlist('drum_db_id')
    
    with closing(get_db_connection()) as conn:
        for d_id in drum_db_ids:
            status = request.form.get(f'status_{d_id}')
            notes = request.form.get(f'notes_{d_id}', '')
            flashpoint = request.form.get(f'flashpoint_{d_id}', '')
            cyanide = request.form.get(f'cyanide_{d_id}', '')
            sulfide = request.form.get(f'sulfide_{d_id}', '')
            oxidation = request.form.get(f'oxidation_{d_id}', '')
            
            try: ph_result = float(request.form.get(f'ph_{d_id}', 0))
            except: ph_result = 0.0
                
            try: voc_result = float(request.form.get(f'voc_{d_id}', 0))
            except: voc_result = 0.0
            
            conn.execute('''
                UPDATE drum_lab_queue 
                SET status = ?, ph_result = ?, voc_result = ?, flashpoint = ?, 
                    cyanide = ?, sulfide = ?, oxidation = ?, notes = ?
                WHERE id = ?
            ''', (status, ph_result, voc_result, flashpoint, cyanide, sulfide, oxidation, notes, d_id))
                    
        conn.commit()
        socketio.emit('drum_update', {'job_id': job_id})
    return redirect(url_for('chemist_bp.chemist_drums'))

@chemist_bp.route('/final_code', methods=['POST'])
def final_code():
    lab_id = request.form.get('lab_id')
    manifest = request.form.get('manifest')
    profile = request.form.get('profile')
    ph_val = request.form.get('ph_val')
    voc_val = request.form.get('voc_val')
    
    with closing(get_db_connection()) as conn:
        voc_num = float(voc_val) if voc_val else 0.0
        conn.execute('''
            UPDATE drum_inventory 
            SET process_type = 'TESTED', ph = ?, voc_ppm = ?, voc_weight = weight * ?
            WHERE manifest = ? AND inb_prof = ? AND process_type = 'PENDING SAMPLING'
        ''', (ph_val, voc_val, voc_num, manifest, profile))
        
        conn.execute("UPDATE drum_lab_queue SET status = 'FINAL CODED' WHERE id = ?", (lab_id,))
        conn.commit()
        socketio.emit('drum_update', {'manifest': manifest, 'profile': profile})
        
    return redirect(url_for('approvals_bp.waste_acceptance'))

@chemist_bp.route('/chemist/drums/bulk/<job_id>')
def chemist_drums_bulk(job_id):
    with closing(get_db_connection()) as conn:
        drums_raw = conn.execute('''
            SELECT q.*, 
                   w.ph_min, w.ph_max, w.sulfides as wvi_sulfides, w.cyanide as wvi_cyanide, 
                   w.free_liquids as wvi_free_liquids, w.flashpoint as wvi_flashpoint, 
                   w.voc_ppm as wvi_voc_ppm, w.physical_description as wvi_physical, w.color as wvi_color,
                   p.waste_description, p.win_code, p.ph_range as p_ph_range, p.voc_percentage as p_voc_pct,
                   p.cyanide as p_cyanide, p.sulfide as p_sulfide, p.treatment_recipe as p_treatment_recipe,
                   p.free_liquids as p_free_liquids, p.physical_appearance as p_physical, p.color as p_color,
                   p.generator as p_generator
            FROM drum_lab_queue q
            LEFT JOIN profile_wvi w ON TRIM(UPPER(q.profile)) = TRIM(UPPER(w.profile))
            LEFT JOIN profiles p ON TRIM(UPPER(q.profile)) = TRIM(UPPER(p.profile_number))
            WHERE q.job_id = ?
            ORDER BY q.id ASC
        ''', (job_id,)).fetchall()
        
        all_drums = []
        cp1_drums = []
        voc_fp_drums = []
        standard_drums = []
        profile_counts = defaultdict(int)
        
        for idx, row in enumerate(drums_raw, 1):
            d = dict(row)
            prof_key = str(d.get('profile') or '').strip().upper()
            profile_counts[prof_key] += 1

            # Ensure sample_num fallback
            if not d.get('sample_num') or str(d.get('sample_num')).strip() in ('', 'None', '-'):
                d['sample_num'] = f"#{idx}"
            
            # Ensure waste_code fallback
            if not d.get('waste_code') or str(d.get('waste_code')).strip() in ('', 'None'):
                d['waste_code'] = d.get('win_code') or '-'
                
            # Parse pH range if WVI is missing
            if d.get('ph_min') is None and d.get('ph_max') is None and d.get('p_ph_range'):
                ph_str = str(d['p_ph_range']).strip().upper()
                if "7 (NEUTRAL)" in ph_str or ph_str in ("7", "7 NEUTRAL"):
                    d['ph_min'] = 4.0
                    d['ph_max'] = 10.0
                else:
                    m = re.findall(r'(\d+\.?\d*)', ph_str)
                    if len(m) >= 2:
                        try:
                            d['ph_min'] = float(m[0])
                            d['ph_max'] = float(m[1])
                        except: pass
                    elif len(m) == 1:
                        try:
                            d['ph_min'] = float(m[0])
                            d['ph_max'] = float(m[0])
                        except: pass
                        
            # Parse VOC limit if WVI is missing
            if d.get('wvi_voc_ppm') is None and d.get('p_voc_pct') is not None:
                try: d['wvi_voc_ppm'] = float(d['p_voc_pct'])
                except: pass

            # Determine Liquid vs Solid for Flashpoint rule ("only flashpoint for liquid samples CBPS or if liquid yes")
            wc_upper = f"{d.get('waste_code') or ''} {d.get('win_code') or ''} {d.get('profile') or ''}".upper()
            fl_upper = f"{d.get('wvi_free_liquids') or ''} {d.get('p_free_liquids') or ''}".upper()
            fp_existing = str(d.get('flashpoint') or '').strip().upper()
            if any(c in wc_upper for c in ('CBPS', 'CNOS')) or ('YES' in fl_upper) or ('100%' in fl_upper) or (fp_existing and fp_existing not in ('N/A', 'NONE', '-', 'N/A - SOLID')):
                d['is_liquid'] = True
            else:
                d['is_liquid'] = False

            # Determine VOC Instrument Mode: 'GC' (New Profile) vs 'ANALYZER' (Recert / 1-in-10) vs 'NONE'
            trig = str(d.get('tests_required') or '').upper()
            if 'NEW' in trig or ('CP1' in trig and 'RECERT' not in trig and '1-IN-10' not in trig):
                d['voc_mode'] = 'GC'
                cp1_drums.append(d)
            elif 'RECERT' in trig or 'VOC' in trig:
                d['voc_mode'] = 'ANALYZER'
                if 'RECERT' in trig:
                    cp1_drums.append(d)
                else:
                    voc_fp_drums.append(d)
            else:
                d['voc_mode'] = 'NONE'
                standard_drums.append(d)

            all_drums.append(d)
                
        def sort_key(item):
            s = str(item.get('sample_num') or '').replace('#', '').strip()
            return int(s) if s.isdigit() else 999999
            
        all_drums.sort(key=sort_key)
        cp1_drums.sort(key=sort_key)
        voc_fp_drums.sort(key=sort_key)
        standard_drums.sort(key=sort_key)

        for d in all_drums:
            prof_key = str(d.get('profile') or '').strip().upper()
            d['profile_batch_count'] = profile_counts.get(prof_key, 1)
        
        total_count = len(all_drums)
        completed_count = sum(1 for d in all_drums if d.get('status') in ('COMPLETED', 'FINAL CODED') or (d.get('ph_result') is not None and d.get('ph_result') > 0))
        
    return render_template(
        'chemist_drums_bulk.html', 
        job_id=job_id, 
        drums=all_drums,
        cp1_drums=cp1_drums,
        voc_fp_drums=voc_fp_drums,
        standard_drums=standard_drums,
        total_count=total_count,
        completed_count=completed_count
    )

@chemist_bp.route('/api/chemist/save_single_drum', methods=['POST'])
def api_chemist_save_single_drum():
    data = request.get_json() or {}
    job_id = str(data.get('job_id') or '').strip()
    drum_ids = data.get('drum_db_ids') or ([data.get('drum_db_id')] if data.get('drum_db_id') else [])
    drum_ids = [int(x) for x in drum_ids if x is not None and str(x).strip() != '']
    if not drum_ids:
        return jsonify({'error': 'Missing drum_db_id'}), 400

    ph_raw = data.get('ph_result')
    if ph_raw in (None, '', 'N/A', 'NA'):
        ph_result = None
    else:
        try:
            ph_result = float(ph_raw)
        except (ValueError, TypeError):
            ph_result = None

    voc_raw = data.get('voc_result')
    if voc_raw in (None, '', 'N/A', 'NA'):
        voc_result = None
    else:
        try:
            voc_result = float(voc_raw)
        except (ValueError, TypeError):
            voc_result = None

    flashpoint = str(data.get('flashpoint') or '').strip()
    cyanide = str(data.get('cyanide') or 'No').strip()
    sulfide = str(data.get('sulfide') or 'Negative').strip()
    oxidation = str(data.get('oxidation') or 'No').strip()
    notes = str(data.get('notes') or '').strip()
    cp1_number = str(data.get('cp1_number') or '').strip().upper()
    voc_mode = str(data.get('voc_mode') or '').strip().upper()
    status = str(data.get('status') or 'COMPLETED').strip().upper()

    if cp1_number and f"CP1: {cp1_number}" not in notes.upper():
        notes = f"CP1: {cp1_number} | {notes}".strip(' |')

    with closing(get_db_connection()) as conn:
        for d_id in drum_ids:
            row = conn.execute('SELECT drum_id, profile, manifest, job_id, tests_required FROM drum_lab_queue WHERE id = ?', (d_id,)).fetchone()
            if not row:
                continue
            if not job_id:
                job_id = row['job_id']

            conn.execute('''
                UPDATE drum_lab_queue
                SET status = ?, ph_result = ?, voc_result = ?, flashpoint = ?,
                    cyanide = ?, sulfide = ?, oxidation = ?, notes = ?
                WHERE id = ?
            ''', (status, ph_result, voc_result, flashpoint, cyanide, sulfide, oxidation, notes, d_id))

            # If VOC was recorded on this drum, sync to audit_log & voc_analyzer_logs
            if voc_result is not None and len(drum_ids) == 1:
                conn.execute('''
                    UPDATE audit_log
                    SET voc_result = ?, chemist_name = 'COMPLETED'
                    WHERE drum_id = ?
                ''', (voc_result, row['drum_id']))

                trig = str(row['tests_required'] or '').upper()
                if voc_mode in ('ANALYZER', 'GC') or 'VOC' in trig or 'RECERT' in trig or 'CP1' in trig:
                    prof_clean = str(row['profile'] or '').strip().upper()
                    if prof_clean:
                        note_tag = f"Drum {row['drum_id']} ({job_id}) [{voc_mode or 'VOC'}]"
                        if notes:
                            note_tag += f" - {notes}"
                        conn.execute('''
                            INSERT INTO voc_analyzer_logs (
                                profile_number, cp1_number, voc_analyzer_value, tested_by, notes
                            ) VALUES (?, ?, ?, ?, ?)
                        ''', (prof_clean, cp1_number, voc_result, 'Bench Hood', note_tag))

        conn.commit()

        stats = conn.execute('''
            SELECT COUNT(*) as total,
                   SUM(CASE WHEN status IN ('COMPLETED', 'FINAL CODED') THEN 1 ELSE 0 END) as completed
            FROM drum_lab_queue
            WHERE job_id = ?
        ''', (job_id,)).fetchone()
        total_count = stats['total'] if stats else 0
        completed_count = stats['completed'] if stats and stats['completed'] else 0

        socketio.emit('drum_update', {'job_id': job_id, 'drum_ids': drum_ids})

    return jsonify({
        'success': True,
        'job_id': job_id,
        'saved_ids': drum_ids,
        'completed_count': completed_count,
        'total_count': total_count
    })

@chemist_bp.route('/chemist/drums/bulk/submit', methods=['POST'])
def chemist_drums_bulk_submit():
    job_id = request.form.get('job_id')
    drum_db_ids = request.form.getlist('drum_db_id')
    
    saved_count = 0
    with closing(get_db_connection()) as conn:
        for d_id in drum_db_ids:
            status = request.form.get(f'status_{d_id}')
            notes = request.form.get(f'notes_{d_id}', '').strip()
            flashpoint = request.form.get(f'flashpoint_{d_id}', '').strip()
            cyanide = request.form.get(f'cyanide_{d_id}', '').strip()
            sulfide = request.form.get(f'sulfide_{d_id}', '').strip()
            oxidation = request.form.get(f'oxidation_{d_id}', '').strip()
            
            ph_raw = request.form.get(f'ph_{d_id}')
            if ph_raw in (None, '', 'N/A', 'NA'):
                ph_result = None
            else:
                try: ph_result = float(ph_raw)
                except: ph_result = None
                
            voc_raw = request.form.get(f'voc_{d_id}')
            if voc_raw in (None, '', 'N/A', 'NA'):
                voc_result = None
            else:
                try: voc_result = float(voc_raw)
                except: voc_result = None
            
            # Auto-promote to COMPLETED if lab results are entered and status wasn't explicitly forced to PENDING
            if not status or status == 'RECEIVED':
                if ph_result is not None or flashpoint != '' or voc_result is not None or notes != '':
                    status = 'COMPLETED'
                else:
                    status = 'PENDING'
            
            conn.execute('''
                UPDATE drum_lab_queue 
                SET status = ?, ph_result = ?, voc_result = ?, flashpoint = ?, 
                    cyanide = ?, sulfide = ?, oxidation = ?, notes = ?
                WHERE id = ?
            ''', (status, ph_result, voc_result, flashpoint, cyanide, sulfide, oxidation, notes, d_id))
            saved_count += 1
                    
        conn.commit()
        socketio.emit('drum_update', {'job_id': job_id})
        
    flash(f"✅ Load {job_id}: Lab results saved successfully for {saved_count} drum samples.", "success")
    return redirect(url_for('chemist_bp.chemist_drums'))


# --- YELLOW ENTRY LOG ---

@chemist_bp.route('/yellow_entry')
@chemist_bp.route('/chemist/yellow_entry')
def yellow_entry():
    selected_date = request.args.get('date', date.today().isoformat()).strip()
    sort_mode = request.args.get('sort', 'entry').strip()
    
    with closing(get_db_connection()) as conn:
        logs_raw = conn.execute('''
            SELECT * FROM truck_logs 
            WHERE date_received = ?
            ORDER BY id DESC
        ''', (selected_date,)).fetchall()
        
        logs = [dict(r) for r in logs_raw]
        
        # Batch lookup profile details & testing approvals for distinct profile numbers
        profile_nums = list({str(log.get('profile_number') or '').strip().upper() for log in logs if log.get('profile_number')})
        profile_map = {}
        wa_map = {}
        if profile_nums:
            placeholders = ','.join(['?'] * len(profile_nums))
            p_rows = conn.execute(f'''
                SELECT profile_number, generator, win_code, waste_description, shipping_container_type, status, expiration_date, special_handling, voc_percentage
                FROM profiles
                WHERE TRIM(UPPER(profile_number)) IN ({placeholders})
            ''', profile_nums).fetchall()
            for pr in p_rows:
                p_dict = dict(pr)
                key = str(p_dict.get('profile_number') or '').strip().upper()
                profile_map[key] = p_dict

            wa_rows = conn.execute(f'''
                SELECT profile_number, status 
                FROM waste_acceptance_log
                WHERE TRIM(UPPER(profile_number)) IN ({placeholders}) AND COALESCE(is_archived, 0) = 0
            ''', profile_nums).fetchall()
            for wa in wa_rows:
                key = str(wa['profile_number']).strip().upper()
                wa_map[key] = wa['status']

        from schedule_utils import calculate_las_tags, evaluate_untested_las

        for log in logs:
            p_key = str(log.get('profile_number') or '').strip().upper()
            p_info = profile_map.get(p_key, {})
            log['generator'] = p_info.get('generator')
            log['win_code'] = p_info.get('win_code')
            log['waste_description'] = p_info.get('waste_description')
            log['shipping_container_type'] = p_info.get('shipping_container_type')

            eval_load = {
                'profile_number': p_key,
                'routing_code': p_info.get('win_code', log.get('win_code', '')),
                'special_notes': log.get('notes', ''),
                'special_handling': p_info.get('special_handling', ''),
                'profile_status': p_info.get('status', ''),
                'expiration_date': p_info.get('expiration_date', ''),
                'voc_level': str(log.get('voc_percentage', '')),
                'profile_voc_percentage': p_info.get('voc_percentage')
            }
            las_tags = calculate_las_tags(eval_load)
            log['las_tags'] = las_tags

            wa_info = wa_map.get(p_key)
            is_void = str(log.get('test_status', '')).upper() in ['VOID', 'VOIDED']
            is_untested = evaluate_untested_las(las_tags, p_info, wa_info, measured_voc=log.get('measured_voc'))
            log['is_untested_las'] = is_untested and (not is_void)

        if sort_mode in ('ticket', 'ticket_asc'):
            def ticket_sort_key(log):
                tid = str(log.get('truck_id') or log.get('load_number') or '0').strip()
                digits = re.findall(r'\d+', tid)
                num = int(digits[0]) if digits else 0
                return (num, tid)
            logs.sort(key=ticket_sort_key)
        elif sort_mode == 'ticket_desc':
            def ticket_sort_key_desc(log):
                tid = str(log.get('truck_id') or log.get('load_number') or '0').strip()
                digits = re.findall(r'\d+', tid)
                num = int(digits[0]) if digits else 0
                return (num, tid)
            logs.sort(key=ticket_sort_key_desc, reverse=True)
        elif sort_mode == 'manifest':
            logs.sort(key=lambda log: str(log.get('manifest_number') or '').upper())

        # Determine facility-wide active 3-digit ticket prefix from the most recent completed truck log
        default_ticket_prefix = '543'
        recent_truck = conn.execute('''
            SELECT truck_id FROM truck_logs 
            WHERE truck_id IS NOT NULL AND truck_id != ''
              AND UPPER(COALESCE(test_status, '')) NOT IN ('REJECTED', 'VOID', 'VOIDED')
            ORDER BY id DESC LIMIT 1
        ''').fetchone()
        if recent_truck and recent_truck['truck_id']:
            t_str = str(recent_truck['truck_id']).strip()
            digits = re.findall(r'^\d{3}', t_str)
            if digits:
                default_ticket_prefix = digits[0]

        # Determine last used grid location to pre-populate entry form
        default_grid = ''
        for log in logs:
            g = str(log.get('grid_location') or '').strip()
            status = str(log.get('test_status') or '').strip().upper()
            if g and g not in ('-', 'NONE', 'N/A') and status not in ('VOID', 'VOIDED', 'REJECTED'):
                default_grid = g
                break

        if not default_grid:
            recent_grid = conn.execute('''
                SELECT grid_location FROM truck_logs
                WHERE grid_location IS NOT NULL AND TRIM(grid_location) != ''
                  AND UPPER(TRIM(grid_location)) NOT IN ('-', 'NONE', 'N/A')
                  AND UPPER(COALESCE(test_status, '')) NOT IN ('REJECTED', 'VOID', 'VOIDED')
                ORDER BY id DESC LIMIT 1
            ''').fetchone()
            if recent_grid and recent_grid['grid_location']:
                default_grid = str(recent_grid['grid_location']).strip()
        
    error_msg = request.args.get('error', '').strip()
    return render_template('yellow_entry.html', 
                           logs=logs, 
                           selected_date=selected_date,
                           sort_mode=sort_mode,
                           error_msg=error_msg,
                           today_str=date.today().isoformat(),
                           default_ticket_prefix=default_ticket_prefix,
                           default_grid=default_grid)


@chemist_bp.route('/api/check_ticket_duplicate')
def check_ticket_duplicate():
    ticket = request.args.get('ticket', '').strip().upper()
    req_date = request.args.get('date', '').strip() or date.today().isoformat()
    if not ticket:
        return jsonify({'exists': False})
    
    with closing(get_db_connection()) as conn:
        row = conn.execute('''
            SELECT truck_id, manifest_number, test_status 
            FROM truck_logs 
            WHERE TRIM(UPPER(truck_id)) = ? 
              AND date_received = ? 
              AND UPPER(COALESCE(test_status, '')) NOT IN ('REJECTED', 'VOID', 'VOIDED')
            LIMIT 1
        ''', (ticket, req_date)).fetchone()
        
        if row:
            return jsonify({
                'exists': True, 
                'truck_id': row['truck_id'], 
                'manifest_number': row['manifest_number'] or 'N/A'
            })
        return jsonify({'exists': False})


@chemist_bp.route('/submit_yellow_entry', methods=['POST'])
def submit_yellow_entry():
    from routes_receiving import submit_truck
    
    ticket_number = request.form.get('ticket_number', '').strip()
    weight_val = request.form.get('weight', '').strip()
    weight_unit = request.form.get('weight_unit', 'LBS').strip().upper()
    date_received = request.form.get('date_received', '').strip() or date.today().isoformat()
    sort_mode = request.form.get('sort_mode', 'entry').strip()
    
    try:
        weight_num = float(weight_val)
    except ValueError:
        weight_num = 0.0
        
    gross_lbs = weight_num * 2000.0 if weight_unit == 'TONS' else weight_num

    # Mutate request.form to include receiving log retroactive fields
    form_data = request.form.copy()
    form_data['truck_id'] = ticket_number
    form_data['load_number'] = ticket_number
    form_data['gross_weight'] = str(gross_lbs)
    form_data['exit_weight'] = '0'
    form_data['is_retroactive'] = 'true'
    form_data['container_type'] = request.form.get('container_type', 'End Dump')
    request.form = form_data
    
    res = submit_truck()
    if isinstance(res, tuple) and res[1] == 400:
        err_msg = res[0]
        return redirect(url_for('chemist_bp.yellow_entry', date=date_received, sort=sort_mode, error=err_msg))

    # Instant alert check for new Yellow Entry
    try:
        prof_num = str(request.form.get('profile_number', '')).strip().upper()
        if prof_num and ticket_number:
            from schedule_utils import calculate_las_tags, evaluate_untested_las
            with closing(get_db_connection()) as conn:
                p_info = conn.execute('SELECT * FROM profiles WHERE TRIM(UPPER(profile_number)) = ?', (prof_num,)).fetchone()
                wa_info = conn.execute('SELECT * FROM waste_acceptance_log WHERE TRIM(UPPER(profile_number)) = ? AND COALESCE(is_archived, 0) = 0', (prof_num,)).fetchone()

                p_dict = dict(p_info) if p_info else {}
                wa_dict = dict(wa_info) if wa_info else {}
                eval_load = {
                    'profile_number': prof_num,
                    'routing_code': request.form.get('routing_code', p_dict.get('win_code', '')),
                    'special_notes': request.form.get('notes', ''),
                    'special_handling': p_dict.get('special_handling', ''),
                    'profile_status': p_dict.get('status', ''),
                    'expiration_date': p_dict.get('expiration_date', ''),
                    'voc_level': str(request.form.get('voc_percentage', '')),
                    'profile_voc_percentage': p_dict.get('voc_percentage')
                }
                las_tags = calculate_las_tags(eval_load)
                is_untested = evaluate_untested_las(las_tags, p_dict, wa_dict, measured_voc=request.form.get('measured_voc'))

                if is_untested:
                    from email_utils import send_email_alert
                    subj = f"[LAS ALERT] UNTESTED LAS TRUCK RECEIVED - Profile {prof_num} (Ticket #{ticket_number})"
                    body = f"""UNTESTED LAS TRUCK RECEIVED AT SCALE

Ticket #: {ticket_number}
Manifest #: {request.form.get('manifest_number', 'N/A')}
Profile #: {prof_num}
Generator: {request.form.get('generator', p_dict.get('generator', 'N/A'))}
WIN Code: {request.form.get('routing_code', p_dict.get('win_code', 'N/A'))}
Date Received: {date_received}
LAS Tags: {', '.join(las_tags)}

Note: This truck requires Load Acceptance Sampling / profile recertification / approval verification before processing.
"""
                    import threading
                    threading.Thread(
                        target=send_email_alert,
                        args=(subj, body),
                        kwargs={'recipients': ['pereira.taylor@cleanharbors.com', 'pruett.jacob@cleanharbors.com']},
                        daemon=True
                    ).start()
    except Exception as alert_err:
        print(f"Error checking instant LAS alert: {alert_err}")
        
    return redirect(url_for('chemist_bp.yellow_entry', date=date_received, sort=sort_mode))


@chemist_bp.route('/edit_yellow_entry/<int:log_id>', methods=['POST'])
def edit_yellow_entry(log_id):
    ticket_number = request.form.get('ticket_number', '').strip()
    manifest_number = request.form.get('manifest_number', '').strip()
    profile_number = request.form.get('profile_number', '').strip().upper()
    weight_val = request.form.get('weight', '').strip()
    weight_unit = request.form.get('weight_unit', 'LBS').strip().upper()
    voc_val = request.form.get('voc_percentage', '').strip()
    date_received = request.form.get('date_received', '').strip() or date.today().isoformat()
    container_type = request.form.get('container_type', 'End Dump').strip()
    cell_location = request.form.get('cell_location', '').strip().upper()
    grid_location = request.form.get('grid_location', '').strip().upper()
    specific_gravity_val = request.form.get('specific_gravity', '').strip()
    sort_mode = request.form.get('sort_mode', 'entry').strip()
    
    load_number = ticket_number
    
    try:
        weight_num = float(weight_val)
    except ValueError:
        weight_num = 0.0
        
    gross_lbs = weight_num * 2000.0 if weight_unit == 'TONS' else weight_num
    net_tons = gross_lbs / 2000.0
        
    voc_num = 0.0
    if voc_val != '':
        try:
            voc_num = float(voc_val)
        except ValueError:
            voc_num = 0.0
            
    sg_num = None
    if specific_gravity_val:
        try:
            sg_num = float(specific_gravity_val)
        except ValueError:
            sg_num = None
            
    with closing(get_db_connection()) as conn:
        conn.execute('''
            UPDATE truck_logs 
            SET truck_id = ?, manifest_number = ?, profile_number = ?, load_number = ?,
                gross_weight = ?, exit_weight = 0, net_weight = ?, date_received = ?, measured_voc = ?,
                container_type = ?, cell_location = ?, grid_location = ?, specific_gravity = ?
            WHERE id = ?
        ''', (ticket_number, manifest_number, profile_number, load_number,
              gross_lbs, net_tons, date_received, voc_num,
              container_type, cell_location, grid_location, sg_num, log_id))
        conn.commit()
        
    socketio.emit('truck_update', {'date': date_received})
    return redirect(url_for('chemist_bp.yellow_entry', date=date_received, sort=sort_mode))


@chemist_bp.route('/void_yellow_entry/<int:log_id>', methods=['POST'])
def void_yellow_entry(log_id):
    date_received = request.form.get('date_received', date.today().isoformat())
    sort_mode = request.form.get('sort_mode', 'entry').strip()
    with closing(get_db_connection()) as conn:
        current_status = conn.execute('SELECT test_status FROM truck_logs WHERE id = ?', (log_id,)).fetchone()
        if current_status and current_status['test_status'] == 'VOID':
            conn.execute("UPDATE truck_logs SET test_status = 'COMPLETED' WHERE id = ?", (log_id,))
        else:
            conn.execute("UPDATE truck_logs SET test_status = 'VOID' WHERE id = ?", (log_id,))
        conn.commit()
    socketio.emit('truck_update', {'date': date_received})
    return redirect(url_for('chemist_bp.yellow_entry', date=date_received, sort=sort_mode))


@chemist_bp.route('/delete_yellow_entry/<int:log_id>', methods=['POST'])
def delete_yellow_entry(log_id):
    date_received = request.form.get('date_received', date.today().isoformat())
    sort_mode = request.form.get('sort_mode', 'entry').strip()
    with closing(get_db_connection()) as conn:
        conn.execute('DELETE FROM truck_logs WHERE id = ?', (log_id,))
        conn.commit()
    socketio.emit('truck_update', {'date': date_received})
    return redirect(url_for('chemist_bp.yellow_entry', date=date_received, sort=sort_mode))

