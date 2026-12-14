# schedule_utils.py
import re
import pandas as pd
from datetime import datetime, date


def _parse_iso_or_flex_date(val):
    """Parse a date, datetime, or date string into datetime.date, or return None."""
    if val is None or val == '':
        return None
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    raw = str(val).strip()
    clean = re.sub(r'[^a-z0-9]', '', raw.lower())
    if clean in ['nodate', '', 'blank', 'none', 'nan', 'nat', 'null', 'na', 'tbd', '0', 'false']:
        return None
    if not any(ch.isdigit() for ch in raw):
        return None
    try:
        parsed = pd.to_datetime(raw, errors='coerce')
        if pd.notna(parsed):
            return parsed.date()
    except Exception:
        pass
    return None


def resolve_las_evaluation_date(reference_date=None, load=None):
    """Return the effective date used to evaluate profile expiration for LAS triggers.

    Compares against max(today, target_date), where target_date is read from
    reference_date or load['schedule_date'] / load['date_received']. That way
    scheduling or printing a future day's schedule immediately flags LAS RECERT
    when a profile expires before that scheduled date.
    """
    today_d = datetime.now().date()
    ref_candidate = reference_date
    if ref_candidate is None and hasattr(load, 'get'):
        ref_candidate = load.get('schedule_date') or load.get('date_received')
    target_d = _parse_iso_or_flex_date(ref_candidate)
    if target_d and target_d > today_d:
        return target_d
    return today_d


def calculate_las_tags(load, reference_date=None):
    """
    Determines applicable LAS tag badges for a load as of reference_date / schedule_date:
    - 'LAS RECERT': Profile expiration date has passed by the evaluation date or status is EXPIRED
    - 'LAS VOC': VOC value is TBD
    - 'LAS': Standard LAS trigger (inactive status, explicit LAS note/handling, CNIA requirement)
    """
    tags = []
    
    profile_num = str(load.get('profile_number', '')).strip().upper()
    # 1. IMMEDIATE EXEMPTION: BLCBPNONEB is NEVER LAS
    if profile_num == 'BLCBPNONEB':
        return tags

    win_code = str(load.get('routing_code', '')).strip().upper()
    notes = str(load.get('special_notes', '')).strip().upper()
    special_handling = str(load.get('special_handling', '')).strip().upper()
    prof_status = str(load.get('profile_status', '')).strip().upper()
    
    raw_exp = str(load.get('expiration_date', '')).strip().lower()
    clean_exp = re.sub(r'[^a-z0-9]', '', raw_exp)

    voc_val = str(load.get('voc_level', '')).strip().upper()
    p_voc = load.get('profile_voc_percentage')
    p_voc_str = str(p_voc).strip().upper() if p_voc is not None else ''

    # Check CNIA and approval status
    is_cnia = ('CNIA' in win_code) or ('CNIA' in profile_num)

    # 1. LAS RECERT Check: Expiration date has passed by target evaluation date or status is EXPIRED
    eval_date = resolve_las_evaluation_date(reference_date=reference_date, load=load)
    is_expired = False
    if prof_status in ['EXPIRED', 'RECERTIFICATION', 'EXP']:
        is_expired = True
    else:
        exp_date = _parse_iso_or_flex_date(raw_exp)
        if exp_date is not None and exp_date < eval_date:
            is_expired = True

    if is_expired:
        tags.append('LAS RECERT')

    # CNIA asbestos profiles are visual-only and exempt from VOC testing if approved and active
    is_approved_status = prof_status in ['A', 'ACTIVE', 'APPROVED', 'RECERTIFIED', 'COMPLETE', 'RELEASED']
    is_cnia_approved_active = is_cnia and is_approved_status and (not is_expired)

    # 2. LAS VOC Check: VOC value is TBD
    is_voc_tbd = (voc_val in ['TBD', '?']) or (p_voc_str in ['TBD', '?'])
    if is_voc_tbd and not is_cnia_approved_active:
        tags.append('LAS VOC')

    # 3. Standard LAS Check (Inactive status or CNIA asbestos requirement)
    is_asbestos_trigger = is_cnia and not is_cnia_approved_active
    if is_asbestos_trigger and clean_exp in ['nodate', '', 'blank', 'none', 'nan', 'nat', 'null', 'na', 'tbd', '0', 'false']:
        is_asbestos_trigger = False

    has_las_handling = bool(re.search(r'\bLAS\b', special_handling))

    is_inactive_status = False
    if clean_exp in ['nodate', '', 'blank']:
        if not (prof_status.startswith('A') or 'HISTORICAL' in prof_status or prof_status == 'ACTIVE'):
            is_inactive_status = True
    elif prof_status in ['S', 'PENDING', 'NEEDS REVIEW', 'UNDER REVIEW', 'IN REVIEW', 'INACTIVE', 'NOT APPROVED'] or 'PENDING' in prof_status:
        is_inactive_status = True

    # Standard LAS tag is strictly driven by Master Profile / WA status (handling, asbestos, or inactive status)
    if has_las_handling or is_asbestos_trigger or is_inactive_status:
        if 'LAS RECERT' not in tags and 'LAS VOC' not in tags:
            tags.append('LAS')

    if is_cnia_approved_active:
        tags = [t for t in tags if t != 'LAS']

    return tags

