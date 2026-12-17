# database.py
import warnings
warnings.filterwarnings('ignore', category=UserWarning, module='openpyxl')
import sqlite3
import os
import re

import threading
import tempfile

_excel_cache = None
_excel_cache_path = None
_excel_cache_mtime = None
_excel_row_index = None
_excel_row_index_df_id = None
_excel_cache_lock = threading.Lock()
_excel_load_lock = threading.Lock()
_excel_prewarm_inflight = False
_excel_watcher_started = False

_WVI_DIR_CACHE = {}
_WVI_SINGLE_STAT_CACHE = {}
_WVI_DIR_ONLINE_CACHE = {}
_WVI_DIR_LOCK = threading.Lock()
_WVI_DIR_TTL_SECONDS = 600.0
_WVI_SINGLE_STAT_TTL_SECONDS = 300.0
_WVI_ONLINE_OK_TTL_SECONDS = 120.0
_WVI_ONLINE_ERR_TTL_SECONDS = 30.0

import shared_state
from shared_state import MASTER_EXCEL_PATH

from functools import lru_cache

@lru_cache(maxsize=32)
def _is_network_drive(path):
    if not path:
        return False
    if str(path).startswith(r'\\'):
        return True
    if os.name == 'nt':
        try:
            import ctypes
            drive = os.path.splitdrive(os.path.abspath(path))[0]
            if drive:
                return (ctypes.windll.kernel32.GetDriveTypeW(drive + "\\") == 4)
        except Exception:
            pass
    return False

_configured_wal_dbs = set()
_configured_wal_lock = threading.Lock()


def _ensure_profile_sync_columns(conn):
    """Ensure additive profile/WA timestamp columns exist on pre-existing DB snapshots."""
    try:
        tables = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('profiles', 'waste_acceptance_log', 'profile_wvi', 'voc_analyzer_logs')"
            ).fetchall()
        }
        if 'profiles' in tables:
            p_cols = {r[1] for r in conn.execute("PRAGMA table_info(profiles)").fetchall()}
            for col_name, col_type in (
                ('last_modified_epoch', 'REAL'),
                ('last_excel_status', 'TEXT'),
                ('last_excel_exp_date', 'TEXT'),
                ('notes_revisions', 'TEXT'),
            ):
                if col_name not in p_cols:
                    conn.execute(f"ALTER TABLE profiles ADD COLUMN {col_name} {col_type}")
        if 'profile_wvi' in tables:
            pw_cols = {r[1] for r in conn.execute("PRAGMA table_info(profile_wvi)").fetchall()}
            if 'file_mtime' not in pw_cols:
                conn.execute("ALTER TABLE profile_wvi ADD COLUMN file_mtime REAL")
        if 'waste_acceptance_log' in tables:
            w_cols = {r[1] for r in conn.execute("PRAGMA table_info(waste_acceptance_log)").fetchall()}
            if 'status_updated_at' not in w_cols:
                conn.execute("ALTER TABLE waste_acceptance_log ADD COLUMN status_updated_at DATETIME")
                conn.execute("UPDATE waste_acceptance_log SET status_updated_at = COALESCE(last_updated, date_added) WHERE status_updated_at IS NULL")
            if 'status_updated_epoch' not in w_cols:
                conn.execute("ALTER TABLE waste_acceptance_log ADD COLUMN status_updated_epoch REAL")
        if 'voc_analyzer_logs' in tables:
            v_cols = {r[1] for r in conn.execute("PRAGMA table_info(voc_analyzer_logs)").fetchall()}
            if 'gc_voc_value' not in v_cols:
                conn.execute("ALTER TABLE voc_analyzer_logs ADD COLUMN gc_voc_value REAL")
        conn.commit()
    except Exception:
        pass


def get_db_connection(db_path=None):
    target_db = db_path or shared_state.DB_PATH
    conn = sqlite3.connect(target_db, timeout=30)
    conn.row_factory = sqlite3.Row 
    conn.execute('PRAGMA busy_timeout = 30000;')
    is_net = _is_network_drive(target_db)
    if not is_net:
        # Per-connection PRAGMAs: synchronous=NORMAL is safe in WAL mode and avoids fsync stalls
        conn.execute('PRAGMA synchronous=NORMAL;')
        conn.execute('PRAGMA cache_size=-16000;')
        conn.execute('PRAGMA temp_store=MEMORY;')
    
    # Configure persistent journal mode & ensure sync schema once per target DB path (thread-safe)
    if target_db not in _configured_wal_dbs:
        with _configured_wal_lock:
            if target_db not in _configured_wal_dbs:
                if is_net:
                    conn.execute('PRAGMA journal_mode=DELETE;')
                else:
                    conn.execute('PRAGMA journal_mode=WAL;')
                _ensure_profile_sync_columns(conn)
                _configured_wal_dbs.add(target_db)
        
    return conn


def clear_db_connection_caches(db_path=None):
    """Clear per-DB cached setup sets (e.g. after hot database restore or Pull Live DB)."""
    import sys as _sys
    abs_target = os.path.abspath(db_path) if db_path else None

    def _evict_key_set(cache_set, lock=None):
        if lock is not None:
            with lock:
                if abs_target:
                    to_drop = {k for k in cache_set if k == db_path or k == abs_target or str(k).startswith(abs_target + "|")}
                    cache_set.difference_update(to_drop)
                else:
                    cache_set.clear()
        else:
            if abs_target:
                to_drop = {k for k in cache_set if k == db_path or k == abs_target or str(k).startswith(abs_target + "|")}
                cache_set.difference_update(to_drop)
            else:
                cache_set.clear()

    with _configured_wal_lock:
        if db_path:
            _configured_wal_dbs.discard(db_path)
            if abs_target:
                _configured_wal_dbs.discard(abs_target)
        else:
            _configured_wal_dbs.clear()

    # Evict per-module DDL/schema initialization caches so in-place SQLite backups/restores re-verify tables
    for mod_name, set_attr, lock_attr in (
        ('dtsc_inspection_services', '_DTSC_INITIALIZED_DBS', '_DTSC_SCHEMA_LOCK'),
        ('admin_services', '_ADMIN_SCHEMA_INITIALIZED_DBS', '_ADMIN_SCHEMA_LOCK'),
        ('tonnage_services', '_TONNAGE_INITIALIZED_DBS', '_TONNAGE_SCHEMA_LOCK'),
    ):
        mod = _sys.modules.get(mod_name)
        if mod is not None:
            cache_set = getattr(mod, set_attr, None)
            lock_obj = getattr(mod, lock_attr, None)
            if isinstance(cache_set, set):
                _evict_key_set(cache_set, lock_obj)

def parse_ph_from_any_text(*text_sources):
    for src in text_sources:
        if not src:
            continue
        s = str(src).strip().upper()
        if 'PH' not in s:
            continue

        range_match = re.search(r'PH[^\d]*(\d+\.?\d*)\s*(?:TO|-|UNTIL)\s*(\d+\.?\d*)', s)
        if range_match:
            try:
                min_v = float(range_match.group(1))
                max_v = float(range_match.group(2))
                if min_v <= max_v and max_v <= 14.0:
                    return f"{min_v} - {max_v}"
            except (ValueError, TypeError):
                pass

        if 'NEUTRAL' in s or 'PH 7' in s or 'PH: 7' in s:
            return "4.0 - 10.0"

        gt_match = re.search(r'PH\s*>=?\s*(\d+\.?\d*)', s)
        if gt_match:
            try:
                val = float(gt_match.group(1))
                if val <= 14.0:
                    return f"{val} - 14.0"
            except (ValueError, TypeError):
                pass

        lt_match = re.search(r'PH\s*<=?\s*(\d+\.?\d*)', s)
        if lt_match:
            try:
                val = float(lt_match.group(1))
                if val <= 14.0:
                    return f"0.0 - {val}"
            except (ValueError, TypeError):
                pass

    return None

def extract_color_from_text(text):
    if not text:
        return None
    t = str(text).upper()
    colors = ['BROWN', 'BLACK', 'GRAY', 'GREY', 'YELLOW', 'RED', 'WHITE', 'TAN', 'GREEN', 'BLUE', 'CREAM', 'CLEAR', 'VARIOUS']
    matched = [c for c in colors if c in t]
    return "/".join(matched) if matched else None

def _get_wvi_dir_map(wvi_dir=None, force_rescan=False):
    """Scan WVI directory once per TTL window, picking newest file (.xls/.xlsx) per profile stem."""
    import time as _wvi_time
    target_dir = wvi_dir or os.environ.get("WVI_DIR", r"I:\Buttonwillow\WAP\WVI")
    now_mono = _wvi_time.monotonic()
    if not force_rescan:
        with _WVI_DIR_LOCK:
            cached_dir = _WVI_DIR_CACHE.get(target_dir)
            if cached_dir and (now_mono - cached_dir[0]) < _WVI_DIR_TTL_SECONDS:
                return cached_dir[1]

    scanned_map = None
    try:
        if os.path.isdir(target_dir):
            scanned_map = {}
            with os.scandir(target_dir) as it:
                for entry in it:
                    try:
                        if not entry.is_file() or entry.name.startswith('~$'):
                            continue
                        stem, ext = os.path.splitext(entry.name)
                        ext_low = ext.lower()
                        if ext_low not in ('.xls', '.xlsx'):
                            continue
                        stem_up = stem.strip().upper()
                        if not stem_up:
                            continue
                        mtime = float(entry.stat().st_mtime)
                        prev = scanned_map.get(stem_up)
                        if prev is None:
                            scanned_map[stem_up] = (entry.path, entry.name, mtime)
                        else:
                            prev_mtime = prev[2]
                            # Pick newer file; on tie prefer .xlsx over .xls
                            if (mtime > prev_mtime + 1e-6) or (
                                abs(mtime - prev_mtime) <= 1e-6 and ext_low == '.xlsx' and not prev[1].lower().endswith('.xlsx')
                            ):
                                scanned_map[stem_up] = (entry.path, entry.name, mtime)
                    except OSError:
                        continue
    except OSError:
        scanned_map = None

    with _WVI_DIR_LOCK:
        _WVI_DIR_CACHE[target_dir] = (now_mono, scanned_map)
    return scanned_map


def _is_wvi_dir_reachable(target_dir, is_net):
    """Check whether WVI directory is reachable, caching network checks briefly to avoid repeated SMB calls."""
    import time as _wvi_time
    if not target_dir:
        return False
    if not is_net:
        try:
            return os.path.isdir(target_dir)
        except OSError:
            return False

    now_mono = _wvi_time.monotonic()
    with _WVI_DIR_LOCK:
        cached = _WVI_DIR_ONLINE_CACHE.get(target_dir)
        if cached:
            ttl = _WVI_ONLINE_OK_TTL_SECONDS if cached[1] else _WVI_ONLINE_ERR_TTL_SECONDS
            if (now_mono - cached[0]) < ttl:
                return cached[1]
    try:
        reachable = os.path.isdir(target_dir)
    except OSError:
        reachable = False
    with _WVI_DIR_LOCK:
        _WVI_DIR_ONLINE_CACHE[target_dir] = (now_mono, reachable)
    return reachable


