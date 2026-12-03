"""Domain services for 68BL Safety Portal: Cal/OSHA & OSHA HazCom SDS Library & 30-Year Archive."""

from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import re
from datetime import date, datetime
from typing import Any

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from pypdf import PdfReader

import shared_state

logging.getLogger("pypdf").setLevel(logging.ERROR)

DEFAULT_I_DRIVE_MSDS_ROOT = r"I:\Buttonwillow\MSDS_CHEM_INVENTORY"
HAZCOM_EXCEL_FILENAME = "BL HazCom MSDS Chemical Inventory LABORATORY_SITE.xlsx"
SUPPORTED_DOC_EXTENSIONS = {".pdf", ".doc", ".docx", ".htm", ".html", ".jpg", ".jpeg", ".png"}
RETENTION_YEARS = 30
OUTDATED_AGE_YEARS = 10

_MONTH_MAP = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}


def get_sds_local_dir() -> str:
    """Return local SDS vault folder (env-overridable for isolated tests)."""
    env_dir = os.environ.get("SAFETY_SDS_LOCAL_DIR")
    if env_dir:
        return os.path.abspath(env_dir)
    return os.path.abspath(os.path.join(shared_state.APP_DIR, "uploads", "sds_library"))


def get_sds_mirror_dir() -> str | None:
    """Return mirrored I:\\ SDS vault folder, disabled automatically in TESTING unless overridden."""
    env_dir = os.environ.get("SAFETY_SDS_MIRROR_DIR")
    if env_dir is not None:
        cleaned = env_dir.strip()
        return os.path.abspath(cleaned) if cleaned else None
    if os.environ.get("TESTING", "").strip().lower() == "true":
        return None
    i_uploads = getattr(shared_state, "I_DRIVE_UPLOADS_DIR", None)
    if not i_uploads:
        uploads_dir = getattr(shared_state, "UPLOADS_DIR", None)
        if uploads_dir and os.path.isabs(uploads_dir) and not _is_safe_subpath(shared_state.APP_DIR, uploads_dir):
            i_uploads = uploads_dir
    if not i_uploads:
        return None
    return os.path.abspath(os.path.join(i_uploads, "sds_library"))


def get_i_drive_msds_root() -> str:
    """Return read-only legacy I:\\MSDS_CHEM_INVENTORY root (never mutated by the app)."""
    env_root = os.environ.get("SAFETY_I_DRIVE_MSDS_ROOT")
    if env_root:
        return os.path.abspath(env_root)
    return DEFAULT_I_DRIVE_MSDS_ROOT


def _sanitize_filename(filename: str) -> str:
    base = os.path.basename((filename or "").strip()) or "sds_document.pdf"
    stem, ext = os.path.splitext(base)
    clean_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._") or "sds_document"
    clean_ext = re.sub(r"[^A-Za-z0-9.]", "", ext.lower()) or ".pdf"
    if not clean_ext.startswith("."):
        clean_ext = f".{clean_ext}"
    return f"{clean_stem[:96]}{clean_ext}"


def _is_safe_subpath(root_dir: str, target_path: str) -> bool:
    try:
        root_abs = os.path.abspath(root_dir)
        target_abs = os.path.abspath(target_path)
        return os.path.commonpath([root_abs, target_abs]) == root_abs
    except ValueError:
        return False


def _validate_rel_token(rel_path: str) -> str | None:
    raw = (rel_path or "").strip()
    if not raw or raw.startswith(("/", "\\")) or ":" in raw:
        return None
    norm = os.path.normpath(raw)
    if norm in (".", "..") or norm.startswith("..") or os.path.isabs(norm):
        return None
    return norm


def resolve_sds_document_path(stored_rel_path: str, source_legacy_path: str = "") -> str | None:
    """Safely resolve a stored SDS document path across local vault, mirror vault, and read-only I:\\ root."""
    rel = _validate_rel_token(stored_rel_path)
    if rel:
        for base_dir in (get_sds_local_dir(), get_sds_mirror_dir()):
            if not base_dir:
                continue
            candidate = os.path.abspath(os.path.join(base_dir, rel))
            if _is_safe_subpath(base_dir, candidate) and os.path.isfile(candidate):
                return candidate

    legacy_raw = (source_legacy_path or "").strip()
    if legacy_raw:
        legacy_root = get_i_drive_msds_root()
        legacy_abs = os.path.abspath(legacy_raw)
        if _is_safe_subpath(legacy_root, legacy_abs) and os.path.isfile(legacy_abs):
            return legacy_abs
    return None


def _store_sds_bytes(filename: str, raw_bytes: bytes) -> tuple[str, str, list[str]]:
    """Persist bytes into local SDS vault and mirror drive without overwriting historical paths."""
    clean_name = _sanitize_filename(filename)
    sha256_hash = hashlib.sha256(raw_bytes).hexdigest()
    rel_name = f"{sha256_hash[:12]}_{clean_name}"

    local_dir = get_sds_local_dir()
    os.makedirs(local_dir, exist_ok=True)
    local_target = os.path.abspath(os.path.join(local_dir, rel_name))
    if not _is_safe_subpath(local_dir, local_target):
        raise ValueError("Unsafe SDS storage target path.")
    if not os.path.exists(local_target):
        with open(local_target, "wb") as f:
            f.write(raw_bytes)

    warnings: list[str] = []
    mirror_dir = get_sds_mirror_dir()
    if mirror_dir:
        try:
            parent_drive = os.path.splitdrive(mirror_dir)[0]
            if not parent_drive or os.path.exists(parent_drive + os.sep):
                os.makedirs(mirror_dir, exist_ok=True)
                mirror_target = os.path.abspath(os.path.join(mirror_dir, rel_name))
                if _is_safe_subpath(mirror_dir, mirror_target) and not os.path.exists(mirror_target):
                    with open(mirror_target, "wb") as mf:
                        mf.write(raw_bytes)
        except OSError as exc:
            warnings.append(f"Mirror write skipped: {exc}")

    return rel_name, sha256_hash, warnings


def _add_years_iso(date_val: str | date | None, years: int = RETENTION_YEARS) -> str:
    """Add years to an ISO date string cleanly (handles Feb 29 -> Feb 28)."""
    parsed = _parse_flexible_date(date_val) if not isinstance(date_val, date) else date_val
    if not parsed:
        parsed = date.today()
    target_year = parsed.year + years
    try:
        return parsed.replace(year=target_year).isoformat()
    except ValueError:
        return parsed.replace(year=target_year, day=28).isoformat()


def _try_build_valid_date(year_raw: int | str, month: int, day: int) -> date | None:
    """Construct a date if valid, expanding 2-digit years safely."""
    yr = int(year_raw)
    if yr < 100:
        yr += 2000 if yr < 70 else 1900
    if not (1990 <= yr <= 2100):
        return None
    try:
        return date(yr, int(month), int(day))
    except ValueError:
        return None


def _parse_flexible_date(raw: Any) -> date | None:
    """Parse ISO, US slashes/dashes, EU/Sigma dotted DD.MM.YYYY, named months, or Fisher tokens."""
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw

    text = str(raw).strip()
    if not text:
        return None

    m_iso = re.search(r"\b((?:19|20)\d{2})[./-](\d{1,2})[./-](\d{1,2})\b", text)
    if m_iso:
        parsed = _try_build_valid_date(m_iso.group(1), int(m_iso.group(2)), int(m_iso.group(3)))
        if parsed:
            return parsed

    m_dot = re.search(r"\b(\d{1,2})\.(\d{1,2})\.(\d{2,4})\b", text)
    if m_dot:
        a, b, yr_s = int(m_dot.group(1)), int(m_dot.group(2)), m_dot.group(3)
        # Dotted vendor dates (e.g. Merck/Sigma-Aldrich 25.08.2026) are DMY first, MDY fallback
        parsed = _try_build_valid_date(yr_s, b, a) or _try_build_valid_date(yr_s, a, b)
        if parsed:
            return parsed

    m_us = re.search(r"\b(\d{1,2})[/-](\d{1,2})[/-](\d{2,4})\b", text)
    if m_us:
        a, b, yr_s = int(m_us.group(1)), int(m_us.group(2)), m_us.group(3)
        # Slashed/dashed numeric dates are MDY first (e.g. 5/21/2015), DMY fallback
        parsed = _try_build_valid_date(yr_s, a, b) or _try_build_valid_date(yr_s, b, a)
        if parsed:
            return parsed

    m_named = re.search(
        r"\b(\d{1,2})[-/\s]+([A-Za-z]{3,9})[-/\s,]+(\d{2,4})\b",
        text,
    )
    if m_named:
        mon_i = _MONTH_MAP.get(m_named.group(2).lower())
        if mon_i:
            parsed = _try_build_valid_date(m_named.group(3), mon_i, int(m_named.group(1)))
            if parsed:
                return parsed

    m_us_named = re.search(
        r"\b([A-Za-z]{3,9})\s+(\d{1,2}),?\s+(\d{4})\b",
        text,
    )
    if m_us_named:
        mon_i = _MONTH_MAP.get(m_us_named.group(1).lower())
        if mon_i:
            parsed = _try_build_valid_date(m_us_named.group(3), mon_i, int(m_us_named.group(2)))
            if parsed:
                return parsed

    m_fsh_iso = re.search(r"_(20\d{2})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])_", text)
    if m_fsh_iso:
        parsed = _try_build_valid_date(m_fsh_iso.group(1), int(m_fsh_iso.group(2)), int(m_fsh_iso.group(3)))
        if parsed:
            return parsed

    m_aghs = re.search(r"MTR_[A-Z]+_EN_(\d{2})(\d{2})(\d{2})_", text)
    if m_aghs:
        parsed = _try_build_valid_date(2000 + int(m_aghs.group(3)), int(m_aghs.group(2)), int(m_aghs.group(1)))
        if parsed:
            return parsed

    return None


def extract_sds_pdf_metadata(file_bytes: bytes, filename: str = "") -> dict[str, Any]:
    """Extract SDS revision date, CAS numbers, signal word, and GHS format using pypdf."""
    meta: dict[str, Any] = {
        "page_count": 0,
        "sds_revision_date": "",
        "signal_word": "",
        "cas_number": "",
        "is_ghs_16_section": 0,
        "document_type": "SDS",
        "hazards_summary": "",
        "product_name": "",
        "manufacturer": "",
    }

    extracted_pages: list[str] = []
    if file_bytes[:5] == b"%PDF-" or (filename or "").lower().endswith(".pdf"):
        try:
            reader = PdfReader(io.BytesIO(file_bytes))
            n_pages = len(reader.pages)
            meta["page_count"] = n_pages
            page_indices = list(range(min(3, n_pages)))
            for idx in range(max(3, n_pages - 2), n_pages):
                page_indices.append(idx)
            for idx in page_indices:
                extracted_pages.append(reader.pages[idx].extract_text() or "")
        except Exception:
            pass

    full_text = "\n".join(extracted_pages)
    # Collapse spurious mid-token spaces inserted inside digits in some vendor PDFs (e.g. "0 5/18/2026")
    normalized_text = re.sub(r"(?<=\d)\s+(?=\d)", "", full_text)
    upper_text = full_text.upper()

    is_article_doc = any(
        marker in upper_text
        for marker in (
            "PRODUCT SAFETY INFORMATION SHEET",
            "REGULATED AS AN ARTICLE",
            "SDS NOT REQUIRED",
            "NO SAFETY DATA SHEET REQUIRED",
            "DRÄGER-TUBE",
            "DRAEGER-TUBE",
        )
    )
    has_legacy_msds_header = (
        "MATERIAL SAFETY DATA SHEET" in upper_text
        and "REVISION" not in upper_text
        and "SECTION 1." not in upper_text
    ) or (
        "MATERIAL SAFETY DATA SHEET" in upper_text
        and "OSHA HAZARD COMMUNICATION STANDARD (29 CFR 1910.1200)" not in upper_text
        and "HCS" not in upper_text
        and "GHS" not in upper_text
    )

    ghs_markers = sum(
        1
        for kw in (
            "SAFETY DATA SHEET",
            "HAZARD(S) IDENTIFICATION",
            "HAZARDS IDENTIFICATION",
            "COMPOSITION/INFORMATION ON INGREDIENTS",
            "FIRST-AID MEASURES",
            "ACCIDENTAL RELEASE MEASURES",
            "29 CFR 1910.1200",
            "GHS",
            "SIGNAL WORD",
        )
        if kw in upper_text
    )
    is_ghs = 1 if (ghs_markers >= 2 and not has_legacy_msds_header and not is_article_doc) else 0

    # Parse revision date in strict priority order so Revision Date always beats Creation/Issue Date
    rev_date: date | None = None
    date_patterns = [
        r"(?:Last\s+Revision\s*Date|Revision\s*Date|Revised\s*Date|Rev\.?\s*Date|Date\s+of\s+revision)\s*[:#\-\s\n]{1,20}([A-Za-z0-9,./\-\s]{6,28})",
        r"(?:Revision|Revised)\s*[:#\-\s]{1,10}([A-Za-z0-9,./\-\s]{6,26})",
        r"(?:Version\s*Date|Effective\s*Date|Date\s+of\s+issue|Issuing\s*Date|Issue\s*Date|Created\s*On|Creation\s*Date)\s*[:#\-\s\n]{1,20}([A-Za-z0-9,./\-\s]{6,26})",
        r"(?:Date\s+Printed|Print\s*Date|Prepared(?:\s*Date)?)\s*[:#\-\s]{0,10}([A-Za-z0-9,./\-\s]{6,24})",
    ]
    for pat in date_patterns:
        for match in re.finditer(pat, normalized_text, flags=re.IGNORECASE):
            cand = _parse_flexible_date(match.group(1))
            if cand and 1995 <= cand.year <= 2035:
                rev_date = cand
                break
        if rev_date:
            break

    if not rev_date:
        rev_date = _parse_flexible_date(filename)

    if rev_date:
        meta["sds_revision_date"] = rev_date.isoformat()

    if is_article_doc:
        meta["document_type"] = "ARTICLE_INFO"
        meta["is_ghs_16_section"] = 0
    elif has_legacy_msds_header or (rev_date and rev_date.year < 2015 and ghs_markers < 3):
        meta["document_type"] = "LEGACY_MSDS"
        meta["is_ghs_16_section"] = 0
    else:
        meta["document_type"] = "SDS"
        meta["is_ghs_16_section"] = is_ghs or (1 if rev_date and rev_date.year >= 2015 else 0)

    # Parse Signal Word specifically around Signal Word label or Section 2
    sig_match = re.search(
        r"Signal\s*Word\s*[:\-\s\n]{1,20}(Danger|Warning|None|No\s+signal\s+word)",
        full_text,
        flags=re.IGNORECASE,
    )
    if sig_match:
        sw = sig_match.group(1).strip().upper()
        meta["signal_word"] = "NONE" if "NO " in sw or sw == "NONE" else sw
    elif "DANGER" in upper_text and "HAZARD" in upper_text:
        meta["signal_word"] = "DANGER"
    elif "WARNING" in upper_text and "HAZARD" in upper_text:
        meta["signal_word"] = "WARNING"

    # Parse CAS numbers cleanly (filter water 7732-18-5 only if active solute CAS also found)
    raw_cas = re.findall(r"\b(\d{2,7}-\d{2}-\d)\b", full_text)
    seen_cas: list[str] = []
    for c in raw_cas:
        if c not in seen_cas:
            seen_cas.append(c)
    non_water = [c for c in seen_cas if c != "7732-18-5"]
    final_cas = non_water[:3] if non_water else seen_cas[:2]
    if final_cas:
        meta["cas_number"] = ", ".join(final_cas)

    # Extract concise H-statements if present in Section 2
    h_codes = []
    for hm in re.finditer(r"\b(H[234]\d{2}(?:\s*\+\s*H[234]\d{2})?)\b", full_text):
        code = re.sub(r"\s+", "", hm.group(1))
        if code not in h_codes:
            h_codes.append(code)
    if h_codes:
        meta["hazards_summary"] = f"GHS Hazard Codes: {', '.join(h_codes[:6])}"

    return meta


