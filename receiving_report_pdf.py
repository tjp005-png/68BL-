"""
Automated Multi-Manifest Landscape Drum Waste Receiving Report PDF Engine (68BL).

Generates a Clean Harbors Buttonwillow Landscape Letter packet (`ReceivingReports_<Load>.pdf`):
  - Page 1: Load Cover Sheet & Action Checklists
      * Section A: Print Manually from WINWeb (all *-INTER / SBND and NOT FOUND manifests)
      * Section B: WVI Needs Update in WINWeb (Waste Acceptance action list)
  - Pages 2..N: One Landscape Waste Receiving Report per known BL manifest line
      * Ordered strictly by Sample # (#1, #2, #3...) first, then Asbestos (CNIA) & D80L Visual-Only
      * Smart Stamps:
          - CP-1 / New Profile / Recert -> BOTH Sample Chain of Custody Stamp + CP-1 Analytical Lab Stamp
          - Regular Fingerprint / VOC   -> Sample Chain of Custody Stamp ONLY
          - Asbestos (CNIA) / D80L      -> NO Lab Stamp (Visual Inspection Sign-Off Bar)
      * Always auto-fills Lab screening results, CP-1 stamp data, and VPI weights whenever present in SQLite.
"""
import json
import os
import re
from collections import defaultdict
from datetime import datetime

from reportlab.pdfgen import canvas
from reportlab.lib.pagesizes import letter, landscape
from reportlab.lib import colors
from reportlab.lib.units import inch
from reportlab.platypus import Table, TableStyle, Paragraph
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle

from drum_wvi_templates import (
    DRUM_WVI_TEMPLATE_MAP,
    format_exp_date_for_wvi,
    recommend_drum_wvi_template,
    render_drum_wvi_text,
    resolve_profile_drum_wvi,
)
from profile_services import get_merged_profile_data

PAGE_W, PAGE_H = landscape(letter)  # 792 x 612 pt (11" x 8.5")
MARGIN_X = 0.40 * inch
MARGIN_TOP = 0.35 * inch
MARGIN_BOT = 0.35 * inch
CONTENT_W = PAGE_W - 2 * MARGIN_X

# Print-friendly Clean Harbors engineering palette
CH_CRIMSON = colors.HexColor("#970000")
INK_DARK = colors.HexColor("#0F172A")
INK_MID = colors.HexColor("#334155")
INK_MUTED = colors.HexColor("#64748B")
BORDER_DARK = colors.HexColor("#1E293B")
BORDER_LIGHT = colors.HexColor("#CBD5E1")
BG_SLATE = colors.HexColor("#F1F5F9")
BG_TINT = colors.HexColor("#F8FAFC")
NAVY = colors.HexColor("#1E3A8A")
AMBER_BG = colors.HexColor("#FEF3C7")
AMBER_BORDER = colors.HexColor("#D97706")
AMBER_TEXT = colors.HexColor("#92400E")
ORANGE_BG = colors.HexColor("#FFEDD5")
ORANGE_BORDER = colors.HexColor("#C2410C")
ORANGE_TEXT = colors.HexColor("#9A3412")
GREEN_BG = colors.HexColor("#DCFCE7")
GREEN_BORDER = colors.HexColor("#15803D")
GREEN_TEXT = colors.HexColor("#166534")
RED_BG = colors.HexColor("#FEE2E2")
SAMPLED_ROW_BG = colors.HexColor("#EFF6FF")
STAMP_BG = colors.HexColor("#FFFDF9")
INK_BLUE = colors.HexColor("#1D4ED8")
SLATE_DARK = colors.HexColor("#334155")

_STYLES = getSampleStyleSheet()


