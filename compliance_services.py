"""68BL Facility Compliance, Permit & Tonnage Trend service layer.

Provides:
- 2026 YTD Unit 35 cumulative tonnage vs. 352,100 t annual permit cap + Dec 31 pace forecasts
- Multi-year (2015-2026) historical Unit 35 / facility tonnage comparison from BUTTONWILLOW 2026 Tonnage Report.xlsx
- DTSC Permit 2025/26-HWM-10, Kern County CUP Resolution 2024-273, WAP Rev 8, and SJVAPCD binder metadata & allowlisted PDF resolver
- Live portal compliance watchlist (VOC >= 50 / >= 500 ppmw, 1-in-10 counters, HOLD/REJECT, open gate scale tickets)
- Searchable California / Federal regulatory quick-reference catalog
- Attachment A Permitted vs. Prohibited Waste Code & Unit Checker
"""

import os
import re
import stat
import threading
import time
from collections import defaultdict
from datetime import date, datetime, timedelta

import openpyxl

from email_utils import (
    _classify_wmu_bucket,
    _compute_ticket_tons_and_lbs,
    get_facility_holidays,
)
from tonnage_services import (
    DEFAULT_TONNAGE_REPORT_PATH,
    NON_U35_ROUTING_CODES,
    SPECIAL_EST_TONS,
    _should_skip_default_report_sync,
    get_authoritative_vpi_disposals_by_date,
)

DEFAULT_ANNUAL_CAP_TONS = 352100.0
DEFAULT_Q1_Q3_ACTUAL_TONS = 300142.77
WARN_THRESHOLD_PCT = 0.95

# Lightweight mtime-keyed cache for heavy Excel workbook reads on network drives
_EXCEL_WORKBOOK_CACHE = {}
_EXCEL_STAT_TTL_SECONDS = 120.0
_PERMIT_CATALOG_CACHE = {'data': None, 'ts': 0.0, 'sig': None}
_PERMIT_CATALOG_TTL_SECONDS = 300.0
_WARMUP_LOCK = threading.Lock()
_WARMUP_STARTED = False


def clear_excel_cache():
    """Clear the cached Excel tonnage workbook structures and permit document catalog."""
    _EXCEL_WORKBOOK_CACHE.clear()
    _PERMIT_CATALOG_CACHE['data'] = None
    _PERMIT_CATALOG_CACHE['ts'] = 0.0
    _PERMIT_CATALOG_CACHE['sig'] = None

MONTH_SHEET_KEYS = ['JAN', 'FEB', 'MAR', 'APR', 'MAY', 'JUN', 'JUL', 'AUG', 'SEP', 'OCT', 'NOV', 'DEC']
MONTH_NAME_MAP = {
    'JAN': 1, 'JANUARY': 1,
    'FEB': 2, 'FEBRUARY': 2,
    'MAR': 3, 'MARCH': 3,
    'APR': 4, 'APRIL': 4,
    'MAY': 5,
    'JUN': 6, 'JUNE': 6,
    'JUL': 7, 'JULY': 7,
    'AUG': 8, 'AUGUST': 8,
    'SEP': 9, 'SEPT': 9, 'SEPTEMBER': 9,
    'OCT': 10, 'OCTOBER': 10,
    'NOV': 11, 'NOVEMBER': 11,
    'DEC': 12, 'DECEMBER': 12,
}


# ---------------------------------------------------------------------------
# Facility Permit, Units & Document Binder Catalog (DTSC 2025/26-HWM-10)
# ---------------------------------------------------------------------------

PERMIT_METADATA = {
    'facility_name': 'Clean Harbors Buttonwillow, LLC',
    'facility_code': '68BL',
    'address': '2500 West Lokern Road, Buttonwillow, CA 93206',
    'epa_id': 'CAD 980 675 276',
    'dtsc_permit_no': '2025/26-HWM-10',
    'issue_date': '2026-06-19',
    'effective_date': '2026-07-19',
    'expiration_date': '2036-07-19',
    'five_year_review_date': '2031-06-19',
    'stu_initial_auth_end': '2027-07-19',
    'stu_ext_request_due': '2027-06-19',
    'stu_max_auth_end': '2028-07-19',
    'corrective_action_docket': 'HWCA-FY23/24-003 (Issued 2023-07-18)',
    'closure_cost_estimate_2025': 31760356,
    'post_closure_cost_estimate_2025': 16829534,
    'attachment_a_pages': 73,
    'part_a_date': '2019-08-07',
    'part_b_date': '2022-05-11',
    'cup_authority': 'Kern County CUP No. 4, Map No. 97 (Resolution 2024-273)',
    'annual_u35_cap_tons': DEFAULT_ANNUAL_CAP_TONS,
    'stu_daily_cap_tons': 1600.0,
    'stu_annual_cap_tons': 400000.0,
    'voc_cap_ppmw': 500.0,
    'voc_monitor_threshold_ppmw': 50.0,
    'norm_max_pci_g': 1800.0,
    'pcb_max_ppm': 50.0,
    'annual_report_due': 'March 1 (Annual Report + PE-Certified Annual Inspection Report)',
    'wmu31_regulatory_note': (
        'WMU 31 (Class II / Non-RCRA Surface Impoundments) is regulated by the Regional Water Quality Control Board '
        '(RWQCB) under Waste Discharge Requirements (WDRs) rather than DTSC RCRA Permit Units 1–11 '
        '(Attachment A Part III.1(i) & Table V-1 Note 7). WMU 31 tonnage is tracked separately on facility ledgers '
        'and excluded from the 352,100 t/yr Kern County CUP cap on WMU 35.'
    ),
}


PERMITTED_UNITS = [
    {
        'unit_num': 'Unit 1',
        'code': 'WMU 34',
        'name': 'Waste Management Unit 34 (WMU 34)',
        'activity_type': 'Active Landfill',
        'status': 'ACTIVE',
        'status_badge': 'Active Disposal',
        'capacity_summary': '~360,000 cu yd design (~10,000 cu yd remaining at permit issue)',
        'dimensions': '538 ft L x 550 ft W x 35 ft avg depth; clay + 80-mil HDPE + LCRS/LCDRS',
        'voc_rule': 'Subpart CC exempt Landfill (22 CCR 66264.1082(c)(1)); facility-wide AAMP applies',
        'notes': (
            'Must meet LDR (22 CCR Div 4.5 Ch 18). Daily 6" soil/polymeric cover; no free liquids or bio-degradable sorbents. '
            'Part IV Cond. 9 (restriction on staging treated waste on WMU 34) is under active appeal — staging STU treated put '
            'piles on WMU 34 pending analytical verification remains authorized while on appeal.'
        ),
    },
    {
        'unit_num': 'Unit 2',
        'code': 'WMU 35',
        'name': 'Waste Management Unit 35 (WMU 35)',
        'activity_type': 'Active Landfill',
        'status': 'ACTIVE',
        'status_badge': 'Primary Landfill',
        'capacity_summary': '~10,700,000 cu yd design (~7,000,000 cu yd remaining); CUP Cap 352,100 tons/yr',
        'dimensions': '~90 acres, 85 ft max depth, 9 sequential cells; 80-mil HDPE + LCRS/LCDRS',
        'voc_rule': 'Subpart CC exempt Landfill (22 CCR 66264.1082(c)(1)); Quarterly AAMP VOC/metals monitoring',
        'notes': (
            'Disposal only (no temporary staging/storage of untreated/unverified waste on cell); LDR certified before placement. '
            'Cell 5 CERCLA Restriction (Part II Sec. 6): As of Oct 18, 2022, U.S. EPA rescinded CERCLA off-site waste authorization '
            'for WMU 35 Cell 5.'
        ),
    },
    {
        'unit_num': 'Unit 3',
        'code': 'STU',
        'name': 'Stabilization Treatment Unit (STU)',
        'activity_type': 'Treatment in Miscellaneous Unit',
        'status': 'ACTIVE',
        'status_badge': 'Active Treatment (Sunset 2027)',
        'capacity_summary': '1,600 tons/day · 400,000 tons/yr (Feed 3,000 gal; Surge 1,500 gal; Auger 2,000 gal; Bay 1: 17k gal; Bays 2–4: 10k gal / ~50 cu yd ea)',
        'dimensions': 'Multilevel double-lined stabilization chambers with reagent silos and 4 bulk unloading bays',
        'voc_rule': '< 500 ppmw VOC limit (22 CCR 66264.1083(a)); >= 50 ppmw tested at least every 10 batches',
        'notes': (
            '1-YR OPERATING SUNSET (Part IV Unit 3 Cond. 23): Authorized through July 19, 2027 (+1 yr max to July 19, 2028 only if '
            'Kern County TTB construction permits are submitted & extension requested >=30 days prior by June 19, 2027), then closure required. '
            'Prohibits pH < 1 waste (and pH < 3 free liquids in bulk Bays 1–4); RCRA > 10% organics must arrive in containers or vacuum trucks; '
            'suspend lifting operations when wind > 22 mph.'
        ),
    },
    {
        'unit_num': 'Unit 4',
        'code': 'DHSA',
        'name': 'Drum Handling and Storage Area (DHSA)',
        'activity_type': 'Container Storage',
        'status': 'ACTIVE',
        'status_badge': 'Active Storage',
        'capacity_summary': '1,670 x 55-gal drums (91,850 gal total unit cap) — SA 1–2: 432 drums ea (23,760 gal); SA 3–4: 96 ea (5,280 gal); SA 5–6: 240 ea (13,200 gal); Overflow/Repack: 88 ea (4,840 gal); Staging Dock: 104 (5,720 gal)',
        'dimensions': 'Covered pad with 6 segregated secondary containment bays + Incoming Classification & Staging Dock',
        'voc_rule': '< 500 ppmw VOC limit; >= 50 ppmw tested every 10 batches; annual VOC determination review',
        'notes': (
            'Max 1-year storage (22 CCR 66268.50). Incoming Waste Classification Area requires secondary containment pallets '
            '(max 2-high stacking, 24" min aisle space). Containers must stay closed except adding/removing/inspecting.'
        ),
    },
    {
        'unit_num': 'Unit 5',
        'code': 'DWTS',
        'name': 'Dirty Water Tank System (DWTS)',
        'activity_type': 'Storage in Tanks',
        'status': 'ACTIVE',
        'status_badge': 'Active Tank System',
        'capacity_summary': '30,000 gallons total (T-01-03: 10,000 gal; T-01-01: 20,000 gal)',
        'dimensions': 'Two 12 ft x 12 ft cone-bottomed API 620 carbon steel tanks; 18" concrete secondary containment',
        'voc_rule': '< 500 ppmw VOC limit; >= 50 ppmw tested every 10 batches; API/PE tank assessments (<= 5 yrs)',
        'notes': 'Restricted to washout water/stormwater/liquids (F001-F005, F007-F009, F011-F012, K008/K015/K143/K144, P/U, CA 121-141/792).',
    },
    {
        'unit_num': 'Unit 6',
        'code': 'TWS',
        'name': 'Truck Wash Station (TWS)',
        'activity_type': 'Storage in Tank',
        'status': 'ACTIVE',
        'status_badge': 'Active Wash Bay',
        'capacity_summary': '17,000 gallons liquid sump capacity (Tank T-01-08)',
        'dimensions': 'Epoxy-coated concrete sloped open bay with 80 ft x 8 ft island, hard-piped to DWTS T-01-03',
        'voc_rule': '< 500 ppmw VOC limit; >= 50 ppmw tested every 10 batches',
        'notes': 'No mixing of incompatible washdowns; tank inspection proof to DTSC within 45 days.',
    },
    {
        'unit_num': 'Unit 7',
        'code': 'WMU 28',
        'name': 'Waste Management Unit 28 (WMU 28)',
        'activity_type': 'Post-Closure Care',
        'status': 'CLOSED',
        'status_badge': 'Closed Nov 2001',
        'capacity_summary': '~340,000 cu yd (Certified Closed Nov 20, 2001 — ZERO waste accepted)',
        'dimensions': '330 ft x 830 ft x 10 ft mound with 40-mil PVC cap',
        'voc_rule': 'Subpart CC exempt closed unit (22 CCR 66264.1082(c)(1)); facility AAMP',
        'notes': 'Semi-annual visual inspections & annual California PE walkdown/survey (22 CCR 66264.228(k)).',
    },
    {
        'unit_num': 'Unit 8',
        'code': 'WMU 33',
        'name': 'Waste Management Unit 33 (WMU 33)',
        'activity_type': 'Post-Closure Care',
        'status': 'CLOSED',
        'status_badge': 'Closed Nov 2001',
        'capacity_summary': '~1,850,000 cu yd (Certified Closed Nov 20, 2001 — ZERO waste accepted)',
        'dimensions': '1,700 ft x 660 ft x 15 ft mound with 40-mil PVC cap',
        'voc_rule': 'Subpart CC exempt closed unit (22 CCR 66264.1082(c)(1)); facility AAMP',
        'notes': 'Semi-annual visual inspections & annual PE cover survey; no further disposal permitted.',
    },
    {
        'unit_num': 'Unit 9',
        'code': 'CSA',
        'name': 'Container Storage Area (CSA)',
        'activity_type': 'Container Storage (Non-Liquids)',
        'status': 'PROPOSED',
        'status_badge': 'Proposed / Pre-Build',
        'capacity_summary': '1,284,460 gallons total across two adjacent bulk/roll-off areas (30+ cu yd bins)',
        'dimensions': '400 ft x 310 ft overall pad, 2 ft containment berm (25-yr/24-hr storm)',
        'voc_rule': '< 500 ppmw VOC limit; >= 50 ppmw tested every 10 batches',
        'notes': (
            'Requires 30-day pre-construction notice & DTSC CQA sign-off. Ignitable and reactive wastes NOT permitted. '
            '30" min aisle space; no stacking of roll-off bins or ignitables; repacking/bulking prohibited; free-liquid containers '
            'require independent secondary containment pallets.'
        ),
    },
    {
        'unit_num': 'Unit 10',
        'code': 'TTB',
        'name': 'Tank Treatment Buildings (TTB)',
        'activity_type': 'Treatment in Miscellaneous Unit',
        'status': 'PROPOSED',
        'status_badge': 'Proposed / Pre-Build',
        'capacity_summary': '604 cu yd combined operating (4 bldgs x 151 cu yd operating / 179 cu yd gross); 3 batches/day = 453 cu yd/day ea (1,812 cu yd/day total)',
        'dimensions': 'Four 72 ft x 62 ft enclosed buildings (4,464 sq ft ea) with recessed treatment tank + baghouse',
        'voc_rule': '< 500 ppmw VOC limit (22 CCR 66264.1083(a)); >= 50 ppmw tested every 10 batches; daily baghouse & air emission inspection',
        'notes': (
            'Requires 30-day construction notice & DTSC CQA approval prior to operation. Prohibits pH < 1 waste; '
            'RCRA > 10% organics must arrive in containers or vacuum trucks.'
        ),
    },
    {
        'unit_num': 'Unit 11',
        'code': 'DSB',
        'name': 'Drum Storage Buildings (DSB)',
        'activity_type': 'Container Storage',
        'status': 'PROPOSED',
        'status_badge': 'Proposed / Pre-Build',
        'capacity_summary': '752 x 55-gal drums (41,360 gal total across 4 bldgs; 188 drums / 10,340 gal ea: 44 aisle + 4x36 bays)',
        'dimensions': 'Four 43 ft x 26 ft enclosed buildings adjacent to TTB with 4 segregated bays + palletized center aisle',
        'voc_rule': '< 500 ppmw VOC limit; >= 50 ppmw tested every 10 batches',
        'notes': 'Requires 30-day pre-construction notice & DTSC CQA authorization before storing TTB/overflow drums; 30" min aisle space.',
    },
]


_USER_ONEDRIVE_ROOT = os.environ.get('OneDriveCommercial') or os.environ.get('OneDrive') or os.path.join(os.path.expanduser('~'), 'OneDrive - cleanharbors.com')

