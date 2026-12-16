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

_P_TS_SQL = "COALESCE(p.last_modified_epoch, CAST(strftime('%s', p.last_modified_date) AS REAL))"
_W_TS_SQL = "COALESCE(w.status_updated_epoch, CAST(strftime('%s', COALESCE(w.status_updated_at, w.last_updated)) AS REAL))"
_HUB_BEATS_WA_SQL = (
    f"(COALESCE(p.is_user_modified, 0) = 1 AND ("
    f"({_P_TS_SQL} IS NOT NULL AND ({_W_TS_SQL} IS NULL OR {_P_TS_SQL} >= {_W_TS_SQL})) "
    f"OR ({_P_TS_SQL} IS NULL AND p.status IN ('S', 'PENDING', 'UNDER REVIEW', 'NOT APPROVED', 'EXPIRED'))"
    f"))"
)

EFFECTIVE_PROFILE_STATUS_SQL = f"""CASE 
    WHEN {_HUB_BEATS_WA_SQL} THEN
        CASE
            WHEN TRIM(UPPER(COALESCE(p.status, ''))) IN ('A', 'ACTIVE', 'ACT', 'APPROVED') THEN 'ACTIVE'
            ELSE p.status
        END
    WHEN w.status IN ('Approved (Pending LAS)', 'Approved - Pending LAS', 'Pending LAS') THEN 'S'
    WHEN w.status IN ('Approved', 'Approved (Active)', 'Recertified', 'Complete', 'Released', 'ACTIVE') THEN 'ACTIVE'
    WHEN w.status IN ('Under Review', 'UNDER REVIEW', 'In Review') THEN 'UNDER REVIEW'
    WHEN w.status IN ('Expired', 'Needs Review', 'Rejected', 'INACTIVE') THEN 'INACTIVE'
    WHEN TRIM(UPPER(COALESCE(p.status, ''))) IN ('A', 'ACTIVE') THEN 'ACTIVE'
    ELSE p.status 
END"""

EFFECTIVE_EXPIRATION_DATE_SQL = (
    f"CASE WHEN {_HUB_BEATS_WA_SQL} THEN "
    f"COALESCE(NULLIF(NULLIF(TRIM(p.expiration_date), ''), 'No Date'), NULLIF(NULLIF(TRIM(w.expiration_date), ''), 'No Date'), p.expiration_date) "
    f"ELSE COALESCE(NULLIF(NULLIF(TRIM(w.expiration_date), ''), 'No Date'), p.expiration_date) END"
)

WA_ACTIVE_STATUSES = {'Approved', 'Approved (Active)', 'Recertified', 'Complete', 'Released', 'ACTIVE'}
WA_PENDING_LAS_STATUSES = {'Approved (Pending LAS)', 'Approved - Pending LAS', 'Pending LAS'}
WA_UNDER_REVIEW_STATUSES = {'Under Review', 'UNDER REVIEW', 'In Review'}
WA_HOLD_STATUSES = {'Expired', 'Needs Review', 'Rejected', 'INACTIVE'}


def _hub_profile_beats_wa_log(p_dict, wa_dict):
    """Return True when Hub-edited profile record is newer than or outranks WA log."""
    if not p_dict or not p_dict.get('is_user_modified'):
        return False
    if not wa_dict:
        return True
    from database import parse_timestamp_epoch
    p_ts = parse_timestamp_epoch(p_dict.get('last_modified_epoch') or p_dict.get('last_modified_date'))
    wa_ts = parse_timestamp_epoch(
        wa_dict.get('status_updated_epoch')
        or wa_dict.get('status_updated_at')
        or wa_dict.get('last_updated')
    )
    if p_ts is not None:
        return wa_ts is None or p_ts >= wa_ts
    return str(p_dict.get('status') or '').strip().upper() in ('S', 'PENDING', 'UNDER REVIEW', 'NOT APPROVED', 'EXPIRED')


