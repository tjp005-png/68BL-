# email_utils.py
import os
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from datetime import datetime
from collections import defaultdict

# Default configuration (can be overridden via environment variables)
DEFAULT_RECIPIENT = os.environ.get('DEFAULT_ALERT_RECIPIENT', 'pereira.taylor@cleanharbors.com, pruett.jacob@cleanharbors.com')
SMTP_SERVER = os.environ.get('SMTP_SERVER', 'localhost')
SMTP_PORT = int(os.environ.get('SMTP_PORT', '25'))
SMTP_SENDER = os.environ.get('SMTP_SENDER', 'trucklog-alerts@cleanharbors.com')

LOG_FILE = os.path.join(os.path.dirname(__file__), 'email_alerts.log')

def log_alert_fallback(subject, body, recipients):
    """Fallback logger when SMTP server is unreachable or offline."""
    timestamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    log_entry = f"[{timestamp}] RECIPIENTS: {recipients}\nSUBJECT: {subject}\nBODY:\n{body}\n{'-'*60}\n"
    try:
        with open(LOG_FILE, 'a', encoding='utf-8') as f:
            f.write(log_entry)
    except Exception as e:
        print(f"Failed to write to email_alerts.log: {e}")

def send_via_outlook_app(subject, body, recipients, is_html=False):
    """Sends email natively using local Windows Outlook COM object with UTF-8 base64 encoding."""
    import subprocess
    import tempfile
    import base64
    
    if isinstance(recipients, str):
        recipients = [r.strip() for r in recipients.replace(';', ',').split(',') if r.strip()]
    elif isinstance(recipients, list):
        flat = []
        for r in recipients:
            if isinstance(r, str):
                flat.extend([item.strip() for item in r.replace(';', ',').split(',') if item.strip()])
            else:
                flat.append(str(r))
        recipients = flat

    recipient_str = "; ".join(recipients)
    body_prop = "HTMLBody" if is_html else "Body"
    
    recip_b64 = base64.b64encode(recipient_str.encode('utf-8')).decode('ascii')
    subj_b64 = base64.b64encode(subject.encode('utf-8')).decode('ascii')
    body_b64 = base64.b64encode(body.encode('utf-8')).decode('ascii')
    
    ps_code = f"""
$recipBytes = [System.Convert]::FromBase64String("{recip_b64}")
$recip = [System.Text.Encoding]::UTF8.GetString($recipBytes)

$subjBytes = [System.Convert]::FromBase64String("{subj_b64}")
$subj = [System.Text.Encoding]::UTF8.GetString($subjBytes)

$bodyBytes = [System.Convert]::FromBase64String("{body_b64}")
$body = [System.Text.Encoding]::UTF8.GetString($bodyBytes)

$Outlook = New-Object -ComObject Outlook.Application
$Mail = $Outlook.CreateItem(0)
$Mail.To = $recip
$Mail.Subject = $subj
$Mail.{body_prop} = $body
$Mail.Send()
Write-Output "SUCCESS_OUTLOOK_SENT"
"""
    temp_ps1 = None
    try:
        with tempfile.NamedTemporaryFile(suffix='.ps1', mode='w', encoding='utf-8', delete=False) as tf:
            tf.write(ps_code)
            temp_ps1 = tf.name
            
        res = subprocess.run(
            ['powershell', '-ExecutionPolicy', 'Bypass', '-File', temp_ps1],
            capture_output=True, text=True, timeout=15
        )
        if "SUCCESS_OUTLOOK_SENT" in res.stdout:
            print(f"Email sent successfully via Outlook app: '{subject}' to {recipients}")
            return True
        else:
            print(f"Outlook app script returned: {res.stdout} {res.stderr}")
    except Exception as err:
        print(f"Outlook COM dispatch warning: {err}")
    finally:
        if temp_ps1 and os.path.exists(temp_ps1):
            try:
                os.remove(temp_ps1)
            except Exception:
                pass
    return False

def _sanitize_header_value(val):
    """Strip CR/LF characters to prevent SMTP header injection."""
    return str(val or '').replace('\r', ' ').replace('\n', ' ').strip()


def send_email_alert(subject, body, recipients=None, is_html=False):
    """
    Sends an email alert using local Windows Outlook App (primary) or SMTP. 
    If both fail or are unconfigured, logs the alert cleanly to email_alerts.log.
    """
    subject = _sanitize_header_value(subject)
    if recipients is None:
        recipients = [_sanitize_header_value(r) for r in DEFAULT_RECIPIENT.replace(';', ',').split(',') if r.strip()]
    elif isinstance(recipients, str):
        recipients = [_sanitize_header_value(r) for r in recipients.replace(';', ',').split(',') if r.strip()]
    elif isinstance(recipients, list):
        flat = []
        for r in recipients:
            if isinstance(r, str):
                flat.extend([_sanitize_header_value(item) for item in r.replace(';', ',').split(',') if item.strip()])
            else:
                flat.append(_sanitize_header_value(r))
        recipients = [x for x in flat if x]

    # 1. Try sending via local Windows Outlook App (no SMTP server configuration required!)
    if send_via_outlook_app(subject, body, recipients, is_html=is_html):
        return True

    # 2. Fallback to standard SMTP server
    try:
        msg = MIMEMultipart()
        msg['Subject'] = subject
        msg['From'] = SMTP_SENDER
        msg['To'] = ", ".join(recipients)

        mime_type = 'html' if is_html else 'plain'
        msg.attach(MIMEText(body, mime_type, 'utf-8'))

        server = smtplib.SMTP(SMTP_SERVER, SMTP_PORT, timeout=5)
        server.sendmail(SMTP_SENDER, recipients, msg.as_string())
        server.quit()
        print(f"Email sent successfully via SMTP: {subject} to {recipients}")
        return True
    except Exception as e:
        print(f"SMTP notification warning ({e}). Logging alert to fallback log.")
        log_alert_fallback(subject, body, recipients)
        return False

from domain_metrics import (
    classify_wmu_bucket as _classify_wmu_bucket,
    compute_ticket_tons_and_lbs as _compute_ticket_tons_and_lbs,
    get_facility_holidays,
)


