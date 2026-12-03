"""
Single-source-of-truth domain helpers for 68BL Facility Operations:
- Normalized truck/scale ticket tonnage & pounds calculations
- WMU disposal bucket classification (Unit 35, Unit 31, STU, Drums)
- Active truck SQL filtering & normalized SQL expressions
- Algorithmic facility holiday calendar (works accurately for any year)
- Excel sheet title sanitization & formula-injection neutralization
"""

import calendar
import re
from datetime import date, timedelta


EXCLUDED_TRUCK_STATUSES = ('REJECTED', 'VOID', 'VOIDED')
OPEN_TRUCK_STATUSES = ('WEIGHED IN',)

STU_ROUTING_CODES = frozenset({'CCS', 'CCSS', 'CCSF', 'CCSM', 'STU', 'D23', 'D80L', 'LLF'})
U31_WIN_CODES = frozenset({'CBPS', 'CNOS'})
DRUM_ROUTING_CODES = frozenset({'DRUM', 'DRUMS', 'LAB', 'LABPACK'})


def active_truck_filter_sql(alias=''):
    """Return SQL predicate excluding REJECTED, VOID, and VOIDED truck_logs rows."""
    p = f"{alias}." if alias else ""
    return f"UPPER(COALESCE({p}test_status, '')) NOT IN ('REJECTED', 'VOID', 'VOIDED')"


ACTIVE_TRUCK_FILTER_SQL = active_truck_filter_sql()


def sql_normalized_tons_expr(alias=''):
    """
    SQL CASE expression converting a truck_logs row to net tons consistently:
    - Open (WEIGHED IN) or REJECTED/VOID/VOIDED rows -> 0.0
    - net_weight > 500 -> treated as lbs (/ 2000.0)
    - net_weight > 0 -> treated as tons
    - net_weight == 0 with BOTH gross_weight > 0 AND exit_weight > 0 -> (gross - exit) / 2000.0
    - Otherwise -> 0.0
    """
    p = f"{alias}." if alias else ""
    return (
        f"CASE "
        f"WHEN UPPER(COALESCE({p}test_status, '')) IN ('REJECTED', 'VOID', 'VOIDED', 'WEIGHED IN') THEN 0.0 "
        f"WHEN COALESCE({p}net_weight, 0) > 500 THEN {p}net_weight / 2000.0 "
        f"WHEN COALESCE({p}net_weight, 0) > 0 THEN {p}net_weight "
        f"WHEN COALESCE({p}gross_weight, 0) > 0 AND COALESCE({p}exit_weight, 0) > 0 "
        f"     AND {p}gross_weight > {p}exit_weight THEN ({p}gross_weight - {p}exit_weight) / 2000.0 "
        f"ELSE 0.0 END"
    )


def _safe_float(val, default=0.0):
    if val is None or val == '':
        return default
    try:
        return float(val)
    except (ValueError, TypeError):
        return default


def compute_ticket_tons_and_lbs(net_weight, gross_weight=0.0, exit_weight=0.0, test_status=None):
    """
    Convert raw scale weight fields into (net_tons, net_lbs) consistently.
    Open ('WEIGHED IN') and voided/rejected tickets always return (0.0, 0.0).
    Unweighed-out trucks (gross > 0 but exit <= 0 and net <= 0) also return (0.0, 0.0)
    instead of inflating tonnage with full gross vehicle weight.
    """
    status_up = str(test_status or '').strip().upper()
    if status_up in EXCLUDED_TRUCK_STATUSES or status_up in OPEN_TRUCK_STATUSES:
        return 0.0, 0.0

    nw = _safe_float(net_weight, 0.0)
    gw = _safe_float(gross_weight, 0.0)
    ew = _safe_float(exit_weight, 0.0)

    if nw > 500.0:
        return nw / 2000.0, nw
    if nw > 0.0:
        return nw, nw * 2000.0
    if gw > 0.0 and ew > 0.0:
        lbs = max(0.0, gw - ew)
        return lbs / 2000.0, lbs
    return 0.0, 0.0


