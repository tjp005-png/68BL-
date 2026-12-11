import os
import re
import math
import io
import json
from io import BytesIO
from datetime import datetime, date
from collections import defaultdict
import pdfplumber

from reportlab.pdfgen import canvas
from reportlab.lib.pagesizes import letter, landscape
from reportlab.lib import colors
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Spacer, Paragraph
from reportlab.lib.units import inch
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from pypdf import PdfWriter, PdfReader

TARGET_ROUTING_CODE = "BL"
PERMITTED_CODES = {'CBP', 'CNO', 'CBPS', 'CNOS', 'CNIA', 'CCS', 'CCSS', 'D23', 'D80L', 'LLF', 'CBPR'}

def safe_xml(text):
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

def _parse_date_safe(date_str):
    if not date_str:
        return None
    cleaned = str(date_str).strip()
    for fmt in ("%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d", "%m-%d-%Y", "%m-%d-%y"):
        try:
            return datetime.strptime(cleaned, fmt)
        except ValueError:
            pass
    return None


def parse_drum_date_to_iso(raw_val):
    """Parse common WIN / scan / SQLite date strings into ISO 'YYYY-MM-DD', or '' if invalid."""
    if not raw_val:
        return ""
    s = str(raw_val).strip()
    if not s or s.upper() in ("NONE", "NULL", "NAN", "N/A", "---", "UNKNOWN"):
        return ""
    # Handle ISO timestamps like '2026-11-23T10:15:00'
    if re.match(r"^\d{4}-\d{2}-\d{2}", s):
        try:
            return datetime.strptime(s[:10], "%Y-%m-%d").strftime("%Y-%m-%d")
        except ValueError:
            pass
    dt = _parse_date_safe(s)
    return dt.strftime("%Y-%m-%d") if dt else ""


def resolve_drum_received_date(last_scan_date=None, job_id=None, fallback_date=None):
    """Resolve the true plant arrival/received ISO date for a drum container.

    Priority:
      1. WIN VPI `Last Scan Date` (e.g. '11/17/2026' -> '2026-11-17')
      2. Leading date prefix inside `job_id` (e.g. '11172026TR625405' -> '2026-11-17',
         '111026TR625274' -> '2026-11-10')
      3. Fallback date (existing receipt date / `import_date` / `processed_date`)
    """
    iso_scan = parse_drum_date_to_iso(last_scan_date)
    if iso_scan:
        return iso_scan

    j_str = str(job_id or "").strip().upper()
    if j_str:
        m8 = re.match(r"^(\d{2})(\d{2})(20\d{2})(?:[^0-9]|$)", j_str)
        if m8:
            try:
                mm, dd, yyyy = int(m8.group(1)), int(m8.group(2)), int(m8.group(3))
                return datetime(yyyy, mm, dd).strftime("%Y-%m-%d")
            except ValueError:
                pass
        m6 = re.match(r"^(\d{2})(\d{2})(\d{2})(?:[^0-9]|$)", j_str)
        if m6:
            try:
                mm, dd, yy = int(m6.group(1)), int(m6.group(2)), int(m6.group(3))
                if 20 <= yy <= 40:
                    return datetime(2000 + yy, mm, dd).strftime("%Y-%m-%d")
            except ValueError:
                pass

    return parse_drum_date_to_iso(fallback_date)


def upsert_drum_receipt_history(conn, rows):
    """Persist drum VPI weights and original received dates across uploads and disposal."""
    if not rows:
        return 0
    now_iso = datetime.now().isoformat()
    params = []
    for row in rows:
        if hasattr(row, "keys"):
            g = lambda k, d=None: row[k] if k in row.keys() else d
        else:
            g = row.get

        track_no = str(g("track_no") or g("drum_id") or "").strip().upper()
        if not track_no:
            continue
        pt = str(g("process_type") or "").strip().upper()
        item_cat = str(g("item_category") or "").strip().upper()
        if "PUT" in pt or item_cat == "PUT_PILE":
            continue

        inb_prof = str(g("inb_prof") or g("profile") or "").strip().upper()
        raw_profile = str(g("raw_profile") or "").strip().upper()
        display_profile = str(g("display_profile") or "").strip()
        manifest = str(g("manifest") or "").strip().upper()
        manifest_line = str(g("manifest_line") or "").strip()
        job_id = str(g("job_id") or "").strip()
        try:
            wt = float(g("weight_lbs") if g("weight_lbs") is not None else (g("weight") or 0.0))
        except (ValueError, TypeError):
            wt = 0.0
        wt = round(wt, 2) if wt > 0 else 0.0
        try:
            lbl_wt = float(g("label_weight") or 0.0)
        except (ValueError, TypeError):
            lbl_wt = 0.0
        lbl_wt = round(lbl_wt, 2) if lbl_wt > 0 else 0.0

        raw_lmeta = g("label_meta_json")
        if not raw_lmeta and isinstance(g("label_meta"), dict) and any(g("label_meta").values()):
            try:
                raw_lmeta = json.dumps(g("label_meta"), separators=(",", ":"))
            except Exception:
                raw_lmeta = ""
        lbl_meta_str = str(raw_lmeta or "").strip()

        rec_date = parse_drum_date_to_iso(g("received_date"))
        last_vpi = parse_drum_date_to_iso(g("last_vpi_date"))
        try:
            ph_val = float(g("ph") or 0.0)
        except (ValueError, TypeError):
            ph_val = 0.0
        try:
            voc_val = float(g("voc_ppm") or 0.0)
        except (ValueError, TypeError):
            voc_val = 0.0
        status_val = str(g("status") or "").strip()
        csize = str(g("container_size") or "").strip()
        is_inter = 1 if g("is_inter") else 0
        weight_source = str(g("weight_source") or "").strip().upper()
        if not weight_source and wt > 0:
            weight_source = "VPI"
        processed_manually = 1 if g("processed_manually") else 0

        params.append((
            track_no,
            inb_prof,
            raw_profile,
            display_profile,
            manifest,
            manifest_line,
            job_id,
            wt,
            lbl_wt,
            lbl_meta_str,
            rec_date,
            last_vpi,
            pt,
            ph_val,
            voc_val,
            status_val,
            csize,
            is_inter,
            weight_source,
            processed_manually,
            now_iso,
        ))

    if not params:
        return 0

    conn.executemany(
        """
        INSERT INTO drum_receipt_history (
            track_no, inb_prof, raw_profile, display_profile, manifest, manifest_line,
            job_id, weight_lbs, label_weight, label_meta_json, received_date, last_vpi_date, process_type,
            ph, voc_ppm, status, container_size, is_inter, weight_source, processed_manually, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(track_no) DO UPDATE SET
            inb_prof = CASE
                WHEN COALESCE(excluded.inb_prof, '') != ''
                     AND (
                         COALESCE(drum_receipt_history.inb_prof, '') = ''
                         OR (UPPER(excluded.inb_prof) NOT LIKE '%INTER%' AND UPPER(excluded.inb_prof) != 'SBND')
                     )
                THEN excluded.inb_prof
                ELSE COALESCE(NULLIF(drum_receipt_history.inb_prof, ''), excluded.inb_prof)
            END,
            raw_profile = COALESCE(NULLIF(excluded.raw_profile, ''), drum_receipt_history.raw_profile),
            display_profile = COALESCE(NULLIF(excluded.display_profile, ''), drum_receipt_history.display_profile),
            manifest = COALESCE(NULLIF(excluded.manifest, ''), drum_receipt_history.manifest),
            manifest_line = COALESCE(NULLIF(excluded.manifest_line, ''), drum_receipt_history.manifest_line),
            job_id = COALESCE(NULLIF(excluded.job_id, ''), drum_receipt_history.job_id),
            weight_lbs = CASE
                WHEN excluded.weight_source = 'MANUAL' AND excluded.weight_lbs > 0 THEN excluded.weight_lbs
                WHEN drum_receipt_history.weight_source = 'MANUAL' AND COALESCE(drum_receipt_history.weight_lbs, 0) > 0 THEN drum_receipt_history.weight_lbs
                WHEN excluded.weight_lbs > 0 THEN excluded.weight_lbs
                ELSE COALESCE(drum_receipt_history.weight_lbs, 0.0)
            END,
            label_weight = CASE
                WHEN excluded.label_weight > 0 THEN excluded.label_weight
                ELSE COALESCE(drum_receipt_history.label_weight, 0.0)
            END,
            label_meta_json = COALESCE(NULLIF(excluded.label_meta_json, ''), drum_receipt_history.label_meta_json),
            weight_source = CASE
                WHEN excluded.weight_source = 'MANUAL' AND excluded.weight_lbs > 0 THEN 'MANUAL'
                WHEN drum_receipt_history.weight_source = 'MANUAL' AND COALESCE(drum_receipt_history.weight_lbs, 0) > 0 THEN 'MANUAL'
                WHEN excluded.weight_lbs > 0 THEN COALESCE(NULLIF(excluded.weight_source, ''), 'VPI')
                WHEN excluded.weight_source = 'PROCESSED_NO_WT' THEN 'PROCESSED_NO_WT'
                ELSE COALESCE(drum_receipt_history.weight_source, '')
            END,
            received_date = CASE
                WHEN COALESCE(drum_receipt_history.received_date, '') != ''
                     AND COALESCE(excluded.received_date, '') != ''
                THEN MIN(drum_receipt_history.received_date, excluded.received_date)
                ELSE COALESCE(NULLIF(drum_receipt_history.received_date, ''), NULLIF(excluded.received_date, ''))
            END,
            last_vpi_date = COALESCE(NULLIF(excluded.last_vpi_date, ''), drum_receipt_history.last_vpi_date),
            process_type = CASE
                WHEN COALESCE(excluded.process_type, '') != ''
                     AND excluded.process_type != 'PENDING SAMPLING'
                THEN excluded.process_type
                ELSE COALESCE(NULLIF(drum_receipt_history.process_type, ''), excluded.process_type)
            END,
            ph = CASE WHEN excluded.ph != 0 THEN excluded.ph ELSE COALESCE(drum_receipt_history.ph, 0.0) END,
            voc_ppm = CASE WHEN excluded.voc_ppm > 0 THEN excluded.voc_ppm ELSE COALESCE(drum_receipt_history.voc_ppm, 0.0) END,
            status = CASE
                WHEN excluded.processed_manually = 1 THEN COALESCE(NULLIF(excluded.status, ''), drum_receipt_history.status)
                WHEN drum_receipt_history.processed_manually = 1 AND excluded.weight_lbs <= 0 THEN COALESCE(NULLIF(drum_receipt_history.status, ''), 'DISPOSED')
                ELSE COALESCE(NULLIF(excluded.status, ''), drum_receipt_history.status)
            END,
            processed_manually = CASE
                WHEN excluded.processed_manually = 1 THEN 1
                ELSE COALESCE(drum_receipt_history.processed_manually, 0)
            END,
            container_size = COALESCE(NULLIF(excluded.container_size, ''), drum_receipt_history.container_size),
            is_inter = CASE WHEN excluded.is_inter = 1 THEN 1 ELSE COALESCE(drum_receipt_history.is_inter, 0) END,
            updated_at = excluded.updated_at
        """,
        params,
    )
    return len(params)

def evaluate_and_update_voc_requirement(conn, profile, drum_id, manifest, status, commit_audit=True, skip_profile_ensure=False):
    if not profile or profile == "N/A": return "UNKNOWN PROFILE"

    today_str = datetime.now().strftime("%Y-%m-%d")
    trigger_alert = ""
    
    if not skip_profile_ensure:
        from database import ensure_profile_exists
        ensure_profile_exists(conn, profile, commit=False)
    
    prof_clean = str(profile or '').strip().upper()
    master_row = conn.execute(
        "SELECT voc_percentage FROM profiles WHERE TRIM(UPPER(profile_number)) = ? "
        "ORDER BY COALESCE(is_user_modified, 0) DESC, rowid DESC LIMIT 1",
        (prof_clean,),
    ).fetchone()
    try:
        baseline_voc = float(master_row[0]) if (master_row and master_row[0] is not None) else -1.0
    except (ValueError, TypeError):
        baseline_voc = -1.0
    cp_number = "________" 

    profile_upper = prof_clean
    if 'CNIA' in profile_upper:
        return "ASBESTOS - DO NOT SAMPLE"
    if 'D80L' in profile_upper:
        return "D80L - VISUAL ONLY (NO SAMPLE)"

    tracker_row = conn.execute("SELECT drums_since_last_test, last_voc_test_date FROM compliance_tracker WHERE profile = ?", (profile,)).fetchone()
    is_voc_subject = (baseline_voc > 50.0) or (baseline_voc < 0.0)

    if not tracker_row:
        initial_count = 1 if is_voc_subject else 0
        if commit_audit:
            conn.execute(
                "INSERT INTO compliance_tracker (profile, last_voc_test_date, drums_since_last_test) VALUES (?, ?, ?)",
                (profile, today_str, initial_count),
            )
        drums_count = initial_count
    else:
        try:
            prev_count = int(tracker_row[0] or 0)
        except (ValueError, TypeError):
            prev_count = 0
        # Only increment 1-in-10 Subpart CC VOC counter for VOC-regulated (>50 ppmw) or unverified baselines
        drums_count = (prev_count + 1) if is_voc_subject else 0
    
    if status == "NOT FOUND" or (not tracker_row and baseline_voc < 0):
        trigger_alert = f"NEW PROFILE CP1 / VOC (CP: {cp_number})"
        drums_count = 1
        if commit_audit:
            conn.execute("UPDATE compliance_tracker SET last_voc_test_date = ? WHERE profile = ?", (today_str, profile))
        
    elif status in ("EXPIRED", "RECERT", "NEEDS_REVIEW", "PENDING_LAS", "REJECTED", "INACTIVE", "NOT_APPROVED"):
        if status in ("EXPIRED", "RECERT"):
            trigger_alert = f"EXPIRED PROFILE RECERT / VOC (CP: {cp_number})"
        elif status == "PENDING_LAS":
            trigger_alert = f"PENDING LAS / VOC VERIFY (CP: {cp_number})"
        elif status in ("REJECTED", "INACTIVE", "NOT_APPROVED"):
            trigger_alert = f"HOLD / NOT APPROVED PROFILE CP1 / VOC (CP: {cp_number})"
        else:
            trigger_alert = f"REVIEW REQUIRED / VOC (CP: {cp_number})"
        drums_count = 1
        if commit_audit:
            conn.execute("UPDATE compliance_tracker SET last_voc_test_date = ? WHERE profile = ?", (today_str, profile))
        
    elif baseline_voc > 50.0:
        # Container Loads (VOC > 50 ppmw): FP/VOC at strict ceil(N/10)
        trigger_alert = "Fingerprint / VOC Test"
        drums_count = 1
        if commit_audit:
            conn.execute("UPDATE compliance_tracker SET last_voc_test_date = ? WHERE profile = ?", (today_str, profile))
        
    else:
        trigger_alert = "FingerPrint"
        drums_count = 0
        
    if commit_audit:
        conn.execute("UPDATE compliance_tracker SET drums_since_last_test = ? WHERE profile = ?", (drums_count, profile))

        if "VOC" in trigger_alert or "CP1" in trigger_alert or "RECERT" in trigger_alert:
            existing = conn.execute("SELECT log_id FROM audit_log WHERE drum_id = ?", (drum_id,)).fetchone()
            if existing:
                conn.execute('''
                    UPDATE audit_log SET timestamp = ?, trigger_reason = ? WHERE drum_id = ?
                ''', (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), trigger_alert, drum_id))
            else:
                conn.execute('''
                    INSERT INTO audit_log (timestamp, profile, drum_id, manifest, trigger_reason, chemist_name, voc_result)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                ''', (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), profile, drum_id, manifest, trigger_alert, "PENDING", None))

    return trigger_alert

