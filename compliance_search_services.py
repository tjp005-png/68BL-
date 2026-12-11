"""68BL Compliance Portal — Unified Records & Date-Range Search Engine.

Searches and aggregates records across all 5 facility data sources over any date
window (or All Dates):
  1. TICKET       — Yellow Entry / Scale weight tickets (truck_logs)
  2. DRUM         — STU / DHSA container drums (drum_inventory + drum_receipt_history)
  3. STU_DISPOSAL — STU-to-Unit-35 landfill disposals & put piles (vpi_disposal_log + stu_put_piles)
  4. SCHEDULE     — Scheduled inbound loads (daily_schedule)
  5. WA_REVIEW    — Waste Acceptance profile reviews (waste_acceptance_log)

Supports:
  - Smart omni-search (single terms, multi-word AND, or comma/space-separated batch ID lists)
  - Targeted filters: Profile #, Manifest #, Ticket / Track #, WIN Code, Generator, Unit / Grid
  - Canonical tonnage & Unit 35 VOC math via domain_metrics (zero STU double-counting)
  - Out-of-range match detection when searching within a narrow date window
  - 3 result views: Detailed Records, Grouped by Profile / WIN, and Daily Rollup
  - Single-record Traceability Detail inspector with linked cradle-to-grave records
  - Multi-tab styled Excel (.xlsx) workbook and UTF-8 CSV exports
"""

from __future__ import annotations

import csv
import io
import json
import re
from collections import defaultdict
from datetime import date, datetime
from typing import Any
from urllib.parse import quote

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from domain_metrics import (
    EXCLUDED_TRUCK_STATUSES,
    classify_wmu_bucket,
    compute_ticket_tons_and_lbs,
    neutralize_excel_formula,
    sanitize_excel_sheet_title,
)

ALL_SOURCES = ("TICKET", "DRUM", "STU_DISPOSAL", "SCHEDULE", "WA_REVIEW")
SOURCE_LABELS = {
    "TICKET": "Yellow / Scale Ticket",
    "DRUM": "STU / DHSA Drum",
    "STU_DISPOSAL": "STU -> 35 Disposal",
    "SCHEDULE": "Scheduled Load",
    "WA_REVIEW": "W.A. Review",
}

UI_RECORD_LIMIT = 2000
EXPORT_RECORD_LIMIT = 25000

_ISO_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})")
_US_DATE_RE = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{2,4})")


def _normalize_iso_date(raw: Any) -> str:
    """Normalize ISO timestamps or M/D/YYYY strings into YYYY-MM-DD (or '')."""
    if raw is None:
        return ""
    s = str(raw).strip()
    if not s:
        return ""
    m = _ISO_DATE_RE.match(s)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    m2 = _US_DATE_RE.match(s)
    if m2:
        mo, dy, yr = int(m2.group(1)), int(m2.group(2)), int(m2.group(3))
        if yr < 100:
            yr += 2000
        try:
            return date(yr, mo, dy).isoformat()
        except ValueError:
            return ""
    return ""


def _safe_float(val: Any) -> float | None:
    if val is None:
        return None
    s = str(val).strip()
    if not s or s.upper() in ("NONE", "NULL", "NAN", "TBD", "?", "N/A", "-"):
        return None
    cleaned = re.sub(r"[^0-9.\-]", "", s)
    if not cleaned or cleaned in ("-", ".", "-."):
        return None
    try:
        return float(cleaned)
    except (ValueError, TypeError):
        return None


def _row_get(row, key: str, default: Any = None) -> Any:
    if row is None:
        return default
    try:
        return row[key]
    except (KeyError, IndexError):
        return default


def _table_exists(conn, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table_name,),
    ).fetchone()
    return row is not None


def _parse_manifests_json(raw_json: Any) -> str:
    if not raw_json:
        return ""
    try:
        parsed = json.loads(raw_json)
        if isinstance(parsed, list):
            parts = [str(x).strip() for x in parsed if str(x).strip()]
            return ", ".join(parts)
        if isinstance(parsed, dict):
            parts = [str(k).strip() for k in parsed.keys() if str(k).strip()]
            return ", ".join(parts)
    except Exception:
        pass
    return str(raw_json).strip()


def _parse_omni_query(raw_q: str) -> tuple[str, list[str]]:
    """Return ('OR' | 'AND', [UPPER_TOKENS]).

    Comma/semicolon/newline lists or space-separated lists of >=2 ID-like tokens
    (each containing a digit, e.g., '545721 545727') match ANY token (OR).
    Plain multi-word text (e.g., 'HERITAGE CNOS') matches ALL tokens (AND).
    """
    q = str(raw_q or "").strip()
    if not q:
        return "AND", []
    if any(sep in q for sep in (",", ";", "\n", "\r")):
        tokens = [t.strip().upper() for t in re.split(r"[,;\r\n]+", q) if t.strip()]
        return ("OR" if len(tokens) > 1 else "AND"), tokens
    tokens = [t.strip().upper() for t in q.split() if t.strip()]
    if len(tokens) >= 2 and all(any(ch.isdigit() for ch in tok) for tok in tokens):
        return "OR", tokens
    return "AND", tokens


def _parse_filter_list(raw_val: str) -> list[str]:
    s = str(raw_val or "").strip()
    if not s:
        return []
    return [t.strip().upper() for t in re.split(r"[,;\r\n]+", s) if t.strip()]


def _batch_load_profiles(conn, profile_numbers: set[str]) -> dict[str, dict[str, Any]]:
    """Batch-fetch canonical Master Profile + WVI metadata for a set of profile numbers."""
    clean_profs = sorted({p.strip().upper() for p in profile_numbers if p and p.strip()})
    if not clean_profs:
        return {}

    prof_map: dict[str, dict[str, Any]] = {}
    has_wvi = _table_exists(conn, "profile_wvi")
    chunk_size = 450

    for i in range(0, len(clean_profs), chunk_size):
        chunk = clean_profs[i : i + chunk_size]
        ph = ",".join(["?"] * len(chunk))
        rows = conn.execute(
            f"""
            SELECT p.rowid AS _rid,
                   TRIM(UPPER(p.profile_number)) AS norm_prof,
                   p.*
            FROM profiles p
            WHERE TRIM(UPPER(p.profile_number)) IN ({ph})
            ORDER BY COALESCE(p.is_user_modified, 0) DESC, p.rowid DESC
            """,
            chunk,
        ).fetchall()
        for r in rows:
            key = r["norm_prof"]
            if key and key not in prof_map:
                prof_map[key] = dict(r)

        if has_wvi:
            w_rows = conn.execute(
                f"""
                SELECT TRIM(UPPER(profile)) AS norm_prof, pw.*
                FROM profile_wvi pw
                WHERE TRIM(UPPER(profile)) IN ({ph})
                ORDER BY pw.rowid DESC
                """,
                chunk,
            ).fetchall()
            seen_wvi: set[str] = set()
            for wr in w_rows:
                key = wr["norm_prof"]
                if not key or key in seen_wvi:
                    continue
                seen_wvi.add(key)
                target = prof_map.setdefault(key, {"profile_number": key})
                target["wvi_voc_ppm"] = _row_get(wr, "voc_ppm")
                target["wvi_ldr"] = _row_get(wr, "ldr")
                target["wvi_treatment"] = _row_get(wr, "treatment_information")
                target["wvi_unloading"] = _row_get(wr, "unloading_instructions")
                target["wvi_verification"] = _row_get(wr, "verification_procedures")
                target["wvi_sulfides"] = _row_get(wr, "sulfides")
                target["wvi_cyanide"] = _row_get(wr, "cyanide")
                target["wvi_free_liquids"] = _row_get(wr, "free_liquids")

    return prof_map


def _resolve_profile_voc(prof_meta: dict[str, Any] | None) -> float | None:
    if not prof_meta:
        return None
    v = _safe_float(prof_meta.get("voc_percentage"))
    if v is not None:
        return v
    return _safe_float(prof_meta.get("wvi_voc_ppm"))


def _format_waste_codes(prof_meta: dict[str, Any] | None, extra: str = "") -> str:
    parts: list[str] = []
    if prof_meta:
        fed = str(prof_meta.get("federal_waste_code") or "").strip()
        st = str(prof_meta.get("state_waste_code") or "").strip()
        if fed:
            parts.append(fed)
        if st and st not in parts:
            parts.append(f"CA:{st}")
    ex = str(extra or "").strip()
    if ex and ex not in parts:
        parts.append(ex)
    return " | ".join(parts)