def resolve_effective_profile_state(p_dict, wa_dict=None):
    """Resolve effective (status, expiration_date) matching schedule board precedence."""
    p_dict = dict(p_dict) if p_dict else {}
    wa_dict = dict(wa_dict) if wa_dict else {}

    raw_p_status = str(p_dict.get('status') or '').strip()
    p_upper = raw_p_status.upper()
    wa_status = str(wa_dict.get('status') or '').strip() if wa_dict else ''
    wa_exp = str(wa_dict.get('expiration_date') or '').strip() if wa_dict else ''
    p_exp = str(p_dict.get('expiration_date') or '').strip()

    if _hub_profile_beats_wa_log(p_dict, wa_dict):
        if p_upper in ('A', 'ACTIVE', 'ACT', 'APPROVED'):
            effective_status = 'ACTIVE'
        else:
            effective_status = p_upper or raw_p_status
        if p_exp and p_exp.lower() not in ('no date', 'none', 'null', 'nan'):
            effective_exp = p_exp
        elif wa_exp and wa_exp.lower() not in ('no date', 'none', 'null', 'nan'):
            effective_exp = wa_exp
        else:
            effective_exp = p_exp
        return effective_status, effective_exp

    if wa_status in WA_PENDING_LAS_STATUSES:
        effective_status = 'S'
    elif wa_status in WA_ACTIVE_STATUSES:
        effective_status = 'ACTIVE'
    elif wa_status in WA_UNDER_REVIEW_STATUSES:
        effective_status = 'UNDER REVIEW'
    elif wa_status in WA_HOLD_STATUSES:
        effective_status = 'EXPIRED' if wa_status == 'Expired' else 'INACTIVE'
    elif p_upper in ('A', 'ACTIVE'):
        effective_status = 'ACTIVE'
    else:
        effective_status = raw_p_status

    if wa_exp and wa_exp.lower() not in ('no date', 'none', 'null', 'nan'):
        effective_exp = wa_exp
    else:
        effective_exp = p_exp

    return effective_status, effective_exp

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
    """Parse pH minimum and maximum floats from a text string (e.g. '7.0 to 12.4', '<= 2', '>= 12.5', '7 (NEUTRAL)')."""
    if not ph_range:
        return None, None

    ph_str = str(ph_range).strip().upper()
    if "7 (NEUTRAL)" in ph_str or ph_str == "7" or "7 NEUTRAL" in ph_str:
        return 4.0, 10.0

    # Handle explicit range first (e.g. '2.0 - 12.0', '4 to 10')
    m = re.findall(r'(\d+\.?\d*)', ph_str)
    if len(m) >= 2:
        try:
            return float(m[0]), float(m[1])
        except (ValueError, TypeError):
            pass

    if len(m) == 1:
        try:
            val = float(m[0])
            if re.search(r'(?:<=|≤|<|UNDER|BELOW)\s*\.?\d', ph_str):
                return 0.0, min(14.0, val)
            if re.search(r'(?:>=|≥|>|OVER|ABOVE)\s*\.?\d', ph_str):
                return max(0.0, val), 14.0
            return val, val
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


def clean_wvi_sulfide_spec(*raw_cells, notes_text=None):
    """Parse raw sulfide cell(s) and WVI notes into a clean canonical WVI sulfide string."""
    parts = []
    for cell in raw_cells:
        if cell is None:
            continue
        try:
            if isinstance(cell, float) and math.isnan(cell):
                continue
        except TypeError:
            pass
        text = str(cell).replace('*', ' ').strip()
        text = re.sub(r'\s+', ' ', text).strip()
        if not text or text.upper() in ('NAN', 'NONE', 'NULL'):
            continue
        parts.append(text)

    if notes_text:
        notes_up = str(notes_text).upper()
        if 'SULFIDE' in notes_up and 'NO QUANT' in notes_up:
            return 'No Quant Required'

    joined = ' '.join(parts).strip()
    if not joined:
        return None

    up = joined.upper()
    if up in ('N/A', 'NA', '-', '--', 'NOT REQUIRED', 'NR'):
        return None
    if 'NO QUANT' in up:
        return 'No Quant Required'
    if any(k in up for k in ('QUANT REQUIRED', 'QUANT. REQUIRED', 'QUANTIFY', 'REQUIRES TESTING')):
        return 'Quant Required'

    has_neg = bool(re.search(r'\b(NEG|NEGATIVE|NO|NONE|ND)\b', up)) or ('<0.1' in up)
    has_pos = bool(re.search(r'\b(POS|POSITIVE|YES)\b', up))
    if has_neg and has_pos:
        return 'Neg or Pos'
    if has_pos:
        return 'Positive'
    if has_neg:
        return 'Negative'
    return joined