def _is_inter_drum_record(d):
    """Return True if a drum record originated from an *-INTER or SBND batched label."""
    if d.get('is_inter'):
        return True
    for field in ('raw_profile', 'display_profile', 'profile'):
        val = str(d.get(field) or '').strip().upper()
        if not val:
            continue
        if 'INTER' in val or val == 'SBND' or val.startswith('SBND '):
            return True
    return False


def process_drums(conn, drums, commit_audit=True, respect_manual_picks=False):
    picklist = []
    total_samples = 0
    sample_counter = 1 
    session_tested_profiles = set()
    today = datetime.now().date()
    import pandas as pd
    
    processed_drums = []
    ensured_profiles = set()
    from database import ensure_profile_exists
    from profile_services import resolve_effective_profile_state

    distinct_profs = sorted({
        str(d.get('profile') or '').strip().upper()
        for d in drums
        if str(d.get('profile') or '').strip() and str(d.get('profile') or '').strip().upper() != 'N/A'
    })
    for p_num in distinct_profs:
        ensure_profile_exists(conn, p_num, commit=False)
        ensured_profiles.add(p_num)

    # Batch-fetch profiles, active waste_acceptance_log overrides, and compliance_tracker (eliminates N+1 loops)
    prof_map = {}
    wa_map = {}
    tracker_map = {}
    for idx in range(0, len(distinct_profs), 500):
        chunk = distinct_profs[idx:idx + 500]
        ph_sql = ','.join(['?'] * len(chunk))
        for pr in conn.execute(
            f"SELECT rowid, TRIM(UPPER(profile_number)) AS p_key, status, expiration_date, special_handling, voc_percentage, generator, win_code, "
            f"drum_wvi_text, drum_wvi_winweb_synced, is_user_modified, last_modified_date, last_modified_epoch "
            f"FROM profiles WHERE TRIM(UPPER(profile_number)) IN ({ph_sql}) "
            f"ORDER BY COALESCE(is_user_modified, 0) ASC, rowid ASC",
            chunk,
        ).fetchall():
            prof_map[pr['p_key']] = dict(pr)
        for wa in conn.execute(
            f"SELECT id, TRIM(UPPER(profile_number)) AS p_key, status, expiration_date, last_updated, status_updated_at, status_updated_epoch "
            f"FROM waste_acceptance_log WHERE COALESCE(is_archived, 0) = 0 AND TRIM(UPPER(profile_number)) IN ({ph_sql}) "
            f"ORDER BY id ASC",
            chunk,
        ).fetchall():
            wa_map[wa['p_key']] = dict(wa)
        for tr in conn.execute(
            f"SELECT TRIM(UPPER(profile)) AS p_key, last_voc_test_date, drums_since_last_test "
            f"FROM compliance_tracker WHERE TRIM(UPPER(profile)) IN ({ph_sql})",
            chunk,
        ).fetchall():
            tracker_map[tr['p_key']] = dict(tr)

    preview_tracker_seen = set(tracker_map.keys())

    for d in drums:
        raw_profile_val = str(d.get('raw_profile') or d.get('profile') or 'N/A').strip().upper()
        is_inter_flag = _is_inter_drum_record(d)
        profile_num = str(d.get('profile', '') or '').strip().upper()
        wc_upper = str(d.get('waste_code', '') or '').strip().upper()

        prof_row = prof_map.get(profile_num) if profile_num and profile_num != 'N/A' else None
        wa_row = wa_map.get(profile_num) if profile_num and profile_num != 'N/A' else None

        db_win_code = str(prof_row['win_code'] or '').strip().upper() if prof_row else ''
        prof_found = bool(prof_row and str(prof_row['status'] or '').strip().upper() != 'NOT FOUND')
        if prof_found:
            from drum_wvi_templates import resolve_profile_drum_wvi as _resolve_wvi
            _wvi_res = _resolve_wvi(dict(prof_row))
            db_wvi_synced = bool(_wvi_res['is_synced'])
            needs_winweb_wvi = bool(not is_inter_flag and _wvi_res['needs_winweb_update'])
        else:
            db_wvi_synced = False
            needs_winweb_wvi = False

        is_asbestos_flag = bool(
            d.get('is_asbestos')
            or wc_upper == 'CNIA'
            or db_win_code == 'CNIA'
            or 'CNIA' in profile_num
        )
        is_d80l_flag = bool(
            not is_asbestos_flag and (
                d.get('is_d80l')
                or wc_upper == 'D80L'
                or db_win_code == 'D80L'
                or 'D80L' in profile_num
            )
        )

        if is_asbestos_flag:
            raw_gen = str(prof_row['generator'] or '').strip() if prof_row else ''
            gen_clean = raw_gen if raw_gen and raw_gen.lower() not in ('none', 'null', 'nan') else (d.get('generator') or "ASBESTOS / CNIA")
            processed_drums.append({
                **d,
                "profile": profile_num or d.get('profile', 'N/A'),
                "raw_profile": raw_profile_val,
                "is_inter": is_inter_flag,
                "is_asbestos": True,
                "is_d80l": False,
                "is_visual_only": True,
                "waste_code": wc_upper if wc_upper not in ('', 'N/A') else 'CNIA',
                "voc_testing_trigger": "ASBESTOS - DO NOT SAMPLE",
                "potential_trigger": "ASBESTOS - DO NOT SAMPLE",
                "coding_notes": "Asbestos - Do Not Open/Sample",
                "is_magnet": False,
                "prof_status": "VALID" if prof_found else "NOT FOUND",
                "baseline_voc": 0.0,
                "generator": gen_clean,
                "wvi_synced": db_wvi_synced,
                "needs_winweb_wvi": needs_winweb_wvi,
            })
            continue

        if is_d80l_flag:
            raw_gen = str(prof_row['generator'] or '').strip() if prof_row else ''
            gen_clean = raw_gen if raw_gen and raw_gen.lower() not in ('none', 'null', 'nan') else (d.get('generator') or "D80L / VISUAL ONLY")
            processed_drums.append({
                **d,
                "profile": profile_num or d.get('profile', 'N/A'),
                "raw_profile": raw_profile_val,
                "is_inter": is_inter_flag,
                "is_asbestos": False,
                "is_d80l": True,
                "is_visual_only": True,
                "waste_code": wc_upper if wc_upper not in ('', 'N/A') else 'D80L',
                "voc_testing_trigger": "D80L - VISUAL ONLY (NO SAMPLE)",
                "potential_trigger": "D80L - VISUAL ONLY (NO SAMPLE)",
                "coding_notes": "D80L - Visual Only (No Sample Required)",
                "is_magnet": False,
                "prof_status": "VALID" if prof_found else "NOT FOUND",
                "baseline_voc": 0.0,
                "generator": gen_clean,
                "wvi_synced": db_wvi_synced,
                "needs_winweb_wvi": needs_winweb_wvi,
            })
            continue

        status = "VALID"
        baseline_voc = -1.0
        coding_notes = ""
        lbl_meta_d = d.get('label_meta') if isinstance(d.get('label_meta'), dict) else {}
        label_gen_fallback = str(lbl_meta_d.get('generator') or d.get('generator') or '').strip()
        generator_name = ""
        if not prof_found: 
            status = "NOT FOUND"
            generator_name = label_gen_fallback
        else:
            coding_notes = prof_row['special_handling'] if prof_row['special_handling'] else ""
            raw_gen = str(prof_row['generator'] or '').strip()
            generator_name = (
                raw_gen
                if raw_gen and raw_gen.lower() not in ('none', 'null', 'nan')
                else label_gen_fallback
            )
            try:
                baseline_voc = float(prof_row['voc_percentage']) if prof_row['voc_percentage'] is not None else -1.0
            except (ValueError, TypeError):
                baseline_voc = -1.0

            eff_status, eff_exp = resolve_effective_profile_state(prof_row, wa_row)
            eff_upper = str(eff_status or '').strip().upper()
            if eff_upper in ('EXPIRED', 'EXP', 'RECERTIFICATION'):
                status = "EXPIRED"
            elif eff_upper in ('S', 'PENDING', 'PENDING LAS'):
                status = "PENDING_LAS"
            elif eff_upper in ('NOT APPROVED',):
                status = "NOT_APPROVED"
            elif eff_upper in ('REJECTED', 'INACTIVE'):
                status = eff_upper
            elif eff_upper in ('NEEDS REVIEW',):
                status = "NEEDS_REVIEW"

            if status == "VALID" and eff_exp:
                exp_str = str(eff_exp).strip().lower()
                if exp_str not in ("no date", "none", "null", "nan", ""):
                    try:
                        exp_dt = pd.to_datetime(exp_str, errors='coerce')
                        if pd.notna(exp_dt) and exp_dt.date() < today:
                            status = "EXPIRED"
                    except Exception: pass

            # Verify that annual VOC analytical re-certification date is within active 365-day window
            tracker = tracker_map.get(profile_num)
            if tracker and tracker.get('last_voc_test_date'):
                try:
                    last_voc_dt = pd.to_datetime(tracker['last_voc_test_date'], errors='coerce')
                    if pd.notna(last_voc_dt) and (today - last_voc_dt.date()).days > 365:
                        status = "EXPIRED"
                except Exception: pass

        if profile_num in session_tested_profiles:
            status = "VALID"

        # Compute potential trigger for UI preview even if drum isn't initially picked
        potential_trig = evaluate_and_update_voc_requirement(conn, profile_num, d.get('drum_id', ''), d.get('manifest', ''), status, commit_audit=False, skip_profile_ensure=True)

        # Prioritize magnets: non-VALID status (NOT FOUND, EXPIRED, PENDING_LAS, REJECTED, etc.) or VOC > 50 ppmw
        is_magnet = (status != 'VALID') or (baseline_voc > 50.0)
        processed_drums.append({
            **d,
            "profile": profile_num or d.get('profile', 'N/A'),
            "raw_profile": raw_profile_val,
            "is_inter": is_inter_flag,
            "is_asbestos": False,
            "is_d80l": False,
            "is_visual_only": False,
            "prof_status": status,
            "baseline_voc": baseline_voc,
            "coding_notes": coding_notes,
            "is_magnet": is_magnet,
            "generator": generator_name,
            "potential_trigger": potential_trig,
            "wvi_synced": db_wvi_synced,
            "needs_winweb_wvi": needs_winweb_wvi,
        })

    asbestos_drums = [d for d in processed_drums if d.get('is_asbestos')]
    d80l_drums = [d for d in processed_drums if d.get('is_d80l')]
    other_drums = [d for d in processed_drums if not d.get('is_visual_only')]

    for d in asbestos_drums:
        # Asbestos drums are surfaced at the top of the picklist and excluded from sampling.
        picklist.append({**d, "reason_not_sampled": "Asbestos - DO NOT SAMPLE", "is_sampled": "No", "sample_num": "ASBESTOS", "voc_testing_trigger": "ASBESTOS - DO NOT SAMPLE"})

    for d in d80l_drums:
        # D80L drums are Visual Only (No Sample Required) and excluded from physical sampling.
        picklist.append({**d, "reason_not_sampled": "D80L - Visual Only (No Sample)", "is_sampled": "No", "sample_num": "VISUAL ONLY", "voc_testing_trigger": "D80L - VISUAL ONLY (NO SAMPLE)"})

    groups = defaultdict(list)
    for d in other_drums:
        groups[(d['manifest'], d['manifest_line'])].append(d)

    for _, drum_list in groups.items():
        count = len(drum_list)
        # Strict ceil(N / 10) count per manifest line item
        base_required = math.ceil(count / 10.0) 
        
        if not respect_manual_picks:
            drum_list.sort(key=lambda x: not x['is_magnet'])
        
        for i, d in enumerate(drum_list):
            if respect_manual_picks:
                is_target = (str(d.get('is_sampled', '')).strip().upper() == 'YES')
            else:
                is_target = (i < base_required)
            s_num = ""
            trig = "FingerPrint"
            if is_target:
                s_num = f"#{sample_counter}"
                sample_counter += 1
                total_samples += 1
                
                curr_status = d.get('prof_status', 'VALID')
                prof_key = d.get('profile', '')
                if prof_key in session_tested_profiles:
                    curr_status = "VALID"
                elif not commit_audit and curr_status == "NOT FOUND" and prof_key in preview_tracker_seen:
                    # Keep preview aligned with commit_audit=True where sample #1 seeded compliance_tracker
                    curr_status = "VALID"

                voc_req = evaluate_and_update_voc_requirement(conn, prof_key, d['drum_id'], d['manifest'], curr_status, commit_audit=commit_audit, skip_profile_ensure=True)
                trig = voc_req
                if not commit_audit and prof_key and prof_key != 'N/A':
                    preview_tracker_seen.add(prof_key)
                if "VOC" in voc_req or "RECERT" in voc_req or "NEW" in voc_req or "LAS" in voc_req or "HOLD" in voc_req or "REVIEW" in voc_req:
                    session_tested_profiles.add(prof_key)
            
            picklist.append({
                **d, "reason_not_sampled": "" if is_target else "Not Selected",
                "is_sampled": "Yes" if is_target else "No", "sample_num": s_num,
                "voc_testing_trigger": trig
            })

    return picklist, total_samples