def _fetch_all_normalized_records(
    conn,
    sources: set[str],
    start_date: str | None,
    end_date: str | None,
    push_date_filter: bool,
) -> list[dict[str, Any]]:
    """Load raw records from selected tables and normalize into a unified schema."""
    raw_tickets = []
    raw_drums: dict[str, dict[str, Any]] = {}
    raw_vpi = []
    raw_piles = []
    raw_sched = []
    raw_wa = []
    referenced_profs: set[str] = set()

    # 1. Yellow / Scale Tickets (truck_logs)
    if "TICKET" in sources and _table_exists(conn, "truck_logs"):
        if push_date_filter and start_date and end_date:
            raw_tickets = conn.execute(
                """
                SELECT id, truck_id, profile_number, manifest_number, load_number,
                       gross_weight, exit_weight, net_weight, cell_location, grid_location,
                       date_received, test_status, sales_order, measured_voc, measured_ph,
                       measured_flashpoint, measured_sulfides, measured_cyanide,
                       measured_free_liquids, specific_gravity, lab_results,
                       rejection_reason, shipping_mode, job_type, container_type,
                       time_in, time_out
                FROM truck_logs
                WHERE date_received BETWEEN ? AND ?
                ORDER BY date_received DESC, id DESC
                """,
                (start_date, end_date),
            ).fetchall()
        else:
            raw_tickets = conn.execute(
                """
                SELECT id, truck_id, profile_number, manifest_number, load_number,
                       gross_weight, exit_weight, net_weight, cell_location, grid_location,
                       date_received, test_status, sales_order, measured_voc, measured_ph,
                       measured_flashpoint, measured_sulfides, measured_cyanide,
                       measured_free_liquids, specific_gravity, lab_results,
                       rejection_reason, shipping_mode, job_type, container_type,
                       time_in, time_out
                FROM truck_logs
                ORDER BY date_received DESC, id DESC
                """
            ).fetchall()
        for r in raw_tickets:
            if r["profile_number"]:
                referenced_profs.add(str(r["profile_number"]).strip().upper())

    # 2. STU / DHSA Drums (drum_inventory + drum_receipt_history, dedup by track_no)
    if "DRUM" in sources:
        if _table_exists(conn, "drum_inventory"):
            rows = conn.execute(
                """
                SELECT id, track_no, inb_prof, display_profile, raw_profile, manifest,
                       job_id, process_type, tag_code, final_tag_code, weight, label_weight,
                       ph, voc_ppm, import_date, location, status, container_size,
                       reject_notes, coding_status
                FROM drum_inventory
                ORDER BY import_date DESC, id DESC
                """
            ).fetchall()
            for r in rows:
                tkey = str(r["track_no"] or f"INV-{r['id']}").strip().upper()
                prof = str(r["display_profile"] or r["inb_prof"] or r["raw_profile"] or "").strip()
                if prof:
                    referenced_profs.add(prof.upper())
                raw_drums[tkey] = {
                    "_table": "drum_inventory",
                    "record_id": str(r["id"]),
                    "track_no": str(r["track_no"] or "").strip(),
                    "profile_number": prof,
                    "manifest_number": str(r["manifest"] or "").strip(),
                    "job_id": str(r["job_id"] or "").strip(),
                    "win_override": str(r["final_tag_code"] or r["tag_code"] or r["process_type"] or "").strip(),
                    "weight_lbs": _safe_float(r["weight"]) or _safe_float(r["label_weight"]) or 0.0,
                    "ph": str(r["ph"] or "").strip(),
                    "voc_ppm": _safe_float(r["voc_ppm"]),
                    "record_date": _normalize_iso_date(r["import_date"]),
                    "location": str(r["location"] or "DHSA").strip(),
                    "status": str(r["status"] or r["coding_status"] or "IN YARD").strip(),
                    "notes": str(r["reject_notes"] or "").strip(),
                }

        if _table_exists(conn, "drum_receipt_history"):
            h_rows = conn.execute(
                """
                SELECT track_no, inb_prof, display_profile, raw_profile, manifest,
                       job_id, process_type, weight_lbs, label_weight, ph, voc_ppm,
                       received_date, last_vpi_date, status, container_size
                FROM drum_receipt_history
                ORDER BY received_date DESC
                """
            ).fetchall()
            for r in h_rows:
                tkey = str(r["track_no"] or "").strip().upper()
                if not tkey or tkey in raw_drums:
                    continue
                prof = str(r["display_profile"] or r["inb_prof"] or r["raw_profile"] or "").strip()
                if prof:
                    referenced_profs.add(prof.upper())
                raw_drums[tkey] = {
                    "_table": "drum_receipt_history",
                    "record_id": f"HIST:{r['track_no']}",
                    "track_no": str(r["track_no"] or "").strip(),
                    "profile_number": prof,
                    "manifest_number": str(r["manifest"] or "").strip(),
                    "job_id": str(r["job_id"] or "").strip(),
                    "win_override": str(r["process_type"] or "").strip(),
                    "weight_lbs": _safe_float(r["weight_lbs"]) or _safe_float(r["label_weight"]) or 0.0,
                    "ph": str(r["ph"] or "").strip(),
                    "voc_ppm": _safe_float(r["voc_ppm"]),
                    "record_date": _normalize_iso_date(r["received_date"] or r["last_vpi_date"]),
                    "location": "Historical Receipt",
                    "status": str(r["status"] or "DISPOSED").strip(),
                    "notes": f"Size: {r['container_size']}" if r["container_size"] else "",
                }

    # 3. STU-to-Landfill Disposals & Put Piles (vpi_disposal_log + stu_put_piles)
    seen_vpi_tracks: set[str] = set()
    if "STU_DISPOSAL" in sources:
        if _table_exists(conn, "vpi_disposal_log"):
            if push_date_filter and start_date and end_date:
                raw_vpi = conn.execute(
                    """
                    SELECT id, batch_id, track_no, processed_date, inb_prof, manifest,
                           job_id, process_type, item_category, weight_lbs, weight_tons,
                           voc_ppm, last_location, vpi_filename
                    FROM vpi_disposal_log
                    WHERE processed_date BETWEEN ? AND ?
                    ORDER BY processed_date DESC, id DESC
                    """,
                    (start_date, end_date),
                ).fetchall()
            else:
                raw_vpi = conn.execute(
                    """
                    SELECT id, batch_id, track_no, processed_date, inb_prof, manifest,
                           job_id, process_type, item_category, weight_lbs, weight_tons,
                           voc_ppm, last_location, vpi_filename
                    FROM vpi_disposal_log
                    ORDER BY processed_date DESC, id DESC
                    """
                ).fetchall()
            for r in raw_vpi:
                if r["inb_prof"]:
                    referenced_profs.add(str(r["inb_prof"]).strip().upper())
                if r["track_no"]:
                    seen_vpi_tracks.add(str(r["track_no"]).strip().upper())

        if _table_exists(conn, "stu_put_piles"):
            raw_piles = conn.execute(
                """
                SELECT id, pad_name, slot_code, grid_location, batch_number, batch_label,
                       operator_initials, track_no, weight_tons, weight_lbs, manifests_json,
                       waste_codes, generator_summary, status, landfill_release_date,
                       landfill_grid, notes, created_at
                FROM stu_put_piles
                ORDER BY COALESCE(NULLIF(landfill_release_date, ''), substr(created_at, 1, 10)) DESC, id DESC
                """
            ).fetchall()

    # 4. Scheduled Inbound Loads (daily_schedule)
    if "SCHEDULE" in sources and _table_exists(conn, "daily_schedule"):
        if push_date_filter and start_date and end_date:
            raw_sched = conn.execute(
                """
                SELECT *
                FROM daily_schedule
                WHERE schedule_date BETWEEN ? AND ?
                ORDER BY schedule_date DESC, order_index ASC, id DESC
                """,
                (start_date, end_date),
            ).fetchall()
        else:
            raw_sched = conn.execute(
                """
                SELECT *
                FROM daily_schedule
                ORDER BY schedule_date DESC, order_index ASC, id DESC
                """
            ).fetchall()
        for r in raw_sched:
            if _row_get(r, "profile_number"):
                referenced_profs.add(str(_row_get(r, "profile_number")).strip().upper())

    # 5. Waste Acceptance Reviews (waste_acceptance_log)
    if "WA_REVIEW" in sources and _table_exists(conn, "waste_acceptance_log"):
        raw_wa = conn.execute(
            """
            SELECT id, profile_number, status, assigned_to, notes, last_updated,
                   generator_requestor, is_archived, date_added, expiration_date,
                   cp1_lab_number
            FROM waste_acceptance_log
            ORDER BY id DESC
            """
        ).fetchall()
        for r in raw_wa:
            if r["profile_number"]:
                referenced_profs.add(str(r["profile_number"]).strip().upper())

    # Batch-load Master Profile + WVI metadata once for all referenced profiles
    prof_map = _batch_load_profiles(conn, referenced_profs)
    normalized: list[dict[str, Any]] = []

    # Normalize TICKET rows
    for r in raw_tickets:
        prof_num = str(r["profile_number"] or "").strip()
        p_meta = prof_map.get(prof_num.upper(), {})
        status_str = str(r["test_status"] or "COMPLETED").strip()
        status_up = status_str.upper()
        is_void = status_up in EXCLUDED_TRUCK_STATUSES
        win_code = str(p_meta.get("win_code") or "").strip().upper()
        cell_loc = str(r["cell_location"] or "").strip()
        grid_loc = str(r["grid_location"] or "").strip()
        mode_str = str(r["shipping_mode"] or r["container_type"] or r["job_type"] or "").strip().upper()
        unit_bucket = classify_wmu_bucket(
            cell_loc,
            win_code=win_code,
            routing_code=mode_str,
            include_drum=True,
        )
        tons, lbs = compute_ticket_tons_and_lbs(
            r["net_weight"], r["gross_weight"], r["exit_weight"], status_str
        )
        meas_voc = _safe_float(r["measured_voc"])
        prof_voc = _resolve_profile_voc(p_meta)
        eff_voc = meas_voc if meas_voc is not None else prof_voc
        voc_source = "Measured" if meas_voc is not None else ("Master DB" if prof_voc is not None else "")

        normalized.append(
            {
                "source_type": "TICKET",
                "source_label": SOURCE_LABELS["TICKET"],
                "record_id": str(r["id"]),
                "date": _normalize_iso_date(r["date_received"]),
                "ticket_or_track": str(r["truck_id"] or "").strip(),
                "load_or_job": str(r["load_number"] or "").strip(),
                "manifest_number": str(r["manifest_number"] or "").strip(),
                "profile_number": prof_num,
                "generator": str(p_meta.get("generator") or p_meta.get("customer_name") or "").strip(),
                "waste_description": str(p_meta.get("waste_description") or p_meta.get("waste_name") or "").strip(),
                "win_code": win_code,
                "waste_codes": _format_waste_codes(p_meta),
                "unit_bucket": unit_bucket,
                "cell_location": cell_loc,
                "grid_location": grid_loc,
                "net_lbs": round(lbs, 1),
                "net_tons": round(tons, 2),
                "est_tons": 0.0,
                "load_count": 0 if is_void else 1,
                "voc_ppm": round(eff_voc, 2) if eff_voc is not None else None,
                "voc_source": voc_source,
                "ph": str(r["measured_ph"] or "").strip(),
                "flashpoint": str(r["measured_flashpoint"] or "").strip(),
                "sales_order": str(r["sales_order"] or "").strip(),
                "status": status_str,
                "is_void_or_rejected": is_void,
                "notes": str(r["rejection_reason"] or r["lab_results"] or "").strip(),
            }
        )

    # Normalize DRUM rows
    for d in raw_drums.values():
        prof_num = d["profile_number"]
        p_meta = prof_map.get(prof_num.upper(), {})
        status_str = d["status"]
        status_up = status_str.upper()
        is_void = status_up in ("DELETED", "REJECTED", "VOID", "VOIDED")
        lbs = 0.0 if is_void else float(d["weight_lbs"] or 0.0)
        tons = lbs / 2000.0
        win_code = (d["win_override"] or str(p_meta.get("win_code") or "")).strip().upper()
        eff_voc = d["voc_ppm"] if d["voc_ppm"] is not None else _resolve_profile_voc(p_meta)
        voc_source = "Drum Lab" if d["voc_ppm"] is not None else ("Master DB" if eff_voc is not None else "")

        normalized.append(
            {
                "source_type": "DRUM",
                "source_label": SOURCE_LABELS["DRUM"],
                "record_id": d["record_id"],
                "date": d["record_date"],
                "ticket_or_track": d["track_no"],
                "load_or_job": d["job_id"],
                "manifest_number": d["manifest_number"],
                "profile_number": prof_num,
                "generator": str(p_meta.get("generator") or p_meta.get("customer_name") or "").strip(),
                "waste_description": str(p_meta.get("waste_description") or p_meta.get("waste_name") or "").strip(),
                "win_code": win_code,
                "waste_codes": _format_waste_codes(p_meta),
                "unit_bucket": "DRUM",
                "cell_location": "DHSA/STU",
                "grid_location": d["location"],
                "net_lbs": round(lbs, 1),
                "net_tons": round(tons, 3),
                "est_tons": 0.0,
                "load_count": 0 if is_void else 1,
                "voc_ppm": round(eff_voc, 2) if eff_voc is not None else None,
                "voc_source": voc_source,
                "ph": d["ph"],
                "flashpoint": "",
                "sales_order": "",
                "status": status_str,
                "is_void_or_rejected": is_void,
                "notes": d["notes"],
            }
        )

    # Normalize STU_DISPOSAL rows (vpi_disposal_log) with official Tonnage Report precedence per date
    from tonnage_services import SPECIAL_EST_TONS, is_tonnage_report_row

    dates_with_official_report: set[str] = set()
    for r in raw_vpi:
        if is_tonnage_report_row(r["batch_id"], r["inb_prof"]):
            d_norm = _normalize_iso_date(r["processed_date"])
            if d_norm:
                dates_with_official_report.add(d_norm)

    for r in raw_vpi:
        prof_num = str(r["inb_prof"] or "").strip()
        p_meta = prof_map.get(prof_num.upper(), {})
        lbs = _safe_float(r["weight_lbs"]) or 0.0
        tons = _safe_float(r["weight_tons"])
        if tons is None:
            tons = lbs / 2000.0
        if lbs <= 0 and tons > 0:
            lbs = tons * 2000.0
        win_code = str(r["process_type"] or p_meta.get("win_code") or "").strip().upper()
        voc_v = _safe_float(r["voc_ppm"])
        if voc_v is None:
            voc_v = _resolve_profile_voc(p_meta)
        rec_date = _normalize_iso_date(r["processed_date"])
        is_report = is_tonnage_report_row(r["batch_id"], r["inb_prof"])
        is_superseded = (not is_report) and (rec_date in dates_with_official_report)
        notes_v = str(r["vpi_filename"] or "").strip()
        if is_superseded:
            notes_v = f"{notes_v} [Superseded by Official Tonnage Report]".strip()
        normalized.append(
            {
                "source_type": "STU_DISPOSAL",
                "source_label": SOURCE_LABELS["STU_DISPOSAL"],
                "record_id": f"VPI:{r['id']}",
                "date": rec_date,
                "ticket_or_track": str(r["track_no"] or "").strip(),
                "load_or_job": str(r["job_id"] or r["batch_id"] or "").strip(),
                "manifest_number": str(r["manifest"] or "").strip(),
                "profile_number": prof_num,
                "generator": str(p_meta.get("generator") or p_meta.get("customer_name") or "").strip(),
                "waste_description": str(p_meta.get("waste_description") or r["item_category"] or "STU Put Pile / Drum Disposal").strip(),
                "win_code": win_code,
                "waste_codes": _format_waste_codes(p_meta),
                "unit_bucket": "STU_TO_35",
                "cell_location": "STU->35",
                "grid_location": str(r["last_location"] or "").strip(),
                "net_lbs": round(lbs, 1),
                "net_tons": round(tons, 2),
                "est_tons": 0.0,
                "load_count": 1,
                "voc_ppm": round(voc_v, 2) if voc_v is not None else None,
                "voc_source": "VPI" if r["voc_ppm"] is not None else ("Master DB" if voc_v is not None else ""),
                "ph": "",
                "flashpoint": "",
                "sales_order": "",
                "status": str(r["item_category"] or "DISPOSED").strip(),
                "is_void_or_rejected": False,
                "is_tonnage_report_row": is_report,
                "is_superseded_vpi": is_superseded,
                "notes": notes_v,
            }
        )

    # Normalize stu_put_piles not already in vpi_disposal_log
    for r in raw_piles:
        track = str(r["track_no"] or "").strip()
        if track and track.upper() in seen_vpi_tracks:
            continue
        lbs = _safe_float(r["weight_lbs"]) or 0.0
        tons = _safe_float(r["weight_tons"])
        if tons is None:
            tons = lbs / 2000.0
        if lbs <= 0 and tons > 0:
            lbs = tons * 2000.0
        release_date_s = str(r["landfill_release_date"] or "").strip()
        rec_date = _normalize_iso_date(release_date_s or r["created_at"])
        loc = str(r["landfill_grid"] or f"{r['pad_name'] or 'WMU 34'} {r['slot_code'] or ''}").strip()
        status_str = str(r["status"] or "PUT PILE").strip()
        status_up = status_str.upper()
        is_void = status_up in ("VOID", "VOIDED", "DELETED", "CANCELLED")
        # Only released/disposed put piles count toward Permit WMU 35 tonnage; PENDING_LAB piles stay staged in STU
        is_released = bool(release_date_s) or status_up in ("RELEASED", "DISPOSED", "LANDFILLED", "COMPLETED")
        pile_bucket = "STU_TO_35" if is_released else "STU"
        pile_cell = "STU->35" if is_released else "STU PAD (STAGED)"
        normalized.append(
            {
                "source_type": "STU_DISPOSAL",
                "source_label": SOURCE_LABELS["STU_DISPOSAL"],
                "record_id": f"PILE:{r['id']}",
                "date": rec_date,
                "ticket_or_track": track or str(r["batch_label"] or r["batch_number"] or f"PILE-{r['id']}").strip(),
                "load_or_job": str(r["batch_label"] or r["batch_number"] or "").strip(),
                "manifest_number": _parse_manifests_json(r["manifests_json"]),
                "profile_number": "",
                "generator": str(r["generator_summary"] or r["operator_initials"] or "STU Pad").strip(),
                "waste_description": "STU Put Pile Batch",
                "win_code": "STU-PILE",
                "waste_codes": str(r["waste_codes"] or "").strip(),
                "unit_bucket": pile_bucket,
                "cell_location": pile_cell,
                "grid_location": loc,
                "net_lbs": round(0.0 if is_void else lbs, 1),
                "net_tons": round(0.0 if is_void else tons, 2),
                "est_tons": 0.0,
                "load_count": 0 if is_void else 1,
                "voc_ppm": None,
                "voc_source": "",
                "ph": "",
                "flashpoint": "",
                "sales_order": "",
                "status": status_str,
                "is_void_or_rejected": is_void,
                "is_tonnage_report_row": False,
                "is_superseded_vpi": False,
                "notes": str(r["notes"] or "").strip(),
            }
        )

    # Normalize SCHEDULE rows with full parity to Daily Schedule classifier & historical scale averages
    if raw_sched:
        from schedule_utils import classify_schedule_load, get_profile_historical_tonnage_map

        sched_profs = [str(_row_get(r, "profile_number") or "").strip() for r in raw_sched if _row_get(r, "profile_number")]
        hist_tonnage_map = get_profile_historical_tonnage_map(conn, sched_profs) if sched_profs else {}
        budget_tons_map: dict[str, float] = {}
        if _table_exists(conn, "tonnage_budget_profiles"):
            try:
                for pr in conn.execute("SELECT TRIM(UPPER(profile_number)) AS prof, est_tons_per_load FROM tonnage_budget_profiles").fetchall():
                    if pr["prof"] and pr["est_tons_per_load"]:
                        budget_tons_map[pr["prof"]] = float(pr["est_tons_per_load"])
            except Exception:
                pass
        sched_bucket_map = {"UNIT35": "U35", "UNIT31": "U31", "STU": "STU", "DRUM": "DRUM", "DRUMS": "DRUM"}
    else:
        hist_tonnage_map = {}
        budget_tons_map = {}
        sched_bucket_map = {}
        classify_schedule_load = None

    for r in raw_sched:
        r_d = dict(r)
        prof_num = str(r_d.get("profile_number") or "").strip()
        prof_up = prof_num.upper()
        if prof_up.endswith(".0") and prof_up[:-2].isdigit():
            prof_up = prof_up[:-2]
        p_meta = prof_map.get(prof_up, {})
        try:
            lc = max(1, int(r_d.get("load_count") or 1))
        except (ValueError, TypeError):
            lc = 1

        row_est = _safe_float(r_d.get("est_tons_per_load")) or 0.0
        hist_info = hist_tonnage_map.get(prof_up, {"hist_loads": 0, "hist_avg_tons": 0.0})
        prof_est = _safe_float(p_meta.get("est_tons_per_load")) or 0.0
        if row_est > 0:
            est_per = row_est
        elif hist_info.get("hist_loads", 0) > 0 and float(hist_info.get("hist_avg_tons") or 0.0) > 0:
            est_per = float(hist_info["hist_avg_tons"])
        elif prof_est > 0:
            est_per = prof_est
        else:
            est_per = float(SPECIAL_EST_TONS.get(prof_up) or budget_tons_map.get(prof_up) or 0.0)
        est_total = round(lc * est_per, 2)

        win_code = str(r_d.get("routing_code") or p_meta.get("win_code") or "").strip().upper()
        r_for_cls = dict(r_d)
        r_for_cls.setdefault("win_code", p_meta.get("win_code"))
        r_for_cls.setdefault("profile_container_type", p_meta.get("shipping_container_type"))
        sched_cls = classify_schedule_load(r_for_cls) if classify_schedule_load else "UNIT35"
        unit_bucket = sched_bucket_map.get(sched_cls, classify_wmu_bucket("", win_code=win_code, routing_code=win_code, include_drum=True))

        voc_v = _safe_float(r_d.get("voc_level"))
        if voc_v is None:
            voc_v = _resolve_profile_voc(p_meta)
        normalized.append(
            {
                "source_type": "SCHEDULE",
                "source_label": SOURCE_LABELS["SCHEDULE"],
                "record_id": str(r_d.get("id")),
                "date": _normalize_iso_date(r_d.get("schedule_date")),
                "ticket_or_track": f"{lc} sched load(s)",
                "load_or_job": str(r_d.get("scheduler_initials") or "").strip(),
                "manifest_number": "",
                "profile_number": prof_num,
                "generator": str(r_d.get("generator") or r_d.get("customer_name") or p_meta.get("generator") or "").strip(),
                "waste_description": str(r_d.get("waste_type") or p_meta.get("waste_description") or "").strip(),
                "win_code": win_code,
                "waste_codes": _format_waste_codes(p_meta),
                "unit_bucket": unit_bucket,
                "cell_location": f"SCHED ({unit_bucket})",
                "grid_location": "",
                "net_lbs": 0.0,
                "net_tons": 0.0,
                "est_tons": est_total,
                "load_count": lc,
                "voc_ppm": round(voc_v, 2) if voc_v is not None else None,
                "voc_source": "Schedule" if _safe_float(r_d.get("voc_level")) is not None else ("Master DB" if voc_v is not None else ""),
                "ph": "",
                "flashpoint": "",
                "sales_order": str(r_d.get("sales_order") or "").strip(),
                "status": "SCHEDULED",
                "is_void_or_rejected": False,
                "notes": str(r_d.get("special_notes") or "").strip(),
            }
        )

    # Normalize WA_REVIEW rows
    for r in raw_wa:
        prof_num = str(r["profile_number"] or "").strip()
        p_meta = prof_map.get(prof_num.upper(), {})
        status_str = str(r["status"] or "Under Review").strip()
        is_archived = bool(r["is_archived"])
        is_void = is_archived or status_str.upper() in ("REJECTED", "CANCELLED", "VOID", "ARCHIVED")
        win_code = str(p_meta.get("win_code") or "").strip().upper()
        rec_date = _normalize_iso_date(r["date_added"] or r["last_updated"])
        voc_v = _resolve_profile_voc(p_meta)
        normalized.append(
            {
                "source_type": "WA_REVIEW",
                "source_label": SOURCE_LABELS["WA_REVIEW"],
                "record_id": str(r["id"]),
                "date": rec_date,
                "ticket_or_track": str(r["cp1_lab_number"] or f"WA-{r['id']}").strip(),
                "load_or_job": str(r["assigned_to"] or "").strip(),
                "manifest_number": "",
                "profile_number": prof_num,
                "generator": str(p_meta.get("generator") or r["generator_requestor"] or "").strip(),
                "waste_description": str(p_meta.get("waste_description") or p_meta.get("waste_name") or "").strip(),
                "win_code": win_code,
                "waste_codes": _format_waste_codes(p_meta),
                "unit_bucket": classify_wmu_bucket("", win_code=win_code, include_drum=True) if win_code else "",
                "cell_location": "W.A. LOG",
                "grid_location": f"Exp {r['expiration_date']}" if r["expiration_date"] else "",
                "net_lbs": 0.0,
                "net_tons": 0.0,
                "est_tons": 0.0,
                "load_count": 1,
                "voc_ppm": round(voc_v, 2) if voc_v is not None else None,
                "voc_source": "Master DB" if voc_v is not None else "",
                "ph": str(p_meta.get("ph_range") or "").strip(),
                "flashpoint": str(p_meta.get("flash_point") or "").strip(),
                "sales_order": "",
                "status": f"{status_str} (Archived)" if is_archived and "ARCHIV" not in status_str.upper() else status_str,
                "is_void_or_rejected": is_void,
                "notes": str(r["notes"] or "").strip(),
            }
        )

    return normalized


