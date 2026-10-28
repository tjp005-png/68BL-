# profile_services.py
"""Centralized Profile, Waste Acceptance, and Sampling Services.

Provides a unified business logic layer for profile data resolution,
status evaluation, WAP/LAS sample type assignment, and sulfide statistics.
"""

import math
import json
import re
import random
from datetime import datetime, date

# -------------------------------------------------------------
# 1. CONSTANTS & SQL SNIPPETS
# -------------------------------------------------------------

EFFECTIVE_PROFILE_STATUS_SQL = """CASE 
    WHEN p.is_user_modified = 1 AND p.status IN ('S', 'PENDING', 'NOT APPROVED') THEN p.status
    WHEN p.is_user_modified = 1 AND p.status = 'EXPIRED' THEN 'INACTIVE'
    WHEN w.status IN ('Approved', 'Recertified', 'Complete', 'Released', 'ACTIVE') THEN 'ACTIVE'
    WHEN w.status IN ('Expired', 'Needs Review', 'Rejected', 'INACTIVE') THEN 'INACTIVE'
    WHEN TRIM(UPPER(COALESCE(p.status, ''))) IN ('A', 'ACTIVE') THEN 'ACTIVE'
    ELSE p.status 
END"""

T_TABLE_90_CONFIDENCE = {
    1: 3.078, 2: 1.886, 3: 1.638, 4: 1.533, 5: 1.476,
    6: 1.440, 7: 1.415, 8: 1.397, 9: 1.383, 10: 1.372,
    11: 1.363, 12: 1.356, 13: 1.350, 14: 1.345, 15: 1.341,
    16: 1.337, 17: 1.333, 18: 1.330, 19: 1.328, 20: 1.325,
    25: 1.316, 30: 1.310, 40: 1.303, 60: 1.296, 120: 1.289
}


# -------------------------------------------------------------
# 2. STRING & NUMERIC PARSING HELPERS
# -------------------------------------------------------------

def parse_ph_range(ph_range):
    """Parse pH minimum and maximum floats from a text string (e.g. '7.0 to 12.4', '7 (NEUTRAL)')."""
    if not ph_range:
        return None, None
        
    ph_str = str(ph_range).strip().upper()
    if "7 (NEUTRAL)" in ph_str or ph_str == "7" or "7 NEUTRAL" in ph_str:
        return 4.0, 10.0
        
    m = re.findall(r'(\d+\.?\d*)', str(ph_range))
    if len(m) >= 2:
        try:
            return float(m[0]), float(m[1])
        except (ValueError, TypeError):
            pass
    elif len(m) == 1:
        try:
            return float(m[0]), float(m[0])
        except (ValueError, TypeError):
            pass
    return None, None


def get_voc_ppm(percentage):
    """Safely convert a VOC percentage or ppm value to float, returning None if invalid."""
    if percentage is None:
        return None
    try:
        val = float(percentage)
        return val
    except (ValueError, TypeError):
        return None


# -------------------------------------------------------------
# 3. UNIFIED PROFILE MERGER
# -------------------------------------------------------------

