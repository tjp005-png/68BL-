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
    try:
        with tempfile.NamedTemporaryFile(suffix='.ps1', mode='w', encoding='utf-8', delete=False) as tf:
            tf.write(ps_code)
            temp_ps1 = tf.name
            
        res = subprocess.run(
            ['powershell', '-ExecutionPolicy', 'Bypass', '-File', temp_ps1],
            capture_output=True, text=True, timeout=15
        )
        if os.path.exists(temp_ps1):
            try:
                os.remove(temp_ps1)
            except Exception:
                pass
        if "SUCCESS_OUTLOOK_SENT" in res.stdout:
            print(f"Email sent successfully via Outlook app: '{subject}' to {recipients}")
            return True
        else:
            print(f"Outlook app script returned: {res.stdout} {res.stderr}")
    except Exception as err:
        print(f"Outlook COM dispatch warning: {err}")
    return False

def send_email_alert(subject, body, recipients=None, is_html=False):
    """
    Sends an email alert using local Windows Outlook App (primary) or SMTP. 
    If both fail or are unconfigured, logs the alert cleanly to email_alerts.log.
    """
    if recipients is None:
        recipients = [r.strip() for r in DEFAULT_RECIPIENT.replace(';', ',').split(',') if r.strip()]
    elif isinstance(recipients, str):
        recipients = [r.strip() for r in recipients.replace(';', ',').split(',') if r.strip()]
    elif isinstance(recipients, list):
        flat = []
        for r in recipients:
            if isinstance(r, str):
                flat.extend([item.strip() for item in r.replace(';', ',').split(',') if item.strip()])
            else:
                flat.append(str(r))
        recipients = flat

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

