from profile_services import calculate_sulfide_summary_stats, REACTIVE_SULFIDE_TRIGGER_PPM, T_TABLE_90_CONFIDENCE, parse_ph_range, get_voc_ppm, get_merged_profile_data
from flask import Blueprint, render_template, request, redirect, url_for, jsonify, send_from_directory, send_file
import os
from werkzeug.utils import secure_filename
from datetime import date, datetime
from contextlib import closing
import pdfplumber
import re
import threading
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
                    SUM(CASE WHEN UPPER(TRIM(status)) IN ('UNDER REVIEW', 'IN REVIEW') THEN 1 ELSE 0 END) AS under_review,
                    SUM(CASE WHEN UPPER(TRIM(status)) IN ('EXPIRED', 'EXP') THEN 1 ELSE 0 END) AS expired,
                    SUM(CASE WHEN COALESCE(is_user_modified, 0) = 1 THEN 1 ELSE 0 END) AS hub_managed
                FROM profiles
                WHERE status != 'NOT FOUND'
            ''').fetchone()
            return {
                'total': kpi_row['total'] if kpi_row and kpi_row['total'] else 0,
                'active': kpi_row['active'] if kpi_row and kpi_row['active'] else 0,
                'pending_las': kpi_row['pending_las'] if kpi_row and kpi_row['pending_las'] else 0,
                'under_review': kpi_row['under_review'] if kpi_row and kpi_row['under_review'] else 0,
                'expired': kpi_row['expired'] if kpi_row and kpi_row['expired'] else 0,
                'hub_managed': kpi_row['hub_managed'] if kpi_row and kpi_row['hub_managed'] else 0
            }
    except Exception as e:
        print(f"[ERROR] Failed to fetch profile registry KPIs: {e}")
        return {'total': 0, 'active': 0, 'pending_las': 0, 'under_review': 0, 'expired': 0, 'hub_managed': 0}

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
    return redirect(url_for('approvals_bp.approvals_portal'))

def _normalize_inv_pt(val) -> str:
    cleaned = ' '.join(str(val or '').strip().upper().split())
    return 'UNCODED' if cleaned in ('', 'NONE', 'NAN', 'NULL', '<NA>') else cleaned


def apply_drum_coding_bridge(conn, job_id, items=None, sync_unsampled=True, close_if_complete=True,
                             committed_by='Waste Acceptance', legacy_tested_fallback=False):
    """
    Unified VPI-safe bridge for Drum Coding & WIN Entry.
    - Updates drum_lab_queue + cp1_lab_stamps with confirmed tags, override reasons, and coded_in_win state.
    - Bridges EXISTING in-yard rows in drum_inventory ONLY (never re-inserts off-VPI historical drums).
    - Multi-jar safe: updates each sampled drum individually by track_no first, then propagates ONLY to
      non-sampled batch members (track_no NOT IN all_sampled_tracks) using safe majority/non-outlier selection.
    - Never overwrites VPI-confirmed official process codes, and never sets status='FINAL CODED' or
      vpi_confirmed=1 on pre-VPI drums (preventing fake Unit 35 landfill disposals).
    - Handles Reject tag 'R' via status='REJECTED' + default location='Area-3'.
    - Closes drum_lab_queue to 'FINAL CODED' only when close_if_complete=True and 100% of samples are
      completed & coded in WIN (or the load has 0 lab samples).
    """
    from collections import Counter, defaultdict
    from drum_tagging_rules import (
        RECIPE_OVERRIDE_OPTIONS,
        tag_code_to_vpi_process_type,
        tag_code_for_unsampled_drum,
    )

    now_iso = datetime.now().isoformat()
    now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    all_job_labs = [dict(r) for r in conn.execute(
        'SELECT * FROM drum_lab_queue WHERE job_id = ?', (job_id,)
    ).fetchall()]
    labs_by_id = {int(r['id']): r for r in all_job_labs}
    labs_by_drum = {str(r['drum_id'] or '').strip().upper(): r for r in all_job_labs if r.get('drum_id')}
    all_sampled_tracks = set(labs_by_drum.keys())

    # 1. Apply explicit item updates (tags, override reasons, coded_in_win)
    explicit_checked_labs = []
    if items is not None:
        for item in items:
            raw_lab_id = item.get('lab_id')
            drum_key = str(item.get('drum_id') or '').strip().upper()
            q_row = None
            if raw_lab_id is not None and str(raw_lab_id).strip().isdigit():
                q_row = labs_by_id.get(int(raw_lab_id))
            if not q_row and drum_key:
                q_row = labs_by_drum.get(drum_key)
            if not q_row:
                continue

            q_id = int(q_row['id'])
            d_key = str(q_row.get('drum_id') or drum_key).strip().upper()

            final_tag = str(item.get('final_tag_code') or '').strip().upper()
            final_proc = str(item.get('final_process_desc') or '').strip()
            reason = str(item.get('tag_override_reason') or '').strip()

            if final_tag and not final_proc and final_tag in RECIPE_OVERRIDE_OPTIONS:
                final_proc = RECIPE_OVERRIDE_OPTIONS[final_tag].get('process_description', '')
            if not final_tag:
                final_tag = str(q_row.get('final_tag_code') or q_row.get('auto_tag_code') or q_row.get('tag_code') or '').strip().upper()
            if not final_proc:
                final_proc = str(q_row.get('final_process_desc') or q_row.get('auto_process_desc') or q_row.get('process_description') or '').strip()

            is_coded = 1 if int(item.get('coded_in_win', 1) or 0) == 1 else 0
            q_status = str(q_row.get('status') or '').strip().upper()
            is_tested = q_status in ('COMPLETED', 'FINAL CODED') or q_row.get('ph_result') is not None
            if not is_tested:
                is_coded = 0

            conn.execute('''
                UPDATE drum_lab_queue
                SET final_tag_code = CASE WHEN ? != '' THEN ? ELSE final_tag_code END,
                    final_process_desc = CASE WHEN ? != '' THEN ? ELSE final_process_desc END,
                    tag_code = CASE WHEN ? != '' THEN ? ELSE tag_code END,
                    process_description = CASE WHEN ? != '' THEN ? ELSE process_description END,
                    tag_override_reason = ?,
                    coded_in_win = ?,
                    coded_at = CASE WHEN ? = 1 THEN COALESCE(NULLIF(coded_at, ''), ?) ELSE '' END,
                    coding_status = CASE WHEN ? = 1 THEN 'FINAL CODED' ELSE COALESCE(NULLIF(coding_status, ''), 'DRAFT_CODED') END,
                    win_sync_flag = CASE WHEN ? = 1 THEN '' ELSE win_sync_flag END,
                    tag_committed_by = CASE WHEN ? = 1 THEN ? ELSE tag_committed_by END,
                    tag_committed_at = CASE WHEN ? = 1 THEN ? ELSE tag_committed_at END
                WHERE id = ?
            ''', (
                final_tag, final_tag,
                final_proc, final_proc,
                final_tag, final_tag,
                final_proc, final_proc,
                reason,
                is_coded,
                is_coded, now_iso,
                is_coded,
                is_coded,
                is_coded, committed_by,
                is_coded, now_str,
                q_id,
            ))

            if d_key and (final_tag or final_proc):
                conn.execute('''
                    UPDATE cp1_lab_stamps
                    SET final_tag_code = CASE WHEN ? != '' THEN ? ELSE final_tag_code END,
                        final_process_desc = CASE WHEN ? != '' THEN ? ELSE final_process_desc END,
                        tag_code = CASE WHEN ? != '' THEN ? ELSE tag_code END,
                        process_description = CASE WHEN ? != '' THEN ? ELSE process_description END,
                        tag_override_reason = ?,
                        coding_status = CASE WHEN ? = 1 THEN 'FINAL CODED' ELSE coding_status END,
                        tag_committed_by = CASE WHEN ? = 1 THEN ? ELSE tag_committed_by END,
                        tag_committed_at = CASE WHEN ? = 1 THEN ? ELSE tag_committed_at END
                    WHERE TRIM(UPPER(drum_id)) = ?
                ''', (
                    final_tag, final_tag,
                    final_proc, final_proc,
                    final_tag, final_tag,
                    final_proc, final_proc,
                    reason,
                    is_coded,
                    is_coded, committed_by,
                    is_coded, now_str,
                    d_key,
                ))

            q_row.update({
                'final_tag_code': final_tag,
                'final_process_desc': final_proc,
                'tag_code': final_tag or q_row.get('tag_code'),
                'process_description': final_proc or q_row.get('process_description'),
                'tag_override_reason': reason,
                'coded_in_win': is_coded,
                'coding_status': 'FINAL CODED' if is_coded else q_row.get('coding_status'),
            })
            if is_coded:
                explicit_checked_labs.append(q_row)
    else:
        # Legacy finalize_load call: all COMPLETED / FINAL CODED labs for this job
        for q_row in all_job_labs:
            q_st = str(q_row.get('status') or '').strip().upper()
            if q_st in ('COMPLETED', 'FINAL CODED') or q_row.get('coded_in_win') == 1:
                explicit_checked_labs.append(q_row)

    # 2. Fetch EXISTING in-yard drum_inventory rows ONLY (never insert/resurrect off-VPI drums)
    inv_rows = []
    if all_sampled_tracks:
        ph_t = ','.join(['?'] * len(all_sampled_tracks))
        inv_rows = [dict(r) for r in conn.execute(
            f"SELECT * FROM drum_inventory WHERE job_id = ? OR TRIM(UPPER(track_no)) IN ({ph_t})",
            [job_id] + list(all_sampled_tracks),
        ).fetchall()]
    else:
        inv_rows = [dict(r) for r in conn.execute(
            "SELECT * FROM drum_inventory WHERE job_id = ?", (job_id,)
        ).fetchall()]

    inv_by_track = {str(r['track_no'] or '').strip().upper(): r for r in inv_rows if r.get('track_no')}
    touched_tracks = set()

    def _bridge_single_inventory_row(inv_row, ph_val, voc_val, tag_code, proc_desc, reason,
                                     use_tested_fallback=False):
        inv_id = inv_row['id']
        cur_pt = _normalize_inv_pt(inv_row.get('process_type'))
        vpi_conf = int(inv_row.get('vpi_confirmed') or 0)
        prev_local = int(inv_row.get('local_coded') or 0)
        is_vpi_official_coded = (
            vpi_conf == 1
            and prev_local == 0
            and cur_pt not in ('PENDING SAMPLING', 'UNCODED', 'TESTED')
        )

        tag_u = str(tag_code or '').strip().upper()
        proc_s = str(proc_desc or '').strip()
        vpi_pt = tag_code_to_vpi_process_type(tag_u, proc_s)
        wt_num = float(inv_row.get('weight') or 0.0)
        voc_num = float(voc_val) if voc_val is not None else float(inv_row.get('voc_ppm') or 0.0)
        new_voc_wt = wt_num * voc_num

        if is_vpi_official_coded:
            # VPI already confirmed an official process code -> enrich lab readings & tag metadata only
            conn.execute('''
                UPDATE drum_inventory
                SET ph = COALESCE(?, ph),
                    voc_ppm = COALESCE(?, voc_ppm),
                    voc_weight = ?,
                    final_tag_code = CASE WHEN ? != '' THEN ? ELSE final_tag_code END,
                    final_process_desc = CASE WHEN ? != '' THEN ? ELSE final_process_desc END,
                    tag_code = CASE WHEN ? != '' THEN ? ELSE tag_code END,
                    process_description = CASE WHEN ? != '' THEN ? ELSE process_description END,
                    tag_override_reason = CASE WHEN ? != '' THEN ? ELSE tag_override_reason END,
                    coding_status = 'FINAL CODED',
                    win_sync_flag = '',
                    tag_committed_by = ?,
                    tag_committed_at = ?
                WHERE id = ?
            ''', (
                ph_val, voc_val, new_voc_wt,
                tag_u, tag_u, proc_s, proc_s, tag_u, tag_u, proc_s, proc_s,
                reason, reason, committed_by, now_str, inv_id,
            ))
            return True

        # Pre-VPI or UNCODED in VPI -> bridge local coded recipe safely without flipping vpi_confirmed
        if tag_u == 'R':
            target_pt = vpi_pt or 'STABSOLIDS 15'
            conn.execute('''
                UPDATE drum_inventory
                SET process_type = ?,
                    status = 'REJECTED',
                    location = COALESCE(NULLIF(TRIM(COALESCE(location, '')), ''), 'Area-3'),
                    ph = COALESCE(?, ph),
                    voc_ppm = COALESCE(?, voc_ppm),
                    voc_weight = ?,
                    final_tag_code = 'R',
                    final_process_desc = CASE WHEN ? != '' THEN ? ELSE 'Stabsolids15' END,
                    tag_code = 'R',
                    process_description = CASE WHEN ? != '' THEN ? ELSE 'Stabsolids15' END,
                    tag_override_reason = CASE WHEN ? != '' THEN ? ELSE tag_override_reason END,
                    coding_status = 'FINAL CODED',
                    local_coded = 1,
                    win_sync_flag = 'PRE_VPI_CODED',
                    tag_committed_by = ?,
                    tag_committed_at = ?
                WHERE id = ?
            ''', (
                target_pt, ph_val, voc_val, new_voc_wt,
                proc_s, proc_s, proc_s, proc_s, reason, reason,
                committed_by, now_str, inv_id,
            ))
            return True

        target_pt = 'TESTED' if use_tested_fallback else (vpi_pt if vpi_pt else 'TESTED')
        cur_status = str(inv_row.get('status') or '').strip().upper()
        safe_status = cur_status if cur_status in ('REJECTED', 'PASS', 'FAIL', 'MISSING', 'RESAMPLE', 'DELETED') else 'PLANT RECEIVED'
        conn.execute('''
            UPDATE drum_inventory
            SET process_type = ?,
                status = ?,
                ph = COALESCE(?, ph),
                voc_ppm = COALESCE(?, voc_ppm),
                voc_weight = ?,
                final_tag_code = CASE WHEN ? != '' THEN ? ELSE final_tag_code END,
                final_process_desc = CASE WHEN ? != '' THEN ? ELSE final_process_desc END,
                tag_code = CASE WHEN ? != '' THEN ? ELSE tag_code END,
                process_description = CASE WHEN ? != '' THEN ? ELSE process_description END,
                tag_override_reason = CASE WHEN ? != '' THEN ? ELSE tag_override_reason END,
                coding_status = 'FINAL CODED',
                local_coded = 1,
                win_sync_flag = 'PRE_VPI_CODED',
                tag_committed_by = ?,
                tag_committed_at = ?
            WHERE id = ?
        ''', (
            target_pt, safe_status, ph_val, voc_val, new_voc_wt,
            tag_u, tag_u, proc_s, proc_s, tag_u, tag_u, proc_s, proc_s,
            reason, reason, committed_by, now_str, inv_id,
        ))
        return True

    # Pass A: Update each checked sampled drum individually by track_no first (multi-jar safe!)
    batch_groups = defaultdict(list)
    for lab in explicit_checked_labs:
        d_key = str(lab.get('drum_id') or '').strip().upper()
        tag_u = str(lab.get('final_tag_code') or lab.get('auto_tag_code') or lab.get('tag_code') or '').strip().upper()
        proc_s = str(lab.get('final_process_desc') or lab.get('auto_process_desc') or lab.get('process_description') or '').strip()
        reason = str(lab.get('tag_override_reason') or '').strip()
        inv_match = inv_by_track.get(d_key)
        if inv_match:
            _bridge_single_inventory_row(
                inv_match, lab.get('ph_result'), lab.get('voc_result'),
                tag_u, proc_s, reason, use_tested_fallback=legacy_tested_fallback,
            )
            touched_tracks.add(d_key)

        man_u = str(lab.get('manifest') or '').strip().upper()
        prof_u = str(lab.get('profile') or '').strip().upper()
        if man_u and prof_u:
            batch_groups[(man_u, prof_u)].append((lab, tag_u, proc_s, reason))

    # Pass B: Propagate ONLY to non-sampled batch members (track_no NOT IN all_sampled_tracks)
    _OUTLIER_TAGS = {'R', 'H', 'TA', 'TLA'}
    for (man_u, prof_u), group_entries in batch_groups.items():
        if len(group_entries) == 1:
            rep_lab, rep_tag, rep_proc, rep_reason = group_entries[0]
        else:
            # Prefer majority passing/non-outlier tag when multiple jars exist for the same manifest+profile
            non_outliers = [e for e in group_entries if e[1] not in _OUTLIER_TAGS]
            pool = non_outliers if non_outliers else group_entries
            tag_counts = Counter(e[1] for e in pool)
            best_tag = tag_counts.most_common(1)[0][0]
            rep_lab, rep_tag, rep_proc, rep_reason = next(e for e in pool if e[1] == best_tag)

        for t_key, inv_row in inv_by_track.items():
            if t_key in all_sampled_tracks or t_key in touched_tracks:
                continue
            inv_man = str(inv_row.get('manifest') or '').strip().upper()
            inv_prof = str(inv_row.get('inb_prof') or '').strip().upper()
            if inv_man == man_u and inv_prof == prof_u:
                _bridge_single_inventory_row(
                    inv_row, rep_lab.get('ph_result'), rep_lab.get('voc_result'),
                    rep_tag, rep_proc, rep_reason, use_tested_fallback=legacy_tested_fallback,
                )
                touched_tracks.add(t_key)

    # Pass C: Bridge remaining unsampled (visual-only) drums when requested
    if sync_unsampled:
        unsampled_inv = [
            inv_row for t_key, inv_row in inv_by_track.items()
            if t_key not in all_sampled_tracks and t_key not in touched_tracks
        ]
        if unsampled_inv:
            if legacy_tested_fallback:
                for inv_row in unsampled_inv:
                    if _normalize_inv_pt(inv_row.get('process_type')) == 'PENDING SAMPLING':
                        _bridge_single_inventory_row(
                            inv_row, None, None, '', '', '', use_tested_fallback=True
                        )
                        touched_tracks.add(str(inv_row['track_no']).strip().upper())
            else:
                # Look up profiles for unsampled drums to assign deterministic tags (e.g. A -> DirectLandAsbes, D -> Direct Land)
                u_profs = sorted({str(r.get('inb_prof') or '').strip().upper() for r in unsampled_inv if r.get('inb_prof')})
                prof_map = {}
                if u_profs:
                    ph_p = ','.join(['?'] * len(u_profs))
                    for pr in conn.execute(
                        f"SELECT TRIM(UPPER(profile_number)) AS pk, win_code, waste_description, special_handling "
                        f"FROM profiles WHERE TRIM(UPPER(profile_number)) IN ({ph_p}) "
                        f"ORDER BY COALESCE(is_user_modified, 0) ASC, rowid ASC",
                        u_profs,
                    ).fetchall():
                        prof_map[pr['pk']] = dict(pr)
                for inv_row in unsampled_inv:
                    pk = str(inv_row.get('inb_prof') or '').strip().upper()
                    auto_u = tag_code_for_unsampled_drum(prof_map.get(pk))
                    _bridge_single_inventory_row(
                        inv_row, None, None,
                        auto_u['tag_code'], auto_u['process_description'], '',
                        use_tested_fallback=False,
                    )
                    touched_tracks.add(str(inv_row['track_no']).strip().upper())

    # 3. Determine whether 100% of samples on this load are tested & coded in WIN
    stat_row = conn.execute('''
        SELECT COUNT(*) AS tot,
               SUM(CASE WHEN status IN ('COMPLETED', 'FINAL CODED') THEN 1 ELSE 0 END) AS comp,
               SUM(CASE WHEN COALESCE(coded_in_win, 0) = 1 THEN 1 ELSE 0 END) AS coded
        FROM drum_lab_queue
        WHERE job_id = ?
    ''', (job_id,)).fetchone()
    tot_labs = int(stat_row['tot'] or 0) if stat_row else 0
    comp_labs = int(stat_row['comp'] or 0) if stat_row else 0
    coded_labs = int(stat_row['coded'] or 0) if stat_row else 0

    load_closed = False
    if close_if_complete and (tot_labs == 0 or (comp_labs >= tot_labs and (coded_labs >= tot_labs or legacy_tested_fallback))):
        conn.execute('''
            UPDATE drum_lab_queue
            SET status = 'FINAL CODED',
                coded_in_win = 1,
                coded_at = COALESCE(NULLIF(coded_at, ''), ?),
                win_sync_flag = ''
            WHERE job_id = ?
        ''', (now_iso, job_id))
        load_closed = True
        coded_labs = tot_labs

    return {
        'job_id': job_id,
        'synced_drums': len(touched_tracks),
        'in_yard_drums': len(inv_by_track),
        'is_off_vpi': len(inv_by_track) == 0,
        'coded_samples': coded_labs,
        'completed_samples': comp_labs,
        'total_samples': tot_labs,
        'load_closed': load_closed,
    }


@approvals_bp.route('/waste_acceptance/checklist/<path:job_id>')
def waste_acceptance_checklist(job_id):
    from collections import defaultdict
    from drum_tagging_rules import (
        evaluate_drum_coding,
        RECIPE_OVERRIDE_OPTIONS,
        tag_code_for_unsampled_drum,
    )

    with closing(get_db_connection()) as conn:
        # Fetch all labs for this job_id, joining with profile_wvi, profiles, cp1_lab_stamps, and drum_inventory
        labs = conn.execute('''
            SELECT q.*, 
                   w.ph_min, w.ph_max, w.sulfides, w.cyanide, w.free_liquids, w.flashpoint AS w_flashpoint, w.voc_ppm, w.color AS w_color,
                   w.state_waste_codes AS w_state_waste_codes, w.federal_waste_codes AS w_federal_waste_codes,
                   w.treatment_information, w.notes_revisions, w.physical_description, w.handling_instruction,
                   w.generator_name, w.waste_name, w.filename AS wvi_filename,
                   p.win_code, p.generator AS p_generator, p.waste_description AS p_waste_description,
                   p.ph_range AS p_ph_range, p.flash_point AS p_flash_point, p.voc_percentage AS p_voc_percentage,
                   p.special_handling AS p_special_handling, p.cyanide AS p_cyanide, p.sulfide AS p_sulfide,
                   p.free_liquids AS p_free_liquids, p.physical_appearance AS p_physical_appearance,
                   p.treatment_recipe AS p_treatment_recipe, p.color AS p_color, p.dot_description AS p_dot_description,
                   p.is_user_modified AS p_is_user_modified,
                   s.id AS stamp_id, s.ph_value AS stamp_ph, s.voc_ppm AS stamp_voc_ppm,
                   s.cont_size, s.cont_type, s.lab_no AS stamp_lab_no, s.final_code AS stamp_final_code,
                   inv.weight AS inv_weight, inv.label_weight AS inv_label_weight,
                   inv.process_type AS inv_process_type, inv.status AS inv_status,
                   inv.location AS inv_location, inv.vpi_confirmed AS inv_vpi_confirmed,
                   inv.local_coded AS inv_local_coded, inv.win_sync_flag AS inv_win_sync_flag
            FROM drum_lab_queue q
            LEFT JOIN profile_wvi w ON w.rowid = (
                SELECT w2.rowid FROM profile_wvi w2
                WHERE TRIM(UPPER(w2.profile)) = TRIM(UPPER(q.profile))
                ORDER BY w2.rowid DESC
                LIMIT 1
            )
            LEFT JOIN profiles p ON p.rowid = (
                SELECT p2.rowid FROM profiles p2
                WHERE TRIM(UPPER(p2.profile_number)) = TRIM(UPPER(q.profile))
                ORDER BY COALESCE(p2.is_user_modified, 0) DESC, p2.rowid DESC
                LIMIT 1
            )
            LEFT JOIN (
                SELECT * FROM cp1_lab_stamps
                WHERE id IN (SELECT MAX(id) FROM cp1_lab_stamps GROUP BY TRIM(UPPER(drum_id)))
            ) s ON TRIM(UPPER(q.drum_id)) = TRIM(UPPER(s.drum_id))
            LEFT JOIN (
                SELECT * FROM drum_inventory
                WHERE id IN (SELECT MAX(id) FROM drum_inventory GROUP BY TRIM(UPPER(track_no)))
            ) inv ON TRIM(UPPER(q.drum_id)) = TRIM(UPPER(inv.track_no))
            WHERE q.job_id = ?
        ''', (job_id,)).fetchall()

        sampled_tracks_upper = [
            str(r['drum_id'] or '').strip().upper() for r in labs if r['drum_id']
        ]

        # Fetch ALL physical drums currently in drum_inventory for this job (not restricted to PENDING SAMPLING!)
        if sampled_tracks_upper:
            ph_t = ','.join(['?'] * len(sampled_tracks_upper))
            related_drums = conn.execute(
                f"SELECT * FROM drum_inventory WHERE job_id = ? OR TRIM(UPPER(track_no)) IN ({ph_t})",
                [job_id] + sampled_tracks_upper,
            ).fetchall()
        else:
            related_drums = conn.execute(
                "SELECT * FROM drum_inventory WHERE job_id = ?", (job_id,)
            ).fetchall()

        # Historical fallback from drum_receipt_history for metadata/label weights when load is off-VPI
        hist_drums = []
        try:
            hist_drums = [dict(r) for r in conn.execute(
                "SELECT * FROM drum_receipt_history WHERE job_id = ? ORDER BY rowid ASC", (job_id,)
            ).fetchall()]
        except Exception:
            hist_drums = []

        # CP-1 Lab Stamp records by profile fallback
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

        # Profile lookup for unsampled drums
        unsampled_prof_map = {}
        drums_list = [dict(d) for d in related_drums]
        source_drums_for_unsampled = drums_list if drums_list else [
            {
                'track_no': h.get('track_no'),
                'inb_prof': h.get('inb_prof'),
                'profile_no': h.get('inb_prof'),
                'manifest': h.get('manifest'),
                'weight': h.get('weight_lbs') or 0.0,
                'label_weight': h.get('label_weight') or 0.0,
                'process_type': h.get('process_type') or '',
                'status': h.get('status') or '',
                'vpi_confirmed': 1 if h.get('last_vpi_date') else 0,
                'local_coded': 0,
                'win_sync_flag': '',
                'from_history': True,
            }
            for h in hist_drums
        ]
        u_profs = sorted({
            str(d.get('inb_prof') or '').strip().upper()
            for d in source_drums_for_unsampled if d.get('inb_prof')
        })
        if u_profs:
            ph_p = ','.join(['?'] * len(u_profs))
            for pr in conn.execute(
                f"SELECT TRIM(UPPER(profile_number)) AS pk, win_code, waste_description, special_handling "
                f"FROM profiles WHERE TRIM(UPPER(profile_number)) IN ({ph_p}) "
                f"ORDER BY COALESCE(is_user_modified, 0) ASC, rowid ASC",
                u_profs,
            ).fetchall():
                unsampled_prof_map[pr['pk']] = dict(pr)

    inv_by_track = {str(d['track_no'] or '').strip().upper(): d for d in drums_list if d.get('track_no')}
    all_sampled_set = set(sampled_tracks_upper)

    labs_list = []
    manifest_first = ''
    count_landfill = 0
    count_area4 = 0
    count_stu = 0
    count_quarantine = 0
    count_warnings = 0
    missed_in_win_samples = 0

    for row in labs:
        lab = dict(row)
        if not manifest_first and lab.get('manifest'):
            manifest_first = lab['manifest']

        # Fallback to Master Profile Registry
        if not lab.get('generator_name') and lab.get('p_generator'):
            lab['generator_name'] = lab['p_generator']
        if not lab.get('waste_name') and lab.get('p_waste_description'):
            lab['waste_name'] = lab['p_waste_description']
        wvi_fp = lab.get('w_flashpoint') or lab.get('p_flash_point') or ''
        lab['wvi_flashpoint'] = wvi_fp
        lab['color'] = lab.get('w_color') or lab.get('p_color') or ''

        if lab.get('ph_min') is None and lab.get('ph_max') is None and lab.get('p_ph_range'):
            p_min, p_max = parse_ph_range(lab['p_ph_range'])
            if p_min is not None and p_max is not None:
                lab['ph_min'] = p_min
                lab['ph_max'] = p_max
        if lab.get('voc_ppm') is None and lab.get('p_voc_percentage') is not None:
            try:
                lab['voc_ppm'] = float(lab['p_voc_percentage'])
            except Exception:
                pass
        if lab.get('p_is_user_modified') and lab.get('p_sulfide'):
            lab['wvi_sulfides'] = lab['p_sulfide']
        elif not lab.get('sulfides'):
            lab['wvi_sulfides'] = 'Not Specified' if lab.get('wvi_filename') else (lab.get('p_sulfide') or '')
        else:
            lab['wvi_sulfides'] = lab['sulfides']
        if not lab.get('cyanide') and lab.get('p_cyanide'):
            lab['wvi_cyanide'] = lab['p_cyanide']
        else:
            lab['wvi_cyanide'] = lab.get('cyanide') or ''
        if not lab.get('free_liquids') and lab.get('p_free_liquids'):
            lab['free_liquids'] = lab['p_free_liquids']
        if not lab.get('physical_description') and lab.get('p_physical_appearance'):
            lab['physical_description'] = lab['p_physical_appearance']
        if not lab.get('treatment_information') and lab.get('p_treatment_recipe'):
            lab['treatment_information'] = lab['p_treatment_recipe']
        if not lab.get('handling_instruction') and lab.get('p_special_handling'):
            lab['handling_instruction'] = lab['p_special_handling']

        c_size = lab.get('cont_size') or '55'
        c_type = lab.get('cont_type') or 'DM'
        lab['container_type'] = f"{c_size}{c_type}" if c_size and c_type else '55DM'
        lab['state_code'] = lab.get('w_state_waste_codes') or ''

        # Run deterministic auto-coding rule engine (unified from Secondary Tagging Report)
        prof_dict = {
            'profile_number': lab.get('profile'),
            'win_code': lab.get('win_code'),
            'generator': lab.get('p_generator'),
            'waste_description': lab.get('p_waste_description'),
            'free_liquids': lab.get('p_free_liquids'),
            'ph_range': lab.get('p_ph_range'),
            'flash_point': lab.get('p_flash_point'),
            'dot_description': lab.get('p_dot_description'),
        }
        wvi_dict = {
            'profile': lab.get('profile'),
            'state_waste_codes': lab.get('w_state_waste_codes'),
            'federal_waste_codes': lab.get('w_federal_waste_codes'),
            'treatment_information': lab.get('treatment_information'),
            'notes_revisions': lab.get('notes_revisions'),
            'physical_description': lab.get('physical_description'),
            'handling_instruction': lab.get('handling_instruction'),
            'free_liquids': lab.get('free_liquids'),
            'generator_name': lab.get('generator_name'),
            'waste_name': lab.get('waste_name'),
        }
        stamp_dict = {
            'drum_id': lab.get('drum_id'),
            'ph_value': lab.get('stamp_ph'),
            'voc_ppm': lab.get('stamp_voc_ppm'),
            'final_code': lab.get('stamp_final_code'),
            'lab_no': lab.get('stamp_lab_no'),
        }
        has_liq = None
        fp_up = str(lab.get('flashpoint') or '').upper()
        if 'LIQUID' in fp_up:
            has_liq = True
        elif 'SOLID' in fp_up:
            has_liq = False

        ev = evaluate_drum_coding(
            {
                'drum_id': lab.get('drum_id'),
                'wcc': lab.get('waste_code') or lab.get('win_code') or lab.get('stamp_final_code') or '',
                'ph': lab.get('ph_result'),
                'has_free_liquids': has_liq,
                'flashpoint': lab.get('flashpoint'),
                'voc_result': lab.get('voc_result'),
                'sulfide': lab.get('sulfide'),
                'cyanide': lab.get('cyanide'),
                'notes': lab.get('notes'),
                'status': lab.get('status'),
            },
            profile=prof_dict,
            wvi=wvi_dict,
            cp1_stamp=stamp_dict,
        )
        lab['eval'] = ev
        effective_tag = str(lab.get('final_tag_code') or lab.get('auto_tag_code') or ev.get('tag_code') or '').strip().upper()
        effective_proc = str(lab.get('final_process_desc') or lab.get('auto_process_desc') or ev.get('process_description') or '').strip()
        lab['effective_tag_code'] = effective_tag
        lab['effective_process_desc'] = effective_proc

        if ev.get('has_discrepancy_warning'):
            count_warnings += 1
        if effective_tag in ('TLA', 'TA'):
            count_area4 += 1
        elif effective_tag in ('H', 'R', '13'):
            count_quarantine += 1
        elif effective_tag in ('D', 'A', 'DX'):
            count_landfill += 1
        elif effective_tag:
            count_stu += 1

        stamp_match = cp1_by_drum.get(str(lab.get('drum_id') or '').strip().upper()) or cp1_by_profile.get(str(lab.get('profile') or '').strip().upper())
        lab['cp1_stamp_id'] = stamp_match['id'] if stamp_match else None
        lab['cp1_lab_no'] = stamp_match['lab_no'] if stamp_match else None

        labs_list.append(lab)

    # Sort numerically by sample_num (#1, #2, ...)
    def _sort_sample(item):
        s = str(item.get('sample_num') or '').replace('#', '').strip()
        return (0, int(s)) if s.isdigit() else (1, str(item.get('drum_id') or ''))
    labs_list.sort(key=_sort_sample)

    # Multi-jar safe batch association:
    # Each sample gets its own tested drum + any non-sampled drums sharing (manifest, profile)
    associated_track_nos = set()
    for lab in labs_list:
        d_key = str(lab.get('drum_id') or '').strip().upper()
        lab_manifest = str(lab.get('manifest') or '').strip().upper()
        lab_profile = str(lab.get('profile') or '').strip().upper()

        batch_drums = []
        if d_key in inv_by_track:
            batch_drums.append(inv_by_track[d_key])
            associated_track_nos.add(d_key)

        for drum in source_drums_for_unsampled:
            dt_key = str(drum.get('track_no') or '').strip().upper()
            if not dt_key or dt_key in all_sampled_set:
                continue
            drum_manifest = str(drum.get('manifest') or '').strip().upper()
            drum_profile = str(drum.get('inb_prof') or '').strip().upper()
            if lab_manifest and lab_profile and drum_manifest == lab_manifest and drum_profile == lab_profile:
                batch_drums.append(drum)
                associated_track_nos.add(dt_key)

        lab['batch_drums'] = batch_drums

        # Determine crisp VPI / WIN sync state for the row
        is_pending = (
            lab.get('status') in ('PENDING', 'RECEIVED')
            or (lab.get('status') not in ('COMPLETED', 'FINAL CODED') and lab.get('ph_result') is None)
        )
        lab['is_pending'] = is_pending
        inv_pt_norm = _normalize_inv_pt(lab.get('inv_process_type'))
        inv_vpi_conf = int(lab.get('inv_vpi_confirmed') or 0)
        inv_local = int(lab.get('inv_local_coded') or 0)
        has_missed = (
            str(lab.get('win_sync_flag') or '').upper() == 'MISSED_IN_WIN'
            or str(lab.get('inv_win_sync_flag') or '').upper() == 'MISSED_IN_WIN'
            or any(str(bd.get('win_sync_flag') or '').upper() == 'MISSED_IN_WIN' for bd in batch_drums)
        )
        if has_missed:
            lab['vpi_sync_state'] = 'MISSED_IN_WIN'
            missed_in_win_samples += 1
        elif is_pending:
            lab['vpi_sync_state'] = 'AT_LAB'
        elif inv_vpi_conf == 1 and inv_local == 0 and inv_pt_norm not in ('PENDING SAMPLING', 'UNCODED', 'TESTED'):
            lab['vpi_sync_state'] = 'VPI_CONFIRMED'
        elif lab.get('coded_in_win') == 1 or inv_local == 1 or lab.get('status') == 'FINAL CODED':
            lab['vpi_sync_state'] = 'PRE_VPI_CODED'
        else:
            lab['vpi_sync_state'] = 'READY_FOR_WIN'

    # Unsampled (visual-only) drums with deterministic auto-tags
    unsampled_drums = []
    for d in source_drums_for_unsampled:
        dt_key = str(d.get('track_no') or '').strip().upper()
        if dt_key in all_sampled_set or dt_key in associated_track_nos:
            continue
        d_copy = dict(d)
        pk = str(d_copy.get('inb_prof') or '').strip().upper()
        auto_u = tag_code_for_unsampled_drum(unsampled_prof_map.get(pk))
        d_copy['auto_tag_code'] = d_copy.get('final_tag_code') or d_copy.get('tag_code') or auto_u['tag_code']
        d_copy['auto_process_desc'] = d_copy.get('final_process_desc') or d_copy.get('process_description') or auto_u['process_description']
        unsampled_drums.append(d_copy)

    # Drum Tagging Summary + Yard Bridge Status
    drum_tag_counts = defaultdict(int)
    final_coded_count = 0
    total_tag_drums = len(labs_list)
    for l in labs_list:
        t = l.get('effective_tag_code')
        if t:
            drum_tag_counts[t] += 1
        if l.get('coding_status') == 'FINAL CODED' or l.get('coded_in_win') == 1:
            final_coded_count += 1

    vpi_confirmed_count = sum(1 for d in drums_list if int(d.get('vpi_confirmed') or 0) == 1)
    pre_vpi_count = len(drums_list) - vpi_confirmed_count
    missed_inv_count = sum(1 for d in drums_list if str(d.get('win_sync_flag') or '').upper() == 'MISSED_IN_WIN')

    drum_tag_summary = {
        'total': total_tag_drums,
        'final_coded': final_coded_count,
        'is_all_final': (final_coded_count == total_tag_drums and total_tag_drums > 0),
        'tags': dict(drum_tag_counts),
        'count_landfill': count_landfill,
        'count_stu': count_stu,
        'count_area4': count_area4,
        'count_quarantine': count_quarantine,
        'count_warnings': count_warnings,
    }
    yard_summary = {
        'in_yard_count': len(drums_list),
        'vpi_confirmed_count': vpi_confirmed_count,
        'pre_vpi_count': pre_vpi_count,
        'missed_in_win_count': max(missed_in_win_samples, missed_inv_count),
        'is_off_vpi': len(drums_list) == 0,
        'manifest_first': manifest_first,
        'total_containers': max(len(drums_list), len(labs_list) + len(unsampled_drums)),
    }

    return render_template(
        'waste_acceptance.html',
        job_id=job_id,
        labs=labs_list,
        related_drums=drums_list,
        unsampled_drums=unsampled_drums,
        drum_tag_summary=drum_tag_summary,
        yard_summary=yard_summary,
        override_options=RECIPE_OVERRIDE_OPTIONS,
        print_mode=(request.args.get('print') == 'yard'),
        today_str=date.today().isoformat(),
        date_display=date.today().strftime('%m/%d/%Y'),
    )


@approvals_bp.route('/waste_acceptance/mark_coded', methods=['POST'])
def waste_acceptance_mark_coded():
    data = request.get_json() or {}
    lab_id = data.get('lab_id')
    coded = data.get('coded')  # 1 or 0

    if lab_id is None or coded is None:
        return jsonify({'error': 'Missing lab_id or coded state'}), 400

    coded_int = 1 if int(coded) else 0
    now_iso = datetime.now().isoformat()

    with closing(get_db_connection()) as conn:
        conn.execute('''
            UPDATE drum_lab_queue 
            SET coded_in_win = ?,
                coded_at = CASE WHEN ? = 1 THEN COALESCE(NULLIF(coded_at, ''), ?) ELSE '' END,
                win_sync_flag = CASE WHEN ? = 1 THEN '' ELSE win_sync_flag END
            WHERE id = ?
        ''', (coded_int, coded_int, now_iso, coded_int, lab_id))

        lab_row = conn.execute('SELECT job_id FROM drum_lab_queue WHERE id = ?', (lab_id,)).fetchone()
        job_id = lab_row['job_id'] if lab_row else None

        conn.commit()

        if job_id:
            from shared_state import socketio
            socketio.emit('drum_update', {'job_id': job_id})

    return jsonify({'success': True})


@approvals_bp.route('/api/waste_acceptance/sync_load', methods=['POST'])
def api_waste_acceptance_sync_load():
    """Unified partial-or-full Drum Coding & WIN Inventory Bridge commit endpoint."""
    data = request.get_json(silent=True) or {}
    job_id = str(data.get('job_id') or '').strip()
    if not job_id:
        return jsonify({'success': False, 'error': 'Missing Load Number (job_id)'}), 400

    items = data.get('items')
    if items is not None and not isinstance(items, list):
        return jsonify({'success': False, 'error': 'Invalid items payload'}), 400
    sync_unsampled = bool(data.get('sync_unsampled', True))
    close_if_complete = bool(data.get('close_if_complete', True))
    committed_by = str(data.get('committed_by') or 'Waste Acceptance').strip() or 'Waste Acceptance'

    with closing(get_db_connection()) as conn:
        result = apply_drum_coding_bridge(
            conn,
            job_id=job_id,
            items=items,
            sync_unsampled=sync_unsampled,
            close_if_complete=close_if_complete,
            committed_by=committed_by,
            legacy_tested_fallback=False,
        )
        conn.commit()

    try:
        from shared_state import socketio
        socketio.emit('drum_update', {'job_id': job_id, 'action': 'load_synced', 'load_closed': result['load_closed']})
    except Exception:
        pass

    return jsonify({'success': True, **result})


@approvals_bp.route('/waste_acceptance/finalize_load', methods=['POST'])
def waste_acceptance_finalize_load():
    job_id = request.form.get('job_id')
    if not job_id:
        return "Missing Load Number (job_id)", 400

    with closing(get_db_connection()) as conn:
        apply_drum_coding_bridge(
            conn,
            job_id=job_id,
            items=None,
            sync_unsampled=True,
            close_if_complete=True,
            committed_by='Waste Acceptance',
            legacy_tested_fallback=True,
        )
        conn.commit()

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
            p1_words = p1.extract_words()
            p1_checkmarks = [img for img in p1.images if 8 < img['width'] < 12 and 8 < img['height'] < 12]
            
            physical_state = "Solid"
            free_liquids = "No"
            ph_val = ""
            fp_val = ""
            
            for cm in p1_checkmarks:
                # 1. Physical State Checkbox (y-coordinate/top is roughly between 250 and 350)
                if 200 < cm['top'] < 360:
                    line_words = [w['text'] for w in p1_words if abs(w['top'] - cm['top']) < 8 and w['x0'] >= cm['x0'] - 2]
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
                    line_words_raw = [w for w in p1_words if abs(w['top'] - cm['top']) < 5 and w['x0'] >= cm['x0'] - 2 and w['x0'] < cm['x0'] + 60]
                    line_words_raw = sorted(line_words_raw, key=lambda x: x['x0'])
                    line_text = " ".join([w['text'] for w in line_words_raw])
                    m = re.search(r'(<=?\s*\d+(?:\.\d+)?|\d+(?:\.\d+)?\s*-\s*\d+(?:\.\d+)?|\d+\s*\(Neutral\)|>=?\s*\d+(?:\.\d+)?)', line_text)
                    if m:
                        ph_val = m.group(1)

                # 3. Flash Point Checkbox (top is roughly between 380 and 550, x is strictly in the Flash Point column)
                elif 380 < cm['top'] < 550 and cm['x0'] < 50:
                    line_words_raw = [w for w in p1_words if abs(w['top'] - cm['top']) < 5 and w['x0'] >= cm['x0'] - 2 and w['x0'] < cm['x0'] + 60]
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
                p2_words = p2.extract_words()
                p2_checkmarks = [img for img in p2.images if 8 < img['width'] < 12 and 8 < img['height'] < 12]
                for cm in p2_checkmarks:
                    line_words = sorted([w for w in p2_words if abs(w['top'] - cm['top']) < 8], key=lambda x: x['x0'])
                    line_text = " ".join([w['text'] for w in line_words]).lower()
                    if "cyanide" in line_text:
                        if cm['x0'] < 500:
                            cyanide = "Yes"
                    elif "sulfide" in line_text:
                        if cm['x0'] < 500:
                            sulfide = "Yes"
                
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
            color_word = next((w for w in p1_words if w['text'].strip().upper() == 'COLOR'), None)
            if color_word:
                cx0, cx1, cbottom = color_word['x0'] - 20, color_word['x1'] + 60, color_word['bottom']
                color_vals = [w for w in p1_words if cbottom < w['top'] < cbottom + 50 and cx0 <= w['x0'] <= cx1]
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
    elif status in ['IN REVIEW', 'UNDER_REVIEW']:
        status = 'UNDER REVIEW'
    treatment_recipe = request.form.get('treatment_recipe', '').strip()
    sample_procedures = request.form.get('sample_procedures', '').strip()
    verification_procedures = request.form.get('verification_procedures', '').strip()
    unloading_instructions = request.form.get('unloading_instructions', '').strip()
    special_instructions = request.form.get('special_instructions', '').strip()
    has_notes_revisions = 'notes_revisions' in request.form
    notes_revisions = request.form.get('notes_revisions', '').strip() if has_notes_revisions else None

    import time
    from database import get_excel_baseline_snapshot
    excel_mtime, xl_status_raw, xl_exp_date = get_excel_baseline_snapshot(profile_number, allow_blocking_load=False)
    now_epoch = time.time()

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
                    unloading_instructions = ?, special_instructions = ?,
                    notes_revisions = CASE WHEN ? = 1 THEN ? ELSE notes_revisions END,
                    last_synced_mtime = ?,
                    is_user_modified = 1, last_modified_date = CURRENT_TIMESTAMP, last_modified_epoch = ?,
                    last_excel_status = COALESCE(?, last_excel_status),
                    last_excel_exp_date = COALESCE(?, last_excel_exp_date)
                WHERE TRIM(UPPER(profile_number)) = ?
            ''', (generator, waste_description, win_code, voc_pct, 
                  special_handling, ph_range, physical_appearance, flash_point, 
                  expiration_date, epa_id, ldr_required, ldr_option, state_waste_code, 
                  federal_waste_code, dot_description, cyanide, sulfide, 
                  free_liquids, status, lab_number, color, treatment_recipe,
                  shipping_container_type, sample_procedures, verification_procedures,
                  unloading_instructions, special_instructions,
                  1 if has_notes_revisions else 0, notes_revisions,
                  excel_mtime, now_epoch,
                  xl_status_raw, xl_exp_date, profile_number))
        else:
            conn.execute('''
                INSERT INTO profiles (profile_number, generator, waste_description, win_code, voc_percentage, 
                                      special_handling, ph_range, physical_appearance, flash_point, expiration_date, 
                                      epa_id, status, ldr_required, ldr_option, state_waste_code, federal_waste_code, 
                                      dot_description, cyanide, sulfide, free_liquids, lab_number, color, treatment_recipe,
                                      shipping_container_type, sample_procedures, verification_procedures,
                                      unloading_instructions, special_instructions, notes_revisions, last_synced_mtime,
                                      is_user_modified, last_modified_date, last_modified_epoch,
                                      last_excel_status, last_excel_exp_date)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, CURRENT_TIMESTAMP, ?, ?, ?)
            ''', (profile_number, generator, waste_description, win_code, voc_pct, 
                  special_handling, ph_range, physical_appearance, flash_point, expiration_date, 
                  epa_id, status, ldr_required, ldr_option, state_waste_code, federal_waste_code, 
                  dot_description, cyanide, sulfide, free_liquids, lab_number, color, treatment_recipe,
                  shipping_container_type, sample_procedures, verification_procedures,
                  unloading_instructions, special_instructions, notes_revisions, excel_mtime, now_epoch,
                  xl_status_raw, xl_exp_date))
        # Sync expiration date to open Waste Acceptance Log entry if provided (preserve user-selected status)
        if expiration_date:
            conn.execute('''
                UPDATE waste_acceptance_log
                SET expiration_date = ?,
                    last_updated = CURRENT_TIMESTAMP
                WHERE TRIM(UPPER(profile_number)) = ?
                  AND COALESCE(is_archived, 0) = 0
            ''', (expiration_date, profile_number))

        # When a profile is explicitly set to ACTIVE, promote Approved (Pending LAS) WA log entries to Approved (Active) & archive
        if status == 'ACTIVE':
            from database import promote_pending_las_log_on_active
            promote_pending_las_log_on_active(conn, profile_number, expiration_date=expiration_date)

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