def _find_single_wvi_file(profile_number, wvi_dir=None, allow_network_stat=True):
    """Look up a single profile's WVI file (.xlsx/.xls) directly without scanning the full WVI directory.

    Returns (dir_reachable: bool, candidate: (file_path, filename, mtime) | None).
    - Uses warm full directory map if already cached (O(1)).
    - On network drives, uses per-profile stat cache (5 min TTL) and honors allow_network_stat=False
      by deferring without SMB I/O (returning (False, None)).
    - On local drives, stats only <PROFILE>.xlsx and <PROFILE>.xls directly (~0.05 ms).
    """
    import stat as _stat
    import time as _wvi_time

    prof_up = str(profile_number or '').strip().upper()
    if not prof_up:
        return (True, None)

    target_dir = wvi_dir or os.environ.get("WVI_DIR", r"I:\Buttonwillow\WAP\WVI")
    is_net = _is_network_drive(target_dir)
    now_mono = _wvi_time.monotonic()

    with _WVI_DIR_LOCK:
        cached_dir = _WVI_DIR_CACHE.get(target_dir)
        if cached_dir and (now_mono - cached_dir[0]) < _WVI_DIR_TTL_SECONDS:
            if cached_dir[1] is None:
                return (False, None)
            return (True, cached_dir[1].get(prof_up))
        if is_net:
            cached_single = _WVI_SINGLE_STAT_CACHE.get((target_dir, prof_up))
            if cached_single and (now_mono - cached_single[0]) < _WVI_SINGLE_STAT_TTL_SECONDS:
                return (True, cached_single[1])

    if is_net and not allow_network_stat:
        return (False, None)

    if not _is_wvi_dir_reachable(target_dir, is_net):
        return (False, None)

    best = None
    for ext in ('.xlsx', '.xls'):
        fname = f"{prof_up}{ext}"
        fpath = os.path.join(target_dir, fname)
        try:
            st = os.stat(fpath)
            if not _stat.S_ISREG(st.st_mode):
                continue
            mtime = float(st.st_mtime)
            if best is None:
                best = (fpath, fname, mtime)
            else:
                prev_mtime = best[2]
                # Pick newer file; on tie prefer .xlsx over .xls
                if (mtime > prev_mtime + 1e-6) or (
                    abs(mtime - prev_mtime) <= 1e-6 and ext == '.xlsx' and not best[1].lower().endswith('.xlsx')
                ):
                    best = (fpath, fname, mtime)
        except FileNotFoundError:
            continue
        except OSError:
            if is_net:
                with _WVI_DIR_LOCK:
                    _WVI_DIR_ONLINE_CACHE[target_dir] = (now_mono, False)
                return (False, None)
            continue

    if is_net:
        with _WVI_DIR_LOCK:
            _WVI_SINGLE_STAT_CACHE[(target_dir, prof_up)] = (now_mono, best)
    return (True, best)


def wvi_needs_refresh(profile_number, cached_filename=None, cached_mtime=None, cached_is_synced=1, allow_network_stat=True):
    """Return True if a WVI file on disk is newer or different from the cached profile_wvi row."""
    prof_up = str(profile_number or '').strip().upper()
    if not prof_up:
        return False
    reachable, candidate = _find_single_wvi_file(prof_up, allow_network_stat=allow_network_stat)
    if not reachable or not candidate:
        return False
    _, found_filename, found_mtime = candidate
    if not cached_is_synced or not cached_filename or str(cached_filename).strip().upper() != str(found_filename).strip().upper():
        return True
    if cached_mtime is None:
        return True
    try:
        return abs(float(cached_mtime) - float(found_mtime)) >= 1.0
    except (TypeError, ValueError):
        return True


def sync_profile_from_wvi_file(conn, profile_number, commit=True, allow_network_stat=True):
    r"""
    On-demand WVI File Sync (Per-Profile).
    Reads from I:\Buttonwillow\WAP\WVI\<PROFILE>.xls / .xlsx (newest mtime wins).
    Supports both legacy .xls layout and modern 2-column .xlsx layout.
    Caches parsed specs + file_mtime in SQLite profile_wvi table.
    """
    if not profile_number:
        return None

    profile_clean = str(profile_number).strip().upper()
    _ensure_profile_sync_columns(conn)

    try:
        w_row = conn.execute("SELECT * FROM profile_wvi WHERE TRIM(UPPER(profile)) = ?", (profile_clean,)).fetchone()
    except Exception:
        w_row = None

    reachable, candidate = _find_single_wvi_file(profile_clean, allow_network_stat=allow_network_stat)
    if not reachable:
        # Network WVI folder is temporarily offline/unreachable or deferred: do NOT poison is_synced = 1
        return dict(w_row) if w_row else None

    if not candidate:
        if w_row and w_row['is_synced'] == 1 and not w_row['filename']:
            return dict(w_row)
        try:
            conn.execute("INSERT OR IGNORE INTO profile_wvi (profile, is_synced) VALUES (?, 1)", (profile_clean,))
            conn.execute("UPDATE profile_wvi SET is_synced = 1 WHERE TRIM(UPPER(profile)) = ?", (profile_clean,))
            if commit:
                conn.commit()
        except Exception as ex:
            print(f"Error caching missing WVI for profile {profile_clean}: {ex}")
        return dict(w_row) if w_row else None

    file_path, found_filename, found_mtime = candidate
    cached_fn = w_row['filename'] if w_row else None
    cached_mt = w_row['file_mtime'] if (w_row and 'file_mtime' in w_row.keys()) else None
    if (
        w_row
        and w_row['is_synced'] == 1
        and cached_fn
        and str(cached_fn).strip().upper() == str(found_filename).strip().upper()
        and cached_mt is not None
    ):
        try:
            if abs(float(cached_mt) - float(found_mtime)) < 1.0:
                return dict(w_row)
        except (TypeError, ValueError):
            pass

    try:
        import pandas as pd
        from profile_services import clean_wvi_sulfide_spec, parse_ph_range

        if file_path.lower().endswith('.xlsx'):
            df = pd.read_excel(file_path, header=None, engine='openpyxl')
        else:
            df = pd.read_excel(file_path, header=None, engine='xlrd')

        data = {
            'profile': profile_clean, 'filename': found_filename,
            'generator_name': None, 'waste_name': None, 'physical_description': None,
            'ldr': None, 'state_waste_codes': None, 'federal_waste_codes': None,
            'dot_description': None, 'handling_instruction': None, 'sample_procedures': None,
            'verification_procedures': None, 'ph_min': None, 'ph_max': None, 'sulfides': None,
            'cyanide': None, 'free_liquids': None, 'flashpoint': None, 'unloading_instructions': None,
            'reactivity_codes': None, 'approved_date': None, 'expiration_date': None, 'lab_num': None,
            'voc_ppm': None, 'treatment_information': None, 'notes_revisions': None, 'color': None,
            'is_synced': 1, 'file_mtime': found_mtime,
        }

        def clean_bool(val):
            if pd.isna(val): return None
            val_str = str(val).replace('*', '').strip().upper()
            if val_str in ['YES', 'TRUE', 'POS', 'POSITIVE', 'Y']: return 'Yes'
            if val_str in ['NO', 'FALSE', 'NEG', 'NEGATIVE', 'NONE', 'ND', 'N', '<0.1']: return 'No'
            return val_str.title()

        def clean_date_val(val):
            if pd.isna(val): return None
            val_str = str(val).strip()
            if '00:00:00' in val_str:
                val_str = val_str.split()[0]
            try:
                serial = float(val_str)
                dt = pd.to_datetime(serial, unit='D', origin='1899-12-30')
                return dt.strftime('%Y-%m-%d')
            except ValueError:
                return val_str

        def join_row_values(row_data):
            vals = []
            for v in row_data:
                if pd.isna(v): continue
                v_str = str(v).strip()
                if not v_str: continue
                if v_str.endswith('.0') and v_str[:-2].isdigit():
                    v_str = v_str[:-2]
                vals.append(v_str)
            return ' '.join(vals).strip() if vals else None

        def norm_modern_label(val):
            if val is None or (isinstance(val, float) and pd.isna(val)):
                return ""
            return re.sub(r'\s+', ' ', str(val).strip().rstrip(':')).upper()

        # Detect modern 2-column side-by-side WVI layout (generated .xlsx WVI forms)
        is_modern_wvi = False
        for _, r_chk in df.head(15).iterrows():
            c0_up = norm_modern_label(r_chk.iloc[0] if len(r_chk) > 0 else None)
            c2_up = norm_modern_label(r_chk.iloc[2] if len(r_chk) > 2 else None)
            if 'WASTE VERIFICATION INSTRUCTIONS' in c0_up or c0_up == 'PROFILE NUMBER':
                is_modern_wvi = True
                break
            if any(c2_up.startswith(k) for k in ('PH RANGE', 'SULFIDE', 'CYANIDE', 'FEDERAL WASTE CODES')):
                is_modern_wvi = True
                break

        capturing_notes = False
        notes_lines = []
        raw_sulfide_cells = []

        if is_modern_wvi:
            for _, row in df.iterrows():
                col0 = row.iloc[0] if len(row) > 0 else None
                col1 = row.iloc[1] if len(row) > 1 else None
                col2 = row.iloc[2] if len(row) > 2 else None
                col3 = row.iloc[3] if len(row) > 3 else None

                l0 = norm_modern_label(col0)
                l2 = norm_modern_label(col2)

                if l0 and l0 not in ('NOTES / REVISIONS', 'NOTES/REVISIONS'):
                    capturing_notes = False

                if l0 in ('NOTES / REVISIONS', 'NOTES/REVISIONS'):
                    capturing_notes = True
                    nval = join_row_values(row.iloc[1:])
                    if nval:
                        notes_lines.append(nval)
                    continue
                elif capturing_notes and not l0:
                    nval = join_row_values(row.iloc[1:])
                    if nval:
                        notes_lines.append(nval)
                    continue

                for lbl, val in ((l0, col1), (l2, col3)):
                    if not lbl:
                        continue
                    has_val = val is not None and not (isinstance(val, float) and pd.isna(val)) and str(val).strip() != ''
                    v_str = str(val).strip() if has_val else ''
                    if lbl in ('PROFILE NUMBER', 'PROFILE'):
                        if v_str:
                            data['profile'] = v_str.upper()
                    elif lbl == 'APPROVED DATE' and has_val:
                        data['approved_date'] = clean_date_val(val)
                    elif lbl == 'EXPIRATION DATE' and has_val:
                        data['expiration_date'] = clean_date_val(val)
                    elif lbl == 'GENERATOR NAME' and has_val:
                        data['generator_name'] = v_str
                    elif lbl == 'WASTE NAME' and has_val:
                        data['waste_name'] = v_str
                    elif lbl in ('LAB NUMBER', 'LAB #', 'LAB.') and has_val:
                        data['lab_num'] = v_str[:-2] if (v_str.endswith('.0') and v_str[:-2].isdigit()) else v_str
                    elif lbl == 'PHYSICAL DESCRIPTION' and has_val:
                        data['physical_description'] = v_str
                        if not data['color']:
                            data['color'] = extract_color_from_text(v_str)
                    elif lbl == 'PH RANGE' and has_val:
                        pmin, pmax = parse_ph_range(v_str)
                        if pmin is not None:
                            data['ph_min'] = pmin
                        if pmax is not None:
                            data['ph_max'] = pmax
                    elif lbl in ('FLASH POINT', 'FLASHPOINT') and has_val:
                        data['flashpoint'] = v_str.upper()
                    elif lbl == 'CYANIDE' and has_val:
                        data['cyanide'] = clean_bool(val)
                    elif lbl == 'FREE LIQUIDS' and has_val:
                        data['free_liquids'] = clean_bool(val)
                    elif lbl in ('SULFIDES', 'SULFIDE'):
                        if has_val:
                            raw_sulfide_cells.append(val)
                    elif lbl in ('VOC PPM', 'VOC') and has_val:
                        try:
                            data['voc_ppm'] = float(v_str)
                        except (ValueError, TypeError):
                            pass
                    elif lbl == 'COLOR' and has_val:
                        data['color'] = v_str
                    elif lbl == 'DOT DESCRIPTION' and has_val:
                        data['dot_description'] = v_str
                    elif lbl == 'STATE WASTE CODES' and has_val:
                        data['state_waste_codes'] = v_str[:-2] if (v_str.endswith('.0') and v_str[:-2].isdigit()) else v_str
                    elif lbl == 'FEDERAL WASTE CODES' and has_val:
                        data['federal_waste_codes'] = v_str
                    elif lbl == 'REACTIVITY CODES' and has_val:
                        data['reactivity_codes'] = v_str
                    elif lbl in ('LDR REQUIRED', 'LDR') and has_val:
                        data['ldr'] = v_str
                    elif lbl == 'SAMPLE PROCEDURES' and has_val:
                        data['sample_procedures'] = v_str
                    elif lbl in ('HANDLING INSTRUCTIONS', 'HANDLING INSTRUCTION') and has_val:
                        data['handling_instruction'] = v_str
                    elif lbl in ('UNLOADING INSTRUCTIONS', 'UNLOADING & HANDLING INSTRUCTIONS', 'UNLOADING AND HANDLING INSTRUCTIONS') and has_val:
                        data['unloading_instructions'] = v_str
                    elif lbl == 'TREATMENT INFORMATION' and has_val:
                        data['treatment_information'] = v_str
                    elif lbl == 'VERIFICATION PROCEDURES' and has_val:
                        data['verification_procedures'] = v_str
        else:
            for _, row in df.iterrows():
                col0 = row.iloc[0] if len(row) > 0 else None
                col1 = row.iloc[1] if len(row) > 1 else None
                col2 = row.iloc[2] if len(row) > 2 else None
                col4 = row.iloc[4] if len(row) > 4 else None

                label0 = str(col0).strip().upper() if pd.notna(col0) else ""
                label1 = str(col1).strip().upper() if pd.notna(col1) else ""

                if label0 and label0 != 'NOTES/REVISIONS':
                    capturing_notes = False

                if label0 == 'PROFILE':
                    data['profile'] = str(col1).strip().upper() if pd.notna(col1) else profile_clean
                elif label0 == 'GENERATOR NAME':
                    data['generator_name'] = join_row_values(row.iloc[1:])
                elif label0 == 'WASTE NAME':
                    data['waste_name'] = join_row_values(row.iloc[1:])
                elif label0 == 'PHYSICAL DESCRIPTION':
                    data['physical_description'] = join_row_values(row.iloc[1:])
                    data['color'] = extract_color_from_text(data['physical_description'])
                elif label0 == 'LDR':
                    data['ldr'] = join_row_values(row.iloc[1:])
                elif label0 == 'STATE WASTE CODES':
                    data['state_waste_codes'] = join_row_values(row.iloc[1:])
                elif label0 == 'FEDERAL WASTE CODES':
                    data['federal_waste_codes'] = join_row_values(row.iloc[1:])
                elif label0 == 'DOT DESCRIPTION':
                    data['dot_description'] = join_row_values(row.iloc[1:])
                elif label0 == 'HANDLING INSTRUCTION':
                    data['handling_instruction'] = join_row_values(row.iloc[1:])
                elif label0 == 'SAMPLE PROCEDURES':
                    data['sample_procedures'] = join_row_values(row.iloc[1:])
                elif label0 == 'VERIFICATION PROCEDURES':
                    data['verification_procedures'] = join_row_values(row.iloc[1:])
                elif label0 == 'UNLOADING INSTRUCTIONS':
                    data['unloading_instructions'] = join_row_values(row.iloc[1:])
                elif label0 == 'REACTIVITY CODES':
                    data['reactivity_codes'] = join_row_values(row.iloc[1:])
                elif label0 == 'APPROVED DATE':
                    data['approved_date'] = clean_date_val(col1)
                elif label0 == 'EXPIRATION DATE':
                    data['expiration_date'] = clean_date_val(col1)
                elif label0 == 'TREATMENT INFORMATION':
                    data['treatment_information'] = join_row_values(row.iloc[1:])

                if label0 == 'NOTES/REVISIONS':
                    capturing_notes = True
                    val = join_row_values(row.iloc[1:])
                    if val:
                        notes_lines.append(val)
                elif capturing_notes and not label0:
                    val = join_row_values(row.iloc[1:])
                    if val:
                        notes_lines.append(val)

                if 'PH RANGE' in label1:
                    try:
                        data['ph_min'] = float(col2) if pd.notna(col2) else None
                        data['ph_max'] = float(col4) if pd.notna(col4) else None
                    except Exception:
                        pass
                elif 'SULFIDE' in label1:
                    raw_sulfide_cells.extend(list(row.iloc[2:6]))
                elif 'CYANIDE' in label1:
                    data['cyanide'] = clean_bool(col2)
                elif 'FREE LIQUIDS' in label1:
                    data['free_liquids'] = clean_bool(col2)
                elif 'FLASHPOINT' in label1 or 'FLASH POINT' in label1:
                    data['flashpoint'] = str(col2).strip().upper() if pd.notna(col2) else None
                elif 'LAB.' in label1 or 'LAB #' in label1:
                    data['lab_num'] = str(col2).strip() if pd.notna(col2) else None
                elif 'VOC' in label1:
                    try:
                        data['voc_ppm'] = float(col2) if pd.notna(col2) else None
                    except Exception:
                        pass

        if notes_lines:
            data['notes_revisions'] = '; '.join(notes_lines)
            if not data['color']:
                data['color'] = extract_color_from_text(data['notes_revisions'])

        data['sulfides'] = clean_wvi_sulfide_spec(*raw_sulfide_cells, notes_text=data['notes_revisions'])

        cols_order = [
            'profile', 'filename', 'generator_name', 'waste_name', 'physical_description',
            'ldr', 'state_waste_codes', 'federal_waste_codes', 'dot_description',
            'handling_instruction', 'sample_procedures', 'verification_procedures',
            'ph_min', 'ph_max', 'sulfides', 'cyanide', 'free_liquids', 'flashpoint',
            'unloading_instructions', 'reactivity_codes', 'approved_date',
            'expiration_date', 'lab_num', 'voc_ppm', 'treatment_information',
            'notes_revisions', 'color', 'is_synced', 'file_mtime'
        ]

        placeholders = ', '.join(['?'] * len(cols_order))
        cols_str = ', '.join(cols_order)
        vals_tuple = tuple(data[c] for c in cols_order)

        conn.execute(f'''
            INSERT OR REPLACE INTO profile_wvi ({cols_str})
            VALUES ({placeholders})
        ''', vals_tuple)
        if commit:
            conn.commit()
        return data
    except Exception as e:
        print(f"Error parsing WVI file {file_path} for {profile_clean}: {e}")
        return dict(w_row) if w_row else None


