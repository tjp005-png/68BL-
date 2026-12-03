import io
import re
from contextlib import closing
from datetime import date, datetime, timedelta

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from database import get_db_connection

DEFAULT_TAX_RATE = 0.075

LAB_CATEGORIES = [
    "LAB TOOLS & CONSUMABLES",
    "LAB CHEMICALS",
    "LAB BUFFERS & CONDUCTIVITY",
    "LAB PPE & SAFETY",
]

LAB_ZONES = ["A LAB", "FP LAB", "GEN LAB"]

HAZARD_CLASSES = [
    "Consumable",
    "Acid",
    "Base",
    "Flammable",
    "Oxidizer",
    "Standard",
    "Buffer",
    "Titrant / Indicator",
    "Reagent",
    "Test Strip / Kit",
    "Equipment",
    "PPE / Safety",
]

# Exact 54 Lab items from 68BL 'BL Inventory-Other Non-ATC.' (Rows 9-65)
# Tuple format:
# (line_no, category, item_description, reused, raw_catalog, qty_on_hand, uom, unit_price_usd, lab_zone, usage_freq, hazard_class, cabinet_shelf, tracks_expiration)
SEED_54_LAB_ITEMS = [
    # --- LAB TOOLS & CONSUMABLES (1-22) ---
    (1, "LAB TOOLS & CONSUMABLES", "4 oz  SPECIMEN CUPS  500", "N", "0254434", 2, "CS", 111.82, "A LAB", "Daily", "Consumable", "Supply Rack", 0),
    (2, "LAB TOOLS & CONSUMABLES", "4 oz  SPECIMEN LIDS    500", "N", "0254435", 1, "CS", 44.96, "A LAB", "Daily", "Consumable", "Supply Rack", 0),
    (3, "LAB TOOLS & CONSUMABLES", "5.5 oz PORTION CUPS, CHOICE, (2500/CS)", "N", "Webstaraunt Store (Item# 127P550C)", 1, "CS", 44.49, "FP LAB", "Daily", "Consumable", "FP Bench Supply", 0),
    (4, "LAB TOOLS & CONSUMABLES", "DISPOSABLE STYRENE BEAKER (20 ml)", "N", "8732120", 5, "PK", 48.83, "A LAB", "Daily", "Consumable", "Supply Rack", 0),
    (5, "LAB TOOLS & CONSUMABLES", "FISHER FILTER PAPER P5, 11 CM", "N", "S47571C", 3, "BX", 8.65, "GEN LAB", "Monthly", "Consumable", "Filtration Drawer", 0),
    (6, "LAB TOOLS & CONSUMABLES", "FISHER FILTER PAPER P8, 15 CM COARSE", "N", "S47573F", 8, "BX", 12.50, "GEN LAB", "Monthly", "Consumable", "Filtration Drawer", 0),
    (7, "LAB TOOLS & CONSUMABLES", "KIM WIPES", "N", "06666A", 39, "BX", 4.35, "A LAB", "Daily", "Consumable", "Supply Rack", 0),
    (8, "LAB TOOLS & CONSUMABLES", "HACH MICRO DIST TUBES(LACHAT)  USER-FILL (100/pk)'", "N", "NC2088486", 1, "PK", 1245.11, "A LAB", "Weekly", "Consumable", "Lachat Bench", 1),
    (9, "LAB TOOLS & CONSUMABLES", "PLASTIC BOTTLE, 250 ML", "N", "029235D", 14, "EA", 7.66, "GEN LAB", "Monthly", "Consumable", "Bottle Cabinet", 0),
    (10, "LAB TOOLS & CONSUMABLES", "PLASTIC BOTTLES  500 mL", "N", "029235E", 3, "EA", 11.51, "GEN LAB", "Monthly", "Consumable", "Bottle Cabinet", 0),
    (11, "LAB TOOLS & CONSUMABLES", "PLASTIC BOTTLE 1000 ml", "N", "029235F", 3, "EA", 8.43, "GEN LAB", "Monthly", "Consumable", "Bottle Cabinet", 0),
    (12, "LAB TOOLS & CONSUMABLES", "TRANSFER PIPETS, NONGRADUATED, 7.7 ML", "N", "137117M", 4, "BX", 16.87, "GEN LAB", "Daily", "Consumable", "Supply Rack", 0),
    (13, "LAB TOOLS & CONSUMABLES", "CENTRIFUGE TUBES, THERMO SCI, 15 ML (50/PK)", "N", "12565268", 7, "PK", 27.32, "GEN LAB", "Weekly", "Consumable", "Supply Rack", 0),
    (14, "LAB TOOLS & CONSUMABLES", "INSTA CHK 0-13 PH PAPER", "N", "S60149", 1, "EA", 20.00, "GEN LAB", "Weekly", "Test Strip / Kit", "Screening Bench", 1),
    (15, "LAB TOOLS & CONSUMABLES", "CYTVIA WHATMAN GRADE 556 DRYPADS (CYANIDE STRIPS)", "N", "9924155", 1, "PK", 5.00, "FP LAB", "Daily", "Test Strip / Kit", "FP Screening Bench", 1),
    (16, "LAB TOOLS & CONSUMABLES", "RUBBER STOPPER, #5", "Y", "14130G", 5, "EA", 1.43, "FP LAB", "Daily", "Consumable", "FP Screening Bench", 0),
    (17, "LAB TOOLS & CONSUMABLES", "ORION PH ELECTRODE THERMO-ultra gel 8107BNUMD", "Y", "13641981", 1, "EA", 627.69, "GEN LAB", "Daily", "Equipment", "Calibration Bench", 1),
    (18, "LAB TOOLS & CONSUMABLES", "VOC CRIMP TOP VIALS W/ PTFE/SILICONE SEPTA, ALUM CAP AND STAR SPRING, PERKIN ELMER, 100/PK", "N", "502111457", 4, "PK", 133.95, "A LAB", "Weekly", "Consumable", "GC / VOC Bench", 0),
    (19, "LAB TOOLS & CONSUMABLES", "POTASSIUM IODIDE STARCH TEST PAPER", "N", "14860", 4, "BX", 44.01, "GEN LAB", "Daily", "Test Strip / Kit", "Screening Bench", 1),
    (20, "LAB TOOLS & CONSUMABLES", "LEAD ACETATE TEST PAPER", "N", "14862", 2, "BX", 50.34, "GEN LAB", "Daily", "Test Strip / Kit", "Screening Bench", 1),
    (21, "LAB TOOLS & CONSUMABLES", "FLUORIDE TEST PAPER", "N", "50300336", 1, "EA", 113.00, "A LAB", "Monthly", "Test Strip / Kit", "Screening Bench", 1),
    (22, "LAB TOOLS & CONSUMABLES", "AMMONIUM TEST KIT (100) STRIPS)", "N", "M1179200001", 1, "EA", 96.13, "A LAB", "Monthly", "Test Strip / Kit", "Screening Bench", 1),
    # --- LAB CHEMICALS (23-38) ---
    (23, "LAB CHEMICALS", "SULFURIC ACID  - BTL 2.5 L", "N", "AC424520025", 3, "EA", 103.48, "GEN LAB", "Daily", "Acid", "Acid Cabinet", 1),
    (24, "LAB CHEMICALS", "HYDROCHLORIC ACID, 2.5 L", "N", "AC423790025", 0, "EA", 75.96, "A LAB", "Weekly", "Acid", "Acid Cabinet", 1),
    (25, "LAB CHEMICALS", "SULFURIC ACID 0.0100n (10l)", "N", "819625", 1, "EA", 135.21, "A LAB", "Monthly", "Acid", "Titration Bench", 1),
    (26, "LAB CHEMICALS", "SODIUM SULFIDE NONAHYDRATE  25 g BOTTLE", "N", "AC424420250", 1, "EA", 21.43, "GEN LAB", "Daily", "Reagent", "Reagent Cabinet", 1),
    (27, "LAB CHEMICALS", "SODIUM HYPOCHLORITE, 5% 500 ML", "N", "18613676", 1, "EA", 80.78, "GEN LAB", "Daily", "Oxidizer", "Oxidizer / Base Shelf", 1),
    (28, "LAB CHEMICALS", "CYANIDE STANDARD, RICCA 1000 PPM 120 ML", "N", "25434", 1, "EA", 56.56, "GEN LAB", "Daily", "Standard", "Standards Shelf", 1),
    (29, "LAB CHEMICALS", "Hexavalent Chromium AA Standard, 1000 ppm, 100 ML", "N", "ACR61KW100", 1, "EA", 41.14, "A LAB", "Monthly", "Standard", "Standards Shelf", 1),
    (30, "LAB CHEMICALS", "p-XYLENE, THERMO SCIENTIFIC, 99%, pure, 500 ML", "N", "AC158775000", 2, "EA", 55.26, "GEN LAB", "Daily", "Flammable", "Flammables Cabinet", 1),
    (31, "LAB CHEMICALS", "IRON (FERRIC) CHLORIDE HEXAHYDRATE 500 g", "N", "I88100", 1, "EA", 41.39, "A LAB", "Daily", "Reagent", "Reagent Cabinet", 1),
    (32, "LAB CHEMICALS", "FERROUS SULFATE HEPTAHYDRATE, FISHER 500 g", "N", "I146500", 1, "EA", 59.62, "A LAB", "Daily", "Reagent", "Reagent Cabinet", 1),
    (33, "LAB CHEMICALS", "SODIUM THIOSULFATE, 0.0250 N, RICCA 1 L", "N", "790032", 0, "EA", 19.97, "A LAB", "Weekly", "Titrant / Indicator", "Titration Bench", 1),
    (34, "LAB CHEMICALS", "STARCH INDICATOR, 1%, RICCA 500 ML", "N", "805016", 1, "EA", 29.80, "A LAB", "Weekly", "Titrant / Indicator", "Titration Bench", 1),
    (35, "LAB CHEMICALS", "IODINE, 0.0250 N, RICCA 500 ML", "N", "397516", 1, "EA", 43.00, "A LAB", "Weekly", "Titrant / Indicator", "Titration Bench", 1),
    (36, "LAB CHEMICALS", "ACETONE (CERT ACS), FISHER 1 L", "N", "A181", 7, "EA", 26.20, "GEN LAB", "Monthly", "Flammable", "Flammables Cabinet", 1),
    (37, "LAB CHEMICALS", "FUEL CYLINDER, BUTANE, GAS ONE 8 OZ (8/PK)", "N", "Home Depot (Item# 313442041)", 3, "EA", 3.10, "GEN LAB", "Daily", "Flammable", "Flammables Cabinet", 0),
    (38, "LAB CHEMICALS", "QUINHYDRONE 25G", "N", "AC418770250", 0, "EA", 43.09, "A LAB", "Monthly", "Reagent", "Calibration Bench", 1),
    # --- LAB BUFFERS & CONDUCTIVITY (39-48) ---
    (39, "LAB BUFFERS & CONDUCTIVITY", "pH 1 BUFFER, RICCA 4 L", "N", "1489-1", 2, "L", 29.51, "A LAB", "Daily", "Buffer", "Calibration Bench", 1),
    (40, "LAB BUFFERS & CONDUCTIVITY", "pH 2 BUFFER, RICCA 20 L", "N", "14935", 1, "L", 14.88, "FP LAB", "Daily", "Buffer", "FP Calibration Bench", 1),
    (41, "LAB BUFFERS & CONDUCTIVITY", "pH 7 BUFFER, SPECTRUM 20 L", "N", "18609345", 1, "L", 8.63, "GEN LAB", "Daily", "Buffer", "Calibration Bench", 1),
    (42, "LAB BUFFERS & CONDUCTIVITY", "pH 12 BUFFER, RICCA 20 L", "N", "16155", 0, "L", 9.77, "FP LAB", "Daily", "Base", "FP Calibration Bench", 1),
    (43, "LAB BUFFERS & CONDUCTIVITY", "pH 13 BUFFER, RICCA 4 L", "N", "16251", 1, "L", 44.81, "A LAB", "Daily", "Base", "Calibration Bench", 1),
    (44, "LAB BUFFERS & CONDUCTIVITY", "CONDUCTIVITY STD, FISHER 9.78", "N", "93281", 1, "EA", 58.13, "A LAB", "Monthly", "Standard", "Standards Shelf", 1),
    (45, "LAB BUFFERS & CONDUCTIVITY", "CONDUCTIVITY STD, RICCA 50,000 uS/cm, 500 ML", "N", "224816", 1, "EA", 60.39, "A LAB", "Monthly", "Standard", "Standards Shelf", 1),
    (46, "LAB BUFFERS & CONDUCTIVITY", "CONDUCTIVITY STD, LAB CHEM 15,000 umho/cm 500 ML", "N", "LC187891", 1, "EA", 54.92, "A LAB", "Monthly", "Standard", "Standards Shelf", 1),
    (47, "LAB BUFFERS & CONDUCTIVITY", "CONDUCTIVITY STD, RICCA 10,000 uS/cm, 1 L", "N", "224632", 0, "EA", 73.23, "A LAB", "Monthly", "Standard", "Standards Shelf", 1),
    (48, "LAB BUFFERS & CONDUCTIVITY", "SODIUM CHLORIDE, 0.5078 N, RICCA 47,600 Us/cm 500 ML", "N", "722516", 1, "EA", 60.39, "A LAB", "Monthly", "Standard", "Standards Shelf", 1),
    # --- LAB PPE & SAFETY (49-54) ---
    (49, "LAB PPE & SAFETY", "SNOOP  (LEAK DETECTOR)", "N", "22289334", 2, "EA", 16.87, "A LAB", "Monthly", "PPE / Safety", "GC / VOC Bench", 1),
    (50, "LAB PPE & SAFETY", "FISHER GLOVES (S)", "N", "19041171B", 7, "BX", 15.27, "GEN LAB", "Daily", "PPE / Safety", "PPE & Safety Rack", 0),
    (51, "LAB PPE & SAFETY", "FISHER GLOVES (M)", "N", "19041171C", 8, "BX", 15.27, "GEN LAB", "Daily", "PPE / Safety", "PPE & Safety Rack", 0),
    (52, "LAB PPE & SAFETY", "FISHER GLOVES (L)", "N", "19041171D", 1, "BX", 15.27, "GEN LAB", "Daily", "PPE / Safety", "PPE & Safety Rack", 0),
    (53, "LAB PPE & SAFETY", "FISHER GLOVES (XL)", "N", "19041171E", 4, "BX", 15.27, "GEN LAB", "Daily", "PPE / Safety", "PPE & Safety Rack", 0),
    (54, "LAB PPE & SAFETY", "FISHER 200 SERIES SAFETY GLASSES", "Y", "191302088", 3, "PK", 18.01, "GEN LAB", "Daily", "PPE / Safety", "PPE & Safety Rack", 0),
]