_AUTO_SYNC_LOCK = threading.Lock()
_AUTO_SYNC_LAST_TS = {}
_AUTO_SYNC_COOLDOWN_SECONDS = 15.0


@approvals_bp.route('/api/auto_sync_profiles', methods=['POST'])
def auto_sync_profiles():
    date_str = request.form.get('schedule_date')
    is_forced = str(request.form.get('force', '')).strip().lower() in ('1', 'true', 'yes')
    updates_made = False
    synced_count = 0
    
    import shared_state
    from database import ensure_profile_exists, _load_excel_dataframe, _is_unit_test_runtime
    
    # Rely on _load_excel_dataframe's mtime check so we only re-parse MASTERPROFILE.xlsx when it actually changed on disk
    excel_path = shared_state.get_master_excel_path()
    local_app_excel = os.path.join(shared_state.APP_DIR, 'MASTERPROFILE.xlsx')
    is_live = bool(excel_path and os.path.exists(excel_path) and os.path.abspath(excel_path) != os.path.abspath(local_app_excel))
    
    if date_str:
        is_test_rt = _is_unit_test_runtime()
        now_mono = time.monotonic()
        if not is_forced and not is_test_rt:
            last_ts = _AUTO_SYNC_LAST_TS.get(date_str)
            if last_ts is not None and (now_mono - last_ts) < _AUTO_SYNC_COOLDOWN_SECONDS:
                return jsonify({
                    'updated': False,
                    'synced_count': 0,
                    'excel_path': excel_path,
                    'is_live_onedrive': is_live,
                    'throttled': True
                })
            if not _AUTO_SYNC_LOCK.acquire(blocking=False):
                return jsonify({
                    'updated': False,
                    'synced_count': 0,
                    'excel_path': excel_path,
                    'is_live_onedrive': is_live,
                    'busy': True
                })
        else:
            _AUTO_SYNC_LOCK.acquire()

        try:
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

            # Pre-check which scheduled profiles need Excel sync BEFORE acquiring any SQLite write lock
            with closing(get_db_connection()) as conn:
                schedules = conn.execute('SELECT id, profile_number, voc_level, generator, routing_code FROM daily_schedule WHERE schedule_date = ?', (date_str,)).fetchall()
                distinct_profiles = {str(s['profile_number']).strip().upper() for s in schedules if s['profile_number'] and str(s['profile_number']).strip().upper() != 'BLCBPNONEB'}
                initial_rows = {}
                needs_excel_preload = False
                for prof_num in distinct_profiles:
                    p_row = conn.execute('''
                        SELECT voc_percentage, generator, win_code, status, expiration_date, last_synced_mtime 
                        FROM profiles 
                        WHERE TRIM(UPPER(profile_number)) = ?
                        ORDER BY COALESCE(is_user_modified, 0) DESC, rowid DESC LIMIT 1
                    ''', (prof_num,)).fetchone()
                    initial_rows[prof_num] = p_row
                    if not p_row or (excel_mtime and p_row['last_synced_mtime'] != excel_mtime):
                        needs_excel_preload = True

            # Parse MASTERPROFILE.xlsx outside any SQLite connection/transaction so DB writers never stall
            if needs_excel_preload and excel_path and os.path.exists(excel_path):
                try:
                    _load_excel_dataframe(excel_path)
                except Exception:
                    pass

            with closing(get_db_connection()) as conn:
                prof_cache = {}
                status_changed_profiles = set()
                needs_commit = False
                for prof_num in distinct_profiles:
                    prof_row = initial_rows.get(prof_num)
                    
                    if not prof_row or (excel_mtime and prof_row['last_synced_mtime'] != excel_mtime):
                        old_status = str(prof_row['status'] or '').strip().upper() if prof_row else ''
                        old_exp = str(prof_row['expiration_date'] or '').strip() if prof_row else ''
                        try:
                            ensure_profile_exists(
                                conn,
                                prof_num,
                                force_refresh=False,
                                commit=False,
                                allow_network_stat=is_forced,
                            )
                            needs_commit = True
                        except Exception:
                            pass
                        prof_row = conn.execute('''
                            SELECT voc_percentage, generator, win_code, status, expiration_date, last_synced_mtime 
                            FROM profiles 
                            WHERE TRIM(UPPER(profile_number)) = ?
                            ORDER BY COALESCE(is_user_modified, 0) DESC, rowid DESC LIMIT 1
                        ''', (prof_num,)).fetchone()
                        if prof_row and (
                            str(prof_row['status'] or '').strip().upper() != old_status
                            or str(prof_row['expiration_date'] or '').strip() != old_exp
                        ):
                            status_changed_profiles.add(prof_num)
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

                        # Only update daily_schedule IF normalized schedule display values actually changed
                        if new_voc != cur_voc or target_gen != cur_gen or target_win != cur_win:
                            conn.execute('''
                                UPDATE daily_schedule 
                                SET voc_level = ?, generator = ?, routing_code = ?
                                WHERE id = ?
                            ''', (new_voc, target_gen, target_win, s['id']))
                            updates_made = True
                            needs_commit = True
                            synced_count += 1
                        elif prof_num in status_changed_profiles:
                            updates_made = True
                            synced_count += 1
                            
                if needs_commit:
                    conn.commit()
                    
            _AUTO_SYNC_LAST_TS[date_str] = time.monotonic()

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
        finally:
            _AUTO_SYNC_LOCK.release()
            
    return jsonify({
        'updated': updates_made,
        'synced_count': synced_count,
        'excel_path': excel_path,
        'is_live_onedrive': is_live
    })