# Allowlisted opaque doc_id -> list of candidate local paths (I:\ shared drive preferred, current-user OneDrive fallback)
PERMIT_DOCUMENT_CATALOG = [
    {
        'doc_id': 'final_permit',
        'category': 'DTSC Permit',
        'title': 'CHB Final RCRA Hazardous Waste Facility Permit (2025/26-HWM-10)',
        'subtitle': 'Signed June 19, 2026 · Effective July 19, 2026 – July 19, 2036 · 3 pages',
        'paths': [
            r'I:\Buttonwillow\Compliance\2026 Folder\2026 DTSC Final Permit Decision\2026-06-19 CHB Final Permit - ENG.pdf',
            os.path.join(_USER_ONEDRIVE_ROOT, 'Desktop', 'Permit', '2026-06-19 CHB Final Permit - ENG.pdf'),
        ],
    },
    {
        'doc_id': 'permit_attachment',
        'category': 'DTSC Permit',
        'title': 'Final Permit Attachment A (Units, Waste Codes & Conditions)',
        'subtitle': 'Dated June 19, 2026 · 73 pages · Part IV Units & Part V Prohibitions',
        'paths': [
            r'I:\Buttonwillow\Compliance\2026 Folder\2026 DTSC Final Permit Decision\2026-06-19 CHB Permit Attachment - ENGLISH.pdf',
            os.path.join(_USER_ONEDRIVE_ROOT, 'Desktop', 'Permit', '2026-06-19 CHB Permit Attachment - ENGLISH.pdf'),
        ],
    },
    {
        'doc_id': 'memo_of_changes',
        'category': 'DTSC Permit',
        'title': 'DTSC Memorandum of Changes',
        'subtitle': 'May 7, 2026 · Summary of final permit text revisions',
        'paths': [
            r'I:\Buttonwillow\Compliance\2026 Folder\2026 DTSC Final Permit Decision\2026-05-07 CHB Memorandum of Changes.pdf',
        ],
    },
    {
        'doc_id': 'decision_notice',
        'category': 'DTSC Permit',
        'title': 'Final Permit Decision Notice & Letter',
        'subtitle': 'June 19, 2026 · Official DTSC notice of final permit issuance',
        'paths': [
            r'I:\Buttonwillow\Compliance\2026 Folder\2026 DTSC Final Permit Decision\2026-06-19 CHB Final Decision Notice - ENG.pdf',
        ],
    },
    {
        'doc_id': 'rtc',
        'category': 'DTSC Permit',
        'title': 'DTSC Response to Comments (RTC)',
        'subtitle': 'June 19, 2026 · Public comment responses',
        'paths': [
            r'I:\Buttonwillow\Compliance\2026 Folder\2026 DTSC Final Permit Decision\2026-06-19 CHB RTC.pdf',
        ],
    },
    {
        'doc_id': 'cup_resolution',
        'category': 'Kern County CUP',
        'title': 'Kern County CUP Resolution 2024-273',
        'subtitle': 'CUP No. 4, Map No. 97 · 352,100 Tons/Yr Unit 35 Annual Limit',
        'paths': [
            r'I:\Buttonwillow\Compliance\2025 Folder\2024 Approved CUP\Resolution 2024-273.pdf',
            r'I:\Buttonwillow\Compliance\2025 Folder\2024 Approved EIR\Resolution 2024-273.pdf',
        ],
    },
    {
        'doc_id': 'sjvapcd_air',
        'category': 'Air District',
        'title': 'SJVAPCD Renewed 2026 Permits to Operate',
        'subtitle': 'San Joaquin Valley APCD stationary source air permits',
        'paths': [
            r'I:\Buttonwillow\Compliance\2026 Folder\SJVAPCD Renewed 2026 Permits\2026 air permits SJVAPCD.pdf',
        ],
    },
    {
        'doc_id': 'wap_main',
        'category': 'WAP & LDR',
        'title': 'Section 3.0 Waste Analysis Plan (WAP Rev 8, Feb 2022)',
        'subtitle': 'Sampling, fingerprinting, LDR & pre-acceptance protocols',
        'paths': [
            r'I:\Buttonwillow\Compliance\Waste Analysis Plan\2-Section 3.0 WAP_Rev 8_ February 2022.pdf',
            os.path.join(_USER_ONEDRIVE_ROOT, '3.0 WAP_Rev 8_ February 2022.pdf'),
        ],
    },
    {
        'doc_id': 'wap_ldr_program',
        'category': 'WAP & LDR',
        'title': 'Appendix 3-1 LDR Verification Program (Rev 7, Feb 2022)',
        'subtitle': 'Land Disposal Restrictions treatment & verification rules',
        'paths': [
            os.path.join(_USER_ONEDRIVE_ROOT, '3.1 WAP_Rev 7_ February 2022_Appendix 3-1_LDR Verification Program.pdf'),
            os.path.join(_USER_ONEDRIVE_ROOT, 'Desktop', 'Permit', '3.1 WAP_Rev 7_ February 2022_Appendix 3-1_LDR Verification Program.pdf'),
        ],
    },
    {
        'doc_id': 'wap_ldr_sops',
        'category': 'WAP & LDR',
        'title': 'Appendix 3-1 LDR Program SOPs (Rev 7, Feb 2022)',
        'subtitle': 'Standard operating procedures for LDR sampling & certification',
        'paths': [
            os.path.join(_USER_ONEDRIVE_ROOT, '3.2 WAP_Rev 7_ February 2022_Appendix 3-1_LDR Program_SOPs.pdf'),
            os.path.join(_USER_ONEDRIVE_ROOT, 'Desktop', 'Permit', '3.2 WAP_Rev 7_ February 2022_Appendix 3-1_LDR Program_SOPs.pdf'),
        ],
    },
    {
        'doc_id': 'site_map',
        'category': 'Facility Map',
        'title': '2026 Buttonwillow Facility Site Map',
        'subtitle': 'Drawing SC0929E.06-F01WRK-F001 · WMU, STU & Tank Locations',
        'paths': [
            r'I:\Buttonwillow\Compliance\2026 Folder\2026 Site Map\SC0929E.06-F01WRK-F001.pdf',
        ],
    },
]


REGULATIONS_CATALOG = [
    {
        'id': 'subpart_cc_voc',
        'category': 'Air & VOC Controls',
        'title': '500 ppmw VOC Cap, >= 50 ppmw 1-in-10 & +20% Vapor Variance',
        'citation': '22 CCR 66264.1083(a), 66264.1084–1087 & Permit Part V Conds. 14–16',
        'severity': 'CRITICAL',
        'summary': 'STU, TTB, DHSA, DWTS, TWS, CSA, and DSB cannot accept wastes with average VOC >= 500 ppmw (WMU 35/34 landfill disposal is exempt under 66264.1082(c)(1)). Streams >= 50 ppmw must be verified at least once every 10 batches and reviewed annually; any vapor-analyzer reading exceeding baseline by > 20% triggers mandatory re-analysis.',
        'applies_to': 'STU, TTB, DHSA, DWTS, TWS, CSA, DSB, Lab VOC Analyzer',
    },
    {
        'id': 'staging_time_limits',
        'category': 'Staging & Storage Time',
        'title': '24-Hour Transfer, 10-Day Staging & WMU 34 Appeal Status',
        'citation': 'CA H&SC § 25200.19 / DTSC Attachment A Part V Cond. 11 & Part IV Cond. 9',
        'severity': 'CRITICAL',
        'summary': 'Bulk/containerized inbound waste staged in transport vehicles or outside permitted containment units is limited to 24 hours (direct transfer) or 10 days (authorized in-transit staging). Inside DHSA/DWTS/TWS, maximum storage is 1 year (22 CCR 66268.50). WMU 35 prohibits temporary staging before burial; WMU 34 Part IV Cond. 9 is under active appeal so staging STU treated put piles on WMU 34 pending analytical verification remains authorized while appealed.',
        'applies_to': 'Scalehouse Receiving, DHSA, WMU 34, WMU 35',
    },
    {
        'id': 'cup_annual_tonnage',
        'category': 'Tonnage & Traffic Cap',
        'title': '352,100 Tons/Yr Unit 35 Disposal Ceiling',
        'citation': 'Kern County CUP No. 4 Map 97 / Resolution 2024-273',
        'severity': 'CRITICAL',
        'summary': 'Combined Direct-to-35 plus STU-treated Put Piles / drums transferred into WMU 35 cannot exceed 352,100 tons per calendar year. Inbound raw STU loads and DHSA drum arrivals are excluded from Unit 35 until placed in landfill 35 to avoid double-counting. WMU 31 (RWQCB Class II WDR) is tracked separately and excluded from the CUP cap.',
        'applies_to': 'WMU 35, STU Put Piles, Scalehouse, Scheduling',
    },
    {
        'id': 'ldr_certification',
        'category': 'Land Disposal Restrictions',
        'title': 'LDR Verification (Option A / B) & STU 2027 Sunset',
        'citation': '40 CFR Part 268 / 22 CCR Div 4.5 Ch 18 / Permit Part V (pp. 51–53) & Unit 3 Cond. 23',
        'severity': 'CRITICAL',
        'summary': 'No restricted hazardous waste may be landfilled in WMU 34/35 without LDR certification (22 CCR 66268.7). STU/TTB verification follows Option A (2 grab samples; 100% of treatment loads sampled, >= 33% analyzed; 9 consecutive passes to advance) or Option B (1-in-20 batches & at least annually). STU is authorized 1 yr from effective date (July 19, 2027; +1 yr max to July 19, 2028 if TTB county permits submitted & requested by June 19, 2027).',
        'applies_to': 'WMU 34, WMU 35, STU, TTB, Lab Approval',
    },
    {
        'id': 'cercla_and_wap_sampling',
        'category': 'WAP Sampling & CERCLA',
        'title': 'Incoming WAP Sampling (10% / 20% / 100%) & WMU 35 Cell 5 CERCLA Ban',
        'citation': 'DTSC Attachment A Part II Sec. 6 & Part V Conds. 14–16, 26–28',
        'severity': 'HIGH',
        'summary': 'Incoming verification sampling requires >= 10% of grouped containers, >= 20% of bulk loads, and 100% of vacuum trucks/tankers (plus fingerprint conformance & +20% vapor variance checks). WMU 35 Cell 5 is NOT authorized to receive CERCLA off-site waste (U.S. EPA rescinded Cell 5 authorization Oct 18, 2022).',
        'applies_to': 'Scalehouse Receiving, Lab Fingerprinting, WMU 35 Cell 5',
    },
    {
        'id': 'norm_radioactivity',
        'category': 'Radiation & PCB Limits',
        'title': 'NORM / TENORM <= 1,800 pCi/g & PCB < 50 ppm',
        'citation': 'CA H&SC § 114985(d)-(f),(m) / 49 CFR 173.403 / TSCA',
        'severity': 'HIGH',
        'summary': 'Facility is authorized for NORM/TENORM up to 1,800 pCi/g (0.002 uCi/g); regulated radioactive waste or loads exceeding radiation portal alarms require immediate quarantine. TSCA PCB wastes >= 50 ppm are strictly prohibited across all units.',
        'applies_to': 'Scalehouse Radiation Portal, WMU 34/35, Approvals',
    },
    {
        'id': 'reactivity_ignitability_liquids',
        'category': 'Landfill Safety & Liquids',
        'title': 'No Ignitable (<140°F), Reactive, Sulfide/Cyanide, or Free Liquids in Landfill',
        'citation': '22 CCR 66264.312 / 66264.314 / DTSC Permit Part IV',
        'severity': 'HIGH',
        'summary': 'WMU 34/35 prohibit ignitable (flashpoint <140°F / D001), reactive (D003, positive sulfide >= 500 mg/kg or HCN >= 250 mg/kg), free liquids (Paint Filter test), and bio-degradable sorbents (generator certification required under 66264.314(d)). STU/TTB prohibit pH < 1 waste (STU Bays 1–4 bar pH < 3 free liquids). CSA (proposed) bars ignitables & reactives.',
        'applies_to': 'Lab Fingerprinting, Drum Tagging Rules, WMU 34/35, STU, TTB, CSA',
    },
    {
        'id': 'facility_prohibitions',
        'category': 'Absolute Prohibitions',
        'title': 'Prohibited Dioxins, Hydrazine (U133), Infectious, Explosives, Cylinders (>1L)',
        'citation': 'DTSC Permit Part V Cond. 33(h), WAP Sec. 3.1.2 & CA H&SC § 117690',
        'severity': 'CRITICAL',
        'summary': 'Facility-wide ban on RCRA dioxin codes (F020, F021, F022, F023, F026, F027), Hydrazine (U133), infectious/biohazardous waste (H&SC 117690), sewage sludge, DOT Class 1 (formerly Class A) explosives, compressed gas cylinders (> 1 liter / compressed gas wastes except direct off-site transfer), and off-site municipal garbage/refuse.',
        'applies_to': 'All 11 Permitted Units',
    },
    {
        'id': 'reporting_and_air',
        'category': 'Reporting & Air Permits',
        'title': 'SJVAPCD Dust/PM10, 5-Yr Review & DTSC Part VII Reporting Schedule',
        'citation': 'SJVAPCD PTO / DTSC Permit Part IV, Part V Cond. 1 & Part VII',
        'severity': 'MEDIUM',
        'summary': 'Daily 6-inch clean soil/polymer cover on active landfill faces, LDCRS action leakage monitoring (7-day written notice / 14-day prelim assessment / 30-day RAP report if exceeded), Quarterly AAMP ambient air reports, Semi-Annual GW monitoring (Feb/Aug), March 1 Annual PE Inspection Report, and 5-year DTSC permit review (June 19, 2031).',
        'applies_to': 'Landfill Ops, Environmental Compliance, Engineering',
    },
]


# ---------------------------------------------------------------------------
# Attachment A Permitted Waste Code Sets & Checker Rules
# ---------------------------------------------------------------------------

def _expand_range(prefix, start_num, end_num, exclude=None):
    excluded = set(exclude or ())
    return {f"{prefix}{n:03d}" for n in range(start_num, end_num + 1) if f"{prefix}{n:03d}" not in excluded}


_FULL_RCRA_D = _expand_range('D', 1, 43)
_FULL_RCRA_F = (
    _expand_range('F', 1, 12)
    | {'F019', 'F024', 'F025', 'F028', 'F032', 'F034', 'F035', 'F037', 'F038', 'F039'}
)
_FULL_RCRA_K = (
    _expand_range('K', 1, 11)
    | _expand_range('K', 13, 52)
    | {'K060', 'K061', 'K062', 'K064', 'K065', 'K066', 'K069', 'K071', 'K073'}
    | _expand_range('K', 83, 88)
    | {'K090', 'K091'}
    | _expand_range('K', 93, 118)
    | _expand_range('K', 123, 126)
    | {'K131', 'K132', 'K136'}
    | _expand_range('K', 141, 145)
    | _expand_range('K', 147, 151)
    | _expand_range('K', 156, 159)
    | {'K161'}
    | _expand_range('K', 169, 172)
    | {'K174', 'K176', 'K177', 'K178', 'K181'}
)
FULL_PERMITTED_RCRA_DFK = _FULL_RCRA_D | _FULL_RCRA_F | _FULL_RCRA_K

DWTS_TWS_RCRA_FK = (
    _expand_range('F', 1, 5)
    | _expand_range('F', 7, 9)
    | {'F011', 'F012', 'K008', 'K015', 'K143', 'K144'}
)