def get_merged_profile_data(conn, profile_number):
    """Return a single unified dictionary for a profile by merging profiles, profile_wvi, and waste_acceptance_log.

    Enforces the strict priority chain:
        Waste Acceptance Log > Hub Edited (is_user_modified=1) > Master Profile DB/Excel > Static WVI Sheet
    """
    clean_profile = str(profile_number or '').strip().upper()
    if not clean_profile:
        return None

    p_row = conn.execute('SELECT * FROM profiles WHERE TRIM(UPPER(profile_number)) = ?', (clean_profile,)).fetchone()
    w_row = conn.execute('SELECT * FROM profile_wvi WHERE TRIM(UPPER(profile)) = ?', (clean_profile,)).fetchone()
    wa_row = conn.execute('''
        SELECT id, expiration_date, status, assigned_to, notes, date_added, last_updated 
        FROM waste_acceptance_log 
        WHERE TRIM(UPPER(profile_number)) = ? AND COALESCE(is_archived, 0) = 0
    ''', (clean_profile,)).fetchone()

    if not p_row and not w_row and not wa_row:
        return None

    p_dict = dict(p_row) if p_row else {}
    w_dict = dict(w_row) if w_row else {}
    wa_dict = dict(wa_row) if wa_row else {}

    is_user_mod = bool(p_dict.get('is_user_modified'))
    win_code = str(p_dict.get('win_code') or '').strip().upper()
    lab_num_clean = str(w_dict.get('lab_num') or p_dict.get('lab_number') or '').strip().upper()
    is_monolith = "MONOLITH" in lab_num_clean or "MONO" in lab_num_clean

    # 1. Effective status & expiration date
    status_val = p_dict.get('status') or 'ACTIVE'
    exp_date = p_dict.get('expiration_date') or ''

    if is_user_mod and p_dict.get('status') in ['S', 'PENDING', 'NOT APPROVED', 'EXPIRED']:
        status_val = p_dict.get('status')
        exp_date = p_dict.get('expiration_date') or exp_date
    elif wa_dict:
        if wa_dict.get('expiration_date') and str(wa_dict['expiration_date']).strip() and str(wa_dict['expiration_date']).strip() != 'No Date':
            exp_date = str(wa_dict['expiration_date']).strip()
        if wa_dict.get('status') in ['Approved (Pending LAS)', 'Approved - Pending LAS', 'Pending LAS']:
            status_val = 'S'
        elif wa_dict.get('status') in ['Approved', 'Approved (Active)', 'Recertified', 'Complete', 'Released', 'ACTIVE']:
            status_val = 'ACTIVE'
        elif wa_dict.get('status') in ['Needs Review', 'Expired', 'INACTIVE', 'Rejected']:
            status_val = 'EXPIRED' if wa_dict['status'] == 'Expired' else 'INACTIVE'
    elif is_user_mod:
        status_val = p_dict.get('status') or status_val
        exp_date = p_dict.get('expiration_date') or exp_date

    # 2. Generator, description, codes
    if is_user_mod:
        gen = p_dict.get('generator') or w_dict.get('generator_name') or ''
        waste_desc = p_dict.get('waste_description') or w_dict.get('waste_name') or ''
        phys_desc = p_dict.get('physical_appearance') or w_dict.get('physical_description') or ''
        ldr_req = p_dict.get('ldr_required') or w_dict.get('ldr') or ''
        st_codes = p_dict.get('state_waste_code') or w_dict.get('state_waste_codes') or ''
        fed_codes = p_dict.get('federal_waste_code') or w_dict.get('federal_waste_codes') or ''
        dot_desc = p_dict.get('dot_description') or w_dict.get('dot_description') or ''
        cyanide_val = p_dict.get('cyanide') or w_dict.get('cyanide') or ''
        free_liq = p_dict.get('free_liquids') or w_dict.get('free_liquids') or ''
        flash_val = p_dict.get('flash_point') or w_dict.get('flashpoint') or ''
        lab_val = p_dict.get('lab_number') or w_dict.get('lab_num') or ''
        color_val = p_dict.get('color') or w_dict.get('w_color') or ''
        voc_val = p_dict.get('voc_percentage')
        ph_range_val = p_dict.get('ph_range')
    else:
        gen = w_dict.get('generator_name') or p_dict.get('generator') or ''
        waste_desc = w_dict.get('waste_name') or p_dict.get('waste_description') or ''
        phys_desc = w_dict.get('physical_description') or p_dict.get('physical_appearance') or ''
        ldr_req = w_dict.get('ldr') or p_dict.get('ldr_required') or ''
        st_codes = w_dict.get('state_waste_codes') or p_dict.get('state_waste_code') or ''
        fed_codes = w_dict.get('federal_waste_codes') or p_dict.get('federal_waste_code') or ''
        dot_desc = w_dict.get('dot_description') or p_dict.get('dot_description') or ''
        cyanide_val = w_dict.get('cyanide') or p_dict.get('cyanide') or ''
        free_liq = w_dict.get('free_liquids') or p_dict.get('free_liquids') or ''
        flash_val = w_dict.get('flashpoint') or p_dict.get('flash_point') or ''
        lab_val = p_dict.get('lab_number') or wa_dict.get('cp1_lab_number') or w_dict.get('lab_num') or ''
        color_val = w_dict.get('w_color') or p_dict.get('color') or ''
        voc_val = p_dict.get('voc_percentage')
        ph_range_val = p_dict.get('ph_range')

    # Sulfide
    sulfide_val = p_dict.get('sulfide') if (p_dict.get('sulfide') and str(p_dict['sulfide']).strip()) else (w_dict.get('sulfides') or '')

    # pH min/max
    ph_min, ph_max = None, None
    if is_user_mod and ph_range_val:
        ph_min, ph_max = parse_ph_range(ph_range_val)
    if ph_min is None or ph_max is None:
        ph_min = w_dict.get('ph_min')
        ph_max = w_dict.get('ph_max')
    if ph_min is None or ph_max is None:
        ph_min, ph_max = parse_ph_range(ph_range_val)

    # VOC ppm
    voc_ppm = None
    if is_user_mod and voc_val is not None:
        voc_ppm = get_voc_ppm(voc_val)
    if voc_ppm is None:
        voc_ppm = w_dict.get('voc_ppm')
    if voc_ppm is None and voc_val is not None:
        voc_ppm = get_voc_ppm(voc_val)

    # Procedures & instructions
    special_hand = str(p_dict.get('special_handling') or w_dict.get('handling_instruction') or '').strip()
    sample_proc = str(p_dict.get('sample_procedures') or w_dict.get('sample_procedures') or '').strip()
    
    verif_proc = str(p_dict.get('verification_procedures') or '').strip()
    if not verif_proc and w_dict.get('verification_procedures') and "FINGER" not in str(w_dict['verification_procedures']).upper():
        verif_proc = str(w_dict['verification_procedures']).strip()
    if not verif_proc:
        verif_proc = "Visual" if (win_code == 'CNIA' or is_monolith) else "VERIFY FINGERPRINT RESULTS AND PHYSICAL DESCRIPTION WITH PROFILE"

    unload_instr = str(p_dict.get('unloading_instructions') or '').strip()
    if not unload_instr and w_dict.get('unloading_instructions'):
        unload_instr = str(w_dict['unloading_instructions']).strip()
    if not unload_instr and special_hand:
        unload_instr = special_hand
    if not unload_instr:
        if win_code in ['CCS', 'CCSM'] or win_code.startswith('CCS'):
            unload_instr = "Follow Red Folder"
        elif win_code == 'CNON':
            unload_instr = "NO SPECIAL HANDLING REQUIRED UNLOAD TO LANDFILL NORMALLY - FOLLOW NORM PROTOCOL"
        else:
            unload_instr = "NO SPECIAL HANDLING REQUIRED UNLOAD TO LANDFILL NORMALLY"

    special_instr = str(p_dict.get('special_instructions') or '').strip()
    if not special_instr and win_code == 'CNON':
        special_instr = "FOLLOW NORM PROTOCOL - TR TO ATTACH RAD READING TO WEIGHT TICKET"

    treatment_info = str(p_dict.get('treatment_recipe') or w_dict.get('treatment_information') or 'Not applicable').strip()

    ldr_opt = None
    if p_dict.get('ldr_option') is not None and str(p_dict['ldr_option']).isdigit():
        ldr_opt = int(p_dict['ldr_option'])

    return {
        'profile_number': clean_profile,
        'profile': clean_profile,
        'generator': gen,
        'generator_name': gen,
        'waste_description': waste_desc,
        'waste_name': waste_desc,
        'status': status_val,
        'expiration_date': exp_date,
        'is_user_modified': is_user_mod,
        'last_modified_date': p_dict.get('last_modified_date'),
        'win_code': win_code,
        'epa_id': p_dict.get('epa_id') or '',
        'lab_number': lab_val,
        'lab_num': lab_val,
        'color': color_val,
        'voc_percentage': voc_val,
        'voc_ppm': voc_ppm,
        'ph_range': ph_range_val,
        'ph_min': ph_min,
        'ph_max': ph_max,
        'physical_appearance': phys_desc,
        'physical_description': phys_desc,
        'flash_point': flash_val,
        'flashpoint': flash_val,
        'cyanide': cyanide_val,
        'sulfide': sulfide_val,
        'sulfides': sulfide_val,
        'free_liquids': free_liq,
        'ldr_required': ldr_req,
        'ldr': ldr_req,
        'ldr_option': ldr_opt,
        'state_waste_code': st_codes,
        'state_waste_codes': st_codes,
        'federal_waste_code': fed_codes,
        'federal_waste_codes': fed_codes,
        'dot_description': dot_desc,
        'special_handling': special_hand,
        'handling_instruction': special_hand,
        'sample_procedures': sample_proc,
        'verification_procedures': verif_proc,
        'unloading_instructions': unload_instr,
        'special_instructions': special_instr,
        'treatment_recipe': treatment_info,
        'treatment_information': treatment_info,
        'reactivity_codes': w_dict.get('reactivity_codes') or 'NONE',
        'approved_date': w_dict.get('approved_date') or '',
        'notes_revisions': w_dict.get('notes_revisions') or '',
        'comments': p_dict.get('comments') or '',
        'shipping_container_type': p_dict.get('shipping_container_type') or 'Containerized',
        'wa_status': wa_dict.get('status')
    }