def _vendor_lookup_url(chemical_name: str, catalog_number: str = "", manufacturer: str = "") -> str:
    """Return official vendor portal or clean search URL without scraping credentials."""
    mfg_l = (manufacturer or "").lower()
    cat = (catalog_number or "").strip()
    if "ricca" in mfg_l and cat:
        clean_num = re.sub(r"[^A-Za-z0-9]", "", cat.split("-")[0])
        return f"https://www.riccachemical.com/products/{clean_num}"
    if ("fisher" in mfg_l or "acros" in mfg_l or "thermo" in mfg_l) and cat:
        return f"https://www.fishersci.com/us/en/catalog/search/sdshome.html?searchKey={cat}"
    if "swagelok" in mfg_l or "snoop" in chemical_name.lower():
        return "https://www.swagelok.com/en/catalog/Product/Detail?part=MS-SNOOP-8OZ"
    if "draeger" in mfg_l or "dräger" in mfg_l or "tube" in catalog_number.lower():
        return "https://www.draeger.com/en_us/Safety/Support/Safety-Data-Sheets"
    if "chevron" in mfg_l:
        return "https://cglapps.chevron.com/sdspds/HomePage.aspx"
    if "basf" in mfg_l:
        return "https://worldaccount.basf.com/wa/NAFTA/Catalog/Chemicals/info/BASF/PRD/30042379"
    if "lhoist" in mfg_l or "lkd" in chemical_name.lower():
        return "https://www.lhoist.com/us_en/safety-data-sheets"
    query = "+".join(re.findall(r"[A-Za-z0-9]+", f"{chemical_name} {cat} {manufacturer} SDS PDF"))
    return f"https://www.google.com/search?q={query}"