# Authoritative 40 CFR 261.33(e) Acute Hazardous Waste P-Codes (124 active codes)
VALID_RCRA_P_CODES = frozenset({
    'P001', 'P002', 'P003', 'P004', 'P005', 'P006', 'P007', 'P008', 'P009', 'P010',
    'P011', 'P012', 'P013', 'P014', 'P015', 'P016', 'P017', 'P018', 'P020', 'P021',
    'P022', 'P023', 'P024', 'P026', 'P027', 'P028', 'P029', 'P030', 'P031', 'P033',
    'P034', 'P036', 'P037', 'P038', 'P039', 'P040', 'P041', 'P042', 'P043', 'P044',
    'P045', 'P046', 'P047', 'P048', 'P049', 'P050', 'P051', 'P054', 'P056', 'P057',
    'P058', 'P059', 'P060', 'P062', 'P063', 'P064', 'P065', 'P066', 'P067', 'P068',
    'P069', 'P070', 'P071', 'P072', 'P073', 'P074', 'P075', 'P076', 'P077', 'P078',
    'P081', 'P082', 'P084', 'P085', 'P087', 'P088', 'P089', 'P092', 'P093', 'P094',
    'P095', 'P096', 'P097', 'P098', 'P099', 'P101', 'P102', 'P103', 'P104', 'P105',
    'P106', 'P108', 'P109', 'P110', 'P111', 'P112', 'P113', 'P114', 'P115', 'P116',
    'P118', 'P119', 'P120', 'P121', 'P122', 'P123', 'P127', 'P128', 'P185', 'P188',
    'P189', 'P190', 'P191', 'P192', 'P194', 'P196', 'P197', 'P198', 'P199', 'P201',
    'P202', 'P203', 'P204', 'P205',
})

# Authoritative 40 CFR 261.33(f) Toxic Hazardous Waste U-Codes (245 permitted; U133 Hydrazine prohibited)
VALID_RCRA_U_CODES = frozenset({
    'U001', 'U002', 'U003', 'U004', 'U005', 'U006', 'U007', 'U008', 'U009', 'U010',
    'U011', 'U012', 'U014', 'U015', 'U016', 'U017', 'U018', 'U019', 'U020', 'U021',
    'U022', 'U023', 'U024', 'U025', 'U026', 'U027', 'U028', 'U029', 'U030', 'U031',
    'U032', 'U033', 'U034', 'U035', 'U036', 'U037', 'U038', 'U039', 'U041', 'U042',
    'U043', 'U044', 'U045', 'U046', 'U047', 'U048', 'U049', 'U050', 'U051', 'U052',
    'U053', 'U055', 'U056', 'U057', 'U058', 'U059', 'U060', 'U061', 'U062', 'U063',
    'U064', 'U066', 'U067', 'U068', 'U069', 'U070', 'U071', 'U072', 'U073', 'U074',
    'U075', 'U076', 'U077', 'U078', 'U079', 'U080', 'U081', 'U082', 'U083', 'U084',
    'U085', 'U086', 'U087', 'U088', 'U089', 'U090', 'U091', 'U092', 'U093', 'U094',
    'U095', 'U096', 'U097', 'U098', 'U099', 'U101', 'U102', 'U103', 'U105', 'U106',
    'U107', 'U108', 'U109', 'U110', 'U111', 'U112', 'U113', 'U114', 'U115', 'U116',
    'U117', 'U118', 'U119', 'U120', 'U121', 'U122', 'U123', 'U124', 'U125', 'U126',
    'U127', 'U128', 'U129', 'U130', 'U131', 'U132', 'U134', 'U135', 'U136', 'U137',
    'U138', 'U140', 'U141', 'U142', 'U143', 'U144', 'U145', 'U146', 'U147', 'U148',
    'U149', 'U150', 'U151', 'U152', 'U153', 'U154', 'U155', 'U156', 'U157', 'U158',
    'U159', 'U160', 'U161', 'U162', 'U163', 'U164', 'U165', 'U166', 'U167', 'U168',
    'U169', 'U170', 'U171', 'U172', 'U173', 'U174', 'U176', 'U177', 'U178', 'U179',
    'U180', 'U181', 'U182', 'U183', 'U184', 'U185', 'U186', 'U187', 'U188', 'U189',
    'U190', 'U191', 'U192', 'U193', 'U194', 'U196', 'U197', 'U200', 'U201', 'U203',
    'U204', 'U205', 'U206', 'U207', 'U208', 'U209', 'U210', 'U211', 'U213', 'U214',
    'U215', 'U216', 'U217', 'U218', 'U219', 'U220', 'U221', 'U222', 'U223', 'U225',
    'U226', 'U227', 'U228', 'U234', 'U235', 'U236', 'U237', 'U238', 'U239', 'U240',
    'U243', 'U244', 'U246', 'U247', 'U248', 'U249', 'U271', 'U278', 'U279', 'U280',
    'U328', 'U353', 'U359', 'U364', 'U367', 'U372', 'U373', 'U387', 'U389', 'U394',
    'U395', 'U404', 'U409', 'U410', 'U411',
})

# WAP Table 3.1-1 Notes (b)/(c): Incineration-BDAT P/U codes accepted only as LDR-compliant treatment residues or containerized lab-packs
INCINERATION_BDAT_PU_CODES = frozenset({
    'P039', 'P040', 'P041', 'P043', 'P044', 'P062', 'P071', 'P085', 'P089', 'P094',
    'P097', 'P109', 'P111',
    'U028', 'U058', 'U069', 'U087', 'U088', 'U102', 'U107', 'U109', 'U221', 'U223', 'U235',
})

# RCRA Ignitable (I) and Reactive (R) codes per 40 CFR 261.21/.23/.31/.32/.33 & WAP Table 3.1-1
RCRA_IGNITABLE_REACTIVE_CODES = frozenset({
    'D001', 'D003',
    'F003', 'F005', 'F007', 'F008', 'F009', 'F010', 'F011', 'F012',
    'K044', 'K045', 'K047', 'K161', 'K171', 'K172',
    'P006', 'P009', 'P065', 'P081', 'P112', 'P122',
    'U001', 'U002', 'U003', 'U006', 'U008', 'U012', 'U019', 'U020', 'U023', 'U031',
    'U033', 'U045', 'U055', 'U056', 'U057', 'U074', 'U085', 'U092', 'U096', 'U110',
    'U112', 'U113', 'U115', 'U117', 'U124', 'U125', 'U140', 'U152', 'U153', 'U154',
    'U156', 'U159', 'U160', 'U161', 'U162', 'U169', 'U171', 'U186', 'U189', 'U194',
    'U205', 'U213', 'U223', 'U234', 'U239',
})

CA_LIQUID_CODES = frozenset({
    '121', '122', '123', '131', '132', '133', '134', '135',
    '211', '212', '213', '214', '221', '231', '341', '342', '343',
    '711', '721', '722', '723', '724', '725', '726', '727', '728',
    '741', '791', '792',
})
CA_REACTIVE_CODES = frozenset({'131', '711'})
CA_ACID_CODES = frozenset({'791', '792'})
DRUM_PLACEHOLDER_PROFILES = frozenset({'CHDRUMLOAD', 'EMDRUMLOAD', 'GEDRUMLOAD'})

PROHIBITED_RCRA_CODES = {
    'F020': 'RCRA dioxin-contaminated waste (Penta/tetrachlorodibenzo-p-dioxins)',
    'F021': 'RCRA dioxin-contaminated waste (Pentachlorophenol wastes)',
    'F022': 'RCRA dioxin-contaminated waste (Tetra/penta/hexachlorobenzene manufacturing)',
    'F023': 'RCRA dioxin-contaminated waste (Production on equipment previously used for F020-F022)',
    'F026': 'RCRA dioxin-contaminated waste (Tri/tetra/pentachlorophenol intermediates)',
    'F027': 'RCRA dioxin-contaminated waste (Discarded unused chlorophenol formulations)',
    'U133': 'Hydrazine (explicitly prohibited under DTSC Permit Attachment A)',
}

FULL_PERMITTED_CA_CODES = {
    '121', '122', '123', '131', '132', '133', '134', '135', '141', '151', '161', '162',
    '171', '172', '181', '211', '212', '213', '214', '221', '222', '223', '231', '232',
    '241', '251', '252', '271', '272', '281', '291', '311', '331', '341', '342', '343',
    '351', '352', '411', '421', '431', '441', '451', '461', '471', '481', '491', '511',
    '512', '513', '521', '531', '541', '551', '561', '571', '581', '591', '611', '612',
    '613', '614', '711', '721', '722', '723', '724', '725', '726', '727', '728', '741',
    '751', '791', '792',
}
DWTS_TWS_CA_CODES = {'121', '122', '123', '131', '132', '134', '135', '141', '792'}

CA_CODE_DESCRIPTIONS = {
    '121': 'Alkaline solution (pH >= 12.5) with metals',
    '122': 'Alkaline solution without heavy metals',
    '123': 'Unspecified alkaline solution',
    '131': 'Aqueous solution (pH 2-12.5) containing reactive anions',
    '132': 'Aqueous solution with metals (restricted levels)',
    '133': 'Aqueous solution with total organic residues >= 10%',
    '134': 'Aqueous solution with total organic residues < 10%',
    '135': 'Unspecified aqueous solution',
    '141': 'Off-specification, aged, or surplus inorganics',
    '151': 'Asbestos-containing waste',
    '161': 'Fluid-cracking catalyst (FCC) waste',
    '162': 'Other spent catalyst',
    '171': 'Metal sludge',
    '172': 'Metal dust and machining waste',
    '181': 'Other inorganic solid waste',
    '211': 'Halogenated solvents',
    '212': 'Oxygenated solvents',
    '213': 'Hydrocarbon solvents',
    '214': 'Unspecified solvent mixture',
    '221': 'Waste oil and mixed oil',
    '222': 'Oil/water separation sludge',
    '223': 'Unspecified oil-containing waste',
    '231': 'Pesticide rinse water',
    '232': 'Pesticides and waste from pesticide production',
    '241': 'Tank bottom waste',
    '251': 'Still bottoms with halogenated organics',
    '252': 'Other still bottom waste',
    '261': 'Polychlorinated biphenyls (PCBs >= 50 ppm) — NOT PERMITTED',
    '271': 'Organic monomer waste (includes unreacted resins)',
    '272': 'Polymeric resin waste',
    '281': 'Adhesives',
    '291': 'Latex waste',
    '311': 'Pharmaceutical waste',
    '321': 'Sewage sludge — PROHIBITED',
    '322': 'Biological waste other than sewage sludge — PROHIBITED',
    '331': 'Off-specification, aged, or surplus organics',
    '341': 'Organic liquids (nonsolvents) with halogens',
    '342': 'Organic liquids with metals',
    '343': 'Unspecified organic liquid mixture',
    '351': 'Organic solids with halogens',
    '352': 'Other organic solids',
    '411': 'Alum and gypsum sludge',
    '421': 'Lime sludge',
    '431': 'Phosphate sludge',
    '441': 'Sulfur sludge',
    '451': 'Degreasing sludge',
    '461': 'Paint sludge',
    '471': 'Paper sludge/pulp',
    '481': 'Tetraethyl lead sludge',
    '491': 'Unspecified sludge waste',
    '511': 'Empty pesticide containers >= 30 gal',
    '512': 'Other empty containers >= 30 gal',
    '513': 'Empty containers < 30 gal',
    '521': 'Drilling mud',
    '531': 'Chemical toilet waste',
    '541': 'Photochemicals / photoprocessing waste',
    '551': 'Laboratory waste chemicals',
    '561': 'Detergent and soap',
    '571': 'Fly ash, bottom ash, and retort ash',
    '581': 'Gas scrubber waste',
    '591': 'Baghouse waste',
    '611': 'Contaminated soil from site cleanups',
    '612': 'Household waste',
    '613': 'Auto shredder waste',
    '614': 'Treated wood waste',
    '711': 'Liquids with cyanides >= 1,000 mg/L',
    '721': 'Liquids with arsenic >= 500 mg/L',
    '722': 'Liquids with cadmium >= 100 mg/L',
    '723': 'Liquids with chromium(VI) >= 500 mg/L',
    '724': 'Liquids with lead >= 500 mg/L',
    '725': 'Liquids with mercury >= 20 mg/L',
    '726': 'Liquids with nickel >= 134 mg/L',
    '727': 'Liquids with selenium >= 100 mg/L',
    '728': 'Liquids with thallium >= 130 mg/L',
    '731': 'Polychlorinated biphenyls (liquids) — NOT PERMITTED',
    '741': 'Liquids with halogenated organic compounds >= 1,000 mg/L',
    '751': 'Solids or sludges with halogenated organics >= 1,000 mg/L',
    '791': 'Liquids with pH <= 2',
    '792': 'Liquids with pH <= 2 and metals',
}

KEYWORD_PROHIBITIONS = [
    ('DIOXIN', 'RCRA Dioxin wastes (F020, F021, F022, F023, F026, F027) are strictly PROHIBITED across all Buttonwillow units.'),
    ('HYDRAZINE', 'Hydrazine (U133) is explicitly PROHIBITED across all Buttonwillow units.'),
    ('PCB', 'PCB wastes >= 50 ppm (TSCA regulated) are PROHIBITED. CA codes 261/731 are absent from Attachment A.'),
    ('INFECTIOUS', 'Infectious or biohazardous waste (CA H&SC § 117690) is strictly PROHIBITED.'),
    ('BIOHAZARD', 'Infectious or biohazardous waste (CA H&SC § 117690) is strictly PROHIBITED.'),
    ('MEDICAL', 'Medical / infectious waste (CA H&SC § 117690) is strictly PROHIBITED.'),
    ('SEWAGE', 'Sewage sludge (CA code 321) is explicitly PROHIBITED by DTSC Permit Attachment A.'),
    ('EXPLOSIVE', 'DOT Class 1 (formerly Class A) explosives are strictly PROHIBITED.'),
    ('GARBAGE', 'Municipal garbage / household refuse disposal is strictly PROHIBITED.'),
    ('REFUSE', 'Municipal garbage / refuse disposal is strictly PROHIBITED.'),
    ('CYLINDER', 'Compressed gas cylinders (> 1 liter / compressed gas wastes) are PROHIBITED for on-site management/disposal under Attachment A Part V Cond. 33(h) & WAP Sec. 3.1.2 (direct off-site transfer only).'),
    ('COMPRESSED GAS', 'Compressed gas wastes / cylinders (> 1 liter) are PROHIBITED for on-site management/disposal under Attachment A Part V Cond. 33(h) & WAP Sec. 3.1.2 (direct off-site transfer only).'),
]


def _normalize_float(val, default=0.0):
    if val is None or isinstance(val, bool):
        return default
    if isinstance(val, (int, float)):
        return float(val)
    try:
        cleaned = str(val).replace(',', '').strip()
        if not cleaned or cleaned.upper() in ('N/A', 'NA', 'NONE', '-', '--'):
            return default
        return float(cleaned)
    except (ValueError, TypeError):
        return default


import threading as _comp_threading
_EXCEL_WORKBOOK_CACHE_LOCK = _comp_threading.Lock()