def compute_ticket_tons(row):
    """Compute net tons from a dict or sqlite3.Row representing a truck_logs record."""
    if row is None:
        return 0.0
    getter = row.get if isinstance(row, dict) else (lambda k, d=None: row[k] if k in row.keys() else d)
    tons, _ = compute_ticket_tons_and_lbs(
        getter('net_weight', 0.0),
        getter('gross_weight', 0.0),
        getter('exit_weight', 0.0),
        getter('test_status', None),
    )
    return tons


def classify_wmu_bucket(cell_location, win_code='', routing_code='', include_drum=False):
    """
    Classify a load/ticket into canonical WMU disposal buckets:
    - 'U31': Unit 31 Pond Liquids
    - 'STU': Unit 34 Stabilization Treatment Unit / Bays
    - 'DRUM': Drum / Container loads (when include_drum=True)
    - 'U35': Unit 35 Landfill (default)
    """
    wmu = str(cell_location or '').strip().upper()
    win = str(win_code or '').strip().upper()
    rc = str(routing_code or '').strip().upper()

    if ('31' in wmu) or wmu.startswith('U31') or (win in U31_WIN_CODES) or (rc in U31_WIN_CODES):
        return 'U31'
    if (
        wmu.startswith('34')
        or 'STU' in wmu
        or 'BAY' in wmu
        or wmu in STU_ROUTING_CODES
        or win in STU_ROUTING_CODES
        or rc in STU_ROUTING_CODES
    ):
        return 'STU'
    if include_drum and ('DRUM' in wmu or wmu in DRUM_ROUTING_CODES or rc in DRUM_ROUTING_CODES):
        return 'DRUM'
    return 'U35'


def _nth_weekday_of_month(year, month, weekday, n):
    """Return date of the n-th (1-indexed) weekday (0=Mon..6=Sun) in (year, month)."""
    first_wd, _ = calendar.monthrange(year, month)
    offset = (weekday - first_wd) % 7
    day = 1 + offset + (n - 1) * 7
    return date(year, month, day)


def _last_weekday_of_month(year, month, weekday):
    """Return date of the last weekday (0=Mon..6=Sun) in (year, month)."""
    _, last_day = calendar.monthrange(year, month)
    last_dt = date(year, month, last_day)
    offset = (last_dt.weekday() - weekday) % 7
    return last_dt - timedelta(days=offset)


def get_facility_holidays(year):
    """
    Algorithmically compute Clean Harbors Buttonwillow facility holidays for any year.
    Includes fixed dates (New Year's, Independence Day, Christmas) plus computed floating
    US holidays (Memorial Day + Tuesday after, Labor Day, Thanksgiving + Friday after).
    """
    yr = int(year)
    memorial = _last_weekday_of_month(yr, 5, calendar.MONDAY)
    labor = _nth_weekday_of_month(yr, 9, calendar.MONDAY, 1)
    thanksgiving = _nth_weekday_of_month(yr, 11, calendar.THURSDAY, 4)

    holidays = {
        date(yr, 1, 1),
        date(yr, 1, 2),
        memorial,
        memorial + timedelta(days=1),
        date(yr, 7, 3),
        date(yr, 7, 4),
        labor,
        thanksgiving,
        thanksgiving + timedelta(days=1),
        date(yr, 12, 24),
        date(yr, 12, 25),
        date(yr, 12, 26),
    }
    return {d.isoformat() for d in holidays}


_INVALID_SHEET_CHARS_RE = re.compile(r'[:\\/?*\[\]]')


def sanitize_excel_sheet_title(title, default='Sheet'):
    """Sanitize a string to satisfy openpyxl's 31-char and forbidden-character rules."""
    cleaned = _INVALID_SHEET_CHARS_RE.sub('_', str(title or '').strip())
    cleaned = cleaned.strip("'").strip()
    if not cleaned:
        cleaned = default
    return cleaned[:31]


def neutralize_excel_formula(val):
    """
    Neutralize leading formula characters (=, +, -, @, tab, CR) on untrusted strings
    when writing user-entered text cells into Excel workbooks.
    Numeric values and None are returned unchanged.
    """
    if not isinstance(val, str) or not val:
        return val
    if val[0] in ('=', '+', '-', '@', '\t', '\r'):
        # Preserve negative numbers if string is purely numeric (e.g. "-12.5")
        if val[0] == '-':
            try:
                float(val)
                return val
            except ValueError:
                pass
        return "'" + val
    return val