def _safe_xml(text):
    return (
        str(text or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def _p_style(name, size=7.4, bold=False, color=INK_DARK, leading=None, align=0):
    return ParagraphStyle(
        name,
        parent=_STYLES["Normal"],
        fontName="Helvetica-Bold" if bold else "Helvetica",
        fontSize=size,
        leading=leading if leading is not None else size + 2.0,
        textColor=color,
        alignment=align,
    )


def _resolve_logo_path():
    try:
        import shared_state
        p = os.path.join(shared_state.APP_DIR, "static", "CLH_BIG.png")
        if os.path.exists(p):
            return p
    except Exception:
        pass
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "CLH_BIG.png")
    return p if os.path.exists(p) else None


def _parse_container_size_type(raw_size):
    """Parse container size strings like '55 DM', '5DF', 'CY', '85 GAL' into (size, type)."""
    s = str(raw_size or "").strip().upper()
    if not s or s in ("N/A", "NONE", "NULL", "-"):
        return "", ""
    m = re.match(r"^(\d+(?:\.\d+)?)\s*([A-Z]+)$", s)
    if m:
        return m.group(1), m.group(2)
    m2 = re.match(r"^(\d+(?:\.\d+)?)\s+([A-Z0-9]+)$", s)
    if m2:
        return m2.group(1), m2.group(2)
    if s.isdigit():
        return s, ""
    return "", s


def _parse_sample_sort_key(sample_num):
    s = str(sample_num or "").strip().upper()
    m = re.search(r"#\s*(\d+)", s)
    if m:
        return int(m.group(1))
    if s.isdigit():
        return int(s)
    return 999999


def _format_sample_num_summary(sample_nums, compact_header=False):
    """Format sample labels compactly, collapsing contiguous runs into ranges like '#1-#6'."""
    nums_set = set()
    extras = []
    seen_extras = set()

    for raw in sample_nums or []:
        s = str(raw or "").strip()
        if not s:
            continue
        k = _parse_sample_sort_key(s)
        if k < 999999:
            nums_set.add(k)
        else:
            up = s.upper()
            if up not in seen_extras:
                seen_extras.add(up)
                extras.append(s)

    nums = sorted(nums_set)
    parts = []
    if nums:
        start = prev = nums[0]
        runs = []
        for n in nums[1:]:
            if n == prev + 1:
                prev = n
            else:
                runs.append((start, prev))
                start = prev = n
        runs.append((start, prev))

        for r_start, r_end in runs:
            if r_start == r_end:
                parts.append(f"#{r_start}")
            elif r_end == r_start + 1:
                if compact_header:
                    parts.append(f"#{r_start}-#{r_end}")
                else:
                    parts.append(f"#{r_start}, #{r_end}")
            else:
                parts.append(f"#{r_start}-#{r_end}")

    parts.extend(extras)
    result = ", ".join(parts)

    if compact_header and nums and len(result) > 14:
        return f"#{nums[0]}-#{nums[-1]} ({len(nums)})"
    return result


def _is_inter_record(row_dict):
    if row_dict.get("is_inter"):
        return True
    for k in ("raw_profile", "display_profile", "profile", "inb_prof"):
        v = str(row_dict.get(k) or "").strip().upper()
        if not v:
            continue
        if "INTER" in v or v == "SBND" or v.startswith("SBND "):
            return True
    return False


def _fmt_num(val, decimals=None):
    if val is None or str(val).strip() in ("", "None", "null", "nan"):
        return ""
    try:
        f = float(val)
        if decimals is None:
            return str(int(round(f))) if abs(f - round(f)) < 1e-6 else f"{f:.1f}"
        return f"{f:.{decimals}f}"
    except (ValueError, TypeError):
        return str(val).strip()


def _parse_weight_float(val):
    if val is None:
        return 0.0
    try:
        s = str(val).replace(",", "").strip()
        if not s or s.lower() in ("none", "null", "nan", "-"):
            return 0.0
        f = float(s)
        return f if f > 0 else 0.0
    except (ValueError, TypeError):
        return 0.0


def _fmt_weight(val):
    f = _parse_weight_float(val)
    if f <= 0:
        return ""
    return str(int(round(f))) if abs(f - round(f)) < 1e-6 else f"{f:.1f}"


def _fmt_num_comma(val):
    f = _parse_weight_float(val)
    if f <= 0:
        return ""
    return f"{int(round(f)):,}" if abs(f - round(f)) < 1e-6 else f"{f:,.1f}"


def _summarize_containers(drums):
    """Summarize container count and type breakdown e.g. '3 DM' or '2 DM, 1 DF'."""
    cnt = len(drums)
    if cnt == 0:
        return "0"
    type_counts = {}
    type_order = []
    for d in drums:
        ct = str(d.get("cont_type") or "").strip().upper() or "CONT"
        if ct not in type_counts:
            type_counts[ct] = 0
            type_order.append(ct)
        type_counts[ct] += 1
    if len(type_order) == 1:
        return f"{cnt} {type_order[0]}"
    return ", ".join(f"{type_counts[t]} {t}" for t in type_order)


def _summarize_line_containers_weight_volume(drums):
    """Return (cont_summary, weight_summary, volume_summary) for a manifest line."""
    cont_summary = _summarize_containers(drums)
    cnt = len(drums)
    if cnt == 0:
        return "0", "WT REQD", "-"

    total_wt = 0.0
    weighed_cnt = 0
    total_gal = 0.0
    total_cy = 0.0

    for d in drums:
        wt_f = _parse_weight_float(d.get("weight"))
        if wt_f > 0:
            total_wt += wt_f
            weighed_cnt += 1

        c_size_raw = str(d.get("cont_size") or "").strip().upper()
        c_type = str(d.get("cont_type") or "").strip().upper()
        size_f = _parse_weight_float(c_size_raw)
        if size_f > 0:
            if c_type in ("CY", "YARD", "YD"):
                total_cy += size_f
            else:
                total_gal += size_f
        elif c_type in ("FBIN", "BIN", "CY", "YARD", "YD"):
            total_cy += 1.0

    if weighed_cnt == 0:
        weight_summary = "WT REQD"
    elif weighed_cnt == cnt:
        weight_summary = f"{_fmt_num_comma(total_wt)} LBS"
    else:
        weight_summary = f"{_fmt_num_comma(total_wt)}+ LBS ({weighed_cnt}/{cnt})"

    vol_parts = []
    if total_gal > 0:
        vol_parts.append(f"{_fmt_num_comma(total_gal)} GAL")
    if total_cy > 0:
        vol_parts.append(f"{_fmt_num_comma(total_cy)} CY")
    volume_summary = " + ".join(vol_parts) if vol_parts else "-"

    return cont_summary, weight_summary, volume_summary


def _clean_text(val, default=""):
    s = str(val or "").strip()
    if not s or s.lower() in ("none", "null", "nan", "n/a"):
        return default
    return s


def _parse_label_meta(val):
    """Parse label metadata dict or JSON string safely."""
    if isinstance(val, dict):
        return {k: str(v or "").strip() for k, v in val.items()}
    s = str(val or "").strip()
    if not s:
        return {}
    try:
        parsed = json.loads(s)
        if isinstance(parsed, dict):
            return {k: str(v or "").strip() for k, v in parsed.items()}
    except Exception:
        pass
    return {}


def _merge_items_label_meta(items):
    """Merge non-empty label metadata fields across all containers on a manifest line."""
    merged = {}
    keys = (
        "generator", "epa_id", "dot_description", "waste_description",
        "physical_state", "state_waste_code", "federal_waste_code", "ppe_level", "waste_code",
    )
    for it in items or []:
        lm = _parse_label_meta(it.get("label_meta"))
        if not lm:
            lm = _parse_label_meta((it.get("inv") or {}).get("label_meta_json"))
        if not lm:
            lm = _parse_label_meta((it.get("hist") or {}).get("label_meta_json"))
        for k in keys:
            if not merged.get(k) and lm.get(k):
                merged[k] = lm[k]
    return merged


def _build_new_profile_from_label(profile_num, items):
    """Synthesize a provisional profile + BLWVI dict for a New (NOT FOUND) profile from inbound label metadata."""
    lm = _merge_items_label_meta(items)
    first_wc = _clean_text(items[0].get("waste_code") if items else "", "")
    win_code = (_clean_text(lm.get("waste_code"), first_wc) or "CBP").upper()
    phys = _clean_text(lm.get("physical_state")).upper()
    is_liq = (
        "LIQUID" in phys
        or "SLUDGE" in phys
        or win_code in ("CBPS", "CNOS", "CCSS", "CBPRS", "CCSF", "CNOSV")
    )
    ppe = _clean_text(lm.get("ppe_level")).upper()

    synth_prof = {
        "profile_number": profile_num,
        "generator": _clean_text(lm.get("generator"), "NEW PROFILE — VERIFY GENERATOR"),
        "epa_id": _clean_text(lm.get("epa_id"), "-"),
        "status": "NEW PROFILE",
        "expiration_date": "",
        "win_code": win_code,
        "dot_description": _clean_text(lm.get("dot_description")),
        "waste_description": _clean_text(lm.get("waste_description")),
        "physical_appearance": phys or ("LIQUID" if is_liq else "SOLID"),
        "free_liquids": "Yes" if is_liq else "No",
        "state_waste_code": _clean_text(lm.get("state_waste_code")),
        "federal_waste_code": _clean_text(lm.get("federal_waste_code")),
        "ldr_required": "Verify w/ Profile",
        "ppe_level": ppe,
        "is_new_from_label": True,
    }

    rec_key = recommend_drum_wvi_template(synth_prof)
    tpl_obj = DRUM_WVI_TEMPLATE_MAP.get(rec_key, DRUM_WVI_TEMPLATE_MAP["nrs_cbp_ph7_neutral"])
    wvi_text = render_drum_wvi_text(
        rec_key,
        exp_date="",
        voc="",
        cp1_lab="",
        special_flags=["wa_hold"],
    )
    if ppe in ("LEVEL A", "LEVEL B"):
        wvi_text = f"PPE: {ppe}. {wvi_text}"

    wvi_info = {
        "text": wvi_text,
        "template_key": rec_key,
        "template_label": f"[NEW] {tpl_obj['label']}",
        "source": "NEW_FROM_LABEL",
        "is_synced": False,
        "assumed_current": False,
        "needs_winweb_update": True,
        "synced_at": "",
        "special_flags": ["wa_hold"],
    }
    return synth_prof, wvi_info


def build_load_receiving_reports_data(conn, job_id, picklist_data=None):
    """
    Assemble complete structured Receiving Report data for a drum load (`job_id`).

    Works both:
      1) At sampling packet generation (`picklist_data` provided), AND
      2) Live / Reprint from SQLite (`picklist_data=None`), automatically pulling the latest
         Lab results (`drum_lab_queue`), CP-1 analytical stamp records (`cp1_lab_stamps`),
         and VPI weights (`drum_inventory.weight`).
    """
    job_id = str(job_id or "").strip()

    # 1. Load live DB records for this job_id (+ drum_receipt_history fallback for disposed reprints)
    inv_rows = conn.execute(
        "SELECT * FROM drum_inventory WHERE job_id = ? ORDER BY manifest, manifest_line, track_no",
        (job_id,),
    ).fetchall()
    inv_by_drum = {str(r["track_no"] or "").strip().upper(): dict(r) for r in inv_rows}

    lab_rows = conn.execute(
        "SELECT * FROM drum_lab_queue WHERE job_id = ? ORDER BY id ASC",
        (job_id,),
    ).fetchall()
    lab_by_drum = {}
    lab_by_mp = defaultdict(list)
    for r in lab_rows:
        rd = dict(r)
        dk = str(rd.get("drum_id") or "").strip().upper()
        if dk:
            lab_by_drum[dk] = rd
        mk = str(rd.get("manifest") or "").strip().upper()
        pk = str(rd.get("profile") or rd.get("profile_number") or "").strip().upper()
        if mk or pk:
            lab_by_mp[(mk, pk)].append(rd)

    hist_rows = []
    hist_by_drum = {}
    try:
        hist_rows = conn.execute(
            "SELECT * FROM drum_receipt_history WHERE job_id = ? ORDER BY manifest, manifest_line, track_no",
            (job_id,),
        ).fetchall()
        for hr in hist_rows:
            hd = dict(hr)
            dk = str(hd.get("track_no") or "").strip().upper()
            if dk:
                hist_by_drum[dk] = hd
        lookup_ids = set(inv_by_drum.keys()) | set(lab_by_drum.keys())
        if picklist_data:
            for p in picklist_data:
                did = str(p.get("drum_id") or "").strip().upper()
                if did:
                    lookup_ids.add(did)
        missing_hist_ids = lookup_ids - set(hist_by_drum.keys())
        if missing_hist_ids:
            ph_h = ",".join("?" for _ in missing_hist_ids)
            for hr in conn.execute(
                f"SELECT * FROM drum_receipt_history WHERE TRIM(UPPER(track_no)) IN ({ph_h})",
                tuple(missing_hist_ids),
            ).fetchall():
                hd = dict(hr)
                dk = str(hd.get("track_no") or "").strip().upper()
                if dk and dk not in hist_by_drum:
                    hist_by_drum[dk] = hd
    except Exception:
        hist_rows = []
        hist_by_drum = {}

    # Pull CP-1 lab stamps linked to this job_id or matching any drum/manifest in the load
    cp1_by_drum = {}
    cp1_by_mp = {}
    try:
        drum_ids_in_load = set(inv_by_drum.keys()) | set(lab_by_drum.keys()) | set(hist_by_drum.keys())
        if picklist_data:
            for p in picklist_data:
                did = str(p.get("drum_id") or "").strip().upper()
                if did:
                    drum_ids_in_load.add(did)
        stamps = conn.execute(
            "SELECT * FROM cp1_lab_stamps WHERE job_id = ? ORDER BY id DESC",
            (job_id,),
        ).fetchall()
        for sr in stamps:
            sd = dict(sr)
            dk = str(sd.get("drum_id") or "").strip().upper()
            mk = str(sd.get("manifest_number") or "").strip().upper()
            pk = str(sd.get("profile_number") or "").strip().upper()
            if dk and dk not in cp1_by_drum:
                cp1_by_drum[dk] = sd
            if (mk, pk) and (mk, pk) not in cp1_by_mp:
                cp1_by_mp[(mk, pk)] = sd
        # Also catch any CP-1 stamps saved by drum_id where job_id was blank
        if drum_ids_in_load:
            placeholders = ",".join("?" for _ in drum_ids_in_load)
            extra_stamps = conn.execute(
                f"SELECT * FROM cp1_lab_stamps WHERE TRIM(UPPER(drum_id)) IN ({placeholders}) ORDER BY id DESC",
                tuple(drum_ids_in_load),
            ).fetchall()
            for sr in extra_stamps:
                sd = dict(sr)
                dk = str(sd.get("drum_id") or "").strip().upper()
                mk = str(sd.get("manifest_number") or "").strip().upper()
                pk = str(sd.get("profile_number") or "").strip().upper()
                if dk and dk not in cp1_by_drum:
                    cp1_by_drum[dk] = sd
                if (mk, pk) and (mk, pk) not in cp1_by_mp:
                    cp1_by_mp[(mk, pk)] = sd
    except Exception:
        pass

    # 2. Build unified container list (either from picklist_data or reconstructed from DB)
    raw_items = []
    if picklist_data:
        for p in picklist_data:
            did = str(p.get("drum_id") or "").strip().upper()
            inv = inv_by_drum.get(did, {})
            hist = hist_by_drum.get(did, {})
            lab = lab_by_drum.get(did, {})
            lbl_wt = _parse_weight_float(p.get("label_weight")) or _parse_weight_float(inv.get("label_weight")) or _parse_weight_float(hist.get("label_weight"))
            lbl_meta = _parse_label_meta(p.get("label_meta")) or _parse_label_meta(p.get("label_meta_json")) or _parse_label_meta(inv.get("label_meta_json")) or _parse_label_meta(hist.get("label_meta_json"))
            raw_items.append({
                "drum_id": did,
                "manifest": str(p.get("manifest") or inv.get("manifest") or hist.get("manifest") or lab.get("manifest") or "N/A").strip().upper(),
                "manifest_line": str(p.get("manifest_line") or inv.get("manifest_line") or hist.get("manifest_line") or "1").strip(),
                "profile": str(p.get("profile") or inv.get("inb_prof") or hist.get("inb_prof") or lab.get("profile") or "N/A").strip().upper(),
                "raw_profile": str(p.get("raw_profile") or inv.get("raw_profile") or hist.get("raw_profile") or p.get("profile") or "N/A").strip().upper(),
                "display_profile": str(p.get("display_profile") or inv.get("display_profile") or hist.get("display_profile") or p.get("profile") or "N/A").strip(),
                "is_inter": bool(_is_inter_record(p) or _is_inter_record(inv) or _is_inter_record(hist)),
                "is_asbestos": bool(p.get("is_asbestos")),
                "is_d80l": bool(p.get("is_d80l")),
                "waste_code": str(p.get("waste_code") or lbl_meta.get("waste_code") or lab.get("waste_code") or "").strip().upper(),
                "container_size": str(p.get("container_size") or inv.get("container_size") or hist.get("container_size") or "").strip(),
                "label_weight": lbl_wt,
                "label_meta": lbl_meta,
                "is_sampled": str(p.get("is_sampled") or "").strip().upper() == "YES",
                "sample_num": str(p.get("sample_num") or lab.get("sample_num") or "").strip(),
                "tests_required": str(p.get("voc_testing_trigger") or lab.get("tests_required") or "").strip(),
                "import_date": str(inv.get("import_date") or hist.get("received_date") or "").strip(),
                "inv": inv,
                "hist": hist,
                "lab": lab,
            })
    else:
        seen_drums = set()
        # Synthetic sequential sample counter fallback when legacy drum_lab_queue rows have blank sample_num
        auto_sample_idx = 1
        assigned_sample_nums = {}
        for lr in lab_rows:
            dk = str(lr["drum_id"] or "").strip().upper()
            s_val = str(lr["sample_num"] or "").strip()
            if s_val:
                assigned_sample_nums[dk] = s_val
            else:
                assigned_sample_nums[dk] = f"#{auto_sample_idx}"
                auto_sample_idx += 1

        for inv in [dict(r) for r in inv_rows]:
            did = str(inv.get("track_no") or "").strip().upper()
            if not did or did in seen_drums:
                continue
            seen_drums.add(did)
            hist = hist_by_drum.get(did, {})
            lab = lab_by_drum.get(did, {})
            lbl_meta = _parse_label_meta(inv.get("label_meta_json")) or _parse_label_meta(hist.get("label_meta_json"))
            prof = str(inv.get("inb_prof") or hist.get("inb_prof") or lab.get("profile") or "N/A").strip().upper()
            raw_p = str(inv.get("raw_profile") or hist.get("raw_profile") or prof).strip().upper()
            disp_p = str(inv.get("display_profile") or hist.get("display_profile") or prof).strip()
            wc = str(lab.get("waste_code") or lbl_meta.get("waste_code") or "").strip().upper()
            is_asb = ("CNIA" in prof) or (wc == "CNIA")
            is_d80 = (not is_asb) and (("D80L" in prof) or (wc == "D80L"))
            is_samp = bool(lab) and not is_asb and not is_d80
            raw_items.append({
                "drum_id": did,
                "manifest": str(inv.get("manifest") or hist.get("manifest") or lab.get("manifest") or "N/A").strip().upper(),
                "manifest_line": str(inv.get("manifest_line") or hist.get("manifest_line") or "1").strip() or "1",
                "profile": prof,
                "raw_profile": raw_p,
                "display_profile": disp_p,
                "is_inter": bool(_is_inter_record(inv) or _is_inter_record(hist)),
                "is_asbestos": is_asb,
                "is_d80l": is_d80,
                "waste_code": wc,
                "container_size": str(inv.get("container_size") or hist.get("container_size") or "").strip(),
                "label_weight": _parse_weight_float(inv.get("label_weight")) or _parse_weight_float(hist.get("label_weight")),
                "label_meta": lbl_meta,
                "is_sampled": is_samp,
                "sample_num": assigned_sample_nums.get(did, "") if is_samp else ("ASBESTOS" if is_asb else ("VISUAL ONLY" if is_d80 else "")),
                "tests_required": str(lab.get("tests_required") or ("ASBESTOS - DO NOT SAMPLE" if is_asb else ("D80L - VISUAL ONLY (NO SAMPLE)" if is_d80 else ""))).strip(),
                "import_date": str(inv.get("import_date") or hist.get("received_date") or "").strip(),
                "inv": inv,
                "hist": hist,
                "lab": lab,
            })

        # Include disposed containers from drum_receipt_history for this job_id so reprints stay complete
        for hr in [dict(r) for r in hist_rows]:
            did = str(hr.get("track_no") or "").strip().upper()
            if not did or did in seen_drums:
                continue
            seen_drums.add(did)
            lab = lab_by_drum.get(did, {})
            lbl_meta = _parse_label_meta(hr.get("label_meta_json"))
            prof = str(hr.get("inb_prof") or lab.get("profile") or "N/A").strip().upper()
            raw_p = str(hr.get("raw_profile") or prof).strip().upper()
            disp_p = str(hr.get("display_profile") or prof).strip()
            wc = str(lab.get("waste_code") or lbl_meta.get("waste_code") or "").strip().upper()
            is_asb = ("CNIA" in prof) or (wc == "CNIA")
            is_d80 = (not is_asb) and (("D80L" in prof) or (wc == "D80L"))
            is_samp = bool(lab) and not is_asb and not is_d80
            raw_items.append({
                "drum_id": did,
                "manifest": str(hr.get("manifest") or lab.get("manifest") or "N/A").strip().upper(),
                "manifest_line": str(hr.get("manifest_line") or "1").strip() or "1",
                "profile": prof,
                "raw_profile": raw_p,
                "display_profile": disp_p,
                "is_inter": bool(_is_inter_record(hr)),
                "is_asbestos": is_asb,
                "is_d80l": is_d80,
                "waste_code": wc,
                "container_size": str(hr.get("container_size") or "").strip(),
                "label_weight": _parse_weight_float(hr.get("label_weight")),
                "label_meta": lbl_meta,
                "is_sampled": is_samp,
                "sample_num": assigned_sample_nums.get(did, "") if is_samp else ("ASBESTOS" if is_asb else ("VISUAL ONLY" if is_d80 else "")),
                "tests_required": str(lab.get("tests_required") or ("ASBESTOS - DO NOT SAMPLE" if is_asb else ("D80L - VISUAL ONLY (NO SAMPLE)" if is_d80 else ""))).strip(),
                "import_date": str(hr.get("received_date") or "").strip(),
                "inv": {},
                "hist": hr,
                "lab": lab,
            })

        # Include any lab queue rows whose drums were archived/removed from drum_inventory and history
        for lr in [dict(r) for r in lab_rows]:
            did = str(lr.get("drum_id") or "").strip().upper()
            if not did or did in seen_drums:
                continue
            seen_drums.add(did)
            hist = hist_by_drum.get(did, {})
            lbl_meta = _parse_label_meta(hist.get("label_meta_json"))
            prof = str(lr.get("profile") or lr.get("profile_number") or hist.get("inb_prof") or "N/A").strip().upper()
            wc = str(lr.get("waste_code") or lbl_meta.get("waste_code") or "").strip().upper()
            is_asb = ("CNIA" in prof) or (wc == "CNIA")
            is_d80 = (not is_asb) and (("D80L" in prof) or (wc == "D80L"))
            raw_items.append({
                "drum_id": did,
                "manifest": str(lr.get("manifest") or hist.get("manifest") or "N/A").strip().upper(),
                "manifest_line": str(hist.get("manifest_line") or "1").strip() or "1",
                "profile": prof,
                "raw_profile": str(hist.get("raw_profile") or prof).strip().upper(),
                "display_profile": str(hist.get("display_profile") or prof).strip(),
                "is_inter": bool(_is_inter_record({"profile": prof}) or _is_inter_record(hist)),
                "is_asbestos": is_asb,
                "is_d80l": is_d80,
                "waste_code": wc,
                "container_size": str(hist.get("container_size") or "").strip(),
                "label_weight": _parse_weight_float(hist.get("label_weight")),
                "label_meta": lbl_meta,
                "is_sampled": not is_asb and not is_d80,
                "sample_num": assigned_sample_nums.get(did, ""),
                "tests_required": str(lr.get("tests_required") or "").strip(),
                "import_date": str(hist.get("received_date") or lr.get("date_tested") or "").strip(),
                "inv": {},
                "hist": hist,
                "lab": lr,
            })

    # 3. Cache merged profile data for every distinct profile on this load
    profile_cache = {}
    for item in raw_items:
        pnum = item["profile"]
        if pnum and pnum != "N/A" and pnum not in profile_cache:
            merged = get_merged_profile_data(conn, pnum)
            if merged and str(merged.get("status") or "").strip().upper() != "NOT FOUND":
                profile_cache[pnum] = merged
            else:
                profile_cache[pnum] = None

    # 4. Group containers by (manifest, manifest_line, profile, raw_profile)
    # Using (manifest, line, profile) guarantees distinct profiles on the same manifest get their own sheet
    groups = defaultdict(list)
    for item in raw_items:
        mline = item["manifest_line"] if item["manifest_line"] not in ("", "N/A", "None") else "1"
        gkey = (item["manifest"], mline, item["profile"], item["raw_profile"])
        groups[gkey].append(item)

    manual_winweb_list = []
    report_pages = []
    wvi_needs_update_map = {}

    received_dates = [it["import_date"] for it in raw_items if it.get("import_date")]
    load_received_date = format_exp_date_for_wvi(received_dates[0]) if received_dates else datetime.now().strftime("%m/%d/%Y")

    # Option A (Whole-Manifest Routing): Because WINWeb prints Receiving Reports per manifest,
    # if any line on a real manifest is INTER / SBND (or has an unidentifiable N/A profile),
    # route the entire manifest to Section A (1 clean row per manifest) and skip duplicate partial sheets.
    # Non-INTER New (NOT FOUND) profiles with a valid profile number are auto-built from label metadata!
    def _is_unidentifiable_profile(pnum):
        p_up = str(pnum or "").strip().upper()
        return (not p_up) or p_up in ("N/A", "UNKNOWN", "NONE")

    flagged_manifests = set()
    for (manifest, mline, profile_num, raw_profile), items in groups.items():
        if manifest in ("", "N/A", "NONE"):
            continue
        if any(it["is_inter"] for it in items) or _is_unidentifiable_profile(profile_num):
            flagged_manifests.add(manifest)

    manual_buckets = defaultdict(list)

    for (manifest, mline, profile_num, raw_profile), items in groups.items():
        merged_prof = profile_cache.get(profile_num)
        any_inter = any(it["is_inter"] for it in items)
        is_unidentifiable = _is_unidentifiable_profile(profile_num)
        is_new_profile = (merged_prof is None) and (not any_inter) and (not is_unidentifiable)
        manifest_flagged = manifest in flagged_manifests

        # Always evaluate known non-INTER BL profiles (and New label-built profiles) for Section B
        # even when their manifest is routed to Section A as a mixed INTER manifest.
        new_synth_prof, new_wvi_info = (None, None)
        if is_new_profile:
            new_synth_prof, new_wvi_info = _build_new_profile_from_label(profile_num, items)
            if profile_num not in wvi_needs_update_map:
                wvi_needs_update_map[profile_num] = {
                    "profile_number": profile_num,
                    "win_code": new_synth_prof["win_code"],
                    "generator": _clean_text(new_synth_prof.get("generator"), "NEW PROFILE"),
                    "template_label": new_wvi_info["template_label"],
                    "blwvi_text": new_wvi_info["text"],
                    "source": new_wvi_info["source"],
                }
        elif (not any_inter) and (merged_prof is not None):
            win_code_chk = _clean_text(merged_prof.get("win_code"), items[0].get("waste_code") or "CBP").upper()
            wvi_info_chk = resolve_profile_drum_wvi(merged_prof)
            if wvi_info_chk["needs_winweb_update"] and profile_num not in wvi_needs_update_map:
                wvi_needs_update_map[profile_num] = {
                    "profile_number": profile_num,
                    "win_code": win_code_chk,
                    "generator": _clean_text(merged_prof.get("generator"), "UNKNOWN"),
                    "template_label": wvi_info_chk["template_label"],
                    "blwvi_text": wvi_info_chk["text"],
                    "source": wvi_info_chk["source"],
                }

        # Strict Permit Safety & Whole-Manifest Rule: route INTER / SBND (or unidentifiable N/A) manifests to Section A
        if manifest_flagged or any_inter or is_unidentifiable:
            bucket_key = manifest if manifest not in ("", "N/A", "NONE") else f"__NA__{manifest}__{mline}__{profile_num}"
            manual_buckets[bucket_key].append({
                "manifest": manifest,
                "manifest_line": mline,
                "profile_num": profile_num,
                "raw_profile": raw_profile,
                "any_inter": any_inter,
                "is_not_found": is_unidentifiable or is_new_profile,
                "items": items,
            })
            continue

        # Collect sample numbers for this manifest line
        sampled_items = [it for it in items if it["is_sampled"]]
        sample_nums_sorted = sorted(
            [it["sample_num"] for it in sampled_items if it.get("sample_num")],
            key=_parse_sample_sort_key,
        )
        primary_sample_num = sample_nums_sorted[0] if sample_nums_sorted else ""
        min_sample_int = _parse_sample_sort_key(primary_sample_num) if primary_sample_num else 999999
        sample_summary_header = _format_sample_num_summary(sample_nums_sorted, compact_header=True)

        # Known BL Profile OR Label-Built New Profile -> Build Receiving Report page record
        if is_new_profile:
            merged_prof = new_synth_prof
            wvi_info = new_wvi_info
        else:
            wvi_info = resolve_profile_drum_wvi(merged_prof)

        win_code = _clean_text(merged_prof.get("win_code"), items[0].get("waste_code") or "CBP").upper()
        is_asbestos = any(it["is_asbestos"] for it in items) or win_code == "CNIA" or ("CNIA" in profile_num)
        is_d80l = (not is_asbestos) and (any(it["is_d80l"] for it in items) or win_code == "D80L" or ("D80L" in profile_num))

        # Determine Smart Stamp Mode
        triggers_upper = " | ".join(str(it.get("tests_required") or "").upper() for it in sampled_items)
        prof_status_raw = _clean_text(merged_prof.get("status"), "ACTIVE").upper()
        is_cp1_or_recert = bool(
            sampled_items
            and (
                is_new_profile
                or any(k in triggers_upper for k in ("CP1", "CP-1", "NEW", "RECERT", "EXPIRED"))
            )
        )
        is_voc_req = bool(
            sampled_items
            and ("VOC" in triggers_upper or is_cp1_or_recert)
        )
        if is_asbestos:
            stamp_mode = "NONE_ASBESTOS"
            right_badge = {"text": "ASBESTOS — DO NOT SAMPLE", "kind": "asbestos"}
            right_sub = None
        elif is_d80l:
            stamp_mode = "NONE_D80L"
            right_badge = {"text": "D80L — VISUAL ONLY (NO SAMPLE)", "kind": "d80l"}
            right_sub = None
        elif is_cp1_or_recert:
            stamp_mode = "CP1_BOTH"
            right_badge = {"text": sample_summary_header or "CP-1", "kind": "cp1"}
            if is_new_profile:
                right_sub = "NEW PROFILE CP-1 + VOC"
            else:
                right_sub = "RECERT / CP-1 + VOC" if "RECERT" in triggers_upper or "EXPIRED" in triggers_upper else "NEW PROFILE CP-1 + VOC"
        elif sampled_items:
            stamp_mode = "COC_ONLY"
            right_badge = {"text": sample_summary_header or "FP", "kind": "sample"}
            right_sub = "FP / VOC (1-in-10)" if is_voc_req else "FINGERPRINT ONLY"
        else:
            stamp_mode = "NONE_VISUAL"
            right_badge = {"text": "VISUAL INSPECTION ONLY", "kind": "d80l"}
            right_sub = None

        # Check for CP-1 stamp record & lab results to auto-fill screening grid + stamps on reprints
        cp1_record = None
        for it in sampled_items + items:
            if it["drum_id"] in cp1_by_drum:
                cp1_record = cp1_by_drum[it["drum_id"]]
                break
        if not cp1_record:
            cp1_record = cp1_by_mp.get((manifest, profile_num))

        any_filled_data = False
        grid_drums = []
        for it in items:
            did = it["drum_id"]
            inv = it.get("inv") or {}
            hist = it.get("hist") or {}
            lab = it.get("lab") or {}
            cp1 = cp1_by_drum.get(did) or (cp1_record if (it["is_sampled"] and len(sampled_items) == 1) else None) or {}

            c_size, c_type = _parse_container_size_type(it.get("container_size"))
            if cp1.get("cont_size"):
                c_size = str(cp1["cont_size"]).strip()
            if cp1.get("cont_type"):
                c_type = str(cp1["cont_type"]).strip()

            final_code = _clean_text(cp1.get("final_code") or lab.get("final_tag_code") or lab.get("auto_tag_code"))
            ph_val = _clean_text(cp1.get("ph_value")) or _fmt_num(lab.get("ph_result"), 1)
            voc_val = _clean_text(cp1.get("voc_ppm")) or _fmt_num(lab.get("voc_result"))
            sulfide_val = _clean_text(cp1.get("reactive_sulfides_ppm") or lab.get("sulfide"))
            cn_val = _clean_text(cp1.get("cyanide_res") or lab.get("cyanide"))
            ign_val = _clean_text(cp1.get("ign_res") or lab.get("flashpoint"))
            oxid_val = _clean_text(cp1.get("oxid_res") or lab.get("oxidation"))
            chl_val = _clean_text(cp1.get("chlorine_res"))
            btu_val = _clean_text(cp1.get("btu_res"))
            cc_val = _clean_text(cp1.get("cc_insp"))
            pcb_val = _clean_text(cp1.get("pcb_ppm"))
            rad_val = _clean_text(cp1.get("rad_res"))
            h2o_val = _clean_text(cp1.get("h2o_mix_res"))

            # 3-Tier Weight Priority: CP-1 Stamp -> Plant VPI/Manual Weight -> Inbound Label Weight
            plant_wt_val = (
                _clean_text(cp1.get("weight_lbs"))
                or _fmt_weight(inv.get("weight"))
                or _fmt_weight(hist.get("weight_lbs"))
            )
            label_wt_val = (
                _fmt_weight(it.get("label_weight"))
                or _fmt_weight(inv.get("label_weight"))
                or _fmt_weight(hist.get("label_weight"))
            )
            wt_val = plant_wt_val or label_wt_val
            wt_is_plant = bool(plant_wt_val)
            comments_val = _clean_text(cp1.get("screening_comments") or lab.get("notes"))

            # Only Plant VPI / Lab / CP-1 fields trigger blue reprint styling & REPRINT footer
            row_filled = any([
                final_code, ph_val, voc_val, sulfide_val, cn_val, ign_val, oxid_val,
                chl_val, btu_val, cc_val, pcb_val, rad_val, h2o_val, plant_wt_val, comments_val,
            ])
            if row_filled:
                any_filled_data = True

            grid_drums.append({
                "drum_id": did,
                "is_sampled": it["is_sampled"],
                "sample_num": it["sample_num"] if it["is_sampled"] else "",
                "final_code": final_code,
                "cont_size": c_size,
                "cont_type": c_type,
                "chl": chl_val,
                "btu": btu_val,
                "cc_insp": cc_val,
                "cn": cn_val,
                "ign": ign_val,
                "oxid": oxid_val,
                "pcb": pcb_val,
                "ph": ph_val,
                "rad": rad_val,
                "sulfide": sulfide_val,
                "voc": voc_val,
                "h2o": h2o_val,
                "weight": wt_val,
                "weight_is_plant": wt_is_plant,
                "uom": "LBS",
                "comments": comments_val,
                "filled": row_filled,
            })

        cont_summary, weight_summary, volume_summary = _summarize_line_containers_weight_volume(grid_drums)

        # Build COC & CP-1 Stamp Dictionaries (blank at arrival, auto-filled when DB records exist!)
        primary_sampled = sampled_items[0] if sampled_items else (items[0] if items else {})
        primary_lab = primary_sampled.get("lab") or {}
        cp1_r = cp1_record or {}

        coc_data = {
            "sampled_by": _clean_text(cp1_r.get("sampled_by")),
            "sampled_date": _clean_text(cp1_r.get("sampled_date")),
            "relinquished_by": _clean_text(cp1_r.get("relinquished_by")),
            "relinquished_date": _clean_text(cp1_r.get("relinquished_date")),
            "received_by": _clean_text(cp1_r.get("received_by") or primary_lab.get("chemist")),
            "received_date": _clean_text(cp1_r.get("received_date") or primary_lab.get("date_tested")),
            "test_cp1": bool(cp1_r.get("test_cp1")) if cp1_r else is_cp1_or_recert,
            "test_voc": bool(cp1_r.get("test_voc")) if cp1_r else is_voc_req,
            "test_fp": bool(cp1_r.get("test_fp")) if cp1_r else (not is_cp1_or_recert and bool(sampled_items)),
            "test_other": _clean_text(cp1_r.get("test_other")),
            "free_liquids": _clean_text(cp1_r.get("free_liquids")).upper(),
            "custody_notes": _clean_text(cp1_r.get("custody_notes")),
        }
        cp1_data = {
            "lab_no": _clean_text(cp1_r.get("lab_no")),
            "drum_id": _clean_text(cp1_r.get("drum_id") or primary_sampled.get("drum_id")),
            "texture": _clean_text(cp1_r.get("texture")),
            "color": _clean_text(cp1_r.get("color")),
            "ph_value": _clean_text(cp1_r.get("ph_value")) or _fmt_num(primary_lab.get("ph_result"), 1),
            "ph_dilution": _clean_text(cp1_r.get("ph_dilution")),
            "ph_temp_c": _clean_text(cp1_r.get("ph_temp_c")),
            "spec_gravity": _clean_text(cp1_r.get("spec_gravity")),
            "total_sulfides_ppm": _clean_text(cp1_r.get("total_sulfides_ppm")),
            "reactive_sulfides_ppm": _clean_text(cp1_r.get("reactive_sulfides_ppm") or primary_lab.get("sulfide")),
            "voc_ppm": _clean_text(cp1_r.get("voc_ppm")) or _fmt_num(primary_lab.get("voc_result")),
            "voc_by": _clean_text(cp1_r.get("voc_by") or primary_lab.get("chemist")),
            "reviewed_by": _clean_text(cp1_r.get("reviewed_by")),
            "reviewed_date": _clean_text(cp1_r.get("reviewed_date")),
        }

        if any_filled_data and right_sub and not is_asbestos and not is_d80l:
            footer_note = "REPRINT — AUTO-FILLED FROM LAB & VPI"
        elif is_new_profile and stamp_mode == "CP1_BOTH":
            footer_note = "NEW PROFILE (BUILT FROM LABEL) — CP-1 + W.A. APPROVAL REQUIRED"
        elif stamp_mode == "CP1_BOTH":
            footer_note = "CP-1 / RECERT — BOTH STAMPS PRE-PRINTED"
        elif stamp_mode == "COC_ONLY":
            footer_note = "COC STAMP ONLY" + (" — WVI UPDATE FLAGGED" if wvi_info["needs_winweb_update"] else "")
        elif stamp_mode == "NONE_ASBESTOS":
            footer_note = "ASBESTOS (CNIA) — NO LAB STAMP"
        elif stamp_mode == "NONE_D80L":
            footer_note = "D80L VISUAL ONLY — NO LAB STAMP"
        else:
            footer_note = "VISUAL ONLY — NO LAB STAMP"

        # Waste Codes & DOT description (with label metadata fallback for blank DB fields like EPA ID)
        line_lbl_meta = _merge_items_label_meta(items)
        st_code = _clean_text(merged_prof.get("state_waste_code")) or _clean_text(line_lbl_meta.get("state_waste_code"))
        fed_code = _clean_text(merged_prof.get("federal_waste_code")) or _clean_text(line_lbl_meta.get("federal_waste_code"))
        wc_parts = []
        if st_code:
            wc_parts.append(f"CA: {st_code}")
        wc_parts.append(f"Fed: {fed_code if fed_code else 'Non-RCRA'}")
        waste_codes_str = "   |   ".join(wc_parts)

        dot_desc = _clean_text(merged_prof.get("dot_description")) or _clean_text(line_lbl_meta.get("dot_description"))
        waste_name = _clean_text(merged_prof.get("waste_description")) or _clean_text(line_lbl_meta.get("waste_description"))
        if dot_desc and waste_name and waste_name.upper() not in dot_desc.upper():
            dot_display = f"{dot_desc} — {waste_name}"
        else:
            dot_display = (
                dot_desc
                or waste_name
                or ("NEW PROFILE — SEE CONTAINER LABEL / MANIFEST" if is_new_profile else "HAZARDOUS / NON-RCRA WASTE (SEE PROFILE)")
            )

        baseline_voc = merged_prof.get("voc_ppm")
        if baseline_voc is None:
            baseline_voc = merged_prof.get("voc_percentage")
        if is_asbestos or is_d80l:
            voc_display = "0 ppm"
        elif is_new_profile:
            voc_display = "TBD (GC)"
        elif baseline_voc is not None and str(baseline_voc).strip() != "":
            voc_display = f"{_fmt_num(baseline_voc)} ppm"
        else:
            voc_display = "TBD"

        last_cp1 = _clean_text(
            cp1_r.get("lab_no") or merged_prof.get("lab_number") or merged_prof.get("lab_num"),
            "NEW (CP-1)" if is_new_profile else "N/A",
        )
        ldr_summary = _clean_text(merged_prof.get("ldr_required"), "Verify w/ Profile" if is_new_profile else "None")

        # Sort priority:
        #   0 = Sampled (#1, #2, #3...) ascending by min_sample_int
        #   1 = Asbestos (CNIA)
        #   2 = D80L Visual Only
        #   3 = Other Non-Sampled
        if sampled_items:
            sort_bucket = 0
        elif is_asbestos:
            sort_bucket = 1
        elif is_d80l:
            sort_bucket = 2
        else:
            sort_bucket = 3

        eff_epa_id = _clean_text(merged_prof.get("epa_id"))
        if not eff_epa_id or eff_epa_id == "-":
            eff_epa_id = _clean_text(line_lbl_meta.get("epa_id"), "-")

        report_pages.append({
            "sort_key": (sort_bucket, min_sample_int, manifest, mline, profile_num),
            "load_num": job_id,
            "received_date": _clean_text(cp1_r.get("date_received"), load_received_date),
            "manifest": manifest,
            "line_item": mline,
            "generator": _clean_text(merged_prof.get("generator"), "UNKNOWN GENERATOR"),
            "epa_id": eff_epa_id,
            "is_new_profile": is_new_profile,
            "profile_status": (
                f"{prof_status_raw} (ASBESTOS)"
                if is_asbestos
                else (
                    f"{prof_status_raw} (D80L VISUAL)"
                    if is_d80l
                    else (
                        "NEW PROFILE — CP-1 & W.A. APPROVAL REQUIRED"
                        if is_new_profile
                        else (
                            f"{prof_status_raw} — RECERT / CP-1 REQUIRED"
                            if (is_cp1_or_recert and ("EXPIRED" in triggers_upper or "RECERT" in triggers_upper))
                            else prof_status_raw
                        )
                    )
                )
            ),
            "expiration_date": "TBD (NEW PROFILE)" if is_new_profile else format_exp_date_for_wvi(merged_prof.get("expiration_date")),
            "dot_desc": dot_display,
            "cont_summary": cont_summary,
            "weight_summary": weight_summary,
            "volume_summary": volume_summary,
            "win_code": win_code,
            "profile_num": profile_num,
            "baseline_voc": voc_display,
            "cp1_lab": last_cp1,
            "blwvi_text": wvi_info["text"],
            "wvi_source": wvi_info["source"],
            "needs_winweb_update": wvi_info["needs_winweb_update"],
            "waste_codes": waste_codes_str,
            "ldr_summary": ldr_summary,
            "right_badge": right_badge,
            "right_sub": right_sub,
            "stamp_mode": stamp_mode,
            "is_reprint_filled": any_filled_data,
            "drums": grid_drums,
            "coc_data": coc_data,
            "cp1_data": cp1_data,
            "footer_note": footer_note,
        })

    # Collapse Section A into 1 clean row per manifest
    def _line_sort_key(s):
        m_ln = re.match(r"^(\d+)(.*)$", str(s or "").strip())
        return (int(m_ln.group(1)), m_ln.group(2)) if m_ln else (999999, str(s or ""))

    for _, bucket_entries in manual_buckets.items():
        bucket_entries.sort(key=lambda e: (_line_sort_key(e["manifest_line"]), e["profile_num"]))
        manifest_val = bucket_entries[0]["manifest"]
        all_items = []
        flagged_profiles = []
        other_bl_profiles = []
        seen_flagged = set()
        seen_other = set()
        has_inter = False
        has_orig_inter = False
        has_not_found = False
        lines_included = []
        seen_lines = set()

        for ent in bucket_entries:
            ml = ent["manifest_line"]
            if ml and ml not in seen_lines:
                seen_lines.add(ml)
                lines_included.append(ml)
            all_items.extend(ent["items"])
            disp_p = ent["items"][0]["display_profile"]
            if ent["any_inter"]:
                has_inter = True
                if "Orig:" in disp_p or ent["raw_profile"] != ent["profile_num"]:
                    has_orig_inter = True
                if disp_p not in seen_flagged:
                    seen_flagged.add(disp_p)
                    flagged_profiles.append(disp_p)
            elif ent["is_not_found"]:
                has_not_found = True
                if disp_p not in seen_flagged:
                    seen_flagged.add(disp_p)
                    flagged_profiles.append(disp_p)
            else:
                if disp_p not in seen_other:
                    seen_other.add(disp_p)
                    other_bl_profiles.append(disp_p)

        has_mixed_bl = bool(other_bl_profiles)
        if flagged_profiles and other_bl_profiles:
            display_profile_str = ", ".join(flagged_profiles) + f" (+{', '.join(other_bl_profiles)})"
        else:
            display_profile_str = ", ".join(flagged_profiles or other_bl_profiles)

        if has_inter and has_not_found:
            reason = "INTER & NOT FOUND — Print Manifest from WINWeb"
        elif has_inter:
            if has_orig_inter:
                reason = "INTER / SBND — Verify BL Permit in WINWeb"
            elif has_mixed_bl:
                reason = "INTER (Mixed Manifest) — Print Full Manifest from WINWeb"
            else:
                reason = "INTER — Sub-Profiles Not in BL DB (Print from WINWeb)"
        else:
            if has_mixed_bl:
                reason = "NOT FOUND (Mixed Manifest) — Print Full Manifest from WINWeb"
            else:
                reason = "NOT FOUND in 68BL DB — Print from WINWeb (New Profile / CP-1)"

        sampled_bucket = [it for it in all_items if it["is_sampled"]]
        sample_nums_all = sorted(
            [it["sample_num"] for it in sampled_bucket if it.get("sample_num")],
            key=_parse_sample_sort_key,
        )
        primary_s = sample_nums_all[0] if sample_nums_all else ""
        min_s_int = _parse_sample_sort_key(primary_s) if primary_s else 999999
        sample_str = _format_sample_num_summary(sample_nums_all, compact_header=False)
        any_asb_b = any(it["is_asbestos"] for it in all_items)
        any_d80_b = any(it["is_d80l"] for it in all_items)
        if sample_str:
            extras_tags = []
            if any_asb_b:
                extras_tags.append("ASB")
            if any_d80_b:
                extras_tags.append("D80L")
            sec_a_sample_str = f"{sample_str}, {', '.join(extras_tags)}" if extras_tags else sample_str
        elif any_asb_b:
            sec_a_sample_str = "ASBESTOS"
        elif any_d80_b:
            sec_a_sample_str = "VISUAL ONLY"
        else:
            sec_a_sample_str = "-"

        drum_ids_all = [it["drum_id"] for it in all_items]
        preview_ids = ", ".join(drum_ids_all[:4]) + (f" (+{len(drum_ids_all) - 4} more)" if len(drum_ids_all) > 4 else "")

        manual_winweb_list.append({
            "manifest": manifest_val,
            "manifest_line": ", ".join(lines_included),
            "lines_included": lines_included,
            "profile": bucket_entries[0]["profile_num"],
            "raw_profile": bucket_entries[0]["raw_profile"],
            "display_profile": display_profile_str,
            "is_inter": has_inter,
            "is_not_found": has_not_found,
            "is_mixed_manifest": has_mixed_bl,
            "reason": reason,
            "sample_num": sec_a_sample_str,
            "min_sample_int": min_s_int,
            "drum_count": len(all_items),
            "drum_ids_preview": preview_ids,
            "drum_ids": drum_ids_all,
        })

    manual_winweb_list.sort(key=lambda x: (x["min_sample_int"], x["manifest"]))
    report_pages.sort(key=lambda x: x["sort_key"])
    wvi_update_list = sorted(wvi_needs_update_map.values(), key=lambda x: x["profile_number"])

    distinct_manifests = {it["manifest"] for it in raw_items if it.get("manifest")}
    return {
        "job_id": job_id,
        "generated_at": datetime.now().strftime("%m/%d/%Y %I:%M %p"),
        "total_drums": len(raw_items),
        "total_manifests": len(distinct_manifests),
        "total_lines": len(groups),
        "manual_winweb_list": manual_winweb_list,
        "wvi_update_list": wvi_update_list,
        "report_pages": report_pages,
    }


# ==============================================================================
# VECTOR PDF DRAWING ENGINE (LANDSCAPE LETTER)
# ==============================================================================

def _draw_logo_header(c, logo_path, subtitle, right_badge=None, right_sub=None):
    top_y = PAGE_H - MARGIN_TOP
    logo_h = 0.34 * inch
    logo_w = logo_h * 3.45
    if logo_path and os.path.exists(logo_path):
        c.drawImage(
            logo_path,
            MARGIN_X,
            top_y - logo_h + 2,
            width=logo_w,
            height=logo_h,
            mask="auto",
            preserveAspectRatio=True,
        )
    else:
        c.setFont("Helvetica-Bold", 15.5)
        c.setFillColor(CH_CRIMSON)
        c.drawString(MARGIN_X, top_y - 18, "Clean Harbors")

    c.setFont("Helvetica-Bold", 14.0)
    c.setFillColor(INK_DARK)
    c.drawString(MARGIN_X + logo_w + 10, top_y - 18, subtitle)

    rule_y = top_y - logo_h - 4
    c.setStrokeColor(INK_DARK)
    c.setLineWidth(1.4)
    c.line(MARGIN_X, rule_y, PAGE_W - MARGIN_X, rule_y)

    if right_badge:
        badge_text = str(right_badge.get("text") or "")
        badge_kind = right_badge.get("kind", "sample")
        if badge_kind in ("sample", "cp1"):
            cy = top_y - 15
            c.saveState()
            if badge_kind == "cp1":
                c.setFillColor(RED_BG)
                c.setStrokeColor(CH_CRIMSON)
                txt_col = CH_CRIMSON
            else:
                c.setFillColor(SAMPLED_ROW_BG)
                c.setStrokeColor(NAVY)
                txt_col = NAVY
            c.setLineWidth(2.2)

            if len(badge_text) <= 3:
                cx = PAGE_W - MARGIN_X - 24
                r = 18
                badge_left_x = cx - r
                c.circle(cx, cy, r, stroke=1, fill=1)
                c.setFillColor(txt_col)
                c.setFont("Helvetica-Bold", 12.0)
                c.drawCentredString(cx, cy - 4.0, badge_text)
            else:
                font_sz = 10.0 if len(badge_text) <= 8 else 8.5
                cap_w = max(46.0, c.stringWidth(badge_text, "Helvetica-Bold", font_sz) + 18.0)
                cap_h = 24.0
                cap_x = PAGE_W - MARGIN_X - cap_w
                cap_y = cy - cap_h / 2.0
                badge_left_x = cap_x
                c.roundRect(cap_x, cap_y, cap_w, cap_h, 12.0, stroke=1, fill=1)
                c.setFillColor(txt_col)
                c.setFont("Helvetica-Bold", font_sz)
                c.drawCentredString(cap_x + cap_w / 2.0, cy - font_sz * 0.34, badge_text)
            c.restoreState()

            if right_sub:
                pill_w = max(112, len(right_sub) * 5.4 + 18)
                pill_h = 18
                px = badge_left_x - pill_w - 8
                py = cy - pill_h / 2
                c.saveState()
                c.setFillColor(CH_CRIMSON if badge_kind == "cp1" else NAVY)
                c.roundRect(px, py, pill_w, pill_h, 3, stroke=0, fill=1)
                c.setFillColor(colors.white)
                c.setFont("Helvetica-Bold", 8.0)
                c.drawCentredString(px + pill_w / 2, py + 5.5, right_sub)
                c.restoreState()
        elif badge_kind in ("asbestos", "d80l", "cover"):
            pill_w = max(155, len(badge_text) * 5.8 + 20)
            pill_h = 22
            px = PAGE_W - MARGIN_X - pill_w
            py = top_y - 26
            c.saveState()
            if badge_kind == "asbestos":
                c.setFillColor(colors.HexColor("#7C2D12"))
            elif badge_kind == "d80l":
                c.setFillColor(SLATE_DARK)
            else:
                c.setFillColor(INK_DARK)
            c.roundRect(px, py, pill_w, pill_h, 4, stroke=0, fill=1)
            c.setFillColor(colors.white)
            c.setFont("Helvetica-Bold", 8.6)
            c.drawCentredString(px + pill_w / 2, py + 7, badge_text)
            c.restoreState()

    return rule_y - 6


def _draw_footer(c, generated_at, load_num, page_label, center_note=""):
    y = MARGIN_BOT - 10
    c.saveState()
    c.setStrokeColor(BORDER_LIGHT)
    c.setLineWidth(0.7)
    c.line(MARGIN_X, y + 11, PAGE_W - MARGIN_X, y + 11)
    c.setFont("Helvetica", 7.0)
    c.setFillColor(INK_MUTED)
    c.drawString(MARGIN_X, y, f"Generated: {generated_at}  |  Load: {load_num}  |  Buttonwillow (68BL)")
    if center_note:
        c.setFont("Helvetica-Bold", 6.8)
        c.drawCentredString(PAGE_W * 0.56, y, center_note)
    c.setFont("Helvetica-Bold", 7.3)
    c.setFillColor(INK_DARK)
    c.drawRightString(PAGE_W - MARGIN_X, y, page_label)
    c.restoreState()


def _draw_coc_stamp(c, x, y, w, h, data):
    c.saveState()
    c.setFillColor(STAMP_BG)
    c.setStrokeColor(BORDER_DARK)
    c.setLineWidth(2.0)
    c.rect(x, y, w, h, stroke=1, fill=1)
    c.setLineWidth(0.6)
    c.rect(x + 2.5, y + 2.5, w - 5, h - 5, stroke=1, fill=0)

    badge_w = 152
    c.setFillColor(colors.white)
    c.setStrokeColor(BORDER_DARK)
    c.setLineWidth(0.9)
    c.rect(x + 10, y + h - 7, badge_w, 13, stroke=1, fill=1)
    c.setFillColor(INK_DARK)
    c.setFont("Helvetica-Bold", 7.0)
    c.drawCentredString(x + 10 + badge_w / 2, y + h - 3.2, "SAMPLE CHAIN OF CUSTODY STAMP")

    pad_x = x + 10
    right_x = x + w - 10
    row_y = y + h - 22
    step = 19.5

    def draw_sig_row(lbl, val, dt_val):
        nonlocal row_y
        c.setFont("Helvetica-Bold", 7.6)
        c.setFillColor(INK_DARK)
        c.drawString(pad_x, row_y, lbl)
        lbl_w = c.stringWidth(lbl, "Helvetica-Bold", 7.6) + 5
        date_lbl_x = right_x - 95
        c.setStrokeColor(INK_MID)
        c.setLineWidth(0.75)
        c.line(pad_x + lbl_w, row_y - 2, date_lbl_x - 6, row_y - 2)
        if val:
            c.setFont("Helvetica-Bold", 8.0)
            c.setFillColor(INK_BLUE)
            c.drawString(pad_x + lbl_w + 3, row_y + 0.5, str(val)[:26])

        c.setFont("Helvetica-Bold", 7.6)
        c.setFillColor(INK_DARK)
        c.drawString(date_lbl_x, row_y, "Date:")
        c.line(date_lbl_x + 25, row_y - 2, right_x, row_y - 2)
        if dt_val:
            c.setFont("Helvetica-Bold", 7.8)
            c.setFillColor(INK_BLUE)
            c.drawString(date_lbl_x + 28, row_y + 0.5, str(dt_val)[:12])
        row_y -= step

    draw_sig_row("Sampled By:", data.get("sampled_by", ""), data.get("sampled_date", ""))
    draw_sig_row("Relinquished By:", data.get("relinquished_by", ""), data.get("relinquished_date", ""))
    draw_sig_row("Received By:", data.get("received_by", ""), data.get("received_date", ""))

    # Test checkboxes
    c.setFont("Helvetica-Bold", 7.6)
    c.setFillColor(INK_DARK)
    c.drawString(pad_x, row_y, "Test:")
    cx = pad_x + 30

    def draw_chk(label, checked):
        nonlocal cx
        box = 9.5
        c.setStrokeColor(INK_DARK)
        c.setLineWidth(1.0)
        c.setFillColor(colors.white)
        c.rect(cx, row_y - 1.5, box, box, stroke=1, fill=1)
        if checked:
            c.setStrokeColor(CH_CRIMSON if label == "CP1" else NAVY)
            c.setLineWidth(1.6)
            c.line(cx + 1.8, row_y + 0.3, cx + box - 1.8, row_y + box - 3.3)
            c.line(cx + 1.8, row_y + box - 3.3, cx + box - 1.8, row_y + 0.3)
        c.setFillColor(INK_DARK)
        c.setFont("Helvetica-Bold", 7.8)
        c.drawString(cx + box + 3.5, row_y, label)
        cx += box + c.stringWidth(label, "Helvetica-Bold", 7.8) + 14

    draw_chk("CP1", data.get("test_cp1", False))
    draw_chk("VOC", data.get("test_voc", False))
    draw_chk("FP", data.get("test_fp", False))
    c.setFont("Helvetica-Bold", 7.4)
    c.drawString(cx, row_y, "Other:")
    c.setStrokeColor(INK_MID)
    c.setLineWidth(0.75)
    c.line(cx + 28, row_y - 2, right_x, row_y - 2)
    if data.get("test_other"):
        c.setFont("Helvetica-Bold", 7.6)
        c.setFillColor(INK_BLUE)
        c.drawString(cx + 31, row_y + 0.5, str(data["test_other"])[:16])
    row_y -= step

    # Free Liquids
    c.setFont("Helvetica-Bold", 7.6)
    c.setFillColor(INK_DARK)
    c.drawString(pad_x, row_y, "Free Liquids:")
    fl = str(data.get("free_liquids", "")).upper()
    no_x = pad_x + 68
    yes_x = pad_x + 105
    c.setFont("Helvetica-Bold", 8.0)
    c.drawString(no_x, row_y, "NO")
    c.drawString(yes_x, row_y, "YES")
    if fl == "NO":
        c.setStrokeColor(INK_BLUE)
        c.setLineWidth(1.3)
        c.ellipse(no_x - 5, row_y - 3, no_x + 19, row_y + 10, stroke=1, fill=0)
    elif fl == "YES":
        c.setStrokeColor(CH_CRIMSON)
        c.setLineWidth(1.3)
        c.ellipse(yes_x - 5, row_y - 3, yes_x + 22, row_y + 10, stroke=1, fill=0)
    c.setFont("Helvetica", 6.8)
    c.setFillColor(INK_MUTED)
    c.drawString(yes_x + 30, row_y, "(Circle One)")
    row_y -= step

    # Notes
    c.setFont("Helvetica-Bold", 7.6)
    c.setFillColor(INK_DARK)
    c.drawString(pad_x, row_y, "Notes:")
    c.setStrokeColor(INK_MID)
    c.setLineWidth(0.75)
    c.line(pad_x + 31, row_y - 2, right_x, row_y - 2)
    if data.get("custody_notes"):
        c.setFont("Helvetica-Bold", 7.5)
        c.setFillColor(INK_BLUE)
        c.drawString(pad_x + 34, row_y + 0.5, str(data["custody_notes"])[:52])
    c.restoreState()


def _draw_cp1_stamp(c, x, y, w, h, data):
    c.saveState()
    c.setFillColor(STAMP_BG)
    c.setStrokeColor(NAVY)
    c.setLineWidth(2.0)
    c.rect(x, y, w, h, stroke=1, fill=1)
    c.setLineWidth(0.6)
    c.rect(x + 2.5, y + 2.5, w - 5, h - 5, stroke=1, fill=0)

    badge_w = 148
    c.setFillColor(colors.white)
    c.setStrokeColor(NAVY)
    c.setLineWidth(0.9)
    c.rect(x + 10, y + h - 7, badge_w, 13, stroke=1, fill=1)
    c.setFillColor(NAVY)
    c.setFont("Helvetica-Bold", 7.0)
    c.drawCentredString(x + 10 + badge_w / 2, y + h - 3.2, "CP-1 ANALYTICAL LAB STAMP")

    pad_x = x + 10
    right_x = x + w - 10
    mid_x = x + w * 0.50
    row_y = y + h - 22
    step = 18.2

    def field_line(fx, fy, lbl, end_x, val="", unit=""):
        c.setFont("Helvetica-Bold", 7.4)
        c.setFillColor(INK_DARK)
        c.drawString(fx, fy, lbl)
        lw = c.stringWidth(lbl, "Helvetica-Bold", 7.4) + 4
        uw = (c.stringWidth(unit, "Helvetica-Bold", 7.2) + 4) if unit else 0
        c.setStrokeColor(INK_MID)
        c.setLineWidth(0.75)
        c.line(fx + lw, fy - 2, end_x - uw, fy - 2)
        if val:
            c.setFont("Helvetica-Bold", 8.0)
            c.setFillColor(INK_BLUE)
            c.drawString(fx + lw + 3, fy + 0.5, str(val)[:22])
        if unit:
            c.setFont("Helvetica-Bold", 7.2)
            c.setFillColor(INK_DARK)
            c.drawRightString(end_x, fy, unit)

    field_line(pad_x, row_y, "Lab No:", mid_x - 8, data.get("lab_no", ""))
    field_line(mid_x, row_y, "Desc:", right_x, data.get("drum_id", ""))
    row_y -= step

    field_line(pad_x, row_y, "Texture:", mid_x - 8, data.get("texture", ""))
    field_line(mid_x, row_y, "Color:", right_x, data.get("color", ""))
    row_y -= step

    ph_end = pad_x + (w - 20) * 0.34
    dil_end = pad_x + (w - 20) * 0.67
    field_line(pad_x, row_y, "pH:", ph_end - 6, data.get("ph_value", ""))
    field_line(ph_end, row_y, "Dil:", dil_end - 6, data.get("ph_dilution", ""))
    field_line(dil_end, row_y, "@:", right_x, data.get("ph_temp_c", ""), "°C")
    row_y -= step

    field_line(pad_x, row_y, "Spec. Grav.:", mid_x + 25, data.get("spec_gravity", ""), "g/cc")
    row_y -= step

    field_line(pad_x, row_y, "T Sulfides:", mid_x - 8, data.get("total_sulfides_ppm", ""), "ppm")
    field_line(mid_x, row_y, "R Sulfides:", right_x, data.get("reactive_sulfides_ppm", ""), "ppm")
    row_y -= step

    voc_end = pad_x + (w - 20) * 0.66
    field_line(pad_x, row_y, "VOC:", voc_end - 6, data.get("voc_ppm", ""), "ppm @ MDL")
    field_line(voc_end, row_y, "By:", right_x, data.get("voc_by", ""))
    row_y -= step + 1

    c.setStrokeColor(BORDER_LIGHT)
    c.setDash(2, 2)
    c.line(pad_x, row_y + 11.5, right_x, row_y + 11.5)
    c.setDash()
    rev_end = right_x - 102
    field_line(pad_x, row_y, "Reviewed By:", rev_end - 6, data.get("reviewed_by", ""))
    field_line(rev_end, row_y, "Date:", right_x, data.get("reviewed_date", ""))
    c.restoreState()


def _draw_cover_pages(c, logo_path, load_data):
    """Draw Page 1 (and overflow cover pages if needed) with Section A (Manual WINWeb) & Section B (WVI Updates)."""
    job_id = load_data["job_id"]
    gen_at = load_data["generated_at"]
    manual_list = load_data["manual_winweb_list"]
    wvi_list = load_data["wvi_update_list"]
    report_count = len(load_data["report_pages"])

    y = _draw_logo_header(
        c,
        logo_path,
        "Drum Load Receiving Packet — Cover & Action Checklists",
        right_badge={"text": f"LOAD: {job_id}", "kind": "cover"},
    )

    # KPI Summary Strip
    kpis = [
        ("TOTAL DRUMS ON LOAD", str(load_data["total_drums"]), f"{load_data['total_manifests']} Manifests / {load_data['total_lines']} Lines", INK_DARK, BG_SLATE),
        ("AUTO-GENERATED REPORTS", str(report_count), "Known + New Profiles (Sample # Order)", GREEN_TEXT, GREEN_BG),
        ("PRINT MANUALLY (WINWEB)", str(len(manual_list)), "Manifests (INTER / SBND) — Sec. A", ORANGE_TEXT if manual_list else GREEN_TEXT, ORANGE_BG if manual_list else GREEN_BG),
        ("WVI NEEDS WINWEB UPDATE", str(len(wvi_list)), "Expired / New Profiles — See Sec. B", AMBER_TEXT if wvi_list else GREEN_TEXT, AMBER_BG if wvi_list else GREEN_BG),
    ]
    box_gap = 8
    box_w = (CONTENT_W - 3 * box_gap) / 4.0
    box_h = 44
    by = y - box_h
    for i, (lbl, val, sub, txt_c, bg_c) in enumerate(kpis):
        bx = MARGIN_X + i * (box_w + box_gap)
        c.saveState()
        c.setFillColor(bg_c)
        c.setStrokeColor(BORDER_LIGHT)
        c.setLineWidth(0.9)
        c.roundRect(bx, by, box_w, box_h, 4, stroke=1, fill=1)
        c.setFillColor(txt_c)
        c.setFont("Helvetica-Bold", 6.8)
        c.drawString(bx + 8, by + box_h - 11.5, lbl)
        c.setFont("Helvetica-Bold", 16.5)
        c.drawString(bx + 8, by + 15.5, val)
        c.setFont("Helvetica", 6.9)
        c.setFillColor(INK_MID)
        c.drawString(bx + 8, by + 5.0, sub)
        c.restoreState()
    y = by - 12

    cover_page_idx = 1

    def _new_cover_page(cont_label):
        nonlocal y, cover_page_idx
        _draw_footer(c, gen_at, job_id, f"Cover Sheet (Page {cover_page_idx})", "ACTION CHECKLISTS")
        c.showPage()
        cover_page_idx += 1
        y = _draw_logo_header(
            c,
            logo_path,
            f"Drum Load Receiving Packet — {cont_label} (Cont.)",
            right_badge={"text": f"LOAD: {job_id}", "kind": "cover"},
        )

    # SECTION A: PRINT MANUALLY FROM WINWEB (INTER / SBND — 1 ROW PER MANIFEST)
    def _draw_sec_a_bar():
        nonlocal y
        c.saveState()
        c.setFillColor(ORANGE_BORDER if manual_list else GREEN_BORDER)
        c.rect(MARGIN_X, y - 16, CONTENT_W, 16, stroke=0, fill=1)
        c.setFillColor(colors.white)
        c.setFont("Helvetica-Bold", 8.2)
        c.drawString(MARGIN_X + 7, y - 11.3, "SECTION A — PRINT MANUALLY FROM WINWEB (INTER / SBND MANIFESTS)")
        c.setFont("Helvetica", 7.1)
        c.drawRightString(PAGE_W - MARGIN_X - 7, y - 11.3, "1 row per manifest — INTER batches must be verified & printed from WINWeb")
        c.restoreState()
        y -= 18

    _draw_sec_a_bar()
    if not manual_list:
        c.saveState()
        c.setFillColor(GREEN_BG)
        c.setStrokeColor(GREEN_BORDER)
        c.setLineWidth(0.9)
        c.rect(MARGIN_X, y - 22, CONTENT_W, 22, stroke=1, fill=1)
        c.setFillColor(GREEN_TEXT)
        c.setFont("Helvetica-Bold", 8.0)
        c.drawString(MARGIN_X + 10, y - 14, "ALL CLEAR: 0 INTER / SBND manifests on this load — all receiving reports (including New Profiles from labels) were auto-generated below.")
        c.restoreState()
        y -= 32
    else:
        col_a = [0.42*inch, 1.12*inch, 1.85*inch, 2.25*inch, 0.94*inch, 0.48*inch, CONTENT_W - 7.06*inch]
        hdr_a = [
            Paragraph("<b>Done</b>", _p_style("ah", 7.2, True, INK_DARK, align=1)),
            Paragraph("<b>Manifest #</b>", _p_style("ah", 7.2, True, INK_DARK)),
            Paragraph("<b>Profiles on Manifest</b>", _p_style("ah", 7.2, True, INK_DARK)),
            Paragraph("<b>Reason</b>", _p_style("ah", 7.2, True, INK_DARK)),
            Paragraph("<b>Sample #</b>", _p_style("ah", 7.2, True, INK_DARK, align=1)),
            Paragraph("<b>Drums</b>", _p_style("ah", 7.2, True, INK_DARK, align=1)),
            Paragraph("<b>Drum IDs (Track Nos.)</b>", _p_style("ah", 7.2, True, INK_DARK)),
        ]
        # Render chunked so large Section A lists never run off the bottom
        idx_a = 0
        while idx_a < len(manual_list):
            avail_h = y - (MARGIN_BOT + 35)
            chunk = [hdr_a]
            while idx_a < len(manual_list):
                item = manual_list[idx_a]
                reason_col = "#9A3412" if item["is_inter"] else "#991B1B"
                row = [
                    "[  ]",
                    Paragraph(f"<b>{_safe_xml(item['manifest'])}</b>", _p_style("am", 7.2, True, leading=8.5)),
                    Paragraph(f"<b>{_safe_xml(item['display_profile'])}</b>", _p_style("ac", 7.0, leading=8.3)),
                    Paragraph(f"<font color='{reason_col}'><b>{_safe_xml(item['reason'])}</b></font>", _p_style("ac", 7.0, leading=8.3)),
                    Paragraph(f"<b>{_safe_xml(item['sample_num'])}</b>", _p_style("asamp", 7.1, True, align=1, leading=8.5)),
                    str(item["drum_count"]),
                    Paragraph(_safe_xml(item["drum_ids_preview"]), _p_style("ac", 6.9, color=INK_MID, leading=8.2)),
                ]
                test_tbl = Table(chunk + [row], colWidths=col_a)
                test_tbl.setStyle(TableStyle([
                    ("TOPPADDING", (0, 0), (-1, -1), 3.2),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 3.2),
                    ("LEFTPADDING", (0, 0), (-1, -1), 4),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 4),
                ]))
                _, th = test_tbl.wrapOn(c, CONTENT_W, 500)
                if th > avail_h and len(chunk) > 1:
                    break
                chunk.append(row)
                idx_a += 1
            ta = Table(chunk, colWidths=col_a)
            ta.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), ORANGE_BG),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, BG_TINT]),
                ("GRID", (0, 0), (-1, -1), 0.55, BORDER_LIGHT),
                ("BOX", (0, 0), (-1, -1), 1.0, ORANGE_BORDER),
                ("FONTNAME", (0, 1), (-1, -1), "Helvetica"),
                ("FONTSIZE", (0, 1), (-1, -1), 7.2),
                ("ALIGN", (0, 0), (0, -1), "CENTER"),
                ("ALIGN", (4, 0), (5, -1), "CENTER"),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("TOPPADDING", (0, 0), (-1, -1), 3.2),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3.2),
                ("LEFTPADDING", (0, 0), (-1, -1), 4),
                ("RIGHTPADDING", (0, 0), (-1, -1), 4),
            ]))
            _, ha = ta.wrapOn(c, CONTENT_W, 500)
            ta.drawOn(c, MARGIN_X, y - ha)
            y = y - ha - 12
            if idx_a < len(manual_list):
                _new_cover_page("Manual WINWeb Checklist")
                _draw_sec_a_bar()

    # Ensure enough vertical space to start Section B cleanly
    if y < MARGIN_BOT + 105:
        _new_cover_page("WVI Update Checklist")

    # SECTION B: WVI NEEDS UPDATE IN WINWEB (WASTE ACCEPTANCE ACTION LIST)
    def _draw_sec_b_bar():
        nonlocal y
        c.saveState()
        c.setFillColor(AMBER_BORDER if wvi_list else GREEN_BORDER)
        c.rect(MARGIN_X, y - 16, CONTENT_W, 16, stroke=0, fill=1)
        c.setFillColor(colors.white)
        c.setFont("Helvetica-Bold", 8.2)
        c.drawString(MARGIN_X + 7, y - 11.3, "SECTION B — WVI NEEDS UPDATE IN WINWEB (WASTE ACCEPTANCE)")
        c.setFont("Helvetica", 7.1)
        c.drawRightString(PAGE_W - MARGIN_X - 7, y - 11.3, "Auto-Built BLWVI printed — open Waste Acceptance > Drum WVI Queue to copy & mark Synced")
        c.restoreState()
        y -= 18

    _draw_sec_b_bar()
    if not wvi_list:
        c.saveState()
        c.setFillColor(GREEN_BG)
        c.setStrokeColor(GREEN_BORDER)
        c.setLineWidth(0.9)
        c.rect(MARGIN_X, y - 22, CONTENT_W, 22, stroke=1, fill=1)
        c.setFillColor(GREEN_TEXT)
        c.setFont("Helvetica-Bold", 8.0)
        c.drawString(MARGIN_X + 10, y - 14, "ALL SYNCED: Every known profile on this load has a verified BLWVI synced with WINWeb.")
        c.restoreState()
        y -= 32
    else:
        col_b = [0.54*inch, 0.98*inch, 0.45*inch, 1.16*inch, 1.54*inch, CONTENT_W - 4.67*inch]
        hdr_b = [
            Paragraph("<b>Synced</b>", _p_style("bh", 7.2, True, INK_DARK, align=1)),
            Paragraph("<b>Profile #</b>", _p_style("bh", 7.2, True, INK_DARK)),
            Paragraph("<b>WIN</b>", _p_style("bh", 7.2, True, INK_DARK, align=1)),
            Paragraph("<b>Generator</b>", _p_style("bh", 7.2, True, INK_DARK)),
            Paragraph("<b>Recommended Template</b>", _p_style("bh", 7.2, True, INK_DARK)),
            Paragraph("<b>Auto-Built BLWVI Printed on Receiving Report</b>", _p_style("bh", 7.2, True, INK_DARK)),
        ]
        idx_b = 0
        while idx_b < len(wvi_list):
            avail_h = y - (MARGIN_BOT + 55)
            chunk = [hdr_b]
            while idx_b < len(wvi_list):
                item = wvi_list[idx_b]
                wvi_preview = item["blwvi_text"]
                if len(wvi_preview) > 220:
                    wvi_preview = wvi_preview[:217] + "..."
                row = [
                    "[  ]",
                    Paragraph(f"<b>{_safe_xml(item['profile_number'])}</b>", _p_style("bp", 7.0, True)),
                    _safe_xml(item["win_code"]),
                    Paragraph(_safe_xml(item["generator"])[:28], _p_style("bc", 7.0)),
                    Paragraph(_safe_xml(item["template_label"]), _p_style("bc", 6.9)),
                    Paragraph(_safe_xml(wvi_preview), _p_style("bc", 6.7, color=INK_MID, leading=8.2)),
                ]
                test_tbl = Table(chunk + [row], colWidths=col_b)
                test_tbl.setStyle(TableStyle([("TOPPADDING", (0, 0), (-1, -1), 3.0), ("BOTTOMPADDING", (0, 0), (-1, -1), 3.0)]))
                _, th = test_tbl.wrapOn(c, CONTENT_W, 500)
                if th > avail_h and len(chunk) > 1:
                    break
                chunk.append(row)
                idx_b += 1
            tb = Table(chunk, colWidths=col_b)
            tb.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), AMBER_BG),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, BG_TINT]),
                ("GRID", (0, 0), (-1, -1), 0.55, BORDER_LIGHT),
                ("BOX", (0, 0), (-1, -1), 1.0, AMBER_BORDER),
                ("FONTNAME", (0, 1), (-1, -1), "Helvetica"),
                ("FONTSIZE", (0, 1), (-1, -1), 7.1),
                ("FONTNAME", (1, 1), (1, -1), "Helvetica-Bold"),
                ("ALIGN", (0, 0), (0, -1), "CENTER"),
                ("ALIGN", (2, 0), (2, -1), "CENTER"),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("TOPPADDING", (0, 0), (-1, -1), 3.0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3.0),
                ("LEFTPADDING", (0, 0), (-1, -1), 4),
                ("RIGHTPADDING", (0, 0), (-1, -1), 4),
            ]))
            _, hb = tb.wrapOn(c, CONTENT_W, 500)
            tb.drawOn(c, MARGIN_X, y - hb)
            y = y - hb - 10
            if idx_b < len(wvi_list):
                _new_cover_page("WVI Update Checklist")
                _draw_sec_b_bar()

    # Legend box at bottom of final cover page if space allows
    if y >= MARGIN_BOT + 54:
        c.saveState()
        c.setFillColor(BG_SLATE)
        c.setStrokeColor(BORDER_LIGHT)
        c.roundRect(MARGIN_X, y - 40, CONTENT_W, 40, 4, stroke=1, fill=1)
        c.setFillColor(INK_DARK)
        c.setFont("Helvetica-Bold", 7.4)
        c.drawString(MARGIN_X + 8, y - 12, "PACKET PAGE ORDER & SMART STAMP KEY:")
        c.setFont("Helvetica", 7.1)
        c.setFillColor(INK_MID)
        c.drawString(
            MARGIN_X + 8,
            y - 23,
            "• Page Order:  (1) Sampled manifests ordered strictly by Sample # (#1, #2, #3...)    (2) Asbestos (CNIA), D80L & Non-Sampled at the back",
        )
        c.drawString(
            MARGIN_X + 8,
            y - 34,
            "• Smart Stamps:  CP-1 / Recert = BOTH COC + CP-1 Lab Stamps   |   FP / VOC = COC Stamp ONLY   |   Asbestos & D80L = No Lab Stamp",
        )
        c.restoreState()

    _draw_footer(c, gen_at, job_id, f"Cover Sheet (Page {cover_page_idx})", "ACTION CHECKLISTS")
    c.showPage()


