from profile_services import parse_ph_range, get_voc_ppm
from flask import Blueprint, render_template, request, redirect, url_for, jsonify, flash, send_file
from datetime import date, datetime, timedelta
from contextlib import closing
import re
import os
import json
import pandas as pd
from collections import defaultdict
from database import get_db_connection, sync_profile_from_wvi_file
from shared_state import socketio
from drum_tagging_rules import evaluate_drum_coding, RECIPE_OVERRIDE_OPTIONS

chemist_bp = Blueprint('chemist_bp', __name__)

def _fetch_chemist_queue_data(conn):
    """Fetch deduplicated pending bulk truck lab loads and drum packet count."""
    pending_lab_trucks = conn.execute('''
        SELECT tl.*,
               w.ph_min, w.ph_max, w.sulfides, w.cyanide, w.free_liquids, w.flashpoint, w.voc_ppm, w.color AS w_color,
               w.treatment_information, w.notes_revisions, w.physical_description, w.handling_instruction,
               w.generator_name, w.waste_name, w.approved_date, w.expiration_date, w.is_synced,
               w.filename AS w_filename,
               p.win_code, p.generator AS p_generator, p.waste_description AS p_waste_description,
               p.ph_range AS p_ph_range, p.flash_point AS p_flash_point, p.voc_percentage AS p_voc_percentage,
               p.special_handling AS p_special_handling, p.cyanide AS p_cyanide, p.sulfide AS p_sulfide,
               p.free_liquids AS p_free_liquids, p.physical_appearance AS p_physical_appearance,
               p.treatment_recipe AS p_treatment_recipe, p.color AS p_color, p.is_user_modified AS p_is_user_modified,
               p.notes_revisions AS p_notes_revisions
        FROM truck_logs tl
        LEFT JOIN profile_wvi w ON w.rowid = (
            SELECT w2.rowid FROM profile_wvi w2
            WHERE TRIM(UPPER(w2.profile)) = TRIM(UPPER(tl.profile_number))
            ORDER BY w2.rowid DESC LIMIT 1
        )
        LEFT JOIN profiles p ON p.rowid = (
            SELECT p2.rowid FROM profiles p2
            WHERE TRIM(UPPER(p2.profile_number)) = TRIM(UPPER(tl.profile_number))
            ORDER BY COALESCE(p2.is_user_modified, 0) DESC, p2.rowid DESC LIMIT 1
        )
        WHERE (tl.test_assigned LIKE '%FINGERPRINT%' OR tl.test_assigned LIKE '%VOC TEST%' OR tl.test_assigned LIKE 'LAS%')
          AND tl.test_status = 'WEIGHED IN'
        ORDER BY tl.id DESC
    ''').fetchall()

    pending_list = []
    for row in pending_lab_trucks:
        truck = dict(row)

        if truck.get('profile_number') and not truck.get('is_synced'):
            parsed_data = sync_profile_from_wvi_file(conn, truck['profile_number'])
            if parsed_data:
                for k, v in parsed_data.items():
                    if k == 'profile':
                        continue
                    truck[k] = v
                truck['is_synced'] = 1
            else:
                truck['is_synced'] = 1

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
                min_ph, max_ph = parse_ph_range(str(truck['p_ph_range']).strip().upper())
                if min_ph is not None:
                    truck['ph_min'] = min_ph
                    truck['ph_max'] = max_ph
            if truck.get('p_voc_percentage') is not None:
                truck['voc_ppm'] = get_voc_ppm(truck['p_voc_percentage'])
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
            if truck.get('p_notes_revisions') is not None:
                truck['notes_revisions'] = truck['p_notes_revisions']
        else:
            if not truck.get('generator_name') and truck.get('p_generator'):
                truck['generator_name'] = truck['p_generator']
            if not truck.get('waste_name') and truck.get('p_waste_description'):
                truck['waste_name'] = truck['p_waste_description']
            if not truck.get('flashpoint') and truck.get('p_flash_point'):
                truck['flashpoint'] = truck['p_flash_point']
            truck['color'] = truck.get('w_color') or truck.get('p_color') or ''
            if truck.get('ph_min') is None and truck.get('ph_max') is None and truck.get('p_ph_range'):
                min_ph, max_ph = parse_ph_range(str(truck['p_ph_range']).strip().upper())
                if min_ph is not None:
                    truck['ph_min'] = min_ph
                    truck['ph_max'] = max_ph
            if truck.get('voc_ppm') is None and truck.get('p_voc_percentage') is not None:
                truck['voc_ppm'] = get_voc_ppm(truck['p_voc_percentage'])
            if not truck.get('sulfides'):
                truck['sulfides'] = 'Not Specified' if truck.get('w_filename') else truck.get('p_sulfide')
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
            if not truck.get('notes_revisions') and truck.get('p_notes_revisions'):
                truck['notes_revisions'] = truck['p_notes_revisions']

        pending_list.append(truck)

    pending_drum_loads = conn.execute('''
        SELECT COUNT(DISTINCT job_id)
        FROM drum_lab_queue
        WHERE status NOT IN ('FINAL CODED', 'COMPLETED')
          AND job_id IS NOT NULL AND TRIM(job_id) != ''
    ''').fetchone()[0]

    return pending_list, int(pending_drum_loads or 0)


@chemist_bp.route('/chemist')
def chemist_dashboard():
    with closing(get_db_connection()) as conn:
        pending_list, pending_drum_loads = _fetch_chemist_queue_data(conn)
    return render_template('chemist.html', pending_trucks=pending_list, pending_drum_loads=pending_drum_loads)


@chemist_bp.route('/api/chemist/queue')
def api_chemist_queue():
    with closing(get_db_connection()) as conn:
        pending_list, pending_drum_loads = _fetch_chemist_queue_data(conn)
    las_cnt = sum(1 for t in pending_list if 'LAS' in str(t.get('test_assigned') or '').upper())
    voc_cnt = sum(1 for t in pending_list if 'VOC TEST' in str(t.get('test_assigned') or '').upper())
    return jsonify({
        'pending_trucks': pending_list,
        'pending_drum_loads': pending_drum_loads,
        'kpi': {
            'pending_total': len(pending_list),
            'las': las_cnt,
            'voc': voc_cnt,
            'drum_packets': pending_drum_loads,
        }
    })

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

    wants_json = (
        request.headers.get('X-Requested-With') == 'XMLHttpRequest'
        or 'application/json' in (request.headers.get('Accept') or '')
    )
    if wants_json:
        return jsonify({'success': True, 'log_id': log_id, 'date': received_date})

    return redirect(url_for('chemist_bp.chemist_dashboard'))

