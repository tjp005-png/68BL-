import re
import math
import io
from io import BytesIO
from datetime import datetime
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

def evaluate_and_update_voc_requirement(conn, profile, drum_id, manifest, status, commit_audit=True):
    if not profile or profile == "N/A": return "UNKNOWN PROFILE"

    today_str = datetime.now().strftime("%Y-%m-%d")
    trigger_alert = ""
    
    from database import ensure_profile_exists
    ensure_profile_exists(conn, profile, commit=False)
    
    master_row = conn.execute("SELECT voc_percentage FROM profiles WHERE profile_number = ?", (profile,)).fetchone()
    try:
        baseline_voc = float(master_row[0]) if (master_row and master_row[0] is not None) else -1.0
    except (ValueError, TypeError):
        baseline_voc = -1.0
    cp_number = "________" 

    tracker_row = conn.execute("SELECT drums_since_last_test, last_voc_test_date FROM compliance_tracker WHERE profile = ?", (profile,)).fetchone()

    if not tracker_row:
        if commit_audit:
            conn.execute("INSERT INTO compliance_tracker (profile, last_voc_test_date, drums_since_last_test) VALUES (?, ?, ?)", (profile, today_str, 1))
        drums_count = 1
    else:
        try:
            drums_count = int(tracker_row[0]) + 1
        except (ValueError, TypeError):
            drums_count = 1
    
    if status == "NOT FOUND" or (not tracker_row and baseline_voc < 0):
        trigger_alert = f"NEW PROFILE CP1 / VOC (CP: {cp_number})"
        drums_count = 1
        if commit_audit:
            conn.execute("UPDATE compliance_tracker SET last_voc_test_date = ? WHERE profile = ?", (today_str, profile))
        
    elif status == "EXPIRED":
        trigger_alert = f"EXPIRED PROFILE RECERT / VOC (CP: {cp_number})"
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

