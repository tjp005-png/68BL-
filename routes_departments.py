from contextlib import closing
from datetime import date
from flask import Blueprint, redirect, render_template, url_for

from database import get_db_connection
from lab_inventory_services import get_lab_hub_alert_summary
from routes_approvals import get_profile_registry_kpis

departments_bp = Blueprint('departments_bp', __name__)


def _today_context():
    today_obj = date.today()
    return today_obj.isoformat(), today_obj.strftime('%a, %b %d, %Y').upper()


@departments_bp.route('/departments')
@departments_bp.route('/lab')
def lab_shortcut():
    return redirect(url_for('departments_bp.dept_lab'))


@departments_bp.route('/landfill')
@departments_bp.route('/departments/landfill')
def landfill_shortcut():
    return redirect(url_for('reports_bp.compliance'))


@departments_bp.route('/departments/lab')
def dept_lab():
    today_str, today_display = _today_context()
    with closing(get_db_connection()) as conn:
        pending_bulk_rows = conn.execute('''
            SELECT tl.id, tl.load_number, tl.profile_number, tl.manifest_number,
                   tl.gross_weight, tl.test_assigned, tl.date_received,
                   COALESCE(p.generator, w.generator_name, '---') AS generator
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
            WHERE (tl.test_assigned LIKE '%FINGERPRINT%' OR tl.test_assigned LIKE '%VOC TEST%' OR tl.test_assigned LIKE 'LAS%')
              AND tl.test_status = 'WEIGHED IN'
            ORDER BY tl.id DESC
            LIMIT 12
        ''').fetchall()
        pending_bulk_trucks = [dict(r) for r in pending_bulk_rows]
        pending_bulk_count_row = conn.execute('''
            SELECT COUNT(*) AS total_cnt,
                   SUM(CASE WHEN tl.test_assigned LIKE '%VOC%' THEN 1 ELSE 0 END) AS voc_cnt
            FROM truck_logs tl
            WHERE (tl.test_assigned LIKE '%FINGERPRINT%' OR tl.test_assigned LIKE '%VOC TEST%' OR tl.test_assigned LIKE 'LAS%')
              AND tl.test_status = 'WEIGHED IN'
        ''').fetchone()
        pending_bulk_count = pending_bulk_count_row['total_cnt'] if pending_bulk_count_row and pending_bulk_count_row['total_cnt'] else 0
        pending_bulk_voc_count = pending_bulk_count_row['voc_cnt'] if pending_bulk_count_row and pending_bulk_count_row['voc_cnt'] else 0

        drum_jobs_rows = conn.execute('''
            SELECT job_id,
                   COUNT(*) AS total_samples,
                   SUM(CASE WHEN status = 'PENDING' THEN 1 ELSE 0 END) AS pending_samples,
                   SUM(CASE WHEN status = 'RECEIVED' THEN 1 ELSE 0 END) AS received_samples,
                   SUM(CASE WHEN status IN ('COMPLETED', 'FINAL CODED') THEN 1 ELSE 0 END) AS completed_samples
            FROM drum_lab_queue
            WHERE job_id IS NOT NULL AND TRIM(job_id) != ''
            GROUP BY job_id
            HAVING SUM(CASE WHEN status != 'FINAL CODED' THEN 1 ELSE 0 END) > 0
            ORDER BY job_id DESC
        ''').fetchall()
        drum_jobs = []
        pending_drum_samples = 0
        for r in drum_jobs_rows:
            j = dict(r)
            tot = j.get('total_samples') or 0
            comp = j.get('completed_samples') or 0
            j['percent_complete'] = int(round((comp / tot) * 100)) if tot > 0 else 0
            pending_drum_samples += (j.get('pending_samples') or 0) + (j.get('received_samples') or 0)
            drum_jobs.append(j)

        pending_sampling_count = conn.execute(
            "SELECT COUNT(*) FROM drum_inventory WHERE TRIM(UPPER(COALESCE(process_type, ''))) = 'PENDING SAMPLING'"
        ).fetchone()[0]

        reagent_summary = get_lab_hub_alert_summary(conn)
        reagent_alerts = (
            (reagent_summary.get('out_of_stock') or 0)
            + (reagent_summary.get('low_stock') or 0)
            + (reagent_summary.get('expired') or 0)
            + (reagent_summary.get('expiring_soon') or 0)
        )

    return render_template(
        'dept_lab.html',
        active_dept='lab',
        active_page='lab',
        dept_title='Lab Department',
        primary_cta_url='/chemist',
        primary_cta_label='Open Bulk Lab',
        today_str=today_str,
        today_display=today_display,
        pending_bulk_trucks=pending_bulk_trucks,
        pending_bulk_count=pending_bulk_count,
        pending_bulk_voc_count=pending_bulk_voc_count,
        drum_jobs=drum_jobs[:8],
        active_drum_jobs_count=len(drum_jobs),
        pending_drum_samples=pending_drum_samples,
        pending_sampling_count=pending_sampling_count,
        reagent_summary=reagent_summary,
        reagent_alerts=reagent_alerts,
    )


