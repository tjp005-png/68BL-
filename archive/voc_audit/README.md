# Archived Module: VOC Files vs. Schedule Audit (`/voc_audit`)

- **Archived Date:** 2026-12-01
- **Reason:** Unused legacy audit screen — archived per operations request.
- **Files Preserved Here:**
  - `voc_audit.html` — Former Jinja2 template (moved from `templates/voc_audit.html`).
  - `voc_audit_route.py.txt` — Former Flask route (`@reports_bp.route('/voc_audit')`) and `_scan_voc_audit_files()` helper (moved from `routes_reports.py`). Saved with `.txt` extension so it is never imported or executed by unit tests or PyInstaller.

## Shared Code Retained in Production
The following helpers remain active in `routes_reports.py` because `/reports` and `excel_exports.py` still depend on them:
- `is_valid_profile_entry(prof)`
- `_VOC_CACHE_LOCK`, `_DAILY_VOC_COUNT_CACHE`, `_DAILY_VOC_COUNT_TTL`
- `_get_daily_voc_actual_counts(selected_date)`

## How to Restore
1. Copy `voc_audit.html` back into `templates/voc_audit.html`.
2. Paste `voc_audit_route.py.txt` back into `routes_reports.py` directly beneath `_DAILY_VOC_COUNT_TTL`.
3. Re-add a `"voc_audit"` module entry under `DEFAULT_NAV_MODULES` in `admin_services.py`.