def _matches_filters(
    rec: dict[str, Any],
    omni_mode: str,
    omni_tokens: list[str],
    f_profile: list[str],
    f_manifest: list[str],
    f_ticket: list[str],
    f_win: list[str],
    f_generator: list[str],
    f_unit: list[str],
    include_void: bool,
) -> bool:
    if not include_void and rec.get("is_void_or_rejected"):
        return False

    if f_profile:
        prof_u = (rec.get("profile_number") or "").upper()
        if not any(tok in prof_u for tok in f_profile):
            return False

    if f_manifest:
        man_u = (rec.get("manifest_number") or "").upper()
        if not any(tok in man_u for tok in f_manifest):
            return False

    if f_ticket:
        id_blob = " ".join(
            [
                rec.get("ticket_or_track") or "",
                rec.get("load_or_job") or "",
                rec.get("sales_order") or "",
            ]
        ).upper()
        if not any(tok in id_blob for tok in f_ticket):
            return False

    if f_win:
        win_u = (rec.get("win_code") or "").upper()
        if not any(tok in win_u for tok in f_win):
            return False

    if f_generator:
        gen_u = f"{rec.get('generator') or ''} {rec.get('waste_description') or ''}".upper()
        if not any(tok in gen_u for tok in f_generator):
            return False

    if f_unit:
        unit_blob = " ".join(
            [
                rec.get("unit_bucket") or "",
                rec.get("cell_location") or "",
                rec.get("grid_location") or "",
            ]
        ).upper()
        matched_u = False
        for tok in f_unit:
            if tok == "ALL":
                matched_u = True
                break
            if tok in ("U35", "STU", "U31", "DRUM", "STU_TO_35") and (rec.get("unit_bucket") or "").upper() == tok:
                matched_u = True
                break
            if tok in unit_blob:
                matched_u = True
                break
        if not matched_u:
            return False

    if omni_tokens:
        haystack = " ".join(
            [
                rec.get("profile_number") or "",
                rec.get("manifest_number") or "",
                rec.get("ticket_or_track") or "",
                rec.get("load_or_job") or "",
                rec.get("sales_order") or "",
                rec.get("win_code") or "",
                rec.get("generator") or "",
                rec.get("waste_description") or "",
                rec.get("waste_codes") or "",
                rec.get("cell_location") or "",
                rec.get("grid_location") or "",
                rec.get("unit_bucket") or "",
                rec.get("status") or "",
                rec.get("notes") or "",
            ]
        ).upper()
        if omni_mode == "OR":
            if not any(tok in haystack for tok in omni_tokens):
                return False
        else:
            if not all(tok in haystack for tok in omni_tokens):
                return False

    return True