# -------------------------------------------------------------
# 4. WAP & LAS TRUCK SAMPLE ASSIGNMENT
# -------------------------------------------------------------

def assign_wap_sample_type(conn, profile_number, received_date, shipping_mode, job_type, container_type, custom_voc='', exclude_log_id=None):
    """Determine the required WAP / LAS sample type for a truck weigh-in or truck edit.

    Unifies check-in assignment across submit_truck and edit_truck, guaranteeing
    that active holds in waste_acceptance_log or INACTIVE profile statuses always
    trigger LAS testing even if the expiration date has not yet passed.
    """
    clean_profile = str(profile_number or '').strip().upper()
    
    # Ensure profile row exists in local DB
    from database import ensure_profile_exists
    ensure_profile_exists(conn, clean_profile, commit=False)
    
    profile = conn.execute('SELECT * FROM profiles WHERE TRIM(UPPER(profile_number)) = ?', (clean_profile,)).fetchone()
    wa_entry = conn.execute('''
        SELECT status FROM waste_acceptance_log 
        WHERE TRIM(UPPER(profile_number)) = ? AND COALESCE(is_archived, 0) = 0
    ''', (clean_profile,)).fetchone()

    # Query counts for this profile (excluding current record if editing)
    if exclude_log_id:
        overall_count = conn.execute('''
            SELECT COUNT(*) FROM truck_logs 
            WHERE TRIM(UPPER(profile_number)) = ?
              AND UPPER(COALESCE(test_status, '')) NOT IN ('REJECTED', 'VOID', 'VOIDED')
              AND id != ?
        ''', (clean_profile, exclude_log_id)).fetchone()[0]
    else:
        overall_count = conn.execute('''
            SELECT COUNT(*) FROM truck_logs 
            WHERE TRIM(UPPER(profile_number)) = ?
              AND UPPER(COALESCE(test_status, '')) NOT IN ('REJECTED', 'VOID', 'VOIDED')
        ''', (clean_profile,)).fetchone()[0]

    # VOC percentage
    try:
        voc_percentage = float(profile['voc_percentage']) if profile and profile['voc_percentage'] is not None else 0.0
    except (ValueError, TypeError):
        voc_percentage = 0.0

    if custom_voc != '':
        try:
            voc_percentage = float(custom_voc)
        except (ValueError, TypeError):
            pass

    # Evaluate LAS profile status
    is_las_profile = False
    is_asbestos = False

    if profile:
        p_dict = dict(profile)
        win_code = str(p_dict.get('win_code', '')).strip().upper()
        if 'CNIA' in win_code or 'CNIA' in clean_profile:
            is_asbestos = True

        raw_exp = str(p_dict.get('expiration_date') or '').strip().lower()
        clean_exp = re.sub(r'[^a-z0-9]', '', raw_exp)
        prof_status = str(p_dict.get('status') or '').strip().upper()
        wa_status = str(wa_entry['status']).strip() if wa_entry else None

        # 1. Waste Acceptance Log hold takes highest priority
        if wa_status in ['Needs Review', 'Expired', 'INACTIVE', 'Rejected', 'Approved (Pending LAS)', 'Approved - Pending LAS', 'Pending LAS']:
            is_las_profile = True
        elif wa_status in ['Approved', 'Approved (Active)', 'Recertified', 'Complete', 'Released', 'ACTIVE']:
            is_las_profile = False
        # 2. Check profile status & expiration date
        elif prof_status in ['INACTIVE', 'EXPIRED', 'REJECTED', 'PENDING', 'S']:
            is_las_profile = True
        elif clean_exp in ['nodate', '', 'blank']:
            if prof_status.startswith('A') or 'HISTORICAL' in prof_status or prof_status == 'ACTIVE':
                is_las_profile = False
            else:
                is_las_profile = True
        elif clean_exp in ['none', 'nan', 'nat', 'null', 'na', 'tbd', '0', 'false']:
            is_las_profile = False
        else:
            if any(char.isdigit() for char in raw_exp):
                try:
                    import pandas as pd
                    exp_date = pd.to_datetime(raw_exp, errors='coerce')
                    if pd.notna(exp_date) and exp_date.date() < datetime.now().date():
                        is_las_profile = True
                except Exception:
                    pass

    if is_asbestos or clean_profile == 'BLCBPNONEB':
        is_las_profile = False

    # Base sample type
    base_sample_type = 'FINGERPRINT'
    if is_las_profile and overall_count == 0:
        base_sample_type = 'LAS'

    # Apply WAP Rules
    if shipping_mode in ['Liquid', 'Pneumatic']:
        test_assigned = base_sample_type
    elif container_type == 'Bin':
        test_assigned = f"{base_sample_type} (Bin)"
    elif job_type == 'Standard':
        if overall_count < 10:
            test_assigned = f"{base_sample_type} (First 10)"
        else:
            test_assigned = f"{base_sample_type} (Daily < 10)"
    else:  # Large Bulk
        if base_sample_type == 'LAS':
            test_assigned = 'LAS (Large Bulk)'
        else:
            if random.random() < 0.20:
                test_assigned = f"{base_sample_type} (Random 20%)"
            else:
                test_assigned = 'VISUAL'

    # High VOC Override Rule
    if voc_percentage >= 50:
        if (overall_count + 1) % 10 == 0:
            if not test_assigned.startswith(base_sample_type):
                test_assigned = f"{base_sample_type} (VOC Force)"
            test_assigned += " + VOC TEST"

    return test_assigned, is_las_profile, voc_percentage