def _parse_excel_workbook_cached(report_path):
    """Parse both active-year daily sheets and multi-year annual sheets with thread-safe mtime + TTL caching."""
    if not report_path:
        return None
    abs_path = os.path.abspath(report_path)
    now_ts = time.time()
    with _EXCEL_WORKBOOK_CACHE_LOCK:
        cached = _EXCEL_WORKBOOK_CACHE.get(abs_path)
        if cached and (now_ts - cached.get('checked_at', 0.0)) < _EXCEL_STAT_TTL_SECONDS:
            return cached['data']

    if not os.path.exists(report_path):
        return None
    try:
        mtime = int(os.path.getmtime(report_path))
    except OSError:
        return None

    with _EXCEL_WORKBOOK_CACHE_LOCK:
        cached = _EXCEL_WORKBOOK_CACHE.get(abs_path)
        if cached and cached.get('mtime') == mtime:
            cached['checked_at'] = now_ts
            return cached['data']

    wb = openpyxl.load_workbook(abs_path, data_only=True, read_only=True)
    try:
        # 1. Extract daily Unit 35 & 31 tonnage from JAN..DEC monthly tabs
        daily_map = {}
        last_nonzero_date = None
        for m_name in MONTH_SHEET_KEYS:
            if m_name not in wb.sheetnames:
                continue
            ws = wb[m_name]
            rows_iter = ws.iter_rows(values_only=True)
            col_direct, col_stu, col_total35, col_31, col_stu_rec = 1, 2, 3, 4, 6
            header_found = False

            for idx, r in enumerate(rows_iter):
                if not r:
                    continue
                first_cell = str(r[0] or '').strip().upper()
                if not header_found:
                    if first_cell == 'DATE' or 'DATE' in first_cell:
                        for c_i, cell in enumerate(r):
                            h = str(cell or '').strip().upper()
                            if 'DIRECT' in h and '35' in h:
                                col_direct = c_i
                            elif 'STU TONNAGE' in h and '35' in h:
                                col_stu = c_i
                            elif 'TOTAL TONNAGE' in h and '35' in h:
                                col_total35 = c_i
                            elif h == '31 WASTE' or ('31' in h and 'WASTE' in h):
                                col_31 = c_i
                            elif 'STU WASTE RECEIVED' in h:
                                col_stu_rec = c_i
                        header_found = True
                    continue

                if first_cell.startswith('TOTAL'):
                    break

                raw_d = r[0]
                if isinstance(raw_d, datetime):
                    d_str = raw_d.strftime('%Y-%m-%d')
                elif isinstance(raw_d, date):
                    d_str = raw_d.isoformat()
                else:
                    s_d = str(raw_d or '').strip()[:10]
                    if len(s_d) == 10 and s_d[4] == '-' and s_d[7] == '-':
                        d_str = s_d
                    else:
                        continue

                d_35 = _normalize_float(r[col_direct] if len(r) > col_direct else 0.0)
                s_35 = _normalize_float(r[col_stu] if len(r) > col_stu else 0.0)
                t_35 = _normalize_float(r[col_total35] if len(r) > col_total35 else (d_35 + s_35))
                w_31 = _normalize_float(r[col_31] if len(r) > col_31 else 0.0)
                s_rec = _normalize_float(r[col_stu_rec] if len(r) > col_stu_rec else 0.0)

                daily_map[d_str] = {
                    'direct_u35_tons': round(d_35, 2),
                    'stu_to_35_tons': round(s_35, 2),
                    'u35_tons': round(t_35, 2),
                    'u31_tons': round(w_31, 2),
                    'stu_received_tons': round(s_rec, 2),
                    'source': 'EXCEL_REPORT',
                }
                if t_35 > 0 or w_31 > 0:
                    if not last_nonzero_date or d_str > last_nonzero_date:
                        last_nonzero_date = d_str

        # 2. Extract Multi-Year Sheets (2015-2026)
        multi_year = []
        for s_name in wb.sheetnames:
            upper_s = s_name.upper()
            if 'YEAR' not in upper_s and 'TOTAL' not in upper_s:
                continue
            yr_match = re.search(r'(20\d{2})', upper_s)
            if not yr_match:
                continue
            yr_num = int(yr_match.group(1))
            ws_y = wb[s_name]
            rows_y = list(ws_y.iter_rows(max_row=28, values_only=True))

            hdr_idx = None
            for ri, r in enumerate(rows_y):
                if r and str(r[0] or '').strip().upper() == 'MONTH':
                    hdr_idx = ri
                    break
            if hdr_idx is None:
                continue

            hdr = [str(c or '').strip().upper() for c in rows_y[hdr_idx]]
            col_map = {}
            for ci, h in enumerate(hdr):
                if h in ('TOTAL TONNAGE TO 35', 'UNIT 35 TOTALS', 'UNIT 35 TOTAL'):
                    col_map['u35_total'] = ci
                elif 'u35_fallback' not in col_map and (h == 'UNIT 35' or h.startswith('UNIT 35-')):
                    col_map['u35_fallback'] = ci
                elif h == 'DIRECT TONNAGE TO 35':
                    col_map['u35_direct'] = ci
                elif h in ('STU TONNAGE TO 35', 'STU WASTE'):
                    col_map['stu'] = ci
                elif h == '31 WASTE':
                    col_map['u31'] = ci
                elif h in ('TOTAL BUTTONWILLOW TONNAGE', 'TOTAL TONS'):
                    col_map['facility_total'] = ci

            u35_col = col_map.get('u35_total', col_map.get('u35_fallback'))
            if u35_col is None:
                continue

            months_u35 = [0.0] * 12
            months_u31 = [0.0] * 12
            months_stu = [0.0] * 12
            months_fac = [0.0] * 12
            last_nz_month_idx = -1

            for r in rows_y[hdr_idx + 1:]:
                if not r or r[0] is None:
                    continue
                m_lbl = str(r[0]).strip().upper()
                if m_lbl.startswith('TOTAL'):
                    break
                m_num = MONTH_NAME_MAP.get(m_lbl)
                if not m_num:
                    continue
                idx_m = m_num - 1
                v35 = _normalize_float(r[u35_col] if len(r) > u35_col else 0.0)
                v31 = _normalize_float(r[col_map['u31']] if 'u31' in col_map and len(r) > col_map['u31'] else 0.0)
                vstu = _normalize_float(r[col_map['stu']] if 'stu' in col_map and len(r) > col_map['stu'] else 0.0)
                vfac = _normalize_float(r[col_map['facility_total']] if 'facility_total' in col_map and len(r) > col_map['facility_total'] else (v35 + v31))
                # Guard against historical Excel TOTAL TONS formulas omitting 31 WASTE (e.g. 2021 sheet)
                vfac = max(vfac, round(v35 + v31, 2))

                months_u35[idx_m] = round(v35, 2)
                months_u31[idx_m] = round(v31, 2)
                months_stu[idx_m] = round(vstu, 2)
                months_fac[idx_m] = round(vfac, 2)
                if v35 > 0 or v31 > 0 or vfac > 0:
                    last_nz_month_idx = max(last_nz_month_idx, idx_m)

            # For current active year, treat as partial YTD until Dec 31 is actually posted
            current_yr = date.today().year
            if yr_num == current_yr and last_nonzero_date and last_nonzero_date.startswith(f"{yr_num}-"):
                is_partial = (last_nonzero_date < f"{yr_num}-12-31")
            else:
                is_partial = (yr_num >= current_yr and last_nz_month_idx < 11)
            cutoff_idx = last_nz_month_idx if is_partial else 11

            cum_u35 = []
            running = 0.0
            for i in range(12):
                if i <= cutoff_idx:
                    running += months_u35[i]
                    cum_u35.append(round(running, 2))
                else:
                    cum_u35.append(None)

            ann_u35 = round(sum(months_u35[:cutoff_idx + 1]) if cutoff_idx >= 0 else 0.0, 2)
            ann_u31 = round(sum(months_u31[:cutoff_idx + 1]) if cutoff_idx >= 0 else 0.0, 2)
            ann_stu = round(sum(months_stu[:cutoff_idx + 1]) if cutoff_idx >= 0 else 0.0, 2)
            ann_fac = round(sum(months_fac[:cutoff_idx + 1]) if cutoff_idx >= 0 else 0.0, 2)

            multi_year.append({
                'year': yr_num,
                'sheet_name': s_name,
                'is_partial': is_partial,
                'months_posted': cutoff_idx + 1 if cutoff_idx >= 0 else 0,
                'months_u35': [months_u35[i] if i <= cutoff_idx else None for i in range(12)],
                'cum_u35': cum_u35,
                'annual_u35': ann_u35,
                'annual_u31': ann_u31,
                'annual_stu': ann_stu,
                'annual_facility': ann_fac,
                'pct_of_cap': round((ann_u35 / DEFAULT_ANNUAL_CAP_TONS) * 100.0, 1),
                'vs_cap': round(DEFAULT_ANNUAL_CAP_TONS - ann_u35, 2),
            })

        multi_year.sort(key=lambda x: x['year'])

        # Extract year report cap override if noted on 2026 sheet
        parsed = {
            'report_path': abs_path,
            'daily_map': daily_map,
            'last_nonzero_date': last_nonzero_date,
            'multi_year': multi_year,
        }
        with _EXCEL_WORKBOOK_CACHE_LOCK:
            _EXCEL_WORKBOOK_CACHE[abs_path] = {'mtime': mtime, 'checked_at': time.time(), 'data': parsed}
        return parsed
    finally:
        wb.close()


def parse_multi_year_tonnage_history(report_path=None):
    """Public wrapper returning sorted 2015+ annual & monthly cumulative histories."""
    from tonnage_services import get_tonnage_report_path
    path = report_path or get_tonnage_report_path(date.today().year)
    data = _parse_excel_workbook_cached(path)
    return data.get('multi_year', []) if data else []


def _read_tonnage_config(conn):
    cfg = {
        'annual_cap': DEFAULT_ANNUAL_CAP_TONS,
        'q1_q3_actual': DEFAULT_Q1_Q3_ACTUAL_TONS,
        'include_saturdays': False,
        'buffer_space_tons': 0.0,
    }
    try:
        rows = conn.execute("SELECT config_key, config_val FROM tonnage_q4_config").fetchall()
        for r in rows:
            k = r['config_key']
            v = float(r['config_val'])
            if k == 'annual_cap':
                cfg['annual_cap'] = v
            elif k == 'q1_q3_actual':
                cfg['q1_q3_actual'] = v
            elif k == 'include_saturdays':
                cfg['include_saturdays'] = bool(int(v))
            elif k == 'buffer_space_tons':
                cfg['buffer_space_tons'] = max(0.0, v)
    except Exception:
        pass
    return cfg


def _query_db_daily_tonnage(conn, start_date, end_date):
    """Aggregate daily Unit 35 and Unit 31 tonnage from truck_logs + authoritative VPI disposals."""
    daily = defaultdict(lambda: {
        'direct_u35_tons': 0.0,
        'stu_to_35_tons': 0.0,
        'u35_tons': 0.0,
        'u31_tons': 0.0,
        'stu_received_tons': 0.0,
        'drum_received_tons': 0.0,
        'source': 'LIVE_DB',
    })

    rows = conn.execute(
        """
        SELECT t.date_received, t.cell_location, t.net_weight, t.gross_weight, t.exit_weight,
               t.test_status, t.profile_number, t.shipping_mode, t.container_type, t.job_type,
               p.win_code
        FROM truck_logs t
        LEFT JOIN profiles p ON p.rowid = (
            SELECT p2.rowid FROM profiles p2
            WHERE TRIM(UPPER(p2.profile_number)) = TRIM(UPPER(t.profile_number))
            ORDER BY COALESCE(p2.is_user_modified, 0) DESC, p2.rowid DESC
            LIMIT 1
        )
        WHERE t.date_received >= ? AND t.date_received <= ?
          AND UPPER(COALESCE(t.test_status, '')) NOT IN ('VOID', 'VOIDED', 'REJECTED')
        """,
        (start_date, end_date),
    ).fetchall()

    for r in rows:
        d_str = r['date_received']
        if not d_str:
            continue
        tons, _ = _compute_ticket_tons_and_lbs(
            r['net_weight'], r['gross_weight'], r['exit_weight'], r['test_status']
        )
        if tons <= 0.0:
            continue
        prof_up = str(r['profile_number'] or '').strip().upper()
        cell_up = str(r['cell_location'] or '').strip().upper()
        bucket = _classify_wmu_bucket(r['cell_location'], r['win_code'], include_drum=True)
        if bucket == 'U35' and (
            prof_up in DRUM_PLACEHOLDER_PROFILES
            or 'DHSA' in cell_up
            or 'LABPACK' in cell_up
            or 'LAB PACK' in cell_up
        ):
            bucket = 'DRUM'

        if bucket == 'U31':
            daily[d_str]['u31_tons'] += tons
        elif bucket == 'STU':
            daily[d_str]['stu_received_tons'] += tons
        elif bucket == 'DRUM':
            # Inbound DHSA drum loads are counted upon VPI landfill disposal, not at gate arrival
            daily[d_str]['drum_received_tons'] += tons
        else:
            daily[d_str]['direct_u35_tons'] += tons
            daily[d_str]['u35_tons'] += tons

    try:
        vpi_by_date = get_authoritative_vpi_disposals_by_date(conn, start_date, end_date, end_exclusive=False)
        for d_str, v_entry in vpi_by_date.items():
            vt = float(v_entry.get('total_tons') or 0.0)
            daily[d_str]['stu_to_35_tons'] += vt
            daily[d_str]['u35_tons'] += vt
    except Exception:
        pass

    return {
        k: {
            'direct_u35_tons': round(v['direct_u35_tons'], 2),
            'stu_to_35_tons': round(v['stu_to_35_tons'], 2),
            'u35_tons': round(v['u35_tons'], 2),
            'u31_tons': round(v['u31_tons'], 2),
            'stu_received_tons': round(v['stu_received_tons'], 2),
            'drum_received_tons': round(v['drum_received_tons'], 2),
            'source': 'LIVE_DB',
        }
        for k, v in daily.items()
    }


def _query_scheduled_lookahead(conn, target_date, max_days=30):
    """Pull forward daily_schedule loads bound for Unit 35 across upcoming operating days.

    Uses the exact same unit classifier (classify_schedule_load) and historical scale
    tonnage averages (get_profile_historical_tonnage_map) as Daily Schedule (/schedule)
    so Unit 31, STU, and Drum loads are excluded and lightweight streams are never
    inflated with a hardcoded 20 t/load assumption.
    """
    from schedule_utils import classify_schedule_load, get_profile_historical_tonnage_map

    end_dt = (datetime.strptime(target_date, '%Y-%m-%d').date() + timedelta(days=max_days)).isoformat()

    prof_tons_map = {}
    try:
        for pr in conn.execute("SELECT TRIM(UPPER(profile_number)) AS prof, est_tons_per_load FROM tonnage_budget_profiles").fetchall():
            if pr['prof'] and pr['est_tons_per_load']:
                prof_tons_map[pr['prof']] = float(pr['est_tons_per_load'])
    except Exception:
        pass

    rows = conn.execute(
        """
        SELECT ds.*, p.win_code, p.generator AS profile_generator,
               p.est_tons_per_load AS profile_est_tons_per_load,
               p.shipping_container_type AS profile_container_type
        FROM daily_schedule ds
        LEFT JOIN profiles p ON p.rowid = (
            SELECT p2.rowid FROM profiles p2
            WHERE TRIM(UPPER(p2.profile_number)) = TRIM(UPPER(ds.profile_number))
            ORDER BY COALESCE(p2.is_user_modified, 0) DESC, p2.rowid DESC
            LIMIT 1
        )
        WHERE ds.schedule_date >= ? AND ds.schedule_date <= ?
        ORDER BY ds.schedule_date ASC, ds.order_index ASC
        """,
        (target_date, end_dt),
    ).fetchall()

    scheduled_profs = [r['profile_number'] for r in rows if r['profile_number']]
    hist_tonnage_map = get_profile_historical_tonnage_map(conn, scheduled_profs) if scheduled_profs else {}

    by_date = defaultdict(
        lambda: {'u35_loads': 0, 'u35_est_tons': 0.0, 'unweighted_loads': 0, 'other_loads': 0, 'top_customers': []}
    )
    for r in rows:
        r_d = dict(r)
        d_str = r_d.get('schedule_date')
        if not d_str:
            continue
        prof = str(r_d.get('profile_number') or '').strip().upper()
        if prof.endswith('.0') and prof[:-2].isdigit():
            prof = prof[:-2]
        routing = str(r_d.get('routing_code') or '').strip().upper()
        win = str(r_d.get('win_code') or '').strip().upper()
        loads = int(r_d.get('load_count') or 1)

        bucket = classify_schedule_load(r_d)
        if bucket != 'UNIT35' or routing in NON_U35_ROUTING_CODES or win in ('CBPS', 'CNOS', 'U31'):
            by_date[d_str]['other_loads'] += loads
            continue

        row_est = float(r_d.get('est_tons_per_load') or 0.0)
        hist_info = hist_tonnage_map.get(prof, {'hist_loads': 0, 'hist_avg_tons': 0.0})
        prof_est = float(r_d.get('profile_est_tons_per_load') or 0.0)

        if row_est > 0:
            est_per_load = row_est
        elif hist_info.get('hist_loads', 0) > 0 and float(hist_info.get('hist_avg_tons') or 0.0) > 0:
            est_per_load = float(hist_info['hist_avg_tons'])
        elif prof_est > 0:
            est_per_load = prof_est
        else:
            est_per_load = float(SPECIAL_EST_TONS.get(prof) or prof_tons_map.get(prof) or 0.0)

        if est_per_load <= 0:
            by_date[d_str]['unweighted_loads'] += loads
        est_tons = round(loads * est_per_load, 2)

        by_date[d_str]['u35_loads'] += loads
        by_date[d_str]['u35_est_tons'] = round(by_date[d_str]['u35_est_tons'] + est_tons, 2)
        cust = (r_d.get('customer_name') or r_d.get('generator') or r_d.get('profile_generator') or '').strip()
        if cust and cust not in by_date[d_str]['top_customers'] and len(by_date[d_str]['top_customers']) < 3:
            by_date[d_str]['top_customers'].append(cust)

    lookahead_list = []
    for d_str in sorted(by_date.keys()):
        item = by_date[d_str]
        lookahead_list.append({
            'date': d_str,
            'u35_loads': item['u35_loads'],
            'u35_est_tons': round(item['u35_est_tons'], 2),
            'unweighted_loads': item['unweighted_loads'],
            'other_loads': item['other_loads'],
            'top_customers': item['top_customers'],
        })
    return by_date, lookahead_list


