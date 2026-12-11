"""DTSC General Inspection Readiness & Audit Hub service layer for Site 68BL.

Tracks the 21 non-PII items from Buttonwillow's DTSC General Inspection Document Request
(official items #1 and #3-#22; Item #2 Personnel Training is intentionally omitted so no
employee credentials, names, or HR records are stored in the application).

Never scans or crawls the I: network drive. Combines:
- 8 live SQLite operational extracts + Item #5 Manifest Audit Traceability Lookup
- 13 structured readiness checklist items with due-date gap alerts, plain-text storage
  references, N/A attestations, and optional manual uploads stored in <UPLOADS_DIR>/compliance_dtsc/
- 1-click DTSC Inspection Readiness Packet (ZIP) bundling a styled Excel checklist summary,
  live SQLite CSV extracts, and manually uploaded PDFs/documents.
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
import uuid
import zipfile
from datetime import date, datetime, timedelta

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill

import shared_state

ALLOWED_DTSC_STATUSES = ("READY", "DUE_SOON", "MISSING", "NA_VERIFIED", "NEEDS_REVIEW")
ALLOWED_UPLOAD_EXTENSIONS = (".pdf", ".png", ".jpg", ".jpeg", ".xlsx", ".xls", ".csv", ".doc", ".docx")
MAX_DTSC_UPLOAD_BYTES = 25 * 1024 * 1024  # 25 MB

CATEGORY_LABELS = {
    "STU_TREATMENT": "STU & Treatment",
    "MANIFESTS_INVENTORY": "Manifests & DHSA",
    "TANKS_INSPECTIONS": "Tanks & Inspections",
    "MONITORING_REPORTS": "Monitoring & Aerial",
    "PLANS_CERTIFICATIONS": "Plans & Certifications",
    "INCIDENTS_EXCEPTIONS": "Exceptions & Incidents",
}

LIVE_EXPORT_ITEM_NUMS = (1, 9, 11, 12, 13, 14, 16)

DHSA_PERMITTED_DRUM_CAP = 1670
DHSA_PERMITTED_GAL_CAP = 91850

# Legacy 1996 / pre-audit citation strings mapped by item_num for idempotent DB upgrades
_LEGACY_CITATIONS_BY_ITEM = {
    1: "DTSC General Inspection #1",
    3: "Part B Section 5.2",
    4: "Part B Page 5-11, Section 5.3",
    10: "22 CCR 66264.73(b)(9), Permit Section II.Q",
    11: "22 CCR 66268.50 (1-Year Storage Limit)",
    12: "DTSC General Inspection #12",
    13: "DTSC General Inspection #13",
    14: "DTSC General Inspection #14",
    15: "22 CCR 66264.72(c), Permit I.L.7",
    16: "22 CCR 66264.72(d-f), Permit II.K.9",
    17: "22 CCR 66264.76, Permit I.L.8",
    18: "22 CCR 66264.77, 66264.56(j), 66264.73(b)(4), Permit II.J.7 / II.K.5.d",
    19: "Permit Section V.B.8; VII.D.3",
    20: "Permit Requirement VII.D.5",
    21: "22 CCR 66264.75, Permit I.L.9",
    22: "Permit Requirement V.A; V.C.5; VII.D.5",
}
_LEGACY_ITEM1_STORAGE = "Live in Operations Hub -> STU Put Pile Map (/stu/hub?view=put_piles)"

# Official 21 non-PII DTSC General Inspection items (Item #2 Personnel Training omitted by design)
DTSC_INSPECTION_SEED_ITEMS = [
    {
        "item_num": 1,
        "title": "Staged Treated Waste on WMU 34 / 35 Pending Analytical Results",
        "requirement_text": (
            "List and map of treated hazardous waste currently staged on top of landfills 34 and/or 35 "
            "pending analytical results, including first STU treatment date and associated manifest number(s)."
        ),
        "citation": "DTSC General Inspection #1 | 2026 Permit Part IV WMU 34 Cond. 9 (Under Appeal — WMU 34 Staging Authorized While Appealed)",
        "category": "STU_TREATMENT",
        "data_mode": "LIVE_DB",
        "cadence_days": 0,
        "default_status": "READY",
        "default_owner": "STU / Lab",
        "default_storage": "Live in Operations Hub -> STU Put Pile Map (/stu/hub?view=put_piles) — WMU 34 Cond. 9 under appeal (staging authorized while appealed)",
    },
    {
        "item_num": 3,
        "title": "Daily & Weekly Inspection Forms (Last 3 Months)",
        "requirement_text": "Copies of daily and weekly facility/unit inspection forms covering the last three months.",
        "citation": "2026 Permit Part IV (STU Cond. 13/15; DHSA Cond. 12) & Part B Sec. 5.2",
        "category": "TANKS_INSPECTIONS",
        "data_mode": "CHECKLIST",
        "cadence_days": 90,
        "default_status": "NEEDS_REVIEW",
        "default_owner": "Compliance / Ops",
        "default_storage": "",
    },
    {
        "item_num": 4,
        "title": "Tank Certifications & Annual Dirty Water Tank Condition Assessment",
        "requirement_text": (
            "Latest PE tank certifications for the Dirty Water Tank (DWTS) and leachate tanks, plus latest "
            "annual internal tank condition assessment for the Dirty Water Tank (cracks, leaks, corrosion, erosion)."
        ),
        "citation": "22 CCR 66264.192/.195(e), 2026 Permit Part IV (DWTS/TWS Cond. 4; STU Cond. 16 — 45-Day Submittal) & Part B Sec. 5.3",
        "category": "TANKS_INSPECTIONS",
        "data_mode": "CHECKLIST",
        "cadence_days": 365,
        "default_status": "NEEDS_REVIEW",
        "default_owner": "Compliance / Engineering",
        "default_storage": "",
    },
    {
        "item_num": 5,
        "title": "Manifest Traceability Packet (Profile, LDR, Fingerprint, STU, Lab & Grid)",
        "requirement_text": (
            "Waste profile, LDR form, fingerprint testing, daily STU treatment processing record, "
            "post-treatment analytical data, and landfill disposal location for specific requested manifests."
        ),
        "citation": "DTSC General Inspection #5",
        "category": "MANIFESTS_INVENTORY",
        "data_mode": "LIVE_LOOKUP",
        "cadence_days": 0,
        "default_status": "READY",
        "default_owner": "Lab / Waste Acceptance",
        "default_storage": "Live Manifest Audit Lookup Tool (top of this tab) + WIN / Lab Files",
    },
    {
        "item_num": 6,
        "title": "Major Equipment Replaced or Repaired for Permitted Units (Last Year)",
        "requirement_text": "Records of any major equipment replaced or repaired for any permitted units in the last 12 months, if any.",
        "citation": "DTSC General Inspection #6",
        "category": "TANKS_INSPECTIONS",
        "data_mode": "CHECKLIST",
        "cadence_days": 365,
        "default_status": "NEEDS_REVIEW",
        "default_owner": "Maintenance / Compliance",
        "default_storage": "",
    },
    {
        "item_num": 7,
        "title": "Permitted Units Closed or Taken Out of Service (Last Year)",
        "requirement_text": "List of any permitted units closed or taken out of service in the last 12 months, if any.",
        "citation": "DTSC General Inspection #7",
        "category": "PLANS_CERTIFICATIONS",
        "data_mode": "CHECKLIST",
        "cadence_days": 365,
        "default_status": "NEEDS_REVIEW",
        "default_owner": "Compliance",
        "default_storage": "Permit Units 1-11 reference in Our Permit & Binder tab (WMU 28 & 33 closed Nov 2001)",
    },
    {
        "item_num": 8,
        "title": "Latest Contingency Plan",
        "requirement_text": "Current facility Contingency Plan and Quick Reference Guide.",
        "citation": "22 CCR 66264 Subpart D",
        "category": "PLANS_CERTIFICATIONS",
        "data_mode": "CHECKLIST",
        "cadence_days": 365,
        "default_status": "NEEDS_REVIEW",
        "default_owner": "Compliance",
        "default_storage": "",
    },
    {
        "item_num": 9,
        "title": "Hazardous Waste Manifests — Last Month (Off-Site Received & On-Site Generated)",
        "requirement_text": (
            "Hazardous waste manifests for the last month (or inspector-specified month) for waste received "
            "from off-site and for waste generated on-site."
        ),
        "citation": "22 CCR 66264.71",
        "category": "MANIFESTS_INVENTORY",
        "data_mode": "HYBRID",
        "cadence_days": 30,
        "default_status": "READY",
        "default_owner": "Receiving / Shipping",
        "default_storage": "Off-site received manifests live in SQLite; attach/note on-site generated manifest binder",
    },
    {
        "item_num": 10,
        "title": "Waste Minimization Certification (Last Year)",
        "requirement_text": "Signed annual Waste Minimization Certification for the previous calendar year.",
        "citation": "22 CCR 66264.73(b)(9), 2026 Permit Part III Sec. 4 & Part VII Sec. 1 (Annual)",
        "category": "PLANS_CERTIFICATIONS",
        "data_mode": "CHECKLIST",
        "cadence_days": 365,
        "default_status": "NEEDS_REVIEW",
        "default_owner": "Compliance",
        "default_storage": "",
    },
    {
        "item_num": 11,
        "title": "Most Recent Hazardous Waste Container Inventory at DHSA",
        "requirement_text": "Most recent list of hazardous waste stored in containers at the Drum Handling and Storage Area (DHSA).",
        "citation": "22 CCR 66268.50 (1-Yr Limit) & 2026 Permit Part IV Unit 4 DHSA (1,670-Drum / 91,850-Gal Cap)",
        "category": "MANIFESTS_INVENTORY",
        "data_mode": "LIVE_DB",
        "cadence_days": 0,
        "default_status": "READY",
        "default_owner": "STU / Lab",
        "default_storage": "Live in Operations Hub -> STU Yard Inventory (/stu/hub?view=inventory)",
    },
    {
        "item_num": 12,
        "title": "Daily Processing Records for STU (Last 3 Months)",
        "requirement_text": "Daily processing records for the Stabilization Treatment Unit (STU) covering the last three months.",
        "citation": "2026 Permit Part V (LDR Option A/B & Treatment Process Verification, pp. 51–53)",
        "category": "STU_TREATMENT",
        "data_mode": "HYBRID",
        "cadence_days": 90,
        "default_status": "READY",
        "default_owner": "STU / Lab",
        "default_storage": "Live VPI Disposals & Put Pile snapshots in SQLite; optional signed daily sheets upload",
    },
    {
        "item_num": 13,
        "title": "Waste Needing >1 Treatment in STU (Last 12 Months)",
        "requirement_text": "List of hazardous waste that needed more than 1 treatment in the STU in the last year, with manifest(s) and treatment dates.",
        "citation": "2026 Permit Part V (LDR Option A/B Verification Failures & Retreatment Log, pp. 51–53)",
        "category": "STU_TREATMENT",
        "data_mode": "LIVE_DB",
        "cadence_days": 365,
        "default_status": "READY",
        "default_owner": "STU / Lab",
        "default_storage": "Live in Operations Hub -> STU Retreat Audit Trail (/stu/audit_trail)",
    },
    {
        "item_num": 14,
        "title": "Waste Failing Treatment Verification Analysis (Last 12 Months)",
        "requirement_text": "List of hazardous waste that failed treatment verification analysis in the last year, with manifest(s) and treatment dates.",
        "citation": "2026 Permit Part V (LDR Verification Failures & 100% Batch Load Re-Testing, pp. 51–53)",
        "category": "STU_TREATMENT",
        "data_mode": "LIVE_DB",
        "cadence_days": 365,
        "default_status": "READY",
        "default_owner": "Lab / STU",
        "default_storage": "Live from STU Put Pile TCLP Lab Samples & Drum Lab Queue",
    },
    {
        "item_num": 15,
        "title": "Unresolved Manifest Discrepancies (Last 3 Months) & DTSC Letters",
        "requirement_text": (
            "Significant hazardous waste manifest discrepancies discovered and not resolved in the last three months "
            "and corresponding notification letters to DTSC."
        ),
        "citation": "22 CCR 66264.72(c), 66270.30(l)(7), 2026 Permit Part IV (STU Cond. 19) & Part V Cond. 22",
        "category": "INCIDENTS_EXCEPTIONS",
        "data_mode": "CHECKLIST",
        "cadence_days": 90,
        "default_status": "NEEDS_REVIEW",
        "default_owner": "Compliance / Receiving",
        "default_storage": "",
    },
    {
        "item_num": 16,
        "title": "Off-Site Hazardous Waste Rejected by Clean Harbors (Last 6 Months)",
        "requirement_text": "Hazardous waste shipped to Clean Harbors Buttonwillow from an off-site source and rejected in the last six months.",
        "citation": "22 CCR 66264.72(d)-(f) & WAP Rev 8 Sec. 3.4.4",
        "category": "INCIDENTS_EXCEPTIONS",
        "data_mode": "HYBRID",
        "cadence_days": 180,
        "default_status": "READY",
        "default_owner": "Receiving / Compliance",
        "default_storage": "Live from Yellow Entry / Receiving Rejected Loads (truck_logs) + optional rejection letters",
    },
    {
        "item_num": 17,
        "title": "Unmanifested Waste Reports (Last 6 Months) & DTSC Letters",
        "requirement_text": (
            "Any hazardous wastes received from off-site without an accompanying hazardous waste manifest "
            "in the last six months and corresponding letter to DTSC."
        ),
        "citation": "22 CCR 66264.76, 66270.30(l)(8) & 2026 Permit Part VII Sec. 1",
        "category": "INCIDENTS_EXCEPTIONS",
        "data_mode": "CHECKLIST",
        "cadence_days": 180,
        "default_status": "NEEDS_REVIEW",
        "default_owner": "Compliance / Receiving",
        "default_storage": "",
    },
    {
        "item_num": 18,
        "title": "Incident Reports (Releases, Fires, Explosions, Contingency Plan) — Last 6 Months",
        "requirement_text": (
            "Reports of any releases, fires, or explosions in the last 6 months, and any incidents requiring "
            "implementation of the contingency plan."
        ),
        "citation": "22 CCR 66264.56(j), 66270.30(l)(6) (24-Hr Oral / 5-Day Written) & 2026 Permit Part VII Sec. 1",
        "category": "INCIDENTS_EXCEPTIONS",
        "data_mode": "CHECKLIST",
        "cadence_days": 180,
        "default_status": "NEEDS_REVIEW",
        "default_owner": "Safety / Compliance",
        "default_storage": "",
    },
    {
        "item_num": 19,
        "title": "Latest Vadose Zone Monitoring Report",
        "requirement_text": "Most recent vadose zone monitoring report submitted per permit schedule.",
        "citation": "2026 Permit Part III Sec. 3 & Part V Conds. 4–5 (Soil / Soil Gas / Vadose, 30-Day Report)",
        "category": "MONITORING_REPORTS",
        "data_mode": "CHECKLIST",
        "cadence_days": 180,
        "default_status": "NEEDS_REVIEW",
        "default_owner": "Compliance",
        "default_storage": "",
    },
    {
        "item_num": 20,
        "title": "Latest Annual Color Aerial Photograph of Active Portion",
        "requirement_text": "Most recent annual color aerial photograph of the active portion of the facility.",
        "citation": "2026 Permit Part IV (WMU 34 Cond. 15; WMU 35 Cond. 15–16; WMU 28/33 Cond. 3 — PE Photo Log & Survey)",
        "category": "MONITORING_REPORTS",
        "data_mode": "CHECKLIST",
        "cadence_days": 365,
        "default_status": "NEEDS_REVIEW",
        "default_owner": "Compliance",
        "default_storage": "",
    },
    {
        "item_num": 21,
        "title": "Annual Report",
        "requirement_text": "Latest Hazardous Waste Facility Annual Report (submitted by March 1 each year).",
        "citation": "22 CCR 66264.75 & 2026 Permit Part VII Sec. 1 (Due March 1 w/ Annual PE Inspection Report)",
        "category": "PLANS_CERTIFICATIONS",
        "data_mode": "CHECKLIST",
        "cadence_days": 365,
        "default_status": "NEEDS_REVIEW",
        "default_owner": "Compliance",
        "default_storage": "",
    },
    {
        "item_num": 22,
        "title": "Latest Groundwater Monitoring Report",
        "requirement_text": "Most recent semi-annual / annual Groundwater Monitoring Report.",
        "citation": "2026 Permit Part V Cond. 2, Part VII Sec. 1 (Semi-Annual Feb/Aug) & Tables V-1 to V-4",
        "category": "MONITORING_REPORTS",
        "data_mode": "CHECKLIST",
        "cadence_days": 180,
        "default_status": "NEEDS_REVIEW",
        "default_owner": "Compliance",
        "default_storage": "",
    },
]

SEED_BY_NUM = {item["item_num"]: item for item in DTSC_INSPECTION_SEED_ITEMS}


def _now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _parse_iso_date(val: str | None) -> date | None:
    if not val:
        return None
    s = str(val).strip()[:10]
    try:
        return datetime.strptime(s, "%Y-%m-%d").date()
    except ValueError:
        return None


def _get_dtsc_uploads_dir() -> str:
    base_uploads = getattr(shared_state, "UPLOADS_DIR", os.path.join(shared_state.APP_DIR, "uploads"))
    return os.path.join(base_uploads, "compliance_dtsc")


import threading as _dtsc_threading
_DTSC_SCHEMA_LOCK = _dtsc_threading.Lock()
_DTSC_INITIALIZED_DBS: set[str] = set()


def _dtsc_db_key(conn) -> str:
    try:
        for _, name, db_file in conn.execute("PRAGMA database_list").fetchall():
            if name == "main" and db_file:
                abs_p = os.path.abspath(db_file)
                try:
                    st = os.stat(abs_p)
                    return f"{abs_p}|{st.st_ino}|{st.st_ctime_ns}"
                except OSError:
                    return abs_p
    except Exception:
        pass
    return ""


def ensure_dtsc_schema_and_seed(conn, commit: bool = True) -> None:
    """Create DTSC inspection tables and idempotently seed the 21 non-PII items (cached per DB path)."""
    db_key = _dtsc_db_key(conn)
    if db_key and db_key in _DTSC_INITIALIZED_DBS:
        return
    with _DTSC_SCHEMA_LOCK:
        if db_key and db_key in _DTSC_INITIALIZED_DBS:
            return
        # Fast read-only check so GET /compliance never acquires an unnecessary write lock
        try:
            tbls = {
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' "
                    "AND name IN ('dtsc_inspection_items', 'dtsc_inspection_docs')"
                ).fetchall()
            }
            if len(tbls) == 2:
                cnt_row = conn.execute("SELECT COUNT(*) FROM dtsc_inspection_items WHERE item_num != 2").fetchone()
                has_item2 = conn.execute("SELECT 1 FROM dtsc_inspection_items WHERE item_num = 2 LIMIT 1").fetchone()
                cur_cits = {
                    int(r[0]): (str(r[1] or ""), str(r[2] or ""))
                    for r in conn.execute("SELECT item_num, citation, storage_location FROM dtsc_inspection_items").fetchall()
                }
                needs_cit_upgrade = any(
                    cur_cits.get(inum, ("", ""))[0] == old_cit
                    for inum, old_cit in _LEGACY_CITATIONS_BY_ITEM.items()
                ) or (cur_cits.get(1, ("", ""))[1] == _LEGACY_ITEM1_STORAGE)
                if (
                    cnt_row
                    and int(cnt_row[0]) >= len(DTSC_INSPECTION_SEED_ITEMS)
                    and not has_item2
                    and not needs_cit_upgrade
                ):
                    if db_key:
                        _DTSC_INITIALIZED_DBS.add(db_key)
                    return
        except Exception:
            pass

        conn.execute("""
            CREATE TABLE IF NOT EXISTS dtsc_inspection_items (
                item_num INTEGER PRIMARY KEY,
                title TEXT NOT NULL,
                requirement_text TEXT NOT NULL,
                citation TEXT DEFAULT '',
                category TEXT NOT NULL,
                data_mode TEXT NOT NULL,
                cadence_days INTEGER DEFAULT 365,
                status TEXT DEFAULT 'NEEDS_REVIEW',
                owner TEXT DEFAULT '',
                doc_date TEXT DEFAULT '',
                due_date TEXT DEFAULT '',
                storage_location TEXT DEFAULT '',
                notes TEXT DEFAULT '',
                verified_at TEXT DEFAULT '',
                updated_at TEXT DEFAULT ''
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS dtsc_inspection_docs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                item_num INTEGER NOT NULL,
                original_filename TEXT NOT NULL,
                stored_rel_path TEXT NOT NULL,
                mime_type TEXT DEFAULT 'application/pdf',
                file_size_bytes INTEGER DEFAULT 0,
                doc_label TEXT DEFAULT '',
                effective_date TEXT DEFAULT '',
                uploaded_at TEXT NOT NULL
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_dtsc_docs_item ON dtsc_inspection_docs (item_num, id DESC)")

        # Ensure Item #2 (Personnel Training) is never present
        conn.execute("DELETE FROM dtsc_inspection_items WHERE item_num = 2")

        now_s = _now_str()
        for item in DTSC_INSPECTION_SEED_ITEMS:
            conn.execute(
                """
                INSERT OR IGNORE INTO dtsc_inspection_items (
                    item_num, title, requirement_text, citation, category, data_mode,
                    cadence_days, status, owner, doc_date, due_date, storage_location,
                    notes, verified_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '', '', ?, '', '', ?)
                """,
                (
                    item["item_num"],
                    item["title"],
                    item["requirement_text"],
                    item["citation"],
                    item["category"],
                    item["data_mode"],
                    item["cadence_days"],
                    item["default_status"],
                    item["default_owner"],
                    item["default_storage"],
                    now_s,
                ),
            )
            # Idempotently upgrade unmodified legacy 1996 permit citations to 2026 Permit 2025/26-HWM-10
            legacy_cit = _LEGACY_CITATIONS_BY_ITEM.get(item["item_num"])
            if legacy_cit:
                conn.execute(
                    """
                    UPDATE dtsc_inspection_items
                    SET citation = ?, requirement_text = ?
                    WHERE item_num = ? AND citation = ?
                    """,
                    (item["citation"], item["requirement_text"], item["item_num"], legacy_cit),
                )
            if item["item_num"] == 1:
                conn.execute(
                    """
                    UPDATE dtsc_inspection_items
                    SET storage_location = ?
                    WHERE item_num = 1 AND storage_location = ?
                    """,
                    (item["default_storage"], _LEGACY_ITEM1_STORAGE),
                )
        if commit:
            conn.commit()
        if db_key:
            _DTSC_INITIALIZED_DBS.add(db_key)


def _parse_manifests_json(raw: str | None) -> str:
    if not raw:
        return ""
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            return ", ".join(str(x).strip() for x in parsed if str(x).strip())
    except Exception:
        pass
    return str(raw).strip()


# ---------------------------------------------------------------------------
# LIVE SQLITE QUERIES FOR ITEMS #1, #9, #11, #12, #13, #14, #16
# ---------------------------------------------------------------------------

def _default_date_window(item_num: int, ref_date: date) -> tuple[str, str]:
    end_str = ref_date.isoformat()
    if item_num == 9:
        start_str = (ref_date - timedelta(days=30)).isoformat()
    elif item_num == 12:
        start_str = (ref_date - timedelta(days=90)).isoformat()
    elif item_num == 16:
        start_str = (ref_date - timedelta(days=180)).isoformat()
    elif item_num in (13, 14):
        start_str = (ref_date - timedelta(days=365)).isoformat()
    else:
        start_str = ""
    return start_str, end_str


def get_live_item_dataset(
    conn,
    item_num: int,
    start_date: str | None = None,
    end_date: str | None = None,
    reference_date: date | None = None,
) -> dict:
    """Query live SQLite operational records for DTSC items 1, 9, 11, 12, 13, 14, or 16."""
    ref_d = reference_date or date.today()
    def_start, def_end = _default_date_window(item_num, ref_d)
    s_date = (start_date or def_start).strip()
    e_date = (end_date or def_end).strip()

    if item_num == 1:
        # Staged treated hazardous waste on WMU 34 / 35 pending analytical results
        rows = []
        piles = conn.execute(
            """
            SELECT id, pad_name, slot_code, grid_location, batch_number, batch_label,
                   track_no, weight_tons, manifests_json, waste_codes, generator_summary,
                   status, retreat_count, created_at, notes
            FROM stu_put_piles
            WHERE COALESCE(is_active_on_pad, 1) = 1
              AND UPPER(COALESCE(status, 'PENDING_LAB')) IN ('PENDING_LAB', 'FAIL_RETREAT', 'RETREAT_REQUIRED')
            ORDER BY created_at ASC, id ASC
            """
        ).fetchall()
        for p in piles:
            rows.append(
                {
                    "Source": "STU Put Pile Map",
                    "Pad / Grid": f"{p['pad_name'] or 'WMU 34'} ({p['slot_code'] or p['grid_location'] or 'Unassigned'})",
                    "Batch / Track #": p["batch_label"] or p["batch_number"] or p["track_no"] or "",
                    "First STU Treat Date": str(p["created_at"] or "")[:10],
                    "Manifest(s)": _parse_manifests_json(p["manifests_json"]),
                    "Waste Codes": p["waste_codes"] or "",
                    "Weight (Tons)": round(float(p["weight_tons"] or 0.0), 2),
                    "Status": p["status"] or "PENDING_LAB",
                    "Retreats": int(p["retreat_count"] or 0),
                }
            )
        # Also include any unplaced PUT PILE rows in drum_inventory not already linked
        placed_tracks = {str(p["track_no"] or "").strip().upper() for p in piles if p["track_no"]}
        vpi_piles = conn.execute(
            """
            SELECT track_no, inb_prof, manifest, weight, import_date, location, status
            FROM drum_inventory
            WHERE (UPPER(COALESCE(process_type, '')) LIKE '%PUT PILE%' OR UPPER(COALESCE(location, '')) LIKE '%PUT PILE%')
              AND UPPER(COALESCE(status, '')) NOT IN ('DISPOSED', 'RELEASED', 'DELETED', 'VOID')
            ORDER BY import_date ASC, id ASC
            """
        ).fetchall()
        for v in vpi_piles:
            tr = str(v["track_no"] or "").strip().upper()
            if tr and tr in placed_tracks:
                continue
            wt_lbs = float(v["weight"] or 0.0)
            rows.append(
                {
                    "Source": "WIN VPI Put Pile",
                    "Pad / Grid": v["location"] or "WMU 34/35 Staging",
                    "Batch / Track #": v["track_no"] or "",
                    "First STU Treat Date": str(v["import_date"] or "")[:10],
                    "Manifest(s)": v["manifest"] or "",
                    "Waste Codes": v["inb_prof"] or "",
                    "Weight (Tons)": round(wt_lbs / 2000.0, 2) if wt_lbs > 50 else round(wt_lbs, 2),
                    "Status": v["status"] or "STAGED",
                    "Retreats": 0,
                }
            )
        total_tons = round(sum(float(r["Weight (Tons)"] or 0.0) for r in rows), 2)
        return {
            "item_num": 1,
            "title": SEED_BY_NUM[1]["title"],
            "columns": ["Source", "Pad / Grid", "Batch / Track #", "First STU Treat Date", "Manifest(s)", "Waste Codes", "Weight (Tons)", "Status", "Retreats"],
            "rows": rows,
            "summary": (
                f"{len(rows)} active staged treated batch(es) pending lab ({total_tons:,.2f} tons) "
                "— WMU 34 Cond. 9 under appeal (staging authorized)"
            ),
            "date_window": {"start_date": "", "end_date": ref_d.isoformat(), "supports_dates": False},
            "quick_link": "/stu/hub?view=put_piles",
            "quick_link_label": "Open STU Put Pile Map",
        }

    if item_num == 9:
        # Hazardous waste manifests for the last month / custom range (off-site received)
        rows = []
        trucks = conn.execute(
            """
            SELECT date_received, manifest_number, profile_number, load_number, truck_id,
                   container_type, net_weight, gross_weight, exit_weight, cell_location,
                   grid_location, test_status
            FROM truck_logs
            WHERE date_received BETWEEN ? AND ?
              AND TRIM(COALESCE(manifest_number, '')) != ''
              AND UPPER(COALESCE(test_status, '')) NOT IN ('VOID', 'VOIDED', 'REJECTED')
            ORDER BY date_received DESC, id DESC
            """,
            (s_date, e_date),
        ).fetchall()
        from domain_metrics import compute_ticket_tons_and_lbs
        seen_keys = set()
        for t in trucks:
            mf = str(t["manifest_number"] or "").strip().upper()
            tons, _ = compute_ticket_tons_and_lbs(
                t["net_weight"], t["gross_weight"], t["exit_weight"], t["test_status"]
            )
            tons = round(tons, 2)
            rows.append(
                {
                    "Date Received": t["date_received"] or "",
                    "Manifest #": mf,
                    "Direction": "Off-Site Received (Bulk/Scale)",
                    "Profile #": t["profile_number"] or "",
                    "Container / Mode": t["container_type"] or "Bulk",
                    "Net Weight (Tons)": tons,
                    "Cell / Location": f"{t['cell_location'] or ''} {t['grid_location'] or ''}".strip(),
                    "Status": t["test_status"] or "RECEIVED",
                }
            )
            seen_keys.add((mf, str(t["profile_number"] or "").strip().upper()))

        drums = conn.execute(
            """
            SELECT import_date, manifest, inb_prof, COUNT(*) AS cnt, SUM(COALESCE(weight, 0)) AS total_lbs,
                   MAX(location) AS loc, MAX(status) AS st
            FROM drum_inventory
            WHERE SUBSTR(COALESCE(import_date, ''), 1, 10) BETWEEN ? AND ?
              AND TRIM(COALESCE(manifest, '')) != ''
            GROUP BY import_date, TRIM(UPPER(manifest)), TRIM(UPPER(inb_prof))
            ORDER BY import_date DESC
            """,
            (s_date, e_date),
        ).fetchall()
        for d in drums:
            mf = str(d["manifest"] or "").strip().upper()
            prof = str(d["inb_prof"] or "").strip().upper()
            if (mf, prof) in seen_keys:
                continue
            rows.append(
                {
                    "Date Received": str(d["import_date"] or "")[:10],
                    "Manifest #": mf,
                    "Direction": f"Off-Site Received (DHSA Drums x{d['cnt']})",
                    "Profile #": prof,
                    "Container / Mode": "Drum / Container",
                    "Net Weight (Tons)": round(float(d["total_lbs"] or 0.0) / 2000.0, 2),
                    "Cell / Location": d["loc"] or "DHSA",
                    "Status": d["st"] or "STORED",
                }
            )
        unique_mfs = len({r["Manifest #"] for r in rows if r["Manifest #"]})
        return {
            "item_num": 9,
            "title": SEED_BY_NUM[9]["title"],
            "columns": ["Date Received", "Manifest #", "Direction", "Profile #", "Container / Mode", "Net Weight (Tons)", "Cell / Location", "Status"],
            "rows": rows,
            "summary": f"{unique_mfs} unique off-site manifest(s) ({len(rows)} receipt line(s)) from {s_date} to {e_date}",
            "date_window": {"start_date": s_date, "end_date": e_date, "supports_dates": True},
            "quick_link": "/yellow_entry",
            "quick_link_label": "Open Yellow Entry Log",
        }

    if item_num == 11:
        # Most recent list of hazardous waste stored in containers at DHSA
        drums = conn.execute(
            """
            SELECT track_no, inb_prof, manifest, job_id, process_type, weight, age,
                   voc_ppm, ph, location, status, import_date, final_tag_code
            FROM drum_inventory
            WHERE UPPER(COALESCE(status, '')) NOT IN ('DISPOSED', 'SHIPPED', 'DELETED', 'VOID', 'VOIDED', 'PROCESSED', 'REMOVED')
              AND UPPER(COALESCE(process_type, '')) NOT LIKE '%PUT PILE%'
            ORDER BY COALESCE(age, 0) DESC, id DESC
            """
        ).fetchall()
        rows = []
        near_limit = 0
        over_limit = 0
        voc_over_500 = 0
        for d in drums:
            try:
                age_val = int(float(d["age"] or 0))
            except (ValueError, TypeError):
                age_val = 0
            if age_val <= 0 and d["import_date"]:
                try:
                    imp_d = date.fromisoformat(str(d["import_date"])[:10])
                    age_val = max(0, (ref_d - imp_d).days)
                except ValueError:
                    pass
            if age_val >= 365:
                over_limit += 1
                age_flag = "OVER 365d LIMIT"
            elif age_val >= 330:
                near_limit += 1
                age_flag = "APPROACHING 1-YR"
            else:
                age_flag = "OK"
            try:
                voc_num = float(d["voc_ppm"]) if d["voc_ppm"] is not None and str(d["voc_ppm"]).strip() != "" else None
            except (ValueError, TypeError):
                voc_num = None
            if voc_num is not None and voc_num >= 500.0:
                voc_over_500 += 1
            rows.append(
                {
                    "Track #": d["track_no"] or "",
                    "Profile #": d["inb_prof"] or "",
                    "Manifest #": d["manifest"] or "",
                    "Location": d["location"] or "DHSA",
                    "Process Type": d["process_type"] or "",
                    "Weight (lbs)": round(float(d["weight"] or 0.0), 1),
                    "Storage Age (Days)": age_val,
                    "1-Yr Storage Check": age_flag,
                    "VOC (ppm)": d["voc_ppm"] if d["voc_ppm"] is not None else "",
                    "Status": d["status"] or "",
                    "Tag Code": d["final_tag_code"] or "",
                }
            )
        cap_pct = round((len(rows) / float(DHSA_PERMITTED_DRUM_CAP)) * 100.0, 1)
        over_capacity = max(0, len(rows) - DHSA_PERMITTED_DRUM_CAP)
        summary = f"{len(rows):,} / {DHSA_PERMITTED_DRUM_CAP:,} active container(s) in DHSA ({cap_pct:.1f}% of 1,670-drum cap)"
        if over_capacity:
            summary += f" | CRITICAL: +{over_capacity} OVER 1,670-DRUM CAP"
        if voc_over_500:
            summary += f" | CRITICAL: {voc_over_500} >= 500 ppmw VOC"
        if over_limit:
            summary += f" | CRITICAL: {over_limit} >= 365 days"
        elif near_limit:
            summary += f" | CAUTION: {near_limit} >= 330 days"
        return {
            "item_num": 11,
            "title": SEED_BY_NUM[11]["title"],
            "columns": ["Track #", "Profile #", "Manifest #", "Location", "Process Type", "Weight (lbs)", "Storage Age (Days)", "1-Yr Storage Check", "VOC (ppm)", "Status", "Tag Code"],
            "rows": rows,
            "summary": summary,
            "gap_counts": {
                "over_365": over_limit,
                "near_330": near_limit,
                "over_capacity": over_capacity,
                "voc_over_500": voc_over_500,
                "capacity_pct": cap_pct,
            },
            "date_window": {"start_date": "", "end_date": ref_d.isoformat(), "supports_dates": False},
            "quick_link": "/stu/hub?view=inventory",
            "quick_link_label": "Open DHSA Yard Inventory",
        }

    if item_num == 12:
        # STU Daily Processing Records for the last 3 months (using authoritative VPI deduplication per date)
        rows = []
        from tonnage_services import get_authoritative_vpi_disposals_by_date
        auth_vpi = get_authoritative_vpi_disposals_by_date(conn, s_date, e_date, end_exclusive=False)
        for _d, entry in sorted(auth_vpi.items(), reverse=True):
            for r in entry.get("rows", []):
                rows.append(
                    {
                        "Processing Date": str(r.get("processed_date") or "")[:10],
                        "Source": "STU VPI Disposal Log",
                        "Track / Batch #": r.get("track_no") or "",
                        "Manifest #": r.get("manifest") or "",
                        "Profile / Waste": r.get("inb_prof") or "",
                        "Process / Category": f"{r.get('process_type') or ''} ({r.get('item_category') or ''})".strip(),
                        "Weight (Tons)": round(float(r.get("weight_tons") or 0.0), 2),
                        "VOC (ppm)": r.get("voc_ppm") if r.get("voc_ppm") is not None else "",
                        "Location / Grid": r.get("last_location") or "",
                    }
                )
        pile_rows = conn.execute(
            """
            SELECT created_at, batch_label, batch_number, track_no, manifests_json,
                   waste_codes, source_type, weight_tons, status, landfill_grid, operator_initials
            FROM stu_put_piles
            WHERE SUBSTR(COALESCE(created_at, ''), 1, 10) BETWEEN ? AND ?
            ORDER BY created_at DESC, id DESC
            """,
            (s_date, e_date),
        ).fetchall()
        for p in pile_rows:
            rows.append(
                {
                    "Processing Date": str(p["created_at"] or "")[:10],
                    "Source": f"STU Put Pile ({p['operator_initials'] or 'STU'})",
                    "Track / Batch #": p["batch_label"] or p["batch_number"] or p["track_no"] or "",
                    "Manifest #": _parse_manifests_json(p["manifests_json"]),
                    "Profile / Waste": p["waste_codes"] or "",
                    "Process / Category": f"{p['source_type'] or 'BULK'} — {p['status'] or ''}",
                    "Weight (Tons)": round(float(p["weight_tons"] or 0.0), 2),
                    "VOC (ppm)": "",
                    "Location / Grid": p["landfill_grid"] or "Unit 34 Pad",
                }
            )
        rows.sort(key=lambda x: str(x.get("Processing Date") or ""), reverse=True)
        total_tons = round(sum(float(r["Weight (Tons)"] or 0.0) for r in rows), 2)
        return {
            "item_num": 12,
            "title": SEED_BY_NUM[12]["title"],
            "columns": ["Processing Date", "Source", "Track / Batch #", "Manifest #", "Profile / Waste", "Process / Category", "Weight (Tons)", "VOC (ppm)", "Location / Grid"],
            "rows": rows,
            "summary": f"{len(rows)} STU daily processing record(s) ({total_tons:,.2f} tons) from {s_date} to {e_date}",
            "date_window": {"start_date": s_date, "end_date": e_date, "supports_dates": True},
            "quick_link": "/stu/hub?view=disposals",
            "quick_link_label": "Open STU Disposals",
        }

    if item_num == 13:
        # Waste needing >1 treatment in STU in last 12 months
        rows = []
        retreats = conn.execute(
            """
            SELECT r.id, r.retreat_date, r.track_no, r.batch_label, r.retreat_cycle,
                   r.action_type, r.failed_constituents, r.recipe, r.notes,
                   p.manifests_json, p.waste_codes, p.weight_tons
            FROM put_pile_retreats r
            LEFT JOIN stu_put_piles p ON r.pile_id = p.id
            WHERE SUBSTR(COALESCE(r.retreat_date, ''), 1, 10) BETWEEN ? AND ?
            ORDER BY r.retreat_date DESC, r.id DESC
            """,
            (s_date, e_date),
        ).fetchall()
        seen_pile_ids = set()
        for r in retreats:
            rows.append(
                {
                    "Treatment / Retreat Date": str(r["retreat_date"] or "")[:10],
                    "Batch / Track #": r["batch_label"] or r["track_no"] or "",
                    "Manifest(s)": _parse_manifests_json(r["manifests_json"]),
                    "Retreat Cycle #": int(r["retreat_cycle"] or 1) + 1,
                    "Action Type": r["action_type"] or "RETREAT",
                    "Failed Constituents": r["failed_constituents"] or "",
                    "Recipe / Notes": f"{r['recipe'] or ''} {r['notes'] or ''}".strip(),
                    "Weight (Tons)": round(float(r["weight_tons"] or 0.0), 2) if r["weight_tons"] is not None else "",
                }
            )
            if r["track_no"]:
                seen_pile_ids.add(str(r["track_no"]).strip().upper())

        # Also include any stu_put_piles with retreat_count >= 1 not already represented
        piles_rt = conn.execute(
            """
            SELECT id, created_at, updated_at, batch_label, batch_number, track_no,
                   manifests_json, retreat_count, weight_tons, status, notes
            FROM stu_put_piles
            WHERE COALESCE(retreat_count, 0) >= 1
              AND SUBSTR(COALESCE(updated_at, created_at, ''), 1, 10) BETWEEN ? AND ?
            ORDER BY updated_at DESC, id DESC
            """,
            (s_date, e_date),
        ).fetchall()
        for p in piles_rt:
            tr = str(p["track_no"] or "").strip().upper()
            if tr and tr in seen_pile_ids:
                continue
            rows.append(
                {
                    "Treatment / Retreat Date": str(p["updated_at"] or p["created_at"] or "")[:10],
                    "Batch / Track #": p["batch_label"] or p["batch_number"] or p["track_no"] or "",
                    "Manifest(s)": _parse_manifests_json(p["manifests_json"]),
                    "Retreat Cycle #": int(p["retreat_count"] or 1) + 1,
                    "Action Type": p["status"] or "RETREATED",
                    "Failed Constituents": "",
                    "Recipe / Notes": p["notes"] or "",
                    "Weight (Tons)": round(float(p["weight_tons"] or 0.0), 2),
                }
            )
        return {
            "item_num": 13,
            "title": SEED_BY_NUM[13]["title"],
            "columns": ["Treatment / Retreat Date", "Batch / Track #", "Manifest(s)", "Retreat Cycle #", "Action Type", "Failed Constituents", "Recipe / Notes", "Weight (Tons)"],
            "rows": rows,
            "summary": f"{len(rows)} STU multi-treatment / retreat record(s) from {s_date} to {e_date}",
            "date_window": {"start_date": s_date, "end_date": e_date, "supports_dates": True},
            "quick_link": "/stu/audit_trail",
            "quick_link_label": "Open STU Retreat Audit Trail",
        }

    if item_num == 14:
        # Waste failing treatment verification analysis in last 12 months
        rows = []
        failed_piles = conn.execute(
            """
            SELECT s.sample_date, s.attempt_num, s.lab_name, s.sdg_number, s.lab_sample_id,
                   s.overall_result, s.failed_constituents, s.tclp_ph, s.notes,
                   p.batch_label, p.batch_number, p.track_no, p.manifests_json, p.created_at
            FROM stu_put_pile_lab_samples s
            JOIN stu_put_piles p ON s.pile_id = p.id
            WHERE UPPER(COALESCE(s.overall_result, '')) LIKE '%FAIL%'
              AND SUBSTR(COALESCE(s.sample_date, s.created_at, ''), 1, 10) BETWEEN ? AND ?
            ORDER BY s.sample_date DESC, s.id DESC
            """,
            (s_date, e_date),
        ).fetchall()
        for f in failed_piles:
            rows.append(
                {
                    "Source": "STU Put Pile TCLP",
                    "Treatment Date": str(f["created_at"] or "")[:10],
                    "Sample / Analysis Date": str(f["sample_date"] or "")[:10],
                    "Batch / Sample ID": f"{f['batch_label'] or f['batch_number'] or f['track_no'] or ''} (Attempt #{f['attempt_num'] or 1})",
                    "Manifest(s)": _parse_manifests_json(f["manifests_json"]),
                    "Lab / SDG": f"{f['lab_name'] or ''} {f['sdg_number'] or ''}".strip(),
                    "Failed Constituents / Reason": f["failed_constituents"] or f["notes"] or "Failed TCLP Verification",
                    "Result": f["overall_result"] or "FAIL",
                }
            )
        failed_drums = conn.execute(
            """
            SELECT date_tested, drum_id, manifest, profile_number, profile, status, notes, voc_result, fp_result, ph_result
            FROM drum_lab_queue
            WHERE UPPER(COALESCE(status, '')) LIKE '%FAIL%'
              AND SUBSTR(COALESCE(date_tested, ''), 1, 10) BETWEEN ? AND ?
            ORDER BY date_tested DESC, id DESC
            """,
            (s_date, e_date),
        ).fetchall()
        for fd in failed_drums:
            rows.append(
                {
                    "Source": "Drum Lab Verification",
                    "Treatment Date": str(fd["date_tested"] or "")[:10],
                    "Sample / Analysis Date": str(fd["date_tested"] or "")[:10],
                    "Batch / Sample ID": fd["drum_id"] or "",
                    "Manifest(s)": fd["manifest"] or "",
                    "Lab / SDG": fd["profile_number"] or fd["profile"] or "",
                    "Failed Constituents / Reason": fd["notes"] or f"VOC={fd['voc_result'] or ''} pH={fd['ph_result'] or ''} FP={fd['fp_result'] or ''}".strip(),
                    "Result": fd["status"] or "FAIL",
                }
            )
        return {
            "item_num": 14,
            "title": SEED_BY_NUM[14]["title"],
            "columns": ["Source", "Treatment Date", "Sample / Analysis Date", "Batch / Sample ID", "Manifest(s)", "Lab / SDG", "Failed Constituents / Reason", "Result"],
            "rows": rows,
            "summary": f"{len(rows)} failed treatment verification record(s) from {s_date} to {e_date}",
            "date_window": {"start_date": s_date, "end_date": e_date, "supports_dates": True},
            "quick_link": "/stu/hub?view=put_piles",
            "quick_link_label": "Open STU Lab & Put Piles",
        }

    if item_num == 16:
        # Off-site hazardous waste rejected by Clean Harbors in last 6 months
        rows = []
        rej_trucks = conn.execute(
            """
            SELECT t.date_received, t.manifest_number, t.profile_number, t.load_number,
                   t.truck_id, t.rejection_reason, t.test_status, t.measured_voc, t.measured_ph,
                   p.generator
            FROM truck_logs t
            LEFT JOIN profiles p ON p.rowid = (
                SELECT p2.rowid FROM profiles p2
                WHERE TRIM(UPPER(p2.profile_number)) = TRIM(UPPER(t.profile_number))
                ORDER BY COALESCE(p2.is_user_modified, 0) DESC, p2.rowid DESC
                LIMIT 1
            )
            WHERE UPPER(COALESCE(t.test_status, '')) = 'REJECTED'
              AND LOWER(COALESCE(t.rejection_reason, '')) != 'void'
              AND t.date_received BETWEEN ? AND ?
            ORDER BY t.date_received DESC, t.id DESC
            """,
            (s_date, e_date),
        ).fetchall()
        for r in rej_trucks:
            rows.append(
                {
                    "Date": r["date_received"] or "",
                    "Source": "Bulk / Scale Receiving",
                    "Manifest #": r["manifest_number"] or "",
                    "Profile #": r["profile_number"] or "",
                    "Generator": r["generator"] or "",
                    "Load / Track #": r["load_number"] or r["truck_id"] or "",
                    "Rejection Reason": r["rejection_reason"] or "Rejected at Receiving/Lab",
                    "Status": r["test_status"] or "REJECTED",
                }
            )
        rej_drums = conn.execute(
            """
            SELECT import_date, manifest, inb_prof, track_no, reject_notes, status
            FROM drum_inventory
            WHERE UPPER(COALESCE(status, '')) LIKE '%REJECT%'
              AND import_date >= ? AND import_date <= ?
            ORDER BY import_date DESC, id DESC
            """,
            (s_date, e_date + "\uffff"),
        ).fetchall()
        for d in rej_drums:
            rows.append(
                {
                    "Date": str(d["import_date"] or "")[:10],
                    "Source": "DHSA Drum Inventory",
                    "Manifest #": d["manifest"] or "",
                    "Profile #": d["inb_prof"] or "",
                    "Generator": "",
                    "Load / Track #": d["track_no"] or "",
                    "Rejection Reason": d["reject_notes"] or "Rejected Drum",
                    "Status": d["status"] or "REJECTED",
                }
            )
        return {
            "item_num": 16,
            "title": SEED_BY_NUM[16]["title"],
            "columns": ["Date", "Source", "Manifest #", "Profile #", "Generator", "Load / Track #", "Rejection Reason", "Status"],
            "rows": rows,
            "summary": f"{len(rows)} rejected off-site load/container record(s) from {s_date} to {e_date}",
            "date_window": {"start_date": s_date, "end_date": e_date, "supports_dates": True},
            "quick_link": "/yellow_entry",
            "quick_link_label": "Open Receiving / Yellow Entry",
        }

    raise ValueError(f"Item #{item_num} does not have a live tabular dataset.")


def export_live_item_csv(
    conn,
    item_num: int,
    start_date: str | None = None,
    end_date: str | None = None,
) -> tuple[bytes, str]:
    dataset = get_live_item_dataset(conn, item_num, start_date=start_date, end_date=end_date)
    buf = io.StringIO()
    cols = dataset["columns"]
    writer = csv.DictWriter(buf, fieldnames=cols)
    writer.writeheader()
    for row in dataset["rows"]:
        writer.writerow({c: row.get(c, "") for c in cols})
    today_s = date.today().isoformat()
    safe_slug = re.sub(r"[^A-Za-z0-9]+", "_", dataset["title"]).strip("_")[:45]
    filename = f"DTSC_Item_{item_num:02d}_{safe_slug}_{today_s}.csv"
    return buf.getvalue().encode("utf-8-sig"), filename


# ---------------------------------------------------------------------------
# ITEM #5: MANIFEST AUDIT TRACEABILITY LOOKUP
# ---------------------------------------------------------------------------

def lookup_manifest_audit_packets(conn, manifest_query: str) -> dict:
    """Resolve one or more manifest numbers into unified DTSC Item #5 traceability packets."""
    tokens = [
        tok.strip().upper()
        for tok in re.split(r"[\s,;]+", str(manifest_query or "").strip())
        if tok.strip()
    ]
    if not tokens:
        return {"query": "", "packets": [], "total_matched_manifests": 0}

    tokens = tokens[:25]  # Cap single search batch at 25 manifests
    like_pats = [f"%{t}%" for t in tokens]

    def _batch_where(col_expr):
        return " OR ".join([f"{col_expr} LIKE ?"] * len(like_pats))

    all_trucks = [
        dict(r)
        for r in conn.execute(
            f"""
            SELECT id, date_received, manifest_number, profile_number, load_number, truck_id,
                   gross_weight, exit_weight, net_weight, cell_location, grid_location,
                   test_assigned, test_status, rejection_reason, lab_results,
                   measured_ph, measured_flashpoint, measured_sulfides, measured_cyanide,
                   measured_free_liquids, measured_voc, voc_pass_fail, container_type, job_type
            FROM truck_logs
            WHERE {_batch_where("UPPER(COALESCE(manifest_number, ''))")}
            ORDER BY date_received DESC, id DESC
            LIMIT 1000
            """,
            like_pats,
        ).fetchall()
    ]
    all_drums = [
        dict(r)
        for r in conn.execute(
            f"""
            SELECT id, track_no, inb_prof, manifest, job_id, process_type, weight, ph, age,
                   voc_ppm, import_date, status, location, reject_notes, outgoing_manifest,
                   final_tag_code, final_process_desc
            FROM drum_inventory
            WHERE {_batch_where("UPPER(COALESCE(manifest, ''))")}
               OR {_batch_where("UPPER(COALESCE(outgoing_manifest, ''))")}
            ORDER BY import_date DESC, id DESC
            LIMIT 2000
            """,
            like_pats + like_pats,
        ).fetchall()
    ]
    all_drum_labs = [
        dict(r)
        for r in conn.execute(
            f"""
            SELECT id, job_id, drum_id, profile_number, profile, manifest, status,
                   fp_result, ph_result, voc_result, flashpoint, cyanide, sulfide,
                   oxidation, waste_code, date_tested, chemist, notes
            FROM drum_lab_queue
            WHERE {_batch_where("UPPER(COALESCE(manifest, ''))")}
            ORDER BY date_tested DESC, id DESC
            LIMIT 2000
            """,
            like_pats,
        ).fetchall()
    ]
    all_cp1_stamps = [
        dict(r)
        for r in conn.execute(
            f"""
            SELECT id, profile_number, lab_no, drum_id, manifest_number, date_received,
                   ph_value, total_sulfides_ppm, reactive_sulfides_ppm, voc_ppm,
                   cyanide_res, ign_res, oxid_res, free_liquids, final_tag_code, reviewed_by, reviewed_date
            FROM cp1_lab_stamps
            WHERE {_batch_where("UPPER(COALESCE(manifest_number, ''))")}
            ORDER BY date_received DESC, id DESC
            LIMIT 1000
            """,
            like_pats,
        ).fetchall()
    ]
    all_put_piles = [
        dict(r)
        for r in conn.execute(
            f"""
            SELECT id, pad_name, slot_code, grid_location, batch_number, batch_label,
                   operator_initials, track_no, weight_tons, manifests_json, waste_codes,
                   status, retreat_count, landfill_release_date, landfill_grid, created_at, notes
            FROM stu_put_piles
            WHERE {_batch_where("UPPER(COALESCE(manifests_json, ''))")}
            ORDER BY created_at DESC, id DESC
            LIMIT 1000
            """,
            like_pats,
        ).fetchall()
    ]
    samples_by_pile = {}
    if all_put_piles:
        p_ids = list({p["id"] for p in all_put_piles})
        ph = ",".join(["?"] * len(p_ids))
        for r in conn.execute(
            f"""
            SELECT s.id, s.pile_id, s.attempt_num, s.sample_date, s.lab_name, s.sdg_number,
                   s.lab_sample_id, s.tclp_ph, s.overall_result, s.failed_constituents,
                   s.reviewer_1, s.reviewer_2, s.pdf_filename, p.batch_label, p.batch_number
            FROM stu_put_pile_lab_samples s
            JOIN stu_put_piles p ON s.pile_id = p.id
            WHERE s.pile_id IN ({ph})
            ORDER BY s.sample_date DESC, s.id DESC
            """,
            p_ids,
        ).fetchall():
            sd = dict(r)
            samples_by_pile.setdefault(sd["pile_id"], []).append(sd)

    all_vpi_logs = [
        dict(r)
        for r in conn.execute(
            f"""
            SELECT id, processed_date, track_no, inb_prof, manifest, job_id,
                   process_type, item_category, weight_tons, voc_ppm, last_location
            FROM vpi_disposal_log
            WHERE {_batch_where("UPPER(COALESCE(manifest, ''))")}
            ORDER BY processed_date DESC, id DESC
            LIMIT 2000
            """,
            like_pats,
        ).fetchall()
    ]

    packets = []

    for tok in tokens:
        trucks = [t for t in all_trucks if tok in str(t.get("manifest_number") or "").upper()][:50]
        drums = [
            d for d in all_drums
            if tok in str(d.get("manifest") or "").upper() or tok in str(d.get("outgoing_manifest") or "").upper()
        ][:100]
        drum_labs = [dl for dl in all_drum_labs if tok in str(dl.get("manifest") or "").upper()][:100]
        cp1_stamps = [c for c in all_cp1_stamps if tok in str(c.get("manifest_number") or "").upper()][:50]
        put_piles = [p for p in all_put_piles if tok in str(p.get("manifests_json") or "").upper()][:50]
        pile_lab_samples = []
        for p in put_piles:
            pile_lab_samples.extend(samples_by_pile.get(p["id"], []))
        pile_lab_samples.sort(key=lambda s: (str(s.get("sample_date") or ""), int(s.get("id") or 0)), reverse=True)
        vpi_logs = [v for v in all_vpi_logs if tok in str(v.get("manifest") or "").upper()][:100]

        # Collect distinct profiles referenced across receiving / drums / vpi
        prof_nums = set()
        for t in trucks:
            if t.get("profile_number"):
                prof_nums.add(str(t["profile_number"]).strip().upper())
        for d in drums:
            if d.get("inb_prof"):
                prof_nums.add(str(d["inb_prof"]).strip().upper())
        for v in vpi_logs:
            if v.get("inb_prof"):
                prof_nums.add(str(v["inb_prof"]).strip().upper())

        profiles_info = []
        if prof_nums:
            sorted_profs = sorted(prof_nums)
            ph = ",".join(["?"] * len(sorted_profs))
            p_rows = conn.execute(
                f"""
                SELECT p.profile_number, p.generator, p.waste_description, p.win_code, p.status,
                       p.expiration_date, p.ldr_required, p.ldr_option, p.federal_waste_code,
                       p.state_waste_code, p.treatment_recipe, p.voc_percentage,
                       w.ldr AS wvi_ldr, w.treatment_information AS wvi_treatment,
                       w.unloading_instructions AS wvi_unloading, w.verification_procedures AS wvi_verification
                FROM profiles p
                LEFT JOIN profile_wvi w ON w.rowid = (
                    SELECT w2.rowid FROM profile_wvi w2
                    WHERE TRIM(UPPER(w2.profile)) = TRIM(UPPER(p.profile_number))
                    ORDER BY w2.rowid DESC
                    LIMIT 1
                )
                WHERE TRIM(UPPER(p.profile_number)) IN ({ph})
                  AND p.rowid = (
                      SELECT p2.rowid FROM profiles p2
                      WHERE TRIM(UPPER(p2.profile_number)) = TRIM(UPPER(p.profile_number))
                      ORDER BY COALESCE(p2.is_user_modified, 0) DESC, p2.rowid DESC
                      LIMIT 1
                  )
                ORDER BY p.profile_number ASC
                """,
                sorted_profs,
            ).fetchall()
            profiles_info = [dict(r) for r in p_rows]

        # Summarize disposal grids / cells found
        disposal_locations = []
        for t in trucks:
            loc = " ".join(x for x in (t.get("cell_location"), t.get("grid_location")) if x).strip()
            if loc and loc not in disposal_locations:
                disposal_locations.append(loc)
        for p in put_piles:
            loc = p.get("landfill_grid") or (f"{p.get('pad_name') or 'WMU 34'} {p.get('slot_code') or ''}".strip())
            if loc and loc not in disposal_locations:
                disposal_locations.append(loc)

        found_any = any([trucks, drums, drum_labs, cp1_stamps, put_piles, vpi_logs])
        packets.append(
            {
                "query_token": tok,
                "found": found_any,
                "profiles": profiles_info,
                "receiving_tickets": trucks,
                "stu_put_piles": put_piles,
                "post_treatment_labs": pile_lab_samples,
                "stu_vpi_records": vpi_logs,
                "dhsa_drums": drums,
                "drum_labs": drum_labs,
                "cp1_stamps": cp1_stamps,
                "disposal_locations": disposal_locations,
                "completeness": {
                    "has_profile": len(profiles_info) > 0,
                    "has_receiving_fingerprint": len(trucks) > 0 or len(drum_labs) > 0 or len(cp1_stamps) > 0,
                    "has_stu_processing": len(put_piles) > 0 or len(vpi_logs) > 0,
                    "has_post_treatment_lab": len(pile_lab_samples) > 0,
                    "has_disposal_location": len(disposal_locations) > 0,
                },
            }
        )

    matched = sum(1 for p in packets if p["found"])
    return {
        "query": manifest_query,
        "packets": packets,
        "total_matched_manifests": matched,
    }


def export_manifest_audit_csv(conn, manifest_query: str) -> tuple[bytes, str]:
    res = lookup_manifest_audit_packets(conn, manifest_query)
    buf = io.StringIO()
    cols = [
        "Manifest Query",
        "Record Type",
        "Date",
        "Manifest #",
        "Profile #",
        "Generator / Lab",
        "LDR / Waste Codes",
        "Fingerprint / Analytical Summary",
        "STU Batch / Track #",
        "Disposal Cell / Grid",
        "Status",
    ]
    writer = csv.DictWriter(buf, fieldnames=cols)
    writer.writeheader()
    for pkt in res["packets"]:
        tok = pkt["query_token"]
        prof_map = {str(p["profile_number"]).strip().upper(): p for p in pkt["profiles"]}
        for t in pkt["receiving_tickets"]:
            pm = prof_map.get(str(t.get("profile_number") or "").strip().upper(), {})
            fp_parts = [
                f"VOC={t['measured_voc']}" if t.get("measured_voc") is not None else "",
                f"pH={t['measured_ph']}" if t.get("measured_ph") else "",
                f"FP={t['measured_flashpoint']}" if t.get("measured_flashpoint") else "",
                f"S2-={t['measured_sulfides']}" if t.get("measured_sulfides") else "",
                f"CN={t['measured_cyanide']}" if t.get("measured_cyanide") else "",
            ]
            writer.writerow(
                {
                    "Manifest Query": tok,
                    "Record Type": "Receiving & Fingerprint",
                    "Date": t.get("date_received") or "",
                    "Manifest #": t.get("manifest_number") or "",
                    "Profile #": t.get("profile_number") or "",
                    "Generator / Lab": pm.get("generator") or "",
                    "LDR / Waste Codes": f"LDR:{pm.get('ldr_required') or pm.get('wvi_ldr') or 'Check WVI'} | {pm.get('federal_waste_code') or ''}",
                    "Fingerprint / Analytical Summary": " ".join(x for x in fp_parts if x) or (t.get("lab_results") or ""),
                    "STU Batch / Track #": t.get("load_number") or "",
                    "Disposal Cell / Grid": f"{t.get('cell_location') or ''} {t.get('grid_location') or ''}".strip(),
                    "Status": t.get("test_status") or "",
                }
            )
        for p in pkt["stu_put_piles"]:
            writer.writerow(
                {
                    "Manifest Query": tok,
                    "Record Type": "STU Put Pile Treatment",
                    "Date": str(p.get("created_at") or "")[:10],
                    "Manifest #": _parse_manifests_json(p.get("manifests_json")),
                    "Profile #": "",
                    "Generator / Lab": p.get("operator_initials") or "STU",
                    "LDR / Waste Codes": p.get("waste_codes") or "",
                    "Fingerprint / Analytical Summary": f"Weight={p.get('weight_tons')}t | Retreats={p.get('retreat_count') or 0}",
                    "STU Batch / Track #": p.get("batch_label") or p.get("batch_number") or p.get("track_no") or "",
                    "Disposal Cell / Grid": p.get("landfill_grid") or f"{p.get('pad_name') or ''} {p.get('slot_code') or ''}".strip(),
                    "Status": p.get("status") or "",
                }
            )
        for s in pkt["post_treatment_labs"]:
            writer.writerow(
                {
                    "Manifest Query": tok,
                    "Record Type": "Post-Treatment TCLP Lab",
                    "Date": s.get("sample_date") or "",
                    "Manifest #": tok,
                    "Profile #": "",
                    "Generator / Lab": f"{s.get('lab_name') or ''} SDG:{s.get('sdg_number') or ''}".strip(),
                    "LDR / Waste Codes": "",
                    "Fingerprint / Analytical Summary": f"pH={s.get('tclp_ph') or ''} | Failed:{s.get('failed_constituents') or 'None'}",
                    "STU Batch / Track #": s.get("batch_label") or s.get("batch_number") or "",
                    "Disposal Cell / Grid": "",
                    "Status": s.get("overall_result") or "",
                }
            )
        for v in pkt["stu_vpi_records"]:
            writer.writerow(
                {
                    "Manifest Query": tok,
                    "Record Type": "STU VPI Processing",
                    "Date": str(v.get("processed_date") or "")[:10],
                    "Manifest #": v.get("manifest") or "",
                    "Profile #": v.get("inb_prof") or "",
                    "Generator / Lab": "STU",
                    "LDR / Waste Codes": v.get("process_type") or "",
                    "Fingerprint / Analytical Summary": f"Weight={v.get('weight_tons')}t | VOC={v.get('voc_ppm') or ''}",
                    "STU Batch / Track #": v.get("track_no") or "",
                    "Disposal Cell / Grid": v.get("last_location") or "",
                    "Status": v.get("item_category") or "",
                }
            )
        for d in pkt["dhsa_drums"]:
            writer.writerow(
                {
                    "Manifest Query": tok,
                    "Record Type": "DHSA Container Inventory",
                    "Date": str(d.get("import_date") or "")[:10],
                    "Manifest #": d.get("manifest") or "",
                    "Profile #": d.get("inb_prof") or "",
                    "Generator / Lab": "",
                    "LDR / Waste Codes": d.get("process_type") or "",
                    "Fingerprint / Analytical Summary": f"Wt={d.get('weight')}lbs | Age={d.get('age')}d | VOC={d.get('voc_ppm') or ''}",
                    "STU Batch / Track #": d.get("track_no") or "",
                    "Disposal Cell / Grid": d.get("location") or "DHSA",
                    "Status": d.get("status") or "",
                }
            )
    today_s = date.today().isoformat()
    return buf.getvalue().encode("utf-8-sig"), f"DTSC_Item_05_Manifest_Audit_{today_s}.csv"


# ---------------------------------------------------------------------------
# READINESS DASHBOARD AGGREGATOR
# ---------------------------------------------------------------------------

def get_dtsc_readiness_dashboard(
    conn,
    reference_date: date | None = None,
    preloaded_datasets: dict[int, dict] | None = None,
) -> dict:
    """Return full 21-item DTSC General Inspection Readiness board with live counts & gap alerts."""
    ensure_dtsc_schema_and_seed(conn, commit=True)
    ref_d = reference_date or date.today()

    raw_items = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM dtsc_inspection_items WHERE item_num != 2 ORDER BY item_num ASC"
        ).fetchall()
    ]
    doc_rows = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM dtsc_inspection_docs ORDER BY item_num ASC, id DESC"
        ).fetchall()
    ]
    docs_by_item: dict[int, list[dict]] = {}
    for d in doc_rows:
        d["size_kb"] = round(float(d.get("file_size_bytes") or 0) / 1024.0, 1)
        d["view_url"] = f"/compliance/dtsc/doc/{d['id']}"
        docs_by_item.setdefault(int(d["item_num"]), []).append(d)

    # Fast live SQLite summary counters (zero I: drive touching!)
    live_meta: dict[int, dict] = {}
    for num in LIVE_EXPORT_ITEM_NUMS:
        ds = (
            preloaded_datasets[num]
            if (preloaded_datasets and num in preloaded_datasets)
            else get_live_item_dataset(conn, num, reference_date=ref_d)
        )
        live_meta[num] = {
            "count": len(ds["rows"]),
            "summary": ds["summary"],
            "quick_link": ds.get("quick_link", ""),
            "quick_link_label": ds.get("quick_link_label", ""),
            "gap_counts": ds.get("gap_counts") or {},
        }

    # Item #5 live searchable manifest count
    try:
        mf_cnt = conn.execute(
            "SELECT COUNT(DISTINCT TRIM(UPPER(manifest_number))) FROM truck_logs WHERE TRIM(COALESCE(manifest_number, '')) != ''"
        ).fetchone()[0]
    except Exception:
        mf_cnt = 0
    live_meta[5] = {
        "count": int(mf_cnt or 0),
        "summary": f"{int(mf_cnt or 0):,} searchable receiving manifest(s) + DHSA/STU records",
        "quick_link": "#dtscManifestLookupCard",
        "quick_link_label": "Run Manifest Audit Lookup",
        "gap_counts": {},
    }

    enriched = []
    ready_count = 0
    na_count = 0
    due_soon_count = 0
    attention_count = 0
    live_auto_count = 0

    for item in raw_items:
        num = int(item["item_num"])
        st = str(item.get("status") or "NEEDS_REVIEW").strip().upper()
        if st not in ALLOWED_DTSC_STATUSES:
            st = "NEEDS_REVIEW"

        due_d = _parse_iso_date(item.get("due_date"))
        days_until_due = (due_d - ref_d).days if due_d else None
        effective_status = st
        due_alert = ""

        if st != "NA_VERIFIED" and days_until_due is not None:
            if days_until_due < 0:
                effective_status = "OVERDUE"
                due_alert = f"Overdue by {abs(days_until_due)}d"
            elif days_until_due <= 30:
                if st == "READY":
                    effective_status = "DUE_SOON"
                due_alert = f"Due in {days_until_due}d"

        lm = live_meta.get(num)
        live_alert = ""
        if num == 11 and lm:
            gc = lm.get("gap_counts") or {}
            alerts_11 = []
            if gc.get("over_capacity", 0) > 0:
                alerts_11.append(f"+{gc['over_capacity']} drum(s) over 1,670-drum DHSA cap")
            if gc.get("voc_over_500", 0) > 0:
                alerts_11.append(f"{gc['voc_over_500']} drum(s) >= 500 ppmw VOC")
            if gc.get("over_365", 0) > 0:
                alerts_11.append(f"{gc['over_365']} drum(s) >= 365 days (66268.50 limit)")
            elif gc.get("near_330", 0) > 0:
                alerts_11.append(f"{gc['near_330']} drum(s) >= 330 days")
            if alerts_11:
                live_alert = " | ".join(alerts_11)
            if (
                gc.get("over_365", 0) > 0
                or gc.get("over_capacity", 0) > 0
                or gc.get("voc_over_500", 0) > 0
            ) and effective_status == "READY":
                effective_status = "DUE_SOON"

        if item["data_mode"] in ("LIVE_DB", "LIVE_LOOKUP", "HYBRID"):
            live_auto_count += 1

        if effective_status == "READY":
            ready_count += 1
        elif effective_status == "NA_VERIFIED":
            na_count += 1
        elif effective_status == "DUE_SOON":
            due_soon_count += 1
            attention_count += 1
        else:
            attention_count += 1

        item_docs = docs_by_item.get(num, [])
        item["status"] = st
        item["effective_status"] = effective_status
        item["category_label"] = CATEGORY_LABELS.get(item.get("category", ""), item.get("category", ""))
        item["days_until_due"] = days_until_due
        item["due_alert"] = due_alert
        item["live_alert"] = live_alert
        item["live_summary"] = lm["summary"] if lm else ""
        item["live_count"] = lm["count"] if lm else None
        item["quick_link"] = lm["quick_link"] if lm else ""
        item["quick_link_label"] = lm["quick_link_label"] if lm else ""
        item["supports_live_modal"] = num in LIVE_EXPORT_ITEM_NUMS
        item["documents"] = item_docs
        item["doc_count"] = len(item_docs)
        enriched.append(item)

    total = len(enriched)
    compliant_done = ready_count + na_count
    readiness_pct = int(round((compliant_done / total) * 100)) if total else 0

    return {
        "as_of": ref_d.isoformat(),
        "items": enriched,
        "summary": {
            "total_items": total,
            "ready_count": ready_count,
            "na_count": na_count,
            "due_soon_count": due_soon_count,
            "attention_count": attention_count,
            "live_auto_count": live_auto_count,
            "uploaded_docs_count": len(doc_rows),
            "readiness_pct": readiness_pct,
            "omitted_note": "Item #2 (Personnel Training / 22 CCR 66264.16) intentionally excluded to keep employee credentials & HR records offline.",
        },
    }