def extract_label_profile_metadata(text, waste_code=""):
    """Extract generator, EPA ID, DOT/waste descriptions, physical state, waste codes, and PPE from Clean Harbors labels."""
    info = {
        "generator": "",
        "epa_id": "",
        "dot_description": "",
        "waste_description": "",
        "physical_state": "",
        "state_waste_code": "",
        "federal_waste_code": "",
        "ppe_level": "",
        "waste_code": str(waste_code or "").strip().upper() if str(waste_code or "").strip().upper() not in ("", "N/A") else "",
    }
    if not text:
        return info

    # 1. Generator / Shipper (One-Label GENERATOR:/SHIPPER: or Portrait 08 Drum Label Generator Name:)
    m_gen = re.search(
        r'(?:GENERATOR\s+NAME|GENERATOR|SHIPPER)\s*:\s*(.+?)(?=\s+GENERATOR\'?S?\s+EPA\s+ID|\s+EPA\s+ID|\r?\n|$)',
        text,
        re.IGNORECASE,
    )
    if m_gen:
        g_val = re.sub(r'\s+', ' ', m_gen.group(1)).strip()
        if g_val.upper() not in ("NONE", "N/A", "NA"):
            info["generator"] = g_val

    # 2. Generator EPA ID
    m_epa = re.search(r'EPA\s+ID\s*#?\s*:\s*([A-Z0-9-]+)', text, re.IGNORECASE)
    if m_epa:
        val = m_epa.group(1).strip().upper()
        if val not in ("NONE", "N/A", "NA"):
            info["epa_id"] = val

    # 3. Physical State
    m_ps = re.search(r'PHYSICAL\s+STATE\s*:\s*([A-Z/ -]+?)(?=\s+PROFILE|\s+HAZARD|\r?\n|$)', text, re.IGNORECASE)
    if m_ps:
        ps_val = re.sub(r'\s+', ' ', m_ps.group(1)).strip().upper()
        if ps_val not in ("NONE", "N/A", "NA"):
            info["physical_state"] = ps_val

    # 4. Customer Waste Description (One-Label DESCRIPTION: excluding SHIPPING DESCRIPTION:, or Portrait Const:)
    m_desc = re.search(
        r'(?<!SHIPPING )\bDESCRIPTION[ \t]*:[ \t]*([^\r\n]+?)(?=[ \t]+PPE\s+LEVEL|\r?\n|$)',
        text,
        re.IGNORECASE,
    )
    if not m_desc:
        m_desc = re.search(r'\bConst[ \t]*:[ \t]*([^\r\n]+)', text, re.IGNORECASE)
    if m_desc:
        d_val = re.sub(r'\s+', ' ', m_desc.group(1)).strip()
        if d_val and d_val.upper() not in ("NONE", "N/A", "NA"):
            info["waste_description"] = d_val

    # 5. DOT Shipping Description (One-Label multiline block or Portrait UN/NA)
    m_dot = re.search(
        r'U\.S\.\s*D\.O\.T\.\s*SHIPPING\s+DESCRIPTION\s*:\s*\r?\n?(.*?)(?=EPA\s+WASTE\s*#|WEIGHT\s*:|WEIGHT\s+REQD|\bA00[A-Z0-9]{5,}\b)',
        text,
        re.IGNORECASE | re.DOTALL,
    )
    if m_dot:
        raw_dot = re.sub(r'\s+', ' ', m_dot.group(1)).strip()
        wc_clean = info["waste_code"]
        if wc_clean:
            raw_dot = re.sub(rf'\b{re.escape(wc_clean)}(?:-\d+)?\b', '', raw_dot, flags=re.IGNORECASE)
        parts = [p.strip(" ,") for p in raw_dot.split(",")]
        cleaned_parts = [p for p in parts if p and p.upper() not in ("NONE", "N/A", "NA")]
        dot_joined = ", ".join(cleaned_parts).strip(" ,")
        # Strip unmatched trailing ')' from truncated label parentheses while preserving balanced '(...)'
        if dot_joined.endswith(")") and dot_joined.count(")") > dot_joined.count("("):
            dot_joined = dot_joined.rstrip(") ").strip(" ,")
        info["dot_description"] = dot_joined
    else:
        m_un = re.search(r'UN\s*/\s*NA\s*:\s*([^\r\n]+)', text, re.IGNORECASE)
        if m_un:
            un_val = m_un.group(1).strip()
            if un_val.upper() in ("NONE", "N/A", "NA"):
                info["dot_description"] = "NON-RCRA / NON-DOT REGULATED"
            elif un_val:
                info["dot_description"] = un_val

    # 6. EPA Waste # / CA Waste #
    m_wc = re.search(r'EPA\s+WASTE\s*#\s*/\s*CA\s+WASTE\s*#\s*:\s*(.+?)(?=\s+WEIGHT|\r?\n|$)', text, re.IGNORECASE)
    if m_wc:
        tokens = [t.strip().upper() for t in re.split(r'[,;\s/]+', m_wc.group(1)) if t.strip()]
        ca_codes, fed_codes = [], []
        for tok in tokens:
            if tok in ("NONE", "N/A", "NA", "-"):
                continue
            if re.match(r'^\d{3}$', tok):
                if tok not in ca_codes:
                    ca_codes.append(tok)
            elif re.match(r'^[DFKUP]\d{3}[A-Z0-9]*$', tok):
                if tok not in fed_codes:
                    fed_codes.append(tok)
        info["state_waste_code"] = ", ".join(ca_codes)
        info["federal_waste_code"] = ", ".join(fed_codes)

    # 7. PPE Level
    m_ppe = re.search(r'PPE\s+LEVEL\s*:\s*(LEVEL\s+[A-D]|[A-D])\b', text, re.IGNORECASE)
    if m_ppe:
        ppe_val = re.sub(r'\s+', ' ', m_ppe.group(1)).strip().upper()
        info["ppe_level"] = ppe_val if ppe_val.startswith("LEVEL") else f"LEVEL {ppe_val}"

    return info


def parse_drum_labels_from_pdf(file_stream):
    all_drums = []
    seen_drum_ids = set()
    ordered_permitted_codes = sorted(PERMITTED_CODES, key=len, reverse=True)
    try:
        with pdfplumber.open(file_stream) as pdf:
            for page_num, page in enumerate(pdf.pages):
                text = page.extract_text(x_tolerance=1, y_tolerance=3)
                words = page.extract_words(x_tolerance=1, y_tolerance=3, keep_blank_chars=True)
                if not text: continue
                
                full_text_upper = text.upper()

                # On landscape One Labels (width > height), the facility routing code (e.g. BL or SJ)
                # is printed in the bottom-right quadrant (x0 > 550, top > 160), which falls past
                # character 800 in full-page text extraction. Check the routing zone words first
                # on landscape labels so an SJ label with "BL" in an address is never misclassified.
                if page.width > page.height and words:
                    routing_zone_text = " ".join(
                        w['text'].upper() for w in words
                        if w['x0'] > 550 and 160 <= w['top'] <= 245
                    )
                    has_bl = bool(re.search(rf'\b\d*{TARGET_ROUTING_CODE}\b', routing_zone_text))
                    has_other_facility = bool(re.search(r'\b\d*SJ\b', routing_zone_text))
                    if not has_bl and not has_other_facility:
                        has_bl = bool(re.search(rf'\b\d*{TARGET_ROUTING_CODE}\b', full_text_upper))
                else:
                    has_bl = bool(re.search(rf'\b\d*{TARGET_ROUTING_CODE}\b', full_text_upper))

                has_cnia = bool(re.search(r'\bCNIA\b', full_text_upper))
                if not has_bl and not has_cnia: 
                    continue

                drum_x, drum_y, page_h = 100, 700, page.height
                excluded_values = set()
                
                drum_id_match = re.search(r'\b(A00[A-Z0-9]{5,})\b', text, re.IGNORECASE)
                drum_id_val = drum_id_match.group(1).upper() if drum_id_match else None
                if drum_id_val: 
                    excluded_values.add(drum_id_val)
                    for w in words:
                        if drum_id_val in w['text']:
                            drum_x, drum_y = w['x1'], page_h - w['top'] 
                            break

                # Support PROFILE#: style labels
                profile_match = re.search(r'(?:Profile|Prof)[:\s#]*([A-Z0-9-]+)', text, re.IGNORECASE)
                profile_val = profile_match.group(1).upper() if profile_match else None
                if profile_val: excluded_values.add(profile_val)

                raw_profile_val = profile_val if profile_val else "N/A"
                display_profile = raw_profile_val
                is_inter_flag = bool(profile_val and ('INTER' in profile_val or profile_val == 'SBND'))

                if is_inter_flag:
                    comments_match = re.search(r'Comments?[\s:]+([A-Z0-9\-]{5,})', text, re.IGNORECASE)
                    if comments_match:
                        orig_profile = comments_match.group(1).upper()
                        display_profile = f"{profile_val} (Orig: {orig_profile})"
                        profile_val = orig_profile

                manifest_str, min_x0 = "N/A", page.width 
                IGNORE_LIST = ['WEIGHT', 'PROFILE', 'FACILITY', 'GENERATOR', 'WASTE', 'UN/NA', 'INVENTORY', 'CUSTOMER', 'DRUM', 'MGT', 'NUMBER', 'SHIPPER', 'DATE', 'TRACKING', 'ADDRESS', 'TELEPHONE', 'ZIP', 'CAR', 'EPA', 'CLASS', 'HAZARD', 'ACCUMULATION', 'CONTROL', 'CUST', 'NTROL']

                # Explicit regex check for Manifest Tracking / Shipping Document #
                manifest_explicit = re.search(r'(?:MANIFEST\s*(?:TRACKING)?\s*(?:/\s*SHIPPING\s*DOCUMENT)?\s*#?\s*:?\s*)([A-Z0-9-]+)', text, re.IGNORECASE)
                if manifest_explicit:
                    manifest_str = manifest_explicit.group(1).upper()
                else:
                    for word in words:
                        # Split by whitespace to handle combined words caused by keep_blank_chars=True
                        parts = word['text'].split()
                        for part in parts:
                            clean_part = re.sub(r'[^\w\-]', '', part).upper()
                            if (len(clean_part) >= 5 and any(c.isdigit() for c in clean_part) and 
                                re.match(r'^[A-Z0-9-]+$', clean_part) and clean_part not in excluded_values and 
                                not re.match(r'^C000\d+$', clean_part) and
                                not any(x in clean_part for x in IGNORE_LIST)):
                                if word['x0'] < min_x0:
                                    min_x0 = word['x0']
                                    manifest_str = clean_part

                is_asbestos, manifest_line_num, container_size, waste_code = False, "N/A", "N/A", "N/A"
                
                # Immediately catch CNIA from the profile or page-level CNIA marker
                if (profile_val and 'CNIA' in profile_val.upper()) or has_cnia:
                    is_asbestos = True
                    
                search_anchor = manifest_str if manifest_str != "N/A" else profile_val

                if search_anchor:
                    lines = text.split('\n')
                    for line in lines:
                        line_upper = line.upper()
                        cleaned_line = re.sub(r'\s+', '', line_upper)
                        
                        if search_anchor in cleaned_line:
                            if 'CNIA' in line_upper: is_asbestos = True
                            try:
                                # Find where search anchor is in the raw line (so we preserve spaces for rest of the line)
                                idx = line_upper.find(search_anchor) + len(search_anchor)
                                rest_of_line = line[idx:]
                                
                                # Unified line number match: supports both " 1" and " Line#: 1"
                                line_num_match = re.search(r'^\s*(?:Line#?[:\s]*)?([0-9]+[A-Z]?)', rest_of_line, re.IGNORECASE)
                                if line_num_match: 
                                    manifest_line_num = line_num_match.group(1)
                                    rest_of_line = rest_of_line[line_num_match.end():]
                                    
                                # Search manifest line for container size
                                size_match = re.search(r'\b(?:(\d{1,4}\s?(?:DM|DF|DP|CF|TP|GAL|G|TT|FBIN|BIN|BA))|((?:PAL|BAG|BA|CTN|BOX|CY|YARD|YD|FBIN|BIN|TOTE)))\b', rest_of_line, re.IGNORECASE)
                                if size_match: 
                                    container_size = (size_match.group(1) if size_match.group(1) else size_match.group(2)).upper()
                                    wc_match = re.search(r'\b([A-Z0-9]{3,4})\b', rest_of_line[size_match.end():].strip())
                                    if wc_match: 
                                        waste_code = wc_match.group(1).upper()
                            except Exception as ex: 
                                print(f"Error parsing detail lines: {ex}")
                            break 

                if manifest_line_num == "N/A":
                    line_num_fallback = re.search(r'\bLINE\s*#?\s*:\s*([0-9]+[A-Z]?)', text, re.IGNORECASE)
                    if line_num_fallback:
                        manifest_line_num = line_num_fallback.group(1)
                
                # Fallback searches if container size or waste code are not found on the manifest line
                if container_size == "N/A":
                    size_match = re.search(r'\b(?:(\d{1,4}\s?(?:DM|DF|DP|CF|TP|GAL|G|TT|FBIN|BIN|BA))|((?:PAL|BAG|BA|CTN|BOX|CY|YARD|YD|FBIN|BIN|TOTE)))\b', text, re.IGNORECASE)
                    if size_match: 
                        container_size = (size_match.group(1) if size_match.group(1) else size_match.group(2)).upper()

                # Explicit One-Label header process code extraction: "PROFILE#: <prof> <CODE>"
                if waste_code not in PERMITTED_CODES:
                    header_wc_matches = re.findall(r'(?:PROFILE|PROF)\s*#?\s*:\s*[A-Z0-9-]+\s+([A-Z0-9-]+)', full_text_upper)
                    for raw_wc in header_wc_matches:
                        norm_wc = raw_wc.split('-')[0] if raw_wc.startswith('CBP-') else raw_wc
                        if norm_wc in PERMITTED_CODES:
                            waste_code = norm_wc
                            break

                # Longest-first deterministic fallback scan across full page text
                if waste_code not in PERMITTED_CODES:
                    for code in ordered_permitted_codes:
                        if re.search(rf'\b{code}\b', full_text_upper):
                            waste_code = code
                            break

                if waste_code == 'CNIA':
                    is_asbestos = True
                is_d80l = bool(
                    not is_asbestos
                    and (
                        waste_code == 'D80L'
                        or (profile_val and 'D80L' in profile_val.upper())
                        or bool(re.search(r'\bD80L\b', full_text_upper))
                    )
                )
                            
                # UPGRADED: Never delete asbestos or D80L visual-only drums just because they lack a waste code
                if waste_code not in PERMITTED_CODES and not is_asbestos and not is_d80l: 
                    continue

                if drum_id_val and drum_id_val in seen_drum_ids:
                    continue
                if drum_id_val:
                    seen_drum_ids.add(drum_id_val)

                accumulation_match = re.search(r'(?:ACCUMULATION\s*(?:START)?\s*DATE|ACCUM\s*DATE)\s*:?\s*(\d{1,2}/\d{1,2}/\d{2,4})', text, re.IGNORECASE)
                if accumulation_match and accumulation_match.group(1):
                    raw_date = accumulation_match.group(1).strip()
                    was_date_blank = False
                else:
                    raw_date = None
                    was_date_blank = True

                label_weight = 0.0
                weight_match = re.search(r'\bWEIGHT\s*:\s*(\d+(?:,\d{3})*(?:\.\d+)?)\s*(LBS?|KGS?|#)?', text, re.IGNORECASE)
                if weight_match:
                    try:
                        parsed_wt = float(weight_match.group(1).replace(',', ''))
                        if parsed_wt > 0:
                            wt_uom = str(weight_match.group(2) or '').strip().upper()
                            if wt_uom in ('KG', 'KGS'):
                                label_weight = round(parsed_wt * 2.20462, 1)
                            else:
                                label_weight = round(parsed_wt, 2)
                    except (ValueError, TypeError):
                        label_weight = 0.0
                
                eff_waste_code = waste_code if waste_code != "N/A" else ("CNIA" if is_asbestos else ("D80L" if is_d80l else "N/A"))
                label_meta = extract_label_profile_metadata(text, waste_code=eff_waste_code)

                all_drums.append({
                    "drum_id": drum_id_val if drum_id_val else "UNKNOWN",
                    "profile": profile_val if profile_val else "N/A",
                    "raw_profile": raw_profile_val,
                    "display_profile": display_profile,
                    "is_inter": is_inter_flag,
                    "manifest": manifest_str, "manifest_line": manifest_line_num,
                    "accumulation_date": raw_date,
                    "was_date_blank": was_date_blank,
                    "is_asbestos": is_asbestos,
                    "is_d80l": is_d80l,
                    "is_visual_only": bool(is_asbestos or is_d80l),
                    "container_size": container_size,
                    "label_weight": label_weight,
                    "label_meta": label_meta,
                    "waste_code": eff_waste_code,
                    "page_index": page_num, 
                    "coord_x": drum_x, "coord_y": drum_y,
                    "page_width": float(page.width), "page_height": float(page.height)
                })

            # Unify accumulation date across all drums in the load:
            # Overwrite with the latest date being the date the picklist / parsing is generated (today's date).
            # This ensures all drums from the load share the exact same generation accumulation date.
            generation_date = datetime.now().strftime("%m/%d/%Y")
            for d in all_drums:
                d["accumulation_date"] = generation_date

        return all_drums
    except Exception as e:
        print(f"Error parsing PDF: {e}")
        return []