@chemist_bp.route('/chemist/drums')
def chemist_drums():
    """Consolidated into the unified Drum Processing / Sampling Pipeline view (/stu/hub?view=pipeline)."""
    show_archived = request.args.get('show_archived', '0') == '1'
    if show_archived:
        return redirect(url_for('stu_bp.stu_hub', view='pipeline', show_archived='1'))
    return redirect(url_for('stu_bp.stu_hub', view='pipeline'))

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

            WHERE TRIM(UPPER(drum_id)) = ? AND status IN ('PENDING', 'PENDING SAMPLING')

        ''', (drum_id,)).fetchone()

        if not drum:

            return jsonify({'error': f'Drum {drum_id} not found or already checked in.'}), 404

        conn.execute('''

            UPDATE drum_lab_queue 

            SET status = 'RECEIVED' 

            WHERE id = ?

        ''', (drum['id'],))

        conn.execute('''
            UPDATE drum_inventory
            SET status = 'SAMPLED'
            WHERE TRIM(UPPER(track_no)) = ?
              AND UPPER(TRIM(COALESCE(status, ''))) IN ('', 'PLANT RECEIVED', 'RESAMPLE')
        ''', (drum_id,))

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

            try: ph_raw_f = request.form.get(f'ph_{d_id}', '').strip(); ph_result = float(ph_raw_f) if ph_raw_f != '' else None

            except (ValueError, TypeError): ph_result = None

            try: voc_raw_f = request.form.get(f'voc_{d_id}', '').strip(); voc_result = float(voc_raw_f) if voc_raw_f != '' else None

            except (ValueError, TypeError): voc_result = None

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

                   w.state_waste_codes, w.federal_waste_codes, w.treatment_information,

                   w.notes_revisions, w.handling_instruction,

                   p.waste_description, p.waste_description as p_waste_description, p.win_code, p.ph_range as p_ph_range, p.voc_percentage as p_voc_pct,

                   p.cyanide as p_cyanide, p.sulfide as p_sulfide, p.treatment_recipe as p_treatment_recipe,

                   p.treatment_recipe, p.special_handling,

                   p.free_liquids as p_free_liquids, p.physical_appearance as p_physical, p.color as p_color,

                   p.generator as p_generator, p.lab_number as p_lab_number

            FROM drum_lab_queue q

            LEFT JOIN profile_wvi w ON w.rowid = (
                SELECT w2.rowid FROM profile_wvi w2
                WHERE TRIM(UPPER(w2.profile)) = TRIM(UPPER(q.profile))
                ORDER BY w2.rowid DESC LIMIT 1
            )

            LEFT JOIN profiles p ON p.rowid = (
                SELECT p2.rowid FROM profiles p2
                WHERE TRIM(UPPER(p2.profile_number)) = TRIM(UPPER(q.profile))
                ORDER BY COALESCE(p2.is_user_modified, 0) DESC, p2.rowid DESC LIMIT 1
            )

            WHERE q.job_id = ?

            ORDER BY q.id ASC

        ''', (job_id,)).fetchall()

        # Pre-fetch existing cp1_lab_stamps and drum_inventory weights for drums in this job
        stamp_by_drum = {}
        stamp_by_profile = {}
        try:
            stamp_rows = conn.execute('''
                SELECT * FROM cp1_lab_stamps
                WHERE job_id = ? OR TRIM(UPPER(profile_number)) IN (
                    SELECT DISTINCT TRIM(UPPER(profile)) FROM drum_lab_queue WHERE job_id = ?
                )
                ORDER BY id DESC
            ''', (job_id, job_id)).fetchall()
            for sr in stamp_rows:
                sdict = dict(sr)
                did_key = str(sdict.get('drum_id') or '').strip().upper()
                pkey = str(sdict.get('profile_number') or '').strip().upper()
                if did_key and did_key not in stamp_by_drum:
                    stamp_by_drum[did_key] = sdict
                if pkey and pkey not in stamp_by_profile:
                    stamp_by_profile[pkey] = sdict
        except Exception:
            pass

        inv_weight_by_drum = {}
        try:
            inv_rows = conn.execute('''
                SELECT track_no, weight FROM drum_inventory
                WHERE TRIM(UPPER(track_no)) IN (
                    SELECT DISTINCT TRIM(UPPER(drum_id)) FROM drum_lab_queue WHERE job_id = ?
                )
            ''', (job_id,)).fetchall()
            for ir in inv_rows:
                inv_weight_by_drum[str(ir['track_no'] or '').strip().upper()] = ir['weight']
        except Exception:
            pass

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

                from profile_services import parse_ph_range

                p_min, p_max = parse_ph_range(d['p_ph_range'])

                if p_min is not None and p_max is not None:

                    d['ph_min'] = p_min

                    d['ph_max'] = p_max

            # Parse VOC limit if WVI is missing

            if d.get('wvi_voc_ppm') is None and d.get('p_voc_pct') is not None:

                try: d['wvi_voc_ppm'] = float(d['p_voc_pct'])

                except: pass

            # Determine Liquid vs Solid for Flashpoint rule ("only flashpoint for liquid samples CBPS or if liquid yes")

            wc_upper = f"{d.get('waste_code') or ''} {d.get('win_code') or ''} {d.get('profile') or ''}".upper()

            fl_upper = f"{d.get('wvi_free_liquids') or ''} {d.get('p_free_liquids') or ''}".upper()

            fp_existing = str(d.get('flashpoint') or '').strip().upper()

            notes_upper = str(d.get('notes') or '').upper()
            tests_upper = str(d.get('tests_required') or '').upper()
            desc_upper = str(d.get('waste_description') or '').upper()
            d['is_monolith'] = bool(
                'MONOLITH' in notes_upper or 'MONOLITH' in tests_upper or
                'MONO' in tests_upper or 'NO SAMPLE' in notes_upper or
                'VISUAL' in fp_existing or 'MONOLITH' in desc_upper
            )

            if d['is_monolith']:
                d['is_liquid'] = False
            elif any(c in wc_upper for c in ('CBPS', 'CNOS')) or ('YES' in fl_upper) or ('100%' in fl_upper) or (fp_existing and fp_existing not in ('N/A', 'NONE', '-', 'N/A - SOLID')):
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

            # Attach CP-1 Lab Stamp data (existing or smart defaults)
            did_upper = str(d.get('drum_id') or '').strip().upper()
            existing_stamp = stamp_by_drum.get(did_upper) or stamp_by_profile.get(prof_key)
            cp1_from_notes = ''
            m_cp1 = re.search(r'CP1:\s*([^\s|]+)', str(d.get('notes') or ''), re.IGNORECASE)
            if m_cp1:
                cp1_from_notes = m_cp1.group(1).strip()
            default_lab_no = (existing_stamp.get('lab_no') if existing_stamp else '') or cp1_from_notes or str(d.get('p_lab_number') or '').strip()
            default_wt = (existing_stamp.get('weight_lbs') if existing_stamp else None) or inv_weight_by_drum.get(did_upper) or ''
            default_ph = (existing_stamp.get('ph_value') if existing_stamp else None)
            if not default_ph and d.get('ph_result') is not None and float(d.get('ph_result') or 0) > 0:
                default_ph = f"{float(d['ph_result']):.2f}"
            elif not default_ph and d.get('is_monolith'):
                default_ph = 'VISUAL'
            default_voc = (existing_stamp.get('voc_ppm') if existing_stamp else None)
            if default_voc is None or default_voc in ('<50', '0'):
                if d.get('status') == 'COMPLETED' and d.get('voc_result') is not None and str(d.get('voc_result')).strip() != '':
                    default_voc = str(int(float(d['voc_result'])))
                else:
                    default_voc = ''

            reviewed_by_val = (existing_stamp.get('reviewed_by') if existing_stamp else None) or ''
            if reviewed_by_val in ('Taylor Pereira', 'TP'):
                reviewed_by_val = ''

            voc_by_val = (existing_stamp.get('voc_by') if existing_stamp else None) or ''
            if voc_by_val in ('Taylor Pereira', 'TP'):
                voc_by_val = ''

            d['cp1_stamp'] = {
                'id': existing_stamp.get('id') if existing_stamp else None,
                'lab_no': default_lab_no,
                'drum_id': (existing_stamp.get('drum_id') if existing_stamp and existing_stamp.get('drum_id') else d.get('drum_id')) or '',
                'profile_number': prof_key,
                'texture': (existing_stamp.get('texture') if existing_stamp else None) or d.get('wvi_physical') or d.get('p_physical') or 'Coarse',
                'color': (existing_stamp.get('color') if existing_stamp else None) or d.get('wvi_color') or d.get('p_color') or 'Gray',
                'ph_value': default_ph or '',
                'ph_dilution': (existing_stamp.get('ph_dilution') if existing_stamp else None) or '1:10',
                'ph_temp_c': (existing_stamp.get('ph_temp_c') if existing_stamp else None) or '20.0',
                'spec_gravity': (existing_stamp.get('spec_gravity') if existing_stamp else None) or '',
                'total_sulfides_ppm': (existing_stamp.get('total_sulfides_ppm') if existing_stamp else None) or '-',
                'reactive_sulfides_ppm': (existing_stamp.get('reactive_sulfides_ppm') if existing_stamp else None) or '-',
                'voc_ppm': default_voc,
                'voc_by': voc_by_val,
                'reviewed_by': reviewed_by_val,
                'reviewed_date': (existing_stamp.get('reviewed_date') if existing_stamp else None) or date.today().strftime('%m-%d-%y'),
                'weight_lbs': str(default_wt) if default_wt is not None else '',
                'final_code': (existing_stamp.get('final_code') if existing_stamp else None) or d.get('waste_code') or d.get('win_code') or '',
                'screening_comments': (existing_stamp.get('screening_comments') if existing_stamp else None) or ('(V)' if d.get('is_monolith') else '')
            }

            # Evaluate Drum Tagging & Auto-Coding for live bench preview
            prof_obj = {
                'profile_number': prof_key,
                'win_code': d.get('win_code'),
                'generator': d.get('p_generator'),
                'waste_description': d.get('p_waste_description'),
                'special_handling': d.get('special_handling'),
                'treatment_recipe': d.get('treatment_recipe')
            }
            wvi_obj = {
                'profile': prof_key,
                'state_waste_codes': d.get('state_waste_codes'),
                'federal_waste_codes': d.get('federal_waste_codes'),
                'treatment_information': d.get('treatment_information'),
                'notes_revisions': d.get('notes_revisions'),
                'handling_instruction': d.get('handling_instruction')
            }
            drum_eval_input = {
                'drum_id': d.get('drum_id'),
                'wcc': d.get('waste_code') or d.get('win_code') or '',
                'ph': d.get('ph_result'),
                'has_free_liquids': bool(d.get('is_liquid')) if d.get('is_liquid') is not None else None,
                'flashpoint': d.get('flashpoint'),
                'voc_result': d.get('voc_result'),
                'sulfide': d.get('sulfide'),
                'cyanide': d.get('cyanide'),
                'notes': d.get('notes'),
                'is_monolith': d.get('is_monolith'),
                'status': d.get('status')
            }
            d['tag_eval'] = evaluate_drum_coding(
                drum_eval_input,
                profile=prof_obj,
                wvi=wvi_obj,
                cp1_stamp=d['cp1_stamp']
            )
            d['effective_tag_code'] = d.get('final_tag_code') or d.get('auto_tag_code') or d['tag_eval']['tag_code']
            d['effective_process_desc'] = d.get('final_process_desc') or d.get('auto_process_desc') or d['tag_eval']['process_description']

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

    is_monolith = bool(
        data.get('is_monolith') or 
        'MONOLITH' in notes.upper() or 
        'NO SAMPLE' in notes.upper() or 
        'VISUAL' in flashpoint.upper() or 
        str(ph_raw).upper() == 'VISUAL'
    )
    if is_monolith:
        ph_result = None
        if not flashpoint or flashpoint == 'N/A - Solid':
            flashpoint = 'N/A - Monolith'
        status = 'COMPLETED'
        if 'MONOLITH' not in notes.upper():
            notes = f"[MONOLITH - NO SAMPLE POSSIBLE] Visual Verification | {notes}".strip(' |')

    if cp1_number and f"CP1: {cp1_number}" not in notes.upper():

        notes = f"CP1: {cp1_number} | {notes}".strip(' |')

    with closing(get_db_connection()) as conn:

        saved_stamp_id = None
        saved_stamp_dict = None
        cp1_stamp_payload = data.get('cp1_stamp') or {}
        last_tag_eval = None

        for d_id in drum_ids:

            row = conn.execute('SELECT status, drum_id, profile, manifest, job_id, tests_required, waste_code, final_tag_code, final_process_desc, coding_status FROM drum_lab_queue WHERE id = ?', (d_id,)).fetchone()

            if not row:

                continue

            if not job_id:

                job_id = row['job_id']

            existing_q_status = str(row['status'] or '').strip().upper()
            req_status = status
            if req_status not in ('PENDING', 'PENDING SAMPLING', 'RECEIVED', 'COMPLETED', 'FINAL CODED'):
                req_status = 'RECEIVED' if existing_q_status == 'RECEIVED' else 'PENDING'
            effective_status = 'FINAL CODED' if existing_q_status == 'FINAL CODED' else req_status

            conn.execute('''

                UPDATE drum_lab_queue

                SET status = ?, ph_result = ?, voc_result = ?, flashpoint = ?,

                    cyanide = ?, sulfide = ?, oxidation = ?, notes = ?,

                    voc_mode = CASE WHEN ? != '' THEN ? ELSE voc_mode END

                WHERE id = ?

            ''', (effective_status, ph_result, voc_result, flashpoint, cyanide, sulfide, oxidation, notes, voc_mode, voc_mode, d_id))

            # If CP-1 stamp data or cp1_number was provided for this drum, upsert cp1_lab_stamps
            trig = str(row['tests_required'] or '').upper()
            if (cp1_stamp_payload or cp1_number or voc_mode == 'GC' or 'CP1' in trig or 'NEW' in trig) and (len(drum_ids) == 1 or cp1_number or cp1_stamp_payload):
                if cp1_stamp_payload or cp1_number:
                    merged_stamp = dict(cp1_stamp_payload) if isinstance(cp1_stamp_payload, dict) else {}
                    merged_stamp['profile_number'] = row['profile']
                    merged_stamp['drum_id'] = row['drum_id']
                    merged_stamp['job_id'] = job_id
                    merged_stamp['manifest_number'] = row['manifest']
                    if len(drum_ids) > 1:
                        merged_stamp.pop('id', None)
                    if cp1_number and not merged_stamp.get('lab_no'):
                        merged_stamp['lab_no'] = cp1_number
                    if not merged_stamp.get('ph_value'):
                        merged_stamp['ph_value'] = 'VISUAL' if is_monolith else (f"{ph_result:.2f}" if ph_result is not None else '')
                    if 'voc_ppm' not in merged_stamp:
                        merged_stamp['voc_ppm'] = str(int(voc_result)) if (voc_result is not None and str(voc_result).strip() != '') else ''
                    saved_stamp_id, saved_stamp_dict = _upsert_cp1_stamp(conn, merged_stamp)

            # Evaluate Drum Tagging & Auto-Coding
            prof_clean = str(row['profile'] or '').strip().upper()
            prof_row = conn.execute(
                'SELECT * FROM profiles WHERE TRIM(UPPER(profile_number)) = ? '
                'ORDER BY COALESCE(is_user_modified, 0) DESC, rowid DESC LIMIT 1',
                (prof_clean,),
            ).fetchone() if prof_clean else None
            wvi_row = conn.execute('SELECT * FROM profile_wvi WHERE TRIM(UPPER(profile)) = ? ORDER BY rowid DESC LIMIT 1', (prof_clean,)).fetchone() if prof_clean else None
            inv_row = conn.execute('SELECT * FROM drum_inventory WHERE TRIM(UPPER(track_no)) = ? ORDER BY id DESC LIMIT 1', (str(row['drum_id']).strip().upper(),)).fetchone()

            has_free_liq = None
            if data.get('has_free_liquids') is not None:
                has_free_liq = bool(data.get('has_free_liquids'))
            elif 'LIQUID' in flashpoint.upper():
                has_free_liq = True
            elif 'SOLID' in flashpoint.upper():
                has_free_liq = False
            elif inv_row and 'is_liquid' in inv_row.keys() and inv_row['is_liquid'] is not None:
                has_free_liq = bool(inv_row['is_liquid'])

            active_stamp = saved_stamp_dict
            if not active_stamp:
                s_row = conn.execute('SELECT * FROM cp1_lab_stamps WHERE TRIM(UPPER(drum_id)) = ? ORDER BY id DESC LIMIT 1', (str(row['drum_id']).strip().upper(),)).fetchone()
                if s_row:
                    active_stamp = dict(s_row)

            drum_eval_input = {
                'drum_id': row['drum_id'],
                'wcc': (inv_row['waste_code'] if inv_row and 'waste_code' in inv_row.keys() and inv_row['waste_code'] else None) or (row['waste_code'] if 'waste_code' in row.keys() and row['waste_code'] else None) or (prof_row['win_code'] if prof_row else ''),
                'ph': ph_result,
                'has_free_liquids': has_free_liq,
                'flashpoint': flashpoint,
                'voc_result': voc_result,
                'sulfide': sulfide,
                'cyanide': cyanide,
                'notes': notes,
                'is_monolith': is_monolith,
                'status': effective_status
            }

            tag_eval = evaluate_drum_coding(
                drum_eval_input,
                profile=dict(prof_row) if prof_row else None,
                wvi=dict(wvi_row) if wvi_row else None,
                cp1_stamp=active_stamp
            )
            last_tag_eval = tag_eval

            auto_tag = tag_eval.get('tag_code') or ''
            auto_proc = tag_eval.get('process_description') or ''
            rule_id = tag_eval.get('rule_id') or ''
            rule_expl = tag_eval.get('rule_explanation') or ''
            storage_sugg = tag_eval.get('storage_directive') or tag_eval.get('storage_location_suggested') or ''
            has_warn = 1 if tag_eval.get('has_discrepancy_warning') else 0
            warn_json = json.dumps(tag_eval.get('warnings') or tag_eval.get('discrepancy_warnings') or [])

            conn.execute('''
                UPDATE drum_lab_queue
                SET auto_tag_code = ?,
                    auto_process_desc = ?,
                    rule_id_triggered = ?,
                    rule_explanation = ?,
                    storage_location_suggested = ?,
                    has_discrepancy_warning = ?,
                    discrepancy_warnings_json = ?,
                    coding_status = CASE WHEN coding_status = 'FINAL CODED' THEN coding_status ELSE 'DRAFT_CODED' END,
                    tag_code = COALESCE(final_tag_code, ?),
                    process_description = COALESCE(final_process_desc, ?)
                WHERE id = ?
            ''', (auto_tag, auto_proc, rule_id, rule_expl, storage_sugg, has_warn, warn_json, auto_tag, auto_proc, d_id))

            conn.execute('''
                UPDATE drum_inventory
                SET auto_tag_code = ?,
                    auto_process_desc = ?,
                    rule_id_triggered = ?,
                    rule_explanation = ?,
                    storage_location_suggested = ?,
                    has_discrepancy_warning = ?,
                    discrepancy_warnings_json = ?,
                    coding_status = CASE WHEN coding_status = 'FINAL CODED' THEN coding_status ELSE 'DRAFT_CODED' END,
                    tag_code = COALESCE(final_tag_code, ?),
                    process_description = COALESCE(final_process_desc, ?),
                    status = CASE WHEN UPPER(TRIM(COALESCE(status, ''))) IN ('', 'PLANT RECEIVED', 'RESAMPLE') THEN 'SAMPLED' ELSE status END
                WHERE TRIM(UPPER(track_no)) = ?
            ''', (auto_tag, auto_proc, rule_id, rule_expl, storage_sugg, has_warn, warn_json, auto_tag, auto_proc, str(row['drum_id']).strip().upper()))

            if saved_stamp_id:
                conn.execute('''
                    UPDATE cp1_lab_stamps
                    SET auto_tag_code = ?,
                        auto_process_desc = ?,
                        rule_id_triggered = ?,
                        rule_explanation = ?,
                        storage_location_suggested = ?,
                        has_discrepancy_warning = ?,
                        discrepancy_warnings_json = ?,
                        coding_status = CASE WHEN coding_status = 'FINAL CODED' THEN coding_status ELSE 'DRAFT_CODED' END,
                        tag_code = COALESCE(final_tag_code, ?),
                        process_description = COALESCE(final_process_desc, ?)
                    WHERE id = ?
                ''', (auto_tag, auto_proc, rule_id, rule_expl, storage_sugg, has_warn, warn_json, auto_tag, auto_proc, saved_stamp_id))

            # If VOC was recorded on this drum, sync to audit_log, compliance_tracker & voc_analyzer_logs
            if voc_result is not None and effective_status in ('COMPLETED', 'FINAL CODED'):
                conn.execute('''
                    UPDATE audit_log
                    SET voc_result = ?, chemist_name = 'COMPLETED'
                    WHERE TRIM(UPPER(drum_id)) = ?
                ''', (voc_result, str(row['drum_id'] or '').strip().upper()))

                prof_clean = str(row['profile'] or '').strip().upper()
                if prof_clean:
                    conn.execute('''
                        INSERT INTO compliance_tracker (profile, last_voc_test_date, drums_since_last_test)
                        VALUES (?, ?, 0)
                        ON CONFLICT(profile) DO UPDATE SET
                            last_voc_test_date = excluded.last_voc_test_date,
                            drums_since_last_test = 0
                    ''', (prof_clean, date.today().isoformat()))

                if (voc_mode in ('ANALYZER', 'GC') or 'VOC' in trig or 'RECERT' in trig or 'CP1' in trig) and prof_clean:
                    drum_prefix = f"Drum {row['drum_id']} ({job_id})"
                    note_tag = f"{drum_prefix} [{voc_mode or 'VOC'}]"
                    if notes:
                        note_tag += f" - {notes}"
                    is_gc_mode = (voc_mode == 'GC')
                    existing_vlog = conn.execute(
                        "SELECT id FROM voc_analyzer_logs WHERE TRIM(UPPER(profile_number)) = ? AND notes LIKE ? ORDER BY id DESC LIMIT 1",
                        (prof_clean, f"{drum_prefix}%"),
                    ).fetchone()
                    if existing_vlog:
                        if is_gc_mode:
                            conn.execute('''
                                UPDATE voc_analyzer_logs
                                SET cp1_number = COALESCE(NULLIF(?, ''), cp1_number), gc_voc_value = ?, notes = ?, test_date = CURRENT_TIMESTAMP
                                WHERE id = ?
                            ''', (cp1_number, voc_result, note_tag, existing_vlog['id']))
                        else:
                            conn.execute('''
                                UPDATE voc_analyzer_logs
                                SET cp1_number = COALESCE(NULLIF(?, ''), cp1_number), voc_analyzer_value = ?, notes = ?, test_date = CURRENT_TIMESTAMP
                                WHERE id = ?
                            ''', (cp1_number, voc_result, note_tag, existing_vlog['id']))
                    else:
                        if is_gc_mode:
                            conn.execute('''
                                INSERT INTO voc_analyzer_logs (
                                    profile_number, cp1_number, voc_analyzer_value, gc_voc_value, tested_by, notes
                                ) VALUES (?, ?, NULL, ?, ?, ?)
                            ''', (prof_clean, cp1_number, voc_result, 'Bench Hood', note_tag))
                        else:
                            conn.execute('''
                                INSERT INTO voc_analyzer_logs (
                                    profile_number, cp1_number, voc_analyzer_value, gc_voc_value, tested_by, notes
                                ) VALUES (?, ?, ?, NULL, ?, ?)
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

        socketio.emit('drum_update', {
            'job_id': job_id,
            'drum_ids': drum_ids,
            'client_id': data.get('client_id'),
            'payload': {
                'ph_result': ph_result,
                'voc_result': voc_result,
                'flashpoint': flashpoint,
                'notes': notes,
                'is_monolith': is_monolith,
                'status': 'COMPLETED' if status == 'COMPLETED' else status,
                'cp1_number': cp1_number,
            }
        })

    return jsonify({

        'success': True,

        'job_id': job_id,

        'saved_ids': drum_ids,

        'completed_count': completed_count,

        'total_count': total_count,

        'cp1_stamp_id': saved_stamp_id,

        'cp1_stamp': saved_stamp_dict,

        'tag_evaluation': last_tag_eval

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

            existing_q = conn.execute('SELECT status, drum_id, profile, waste_code FROM drum_lab_queue WHERE id = ?', (d_id,)).fetchone()
            existing_status = str(existing_q['status'] or '').strip().upper() if existing_q else ''

            # Auto-promote to COMPLETED if lab results are entered and status wasn't explicitly forced
            if not status or status in ('RECEIVED', 'PENDING SAMPLING'):
                if ph_result is not None or flashpoint != '' or voc_result is not None or notes != '':
                    status = 'COMPLETED'
                else:
                    status = 'RECEIVED' if existing_status == 'RECEIVED' else 'PENDING'
            if existing_status == 'FINAL CODED':
                status = 'FINAL CODED'

            conn.execute('''
                UPDATE drum_lab_queue 
                SET status = ?, ph_result = ?, voc_result = ?, flashpoint = ?, 
                    cyanide = ?, sulfide = ?, oxidation = ?, notes = ?
                WHERE id = ?
            ''', (status, ph_result, voc_result, flashpoint, cyanide, sulfide, oxidation, notes, d_id))

            if existing_q:
                prof_clean = str(existing_q['profile'] or '').strip().upper()
                prof_row = conn.execute(
                    'SELECT * FROM profiles WHERE TRIM(UPPER(profile_number)) = ? '
                    'ORDER BY COALESCE(is_user_modified, 0) DESC, rowid DESC LIMIT 1',
                    (prof_clean,),
                ).fetchone() if prof_clean else None
                wvi_row = conn.execute('SELECT * FROM profile_wvi WHERE TRIM(UPPER(profile)) = ? ORDER BY rowid DESC LIMIT 1', (prof_clean,)).fetchone() if prof_clean else None
                inv_row = conn.execute('SELECT * FROM drum_inventory WHERE TRIM(UPPER(track_no)) = ? ORDER BY id DESC LIMIT 1', (str(existing_q['drum_id']).strip().upper(),)).fetchone()
                tag_eval = evaluate_drum_coding(
                    {
                        'drum_id': existing_q['drum_id'],
                        'wcc': (inv_row['waste_code'] if inv_row and 'waste_code' in inv_row.keys() and inv_row['waste_code'] else None) or existing_q['waste_code'] or (prof_row['win_code'] if prof_row else ''),
                        'ph': ph_result,
                        'flashpoint': flashpoint,
                        'voc_result': voc_result,
                        'sulfide': sulfide,
                        'cyanide': cyanide,
                        'notes': notes,
                        'status': status,
                    },
                    profile=dict(prof_row) if prof_row else None,
                    wvi=dict(wvi_row) if wvi_row else None,
                )
                auto_tag = tag_eval.get('tag_code') or ''
                auto_proc = tag_eval.get('process_description') or ''
                rule_id = tag_eval.get('rule_id') or ''
                rule_expl = tag_eval.get('rule_explanation') or ''
                storage_sugg = tag_eval.get('storage_directive') or tag_eval.get('storage_location_suggested') or ''
                has_warn = 1 if tag_eval.get('has_discrepancy_warning') else 0
                warn_json = json.dumps(tag_eval.get('warnings') or tag_eval.get('discrepancy_warnings') or [])
                conn.execute('''
                    UPDATE drum_lab_queue
                    SET auto_tag_code = ?, auto_process_desc = ?, rule_id_triggered = ?, rule_explanation = ?,
                        storage_location_suggested = ?, has_discrepancy_warning = ?, discrepancy_warnings_json = ?,
                        coding_status = CASE WHEN coding_status = 'FINAL CODED' THEN coding_status ELSE 'DRAFT_CODED' END,
                        tag_code = COALESCE(final_tag_code, ?), process_description = COALESCE(final_process_desc, ?)
                    WHERE id = ?
                ''', (auto_tag, auto_proc, rule_id, rule_expl, storage_sugg, has_warn, warn_json, auto_tag, auto_proc, d_id))
                conn.execute('''
                    UPDATE drum_inventory
                    SET auto_tag_code = ?, auto_process_desc = ?, rule_id_triggered = ?, rule_explanation = ?,
                        storage_location_suggested = ?, has_discrepancy_warning = ?, discrepancy_warnings_json = ?,
                        coding_status = CASE WHEN coding_status = 'FINAL CODED' THEN coding_status ELSE 'DRAFT_CODED' END,
                        tag_code = COALESCE(final_tag_code, ?), process_description = COALESCE(final_process_desc, ?),
                        status = CASE WHEN UPPER(TRIM(COALESCE(status, ''))) IN ('', 'PLANT RECEIVED', 'RESAMPLE') THEN 'SAMPLED' ELSE status END
                    WHERE TRIM(UPPER(track_no)) = ?
                ''', (auto_tag, auto_proc, rule_id, rule_expl, storage_sugg, has_warn, warn_json, auto_tag, auto_proc, str(existing_q['drum_id']).strip().upper()))
                if voc_result is not None and status in ('COMPLETED', 'FINAL CODED'):
                    conn.execute("UPDATE audit_log SET voc_result = ?, chemist_name = 'COMPLETED' WHERE TRIM(UPPER(drum_id)) = ?", (voc_result, str(existing_q['drum_id'] or '').strip().upper()))
                    if prof_clean:
                        conn.execute('''
                            INSERT INTO compliance_tracker (profile, last_voc_test_date, drums_since_last_test)
                            VALUES (?, ?, 0)
                            ON CONFLICT(profile) DO UPDATE SET
                                last_voc_test_date = excluded.last_voc_test_date,
                                drums_since_last_test = 0
                        ''', (prof_clean, date.today().isoformat()))

            saved_count += 1

        conn.commit()

        socketio.emit('drum_update', {'job_id': job_id})

    flash(f"✅ Load {job_id}: Lab results saved successfully for {saved_count} drum samples.", "success")

    return redirect(url_for('chemist_bp.chemist_drums'))

# --- YELLOW ENTRY LOG ---

@chemist_bp.route('/chemist/yellow_entry')

@chemist_bp.route('/yellow_entry')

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

        wvi_voc_map = {}

        wa_map = {}

        if profile_nums:

            placeholders = ','.join(['?'] * len(profile_nums))

            p_rows = conn.execute(f'''

                SELECT profile_number, generator, win_code, waste_description, shipping_container_type, status, expiration_date, special_handling, voc_percentage, is_user_modified, last_modified_date, last_modified_epoch

                FROM profiles

                WHERE TRIM(UPPER(profile_number)) IN ({placeholders})
                ORDER BY COALESCE(is_user_modified, 0) ASC, rowid ASC

            ''', profile_nums).fetchall()

            for pr in p_rows:

                p_dict = dict(pr)

                key = str(p_dict.get('profile_number') or '').strip().upper()

                profile_map[key] = p_dict

            wvi_rows = conn.execute(f'''

                SELECT profile, voc_ppm

                FROM profile_wvi

                WHERE TRIM(UPPER(profile)) IN ({placeholders}) AND voc_ppm IS NOT NULL

            ''', profile_nums).fetchall()

            for wr in wvi_rows:

                key = str(wr['profile'] or '').strip().upper()

                if key and wr['voc_ppm'] is not None:

                    wvi_voc_map[key] = wr['voc_ppm']

            wa_rows = conn.execute(f'''

                SELECT profile_number, status, expiration_date, last_updated, status_updated_at, status_updated_epoch 

                FROM waste_acceptance_log

                WHERE TRIM(UPPER(profile_number)) IN ({placeholders}) AND COALESCE(is_archived, 0) = 0

                ORDER BY id ASC

            ''', profile_nums).fetchall()

            for wa in wa_rows:

                key = str(wa['profile_number']).strip().upper()

                wa_map[key] = dict(wa)

        from schedule_utils import calculate_las_tags, evaluate_untested_las
        from profile_services import resolve_effective_profile_state

        for log in logs:

            p_key = str(log.get('profile_number') or '').strip().upper()

            p_info = profile_map.get(p_key, {})

            wa_dict = wa_map.get(p_key, {})

            eff_status, eff_exp = resolve_effective_profile_state(p_info, wa_dict)

            log['generator'] = p_info.get('generator')

            log['win_code'] = p_info.get('win_code')

            log['waste_description'] = p_info.get('waste_description')

            log['shipping_container_type'] = p_info.get('shipping_container_type')

            eval_load = {

                'profile_number': p_key,

                'routing_code': p_info.get('win_code', log.get('win_code', '')),

                'special_notes': log.get('notes', ''),

                'special_handling': p_info.get('special_handling', ''),

                'profile_status': eff_status,

                'expiration_date': eff_exp,

                'voc_level': str(log.get('voc_percentage', '')),

                'profile_voc_percentage': p_info.get('voc_percentage'),

                'date_received': log.get('date_received') or selected_date,

            }

            las_tags = calculate_las_tags(eval_load, reference_date=selected_date)

            log['las_tags'] = las_tags

            wa_info = wa_dict.get('status') if wa_dict else None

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

        from deleted_bin_services import count_deleted_records
        deleted_yellow_count = count_deleted_records(conn, 'truck_logs')

        # Build today's scheduled profiles list for 1-click Yellow Entry picker & TomSelect pre-seed
        logged_counts_by_prof = {}
        for _lg in logs:
            _st = str(_lg.get('test_status') or '').strip().upper()
            if _st in ('VOID', 'VOIDED', 'REJECTED'):
                continue
            _pk = str(_lg.get('profile_number') or '').strip().upper()
            if _pk and _pk != 'N/A':
                logged_counts_by_prof[_pk] = logged_counts_by_prof.get(_pk, 0) + 1

        today_scheduled_profiles = []
        try:
            sched_raw = conn.execute('''
                SELECT profile_number, generator, routing_code, voc_level,
                       COALESCE(load_count, 1) AS load_count
                FROM daily_schedule
                WHERE schedule_date = ?
                  AND TRIM(COALESCE(profile_number, '')) != ''
                ORDER BY COALESCE(is_pinned, 0) DESC, COALESCE(order_index, 999999) ASC, id ASC
            ''', (selected_date,)).fetchall()
            sched_agg = {}
            sched_order = []
            for _sr in sched_raw:
                _p_orig = str(_sr['profile_number'] or '').strip()
                _p_up = _p_orig.upper()
                if not _p_up or _p_up == 'N/A':
                    continue
                if _p_up not in sched_agg:
                    sched_order.append(_p_up)
                    sched_agg[_p_up] = {
                        'profile_number': _p_orig,
                        'generator': str(_sr['generator'] or '').strip(),
                        'routing_code': str(_sr['routing_code'] or '').strip().upper(),
                        'voc_level': str(_sr['voc_level'] or '').strip(),
                        'sched_loads': 0,
                    }
                try:
                    sched_agg[_p_up]['sched_loads'] += max(1, int(_sr['load_count'] or 1))
                except (TypeError, ValueError):
                    sched_agg[_p_up]['sched_loads'] += 1
                if not sched_agg[_p_up]['generator'] and _sr['generator']:
                    sched_agg[_p_up]['generator'] = str(_sr['generator']).strip()
                if not sched_agg[_p_up]['routing_code'] and _sr['routing_code']:
                    sched_agg[_p_up]['routing_code'] = str(_sr['routing_code']).strip().upper()

            missing_sched_profs = [p for p in sched_order if p not in profile_map]
            sched_prof_meta = {}
            if missing_sched_profs:
                _ph = ','.join(['?'] * len(missing_sched_profs))
                for _pr in conn.execute(
                    f'SELECT UPPER(TRIM(profile_number)) AS pkey, generator, win_code, voc_percentage '
                    f'FROM profiles WHERE UPPER(TRIM(profile_number)) IN ({_ph})',
                    missing_sched_profs,
                ).fetchall():
                    sched_prof_meta[_pr['pkey']] = dict(_pr)

            for _p_up in sched_order:
                _item = sched_agg[_p_up]
                _pm = profile_map.get(_p_up) or sched_prof_meta.get(_p_up) or {}
                _win = (_item['routing_code'] or str(_pm.get('win_code') or '').strip().upper())
                _gen = _item['generator'] or str(_pm.get('generator') or '').strip()
                _voc = _pm.get('voc_percentage')
                if _voc is None or str(_voc).strip() == '':
                    _voc = _item['voc_level']
                if 'DRUM' in _p_up or 'DRUM' in _win:
                    _unit = 'DRUM'
                elif 'CCS' in _p_up or 'CSS' in _p_up or 'CCS' in _win or 'CSS' in _win:
                    _unit = 'STU'
                elif 'CNOS' in _p_up or 'CBPS' in _p_up or 'CNOS' in _win or 'CBPS' in _win:
                    _unit = '31'
                else:
                    _unit = '35'
                _recv = logged_counts_by_prof.get(_p_up, 0)
                today_scheduled_profiles.append({
                    'value': _item['profile_number'],
                    'text': _item['profile_number'],
                    'generator': _gen,
                    'win_code': _win,
                    'voc_percentage': _voc,
                    'sched_loads': _item['sched_loads'],
                    'recv_loads': _recv,
                    'suggested_unit': _unit,
                    'optgroup': 'scheduled',
                })
            # Put profiles with remaining loads first while preserving schedule order inside each group
            today_scheduled_profiles.sort(key=lambda x: 0 if x['recv_loads'] < x['sched_loads'] else 1)
        except Exception:
            today_scheduled_profiles = []

    error_msg = request.args.get('error', '').strip()

    try:
        cur_d = datetime.strptime(selected_date, '%Y-%m-%d').date()
        prev_date = (cur_d - timedelta(days=1)).isoformat()
        next_date = (cur_d + timedelta(days=1)).isoformat()
    except Exception:
        prev_date = selected_date
        next_date = selected_date

    unit35_count = 0
    stu_count = 0
    u31_count = 0
    drum_count = 0
    missing_lab_count = 0
    from domain_metrics import compute_ticket_tons_and_lbs
    total_tons = 0.0
    unit35_tons = 0.0
    unit35_voc_x_tons = 0.0
    unit35_voc_tons = 0.0
    unit35_voc_count = 0
    unit35_non_voc_tons = 0.0
    unit35_non_voc_count = 0

    def _parse_voc_float(val):
        if val is None:
            return None
        s = str(val).strip().upper()
        if s in ('', '?', 'NONE', 'TBD', 'NAN', 'NULL'):
            return None
        try:
            return float(s)
        except (ValueError, TypeError):
            return None

    for r in logs:
        p_key = str(r.get('profile_number') or '').strip().upper()
        prof_voc_raw = profile_map.get(p_key, {}).get('voc_percentage')
        prof_voc_parsed = _parse_voc_float(prof_voc_raw)
        if prof_voc_parsed is None and str(prof_voc_raw or '').strip().upper() not in ('TBD', '?'):
            prof_voc_parsed = _parse_voc_float(wvi_voc_map.get(p_key))
        meas_voc_parsed = _parse_voc_float(r.get('measured_voc'))
        eff_voc = meas_voc_parsed if meas_voc_parsed is not None else (prof_voc_parsed if prof_voc_parsed is not None else 0.0)
        r['profile_voc'] = prof_voc_parsed
        r['display_voc'] = meas_voc_parsed if meas_voc_parsed is not None else prof_voc_parsed
        r['effective_voc'] = eff_voc

        status_up = str(r.get('test_status') or '').strip().upper()
        if status_up in ('VOID', 'VOIDED', 'REJECTED'):
            r['calc_tons'] = 0.0
            r['calc_lbs'] = 0.0
            continue

        cell = str(r.get('cell_location') or '').strip().upper()
        prof = p_key
        win = str(r.get('win_code') or '').strip().upper()
        mode = str(r.get('shipping_mode') or r.get('container_type') or r.get('job_type') or '').strip().upper()

        tons, lbs = compute_ticket_tons_and_lbs(
            r.get('net_weight'), r.get('gross_weight'), r.get('exit_weight'), r.get('test_status')
        )
        r['calc_tons'] = tons
        r['calc_lbs'] = lbs

        if 'DRUM' in cell or 'DRUM' in prof or 'DRUM' in win or 'DRUM' in mode or 'TOTE' in mode or 'BOX' in mode:
            drum_count += 1
            total_tons += tons
        elif 'STU' in cell or cell.startswith('34') or 'CCS' in prof or 'CSS' in prof or 'CCS' in win or 'CSS' in win:
            stu_count += 1
            total_tons += tons
        elif ('31' in cell) or ('U31' in cell) or ('CNOS' in prof) or ('CBPS' in prof) or ('CNOS' in win) or ('CBPS' in win) or ('TANKER' in mode) or ('VAC' in mode):
            u31_count += 1
            # Included in Total Inbound (U35 + U31 + STU + Drums) operational readout
            total_tons += tons
        else:
            unit35_count += 1
            unit35_tons += tons
            total_tons += tons
            if tons > 0:
                unit35_voc_x_tons += (eff_voc * tons)
                if eff_voc > 0:
                    unit35_voc_tons += tons
                    unit35_voc_count += 1
                else:
                    unit35_non_voc_tons += tons
                    unit35_non_voc_count += 1

        if r.get('measured_voc') is None and r.get('measured_ph') is None:
            missing_lab_count += 1

    unit35_weighted_voc_ppm = round(unit35_voc_x_tons / unit35_tons, 2) if unit35_tons > 0 else 0.0

    return render_template('yellow_entry.html',
                           logs=logs,
                           selected_date=selected_date,
                           prev_date=prev_date,
                           next_date=next_date,
                           sort_mode=sort_mode,
                           error_msg=error_msg,
                           today_str=date.today().isoformat(),
                           default_ticket_prefix=default_ticket_prefix,
                           default_grid=default_grid,
                           total_tons=total_tons,
                           unit35_count=unit35_count,
                           unit35_tons=unit35_tons,
                           unit35_weighted_voc_ppm=unit35_weighted_voc_ppm,
                           unit35_voc_tons=unit35_voc_tons,
                           unit35_voc_count=unit35_voc_count,
                           unit35_non_voc_tons=unit35_non_voc_tons,
                           unit35_non_voc_count=unit35_non_voc_count,
                           stu_count=stu_count,
                           u31_count=u31_count,
                           drum_count=drum_count,
                           missing_lab_count=missing_lab_count,
                           deleted_yellow_count=deleted_yellow_count,
                           today_scheduled_profiles=today_scheduled_profiles)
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

        return redirect(url_for('chemist_bp.yellow_entry', date=date_received, sort=sort_mode, error='Please enter a valid numeric net weight.'))

    if weight_num < 0:

        return redirect(url_for('chemist_bp.yellow_entry', date=date_received, sort=sort_mode, error='Net weight cannot be negative.'))

    gross_lbs = weight_num * 2000.0 if weight_unit == 'TONS' else weight_num

    # Mutate request.form to include receiving log retroactive fields

    form_data = request.form.copy()

    form_data['truck_id'] = ticket_number

    form_data['load_number'] = ticket_number

    form_data['gross_weight'] = str(gross_lbs)

    form_data['exit_weight'] = '0'

    form_data['is_retroactive'] = 'true'

    form_data['container_type'] = request.form.get('container_type', 'End Dump')

    cell_loc_norm = re.sub(r'\s+', '', str(form_data.get('cell_location', '')).strip().upper())
    if cell_loc_norm in ('31', 'U31', 'UNIT31'):
        form_data['grid_location'] = '-'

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
            from profile_services import resolve_effective_profile_state

            with closing(get_db_connection()) as conn:

                p_info = conn.execute('SELECT * FROM profiles WHERE TRIM(UPPER(profile_number)) = ? ORDER BY COALESCE(is_user_modified, 0) DESC, rowid DESC LIMIT 1', (prof_num,)).fetchone()

                wa_info = conn.execute('SELECT * FROM waste_acceptance_log WHERE TRIM(UPPER(profile_number)) = ? AND COALESCE(is_archived, 0) = 0 ORDER BY id DESC LIMIT 1', (prof_num,)).fetchone()

                p_dict = dict(p_info) if p_info else {}

                wa_dict = dict(wa_info) if wa_info else {}
                eff_status, eff_exp = resolve_effective_profile_state(p_dict, wa_dict)

                eval_load = {

                    'profile_number': prof_num,

                    'routing_code': request.form.get('routing_code', p_dict.get('win_code', '')),

                    'special_notes': request.form.get('notes', ''),

                    'special_handling': p_dict.get('special_handling', ''),

                    'profile_status': eff_status,

                    'expiration_date': eff_exp,

                    'voc_level': str(request.form.get('voc_percentage', '')),

                    'profile_voc_percentage': p_dict.get('voc_percentage'),

                    'date_received': date_received,

                }

                las_tags = calculate_las_tags(eval_load, reference_date=date_received)

                measured_voc_form = request.form.get('voc_percentage') or request.form.get('measured_voc')
                is_untested = evaluate_untested_las(las_tags, p_dict, wa_dict, measured_voc=measured_voc_form)

                if is_untested:

                    from email_utils import send_email_alert, DEFAULT_RECIPIENT
                    try:
                        from admin_services import get_email_digest_settings
                        las_recip_str = get_email_digest_settings().get('recipients') or DEFAULT_RECIPIENT
                    except Exception:
                        las_recip_str = DEFAULT_RECIPIENT
                    las_recipients = [r.strip() for r in str(las_recip_str).replace(';', ',').split(',') if r.strip()]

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

                        kwargs={'recipients': las_recipients},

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
    if re.sub(r'\s+', '', cell_location) in ('31', 'U31', 'UNIT31'):
        grid_location = '-'

    specific_gravity_val = request.form.get('specific_gravity', '').strip()

    sort_mode = request.form.get('sort_mode', 'entry').strip()

    load_number = ticket_number

    try:

        weight_num = float(weight_val)

    except ValueError:

        return redirect(url_for('chemist_bp.yellow_entry', date=date_received, sort=sort_mode, error='Please enter a valid numeric net weight.'))

    if weight_num < 0:

        return redirect(url_for('chemist_bp.yellow_entry', date=date_received, sort=sort_mode, error='Net weight cannot be negative.'))

    gross_lbs = weight_num * 2000.0 if weight_unit == 'TONS' else weight_num

    net_tons = gross_lbs / 2000.0

    voc_num = None

    if voc_val != '':

        try:

            voc_num = float(voc_val)

        except ValueError:

            voc_num = None

    sg_num = None

    if specific_gravity_val:

        try:

            sg_num = float(specific_gravity_val)

        except ValueError:

            sg_num = None

    with closing(get_db_connection()) as conn:

        existing_t = conn.execute('SELECT gross_weight, exit_weight FROM truck_logs WHERE id = ?', (log_id,)).fetchone()
        existing_exit = float(existing_t['exit_weight'] or 0.0) if (existing_t and existing_t['exit_weight'] is not None) else 0.0
        updated_exit = existing_exit if existing_exit > 0 else 0.0
        updated_gross = (updated_exit + gross_lbs) if existing_exit > 0 else gross_lbs

        conn.execute('''

            UPDATE truck_logs 

            SET truck_id = ?, manifest_number = ?, profile_number = ?, load_number = ?,

                gross_weight = ?, exit_weight = ?, net_weight = ?, date_received = ?, measured_voc = ?,

                container_type = ?, cell_location = ?, grid_location = ?, specific_gravity = ?

            WHERE id = ?

        ''', (ticket_number, manifest_number, profile_number, load_number,

              updated_gross, updated_exit, net_tons, date_received, voc_num,

              container_type, cell_location, grid_location, sg_num, log_id))

        conn.commit()

    socketio.emit('truck_update', {'date': date_received})

    return redirect(url_for('chemist_bp.yellow_entry', date=date_received, sort=sort_mode))

@chemist_bp.route('/void_yellow_entry/<int:log_id>', methods=['POST'])

def void_yellow_entry(log_id):

    date_received = request.form.get('date_received', date.today().isoformat())

    sort_mode = request.form.get('sort_mode', 'entry').strip()

    with closing(get_db_connection()) as conn:

        current_status = conn.execute('SELECT test_status, exit_weight, net_weight FROM truck_logs WHERE id = ?', (log_id,)).fetchone()

        if current_status and str(current_status['test_status'] or '').upper() in ('VOID', 'VOIDED'):

            has_wt = (current_status['exit_weight'] is not None and float(current_status['exit_weight'] or 0) > 0) or (current_status['net_weight'] is not None and float(current_status['net_weight'] or 0) > 0)
            restored = 'COMPLETED' if has_wt else 'WEIGHED IN'
            conn.execute("UPDATE truck_logs SET test_status = ? WHERE id = ?", (restored, log_id))

        else:

            conn.execute("UPDATE truck_logs SET test_status = 'VOID' WHERE id = ?", (log_id,))

        conn.commit()

    socketio.emit('truck_update', {'date': date_received})

    return redirect(url_for('chemist_bp.yellow_entry', date=date_received, sort=sort_mode))

@chemist_bp.route('/delete_yellow_entry/<int:log_id>', methods=['POST'])
def delete_yellow_entry(log_id):
    date_received = request.form.get('date_received', date.today().isoformat())
    sort_mode = request.form.get('sort_mode', 'entry').strip()
    batch_token = None

    with closing(get_db_connection()) as conn:
        from deleted_bin_services import archive_rows_before_delete
        target_rows = conn.execute('SELECT * FROM truck_logs WHERE id = ?', (log_id,)).fetchall()
        batch_token = archive_rows_before_delete(conn, 'truck_logs', target_rows, request.remote_addr or '')
        conn.execute('DELETE FROM truck_logs WHERE id = ?', (log_id,))
        conn.commit()

    socketio.emit('truck_update', {'date': date_received})

    if request.is_json:
        return jsonify({'status': 'success', 'success': True, 'undo_token': batch_token})

    redirect_kwargs = {'date': date_received, 'sort': sort_mode}
    if batch_token:
        redirect_kwargs['undo_token'] = batch_token
    return redirect(url_for('chemist_bp.yellow_entry', **redirect_kwargs))


@chemist_bp.route('/api/yellow_entry/deleted_bin', methods=['GET'])
def api_yellow_entry_deleted_bin():
    from deleted_bin_services import count_deleted_records, list_deleted_records
    with closing(get_db_connection()) as conn:
        items = list_deleted_records(conn, 'truck_logs', limit=50)
        count = count_deleted_records(conn, 'truck_logs')
    return jsonify({'status': 'success', 'items': items, 'count': count})


@chemist_bp.route('/api/yellow_entry/restore_deleted', methods=['POST'])
def api_yellow_entry_restore_deleted():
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
            'truck_logs',
            bin_id=parsed_bin_id,
            batch_token=str(batch_token).strip() if batch_token else None,
        )
        remaining_count = count_deleted_records(conn, 'truck_logs')

    if not ok:
        return jsonify({'status': 'error', 'message': msg, 'remaining_count': remaining_count}), 404

    for d in {r.get('record_date') for r in restored if r.get('record_date')}:
        socketio.emit('truck_update', {'date': d})

    return jsonify({
        'status': 'success',
        'message': msg,
        'restored': restored,
        'remaining_count': remaining_count,
    })


@chemist_bp.route('/api/yellow_entry/transfer_date', methods=['POST'])
def api_yellow_entry_transfer_date():
    data = request.get_json(silent=True) or request.form.to_dict()
    source_date = (data.get('source_date') or '').strip()
    target_date = (data.get('target_date') or '').strip()
    mode = (data.get('mode') or data.get('operation') or 'move').strip().lower()
    log_ids_raw = data.get('log_ids')
    if log_ids_raw is None:
        log_ids_raw = data.get('ticket_ids', [])

    if isinstance(log_ids_raw, str):
        log_ids = [int(x.strip()) for x in log_ids_raw.split(',') if x.strip().isdigit()]
    elif isinstance(log_ids_raw, (list, tuple)):
        log_ids = [int(x) for x in log_ids_raw if str(x).isdigit()]
    else:
        log_ids = []

    if not target_date or len(target_date) != 10:
        return jsonify({'success': False, 'status': 'error', 'error': 'Please provide a valid target date (YYYY-MM-DD).', 'message': 'Please provide a valid target date (YYYY-MM-DD).'}), 400

    if not source_date:
        source_date = date.today().isoformat()

    if source_date == target_date:
        return jsonify({'success': False, 'status': 'error', 'error': 'Target date must be different from source date.', 'message': 'Target date must be different from source date.'}), 400

    if not log_ids:
        return jsonify({'success': False, 'status': 'error', 'error': 'No tickets selected for transfer.', 'message': 'No tickets selected for transfer.'}), 400

    if mode not in ('move', 'copy'):
        mode = 'move'

    with closing(get_db_connection()) as conn:
        # Check existing active (non-void) tickets on target_date to avoid duplicates
        existing_rows = conn.execute(
            "SELECT UPPER(TRIM(truck_id)) AS tid FROM truck_logs WHERE date_received = ? AND UPPER(COALESCE(test_status, '')) NOT IN ('VOID', 'VOIDED')",
            (target_date,)
        ).fetchall()
        existing_ticket_set = {r['tid'] for r in existing_rows if r['tid']}

        transferred_ids = []
        skipped_tickets = []
        duplicate_items = []

        # Fetch candidate rows from source
        placeholders = ','.join(['?'] * len(log_ids))
        rows = conn.execute(f"SELECT * FROM truck_logs WHERE id IN ({placeholders})", log_ids).fetchall()
        rows_by_id = {r['id']: dict(r) for r in rows}

        for lid in log_ids:
            row = rows_by_id.get(lid)
            if not row:
                continue

            tid_clean = str(row.get('truck_id') or '').strip().upper()
            is_void = str(row.get('test_status') or '').strip().upper() in ('VOID', 'VOIDED')

            # If not void and already exists on target date, skip
            if not is_void and tid_clean and tid_clean in existing_ticket_set:
                skipped_tickets.append(f"Ticket #{row.get('truck_id') or lid} (Profile {row.get('profile_number') or '---'})")
                duplicate_items.append({'truck_id': row.get('truck_id') or lid, 'manifest': row.get('manifest_number') or '---'})
                continue

            if tid_clean and not is_void:
                existing_ticket_set.add(tid_clean)

            if mode == 'move':
                conn.execute("UPDATE truck_logs SET date_received = ? WHERE id = ?", (target_date, lid))
                transferred_ids.append(lid)
            elif mode == 'copy':
                # Clone record with new date_received
                row_copy = dict(row)
                row_copy.pop('id', None)
                row_copy['date_received'] = target_date
                cols = list(row_copy.keys())
                col_names = ', '.join(cols)
                val_placeholders = ', '.join(['?'] * len(cols))
                vals = [row_copy[c] for c in cols]
                cur = conn.execute(f"INSERT INTO truck_logs ({col_names}) VALUES ({val_placeholders})", vals)
                transferred_ids.append(cur.lastrowid)

        conn.commit()

    if transferred_ids:
        try:
            socketio.emit('truck_update', {'date': source_date})
            socketio.emit('truck_update', {'date': target_date})
        except Exception as sock_err:
            print(f"Socket emit warning: {sock_err}")

    if not transferred_ids and duplicate_items:
        return jsonify({
            'success': True,
            'status': 'duplicate_conflict',
            'mode': mode,
            'source_date': source_date,
            'target_date': target_date,
            'duplicates': duplicate_items,
            'transferred_count': 0,
            'transferred_ids': [],
            'skipped_count': len(skipped_tickets),
            'skipped_tickets': skipped_tickets,
            'message': f"Ticket(s) already exist on {target_date}.",
        }), 200

    verb = 'Copied' if mode == 'copy' else 'Moved'
    msg = f"{verb} {len(transferred_ids)} ticket(s) to {target_date}."
    if skipped_tickets:
        msg += f" ({len(skipped_tickets)} duplicate skipped)"

    return jsonify({
        'success': True,
        'status': 'success',
        'message': msg,
        'mode': mode,
        'source_date': source_date,
        'target_date': target_date,
        'transferred_count': len(transferred_ids),
        'transferred_ids': transferred_ids,
        'skipped_count': len(skipped_tickets),
        'skipped_tickets': skipped_tickets,
        'duplicates': duplicate_items,
    })


# ==========================================
#   CP-1 NEW PROFILE LAB STAMP & REPORT
# ==========================================

def _upsert_cp1_stamp(conn, payload):
    """Upsert a CP-1 Lab Stamp record and auto-sync Lab Tracking # to Master Profile Registry & Waste Acceptance."""
    stamp_id = payload.get('id') or payload.get('stamp_id')
    try:
        stamp_id = int(stamp_id) if stamp_id not in (None, '', 'null', 'None') else None
    except (ValueError, TypeError):
        stamp_id = None

    profile_number = str(payload.get('profile_number') or '').strip().upper()
    drum_id = str(payload.get('drum_id') or '').strip().upper()
    lab_no = str(payload.get('lab_no') or '').strip().upper()
    job_id = str(payload.get('job_id') or '').strip()

    # Enrich missing metadata from profiles / drum_lab_queue / drum_inventory
    prof_row = None
    if profile_number:
        prof_row = conn.execute(
            'SELECT * FROM profiles WHERE TRIM(UPPER(profile_number)) = ?', (profile_number,)
        ).fetchone()
    wvi_row = None
    if profile_number:
        wvi_row = conn.execute(
            'SELECT * FROM profile_wvi WHERE TRIM(UPPER(profile)) = ?', (profile_number,)
        ).fetchone()
    inv_row = None
    if drum_id:
        inv_row = conn.execute(
            'SELECT * FROM drum_inventory WHERE TRIM(UPPER(track_no)) = ? ORDER BY id DESC LIMIT 1', (drum_id,)
        ).fetchone()
    q_row = None
    if drum_id:
        q_row = conn.execute(
            'SELECT * FROM drum_lab_queue WHERE TRIM(UPPER(drum_id)) = ? ORDER BY id DESC LIMIT 1', (drum_id,)
        ).fetchone()

    if not profile_number and q_row and q_row['profile']:
        profile_number = str(q_row['profile']).strip().upper()

    # Check if an existing stamp matches
    existing = None
    if stamp_id:
        existing = conn.execute('SELECT * FROM cp1_lab_stamps WHERE id = ?', (stamp_id,)).fetchone()
    if not existing and drum_id and profile_number:
        existing = conn.execute(
            'SELECT * FROM cp1_lab_stamps WHERE TRIM(UPPER(drum_id)) = ? AND TRIM(UPPER(profile_number)) = ? ORDER BY id DESC LIMIT 1',
            (drum_id, profile_number)
        ).fetchone()
    if not existing and profile_number and not drum_id:
        existing = conn.execute(
            'SELECT * FROM cp1_lab_stamps WHERE TRIM(UPPER(profile_number)) = ? ORDER BY id DESC LIMIT 1',
            (profile_number,)
        ).fetchone()

    ex = dict(existing) if existing else {}

    profile_number = profile_number or str(ex.get('profile_number') or '').strip().upper()
    drum_id = drum_id or str(ex.get('drum_id') or '').strip().upper()
    job_id = job_id or str(ex.get('job_id') or '').strip()
    if not lab_no and ex.get('lab_no'):
        lab_no = str(ex.get('lab_no')).strip().upper()

    def pick(key, default_val=''):
        if key in payload:
            val = payload.get(key)
            if val is not None:
                return str(val).strip()
        if ex.get(key) is not None and str(ex.get(key)).strip() != '':
            return str(ex.get(key)).strip()
        return default_val

    today_mdy = date.today().strftime('%m-%d-%y')
    manifest_number = pick('manifest_number', (q_row['manifest'] if q_row else None) or (inv_row['manifest'] if inv_row else '') or '')
    generator_name = pick('generator_name', (prof_row['generator'] if prof_row else '') or '')
    waste_description = pick('waste_description', (prof_row['waste_description'] if prof_row else '') or '')
    date_received = pick('date_received', (str(inv_row['import_date'])[:10] if inv_row and inv_row['import_date'] else '') or today_mdy)

    texture = pick('texture', (wvi_row['physical_description'] if wvi_row and wvi_row['physical_description'] else None) or (prof_row['physical_appearance'] if prof_row and prof_row['physical_appearance'] else 'Coarse'))
    color = pick('color', (wvi_row['color'] if wvi_row and wvi_row['color'] else None) or (prof_row['color'] if prof_row and prof_row['color'] else 'Gray'))
    ph_value = pick('ph_value', (f"{float(q_row['ph_result']):.2f}" if q_row and q_row['ph_result'] else ''))
    ph_dilution = pick('ph_dilution', '1:10')
    ph_temp_c = pick('ph_temp_c', '20.0')
    spec_gravity = pick('spec_gravity', '')
    total_sulfides_ppm = pick('total_sulfides_ppm', '-')
    reactive_sulfides_ppm = pick('reactive_sulfides_ppm', '-')
    voc_ppm = pick('voc_ppm', '')
    if voc_ppm == '<50':
        voc_ppm = ''
    voc_by = pick('voc_by', '')
    if voc_by in ('Taylor Pereira', 'TP'):
        voc_by = ''
    reviewed_by = pick('reviewed_by', '')
    if reviewed_by in ('Taylor Pereira', 'TP'):
        reviewed_by = ''
    reviewed_date = pick('reviewed_date', today_mdy)

    final_code = pick('final_code', (q_row['waste_code'] if q_row and q_row['waste_code'] else None) or (prof_row['win_code'] if prof_row and prof_row['win_code'] else 'LFBG'))
    cont_size = pick('cont_size', '55')
    cont_type = pick('cont_type', 'DM')
    chlorine_res = pick('chlorine_res', '-')
    btu_res = pick('btu_res', '-')
    cc_insp = pick('cc_insp', 'Pass')
    cyanide_res = pick('cyanide_res', '-')
    ign_res = pick('ign_res', '-')
    oxid_res = pick('oxid_res', '-')
    pcb_ppm = pick('pcb_ppm', '-')
    rad_res = pick('rad_res', '-')
    h2o_mix_res = pick('h2o_mix_res', '-')
    weight_lbs = pick('weight_lbs', str(inv_row['weight']) if inv_row and inv_row['weight'] is not None else '')
    screening_comments = pick('screening_comments', '')

    sampled_by = pick('sampled_by', '')
    sampled_date = pick('sampled_date', date_received)
    relinquished_by = pick('relinquished_by', '')
    relinquished_date = pick('relinquished_date', date_received)
    received_by = pick('received_by', voc_by or '')
    received_date = pick('received_date', today_mdy)
    test_cp1 = 1 if str(payload.get('test_cp1', ex.get('test_cp1', 1))) not in ('0', 'false', 'False') else 0
    test_voc = 1 if str(payload.get('test_voc', ex.get('test_voc', 1))) not in ('0', 'false', 'False') else 0
    test_fp = 1 if str(payload.get('test_fp', ex.get('test_fp', 1))) not in ('0', 'false', 'False') else 0
    test_other = pick('test_other', '')
    free_liquids = pick('free_liquids', 'NO')
    custody_notes = pick('custody_notes', '')

    if not lab_no:
        lab_no = pick('lab_no', (prof_row['lab_number'] if prof_row and prof_row['lab_number'] else ''))

    if existing:
        stamp_id = existing['id']
        conn.execute('''
            UPDATE cp1_lab_stamps
            SET profile_number = ?, lab_no = ?, drum_id = ?, job_id = ?, manifest_number = ?,
                generator_name = ?, waste_description = ?, date_received = ?,
                texture = ?, color = ?, ph_value = ?, ph_dilution = ?, ph_temp_c = ?,
                spec_gravity = ?, total_sulfides_ppm = ?, reactive_sulfides_ppm = ?,
                voc_ppm = ?, voc_by = ?, reviewed_by = ?, reviewed_date = ?,
                final_code = ?, cont_size = ?, cont_type = ?, chlorine_res = ?, btu_res = ?,
                cc_insp = ?, cyanide_res = ?, ign_res = ?, oxid_res = ?, pcb_ppm = ?,
                rad_res = ?, h2o_mix_res = ?, weight_lbs = ?, screening_comments = ?,
                sampled_by = ?, sampled_date = ?, relinquished_by = ?, relinquished_date = ?,
                received_by = ?, received_date = ?, test_cp1 = ?, test_voc = ?, test_fp = ?,
                test_other = ?, free_liquids = ?, custody_notes = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
        ''', (
            profile_number, lab_no, drum_id, job_id or ex.get('job_id') or '', manifest_number,
            generator_name, waste_description, date_received,
            texture, color, ph_value, ph_dilution, ph_temp_c,
            spec_gravity, total_sulfides_ppm, reactive_sulfides_ppm,
            voc_ppm, voc_by, reviewed_by, reviewed_date,
            final_code, cont_size, cont_type, chlorine_res, btu_res,
            cc_insp, cyanide_res, ign_res, oxid_res, pcb_ppm,
            rad_res, h2o_mix_res, weight_lbs, screening_comments,
            sampled_by, sampled_date, relinquished_by, relinquished_date,
            received_by, received_date, test_cp1, test_voc, test_fp,
            test_other, free_liquids, custody_notes,
            stamp_id
        ))
    else:
        cur = conn.execute('''
            INSERT INTO cp1_lab_stamps (
                profile_number, lab_no, drum_id, job_id, manifest_number,
                generator_name, waste_description, date_received,
                texture, color, ph_value, ph_dilution, ph_temp_c,
                spec_gravity, total_sulfides_ppm, reactive_sulfides_ppm,
                voc_ppm, voc_by, reviewed_by, reviewed_date,
                final_code, cont_size, cont_type, chlorine_res, btu_res,
                cc_insp, cyanide_res, ign_res, oxid_res, pcb_ppm,
                rad_res, h2o_mix_res, weight_lbs, screening_comments,
                sampled_by, sampled_date, relinquished_by, relinquished_date,
                received_by, received_date, test_cp1, test_voc, test_fp,
                test_other, free_liquids, custody_notes
            ) VALUES (
                ?, ?, ?, ?, ?,
                ?, ?, ?,
                ?, ?, ?, ?, ?,
                ?, ?, ?,
                ?, ?, ?, ?,
                ?, ?, ?, ?, ?,
                ?, ?, ?, ?, ?,
                ?, ?, ?, ?,
                ?, ?, ?, ?,
                ?, ?, ?, ?, ?,
                ?, ?, ?
            )
        ''', (
            profile_number, lab_no, drum_id, job_id, manifest_number,
            generator_name, waste_description, date_received,
            texture, color, ph_value, ph_dilution, ph_temp_c,
            spec_gravity, total_sulfides_ppm, reactive_sulfides_ppm,
            voc_ppm, voc_by, reviewed_by, reviewed_date,
            final_code, cont_size, cont_type, chlorine_res, btu_res,
            cc_insp, cyanide_res, ign_res, oxid_res, pcb_ppm,
            rad_res, h2o_mix_res, weight_lbs, screening_comments,
            sampled_by, sampled_date, relinquished_by, relinquished_date,
            received_by, received_date, test_cp1, test_voc, test_fp,
            test_other, free_liquids, custody_notes
        ))
        stamp_id = cur.lastrowid

    # Auto-Sync Lab No to Master Profile Registry & Waste Acceptance Log
    if profile_number and lab_no:
        conn.execute('''
            UPDATE profiles
            SET lab_number = ?
            WHERE TRIM(UPPER(profile_number)) = ?
        ''', (lab_no, profile_number))

        conn.execute('''
            UPDATE waste_acceptance_log
            SET cp1_lab_number = ?,
                last_updated = CURRENT_TIMESTAMP
            WHERE TRIM(UPPER(profile_number)) = ?
        ''', (lab_no, profile_number))

    saved_row = conn.execute('SELECT * FROM cp1_lab_stamps WHERE id = ?', (stamp_id,)).fetchone()
    return stamp_id, (dict(saved_row) if saved_row else {})


@chemist_bp.route('/api/chemist/save_cp1_stamp', methods=['POST'])
def api_chemist_save_cp1_stamp():
    data = request.get_json() or {}
    profile_number = str(data.get('profile_number') or '').strip().upper()
    drum_id = str(data.get('drum_id') or '').strip().upper()
    if not profile_number and not drum_id and not data.get('id'):
        return jsonify({'error': 'Profile Number or Drum ID is required'}), 400

    with closing(get_db_connection()) as conn:
        stamp_id, stamp_dict = _upsert_cp1_stamp(conn, data)
        # Also update drum_lab_queue notes if drum_db_id is passed
        drum_db_id = data.get('drum_db_id')
        lab_no = stamp_dict.get('lab_no') or ''
        if drum_db_id and lab_no:
            q_row = conn.execute('SELECT notes FROM drum_lab_queue WHERE id = ?', (drum_db_id,)).fetchone()
            if q_row:
                cur_notes = str(q_row['notes'] or '').strip()
                if f"CP1: {lab_no}" not in cur_notes.upper():
                    new_notes = f"CP1: {lab_no} | {cur_notes}".strip(' |')
                    conn.execute('UPDATE drum_lab_queue SET notes = ? WHERE id = ?', (new_notes, drum_db_id))
        conn.commit()

    return jsonify({
        'success': True,
        'stamp_id': stamp_id,
        'stamp': stamp_dict,
        'report_url': url_for('chemist_bp.cp1_stamp_report', stamp_id=stamp_id)
    })


def _build_cp1_report_context(conn, stamp_row):
    stamp = dict(stamp_row)
    prof_num = str(stamp.get('profile_number') or '').strip().upper()
    prof_row = conn.execute(
        'SELECT * FROM profiles WHERE TRIM(UPPER(profile_number)) = ?', (prof_num,)
    ).fetchone() if prof_num else None
    wvi_row = conn.execute(
        'SELECT * FROM profile_wvi WHERE TRIM(UPPER(profile)) = ?', (prof_num,)
    ).fetchone() if prof_num else None

    profile = dict(prof_row) if prof_row else {}
    wvi = dict(wvi_row) if wvi_row else {}

    # All stamps for this profile so user can switch between drums if multiple exist
    all_profile_stamps = [
        dict(r) for r in conn.execute(
            'SELECT id, drum_id, lab_no, reviewed_date FROM cp1_lab_stamps WHERE TRIM(UPPER(profile_number)) = ? ORDER BY id DESC',
            (prof_num,)
        ).fetchall()
    ] if prof_num else []

    return {
        'stamp': stamp,
        'profile': profile,
        'wvi': wvi,
        'all_profile_stamps': all_profile_stamps
    }


@chemist_bp.route('/chemist/cp1_report/<int:stamp_id>')
def cp1_stamp_report(stamp_id):
    with closing(get_db_connection()) as conn:
        stamp_row = conn.execute('SELECT * FROM cp1_lab_stamps WHERE id = ?', (stamp_id,)).fetchone()
        if not stamp_row:
            return "CP-1 Stamp Report not found", 404
        ctx = _build_cp1_report_context(conn, stamp_row)
    return render_template('cp1_stamp_report.html', **ctx)


@chemist_bp.route('/profile/<path:profile_number>/cp1_report')
def profile_cp1_report(profile_number):
    prof_clean = str(profile_number or '').strip().upper()
    with closing(get_db_connection()) as conn:
        stamp_row = conn.execute(
            'SELECT * FROM cp1_lab_stamps WHERE TRIM(UPPER(profile_number)) = ? ORDER BY id DESC LIMIT 1',
            (prof_clean,)
        ).fetchone()
        if not stamp_row:
            # Auto-initialize a draft CP-1 stamp from the profile + latest drum in queue
            q_row = conn.execute(
                'SELECT * FROM drum_lab_queue WHERE TRIM(UPPER(profile)) = ? ORDER BY id DESC LIMIT 1',
                (prof_clean,)
            ).fetchone()
            seed = {
                'profile_number': prof_clean,
                'drum_id': q_row['drum_id'] if q_row else '',
                'job_id': q_row['job_id'] if q_row else '',
                'manifest_number': q_row['manifest'] if q_row else ''
            }
            stamp_id, _ = _upsert_cp1_stamp(conn, seed)
            conn.commit()
            stamp_row = conn.execute('SELECT * FROM cp1_lab_stamps WHERE id = ?', (stamp_id,)).fetchone()
        ctx = _build_cp1_report_context(conn, stamp_row)
    return render_template('cp1_stamp_report.html', **ctx)


@chemist_bp.route('/api/chemist/cp1_report/<int:stamp_id>/update', methods=['POST'])
def api_cp1_report_update(stamp_id):
    data = request.get_json() or {}
    data['id'] = stamp_id
    with closing(get_db_connection()) as conn:
        existing = conn.execute('SELECT id FROM cp1_lab_stamps WHERE id = ?', (stamp_id,)).fetchone()
        if not existing:
            return jsonify({'error': 'Stamp not found'}), 404
        _, updated_stamp = _upsert_cp1_stamp(conn, data)
        conn.commit()
    return jsonify({'success': True, 'stamp': updated_stamp})


@chemist_bp.route('/chemist/cp1_report/<int:stamp_id>/excel')
def cp1_report_excel(stamp_id):
    import io
    from flask import send_file
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side

    with closing(get_db_connection()) as conn:
        stamp_row = conn.execute('SELECT * FROM cp1_lab_stamps WHERE id = ?', (stamp_id,)).fetchone()
        if not stamp_row:
            return "CP-1 Stamp not found", 404
        ctx = _build_cp1_report_context(conn, stamp_row)

    s = ctx['stamp']
    p = ctx['profile']
    w = ctx['wvi']

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "CP-1 Receiving Report"

    thin = Side(border_style="thin", color="333333")
    thick = Side(border_style="medium", color="111111")
    box_border = Border(left=thin, right=thin, top=thin, bottom=thin)
    stamp_border = Border(left=thick, right=thick, top=thick, bottom=thick)
    hdr_fill = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
    sub_fill = PatternFill(start_color="E2E8F0", end_color="E2E8F0", fill_type="solid")
    stamp_fill = PatternFill(start_color="F8FAFC", end_color="F8FAFC", fill_type="solid")
    hdr_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    bold_font = Font(name="Calibri", size=10, bold=True)
    mono_font = Font(name="Consolas", size=10, bold=True, color="0F172A")

    ws.merge_cells("A1:R1")
    ws["A1"] = f"CLEAN HARBORS BUTTONWILLOW — WASTE RECEIVING & CP-1 ANALYTICAL STAMP REPORT (Profile: {s.get('profile_number')})"
    ws["A1"].font = Font(name="Calibri", size=13, bold=True, color="FFFFFF")
    ws["A1"].fill = hdr_fill
    ws["A1"].alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 28

    # Header Metadata
    meta_rows = [
        ("Date Received:", s.get('date_received') or '', "Manifest No.:", s.get('manifest_number') or '', "Profile No.:", s.get('profile_number') or '', "CP-1 Lab No.:", s.get('lab_no') or ''),
        ("Generator:", s.get('generator_name') or p.get('generator') or '', "Description:", s.get('waste_description') or p.get('waste_description') or '', "WIN Code:", s.get('final_code') or p.get('win_code') or '', "Physical Form:", w.get('physical_description') or s.get('texture') or '')
    ]
    for r_idx, mrow in enumerate(meta_rows, start=3):
        for c_offset in range(0, 8, 2):
            lbl_cell = ws.cell(row=r_idx, column=c_offset*2 + 1, value=mrow[c_offset])
            val_cell = ws.cell(row=r_idx, column=c_offset*2 + 2, value=mrow[c_offset+1])
            lbl_cell.font = bold_font
            lbl_cell.fill = sub_fill
            val_cell.font = mono_font

    # Drum Screening Table (Row 6-7)
    headers = [
        "Drum No.", "Final Code", "Cont. Size", "Cont. Type", "Chl (+/-)", "BTU",
        "CC Insp", "CN (+/-)", "Ign (+/-)", "Oxid (+/-)", "PCB (ppm)", "pH",
        "Rad (+/-)", "Sulfide (+/-)", "Voc", "H2O Mix (+/-)", "Weight (LBS)", "Comments"
    ]
    values = [
        s.get('drum_id') or '', s.get('final_code') or '', s.get('cont_size') or '55', s.get('cont_type') or 'DM',
        s.get('chlorine_res') or '-', s.get('btu_res') or '-', s.get('cc_insp') or 'Pass', s.get('cyanide_res') or '-',
        s.get('ign_res') or '-', s.get('oxid_res') or '-', s.get('pcb_ppm') or '-', s.get('ph_value') or '',
        s.get('rad_res') or '-', s.get('reactive_sulfides_ppm') or '-', str(s.get('voc_ppm') or '').strip(),
        s.get('h2o_mix_res') or '-', s.get('weight_lbs') or '', s.get('screening_comments') or ''
    ]
    for col_i, h_text in enumerate(headers, start=1):
        c_hdr = ws.cell(row=6, column=col_i, value=h_text)
        c_hdr.font = hdr_font
        c_hdr.fill = hdr_fill
        c_hdr.alignment = Alignment(horizontal="center")
        c_hdr.border = box_border

        c_val = ws.cell(row=7, column=col_i, value=values[col_i-1])
        c_val.font = mono_font
        c_val.alignment = Alignment(horizontal="center")
        c_val.border = box_border

    # Left & Right Stamps (Rows 9-17)
    ws.merge_cells("A9:G9")
    ws["A9"] = "CHAIN OF CUSTODY STAMP (LEFT)"
    ws["A9"].font = hdr_font
    ws["A9"].fill = hdr_fill

    left_lines = [
        ("Sampled By:", s.get('sampled_by') or '', "Date:", s.get('sampled_date') or ''),
        ("Relinquished By:", s.get('relinquished_by') or '', "Date:", s.get('relinquished_date') or ''),
        ("Received By:", s.get('received_by') or '', "Date:", s.get('received_date') or ''),
        ("Tests Checked:", f"CP1: {'YES' if s.get('test_cp1') else 'NO'} | VOC: {'YES' if s.get('test_voc') else 'NO'} | FP: {'YES' if s.get('test_fp') else 'NO'}", "Free Liquids:", s.get('free_liquids') or 'NO'),
        ("Custody Notes:", s.get('custody_notes') or '', "", "")
    ]
    for idx_l, ll in enumerate(left_lines, start=10):
        ws.cell(row=idx_l, column=1, value=ll[0]).font = bold_font
        ws.cell(row=idx_l, column=2, value=ll[1]).font = mono_font
        ws.cell(row=idx_l, column=4, value=ll[2]).font = bold_font
        ws.cell(row=idx_l, column=5, value=ll[3]).font = mono_font
        for col_c in range(1, 8):
            ws.cell(row=idx_l, column=col_c).fill = stamp_fill
            ws.cell(row=idx_l, column=col_c).border = box_border

    ws.merge_cells("I9:P9")
    ws["I9"] = "CP-1 ANALYTICAL LAB STAMP (RIGHT)"
    ws["I9"].font = hdr_font
    ws["I9"].fill = hdr_fill

    right_lines = [
        ("Lab No:", s.get('lab_no') or '', "Desc (Drum ID):", s.get('drum_id') or ''),
        ("Texture:", s.get('texture') or '', "Color:", s.get('color') or ''),
        ("pH:", s.get('ph_value') or '', "Dilution / Temp:", f"Dil {s.get('ph_dilution') or '1:10'} @ {s.get('ph_temp_c') or '20.0'} °C"),
        ("Spec. Grav.:", f"{s.get('spec_gravity') or ''} g/cc", "", ""),
        ("T Sulfides:", f"{s.get('total_sulfides_ppm') or '-'} ppm.", "R Sulfides:", f"{s.get('reactive_sulfides_ppm') or '-'} ppm."),
        ("VOC:", f"{s.get('voc_ppm')} ppm. @ MDL" if s.get('voc_ppm') else "", "By:", s.get('voc_by') or ''),
        ("Reviewed By:", s.get('reviewed_by') or '', "Date:", s.get('reviewed_date') or '')
    ]
    for idx_r, rl in enumerate(right_lines, start=10):
        ws.cell(row=idx_r, column=9, value=rl[0]).font = bold_font
        ws.cell(row=idx_r, column=10, value=rl[1]).font = mono_font
        ws.cell(row=idx_r, column=12, value=rl[2]).font = bold_font
        ws.cell(row=idx_r, column=13, value=rl[3]).font = mono_font
        for col_c in range(9, 17):
            ws.cell(row=idx_r, column=col_c).fill = stamp_fill
            ws.cell(row=idx_r, column=col_c).border = stamp_border

    for col in ws.columns:
        col_letter = openpyxl.utils.get_column_letter(col[0].column)
        ws.column_dimensions[col_letter].width = 15

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)
    filename = f"CP1_Receiving_Report_{s.get('profile_number')}_{s.get('lab_no') or s.get('drum_id') or stamp_id}.xlsx"
    return send_file(
        output,
        as_attachment=True,
        download_name=filename,
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    )


# =========================================================================
# SECONDARY DRUM RECEIVING & AUTO-CODING REPORT ROUTES
# =========================================================================

@chemist_bp.route('/chemist/secondary_report/<path:job_id>')
def chemist_secondary_report(job_id):
    """Redirect legacy Secondary Tagging Report to the unified Drum Coding & WIN Entry Workbench."""
    if request.args.get('print') == 'yard':
        return redirect(url_for('approvals_bp.waste_acceptance_checklist', job_id=job_id, print='yard'))
    return redirect(url_for('approvals_bp.waste_acceptance_checklist', job_id=job_id))


@chemist_bp.route('/chemist/secondary_report/<path:job_id>/commit', methods=['POST'])
def chemist_secondary_report_commit(job_id):
    """Route legacy commit calls through the unified VPI-safe Drum Coding bridge."""
    from routes_approvals import apply_drum_coding_bridge

    data = request.get_json() or {}
    items = data.get('items') or []
    if not items:
        return jsonify({'error': 'No drum items provided'}), 400

    with closing(get_db_connection()) as conn:
        res = apply_drum_coding_bridge(
            conn,
            job_id=job_id,
            items=items,
            sync_unsampled=False,
            close_if_complete=False,
            committed_by='Chemist',
            legacy_tested_fallback=False,
        )
        conn.commit()
        socketio.emit('drum_update', {'job_id': job_id, 'action': 'secondary_report_committed'})

    return jsonify({
        'success': True,
        'job_id': job_id,
        'committed_count': len(items),
        'synced_drums': res['synced_drums'],
    })


@chemist_bp.route('/chemist/secondary_report/<path:job_id>/excel')
def chemist_secondary_report_excel(job_id):
    import io
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter

    with closing(get_db_connection()) as conn:
        rows = conn.execute('''
            SELECT q.*, 
                   p.win_code as p_win_code, p.generator as p_generator, p.waste_description as p_waste_description,
                   p.free_liquids as p_free_liquids, p.ph_range as p_ph_range, p.flash_point as p_flash_point,
                   p.dot_description as p_dot_description,
                   w.state_waste_codes as w_state_waste_codes, w.federal_waste_codes as w_federal_waste_codes,
                   w.treatment_information as w_treatment_info, w.notes_revisions as w_notes_revisions,
                   w.physical_description as w_physical_description, w.handling_instruction as w_handling_instruction,
                   w.free_liquids as w_free_liquids, w.generator_name as w_generator_name, w.waste_name as w_waste_name,
                   s.ph_value as stamp_ph, s.voc_ppm as stamp_voc_ppm, s.cont_size, s.cont_type, s.lab_no, s.final_code as stamp_final_code,
                   inv.weight as inv_weight
            FROM drum_lab_queue q
            LEFT JOIN profiles p ON p.rowid = (
                SELECT p2.rowid FROM profiles p2
                WHERE TRIM(UPPER(p2.profile_number)) = TRIM(UPPER(q.profile))
                ORDER BY COALESCE(p2.is_user_modified, 0) DESC, p2.rowid DESC
                LIMIT 1
            )
            LEFT JOIN profile_wvi w ON w.rowid = (
                SELECT w2.rowid FROM profile_wvi w2
                WHERE TRIM(UPPER(w2.profile)) = TRIM(UPPER(q.profile))
                ORDER BY w2.rowid DESC
                LIMIT 1
            )
            LEFT JOIN (
                SELECT * FROM cp1_lab_stamps 
                WHERE id IN (
                    SELECT MAX(id) FROM cp1_lab_stamps GROUP BY TRIM(UPPER(drum_id))
                )
            ) s ON TRIM(UPPER(q.drum_id)) = TRIM(UPPER(s.drum_id))
            LEFT JOIN (
                SELECT * FROM drum_inventory
                WHERE id IN (
                    SELECT MAX(id) FROM drum_inventory GROUP BY TRIM(UPPER(track_no))
                )
            ) inv ON TRIM(UPPER(q.drum_id)) = TRIM(UPPER(inv.track_no))
            WHERE q.job_id = ?
        ''', (job_id,)).fetchall()

    if not rows:
        flash(f"No drum records found for Job {job_id}", "warning")
        return redirect(url_for('chemist_bp.chemist_drums'))

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Secondary Drum Report"

    # Styling definitions
    title_fill = PatternFill(start_color="064E3B", end_color="064E3B", fill_type="solid")
    title_font = Font(name="Calibri", size=13, bold=True, color="FFFFFF")
    sub_font = Font(name="Calibri", size=10, italic=True, color="334155")
    hdr_fill = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
    hdr_font = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
    data_font = Font(name="Calibri", size=9)
    bold_data_font = Font(name="Calibri", size=9, bold=True)
    mono_font = Font(name="Consolas", size=9)
    thin_border_side = Side(style='thin', color='CBD5E1')
    cell_border = Border(left=thin_border_side, right=thin_border_side, top=thin_border_side, bottom=thin_border_side)

    # Title Banner (Row 1-2)
    ws.merge_cells("A1:U1")
    ws["A1"] = "CLEAN HARBORS BUTTONWILLOW (BL) - DRUM AUTO-CODING & SECONDARY RECEIVING REPORT"
    ws["A1"].font = title_font
    ws["A1"].fill = title_fill
    ws["A1"].alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 28

    manifest_val = rows[0]['manifest'] if rows and rows[0]['manifest'] else 'Multiple'
    ws.merge_cells("A2:U2")
    ws["A2"] = f"Job / Load ID: {job_id}   |   Manifest: {manifest_val}   |   Date Generated: {date.today().strftime('%m/%d/%Y')}   |   Clean Harbors Buttonwillow Lab Operations"
    ws["A2"].font = sub_font
    ws["A2"].alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[2].height = 18

    # Blank Row 3
    ws.row_dimensions[3].height = 6

    # Headers (Row 4)
    headers = [
        "Sample #",
        "Drum ID",
        "Manifest #",
        "Inbound Profile",
        "Generator Name",
        "Waste Description",
        "Container",
        "WCC Code",
        "CA State Code",
        "Lab pH",
        "Free Liquids",
        "Flashpoint",
        "VOC (ppm)",
        "Sulfide",
        "Cyanide",
        "Tag Code",
        "WIN Process Description",
        "Storage & Yard Directive",
        "Rule Triggered",
        "Override Reason",
        "Status"
    ]
    for col_idx, h_text in enumerate(headers, start=1):
        cell = ws.cell(row=4, column=col_idx, value=h_text)
        cell.fill = hdr_fill
        cell.font = hdr_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = cell_border
    ws.row_dimensions[4].height = 26

    # Data Rows (Row 5+)
    row_idx = 5
    for r in rows:
        d = dict(r)

        prof_dict = {
            'profile_number': d.get('profile'),
            'win_code': d.get('p_win_code'),
            'generator': d.get('p_generator'),
            'waste_description': d.get('p_waste_description'),
            'free_liquids': d.get('p_free_liquids'),
            'ph_range': d.get('p_ph_range'),
            'flash_point': d.get('p_flash_point'),
            'dot_description': d.get('p_dot_description')
        }
        wvi_dict = {
            'profile': d.get('profile'),
            'state_waste_codes': d.get('w_state_waste_codes'),
            'federal_waste_codes': d.get('w_federal_waste_codes'),
            'treatment_information': d.get('w_treatment_info'),
            'notes_revisions': d.get('w_notes_revisions'),
            'physical_description': d.get('w_physical_description'),
            'handling_instruction': d.get('w_handling_instruction'),
            'free_liquids': d.get('w_free_liquids'),
            'generator_name': d.get('w_generator_name'),
            'waste_name': d.get('w_waste_name')
        }
        stamp_dict = {
            'drum_id': d.get('drum_id'),
            'ph_value': d.get('stamp_ph'),
            'voc_ppm': d.get('stamp_voc_ppm'),
            'final_code': d.get('stamp_final_code'),
            'lab_no': d.get('lab_no')
        }

        has_liq = None
        fp_val = str(d.get('flashpoint') or '').upper()
        if 'LIQUID' in fp_val:
            has_liq = True
        elif 'SOLID' in fp_val:
            has_liq = False

        drum_eval_input = {
            'drum_id': d.get('drum_id'),
            'wcc': d.get('waste_code') or d.get('p_win_code') or d.get('stamp_final_code') or '',
            'ph': d.get('ph_result'),
            'has_free_liquids': has_liq,
            'flashpoint': d.get('flashpoint'),
            'voc_result': d.get('voc_result'),
            'sulfide': d.get('sulfide'),
            'cyanide': d.get('cyanide'),
            'notes': d.get('notes'),
            'status': d.get('status')
        }
        ev = evaluate_drum_coding(
            drum_eval_input,
            profile=prof_dict,
            wvi=wvi_dict,
            cp1_stamp=stamp_dict
        )

        eff_tag = d.get('final_tag_code') or d.get('auto_tag_code') or ev['tag_code']
        eff_proc = d.get('final_process_desc') or d.get('auto_process_desc') or ev['process_description']
        c_size = d.get('cont_size') or '55'
        c_type = d.get('cont_type') or 'DM'
        cont_str = f"{c_size}{c_type}"

        row_vals = [
            d.get('sample_num') or '',
            d.get('drum_id') or '',
            d.get('manifest') or '',
            d.get('profile') or '',
            d.get('p_generator') or d.get('w_generator_name') or '',
            d.get('p_waste_description') or d.get('w_waste_name') or '',
            cont_str,
            d.get('waste_code') or d.get('p_win_code') or '',
            d.get('w_state_waste_codes') or '',
            d.get('ph_result') if d.get('ph_result') is not None else (d.get('stamp_ph') or ''),
            'YES' if has_liq else ('NO' if has_liq is False else ''),
            d.get('flashpoint') or '',
            d.get('voc_result') if d.get('voc_result') is not None else (d.get('stamp_voc_ppm') or ''),
            d.get('sulfide') or 'Negative',
            d.get('cyanide') or 'No',
            eff_tag,
            eff_proc,
            ev.get('storage_directive') or '',
            ev.get('rule_id') or '',
            d.get('tag_override_reason') or '',
            d.get('coding_status') or 'DRAFT_CODED'
        ]

        for col_idx, val in enumerate(row_vals, start=1):
            cell = ws.cell(row=row_idx, column=col_idx, value=val)
            cell.border = cell_border
            if col_idx in (1, 2, 8, 16):
                cell.font = bold_data_font
                cell.alignment = Alignment(horizontal="center", vertical="center")
            elif col_idx in (7, 9, 10, 11, 12, 13, 14, 15, 19, 21):
                cell.font = data_font
                cell.alignment = Alignment(horizontal="center", vertical="center")
            else:
                cell.font = data_font
                cell.alignment = Alignment(horizontal="left", vertical="center")

        ws.row_dimensions[row_idx].height = 20
        row_idx += 1

    # Auto-adjust column widths
    for col in ws.columns:
        col_letter = get_column_letter(col[0].column)
        max_len = max(len(str(c.value or '')) for c in col)
        ws.column_dimensions[col_letter].width = max(max_len + 3, 11)

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)
    filename = f"Drum_Tagging_Secondary_Report_{job_id}.xlsx"
    return send_file(
        output,
        as_attachment=True,
        download_name=filename,
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    )


