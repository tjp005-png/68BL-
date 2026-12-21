from flask import Blueprint, render_template, request, redirect, url_for, send_file, jsonify, session, flash
from datetime import date, datetime
from contextlib import closing
from io import BytesIO
import pandas as pd
import uuid
import json
import os
import re
import time
import zipfile
from openpyxl.styles import Font, Alignment, Border, Side
import stu_services
from database import get_db_connection

_re = re

stu_bp = Blueprint('stu_bp', __name__)

def _has_vpi_upload_on_date(conn, iso_date: str) -> bool:
    """Return True if a WIN VPI export has already been uploaded on `iso_date` (YYYY-MM-DD)."""
    if conn is None or not iso_date:
        return False
    target = str(iso_date).strip()[:10]
    if not target:
        return False
    try:
        r_disp = conn.execute(
            """
            SELECT 1 FROM vpi_disposal_log
            WHERE batch_id LIKE 'VPI_%'
              AND SUBSTR(COALESCE(upload_timestamp, ''), 1, 10) = ?
            LIMIT 1
            """,
            (target,),
        ).fetchone()
        if r_disp:
            return True
    except Exception:
        pass
    try:
        r_inv = conn.execute(
            """
            SELECT 1 FROM drum_inventory
            WHERE COALESCE(vpi_confirmed, 1) = 1
              AND SUBSTR(COALESCE(import_date, ''), 1, 10) = ?
            LIMIT 1
            """,
            (target,),
        ).fetchone()
        if r_inv:
            return True
    except Exception:
        pass
    return False


def _get_default_processed_date(conn, ref_date=None, check_same_day_upload=True):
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

    # If a VPI upload already ran earlier today, any containers disappearing in a 2nd+
    # same-day upload were cleared in WIN today — default to today instead of stacking
    # them back onto the prior operating day.
    if check_same_day_upload and _has_vpi_upload_on_date(conn, cur.isoformat()):
        return cur.isoformat()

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

def _get_temp_uploads_dir():
    from shared_state import APP_DIR
    path = os.path.join(APP_DIR, 'temp_uploads')
    os.makedirs(path, exist_ok=True)
    return path


_SAFE_TEMP_PDF_RE = _re.compile(r'^[A-Za-z0-9_-]+\.pdf$', _re.IGNORECASE)
_ALLOWED_LAB_UPLOAD_EXTS = {'.pdf', '.png', '.jpg', '.jpeg', '.xlsx', '.xls', '.csv'}


def _resolve_safe_temp_pdf_path(pdf_filename):
    """Validate temp PDF filename against strict single-segment pattern and enforce temp_uploads containment."""
    if not pdf_filename or not isinstance(pdf_filename, str):
        return None
    fn = pdf_filename.strip()
    if '/' in fn or '\\' in fn or ':' in fn or '..' in fn or not _SAFE_TEMP_PDF_RE.match(fn):
        return None
    base_dir = os.path.abspath(_get_temp_uploads_dir())
    candidate = os.path.abspath(os.path.join(base_dir, fn))
    try:
        if os.path.commonpath([base_dir, candidate]) != base_dir:
            return None
    except ValueError:
        return None
    return candidate


def _get_packet_filepath(job_id):
    from shared_state import UPLOADS_DIR
    safe_job = _re.sub(r'[^A-Za-z0-9._-]', '_', str(job_id or '').strip())
    return os.path.join(UPLOADS_DIR, 'drum_packets', f"Drum_Sampling_{safe_job}.zip")


import time as _time

_PACKET_DIR_CACHE = {'dir': None, 'ts': 0.0, 'files': set()}
_PACKET_CACHE_TTL_SEC = 60.0


def _invalidate_packet_dir_cache():
    _PACKET_DIR_CACHE['ts'] = 0.0
    _PACKET_DIR_CACHE['files'] = set()


def _get_existing_packet_filenames():
    """Return lowercase filenames in uploads/drum_packets cached briefly to avoid N SMB os.path.exists() calls."""
    from shared_state import UPLOADS_DIR
    packet_dir = os.path.join(UPLOADS_DIR, 'drum_packets')
    now_mono = _time.monotonic()
    if (
        _PACKET_DIR_CACHE.get('dir') == packet_dir
        and (now_mono - float(_PACKET_DIR_CACHE.get('ts') or 0.0)) < _PACKET_CACHE_TTL_SEC
    ):
        return _PACKET_DIR_CACHE['files']
    try:
        files = {f.lower() for f in os.listdir(packet_dir)}
    except OSError:
        files = set()
    _PACKET_DIR_CACHE['dir'] = packet_dir
    _PACKET_DIR_CACHE['ts'] = now_mono
    _PACKET_DIR_CACHE['files'] = files
    return files


_NON_LANDFILL_COMPACT_CODES = {
    'UNCODED',
    'PENDINGSAMPLING',
    'TESTED',
    'OFFC',
    'STABSOLIDS13',
    'STAB13',
    'STABSOLIDS15',
    'STAB15',
}

_HOLD_COMPACT_CODES = {
    'STABSOLIDS15',
    'STAB15',
    'OFFC',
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
    """Uncoded, pending sampling, OFFC, or lab-tested-pending-WIN drums default to PLANT RECEIVED."""
    pt = _normalize_vpi_process_type(raw_val)
    if pt in ('UNCODED', 'PENDING SAMPLING', 'TESTED', 'OFFC'):
        return 'PLANT RECEIVED'
    return 'FINAL CODED'


def _is_eligible_for_landfill_disposal(drum_dict: dict) -> bool:
    """
    Return True only for VPI-confirmed Final Coded / On Picklist / Passed onsite drums & put piles with weight > 0.
    Excludes pre-VPI / locally bridged rows (vpi_confirmed=0 or local_coded=1),
    UNCODED / Plant Received, Sampled / In Lab, On Hold / OFFC, Stab 13 (Offsite), Stab 15 (Hold),
    FAIL (Retreat), Rejected, Deleted, Missing, and Resample.
    """
    if 'vpi_confirmed' in drum_dict and drum_dict.get('vpi_confirmed') is not None:
        try:
            if int(drum_dict.get('vpi_confirmed') or 0) == 0:
                return False
        except (ValueError, TypeError):
            pass
    if int(drum_dict.get('local_coded') or 0) == 1:
        return False
    status_val = str(drum_dict.get('status') or '').strip().upper()
    if status_val not in ('FINAL CODED', 'ON PICKLIST', 'PASS'):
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


def _should_preserve_absent_drum(drum_dict: dict, today_dt: date, active_job_ids: set, bridge_grace_days: int = 7) -> bool:
    """
    Decide whether a drum absent from a newly uploaded VPI snapshot should be retained
    in drum_inventory when preserve_pipeline=1.
    - Pre-VPI drums (vpi_confirmed=0) stay bridged for up to `bridge_grace_days` (including locally coded drums).
    - VPI-confirmed drums (vpi_confirmed=1) follow active pipeline / MISSING / RESAMPLE / ON HOLD rules and never block
      normal disposal diffing once FINAL CODED or ON PICKLIST.
    """
    status_val = str(drum_dict.get('status') or '').strip().upper()
    if status_val == 'DELETED':
        return False

    norm_pt = _normalize_vpi_process_type(drum_dict.get('process_type'))
    raw_vpi_conf = drum_dict.get('vpi_confirmed')
    if raw_vpi_conf is None:
        vpi_conf = 0 if norm_pt == 'PENDING SAMPLING' else 1
    else:
        try:
            vpi_conf = int(raw_vpi_conf)
        except (ValueError, TypeError):
            vpi_conf = 0 if norm_pt == 'PENDING SAMPLING' else 1

    local_coded = int(drum_dict.get('local_coded') or 0)
    job_id = drum_dict.get('job_id')
    is_flagged_status = status_val in ('MISSING', 'RESAMPLE', 'ON HOLD')

    if vpi_conf == 0:
        within_window = True
        imp_str = str(drum_dict.get('import_date') or '').strip()[:10]
        if imp_str:
            try:
                imp_dt = datetime.strptime(imp_str, '%Y-%m-%d').date()
                within_window = (today_dt - imp_dt).days <= bridge_grace_days
            except ValueError:
                within_window = True
        if not within_window and not is_flagged_status:
            return False
        return bool(
            local_coded == 1
            or norm_pt in ('PENDING SAMPLING', 'UNCODED', 'TESTED', 'OFFC')
            or (job_id and job_id in active_job_ids)
            or is_flagged_status
        )

    if status_val in ('FINAL CODED', 'ON PICKLIST'):
        return False
    if norm_pt not in ('PENDING SAMPLING', 'UNCODED', 'TESTED', 'OFFC') and not is_flagged_status and local_coded == 0:
        return False
    is_pending_sampling = norm_pt in ('PENDING SAMPLING', 'UNCODED', 'OFFC')
    is_active_pipeline = bool(is_pending_sampling or (job_id and job_id in active_job_ids))
    return bool(is_active_pipeline or is_flagged_status)

def _build_pipeline_context(conn, pipeline_tab: str = 'active'):
    """
    Build classified Drum Processing & Sampling Pipeline loads, tab counts, and active-only KPIs
    using batch SQL (zero N+1 loops).
    Buckets:
      - 'active':   un-archived loads currently in drum_inventory, OR flagged MISSED_IN_WIN,
                    OR freshly scanned within the 7-day pre-VPI bridge window.
      - 'off_vpi':  un-archived historical loads with 0 drums in active yard and > 7 days old.
      - 'archived': completed / FINAL CODED loads.
    """
    today_dt = date.today()
    job_rows = conn.execute('''
        SELECT DISTINCT job_id
        FROM drum_lab_queue
        WHERE job_id IS NOT NULL AND TRIM(job_id) != ''
        UNION
        SELECT DISTINCT job_id
        FROM drum_inventory
        WHERE job_id IS NOT NULL AND TRIM(job_id) != ''
          AND (TRIM(UPPER(COALESCE(process_type, ''))) = 'PENDING SAMPLING'
               OR UPPER(TRIM(COALESCE(win_sync_flag, ''))) = 'MISSED_IN_WIN')
    ''').fetchall()
    all_job_ids = [r['job_id'] for r in job_rows if r['job_id']]

    inv_stats = {}
    for r in conn.execute('''
        SELECT job_id,
               COUNT(*) AS in_yard,
               SUM(CASE WHEN COALESCE(vpi_confirmed, 0) = 1 THEN 1 ELSE 0 END) AS vpi_cnt,
               SUM(CASE WHEN UPPER(TRIM(COALESCE(process_type, ''))) IN ('UNCODED', 'PENDING SAMPLING', 'TESTED', 'OFFC') THEN 1 ELSE 0 END) AS uncoded_cnt,
               SUM(CASE WHEN UPPER(TRIM(COALESCE(process_type, ''))) = 'PENDING SAMPLING' THEN 1 ELSE 0 END) AS pend_samp_cnt,
               SUM(CASE WHEN UPPER(TRIM(COALESCE(win_sync_flag, ''))) = 'MISSED_IN_WIN' THEN 1 ELSE 0 END) AS inv_missed,
               MIN(NULLIF(TRIM(import_date), '')) AS min_imp_date,
               GROUP_CONCAT(DISTINCT NULLIF(TRIM(manifest), '')) AS inv_manifests,
               GROUP_CONCAT(DISTINCT NULLIF(TRIM(inb_prof), '')) AS inv_profiles
        FROM drum_inventory
        WHERE job_id IS NOT NULL AND TRIM(job_id) != ''
        GROUP BY job_id
    ''').fetchall():
        inv_stats[r['job_id']] = dict(r)

    # Also catch drums matched by track_no in drum_inventory whose job_id column wasn't set
    track_match_stats = {}
    for r in conn.execute('''
        SELECT q.job_id,
               COUNT(DISTINCT TRIM(UPPER(i.track_no))) AS match_cnt,
               SUM(CASE WHEN COALESCE(i.vpi_confirmed, 0) = 1 THEN 1 ELSE 0 END) AS match_vpi,
               SUM(CASE WHEN UPPER(TRIM(COALESCE(i.win_sync_flag, ''))) = 'MISSED_IN_WIN' THEN 1 ELSE 0 END) AS match_missed
        FROM drum_lab_queue q
        JOIN drum_inventory i ON TRIM(UPPER(i.track_no)) = TRIM(UPPER(q.drum_id))
        WHERE q.job_id IS NOT NULL AND TRIM(q.job_id) != ''
        GROUP BY q.job_id
    ''').fetchall():
        track_match_stats[r['job_id']] = dict(r)

    lab_stats = {}
    for r in conn.execute('''
        SELECT job_id,
               COUNT(*) AS tot,
               SUM(CASE WHEN status IN ('COMPLETED', 'FINAL CODED') THEN 1 ELSE 0 END) AS comp,
               SUM(CASE WHEN COALESCE(coded_in_win, 0) = 1 THEN 1 ELSE 0 END) AS coded,
               SUM(CASE WHEN status != 'FINAL CODED' THEN 1 ELSE 0 END) AS open_cnt,
               SUM(CASE WHEN UPPER(TRIM(COALESCE(win_sync_flag, ''))) = 'MISSED_IN_WIN' THEN 1 ELSE 0 END) AS q_missed,
               MIN(NULLIF(TRIM(COALESCE(created_at, '')), '')) AS min_created,
               MIN(NULLIF(TRIM(COALESCE(date_tested, '')), '')) AS min_tested,
               GROUP_CONCAT(DISTINCT NULLIF(TRIM(manifest), '')) AS q_manifests,
               GROUP_CONCAT(DISTINCT NULLIF(TRIM(profile), '')) AS q_profiles
        FROM drum_lab_queue
        WHERE job_id IS NOT NULL AND TRIM(job_id) != ''
        GROUP BY job_id
    ''').fetchall():
        lab_stats[r['job_id']] = dict(r)

    hist_dates = {}
    try:
        for r in conn.execute('''
            SELECT job_id, MIN(NULLIF(TRIM(received_date), '')) AS rec_date
            FROM drum_receipt_history
            WHERE job_id IS NOT NULL AND TRIM(job_id) != ''
            GROUP BY job_id
        ''').fetchall():
            if r['rec_date']:
                hist_dates[r['job_id']] = r['rec_date']
    except Exception:
        pass

    existing_packets = _get_existing_packet_filenames()

    buckets = {'active': [], 'off_vpi': [], 'archived': []}
    active_kpis = {
        'active_loads': 0,
        'staged_containers': 0,
        'pending_labs': 0,
        'completed_labs': 0,
        'total_labs': 0,
        'ready_for_win': 0,
        'missed_in_win_loads': 0,
        'missed_in_win_drums': 0,
        'off_vpi_loads': 0,
        'archived_loads': 0,
    }

    for job_id in all_job_ids:
        ist = inv_stats.get(job_id, {})
        tm = track_match_stats.get(job_id, {})
        lst = lab_stats.get(job_id, {})

        in_yard_drums = max(int(ist.get('in_yard') or 0), int(tm.get('match_cnt') or 0))
        vpi_confirmed_drums = max(int(ist.get('vpi_cnt') or 0), int(tm.get('match_vpi') or 0))
        pre_vpi_drums = max(0, in_yard_drums - vpi_confirmed_drums)
        uncoded_in_yard = int(ist.get('uncoded_cnt') or 0)
        pend_samp_cnt = int(ist.get('pend_samp_cnt') or 0)
        missed_cnt = max(
            int(ist.get('inv_missed') or 0),
            int(tm.get('match_missed') or 0),
            int(lst.get('q_missed') or 0),
        )

        total_labs = int(lst.get('tot') or 0)
        completed_labs = int(lst.get('comp') or 0)
        coded_labs = int(lst.get('coded') or 0)
        open_labs = int(lst.get('open_cnt') or 0)
        total_drums = max(in_yard_drums, total_labs)

        # Resolve received date cleanly (prefer receipt_history -> job_id embedded date -> min_imp_date / min_created / min_tested)
        raw_fallback = str(ist.get('min_imp_date') or lst.get('min_created') or lst.get('min_tested') or '').strip()[:10]
        rec_iso = hist_dates.get(job_id) or stu_services.resolve_drum_received_date(None, job_id, '')
        if not rec_iso and job_id:
            # Also parse MM-DD-YYYY, MMDDYYYY, or MMDDYY embedded anywhere in job_id (e.g. 05-07-2026_1649, 17814TR08212026)
            m_dash = _re.search(r'(?<!\d)(0[1-9]|1[0-2])[-/](0[1-9]|[12]\d|3[01])[-/](20\d{2})(?!\d)', job_id)
            m_8 = _re.search(r'(?<!\d)(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(20\d{2})(?!\d)', job_id)
            m_6 = _re.match(r'^(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(2[4-9])', job_id)
            try:
                if m_dash:
                    rec_iso = date(int(m_dash.group(3)), int(m_dash.group(1)), int(m_dash.group(2))).isoformat()
                elif m_8:
                    rec_iso = date(int(m_8.group(3)), int(m_8.group(1)), int(m_8.group(2))).isoformat()
                elif m_6:
                    rec_iso = date(2000 + int(m_6.group(3)), int(m_6.group(1)), int(m_6.group(2))).isoformat()
            except ValueError:
                rec_iso = ''
        if not rec_iso and raw_fallback:
            rec_iso = stu_services.resolve_drum_received_date(None, '', raw_fallback)

        rec_display = ''
        days_old = 999
        if rec_iso:
            try:
                rec_dt = datetime.strptime(rec_iso[:10], '%Y-%m-%d').date()
                days_old = max(0, (today_dt - rec_dt).days)
                rec_display = rec_dt.strftime('%m/%d/%Y')
            except ValueError:
                days_old = 999
                rec_display = rec_iso[:10]

        # Collect distinct manifests & profiles for display + instant search
        raw_man_parts = []
        for s in (lst.get('q_manifests'), ist.get('inv_manifests')):
            if s:
                raw_man_parts.extend([x.strip() for x in str(s).split(',') if x.strip()])
        manifests = sorted(set(raw_man_parts))
        if not manifests:
            manifest_display = ''
        elif len(manifests) == 1:
            manifest_display = manifests[0]
        else:
            manifest_display = f"{manifests[0]} +{len(manifests) - 1}"

        raw_prof_parts = []
        for s in (lst.get('q_profiles'), ist.get('inv_profiles')):
            if s:
                raw_prof_parts.extend([x.strip().upper() for x in str(s).split(',') if x.strip()])
        profiles = sorted(set(raw_prof_parts))

        is_archived = (total_labs > 0 and open_labs == 0 and missed_cnt == 0 and pend_samp_cnt == 0)
        if is_archived:
            bucket = 'archived'
        elif in_yard_drums > 0 or missed_cnt > 0 or days_old <= 7:
            bucket = 'active'
        else:
            bucket = 'off_vpi'

        if total_drums == 0 and total_labs == 0:
            stage = "Empty Load"
            stage_key = "EMPTY"
        elif missed_cnt > 0:
            stage = f"Missed in WIN ({missed_cnt} uncoded)"
            stage_key = "MISSED_IN_WIN"
        elif is_archived:
            stage = "Archived / Final Coded"
            stage_key = "ARCHIVED"
        elif bucket == 'off_vpi':
            stage = f"Off-VPI Historical ({completed_labs}/{total_labs} tested)" if total_labs > 0 else "Off-VPI Historical"
            stage_key = "OFF_VPI"
        elif total_labs > 0 and completed_labs < total_labs:
            stage = f"Pending Lab Analysis ({completed_labs}/{total_labs} tested)"
            stage_key = "NEEDS_LAB"
        elif total_labs > 0 and coded_labs < total_labs:
            stage = f"Ready for WIN Coding ({coded_labs}/{total_labs} coded)"
            stage_key = "READY_WIN"
        else:
            stage = "Ready for Finalization"
            stage_key = "READY_WIN"

        pkt_name = os.path.basename(_get_packet_filepath(job_id)).lower()
        load_item = {
            'job_id': job_id,
            'total_drums': total_drums,
            'in_yard_drums': in_yard_drums,
            'vpi_confirmed_drums': vpi_confirmed_drums,
            'pre_vpi_drums': pre_vpi_drums,
            'uncoded_in_yard': uncoded_in_yard,
            'missed_in_win_count': missed_cnt,
            'total_labs': total_labs,
            'completed_labs': completed_labs,
            'coded_labs': coded_labs,
            'stage': stage,
            'stage_key': stage_key,
            'bucket': bucket,
            'is_archived': is_archived,
            'received_date': rec_iso or '',
            'received_display': rec_display,
            'days_old': days_old,
            'manifest_display': manifest_display,
            'manifests_search': ' '.join(manifests),
            'profiles_search': ' '.join(profiles),
            'has_packet': pkt_name in existing_packets,
        }
        buckets[bucket].append(load_item)

        if bucket == 'active':
            active_kpis['active_loads'] += 1
            active_kpis['staged_containers'] += total_drums
            active_kpis['total_labs'] += total_labs
            active_kpis['completed_labs'] += completed_labs
            active_kpis['pending_labs'] += max(0, total_labs - completed_labs)
            if stage_key == 'READY_WIN':
                active_kpis['ready_for_win'] += 1
            if missed_cnt > 0:
                active_kpis['missed_in_win_loads'] += 1
                active_kpis['missed_in_win_drums'] += missed_cnt

    active_kpis['off_vpi_loads'] = len(buckets['off_vpi'])
    active_kpis['archived_loads'] = len(buckets['archived'])

    def _active_sort_key(x):
        if x['stage_key'] == 'MISSED_IN_WIN':
            return 0
        if x['stage_key'] == 'READY_WIN':
            return 1
        if x['stage_key'] == 'NEEDS_LAB':
            return 2
        return 3

    for bk in ('active', 'off_vpi', 'archived'):
        buckets[bk].sort(key=lambda x: (x.get('received_date') or '', str(x.get('job_id') or '')), reverse=True)
    buckets['active'].sort(key=_active_sort_key)

    selected_loads = buckets.get(pipeline_tab, buckets['active'])
    return selected_loads, active_kpis, buckets


def compute_drum_aging_alerts(conn):
    """Compute read-only STU/Drum storage clock and action alert counts (3d uncoded, 60d/90d aging, Area-3 open, Missed in WIN)."""
    alerts = {
        'aging_60_89': 0,
        'aging_60_plus': 0,
        'aging_90_plus': 0,
        'uncoded_3_plus': 0,
        'area3_open': 0,
        'missed_in_win': 0,
        'offc_hold': 0,
        'on_picklist': 0,
        'rejected_cnt': 0,
        'total_alerts': 0,
    }
    try:
        tbl_exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='drum_inventory'"
        ).fetchone()
        if not tbl_exists:
            return alerts
        rows = conn.execute('''
            SELECT age, process_type, status, location, outgoing_manifest, win_sync_flag
            FROM drum_inventory
            WHERE UPPER(TRIM(COALESCE(status, ''))) NOT IN ('DELETED', 'VOID', 'VOIDED', 'DISPOSED')
        ''').fetchall()
        for r in rows:
            try:
                age_val = int(float(r['age'] or 0))
            except (TypeError, ValueError):
                age_val = 0
            pt = _normalize_vpi_process_type(r['process_type'])
            st = str(r['status'] or '').strip().upper()
            loc = str(r['location'] or '').strip().upper()
            out_m = str(r['outgoing_manifest'] or '').strip()
            win_sync = str(r['win_sync_flag'] or '').strip().upper()

            if age_val >= 90:
                alerts['aging_90_plus'] += 1
                alerts['aging_60_plus'] += 1
            elif age_val >= 60:
                alerts['aging_60_89'] += 1
                alerts['aging_60_plus'] += 1

            if pt in ('UNCODED', 'PENDING SAMPLING') and age_val >= 3:
                alerts['uncoded_3_plus'] += 1

            is_area3_or_rej = (st == 'REJECTED') or ('AREA-3' in loc) or ('AREA 3' in loc) or (loc == 'A-3')
            if is_area3_or_rej and not out_m:
                alerts['area3_open'] += 1

            if win_sync == 'MISSED_IN_WIN':
                alerts['missed_in_win'] += 1

            if st == 'ON HOLD' or pt == 'OFFC':
                alerts['offc_hold'] += 1
            if st == 'ON PICKLIST':
                alerts['on_picklist'] += 1
            if st == 'REJECTED':
                alerts['rejected_cnt'] += 1

        alerts['total_alerts'] = (
            alerts['aging_60_plus']
            + alerts['uncoded_3_plus']
            + alerts['area3_open']
            + alerts['missed_in_win']
        )
    except Exception:
        pass
    return alerts