def enrich_profile_from_wvi(conn, clean_profile, commit=True, allow_network_stat=True):
    """Enriches a profile in the 'profiles' table with WVI specs (pH, color, sulfides, cyanide, etc.)."""
    try:
        from profile_services import normalize_profile_sulfide_choice

        # Trigger on-demand sync from WVI file if not already cached / stale
        sync_profile_from_wvi_file(conn, clean_profile, commit=commit, allow_network_stat=allow_network_stat)

        p_row = conn.execute("SELECT * FROM profiles WHERE TRIM(UPPER(profile_number)) = ?", (clean_profile,)).fetchone()
        w_row = conn.execute("SELECT * FROM profile_wvi WHERE TRIM(UPPER(profile)) = ?", (clean_profile,)).fetchone()

        is_user_mod = bool(p_row['is_user_modified']) if (p_row and 'is_user_modified' in p_row.keys() and p_row['is_user_modified']) else False
        if p_row and w_row and not is_user_mod:
            updates = []
            params = []

            # 1. pH Range
            if not p_row['ph_range'] or p_row['ph_range'] == '---':
                ph_str = f"{w_row['ph_min']} - {w_row['ph_max']}".strip(" -") if (w_row['ph_min'] is not None or w_row['ph_max'] is not None) else None
                if not ph_str:
                    ph_str = parse_ph_from_any_text(
                        w_row['notes_revisions'],
                        w_row['verification_procedures'],
                        w_row['physical_description'],
                        w_row['handling_instruction']
                    )
                if ph_str:
                    updates.append("ph_range = ?")
                    params.append(ph_str)

            # 2. Color
            if not p_row['color'] or p_row['color'] == '---':
                color_str = w_row['color'] if (w_row['color'] and str(w_row['color']).strip() != 'None') else None
                if not color_str:
                    color_str = extract_color_from_text(w_row['physical_description']) or extract_color_from_text(w_row['notes_revisions'])
                if color_str:
                    updates.append("color = ?")
                    params.append(color_str)

            # 3. Physical appearance
            if not p_row['physical_appearance'] and w_row['physical_description']:
                updates.append("physical_appearance = ?")
                params.append(w_row['physical_description'])

            # 4. DOT Description
            if not p_row['dot_description'] and w_row['dot_description']:
                updates.append("dot_description = ?")
                params.append(w_row['dot_description'])

            # 5. Handling
            if not p_row['special_handling'] and w_row['handling_instruction']:
                updates.append("special_handling = ?")
                params.append(w_row['handling_instruction'])

            # 6. Flashpoint
            if not p_row['flash_point'] and w_row['flashpoint']:
                updates.append("flash_point = ?")
                params.append(w_row['flashpoint'])

            # 7. VOC percentage
            if (p_row['voc_percentage'] is None or p_row['voc_percentage'] == 0.0) and w_row['voc_ppm'] is not None:
                updates.append("voc_percentage = ?")
                params.append(w_row['voc_ppm'])

            # 8. State / Federal Waste Codes
            if not p_row['state_waste_code'] and w_row['state_waste_codes']:
                updates.append("state_waste_code = ?")
                params.append(w_row['state_waste_codes'])
            if not p_row['federal_waste_code'] and w_row['federal_waste_codes']:
                updates.append("federal_waste_code = ?")
                params.append(w_row['federal_waste_codes'])

            # 9. Treatment Recipe / Information
            if not p_row['treatment_recipe'] and w_row['treatment_information']:
                updates.append("treatment_recipe = ?")
                params.append(w_row['treatment_information'])

            # 10. Sulfide, Cyanide, Free Liquids from parsed WVI
            if w_row['filename']:
                mapped_sulf = normalize_profile_sulfide_choice(w_row['sulfides']) or 'Not Specified'
                if p_row['sulfide'] != mapped_sulf:
                    updates.append("sulfide = ?")
                    params.append(mapped_sulf)
            if w_row['cyanide'] and p_row['cyanide'] != w_row['cyanide']:
                updates.append("cyanide = ?")
                params.append(w_row['cyanide'])
            if w_row['free_liquids'] and p_row['free_liquids'] != w_row['free_liquids']:
                updates.append("free_liquids = ?")
                params.append(w_row['free_liquids'])

            if updates:
                sql = f"UPDATE profiles SET {', '.join(updates)} WHERE TRIM(UPPER(profile_number)) = ?"
                params.append(clean_profile)
                conn.execute(sql, params)
                if commit:
                    conn.commit()
    except Exception as e:
        print(f"Error enriching profile {clean_profile} from WVI: {e}")