def _format_bench_sheet_test_tag(voc_trigger):
    upper = str(voc_trigger).upper()
    if "ASBESTOS" in upper:
        return "<font color=\"#7C2D12\"><b>Visual Only — Asbestos (No Sample)</b></font>"
    elif "D80L" in upper or "VISUAL ONLY" in upper:
        return "<font color=\"#334155\"><b>Visual Only — D80L (No Sample)</b></font>"
    elif "NEW" in upper or "CP1" in upper or "CP-1" in upper:
        return "<font color=\"#B71C1C\"><b>CP-1 (GC Required)</b></font>"
    elif "RECERT" in upper or "EXPIRED" in upper:
        return "<font color=\"#B71C1C\"><b>Recert (VOCA)</b></font>"
    elif "VOC" in upper:
        return "<font color=\"#0D47A1\"><b>FP / VOC (VOCA)</b></font>"
    elif "FINGERPRINT" in upper:
        return "Fingerprint"
    return safe_xml(voc_trigger)


def build_visual_only_bench_rows(picklist_data):
    """
    Build representative coding-reference rows for Asbestos (CNIA) and D80L Visual-Only drums
    using the 1-in-10 sampling rule (ceil(N/10) rows per manifest + line + profile) so large
    visual-only manifests remain concise on the Lab Bench Sheet while staying visible for coding.
    """
    grouped = defaultdict(list)
    for d in (picklist_data or []):
        wc = str(d.get('waste_code', '') or '').strip().upper()
        s_num = str(d.get('sample_num', '') or '').strip().upper()
        trig = str(d.get('voc_testing_trigger', '') or '').strip().upper()
        is_asb = bool(d.get('is_asbestos') or wc == 'CNIA' or 'ASBESTOS' in s_num or 'ASBESTOS' in trig)
        is_d80 = bool(not is_asb and (d.get('is_d80l') or wc == 'D80L' or 'D80L' in trig))
        if not (is_asb or is_d80):
            continue
        key = (
            str(d.get('manifest', 'N/A') or 'N/A').strip().upper(),
            str(d.get('manifest_line', '1') or '1').strip().upper(),
            str(d.get('profile', 'N/A') or 'N/A').strip().upper(),
            'CNIA' if is_asb else 'D80L',
        )
        grouped[key].append((d, is_asb))

    ref_rows = []
    for (manifest, mline, prof, kind), items in sorted(grouped.items()):
        total_cnt = len(items)
        take_cnt = max(1, math.ceil(total_cnt / 10.0))
        for idx in range(min(take_cnt, total_cnt)):
            d, is_asb = items[idx]
            tag_prefix = "ASB" if is_asb else "D80L"
            label_num = f"{tag_prefix} ({idx + 1}/{total_cnt})"
            trig_label = (
                f"ASBESTOS - Visual Only ({total_cnt} drum{'s' if total_cnt != 1 else ''})"
                if is_asb
                else f"D80L - Visual Only ({total_cnt} drum{'s' if total_cnt != 1 else ''})"
            )
            ref_rows.append({
                **d,
                "sample_num": label_num,
                "waste_code": d.get("waste_code") if d.get("waste_code") not in (None, "", "N/A") else kind,
                "voc_testing_trigger": trig_label,
                "visual_only_total": total_cnt,
            })
    return ref_rows


def create_lab_sheet_pdf(output_buffer, job_name, picklist_data):
    doc = SimpleDocTemplate(
        output_buffer,
        pagesize=landscape(letter),
        topMargin=0.45*inch,
        bottomMargin=0.35*inch,
        leftMargin=0.5*inch,
        rightMargin=0.5*inch
    )
    story = []
    styles = getSampleStyleSheet()

    header_style = ParagraphStyle(
        'SheetHeader',
        parent=styles['Normal'],
        fontName='Helvetica-Bold',
        fontSize=8,
        leading=9.5,
        alignment=1, # TA_CENTER
        textColor=colors.HexColor('#1E293B')
    )

    cell_style_center = ParagraphStyle(
        'CellCenter',
        parent=styles['Normal'],
        fontName='Helvetica',
        fontSize=8,
        leading=9.5,
        alignment=1,
        textColor=colors.black
    )

    cell_style_bold = ParagraphStyle(
        'CellBold',
        parent=styles['Normal'],
        fontName='Helvetica-Bold',
        fontSize=8,
        leading=9.5,
        alignment=1,
        textColor=colors.black
    )

    sampled_drums = [d for d in picklist_data if d.get('is_sampled') == "Yes"]
    visual_only_rows = build_visual_only_bench_rows(picklist_data)
    if not sampled_drums and not visual_only_rows:
        return

    # Chemist signature table
    sig_data = [["Chemist's Name:", "________________________", "Time Testing Start:", "________________", "Time Finished:", "________________"]]
    sig_table = Table(sig_data, colWidths=[1.2*inch, 2.5*inch, 1.4*inch, 1.8*inch, 1.2*inch, 1.9*inch])
    sig_table.setStyle(TableStyle([
        ('ALIGN', (0,0), (-1,-1), 'LEFT'),
        ('VALIGN', (0,0), (-1,-1), 'BOTTOM'),
        ('FONTNAME', (0,0), (-1,-1), 'Helvetica-Bold'),
        ('FONTSIZE', (0,0), (-1,-1), 9),
        ('BOTTOMPADDING', (0,0), (-1,-1), 2),
        ('TOPPADDING', (0,0), (-1,-1), 0),
    ]))
    story.append(Spacer(1, 0.05*inch))
    story.append(sig_table)
    story.append(Spacer(1, 0.10*inch))

    # Split drums into groups
    cp1_drums = []
    voc_fp_drums = []
    remaining_drums = []

    for row in sampled_drums:
        trig = str(row.get('voc_testing_trigger', '')).upper()
        if "CP1" in trig or "RECERT" in trig or "NEW" in trig:
            cp1_drums.append(row)
        elif "VOC" in trig:
            voc_fp_drums.append(row)
        else:
            remaining_drums.append(row)

    col_widths = [0.55*inch, 0.80*inch, 1.05*inch, 0.45*inch, 1.35*inch, 0.60*inch, 0.60*inch, 0.70*inch, 0.75*inch, 1.25*inch, 0.60*inch, 1.30*inch]

    table_data = [[
        Paragraph('Sample #', header_style),
        Paragraph('Drum ID', header_style),
        Paragraph('Profile', header_style),
        Paragraph('Code', header_style),
        Paragraph('Tests Required', header_style),
        Paragraph('FP Result', header_style),
        Paragraph('pH Result', header_style),
        Paragraph('Flash Point<br/><font size="6.5" color="#475569">Result</font>', header_style),
        Paragraph('Free Liquids<br/><font size="6.5" color="#475569">(Y/N)</font>', header_style),
        Paragraph('VOC (ppm)<br/><font size="6" color="#475569">[CP1: GC | Recert/FP: VOCA]</font>', header_style),
        Paragraph('Treatment', header_style),
        Paragraph('CP-1 Lab #', header_style)
    ]]

    t_style = [
        ('BACKGROUND', (0,0), (-1,0), colors.HexColor('#E2E8F0')),
        ('ALIGN', (0,0), (-1,-1), 'CENTER'),
        ('VALIGN', (0,0), (-1,-1), 'MIDDLE'),
        ('GRID', (0,0), (-1,-1), 0.5, colors.HexColor('#64748B')),
        ('TOPPADDING', (0,0), (-1,0), 3),
        ('BOTTOMPADDING', (0,0), (-1,0), 3),
        ('LEFTPADDING', (0,0), (-1,-1), 2),
        ('RIGHTPADDING', (0,0), (-1,-1), 2),
    ]

    current_row = 1

    def append_section(drum_list, title_text, bg_color):
        nonlocal current_row
        if not drum_list:
            return
        divider_cells = [title_text] + [''] * 11
        table_data.append(divider_cells)
        t_style.append(('SPAN', (0, current_row), (-1, current_row)))
        t_style.append(('BACKGROUND', (0, current_row), (-1, current_row), bg_color))
        t_style.append(('TEXTCOLOR', (0, current_row), (-1, current_row), colors.white))
        t_style.append(('FONTNAME', (0, current_row), (-1, current_row), 'Helvetica-Bold'))
        t_style.append(('FONTSIZE', (0, current_row), (-1, current_row), 8.5))
        t_style.append(('ALIGN', (0, current_row), (-1, current_row), 'LEFT'))
        t_style.append(('LEFTPADDING', (0, current_row), (-1, current_row), 6))
        t_style.append(('TOPPADDING', (0, current_row), (-1, current_row), 2.5))
        t_style.append(('BOTTOMPADDING', (0, current_row), (-1, current_row), 2.5))
        current_row += 1

        for row in drum_list:
            s_num = row.get('sample_num', '-')
            d_id = safe_xml(row.get('drum_id', ''))
            prof = safe_xml(row.get('display_profile', row.get('profile', '')))
            code = safe_xml(row.get('waste_code', ''))
            test_html = _format_bench_sheet_test_tag(row.get('voc_testing_trigger', ''))
            fp_val = safe_xml(row.get('flashpoint', ''))
            cp1_val = safe_xml(row.get('cp1_lab_num', ''))
            is_vis_row = bool(row.get('is_visual_only') or row.get('is_asbestos') or row.get('is_d80l') or row.get('visual_only_total'))

            if is_vis_row:
                na_cell = Paragraph('<font color="#64748B">N/A</font>', cell_style_center)
                table_data.append([
                    Paragraph(safe_xml(s_num), cell_style_bold),
                    Paragraph(d_id, cell_style_bold),
                    Paragraph(prof, cell_style_center),
                    Paragraph(code, cell_style_bold),
                    Paragraph(test_html, cell_style_center),
                    Paragraph('<font color="#7C2D12"><b>Visual</b></font>', cell_style_center),
                    na_cell,
                    na_cell,
                    na_cell,
                    Paragraph('<font color="#64748B">0 / N/A</font>', cell_style_center),
                    na_cell,
                    na_cell,
                ])
                t_style.append(('BACKGROUND', (0, current_row), (-1, current_row), colors.HexColor('#FFFBEB')))
            else:
                table_data.append([
                    Paragraph(safe_xml(s_num), cell_style_center),
                    Paragraph(d_id, cell_style_bold),
                    Paragraph(prof, cell_style_center),
                    Paragraph(code, cell_style_center),
                    Paragraph(test_html, cell_style_center),
                    '',
                    '',
                    Paragraph(fp_val, cell_style_center) if fp_val else '',
                    '',
                    '',
                    '',
                    Paragraph(cp1_val, cell_style_center) if cp1_val else ''
                ])
            t_style.append(('TOPPADDING', (0, current_row), (-1, current_row), 3))
            t_style.append(('BOTTOMPADDING', (0, current_row), (-1, current_row), 3))
            current_row += 1

    append_section(cp1_drums, '1. NEW PROFILE & RECERTIFICATION (CP-1: GC REQUIRED | RECERT: VOCA)', colors.HexColor('#991B1B'))
    append_section(voc_fp_drums, '2. COMPLIANCE FINGERPRINT with VOC TEST (1-in-10 Rule - VOCA)', colors.HexColor('#1E3A8A'))
    append_section(remaining_drums, '3. STANDARD FINGERPRINT ONLY (No VOC Required)', colors.HexColor('#374151'))
    append_section(visual_only_rows, '4. VISUAL ONLY — NO SAMPLE REQUIRED (ASBESTOS / CNIA & D80L — 1-in-10 CODING REFERENCE)', colors.HexColor('#7C2D12'))

    main_table = Table(table_data, colWidths=col_widths, repeatRows=1)
    main_table.setStyle(TableStyle(t_style))
    story.append(main_table)

    def on_page(canvas, doc):
        canvas.saveState()
        canvas.setFont('Helvetica-Bold', 13)
        canvas.drawCentredString(landscape(letter)[0]/2, landscape(letter)[1]-0.35*inch, f'Lab Bench Sheet - {job_name}')
        canvas.setFont('Helvetica', 8.5)
        canvas.drawString(0.5*inch, landscape(letter)[1]-0.35*inch, f'Generated: {datetime.now().strftime("%Y-%m-%d %H:%M")}')
        canvas.drawRightString(landscape(letter)[0]-0.5*inch, landscape(letter)[1]-0.35*inch, f'Page {canvas._pageNumber}')
        canvas.restoreState()

    doc.build(story, onFirstPage=on_page, onLaterPages=on_page)