def parse_vendor_and_catalog(raw_catalog: str):
    """Extract clean vendor name and catalog # from workbook PS Item ID / FisherSci string."""
    s = (raw_catalog or "").strip()
    if not s:
        return "Fisher Scientific", "", ""
    low = s.lower()
    m = re.search(r"item#\s*([A-Za-z0-9\-_]+)", s, flags=re.IGNORECASE)
    if "webstaraunt" in low or "webstaurant" in low:
        return "Webstaurant Store", (m.group(1) if m else s), s
    if "home depot" in low:
        return "Home Depot", (m.group(1) if m else s), s
    return "Fisher Scientific", s, s


def default_par_for_item(usage_freq: str, reused: str) -> float:
    if (reused or "N").strip().upper() == "Y":
        return 1.0
    if (usage_freq or "").strip().lower() == "daily":
        return 2.0
    return 1.0


def init_lab_inventory_tables(conn):
    cursor = conn.cursor()
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS lab_inventory_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            line_no INTEGER,
            category TEXT NOT NULL,
            item_description TEXT NOT NULL,
            reused TEXT DEFAULT 'N',
            size TEXT DEFAULT '',
            color TEXT DEFAULT '',
            vendor_name TEXT DEFAULT 'Fisher Scientific',
            catalog_id TEXT DEFAULT '',
            raw_catalog_label TEXT DEFAULT '',
            qty_on_hand REAL DEFAULT 0,
            min_par_qty REAL DEFAULT 1,
            uom TEXT DEFAULT 'EA',
            unit_price_usd REAL DEFAULT 0,
            tax_rate REAL DEFAULT 0.075,
            lab_zone TEXT DEFAULT 'GEN LAB',
            cabinet_shelf TEXT DEFAULT '',
            usage_freq TEXT DEFAULT 'Daily',
            hazard_class TEXT DEFAULT 'Consumable',
            tracks_expiration INTEGER DEFAULT 0,
            expiration_date TEXT DEFAULT '',
            opened_date TEXT DEFAULT '',
            shelf_life_days_after_open INTEGER,
            sds_notes TEXT DEFAULT '',
            stock_policy TEXT DEFAULT 'STANDARD',
            open_bottle_in_use INTEGER DEFAULT 0,
            is_active INTEGER DEFAULT 1,
            last_counted_at TEXT DEFAULT '',
            last_counted_by TEXT DEFAULT '',
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
    ''')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS lab_inventory_lots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            item_id INTEGER NOT NULL,
            lot_number TEXT NOT NULL,
            bottle_label TEXT DEFAULT '',
            qty REAL DEFAULT 1,
            received_date TEXT DEFAULT '',
            opened_date TEXT DEFAULT '',
            expiration_date TEXT DEFAULT '',
            coa_notes TEXT DEFAULT '',
            status TEXT DEFAULT 'IN USE',
            added_by TEXT DEFAULT '',
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (item_id) REFERENCES lab_inventory_items(id)
        )
    ''')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS lab_inventory_audit_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            item_id INTEGER NOT NULL,
            item_description TEXT DEFAULT '',
            action_type TEXT NOT NULL,
            qty_before REAL,
            qty_delta REAL,
            qty_after REAL,
            lot_number TEXT DEFAULT '',
            expiration_date TEXT DEFAULT '',
            chemist_initials TEXT DEFAULT '',
            reason_notes TEXT DEFAULT '',
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
    ''')

    existing_cols = {r[1] for r in cursor.execute("PRAGMA table_info(lab_inventory_items)").fetchall()}
    if "stock_policy" not in existing_cols:
        cursor.execute("ALTER TABLE lab_inventory_items ADD COLUMN stock_policy TEXT DEFAULT 'STANDARD'")
    if "open_bottle_in_use" not in existing_cols:
        cursor.execute("ALTER TABLE lab_inventory_items ADD COLUMN open_bottle_in_use INTEGER DEFAULT 0")

    cursor.execute("CREATE INDEX IF NOT EXISTS idx_lab_inv_zone ON lab_inventory_items (lab_zone)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_lab_inv_cat ON lab_inventory_items (category)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_lab_lots_item ON lab_inventory_lots (item_id, status)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_lab_audit_item ON lab_inventory_audit_log (item_id, created_at)")

    existing_count = cursor.execute("SELECT COUNT(*) FROM lab_inventory_items").fetchone()[0]
    if existing_count == 0:
        for row in SEED_54_LAB_ITEMS:
            (
                line_no, category, desc, reused, raw_cat, qty, uom,
                unit_price, zone, usage, hazard, shelf, tracks_exp
            ) = row
            vendor_name, clean_cat, raw_label = parse_vendor_and_catalog(raw_cat)
            min_par = default_par_for_item(usage, reused)
            cursor.execute('''
                INSERT INTO lab_inventory_items (
                    line_no, category, item_description, reused, vendor_name, catalog_id, raw_catalog_label,
                    qty_on_hand, min_par_qty, uom, unit_price_usd, tax_rate,
                    lab_zone, cabinet_shelf, usage_freq, hazard_class, tracks_expiration
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (
                line_no, category, desc, reused, vendor_name, clean_cat, raw_label,
                qty, min_par, uom, unit_price, DEFAULT_TAX_RATE,
                zone, shelf, usage, hazard, tracks_exp
            ))
    conn.commit()