from shared_state import UPLOADS_DIR
UPLOAD_FOLDER = UPLOADS_DIR

def _postprocess_workspace_profile_dict(p_dict):
    from profile_services import normalize_profile_sulfide_choice
    is_user_mod = bool(p_dict.get('is_user_modified'))
    p_notes = p_dict.get('notes_revisions')
    w_notes = p_dict.get('wvi_notes_revisions')
    if is_user_mod and p_notes is not None:
        p_dict['notes_revisions'] = p_notes
    else:
        p_dict['notes_revisions'] = p_notes if (p_notes and str(p_notes).strip()) else (w_notes or '')

    if not is_user_mod and p_dict.get('wvi_filename'):
        p_dict['sulfide'] = normalize_profile_sulfide_choice(p_dict.get('wvi_sulfides')) or 'Not Specified'
    return p_dict


_WORKSPACE_PROFILE_SELECT = '''
    SELECT p.*, 
           w.verification_procedures AS wvi_verification_procedures, 
           w.sample_procedures AS wvi_sample_procedures, 
           w.unloading_instructions AS wvi_unloading_instructions, 
           w.notes_revisions AS wvi_notes_revisions, 
           w.treatment_information,
           w.color AS wvi_color,
           w.filename AS wvi_filename,
           w.sulfides AS wvi_sulfides,
           w.is_synced AS wvi_is_synced,
           w.file_mtime AS wvi_file_mtime
    FROM profiles p
    LEFT JOIN profile_wvi w ON w.rowid = (
        SELECT w2.rowid FROM profile_wvi w2
        WHERE TRIM(UPPER(w2.profile)) = TRIM(UPPER(p.profile_number))
        ORDER BY w2.rowid DESC
        LIMIT 1
    )
'''