def process_drums(conn, drums, commit_audit=True, respect_manual_picks=False):
    picklist = []
    total_samples = 0
    sample_counter = 1 
    session_tested_profiles = set()
    today = datetime.now().date()
    import pandas as pd
    
    processed_drums = []
    for d in drums:
        if d.get('is_asbestos') or str(d.get('waste_code', '')).strip().upper() == 'CNIA' or 'CNIA' in str(d.get('profile', '')).upper():
            processed_drums.append({
                **d, "is_asbestos": True, "voc_testing_trigger": "ASBESTOS - DO NOT SAMPLE",
                "potential_trigger": "ASBESTOS - DO NOT SAMPLE",
                "coding_notes": "Asbestos - Do Not Open/Sample", "is_magnet": False,
                "prof_status": "VALID", "baseline_voc": 0.0, "generator": d.get('generator') or "ASBESTOS / CNIA"
            })
            continue

        status = "VALID"
        profile_num = str(d.get('profile', '') or '').strip().upper()
        from database import ensure_profile_exists
        ensure_profile_exists(conn, profile_num, commit=False)
        prof_row = conn.execute("SELECT status, expiration_date, special_handling, voc_percentage, generator FROM profiles WHERE profile_number = ?", (profile_num,)).fetchone()
        
        baseline_voc = -1.0
        coding_notes = ""
        generator_name = ""
        if not prof_row or str(prof_row['status'] or '').strip().upper() == 'NOT FOUND': 
            status = "NOT FOUND"
        else:
            coding_notes = prof_row['special_handling'] if prof_row['special_handling'] else ""
            raw_gen = str(prof_row['generator'] or '').strip()
            generator_name = raw_gen if raw_gen.lower() not in ('none', 'null', 'nan') else ""
            try:
                baseline_voc = float(prof_row['voc_percentage']) if prof_row['voc_percentage'] is not None else -1.0
            except:
                baseline_voc = -1.0

            raw_status = str(prof_row['status'] or '').strip().upper()
            if raw_status in ['EXPIRED', 'EXP', 'INACTIVE', 'RECERTIFICATION']:
                status = "EXPIRED"
            elif prof_row['expiration_date']:
                exp_str = str(prof_row['expiration_date']).strip().lower()
                if exp_str != "no date":
                    try:
                        exp_dt = pd.to_datetime(exp_str, errors='coerce')
                        if pd.notna(exp_dt) and exp_dt.date() < today:
                            status = "EXPIRED"
                    except: pass

            # Verify that annual VOC analytical re-certification date is within active 365-day window
            tracker = conn.execute("SELECT last_voc_test_date FROM compliance_tracker WHERE profile = ?", (profile_num,)).fetchone()
            if tracker and tracker[0]:
                try:
                    last_voc_dt = pd.to_datetime(tracker[0], errors='coerce')
                    if pd.notna(last_voc_dt) and (today - last_voc_dt.date()).days > 365:
                        status = "EXPIRED"
                except: pass

        if profile_num in session_tested_profiles:
            status = "VALID"

        # Compute potential trigger for UI preview even if drum isn't initially picked
        potential_trig = evaluate_and_update_voc_requirement(conn, profile_num, d.get('drum_id', ''), d.get('manifest', ''), status, commit_audit=False)

        # Prioritize magnets: NEW PROFILE, EXPIRED/RECERT, or VOC > 50 ppmw
        is_magnet = (status in ['NOT FOUND', 'EXPIRED']) or (baseline_voc > 50.0)
        processed_drums.append({
            **d, "profile": profile_num or d.get('profile', 'N/A'),
            "prof_status": status, "baseline_voc": baseline_voc,
            "coding_notes": coding_notes, "is_magnet": is_magnet,
            "generator": generator_name, "potential_trigger": potential_trig
        })

    asbestos_drums = [d for d in processed_drums if d.get('is_asbestos')]
    other_drums = [d for d in processed_drums if not d.get('is_asbestos')]

    for d in asbestos_drums:
        # Asbestos drums are surfaced at the top of the picklist and excluded from sampling.
        picklist.append({**d, "reason_not_sampled": "Asbestos - DO NOT SAMPLE", "is_sampled": "No", "sample_num": "ASBESTOS", "voc_testing_trigger": "ASBESTOS - DO NOT SAMPLE"})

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
                if d.get('profile', '') in session_tested_profiles:
                    curr_status = "VALID"

                voc_req = evaluate_and_update_voc_requirement(conn, d['profile'], d['drum_id'], d['manifest'], curr_status, commit_audit=commit_audit)
                trig = voc_req
                if "VOC" in voc_req or "RECERT" in voc_req or "NEW" in voc_req:
                    session_tested_profiles.add(d.get('profile', ''))
            
            picklist.append({
                **d, "reason_not_sampled": "" if is_target else "Not Selected",
                "is_sampled": "Yes" if is_target else "No", "sample_num": s_num,
                "voc_testing_trigger": trig
            })

    return picklist, total_samples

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

                display_profile = profile_val if profile_val else "N/A"

                if profile_val and ('INTER' in profile_val or profile_val == 'SBND'):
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
                            
                # UPGRADED: Never delete asbestos drums just because they lack a waste code
                if waste_code not in PERMITTED_CODES and not is_asbestos: 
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
                
                all_drums.append({
                    "drum_id": drum_id_val if drum_id_val else "UNKNOWN",
                    "profile": profile_val if profile_val else "N/A", "display_profile": display_profile,
                    "manifest": manifest_str, "manifest_line": manifest_line_num,
                    "accumulation_date": raw_date,
                    "was_date_blank": was_date_blank,
                    "is_asbestos": is_asbestos, "container_size": container_size,
                    "waste_code": waste_code, "page_index": page_num, 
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
    if "NEW" in upper or "CP1" in upper or "CP-1" in upper:
        return "<font color=\"#B71C1C\"><b>CP-1 (GC Required)</b></font>"
    elif "RECERT" in upper or "EXPIRED" in upper:
        return "<font color=\"#B71C1C\"><b>Recert (VOCA)</b></font>"
    elif "VOC" in upper:
        return "<font color=\"#0D47A1\"><b>FP / VOC (VOCA)</b></font>"
    elif "FINGERPRINT" in upper:
        return "Fingerprint"
    return safe_xml(voc_trigger)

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

    # Lab Sheet correctly ignores Asbestos (is_sampled == "Yes")
    sampled_drums = [d for d in picklist_data if d.get('is_sampled') == "Yes"]
    if not sampled_drums:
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

            table_data.append([
                Paragraph(s_num, cell_style_center),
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

def create_pdf_report(output_buffer, title_text, picklist_data, total_samples):
    doc = SimpleDocTemplate(output_buffer, pagesize=letter, topMargin=1.0*inch, bottomMargin=1.0*inch, leftMargin=0.75*inch, rightMargin=0.75*inch)
    story, styles = [], getSampleStyleSheet()
    total_items_in_load = len(picklist_data) 
    
    # Filter to sampled rows only; asbestos drums are excluded from the PDF report.
    pdf_rows = [row for row in picklist_data if row['is_sampled'] == "Yes"]
    
    # Sorts regular samples numerically by their Sample ID (#1, #2, etc.)
    pdf_rows.sort(key=lambda x: (
        int(x.get('sample_num', '').replace('#', '')) if str(x.get('sample_num', '')).startswith('#') else 999999,
        x.get('drum_id', '')
    ))
    
    header = ["#", "Sample ID", "Drum ID", "Manifest", "Profile", "Code", "Pulled"]
    data = [header]

    for i, row in enumerate(pdf_rows, 1):
        dp = safe_xml(row.get('display_profile', row['profile']))
        waste_code = safe_xml(row.get('waste_code', ''))
        sample_val = row.get('sample_num', '-')
            
        data.append([i, sample_val, row['drum_id'], row['manifest'], dp, waste_code, ""])

    if len(data) == 1:
        story.append(Paragraph("No items in list.", styles['Normal']))
    else:
        t = Table(data, colWidths=[0.3*inch, 1.1*inch, 1.3*inch, 1.2*inch, 1.4*inch, 0.7*inch, 1.0*inch], repeatRows=1)
        t.setStyle(TableStyle([
            ('TEXTCOLOR', (0,0), (-1,0), colors.black), ('ALIGN', (0,0), (-1,-1), 'CENTER'),
            ('VALIGN', (0,0), (-1,-1), 'MIDDLE'), ('FONTNAME', (0,0), (-1,0), 'Helvetica-Bold'),
            ('GRID', (0,0), (-1,-1), 1, colors.black), ('FONTSIZE', (0,1), (-1,-1), 9),
            ('BOTTOMPADDING', (0,0), (-1,0), 12),
        ]))
        story.append(t)

    story.append(Spacer(1, 0.4*inch))
    s_style = styles['h4']
    s_style.leading = 16
    story.append(Paragraph(f"Total Samples Required: {total_samples}", s_style))
    story.append(Paragraph(f"Total Drums on Trailer: {total_items_in_load}", s_style))
    story.append(Spacer(1, 0.3*inch))
    
    story.append(Paragraph("<b>Discrepancies (Missing / Extra Drums)</b>", styles['h4']))
    disc_data = [["Drum ID", "Missing or Extra?", "Profile / Notes"]]
    for _ in range(4): disc_data.append(["", "", ""])
        
    disc_table = Table(disc_data, colWidths=[2.0*inch, 1.5*inch, 3.5*inch])
    disc_table.setStyle(TableStyle([
        ('TEXTCOLOR', (0,0), (-1,0), colors.black), ('ALIGN', (0,0), (-1,-1), 'CENTER'),
        ('VALIGN', (0,0), (-1,-1), 'MIDDLE'), ('FONTNAME', (0,0), (-1,0), 'Helvetica-Bold'),
        ('BACKGROUND', (0,0), (-1,0), colors.lightgrey), ('GRID', (0,0), (-1,-1), 1, colors.black), 
        ('BOTTOMPADDING', (0,1), (-1,-1), 16), 
    ]))
    story.append(disc_table)
    
    def on_page(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica-Bold", 16)
        canvas.drawCentredString(letter[0]/2, letter[1]-0.75*inch, title_text)
        canvas.setFont("Helvetica", 10)
        canvas.drawString(inch, letter[1]-0.95*inch, f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M')}")
        canvas.restoreState()

    doc.build(story, onFirstPage=on_page, onLaterPages=on_page)