# Active hazardous chemicals, calibration gases, buffers, and treatment reagents
# from 68BL_INVENTORY_WORKBOOK_10-2026_(LAB-TR_UPDATED).xlsx (excluding PPE/cups/jars/hardware).
SEED_ACTIVE_CHEMICALS: list[dict[str, Any]] = [
    # --- LAB CHEMICALS (rows 23-38) ---
    {
        "chemical_name": "Sulfuric Acid, Concentrated (2.5 L)",
        "product_code": "H2SO4-2.5L",
        "catalog_number": "AC424520025",
        "cas_number": "7664-93-9",
        "manufacturer": "Thermo Scientific / Acros Organics",
        "department": "LAB",
        "location_detail": "GEN LAB (Daily)",
        "qty_on_hand": "3",
        "uom": "EA",
        "signal_word": "DANGER",
        "nfpa_h": 3, "nfpa_f": 0, "nfpa_r": 2, "nfpa_other": "W",
        "hazards_summary": "H290, H314, H318 — Strong oxidizer/corrosive mineral acid; severe skin burns and eye damage.",
        "is_article": 0,
        "first_used_date": "2018-01-01",
    },
    {
        "chemical_name": "Hydrochloric Acid, Concentrated (2.5 L)",
        "product_code": "HCL-2.5L",
        "catalog_number": "AC423790025",
        "cas_number": "7647-01-0",
        "manufacturer": "Thermo Scientific / Acros Organics",
        "department": "LAB",
        "location_detail": "A LAB (Weekly)",
        "qty_on_hand": "0",
        "uom": "EA",
        "signal_word": "DANGER",
        "nfpa_h": 3, "nfpa_f": 0, "nfpa_r": 1, "nfpa_other": "",
        "hazards_summary": "H290, H314, H318, H335 — Corrosive to metals and skin; respiratory tract irritant.",
        "is_article": 0,
        "first_used_date": "2013-07-09",
    },
    {
        "chemical_name": "Sulfuric Acid 0.0100 N Standard Solution (10 L)",
        "product_code": "H2SO4-0.01N",
        "catalog_number": "819625",
        "cas_number": "7664-93-9",
        "manufacturer": "Ricca Chemical",
        "department": "LAB",
        "location_detail": "A LAB (Monthly)",
        "qty_on_hand": "1",
        "uom": "EA",
        "signal_word": "NONE",
        "nfpa_h": 1, "nfpa_f": 0, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "Dilute aqueous titration solution (<0.1% Sulfuric Acid); mild eye/skin irritation.",
        "is_article": 0,
        "first_used_date": "2020-01-01",
    },
    {
        "chemical_name": "Sodium Sulfide Nonahydrate (25 g Bottle)",
        "product_code": "NA2S-9H2O",
        "catalog_number": "AC424420250",
        "cas_number": "1313-84-4",
        "manufacturer": "Thermo Scientific / Acros Organics",
        "department": "LAB",
        "location_detail": "GEN LAB (Daily)",
        "qty_on_hand": "1",
        "uom": "EA",
        "signal_word": "DANGER",
        "nfpa_h": 3, "nfpa_f": 1, "nfpa_r": 1, "nfpa_other": "",
        "hazards_summary": "H301, H314, H400 — Toxic if swallowed, causes severe skin burns, releases toxic H2S gas with acids.",
        "is_article": 0,
        "first_used_date": "2018-01-01",
    },
    {
        "chemical_name": "Sodium Hypochlorite, 5% Solution (500 mL)",
        "product_code": "NAOCL-5PCT",
        "catalog_number": "18613676",
        "cas_number": "7681-52-9",
        "manufacturer": "Thermo Fisher / Ricca Chemical",
        "department": "LAB",
        "location_detail": "GEN LAB (Daily)",
        "qty_on_hand": "1",
        "uom": "EA",
        "signal_word": "DANGER",
        "nfpa_h": 2, "nfpa_f": 0, "nfpa_r": 1, "nfpa_other": "OX",
        "hazards_summary": "H314, H318, H400 — Corrosive oxidizer; releases toxic chlorine gas upon contact with acids.",
        "is_article": 0,
        "first_used_date": "2018-01-01",
    },
    {
        "chemical_name": "Cyanide Standard, 1000 ppm (120 mL)",
        "product_code": "CN-STD-1000",
        "catalog_number": "25434",
        "cas_number": "143-33-9",
        "manufacturer": "Ricca Chemical",
        "department": "LAB",
        "location_detail": "GEN LAB (Daily)",
        "qty_on_hand": "1",
        "uom": "EA",
        "signal_word": "WARNING",
        "nfpa_h": 2, "nfpa_f": 0, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "H315, H319, H401 — Dilute alkaline sodium cyanide calibration standard; avoid contact with acids.",
        "is_article": 0,
        "first_used_date": "2018-01-01",
    },
    {
        "chemical_name": "Hexavalent Chromium AA Standard, 1000 ppm (100 mL)",
        "product_code": "CR6-STD-1000",
        "catalog_number": "ACR61KW100",
        "cas_number": "7789-00-6",
        "manufacturer": "Ricca / Thermo Fisher",
        "department": "LAB",
        "location_detail": "A LAB (Monthly)",
        "qty_on_hand": "1",
        "uom": "EA",
        "signal_word": "DANGER",
        "nfpa_h": 2, "nfpa_f": 0, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "H340, H350, H360, H317 — Aqueous Potassium Chromate standard; carcinogen/mutagen.",
        "is_article": 0,
        "first_used_date": "2020-01-01",
    },
    {
        "chemical_name": "p-Xylene, 99% Pure (500 mL)",
        "product_code": "PXYLENE-500",
        "catalog_number": "AC158775000",
        "cas_number": "106-42-3",
        "manufacturer": "Thermo Scientific / Acros Organics",
        "department": "LAB",
        "location_detail": "GEN LAB (Daily)",
        "qty_on_hand": "2",
        "uom": "EA",
        "signal_word": "DANGER",
        "nfpa_h": 2, "nfpa_f": 3, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "H226, H304, H312, H315, H332 — Flammable liquid and vapor; fatal if swallowed and enters airways.",
        "is_article": 0,
        "first_used_date": "2018-01-01",
    },
    {
        "chemical_name": "Ferric Chloride Hexahydrate (500 g)",
        "product_code": "FECL3-500G",
        "catalog_number": "I88100",
        "cas_number": "10025-77-1",
        "manufacturer": "Fisher Chemical",
        "department": "LAB",
        "location_detail": "A LAB (Daily)",
        "qty_on_hand": "1",
        "uom": "EA",
        "signal_word": "DANGER",
        "nfpa_h": 3, "nfpa_f": 0, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "H290, H302, H315, H318 — Corrosive to metals; causes serious eye damage and skin irritation.",
        "is_article": 0,
        "first_used_date": "2018-01-01",
    },
    {
        "chemical_name": "Ferrous Sulfate Heptahydrate (500 g)",
        "product_code": "FESO4-500G",
        "catalog_number": "I146500",
        "cas_number": "7782-63-0",
        "manufacturer": "Fisher Chemical",
        "department": "LAB",
        "location_detail": "A LAB (Daily)",
        "qty_on_hand": "1",
        "uom": "EA",
        "signal_word": "WARNING",
        "nfpa_h": 2, "nfpa_f": 0, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "H302, H315, H319 — Harmful if swallowed; causes skin and serious eye irritation.",
        "is_article": 0,
        "first_used_date": "2018-01-01",
    },
    {
        "chemical_name": "Sodium Thiosulfate 0.0250 N Solution (1 L)",
        "product_code": "NA2S2O3-1L",
        "catalog_number": "790032",
        "cas_number": "7772-98-7",
        "manufacturer": "Ricca Chemical",
        "department": "LAB",
        "location_detail": "A LAB (Weekly)",
        "qty_on_hand": "0",
        "uom": "EA",
        "signal_word": "NONE",
        "nfpa_h": 0, "nfpa_f": 0, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "Aqueous iodometric titrant (<1% Sodium Thiosulfate); low hazard laboratory reagent.",
        "is_article": 0,
        "first_used_date": "2018-01-01",
    },
    {
        "chemical_name": "Starch Indicator, 1% Aqueous (500 mL)",
        "product_code": "STARCH-1PCT",
        "catalog_number": "805016",
        "cas_number": "9005-25-8",
        "manufacturer": "Ricca Chemical",
        "department": "LAB",
        "location_detail": "A LAB (Weekly)",
        "qty_on_hand": "1",
        "uom": "EA",
        "signal_word": "NONE",
        "nfpa_h": 0, "nfpa_f": 0, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "Non-hazardous aqueous iodometric indicator solution (preservative salicylic acid <0.3%).",
        "is_article": 0,
        "first_used_date": "2013-07-25",
    },
    {
        "chemical_name": "Iodine Solution 0.0250 N (500 mL)",
        "product_code": "I2-0.025N",
        "catalog_number": "397516",
        "cas_number": "7553-56-2",
        "manufacturer": "Ricca Chemical",
        "department": "LAB",
        "location_detail": "A LAB (Weekly)",
        "qty_on_hand": "1",
        "uom": "EA",
        "signal_word": "WARNING",
        "nfpa_h": 1, "nfpa_f": 0, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "H315, H319, H373 — Aqueous Potassium Iodide / Iodine volumetric standard; thyroid STOT-RE.",
        "is_article": 0,
        "first_used_date": "2018-01-01",
    },
    {
        "chemical_name": "Acetone, Certified ACS (1 L)",
        "product_code": "ACETONE-1L",
        "catalog_number": "A181",
        "cas_number": "67-64-1",
        "manufacturer": "Fisher Chemical",
        "department": "LAB",
        "location_detail": "GEN LAB (Monthly)",
        "qty_on_hand": "7",
        "uom": "EA",
        "signal_word": "DANGER",
        "nfpa_h": 1, "nfpa_f": 3, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "H225, H319, H336 — Highly flammable liquid and vapor; causes serious eye irritation and drowsiness.",
        "is_article": 0,
        "first_used_date": "2014-03-11",
    },
    {
        "chemical_name": "Fuel Cylinder, Butane 8 oz (Torch/Burner)",
        "product_code": "BUTANE-8OZ",
        "catalog_number": "313442041",
        "cas_number": "106-97-8",
        "manufacturer": "Gas One / Fisher Scientific (S04145)",
        "department": "LAB",
        "location_detail": "GEN LAB (Daily)",
        "qty_on_hand": "3",
        "uom": "EA",
        "signal_word": "DANGER",
        "nfpa_h": 1, "nfpa_f": 4, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "H220, H280 — Extremely flammable liquified butane gas under pressure; may explode if heated.",
        "is_article": 0,
        "first_used_date": "2022-07-12",
    },
    {
        "chemical_name": "Quinhydrone (25 g)",
        "product_code": "QUINHYD-25G",
        "catalog_number": "AC418770250",
        "cas_number": "106-34-3",
        "manufacturer": "Thermo Scientific / Acros Organics",
        "department": "LAB",
        "location_detail": "A LAB (Monthly)",
        "qty_on_hand": "0",
        "uom": "EA",
        "signal_word": "DANGER",
        "nfpa_h": 2, "nfpa_f": 1, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "H301, H315, H319, H335, H400 — Toxic if swallowed; ORP/pH electrode calibration solid.",
        "is_article": 0,
        "first_used_date": "2018-01-01",
    },
    # --- LAB BUFFERS & CONDUCTIVITY STANDARDS (rows 39-48) ---
    {
        "chemical_name": "pH 1.00 Buffer Reference Standard (4 L)",
        "product_code": "PH1-4L",
        "catalog_number": "1489-1",
        "cas_number": "7647-01-0",
        "manufacturer": "Ricca Chemical",
        "department": "LAB",
        "location_detail": "A LAB (Daily)",
        "qty_on_hand": "2",
        "uom": "L",
        "signal_word": "DANGER",
        "nfpa_h": 2, "nfpa_f": 0, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "H290, H315, H319 — Acidic KCl/HCl calibration buffer; corrosive to metals.",
        "is_article": 0,
        "first_used_date": "2014-10-21",
    },
    {
        "chemical_name": "pH 2.00 Buffer Reference Standard (20 L)",
        "product_code": "PH2-20L",
        "catalog_number": "14935",
        "cas_number": "7647-01-0",
        "manufacturer": "Ricca Chemical",
        "department": "LAB",
        "location_detail": "FP LAB (Daily)",
        "qty_on_hand": "1",
        "uom": "L",
        "signal_word": "WARNING",
        "nfpa_h": 1, "nfpa_f": 0, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "Dilute KCl/HCl acidic buffer standard; causes mild eye/skin irritation.",
        "is_article": 0,
        "first_used_date": "2018-01-01",
    },
    {
        "chemical_name": "pH 7.00 Buffer Reference Standard (20 L)",
        "product_code": "PH7-20L",
        "catalog_number": "18609345",
        "cas_number": "7558-79-4",
        "manufacturer": "Spectrum Chemical / Ricca",
        "department": "LAB",
        "location_detail": "GEN LAB (Daily)",
        "qty_on_hand": "1",
        "uom": "L",
        "signal_word": "NONE",
        "nfpa_h": 0, "nfpa_f": 0, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "Neutral phosphate calibration buffer; non-hazardous under 29 CFR 1910.1200.",
        "is_article": 0,
        "first_used_date": "2014-10-29",
    },
    {
        "chemical_name": "pH 12.00 Buffer Reference Standard (20 L)",
        "product_code": "PH12-20L",
        "catalog_number": "16155",
        "cas_number": "1310-73-2",
        "manufacturer": "Ricca Chemical",
        "department": "LAB",
        "location_detail": "FP LAB (Daily)",
        "qty_on_hand": "0",
        "uom": "L",
        "signal_word": "WARNING",
        "nfpa_h": 2, "nfpa_f": 0, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "H315, H319 — Alkaline phosphate/NaOH buffer; causes skin and serious eye irritation.",
        "is_article": 0,
        "first_used_date": "2018-01-01",
    },
    {
        "chemical_name": "pH 13.00 Buffer Reference Standard (4 L)",
        "product_code": "PH13-4L",
        "catalog_number": "16251",
        "cas_number": "1310-73-2",
        "manufacturer": "Ricca Chemical",
        "department": "LAB",
        "location_detail": "A LAB (Daily)",
        "qty_on_hand": "1",
        "uom": "L",
        "signal_word": "DANGER",
        "nfpa_h": 3, "nfpa_f": 0, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "H290, H314, H318 — Strong alkaline hydroxide/KCl buffer; causes severe skin burns and eye damage.",
        "is_article": 0,
        "first_used_date": "2015-05-01",
    },
    {
        "chemical_name": "Conductivity Standard (Fisher 9.78 / Traceable)",
        "product_code": "COND-9.78",
        "catalog_number": "93281",
        "cas_number": "7447-40-7",
        "manufacturer": "Fisher Scientific / Traceable",
        "department": "LAB",
        "location_detail": "A LAB (Monthly)",
        "qty_on_hand": "1",
        "uom": "EA",
        "signal_word": "NONE",
        "nfpa_h": 0, "nfpa_f": 0, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "Aqueous potassium chloride conductivity standard; low hazard.",
        "is_article": 0,
        "first_used_date": "2018-01-01",
    },
    {
        "chemical_name": "Conductivity Standard, 50,000 uS/cm (500 mL)",
        "product_code": "COND-50K",
        "catalog_number": "224816",
        "cas_number": "7647-14-5",
        "manufacturer": "Ricca Chemical",
        "department": "LAB",
        "location_detail": "A LAB (Monthly)",
        "qty_on_hand": "1",
        "uom": "EA",
        "signal_word": "NONE",
        "nfpa_h": 0, "nfpa_f": 0, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "Non-hazardous aqueous NaCl conductivity calibration solution.",
        "is_article": 0,
        "first_used_date": "2023-01-17",
    },
    {
        "chemical_name": "Conductivity Standard, 15,000 umho/cm (500 mL)",
        "product_code": "COND-15K",
        "catalog_number": "LC187891",
        "cas_number": "7447-40-7",
        "manufacturer": "LabChem Inc.",
        "department": "LAB",
        "location_detail": "A LAB (Monthly)",
        "qty_on_hand": "1",
        "uom": "EA",
        "signal_word": "NONE",
        "nfpa_h": 0, "nfpa_f": 0, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "Aqueous Potassium Chloride standard solution; non-hazardous under GHS.",
        "is_article": 0,
        "first_used_date": "2020-01-01",
    },
    {
        "chemical_name": "Conductivity Standard, 10,000 uS/cm (1 L)",
        "product_code": "COND-10K",
        "catalog_number": "224632",
        "cas_number": "7447-40-7",
        "manufacturer": "Ricca Chemical",
        "department": "LAB",
        "location_detail": "A LAB (Monthly)",
        "qty_on_hand": "0",
        "uom": "EA",
        "signal_word": "NONE",
        "nfpa_h": 0, "nfpa_f": 0, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "Non-hazardous aqueous Potassium Chloride conductivity standard.",
        "is_article": 0,
        "first_used_date": "2020-01-01",
    },
    {
        "chemical_name": "Sodium Chloride 0.5078 N Conductivity Standard (500 mL)",
        "product_code": "NACL-47600",
        "catalog_number": "722516",
        "cas_number": "7647-14-5",
        "manufacturer": "Ricca Chemical",
        "department": "LAB",
        "location_detail": "A LAB (Monthly)",
        "qty_on_hand": "1",
        "uom": "EA",
        "signal_word": "NONE",
        "nfpa_h": 0, "nfpa_f": 0, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "Non-hazardous aqueous Sodium Chloride 47,600 uS/cm conductivity standard.",
        "is_article": 0,
        "first_used_date": "2020-01-01",
    },
    # --- LAB LEAK DETECTOR & CHEMICAL INDICATOR STRIPS ---
    {
        "chemical_name": "Snoop Liquid Leak Detector (8 oz)",
        "product_code": "SNOOP-8OZ",
        "catalog_number": "22289334",
        "cas_number": "Mixture (Deionized Water / Surfactant)",
        "manufacturer": "Swagelok Company",
        "department": "LAB",
        "location_detail": "A LAB (Monthly)",
        "qty_on_hand": "2",
        "uom": "EA",
        "signal_word": "NONE",
        "nfpa_h": 0, "nfpa_f": 0, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "Non-corrosive, non-flammable aqueous gas line leak detector.",
        "is_article": 0,
        "first_used_date": "2018-01-01",
    },
    {
        "chemical_name": "Insta-Chek 0-13 pH Test Paper",
        "product_code": "PH-PAPER-0-13",
        "catalog_number": "S60149",
        "cas_number": "Article (Impregnated Paper)",
        "manufacturer": "Micro Essential Lab / Fisher",
        "department": "LAB",
        "location_detail": "GEN LAB (Weekly)",
        "qty_on_hand": "1",
        "uom": "EA",
        "signal_word": "NONE",
        "nfpa_h": 0, "nfpa_f": 0, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "Dry indicator test strips — regulated as OSHA HCS article (29 CFR 1910.1200(c)).",
        "is_article": 1,
        "first_used_date": "2018-01-01",
    },
    {
        "chemical_name": "Potassium Iodide Starch Test Paper",
        "product_code": "KI-STARCH-STRIP",
        "catalog_number": "14860",
        "cas_number": "Article (KI Impregnated Paper)",
        "manufacturer": "Bartovation / Macherey-Nagel",
        "department": "LAB",
        "location_detail": "GEN LAB (Daily)",
        "qty_on_hand": "4",
        "uom": "BX",
        "signal_word": "NONE",
        "nfpa_h": 0, "nfpa_f": 0, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "Dry oxidizer test strips — regulated as OSHA HCS article (29 CFR 1910.1200(c)).",
        "is_article": 1,
        "first_used_date": "2018-01-01",
    },
    {
        "chemical_name": "Lead Acetate Test Paper Strips",
        "product_code": "PBAC-STRIP",
        "catalog_number": "S60125",
        "cas_number": "301-04-2 (Trace)",
        "manufacturer": "Micro Essential Lab / Fisher",
        "department": "LAB",
        "location_detail": "GEN LAB (Daily)",
        "qty_on_hand": "2",
        "uom": "BX",
        "signal_word": "WARNING",
        "nfpa_h": 1, "nfpa_f": 0, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "H360 — Sulfide test strips containing trace Lead Acetate; Prop 65 wash hands after handling.",
        "is_article": 1,
        "first_used_date": "2018-01-01",
    },
    {
        "chemical_name": "Fluoride Test Paper (Zirconyl-Alizarin)",
        "product_code": "FLUORIDE-STRIP",
        "catalog_number": "50300336",
        "cas_number": "Article (Test Paper)",
        "manufacturer": "Macherey-Nagel / Fisher",
        "department": "LAB",
        "location_detail": "A LAB (Monthly)",
        "qty_on_hand": "1",
        "uom": "EA",
        "signal_word": "NONE",
        "nfpa_h": 0, "nfpa_f": 0, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "Dry indicator test paper — OSHA HCS article (29 CFR 1910.1200(c)).",
        "is_article": 1,
        "first_used_date": "2018-01-01",
    },
    {
        "chemical_name": "Ammonium Test Kit (100 Strips + Dropper Reagent)",
        "product_code": "NH4-TESTKIT",
        "catalog_number": "M1179200001",
        "cas_number": "1310-73-2 / 7777-29-9",
        "manufacturer": "MilliporeSigma (MQuant)",
        "department": "LAB",
        "location_detail": "A LAB (Monthly)",
        "qty_on_hand": "1",
        "uom": "EA",
        "signal_word": "DANGER",
        "nfpa_h": 3, "nfpa_f": 0, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "H290, H314 — Includes alkaline NaOH liquid dropper reagent bottle causing skin/eye burns.",
        "is_article": 0,
        "first_used_date": "2020-01-01",
    },
    # --- SAFETY / ATC CALIBRATION GAS, SMOKE TUBES & DRAGER TUBES ---
    {
        "chemical_name": "Calibration Gas 34L HCN 10 ppm (Balance N2)",
        "product_code": "CALGAS-HCN-34L",
        "catalog_number": "CALGASBWT-HCN",
        "cas_number": "74-90-8, 7727-37-9",
        "manufacturer": "Gasco / BW Technologies",
        "department": "SAFETY",
        "location_detail": "ATC Gas Calibration Locker",
        "qty_on_hand": "0",
        "uom": "EA",
        "signal_word": "WARNING",
        "nfpa_h": 1, "nfpa_f": 0, "nfpa_r": 0, "nfpa_other": "SA",
        "hazards_summary": "H280 — Compressed gas cylinder under pressure; trace 10 ppm Hydrogen Cyanide in Nitrogen.",
        "is_article": 0,
        "first_used_date": "2020-01-01",
    },
    {
        "chemical_name": "Respirator Smoke Fit Test Tubes (MSA 458480)",
        "product_code": "SMOKE-FIT-MSA",
        "catalog_number": "FITTESTTUBEMSA",
        "cas_number": "30586-18-6",
        "manufacturer": "MSA Safety",
        "department": "SAFETY",
        "location_detail": "ATC Qualitative Fit Test Kit",
        "qty_on_hand": "0",
        "uom": "BX",
        "signal_word": "DANGER",
        "nfpa_h": 3, "nfpa_f": 0, "nfpa_r": 1, "nfpa_other": "",
        "hazards_summary": "H314, H335 — Stannic chloride / irritant ventilation smoke ampoules; corrosive fumes.",
        "is_article": 0,
        "first_used_date": "2020-01-01",
    },
    {
        "chemical_name": "Drager Detector Tube — Chlorine 0.2-3 ppm (CH24301)",
        "product_code": "DRAGER-CL2",
        "catalog_number": "TUBEDRACL2",
        "cas_number": "Sealed Glass Tube (Article)",
        "manufacturer": "Draeger Safety",
        "department": "SAFETY",
        "location_detail": "ATC Safety Monitor Locker",
        "qty_on_hand": "0",
        "uom": "PK",
        "signal_word": "NONE",
        "nfpa_h": 1, "nfpa_f": 0, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "Sealed glass gas detector tube — OSHA HCS Article (29 CFR 1910.1200(c)); Draeger Info Sheet.",
        "is_article": 1,
        "first_used_date": "2020-01-01",
    },
    {
        "chemical_name": "Drager Detector Tube — Carbon Dioxide 100-3000 ppm (8101811)",
        "product_code": "DRAGER-CO2",
        "catalog_number": "TUBEDRACO2L",
        "cas_number": "Sealed Glass Tube (Article)",
        "manufacturer": "Draeger Safety",
        "department": "SAFETY",
        "location_detail": "ATC Safety Monitor Locker",
        "qty_on_hand": "0",
        "uom": "BX",
        "signal_word": "NONE",
        "nfpa_h": 1, "nfpa_f": 0, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "Sealed glass CO2 detector tube — OSHA HCS Article; Draeger Product Safety Information Sheet.",
        "is_article": 1,
        "first_used_date": "2020-01-01",
    },
    {
        "chemical_name": "Drager Detector Tube — Hydrogen Fluoride",
        "product_code": "DRAGER-HF",
        "catalog_number": "TUBEDRAFLUOR",
        "cas_number": "Sealed Glass Tube (Article)",
        "manufacturer": "Draeger Safety",
        "department": "SAFETY",
        "location_detail": "ATC Safety Monitor Locker",
        "qty_on_hand": "0",
        "uom": "BX",
        "signal_word": "NONE",
        "nfpa_h": 1, "nfpa_f": 0, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "Sealed glass HF detector tube — OSHA HCS Article; Draeger Product Safety Information Sheet.",
        "is_article": 1,
        "first_used_date": "2020-01-01",
    },
    {
        "chemical_name": "Drager Detector Tube — Hydrocyanic Acid 0.5-50 ppm (6728601)",
        "product_code": "DRAGER-HCN",
        "catalog_number": "TUBEDRAHYCA",
        "cas_number": "Sealed Glass Tube (Article)",
        "manufacturer": "Draeger Safety",
        "department": "SAFETY",
        "location_detail": "ATC Safety Monitor Locker",
        "qty_on_hand": "0",
        "uom": "BX",
        "signal_word": "NONE",
        "nfpa_h": 1, "nfpa_f": 0, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "Sealed glass HCN detector tube — OSHA HCS Article; Draeger Product Safety Information Sheet.",
        "is_article": 1,
        "first_used_date": "2020-01-01",
    },
    {
        "chemical_name": "Drager Detector Tube — Mercury Vapor 0.05-2 mg/m3 (CH23101)",
        "product_code": "DRAGER-HG",
        "catalog_number": "TUBEDRAMER",
        "cas_number": "Sealed Glass Tube (Article)",
        "manufacturer": "Draeger Safety",
        "department": "SAFETY",
        "location_detail": "ATC Safety Monitor Locker",
        "qty_on_hand": "0",
        "uom": "BX",
        "signal_word": "NONE",
        "nfpa_h": 1, "nfpa_f": 0, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "Sealed glass Hg vapor detector tube — OSHA HCS Article; Draeger Product Safety Info Sheet.",
        "is_article": 1,
        "first_used_date": "2020-01-01",
    },
    {
        "chemical_name": "Drager Detector Tube — Ammonia",
        "product_code": "DRAGER-NH3",
        "catalog_number": "TUBEDRAMMON",
        "cas_number": "Sealed Glass Tube (Article)",
        "manufacturer": "Draeger Safety",
        "department": "SAFETY",
        "location_detail": "ATC Safety Monitor Locker",
        "qty_on_hand": "0",
        "uom": "PK",
        "signal_word": "NONE",
        "nfpa_h": 1, "nfpa_f": 0, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "Sealed glass NH3 detector tube — OSHA HCS Article; Draeger Product Safety Information Sheet.",
        "is_article": 1,
        "first_used_date": "2020-01-01",
    },
    {
        "chemical_name": "Drager Detector Tube — Nitrogen Dioxide Sampling",
        "product_code": "DRAGER-NO2",
        "catalog_number": "TUBEDRASAMP",
        "cas_number": "Sealed Glass Tube (Article)",
        "manufacturer": "Draeger Safety",
        "department": "SAFETY",
        "location_detail": "ATC Safety Monitor Locker",
        "qty_on_hand": "0",
        "uom": "BX",
        "signal_word": "NONE",
        "nfpa_h": 1, "nfpa_f": 0, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "Sealed glass NO2 sampling tube — OSHA HCS Article; Draeger Product Safety Information Sheet.",
        "is_article": 1,
        "first_used_date": "2020-01-01",
    },
    {
        "chemical_name": "Drager Detector Tube — Sulfur Dioxide 0.5-25 ppm",
        "product_code": "DRAGER-SO2",
        "catalog_number": "TUBEDRASULFD",
        "cas_number": "Sealed Glass Tube (Article)",
        "manufacturer": "Draeger Safety",
        "department": "SAFETY",
        "location_detail": "ATC Safety Monitor Locker",
        "qty_on_hand": "0",
        "uom": "BX",
        "signal_word": "NONE",
        "nfpa_h": 1, "nfpa_f": 0, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "Sealed glass SO2 detector tube — OSHA HCS Article; Draeger Product Safety Information Sheet.",
        "is_article": 1,
        "first_used_date": "2020-01-01",
    },
    {
        "chemical_name": "Drager Detector Tube — Hydrogen Sulfide 1-200 ppm",
        "product_code": "DRAGER-H2S",
        "catalog_number": "TUBEDRASULFH",
        "cas_number": "Sealed Glass Tube (Article)",
        "manufacturer": "Draeger Safety",
        "department": "SAFETY",
        "location_detail": "ATC Safety Monitor Locker",
        "qty_on_hand": "0",
        "uom": "BX",
        "signal_word": "NONE",
        "nfpa_h": 1, "nfpa_f": 0, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "Sealed glass H2S detector tube — OSHA HCS Article; Draeger Product Safety Information Sheet.",
        "is_article": 1,
        "first_used_date": "2020-01-01",
    },
    # --- LANDFILL (rows 55-56) ---
    {
        "chemical_name": "3M Stabilizer (5 Gal Jugs)",
        "product_code": "LF-3M-STAB",
        "catalog_number": "3M STABILIZER",
        "cas_number": "Pending SDS Upload",
        "manufacturer": "3M Company",
        "department": "LANDFILL",
        "location_detail": "Landfill Odor/Dust Suppression (30 x 5 gal)",
        "qty_on_hand": "30",
        "uom": "JUGS",
        "signal_word": "WARNING",
        "nfpa_h": 1, "nfpa_f": 0, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "Surfactant/polymer stabilizer concentrate used with Landfill vapor suppression foam.",
        "is_article": 0,
        "first_used_date": "2020-01-01",
    },
    {
        "chemical_name": "3M Vapor Suppressing Foam (55 Gal Drums)",
        "product_code": "LF-3M-FOAM",
        "catalog_number": "3M FOAM",
        "cas_number": "Pending SDS Upload",
        "manufacturer": "3M Company",
        "department": "LANDFILL",
        "location_detail": "Landfill Cell Face (3 x 55 gal drums)",
        "qty_on_hand": "3",
        "uom": "DRUMS",
        "signal_word": "WARNING",
        "nfpa_h": 1, "nfpa_f": 0, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "VOC/odor suppression foam concentrate used on active Landfill working face.",
        "is_article": 0,
        "first_used_date": "2020-01-01",
    },
    # --- STU & STU REAGENTS (rows 60, 63-73, 77-78) ---
    {
        "chemical_name": "Hydraulic Oil AW 68 (55 Gal Drums)",
        "product_code": "STU-AW68",
        "catalog_number": "AW-68-55GAL",
        "cas_number": "64742-54-7",
        "manufacturer": "Chevron / Shell Tellus S2 MX 68",
        "department": "STU",
        "location_detail": "STU Equipment & Hydraulic System",
        "qty_on_hand": "Active",
        "uom": "DR",
        "signal_word": "NONE",
        "nfpa_h": 1, "nfpa_f": 1, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "Refined petroleum base anti-wear ISO VG 68 hydraulic oil.",
        "is_article": 0,
        "first_used_date": "2017-05-08",
    },
    {
        "chemical_name": "Sodium Metabisulfite Reagent",
        "product_code": "STU-NA2S2O5",
        "catalog_number": "NA2S2O5-BASF",
        "cas_number": "7681-57-4",
        "manufacturer": "BASF Corporation",
        "department": "STU",
        "location_detail": "STU - REAGENT",
        "qty_on_hand": "1300",
        "uom": "LBS",
        "signal_word": "DANGER",
        "nfpa_h": 2, "nfpa_f": 0, "nfpa_r": 1, "nfpa_other": "",
        "hazards_summary": "H302, H318, EUH031 — Risk of serious eye damage; liberates toxic SO2 gas on acid contact.",
        "is_article": 0,
        "first_used_date": "2015-07-21",
    },
    {
        "chemical_name": "Ferrous Sulfate Reagent (Bulk/Bags)",
        "product_code": "STU-FESO4",
        "catalog_number": "FESO4-REAGENT",
        "cas_number": "7782-63-0",
        "manufacturer": "Bulk Stabilization Vendor",
        "department": "STU",
        "location_detail": "STU - REAGENT",
        "qty_on_hand": "5550",
        "uom": "LBS",
        "signal_word": "WARNING",
        "nfpa_h": 2, "nfpa_f": 0, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "H302, H315, H319 — Cr(VI) reducing agent; harmful if swallowed, eye/skin irritant.",
        "is_article": 0,
        "first_used_date": "2018-01-01",
    },
    {
        "chemical_name": "Bentonite Clay - Bulk (Non-Silo Reagent)",
        "product_code": "STU-CLAY-BULK",
        "catalog_number": "CLAY-BULK",
        "cas_number": "1302-78-9, 14808-60-7",
        "manufacturer": "Bulk Mineral Supplier",
        "department": "STU",
        "location_detail": "STU - REAGENT",
        "qty_on_hand": "Active",
        "uom": "TONS",
        "signal_word": "DANGER",
        "nfpa_h": 1, "nfpa_f": 0, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "H350, H372 — Respirable crystalline silica (quartz) dust hazard when handling dry clay.",
        "is_article": 0,
        "first_used_date": "2018-01-01",
    },
    {
        "chemical_name": "AKP Fly Ash (Silo Reagent)",
        "product_code": "STU-AKP-ASH",
        "catalog_number": "AKP-SILO",
        "cas_number": "68131-74-8, 14808-60-7",
        "manufacturer": "DMI / Diversified Minerals / Tesoro",
        "department": "STU",
        "location_detail": "STU Silos",
        "qty_on_hand": "Active",
        "uom": "TONS",
        "signal_word": "DANGER",
        "nfpa_h": 2, "nfpa_f": 0, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "H315, H318, H350, H372 — Pozzolanic fly ash; eye/skin corrosive alkalinity + crystalline silica.",
        "is_article": 0,
        "first_used_date": "2015-05-21",
    },
    {
        "chemical_name": "Lime Kiln Dust (LKD) - Lhoist Reagent",
        "product_code": "STU-LKD-LHOIST",
        "catalog_number": "LKD-LHOIST",
        "cas_number": "1305-78-8, 1317-65-3, 14808-60-7",
        "manufacturer": "Lhoist North America",
        "department": "STU",
        "location_detail": "STU Silos",
        "qty_on_hand": "114",
        "uom": "TONS",
        "signal_word": "DANGER",
        "nfpa_h": 3, "nfpa_f": 0, "nfpa_r": 1, "nfpa_other": "W",
        "hazards_summary": "H314, H318, H335, H350 — Caustic quicklime kiln dust; severe eye/skin burns, exothermic with water.",
        "is_article": 0,
        "first_used_date": "2015-05-01",
    },
    {
        "chemical_name": "Trisodium Phosphate (TSP) Reagent",
        "product_code": "STU-TSP",
        "catalog_number": "TSP-REAGENT",
        "cas_number": "7601-54-9",
        "manufacturer": "Bulk Stabilization Vendor",
        "department": "STU",
        "location_detail": "STU - REAGENT",
        "qty_on_hand": "0.15",
        "uom": "TONS",
        "signal_word": "DANGER",
        "nfpa_h": 2, "nfpa_f": 0, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "H315, H318, H335 — Alkaline phosphate salt; causes serious eye damage and skin irritation.",
        "is_article": 0,
        "first_used_date": "2018-01-01",
    },
    {
        "chemical_name": "Magnesium Oxide (MAGOX 98HR Reagent)",
        "product_code": "STU-MGO",
        "catalog_number": "MAGOX-98HR",
        "cas_number": "1309-48-4",
        "manufacturer": "Premier Magnesia, LLC",
        "department": "STU",
        "location_detail": "STU - REAGENT",
        "qty_on_hand": "Active",
        "uom": "LBS",
        "signal_word": "WARNING",
        "nfpa_h": 1, "nfpa_f": 0, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "H315, H319, H335 — Alkaline dust / metal fume nuisance hazard during dry handling.",
        "is_article": 0,
        "first_used_date": "2015-04-16",
    },
    {
        "chemical_name": "Clay (Silo Reagent)",
        "product_code": "STU-CLAY-SILO",
        "catalog_number": "CLAY-SILO",
        "cas_number": "1302-78-9, 14808-60-7",
        "manufacturer": "Bulk Mineral Supplier",
        "department": "STU",
        "location_detail": "STU Silos",
        "qty_on_hand": "22.5",
        "uom": "TONS",
        "signal_word": "DANGER",
        "nfpa_h": 1, "nfpa_f": 0, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "H350, H372 — Respirable crystalline silica dust hazard when loading silo clay.",
        "is_article": 0,
        "first_used_date": "2018-01-01",
    },
    {
        "chemical_name": "Metal-Mag Stabilization Reagent",
        "product_code": "STU-METAL-MAG",
        "catalog_number": "METAL-MAG",
        "cas_number": "128-04-1",
        "manufacturer": "Cascade Columbia Distribution",
        "department": "STU",
        "location_detail": "STU - REAGENT",
        "qty_on_hand": "1",
        "uom": "EA",
        "signal_word": "WARNING",
        "nfpa_h": 2, "nfpa_f": 0, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "Sodium Dimethyldithiocarbamate heavy-metal precipitant reagent.",
        "is_article": 0,
        "first_used_date": "2015-05-16",
    },
    {
        "chemical_name": "Citric Acid Reagent (50 lb Bags)",
        "product_code": "STU-CITRIC-50LB",
        "catalog_number": "CITRIC-50LB",
        "cas_number": "77-92-9",
        "manufacturer": "Bulk Acidifier Vendor",
        "department": "STU",
        "location_detail": "STU - REAGENT",
        "qty_on_hand": "3",
        "uom": "EA",
        "signal_word": "WARNING",
        "nfpa_h": 2, "nfpa_f": 1, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "H319, H335 — Organic acid powder; causes serious eye irritation.",
        "is_article": 0,
        "first_used_date": "2018-01-01",
    },
    {
        "chemical_name": "EMgO Reagent (50 lb Bags)",
        "product_code": "STU-EMGO-50LB",
        "catalog_number": "EMGO-50LB",
        "cas_number": "1309-48-4",
        "manufacturer": "Premier Magnesia / GeoSpec",
        "department": "STU",
        "location_detail": "STU - REAGENT",
        "qty_on_hand": "1850",
        "uom": "LBS",
        "signal_word": "WARNING",
        "nfpa_h": 1, "nfpa_f": 0, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "Buffered magnesium oxide reactive stabilization reagent.",
        "is_article": 0,
        "first_used_date": "2018-01-01",
    },
    {
        "chemical_name": "DEF Diesel Exhaust Fluid (1 Gal Jugs)",
        "product_code": "STU-DEF-1GAL",
        "catalog_number": "DEF-1GAL",
        "cas_number": "57-13-6, 7732-18-5",
        "manufacturer": "Peak / BlueDEF / Site Supplier",
        "department": "STU",
        "location_detail": "STU Fleet Yard (2 Pallets / 300 Gal)",
        "qty_on_hand": "300",
        "uom": "GAL",
        "signal_word": "NONE",
        "nfpa_h": 1, "nfpa_f": 0, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "32.5% Aqueous Urea SCR exhaust fluid; mild skin/eye irritation.",
        "is_article": 0,
        "first_used_date": "2020-01-01",
    },
    {
        "chemical_name": "Red EPA Heavy-Duty Grease (55 Gal Drums)",
        "product_code": "STU-RED-GREASE",
        "catalog_number": "RED-EPA-GREASE",
        "cas_number": "64742-65-0",
        "manufacturer": "Shell Gadus / Mobil",
        "department": "STU",
        "location_detail": "STU Maintenance",
        "qty_on_hand": "Active",
        "uom": "EA",
        "signal_word": "NONE",
        "nfpa_h": 1, "nfpa_f": 1, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "Petroleum lubricating grease for heavy stabilization equipment.",
        "is_article": 0,
        "first_used_date": "2017-06-15",
    },
    # --- SAFETY / BULK FUEL & TR ---
    {
        "chemical_name": "Propane Liquefied Petroleum Gas (500 Gal Tank)",
        "product_code": "SAFETY-PROPANE-500",
        "catalog_number": "PROPANE-500GAL",
        "cas_number": "74-98-6",
        "manufacturer": "Site Bulk Propane Supplier",
        "department": "SAFETY",
        "location_detail": "BL Site — 500 Gal Bulk Tank",
        "qty_on_hand": "Active",
        "uom": "GALS",
        "signal_word": "DANGER",
        "nfpa_h": 1, "nfpa_f": 4, "nfpa_r": 0, "nfpa_other": "SA",
        "hazards_summary": "H220, H280 — Extremely flammable liquified gas under pressure; explosion hazard.",
        "is_article": 0,
        "first_used_date": "2018-01-01",
    },
    {
        "chemical_name": "Chevron Heavy-Duty Detergent (Drum)",
        "product_code": "TR-CHEVRON-DET",
        "catalog_number": "CHEVRON DETERGENT",
        "cas_number": "Pending SDS Upload",
        "manufacturer": "Chevron / Industrial Cleaner",
        "department": "TR",
        "location_detail": "TR — Truck Wash / Consumables",
        "qty_on_hand": "Active",
        "uom": "DR",
        "signal_word": "WARNING",
        "nfpa_h": 2, "nfpa_f": 0, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "Alkaline heavy-duty equipment detergent concentrate; skin/eye irritant.",
        "is_article": 0,
        "first_used_date": "2020-01-01",
    },
    {
        "chemical_name": "Solution, Sodium Hydroxide (NaOH) 10%",
        "product_code": "TR-NAOH-10",
        "catalog_number": "NAOH-10PCT-TR",
        "cas_number": "1310-73-2",
        "manufacturer": "In-House / Vendor Titration Solution",
        "department": "TR",
        "location_detail": "TR — Gate Receiving Screening",
        "qty_on_hand": "Active",
        "uom": "ML",
        "signal_word": "DANGER",
        "nfpa_h": 3, "nfpa_f": 0, "nfpa_r": 1, "nfpa_other": "",
        "hazards_summary": "H290, H314, H318 — Corrosive caustic soda solution; causes severe chemical burns.",
        "is_article": 0,
        "first_used_date": "2020-01-01",
    },
    {
        "chemical_name": "Solution, Sulfite Field Test Reagent",
        "product_code": "TR-SULFITE-SOLN",
        "catalog_number": "SULFITE-TEST-TR",
        "cas_number": "Pending SDS Upload",
        "manufacturer": "Truck Receiving Field Kit",
        "department": "TR",
        "location_detail": "TR — Gate Receiving Screening",
        "qty_on_hand": "Active",
        "uom": "ML",
        "signal_word": "WARNING",
        "nfpa_h": 1, "nfpa_f": 0, "nfpa_r": 0, "nfpa_other": "",
        "hazards_summary": "Truck Receiving waste screening colorimetric reagent solution.",
        "is_article": 0,
        "first_used_date": "2020-01-01",
    },
]