def _draw_manifest_report(c, logo_path, gen_at, cfg, report_idx, total_reports):
    """Draw a manifest line Waste Receiving Report (automatically paginates large multi-drum manifests)."""
    stamp_mode = cfg["stamp_mode"]
    stamp_h = 148 if stamp_mode in ("CP1_BOTH", "COC_ONLY") else 64
    stamp_y = MARGIN_BOT + 18
    drums_all = cfg["drums"]

    def _build_line_table():
        wt_str = cfg.get("weight_summary") or "WT REQD"
        vol_str = cfg.get("volume_summary") or "-"
        wt_color = INK_MUTED if wt_str == "WT REQD" else INK_DARK
        line_hdr = [
            Paragraph("<b>Line<br/>Item</b>", _p_style("lh", 6.9, True, align=1)),
            Paragraph("<b>DOT Name / Waste Description</b>", _p_style("lh", 6.9, True)),
            Paragraph("<b>Cont. No<br/>&amp; Type</b>", _p_style("lh", 6.9, True, align=1)),
            Paragraph("<b>Weight</b>", _p_style("lh", 6.9, True, align=1)),
            Paragraph("<b>Volume</b>", _p_style("lh", 6.9, True, align=1)),
            Paragraph("<b>Pre Code<br/>(WIN)</b>", _p_style("lh", 6.9, True, align=1)),
            Paragraph("<b>Profile<br/>Number</b>", _p_style("lh", 6.9, True, align=1)),
            Paragraph("<b>Baseline<br/>VOC (ppm)</b>", _p_style("lh", 6.9, True, align=1)),
            Paragraph("<b>Last CP-1<br/>Lab #</b>", _p_style("lh", 6.9, True, align=1)),
        ]
        line_val = [
            Paragraph(f"<b>{_safe_xml(cfg['line_item'])}</b>", _p_style("lv", 7.8, True, align=1)),
            Paragraph(_safe_xml(cfg["dot_desc"])[:140], _p_style("lv", 7.1, leading=8.5)),
            Paragraph(_safe_xml(cfg["cont_summary"]), _p_style("lv", 7.6, True, align=1)),
            Paragraph(f"<b>{_safe_xml(wt_str)}</b>", _p_style("lvw", 7.5, True, color=wt_color, align=1, leading=8.6)),
            Paragraph(f"<b>{_safe_xml(vol_str)}</b>", _p_style("lvv", 7.5, True, align=1, leading=8.6)),
            Paragraph(f"<b>{_safe_xml(cfg['win_code'])}</b>", _p_style("lv", 7.8, True, align=1)),
            Paragraph(f"<b>{_safe_xml(cfg['profile_num'])}</b>", _p_style("lv", 8.1, True, color=NAVY, align=1)),
            Paragraph(_safe_xml(cfg["baseline_voc"]), _p_style("lv", 7.6, True, align=1)),
            Paragraph(_safe_xml(cfg["cp1_lab"]), _p_style("lv", 7.6, True, align=1)),
        ]
        l_widths = [
            0.42*inch, 3.28*inch, 0.80*inch, 0.98*inch, 0.82*inch,
            0.66*inch, 1.06*inch, 0.90*inch, CONTENT_W - 8.92*inch,
        ]
        lt_obj = Table([line_hdr, line_val], colWidths=l_widths)
        lt_obj.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), BG_SLATE),
            ("GRID", (0, 0), (-1, -1), 0.75, BORDER_DARK),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("TOPPADDING", (0, 0), (-1, -1), 2.8),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 2.8),
            ("LEFTPADDING", (0, 0), (-1, -1), 3.5),
            ("RIGHTPADDING", (0, 0), (-1, -1), 3.5),
        ]))
        return lt_obj

    # Helper to draw the repeating top banner + metadata + line bar + BLWVI + Waste Codes bar
    def draw_top_sections(cont_tag=""):
        title_str = "Waste Receiving Report" + (f" ({cont_tag})" if cont_tag else "")
        y = _draw_logo_header(
            c,
            logo_path,
            title_str,
            right_badge=cfg["right_badge"],
            right_sub=cfg.get("right_sub"),
        )

        left_meta = [
            ("Plant Received Date:", cfg["received_date"]),
            ("Manifest:", cfg["manifest"]),
            ("Load #:", cfg["load_num"]),
            ("Receiving Facility:", "Buttonwillow, CA Facility (BL)"),
        ]
        right_meta = [
            ("Generator:", cfg["generator"][:48]),
            ("Genrtr EPA ID:", cfg["epa_id"]),
            ("Profile Status:", cfg["profile_status"]),
            ("Expiration Date:", cfg["expiration_date"]),
        ]
        meta_y = y - 10
        col_r_x = MARGIN_X + CONTENT_W * 0.44
        for i in range(4):
            l_lbl, l_val = left_meta[i]
            r_lbl, r_val = right_meta[i]
            c.setFont("Helvetica-Bold", 7.5)
            c.setFillColor(INK_MID)
            c.drawString(MARGIN_X, meta_y, l_lbl)
            c.setFont("Helvetica-Bold" if i in (1, 2) else "Helvetica", 7.9)
            c.setFillColor(INK_DARK)
            c.drawString(MARGIN_X + 92, meta_y, str(l_val))

            c.setFont("Helvetica-Bold", 7.5)
            c.setFillColor(INK_MID)
            c.drawString(col_r_x, meta_y, r_lbl)
            c.setFont("Helvetica-Bold" if i in (0, 2) else "Helvetica", 7.9)
            if i == 2 and ("EXPIRED" in str(r_val).upper() or "CP-1" in str(r_val).upper()):
                c.setFillColor(CH_CRIMSON)
            else:
                c.setFillColor(INK_DARK)
            c.drawString(col_r_x + 76, meta_y, str(r_val))
            meta_y -= 11.2
        y = meta_y - 2

        # Line Item bar
        lt = _build_line_table()
        _, lh = lt.wrapOn(c, CONTENT_W, 95)
        lt.drawOn(c, MARGIN_X, y - lh)
        y = y - lh - 5

        # BLWVI Box
        needs_wvi = cfg.get("needs_winweb_update", False)
        is_new_lbl_wvi = (cfg.get("wvi_source") == "NEW_FROM_LABEL")
        wvi_header_h = 13.5
        c.saveState()
        if needs_wvi:
            c.setFillColor(RED_BG if is_new_lbl_wvi else AMBER_BG)
            c.setStrokeColor(CH_CRIMSON if is_new_lbl_wvi else AMBER_BORDER)
            c.setLineWidth(1.0)
            c.rect(MARGIN_X, y - wvi_header_h, CONTENT_W, wvi_header_h, stroke=1, fill=1)
            c.setFillColor(INK_DARK)
            c.setFont("Helvetica-Bold", 7.3)
            c.drawString(MARGIN_X + 5, y - 9.8, "Safety, Handling, or Special Instructions (BLWVI):")
            c.setFillColor(CH_CRIMSON if is_new_lbl_wvi else AMBER_TEXT)
            hdr_warn_txt = (
                "[!] NEW PROFILE (BUILT FROM LABEL) — PROVISIONAL BLWVI • RUN CP-1 & AWAIT W.A. APPROVAL"
                if is_new_lbl_wvi
                else "[!] AUTO-BUILT BLWVI — UPDATE WVI IN WINWEB (WASTE ACCEPTANCE)"
            )
            c.drawRightString(PAGE_W - MARGIN_X - 5, y - 9.8, hdr_warn_txt)
        else:
            c.setFillColor(BG_SLATE)
            c.setStrokeColor(BORDER_DARK)
            c.setLineWidth(0.85)
            c.rect(MARGIN_X, y - wvi_header_h, CONTENT_W, wvi_header_h, stroke=1, fill=1)
            c.setFillColor(INK_DARK)
            c.setFont("Helvetica-Bold", 7.3)
            c.drawString(MARGIN_X + 5, y - 9.8, "Safety, Handling, or Special Instructions (BLWVI):")
            c.setFillColor(GREEN_TEXT)
            c.setFont("Helvetica-Bold", 7.0)
            sync_hdr_lbl = (
                "VERIFIED BLWVI (SYNCED WITH WINWEB)"
                if cfg.get("wvi_source") == "SAVED_SYNCED"
                else "CURRENT BLWVI (ACTIVE PROFILE)"
            )
            c.drawRightString(PAGE_W - MARGIN_X - 5, y - 9.8, sync_hdr_lbl)
        c.restoreState()

        wvi_p = Paragraph(_safe_xml(cfg["blwvi_text"]), _p_style("wvi", 7.3, leading=9.3, color=INK_DARK))
        _, wvi_text_h = wvi_p.wrap(CONTENT_W - 10, 140)
        wvi_box_h = max(22, wvi_text_h + 7)
        c.saveState()
        c.setFillColor(colors.white)
        c.setStrokeColor(CH_CRIMSON if is_new_lbl_wvi else (AMBER_BORDER if needs_wvi else BORDER_DARK))
        c.setLineWidth(1.0 if needs_wvi else 0.85)
        c.rect(MARGIN_X, y - wvi_header_h - wvi_box_h, CONTENT_W, wvi_box_h, stroke=1, fill=1)
        c.restoreState()
        wvi_p.drawOn(c, MARGIN_X + 5, y - wvi_header_h - wvi_box_h + (wvi_box_h - wvi_text_h) / 2.0)
        y = y - wvi_header_h - wvi_box_h - 5

        # Waste Codes bar
        wc_bar_h = 14.5
        c.saveState()
        c.setFillColor(BG_TINT)
        c.setStrokeColor(BORDER_DARK)
        c.setLineWidth(0.75)
        c.rect(MARGIN_X, y - wc_bar_h, CONTENT_W, wc_bar_h, stroke=1, fill=1)
        c.setFont("Helvetica-Bold", 7.2)
        c.setFillColor(INK_MID)
        c.drawString(MARGIN_X + 5, y - 10.0, "Waste Codes:")
        c.setFont("Helvetica-Bold", 7.5)
        c.setFillColor(INK_DARK)
        c.drawString(MARGIN_X + 62, y - 10.0, cfg["waste_codes"][:56])
        c.setFont("Helvetica-Bold", 7.2)
        c.setFillColor(INK_MID)
        c.drawString(MARGIN_X + 305, y - 10.0, "LDR:")
        c.setFont("Helvetica", 7.4)
        c.setFillColor(INK_DARK)
        c.drawString(MARGIN_X + 328, y - 10.0, cfg["ldr_summary"][:52])
        c.setFont("Helvetica-Bold", 7.2)
        c.setFillColor(INK_MID)
        c.drawRightString(PAGE_W - MARGIN_X - 5, y - 10.0, f"Total Containers on Line: {len(drums_all)}")
        c.restoreState()
        return y - wc_bar_h - 4

    # 19-Column Grid configuration
    grid_hdr_labels = [
        "Drum No.", "Final\nCode", "Cont.\nSize", "Cont.\nType", "Chl\n(+/-)", "BTU",
        "CC\nInsp", "CN\n(+/-)", "Ign\n(+/-)", "Oxid\n(+/-)", "PCB\n(ppm)", "pH",
        "Rad\n(+/-)", "Sulfide\n(+/-)", "Voc", "H2O\nMix", "Weight", "UOM", "Comments"
    ]
    grid_hdr = [Paragraph(f"<b>{lbl.replace(chr(10), '<br/>')}</b>", _p_style("gh", 6.3, True, align=1, leading=7.2)) for lbl in grid_hdr_labels]
    col_w_in = [
        1.08, 0.56, 0.36, 0.36, 0.35, 0.34,
        0.38, 0.35, 0.35, 0.36, 0.40, 0.42,
        0.35, 0.44, 0.44, 0.38, 0.48, 0.35, 2.45
    ]
    scale_f = CONTENT_W / (sum(col_w_in) * inch)
    g_widths = [w * inch * scale_f for w in col_w_in]

    def build_drum_row(d):
        is_s = d.get("is_sampled", False)
        drum_lbl = f"<b>{_safe_xml(d['drum_id'])}</b>" + (
            f" <font color='#970000'><b>[{_safe_xml(d['sample_num'])}]</b></font>"
            if is_s and d.get("sample_num")
            else ""
        )
        return [
            Paragraph(drum_lbl, _p_style("gd", 6.9, leading=7.8)),
            _safe_xml(d.get("final_code", "")),
            _safe_xml(d.get("cont_size", "")),
            _safe_xml(d.get("cont_type", "")),
            _safe_xml(d.get("chl", "")),
            _safe_xml(d.get("btu", "")),
            _safe_xml(d.get("cc_insp", "")),
            _safe_xml(d.get("cn", "")),
            _safe_xml(d.get("ign", "")),
            _safe_xml(d.get("oxid", "")),
            _safe_xml(d.get("pcb", "")),
            _safe_xml(d.get("ph", "")),
            _safe_xml(d.get("rad", "")),
            _safe_xml(d.get("sulfide", "")),
            _safe_xml(d.get("voc", "")),
            _safe_xml(d.get("h2o", "")),
            _safe_xml(d.get("weight", "")),
            _safe_xml(d.get("uom", "LBS")),
            Paragraph(_safe_xml(d.get("comments", "")), _p_style("gc", 6.5, color=INK_BLUE if d.get("filled") else INK_DARK)),
        ]

    # Paginate drum rows dynamically by measured ReportLab height so stamps never collide with the table
    lt_probe = _build_line_table()
    _, lt_probe_h = lt_probe.wrapOn(c, CONTENT_W, 95)
    wvi_probe = Paragraph(_safe_xml(cfg["blwvi_text"]), _p_style("wvi", 7.3, leading=9.3, color=INK_DARK))
    _, wvi_probe_h = wvi_probe.wrap(CONTENT_W - 10, 140)
    wvi_box_est = max(22.0, wvi_probe_h + 7.0)
    y_top_est = PAGE_H - MARGIN_TOP - (135.0 + lt_probe_h + wvi_box_est)
    avail_cont_h = max(160.0, y_top_est - (MARGIN_BOT + 18.0))
    avail_last_h = max(110.0, y_top_est - (stamp_y + stamp_h + 12.0))

    def _measure_rows_h(slice_drums):
        probe_rows = [grid_hdr] + [build_drum_row(d) for d in slice_drums]
        probe_tbl = Table(probe_rows, colWidths=g_widths)
        probe_tbl.setStyle(TableStyle([
            ("FONTSIZE", (1, 1), (17, -1), 7.0),
            ("TOPPADDING", (0, 0), (-1, 0), 2.8),
            ("BOTTOMPADDING", (0, 0), (-1, 0), 2.8),
            ("TOPPADDING", (0, 1), (-1, -1), 3.0),
            ("BOTTOMPADDING", (0, 1), (-1, -1), 3.0),
            ("LEFTPADDING", (0, 0), (-1, -1), 2.3),
            ("RIGHTPADDING", (0, 0), (-1, -1), 2.3),
        ]))
        _, mh = probe_tbl.wrapOn(c, CONTENT_W, PAGE_H)
        return mh

    chunks = []
    idx = 0
    total_d = len(drums_all)
    if total_d == 0:
        chunks.append([])
    else:
        while idx < total_d:
            rem_slice = drums_all[idx:]
            if _measure_rows_h(rem_slice) <= avail_last_h:
                chunks.append(rem_slice)
                idx = total_d
            else:
                take = 1
                while idx + take < total_d and _measure_rows_h(drums_all[idx:idx + take + 1]) <= avail_cont_h:
                    take += 1
                # If taking all remaining drums wouldn't leave stamp room, keep trailing rows with stamps on final page
                if idx + take == total_d and take > 1:
                    take = max(1, take - min(take - 1, 6))
                chunks.append(drums_all[idx:idx + take])
                idx += take

    num_subpages = len(chunks)
    for sub_i, drum_chunk in enumerate(chunks, start=1):
        is_last_sub = (sub_i == num_subpages)
        cont_tag = f"Sheet {sub_i} of {num_subpages}" if num_subpages > 1 else ""
        y = draw_top_sections(cont_tag=cont_tag)

        grid_rows = [grid_hdr]
        sampled_row_idxs = []
        filled_row_idxs = []
        plant_wt_row_idxs = []
        for r_i, d in enumerate(drum_chunk, start=1):
            if d.get("is_sampled"):
                sampled_row_idxs.append(r_i)
            if d.get("filled"):
                filled_row_idxs.append(r_i)
            if d.get("weight_is_plant"):
                plant_wt_row_idxs.append(r_i)
            grid_rows.append(build_drum_row(d))

        gt = Table(grid_rows, colWidths=g_widths)
        gt_style = [
            ("BACKGROUND", (0, 0), (-1, 0), BG_SLATE),
            ("GRID", (0, 0), (-1, -1), 0.65, BORDER_DARK),
            ("ALIGN", (1, 1), (17, -1), "CENTER"),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("FONTNAME", (1, 1), (17, -1), "Helvetica-Bold"),
            ("FONTSIZE", (1, 1), (17, -1), 7.0),
            ("TEXTCOLOR", (1, 1), (17, -1), INK_DARK),
            ("TOPPADDING", (0, 0), (-1, 0), 2.8),
            ("BOTTOMPADDING", (0, 0), (-1, 0), 2.8),
            ("TOPPADDING", (0, 1), (-1, -1), 3.0),
            ("BOTTOMPADDING", (0, 1), (-1, -1), 3.0),
            ("LEFTPADDING", (0, 0), (-1, -1), 2.3),
            ("RIGHTPADDING", (0, 0), (-1, -1), 2.3),
        ]
        for r_i in sampled_row_idxs:
            gt_style.append(("BACKGROUND", (0, r_i), (-1, r_i), SAMPLED_ROW_BG))
        for r_i in filled_row_idxs:
            gt_style.append(("TEXTCOLOR", (1, r_i), (1, r_i), INK_BLUE))
            gt_style.append(("TEXTCOLOR", (4, r_i), (15, r_i), INK_BLUE))
        for r_i in plant_wt_row_idxs:
            gt_style.append(("TEXTCOLOR", (16, r_i), (16, r_i), INK_BLUE))
        gt.setStyle(TableStyle(gt_style))
        _, gh = gt.wrapOn(c, CONTENT_W, 420)
        gt.drawOn(c, MARGIN_X, y - gh)

        # Draw Smart Stamps on the final sub-page of this manifest line
        if is_last_sub:
            # Guard: if very long BLWVI + many rows pushed table into stamp zone, spill stamp cleanly onto next page
            if (y - gh) < (stamp_y + stamp_h + 6):
                _draw_footer(
                    c,
                    gen_at,
                    cfg["load_num"],
                    f"Report {report_idx} of {total_reports} (Cont.)",
                    cfg.get("footer_note", ""),
                )
                c.showPage()
                y = draw_top_sections(cont_tag="Stamps & Sign-Off")

            if stamp_mode == "CP1_BOTH":
                gap = 18
                left_w = CONTENT_W * 0.465
                right_w = CONTENT_W - left_w - gap
                _draw_coc_stamp(c, MARGIN_X, stamp_y, left_w, stamp_h, cfg.get("coc_data", {}))
                _draw_cp1_stamp(c, MARGIN_X + left_w + gap, stamp_y, right_w, stamp_h, cfg.get("cp1_data", {}))
            elif stamp_mode == "COC_ONLY":
                left_w = CONTENT_W * 0.49
                _draw_coc_stamp(c, MARGIN_X, stamp_y, left_w, stamp_h, cfg.get("coc_data", {}))
                rx = MARGIN_X + left_w + 18
                rw = CONTENT_W - left_w - 18
                c.saveState()
                c.setFillColor(BG_TINT)
                c.setStrokeColor(BORDER_LIGHT)
                c.setLineWidth(0.9)
                c.roundRect(rx, stamp_y, rw, stamp_h, 4, stroke=1, fill=1)
                c.setFillColor(INK_DARK)
                c.setFont("Helvetica-Bold", 7.8)
                c.drawString(rx + 10, stamp_y + stamp_h - 18, "STANDARD FINGERPRINT / VOC — NO CP-1 LAB STAMP REQUIRED")
                c.setFont("Helvetica", 7.2)
                c.setFillColor(INK_MID)
                c.drawString(rx + 10, stamp_y + stamp_h - 33, "• Sampled container(s) highlighted in blue above.")
                c.drawString(rx + 10, stamp_y + stamp_h - 46, "• Record screening values above or enter in Chemist Bench Grid.")
                c.drawString(rx + 10, stamp_y + stamp_h - 59, "• Reprint anytime from STU Pipeline or Drum Lab Queue to auto-fill Lab & VPI.")
                c.setStrokeColor(BORDER_LIGHT)
                c.line(rx + 10, stamp_y + 44, rx + rw - 10, stamp_y + 44)
                c.setFont("Helvetica-Bold", 7.3)
                c.setFillColor(INK_DARK)
                c.drawString(rx + 10, stamp_y + 30, "Receiving Tech / Final Coding Notes:")
                c.setStrokeColor(INK_MUTED)
                c.line(rx + 10, stamp_y + 14, rx + rw - 10, stamp_y + 14)
                c.restoreState()
            elif stamp_mode == "NONE_ASBESTOS":
                box_h = 62
                c.saveState()
                c.setFillColor(colors.HexColor("#FFF7ED"))
                c.setStrokeColor(colors.HexColor("#9A3412"))
                c.setLineWidth(1.6)
                c.roundRect(MARGIN_X, stamp_y + 6, CONTENT_W, box_h, 4, stroke=1, fill=1)
                c.setFillColor(colors.HexColor("#7C2D12"))
                c.setFont("Helvetica-Bold", 9.6)
                c.drawString(MARGIN_X + 12, stamp_y + 48, "ASBESTOS (CNIA) — DO NOT OPEN / DO NOT SAMPLE (VISUAL INSPECTION ONLY)")
                c.setFont("Helvetica", 7.8)
                c.setFillColor(INK_DARK)
                c.drawString(
                    MARGIN_X + 12,
                    stamp_y + 33,
                    "Verify containers are intact, properly labeled, double-bagged & wet per BLWVI. No Chain of Custody or Lab Stamp required.",
                )
                c.setFont("Helvetica-Bold", 7.9)
                c.drawString(
                    MARGIN_X + 12,
                    stamp_y + 15,
                    f"Visual Inspection Verified By: _______________________________     Date: _________________     Containers Verified: ________ / {len(drums_all)}",
                )
                c.restoreState()
            elif stamp_mode == "NONE_D80L":
                box_h = 62
                c.saveState()
                c.setFillColor(BG_SLATE)
                c.setStrokeColor(SLATE_DARK)
                c.setLineWidth(1.5)
                c.roundRect(MARGIN_X, stamp_y + 6, CONTENT_W, box_h, 4, stroke=1, fill=1)
                c.setFillColor(INK_DARK)
                c.setFont("Helvetica-Bold", 9.6)
                c.drawString(MARGIN_X + 12, stamp_y + 48, "D80L — VISUAL INSPECTION ONLY (NO PHYSICAL SAMPLE REQUIRED)")
                c.setFont("Helvetica", 7.8)
                c.setFillColor(INK_MID)
                c.drawString(
                    MARGIN_X + 12,
                    stamp_y + 33,
                    "Verify container integrity, count, and label agreement with manifest and profile. No Chain of Custody or Lab Stamp required.",
                )
                c.setFont("Helvetica-Bold", 7.9)
                c.setFillColor(INK_DARK)
                c.drawString(
                    MARGIN_X + 12,
                    stamp_y + 15,
                    f"Visual Inspection Verified By: _______________________________     Date: _________________     Containers Verified: ________ / {len(drums_all)}",
                )
                c.restoreState()
            else:
                box_h = 56
                c.saveState()
                c.setFillColor(BG_TINT)
                c.setStrokeColor(BORDER_DARK)
                c.setLineWidth(1.2)
                c.roundRect(MARGIN_X, stamp_y + 6, CONTENT_W, box_h, 4, stroke=1, fill=1)
                c.setFillColor(INK_DARK)
                c.setFont("Helvetica-Bold", 9.0)
                c.drawString(MARGIN_X + 12, stamp_y + 42, "VISUAL INSPECTION ONLY — NO SAMPLE SELECTED ON THIS MANIFEST LINE")
                c.setFont("Helvetica-Bold", 7.9)
                c.drawString(
                    MARGIN_X + 12,
                    stamp_y + 18,
                    f"Verified By: _______________________________     Date: _________________     Containers Verified: ________ / {len(drums_all)}",
                )
                c.restoreState()

        page_tag = (
            f"Report {report_idx} of {total_reports} (Sheet {sub_i}/{num_subpages})"
            if num_subpages > 1
            else f"Report {report_idx} of {total_reports}"
        )
        _draw_footer(c, gen_at, cfg["load_num"], page_tag, cfg.get("footer_note", ""))
        c.showPage()


def generate_receiving_reports_pdf(output_buffer, load_data):
    """Render the full Landscape Letter Waste Receiving Reports PDF into `output_buffer`."""
    logo_path = _resolve_logo_path()
    c = canvas.Canvas(output_buffer, pagesize=landscape(letter))
    job_id = load_data.get("job_id", "LOAD")
    c.setTitle(f"Drum Waste Receiving Reports — {job_id}")

    # Page 1 (and cover continuation if needed)
    _draw_cover_pages(c, logo_path, load_data)

    # Pages 2..N: Known BL profile manifest reports
    reports = load_data.get("report_pages") or []
    total_r = len(reports)
    for idx, cfg in enumerate(reports, start=1):
        _draw_manifest_report(c, logo_path, load_data["generated_at"], cfg, idx, total_r)

    c.save()
    return output_buffer