def _compute_rollups_and_summary(records: list[dict[str, Any]]) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    source_counts = {s: 0 for s in ALL_SOURCES}
    u35_direct_tons = 0.0
    stu_inbound_tons = 0.0
    stu_to_35_tons = 0.0
    u31_tons = 0.0
    drum_tons = 0.0
    scheduled_loads = 0
    scheduled_est_tons = 0.0
    received_loads = 0
    void_rejected_count = 0

    u35_voc_num = 0.0
    u35_voc_den = 0.0
    all_voc_num = 0.0
    all_voc_den = 0.0
    max_voc: float | None = None

    unique_profiles: set[str] = set()
    unique_manifests: set[str] = set()
    dates_seen: list[str] = []

    prof_groups: dict[tuple[str, str], dict[str, Any]] = {}
    daily_groups: dict[str, dict[str, Any]] = {}

    # Track dates where official TONNAGE-REPORT rows are present so raw VPI estimates never double-count
    report_dates_in_result: set[str] = {
        rec.get("date")
        for rec in records
        if rec.get("source_type") == "STU_DISPOSAL"
        and rec.get("is_tonnage_report_row")
        and not rec.get("is_void_or_rejected")
        and rec.get("date")
    }

    for rec in records:
        st = rec["source_type"]
        source_counts[st] = source_counts.get(st, 0) + 1
        d_str = rec.get("date") or ""
        if d_str:
            dates_seen.append(d_str)

        prof_u = (rec.get("profile_number") or "").strip().upper()
        win_u = (rec.get("win_code") or "").strip().upper()
        if prof_u:
            unique_profiles.add(prof_u)
        man_raw = (rec.get("manifest_number") or "").strip()
        if man_raw:
            for part in re.split(r"[,;]+", man_raw):
                mp = part.strip().upper()
                if mp:
                    unique_manifests.add(mp)

        is_void = bool(rec.get("is_void_or_rejected"))
        if is_void:
            void_rejected_count += 1

        is_superseded_stu = bool(
            st == "STU_DISPOSAL" and rec.get("is_superseded_vpi") and d_str in report_dates_in_result
        )
        tons = 0.0 if (is_void or is_superseded_stu) else float(rec.get("net_tons") or 0.0)
        voc = rec.get("voc_ppm")
        ub = (rec.get("unit_bucket") or "").upper()

        # Global KPI accumulation (strictly non-void; unreleased STU pad piles & superseded VPI excluded from Permit U35)
        if not is_void:
            if st == "TICKET":
                received_loads += 1
                if ub == "U35":
                    u35_direct_tons += tons
                    if tons > 0 and voc is not None:
                        u35_voc_num += voc * tons
                        u35_voc_den += tons
                elif ub == "STU":
                    stu_inbound_tons += tons
                elif ub == "U31":
                    u31_tons += tons
                elif ub == "DRUM":
                    drum_tons += tons
            elif st == "DRUM":
                received_loads += 1
                drum_tons += tons
            elif st == "STU_DISPOSAL":
                if ub == "STU_TO_35" and not is_superseded_stu:
                    stu_to_35_tons += tons
            elif st == "SCHEDULE":
                scheduled_loads += int(rec.get("load_count") or 0)
                scheduled_est_tons += float(rec.get("est_tons") or 0.0)

            if st in ("TICKET", "DRUM", "STU_DISPOSAL") and tons > 0 and voc is not None:
                all_voc_num += voc * tons
                all_voc_den += tons
            if voc is not None:
                if max_voc is None or voc > max_voc:
                    max_voc = voc

        # Profile / WIN rollup group
        pkey = (prof_u or "(NO PROFILE)", win_u or "—")
        pg = prof_groups.get(pkey)
        if pg is None:
            pg = {
                "profile_number": prof_u or "(NO PROFILE)",
                "win_code": win_u or "—",
                "generator": rec.get("generator") or "",
                "waste_description": rec.get("waste_description") or "",
                "ticket_count": 0,
                "drum_count": 0,
                "stu_disposal_count": 0,
                "schedule_loads": 0,
                "wa_count": 0,
                "wa_latest_status": "",
                "total_received_tons": 0.0,
                "u35_tons": 0.0,
                "stu_tons": 0.0,
                "stu_to_35_tons": 0.0,
                "u31_tons": 0.0,
                "drum_tons": 0.0,
                "est_sched_tons": 0.0,
                "_voc_num": 0.0,
                "_voc_den": 0.0,
                "max_voc_ppm": None,
                "first_date": d_str,
                "last_date": d_str,
                "total_records": 0,
            }
            prof_groups[pkey] = pg

        pg["total_records"] += 1
        if not pg["generator"] and rec.get("generator"):
            pg["generator"] = rec["generator"]
        if not pg["waste_description"] and rec.get("waste_description"):
            pg["waste_description"] = rec["waste_description"]
        if d_str:
            if not pg["first_date"] or d_str < pg["first_date"]:
                pg["first_date"] = d_str
            if not pg["last_date"] or d_str > pg["last_date"]:
                pg["last_date"] = d_str

        if not is_void:
            if st == "TICKET":
                pg["ticket_count"] += 1
                pg["total_received_tons"] += tons
                if ub == "U35":
                    pg["u35_tons"] += tons
                elif ub == "STU":
                    pg["stu_tons"] += tons
                elif ub == "U31":
                    pg["u31_tons"] += tons
                elif ub == "DRUM":
                    pg["drum_tons"] += tons
            elif st == "DRUM":
                pg["drum_count"] += 1
                pg["drum_tons"] += tons
                pg["total_received_tons"] += tons
            elif st == "STU_DISPOSAL":
                if ub == "STU_TO_35" and not is_superseded_stu:
                    pg["stu_disposal_count"] += 1
                    pg["stu_to_35_tons"] += tons
            elif st == "SCHEDULE":
                pg["schedule_loads"] += int(rec.get("load_count") or 0)
                pg["est_sched_tons"] += float(rec.get("est_tons") or 0.0)
            elif st == "WA_REVIEW":
                pg["wa_count"] += 1
                if not pg["wa_latest_status"]:
                    pg["wa_latest_status"] = rec.get("status") or ""

            if st in ("TICKET", "DRUM", "STU_DISPOSAL") and tons > 0 and voc is not None:
                pg["_voc_num"] += voc * tons
                pg["_voc_den"] += tons
            if voc is not None:
                if pg["max_voc_ppm"] is None or voc > pg["max_voc_ppm"]:
                    pg["max_voc_ppm"] = voc

        # Daily Rollup group
        day_key = d_str or "Undated"
        dg = daily_groups.get(day_key)
        if dg is None:
            dg = {
                "date": day_key,
                "ticket_count": 0,
                "drum_count": 0,
                "stu_disposal_count": 0,
                "schedule_loads": 0,
                "wa_count": 0,
                "u35_direct_tons": 0.0,
                "stu_inbound_tons": 0.0,
                "stu_to_35_tons": 0.0,
                "u31_tons": 0.0,
                "drum_tons": 0.0,
                "permit_u35_tons": 0.0,
                "total_inbound_tons": 0.0,
                "_voc_num": 0.0,
                "_voc_den": 0.0,
                "_profiles": set(),
                "total_records": 0,
            }
            daily_groups[day_key] = dg

        dg["total_records"] += 1
        if prof_u:
            dg["_profiles"].add(prof_u)
        if not is_void:
            if st == "TICKET":
                dg["ticket_count"] += 1
                dg["total_inbound_tons"] += tons
                if ub == "U35":
                    dg["u35_direct_tons"] += tons
                    dg["permit_u35_tons"] += tons
                elif ub == "STU":
                    dg["stu_inbound_tons"] += tons
                elif ub == "U31":
                    dg["u31_tons"] += tons
                elif ub == "DRUM":
                    dg["drum_tons"] += tons
            elif st == "DRUM":
                dg["drum_count"] += 1
                dg["drum_tons"] += tons
                dg["total_inbound_tons"] += tons
            elif st == "STU_DISPOSAL":
                if ub == "STU_TO_35" and not is_superseded_stu:
                    dg["stu_disposal_count"] += 1
                    dg["stu_to_35_tons"] += tons
                    dg["permit_u35_tons"] += tons
            elif st == "SCHEDULE":
                dg["schedule_loads"] += int(rec.get("load_count") or 0)
            elif st == "WA_REVIEW":
                dg["wa_count"] += 1

            if st in ("TICKET", "DRUM", "STU_DISPOSAL") and tons > 0 and voc is not None:
                dg["_voc_num"] += voc * tons
                dg["_voc_den"] += tons

    profile_rollup = []
    for pg in prof_groups.values():
        avg_voc = round(pg["_voc_num"] / pg["_voc_den"], 2) if pg["_voc_den"] > 0 else None
        profile_rollup.append(
            {
                "profile_number": pg["profile_number"],
                "win_code": pg["win_code"],
                "generator": pg["generator"],
                "waste_description": pg["waste_description"],
                "ticket_count": pg["ticket_count"],
                "drum_count": pg["drum_count"],
                "stu_disposal_count": pg["stu_disposal_count"],
                "schedule_loads": pg["schedule_loads"],
                "wa_count": pg["wa_count"],
                "wa_latest_status": pg["wa_latest_status"],
                "total_received_tons": round(pg["total_received_tons"], 2),
                "u35_tons": round(pg["u35_tons"], 2),
                "stu_tons": round(pg["stu_tons"], 2),
                "stu_to_35_tons": round(pg["stu_to_35_tons"], 2),
                "u31_tons": round(pg["u31_tons"], 2),
                "drum_tons": round(pg["drum_tons"], 2),
                "est_sched_tons": round(pg["est_sched_tons"], 2),
                "weighted_avg_voc_ppm": avg_voc,
                "max_voc_ppm": round(pg["max_voc_ppm"], 2) if pg["max_voc_ppm"] is not None else None,
                "first_date": pg["first_date"],
                "last_date": pg["last_date"],
                "total_records": pg["total_records"],
            }
        )
    profile_rollup.sort(
        key=lambda x: (x["total_received_tons"] + x["stu_to_35_tons"], x["total_records"], x["profile_number"]),
        reverse=True,
    )

    daily_rollup = []
    for dg in daily_groups.values():
        avg_voc = round(dg["_voc_num"] / dg["_voc_den"], 2) if dg["_voc_den"] > 0 else None
        top_profs = sorted(dg["_profiles"])
        daily_rollup.append(
            {
                "date": dg["date"],
                "ticket_count": dg["ticket_count"],
                "drum_count": dg["drum_count"],
                "stu_disposal_count": dg["stu_disposal_count"],
                "schedule_loads": dg["schedule_loads"],
                "wa_count": dg["wa_count"],
                "u35_direct_tons": round(dg["u35_direct_tons"], 2),
                "stu_inbound_tons": round(dg["stu_inbound_tons"], 2),
                "stu_to_35_tons": round(dg["stu_to_35_tons"], 2),
                "u31_tons": round(dg["u31_tons"], 2),
                "drum_tons": round(dg["drum_tons"], 2),
                "permit_u35_tons": round(dg["permit_u35_tons"], 2),
                "total_inbound_tons": round(dg["total_inbound_tons"], 2),
                "weighted_avg_voc_ppm": avg_voc,
                "unique_profiles_count": len(top_profs),
                "sample_profiles": ", ".join(top_profs[:4]) + (f" +{len(top_profs) - 4}" if len(top_profs) > 4 else ""),
                "total_records": dg["total_records"],
            }
        )
    daily_rollup.sort(key=lambda x: x["date"], reverse=True)

    total_inbound_tons = u35_direct_tons + stu_inbound_tons + u31_tons + drum_tons
    permit_u35_tons = u35_direct_tons + stu_to_35_tons
    summary = {
        "total_records": len(records),
        "source_counts": source_counts,
        "received_loads": received_loads,
        "total_inbound_tons": round(total_inbound_tons, 2),
        "permit_u35_tons": round(permit_u35_tons, 2),
        "u35_direct_tons": round(u35_direct_tons, 2),
        "stu_inbound_tons": round(stu_inbound_tons, 2),
        "stu_to_35_tons": round(stu_to_35_tons, 2),
        "u31_tons": round(u31_tons, 2),
        "drum_tons": round(drum_tons, 2),
        "scheduled_loads": scheduled_loads,
        "scheduled_est_tons": round(scheduled_est_tons, 2),
        "wa_reviews_count": source_counts["WA_REVIEW"],
        "void_rejected_count": void_rejected_count,
        "u35_weighted_voc_ppm": round(u35_voc_num / u35_voc_den, 2) if u35_voc_den > 0 else None,
        "overall_weighted_voc_ppm": round(all_voc_num / all_voc_den, 2) if all_voc_den > 0 else None,
        "max_voc_ppm": round(max_voc, 2) if max_voc is not None else None,
        "unique_profiles": len(unique_profiles),
        "unique_manifests": len(unique_manifests),
        "min_date": min(dates_seen) if dates_seen else "",
        "max_date": max(dates_seen) if dates_seen else "",
    }
    return summary, profile_rollup, daily_rollup