def sync_all_wvi_files_from_folder(conn, limit=None):
    """Read-only folder pass parsing stale/missing WVI files and enriching profiles."""
    from profile_services import normalize_profile_sulfide_choice

    _ensure_profile_sync_columns(conn)
    dir_map = _get_wvi_dir_map(force_rescan=True)
    if dir_map is None:
        return {'success': False, 'error': 'WVI directory is not reachable.'}

    existing_wvi = {
        str(r['profile']).strip().upper(): dict(r)
        for r in conn.execute("SELECT profile, filename, is_synced, file_mtime, sulfides FROM profile_wvi").fetchall()
        if r['profile']
    }
    profiles_state = {
        str(r['profile_number']).strip().upper(): dict(r)
        for r in conn.execute("SELECT profile_number, sulfide, is_user_modified FROM profiles").fetchall()
        if r['profile_number']
    }

    parsed_cnt = 0
    enriched_cnt = 0
    processed_batch = 0

    for prof_key, (_, found_fn, found_mtime) in sorted(dir_map.items()):
        w_cached = existing_wvi.get(prof_key)
        needs_parse = (
            w_cached is None
            or not w_cached.get('is_synced')
            or w_cached.get('filename') != found_fn
            or w_cached.get('file_mtime') is None
            or abs(float(w_cached['file_mtime']) - float(found_mtime)) >= 1.0
        )
        p_info = profiles_state.get(prof_key)
        needs_enrich = False
        if p_info and not p_info.get('is_user_modified'):
            if needs_parse:
                needs_enrich = True
            elif w_cached and w_cached.get('filename'):
                expected_sulf = normalize_profile_sulfide_choice(w_cached.get('sulfides')) or 'Not Specified'
                if p_info.get('sulfide') != expected_sulf:
                    needs_enrich = True

        if not needs_parse and not needs_enrich:
            continue

        if needs_parse:
            sync_profile_from_wvi_file(conn, prof_key, commit=False)
            parsed_cnt += 1
        if p_info and not p_info.get('is_user_modified'):
            enrich_profile_from_wvi(conn, prof_key, commit=False)
            enriched_cnt += 1

        processed_batch += 1
        if processed_batch % 100 == 0:
            conn.commit()
        if limit and (parsed_cnt >= limit or processed_batch >= limit):
            break

    conn.commit()
    return {
        'success': True,
        'total_wvi_files': len(dir_map),
        'parsed_files': parsed_cnt,
        'enriched_profiles': enriched_cnt,
    }

def invalidate_single_wvi_cache(profile_number=None):
    """Evict cached single-profile WVI stat entry (or all entries when profile_number is None)."""
    prof_up = str(profile_number or '').strip().upper()
    with _WVI_DIR_LOCK:
        if not prof_up:
            _WVI_SINGLE_STAT_CACHE.clear()
        else:
            stale_keys = [k for k in _WVI_SINGLE_STAT_CACHE if k[1] == prof_up]
            for k in stale_keys:
                _WVI_SINGLE_STAT_CACHE.pop(k, None)


def clear_excel_cache():
    global _excel_cache, _excel_cache_path, _excel_cache_mtime, _excel_row_index, _excel_row_index_df_id
    with _excel_cache_lock:
        _excel_cache = None
        _excel_cache_path = None
        _excel_cache_mtime = None
        _excel_row_index = None
        _excel_row_index_df_id = None
    with _WVI_DIR_LOCK:
        _WVI_DIR_CACHE.clear()
        _WVI_SINGLE_STAT_CACHE.clear()
        _WVI_DIR_ONLINE_CACHE.clear()


def _is_unit_test_runtime():
    import sys as _sys
    return os.environ.get('TESTING', '').strip().lower() == 'true' or ('unittest' in _sys.modules)

def _build_excel_row_index(df):
    idx_map = {}
    if df is not None and '_NORM_PROF_' in df.columns:
        for pos, p in enumerate(df['_NORM_PROF_'].tolist()):
            if p and p not in ('NAN', 'NONE', 'NULL'):
                idx_map.setdefault(p, []).append(pos)
    return idx_map

def _find_excel_profile_matches(df, clean_profile, prof_col=None):
    if df is None:
        return df
    with _excel_cache_lock:
        idx_ref = _excel_row_index
        idx_df_id = _excel_row_index_df_id
    if idx_ref is not None and idx_df_id == id(df):
        positions = idx_ref.get(clean_profile)
        if not positions:
            return df.iloc[0:0]
        return df.iloc[positions]
    if '_NORM_PROF_' in df.columns:
        return df[df['_NORM_PROF_'] == clean_profile]
    if not prof_col:
        prof_col = next((c for c in df.columns if str(c).strip().upper() in ['PROFILE', 'PROFILE #', 'PROFILE_NUMBER', 'PROFILE NUMBER']), None)
    if not prof_col:
        return df.iloc[0:0]
    normalized_col = df[prof_col].astype(str).str.strip().str.replace(r'\.0$', '', regex=True).str.upper()
    return df[normalized_col == clean_profile]

def _read_excel_fast_openpyxl(file_bytes):
    """Fast read_only openpyxl loader (~3x faster than pd.read_excel on large .xlsx workbooks)."""
    import openpyxl
    import pandas as pd

    _PROF_HEADERS = {'PROFILE', 'PROFILE #', 'PROFILE_NUMBER', 'PROFILE NUMBER'}
    file_bytes.seek(0)
    wb = openpyxl.load_workbook(file_bytes, read_only=True, data_only=True)
    try:
        sheet_names = list(wb.sheetnames)
        if not sheet_names:
            return pd.DataFrame()

        sheet_to_use = 'Data' if 'Data' in sheet_names else None
        if sheet_to_use is None and len(sheet_names) > 1:
            for sname in sheet_names:
                ws_probe = wb[sname]
                first_row = next(ws_probe.iter_rows(min_row=1, max_row=1, values_only=True), None)
                if first_row:
                    for col in first_row:
                        if col is not None and str(col).strip().upper() in _PROF_HEADERS:
                            sheet_to_use = sname
                            break
                if sheet_to_use is not None:
                    break
        if sheet_to_use is None:
            sheet_to_use = sheet_names[0]

        ws = wb[sheet_to_use]
        header_raw = next(ws.iter_rows(min_row=1, max_row=1, values_only=True), None)
        if not header_raw:
            return pd.DataFrame()

        # Trim trailing blank ghost columns (Excel sheets often carry dozens of formatted empty columns)
        last_named_idx = -1
        for idx, h in enumerate(header_raw):
            if h is not None and str(h).strip() != '':
                last_named_idx = idx
        if last_named_idx < 0:
            return pd.DataFrame()
        header_trimmed = header_raw[:last_named_idx + 1]

        cols = []
        seen_cols = {}
        for idx, h in enumerate(header_trimmed):
            if h is None or str(h).strip() == '':
                base = f"Unnamed: {idx}"
            else:
                base = str(h)
            if base in seen_cols:
                seen_cols[base] += 1
                cols.append(f"{base}.{seen_cols[base]}")
            else:
                seen_cols[base] = 0
                cols.append(base)

        n_cols = len(cols)
        data_rows = []
        for r in ws.iter_rows(min_row=2, max_col=n_cols, values_only=True):
            if not r:
                continue
            r_len = len(r)
            if r_len == n_cols:
                if any(v is not None for v in r):
                    data_rows.append(r)
            elif r_len < n_cols:
                if any(v is not None for v in r):
                    data_rows.append(r + (None,) * (n_cols - r_len))
            else:
                trimmed = r[:n_cols]
                if any(v is not None for v in trimmed):
                    data_rows.append(trimmed)

        loaded_df = pd.DataFrame(data_rows, columns=cols)
        for col in loaded_df.columns:
            if str(col).strip().upper() in _PROF_HEADERS:
                loaded_df['_NORM_PROF_'] = (
                    loaded_df[col].astype(str).str.strip().str.replace(r'\.0$', '', regex=True).str.upper()
                )
                break
        return loaded_df
    finally:
        try:
            wb.close()
        except Exception:
            pass


def _load_excel_dataframe(excel_path):
    global _excel_cache, _excel_cache_path, _excel_cache_mtime, _excel_row_index, _excel_row_index_df_id
    import pandas as pd
    import shutil
    import io

    abs_path = os.path.abspath(excel_path) if excel_path else None
    try:
        mtime = os.path.getmtime(excel_path)
    except Exception:
        with _excel_cache_lock:
            if _excel_cache is not None and _excel_cache_path == abs_path:
                return _excel_cache
        raise

    with _excel_cache_lock:
        if _excel_cache is not None and _excel_cache_path == abs_path and _excel_cache_mtime == mtime:
            return _excel_cache

    def _read_file(target_path):
        with open(target_path, 'rb') as f:
            file_bytes = io.BytesIO(f.read())
        ext = os.path.splitext(target_path)[1].lower()
        if ext in ('.xlsx', '.xlsm', '.xltx', '.xltm'):
            try:
                return _read_excel_fast_openpyxl(file_bytes)
            except Exception:
                file_bytes.seek(0)
        with pd.ExcelFile(file_bytes, engine='openpyxl') as xl:
            sheet_to_use = 'Data' if 'Data' in xl.sheet_names else 0
            if sheet_to_use == 0 and len(xl.sheet_names) > 1:
                for sname in xl.sheet_names:
                    sample_df = pd.read_excel(xl, sheet_name=sname, nrows=5)
                    for col in sample_df.columns:
                        if str(col).strip().upper() in ['PROFILE', 'PROFILE #', 'PROFILE_NUMBER', 'PROFILE NUMBER']:
                            sheet_to_use = sname
                            break
                    if sheet_to_use != 0:
                        break
            loaded_df = pd.read_excel(xl, sheet_name=sheet_to_use)
            for col in loaded_df.columns:
                if str(col).strip().upper() in ['PROFILE', 'PROFILE #', 'PROFILE_NUMBER', 'PROFILE NUMBER']:
                    loaded_df['_NORM_PROF_'] = loaded_df[col].astype(str).str.strip().str.replace(r'\.0$', '', regex=True).str.upper()
                    break
            return loaded_df

    # Single-flight lock so concurrent requests never parse the large Excel workbook simultaneously
    with _excel_load_lock:
        try:
            mtime = os.path.getmtime(excel_path)
        except Exception:
            with _excel_cache_lock:
                if _excel_cache is not None and _excel_cache_path == abs_path:
                    return _excel_cache
            raise

        with _excel_cache_lock:
            if _excel_cache is not None and _excel_cache_path == abs_path and _excel_cache_mtime == mtime:
                return _excel_cache

        try:
            try:
                df = _read_file(excel_path)
            except PermissionError:
                fd, temp_copy = tempfile.mkstemp(suffix=".xlsx", prefix="masterprofile_")
                os.close(fd)
                try:
                    shutil.copy2(excel_path, temp_copy)
                    df = _read_file(temp_copy)
                finally:
                    if os.path.exists(temp_copy):
                        try:
                            os.remove(temp_copy)
                        except OSError:
                            pass
            idx_map = _build_excel_row_index(df)
            with _excel_cache_lock:
                _excel_cache = df
                _excel_cache_path = abs_path
                _excel_cache_mtime = mtime
                _excel_row_index = idx_map
                _excel_row_index_df_id = id(df)
            return df
        except Exception as e:
            with _excel_cache_lock:
                if _excel_cache is not None and _excel_cache_path == abs_path:
                    return _excel_cache
            raise e