def create_annotated_pdf(original_pdf_stream, output_buffer, picklist_data):
    if not picklist_data: return

    # Ensure all drums in the load share the generation accumulation date (the date picklist/packet is generated)
    unified_acc_date = None
    for item in picklist_data:
        if item.get('accumulation_date'):
            unified_acc_date = item['accumulation_date']
            break
    if not unified_acc_date:
        unified_acc_date = datetime.now().strftime("%m/%d/%Y")

    if hasattr(original_pdf_stream, 'seek'):
        original_pdf_stream.seek(0)
    
    stream_bytes = original_pdf_stream.read() if hasattr(original_pdf_stream, 'read') else original_pdf_stream
    reader = PdfReader(io.BytesIO(stream_bytes))
    writer = PdfWriter()

    drums_by_page = defaultdict(list)
    for item in picklist_data:
        if item.get('page_index', -1) != -1:
            drums_by_page[item['page_index']].append(item)

    if not drums_by_page: return

    pdf_plumber_doc = None
    try:
        pdf_plumber_doc = pdfplumber.open(io.BytesIO(stream_bytes))
    except Exception:
        pdf_plumber_doc = None

    for page_num, page in enumerate(reader.pages):
        has_annotations = False
        if page_num in drums_by_page:
            packet = io.BytesIO()
            w = float(page.mediabox.width)
            h = float(page.mediabox.height)
            can = canvas.Canvas(packet, pagesize=(w, h))

            page_words = []
            if pdf_plumber_doc and page_num < len(pdf_plumber_doc.pages):
                try:
                    page_words = pdf_plumber_doc.pages[page_num].extract_words(x_tolerance=1, y_tolerance=3, keep_blank_chars=False)
                except Exception:
                    page_words = []

            for item in drums_by_page[page_num]:
                item['accumulation_date'] = unified_acc_date
                acc_date = unified_acc_date

                # Print the accumulation date onto all labels (both sampled and non-sampled)
                if acc_date:
                    date_x, date_y = None, None
                    whiteout_rect = None
                    for w_obj in page_words:
                        w_text = w_obj['text'].upper()
                        if 'ACCUMULATION' in w_text or 'ACCUM' in w_text or ('START' in w_text and 'DATE' in w_text):
                            line_words = [w2 for w2 in page_words if abs(w2['top'] - w_obj['top']) < 4]
                            date_label_word = None
                            for lw in line_words:
                                if 'DATE' in lw['text'].upper():
                                    date_label_word = lw
                                    break
                            ref_word = date_label_word if date_label_word else w_obj
                            date_x = ref_word['x1'] + 2.0
                            date_y = h - ref_word['bottom'] + 1.0
                            if w > h:
                                whiteout_rect = (ref_word['x1'] + 0.5, h - ref_word['bottom'] - 2.0, 140.0, (ref_word['bottom'] - ref_word['top']) + 4.0)
                            else:
                                whiteout_rect = (ref_word['x1'] + 0.5, h - ref_word['bottom'] - 2.0, 80.0, (ref_word['bottom'] - ref_word['top']) + 4.0)
                            break

                    if date_x is None or date_y is None:
                        if w > h:
                            date_x, date_y = 149.0, h - 80.0
                            whiteout_rect = (147.0, h - 82.0, 140.0, 11.0)
                        else:
                            date_x, date_y = 140.0, h - 90.0
                            whiteout_rect = (138.0, h - 92.0, 80.0, 11.0)

                    if whiteout_rect:
                        can.setFillColor(colors.white)
                        can.setStrokeColor(colors.white)
                        rx, ry, rw, rh = whiteout_rect
                        can.rect(rx, ry, rw, rh, fill=1, stroke=0)

                    can.setFillColor(colors.black)
                    can.setFont("Helvetica-Bold", 9)
                    can.drawString(date_x, date_y, acc_date)
                    has_annotations = True

                if item.get('is_sampled') == "Yes":
                    x, y, text = item.get('coord_x', 100), item.get('coord_y', 700), item.get('sample_num', '')
                    if w > h:
                        cx, cy = w - 45, 50
                    else:
                        # Position circle stamp safely above the drum ID text
                        cx, cy = x - 15, y + 38

                    is_double = len(text) > 2
                    radius, font_size = (32, 30) if is_double else (28, 32)

                    can.setFillColor(colors.white); can.setStrokeColor(colors.white)
                    can.circle(cx, cy, radius, stroke=1, fill=1)
                    can.setStrokeColor(colors.black); can.setLineWidth(4)
                    can.circle(cx, cy, radius, stroke=1, fill=0)
                    can.setFillColor(colors.black); can.setFont("Helvetica-Bold", font_size)
                    can.drawCentredString(cx, cy - (font_size / 3), text)
                    has_annotations = True

            if has_annotations:
                can.save()
                packet.seek(0)
                ann_reader = PdfReader(packet)
                if len(ann_reader.pages) > 0:
                    page.merge_page(ann_reader.pages[0])

            writer.add_page(page)

    if pdf_plumber_doc:
        try: pdf_plumber_doc.close()
        except Exception: pass

    writer.write(output_buffer)

def build_live_load_picklist_rows(conn, job_id):
    """Reconstruct picklist_data-compatible rows for a load directly from SQLite.

    Enables live on-demand rendering of Picklist_<Load>.pdf and LabBenchSheet_<Load>.pdf
    even when a saved packet ZIP is unavailable on disk.
    """
    clean_job = str(job_id or '').strip()
    if not clean_job:
        return []

    inv_rows = conn.execute(
        '''SELECT track_no, inb_prof, raw_profile, display_profile, manifest, manifest_line,
                  container_size, label_weight, label_meta_json, import_date, is_inter,
                  process_type
           FROM drum_inventory
           WHERE job_id = ?
           ORDER BY id ASC''',
        (clean_job,),
    ).fetchall()

    if not inv_rows:
        inv_rows = conn.execute(
            '''SELECT track_no, inb_prof, raw_profile, display_profile, manifest, manifest_line,
                      container_size, label_weight, label_meta_json, received_date AS import_date,
                      is_inter, process_type
               FROM drum_receipt_history
               WHERE job_id = ?
               ORDER BY rowid ASC''',
            (clean_job,),
        ).fetchall()

    lab_rows = conn.execute(
        '''SELECT q.id, q.drum_id, COALESCE(q.profile, q.profile_number) AS profile, q.manifest,
                  q.tests_required, q.sample_num, q.waste_code, q.flashpoint,
                  s.lab_no AS cp1_lab_num
           FROM drum_lab_queue q
           LEFT JOIN cp1_lab_stamps s ON s.id = q.cp1_stamp_id
           WHERE q.job_id = ?
           ORDER BY q.id ASC''',
        (clean_job,),
    ).fetchall()

    lab_by_drum = {}
    for lr in lab_rows:
        dk = str(lr['drum_id'] or '').strip().upper()
        if dk and dk not in lab_by_drum:
            lab_by_drum[dk] = dict(lr)

    # Collect profile numbers for batch lookup
    prof_nums = set()
    for ir in inv_rows:
        p = str(ir['inb_prof'] or '').strip().upper()
        if p:
            prof_nums.add(p)
    for lr in lab_rows:
        p = str(lr['profile'] or '').strip().upper()
        if p:
            prof_nums.add(p)

    prof_map = {}
    if prof_nums:
        ph = ','.join('?' for _ in prof_nums)
        for pr in conn.execute(
            f'''SELECT TRIM(UPPER(profile_number)) AS pnum, generator, win_code, status, waste_description
                FROM profiles
                WHERE TRIM(UPPER(profile_number)) IN ({ph})
                ORDER BY COALESCE(is_user_modified, 0) ASC, rowid ASC''',
            tuple(prof_nums),
        ).fetchall():
            if pr['pnum']:
                prof_map[pr['pnum']] = dict(pr)

    seen_drums = set()
    rows = []

    def _build_row(track_no, prof, raw_prof, disp_prof, manifest, mline, csize, lwt, lmeta_json, rec_date, is_inter):
        dk = str(track_no or '').strip().upper()
        if not dk:
            return None
        seen_drums.add(dk)
        lmeta = {}
        if lmeta_json:
            try:
                parsed = json.loads(lmeta_json) if isinstance(lmeta_json, str) else lmeta_json
                if isinstance(parsed, dict):
                    lmeta = parsed
            except Exception:
                lmeta = {}

        p_up = str(prof or '').strip().upper()
        pr = prof_map.get(p_up)
        lab = lab_by_drum.get(dk)

        prof_status = 'VALID'
        if not pr or str(pr.get('status') or '').strip().upper() == 'NOT FOUND':
            prof_status = 'NOT FOUND'
        else:
            st_up = str(pr.get('status') or '').strip().upper()
            if st_up in ('EXPIRED', 'EXP', 'RECERTIFICATION'):
                prof_status = 'EXPIRED'
            elif st_up in ('S', 'PENDING', 'PENDING LAS'):
                prof_status = 'PENDING_LAS'

        wc = (
            (lab.get('waste_code') if lab and lab.get('waste_code') not in (None, '', 'N/A') else '')
            or (pr.get('win_code') if pr and pr.get('win_code') else '')
            or str(lmeta.get('waste_code') or '').strip()
            or 'N/A'
        ).strip().upper()

        raw_gen = str((pr or {}).get('generator') or '').strip()
        if raw_gen.lower() in ('none', 'null', 'nan'):
            raw_gen = ''
        gen_val = raw_gen or str(lmeta.get('generator') or '').strip()

        is_asb = (
            (wc == 'CNIA')
            or ('CNIA' in p_up)
            or ('ASBESTOS' in str((pr or {}).get('waste_description') or '').upper())
        )
        is_d80 = (not is_asb) and ((wc == 'D80L') or ('D80L' in p_up))
        is_vis = is_asb or is_d80
        if is_asb and wc in ('', 'N/A'):
            wc = 'CNIA'
        elif is_d80 and wc in ('', 'N/A'):
            wc = 'D80L'

        is_sampled = 'Yes' if lab else 'No'
        s_num = str(lab.get('sample_num') or '').strip() if lab else ('ASBESTOS' if is_asb else ('VISUAL ONLY' if is_d80 else ''))
        trig = (
            str(lab.get('tests_required') or 'FingerPrint').strip()
            if lab
            else ('ASBESTOS - DO NOT SAMPLE' if is_asb else ('D80L - VISUAL ONLY (NO SAMPLE)' if is_d80 else ''))
        )

        try:
            lwt_f = round(float(lwt or 0.0), 2)
        except (ValueError, TypeError):
            lwt_f = 0.0

        acc_str = ''
        if rec_date:
            dt_obj = _parse_date_safe(rec_date)
            acc_str = dt_obj.strftime('%m/%d/%Y') if dt_obj else str(rec_date)

        return {
            'drum_id': track_no,
            'profile': p_up or 'N/A',
            'raw_profile': str(raw_prof or p_up or 'N/A').strip(),
            'display_profile': str(disp_prof or p_up or 'N/A').strip(),
            'manifest': str(manifest or 'N/A').strip(),
            'manifest_line': str(mline or '1').strip(),
            'waste_code': wc,
            'generator': gen_val,
            'container_size': str(csize or '').strip(),
            'label_weight': lwt_f if lwt_f > 0 else 0.0,
            'label_meta': lmeta,
            'accumulation_date': acc_str,
            'is_inter': bool(is_inter),
            'is_asbestos': is_asb,
            'is_d80l': is_d80,
            'is_visual_only': is_vis,
            'prof_status': prof_status,
            'is_sampled': is_sampled,
            'sample_num': s_num,
            'voc_testing_trigger': trig,
            'flashpoint': str((lab or {}).get('flashpoint') or '').strip(),
            'cp1_lab_num': str((lab or {}).get('cp1_lab_num') or '').strip(),
        }

    for ir in inv_rows:
        row_dict = _build_row(
            ir['track_no'], ir['inb_prof'], ir['raw_profile'], ir['display_profile'],
            ir['manifest'], ir['manifest_line'], ir['container_size'], ir['label_weight'],
            ir['label_meta_json'], ir['import_date'], ir['is_inter'],
        )
        if row_dict:
            rows.append(row_dict)

    # Also include any sampled drum in drum_lab_queue missing from drum_inventory
    for lr in lab_rows:
        dk = str(lr['drum_id'] or '').strip().upper()
        if dk and dk not in seen_drums:
            row_dict = _build_row(
                lr['drum_id'], lr['profile'], lr['profile'], lr['profile'],
                lr['manifest'], '1', '', 0.0, '', '', 0,
            )
            if row_dict:
                rows.append(row_dict)

    return rows