@approvals_bp.route('/api/profile/search')
def api_profile_search():
    query = request.args.get('q', '').strip()
    if not query:
        return jsonify([])
        
    with closing(get_db_connection()) as conn:
        from database import enrich_profile_from_wvi, ensure_profile_exists, wvi_needs_refresh
        like_query = f"%{query}%"
        exact_query = query.upper()
        rows = conn.execute(f'''
            {_WORKSPACE_PROFILE_SELECT}
            WHERE (p.profile_number LIKE ? OR p.generator LIKE ? OR p.lab_number LIKE ? OR p.win_code LIKE ? OR p.epa_id LIKE ?) AND p.status != 'NOT FOUND'
            ORDER BY CASE WHEN TRIM(UPPER(p.profile_number)) = ? THEN 0 ELSE 1 END, p.profile_number ASC
            LIMIT 50
        ''', (like_query, like_query, like_query, like_query, like_query, exact_query)).fetchall()
        
        # If no direct match in SQLite and query looks like a profile number, attempt lazy-load from Master Excel
        if not rows and len(query) >= 3:
            try:
                lazy_row = ensure_profile_exists(conn, query.upper(), allow_network_stat=False)
                if lazy_row:
                    rows = conn.execute(f'''
                        {_WORKSPACE_PROFILE_SELECT}
                        WHERE TRIM(UPPER(p.profile_number)) = ?
                    ''', (exact_query,)).fetchall()
            except Exception:
                pass

        # On-demand WVI check/enrichment for exact & top search results so legacy/XLSX WVI updates appear immediately.
        # Non-exact prefix rows avoid synchronous SMB stat on I:\ so interactive search stays snappy (< 25 ms).
        if rows and len(query) >= 3:
            refreshed = False
            for idx_r, r in enumerate(rows):
                p_num = str(r['profile_number'] or '').strip().upper()
                is_exact = (p_num == exact_query)
                if idx_r >= 5 and not is_exact:
                    continue
                if is_exact:
                    needs_wvi = (not r['wvi_is_synced']) or wvi_needs_refresh(
                        p_num, r['wvi_filename'], r['wvi_file_mtime'], r['wvi_is_synced'],
                        allow_network_stat=True,
                    )
                else:
                    needs_wvi = wvi_needs_refresh(
                        p_num, r['wvi_filename'], r['wvi_file_mtime'], r['wvi_is_synced'],
                        allow_network_stat=False,
                    )
                if needs_wvi:
                    enrich_profile_from_wvi(conn, p_num, commit=False, allow_network_stat=is_exact)
                    refreshed = True
            if refreshed:
                conn.commit()
                rows = conn.execute(f'''
                    {_WORKSPACE_PROFILE_SELECT}
                    WHERE (p.profile_number LIKE ? OR p.generator LIKE ? OR p.lab_number LIKE ? OR p.win_code LIKE ? OR p.epa_id LIKE ?) AND p.status != 'NOT FOUND'
                    ORDER BY CASE WHEN TRIM(UPPER(p.profile_number)) = ? THEN 0 ELSE 1 END, p.profile_number ASC
                    LIMIT 50
                ''', (like_query, like_query, like_query, like_query, like_query, exact_query)).fetchall()
        
    return jsonify([_postprocess_workspace_profile_dict(dict(r)) for r in rows])

@approvals_bp.route('/api/profile/delete', methods=['POST'])
def api_profile_delete():
    from routes_admin import is_admin_authenticated
    if not is_admin_authenticated():
        return jsonify({'status': 'error', 'success': False, 'error': 'Admin authentication required.', 'login_url': '/admin/login'}), 401
    data = request.get_json(silent=True) or {}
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
    from stu_services import parse_drum_date_to_iso, resolve_drum_received_date

    with closing(get_db_connection()) as conn:
        # Unify active drum_inventory, permanent drum_receipt_history, and vpi_disposal_log
        # deduplicated by track_no so VPI weights, manual weights, and arrival dates persist forever.
        has_hist_tbl = bool(conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='drum_receipt_history'"
        ).fetchone())
        has_disp_tbl = bool(conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='vpi_disposal_log'"
        ).fetchone())

        has_hist_weight_src = False
        if has_hist_tbl:
            hist_cols = {r['name'] for r in conn.execute("PRAGMA table_info(drum_receipt_history)").fetchall()}
            has_hist_weight_src = ('weight_source' in hist_cols and 'processed_manually' in hist_cols)

        vpi_date_candidates = []
        inv_max_row = conn.execute('''
            SELECT MAX(import_date) FROM drum_inventory
            WHERE COALESCE(weight, 0) > 0
              AND UPPER(COALESCE(process_type, '')) NOT LIKE '%PUT%'
        ''').fetchone()
        if inv_max_row and inv_max_row[0]:
            iso_inv = parse_drum_date_to_iso(inv_max_row[0])
            if iso_inv:
                vpi_date_candidates.append(iso_inv)
        if has_hist_tbl:
            hist_max_q = (
                "SELECT MAX(last_vpi_date) FROM drum_receipt_history WHERE COALESCE(weight_lbs, 0) > 0 AND COALESCE(weight_source, '') != 'MANUAL'"
                if has_hist_weight_src else
                "SELECT MAX(last_vpi_date) FROM drum_receipt_history WHERE COALESCE(weight_lbs, 0) > 0"
            )
            hist_max_row = conn.execute(hist_max_q).fetchone()
            if hist_max_row and hist_max_row[0]:
                iso_hist = parse_drum_date_to_iso(hist_max_row[0])
                if iso_hist:
                    vpi_date_candidates.append(iso_hist)
        latest_vpi_date = max(vpi_date_candidates) if vpi_date_candidates else ''

        drums_by_track = {}

        def _ensure_drum_entry(track_key, real_track_no, manifest, job_id, rec_date, pt, ph_val, voc_val):
            entry = drums_by_track.get(track_key)
            if not entry:
                drums_by_track[track_key] = {
                    'real_track_no': real_track_no,
                    'manifest': manifest,
                    'job_id': job_id,
                    'weight_lbs': 0.0,
                    'weight_source': '',
                    'processed_manually': 0,
                    'in_latest_vpi': False,
                    'inv_pending_zero': False,
                    'received_date': rec_date,
                    'process_type': pt,
                    'ph': ph_val,
                    'voc_ppm': voc_val,
                }
                return drums_by_track[track_key]

            if real_track_no and not entry['real_track_no']:
                entry['real_track_no'] = real_track_no
            if manifest and (not entry['manifest'] or entry['manifest'] == '---'):
                entry['manifest'] = manifest
            if job_id and (not entry['job_id'] or entry['job_id'] == '---'):
                entry['job_id'] = job_id
            if rec_date and (not entry['received_date'] or rec_date < entry['received_date']):
                entry['received_date'] = rec_date
            if pt and (not entry['process_type'] or entry['process_type'] == 'PENDING SAMPLING'):
                entry['process_type'] = pt
            if ph_val is not None and (entry['ph'] is None or float(entry['ph'] or 0) == 0):
                entry['ph'] = ph_val
            if voc_val is not None and (entry['voc_ppm'] is None or float(entry['voc_ppm'] or 0) == 0):
                entry['voc_ppm'] = voc_val
            return entry

        # 1. Seed from disposed drums first (oldest layer)
        if has_disp_tbl:
            disp_rows = conn.execute('''
                SELECT id, track_no, manifest, job_id, weight_lbs, processed_date, process_type, voc_ppm
                FROM vpi_disposal_log
                WHERE TRIM(UPPER(inb_prof)) = ?
                  AND COALESCE(item_category, 'DRUM') = 'DRUM'
            ''', (clean_profile,)).fetchall()
            for r in disp_rows:
                real_tk = str(r['track_no'] or '').strip().upper()
                track_key = real_tk or f"__DISP_{r['id']}"
                rec_d = resolve_drum_received_date(None, r['job_id'], r['processed_date'])
                wt = float(r['weight_lbs'] or 0.0)
                entry = _ensure_drum_entry(
                    track_key,
                    real_tk,
                    str(r['manifest'] or '').strip().upper(),
                    str(r['job_id'] or '').strip(),
                    rec_d,
                    str(r['process_type'] or '').strip(),
                    None,
                    r['voc_ppm'],
                )
                if wt > 0:
                    entry['weight_lbs'] = wt
                    entry['weight_source'] = 'VPI'
                elif not entry['weight_source']:
                    entry['weight_source'] = 'PROCESSED_NO_WT'

        # 2. Layer permanent receipt history
        if has_hist_tbl:
            hist_select = (
                "track_no, manifest, job_id, weight_lbs, received_date, last_vpi_date, process_type, ph, voc_ppm, weight_source, processed_manually"
                if has_hist_weight_src else
                "track_no, manifest, job_id, weight_lbs, received_date, last_vpi_date, process_type, ph, voc_ppm, '' AS weight_source, 0 AS processed_manually"
            )
            hist_rows = conn.execute(f'''
                SELECT {hist_select}
                FROM drum_receipt_history
                WHERE TRIM(UPPER(inb_prof)) = ?
                  AND UPPER(COALESCE(process_type, '')) NOT LIKE '%PUT%'
            ''', (clean_profile,)).fetchall()
            for r in hist_rows:
                tk = str(r['track_no'] or '').strip().upper()
                if not tk:
                    continue
                rec_d = resolve_drum_received_date(r['last_vpi_date'], r['job_id'], r['received_date'])
                entry = _ensure_drum_entry(
                    tk,
                    tk,
                    str(r['manifest'] or '').strip().upper(),
                    str(r['job_id'] or '').strip(),
                    rec_d,
                    str(r['process_type'] or '').strip(),
                    r['ph'],
                    r['voc_ppm'],
                )
                wt = float(r['weight_lbs'] or 0.0)
                h_wsrc = str(r['weight_source'] or '').strip().upper()
                h_manual = int(r['processed_manually'] or 0)
                h_last_vpi = parse_drum_date_to_iso(r['last_vpi_date'])

                if h_wsrc == 'MANUAL' and wt > 0:
                    entry['weight_lbs'] = wt
                    entry['weight_source'] = 'MANUAL'
                    entry['processed_manually'] = 1
                elif h_manual == 1 and h_wsrc == 'PROCESSED_NO_WT':
                    entry['weight_lbs'] = 0.0
                    entry['weight_source'] = 'PROCESSED_NO_WT'
                    entry['processed_manually'] = 1
                elif wt > 0:
                    entry['weight_lbs'] = wt
                    entry['weight_source'] = h_wsrc or 'VPI'
                elif h_wsrc == 'PROCESSED_NO_WT' and float(entry['weight_lbs'] or 0.0) <= 0:
                    entry['weight_source'] = 'PROCESSED_NO_WT'

                if latest_vpi_date and h_last_vpi and h_last_vpi >= latest_vpi_date and wt > 0:
                    entry['in_latest_vpi'] = True

        # 3. Layer live active drum_inventory (most current weights & pipeline linkage)
        inv_rows = conn.execute('''
            SELECT id, track_no, manifest, job_id, weight, import_date, last_scan_date, process_type, ph, voc_ppm
            FROM drum_inventory
            WHERE TRIM(UPPER(inb_prof)) = ?
              AND UPPER(COALESCE(process_type, '')) NOT LIKE '%PUT%'
        ''', (clean_profile,)).fetchall()
        for r in inv_rows:
            real_tk = str(r['track_no'] or '').strip().upper()
            track_key = real_tk or f"__INV_{r['id']}"
            rec_d = resolve_drum_received_date(r['last_scan_date'], r['job_id'], r['import_date'])
            pt = str(r['process_type'] or '').strip()
            wt = float(r['weight'] or 0.0)
            imp_iso = parse_drum_date_to_iso(r['import_date'])

            entry = _ensure_drum_entry(
                track_key,
                real_tk,
                str(r['manifest'] or '').strip().upper(),
                str(r['job_id'] or '').strip(),
                rec_d,
                pt,
                r['ph'],
                r['voc_ppm'],
            )
            if not (entry['weight_source'] == 'MANUAL' and float(entry['weight_lbs'] or 0.0) > 0):
                if wt > 0:
                    entry['weight_lbs'] = wt
                    entry['weight_source'] = 'VPI'

            if wt <= 0 and pt.upper() in ('PENDING SAMPLING', 'UNCODED', 'TESTED'):
                entry['inv_pending_zero'] = True
            if latest_vpi_date and imp_iso and imp_iso >= latest_vpi_date and pt.upper() != 'PENDING SAMPLING':
                entry['in_latest_vpi'] = True

        # Aggregate per trailer shipment (grouped by manifest & job_id so one load never splits across upload dates)
        grouped_shipments = {}
        for tk, d in drums_by_track.items():
            man = d['manifest'] or ''
            job = d['job_id'] or ''
            g_key = (man or job or tk, job or man or tk)
            grp = grouped_shipments.setdefault(g_key, {
                'manifest': man or '---',
                'job_id': job or '---',
                'import_date': d['received_date'] or '',
                'weight': 0.0,
                'drum_count': 0,
                'process_types': [],
                'ph_vals': [],
                'voc_vals': [],
                'track_nos': set(),
                'weight_sources': set(),
                'processed_manually_any': False,
                'in_latest_vpi_any': False,
                'has_pending_zero_inv': False,
                'load_source': 'Drum',
            })
            grp['weight'] += float(d['weight_lbs'] or 0.0)
            grp['drum_count'] += 1
            if d['real_track_no']:
                grp['track_nos'].add(d['real_track_no'])
            if d['weight_source']:
                grp['weight_sources'].add(d['weight_source'])
            if d['processed_manually']:
                grp['processed_manually_any'] = True
            if d['in_latest_vpi']:
                grp['in_latest_vpi_any'] = True
            if d['inv_pending_zero']:
                grp['has_pending_zero_inv'] = True
            if d['received_date'] and (not grp['import_date'] or d['received_date'] < grp['import_date']):
                grp['import_date'] = d['received_date']
            if d['process_type']:
                grp['process_types'].append(d['process_type'])
            if d['ph'] is not None:
                try:
                    grp['ph_vals'].append(float(d['ph']))
                except (ValueError, TypeError):
                    pass
            if d['voc_ppm'] is not None:
                try:
                    grp['voc_vals'].append(float(d['voc_ppm']))
                except (ValueError, TypeError):
                    pass

        drum_loads = []
        for grp in grouped_shipments.values():
            pts = [p for p in grp['process_types'] if p != 'PENDING SAMPLING'] or grp['process_types']
            dom_pt = max(set(pts), key=pts.count) if pts else 'Containerized'
            rounded_wt = round(grp['weight'], 2)
            imp_date = grp['import_date'] or '---'

            if rounded_wt > 0:
                weight_status = 'manual' if 'MANUAL' in grp['weight_sources'] else 'vpi'
                processed_reason = ''
            else:
                if 'PROCESSED_NO_WT' in grp['weight_sources']:
                    weight_status = 'processed_no_wt'
                    processed_reason = 'manual' if grp['processed_manually_any'] else 'auto_vpi'
                elif (
                    latest_vpi_date
                    and imp_date != '---'
                    and imp_date < latest_vpi_date
                    and not grp['in_latest_vpi_any']
                ):
                    weight_status = 'processed_no_wt'
                    processed_reason = 'auto_vpi'
                else:
                    weight_status = 'pending_vpi'
                    processed_reason = ''

            drum_loads.append({
                'manifest': grp['manifest'],
                'job_id': grp['job_id'],
                'import_date': imp_date,
                'weight': rounded_wt,
                'drum_count': grp['drum_count'],
                'track_nos': sorted(grp['track_nos']),
                'has_pending_zero_inv': grp['has_pending_zero_inv'],
                'weight_status': weight_status,
                'processed_reason': processed_reason,
                'process_type': dom_pt,
                'ph': max(grp['ph_vals']) if grp['ph_vals'] else None,
                'voc_ppm': max(grp['voc_vals']) if grp['voc_vals'] else None,
                'load_source': 'Drum',
            })

        truck_loads = conn.execute('''
            SELECT 
                COALESCE(manifest_number, '---') AS manifest,
                COALESCE(truck_id, load_number, '---') AS job_id,
                COALESCE(date_received, time_in, '---') AS import_date,
                CASE
                    WHEN UPPER(COALESCE(test_status, '')) = 'WEIGHED IN' THEN 0.0
                    WHEN net_weight IS NOT NULL AND net_weight > 0 THEN
                        (CASE WHEN net_weight > 500 THEN net_weight ELSE net_weight * 2000.0 END)
                    WHEN gross_weight > 0 AND exit_weight > 0 AND gross_weight > exit_weight THEN
                        (gross_weight - exit_weight)
                    ELSE 0.0
                END AS weight,
                COALESCE(container_type, shipping_mode, 'Yellow Entry') AS process_type,
                measured_ph AS ph,
                measured_voc AS voc_ppm,
                'Yellow / Bulk' AS load_source
            FROM truck_logs
            WHERE TRIM(UPPER(profile_number)) = ?
              AND UPPER(COALESCE(test_status, '')) NOT IN ('REJECTED', 'VOID', 'VOIDED')
        ''', (clean_profile,)).fetchall()

        all_loads = drum_loads + [dict(l) for l in truck_loads]
        all_loads.sort(key=lambda x: str(x.get('import_date') or ''), reverse=True)

    return jsonify(all_loads)


