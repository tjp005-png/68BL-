# excel_exports.py
"""Centralized Excel Workbook Generation Services.

Contains all openpyxl styling, layouts, and data exports for:
- WVI Export (generate_wvi_excel)
- Daily 2026 VOC Tracking (build_2026voc_excel)
- Daily Styled Operations Report (generate_daily_styled_excel)
- Compliance Reports (generate_compliance_excel)
- Profile Variance Analysis (generate_profile_variance_excel)
"""

import os
import io
import re
import json
import difflib
from flask import jsonify

LDR_OPTIONS_MAP = {
    1: 'This is not subject to LDR. Everything is below the RTS/UTS.',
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
from datetime import datetime, date, timedelta
from io import BytesIO
from contextlib import closing
import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter
import pandas as pd
from database import get_db_connection
from profile_services import get_merged_profile_data, parse_ph_range, get_voc_ppm



def format_wvi_notes(text):
    """Clean and format semicolon-delimited WVI notes with clean line breaks and bullet spacing."""
    if not text:
        return ''
    t = str(text).replace('\ufffd', '').strip()
    t = re.sub(r':\s*;\s*', ':\n- ', t)
    raw_parts = [p.strip() for p in t.split(';') if p.strip()]
    if len(raw_parts) <= 1 and '\n' not in t:
        return t
    
    formatted_lines = []
    for part in raw_parts:
        for sub in part.split('\n'):
            sub = sub.strip()
            if not sub:
                continue
            if sub.endswith(':'):
                formatted_lines.append(sub)
            elif sub.startswith('- ') or sub.startswith('• '):
                formatted_lines.append(sub)
            else:
                formatted_lines.append(f"- {sub}")
    return '\n'.join(formatted_lines)

def generate_wvi_excel(profile_number):
    profile_clean = str(profile_number).strip().upper()
    
    # 1. Fetch data from profiles, profile_wvi, and waste_acceptance_log tables
    with closing(get_db_connection()) as conn:
        p_row = conn.execute(
            'SELECT * FROM profiles WHERE TRIM(UPPER(profile_number)) = ? '
            'ORDER BY COALESCE(is_user_modified, 0) DESC, rowid DESC LIMIT 1',
            (profile_clean,),
        ).fetchone()
        w_row = conn.execute('SELECT * FROM profile_wvi WHERE TRIM(UPPER(profile)) = ?', (profile_clean,)).fetchone()
        wa_row = conn.execute('''
            SELECT id, expiration_date, status, cp1_lab_number 
            FROM waste_acceptance_log 
            WHERE TRIM(UPPER(profile_number)) = ? AND COALESCE(is_archived, 0) = 0
        ''', (profile_clean,)).fetchone()
        if not p_row or not w_row:
            try:
                from database import ensure_profile_exists, sync_profile_from_wvi_file
                if not p_row:
                    p_row = ensure_profile_exists(conn, profile_clean)
                if not w_row:
                    sync_profile_from_wvi_file(conn, profile_clean)
                    w_row = conn.execute('SELECT * FROM profile_wvi WHERE TRIM(UPPER(profile)) = ?', (profile_clean,)).fetchone()
            except Exception:
                pass
        
    if not p_row and not w_row and not wa_row:
        return None, None
        
    win_code = str(p_row['win_code'] if (p_row and p_row['win_code']) else '').strip().upper()
    lab_num_clean = str(p_row['lab_number'] if (p_row and p_row['lab_number']) else (wa_row['cp1_lab_number'] if (wa_row and 'cp1_lab_number' in wa_row.keys() and wa_row['cp1_lab_number']) else (w_row['lab_num'] if (w_row and w_row['lab_num']) else ''))).strip().upper()
    is_monolith = "MONOLITH" in lab_num_clean or "MONO" in lab_num_clean
        
    # Uses canonical parse_ph_range & get_voc_ppm imported from profile_services (handles <2.0, <=2.0, >12.5, >=12.5, etc.)
    # Check if user modified in Hub
    is_user_mod = bool(p_row and ('is_user_modified' in p_row.keys()) and p_row['is_user_modified'])

    def _clean_text_opt(val):
        s = str(val or '').strip()
        return '' if s.upper() in ('', 'NONE', 'NULL', 'NAN', '---') else s

    p_phys = _clean_text_opt(p_row['physical_appearance']) if (p_row and 'physical_appearance' in p_row.keys()) else ''
    w_phys = _clean_text_opt(w_row['physical_description']) if (w_row and 'physical_description' in w_row.keys()) else ''
    resolved_phys = (p_phys or w_phys) if is_user_mod else (w_phys or p_phys)

    p_color = _clean_text_opt(p_row['color']) if (p_row and 'color' in p_row.keys()) else ''
    w_color = _clean_text_opt(w_row['color']) if (w_row and 'color' in w_row.keys()) else ''
    resolved_color = (p_color or w_color) if is_user_mod else (w_color or p_color)
    if not resolved_color:
        from database import extract_color_from_text
        resolved_color = (
            extract_color_from_text(resolved_phys)
            or extract_color_from_text(w_row['notes_revisions'] if w_row else '')
            or ''
        )

    p_fed = _clean_text_opt(p_row['federal_waste_code']) if (p_row and 'federal_waste_code' in p_row.keys()) else ''
    w_fed = _clean_text_opt(w_row['federal_waste_codes']) if (w_row and 'federal_waste_codes' in w_row.keys()) else ''
    resolved_fed = ((p_fed or w_fed) if is_user_mod else (w_fed or p_fed)) or 'NONE'

    # Conglomerate Unloading & Handling Instructions identically to the Master Profile data screen (#dashUnloading)
    raw_custom_unload = _clean_text_opt(p_row['unloading_instructions']) if (p_row and 'unloading_instructions' in p_row.keys()) else ''
    raw_wvi_unload = _clean_text_opt(w_row['unloading_instructions']) if (w_row and 'unloading_instructions' in w_row.keys()) else ''
    raw_custom_handling = _clean_text_opt(p_row['special_handling']) if (p_row and 'special_handling' in p_row.keys()) else ''
    raw_wvi_handling = _clean_text_opt(w_row['handling_instruction']) if (w_row and 'handling_instruction' in w_row.keys()) else ''

    resolved_unloading_and_handling = (
        raw_custom_unload
        or raw_wvi_unload
        or raw_custom_handling
        or ('' if is_user_mod else raw_wvi_handling)
    )
    if not resolved_unloading_and_handling:
        if win_code == 'CNIA':
            resolved_unloading_and_handling = "CONTAINS ASBESTOS DO NOT SAMPLE"
        elif win_code == 'CNON':
            resolved_unloading_and_handling = "DIRECT WASTE TO LANDFILL - FOLLOW NORM PROTOCOL"
        elif win_code in ['CCS', 'CCSM'] or win_code.startswith('CCS'):
            resolved_unloading_and_handling = "FOLLOW RED FOLDER"
        else:
            resolved_unloading_and_handling = "DIRECT WASTE TO LANDFILL"
    elif (
        raw_custom_unload
        and raw_custom_handling
        and raw_custom_unload.upper() != raw_custom_handling.upper()
        and raw_custom_handling.upper() not in raw_custom_unload.upper()
    ):
        resolved_unloading_and_handling = f"{raw_custom_unload} ({raw_custom_handling})"

    raw_ph_text = _clean_text_opt(p_row['ph_range']) if (p_row and 'ph_range' in p_row.keys()) else ''

    # Combine data from tables (Prioritize p_row when profile was user-modified in Hub)
    combined = {
        'profile': profile_clean,
        'generator_name': (p_row['generator'] if (p_row and p_row['generator']) else (w_row['generator_name'] if w_row else '')) if is_user_mod else (w_row['generator_name'] if (w_row and w_row['generator_name']) else (p_row['generator'] if p_row else '')),
        'waste_name': (p_row['waste_description'] if (p_row and p_row['waste_description']) else (w_row['waste_name'] if w_row else '')) if is_user_mod else (w_row['waste_name'] if (w_row and w_row['waste_name']) else (p_row['waste_description'] if p_row else '')),
        'physical_description': resolved_phys,
        'color': resolved_color,
        'ldr': (p_row['ldr_required'] if (p_row and p_row['ldr_required']) else (w_row['ldr'] if w_row else '')) if is_user_mod else (w_row['ldr'] if (w_row and w_row['ldr']) else (p_row['ldr_required'] if p_row else '')),
        'state_waste_codes': (p_row['state_waste_code'] if (p_row and p_row['state_waste_code']) else (w_row['state_waste_codes'] if w_row else '')) if is_user_mod else (w_row['state_waste_codes'] if (w_row and w_row['state_waste_codes']) else (p_row['state_waste_code'] if p_row else '')),
        'federal_waste_codes': resolved_fed,
        'dot_description': (p_row['dot_description'] if (p_row and p_row['dot_description']) else (w_row['dot_description'] if w_row else '')) if is_user_mod else (w_row['dot_description'] if (w_row and w_row['dot_description']) else (p_row['dot_description'] if p_row else '')),
        'handling_instruction': (
            str(p_row['special_handling']).strip() if (p_row and 'special_handling' in p_row.keys() and p_row['special_handling'] and str(p_row['special_handling']).strip() != '')
            else (w_row['handling_instruction'] if (w_row and w_row['handling_instruction']) else '')
        ),
        'sample_procedures': (
            str(p_row['sample_procedures']).strip() if (p_row and 'sample_procedures' in p_row.keys() and p_row['sample_procedures'] and str(p_row['sample_procedures']).strip() != '')
            else (w_row['sample_procedures'] if (w_row and w_row['sample_procedures']) else '')
        ),
        'verification_procedures': (
            str(p_row['verification_procedures']).strip() if (p_row and 'verification_procedures' in p_row.keys() and p_row['verification_procedures'] and str(p_row['verification_procedures']).strip() != '')
            else (w_row['verification_procedures'] if (w_row and w_row['verification_procedures'] and "FINGER" not in str(w_row['verification_procedures']).upper())
            else ("Visual" if (win_code == 'CNIA' or is_monolith) else "VERIFY FINGERPRINT RESULTS AND PHYSICAL DESCRIPTION WITH PROFILE"))
        ),
        'ph_min': (parse_ph_range(p_row['ph_range'])[0] if (p_row and p_row['ph_range']) else (w_row['ph_min'] if w_row else None)) if is_user_mod else (w_row['ph_min'] if (w_row and w_row['ph_min'] is not None) else None),
        'ph_max': (parse_ph_range(p_row['ph_range'])[1] if (p_row and p_row['ph_range']) else (w_row['ph_max'] if w_row else None)) if is_user_mod else (w_row['ph_max'] if (w_row and w_row['ph_max'] is not None) else None),
        'sulfides': (
            (p_row['sulfide'] if (p_row and p_row['sulfide']) else (w_row['sulfides'] if w_row else ''))
            if is_user_mod
            else (
                w_row['sulfides']
                if (w_row and w_row['sulfides'])
                else ('' if (w_row and w_row['filename']) else (p_row['sulfide'] if (p_row and p_row['sulfide']) else ''))
            )
        ),
        'cyanide': (p_row['cyanide'] if (p_row and p_row['cyanide']) else (w_row['cyanide'] if w_row else '')) if is_user_mod else (w_row['cyanide'] if (w_row and w_row['cyanide']) else (p_row['cyanide'] if p_row else '')),
        'free_liquids': (p_row['free_liquids'] if (p_row and p_row['free_liquids']) else (w_row['free_liquids'] if w_row else '')) if is_user_mod else (w_row['free_liquids'] if (w_row and w_row['free_liquids']) else (p_row['free_liquids'] if p_row else '')),
        'flashpoint': (p_row['flash_point'] if (p_row and p_row['flash_point']) else (w_row['flashpoint'] if w_row else '')) if is_user_mod else (w_row['flashpoint'] if (w_row and w_row['flashpoint']) else (p_row['flash_point'] if p_row else '')),
        'unloading_instructions': resolved_unloading_and_handling,
        'special_instructions': (
            str(p_row['special_instructions']).strip() if (p_row and 'special_instructions' in p_row.keys() and p_row['special_instructions'] and str(p_row['special_instructions']).strip() != '')
            else ("FOLLOW NORM PROTOCOL - TR TO ATTACH RAD READING TO WEIGHT TICKET" if win_code == 'CNON' else '')
        ),
        'reactivity_codes': w_row['reactivity_codes'] if (w_row and w_row['reactivity_codes']) else 'NONE',
        'approved_date': w_row['approved_date'] if (w_row and w_row['approved_date']) else '',
        'expiration_date': (
            str(wa_row['expiration_date']).strip() if (wa_row and wa_row['expiration_date'] and str(wa_row['expiration_date']).strip() not in ('', 'No Date'))
            else (str(p_row['expiration_date']).strip() if (p_row and p_row['expiration_date'] and str(p_row['expiration_date']).strip() not in ('', 'No Date'))
            else (str(w_row['expiration_date']).strip() if (w_row and w_row['expiration_date'] and str(w_row['expiration_date']).strip() not in ('', 'No Date'))
            else ''))
        ),
        'lab_num': (
            str(p_row['lab_number']).strip() if (p_row and p_row['lab_number'] and str(p_row['lab_number']).strip())
            else (str(wa_row['cp1_lab_number']).strip() if (wa_row and 'cp1_lab_number' in wa_row.keys() and wa_row['cp1_lab_number'] and str(wa_row['cp1_lab_number']).strip())
            else (str(w_row['lab_num']).strip() if (w_row and w_row['lab_num'] and str(w_row['lab_num']).strip())
            else ''))
        ),
        'voc_ppm': (get_voc_ppm(p_row['voc_percentage']) if (p_row and p_row['voc_percentage'] is not None) else (w_row['voc_ppm'] if w_row else None)) if is_user_mod else (w_row['voc_ppm'] if (w_row and w_row['voc_ppm'] is not None) else None),
        'treatment_information': (p_row['treatment_recipe'] if (p_row and 'treatment_recipe' in p_row.keys() and p_row['treatment_recipe']) else (w_row['treatment_information'] if w_row else 'Not applicable')) if is_user_mod else (w_row['treatment_information'] if (w_row and w_row['treatment_information']) else 'Not applicable'),
        'notes_revisions': (
            p_row['notes_revisions']
            if (is_user_mod and p_row and 'notes_revisions' in p_row.keys() and p_row['notes_revisions'] is not None)
            else (
                (p_row['notes_revisions'] if (p_row and 'notes_revisions' in p_row.keys() and p_row['notes_revisions']) else '')
                or (w_row['notes_revisions'] if (w_row and w_row['notes_revisions']) else '')
            )
        ),
        'ldr_option': int(p_row['ldr_option']) if (p_row and 'ldr_option' in p_row.keys() and p_row['ldr_option'] is not None and str(p_row['ldr_option']).isdigit()) else None
    }

    # Convert all string values in combined dictionary to uppercase
    for k, v in combined.items():
        if isinstance(v, str):
            combined[k] = v.upper()

    # Fill in fallback parsed range/voc
    if combined['ph_min'] is None or combined['ph_max'] is None:
        ph_source = (p_row['ph_range'] if (p_row and p_row['ph_range']) else None)
        if not ph_source and w_row:
            from database import parse_ph_from_any_text
            ph_source = parse_ph_from_any_text(
                w_row['notes_revisions'],
                w_row['verification_procedures'],
                w_row['physical_description'],
                w_row['handling_instruction']
            )
        if ph_source:
            ph_min_parsed, ph_max_parsed = parse_ph_range(ph_source)
            if combined['ph_min'] is None:
                combined['ph_min'] = ph_min_parsed
            if combined['ph_max'] is None:
                combined['ph_max'] = ph_max_parsed

    voc_from_profile = get_voc_ppm(p_row['voc_percentage']) if (p_row and p_row['voc_percentage'] is not None) else None
    voc_from_log = None
    try:
        with closing(get_db_connection()) as conn:
            voc_analyzer_row = conn.execute('''
                SELECT voc_analyzer_value, gc_voc_value FROM voc_analyzer_logs
                WHERE TRIM(UPPER(profile_number)) = ?
                  AND (gc_voc_value IS NOT NULL OR voc_analyzer_value IS NOT NULL)
                ORDER BY test_date DESC, id DESC LIMIT 1
            ''', (profile_clean,)).fetchone()
            if voc_analyzer_row is not None:
                # Prefer confirmatory GC reading (preserving 0.0 non-detect) over Analyzer reading on the newest row
                if voc_analyzer_row['gc_voc_value'] is not None:
                    voc_from_log = float(voc_analyzer_row['gc_voc_value'])
                elif voc_analyzer_row['voc_analyzer_value'] is not None:
                    voc_from_log = float(voc_analyzer_row['voc_analyzer_value'])
            else:
                truck_log_row = conn.execute('''
                    SELECT measured_voc FROM truck_logs
                    WHERE TRIM(UPPER(profile_number)) = ? AND measured_voc IS NOT NULL AND measured_voc > 0
                    ORDER BY id DESC LIMIT 1
                ''', (profile_clean,)).fetchone()
                if truck_log_row and truck_log_row['measured_voc'] is not None:
                    voc_from_log = float(truck_log_row['measured_voc'])
    except Exception as ex:
        print(f"Error fetching logged VOC for profile {profile_clean}: {ex}")

    if voc_from_log is not None and voc_from_log > 0:
        combined['voc_ppm'] = voc_from_log
    elif voc_from_profile is not None and voc_from_profile > 0:
        combined['voc_ppm'] = voc_from_profile
    elif combined['voc_ppm'] is None or combined['voc_ppm'] == 0:
        if voc_from_profile is not None:
            combined['voc_ppm'] = voc_from_profile
        elif voc_from_log is not None:
            combined['voc_ppm'] = voc_from_log
        elif w_row and w_row['voc_ppm'] is not None:
            combined['voc_ppm'] = w_row['voc_ppm']

    # Format Sulfides/Cyanide/Free Liquids to NEG/POS style or YES/NO style
    def to_neg_pos(val):
        if not val:
            return 'NEG'
        v_str = str(val).strip().upper()
        if v_str in ['YES', 'TRUE', 'POS', 'POSITIVE', 'Y']:
            return 'POS'
        if v_str in ['NO', 'FALSE', 'NEG', 'NEGATIVE', 'N']:
            return 'NEG'
        return val

    def to_yes_no(val):
        if not val:
            return 'NO'
        v_str = str(val).strip().upper()
        if v_str in ['YES', 'TRUE', 'POS', 'POSITIVE', 'Y']:
            return 'YES'
        if v_str in ['NO', 'FALSE', 'NEG', 'NEGATIVE', 'N']:
            return 'NO'
        return val

    combined['sulfides'] = to_neg_pos(combined['sulfides'])
    combined['cyanide'] = to_neg_pos(combined['cyanide'])
    combined['free_liquids'] = to_yes_no(combined['free_liquids'])

    # Format date outputs
    def format_date_serial_or_string(val):
        if not val:
            return ''
        return str(val)

    combined['approved_date'] = format_date_serial_or_string(combined['approved_date'])
    combined['expiration_date'] = format_date_serial_or_string(combined['expiration_date'])
    
    if combined['expiration_date'] and not combined['approved_date']:
        try:
            import datetime
            exp_str = combined['expiration_date']
            exp_date = None
            if '-' in exp_str:
                # might be YYYY-MM-DD
                parts = exp_str.split('-')
                if len(parts[0]) == 4:
                    exp_date = datetime.datetime.strptime(exp_str, '%Y-%m-%d')
                else:
                    exp_date = datetime.datetime.strptime(exp_str, '%m-%d-%Y')
            elif '/' in exp_str:
                parts = exp_str.split('/')
                if len(parts[2]) == 2:
                    exp_date = datetime.datetime.strptime(exp_str, '%m/%d/%y')
                else:
                    exp_date = datetime.datetime.strptime(exp_str, '%m/%d/%Y')
            
            if exp_date:
                try:
                    app_date = exp_date.replace(year=exp_date.year - 1)
                except ValueError:
                    app_date = exp_date.replace(year=exp_date.year - 1, day=28)
                combined['approved_date'] = app_date.strftime('%m/%d/%Y')
        except Exception:
            pass

    # Ensure both dates are explicitly formatted as MM/DD/YYYY if they are valid
    import datetime
    for date_key in ['approved_date', 'expiration_date']:
        d_val = combined.get(date_key, '')
        if d_val:
            try:
                if '-' in d_val:
                    # check if YYYY-MM-DD
                    parts = d_val.split('-')
                    if len(parts[0]) == 4:
                        parsed = datetime.datetime.strptime(d_val.split(' ')[0], '%Y-%m-%d')
                        combined[date_key] = parsed.strftime('%m/%d/%Y')
            except Exception:
                pass

    # Build the formatted WVI Excel workbook for export.
    wb = openpyxl.Workbook()
    if "Sheet" in wb.sheetnames:
        wb.remove(wb["Sheet"])
    from domain_metrics import sanitize_excel_sheet_title
    ws = wb.create_sheet(title=sanitize_excel_sheet_title(f"WVI {combined['profile']}", default='WVI'))
    ws.views.sheetView[0].showGridLines = False
    
    # Modern Styling Variables
    from openpyxl.styles import PatternFill, Font, Alignment, Border, Side
    from openpyxl.drawing.image import Image
    import os
    
    header_fill = PatternFill(start_color="8B0000", end_color="8B0000", fill_type="solid") # Crimson
    section_fill = PatternFill(start_color="E2E8F0", end_color="E2E8F0", fill_type="solid") # Light Gray
    alt_row_fill = PatternFill(start_color="F8FAFC", end_color="F8FAFC", fill_type="solid")
    
    header_font = Font(color="FFFFFF", bold=True, size=14)
    section_font = Font(color="1E293B", bold=True, size=12)
    label_font = Font(bold=True, color="475569")
    data_font = Font(color="000000")
    
    thin_border = Border(left=Side(style='thin'), right=Side(style='thin'), 
                         top=Side(style='thin'), bottom=Side(style='thin'))
                         
    # Title
    ws.merge_cells('A1:D2')
    title_cell = ws['A1']
    title_cell.value = f"Waste Verification Instructions (WVI)"
    title_cell.font = Font(color="000000", bold=True, size=16)
    title_cell.fill = PatternFill(fill_type=None)
    title_cell.alignment = Alignment(horizontal='center', vertical='center')
    
    # Logo
    try:
        from flask import current_app
        logo_path = os.path.join(current_app.root_path, 'static', 'CLH_BIG.png')
        if os.path.exists(logo_path):
            img = Image(logo_path)
            img.height = 40
            img.width = 135
            ws.add_image(img, 'A1')
    except Exception as e:
        print(f"Could not load logo: {e}")
        pass
    
    # Section 1: Profile Info
    ws['A4'] = "Profile Number:"
    ws['B4'] = combined['profile']
    ws['C4'] = "Approved Date:"
    ws['D4'] = combined['approved_date']
    
    ws['A5'] = "Generator Name:"
    ws['B5'] = combined['generator_name']
    ws['C5'] = "Expiration Date:"
    ws['D5'] = combined['expiration_date']

    ws['A6'] = "Waste Name:"
    ws['B6'] = combined['waste_name']
    ws['C6'] = "Lab Number:"
    ws['D6'] = combined['lab_num']
    
    for row in range(4, 7):
        ws[f'A{row}'].font = label_font
        ws[f'C{row}'].font = label_font
        ws[f'B{row}'].font = data_font
        ws[f'D{row}'].font = data_font
    
    # Section 2: Physical & Chemical Properties
    row = 8
    ws.merge_cells(f'A{row}:D{row}')
    sec1 = ws[f'A{row}']
    sec1.value = "Physical & Chemical Properties"
    sec1.font = section_font
    sec1.fill = section_fill
    sec1.alignment = Alignment(horizontal='left', vertical='center')
    
    ph_ineq_re = re.compile(r'^(?:PH\s*)?(?:<=|>=|<|>|≤|≥|UNDER|BELOW|OVER|ABOVE)\s*\.?\d+', re.IGNORECASE)
    if raw_ph_text and ph_ineq_re.match(raw_ph_text) and (
        is_user_mod
        or (combined['ph_min'] is None and combined['ph_max'] is None)
        or parse_ph_range(raw_ph_text) == (combined['ph_min'], combined['ph_max'])
    ):
        ph_str = raw_ph_text.upper()
    elif combined['ph_min'] is not None and combined['ph_max'] is not None:
        ph_str = f"{combined['ph_min']} - {combined['ph_max']}"
    elif combined['ph_min'] is not None:
        ph_str = str(combined['ph_min'])
    elif combined['ph_max'] is not None:
        ph_str = str(combined['ph_max'])
    else:
        ph_str = raw_ph_text.upper() if raw_ph_text else ""

    properties = [
        ("Physical Description:", combined['physical_description'], "pH Range:", ph_str),
        ("Flash Point:", combined['flashpoint'], "Cyanide:", combined['cyanide']),
        ("Free Liquids:", combined['free_liquids'], "Sulfides:", combined['sulfides']),
        ("VOC PPM:", combined['voc_ppm'], "Color:", combined['color'])
    ]
    
    row += 1
    for i, prop in enumerate(properties):
        ws[f'A{row}'].value = prop[0]
        ws[f'B{row}'].value = prop[1]
        ws[f'C{row}'].value = prop[2]
        ws[f'D{row}'].value = prop[3]
        
        ws[f'A{row}'].font = label_font
        ws[f'C{row}'].font = label_font
        ws[f'B{row}'].font = data_font
        ws[f'D{row}'].font = data_font
        
        if prop[0] == "VOC PPM:":
            ws[f'B{row}'].alignment = Alignment(horizontal='left')
        
        if i % 2 == 0:
            for col in ['A', 'B', 'C', 'D']:
                ws[f'{col}{row}'].fill = alt_row_fill
        row += 1
        
    # Section 3: Regulatory & Shipping
    row += 1
    ws.merge_cells(f'A{row}:D{row}')
    sec2 = ws[f'A{row}']
    sec2.value = "Regulatory & Shipping Information"
    sec2.font = section_font
    sec2.fill = section_fill
    
    ldr_display = combined['ldr']
    if combined.get('ldr_option') and combined['ldr_option'] in LDR_OPTIONS_MAP:
        ldr_display = f"{combined['ldr']} - Option {combined['ldr_option']}: {LDR_OPTIONS_MAP[combined['ldr_option']]}"
        
    reg_info = [
        ("DOT Description:", combined['dot_description'], "", ""),
        ("State Waste Codes:", combined['state_waste_codes'], "Federal Waste Codes:", combined['federal_waste_codes']),
        ("Reactivity Codes:", combined['reactivity_codes'], "", ""),
        ("LDR Required:", ldr_display, "", "")
    ]
    
    row += 1
    for i, reg in enumerate(reg_info):
        ws[f'A{row}'].value = reg[0]
        ws[f'B{row}'].value = reg[1]
        
        if reg[0] in ["DOT Description:", "LDR Required:"]:
            ws.merge_cells(f'B{row}:D{row}')
            ws[f'A{row}'].alignment = Alignment(vertical='top')
            ws[f'B{row}'].alignment = Alignment(wrap_text=True, vertical='top')
            val_str = str(reg[1] or '').strip()
            lines = val_str.split('\n')
            total_lines = sum(max(1, (len(l) + 84) // 85) for l in lines)
            ws.row_dimensions[row].height = max(22, total_lines * 17 + 8)
        else:
            ws[f'C{row}'].value = reg[2]
            ws[f'D{row}'].value = reg[3]
            ws[f'C{row}'].font = label_font
            ws.row_dimensions[row].height = 22
            
        ws[f'A{row}'].font = label_font
        
        if i % 2 == 0:
            for col in ['A', 'B', 'C', 'D']:
                ws[f'{col}{row}'].fill = alt_row_fill
        row += 1
        
    # Section 4: Processing & Instructions
    row += 1
    ws.merge_cells(f'A{row}:D{row}')
    sec3 = ws[f'A{row}']
    sec3.value = "Processing & Instructions"
    sec3.font = section_font
    sec3.fill = section_fill
    
    win_code = str(p_row['win_code'] if p_row else '').strip().upper()
    
    if win_code in ['CBP', 'CNIA', 'CBPR', 'CNON']:
        disposal_loc = "DIRECT TO LANDFILL / ACTIVE CELL"
    elif win_code in ['CBPS', 'CNOS']:
        disposal_loc = "UNIT 31"
    elif win_code in ['CCS', 'CCSM'] or win_code.startswith('CCS'):
        disposal_loc = "DIRECT TO BAYS / STU / TTB"
    else:
        disposal_loc = f"DISPOSAL LOCATION DETERMINED BY WIN ID: {win_code}" if win_code else "TBD"
        
    treatment_info = str(combined.get('treatment_information') or '').strip().upper()
    if not treatment_info or treatment_info in ['NONE', 'NOT APPLICABLE', 'SEE TREATMENT INFORMATION']:
        if p_row and 'treatment_recipe' in p_row.keys() and p_row['treatment_recipe'] is not None and str(p_row['treatment_recipe']).strip():
            treatment_info = str(p_row['treatment_recipe']).strip().upper()
        else:
            if win_code in ['CCS', 'CCSM']:
                treatment_info = "SEE TREATMENT INFORMATION"
            else:
                treatment_info = "NONE"
        
    sample_proc = str(combined.get('sample_procedures') or '').strip().upper()
    if not sample_proc:
        if win_code in ['CBPS', 'CNOS']:
            sample_proc = "COLLECT SAMPLE WITH COLIWASA"
        elif win_code == 'CNIA':
            sample_proc = "NO SAMPLE REQUIRED"
        else:
            sample_proc = "COLLECT SAMPLE WITH SCOOP"

    proc_info = [
        ("Disposal Location:", disposal_loc),
        ("Sample Procedures:", sample_proc),
        ("Unloading & Handling Instructions:", combined['unloading_instructions']),
        ("Special Instructions:", combined.get('special_instructions') or 'NONE'),
        ("Treatment Information:", treatment_info),
        ("Verification Procedures:", combined['verification_procedures']),
        ("Notes / Revisions:", format_wvi_notes(combined['notes_revisions']))
    ]
    
    row += 1
    for i, proc in enumerate(proc_info):
        ws[f'A{row}'].value = proc[0]
        ws[f'B{row}'].value = proc[1]
        ws.merge_cells(f'B{row}:D{row}')
        
        ws[f'A{row}'].font = label_font
        ws[f'A{row}'].alignment = Alignment(wrap_text=True, vertical='top')
        ws[f'B{row}'].font = data_font
        ws[f'B{row}'].alignment = Alignment(wrap_text=True, vertical='top')
        
        val_str = str(proc[1] or '').strip()
        lines = val_str.split('\n')
        total_lines = sum(max(1, (len(l) + 84) // 85) for l in lines)
        ws.row_dimensions[row].height = max(24, total_lines * 17 + 8)
        
        if i % 2 == 0:
            for col in ['A', 'B', 'C', 'D']:
                ws[f'{col}{row}'].fill = alt_row_fill
        row += 1
        
    # Column Widths & Print Setup
    ws.column_dimensions['A'].width = 33
    ws.column_dimensions['B'].width = 47
    ws.column_dimensions['C'].width = 23
    ws.column_dimensions['D'].width = 30
    
    ws.page_setup.orientation = ws.ORIENTATION_LANDSCAPE
    ws.page_setup.fitToWidth = False
    ws.page_setup.fitToHeight = False
    
    ws.page_margins.left = 0.25
    ws.page_margins.right = 0.25
    ws.page_margins.top = 0.5
    ws.page_margins.bottom = 0.5
    
    # Save to a memory buffer
    output_io = io.BytesIO()
    wb.save(output_io)
    output_io.seek(0)

    filename = f"{combined['profile']}.xlsx"
    return output_io, filename

def build_2026voc_excel(trucks, selected_date):
    import openpyxl
    from openpyxl.styles import Font

    wb = openpyxl.Workbook()
    
    # Setup exact 5 sheets matching I:\Buttonwillow\VOCs and TONNAGE by YEAR\2026VOC
    ws35 = wb.active
    ws35.title = '35'
    ws_non = wb.create_sheet(title='NON-VOC')
    ws31 = wb.create_sheet(title='31 GALLONS ')
    ws_s34 = wb.create_sheet(title='STORAGE TO 34')
    ws_tw = wb.create_sheet(title='TREATED WASTE (34 TO 35)')

    # Sheet 1: '35'
    ws35['A1'] = 'DAILY WMU 35 VOC TRACKING'
    ws35['A1'].font = Font(bold=True, size=12)
    ws35.append([]) # Row 2 blank
    headers_35 = ['RECEIVED', 'VOCs (ppm)', 'Weight (Pounds)', 'Weight (TONs)', 'VOCSxWt.', 'MANIFEST #', 'APPROVAL #', 'WMU', 'Weighmaster Load No.']
    ws35.append(headers_35)
    for col in range(1, 10):
        ws35.cell(row=3, column=col).font = Font(bold=True)

    # Sheet 2: 'NON-VOC'
    ws_non['A1'] = "DAILY NON-VOC'S REPORT"
    ws_non['A1'].font = Font(bold=True, size=12)
    headers_non = ['RECEIVED', 'VOCs ppm', 'Pounds', 'TONs', 'VOCS/Wt.', 'MANIFEST #', 'APPROVAL #', 'WMU', 'Weighmaster Load No.']
    ws_non.append(headers_non)
    for col in range(1, 10):
        ws_non.cell(row=2, column=col).font = Font(bold=True)

    # Sheet 3: '31 GALLONS '
    ws31.append([])
    ws31['A2'] = 'GALLONS PER LOAD CALCULATOR'
    ws31['A2'].font = Font(bold=True, size=12)
    ws31.append([])
    headers_31 = ['SPECIFIC GRAVITY', 'NET (LBS) WEIGHT OF LOAD', 'GALLONS PER LOAD', 'WEIGHT TICKET #', 'WMU #']
    ws31.append(headers_31)
    for col in range(1, 6):
        ws31.cell(row=4, column=col).font = Font(bold=True)

    # Sheet 4: 'STORAGE TO 34'
    ws_s34['A1'] = 'TREATED WASTE TRANSFER TO WMU 34 (for storage) '
    ws_s34['A1'].font = Font(bold=True, size=12)
    headers_s34 = ['DATE', 'STU Batch #s', 'Waste (Tons)', 'Additive (Tons)', 'Waste + Additive (Tons)', 'Water (Tons)', 'VOCs (ppm)', 'VOC/Wt. (PPM)', 'Final Grid', 'Date Moved', 'Cell 35-?', 'Note:', 'ZERO VOC']
    ws_s34.append(headers_s34)
    for col in range(1, 14):
        ws_s34.cell(row=2, column=col).font = Font(bold=True)

    # Sheet 5: 'TREATED WASTE (34 TO 35)'
    ws_tw['A1'] = 'TREATED WASTE TRANSFER TO WMU 35 from STORAGE (from map)'
    ws_tw['A1'].font = Font(bold=True, size=12)
    headers_tw = ['Date ', 'STU Batch #s', 'Waste (Tons)', 'Additive (Tons)', 'Waste + Additive (Tons)', 'Water (Tons) ', 'VOCs (ppm)', 'VOC/Wt.', 'Final Grid', 'Date', 'Cell 35-?']
    ws_tw.append(headers_tw)
    for col in range(1, 12):
        ws_tw.cell(row=2, column=col).font = Font(bold=True)

    row_35_idx = 4
    row_non_idx = 3
    row_31_idx = 5

    try:
        dt_received = datetime.strptime(selected_date, '%Y-%m-%d').date()
    except Exception:
        dt_received = selected_date

    active_trucks = [t for t in trucks if str(t.get('test_status') or '').strip().upper() not in ('VOID', 'VOIDED')]
    voided_trucks = [t for t in trucks if str(t.get('test_status') or '').strip().upper() in ('VOID', 'VOIDED')]

    for t in active_trucks:
        wmu_cell = str(t.get('cell_location', '') or '').strip().upper()
        wmu_grid = str(t.get('grid_location', '') or '').strip().upper()
        
        if wmu_cell and wmu_grid:
            wmu = f"{wmu_cell}/{wmu_grid}"
        elif wmu_cell:
            wmu = wmu_cell
        elif wmu_grid:
            wmu = wmu_grid
        else:
            wmu = '35-7' if '35' in str(t.get('win_code', '')) else ('31' if '31' in str(t.get('win_code', '')) else '35-7')

        try: voc = float(t.get('measured_voc') if t.get('measured_voc') is not None else (t.get('voc_percentage') or 0.0))
        except (ValueError, TypeError): voc = 0.0

        from domain_metrics import compute_ticket_tons_and_lbs
        _, lbs = compute_ticket_tons_and_lbs(
            t.get('net_weight'), t.get('gross_weight'), t.get('exit_weight'), t.get('test_status')
        )

        from domain_metrics import neutralize_excel_formula as _safe_xl
        manifest = _safe_xl(str(t.get('manifest_number', '') or '').strip())
        profile = _safe_xl(str(t.get('profile_number', '') or '').strip())
        ticket = t.get('truck_id') or t.get('load_number', '')
        try:
            ticket = int(ticket)
        except Exception:
            ticket = _safe_xl(str(ticket))

        # Sheet 1: '35'
        if wmu.startswith('35') or '35' in wmu:
            ws35.cell(row=row_35_idx, column=1, value=dt_received)
            ws35.cell(row=row_35_idx, column=2, value=voc)
            ws35.cell(row=row_35_idx, column=3, value=lbs)
            ws35.cell(row=row_35_idx, column=4, value=f"=C{row_35_idx}/2000")
            ws35.cell(row=row_35_idx, column=5, value=f"=D{row_35_idx}*B{row_35_idx}")
            ws35.cell(row=row_35_idx, column=6, value=manifest)
            ws35.cell(row=row_35_idx, column=7, value=profile)
            ws35.cell(row=row_35_idx, column=8, value=wmu)
            ws35.cell(row=row_35_idx, column=9, value=ticket)
            row_35_idx += 1

        # Sheet 2: 'NON-VOC' (Only Unit 31 or STU loads)
        is_unit_31 = '31' in wmu or wmu.startswith('31') or wmu.startswith('U31')
        is_stu = '34' in wmu or 'STU' in wmu or 'BAY' in wmu or wmu in ['CCS', 'CCSF', 'CCSM']
        if is_unit_31 or is_stu:
            ws_non.cell(row=row_non_idx, column=1, value=dt_received)
            ws_non.cell(row=row_non_idx, column=2, value=voc)
            ws_non.cell(row=row_non_idx, column=3, value=lbs)
            ws_non.cell(row=row_non_idx, column=4, value=f"=C{row_non_idx}/2000")
            ws_non.cell(row=row_non_idx, column=5, value=f"=D{row_non_idx}*B{row_non_idx}")
            ws_non.cell(row=row_non_idx, column=6, value=manifest)
            ws_non.cell(row=row_non_idx, column=7, value=profile)
            ws_non.cell(row=row_non_idx, column=8, value=wmu)
            ws_non.cell(row=row_non_idx, column=9, value=ticket)
            row_non_idx += 1

        # Sheet 3: '31 GALLONS '
        if '31' in wmu or str(t.get('win_code', '')).upper() in ['CBPS', 'CNOS']:
            try: sg = float(t.get('specific_gravity') or 1.0)
            except Exception: sg = 1.0
            if sg <= 0: sg = 1.0

            ws31.cell(row=row_31_idx, column=1, value=sg)
            ws31.cell(row=row_31_idx, column=2, value=lbs)
            ws31.cell(row=row_31_idx, column=3, value=f"=IFERROR(B{row_31_idx}/(A{row_31_idx}*8.33), 0)")
            ws31.cell(row=row_31_idx, column=4, value=ticket)
            ws31.cell(row=row_31_idx, column=5, value=wmu)
            row_31_idx += 1

    # Totals for Sheet '35'
    if row_35_idx > 4:
        ws35.cell(row=row_35_idx, column=1, value="TOTAL").font = Font(bold=True)
        ws35.cell(row=row_35_idx, column=3, value=f"=SUM(C4:C{row_35_idx-1})").font = Font(bold=True)
        ws35.cell(row=row_35_idx, column=4, value=f"=SUM(D4:D{row_35_idx-1})").font = Font(bold=True)
        ws35.cell(row=row_35_idx, column=5, value=f"=SUM(E4:E{row_35_idx-1})").font = Font(bold=True)

    # Totals for Sheet 'NON-VOC'
    if row_non_idx > 3:
        ws_non.cell(row=row_non_idx, column=1, value="TOTAL").font = Font(bold=True)
        ws_non.cell(row=row_non_idx, column=3, value=f"=SUM(C3:C{row_non_idx-1})").font = Font(bold=True)
        ws_non.cell(row=row_non_idx, column=4, value=f"=SUM(D3:D{row_non_idx-1})").font = Font(bold=True)
        ws_non.cell(row=row_non_idx, column=5, value=f"=SUM(E3:E{row_non_idx-1})").font = Font(bold=True)

    # Totals for Sheet '31 GALLONS '
    if row_31_idx > 5:
        ws31.cell(row=row_31_idx, column=1, value="TOTAL").font = Font(bold=True)
        ws31.cell(row=row_31_idx, column=2, value=f"=SUM(B5:B{row_31_idx-1})").font = Font(bold=True)
        ws31.cell(row=row_31_idx, column=3, value=f"=SUM(C5:C{row_31_idx-1})").font = Font(bold=True)

    # Section for VOID Tickets on Sheet 'NON-VOC'
    if voided_trucks:
        row_non_idx += 2
        ws_non.cell(row=row_non_idx, column=1, value="VOID").font = Font(bold=True, size=12)
        row_non_idx += 1
        headers_non = ['RECEIVED', 'VOCs ppm', 'Pounds', 'TONs', 'VOCS/Wt.', 'MANIFEST #', 'APPROVAL #', 'WMU', 'Weighmaster Load No.']
        for col_idx, h_text in enumerate(headers_non, start=1):
            ws_non.cell(row=row_non_idx, column=col_idx, value=h_text).font = Font(bold=True)
        row_non_idx += 1
        start_void_row = row_non_idx

        for t in voided_trucks:
            wmu_cell = str(t.get('cell_location', '') or '').strip().upper()
            wmu_grid = str(t.get('grid_location', '') or '').strip().upper()
            if wmu_cell and wmu_grid:
                wmu = f"{wmu_cell}/{wmu_grid}"
            elif wmu_cell:
                wmu = wmu_cell
            elif wmu_grid:
                wmu = wmu_grid
            else:
                wmu = '35-7' if '35' in str(t.get('win_code', '')) else ('31' if '31' in str(t.get('win_code', '')) else '35-7')

            try: voc = float(t.get('measured_voc') if t.get('measured_voc') is not None else (t.get('voc_percentage') or 0.0))
            except (ValueError, TypeError): voc = 0.0

            try:
                gross = float(t.get('gross_weight') or 0)
                tare = float(t.get('exit_weight') or 0)
                nw = float(t.get('net_weight') or 0)
                if nw > 500:
                    lbs = nw
                elif nw > 0:
                    lbs = nw * 2000.0
                elif gross > 0 and tare > 0 and gross > tare:
                    lbs = gross - tare
                else:
                    lbs = 0.0
            except (ValueError, TypeError):
                lbs = 0.0

            manifest = str(t.get('manifest_number', '') or '').strip()
            profile = str(t.get('profile_number', '') or '').strip()
            ticket = t.get('truck_id') or t.get('load_number', '')
            try:
                ticket = int(ticket)
            except Exception:
                pass

            ws_non.cell(row=row_non_idx, column=1, value=dt_received)
            ws_non.cell(row=row_non_idx, column=2, value=voc)
            ws_non.cell(row=row_non_idx, column=3, value=lbs)
            ws_non.cell(row=row_non_idx, column=4, value=f"=C{row_non_idx}/2000")
            ws_non.cell(row=row_non_idx, column=5, value=f"=D{row_non_idx}*B{row_non_idx}")
            ws_non.cell(row=row_non_idx, column=6, value=manifest)
            ws_non.cell(row=row_non_idx, column=7, value=profile)
            ws_non.cell(row=row_non_idx, column=8, value=wmu)
            ws_non.cell(row=row_non_idx, column=9, value=ticket)
            row_non_idx += 1

        ws_non.cell(row=row_non_idx, column=1, value="TOTAL VOID").font = Font(bold=True)
        ws_non.cell(row=row_non_idx, column=3, value=f"=SUM(C{start_void_row}:C{row_non_idx-1})").font = Font(bold=True)
        ws_non.cell(row=row_non_idx, column=4, value=f"=SUM(D{start_void_row}:D{row_non_idx-1})").font = Font(bold=True)
        ws_non.cell(row=row_non_idx, column=5, value=f"=SUM(E{start_void_row}:E{row_non_idx-1})").font = Font(bold=True)

    # Auto-fit column widths generously across all sheets
    from openpyxl.utils import get_column_letter
    for ws in [ws35, ws_non, ws31, ws_s34, ws_tw]:
        for col in ws.columns:
            max_len = 0
            col_letter = get_column_letter(col[0].column)
            for cell in col:
                val = str(cell.value or '')
                if val.startswith('='):
                    max_len = max(max_len, 14)
                else:
                    max_len = max(max_len, len(val))
            ws.column_dimensions[col_letter].width = max(max_len + 5, 18)

    output = BytesIO()
    wb.save(output)
    output.seek(0)
    return output

def generate_daily_styled_excel(selected_date=None):
    import io
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter
    from datetime import datetime

    if not selected_date:
        selected_date = date.today().isoformat().strip()

    with closing(get_db_connection()) as conn:
        # Inbound truck logs for selected date (excluding rejected and voided tickets)
        trucks_raw = conn.execute('''
            SELECT t.*, p.generator, p.win_code, p.waste_description, p.shipping_container_type, p.voc_percentage
            FROM truck_logs t
            LEFT JOIN profiles p ON p.rowid = (
                SELECT p2.rowid FROM profiles p2
                WHERE TRIM(UPPER(p2.profile_number)) = TRIM(UPPER(t.profile_number))
                ORDER BY COALESCE(p2.is_user_modified, 0) DESC, p2.rowid DESC LIMIT 1
            )
            WHERE t.date_received = ? AND UPPER(COALESCE(t.test_status, '')) NOT IN ('REJECTED', 'VOID', 'VOIDED')
            ORDER BY t.id DESC
        ''', (selected_date,)).fetchall()
        
        # Scheduled loads per profile for selected date
        sched_rows = conn.execute('''
            SELECT TRIM(UPPER(profile_number)) as profile, SUM(load_count) as scheduled
            FROM daily_schedule
            WHERE schedule_date = ?
            GROUP BY TRIM(UPPER(profile_number))
        ''', (selected_date,)).fetchall()
        sched_map = {r['profile']: (r['scheduled'] or 0) for r in sched_rows if r['profile']}

        # Actual received loads per profile for selected date
        from domain_metrics import sql_normalized_tons_expr
        tons_expr_t = sql_normalized_tons_expr('t')
        rec_rows = conn.execute(f'''
            SELECT TRIM(UPPER(t.profile_number)) as profile, p.generator, p.win_code,
                   COUNT(t.id) as received_count,
                   SUM(({tons_expr_t}) * 2000.0) as total_lbs,
                   AVG(t.measured_voc) as avg_voc
            FROM truck_logs t
            LEFT JOIN profiles p ON p.rowid = (
                SELECT p2.rowid FROM profiles p2
                WHERE TRIM(UPPER(p2.profile_number)) = TRIM(UPPER(t.profile_number))
                ORDER BY COALESCE(p2.is_user_modified, 0) DESC, p2.rowid DESC LIMIT 1
            )
            WHERE t.date_received = ? AND UPPER(COALESCE(t.test_status, '')) NOT IN ('REJECTED', 'VOID', 'VOIDED')
            GROUP BY TRIM(UPPER(t.profile_number))
        ''', (selected_date,)).fetchall()
        rec_map = {r['profile']: dict(r) for r in rec_rows if r['profile']}

        from tonnage_services import get_authoritative_vpi_disposals_by_date, is_tonnage_report_row
        auth_day_vpi = get_authoritative_vpi_disposals_by_date(conn, selected_date, selected_date).get(selected_date, {})
        vpi_items = auth_day_vpi.get('rows', [])

    trucks = [dict(r) for r in trucks_raw]
    
    # Merge distinct profiles from schedule & receiving
    all_prof_keys = list(set(sched_map.keys()).union(set(rec_map.keys())))
    missing_keys = [k for k in all_prof_keys if k not in rec_map]
    missing_prof_info = {}
    if missing_keys:
        with closing(get_db_connection()) as conn:
            placeholders = ','.join(['?'] * len(missing_keys))
            p_info_rows = conn.execute(f'''
                SELECT profile_number, generator, win_code
                FROM profiles
                WHERE TRIM(UPPER(profile_number)) IN ({placeholders})
            ''', missing_keys).fetchall()
            for pr in p_info_rows:
                missing_prof_info[str(pr['profile_number']).strip().upper()] = dict(pr)

    combined_profiles = []
    for prof_key in all_prof_keys:
        r_info = rec_map.get(prof_key, {})
        m_info = missing_prof_info.get(prof_key, {})
        
        gen_name = r_info.get('generator') or m_info.get('generator') or '---'
        win_code = r_info.get('win_code') or m_info.get('win_code') or '---'
        sched_cnt = sched_map.get(prof_key, 0)
        rec_cnt = r_info.get('received_count', 0)
        variance = rec_cnt - sched_cnt
        total_lbs = float(r_info.get('total_lbs') or 0)
        avg_voc = float(r_info.get('avg_voc') or 0)
        
        combined_profiles.append({
            'profile_number': prof_key,
            'generator': gen_name,
            'win_code': win_code,
            'scheduled': sched_cnt,
            'received': rec_cnt,
            'variance': variance,
            'total_lbs': total_lbs,
            'avg_voc': avg_voc
        })

    def get_variance_sort_key(p):
        sched = p['scheduled']
        rec = p['received']
        var = rec - sched
        if sched > 0 and rec == 0:
            # Priority 1: Zero Arrival (100% Deficit) — largest scheduled volume first
            return (1, -sched, p['profile_number'])
        elif sched > 0 and rec < sched:
            # Priority 2: Partial Deficit — largest deficit first, then lowest fulfillment rate
            fulfillment_rate = rec / sched
            return (2, var, fulfillment_rate, -sched, p['profile_number'])
        elif sched > 0 and rec == sched:
            # Priority 3: Fully Fulfilled (100%) — largest scheduled volume first
            return (3, -sched, p['profile_number'])
        elif sched > 0 and rec > sched:
            # Priority 4: Over Schedule (+N) — largest excess volume first
            return (4, -var, p['profile_number'])
        else:
            # Priority 5: Unscheduled Arrival — largest received volume first
            return (5, -rec, p['profile_number'])

    if vpi_items:
        drum_vpi = [x for x in vpi_items if x['item_category'] == 'DRUM']
        pile_vpi = [x for x in vpi_items if x['item_category'] == 'PUT_PILE']
        if drum_vpi:
            rep_drums = [x for x in drum_vpi if is_tonnage_report_row(x.get('batch_id', ''), x.get('inb_prof', ''))]
            ons_drums = [x for x in drum_vpi if not is_tonnage_report_row(x.get('batch_id', ''), x.get('inb_prof', ''))]

            if rep_drums:
                r_lbs = sum(float(x['weight_lbs'] or 0) for x in rep_drums)
                combined_profiles.append({
                    'profile_number': '~STU DRUMS TO 35',
                    'generator': 'STU Drum Transfer to Landfill 35 (Tonnage Report)',
                    'win_code': 'DRUM',
                    'scheduled': 0,
                    'received': len(rep_drums),
                    'variance': len(rep_drums),
                    'total_lbs': r_lbs,
                    'avg_voc': 0.0
                })

            if ons_drums:
                d_lbs = sum(float(x['weight_lbs'] or 0) for x in ons_drums)
                d_prod = sum(float(x['voc_weight_product'] or 0) for x in ons_drums)
                d_tons = d_lbs / 2000.0
                combined_profiles.append({
                    'profile_number': '~EST. VPI DRUMS',
                    'generator': 'WIN VPI Removed Containers (~Est. Landfill)',
                    'win_code': 'DRUM',
                    'scheduled': 0,
                    'received': len(ons_drums),
                    'variance': len(ons_drums),
                    'total_lbs': d_lbs,
                    'avg_voc': round(d_prod / d_tons, 1) if d_tons > 0 else 0.0
                })
        if pile_vpi:
            p_lbs = sum(float(x['weight_lbs'] or 0) for x in pile_vpi)
            p_prod = sum(float(x['voc_weight_product'] or 0) for x in pile_vpi)
            p_tons = p_lbs / 2000.0
            combined_profiles.append({
                'profile_number': '~EST. PUT PILES',
                'generator': 'STU Cell 34 Put Piles (~Est. Landfill)',
                'win_code': 'PUT PILE',
                'scheduled': 0,
                'received': len(pile_vpi),
                'variance': len(pile_vpi),
                'total_lbs': p_lbs,
                'avg_voc': round(p_prod / p_tons, 1) if p_tons > 0 else 0.0
            })

    combined_profiles.sort(key=get_variance_sort_key)

    wb = openpyxl.Workbook()
    
    # --- STYLING TOKENS ---
    dark_red_fill = PatternFill(start_color="970000", end_color="970000", fill_type="solid")
    slate_fill = PatternFill(start_color="334155", end_color="334155", fill_type="solid")
    card_blue_fill = PatternFill(start_color="EFF6FF", end_color="EFF6FF", fill_type="solid")
    card_green_fill = PatternFill(start_color="ECFDF5", end_color="ECFDF5", fill_type="solid")
    card_amber_fill = PatternFill(start_color="FFFBEB", end_color="FFFBEB", fill_type="solid")
    card_red_fill = PatternFill(start_color="FEF2F2", end_color="FEF2F2", fill_type="solid")

    red_badge_fill = PatternFill(start_color="FEE2E2", end_color="FEE2E2", fill_type="solid")
    red_badge_font = Font(name="Calibri", size=11, bold=True, color="991B1B")

    orange_badge_fill = PatternFill(start_color="FFEDD5", end_color="FFEDD5", fill_type="solid")
    orange_badge_font = Font(name="Calibri", size=11, bold=True, color="9A3412")

    yellow_badge_fill = PatternFill(start_color="FEF3C7", end_color="FEF3C7", fill_type="solid")
    yellow_badge_font = Font(name="Calibri", size=11, bold=True, color="92400E")

    green_badge_fill = PatternFill(start_color="D1FAE5", end_color="D1FAE5", fill_type="solid")
    green_badge_font = Font(name="Calibri", size=11, bold=True, color="065F46")

    blue_badge_fill = PatternFill(start_color="DBEAFE", end_color="DBEAFE", fill_type="solid")
    blue_badge_font = Font(name="Calibri", size=11, bold=True, color="1E40AF")

    title_font = Font(name="Calibri", size=16, bold=True, color="FFFFFF")
    subtitle_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    meta_label_font = Font(name="Calibri", size=10, bold=True, color="475569")
    meta_val_font = Font(name="Calibri", size=10, color="0F172A")

    kpi_lbl_font = Font(name="Calibri", size=9, bold=True, color="475569")
    kpi_val_font = Font(name="Calibri", size=16, bold=True, color="0F172A")

    tbl_hdr_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    regular_font = Font(name="Calibri", size=11)
    bold_font = Font(name="Calibri", size=11, bold=True)

    align_center = Alignment(horizontal="center", vertical="center")
    align_right = Alignment(horizontal="right", vertical="center")
    align_left = Alignment(horizontal="left", vertical="center")

    thin_side = Side(border_style="thin", color="CBD5E1")
    double_bottom_side = Side(border_style="double", color="0F172A")
    thick_top_side = Side(border_style="thin", color="0F172A")

    cell_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)
    summary_border = Border(top=thick_top_side, bottom=double_bottom_side, left=thin_side, right=thin_side)

    # ----------------------------------------------------
    # TAB 1: DETAILED INBOUND LOGS
    # ----------------------------------------------------
    ws1 = wb.active
    ws1.title = "Inbound Truck Logs"
    ws1.views.sheetView[0].showGridLines = True

    ws1.merge_cells("A1:J1")
    ws1["A1"] = "CLEAN HARBORS - BUTTONWILLOW FACILITY"
    ws1["A1"].font = title_font
    ws1["A1"].fill = dark_red_fill
    ws1["A1"].alignment = align_center
    ws1.row_dimensions[1].height = 30

    ws1.merge_cells("A2:J2")
    ws1["A2"] = f"DAILY INBOUND TRUCK LOG REPORT — {selected_date}"
    ws1["A2"].font = subtitle_font
    ws1["A2"].fill = slate_fill
    ws1["A2"].alignment = align_center
    ws1.row_dimensions[2].height = 22

    ws1["A4"] = "Report Scope:"
    ws1["A4"].font = meta_label_font
    ws1["B4"] = f"Inbound Receiving & Chemist Logs for {selected_date}"
    ws1["B4"].font = meta_val_font

    ws1["F4"] = "Generated Date:"
    ws1["F4"].font = meta_label_font
    ws1["G4"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ws1["G4"].font = meta_val_font

    ws1["A5"] = "Data Source:"
    ws1["A5"].font = meta_label_font
    ws1["B5"] = "Truck Log App Master Database"
    ws1["B5"].font = meta_val_font

    def build_kpi_card(ws, col_start, col_end, label, formula_or_val, num_fmt, fill_color):
        ws.merge_cells(f"{col_start}7:{col_end}7")
        ws.merge_cells(f"{col_start}8:{col_end}8")
        ws[f"{col_start}7"] = label
        ws[f"{col_start}7"].font = kpi_lbl_font
        ws[f"{col_start}7"].fill = fill_color
        ws[f"{col_start}7"].alignment = align_center
        ws[f"{col_start}8"] = formula_or_val
        ws[f"{col_start}8"].font = kpi_val_font
        ws[f"{col_start}8"].fill = fill_color
        ws[f"{col_start}8"].alignment = align_center
        ws[f"{col_start}8"].number_format = num_fmt
        for row in range(7, 9):
            for col in range(openpyxl.utils.column_index_from_string(col_start), openpyxl.utils.column_index_from_string(col_end) + 1):
                ws.cell(row=row, column=col).border = cell_border

    end_row1 = 9 + (len(trucks) if trucks else 1)
    total_scheduled_cnt = sum(sched_map.values()) if sched_map else 0

    u35_trucks = [
        t for t in trucks 
        if '35' in str(t.get('cell_location', '') or '').strip().upper() 
        or (not t.get('cell_location') and '35' in str(t.get('win_code', '') or ''))
    ]
    from domain_metrics import compute_ticket_tons_and_lbs
    u35_voc_x_tons = 0.0
    u35_total_tons = 0.0
    for t in u35_trucks:
        try:
            voc_val = float(t.get('measured_voc') if t.get('measured_voc') is not None else (t.get('voc_percentage') or 0.0))
        except (ValueError, TypeError):
            voc_val = 0.0
        tons, _ = compute_ticket_tons_and_lbs(
            t.get('net_weight'), t.get('gross_weight'), t.get('exit_weight'), t.get('test_status')
        )
        
        if tons > 0:
            u35_voc_x_tons += (voc_val * tons)
            u35_total_tons += tons

    u35_weighted_voc = (u35_voc_x_tons / u35_total_tons) if u35_total_tons > 0 else 0.0

    build_kpi_card(ws1, "A", "B", "TOTAL SCHEDULED LOADS", total_scheduled_cnt, "#,##0", card_blue_fill)
    build_kpi_card(ws1, "C", "D", "TOTAL INBOUND LOADS", f"=COUNTA(A10:A{end_row1})" if trucks else 0, "#,##0", card_green_fill)
    build_kpi_card(ws1, "E", "F", "UNIT 35 AVG VOC (PPM)", round(u35_weighted_voc, 2), "#,##0.0", card_amber_fill)
    build_kpi_card(ws1, "G", "H", "UNIT 35 NET TONNAGE", round(u35_total_tons, 2), "#,##0.00", card_red_fill)

    ws1.row_dimensions[7].height = 18
    ws1.row_dimensions[8].height = 26

    headers1 = [
        ("Ticket / Load #", align_center),
        ("Manifest #", align_center),
        ("Profile #", align_center),
        ("Generator Name", align_left),
        ("Net Weight (Lbs)", align_right),
        ("Net Weight (Tons)", align_right),
        ("VOC (PPM)", align_center),
        ("SG", align_center),
        ("Cell Unit", align_center),
        ("Grid", align_center)
    ]

    ws1.row_dimensions[9].height = 26
    for col_idx, (hdr_text, alignment) in enumerate(headers1, start=1):
        cell = ws1.cell(row=9, column=col_idx, value=hdr_text)
        cell.font = tbl_hdr_font
        cell.fill = dark_red_fill
        cell.alignment = alignment
        cell.border = cell_border

    if trucks:
        for idx, t in enumerate(trucks):
            row_num = 10 + idx
            ws1.row_dimensions[row_num].height = 20
            
            from domain_metrics import compute_ticket_tons_and_lbs, neutralize_excel_formula as _safe_xl
            _, lbs = compute_ticket_tons_and_lbs(
                t.get('net_weight'), t.get('gross_weight'), t.get('exit_weight'), t.get('test_status')
            )
            voc = t.get('measured_voc')
            voc_val = float(voc) if voc is not None else None
            
            c_tick = ws1.cell(row=row_num, column=1, value=_safe_xl(t.get('truck_id') or t.get('load_number') or 'N/A'))
            c_tick.alignment = align_center
            c_tick.font = bold_font
            c_tick.border = cell_border

            c_man = ws1.cell(row=row_num, column=2, value=_safe_xl(t.get('manifest_number') or '---'))
            c_man.alignment = align_center
            c_man.font = bold_font
            c_man.border = cell_border

            c_prof = ws1.cell(row=row_num, column=3, value=_safe_xl(t.get('profile_number') or '---'))
            c_prof.alignment = align_center
            c_prof.font = bold_font
            c_prof.border = cell_border

            c_gen = ws1.cell(row=row_num, column=4, value=_safe_xl(t.get('generator') or '---'))
            c_gen.alignment = align_left
            c_gen.font = regular_font
            c_gen.border = cell_border

            c_lbs = ws1.cell(row=row_num, column=5, value=lbs)
            c_lbs.alignment = align_right
            c_lbs.font = regular_font
            c_lbs.number_format = '#,##0'
            c_lbs.border = cell_border

            c_tons = ws1.cell(row=row_num, column=6, value=f"=E{row_num}/2000")
            c_tons.alignment = align_right
            c_tons.font = bold_font
            c_tons.number_format = '#,##0.00'
            c_tons.border = cell_border

            c_voc = ws1.cell(row=row_num, column=7, value=voc_val if voc_val is not None else 0)
            c_voc.alignment = align_center
            c_voc.number_format = '#,##0'
            c_voc.border = cell_border
            if voc_val is not None and voc_val >= 50.0:
                c_voc.fill = red_badge_fill
                c_voc.font = red_badge_font
            else:
                c_voc.font = regular_font

            c_sg = ws1.cell(row=row_num, column=8, value=t.get('specific_gravity') or '-')
            c_sg.alignment = align_center
            c_sg.font = regular_font
            c_sg.border = cell_border

            c_cell = ws1.cell(row=row_num, column=9, value=t.get('cell_location') or '-')
            c_cell.alignment = align_center
            c_cell.font = regular_font
            c_cell.border = cell_border

            c_grid = ws1.cell(row=row_num, column=10, value=t.get('grid_location') or '-')
            c_grid.alignment = align_center
            c_grid.font = regular_font
            c_grid.border = cell_border

        tot_row1 = end_row1 + 1
        ws1.row_dimensions[tot_row1].height = 24
        c_tot_lbl1 = ws1.cell(row=tot_row1, column=4, value="TOTAL DAILY INBOUNDS")
        c_tot_lbl1.font = bold_font
        c_tot_lbl1.alignment = align_right
        c_tot_lbl1.border = summary_border

        c_tot_lbs = ws1.cell(row=tot_row1, column=5, value=f"=SUM(E10:E{end_row1})")
        c_tot_lbs.font = bold_font
        c_tot_lbs.alignment = align_right
        c_tot_lbs.number_format = '#,##0'
        c_tot_lbs.border = summary_border

        c_tot_tons = ws1.cell(row=tot_row1, column=6, value=f"=SUM(F10:F{end_row1})")
        c_tot_tons.font = bold_font
        c_tot_tons.alignment = align_right
        c_tot_tons.number_format = '#,##0.00'
        c_tot_tons.border = summary_border

        for col in [1, 2, 3, 7, 8, 9, 10]:
            ws1.cell(row=tot_row1, column=col).border = summary_border

    # ----------------------------------------------------
    # TAB 2: PROFILE BREAKDOWN & SCHEDULE VARIANCE
    # ----------------------------------------------------
    ws2 = wb.create_sheet(title="Profile Breakdown & Variance")
    ws2.views.sheetView[0].showGridLines = True

    ws2.merge_cells("A1:K1")
    ws2["A1"] = "CLEAN HARBORS - BUTTONWILLOW FACILITY"
    ws2["A1"].font = title_font
    ws2["A1"].fill = dark_red_fill
    ws2["A1"].alignment = align_center
    ws2.row_dimensions[1].height = 30

    ws2.merge_cells("A2:K2")
    ws2["A2"] = f"PROFILE SUMMARY & SCHEDULED VARIANCE TRACKER — {selected_date}"
    ws2["A2"].font = subtitle_font
    ws2["A2"].fill = slate_fill
    ws2["A2"].alignment = align_center
    ws2.row_dimensions[2].height = 22

    headers2 = [
        ("Rank", align_center),
        ("Profile #", align_center),
        ("Generator Name", align_left),
        ("WIN Code", align_center),
        ("Scheduled Loads", align_right),
        ("Received Loads", align_right),
        ("Variance (+/-)", align_right),
        ("Fulfillment Rate", align_right),
        ("Total Net Tonnage", align_right),
        ("Average VOC PPM", align_center),
        ("Variance Status", align_center)
    ]

    ws2.row_dimensions[4].height = 26
    for col_idx, (hdr_text, alignment) in enumerate(headers2, start=1):
        cell = ws2.cell(row=4, column=col_idx, value=hdr_text)
        cell.font = tbl_hdr_font
        cell.fill = dark_red_fill
        cell.alignment = alignment
        cell.border = cell_border

    if combined_profiles:
        for idx, p in enumerate(combined_profiles):
            row_num = 5 + idx
            ws2.row_dimensions[row_num].height = 20
            
            sched_cnt = p['scheduled']
            rec_cnt = p['received']
            lbs = p['total_lbs']
            tons = lbs / 2000.0
            avg_voc = p['avg_voc']
            
            formula_variance = f"=F{row_num}-E{row_num}"
            formula_fulfillment = f"=IF(E{row_num}>0, F{row_num}/E{row_num}, 0)"

            if sched_cnt > 0 and rec_cnt == 0:
                status_str = "Zero Arrival (100% Deficit)"
                badge_fill = red_badge_fill
                badge_font = red_badge_font
            elif sched_cnt > 0 and rec_cnt < sched_cnt:
                pct = round((rec_cnt / sched_cnt) * 100, 1)
                status_str = f"Partial Deficit ({pct}%)"
                badge_fill = orange_badge_fill
                badge_font = orange_badge_font
            elif sched_cnt > 0 and rec_cnt == sched_cnt:
                status_str = "Fully Fulfilled (100%)"
                badge_fill = green_badge_fill
                badge_font = green_badge_font
            elif rec_cnt > sched_cnt and sched_cnt > 0:
                diff = rec_cnt - sched_cnt
                status_str = f"Over Schedule (+{diff})"
                badge_fill = blue_badge_fill
                badge_font = blue_badge_font
            else:
                status_str = "Unscheduled Arrival"
                badge_fill = yellow_badge_fill
                badge_font = yellow_badge_font

            ws2.cell(row=row_num, column=1, value=idx+1).alignment = align_center
            ws2.cell(row=row_num, column=1).font = bold_font
            ws2.cell(row=row_num, column=1).border = cell_border

            ws2.cell(row=row_num, column=2, value=p['profile_number'] or '---').alignment = align_center
            ws2.cell(row=row_num, column=2).font = bold_font
            ws2.cell(row=row_num, column=2).border = cell_border

            ws2.cell(row=row_num, column=3, value=p['generator'] or '---').alignment = align_left
            ws2.cell(row=row_num, column=3).font = regular_font
            ws2.cell(row=row_num, column=3).border = cell_border

            ws2.cell(row=row_num, column=4, value=p['win_code'] or '---').alignment = align_center
            ws2.cell(row=row_num, column=4).font = regular_font
            ws2.cell(row=row_num, column=4).border = cell_border

            c_sched = ws2.cell(row=row_num, column=5, value=sched_cnt)
            c_sched.alignment = align_right
            c_sched.font = regular_font
            c_sched.number_format = '#,##0'
            c_sched.border = cell_border

            c_rec = ws2.cell(row=row_num, column=6, value=rec_cnt)
            c_rec.alignment = align_right
            c_rec.font = regular_font
            c_rec.number_format = '#,##0'
            c_rec.border = cell_border

            c_var = ws2.cell(row=row_num, column=7, value=formula_variance)
            c_var.alignment = align_right
            c_var.font = bold_font
            c_var.number_format = '+#,##0;-#,##0;0'
            c_var.border = cell_border

            c_ful = ws2.cell(row=row_num, column=8, value=formula_fulfillment)
            c_ful.alignment = align_right
            c_ful.font = regular_font
            c_ful.number_format = '0.0%'
            c_ful.border = cell_border

            c_ton = ws2.cell(row=row_num, column=9, value=tons)
            c_ton.alignment = align_right
            c_ton.font = bold_font
            c_ton.number_format = '#,##0.00'
            c_ton.border = cell_border

            c_avoc = ws2.cell(row=row_num, column=10, value=avg_voc)
            c_avoc.alignment = align_center
            c_avoc.font = regular_font
            c_avoc.number_format = '#,##0.0'
            c_avoc.border = cell_border

            c_stat = ws2.cell(row=row_num, column=11, value=status_str)
            c_stat.alignment = align_center
            c_stat.font = badge_font
            c_stat.fill = badge_fill
            c_stat.border = cell_border

        tot_row2 = 4 + len(combined_profiles) + 1
        ws2.row_dimensions[tot_row2].height = 24
        c_tot_lbl2 = ws2.cell(row=tot_row2, column=4, value="TOTAL PROFILE SUMMARY")
        c_tot_lbl2.font = bold_font
        c_tot_lbl2.alignment = align_right
        c_tot_lbl2.border = summary_border

        c_tot_sched2 = ws2.cell(row=tot_row2, column=5, value=f"=SUM(E5:E{tot_row2-1})")
        c_tot_sched2.font = bold_font
        c_tot_sched2.alignment = align_right
        c_tot_sched2.number_format = '#,##0'
        c_tot_sched2.border = summary_border

        c_tot_rec2 = ws2.cell(row=tot_row2, column=6, value=f"=SUM(F5:F{tot_row2-1})")
        c_tot_rec2.font = bold_font
        c_tot_rec2.alignment = align_right
        c_tot_rec2.number_format = '#,##0'
        c_tot_rec2.border = summary_border

        c_tot_var2 = ws2.cell(row=tot_row2, column=7, value=f"=SUM(G5:G{tot_row2-1})")
        c_tot_var2.font = bold_font
        c_tot_var2.alignment = align_right
        c_tot_var2.number_format = '+#,##0;-#,##0;0'
        c_tot_var2.border = summary_border

        c_tot_ful2 = ws2.cell(row=tot_row2, column=8, value=f"=IF(E{tot_row2}>0, F{tot_row2}/E{tot_row2}, 0)")
        c_tot_ful2.font = bold_font
        c_tot_ful2.alignment = align_right
        c_tot_ful2.number_format = '0.0%'
        c_tot_ful2.border = summary_border

        c_tot_ton2 = ws2.cell(row=tot_row2, column=9, value=f"=SUM(I5:I{tot_row2-1})")
        c_tot_ton2.font = bold_font
        c_tot_ton2.alignment = align_right
        c_tot_ton2.number_format = '#,##0.00'
        c_tot_ton2.border = summary_border

        for col in [1, 2, 3, 10, 11]:
            ws2.cell(row=tot_row2, column=col).border = summary_border

    all_sheets = [ws1, ws2]

    # ----------------------------------------------------
    # TAB 3: ESTIMATED VPI DRUM & PUT PILE DISPOSALS
    # ----------------------------------------------------
    if vpi_items:
        ws3 = wb.create_sheet(title="Est. VPI Disposals")
        ws3.views.sheetView[0].showGridLines = True

        ws3.merge_cells("A1:J1")
        ws3["A1"] = "CLEAN HARBORS - BUTTONWILLOW FACILITY"
        ws3["A1"].font = title_font
        ws3["A1"].fill = dark_red_fill
        ws3["A1"].alignment = align_center
        ws3.row_dimensions[1].height = 30

        ws3.merge_cells("A2:J2")
        ws3["A2"] = f"ESTIMATED VPI DRUM & PUT PILE LANDFILL DISPOSALS — {selected_date}"
        ws3["A2"].font = subtitle_font
        ws3["A2"].fill = slate_fill
        ws3["A2"].alignment = align_center
        ws3.row_dimensions[2].height = 22

        headers3 = [
            ("Track No", align_center),
            ("Item Type", align_center),
            ("Profile #", align_center),
            ("Manifest #", align_center),
            ("Process Type", align_left),
            ("Weight (lbs)", align_right),
            ("Weight (~Est. Tons)", align_right),
            ("VOC (ppm)", align_center),
            ("Last Location", align_center),
            ("Source WIN File", align_left)
        ]
        ws3.row_dimensions[4].height = 26
        for col_idx, (hdr_text, alignment) in enumerate(headers3, start=1):
            cell = ws3.cell(row=4, column=col_idx, value=hdr_text)
            cell.font = tbl_hdr_font
            cell.fill = dark_red_fill
            cell.alignment = alignment
            cell.border = cell_border

        for idx, vi in enumerate(vpi_items):
            r_num = 5 + idx
            ws3.row_dimensions[r_num].height = 20
            c1 = ws3.cell(row=r_num, column=1, value=vi.get('track_no') or '---')
            c1.font = bold_font; c1.alignment = align_center; c1.border = cell_border
            c2 = ws3.cell(row=r_num, column=2, value=vi.get('item_category') or 'DRUM')
            c2.font = bold_font; c2.alignment = align_center; c2.border = cell_border
            c3 = ws3.cell(row=r_num, column=3, value=vi.get('inb_prof') or '---')
            c3.font = bold_font; c3.alignment = align_center; c3.border = cell_border
            c4 = ws3.cell(row=r_num, column=4, value=vi.get('manifest') or '---')
            c4.font = regular_font; c4.alignment = align_center; c4.border = cell_border
            c5 = ws3.cell(row=r_num, column=5, value=vi.get('process_type') or '---')
            c5.font = regular_font; c5.alignment = align_left; c5.border = cell_border
            c6 = ws3.cell(row=r_num, column=6, value=vi.get('weight_lbs') or 0)
            c6.font = regular_font; c6.alignment = align_right; c6.number_format = '#,##0'; c6.border = cell_border
            c7 = ws3.cell(row=r_num, column=7, value=vi.get('weight_tons') or 0.0)
            c7.font = bold_font; c7.alignment = align_right; c7.number_format = '#,##0.00'; c7.border = cell_border
            c8 = ws3.cell(row=r_num, column=8, value=vi.get('voc_ppm') or 0)
            c8.font = regular_font; c8.alignment = align_center; c8.number_format = '#,##0'; c8.border = cell_border
            c9 = ws3.cell(row=r_num, column=9, value=vi.get('last_location') or '---')
            c9.font = regular_font; c9.alignment = align_center; c9.border = cell_border
            c10 = ws3.cell(row=r_num, column=10, value=vi.get('vpi_filename') or '---')
            c10.font = regular_font; c10.alignment = align_left; c10.border = cell_border

        tot_row3 = 4 + len(vpi_items) + 1
        ws3.row_dimensions[tot_row3].height = 24
        c_lbl = ws3.cell(row=tot_row3, column=5, value="TOTAL ESTIMATED VPI DISPOSALS")
        c_lbl.font = bold_font; c_lbl.alignment = align_right; c_lbl.border = summary_border
        c_tot_lbs3 = ws3.cell(row=tot_row3, column=6, value=f"=SUM(F5:F{tot_row3-1})")
        c_tot_lbs3.font = bold_font; c_tot_lbs3.alignment = align_right; c_tot_lbs3.number_format = '#,##0'; c_tot_lbs3.border = summary_border
        c_tot_tons3 = ws3.cell(row=tot_row3, column=7, value=f"=SUM(G5:G{tot_row3-1})")
        c_tot_tons3.font = bold_font; c_tot_tons3.alignment = align_right; c_tot_tons3.number_format = '#,##0.00'; c_tot_tons3.border = summary_border
        for col in [1, 2, 3, 4, 8, 9, 10]:
            ws3.cell(row=tot_row3, column=col).border = summary_border

        all_sheets.append(ws3)

    # Auto-fit column widths for all sheets
    for sheet in all_sheets:
        for col in sheet.columns:
            max_len = 0
            col_letter = get_column_letter(col[0].column)
            for cell in col:
                val = str(cell.value or '')
                if cell.coordinate in sheet.merged_cells:
                    continue
                if len(val) > max_len:
                    max_len = len(val)
            sheet.column_dimensions[col_letter].width = max(max_len + 4, 12)

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)

    filename = f"Daily_Operations_Report_{selected_date}.xlsx"
    return output, filename

def generate_compliance_excel(report_type='variance', start_str=None, end_str=None, include_weekends=False, exclude_holidays=False, force_refresh=False, get_voc_file_counts_fn=None):
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter

    # Parameters passed directly to function
    
    if not start_str or not end_str:
        raise ValueError('Missing start_date or end_date')
        
    try:
        start_dt = datetime.strptime(start_str, '%Y-%m-%d').date()
        end_dt = datetime.strptime(end_str, '%Y-%m-%d').date()
    except ValueError:
        raise ValueError('Invalid date format (expected YYYY-MM-DD)')
        
    date_list = []
    curr = start_dt
    while curr <= end_dt:
        date_list.append(curr.isoformat())
        curr += timedelta(days=1)
        
    from domain_metrics import get_facility_holidays
    FACILITY_HOLIDAYS = set()
    for _yr in range(start_dt.year, end_dt.year + 1):
        FACILITY_HOLIDAYS.update(get_facility_holidays(_yr))

    with closing(get_db_connection()) as conn:
        # 1. Scheduled
        sched_rows = conn.execute('''
            SELECT schedule_date, SUM(load_count) as scheduled
            FROM daily_schedule
            WHERE schedule_date BETWEEN ? AND ?
            GROUP BY schedule_date
        ''', (start_str, end_str)).fetchall()
        sched_map = {r['schedule_date']: r['scheduled'] for r in sched_rows}
        
        # 2. Actual
        actual_rows = conn.execute('''
            SELECT date_received, COUNT(id) as actual
            FROM truck_logs
            WHERE date_received BETWEEN ? AND ? AND UPPER(COALESCE(test_status, '')) NOT IN ('REJECTED', 'VOID', 'VOIDED')
            GROUP BY date_received
        ''', (start_str, end_str)).fetchall()
        actual_map = {r['date_received']: r['actual'] for r in actual_rows}
        
        voc_file_counts = get_voc_file_counts_fn(force_refresh=force_refresh) if get_voc_file_counts_fn else {}
        for iso_date in date_list:
            voc_cnt = voc_file_counts.get(iso_date, 0)
            db_cnt = actual_map.get(iso_date, 0)
            if voc_cnt > db_cnt:
                actual_map[iso_date] = voc_cnt

        rows_data = []
        for d in date_list:
            s = sched_map.get(d, 0)
            a = actual_map.get(d, 0)
            v = a - s
            dt = datetime.strptime(d, '%Y-%m-%d').date()
            day_name = dt.strftime('%A')
            is_holl = d in FACILITY_HOLIDAYS
            
            if not include_weekends and s == 0 and a == 0 and dt.weekday() >= 5:
                continue
            if exclude_holidays and is_holl:
                continue
            
            status = f"Surpass (+{v})" if v > 0 else (f"Deficit ({v})" if v < 0 else "On Target (0)")
            note = ""
            if is_holl:
                note = "Holiday"
            elif dt.weekday() >= 5:
                note = "Weekend"
            
            rows_data.append({
                'date': d,
                'day_name': day_name,
                'scheduled': s,
                'actual': a,
                'variance': v,
                'status': status,
                'note': note
            })

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Variance Tracker"
        ws.views.sheetView[0].showGridLines = True

        # Custom Styling Palette
        navy_fill = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
        slate_fill = PatternFill(start_color="334155", end_color="334155", fill_type="solid")
        card_blue_fill = PatternFill(start_color="EFF6FF", end_color="EFF6FF", fill_type="solid")
        card_green_fill = PatternFill(start_color="ECFDF5", end_color="ECFDF5", fill_type="solid")
        card_amber_fill = PatternFill(start_color="FFFBEB", end_color="FFFBEB", fill_type="solid")
        card_purple_fill = PatternFill(start_color="F5F3FF", end_color="F5F3FF", fill_type="solid")

        green_badge_fill = PatternFill(start_color="DCFCE7", end_color="DCFCE7", fill_type="solid")
        green_badge_font = Font(name="Calibri", size=11, bold=True, color="166534")

        red_badge_fill = PatternFill(start_color="FEE2E2", end_color="FEE2E2", fill_type="solid")
        red_badge_font = Font(name="Calibri", size=11, bold=True, color="991B1B")

        gray_badge_fill = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")
        gray_badge_font = Font(name="Calibri", size=11, bold=True, color="475569")

        title_font = Font(name="Calibri", size=15, bold=True, color="FFFFFF")
        subtitle_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
        meta_label_font = Font(name="Calibri", size=10, bold=True, color="475569")
        meta_val_font = Font(name="Calibri", size=10, color="0F172A")

        kpi_lbl_font = Font(name="Calibri", size=9, bold=True, color="475569")
        kpi_val_font = Font(name="Calibri", size=16, bold=True, color="0F172A")

        tbl_hdr_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
        regular_font = Font(name="Calibri", size=11)
        bold_font = Font(name="Calibri", size=11, bold=True)

        align_center = Alignment(horizontal="center", vertical="center")
        align_right = Alignment(horizontal="right", vertical="center")
        align_left = Alignment(horizontal="left", vertical="center")

        thin_side = Side(border_style="thin", color="CBD5E1")
        double_bottom_side = Side(border_style="double", color="0F172A")
        thick_top_side = Side(border_style="thin", color="0F172A")

        cell_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)
        summary_border = Border(top=thick_top_side, bottom=double_bottom_side)

        # 1. Header Banner
        ws.merge_cells("A1:G1")
        ws["A1"] = "CLEAN HARBORS - BUTTONWILLOW FACILITY"
        ws["A1"].font = title_font
        ws["A1"].fill = navy_fill
        ws["A1"].alignment = align_center
        ws.row_dimensions[1].height = 28

        ws.merge_cells("A2:G2")
        ws["A2"] = "COMPLIANCE REPORT - VARIANCE TRACKER (SCHEDULED VS. ACTUAL TRUCK LOADS)"
        ws["A2"].font = subtitle_font
        ws["A2"].fill = slate_fill
        ws["A2"].alignment = align_center
        ws.row_dimensions[2].height = 22

        # 2. Metadata Block
        ws["A4"] = "Date Range:"
        ws["A4"].font = meta_label_font
        ws["B4"] = f"{start_str} to {end_str}"
        ws["B4"].font = meta_val_font

        ws["D4"] = "Generated:"
        ws["D4"].font = meta_label_font
        ws["E4"] = datetime.now().strftime("%Y-%m-%d %H:%M")
        ws["E4"].font = meta_val_font

        ws["A5"] = "Filters:"
        ws["A5"].font = meta_label_font
        ws["B5"] = f"Include 0/0 Weekends: {'Yes' if include_weekends else 'No'} | Exclude Holidays: {'Yes' if exclude_holidays else 'No'}"
        ws["B5"].font = meta_val_font

        # 3. KPI Summary Block (Rows 7-8)
        kpis = [
            ("B", "C", "TOTAL SCHEDULED", "=SUM(C12:C{end_row})", card_blue_fill),
            ("D", "D", "TOTAL ACTUAL WEIGHED", "=SUM(D12:D{end_row})", card_green_fill),
            ("E", "E", "NET VARIANCE", "=SUM(E12:E{end_row})", card_amber_fill),
            ("F", "G", "AVG DAILY VARIANCE", "=AVERAGE(E12:E{end_row})", card_purple_fill),
        ]
        
        start_row = 12
        end_row = 11 + len(rows_data)

        # Draw KPI cards
        ws["B7"] = "TOTAL SCHEDULED"
        ws["B7"].font = kpi_lbl_font
        ws["B7"].fill = card_blue_fill
        ws["B7"].alignment = align_center
        ws["B8"] = f"=SUM(C{start_row}:C{end_row})" if rows_data else 0
        ws["B8"].font = kpi_val_font
        ws["B8"].fill = card_blue_fill
        ws["B8"].alignment = align_center
        ws["B8"].number_format = "#,##0"

        ws["C7"] = "TOTAL ACTUAL WEIGHED"
        ws["C7"].font = kpi_lbl_font
        ws["C7"].fill = card_green_fill
        ws["C7"].alignment = align_center
        ws["C8"] = f"=SUM(D{start_row}:D{end_row})" if rows_data else 0
        ws["C8"].font = kpi_val_font
        ws["C8"].fill = card_green_fill
        ws["C8"].alignment = align_center
        ws["C8"].number_format = "#,##0"

        ws["D7"] = "NET VARIANCE"
        ws["D7"].font = kpi_lbl_font
        ws["D7"].fill = card_amber_fill
        ws["D7"].alignment = align_center
        ws["D8"] = f"=SUM(E{start_row}:E{end_row})" if rows_data else 0
        ws["D8"].font = kpi_val_font
        ws["D8"].fill = card_amber_fill
        ws["D8"].alignment = align_center
        ws["D8"].number_format = "+#,##0;-#,##0;0"

        ws["E7"] = "AVG DAILY VARIANCE"
        ws["E7"].font = kpi_lbl_font
        ws["E7"].fill = card_purple_fill
        ws["E7"].alignment = align_center
        ws["E8"] = f"=AVERAGE(E{start_row}:E{end_row})" if rows_data else 0
        ws["E8"].font = kpi_val_font
        ws["E8"].fill = card_purple_fill
        ws["E8"].alignment = align_center
        ws["E8"].number_format = "+0.0;-0.0;0.0"

        ws.row_dimensions[7].height = 18
        ws.row_dimensions[8].height = 26

        # 4. Data Table Headers (Row 11)
        headers = ["Date", "Day of Week", "Scheduled Loads", "Actual Loads", "Variance", "Performance Status", "Notes"]
        ws.row_dimensions[11].height = 26
        for col_idx, text in enumerate(headers, 1):
            cell = ws.cell(row=11, column=col_idx, value=text)
            cell.font = tbl_hdr_font
            cell.fill = slate_fill
            cell.alignment = align_center if col_idx not in (3, 4, 5) else align_right
            cell.border = cell_border

        # 5. Populate Data Rows
        zebra_fill = PatternFill(start_color="F8FAFC", end_color="F8FAFC", fill_type="solid")
        for i, r in enumerate(rows_data, 12):
            ws.row_dimensions[i].height = 20
            row_fill = zebra_fill if i % 2 == 1 else PatternFill(fill_type=None)

            c1 = ws.cell(row=i, column=1, value=r['date'])
            c1.alignment = align_center
            
            c2 = ws.cell(row=i, column=2, value=r['day_name'])
            c2.alignment = align_center

            c3 = ws.cell(row=i, column=3, value=r['scheduled'])
            c3.alignment = align_right
            c3.number_format = "#,##0"

            c4 = ws.cell(row=i, column=4, value=r['actual'])
            c4.alignment = align_right
            c4.number_format = "#,##0"

            c5 = ws.cell(row=i, column=5, value=r['variance'])
            c5.alignment = align_right
            c5.number_format = "+#,##0;-#,##0;0"

            c6 = ws.cell(row=i, column=6, value=r['status'])
            c6.alignment = align_center
            if r['variance'] > 0:
                c6.fill = green_badge_fill
                c6.font = green_badge_font
            elif r['variance'] < 0:
                c6.fill = red_badge_fill
                c6.font = red_badge_font
            else:
                c6.fill = gray_badge_fill
                c6.font = gray_badge_font

            c7 = ws.cell(row=i, column=7, value=r['note'])
            c7.alignment = align_center

            for c in (c1, c2, c3, c4, c5, c7):
                c.font = regular_font
                if c != c6 and row_fill.fill_type:
                    c.fill = row_fill
                c.border = cell_border
            c6.border = cell_border

        # 6. Total / Summary Row
        tot_row = end_row + 1
        ws.row_dimensions[tot_row].height = 24

        ws.cell(row=tot_row, column=1, value="TOTAL / AVERAGE").font = bold_font
        ws.cell(row=tot_row, column=1).alignment = align_left

        c_ts = ws.cell(row=tot_row, column=3, value=f"=SUM(C{start_row}:C{end_row})" if rows_data else 0)
        c_ts.font = bold_font
        c_ts.alignment = align_right
        c_ts.number_format = "#,##0"

        c_ta = ws.cell(row=tot_row, column=4, value=f"=SUM(D{start_row}:D{end_row})" if rows_data else 0)
        c_ta.font = bold_font
        c_ta.alignment = align_right
        c_ta.number_format = "#,##0"

        c_tv = ws.cell(row=tot_row, column=5, value=f"=SUM(E{start_row}:E{end_row})" if rows_data else 0)
        c_tv.font = bold_font
        c_tv.alignment = align_right
        c_tv.number_format = "+#,##0;-#,##0;0"

        c_avg = ws.cell(row=tot_row, column=6, value=f'=CONCATENATE("Avg: ", TEXT(AVERAGE(E{start_row}:E{end_row}), "+0.0;-0.0;0.0"))' if rows_data else "Avg: 0.0")
        c_avg.font = bold_font
        c_avg.alignment = align_center

        for col_idx in range(1, 8):
            cell = ws.cell(row=tot_row, column=col_idx)
            cell.border = summary_border

        # Auto-fit Column Widths
        for col in ws.columns:
            max_len = 0
            col_letter = get_column_letter(col[0].column)
            for cell in col:
                val = str(cell.value or '')
                if cell.number_format and val.startswith('='):
                    val = "FormulaValue"
                if len(val) > max_len and cell.row > 2: # Ignore long title banner
                    max_len = len(val)
            ws.column_dimensions[col_letter].width = max(max_len + 4, 15)
        ws.column_dimensions["F"].width = 24 # Status column width

        # Return file stream
        output = BytesIO()
        wb.save(output)
        output.seek(0)
        
        filename = f"Variance_Tracker_{start_str}_to_{end_str}.xlsx"
        return output, filename

def generate_profile_variance_excel(start_date=None, end_date=None, limit=20):
    import pandas as pd
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter
    from datetime import datetime

    if not start_date: start_date = f"{datetime.now().year}-01-01"
    if not end_date: end_date = datetime.now().strftime('%Y-%m-%d')

    with closing(get_db_connection()) as conn:
        sched_sql = """
            SELECT 
                TRIM(UPPER(s.profile_number)) as profile,
                MAX(s.generator) as generator,
                MAX(s.routing_code) as win_code,
                SUM(COALESCE(s.load_count, 1)) as scheduled_loads,
                COUNT(DISTINCT s.schedule_date) as scheduled_days
            FROM daily_schedule s
            WHERE s.profile_number IS NOT NULL AND TRIM(s.profile_number) != ''
              AND TRIM(UPPER(s.profile_number)) NOT IN ('PENDING', 'TBD', 'CHDRUMLOAD', 'EMDRUMLOAD', 'GEDRUMLOAD', 'BLCBPNONEB')
              AND TRIM(UPPER(s.profile_number)) NOT LIKE '%DRUM%'
              AND s.schedule_date >= ? AND s.schedule_date <= ?
            GROUP BY TRIM(UPPER(s.profile_number))
        """
        sched_df = pd.read_sql(sched_sql, conn, params=(start_date, end_date))

        # Build normalized profile map for typo resolution
        known_profiles = set(sched_df['profile'].unique())
        prof_sql_all = "SELECT TRIM(UPPER(profile_number)) FROM profiles WHERE profile_number IS NOT NULL"
        for p_row in conn.execute(prof_sql_all):
            if p_row[0]: known_profiles.add(p_row[0])

        norm_to_official = {}
        for p in known_profiles:
            n = re.sub(r'[^A-Z0-9]', '', str(p).strip().upper())
            if n and n not in norm_to_official:
                norm_to_official[n] = p

        # Load VOC profile counts (supports both {profile_counts: {...}} and per-file {filename: {mtime, counts: {...}}})
        cache_path = os.path.join(os.path.dirname(__file__), 'voc_profile_cache.json')
        raw_voc_counts = {}
        if os.path.exists(cache_path):
            try:
                with open(cache_path, 'r', encoding='utf-8') as f:
                    cache_obj = json.load(f) or {}
                if isinstance(cache_obj.get('profile_counts'), dict):
                    raw_voc_counts = cache_obj['profile_counts']
                elif isinstance(cache_obj, dict):
                    from routes_reports import parse_voc_filename_date
                    for _fname, _entry in cache_obj.items():
                        if not isinstance(_entry, dict) or not isinstance(_entry.get('counts'), dict):
                            continue
                        file_iso = parse_voc_filename_date(_fname)
                        if not file_iso:
                            continue
                        if start_date and file_iso < start_date:
                            continue
                        if end_date and file_iso > end_date:
                            continue
                        for _prof, _cnt in _entry['counts'].items():
                            try:
                                raw_voc_counts[_prof] = raw_voc_counts.get(_prof, 0) + int(_cnt or 0)
                            except (ValueError, TypeError):
                                pass
            except Exception:
                pass

        resolved_voc = {}
        for raw, count in raw_voc_counts.items():
            raw_u = str(raw).strip().upper()
            target = raw_u
            if raw_u in known_profiles:
                target = raw_u
            else:
                n = re.sub(r'[^A-Z0-9]', '', raw_u)
                if n in norm_to_official:
                    target = norm_to_official[n]
                elif raw_u.startswith("CH") and raw_u[2:] in known_profiles:
                    target = raw_u[2:]
                elif ("CH" + raw_u) in known_profiles:
                    target = "CH" + raw_u
            resolved_voc[target] = resolved_voc.get(target, 0) + count

        voc_df = pd.DataFrame(list(resolved_voc.items()), columns=['profile', 'voc_received'])

        rcv_sql = """
            SELECT 
                TRIM(UPPER(t.profile_number)) as profile,
                COUNT(*) as db_received
            FROM truck_logs t
            WHERE t.profile_number IS NOT NULL AND TRIM(t.profile_number) != ''
              AND UPPER(COALESCE(t.test_status, '')) NOT IN ('REJECTED', 'VOID', 'VOIDED')
              AND TRIM(UPPER(t.profile_number)) NOT LIKE '%DRUM%'
              AND t.date_received >= ? AND t.date_received <= ?
            GROUP BY TRIM(UPPER(t.profile_number))
        """
        rcv_df = pd.read_sql(rcv_sql, conn, params=(start_date, end_date))

        df = pd.merge(sched_df, voc_df, on='profile', how='left')
        df['voc_received'] = df['voc_received'].fillna(0).astype(int)

        df = pd.merge(df, rcv_df, on='profile', how='left')
        df['db_received'] = df['db_received'].fillna(0).astype(int)

        df['received_loads'] = df[['voc_received', 'db_received']].max(axis=1)
        df['missed_loads'] = df['scheduled_loads'] - df['received_loads']
        df['show_up_rate'] = (df['received_loads'] / df['scheduled_loads'] * 100).round(1)

        prof_sql = """
            SELECT TRIM(UPPER(profile_number)) as profile, generator as p_generator,
                   waste_description as waste_name, win_code as p_win
            FROM profiles
            ORDER BY COALESCE(is_user_modified, 0) DESC, rowid DESC
        """
        prof_df = pd.read_sql(prof_sql, conn).drop_duplicates(subset=['profile'], keep='first')
        df = pd.merge(df, prof_df, on='profile', how='left')

        df['generator'] = df['generator'].fillna(df['p_generator']).fillna('UNKNOWN GENERATOR')
        df['waste_name'] = df['waste_name'].fillna('N/A')
        df['win_code'] = df['win_code'].fillna(df['p_win']).fillna('N/A')

        top20 = df[df['missed_loads'] > 0].sort_values(by=['missed_loads', 'scheduled_loads'], ascending=[False, False]).head(limit).copy()

    # Create Workbook
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = f"Top {limit} Schedule Variance"
    ws.views.sheetView[0].showGridLines = True

    # Styling Palette
    DARK_NAVY = "1E293B"      # Title Banner
    SLATE_BLUE = "334155"     # Subtitle & Table Headers
    LIGHT_GRAY_FILL = "F8FAFC" # Alternating row fill
    WHITE = "FFFFFF"

    CARD1_BG, CARD1_BORDER = "EFF6FF", "3B82F6"
    CARD2_BG, CARD2_BORDER = "ECFDF5", "10B981"
    CARD3_BG, CARD3_BORDER = "FEF2F2", "EF4444"
    CARD4_BG, CARD4_BORDER = "F5F3FF", "8B5CF6"

    font_title = Font(name="Calibri", size=16, bold=True, color=WHITE)
    font_subtitle = Font(name="Calibri", size=11, bold=True, color=WHITE)
    font_meta_label = Font(name="Calibri", size=10, bold=True, color="475569")
    font_meta_val = Font(name="Calibri", size=10, color="1E293B")
    font_kpi_hdr = Font(name="Calibri", size=9, bold=True, color="475569")
    font_kpi_val = Font(name="Calibri", size=16, bold=True, color="0F172A")
    font_tbl_hdr = Font(name="Calibri", size=11, bold=True, color=WHITE)
    font_cell = Font(name="Calibri", size=10, color="1E293B")
    font_cell_bold = Font(name="Calibri", size=10, bold=True, color="1E293B")

    thin_gray = Side(border_style="thin", color="CBD5E1")
    cell_border = Border(left=thin_gray, right=thin_gray, top=thin_gray, bottom=thin_gray)
    double_bottom = Border(left=thin_gray, right=thin_gray, top=thin_gray, bottom=Side(border_style="double", color="1E293B"))

    # Title Banner
    ws.merge_cells("A1:K1")
    cell_a1 = ws["A1"]
    cell_a1.value = "CLEAN HARBORS - BUTTONWILLOW FACILITY"
    cell_a1.font = font_title
    cell_a1.fill = PatternFill(start_color=DARK_NAVY, end_color=DARK_NAVY, fill_type="solid")
    cell_a1.alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 28

    ws.merge_cells("A2:K2")
    cell_a2 = ws["A2"]
    cell_a2.value = f"PROFILE SCHEDULE VARIANCE REPORT - TOP {limit} PROFILES WITH HIGHEST UNRECEIVED / MISSED LOADS"
    cell_a2.font = font_subtitle
    cell_a2.fill = PatternFill(start_color=SLATE_BLUE, end_color=SLATE_BLUE, fill_type="solid")
    cell_a2.alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[2].height = 20

    # Metadata
    ws["A4"] = "Report Scope:"
    ws["A4"].font = font_meta_label
    ws["B4"] = "Active Scheduled Profiles vs Received Truck Logs"
    ws["B4"].font = font_meta_val

    ws["D4"] = "Report Generated:"
    ws["D4"].font = font_meta_label
    ws["E4"] = datetime.now().strftime("%Y-%m-%d %H:%M")
    ws["E4"].font = font_meta_val

    ws["A5"] = "Ranking Metric:"
    ws["A5"].font = font_meta_label
    ws["B5"] = f"Top {limit} Profiles by Total Missed Loads (Scheduled minus Actual Received)"
    ws["B5"].font = font_meta_val

    # KPI Summary Cards
    has_rows = len(top20) > 0
    last_row = 11 + len(top20)
    kpi_configs = [
        ("B7", "B8", "C8", "TOTAL SCHEDULED LOADS", f"=SUM(G12:G{last_row})" if has_rows else 0, CARD1_BG, CARD1_BORDER),
        ("D7", "D8", "E8", "TOTAL ACTUAL RECEIVED", f"=SUM(H12:H{last_row})" if has_rows else 0, CARD2_BG, CARD2_BORDER),
        ("F7", "F8", "G8", "TOTAL MISSED LOADS", f"=SUM(I12:I{last_row})" if has_rows else 0, CARD3_BG, CARD3_BORDER),
        ("H7", "H8", "I8", "AVG SHOW-UP RATE", f"=AVERAGE(J12:J{last_row})" if has_rows else 0, CARD4_BG, CARD4_BORDER),
    ]

    ws.row_dimensions[7].height = 18
    ws.row_dimensions[8].height = 28

    for top_left, val_start, val_end, label, formula, bg_color, b_color in kpi_configs:
        col_v1, col_v2 = val_start[0], val_end[0]
        r_hdr, r_val = int(top_left[1:]), int(val_start[1:])
        cell_h = ws[top_left]
        cell_h.value = label
        cell_h.font = font_kpi_hdr
        cell_h.fill = PatternFill(start_color=bg_color, end_color=bg_color, fill_type="solid")
        cell_h.alignment = Alignment(horizontal="center", vertical="center")
        
        ws.merge_cells(f"{val_start}:{val_end}")
        cell_v = ws[val_start]
        cell_v.value = formula
        cell_v.font = font_kpi_val
        cell_v.fill = PatternFill(start_color=bg_color, end_color=bg_color, fill_type="solid")
        cell_v.alignment = Alignment(horizontal="center", vertical="center")
        cell_v.number_format = "0.0%" if (isinstance(formula, str) and "AVERAGE" in formula) or label == "AVG SHOW-UP RATE" else "#,##0"
            
        card_side = Side(border_style="medium", color=b_color)
        for row in range(r_hdr, r_val + 1):
            for col_letter in [col_v1, col_v2]:
                c_item = ws[f"{col_letter}{row}"]
                c_item.fill = PatternFill(start_color=bg_color, end_color=bg_color, fill_type="solid")
                c_item.border = Border(
                    top=card_side if row == r_hdr else None,
                    bottom=card_side if row == r_val else None,
                    left=card_side if col_letter == col_v1 else None,
                    right=card_side if col_letter == col_v2 else None
                )

    # Table Headers
    headers = [
        "Rank", "Profile Number", "Generator Name", "Waste Description", 
        "WIN Code", "Scheduled Days", "Scheduled Loads", "Actual Received", 
        "Missed Loads", "Show-Up Rate", "Performance Status"
    ]
    ws.row_dimensions[11].height = 24
    for col_num, h_text in enumerate(headers, 1):
        cell = ws.cell(row=11, column=col_num, value=h_text)
        cell.font = font_tbl_hdr
        cell.fill = PatternFill(start_color=SLATE_BLUE, end_color=SLATE_BLUE, fill_type="solid")
        cell.alignment = Alignment(horizontal="center" if col_num in [1, 5, 6, 7, 8, 9, 10, 11] else "left", vertical="center")
        cell.border = cell_border

    # Data Rows
    start_row = 12
    for idx, (_, row) in enumerate(top20.iterrows(), start=1):
        r_idx = start_row + idx - 1
        ws.row_dimensions[r_idx].height = 20
        is_zebra = (idx % 2 == 0)
        row_fill = PatternFill(start_color=LIGHT_GRAY_FILL, end_color=LIGHT_GRAY_FILL, fill_type="solid") if is_zebra else None
        
        from domain_metrics import neutralize_excel_formula as _safe_xl
        ws.cell(row=r_idx, column=1, value=idx)
        ws.cell(row=r_idx, column=2, value=_safe_xl(row['profile']))
        ws.cell(row=r_idx, column=3, value=_safe_xl(row['generator']))
        ws.cell(row=r_idx, column=4, value=_safe_xl(row['waste_name']))
        ws.cell(row=r_idx, column=5, value=_safe_xl(row['win_code']))
        ws.cell(row=r_idx, column=6, value=int(row['scheduled_days']))
        ws.cell(row=r_idx, column=7, value=int(row['scheduled_loads']))
        ws.cell(row=r_idx, column=8, value=int(row['received_loads']))
        ws.cell(row=r_idx, column=9, value=f"=G{r_idx}-H{r_idx}")
        ws.cell(row=r_idx, column=10, value=f"=IF(G{r_idx}>0, H{r_idx}/G{r_idx}, 0)")
        
        su_rate = row['show_up_rate']
        rcv_cnt = row['received_loads']
        if rcv_cnt == 0:
            status_text, bg_badge, txt_badge = "No Show (0%)", "FEE2E2", "991B1B"
        elif su_rate < 25.0:
            status_text, bg_badge, txt_badge = f"Critical Shortfall ({su_rate:.1f}%)", "FFEDD5", "C2410C"
        elif su_rate < 75.0:
            status_text, bg_badge, txt_badge = f"Partial Show ({su_rate:.1f}%)", "FEF9C3", "854D0E"
        else:
            status_text, bg_badge, txt_badge = f"On Track ({su_rate:.1f}%)", "DCFCE7", "166534"
            
        badge_cell = ws.cell(row=r_idx, column=11, value=status_text)
        badge_cell.font = Font(name="Calibri", size=10, bold=True, color=txt_badge)
        badge_cell.fill = PatternFill(start_color=bg_badge, end_color=bg_badge, fill_type="solid")
        badge_cell.alignment = Alignment(horizontal="center", vertical="center")

        for c_idx in range(1, 12):
            c_cell = ws.cell(row=r_idx, column=c_idx)
            if c_idx != 11 and row_fill:
                c_cell.fill = row_fill
            c_cell.border = cell_border
            
            if c_idx in [1, 2]:
                c_cell.alignment = Alignment(horizontal="center" if c_idx == 1 else "left", vertical="center")
                c_cell.font = font_cell_bold
            elif c_idx in [3, 4]:
                c_cell.alignment = Alignment(horizontal="left", vertical="center")
                c_cell.font = font_cell
            elif c_idx in [5, 6]:
                c_cell.alignment = Alignment(horizontal="center", vertical="center")
                c_cell.font = font_cell
                if c_idx == 6: c_cell.number_format = "#,##0"
            elif c_idx in [7, 8, 9]:
                c_cell.alignment = Alignment(horizontal="right", vertical="center")
                c_cell.font = font_cell_bold if c_idx == 9 else font_cell
                c_cell.number_format = "#,##0"
            elif c_idx == 10:
                c_cell.alignment = Alignment(horizontal="right", vertical="center")
                c_cell.font = font_cell_bold
                c_cell.number_format = "0.0%"

    # Total Row
    tot_row = start_row + len(top20)
    ws.row_dimensions[tot_row].height = 24
    ws.cell(row=tot_row, column=2, value=f"TOP {len(top20)} TOTALS")
    ws.cell(row=tot_row, column=6, value=f"=SUM(F12:F{tot_row-1})" if has_rows else 0)
    ws.cell(row=tot_row, column=7, value=f"=SUM(G12:G{tot_row-1})" if has_rows else 0)
    ws.cell(row=tot_row, column=8, value=f"=SUM(H12:H{tot_row-1})" if has_rows else 0)
    ws.cell(row=tot_row, column=9, value=f"=SUM(I12:I{tot_row-1})" if has_rows else 0)
    ws.cell(row=tot_row, column=10, value=f"=IF(G{tot_row}>0, H{tot_row}/G{tot_row}, 0)" if has_rows else 0)

    for c_idx in range(1, 12):
        t_cell = ws.cell(row=tot_row, column=c_idx)
        t_cell.font = Font(name="Calibri", size=11, bold=True, color="0F172A")
        t_cell.fill = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")
        t_cell.border = double_bottom
        if c_idx in [6, 7, 8, 9]:
            t_cell.alignment = Alignment(horizontal="right", vertical="center")
            t_cell.number_format = "#,##0"
        elif c_idx == 10:
            t_cell.alignment = Alignment(horizontal="right", vertical="center")
            t_cell.number_format = "0.0%"
        elif c_idx == 2:
            t_cell.alignment = Alignment(horizontal="left", vertical="center")

    # Column Widths
    ws.column_dimensions['A'].width = 8
    ws.column_dimensions['B'].width = 16
    ws.column_dimensions['C'].width = 42
    ws.column_dimensions['D'].width = 40
    ws.column_dimensions['E'].width = 14
    ws.column_dimensions['F'].width = 16
    ws.column_dimensions['G'].width = 18
    ws.column_dimensions['H'].width = 18
    ws.column_dimensions['I'].width = 18
    ws.column_dimensions['J'].width = 16
    ws.column_dimensions['K'].width = 24

    ws.freeze_panes = "A12"

    output = BytesIO()
    wb.save(output)
    output.seek(0)
    
    filename = f"Top_{len(top20)}_Scheduled_Profiles_No_Show_Variance.xlsx"
    return output, filename


def generate_profile_audit_response(profile_number, export_format='html'):
    import io
    import datetime
    from flask import request, render_template_string, send_file, Response
    import openpyxl
    from openpyxl.styles import Font, Alignment, Border, Side, PatternFill

    profile_clean = str(profile_number).strip().upper()
    export_format = (export_format or 'html').lower()

    with closing(get_db_connection()) as conn:
        p_row = conn.execute('SELECT * FROM profiles WHERE TRIM(UPPER(profile_number)) = ?', (profile_clean,)).fetchone()
        w_row = conn.execute('SELECT * FROM profile_wvi WHERE TRIM(UPPER(profile)) = ?', (profile_clean,)).fetchone()
        
        # Load shipment history from drum_inventory and truck_logs
        drum_loads = conn.execute('''
            SELECT 
                manifest, 
                job_id, 
                import_date, 
                SUM(COALESCE(weight, 0)) AS weight, 
                COALESCE(process_type, 'Containerized') AS process_type, 
                MAX(location) AS cell_location,
                '' AS grid_location,
                'Drum' AS load_source
            FROM drum_inventory
            WHERE TRIM(UPPER(inb_prof)) = ?
            GROUP BY COALESCE(job_id, manifest), import_date
        ''', (profile_clean,)).fetchall()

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
                cell_location,
                grid_location,
                'Yellow / Bulk' AS load_source
            FROM truck_logs
            WHERE TRIM(UPPER(profile_number)) = ?
              AND UPPER(COALESCE(test_status, '')) NOT IN ('REJECTED', 'VOID', 'VOIDED')
        ''', (profile_clean,)).fetchall()

        def format_location(cell, grid):
            c_str = str(cell).strip() if cell and str(cell).strip().upper() not in ['NONE', 'NULL', ''] else ''
            g_str = str(grid).strip() if grid and str(grid).strip().upper() not in ['NONE', 'NULL', ''] else ''
            if c_str and g_str:
                return f"Cell {c_str} | Grid {g_str}"
            elif c_str:
                return f"Cell {c_str}"
            elif g_str:
                return f"Grid {g_str}"
            return "---"

        history_rows = []
        for l in list(drum_loads) + list(truck_loads):
            d = dict(l)
            d['location_fmt'] = format_location(d.get('cell_location'), d.get('grid_location'))
            history_rows.append(d)
        history_rows.sort(key=lambda x: str(x.get('import_date') or ''), reverse=True)

        # Load drum QA queue history
        drum_rows_raw = conn.execute('''
            SELECT q.drum_id, q.job_id, q.manifest, q.tests_required, q.status, MAX(i.import_date) AS import_date
            FROM drum_lab_queue q
            LEFT JOIN drum_inventory i ON TRIM(UPPER(q.drum_id)) = TRIM(UPPER(i.track_no))
            WHERE TRIM(UPPER(q.profile)) = ?
            GROUP BY q.id
            ORDER BY import_date DESC, q.id DESC
        ''', (profile_clean,)).fetchall()
        drum_rows = [dict(d) for d in drum_rows_raw]

        # CP-1 New Profile Lab Stamp records (digital equivalent of the physical lab stamp)
        try:
            cp1_stamps = [dict(r) for r in conn.execute('''
                SELECT id, lab_no, drum_id, texture, color, ph_value, ph_dilution, ph_temp_c,
                       spec_gravity, total_sulfides_ppm, reactive_sulfides_ppm, voc_ppm, voc_by,
                       reviewed_by, reviewed_date
                FROM cp1_lab_stamps
                WHERE TRIM(UPPER(profile_number)) = ?
                ORDER BY id DESC
            ''', (profile_clean,)).fetchall()]
        except Exception:
            cp1_stamps = []

    if not p_row and not w_row:
        return "Profile not found in database", 404

    # Build combined data dict
    p = dict(p_row) if p_row else {}
    w = dict(w_row) if w_row else {}
    
    profile_num = p.get('profile_number') or w.get('profile') or profile_clean
    generator = p.get('generator') or p.get('generator_name') or w.get('generator_name') or '---'
    epa_id = p.get('epa_id') or '---'
    customer = p.get('customer_name') or '---'
    status = p.get('status') or 'UNKNOWN'
    exp_date = p.get('expiration_date') or w.get('expiration_date') or '---'
    app_date = w.get('approved_date') or '---'
    win_code = p.get('win_code') or '---'
    lab_num = p.get('lab_number') or w.get('lab_num') or '---'
    container_type = p.get('shipping_container_type') or '---'
    waste_desc = p.get('waste_description') or p.get('waste_name') or w.get('waste_name') or '---'

    # Chemical / Physical specs
    phys_state = p.get('physical_appearance') or w.get('physical_description') or '---'
    color = p.get('color') or w.get('color') or '---'
    ph_range = p.get('ph_range') or (f"{w.get('ph_min', '')} - {w.get('ph_max', '')}".strip(" -") if (w.get('ph_min') is not None or w.get('ph_max') is not None) else '---')
    flash_point = p.get('flash_point') or w.get('flashpoint') or '---'
    cyanide = p.get('cyanide') or w.get('cyanide') or 'NEG'
    sulfide = p.get('sulfide') or w.get('sulfides') or 'NEG'
    free_liquids = p.get('free_liquids') or w.get('free_liquids') or 'NO'
    voc_ppm = p.get('voc_percentage') or w.get('voc_ppm') or '0'

    # Regulatory
    fed_codes = p.get('federal_waste_code') or w.get('federal_waste_codes') or 'NONE'
    state_codes = p.get('state_waste_code') or w.get('state_waste_codes') or '---'
    dot_desc = p.get('dot_description') or w.get('dot_description') or '---'
    ldr_req = p.get('ldr_required') or w.get('ldr') or '---'
    ldr_opt = p.get('ldr_option') or '---'
    recipe = p.get('treatment_recipe') or w.get('treatment_information') or '---'
    special_handling = p.get('special_handling') or w.get('handling_instruction') or '---'

    if export_format in ['excel', 'xlsx']:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Profile Audit Summary"
        ws.views.sheetView[0].showGridLines = True

        header_fill = PatternFill(start_color="8B0000", end_color="8B0000", fill_type="solid") # Dark Crimson
        subheader_fill = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid") # Dark Slate

        header_font = Font(color="FFFFFF", bold=True, size=14)
        subheader_font = Font(color="FFFFFF", bold=True, size=11)
        label_font = Font(bold=True, color="334155")
        data_font = Font(color="000000")
        thin_border = Border(left=Side(style='thin', color='CBD5E1'), right=Side(style='thin', color='CBD5E1'),
                             top=Side(style='thin', color='CBD5E1'), bottom=Side(style='thin', color='CBD5E1'))

        # Title Banner
        ws.merge_cells('A1:F2')
        title_cell = ws['A1']
        title_cell.value = f"CLEAN HARBORS BUTTONWILLOW — PROFILE AUDIT EXPORT ({profile_num})"
        title_cell.font = header_font
        title_cell.fill = header_fill
        title_cell.alignment = Alignment(horizontal='center', vertical='center')

        curr_row = 4
        def write_section(title):
            nonlocal curr_row
            ws.merge_cells(start_row=curr_row, start_column=1, end_row=curr_row, end_column=6)
            c = ws.cell(row=curr_row, column=1, value=title)
            c.font = subheader_font
            c.fill = subheader_fill
            c.alignment = Alignment(horizontal='left', vertical='center')
            curr_row += 1

        def write_kv(label, value, label2="", value2=""):
            nonlocal curr_row
            ws.cell(row=curr_row, column=1, value=label).font = label_font
            ws.cell(row=curr_row, column=2, value=str(value)).font = data_font
            if label2:
                ws.cell(row=curr_row, column=4, value=label2).font = label_font
                ws.cell(row=curr_row, column=5, value=str(value2)).font = data_font
            for col in range(1, 7):
                ws.cell(row=curr_row, column=col).border = thin_border
            curr_row += 1

        write_section("1. GENERAL PROFILE IDENTIFICATION")
        write_kv("Profile Number:", profile_num, "Status:", status)
        write_kv("Generator Name:", generator, "EPA ID:", epa_id)
        write_kv("Shipping Container Type:", container_type, "WIN Code:", win_code)
        write_kv("Lab Tracking #:", lab_num, "Approved Date:", app_date)
        write_kv("Expiration Date:", exp_date)
        write_kv("Waste Description:", waste_desc)

        curr_row += 1
        write_section("2. PHYSICAL & CHEMICAL CHARACTERISTICS")
        write_kv("Physical Appearance:", phys_state, "Color:", color)
        write_kv("pH Range:", ph_range, "Flash Point (°F):", flash_point)
        write_kv("Cyanide:", cyanide, "Sulfide:", sulfide)
        write_kv("Free Liquids:", free_liquids, "VOC Level (PPM):", voc_ppm)

        curr_row += 1
        write_section("3. REGULATORY CODES & LAND DISPOSAL RESTRICTIONS (LDR)")
        write_kv("Federal Waste Codes:", fed_codes, "State Waste Codes:", state_codes)
        write_kv("LDR Status:", ldr_req, "LDR Option:", ldr_opt)
        write_kv("DOT Description:", dot_desc)
        write_kv("Treatment Recipe:", recipe)
        write_kv("Special Handling:", special_handling)

        curr_row += 1
        write_section("4. RECENT SHIPMENT LOG SUMMARY")
        ws.cell(row=curr_row, column=1, value="Import Date").font = label_font
        ws.cell(row=curr_row, column=2, value="Manifest").font = label_font
        ws.cell(row=curr_row, column=3, value="Job ID").font = label_font
        ws.cell(row=curr_row, column=4, value="Net Weight (Lbs)").font = label_font
        ws.cell(row=curr_row, column=5, value="Cell / Grid Location").font = label_font
        ws.cell(row=curr_row, column=6, value="Source").font = label_font
        curr_row += 1
        for h in history_rows[:15]:
            ws.cell(row=curr_row, column=1, value=h.get('import_date', '')).font = data_font
            ws.cell(row=curr_row, column=2, value=h.get('manifest', '')).font = data_font
            ws.cell(row=curr_row, column=3, value=h.get('job_id', '')).font = data_font
            ws.cell(row=curr_row, column=4, value=h.get('weight', 0)).font = data_font
            ws.cell(row=curr_row, column=5, value=h.get('location_fmt', '---')).font = data_font
            ws.cell(row=curr_row, column=6, value=h.get('load_source', '')).font = data_font
            for col in range(1, 7):
                ws.cell(row=curr_row, column=col).border = thin_border
            curr_row += 1

        if cp1_stamps:
            curr_row += 1
            write_section("5. CP-1 NEW PROFILE ANALYTICAL LAB STAMP")
            for s in cp1_stamps:
                write_kv("Lab No (CP-1):", s.get('lab_no') or '---', "Desc (Drum ID):", s.get('drum_id') or '---')
                write_kv("Texture:", s.get('texture') or '---', "Color:", s.get('color') or '---')
                write_kv("pH:", f"{s.get('ph_value') or '---'} (Dil {s.get('ph_dilution') or '1:10'} @ {s.get('ph_temp_c') or '20.0'} °C)",
                         "Spec. Grav. (g/cc):", s.get('spec_gravity') or '---')
                write_kv("T / R Sulfides (ppm):", f"{s.get('total_sulfides_ppm') or '-'} / {s.get('reactive_sulfides_ppm') or '-'}",
                         "VOC (ppm @ MDL):", f"{s.get('voc_ppm') or ''} (By {s.get('voc_by') or ''})" if s.get('voc_ppm') else "(blank)")
                write_kv("Reviewed By:", s.get('reviewed_by') or '', "Date:", s.get('reviewed_date') or '---')
                curr_row += 1

        ws.column_dimensions['A'].width = 24
        ws.column_dimensions['B'].width = 35
        ws.column_dimensions['C'].width = 18
        ws.column_dimensions['D'].width = 24
        ws.column_dimensions['E'].width = 28
        ws.column_dimensions['F'].width = 20

        output = io.BytesIO()
        wb.save(output)
        output.seek(0)

        filename = f"Profile_{profile_num}_Audit_Report.xlsx"
        return send_file(
            output,
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            as_attachment=True,
            download_name=filename
        )

    # HTML format (default)
    html_template = '''<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Profile Audit Certificate - {{ profile_num }}</title>
    <link href="/static/vendor/bootstrap-5.3.0/bootstrap.min.css" rel="stylesheet">
    <style>
        body { font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif; background-color: #f8fafc; color: #1e293b; }
        .audit-container { max-width: 1000px; margin: 20px auto; background: #ffffff; padding: 30px; border-radius: 12px; box-shadow: 0 4px 20px rgba(0,0,0,0.08); }
        .audit-header { border-bottom: 3px solid #8b0000; padding-bottom: 15px; margin-bottom: 25px; }
        .banner-title { color: #8b0000; font-weight: 800; font-size: 1.6rem; letter-spacing: 0.5px; }
        .badge-status { font-size: 0.9rem; padding: 6px 14px; border-radius: 20px; font-weight: 700; }
        .section-header { background: #1e293b; color: #ffffff; padding: 8px 15px; font-weight: 700; border-radius: 6px; font-size: 1rem; margin-top: 25px; margin-bottom: 15px; }
        .info-label { font-weight: 700; color: #475569; font-size: 0.85rem; text-transform: uppercase; }
        .info-value { font-weight: 600; color: #0f172a; font-size: 0.95rem; }
        .table-custom { font-size: 0.88rem; }
        .table-custom th { background-color: #f1f5f9; font-weight: 700; color: #334155; }
        @media print {
            .no-print { display: none !important; }
            body { background: #ffffff; }
            .audit-container { box-shadow: none; padding: 0; max-width: 100%; }
        }
    </style>
</head>
<body>
    <div class="container no-print mt-3 max-w-1000" style="max-width: 1000px;">
        <div class="d-flex justify-content-between align-items-center bg-white p-3 rounded shadow-sm border">
            <div>
                <span class="fw-bold text-dark me-2">📄 Regulatory Audit Document View</span>
                <span class="badge bg-secondary">Profile: {{ profile_num }}</span>
            </div>
            <div class="d-flex gap-2">
                <button class="btn btn-sm btn-primary fw-bold px-3" onclick="window.print()">🖨️ Print / Save as PDF</button>
                <a class="btn btn-sm btn-success fw-bold px-3" href="?format=excel">📊 Export to Excel (.xlsx)</a>
                <button class="btn btn-sm btn-outline-secondary fw-bold px-3" onclick="window.close()">❌ Close</button>
            </div>
        </div>
    </div>

    <div class="audit-container">
        <!-- Header -->
        <div class="audit-header d-flex justify-content-between align-items-start">
            <div>
                <div class="banner-title">CLEAN HARBORS BUTTONWILLOW</div>
                <div class="fw-bold text-muted small">FACILITY WASTE ACCEPTANCE & REGULATORY PROFILE AUDIT SHEET</div>
                <div class="text-secondary small mt-1">Generated: {{ current_time }}</div>
            </div>
            <div class="text-end">
                <div class="fs-4 fw-bold text-dark">{{ profile_num }}</div>
                <span class="badge badge-status {% if status in ('APPROVED', 'ACTIVE') %}bg-success{% elif status == 'REJECTED' or status == 'EXPIRED' %}bg-danger{% else %}bg-warning text-dark{% endif %}">
                    {{ status }}
                </span>
            </div>
        </div>

        <!-- 1. Profile Identification -->
        <div class="section-header">1. GENERAL PROFILE IDENTIFICATION</div>
        <div class="row g-3 px-2">
            <div class="col-md-6">
                <div class="info-label">Generator Name</div>
                <div class="info-value">{{ generator }}</div>
            </div>
            <div class="col-md-3">
                <div class="info-label">Generator EPA ID</div>
                <div class="info-value">{{ epa_id }}</div>
            </div>
            <div class="col-md-3">
                <div class="info-label">Shipping Container Type</div>
                <div class="info-value">{{ container_type }}</div>
            </div>
            <div class="col-md-3">
                <div class="info-label">BL Waste Code (WIN)</div>
                <div class="info-value">{{ win_code }}</div>
            </div>
            <div class="col-md-3">
                <div class="info-label">Lab Tracking Number</div>
                <div class="info-value">{{ lab_num }}</div>
            </div>
            <div class="col-md-3">
                <div class="info-label">Approved Date</div>
                <div class="info-value">{{ app_date }}</div>
            </div>
            <div class="col-md-3">
                <div class="info-label">Expiration Date</div>
                <div class="info-value">{{ exp_date }}</div>
            </div>
            <div class="col-md-12">
                <div class="info-label">Waste Description</div>
                <div class="info-value">{{ waste_desc }}</div>
            </div>
        </div>

        <!-- 2. Physical & Chemical Characteristics -->
        <div class="section-header">2. PHYSICAL & CHEMICAL CHARACTERISTICS</div>
        <div class="row g-3 px-2">
            <div class="col-md-3">
                <div class="info-label">Physical State / Appearance</div>
                <div class="info-value">{{ phys_state }}</div>
            </div>
            <div class="col-md-3">
                <div class="info-label">Color</div>
                <div class="info-value">{{ color }}</div>
            </div>
            <div class="col-md-3">
                <div class="info-label">pH Range</div>
                <div class="info-value">{{ ph_range }}</div>
            </div>
            <div class="col-md-3">
                <div class="info-label">Flash Point (°F)</div>
                <div class="info-value">{{ flash_point }}</div>
            </div>
            <div class="col-md-3">
                <div class="info-label">Cyanide</div>
                <div class="info-value">{{ cyanide }}</div>
            </div>
            <div class="col-md-3">
                <div class="info-label">Reactive Sulfide</div>
                <div class="info-value">{{ sulfide }}</div>
            </div>
            <div class="col-md-3">
                <div class="info-label">Free Liquids</div>
                <div class="info-value">{{ free_liquids }}</div>
            </div>
            <div class="col-md-3">
                <div class="info-label">VOC Level (PPM)</div>
                <div class="info-value">{{ voc_ppm }}</div>
            </div>
        </div>

        <!-- 3. Regulatory & LDR -->
        <div class="section-header">3. REGULATORY CODES & LAND DISPOSAL RESTRICTIONS (LDR)</div>
        <div class="row g-3 px-2">
            <div class="col-md-6">
                <div class="info-label">Federal RCRA Waste Codes</div>
                <div class="info-value">{{ fed_codes }}</div>
            </div>
            <div class="col-md-6">
                <div class="info-label">State Waste Codes</div>
                <div class="info-value">{{ state_codes }}</div>
            </div>
            <div class="col-md-4">
                <div class="info-label">LDR Determination Status</div>
                <div class="info-value">{{ ldr_req }}</div>
            </div>
            <div class="col-md-4">
                <div class="info-label">LDR Category / Option</div>
                <div class="info-value">{{ ldr_opt }}</div>
            </div>
            <div class="col-md-4">
                <div class="info-label">Assigned Treatment Recipe</div>
                <div class="info-value">{{ recipe }}</div>
            </div>
            <div class="col-md-12">
                <div class="info-label">DOT Proper Shipping Name & Description</div>
                <div class="info-value">{{ dot_desc }}</div>
            </div>
            <div class="col-md-12">
                <div class="info-label">Special Handling & Operating Instructions</div>
                <div class="info-value">{{ special_handling }}</div>
            </div>
        </div>

        <!-- 4. Shipment History Summary -->
        <div class="section-header">4. SHIPMENT & QA VERIFICATION LOG (RECENT 50)</div>
        {% if history_rows %}
        <div class="table-responsive">
            <table class="table table-bordered table-sm table-custom mt-2">
                <thead>
                    <tr>
                        <th>Import Date</th>
                        <th>Manifest #</th>
                        <th>Job ID</th>
                        <th class="text-end">Weight (Lbs)</th>
                        <th>Cell / Grid Location</th>
                        <th>Entry Source</th>
                    </tr>
                </thead>
                <tbody>
                    {% for h in history_rows %}
                    <tr>
                        <td>{{ h.import_date or '---' }}</td>
                        <td class="fw-bold">{{ h.manifest or '---' }}</td>
                        <td>{{ h.job_id or '---' }}</td>
                        <td class="text-end">{{ h.weight or '0' }}</td>
                        <td><span class="badge bg-light text-dark border font-monospace">{{ h.location_fmt or '---' }}</span></td>
                        <td><span class="badge bg-light text-dark border">{{ h.load_source or 'Log' }}</span></td>
                    </tr>
                    {% endfor %}
                </tbody>
            </table>
        </div>
        {% else %}
        <div class="text-muted small px-2 py-2">No recorded shipment history found for this profile.</div>
        {% endif %}

        {% if drum_rows %}
        <div class="fw-bold text-dark mt-3 mb-2 small">DRUM TESTING & QA/QC LOGS</div>
        <div class="table-responsive">
            <table class="table table-bordered table-sm table-custom">
                <thead>
                    <tr>
                        <th>Date</th>
                        <th>Drum ID</th>
                        <th>Manifest</th>
                        <th>Job ID</th>
                        <th>Tests Required</th>
                        <th>Status</th>
                    </tr>
                </thead>
                <tbody>
                    {% for d in drum_rows %}
                    <tr>
                        <td>{{ d.import_date or '---' }}</td>
                        <td class="font-monospace fw-bold">{{ d.drum_id or '---' }}</td>
                        <td>{{ d.manifest or '---' }}</td>
                        <td>{{ d.job_id or '---' }}</td>
                        <td>{{ d.tests_required or '---' }}</td>
                        <td><span class="badge bg-secondary">{{ d.status or 'PENDING' }}</span></td>
                    </tr>
                    {% endfor %}
                </tbody>
            </table>
        </div>
        {% endif %}

        <!-- 5. CP-1 New Profile Analytical Lab Stamp -->
        <div class="section-header">5. CP-1 NEW PROFILE ANALYTICAL LAB STAMP</div>
        {% if cp1_stamps %}
        <div class="table-responsive">
            <table class="table table-bordered table-sm table-custom mt-2">
                <thead>
                    <tr>
                        <th>Lab No</th>
                        <th>Drum ID</th>
                        <th>Texture / Color</th>
                        <th>pH (Dil @ Temp)</th>
                        <th>Spec. Grav.</th>
                        <th>T / R Sulfides</th>
                        <th>VOC @ MDL</th>
                        <th>Reviewed By / Date</th>
                        <th class="no-print">Report</th>
                    </tr>
                </thead>
                <tbody>
                    {% for s in cp1_stamps %}
                    <tr>
                        <td class="font-monospace fw-bold">{{ s.lab_no or '---' }}</td>
                        <td class="font-monospace">{{ s.drum_id or '---' }}</td>
                        <td>{{ s.texture or '-' }} / {{ s.color or '-' }}</td>
                        <td>{{ s.ph_value or '-' }} ({{ s.ph_dilution or '1:10' }} @ {{ s.ph_temp_c or '20.0' }} &deg;C)</td>
                        <td>{{ s.spec_gravity or '-' }} g/cc</td>
                        <td>{{ s.total_sulfides_ppm or '-' }} / {{ s.reactive_sulfides_ppm or '-' }} ppm</td>
                        <td>{% if s.voc_ppm %}{{ s.voc_ppm }} ppm{% if s.voc_by %} (By {{ s.voc_by }}){% endif %}{% else %}<span class="text-muted small">&mdash;</span>{% endif %}</td>
                        <td>{{ s.reviewed_by or '' }}{% if s.reviewed_date %} &mdash; {{ s.reviewed_date }}{% endif %}</td>
                        <td class="no-print"><a class="btn btn-sm btn-outline-primary fw-bold py-0" href="/chemist/cp1_report/{{ s.id }}" target="_blank">📄 Open</a></td>
                    </tr>
                    {% endfor %}
                </tbody>
            </table>
        </div>
        {% else %}
        <div class="text-muted small px-2 py-2">
            No CP-1 lab stamp on file.
            <a class="no-print ms-1" href="/profile/{{ profile_num }}/cp1_report" target="_blank">Create CP-1 Stamp Report &rarr;</a>
        </div>
        {% endif %}

        <div class="border-top pt-3 mt-4 text-center text-muted small">
            <div>Clean Harbors Environmental Services — Buttonwillow Facility Compliance Portal</div>
            <div>This document is generated for regulatory inspection, audit, and waste analysis plan (WAP) compliance review.</div>
        </div>
    </div>
</body>
</html>'''

    current_time_str = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    rendered_html = render_template_string(
        html_template,
        profile_num=profile_num,
        generator=generator,
        epa_id=epa_id,
        customer=customer,
        status=status,
        exp_date=exp_date,
        app_date=app_date,
        win_code=win_code,
        lab_num=lab_num,
        container_type=container_type,
        waste_desc=waste_desc,
        phys_state=phys_state,
        color=color,
        ph_range=ph_range,
        flash_point=flash_point,
        cyanide=cyanide,
        sulfide=sulfide,
        free_liquids=free_liquids,
        voc_ppm=voc_ppm,
        fed_codes=fed_codes,
        state_codes=state_codes,
        ldr_req=ldr_req,
        ldr_opt=ldr_opt,
        recipe=recipe,
        dot_desc=dot_desc,
        special_handling=special_handling,
        history_rows=history_rows,
        drum_rows=drum_rows,
        cp1_stamps=cp1_stamps,
        current_time=current_time_str
    )

    return Response(rendered_html, mimetype='text/html')





def generate_master_profile_excel(conn):
    """
    Exports the entire master profile registry from SQLite into an Excel workbook (.xlsx).
    Uses the sheet name 'Data' and places all 12 legacy MASTERPROFILE.xlsx columns first:
      Profile #, GENERATOR, STATUS, EXP DATE, WASTE NAME, VOC #, WIN CODE, EPA ID, LAB #, HAZ, RCRA, COMMENTS
    Followed by the extended Hub regulatory, specifications, and qualitative procedure columns:
      CONTAINER TYPE, PHYSICAL STATE, PH RANGE, FLASH POINT, COLOR, CYANIDE, SULFIDE, FREE LIQUIDS,
      LDR REQUIRED, LDR OPTION, STATE WASTE CODE, FEDERAL WASTE CODE, DOT DESCRIPTION,
      TREATMENT RECIPE, FACILITY HANDLING NOTES, SPECIAL INSTRUCTIONS, SAMPLING PROCEDURES,
      VERIFICATION PROCEDURES, UNLOADING INSTRUCTIONS, HUB MANAGED, LAST MODIFIED
    Returns: BytesIO buffer
    """
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = 'Data'
    ws.views.sheetView[0].showGridLines = True

    headers = [
        # Legacy MASTERPROFILE.xlsx Columns (1-12)
        'Profile #', 'GENERATOR', 'STATUS', 'EXP DATE', 'WASTE NAME', 'VOC #',
        'WIN CODE', 'EPA ID', 'LAB #', 'HAZ', 'RCRA', 'COMMENTS',
        # Extended Hub Regulatory & Specification Columns (13-33)
        'CONTAINER TYPE', 'PHYSICAL STATE', 'PH RANGE', 'FLASH POINT', 'COLOR',
        'CYANIDE', 'SULFIDE', 'FREE LIQUIDS', 'LDR REQUIRED', 'LDR OPTION',
        'STATE WASTE CODE', 'FEDERAL WASTE CODE', 'DOT DESCRIPTION',
        'TREATMENT RECIPE', 'FACILITY HANDLING NOTES', 'SPECIAL INSTRUCTIONS',
        'SAMPLING PROCEDURES', 'VERIFICATION PROCEDURES', 'UNLOADING INSTRUCTIONS',
        'HUB MANAGED', 'LAST MODIFIED'
    ]

    header_fill = PatternFill(start_color='0F172A', end_color='0F172A', fill_type='solid')
    hub_header_fill = PatternFill(start_color='1E3A8A', end_color='1E3A8A', fill_type='solid')
    header_font = Font(name='Segoe UI', size=10, bold=True, color='FFFFFF')
    thin_border_side = Side(border_style='thin', color='CBD5E1')
    data_border = Border(left=thin_border_side, right=thin_border_side, top=thin_border_side, bottom=thin_border_side)
    header_border = Border(left=thin_border_side, right=thin_border_side, top=thin_border_side, bottom=Side(border_style='medium', color='0284C7'))

    data_font = Font(name='Segoe UI', size=9)
    bold_data_font = Font(name='Segoe UI', size=9, bold=True)
    align_left = Alignment(horizontal='left', vertical='center')
    align_center = Alignment(horizontal='center', vertical='center')
    align_right = Alignment(horizontal='right', vertical='center')

    ws.append(headers)
    ws.row_dimensions[1].height = 26

    for col_idx, col_name in enumerate(headers, start=1):
        cell = ws.cell(row=1, column=col_idx)
        cell.font = header_font
        cell.fill = hub_header_fill if col_idx > 12 else header_fill
        cell.alignment = align_center
        cell.border = header_border

    rows = conn.execute('''
        SELECT p.*, 
               w.verification_procedures AS wvi_verification_procedures, 
               w.sample_procedures AS wvi_sample_procedures, 
               w.unloading_instructions AS wvi_unloading_instructions, 
               w.notes_revisions AS wvi_notes_revisions, 
               w.treatment_information
        FROM profiles p
        LEFT JOIN profile_wvi w ON w.rowid = (
            SELECT w2.rowid FROM profile_wvi w2
            WHERE TRIM(UPPER(w2.profile)) = TRIM(UPPER(p.profile_number))
            ORDER BY w2.rowid DESC
            LIMIT 1
        )
        WHERE p.status != 'NOT FOUND'
        ORDER BY p.profile_number ASC
    ''').fetchall()

    alt_fill = PatternFill(start_color='F8FAFC', end_color='F8FAFC', fill_type='solid')

    for row_idx, r in enumerate(rows, start=2):
        p = dict(r)
        
        prof_num = str(p.get('profile_number') or '').strip().upper()
        gen = str(p.get('generator') or '').strip()
        status_val = str(p.get('status') or 'ACTIVE').strip()
        exp_date = str(p.get('expiration_date') or 'No Date').strip()
        waste_name = str(p.get('waste_description') or '').strip()
        
        voc_val = p.get('voc_percentage')
        if voc_val is not None and str(voc_val).strip() != '':
            try:
                voc_str = f"{float(voc_val):g}"
            except Exception:
                voc_str = str(voc_val).strip()
        else:
            voc_str = 'TBD'
            
        win_code = str(p.get('win_code') or '').strip().upper()
        epa_id = str(p.get('epa_id') or '').strip().upper()
        lab_num = str(p.get('lab_number') or '').strip().upper()
        haz = str(p.get('haz') or ('Y' if p.get('federal_waste_code') else 'N')).strip().upper()
        rcra = str(p.get('rcra') or '').strip().upper()
        if not rcra:
            fed_codes = str(p.get('federal_waste_code') or '').upper()
            rcra = 'Y' if any(c.strip().startswith(('D', 'F', 'K', 'P', 'U')) for c in fed_codes.split(',') if c.strip()) else 'N'
        comments = str(p.get('comments') or '').strip()

        # Extended Hub fields
        c_type = str(p.get('shipping_container_type') or '').strip()
        if not c_type:
            c_comm = comments.upper()
            if 'SIP' in c_comm or 'TREA' in c_comm:
                c_type = 'Containerized'
            elif win_code in ['CNOS', 'CBPS']:
                c_type = 'Bulk Liquid'
            else:
                c_type = 'Bulk Solid'

        phys_state = str(p.get('physical_appearance') or '').strip()
        ph_range = str(p.get('ph_range') or '').strip()
        fp = str(p.get('flash_point') or '').strip()
        color = str(p.get('color') or '').strip()
        cyanide = str(p.get('cyanide') or 'No').strip()
        sulfide = str(p.get('sulfide') or 'No').strip()
        free_liq = str(p.get('free_liquids') or 'No').strip()
        ldr_req = str(p.get('ldr_required') or 'No').strip()
        ldr_opt = p.get('ldr_option')
        ldr_opt_str = str(ldr_opt) if (ldr_opt is not None and str(ldr_opt).strip()) else ''
        state_code = str(p.get('state_waste_code') or '').strip()
        fed_code = str(p.get('federal_waste_code') or '').strip()
        dot = str(p.get('dot_description') or '').strip()
        recipe = str(p.get('treatment_recipe') or p.get('treatment_information') or '').strip()
        handling = str(p.get('special_handling') or '').strip()
        special_inst = str(p.get('special_instructions') or '').strip()
        sample_proc = str(p.get('sample_procedures') or p.get('wvi_sample_procedures') or '').strip()
        verif_proc = str(p.get('verification_procedures') or p.get('wvi_verification_procedures') or '').strip()
        unload_proc = str(p.get('unloading_instructions') or p.get('wvi_unloading_instructions') or '').strip()
        hub_managed = 'Yes' if (p.get('is_user_modified') == 1 or p.get('is_user_modified') is True) else 'No'
        last_mod = str(p.get('last_modified_date') or '').strip()

        row_data = [
            prof_num, gen, status_val, exp_date, waste_name, voc_str,
            win_code, epa_id, lab_num, haz, rcra, comments,
            c_type, phys_state, ph_range, fp, color,
            cyanide, sulfide, free_liq, ldr_req, ldr_opt_str,
            state_code, fed_code, dot,
            recipe, handling, special_inst,
            sample_proc, verif_proc, unload_proc,
            hub_managed, last_mod
        ]

        ws.append(row_data)
        ws.row_dimensions[row_idx].height = 20

        is_even = (row_idx % 2 == 0)
        for col_idx in range(1, len(headers) + 1):
            c = ws.cell(row=row_idx, column=col_idx)
            c.font = bold_data_font if col_idx in [1, 3, 7] else data_font
            c.border = data_border
            if is_even:
                c.fill = alt_fill

            if col_idx in [1, 3, 4, 6, 7, 8, 9, 10, 11, 13, 14, 18, 19, 20, 21, 22, 32]:
                c.alignment = align_center
            else:
                c.alignment = align_left

    # Auto-adjust column widths
    for col in ws.columns:
        col_letter = get_column_letter(col[0].column)
        max_len = 0
        for cell in col[:200]:  # sample top 200 rows for fast width calculation
            val_str = str(cell.value or '')
            if len(val_str) > max_len:
                max_len = len(val_str)
        ws.column_dimensions[col_letter].width = max(max_len + 3, 12)

    # Freeze header row
    ws.freeze_panes = 'A2'
    ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{len(rows) + 1}"

    output = BytesIO()
    wb.save(output)
    output.seek(0)
    return output