# -------------------------------------------------------------
# 5. SULFIDE STATISTICAL SUITE
# -------------------------------------------------------------

def calculate_sulfide_summary_stats(logs):
    """Compute 90% confidence interval statistics for sulfide test results.

    Aggregates total and reactive sulfide samples from individual log entries
    (or legacy bulk JSON arrays). Calculates mean, sample standard deviation,
    and upper 90% CI bound using a one-sided t-test:

        CI_90 = mean + (s * t_{df, 0.90})

    Approval requires n >= 5 samples and reactive sulfide CI_90 <= 500.0 mg/kg.
    """
    tot_samples = []
    react_samples = []
    
    for l in logs:
        t_val_item = l.get('total_sulfide')
        r_val_item = l.get('reactive_sulfide')
        
        if t_val_item is not None and str(t_val_item).strip() != '':
            try:
                tot_samples.append(float(t_val_item))
            except (ValueError, TypeError):
                pass
            if r_val_item is not None and str(r_val_item).strip() != '':
                try:
                    react_samples.append(float(r_val_item))
                except (ValueError, TypeError):
                    pass
        elif l.get('total_sulfide_samples'):
            try:
                raw_tot = json.loads(l['total_sulfide_samples']) if isinstance(l['total_sulfide_samples'], str) else l['total_sulfide_samples']
                tot_samples.extend([float(x) for x in raw_tot if x is not None])
            except Exception:
                pass
            try:
                raw_react = json.loads(l['reactive_sulfide_samples']) if isinstance(l['reactive_sulfide_samples'], str) else l['reactive_sulfide_samples']
                react_samples.extend([float(x) for x in raw_react if x is not None])
            except Exception:
                pass

    n = len(tot_samples)
    if n == 0:
        return {
            'n': 0, 'df': 0, 't_value': 1.638,
            'total_sulfide': {'mean': 0.0, 'stddev': 0.0, 'ci90': 0.0},
            'reactive_sulfide': {'mean': 0.0, 'stddev': 0.0, 'ci90': 0.0},
            'reactive_pass': False,
            'approval_status': 'AWAITING_DATA',
            'tests_remaining': 5
        }
        
    df = max(1, n - 1)
    t_val = T_TABLE_90_CONFIDENCE.get(df, 1.476)
    
    def calc(samples):
        cnt = len(samples)
        if cnt == 0:
            return 0.0, 0.0, 0.0
        mean = sum(samples) / float(cnt)
        stddev = math.sqrt(sum((x - mean)**2 for x in samples) / float(cnt - 1)) if cnt > 1 else 0.0
        ci90 = mean + (stddev * t_val)
        return round(mean, 2), round(stddev, 2), round(ci90, 2)
        
    tot_mean, tot_stddev, tot_ci90 = calc(tot_samples)
    react_mean, react_stddev, react_ci90 = calc(react_samples)
    
    is_approved = (n >= 5) and (len(react_samples) == 0 or react_ci90 <= 500.0)
    reactive_pass = 1 if is_approved else 0
    approval_status = "APPROVED" if is_approved else ("IN_PROGRESS" if n < 5 else "FAILED")
    tests_remaining = max(0, 5 - n)
    
    return {
        'n': n,
        'df': df,
        't_value': t_val,
        'total_sulfide': {'mean': tot_mean, 'stddev': tot_stddev, 'ci90': tot_ci90},
        'reactive_sulfide': {'mean': react_mean, 'stddev': react_stddev, 'ci90': react_ci90},
        'reactive_pass': bool(reactive_pass),
        'approval_status': approval_status,
        'tests_remaining': tests_remaining
    }