def run_compliance_range_search(
    conn,
    params: dict[str, Any],
    *,
    max_records: int = UI_RECORD_LIMIT,
) -> dict[str, Any]:
    """Execute unified 5-source compliance range search and build rollups."""
    today = date.today()
    all_dates = str(params.get("all_dates") or "").strip().lower() in ("1", "true", "yes", "on")
    start_date = _normalize_iso_date(params.get("start_date"))
    end_date = _normalize_iso_date(params.get("end_date"))
    if not all_dates:
        if not start_date:
            start_date = date(today.year, 1, 1).isoformat()
        if not end_date:
            end_date = today.isoformat()
        if start_date > end_date:
            start_date, end_date = end_date, start_date

    raw_sources = str(params.get("sources") or "ALL").strip().upper()
    if not raw_sources or raw_sources == "ALL":
        selected_sources = set(ALL_SOURCES)
    else:
        parsed_s = {s.strip() for s in raw_sources.split(",") if s.strip() in ALL_SOURCES}
        selected_sources = parsed_s or set(ALL_SOURCES)

    include_void = str(params.get("include_void") or "").strip().lower() in ("1", "true", "yes", "on")

    raw_q = str(params.get("q") or "").strip()
    omni_mode, omni_tokens = _parse_omni_query(raw_q)
    f_profile = _parse_filter_list(params.get("profile") or "")
    f_manifest = _parse_filter_list(params.get("manifest") or "")
    f_ticket = _parse_filter_list(params.get("ticket") or "")
    f_win = _parse_filter_list(params.get("win_code") or "")
    f_generator = _parse_filter_list(params.get("generator") or "")
    raw_unit = str(params.get("unit") or "").strip()
    f_unit = _parse_filter_list(raw_unit) if raw_unit.upper() != "ALL" else []

    has_criteria = any([omni_tokens, f_profile, f_manifest, f_ticket, f_win, f_generator, f_unit])

    # When a search query/filter is active inside a date window, load without SQL date
    # pushdown so we can compute exact out_of_range_count in a single fast pass.
    push_date_filter = (not all_dates) and (not has_criteria)

    all_rows = _fetch_all_normalized_records(
        conn,
        sources=selected_sources,
        start_date=start_date if not all_dates else None,
        end_date=end_date if not all_dates else None,
        push_date_filter=push_date_filter,
    )

    in_range: list[dict[str, Any]] = []
    out_of_range_dates: list[str] = []
    out_of_range_count = 0

    for rec in all_rows:
        if not _matches_filters(
            rec,
            omni_mode=omni_mode,
            omni_tokens=omni_tokens,
            f_profile=f_profile,
            f_manifest=f_manifest,
            f_ticket=f_ticket,
            f_win=f_win,
            f_generator=f_generator,
            f_unit=f_unit,
            include_void=include_void,
        ):
            continue

        d_str = rec.get("date") or ""
        if all_dates:
            in_range.append(rec)
        else:
            if d_str and start_date <= d_str <= end_date:
                in_range.append(rec)
            else:
                out_of_range_count += 1
                if d_str:
                    out_of_range_dates.append(d_str)

    # Suppress superseded raw VPI estimate rows when an official TONNAGE-REPORT row exists for the same date
    # (unless include_void=True, or a targeted profile/manifest filter excluded the summary report row).
    report_dates_in_range = {
        rec.get("date")
        for rec in in_range
        if rec.get("source_type") == "STU_DISPOSAL"
        and rec.get("is_tonnage_report_row")
        and not rec.get("is_void_or_rejected")
        and rec.get("date")
    }
    if report_dates_in_range and not include_void:
        in_range = [
            rec
            for rec in in_range
            if not (
                rec.get("source_type") == "STU_DISPOSAL"
                and rec.get("is_superseded_vpi")
                and rec.get("date") in report_dates_in_range
            )
        ]

    in_range.sort(key=lambda r: (r.get("date") or "", r.get("source_type") or "", r.get("record_id") or ""), reverse=True)
    summary, profile_rollup, daily_rollup = _compute_rollups_and_summary(in_range)

    truncated = len(in_range) > max_records
    returned_records = in_range[:max_records] if truncated else in_range

    return {
        "filters": {
            "q": raw_q,
            "profile": str(params.get("profile") or "").strip(),
            "manifest": str(params.get("manifest") or "").strip(),
            "ticket": str(params.get("ticket") or "").strip(),
            "win_code": str(params.get("win_code") or "").strip(),
            "generator": str(params.get("generator") or "").strip(),
            "unit": raw_unit or "ALL",
            "sources": sorted(selected_sources),
            "start_date": start_date if not all_dates else "",
            "end_date": end_date if not all_dates else "",
            "all_dates": all_dates,
            "include_void": include_void,
        },
        "summary": summary,
        "profile_rollup": profile_rollup,
        "daily_rollup": daily_rollup,
        "records": returned_records,
        "total_matched": len(in_range),
        "truncated": truncated,
        "record_limit": max_records,
        "out_of_range": {
            "count": out_of_range_count,
            "min_date": min(out_of_range_dates) if out_of_range_dates else "",
            "max_date": max(out_of_range_dates) if out_of_range_dates else "",
        },
    }