def compute_daily_eod_metrics(conn, target_date=None, include_saturdays=None, skip_auto_sync=False, skip_history=False):
    """
    Computes daily operations and historical metrics based on yellow entry tickets (truck_logs)
    and schedule for target_date:
    1. Multi-unit tonnage & volumes (Unit 35 Landfill, Unit 31 Pond Liquids + Gallons, STU Treatment Bays)
    2. Total Site Tonnage (Unit 35 + Unit 31; inbound STU bays excluded to avoid double-counting against STU->35 exits), loads received vs scheduled, and void count
    3. Unit 35 VOC compliance: weighted average VOC (ppm), VOC vs Non-VOC split, and Top VOC Drivers
    4. MTD & YTD Unit 35 Tonnage vs Monthly Budget & 352,100 T Permit Limit + Remaining Cap Space
    5. Trailing 30-day historical trend series for Chart.js
    6. Daily Profile Summary aggregated by profile
    7. LAS Action Items (Received Untested + Scheduled Unreceived)
    """
    from schedule_utils import calculate_las_tags
    from profile_services import (
        EFFECTIVE_EXPIRATION_DATE_SQL,
        EFFECTIVE_PROFILE_STATUS_SQL,
        resolve_effective_profile_state,
    )
    from tonnage_services import (
        auto_sync_tonnage_report_if_modified,
        get_authoritative_vpi_disposals_by_date,
        is_tonnage_report_row,
        sum_authoritative_vpi_tons,
    )

    if not skip_auto_sync:
        try:
            auto_sync_tonnage_report_if_modified(conn=conn)
        except Exception as sync_ex:
            print(f"Warning auto-syncing Tonnage Report in compute_daily_eod_metrics: {sync_ex}")

    if not target_date:
        target_date = datetime.now().strftime('%Y-%m-%d')

    from datetime import date, timedelta
    dt = datetime.strptime(target_date, '%Y-%m-%d')
    year_month = dt.strftime('%Y-%m')
    first_day_of_month = f"{year_month}-01"
    hist_window_start = min(first_day_of_month, (dt - timedelta(days=45)).strftime('%Y-%m-%d'))

    # --- 1. Targeted Profiles & Waste Acceptance Metadata (avoid 33k+ full-table scan) ---
    needed_profs = set()
    try:
        for r in conn.execute("SELECT DISTINCT TRIM(UPPER(profile_number)) FROM daily_schedule WHERE schedule_date = ? AND profile_number IS NOT NULL", (target_date,)).fetchall():
            if r[0]:
                needed_profs.add(r[0])
        for r in conn.execute("SELECT DISTINCT TRIM(UPPER(profile_number)) FROM truck_logs WHERE date_received >= ? AND date_received <= ? AND profile_number IS NOT NULL", (hist_window_start, target_date)).fetchall():
            if r[0]:
                needed_profs.add(r[0])
        for r in conn.execute("SELECT DISTINCT TRIM(UPPER(inb_prof)) FROM vpi_disposal_log WHERE processed_date = ? AND inb_prof IS NOT NULL", (target_date,)).fetchall():
            if r[0]:
                needed_profs.add(r[0])
    except Exception:
        pass
    expanded_profs = set(needed_profs)
    for pk in needed_profs:
        if pk.endswith('.0') and pk[:-2].isdigit():
            expanded_profs.add(pk[:-2])
        elif pk.isdigit():
            expanded_profs.add(f"{pk}.0")
    sorted_profs = sorted(expanded_profs)

    profile_gen_map = {}
    profile_win_map = {}
    profile_voc_map = {}
    profile_map = {}
    wa_map = {}
    wa_row_map = {}
    if sorted_profs:
        for chunk_i in range(0, len(sorted_profs), 900):
            chunk = sorted_profs[chunk_i:chunk_i + 900]
            ph = ','.join(['?'] * len(chunk))
            prof_rows = conn.execute(f'''
                SELECT profile_number, generator, win_code, voc_percentage, status, expiration_date, special_handling, is_user_modified,
                       last_modified_date, last_modified_epoch
                FROM profiles
                WHERE TRIM(UPPER(profile_number)) IN ({ph})
                ORDER BY COALESCE(is_user_modified, 0) DESC, rowid DESC
            ''', chunk).fetchall()
            for pr in prof_rows:
                key = str(pr['profile_number'] or '').strip().upper()
                if key.endswith('.0') and key[:-2].isdigit():
                    key = key[:-2]
                if key in profile_map:
                    continue
                profile_gen_map[key] = pr['generator'] or '---'
                profile_win_map[key] = pr['win_code'] or '---'
                voc_val = 0.0
                try:
                    if pr['voc_percentage'] is not None and str(pr['voc_percentage']).strip() not in ['', '?', 'NONE', 'TBD', 'NAN', 'NULL']:
                        voc_val = float(pr['voc_percentage'])
                except (ValueError, TypeError):
                    voc_val = 0.0
                profile_voc_map[key] = voc_val
                profile_map[key] = dict(pr)

            wa_rows = conn.execute(f'''
                SELECT profile_number, status, expiration_date, last_updated, status_updated_at, status_updated_epoch
                FROM waste_acceptance_log
                WHERE COALESCE(is_archived, 0) = 0 AND TRIM(UPPER(profile_number)) IN ({ph})
                ORDER BY id DESC
            ''', chunk).fetchall()
            for wa in wa_rows:
                key = str(wa['profile_number'] or '').strip().upper()
                if key not in wa_map:
                    wa_map[key] = wa['status']
                    wa_row_map[key] = dict(wa)

    # --- 2. Schedule for Target Date (deduplicated profile/WA join) ---
    sched_rows = conn.execute(f'''
        SELECT ds.*, 
               {EFFECTIVE_EXPIRATION_DATE_SQL} AS expiration_date, 
               {EFFECTIVE_PROFILE_STATUS_SQL} AS profile_status, 
               p.special_handling,
               p.voc_percentage AS profile_voc_percentage
        FROM daily_schedule ds
        LEFT JOIN profiles p ON p.rowid = (
            SELECT p2.rowid FROM profiles p2
            WHERE TRIM(UPPER(p2.profile_number)) = TRIM(UPPER(ds.profile_number))
            ORDER BY COALESCE(p2.is_user_modified, 0) DESC, p2.rowid DESC
            LIMIT 1
        )
        LEFT JOIN waste_acceptance_log w ON w.id = (
            SELECT w2.id FROM waste_acceptance_log w2
            WHERE TRIM(UPPER(w2.profile_number)) = TRIM(UPPER(ds.profile_number))
              AND COALESCE(w2.is_archived, 0) = 0
            ORDER BY w2.id DESC
            LIMIT 1
        )
        WHERE ds.schedule_date = ?
    ''', (target_date,)).fetchall()
    schedule_loads = [dict(s) for s in sched_rows]

    total_scheduled_loads = 0
    sched_by_profile = {}
    for s in schedule_loads:
        cnt = int(s.get('load_count') or 1)
        total_scheduled_loads += cnt
        p = str(s.get('profile_number') or '').strip().upper()
        if p.endswith('.0') and p[:-2].isdigit():
            p = p[:-2]
        sched_by_profile[p] = sched_by_profile.get(p, 0) + cnt

    # --- 3. Yellow Entry Trucks (truck_logs) for Target Date ---
    trucks_raw = conn.execute('''
        SELECT * FROM truck_logs
        WHERE date_received = ?
        ORDER BY CAST(load_number AS INTEGER) ASC, id ASC
    ''', (target_date,)).fetchall()

    void_count = 0
    active_trucks = []
    for tr in trucks_raw:
        t_dict = dict(tr)
        stat = str(t_dict.get('test_status') or '').strip().upper()
        if stat in ('VOID', 'VOIDED'):
            void_count += 1
        elif stat == 'REJECTED':
            continue
        else:
            active_trucks.append(t_dict)

    u35_tons = 0.0
    u35_loads = 0
    u35_voc_tons = 0.0
    u35_voc_loads = 0
    u35_non_voc_tons = 0.0
    u35_non_voc_loads = 0
    u35_voc_x_tons = 0.0

    u31_tons = 0.0
    u31_loads = 0
    u31_gallons = 0.0
    u31_sg_tons_sum = 0.0

    stu_tons = 0.0
    stu_loads = 0

    prof_voc_prod = {}
    prof_u35_tons = {}
    prof_u35_loads = {}
    prof_daily_agg = {}

    received_profiles_set = set()
    received_untested = []

    for t in active_trucks:
        tons, lbs = _compute_ticket_tons_and_lbs(
            t.get('net_weight'), t.get('gross_weight'), t.get('exit_weight'), t.get('test_status')
        )

        prof = str(t.get('profile_number') or '').strip().upper()
        if prof.endswith('.0') and prof[:-2].isdigit():
            prof = prof[:-2]
        received_profiles_set.add(prof)

        win = str(t.get('win_code') or profile_win_map.get(prof, '')).strip().upper()
        bucket = _classify_wmu_bucket(t.get('cell_location'), win)
        is_u31 = (bucket == 'U31')
        is_stu = (bucket == 'STU')
        is_u35 = (bucket == 'U35')

        # SG for liquids
        sg_raw = t.get('specific_gravity')
        try:
            sg_val = float(sg_raw) if sg_raw is not None else 1.0
            if sg_val <= 0: sg_val = 1.0
        except (ValueError, TypeError):
            sg_val = 1.0

        # VOC
        meas_voc = t.get('measured_voc')
        if meas_voc is not None and str(meas_voc).strip() not in ['', '?', 'NONE', 'TBD', 'NAN', 'NULL']:
            try:
                voc_val = float(meas_voc)
            except (ValueError, TypeError):
                voc_val = profile_voc_map.get(prof, 0.0)
        else:
            voc_val = profile_voc_map.get(prof, 0.0)

        gallons = 0.0
        if is_u31:
            gallons = (lbs / (sg_val * 8.33)) if lbs > 0 else 0.0
            u31_tons += tons
            u31_loads += 1
            u31_gallons += gallons
            u31_sg_tons_sum += (sg_val * tons)
        elif is_stu:
            stu_tons += tons
            stu_loads += 1
        else:
            u35_tons += tons
            u35_loads += 1
            if voc_val > 0:
                u35_voc_tons += tons
                u35_voc_loads += 1
            else:
                u35_non_voc_tons += tons
                u35_non_voc_loads += 1

            prod = (voc_val * tons)
            u35_voc_x_tons += prod
            prof_voc_prod[prof] = prof_voc_prod.get(prof, 0.0) + prod
            prof_u35_tons[prof] = prof_u35_tons.get(prof, 0.0) + tons
            prof_u35_loads[prof] = prof_u35_loads.get(prof, 0) + 1

        # Profile daily aggregation
        if prof not in prof_daily_agg:
            prof_daily_agg[prof] = {
                'profile_number': prof,
                'generator': profile_gen_map.get(prof, t.get('generator') or '---'),
                'win_code': win or profile_win_map.get(prof, '---'),
                'loads': 0,
                'total_tons': 0.0,
                'u35_tons': 0.0,
                'u31_tons': 0.0,
                'stu_tons': 0.0,
                'gallons': 0.0,
                'voc_prod_sum': 0.0,
                'default_voc': voc_val
            }
        pa = prof_daily_agg[prof]
        pa['loads'] += 1
        pa['total_tons'] += tons
        if is_u35:
            pa['u35_tons'] += tons
            pa['voc_prod_sum'] += (voc_val * tons)
        elif is_u31:
            pa['u31_tons'] += tons
            pa['gallons'] += gallons
        elif is_stu:
            pa['stu_tons'] += tons

        # LAS evaluation for this received load
        p_info = profile_map.get(prof, {})
        wa_info = wa_row_map.get(prof, {})
        eff_status, eff_exp = resolve_effective_profile_state(p_info, wa_info)
        eval_load = {
            'profile_number': prof,
            'routing_code': p_info.get('win_code', t.get('win_code', '')),
            'special_notes': t.get('notes', ''),
            'special_handling': p_info.get('special_handling', ''),
            'profile_status': eff_status,
            'expiration_date': eff_exp,
            'voc_level': str(t.get('voc_percentage', '')),
            'profile_voc_percentage': p_info.get('voc_percentage'),
            'date_received': target_date,
        }
        tags = calculate_las_tags(eval_load, reference_date=target_date)
        is_approved = (eff_status in ['A', 'ACTIVE', 'APPROVED', 'RECERTIFIED', 'COMPLETE', 'RELEASED'] and 'LAS RECERT' not in tags)
        if len(tags) > 0 and not is_approved:
            t['las_tags'] = tags
            t['generator'] = p_info.get('generator', t.get('generator', ''))
            received_untested.append(t)

    # Evaluate Scheduled LAS Loads Not Received
    scheduled_unreceived = []
    for s in schedule_loads:
        p_key = str(s.get('profile_number') or '').strip().upper()
        if p_key.endswith('.0') and p_key[:-2].isdigit():
            p_key = p_key[:-2]
        tags = calculate_las_tags(s, reference_date=target_date)
        if len(tags) > 0 and p_key not in received_profiles_set:
            s['las_tags'] = tags
            scheduled_unreceived.append(s)

    # Unit 35 Bulk vs VPI Drum/Put Pile Split
    u35_bulk_tons = u35_tons
    u35_bulk_loads = u35_loads

    vpi_drum_tons = 0.0
    vpi_drum_count = 0
    vpi_put_pile_tons = 0.0
    vpi_put_pile_count = 0
    try:
        auth_daily_vpi = get_authoritative_vpi_disposals_by_date(conn, target_date, target_date).get(target_date, {})
        vpi_rows = auth_daily_vpi.get('rows', [])

        for vr in vpi_rows:
            is_report = is_tonnage_report_row(vr.get('batch_id', ''), vr.get('inb_prof', ''))
            cat = str(vr.get('item_category') or '').strip().upper()
            w_tons = float(vr.get('weight_tons') or 0.0)
            v_ppm = float(vr.get('voc_ppm') or 0.0)
            v_prod = float(vr.get('voc_weight_product') or (w_tons * v_ppm))
            prof = str(vr.get('inb_prof') or '').strip().upper()
            if is_report:
                prof = 'STU-DRUMS'
            elif not prof:
                prof = 'STU-PUT-PILE' if cat == 'PUT_PILE' else 'WIN-DRUM'

            if cat == 'PUT_PILE':
                vpi_put_pile_count += 1
                vpi_put_pile_tons += w_tons
            else:
                vpi_drum_count += 1
                vpi_drum_tons += w_tons

            u35_tons += w_tons
            if v_ppm > 0:
                u35_voc_tons += w_tons
                u35_voc_loads += 1
            else:
                u35_non_voc_tons += w_tons
                u35_non_voc_loads += 1

            u35_voc_x_tons += v_prod
            prof_voc_prod[prof] = prof_voc_prod.get(prof, 0.0) + v_prod
            prof_u35_tons[prof] = prof_u35_tons.get(prof, 0.0) + w_tons
            prof_u35_loads[prof] = prof_u35_loads.get(prof, 0) + 1

            if prof not in prof_daily_agg:
                default_gen = (
                    'STU Tonnage to 35 (Tonnage Report)'
                    if is_report
                    else ('STU Cell 34 Put Pile' if cat == 'PUT_PILE' else 'WIN Drum Inventory')
                )
                default_win = 'STU->35' if is_report else (vr.get('process_type') or 'DRUM')
                prof_daily_agg[prof] = {
                    'profile_number': prof,
                    'generator': default_gen if is_report else profile_gen_map.get(prof, default_gen),
                    'win_code': default_win if is_report else profile_win_map.get(prof, default_win),
                    'loads': 0,
                    'total_tons': 0.0,
                    'u35_tons': 0.0,
                    'u31_tons': 0.0,
                    'stu_tons': 0.0,
                    'gallons': 0.0,
                    'voc_prod_sum': 0.0,
                    'default_voc': v_ppm
                }
            pa = prof_daily_agg[prof]
            pa['loads'] += 1
            pa['total_tons'] += w_tons
            pa['u35_tons'] += w_tons
            pa['voc_prod_sum'] += v_prod
    except Exception as vpx:
        print(f"Warning calculating VPI daily disposal metrics: {vpx}")

    vpi_total_est_tons = round(vpi_drum_tons + vpi_put_pile_tons, 4)
    vpi_items_count = vpi_drum_count + vpi_put_pile_count

    # Unit 35 VOC & Top Drivers
    u35_weighted_voc_ppm = round(u35_voc_x_tons / u35_tons, 2) if u35_tons > 0 else 0.0
    u31_avg_sg = round(u31_sg_tons_sum / u31_tons, 2) if u31_tons > 0 else 1.0
    # Exclude inbound STU bays from Site Total (counted once when transferred/placed in U35)
    total_site_tons = round(u35_tons + u31_tons, 2)
    total_received_loads = len(active_trucks)

    top_voc_drivers = []
    for prof, prod in sorted(prof_voc_prod.items(), key=lambda x: x[1], reverse=True):
        if prod > 0:
            p_tons = prof_u35_tons.get(prof, 0.0)
            p_avg_voc = round(prod / p_tons, 1) if p_tons > 0 else 0.0
            share = round((prod / u35_voc_x_tons) * 100, 1) if u35_voc_x_tons > 0 else 0.0
            top_voc_drivers.append({
                'profile_number': prof,
                'generator': profile_gen_map.get(prof, '---'),
                'win_code': profile_win_map.get(prof, '---'),
                'tons': round(p_tons, 2),
                'loads': prof_u35_loads.get(prof, 0),
                'avg_voc_ppm': p_avg_voc,
                'voc_weight_product': round(prod, 2),
                'share_pct': share
            })

    # Daily Profile Summary
    profile_summary = []
    for prof, item in prof_daily_agg.items():
        avg_voc = round(item['voc_prod_sum'] / item['u35_tons'], 1) if item['u35_tons'] > 0 else item['default_voc']
        profile_summary.append({
            'profile_number': prof,
            'generator': item['generator'],
            'win_code': item['win_code'],
            'loads': item['loads'],
            'total_tons': round(item['total_tons'], 2),
            'u35_tons': round(item['u35_tons'], 2),
            'u31_tons': round(item['u31_tons'], 2),
            'stu_tons': round(item['stu_tons'], 2),
            'gallons': round(item['gallons'], 0),
            'avg_voc_ppm': round(avg_voc, 2)
        })
    profile_summary.sort(key=lambda x: x['total_tons'], reverse=True)

    # --- 4. Permit Cap Burndown, Safe Daily Operating Pace & Annual Cap Space ---
    yr = dt.year
    month = dt.month
    month_name = dt.strftime('%B')
    first_of_month = f"{yr}-{month:02d}-01"
    q4_start_date = f"{yr}-10-01"

    annual_cap = 352100.0
    q1_q3_actual = 300142.77
    q4_initial_cap = 51957.23
    db_inc_sat = 0
    buffer_space_tons = 0.0
    month_alloc_key = f"month_alloc_{yr}_{month:02d}"
    custom_month_target = None
    try:
        for c_row in conn.execute("SELECT config_key, config_val FROM tonnage_q4_config").fetchall():
            k = c_row['config_key']
            v = float(c_row['config_val'])
            if k == 'annual_cap': annual_cap = v
            elif k == 'q1_q3_actual': q1_q3_actual = v
            elif k == 'q4_initial_cap_space': q4_initial_cap = v
            elif k == 'include_saturdays': db_inc_sat = int(v)
            elif k == 'buffer_space_tons': buffer_space_tons = max(0.0, v)
            elif k == month_alloc_key: custom_month_target = max(0.0, v)
    except Exception:
        pass

    if include_saturdays is None:
        include_saturdays = bool(db_inc_sat)
    else:
        if isinstance(include_saturdays, str):
            include_saturdays = include_saturdays.lower() in ('1', 'true', 'yes')
        else:
            include_saturdays = bool(include_saturdays)

    def _calc_tons(rows):
        u35_t = 0.0
        site_t = 0.0
        for r in rows:
            t_status = r['test_status'] if 'test_status' in r.keys() else None
            t_tons, _ = _compute_ticket_tons_and_lbs(
                r['net_weight'], r['gross_weight'], r['exit_weight'], t_status
            )
            bucket = _classify_wmu_bucket(r['cell_location'])
            # Inbound STU scale tickets are tracked at bay entry only; Permit Disposal counts U35 + U31
            if bucket != 'STU':
                site_t += t_tons
            if bucket == 'U35':
                u35_t += t_tons
        return u35_t, site_t

    # Month-to-Date (MTD) Actuals
    mtd_rows = conn.execute('''
        SELECT cell_location, net_weight, gross_weight, exit_weight, test_status
        FROM truck_logs
        WHERE date_received >= ? AND date_received <= ?
          AND UPPER(COALESCE(test_status, '')) NOT IN ('VOID', 'VOIDED', 'REJECTED')
    ''', (first_of_month, target_date)).fetchall()
    mtd_u35_tons, mtd_site_tons = _calc_tons(mtd_rows)

    try:
        vpi_mtd_tons = sum_authoritative_vpi_tons(conn, first_of_month, target_date, end_exclusive=False)
    except Exception:
        vpi_mtd_tons = 0.0

    mtd_u35_tons = round(mtd_u35_tons + vpi_mtd_tons, 2)
    mtd_site_tons = round(mtd_site_tons + vpi_mtd_tons, 2)

    remaining_months = max(1, 12 - month + 1)

    if month >= 10:
        # Q4 Mode: Track against Q4 cap and Q1-Q3 actual baseline
        prior_q4_rows = conn.execute('''
            SELECT cell_location, net_weight, gross_weight, exit_weight, test_status
            FROM truck_logs
            WHERE date_received >= ? AND date_received < ?
              AND UPPER(COALESCE(test_status, '')) NOT IN ('VOID', 'VOIDED', 'REJECTED')
        ''', (q4_start_date, first_of_month)).fetchall()
        prior_q4_u35, _ = _calc_tons(prior_q4_rows)
        try:
            prior_q4_u35 += sum_authoritative_vpi_tons(conn, q4_start_date, first_of_month, end_exclusive=True)
        except Exception:
            pass

        cap_at_start_of_month = max(0.0, q4_initial_cap - prior_q4_u35)
        auto_month_target = round(cap_at_start_of_month / remaining_months, 2)
        if custom_month_target is not None and custom_month_target > 0:
            month_safe_target = round(custom_month_target, 2)
            is_custom_alloc = True
            future_reserve = max(0.0, cap_at_start_of_month - month_safe_target)
            if remaining_months > 1:
                month_alloc_subtext = f"Custom target ({future_reserve:,.1f}t reserved for remaining months)"
            else:
                month_alloc_subtext = f"Custom target ({month_safe_target:,.1f}t final month cap)"
        elif buffer_space_tons > 0:
            is_custom_alloc = False
            cap_pool = max(0.0, cap_at_start_of_month - buffer_space_tons)
            month_safe_target = round(cap_pool / remaining_months, 2)
            month_alloc_subtext = f"Even split ({buffer_space_tons:,.0f}t buffer reserved)"
        else:
            is_custom_alloc = False
            month_safe_target = auto_month_target
            month_alloc_subtext = f"Even split across {remaining_months} remaining months in {yr}"

        month_remaining = round(month_safe_target - mtd_u35_tons, 2)
        month_pct = round((mtd_u35_tons / month_safe_target) * 100, 1) if month_safe_target > 0 else 0.0

        q4_u35_tons = round(prior_q4_u35 + mtd_u35_tons, 2)
        q4_burned_pct = round((q4_u35_tons / q4_initial_cap) * 100, 1) if q4_initial_cap > 0 else 0.0
        q4_cap_remaining = round(q4_initial_cap - q4_u35_tons, 2)

        ytd_u35_tons = round(q1_q3_actual + q4_u35_tons, 2)
        ytd_cap_remaining = round(annual_cap - ytd_u35_tons, 2)
        ytd_cap_pct = round((ytd_u35_tons / annual_cap) * 100, 2)
    else:
        # Q1-Q3 Mode: Prior actuals within current year
        year_start_date = f"{yr}-01-01"
        prior_year_rows = conn.execute('''
            SELECT cell_location, net_weight, gross_weight, exit_weight, test_status
            FROM truck_logs
            WHERE date_received >= ? AND date_received < ?
              AND UPPER(COALESCE(test_status, '')) NOT IN ('VOID', 'VOIDED', 'REJECTED')
        ''', (year_start_date, first_of_month)).fetchall()
        prior_year_u35, _ = _calc_tons(prior_year_rows)
        try:
            prior_year_u35 += sum_authoritative_vpi_tons(conn, year_start_date, first_of_month, end_exclusive=True)
        except Exception:
            pass

        cap_at_start_of_month = max(0.0, annual_cap - prior_year_u35)
        auto_month_target = round(cap_at_start_of_month / remaining_months, 2)
        if custom_month_target is not None and custom_month_target > 0:
            month_safe_target = round(custom_month_target, 2)
            is_custom_alloc = True
            future_reserve = max(0.0, cap_at_start_of_month - month_safe_target)
            if remaining_months > 1:
                month_alloc_subtext = f"Custom target ({future_reserve:,.1f}t reserved for remaining months)"
            else:
                month_alloc_subtext = f"Custom target ({month_safe_target:,.1f}t final month cap)"
        elif buffer_space_tons > 0:
            is_custom_alloc = False
            cap_pool = max(0.0, cap_at_start_of_month - buffer_space_tons)
            month_safe_target = round(cap_pool / remaining_months, 2)
            month_alloc_subtext = f"Even split ({buffer_space_tons:,.0f}t buffer reserved)"
        else:
            is_custom_alloc = False
            month_safe_target = auto_month_target
            month_alloc_subtext = f"Even split across {remaining_months} remaining months in {yr}"

        month_remaining = round(month_safe_target - mtd_u35_tons, 2)
        month_pct = round((mtd_u35_tons / month_safe_target) * 100, 1) if month_safe_target > 0 else 0.0

        q4_u35_tons = 0.0
        q4_burned_pct = 0.0
        q4_cap_remaining = q4_initial_cap

        ytd_u35_tons = round(prior_year_u35 + mtd_u35_tons, 2)
        ytd_cap_remaining = round(annual_cap - ytd_u35_tons, 2)
        ytd_cap_pct = round((ytd_u35_tons / annual_cap) * 100, 2)

    # Operating Days & Daily Safe Pace
    facility_holidays = get_facility_holidays(yr)
    cur_date = dt.date()
    end_of_year = date(yr, 12, 31)
    max_weekday = 5 if include_saturdays else 4

    remaining_operating_days = 0
    remaining_operating_days_after_today = 0
    temp_date = cur_date
    while temp_date <= end_of_year:
        if temp_date.isoformat() not in facility_holidays and temp_date.weekday() <= max_weekday:
            remaining_operating_days += 1
            if temp_date > cur_date:
                remaining_operating_days_after_today += 1
        temp_date += timedelta(days=1)

    remaining_operating_days = max(1, remaining_operating_days)
    remaining_operating_days_after_today = max(1, remaining_operating_days_after_today)

    if buffer_space_tons > 0:
        cap_before_today = max(0.0, (ytd_cap_remaining - buffer_space_tons) + u35_tons)
        forward_cap = max(0.0, ytd_cap_remaining - buffer_space_tons)
    else:
        cap_before_today = max(0.0, ytd_cap_remaining + u35_tons)
        forward_cap = max(0.0, ytd_cap_remaining)

    daily_safe_pace = round(cap_before_today / remaining_operating_days, 1)
    today_pace_diff = round(u35_tons - daily_safe_pace, 1)
    forward_daily_safe_pace = round(forward_cap / remaining_operating_days_after_today, 1)

    workweek_label = "6-Day (Mon–Sat)" if include_saturdays else "5-Day (Mon–Fri)"
    schedule_mode = "6day" if include_saturdays else "5day"

    # --- 5. Trailing 30-Day Historical Trend Series ---
    historical_trend = []
    if not skip_history:
        active_dates_rows = conn.execute('''
            SELECT DISTINCT date_received
            FROM truck_logs
            WHERE date_received <= ? AND UPPER(COALESCE(test_status, '')) NOT IN ('VOID', 'VOIDED', 'REJECTED')
            ORDER BY date_received DESC
            LIMIT 30
        ''', (target_date,)).fetchall()

        historical_dates = sorted([r['date_received'] for r in active_dates_rows if r['date_received']])
        try:
            vpi_dates = conn.execute('''
                SELECT DISTINCT processed_date FROM vpi_disposal_log
                WHERE processed_date <= ?
                ORDER BY processed_date DESC LIMIT 30
            ''', (target_date,)).fetchall()
            for vd in vpi_dates:
                d_val = vd['processed_date']
                if d_val and d_val not in historical_dates:
                    historical_dates.append(d_val)
        except Exception:
            pass

        if target_date not in historical_dates:
            historical_dates.append(target_date)
        historical_dates = sorted(historical_dates)[-30:]

        if historical_dates:
            min_d = historical_dates[0]
            max_d = historical_dates[-1]
            hist_loads = conn.execute('''
                SELECT date_received, cell_location, net_weight, gross_weight, exit_weight, test_status, measured_voc, profile_number
                FROM truck_logs
                WHERE date_received >= ? AND date_received <= ?
                  AND UPPER(COALESCE(test_status, '')) NOT IN ('VOID', 'VOIDED', 'REJECTED')
                ORDER BY date_received ASC
            ''', (min_d, max_d)).fetchall()

            loads_by_d = defaultdict(list)
            for hl in hist_loads:
                loads_by_d[hl['date_received']].append(hl)

            try:
                auth_vpi_hist = get_authoritative_vpi_disposals_by_date(conn, min_d, max_d, end_exclusive=False)
            except Exception:
                auth_vpi_hist = {}

            cum_u35 = 0.0
            for d in historical_dates:
                d_u35 = 0.0
                d_u31 = 0.0
                d_stu = 0.0
                d_voc_prod = 0.0
                for l in loads_by_d.get(d, []):
                    lt, _ = _compute_ticket_tons_and_lbs(l['net_weight'], l['gross_weight'], l['exit_weight'], l['test_status'])
                    p_clean = str(l['profile_number'] or '').strip().upper()
                    if p_clean.endswith('.0') and p_clean[:-2].isdigit():
                        p_clean = p_clean[:-2]
                    bucket = _classify_wmu_bucket(l['cell_location'], profile_win_map.get(p_clean))

                    if bucket == 'U31':
                        d_u31 += lt
                    elif bucket == 'STU':
                        d_stu += lt
                    else:
                        d_u35 += lt
                        v_val = l['measured_voc']
                        if v_val is not None and str(v_val).strip() not in ['', '?', 'NONE', 'TBD', 'NAN', 'NULL']:
                            try:
                                v_num = float(v_val)
                            except Exception:
                                v_num = profile_voc_map.get(p_clean, 0.0)
                        else:
                            v_num = profile_voc_map.get(p_clean, 0.0)
                        d_voc_prod += (v_num * lt)

                vpi_day_summary = auth_vpi_hist.get(d)
                if vpi_day_summary:
                    d_u35 += vpi_day_summary['total_tons']
                    d_voc_prod += vpi_day_summary['voc_product']

                cum_u35 += d_u35
                d_voc_ppm = round(d_voc_prod / d_u35, 2) if d_u35 > 0 else 0.0
                historical_trend.append({
                    'date': d,
                    'u35_tons': round(d_u35, 2),
                    'u31_tons': round(d_u31, 2),
                    'stu_tons': round(d_stu, 2),
                    'total_tons': round(d_u35 + d_u31, 2),
                    'cum_u35_tons': round(cum_u35, 2),
                    'voc_ppm': d_voc_ppm
                })

    return {
        'target_date': target_date,
        'year_month': year_month,
        # Multi-unit daily metrics
        'total_site_tons': total_site_tons,
        'permit_disposal_tons': total_site_tons,
        'total_inbound_tons': round(u35_tons + u31_tons + stu_tons, 2),
        'total_received_loads': total_received_loads,
        'total_scheduled_loads': total_scheduled_loads,
        'void_count': void_count,
        'u35_tons': round(u35_tons, 2),
        'u35_loads': u35_loads,
        'u35_bulk_tons': round(u35_bulk_tons, 2),
        'u35_bulk_loads': u35_bulk_loads,
        'vpi_drum_tons': round(vpi_drum_tons, 2),
        'vpi_drum_count': vpi_drum_count,
        'vpi_put_pile_tons': round(vpi_put_pile_tons, 2),
        'vpi_put_pile_count': vpi_put_pile_count,
        'vpi_total_est_tons': round(vpi_total_est_tons, 2),
        'vpi_items_count': vpi_items_count,
        'u31_tons': round(u31_tons, 2),
        'u31_loads': u31_loads,
        'u31_gallons': round(u31_gallons, 1),
        'u31_avg_sg': u31_avg_sg,
        'stu_tons': round(stu_tons, 2),
        'stu_loads': stu_loads,
        # VOC compliance
        'u35_weighted_voc_ppm': u35_weighted_voc_ppm,
        'u35_voc_tons': round(u35_voc_tons, 2),
        'u35_voc_loads': u35_voc_loads,
        'u35_non_voc_tons': round(u35_non_voc_tons, 2),
        'u35_non_voc_loads': u35_non_voc_loads,
        'top_voc_drivers': top_voc_drivers,
        # Permit Cap Burndown, Safe Daily Pace & Annual Cap Space
        'month_name': month_name,
        'remaining_months': remaining_months,
        'month_safe_target': month_safe_target,
        'auto_month_target': auto_month_target,
        'cap_at_start_of_month': round(cap_at_start_of_month, 2),
        'is_custom_alloc': is_custom_alloc,
        'custom_month_target': round(custom_month_target, 2) if is_custom_alloc and custom_month_target is not None else None,
        'buffer_space_tons': round(buffer_space_tons, 2),
        'month_alloc_subtext': month_alloc_subtext,
        'target_date': target_date,
        'month_remaining': month_remaining,
        'month_pct': month_pct,
        'mtd_u35_tons': mtd_u35_tons,
        'mtd_site_tons': mtd_site_tons,
        'monthly_budget': month_safe_target,  # backward compatibility
        'mtd_remaining': month_remaining,     # backward compatibility
        'mtd_pct': month_pct,                 # backward compatibility
        'annual_cap': annual_cap,
        'q1_q3_actual': q1_q3_actual,
        'q4_u35_tons': q4_u35_tons,
        'q4_initial_cap': q4_initial_cap,
        'q4_burned_pct': q4_burned_pct,
        'q4_cap_remaining': q4_cap_remaining,
        'ytd_u35_tons': ytd_u35_tons,
        'ytd_cap_remaining': ytd_cap_remaining,
        'ytd_cap_pct': ytd_cap_pct,
        'remaining_operating_days': remaining_operating_days,
        'remaining_operating_days_after_today': remaining_operating_days_after_today,
        'daily_safe_pace': daily_safe_pace,
        'today_pace_diff': today_pace_diff,
        'cap_before_today': round(cap_before_today, 2),
        'forward_daily_safe_pace': forward_daily_safe_pace,
        'include_saturdays': 1 if include_saturdays else 0,
        'workweek_label': workweek_label,
        'schedule_mode': schedule_mode,
        # Daily Profile Summary & LAS
        'profile_summary': profile_summary,
        'received_untested': received_untested,
        'scheduled_unreceived': scheduled_unreceived,
        # Trailing Historical Trend Series
        'historical_trend': historical_trend
    }