def prewarm_master_excel_cache_async(excel_path=None):
    """Trigger a single-flight background load of MASTERPROFILE.xlsx if cold or stale."""
    global _excel_prewarm_inflight
    if _is_unit_test_runtime():
        return False
    target_path = excel_path or (
        shared_state.get_master_excel_path() if hasattr(shared_state, 'get_master_excel_path') else shared_state.MASTER_EXCEL_PATH
    )
    if not target_path or not os.path.exists(target_path):
        return False
    abs_path = os.path.abspath(target_path)
    try:
        cur_mtime = os.path.getmtime(target_path)
    except OSError:
        return False

    with _excel_cache_lock:
        if _excel_cache is not None and _excel_cache_path == abs_path and _excel_cache_mtime == cur_mtime:
            return False
        if _excel_prewarm_inflight:
            return False
        _excel_prewarm_inflight = True

    def _run_prewarm():
        global _excel_prewarm_inflight
        import time as _t
        t0 = _t.perf_counter()
        try:
            df = _load_excel_dataframe(target_path)
            dt_s = _t.perf_counter() - t0
            print(f"[Perf] Pre-warmed MASTERPROFILE.xlsx ({len(df)} rows) in {dt_s:.2f}s", flush=True)
        except Exception as ex:
            print(f"[Perf] Background MASTERPROFILE.xlsx pre-warm failed: {ex}", flush=True)
        finally:
            with _excel_cache_lock:
                _excel_prewarm_inflight = False

    threading.Thread(target=_run_prewarm, name='master_excel_prewarm', daemon=True).start()
    return True


def start_master_excel_watcher(poll_interval_seconds=60.0):
    """Start a single background daemon thread that pre-warms MASTERPROFILE.xlsx on boot and reloads on mtime changes."""
    global _excel_watcher_started
    if _is_unit_test_runtime():
        return False
    with _excel_cache_lock:
        if _excel_watcher_started:
            return False
        _excel_watcher_started = True

    def _watcher_loop():
        import time as _t
        first_run = True
        while True:
            try:
                target_path = (
                    shared_state.get_master_excel_path()
                    if hasattr(shared_state, 'get_master_excel_path')
                    else shared_state.MASTER_EXCEL_PATH
                )
                if target_path and os.path.exists(target_path):
                    abs_path = os.path.abspath(target_path)
                    cur_mtime = os.path.getmtime(target_path)
                    with _excel_cache_lock:
                        needs_load = (
                            _excel_cache is None
                            or _excel_cache_path != abs_path
                            or _excel_cache_mtime != cur_mtime
                        )
                    if needs_load:
                        t0 = _t.perf_counter()
                        df = _load_excel_dataframe(target_path)
                        dt_s = _t.perf_counter() - t0
                        verb = "Pre-warmed" if first_run else "Reloaded updated"
                        print(f"[Perf] {verb} MASTERPROFILE.xlsx ({len(df)} rows) in {dt_s:.2f}s", flush=True)
            except Exception as ex:
                print(f"[Perf] MASTERPROFILE.xlsx watcher check skipped: {ex}", flush=True)
            first_run = False
            _t.sleep(poll_interval_seconds)

    threading.Thread(target=_watcher_loop, name='master_excel_watcher', daemon=True).start()
    return True

PENDING_LAS_WA_STATUSES = ('Approved (Pending LAS)', 'Approved - Pending LAS', 'Pending LAS')
WA_ACTIVE_STATUS_SET = {'Approved', 'Approved (Active)', 'Recertified', 'Complete', 'Released', 'ACTIVE'}
WA_UNDER_REVIEW_STATUS_SET = {'Under Review', 'UNDER REVIEW', 'In Review'}
WA_HOLD_STATUS_SET = {'Needs Review', 'Expired', 'INACTIVE', 'Rejected'}


def normalize_profile_code(profile_number):
    clean_profile = str(profile_number or '').strip().upper()
    if clean_profile.endswith('.0') and clean_profile[:-2].isdigit():
        clean_profile = clean_profile[:-2]
    return clean_profile


def parse_timestamp_epoch(val):
    """Parse a Unix epoch float, datetime, or SQLite/ISO timestamp string into UTC epoch seconds."""
    if val is None or val == '':
        return None
    if isinstance(val, (int, float)):
        return float(val) if val > 0 else None
    from datetime import datetime, timezone
    if isinstance(val, datetime):
        dt = val if val.tzinfo else val.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    raw = str(val).strip()
    if not raw or raw.lower() in ('none', 'null', 'nan', 'nat'):
        return None
    try:
        num = float(raw)
        return num if num > 0 else None
    except ValueError:
        pass
    for fmt in ('%Y-%m-%d %H:%M:%S.%f', '%Y-%m-%d %H:%M:%S'):
        try:
            dt = datetime.strptime(raw, fmt).replace(tzinfo=timezone.utc)
            return dt.timestamp()
        except ValueError:
            pass
    try:
        dt = datetime.fromisoformat(raw.replace('Z', '+00:00'))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


def format_utc_datetime(epoch_ts):
    """Format a UTC Unix epoch timestamp as SQLite DATETIME string ('YYYY-MM-DD HH:MM:SS')."""
    if epoch_ts is None:
        return None
    from datetime import datetime, timezone
    return datetime.fromtimestamp(float(epoch_ts), tz=timezone.utc).strftime('%Y-%m-%d %H:%M:%S')


def normalize_excel_status(raw_val):
    """Normalize an Excel STATUS cell into canonical profile status string."""
    if raw_val is None:
        return 'ACTIVE'
    s = str(raw_val).strip()
    if not s or s.lower() in ('nan', 'none', '<na>', 'null'):
        return 'ACTIVE'
    su = s.upper()
    if su in ('A', 'ACTIVE', 'ACT'):
        return 'ACTIVE'
    if su in ('E', 'EXP', 'EXPIRED', 'INACTIVE', 'INACT'):
        return 'EXPIRED'
    return su


def normalize_excel_exp_date(val_exp):
    """Normalize an Excel EXP DATE cell into 'YYYY-MM-DD', literal non-date text (e.g. 'NONE'), or 'No Date'."""
    if val_exp is None:
        return 'No Date'
    import pandas as pd
    if pd.isna(val_exp):
        return 'No Date'
    s = str(val_exp).strip()
    if not s or s.lower() in ('', 'nan', 'none', 'nat', '<na>', 'null'):
        return 'No Date'
    try:
        dt_parsed = pd.to_datetime(val_exp, errors='coerce')
        if pd.notna(dt_parsed):
            return dt_parsed.strftime('%Y-%m-%d')
    except Exception:
        pass
    return s


def _is_exp_date_past(exp_date):
    if not exp_date or str(exp_date).strip() == 'No Date':
        return False
    import pandas as pd
    from datetime import datetime
    try:
        dt = pd.to_datetime(exp_date, errors='coerce')
        return bool(pd.notna(dt) and dt.date() < datetime.now().date())
    except Exception:
        return False


def select_excel_profile_row(matching_df, columns):
    """Pick a deterministic row when MASTERPROFILE.xlsx contains duplicate entries for a profile."""
    if len(matching_df) > 1 and 'STATUS' in columns:
        active_matches = matching_df[
            matching_df['STATUS'].astype(str).str.strip().str.upper().isin(['A', 'ACTIVE'])
        ]
        if not active_matches.empty:
            return active_matches.iloc[-1]
    return matching_df.iloc[-1]


def parse_excel_profile_row(row_data, col_map, clean_profile):
    """Extract normalized profile fields from a MASTERPROFILE.xlsx row."""
    import pandas as pd

    def get_col_val(candidate_keys, default=''):
        for key in candidate_keys:
            k_upper = key.strip().upper()
            if k_upper in col_map:
                val = row_data.get(col_map[k_upper])
                if pd.notna(val):
                    s_val = str(val).strip()
                    if s_val not in ['', 'nan', 'None', 'NAN', 'NULL', '<NA>']:
                        return val
        return default

    generator = str(get_col_val(['GENERATOR', 'GENERATOR NAME', 'GENERATOR_NAME', 'GEN NAME', 'GEN'])).strip()
    excel_status_raw = normalize_excel_status(
        get_col_val(['STATUS', 'PROFILE STATUS', 'PROFILE_STATUS', 'ACTIVE/INACTIVE', 'STATE'], 'ACTIVE')
    )
    val_exp = get_col_val(['EXP DATE', 'EXP_DATE', 'EXPIRATION DATE', 'EXPIRATION_DATE', 'EXPIRES', 'EXPIRE DATE'], None)
    excel_exp_date = normalize_excel_exp_date(val_exp)
    excel_effective_status = 'EXPIRED' if _is_exp_date_past(excel_exp_date) else excel_status_raw

    waste_name = str(get_col_val(['WASTE NAME', 'WASTE_NAME', 'WASTE DESCRIPTION', 'WASTE_DESCRIPTION', 'DESCRIPTION', 'COMMON NAME'])).strip()
    win_code = str(get_col_val(['WIN CODE', 'WIN_CODE', 'WIN', 'ROUTING CODE', 'ROUTING_CODE', 'DISPOSAL CODE'])).strip()
    is_cnia = ('CNIA' in win_code.upper()) or ('CNIA' in clean_profile)

    voc_val = get_col_val(['VOC #', 'VOC', 'VOC %', 'VOC_PERCENTAGE', 'VOC PERCENTAGE', 'VOC LEVEL', 'VOC_LEVEL', 'VOC PPM'], None)
    voc_percentage = 0.0
    if voc_val is not None:
        voc_str = str(voc_val).strip()
        if voc_str.upper() in ['NONE', 'N/A', 'NA', '0', '0.0']:
            voc_percentage = 0.0
        elif voc_str.upper() in ['TBD', '?', 'NAN']:
            voc_percentage = 0.0 if is_cnia else None
        else:
            voc_match = re.search(r'(\d+\.?\d*)', voc_str)
            if voc_match:
                try:
                    voc_percentage = float(voc_match.group(1))
                except Exception:
                    voc_percentage = 0.0
            else:
                voc_percentage = 0.0

    lab_number = str(get_col_val(['LAB #', 'LAB NUMBER', 'LAB_NUMBER', 'LAB NO', 'CP1', 'LAB'])).strip()
    if lab_number.lower() in ['nan', 'none']:
        lab_number = ''
    haz = str(get_col_val(['HAZ', 'HAZARDOUS', 'HAZ / NON-HAZ', 'HAZ/NON-HAZ'])).strip()
    rcra = str(get_col_val(['RCRA', 'RCRA / NON-RCRA', 'RCRA/NON-RCRA'])).strip()
    comments = str(get_col_val(['COMMENTS', 'SPECIAL INSTRUCTIONS', 'NOTES', 'HANDLING', 'SPECIAL_HANDLING'])).strip()
    epa_id = str(get_col_val(['EPA ID', 'EPA_ID', 'EPA NUMBER', 'EPA NO', 'EPA'])).strip()

    c_upper = str(comments or '').upper()
    w_upper = str(win_code or '').strip().upper()
    if 'SIP' in c_upper or 'TREA' in c_upper:
        container_type = 'Containerized'
    elif w_upper in ['CNOS', 'CBPS']:
        container_type = 'Bulk Liquid'
    else:
        container_type = 'Bulk Solid'

    return {
        'generator': generator,
        'excel_status_raw': excel_status_raw,
        'excel_exp_date': excel_exp_date,
        'excel_effective_status': excel_effective_status,
        'waste_name': waste_name,
        'win_code': win_code,
        'voc_percentage': voc_percentage,
        'lab_number': lab_number,
        'haz': haz,
        'rcra': rcra,
        'comments': comments,
        'epa_id': epa_id,
        'container_type': container_type,
    }


