"""
drum_tagging_rules.py

Deterministic Rule Engine for Drum Auto-Coding & Secondary Receiving Report.
Clean Harbors Buttonwillow (BL) Facility Operational Tagging System.
"""

from typing import Dict, Any, Optional, List, Tuple
import re

# Canonical mapping for manual overrides and UI quick-select dropdowns
RECIPE_OVERRIDE_OPTIONS: Dict[str, Dict[str, str]] = {
    'D': {
        'tag_code': 'D',
        'process_description': 'Direct Land Haz',
        'storage_directive': 'Unit 31 Direct Landfill',
        'operational_group': 'UNIT_31_LANDFILL'
    },
    'Direct Land NH': {
        'tag_code': 'D',
        'process_description': 'Direct Land NH',
        'storage_directive': 'Unit 31 Direct Landfill',
        'operational_group': 'UNIT_31_LANDFILL'
    },
    'A': {
        'tag_code': 'A',
        'process_description': 'DirectLandAsbes',
        'storage_directive': 'Unit 31 Asbestos Direct Landfill',
        'operational_group': 'UNIT_31_LANDFILL'
    },
    'DX': {
        'tag_code': 'DX',
        'process_description': 'Stabsolids14',
        'storage_directive': 'Unit 31 Direct Landfill (Special)',
        'operational_group': 'UNIT_31_LANDFILL'
    },
    'CT': {
        'tag_code': 'CT',
        'process_description': 'Stabsolids6',
        'storage_directive': 'Treatment & Storage in Form (CA LDR)',
        'operational_group': 'STU_TREATMENT'
    },
    'S': {
        'tag_code': 'S',
        'process_description': 'Solidify Normal',
        'storage_directive': 'Solidification Pit / STU',
        'operational_group': 'STU_TREATMENT'
    },
    'SX': {
        'tag_code': 'SX',
        'process_description': 'Stabsolids8',
        'storage_directive': 'Special Solidification (STU Standalone)',
        'operational_group': 'STU_TREATMENT'
    },
    'T': {
        'tag_code': 'T',
        'process_description': 'Stabsolids1',
        'storage_directive': 'Standard Stabilization (Storage in Form)',
        'operational_group': 'STU_TREATMENT'
    },
    'TL': {
        'tag_code': 'TL',
        'process_description': 'Stabsolids3',
        'storage_directive': 'Liquid/Sludge Stabilization (Storage in Form)',
        'operational_group': 'STU_TREATMENT'
    },
    'TA': {
        'tag_code': 'TA',
        'process_description': 'Stabsolids5',
        'storage_directive': 'AREA 4 (Acid Storage)',
        'operational_group': 'AREA_4_ACID'
    },
    'TLA': {
        'tag_code': 'TLA',
        'process_description': 'Stabsolids5',
        'storage_directive': 'AREA 4 (Acid Storage)',
        'operational_group': 'AREA_4_ACID'
    },
    'TF': {
        'tag_code': 'TF',
        'process_description': 'Stabsolids2',
        'storage_directive': 'Ferrous Sulfate Treatment (Storage in Form)',
        'operational_group': 'STU_TREATMENT'
    },
    'TX': {
        'tag_code': 'TX',
        'process_description': 'Stabsolids9',
        'storage_directive': 'Special Recipe Storage in Form',
        'operational_group': 'STU_TREATMENT'
    },
    'TLX': {
        'tag_code': 'TLX',
        'process_description': 'Stabsolids9',
        'storage_directive': 'Special Recipe Storage in Form',
        'operational_group': 'STU_TREATMENT'
    },
    'E': {
        'tag_code': 'E',
        'process_description': 'Stabsolids11',
        'storage_directive': 'Standard Micro-Encapsulation',
        'operational_group': 'STU_TREATMENT'
    },
    'EX': {
        'tag_code': 'EX',
        'process_description': 'Stabsolids12',
        'storage_directive': 'Bulk Encapsulation Bay',
        'operational_group': 'STU_TREATMENT'
    },
    '13': {
        'tag_code': '13',
        'process_description': 'Stabsolids13',
        'storage_directive': 'Transfer Dock (Offsite to Grassy Mountain)',
        'operational_group': 'QUARANTINE_OFFSITE'
    },
    'H': {
        'tag_code': 'H',
        'process_description': 'Stabsolids15',
        'storage_directive': 'Quarantine Hold Area (Hold Drum)',
        'operational_group': 'QUARANTINE_OFFSITE'
    },
    'R': {
        'tag_code': 'R',
        'process_description': 'Stabsolids15',
        'storage_directive': 'Area-3 (Flammables / Rejects)',
        'operational_group': 'QUARANTINE_OFFSITE'
    },
    'Stabsolids7': {
        'tag_code': '',
        'process_description': 'Stabsolids7',
        'storage_directive': 'Administrative / Ghost Inventory',
        'operational_group': 'ADMIN'
    }
}