# ---------------------------------------------------------------------------
# ADMIN-LOCKED CHECKLIST MUTATIONS & OPTIONAL MANUAL UPLOADS
# ---------------------------------------------------------------------------

def update_dtsc_item(conn, item_num: int, payload: dict, ip_address: str = "") -> dict:
    ensure_dtsc_schema_and_seed(conn, commit=False)
    num = int(item_num)
    if num == 2 or num not in SEED_BY_NUM:
        raise ValueError(f"Unsupported DTSC inspection item #{num}.")

    status = str(payload.get("status") or "NEEDS_REVIEW").strip().upper()
    if status not in ALLOWED_DTSC_STATUSES:
        raise ValueError(f"Invalid status '{status}'. Allowed: {', '.join(ALLOWED_DTSC_STATUSES)}.")

    owner = str(payload.get("owner") or "").strip()[:100]
    doc_date = str(payload.get("doc_date") or "").strip()[:10]
    due_date = str(payload.get("due_date") or "").strip()[:10]
    storage_location = str(payload.get("storage_location") or "").strip()[:300]
    notes = str(payload.get("notes") or "").strip()[:1200]

    if doc_date and _parse_iso_date(doc_date) is None:
        raise ValueError("Invalid Document Date format. Use YYYY-MM-DD.")
    if due_date and _parse_iso_date(due_date) is None:
        raise ValueError("Invalid Next Due Date format. Use YYYY-MM-DD.")

    now_s = _now_str()
    verified_at = now_s if status in ("READY", "NA_VERIFIED") else ""

    conn.execute(
        """
        UPDATE dtsc_inspection_items
        SET status = ?, owner = ?, doc_date = ?, due_date = ?, storage_location = ?,
            notes = ?, verified_at = CASE WHEN ? != '' THEN ? ELSE verified_at END, updated_at = ?
        WHERE item_num = ?
        """,
        (status, owner, doc_date, due_date, storage_location, notes, verified_at, verified_at, now_s, num),
    )

    from admin_services import log_admin_action

    log_admin_action(
        conn,
        module="COMPLIANCE",
        action="DTSC_ITEM_UPDATED",
        summary=f"DTSC Item #{num} ({SEED_BY_NUM[num]['title'][:60]}) -> {status}",
        details=f"owner={owner or 'none'}, doc_date={doc_date or 'none'}, due_date={due_date or 'none'}",
        ip_address=ip_address,
        commit=False,
    )
    conn.commit()
    row = conn.execute("SELECT * FROM dtsc_inspection_items WHERE item_num = ?", (num,)).fetchone()
    return dict(row)


