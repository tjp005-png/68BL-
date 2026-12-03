"""Populate 68BL Safety SDS vault from read-only I:\\ archive and verified public HTTPS vendor PDFs.

Never bypasses logins, paywalls, or anti-bot checks. Only publicly accessible 200 application/pdf
responses validated via %PDF- magic header and pypdf extraction are stored.
"""

from __future__ import annotations

import argparse
import io
import logging
import os
import sys
import urllib.request
from contextlib import closing

from pypdf import PdfReader

APP_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if APP_ROOT not in sys.path:
    sys.path.insert(0, APP_ROOT)

logging.getLogger("pypdf").setLevel(logging.ERROR)

# Curated canonical public manufacturer SDS PDFs keyed by catalog_number -> (filename, url, expected_keyword)
PUBLIC_VENDOR_SDS_SOURCES: dict[str, tuple[str, str, str]] = {
    "AC424520025": (
        "Fisher_Sulfuric_Acid_AC424520025_SDS.pdf",
        "https://www.fishersci.com/store/msds?partNumber=AC424520025&countryCode=US&language=en",
        "sulfuric",
    ),
    "AC423790025": (
        "Fisher_Hydrochloric_Acid_AC423790025_SDS.pdf",
        "https://www.fishersci.com/store/msds?partNumber=AC423790025&countryCode=US&language=en",
        "hydrochloric",
    ),
    "AC424420250": (
        "Fisher_Sodium_Sulfide_Nonahydrate_AC424420250_SDS.pdf",
        "https://www.fishersci.com/store/msds?partNumber=AC424420250&countryCode=US&language=en",
        "sulfide",
    ),
    "18613676": (
        "Fisher_Sodium_Hypochlorite_5pct_SS2901_SDS.pdf",
        "https://www.fishersci.com/store/msds?partNumber=SS2901&countryCode=US&language=en",
        "hypochlorite",
    ),
    "93281": (
        "Fisher_Conductivity_Std_093281_SDS.pdf",
        "https://www.fishersci.com/store/msds?partNumber=093281&countryCode=US&language=en",
        "chloride",
    ),
    "25434": (
        "Ricca_Cyanide_Standard_1000ppm_R2543000_SDS.pdf",
        "https://www.riccachemical.com/WebsiteDocuments/SDS/R2543000.pdf",
        "cyanide",
    ),
    "AC158775000": (
        "Fisher_p_Xylene_AC158775000_SDS.pdf",
        "https://www.fishersci.com/store/msds?partNumber=AC158775000&countryCode=US&language=en",
        "xylene",
    ),
    "I88100": (
        "Fisher_Ferric_Chloride_Hexahydrate_I88100_SDS.pdf",
        "https://www.fishersci.com/store/msds?partNumber=I88100&countryCode=US&language=en",
        "ferric",
    ),
    "I146500": (
        "Fisher_Ferrous_Sulfate_Heptahydrate_I146500_SDS.pdf",
        "https://www.fishersci.com/store/msds?partNumber=I146500&countryCode=US&language=en",
        "ferrous",
    ),
    "A181": (
        "Fisher_Acetone_ACS_A181_SDS.pdf",
        "https://www.fishersci.com/store/msds?partNumber=A181&countryCode=US&language=en",
        "acetone",
    ),
    "AC418770250": (
        "Fisher_Quinhydrone_AC418770250_SDS.pdf",
        "https://www.fishersci.com/store/msds?partNumber=AC418770250&countryCode=US&language=en",
        "quinhydrone",
    ),
    "819625": (
        "Ricca_Sulfuric_Acid_0.01N_R8196000_SDS.pdf",
        "https://www.riccachemical.com/WebsiteDocuments/SDS/R8196000.pdf",
        "sulfuric",
    ),
    "790032": (
        "Ricca_Sodium_Thiosulfate_0.025N_R7900000_SDS.pdf",
        "https://www.riccachemical.com/WebsiteDocuments/SDS/R7900000.pdf",
        "thiosulfate",
    ),
    "805016": (
        "Ricca_Starch_Indicator_1pct_R8050000_SDS.pdf",
        "https://www.riccachemical.com/WebsiteDocuments/SDS/R8050000.pdf",
        "starch",
    ),
    "397516": (
        "Ricca_Iodine_0.025N_R3975000_SDS.pdf",
        "https://www.riccachemical.com/WebsiteDocuments/SDS/R3975000.pdf",
        "iodine",
    ),
    "1489-1": (
        "Ricca_Buffer_pH_1_R1489000_SDS.pdf",
        "https://www.riccachemical.com/WebsiteDocuments/SDS/R1489000.pdf",
        "buffer",
    ),
    "14935": (
        "Ricca_Buffer_pH_2_R1493000_SDS.pdf",
        "https://www.riccachemical.com/WebsiteDocuments/SDS/R1493000.pdf",
        "buffer",
    ),
    "18609345": (
        "Ricca_Buffer_pH_7_R1550000_SDS.pdf",
        "https://www.riccachemical.com/WebsiteDocuments/SDS/R1550000.pdf",
        "buffer",
    ),
    "16155": (
        "Ricca_Buffer_pH_12_R1615000_SDS.pdf",
        "https://www.riccachemical.com/WebsiteDocuments/SDS/R1615000.pdf",
        "buffer",
    ),
    "16251": (
        "Ricca_Buffer_pH_13_R1625000_SDS.pdf",
        "https://www.riccachemical.com/WebsiteDocuments/SDS/R1625000.pdf",
        "buffer",
    ),
    "224816": (
        "Ricca_Conductivity_50000uS_R2248000_SDS.pdf",
        "https://www.riccachemical.com/WebsiteDocuments/SDS/R2248000.pdf",
        "conductivity",
    ),
    "224632": (
        "Ricca_Conductivity_10000uS_R2246000_SDS.pdf",
        "https://www.riccachemical.com/WebsiteDocuments/SDS/R2246000.pdf",
        "conductivity",
    ),
    "LC187891": (
        "AquaPhoenix_Conductivity_15000uS_SDS.pdf",
        "https://media.coreandmain.com/mdm/Original/10049%5C112279_59362.pdf",
        "potassium chloride",
    ),
    "722516": (
        "Ricca_NaCl_0.5078N_R7225000_SDS.pdf",
        "https://www.riccachemical.com/WebsiteDocuments/SDS/R7225000.pdf",
        "sodium chloride",
    ),
    "22289334": (
        "Swagelok_Snoop_Liquid_Leak_Detector_SDS.pdf",
        "https://www.swagelok.com/downloads/webcatalogs/en/sds-snoop-us.pdf",
        "snoop",
    ),
    "CALGASBWT-HCN": (
        "Calgaz_HCN_Balance_Nitrogen_SDS.pdf",
        "https://fs.hubspotusercontent00.net/hubfs/4113657/_ISC2021/Safety%20Sheets/18102149/SDS_50024_CalGaz_Mixture-Hydrogen-Cyanide_EN.pdf",
        "cyanide",
    ),
    "AW-68-55GAL": (
        "Chevron_Hydraulic_Oil_AW_68_SDS.pdf",
        "https://cglapps.chevron.com/sdspds/SDSDetailPage.aspx?docDataId=468886&docFormat=PDF",
        "hydraulic",
    ),
    "NA2S2O5-BASF": (
        "BASF_Sodium_Metabisulfite_USA_SDS.pdf",
        "https://download.basf.com/p1/000000000030042378_SDS_GEN_US/en/Sodium_Metabisulfite_non_food_grade_Safety_Data_Sheet_USA_English.pdf",
        "metabisulfite",
    ),
    "TSP-REAGENT": (
        "Thermo_Trisodium_Phosphate_AA13438_SDS.pdf",
        "https://www.fishersci.com/store/msds?partNumber=AA13438&productDescription=keyword&vendorId=VN00024248&countryCode=US&language=en",
        "phosphate",
    ),
    "MAGOX-98HR": (
        "PremierMagnesia_MAGOX_SDS.pdf",
        "https://www.premiermagnesia.com/wp-content/uploads/2026/05/MagOx-AG-Grade.pdf",
        "magnesium oxide",
    ),
    "CITRIC-50LB": (
        "Fisher_Citric_Acid_A940500_SDS.pdf",
        "https://www.fishersci.com/store/msds?partNumber=A940500&countryCode=US&language=en",
        "citric",
    ),
    "DEF-1GAL": (
        "Valvoline_Premium_Blue_DEF_SDS.pdf",
        "https://primeappearance.com/sites/default/files/2021-11/Premium%20Blue%20DEF%20Diesel%20Exhaust%20Fluid%2005-19-2017.pdf",
        "urea",
    ),
    "NAOH-10PCT-TR": (
        "Fisher_Sodium_Hydroxide_10pct_SS2551_SDS.pdf",
        "https://www.fishersci.com/store/msds?partNumber=SS2551&countryCode=US&language=en",
        "sodium hydroxide",
    ),
}