_TAG_TO_VPI_PROCESS_MAP: Dict[str, str] = {
    'D': 'DIRECT LAND HAZ',
    'A': 'DIRECTLANDASBES',
    'DX': 'STABSOLIDS 14',
    'CT': 'STABSOLIDS 6',
    'S': 'SOLIDIFY NORMAL',
    'SX': 'STABSOLIDS 8',
    'T': 'STABSOLIDS 1',
    'TF': 'STABSOLIDS 2',
    'TL': 'STABSOLIDS 3',
    'TA': 'STABSOLIDS 5',
    'TLA': 'STABSOLIDS 5',
    'TX': 'STABSOLIDS 9',
    'TLX': 'STABSOLIDS 9',
    'E': 'STABSOLIDS 11',
    'EX': 'STABSOLIDS 12',
    '13': 'STABSOLIDS 13',
    'H': 'STABSOLIDS 15',
    'R': 'STABSOLIDS 15',
}


def tag_code_to_vpi_process_type(tag_code: Any, fallback_desc: Any = '') -> str:
    """Map an operational drum tag code / process description to its canonical uppercase WIN VPI process_type."""
    tag_u = str(tag_code or '').strip().upper()
    desc_u = ' '.join(str(fallback_desc or '').strip().upper().split())

    if tag_u == 'D':
        if 'NH' in desc_u or 'NON-HAZ' in desc_u or 'NONHAZ' in desc_u:
            return 'DIRECT LAND NH'
        return 'DIRECT LAND HAZ'

    if tag_u in _TAG_TO_VPI_PROCESS_MAP:
        return _TAG_TO_VPI_PROCESS_MAP[tag_u]

    # Fallback by description normalization (e.g. 'Stabsolids1' -> 'STABSOLIDS 1', 'Direct Land NH' -> 'DIRECT LAND NH')
    if desc_u:
        compact = re.sub(r'[\s_-]+', '', desc_u)
        m_stab = re.match(r'^STABSOLIDS?(\d+)$', compact)
        if m_stab:
            return f"STABSOLIDS {m_stab.group(1)}"
        if compact == 'DIRECTLANDNH':
            return 'DIRECT LAND NH'
        if compact == 'DIRECTLANDHAZ':
            return 'DIRECT LAND HAZ'
        if compact in ('DIRECTLANDASBES', 'DIRECTLANDASBESTOS', 'ASBESTOS'):
            return 'DIRECTLANDASBES'
        if compact == 'SOLIDIFYNORMAL':
            return 'SOLIDIFY NORMAL'
    return ''