def calculate_las_status(load, reference_date=None):
    """
    Determines if a load should be flagged as LAS based on WIN code, 
    expiration date (evaluated against reference_date/schedule_date), profile status, and notes.
    """
    tags = calculate_las_tags(load, reference_date=reference_date)
    return len(tags) > 0

def clean_display_notes(notes):
    """Strips out system CERCLA tags for a cleaner UI display while preserving user-written notes (including LAS)."""
    if not notes: 
        return ""
    
    notes = str(notes)
    notes = re.sub(r'(?i)\bNOT CERCLA\b', '', notes)
    notes = re.sub(r'(?i)\bCERCLA\b', '', notes)
    notes = re.sub(r'^[,\s]+|[,\s]+$', '', notes) 
    notes = re.sub(r',\s*,', ',', notes)
    
    return notes.strip()


_NORM_NEGATION_RE = re.compile(r'\b(?:NON|NOT|NO)[\s\-]+(?:TE)?NORM\b')
_NORM_TOKEN_RE = re.compile(r'(?:CNON|(?:^|[^A-Z])(?:TE)?NORM(?:[^A-Z]|$|\d))')
_NORM_PROTOCOL_RE = re.compile(r'\bNORM\s+PROTOC[OA]L\b', re.IGNORECASE)


def _text_indicates_norm(val):
    """Return True if text indicates a NORM/TENORM load (e.g., CNON, CNONS, CBP_NORM, NORM, TENORM)
    without false-matching unrelated words like NORMAL, NORMALLY, ABNORMAL, or negated phrases like NON-NORM."""
    if not val:
        return False
    upper = str(val).strip().upper()
    if not upper:
        return False
    cleaned = _NORM_NEGATION_RE.sub(' ', upper)
    return bool(_NORM_TOKEN_RE.search(cleaned))


def is_norm_schedule_load(load, include_notes=True):
    """Determine whether a schedule load or profile mapping is a NORM load.

    Checks routing_code, profile_win_code/win_code, profile_number,
    profile_waste_description/waste_description, special_handling,
    and optionally special_notes/clean_notes. Deliberately excludes `waste_type`
    (which stores Requestor names on the daily schedule).
    """
    if not load:
        return False
    fields = (
        'routing_code',
        'profile_win_code',
        'win_code',
        'profile_number',
        'profile_waste_description',
        'waste_description',
        'special_handling',
    )
    if include_notes:
        fields = fields + ('special_notes', 'clean_notes')
    for key in fields:
        if hasattr(load, 'get'):
            val = load.get(key)
        else:
            try:
                val = load[key]
            except (KeyError, IndexError, TypeError):
                val = None
        if _text_indicates_norm(val):
            return True
    return False