@stu_bp.route('/stu/hub')
def stu_hub():
    view = request.args.get('view', 'inventory')  # 'inventory', 'pipeline', 'disposals', or 'put_piles'
    if view not in ('pipeline', 'inventory', 'disposals', 'put_piles'):
        view = 'inventory'
    category = request.args.get('category', 'All')
    vpi_summary = session.pop('vpi_import_summary', None)

    pipeline_loads = []
    drums = []
    process_types = []
    locations = []
    las_trucks = []
    recent_vpi_batches = []
    last_upload = 'NO DATA'
    default_processed_date = ''
    vpi_uploaded_today = False
    put_pile_ctx = None
    drums_count = 0
    pipeline_count = 0
    missed_in_win_inv_count = 0
    deleted_drum_count = 0
    drum_alerts = {
        'aging_60_89': 0,
        'aging_60_plus': 0,
        'aging_90_plus': 0,
        'uncoded_3_plus': 0,
        'area3_open': 0,
        'missed_in_win': 0,
        'total_alerts': 0,
    }
    pipeline_kpis = {
        'active_loads': 0, 'staged_containers': 0, 'pending_labs': 0, 'completed_labs': 0,
        'total_labs': 0, 'ready_for_win': 0, 'missed_in_win_loads': 0, 'missed_in_win_drums': 0,
        'off_vpi_loads': 0, 'archived_loads': 0,
    }

    show_archived = request.args.get('show_archived', '0') == '1'
    raw_tab = request.args.get('tab', '').strip().lower()
    if raw_tab in ('active', 'off_vpi', 'archived'):
        pipeline_tab = raw_tab
    elif show_archived:
        pipeline_tab = 'archived'
    else:
        pipeline_tab = 'active'

    with closing(get_db_connection()) as conn:
        # Lightweight header tab counts needed across all STU Hub views
        # Use authoritative date precedence so official Tonnage Report STU->35 rows never
        # double-count dates that also have VPI estimates.
        today_dt_mtd = date.today()
        month_start = today_dt_mtd.strftime('%Y-%m-01')
        next_month_start = (
            f"{today_dt_mtd.year + 1}-01-01"
            if today_dt_mtd.month == 12
            else f"{today_dt_mtd.year}-{today_dt_mtd.month + 1:02d}-01"
        )
        try:
            from tonnage_services import get_authoritative_vpi_disposals_by_date
            auth_mtd = get_authoritative_vpi_disposals_by_date(
                conn, month_start, next_month_start, end_exclusive=True
            )
            drum_cnt = 0
            drum_tons = 0.0
            pile_cnt = 0
            pile_tons = 0.0
            for _d_iso, info in auth_mtd.items():
                for vr in info.get('rows', []):
                    cat = str(vr.get('item_category') or '').strip().upper()
                    wt = float(vr.get('weight_tons') or 0.0)
                    if cat == 'PUT_PILE':
                        pile_cnt += 1
                        pile_tons += wt
                    else:
                        drum_cnt += 1
                        drum_tons += wt
            mtd_disposals = {
                'drum_cnt': drum_cnt,
                'drum_tons': round(drum_tons, 4),
                'pile_cnt': pile_cnt,
                'pile_tons': round(pile_tons, 4),
                'total_cnt': drum_cnt + pile_cnt,
                'total_tons': round(drum_tons + pile_tons, 4),
            }
        except Exception as me:
            print(f"Warning loading mtd_disposals: {me}")
            mtd_disposals = {}

        put_pile_active_count = 0
        put_pile_ready_tons = 0.0
        try:
            pp_badge = conn.execute('''
                SELECT COUNT(1) AS cnt,
                       COALESCE(SUM(CASE WHEN status = 'READY_TO_RELEASE' THEN weight_tons ELSE 0 END), 0.0) AS ready_tons
                FROM stu_put_piles
                WHERE is_active_on_pad = 1
            ''').fetchone()
            if pp_badge:
                put_pile_active_count = int(pp_badge['cnt'] or 0)
                put_pile_ready_tons = float(pp_badge['ready_tons'] or 0.0)
        except Exception as ppe:
            print(f"Warning loading put pile badge metrics: {ppe}")

        if view != 'inventory':
            drums_count = int(conn.execute("SELECT COUNT(1) FROM drum_inventory").fetchone()[0] or 0)

        drum_alerts = compute_drum_aging_alerts(conn)
        selected_pipe_loads, pipeline_kpis, _pipe_buckets = _build_pipeline_context(conn, pipeline_tab=pipeline_tab)
        pipeline_count = pipeline_kpis['active_loads']

        if view == 'pipeline':
            pipeline_loads = selected_pipe_loads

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
                LEFT JOIN profiles p ON p.rowid = (
                    SELECT p2.rowid FROM profiles p2
                    WHERE TRIM(UPPER(p2.profile_number)) = TRIM(UPPER(tl.profile_number))
                    ORDER BY COALESCE(p2.is_user_modified, 0) DESC, p2.rowid DESC
                    LIMIT 1
                )
                LEFT JOIN profile_wvi w ON w.rowid = (
                    SELECT w2.rowid FROM profile_wvi w2
                    WHERE TRIM(UPPER(w2.profile)) = TRIM(UPPER(tl.profile_number))
                    ORDER BY w2.rowid DESC
                    LIMIT 1
                )
                WHERE tl.test_assigned LIKE 'LAS%' AND tl.test_status = 'LAB COMPLETED'
                ORDER BY tl.id DESC
            ''').fetchall()

            import re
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
                if (t.get('ph_min') is None or t.get('ph_max') is None) and t.get('ph_range'):
                    from profile_services import parse_ph_range
                    p_min, p_max = parse_ph_range(t['ph_range'])
                    if t.get('ph_min') is None and p_min is not None:
                        t['ph_min'] = p_min
                    if t.get('ph_max') is None and p_max is not None:
                        t['ph_max'] = p_max

                # Convert voc_percentage fallback to voc_ppm
                if t.get('wvi_voc_ppm') is not None:
                    t['voc_ppm'] = t['wvi_voc_ppm']
                elif t.get('voc_percentage') is not None:
                    try:
                        val = float(t['voc_percentage'])
                        t['voc_ppm'] = val
                    except Exception:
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
                        except Exception:
                            pass
                    elif len(m) == 1:
                        try:
                            ph_val = float(m[0])
                        except Exception:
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

        elif view == 'inventory':
            # Fetch all active inventory drums & look up only the referenced profiles by PK
            drums_raw = conn.execute("SELECT * FROM drum_inventory ORDER BY age DESC").fetchall()
            unique_profs = sorted({
                str(r['inb_prof'] or '').strip().upper()
                for r in drums_raw
                if r['inb_prof'] and str(r['inb_prof']).strip()
            })
            prof_gen_map = {}
            for idx in range(0, len(unique_profs), 500):
                chunk = unique_profs[idx:idx + 500]
                ph_sql = ','.join(['?'] * len(chunk))
                for pr in conn.execute(
                    f"SELECT TRIM(UPPER(profile_number)) AS p_num, generator FROM profiles "
                    f"WHERE TRIM(UPPER(profile_number)) IN ({ph_sql}) AND generator IS NOT NULL "
                    f"ORDER BY COALESCE(is_user_modified, 0) ASC, rowid ASC",
                    chunk,
                ).fetchall():
                    g_val = str(pr['generator'] or '').strip()
                    if pr['p_num'] and g_val and g_val.lower() not in ('none', 'null', 'nan'):
                        prof_gen_map[pr['p_num']] = g_val

            from datetime import datetime
            today = date.today()
            for row in drums_raw:
                d = dict(row)
                norm_pt = _normalize_vpi_process_type(d.get('process_type'))
                d['process_type'] = norm_pt
                if norm_pt == 'UNCODED' and str(d.get('status') or '').strip().upper() in ('', 'FINAL CODED'):
                    d['status'] = 'PLANT RECEIVED'
                elif norm_pt == 'OFFC' and str(d.get('status') or '').strip().upper() in ('', 'FINAL CODED'):
                    d['status'] = 'ON HOLD'
                d['generator'] = prof_gen_map.get(str(d.get('inb_prof') or '').strip().upper(), '')
                d['last_scan_date_display'] = d.get('last_scan_date') or 'N/A'
                d['days_since_scanned'] = 'N/A'

                scan_date_str = d.get('last_scan_date')
                if scan_date_str:
                    scan_date_str = str(scan_date_str).strip()
                    if scan_date_str and scan_date_str.lower() != 'none' and scan_date_str.lower() != 'nan':
                        for fmt in ('%m/%d/%Y', '%Y-%m-%d', '%d/%m/%Y', '%m/%d/%y'):
                            try:
                                scan_dt = datetime.strptime(scan_date_str, fmt).date()
                                delta = today - scan_dt
                                d['days_since_scanned'] = max(0, delta.days)
                                break
                            except ValueError:
                                continue
                drums.append(d)

            drums_count = len(drums)
            missed_in_win_inv_count = sum(
                1 for d in drums if str(d.get('win_sync_flag') or '').strip().upper() == 'MISSED_IN_WIN'
            )
            process_types = sorted(list(set([str(d['process_type']).strip().upper() for d in drums if d.get('process_type')])))
            loc_by_upper = {'AREA-3': 'Area-3'}
            for d in drums:
                raw_loc = str(d.get('location') or '').strip()
                if raw_loc:
                    key_u = raw_loc.upper()
                    if key_u not in loc_by_upper:
                        loc_by_upper[key_u] = raw_loc
            locations = sorted(loc_by_upper.values(), key=lambda x: x.upper())
            last_upload_row = conn.execute(
                "SELECT COALESCE(MAX(CASE WHEN COALESCE(vpi_confirmed, 1) = 1 THEN import_date END), MAX(import_date)) FROM drum_inventory"
            ).fetchone()
            last_upload = last_upload_row[0] if last_upload_row and last_upload_row[0] else 'NO DATA'
            vpi_uploaded_today = _has_vpi_upload_on_date(conn, date.today().isoformat())
            default_processed_date = _get_default_processed_date(conn)
            try:
                from deleted_bin_services import count_deleted_records
                deleted_drum_count = count_deleted_records(conn, 'drum_inventory')
            except Exception:
                deleted_drum_count = 0

        elif view == 'disposals':
            vpi_uploaded_today = _has_vpi_upload_on_date(conn, date.today().isoformat())
            default_processed_date = _get_default_processed_date(conn)
            try:
                from tonnage_services import is_tonnage_report_row
                report_dates_rows = conn.execute(
                    "SELECT DISTINCT processed_date, batch_id, inb_prof FROM vpi_disposal_log"
                ).fetchall()
                tonnage_report_dates = {
                    r['processed_date']
                    for r in report_dates_rows
                    if r['processed_date'] and is_tonnage_report_row(r['batch_id'], r['inb_prof'])
                }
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
                recent_vpi_batches = []
                for r in recent_batches_raw:
                    bd = dict(r)
                    is_rep = is_tonnage_report_row(bd.get('batch_id'), '')
                    bd['is_tonnage_report'] = is_rep
                    bd['is_superseded_by_report'] = (not is_rep) and (bd.get('processed_date') in tonnage_report_dates)
                    recent_vpi_batches.append(bd)
            except Exception as be:
                print(f"Warning loading recent_vpi_batches: {be}")
                recent_vpi_batches = []

        elif view == 'put_piles':
            put_pile_ctx = _load_put_piles_context(conn)

    return render_template('stu_hub.html', 
                           pipeline_loads=pipeline_loads, 
                           drums=drums, 
                           drums_count=drums_count,
                           pipeline_count=pipeline_count,
                           view=view, 
                           category=category, 
                           last_upload=last_upload,
                           las_trucks=las_trucks,
                           process_types=process_types,
                           locations=locations,
                           vpi_summary=vpi_summary,
                           default_processed_date=default_processed_date,
                           vpi_uploaded_today=vpi_uploaded_today,
                           mtd_disposals=mtd_disposals,
                           recent_vpi_batches=recent_vpi_batches,
                           put_pile_active_count=put_pile_active_count,
                           put_pile_ready_tons=put_pile_ready_tons,
                           put_pile_ctx=put_pile_ctx,
                           show_archived=show_archived,
                           pipeline_tab=pipeline_tab,
                           pipeline_kpis=pipeline_kpis,
                           missed_in_win_inv_count=missed_in_win_inv_count,
                           deleted_drum_count=deleted_drum_count,
                           drum_alerts=drum_alerts)

@stu_bp.route('/stu/put_piles')
def stu_put_piles_redirect():
    return redirect(url_for('stu_bp.stu_hub', view='put_piles'))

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

        temp_dir = _get_temp_uploads_dir()
        # Sweep stale temporary PDFs older than 12 hours
        try:
            cutoff_ts = time.time() - (12 * 3600)
            for fname_old in os.listdir(temp_dir):
                fpath_old = os.path.join(temp_dir, fname_old)
                if os.path.isfile(fpath_old) and os.path.getmtime(fpath_old) < cutoff_ts:
                    try:
                        os.remove(fpath_old)
                    except OSError:
                        pass
        except OSError:
            pass
        temp_filename = f"{uuid.uuid4().hex}.pdf"
        temp_filepath = os.path.join(temp_dir, temp_filename)
        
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

    temp_filepath = _resolve_safe_temp_pdf_path(pdf_filename)
    if not temp_filepath:
        return "Invalid temporary PDF filename.", 400
    try:
        with open(temp_filepath, 'rb') as f:
            file_bytes = f.read()
    except FileNotFoundError:
        return "Temporary file lost. Please start over and re-upload the PDF.", 400

    raw_drums = json.loads(selected_drums_json)
    job_name = load_number
    safe_zip_job = re.sub(r'[^A-Za-z0-9_.-]+', '_', str(job_name or 'LOAD')).strip('_') or 'LOAD'
    respect_manual = any('is_sampled' in d for d in raw_drums)

    with closing(get_db_connection()) as conn:
        picklist_data, total_samples = stu_services.process_drums(
            conn, raw_drums, commit_audit=True, respect_manual_picks=respect_manual
        )
        
        receipt_hist_rows = []
        pkt_rec_date = stu_services.resolve_drum_received_date(None, job_name, date.today().isoformat())
        for d in picklist_data:
            existing = conn.execute("SELECT id FROM drum_inventory WHERE track_no = ?", (d['drum_id'],)).fetchone()
            mline_val = str(d.get('manifest_line') or '1').strip()
            csize_val = str(d.get('container_size') or '').strip()
            disp_prof_val = str(d.get('display_profile') or d.get('profile') or '').strip()
            raw_prof_val = str(d.get('raw_profile') or d.get('profile') or '').strip()
            is_inter_int = 1 if d.get('is_inter') else 0
            try:
                lbl_wt_val = float(d.get('label_weight') or 0.0)
                lbl_wt_val = round(lbl_wt_val, 2) if lbl_wt_val > 0 else 0.0
            except (ValueError, TypeError):
                lbl_wt_val = 0.0
            lbl_meta_raw = d.get('label_meta_json')
            if not lbl_meta_raw and isinstance(d.get('label_meta'), dict) and any(d.get('label_meta').values()):
                try:
                    lbl_meta_raw = json.dumps(d['label_meta'], separators=(',', ':'))
                except Exception:
                    lbl_meta_raw = ''
            lbl_meta_val = str(lbl_meta_raw or '').strip()
            if not existing:
                conn.execute(
                    "INSERT INTO drum_inventory "
                    "(track_no, inb_prof, manifest, process_type, weight, ph, age, voc_ppm, voc_weight, "
                    "import_date, job_id, status, manifest_line, container_size, display_profile, raw_profile, is_inter, label_weight, label_meta_json, "
                    "vpi_confirmed, local_coded, win_sync_flag) "
                    "VALUES (?, ?, ?, 'PENDING SAMPLING', 0, 0, 0, 0, 0, ?, ?, 'PLANT RECEIVED', ?, ?, ?, ?, ?, ?, ?, 0, 0, '')",
                    (d['drum_id'], d['profile'], d['manifest'], date.today().isoformat(), job_name,
                     mline_val, csize_val, disp_prof_val, raw_prof_val, is_inter_int, lbl_wt_val, lbl_meta_val),
                )
            else:
                conn.execute('''
                    UPDATE drum_inventory 
                    SET job_id = ?, 
                        process_type = CASE
                            WHEN COALESCE(vpi_confirmed, 0) = 1
                                 AND UPPER(TRIM(COALESCE(process_type, ''))) NOT IN ('', 'UNCODED', 'PENDING SAMPLING', 'TESTED')
                            THEN process_type
                            ELSE 'PENDING SAMPLING'
                        END,
                        manifest = COALESCE(NULLIF(manifest, ''), ?),
                        inb_prof = COALESCE(NULLIF(inb_prof, ''), ?),
                        manifest_line = COALESCE(NULLIF(?, ''), manifest_line),
                        container_size = COALESCE(NULLIF(?, ''), container_size),
                        display_profile = COALESCE(NULLIF(?, ''), display_profile),
                        raw_profile = COALESCE(NULLIF(?, ''), raw_profile),
                        is_inter = CASE WHEN ? = 1 THEN 1 ELSE COALESCE(is_inter, 0) END,
                        label_weight = CASE WHEN ? > 0 THEN ? ELSE COALESCE(label_weight, 0.0) END,
                        label_meta_json = COALESCE(NULLIF(?, ''), label_meta_json)
                    WHERE id = ?
                ''', (job_name, d.get('manifest'), d.get('profile'),
                      mline_val, csize_val, disp_prof_val, raw_prof_val, is_inter_int, lbl_wt_val, lbl_wt_val, lbl_meta_val, existing['id']))

            receipt_hist_rows.append({
                'track_no': d['drum_id'],
                'inb_prof': d['profile'],
                'raw_profile': raw_prof_val,
                'display_profile': disp_prof_val,
                'manifest': d.get('manifest'),
                'manifest_line': mline_val,
                'job_id': job_name,
                'weight_lbs': 0.0,
                'label_weight': lbl_wt_val,
                'label_meta_json': lbl_meta_val,
                'received_date': pkt_rec_date,
                'process_type': 'PENDING SAMPLING',
                'status': 'PLANT RECEIVED',
                'container_size': csize_val,
                'is_inter': is_inter_int,
            })

        stu_services.upsert_drum_receipt_history(conn, receipt_hist_rows)
                
        for p in picklist_data:
            if p.get('is_sampled') == 'Yes':
                
                existing_lab = conn.execute("SELECT id FROM drum_lab_queue WHERE drum_id = ? AND status != 'COMPLETED'", (p['drum_id'],)).fetchone()
                if not existing_lab:
                    conn.execute('''
                        INSERT INTO drum_lab_queue (job_id, drum_id, profile, manifest, tests_required, status, sample_num, waste_code, created_at)
                        VALUES (?, ?, ?, ?, ?, 'PENDING', ?, ?, ?)
                    ''', (job_name, p['drum_id'], p['profile'], p['manifest'], p.get('voc_testing_trigger', 'FingerPrint'), p.get('sample_num', ''), p.get('waste_code', ''), datetime.now().isoformat()))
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

        import receiving_report_pdf
        rr_data = receiving_report_pdf.build_load_receiving_reports_data(conn, job_name, picklist_data=picklist_data)

    memory_zip = BytesIO()
    with zipfile.ZipFile(memory_zip, 'w', zipfile.ZIP_DEFLATED) as zf:
        picklist_buffer = BytesIO()
        stu_services.create_pdf_report(picklist_buffer, f"Drum Sampling Pick List - {job_name}", picklist_data, total_samples)
        zf.writestr(f"Picklist_{safe_zip_job}.pdf", picklist_buffer.getvalue())

        lab_buffer = BytesIO()
        stu_services.create_lab_sheet_pdf(lab_buffer, job_name, picklist_data)
        zf.writestr(f"LabBenchSheet_{safe_zip_job}.pdf", lab_buffer.getvalue())

        rr_buffer = BytesIO()
        receiving_report_pdf.generate_receiving_reports_pdf(rr_buffer, rr_data)
        zf.writestr(f"ReceivingReports_{safe_zip_job}.pdf", rr_buffer.getvalue())

        df = pd.DataFrame(picklist_data)
        excel_io = BytesIO()
        with pd.ExcelWriter(excel_io, engine='openpyxl') as writer:
            cols = [
                "sample_num", "drum_id", "manifest", "manifest_line", "profile",
                "display_profile", "generator", "waste_code", "container_size",
                "label_weight", "voc_testing_trigger", "accumulation_date", "is_sampled",
            ]
            exist_cols = [c for c in cols if c in df.columns]
            df[exist_cols].to_excel(writer, index=False, sheet_name='Data')
            ws = writer.sheets['Data']
            ws.page_setup.fitToPage = True
            ws.page_setup.fitToWidth = 1
            ws.page_setup.fitToHeight = 0
            ws.page_setup.orientation = 'landscape'
        zf.writestr(f"Data_{safe_zip_job}.xlsx", excel_io.getvalue())

        annotated_buffer = BytesIO()
        stu_services.create_annotated_pdf(BytesIO(file_bytes), annotated_buffer, picklist_data)
        if annotated_buffer.getvalue():
            zf.writestr(f"LABELS_{safe_zip_job}_Marked.pdf", annotated_buffer.getvalue())

    if os.path.exists(temp_filepath):
        os.remove(temp_filepath)

    # Persist packet ZIP for later re-download from the Active Pipeline
    try:
        packet_path = _get_packet_filepath(job_name)
        os.makedirs(os.path.dirname(packet_path), exist_ok=True)
        with open(packet_path, 'wb') as pf:
            pf.write(memory_zip.getvalue())
        _invalidate_packet_dir_cache()
    except Exception as e:
        print(f"Warning saving persistent sampling packet: {e}")

    memory_zip.seek(0)
    return send_file(memory_zip, mimetype='application/zip', as_attachment=True, download_name=f"Drum_Sampling_{safe_zip_job}.zip")

@stu_bp.route('/stu/packet/<path:job_id>')
def download_saved_sampling_packet(job_id):
    packet_path = _get_packet_filepath(job_id)
    if not os.path.exists(packet_path):
        return "Sampling packet not found for this load.", 404
    return send_file(packet_path, mimetype='application/zip', as_attachment=True, download_name=os.path.basename(packet_path))


@stu_bp.route('/stu/receiving_reports/<path:job_id>')
def download_load_receiving_reports(job_id):
    """Generate or reprint the multi-manifest Landscape Waste Receiving Reports PDF live from SQLite."""
    import receiving_report_pdf
    clean_job = str(job_id or '').strip()
    if not clean_job:
        return "Missing load number.", 400

    with closing(get_db_connection()) as conn:
        rr_data = receiving_report_pdf.build_load_receiving_reports_data(conn, clean_job, picklist_data=None)

    if rr_data['total_drums'] == 0:
        return f"No drum records found for load '{clean_job}'.", 404

    pdf_buf = BytesIO()
    receiving_report_pdf.generate_receiving_reports_pdf(pdf_buf, rr_data)
    pdf_buf.seek(0)

    import re as _re
    safe_job = _re.sub(r'[^A-Za-z0-9._-]+', '_', clean_job).strip('_') or 'Load'
    as_attach = str(request.args.get('download', '')).strip().lower() in ('1', 'true', 'yes')
    return send_file(
        pdf_buf,
        mimetype='application/pdf',
        as_attachment=as_attach,
        download_name=f"ReceivingReports_{safe_job}.pdf",
    )


@stu_bp.route('/stu/bench_sheet/<path:job_id>')
def download_load_bench_sheet(job_id):
    """Generate LabBenchSheet_<Load>.pdf fresh from SQLite (ensuring Section 4 CNIA/D80L & latest CP-1/lab fields),
    falling back to any saved packet ZIP only if live DB has no records for this load."""
    clean_job = str(job_id or '').strip()
    if not clean_job:
        return "Missing load number.", 400

    safe_job = re.sub(r'[^A-Za-z0-9._-]+', '_', clean_job).strip('_') or 'Load'
    as_attach = str(request.args.get('download', '')).strip().lower() in ('1', 'true', 'yes')

    with closing(get_db_connection()) as conn:
        live_rows = stu_services.build_live_load_picklist_rows(conn, clean_job)

    if live_rows:
        pdf_buf = BytesIO()
        stu_services.create_lab_sheet_pdf(pdf_buf, clean_job, live_rows)
        if pdf_buf.tell() > 0:
            pdf_buf.seek(0)
            return send_file(
                pdf_buf,
                mimetype='application/pdf',
                as_attachment=as_attach,
                download_name=f"LabBenchSheet_{safe_job}.pdf",
            )

    packet_path = _get_packet_filepath(clean_job)
    if os.path.exists(packet_path):
        try:
            with zipfile.ZipFile(packet_path, 'r') as zf:
                match_name = next((n for n in zf.namelist() if n.startswith('LabBenchSheet_') and n.endswith('.pdf')), None)
                if match_name:
                    raw_pdf = zf.read(match_name)
                    if raw_pdf:
                        return send_file(
                            BytesIO(raw_pdf),
                            mimetype='application/pdf',
                            as_attachment=as_attach,
                            download_name=f"LabBenchSheet_{safe_job}.pdf",
                        )
        except Exception:
            pass

    return f"No lab bench sheet entries found for load '{clean_job}'.", 404


@stu_bp.route('/stu/picklist/<path:job_id>')
def download_load_picklist(job_id):
    """Generate the refreshed Flush Ledger Trailer Sampling Picklist PDF live from SQLite."""
    clean_job = str(job_id or '').strip()
    if not clean_job:
        return "Missing load number.", 400

    with closing(get_db_connection()) as conn:
        live_rows = stu_services.build_live_load_picklist_rows(conn, clean_job)

    if not live_rows:
        return f"No drum records found for load '{clean_job}'.", 404

    total_samples = sum(1 for r in live_rows if r.get('is_sampled') == 'Yes')
    pdf_buf = BytesIO()
    stu_services.create_pdf_report(pdf_buf, f"Drum Sampling Pick List - {clean_job}", live_rows, total_samples)
    pdf_buf.seek(0)

    safe_job = re.sub(r'[^A-Za-z0-9._-]+', '_', clean_job).strip('_') or 'Load'
    as_attach = str(request.args.get('download', '')).strip().lower() in ('1', 'true', 'yes')
    return send_file(
        pdf_buf,
        mimetype='application/pdf',
        as_attachment=as_attach,
        download_name=f"Picklist_{safe_job}.pdf",
    )

def _read_vpi_csv_dataframe(raw_bytes):
    """Parse a WinWeb VPI CSV into a DataFrame, tolerating unescaped double quotes inside WinWeb quoted fields.

    WinWeb's CSV exporter wraps every field in double quotes ("a","b","c") without RFC-4180 escaping
    internal double quotes (e.g. Special Handling: "Use Water Truck..., compacting..."), which causes
    pandas' strict C tokenizer to split mid-field on commas inside the unescaped quote or swallow rows
    on an odd unescaped quote (e.g. 2" bung).
    """
    import csv
    from io import StringIO

    text = None
    for enc in ('utf-8-sig', 'utf-8', 'cp1252', 'latin1'):
        try:
            text = raw_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        text = raw_bytes.decode('latin1', errors='replace')

    def _try_parse_winweb_quoted(csv_text):
        raw_lines = [ln for ln in csv_text.splitlines() if ln.strip() != '']
        if not raw_lines:
            return None, False
        hdr = raw_lines[0].strip()
        if not (hdr.startswith('"') and hdr.endswith('"') and '","' in hdr):
            return None, False
        headers = [c.replace('""', '"').strip() for c in hdr[1:-1].split('","')]
        expected_cols = len(headers)
        if expected_cols < 2:
            return None, False

        rows = []
        buf = ''
        had_overflow_split = False
        for raw_ln in raw_lines[1:]:
            buf = f"{buf}\n{raw_ln}" if buf else raw_ln
            stripped = buf.strip()
            if not stripped.startswith('"'):
                return None, False
            if not stripped.endswith('"'):
                continue
            parts = stripped[1:-1].split('","')
            if len(parts) < expected_cols:
                continue
            if len(parts) > expected_cols:
                had_overflow_split = True
                parts = parts[:expected_cols - 1] + ['","'.join(parts[expected_cols - 1:])]
            rows.append([p.replace('""', '"') for p in parts])
            buf = ''

        if buf.strip():
            return None, False

        out = StringIO()
        writer = csv.writer(out, quoting=csv.QUOTE_MINIMAL)
        writer.writerow(headers)
        writer.writerows(rows)
        out.seek(0)
        return pd.read_csv(out, index_col=False), had_overflow_split

    winweb_df, had_overflow_split = _try_parse_winweb_quoted(text)
    if winweb_df is not None and not had_overflow_split:
        return winweb_df

    strict_df = None
    strict_err = None
    try:
        strict_df = pd.read_csv(StringIO(text), index_col=False)
    except Exception as exc:
        strict_err = exc

    if winweb_df is not None:
        if strict_df is None or len(winweb_df) > len(strict_df):
            return winweb_df
        return strict_df

    if strict_df is not None:
        return strict_df

    sanitized_lines = [
        re.sub(r'(?<!^)(?<!,)"(?!,)(?!$)', '""', ln)
        for ln in text.splitlines()
    ]
    try:
        return pd.read_csv(StringIO('\n'.join(sanitized_lines)), index_col=False)
    except Exception:
        raise strict_err


@stu_bp.route('/upload_vpi', methods=['POST'])
def upload_vpi():
    if 'vpi_file' not in request.files: return "No file uploaded", 400
    file = request.files['vpi_file']
    if file.filename == '': return "No file selected", 400
    
    filename = file.filename.lower()
    try:
        if filename.endswith('.csv'):
            raw_bytes = file.read()
            df = _read_vpi_csv_dataframe(raw_bytes)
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

            # Exclude track numbers intentionally deleted into the Recently Deleted bin
            # so mis-scans or small bulk loads do not reappear on subsequent VPI uploads.
            try:
                from deleted_bin_services import get_deleted_drum_track_numbers
                deleted_tracks = get_deleted_drum_track_numbers(conn)
                if deleted_tracks:
                    df = df[~df['Track No'].isin(deleted_tracks)]
            except Exception as del_ex:
                print(f"Warning checking deleted drum track numbers during VPI upload: {del_ex}")
            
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

            # Detect BEFORE overwriting drum_inventory whether a VPI export already ran earlier today
            today_iso_pre = date.today().isoformat()
            same_day_vpi_already_uploaded = _has_vpi_upload_on_date(conn, today_iso_pre)
            prior_operating_date = _get_default_processed_date(conn, ref_date=today_iso_pre, check_same_day_upload=False)

            conn.execute('DELETE FROM drum_inventory')
            
            # Query ONLY profiles present in this VPI upload (ordered so is_user_modified wins)
            unique_vpi_profs = sorted({
                str(p or '').strip().upper()
                for p in df['Inb Prof'].tolist()
                if str(p or '').strip()
            })
            voc_dict = {}
            for idx in range(0, len(unique_vpi_profs), 500):
                chunk = unique_vpi_profs[idx:idx + 500]
                ph_sql = ','.join(['?'] * len(chunk))
                for pr in conn.execute(
                    f"SELECT TRIM(UPPER(profile_number)) AS profile_number, voc_percentage FROM profiles "
                    f"WHERE TRIM(UPPER(profile_number)) IN ({ph_sql}) "
                    f"ORDER BY COALESCE(is_user_modified, 0) ASC, rowid ASC",
                    chunk,
                ).fetchall():
                    if pr['profile_number']:
                        voc_dict[pr['profile_number']] = pr['voc_percentage']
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

            # Pre-merge preserved pipeline metadata, statuses, AND all 15 auto-coding/final-tag columns in Python
            # before a single bulk INSERT (eliminates N+1 per-drum SQL loops and preserves Chemist coding across VPI uploads).
            from drum_tagging_rules import tag_code_to_vpi_process_type
            today_dt_vpi = date.today()
            today_str_vpi = today_dt_vpi.isoformat()
            preserve_pipeline = request.form.get('preserve_pipeline') == '1'
            merged_pipeline_count = 0
            imported_tracks_upper = set()
            merged_rows = []
            missed_in_win_tracks = set()
            missed_in_win_batch_keys = set()

            # Pre-load lab queue rows already checked off / coded in WIN so we catch MISSED_IN_WIN on VPI upload
            lab_coded_by_track = {}
            try:
                for lqr in conn.execute("""
                    SELECT id, job_id, drum_id, profile, manifest, ph_result, voc_result,
                           final_tag_code, final_process_desc, tag_code, process_description,
                           coded_in_win, coding_status
                    FROM drum_lab_queue
                    WHERE COALESCE(coded_in_win, 0) = 1 OR coding_status = 'FINAL CODED'
                    ORDER BY id DESC
                """).fetchall():
                    dk = str(lqr['drum_id'] or '').strip().upper()
                    if dk and dk not in lab_coded_by_track:
                        lab_coded_by_track[dk] = dict(lqr)
            except Exception as lq_ex:
                print(f"Warning loading coded lab queue map: {lq_ex}")

            for rec in df.to_dict('records'):
                t_no = rec['Track No']
                t_up = str(t_no or '').strip().upper()
                imported_tracks_upper.add(t_up)
                curr_pt = _normalize_vpi_process_type(rec['Process Type'])
                vpi_is_uncoded = curr_pt in ('PENDING SAMPLING', 'UNCODED')
                final_pt_str = rec['Process Type']
                curr_wt = float(rec['Weight'] or 0)
                curr_ph = float(rec['pH'] or 0)
                curr_voc = float(rec['voc_ppm'] or 0)
                curr_voc_wt = float(rec['voc_weight'] or 0)
                curr_status = _default_status_for_process_type(rec['Process Type'])

                job_id_v = None
                manifest_v = None
                reject_notes_v = None
                outgoing_manifest_v = None
                manifest_line_v = None
                container_size_v = None
                display_profile_v = None
                raw_profile_v = None
                is_inter_v = 0
                label_weight_v = 0.0
                label_meta_v = ''

                # Auto-coding / final-tag columns
                auto_tag_v = None
                auto_proc_v = None
                final_tag_v = None
                final_proc_v = None
                tag_code_v = None
                proc_desc_v = None
                rule_id_v = None
                rule_expl_v = None
                tag_over_v = None
                stor_sugg_v = None
                has_warn_v = 0
                warn_json_v = None
                coding_status_v = None
                tag_by_v = None
                tag_at_v = None

                # VPI confirmation & bridge sync flags
                vpi_confirmed_v = 1
                local_coded_v = 0
                win_sync_flag_v = ''

                p = existing_map.get(t_up)
                lq_match = lab_coded_by_track.get(t_up)
                if p:
                    # Carry forward all 15 auto-coding/final-tag columns regardless of pipeline flags
                    auto_tag_v = p.get('auto_tag_code')
                    auto_proc_v = p.get('auto_process_desc')
                    final_tag_v = p.get('final_tag_code')
                    final_proc_v = p.get('final_process_desc')
                    tag_code_v = p.get('tag_code')
                    proc_desc_v = p.get('process_description')
                    rule_id_v = p.get('rule_id_triggered')
                    rule_expl_v = p.get('rule_explanation')
                    tag_over_v = p.get('tag_override_reason')
                    stor_sugg_v = p.get('storage_location_suggested')
                    has_warn_v = 1 if p.get('has_discrepancy_warning') else 0
                    warn_json_v = p.get('discrepancy_warnings_json')
                    coding_status_v = p.get('coding_status')
                    tag_by_v = p.get('tag_committed_by')
                    tag_at_v = p.get('tag_committed_at')

                    has_pipe_meta = any([
                        p.get('job_id'), p.get('manifest'), p.get('manifest_line'),
                        p.get('container_size'), p.get('display_profile'),
                        p.get('raw_profile'), p.get('is_inter'), p.get('label_weight'),
                        p.get('label_meta_json'), p.get('local_coded'),
                    ])
                    if has_pipe_meta:
                        if p.get('job_id') or p.get('manifest'):
                            merged_pipeline_count += 1
                        job_id_v = p.get('job_id')
                        manifest_v = p.get('manifest')
                        manifest_line_v = str(p.get('manifest_line') or '').strip() or None
                        container_size_v = str(p.get('container_size') or '').strip() or None
                        display_profile_v = str(p.get('display_profile') or '').strip() or None
                        raw_profile_v = str(p.get('raw_profile') or '').strip() or None
                        is_inter_v = 1 if p.get('is_inter') else 0
                        try:
                            label_weight_v = float(p.get('label_weight') or 0.0)
                        except (ValueError, TypeError):
                            label_weight_v = 0.0
                        label_meta_v = str(p.get('label_meta_json') or '').strip()
                        prev_ph = float(p.get('ph') or 0)
                        prev_voc = float(p.get('voc_ppm') or 0)
                        prev_pt = str(p.get('process_type') or '').strip().upper()
                        curr_ph = prev_ph if (curr_ph == 0 and prev_ph > 0) else curr_ph
                        curr_voc = prev_voc if (prev_voc > 0 and (prev_pt == 'TESTED' or p.get('job_id') or p.get('local_coded'))) else curr_voc
                        curr_voc_wt = curr_wt * curr_voc
                        if prev_pt == 'TESTED' and vpi_is_uncoded:
                            curr_pt = 'TESTED'
                            final_pt_str = 'TESTED'

                    prev_status = str(p.get('status') or '').strip().upper()
                    curr_pt_compact = _re.sub(r'[\s_-]+', '', curr_pt)
                    if prev_status == 'REJECTED':
                        curr_status = 'REJECTED'
                        reject_notes_v = p.get('reject_notes')
                        outgoing_manifest_v = p.get('outgoing_manifest')
                    elif prev_status in ('PASS', 'FAIL', 'DELETED'):
                        curr_status = prev_status
                    elif prev_status == 'ON PICKLIST':
                        if not vpi_is_uncoded:
                            curr_status = 'ON PICKLIST'
                    elif prev_status == 'ON HOLD':
                        if vpi_is_uncoded:
                            curr_status = 'ON HOLD'
                            curr_pt = 'OFFC'
                            final_pt_str = 'OFFC'
                        elif curr_pt_compact in _HOLD_COMPACT_CODES:
                            curr_status = 'ON HOLD'
                        # else: WIN assigned a non-hold official final code -> auto-graduate to FINAL CODED
                    elif prev_status == 'SAMPLED':
                        if vpi_is_uncoded:
                            curr_status = 'SAMPLED'
                        # else: WIN assigned an official process code -> auto-graduate to FINAL CODED
                    elif prev_status in ('RESAMPLE', 'MISSING'):
                        prev_pt_norm = _normalize_vpi_process_type(p.get('process_type'))
                        was_uncoded = prev_pt_norm in ('PENDING SAMPLING', 'UNCODED', 'TESTED', 'OFFC')
                        is_now_coded = not vpi_is_uncoded and curr_pt not in ('TESTED', 'OFFC')
                        if not (was_uncoded and is_now_coded):
                            curr_status = prev_status

                if lq_match:
                    if not job_id_v:
                        job_id_v = lq_match.get('job_id')
                    if not manifest_v:
                        manifest_v = lq_match.get('manifest')
                    if curr_ph == 0 and lq_match.get('ph_result') is not None:
                        try:
                            curr_ph = float(lq_match.get('ph_result') or 0)
                        except (ValueError, TypeError):
                            pass
                    if curr_voc == 0 and lq_match.get('voc_result') is not None:
                        try:
                            curr_voc = float(lq_match.get('voc_result') or 0)
                            curr_voc_wt = curr_wt * curr_voc
                        except (ValueError, TypeError):
                            pass
                    if not final_tag_v:
                        final_tag_v = lq_match.get('final_tag_code') or lq_match.get('tag_code')
                    if not final_proc_v:
                        final_proc_v = lq_match.get('final_process_desc') or lq_match.get('process_description')
                    if not tag_code_v:
                        tag_code_v = final_tag_v
                    if not proc_desc_v:
                        proc_desc_v = final_proc_v

                # Detect MISSED_IN_WIN: portal marked coded, yet VPI upload still reports UNCODED/PENDING SAMPLING
                was_locally_coded = bool(
                    (p and int(p.get('local_coded') or 0) == 1)
                    or (lq_match is not None)
                )
                if vpi_is_uncoded and was_locally_coded:
                    win_sync_flag_v = 'MISSED_IN_WIN'
                    local_coded_v = 1
                    missed_in_win_tracks.add(t_up)
                    if job_id_v and manifest_v and rec.get('Inb Prof'):
                        missed_in_win_batch_keys.add((
                            str(job_id_v).strip(),
                            str(manifest_v).strip().upper(),
                            str(rec['Inb Prof']).strip().upper(),
                        ))
                    prev_pt_norm = _normalize_vpi_process_type(p.get('process_type')) if p else 'UNCODED'
                    if prev_pt_norm not in ('PENDING SAMPLING', 'UNCODED'):
                        final_pt_str = p.get('process_type')
                    else:
                        mapped_pt = tag_code_to_vpi_process_type(final_tag_v or tag_code_v, final_proc_v or proc_desc_v)
                        final_pt_str = mapped_pt if mapped_pt else 'TESTED'
                    if curr_status == 'FINAL CODED':
                        curr_status = 'PLANT RECEIVED'
                elif not vpi_is_uncoded:
                    # VPI has an official process code -> VPI is authoritative; clear bridge/missed flags
                    local_coded_v = 0
                    win_sync_flag_v = ''

                loc_v = rec['location'] or (p.get('location') if p else None)
                merged_rows.append((
                    t_no, rec['Inb Prof'], final_pt_str,
                    curr_wt, curr_ph, rec['Age'], curr_voc, curr_voc_wt, today_str_vpi, curr_status,
                    loc_v, rec['last_scan_date'], job_id_v, manifest_v,
                    reject_notes_v, outgoing_manifest_v, manifest_line_v, container_size_v,
                    display_profile_v, raw_profile_v, is_inter_v, label_weight_v, label_meta_v,
                    auto_tag_v, auto_proc_v, final_tag_v, final_proc_v, tag_code_v, proc_desc_v,
                    rule_id_v, rule_expl_v, tag_over_v, stor_sugg_v, has_warn_v, warn_json_v,
                    coding_status_v, tag_by_v, tag_at_v,
                    vpi_confirmed_v, local_coded_v, win_sync_flag_v,
                ))

            # Append preserved pipeline & pre-VPI bridged drums absent from the new VPI feed
            if preserve_pipeline:
                for track_upper, p in existing_map.items():
                    if track_upper in imported_tracks_upper:
                        continue
                    if _should_preserve_absent_drum(p, today_dt_vpi, active_job_ids):
                        status_val = str(p.get('status') or '').strip().upper()
                        final_status = status_val if status_val else 'PLANT RECEIVED'
                        try:
                            pres_lbl_wt = float(p.get('label_weight') or 0.0)
                        except (ValueError, TypeError):
                            pres_lbl_wt = 0.0
                        pres_lbl_meta = str(p.get('label_meta_json') or '').strip()
                        pres_vpi_conf = p.get('vpi_confirmed')
                        if pres_vpi_conf is None:
                            pres_vpi_conf = 0 if _normalize_vpi_process_type(p.get('process_type')) == 'PENDING SAMPLING' else 1
                        merged_rows.append((
                            p['track_no'], p['inb_prof'], p['process_type'],
                            p['weight'], p['ph'], p['age'], p['voc_ppm'], p['voc_weight'],
                            p['import_date'], final_status, p.get('location'), p.get('last_scan_date'),
                            p.get('job_id'), p.get('manifest'), p.get('reject_notes'),
                            p.get('outgoing_manifest'), p.get('manifest_line'), p.get('container_size'),
                            p.get('display_profile'), p.get('raw_profile'), 1 if p.get('is_inter') else 0, pres_lbl_wt, pres_lbl_meta,
                            p.get('auto_tag_code'), p.get('auto_process_desc'), p.get('final_tag_code'),
                            p.get('final_process_desc'), p.get('tag_code'), p.get('process_description'),
                            p.get('rule_id_triggered'), p.get('rule_explanation'), p.get('tag_override_reason'),
                            p.get('storage_location_suggested'), 1 if p.get('has_discrepancy_warning') else 0,
                            p.get('discrepancy_warnings_json'), p.get('coding_status'),
                            p.get('tag_committed_by'), p.get('tag_committed_at'),
                            int(pres_vpi_conf or 0), int(p.get('local_coded') or 0), str(p.get('win_sync_flag') or ''),
                        ))

            if merged_rows:
                conn.executemany("""
                    INSERT INTO drum_inventory (
                        track_no, inb_prof, process_type, weight, ph, age, voc_ppm, voc_weight,
                        import_date, status, location, last_scan_date, job_id, manifest,
                        reject_notes, outgoing_manifest, manifest_line, container_size,
                        display_profile, raw_profile, is_inter, label_weight, label_meta_json,
                        auto_tag_code, auto_process_desc, final_tag_code, final_process_desc,
                        tag_code, process_description, rule_id_triggered, rule_explanation,
                        tag_override_reason, storage_location_suggested, has_discrepancy_warning,
                        discrepancy_warnings_json, coding_status, tag_committed_by, tag_committed_at,
                        vpi_confirmed, local_coded, win_sync_flag
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, merged_rows)

            # Sync drum_lab_queue against genuinely VPI-confirmed coded drums & MISSED_IN_WIN flags
            try:
                # 1. Clear MISSED_IN_WIN and auto-complete lab queue entries confirmed coded by VPI
                conn.execute("""
                    UPDATE drum_lab_queue
                    SET status = 'FINAL CODED', coded_in_win = 1, win_sync_flag = ''
                    WHERE TRIM(UPPER(drum_id)) IN (
                        SELECT TRIM(UPPER(track_no)) FROM drum_inventory
                        WHERE COALESCE(vpi_confirmed, 1) = 1
                          AND COALESCE(local_coded, 0) = 0
                          AND (status IN ('FINAL CODED', 'ON PICKLIST') OR UPPER(TRIM(COALESCE(process_type, ''))) NOT IN ('UNCODED', 'PENDING SAMPLING', 'TESTED', 'OFFC'))
                    )
                """)
                conn.execute("""
                    UPDATE drum_lab_queue
                    SET status = 'FINAL CODED', coded_in_win = 1, win_sync_flag = ''
                    WHERE job_id IN (
                        SELECT job_id FROM drum_inventory
                        WHERE job_id IS NOT NULL AND TRIM(job_id) != ''
                        GROUP BY job_id
                        HAVING COUNT(1) > 0
                           AND COUNT(CASE WHEN COALESCE(vpi_confirmed, 1) = 0 OR COALESCE(local_coded, 0) = 1 OR status NOT IN ('FINAL CODED', 'ON PICKLIST') THEN 1 END) = 0
                    ) AND (status != 'FINAL CODED' OR COALESCE(win_sync_flag, '') != '')
                """)
                # 2. Propagate MISSED_IN_WIN flags onto matching lab queue rows
                if missed_in_win_tracks:
                    for idx in range(0, len(missed_in_win_tracks), 400):
                        chunk = list(missed_in_win_tracks)[idx:idx + 400]
                        ph_sql = ','.join(['?'] * len(chunk))
                        conn.execute(
                            f"UPDATE drum_lab_queue SET win_sync_flag = 'MISSED_IN_WIN' WHERE TRIM(UPPER(drum_id)) IN ({ph_sql})",
                            chunk,
                        )
                if missed_in_win_batch_keys:
                    for b_job, b_man, b_prof in missed_in_win_batch_keys:
                        conn.execute(
                            """
                            UPDATE drum_lab_queue
                            SET win_sync_flag = 'MISSED_IN_WIN'
                            WHERE job_id = ? AND TRIM(UPPER(COALESCE(manifest, ''))) = ?
                              AND TRIM(UPPER(COALESCE(profile, ''))) = ?
                              AND (COALESCE(coded_in_win, 0) = 1 OR coding_status = 'FINAL CODED')
                            """,
                            (b_job, b_man, b_prof),
                        )
                # 3. Auto-close previously VPI-confirmed loads whose drums have ALL been disposed / left yard
                conn.execute("""
                    UPDATE drum_lab_queue
                    SET status = 'FINAL CODED'
                    WHERE status != 'FINAL CODED'
                      AND COALESCE(win_sync_flag, '') != 'MISSED_IN_WIN'
                      AND job_id IS NOT NULL AND TRIM(job_id) != ''
                      AND NOT EXISTS (
                          SELECT 1 FROM drum_inventory i
                          WHERE i.job_id = drum_lab_queue.job_id
                             OR TRIM(UPPER(i.track_no)) = TRIM(UPPER(drum_lab_queue.drum_id))
                      )
                      AND EXISTS (
                          SELECT 1 FROM drum_receipt_history h
                          WHERE h.job_id = drum_lab_queue.job_id
                            AND COALESCE(h.last_vpi_date, '') != ''
                      )
                """)
            except Exception as q_ex:
                print(f"Warning syncing lab queue with coded VPI inventory: {q_ex}")

            # Persist updated VPI weights & original received dates into permanent drum_receipt_history
            try:
                merged_inv_rows = conn.execute('''
                    SELECT track_no, inb_prof, raw_profile, display_profile, manifest, manifest_line,
                           job_id, weight, COALESCE(label_weight, 0.0) AS label_weight,
                           COALESCE(label_meta_json, '') AS label_meta_json, import_date,
                           last_scan_date, process_type, ph, voc_ppm, status, container_size, is_inter
                    FROM drum_inventory
                    WHERE UPPER(COALESCE(process_type, '')) NOT LIKE '%PUT%'
                ''').fetchall()
                vpi_history_rows = []
                today_iso = date.today().isoformat()
                for mr in merged_inv_rows:
                    t_up = str(mr['track_no'] or '').strip().upper()
                    prev_imp = existing_map.get(t_up, {}).get('import_date') or mr['import_date'] or today_iso
                    resolved_rec = stu_services.resolve_drum_received_date(
                        mr['last_scan_date'], mr['job_id'], prev_imp
                    )
                    wt_val = float(mr['weight'] or 0.0)
                    vpi_history_rows.append({
                        'track_no': mr['track_no'],
                        'inb_prof': mr['inb_prof'],
                        'raw_profile': mr['raw_profile'],
                        'display_profile': mr['display_profile'],
                        'manifest': mr['manifest'],
                        'manifest_line': mr['manifest_line'],
                        'job_id': mr['job_id'],
                        'weight_lbs': wt_val,
                        'label_weight': float(mr['label_weight'] or 0.0),
                        'label_meta_json': str(mr['label_meta_json'] or ''),
                        'weight_source': 'VPI' if wt_val > 0 else '',
                        'received_date': resolved_rec,
                        'last_vpi_date': today_iso if t_up in imported_tracks_upper else '',
                        'process_type': mr['process_type'],
                        'ph': mr['ph'],
                        'voc_ppm': mr['voc_ppm'],
                        'status': mr['status'],
                        'container_size': mr['container_size'],
                        'is_inter': mr['is_inter'],
                    })
                stu_services.upsert_drum_receipt_history(conn, vpi_history_rows)

                # Mark older absent 0-lb drums as automatically processed (no VPI weight)
                conn.execute("CREATE TEMP TABLE IF NOT EXISTS _tmp_vpi_seen_tracks (track_no TEXT PRIMARY KEY)")
                conn.execute("DELETE FROM _tmp_vpi_seen_tracks")
                if imported_tracks_upper:
                    conn.executemany(
                        "INSERT OR IGNORE INTO _tmp_vpi_seen_tracks (track_no) VALUES (?)",
                        [(t,) for t in imported_tracks_upper],
                    )
                conn.execute("""
                    UPDATE drum_receipt_history
                    SET weight_source = 'PROCESSED_NO_WT',
                        status = CASE WHEN COALESCE(status, '') IN ('', 'PLANT RECEIVED') THEN 'DISPOSED' ELSE status END,
                        updated_at = ?
                    WHERE COALESCE(weight_lbs, 0) <= 0
                      AND COALESCE(weight_source, '') IN ('', 'PENDING')
                      AND COALESCE(received_date, '') != ''
                      AND received_date < ?
                      AND TRIM(UPPER(track_no)) NOT IN (SELECT track_no FROM _tmp_vpi_seen_tracks)
                """, (datetime.now().isoformat(), today_iso))
                conn.execute("DROP TABLE IF EXISTS _tmp_vpi_seen_tracks")
            except Exception as hist_ex:
                print(f"Warning syncing drum_receipt_history on VPI upload: {hist_ex}")

            # Store import summary metrics in session for the UI banner
            new_tracks_count = len(imported_tracks_upper - existing_tracks_upper)
            cleared_count = len(existing_tracks_upper - imported_tracks_upper)
            preserved_count = 0
            if preserve_pipeline:
                preserved_count = len([
                    t for t in existing_tracks_upper
                    if t not in imported_tracks_upper
                    and _should_preserve_absent_drum(existing_map[t], today_dt_vpi, active_job_ids)
                ])
                cleared_count = max(0, cleared_count - preserved_count)

            # VPI Landfill Disposal Logging & Reconciliation
            raw_proc_date = request.form.get('processed_date', '').strip()
            auto_default_date = request.form.get('auto_default_date', '').strip()
            auto_shifted_to_today = False
            if not raw_proc_date:
                processed_date = today_iso_pre if same_day_vpi_already_uploaded else prior_operating_date
                auto_shifted_to_today = bool(same_day_vpi_already_uploaded)
            elif (
                same_day_vpi_already_uploaded
                and auto_default_date
                and raw_proc_date == auto_default_date
                and raw_proc_date == prior_operating_date
                and today_iso_pre != prior_operating_date
            ):
                # Submitted from a stale morning tab still holding the prior operating day default;
                # attribute same-day delta cleanly to today instead of stacking onto yesterday/Friday.
                processed_date = today_iso_pre
                auto_shifted_to_today = True
            else:
                processed_date = raw_proc_date
            batch_id = f"VPI_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
            now_iso = datetime.now().isoformat()

            # Sync active STU Put Piles with newly imported VPI PUT PILE weights/statuses
            try:
                active_pad_piles = conn.execute('''
                    SELECT id, TRIM(UPPER(track_no)) AS track_u, status, weight_tons
                    FROM stu_put_piles
                    WHERE is_active_on_pad = 1 AND track_no IS NOT NULL AND TRIM(track_no) != ''
                ''').fetchall()
                for ap in active_pad_piles:
                    t_u = ap['track_u']
                    if t_u in imported_tracks_upper:
                        vrow = conn.execute("SELECT weight FROM drum_inventory WHERE TRIM(UPPER(track_no)) = ?", (t_u,)).fetchone()
                        if vrow:
                            vw_lbs = float(vrow['weight'] or 0.0)
                            if vw_lbs > 0 and float(ap['weight_tons'] or 0.0) <= 0.0:
                                conn.execute(
                                    "UPDATE stu_put_piles SET weight_lbs = ?, weight_tons = ?, updated_at = ? WHERE id = ?",
                                    (vw_lbs, round(vw_lbs / 2000.0, 2), datetime.now().isoformat(), ap['id'])
                                )
                        if ap['status'] == 'READY_TO_RELEASE':
                            conn.execute("UPDATE drum_inventory SET status = 'PASS' WHERE TRIM(UPPER(track_no)) = ?", (t_u,))
                        elif ap['status'] == 'RETREAT':
                            conn.execute("UPDATE drum_inventory SET status = 'FAIL' WHERE TRIM(UPPER(track_no)) = ?", (t_u,))
            except Exception as sync_pp_ex:
                print(f"Warning syncing VPI with active put piles: {sync_pp_ex}")

            # Self-healing reconciliation: if any container previously marked as disposed reappears in WIN VPI,
            # remove it from vpi_disposal_log so it is never double-counted.
            # Keep GREEN_MAP_% rows authoritative when explicitly released via Green Map.
            reconciled_returned = 0
            try:
                conn.execute("CREATE TEMP TABLE IF NOT EXISTS _tmp_vpi_imported (track_no TEXT PRIMARY KEY)")
                conn.execute("DELETE FROM _tmp_vpi_imported")
                conn.executemany("INSERT OR IGNORE INTO _tmp_vpi_imported (track_no) VALUES (?)", [(t,) for t in imported_tracks_upper])
                rec_row = conn.execute("""
                    SELECT COUNT(1) FROM vpi_disposal_log v
                    JOIN _tmp_vpi_imported t ON TRIM(UPPER(v.track_no)) = t.track_no
                    WHERE v.batch_id NOT LIKE 'GREEN_MAP_%'
                """).fetchone()
                reconciled_returned = rec_row[0] if rec_row else 0
                if reconciled_returned > 0:
                    conn.execute("""
                        DELETE FROM vpi_disposal_log
                        WHERE TRIM(UPPER(track_no)) IN (SELECT track_no FROM _tmp_vpi_imported)
                          AND batch_id NOT LIKE 'GREEN_MAP_%'
                    """)
                conn.execute("DROP TABLE IF EXISTS _tmp_vpi_imported")
            except Exception as rx:
                print(f"Warning during VPI self-healing reconciliation: {rx}")

            try:
                existing_logged_tracks = {
                    r[0] for r in conn.execute(
                        "SELECT TRIM(UPPER(track_no)) FROM vpi_disposal_log"
                    ).fetchall() if r[0]
                }
            except Exception:
                existing_logged_tracks = set()

            try:
                retreat_pile_tracks = {
                    r[0] for r in conn.execute(
                        """
                        SELECT TRIM(UPPER(track_no)) FROM stu_put_piles
                        WHERE track_no IS NOT NULL AND TRIM(track_no) != ''
                          AND UPPER(TRIM(COALESCE(status, ''))) IN ('RETREAT', 'RELEASED_TO_STU')
                        """
                    ).fetchall() if r[0]
                }
            except Exception:
                retreat_pile_tracks = set()

            # Capture qualifying removed containers and put piles
            removed_tracks = existing_tracks_upper - imported_tracks_upper
            disposed_records = []
            disposed_drums_count = 0
            disposed_drums_tons = 0.0
            disposed_piles_count = 0
            disposed_piles_tons = 0.0
            skipped_already_logged = 0
            skipped_retreat_piles = 0

            for track_upper in removed_tracks:
                if track_upper in existing_logged_tracks:
                    skipped_already_logged += 1
                    continue  # Already credited to Unit 35 (Green Map or prior batch, case-insensitive)
                p = existing_map[track_upper]
                # Check if preserved in pipeline / pre-VPI bridge
                if preserve_pipeline and _should_preserve_absent_drum(p, today_dt_vpi, active_job_ids):
                    continue  # Retained in facility drum inventory, not disposed

                # Exclude retreated Put Piles (either marked FAIL in drum_inventory or RETREAT/RELEASED_TO_STU on Put Pile Map)
                p_status_up = str(p.get('status') or '').strip().upper()
                pt_norm_chk = _normalize_vpi_process_type(p.get('process_type'))
                if track_upper in retreat_pile_tracks or (p_status_up == 'FAIL' and 'PUT' in pt_norm_chk):
                    skipped_retreat_piles += 1
                    continue

                # Only VPI-confirmed Final Coded onsite drums & put piles with weight > 0 qualify for Unit 35 landfill estimation
                # (Excludes pre-VPI / local_coded, UNCODED / Plant Received, Stab 13 Offsite, Stab 15 Hold, FAIL/Retreat, Rejected, Deleted, Missing, Resample)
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
                    track_upper,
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
                    INSERT OR IGNORE INTO vpi_disposal_log (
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
                'skipped_already_logged': skipped_already_logged,
                'skipped_retreat_piles': skipped_retreat_piles,
                'same_day_refresh': same_day_vpi_already_uploaded,
                'auto_shifted_to_today': auto_shifted_to_today,
                'missed_in_win_count': len(missed_in_win_tracks),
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

@stu_bp.route('/clear_stale_drums', methods=['POST'])
@stu_bp.route('/stu/clear_stale_drums', methods=['POST'])
def clear_stale_drums():
    from routes_admin import is_admin_authenticated
    if not is_admin_authenticated():
        if request.is_json:
            return jsonify({'status': 'error', 'success': False, 'error': 'Admin authentication required.', 'login_url': '/admin/login'}), 401
        flash("Admin authentication required to purge stale drum inventory.", "warning")
        return redirect(url_for('admin_bp.admin_login', next=url_for('stu_bp.stu_hub', view='inventory')))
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
    mark_picklist = str(request.form.get('mark_picklist', '0')).strip().lower() in ('1', 'true', 'yes', 'on')
    if not selected_ids: return "No drums selected for export", 400
        
    placeholders = ','.join('?' for _ in selected_ids)
    picklist_updated_ids = []
    with closing(get_db_connection()) as conn:
        df = pd.read_sql_query(f"SELECT track_no, inb_prof, process_type, location, weight, ph, age, voc_ppm, voc_weight FROM drum_inventory WHERE id IN ({placeholders}) ORDER BY age DESC", conn, params=selected_ids)
        if not df.empty and mark_picklist:
            eligible_rows = conn.execute(
                f"SELECT id FROM drum_inventory WHERE id IN ({placeholders}) AND UPPER(TRIM(COALESCE(status, ''))) = 'FINAL CODED'",
                selected_ids,
            ).fetchall()
            picklist_updated_ids = [str(r['id']) for r in eligible_rows]
            if picklist_updated_ids:
                upd_ph = ','.join('?' for _ in picklist_updated_ids)
                conn.execute(
                    f"UPDATE drum_inventory SET status = 'ON PICKLIST' WHERE id IN ({upd_ph})",
                    picklist_updated_ids,
                )
                conn.commit()
        
    if df.empty: return "No data found", 400
    df.rename(columns={'track_no': 'Track No', 'inb_prof': 'Inb Prof', 'process_type': 'Process Type', 'location': 'Location', 'weight': 'Weight', 'ph': 'pH', 'age': 'Age', 'voc_ppm': 'VOC', 'voc_weight': 'VOC Weight'}, inplace=True)
    df.insert(0, ' ', '')
    
    output = BytesIO()
    clean_category = category.replace('_', ' ')
    date_str = date.today().strftime('%m-%d-%Y')
    
    from domain_metrics import sanitize_excel_sheet_title
    safe_sheet = sanitize_excel_sheet_title(category, default='STU_Export')
    with pd.ExcelWriter(output, engine='openpyxl') as writer:
        df.to_excel(writer, index=False, startrow=1, sheet_name=safe_sheet)
        worksheet = writer.sheets[safe_sheet]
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
    resp = send_file(output, as_attachment=True, download_name=export_filename, mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    resp.headers['X-Picklist-Updated-Ids'] = ','.join(picklist_updated_ids)
    resp.headers['X-Picklist-Updated-Count'] = str(len(picklist_updated_ids))
    return resp


def _apply_drum_status_update(conn, drum_id, target_status, notes='', manifest='', location_val=''):
    """Apply a single drum status change, syncing UNCODED <-> OFFC automatically when moving on/off ON HOLD."""
    target_up = str(target_status or '').strip().upper()
    row = conn.execute("SELECT status, process_type FROM drum_inventory WHERE id = ?", (drum_id,)).fetchone()
    if not row:
        return target_up, None, (location_val or None)
    cur_pt = _normalize_vpi_process_type(row['process_type'])
    new_pt = None
    updated_loc = None

    if target_up == 'REJECTED':
        if cur_pt == 'OFFC':
            new_pt = 'UNCODED'
        if location_val:
            if new_pt:
                conn.execute(
                    "UPDATE drum_inventory SET status = 'REJECTED', process_type = ?, reject_notes = ?, outgoing_manifest = ?, location = ? WHERE id = ?",
                    (new_pt, notes, manifest, location_val, drum_id),
                )
            else:
                conn.execute(
                    "UPDATE drum_inventory SET status = 'REJECTED', reject_notes = ?, outgoing_manifest = ?, location = ? WHERE id = ?",
                    (notes, manifest, location_val, drum_id),
                )
            updated_loc = location_val
        else:
            if new_pt:
                conn.execute(
                    "UPDATE drum_inventory SET status = 'REJECTED', process_type = ?, reject_notes = ?, outgoing_manifest = ? WHERE id = ?",
                    (new_pt, notes, manifest, drum_id),
                )
            else:
                conn.execute(
                    "UPDATE drum_inventory SET status = 'REJECTED', reject_notes = ?, outgoing_manifest = ? WHERE id = ?",
                    (notes, manifest, drum_id),
                )
    elif target_up == 'ON HOLD':
        if cur_pt in ('UNCODED', 'PENDING SAMPLING', ''):
            new_pt = 'OFFC'
            conn.execute(
                "UPDATE drum_inventory SET status = 'ON HOLD', process_type = ?, reject_notes = NULL, outgoing_manifest = NULL WHERE id = ?",
                (new_pt, drum_id),
            )
        else:
            conn.execute(
                "UPDATE drum_inventory SET status = 'ON HOLD', reject_notes = NULL, outgoing_manifest = NULL WHERE id = ?",
                (drum_id,),
            )
    else:
        if cur_pt == 'OFFC':
            new_pt = 'UNCODED'
            conn.execute(
                "UPDATE drum_inventory SET status = ?, process_type = ?, reject_notes = NULL, outgoing_manifest = NULL WHERE id = ?",
                (target_up, new_pt, drum_id),
            )
        else:
            conn.execute(
                "UPDATE drum_inventory SET status = ?, reject_notes = NULL, outgoing_manifest = NULL WHERE id = ?",
                (target_up, drum_id),
            )
    return target_up, (new_pt if new_pt is not None else cur_pt), updated_loc


@stu_bp.route('/drum_action', methods=['POST'])
@stu_bp.route('/stu/drum_action', methods=['POST'])
def drum_action():
    drum_id = request.form.get('drum_id')
    action = request.form.get('action') # 'RESAMPLE', 'REJECT', 'UPDATE_STATUS', or 'UPDATE_LOCATION'
    notes = request.form.get('reject_notes', '')
    manifest = request.form.get('outgoing_manifest', '')
    has_location_field = 'location' in request.form
    location_val = request.form.get('location', '').strip()[:60] if has_location_field else ''
    
    new_status = None
    new_process_type = None
    updated_location = None
    with closing(get_db_connection()) as conn:
        if action == 'RESAMPLE':
            drum = conn.execute("SELECT status, process_type FROM drum_inventory WHERE id = ?", (drum_id,)).fetchone()
            if drum:
                cur_pt = _normalize_vpi_process_type(drum['process_type'])
                if drum['status'] == 'RESAMPLE':
                    new_status = _default_status_for_process_type(drum['process_type'])
                else:
                    new_status = 'RESAMPLE'
                if cur_pt == 'OFFC':
                    new_process_type = 'UNCODED'
                    conn.execute("UPDATE drum_inventory SET status = ?, process_type = ? WHERE id = ?", (new_status, new_process_type, drum_id))
                else:
                    new_process_type = cur_pt
                    conn.execute("UPDATE drum_inventory SET status = ? WHERE id = ?", (new_status, drum_id))
        elif action == 'REJECT':
            new_status, new_process_type, updated_location = _apply_drum_status_update(
                conn, drum_id, 'REJECTED', notes=notes, manifest=manifest, location_val=location_val
            )
        elif action == 'UPDATE_LOCATION':
            loc_to_save = location_val or None
            conn.execute("UPDATE drum_inventory SET location = ? WHERE id = ?", (loc_to_save, drum_id))
            updated_location = loc_to_save or ''
        elif action == 'UPDATE_STATUS':
            target_status = request.form.get('status')
            new_status, new_process_type, updated_location = _apply_drum_status_update(
                conn, drum_id, target_status, notes=notes, manifest=manifest, location_val=location_val
            )
        conn.commit()
        
    if request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        resp_payload = {
            "status": "success", 
            "drum_id": drum_id, 
            "action": action, 
            "new_status": new_status,
            "reject_notes": notes,
            "outgoing_manifest": manifest
        }
        if new_process_type is not None:
            resp_payload["new_process_type"] = new_process_type
        if updated_location is not None:
            resp_payload["location"] = updated_location
        return jsonify(resp_payload)
    return redirect(url_for('stu_bp.stu_hub', view='inventory'))

@stu_bp.route('/stu/put_pile_action', methods=['POST'])
def put_pile_action():
    drum_id = request.form.get('drum_id')
    action = request.form.get('action') # 'PASS' or 'FAIL'
    recipe = request.form.get('recipe', '')
    notes = request.form.get('notes', '')
    
    with closing(get_db_connection()) as conn:
        drum = conn.execute("SELECT track_no FROM drum_inventory WHERE id = ?", (drum_id,)).fetchone()
        track_no = str(drum['track_no']).strip() if drum and drum['track_no'] else 'UNKNOWN'
        track_u = track_no.upper()
        
        if action == 'PASS':
            conn.execute("UPDATE drum_inventory SET status = 'PASS' WHERE id = ?", (drum_id,))
            if track_u and track_u != 'UNKNOWN':
                conn.execute("""
                    UPDATE stu_put_piles
                    SET status = 'READY_TO_RELEASE', updated_at = ?
                    WHERE is_active_on_pad = 1 AND TRIM(UPPER(track_no)) = ?
                """, (datetime.now().isoformat(), track_u))
        elif action == 'FAIL':
            conn.execute("UPDATE drum_inventory SET status = 'FAIL' WHERE id = ?", (drum_id,))
            linked_pile = None
            if track_u and track_u != 'UNKNOWN':
                linked_pile = conn.execute("""
                    SELECT id, batch_label, retreat_count FROM stu_put_piles
                    WHERE is_active_on_pad = 1 AND TRIM(UPPER(track_no)) = ?
                    LIMIT 1
                """, (track_u,)).fetchone()
                if linked_pile:
                    new_rc = int(linked_pile['retreat_count'] or 0) + 1
                    conn.execute("""
                        UPDATE stu_put_piles
                        SET status = 'RETREAT', retreat_count = ?, updated_at = ?
                        WHERE id = ?
                    """, (new_rc, datetime.now().isoformat(), linked_pile['id']))
            conn.execute("""
                INSERT INTO put_pile_retreats (track_no, retreat_date, recipe, notes, pile_id, batch_label, retreat_cycle, action_type)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                track_no,
                date.today().isoformat(),
                recipe,
                notes,
                linked_pile['id'] if linked_pile else None,
                linked_pile['batch_label'] if linked_pile else None,
                (int(linked_pile['retreat_count'] or 0) + 1) if linked_pile else 1,
                'RETREAT',
            ))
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


_ALLOWED_BULK_STATUSES = {
    'PLANT RECEIVED',
    'SAMPLED',
    'ON HOLD',
    'RESAMPLE',
    'FINAL CODED',
    'ON PICKLIST',
    'MISSING',
}


@stu_bp.route('/stu/bulk_status', methods=['POST'])
def bulk_status():
    """Update status for multiple checked drums at once, preserving ON HOLD <-> OFFC sync rules."""
    if request.is_json:
        data = request.get_json(silent=True) or {}
        drum_ids = data.get('selected_drums', [])
        target_status = str(data.get('status') or '').strip().upper()
    else:
        drum_ids = request.form.getlist('selected_drums')
        target_status = str(request.form.get('status') or '').strip().upper()

    if target_status not in _ALLOWED_BULK_STATUSES:
        return jsonify({"status": "error", "error": f"Unsupported bulk status: {target_status}"}), 400
    if not drum_ids:
        return jsonify({"status": "success", "updated": []})

    updated = []
    with closing(get_db_connection()) as conn:
        for d_id in drum_ids:
            row = conn.execute("SELECT status, process_type FROM drum_inventory WHERE id = ?", (d_id,)).fetchone()
            if not row:
                continue
            if target_status == 'RESAMPLE':
                eff_target = _default_status_for_process_type(row['process_type']) if str(row['status'] or '').strip().upper() == 'RESAMPLE' else 'RESAMPLE'
            else:
                eff_target = target_status
            new_st, new_pt, _ = _apply_drum_status_update(conn, d_id, eff_target)
            if new_st:
                updated.append({
                    "id": str(d_id),
                    "status": new_st,
                    "new_status": new_st,
                    "new_process_type": new_pt,
                })
        conn.commit()

    return jsonify({"status": "success", "updated": updated})


@stu_bp.route('/stu/delete_drums', methods=['POST'])
def delete_drums():
    """Soft-delete one or more containers from drum_inventory into Recently Deleted bin."""
    if request.is_json:
        data = request.get_json(silent=True) or {}
        raw_ids = data.get('drum_ids')
        if raw_ids is None:
            raw_ids = data.get('selected_drums') or []
    else:
        raw_ids = request.form.getlist('selected_drums')
        if not raw_ids and request.form.get('drum_id'):
            raw_ids = [request.form.get('drum_id')]

    drum_ids = []
    seen_ids = set()
    for val in raw_ids:
        try:
            d_int = int(str(val).strip())
        except (TypeError, ValueError):
            continue
        if d_int > 0 and d_int not in seen_ids:
            seen_ids.add(d_int)
            drum_ids.append(d_int)

    if not drum_ids:
        return jsonify({"status": "error", "error": "No valid drums selected."}), 400

    from deleted_bin_services import archive_rows_before_delete, count_deleted_records
    with closing(get_db_connection()) as conn:
        placeholders = ','.join(['?'] * len(drum_ids))
        rows = conn.execute(
            f"SELECT * FROM drum_inventory WHERE id IN ({placeholders})",
            drum_ids,
        ).fetchall()
        if not rows:
            return jsonify({"status": "error", "error": "Selected drum(s) not found."}), 404

        batch_token = archive_rows_before_delete(
            conn, 'drum_inventory', rows, request.remote_addr or ''
        )
        found_ids = [int(r['id']) for r in rows]
        del_placeholders = ','.join(['?'] * len(found_ids))
        conn.execute(f"DELETE FROM drum_inventory WHERE id IN ({del_placeholders})", found_ids)
        conn.commit()
        bin_count = count_deleted_records(conn, 'drum_inventory')

    return jsonify({
        "status": "success",
        "deleted_ids": [str(r['id']) for r in rows],
        "deleted_tracks": [str(r['track_no'] or '').strip().upper() for r in rows],
        "deleted_count": len(rows),
        "batch_token": batch_token,
        "deleted_bin_count": bin_count,
    })


@stu_bp.route('/api/stu/inventory/deleted_bin', methods=['GET'])
def api_stu_inventory_deleted_bin():
    from deleted_bin_services import count_deleted_records, list_deleted_records
    with closing(get_db_connection()) as conn:
        items = list_deleted_records(conn, 'drum_inventory', limit=50)
        count = count_deleted_records(conn, 'drum_inventory')
    return jsonify({"status": "success", "items": items, "count": count})


@stu_bp.route('/api/stu/inventory/restore_deleted', methods=['POST'])
def api_stu_inventory_restore_deleted():
    from deleted_bin_services import count_deleted_records, restore_deleted_records
    data = request.get_json(silent=True) or {}
    bin_id = data.get('bin_id')
    batch_token = data.get('batch_token')
    parsed_bin_id = None
    if bin_id is not None and str(bin_id).strip() != '':
        try:
            parsed_bin_id = int(bin_id)
        except (TypeError, ValueError):
            return jsonify({"status": "error", "error": "Invalid deleted record ID."}), 400

    with closing(get_db_connection()) as conn:
        ok, msg, restored = restore_deleted_records(
            conn,
            'drum_inventory',
            bin_id=parsed_bin_id,
            batch_token=batch_token,
        )
        remaining_count = count_deleted_records(conn, 'drum_inventory')

    if not ok:
        return jsonify({"status": "error", "error": msg, "count": remaining_count}), 404
    return jsonify({
        "status": "success",
        "message": msg,
        "restored": restored,
        "count": remaining_count,
    })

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

    if action == 'delete':
        from routes_admin import is_admin_authenticated
        if not is_admin_authenticated():
            if request.is_json:
                return jsonify({'status': 'error', 'success': False, 'error': 'Admin authentication required for permanent load deletion.', 'login_url': '/admin/login'}), 401
            flash("Admin authentication required to permanently delete loads.", "warning")
            return redirect(url_for('admin_bp.admin_login', next=url_for('stu_bp.stu_hub', view='pipeline')))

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
            _invalidate_packet_dir_cache()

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


@stu_bp.route('/api/stu/archive_off_vpi_loads', methods=['POST'])
def api_archive_off_vpi_loads():
    """
    Non-destructive 1-click archive of all historical Off-VPI loads (0 drums left in active drum_inventory
    and older than the 7-day pre-VPI bridge window). Never deletes records and never touches drum_inventory.
    """
    with closing(get_db_connection()) as conn:
        off_vpi_loads, _kpis, _buckets = _build_pipeline_context(conn, pipeline_tab='off_vpi')
        off_vpi_ids = [item['job_id'] for item in off_vpi_loads if item.get('job_id')]
        if off_vpi_ids:
            for idx in range(0, len(off_vpi_ids), 400):
                chunk = off_vpi_ids[idx:idx + 400]
                ph_sql = ','.join(['?'] * len(chunk))
                conn.execute(
                    f"UPDATE drum_lab_queue SET status = 'FINAL CODED' WHERE job_id IN ({ph_sql}) AND status != 'FINAL CODED'",
                    chunk,
                )
            conn.commit()

    try:
        from shared_state import socketio
        socketio.emit('drum_update', {'action': 'archive_off_vpi', 'archived_count': len(off_vpi_ids)})
    except Exception:
        pass

    return jsonify({
        'success': True,
        'archived_count': len(off_vpi_ids),
        'job_ids': off_vpi_ids,
    })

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
    from routes_admin import is_admin_authenticated
    if not is_admin_authenticated():
        return jsonify({'status': 'error', 'success': False, 'error': 'Admin authentication required.', 'login_url': '/admin/login'}), 401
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


@stu_bp.route('/api/stu/vpi_disposals/exclude_item', methods=['POST'])
def api_stu_vpi_disposals_exclude_item():
    """Remove a single retreated put pile or excluded container from a VPI disposal batch without undoing the whole batch."""
    from tonnage_services import is_tonnage_report_row
    data = request.get_json(silent=True) or request.form
    raw_id = data.get('item_id') or data.get('id')
    try:
        item_id = int(raw_id)
    except (TypeError, ValueError):
        return jsonify({'success': False, 'error': 'Valid item_id is required'}), 400

    reason = str(data.get('reason') or '').strip()
    notes = str(data.get('notes') or '').strip()
    raw_log_retreat = data.get('log_retreat')

    with closing(get_db_connection()) as conn:
        row = conn.execute(
            """
            SELECT id, batch_id, track_no, processed_date, inb_prof, process_type,
                   item_category, weight_lbs, weight_tons, last_location
            FROM vpi_disposal_log
            WHERE id = ?
            """,
            (item_id,),
        ).fetchone()
        if not row:
            return jsonify({'success': False, 'error': 'Disposal item not found'}), 404

        item = dict(row)
        if is_tonnage_report_row(item.get('batch_id'), item.get('inb_prof')):
            return jsonify({'success': False, 'error': 'Official Tonnage Report rows cannot be excluded per-item.'}), 400

        conn.execute("DELETE FROM vpi_disposal_log WHERE id = ?", (item_id,))

        is_pile = str(item.get('item_category') or '').strip().upper() == 'PUT_PILE'
        if raw_log_retreat is None:
            should_log_retreat = is_pile
        else:
            should_log_retreat = str(raw_log_retreat).strip().lower() in ('1', 'true', 'yes', 'on')

        logged_retreat = False
        if is_pile and should_log_retreat:
            track_u = str(item.get('track_no') or '').strip().upper()
            retreat_dt = item.get('processed_date') or date.today().isoformat()
            recipe_txt = reason or 'Excluded from VPI Landfill Disposal (Retreat)'
            note_txt = notes or (
                f"Removed from VPI batch {item.get('batch_id')} (~{float(item.get('weight_tons') or 0.0):.2f} t) "
                f"so retreated pile is not counted as Unit 35 landfill disposal."
            )
            linked_pile = conn.execute(
                "SELECT id, batch_label, retreat_count FROM stu_put_piles WHERE TRIM(UPPER(COALESCE(track_no, ''))) = ? ORDER BY id DESC LIMIT 1",
                (track_u,),
            ).fetchone()
            pile_id_v = linked_pile['id'] if linked_pile else None
            batch_lbl_v = linked_pile['batch_label'] if linked_pile else ''
            cycle_v = (int(linked_pile['retreat_count'] or 0) + 1) if linked_pile else 1
            conn.execute(
                """
                INSERT INTO put_pile_retreats (
                    track_no, retreat_date, recipe, notes,
                    pile_id, batch_label, retreat_cycle, action_type
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'RETREAT')
                """,
                (track_u, retreat_dt, recipe_txt, note_txt, pile_id_v, batch_lbl_v, cycle_v),
            )
            logged_retreat = True

        rem_row = conn.execute(
            "SELECT COUNT(1) AS cnt, COALESCE(SUM(weight_tons), 0.0) AS tons FROM vpi_disposal_log WHERE batch_id = ?",
            (item['batch_id'],),
        ).fetchone()
        remaining_items = int(rem_row['cnt'] or 0) if rem_row else 0
        remaining_tons = round(float(rem_row['tons'] or 0.0), 2) if rem_row else 0.0
        conn.commit()

    try:
        from shared_state import socketio
        socketio.emit('truck_update', {
            'date': item.get('processed_date'),
            'action': 'vpi_disposal_item_excluded',
            'batch_id': item.get('batch_id'),
            'track_no': item.get('track_no'),
        })
    except Exception:
        pass

    return jsonify({
        'success': True,
        'deleted_id': item_id,
        'batch_id': item.get('batch_id'),
        'track_no': item.get('track_no'),
        'item_category': item.get('item_category'),
        'processed_date': item.get('processed_date'),
        'logged_retreat': logged_retreat,
        'remaining_items': remaining_items,
        'remaining_tons': remaining_tons,
    })


@stu_bp.route('/api/stu/vpi_disposals/batch_details/<batch_id>', methods=['GET'])
def api_stu_vpi_disposals_batch_details(batch_id):
    from tonnage_services import is_tonnage_report_row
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
    return jsonify({
        'batch_id': batch_id,
        'is_tonnage_report': is_tonnage_report_row(batch_id, ''),
        'total_items': len(items),
        'items': items,
    })


# ==============================================================================
# STU PUT PILE MAP (UNIT 34 NORTH SIDE), LAB TCLP & GREEN MAP ENDPOINTS
# ==============================================================================

def _get_put_pile_lab_pdf_dir():
    from shared_state import UPLOADS_DIR
    path = os.path.join(UPLOADS_DIR, 'put_pile_labs')
    os.makedirs(path, exist_ok=True)
    return path


def _safe_json_loads(raw_val, default=None):
    if default is None:
        default = []
    if not raw_val:
        return default
    if isinstance(raw_val, (list, dict)):
        return raw_val
    try:
        return json.loads(raw_val)
    except Exception:
        return default


def _normalize_manifests_payload(raw_manifests):
    """Normalize manifests input (JSON string, list of dicts, or list of strings) into structured dicts."""
    items = _safe_json_loads(raw_manifests, []) if isinstance(raw_manifests, str) else (raw_manifests or [])
    if isinstance(items, str):
        items = [x.strip() for x in items.split(',') if x.strip()]
    normalized = []
    seen = set()
    for m in items:
        if isinstance(m, str):
            num = m.strip().upper()
            if num and num not in seen:
                seen.add(num)
                normalized.append({
                    'manifest_number': num,
                    'profile_number': '',
                    'generator': '',
                    'waste_codes': '',
                    'truck_log_id': None,
                })
        elif isinstance(m, dict):
            num = str(m.get('manifest_number') or m.get('manifest') or '').strip().upper()
            prof = str(m.get('profile_number') or m.get('profile') or '').strip().upper()
            key = (num, prof)
            if (num or prof) and key not in seen:
                seen.add(key)
                normalized.append({
                    'manifest_number': num,
                    'profile_number': prof,
                    'generator': str(m.get('generator') or '').strip(),
                    'waste_codes': str(m.get('waste_codes') or '').strip().upper(),
                    'truck_log_id': m.get('truck_log_id'),
                })
    return normalized


def _hydrate_put_piles(conn, pile_rows):
    """Attach manifests list and lab attempt history to serialized put pile dicts."""
    piles = []
    pile_ids = [r['id'] for r in pile_rows if r and r['id'] is not None]
    samples_by_pile = {}
    if pile_ids:
        placeholders = ','.join(['?'] * len(pile_ids))
        lab_rows = conn.execute(f'''
            SELECT * FROM stu_put_pile_lab_samples
            WHERE pile_id IN ({placeholders})
            ORDER BY attempt_num DESC, id DESC
        ''', pile_ids).fetchall()
        for lr in lab_rows:
            ld = dict(lr)
            ld['analytes'] = _safe_json_loads(ld.get('analytes_json'), [])
            samples_by_pile.setdefault(ld['pile_id'], []).append(ld)

    for row in pile_rows:
        p = dict(row)
        p['manifests'] = _safe_json_loads(p.get('manifests_json'), [])
        p['manifests_display'] = ', '.join(
            [m.get('manifest_number') or m.get('profile_number') for m in p['manifests'] if m.get('manifest_number') or m.get('profile_number')]
        )
        labs = samples_by_pile.get(p['id'], [])
        p['lab_samples'] = labs
        p['latest_lab'] = labs[0] if labs else None
        p['latest_lab_sdg'] = labs[0].get('sdg_number') if labs else ''
        p['failed_constituents'] = labs[0].get('failed_constituents') if labs else ''
        piles.append(p)
    return piles


def _load_put_piles_context(conn):
    """Build complete data context for the STU Put Pile Map & Releases tab."""
    try:
        active_rows = conn.execute('''
            SELECT * FROM stu_put_piles
            WHERE is_active_on_pad = 1
            ORDER BY batch_number ASC, pile_seq ASC, id ASC
        ''').fetchall()
        active_piles = _hydrate_put_piles(conn, active_rows)
    except Exception as ex:
        print(f"Warning loading stu_put_piles: {ex}")
        active_piles = []

    piles_by_slot = {p['slot_code']: p for p in active_piles if p.get('slot_code')}
    pad_slots = []
    for slot in stu_services.UNIT_34_PAD_SLOTS:
        sc = dict(slot)
        sc['pile'] = piles_by_slot.get(slot['slot_code'])
        pad_slots.append(sc)

    # Unplaced VPI PUT PILE tracks not currently active on pad or already Green-Map released
    unplaced_vpi_piles = []
    try:
        claimed_rows = conn.execute('''
            SELECT DISTINCT TRIM(UPPER(track_no)) AS t
            FROM stu_put_piles
            WHERE track_no IS NOT NULL AND TRIM(track_no) != ''
              AND (is_active_on_pad = 1 OR status = 'RELEASED_TO_LANDFILL')
        ''').fetchall()
        claimed_tracks = {r['t'] for r in claimed_rows if r['t']}
        inv_puts = conn.execute('''
            SELECT id, track_no, inb_prof, process_type, weight, ph, age, location, last_scan_date, status, manifest
            FROM drum_inventory
            WHERE UPPER(COALESCE(process_type, '')) LIKE '%PUT%'
              AND UPPER(COALESCE(status, '')) != 'DELETED'
            ORDER BY age DESC, id DESC
        ''').fetchall()
        for ir in inv_puts:
            d = dict(ir)
            t_key = str(d.get('track_no') or '').strip().upper()
            if t_key and t_key not in claimed_tracks:
                d['track_clean'] = t_key
                d['weight_tons'] = round(float(d.get('weight') or 0.0) / 2000.0, 2)
                unplaced_vpi_piles.append(d)
    except Exception as uex:
        print(f"Warning loading unplaced VPI put piles: {uex}")

    # Recent bulk receiving truck_logs for quick Manifest picker
    receiving_trucks = []
    try:
        from domain_metrics import sql_normalized_tons_expr
        tons_sql_tl = sql_normalized_tons_expr('tl')
        rec_rows = conn.execute(f'''
            SELECT tl.id, tl.manifest_number, tl.profile_number, tl.load_number, tl.date_received,
                   ROUND(({tons_sql_tl}) * 2000.0, 2) AS wt_lbs,
                   COALESCE(p.generator, w.generator_name, '') AS generator,
                   COALESCE(p.federal_waste_code, w.federal_waste_codes, '') AS federal_codes,
                   COALESCE(p.state_waste_code, w.state_waste_codes, '') AS state_codes
            FROM truck_logs tl
            LEFT JOIN profiles p ON p.rowid = (
                SELECT p2.rowid FROM profiles p2
                WHERE TRIM(UPPER(p2.profile_number)) = TRIM(UPPER(tl.profile_number))
                ORDER BY COALESCE(p2.is_user_modified, 0) DESC, p2.rowid DESC
                LIMIT 1
            )
            LEFT JOIN profile_wvi w ON w.rowid = (
                SELECT w2.rowid FROM profile_wvi w2
                WHERE TRIM(UPPER(w2.profile)) = TRIM(UPPER(tl.profile_number))
                ORDER BY w2.rowid DESC
                LIMIT 1
            )
            WHERE tl.manifest_number IS NOT NULL AND TRIM(tl.manifest_number) != ''
              AND UPPER(COALESCE(tl.test_status, '')) NOT IN ('REJECTED', 'VOID', 'VOIDED')
            ORDER BY tl.id DESC
            LIMIT 80
        ''').fetchall()
        for rr in rec_rows:
            rd = dict(rr)
            codes = [c for c in (rd.get('federal_codes'), rd.get('state_codes')) if c and str(c).strip() and str(c).strip().upper() != 'NONE']
            rd['waste_codes'] = ', '.join(codes)
            receiving_trucks.append(rd)
    except Exception as rex:
        print(f"Warning loading receiving trucks for put pile manifest picker: {rex}")

    # Saved Release Maps & Green Maps snapshots
    snapshots = []
    month_prefix = date.today().strftime('%Y-%m')
    mtd_green_tons = 0.0
    mtd_green_piles = 0
    mtd_green_maps = 0
    try:
        snap_rows = conn.execute('''
            SELECT * FROM stu_put_pile_map_snapshots
            ORDER BY id DESC
            LIMIT 30
        ''').fetchall()
        for sr in snap_rows:
            sd = dict(sr)
            sd['snapshot'] = _safe_json_loads(sd.get('snapshot_json'), {})
            snapshots.append(sd)
            rel_dt = str(sd.get('released_to_landfill_date') or '')
            if sd.get('map_type') == 'GREEN_MAP' and rel_dt.startswith(month_prefix):
                mtd_green_tons += float(sd.get('total_tonnage_moved') or 0.0)
                mtd_green_piles += int(sd.get('pile_count') or 0)
                mtd_green_maps += 1
    except Exception as sex:
        print(f"Warning loading map snapshots: {sex}")

    # Retreat history & piles released to STU awaiting re-placement
    retreats = []
    released_to_stu_piles = []
    try:
        ret_rows = conn.execute('SELECT * FROM put_pile_retreats ORDER BY id DESC LIMIT 100').fetchall()
        retreats = [dict(r) for r in ret_rows]
        rstu_rows = conn.execute('''
            SELECT * FROM stu_put_piles
            WHERE status = 'RELEASED_TO_STU' AND is_active_on_pad = 0
            ORDER BY id DESC
            LIMIT 30
        ''').fetchall()
        released_to_stu_piles = _hydrate_put_piles(conn, rstu_rows)
    except Exception as rtex:
        print(f"Warning loading put pile retreats: {rtex}")

    active_tons = round(sum(float(p.get('weight_tons') or 0.0) for p in active_piles), 2)
    ready_piles = [p for p in active_piles if p.get('status') == 'READY_TO_RELEASE']
    ready_tons = round(sum(float(p.get('weight_tons') or 0.0) for p in ready_piles), 2)
    retreat_piles = [p for p in active_piles if p.get('status') == 'RETREAT']
    pending_piles = [p for p in active_piles if p.get('status') not in ('READY_TO_RELEASE', 'RETREAT')]

    kpis = {
        'active_count': len(active_piles),
        'total_slots': len(stu_services.UNIT_34_PAD_SLOTS),
        'active_tons': active_tons,
        'ready_count': len(ready_piles),
        'ready_tons': ready_tons,
        'pending_count': len(pending_piles),
        'retreat_count': len(retreat_piles),
        'retreat_tons': round(sum(float(p.get('weight_tons') or 0.0) for p in retreat_piles), 2),
        'unplaced_vpi_count': len(unplaced_vpi_piles),
        'mtd_green_tons': round(mtd_green_tons, 2),
        'mtd_green_piles': mtd_green_piles,
        'mtd_green_maps': mtd_green_maps,
    }

    return {
        'pad_slots': pad_slots,
        'active_piles': active_piles,
        'unplaced_vpi_piles': unplaced_vpi_piles,
        'receiving_trucks': receiving_trucks,
        'snapshots': snapshots,
        'retreats': retreats,
        'released_to_stu_piles': released_to_stu_piles,
        'kpis': kpis,
        'operators': stu_services.STU_OPERATORS,
        'default_tclp_limits': stu_services.DEFAULT_TCLP_LIMITS,
        'today_iso': date.today().isoformat(),
    }


def _emit_put_pile_update(action, **extra):
    try:
        from shared_state import socketio
        payload = {'action': action}
        payload.update(extra)
        socketio.emit('put_pile_update', payload)
    except Exception:
        pass


@stu_bp.route('/api/stu/put_piles/state', methods=['GET'])
def api_stu_put_piles_state():
    with closing(get_db_connection()) as conn:
        ctx = _load_put_piles_context(conn)
    return jsonify({'success': True, **ctx})


@stu_bp.route('/api/stu/put_piles/search_manifests', methods=['GET'])
def api_stu_put_piles_search_manifests():
    q = (request.args.get('q') or '').strip().upper()
    like_q = f"%{q}%"
    from domain_metrics import sql_normalized_tons_expr
    tons_sql_tl = sql_normalized_tons_expr('tl')
    with closing(get_db_connection()) as conn:
        rows = conn.execute(f'''
            SELECT tl.id, tl.manifest_number, tl.profile_number, tl.load_number, tl.date_received,
                   ROUND(({tons_sql_tl}) * 2000.0, 2) AS wt_lbs,
                   COALESCE(p.generator, w.generator_name, '') AS generator,
                   COALESCE(p.federal_waste_code, w.federal_waste_codes, '') AS federal_codes,
                   COALESCE(p.state_waste_code, w.state_waste_codes, '') AS state_codes
            FROM truck_logs tl
            LEFT JOIN profiles p ON p.rowid = (
                SELECT p2.rowid FROM profiles p2
                WHERE TRIM(UPPER(p2.profile_number)) = TRIM(UPPER(tl.profile_number))
                ORDER BY COALESCE(p2.is_user_modified, 0) DESC, p2.rowid DESC
                LIMIT 1
            )
            LEFT JOIN profile_wvi w ON w.rowid = (
                SELECT w2.rowid FROM profile_wvi w2
                WHERE TRIM(UPPER(w2.profile)) = TRIM(UPPER(tl.profile_number))
                ORDER BY w2.rowid DESC
                LIMIT 1
            )
            WHERE (? = '' OR UPPER(COALESCE(tl.manifest_number,'')) LIKE ?
                         OR UPPER(COALESCE(tl.profile_number,'')) LIKE ?
                         OR UPPER(COALESCE(p.generator,'')) LIKE ?
                         OR UPPER(COALESCE(tl.load_number,'')) LIKE ?)
              AND tl.manifest_number IS NOT NULL AND TRIM(tl.manifest_number) != ''
              AND UPPER(COALESCE(tl.test_status, '')) NOT IN ('REJECTED', 'VOID', 'VOIDED')
            ORDER BY tl.id DESC
            LIMIT 40
        ''', (q, like_q, like_q, like_q, like_q)).fetchall()
        results = []
        for r in rows:
            rd = dict(r)
            codes = [c for c in (rd.get('federal_codes'), rd.get('state_codes')) if c and str(c).strip() and str(c).strip().upper() != 'NONE']
            rd['waste_codes'] = ', '.join(codes)
            results.append(rd)
    return jsonify({'results': results})


@stu_bp.route('/api/stu/put_piles/save', methods=['POST'])
def api_stu_put_piles_save():
    data = request.get_json(silent=True) or request.form.to_dict()
    raw_pid = data.get('pile_id') or data.get('id')
    try:
        pile_id = int(raw_pid) if raw_pid not in (None, '', 'null') else None
    except (TypeError, ValueError):
        pile_id = None
    slot_code = str(data.get('slot_code') or '').strip()
    if slot_code not in stu_services.UNIT_34_SLOT_MAP:
        return jsonify({'success': False, 'error': f'Invalid pad slot code: {slot_code}'}), 400

    slot_meta = stu_services.UNIT_34_SLOT_MAP[slot_code]
    batch_number = str(data.get('batch_number') or '').strip()
    if not batch_number:
        return jsonify({'success': False, 'error': 'Batch Number is required (e.g. 261117-001).'}), 400

    raw_mix_range = data.get('skip_range') if data.get('skip_range') is not None else data.get('mix_range')
    skip_range = str(raw_mix_range or '').strip()
    try:
        pile_seq = int(data.get('pile_seq') or 1)
    except (TypeError, ValueError):
        pile_seq = 1

    operator_initials = str(data.get('operator_initials') or 'SA').strip().upper()
    track_no = str(data.get('track_no') or '').strip().upper()
    grid_location = str(data.get('grid_location') or slot_meta['grid_location']).strip() or slot_meta['grid_location']
    source_type = str(data.get('source_type') or 'BULK').strip().upper()
    notes = str(data.get('notes') or '').strip()
    parent_pile_id = data.get('parent_pile_id')
    try:
        parent_pile_id = int(parent_pile_id) if parent_pile_id not in (None, '', 'null') else None
    except (TypeError, ValueError):
        parent_pile_id = None

    try:
        weight_tons = float(data.get('weight_tons') or 0.0)
    except (TypeError, ValueError):
        weight_tons = 0.0
    weight_lbs = round(weight_tons * 2000.0, 2)

    manifests = _normalize_manifests_payload(data.get('manifests') or data.get('manifests_json'))
    manifests_json = json.dumps(manifests)

    waste_codes = str(data.get('waste_codes') or '').strip().upper()
    if not waste_codes and manifests:
        wc_parts = []
        for m in manifests:
            for code in str(m.get('waste_codes') or '').split(','):
                c_clean = code.strip().upper()
                if c_clean and c_clean not in wc_parts:
                    wc_parts.append(c_clean)
        waste_codes = ', '.join(wc_parts)

    generator_summary = str(data.get('generator_summary') or '').strip()
    if not generator_summary and manifests:
        gens = []
        for m in manifests:
            g = str(m.get('generator') or '').strip()
            if g and g not in gens:
                gens.append(g)
        generator_summary = ', '.join(gens[:3])

    batch_label = f"{batch_number} {skip_range}".strip()
    now_iso = datetime.now().isoformat()

    with closing(get_db_connection()) as conn:
        occ = conn.execute('''
            SELECT id, batch_label FROM stu_put_piles
            WHERE is_active_on_pad = 1 AND slot_code = ? AND (? IS NULL OR id != ?)
        ''', (slot_code, pile_id, pile_id)).fetchone()
        if occ:
            return jsonify({'success': False, 'error': f"Pad slot {slot_code} is already occupied by {occ['batch_label']}."}), 409

        # Auto-fill weight from VPI if linked track_no has weight in drum_inventory and weight_tons == 0
        if track_no and weight_tons <= 0.0:
            vrow = conn.execute("SELECT weight FROM drum_inventory WHERE TRIM(UPPER(track_no)) = ?", (track_no,)).fetchone()
            if vrow and float(vrow['weight'] or 0.0) > 0.0:
                weight_lbs = float(vrow['weight'])
                weight_tons = round(weight_lbs / 2000.0, 2)

        retreat_count = 0
        if parent_pile_id:
            par = conn.execute("SELECT retreat_count FROM stu_put_piles WHERE id = ?", (parent_pile_id,)).fetchone()
            if par:
                retreat_count = max(1, int(par['retreat_count'] or 0))

        if pile_id:
            conn.execute('''
                UPDATE stu_put_piles
                SET slot_code = ?, grid_location = ?, batch_number = ?, pile_seq = ?,
                    skip_range = ?, batch_label = ?, operator_initials = ?, track_no = ?,
                    weight_tons = ?, weight_lbs = ?, source_type = ?, manifests_json = ?,
                    waste_codes = ?, generator_summary = ?, notes = ?, updated_at = ?
                WHERE id = ?
            ''', (
                slot_code, grid_location, batch_number, pile_seq, skip_range, batch_label,
                operator_initials, track_no, weight_tons, weight_lbs, source_type,
                manifests_json, waste_codes, generator_summary, notes, now_iso, int(pile_id)
            ))
            saved_id = int(pile_id)
        else:
            cur = conn.execute('''
                INSERT INTO stu_put_piles (
                    pad_name, slot_code, grid_location, batch_number, pile_seq, skip_range,
                    batch_label, operator_initials, track_no, weight_tons, weight_lbs,
                    source_type, manifests_json, waste_codes, generator_summary, status,
                    is_active_on_pad, retreat_count, parent_pile_id, notes, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING_LAB', 1, ?, ?, ?, ?, ?)
            ''', (
                'UNIT_34_NORTH_MAP_1', slot_code, grid_location, batch_number, pile_seq, skip_range,
                batch_label, operator_initials, track_no, weight_tons, weight_lbs,
                source_type, manifests_json, waste_codes, generator_summary,
                retreat_count, parent_pile_id, notes, now_iso, now_iso
            ))
            saved_id = cur.lastrowid

        row = conn.execute("SELECT * FROM stu_put_piles WHERE id = ?", (saved_id,)).fetchone()
        pile_out = _hydrate_put_piles(conn, [row])[0]
        conn.commit()

    _emit_put_pile_update('saved', pile_id=saved_id, status=pile_out.get('status'))
    return jsonify({'success': True, 'pile': pile_out})


@stu_bp.route('/api/stu/put_piles/assign_vpi', methods=['POST'])
def api_stu_put_piles_assign_vpi():
    data = request.get_json(silent=True) or request.form.to_dict()
    drum_inv_id = data.get('drum_inv_id')
    track_no = str(data.get('track_no') or '').strip().upper()
    slot_code = str(data.get('slot_code') or '').strip()
    if slot_code not in stu_services.UNIT_34_SLOT_MAP:
        return jsonify({'success': False, 'error': f'Invalid pad slot code: {slot_code}'}), 400

    with closing(get_db_connection()) as conn:
        if drum_inv_id:
            vpi_row = conn.execute("SELECT * FROM drum_inventory WHERE id = ?", (int(drum_inv_id),)).fetchone()
        elif track_no:
            vpi_row = conn.execute("SELECT * FROM drum_inventory WHERE TRIM(UPPER(track_no)) = ?", (track_no,)).fetchone()
        else:
            vpi_row = None

        if not vpi_row:
            return jsonify({'success': False, 'error': 'Matching VPI PUT PILE container not found.'}), 404

        t_clean = str(vpi_row['track_no'] or '').strip().upper()
        wt_lbs = float(vpi_row['weight'] or 0.0)
        wt_tons = float(data.get('weight_tons') or round(wt_lbs / 2000.0, 2))
        batch_number = str(data.get('batch_number') or date.today().strftime('%y%m%d-001')).strip()
        raw_mix_range = data.get('skip_range') if data.get('skip_range') is not None else data.get('mix_range')
        skip_range = str(raw_mix_range or '1-6').strip()
        operator_initials = str(data.get('operator_initials') or 'SA').strip().upper()
        slot_meta = stu_services.UNIT_34_SLOT_MAP[slot_code]

        occ = conn.execute("SELECT id, batch_label FROM stu_put_piles WHERE is_active_on_pad = 1 AND slot_code = ?", (slot_code,)).fetchone()
        if occ:
            return jsonify({'success': False, 'error': f"Pad slot {slot_code} is already occupied by {occ['batch_label']}."}), 409

        manifests = _normalize_manifests_payload(data.get('manifests') or ([vpi_row['manifest']] if vpi_row['manifest'] else []))
        batch_label = f"{batch_number} {skip_range}".strip()
        now_iso = datetime.now().isoformat()

        cur = conn.execute('''
            INSERT INTO stu_put_piles (
                pad_name, slot_code, grid_location, batch_number, pile_seq, skip_range,
                batch_label, operator_initials, track_no, weight_tons, weight_lbs,
                source_type, manifests_json, waste_codes, generator_summary, status,
                is_active_on_pad, retreat_count, notes, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING_LAB', 1, 0, ?, ?, ?)
        ''', (
            'UNIT_34_NORTH_MAP_1', slot_code, slot_meta['grid_location'], batch_number,
            int(data.get('pile_seq') or 1), skip_range, batch_label, operator_initials,
            t_clean, wt_tons, round(wt_tons * 2000.0, 2),
            str(data.get('source_type') or 'BULK').strip().upper(),
            json.dumps(manifests), str(data.get('waste_codes') or '').strip().upper(),
            str(data.get('generator_summary') or '').strip(), str(data.get('notes') or '').strip(),
            now_iso, now_iso,
        ))
        saved_id = cur.lastrowid
        row = conn.execute("SELECT * FROM stu_put_piles WHERE id = ?", (saved_id,)).fetchone()
        pile_out = _hydrate_put_piles(conn, [row])[0]
        conn.commit()

    _emit_put_pile_update('saved', pile_id=saved_id, status=pile_out.get('status'))
    return jsonify({'success': True, 'pile': pile_out})


@stu_bp.route('/api/stu/put_piles/move_slot', methods=['POST'])
def api_stu_put_piles_move_slot():
    data = request.get_json(silent=True) or request.form.to_dict()
    raw_pile_id = data.get('pile_id')
    slot_code = str(data.get('slot_code') or '').strip()

    try:
        pile_id = int(raw_pile_id)
    except (TypeError, ValueError):
        return jsonify({'success': False, 'error': 'Valid pile_id is required.'}), 400

    if slot_code not in stu_services.UNIT_34_SLOT_MAP:
        return jsonify({'success': False, 'error': f'Invalid pad slot code: {slot_code}'}), 400

    slot_meta = stu_services.UNIT_34_SLOT_MAP[slot_code]
    now_iso = datetime.now().isoformat()

    with closing(get_db_connection()) as conn:
        row = conn.execute("SELECT * FROM stu_put_piles WHERE id = ?", (pile_id,)).fetchone()
        if not row:
            return jsonify({'success': False, 'error': 'Put pile not found.'}), 404
        if int(row['is_active_on_pad'] or 0) != 1:
            return jsonify({'success': False, 'error': 'Only active pad piles can be moved between circles.'}), 400

        if row['slot_code'] == slot_code:
            pile_out = _hydrate_put_piles(conn, [row])[0]
            return jsonify({'success': True, 'pile': pile_out})

        occ = conn.execute(
            "SELECT id, batch_label FROM stu_put_piles WHERE is_active_on_pad = 1 AND slot_code = ? AND id != ?",
            (slot_code, pile_id),
        ).fetchone()
        if occ:
            return jsonify({'success': False, 'error': f"Pad slot {slot_code} is already occupied by {occ['batch_label']}."}), 409

        conn.execute(
            "UPDATE stu_put_piles SET slot_code = ?, grid_location = ?, updated_at = ? WHERE id = ?",
            (slot_code, slot_meta['grid_location'], now_iso, pile_id),
        )
        updated = conn.execute("SELECT * FROM stu_put_piles WHERE id = ?", (pile_id,)).fetchone()
        pile_out = _hydrate_put_piles(conn, [updated])[0]
        conn.commit()

    _emit_put_pile_update('moved', pile_id=pile_id, status=pile_out.get('status'))
    return jsonify({'success': True, 'pile': pile_out})


@stu_bp.route('/api/stu/put_piles/delete', methods=['POST'])
def api_stu_put_piles_delete():
    from routes_admin import is_admin_authenticated
    if not is_admin_authenticated():
        return jsonify({'status': 'error', 'success': False, 'error': 'Admin authentication required.', 'login_url': '/admin/login'}), 401
    data = request.get_json(silent=True) or request.form.to_dict()
    pile_id = data.get('pile_id')
    if not pile_id:
        return jsonify({'success': False, 'error': 'pile_id is required'}), 400
    with closing(get_db_connection()) as conn:
        row = conn.execute("SELECT status FROM stu_put_piles WHERE id = ?", (int(pile_id),)).fetchone()
        if not row:
            return jsonify({'success': False, 'error': 'Pile not found'}), 404
        if row['status'] == 'RELEASED_TO_LANDFILL':
            return jsonify({'success': False, 'error': 'Cannot delete a pile already released to Landfill Unit 35-7. Undo the Green Map release first.'}), 400
        conn.execute("DELETE FROM stu_put_pile_lab_samples WHERE pile_id = ?", (int(pile_id),))
        conn.execute("DELETE FROM stu_put_piles WHERE id = ?", (int(pile_id),))
        conn.commit()
    _emit_put_pile_update('deleted', pile_id=int(pile_id))
    return jsonify({'success': True})


@stu_bp.route('/api/stu/put_piles/parse_lab_pdf', methods=['POST'])
def api_stu_put_piles_parse_lab_pdf():
    if 'lab_pdf' not in request.files:
        return jsonify({'success': False, 'error': 'No PDF file uploaded'}), 400
    f = request.files['lab_pdf']
    if not f or not f.filename:
        return jsonify({'success': False, 'error': 'No file selected'}), 400
    parsed = stu_services.parse_put_pile_lab_pdf(BytesIO(f.read()))
    return jsonify({'success': True, **parsed})


@stu_bp.route('/api/stu/put_piles/lab_sample', methods=['POST'])
def api_stu_put_piles_lab_sample():
    if request.is_json:
        data = request.get_json() or {}
        pdf_file = None
    else:
        data = request.form.to_dict()
        pdf_file = request.files.get('lab_pdf')

    pile_id = data.get('pile_id')
    if not pile_id:
        return jsonify({'success': False, 'error': 'pile_id is required'}), 400

    with closing(get_db_connection()) as conn:
        pile_row = conn.execute("SELECT * FROM stu_put_piles WHERE id = ?", (int(pile_id),)).fetchone()
        if not pile_row:
            return jsonify({'success': False, 'error': 'Put pile not found'}), 404

        raw_analytes = data.get('analytes') or data.get('analytes_json') or '[]'
        analytes_list = _safe_json_loads(raw_analytes, []) if isinstance(raw_analytes, str) else raw_analytes

        tclp_ph = data.get('tclp_ph')
        try:
            tclp_ph = float(tclp_ph) if tclp_ph not in (None, '', 'null') else None
        except (TypeError, ValueError):
            tclp_ph = None

        eval_overall, eval_failed, norm_analytes = stu_services.evaluate_tclp_analytes(analytes_list, tclp_ph)

        requested_overall = str(data.get('overall_result') or 'AUTO').strip().upper()
        if requested_overall in ('PASS', 'FAIL', 'PENDING'):
            overall_result = requested_overall
        else:
            overall_result = eval_overall

        failed_constituents = str(data.get('failed_constituents') or '').strip()
        if not failed_constituents and eval_failed:
            failed_constituents = ', '.join(eval_failed)

        pdf_filename = ''
        pdf_stored_path = ''
        if pdf_file and pdf_file.filename:
            ext = os.path.splitext(pdf_file.filename)[1].lower()
            if ext not in _ALLOWED_LAB_UPLOAD_EXTS:
                return jsonify({'success': False, 'error': f"Unsupported lab file extension '{ext}'. Use PDF, image, or Excel/CSV."}), 400
            safe_name = _re.sub(r'[^A-Za-z0-9._-]', '_', os.path.basename(pdf_file.filename))
            stored_name = f"{uuid.uuid4().hex[:8]}_{safe_name}"
            pdf_dir = _get_put_pile_lab_pdf_dir()
            pdf_stored_path = os.path.join(pdf_dir, stored_name)
            pdf_file.save(pdf_stored_path)
            pdf_filename = os.path.basename(pdf_file.filename)

        max_att_row = conn.execute("SELECT COALESCE(MAX(attempt_num), 0) FROM stu_put_pile_lab_samples WHERE pile_id = ?", (int(pile_id),)).fetchone()
        attempt_num = int(max_att_row[0] or 0) + 1
        now_iso = datetime.now().isoformat()

        sample_date = str(data.get('sample_date') or date.today().isoformat()).strip()
        sample_time = str(data.get('sample_time') or '').strip()
        sampled_by = str(data.get('sampled_by') or pile_row['operator_initials'] or 'SA').strip().upper()
        lab_name = str(data.get('lab_name') or 'WCL').strip()
        sdg_number = str(data.get('sdg_number') or '').strip()
        lab_sample_id = str(data.get('lab_sample_id') or '').strip()
        client_sample_id = str(data.get('client_sample_id') or pile_row['batch_label'] or pile_row['batch_number']).strip()
        requested_tests = str(data.get('requested_tests') or 'TCLP Metals, TCLP pH').strip()
        reviewer_1 = str(data.get('reviewer_1') or '').strip()
        reviewer_1_date = str(data.get('reviewer_1_date') or '').strip()
        reviewer_2 = str(data.get('reviewer_2') or '').strip()
        reviewer_2_date = str(data.get('reviewer_2_date') or '').strip()
        notes = str(data.get('notes') or '').strip()

        cur = conn.execute('''
            INSERT INTO stu_put_pile_lab_samples (
                pile_id, attempt_num, sample_date, sample_time, sampled_by, lab_name,
                sdg_number, lab_sample_id, client_sample_id, requested_tests, tclp_ph,
                analytes_json, overall_result, failed_constituents,
                reviewer_1, reviewer_1_date, reviewer_2, reviewer_2_date,
                pdf_filename, pdf_stored_path, notes, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (
            int(pile_id), attempt_num, sample_date, sample_time, sampled_by, lab_name,
            sdg_number, lab_sample_id, client_sample_id, requested_tests, tclp_ph,
            json.dumps(norm_analytes), overall_result, failed_constituents,
            reviewer_1, reviewer_1_date, reviewer_2, reviewer_2_date,
            pdf_filename, pdf_stored_path, notes, now_iso
        ))
        sample_id = cur.lastrowid

        track_u = str(pile_row['track_no'] or '').strip().upper()
        if overall_result == 'PASS':
            new_status = 'READY_TO_RELEASE'
            conn.execute("UPDATE stu_put_piles SET status = ?, updated_at = ? WHERE id = ?", (new_status, now_iso, int(pile_id)))
            if track_u:
                conn.execute("UPDATE drum_inventory SET status = 'PASS' WHERE TRIM(UPPER(track_no)) = ?", (track_u,))
        elif overall_result == 'FAIL':
            new_status = 'RETREAT'
            new_rc = int(pile_row['retreat_count'] or 0) + 1
            conn.execute(
                "UPDATE stu_put_piles SET status = ?, retreat_count = ?, updated_at = ? WHERE id = ?",
                (new_status, new_rc, now_iso, int(pile_id))
            )
            if track_u:
                conn.execute("UPDATE drum_inventory SET status = 'FAIL' WHERE TRIM(UPPER(track_no)) = ?", (track_u,))
            recipe_txt = str(data.get('retreat_recipe') or (f"Failed {failed_constituents}" if failed_constituents else 'TCLP Treatment Standard Failure')).strip()
            conn.execute('''
                INSERT INTO put_pile_retreats (
                    track_no, retreat_date, recipe, notes, pile_id, batch_label,
                    failed_constituents, retreat_cycle, action_type
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (
                track_u or pile_row['batch_label'],
                date.today().isoformat(),
                recipe_txt,
                notes or f"SDG {sdg_number} ({lab_sample_id}) Failed: {failed_constituents}",
                int(pile_id),
                pile_row['batch_label'],
                failed_constituents,
                new_rc,
                'LAB_FAIL',
            ))
        else:
            new_status = 'PENDING_LAB'
            conn.execute("UPDATE stu_put_piles SET status = ?, updated_at = ? WHERE id = ?", (new_status, now_iso, int(pile_id)))

        updated_row = conn.execute("SELECT * FROM stu_put_piles WHERE id = ?", (int(pile_id),)).fetchone()
        pile_out = _hydrate_put_piles(conn, [updated_row])[0]
        conn.commit()

    _emit_put_pile_update('lab_sample', pile_id=int(pile_id), overall_result=overall_result, status=pile_out.get('status'))
    return jsonify({'success': True, 'sample_id': sample_id, 'overall_result': overall_result, 'pile': pile_out})


@stu_bp.route('/stu/put_piles/lab_pdf/<int:sample_id>', methods=['GET'])
def download_put_pile_lab_pdf(sample_id):
    with closing(get_db_connection()) as conn:
        row = conn.execute("SELECT pdf_filename, pdf_stored_path FROM stu_put_pile_lab_samples WHERE id = ?", (sample_id,)).fetchone()
    if not row or not row['pdf_stored_path'] or not os.path.exists(row['pdf_stored_path']):
        return "Lab PDF attachment not found.", 404
    return send_file(row['pdf_stored_path'], mimetype='application/pdf', as_attachment=False, download_name=row['pdf_filename'] or 'lab_report.pdf')


@stu_bp.route('/api/stu/put_piles/retreat_action', methods=['POST'])
def api_stu_put_piles_retreat_action():
    data = request.get_json(silent=True) or request.form.to_dict()
    pile_id = data.get('pile_id')
    mode = str(data.get('mode') or 'IN_PLACE_RESAMPLE').strip().upper()
    recipe = str(data.get('recipe') or '').strip()
    notes = str(data.get('notes') or '').strip()
    retreat_date = str(data.get('retreat_date') or date.today().isoformat()).strip()

    if not pile_id:
        return jsonify({'success': False, 'error': 'pile_id is required'}), 400

    with closing(get_db_connection()) as conn:
        pile_row = conn.execute("SELECT * FROM stu_put_piles WHERE id = ?", (int(pile_id),)).fetchone()
        if not pile_row:
            return jsonify({'success': False, 'error': 'Put pile not found'}), 404

        now_iso = datetime.now().isoformat()
        track_u = str(pile_row['track_no'] or '').strip().upper()
        cur_rc = max(1, int(pile_row['retreat_count'] or 0))
        latest_lab = conn.execute(
            "SELECT failed_constituents FROM stu_put_pile_lab_samples WHERE pile_id = ? ORDER BY attempt_num DESC, id DESC LIMIT 1",
            (int(pile_id),)
        ).fetchone()
        failed_const = latest_lab['failed_constituents'] if latest_lab and latest_lab['failed_constituents'] else ''

        if mode == 'RELEASE_TO_STU':
            conn.execute('''
                UPDATE stu_put_piles
                SET status = 'RELEASED_TO_STU', is_active_on_pad = 0, released_to_stu_date = ?, updated_at = ?
                WHERE id = ?
            ''', (retreat_date, now_iso, int(pile_id)))
            conn.execute('''
                INSERT INTO put_pile_retreats (
                    track_no, retreat_date, recipe, notes, pile_id, batch_label,
                    failed_constituents, retreat_cycle, released_to_stu_date, action_type
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (
                track_u or pile_row['batch_label'],
                retreat_date,
                recipe or 'Released to STU for Retreatment',
                notes,
                int(pile_id),
                pile_row['batch_label'],
                failed_const,
                cur_rc,
                retreat_date,
                'RELEASE_TO_STU',
            ))
        else:
            # In-place retreatment & resample: optionally reset status back to PENDING_LAB (White) so operators know resample is out for test
            reset_staged = str(data.get('reset_to_staged', '1')).lower() in ('1', 'true', 'yes')
            new_status = 'PENDING_LAB' if reset_staged else 'RETREAT'
            conn.execute('''
                UPDATE stu_put_piles
                SET status = ?, retreat_count = ?, notes = CASE WHEN ? != '' THEN ? ELSE notes END, updated_at = ?
                WHERE id = ?
            ''', (new_status, cur_rc, notes, notes, now_iso, int(pile_id)))
            conn.execute('''
                INSERT INTO put_pile_retreats (
                    track_no, retreat_date, recipe, notes, pile_id, batch_label,
                    failed_constituents, retreat_cycle, action_type
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (
                track_u or pile_row['batch_label'],
                retreat_date,
                recipe or 'In-Place Retreatment & Resample',
                notes,
                int(pile_id),
                pile_row['batch_label'],
                failed_const,
                cur_rc,
                'IN_PLACE_RESAMPLE',
            ))

        updated_row = conn.execute("SELECT * FROM stu_put_piles WHERE id = ?", (int(pile_id),)).fetchone()
        pile_out = _hydrate_put_piles(conn, [updated_row])[0]
        conn.commit()

    _emit_put_pile_update('retreat', pile_id=int(pile_id), mode=mode, status=pile_out.get('status'))
    return jsonify({'success': True, 'mode': mode, 'pile': pile_out})


@stu_bp.route('/api/stu/put_piles/save_release_map', methods=['POST'])
def api_stu_put_piles_save_release_map():
    data = request.get_json(silent=True) or request.form.to_dict()
    map_date = str(data.get('map_date') or date.today().isoformat()).strip()
    covered_time = str(data.get('covered_time') or '').strip()
    final_map_by = str(data.get('final_map_by') or '').strip().upper()
    released_to_stu_date = str(data.get('released_to_stu_date') or '').strip()
    notes = str(data.get('notes') or '').strip()

    with closing(get_db_connection()) as conn:
        active_rows = conn.execute("SELECT * FROM stu_put_piles WHERE is_active_on_pad = 1 ORDER BY batch_number ASC, pile_seq ASC").fetchall()
        active_piles = _hydrate_put_piles(conn, active_rows)
        ready_tons = round(sum(float(p.get('weight_tons') or 0.0) for p in active_piles if p.get('status') == 'READY_TO_RELEASE'), 2)
        snap_payload = {
            'mode': 'RELEASE_MAP',
            'piles': active_piles,
            'green_pile_ids': [],
        }
        cur = conn.execute('''
            INSERT INTO stu_put_pile_map_snapshots (
                map_type, map_date, covered_time, final_map_by, released_to_stu_date,
                total_tonnage_moved, pile_count, notes, snapshot_json, created_at
            ) VALUES ('RELEASE_MAP', ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (
            map_date, covered_time, final_map_by, released_to_stu_date,
            ready_tons, len(active_piles), notes, json.dumps(snap_payload), datetime.now().isoformat()
        ))
        snap_id = cur.lastrowid
        conn.commit()

    _emit_put_pile_update('release_map_saved', snapshot_id=snap_id)
    return jsonify({'success': True, 'snapshot_id': snap_id})


@stu_bp.route('/api/stu/put_piles/release_green_map', methods=['POST'])
def api_stu_put_piles_release_green_map():
    data = request.get_json(silent=True) or {}
    pile_ids = [int(x) for x in (data.get('pile_ids') or []) if str(x).isdigit()]
    if not pile_ids:
        return jsonify({'success': False, 'error': 'Select at least one Ready (Yellow) pile to release to Unit 35-7.'}), 400

    released_date = str(data.get('released_date') or date.today().isoformat()).strip()
    map_date = str(data.get('map_date') or released_date).strip()
    covered_time = str(data.get('covered_time') or '').strip()
    final_map_by = str(data.get('final_map_by') or '').strip().upper()
    landfill_grid = str(data.get('landfill_grid') or '').strip()
    notes = str(data.get('notes') or '').strip()

    with closing(get_db_connection()) as conn:
        all_active_rows = conn.execute("SELECT * FROM stu_put_piles WHERE is_active_on_pad = 1 ORDER BY batch_number ASC, pile_seq ASC").fetchall()
        all_active = _hydrate_put_piles(conn, all_active_rows)

        placeholders = ','.join(['?'] * len(pile_ids))
        sel_rows = conn.execute(f"SELECT * FROM stu_put_piles WHERE id IN ({placeholders}) AND is_active_on_pad = 1", pile_ids).fetchall()
        if not sel_rows:
            return jsonify({'success': False, 'error': 'No active pad piles matched the selection.'}), 404

        selected_piles = _hydrate_put_piles(conn, sel_rows)
        total_tons = round(sum(float(p.get('weight_tons') or 0.0) for p in selected_piles), 2)
        if not notes:
            notes = f"{len(selected_piles)} pile move to 35-7"

        snap_payload = {
            'mode': 'GREEN_MAP',
            'piles': all_active,
            'green_pile_ids': pile_ids,
        }
        now_iso = datetime.now().isoformat()
        cur = conn.execute('''
            INSERT INTO stu_put_pile_map_snapshots (
                map_type, map_date, covered_time, final_map_by,
                released_to_landfill_date, landfill_grid, total_tonnage_moved,
                pile_count, notes, snapshot_json, created_at
            ) VALUES ('GREEN_MAP', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (
            map_date, covered_time, final_map_by,
            released_date, landfill_grid, total_tons,
            len(selected_piles), notes, json.dumps(snap_payload), now_iso
        ))
        snapshot_id = cur.lastrowid

        # Mark selected piles as released & clear their pad circles
        conn.execute(f'''
            UPDATE stu_put_piles
            SET status = 'RELEASED_TO_LANDFILL',
                is_active_on_pad = 0,
                landfill_release_id = ?,
                landfill_release_date = ?,
                landfill_grid = ?,
                updated_at = ?
            WHERE id IN ({placeholders})
        ''', [snapshot_id, released_date, landfill_grid, now_iso] + pile_ids)

        # Reconcile with vpi_disposal_log so released put piles are attributed to the Green Map date and never double-counted by VPI uploads
        batch_id = f"GREEN_MAP_{snapshot_id}"
        for p in selected_piles:
            t_no = str(p.get('track_no') or '').strip().upper()
            if not t_no:
                continue
            wt_tons = float(p.get('weight_tons') or 0.0)
            wt_lbs = float(p.get('weight_lbs') or round(wt_tons * 2000.0, 2))
            prof_summary = ''
            voc_ppm = 0.0
            if p.get('manifests'):
                profs = [str(m.get('profile_number') or '').strip().upper() for m in p['manifests'] if m.get('profile_number')]
                prof_summary = profs[0] if profs else ''
                if prof_summary:
                    prow = conn.execute("SELECT voc_percentage FROM profiles WHERE TRIM(UPPER(profile_number)) = ?", (prof_summary,)).fetchone()
                    if prow and prow['voc_percentage'] is not None:
                        try:
                            voc_ppm = float(prow['voc_percentage'])
                        except (TypeError, ValueError):
                            voc_ppm = 0.0
            voc_product = round(voc_ppm * wt_tons, 4)
            conn.execute('''
                INSERT OR REPLACE INTO vpi_disposal_log (
                    batch_id, track_no, processed_date, upload_timestamp,
                    inb_prof, manifest, job_id, process_type, item_category,
                    weight_lbs, weight_tons, voc_ppm, voc_weight_product,
                    last_location, vpi_filename
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'PUT PILE', 'PUT_PILE', ?, ?, ?, ?, ?, ?)
            ''', (
                batch_id, t_no, released_date, now_iso,
                prof_summary or 'STU-PUT-PILE', p.get('manifests_display') or p.get('batch_label'),
                p.get('batch_label'), wt_lbs, round(wt_tons, 4), voc_ppm, voc_product,
                f"Unit 35-7 {landfill_grid}".strip(), f"Green Map #{snapshot_id}"
            ))

        conn.commit()

    try:
        from shared_state import socketio
        socketio.emit('truck_update', {'date': released_date, 'action': 'green_map_released', 'snapshot_id': snapshot_id, 'disposed_tons': total_tons})
        socketio.emit('put_pile_update', {'action': 'green_map_released', 'snapshot_id': snapshot_id, 'disposed_tons': total_tons})
    except Exception:
        pass

    return jsonify({
        'success': True,
        'snapshot_id': snapshot_id,
        'released_count': len(selected_piles),
        'total_tonnage_moved': total_tons,
    })


@stu_bp.route('/api/stu/put_piles/undo_green_map', methods=['POST'])
def api_stu_put_piles_undo_green_map():
    from routes_admin import is_admin_authenticated
    if not is_admin_authenticated():
        return jsonify({'status': 'error', 'success': False, 'error': 'Admin authentication required.', 'login_url': '/admin/login'}), 401
    data = request.get_json(silent=True) or request.form.to_dict()
    snapshot_id = data.get('snapshot_id')
    if not snapshot_id:
        return jsonify({'success': False, 'error': 'snapshot_id is required'}), 400

    with closing(get_db_connection()) as conn:
        snap = conn.execute("SELECT * FROM stu_put_pile_map_snapshots WHERE id = ?", (int(snapshot_id),)).fetchone()
        if not snap:
            return jsonify({'success': False, 'error': 'Snapshot not found'}), 404
        rel_date = snap['released_to_landfill_date'] or snap['map_date']
        if snap['map_type'] == 'GREEN_MAP':
            conn.execute('''
                UPDATE stu_put_piles
                SET status = 'READY_TO_RELEASE',
                    is_active_on_pad = 1,
                    landfill_release_id = NULL,
                    landfill_release_date = NULL,
                    landfill_grid = NULL,
                    updated_at = ?
                WHERE landfill_release_id = ?
            ''', (datetime.now().isoformat(), int(snapshot_id)))
            conn.execute("DELETE FROM vpi_disposal_log WHERE batch_id = ?", (f"GREEN_MAP_{int(snapshot_id)}",))
        conn.execute("DELETE FROM stu_put_pile_map_snapshots WHERE id = ?", (int(snapshot_id),))
        conn.commit()

    try:
        from shared_state import socketio
        socketio.emit('truck_update', {'date': rel_date, 'action': 'green_map_undone', 'snapshot_id': int(snapshot_id)})
        socketio.emit('put_pile_update', {'action': 'green_map_undone', 'snapshot_id': int(snapshot_id)})
    except Exception:
        pass

    return jsonify({'success': True})


@stu_bp.route('/stu/put_piles/export_pdf', methods=['GET'])
def export_put_pile_map_pdf():
    snapshot_id = request.args.get('snapshot_id')
    mode = str(request.args.get('mode') or 'RELEASE_MAP').strip().upper()
    include_labs = request.args.get('include_labs', '0') in ('1', 'true', 'yes')

    with closing(get_db_connection()) as conn:
        green_ids = []
        if snapshot_id:
            snap = conn.execute("SELECT * FROM stu_put_pile_map_snapshots WHERE id = ?", (int(snapshot_id),)).fetchone()
            if not snap:
                return "Map snapshot not found.", 404
            snap_data = _safe_json_loads(snap['snapshot_json'], {})
            piles_list = snap_data.get('piles') or []
            green_ids = snap_data.get('green_pile_ids') or []
            mode = snap['map_type'] or mode
            map_meta = dict(snap)
        else:
            active_rows = conn.execute("SELECT * FROM stu_put_piles WHERE is_active_on_pad = 1 ORDER BY batch_number ASC, pile_seq ASC").fetchall()
            piles_list = _hydrate_put_piles(conn, active_rows)
            selected_param = (request.args.get('green_ids') or '').strip()
            if selected_param:
                green_ids = [int(x) for x in selected_param.split(',') if x.strip().isdigit()]
            map_meta = {
                'map_date': request.args.get('map_date') or date.today().strftime('%m/%d/%Y'),
                'covered_time': request.args.get('covered_time') or '',
                'final_map_by': request.args.get('final_map_by') or '',
                'released_to_landfill_date': request.args.get('released_date') or '',
                'landfill_grid': request.args.get('landfill_grid') or '',
                'total_tonnage_moved': request.args.get('total_tonnage_moved') or '',
                'released_to_stu_date': request.args.get('released_to_stu_date') or '',
                'notes': request.args.get('notes') or '',
            }

        attached_pdfs = []
        if include_labs:
            for p in piles_list:
                for ls in (p.get('lab_samples') or []):
                    sp = ls.get('pdf_stored_path')
                    if sp and os.path.exists(sp):
                        attached_pdfs.append(sp)

    out_buf = BytesIO()
    stu_services.create_put_pile_map_pdf(
        out_buf,
        map_meta=map_meta,
        piles_list=piles_list,
        mode=mode,
        green_pile_ids=green_ids,
        attached_lab_pdfs=attached_pdfs,
    )
    out_buf.seek(0)
    prefix = 'Green_Map' if mode == 'GREEN_MAP' else 'Release_Map'
    dt_tag = _re.sub(r'[^0-9A-Za-z_-]', '-', str(map_meta.get('map_date') or date.today().isoformat()))
    return send_file(out_buf, mimetype='application/pdf', as_attachment=True, download_name=f"STU_{prefix}_{dt_tag}.pdf")


