# database.py
import warnings
warnings.filterwarnings('ignore', category=UserWarning, module='openpyxl')
import sqlite3
import os
import re

import threading
import tempfile

_excel_cache = None
_excel_cache_mtime = None
_excel_cache_lock = threading.Lock()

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

def get_db_connection(db_path=None):
    target_db = db_path or shared_state.DB_PATH
    conn = sqlite3.connect(target_db, timeout=30)
    conn.row_factory = sqlite3.Row 
    conn.execute('PRAGMA busy_timeout = 30000;')
    
    # Configure journal mode once per target DB to avoid repetitive Win32 disk round-trips
    if target_db not in _configured_wal_dbs:
        if _is_network_drive(target_db):
            conn.execute('PRAGMA journal_mode=DELETE;')
        else:
            conn.execute('PRAGMA journal_mode=WAL;')
        _configured_wal_dbs.add(target_db)
        
    return conn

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
            except:
                pass

        if 'NEUTRAL' in s or 'PH 7' in s or 'PH: 7' in s:
            return "4.0 - 10.0"

        gt_match = re.search(r'PH\s*[>=]+\s*(\d+\.?\d*)', s)
        if gt_match:
            try:
                val = float(gt_match.group(1))
                if val <= 14.0:
                    return f"{val} - 14.0"
            except:
                pass

        lt_match = re.search(r'PH\s*[<=]+\s*(\d+\.?\d*)', s)
        if lt_match:
            try:
                val = float(lt_match.group(1))
                if val <= 14.0:
                    return f"0.0 - {val}"
            except:
                pass

    return None

def extract_color_from_text(text):
    if not text:
        return None
    t = str(text).upper()
    colors = ['BROWN', 'BLACK', 'GRAY', 'GREY', 'YELLOW', 'RED', 'WHITE', 'TAN', 'GREEN', 'BLUE', 'CREAM', 'CLEAR', 'VARIOUS']
    matched = [c for c in colors if c in t]
    return "/".join(matched) if matched else None