def tag_code_for_unsampled_drum(profile: Optional[Dict[str, Any]] = None,
                                wvi: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
    """Return deterministic auto-tag metadata for non-sampled (visual-only) drums such as Asbestos or Direct Land."""
    prof = profile or {}
    wvi_d = wvi or {}
    win_code = str(prof.get('win_code') or prof.get('wcc') or '').strip().upper()
    desc = ' '.join([
        str(prof.get('waste_description') or ''),
        str(wvi_d.get('waste_name') or ''),
        str(prof.get('special_handling') or ''),
        str(wvi_d.get('handling_instruction') or ''),
    ]).upper()
    if win_code in ('CNIA', 'CNIF', 'ASB', 'ASBESTOS') or 'ASBESTOS' in desc or 'FRIABLE' in desc:
        return {
            'tag_code': 'A',
            'process_description': 'DirectLandAsbes',
            'vpi_process_type': 'DIRECTLANDASBES',
        }
    if win_code in ('D80L', 'D80N', 'DLNH', 'LLFNH') or 'NON-HAZ' in desc or 'NON HAZ' in desc:
        return {
            'tag_code': 'D',
            'process_description': 'Direct Land NH',
            'vpi_process_type': 'DIRECT LAND NH',
        }
    if win_code in ('D80', 'DL', 'DLHZ', 'LLF', 'LLFH', 'CBPD', 'CNON', 'NORM'):
        return {
            'tag_code': 'D',
            'process_description': 'Direct Land Haz',
            'vpi_process_type': 'DIRECT LAND HAZ',
        }
    return {
        'tag_code': 'D',
        'process_description': 'Direct Land Haz',
        'vpi_process_type': 'DIRECT LAND HAZ',
    }


def _parse_ph(val: Any) -> Optional[float]:
    """Parse pH string or numeric value into float, ignoring non-numeric labels."""
    if val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip()
    if not s or s.upper() in ('N/A', 'NA', 'VISUAL', 'NONE', '-'):
        return None
    # Extract first decimal or integer occurrence
    m = re.search(r'[-+]?\d*\.?\d+', s)
    if m:
        try:
            return float(m.group(0))
        except ValueError:
            return None
    return None


def _parse_bool_flag(val: Any) -> bool:
    """Parse various truthy representations into boolean."""
    if isinstance(val, bool):
        return val
    if val is None:
        return False
    s = str(val).strip().upper()
    return s in ('1', 'TRUE', 'YES', 'Y', 'POSITIVE', 'POS', 'FAIL', '>0%', '> 0%')


def _parse_flashpoint(val: Any) -> Tuple[Optional[float], bool]:
    """
    Returns (numeric_value_or_none, is_sub_140_fail).
    Flashpoint < 140 F is an ignitability characteristic failure (D001).
    """
    if val is None:
        return (None, False)
    if isinstance(val, (int, float)):
        num = float(val)
        return (num, num < 140.0)
    s = str(val).strip().upper()
    if '<140' in s or '< 140' in s:
        return (139.0, True)
    if '>140' in s or '> 140' in s:
        return (141.0, False)
    # Strip RCRA waste codes like D001/NON-D001 so 'NO D001' doesn't parse as 1.0 F
    s_clean = re.sub(r'\bD00[1-9]\b', '', s)
    m = re.search(r'\d+(?:\.\d+)?', s_clean)
    if m:
        try:
            num = float(m.group(0))
            return (num, num < 140.0)
        except ValueError:
            pass
    return (None, False)


def _contains_any(haystack: str, needles: List[str]) -> bool:
    """Check case-insensitive substring match of any keyword in text."""
    h = haystack.upper()
    return any(n.upper() in h for n in needles)


def evaluate_drum_coding(
    drum: Dict[str, Any],
    profile: Optional[Dict[str, Any]] = None,
    wvi: Optional[Dict[str, Any]] = None,
    cp1_stamp: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """
    Evaluates drum lab data, profile parameters, State Waste Codes, and WCC codes
    against Clean Harbors Buttonwillow tagging rules.
    """
    p = profile or {}
    w = wvi or {}
    s = cp1_stamp or {}

    # 1. Normalize Waste Classification Code (WCC / WIN Code)
    wcc = str(
        drum.get('wcc') or
        drum.get('waste_code') or
        drum.get('win_code') or
        s.get('final_code') or
        p.get('win_code') or
        ''
    ).strip().upper()

    # 2. State Waste Code
    state_code = str(
        drum.get('state_waste_code') or
        drum.get('state_code') or
        w.get('state_waste_codes') or
        p.get('state_waste_codes') or
        ''
    ).strip()

    # 3. Concatenate contextual text for keyword hunting
    notes_parts = [
        str(drum.get('notes') or ''),
        str(drum.get('status_or_notes') or ''),
        str(drum.get('tests_required') or ''),
        str(p.get('waste_description') or ''),
        str(w.get('treatment_information') or ''),
        str(w.get('handling_instruction') or ''),
        str(w.get('notes_revisions') or ''),
        str(w.get('physical_description') or ''),
        str(s.get('screening_comments') or ''),
        str(s.get('custody_notes') or ''),
        str(s.get('texture') or '')
    ]
    context_text = ' '.join(notes_parts).upper()
    waste_desc_context = ' '.join([
        str(drum.get('notes') or ''),
        str(drum.get('status_or_notes') or ''),
        str(p.get('waste_description') or ''),
        str(w.get('waste_name') or ''),
        str(w.get('physical_description') or ''),
        str(w.get('handling_instruction') or ''),
        str(s.get('screening_comments') or ''),
        str(s.get('custody_notes') or ''),
    ]).upper()

    # 4. Analytical Parsing
    ph_raw = drum.get('ph') if drum.get('ph') is not None else (drum.get('ph_result') or s.get('ph_value'))
    ph = _parse_ph(ph_raw)

    # Free liquids detection
    raw_liq = drum.get('has_free_liquids')
    if raw_liq is None:
        raw_liq = drum.get('is_liquid')
    if raw_liq is None and s.get('free_liquids'):
        raw_liq = (str(s.get('free_liquids')).strip().upper() == 'YES')
    if raw_liq is None and drum.get('physical_form'):
        form_str = str(drum.get('physical_form')).strip().upper()
        raw_liq = ('LIQUID' in form_str or 'SLUDGE' in form_str)
    has_free_liquids = _parse_bool_flag(raw_liq)
    if 'UNEXPECTED LIQUID' in context_text or 'FREE LIQUIDS: YES' in context_text:
        has_free_liquids = True

    # Flashpoint
    raw_fp = drum.get('flashpoint_f') or drum.get('flashpoint') or s.get('ign_res')
    _, flash_fail = _parse_flashpoint(raw_fp)
    if 'FLASH <140' in context_text or 'FLASH < 140' in context_text:
        flash_fail = True

    # Sulfides & Cyanides
    sulfide_pos = _parse_bool_flag(drum.get('sulfide_positive') or drum.get('sulfide')) or ('SULFIDE POSITIVE' in context_text)
    cyanide_pos = _parse_bool_flag(drum.get('cyanide_positive') or drum.get('cyanide')) or ('CYANIDE POSITIVE' in context_text)

    # VOC
    voc_val = drum.get('voc_ppm') if drum.get('voc_ppm') is not None else drum.get('voc_result')
    try:
        voc_num = float(voc_val) if voc_val not in (None, '', 'N/A') else None
    except (ValueError, TypeError):
        voc_num = None
    voc_exceeded = _parse_bool_flag(drum.get('voc_exceeded')) or (voc_num is not None and voc_num > 500.0) or ('VOC FAIL' in context_text)

    # Hexavalent Chrome
    raw_cr6 = drum.get('hex_chrome_ppm')
    try:
        cr6_num = float(raw_cr6) if raw_cr6 not in (None, '') else None
    except (ValueError, TypeError):
        cr6_num = None

    # Container / Oversize
    cont_type = str(drum.get('container_type') or s.get('cont_type') or '').strip().upper()
    is_oversize = (
        _parse_bool_flag(drum.get('is_oversize'))
        or cont_type in ('CYB', 'RO', 'BLK', 'OVERSIZE')
        or _contains_any(context_text, ['BULK', 'OVERSIZE', 'STRUCTURAL'])
        or bool(re.search(r'\bPIPES?\b', context_text))
    )

    # Offsite GM / Dummy
    is_offsite_gm = _parse_bool_flag(drum.get('is_offsite_gm')) or _contains_any(context_text, ['GRASSY MOUNTAIN', 'HOC > 1000', 'HOC >1000', 'SHIP TO GM'])
    is_dummy = _parse_bool_flag(drum.get('is_dummy')) or _contains_any(context_text, ['GHOST DRUM', 'DUMMY CODE']) or str(drum.get('status') or '').upper() == 'GHOST'

    # State waste code helper (anchor 591/571/613 to state_code tokens, and exclude WVI treatment_information from FLY ASH)
    has_ca_ldr = (
        bool(re.search(r'\b(591|571|613)\b', state_code))
        or _contains_any(waste_desc_context, ['BAGHOUSE', 'FLY ASH', 'AUTOSHREDDER'])
    )

    # Warnings accumulator
    warnings: List[str] = []
    has_discrepancy_warning = False

    # Check for Alkaline Corrosive (pH >= 12.5)
    is_alkaline_corrosive = (ph is not None and ph >= 12.5)
    if is_alkaline_corrosive:
        warnings.append("⚠️ D002 Alkaline Corrosive (pH >= 12.5): Keep isolated from Area 4 acids; verify profile pH range.")
        has_discrepancy_warning = True

    # -------------------------------------------------------------------------
    # PRIORITY 0: HOLD / REJECT / OFF-SPEC
    # -------------------------------------------------------------------------
    explicit_reject = (
        str(drum.get('status') or '').upper() in ('REJECT', 'REJECTED')
        or (
            bool(re.search(r'\b(?:REJECT\s+DRUM|REJECTED\s+DRUM|DO\s+NOT\s+ACCEPT|RETURN\s+TO\s+GENERATOR)\b', context_text))
            or (bool(re.search(r'\bREJECT\b', context_text)) and not re.search(r'PLASTIC\s+REJECT|DO\s+NOT\s+REJECT|NO\s+REJECT', context_text))
        )
    )
    is_explicit_hold = (
        _contains_any(context_text, ['[EXCEPTION: HOLD DRUM]', 'HOLD DRUM'])
        or explicit_reject
        or str(drum.get('status') or '').upper() in ('HOLD', 'REJECT', 'REJECTED')
    )
    is_wet_asbestos = (wcc == 'CNIA' or 'ASBESTOS' in context_text) and has_free_liquids
    is_encap_violation = (wcc == 'CCSM') and (has_free_liquids or (ph is not None and ph <= 2.0))

    if is_explicit_hold or flash_fail or sulfide_pos or cyanide_pos or voc_exceeded or is_wet_asbestos or is_encap_violation:
        tag = 'R' if explicit_reject else 'H'
        hold_reasons = []
        if is_explicit_hold: hold_reasons.append("Chemist/Workbench Hold Exception")
        if flash_fail: hold_reasons.append("Flashpoint <140°F (D001 Ignitable Fail)")
        if sulfide_pos: hold_reasons.append("Sulfide Positive")
        if cyanide_pos: hold_reasons.append("Cyanide Positive")
        if voc_exceeded: hold_reasons.append(f"VOC Reading {voc_num or '>500'} ppm Exceeds Permit")
        if is_wet_asbestos: hold_reasons.append("Asbestos (CNIA) contains illegal free liquids")
        if is_encap_violation: hold_reasons.append("Micro-encapsulation (CCSM) has illegal free liquids or pH <= 2.0")

        storage_dir = 'Area-3 (Flammables / Rejects)' if (explicit_reject or flash_fail) else 'Quarantine Hold Area'
        return {
            'tag_code': tag,
            'process_description': 'Stabsolids15',
            'storage_directive': storage_dir,
            'operational_group': 'QUARANTINE_OFFSITE',
            'rule_id': 'RULE-00-HOLD-REJECT',
            'rule_explanation': f"Hold/Reject triggered: {'; '.join(hold_reasons)}",
            'is_hold': True,
            'is_acid': False,
            'is_alkaline_corrosive': is_alkaline_corrosive,
            'is_liquid': has_free_liquids,
            'requires_special_recipe': False,
            'has_discrepancy_warning': True,
            'warnings': warnings + [f"🚨 Quarantined under Stabsolids15: {'; '.join(hold_reasons)}"]
        }

    # -------------------------------------------------------------------------
    # PRIORITY 0.5: DUMMY / ADMINISTRATIVE GHOST DRUMS
    # -------------------------------------------------------------------------
    if is_dummy:
        return {
            'tag_code': '',
            'process_description': 'Stabsolids7',
            'storage_directive': 'Administrative / Ghost Inventory',
            'operational_group': 'ADMIN',
            'rule_id': 'RULE-14-DUMMY-ADMIN',
            'rule_explanation': 'Dummy code for administrative or ghost inventory.',
            'is_hold': False,
            'is_acid': False,
            'is_alkaline_corrosive': False,
            'is_liquid': False,
            'requires_special_recipe': False,
            'has_discrepancy_warning': False,
            'warnings': []
        }

    # -------------------------------------------------------------------------
    # PRIORITY 1: OFFSITE TRANSFER TO GRASSY MOUNTAIN (GM)
    # -------------------------------------------------------------------------
    if is_offsite_gm:
        return {
            'tag_code': '13',
            'process_description': 'Stabsolids13',
            'storage_directive': 'Transfer Dock (Grassy Mountain)',
            'operational_group': 'QUARANTINE_OFFSITE',
            'rule_id': 'RULE-01-OFFSITE-GM',
            'rule_explanation': 'Drums cannot be treated at BL (Permit limits, CA restriction, or HOC > 1,000 ppm); stage for Grassy Mountain transfer.',
            'is_hold': False,
            'is_acid': False,
            'is_alkaline_corrosive': is_alkaline_corrosive,
            'is_liquid': has_free_liquids,
            'requires_special_recipe': False,
            'has_discrepancy_warning': has_discrepancy_warning,
            'warnings': warnings
        }

    # -------------------------------------------------------------------------
    # PRIORITY 2: ASBESTOS WASTE (CNIA)
    # -------------------------------------------------------------------------
    if wcc == 'CNIA' or 'ASBESTOS' in context_text:
        return {
            'tag_code': 'A',
            'process_description': 'DirectLandAsbes',
            'storage_directive': 'Unit 31 Asbestos Direct Landfill',
            'operational_group': 'UNIT_31_LANDFILL',
            'rule_id': 'RULE-02-ASBESTOS',
            'rule_explanation': 'Asbestos containing waste (CNIA) with no free liquids for direct landfill disposal.',
            'is_hold': False,
            'is_acid': False,
            'is_alkaline_corrosive': is_alkaline_corrosive,
            'is_liquid': False,
            'requires_special_recipe': False,
            'has_discrepancy_warning': has_discrepancy_warning,
            'warnings': warnings
        }

    # -------------------------------------------------------------------------
    # PRIORITY 3: CALIFORNIA LDR RESTRICTED WASTE (591, 571, 613)
    # -------------------------------------------------------------------------
    if has_ca_ldr:
        matched_code = '591/571/613'
        for c in ('591', '571', '613'):
            if re.search(rf'\b{c}\b', state_code) or c in waste_desc_context:
                matched_code = c
                break
        if has_free_liquids:
            warnings.append(f"⚠️ CA LDR restricted waste ({matched_code}) contains free liquids. Verify treatment recipe.")
            has_discrepancy_warning = True

        return {
            'tag_code': 'CT',
            'process_description': 'Stabsolids6',
            'storage_directive': 'Treatment & Storage in Form (CA LDR)',
            'operational_group': 'STU_TREATMENT',
            'rule_id': 'RULE-03-CA-LDR',
            'rule_explanation': f"California LDR restricted waste (State Code {matched_code}: baghouse/fly ash/autoshredder) requiring treatment and storage in form.",
            'is_hold': False,
            'is_acid': False,
            'is_alkaline_corrosive': is_alkaline_corrosive,
            'is_liquid': has_free_liquids,
            'requires_special_recipe': True,
            'has_discrepancy_warning': has_discrepancy_warning,
            'warnings': warnings
        }

    # -------------------------------------------------------------------------
    # PRIORITY 4: SPECIAL LANDFILL HANDLING (DX)
    # -------------------------------------------------------------------------
    is_direct_wcc = wcc in ('CBP', 'CNO', 'CBPR', 'D80L', 'D23')
    is_dx_special = _contains_any(context_text, ['FOREIGN SOIL', 'USDA', 'CLEAN SOIL', 'QUICKLIME', 'QUICK LIME'])
    if is_direct_wcc and is_dx_special and not has_free_liquids:
        return {
            'tag_code': 'DX',
            'process_description': 'Stabsolids14',
            'storage_directive': 'Unit 31 Direct Landfill (Special)',
            'operational_group': 'UNIT_31_LANDFILL',
            'rule_id': 'RULE-04-DIRECT-SPECIAL',
            'rule_explanation': 'Direct landfill waste requiring special handling protocols (foreign soil, clean soil only, quicklime).',
            'is_hold': False,
            'is_acid': False,
            'is_alkaline_corrosive': is_alkaline_corrosive,
            'is_liquid': False,
            'requires_special_recipe': False,
            'has_discrepancy_warning': has_discrepancy_warning,
            'warnings': warnings
        }

    # -------------------------------------------------------------------------
    # PRIORITY 5: DIRECT LANDFILL HAZARDOUS / NON-HAZARDOUS (D)
    # -------------------------------------------------------------------------
    if is_direct_wcc:
        if not has_free_liquids:
            proc = 'Direct Land NH' if wcc == 'CNO' else 'Direct Land Haz'
            return {
                'tag_code': 'D',
                'process_description': proc,
                'storage_directive': 'Unit 31 Direct Landfill',
                'operational_group': 'UNIT_31_LANDFILL',
                'rule_id': 'RULE-05-DIRECT-LAND',
                'rule_explanation': f"{proc} suitable for direct landfill without treatment ({wcc}).",
                'is_hold': False,
                'is_acid': False,
                'is_alkaline_corrosive': is_alkaline_corrosive,
                'is_liquid': False,
                'requires_special_recipe': False,
                'has_discrepancy_warning': has_discrepancy_warning,
                'warnings': warnings
            }
        else:
            # Free liquids on dry solid WCC -> flag discrepancy and fall through to Solidification
            warnings.append(f"⚠️ Free liquids detected on nominal solid WCC ({wcc}). Verify if WCC amendment or CP-1 discrepancy is required.")
            has_discrepancy_warning = True

    # -------------------------------------------------------------------------
    # PRIORITY 6: ENCAPSULATION (CCSM)
    # -------------------------------------------------------------------------
    if wcc == 'CCSM':
        if is_oversize:
            return {
                'tag_code': 'EX',
                'process_description': 'Stabsolids12',
                'storage_directive': 'Bulk Encapsulation Bay',
                'operational_group': 'STU_TREATMENT',
                'rule_id': 'RULE-06A-ENCAP-BULK',
                'rule_explanation': 'Bulk encapsulation for large/oversize solid items unable to pass through STU.',
                'is_hold': False,
                'is_acid': False,
                'is_alkaline_corrosive': is_alkaline_corrosive,
                'is_liquid': False,
                'requires_special_recipe': True,
                'has_discrepancy_warning': has_discrepancy_warning,
                'warnings': warnings
            }
        else:
            return {
                'tag_code': 'E',
                'process_description': 'Stabsolids11',
                'storage_directive': 'Standard Micro-Encapsulation',
                'operational_group': 'STU_TREATMENT',
                'rule_id': 'RULE-06B-ENCAP-MICRO',
                'rule_explanation': 'Standard container micro-encapsulation treatment.',
                'is_hold': False,
                'is_acid': False,
                'is_alkaline_corrosive': is_alkaline_corrosive,
                'is_liquid': False,
                'requires_special_recipe': True,
                'has_discrepancy_warning': has_discrepancy_warning,
                'warnings': warnings
            }

    # -------------------------------------------------------------------------
    # PRIORITY 7 & 8: SOLIDIFICATION STREAMS (SX & S)
    # -------------------------------------------------------------------------
    is_solidify_wcc = wcc in ('CBPS', 'CNOS', 'CBPRS') or has_free_liquids
    if is_solidify_wcc and (wcc in ('CBPS', 'CNOS', 'CBPRS') or wcc in ('CBP', 'CNO', 'CBPR', 'D80L', 'D23')):
        is_sx = _contains_any(context_text, ['HIGH HEAT', 'ODOR', 'STANDALONE', 'SPECIAL SOLIDIFICATION', 'STU BY THEMSELVES'])
        if is_sx:
            return {
                'tag_code': 'SX',
                'process_description': 'Stabsolids8',
                'storage_directive': 'Special Solidification (STU Standalone)',
                'operational_group': 'STU_TREATMENT',
                'rule_id': 'RULE-07-SOLID-SPECIAL',
                'rule_explanation': 'Special solidification recipe or handling (high-heat/odor/standalone STU run).',
                'is_hold': False,
                'is_acid': False,
                'is_alkaline_corrosive': is_alkaline_corrosive,
                'is_liquid': True,
                'requires_special_recipe': True,
                'has_discrepancy_warning': has_discrepancy_warning,
                'warnings': warnings
            }
        else:
            return {
                'tag_code': 'S',
                'process_description': 'Solidify Normal',
                'storage_directive': 'Solidification Pit / STU',
                'operational_group': 'STU_TREATMENT',
                'rule_id': 'RULE-08-SOLID-NORMAL',
                'rule_explanation': 'Standard solidification recipe for streams with free liquids meeting LDR standards.',
                'is_hold': False,
                'is_acid': False,
                'is_alkaline_corrosive': is_alkaline_corrosive,
                'is_liquid': True,
                'requires_special_recipe': False,
                'has_discrepancy_warning': has_discrepancy_warning,
                'warnings': warnings
            }

    # -------------------------------------------------------------------------
    # PRIORITY 9: ACIDIC RCRA WASTE (pH <= 2.0)
    # -------------------------------------------------------------------------
    is_stab_stream = wcc in ('CCS', 'CCSF', 'CCSS', 'LFBG', 'LFBR') or not wcc or wcc.startswith('CC')
    if is_stab_stream and (ph is not None and ph <= 2.0):
        is_acid_liq = has_free_liquids or wcc == 'CCSS'
        tag = 'TLA' if is_acid_liq else 'TA'
        return {
            'tag_code': tag,
            'process_description': 'Stabsolids5',
            'storage_directive': 'AREA 4 (Acid Storage)',
            'operational_group': 'AREA_4_ACID',
            'rule_id': 'RULE-09-ACID-RCRA',
            'rule_explanation': f"Acidic RCRA corrosive waste (pH {ph} <= 2.0); must store in Area 4 in form.",
            'is_hold': False,
            'is_acid': True,
            'is_alkaline_corrosive': False,
            'is_liquid': is_acid_liq,
            'requires_special_recipe': True,
            'has_discrepancy_warning': has_discrepancy_warning,
            'warnings': warnings
        }

    # -------------------------------------------------------------------------
    # PRIORITY 10: HEX CHROME / FERROUS SULFATE TREATMENT (TF)
    # -------------------------------------------------------------------------
    is_hex_chrome = (cr6_num is not None and cr6_num >= 5.0) or _contains_any(context_text, ['HEX CHROME', 'HEXAVALENT CHROMIUM', 'CR+6', 'CR6+'])
    is_ferrous = _contains_any(context_text, ['FERROUS', 'FESO4', 'FERROUS SULFATE']) or (
        'TSP' in context_text and 'METAL MAG' not in context_text and 'ORGANOCLAY' not in context_text
    )
    if is_stab_stream and (is_hex_chrome or is_ferrous):
        return {
            'tag_code': 'TF',
            'process_description': 'Stabsolids2',
            'storage_directive': 'Ferrous Sulfate Treatment (Storage in Form)',
            'operational_group': 'STU_TREATMENT',
            'rule_id': 'RULE-10-HEX-CHROME',
            'rule_explanation': 'RCRA waste requiring treatment and storage in form using ferrous sulfate reduction recipe.',
            'is_hold': False,
            'is_acid': False,
            'is_alkaline_corrosive': is_alkaline_corrosive,
            'is_liquid': has_free_liquids,
            'requires_special_recipe': True,
            'has_discrepancy_warning': has_discrepancy_warning,
            'warnings': warnings
        }

    # -------------------------------------------------------------------------
    # PRIORITY 11: SPECIAL STABILIZATION RECIPE (TX / TLX)
    # -------------------------------------------------------------------------
    is_special_reagent = _contains_any(context_text, [
        'METAL MAG', 'METALMAG', 'ORGANOCLAY', 'ORGANO CLAY',
        'HIGH LKD', 'AKP', 'MULTI-REAGENT'
    ]) or ('TSP' in context_text and 'METAL MAG' in context_text)

    if is_stab_stream and is_special_reagent:
        is_liq = has_free_liquids or wcc == 'CCSS'
        tag = 'TLX' if is_liq else 'TX'
        return {
            'tag_code': tag,
            'process_description': 'Stabsolids9',
            'storage_directive': 'Special Recipe Storage in Form',
            'operational_group': 'STU_TREATMENT',
            'rule_id': 'RULE-11-STAB-SPECIAL',
            'rule_explanation': 'Requires special treatment recipe (Metal Mag, Organoclay, High LKD, or multi-reagents) and storage in form.',
            'is_hold': False,
            'is_acid': False,
            'is_alkaline_corrosive': is_alkaline_corrosive,
            'is_liquid': is_liq,
            'requires_special_recipe': True,
            'has_discrepancy_warning': has_discrepancy_warning,
            'warnings': warnings
        }

    # -------------------------------------------------------------------------
    # PRIORITY 12: RCRA STABILIZATION WITH FREE LIQUIDS / SLUDGES (TL)
    # -------------------------------------------------------------------------
    if is_stab_stream and (has_free_liquids or wcc == 'CCSS'):
        if wcc == 'CCS':
            warnings.append("⚠️ Free liquids detected on nominal solid WCC (CCS). Verify if WCC amendment or CP-1 discrepancy is required.")
            has_discrepancy_warning = True

        return {
            'tag_code': 'TL',
            'process_description': 'Stabsolids3',
            'storage_directive': 'Liquid/Sludge Stabilization (Storage in Form)',
            'operational_group': 'STU_TREATMENT',
            'rule_id': 'RULE-12-STAB-LIQUID',
            'rule_explanation': 'RCRA waste requiring treatment and storage in form; contains free liquids or sludge (pH > 2.0).',
            'is_hold': False,
            'is_acid': False,
            'is_alkaline_corrosive': is_alkaline_corrosive,
            'is_liquid': True,
            'requires_special_recipe': False,
            'has_discrepancy_warning': has_discrepancy_warning,
            'warnings': warnings
        }

    # -------------------------------------------------------------------------
    # PRIORITY 13: STANDARD RCRA STABILIZATION SOLIDS (T)
    # -------------------------------------------------------------------------
    if is_stab_stream and not has_free_liquids:
        return {
            'tag_code': 'T',
            'process_description': 'Stabsolids1',
            'storage_directive': 'Standard Stabilization (Storage in Form)',
            'operational_group': 'STU_TREATMENT',
            'rule_id': 'RULE-13-STAB-SOLID',
            'rule_explanation': 'Requires standard stabilization recipe and storage in form; no free liquids, hex chrome < 5 ppm.',
            'is_hold': False,
            'is_acid': False,
            'is_alkaline_corrosive': is_alkaline_corrosive,
            'is_liquid': False,
            'requires_special_recipe': False,
            'has_discrepancy_warning': has_discrepancy_warning,
            'warnings': warnings
        }

    # -------------------------------------------------------------------------
    # PRIORITY 14: DUMMY / ADMINISTRATIVE
    # -------------------------------------------------------------------------
    if is_dummy:
        return {
            'tag_code': '',
            'process_description': 'Stabsolids7',
            'storage_directive': 'Administrative / Ghost Inventory',
            'operational_group': 'ADMIN',
            'rule_id': 'RULE-14-DUMMY-ADMIN',
            'rule_explanation': 'Dummy code for administrative or ghost inventory.',
            'is_hold': False,
            'is_acid': False,
            'is_alkaline_corrosive': is_alkaline_corrosive,
            'is_liquid': False,
            'requires_special_recipe': False,
            'has_discrepancy_warning': has_discrepancy_warning,
            'warnings': warnings
        }

    # Fallback default
    if has_free_liquids:
        tag, proc = 'S', 'Solidify Normal'
        group = 'STU_TREATMENT'
        dir_text = 'Solidification Pit / STU'
    else:
        tag, proc = 'D', 'Direct Land Haz'
        group = 'UNIT_31_LANDFILL'
        dir_text = 'Unit 31 Direct Landfill'

    return {
        'tag_code': tag,
        'process_description': proc,
        'storage_directive': dir_text,
        'operational_group': group,
        'rule_id': 'RULE-DEFAULT-FALLBACK',
        'rule_explanation': f'Default operational routing for unclassified stream ({wcc or "Unknown WCC"}).',
        'is_hold': False,
        'is_acid': False,
        'is_alkaline_corrosive': is_alkaline_corrosive,
        'is_liquid': has_free_liquids,
        'requires_special_recipe': False,
        'has_discrepancy_warning': has_discrepancy_warning,
        'warnings': warnings
    }