@approvals_bp.route('/api/profile/<path:profile_number>/drum_shipment_update', methods=['POST'])
def api_profile_drum_shipment_update(profile_number):
    clean_profile = str(profile_number or '').strip().upper()
    if not clean_profile:
        return jsonify({'success': False, 'error': 'Profile number is required.'}), 400

    data = request.get_json(silent=True) or {}
    action = str(data.get('action') or '').strip().lower()
    if action not in ('set_weight', 'mark_processed_no_wt', 'reset_pending'):
        return jsonify({'success': False, 'error': 'Invalid action specified.'}), 400

    raw_tracks = data.get('track_nos') or []
    req_tracks = [str(t).strip().upper() for t in raw_tracks if t and str(t).strip()]
    req_manifest = str(data.get('manifest') or '').strip().upper()
    req_job_id = str(data.get('job_id') or '').strip()
    if req_manifest in ('---', 'NONE', 'NULL'):
        req_manifest = ''
    if req_job_id.upper() in ('---', 'NONE', 'NULL'):
        req_job_id = ''

    total_wt = 0.0
    if action == 'set_weight':
        try:
            total_wt = round(float(data.get('weight_lbs')), 2)
        except (ValueError, TypeError):
            return jsonify({'success': False, 'error': 'Please enter a valid numeric weight in lbs.'}), 400
        if not (0 < total_wt <= 200000):
            return jsonify({'success': False, 'error': 'Weight must be greater than 0 and at most 200,000 lbs.'}), 400

    if action == 'mark_processed_no_wt':
        clear_from_inv = bool(data.get('clear_from_inventory', True))
    elif action == 'set_weight':
        clear_from_inv = bool(data.get('clear_from_inventory', False))
    else:
        clear_from_inv = False

    from datetime import datetime as _dt
    from stu_services import resolve_drum_received_date, upsert_drum_receipt_history

    with closing(get_db_connection()) as conn:
        has_hist_tbl = bool(conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='drum_receipt_history'"
        ).fetchone())
        if not has_hist_tbl:
            return jsonify({'success': False, 'error': 'drum_receipt_history table is not initialized.'}), 500

        has_disp_tbl = bool(conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='vpi_disposal_log'"
        ).fetchone())

        matched_tracks = []
        seen_tracks = set()

        def _collect_track(tk):
            t_up = str(tk or '').strip().upper()
            if t_up and t_up not in seen_tracks:
                seen_tracks.add(t_up)
                matched_tracks.append(t_up)

        if req_tracks:
            placeholders = ','.join(['?'] * len(req_tracks))
            for r in conn.execute(
                f"SELECT track_no FROM drum_receipt_history WHERE TRIM(UPPER(inb_prof)) = ? AND TRIM(UPPER(track_no)) IN ({placeholders})",
                [clean_profile] + req_tracks,
            ).fetchall():
                _collect_track(r['track_no'])
            for r in conn.execute(
                f"SELECT track_no FROM drum_inventory WHERE TRIM(UPPER(inb_prof)) = ? AND TRIM(UPPER(track_no)) IN ({placeholders}) AND UPPER(COALESCE(process_type, '')) NOT LIKE '%PUT%'",
                [clean_profile] + req_tracks,
            ).fetchall():
                _collect_track(r['track_no'])
            if has_disp_tbl:
                for r in conn.execute(
                    f"SELECT track_no FROM vpi_disposal_log WHERE TRIM(UPPER(inb_prof)) = ? AND TRIM(UPPER(track_no)) IN ({placeholders}) AND COALESCE(item_category, 'DRUM') = 'DRUM'",
                    [clean_profile] + req_tracks,
                ).fetchall():
                    _collect_track(r['track_no'])
        elif req_manifest or req_job_id:
            where_parts = ["TRIM(UPPER(inb_prof)) = ?"]
            params_q = [clean_profile]
            if req_manifest:
                where_parts.append("TRIM(UPPER(COALESCE(manifest, ''))) = ?")
                params_q.append(req_manifest)
            if req_job_id:
                where_parts.append("TRIM(COALESCE(job_id, '')) = ?")
                params_q.append(req_job_id)
            where_sql = " AND ".join(where_parts)

            for r in conn.execute(
                f"SELECT track_no FROM drum_receipt_history WHERE {where_sql}", params_q
            ).fetchall():
                _collect_track(r['track_no'])
            for r in conn.execute(
                f"SELECT track_no FROM drum_inventory WHERE {where_sql} AND UPPER(COALESCE(process_type, '')) NOT LIKE '%PUT%'",
                params_q,
            ).fetchall():
                _collect_track(r['track_no'])
            if has_disp_tbl:
                for r in conn.execute(
                    f"SELECT track_no FROM vpi_disposal_log WHERE {where_sql} AND COALESCE(item_category, 'DRUM') = 'DRUM'",
                    params_q,
                ).fetchall():
                    _collect_track(r['track_no'])

        if not matched_tracks:
            return jsonify({'success': False, 'error': 'No matching drum shipment records found for this profile.'}), 404

        matched_tracks.sort()
        ph_sql = ','.join(['?'] * len(matched_tracks))

        existing_hist_tracks = {
            str(r['track_no']).strip().upper()
            for r in conn.execute(
                f"SELECT track_no FROM drum_receipt_history WHERE TRIM(UPPER(track_no)) IN ({ph_sql})",
                matched_tracks,
            ).fetchall()
        }
        missing_tracks = [t for t in matched_tracks if t not in existing_hist_tracks]
        if missing_tracks:
            seed_rows = []
            m_ph = ','.join(['?'] * len(missing_tracks))
            for ir in conn.execute(
                f"""SELECT track_no, inb_prof, raw_profile, display_profile, manifest, manifest_line,
                           job_id, weight, import_date, last_scan_date, process_type, ph, voc_ppm,
                           status, container_size, is_inter
                    FROM drum_inventory
                    WHERE TRIM(UPPER(inb_prof)) = ? AND TRIM(UPPER(track_no)) IN ({m_ph})
                      AND UPPER(COALESCE(process_type, '')) NOT LIKE '%PUT%'""",
                [clean_profile] + missing_tracks,
            ).fetchall():
                rec_d = resolve_drum_received_date(ir['last_scan_date'], ir['job_id'], ir['import_date'])
                wt_i = float(ir['weight'] or 0.0)
                seed_rows.append({
                    'track_no': ir['track_no'],
                    'inb_prof': ir['inb_prof'],
                    'raw_profile': ir['raw_profile'],
                    'display_profile': ir['display_profile'],
                    'manifest': ir['manifest'],
                    'manifest_line': ir['manifest_line'],
                    'job_id': ir['job_id'],
                    'weight_lbs': wt_i,
                    'weight_source': 'VPI' if wt_i > 0 else '',
                    'received_date': rec_d,
                    'last_vpi_date': ir['import_date'] if wt_i > 0 else '',
                    'process_type': ir['process_type'],
                    'ph': ir['ph'],
                    'voc_ppm': ir['voc_ppm'],
                    'status': ir['status'],
                    'container_size': ir['container_size'],
                    'is_inter': ir['is_inter'],
                })
            if has_disp_tbl:
                for vr in conn.execute(
                    f"""SELECT track_no, inb_prof, manifest, job_id, process_type, weight_lbs, voc_ppm, processed_date
                        FROM vpi_disposal_log
                        WHERE TRIM(UPPER(inb_prof)) = ? AND TRIM(UPPER(track_no)) IN ({m_ph})
                          AND COALESCE(item_category, 'DRUM') = 'DRUM'""",
                    [clean_profile] + missing_tracks,
                ).fetchall():
                    rec_d = resolve_drum_received_date(None, vr['job_id'], vr['processed_date'])
                    wt_v = float(vr['weight_lbs'] or 0.0)
                    seed_rows.append({
                        'track_no': vr['track_no'],
                        'inb_prof': vr['inb_prof'],
                        'manifest': vr['manifest'],
                        'job_id': vr['job_id'],
                        'process_type': vr['process_type'],
                        'weight_lbs': wt_v,
                        'weight_source': 'VPI' if wt_v > 0 else 'PROCESSED_NO_WT',
                        'voc_ppm': vr['voc_ppm'],
                        'received_date': rec_d,
                        'last_vpi_date': vr['processed_date'],
                        'status': 'DISPOSED',
                    })
            if seed_rows:
                upsert_drum_receipt_history(conn, seed_rows)

        now_iso = _dt.now().isoformat()
        if action == 'set_weight':
            n_tracks = len(matched_tracks)
            if n_tracks == 1:
                per_track_weights = [total_wt]
            else:
                base_wt = round(total_wt / n_tracks, 2)
                last_wt = round(total_wt - base_wt * (n_tracks - 1), 2)
                if last_wt <= 0:
                    per_track_weights = [total_wt] + [0.0] * (n_tracks - 1)
                else:
                    per_track_weights = [base_wt] * (n_tracks - 1) + [last_wt]

            for tk, w_val in zip(matched_tracks, per_track_weights):
                if clear_from_inv:
                    conn.execute("""
                        UPDATE drum_receipt_history
                        SET weight_lbs = ?,
                            weight_source = 'MANUAL',
                            processed_manually = 1,
                            status = 'DISPOSED',
                            updated_at = ?
                        WHERE TRIM(UPPER(track_no)) = ? AND TRIM(UPPER(inb_prof)) = ?
                    """, (w_val, now_iso, tk, clean_profile))
                else:
                    conn.execute("""
                        UPDATE drum_receipt_history
                        SET weight_lbs = ?,
                            weight_source = 'MANUAL',
                            processed_manually = 1,
                            updated_at = ?
                        WHERE TRIM(UPPER(track_no)) = ? AND TRIM(UPPER(inb_prof)) = ?
                    """, (w_val, now_iso, tk, clean_profile))
        elif action == 'mark_processed_no_wt':
            conn.execute(f"""
                UPDATE drum_receipt_history
                SET weight_lbs = 0.0,
                    weight_source = 'PROCESSED_NO_WT',
                    processed_manually = 1,
                    status = 'DISPOSED',
                    updated_at = ?
                WHERE TRIM(UPPER(track_no)) IN ({ph_sql}) AND TRIM(UPPER(inb_prof)) = ?
            """, [now_iso] + matched_tracks + [clean_profile])
        else:
            conn.execute(f"""
                UPDATE drum_receipt_history
                SET weight_lbs = 0.0,
                    weight_source = '',
                    processed_manually = 0,
                    status = 'PLANT RECEIVED',
                    updated_at = ?
                WHERE TRIM(UPPER(track_no)) IN ({ph_sql}) AND TRIM(UPPER(inb_prof)) = ?
            """, [now_iso] + matched_tracks + [clean_profile])

        cleared_cnt = 0
        if clear_from_inv and action in ('set_weight', 'mark_processed_no_wt'):
            cur_del = conn.execute(f"""
                DELETE FROM drum_inventory
                WHERE TRIM(UPPER(inb_prof)) = ?
                  AND TRIM(UPPER(track_no)) IN ({ph_sql})
                  AND COALESCE(weight, 0) <= 0
                  AND UPPER(COALESCE(process_type, '')) IN ('PENDING SAMPLING', 'UNCODED', 'TESTED')
            """, [clean_profile] + matched_tracks)
            cleared_cnt = cur_del.rowcount if cur_del.rowcount is not None and cur_del.rowcount >= 0 else 0

        conn.commit()

    return jsonify({
        'success': True,
        'updated_tracks': len(matched_tracks),
        'cleared_inventory_rows': cleared_cnt,
        'action': action,
    })
@approvals_bp.route('/api/profile/<path:profile_number>/drum_history')
def api_profile_drum_history(profile_number):
    profile_clean = str(profile_number).strip().upper()
    with closing(get_db_connection()) as conn:
        has_hist_tbl = bool(conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='drum_receipt_history'"
        ).fetchone())
        if has_hist_tbl:
            drums = conn.execute('''
                SELECT q.drum_id, q.job_id, q.manifest, q.tests_required, q.status,
                       COALESCE(NULLIF(MAX(h.received_date), ''), MAX(i.import_date)) AS import_date
                FROM drum_lab_queue q
                LEFT JOIN drum_inventory i ON TRIM(UPPER(q.drum_id)) = TRIM(UPPER(i.track_no))
                LEFT JOIN drum_receipt_history h ON TRIM(UPPER(q.drum_id)) = TRIM(UPPER(h.track_no))
                WHERE TRIM(UPPER(q.profile)) = ?
                GROUP BY q.id
                ORDER BY import_date DESC, q.id DESC
            ''', (profile_clean,)).fetchall()
        else:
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
            
        joined = conn.execute(f'''
            {_WORKSPACE_PROFILE_SELECT}
            WHERE TRIM(UPPER(p.profile_number)) = ?
        ''', (profile_clean,)).fetchone()
            
    return jsonify(_postprocess_workspace_profile_dict(dict(joined or row)))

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