def has_norm_protocol_note(notes):
    """Return True if notes already include a NORM protocol directive (e.g., FOLLOW/USE NORM PROTOCOL)."""
    if not notes:
        return False
    return bool(_NORM_PROTOCOL_RE.search(str(notes)))

def evaluate_untested_las(las_tags, p_info, wa_info, measured_voc=None):
    """
    Determines if a received load with LAS tags is missing testing/recertification updates.
    Returns True if load is untested/unrecertified, False otherwise.
    """
    if not las_tags:
        return False

    wa_status = str(wa_info.get('status') if isinstance(wa_info, dict) else (wa_info or '')).strip()

    # 1. If LAS RECERT is present (expiration date passed or EXPIRED status)
    if 'LAS RECERT' in las_tags:
        if wa_status in ['Approved', 'Approved (Active)', 'Recertified', 'Complete', 'Released']:
            return False
        return True

    # 2. If LAS VOC is present (VOC level is TBD or unknown)
    if 'LAS VOC' in las_tags:
        try:
            m_voc = float(measured_voc) if measured_voc is not None else None
        except (ValueError, TypeError):
            m_voc = None
        if m_voc is not None and m_voc > 0:
            return False
        if wa_status in ['Approved', 'Approved (Active)', 'Recertified', 'Complete', 'Released']:
            return False
        return True

    # 3. Standard LAS (Pending status, special handling, CNIA)
    if 'LAS' in las_tags:
        if wa_status in ['Needs Review', 'Expired', 'Rejected', 'INACTIVE', 'Approved (Pending LAS)', 'Approved - Pending LAS', 'Pending LAS']:
            return True
        p_status = str(p_info.get('status') if isinstance(p_info, dict) else '').strip().upper()
        if wa_status in ['Approved', 'Approved (Active)', 'Recertified', 'Complete', 'Released', 'ACTIVE'] or p_status == 'ACTIVE':
            return False
        return True

    return False

def classify_schedule_load(load):
    """
    Classifies a schedule load into one of four operational buckets:
    - 'DRUM': Profile or WIN contains 'DRUM' (e.g., CHDRUMLOAD, EMDRUMLOAD)
    - 'STU': Profile or WIN contains 'CCS' (or legacy 'CSS' typo)
    - 'UNIT31': Profile or WIN contains 'CNOS' or 'CBPS'
    - 'UNIT35': All other landfill loads (e.g., CBP, CNIA, CBPR, including CBP with 'TREAT AS DRUMLOAD' in notes)
    """
    prof_str = str(load.get('profile_number', '') or '').strip().upper()
    win_str = str(load.get('routing_code', '') or '').strip().upper()
    if 'DRUM' in prof_str or 'DRUM' in win_str:
        return 'DRUM'
    if 'CCS' in prof_str or 'CCS' in win_str or 'CSS' in prof_str or 'CSS' in win_str:
        return 'STU'
    if any(c in prof_str or c in win_str for c in ('CNOS', 'CBPS')):
        return 'UNIT31'
    return 'UNIT35'