def _parse_iso_date(val: str):
    s = (val or "").strip()
    if not s:
        return None
    token = s.split()[0].rstrip(".,;")
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%Y/%m/%d", "%m-%d-%Y", "%m-%d-%y"):
        try:
            return datetime.strptime(token, fmt).date()
        except ValueError:
            continue
    return None


def sync_item_earliest_lot_expiration(conn, item_id: int):
    """If an item has active lots with expiration dates, sync item.expiration_date to the earliest active lot.
    If the item has recorded lots and all are depleted/disposed, clear stale item-level expiration_date."""
    rows = conn.execute('''
        SELECT expiration_date, opened_date
        FROM lab_inventory_lots
        WHERE item_id = ?
          AND UPPER(COALESCE(status, '')) IN ('IN USE', 'UNOPENED', 'ACTIVE')
    ''', (item_id,)).fetchall()

    exp_dates = []
    open_dates = []
    for r in rows:
        d_exp = _parse_iso_date(r["expiration_date"])
        if d_exp:
            exp_dates.append(d_exp)
        d_open = _parse_iso_date(r["opened_date"])
        if d_open:
            open_dates.append(d_open)

    if exp_dates:
        earliest_exp = min(exp_dates).isoformat()
        conn.execute(
            "UPDATE lab_inventory_items SET expiration_date = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (earliest_exp, item_id),
        )
    elif not rows:
        total_lots = conn.execute("SELECT COUNT(*) FROM lab_inventory_lots WHERE item_id = ?", (item_id,)).fetchone()[0]
        if total_lots > 0:
            conn.execute(
                "UPDATE lab_inventory_items SET expiration_date = '', updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (item_id,),
            )
    if open_dates:
        earliest_open = min(open_dates).isoformat()
        conn.execute(
            "UPDATE lab_inventory_items SET opened_date = COALESCE(NULLIF(opened_date, ''), ?), updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (earliest_open, item_id),
        )


def enrich_item_operational_fields(item_dict: dict, lots: list, today_date: date = None, strip_cost: bool = True) -> dict:
    today_d = today_date or date.today()
    out = dict(item_dict)

    if strip_cost:
        out.pop("unit_price_usd", None)
        out.pop("tax_rate", None)

    qty = float(out.get("qty_on_hand") or 0)
    par = float(out.get("min_par_qty") or 0)
    out["qty_on_hand"] = int(qty) if qty.is_integer() else round(qty, 2)
    out["min_par_qty"] = int(par) if par.is_integer() else round(par, 2)

    active_lots = [
        dict(l) for l in lots
        if (l.get("status") or "").upper() in ("IN USE", "UNOPENED", "ACTIVE")
    ]
    in_use_lots = [
        l for l in active_lots
        if (l.get("status") or "").upper() in ("IN USE", "ACTIVE")
    ]

    policy = (out.get("stock_policy") or "STANDARD").strip().upper()
    if policy not in ("STANDARD", "IN_USE_SLOW", "LEGACY"):
        policy = "STANDARD"
    out["stock_policy"] = policy

    open_flag = 1 if int(out.get("open_bottle_in_use") or 0) else 0
    out["open_bottle_in_use"] = open_flag
    has_bench_bottle = bool(open_flag) or len(in_use_lots) > 0
    out["has_bench_bottle"] = has_bench_bottle

    if policy == "LEGACY":
        out["stock_status"] = "LEGACY"
        out["suggested_order_qty"] = 0
    elif policy == "IN_USE_SLOW":
        if qty > 0:
            out["stock_status"] = "IN_STOCK"
            out["suggested_order_qty"] = 0
        elif has_bench_bottle:
            out["stock_status"] = "IN_USE_SLOW"
            out["suggested_order_qty"] = 0
        else:
            out["stock_status"] = "OUT_OF_STOCK"
            needed = max(1.0, par) if par > 0 else 1.0
            out["suggested_order_qty"] = int(needed) if needed.is_integer() else round(needed, 2)
    else:
        # STANDARD par-based policy
        if par <= 0 and qty <= 0:
            out["stock_status"] = "IN_USE_SLOW" if has_bench_bottle else "ORDER_AS_NEEDED"
            out["suggested_order_qty"] = 0
        elif qty <= 0:
            out["stock_status"] = "OUT_OF_STOCK"
            needed = max(1.0, par - qty) if par > 0 else 1.0
            out["suggested_order_qty"] = int(needed) if needed.is_integer() else round(needed, 2)
        elif par > 0 and qty < par:
            out["stock_status"] = "LOW_STOCK"
            needed = max(1.0, par - qty)
            out["suggested_order_qty"] = int(needed) if needed.is_integer() else round(needed, 2)
        else:
            out["stock_status"] = "IN_STOCK"
            out["suggested_order_qty"] = 0
    all_lots = [dict(l) for l in lots]
    for l in all_lots:
        ld = _parse_iso_date(l.get("expiration_date"))
        if ld:
            delta_l = (ld - today_d).days
            l["days_until_expiration"] = delta_l
            if (l.get("status") or "").upper() in ("DEPLETED", "EXPIRED_DISPOSED"):
                l["exp_status"] = "CLOSED"
            elif delta_l < 0:
                l["exp_status"] = "EXPIRED"
            elif delta_l <= 30:
                l["exp_status"] = "EXPIRING_SOON"
            else:
                l["exp_status"] = "OK"
        else:
            l["days_until_expiration"] = None
            l["exp_status"] = "NONE"

    out["lots"] = all_lots
    out["active_lot_count"] = len(active_lots)

    # Determine effective earliest expiration across inline date, post-opening shelf-life, and active lots
    candidate_dates = []
    inline_exp = _parse_iso_date(out.get("expiration_date"))
    if inline_exp:
        candidate_dates.append(inline_exp)

    opened_d = _parse_iso_date(out.get("opened_date"))
    shelf_days = out.get("shelf_life_days_after_open")
    post_open_exp = None
    if opened_d and shelf_days:
        try:
            sd = int(shelf_days)
            if sd > 0:
                post_open_exp = opened_d + timedelta(days=sd)
                candidate_dates.append(post_open_exp)
        except (TypeError, ValueError):
            pass
    out["post_open_expiration_date"] = post_open_exp.isoformat() if post_open_exp else ""

    for l in active_lots:
        ld = _parse_iso_date(l.get("expiration_date"))
        if ld:
            candidate_dates.append(ld)

    if policy == "LEGACY":
        out["effective_expiration_date"] = ""
        out["days_until_expiration"] = None
        out["exp_status"] = "NONE"
    elif candidate_dates:
        eff_exp = min(candidate_dates)
        days_left = (eff_exp - today_d).days
        out["effective_expiration_date"] = eff_exp.isoformat()
        out["days_until_expiration"] = days_left
        if days_left < 0:
            out["exp_status"] = "EXPIRED"
        elif days_left <= 30:
            out["exp_status"] = "EXPIRING_SOON"
        elif days_left <= 60:
            out["exp_status"] = "UPCOMING"
        else:
            out["exp_status"] = "OK"
    else:
        out["effective_expiration_date"] = ""
        out["days_until_expiration"] = None
        out["exp_status"] = "NONE"

    return out