@approvals_bp.route('/api/master_profile/sync_wvi_folder', methods=['POST'])
def api_sync_wvi_folder():
    try:
        from database import sync_all_wvi_files_from_folder
        with closing(get_db_connection()) as conn:
            result = sync_all_wvi_files_from_folder(conn)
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
    sort_key = request.args.get('sort', 'latest_added').strip().lower()
    sort_dir = request.args.get('dir', 'desc').strip().lower()

    valid_sorts = {
        'profile_number': 'p.profile_number',
        'generator': 'p.generator',
        'waste_description': 'p.waste_description',
        'win_code': 'p.win_code',
        'status': 'p.status',
        'expiration_date': 'p.expiration_date',
        'last_modified_date': 'p.last_modified_date',
        'latest_added': 'p.rowid',
        'rowid': 'p.rowid',
        'epa_id': 'p.epa_id',
        'lab_number': 'p.lab_number',
        'shipping_container_type': 'p.shipping_container_type'
    }
    order_col = valid_sorts.get(sort_key, 'p.rowid')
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
        elif status_filter == 'UNDER REVIEW':
            where_clauses.append("UPPER(TRIM(p.status)) IN ('UNDER REVIEW', 'IN REVIEW')")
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
                SUM(CASE WHEN UPPER(TRIM(status)) IN ('UNDER REVIEW', 'IN REVIEW') THEN 1 ELSE 0 END) AS under_review,
                SUM(CASE WHEN UPPER(TRIM(status)) IN ('EXPIRED', 'EXP') THEN 1 ELSE 0 END) AS expired,
                SUM(CASE WHEN COALESCE(is_user_modified, 0) = 1 THEN 1 ELSE 0 END) AS hub_managed
            FROM profiles
            WHERE status != 'NOT FOUND'
        ''').fetchone()

        kpis = {
            'total': kpi_row['total'] if kpi_row else 0,
            'active': kpi_row['active'] if kpi_row else 0,
            'pending_las': kpi_row['pending_las'] if kpi_row else 0,
            'under_review': kpi_row['under_review'] if kpi_row else 0,
            'expired': kpi_row['expired'] if kpi_row else 0,
            'hub_managed': kpi_row['hub_managed'] if kpi_row else 0
        }

        count_sql = f"SELECT COUNT(*) FROM profiles p WHERE {where_sql}"
        total_matches = conn.execute(count_sql, params).fetchone()[0]

        offset = (page - 1) * page_size
        query_sql = f'''
            {_WORKSPACE_PROFILE_SELECT}
            WHERE {where_sql}
            ORDER BY {order_col} {order_direction}
            LIMIT ? OFFSET ?
        '''
        rows = conn.execute(query_sql, params + [page_size, offset]).fetchall()

        profiles_list = []
        for r in rows:
            p_dict = _postprocess_workspace_profile_dict(dict(r))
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

_ALLOWED_PROFILE_UPLOAD_EXTS = {
    '.pdf', '.png', '.jpg', '.jpeg', '.gif', '.webp',
    '.xlsx', '.xls', '.csv', '.doc', '.docx', '.txt', '.rtf', '.msg', '.eml',
}
_SAFE_INLINE_SERVE_EXTS = {'.pdf', '.png', '.jpg', '.jpeg', '.gif', '.webp'}


@approvals_bp.route('/api/profile/<path:profile_number>/upload', methods=['POST'])
def api_profile_upload(profile_number):
    if 'file' not in request.files:
        return jsonify({'error': 'No file part'}), 400
    
    files = request.files.getlist('file')
    if not files or all(file.filename == '' for file in files):
        return jsonify({'error': 'No selected files'}), 400

    for file in files:
        if file and file.filename != '':
            ext = os.path.splitext(file.filename)[1].lower()
            if ext not in _ALLOWED_PROFILE_UPLOAD_EXTS:
                return jsonify({'error': f"Unsupported file type '{ext}'. Upload PDF, image, Office, or text files."}), 400
        
    uploaded_files = []
    with closing(get_db_connection()) as conn:
        for file in files:
            if file and file.filename != '':
                import time
                filename = secure_filename(file.filename)
                if not filename:
                    continue
                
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

                conn.execute('''
                    INSERT INTO profile_attachments (profile_number, filename, file_path)
                    VALUES (?, ?, ?)
                ''', (profile_number, filename, relative_path))
                uploaded_files.append((filename, file_path, relative_path))
        conn.commit()

    # Copy uploaded files to network I: drive asynchronously AFTER committing & closing SQLite lock
    if uploaded_files:
        def _async_backup_uploads(files_to_copy):
            import shutil, time as _t
            i_dirs = [
                r"I:\Buttonwillow\LAB\Operations App\uploads",
                r"I:\Buttonwillow\LAB\Operations App\uploads_backup",
            ]
            try:
                if os.path.exists(r"I:\\") or os.path.exists(r"I:\Buttonwillow"):
                    for _fn, src_fp, rel_fp in files_to_copy:
                        for i_dir in i_dirs:
                            net_dest = os.path.join(i_dir, rel_fp)
                            os.makedirs(os.path.dirname(net_dest), exist_ok=True)
                            for _attempt in range(3):
                                try:
                                    shutil.copy2(src_fp, net_dest)
                                    break
                                except Exception:
                                    _t.sleep(0.3)
            except Exception as net_e:
                print(f"Real-time network upload backup warning: {net_e}")

        import threading
        threading.Thread(target=_async_backup_uploads, args=(uploaded_files,), daemon=True).start()

    return jsonify({'success': True, 'filenames': [f[0] for f in uploaded_files]})

@approvals_bp.route('/api/profile/attachment/<int:attachment_id>/delete', methods=['POST'])
def api_delete_attachment(attachment_id):
    from routes_admin import is_admin_authenticated
    if not is_admin_authenticated():
        return jsonify({'status': 'error', 'success': False, 'error': 'Admin authentication required.', 'login_url': '/admin/login'}), 401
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
                
        # Also remove from both network upload copies if mounted
        for net_dir in (
            os.environ.get("I_DRIVE_UPLOADS_DIR", r"I:\Buttonwillow\LAB\Operations App\uploads"),
            r"I:\Buttonwillow\LAB\Operations App\uploads_backup",
        ):
            try:
                net_full = os.path.abspath(os.path.join(net_dir, file_path))
                if os.path.commonpath([os.path.abspath(net_dir), net_full]) == os.path.abspath(net_dir) and os.path.exists(net_full):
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

def _parse_optional_nonneg_voc(raw_val, field_label):
    if raw_val is None or str(raw_val).strip() == '':
        return None, None
    try:
        parsed = float(raw_val)
    except (ValueError, TypeError):
        return None, f'Invalid {field_label} reading.'
    if parsed < 0:
        return None, f'{field_label} reading cannot be negative.'
    return parsed, None


@approvals_bp.route('/api/profile/<path:profile_number>/voc_analyzer', methods=['GET', 'POST'])
def api_profile_voc_analyzer(profile_number):
    profile_clean = str(profile_number).strip().upper()
    with closing(get_db_connection()) as conn:
        if request.method == 'POST':
            data = request.json or request.form
            cp1_number = str(data.get('cp1_number', '')).strip().upper()

            voc_val, voc_err = _parse_optional_nonneg_voc(data.get('voc_analyzer_value'), 'Analyzer VOC')
            if voc_err:
                return jsonify({'error': voc_err}), 400

            gc_val, gc_err = _parse_optional_nonneg_voc(data.get('gc_voc_value'), 'GC VOC')
            if gc_err:
                return jsonify({'error': gc_err}), 400

            if voc_val is None and gc_val is None:
                return jsonify({'error': 'Enter at least one valid VOC reading (Analyzer VOC or GC VOC).'}), 400

            orig_voc = data.get('original_voc_value')
            try:
                orig_voc = float(orig_voc) if (orig_voc is not None and str(orig_voc).strip() != '') else None
            except (ValueError, TypeError):
                orig_voc = None

            tested_by = str(data.get('tested_by', '') or '').strip()
            notes = str(data.get('notes', '') or '').strip()

            cur = conn.execute('''
                INSERT INTO voc_analyzer_logs (
                    profile_number, cp1_number, voc_analyzer_value, gc_voc_value, original_voc_value, tested_by, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ''', (profile_clean, cp1_number, voc_val, gc_val, orig_voc, tested_by, notes))
            conn.commit()
            return jsonify({'success': True, 'id': cur.lastrowid})

        else:
            logs = conn.execute('''
                SELECT id, cp1_number, voc_analyzer_value, gc_voc_value, original_voc_value, tested_by, test_date, notes
                FROM voc_analyzer_logs
                WHERE TRIM(UPPER(profile_number)) = ?
                ORDER BY test_date DESC, id DESC
            ''', (profile_clean,)).fetchall()
            return jsonify([dict(l) for l in logs])


@approvals_bp.route('/api/profile/voc_analyzer/<int:log_id>', methods=['PUT', 'DELETE'])
def api_profile_voc_analyzer_item(log_id):
    with closing(get_db_connection()) as conn:
        existing = conn.execute('SELECT * FROM voc_analyzer_logs WHERE id = ?', (log_id,)).fetchone()
        if not existing:
            return jsonify({'error': 'VOC log entry not found'}), 404

        if request.method == 'DELETE':
            from routes_admin import is_admin_authenticated
            if not is_admin_authenticated():
                return jsonify({
                    'status': 'error',
                    'success': False,
                    'error': 'Admin authentication required.',
                    'login_url': '/admin/login',
                }), 401
            conn.execute('DELETE FROM voc_analyzer_logs WHERE id = ?', (log_id,))
            conn.commit()
            return jsonify({'success': True})

        data = request.json or request.form
        cp1_number = str(data.get('cp1_number', existing['cp1_number'] or '')).strip().upper()
        if not cp1_number:
            return jsonify({'error': 'CP1 Lab Number is required.'}), 400

        voc_val, voc_err = _parse_optional_nonneg_voc(data.get('voc_analyzer_value'), 'Analyzer VOC')
        if voc_err:
            return jsonify({'error': voc_err}), 400

        gc_val, gc_err = _parse_optional_nonneg_voc(data.get('gc_voc_value'), 'GC VOC')
        if gc_err:
            return jsonify({'error': gc_err}), 400

        if voc_val is None and gc_val is None:
            return jsonify({'error': 'Enter at least one valid VOC reading (Analyzer VOC or GC VOC).'}), 400

        notes = str(data.get('notes', '') or '').strip()
        conn.execute('''
            UPDATE voc_analyzer_logs
            SET cp1_number = ?, voc_analyzer_value = ?, gc_voc_value = ?, notes = ?
            WHERE id = ?
        ''', (cp1_number, voc_val, gc_val, notes, log_id))
        conn.commit()
        return jsonify({'success': True, 'id': log_id})


from profile_services import calculate_sulfide_summary_stats, REACTIVE_SULFIDE_TRIGGER_PPM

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
            if tot_num >= REACTIVE_SULFIDE_TRIGGER_PPM and react_num is None:
                return jsonify({
                    'error': f'Total Sulfide is {int(REACTIVE_SULFIDE_TRIGGER_PPM)} mg/kg or higher. Reactive Sulfide (mg/kg) is required.'
                }), 400
            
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
            from routes_admin import is_admin_authenticated
            if not is_admin_authenticated():
                return jsonify({'status': 'error', 'success': False, 'error': 'Admin authentication required.', 'login_url': '/admin/login'}), 401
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
            if tot_num is not None and float(tot_num) >= REACTIVE_SULFIDE_TRIGGER_PPM and react_num is None:
                return jsonify({
                    'error': f'Total Sulfide is {int(REACTIVE_SULFIDE_TRIGGER_PPM)} mg/kg or higher. Reactive Sulfide (mg/kg) is required.'
                }), 400
            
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

_I_DRIVE_REACH_CACHE = {'ts': 0.0, 'ok': False}


def _is_i_drive_uploads_reachable():
    import time as _t
    now_m = _t.monotonic()
    if now_m - _I_DRIVE_REACH_CACHE['ts'] < 60.0:
        return _I_DRIVE_REACH_CACHE['ok']
    ok = os.path.exists(r"I:\\") or os.path.exists(r"I:\Buttonwillow")
    _I_DRIVE_REACH_CACHE['ts'] = now_m
    _I_DRIVE_REACH_CACHE['ok'] = ok
    return ok


@approvals_bp.route('/uploads/profiles/<path:filename>')
def serve_profile_upload(filename):
    clean_fn = str(filename or '').replace('\\', '/').strip('/')
    if not clean_fn or ':' in clean_fn or '..' in clean_fn.split('/'):
        return jsonify({'error': 'Invalid filename path'}), 400
    basename = os.path.basename(clean_fn)
    if not basename or ':' in basename or basename in ('.', '..'):
        return jsonify({'error': 'Invalid filename path'}), 400

    # Block serving sensitive application/database files even if placed in upload roots
    lower_base = basename.lower()
    if lower_base.endswith(('.db', '.db-wal', '.db-shm', '.key', '.py', '.bat', '.ps1', '.env')) or lower_base in ('app_config.json', '.secret_key'):
        return jsonify({'error': 'Access denied'}), 403
    
    # Candidate (root_dir, target_path) pairs in priority order — NEVER include Operations App root!
    i_drive_primary = os.environ.get("I_DRIVE_UPLOADS_DIR", r"I:\Buttonwillow\LAB\Operations App\uploads")
    i_drive_backup = r"I:\Buttonwillow\LAB\Operations App\uploads_backup"
    wvi_base = os.environ.get("WVI_DIR", r"I:\Buttonwillow\WAP\WVI")
    
    from shared_state import UPLOADS_DIR, APP_DIR
    local_dir = UPLOADS_DIR
    fallback_local = os.path.join(APP_DIR, 'uploads', 'profiles')

    cur_yr = date.today().year
    wvi_year_dirs = [os.path.join(wvi_base, f"{yr} WVI") for yr in range(cur_yr + 1, 2022, -1)]

    candidate_pairs = [
        (local_dir, os.path.join(local_dir, clean_fn)),
        (fallback_local, os.path.join(fallback_local, clean_fn)),
        (local_dir, os.path.join(local_dir, basename)),
        (fallback_local, os.path.join(fallback_local, basename)),
    ]
    if _is_i_drive_uploads_reachable():
        candidate_pairs.extend([
            (i_drive_primary, os.path.join(i_drive_primary, clean_fn)),
            (i_drive_backup, os.path.join(i_drive_backup, clean_fn)),
            (i_drive_primary, os.path.join(i_drive_primary, basename)),
            (i_drive_backup, os.path.join(i_drive_backup, basename)),
            (wvi_base, os.path.join(wvi_base, basename)),
        ] + [(yd, os.path.join(yd, basename)) for yd in wvi_year_dirs])

    for root_dir, raw_path in candidate_pairs:
        try:
            abs_root = os.path.abspath(root_dir)
            abs_path = os.path.abspath(raw_path)
            if os.path.commonpath([abs_root, abs_path]) != abs_root:
                continue
        except ValueError:
            continue
        if os.path.exists(abs_path) and os.path.isfile(abs_path):
            ext = os.path.splitext(abs_path)[1].lower()
            inline_safe = ext in _SAFE_INLINE_SERVE_EXTS
            return send_file(abs_path, as_attachment=not inline_safe, download_name=basename)

    return jsonify({'error': f'Attachment file {basename} not found on I: drive or local server.'}), 404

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

        # Find the profile details (SQLite-first, refresh asynchronously if already cached)
        profile = conn.execute('SELECT win_code FROM profiles WHERE TRIM(UPPER(profile_number)) = TRIM(UPPER(?))', (profile_number,)).fetchone()
        if not profile:
            from database import ensure_profile_exists
            ensure_profile_exists(conn, profile_number, allow_network_stat=False)
            profile = conn.execute('SELECT win_code FROM profiles WHERE TRIM(UPPER(profile_number)) = TRIM(UPPER(?))', (profile_number,)).fetchone()
        else:
            from routes_receiving import _schedule_bg_profile_refresh
            _schedule_bg_profile_refresh(str(profile_number or '').strip().upper())
        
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
            LEFT JOIN profiles p ON p.rowid = (
                SELECT p2.rowid FROM profiles p2
                WHERE TRIM(UPPER(p2.profile_number)) = TRIM(UPPER(w.profile_number))
                ORDER BY COALESCE(p2.is_user_modified, 0) DESC, p2.rowid DESC
                LIMIT 1
            )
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
        now_epoch = time.time()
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
                        last_updated = CURRENT_TIMESTAMP,
                        status_updated_at = CURRENT_TIMESTAMP,
                        status_updated_epoch = ?
                    WHERE id = ?
                ''', (now_epoch, existing['id']))
                conn.commit()
                return jsonify({'success': True})
            else:
                return jsonify({'error': f"Profile {profile_number} is already active in the review log."}), 400
        
        try:
            conn.execute('''
                INSERT INTO waste_acceptance_log (
                    profile_number, status, assigned_to, notes, date_added,
                    status_updated_at, status_updated_epoch
                )
                VALUES (?, 'Needs Review', '', '', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, ?)
            ''', (profile_number, now_epoch))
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
            now_epoch = time.time()
            status_changed = status is not None
            has_status_or_exp_edit = bool(status_changed or (expiration_date is not None and str(expiration_date).strip() != ''))

            # Resolve prof_key and Excel baseline BEFORE starting any SQLite write transaction
            prof_key = str(profile_number or '').strip().upper()
            if not prof_key:
                row_prof = conn.execute('SELECT profile_number FROM waste_acceptance_log WHERE id = ?', (log_id,)).fetchone()
                prof_key = str(row_prof['profile_number'] if row_prof else '').strip().upper()

            if prof_key and has_status_or_exp_edit:
                from database import get_excel_baseline_snapshot
                excel_mtime, xl_status_raw, xl_exp_date = get_excel_baseline_snapshot(prof_key, allow_blocking_load=False)
            else:
                excel_mtime, xl_status_raw, xl_exp_date = None, None, None

            conn.execute('''
                UPDATE waste_acceptance_log 
                SET status = COALESCE(?, status),
                    assigned_to = COALESCE(?, assigned_to),
                    notes = COALESCE(?, notes),
                    generator_requestor = COALESCE(?, generator_requestor),
                    profile_number = COALESCE(?, profile_number),
                    expiration_date = COALESCE(?, expiration_date),
                    last_updated = CURRENT_TIMESTAMP,
                    status_updated_at = CASE WHEN ? THEN CURRENT_TIMESTAMP ELSE COALESCE(status_updated_at, last_updated) END,
                    status_updated_epoch = CASE WHEN ? THEN ? ELSE status_updated_epoch END
                WHERE id = ?
            ''', (status, assigned_to, notes, generator_requestor, profile_number, expiration_date, status_changed, status_changed, now_epoch, log_id))
            
            if prof_key:
                conn.execute('''
                    UPDATE profiles 
                    SET expiration_date = CASE WHEN ? IS NOT NULL AND TRIM(?) != '' THEN ? ELSE expiration_date END,
                        status = CASE 
                            WHEN ? IN ('Approved (Pending LAS)', 'Approved - Pending LAS', 'Pending LAS') THEN 'S'
                            WHEN ? IN ('Approved', 'Approved (Active)', 'Recertified', 'Complete', 'Released', 'ACTIVE') THEN 'ACTIVE' 
                            WHEN ? IN ('Under Review', 'UNDER REVIEW', 'In Review') THEN 'UNDER REVIEW'
                            WHEN ? = 'Expired' THEN 'EXPIRED'
                            WHEN ? IN ('Needs Review', 'INACTIVE', 'Rejected') THEN 'INACTIVE'
                            ELSE status 
                        END,
                        last_synced_mtime = ?,
                        is_user_modified = 1,
                        last_modified_date = CASE WHEN ? THEN CURRENT_TIMESTAMP ELSE last_modified_date END,
                        last_modified_epoch = CASE WHEN ? THEN ? ELSE last_modified_epoch END,
                        last_excel_status = COALESCE(?, last_excel_status),
                        last_excel_exp_date = COALESCE(?, last_excel_exp_date)
                    WHERE TRIM(UPPER(profile_number)) = ?
                ''', (
                    expiration_date, expiration_date, expiration_date,
                    status, status, status, status, status,
                    excel_mtime,
                    has_status_or_exp_edit,
                    has_status_or_exp_edit, now_epoch,
                    xl_status_raw, xl_exp_date,
                    prof_key,
                ))
            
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
    from routes_admin import is_admin_authenticated
    if not is_admin_authenticated():
        return jsonify({'status': 'error', 'success': False, 'error': 'Admin authentication required.', 'login_url': '/admin/login'}), 401
    data = request.get_json(silent=True) or {}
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
    now_epoch = time.time()
    with closing(get_db_connection()) as conn:
        conn.execute('''
            UPDATE waste_acceptance_log 
            SET is_archived = ?,
                last_updated = CURRENT_TIMESTAMP,
                status_updated_at = CASE WHEN ? = 0 THEN CURRENT_TIMESTAMP ELSE COALESCE(status_updated_at, last_updated) END,
                status_updated_epoch = CASE WHEN ? = 0 THEN ? ELSE status_updated_epoch END
            WHERE id = ?
        ''', (archived_val, archived_val, archived_val, now_epoch, log_id))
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