def compute_tonnage_trend_data(
    conn,
    target_date=None,
    include_saturdays=None,
    annual_cap_override=None,
    report_path=None,
    use_q1_q3_baseline=True,
):
    """Compute YTD Unit 35 cumulative tonnage, Dec 31 pace projections, safe pace, & multi-year comparison."""
    today_obj = datetime.strptime(target_date, '%Y-%m-%d').date() if target_date else date.today()
    target_str = today_obj.isoformat()
    yr = today_obj.year
    year_start = date(yr, 1, 1)
    year_end = date(yr, 12, 31)
    year_start_str = year_start.isoformat()

    cfg = _read_tonnage_config(conn)
    annual_cap = float(annual_cap_override) if annual_cap_override is not None else cfg['annual_cap']
    if include_saturdays is None:
        inc_sat = cfg['include_saturdays']
    elif isinstance(include_saturdays, str):
        inc_sat = include_saturdays.lower() in ('1', 'true', 'yes')
    else:
        inc_sat = bool(include_saturdays)

    max_weekday = 5 if inc_sat else 4
    holidays = get_facility_holidays(yr)

    def _is_op_day(d_obj):
        return d_obj.isoformat() not in holidays and d_obj.weekday() <= max_weekday

    # Choose authoritative Excel+DB blend or DB-only fallback
    excel_data = None
    skip_default = (report_path is None and _should_skip_default_report_sync(conn))
    if report_path is False:
        skip_default = True
    if not skip_default:
        from tonnage_services import auto_sync_tonnage_report_if_modified, get_tonnage_report_path
        candidate_path = report_path or get_tonnage_report_path(yr)
        if candidate_path:
            if report_path is None:
                try:
                    auto_sync_tonnage_report_if_modified(report_path=candidate_path, conn=conn)
                except Exception:
                    pass
            excel_data = _parse_excel_workbook_cached(candidate_path)

    daily_actuals = {}
    data_source = 'DB_ONLY'
    last_excel_date = None
    q1_q3_carried = 0.0

    if excel_data and excel_data.get('daily_map') and excel_data.get('last_nonzero_date'):
        ex_daily = excel_data['daily_map']
        last_excel_date = min(excel_data['last_nonzero_date'], target_str)
        for d_s, row in ex_daily.items():
            if year_start_str <= d_s <= last_excel_date:
                daily_actuals[d_s] = row

        # Blend live DB tickets & VPI logs strictly AFTER last posted Excel date
        if last_excel_date < target_str:
            next_d = (datetime.strptime(last_excel_date, '%Y-%m-%d').date() + timedelta(days=1)).isoformat()
            live_after = _query_db_daily_tonnage(conn, next_d, target_str)
            daily_actuals.update(live_after)
        data_source = 'EXCEL_PLUS_LIVE_DB'
    else:
        db_daily = _query_db_daily_tonnage(conn, year_start_str, target_str)
        # If operating in Q4 on a DB seeded only from mid-year without Jan-Sep Excel history, apply Q1-Q3 baseline
        q4_start_str = f"{yr}-10-01"
        has_jan_history = any(k < f"{yr}-02-01" for k in db_daily.keys())
        if use_q1_q3_baseline and today_obj.month >= 10 and not has_jan_history and cfg['q1_q3_actual'] > 0:
            q1_q3_carried = round(cfg['q1_q3_actual'], 2)
            for d_s, row in db_daily.items():
                if d_s >= q4_start_str:
                    daily_actuals[d_s] = row
            data_source = 'Q1_Q3_CONFIG_PLUS_DB'
        else:
            daily_actuals = db_daily
            data_source = 'DB_ONLY'

    # Operating-day cumulative timeline across entire year (Jan 1 -> Dec 31)
    timeline_dates = []
    actual_cum = []
    daily_u35_series = []
    cap_line = []
    warn_line = []

    running_u35 = q1_q3_carried
    total_direct_u35 = 0.0
    total_stu_to_35 = 0.0
    total_u31 = 0.0

    # Monthly ledger accumulator (1..12)
    monthly_agg = {
        m: {'month_num': m, 'label': MONTH_SHEET_KEYS[m - 1], 'direct_u35': 0.0, 'stu_to_35': 0.0, 'total_u35': 0.0, 'u31_tons': 0.0}
        for m in range(1, 13)
    }

    if q1_q3_carried > 0:
        # Allocate Q1-Q3 config figure evenly to Sep if DB lacks Q1-Q3 breakdown
        monthly_agg[9]['direct_u35'] = q1_q3_carried
        monthly_agg[9]['total_u35'] = q1_q3_carried

    elapsed_op_u35_values = []
    cur = year_start
    while cur <= year_end:
        d_s = cur.isoformat()
        timeline_dates.append(d_s)
        cap_line.append(round(annual_cap, 2))
        warn_line.append(round(annual_cap * WARN_THRESHOLD_PCT, 2))

        if cur <= today_obj:
            entry = daily_actuals.get(d_s)
            d_u35 = float(entry['u35_tons']) if entry else 0.0
            d_dir = float(entry['direct_u35_tons']) if entry else 0.0
            d_stu = float(entry['stu_to_35_tons']) if entry else 0.0
            d_31 = float(entry['u31_tons']) if entry else 0.0

            running_u35 += d_u35
            total_direct_u35 += d_dir
            total_stu_to_35 += d_stu
            total_u31 += d_31

            m_bucket = monthly_agg[cur.month]
            m_bucket['direct_u35'] += d_dir
            m_bucket['stu_to_35'] += d_stu
            m_bucket['total_u35'] += d_u35
            m_bucket['u31_tons'] += d_31

            if _is_op_day(cur):
                elapsed_op_u35_values.append((d_s, d_u35))

            actual_cum.append(round(running_u35, 2))
            daily_u35_series.append(round(d_u35, 2))
        else:
            actual_cum.append(None)
            daily_u35_series.append(None)

        cur += timedelta(days=1)

    ytd_u35_tons = round(running_u35, 2)
    remaining_cap = round(annual_cap - ytd_u35_tons, 2)
    ytd_cap_pct = round((ytd_u35_tons / annual_cap) * 100.0, 2) if annual_cap > 0 else 0.0

    # Trailing 10-day and 30-day operating averages.
    # On an active intraday operating shift (today_obj >= date.today() and not yet posted to Excel),
    # exclude the partial current day from completed-day pace averages so morning weigh-ins don't
    # artificially depress trailing pace, and project the remaining shift volume forward.
    today_actual_u35 = float((daily_actuals.get(target_str) or {}).get('u35_tons') or 0.0)
    is_intraday_partial = bool(
        today_obj >= date.today()
        and (last_excel_date is None or last_excel_date < target_str)
        and _is_op_day(today_obj)
    )
    completed_op_vals = list(elapsed_op_u35_values)
    if is_intraday_partial and len(completed_op_vals) > 1 and completed_op_vals[-1][0] == target_str:
        completed_op_vals = completed_op_vals[:-1]
    elif len(completed_op_vals) > 1 and completed_op_vals[-1][1] == 0.0 and any(v > 0 for _, v in completed_op_vals[:-1]):
        completed_op_vals = completed_op_vals[:-1]

    active_floor = year_start_str
    if data_source == 'Q1_Q3_CONFIG_PLUS_DB':
        active_floor = f"{yr}-10-01"
    elif data_source == 'DB_ONLY' and daily_actuals:
        active_floor = min(daily_actuals.keys())
    nonzero_op_vals = [(d, v) for d, v in completed_op_vals if d >= active_floor]
    recent_pool = [v for _, v in nonzero_op_vals[-30:]]
    trailing_30_pace = round(sum(recent_pool) / len(recent_pool), 1) if recent_pool else 0.0
    recent_10 = [v for _, v in nonzero_op_vals[-10:]]
    trailing_10_pace = round(sum(recent_10) / len(recent_10), 1) if recent_10 else 0.0

    completed_day_count = max(1, len(completed_op_vals))
    elapsed_op_days = completed_day_count if is_intraday_partial else max(1, len(elapsed_op_u35_values))
    completed_ytd_tons = (ytd_u35_tons - today_actual_u35) if (is_intraday_partial and len(completed_op_vals) < len(elapsed_op_u35_values)) else ytd_u35_tons
    ytd_op_avg = round(max(0.0, completed_ytd_tons) / elapsed_op_days, 1)

    remaining_op_days = sum(1 for d_s in timeline_dates if d_s > target_str and _is_op_day(datetime.strptime(d_s, '%Y-%m-%d').date()))
    if is_intraday_partial:
        candidate_safe = max(0.0, remaining_cap + today_actual_u35) / max(1, remaining_op_days + 1)
        if today_actual_u35 >= candidate_safe:
            safe_daily_pace = round(max(0.0, remaining_cap) / max(1, remaining_op_days), 1)
            rem_today_safe = 0.0
        else:
            safe_daily_pace = round(candidate_safe, 1)
            rem_today_safe = max(0.0, safe_daily_pace - today_actual_u35)
        rem_today_30 = max(0.0, trailing_30_pace - today_actual_u35)
        rem_today_10 = max(0.0, trailing_10_pace - today_actual_u35)
        rem_today_ytd = max(0.0, ytd_op_avg - today_actual_u35)
    else:
        safe_daily_pace = round(max(0.0, remaining_cap) / max(1, remaining_op_days), 1)
        rem_today_safe = 0.0
        rem_today_30 = 0.0
        rem_today_10 = 0.0
        rem_today_ytd = 0.0

    # Scheduled inbound lookahead
    sched_by_date, lookahead_list = _query_scheduled_lookahead(conn, target_str, max_days=45)

    # Forward trajectory series from target_date -> Dec 31
    proj_30d_cum = []
    proj_10d_cum = []
    proj_ytd_cum = []
    safe_pace_cum = []
    scheduled_cum = []

    run_30 = ytd_u35_tons
    run_10 = ytd_u35_tons
    run_ytd = ytd_u35_tons
    run_safe = ytd_u35_tons
    run_sched = ytd_u35_tons
    intraday_rem_applied = False
    crossing_30d = None if ytd_u35_tons < annual_cap else target_str
    crossing_10d = None if ytd_u35_tons < annual_cap else target_str
    max_sched_date = max((d for d in sched_by_date.keys() if d > target_str), default=None)

    for d_s in timeline_dates:
        if d_s < target_str:
            proj_30d_cum.append(None)
            proj_10d_cum.append(None)
            proj_ytd_cum.append(None)
            safe_pace_cum.append(None)
            scheduled_cum.append(None)
        elif d_s == target_str:
            proj_30d_cum.append(round(ytd_u35_tons, 2))
            proj_10d_cum.append(round(ytd_u35_tons, 2))
            proj_ytd_cum.append(round(ytd_u35_tons, 2))
            safe_pace_cum.append(round(ytd_u35_tons, 2))
            scheduled_cum.append(round(ytd_u35_tons, 2))
        else:
            if is_intraday_partial and not intraday_rem_applied:
                run_30 += rem_today_30
                run_10 += rem_today_10
                run_ytd += rem_today_ytd
                run_safe += rem_today_safe
                intraday_rem_applied = True
            d_obj = datetime.strptime(d_s, '%Y-%m-%d').date()
            if _is_op_day(d_obj):
                run_30 += trailing_30_pace
                run_10 += trailing_10_pace
                run_ytd += ytd_op_avg
                run_safe += safe_daily_pace
            if crossing_30d is None and run_30 >= annual_cap:
                crossing_30d = d_s
            if crossing_10d is None and run_10 >= annual_cap:
                crossing_10d = d_s

            proj_30d_cum.append(round(run_30, 2))
            proj_10d_cum.append(round(run_10, 2))
            proj_ytd_cum.append(round(run_ytd, 2))
            safe_pace_cum.append(round(run_safe, 2))

            if max_sched_date and d_s <= max_sched_date:
                run_sched += float(sched_by_date.get(d_s, {}).get('u35_est_tons', 0.0))
                scheduled_cum.append(round(run_sched, 2))
            else:
                scheduled_cum.append(None)

    if is_intraday_partial and not intraday_rem_applied:
        # Target date is Dec 31 intraday — include remaining expected shift tonnage in EOY totals
        run_30 += rem_today_30
        run_10 += rem_today_10
        run_ytd += rem_today_ytd
        if crossing_30d is None and run_30 >= annual_cap:
            crossing_30d = target_str
        if crossing_10d is None and run_10 >= annual_cap:
            crossing_10d = target_str

    proj_eoy_30d = round(run_30, 2)
    proj_eoy_10d = round(run_10, 2)
    proj_eoy_ytd = round(run_ytd, 2)
    eoy_variance_30d = round(proj_eoy_30d - annual_cap, 2)

    if remaining_cap <= 0:
        status_level = 'OVER_CAP'
    elif proj_eoy_30d > annual_cap:
        status_level = 'PROJECTED_OVER'
    elif ytd_cap_pct >= 92.0 or proj_eoy_30d >= (annual_cap * 0.97):
        status_level = 'CAUTION'
    else:
        status_level = 'ON_TRACK'

    # Finalize Monthly Ledger rows
    monthly_ledger = []
    cum_m = 0.0
    for m in range(1, 13):
        mb = monthly_agg[m]
        t_m = round(mb['total_u35'], 2)
        cum_m += t_m
        m_status = 'Posted' if m < today_obj.month else ('Live MTD' if m == today_obj.month else 'Upcoming')
        monthly_ledger.append({
            'month_num': m,
            'month_label': mb['label'],
            'direct_u35': round(mb['direct_u35'], 2),
            'stu_to_35': round(mb['stu_to_35'], 2),
            'total_u35': t_m,
            'u31_tons': round(mb['u31_tons'], 2),
            'cumulative_u35': round(cum_m, 2) if m <= today_obj.month else None,
            'pct_of_annual_cap': round((t_m / annual_cap) * 100.0, 1) if annual_cap > 0 else 0.0,
            'status': m_status,
        })

    multi_year = []
    if excel_data and excel_data.get('multi_year'):
        # Shallow-copy cached multi_year records and sync active year with live blended YTD ledger
        for entry in excel_data['multi_year']:
            row_copy = dict(entry)
            if row_copy.get('year') == yr:
                live_months_u35 = [
                    round(ml['total_u35'], 2) if ml['month_num'] <= today_obj.month else None
                    for ml in monthly_ledger
                ]
                live_cum_u35 = [
                    round(ml['cumulative_u35'], 2) if ml['cumulative_u35'] is not None else None
                    for ml in monthly_ledger
                ]
                live_u35 = round(ytd_u35_tons, 2)
                live_u31 = round(total_u31, 2)
                live_stu = round(total_stu_to_35, 2)
                row_copy['is_partial'] = bool(target_str < f"{yr}-12-31")
                row_copy['months_posted'] = today_obj.month
                row_copy['months_u35'] = live_months_u35
                row_copy['cum_u35'] = live_cum_u35
                row_copy['annual_u35'] = live_u35
                row_copy['annual_u31'] = live_u31
                row_copy['annual_stu'] = live_stu
                row_copy['annual_facility'] = round(live_u35 + live_u31, 2)
                row_copy['pct_of_cap'] = round((live_u35 / annual_cap) * 100.0, 1) if annual_cap > 0 else 0.0
                row_copy['vs_cap'] = round(annual_cap - live_u35, 2)
            multi_year.append(row_copy)

    return {
        'year': yr,
        'target_date': target_str,
        'data_source': data_source,
        'last_excel_date': last_excel_date,
        'include_saturdays': inc_sat,
        'workweek_label': '6-Day (Mon-Sat)' if inc_sat else '5-Day (Mon-Fri)',
        'summary': {
            'annual_cap': round(annual_cap, 2),
            'warn_95_tons': round(annual_cap * WARN_THRESHOLD_PCT, 2),
            'ytd_u35_tons': ytd_u35_tons,
            'ytd_direct_u35': round(total_direct_u35, 2),
            'ytd_stu_to_35': round(total_stu_to_35, 2),
            'ytd_u31_tons': round(total_u31, 2),
            'remaining_cap': remaining_cap,
            'ytd_cap_pct': ytd_cap_pct,
            'is_intraday_partial': is_intraday_partial,
            'today_actual_u35': round(today_actual_u35, 2),
            'elapsed_operating_days': elapsed_op_days,
            'remaining_operating_days': remaining_op_days,
            'safe_daily_pace': safe_daily_pace,
            'trailing_30_pace': trailing_30_pace,
            'trailing_10_pace': trailing_10_pace,
            'ytd_op_avg': ytd_op_avg,
            'proj_eoy_30d': proj_eoy_30d,
            'proj_eoy_10d': proj_eoy_10d,
            'proj_eoy_ytd': proj_eoy_ytd,
            'eoy_variance_30d': eoy_variance_30d,
            'crossing_date_30d': crossing_30d,
            'crossing_date_10d': crossing_10d,
            'status_level': status_level,
        },
        'series': {
            'dates': timeline_dates,
            'actual_cum': actual_cum,
            'daily_u35': daily_u35_series,
            'proj_30d_cum': proj_30d_cum,
            'proj_10d_cum': proj_10d_cum,
            'proj_ytd_cum': proj_ytd_cum,
            'safe_pace_cum': safe_pace_cum,
            'scheduled_cum': scheduled_cum,
            'cap_line': cap_line,
            'warn_line': warn_line,
        },
        'monthly_ledger': monthly_ledger,
        'scheduled_lookahead': lookahead_list[:20],
        'multi_year': multi_year,
    }