def sync_profile_from_wvi_file(conn, profile_number, commit=True):
    r"""
    On-demand WVI File Sync (Per-Profile).
    Reads from I:\Buttonwillow\WAP\WVI\<PROFILE>.xls / .xlsx
    Caches parsed specs in SQLite profile_wvi table.
    If no WVI file is found, caches is_synced = 1 in profile_wvi to prevent repeated network searches.
    """
    if not profile_number:
        return None
        
    profile_clean = str(profile_number).strip().upper()

    # Fast cached check: if already in profile_wvi with is_synced = 1, return cached record
    try:
        w_row = conn.execute("SELECT * FROM profile_wvi WHERE TRIM(UPPER(profile)) = ?", (profile_clean,)).fetchone()
        if w_row and w_row['is_synced'] == 1:
            return dict(w_row)
    except Exception:
        w_row = None
        
    wvi_dir = os.environ.get("WVI_DIR", r"I:\Buttonwillow\WAP\WVI")
    if not os.path.exists(wvi_dir):
        # Cache that no WVI file was found on network so we don't repeat network searches
        try:
            conn.execute("INSERT OR IGNORE INTO profile_wvi (profile, is_synced) VALUES (?, 1)", (profile_clean,))
            conn.execute("UPDATE profile_wvi SET is_synced = 1 WHERE TRIM(UPPER(profile)) = ?", (profile_clean,))
            if commit:
                conn.commit()
        except Exception as ex:
            print(f"Error caching missing WVI for profile {profile_clean}: {ex}")
        return dict(w_row) if w_row else None
        
    # Search for files matching the profile number
    file_path = None
    for name in [profile_clean, profile_clean.lower()]:
        for ext in ['.xls', '.xlsx', '.XLS', '.XLSX']:
            p = os.path.join(wvi_dir, f"{name}{ext}")
            if os.path.exists(p):
                file_path = p
                break
        if file_path:
            break
            
    if not file_path:
        # Cache that no WVI file was found on network so we don't repeat network searches
        try:
            conn.execute("INSERT OR IGNORE INTO profile_wvi (profile, is_synced) VALUES (?, 1)", (profile_clean,))
            conn.execute("UPDATE profile_wvi SET is_synced = 1 WHERE TRIM(UPPER(profile)) = ?", (profile_clean,))
            if commit:
                conn.commit()
        except Exception as ex:
            print(f"Error caching missing WVI for profile {profile_clean}: {ex}")
        return dict(w_row) if w_row else None
        
    try:
        import pandas as pd
        if file_path.lower().endswith('.xlsx'):
            df = pd.read_excel(file_path, header=None, engine='openpyxl')
        else:
            df = pd.read_excel(file_path, header=None, engine='xlrd')
            
        data = {
            'profile': profile_clean, 'filename': os.path.basename(file_path),
            'generator_name': None, 'waste_name': None, 'physical_description': None,
            'ldr': None, 'state_waste_codes': None, 'federal_waste_codes': None,
            'dot_description': None, 'handling_instruction': None, 'sample_procedures': None,
            'verification_procedures': None, 'ph_min': None, 'ph_max': None, 'sulfides': None,
            'cyanide': None, 'free_liquids': None, 'flashpoint': None, 'unloading_instructions': None,
            'reactivity_codes': None, 'approved_date': None, 'expiration_date': None, 'lab_num': None,
            'voc_ppm': None, 'treatment_information': None, 'notes_revisions': None, 'color': None, 'is_synced': 1
        }
        
        # Clean boolean helper
        def clean_bool(val):
            if pd.isna(val): return None
            val_str = str(val).replace('*', '').strip().upper()
            if val_str in ['YES', 'TRUE', 'POS', 'POSITIVE', 'Y']: return 'Yes'
            if val_str in ['NO', 'FALSE', 'NEG', 'NEGATIVE', 'NONE', 'ND', 'N', '<0.1']: return 'No'
            return val_str.title()
            
        # Clean sulfides helper
        def clean_sulf(val):
            if pd.isna(val): return None
            raw_str = str(val).replace('*', ' ').strip()
            raw_str = re.sub(r'\s+', ' ', raw_str)
            val_upper = raw_str.upper()
            base = None
            if 'NEG' in val_upper and 'POS' in val_upper: base = "Neg or Pos"
            elif 'NEG' in val_upper: base = "Negative"
            elif 'POS' in val_upper: base = "Positive"
            if not base: return raw_str
            note_text = raw_str
            for word in ['NEG', 'POS', 'OR', 'NEGATIVE', 'POSITIVE']:
                note_text = re.sub(word, '', note_text, flags=re.IGNORECASE)
            note_text = note_text.strip(' -/,')
            return f"{base} - {note_text}" if note_text else base

        # Clean date helper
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
                
        capturing_notes = False
        notes_lines = []
        
        for index, row in df.iterrows():
            col0 = row.iloc[0] if len(row) > 0 else None
            col1 = row.iloc[1] if len(row) > 1 else None
            col2 = row.iloc[2] if len(row) > 2 else None
            col3 = row.iloc[3] if len(row) > 3 else None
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
                except:
                    pass
            elif 'SULFIDES' in label1:
                data['sulfides'] = clean_sulf(col2)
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
                except:
                    pass
                    
        if notes_lines:
            data['notes_revisions'] = '; '.join(notes_lines)
            if not data['color']:
                data['color'] = extract_color_from_text(data['notes_revisions'])
                    
        cols_order = [
            'profile', 'filename', 'generator_name', 'waste_name', 'physical_description',
            'ldr', 'state_waste_codes', 'federal_waste_codes', 'dot_description',
            'handling_instruction', 'sample_procedures', 'verification_procedures',
            'ph_min', 'ph_max', 'sulfides', 'cyanide', 'free_liquids', 'flashpoint',
            'unloading_instructions', 'reactivity_codes', 'approved_date',
            'expiration_date', 'lab_num', 'voc_ppm', 'treatment_information',
            'notes_revisions', 'color', 'is_synced'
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

def enrich_profile_from_wvi(conn, clean_profile, commit=True):
    """Enriches a profile in the 'profiles' table with WVI specs (pH, color, sulfides, cyanide, etc.)."""
    try:
        # Trigger on-demand sync from WVI file if not already cached
        sync_profile_from_wvi_file(conn, clean_profile, commit=commit)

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

            if updates:
                sql = f"UPDATE profiles SET {', '.join(updates)} WHERE TRIM(UPPER(profile_number)) = ?"
                params.append(clean_profile)
                conn.execute(sql, params)
                if commit:
                    conn.commit()
    except Exception as e:
        print(f"Error enriching profile {clean_profile} from WVI: {e}")

def clear_excel_cache():
    global _excel_cache, _excel_cache_mtime
    with _excel_cache_lock:
        _excel_cache = None
        _excel_cache_mtime = None

def _load_excel_dataframe(excel_path):
    global _excel_cache, _excel_cache_mtime
    import pandas as pd
    import shutil
    import io
    
    with _excel_cache_lock:
        try:
            mtime = os.path.getmtime(excel_path)
        except Exception:
            if _excel_cache is not None:
                return _excel_cache
            raise
            
        if _excel_cache is not None and _excel_cache_mtime == mtime:
            return _excel_cache
        
        def _read_file(target_path):
            with open(target_path, 'rb') as f:
                file_bytes = io.BytesIO(f.read())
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

        try:
            df = _read_file(excel_path)
            _excel_cache = df
            _excel_cache_mtime = mtime
            return df
        except PermissionError:
            fd, temp_copy = tempfile.mkstemp(suffix=".xlsx", prefix="masterprofile_")
            os.close(fd)
            try:
                shutil.copy2(excel_path, temp_copy)
                df = _read_file(temp_copy)
                _excel_cache = df
                _excel_cache_mtime = mtime
                return df
            except Exception as e:
                if _excel_cache is not None:
                    return _excel_cache
                raise e
            finally:
                if os.path.exists(temp_copy):
                    try:
                        os.remove(temp_copy)
                    except OSError:
                        pass
        except Exception as e:
            if _excel_cache is not None:
                return _excel_cache
            raise e

def ensure_profile_exists(conn, profile_number, excel_path=None, force_refresh=False, commit=True, force_overwrite_user=False):
    if not profile_number or not str(profile_number).strip():
        return None
        
    import pandas as pd
    from datetime import datetime
    import re
    
    clean_profile = str(profile_number).strip().upper()
    if clean_profile.endswith('.0') and clean_profile[:-2].isdigit():
        clean_profile = clean_profile[:-2]
    excel_path = excel_path or (shared_state.get_master_excel_path() if hasattr(shared_state, 'get_master_excel_path') else shared_state.MASTER_EXCEL_PATH)
    
    row = conn.execute('SELECT * FROM profiles WHERE TRIM(UPPER(profile_number)) = ?', (clean_profile,)).fetchone()
    is_user_modified = bool(row['is_user_modified']) if (row and 'is_user_modified' in row.keys() and row['is_user_modified']) else False
    
    excel_mtime = None
    try:
        if os.path.exists(excel_path):
            excel_mtime = os.path.getmtime(excel_path)
    except:
        pass
        
    last_mtime = None
    if row:
        try:
            last_mtime = row['last_synced_mtime']
        except (TypeError, IndexError, KeyError):
            pass

    if not force_refresh and row and last_mtime and excel_mtime and last_mtime == excel_mtime:
        enrich_profile_from_wvi(conn, clean_profile, commit=commit)
        return conn.execute('SELECT * FROM profiles WHERE TRIM(UPPER(profile_number)) = ?', (clean_profile,)).fetchone()

    try:
        if not os.path.exists(excel_path):
            enrich_profile_from_wvi(conn, clean_profile, commit=commit)
            return row

        df = _load_excel_dataframe(excel_path)
        
        prof_col = None
        for col in df.columns:
            if str(col).strip().upper() in ['PROFILE', 'PROFILE #', 'PROFILE_NUMBER', 'PROFILE NUMBER']:
                prof_col = col
                break
                
        if not prof_col:
            enrich_profile_from_wvi(conn, clean_profile, commit=commit)
            return row
            
        if '_NORM_PROF_' in df.columns:
            matching = df[df['_NORM_PROF_'] == clean_profile]
        else:
            normalized_col = df[prof_col].astype(str).str.strip().str.replace(r'\.0$', '', regex=True).str.upper()
            matching = df[normalized_col == clean_profile]
        if matching.empty:
            raise ValueError(f"Profile {clean_profile} not found in Excel")
            
        # Handle potential duplicates in the master Excel sheet by preferring the Active entry or the latest one
        if len(matching) > 1:
            if 'STATUS' in df.columns:
                active_matches = matching[matching['STATUS'].astype(str).str.strip().str.upper().isin(['A', 'ACTIVE'])]
                if not active_matches.empty:
                    row_data = active_matches.iloc[-1]
                else:
                    row_data = matching.iloc[-1]
            else:
                row_data = matching.iloc[-1]
        else:
            row_data = matching.iloc[0]
        
        # Flexible case-insensitive column map
        col_map = {str(c).strip().upper(): c for c in df.columns}
        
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
        status_val = str(get_col_val(['STATUS', 'PROFILE STATUS', 'PROFILE_STATUS', 'ACTIVE/INACTIVE', 'STATE'], 'ACTIVE')).strip()
        if not status_val or status_val.lower() in ['nan', 'none']:
            status_val = 'ACTIVE'
        elif status_val.upper() in ['A', 'ACTIVE', 'ACT']:
            status_val = 'ACTIVE'
        elif status_val.upper() in ['E', 'EXP', 'EXPIRED', 'INACTIVE', 'INACT']:
            status_val = 'EXPIRED'
            
        exp_date = 'No Date'
        val_exp = get_col_val(['EXP DATE', 'EXP_DATE', 'EXPIRATION DATE', 'EXPIRATION_DATE', 'EXPIRES', 'EXPIRE DATE'], None)
        if val_exp is not None:
            import pandas as pd
            from datetime import datetime
            try:
                dt_parsed = pd.to_datetime(val_exp, errors='coerce')
                if pd.notna(dt_parsed):
                    exp_date = dt_parsed.strftime('%Y-%m-%d')
                else:
                    exp_date = str(val_exp).strip()
            except Exception:
                exp_date = str(val_exp).strip()

        # PRIORITY RULE: Expiration date in the past automatically overrides status to 'EXPIRED'
        if exp_date and exp_date != 'No Date':
            try:
                import pandas as pd
                from datetime import datetime
                dt = pd.to_datetime(exp_date, errors='coerce')
                if pd.notna(dt) and dt.date() < datetime.now().date():
                    status_val = 'EXPIRED'
            except Exception:
                pass
                    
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
                    except:
                        voc_percentage = 0.0
                else:
                    voc_percentage = 0.0
        lab_number = str(get_col_val(['LAB #', 'LAB NUMBER', 'LAB_NUMBER', 'LAB NO', 'CP1', 'LAB'])).strip()
        if lab_number.lower() in ['nan', 'none']:
            lab_number = ''
        haz = str(get_col_val(['HAZ', 'HAZARDOUS', 'HAZ / NON-HAZ', 'HAZ/NON-HAZ'])).strip()
        rcra = str(get_col_val(['RCRA', 'RCRA / NON-RCRA', 'RCRA/NON-RCRA'])).strip()
        comments = str(get_col_val(['COMMENTS', 'SPECIAL INSTRUCTIONS', 'NOTES', 'HANDLING', 'SPECIAL_HANDLING'])).strip()
        
        # Preserve user-edited CP1/lab_number in SQLite if Excel lab_number is blank
        if row and row['lab_number'] and str(row['lab_number']).strip() and not lab_number:
            lab_number = str(row['lab_number']).strip()

        # Preserve user-edited status in SQLite if Excel status is blank/nan
        if row and row['status'] and str(row['status']).strip() and status_val.lower() in ['', 'nan', 'none']:
            status_val = str(row['status']).strip()

        epa_id = str(get_col_val(['EPA ID', 'EPA_ID', 'EPA NUMBER', 'EPA NO', 'EPA'])).strip()
            
        c_upper = str(comments or '').upper()
        w_upper = str(win_code or '').strip().upper()
        if 'SIP' in c_upper or 'TREA' in c_upper:
            container_type = 'Containerized'
        elif w_upper in ['CNOS', 'CBPS']:
            container_type = 'Bulk Liquid'
        else:
            container_type = 'Bulk Solid'

        # Waste Acceptance Log override check (WA Log always takes precedence over Excel)
        wa_override = conn.execute('''
            SELECT id, expiration_date, status, cp1_lab_number FROM waste_acceptance_log 
            WHERE TRIM(UPPER(profile_number)) = ? AND COALESCE(is_archived, 0) = 0
        ''', (clean_profile,)).fetchone()
        if wa_override:
            if wa_override['status'] in ['Approved (Pending LAS)', 'Approved - Pending LAS', 'Pending LAS']:
                status_val = 'S'
            elif wa_override['status'] in ['Approved', 'Approved (Active)', 'Recertified', 'Complete', 'Released', 'ACTIVE']:
                status_val = 'ACTIVE'
            elif wa_override['status'] in ['Needs Review', 'Expired', 'INACTIVE', 'Rejected']:
                status_val = 'EXPIRED' if wa_override['status'] == 'Expired' else 'INACTIVE'

        # Expiration date precedence:
        # 1. Active WA Log explicit expiration date
        # 2. Existing saved DB profile expiration date (if user-modified in Hub and not force_overwrite_user)
        # 3. Master Profile Excel expiration date
        if wa_override and wa_override['expiration_date'] and str(wa_override['expiration_date']).strip() and str(wa_override['expiration_date']).strip() != 'No Date':
            exp_date = str(wa_override['expiration_date']).strip()
        elif row and is_user_modified and not force_overwrite_user and row['expiration_date'] and str(row['expiration_date']).strip() and str(row['expiration_date']).strip() != 'No Date':
            exp_date = str(row['expiration_date']).strip()

        # CP1 Lab Number precedence:
        # 1. Existing saved DB profile lab_number (if user-modified and not force_overwrite_user, OR if Excel has no lab_number)
        # 2. Waste Acceptance Log cp1_lab_number (if populated and not force_overwrite_user)
        # 3. Master Profile Excel LAB #
        wa_cp1 = str(wa_override['cp1_lab_number']).strip() if (wa_override and 'cp1_lab_number' in wa_override.keys() and wa_override['cp1_lab_number']) else ''
        if row and is_user_modified and not force_overwrite_user and row['lab_number'] and str(row['lab_number']).strip():
            lab_number = str(row['lab_number']).strip()
        elif row and row['lab_number'] and str(row['lab_number']).strip() and not lab_number:
            lab_number = str(row['lab_number']).strip()
        elif wa_cp1 and not force_overwrite_user:
            lab_number = wa_cp1

        # If profile was user-modified in the Hub, protect user edits from being overwritten by Excel
        if row and is_user_modified and not force_overwrite_user:
            generator = row['generator'] if (row['generator'] and str(row['generator']).strip() and str(row['generator']).strip().lower() != 'none') else generator
            if not (wa_override and wa_override['status'] and str(wa_override['status']).strip()):
                status_val = row['status'] if (row['status'] and str(row['status']).strip()) else status_val
            waste_name = row['waste_description'] if (row['waste_description'] and str(row['waste_description']).strip()) else waste_name
            win_code = row['win_code'] if (row['win_code'] and str(row['win_code']).strip()) else win_code
            voc_percentage = row['voc_percentage'] if (row['voc_percentage'] is not None and str(row['voc_percentage']).strip() != '') else voc_percentage
            epa_id = row['epa_id'] if (row['epa_id'] and str(row['epa_id']).strip()) else epa_id
            lab_number = row['lab_number'] if (row['lab_number'] and str(row['lab_number']).strip()) else lab_number
            haz = row['haz'] if (row['haz'] and str(row['haz']).strip()) else haz
            rcra = row['rcra'] if (row['rcra'] and str(row['rcra']).strip()) else rcra
            comments = row['comments'] if (row['comments'] and str(row['comments']).strip()) else comments
            container_type = row['shipping_container_type'] if (row['shipping_container_type'] and str(row['shipping_container_type']).strip()) else container_type

        if row:
            conn.execute('''
                UPDATE profiles 
                SET generator = ?, status = ?, expiration_date = ?, 
                    waste_description = ?, voc_percentage = ?, win_code = ?,
                    last_synced_mtime = ?, epa_id = ?, lab_number = ?, haz = ?, rcra = ?, comments = ?,
                    shipping_container_type = ?, is_user_modified = ?
                WHERE TRIM(UPPER(profile_number)) = ?
            ''', (generator, status_val, exp_date, waste_name, voc_percentage, win_code, excel_mtime, epa_id, lab_number, haz, rcra, comments, container_type, 1 if (is_user_modified and not force_overwrite_user) else 0, clean_profile))
        else:
            conn.execute('''
                INSERT INTO profiles (
                    profile_number, generator, status, expiration_date, 
                    waste_description, voc_percentage, win_code, last_synced_mtime, epa_id,
                    lab_number, haz, rcra, comments, shipping_container_type, is_user_modified
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
            ''', (clean_profile, generator, status_val, exp_date, waste_name, voc_percentage, win_code, excel_mtime, epa_id, lab_number, haz, rcra, comments, container_type))
            
        if commit:
            conn.commit()
        enrich_profile_from_wvi(conn, clean_profile, commit=commit)
        
        return conn.execute('SELECT * FROM profiles WHERE TRIM(UPPER(profile_number)) = ?', (clean_profile,)).fetchone()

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
                conn.execute('''
                    INSERT OR REPLACE INTO profiles (
                        profile_number, generator, status, expiration_date, waste_description,
                        voc_percentage, ph_range, physical_appearance, flash_point, special_handling,
                        state_waste_code, federal_waste_code, dot_description, color, treatment_recipe,
                        lab_number, ldr_required, last_synced_mtime
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ''', (
                    clean_profile, wvi['generator_name'], 'ACTIVE', wvi['expiration_date'], wvi['waste_name'],
                    wvi['voc_ppm'], ph_str, wvi['physical_description'], wvi['flashpoint'], wvi['handling_instruction'],
                    wvi['state_waste_codes'], wvi['federal_waste_codes'], wvi['dot_description'], color_str, wvi['treatment_information'],
                    wvi['lab_num'], wvi['ldr'], time.time()
                ))
                if commit:
                    conn.commit()
                return conn.execute('SELECT * FROM profiles WHERE TRIM(UPPER(profile_number)) = ?', (clean_profile,)).fetchone()
        except Exception as wvi_e:
            print(f"Error querying profile_wvi for {clean_profile}: {wvi_e}")
        return row if (row and row['status'] != 'NOT FOUND' and 'HISTORIC' not in str(row['generator'] or '').upper()) else None

def auto_sanitize_expired_profiles(conn=None):
    """
    Automated Priority Task: Enforces EXPIRED status on all database profiles whose expiration_date has passed.
    Overrides any legacy or Excel 'ACTIVE' statuses.
    """
    import pandas as pd
    from datetime import datetime
    
    close_at_end = False
    if conn is None:
        conn = get_db_connection()
        close_at_end = True
        
    try:
        conn.row_factory = sqlite3.Row
        today_date = datetime.now().date()
        rows = conn.execute("SELECT profile_number, status, expiration_date FROM profiles WHERE expiration_date IS NOT NULL AND expiration_date != '' AND TRIM(UPPER(status)) NOT IN ('EXPIRED', 'EXPIRED (AUTO)')").fetchall()
        
        expired_profiles = []
        for r in rows:
            p_num = r['profile_number']
            exp_str = str(r['expiration_date']).strip()
            curr_status = str(r['status']).strip().upper()
            try:
                dt = pd.to_datetime(exp_str, errors='coerce')
                if pd.notna(dt) and dt.date() < today_date:
                    if curr_status not in ['EXPIRED', 'EXPIRED (AUTO)']:
                        expired_profiles.append(p_num)
            except Exception:
                pass

        if expired_profiles:
            batch_size = 500
            for i in range(0, len(expired_profiles), batch_size):
                batch = expired_profiles[i:i+batch_size]
                placeholders = ','.join(['?'] * len(batch))
                conn.execute(f"UPDATE profiles SET status = 'EXPIRED' WHERE profile_number IN ({placeholders})", batch)
            conn.commit()
            print(f"Auto-sanitized {len(expired_profiles)} expired profiles in database.")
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
        
        try:
            from app import upgrade_db
            upgrade_db()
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