# ==============================================================================
# DRUM WVI (BLWVI) BUILDER, WINWEB SYNC TRACKER & BATCH EXPORT APIs
# ==============================================================================

@approvals_bp.route('/api/drum_wvi/templates')
def api_drum_wvi_templates():
    from drum_wvi_templates import get_drum_wvi_catalog
    return jsonify(get_drum_wvi_catalog())


def _load_new_profile_fallback_from_labels(conn, profile_number):
    """Build a synthetic Containerized profile dict from saved inbound drum label metadata when a new profile isn't in `profiles` yet."""
    import json as _json
    clean_prof = str(profile_number or '').strip().upper()
    if not clean_prof or clean_prof in ('N/A', 'UNKNOWN', 'NONE'):
        return None

    merged_meta = {}
    keys = (
        'generator', 'epa_id', 'dot_description', 'waste_description',
        'physical_state', 'state_waste_code', 'federal_waste_code', 'ppe_level', 'waste_code',
    )
    found_any_row = False
    latest_load = ''

    def _ingest_meta(raw_json):
        if not raw_json:
            return
        try:
            d = _json.loads(raw_json) if isinstance(raw_json, str) else raw_json
            if isinstance(d, dict):
                for k in keys:
                    v = str(d.get(k) or '').strip()
                    if v and not merged_meta.get(k):
                        merged_meta[k] = v
        except Exception:
            pass

    try:
        inv_hits = conn.execute(
            """SELECT label_meta_json, is_inter, raw_profile, job_id
               FROM drum_inventory
               WHERE TRIM(UPPER(inb_prof)) = ?
                 AND COALESCE(is_inter, 0) = 0
                 AND UPPER(COALESCE(raw_profile, inb_prof)) NOT LIKE '%INTER%'
                 AND UPPER(COALESCE(raw_profile, inb_prof)) != 'SBND'
               ORDER BY id DESC LIMIT 10""",
            (clean_prof,),
        ).fetchall()
        for r in inv_hits:
            found_any_row = True
            if not latest_load and r['job_id']:
                latest_load = str(r['job_id']).strip()
            _ingest_meta(r['label_meta_json'])
    except Exception:
        pass

    try:
        hist_hits = conn.execute(
            """SELECT label_meta_json, is_inter, raw_profile, job_id
               FROM drum_receipt_history
               WHERE TRIM(UPPER(inb_prof)) = ?
                 AND COALESCE(is_inter, 0) = 0
                 AND UPPER(COALESCE(raw_profile, inb_prof)) NOT LIKE '%INTER%'
                 AND UPPER(COALESCE(raw_profile, inb_prof)) != 'SBND'
               ORDER BY updated_at DESC LIMIT 10""",
            (clean_prof,),
        ).fetchall()
        for r in hist_hits:
            found_any_row = True
            if not latest_load and r['job_id']:
                latest_load = str(r['job_id']).strip()
            _ingest_meta(r['label_meta_json'])
    except Exception:
        pass

    try:
        lab_hits = conn.execute(
            """SELECT waste_code, job_id FROM drum_lab_queue
               WHERE TRIM(UPPER(COALESCE(profile, profile_number))) = ?
               ORDER BY id DESC LIMIT 5""",
            (clean_prof,),
        ).fetchall()
        for r in lab_hits:
            found_any_row = True
            if not latest_load and r['job_id']:
                latest_load = str(r['job_id']).strip()
            wc = str(r['waste_code'] or '').strip().upper()
            if wc and wc != 'N/A' and not merged_meta.get('waste_code'):
                merged_meta['waste_code'] = wc
    except Exception:
        pass

    if not found_any_row:
        return None

    win_code = (merged_meta.get('waste_code') or 'CBP').strip().upper()
    phys = (merged_meta.get('physical_state') or '').strip().upper()
    is_liq = ('LIQUID' in phys or 'SLUDGE' in phys or win_code in ('CBPS', 'CNOS', 'CCSS', 'CBPRS', 'CCSF', 'CNOSV'))
    return {
        'profile_number': clean_prof,
        'generator': merged_meta.get('generator') or 'NEW PROFILE (FROM LABEL)',
        'epa_id': merged_meta.get('epa_id') or '',
        'status': 'NEW PROFILE',
        'expiration_date': '',
        'win_code': win_code,
        'dot_description': merged_meta.get('dot_description') or '',
        'waste_description': merged_meta.get('waste_description') or merged_meta.get('dot_description') or '',
        'physical_appearance': phys or ('LIQUID' if is_liq else 'SOLID'),
        'free_liquids': 'Yes' if is_liq else 'No',
        'state_waste_code': merged_meta.get('state_waste_code') or '',
        'federal_waste_code': merged_meta.get('federal_waste_code') or '',
        'shipping_container_type': 'Containerized',
        'drum_wvi_text': '',
        'drum_wvi_template_key': '',
        'drum_wvi_special_flags': '["wa_hold"]',
        'drum_wvi_winweb_synced': 0,
        'drum_wvi_synced_at': '',
        'is_new_from_label': True,
        'latest_load': latest_load,
    }


def _seed_new_profile_row_for_wvi(conn, clean_prof, now_epoch):
    """Create or upgrade a PENDING Containerized profile row from label metadata when Waste Acceptance saves/syncs a new profile's BLWVI."""
    fb = _load_new_profile_fallback_from_labels(conn, clean_prof)
    if not fb:
        return False
    exists = conn.execute(
        'SELECT rowid FROM profiles WHERE TRIM(UPPER(profile_number)) = ? LIMIT 1',
        (clean_prof,),
    ).fetchone()
    if exists:
        conn.execute('''
            UPDATE profiles
            SET status = 'PENDING',
                generator = COALESCE(NULLIF(generator, ''), ?),
                waste_description = COALESCE(NULLIF(waste_description, ''), ?),
                win_code = COALESCE(NULLIF(win_code, ''), ?),
                epa_id = COALESCE(NULLIF(epa_id, ''), ?),
                dot_description = COALESCE(NULLIF(dot_description, ''), ?),
                physical_appearance = COALESCE(NULLIF(physical_appearance, ''), ?),
                free_liquids = COALESCE(NULLIF(free_liquids, ''), ?),
                state_waste_code = COALESCE(NULLIF(state_waste_code, ''), ?),
                federal_waste_code = COALESCE(NULLIF(federal_waste_code, ''), ?),
                shipping_container_type = COALESCE(NULLIF(shipping_container_type, ''), 'Containerized'),
                is_user_modified = 1,
                last_modified_date = CURRENT_TIMESTAMP,
                last_modified_epoch = ?
            WHERE rowid = ?
        ''', (
            fb['generator'], fb['waste_description'], fb['win_code'], fb['epa_id'],
            fb['dot_description'], fb['physical_appearance'], fb['free_liquids'],
            fb['state_waste_code'], fb['federal_waste_code'], now_epoch, exists['rowid'],
        ))
        return True
    conn.execute('''
        INSERT INTO profiles (
            profile_number, generator, status, expiration_date, waste_description,
            win_code, epa_id, dot_description, physical_appearance, free_liquids,
            state_waste_code, federal_waste_code, shipping_container_type,
            is_user_modified, last_modified_date, last_modified_epoch
        ) VALUES (?, ?, 'PENDING', '', ?, ?, ?, ?, ?, ?, ?, ?, 'Containerized', 1, CURRENT_TIMESTAMP, ?)
    ''', (
        clean_prof, fb['generator'], fb['waste_description'], fb['win_code'],
        fb['epa_id'], fb['dot_description'], fb['physical_appearance'], fb['free_liquids'],
        fb['state_waste_code'], fb['federal_waste_code'], now_epoch,
    ))
    return True


@approvals_bp.route('/api/profile/<path:profile_number>/drum_wvi', methods=['GET', 'POST'])
def api_save_profile_drum_wvi(profile_number):
    import json as _json
    from datetime import datetime as _dt
    from drum_wvi_templates import parse_special_flags, resolve_profile_drum_wvi, recommend_drum_wvi_template

    clean_prof = str(profile_number or '').strip().upper()
    if not clean_prof:
        return jsonify({'success': False, 'error': 'Profile number is required.'}), 400

    if request.method == 'GET':
        with closing(get_db_connection()) as conn:
            merged = get_merged_profile_data(conn, clean_prof)
            if (not merged) or str(merged.get('status') or '').strip().upper() == 'NOT FOUND':
                merged = _load_new_profile_fallback_from_labels(conn, clean_prof)
        if not merged:
            return jsonify({'success': False, 'error': f'Profile {clean_prof} not found.'}), 404
        resolved = resolve_profile_drum_wvi(merged)
        return jsonify({
            'success': True,
            'profile_number': clean_prof,
            'profile': merged,
            'is_new_from_label': bool(merged.get('is_new_from_label')),
            'recommended_template_key': recommend_drum_wvi_template(merged),
            'drum_wvi_text': merged.get('drum_wvi_text') or '',
            'drum_wvi_template_key': merged.get('drum_wvi_template_key') or '',
            'drum_wvi_special_flags': parse_special_flags(merged.get('drum_wvi_special_flags')),
            'drum_wvi_winweb_synced': bool(resolved['is_synced']),
            'drum_wvi_assumed_current': bool(resolved['assumed_current']),
            'drum_wvi_synced_at': merged.get('drum_wvi_synced_at') or '',
            'resolved_drum_wvi': resolved,
        })

    data = request.get_json(silent=True) or {}
    wvi_text = str(data.get('drum_wvi_text') or '').strip()
    template_key = str(data.get('drum_wvi_template_key') or '').strip()
    special_flags = parse_special_flags(data.get('drum_wvi_special_flags'))
    flags_json = _json.dumps(special_flags)
    synced_arg = data.get('drum_wvi_winweb_synced')

    now_epoch = time.time()
    now_str = _dt.now().strftime('%Y-%m-%d %H:%M')

    with closing(get_db_connection()) as conn:
        existing = conn.execute(
            'SELECT profile_number, status, drum_wvi_winweb_synced, drum_wvi_synced_at FROM profiles '
            'WHERE TRIM(UPPER(profile_number)) = ? ORDER BY COALESCE(is_user_modified, 0) DESC, rowid DESC LIMIT 1',
            (clean_prof,),
        ).fetchone()
        if not existing:
            if not _seed_new_profile_row_for_wvi(conn, clean_prof, now_epoch):
                return jsonify({'success': False, 'error': f'Profile {clean_prof} not found in Master Profile database.'}), 404
        elif str(existing['status'] or '').strip().upper() == 'NOT FOUND':
            fb = _load_new_profile_fallback_from_labels(conn, clean_prof)
            if fb:
                conn.execute('''
                    UPDATE profiles
                    SET status = 'PENDING',
                        generator = COALESCE(NULLIF(generator, ''), ?),
                        waste_description = COALESCE(NULLIF(waste_description, ''), ?),
                        win_code = COALESCE(NULLIF(win_code, ''), ?),
                        epa_id = COALESCE(NULLIF(epa_id, ''), ?),
                        dot_description = COALESCE(NULLIF(dot_description, ''), ?),
                        shipping_container_type = COALESCE(NULLIF(shipping_container_type, ''), 'Containerized')
                    WHERE TRIM(UPPER(profile_number)) = ?
                ''', (fb['generator'], fb['waste_description'], fb['win_code'], fb['epa_id'], fb['dot_description'], clean_prof))

        if synced_arg is None:
            # Saving an amended BLWVI marks it ready to copy/paste into WINWeb until Mark Synced is clicked
            synced_int = 0
            synced_at = ''
        else:
            synced_int = 1 if bool(synced_arg) else -1
            synced_at = now_str if synced_int == 1 else ''

        conn.execute('''
            UPDATE profiles
            SET drum_wvi_text = ?,
                drum_wvi_template_key = ?,
                drum_wvi_special_flags = ?,
                drum_wvi_winweb_synced = ?,
                drum_wvi_synced_at = ?,
                is_user_modified = 1,
                last_modified_date = CURRENT_TIMESTAMP,
                last_modified_epoch = ?
            WHERE TRIM(UPPER(profile_number)) = ?
        ''', (wvi_text, template_key, flags_json, synced_int, synced_at, now_epoch, clean_prof))
        conn.commit()
        merged = get_merged_profile_data(conn, clean_prof)

    resolved = resolve_profile_drum_wvi(merged)
    return jsonify({
        'success': True,
        'profile_number': clean_prof,
        'drum_wvi_text': wvi_text,
        'drum_wvi_template_key': template_key,
        'drum_wvi_special_flags': special_flags,
        'drum_wvi_winweb_synced': bool(resolved['is_synced']),
        'drum_wvi_assumed_current': bool(resolved['assumed_current']),
        'drum_wvi_synced_at': synced_at,
        'resolved_drum_wvi': resolved,
    })