def compute_daily_eod_metrics(conn, target_date=None):
    """
    Computes daily operations and historical metrics based on yellow entry tickets (truck_logs)
    and schedule for target_date:
    1. Multi-unit tonnage & volumes (Unit 35 Landfill, Unit 31 Pond Liquids + Gallons, STU Treatment Bays)
    2. Total Site Tonnage, loads received vs scheduled, and void count
    3. Unit 35 VOC compliance: weighted average VOC (ppm), VOC vs Non-VOC split, and Top VOC Drivers
    4. MTD & YTD Unit 35 Tonnage vs Monthly Budget & 352,100 T Permit Limit + Remaining Cap Space
    5. Trailing 30-day historical trend series for Chart.js
    6. Daily Profile Summary aggregated by profile
    7. LAS Action Items (Received Untested + Scheduled Unreceived)
    """
    from schedule_utils import calculate_las_tags

    if not target_date:
        target_date = datetime.now().strftime('%Y-%m-%d')

    dt = datetime.strptime(target_date, '%Y-%m-%d')
    year_month = dt.strftime('%Y-%m')
    first_day_of_month = f"{year_month}-01"

    # --- 1. Profiles & Waste Acceptance Metadata ---
    prof_rows = conn.execute('''
        SELECT profile_number, generator, win_code, voc_percentage, status, expiration_date, special_handling
        FROM profiles
    ''').fetchall()
    profile_gen_map = {}
    profile_win_map = {}
    profile_voc_map = {}
    profile_map = {}
    for pr in prof_rows:
        key = str(pr['profile_number'] or '').strip().upper()
        if key.endswith('.0') and key[:-2].isdigit():
            key = key[:-2]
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

    wa_rows = conn.execute('''
        SELECT profile_number, status 
        FROM waste_acceptance_log
        WHERE COALESCE(is_archived, 0) = 0
    ''').fetchall()
    wa_map = {}
    for wa in wa_rows:
        key = str(wa['profile_number'] or '').strip().upper()
        wa_map[key] = wa['status']

    # --- 2. Schedule for Target Date ---
    sched_rows = conn.execute('''
        SELECT ds.*, 
               COALESCE(NULLIF(TRIM(w.expiration_date), ''), p.expiration_date) AS expiration_date, 
               CASE 
                   WHEN p.is_user_modified = 1 AND p.status IN ('S', 'PENDING', 'NOT APPROVED') THEN p.status
                   WHEN p.is_user_modified = 1 AND p.status = 'EXPIRED' THEN 'INACTIVE'
                   WHEN w.status IN ('Approved (Pending LAS)', 'Approved - Pending LAS', 'Pending LAS') THEN 'S'
                   WHEN w.status IN ('Approved', 'Approved (Active)', 'Recertified', 'Complete', 'Released', 'ACTIVE') THEN 'ACTIVE'
                   WHEN w.status IN ('Expired', 'Needs Review', 'Rejected', 'INACTIVE') THEN 'INACTIVE'
                   WHEN TRIM(UPPER(COALESCE(p.status, ''))) IN ('A', 'ACTIVE') THEN 'ACTIVE'
                   ELSE p.status 
               END AS profile_status, 
               p.special_handling,
               p.voc_percentage AS profile_voc_percentage
        FROM daily_schedule ds
        LEFT JOIN profiles p ON TRIM(UPPER(ds.profile_number)) = TRIM(UPPER(p.profile_number))
        LEFT JOIN waste_acceptance_log w ON TRIM(UPPER(ds.profile_number)) = TRIM(UPPER(w.profile_number)) AND COALESCE(w.is_archived, 0) = 0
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
        nw = float(t.get('net_weight') or 0.0)
        gw = float(t.get('gross_weight') or 0.0)
        ew = float(t.get('exit_weight') or 0.0)

        if nw > 500:
            tons = nw / 2000.0
            lbs = nw
        elif nw == 0.0 and gw > 0.0:
            tons = (gw - ew) / 2000.0
            lbs = gw - ew
        else:
            tons = nw
            lbs = tons * 2000.0

        prof = str(t.get('profile_number') or '').strip().upper()
        if prof.endswith('.0') and prof[:-2].isdigit():
            prof = prof[:-2]
        received_profiles_set.add(prof)

        wmu = str(t.get('cell_location') or '').strip().upper()
        win = str(t.get('win_code') or profile_win_map.get(prof, '')).strip().upper()

        is_u31 = ('31' in wmu) or wmu.startswith('U31') or (win in ('CBPS', 'CNOS'))
        is_stu = (not is_u31) and (wmu.startswith('34') or 'STU' in wmu or 'BAY' in wmu or wmu in ('CCS', 'CCSF', 'CCSM'))
        is_u35 = (not is_u31) and (not is_stu)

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
        eval_load = {
            'profile_number': prof,
            'routing_code': p_info.get('win_code', t.get('win_code', '')),
            'special_notes': t.get('notes', ''),
            'special_handling': p_info.get('special_handling', ''),
            'profile_status': p_info.get('status', ''),
            'expiration_date': p_info.get('expiration_date', ''),
            'voc_level': str(t.get('voc_percentage', '')),
            'profile_voc_percentage': p_info.get('voc_percentage')
        }
        tags = calculate_las_tags(eval_load)
        is_approved = (p_info.get('status') == 'ACTIVE') or (wa_map.get(prof) in ['Approved', 'Approved (Active)', 'Recertified', 'Complete', 'Released', 'ACTIVE'])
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
        tags = calculate_las_tags(s)
        if len(tags) > 0 and p_key not in received_profiles_set:
            s['las_tags'] = tags
            scheduled_unreceived.append(s)

    # Unit 35 VOC & Top Drivers
    u35_weighted_voc_ppm = round(u35_voc_x_tons / u35_tons, 2) if u35_tons > 0 else 0.0
    u31_avg_sg = round(u31_sg_tons_sum / u31_tons, 2) if u31_tons > 0 else 1.0
    total_site_tons = round(u35_tons + u31_tons + stu_tons, 2)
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

    # --- 4. MTD & YTD Tonnage vs Permit Limit ---
    mtd_rows = conn.execute('''
        SELECT cell_location, net_weight, gross_weight, exit_weight
        FROM truck_logs
        WHERE date_received >= ? AND date_received <= ?
          AND UPPER(COALESCE(test_status, '')) NOT IN ('VOID', 'VOIDED', 'REJECTED')
    ''', (first_day_of_month, target_date)).fetchall()

    mtd_u35_tons = 0.0
    mtd_site_tons = 0.0
    for r in mtd_rows:
        nw = float(r['net_weight'] or 0.0)
        gw = float(r['gross_weight'] or 0.0)
        ew = float(r['exit_weight'] or 0.0)
        if nw > 500: t_tons = nw / 2000.0
        elif nw == 0.0 and gw > 0.0: t_tons = (gw - ew) / 2000.0
        else: t_tons = nw

        wmu = str(r['cell_location'] or '').strip().upper()
        is_u31 = ('31' in wmu) or wmu.startswith('U31')
        is_stu = (not is_u31) and (wmu.startswith('34') or 'STU' in wmu or 'BAY' in wmu or wmu in ('CCS', 'CCSF', 'CCSM'))
        is_u35 = (not is_u31) and (not is_stu)

        mtd_site_tons += t_tons
        if is_u35:
            mtd_u35_tons += t_tons

    mtd_u35_tons = round(mtd_u35_tons, 2)
    mtd_site_tons = round(mtd_site_tons, 2)

    monthly_budget = 17712.44
    try:
        b_row = conn.execute("SELECT SUM(CASE WHEN budget_period = 'QUARTERLY' THEN budget_tons / 3.0 ELSE budget_tons END) FROM tonnage_budget_groups").fetchone()
        if b_row and b_row[0]:
            monthly_budget = round(float(b_row[0]), 2)
    except Exception:
        pass

    mtd_remaining = round(monthly_budget - mtd_u35_tons, 2)
    mtd_pct = round((mtd_u35_tons / monthly_budget) * 100, 1) if monthly_budget > 0 else 0.0

    annual_cap = 352100.0
    q1_q3_actual = 298962.68
    q4_initial_cap = 53137.32
    try:
        for c_row in conn.execute("SELECT config_key, config_val FROM tonnage_q4_config").fetchall():
            if c_row['config_key'] == 'annual_cap': annual_cap = float(c_row['config_val'])
            elif c_row['config_key'] == 'q1_q3_actual': q1_q3_actual = float(c_row['config_val'])
            elif c_row['config_key'] == 'q4_initial_cap_space': q4_initial_cap = float(c_row['config_val'])
    except Exception:
        pass

    q4_rows = conn.execute('''
        SELECT cell_location, net_weight, gross_weight, exit_weight
        FROM truck_logs
        WHERE date_received >= '2026-10-01' AND date_received <= ?
          AND UPPER(COALESCE(test_status, '')) NOT IN ('VOID', 'VOIDED', 'REJECTED')
    ''', (target_date,)).fetchall()

    q4_u35_tons = 0.0
    for r in q4_rows:
        nw = float(r['net_weight'] or 0.0)
        gw = float(r['gross_weight'] or 0.0)
        ew = float(r['exit_weight'] or 0.0)
        if nw > 500: t_tons = nw / 2000.0
        elif nw == 0.0 and gw > 0.0: t_tons = (gw - ew) / 2000.0
        else: t_tons = nw

        wmu = str(r['cell_location'] or '').strip().upper()
        is_u31 = ('31' in wmu) or wmu.startswith('U31')
        is_stu = (not is_u31) and (wmu.startswith('34') or 'STU' in wmu or 'BAY' in wmu or wmu in ('CCS', 'CCSF', 'CCSM'))
        is_u35 = (not is_u31) and (not is_stu)
        if is_u35:
            q4_u35_tons += t_tons

    q4_u35_tons = round(q4_u35_tons, 2)
    ytd_u35_tons = round(q1_q3_actual + q4_u35_tons, 2)
    ytd_cap_remaining = round(annual_cap - ytd_u35_tons, 2)
    ytd_cap_pct = round((ytd_u35_tons / annual_cap) * 100, 2)
    q4_cap_remaining = round(q4_initial_cap - q4_u35_tons, 2)

    # --- 5. Trailing 30-Day Historical Trend Series ---
    active_dates_rows = conn.execute('''
        SELECT DISTINCT date_received
        FROM truck_logs
        WHERE date_received <= ? AND UPPER(COALESCE(test_status, '')) NOT IN ('VOID', 'VOIDED', 'REJECTED')
        ORDER BY date_received DESC
        LIMIT 30
    ''', (target_date,)).fetchall()

    historical_dates = sorted([r['date_received'] for r in active_dates_rows if r['date_received']])
    if target_date not in historical_dates:
        historical_dates.append(target_date)
        historical_dates.sort()

    historical_trend = []
    if historical_dates:
        min_d = historical_dates[0]
        max_d = historical_dates[-1]
        hist_loads = conn.execute('''
            SELECT date_received, cell_location, net_weight, gross_weight, exit_weight, measured_voc, profile_number
            FROM truck_logs
            WHERE date_received >= ? AND date_received <= ?
              AND UPPER(COALESCE(test_status, '')) NOT IN ('VOID', 'VOIDED', 'REJECTED')
            ORDER BY date_received ASC
        ''', (min_d, max_d)).fetchall()

        loads_by_d = defaultdict(list)
        for hl in hist_loads:
            loads_by_d[hl['date_received']].append(hl)

        cum_u35 = 0.0
        for d in historical_dates:
            d_u35 = 0.0
            d_u31 = 0.0
            d_stu = 0.0
            d_voc_prod = 0.0
            for l in loads_by_d.get(d, []):
                nw = float(l['net_weight'] or 0.0)
                gw = float(l['gross_weight'] or 0.0)
                ew = float(l['exit_weight'] or 0.0)
                if nw > 500: lt = nw / 2000.0
                elif nw == 0.0 and gw > 0.0: lt = (gw - ew) / 2000.0
                else: lt = nw

                wmu = str(l['cell_location'] or '').strip().upper()
                is_u31 = ('31' in wmu) or wmu.startswith('U31')
                is_stu = (not is_u31) and (wmu.startswith('34') or 'STU' in wmu or 'BAY' in wmu or wmu in ('CCS', 'CCSF', 'CCSM'))
                is_u35 = (not is_u31) and (not is_stu)

                if is_u31:
                    d_u31 += lt
                elif is_stu:
                    d_stu += lt
                elif is_u35:
                    d_u35 += lt
                    p_clean = str(l['profile_number'] or '').strip().upper()
                    if p_clean.endswith('.0') and p_clean[:-2].isdigit(): p_clean = p_clean[:-2]
                    v_val = l['measured_voc']
                    if v_val is not None and str(v_val).strip() not in ['', '?', 'NONE', 'TBD', 'NAN', 'NULL']:
                        try: v_num = float(v_val)
                        except: v_num = profile_voc_map.get(p_clean, 0.0)
                    else:
                        v_num = profile_voc_map.get(p_clean, 0.0)
                    d_voc_prod += (v_num * lt)

            cum_u35 += d_u35
            d_voc_ppm = round(d_voc_prod / d_u35, 2) if d_u35 > 0 else 0.0
            historical_trend.append({
                'date': d,
                'u35_tons': round(d_u35, 2),
                'u31_tons': round(d_u31, 2),
                'stu_tons': round(d_stu, 2),
                'total_tons': round(d_u35 + d_u31 + d_stu, 2),
                'cum_u35_tons': round(cum_u35, 2),
                'voc_ppm': d_voc_ppm
            })

    return {
        'target_date': target_date,
        'year_month': year_month,
        # Multi-unit daily metrics
        'total_site_tons': total_site_tons,
        'total_received_loads': total_received_loads,
        'total_scheduled_loads': total_scheduled_loads,
        'void_count': void_count,
        'u35_tons': round(u35_tons, 2),
        'u35_loads': u35_loads,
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
        # MTD & YTD Progress vs Permit Limit
        'mtd_u35_tons': mtd_u35_tons,
        'mtd_site_tons': mtd_site_tons,
        'monthly_budget': monthly_budget,
        'mtd_remaining': mtd_remaining,
        'mtd_pct': mtd_pct,
        'annual_cap': annual_cap,
        'q1_q3_actual': q1_q3_actual,
        'q4_u35_tons': q4_u35_tons,
        'ytd_u35_tons': ytd_u35_tons,
        'ytd_cap_remaining': ytd_cap_remaining,
        'ytd_cap_pct': ytd_cap_pct,
        'q4_initial_cap': q4_initial_cap,
        'q4_cap_remaining': q4_cap_remaining,
        # Daily Profile Summary & LAS
        'profile_summary': profile_summary,
        'received_untested': received_untested,
        'scheduled_unreceived': scheduled_unreceived,
        # Trailing Historical Trend Series
        'historical_trend': historical_trend
    }

def build_eod_digest_html(target_date=None, metrics=None):
    """
    Builds the complete HTML email body for the Unified EOD Operations & LAS Digest.
    Returns (subject, html_body, metrics_dict).
    """
    from contextlib import closing
    from database import get_db_connection

    if not target_date:
        target_date = datetime.now().strftime('%Y-%m-%d')

    if metrics is None:
        with closing(get_db_connection()) as conn:
            metrics = compute_daily_eod_metrics(conn, target_date)

    m = metrics
    gen_time = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    subject = (
        f"[EOD REPORT] Daily Operations & LAS Digest - {target_date} "
        f"({m['total_received_loads']} Loads | {m['total_site_tons']:,.2f} Tons | Unit 35 VOC: {m['u35_weighted_voc_ppm']} ppm)"
    )

    h = []
    h.append("<!DOCTYPE html><html><head><meta charset='utf-8'></head><body style='margin:0; padding:20px; font-family:Arial, sans-serif; background-color:#f4f6f9; color:#333333;'>")
    
    # Outer Container
    h.append("<div style='max-width:900px; margin:0 auto; background-color:#ffffff; border-radius:8px; overflow:hidden; box-shadow:0 2px 8px rgba(0,0,0,0.08); border:1px solid #e1e4e8;'>")

    # Header Banner
    h.append(
        "<div style='background-color:#970000; padding:20px 24px; border-bottom:4px solid #5a0000; color:#ffffff;'>"
        f"<h2 style='margin:0 0 6px 0; font-size:22px; font-weight:bold; letter-spacing:0.5px;'>📊 CLEAN HARBORS BUTTONWILLOW — DAILY OPERATIONS & LAS DIGEST</h2>"
        f"<div style='font-size:13px; opacity:0.9;'>Operational Date: <strong>{target_date}</strong> &nbsp;|&nbsp; Generated: <strong>{gen_time}</strong></div>"
        "</div>"
    )

    h.append("<div style='padding:24px;'>")

    # SECTION 1: Daily Operations & Multi-Unit Summary
    h.append("<h3 style='margin:0 0 12px 0; color:#00126b; font-size:16px; border-bottom:2px solid #00126b; padding-bottom:6px;'>1. 🚛 Daily Operations & Multi-Unit Volume</h3>")
    h.append("<table style='width:100%; border-collapse:collapse; margin-bottom:20px; font-size:13px;'>")
    h.append("<tr style='background-color:#f8f9fa;'>")
    h.append(f"<td style='padding:12px; border:1px solid #dee2e6; width:25%; text-align:center;'><div style='color:#6c757d; font-size:11px; text-transform:uppercase; font-weight:bold;'>Total Site Fulfillment</div><div style='font-size:20px; font-weight:bold; color:#198754; margin:4px 0;'>{m['total_received_loads']} <span style='font-size:13px; color:#6c757d;'>/ {m['total_scheduled_loads']} sched</span></div><div style='font-size:12px; color:#495057;'><strong>{m['total_site_tons']:,.2f}</strong> Total Tons ({m['void_count']} voids)</div></td>")
    h.append(f"<td style='padding:12px; border:1px solid #dee2e6; width:25%; text-align:center;'><div style='color:#6c757d; font-size:11px; text-transform:uppercase; font-weight:bold;'>Unit 35 Landfill</div><div style='font-size:20px; font-weight:bold; color:#00126b; margin:4px 0;'>{m['u35_tons']:,.2f} <span style='font-size:13px; color:#6c757d;'>tons</span></div><div style='font-size:12px; color:#495057;'><strong>{m['u35_loads']}</strong> loads received</div></td>")
    h.append(f"<td style='padding:12px; border:1px solid #dee2e6; width:25%; text-align:center;'><div style='color:#6c757d; font-size:11px; text-transform:uppercase; font-weight:bold;'>Unit 31 Pond Liquids</div><div style='font-size:20px; font-weight:bold; color:#0d6efd; margin:4px 0;'>{m['u31_gallons']:,.0f} <span style='font-size:13px; color:#6c757d;'>gal</span></div><div style='font-size:12px; color:#495057;'>{m['u31_tons']:,.2f} T ({m['u31_loads']} loads, Avg SG {m['u31_avg_sg']})</div></td>")
    h.append(f"<td style='padding:12px; border:1px solid #dee2e6; width:25%; text-align:center;'><div style='color:#6c757d; font-size:11px; text-transform:uppercase; font-weight:bold;'>STU / Treatment Bays</div><div style='font-size:20px; font-weight:bold; color:#6f42c1; margin:4px 0;'>{m['stu_tons']:,.2f} <span style='font-size:13px; color:#6c757d;'>tons</span></div><div style='font-size:12px; color:#495057;'><strong>{m['stu_loads']}</strong> loads received</div></td>")
    h.append("</tr></table>")

    # SECTION 2: MTD & YTD Permit Limit & Cap Space
    h.append("<h3 style='margin:20px 0 12px 0; color:#00126b; font-size:16px; border-bottom:2px solid #00126b; padding-bottom:6px;'>2. 📈 MTD & YTD Unit 35 Permit Limit & Cap Progress</h3>")
    h.append("<table style='width:100%; border-collapse:collapse; margin-bottom:20px; font-size:13px;'>")
    h.append("<tr style='background-color:#f8f9fa;'>")
    h.append(
        f"<td style='padding:12px; border:1px solid #dee2e6; width:50%; vertical-align:top;'>"
        f"<div style='font-weight:bold; color:#00126b; margin-bottom:6px;'>📅 Month-to-Date (MTD) Unit 35 vs. Budget</div>"
        f"<div>MTD Unit 35 Actuals: <strong>{m['mtd_u35_tons']:,.2f} Tons</strong></div>"
        f"<div>Monthly Budget Target: <strong>{m['monthly_budget']:,.2f} Tons</strong></div>"
        f"<div style='margin-top:4px;'>Budget Utilized: <strong style='color:{'#dc3545' if m['mtd_pct'] > 100 else '#198754'};'>{m['mtd_pct']}%</strong> &nbsp;|&nbsp; Remaining Budget: <strong>{m['mtd_remaining']:,.2f} Tons</strong></div>"
        "</td>"
    )
    h.append(
        f"<td style='padding:12px; border:1px solid #dee2e6; width:50%; vertical-align:top;'>"
        f"<div style='font-weight:bold; color:#00126b; margin-bottom:6px;'>🏛️ Year-to-Date (YTD) Permit Cap Progress (2026)</div>"
        f"<div>YTD Unit 35 Processed: <strong>{m['ytd_u35_tons']:,.2f} Tons</strong></div>"
        f"<div>Annual Permit Limit: <strong>{m['annual_cap']:,.1f} Tons</strong> (Q1-Q3: {m['q1_q3_actual']:,.2f} T + Q4: {m['q4_u35_tons']:,.2f} T)</div>"
        f"<div style='margin-top:4px;'>Permit Cap Utilized: <strong style='color:#0d6efd;'>{m['ytd_cap_pct']}%</strong> &nbsp;|&nbsp; Remaining 2026 Cap Space: <strong style='color:#198754;'>{m['ytd_cap_remaining']:,.2f} Tons</strong></div>"
        "</td>"
    )
    h.append("</tr></table>")

    # SECTION 3: VOC Compliance & Top Drivers
    h.append("<h3 style='margin:20px 0 12px 0; color:#00126b; font-size:16px; border-bottom:2px solid #00126b; padding-bottom:6px;'>3. 🧪 Unit 35 VOC Compliance & Drivers</h3>")
    h.append(
        f"<div style='background-color:#eef2f7; padding:10px 14px; border-radius:4px; margin-bottom:12px; font-size:13px;'>"
        f"Weighted Avg VOC: <strong style='color:#d9534f; font-size:15px;'>{m['u35_weighted_voc_ppm']} ppm</strong> &nbsp;|&nbsp; "
        f"VOC (>0 ppm): <strong>{m['u35_voc_tons']:,.2f} T</strong> ({m['u35_voc_loads']} loads) &nbsp;|&nbsp; "
        f"Non-VOC (0 ppm): <strong>{m['u35_non_voc_tons']:,.2f} T</strong> ({m['u35_non_voc_loads']} loads)"
        f"</div>"
    )
    if m['top_voc_drivers']:
        h.append("<table style='width:100%; border-collapse:collapse; margin-bottom:20px; font-size:12px;'>")
        h.append("<tr style='background-color:#00126b; color:#ffffff;'><th style='padding:6px 8px; text-align:left;'>Profile #</th><th style='padding:6px 8px; text-align:left;'>Generator</th><th style='padding:6px 8px; text-align:center;'>WIN</th><th style='padding:6px 8px; text-align:right;'>U35 Tons</th><th style='padding:6px 8px; text-align:center;'>Loads</th><th style='padding:6px 8px; text-align:right;'>Avg VOC (ppm)</th><th style='padding:6px 8px; text-align:right;'>% Daily VOC Share</th></tr>")
        for d in m['top_voc_drivers'][:10]:
            h.append(
                f"<tr style='border-bottom:1px solid #e1e4e8;'>"
                f"<td style='padding:6px 8px; font-weight:bold; color:#00126b;'>{d['profile_number']}</td>"
                f"<td style='padding:6px 8px; color:#555555;'>{d['generator']}</td>"
                f"<td style='padding:6px 8px; text-align:center;'>{d['win_code']}</td>"
                f"<td style='padding:6px 8px; text-align:right; font-weight:bold;'>{d['tons']:,.2f}</td>"
                f"<td style='padding:6px 8px; text-align:center;'>{d['loads']}</td>"
                f"<td style='padding:6px 8px; text-align:right; color:#d9534f; font-weight:bold;'>{d['avg_voc_ppm']}</td>"
                f"<td style='padding:6px 8px; text-align:right; font-weight:bold;'>{d['share_pct']}%</td>"
                f"</tr>"
            )
        h.append("</table>")
    else:
        h.append("<p style='color:#28a745; font-size:13px; font-weight:bold;'>[OK] No VOC (>0 ppm) profiles received today.</p>")

    # SECTION 4: Daily Profile Summary Table
    h.append("<h3 style='margin:20px 0 12px 0; color:#00126b; font-size:16px; border-bottom:2px solid #00126b; padding-bottom:6px;'>4. 📋 Daily Profile Receipt Summary</h3>")
    if m['profile_summary']:
        h.append("<table style='width:100%; border-collapse:collapse; margin-bottom:20px; font-size:12px;'>")
        h.append("<tr style='background-color:#495057; color:#ffffff;'><th style='padding:6px 8px; text-align:left;'>Profile #</th><th style='padding:6px 8px; text-align:left;'>Generator</th><th style='padding:6px 8px; text-align:center;'>WIN</th><th style='padding:6px 8px; text-align:center;'>Loads</th><th style='padding:6px 8px; text-align:right;'>Total Tons</th><th style='padding:6px 8px; text-align:right;'>U35 Tons</th><th style='padding:6px 8px; text-align:right;'>U31 Gallons</th><th style='padding:6px 8px; text-align:right;'>VOC (ppm)</th></tr>")
        for p in m['profile_summary']:
            u31_gal_str = f"{p['gallons']:,.0f}" if p['gallons'] > 0 else "---"
            h.append(
                f"<tr style='border-bottom:1px solid #e1e4e8;'>"
                f"<td style='padding:6px 8px; font-weight:bold;'>{p['profile_number']}</td>"
                f"<td style='padding:6px 8px; color:#555555;'>{p['generator']}</td>"
                f"<td style='padding:6px 8px; text-align:center;'>{p['win_code']}</td>"
                f"<td style='padding:6px 8px; text-align:center; font-weight:bold;'>{p['loads']}</td>"
                f"<td style='padding:6px 8px; text-align:right; font-weight:bold;'>{p['total_tons']:,.2f}</td>"
                f"<td style='padding:6px 8px; text-align:right;'>{p['u35_tons']:,.2f}</td>"
                f"<td style='padding:6px 8px; text-align:right;'>{u31_gal_str}</td>"
                f"<td style='padding:6px 8px; text-align:right;'>{p['avg_voc_ppm']}</td>"
                f"</tr>"
            )
        h.append("</table>")
    else:
        h.append("<p style='color:#6c757d; font-size:13px;'>No profile receipts recorded for this date.</p>")

    # SECTION 5: LAS Action Items
    h.append("<h3 style='margin:20px 0 12px 0; color:#00126b; font-size:16px; border-bottom:2px solid #00126b; padding-bottom:6px;'>5. ⚠️ Daily LAS Summary & Action Items</h3>")
    
    # 5A. Untested Received
    h.append(f"<div style='font-weight:bold; color:#d9534f; margin-bottom:6px;'>[ATTENTION] 5A. Received LAS Loads Missing Lab/Profile Updates ({len(m['received_untested'])})</div>")
    if m['received_untested']:
        h.append("<table style='width:100%; border-collapse:collapse; margin-bottom:16px; font-size:12px;'>")
        h.append("<tr style='background-color:#d9534f; color:#ffffff;'><th style='padding:6px 8px; text-align:left;'>Ticket #</th><th style='padding:6px 8px; text-align:left;'>Manifest #</th><th style='padding:6px 8px; text-align:left;'>Profile #</th><th style='padding:6px 8px; text-align:left;'>Generator</th><th style='padding:6px 8px; text-align:left;'>LAS Tags</th></tr>")
        for r in m['received_untested']:
            h.append(
                f"<tr style='border-bottom:1px solid #e1e4e8;'>"
                f"<td style='padding:6px 8px;'>{r.get('truck_id') or r.get('load_number') or '---'}</td>"
                f"<td style='padding:6px 8px;'>{r.get('manifest_number') or '---'}</td>"
                f"<td style='padding:6px 8px; font-weight:bold;'>{r.get('profile_number')}</td>"
                f"<td style='padding:6px 8px;'>{r.get('generator') or '---'}</td>"
                f"<td style='padding:6px 8px; color:#d9534f; font-weight:bold;'>{', '.join(r.get('las_tags', []))}</td>"
                f"</tr>"
            )
        h.append("</table>")
    else:
        h.append("<p style='color:#28a745; font-size:13px; font-weight:bold; margin-bottom:16px;'>[OK] All received LAS loads today have updated lab/approval status!</p>")

    # 5B. Scheduled Unreceived
    h.append(f"<div style='font-weight:bold; color:#0275d8; margin-bottom:6px;'>[SCHEDULED] 5B. Scheduled LAS Loads NOT Received ({len(m['scheduled_unreceived'])})</div>")
    if m['scheduled_unreceived']:
        h.append("<table style='width:100%; border-collapse:collapse; margin-bottom:20px; font-size:12px;'>")
        h.append("<tr style='background-color:#0275d8; color:#ffffff;'><th style='padding:6px 8px; text-align:left;'>Profile #</th><th style='padding:6px 8px; text-align:left;'>Generator</th><th style='padding:6px 8px; text-align:center;'>WIN</th><th style='padding:6px 8px; text-align:center;'>Loads Sched</th><th style='padding:6px 8px; text-align:left;'>LAS Tags</th></tr>")
        for s in m['scheduled_unreceived']:
            h.append(
                f"<tr style='border-bottom:1px solid #e1e4e8;'>"
                f"<td style='padding:6px 8px; font-weight:bold;'>{s.get('profile_number')}</td>"
                f"<td style='padding:6px 8px;'>{s.get('generator') or '---'}</td>"
                f"<td style='padding:6px 8px; text-align:center;'>{s.get('routing_code') or '---'}</td>"
                f"<td style='padding:6px 8px; text-align:center;'>{s.get('load_count', 1)}</td>"
                f"<td style='padding:6px 8px; color:#d9534f; font-weight:bold;'>{', '.join(s.get('las_tags', []))}</td>"
                f"</tr>"
            )
        h.append("</table>")
    else:
        h.append("<p style='color:#28a745; font-size:13px; font-weight:bold; margin-bottom:20px;'>[OK] All scheduled LAS loads for today have been received!</p>")

    # Footer
    h.append("<hr style='border:none; border-top:1px solid #e1e4e8; margin:24px 0 12px 0;'>")
    h.append("<div style='font-size:11px; color:#6c757d; text-align:center;'>Clean Harbors Buttonwillow Facility &bull; 25000 W. Lokern Rd, Buttonwillow CA 93206 &bull; Automated Operations & LAS Monitoring System</div>")
    h.append("</div></div></body></html>")

    html_body = "".join(h)
    return subject, html_body, m

def generate_and_send_las_digest(target_date=None, recipient=None):
    """
    Generates and sends the daily Operations & LAS summary digest covering:
    1. Multi-unit operations, tonnage, volumes, and VOC compliance
    2. MTD and YTD permit limits
    3. Daily profile summaries
    4. Received untested LAS loads and scheduled unreceived loads
    """
    if not target_date:
        target_date = datetime.now().strftime('%Y-%m-%d')
    if not recipient:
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