def get_excel_baseline_snapshot(profile_number, excel_path=None, allow_blocking_load=True):
    """Return (excel_mtime, excel_status_raw, excel_exp_date) for a profile at save time.

    Used by Hub write endpoints so later saves to OTHER rows in MASTERPROFILE.xlsx
    do not falsely overwrite a Hub edit as long as this profile's row in Excel is unchanged.
    When allow_blocking_load=False (e.g., interactive Approval/Save clicks), never blocks the
    HTTP request to parse a large Excel file on disk: uses warm or slightly stale in-memory cache
    and kicks off a background pre-warm if stale/cold.
    """
    import time
    clean_profile = normalize_profile_code(profile_number)
    excel_path = excel_path or (shared_state.get_master_excel_path() if hasattr(shared_state, 'get_master_excel_path') else shared_state.MASTER_EXCEL_PATH)
    abs_path = os.path.abspath(excel_path) if excel_path else None
    excel_mtime = None
    try:
        if excel_path and os.path.exists(excel_path):
            excel_mtime = os.path.getmtime(excel_path)
    except Exception:
        excel_mtime = None

    if not excel_mtime or not clean_profile:
        return (excel_mtime or time.time(), None, None)

    def _extract_from_df(df_obj):
        matching = _find_excel_profile_matches(df_obj, clean_profile)
        if matching.empty:
            return (excel_mtime, '__MISSING__', '__MISSING__')
        row_data = select_excel_profile_row(matching, df_obj.columns)
        col_map = {str(c).strip().upper(): c for c in df_obj.columns}
        fields = parse_excel_profile_row(row_data, col_map, clean_profile)
        return (excel_mtime, fields['excel_status_raw'], fields['excel_exp_date'])

    try:
        cached_df = None
        cached_is_fresh = False
        with _excel_cache_lock:
            if _excel_cache is not None and _excel_cache_path == abs_path:
                cached_df = _excel_cache
                cached_is_fresh = (_excel_cache_mtime == excel_mtime)

        if cached_df is not None and cached_is_fresh:
            return _extract_from_df(cached_df)

        if not allow_blocking_load and not _is_unit_test_runtime():
            try:
                file_size = os.path.getsize(excel_path)
            except OSError:
                file_size = 0
            if file_size >= 262144:
                prewarm_master_excel_cache_async(excel_path)
                if cached_df is not None:
                    return _extract_from_df(cached_df)
                return (excel_mtime, None, None)

        df = _load_excel_dataframe(excel_path)
        return _extract_from_df(df)
    except Exception:
        return (excel_mtime, None, None)


def _map_wa_override_status(wa_status):
    if wa_status in PENDING_LAS_WA_STATUSES:
        return 'S'
    if wa_status in WA_ACTIVE_STATUS_SET:
        return 'ACTIVE'
    if wa_status in WA_UNDER_REVIEW_STATUS_SET:
        return 'UNDER REVIEW'
    if wa_status in WA_HOLD_STATUS_SET:
        return 'EXPIRED' if wa_status == 'Expired' else 'INACTIVE'
    return None


def resolve_profile_sync_state(existing_row, excel_fields, excel_mtime, wa_override=None, force_overwrite_user=False):
    """Resolve authoritative profile values across Hub edits, WA log, and MASTERPROFILE.xlsx.

    Protects Hub edits (is_user_modified=1) unless either force_overwrite_user=True OR
    MASTERPROFILE.xlsx has a newer modification timestamp than the Hub edit AND this
    specific profile row's STATUS or EXP DATE in Excel actually changed since baseline.
    """
    row_dict = dict(existing_row) if existing_row else None
    wa_dict = dict(wa_override) if wa_override else None

    xl_status_raw = excel_fields['excel_status_raw']
    xl_exp = excel_fields['excel_exp_date']
    xl_eff_status = excel_fields['excel_effective_status']

    generator = excel_fields['generator']
    waste_name = excel_fields['waste_name']
    win_code = excel_fields['win_code']
    voc_percentage = excel_fields['voc_percentage']
    lab_number = excel_fields['lab_number']
    haz = excel_fields['haz']
    rcra = excel_fields['rcra']
    comments = excel_fields['comments']
    epa_id = excel_fields['epa_id']
    container_type = excel_fields['container_type']
    status_val = xl_eff_status
    exp_date = xl_exp
    promote_pending_las = False

    def _apply_wa(curr_status, curr_exp, curr_lab, allow_cp1=True):
        if not wa_dict:
            return curr_status, curr_exp, curr_lab
        mapped = _map_wa_override_status(wa_dict.get('status'))
        if mapped:
            curr_status = mapped
        wa_exp = str(wa_dict.get('expiration_date') or '').strip()
        if wa_exp and wa_exp.lower() not in ('no date', 'none', 'null', 'nan'):
            curr_exp = wa_exp
        wa_cp1 = str(wa_dict.get('cp1_lab_number') or '').strip()
        if allow_cp1 and wa_cp1 and not (row_dict and row_dict.get('lab_number') and str(row_dict.get('lab_number')).strip()):
            curr_lab = wa_cp1
        return curr_status, curr_exp, curr_lab

    # Preserve non-empty DB lab_number if Excel LAB # is blank
    if row_dict and row_dict.get('lab_number') and str(row_dict.get('lab_number')).strip() and not lab_number:
        lab_number = str(row_dict['lab_number']).strip()

    # Case 1: Brand new profile OR explicit manual force sync from Master Excel
    if not row_dict or force_overwrite_user:
        if row_dict and row_dict.get('status') and str(row_dict['status']).strip() and str(status_val or '').strip().lower() in ('', 'nan', 'none'):
            status_val = str(row_dict['status']).strip()
        if force_overwrite_user and wa_dict and status_val == 'ACTIVE' and wa_dict.get('status') in PENDING_LAS_WA_STATUSES:
            promote_pending_las = True
        elif wa_dict:
            wa_cp1 = str(wa_dict.get('cp1_lab_number') or '').strip()
            status_val, exp_date, lab_number = _apply_wa(status_val, exp_date, lab_number, allow_cp1=not force_overwrite_user)
            if wa_cp1 and not force_overwrite_user and not (row_dict and row_dict.get('lab_number') and str(row_dict.get('lab_number')).strip()):
                lab_number = wa_cp1
        return {
            'generator': generator,
            'status_val': status_val,
            'exp_date': exp_date,
            'waste_name': waste_name,
            'voc_percentage': voc_percentage,
            'win_code': win_code,
            'epa_id': epa_id,
            'lab_number': lab_number,
            'haz': haz,
            'rcra': rcra,
            'comments': comments,
            'container_type': container_type,
            'next_is_user_modified': 0,
            'next_last_modified_date': None,
            'next_last_modified_epoch': None,
            'next_excel_status': xl_status_raw,
            'next_excel_exp_date': xl_exp,
            'promote_pending_las': promote_pending_las,
            'action': 'force_excel' if row_dict else 'insert',
        }

    # Case 2: Existing profile without forced overwrite
    is_user_mod = bool(row_dict.get('is_user_modified'))
    wa_cp1 = str(wa_dict.get('cp1_lab_number') or '').strip() if wa_dict else ''

    if not is_user_mod:
        # Excel-mirrored profile (active WA holds still override Excel)
        if not lab_number and wa_cp1:
            lab_number = wa_cp1
        if wa_dict:
            status_val, exp_date, lab_number = _apply_wa(status_val, exp_date, lab_number, allow_cp1=True)
        return {
            'generator': generator,
            'status_val': status_val,
            'exp_date': exp_date,
            'waste_name': waste_name,
            'voc_percentage': voc_percentage,
            'win_code': win_code,
            'epa_id': epa_id,
            'lab_number': lab_number,
            'haz': haz,
            'rcra': rcra,
            'comments': comments,
            'container_type': container_type,
            'next_is_user_modified': 0,
            'next_last_modified_date': row_dict.get('last_modified_date'),
            'next_last_modified_epoch': row_dict.get('last_modified_epoch'),
            'next_excel_status': xl_status_raw,
            'next_excel_exp_date': xl_exp,
            'promote_pending_las': False,
            'action': 'update_from_excel',
        }

    # Case 3: Hub-modified profile (is_user_modified = 1)
    # Protect all Hub-customized metadata (backfill only empty Hub fields)
    row_gen = str(row_dict.get('generator') or '').strip()
    if row_gen and row_gen.lower() != 'none':
        generator = row_dict['generator']
    if row_dict.get('waste_description') and str(row_dict['waste_description']).strip():
        waste_name = row_dict['waste_description']
    if row_dict.get('win_code') and str(row_dict['win_code']).strip():
        win_code = row_dict['win_code']
    if row_dict.get('voc_percentage') is not None and str(row_dict['voc_percentage']).strip() != '':
        voc_percentage = row_dict['voc_percentage']
    if row_dict.get('epa_id') and str(row_dict['epa_id']).strip():
        epa_id = row_dict['epa_id']
    if row_dict.get('lab_number') and str(row_dict['lab_number']).strip():
        lab_number = str(row_dict['lab_number']).strip()
    elif wa_cp1:
        lab_number = wa_cp1
    if row_dict.get('haz') and str(row_dict['haz']).strip():
        haz = row_dict['haz']
    if row_dict.get('rcra') and str(row_dict['rcra']).strip():
        rcra = row_dict['rcra']
    if row_dict.get('comments') and str(row_dict['comments']).strip():
        comments = row_dict['comments']
    if row_dict.get('shipping_container_type') and str(row_dict['shipping_container_type']).strip():
        container_type = row_dict['shipping_container_type']

    hub_ts = parse_timestamp_epoch(row_dict.get('last_modified_epoch') or row_dict.get('last_modified_date'))
    wa_ts = parse_timestamp_epoch(
        (wa_dict or {}).get('status_updated_epoch')
        or (wa_dict or {}).get('status_updated_at')
        or (wa_dict or {}).get('last_updated')
    )
    stored_xl_status = row_dict.get('last_excel_status')
    stored_xl_exp = row_dict.get('last_excel_exp_date')
    has_baseline = (stored_xl_status is not None or stored_xl_exp is not None)

    status_changed_in_xl = has_baseline and (xl_status_raw != (stored_xl_status or ''))
    exp_changed_in_xl = has_baseline and (xl_exp != (stored_xl_exp or ''))
    excel_row_changed = status_changed_in_xl or exp_changed_in_xl
    excel_is_newer = bool(excel_mtime is not None and hub_ts is not None and excel_mtime > hub_ts)
    apply_excel_over_hub = excel_is_newer and excel_row_changed

    row_status = str(row_dict.get('status') or '').strip()
    row_exp = row_dict.get('expiration_date') if row_dict.get('expiration_date') is not None else ''
    next_last_mod_date = row_dict.get('last_modified_date')
    next_last_mod_epoch = row_dict.get('last_modified_epoch')

    wa_beats_excel = bool(wa_dict and wa_ts is not None and excel_mtime is not None and wa_ts > excel_mtime)

    if apply_excel_over_hub and not wa_beats_excel:
        # Older manager genuinely modified THIS profile in Excel after the Hub edit
        status_val = row_status or xl_eff_status
        exp_date = xl_exp if exp_changed_in_xl else row_exp
        if status_changed_in_xl:
            status_val = xl_status_raw
        elif exp_changed_in_xl and row_status.upper() in ('', 'A', 'ACTIVE', 'EXPIRED', 'EXP', 'EXPIRED (AUTO)') and xl_status_raw == 'ACTIVE' and not _is_exp_date_past(exp_date):
            status_val = 'ACTIVE'
        if _is_exp_date_past(exp_date) and str(status_val or '').strip().upper() not in ('S', 'PENDING', 'UNDER REVIEW', 'IN REVIEW', 'NOT APPROVED', 'INACTIVE', 'REJECTED'):
            status_val = 'EXPIRED'
        next_last_mod_epoch = excel_mtime
        next_last_mod_date = format_utc_datetime(excel_mtime)
        action = 'update_from_excel'
    else:
        # Keep Hub status and Hub expiration date intact (never revert to stale Excel values)
        status_val = row_status or xl_eff_status
        exp_date = row_exp
        wa_beats_hub = bool(wa_dict and wa_ts is not None and hub_ts is not None and wa_ts > hub_ts)
        legacy_wa_override = bool(wa_dict and hub_ts is None and row_status.upper() not in ('S', 'PENDING', 'UNDER REVIEW', 'IN REVIEW', 'NOT APPROVED', 'EXPIRED'))
        if wa_beats_hub or legacy_wa_override:
            status_val, exp_date, lab_number = _apply_wa(status_val, exp_date, lab_number, allow_cp1=False)
        action = 'preserve_hub'

    return {
        'generator': generator,
        'status_val': status_val,
        'exp_date': exp_date,
        'waste_name': waste_name,
        'voc_percentage': voc_percentage,
        'win_code': win_code,
        'epa_id': epa_id,
        'lab_number': lab_number,
        'haz': haz,
        'rcra': rcra,
        'comments': comments,
        'container_type': container_type,
        'next_is_user_modified': 1,
        'next_last_modified_date': next_last_mod_date,
        'next_last_modified_epoch': next_last_mod_epoch,
        'next_excel_status': xl_status_raw,
        'next_excel_exp_date': xl_exp,
        'promote_pending_las': False,
        'action': action,
    }


