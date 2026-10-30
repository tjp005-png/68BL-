from datetime import date
from flask import Blueprint, jsonify, render_template, request, send_file

from lab_inventory_services import (
    adjust_item_stock,
    export_lab_inventory_excel,
    get_audit_history,
    get_lab_inventory_dashboard_data,
    import_lab_inventory_excel,
    update_inline_item_dates,
    update_item_stock_policy,
    upsert_lab_item,
    upsert_or_transition_lot,
    verify_zone_count,
)

lab_inventory_bp = Blueprint("lab_inventory_bp", __name__)


@lab_inventory_bp.route("/lab/inventory")
def lab_inventory_page():
    dashboard_data = get_lab_inventory_dashboard_data()
    return render_template("lab_inventory.html", initial_data=dashboard_data)


@lab_inventory_bp.route("/api/lab/inventory", methods=["GET"])
def api_get_lab_inventory():
    try:
        data = get_lab_inventory_dashboard_data()
        return jsonify({"success": True, **data})
    except Exception as exc:
        return jsonify({"success": False, "error": str(exc)}), 500


@lab_inventory_bp.route("/api/lab/inventory/adjust", methods=["POST"])
def api_adjust_lab_inventory():
    payload = request.get_json(silent=True) or {}
    try:
        item_id = int(payload.get("item_id"))
        mode = (payload.get("mode") or "delta").strip().lower()
        value = float(payload.get("value", 0))
        updated_item = adjust_item_stock(
            item_id=item_id,
            mode=mode,
            value=value,
            chemist_initials=payload.get("chemist_initials") or "",
            action_type=payload.get("action_type") or "",
            lot_number=payload.get("lot_number") or "",
            bottle_label=payload.get("bottle_label") or "",
            opened_date=payload.get("opened_date") or "",
            expiration_date=payload.get("expiration_date") or "",
            reason_notes=payload.get("reason_notes") or "",
        )
        fresh = get_lab_inventory_dashboard_data()
        return jsonify({"success": True, "item": updated_item, "kpi": fresh["kpi"]})
    except Exception as exc:
        return jsonify({"success": False, "error": str(exc)}), 400


@lab_inventory_bp.route("/api/lab/inventory/stock_policy", methods=["POST"])
def api_update_lab_stock_policy():
    payload = request.get_json(silent=True) or {}
    try:
        item_id = int(payload.get("item_id"))
        action = payload.get("action") or payload.get("transition") or ""
        updated_item = update_item_stock_policy(
            item_id=item_id,
            action=action,
            chemist_initials=payload.get("chemist_initials") or "",
        )
        fresh = get_lab_inventory_dashboard_data()
        return jsonify({"success": True, "item": updated_item, "kpi": fresh["kpi"]})
    except Exception as exc:
        return jsonify({"success": False, "error": str(exc)}), 400


@lab_inventory_bp.route("/api/lab/inventory/inline_dates", methods=["POST"])
def api_inline_lab_dates():
    payload = request.get_json(silent=True) or {}
    try:
        item_id = int(payload.get("item_id"))
        updated_item = update_inline_item_dates(
            item_id=item_id,
            expiration_date=payload.get("expiration_date"),
            opened_date=payload.get("opened_date"),
            chemist_initials=payload.get("chemist_initials") or "",
        )
        fresh = get_lab_inventory_dashboard_data()
        return jsonify({"success": True, "item": updated_item, "kpi": fresh["kpi"]})
    except Exception as exc:
        return jsonify({"success": False, "error": str(exc)}), 400


@lab_inventory_bp.route("/api/lab/inventory/verify_zone", methods=["POST"])
def api_verify_lab_zone():
    payload = request.get_json(silent=True) or {}
    try:
        count = verify_zone_count(
            lab_zone=payload.get("lab_zone") or "ALL",
            chemist_initials=payload.get("chemist_initials") or "",
            item_ids=payload.get("item_ids"),
        )
        fresh = get_lab_inventory_dashboard_data()
        return jsonify({"success": True, "verified_count": count, "items": fresh["items"], "kpi": fresh["kpi"]})
    except Exception as exc:
        return jsonify({"success": False, "error": str(exc)}), 400


@lab_inventory_bp.route("/api/lab/inventory/item", methods=["POST"])
def api_upsert_lab_item():
    payload = request.get_json(silent=True) or {}
    try:
        updated_item = upsert_lab_item(payload, chemist_initials=payload.get("chemist_initials") or "")
        fresh = get_lab_inventory_dashboard_data()
        return jsonify({"success": True, "item": updated_item, "items": fresh["items"], "kpi": fresh["kpi"]})
    except Exception as exc:
        return jsonify({"success": False, "error": str(exc)}), 400


@lab_inventory_bp.route("/api/lab/inventory/lot", methods=["POST"])
def api_upsert_lab_lot():
    payload = request.get_json(silent=True) or {}
    try:
        updated_item = upsert_or_transition_lot(payload, chemist_initials=payload.get("chemist_initials") or "")
        fresh = get_lab_inventory_dashboard_data()
        return jsonify({"success": True, "item": updated_item, "kpi": fresh["kpi"]})
    except Exception as exc:
        return jsonify({"success": False, "error": str(exc)}), 400


@lab_inventory_bp.route("/api/lab/inventory/audit", methods=["GET"])
def api_get_lab_audit():
    try:
        item_id = request.args.get("item_id", type=int)
        limit = request.args.get("limit", default=150, type=int)
        logs = get_audit_history(limit=limit, item_id=item_id)
        return jsonify({"success": True, "logs": logs})
    except Exception as exc:
        return jsonify({"success": False, "error": str(exc)}), 500


@lab_inventory_bp.route("/api/lab/inventory/import_excel", methods=["POST"])
def api_import_lab_excel():
    if "file" not in request.files or not request.files["file"].filename:
        return jsonify({"success": False, "error": "Please select an Excel (.xlsx) workbook to import."}), 400
    try:
        file_bytes = request.files["file"].read()
        initials = request.form.get("chemist_initials") or ""
        res = import_lab_inventory_excel(file_bytes, chemist_initials=initials)
        fresh = get_lab_inventory_dashboard_data()
        return jsonify({"success": True, **res, "items": fresh["items"], "kpi": fresh["kpi"]})
    except Exception as exc:
        return jsonify({"success": False, "error": str(exc)}), 400


@lab_inventory_bp.route("/api/lab/inventory/export_excel", methods=["GET"])
def api_export_lab_excel():
    stream = export_lab_inventory_excel()
    filename = f"68BL_Lab_Inventory_{date.today().isoformat()}.xlsx"
    return send_file(
        stream,
        as_attachment=True,
        download_name=filename,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