def create_pdf_report(output_buffer, title_text, picklist_data, total_samples):
    """Generate the 68BL Flush Ledger Trailer Sampling Picklist PDF.

    Strictly reflects pre-testing arrival & sampling data only (never storage areas or
    post-testing flammable determinations).
    """
    from reportlab.graphics.shapes import Drawing, Rect

    doc = SimpleDocTemplate(
        output_buffer,
        pagesize=letter,
        topMargin=0.90*inch,
        bottomMargin=0.52*inch,
        leftMargin=0.45*inch,
        rightMargin=0.45*inch,
    )
    story, styles = [], getSampleStyleSheet()
    picklist_data = picklist_data or []
    total_items_in_load = len(picklist_data)

    # Accumulation date for banner
    acc_date = ''
    for item in picklist_data:
        if item.get('accumulation_date'):
            acc_date = str(item['accumulation_date']).strip()
            break
    if not acc_date:
        acc_date = datetime.now().strftime('%m/%d/%Y')
    gen_ts = datetime.now().strftime('%Y-%m-%d %H:%M')

    # Filter to sampled rows only for the main pull table
    pdf_rows = [row for row in picklist_data if row.get('is_sampled') == "Yes"]

    def _sample_sort_key(x):
        raw_s = str(x.get('sample_num', '') or '').strip()
        m = re.match(r'^#?(\d+)$', raw_s)
        return (int(m.group(1)) if m else 999999, str(x.get('drum_id', '') or ''))

    pdf_rows.sort(key=_sample_sort_key)

    # Pre-testing arrival counts only (no storage area or flammable determinations)
    visual_only_drums = [
        d for d in picklist_data
        if d.get('is_visual_only')
        or d.get('is_asbestos')
        or d.get('is_d80l')
        or str(d.get('waste_code', '') or '').strip().upper() in ('CNIA', 'D80L')
        or 'ASBESTOS' in str(d.get('sample_num', '') or '').upper()
        or 'VISUAL ONLY' in str(d.get('sample_num', '') or '').upper()
    ]
    cp1_new_count = sum(
        1 for r in pdf_rows
        if str(r.get('prof_status', '') or '').upper() == 'NOT FOUND'
        or any(k in str(r.get('voc_testing_trigger', '') or '').upper() for k in ('NEW', 'CP1', 'CP-1', 'RECERT'))
    )

    # Typography styles
    kpi_lbl_style = ParagraphStyle(
        'PickKpiLbl', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=6.8, leading=8.5, textColor=colors.HexColor('#64748B'),
    )
    kpi_val_style = ParagraphStyle(
        'PickKpiVal', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=12.5, leading=14.5, textColor=colors.HexColor('#0F172A'),
    )
    th_style = ParagraphStyle(
        'PickTh', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=7.6, leading=9.5, alignment=1, textColor=colors.white,
    )
    th_left_style = ParagraphStyle(
        'PickThL', parent=th_style, alignment=0,
    )
    cell_center = ParagraphStyle(
        'PickCellC', parent=styles['Normal'], fontName='Helvetica',
        fontSize=8.0, leading=9.8, alignment=1, textColor=colors.HexColor('#0F172A'),
    )
    cell_bold_center = ParagraphStyle(
        'PickCellBC', parent=cell_center, fontName='Helvetica-Bold',
    )
    cell_left = ParagraphStyle(
        'PickCellL', parent=styles['Normal'], fontName='Helvetica',
        fontSize=8.0, leading=9.8, alignment=0, textColor=colors.HexColor('#0F172A'),
    )
    sec_title_style = ParagraphStyle(
        'PickSecTitle', parent=styles['Normal'], fontName='Helvetica-Bold',
        fontSize=8.5, leading=11, textColor=colors.HexColor('#0F172A'),
    )

    # 4-Cell Pre-Testing KPI Strip (7.60 in total = 1.90 in x 4)
    samples_display = len(pdf_rows) if pdf_rows else (total_samples or 0)
    kpi_data = [[
        [Paragraph('TOTAL DRUMS ON TRAILER', kpi_lbl_style), Paragraph(f'{total_items_in_load}', kpi_val_style)],
        [Paragraph('SAMPLES TO PULL', kpi_lbl_style), Paragraph(f'<font color="#1D4ED8">{samples_display}</font>', kpi_val_style)],
        [Paragraph('VISUAL-ONLY (NO JAR)', kpi_lbl_style), Paragraph(
            f'<font color="{"#92400E" if len(visual_only_drums) else "#334155"}">{len(visual_only_drums)}</font>', kpi_val_style
        )],
        [Paragraph('NEW / RECERT (CP-1)', kpi_lbl_style), Paragraph(
            f'<font color="{"#991B1B" if cp1_new_count else "#334155"}">{cp1_new_count}</font>', kpi_val_style
        )],
    ]]
    kpi_table = Table(kpi_data, colWidths=[1.90*inch]*4)
    kpi_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#F8FAFC')),
        ('BOX', (0, 0), (-1, -1), 0.75, colors.HexColor('#CBD5E1')),
        ('INNERGRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#CBD5E1')),
        ('TOPPADDING', (0, 0), (-1, -1), 5),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
        ('LEFTPADDING', (0, 0), (-1, -1), 8),
        ('RIGHTPADDING', (0, 0), (-1, -1), 6),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
    ]))
    story.append(kpi_table)
    story.append(Spacer(1, 0.14*inch))

    def _make_checkbox():
        d = Drawing(12, 12)
        d.add(Rect(1, 1, 10, 10, strokeColor=colors.HexColor('#334155'), strokeWidth=1.0, fillColor=colors.white))
        return d

    # Main Pull Table (7.60 in total)
    if not pdf_rows:
        story.append(Paragraph('No physical samples required for this load.', styles['Normal']))
    else:
        col_widths = [0.30*inch, 0.50*inch, 0.96*inch, 0.96*inch, 2.38*inch, 1.05*inch, 0.85*inch, 0.60*inch]
        data = [[
            Paragraph('#', th_style),
            Paragraph('Jar #', th_style),
            Paragraph('Drum ID', th_style),
            Paragraph('Manifest', th_style),
            Paragraph('Profile &amp; Generator', th_left_style),
            Paragraph('Size / Label Wt', th_style),
            Paragraph('WIN Code', th_style),
            Paragraph('Pulled', th_style),
        ]]
        t_style = [
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1B202A')),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
            ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
            ('ALIGN', (4, 0), (4, -1), 'LEFT'),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('BOX', (0, 0), (-1, -1), 0.75, colors.HexColor('#334155')),
            ('INNERGRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#CBD5E1')),
            ('LINEBELOW', (0, 0), (-1, 0), 1.2, colors.HexColor('#334155')),
            ('TOPPADDING', (0, 0), (-1, 0), 5),
            ('BOTTOMPADDING', (0, 0), (-1, 0), 5),
            ('TOPPADDING', (0, 1), (-1, -1), 4),
            ('BOTTOMPADDING', (0, 1), (-1, -1), 4),
            ('LEFTPADDING', (0, 0), (-1, -1), 4),
            ('RIGHTPADDING', (0, 0), (-1, -1), 4),
        ]

        for i, row in enumerate(pdf_rows, 1):
            dp = safe_xml(row.get('display_profile') or row.get('profile') or 'N/A')
            waste_code = safe_xml(row.get('waste_code') or 'N/A')
            sample_val = safe_xml(row.get('sample_num') or '-')
            drum_id = safe_xml(row.get('drum_id') or '')
            manifest_val = safe_xml(row.get('manifest') or '')

            trig_up = str(row.get('voc_testing_trigger', '') or '').upper()
            is_new_row = (str(row.get('prof_status', '') or '').upper() == 'NOT FOUND') or ('NEW' in trig_up)

            lbl_meta = row.get('label_meta') if isinstance(row.get('label_meta'), dict) else {}
            gen_raw = str(row.get('generator') or lbl_meta.get('generator') or '').strip()
            if gen_raw.lower() in ('none', 'null', 'nan'):
                gen_raw = ''
            gen_trunc = (gen_raw[:38] + '...') if len(gen_raw) > 41 else gen_raw

            prof_html = f'<b>{dp}</b>'
            if is_new_row:
                prof_html += ' <font color="#1D4ED8"><b>[NEW]</b></font>'
            if gen_trunc:
                prof_html += f'<br/><font size="6.8" color="#475569">{safe_xml(gen_trunc)}</font>'

            csize = str(row.get('container_size') or '').strip()
            try:
                lwt = float(row.get('label_weight') or 0.0)
            except (ValueError, TypeError):
                lwt = 0.0
            wt_str = f'{int(round(lwt)):,} LBS' if lwt > 0 else ''
            if csize and wt_str:
                size_wt_html = f'<b>{safe_xml(csize)}</b><br/><font size="6.8" color="#475569">{safe_xml(wt_str)}</font>'
            elif csize:
                size_wt_html = f'<b>{safe_xml(csize)}</b>'
            elif wt_str:
                size_wt_html = f'<font color="#475569">{safe_xml(wt_str)}</font>'
            else:
                size_wt_html = '<font color="#94A3B8">&mdash;</font>'

            win_html = f'<b>{waste_code}</b>'
            if is_new_row or 'CP1' in trig_up or 'CP-1' in trig_up:
                win_html += '<br/><font size="6.4" color="#991B1B"><b>CP-1</b></font>'
            elif 'RECERT' in trig_up or 'EXPIRED' in trig_up:
                win_html += '<br/><font size="6.4" color="#92400E"><b>RECERT</b></font>'
            elif 'VOC' in trig_up:
                win_html += '<br/><font size="6.4" color="#1D4ED8"><b>VOCA</b></font>'

            data.append([
                Paragraph(str(i), cell_center),
                Paragraph(f'<font color="#B91C1C"><b>{sample_val}</b></font>', cell_bold_center),
                Paragraph(drum_id, cell_bold_center),
                Paragraph(manifest_val, cell_center),
                Paragraph(prof_html, cell_left),
                Paragraph(size_wt_html, cell_center),
                Paragraph(win_html, cell_center),
                _make_checkbox(),
            ])

            if is_new_row:
                t_style.append(('BACKGROUND', (0, i), (-1, i), colors.HexColor('#EFF6FF')))
            elif i % 2 == 0:
                t_style.append(('BACKGROUND', (0, i), (-1, i), colors.HexColor('#F8FAFC')))

        t = Table(data, colWidths=col_widths, repeatRows=1)
        t.setStyle(TableStyle(t_style))
        story.append(t)

    # Visual-Only Reference Band (Asbestos / CNIA & D80L — no jar pulled)
    if visual_only_drums:
        story.append(Spacer(1, 0.16*inch))
        vis_ref_rows = build_visual_only_bench_rows(picklist_data)
        vis_title_bar = Table(
            [[Paragraph(
                f'VISUAL-ONLY REFERENCE &mdash; NO SAMPLE JAR REQUIRED ({len(visual_only_drums)} Drum{"s" if len(visual_only_drums) != 1 else ""})',
                ParagraphStyle('VisBar', parent=sec_title_style, fontSize=7.8, textColor=colors.HexColor('#92400E')),
            )]],
            colWidths=[7.60*inch],
        )
        vis_title_bar.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#FFFBEB')),
            ('BOX', (0, 0), (-1, -1), 0.75, colors.HexColor('#F59E0B')),
            ('LEFTPADDING', (0, 0), (-1, -1), 6),
            ('TOPPADDING', (0, 0), (-1, -1), 3.5),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 3.5),
        ]))
        story.append(vis_title_bar)

        vis_rows_src = vis_ref_rows if vis_ref_rows else visual_only_drums
        vis_tbl_data = [[
            Paragraph('Ref / Drum ID', ParagraphStyle('VTh', parent=th_left_style, textColor=colors.HexColor('#334155'))),
            Paragraph('Manifest', ParagraphStyle('VThC', parent=th_style, textColor=colors.HexColor('#334155'))),
            Paragraph('Profile &amp; Generator', ParagraphStyle('VThL', parent=th_left_style, textColor=colors.HexColor('#334155'))),
            Paragraph('Visual-Only Rule', ParagraphStyle('VThR', parent=th_left_style, textColor=colors.HexColor('#334155'))),
        ]]
        for vr in vis_rows_src:
            v_dp = safe_xml(vr.get('display_profile') or vr.get('profile') or 'N/A')
            v_meta = vr.get('label_meta') if isinstance(vr.get('label_meta'), dict) else {}
            v_gen = str(vr.get('generator') or v_meta.get('generator') or '').strip()
            v_prof_html = f'<b>{v_dp}</b>' + (f' &mdash; <font color="#475569">{safe_xml(v_gen[:34])}</font>' if v_gen else '')
            v_rule = safe_xml(vr.get('voc_testing_trigger') or vr.get('reason_not_sampled') or 'Visual Only (No Sample)')
            vis_tbl_data.append([
                Paragraph(f'<b>{safe_xml(vr.get("drum_id") or "")}</b>', cell_left),
                Paragraph(safe_xml(vr.get('manifest') or ''), cell_center),
                Paragraph(v_prof_html, cell_left),
                Paragraph(f'<font color="#7C2D12">{v_rule}</font>', cell_left),
            ])
        vis_table = Table(vis_tbl_data, colWidths=[1.35*inch, 1.05*inch, 2.75*inch, 2.45*inch], repeatRows=1)
        vis_table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#FEF3C7')),
            ('BACKGROUND', (0, 1), (-1, -1), colors.white),
            ('BOX', (0, 0), (-1, -1), 0.6, colors.HexColor('#F59E0B')),
            ('INNERGRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#FDE68A')),
            ('TOPPADDING', (0, 0), (-1, -1), 3),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 3),
            ('LEFTPADDING', (0, 0), (-1, -1), 5),
            ('RIGHTPADDING', (0, 0), (-1, -1), 5),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ]))
        story.append(vis_table)

    # Trailer Discrepancies Write-In Table (7.60 in total)
    story.append(Spacer(1, 0.18*inch))
    story.append(Paragraph('TRAILER DISCREPANCIES (MISSING / EXTRA / DAMAGED DRUMS)', sec_title_style))
    story.append(Spacer(1, 0.05*inch))
    disc_data = [[
        Paragraph('Drum ID', ParagraphStyle('DTh1', parent=th_left_style, textColor=colors.HexColor('#0F172A'))),
        Paragraph('Issue (Missing / Extra / Damaged)', ParagraphStyle('DTh2', parent=th_style, textColor=colors.HexColor('#0F172A'))),
        Paragraph('Profile / Operator Notes', ParagraphStyle('DTh3', parent=th_left_style, textColor=colors.HexColor('#0F172A'))),
    ]]
    for _ in range(4):
        disc_data.append(['', '', ''])

    disc_table = Table(disc_data, colWidths=[1.75*inch, 2.00*inch, 3.85*inch], rowHeights=[20, 22, 22, 22, 22])
    disc_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#F1F5F9')),
        ('BOX', (0, 0), (-1, -1), 0.75, colors.HexColor('#CBD5E1')),
        ('INNERGRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#CBD5E1')),
        ('LINEBELOW', (0, 0), (-1, 0), 1.0, colors.HexColor('#64748B')),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('LEFTPADDING', (0, 0), (-1, -1), 6),
        ('RIGHTPADDING', (0, 0), (-1, -1), 6),
    ]))
    story.append(disc_table)

    def on_page(canvas_obj, doc_obj):
        canvas_obj.saveState()
        pw, ph = letter
        # Dark slate top banner with crimson accent edge
        bx, by, bw, bh = 0.45*inch, ph - 0.74*inch, pw - 0.90*inch, 0.48*inch
        canvas_obj.setFillColor(colors.HexColor('#1B202A'))
        canvas_obj.rect(bx, by, bw, bh, fill=1, stroke=0)
        canvas_obj.setFillColor(colors.HexColor('#DC2626'))
        canvas_obj.rect(bx, by, 0.06*inch, bh, fill=1, stroke=0)

        canvas_obj.setFillColor(colors.white)
        canvas_obj.setFont('Helvetica-Bold', 10)
        canvas_obj.drawString(bx + 0.14*inch, by + 0.27*inch, 'CLEAN HARBORS 68BL  |  TRAILER SAMPLING PICKLIST')
        canvas_obj.setFillColor(colors.HexColor('#CBD5E1'))
        canvas_obj.setFont('Helvetica', 8)
        canvas_obj.drawString(bx + 0.14*inch, by + 0.10*inch, str(title_text or ''))

        canvas_obj.setFillColor(colors.white)
        canvas_obj.setFont('Helvetica-Bold', 8)
        canvas_obj.drawRightString(bx + bw - 0.12*inch, by + 0.27*inch, f'Acc Date: {acc_date}')
        canvas_obj.setFillColor(colors.HexColor('#CBD5E1'))
        canvas_obj.setFont('Helvetica', 7.2)
        canvas_obj.drawRightString(bx + bw - 0.12*inch, by + 0.10*inch, f'Generated: {gen_ts}')

        # Footer divider + page number
        canvas_obj.setStrokeColor(colors.HexColor('#CBD5E1'))
        canvas_obj.setLineWidth(0.5)
        canvas_obj.line(0.45*inch, 0.38*inch, pw - 0.45*inch, 0.38*inch)
        canvas_obj.setFillColor(colors.HexColor('#475569'))
        canvas_obj.setFont('Helvetica', 7.5)
        canvas_obj.drawString(0.45*inch, 0.24*inch, '68BL Buttonwillow STU — Pre-Testing Arrival & Sampling Picklist')
        canvas_obj.drawRightString(pw - 0.45*inch, 0.24*inch, f'Page {canvas_obj._pageNumber}')
        canvas_obj.restoreState()

    doc.build(story, onFirstPage=on_page, onLaterPages=on_page)