def promote_pending_las_log_on_active(conn, profile_number, expiration_date=None):
    """Promote open Pending LAS WA log entries to Approved (Active) and archive them when profile becomes ACTIVE."""
    import time
    clean_profile = normalize_profile_code(profile_number)
    if not clean_profile:
        return 0
    placeholders = ','.join('?' for _ in PENDING_LAS_WA_STATUSES)
    exp_str = str(expiration_date).strip() if expiration_date is not None else ''
    exp_clean = exp_str if exp_str and exp_str.lower() not in ('none', 'no date') else None
    now_epoch = time.time()
    cur = conn.execute(
        f'''
        UPDATE waste_acceptance_log
        SET status = 'Approved',
            is_archived = 1,
            expiration_date = CASE WHEN ? IS NOT NULL THEN ? ELSE expiration_date END,
            last_updated = CURRENT_TIMESTAMP,
            status_updated_at = CURRENT_TIMESTAMP,
            status_updated_epoch = ?
        WHERE TRIM(UPPER(profile_number)) = ?
          AND COALESCE(is_archived, 0) = 0
          AND status IN ({placeholders})
        ''',
        (exp_clean, exp_clean, now_epoch, clean_profile, *PENDING_LAS_WA_STATUSES),
    )
    return cur.rowcount


def ensure_profile_exists(conn, profile_number, excel_path=None, force_refresh=False, commit=True, force_overwrite_user=False, sync_wvi=True, allow_network_stat=True):
    if not profile_number or not str(profile_number).strip():
        return None
        
    clean_profile = normalize_profile_code(profile_number)
    if force_refresh:
        invalidate_single_wvi_cache(clean_profile)
    excel_path = excel_path or (shared_state.get_master_excel_path() if hasattr(shared_state, 'get_master_excel_path') else shared_state.MASTER_EXCEL_PATH)
    
    row = conn.execute(
        'SELECT * FROM profiles WHERE TRIM(UPPER(profile_number)) = ? '
        'ORDER BY COALESCE(is_user_modified, 0) DESC, rowid DESC LIMIT 1',
        (clean_profile,)
    ).fetchone()
    is_user_modified = bool(row['is_user_modified']) if (row and 'is_user_modified' in row.keys() and row['is_user_modified']) else False
    
    excel_mtime = None
    try:
        if os.path.exists(excel_path):
            excel_mtime = os.path.getmtime(excel_path)
    except Exception:
        pass
        
    last_mtime = None
    if row:
        try:
            last_mtime = row['last_synced_mtime']
        except (TypeError, IndexError, KeyError):
            pass

    if not force_refresh and row and last_mtime and excel_mtime and last_mtime == excel_mtime:
        if sync_wvi:
            enrich_profile_from_wvi(conn, clean_profile, commit=commit, allow_network_stat=allow_network_stat)
        return conn.execute(
            'SELECT * FROM profiles WHERE TRIM(UPPER(profile_number)) = ? '
            'ORDER BY COALESCE(is_user_modified, 0) DESC, rowid DESC LIMIT 1',
            (clean_profile,)
        ).fetchone()

    try:
        if not os.path.exists(excel_path):
            if sync_wvi:
                enrich_profile_from_wvi(conn, clean_profile, commit=commit, allow_network_stat=allow_network_stat)
            return row

        df = _load_excel_dataframe(excel_path)
        
        prof_col = None
        for col in df.columns:
            if str(col).strip().upper() in ['PROFILE', 'PROFILE #', 'PROFILE_NUMBER', 'PROFILE NUMBER']:
                prof_col = col
                break
                
        if not prof_col:
            if sync_wvi:
                enrich_profile_from_wvi(conn, clean_profile, commit=commit, allow_network_stat=allow_network_stat)
            return row
            
        matching = _find_excel_profile_matches(df, clean_profile, prof_col=prof_col)
        if matching.empty:
            raise ValueError(f"Profile {clean_profile} not found in Excel")
            
        row_data = select_excel_profile_row(matching, df.columns)
        col_map = {str(c).strip().upper(): c for c in df.columns}
        excel_fields = parse_excel_profile_row(row_data, col_map, clean_profile)

        wa_override = conn.execute('''
            SELECT id, expiration_date, status, cp1_lab_number, last_updated, status_updated_at, status_updated_epoch
            FROM waste_acceptance_log 
            WHERE TRIM(UPPER(profile_number)) = ? AND COALESCE(is_archived, 0) = 0
            ORDER BY id DESC LIMIT 1
        ''', (clean_profile,)).fetchone()

        resolved = resolve_profile_sync_state(
            row,
            excel_fields,
            excel_mtime,
            wa_override=wa_override,
            force_overwrite_user=force_overwrite_user,
        )
        if resolved['promote_pending_las']:
            promote_pending_las_log_on_active(conn, clean_profile, expiration_date=resolved['exp_date'])

        if row:
            conn.execute('''
                UPDATE profiles 
                SET generator = ?, status = ?, expiration_date = ?, 
                    waste_description = ?, voc_percentage = ?, win_code = ?,
                    last_synced_mtime = ?, epa_id = ?, lab_number = ?, haz = ?, rcra = ?, comments = ?,
                    shipping_container_type = ?, is_user_modified = ?,
                    last_modified_date = ?, last_modified_epoch = ?,
                    last_excel_status = ?, last_excel_exp_date = ?
                WHERE TRIM(UPPER(profile_number)) = ?
            ''', (
                resolved['generator'], resolved['status_val'], resolved['exp_date'],
                resolved['waste_name'], resolved['voc_percentage'], resolved['win_code'],
                excel_mtime, resolved['epa_id'], resolved['lab_number'], resolved['haz'],
                resolved['rcra'], resolved['comments'], resolved['container_type'],
                resolved['next_is_user_modified'], resolved['next_last_modified_date'],
                resolved['next_last_modified_epoch'], resolved['next_excel_status'],
                resolved['next_excel_exp_date'], clean_profile
            ))
        else:
            conn.execute('''
                INSERT INTO profiles (
                    profile_number, generator, status, expiration_date, 
                    waste_description, voc_percentage, win_code, last_synced_mtime, epa_id,
                    lab_number, haz, rcra, comments, shipping_container_type, is_user_modified,
                    last_excel_status, last_excel_exp_date
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
            ''', (
                clean_profile, resolved['generator'], resolved['status_val'], resolved['exp_date'],
                resolved['waste_name'], resolved['voc_percentage'], resolved['win_code'], excel_mtime,
                resolved['epa_id'], resolved['lab_number'], resolved['haz'], resolved['rcra'],
                resolved['comments'], resolved['container_type'],
                resolved['next_excel_status'], resolved['next_excel_exp_date']
            ))
            
        if commit:
            conn.commit()
        if sync_wvi:
            enrich_profile_from_wvi(conn, clean_profile, commit=commit, allow_network_stat=allow_network_stat)
        
        return conn.execute(
            'SELECT * FROM profiles WHERE TRIM(UPPER(profile_number)) = ? '
            'ORDER BY COALESCE(is_user_modified, 0) DESC, rowid DESC LIMIT 1',
            (clean_profile,)
        ).fetchone()

    except Exception as e:
        print(f"Profile {clean_profile} not found in master Excel or error occurred: {e}")
        if row and is_user_modified:
            return row
        try:
            wvi = conn.execute("SELECT * FROM profile_wvi WHERE TRIM(UPPER(profile)) = ?", (clean_profile,)).fetchone()
            if wvi and wvi['filename'] and not (row and is_user_modified):
                ph_str = f"{wvi['ph_min']} - {wvi['ph_max']}".strip(" -") if (wvi['ph_min'] is not None or wvi['ph_max'] is not None) else None
                if not ph_str:
                    ph_str = parse_ph_from_any_text(
                        wvi['notes_revisions'],
                        wvi['verification_procedures'],
                        wvi['physical_description'],
                        wvi['handling_instruction']
                    )
                color_str = wvi['color'] if (wvi['color'] and str(wvi['color']).strip() != 'None') else extract_color_from_text(wvi['physical_description'])
                import time
                now_ts = time.time()
                existing_prof = conn.execute(
                    "SELECT rowid, status FROM profiles WHERE TRIM(UPPER(profile_number)) = ? "
                    "ORDER BY COALESCE(is_user_modified, 0) DESC, rowid DESC LIMIT 1",
                    (clean_profile,),
                ).fetchone()
                from profile_services import normalize_profile_sulfide_choice
                wvi_sulf_norm = (
                    (normalize_profile_sulfide_choice(wvi['sulfides']) or 'Not Specified')
                    if wvi['filename'] else wvi['sulfides']
                )
                if existing_prof:
                    # Preserve existing columns (e.g., win_code, est_tons_per_load, special_instructions, status)
                    eff_status = existing_prof['status'] if (existing_prof['status'] and str(existing_prof['status']).strip().upper() != 'NOT FOUND') else 'ACTIVE'
                    conn.execute('''
                        UPDATE profiles SET
                            generator = COALESCE(NULLIF(?, ''), generator),
                            status = ?,
                            expiration_date = COALESCE(NULLIF(?, ''), expiration_date),
                            waste_description = COALESCE(NULLIF(?, ''), waste_description),
                            voc_percentage = COALESCE(?, voc_percentage),
                            ph_range = COALESCE(NULLIF(?, ''), ph_range),
                            physical_appearance = COALESCE(NULLIF(?, ''), physical_appearance),
                            flash_point = COALESCE(NULLIF(?, ''), flash_point),
                            special_handling = COALESCE(NULLIF(?, ''), special_handling),
                            state_waste_code = COALESCE(NULLIF(?, ''), state_waste_code),
                            federal_waste_code = COALESCE(NULLIF(?, ''), federal_waste_code),
                            dot_description = COALESCE(NULLIF(?, ''), dot_description),
                            color = COALESCE(NULLIF(?, ''), color),
                            treatment_recipe = COALESCE(NULLIF(?, ''), treatment_recipe),
                            lab_number = COALESCE(NULLIF(?, ''), lab_number),
                            ldr_required = COALESCE(NULLIF(?, ''), ldr_required),
                            sulfide = COALESCE(NULLIF(?, ''), sulfide),
                            cyanide = COALESCE(NULLIF(?, ''), cyanide),
                            free_liquids = COALESCE(NULLIF(?, ''), free_liquids),
                            last_synced_mtime = ?
                        WHERE rowid = ?
                    ''', (
                        wvi['generator_name'], eff_status, wvi['expiration_date'], wvi['waste_name'],
                        wvi['voc_ppm'], ph_str, wvi['physical_description'], wvi['flashpoint'], wvi['handling_instruction'],
                        wvi['state_waste_codes'], wvi['federal_waste_codes'], wvi['dot_description'], color_str, wvi['treatment_information'],
                        wvi['lab_num'], wvi['ldr'], wvi_sulf_norm, wvi['cyanide'], wvi['free_liquids'], now_ts, existing_prof['rowid']
                    ))
                else:
                    conn.execute('''
                        INSERT INTO profiles (
                            profile_number, generator, status, expiration_date, waste_description,
                            voc_percentage, ph_range, physical_appearance, flash_point, special_handling,
                            state_waste_code, federal_waste_code, dot_description, color, treatment_recipe,
                            lab_number, ldr_required, sulfide, cyanide, free_liquids, last_synced_mtime
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ''', (
                        clean_profile, wvi['generator_name'], 'ACTIVE', wvi['expiration_date'], wvi['waste_name'],
                        wvi['voc_ppm'], ph_str, wvi['physical_description'], wvi['flashpoint'], wvi['handling_instruction'],
                        wvi['state_waste_codes'], wvi['federal_waste_codes'], wvi['dot_description'], color_str, wvi['treatment_information'],
                        wvi['lab_num'], wvi['ldr'], wvi_sulf_norm, wvi['cyanide'], wvi['free_liquids'], now_ts
                    ))
                if commit:
                    conn.commit()
                return conn.execute('SELECT * FROM profiles WHERE TRIM(UPPER(profile_number)) = ?', (clean_profile,)).fetchone()
        except Exception as wvi_e:
            print(f"Error querying profile_wvi for {clean_profile}: {wvi_e}")
        return row if (row and row['status'] != 'NOT FOUND' and 'HISTORIC' not in str(row['generator'] or '').upper()) else None