def get_compliance_record_detail(conn, source_type: str, record_id: str) -> dict[str, Any]:
    """Return full detail, Master Profile WVI/LDR specs, linked records & deep links."""
    st = str(source_type or "").strip().upper()
    rid = str(record_id or "").strip()
    if st not in ALL_SOURCES or not rid:
        raise ValueError("Invalid record source_type or id.")

    record: dict[str, Any] = {}
    profile_num = ""
    manifest_num = ""
    record_date = ""
    deep_links: list[dict[str, str]] = []

    if st == "TICKET":
        row = conn.execute("SELECT * FROM truck_logs WHERE id = ?", (int(rid),)).fetchone()
        if not row:
            raise ValueError("Ticket record not found.")
        d = dict(row)
        tons, lbs = compute_ticket_tons_and_lbs(
            d.get("net_weight"), d.get("gross_weight"), d.get("exit_weight"), d.get("test_status")
        )
        profile_num = str(d.get("profile_number") or "").strip()
        manifest_num = str(d.get("manifest_number") or "").strip()
        record_date = _normalize_iso_date(d.get("date_received"))
        record = {
            "title": f"Yellow / Scale Ticket #{d.get('truck_id') or d.get('id')}",
            "source_type": st,
            "source_label": SOURCE_LABELS[st],
            "date": record_date,
            "status": d.get("test_status") or "COMPLETED",
            "fields": [
                ("Weight Ticket #", d.get("truck_id") or "—"),
                ("Load #", d.get("load_number") or "—"),
                ("Manifest #", manifest_num or "—"),
                ("Profile #", profile_num or "—"),
                ("Sales Order", d.get("sales_order") or "—"),
                ("Date Received", record_date or "—"),
                ("Unit / Cell", d.get("cell_location") or "—"),
                ("Grid / Bay", d.get("grid_location") or "—"),
                ("Gross / Tare Weight", f"{d.get('gross_weight') or '—'} / {d.get('exit_weight') or '—'}"),
                ("Net Weight", f"{lbs:,.1f} lbs ({tons:.2f} t)"),
                ("Measured VOC", f"{d.get('measured_voc')} ppm" if d.get("measured_voc") is not None else "Master Profile / N/A"),
                ("Measured pH", d.get("measured_ph") or "—"),
                ("Flashpoint", d.get("measured_flashpoint") or "—"),
                ("Sulfides / Cyanide", f"{d.get('measured_sulfides') or '—'} / {d.get('measured_cyanide') or '—'}"),
                ("Free Liquids / SG", f"{d.get('measured_free_liquids') or '—'} / {d.get('specific_gravity') or '—'}"),
                ("Time In / Out", f"{d.get('time_in') or '—'} / {d.get('time_out') or '—'}"),
                ("Lab Results / Notes", d.get("rejection_reason") or d.get("lab_results") or "—"),
            ],
        }
        if record_date:
            deep_links.append({"label": f"Open Yellow Entry ({record_date})", "url": f"/yellow_entry?date={quote(record_date)}"})
            deep_links.append({"label": f"Open Daily Reports ({record_date})", "url": f"/reports?date={quote(record_date)}"})

    elif st == "DRUM":
        if rid.startswith("HIST:"):
            tno = rid[5:]
            row = conn.execute(
                "SELECT * FROM drum_receipt_history WHERE TRIM(UPPER(track_no)) = TRIM(UPPER(?))",
                (tno,),
            ).fetchone()
            if not row:
                raise ValueError("Historical drum record not found.")
            d = dict(row)
            profile_num = str(d.get("display_profile") or d.get("inb_prof") or "").strip()
            manifest_num = str(d.get("manifest") or "").strip()
            record_date = _normalize_iso_date(d.get("received_date") or d.get("last_vpi_date"))
            lbs = _safe_float(d.get("weight_lbs")) or _safe_float(d.get("label_weight")) or 0.0
            record = {
                "title": f"Historical Drum {d.get('track_no')}",
                "source_type": st,
                "source_label": SOURCE_LABELS[st],
                "date": record_date,
                "status": d.get("status") or "DISPOSED",
                "fields": [
                    ("Track / VPI #", d.get("track_no") or "—"),
                    ("Job ID", d.get("job_id") or "—"),
                    ("Manifest #", manifest_num or "—"),
                    ("Profile #", profile_num or "—"),
                    ("Process Type", d.get("process_type") or "—"),
                    ("Weight", f"{lbs:,.1f} lbs ({lbs / 2000.0:.3f} t)"),
                    ("VOC (ppm)", d.get("voc_ppm") if d.get("voc_ppm") is not None else "—"),
                    ("pH", d.get("ph") or "—"),
                    ("Container Size", d.get("container_size") or "—"),
                    ("Received Date", record_date or "—"),
                ],
            }
        else:
            row = conn.execute("SELECT * FROM drum_inventory WHERE id = ?", (int(rid),)).fetchone()
            if not row:
                raise ValueError("Drum inventory record not found.")
            d = dict(row)
            profile_num = str(d.get("display_profile") or d.get("inb_prof") or "").strip()
            manifest_num = str(d.get("manifest") or "").strip()
            record_date = _normalize_iso_date(d.get("import_date"))
            lbs = _safe_float(d.get("weight")) or _safe_float(d.get("label_weight")) or 0.0
            record = {
                "title": f"STU / DHSA Drum {d.get('track_no') or d.get('id')}",
                "source_type": st,
                "source_label": SOURCE_LABELS[st],
                "date": record_date,
                "status": d.get("status") or "IN YARD",
                "fields": [
                    ("Track / VPI #", d.get("track_no") or "—"),
                    ("Job ID", d.get("job_id") or "—"),
                    ("Manifest #", manifest_num or "—"),
                    ("Profile #", profile_num or "—"),
                    ("Tag / Process Code", d.get("final_tag_code") or d.get("tag_code") or d.get("process_type") or "—"),
                    ("Yard Location", d.get("location") or "—"),
                    ("Weight", f"{lbs:,.1f} lbs ({lbs / 2000.0:.3f} t)"),
                    ("VOC (ppm)", d.get("voc_ppm") if d.get("voc_ppm") is not None else "—"),
                    ("pH", d.get("ph") or "—"),
                    ("Coding Status", d.get("coding_status") or "—"),
                    ("Reject / Notes", d.get("reject_notes") or "—"),
                ],
            }
        deep_links.append({"label": "Open STU & Drum Hub", "url": "/stu/hub?view=inventory"})

    elif st == "STU_DISPOSAL":
        if rid.startswith("PILE:"):
            pid = int(rid[5:])
            row = conn.execute("SELECT * FROM stu_put_piles WHERE id = ?", (pid,)).fetchone()
            if not row:
                raise ValueError("Put pile record not found.")
            d = dict(row)
            manifest_num = _parse_manifests_json(d.get("manifests_json"))
            record_date = _normalize_iso_date(d.get("landfill_release_date") or d.get("created_at"))
            record = {
                "title": f"STU Put Pile {d.get('batch_label') or d.get('track_no') or pid}",
                "source_type": st,
                "source_label": SOURCE_LABELS[st],
                "date": record_date,
                "status": d.get("status") or "PUT PILE",
                "fields": [
                    ("Batch / Track #", d.get("batch_label") or d.get("track_no") or "—"),
                    ("Pad / Slot", f"{d.get('pad_name') or 'WMU 34'} {d.get('slot_code') or ''}".strip()),
                    ("Landfill Grid", d.get("landfill_grid") or "—"),
                    ("Manifests", manifest_num or "—"),
                    ("Waste Codes", d.get("waste_codes") or "—"),
                    ("Weight", f"{_safe_float(d.get('weight_tons')) or 0.0:.2f} t"),
                    ("Operator", d.get("operator_initials") or "—"),
                    ("Retreat Count", d.get("retreat_count") or 0),
                    ("Notes", d.get("notes") or "—"),
                ],
            }
            deep_links.append({"label": "Open Put Pile Map", "url": "/stu/hub?view=put_piles"})
        else:
            vid = int(rid[4:]) if rid.startswith("VPI:") else int(rid)
            row = conn.execute("SELECT * FROM vpi_disposal_log WHERE id = ?", (vid,)).fetchone()
            if not row:
                raise ValueError("VPI disposal record not found.")
            d = dict(row)
            profile_num = str(d.get("inb_prof") or "").strip()
            manifest_num = str(d.get("manifest") or "").strip()
            record_date = _normalize_iso_date(d.get("processed_date"))
            record = {
                "title": f"STU -> 35 Disposal {d.get('track_no') or vid}",
                "source_type": st,
                "source_label": SOURCE_LABELS[st],
                "date": record_date,
                "status": d.get("item_category") or "DISPOSED",
                "fields": [
                    ("Track #", d.get("track_no") or "—"),
                    ("Batch ID", d.get("batch_id") or "—"),
                    ("Job ID", d.get("job_id") or "—"),
                    ("Manifest #", manifest_num or "—"),
                    ("Profile #", profile_num or "—"),
                    ("Process Type", d.get("process_type") or "—"),
                    ("Weight", f"{_safe_float(d.get('weight_lbs')) or 0.0:,.1f} lbs ({_safe_float(d.get('weight_tons')) or 0.0:.2f} t)"),
                    ("VOC (ppm)", d.get("voc_ppm") if d.get("voc_ppm") is not None else "—"),
                    ("Last Location", d.get("last_location") or "—"),
                    ("VPI File", d.get("vpi_filename") or "—"),
                ],
            }
            deep_links.append({"label": "Open Landfill Disposals", "url": "/stu/hub?view=disposals"})

    elif st == "SCHEDULE":
        row = conn.execute("SELECT * FROM daily_schedule WHERE id = ?", (int(rid),)).fetchone()
        if not row:
            raise ValueError("Schedule record not found.")
        d = dict(row)
        profile_num = str(d.get("profile_number") or "").strip()
        record_date = _normalize_iso_date(d.get("schedule_date"))
        record = {
            "title": f"Scheduled Inbound — {profile_num or 'Load'}",
            "source_type": st,
            "source_label": SOURCE_LABELS[st],
            "date": record_date,
            "status": "SCHEDULED",
            "fields": [
                ("Schedule Date", record_date or "—"),
                ("Profile #", profile_num or "—"),
                ("Generator / Customer", d.get("generator") or d.get("customer_name") or "—"),
                ("Scheduled Loads", d.get("load_count") or 1),
                ("Routing / WIN Code", d.get("routing_code") or "—"),
                ("Sales Order", d.get("sales_order") or "—"),
                ("Est. Tons / Load", d.get("est_tons_per_load") or "—"),
                ("VOC Level", d.get("voc_level") or "—"),
                ("Scheduler", d.get("scheduler_initials") or "—"),
                ("Notes", d.get("special_notes") or "—"),
            ],
        }
        if record_date:
            deep_links.append({"label": f"Open Daily Schedule ({record_date})", "url": f"/schedule?date={quote(record_date)}"})

    elif st == "WA_REVIEW":
        row = conn.execute("SELECT * FROM waste_acceptance_log WHERE id = ?", (int(rid),)).fetchone()
        if not row:
            raise ValueError("Waste Acceptance record not found.")
        d = dict(row)
        profile_num = str(d.get("profile_number") or "").strip()
        record_date = _normalize_iso_date(d.get("date_added") or d.get("last_updated"))
        record = {
            "title": f"Waste Acceptance Review — {profile_num or rid}",
            "source_type": st,
            "source_label": SOURCE_LABELS[st],
            "date": record_date,
            "status": d.get("status") or "Under Review",
            "fields": [
                ("Profile #", profile_num or "—"),
                ("Review Status", d.get("status") or "—"),
                ("Assigned To", d.get("assigned_to") or "—"),
                ("Generator / Requestor", d.get("generator_requestor") or "—"),
                ("CP1 Lab #", d.get("cp1_lab_number") or "—"),
                ("Date Added", d.get("date_added") or "—"),
                ("Last Updated", d.get("last_updated") or "—"),
                ("Expiration Date", d.get("expiration_date") or "—"),
                ("Archived", "Yes" if d.get("is_archived") else "No"),
                ("Review Notes", d.get("notes") or "—"),
            ],
        }
        deep_links.append({"label": "Open Waste Acceptance Log", "url": "/approvals"})

    # Master Profile & WVI Specs
    prof_spec = None
    if profile_num:
        pm = _batch_load_profiles(conn, {profile_num}).get(profile_num.upper())
        if pm:
            prof_spec = {
                "profile_number": pm.get("profile_number") or profile_num,
                "generator": pm.get("generator") or pm.get("customer_name") or "—",
                "win_code": pm.get("win_code") or "—",
                "status": pm.get("status") or "—",
                "expiration_date": pm.get("expiration_date") or "—",
                "waste_description": pm.get("waste_description") or pm.get("waste_name") or "—",
                "waste_codes": _format_waste_codes(pm) or "—",
                "ldr": pm.get("wvi_ldr") or pm.get("ldr_required") or pm.get("ldr_option") or "Check WVI",
                "voc_db": _resolve_profile_voc(pm),
                "ph_range": pm.get("ph_range") or "—",
                "flash_point": pm.get("flash_point") or "—",
                "treatment": pm.get("wvi_treatment") or pm.get("treatment_recipe") or "None specified",
                "unloading": pm.get("wvi_unloading") or pm.get("special_handling") or "Standard",
            }
        deep_links.insert(
            0,
            {
                "label": f"Open Master Profile ({profile_num})",
                "url": f"/approvals/profiles?selected_profile={quote(profile_num)}",
            },
        )

    # Linked cradle-to-grave records sharing same manifest (preferred) or profile
    linked_records: list[dict[str, Any]] = []
    primary_manifest = manifest_num.split(",")[0].strip() if manifest_num else ""
    if primary_manifest:
        linked_res = run_compliance_range_search(
            conn,
            {"manifest": primary_manifest, "all_dates": "1", "include_void": "1"},
            max_records=30,
        )
        linked_records = [
            r for r in linked_res["records"]
            if not (r["source_type"] == st and r["record_id"] == rid)
        ][:20]
    elif profile_num:
        linked_res = run_compliance_range_search(
            conn,
            {"profile": profile_num, "all_dates": "1"},
            max_records=20,
        )
        linked_records = [
            r for r in linked_res["records"]
            if not (r["source_type"] == st and r["record_id"] == rid)
        ][:12]

    return {
        "record": record,
        "profile_spec": prof_spec,
        "linked_records": linked_records,
        "linked_by": f"Manifest {primary_manifest}" if primary_manifest else (f"Profile {profile_num}" if profile_num else ""),
        "deep_links": deep_links,
    }