def normalize_profile_sulfide_choice(val):
    """Map any WVI or profile sulfide value to one of the 5 Workspace select options, or None."""
    if val is None:
        return None
    s = str(val).strip()
    if not s or s == '---':
        return None
    up = s.upper()
    if up == 'NOT SPECIFIED':
        return 'Not Specified'
    if 'NO QUANT' in up:
        return 'No Quant Required'
    if 'QUANT' in up or 'REQUIRES TESTING' in up:
        return 'Quant Required'
    if 'NEG' in up and 'POS' in up:
        return 'No Quant Required'
    if up in ('YES', 'POS', 'POSITIVE') or 'POSITIVE' in up:
        return 'Yes'
    if up in ('NO', 'NEG', 'NEGATIVE', 'NONE', 'ND', '<0.1') or 'NEGATIVE' in up:
        return 'No'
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

    p_row = conn.execute(
        'SELECT * FROM profiles WHERE TRIM(UPPER(profile_number)) = ? '
        'ORDER BY COALESCE(is_user_modified, 0) DESC, rowid DESC LIMIT 1',
        (clean_profile,)
    ).fetchone()
    w_row = conn.execute('SELECT * FROM profile_wvi WHERE TRIM(UPPER(profile)) = ?', (clean_profile,)).fetchone()
    wa_row = conn.execute('''
        SELECT id, expiration_date, status, assigned_to, notes, date_added, last_updated,
               status_updated_at, status_updated_epoch, cp1_lab_number 
        FROM waste_acceptance_log 
        WHERE TRIM(UPPER(profile_number)) = ? AND COALESCE(is_archived, 0) = 0
        ORDER BY id DESC LIMIT 1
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

    # 1. Effective status & expiration date (shared timestamp-aware resolver)
    status_val, exp_date = resolve_effective_profile_state(p_dict, wa_dict)
    if not status_val:
        status_val = p_dict.get('status') or 'ACTIVE'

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
        color_val = p_dict.get('color') or w_dict.get('color') or w_dict.get('w_color') or ''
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
        color_val = w_dict.get('color') or w_dict.get('w_color') or p_dict.get('color') or ''
        voc_val = p_dict.get('voc_percentage')
        ph_range_val = p_dict.get('ph_range')

    # Sulfide
    if is_user_mod:
        sulfide_val = (
            p_dict.get('sulfide')
            or normalize_profile_sulfide_choice(w_dict.get('sulfides'))
            or w_dict.get('sulfides')
            or ''
        )
    elif w_dict.get('filename'):
        sulfide_val = normalize_profile_sulfide_choice(w_dict.get('sulfides')) or 'Not Specified'
    else:
        sulfide_val = p_dict.get('sulfide') or ''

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

    p_notes = p_dict.get('notes_revisions')
    w_notes = w_dict.get('notes_revisions')
    if is_user_mod and p_notes is not None:
        resolved_notes = p_notes
    else:
        resolved_notes = p_notes if (p_notes and str(p_notes).strip()) else (w_notes or '')

    merged_result = {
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
        'notes_revisions': resolved_notes,
        'wvi_notes_revisions': w_notes or '',
        'comments': p_dict.get('comments') or '',
        'shipping_container_type': p_dict.get('shipping_container_type') or 'Containerized',
        'wa_status': wa_dict.get('status'),
        'drum_wvi_text': p_dict.get('drum_wvi_text') or '',
        'drum_wvi_template_key': p_dict.get('drum_wvi_template_key') or '',
        'drum_wvi_winweb_synced': int(p_dict.get('drum_wvi_winweb_synced') or 0),
        'drum_wvi_synced_at': p_dict.get('drum_wvi_synced_at') or '',
        'drum_wvi_special_flags': p_dict.get('drum_wvi_special_flags') or '',
    }
    try:
        from drum_wvi_templates import recommend_drum_wvi_template, resolve_profile_drum_wvi
        merged_result['recommended_drum_wvi_template'] = recommend_drum_wvi_template(merged_result)
        merged_result['resolved_drum_wvi'] = resolve_profile_drum_wvi(merged_result)
    except Exception:
        merged_result['recommended_drum_wvi_template'] = 'nrs_cbp_ph7_neutral'
        merged_result['resolved_drum_wvi'] = None
    return merged_result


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
    
    # Query local SQLite first; only trigger Excel/WVI ensure_profile_exists when missing
    profile = conn.execute(
        'SELECT * FROM profiles WHERE TRIM(UPPER(profile_number)) = ? '
        'ORDER BY COALESCE(is_user_modified, 0) DESC, rowid DESC LIMIT 1',
        (clean_profile,)
    ).fetchone()
    if profile is None:
        from database import ensure_profile_exists
        ensure_profile_exists(conn, clean_profile, commit=False)
        profile = conn.execute(
            'SELECT * FROM profiles WHERE TRIM(UPPER(profile_number)) = ? '
            'ORDER BY COALESCE(is_user_modified, 0) DESC, rowid DESC LIMIT 1',
            (clean_profile,)
        ).fetchone()
    wa_entry = conn.execute('''
        SELECT status, expiration_date, last_updated, status_updated_at, status_updated_epoch
        FROM waste_acceptance_log 
        WHERE TRIM(UPPER(profile_number)) = ? AND COALESCE(is_archived, 0) = 0
        ORDER BY id DESC LIMIT 1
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

    # Evaluate LAS profile status against the target received_date
    is_las_profile = False
    is_asbestos = False

    if profile or wa_entry:
        from schedule_utils import _parse_iso_or_flex_date, resolve_las_evaluation_date

        p_dict = dict(profile) if profile else {}
        wa_dict = dict(wa_entry) if wa_entry else {}
        win_code = str(p_dict.get('win_code', '')).strip().upper()
        if 'CNIA' in win_code or 'CNIA' in clean_profile:
            is_asbestos = True

        effective_status, effective_exp = resolve_effective_profile_state(p_dict, wa_dict)
        raw_exp = str(effective_exp or '').strip().lower()
        clean_exp = re.sub(r'[^a-z0-9]', '', raw_exp)
        prof_status = str(effective_status or '').strip().upper()
        eval_date = resolve_las_evaluation_date(reference_date=received_date)
        exp_date = _parse_iso_or_flex_date(raw_exp)

        if prof_status in ['INACTIVE', 'EXPIRED', 'REJECTED', 'PENDING', 'S', 'NEEDS REVIEW', 'UNDER REVIEW', 'IN REVIEW', 'NOT APPROVED', 'RECERTIFICATION', 'EXP']:
            is_las_profile = True
        elif exp_date is not None and exp_date < eval_date:
            is_las_profile = True
        elif clean_exp in ['nodate', '', 'blank']:
            if prof_status.startswith('A') or 'HISTORICAL' in prof_status or prof_status == 'ACTIVE':
                is_las_profile = False
            else:
                is_las_profile = True
        else:
            is_las_profile = False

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


def evaluate_profile_las_for_dates(
    conn,
    profile_number,
    target_dates=None,
    routing_code='',
    special_notes='',
    voc_level='',
    profile_row=None,
    wa_row=None,
):
    """Evaluate effective status, expiration, and date-specific LAS triggers for a profile."""
    from schedule_utils import calculate_las_tags, _parse_iso_or_flex_date

    clean_prof = str(profile_number or '').strip().upper()
    today_str = date.today().isoformat()
    clean_dates = [str(d).strip() for d in (target_dates or []) if str(d).strip()]
    if not clean_dates:
        clean_dates = [today_str]

    if profile_row is None and clean_prof:
        profile_row = conn.execute(
            'SELECT * FROM profiles WHERE TRIM(UPPER(profile_number)) = ? '
            'ORDER BY COALESCE(is_user_modified, 0) DESC, rowid DESC LIMIT 1',
            (clean_prof,),
        ).fetchone()
    if wa_row is None and clean_prof:
        wa_row = conn.execute(
            'SELECT id, status, expiration_date, last_updated, status_updated_at, status_updated_epoch '
            'FROM waste_acceptance_log '
            'WHERE TRIM(UPPER(profile_number)) = ? AND COALESCE(is_archived, 0) = 0 '
            'ORDER BY id DESC LIMIT 1',
            (clean_prof,),
        ).fetchone()

    p_dict = dict(profile_row) if profile_row else {}
    wa_dict = dict(wa_row) if wa_row else {}

    eff_status, eff_exp = resolve_effective_profile_state(p_dict, wa_dict)
    eff_win = str(routing_code or p_dict.get('win_code') or '').strip().upper()
    eff_notes = str(special_notes or p_dict.get('special_instructions') or '').strip().upper()

    eval_load = {
        'profile_number': clean_prof,
        'routing_code': eff_win,
        'special_notes': eff_notes,
        'special_handling': p_dict.get('special_handling') or '',
        'profile_status': eff_status,
        'expiration_date': eff_exp,
        'voc_level': str(voc_level or '').strip().upper(),
        'profile_voc_percentage': p_dict.get('voc_percentage'),
    }

    tags_today = calculate_las_tags(eval_load, reference_date=today_str)
    tags_by_date = {}
    tag_order = ['LAS RECERT', 'LAS VOC', 'LAS']
    seen_tags = set()
    future_recert_dates = []
    las_dates = []

    for d_str in clean_dates:
        d_tags = calculate_las_tags(eval_load, reference_date=d_str)
        tags_by_date[d_str] = d_tags
        if d_tags:
            las_dates.append(d_str)
            seen_tags.update(d_tags)
        if 'LAS RECERT' in d_tags and 'LAS RECERT' not in tags_today:
            future_recert_dates.append(d_str)

    all_tags = [t for t in tag_order if t in seen_tags]
    exp_parsed = _parse_iso_or_flex_date(eff_exp)
    first_date_tags = tags_by_date.get(clean_dates[0], tags_today)

    display_status = eff_status or 'ACTIVE'
    if 'LAS RECERT' in first_date_tags:
        display_status = 'EXPIRED'
    elif display_status == 'S':
        display_status = 'PENDING LAS'

    warning_message = ''
    if clean_prof != 'BLCBPNONEB' and all_tags:
        exp_disp = eff_exp if eff_exp else 'No Date'
        if future_recert_dates and not tags_today:
            warning_message = (
                f"FUTURE LAS RECERT TRIGGER: Profile expires {exp_disp} (active today), "
                f"but will be EXPIRED on scheduled date(s): {', '.join(future_recert_dates)}."
            )
        elif 'LAS RECERT' in all_tags:
            if future_recert_dates:
                warning_message = (
                    f"LAS RECERT REQUIRED ({', '.join(all_tags)}): Profile expires {exp_disp} "
                    f"and will be EXPIRED by {', '.join(future_recert_dates)}."
                )
            else:
                warning_message = (
                    f"LAS RECERT REQUIRED ({', '.join(all_tags)}): Profile is EXPIRED "
                    f"(Exp: {exp_disp}) and requires recertification / LAS sampling."
                )
        else:
            exp_note = f", Exp: {exp_disp}" if eff_exp else ""
            warning_message = (
                f"LAS TRIGGER ({', '.join(all_tags)}): Status {display_status}{exp_note} "
                f"— Load will flag as LAS on the schedule and scale."
            )

    return {
        'profile_number': clean_prof,
        'found': bool(profile_row or wa_row),
        'raw_status': str(p_dict.get('status') or '').strip().upper(),
        'effective_status': eff_status,
        'display_status': display_status,
        'expiration_date': eff_exp,
        'is_expired_today': 'LAS RECERT' in tags_today,
        'is_las_today': len(tags_today) > 0,
        'tags_today': tags_today,
        'is_las': len(all_tags) > 0,
        'tags': all_tags,
        'first_date_tags': first_date_tags,
        'las_by_date': tags_by_date,
        'las_dates': las_dates,
        'future_recert_dates': future_recert_dates,
        'exp_iso': exp_parsed.isoformat() if exp_parsed else '',
        'warning_message': warning_message,
    }


# -------------------------------------------------------------
# 5. SULFIDE STATISTICAL SUITE
# -------------------------------------------------------------

def _lookup_t_90(df):
    """Return one-sided 90% confidence Student-t value for any df >= 1 (with linear interpolation)."""
    df_int = max(1, int(df))
    if df_int in T_TABLE_90_CONFIDENCE:
        return T_TABLE_90_CONFIDENCE[df_int]
    if df_int > 120:
        return 1.282
    keys = sorted(T_TABLE_90_CONFIDENCE.keys())
    lower = max(k for k in keys if k < df_int)
    upper = min(k for k in keys if k > df_int)
    frac = (df_int - lower) / float(upper - lower)
    return round(T_TABLE_90_CONFIDENCE[lower] + frac * (T_TABLE_90_CONFIDENCE[upper] - T_TABLE_90_CONFIDENCE[lower]), 3)


REACTIVE_SULFIDE_TRIGGER_PPM = 500.0
REACTIVE_SULFIDE_LIMIT_PPM = 500.0


def calculate_sulfide_summary_stats(logs):
    """Compute 90% confidence interval statistics for sulfide test results.

    Aggregates total and reactive sulfide samples from individual log entries
    (or legacy bulk JSON arrays). Calculates mean, sample standard deviation,
    and upper 90% CI bound using a one-sided t-test:

        CI_90 = mean + (s * t_{df, 0.90})

    Reactive sulfide testing is required whenever total sulfide >= 500.0 mg/kg.
    Approval requires n >= 5 samples, no missing required reactive measurements,
    and reactive sulfide CI_90 <= 500.0 mg/kg.
    """
    tot_samples = []
    react_samples = []
    missing_reactive_count = 0
    
    for l in logs:
        t_val_item = l.get('total_sulfide')
        r_val_item = l.get('reactive_sulfide')
        
        if t_val_item is not None and str(t_val_item).strip() != '':
            tot_parsed = None
            try:
                tot_parsed = float(t_val_item)
                tot_samples.append(tot_parsed)
            except (ValueError, TypeError):
                pass
            has_react_val = False
            if r_val_item is not None and str(r_val_item).strip() != '':
                try:
                    react_samples.append(float(r_val_item))
                    has_react_val = True
                except (ValueError, TypeError):
                    pass
            if tot_parsed is not None and tot_parsed >= REACTIVE_SULFIDE_TRIGGER_PPM and not has_react_val:
                missing_reactive_count += 1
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
            'reactive_n': 0, 'reactive_df': 0, 'reactive_t_value': 1.638,
            'total_sulfide': {'mean': 0.0, 'stddev': 0.0, 'ci90': 0.0},
            'reactive_sulfide': {'mean': 0.0, 'stddev': 0.0, 'ci90': 0.0},
            'reactive_pass': False,
            'reactive_trigger_ppm': REACTIVE_SULFIDE_TRIGGER_PPM,
            'missing_reactive_count': 0,
            'approval_status': 'AWAITING_DATA',
            'tests_remaining': 5
        }
        
    df = max(1, n - 1)
    t_val = _lookup_t_90(df)
    react_n = len(react_samples)
    react_df = max(1, react_n - 1) if react_n > 0 else 0
    react_t_val = _lookup_t_90(react_df) if react_n > 0 else 1.638
    
    def calc(samples):
        cnt = len(samples)
        if cnt == 0:
            return 0.0, 0.0, 0.0
        mean = sum(samples) / float(cnt)
        stddev = math.sqrt(sum((x - mean)**2 for x in samples) / float(cnt - 1)) if cnt > 1 else 0.0
        sample_t = _lookup_t_90(max(1, cnt - 1))
        ci90 = mean + (stddev * sample_t)
        return round(mean, 2), round(stddev, 2), round(ci90, 2)
        
    tot_mean, tot_stddev, tot_ci90 = calc(tot_samples)
    react_mean, react_stddev, react_ci90 = calc(react_samples)
    
    is_approved = (
        (n >= 5)
        and (missing_reactive_count == 0)
        and (len(react_samples) == 0 or react_ci90 <= REACTIVE_SULFIDE_LIMIT_PPM)
    )
    reactive_pass = 1 if is_approved else 0
    if is_approved:
        approval_status = "APPROVED"
    elif n < 5:
        approval_status = "IN_PROGRESS"
    elif missing_reactive_count > 0:
        approval_status = "MISSING_REACTIVE"
    else:
        approval_status = "FAILED"
    tests_remaining = max(0, 5 - n)
    
    return {
        'n': n,
        'df': df,
        't_value': t_val,
        'reactive_n': react_n,
        'reactive_df': react_df,
        'reactive_t_value': react_t_val,
        'total_sulfide': {'mean': tot_mean, 'stddev': tot_stddev, 'ci90': tot_ci90},
        'reactive_sulfide': {'mean': react_mean, 'stddev': react_stddev, 'ci90': react_ci90},
        'reactive_pass': bool(reactive_pass),
        'reactive_trigger_ppm': REACTIVE_SULFIDE_TRIGGER_PPM,
        'missing_reactive_count': missing_reactive_count,
        'approval_status': approval_status,
        'tests_remaining': tests_remaining
    }