def auto_sanitize_expired_profiles(conn=None):
    """
    Automated Priority Task: Enforces EXPIRED status on active database profiles whose expiration_date has passed.
    Never overwrites REJECTED, INACTIVE, NOT APPROVED, S, PENDING, or NEEDS REVIEW statuses.
    """
    from datetime import datetime
    
    close_at_end = False
    if conn is None:
        conn = get_db_connection()
        close_at_end = True
        
    try:
        conn.row_factory = sqlite3.Row
        today_date = datetime.now().date()
        today_iso = today_date.isoformat()

        # 1. Fast SQL update for standard ISO YYYY-MM-DD dates on active statuses only
        cur_iso = conn.execute("""
            UPDATE profiles
            SET status = 'EXPIRED'
            WHERE TRIM(UPPER(COALESCE(status, ''))) IN ('A', 'ACTIVE', 'APPROVED', 'RECERTIFIED', 'RELEASED', 'COMPLETE')
              AND expiration_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
              AND expiration_date < ?
        """, (today_iso,))
        updated_count = cur_iso.rowcount if cur_iso.rowcount and cur_iso.rowcount > 0 else 0

        # 2. Parse only non-ISO date strings remaining on active profiles
        rows = conn.execute("""
            SELECT rowid, expiration_date FROM profiles
            WHERE TRIM(UPPER(COALESCE(status, ''))) IN ('A', 'ACTIVE', 'APPROVED', 'RECERTIFIED', 'RELEASED', 'COMPLETE')
              AND expiration_date IS NOT NULL
              AND TRIM(expiration_date) != ''
              AND LOWER(TRIM(expiration_date)) NOT IN ('no date', 'none', 'null', 'nan')
              AND expiration_date NOT GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
        """).fetchall()
        
        expired_rowids = []
        if rows:
            import pandas as pd
            for r in rows:
                exp_str = str(r['expiration_date']).strip()
                try:
                    dt = pd.to_datetime(exp_str, errors='coerce')
                    if pd.notna(dt) and dt.date() < today_date:
                        expired_rowids.append(r['rowid'])
                except Exception:
                    pass

        if expired_rowids:
            batch_size = 500
            for i in range(0, len(expired_rowids), batch_size):
                batch = expired_rowids[i:i+batch_size]
                placeholders = ','.join(['?'] * len(batch))
                conn.execute(f"UPDATE profiles SET status = 'EXPIRED' WHERE rowid IN ({placeholders})", batch)
            updated_count += len(expired_rowids)

        if updated_count:
            conn.commit()
            print(f"Auto-sanitized {updated_count} expired profiles in database.")
    except Exception as e:
        print(f"Error during auto_sanitize_expired_profiles: {e}")
    finally:
        if close_at_end:
            conn.close()

def get_live_database_path():
    r"""
    Resolves the active live production database path across known environments.
    Checks:
    1. C:\Users\Public\Truck_Log_App\database.db (primary multi-user workstation path)
    2. I:\Buttonwillow\LAB\Operations App\database.db (hot network backup path)
    3. %LOCALAPPDATA%\Truck_Log_App\database.db (legacy local installation path)
    4. Local APP_DIR\database.db (if it has substantive data > 500KB)
    """
    candidates = [
        r"C:\Users\Public\Truck_Log_App\database.db",
        r"I:\Buttonwillow\LAB\Operations App\database.db",
        os.path.join(os.environ.get('LOCALAPPDATA', ''), 'Truck_Log_App', 'database.db'),
    ]
    app_db = os.path.join(shared_state.APP_DIR, 'database.db')
    if app_db not in candidates:
        candidates.append(app_db)

    for p in candidates:
        if p and os.path.exists(p):
            try:
                if os.path.getsize(p) > 500000:
                    return os.path.abspath(p)
            except Exception:
                pass
    return None

def pull_live_database_snapshot(target_db_path=None, force=False):
    """
    Safely copies a fresh snapshot of the live production database to a test database target.
    Guarantees production safety:
    - Never overwrites the live production database with itself.
    - Runs upgrade_db() on the target database after copy.
    - Verifies record counts in target database.
    """
    import shutil
    
    target = os.path.abspath(target_db_path or shared_state.DB_PATH)
    live_path = get_live_database_path()
    
    if not live_path:
        return False, "No live production database source could be found."
        
    if os.path.abspath(live_path) == target:
        return False, f"Target database is identical to the live production database ({live_path}). Aborting for safety."
        
    # Check if target already has data and force is False
    if not force and os.path.exists(target):
        try:
            conn = sqlite3.connect(target)
            p_cnt = conn.execute("SELECT count(*) FROM profiles").fetchone()[0]
            t_cnt = conn.execute("SELECT count(*) FROM truck_logs").fetchone()[0]
            conn.close()
            if p_cnt > 0 or t_cnt > 0:
                return False, f"Target database already contains {p_cnt:,} profiles and {t_cnt:,} truck logs. Pass force=True to refresh."
        except Exception:
            pass

    try:
        os.makedirs(os.path.dirname(target), exist_ok=True)
        
        # Clean up any detached target WAL/SHM files
        for ext in ['-wal', '-shm']:
            wal_file = target + ext
            if os.path.exists(wal_file):
                try:
                    os.remove(wal_file)
                except Exception:
                    pass
        
        # Use native SQLite online backup: thread-safe, WAL-aware, read-only on production
        src_conn = sqlite3.connect(f"file:{live_path}?mode=ro", uri=True)
        dst_conn = sqlite3.connect(target)
        src_conn.backup(dst_conn)
        dst_conn.close()
        src_conn.close()
        
        # Flush all per-DB WAL & DDL schema initialization caches (in-place backup preserves Windows inode/ctime)
        clear_db_connection_caches(target)

        try:
            import shared_state as _ss
            from migrations import upgrade_db
            prev_db = _ss.DB_PATH
            try:
                _ss.DB_PATH = target
                upgrade_db(force=True)
            finally:
                _ss.DB_PATH = prev_db
        except Exception as up_err:
            print(f"[TEST DB PULL] Warning during upgrade_db: {up_err}")
            
        conn = sqlite3.connect(target)
        c = conn.cursor()
        p_cnt = c.execute("SELECT count(*) FROM profiles").fetchone()[0]
        t_cnt = c.execute("SELECT count(*) FROM truck_logs").fetchone()[0]
        d_cnt = c.execute("SELECT count(*) FROM drum_inventory").fetchone()[0]
        s_cnt = c.execute("SELECT count(*) FROM daily_schedule").fetchone()[0]
        conn.close()
        
        return True, f"Successfully pulled live database snapshot ({p_cnt:,} profiles, {t_cnt:,} trucks, {s_cnt:,} schedules, {d_cnt:,} drums) from {live_path} into {os.path.basename(target)}."
    except Exception as e:
        return False, f"Failed to pull live database snapshot: {e}"