def sort_standard_schedule_loads(loads, force_auto_sort_unpinned=False):
    """
    Sorts standard (non-BLCBPNONEB) schedule rows while keeping Pinned (is_pinned == 1)
    rows locked in their exact 0-based visual slot index.
    - Unpinned rows sort around pinned rows (LAS first, then Load Count high-to-low, then ID high-to-low).
    - Newly added rows (order_index == 0) never jump above pinned rows.
    """
    if not loads:
        return []

    n = len(loads)
    for item in loads:
        try: item['order_index'] = int(item.get('order_index') or 0)
        except (ValueError, TypeError): item['order_index'] = 0
        try: item['is_pinned'] = int(item.get('is_pinned') or 0)
        except (ValueError, TypeError): item['is_pinned'] = 0
        try: item['load_count'] = int(item.get('load_count') or 1)
        except (ValueError, TypeError): item['load_count'] = 1
        try: item['id'] = int(item.get('id') or 0)
        except (ValueError, TypeError): item['id'] = 0

    # Establish baseline order for any rows (ordered rows first in sequence, then new rows by LAS/load_count)
    baseline = sorted(loads, key=lambda x: (
        0 if x['order_index'] > 0 else 1,
        x['order_index'] if x['order_index'] > 0 else 0,
        not x.get('is_las', False),
        -x['load_count'],
        -x['id']
    ))

    locked_slots = {}
    unpinned_items = []
    for fallback_idx, item in enumerate(baseline):
        if item['is_pinned'] == 1:
            desired_slot = (item['order_index'] - 1) if item['order_index'] > 0 else fallback_idx
            desired_slot = max(0, min(n - 1, desired_slot))
            while desired_slot in locked_slots and desired_slot < n - 1:
                desired_slot += 1
            while desired_slot in locked_slots and desired_slot > 0:
                desired_slot -= 1
            locked_slots[desired_slot] = item
        else:
            unpinned_items.append(item)

    if force_auto_sort_unpinned:
        unpinned_items.sort(key=lambda x: (
            not x.get('is_las', False),
            -x['load_count'],
            -x['id']
        ))
    else:
        has_ordered_unpinned = any(x['order_index'] > 0 for x in unpinned_items)
        if not has_ordered_unpinned:
            unpinned_items.sort(key=lambda x: (
                not x.get('is_las', False),
                -x['load_count'],
                -x['id']
            ))
        else:
            unpinned_items.sort(key=lambda x: (
                0 if x['order_index'] > 0 else 1,
                x['order_index'] if x['order_index'] > 0 else 0,
                not x.get('is_las', False),
                -x['load_count'],
                -x['id']
            ))

    result = [None] * n
    for slot_idx, pinned_item in locked_slots.items():
        result[slot_idx] = pinned_item

    unpinned_iter = iter(unpinned_items)
    for i in range(n):
        if result[i] is None:
            result[i] = next(unpinned_iter)

    return result



