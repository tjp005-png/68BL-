"""Soft-archive Recently Deleted & Undo Restore Bin for high-traffic ledger tables."""

from __future__ import annotations

import json
import os
import re
import threading
import uuid
from datetime import datetime
from typing import Any

ALLOWED_BIN_TABLES: frozenset[str] = frozenset({"daily_schedule", "truck_logs", "drum_inventory"})
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

_BIN_SCHEMA_LOCK = threading.Lock()
_BIN_INITIALIZED_DBS: set[str] = set()


def _conn_db_key(conn) -> str:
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


def _ensure_deleted_bin_schema(conn) -> None:
    """Guarantee deleted_records_bin table and indexes exist once per DB file."""
    db_key = _conn_db_key(conn)
    if db_key and db_key in _BIN_INITIALIZED_DBS:
        return
    with _BIN_SCHEMA_LOCK:
        if db_key and db_key in _BIN_INITIALIZED_DBS:
            return
        existing = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='deleted_records_bin'"
        ).fetchone()
        if not existing:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS deleted_records_bin (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    batch_token TEXT NOT NULL,
                    source_table TEXT NOT NULL,
                    original_id INTEGER,
                    record_date TEXT DEFAULT '',
                    profile_number TEXT DEFAULT '',
                    summary TEXT NOT NULL,
                    row_json TEXT NOT NULL,
                    deleted_at TEXT NOT NULL,
                    deleted_by_ip TEXT DEFAULT ''
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_deleted_bin_table_date ON deleted_records_bin(source_table, deleted_at DESC)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_deleted_bin_token ON deleted_records_bin(batch_token)"
            )
            conn.commit()
        if db_key:
            _BIN_INITIALIZED_DBS.add(db_key)


def _validate_source_table(source_table: str) -> str:
    table = (source_table or "").strip()
    if table not in ALLOWED_BIN_TABLES or not _IDENT_RE.match(table):
        raise ValueError(f"Unsupported restore-bin source table: {source_table}")
    return table


def _build_record_metadata(source_table: str, row_dict: dict[str, Any]) -> tuple[str, str, str]:
    if source_table == "daily_schedule":
        record_date = str(row_dict.get("schedule_date") or "").strip()
        profile_number = str(row_dict.get("profile_number") or "").strip()
        loads = row_dict.get("load_count") or 1
        gen = str(row_dict.get("generator") or "Unknown").strip()
        summary = f"{record_date or 'N/A'} • {profile_number or 'N/A'} ({loads} ld) — {gen}"
        return record_date, profile_number, summary

    if source_table == "drum_inventory":
        record_date = str(row_dict.get("import_date") or "").strip()
        profile_number = str(row_dict.get("inb_prof") or "").strip().upper()
        track_no = str(row_dict.get("track_no") or row_dict.get("id") or "").strip().upper()
        proc = str(row_dict.get("process_type") or "N/A").strip()
        raw_wt = row_dict.get("weight")
        try:
            wt_val = float(raw_wt or 0)
        except (TypeError, ValueError):
            wt_val = 0.0
        summary = f"{track_no} • {profile_number or 'N/A'} • {proc} ({wt_val:g} lbs)"
        return record_date, profile_number, summary

    record_date = str(row_dict.get("date_received") or "").strip()
    profile_number = str(row_dict.get("profile_number") or "").strip()
    ticket = str(row_dict.get("truck_id") or row_dict.get("id") or "").strip()
    net_wt = row_dict.get("net_weight") or 0
    summary = f"{record_date or 'N/A'} • Ticket #{ticket} • {profile_number or 'N/A'} ({net_wt} lbs)"
    return record_date, profile_number, summary