def build_eod_digest_html(target_date=None, metrics=None):
    """
    Builds the complete HTML email body for the Unified EOD Operations & LAS Digest
    in the 68BL Industrial Flush Ledger design language (Outlook-compatible tables).
    Returns (subject, html_body, metrics_dict).
    """
    from contextlib import closing
    from database import get_db_connection
    import html as _html

    if not target_date:
        target_date = datetime.now().strftime('%Y-%m-%d')

    if metrics is None:
        with closing(get_db_connection()) as conn:
            metrics = compute_daily_eod_metrics(conn, target_date)

    m = metrics
    gen_time = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    _esc = lambda v: _html.escape(str(v if v is not None else ''), quote=True)

    sans_font = "-apple-system, BlinkMacSystemFont, Segoe UI, Roboto, Arial, sans-serif"
    mono_font = "Consolas, Menlo, Courier New, monospace"

    subject = (
        f"[EOD REPORT] Daily Operations & LAS Digest - {target_date} "
        f"({m['total_received_loads']} Loads | {m['total_site_tons']:,.2f} Tons | Unit 35 VOC: {m['u35_weighted_voc_ppm']} ppm)"
    )

    def _section_bar(title_text, margin_top='18px'):
        return (
            f"<table width='100%' cellpadding='0' cellspacing='0' style='width:100%; border-collapse:collapse; margin-top:{margin_top}; margin-bottom:10px;'>"
            "<tr>"
            "<td style='background-color:#F8FAFC; border-top:1px solid #CBD5E1; border-bottom:1px solid #CBD5E1; border-right:1px solid #CBD5E1; border-left:3px solid #970000; "
            f"padding:7px 12px; font-family:{sans_font}; font-size:11px; font-weight:700; text-transform:uppercase; letter-spacing:0.05em; color:#0F172A;'>"
            f"{_esc(title_text)}"
            "</td>"
            "</tr>"
            "</table>"
        )

    th_style = (
        f"padding:7px 9px; background-color:#F1F5F9; color:#475569; font-family:{sans_font}; font-size:10.5px; "
        "font-weight:700; text-transform:uppercase; letter-spacing:0.04em; border-top:1px solid #CBD5E1; border-bottom:2px solid #CBD5E1;"
    )

    h = []
    h.append(
        "<!DOCTYPE html><html><head><meta charset='utf-8'></head>"
        f"<body style='margin:0; padding:16px; font-family:{sans_font}; background-color:#F5F6F8; color:#111827;'>"
    )

    # Outer Flush Sheet Container
    h.append(
        "<div style='max-width:900px; margin:0 auto; background-color:#FFFFFF; border:1px solid #CBD5E1;'>"
    )

    # Header Command Strip (#1B202A dark slate with 4px #970000 top accent bar)
    h.append(
        "<table width='100%' cellpadding='0' cellspacing='0' style='width:100%; border-collapse:collapse; background-color:#1B202A; border-top:4px solid #970000; border-bottom:1px solid #334155;'>"
        "<tr>"
        "<td style='padding:14px 20px; vertical-align:middle;'>"
        f"<div style='font-family:{sans_font}; font-size:10.5px; font-weight:700; text-transform:uppercase; letter-spacing:0.06em; color:#FCA5A5; margin-bottom:4px;'>CLEAN HARBORS 68BL &bull; BUTTONWILLOW</div>"
        f"<div style='font-family:{sans_font}; font-size:17px; font-weight:700; color:#FFFFFF; letter-spacing:-0.01em; margin:0;'>Clean Harbors Buttonwillow &mdash; Daily Operations &amp; LAS Digest</div>"
        "</td>"
        "<td style='padding:14px 20px; text-align:right; vertical-align:middle; white-space:nowrap;'>"
        f"<div style='display:inline-block; background-color:#0F172A; border:1px solid #334155; color:#F8FAFC; font-family:{mono_font}; font-size:12px; font-weight:700; padding:3px 9px; border-radius:4px;'>{_esc(target_date)}</div>"
        f"<div style='font-family:{mono_font}; font-size:10.5px; color:#94A3B8; margin-top:5px;'>Generated {_esc(gen_time)}</div>"
        "</td>"
        "</tr>"
        "</table>"
    )

    h.append("<div style='padding:18px 20px;'>")

    # SECTION 1: Daily Operations & Multi-Unit Volume (4-Column Flush KPI Strip)
    h.append(_section_bar("1. Daily Operations & Multi-Unit Volume", margin_top="0px"))
    u35_sub = f"<strong style='color:#0F172A;'>{m['u35_loads']}</strong> loads received"
    if m.get('vpi_total_est_tons', 0) > 0:
        u35_sub = (
            f"<div><strong style='color:#0F172A;'>{m['u35_bulk_loads']}</strong> bulk scale ({m['u35_bulk_tons']:,.2f} t)</div>"
            f"<div style='font-size:11px; color:#64748B; margin-top:2px;'>~{m['vpi_total_est_tons']:,.2f} t Est. ({m['vpi_drum_count']} drums, {m['vpi_put_pile_count']} piles)</div>"
        )
    kpi_lbl = f"font-family:{sans_font}; font-size:10px; font-weight:700; text-transform:uppercase; letter-spacing:0.05em; color:#64748B; margin-bottom:4px;"
    kpi_val = f"font-family:{mono_font}; font-size:20px; font-weight:700; color:#0F172A; line-height:1.15; margin-bottom:4px;"
    kpi_sub = f"font-family:{sans_font}; font-size:11.5px; color:#475569; line-height:1.35;"

    h.append("<table width='100%' cellpadding='0' cellspacing='0' style='width:100%; border-collapse:collapse; border:1px solid #CBD5E1; background-color:#F8FAFC; margin-bottom:14px;'>")
    h.append("<tr>")
    h.append(
        f"<td style='padding:10px 12px; width:25%; vertical-align:top; border-right:1px solid #E2E8F0;'>"
        f"<div style='{kpi_lbl}'>Permit Disposal (U35 + U31)</div>"
        f"<div style='{kpi_val} color:#15803D;'>{m['total_received_loads']} <span style='font-size:12px; font-weight:600; color:#64748B;'>/ {m['total_scheduled_loads']} sched</span></div>"
        f"<div style='{kpi_sub}'><strong style='color:#0F172A;'>{m['total_site_tons']:,.2f}</strong> Permit Disposal Tons ({m['void_count']} voids)</div>"
        "</td>"
    )
    h.append(
        f"<td style='padding:10px 12px; width:25%; vertical-align:top; border-right:1px solid #E2E8F0;'>"
        f"<div style='{kpi_lbl}'>Unit 35 Landfill</div>"
        f"<div style='{kpi_val}'>{m['u35_tons']:,.2f} <span style='font-size:12px; font-weight:600; color:#64748B;'>t</span></div>"
        f"<div style='{kpi_sub}'>{u35_sub}</div>"
        "</td>"
    )
    h.append(
        f"<td style='padding:10px 12px; width:25%; vertical-align:top; border-right:1px solid #E2E8F0;'>"
        f"<div style='{kpi_lbl}'>Unit 31 Pond Liquids</div>"
        f"<div style='{kpi_val} color:#0369A1;'>{m['u31_gallons']:,.0f} <span style='font-size:12px; font-weight:600; color:#64748B;'>gal</span></div>"
        f"<div style='{kpi_sub}'>{m['u31_tons']:,.2f} T ({m['u31_loads']} loads, Avg SG {m['u31_avg_sg']})</div>"
        "</td>"
    )
    h.append(
        f"<td style='padding:10px 12px; width:25%; vertical-align:top;'>"
        f"<div style='{kpi_lbl}'>STU / Treatment Bays</div>"
        f"<div style='{kpi_val}'>{m['stu_tons']:,.2f} <span style='font-size:12px; font-weight:600; color:#64748B;'>t</span></div>"
        f"<div style='{kpi_sub}'><strong style='color:#0F172A;'>{m['stu_loads']}</strong> loads received</div>"
        "</td>"
    )
    h.append("</tr></table>")

    # SECTION 2: Permit Cap Burndown, Safe Daily Pace & Annual Limit (3-Column Ledger)
    h.append(_section_bar("2. Permit Cap Burndown, Safe Daily Operating Pace & Annual Limit"))
    month_subtext = m.get('month_alloc_subtext')
    target_yr = str(m.get('target_date', ''))[:4] or str(datetime.now().year)
    if not month_subtext:
        rem_m = m.get('remaining_months', 2)
        month_subtext = f"Even split across {rem_m} remaining months in {target_yr}"

    pace_diff = float(m.get('today_pace_diff', 0) or 0)
    is_on_pace = pace_diff <= 0
    pace_badge_bg = '#DCFCE7' if is_on_pace else '#FEE2E2'
    pace_badge_fg = '#166534' if is_on_pace else '#991B1B'
    pace_badge_bd = '#BBF7D0' if is_on_pace else '#FECACA'
    pace_label = (
        f"ON PACE ({abs(pace_diff):,.1f} t under)"
        if is_on_pace
        else f"OVER PACE (+{pace_diff:,.1f} t)"
    )

    cap_card_hdr = f"font-family:{sans_font}; font-size:10.5px; font-weight:700; text-transform:uppercase; letter-spacing:0.05em; color:#0F172A; margin-bottom:7px; padding-bottom:5px; border-bottom:1px solid #E2E8F0;"
    cap_row = f"font-family:{sans_font}; font-size:12px; color:#374151; line-height:1.55;"

    h.append("<table width='100%' cellpadding='0' cellspacing='0' style='width:100%; border-collapse:collapse; border:1px solid #CBD5E1; background-color:#FFFFFF; margin-bottom:14px;'>")
    h.append("<tr>")
    h.append(
        f"<td style='padding:11px 12px; width:33.3%; vertical-align:top; border-right:1px solid #E2E8F0;'>"
        f"<div style='{cap_card_hdr}'>{_esc(m.get('month_name', 'Month'))} Cap Allocation</div>"
        f"<div style='{cap_row}'>Month Actuals: <strong style='font-family:{mono_font}; color:#0F172A;'>{m['mtd_u35_tons']:,.2f} T</strong></div>"
        f"<div style='{cap_row}'>Safe Allowance: <strong style='font-family:{mono_font}; color:#0F172A;'>{m.get('month_safe_target', m['monthly_budget']):,.2f} T</strong></div>"
        f"<div style='{cap_row} margin-top:4px;'>Utilized: <strong style='font-family:{mono_font};'>{m.get('month_pct', m['mtd_pct'])}%</strong> &nbsp;|&nbsp; Rem: <strong style='font-family:{mono_font}; color:#15803D;'>{m.get('month_remaining', m['mtd_remaining']):,.2f} T</strong></div>"
        f"<div style='font-size:11px; color:#64748B; margin-top:5px;'>{_esc(month_subtext)}</div>"
        "</td>"
    )
    h.append(
        f"<td style='padding:11px 12px; width:33.3%; vertical-align:top; border-right:1px solid #E2E8F0;'>"
        f"<div style='{cap_card_hdr}'>Daily Safe Pace Cap</div>"
        f"<div style='{cap_row}'>Max Daily Safe Pace: <strong style='font-family:{mono_font}; color:#0369A1;'>{m.get('daily_safe_pace', 0.0):,.1f} T/day</strong></div>"
        f"<div style='{cap_row}'>Today's Unit 35: <strong style='font-family:{mono_font}; color:#0F172A;'>{m['u35_tons']:,.2f} T</strong></div>"
        f"<div style='margin-top:6px;'><span style='display:inline-block; background-color:{pace_badge_bg}; color:{pace_badge_fg}; border:1px solid {pace_badge_bd}; font-family:{mono_font}; font-size:10.5px; font-weight:700; padding:2px 6px; border-radius:3px;'>{pace_label}</span></div>"
        f"<div style='font-size:11px; color:#64748B; margin-top:5px;'>{_esc(m.get('remaining_operating_days', 37))} operating days left in {_esc(target_yr)} ({_esc(m.get('workweek_label', '5-Day Mon–Fri'))})</div>"
        "</td>"
    )
    h.append(
        f"<td style='padding:11px 12px; width:33.3%; vertical-align:top;'>"
        f"<div style='{cap_card_hdr}'>Q4 &amp; Annual Permit Cap</div>"
        f"<div style='{cap_row}'>YTD Processed: <strong style='font-family:{mono_font}; color:#0F172A;'>{m['ytd_u35_tons']:,.2f} T</strong> <span style='font-family:{mono_font}; color:#64748B;'>({m['ytd_cap_pct']}%)</span></div>"
        f"<div style='{cap_row}'>Annual Permit Limit: <strong style='font-family:{mono_font}; color:#0F172A;'>{m['annual_cap']:,.1f} T</strong></div>"
        f"<div style='{cap_row} margin-top:4px;'>Remaining {_esc(target_yr)} Cap Space: <strong style='font-family:{mono_font}; color:#15803D;'>{m['ytd_cap_remaining']:,.2f} T</strong></div>"
        f"<div style='font-size:11px; color:#64748B; margin-top:5px;'>Q4 Burndown: <span style='font-family:{mono_font};'>{m.get('q4_u35_tons', 0):,.2f} / {m.get('q4_initial_cap', 51957.23):,.2f} T ({m.get('q4_burned_pct', 0)}%)</span></div>"
        "</td>"
    )
    h.append("</tr></table>")

    # SECTION 3: Unit 35 VOC Compliance & Drivers
    h.append(_section_bar("3. Unit 35 VOC Compliance & Drivers"))
    h.append(
        "<table width='100%' cellpadding='0' cellspacing='0' style='width:100%; border-collapse:collapse; background-color:#F8FAFC; border:1px solid #CBD5E1; margin-bottom:10px;'>"
        "<tr>"
        f"<td style='padding:8px 12px; font-family:{sans_font}; font-size:12px; color:#374151;'>"
        f"<span style='font-size:10.5px; font-weight:700; text-transform:uppercase; letter-spacing:0.04em; color:#64748B;'>Weighted Avg VOC:</span> "
        f"<strong style='font-family:{mono_font}; color:#970000; font-size:13.5px;'>{m['u35_weighted_voc_ppm']} ppm</strong>"
        f" &nbsp;&nbsp;|&nbsp;&nbsp; <span style='font-size:10.5px; font-weight:700; text-transform:uppercase; color:#64748B;'>VOC (&gt;0 ppm):</span> "
        f"<strong style='font-family:{mono_font}; color:#0F172A;'>{m['u35_voc_tons']:,.2f} T</strong> ({m['u35_voc_loads']} loads)"
        f" &nbsp;&nbsp;|&nbsp;&nbsp; <span style='font-size:10.5px; font-weight:700; text-transform:uppercase; color:#64748B;'>Non-VOC (0 ppm):</span> "
        f"<strong style='font-family:{mono_font}; color:#0F172A;'>{m['u35_non_voc_tons']:,.2f} T</strong> ({m['u35_non_voc_loads']} loads)"
        "</td>"
        "</tr>"
        "</table>"
    )

    if m['top_voc_drivers']:
        h.append("<table width='100%' cellpadding='0' cellspacing='0' style='width:100%; border-collapse:collapse; border:1px solid #CBD5E1; margin-bottom:14px; font-size:12px;'>")
        h.append(
            f"<tr>"
            f"<th style='{th_style} text-align:left;'>Profile #</th>"
            f"<th style='{th_style} text-align:left;'>Generator</th>"
            f"<th style='{th_style} text-align:center;'>WIN</th>"
            f"<th style='{th_style} text-align:right;'>U35 Tons</th>"
            f"<th style='{th_style} text-align:center;'>Loads</th>"
            f"<th style='{th_style} text-align:right;'>Avg VOC (ppm)</th>"
            f"<th style='{th_style} text-align:right;'>% Daily VOC Share</th>"
            f"</tr>"
        )
        for idx, d in enumerate(m['top_voc_drivers'][:10]):
            row_bg = '#FFFFFF' if idx % 2 == 0 else '#F8FAFC'
            h.append(
                f"<tr style='background-color:{row_bg}; border-bottom:1px solid #E2E8F0;'>"
                f"<td style='padding:6px 9px; font-family:{mono_font}; font-weight:700; color:#0F172A;'>{_esc(d['profile_number'])}</td>"
                f"<td style='padding:6px 9px; color:#374151;'>{_esc(d['generator'])}</td>"
                f"<td style='padding:6px 9px; text-align:center;'><span style='display:inline-block; background-color:#F8FAFC; border:1px solid #CBD5E1; font-family:{mono_font}; font-size:10.5px; font-weight:700; color:#334155; padding:1px 5px; border-radius:3px;'>{_esc(d['win_code'])}</span></td>"
                f"<td style='padding:6px 9px; text-align:right; font-family:{mono_font}; font-weight:700; color:#0F172A;'>{d['tons']:,.2f}</td>"
                f"<td style='padding:6px 9px; text-align:center; font-family:{mono_font}; color:#374151;'>{d['loads']}</td>"
                f"<td style='padding:6px 9px; text-align:right; font-family:{mono_font}; color:#970000; font-weight:700;'>{d['avg_voc_ppm']}</td>"
                f"<td style='padding:6px 9px; text-align:right; font-family:{mono_font}; font-weight:700; color:#0F172A;'>{d['share_pct']}%</td>"
                "</tr>"
            )
        h.append("</table>")
    else:
        h.append(
            "<div style='background-color:#F0FDF4; border:1px solid #BBF7D0; border-left:3px solid #16A34A; color:#166534; padding:7px 12px; font-size:12px; font-weight:600; margin-bottom:14px;'>"
            "No VOC (&gt;0 ppm) profiles received today."
            "</div>"
        )

    # SECTION 4: Daily Profile Receipt Summary
    h.append(_section_bar("4. Daily Profile Receipt Summary"))
    if m['profile_summary']:
        h.append("<table width='100%' cellpadding='0' cellspacing='0' style='width:100%; border-collapse:collapse; border:1px solid #CBD5E1; margin-bottom:14px; font-size:12px;'>")
        h.append(
            f"<tr>"
            f"<th style='{th_style} text-align:left;'>Profile #</th>"
            f"<th style='{th_style} text-align:left;'>Generator</th>"
            f"<th style='{th_style} text-align:center;'>WIN</th>"
            f"<th style='{th_style} text-align:center;'>Loads</th>"
            f"<th style='{th_style} text-align:right;'>Total Tons</th>"
            f"<th style='{th_style} text-align:right;'>U35 Tons</th>"
            f"<th style='{th_style} text-align:right;'>U31 Gallons</th>"
            f"<th style='{th_style} text-align:right;'>VOC (ppm)</th>"
            f"</tr>"
        )
        sum_loads = 0
        sum_total_t = 0.0
        sum_u35_t = 0.0
        sum_gal = 0.0
        for idx, p in enumerate(m['profile_summary']):
            row_bg = '#FFFFFF' if idx % 2 == 0 else '#F8FAFC'
            u31_gal_str = f"{p['gallons']:,.0f}" if p['gallons'] > 0 else "---"
            sum_loads += int(p.get('loads') or 0)
            sum_total_t += float(p.get('total_tons') or 0.0)
            sum_u35_t += float(p.get('u35_tons') or 0.0)
            sum_gal += float(p.get('gallons') or 0.0)
            h.append(
                f"<tr style='background-color:{row_bg}; border-bottom:1px solid #E2E8F0;'>"
                f"<td style='padding:6px 9px; font-family:{mono_font}; font-weight:700; color:#0F172A;'>{_esc(p['profile_number'])}</td>"
                f"<td style='padding:6px 9px; color:#374151;'>{_esc(p['generator'])}</td>"
                f"<td style='padding:6px 9px; text-align:center;'><span style='display:inline-block; background-color:#F8FAFC; border:1px solid #CBD5E1; font-family:{mono_font}; font-size:10.5px; font-weight:700; color:#334155; padding:1px 5px; border-radius:3px;'>{_esc(p['win_code'])}</span></td>"
                f"<td style='padding:6px 9px; text-align:center; font-family:{mono_font}; font-weight:700; color:#0F172A;'>{p['loads']}</td>"
                f"<td style='padding:6px 9px; text-align:right; font-family:{mono_font}; font-weight:700; color:#0F172A;'>{p['total_tons']:,.2f}</td>"
                f"<td style='padding:6px 9px; text-align:right; font-family:{mono_font}; color:#374151;'>{p['u35_tons']:,.2f}</td>"
                f"<td style='padding:6px 9px; text-align:right; font-family:{mono_font}; color:#374151;'>{u31_gal_str}</td>"
                f"<td style='padding:6px 9px; text-align:right; font-family:{mono_font}; color:#374151;'>{p['avg_voc_ppm']}</td>"
                "</tr>"
            )
        sum_gal_str = f"{sum_gal:,.0f}" if sum_gal > 0 else "---"
        h.append(
            f"<tr style='background-color:#F1F5F9; border-top:2px solid #CBD5E1;'>"
            f"<td colspan='3' style='padding:7px 9px; font-size:10.5px; font-weight:700; text-transform:uppercase; letter-spacing:0.04em; color:#0F172A;'>Total Daily Receipts ({len(m['profile_summary'])} Profiles)</td>"
            f"<td style='padding:7px 9px; text-align:center; font-family:{mono_font}; font-weight:700; color:#0F172A;'>{sum_loads}</td>"
            f"<td style='padding:7px 9px; text-align:right; font-family:{mono_font}; font-weight:700; color:#0F172A;'>{sum_total_t:,.2f}</td>"
            f"<td style='padding:7px 9px; text-align:right; font-family:{mono_font}; font-weight:700; color:#0F172A;'>{sum_u35_t:,.2f}</td>"
            f"<td style='padding:7px 9px; text-align:right; font-family:{mono_font}; font-weight:700; color:#0F172A;'>{sum_gal_str}</td>"
            f"<td style='padding:7px 9px; text-align:right; font-family:{mono_font}; font-weight:700; color:#970000;'>{m['u35_weighted_voc_ppm']} ppm</td>"
            "</tr>"
        )
        h.append("</table>")
    else:
        h.append("<p style='color:#64748B; font-size:12px; margin:6px 0 14px 0;'>No profile receipts recorded for this date.</p>")

    # SECTION 5: Daily LAS Summary & Action Items
    h.append(_section_bar("5. Daily LAS Summary & Action Items"))

    # 5A. Untested Received
    untested_cnt = len(m['received_untested'])
    h.append(
        f"<div style='font-size:11.5px; font-weight:700; color:#0F172A; margin:6px 0 6px 0;'>"
        f"5A. Received LAS Loads Missing Lab / Profile Updates "
        f"<span style='display:inline-block; background-color:{'#FEE2E2' if untested_cnt > 0 else '#F1F5F9'}; color:{'#991B1B' if untested_cnt > 0 else '#334155'}; border:1px solid {'#FECACA' if untested_cnt > 0 else '#CBD5E1'}; font-family:{mono_font}; font-size:10.5px; padding:1px 6px; border-radius:3px;'>{untested_cnt}</span>"
        "</div>"
    )
    if m['received_untested']:
        h.append("<table width='100%' cellpadding='0' cellspacing='0' style='width:100%; border-collapse:collapse; border:1px solid #CBD5E1; margin-bottom:14px; font-size:12px;'>")
        h.append(
            f"<tr>"
            f"<th style='{th_style} text-align:left;'>Ticket #</th>"
            f"<th style='{th_style} text-align:left;'>Manifest #</th>"
            f"<th style='{th_style} text-align:left;'>Profile #</th>"
            f"<th style='{th_style} text-align:left;'>Generator</th>"
            f"<th style='{th_style} text-align:left;'>LAS Tags</th>"
            f"</tr>"
        )
        for idx, r in enumerate(m['received_untested']):
            row_bg = '#FFFFFF' if idx % 2 == 0 else '#F8FAFC'
            h.append(
                f"<tr style='background-color:{row_bg}; border-bottom:1px solid #E2E8F0;'>"
                f"<td style='padding:6px 9px; font-family:{mono_font}; color:#374151;'>{_esc(r.get('truck_id') or r.get('load_number') or '---')}</td>"
                f"<td style='padding:6px 9px; font-family:{mono_font}; color:#374151;'>{_esc(r.get('manifest_number') or '---')}</td>"
                f"<td style='padding:6px 9px; font-family:{mono_font}; font-weight:700; color:#0F172A;'>{_esc(r.get('profile_number'))}</td>"
                f"<td style='padding:6px 9px; color:#374151;'>{_esc(r.get('generator') or '---')}</td>"
                f"<td style='padding:6px 9px;'><span style='display:inline-block; background-color:#FEE2E2; color:#991B1B; border:1px solid #FECACA; font-family:{mono_font}; font-size:10.5px; font-weight:700; padding:1px 6px; border-radius:3px;'>{_esc(', '.join(r.get('las_tags', [])))}</span></td>"
                "</tr>"
            )
        h.append("</table>")
    else:
        h.append(
            "<div style='background-color:#F0FDF4; border:1px solid #BBF7D0; border-left:3px solid #16A34A; color:#166534; padding:7px 12px; font-size:12px; font-weight:600; margin-bottom:12px;'>"
            "All received LAS loads today have updated lab/approval status."
            "</div>"
        )

    # 5B. Scheduled Unreceived
    unrecv_cnt = len(m['scheduled_unreceived'])
    h.append(
        f"<div style='font-size:11.5px; font-weight:700; color:#0F172A; margin:6px 0 6px 0;'>"
        f"5B. Scheduled LAS Loads Not Received "
        f"<span style='display:inline-block; background-color:{'#FEF3C7' if unrecv_cnt > 0 else '#F1F5F9'}; color:{'#92400E' if unrecv_cnt > 0 else '#334155'}; border:1px solid {'#FDE68A' if unrecv_cnt > 0 else '#CBD5E1'}; font-family:{mono_font}; font-size:10.5px; padding:1px 6px; border-radius:3px;'>{unrecv_cnt}</span>"
        "</div>"
    )
    if m['scheduled_unreceived']:
        h.append("<table width='100%' cellpadding='0' cellspacing='0' style='width:100%; border-collapse:collapse; border:1px solid #CBD5E1; margin-bottom:16px; font-size:12px;'>")
        h.append(
            f"<tr>"
            f"<th style='{th_style} text-align:left;'>Profile #</th>"
            f"<th style='{th_style} text-align:left;'>Generator</th>"
            f"<th style='{th_style} text-align:center;'>WIN</th>"
            f"<th style='{th_style} text-align:center;'>Loads Sched</th>"
            f"<th style='{th_style} text-align:left;'>LAS Tags</th>"
            f"</tr>"
        )
        for idx, s in enumerate(m['scheduled_unreceived']):
            row_bg = '#FFFFFF' if idx % 2 == 0 else '#F8FAFC'
            h.append(
                f"<tr style='background-color:{row_bg}; border-bottom:1px solid #E2E8F0;'>"
                f"<td style='padding:6px 9px; font-family:{mono_font}; font-weight:700; color:#0F172A;'>{_esc(s.get('profile_number'))}</td>"
                f"<td style='padding:6px 9px; color:#374151;'>{_esc(s.get('generator') or '---')}</td>"
                f"<td style='padding:6px 9px; text-align:center;'><span style='display:inline-block; background-color:#F8FAFC; border:1px solid #CBD5E1; font-family:{mono_font}; font-size:10.5px; font-weight:700; color:#334155; padding:1px 5px; border-radius:3px;'>{_esc(s.get('routing_code') or '---')}</span></td>"
                f"<td style='padding:6px 9px; text-align:center; font-family:{mono_font}; font-weight:700; color:#0F172A;'>{_esc(s.get('load_count', 1))}</td>"
                f"<td style='padding:6px 9px;'><span style='display:inline-block; background-color:#FEF3C7; color:#92400E; border:1px solid #FDE68A; font-family:{mono_font}; font-size:10.5px; font-weight:700; padding:1px 6px; border-radius:3px;'>{_esc(', '.join(s.get('las_tags', [])))}</span></td>"
                "</tr>"
            )
        h.append("</table>")
    else:
        h.append(
            "<div style='background-color:#F0FDF4; border:1px solid #BBF7D0; border-left:3px solid #16A34A; color:#166534; padding:7px 12px; font-size:12px; font-weight:600; margin-bottom:16px;'>"
            "All scheduled LAS loads for today have been received."
            "</div>"
        )

    # Flush Footer
    h.append(
        f"<div style='border-top:1px solid #E2E8F0; padding-top:10px; margin-top:18px; font-family:{sans_font}; font-size:11px; color:#64748B; text-align:center;'>"
        "Clean Harbors Buttonwillow Facility &bull; 25000 W. Lokern Rd, Buttonwillow, CA 93206 &bull; 68BL Operations Workbench"
        "</div>"
    )
    h.append("</div></div></body></html>")

    html_body = "".join(h)
    return subject, html_body, m