def get_profile_historical_tonnage_map(conn, profile_numbers):
    """
    Given an iterable of profile numbers, returns a dict mapping
    clean_prof -> {
        'hist_loads': int,
        'hist_avg_tons': float,
        'last_date': str,
        'hist_voc_loads': int,
        'hist_avg_voc': float | None,
    }
    Queries completed scale loads from truck_logs (excluding REJECTED/VOID/VOIDED/WEIGHED IN
    and zero-ton in-yard loads). Falls back to drum_inventory shipments for containerized drum
    profiles without scale receipts.
    """
    if not profile_numbers:
        return {}
    clean_profs = list({str(p).strip().upper() for p in profile_numbers if p and str(p).strip()})
    if not clean_profs:
        return {}

    placeholders = ','.join(['?'] * len(clean_profs))
    tons_case_sql = '''
        CASE
            WHEN net_weight > 500 THEN net_weight / 2000.0
            WHEN net_weight > 0 THEN net_weight
            WHEN gross_weight > exit_weight AND exit_weight > 0 THEN (gross_weight - exit_weight) / 2000.0
            ELSE NULL
        END
    '''
    tons_zero_sql = '''
        CASE
            WHEN net_weight > 500 THEN net_weight / 2000.0
            WHEN net_weight > 0 THEN net_weight
            WHEN gross_weight > exit_weight AND exit_weight > 0 THEN (gross_weight - exit_weight) / 2000.0
            ELSE 0.0
        END
    '''

    truck_rows = conn.execute(f'''
        SELECT 
            TRIM(UPPER(profile_number)) as prof,
            COUNT(*) as load_cnt,
            AVG({tons_case_sql}) as avg_tons,
            MAX(COALESCE(date_received, '')) as last_date,
            SUM(CASE WHEN measured_voc IS NOT NULL THEN 1 ELSE 0 END) as voc_cnt,
            SUM(CASE WHEN measured_voc IS NOT NULL THEN measured_voc * ({tons_zero_sql}) ELSE 0.0 END) as voc_wt_sum,
            SUM(CASE WHEN measured_voc IS NOT NULL THEN ({tons_zero_sql}) ELSE 0.0 END) as voc_tons_sum,
            AVG(CASE WHEN measured_voc IS NOT NULL THEN measured_voc ELSE NULL END) as simple_avg_voc
        FROM truck_logs
        WHERE TRIM(UPPER(profile_number)) IN ({placeholders})
          AND UPPER(COALESCE(test_status, '')) NOT IN ('REJECTED', 'VOID', 'VOIDED', 'WEIGHED IN')
          AND (
              (net_weight IS NOT NULL AND net_weight > 0)
              OR (gross_weight > exit_weight AND exit_weight > 0)
          )
        GROUP BY TRIM(UPPER(profile_number))
    ''', clean_profs).fetchall()

    res = {}
    for r in truck_rows:
        if hasattr(r, 'keys'):
            pk = r['prof']
            cnt = int(r['load_cnt'] or 0)
            avg_t = round(float(r['avg_tons'] or 0.0), 2) if r['avg_tons'] is not None else 0.0
            last_d = str(r['last_date'] or '')
            voc_cnt = int(r['voc_cnt'] or 0)
            voc_wt_sum = float(r['voc_wt_sum'] or 0.0)
            voc_tons_sum = float(r['voc_tons_sum'] or 0.0)
            simple_avg_voc = r['simple_avg_voc']
        else:
            pk = r[0]
            cnt = int(r[1] or 0)
            avg_t = round(float(r[2] or 0.0), 2) if r[2] is not None else 0.0
            last_d = str(r[3] or '')
            voc_cnt = int(r[4] or 0)
            voc_wt_sum = float(r[5] or 0.0)
            voc_tons_sum = float(r[6] or 0.0)
            simple_avg_voc = r[7]

        if voc_cnt > 0:
            if voc_tons_sum > 0:
                hist_avg_voc = round(voc_wt_sum / voc_tons_sum, 2)
            elif simple_avg_voc is not None:
                hist_avg_voc = round(float(simple_avg_voc), 2)
            else:
                hist_avg_voc = None
        else:
            hist_avg_voc = None

        res[pk] = {
            'hist_loads': cnt,
            'hist_avg_tons': avg_t,
            'last_date': last_d,
            'hist_voc_loads': voc_cnt,
            'hist_avg_voc': hist_avg_voc,
        }

    missing_profs = [p for p in clean_profs if p not in res or res[p]['hist_loads'] == 0]
    if missing_profs:
        d_placeholders = ','.join(['?'] * len(missing_profs))
        has_drum_hist = bool(conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='drum_receipt_history'"
        ).fetchone())
        if has_drum_hist:
            hist_cols = {
                (r['name'] if hasattr(r, 'keys') else r[1])
                for r in conn.execute("PRAGMA table_info(drum_receipt_history)").fetchall()
            }
            wsrc_sel = "COALESCE(weight_source, '') as w_src" if 'weight_source' in hist_cols else "'' as w_src"
            drum_rows = conn.execute(f'''
                SELECT prof, COUNT(*) as load_cnt, AVG(shipment_tons) as avg_tons, MAX(rec_date) as last_date FROM (
                    SELECT prof, grp_key, SUM(wt_lbs) / 2000.0 as shipment_tons, MIN(NULLIF(rec_date, '')) as rec_date
                    FROM (
                        SELECT
                            TRIM(UPPER(track_no)) as tk,
                            MAX(TRIM(UPPER(inb_prof))) as prof,
                            MAX(COALESCE(NULLIF(TRIM(job_id), ''), NULLIF(TRIM(manifest), ''), TRIM(UPPER(track_no)))) as grp_key,
                            COALESCE(NULLIF(MAX(CASE WHEN w_src = 'MANUAL' THEN wt_lbs END), 0), MAX(wt_lbs)) as wt_lbs,
                            MIN(NULLIF(rec_date, '')) as rec_date
                        FROM (
                            SELECT track_no, inb_prof, job_id, manifest, COALESCE(weight, 0) as wt_lbs, import_date as rec_date, '' as w_src
                            FROM drum_inventory
                            WHERE TRIM(UPPER(inb_prof)) IN ({d_placeholders})
                              AND UPPER(COALESCE(process_type, '')) NOT LIKE '%PUT%'
                            UNION ALL
                            SELECT track_no, inb_prof, job_id, manifest, COALESCE(weight_lbs, 0) as wt_lbs, received_date as rec_date, {wsrc_sel}
                            FROM drum_receipt_history
                            WHERE TRIM(UPPER(inb_prof)) IN ({d_placeholders})
                              AND UPPER(COALESCE(process_type, '')) NOT LIKE '%PUT%'
                        )
                        GROUP BY TRIM(UPPER(track_no))
                    )
                    GROUP BY prof, grp_key
                    HAVING SUM(wt_lbs) > 0
                )
                GROUP BY prof
            ''', missing_profs + missing_profs).fetchall()
        else:
            drum_rows = conn.execute(f'''
                SELECT prof, COUNT(*) as load_cnt, AVG(shipment_tons) as avg_tons, MAX(import_date) as last_date FROM (
                    SELECT 
                        TRIM(UPPER(inb_prof)) as prof,
                        SUM(COALESCE(weight, 0)) / 2000.0 as shipment_tons,
                        MAX(import_date) as import_date
                    FROM drum_inventory
                    WHERE TRIM(UPPER(inb_prof)) IN ({d_placeholders})
                    GROUP BY TRIM(UPPER(inb_prof)), COALESCE(job_id, manifest), import_date
                    HAVING SUM(COALESCE(weight, 0)) > 0
                )
                GROUP BY prof
            ''', missing_profs).fetchall()
        for r in drum_rows:
            if hasattr(r, 'keys'):
                pk = r['prof']
                cnt = int(r['load_cnt'] or 0)
                avg_t = round(float(r['avg_tons'] or 0.0), 2) if r['avg_tons'] is not None else 0.0
                last_d = str(r['last_date'] or '')
            else:
                pk = r[0]
                cnt = int(r[1] or 0)
                avg_t = round(float(r[2] or 0.0), 2) if r[2] is not None else 0.0
                last_d = str(r[3] or '')
            res[pk] = {
                'hist_loads': cnt,
                'hist_avg_tons': avg_t,
                'last_date': last_d,
                'hist_voc_loads': 0,
                'hist_avg_voc': None,
            }

    for p in clean_profs:
        if p not in res:
            res[p] = {
                'hist_loads': 0,
                'hist_avg_tons': 0.0,
                'last_date': '',
                'hist_voc_loads': 0,
                'hist_avg_voc': None,
            }

    return res