def archive_rows_before_delete(
    conn,
    source_table: str,
    rows: list[Any],
    ip_address: str = "",
) -> str | None:
    """Snapshot row dicts into deleted_records_bin inside the caller's transaction."""
    table = _validate_source_table(source_table)
    if not rows:
        return None
    _ensure_deleted_bin_schema(conn)

    batch_token = uuid.uuid4().hex[:12]
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn.execute("DELETE FROM deleted_records_bin WHERE deleted_at < datetime('now', '-30 days')")

    for raw_row in rows:
        if raw_row is None:
            continue
        d = dict(raw_row)
        orig_id = d.get("id")
        record_date, profile_number, summary = _build_record_metadata(table, d)
        conn.execute(
            """
            INSERT INTO deleted_records_bin
                (batch_token, source_table, original_id, record_date, profile_number, summary, row_json, deleted_at, deleted_by_ip)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                batch_token,
                table,
                orig_id,
                record_date,
                profile_number,
                summary,
                json.dumps(d, default=str),
                now_str,
                (ip_address or "")[:64],
            ),
        )
    return batch_token


def list_deleted_records(conn, source_table: str, limit: int = 40) -> list[dict[str, Any]]:
    """Return recently deleted archive entries for a ledger table, newest first."""
    table = _validate_source_table(source_table)
    _ensure_deleted_bin_schema(conn)
    rows = conn.execute(
        """
        SELECT id, batch_token, source_table, original_id, record_date, profile_number, summary, deleted_at
        FROM deleted_records_bin
        WHERE source_table = ?
        ORDER BY id DESC
        LIMIT ?
        """,
        (table, int(limit)),
    ).fetchall()
    return [dict(r) for r in rows]


def count_deleted_records(conn, source_table: str) -> int:
    """Return the active number of recoverable deleted records for a ledger table."""
    table = _validate_source_table(source_table)
    _ensure_deleted_bin_schema(conn)
    row = conn.execute(
        "SELECT COUNT(*) FROM deleted_records_bin WHERE source_table = ?",
        (table,),
    ).fetchone()
    return int(row[0] or 0) if row else 0


def restore_deleted_records(
    conn,
    source_table: str,
    *,
    bin_id: int | None = None,
    batch_token: str | None = None,
) -> tuple[bool, str, list[dict[str, Any]]]:
    """Restore archived record(s) back into source_table and remove them from the bin."""
    table = _validate_source_table(source_table)
    _ensure_deleted_bin_schema(conn)

    if bin_id is not None:
        archived_rows = conn.execute(
            "SELECT * FROM deleted_records_bin WHERE source_table = ? AND id = ? ORDER BY id ASC",
            (table, int(bin_id)),
        ).fetchall()
    elif batch_token:
        archived_rows = conn.execute(
            "SELECT * FROM deleted_records_bin WHERE source_table = ? AND batch_token = ? ORDER BY id ASC",
            (table, str(batch_token).strip()),
        ).fetchall()
    else:
        return False, "Missing deleted record identifier.", []

    if not archived_rows:
        return False, "Deleted record not found or already restored.", []

    table_cols = [
        r[1]
        for r in conn.execute(f"PRAGMA table_info({table})").fetchall()
        if _IDENT_RE.match(str(r[1]))
    ]
    valid_cols = set(table_cols)
    restored_meta: list[dict[str, Any]] = []

    for item in archived_rows:
        item_dict = dict(item)
        payload = json.loads(item_dict["row_json"])
        orig_id = payload.get("id")
        filtered = {k: v for k, v in payload.items() if k in valid_cols}
        if orig_id is not None:
            id_taken = conn.execute(
                f"SELECT 1 FROM {table} WHERE id = ?",
                (orig_id,),
            ).fetchone()
            if id_taken:
                filtered.pop("id", None)

        if table == "drum_inventory":
            track_no = str(payload.get("track_no") or "").strip().upper()
            if track_no:
                existing_track = conn.execute(
                    "SELECT id FROM drum_inventory WHERE TRIM(UPPER(track_no)) = ?",
                    (track_no,),
                ).fetchone()
                if existing_track:
                    restored_meta.append(
                        {
                            "bin_id": item_dict["id"],
                            "restored_id": existing_track[0],
                            "record_date": item_dict.get("record_date") or "",
                            "profile_number": item_dict.get("profile_number") or "",
                            "summary": item_dict.get("summary") or "",
                        }
                    )
                    conn.execute("DELETE FROM deleted_records_bin WHERE id = ?", (item_dict["id"],))
                    continue

        cols_to_insert = [c for c in table_cols if c in filtered]
        if not cols_to_insert:
            continue
        placeholders = ", ".join("?" for _ in cols_to_insert)
        col_sql = ", ".join(cols_to_insert)
        vals = [filtered[c] for c in cols_to_insert]
        cur = conn.execute(f"INSERT INTO {table} ({col_sql}) VALUES ({placeholders})", vals)
        restored_meta.append(
            {
                "bin_id": item_dict["id"],
                "restored_id": cur.lastrowid,
                "record_date": item_dict.get("record_date") or "",
                "profile_number": item_dict.get("profile_number") or "",
                "summary": item_dict.get("summary") or "",
            }
        )
        conn.execute("DELETE FROM deleted_records_bin WHERE id = ?", (item_dict["id"],))

    conn.commit()
    return True, f"Restored {len(restored_meta)} record(s).", restored_meta


def get_deleted_drum_track_numbers(conn) -> set[str]:
    """Return upper-cased track numbers currently held in the drum_inventory deleted bin."""
    _ensure_deleted_bin_schema(conn)
    tracks: set[str] = set()
    try:
        rows = conn.execute(
            """
            SELECT DISTINCT TRIM(UPPER(json_extract(row_json, '$.track_no')))
            FROM deleted_records_bin
            WHERE source_table = 'drum_inventory'
            """
        ).fetchall()
        for r in rows:
            if r and r[0]:
                tracks.add(str(r[0]).strip().upper())
    except Exception:
        rows = conn.execute(
            "SELECT row_json FROM deleted_records_bin WHERE source_table = 'drum_inventory'"
        ).fetchall()
        for r in rows:
            try:
                payload = json.loads(r[0]) if r and r[0] else {}
                t_val = str(payload.get("track_no") or "").strip().upper()
                if t_val:
                    tracks.add(t_val)
            except Exception:
                continue
    return tracks
