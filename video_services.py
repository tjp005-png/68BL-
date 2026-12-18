"""Domain services for the 68BL Training & SOP Video Library.

Design guarantees:
- Strict READ-ONLY access to the source video folder (default I:\\Buttonwillow\\LAB\\Operations App\\videos).
  This module never creates, modifies, renames, or deletes files in the video directory.
- All user-editable metadata (titles, descriptions, categories, tags, chapter markers, pin/hide flags,
  sort order, view counts) is persisted exclusively in local SQLite (`training_videos`).
- Realpath containment guards prevent path traversal (`..`), symlink escapes, and unsupported file access.
- Drive-disconnect safety: if the configured video root is temporarily unreachable, existing database rows
  are preserved (`drive_reachable=False`) instead of being flagged missing.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from datetime import datetime
from typing import Any

import shared_state

SUPPORTED_VIDEO_MIMES: dict[str, str] = {
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".mov": "video/mp4",
    ".webm": "video/webm",
    ".ogv": "video/ogg",
}
SUPPORTED_VIDEO_EXTS: frozenset[str] = frozenset(SUPPORTED_VIDEO_MIMES.keys())
UNSUPPORTED_VIDEO_ADVISORY_EXTS: frozenset[str] = frozenset({
    ".avi", ".wmv", ".mkv", ".flv", ".mts", ".m2ts", ".3gp", ".mpg", ".mpeg",
})
POSTER_MIMES: dict[str, str] = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}
POSTER_EXTS: tuple[str, ...] = (".jpg", ".jpeg", ".png", ".webp")
MAX_SCAN_DEPTH = 3
SYNC_TTL_SECONDS = 60.0

_VIDEO_SCHEMA_LOCK = threading.Lock()
_VIDEO_SCHEMA_READY_DBS: set[str] = set()

_VIDEO_SYNC_LOCK = threading.Lock()
_VIDEO_SYNC_CACHE: dict[str, dict[str, Any]] = {}


def _now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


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


def _ensure_video_schema(conn) -> None:
    """Guarantee `training_videos` and `app_settings` tables exist once per DB path."""
    db_key = _conn_db_key(conn)
    if db_key and db_key in _VIDEO_SCHEMA_READY_DBS:
        return
    with _VIDEO_SCHEMA_LOCK:
        if db_key and db_key in _VIDEO_SCHEMA_READY_DBS:
            return
        existing = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name IN ('training_videos', 'app_settings')"
            ).fetchall()
        }
        if "app_settings" not in existing:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS app_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT,
                    updated_at TEXT
                )
            """)
        if "training_videos" not in existing:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS training_videos (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    rel_path TEXT NOT NULL UNIQUE,
                    filename TEXT NOT NULL,
                    title TEXT NOT NULL,
                    description TEXT DEFAULT '',
                    category TEXT DEFAULT 'General',
                    tags TEXT DEFAULT '',
                    chapters_json TEXT DEFAULT '[]',
                    duration_seconds REAL,
                    file_size INTEGER DEFAULT 0,
                    file_mtime REAL DEFAULT 0,
                    mime_type TEXT DEFAULT 'video/mp4',
                    has_poster INTEGER DEFAULT 0,
                    has_captions INTEGER DEFAULT 0,
                    is_pinned INTEGER DEFAULT 0,
                    is_hidden INTEGER DEFAULT 0,
                    is_available INTEGER DEFAULT 1,
                    sort_order INTEGER DEFAULT 0,
                    view_count INTEGER DEFAULT 0,
                    last_viewed_at TEXT,
                    created_at TEXT,
                    updated_at TEXT
                )
            """)
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_training_videos_cat_avail "
                "ON training_videos (is_available, is_hidden, category)"
            )
            conn.commit()
        if db_key:
            _VIDEO_SCHEMA_READY_DBS.add(db_key)


def invalidate_video_sync_cache(root_dir: str | None = None) -> None:
    with _VIDEO_SYNC_LOCK:
        if root_dir:
            norm = os.path.normcase(os.path.abspath(root_dir))
            for k in list(_VIDEO_SYNC_CACHE.keys()):
                if k.endswith(f"|{norm}") or k == norm:
                    _VIDEO_SYNC_CACHE.pop(k, None)
        else:
            _VIDEO_SYNC_CACHE.clear()


def get_video_library_root(conn=None) -> str:
    """Resolve the active read-only video library directory.

    Precedence:
    1. `VIDEO_LIBRARY_DIR` env var (isolated tests & explicit runtime overrides)
    2. Admin setting `app_settings['video_library_root']` (if non-empty; works on sandbox & live)
    3. Default: `<APP_DIR>\\test_videos` in sandbox/testing mode, or `I:\\Buttonwillow\\LAB\\Operations App\\videos` in production
    """
    env_dir = os.environ.get("VIDEO_LIBRARY_DIR", "").strip().strip('"').strip("'")
    if env_dir:
        return os.path.abspath(env_dir)
    if conn is not None:
        try:
            _ensure_video_schema(conn)
            row = conn.execute(
                "SELECT value FROM app_settings WHERE key = 'video_library_root'"
            ).fetchone()
            if row and row["value"] and str(row["value"]).strip():
                saved_clean = str(row["value"]).strip().strip('"').strip("'").strip()
                if saved_clean:
                    return os.path.abspath(saved_clean)
        except Exception:
            pass
    if shared_state.is_test_sandbox_mode() or os.environ.get("TESTING", "").strip().lower() == "true":
        return os.path.abspath(os.path.join(shared_state.APP_DIR, "test_videos"))
    return getattr(shared_state, "DEFAULT_I_DRIVE_VIDEOS_DIR", r"I:\Buttonwillow\LAB\Operations App\videos")


def set_video_library_root(conn, new_path: str, ip_address: str = "") -> dict[str, Any]:
    """Persist a custom read-only video folder path in local `app_settings`."""
    _ensure_video_schema(conn)
    cleaned = (new_path or "").strip().strip('"').strip("'").strip()
    if cleaned:
        cleaned = os.path.abspath(cleaned)
    now_s = _now_str()
    conn.execute(
        "INSERT OR REPLACE INTO app_settings (key, value, updated_at) VALUES ('video_library_root', ?, ?)",
        (cleaned, now_s),
    )
    conn.commit()
    invalidate_video_sync_cache()

    try:
        from admin_services import log_admin_action
        log_admin_action(
            conn,
            action="UPDATE_VIDEO_ROOT",
            module="TRAINING_VIDEOS",
            summary=f"Updated Training Video Library root path to {cleaned or '(default)'}",
            details=f"root={cleaned or 'default'}",
            ip_address=ip_address,
        )
    except Exception:
        pass

    effective = get_video_library_root(conn)
    return {
        "root_path": effective,
        "drive_reachable": os.path.isdir(effective),
        "is_default": not bool(cleaned),
    }


def _is_safe_subpath(root_dir: str, target_path: str) -> bool:
    try:
        root_real = os.path.realpath(os.path.abspath(root_dir))
        target_real = os.path.realpath(os.path.abspath(target_path))
        common = os.path.commonpath([root_real, target_real])
        return os.path.normcase(common) == os.path.normcase(root_real) and (
            os.path.normcase(target_real) != os.path.normcase(root_real)
        )
    except Exception:
        return False


def _normalize_rel_path(rel_path: str) -> str:
    raw = str(rel_path or "").replace("\\", "/").strip().lstrip("/")
    parts = [p for p in raw.split("/") if p and p != "."]
    if any(p == ".." for p in parts):
        return ""
    return "/".join(parts)


def resolve_safe_video_path(root_dir: str, rel_path: str) -> str | None:
    """Resolve `rel_path` strictly inside `root_dir` and verify it is a supported video file."""
    clean_rel = _normalize_rel_path(rel_path)
    if not clean_rel:
        return None
    parts = clean_rel.split("/")
    if any(p.startswith(".") or p.startswith("~$") for p in parts):
        return None
    ext = os.path.splitext(parts[-1])[1].lower()
    if ext not in SUPPORTED_VIDEO_EXTS:
        return None
    candidate = os.path.join(root_dir, *parts)
    if not _is_safe_subpath(root_dir, candidate):
        return None
    if not os.path.isfile(candidate):
        return None
    return os.path.realpath(candidate)


def resolve_sidecar_path(root_dir: str, rel_path: str, kind: str) -> tuple[str | None, str | None]:
    """Locate optional matching `<stem>.jpg/.png/.webp` poster or `<stem>.vtt` captions beside a video."""
    video_real = resolve_safe_video_path(root_dir, rel_path)
    if not video_real:
        return None, None
    stem, _ = os.path.splitext(video_real)
    if kind == "poster":
        for ext in POSTER_EXTS:
            cand = stem + ext
            if os.path.isfile(cand) and _is_safe_subpath(root_dir, cand):
                return os.path.realpath(cand), POSTER_MIMES[ext]
        return None, None
    if kind == "captions":
        cand = stem + ".vtt"
        if os.path.isfile(cand) and _is_safe_subpath(root_dir, cand):
            return os.path.realpath(cand), "text/vtt; charset=utf-8"
        return None, None
    return None, None


def _humanize_title(filename: str) -> str:
    stem = os.path.splitext(os.path.basename(filename or ""))[0]
    cleaned = re.sub(r"[_\-\.]+", " ", stem).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    if not cleaned:
        return "Untitled Training Video"
    acronyms = {"VOC", "GC", "SOP", "SDS", "PPE", "STU", "DHSA", "WVI", "VPI", "CP1", "LDR", "OSHA", "DTSC", "API", "TR", "PH"}
    words = []
    for w in cleaned.split(" "):
        up = w.upper()
        if up in acronyms or (w.isupper() and len(w) <= 5 and any(c.isalpha() for c in w)):
            words.append(up if up != "PH" else "pH")
        else:
            words.append(w.capitalize())
    return " ".join(words)


def _format_file_size(num_bytes: int | float | None) -> str:
    b = float(num_bytes or 0)
    if b < 1024:
        return f"{int(b)} B"
    if b < 1024 * 1024:
        return f"{b / 1024:.1f} KB"
    if b < 1024 * 1024 * 1024:
        return f"{b / (1024 * 1024):.1f} MB"
    return f"{b / (1024 * 1024 * 1024):.2f} GB"


def parse_chapters_input(raw_chapters: Any) -> list[dict[str, Any]]:
    """Normalize chapters from either a JSON list or newline-delimited `MM:SS Label` text."""
    out: list[dict[str, Any]] = []
    if isinstance(raw_chapters, str):
        text = raw_chapters.strip()
        if not text:
            return []
        if text.startswith("["):
            try:
                raw_chapters = json.loads(text)
            except Exception:
                raw_chapters = text.splitlines()
        else:
            raw_chapters = text.splitlines()

    if not isinstance(raw_chapters, list):
        return []

    for item in raw_chapters:
        if isinstance(item, dict):
            label = str(item.get("label") or "").strip()[:120]
            try:
                secs = float(item.get("seconds", item.get("t", 0)))
            except (TypeError, ValueError):
                continue
            if label and secs >= 0:
                out.append({"seconds": round(secs, 2), "label": label})
        elif isinstance(item, str):
            line = item.strip()
            if not line:
                continue
            # Match HH:MM:SS Label or MM:SS Label
            m = re.match(r"^(?:(\d{1,2}):)?(\d{1,2}):(\d{2})\s+(.+)$", line)
            if m:
                hrs = int(m.group(1) or 0)
                mins = int(m.group(2))
                secs_part = int(m.group(3))
                label = m.group(4).strip()[:120]
                if secs_part < 60 and label:
                    total = hrs * 3600 + mins * 60 + secs_part
                    out.append({"seconds": total, "label": label})
    out.sort(key=lambda c: c["seconds"])
    return out[:60]


def _serialize_video_row(row) -> dict[str, Any]:
    d = dict(row)
    try:
        chapters = json.loads(d.get("chapters_json") or "[]")
        if not isinstance(chapters, list):
            chapters = []
    except Exception:
        chapters = []
    tags_raw = str(d.get("tags") or "")
    tags_list = [t.strip() for t in tags_raw.split(",") if t.strip()]
    vid_id = int(d["id"])
    return {
        "id": vid_id,
        "rel_path": d.get("rel_path") or "",
        "filename": d.get("filename") or "",
        "title": d.get("title") or _humanize_title(d.get("filename") or ""),
        "description": d.get("description") or "",
        "category": (d.get("category") or "General").strip() or "General",
        "tags": tags_raw,
        "tags_list": tags_list,
        "chapters": chapters,
        "duration_seconds": d.get("duration_seconds"),
        "file_size": int(d.get("file_size") or 0),
        "file_size_label": _format_file_size(d.get("file_size") or 0),
        "file_mtime": float(d.get("file_mtime") or 0),
        "mime_type": d.get("mime_type") or "video/mp4",
        "has_poster": bool(d.get("has_poster")),
        "has_captions": bool(d.get("has_captions")),
        "is_pinned": bool(d.get("is_pinned")),
        "is_hidden": bool(d.get("is_hidden")),
        "is_available": bool(d.get("is_available")),
        "sort_order": int(d.get("sort_order") or 0),
        "view_count": int(d.get("view_count") or 0),
        "last_viewed_at": d.get("last_viewed_at") or "",
        "created_at": d.get("created_at") or "",
        "updated_at": d.get("updated_at") or "",
        "stream_url": f"/api/videos/{vid_id}/stream",
        "poster_url": f"/api/videos/{vid_id}/poster" if d.get("has_poster") else None,
        "captions_url": f"/api/videos/{vid_id}/captions.vtt" if d.get("has_captions") else None,
    }


def sync_video_library(conn, force: bool = False) -> dict[str, Any]:
    """Read-only scan of the configured video folder, upserting metadata in local SQLite."""
    _ensure_video_schema(conn)
    root_dir = get_video_library_root(conn)
    db_key = _conn_db_key(conn) or "default"
    cache_key = f"{db_key}|{os.path.normcase(os.path.abspath(root_dir))}"
    now_mono = time.monotonic()

    with _VIDEO_SYNC_LOCK:
        cached = _VIDEO_SYNC_CACHE.get(cache_key)
        if not force and cached and (now_mono - cached["ts"]) < SYNC_TTL_SECONDS:
            return dict(cached["result"])

        if not os.path.isdir(root_dir):
            # Drive-disconnect safety: do NOT mark existing DB rows missing when root is unreachable
            result = {
                "root_path": root_dir,
                "drive_reachable": False,
                "scanned_count": 0,
                "added_count": 0,
                "missing_count": 0,
                "unsupported_files": [],
                "synced_at": _now_str(),
            }
            _VIDEO_SYNC_CACHE[cache_key] = {"ts": now_mono, "result": result}
            return dict(result)

        discovered: dict[str, dict[str, Any]] = {}
        unsupported: list[dict[str, Any]] = []
        root_real = os.path.realpath(os.path.abspath(root_dir))

        for dirpath, dirnames, filenames in os.walk(root_real, followlinks=False):
            rel_dir = os.path.relpath(dirpath, root_real)
            depth = 0 if rel_dir == "." else rel_dir.count(os.sep) + 1
            # Prune hidden directories and enforce max depth
            dirnames[:] = sorted(
                d for d in dirnames if not d.startswith(".") and not d.startswith("~$")
            )
            if depth >= MAX_SCAN_DEPTH:
                dirnames[:] = []

            # Precompute stem map for fast sidecar lookup in this directory
            dir_files_lower = {f.lower(): f for f in filenames if not f.startswith(".") and not f.startswith("~$")}

            for fname in sorted(filenames):
                if fname.startswith(".") or fname.startswith("~$") or fname.lower() == "thumbs.db":
                    continue
                stem, ext = os.path.splitext(fname)
                ext_low = ext.lower()
                full_path = os.path.join(dirpath, fname)
                if not os.path.isfile(full_path) or not _is_safe_subpath(root_real, full_path):
                    continue

                rel_raw = fname if rel_dir == "." else os.path.join(rel_dir, fname)
                rel_norm = _normalize_rel_path(rel_raw)
                if not rel_norm:
                    continue

                if ext_low in UNSUPPORTED_VIDEO_ADVISORY_EXTS:
                    try:
                        fsize = os.path.getsize(full_path)
                    except OSError:
                        fsize = 0
                    unsupported.append({
                        "rel_path": rel_norm,
                        "filename": fname,
                        "ext": ext_low,
                        "file_size_label": _format_file_size(fsize),
                    })
                    continue

                if ext_low not in SUPPORTED_VIDEO_EXTS:
                    continue

                try:
                    st = os.stat(full_path)
                    file_size = int(st.st_size)
                    file_mtime = float(st.st_mtime)
                except OSError:
                    continue

                if file_size <= 0:
                    continue

                default_cat = "General"
                if "/" in rel_norm:
                    default_cat = rel_norm.split("/", 1)[0].strip() or "General"

                stem_low = stem.lower()
                has_poster = 1 if any((stem_low + pe) in dir_files_lower for pe in POSTER_EXTS) else 0
                has_captions = 1 if (stem_low + ".vtt") in dir_files_lower else 0

                discovered[rel_norm.lower()] = {
                    "rel_path": rel_norm,
                    "filename": fname,
                    "title": _humanize_title(fname),
                    "category": default_cat,
                    "file_size": file_size,
                    "file_mtime": file_mtime,
                    "mime_type": SUPPORTED_VIDEO_MIMES[ext_low],
                    "has_poster": has_poster,
                    "has_captions": has_captions,
                }

        existing_rows = conn.execute(
            "SELECT id, rel_path, file_size, file_mtime, has_poster, has_captions, is_available FROM training_videos"
        ).fetchall()
        existing_by_key = {str(r["rel_path"]).lower(): dict(r) for r in existing_rows}

        now_s = _now_str()
        added_count = 0
        changed = False

        for key_low, info in discovered.items():
            ex = existing_by_key.get(key_low)
            if not ex:
                conn.execute(
                    """
                    INSERT INTO training_videos (
                        rel_path, filename, title, description, category, tags, chapters_json,
                        file_size, file_mtime, mime_type, has_poster, has_captions,
                        is_pinned, is_hidden, is_available, sort_order, view_count, created_at, updated_at
                    ) VALUES (?, ?, ?, '', ?, '', '[]', ?, ?, ?, ?, ?, 0, 0, 1, 0, 0, ?, ?)
                    """,
                    (
                        info["rel_path"],
                        info["filename"],
                        info["title"],
                        info["category"],
                        info["file_size"],
                        info["file_mtime"],
                        info["mime_type"],
                        info["has_poster"],
                        info["has_captions"],
                        now_s,
                        now_s,
                    ),
                )
                added_count += 1
                changed = True
            else:
                needs_update = (
                    int(ex["file_size"] or 0) != info["file_size"]
                    or abs(float(ex["file_mtime"] or 0) - info["file_mtime"]) > 0.01
                    or int(ex["has_poster"] or 0) != info["has_poster"]
                    or int(ex["has_captions"] or 0) != info["has_captions"]
                    or int(ex["is_available"] or 0) != 1
                    or ex["rel_path"] != info["rel_path"]
                )
                if needs_update:
                    conn.execute(
                        """
                        UPDATE training_videos
                        SET rel_path = ?, filename = ?, file_size = ?, file_mtime = ?,
                            mime_type = ?, has_poster = ?, has_captions = ?, is_available = 1
                        WHERE id = ?
                        """,
                        (
                            info["rel_path"],
                            info["filename"],
                            info["file_size"],
                            info["file_mtime"],
                            info["mime_type"],
                            info["has_poster"],
                            info["has_captions"],
                            ex["id"],
                        ),
                    )
                    changed = True

        missing_count = 0
        for key_low, ex in existing_by_key.items():
            if key_low not in discovered:
                missing_count += 1
                if int(ex["is_available"] or 0) != 0:
                    conn.execute(
                        "UPDATE training_videos SET is_available = 0 WHERE id = ?",
                        (ex["id"],),
                    )
                    changed = True

        if changed:
            conn.commit()

        result = {
            "root_path": root_dir,
            "drive_reachable": True,
            "scanned_count": len(discovered),
            "added_count": added_count,
            "missing_count": missing_count,
            "unsupported_files": unsupported[:50],
            "synced_at": now_s,
        }
        _VIDEO_SYNC_CACHE[cache_key] = {"ts": now_mono, "result": result}
        return dict(result)


def list_videos(
    conn,
    *,
    include_hidden: bool = False,
    include_missing: bool = False,
    category: str = "",
    search: str = "",
    force_sync: bool = False,
) -> dict[str, Any]:
    """Return catalog payload, KPIs, categories, and sync diagnostics."""
    sync_info = sync_video_library(conn, force=force_sync)
    rows = conn.execute(
        """
        SELECT * FROM training_videos
        ORDER BY COALESCE(is_pinned, 0) DESC,
                 COALESCE(sort_order, 0) ASC,
                 LOWER(title) ASC,
                 id ASC
        """
    ).fetchall()
    all_items = [_serialize_video_row(r) for r in rows]

    staff_visible = [v for v in all_items if v["is_available"] and not v["is_hidden"]]
    all_categories = sorted({v["category"] for v in (all_items if include_hidden else staff_visible) if v["category"]})

    cat_filter = (category or "").strip()
    search_q = (search or "").strip().lower()

    filtered = []
    for v in all_items:
        if not include_missing and not v["is_available"]:
            continue
        if not include_hidden and v["is_hidden"]:
            continue
        if cat_filter and cat_filter.upper() != "ALL":
            if cat_filter.upper() == "PINNED":
                if not v["is_pinned"]:
                    continue
            elif v["category"].lower() != cat_filter.lower():
                continue
        if search_q:
            hay = " ".join([
                v["title"],
                v["category"],
                v["description"],
                v["tags"],
                v["filename"],
                v["rel_path"],
            ]).lower()
            if search_q not in hay:
                continue
        filtered.append(v)

    kpi = {
        "available_count": len(staff_visible),
        "category_count": len({v["category"] for v in staff_visible if v["category"]}),
        "pinned_count": sum(1 for v in staff_visible if v["is_pinned"]),
        "hidden_count": sum(1 for v in all_items if v["is_available"] and v["is_hidden"]),
        "missing_count": sum(1 for v in all_items if not v["is_available"]),
        "total_views": sum(v["view_count"] for v in staff_visible),
    }

    return {
        "videos": filtered,
        "categories": all_categories,
        "kpi": kpi,
        "root_path": sync_info["root_path"],
        "drive_reachable": sync_info["drive_reachable"],
        "synced_at": sync_info["synced_at"],
        "unsupported_files": sync_info["unsupported_files"] if include_hidden else [],
    }


def get_video_by_id(conn, video_id: int) -> dict[str, Any] | None:
    _ensure_video_schema(conn)
    row = conn.execute("SELECT * FROM training_videos WHERE id = ?", (int(video_id),)).fetchone()
    return _serialize_video_row(row) if row else None


def update_video_metadata(conn, video_id: int, payload: dict[str, Any], ip_address: str = "") -> dict[str, Any]:
    """Update Admin-editable metadata fields in local SQLite (never mutates I:\\ files)."""
    _ensure_video_schema(conn)
    existing = conn.execute("SELECT * FROM training_videos WHERE id = ?", (int(video_id),)).fetchone()
    if not existing:
        raise ValueError("Video record not found.")

    title = str(payload.get("title", existing["title"]) or "").strip()[:180]
    if not title:
        raise ValueError("Video title is required.")
    description = str(payload.get("description", existing["description"] or "") or "").strip()[:2000]
    category = str(payload.get("category", existing["category"] or "General") or "").strip()[:80] or "General"
    tags_val = payload.get("tags", existing["tags"] or "")
    if isinstance(tags_val, list):
        tags = ", ".join(str(t).strip() for t in tags_val if str(t).strip())[:400]
    else:
        tags = ", ".join(t.strip() for t in str(tags_val or "").split(",") if t.strip())[:400]

    if "chapters" in payload:
        chapters = parse_chapters_input(payload.get("chapters"))
    elif "chapters_text" in payload:
        chapters = parse_chapters_input(payload.get("chapters_text"))
    else:
        chapters = parse_chapters_input(existing["chapters_json"] or "[]")
    chapters_json = json.dumps(chapters)

    def _to_flag(val: Any, default: int) -> int:
        if val is None:
            return int(default or 0)
        if isinstance(val, bool):
            return 1 if val else 0
        return 1 if str(val).strip().lower() in ("1", "true", "yes", "on") else 0

    is_pinned = _to_flag(payload.get("is_pinned"), existing["is_pinned"])
    is_hidden = _to_flag(payload.get("is_hidden"), existing["is_hidden"])
    try:
        sort_order = int(payload.get("sort_order", existing["sort_order"] or 0) or 0)
    except (TypeError, ValueError):
        sort_order = int(existing["sort_order"] or 0)

    duration_seconds = existing["duration_seconds"]
    if "duration_seconds" in payload and payload.get("duration_seconds") not in (None, ""):
        try:
            d_val = float(payload.get("duration_seconds"))
            if d_val >= 0:
                duration_seconds = round(d_val, 2)
        except (TypeError, ValueError):
            pass

    now_s = _now_str()
    conn.execute(
        """
        UPDATE training_videos
        SET title = ?, description = ?, category = ?, tags = ?, chapters_json = ?,
            duration_seconds = ?, is_pinned = ?, is_hidden = ?, sort_order = ?, updated_at = ?
        WHERE id = ?
        """,
        (
            title,
            description,
            category,
            tags,
            chapters_json,
            duration_seconds,
            is_pinned,
            is_hidden,
            sort_order,
            now_s,
            int(video_id),
        ),
    )
    conn.commit()

    try:
        from admin_services import log_admin_action
        log_admin_action(
            conn,
            action="UPDATE_VIDEO_METADATA",
            module="TRAINING_VIDEOS",
            summary=f"Updated training video #{video_id} ({title})",
            details=f"category={category}, pinned={is_pinned}, hidden={is_hidden}, chapters={len(chapters)}",
            ip_address=ip_address,
        )
    except Exception:
        pass

    return get_video_by_id(conn, int(video_id))


def delete_missing_video_record(conn, video_id: int, ip_address: str = "") -> bool:
    """Delete a stale SQLite metadata row whose source file is no longer present on disk."""
    _ensure_video_schema(conn)
    row = conn.execute(
        "SELECT id, title, rel_path, is_available FROM training_videos WHERE id = ?",
        (int(video_id),),
    ).fetchone()
    if not row:
        raise ValueError("Video record not found.")
    if int(row["is_available"] or 0) != 0:
        raise ValueError("Cannot delete metadata while the video file still exists in the library folder. Hide it instead.")

    conn.execute("DELETE FROM training_videos WHERE id = ?", (int(video_id),))
    conn.commit()

    try:
        from admin_services import log_admin_action
        log_admin_action(
            conn,
            action="DELETE_MISSING_VIDEO_RECORD",
            module="TRAINING_VIDEOS",
            summary=f"Cleaned up missing training video #{video_id} ({row['title']})",
            details=f"rel_path={row['rel_path']}",
            ip_address=ip_address,
        )
    except Exception:
        pass
    return True


def clear_missing_video_records(conn, ip_address: str = "") -> int:
    """Bulk-delete all stale SQLite metadata rows whose files are missing from disk (never touches disk)."""
    _ensure_video_schema(conn)
    cur = conn.execute("DELETE FROM training_videos WHERE COALESCE(is_available, 0) = 0")
    deleted_count = int(cur.rowcount or 0)
    conn.commit()
    if deleted_count > 0:
        try:
            from admin_services import log_admin_action
            log_admin_action(
                conn,
                action="CLEAR_MISSING_VIDEO_RECORDS",
                module="TRAINING_VIDEOS",
                summary=f"Cleared {deleted_count} missing training video record(s)",
                details=f"deleted_count={deleted_count}",
                ip_address=ip_address,
            )
        except Exception:
            pass
    return deleted_count


def record_video_view(conn, video_id: int, duration_seconds: float | None = None) -> int:
    """Increment lightweight view count and optionally backfill client-detected video duration."""
    _ensure_video_schema(conn)
    now_s = _now_str()
    if duration_seconds is not None and duration_seconds > 0:
        conn.execute(
            """
            UPDATE training_videos
            SET view_count = COALESCE(view_count, 0) + 1,
                last_viewed_at = ?,
                duration_seconds = COALESCE(duration_seconds, ?)
            WHERE id = ?
            """,
            (now_s, round(float(duration_seconds), 2), int(video_id)),
        )
    else:
        conn.execute(
            """
            UPDATE training_videos
            SET view_count = COALESCE(view_count, 0) + 1,
                last_viewed_at = ?
            WHERE id = ?
            """,
            (now_s, int(video_id)),
        )
    conn.commit()
    row = conn.execute("SELECT view_count FROM training_videos WHERE id = ?", (int(video_id),)).fetchone()
    return int(row["view_count"]) if row else 0