def fetch_public_pdf(url: str, expected_keyword: str = "") -> tuple[bytes | None, str]:
    """Download a publicly served PDF without bypassing any auth or anti-bot gates."""
    try:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "68BL-Safety-Workbench/1.0 (+internal-ehs-archive)"},
        )
        with urllib.request.urlopen(req, timeout=18) as resp:
            if resp.status != 200:
                return None, f"HTTP {resp.status}"
            raw = resp.read()
        if raw[:5] != b"%PDF-":
            return None, "Response is not a PDF binary"
        reader = PdfReader(io.BytesIO(raw))
        n = len(reader.pages)
        sample_idxs = list(range(min(3, n))) + list(range(max(3, n - 1), n))
        text_sample = "\n".join((reader.pages[i].extract_text() or "") for i in sample_idxs).lower()
        if expected_keyword and expected_keyword.lower() not in text_sample and len(text_sample.strip()) > 30:
            return None, f"PDF text did not match expected chemical keyword '{expected_keyword}'"
        return raw, f"OK ({len(reader.pages)} pages, {len(raw)} bytes)"
    except Exception as exc:
        return None, str(exc)


def refresh_stored_pdf_metadata(conn) -> int:
    """Re-run pypdf metadata extraction on stored documents (useful after parser upgrades)."""
    from safety_services import extract_sds_pdf_metadata, resolve_sds_document_path

    docs = conn.execute(
        "SELECT id, chemical_id, filename, stored_rel_path, source_legacy_path, sds_revision_date, is_ghs_16_section, document_type, is_current FROM safety_sds_documents"
    ).fetchall()
    updated = 0
    for d in docs:
        fpath = resolve_sds_document_path(d["stored_rel_path"], d["source_legacy_path"])
        if not fpath or not fpath.lower().endswith(".pdf"):
            continue
        with open(fpath, "rb") as fh:
            meta = extract_sds_pdf_metadata(fh.read(), filename=d["filename"])
        new_rev = meta["sds_revision_date"] or d["sds_revision_date"]
        new_ghs = meta["is_ghs_16_section"] or d["is_ghs_16_section"]
        new_type = d["document_type"] if d["document_type"] == "ARTICLE_INFO" else meta["document_type"]
        if new_rev != d["sds_revision_date"] or new_ghs != d["is_ghs_16_section"] or new_type != d["document_type"]:
            conn.execute(
                "UPDATE safety_sds_documents SET sds_revision_date = ?, is_ghs_16_section = ?, document_type = ? WHERE id = ?",
                (new_rev, new_ghs, new_type, d["id"]),
            )
            if d["is_current"] == 1:
                conn.execute(
                    "UPDATE safety_sds_chemicals SET ghs_compliant = ? WHERE id = ?",
                    (new_ghs, d["chemical_id"]),
                )
            updated += 1
    return updated