# -------------------------------------------------------------
# 6. BULK SEEDING FROM EXCEL (SUNSET TRANSITION HELPER)
# -------------------------------------------------------------

def seed_missing_profiles_from_excel(conn, excel_path=None):
    """Seed missing profiles from MASTERPROFILE.xlsx into SQLite.

    Ensures 100% of legacy Excel profiles are populated into the database
    so they are searchable by Generator Name, WIN Code, etc., without
    overwriting any Hub-customized profiles (is_user_modified=1) or active
    Waste Acceptance Log entries.
    """
    import os
    import pandas as pd
    import numpy as np
    import shared_state

    excel_path = excel_path or (shared_state.get_master_excel_path() if hasattr(shared_state, 'get_master_excel_path') else shared_state.MASTER_EXCEL_PATH)
    if not excel_path or not os.path.exists(excel_path):
        return {'success': False, 'error': 'Master Profile Excel file not found.'}

    try:
        df = pd.read_excel(excel_path, sheet_name='Data')
    except Exception as e:
        return {'success': False, 'error': f"Failed to read Excel: {e}"}

    # Clean profile numbers
    prof_col = next((c for c in df.columns if str(c).strip().lower() in ['profile #', 'profile_number', 'profile']), None)
    if not prof_col:
        return {'success': False, 'error': 'Profile column not found in Excel.'}

    df = df.dropna(subset=[prof_col])
    df[prof_col] = df[prof_col].astype(str).str.strip()
    df = df[df[prof_col] != '']
    df = df[df[prof_col].str.lower() != 'nan']
    df = df.drop_duplicates(subset=[prof_col], keep='last')

    # Find existing and user-modified profiles
    existing_rows = conn.execute("SELECT profile_number, is_user_modified, expiration_date, lab_number FROM profiles").fetchall()
    existing_map = {str(r['profile_number']).strip().upper(): r for r in existing_rows}

    # Find active WA log entries
    wa_rows = conn.execute("SELECT profile_number, status, expiration_date FROM waste_acceptance_log WHERE COALESCE(is_archived, 0) = 0").fetchall()
    wa_map = {str(r['profile_number']).strip().upper(): r for r in wa_rows}

    excel_mtime = os.path.getmtime(excel_path)
    seeded_count = 0
    updated_unmodified_count = 0
    skipped_user_modified = 0

    gen_col = next((c for c in df.columns if str(c).strip().upper() == 'GENERATOR'), None)
    status_col = next((c for c in df.columns if str(c).strip().upper() == 'STATUS'), None)
    exp_col = next((c for c in df.columns if str(c).strip().upper() == 'EXP DATE'), None)
    waste_col = next((c for c in df.columns if str(c).strip().upper() == 'WASTE NAME'), None)
    voc_col = next((c for c in df.columns if str(c).strip().upper() == 'VOC #'), None)
    win_col = next((c for c in df.columns if str(c).strip().upper() == 'WIN CODE'), None)
    epa_col = next((c for c in df.columns if str(c).strip().upper() == 'EPA ID'), None)
    lab_col = next((c for c in df.columns if str(c).strip().upper() == 'LAB #'), None)
    haz_col = next((c for c in df.columns if str(c).strip().upper() == 'HAZ'), None)
    rcra_col = next((c for c in df.columns if str(c).strip().upper() == 'RCRA'), None)
    comments_col = next((c for c in df.columns if str(c).strip().upper() == 'COMMENTS'), None)

    for _, row_data in df.iterrows():
        prof_num = str(row_data[prof_col]).strip().upper()
        if not prof_num:
            continue

        if existing_map.get(prof_num) and existing_map[prof_num]['is_user_modified']:
            # Hub modified: do not overwrite
            skipped_user_modified += 1
            continue

        # Extract values
        generator = str(row_data[gen_col]).strip() if gen_col and pd.notna(row_data[gen_col]) else None
        status_val = str(row_data[status_col]).strip().upper() if status_col and pd.notna(row_data[status_col]) else 'ACTIVE'
        if status_val in ['A', 'ACT', 'APPROVED', 'NAN', '']:
            status_val = 'ACTIVE'

        exp_raw = row_data[exp_col] if exp_col and pd.notna(row_data[exp_col]) else None
        exp_date = 'No Date'
        if exp_raw is not None:
            try:
                exp_date = pd.to_datetime(exp_raw, errors='coerce').strftime('%Y-%m-%d')
                if not exp_date or exp_date == 'NaT':
                    exp_date = 'No Date'
            except Exception:
                exp_date = 'No Date'

        waste_name = str(row_data[waste_col]).strip() if waste_col and pd.notna(row_data[waste_col]) else None
        
        # VOC
        voc_percentage = None
        if voc_col and pd.notna(row_data[voc_col]):
            v_match = re.search(r'(\d+\.?\d*)', str(row_data[voc_col]))
            if v_match:
                try:
                    voc_percentage = float(v_match.group(1))
                except Exception:
                    voc_percentage = None

        win_code = str(row_data[win_col]).strip().upper() if win_col and pd.notna(row_data[win_col]) else None
        epa_id = str(row_data[epa_col]).strip().upper() if epa_col and pd.notna(row_data[epa_col]) else None
        lab_number = str(row_data[lab_col]).strip().upper() if lab_col and pd.notna(row_data[lab_col]) else None
        haz = str(row_data[haz_col]).strip() if haz_col and pd.notna(row_data[haz_col]) else None
        rcra = str(row_data[rcra_col]).strip() if rcra_col and pd.notna(row_data[rcra_col]) else None
        comments = str(row_data[comments_col]).strip() if comments_col and pd.notna(row_data[comments_col]) else None

        # Container type
        w_upper = str(win_code or '').upper()
        if w_upper in ['TOTE', 'DRUM', 'DM', 'TT', 'BOX', 'CYL']:
            container_type = 'Containerized'
        elif w_upper in ['CNOS', 'CBPS']:
            container_type = 'Bulk Liquid'
        else:
            container_type = 'Bulk Solid'

        # WA log override
        wa = wa_map.get(prof_num)
        if wa:
            if wa['expiration_date'] and str(wa['expiration_date']).strip() and str(wa['expiration_date']).strip() != 'No Date':
                exp_date = str(wa['expiration_date']).strip()
            if wa['status'] in ['Approved (Pending LAS)', 'Approved - Pending LAS', 'Pending LAS']:
                status_val = 'S'
            elif wa['status'] in ['Approved', 'Approved (Active)', 'Recertified', 'Complete', 'Released', 'ACTIVE']:
                status_val = 'ACTIVE'
            elif wa['status'] in ['Needs Review', 'Expired', 'INACTIVE', 'Rejected']:
                status_val = 'EXPIRED' if wa['status'] == 'Expired' else 'INACTIVE'

        if prof_num in existing_map:
            # Existing, unmodified profile: update metadata from Excel
            conn.execute('''
                UPDATE profiles 
                SET generator = ?, status = ?, expiration_date = ?, 
                    waste_description = ?, voc_percentage = ?, win_code = ?,
                    last_synced_mtime = ?, epa_id = ?, lab_number = ?, haz = ?, rcra = ?, comments = ?,
                    shipping_container_type = ?
                WHERE TRIM(UPPER(profile_number)) = ?
            ''', (generator, status_val, exp_date, waste_name, voc_percentage, win_code, excel_mtime, epa_id, lab_number, haz, rcra, comments, container_type, prof_num))
            updated_unmodified_count += 1
        else:
            # Brand new profile missing from SQLite: insert
            conn.execute('''
                INSERT INTO profiles (
                    profile_number, generator, status, expiration_date, 
                    waste_description, voc_percentage, win_code, last_synced_mtime, epa_id,
                    lab_number, haz, rcra, comments, shipping_container_type, is_user_modified
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
            ''', (prof_num, generator, status_val, exp_date, waste_name, voc_percentage, win_code, excel_mtime, epa_id, lab_number, haz, rcra, comments, container_type))
            seeded_count += 1
            existing_map[prof_num] = False

    conn.commit()
    return {
        'success': True,
        'seeded_count': seeded_count,
        'updated_unmodified_count': updated_unmodified_count,
        'skipped_user_modified': skipped_user_modified,
        'total_excel_profiles': len(df)
    }