# ==============================================================================
# STU PUT PILE MAP (UNIT 34 NORTH SIDE, MAP #1, LEVEL 15), TCLP LAB & PDF ENGINE
# ==============================================================================

STU_OPERATORS = [
    ('SA', 'Sam / STU Operator'),
    ('CN', 'Carlos Nino'),
    ('DS', 'David Salcido'),
    ('ET', 'Eduardo Tadeo'),
    ('FM', 'Felipe Mendez'),
    ('TL', 'Tony Lugo'),
    ('JT', 'Jorge Tovar'),
]


def _build_unit_34_pad_slots():
    """
    Build the exact 30 circular pile slots from STU FORM UNIT 34 - NORTH SIDE - MAP #1 (LEVEL 15):
      - Section G (cols 1..3): Rows 1..3 -> 4-G-15 (9 slots)
      - Section F (cols 4..6): Rows 1..3 -> 4-F-15, plus cols 5..6 Row 4 -> 5-F-15 (11 slots)
      - Section E (cols 7..9): Rows 1..3 -> 4-E-15, plus col 7 Row 4 -> 5-E-15 (10 slots)
    """
    slots = []
    sections = [('G', 1), ('F', 4), ('E', 7)]
    for row in (1, 2, 3):
        for sec, start_col in sections:
            for s_col in (1, 2, 3):
                abs_col = start_col + (s_col - 1)
                slots.append({
                    'slot_code': f'{sec}-{s_col}-{row}',
                    'section': sec,
                    'section_col': s_col,
                    'col': abs_col,
                    'row': row,
                    'level_row': 4,
                    'grid_location': f'4-{sec}-15',
                    'label': f'{sec}{s_col}-R{row}',
                })
    # Row 4 (Row 5 on form): F col 2 (abs 5), F col 3 (abs 6), E col 1 (abs 7)
    for sec, s_col, abs_col in [('F', 2, 5), ('F', 3, 6), ('E', 1, 7)]:
        slots.append({
            'slot_code': f'{sec}-{s_col}-4',
            'section': sec,
            'section_col': s_col,
            'col': abs_col,
            'row': 4,
            'level_row': 5,
            'grid_location': f'5-{sec}-15',
            'label': f'{sec}{s_col}-R4',
        })
    return slots


UNIT_34_PAD_SLOTS = _build_unit_34_pad_slots()
UNIT_34_SLOT_MAP = {s['slot_code']: s for s in UNIT_34_PAD_SLOTS}


# 40 CFR § 268.48 Universal Treatment Standards (UTS) — Nonwastewater Standards
DEFAULT_TCLP_LIMITS = [
    {'symbol': 'As', 'name': 'Arsenic (As)', 'cas': '7440-38-2', 'limit': 5.0, 'limit_display': '5.0 mg/L TCLP', 'units': 'mg/L TCLP'},
    {'symbol': 'Ba', 'name': 'Barium (Ba)', 'cas': '7440-39-3', 'limit': 21.0, 'limit_display': '21 mg/L TCLP', 'units': 'mg/L TCLP'},
    {'symbol': 'Cd', 'name': 'Cadmium (Cd)', 'cas': '7440-43-9', 'limit': 0.11, 'limit_display': '0.11 mg/L TCLP', 'units': 'mg/L TCLP'},
    {'symbol': 'Cr', 'name': 'Chromium (Cr)', 'cas': '7440-47-3', 'limit': 0.60, 'limit_display': '0.60 mg/L TCLP', 'units': 'mg/L TCLP'},
    {'symbol': 'Pb', 'name': 'Lead (Pb)', 'cas': '7439-92-1', 'limit': 0.75, 'limit_display': '0.75 mg/L TCLP', 'units': 'mg/L TCLP'},
    {'symbol': 'Hg', 'name': 'Mercury (Hg)', 'cas': '7439-97-6', 'limit': 0.025, 'limit_display': '0.025 mg/L TCLP', 'units': 'mg/L TCLP'},
    {'symbol': 'Ni', 'name': 'Nickel (Ni)', 'cas': '7440-02-0', 'limit': 11.0, 'limit_display': '11 mg/L TCLP', 'units': 'mg/L TCLP'},
    {'symbol': 'Se', 'name': 'Selenium (Se)', 'cas': '7782-49-2', 'limit': 5.7, 'limit_display': '5.7 mg/L TCLP', 'units': 'mg/L TCLP'},
    {'symbol': 'Ag', 'name': 'Silver (Ag)', 'cas': '7440-22-4', 'limit': 0.14, 'limit_display': '0.14 mg/L TCLP', 'units': 'mg/L TCLP'},
    {'symbol': 'Tl', 'name': 'Thallium (Tl)', 'cas': '7440-28-0', 'limit': 0.20, 'limit_display': '0.20 mg/L TCLP', 'units': 'mg/L TCLP'},
    {'symbol': 'Sb', 'name': 'Antimony (Sb)', 'cas': '7440-36-0', 'limit': 1.15, 'limit_display': '1.15 mg/L TCLP', 'units': 'mg/L TCLP'},
    {'symbol': 'Be', 'name': 'Beryllium (Be)', 'cas': '7440-41-7', 'limit': 1.22, 'limit_display': '1.22 mg/L TCLP', 'units': 'mg/L TCLP'},
    {'symbol': 'V', 'name': 'Vanadium (V)', 'cas': '7440-62-2', 'limit': 1.6, 'limit_display': '1.6 mg/L TCLP', 'units': 'mg/L TCLP'},
    {'symbol': 'Zn', 'name': 'Zinc (Zn)', 'cas': '7440-66-6', 'limit': 4.3, 'limit_display': '4.3 mg/L TCLP', 'units': 'mg/L TCLP'},
    {'symbol': 'CN', 'name': 'Cyanides (Amenable)', 'cas': '57-12-5', 'limit': 30.0, 'limit_display': '30 mg/kg', 'units': 'mg/kg'},
    {'symbol': 'CN_TOT', 'name': 'Cyanides (Total)', 'cas': '57-12-5', 'limit': 590.0, 'limit_display': '590 mg/kg', 'units': 'mg/kg'},
    {'symbol': 'Co', 'name': 'Cobalt (Co)', 'cas': '7440-48-4', 'limit': None, 'limit_display': 'Monitor', 'units': 'mg/L TCLP'},
    {'symbol': 'Cu', 'name': 'Copper (Cu)', 'cas': '7440-50-8', 'limit': None, 'limit_display': 'Monitor', 'units': 'mg/L TCLP'},
    {'symbol': 'Mo', 'name': 'Molybdenum (Mo)', 'cas': '7439-98-7', 'limit': None, 'limit_display': 'Monitor', 'units': 'mg/L TCLP'},
]
_TCLP_LIMIT_BY_SYMBOL = {item['symbol'].upper(): item for item in DEFAULT_TCLP_LIMITS}


def _parse_numeric_result(raw_val):
    """Extract float from lab strings like '0.153', '1.43', '0.0200 J', or return None for 'ND'/'<0.1'."""
    if raw_val is None:
        return None
    s = str(raw_val).strip().upper()
    if not s or s in ('ND', 'N/A', 'NA', '-', '--', 'NR'):
        return None
    if s.startswith('<'):
        return None
    m = re.search(r'[-+]?\d*\.?\d+', s)
    if not m:
        return None
    try:
        return float(m.group(0))
    except (TypeError, ValueError):
        return None


def evaluate_tclp_analytes(analytes_list, tclp_ph=None):
    """
    Evaluate TCLP analytes & pH against treatment/regulatory thresholds.
    Returns (overall_result, failed_constituents, normalized_analytes).
    """
    failed = []
    normalized = []
    any_data = False

    if tclp_ph is not None and str(tclp_ph).strip() != '':
        try:
            ph_val = float(tclp_ph)
            any_data = True
            if ph_val < 2.0 or ph_val > 12.5:
                failed.append(f"pH ({ph_val})")
        except (TypeError, ValueError):
            pass

    for item in (analytes_list or []):
        sym = str(item.get('symbol') or item.get('analyte') or '').strip()
        if not sym:
            continue
        raw_res = str(item.get('result') or '').strip()
        explicit_pf = str(item.get('pass_fail') or '').strip().upper()
        ref = _TCLP_LIMIT_BY_SYMBOL.get(sym.upper(), {})

        limit_val = item.get('limit')
        if limit_val in ('', None):
            limit_val = ref.get('limit')
        else:
            try:
                limit_val = float(limit_val)
            except (TypeError, ValueError):
                limit_val = ref.get('limit')

        if raw_res or explicit_pf in ('PASS', 'FAIL'):
            any_data = True

        num_val = _parse_numeric_result(raw_res)
        computed_pf = explicit_pf if explicit_pf in ('PASS', 'FAIL') else 'PASS'
        if explicit_pf not in ('PASS', 'FAIL') and num_val is not None and limit_val is not None:
            if num_val > limit_val:
                computed_pf = 'FAIL'

        if computed_pf == 'FAIL' and sym not in failed:
            failed.append(sym)

        if raw_res or explicit_pf in ('PASS', 'FAIL'):
            normalized.append({
                'symbol': sym,
                'name': item.get('name') or ref.get('name') or sym,
                'cas': item.get('cas') or ref.get('cas') or '',
                'result': raw_res or 'ND',
                'limit': limit_val,
                'units': item.get('units') or ref.get('units') or 'mg/L TCLP',
                'qual': str(item.get('qual') or '').strip(),
                'pass_fail': computed_pf,
            })

    if failed:
        overall = 'FAIL'
    elif any_data:
        overall = 'PASS'
    else:
        overall = 'PENDING'

    return overall, failed, normalized


def parse_put_pile_lab_pdf(file_stream):
    """
    Parse digital WCL or Pace Analytical TCLP PDF reports using pdfplumber.
    Gracefully flags scanned PDFs with no embedded text layer so operators can attach & enter results manually.
    """
    if hasattr(file_stream, 'seek'):
        file_stream.seek(0)

    extracted_samples = []
    full_text_parts = []
    total_pages = 0

    try:
        with pdfplumber.open(file_stream) as pdf:
            total_pages = len(pdf.pages)
            for p_idx, page in enumerate(pdf.pages):
                txt = (page.extract_text() or '').strip()
                if txt:
                    full_text_parts.append((p_idx + 1, txt))
    except Exception as ex:
        return {
            'is_scanned': False,
            'error': f'Could not read PDF: {ex}',
            'total_pages': 0,
            'extracted_samples': [],
        }

    if not full_text_parts:
        return {
            'is_scanned': True,
            'total_pages': total_pages,
            'sdg_number': '',
            'lab_name': 'WCL',
            'extracted_samples': [],
            'message': 'Scanned PDF detected (no embedded text layer). PDF will be attached cleanly; enter TCLP results manually or sign off.',
        }

    joined = "\n".join(t for _, t in full_text_parts)
    lab_name = 'Pace Analytical' if 'PACE' in joined.upper() else 'WCL'
    sdg_match = re.search(r'(?:SDG|Work\s*Order)\s*:?\s*([A-Z0-9-]+)', joined, re.IGNORECASE)
    sdg_number = sdg_match.group(1).strip() if sdg_match else ''

    metal_patterns = [
        ('Arsenic', 'As'), ('Barium', 'Ba'), ('Cadmium', 'Cd'), ('Chromium', 'Cr'),
        ('Lead', 'Pb'), ('Mercury', 'Hg'), ('Nickel', 'Ni'), ('Selenium', 'Se'),
        ('Silver', 'Ag'), ('Thallium', 'Tl'), ('Antimony', 'Sb'), ('Beryllium', 'Be'),
        ('Cobalt', 'Co'), ('Copper', 'Cu'), ('Molybdenum', 'Mo'), ('Vanadium', 'V'), ('Zinc', 'Zn'),
    ]

    for page_num, txt in full_text_parts:
        client_m = re.search(r'(?:Client\s*(?:Sample\s*)?(?:ID|Name))\s*:?\s*([0-9]{4,8}-[0-9]{2,4}(?:\s+\d+(?:-\d+)?)?)', txt, re.IGNORECASE)
        if not client_m:
            continue
        client_id = ' '.join(client_m.group(1).split())
        lab_id_m = re.search(r'(?:Lab\s*ID|Pace\s*Sample\s*ID)\s*:?\s*([A-Z0-9-]+)', txt, re.IGNORECASE)
        lab_sample_id = lab_id_m.group(1).strip() if lab_id_m else ''

        ph_val = None
        ph_m = re.search(r'\bpH\b[^\d\n]*(\d{1,2}\.\d{1,2})', txt, re.IGNORECASE)
        if ph_m:
            try:
                ph_val = float(ph_m.group(1))
            except ValueError:
                ph_val = None

        analytes = []
        for full_name, sym in metal_patterns:
            m_row = re.search(
                rf'{full_name}(?:\s*\({sym}\))?\s+[\d-]+\s+(?:\d+\s+)?(?:[A-Z]+\s+)?(ND|<\s*\d*\.?\d+|\d*\.?\d+)',
                txt,
                re.IGNORECASE,
            )
            if m_row:
                analytes.append({'symbol': sym, 'name': f'{full_name} ({sym})', 'result': m_row.group(1).strip()})

        overall, failed, norm = evaluate_tclp_analytes(analytes, ph_val)
        extracted_samples.append({
            'page': page_num,
            'client_sample_id': client_id,
            'lab_sample_id': lab_sample_id,
            'tclp_ph': ph_val,
            'analytes': norm,
            'overall_result': overall,
            'failed_constituents': ', '.join(failed),
        })

    return {
        'is_scanned': False,
        'total_pages': total_pages,
        'sdg_number': sdg_number,
        'lab_name': lab_name,
        'extracted_samples': extracted_samples,
        'message': f'Parsed {len(extracted_samples)} sample page(s) from {lab_name} PDF.' if extracted_samples else 'PDF text read; no sample result pages matched automatically.',
    }