def get_lab_hub_alert_summary(conn) -> dict:
    """Fast summary for the main Operations Hub Laboratory card badge."""
    try:
        items = conn.execute(
            "SELECT id, qty_on_hand, min_par_qty, stock_policy, open_bottle_in_use, expiration_date, opened_date, shelf_life_days_after_open FROM lab_inventory_items WHERE is_active = 1"
        ).fetchall()
        lots = conn.execute(
            "SELECT item_id, expiration_date, status FROM lab_inventory_lots WHERE UPPER(COALESCE(status, '')) IN ('IN USE', 'UNOPENED', 'ACTIVE')"
        ).fetchall()
    except Exception:
        return {"total_items": 0, "out_of_stock": 0, "low_stock": 0, "expired": 0, "expiring_soon": 0}

    lots_by_item = {}
    for l in lots:
        lots_by_item.setdefault(l["item_id"], []).append(dict(l))

    today_d = date.today()
    out_of_stock = 0
    low_stock = 0
    expired = 0
    expiring_soon = 0

    for r in items:
        enriched = enrich_item_operational_fields(dict(r), lots_by_item.get(r["id"], []), today_date=today_d, strip_cost=True)
        if enriched["stock_status"] == "OUT_OF_STOCK":
            out_of_stock += 1
        elif enriched["stock_status"] == "LOW_STOCK":
            low_stock += 1
        if enriched["exp_status"] == "EXPIRED":
            expired += 1
        elif enriched["exp_status"] == "EXPIRING_SOON":
            expiring_soon += 1

    return {
        "total_items": len(items),
        "out_of_stock": out_of_stock,
        "low_stock": low_stock,
        "expired": expired,
        "expiring_soon": expiring_soon,
    }


def get_lab_inventory_dashboard_data(conn=None, today_date: date = None) -> dict:
    own_conn = conn is None
    if own_conn:
        conn = get_db_connection()
    try:
        today_d = today_date or date.today()
        item_rows = conn.execute('''
            SELECT * FROM lab_inventory_items
            WHERE is_active = 1
            ORDER BY COALESCE(line_no, 9999) ASC, id ASC
        ''').fetchall()
        lot_rows = conn.execute('''
            SELECT * FROM lab_inventory_lots
            ORDER BY
                CASE WHEN UPPER(COALESCE(status, '')) IN ('IN USE', 'UNOPENED', 'ACTIVE') THEN 0 ELSE 1 END,
                CASE WHEN COALESCE(expiration_date, '') = '' THEN '9999-99-99' ELSE expiration_date END ASC,
                id DESC
        ''').fetchall()

        lots_by_item = {}
        for l in lot_rows:
            lots_by_item.setdefault(l["item_id"], []).append(dict(l))

        items = []
        kpi = {
            "total_items": 0,
            "out_of_stock": 0,
            "low_stock": 0,
            "in_use_slow": 0,
            "legacy_count": 0,
            "reorder_total": 0,
            "expired": 0,
            "expiring_soon": 0,
            "exp_attention_total": 0,
            "zones": {"A LAB": 0, "FP LAB": 0, "GEN LAB": 0},
        }
        cabinets = set()
        vendors = set()

        for r in item_rows:
            enriched = enrich_item_operational_fields(
                dict(r), lots_by_item.get(r["id"], []), today_date=today_d, strip_cost=True
            )
            items.append(enriched)
            kpi["total_items"] += 1
            z = enriched.get("lab_zone") or "GEN LAB"
            kpi["zones"][z] = kpi["zones"].get(z, 0) + 1
            if enriched.get("cabinet_shelf"):
                cabinets.add(enriched["cabinet_shelf"])
            if enriched.get("vendor_name"):
                vendors.add(enriched["vendor_name"])

            if enriched["stock_status"] == "OUT_OF_STOCK":
                kpi["out_of_stock"] += 1
            elif enriched["stock_status"] == "LOW_STOCK":
                kpi["low_stock"] += 1
            elif enriched["stock_status"] == "IN_USE_SLOW":
                kpi["in_use_slow"] += 1
            elif enriched["stock_status"] == "LEGACY":
                kpi["legacy_count"] += 1

            if enriched["exp_status"] == "EXPIRED":
                kpi["expired"] += 1
            elif enriched["exp_status"] == "EXPIRING_SOON":
                kpi["expiring_soon"] += 1

        kpi["reorder_total"] = kpi["out_of_stock"] + kpi["low_stock"]
        kpi["exp_attention_total"] = kpi["expired"] + kpi["expiring_soon"]

        return {
            "items": items,
            "kpi": kpi,
            "categories": LAB_CATEGORIES,
            "zones": LAB_ZONES,
            "hazard_classes": HAZARD_CLASSES,
            "cabinets": sorted(cabinets),
            "vendors": sorted(vendors),
            "today": today_d.isoformat(),
        }
    finally:
        if own_conn:
            conn.close()