# ---------------------------------------------------------------------------
# Permit Binder File Resolution
# ---------------------------------------------------------------------------

def _is_remote_smb_path(path):
    p = str(path or '').strip()
    return p.upper().startswith('I:') or p.startswith('\\\\')


def _resolve_doc_path(doc_entry):
    candidates = sorted(
        doc_entry.get('paths', []),
        key=lambda p: (1 if _is_remote_smb_path(p) else 0),
    )
    for candidate in candidates:
        try:
            st = os.stat(candidate)
            if stat.S_ISREG(st.st_mode) and st.st_size > 0:
                return candidate, st.st_size
        except OSError:
            continue
    return None, 0


def get_permit_document_catalog(force_refresh=False):
    """Return all allowlisted Permit/CUP/WAP/Air documents with live availability flags."""
    catalog_sig = tuple(
        (entry.get('doc_id'), tuple(entry.get('paths', [])))
        for entry in PERMIT_DOCUMENT_CATALOG
    )
    now_ts = time.time()
    if (
        not force_refresh
        and _PERMIT_CATALOG_CACHE.get('data') is not None
        and _PERMIT_CATALOG_CACHE.get('sig') == catalog_sig
        and (now_ts - _PERMIT_CATALOG_CACHE.get('ts', 0.0)) < _PERMIT_CATALOG_TTL_SECONDS
    ):
        return [dict(item) for item in _PERMIT_CATALOG_CACHE['data']]

    docs = []
    for entry in PERMIT_DOCUMENT_CATALOG:
        resolved_path, size_bytes = _resolve_doc_path(entry)
        docs.append({
            'doc_id': entry['doc_id'],
            'category': entry['category'],
            'title': entry['title'],
            'subtitle': entry['subtitle'],
            'available': bool(resolved_path),
            'size_bytes': size_bytes,
            'size_label': f"{size_bytes / (1024 * 1024):.1f} MB" if size_bytes >= 1024 * 1024 else (f"{size_bytes // 1024} KB" if size_bytes > 0 else 'Offline'),
            'view_url': f"/compliance/permit_doc/{entry['doc_id']}",
        })
    _PERMIT_CATALOG_CACHE['data'] = docs
    _PERMIT_CATALOG_CACHE['ts'] = time.time()
    _PERMIT_CATALOG_CACHE['sig'] = catalog_sig
    return [dict(item) for item in docs]


def resolve_permit_doc(doc_id):
    """Safely map opaque doc_id against PERMIT_DOCUMENT_CATALOG (rejecting traversal/unknowns/0-byte)."""
    clean_id = str(doc_id or '').strip()
    if not clean_id or not re.match(r'^[a-z0-9_]+$', clean_id):
        return None, None
    for entry in PERMIT_DOCUMENT_CATALOG:
        if entry['doc_id'] == clean_id:
            path, _ = _resolve_doc_path(entry)
            if path:
                return path, os.path.basename(path)
            return None, None
    return None, None


# ---------------------------------------------------------------------------
# Live Portal Operational Watchlist
# ---------------------------------------------------------------------------

def _parse_iso_or_us_date(val):
    """Best-effort parse of YYYY-MM-DD, timestamps, or MM/DD/YYYY into a date object."""
    s = str(val or '').strip()
    if not s:
        return None
    head = s[:10]
    for fmt in ('%Y-%m-%d', '%m/%d/%Y', '%Y/%m/%d'):
        try:
            return datetime.strptime(head if fmt == '%Y-%m-%d' else s.split()[0], fmt).date()
        except ValueError:
            continue
    return None


def get_operational_watchlist(conn):
    """Query live operational compliance signals across VOC, holds/rejects, and open gate scale tickets."""
    voc_alerts = []
    u35_exempt_high_voc = []
    batch_10_queue = []
    hold_reject_items = []
    open_gate_loads = []
    today_d = date.today()

    # 1. 1-in-10 Subpart CC batch test counters (>= 8 drums approaches/exceeds 10-batch limit)
    # Join both profiles and profile_wvi so WVI baseline VOC >= 50 ppmw is respected; flag >365d annual review.
    try:
        has_wvi_tbl = bool(
            conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='profile_wvi'").fetchone()
        )
        if has_wvi_tbl:
            ct_sql = """
                SELECT ct.profile, ct.last_voc_test_date, ct.drums_since_last_test,
                       p.voc_percentage AS prof_voc, pw.voc_ppm AS wvi_voc
                FROM compliance_tracker ct
                LEFT JOIN profiles p ON p.rowid = (
                    SELECT p2.rowid FROM profiles p2
                    WHERE TRIM(UPPER(p2.profile_number)) = TRIM(UPPER(ct.profile))
                    ORDER BY COALESCE(p2.is_user_modified, 0) DESC, p2.rowid DESC
                    LIMIT 1
                )
                LEFT JOIN profile_wvi pw ON pw.rowid = (
                    SELECT pw2.rowid FROM profile_wvi pw2
                    WHERE TRIM(UPPER(pw2.profile)) = TRIM(UPPER(ct.profile))
                    ORDER BY pw2.rowid DESC
                    LIMIT 1
                )
                WHERE COALESCE(ct.drums_since_last_test, 0) >= 8
                  AND UPPER(COALESCE(ct.profile, '')) NOT LIKE '%CNIA%'
                  AND (
                      COALESCE(p.voc_percentage, pw.voc_ppm) IS NULL
                      OR COALESCE(p.voc_percentage, pw.voc_ppm) >= 50.0
                      OR COALESCE(pw.voc_ppm, 0) >= 50.0
                  )
                ORDER BY ct.drums_since_last_test DESC
                LIMIT 25
            """
        else:
            ct_sql = """
                SELECT ct.profile, ct.last_voc_test_date, ct.drums_since_last_test,
                       p.voc_percentage AS prof_voc, NULL AS wvi_voc
                FROM compliance_tracker ct
                LEFT JOIN profiles p ON p.rowid = (
                    SELECT p2.rowid FROM profiles p2
                    WHERE TRIM(UPPER(p2.profile_number)) = TRIM(UPPER(ct.profile))
                    ORDER BY COALESCE(p2.is_user_modified, 0) DESC, p2.rowid DESC
                    LIMIT 1
                )
                WHERE COALESCE(ct.drums_since_last_test, 0) >= 8
                  AND UPPER(COALESCE(ct.profile, '')) NOT LIKE '%CNIA%'
                  AND (p.voc_percentage IS NULL OR p.voc_percentage >= 50.0)
                ORDER BY ct.drums_since_last_test DESC
                LIMIT 25
            """
        ct_rows = conn.execute(ct_sql).fetchall()
        for r in ct_rows:
            cnt = int(r['drums_since_last_test'] or 0)
            last_dt = _parse_iso_or_us_date(r['last_voc_test_date'])
            days_since = (today_d - last_dt).days if last_dt else None
            annual_overdue = bool(days_since is not None and days_since > 365)
            batch_10_queue.append({
                'profile': r['profile'],
                'last_voc_test_date': r['last_voc_test_date'] or 'Unknown',
                'drums_since_last_test': cnt,
                'days_since_voc_test': days_since,
                'annual_review_overdue': annual_overdue,
                'severity': 'OVERDUE' if (cnt >= 10 or annual_overdue) else 'DUE_SOON',
            })
    except Exception as exc:
        print(f"Warning reading compliance_tracker watchlist: {exc}")

    # 2. Recent Lab VOC Log readings (Analyzer & GC) >= 50 ppmw (Subpart CC actionable)
    try:
        va_rows = conn.execute(
            """
            SELECT profile_number, cp1_number, voc_analyzer_value, gc_voc_value, original_voc_value, tested_by, test_date, notes
            FROM voc_analyzer_logs
            WHERE COALESCE(voc_analyzer_value, 0) >= 50
               OR COALESCE(gc_voc_value, 0) >= 50
               OR COALESCE(original_voc_value, 0) >= 50
            ORDER BY test_date DESC, id DESC
            LIMIT 30
            """
        ).fetchall()
        for r in va_rows:
            val = max(
                float(r['voc_analyzer_value'] or 0.0),
                float(r['gc_voc_value'] or 0.0),
                float(r['original_voc_value'] or 0.0),
            )
            is_viol = bool(val >= 500.0)
            src_label = 'Lab VOC Log (GC)' if r['gc_voc_value'] is not None else 'Lab VOC Log'
            voc_alerts.append({
                'source': src_label,
                'date': str(r['test_date'] or '')[:16],
                'profile': r['profile_number'] or '---',
                'ref_id': f"CP1 #{r['cp1_number']}" if r['cp1_number'] else 'Lab Sample',
                'voc_ppm': round(val, 1),
                'unit_bucket': 'Lab / Pre-Treatment',
                'status': 'OVER 500 PPMW' if is_viol else '1-IN-10 (>=50 PPMW)',
                'is_violation': is_viol,
                'is_exempt': False,
                'notes': r['notes'] or '',
            })
    except Exception:
        pass

    # 3A. Truck Logs: Actionable non-exempt STU/DHSA/DWTS/TWS loads >= 50 ppmw, OR explicit FAIL
    # Routine direct-to-landfill WMU 35 loads >= 500 ppmw are Subpart CC exempt (22 CCR 66264.1082(c)(1))
    # and queried separately in 3B so they never crowd out true non-exempt violations.
    try:
        t_rows = conn.execute(
            """
            SELECT date_received, truck_id, profile_number, cell_location, measured_voc, voc_pass_fail
            FROM truck_logs
            WHERE UPPER(COALESCE(test_status, '')) NOT IN ('VOID', 'VOIDED')
              AND (
                  UPPER(COALESCE(voc_pass_fail, '')) = 'FAIL'
                  OR (
                      CAST(measured_voc AS REAL) >= 50
                      AND (
                          UPPER(COALESCE(cell_location, '')) LIKE '%STU%'
                          OR UPPER(COALESCE(cell_location, '')) LIKE '34%'
                          OR UPPER(COALESCE(cell_location, '')) LIKE '%BAY%'
                          OR UPPER(COALESCE(cell_location, '')) LIKE '%DHSA%'
                          OR UPPER(COALESCE(cell_location, '')) LIKE '%DRUM%'
                          OR UPPER(COALESCE(cell_location, '')) IN (
                              'CCS', 'CCSS', 'CCSF', 'CCSM', 'DWTS', 'TWS', 'D23', 'D80L', 'LLF'
                          )
                      )
                  )
              )
            ORDER BY date_received DESC, id DESC
            LIMIT 30
            """
        ).fetchall()
        for r in t_rows:
            mv = _normalize_float(r['measured_voc'], 0.0)
            cell_up = str(r['cell_location'] or '').strip().upper()
            bucket = _classify_wmu_bucket(r['cell_location'], include_drum=True)
            if bucket == 'U35' and ('DHSA' in cell_up or 'DWTS' in cell_up or 'TWS' in cell_up):
                bucket = cell_up
            fail_flag = str(r['voc_pass_fail'] or '').strip().upper() == 'FAIL'
            is_viol = bool(fail_flag or (mv >= 500.0 and bucket != 'U35'))
            st = 'NON-EXEMPT VOC VIOLATION' if is_viol else 'STU/DHSA >=50 PPMW CHECK'
            voc_alerts.append({
                'source': 'Truck Scale Ticket',
                'date': r['date_received'] or '',
                'profile': r['profile_number'] or '---',
                'ref_id': f"Ticket #{r['truck_id']}" if r['truck_id'] else 'Truck Log',
                'voc_ppm': round(mv, 1),
                'unit_bucket': f"{bucket} ({r['cell_location'] or '---'})",
                'status': st,
                'is_violation': is_viol,
                'is_exempt': False,
                'notes': f"voc_pass_fail={r['voc_pass_fail'] or 'N/A'}",
            })
    except Exception:
        pass

    # 3B. Exempt WMU 35 direct-to-landfill scale tickets >= 500 ppmw (optional toggle in UI)
    try:
        ex_rows = conn.execute(
            """
            SELECT date_received, truck_id, profile_number, cell_location, measured_voc, voc_pass_fail
            FROM truck_logs
            WHERE UPPER(COALESCE(test_status, '')) NOT IN ('VOID', 'VOIDED')
              AND UPPER(COALESCE(voc_pass_fail, '')) != 'FAIL'
              AND CAST(measured_voc AS REAL) >= 500
              AND NOT (
                  UPPER(COALESCE(cell_location, '')) LIKE '%STU%'
                  OR UPPER(COALESCE(cell_location, '')) LIKE '34%'
                  OR UPPER(COALESCE(cell_location, '')) LIKE '%BAY%'
                  OR UPPER(COALESCE(cell_location, '')) LIKE '%DHSA%'
                  OR UPPER(COALESCE(cell_location, '')) LIKE '%DRUM%'
                  OR UPPER(COALESCE(cell_location, '')) IN (
                      'CCS', 'CCSS', 'CCSF', 'CCSM', 'DWTS', 'TWS', 'D23', 'D80L', 'LLF'
                  )
              )
            ORDER BY date_received DESC, id DESC
            LIMIT 25
            """
        ).fetchall()
        for r in ex_rows:
            mv = _normalize_float(r['measured_voc'], 0.0)
            bucket = _classify_wmu_bucket(r['cell_location'], include_drum=True)
            if bucket != 'U35':
                continue
            u35_exempt_high_voc.append({
                'source': 'Truck Scale Ticket',
                'date': r['date_received'] or '',
                'profile': r['profile_number'] or '---',
                'ref_id': f"Ticket #{r['truck_id']}" if r['truck_id'] else 'Truck Log',
                'voc_ppm': round(mv, 1),
                'unit_bucket': f"{bucket} ({r['cell_location'] or '---'})",
                'status': 'U35 EXEMPT (66264.1082)',
                'is_violation': False,
                'is_exempt': True,
                'notes': 'Subpart CC exempt direct-to-landfill load (22 CCR 66264.1082(c)(1))',
            })
    except Exception:
        pass

    # 4. Drum Inventory / Lab Queue HOLD / REJECT / Discrepancy Warnings / Rejected Trucks
    try:
        di_rows = conn.execute(
            """
            SELECT track_no, inb_prof, status, location, reject_notes, rule_explanation, import_date, voc_ppm
            FROM drum_inventory
            WHERE UPPER(COALESCE(status, '')) LIKE '%HOLD%'
               OR UPPER(COALESCE(status, '')) LIKE '%REJECT%'
               OR COALESCE(has_discrepancy_warning, 0) = 1
            ORDER BY import_date DESC, id DESC
            LIMIT 25
            """
        ).fetchall()
        for r in di_rows:
            hold_reject_items.append({
                'source': 'Drum Inventory',
                'date': r['import_date'] or '',
                'profile': r['inb_prof'] or '---',
                'ref_id': r['track_no'] or '---',
                'status': r['status'] or 'FLAGGED',
                'reason': r['reject_notes'] or r['rule_explanation'] or 'Discrepancy warning triggered',
            })
    except Exception:
        pass

    try:
        dq_rows = conn.execute(
            """
            SELECT drum_id, COALESCE(profile, profile_number) AS prof, status,
                   flashpoint, sulfide, cyanide, notes, date_tested
            FROM drum_lab_queue
            WHERE UPPER(COALESCE(status, '')) LIKE '%HOLD%'
               OR UPPER(COALESCE(status, '')) LIKE '%REJECT%'
               OR UPPER(COALESCE(cyanide, '')) LIKE '%POS%'
               OR UPPER(COALESCE(sulfide, '')) LIKE '%POS%'
               OR UPPER(COALESCE(flashpoint, '')) LIKE '%<140%'
            ORDER BY date_tested DESC, id DESC
            LIMIT 25
            """
        ).fetchall()
        for r in dq_rows:
            flags = [x for x in [
                f"FP:{r['flashpoint']}" if r['flashpoint'] and '<140' in str(r['flashpoint']) else '',
                f"CN:{r['cyanide']}" if r['cyanide'] and 'POS' in str(r['cyanide']).upper() else '',
                f"S:{r['sulfide']}" if r['sulfide'] and 'POS' in str(r['sulfide']).upper() else '',
            ] if x]
            hold_reject_items.append({
                'source': 'Drum Lab Queue',
                'date': r['date_tested'] or '',
                'profile': r['prof'] or '---',
                'ref_id': r['drum_id'] or '---',
                'status': r['status'] or 'LAB TRIGGER',
                'reason': ', '.join(flags) or (r['notes'] or 'Lab hold/hazard parameter triggered'),
            })
    except Exception:
        pass

    try:
        rj_rows = conn.execute(
            """
            SELECT date_received, truck_id, profile_number, rejection_reason, cell_location
            FROM truck_logs
            WHERE UPPER(COALESCE(test_status, '')) = 'REJECTED'
              AND LOWER(COALESCE(rejection_reason, '')) != 'void'
            ORDER BY date_received DESC, id DESC
            LIMIT 20
            """
        ).fetchall()
        for r in rj_rows:
            hold_reject_items.append({
                'source': 'Scalehouse Truck',
                'date': r['date_received'] or '',
                'profile': r['profile_number'] or '---',
                'ref_id': f"Ticket #{r['truck_id']}" if r['truck_id'] else 'Rejected Load',
                'status': 'REJECTED',
                'reason': r['rejection_reason'] or f"Rejected at gate ({r['cell_location'] or '---'})",
            })
    except Exception:
        pass

    # 5. Open Gate Scale Tickets (weighed in, pending exit closeout; flag >24h / >10d per Part V Cond. 11)
    try:
        og_rows = conn.execute(
            """
            SELECT date_received, truck_id, profile_number, manifest_number, cell_location, time_in, gross_weight, exit_weight, test_status
            FROM truck_logs
            WHERE (UPPER(COALESCE(test_status, '')) = 'WEIGHED IN' OR (exit_weight IS NULL AND net_weight IS NULL))
              AND UPPER(COALESCE(test_status, '')) NOT IN ('VOID', 'VOIDED', 'REJECTED', 'COMPLETED')
            ORDER BY date_received DESC, id DESC
            LIMIT 25
            """
        ).fetchall()
        for r in og_rows:
            d_rec = _parse_iso_or_us_date(r['date_received'])
            age_days = (today_d - d_rec).days if d_rec else None
            if age_days is not None and age_days > 10:
                staging_alert = '> 10D OVERDUE'
            elif age_days is not None and age_days >= 1:
                staging_alert = '> 24H STAGING CHECK'
            else:
                staging_alert = ''
            open_gate_loads.append({
                'date': r['date_received'] or '',
                'truck_id': r['truck_id'] or 'Pending',
                'profile': r['profile_number'] or '---',
                'manifest': r['manifest_number'] or '---',
                'cell_location': r['cell_location'] or '---',
                'time_in': r['time_in'] or '---',
                'gross_weight': r['gross_weight'],
                'test_status': r['test_status'] or 'OPEN',
                'age_days': age_days,
                'staging_alert': staging_alert,
            })
    except Exception:
        pass

    voc_alerts.sort(key=lambda x: (1 if x.get('is_violation') else 0, str(x.get('date') or '')), reverse=True)
    hold_reject_items.sort(key=lambda x: str(x.get('date') or ''), reverse=True)

    voc_alerts_out = voc_alerts[:50]
    batch_10_out = batch_10_queue[:25]
    holds_out = hold_reject_items[:25]
    open_gate_out = open_gate_loads[:25]
    voc_violations = sum(1 for v in voc_alerts_out if v.get('is_violation'))
    batch_10_overdue = sum(1 for b in batch_10_out if b['severity'] == 'OVERDUE')

    return {
        'counts': {
            'voc_alerts': len(voc_alerts_out),
            'voc_violations': voc_violations,
            'u35_exempt_voc': len(u35_exempt_high_voc),
            'batch_10_due': len(batch_10_out),
            'batch_10_overdue': batch_10_overdue,
            'holds_rejects': len(holds_out),
            'open_gate_loads': len(open_gate_out),
            'total_attention': voc_violations + batch_10_overdue + len(holds_out) + len(open_gate_out),
        },
        'voc_alerts': voc_alerts_out,
        'u35_exempt_high_voc': u35_exempt_high_voc,
        'batch_10_queue': batch_10_out,
        'hold_reject_items': holds_out,
        'open_gate_loads': open_gate_out,
    }