def _normalize_catalog(val: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (val or "").upper())


def _normalize_name(val: str) -> str:
    s = re.sub(r"\([^)]*\)", " ", (val or "").lower())
    s = re.sub(r"[^a-z0-9]+", " ", s).strip()
    return s


def _map_legacy_location_to_dept(loc_text: str) -> str:
    loc_u = (loc_text or "").upper()
    if "LAB" in loc_u:
        return "LAB"
    if "STU" in loc_u:
        return "STU"
    if re.search(r"\bTR\b|TRUCK", loc_u):
        return "TR"
    if "LANDFILL" in loc_u:
        return "LANDFILL"
    if "SAFETY" in loc_u or "FIRE" in loc_u:
        return "SAFETY"
    if "SHOP" in loc_u:
        return "SHOP"
    return "BL SITE"


def init_safety_sds_tables(conn) -> None:
    """Create Safety HazCom / SDS tables idempotently and seed the 2026-10-31 baseline."""
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS safety_sds_chemicals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chemical_name TEXT NOT NULL,
            product_code TEXT DEFAULT '',
            catalog_number TEXT DEFAULT '',
            cas_number TEXT DEFAULT '',
            manufacturer TEXT DEFAULT '',
            department TEXT NOT NULL DEFAULT 'LAB',
            location_detail TEXT DEFAULT '',
            qty_on_hand TEXT DEFAULT '',
            uom TEXT DEFAULT '',
            signal_word TEXT DEFAULT '',
            nfpa_h INTEGER,
            nfpa_f INTEGER,
            nfpa_r INTEGER,
            nfpa_other TEXT DEFAULT '',
            ghs_compliant INTEGER DEFAULT 0,
            is_article INTEGER DEFAULT 0,
            hazards_summary TEXT DEFAULT '',
            vendor_lookup_url TEXT DEFAULT '',
            status TEXT NOT NULL DEFAULT 'ACTIVE',
            first_used_date TEXT DEFAULT '',
            last_used_date TEXT DEFAULT '',
            retired_date TEXT DEFAULT '',
            retention_until_date TEXT DEFAULT '',
            active_document_id INTEGER,
            lab_inventory_item_id INTEGER,
            source_system TEXT DEFAULT 'MANUAL',
            notes TEXT DEFAULT '',
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS safety_sds_documents (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chemical_id INTEGER NOT NULL,
            filename TEXT NOT NULL,
            stored_rel_path TEXT DEFAULT '',
            source_legacy_path TEXT DEFAULT '',
            sha256_hash TEXT DEFAULT '',
            file_size_bytes INTEGER DEFAULT 0,
            mime_type TEXT DEFAULT 'application/pdf',
            sds_revision_date TEXT DEFAULT '',
            effective_date TEXT DEFAULT '',
            document_type TEXT NOT NULL DEFAULT 'SDS',
            is_ghs_16_section INTEGER DEFAULT 1,
            is_current INTEGER NOT NULL DEFAULT 1,
            supersedes_doc_id INTEGER,
            source_url TEXT DEFAULT '',
            notes TEXT DEFAULT '',
            retention_until_date TEXT DEFAULT '',
            uploaded_by TEXT DEFAULT 'System',
            uploaded_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (chemical_id) REFERENCES safety_sds_chemicals(id)
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS safety_sds_audit_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chemical_id INTEGER,
            document_id INTEGER,
            action_type TEXT NOT NULL,
            actor_initials TEXT DEFAULT '',
            details TEXT DEFAULT '',
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
    """)

    cur.execute("CREATE INDEX IF NOT EXISTS idx_safety_chem_status ON safety_sds_chemicals (status, department)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_safety_chem_cat ON safety_sds_chemicals (catalog_number)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_safety_chem_lab ON safety_sds_chemicals (lab_inventory_item_id)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_safety_doc_chem ON safety_sds_documents (chemical_id, is_current)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_safety_doc_sha ON safety_sds_documents (sha256_hash)")

    count = cur.execute("SELECT COUNT(*) FROM safety_sds_chemicals").fetchone()[0]
    if count == 0:
        seed_initial_sds_catalog(conn, commit=False)
    sync_lab_inventory_chemicals(conn, commit=False)

    # Auto-restore archived records & verified vault PDF links after a clean DB snapshot pull
    doc_count = cur.execute("SELECT COUNT(*) FROM safety_sds_documents").fetchone()[0]
    if doc_count == 0 and not os.environ.get("SAFETY_SDS_LOCAL_DIR"):
        hydrate_sds_library_from_manifest(conn, commit=False)

    conn.commit()


def get_sds_manifest_path() -> str | None:
    """Return path to the checked-in SDS library manifest if present."""
    candidates = [
        os.path.join(shared_state.APP_DIR, "scripts", "safety_sds_manifest.json"),
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "scripts", "safety_sds_manifest.json"),
    ]
    for cand in candidates:
        if os.path.isfile(cand):
            return cand
    return None


def _build_chem_lookup_maps(conn) -> tuple[dict[str, int], dict[str, int], dict[tuple[str, str, str], int]]:
    active_by_cat: dict[str, int] = {}
    active_by_name: dict[str, int] = {}
    archived_by_key: dict[tuple[str, str, str], int] = {}
    rows = conn.execute(
        "SELECT id, chemical_name, catalog_number, status, source_system FROM safety_sds_chemicals"
    ).fetchall()
    for r in rows:
        name_k = (r["chemical_name"] or "").strip().lower()
        cat_k = _normalize_catalog(r["catalog_number"] or "")
        src_k = (r["source_system"] or "").strip()
        if r["status"] == "ACTIVE":
            if cat_k and cat_k not in active_by_cat:
                active_by_cat[cat_k] = r["id"]
            if name_k and name_k not in active_by_name:
                active_by_name[name_k] = r["id"]
        else:
            archived_by_key[(name_k, cat_k, src_k)] = r["id"]
    return active_by_cat, active_by_name, archived_by_key


def hydrate_sds_library_from_manifest(
    conn,
    manifest_path: str | None = None,
    commit: bool = True,
) -> dict[str, int]:
    """Idempotently restore verified SDS vault PDFs and archived history from the JSON manifest."""
    m_path = manifest_path or get_sds_manifest_path()
    if not m_path or not os.path.isfile(m_path):
        return {"archived_restored": 0, "documents_restored": 0}

    with open(m_path, "r", encoding="utf-8") as fh:
        payload = json.load(fh)

    active_by_cat, active_by_name, archived_by_key = _build_chem_lookup_maps(conn)

    archived_restored = 0
    for item in payload.get("archived_chemicals", []):
        key = (
            (item.get("chemical_name") or "").strip().lower(),
            _normalize_catalog(item.get("catalog_number") or ""),
            (item.get("source_system") or "").strip(),
        )
        if key in archived_by_key:
            continue
        cur = conn.execute(
            """
            INSERT INTO safety_sds_chemicals (
                chemical_name, product_code, catalog_number, cas_number, manufacturer,
                department, location_detail, qty_on_hand, uom,
                signal_word, nfpa_h, nfpa_f, nfpa_r, nfpa_other,
                ghs_compliant, is_article, hazards_summary, vendor_lookup_url,
                status, first_used_date, last_used_date, retired_date, retention_until_date,
                source_system, notes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ARCHIVED', ?, ?, ?, ?, ?, ?)
            """,
            (
                item.get("chemical_name", ""),
                item.get("product_code", ""),
                item.get("catalog_number", ""),
                item.get("cas_number", ""),
                item.get("manufacturer", ""),
                item.get("department", "SITE"),
                item.get("location_detail", ""),
                item.get("qty_on_hand", "0"),
                item.get("uom", ""),
                item.get("signal_word", ""),
                item.get("nfpa_h"),
                item.get("nfpa_f"),
                item.get("nfpa_r"),
                item.get("nfpa_other", ""),
                int(item.get("ghs_compliant") or 0),
                int(item.get("is_article") or 0),
                item.get("hazards_summary", ""),
                item.get("vendor_lookup_url", ""),
                item.get("first_used_date", ""),
                item.get("last_used_date", ""),
                item.get("retired_date", ""),
                item.get("retention_until_date", ""),
                item.get("source_system", "I_DRIVE_HAZCOM"),
                item.get("notes", ""),
            ),
        )
        archived_by_key[key] = cur.lastrowid
        archived_restored += 1

    existing_doc_hashes = {
        (r["chemical_id"], r["sha256_hash"])
        for r in conn.execute("SELECT chemical_id, sha256_hash FROM safety_sds_documents").fetchall()
        if r["sha256_hash"]
    }

    docs_restored = 0
    for doc in payload.get("documents", []):
        rel_path = doc.get("stored_rel_path") or ""
        legacy_path = doc.get("source_legacy_path") or ""
        if not resolve_sds_document_path(rel_path, legacy_path):
            continue

        chem_status = (doc.get("chem_status") or "ACTIVE").upper()
        chem_name_k = (doc.get("chem_name") or "").strip().lower()
        chem_cat_k = _normalize_catalog(doc.get("chem_catalog_number") or "")
        chem_src_k = (doc.get("chem_source_system") or "").strip()

        if chem_status == "ACTIVE":
            chem_id = active_by_cat.get(chem_cat_k) or active_by_name.get(chem_name_k)
        else:
            chem_id = archived_by_key.get((chem_name_k, chem_cat_k, chem_src_k))
            if not chem_id:
                chem_id = next((cid for (nk, _, _), cid in archived_by_key.items() if nk == chem_name_k), None)

        if not chem_id:
            continue

        sha = doc.get("sha256_hash") or ""
        if sha and (chem_id, sha) in existing_doc_hashes:
            continue

        is_current = int(doc.get("is_current") or 0)
        if is_current:
            conn.execute("UPDATE safety_sds_documents SET is_current = 0 WHERE chemical_id = ?", (chem_id,))

        cur = conn.execute(
            """
            INSERT INTO safety_sds_documents (
                chemical_id, filename, stored_rel_path, source_legacy_path, sha256_hash,
                file_size_bytes, mime_type, sds_revision_date, effective_date,
                document_type, is_ghs_16_section, is_current, source_url,
                notes, retention_until_date, uploaded_by
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                chem_id,
                doc.get("filename", "sds.pdf"),
                rel_path,
                legacy_path,
                sha,
                int(doc.get("file_size_bytes") or 0),
                doc.get("mime_type") or "application/pdf",
                doc.get("sds_revision_date") or "",
                doc.get("effective_date") or "",
                doc.get("document_type") or "SDS",
                int(doc.get("is_ghs_16_section") or 0),
                is_current,
                doc.get("source_url") or "",
                doc.get("notes") or "",
                doc.get("retention_until_date") or "",
                doc.get("uploaded_by") or "ManifestSync",
            ),
        )
        doc_id = cur.lastrowid
        if sha:
            existing_doc_hashes.add((chem_id, sha))
        if is_current:
            conn.execute(
                """
                UPDATE safety_sds_chemicals
                SET active_document_id = ?, ghs_compliant = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (doc_id, int(doc.get("is_ghs_16_section") or 0), chem_id),
            )
        docs_restored += 1

    if archived_restored or docs_restored:
        _log_audit(
            conn,
            None,
            None,
            "MANIFEST_HYDRATED",
            "System",
            f"Restored {archived_restored} archived record(s) and {docs_restored} SDS document link(s) from vault manifest.",
        )

    if commit:
        conn.commit()
    return {"archived_restored": archived_restored, "documents_restored": docs_restored}


def _log_audit(conn, chemical_id: int | None, document_id: int | None, action_type: str, actor: str, details: str) -> None:
    conn.execute(
        """
        INSERT INTO safety_sds_audit_log (chemical_id, document_id, action_type, actor_initials, details)
        VALUES (?, ?, ?, ?, ?)
        """,
        (chemical_id, document_id, action_type, (actor or "System")[:32], (details or "")[:500]),
    )


def seed_initial_sds_catalog(conn, commit: bool = True) -> dict[str, int]:
    """Seed the curated active chemical list from the 2026-10-31 facility inventory."""
    existing_cats = {
        _normalize_catalog(r["catalog_number"])
        for r in conn.execute("SELECT catalog_number FROM safety_sds_chemicals").fetchall()
        if r["catalog_number"]
    }
    inserted = 0
    for item in SEED_ACTIVE_CHEMICALS:
        norm_cat = _normalize_catalog(item["catalog_number"])
        if norm_cat and norm_cat in existing_cats:
            continue
        lookup_url = item.get("vendor_lookup_url") or _vendor_lookup_url(
            item["chemical_name"], item["catalog_number"], item["manufacturer"]
        )
        cur = conn.execute(
            """
            INSERT INTO safety_sds_chemicals (
                chemical_name, product_code, catalog_number, cas_number, manufacturer,
                department, location_detail, qty_on_hand, uom,
                signal_word, nfpa_h, nfpa_f, nfpa_r, nfpa_other,
                ghs_compliant, is_article, hazards_summary, vendor_lookup_url,
                status, first_used_date, last_used_date, retention_until_date,
                source_system
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ACTIVE', ?, 'Active', 'Active (+30y)', 'INVENTORY_2026_10_31')
            """,
            (
                item["chemical_name"],
                item["product_code"],
                item["catalog_number"],
                item["cas_number"],
                item["manufacturer"],
                item["department"],
                item["location_detail"],
                item["qty_on_hand"],
                item["uom"],
                item["signal_word"],
                item["nfpa_h"],
                item["nfpa_f"],
                item["nfpa_r"],
                item["nfpa_other"],
                0,
                item.get("is_article", 0),
                item["hazards_summary"],
                lookup_url,
                item["first_used_date"],
            ),
        )
        chem_id = cur.lastrowid
        _log_audit(conn, chem_id, None, "SEEDED", "System", f"Seeded active chemical {item['chemical_name']} ({item['department']}).")
        if norm_cat:
            existing_cats.add(norm_cat)
        inserted += 1

    if commit:
        conn.commit()
    return {"inserted": inserted}


def _is_non_chemical_lab_consumable(category: str, desc: str) -> bool:
    cat_u = (category or "").upper()
    desc_u = (desc or "").upper()
    if cat_u == "LAB TOOLS & CONSUMABLES":
        return not any(k in desc_u for k in ("TEST PAPER", "TEST KIT", "PH PAPER"))
    if any(k in desc_u for k in ("GLOVE", "SAFETY GLASSES", "SPECIMEN CUP", "KIM WIPE", "FILTER PAPER", "PIPET", "STOPPER", "ELECTRODE")):
        return True
    return False


def sync_lab_inventory_chemicals(conn, commit: bool = True) -> dict[str, int]:
    """Link Safety SDS records to lab_inventory_items and import any newly added lab chemicals."""
    has_lab_table = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='lab_inventory_items'"
    ).fetchone()
    if not has_lab_table:
        return {"linked": 0, "added": 0, "updated_qty": 0}

    lab_rows = conn.execute("SELECT * FROM lab_inventory_items").fetchall()
    sds_rows = conn.execute("SELECT * FROM safety_sds_chemicals").fetchall()

    by_lab_id = {r["lab_inventory_item_id"]: r for r in sds_rows if r["lab_inventory_item_id"]}
    by_cat: dict[str, Any] = {}
    for r in sds_rows:
        nc = _normalize_catalog(r["catalog_number"])
        if nc:
            by_cat[nc] = r

    # Alternate catalog cross-references between physical count workbook and LAB_54 seed
    alias_cats = {
        "14862": "S60125",
        "S60125": "14862",
        "S04145": "313442041",
    }

    linked = 0
    added = 0
    updated_qty = 0

    for lr in lab_rows:
        if _is_non_chemical_lab_consumable(lr["category"], lr["item_description"]):
            continue

        matched_sds = by_lab_id.get(lr["id"])
        lab_nc = _normalize_catalog(lr["catalog_id"])
        if not matched_sds and lab_nc:
            matched_sds = by_cat.get(lab_nc) or by_cat.get(alias_cats.get(lab_nc, ""))

        qty_str = str(int(lr["qty_on_hand"])) if float(lr["qty_on_hand"] or 0).is_integer() else str(lr["qty_on_hand"])
        loc_detail = f"{lr['lab_zone']} ({lr['usage_freq']})"

        if matched_sds:
            need_update = (
                matched_sds["lab_inventory_item_id"] != lr["id"]
                or str(matched_sds["qty_on_hand"]) != qty_str
                or matched_sds["location_detail"] != loc_detail
            )
            if need_update:
                conn.execute(
                    """
                    UPDATE safety_sds_chemicals
                    SET lab_inventory_item_id = ?,
                        qty_on_hand = ?,
                        uom = COALESCE(NULLIF(?, ''), uom),
                        location_detail = ?,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """,
                    (lr["id"], qty_str, lr["uom"], loc_detail, matched_sds["id"]),
                )
                if not matched_sds["lab_inventory_item_id"]:
                    linked += 1
                else:
                    updated_qty += 1
        else:
            # New hazardous chemical added dynamically in /lab/inventory
            chem_desc = (lr["item_description"] or "").strip()
            cat_num = (lr["catalog_id"] or lr["raw_catalog_label"] or "").strip()
            mfg = (lr["vendor_name"] or "Lab Supplier").strip()
            lookup = _vendor_lookup_url(chem_desc, cat_num, mfg)
            cur = conn.execute(
                """
                INSERT INTO safety_sds_chemicals (
                    chemical_name, product_code, catalog_number, cas_number, manufacturer,
                    department, location_detail, qty_on_hand, uom,
                    signal_word, ghs_compliant, is_article, hazards_summary,
                    vendor_lookup_url, status, first_used_date, last_used_date,
                    retention_until_date, lab_inventory_item_id, source_system
                ) VALUES (?, ?, ?, 'Pending', ?, 'LAB', ?, ?, ?, ?, 0, 0, ?, ?, 'ACTIVE', ?, 'Active', 'Active (+30y)', ?, 'LAB_INVENTORY_SYNC')
                """,
                (
                    chem_desc,
                    cat_num[:24],
                    cat_num,
                    mfg,
                    loc_detail,
                    qty_str,
                    lr["uom"] or "EA",
                    "WARNING" if "CORROSIVE" in (lr["hazard_class"] or "").upper() or "FLAMMABLE" in (lr["hazard_class"] or "").upper() else "",
                    f"Synced from Lab Inventory Hub ({lr['hazard_class'] or lr['category']}).",
                    lookup,
                    date.today().isoformat(),
                    lr["id"],
                ),
            )
            _log_audit(conn, cur.lastrowid, None, "LAB_SYNCED", "System", f"Added new Lab chemical {chem_desc} from Lab Inventory Hub.")
            added += 1

    if commit:
        conn.commit()
    return {"linked": linked, "added": added, "updated_qty": updated_qty}


def attach_sds_document_bytes(
    conn,
    chemical_id: int,
    filename: str,
    raw_bytes: bytes,
    sds_revision_date: str = "",
    document_type: str = "",
    uploaded_by: str = "User",
    source_legacy_path: str = "",
    source_url: str = "",
    notes: str = "",
    allow_downgrade: bool = False,
    commit: bool = True,
) -> dict[str, Any]:
    """Store an SDS/MSDS document non-destructively and archive any superseded revision."""
    chem = conn.execute("SELECT * FROM safety_sds_chemicals WHERE id = ?", (chemical_id,)).fetchone()
    if not chem:
        raise ValueError(f"Chemical ID {chemical_id} not found.")

    extracted = extract_sds_pdf_metadata(raw_bytes, filename=filename)
    rev_iso = ""
    if sds_revision_date:
        parsed_override = _parse_flexible_date(sds_revision_date)
        rev_iso = parsed_override.isoformat() if parsed_override else sds_revision_date.strip()
    elif extracted["sds_revision_date"]:
        rev_iso = extracted["sds_revision_date"]

    effective_doc_type = (
        document_type.strip().upper()
        if document_type
        else ("ARTICLE_INFO" if chem["is_article"] else extracted["document_type"])
    )
    is_ghs = 1 if effective_doc_type == "SDS" and (extracted["is_ghs_16_section"] or (_parse_flexible_date(rev_iso) and _parse_flexible_date(rev_iso).year >= 2015)) else 0

    rel_path, sha256_hash, storage_warnings = _store_sds_bytes(filename, raw_bytes)

    dup_doc = conn.execute(
        "SELECT id, is_current, sds_revision_date FROM safety_sds_documents WHERE chemical_id = ? AND sha256_hash = ?",
        (chemical_id, sha256_hash),
    ).fetchone()
    if dup_doc:
        existing_rev = (dup_doc["sds_revision_date"] or "").strip()
        if not existing_rev and rev_iso:
            conn.execute(
                "UPDATE safety_sds_documents SET sds_revision_date = ?, is_ghs_16_section = CASE WHEN ? = 1 THEN 1 ELSE is_ghs_16_section END WHERE id = ?",
                (rev_iso, is_ghs, dup_doc["id"]),
            )
            _log_audit(
                conn,
                chemical_id,
                dup_doc["id"],
                "REVISION_DATE_UPDATED",
                uploaded_by,
                f"Backfilled revision date {rev_iso} for existing file {filename}.",
            )
            if commit:
                conn.commit()
        return {
            "duplicate": True,
            "document_id": dup_doc["id"],
            "sds_revision_date": existing_rev or rev_iso,
            "warnings": storage_warnings,
        }

    # Check existing current doc so a legacy 2013 I:\ file never demotes a newer 2024+ GHS PDF
    current_doc = conn.execute(
        "SELECT * FROM safety_sds_documents WHERE chemical_id = ? AND is_current = 1 ORDER BY id DESC LIMIT 1",
        (chemical_id,),
    ).fetchone()

    make_current = 1
    supersedes_id = None
    if current_doc:
        curr_date = _parse_flexible_date(current_doc["sds_revision_date"])
        new_date = _parse_flexible_date(rev_iso)
        if not allow_downgrade and curr_date and new_date and new_date < curr_date and current_doc["is_ghs_16_section"] >= is_ghs:
            make_current = 0
        elif not allow_downgrade and current_doc["is_ghs_16_section"] == 1 and is_ghs == 0 and (not new_date or not curr_date or new_date <= curr_date):
            make_current = 0
        else:
            supersedes_id = current_doc["id"]
            supersede_retain = _add_years_iso(date.today(), RETENTION_YEARS)
            conn.execute(
                """
                UPDATE safety_sds_documents
                SET is_current = 0,
                    retention_until_date = COALESCE(NULLIF(retention_until_date, ''), ?)
                WHERE id = ?
                """,
                (supersede_retain, current_doc["id"]),
            )
            _log_audit(
                conn,
                chemical_id,
                current_doc["id"],
                "REVISION_SUPERSEDED",
                uploaded_by,
                f"Locked prior revision {current_doc['filename']} ({current_doc['sds_revision_date'] or 'undated'}) until {supersede_retain}.",
            )

    doc_retain = _add_years_iso(date.today(), RETENTION_YEARS)
    cur = conn.execute(
        """
        INSERT INTO safety_sds_documents (
            chemical_id, filename, stored_rel_path, source_legacy_path,
            sha256_hash, file_size_bytes, mime_type, sds_revision_date,
            effective_date, document_type, is_ghs_16_section, is_current,
            supersedes_doc_id, source_url, notes, retention_until_date, uploaded_by
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            chemical_id,
            _sanitize_filename(filename),
            rel_path,
            source_legacy_path,
            sha256_hash,
            len(raw_bytes),
            "application/pdf" if filename.lower().endswith(".pdf") else "application/octet-stream",
            rev_iso,
            date.today().isoformat(),
            effective_doc_type,
            is_ghs,
            make_current,
            supersedes_id,
            source_url,
            notes,
            doc_retain,
            uploaded_by,
        ),
    )
    new_doc_id = cur.lastrowid

    if make_current:
        new_cas = chem["cas_number"]
        if (not new_cas or "Pending" in new_cas) and extracted["cas_number"]:
            new_cas = extracted["cas_number"]
        new_sig = chem["signal_word"] or extracted["signal_word"]
        new_haz = chem["hazards_summary"]
        if (not new_haz or "Imported from legacy" in new_haz) and extracted["hazards_summary"]:
            new_haz = extracted["hazards_summary"]
        conn.execute(
            """
            UPDATE safety_sds_chemicals
            SET active_document_id = ?,
                ghs_compliant = ?,
                cas_number = ?,
                signal_word = COALESCE(NULLIF(?, ''), signal_word),
                hazards_summary = COALESCE(NULLIF(?, ''), hazards_summary),
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (new_doc_id, is_ghs, new_cas, new_sig, new_haz, chemical_id),
        )

    _log_audit(
        conn,
        chemical_id,
        new_doc_id,
        "DOCUMENT_UPLOADED",
        uploaded_by,
        f"Attached {filename} (Rev {rev_iso or 'Undated'}, type={effective_doc_type}, current={bool(make_current)}).",
    )

    if commit:
        conn.commit()

    return {
        "duplicate": False,
        "document_id": new_doc_id,
        "filename": _sanitize_filename(filename),
        "sds_revision_date": rev_iso,
        "document_type": effective_doc_type,
        "is_ghs_16_section": is_ghs,
        "is_current": make_current,
        "sha256_hash": sha256_hash,
        "warnings": storage_warnings,
    }


# Known filename/keyword rules mapping physical I:\ files to SEED catalog numbers or chemical names
_LEGACY_FILE_HINTS: list[tuple[str, str]] = [
    ("FSH148932", "1489-1"),
    ("PH_1_BUFFER", "1489-1"),
    ("FSH162532", "16251"),
    ("BUFFER_PH_13", "16251"),
    ("FSH224816", "224816"),
    ("50000", "224816"),
    ("FSHS04145", "313442041"),
    ("BUTANE_FUEL_BOTTLE", "313442041"),
    ("FSH11155", "AC423790025"),
    ("HYDROCHLORIC_ACID", "AC423790025"),
    ("FSHS516", "805016"),
    ("LNA_SDS_LIME_KILN_DUST", "LKD-LHOIST"),
    ("DMI-SDS-AKP", "AKP-SILO"),
    ("SODIUM METABISULFITE BASF", "NA2S2O5-BASF"),
    ("MAGOX 98HR", "MAGOX-98HR"),
    ("MMAGOX_MAGNESIUM", "MAGOX-98HR"),
]


def _match_chemical_for_legacy_file(rel_path: str, chem_rows: list[Any]) -> int | None:
    rel_u = rel_path.upper()
    by_cat = {_normalize_catalog(r["catalog_number"]): r["id"] for r in chem_rows if r["catalog_number"]}
    for token, target_cat in _LEGACY_FILE_HINTS:
        if token in rel_u:
            cid = by_cat.get(_normalize_catalog(target_cat))
            if cid:
                return cid

    norm_stem = _normalize_name(os.path.splitext(os.path.basename(rel_path))[0])
    for r in chem_rows:
        rn = _normalize_name(r["chemical_name"])
        cat = _normalize_catalog(r["catalog_number"])
        if cat and len(cat) >= 5 and cat in re.sub(r"[^A-Z0-9]", "", rel_u):
            return r["id"]
        if len(rn) >= 6 and rn in norm_stem:
            return r["id"]
    return None


def import_i_drive_msds_archive(
    conn,
    i_drive_root: str | None = None,
    copy_docs: bool = True,
    actor_initials: str = "System",
    commit: bool = True,
) -> dict[str, Any]:
    """Import legacy Excel HazCom inventory + attached I:\\ documents into Safety 30-Yr Archive."""
    root = os.path.abspath(i_drive_root or get_i_drive_msds_root())
    if not os.path.isdir(root):
        return {
            "available": False,
            "root": root,
            "files_scanned": 0,
            "active_matched_docs": 0,
            "archived_chemicals_added": 0,
            "archived_docs_attached": 0,
            "warnings": [f"Directory not accessible: {root}"],
        }

    # 1. Discover valid SDS/MSDS documents under root (skipping LISTS ARCHIVES & homeland lists)
    discovered_files: list[dict[str, str]] = []
    for cur_root, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d.upper() not in ("LISTS ARCHIVES", "DEPT_HOMELAND_SECURITY") and not d.endswith("_files")]
        for fn in sorted(files):
            ext = os.path.splitext(fn)[1].lower()
            if ext in SUPPORTED_DOC_EXTENSIONS and fn.lower() != "thumbs.db":
                full = os.path.join(cur_root, fn)
                discovered_files.append({
                    "full_path": full,
                    "rel_path": os.path.relpath(full, root),
                    "filename": fn,
                })

    active_matched_docs = 0
    archived_chemicals_added = 0
    archived_docs_attached = 0
    matched_file_paths: set[str] = set()

    chem_rows = conn.execute("SELECT * FROM safety_sds_chemicals").fetchall()

    # 2. Match discovered I:\ documents to active/seeded chemicals first
    for fmeta in discovered_files:
        chem_id = _match_chemical_for_legacy_file(fmeta["rel_path"], chem_rows)
        if chem_id:
            if copy_docs:
                with open(fmeta["full_path"], "rb") as fh:
                    raw = fh.read()
                res = attach_sds_document_bytes(
                    conn,
                    chemical_id=chem_id,
                    filename=fmeta["filename"],
                    raw_bytes=raw,
                    uploaded_by=actor_initials,
                    source_legacy_path=fmeta["full_path"],
                    notes=f"Imported from I:\\ legacy path: {fmeta['rel_path']}",
                    commit=False,
                )
                if not res.get("duplicate"):
                    active_matched_docs += 1
            matched_file_paths.add(fmeta["full_path"])

    # 3. Parse BL HazCom MSDS Chemical Inventory LABORATORY_SITE.xlsx into 30-Yr Archive
    excel_path = os.path.join(root, HAZCOM_EXCEL_FILENAME)
    existing_archived_keys = {
        (_normalize_name(r["chemical_name"]), _normalize_name(r["location_detail"]))
        for r in conn.execute("SELECT chemical_name, location_detail FROM safety_sds_chemicals").fetchall()
    }
    active_norm_names = [
        (_normalize_name(r["chemical_name"]), r["id"])
        for r in conn.execute("SELECT id, chemical_name FROM safety_sds_chemicals WHERE status='ACTIVE'").fetchall()
    ]

    if os.path.isfile(excel_path):
        wb = openpyxl.load_workbook(excel_path, data_only=True, read_only=True)
        if "MSDS INVENTORY" in wb.sheetnames:
            ws = wb["MSDS INVENTORY"]
            for row in ws.iter_rows(min_row=7, max_col=13, values_only=True):
                raw_name = str(row[0] or "").strip()
                if not raw_name:
                    continue
                mfg = str(row[1] or "").strip() or "Legacy Vendor"
                msds_dt = _parse_flexible_date(row[2])
                ghs_flag = 1 if str(row[4] or "").strip().upper() == "Y" else 0
                raw_loc = str(row[5] or "").strip() or "BL Site"
                sig_word = str(row[6] or "").strip().upper()
                if sig_word not in ("DANGER", "WARNING"):
                    sig_word = ""
                nfpa_h = _safe_opt_int(row[7])
                nfpa_f = _safe_opt_int(row[8])
                nfpa_r = _safe_opt_int(row[9])
                nfpa_o = str(row[10] or "").strip()[:12]
                amt = str(row[11] or "").strip()
                qty = str(row[12] or "").strip()

                norm_n = _normalize_name(raw_name)
                norm_loc = _normalize_name(raw_loc)
                if (norm_n, norm_loc) in existing_archived_keys:
                    continue

                # Avoid duplicating exact active chemical name already seeded cleanly unless clearly distinct legacy bottle
                is_active_dup = False
                for act_n, _aid in active_norm_names:
                    if act_n and (act_n == norm_n or (len(act_n) >= 8 and act_n in norm_n and "REMOVED" not in raw_loc.upper())):
                        is_active_dup = True
                        break
                if is_active_dup:
                    continue

                dept = _map_legacy_location_to_dept(raw_loc)
                first_used = msds_dt.isoformat() if msds_dt else "2013-01-01"
                last_used = "2023-10-17" if "REMOVED" not in raw_loc.upper() and qty not in ("0", "") else (msds_dt.isoformat() if msds_dt else "2018-01-01")
                retain_until = _add_years_iso(last_used, RETENTION_YEARS)

                cur = conn.execute(
                    """
                    INSERT INTO safety_sds_chemicals (
                        chemical_name, product_code, catalog_number, cas_number, manufacturer,
                        department, location_detail, qty_on_hand, uom,
                        signal_word, nfpa_h, nfpa_f, nfpa_r, nfpa_other,
                        ghs_compliant, is_article, hazards_summary, vendor_lookup_url,
                        status, first_used_date, last_used_date, retired_date,
                        retention_until_date, source_system, notes
                    ) VALUES (?, '', '', 'See Historical PDF', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, 'ARCHIVED', ?, ?, ?, ?, 'I_DRIVE_HAZCOM', ?)
                    """,
                    (
                        raw_name,
                        mfg,
                        dept,
                        raw_loc,
                        qty or "Legacy",
                        amt or "EA",
                        sig_word,
                        nfpa_h,
                        nfpa_f,
                        nfpa_r,
                        nfpa_o,
                        ghs_flag,
                        f"Imported from legacy HazCom inventory ({raw_loc}, MSDS Date: {msds_dt.isoformat() if msds_dt else 'Unknown'}).",
                        _vendor_lookup_url(raw_name, "", mfg),
                        first_used,
                        last_used,
                        last_used,
                        retain_until,
                        f"Legacy HazCom Excel index row; archived under 8 CCR § 3204 retention.",
                    ),
                )
                new_chem_id = cur.lastrowid
                existing_archived_keys.add((norm_n, norm_loc))
                archived_chemicals_added += 1

                # Check unmatched files on I:\ that match this legacy name
                for fmeta in discovered_files:
                    if fmeta["full_path"] in matched_file_paths:
                        continue
                    stem_norm = _normalize_name(os.path.splitext(fmeta["filename"])[0])
                    name_tokens = [t for t in norm_n.split() if len(t) >= 4]
                    if name_tokens and sum(1 for t in name_tokens[:3] if t in stem_norm) >= min(2, len(name_tokens)):
                        if copy_docs:
                            with open(fmeta["full_path"], "rb") as fh:
                                raw = fh.read()
                            res = attach_sds_document_bytes(
                                conn,
                                chemical_id=new_chem_id,
                                filename=fmeta["filename"],
                                raw_bytes=raw,
                                sds_revision_date=msds_dt.isoformat() if msds_dt else "",
                                uploaded_by=actor_initials,
                                source_legacy_path=fmeta["full_path"],
                                notes=f"Matched legacy HazCom file {fmeta['rel_path']}.",
                                commit=False,
                            )
                            if not res.get("duplicate"):
                                archived_docs_attached += 1
                        matched_file_paths.add(fmeta["full_path"])
        wb.close()

    # 4. Preserve any remaining orphaned files from I:\ as standalone Archived 30-Yr vault items
    if copy_docs:
        existing_hashes = {
            r["sha256_hash"]
            for r in conn.execute("SELECT sha256_hash FROM safety_sds_documents WHERE sha256_hash != ''").fetchall()
        }
        for fmeta in discovered_files:
            if fmeta["full_path"] in matched_file_paths:
                continue
            with open(fmeta["full_path"], "rb") as fh:
                raw = fh.read()
            f_hash = hashlib.sha256(raw).hexdigest()
            if f_hash in existing_hashes:
                continue
            clean_title = os.path.splitext(fmeta["filename"])[0].replace("_", " ").strip()
            meta = extract_sds_pdf_metadata(raw, filename=fmeta["filename"])
            rev_iso = meta["sds_revision_date"] or "2015-01-01"
            retain_until = _add_years_iso(rev_iso, RETENTION_YEARS)
            cur = conn.execute(
                """
                INSERT INTO safety_sds_chemicals (
                    chemical_name, catalog_number, cas_number, manufacturer,
                    department, location_detail, qty_on_hand, uom,
                    signal_word, ghs_compliant, is_article, hazards_summary,
                    vendor_lookup_url, status, first_used_date, last_used_date,
                    retired_date, retention_until_date, source_system
                ) VALUES (?, '', ?, 'Legacy I:\\ Archive', ?, ?, 'Archived', 'DOC', ?, ?, ?, ?, ?, 'ARCHIVED', ?, ?, ?, ?, 'I_DRIVE_ORPHAN_DOC')
                """,
                (
                    clean_title[:140],
                    meta["cas_number"] or "See PDF",
                    _map_legacy_location_to_dept(fmeta["rel_path"]),
                    f"I:\\MSDS_CHEM_INVENTORY\\{fmeta['rel_path']}",
                    meta["signal_word"],
                    meta["is_ghs_16_section"],
                    1 if meta["document_type"] == "ARTICLE_INFO" else 0,
                    meta["hazards_summary"] or f"Historical sheet imported from {fmeta['rel_path']}.",
                    _vendor_lookup_url(clean_title, "", ""),
                    rev_iso,
                    rev_iso,
                    rev_iso,
                    retain_until,
                ),
            )
            orphan_id = cur.lastrowid
            res = attach_sds_document_bytes(
                conn,
                chemical_id=orphan_id,
                filename=fmeta["filename"],
                raw_bytes=raw,
                sds_revision_date=rev_iso,
                uploaded_by=actor_initials,
                source_legacy_path=fmeta["full_path"],
                notes=f"Archived orphaned document from I:\\ ({fmeta['rel_path']}).",
                commit=False,
            )
            if not res.get("duplicate"):
                archived_docs_attached += 1
            archived_chemicals_added += 1
            existing_hashes.add(f_hash)

    _log_audit(
        conn,
        None,
        None,
        "I_DRIVE_IMPORTED",
        actor_initials,
        f"Scanned {len(discovered_files)} files: matched {active_matched_docs} active docs, archived {archived_chemicals_added} historical entries.",
    )
    if commit:
        conn.commit()

    return {
        "available": True,
        "root": root,
        "files_scanned": len(discovered_files),
        "active_matched_docs": active_matched_docs,
        "archived_chemicals_added": archived_chemicals_added,
        "archived_docs_attached": archived_docs_attached,
        "warnings": [],
    }


def _safe_opt_int(val: Any) -> int | None:
    if val is None or str(val).strip() == "":
        return None
    try:
        return int(float(val))
    except (TypeError, ValueError):
        return None


def archive_chemical(
    conn,
    chemical_id: int,
    last_used_date: str = "",
    actor_initials: str = "User",
    notes: str = "",
    commit: bool = True,
) -> dict[str, Any]:
    """Move an active chemical into Not In Use / 30-Yr Archive (8 CCR § 3204 Option B)."""
    chem = conn.execute("SELECT * FROM safety_sds_chemicals WHERE id = ?", (chemical_id,)).fetchone()
    if not chem:
        raise ValueError(f"Chemical ID {chemical_id} not found.")

    used_dt = _parse_flexible_date(last_used_date) or date.today()
    used_iso = used_dt.isoformat()
    retain_until = _add_years_iso(used_dt, RETENTION_YEARS)
    first_used = chem["first_used_date"] or used_iso

    conn.execute(
        """
        UPDATE safety_sds_chemicals
        SET status = 'ARCHIVED',
            first_used_date = ?,
            last_used_date = ?,
            retired_date = ?,
            retention_until_date = ?,
            notes = CASE WHEN ? != '' THEN ? ELSE notes END,
            updated_at = CURRENT_TIMESTAMP
        WHERE id = ?
        """,
        (first_used, used_iso, used_iso, retain_until, notes.strip(), notes.strip(), chemical_id),
    )
    conn.execute(
        """
        UPDATE safety_sds_documents
        SET retention_until_date = ?
        WHERE chemical_id = ?
        """,
        (retain_until, chemical_id),
    )
    _log_audit(
        conn,
        chemical_id,
        None,
        "ARCHIVED",
        actor_initials,
        f"Marked {chem['chemical_name']} Not In Use as of {used_iso}; retain until {retain_until}.",
    )
    if commit:
        conn.commit()
    return {"chemical_id": chemical_id, "status": "ARCHIVED", "last_used_date": used_iso, "retention_until_date": retain_until}


def restore_chemical_to_active(
    conn,
    chemical_id: int,
    actor_initials: str = "User",
    notes: str = "",
    commit: bool = True,
) -> dict[str, Any]:
    """Restore an archived chemical back to the Active Shift Inventory without removing historical PDFs."""
    chem = conn.execute("SELECT * FROM safety_sds_chemicals WHERE id = ?", (chemical_id,)).fetchone()
    if not chem:
        raise ValueError(f"Chemical ID {chemical_id} not found.")

    conn.execute(
        """
        UPDATE safety_sds_chemicals
        SET status = 'ACTIVE',
            last_used_date = 'Active',
            retired_date = '',
            retention_until_date = 'Active (+30y)',
            notes = CASE WHEN ? != '' THEN ? ELSE notes END,
            updated_at = CURRENT_TIMESTAMP
        WHERE id = ?
        """,
        (notes.strip(), notes.strip(), chemical_id),
    )
    _log_audit(
        conn,
        chemical_id,
        None,
        "RESTORED",
        actor_initials,
        f"Restored {chem['chemical_name']} from 30-Yr Archive back to Active Inventory.",
    )
    if commit:
        conn.commit()
    return {"chemical_id": chemical_id, "status": "ACTIVE"}


def upsert_chemical(conn, data: dict[str, Any], actor_initials: str = "User", commit: bool = True) -> dict[str, Any]:
    """Create or update a chemical record from the Safety Portal form."""
    chem_name = (data.get("chemical_name") or "").strip()
    if not chem_name:
        raise ValueError("Chemical name is required.")

    chem_id = _safe_opt_int(data.get("id"))
    dept = (data.get("department") or "LAB").strip().upper()
    loc = (data.get("location_detail") or dept).strip()
    cat = (data.get("catalog_number") or "").strip()
    cas = (data.get("cas_number") or "Pending").strip()
    mfg = (data.get("manufacturer") or "Vendor TBD").strip()
    qty = str(data.get("qty_on_hand") if data.get("qty_on_hand") is not None else "Active").strip()
    uom = (data.get("uom") or "EA").strip()
    sig = (data.get("signal_word") or "").strip().upper()
    is_article = 1 if int(data.get("is_article") or 0) else 0
    hazards = (data.get("hazards_summary") or "").strip()
    lookup_url = (data.get("vendor_lookup_url") or "").strip() or _vendor_lookup_url(chem_name, cat, mfg)
    first_used = (data.get("first_used_date") or "").strip() or date.today().isoformat()

    if chem_id:
        conn.execute(
            """
            UPDATE safety_sds_chemicals
            SET chemical_name = ?,
                catalog_number = ?,
                cas_number = ?,
                manufacturer = ?,
                department = ?,
                location_detail = ?,
                qty_on_hand = ?,
                uom = ?,
                signal_word = ?,
                nfpa_h = ?,
                nfpa_f = ?,
                nfpa_r = ?,
                nfpa_other = ?,
                is_article = ?,
                hazards_summary = ?,
                vendor_lookup_url = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (
                chem_name, cat, cas, mfg, dept, loc, qty, uom, sig,
                _safe_opt_int(data.get("nfpa_h")),
                _safe_opt_int(data.get("nfpa_f")),
                _safe_opt_int(data.get("nfpa_r")),
                (data.get("nfpa_other") or "").strip(),
                is_article, hazards, lookup_url, chem_id,
            ),
        )
        _log_audit(conn, chem_id, None, "UPDATED", actor_initials, f"Updated chemical metadata for {chem_name}.")
    else:
        cur = conn.execute(
            """
            INSERT INTO safety_sds_chemicals (
                chemical_name, product_code, catalog_number, cas_number, manufacturer,
                department, location_detail, qty_on_hand, uom,
                signal_word, nfpa_h, nfpa_f, nfpa_r, nfpa_other,
                ghs_compliant, is_article, hazards_summary, vendor_lookup_url,
                status, first_used_date, last_used_date, retention_until_date, source_system
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, 'ACTIVE', ?, 'Active', 'Active (+30y)', 'MANUAL')
            """,
            (
                chem_name,
                (data.get("product_code") or cat[:20] or "MANUAL").strip(),
                cat, cas, mfg, dept, loc, qty, uom, sig,
                _safe_opt_int(data.get("nfpa_h")),
                _safe_opt_int(data.get("nfpa_f")),
                _safe_opt_int(data.get("nfpa_r")),
                (data.get("nfpa_other") or "").strip(),
                is_article, hazards or "Pending SDS review.", lookup_url, first_used,
            ),
        )
        chem_id = cur.lastrowid
        _log_audit(conn, chem_id, None, "CREATED", actor_initials, f"Manually added active chemical {chem_name} ({dept}).")

    if commit:
        conn.commit()
    return {"id": chem_id, "chemical_name": chem_name}


def _classify_sds_state(chem_row: Any, current_doc: Any, today_d: date) -> tuple[str, str]:
    """Compute canonical SDS readiness state: CURRENT, ARTICLE_INFO, OUTDATED, or MISSING."""
    if not current_doc:
        if chem_row["is_article"]:
            return "ARTICLE_INFO", "OSHA Article (SDS Exempt)"
        return "MISSING", "No PDF Attached"

    if chem_row["is_article"] or current_doc["document_type"] == "ARTICLE_INFO":
        return "ARTICLE_INFO", "OSHA Article (SDS Exempt — Info Sheet Attached)"

    if current_doc["document_type"] == "LEGACY_MSDS" or not current_doc["is_ghs_16_section"]:
        return "OUTDATED", "Legacy Pre-GHS MSDS"

    rev_d = _parse_flexible_date(current_doc["sds_revision_date"])
    if rev_d and (today_d - rev_d).days > (OUTDATED_AGE_YEARS * 365):
        return "OUTDATED", f"Review >{OUTDATED_AGE_YEARS} Yrs ({rev_d.year})"

    return "CURRENT", "Current 16-Sec GHS"


def _serialize_chemical(chem_row: Any, docs: list[Any], today_d: date) -> dict[str, Any]:
    doc_dicts = [dict(d) for d in docs]
    current_doc = next((d for d in doc_dicts if d["is_current"] == 1), None)
    sds_state, state_label = _classify_sds_state(chem_row, current_doc, today_d)

    out = dict(chem_row)
    out["docs"] = doc_dicts
    out["current_doc"] = current_doc
    out["sds_state"] = sds_state
    out["sds_state_label"] = state_label
    out["sds_revision_date"] = current_doc["sds_revision_date"] if current_doc else ""
    out["doc_count"] = len(doc_dicts)
    out["superseded_count"] = sum(1 for d in doc_dicts if d["is_current"] == 0)
    out["has_lab_link"] = bool(out.get("lab_inventory_item_id"))
    if not out.get("vendor_lookup_url"):
        out["vendor_lookup_url"] = _vendor_lookup_url(
            out["chemical_name"], out.get("catalog_number", ""), out.get("manufacturer", "")
        )
    return out


def get_chemical_detail(conn, chemical_id: int) -> dict[str, Any] | None:
    chem = conn.execute("SELECT * FROM safety_sds_chemicals WHERE id = ?", (chemical_id,)).fetchone()
    if not chem:
        return None
    docs = conn.execute(
        "SELECT * FROM safety_sds_documents WHERE chemical_id = ? ORDER BY is_current DESC, id DESC",
        (chemical_id,),
    ).fetchall()
    return _serialize_chemical(chem, docs, date.today())


def get_safety_sds_dashboard_data(
    conn,
    search: str = "",
    dept: str = "ALL",
    state: str = "ALL",
) -> dict[str, Any]:
    """Build KPI summary, active SDS rows, 30-Yr archive rows, gap queue, and recent audit logs."""
    today_d = date.today()
    chem_rows = conn.execute(
        "SELECT * FROM safety_sds_chemicals ORDER BY CASE status WHEN 'ACTIVE' THEN 0 ELSE 1 END, department ASC, chemical_name ASC"
    ).fetchall()
    doc_rows = conn.execute(
        "SELECT * FROM safety_sds_documents ORDER BY is_current DESC, sds_revision_date DESC, id DESC"
    ).fetchall()

    docs_by_chem: dict[int, list[Any]] = {}
    for d in doc_rows:
        docs_by_chem.setdefault(d["chemical_id"], []).append(d)

    all_serialized = [_serialize_chemical(c, docs_by_chem.get(c["id"], []), today_d) for c in chem_rows]

    active_all = [c for c in all_serialized if c["status"] == "ACTIVE"]
    archived_all = [c for c in all_serialized if c["status"] == "ARCHIVED"]
    gaps_all = [c for c in active_all if c["sds_state"] in ("MISSING", "OUTDATED")]

    # Compute KPI strip from unfiltered full populations
    current_count = sum(1 for c in active_all if c["sds_state"] in ("CURRENT", "ARTICLE_INFO"))
    active_count = len(active_all)
    gap_count = len(gaps_all)
    archived_count = len(archived_all)
    current_pct = round((current_count / active_count) * 100) if active_count else 0

    q = (search or "").strip().lower()
    dept_u = (dept or "ALL").strip().upper()
    state_u = (state or "ALL").strip().upper()

    def _matches(row: dict[str, Any], apply_state: bool = True) -> bool:
        if dept_u != "ALL" and row["department"].upper() != dept_u:
            return False
        if apply_state and state_u != "ALL":
            if state_u == "CURRENT" and row["sds_state"] not in ("CURRENT", "ARTICLE_INFO"):
                return False
            elif state_u != "CURRENT" and row["sds_state"] != state_u:
                return False
        if q:
            hay = " ".join([
                row["chemical_name"],
                row["manufacturer"],
                row["catalog_number"],
                row["cas_number"],
                row["department"],
                row["location_detail"],
            ]).lower()
            if q not in hay:
                return False
        return True

    filtered_active = [c for c in active_all if _matches(c, apply_state=True)]
    filtered_archived = [c for c in archived_all if _matches(c, apply_state=False)]
    filtered_gaps = [c for c in gaps_all if _matches(c, apply_state=False)]

    audit_rows = [
        dict(a)
        for a in conn.execute(
            "SELECT * FROM safety_sds_audit_log ORDER BY id DESC LIMIT 25"
        ).fetchall()
    ]

    return {
        "kpi": {
            "active_count": active_count,
            "current_count": current_count,
            "current_pct": current_pct,
            "gap_count": gap_count,
            "archived_count": archived_count,
            "total_documents": len(doc_rows),
        },
        "active": filtered_active,
        "archived": filtered_archived,
        "gaps": filtered_gaps,
        "audit_log": audit_rows,
        "i_drive_root": get_i_drive_msds_root(),
    }


def export_safety_sds_excel(conn) -> bytes:
    """Generate a 4-sheet Cal/OSHA (8 CCR § 5194 / § 3204) & OSHA Compliance Binder Excel workbook."""
    data = get_safety_sds_dashboard_data(conn)
    wb = openpyxl.Workbook()

    hdr_fill = PatternFill(start_color="1B202A", end_color="1B202A", fill_type="solid")
    sub_fill = PatternFill(start_color="970000", end_color="970000", fill_type="solid")
    hdr_font = Font(color="FFFFFF", bold=True, size=10)
    title_font = Font(color="FFFFFF", bold=True, size=12)
    thin_border = Border(
        left=Side(style="thin", color="CBD5E1"),
        right=Side(style="thin", color="CBD5E1"),
        top=Side(style="thin", color="CBD5E1"),
        bottom=Side(style="thin", color="CBD5E1"),
    )

    def _style_sheet(ws, title: str, headers: list[str], rows: list[list[Any]]) -> None:
        ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=len(headers))
        c1 = ws.cell(1, 1, title)
        c1.fill = sub_fill
        c1.font = title_font
        c1.alignment = Alignment(horizontal="left", vertical="center")
        ws.row_dimensions[1].height = 24

        for idx, h in enumerate(headers, start=1):
            hc = ws.cell(2, idx, h)
            hc.fill = hdr_fill
            hc.font = hdr_font
            hc.alignment = Alignment(horizontal="left", vertical="center")
        ws.row_dimensions[2].height = 20

        for r_idx, row_vals in enumerate(rows, start=3):
            for c_idx, val in enumerate(row_vals, start=1):
                cell = ws.cell(r_idx, c_idx, val)
                cell.border = thin_border
                cell.alignment = Alignment(vertical="top", wrap_text=True)

        for col_idx in range(1, len(headers) + 1):
            col_letter = openpyxl.utils.get_column_letter(col_idx)
            max_len = max(
                [len(str(ws.cell(r, col_idx).value or "")) for r in range(2, min(len(rows) + 3, 250))] + [12]
            )
            ws.column_dimensions[col_letter].width = min(max_len + 4, 46)
        ws.freeze_panes = "A3"

    # Sheet 1: Active Inventory (8 CCR § 5194)
    ws1 = wb.active
    ws1.title = "Active Inventory"
    s1_headers = [
        "ID", "Chemical Name", "Manufacturer", "Catalog #", "CAS #",
        "Department", "Location", "Qty", "UOM", "Signal Word",
        "H/F/R/O", "SDS Status", "Current SDS Date", "Attached File",
    ]
    s1_rows = [
        [
            r["id"], r["chemical_name"], r["manufacturer"], r["catalog_number"], r["cas_number"],
            r["department"], r["location_detail"], r["qty_on_hand"], r["uom"], r["signal_word"] or "None",
            f"{r.get('nfpa_h', '-')}/{r.get('nfpa_f', '-')}/{r.get('nfpa_r', '-')}/{r.get('nfpa_other') or '-'}",
            r["sds_state_label"], r["sds_revision_date"] or "Missing",
            r["current_doc"]["filename"] if r.get("current_doc") else "None",
        ]
        for r in data["active"]
    ]
    _style_sheet(ws1, "68BL Buttonwillow — Active Chemical Inventory (Cal/OSHA 8 CCR § 5194 / 29 CFR 1910.1200)", s1_headers, s1_rows)

    # Sheet 2: Not In Use / 30-Yr Archive (8 CCR § 3204 Option B Log)
    ws2 = wb.create_sheet("Not In Use - 30 Yr Archive")
    s2_headers = [
        "ID", "Historical Chemical", "CAS #", "Manufacturer", "Where Used (Dept / Location)",
        "First Used", "Last Used / Retired", "Retain Until (30 Yr)", "Archived PDF Count", "Source",
    ]
    s2_rows = [
        [
            r["id"], r["chemical_name"], r["cas_number"], r["manufacturer"],
            f"{r['department']} — {r['location_detail']}",
            r["first_used_date"], r["last_used_date"], r["retention_until_date"],
            r["doc_count"], r["source_system"],
        ]
        for r in data["archived"]
    ]
    _style_sheet(ws2, "68BL Buttonwillow — 30-Year Chemical Exposure & SDS Retention Log (8 CCR § 3204 / 29 CFR 1910.1020)", s2_headers, s2_rows)

    # Sheet 3: Full SDS Revision Vault (Option A)
    ws3 = wb.create_sheet("SDS Revision Vault (30-Yr)")
    doc_join_rows = conn.execute(
        """
        SELECT d.*, c.chemical_name, c.department, c.status AS chem_status
        FROM safety_sds_documents d
        JOIN safety_sds_chemicals c ON c.id = d.chemical_id
        ORDER BY d.chemical_id ASC, d.is_current DESC, d.id DESC
        """
    ).fetchall()
    s3_headers = [
        "Doc ID", "Chem ID", "Chemical Name", "Dept", "Chem Status",
        "Filename", "Doc Type", "Current?", "Revision Date",
        "Retain Until", "SHA-256 (Prefix)", "Vault Path",
    ]
    s3_rows = [
        [
            d["id"], d["chemical_id"], d["chemical_name"], d["department"], d["chem_status"],
            d["filename"], d["document_type"], "CURRENT" if d["is_current"] else "SUPERSEDED",
            d["sds_revision_date"] or "Undated", d["retention_until_date"],
            (d["sha256_hash"] or "")[:16], d["stored_rel_path"],
        ]
        for d in doc_join_rows
    ]
    _style_sheet(ws3, "68BL Buttonwillow — Immutable SDS Revision Vault (Non-Destructive 30-Year Archive)", s3_headers, s3_rows)

    # Sheet 4: Audit Log
    ws4 = wb.create_sheet("Regulatory Audit Log")
    audit_all = conn.execute("SELECT * FROM safety_sds_audit_log ORDER BY id DESC LIMIT 500").fetchall()
    s4_headers = ["Timestamp", "Action", "Chem ID", "Doc ID", "Actor", "Details"]
    s4_rows = [
        [a["created_at"], a["action_type"], a["chemical_id"], a["document_id"], a["actor_initials"], a["details"]]
        for a in audit_all
    ]
    _style_sheet(ws4, "68BL Buttonwillow — HazCom Audit & Sync Trail", s4_headers, s4_rows)

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf.getvalue()