def adjust_item_stock(
    item_id: int,
    mode: str,
    value: float,
    chemist_initials: str = "",
    action_type: str = "",
    lot_number: str = "",
    bottle_label: str = "",
    opened_date: str = "",
    expiration_date: str = "",
    reason_notes: str = "",
    conn=None,
) -> dict:
    """
    mode: 'delta' (+/- change) or 'set' (exact physical count).
    """
    own_conn = conn is None
    if own_conn:
        conn = get_db_connection()
    try:
        row = conn.execute("SELECT * FROM lab_inventory_items WHERE id = ?", (item_id,)).fetchone()
        if not row:
            raise ValueError(f"Lab inventory item #{item_id} not found.")

        qty_before = float(row["qty_on_hand"] or 0)
        val = float(value)
        if mode == "set":
            qty_after = max(0.0, val)
            qty_delta = qty_after - qty_before
            act = (action_type or "CYCLE_COUNT").upper()
        else:
            qty_after = max(0.0, qty_before + val)
            qty_delta = qty_after - qty_before
            if action_type:
                act = action_type.upper()
            else:
                act = "RECEIVED" if val > 0 else "USED"

        initials = (chemist_initials or "").strip().upper()[:12]
        now_iso = datetime.now().strftime("%Y-%m-%d %H:%M")

        update_fields = ["qty_on_hand = ?", "updated_at = CURRENT_TIMESTAMP"]
        params = [qty_after]

        if act == "CYCLE_COUNT":
            update_fields.extend(["last_counted_at = ?", "last_counted_by = ?"])
            params.extend([now_iso, initials])

        clean_exp = (expiration_date or "").strip()
        clean_open = (opened_date or "").strip()
        clean_lot = (lot_number or "").strip()

        if clean_exp and not clean_lot:
            update_fields.append("expiration_date = ?")
            params.append(clean_exp)
        if clean_open and not clean_lot:
            update_fields.append("opened_date = ?")
            params.append(clean_open)

        params.append(item_id)
        conn.execute(f"UPDATE lab_inventory_items SET {', '.join(update_fields)} WHERE id = ?", params)

        if clean_lot:
            lot_qty = abs(qty_delta) if qty_delta > 0 else 1.0
            lot_status = "IN USE" if clean_open else "UNOPENED"
            conn.execute('''
                INSERT INTO lab_inventory_lots (
                    item_id, lot_number, bottle_label, qty, received_date, opened_date,
                    expiration_date, coa_notes, status, added_by
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (
                item_id, clean_lot, (bottle_label or "").strip(), lot_qty,
                date.today().isoformat(), clean_open, clean_exp,
                (reason_notes or "").strip(), lot_status, initials
            ))
            sync_item_earliest_lot_expiration(conn, item_id)

        conn.execute('''
            INSERT INTO lab_inventory_audit_log (
                item_id, item_description, action_type, qty_before, qty_delta, qty_after,
                lot_number, expiration_date, chemist_initials, reason_notes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (
            item_id, row["item_description"], act, qty_before, qty_delta, qty_after,
            clean_lot, clean_exp, initials, (reason_notes or "").strip()
        ))

        conn.commit()
        updated_row = conn.execute("SELECT * FROM lab_inventory_items WHERE id = ?", (item_id,)).fetchone()
        lots = conn.execute("SELECT * FROM lab_inventory_lots WHERE item_id = ? ORDER BY id DESC", (item_id,)).fetchall()
        return enrich_item_operational_fields(dict(updated_row), [dict(l) for l in lots], strip_cost=True)
    finally:
        if own_conn:
            conn.close()


def update_inline_item_dates(
    item_id: int,
    expiration_date=None,
    opened_date=None,
    chemist_initials: str = "",
    conn=None,
) -> dict:
    own_conn = conn is None
    if own_conn:
        conn = get_db_connection()
    try:
        row = conn.execute("SELECT * FROM lab_inventory_items WHERE id = ?", (item_id,)).fetchone()
        if not row:
            raise ValueError(f"Item #{item_id} not found.")

        new_exp = row["expiration_date"] if expiration_date is None else (expiration_date or "").strip()
        new_open = row["opened_date"] if opened_date is None else (opened_date or "").strip()
        initials = (chemist_initials or "").strip().upper()[:12]

        conn.execute('''
            UPDATE lab_inventory_items
            SET expiration_date = ?, opened_date = ?, updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
        ''', (new_exp, new_open, item_id))

        notes_parts = []
        if expiration_date is not None:
            notes_parts.append(f"Exp Date -> {new_exp or 'Cleared'}")
        if opened_date is not None:
            notes_parts.append(f"Opened Date -> {new_open or 'Cleared'}")

        conn.execute('''
            INSERT INTO lab_inventory_audit_log (
                item_id, item_description, action_type, qty_before, qty_delta, qty_after,
                expiration_date, chemist_initials, reason_notes
            ) VALUES (?, ?, 'DATE_UPDATED', ?, 0, ?, ?, ?, ?)
        ''', (
            item_id, row["item_description"], row["qty_on_hand"], row["qty_on_hand"],
            new_exp, initials, "; ".join(notes_parts)
        ))

        conn.commit()
        updated_row = conn.execute("SELECT * FROM lab_inventory_items WHERE id = ?", (item_id,)).fetchone()
        lots = conn.execute("SELECT * FROM lab_inventory_lots WHERE item_id = ? ORDER BY id DESC", (item_id,)).fetchall()
        return enrich_item_operational_fields(dict(updated_row), [dict(l) for l in lots], strip_cost=True)
    finally:
        if own_conn:
            conn.close()


def verify_zone_count(lab_zone: str, chemist_initials: str = "", item_ids: list = None, conn=None) -> int:
    own_conn = conn is None
    if own_conn:
        conn = get_db_connection()
    try:
        initials = (chemist_initials or "").strip().upper()[:12]
        now_iso = datetime.now().strftime("%Y-%m-%d %H:%M")
        if item_ids:
            placeholders = ",".join("?" for _ in item_ids)
            rows = conn.execute(
                f"SELECT id, item_description, qty_on_hand FROM lab_inventory_items WHERE id IN ({placeholders}) AND is_active = 1",
                tuple(item_ids),
            ).fetchall()
        elif lab_zone and lab_zone.upper() != "ALL":
            rows = conn.execute(
                "SELECT id, item_description, qty_on_hand FROM lab_inventory_items WHERE UPPER(lab_zone) = ? AND is_active = 1",
                (lab_zone.strip().upper(),),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, item_description, qty_on_hand FROM lab_inventory_items WHERE is_active = 1"
            ).fetchall()

        for r in rows:
            conn.execute(
                "UPDATE lab_inventory_items SET last_counted_at = ?, last_counted_by = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (now_iso, initials, r["id"]),
            )
        if rows:
            zone_lbl = lab_zone if lab_zone else f"{len(rows)} items"
            conn.execute('''
                INSERT INTO lab_inventory_audit_log (
                    item_id, item_description, action_type, qty_before, qty_delta, qty_after,
                    chemist_initials, reason_notes
                ) VALUES (?, ?, 'ZONE_VERIFIED', NULL, 0, NULL, ?, ?)
            ''', (
                rows[0]["id"],
                f"Bench Count Verified ({zone_lbl})",
                initials,
                f"Verified {len(rows)} item(s) in {zone_lbl} at {now_iso}",
            ))
        conn.commit()
        return len(rows)
    finally:
        if own_conn:
            conn.close()


def upsert_lab_item(payload: dict, chemist_initials: str = "", conn=None) -> dict:
    own_conn = conn is None
    if own_conn:
        conn = get_db_connection()
    try:
        item_id = payload.get("id")
        initials = (chemist_initials or payload.get("chemist_initials") or "").strip().upper()[:12]
        desc = (payload.get("item_description") or "").strip()
        if not desc:
            raise ValueError("Item Description is required.")

        category = (payload.get("category") or "LAB TOOLS & CONSUMABLES").strip()
        reused = "Y" if str(payload.get("reused") or "N").strip().upper() == "Y" else "N"
        vendor_name = (payload.get("vendor_name") or "Fisher Scientific").strip()
        catalog_id = (payload.get("catalog_id") or "").strip()
        uom = (payload.get("uom") or "EA").strip().upper()
        lab_zone = (payload.get("lab_zone") or "GEN LAB").strip().upper()
        cabinet_shelf = (payload.get("cabinet_shelf") or "").strip()
        usage_freq = (payload.get("usage_freq") or "Daily").strip().title()
        hazard_class = (payload.get("hazard_class") or "Consumable").strip()
        tracks_exp = 1 if payload.get("tracks_expiration") in (1, True, "1", "true", "Y") else 0
        exp_date = (payload.get("expiration_date") or "").strip()
        open_date = (payload.get("opened_date") or "").strip()
        sds_notes = (payload.get("sds_notes") or "").strip()
        stock_policy = (payload.get("stock_policy") or "STANDARD").strip().upper()
        if stock_policy not in ("STANDARD", "IN_USE_SLOW", "LEGACY"):
            stock_policy = "STANDARD"
        open_bottle_in_use = 1 if payload.get("open_bottle_in_use") in (1, True, "1", "true", "Y") else 0
        if stock_policy == "LEGACY":
            open_bottle_in_use = 0

        shelf_days_raw = payload.get("shelf_life_days_after_open")
        shelf_days = None
        if shelf_days_raw not in (None, ""):
            try:
                shelf_days = int(shelf_days_raw)
            except (TypeError, ValueError):
                shelf_days = None

        qty_on_hand = max(0.0, float(payload.get("qty_on_hand") or 0))
        min_par_qty = max(0.0, float(payload.get("min_par_qty") if payload.get("min_par_qty") not in (None, "") else default_par_for_item(usage_freq, reused)))

        if item_id:
            existing = conn.execute("SELECT * FROM lab_inventory_items WHERE id = ?", (item_id,)).fetchone()
            if not existing:
                raise ValueError(f"Item #{item_id} not found.")
            raw_label = catalog_id if vendor_name == "Fisher Scientific" else f"{vendor_name} (Item# {catalog_id})" if catalog_id else existing["raw_catalog_label"]
            conn.execute('''
                UPDATE lab_inventory_items
                SET category = ?, item_description = ?, reused = ?, vendor_name = ?, catalog_id = ?,
                    raw_catalog_label = ?, qty_on_hand = ?, min_par_qty = ?, uom = ?,
                    lab_zone = ?, cabinet_shelf = ?, usage_freq = ?, hazard_class = ?,
                    tracks_expiration = ?, expiration_date = ?, opened_date = ?,
                    shelf_life_days_after_open = ?, sds_notes = ?,
                    stock_policy = ?, open_bottle_in_use = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
            ''', (
                category, desc, reused, vendor_name, catalog_id,
                raw_label, qty_on_hand, min_par_qty, uom,
                lab_zone, cabinet_shelf, usage_freq, hazard_class,
                tracks_exp, exp_date, open_date,
                shelf_days, sds_notes,
                stock_policy, open_bottle_in_use, item_id
            ))
            conn.execute('''
                INSERT INTO lab_inventory_audit_log (
                    item_id, item_description, action_type, qty_before, qty_delta, qty_after,
                    expiration_date, chemist_initials, reason_notes
                ) VALUES (?, ?, 'ITEM_EDITED', ?, ?, ?, ?, ?, ?)
            ''', (
                item_id, desc, existing["qty_on_hand"], qty_on_hand - float(existing["qty_on_hand"] or 0),
                qty_on_hand, exp_date, initials, "Updated item metadata/settings"
            ))
            target_id = int(item_id)
        else:
            max_line = conn.execute("SELECT COALESCE(MAX(line_no), 54) FROM lab_inventory_items").fetchone()[0]
            next_line = int(max_line or 54) + 1
            raw_label = catalog_id if vendor_name == "Fisher Scientific" else (f"{vendor_name} (Item# {catalog_id})" if catalog_id else "")
            cur = conn.execute('''
                INSERT INTO lab_inventory_items (
                    line_no, category, item_description, reused, vendor_name, catalog_id, raw_catalog_label,
                    qty_on_hand, min_par_qty, uom, unit_price_usd, tax_rate,
                    lab_zone, cabinet_shelf, usage_freq, hazard_class,
                    tracks_expiration, expiration_date, opened_date, shelf_life_days_after_open, sds_notes,
                    stock_policy, open_bottle_in_use
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (
                next_line, category, desc, reused, vendor_name, catalog_id, raw_label,
                qty_on_hand, min_par_qty, uom, DEFAULT_TAX_RATE,
                lab_zone, cabinet_shelf, usage_freq, hazard_class,
                tracks_exp, exp_date, open_date, shelf_days, sds_notes,
                stock_policy, open_bottle_in_use
            ))
            target_id = cur.lastrowid
            conn.execute('''
                INSERT INTO lab_inventory_audit_log (
                    item_id, item_description, action_type, qty_before, qty_delta, qty_after,
                    expiration_date, chemist_initials, reason_notes
                ) VALUES (?, ?, 'ITEM_ADDED', 0, ?, ?, ?, ?, 'Added new Lab inventory item')
            ''', (target_id, desc, qty_on_hand, qty_on_hand, exp_date, initials))

        conn.commit()
        try:
            from safety_services import sync_lab_inventory_chemicals
            sync_lab_inventory_chemicals(conn, commit=True)
        except Exception:
            pass
        updated_row = conn.execute("SELECT * FROM lab_inventory_items WHERE id = ?", (target_id,)).fetchone()
        lots = conn.execute("SELECT * FROM lab_inventory_lots WHERE item_id = ? ORDER BY id DESC", (target_id,)).fetchall()
        return enrich_item_operational_fields(dict(updated_row), [dict(l) for l in lots], strip_cost=True)
    finally:
        if own_conn:
            conn.close()


def upsert_or_transition_lot(payload: dict, chemist_initials: str = "", conn=None) -> dict:
    """
    Create, edit, open, deplete, or dispose a reagent/standard bottle lot.
    Optionally adjusts parent qty_on_hand when adjust_parent_stock is True.
    """
    own_conn = conn is None
    if own_conn:
        conn = get_db_connection()
    try:
        lot_id = payload.get("lot_id")
        item_id = int(payload.get("item_id"))
        initials = (chemist_initials or payload.get("chemist_initials") or "").strip().upper()[:12]

        item_row = conn.execute("SELECT * FROM lab_inventory_items WHERE id = ?", (item_id,)).fetchone()
        if not item_row:
            raise ValueError(f"Item #{item_id} not found.")

        qty_before = float(item_row["qty_on_hand"] or 0)
        qty_after = qty_before

        if lot_id:
            lot_row = conn.execute("SELECT * FROM lab_inventory_lots WHERE id = ? AND item_id = ?", (lot_id, item_id)).fetchone()
            if not lot_row:
                raise ValueError(f"Lot #{lot_id} not found.")

            new_status = (payload.get("status") or lot_row["status"] or "IN USE").strip().upper()
            new_lot_num = (payload.get("lot_number") or lot_row["lot_number"]).strip()
            new_label = payload.get("bottle_label") if payload.get("bottle_label") is not None else lot_row["bottle_label"]
            new_open = payload.get("opened_date") if payload.get("opened_date") is not None else lot_row["opened_date"]
            if new_status == "IN USE" and not new_open:
                new_open = date.today().isoformat()
            new_exp = payload.get("expiration_date") if payload.get("expiration_date") is not None else lot_row["expiration_date"]
            new_notes = payload.get("coa_notes") if payload.get("coa_notes") is not None else lot_row["coa_notes"]
            new_qty = float(payload.get("qty") if payload.get("qty") is not None else (lot_row["qty"] or 1))

            conn.execute('''
                UPDATE lab_inventory_lots
                SET lot_number = ?, bottle_label = ?, qty = ?, opened_date = ?,
                    expiration_date = ?, coa_notes = ?, status = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
            ''', (new_lot_num, new_label, new_qty, new_open, new_exp, new_notes, new_status, lot_id))

            prev_active = (lot_row["status"] or "").upper() in ("IN USE", "UNOPENED", "ACTIVE")
            now_closed = new_status in ("DEPLETED", "EXPIRED_DISPOSED")
            if prev_active and now_closed and payload.get("adjust_parent_stock", True):
                deduct = float(lot_row["qty"] or 1)
                qty_after = max(0.0, qty_before - deduct)
                conn.execute(
                    "UPDATE lab_inventory_items SET qty_on_hand = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (qty_after, item_id),
                )

            act_type = "EXPIRED_DISPOSED" if new_status == "EXPIRED_DISPOSED" else "LOT_UPDATED"
            reason = f"Lot {new_lot_num} -> {new_status}"
        else:
            new_lot_num = (payload.get("lot_number") or "").strip()
            if not new_lot_num:
                raise ValueError("Lot Number is required.")
            new_label = (payload.get("bottle_label") or "").strip()
            new_qty = max(0.0, float(payload.get("qty") or 1))
            new_recv = (payload.get("received_date") or date.today().isoformat()).strip()
            new_open = (payload.get("opened_date") or "").strip()
            new_exp = (payload.get("expiration_date") or "").strip()
            new_notes = (payload.get("coa_notes") or "").strip()
            new_status = (payload.get("status") or ("IN USE" if new_open else "UNOPENED")).strip().upper()

            conn.execute('''
                INSERT INTO lab_inventory_lots (
                    item_id, lot_number, bottle_label, qty, received_date,
                    opened_date, expiration_date, coa_notes, status, added_by
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (
                item_id, new_lot_num, new_label, new_qty, new_recv,
                new_open, new_exp, new_notes, new_status, initials
            ))

            if payload.get("adjust_parent_stock", False):
                qty_after = qty_before + new_qty
                conn.execute(
                    "UPDATE lab_inventory_items SET qty_on_hand = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (qty_after, item_id),
                )
            act_type = "RECEIVED" if payload.get("adjust_parent_stock", False) else "LOT_ADDED"
            reason = f"Logged Lot {new_lot_num} ({new_status})"

        # Keep open_bottle_in_use synchronized with active IN USE lots
        in_use_cnt = conn.execute(
            "SELECT COUNT(*) FROM lab_inventory_lots WHERE item_id = ? AND UPPER(COALESCE(status, '')) IN ('IN USE', 'ACTIVE')",
            (item_id,),
        ).fetchone()[0]
        if in_use_cnt > 0:
            conn.execute("UPDATE lab_inventory_items SET open_bottle_in_use = 1 WHERE id = ?", (item_id,))
        elif lot_id and new_status in ("DEPLETED", "EXPIRED_DISPOSED"):
            conn.execute("UPDATE lab_inventory_items SET open_bottle_in_use = 0 WHERE id = ?", (item_id,))

        # Re-sync parent item's earliest active lot expiration (or clear if all lots depleted)
        sync_item_earliest_lot_expiration(conn, item_id)

        conn.execute('''
            INSERT INTO lab_inventory_audit_log (
                item_id, item_description, action_type, qty_before, qty_delta, qty_after,
                lot_number, expiration_date, chemist_initials, reason_notes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (
            item_id, item_row["item_description"], act_type,
            qty_before, qty_after - qty_before, qty_after,
            new_lot_num, new_exp, initials, reason
        ))

        conn.commit()
        updated_item = conn.execute("SELECT * FROM lab_inventory_items WHERE id = ?", (item_id,)).fetchone()
        lots = conn.execute("SELECT * FROM lab_inventory_lots WHERE item_id = ? ORDER BY id DESC", (item_id,)).fetchall()
        return enrich_item_operational_fields(dict(updated_item), [dict(l) for l in lots], strip_cost=True)
    finally:
        if own_conn:
            conn.close()


def update_item_stock_policy(
    item_id: int,
    action: str,
    chemist_initials: str = "",
    conn=None,
) -> dict:
    """
    1-click row transitions for slow-moving bench bottles & legacy workbook items:
      - SET_IN_USE_SLOW: stock_policy='IN_USE_SLOW', open_bottle_in_use=1 (0 sealed stock is valid)
      - OPEN_SEALED_TO_BENCH: decrements sealed qty_on_hand by 1, sets open_bottle_in_use=1 & opened_date=today
      - BENCH_BOTTLE_EMPTY: sets open_bottle_in_use=0 so 0-sealed item flags OUT_OF_STOCK for reorder
      - SET_LEGACY: stock_policy='LEGACY', open_bottle_in_use=0 (muted, excluded from alerts/reorders, kept on 68BL sheet)
      - SET_STANDARD: stock_policy='STANDARD', open_bottle_in_use=0
    """
    own_conn = conn is None
    if own_conn:
        conn = get_db_connection()
    try:
        row = conn.execute("SELECT * FROM lab_inventory_items WHERE id = ?", (item_id,)).fetchone()
        if not row:
            raise ValueError(f"Item #{item_id} not found.")

        act = (action or "").strip().upper()
        initials = (chemist_initials or "").strip().upper()[:12]
        qty_before = float(row["qty_on_hand"] or 0)
        qty_after = qty_before

        if act == "SET_IN_USE_SLOW":
            conn.execute(
                "UPDATE lab_inventory_items SET stock_policy = 'IN_USE_SLOW', open_bottle_in_use = 1, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (item_id,),
            )
            audit_act = "IN_USE_SLOW"
            reason = "Main bottle in use on bench (Slow-Move — 0 sealed stock OK)"
        elif act == "OPEN_SEALED_TO_BENCH":
            qty_after = max(0.0, qty_before - 1.0)
            today_str = date.today().isoformat()
            new_policy = row["stock_policy"] if (row["stock_policy"] or "").upper() == "IN_USE_SLOW" else "IN_USE_SLOW"
            conn.execute(
                """
                UPDATE lab_inventory_items
                SET qty_on_hand = ?, stock_policy = ?, open_bottle_in_use = 1,
                    opened_date = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (qty_after, new_policy, today_str, item_id),
            )
            audit_act = "OPENED_TO_BENCH"
            reason = f"Opened 1 sealed unit onto bench (Opened {today_str})"
        elif act == "BENCH_BOTTLE_EMPTY":
            conn.execute(
                "UPDATE lab_inventory_items SET open_bottle_in_use = 0, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (item_id,),
            )
            conn.execute(
                "UPDATE lab_inventory_lots SET status = 'DEPLETED', updated_at = CURRENT_TIMESTAMP WHERE item_id = ? AND UPPER(COALESCE(status, '')) IN ('IN USE', 'ACTIVE')",
                (item_id,),
            )
            audit_act = "BENCH_DEPLETED"
            reason = "Main bench bottle finished — flagged for reorder"
        elif act == "SET_LEGACY":
            conn.execute(
                "UPDATE lab_inventory_items SET stock_policy = 'LEGACY', open_bottle_in_use = 0, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (item_id,),
            )
            audit_act = "MARKED_LEGACY"
            reason = "Marked as Legacy / Not Stocked (kept for 68BL sheet continuity)"
        elif act == "SET_STANDARD":
            par_val = float(row["min_par_qty"] or 0)
            if par_val <= 0:
                par_val = default_par_for_item(row["usage_freq"], row["reused"])
            conn.execute(
                "UPDATE lab_inventory_items SET stock_policy = 'STANDARD', open_bottle_in_use = 0, min_par_qty = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (par_val, item_id),
            )
            audit_act = "POLICY_STANDARD"
            reason = f"Restored Standard Par Reorder tracking (Par: {par_val:g})"
        else:
            raise ValueError(f"Unknown stock policy action: {action}")

        conn.execute(
            """
            INSERT INTO lab_inventory_audit_log (
                item_id, item_description, action_type, qty_before, qty_delta, qty_after,
                chemist_initials, reason_notes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (item_id, row["item_description"], audit_act, qty_before, qty_after - qty_before, qty_after, initials, reason),
        )
        conn.commit()

        updated_row = conn.execute("SELECT * FROM lab_inventory_items WHERE id = ?", (item_id,)).fetchone()
        lots = conn.execute("SELECT * FROM lab_inventory_lots WHERE item_id = ? ORDER BY id DESC", (item_id,)).fetchall()
        return enrich_item_operational_fields(dict(updated_row), [dict(l) for l in lots], strip_cost=True)
    finally:
        if own_conn:
            conn.close()


def get_audit_history(limit: int = 150, item_id: int = None, conn=None) -> list:
    own_conn = conn is None
    if own_conn:
        conn = get_db_connection()
    try:
        if item_id:
            rows = conn.execute(
                "SELECT * FROM lab_inventory_audit_log WHERE item_id = ? ORDER BY id DESC LIMIT ?",
                (int(item_id), int(limit)),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM lab_inventory_audit_log ORDER BY id DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
        return [dict(r) for r in rows]
    finally:
        if own_conn:
            conn.close()


def import_lab_inventory_excel(file_bytes: bytes, chemist_initials: str = "", conn=None) -> dict:
    """Import/refresh Lab items from a Clean Harbors 'BL Inventory-Other Non-ATC.' workbook."""
    wb = openpyxl.load_workbook(io.BytesIO(file_bytes), data_only=True)
    target_ws = None
    for name in wb.sheetnames:
        if "non-atc" in name.lower() or "inventory" in name.lower():
            target_ws = wb[name]
            break
    if target_ws is None:
        target_ws = wb[wb.sheetnames[0]]

    own_conn = conn is None
    if own_conn:
        conn = get_db_connection()
    try:
        initials = (chemist_initials or "").strip().upper()[:12]
        current_cat = "LAB TOOLS & CONSUMABLES"
        updated_count = 0
        added_count = 0

        for r in range(1, target_ws.max_row + 1):
            col_a = target_ws.cell(r, 1).value
            col_b = target_ws.cell(r, 2).value
            col_l = str(target_ws.cell(r, 12).value or "").strip().upper()

            if col_a is None and col_b:
                header_txt = str(col_b).strip().upper()
                if header_txt in LAB_CATEGORIES:
                    current_cat = header_txt
                    continue
                if any(non_lab in header_txt for non_lab in ("LANDFILL", "STU", "SAFETY", "SIGN OFF")):
                    if "LAB" not in header_txt:
                        continue

            if not isinstance(col_a, (int, float)) or not col_b:
                continue

            # Strictly filter to LAB items only
            if "LAB" not in col_l and current_cat not in LAB_CATEGORIES:
                continue
            if col_l and "LAB" not in col_l:
                continue

            desc = str(col_b).strip()
            reused = "Y" if str(target_ws.cell(r, 3).value or "N").strip().upper() == "Y" else "N"
            raw_cat = "" if target_ws.cell(r, 6).value is None else str(target_ws.cell(r, 6).value).strip()
            vendor_name, clean_cat, raw_label = parse_vendor_and_catalog(raw_cat)
            qty = max(0.0, float(target_ws.cell(r, 7).value or 0))
            uom = str(target_ws.cell(r, 8).value or "EA").strip().upper()
            price = float(target_ws.cell(r, 10).value or 0)
            zone = col_l if col_l in LAB_ZONES else "GEN LAB"
            usage = str(target_ws.cell(r, 13).value or "Daily").strip().title()

            existing = None
            if clean_cat:
                existing = conn.execute(
                    "SELECT * FROM lab_inventory_items WHERE TRIM(UPPER(catalog_id)) = TRIM(UPPER(?)) AND is_active = 1",
                    (clean_cat,),
                ).fetchone()
            if not existing:
                existing = conn.execute(
                    "SELECT * FROM lab_inventory_items WHERE TRIM(UPPER(item_description)) = TRIM(UPPER(?)) AND is_active = 1",
                    (desc,),
                ).fetchone()

            if existing:
                conn.execute('''
                    UPDATE lab_inventory_items
                    SET qty_on_hand = ?, uom = ?, unit_price_usd = CASE WHEN ? > 0 THEN ? ELSE unit_price_usd END,
                        lab_zone = ?, usage_freq = ?, updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                ''', (qty, uom, price, price, zone, usage, existing["id"]))
                updated_count += 1
            else:
                conn.execute('''
                    INSERT INTO lab_inventory_items (
                        line_no, category, item_description, reused, vendor_name, catalog_id, raw_catalog_label,
                        qty_on_hand, min_par_qty, uom, unit_price_usd, tax_rate,
                        lab_zone, usage_freq, hazard_class, tracks_expiration
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Consumable', ?)
                ''', (
                    int(col_a), current_cat, desc, reused, vendor_name, clean_cat, raw_label,
                    qty, default_par_for_item(usage, reused), uom, price, DEFAULT_TAX_RATE,
                    zone, usage, 1 if current_cat in ("LAB CHEMICALS", "LAB BUFFERS & CONDUCTIVITY") else 0
                ))
                added_count += 1

        if updated_count or added_count:
            first_row = conn.execute("SELECT id FROM lab_inventory_items LIMIT 1").fetchone()
            if first_row:
                conn.execute('''
                    INSERT INTO lab_inventory_audit_log (
                        item_id, item_description, action_type, chemist_initials, reason_notes
                    ) VALUES (?, 'Workbook Lab Import', 'EXCEL_IMPORT', ?, ?)
                ''', (
                    first_row["id"],
                    initials,
                    f"Imported Excel workbook: {updated_count} updated, {added_count} added (Lab items only)",
                ))
        conn.commit()
        return {"updated": updated_count, "added": added_count}
    finally:
        if own_conn:
            conn.close()


def export_lab_inventory_excel(conn=None) -> io.BytesIO:
    """
    Generate a 3-sheet Excel workbook:
      1. 'BL Inventory-Other Non-ATC.' (Clean Harbors 68BL format with silent unit price & 7.5% CA tax extension formulas)
      2. 'Lab QA-QC Expirations & Lots'
      3. 'Vendor Reorder List'
    """
    own_conn = conn is None
    if own_conn:
        conn = get_db_connection()
    try:
        items = conn.execute('''
            SELECT * FROM lab_inventory_items
            WHERE is_active = 1
            ORDER BY
                CASE category
                    WHEN 'LAB TOOLS & CONSUMABLES' THEN 1
                    WHEN 'LAB CHEMICALS' THEN 2
                    WHEN 'LAB BUFFERS & CONDUCTIVITY' THEN 3
                    WHEN 'LAB PPE & SAFETY' THEN 4
                    ELSE 5
                END,
                COALESCE(line_no, 9999) ASC,
                id ASC
        ''').fetchall()
        lots = conn.execute("SELECT * FROM lab_inventory_lots ORDER BY item_id ASC, id ASC").fetchall()
        lots_by_item = {}
        for l in lots:
            lots_by_item.setdefault(l["item_id"], []).append(dict(l))

        wb = openpyxl.Workbook()
        ws1 = wb.active
        ws1.title = "BL Inventory-Other Non-ATC."

        crimson_fill = PatternFill("solid", fgColor="970000")
        navy_fill = PatternFill("solid", fgColor="00126B")
        cat_fill = PatternFill("solid", fgColor="E2E8F0")
        warn_fill = PatternFill("solid", fgColor="FEF3C7")
        danger_fill = PatternFill("solid", fgColor="FEE2E2")
        header_font = Font(bold=True, color="FFFFFF")
        bold_font = Font(bold=True)
        thin_side = Side(border_style="thin", color="CBD5E1")
        cell_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

        # Top Metadata Block matching 68BL sheet coordinates ($J$3 = 0.075)
        ws1["B2"] = "CLHB Department:"
        ws1["B2"].font = bold_font
        ws1["D2"] = "68BL"
        ws1["F2"] = "Date:"
        ws1["F2"].font = bold_font
        ws1["G2"] = date.today().isoformat()
        ws1["J2"] = "SALES TAX / PST RATE"
        ws1["J2"].font = bold_font

        ws1["B3"] = "City, State:"
        ws1["B3"].font = bold_font
        ws1["D3"] = "BUTTONWILLOW, CA"
        ws1["F3"] = "Phone Number:"
        ws1["F3"].font = bold_font
        ws1["G3"] = "661-762-6200"
        ws1["J3"] = DEFAULT_TAX_RATE
        ws1["J3"].number_format = "0.000"

        ws1["B4"] = "General Manager:"
        ws1["B4"].font = bold_font
        ws1["D4"] = "MARIANNA BUONI"

        headers_r6 = {
            1: "#",
            2: "Item Description",
            3: "Reused?",
            4: "Size",
            5: "Color",
            6: "PS Item ID / Catalog #",
            7: "Qty on Hand",
            8: "Unit of Measure",
            10: "Price per Unit",
            11: "Extension",
            12: "Lab Zone",
            13: "Usage",
            14: "Cabinet / Shelf",
            15: "Earliest Expiration",
            16: "Bench / Stock Status",
        }
        for col_idx, text in headers_r6.items():
            c = ws1.cell(6, col_idx, text)
            c.fill = crimson_fill
            c.font = header_font
            c.alignment = Alignment(horizontal="center" if col_idx not in (2, 6, 14, 16) else "left", vertical="center")

        ws1.cell(7, 3, "Y/N").font = Font(italic=True, size=9)
        ws1.cell(7, 10, "WITHOUT SALES TAX/PST").font = Font(italic=True, size=9)
        ws1.cell(7, 11, "INCL SLS TAX/PST").font = Font(italic=True, size=9)

        cur_row = 8
        current_cat = None
        first_data_row = 8
        seq = 1
        today_d = date.today()
        enriched_all = []

        for r in items:
            item_d = dict(r)
            enriched = enrich_item_operational_fields(
                item_d, lots_by_item.get(r["id"], []), today_date=today_d, strip_cost=False
            )
            enriched_all.append(enriched)

            if item_d["category"] != current_cat:
                current_cat = item_d["category"]
                cat_cell = ws1.cell(cur_row, 2, current_cat)
                cat_cell.font = bold_font
                for ci in range(1, 17):
                    ws1.cell(cur_row, ci).fill = cat_fill
                cur_row += 1

            cat_label = item_d.get("raw_catalog_label") or item_d.get("catalog_id") or ""
            bench_note = ""
            if enriched["stock_status"] == "IN_USE_SLOW":
                bench_note = "Bottle In Use (Slow-Move)"
            elif enriched["stock_status"] == "LEGACY":
                bench_note = "Legacy / Not Stocked"
            elif enriched.get("has_bench_bottle"):
                bench_note = "Bottle In Use + Sealed Backup"

            ws1.cell(cur_row, 1, seq)
            ws1.cell(cur_row, 2, item_d["item_description"])
            ws1.cell(cur_row, 3, item_d.get("reused") or "N")
            ws1.cell(cur_row, 4, item_d.get("size") or "")
            ws1.cell(cur_row, 5, item_d.get("color") or "")
            ws1.cell(cur_row, 6, cat_label)
            ws1.cell(cur_row, 7, float(item_d.get("qty_on_hand") or 0))
            ws1.cell(cur_row, 8, item_d.get("uom") or "EA")
            ws1.cell(cur_row, 10, float(item_d.get("unit_price_usd") or 0)).number_format = "$#,##0.00"
            ext_cell = ws1.cell(cur_row, 11, f"=J{cur_row}*G{cur_row}*(1+$J$3)")
            ext_cell.number_format = "$#,##0.00"
            ws1.cell(cur_row, 12, item_d.get("lab_zone") or "GEN LAB")
            ws1.cell(cur_row, 13, item_d.get("usage_freq") or "")
            ws1.cell(cur_row, 14, item_d.get("cabinet_shelf") or "")
            ws1.cell(cur_row, 15, enriched.get("effective_expiration_date") or "")
            ws1.cell(cur_row, 16, bench_note)

            for ci in range(1, 17):
                ws1.cell(cur_row, ci).border = cell_border

            seq += 1
            cur_row += 1

        last_data_row = max(first_data_row, cur_row - 1)
        cur_row += 1
        ws1.cell(cur_row, 10, "Total LAB Inventory (incl. Tax):").font = bold_font
        tot_cell = ws1.cell(cur_row, 11, f"=SUM(K{first_data_row}:K{last_data_row})")
        tot_cell.font = bold_font
        tot_cell.number_format = "$#,##0.00"

        col_widths_1 = {1: 6, 2: 46, 3: 8, 4: 8, 5: 8, 6: 28, 7: 13, 8: 10, 9: 3, 10: 15, 11: 16, 12: 12, 13: 11, 14: 22, 15: 16, 16: 26}
        for ci, w in col_widths_1.items():
            ws1.column_dimensions[get_column_letter(ci)].width = w

        # --- Sheet 2: Lab QA-QC Expirations & Lots ---
        ws2 = wb.create_sheet("Lab QA-QC Expirations & Lots")
        s2_headers = [
            "Line #", "Item Description", "Category", "Lab Zone", "Cabinet / Shelf",
            "Hazard Class", "Lot # / Scope", "Bottle Label", "Lot / Row Qty",
            "Opened Date", "Expiration Date", "Days Remaining", "QA/QC Status", "Notes / CoA"
        ]
        for ci, h in enumerate(s2_headers, 1):
            c = ws2.cell(1, ci, h)
            c.fill = navy_fill
            c.font = header_font

        r2 = 2
        for en in enriched_all:
            if en["stock_status"] == "LEGACY":
                continue
            if en["lots"]:
                for lt in en["lots"]:
                    ws2.cell(r2, 1, en.get("line_no") or "")
                    ws2.cell(r2, 2, en["item_description"])
                    ws2.cell(r2, 3, en["category"])
                    ws2.cell(r2, 4, en["lab_zone"])
                    ws2.cell(r2, 5, en.get("cabinet_shelf") or "")
                    ws2.cell(r2, 6, en.get("hazard_class") or "")
                    ws2.cell(r2, 7, lt.get("lot_number") or "")
                    ws2.cell(r2, 8, lt.get("bottle_label") or "")
                    ws2.cell(r2, 9, lt.get("qty") or 1)
                    ws2.cell(r2, 10, lt.get("opened_date") or "")
                    ws2.cell(r2, 11, lt.get("expiration_date") or "")
                    ws2.cell(r2, 12, lt.get("days_until_expiration") if lt.get("days_until_expiration") is not None else "")
                    ws2.cell(r2, 13, f"{lt.get('status')} ({lt.get('exp_status')})")
                    ws2.cell(r2, 14, lt.get("coa_notes") or "")
                    if lt.get("exp_status") == "EXPIRED":
                        ws2.cell(r2, 13).fill = danger_fill
                    elif lt.get("exp_status") == "EXPIRING_SOON":
                        ws2.cell(r2, 13).fill = warn_fill
                    r2 += 1
            elif en.get("effective_expiration_date") or en.get("tracks_expiration"):
                ws2.cell(r2, 1, en.get("line_no") or "")
                ws2.cell(r2, 2, en["item_description"])
                ws2.cell(r2, 3, en["category"])
                ws2.cell(r2, 4, en["lab_zone"])
                ws2.cell(r2, 5, en.get("cabinet_shelf") or "")
                ws2.cell(r2, 6, en.get("hazard_class") or "")
                ws2.cell(r2, 7, "Open Bottle (In Use)" if en["stock_status"] == "IN_USE_SLOW" else "Item-Level")
                ws2.cell(r2, 8, "")
                ws2.cell(r2, 9, en["qty_on_hand"])
                ws2.cell(r2, 10, en.get("opened_date") or "")
                ws2.cell(r2, 11, en.get("effective_expiration_date") or "")
                ws2.cell(r2, 12, en.get("days_until_expiration") if en.get("days_until_expiration") is not None else "")
                ws2.cell(r2, 13, en["exp_status"])
                ws2.cell(r2, 14, en.get("sds_notes") or "")
                if en["exp_status"] == "EXPIRED":
                    ws2.cell(r2, 13).fill = danger_fill
                elif en["exp_status"] == "EXPIRING_SOON":
                    ws2.cell(r2, 13).fill = warn_fill
                r2 += 1

        for ci, w in enumerate([8, 44, 26, 11, 20, 18, 16, 16, 12, 14, 15, 14, 22, 30], 1):
            ws2.column_dimensions[get_column_letter(ci)].width = w

        # --- Sheet 3: Vendor Reorder List ---
        ws3 = wb.create_sheet("Vendor Reorder List")
        s3_headers = [
            "Vendor", "Catalog / Item #", "Item Description", "Lab Zone",
            "Usage", "On Hand", "Min Par", "Suggested Order Qty", "UOM", "Stock Status"
        ]
        for ci, h in enumerate(s3_headers, 1):
            c = ws3.cell(1, ci, h)
            c.fill = crimson_fill
            c.font = header_font

        reorder_items = sorted(
            [e for e in enriched_all if e["stock_status"] in ("OUT_OF_STOCK", "LOW_STOCK")],
            key=lambda x: (x.get("vendor_name") or "", 0 if x["stock_status"] == "OUT_OF_STOCK" else 1, x.get("line_no") or 9999),
        )
        for idx, e in enumerate(reorder_items, 2):
            ws3.cell(idx, 1, e.get("vendor_name") or "Fisher Scientific")
            ws3.cell(idx, 2, e.get("catalog_id") or "")
            ws3.cell(idx, 3, e["item_description"])
            ws3.cell(idx, 4, e["lab_zone"])
            ws3.cell(idx, 5, e.get("usage_freq") or "")
            ws3.cell(idx, 6, e["qty_on_hand"])
            ws3.cell(idx, 7, e["min_par_qty"])
            ws3.cell(idx, 8, e["suggested_order_qty"])
            ws3.cell(idx, 9, e["uom"])
            st_cell = ws3.cell(idx, 10, "OUT OF STOCK" if e["stock_status"] == "OUT_OF_STOCK" else "BELOW PAR")
            st_cell.fill = danger_fill if e["stock_status"] == "OUT_OF_STOCK" else warn_fill

        for ci, w in enumerate([20, 18, 46, 11, 11, 11, 11, 18, 9, 16], 1):
            ws3.column_dimensions[get_column_letter(ci)].width = w

        out_stream = io.BytesIO()
        wb.save(out_stream)
        out_stream.seek(0)
        return out_stream
    finally:
        if own_conn:
            conn.close()