def _circled_seq_text(seq_num):
    try:
        n = int(seq_num or 1)
    except (TypeError, ValueError):
        n = 1
    circled = {1: '①', 2: '②', 3: '③', 4: '④', 5: '⑤', 6: '⑥', 7: '⑦', 8: '⑧', 9: '⑨'}
    return circled.get(n, f'({n})')


def create_put_pile_map_pdf(output_buffer, map_meta, piles_list, mode='RELEASE_MAP', green_pile_ids=None, attached_lab_pdfs=None):
    """
    Generate the official 2-page STU FORM UNIT 34 - NORTH SIDE - MAP #1 (LEVEL 15) PDF:
      - Page 1: Interactive/Visual 30-circle pad diagram with White/Yellow/Blue(RT)/Green fills & footer log
      - Page 2: Ledger Sheet (Batch Number, Grid, Weight (tons), Equip-Operator, Drum #, Manifests/Source, Lab Status)
      - Optional Pages 3+: Merged Lab Report PDF attachments
    """
    mode_u = str(mode or 'RELEASE_MAP').strip().upper()
    green_ids = {int(x) for x in (green_pile_ids or []) if str(x).isdigit()}
    piles_by_slot = {}
    for p in (piles_list or []):
        sc = str(p.get('slot_code') or '').strip()
        if sc:
            piles_by_slot[sc] = p

    page1_buf = BytesIO()
    pw, ph = landscape(letter)
    c = canvas.Canvas(page1_buf, pagesize=(pw, ph))

    # Header
    c.setFont('Helvetica-Bold', 16)
    c.drawCentredString(pw / 2.0, ph - 0.38 * inch, 'STU FORM UNIT 34')
    c.setFont('Helvetica-Bold', 10)
    c.drawCentredString(pw / 2.0, ph - 0.56 * inch, 'NORTH SIDE')

    # Outer Grid Coordinates (9 cols x 4 rows)
    grid_left = 0.55 * inch
    grid_right = pw - 0.55 * inch
    grid_top = ph - 0.92 * inch
    grid_bottom = 2.05 * inch
    grid_w = grid_right - grid_left
    grid_h = grid_top - grid_bottom
    col_w = grid_w / 9.0
    row_h = grid_h / 4.0

    # Section labels & divider ticks (G = cols 1..3, F = cols 4..6, E = cols 7..9)
    c.setFont('Helvetica-Bold', 11)
    for label, start_c in [('G', 0), ('F', 3), ('E', 6)]:
        center_x = grid_left + (start_c + 1.5) * col_w
        c.drawCentredString(center_x, grid_top + 0.10 * inch, label)

    c.setLineWidth(1.4)
    c.setStrokeColor(colors.black)
    c.line(grid_left, grid_top, grid_right, grid_top)
    c.line(grid_left, grid_bottom, grid_right, grid_bottom)
    c.line(grid_left, grid_bottom, grid_left, grid_top)
    c.line(grid_right, grid_bottom, grid_right, grid_top)

    # Vertical tick dividers above G/F and F/E
    for div_col in (3, 6):
        dx = grid_left + div_col * col_w
        c.line(dx, grid_top, dx, grid_top + 0.22 * inch)

    # Row 4/5 horizontal boundary under G (col 0..1) and E (col 8..9) + labels '4' and '5'
    y_row3_bot = grid_top - 3.0 * row_h
    c.setLineWidth(1.0)
    c.line(grid_left, y_row3_bot, grid_left + col_w, y_row3_bot)
    c.line(grid_right - col_w, y_row3_bot, grid_right, y_row3_bot)
    c.setFont('Helvetica-Bold', 9)
    c.drawString(grid_left + 3, y_row3_bot + 3, '4')
    c.drawRightString(grid_right - 3, y_row3_bot + 3, '4')
    c.drawString(grid_left + 3, grid_bottom + 4, '5')
    c.drawRightString(grid_right - 3, grid_bottom + 4, '5')
    c.setFont('Helvetica-Bold', 8)
    c.drawRightString(grid_right - 14, grid_bottom + 14, 'LEVEL 15')

    def _fill_for_pile(pile):
        if not pile:
            return colors.white
        pid = pile.get('id')
        st = str(pile.get('status') or '').strip().upper()
        if (pid is not None and int(pid) in green_ids) or st == 'RELEASED_TO_LANDFILL':
            return colors.HexColor('#86EFAC')  # Green
        if mode_u == 'GREEN_MAP' and st == 'READY_TO_RELEASE' and not green_ids:
            return colors.HexColor('#86EFAC')
        if st in ('READY_TO_RELEASE', 'PASS'):
            return colors.HexColor('#FEF08A')  # Yellow
        if st in ('RETREAT', 'FAIL'):
            return colors.HexColor('#93C5FD')  # Blue (RT)
        return colors.white

    radius = min(col_w, row_h) * 0.44
    for slot in UNIT_34_PAD_SLOTS:
        col_idx = slot['col'] - 1
        row_idx = slot['row'] - 1
        cx = grid_left + (col_idx + 0.5) * col_w
        cy = grid_top - (row_idx + 0.5) * row_h

        pile = piles_by_slot.get(slot['slot_code'])
        fill_col = _fill_for_pile(pile)

        c.setFillColor(fill_col)
        c.setStrokeColor(colors.HexColor('#1E293B'))
        c.setLineWidth(1.1)
        c.circle(cx, cy, radius, stroke=1, fill=1)

        if pile:
            c.setFillColor(colors.black)
            batch_no = str(pile.get('batch_number') or '').strip()
            seq = pile.get('pile_seq') or 1
            op = str(pile.get('operator_initials') or '').strip().upper()
            skip = str(pile.get('skip_range') or '').strip()
            wt = float(pile.get('weight_tons') or 0.0)
            st = str(pile.get('status') or '').strip().upper()

            c.setFont('Helvetica-Bold', 8)
            c.drawCentredString(cx, cy + radius * 0.36, batch_no[:13])
            c.setFont('Helvetica-Bold', 8.5)
            mid_line = f"({seq})  {op}" if op else f"({seq})"
            if st == 'RETREAT' and pile.get('retreat_count'):
                mid_line = f"({seq}) RT{pile.get('retreat_count')} {op}".strip()
            c.drawCentredString(cx, cy + radius * 0.02, mid_line[:15])
            c.setFont('Helvetica', 8)
            bot_line = f"{skip}  ({wt:.2f}t)" if skip else f"{wt:.2f}t"
            c.drawCentredString(cx, cy - radius * 0.32, bot_line[:16])

    # Bottom Metadata Strip
    c.setFillColor(colors.black)
    c.setStrokeColor(colors.HexColor('#475569'))
    c.setLineWidth(0.75)

    meta_date = str(map_meta.get('map_date') or date.today().strftime('%m/%d/%Y'))
    cov_time = str(map_meta.get('covered_time') or '')
    map_by = str(map_meta.get('final_map_by') or '')
    rel_date = str(map_meta.get('released_to_landfill_date') or '')
    lf_grid = str(map_meta.get('landfill_grid') or '')
    tot_tons = map_meta.get('total_tonnage_moved')
    rt_stu = str(map_meta.get('released_to_stu_date') or '')
    notes_txt = str(map_meta.get('notes') or '')

    y1 = 1.76 * inch
    c.setFont('Helvetica-Bold', 9)
    c.drawString(grid_left, y1, f"Date: {meta_date}")
    c.drawString(grid_left + 2.4 * inch, y1, f"Covered Piles at: {cov_time}")
    c.drawString(grid_left + 4.9 * inch, y1, f"Final Map by: {map_by}")

    y2 = 1.50 * inch
    c.drawString(grid_left, y2, f"Released to Landfill Unit 35-7 on: {rel_date}")
    c.drawString(grid_left + 3.4 * inch, y2, f"Grid: {lf_grid}")
    tons_display = f"{float(tot_tons):.2f}" if tot_tons not in (None, '', 0, 0.0) else ""
    c.drawString(grid_left + 5.2 * inch, y2, f"Total Tonnage Moved to Landfill: {tons_display}")

    # Color Legend (Left lower)
    y_leg = 1.15 * inch
    for lx, lcol, ltxt in [
        (grid_left + 0.15 * inch, colors.HexColor('#FEF08A'), 'Ready to be released'),
        (grid_left + 0.15 * inch, colors.HexColor('#93C5FD'), 'RT = Retreats'),
        (grid_left + 0.15 * inch, colors.HexColor('#86EFAC'), 'Released to Unit 35-7 (Green Map)'),
    ]:
        c.setFillColor(lcol)
        c.setStrokeColor(colors.black)
        c.circle(lx, y_leg + 3, 7, stroke=1, fill=1)
        c.setFillColor(colors.black)
        c.setFont('Helvetica', 8.5)
        c.drawString(lx + 13, y_leg, ltxt)
        y_leg -= 0.24 * inch

    # Center R-T (STU) & Notes
    c.setFont('Helvetica-Bold', 8.5)
    c.drawString(grid_left + 2.75 * inch, 1.15 * inch, f"R-T (STU) = Released to STU for Retreatment on: {rt_stu}")
    c.drawString(grid_left + 2.75 * inch, 0.72 * inch, f"Notes: {notes_txt[:85]}")

    # Operator Legend (Right lower)
    op_y = 1.65 * inch
    c.setFont('Helvetica', 7.5)
    for code, full in STU_OPERATORS:
        c.drawString(grid_right - 1.55 * inch, op_y, f"{code} = {full}")
        op_y -= 0.15 * inch
    c.setFont('Helvetica-BoldOblique', 14)
    c.drawRightString(grid_right, 0.36 * inch, 'MAP # 1')

    c.showPage()
    c.save()

    # Page 2: Ledger Sheet
    page2_buf = BytesIO()
    doc2 = SimpleDocTemplate(
        page2_buf,
        pagesize=landscape(letter),
        topMargin=0.45 * inch,
        bottomMargin=0.40 * inch,
        leftMargin=0.45 * inch,
        rightMargin=0.45 * inch,
    )
    styles = getSampleStyleSheet()
    th_style = ParagraphStyle('PutPileTh', parent=styles['Normal'], fontName='Helvetica-Bold', fontSize=8.5, alignment=1, textColor=colors.white)
    td_style = ParagraphStyle('PutPileTd', parent=styles['Normal'], fontName='Helvetica', fontSize=8, alignment=1, textColor=colors.black)
    td_left = ParagraphStyle('PutPileTdL', parent=styles['Normal'], fontName='Helvetica', fontSize=8, alignment=0, textColor=colors.black)

    ledger_title = Paragraph(
        f"<b>STU FORM UNIT 34 - North Side (Map # 1)</b> &nbsp;&nbsp; <font size='9' color='#475569'>Date: {safe_xml(meta_date)}</font>",
        ParagraphStyle('PPTitle', parent=styles['Normal'], fontName='Helvetica-Bold', fontSize=13, alignment=1, spaceAfter=10)
    )
    rows_data = [[
        Paragraph('Batch Number', th_style),
        Paragraph('Grid', th_style),
        Paragraph('Weight (tons)', th_style),
        Paragraph('Equip-Op', th_style),
        Paragraph('Drum # (WIN)', th_style),
        Paragraph('Manifests / Source', th_style),
        Paragraph('Lab / Status', th_style),
    ]]
    table_styles = [
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1E293B')),
        ('GRID', (0, 0), (-1, -1), 0.6, colors.HexColor('#475569')),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('TOPPADDING', (0, 0), (-1, -1), 4),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
    ]

    ordered_piles = sorted(
        (piles_list or []),
        key=lambda x: (str(x.get('batch_number') or ''), int(x.get('pile_seq') or 1), str(x.get('skip_range') or ''))
    )
    for r_idx, p in enumerate(ordered_piles, start=1):
        manifests = p.get('manifests') or []
        man_strs = [str(m.get('manifest_number') or '').strip() for m in manifests if m.get('manifest_number')]
        src_desc = ", ".join(man_strs) if man_strs else str(p.get('source_type') or 'BULK')
        if p.get('waste_codes'):
            src_desc = f"{src_desc} ({p['waste_codes']})" if src_desc else p['waste_codes']

        bg = _fill_for_pile(p)
        st = str(p.get('status') or 'PENDING_LAB').upper()
        st_label = 'RELEASED TO 35-7' if bg == colors.HexColor('#86EFAC') else st.replace('_', ' ')
        if p.get('latest_lab_sdg'):
            st_label = f"{st_label} | {p['latest_lab_sdg']}"
        if st == 'RETREAT' and p.get('failed_constituents'):
            st_label = f"FAIL ({p['failed_constituents']})"

        rows_data.append([
            Paragraph(f"<b>{safe_xml(p.get('batch_label') or p.get('batch_number') or '')}</b>", td_style),
            Paragraph(safe_xml(p.get('grid_location') or ''), td_style),
            Paragraph(f"{float(p.get('weight_tons') or 0.0):.2f}", td_style),
            Paragraph(safe_xml(p.get('operator_initials') or ''), td_style),
            Paragraph(safe_xml(p.get('track_no') or ''), td_style),
            Paragraph(safe_xml(src_desc or '—'), td_left),
            Paragraph(safe_xml(st_label), td_style),
        ])
        if bg != colors.white:
            table_styles.append(('BACKGROUND', (0, r_idx), (-1, r_idx), bg))

    # Pad blank lined rows for written consistency up to at least 16 rows
    while len(rows_data) < 17:
        rows_data.append(['', '', '', '', '', '', ''])

    col_w_list = [1.55 * inch, 0.85 * inch, 0.90 * inch, 0.75 * inch, 1.15 * inch, 2.75 * inch, 2.05 * inch]
    t2 = Table(rows_data, colWidths=col_w_list, repeatRows=1)
    t2.setStyle(TableStyle(table_styles))
    doc2.build([ledger_title, Spacer(1, 0.06 * inch), t2])

    writer = PdfWriter()
    page1_buf.seek(0)
    page2_buf.seek(0)
    for pg in PdfReader(page1_buf).pages:
        writer.add_page(pg)
    for pg in PdfReader(page2_buf).pages:
        writer.add_page(pg)

    seen_paths = set()
    for lab_path in (attached_lab_pdfs or []):
        if not lab_path or lab_path in seen_paths or not os.path.exists(lab_path):
            continue
        seen_paths.add(lab_path)
        try:
            lr = PdfReader(lab_path)
            for pg in lr.pages:
                writer.add_page(pg)
        except Exception:
            pass

    writer.write(output_buffer)