def export_compliance_search_excel(conn, params: dict[str, Any]) -> tuple[io.BytesIO, str]:
    """Generate a 4-sheet styled Excel (.xlsx) workbook for the filtered compliance search."""
    data = run_compliance_range_search(conn, params, max_records=EXPORT_RECORD_LIMIT)
    f = data["filters"]
    s = data["summary"]

    wb = openpyxl.Workbook()

    crimson_fill = PatternFill(start_color="970000", end_color="970000", fill_type="solid")
    dark_fill = PatternFill(start_color="1B202A", end_color="1B202A", fill_type="solid")
    sub_fill = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")
    zebra_fill = PatternFill(start_color="F8FAFC", end_color="F8FAFC", fill_type="solid")
    white_bold = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    hdr_font = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
    bold_font = Font(name="Calibri", size=10, bold=True, color="0F172A")
    body_font = Font(name="Calibri", size=10, color="0F172A")
    thin_border = Border(
        left=Side(style="thin", color="CBD5E1"),
        right=Side(style="thin", color="CBD5E1"),
        top=Side(style="thin", color="CBD5E1"),
        bottom=Side(style="thin", color="CBD5E1"),
    )

    def _style_table_sheet(ws, title_text: str, headers: list[str], rows_out: list[list[Any]], num_formats: dict[int, str]):
        ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=len(headers))
        tcell = ws.cell(row=1, column=1, value=neutralize_excel_formula(title_text))
        tcell.fill = crimson_fill
        tcell.font = white_bold
        tcell.alignment = Alignment(horizontal="left", vertical="center")
        ws.row_dimensions[1].height = 24

        for c_idx, h in enumerate(headers, start=1):
            cell = ws.cell(row=2, column=c_idx, value=h)
            cell.fill = dark_fill
            cell.font = hdr_font
            cell.alignment = Alignment(horizontal="center", vertical="center")
            cell.border = thin_border
        ws.row_dimensions[2].height = 20
        ws.freeze_panes = "A3"

        for r_idx, r_vals in enumerate(rows_out, start=3):
            for c_idx, raw_v in enumerate(r_vals, start=1):
                val = neutralize_excel_formula(raw_v) if isinstance(raw_v, str) else raw_v
                cell = ws.cell(row=r_idx, column=c_idx, value=val)
                cell.font = body_font
                cell.border = thin_border
                if r_idx % 2 == 0:
                    cell.fill = zebra_fill
                if c_idx in num_formats and isinstance(val, (int, float)):
                    cell.number_format = num_formats[c_idx]
                    cell.alignment = Alignment(horizontal="right", vertical="center")
                else:
                    cell.alignment = Alignment(horizontal="left", vertical="center")

        for c_idx in range(1, len(headers) + 1):
            max_len = len(str(headers[c_idx - 1]))
            for r_idx in range(3, min(len(rows_out) + 3, 250)):
                v = ws.cell(row=r_idx, column=c_idx).value
                if v is not None:
                    max_len = max(max_len, len(str(v)))
            ws.column_dimensions[get_column_letter(c_idx)].width = min(max(max_len + 3, 11), 42)

    # Sheet 1: Summary & KPIs
    ws1 = wb.active
    ws1.title = sanitize_excel_sheet_title("Summary & KPIs")
    date_label = "All Dates" if f["all_dates"] else f"{f['start_date']} to {f['end_date']}"
    summary_rows = [
        ["Generated At", datetime.now().strftime("%Y-%m-%d %H:%M:%S")],
        ["Date Window", date_label],
        ["Omni-Search Query", f["q"] or "(All)"],
        ["Profile Filter", f["profile"] or "(All)"],
        ["Manifest Filter", f["manifest"] or "(All)"],
        ["Ticket / Track Filter", f["ticket"] or "(All)"],
        ["WIN Code Filter", f["win_code"] or "(All)"],
        ["Generator Filter", f["generator"] or "(All)"],
        ["Unit / Grid Filter", f["unit"] or "ALL"],
        ["Record Sources", ", ".join(f["sources"])],
        ["Include Void / Rejected", "Yes" if f["include_void"] else "No"],
        ["", ""],
        ["Total Matching Records", s["total_records"]],
        ["Active Received Loads (Tickets + Drums)", s["received_loads"]],
        ["Permit Unit 35 Tons (Direct U35 + STU->35)", s["permit_u35_tons"]],
        ["Unit 35 Direct Tons", s["u35_direct_tons"]],
        ["STU -> 35 Disposal Tons", s["stu_to_35_tons"]],
        ["STU Inbound Tons (Tracked Separately)", s["stu_inbound_tons"]],
        ["Unit 31 Liquid Tons", s["u31_tons"]],
        ["Drum Tons", s["drum_tons"]],
        ["Total Inbound Tons (U35 + STU + U31 + Drums)", s["total_inbound_tons"]],
        ["Scheduled Loads (Pre-Arrival)", s["scheduled_loads"]],
        ["Scheduled Est. Tons", s["scheduled_est_tons"]],
        ["Unit 35 Weighted Avg VOC (ppm)", s["u35_weighted_voc_ppm"] if s["u35_weighted_voc_ppm"] is not None else "N/A"],
        ["Overall Weighted Avg VOC (ppm)", s["overall_weighted_voc_ppm"] if s["overall_weighted_voc_ppm"] is not None else "N/A"],
        ["Max VOC (ppm)", s["max_voc_ppm"] if s["max_voc_ppm"] is not None else "N/A"],
        ["Unique Profiles", s["unique_profiles"]],
        ["Unique Manifests", s["unique_manifests"]],
    ]
    _style_table_sheet(
        ws1,
        f"Clean Harbors 68BL — Compliance Range Search Summary ({date_label})",
        ["Metric / Filter", "Value"],
        summary_rows,
        {2: "#,##0.00"},
    )
    ws1.column_dimensions["A"].width = 44
    ws1.column_dimensions["B"].width = 36

    # Sheet 2: By Profile & WIN
    ws2 = wb.create_sheet(title=sanitize_excel_sheet_title("By Profile & WIN"))
    p_headers = [
        "Profile #", "WIN Code", "Generator", "Waste Description",
        "Tickets", "Drums", "STU Disposals", "Sched Loads", "W.A. Reviews",
        "Total Recv Tons", "U35 Tons", "STU Inbound Tons", "STU->35 Tons", "U31 Tons", "Drum Tons",
        "Weighted VOC (ppm)", "Max VOC (ppm)", "First Date", "Last Date",
    ]
    p_rows = [
        [
            p["profile_number"], p["win_code"], p["generator"], p["waste_description"],
            p["ticket_count"], p["drum_count"], p["stu_disposal_count"], p["schedule_loads"], p["wa_count"],
            p["total_received_tons"], p["u35_tons"], p["stu_tons"], p["stu_to_35_tons"], p["u31_tons"], p["drum_tons"],
            p["weighted_avg_voc_ppm"], p["max_voc_ppm"], p["first_date"], p["last_date"],
        ]
        for p in data["profile_rollup"]
    ]
    _style_table_sheet(
        ws2,
        f"Grouped by Profile & WIN Code ({date_label})",
        p_headers,
        p_rows,
        {5: "#,##0", 6: "#,##0", 7: "#,##0", 8: "#,##0", 9: "#,##0", 10: "#,##0.00", 11: "#,##0.00", 12: "#,##0.00", 13: "#,##0.00", 14: "#,##0.00", 15: "#,##0.00", 16: "#,##0.00", 17: "#,##0.00"},
    )

    # Sheet 3: Daily Rollup
    ws3 = wb.create_sheet(title=sanitize_excel_sheet_title("Daily Rollup"))
    d_headers = [
        "Date", "Tickets", "Drums", "STU Disposals", "Sched Loads",
        "U35 Direct Tons", "STU->35 Tons", "Permit U35 Total", "STU Inbound Tons",
        "U31 Liquid Tons", "Drum Tons", "Total Inbound Tons", "Weighted VOC (ppm)", "Profiles",
    ]
    d_rows = [
        [
            d["date"], d["ticket_count"], d["drum_count"], d["stu_disposal_count"], d["schedule_loads"],
            d["u35_direct_tons"], d["stu_to_35_tons"], d["permit_u35_tons"], d["stu_inbound_tons"],
            d["u31_tons"], d["drum_tons"], d["total_inbound_tons"], d["weighted_avg_voc_ppm"], d["sample_profiles"],
        ]
        for d in data["daily_rollup"]
    ]
    _style_table_sheet(
        ws3,
        f"Daily Rollup ({date_label})",
        d_headers,
        d_rows,
        {2: "#,##0", 3: "#,##0", 4: "#,##0", 5: "#,##0", 6: "#,##0.00", 7: "#,##0.00", 8: "#,##0.00", 9: "#,##0.00", 10: "#,##0.00", 11: "#,##0.00", 12: "#,##0.00", 13: "#,##0.00"},
    )

    # Sheet 4: Detailed Records
    ws4 = wb.create_sheet(title=sanitize_excel_sheet_title("Detailed Records"))
    r_headers = [
        "Source", "Date", "Ticket / Track #", "Manifest #", "Profile #", "WIN Code",
        "Generator", "Unit / Cell", "Grid / Location", "Net Lbs", "Net Tons", "Est. Tons",
        "VOC (ppm)", "pH", "Flashpoint", "Sales Order", "Waste Codes", "Status", "Notes",
    ]
    r_rows = [
        [
            r["source_label"], r["date"], r["ticket_or_track"], r["manifest_number"],
            r["profile_number"], r["win_code"], r["generator"], r["cell_location"],
            r["grid_location"], r["net_lbs"], r["net_tons"], r["est_tons"],
            r["voc_ppm"], r["ph"], r["flashpoint"], r["sales_order"],
            r["waste_codes"], r["status"], r["notes"],
        ]
        for r in data["records"]
    ]
    _style_table_sheet(
        ws4,
        f"Detailed Compliance Search Records ({len(r_rows)} rows — {date_label})",
        r_headers,
        r_rows,
        {10: "#,##0.0", 11: "#,##0.00", 12: "#,##0.00", 13: "#,##0.00"},
    )

    out = io.BytesIO()
    wb.save(out)
    out.seek(0)
    stamp = datetime.now().strftime("%Y%m%d_%H%M")
    filename = f"68BL_Compliance_Search_{stamp}.xlsx"
    return out, filename