def upload_dtsc_document(
    conn,
    item_num: int,
    filename: str,
    raw_bytes: bytes,
    mime_type: str = "application/pdf",
    doc_label: str = "",
    effective_date: str = "",
    ip_address: str = "",
) -> dict:
    ensure_dtsc_schema_and_seed(conn, commit=False)
    num = int(item_num)
    if num == 2 or num not in SEED_BY_NUM:
        raise ValueError(f"Unsupported DTSC inspection item #{num}.")
    if not filename:
        raise ValueError("Please choose a file to upload.")

    clean_orig = os.path.basename(str(filename).strip())
    ext = os.path.splitext(clean_orig)[1].lower()
    if ext not in ALLOWED_UPLOAD_EXTENSIONS:
        raise ValueError(f"Unsupported file extension '{ext}'. Allowed: {', '.join(ALLOWED_UPLOAD_EXTENSIONS)}.")
    if not raw_bytes:
        raise ValueError("Uploaded file is empty.")
    if len(raw_bytes) > MAX_DTSC_UPLOAD_BYTES:
        raise ValueError("File exceeds 25 MB upload limit.")

    eff_date = str(effective_date or "").strip()[:10]
    if eff_date and _parse_iso_date(eff_date) is None:
        raise ValueError("Invalid Effective Date format. Use YYYY-MM-DD.")

    vault_dir = _get_dtsc_uploads_dir()
    os.makedirs(vault_dir, exist_ok=True)
    safe_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", os.path.splitext(clean_orig)[0]).strip("_")[:60] or "document"
    stored_name = f"item_{num:02d}_{uuid.uuid4().hex[:10]}_{safe_stem}{ext}"
    full_path = os.path.join(vault_dir, stored_name)
    with open(full_path, "wb") as fh:
        fh.write(raw_bytes)

    now_s = _now_str()
    cur = conn.execute(
        """
        INSERT INTO dtsc_inspection_docs (
            item_num, original_filename, stored_rel_path, mime_type,
            file_size_bytes, doc_label, effective_date, uploaded_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            num,
            clean_orig,
            stored_name,
            mime_type or "application/pdf",
            len(raw_bytes),
            str(doc_label or "").strip()[:160],
            eff_date,
            now_s,
        ),
    )
    doc_id = int(cur.lastrowid)

    # If item was NEEDS_REVIEW or MISSING, auto-promote to READY and fill doc_date if provided
    conn.execute(
        """
        UPDATE dtsc_inspection_items
        SET status = CASE WHEN status IN ('NEEDS_REVIEW', 'MISSING') THEN 'READY' ELSE status END,
            doc_date = CASE WHEN ? != '' THEN ? WHEN COALESCE(doc_date, '') = '' THEN ? ELSE doc_date END,
            verified_at = ?,
            updated_at = ?
        WHERE item_num = ?
        """,
        (eff_date, eff_date, date.today().isoformat(), now_s, now_s, num),
    )

    from admin_services import log_admin_action

    log_admin_action(
        conn,
        module="COMPLIANCE",
        action="DTSC_DOC_UPLOADED",
        summary=f"Uploaded '{clean_orig}' to DTSC Item #{num}",
        details=f"doc_id={doc_id}, size={len(raw_bytes)} bytes, label={doc_label or 'none'}",
        ip_address=ip_address,
        commit=False,
    )
    conn.commit()
    row = conn.execute("SELECT * FROM dtsc_inspection_docs WHERE id = ?", (doc_id,)).fetchone()
    doc_dict = dict(row)
    doc_dict["view_url"] = f"/compliance/dtsc/doc/{doc_id}"
    return doc_dict


def resolve_dtsc_document_path(stored_rel_path: str | None) -> str | None:
    if not stored_rel_path:
        return None
    clean_name = os.path.basename(str(stored_rel_path).strip())
    if clean_name != str(stored_rel_path).strip():
        return None
    vault_dir = os.path.abspath(_get_dtsc_uploads_dir())
    candidate = os.path.abspath(os.path.join(vault_dir, clean_name))
    if not candidate.startswith(vault_dir + os.sep):
        return None
    return candidate if os.path.isfile(candidate) else None


def delete_dtsc_document(conn, doc_id: int, ip_address: str = "") -> dict:
    ensure_dtsc_schema_and_seed(conn, commit=False)
    row = conn.execute("SELECT * FROM dtsc_inspection_docs WHERE id = ?", (int(doc_id),)).fetchone()
    if not row:
        raise ValueError("Compliance document not found.")
    doc = dict(row)
    file_path = resolve_dtsc_document_path(doc.get("stored_rel_path"))
    if file_path and os.path.exists(file_path):
        try:
            os.remove(file_path)
        except OSError:
            pass
    conn.execute("DELETE FROM dtsc_inspection_docs WHERE id = ?", (int(doc_id),))

    from admin_services import log_admin_action

    log_admin_action(
        conn,
        module="COMPLIANCE",
        action="DTSC_DOC_DELETED",
        summary=f"Deleted '{doc['original_filename']}' from DTSC Item #{doc['item_num']}",
        details=f"doc_id={doc_id}",
        ip_address=ip_address,
        commit=False,
    )
    conn.commit()
    return doc


# ---------------------------------------------------------------------------
# 1-CLICK DTSC INSPECTION READINESS PACKET (ZIP)
# ---------------------------------------------------------------------------

def _build_readiness_summary_xlsx(dashboard: dict) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "DTSC Readiness Checklist"

    header_fill = PatternFill(start_color="1B202A", end_color="1B202A", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True, size=10)
    title_font = Font(color="970000", bold=True, size=13)

    s = dashboard["summary"]
    ws["A1"] = f"Clean Harbors Buttonwillow (68BL) — DTSC General Inspection Readiness Summary ({dashboard['as_of']})"
    ws["A1"].font = title_font
    ws["A2"] = (
        f"Readiness: {s['readiness_pct']}% ({s['ready_count']} Ready, {s['na_count']} Verified N/A, "
        f"{s['attention_count']} Needs Attention) | {s['omitted_note']}"
    )
    ws["A2"].font = Font(italic=True, size=9, color="475569")

    headers = [
        "DTSC #",
        "Category",
        "Requested Document / Record",
        "Citation",
        "Mode",
        "Effective Status",
        "Owner",
        "Doc / Verified Date",
        "Next Due Date",
        "Live Database Summary / Alerts",
        "Where Stored / Reference",
        "Uploaded Files",
        "Notes",
    ]
    ws.append([])
    ws.append(headers)
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=4, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)

    for item in dashboard["items"]:
        doc_names = ", ".join(d["original_filename"] for d in item.get("documents", []))
        live_info = " | ".join(x for x in (item.get("live_summary"), item.get("live_alert"), item.get("due_alert")) if x)
        ws.append(
            [
                item["item_num"],
                item["category_label"],
                item["title"],
                item["citation"],
                item["data_mode"],
                item["effective_status"],
                item["owner"],
                item["doc_date"],
                item["due_date"],
                live_info,
                item["storage_location"],
                doc_names,
                item["notes"],
            ]
        )

    widths = [9, 20, 42, 26, 13, 16, 20, 16, 15, 38, 36, 28, 34]
    for idx, w in enumerate(widths, start=1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(idx)].width = w
    ws.freeze_panes = "A5"

    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def _dataset_to_csv_bytes(ds: dict) -> tuple[bytes, str]:
    buf = io.StringIO()
    cols = ds.get("columns") or []
    writer = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore")
    writer.writeheader()
    for row in ds.get("rows") or []:
        writer.writerow({c: row.get(c, "") for c in cols})
    today_s = date.today().isoformat()
    num = int(ds.get("item_num") or 0)
    filename = f"DTSC_Item_{num:02d}_Live_Extract_{today_s}.csv"
    return buf.getvalue().encode("utf-8-sig"), filename


def build_dtsc_inspection_packet_zip(conn) -> tuple[bytes, str]:
    """Bundle readiness checklist Excel, live CSV extracts, and uploaded vault docs into one ZIP (single-pass DB read)."""
    ref_d = date.today()
    live_datasets = {
        num: get_live_item_dataset(conn, num, reference_date=ref_d)
        for num in LIVE_EXPORT_ITEM_NUMS
    }
    dashboard = get_dtsc_readiness_dashboard(conn, reference_date=ref_d, preloaded_datasets=live_datasets)
    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "00_DTSC_Readiness_Checklist_Summary.xlsx",
            _build_readiness_summary_xlsx(dashboard),
        )
        for num in LIVE_EXPORT_ITEM_NUMS:
            csv_bytes, csv_name = _dataset_to_csv_bytes(live_datasets[num])
            zf.writestr(f"Live_Exports/{csv_name}", csv_bytes)

        for item in dashboard["items"]:
            num = int(item["item_num"])
            for doc in item.get("documents", []):
                fpath = resolve_dtsc_document_path(doc.get("stored_rel_path"))
                if fpath and os.path.exists(fpath):
                    arc_name = f"Uploaded_Documents/Item_{num:02d}_{doc['id']}_{doc['original_filename']}"
                    zf.write(fpath, arcname=arc_name)

    today_s = ref_d.isoformat()
    return zip_buf.getvalue(), f"68BL_DTSC_Inspection_Readiness_Packet_{today_s}.zip"