# -------------------------------------------------------------
# 6. BULK SEEDING FROM EXCEL (SUNSET TRANSITION HELPER)
# -------------------------------------------------------------

def seed_missing_profiles_from_excel(conn, excel_path=None):
    """Seed missing profiles from MASTERPROFILE.xlsx into SQLite.

    Ensures legacy Excel profiles are populated into the database using the same
    timestamp and per-row Excel baseline resolution rules as ensure_profile_exists,
    so Hub modifications are preserved unless MASTERPROFILE.xlsx was genuinely
    updated more recently on a specific profile row.
    """
    import os
    import shared_state
    from database import (
        _load_excel_dataframe,
        normalize_profile_code,
        parse_excel_profile_row,
        promote_pending_las_log_on_active,
        resolve_profile_sync_state,
    )

    excel_path = excel_path or (shared_state.get_master_excel_path() if hasattr(shared_state, 'get_master_excel_path') else shared_state.MASTER_EXCEL_PATH)
    if not excel_path or not os.path.exists(excel_path):
        return {'success': False, 'error': 'Master Profile Excel file not found.'}

    try:
        df = _load_excel_dataframe(excel_path).copy()
    except Exception as e:
        return {'success': False, 'error': f"Failed to read Excel: {e}"}

    prof_col = next((c for c in df.columns if str(c).strip().upper() in ['PROFILE #', 'PROFILE_NUMBER', 'PROFILE', 'PROFILE NUMBER']), None)
    if not prof_col:
        return {'success': False, 'error': 'Profile column not found in Excel.'}

    df = df.dropna(subset=[prof_col])
    df['_NORM_PROF_'] = df[prof_col].map(normalize_profile_code)
    df = df[(df['_NORM_PROF_'] != '') & (df['_NORM_PROF_'] != 'NAN')]
    if 'STATUS' in df.columns:
        df['_XL_ACTIVE_'] = df['STATUS'].astype(str).str.strip().str.upper().isin(['A', 'ACTIVE']).astype(int)
        df = df.sort_values('_XL_ACTIVE_', kind='mergesort')
    df = df.drop_duplicates(subset=['_NORM_PROF_'], keep='last')

    existing_rows = conn.execute(
        "SELECT * FROM profiles ORDER BY COALESCE(is_user_modified, 0) DESC, rowid DESC"
    ).fetchall()
    existing_map = {}
    for r in existing_rows:
        key = normalize_profile_code(r['profile_number'])
        if key not in existing_map:
            existing_map[key] = r

    wa_rows = conn.execute(
        "SELECT id, profile_number, status, expiration_date, cp1_lab_number, last_updated, status_updated_at, status_updated_epoch "
        "FROM waste_acceptance_log WHERE COALESCE(is_archived, 0) = 0 ORDER BY id ASC"
    ).fetchall()
    wa_map = {normalize_profile_code(r['profile_number']): r for r in wa_rows}

    excel_mtime = os.path.getmtime(excel_path)
    col_map = {str(c).strip().upper(): c for c in df.columns}
    seeded_count = 0
    updated_unmodified_count = 0
    skipped_user_modified = 0

    meta_updates = []
    full_updates = []
    inserts = []

    for row_data in df.to_dict('records'):
        prof_num = row_data.get('_NORM_PROF_')
        if not prof_num:
            continue

        excel_fields = parse_excel_profile_row(row_data, col_map, prof_num)
        existing_row = existing_map.get(prof_num)
        wa_row = wa_map.get(prof_num)

        resolved = resolve_profile_sync_state(
            existing_row,
            excel_fields,
            excel_mtime,
            wa_override=wa_row,
            force_overwrite_user=False,
        )
        if resolved['promote_pending_las']:
            promote_pending_las_log_on_active(conn, prof_num, expiration_date=resolved['exp_date'])

        if existing_row is not None:
            if resolved['action'] == 'preserve_hub':
                stored_status = existing_row['last_excel_status'] if 'last_excel_status' in existing_row.keys() else None
                stored_exp = existing_row['last_excel_exp_date'] if 'last_excel_exp_date' in existing_row.keys() else None
                if (
                    existing_row['last_synced_mtime'] != excel_mtime
                    or stored_status != resolved['next_excel_status']
                    or stored_exp != resolved['next_excel_exp_date']
                ):
                    meta_updates.append((excel_mtime, resolved['next_excel_status'], resolved['next_excel_exp_date'], prof_num))
                skipped_user_modified += 1
            else:
                full_updates.append((
                    resolved['generator'], resolved['status_val'], resolved['exp_date'],
                    resolved['waste_name'], resolved['voc_percentage'], resolved['win_code'],
                    excel_mtime, resolved['epa_id'], resolved['lab_number'], resolved['haz'],
                    resolved['rcra'], resolved['comments'], resolved['container_type'],
                    resolved['next_is_user_modified'], resolved['next_last_modified_date'],
                    resolved['next_last_modified_epoch'], resolved['next_excel_status'],
                    resolved['next_excel_exp_date'], prof_num
                ))
                updated_unmodified_count += 1
        else:
            inserts.append((
                prof_num, resolved['generator'], resolved['status_val'], resolved['exp_date'],
                resolved['waste_name'], resolved['voc_percentage'], resolved['win_code'], excel_mtime,
                resolved['epa_id'], resolved['lab_number'], resolved['haz'], resolved['rcra'],
                resolved['comments'], resolved['container_type'],
                resolved['next_excel_status'], resolved['next_excel_exp_date']
            ))
            seeded_count += 1
            existing_map[prof_num] = None

    if meta_updates:
        conn.executemany('''
            UPDATE profiles
            SET last_synced_mtime = ?, last_excel_status = ?, last_excel_exp_date = ?
            WHERE TRIM(UPPER(profile_number)) = ?
        ''', meta_updates)
    if full_updates:
        conn.executemany('''
            UPDATE profiles 
            SET generator = ?, status = ?, expiration_date = ?, 
                waste_description = ?, voc_percentage = ?, win_code = ?,
                last_synced_mtime = ?, epa_id = ?, lab_number = ?, haz = ?, rcra = ?, comments = ?,
                shipping_container_type = ?, is_user_modified = ?,
                last_modified_date = ?, last_modified_epoch = ?,
                last_excel_status = ?, last_excel_exp_date = ?
            WHERE TRIM(UPPER(profile_number)) = ?
        ''', full_updates)
    if inserts:
        conn.executemany('''
            INSERT INTO profiles (
                profile_number, generator, status, expiration_date, 
                waste_description, voc_percentage, win_code, last_synced_mtime, epa_id,
                lab_number, haz, rcra, comments, shipping_container_type, is_user_modified,
                last_excel_status, last_excel_exp_date
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
        ''', inserts)

    conn.commit()
    return {
        'success': True,
        'seeded_count': seeded_count,
        'updated_unmodified_count': updated_unmodified_count,
        'skipped_user_modified': skipped_user_modified,
        'total_excel_profiles': len(df)
    }