def get_compliance_overview(conn):
    """Aggregate Permit metadata, permitted units, PDF binder catalog, watchlist & regulations."""
    return {
        'permit': PERMIT_METADATA,
        'units': PERMITTED_UNITS,
        'documents': get_permit_document_catalog(),
        'watchlist': get_operational_watchlist(conn),
        'regulations': REGULATIONS_CATALOG,
    }


# ---------------------------------------------------------------------------
# Attachment A Permitted vs. Prohibited Waste Code & Unit Checker
# ---------------------------------------------------------------------------

def _unit_verdict_with_proposed(unit, base_verdict, reason):
    """Distinguish Proposed/Pre-Build units (CSA, TTB, DSB) from active built units."""
    if unit.get('status') == 'PROPOSED':
        if base_verdict == 'PERMITTED':
            return ('PROPOSED_PERMITTED', f"Pre-build (requires 30-day notice & DTSC CQA approval): {reason}")
        if base_verdict == 'CONDITIONAL':
            return ('CONDITIONAL', f"{reason} (Proposed unit — requires 30-day notice & DTSC CQA approval)")
    return (base_verdict, reason)


def _evaluate_single_code(token):
    raw = str(token or '').strip().upper().strip('.,:;!?()[]')
    if not raw:
        return None

    # Normalize compact CA/CWC prefixes like CA231, CA:231, CWC231 -> 231
    m_pref = re.match(r'^(?:CWC|CA)[:\-]?(\d{3})$', raw)
    if m_pref:
        raw = m_pref.group(1)

    # Keyword prohibitions first
    for kw, reason in KEYWORD_PROHIBITIONS:
        if kw in raw:
            return {
                'code': raw,
                'code_type': 'KEYWORD',
                'description': reason,
                'facility_verdict': 'PROHIBITED',
                'reason': reason,
                'unit_verdicts': {u['code']: ('PROHIBITED' if u['status'] != 'CLOSED' else 'CLOSED', reason) for u in PERMITTED_UNITS},
            }

    if 'CERCLA' in raw or 'SUPERFUND' in raw:
        msg = (
            'WMU 35 Cell 5 is PROHIBITED for CERCLA off-site waste (U.S. EPA rescinded authorization Oct 18, 2022; '
            'Attachment A Part II Sec. 6). Verify U.S. EPA CERCLA Off-Site Rule (40 CFR 300.440) eligibility for active units/cells.'
        )
        unit_v = {}
        for u in PERMITTED_UNITS:
            if u['status'] == 'CLOSED':
                unit_v[u['code']] = ('CLOSED', 'Certified closed Nov 20, 2001')
            elif u['code'] == 'WMU 35':
                unit_v[u['code']] = ('CONDITIONAL', msg)
            else:
                unit_v[u['code']] = _unit_verdict_with_proposed(
                    u,
                    'CONDITIONAL',
                    'Verify U.S. EPA CERCLA Off-Site Rule (40 CFR 300.440) unit eligibility before acceptance',
                )
        return {
            'code': raw,
            'code_type': 'KEYWORD',
            'description': 'CERCLA / Superfund Off-Site Waste (40 CFR 300.440)',
            'facility_verdict': 'CONDITIONAL',
            'reason': msg,
            'unit_verdicts': unit_v,
        }

    if 'NORM' in raw or 'TENORM' in raw or 'PCI' in raw:
        msg = 'NORM / TENORM permitted up to 1,800 pCi/g in accordance with H&SC § 114985 and 49 CFR 173.403; > 1,800 pCi/g prohibited.'
        unit_v = {}
        for u in PERMITTED_UNITS:
            if u['status'] == 'CLOSED':
                unit_v[u['code']] = ('CLOSED', 'Certified closed Nov 20, 2001')
            elif u['code'] in ('WMU 34', 'WMU 35'):
                unit_v[u['code']] = ('CONDITIONAL', msg)
            else:
                unit_v[u['code']] = _unit_verdict_with_proposed(
                    u,
                    'CONDITIONAL',
                    'Must verify <= 1,800 pCi/g and non-liquid/compatible unit requirements',
                )
        return {
            'code': raw,
            'code_type': 'KEYWORD',
            'description': 'Naturally Occurring Radioactive Material (NORM / TENORM)',
            'facility_verdict': 'CONDITIONAL',
            'reason': msg,
            'unit_verdicts': unit_v,
        }

    # Check RCRA code (e.g., D001, F020, K001, P001, U133)
    if re.match(r'^[DFKPU]\d{3}$', raw):
        if raw in PROHIBITED_RCRA_CODES:
            reason = PROHIBITED_RCRA_CODES[raw]
            return {
                'code': raw,
                'code_type': 'RCRA',
                'description': reason,
                'facility_verdict': 'PROHIBITED',
                'reason': reason,
                'unit_verdicts': {u['code']: ('CLOSED' if u['status'] == 'CLOSED' else 'PROHIBITED', reason) for u in PERMITTED_UNITS},
            }

        is_valid_pu = (raw in VALID_RCRA_P_CODES) or (raw in VALID_RCRA_U_CODES)
        full_allowed = (raw in FULL_PERMITTED_RCRA_DFK) or is_valid_pu
        dwts_allowed = (raw in DWTS_TWS_RCRA_FK) or is_valid_pu
        if not full_allowed:
            reason = f'RCRA code {raw} is not a valid listed code in 40 CFR 261 / DTSC Permit Attachment A.'
            return {
                'code': raw,
                'code_type': 'RCRA',
                'description': reason,
                'facility_verdict': 'NOT_LISTED',
                'reason': reason,
                'unit_verdicts': {u['code']: ('CLOSED' if u['status'] == 'CLOSED' else 'NOT_PERMITTED', reason) for u in PERMITTED_UNITS},
            }

        is_ir = raw in RCRA_IGNITABLE_REACTIVE_CODES
        is_bdat = raw in INCINERATION_BDAT_PU_CODES
        is_corrosive = (raw == 'D002')

        unit_v = {}
        for u in PERMITTED_UNITS:
            uc = u['code']
            if u['status'] == 'CLOSED':
                unit_v[uc] = ('CLOSED', 'Certified closed Nov 20, 2001')
            elif uc in ('DWTS', 'TWS'):
                if not dwts_allowed:
                    unit_v[uc] = ('NOT_PERMITTED', f'{raw} is not on DWTS/TWS washwater code list')
                elif is_bdat:
                    unit_v[uc] = ('CONDITIONAL', 'Incineration-BDAT P/U code — LDR-compliant washwater residuals only; < 500 ppmw VOC')
                else:
                    unit_v[uc] = ('PERMITTED', 'Liquid washwater/stormwater service only; < 500 ppmw VOC')
            elif uc == 'CSA':
                if is_ir:
                    unit_v[uc] = ('NOT_PERMITTED', f'CSA Attachment A prohibits ignitable/reactive waste ({raw})')
                elif is_bdat:
                    unit_v[uc] = _unit_verdict_with_proposed(
                        u, 'CONDITIONAL', 'Incineration-BDAT P/U code (WAP Table 3.1-1 Notes b/c) — LDR-compliant treatment residues or containerized transfer only; < 500 ppmw VOC'
                    )
                else:
                    unit_v[uc] = _unit_verdict_with_proposed(
                        u, 'PERMITTED', 'Authorized in Attachment A (< 500 ppmw VOC; >= 50 ppmw every 10 batches)'
                    )
            elif uc in ('WMU 34', 'WMU 35'):
                if is_bdat:
                    unit_v[uc] = ('CONDITIONAL', 'Incineration-BDAT P/U code (WAP Table 3.1-1 Notes b/c) — only LDR-compliant treatment residues or lab-packs under 22 CCR 66264.316')
                elif is_ir:
                    unit_v[uc] = ('CONDITIONAL', f'Ignitable/reactive ({raw}) — requires deactivation/treatment to remove characteristic & meet LDR, or lab-pack under 22 CCR 66264.316')
                else:
                    unit_v[uc] = ('PERMITTED', 'Must meet LDR standards (40 CFR 268 / 22 CCR 66268) & no free liquids')
            elif uc in ('STU', 'TTB'):
                if is_bdat:
                    unit_v[uc] = _unit_verdict_with_proposed(
                        u, 'CONDITIONAL', 'Incineration-BDAT P/U code — LDR-compliant treatment residuals/stabilization only (< 500 ppmw VOC)'
                    )
                elif is_corrosive:
                    unit_v[uc] = _unit_verdict_with_proposed(
                        u, 'CONDITIONAL', 'Corrosive (D002) — STU/TTB prohibit pH < 1 waste (STU Bays 1–4 bar pH < 3 free liquids); < 500 ppmw VOC'
                    )
                else:
                    unit_v[uc] = _unit_verdict_with_proposed(
                        u, 'PERMITTED', 'Authorized in Attachment A (< 500 ppmw VOC; >= 50 ppmw every 10 batches)'
                    )
            else:  # DHSA / DSB
                if is_bdat:
                    unit_v[uc] = _unit_verdict_with_proposed(
                        u, 'CONDITIONAL', 'Incineration-BDAT P/U code (WAP Table 3.1-1 Notes b/c) — containerized lab-pack transfer or LDR-compliant residuals only (< 500 ppmw VOC)'
                    )
                else:
                    unit_v[uc] = _unit_verdict_with_proposed(
                        u, 'PERMITTED', 'Authorized in Attachment A (< 500 ppmw VOC; >= 50 ppmw every 10 batches)'
                    )

        if raw == 'D001':
            desc = 'Ignitable waste'
        elif raw == 'D002':
            desc = 'Corrosive waste (pH <= 2 or >= 12.5)'
        elif raw == 'D003':
            desc = 'Reactive waste'
        elif is_bdat:
            desc = f'Permitted RCRA {raw} (Incineration-BDAT — treatment residues / lab-pack only per WAP Table 3.1-1)'
        elif is_ir:
            desc = f'Permitted RCRA {raw} (Ignitable/Reactive listed waste — CSA prohibited, landfill deactivation/LDR required)'
        else:
            desc = f'Permitted RCRA {raw} waste code'

        fac_verdict = 'CONDITIONAL' if (is_bdat or is_ir) else 'PERMITTED'
        if is_bdat:
            fac_reason = f'{raw} has incineration BDAT (WAP Table 3.1-1 Notes b/c) — only LDR-compliant treatment residues or containerized lab-pack transfer accepted.'
        elif is_ir:
            fac_reason = f'{raw} is ignitable/reactive — prohibited in CSA and requires deactivation/treatment to meet LDR (or lab-pack under 22 CCR 66264.316) before landfill.'
        else:
            fac_reason = f'{raw} is authorized under DTSC Permit Attachment A (subject to LDR & unit-specific limits).'

        return {
            'code': raw,
            'code_type': 'RCRA',
            'description': desc,
            'facility_verdict': fac_verdict,
            'reason': fac_reason,
            'unit_verdicts': unit_v,
        }

    # Check California 3-digit Waste Code (e.g., 121..792)
    if re.match(r'^\d{3}$', raw):
        desc = CA_CODE_DESCRIPTIONS.get(raw, f'California Hazardous Waste Code {raw}')
        if raw in ('261', '321', '322', '731'):
            reason = f'CA Code {raw} ({desc}) is PROHIBITED under DTSC Permit Attachment A.'
            return {
                'code': raw,
                'code_type': 'CA',
                'description': desc,
                'facility_verdict': 'PROHIBITED',
                'reason': reason,
                'unit_verdicts': {u['code']: ('CLOSED' if u['status'] == 'CLOSED' else 'PROHIBITED', reason) for u in PERMITTED_UNITS},
            }
        if raw not in FULL_PERMITTED_CA_CODES:
            reason = f'CA Code {raw} ({desc}) is not listed in DTSC Permit Attachment A permitted CA waste codes.'
            return {
                'code': raw,
                'code_type': 'CA',
                'description': desc,
                'facility_verdict': 'NOT_LISTED',
                'reason': reason,
                'unit_verdicts': {u['code']: ('CLOSED' if u['status'] == 'CLOSED' else 'NOT_PERMITTED', reason) for u in PERMITTED_UNITS},
            }

        # Special WAP Table 3.1-1 rule for CA 711 (Liquids with cyanides >= 1,000 mg/L): D, L ONLY (DHSA/DSB)
        if raw == '711':
            unit_v = {}
            for u in PERMITTED_UNITS:
                uc = u['code']
                if u['status'] == 'CLOSED':
                    unit_v[uc] = ('CLOSED', 'Certified closed Nov 20, 2001')
                elif uc == 'DHSA':
                    unit_v[uc] = ('CONDITIONAL', 'Containerized storage / lab-pack transfer ONLY (WAP Table 3.1-1: D, L); < 500 ppmw VOC & compatibility segregation required')
                elif uc == 'DSB':
                    unit_v[uc] = ('PROPOSED_PERMITTED', 'Pre-build (requires 30-day notice & DTSC CQA approval): Containerized storage / lab-pack transfer ONLY (WAP Table 3.1-1: D, L); < 500 ppmw VOC')
                else:
                    unit_v[uc] = ('NOT_PERMITTED', 'CA 711 (cyanide liquids >= 1,000 mg/L, Reactive Toxic) is ONLY authorized for container storage/lab-pack transfer in DHSA/DSB (WAP Table 3.1-1: D, L)')
            return {
                'code': raw,
                'code_type': 'CA',
                'description': desc,
                'facility_verdict': 'CONDITIONAL',
                'reason': 'CA Code 711 (Liquids with cyanides >= 1,000 mg/L) is restricted by WAP Table 3.1-1 to containerized storage / lab-pack transfer in DHSA (and proposed DSB) only — NOT permitted in WMU 34/35, STU, TTB, DWTS, TWS, or CSA.',
                'unit_verdicts': unit_v,
            }

        dwts_allowed = raw in DWTS_TWS_CA_CODES
        is_liq = raw in CA_LIQUID_CODES
        is_react = raw in CA_REACTIVE_CODES
        is_acid = raw in CA_ACID_CODES
        is_high_org = (raw == '133')

        unit_v = {}
        for u in PERMITTED_UNITS:
            uc = u['code']
            if u['status'] == 'CLOSED':
                unit_v[uc] = ('CLOSED', 'Certified closed Nov 20, 2001')
            elif uc in ('DWTS', 'TWS'):
                if dwts_allowed:
                    unit_v[uc] = ('PERMITTED', 'Liquid washwater/stormwater service only; < 500 ppmw VOC')
                else:
                    unit_v[uc] = ('NOT_PERMITTED', f'CA {raw} not authorized for DWTS/TWS tank washwater systems')
            elif uc in ('WMU 34', 'WMU 35'):
                if is_react:
                    unit_v[uc] = ('CONDITIONAL', f'Reactive aqueous waste (CA {raw}) — requires treatment/stabilization to remove reactivity & free liquids and meet LDR before landfill')
                elif is_liq:
                    unit_v[uc] = ('CONDITIONAL', f'Liquid CA code ({raw}) — must be solidified/stabilized with zero free liquids (Paint Filter) & meet LDR, or lab-packed under 22 CCR 66264.316')
                else:
                    unit_v[uc] = ('PERMITTED', 'Must meet California/Federal LDR & contain no free liquids')
            elif uc == 'CSA':
                if is_react:
                    unit_v[uc] = ('NOT_PERMITTED', f'CSA Attachment A prohibits reactive wastes (CA {raw})')
                elif is_liq:
                    unit_v[uc] = _unit_verdict_with_proposed(
                        u, 'CONDITIONAL', f'Liquid CA code ({raw}) — requires independent secondary containment pallets & < 500 ppmw VOC'
                    )
                else:
                    unit_v[uc] = _unit_verdict_with_proposed(u, 'PERMITTED', 'Authorized in Attachment A (< 500 ppmw VOC)')
            elif uc in ('STU', 'TTB'):
                if is_acid:
                    unit_v[uc] = _unit_verdict_with_proposed(
                        u, 'CONDITIONAL', f'Strong acid liquid (CA {raw}) — STU/TTB prohibit pH < 1 waste (STU Bays 1–4 bar pH < 3 free liquids); < 500 ppmw VOC'
                    )
                elif is_high_org:
                    unit_v[uc] = _unit_verdict_with_proposed(
                        u, 'CONDITIONAL', 'CA 133 (>= 10% organic aqueous) — RCRA > 10% organics require containers or vacuum trucks & < 500 ppmw VOC'
                    )
                else:
                    unit_v[uc] = _unit_verdict_with_proposed(u, 'PERMITTED', 'Authorized in Attachment A (< 500 ppmw VOC)')
            else:  # DHSA / DSB
                unit_v[uc] = _unit_verdict_with_proposed(u, 'PERMITTED', 'Authorized in Attachment A (< 500 ppmw VOC)')

        fac_verdict = 'CONDITIONAL' if is_react else 'PERMITTED'
        return {
            'code': raw,
            'code_type': 'CA',
            'description': desc,
            'facility_verdict': fac_verdict,
            'reason': f'CA Code {raw} ({desc}) is authorized under DTSC Permit Attachment A (subject to unit physical-state & LDR rules).',
            'unit_verdicts': unit_v,
        }

    return {
        'code': raw,
        'code_type': 'UNKNOWN',
        'description': 'Unrecognized format',
        'facility_verdict': 'UNKNOWN',
        'reason': 'Enter standard RCRA codes (e.g. D001, F001, F020, U133), 3-digit CA codes (e.g. 132, 181, 611, 711), or keywords (dioxin, PCB, NORM, CERCLA, hydrazine, infectious).',
        'unit_verdicts': {u['code']: ('CLOSED' if u['status'] == 'CLOSED' else 'UNKNOWN', 'Unrecognized code format') for u in PERMITTED_UNITS},
    }