def is_weekend_date(dt_or_str=None) -> bool:
    """Return True if the given date (or today if None) falls on Saturday (5) or Sunday (6)."""
    if dt_or_str is None:
        dt = datetime.now().date()
    elif isinstance(dt_or_str, str):
        try:
            dt = datetime.strptime(dt_or_str.strip()[:10], '%Y-%m-%d').date()
        except Exception:
            dt = datetime.now().date()
    elif hasattr(dt_or_str, 'weekday'):
        dt = dt_or_str
    else:
        dt = datetime.now().date()
    return dt.weekday() >= 5


def generate_and_send_las_digest(target_date=None, recipient=None, skip_weekends=False):
    """
    Generates and sends the daily Operations & LAS summary digest covering:
    1. Multi-unit operations, tonnage, volumes, and VOC compliance
    2. MTD and YTD permit limits
    3. Daily profile summaries
    4. Received untested LAS loads and scheduled unreceived loads
    When skip_weekends=True (used by the automated 4:45 PM scheduler), skips Saturday and Sunday.
    """
    if not target_date:
        target_date = datetime.now().strftime('%Y-%m-%d')
    if skip_weekends and (is_weekend_date(target_date) or is_weekend_date()):
        print(f"[EMAIL DIGEST] Skipping automated LAS/EOD digest on weekend ({target_date}).")
        return False
    if not recipient:
        try:
            from admin_services import get_email_digest_settings
            recipient = get_email_digest_settings().get('recipients') or DEFAULT_RECIPIENT
        except Exception:
            recipient = DEFAULT_RECIPIENT

    subject, html_body, _ = build_eod_digest_html(target_date)

    if isinstance(recipient, str):
        recipients_list = [r.strip() for r in recipient.replace(';', ',').split(',') if r.strip()]
    elif isinstance(recipient, list):
        flat = []
        for r in recipient:
            if isinstance(r, str):
                flat.extend([item.strip() for item in r.replace(';', ',').split(',') if item.strip()])
            else:
                flat.append(str(r))
        recipients_list = flat
    else:
        recipients_list = None

    return send_email_alert(subject, html_body, recipients=recipients_list, is_html=True)

# Backward compatible alias
generate_and_send_eod_digest = generate_and_send_las_digest