def export_compliance_search_csv(conn, params: dict[str, Any], view_mode: str = "records") -> tuple[bytes, str]:
    """Generate a UTF-8-SIG CSV export for 'records', 'profiles', or 'daily' view."""
    data = run_compliance_range_search(conn, params, max_records=EXPORT_RECORD_LIMIT)
    vm = str(view_mode or "records").strip().lower()
    buf = io.StringIO()
    writer = csv.writer(buf)

    if vm == "profiles":
        writer.writerow([
            "Profile #", "WIN Code", "Generator", "Waste Description",
            "Tickets", "Drums", "STU Disposals", "Sched Loads", "W.A. Reviews",
            "Total Recv Tons", "U35 Tons", "STU Inbound Tons", "STU->35 Tons",
            "U31 Tons", "Drum Tons", "Weighted VOC (ppm)", "Max VOC (ppm)", "First Date", "Last Date",
        ])
        for p in data["profile_rollup"]:
            writer.writerow([
                neutralize_excel_formula(p["profile_number"]),
                neutralize_excel_formula(p["win_code"]),
                neutralize_excel_formula(p["generator"]),
                neutralize_excel_formula(p["waste_description"]),
                p["ticket_count"], p["drum_count"], p["stu_disposal_count"], p["schedule_loads"], p["wa_count"],
                p["total_received_tons"], p["u35_tons"], p["stu_tons"], p["stu_to_35_tons"],
                p["u31_tons"], p["drum_tons"], p["weighted_avg_voc_ppm"], p["max_voc_ppm"],
                p["first_date"], p["last_date"],
            ])
        tag = "ByProfile"
    elif vm == "daily":
        writer.writerow([
            "Date", "Tickets", "Drums", "STU Disposals", "Sched Loads",
            "U35 Direct Tons", "STU->35 Tons", "Permit U35 Total", "STU Inbound Tons",
            "U31 Tons", "Drum Tons", "Total Inbound Tons", "Weighted VOC (ppm)", "Profiles",
        ])
        for d in data["daily_rollup"]:
            writer.writerow([
                d["date"], d["ticket_count"], d["drum_count"], d["stu_disposal_count"], d["schedule_loads"],
                d["u35_direct_tons"], d["stu_to_35_tons"], d["permit_u35_tons"], d["stu_inbound_tons"],
                d["u31_tons"], d["drum_tons"], d["total_inbound_tons"], d["weighted_avg_voc_ppm"],
                neutralize_excel_formula(d["sample_profiles"]),
            ])
        tag = "DailyRollup"
    else:
        writer.writerow([
            "Source", "Date", "Ticket / Track #", "Manifest #", "Profile #", "WIN Code",
            "Generator", "Unit / Cell", "Grid / Location", "Net Lbs", "Net Tons", "Est. Tons",
            "VOC (ppm)", "pH", "Flashpoint", "Sales Order", "Waste Codes", "Status", "Notes",
        ])
        for r in data["records"]:
            writer.writerow([
                r["source_label"], r["date"],
                neutralize_excel_formula(r["ticket_or_track"]),
                neutralize_excel_formula(r["manifest_number"]),
                neutralize_excel_formula(r["profile_number"]),
                neutralize_excel_formula(r["win_code"]),
                neutralize_excel_formula(r["generator"]),
                neutralize_excel_formula(r["cell_location"]),
                neutralize_excel_formula(r["grid_location"]),
                r["net_lbs"], r["net_tons"], r["est_tons"],
                r["voc_ppm"],
                neutralize_excel_formula(r["ph"]),
                neutralize_excel_formula(r["flashpoint"]),
                neutralize_excel_formula(r["sales_order"]),
                neutralize_excel_formula(r["waste_codes"]),
                neutralize_excel_formula(r["status"]),
                neutralize_excel_formula(r["notes"]),
            ])
        tag = "Records"

    stamp = datetime.now().strftime("%Y%m%d_%H%M")
    return buf.getvalue().encode("utf-8-sig"), f"68BL_Compliance_Search_{tag}_{stamp}.csv"