def _tokenize_waste_query(raw_query):
    """Parse multi-token waste queries preserving multi-word phrases, slashes, trailing periods, and CA/CWC prefixes."""
    work = str(raw_query or '').strip().upper()
    if not work:
        return []

    tokens = []
    # Extract multi-word phrases without discarding adjacent codes (e.g., "D008, 181, compressed gas")
    if 'COMPRESSED GAS' in work:
        work = re.sub(r'\bCOMPRESSED\s+GAS\b', ' ', work)
        tokens.append('COMPRESSED GAS')

    # Collapse "CWC 231" / "CA 231" / "CA: 231" into bare "231" before splitting
    work = re.sub(r'\b(?:CWC|CA)\s*[:\-]?\s*(\d{3})\b', r'\1', work)

    for piece in re.split(r'[\s,;|/]+', work):
        cleaned = piece.strip().strip('.,:;!?()[]')
        if cleaned:
            tokens.append(cleaned)
    return tokens


def check_waste_codes(query):
    """Evaluate single or multi-code queries and aggregate facility + per-unit admissibility."""
    raw_query = str(query or '').strip()
    if not raw_query:
        return {
            'query': '',
            'overall_verdict': 'EMPTY',
            'summary_message': 'Enter RCRA codes, CA Waste Codes, or hazard terms to validate permit admissibility.',
            'tokens': [],
            'unit_summary': [],
        }

    tokens_list = _tokenize_waste_query(raw_query)

    # Deduplicate preserving order
    seen = set()
    results = []
    for tok in tokens_list:
        tu = tok.upper()
        if tu in seen:
            continue
        seen.add(tu)
        eval_res = _evaluate_single_code(tu)
        if eval_res:
            results.append(eval_res)

    # Aggregate overall facility verdict (worst severity wins: PROHIBITED > NOT_LISTED > UNKNOWN > CONDITIONAL > PERMITTED)
    verdicts = [r['facility_verdict'] for r in results]
    if 'PROHIBITED' in verdicts:
        overall = 'PROHIBITED'
    elif 'NOT_LISTED' in verdicts:
        overall = 'NOT_LISTED'
    elif 'UNKNOWN' in verdicts and not any(v in ('PERMITTED', 'CONDITIONAL') for v in verdicts):
        overall = 'UNKNOWN'
    elif 'CONDITIONAL' in verdicts or any(r['code'] in RCRA_IGNITABLE_REACTIVE_CODES for r in results):
        overall = 'CONDITIONAL'
    else:
        overall = 'PERMITTED'

    unit_summary = []
    for u in PERMITTED_UNITS:
        uc = u['code']
        if u['status'] == 'CLOSED':
            unit_summary.append({'unit_num': u['unit_num'], 'code': uc, 'name': u['name'], 'status': u['status'], 'verdict': 'CLOSED', 'notes': 'Certified closed Nov 20, 2001 — zero wastes accepted'})
            continue

        u_statuses = []
        notes_list = []
        for r in results:
            st, msg = r['unit_verdicts'].get(uc, ('UNKNOWN', ''))
            u_statuses.append(st)
            if st in ('PROHIBITED', 'NOT_PERMITTED', 'CONDITIONAL') and msg not in notes_list:
                notes_list.append(f"{r['code']}: {msg}")

        if 'PROHIBITED' in u_statuses:
            uv = 'PROHIBITED'
        elif 'NOT_PERMITTED' in u_statuses:
            uv = 'NOT_PERMITTED'
        elif 'UNKNOWN' in u_statuses:
            uv = 'UNKNOWN'
        elif 'CONDITIONAL' in u_statuses:
            uv = 'CONDITIONAL'
        elif 'PROPOSED_PERMITTED' in u_statuses:
            uv = 'PROPOSED_PERMITTED'
            notes_list.append(results[0]['unit_verdicts'][uc][1] if results else '')
        else:
            uv = 'PERMITTED'
            notes_list.append(results[0]['unit_verdicts'][uc][1] if results else '')

        unit_summary.append({
            'unit_num': u['unit_num'],
            'code': uc,
            'name': u['name'],
            'status': u['status'],
            'verdict': uv,
            'notes': ' | '.join([n for n in notes_list if n]),
        })

    if overall == 'PROHIBITED':
        proh_codes = ', '.join(r['code'] for r in results if r['facility_verdict'] == 'PROHIBITED')
        summary_msg = f"FACILITY PROHIBITION: {proh_codes} cannot be accepted at any Clean Harbors Buttonwillow unit."
    elif overall == 'NOT_LISTED':
        nl_codes = ', '.join(r['code'] for r in results if r['facility_verdict'] == 'NOT_LISTED')
        summary_msg = f"NOT PERMITTED: {nl_codes} not found in 40 CFR 261 / DTSC Attachment A authorized code lists."
    elif overall == 'CONDITIONAL':
        summary_msg = 'CONDITIONAL ACCEPTANCE: Requires treatment/verification or unit restrictions (see Unit Breakdown below).'
    elif overall == 'UNKNOWN':
        summary_msg = 'Code format not recognized — use RCRA (D001, F001), 3-digit CA codes (132, 611, 711), or hazard keywords (CERCLA, NORM, PCB).'
    else:
        summary_msg = 'AUTHORIZED BY PERMIT ATTACHMENT A — Subject to LDR verification, VOC < 500 ppmw (non-landfill), and compatible unit selection.'

    return {
        'query': raw_query,
        'overall_verdict': overall,
        'summary_message': summary_msg,
        'tokens': results,
        'unit_summary': unit_summary,
    }


def warm_compliance_caches_async():
    """Pre-warm Excel tonnage and permit document caches in a daemon thread."""
    global _WARMUP_STARTED
    with _WARMUP_LOCK:
        if _WARMUP_STARTED:
            return
        _WARMUP_STARTED = True

    def _worker():
        try:
            _parse_excel_workbook_cached(DEFAULT_TONNAGE_REPORT_PATH)
        except Exception:
            pass
        try:
            get_permit_document_catalog()
        except Exception:
            pass

    t = threading.Thread(target=_worker, name='compliance-cache-warmup', daemon=True)
    t.start()


if os.environ.get('DISABLE_COMPLIANCE_WARMUP') != '1':
    warm_compliance_caches_async()