@approvals_bp.route('/api/profile/<path:profile_number>/drum_wvi/mark_synced', methods=['POST'])
def api_mark_drum_wvi_synced(profile_number):
    import json as _json
    from datetime import datetime as _dt
    from drum_wvi_templates import parse_special_flags, resolve_profile_drum_wvi

    clean_prof = str(profile_number or '').strip().upper()
    if not clean_prof:
        return jsonify({'success': False, 'error': 'Profile number is required.'}), 400

    data = request.get_json(silent=True) or {}
    # 1 = explicitly synced to WINWeb; -1 = explicitly flagged Needs WINWeb Update (overrides active assumption)
    synced_int = 1 if bool(data.get('synced', True)) else -1
    provided_text = str(data.get('drum_wvi_text') or '').strip()
    provided_tpl = str(data.get('drum_wvi_template_key') or '').strip()
    provided_flags = data.get('drum_wvi_special_flags')
    now_str = _dt.now().strftime('%Y-%m-%d %H:%M')
    now_epoch = time.time()

    with closing(get_db_connection()) as conn:
        merged = get_merged_profile_data(conn, clean_prof)
        if (not merged) or str(merged.get('status') or '').strip().upper() == 'NOT FOUND':
            if not _seed_new_profile_row_for_wvi(conn, clean_prof, now_epoch):
                return jsonify({'success': False, 'error': f'Profile {clean_prof} not found.'}), 404
            merged = get_merged_profile_data(conn, clean_prof)

        resolved_before = resolve_profile_drum_wvi(merged)
        final_text = provided_text or str(merged.get('drum_wvi_text') or '').strip() or resolved_before['text']
        final_tpl = provided_tpl or str(merged.get('drum_wvi_template_key') or '').strip() or resolved_before['template_key']
        final_flags = (
            _json.dumps(parse_special_flags(provided_flags))
            if provided_flags is not None
            else (merged.get('drum_wvi_special_flags') or '[]')
        )
        synced_at = now_str if synced_int == 1 else ''

        conn.execute('''
            UPDATE profiles
            SET drum_wvi_text = ?,
                drum_wvi_template_key = ?,
                drum_wvi_special_flags = ?,
                drum_wvi_winweb_synced = ?,
                drum_wvi_synced_at = ?,
                is_user_modified = 1,
                last_modified_date = CURRENT_TIMESTAMP,
                last_modified_epoch = ?
            WHERE TRIM(UPPER(profile_number)) = ?
        ''', (final_text, final_tpl, final_flags, synced_int, synced_at, now_epoch, clean_prof))
        conn.commit()
        merged_after = get_merged_profile_data(conn, clean_prof)

    resolved_after = resolve_profile_drum_wvi(merged_after)
    return jsonify({
        'success': True,
        'profile_number': clean_prof,
        'drum_wvi_winweb_synced': bool(resolved_after['is_synced']),
        'drum_wvi_assumed_current': bool(resolved_after['assumed_current']),
        'drum_wvi_synced_at': synced_at,
        'drum_wvi_text': final_text,
        'resolved_drum_wvi': resolved_after,
    })


def _query_drum_wvi_queue(conn, job_id='', scope='recent_loads', search='', limit=150):
    """Build the Waste Acceptance Drum WVI (Needs WINWeb Update) queue rows + recent loads metadata.

    Active (non-expired) profiles untouched in the Hub are assumed current with WINWeb.
    Profiles needing WINWeb updates are: expired/pending profiles, Hub-amended BLWVIs
    not yet marked synced, or profiles explicitly flagged unsynced.
    """
    from drum_wvi_templates import resolve_profile_drum_wvi

    clean_job = str(job_id or '').strip()
    clean_scope = str(scope or 'recent_loads').strip().lower()
    clean_search = str(search or '').strip().upper()
    today_iso = date.today().isoformat()

    needs_update_sql = """
        (COALESCE(drum_wvi_winweb_synced, 0) != 1 AND (
            COALESCE(drum_wvi_winweb_synced, 0) = -1
            OR TRIM(COALESCE(drum_wvi_text, '')) != ''
            OR UPPER(TRIM(COALESCE(status, ''))) IN ('EXPIRED', 'EXP', 'INACTIVE', 'RECERTIFICATION', 'S', 'PENDING', 'UNDER REVIEW', 'IN REVIEW', 'NOT APPROVED')
            OR UPPER(COALESCE(status, '')) LIKE '%EXPIRED%'
            OR UPPER(COALESCE(status, '')) LIKE '%PENDING%'
            OR (LENGTH(TRIM(COALESCE(expiration_date, ''))) >= 10
                AND SUBSTR(TRIM(expiration_date), 1, 10) LIKE '____-__-__'
                AND SUBSTR(TRIM(expiration_date), 1, 10) < ?)
        ))
    """

    # Recent drum loads from drum_inventory
    recent_loads_rows = conn.execute('''
        SELECT job_id, MAX(import_date) AS latest_date, COUNT(*) AS drum_count
        FROM drum_inventory
        WHERE job_id IS NOT NULL AND TRIM(job_id) != ''
        GROUP BY job_id
        ORDER BY MAX(import_date) DESC, MAX(id) DESC
        LIMIT 30
    ''').fetchall()
    recent_loads = [
        {'job_id': r['job_id'], 'latest_date': r['latest_date'] or '', 'drum_count': r['drum_count'] or 0}
        for r in recent_loads_rows
    ]

    # Collect distinct non-INTER profile numbers from drum loads (or specific job_id)
    load_profile_map = {}
    if clean_job:
        inv_profs = conn.execute('''
            SELECT DISTINCT TRIM(UPPER(inb_prof)) AS prof, job_id
            FROM drum_inventory
            WHERE job_id = ?
              AND inb_prof IS NOT NULL AND TRIM(inb_prof) != ''
              AND COALESCE(is_inter, 0) = 0
              AND UPPER(COALESCE(raw_profile, inb_prof)) NOT LIKE '%INTER%'
              AND UPPER(COALESCE(raw_profile, inb_prof)) != 'SBND'
        ''', (clean_job,)).fetchall()
        for r in inv_profs:
            load_profile_map[r['prof']] = clean_job
        inter_profs_for_job = {
            r['prof']
            for r in conn.execute('''
                SELECT DISTINCT TRIM(UPPER(inb_prof)) AS prof
                FROM drum_inventory
                WHERE job_id = ?
                  AND (
                      COALESCE(is_inter, 0) = 1
                      OR UPPER(COALESCE(raw_profile, '')) LIKE '%INTER%'
                      OR UPPER(COALESCE(raw_profile, '')) = 'SBND'
                  )
            ''', (clean_job,)).fetchall()
            if r['prof']
        }
        lab_profs = conn.execute('''
            SELECT DISTINCT TRIM(UPPER(COALESCE(profile, profile_number))) AS prof
            FROM drum_lab_queue
            WHERE job_id = ?
              AND COALESCE(profile, profile_number) IS NOT NULL
              AND UPPER(COALESCE(profile, profile_number)) NOT LIKE '%INTER%'
        ''', (clean_job,)).fetchall()
        for r in lab_profs:
            if r['prof'] and r['prof'] not in inter_profs_for_job:
                load_profile_map.setdefault(r['prof'], clean_job)
    else:
        inv_profs = conn.execute('''
            SELECT TRIM(UPPER(inb_prof)) AS prof, MAX(job_id) AS latest_job
            FROM drum_inventory
            WHERE job_id IS NOT NULL AND TRIM(job_id) != ''
              AND inb_prof IS NOT NULL AND TRIM(inb_prof) != ''
              AND COALESCE(is_inter, 0) = 0
              AND UPPER(COALESCE(raw_profile, inb_prof)) NOT LIKE '%INTER%'
              AND UPPER(COALESCE(raw_profile, inb_prof)) != 'SBND'
            GROUP BY TRIM(UPPER(inb_prof))
        ''').fetchall()
        for r in inv_profs:
            if r['prof']:
                load_profile_map[r['prof']] = r['latest_job']

    # Summary KPIs across Containerized profiles (active non-expired untouched profiles are assumed current!)
    counts_row = conn.execute(f'''
        SELECT
            SUM(CASE WHEN {needs_update_sql} THEN 1 ELSE 0 END) AS total_unsynced_drums,
            SUM(CASE WHEN NOT {needs_update_sql} THEN 1 ELSE 0 END) AS synced_count
        FROM profiles
        WHERE status != 'NOT FOUND'
          AND LOWER(COALESCE(shipping_container_type, '')) LIKE '%container%'
    ''', (today_iso, today_iso)).fetchone()

    # Evaluate recent load profiles accurately in Python via resolve_profile_drum_wvi
    recent_unsynced = 0
    recent_prof_rows_by_num = {}
    if load_profile_map:
        placeholders = ','.join('?' for _ in load_profile_map.keys())
        fetched_recent = conn.execute(
            f'''SELECT * FROM profiles
                WHERE status != 'NOT FOUND'
                  AND TRIM(UPPER(profile_number)) IN ({placeholders})
                ORDER BY COALESCE(is_user_modified, 0) DESC, rowid DESC''',
            tuple(load_profile_map.keys()),
        ).fetchall()
        for r in fetched_recent:
            rd = dict(r)
            pn = str(rd.get('profile_number') or '').strip().upper()
            if pn and pn not in recent_prof_rows_by_num:
                recent_prof_rows_by_num[pn] = rd
                if resolve_profile_drum_wvi(rd)['needs_winweb_update']:
                    recent_unsynced += 1

        # Also surface arrived New (NOT FOUND) drum profiles reconstructed from inbound label metadata
        for pn in load_profile_map.keys():
            if pn in recent_prof_rows_by_num or pn in ('', 'N/A', 'UNKNOWN', 'NONE'):
                continue
            fb_new = _load_new_profile_fallback_from_labels(conn, pn)
            if fb_new:
                recent_prof_rows_by_num[pn] = fb_new
                if resolve_profile_drum_wvi(fb_new)['needs_winweb_update']:
                    recent_unsynced += 1

    # Build filtered rows
    candidate_dicts = []
    if clean_job or (clean_scope == 'recent_loads' and load_profile_map):
        for pn in sorted(recent_prof_rows_by_num.keys()):
            rd = recent_prof_rows_by_num[pn]
            res = resolve_profile_drum_wvi(rd)
            if clean_scope == 'synced' and not res['is_synced']:
                continue
            elif clean_scope != 'all_in_load' and clean_scope != 'synced' and not res['needs_winweb_update']:
                continue
            if clean_search:
                hay = f"{pn} {rd.get('generator') or ''} {rd.get('win_code') or ''} {rd.get('waste_description') or ''}".upper()
                if clean_search not in hay:
                    continue
            candidate_dicts.append((rd, res))
        candidate_dicts = candidate_dicts[:limit]
    else:
        where_clauses = ["status != 'NOT FOUND'"]
        params = []
        if clean_scope == 'synced':
            where_clauses.append("COALESCE(drum_wvi_winweb_synced, 0) = 1")
        else:
            where_clauses.append("LOWER(COALESCE(shipping_container_type, '')) LIKE '%container%'")
            where_clauses.append(needs_update_sql)
            params.append(today_iso)

        if clean_search:
            like_q = f"%{clean_search}%"
            where_clauses.append(
                "(UPPER(COALESCE(profile_number, '')) LIKE ? OR UPPER(COALESCE(generator, '')) LIKE ? "
                "OR UPPER(COALESCE(win_code, '')) LIKE ? OR UPPER(COALESCE(waste_description, '')) LIKE ?)"
            )
            params.extend([like_q, like_q, like_q, like_q])

        sql = f'''
            SELECT * FROM profiles
            WHERE {' AND '.join(where_clauses)}
            ORDER BY COALESCE(is_user_modified, 0) DESC,
                     TRIM(UPPER(profile_number)) ASC
            LIMIT ?
        '''
        params.append(limit)
        seen_p = set()
        for r in conn.execute(sql, tuple(params)).fetchall():
            rd = dict(r)
            pn = str(rd.get('profile_number') or '').strip().upper()
            if not pn or pn in seen_p:
                continue
            seen_p.add(pn)
            res = resolve_profile_drum_wvi(rd)
            if clean_scope != 'synced' and not res['needs_winweb_update']:
                continue
            candidate_dicts.append((rd, res))

    rows = []
    for rd, resolved in candidate_dicts:
        pnum = str(rd.get('profile_number') or '').strip().upper()
        rows.append({
            'profile_number': pnum,
            'generator': rd.get('generator') or '',
            'win_code': (rd.get('win_code') or '').strip().upper(),
            'status': rd.get('status') or '',
            'expiration_date': rd.get('expiration_date') or '',
            'voc_percentage': rd.get('voc_percentage'),
            'lab_number': rd.get('lab_number') or '',
            'waste_description': rd.get('waste_description') or '',
            'latest_load': load_profile_map.get(pnum, '') or rd.get('latest_load') or '',
            'is_new_from_label': bool(rd.get('is_new_from_label')),
            'drum_wvi_winweb_synced': bool(resolved['is_synced']),
            'drum_wvi_assumed_current': bool(resolved['assumed_current']),
            'drum_wvi_synced_at': rd.get('drum_wvi_synced_at') or '',
            'resolved_wvi': resolved,
        })

    return {
        'rows': rows,
        'recent_loads': recent_loads,
        'counts': {
            'recent_unsynced': recent_unsynced,
            'total_unsynced_drums': counts_row['total_unsynced_drums'] or 0 if counts_row else 0,
            'synced_count': counts_row['synced_count'] or 0 if counts_row else 0,
        },
    }


@approvals_bp.route('/api/drum_wvi/needs_winweb_queue')
def api_drum_wvi_needs_winweb_queue():
    job_id = request.args.get('job_id', '').strip()
    scope = request.args.get('scope', 'recent_loads').strip()
    search = request.args.get('search', '').strip()
    try:
        limit = min(max(int(request.args.get('limit', 150)), 1), 500)
    except (ValueError, TypeError):
        limit = 150

    with closing(get_db_connection()) as conn:
        result = _query_drum_wvi_queue(conn, job_id=job_id, scope=scope, search=search, limit=limit)
    return jsonify(result)


@approvals_bp.route('/api/drum_wvi/export_batch')
def api_drum_wvi_export_batch():
    import csv as _csv
    import io as _io
    from datetime import datetime as _dt

    fmt = request.args.get('format', 'txt').strip().lower()
    job_id = request.args.get('job_id', '').strip()
    scope = request.args.get('scope', 'recent_loads').strip()
    search = request.args.get('search', '').strip()

    with closing(get_db_connection()) as conn:
        result = _query_drum_wvi_queue(conn, job_id=job_id, scope=scope, search=search, limit=500)

    rows = result['rows']
    tag = re.sub(r'[^A-Za-z0-9._-]+', '_', job_id or scope).strip('_') or 'drum_wvi'
    date_tag = _dt.now().strftime('%Y%m%d')

    if fmt == 'csv':
        sio = _io.StringIO()
        writer = _csv.writer(sio)
        writer.writerow([
            'Profile Number', 'Generator', 'WIN Code', 'Status', 'Exp Date',
            'VOC (ppm)', 'CP-1 Lab #', 'Recent Load', 'WINWeb Synced',
            'Template', 'BLWVI Instructions (Paste into WINWeb)',
        ])
        for r in rows:
            rw = r['resolved_wvi']
            writer.writerow([
                r['profile_number'],
                r['generator'],
                r['win_code'],
                r['status'],
                r['expiration_date'],
                '' if r['voc_percentage'] is None else r['voc_percentage'],
                r['lab_number'],
                r['latest_load'],
                'YES' if r['drum_wvi_winweb_synced'] else 'NO',
                rw['template_label'],
                rw['text'],
            ])
        bio = _io.BytesIO(sio.getvalue().encode('utf-8-sig'))
        return send_file(
            bio,
            mimetype='text/csv; charset=utf-8',
            as_attachment=True,
            download_name=f"WINWeb_Drum_WVI_{tag}_{date_tag}.csv",
        )

    # Default: clean copy-paste-ready .TXT sheet
    lines = [
        f"BUTTONWILLOW (68BL) — DRUM WVI (BLWVI) WINWEB UPDATE BATCH",
        f"Generated: {_dt.now().strftime('%m/%d/%Y %I:%M %p')}   |   Filter: {job_id or scope}   |   Profiles: {len(rows)}",
        "=" * 92,
        "",
    ]
    for r in rows:
        rw = r['resolved_wvi']
        sync_lbl = "SYNCED" if r['drum_wvi_winweb_synced'] else "NEEDS WINWEB UPDATE"
        lines.append(
            f"PROFILE: {r['profile_number']}  |  WIN: {r['win_code'] or '-'}  |  GENERATOR: {r['generator'] or '-'}  |  [{sync_lbl}]"
        )
        lines.append(f"TEMPLATE: {rw['template_label']}")
        lines.append(rw['text'])
        lines.append("-" * 92)
        lines.append("")

    bio = _io.BytesIO("\n".join(lines).encode('utf-8'))
    return send_file(
        bio,
        mimetype='text/plain; charset=utf-8',
        as_attachment=True,
        download_name=f"WINWeb_Drum_WVI_{tag}_{date_tag}.txt",
    )