def _parse_voc_num(val):
    """Parse numeric VOC ppm from a raw schedule/profile value, returning None for blanks or TBD."""
    if val is None:
        return None
    s = str(val).strip().upper()
    if s in ('', '?', 'NONE', 'TBD', 'NAN', 'NULL', 'N/A', 'NA'):
        return None
    try:
        num = float(s)
        return num if num >= 0 else None
    except (ValueError, TypeError):
        return None


def resolve_expected_voc_ppm(sched_voc_level, profile_voc_percentage, hist_avg_voc, is_cnia=False):
    """Resolve expected VOC (ppm) and source tag for a scheduled profile.

    Priority:
    1. Current schedule entry `voc_level`
    2. Current Master Profile `voc_percentage`
    3. Active CNIA asbestos exemption -> 0.0
    4. Historical `truck_logs` tonnage-weighted average `measured_voc` fallback
    5. Otherwise (None, 'tbd') so unknown loads stay flagged and do not dilute averages to 0
    """
    sv = _parse_voc_num(sched_voc_level)
    if sv is not None:
        return round(sv, 2), 'schedule'

    pv = _parse_voc_num(profile_voc_percentage)
    if pv is not None:
        return round(pv, 2), 'profile'

    if is_cnia:
        return 0.0, 'cnia'

    hv = _parse_voc_num(hist_avg_voc)
    if hv is not None:
        return round(hv, 2), 'history'

    return None, 'tbd'