def populate_database(
    db_path: str,
    download_cache: dict[str, tuple[bytes | None, str]],
    run_download: bool = True,
    run_i_drive: bool = True,
) -> None:
    import shared_state
    import database
    from migrations import upgrade_db
    from safety_services import (
        attach_sds_document_bytes,
        get_safety_sds_dashboard_data,
        import_i_drive_msds_archive,
    )

    abs_db = os.path.abspath(db_path)
    os.environ["DB_PATH"] = abs_db
    shared_state.DB_PATH = abs_db
    print(f"\n=== Updating Safety SDS Archive in: {abs_db} ===")

    upgrade_db()

    with closing(database.get_db_connection(abs_db)) as conn:
        if run_i_drive:
            i_res = import_i_drive_msds_archive(conn, i_drive_root=None, copy_docs=True, actor_initials="Seeder")
            print(f"I:\\ Import -> available={i_res['available']}, scanned={i_res['files_scanned']}, matched_active={i_res['active_matched_docs']}, archived_added={i_res['archived_chemicals_added']}")

        if run_download:
            rows = conn.execute(
                "SELECT id, catalog_number, chemical_name FROM safety_sds_chemicals WHERE status='ACTIVE'"
            ).fetchall()
            attached_cnt = 0
            failed_cnt = 0
            for r in rows:
                cat = (r["catalog_number"] or "").strip()
                spec = PUBLIC_VENDOR_SDS_SOURCES.get(cat)
                if not spec:
                    continue
                fname, url, kw = spec
                if url not in download_cache:
                    download_cache[url] = fetch_public_pdf(url, expected_keyword=kw)
                pdf_bytes, status_msg = download_cache[url]
                if pdf_bytes:
                    att = attach_sds_document_bytes(
                        conn,
                        chemical_id=r["id"],
                        filename=fname,
                        raw_bytes=pdf_bytes,
                        uploaded_by="VendorSync",
                        source_url=url,
                        notes="Verified public official GHS SDS download.",
                        commit=False,
                    )
                    if not att.get("duplicate"):
                        attached_cnt += 1
                    print(f"  [OK] {cat:15s} -> {fname} ({att.get('sds_revision_date') or 'Undated'})")
                else:
                    failed_cnt += 1
                    print(f"  [QUEUE] {cat:12s} ({r['chemical_name']}): {status_msg}")
            conn.commit()
            print(f"Vendor Download Sync -> attached_new={attached_cnt}, skipped_or_queued={failed_cnt}")

        refreshed = refresh_stored_pdf_metadata(conn)
        if refreshed:
            conn.commit()
            print(f"Refreshed pypdf revision metadata on {refreshed} stored document(s).")

        dash = get_safety_sds_dashboard_data(conn)
        kpi = dash["kpi"]
        print(
            f"Summary KPI -> Active={kpi['active_count']}, Current/Article={kpi['current_count']} ({kpi['current_pct']}%), Gaps={kpi['gap_count']}, 30-Yr Archived={kpi['archived_count']}, TotalDocs={kpi['total_documents']}"
        )


def main():
    parser = argparse.ArgumentParser(description="Seed Safety SDS vault and fetch official public SDS PDFs.")
    parser.add_argument("--db", action="append", help="Specific SQLite DB path(s) to populate.")
    parser.add_argument("--no-download", action="store_true", help="Skip live HTTP vendor downloads.")
    parser.add_argument("--skip-i-drive", action="store_true", help="Skip reading I:\\Buttonwillow\\MSDS_CHEM_INVENTORY.")
    args = parser.parse_args()

    targets = args.db or []
    if not targets:
        for cand in ("database.db", "test_database.db"):
            p = os.path.join(APP_ROOT, cand)
            if os.path.exists(p):
                targets.append(p)
        if not targets:
            targets = [os.path.join(APP_ROOT, "database.db")]

    cache: dict[str, tuple[bytes | None, str]] = {}
    for db_file in targets:
        populate_database(
            db_file,
            download_cache=cache,
            run_download=not args.no_download,
            run_i_drive=not args.skip_i_drive,
        )


if __name__ == "__main__":
    main()