@departments_bp.route('/departments/receiving')
def dept_receiving():
    today_str, today_display = _today_context()
    with closing(get_db_connection()) as conn:
        pending_gate_rows = conn.execute('''
            SELECT tl.id, tl.load_number, tl.profile_number, tl.manifest_number,
                   tl.container_type, tl.gross_weight, tl.test_assigned, tl.test_status,
                   tl.date_received,
                   COALESCE(p.generator, '---') AS generator
            FROM truck_logs tl
            LEFT JOIN profiles p ON p.rowid = (
                SELECT p2.rowid FROM profiles p2
                WHERE TRIM(UPPER(p2.profile_number)) = TRIM(UPPER(tl.profile_number))
                ORDER BY COALESCE(p2.is_user_modified, 0) DESC, p2.rowid DESC
                LIMIT 1
            )
            WHERE tl.exit_weight IS NULL
              AND UPPER(COALESCE(tl.test_status, '')) NOT IN ('REJECTED', 'VOID', 'VOIDED')
            ORDER BY tl.id DESC
            LIMIT 12
        ''').fetchall()
        pending_gate_trucks = [dict(r) for r in pending_gate_rows]
        pending_gate_count = conn.execute('''
            SELECT COUNT(*) FROM truck_logs
            WHERE exit_weight IS NULL
              AND UPPER(COALESCE(test_status, '')) NOT IN ('REJECTED', 'VOID', 'VOIDED')
        ''').fetchone()[0]

        sched_total = conn.execute(
            "SELECT COALESCE(SUM(load_count), 0) FROM daily_schedule WHERE schedule_date = ?",
            (today_str,),
        ).fetchone()[0]

        from domain_metrics import sql_normalized_tons_expr
        tons_expr = sql_normalized_tons_expr()
        yellow_row = conn.execute(f'''
            SELECT COUNT(*) AS cnt,
                   COALESCE(SUM({tons_expr}), 0.0) AS tons
            FROM truck_logs
            WHERE date_received = ?
              AND UPPER(COALESCE(test_status, '')) NOT IN ('REJECTED', 'VOID', 'VOIDED')
        ''', (today_str,)).fetchone()
        today_received_count = yellow_row['cnt'] if yellow_row and yellow_row['cnt'] else 0
        today_received_tons = round(float(yellow_row['tons'] or 0.0), 2) if yellow_row else 0.0

        wa_rows = conn.execute('''
            SELECT id, profile_number, generator_requestor, status, assigned_to, last_updated
            FROM waste_acceptance_log
            WHERE COALESCE(is_archived, 0) = 0
            ORDER BY id DESC
            LIMIT 10
        ''').fetchall()
        wa_active_items = [dict(r) for r in wa_rows]
        wa_counts = conn.execute('''
            SELECT COUNT(*) AS active_cnt,
                   SUM(CASE WHEN UPPER(COALESCE(status, '')) LIKE '%PENDING LAS%' THEN 1 ELSE 0 END) AS pending_las_cnt,
                   SUM(CASE WHEN UPPER(COALESCE(status, '')) IN ('NEEDS REVIEW', 'UNDER REVIEW') THEN 1 ELSE 0 END) AS review_cnt
            FROM waste_acceptance_log
            WHERE COALESCE(is_archived, 0) = 0
        ''').fetchone()

        wa_active_count = wa_counts['active_cnt'] if wa_counts and wa_counts['active_cnt'] else 0
        wa_pending_las_count = wa_counts['pending_las_cnt'] if wa_counts and wa_counts['pending_las_cnt'] else 0
        wa_review_count = wa_counts['review_cnt'] if wa_counts and wa_counts['review_cnt'] else 0
        profile_kpis = get_profile_registry_kpis()

    return render_template(
        'dept_receiving.html',
        active_dept='receiving',
        active_page='receiving',
        dept_title='Truck Receiving',
        primary_cta_url='/receiving',
        primary_cta_label='Open Gate Log',
        today_str=today_str,
        today_display=today_display,
        pending_gate_trucks=pending_gate_trucks,
        pending_gate_count=pending_gate_count,
        sched_total=sched_total,
        today_received_count=today_received_count,
        today_received_tons=today_received_tons,
        wa_active_items=wa_active_items,
        wa_active_count=wa_active_count,
        wa_pending_las_count=wa_pending_las_count,
        wa_review_count=wa_review_count,
        profile_kpis=profile_kpis,
    )

