"""Comprehensive unit and integration tests for the 68BL Administrator Portal (/admin)."""

import os
import shutil
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta

os.environ["TESTING"] = "True"


class TestAdminPortal(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp_dir = tempfile.TemporaryDirectory()
        cls.db_path = os.path.join(cls.tmp_dir.name, "unit_test_admin.db")
        cls.backup_dir = os.path.join(cls.tmp_dir.name, "backups")
        cls.i_drive_dir = os.path.join(cls.tmp_dir.name, "i_drive")

        cls.prev_env_db = os.environ.get("DB_PATH")
        cls.prev_env_pwd = os.environ.get("BACKUP_ADMIN_PASSWORD")
        os.environ["DB_PATH"] = cls.db_path
        os.environ.pop("BACKUP_ADMIN_PASSWORD", None)

        import shared_state
        cls.prev_shared_db = shared_state.DB_PATH
        cls.prev_shared_uploads = shared_state.UPLOADS_DIR
        shared_state.DB_PATH = cls.db_path
        shared_state.UPLOADS_DIR = os.path.join(cls.tmp_dir.name, "uploads")
        os.makedirs(shared_state.UPLOADS_DIR, exist_ok=True)

        import app as app_mod
        import routes_backups

        cls.app_mod = app_mod
        cls.routes_backups = routes_backups
        cls.prev_rb_db = routes_backups.DB_PATH
        cls.prev_rb_backup_dir = routes_backups.BACKUP_DIR
        cls.prev_rb_i_drive = routes_backups.I_DRIVE_DIR
        cls.prev_rb_uploads = routes_backups.I_DRIVE_UPLOADS_DIR
        cls.prev_rb_secondary = routes_backups.SECONDARY_BACKUP_DIR

        routes_backups.DB_PATH = cls.db_path
        routes_backups.BACKUP_DIR = cls.backup_dir
        routes_backups.I_DRIVE_DIR = cls.i_drive_dir
        routes_backups.I_DRIVE_UPLOADS_DIR = os.path.join(cls.i_drive_dir, "uploads_backup")
        routes_backups.SECONDARY_BACKUP_DIR = os.path.join(cls.tmp_dir.name, "secondary_backups")

        cls.flask_app = app_mod.app
        cls.flask_app.config["TESTING"] = True
        cls.client = cls.flask_app.test_client()

        app_mod.upgrade_db()

    @classmethod
    def tearDownClass(cls):
        import shared_state
        shared_state.DB_PATH = cls.prev_shared_db
        shared_state.UPLOADS_DIR = cls.prev_shared_uploads
        cls.routes_backups.DB_PATH = cls.prev_rb_db
        cls.routes_backups.BACKUP_DIR = cls.prev_rb_backup_dir
        cls.routes_backups.I_DRIVE_DIR = cls.prev_rb_i_drive
        cls.routes_backups.I_DRIVE_UPLOADS_DIR = cls.prev_rb_uploads
        cls.routes_backups.SECONDARY_BACKUP_DIR = cls.prev_rb_secondary

        if cls.prev_env_db is None:
            os.environ.pop("DB_PATH", None)
        else:
            os.environ["DB_PATH"] = cls.prev_env_db
        if cls.prev_env_pwd is None:
            os.environ.pop("BACKUP_ADMIN_PASSWORD", None)
        else:
            os.environ["BACKUP_ADMIN_PASSWORD"] = cls.prev_env_pwd
        try:
            cls.tmp_dir.cleanup()
        except Exception:
            pass

    def _login(self, password=None):
        pwd = password or "CleanHarbors2026!"
        return self.client.post("/admin/login", data={"password": pwd}, follow_redirects=False)

    def _logout(self):
        return self.client.post("/admin/logout", follow_redirects=False)

    def test_01_auth_redirect_login_and_shared_session(self):
        """Unauthenticated /admin redirects to /admin/login; API returns 401; login unlocks /admin & /backups."""
        self._logout()

        # Page redirect
        res = self.client.get("/admin", follow_redirects=False)
        self.assertEqual(res.status_code, 302)
        self.assertIn("/admin/login", res.headers["Location"])

        # API requires auth
        api_res = self.client.post("/api/admin/pad-conditions", json={"mode": "AUTO"})
        self.assertEqual(api_res.status_code, 401)
        home_api_res = self.client.post("/api/home/safety-bulletin", json={"bulletin": "Unauthorized edit"})
        self.assertEqual(home_api_res.status_code, 401)

        # Bad password fails and records LOGIN_FAILED audit
        bad = self.client.post("/admin/login", data={"password": "wrong-password"}, follow_redirects=True)
        self.assertEqual(bad.status_code, 200)
        self.assertIn("Incorrect admin password", bad.get_data(as_text=True))

        # Good password unlocks both /admin and /backups
        ok = self._login("CleanHarbors2026!")
        self.assertEqual(ok.status_code, 302)
        self.assertTrue(ok.headers["Location"].endswith("/admin"))

        portal = self.client.get("/admin")
        self.assertEqual(portal.status_code, 200)
        portal_html = portal.get_data(as_text=True)
        self.assertIn("Administrator Portal", portal_html)
        self.assertIn("Backups &amp; Recovery", portal_html)
        self.assertIn("Safety Bulletins &amp; Topics", portal_html)
        self.assertIn("Pad Conditions", portal_html)
        self.assertIn("Email Digest &amp; Alerts", portal_html)
        self.assertIn("System Health &amp; Logs", portal_html)
        self.assertIn("Security &amp; Audit Log", portal_html)

        backups_res = self.client.get("/backups", follow_redirects=False)
        self.assertEqual(backups_res.status_code, 302)
        self.assertIn("/admin?tab=backups", backups_res.headers["Location"])
        backups_follow = self.client.get("/backups", follow_redirects=True)
        self.assertEqual(backups_follow.status_code, 200)
        self.assertIn("Database Backups", backups_follow.get_data(as_text=True))

        # Safe next URL rejects external open redirects
        self._logout()
        redir_attack = self.client.post(
            "/admin/login?next=https://evil.example/phish",
            data={"password": "CleanHarbors2026!"},
            follow_redirects=False,
        )
        self.assertEqual(redir_attack.status_code, 302)
        self.assertNotIn("evil.example", redir_attack.headers["Location"])

    def test_02_safety_bulletins_crud_severity_expiry_and_home_rendering(self):
        """Admins can create/edit/pin/expire/delete multi-bulletins and changes reflect on /."""
        self._login()

        # Create CRITICAL pinned bulletin
        res_crit = self.client.post(
            "/api/admin/bulletins",
            json={
                "title": "High Wind Alert",
                "message": "35 mph gusts — pause dusty bulk dumping on Cell 35.",
                "severity": "CRITICAL",
                "is_pinned": True,
                "is_active": True,
                "expires_at": "",
            },
        )
        self.assertEqual(res_crit.status_code, 200)
        crit_id = res_crit.get_json()["bulletin"]["id"]

        # Create already-expired bulletin (must NOT appear on /)
        past_dt = (datetime.now() - timedelta(hours=2)).strftime("%Y-%m-%d %H:%M")
        res_exp = self.client.post(
            "/api/admin/bulletins",
            json={
                "title": "Old Notice",
                "message": "EXPIRED_BULLETIN_SHOULD_NOT_SHOW",
                "severity": "INFO",
                "is_pinned": False,
                "is_active": True,
                "expires_at": past_dt,
            },
        )
        self.assertEqual(res_exp.status_code, 200)
        exp_id = res_exp.get_json()["bulletin"]["id"]

        # Home page renders active CRITICAL bulletin and hides expired bulletin
        home_html = self.client.get("/").get_data(as_text=True)
        self.assertIn("35 mph gusts — pause dusty bulk dumping on Cell 35.", home_html)
        self.assertIn("[CRITICAL]", home_html)
        self.assertNotIn("EXPIRED_BULLETIN_SHOULD_NOT_SHOW", home_html)

        # Delete created bulletins
        self.assertEqual(self.client.post(f"/api/admin/bulletins/{crit_id}/delete").status_code, 200)
        self.assertEqual(self.client.post(f"/api/admin/bulletins/{exp_id}/delete").status_code, 200)

    def test_03_tailgate_topics_crud_pin_and_ppe_chips(self):
        """Default 6 tailgate topics are seeded; admin can add, pin today's topic, edit PPE chips, and see them on /."""
        self._login()

        # Verify default 6 topics seeded
        list_res = self.client.get("/api/admin/tailgate-topics")
        self.assertEqual(list_res.status_code, 200)
        self.assertGreaterEqual(len(list_res.get_json()["topics"]), 6)

        # Add a custom topic and pin it as today's featured topic
        add_res = self.client.post(
            "/api/admin/tailgate-topics",
            json={
                "title": "NORM Radiation Screening Protocol Refresher",
                "body": "Verify handheld radiation meters are calibrated prior to checking CNON inbound loads.",
                "category": "NORM / Rad",
                "is_active": True,
                "is_featured": True,
            },
        )
        self.assertEqual(add_res.status_code, 200)
        tid = add_res.get_json()["topic"]["id"]

        # Update PPE chips
        chip_res = self.client.post(
            "/api/admin/safety-chips",
            json={"chips": ["Hard Hat Required", "Rad Meter Checked", "Spotter Active"]},
        )
        self.assertEqual(chip_res.status_code, 200)

        # Home page renders the pinned topic and updated PPE chips
        home_html = self.client.get("/").get_data(as_text=True)
        self.assertIn("NORM Radiation Screening Protocol Refresher", home_html)
        self.assertIn("Rad Meter Checked", home_html)

        # Unpin and delete topic
        self.assertEqual(
            self.client.post(f"/api/admin/tailgate-topics/{tid}/feature", json={"featured": False}).status_code,
            200,
        )
        self.assertEqual(self.client.post(f"/api/admin/tailgate-topics/{tid}/delete").status_code, 200)

    def test_04_pad_conditions_manual_override_zones_and_auto_expiry(self):
        """Manual Pad Override + 4-Zone statuses render on /; expired overrides auto-revert to AUTO."""
        self._login()

        future_dt = (datetime.now() + timedelta(hours=6)).strftime("%Y-%m-%d %H:%M")
        res = self.client.post(
            "/api/admin/pad-conditions",
            json={
                "mode": "MANUAL",
                "overall_status": "MUDDY_WET",
                "advisory_note": "Wet clay on Cell 35 haul road — 10 mph max.",
                "expires_at": future_dt,
                "zones": {
                    "receiving_pad": {"status": "OPEN", "note": "Normal traffic"},
                    "unit35_landfill": {"status": "RESTRICTED", "note": "Escort required"},
                    "stu_pad": {"status": "CAUTION", "note": "Standing water bay 2"},
                    "unit31_ponds": {"status": "CLOSED", "note": "Maintenance"},
                },
            },
        )
        self.assertEqual(res.status_code, 200)
        pc = res.get_json()["pad_conditions"]
        self.assertEqual(pc["effective_mode"], "MANUAL")
        self.assertEqual(pc["zones"]["unit35_landfill"]["status"], "RESTRICTED")
        self.assertEqual(pc["zones"]["unit31_ponds"]["status"], "CLOSED")

        # Verify Home Page renders Manual Override badge, Advisory Note, and zone statuses
        home_html = self.client.get("/").get_data(as_text=True)
        self.assertIn("MUDDY / WET FACILITY CONDITIONS (ADMIN)", home_html)
        self.assertIn("FACILITY ADVISORY:", home_html)
        self.assertIn("Wet clay on Cell 35 haul road — 10 mph max.", home_html)
        self.assertIn("Escort required", home_html)
        self.assertIn("RESTRICTED", home_html)
        self.assertIn("CLOSED", home_html)

        # Save an already-expired manual override -> effective_mode must auto-revert to AUTO
        past_dt = (datetime.now() - timedelta(hours=1)).strftime("%Y-%m-%d %H:%M")
        res_exp = self.client.post(
            "/api/admin/pad-conditions",
            json={
                "mode": "MANUAL",
                "overall_status": "CLOSED",
                "advisory_note": "SHOULD_EXPIRE_NOTE",
                "expires_at": past_dt,
                "zones": {
                    "receiving_pad": {"status": "OPEN", "note": ""},
                    "unit35_landfill": {"status": "OPEN", "note": ""},
                    "stu_pad": {"status": "OPEN", "note": ""},
                    "unit31_ponds": {"status": "OPEN", "note": ""},
                },
            },
        )
        self.assertEqual(res_exp.status_code, 200)
        pc_exp = res_exp.get_json()["pad_conditions"]
        self.assertEqual(pc_exp["effective_mode"], "AUTO")
        self.assertTrue(pc_exp["override_expired"])
        self.assertEqual(pc_exp["advisory_note"], "")

        # Reset endpoint restores AUTO + all OPEN
        res_reset = self.client.post("/api/admin/pad-conditions/reset")
        self.assertEqual(res_reset.status_code, 200)
        self.assertEqual(res_reset.get_json()["pad_conditions"]["effective_mode"], "AUTO")

    def test_05_email_settings_system_health_and_logs(self):
        """Email digest recipients persist and feed /api/eod_digest/preview; health & logs endpoints work."""
        self._login()

        # Invalid email rejected
        bad_res = self.client.post(
            "/api/admin/email-settings",
            json={"recipients": "not-an-email", "enabled": True},
        )
        self.assertEqual(bad_res.status_code, 400)

        # Valid recipients saved
        save_res = self.client.post(
            "/api/admin/email-settings",
            json={"recipients": "ops.lead@cleanharbors.com; lab.mgr@cleanharbors.com", "enabled": False},
        )
        self.assertEqual(save_res.status_code, 200)
        es = save_res.get_json()["email_settings"]
        self.assertEqual(es["recipients"], "ops.lead@cleanharbors.com, lab.mgr@cleanharbors.com")
        self.assertFalse(es["enabled"])

        # Reports digest preview picks up new default recipients
        prev_res = self.client.get("/api/eod_digest/preview")
        self.assertEqual(prev_res.status_code, 200)
        self.assertEqual(prev_res.get_json()["default_recipients"], "ops.lead@cleanharbors.com, lab.mgr@cleanharbors.com")

        # System health & log endpoints
        h_res = self.client.get("/api/admin/system/health")
        self.assertEqual(h_res.status_code, 200)
        health = h_res.get_json()["health"]
        self.assertTrue(health["database"]["exists"])
        self.assertGreater(len(health["tables"]), 5)

        log_res = self.client.get("/api/admin/logs/app")
        self.assertEqual(log_res.status_code, 200)
        self.assertEqual(log_res.get_json()["log"]["kind"], "app")

    def test_06_password_rotation_and_audit_log(self):
        """Admins can rotate the shared password to a salted hash in SQLite and audit logs capture events."""
        self._login("CleanHarbors2026!")

        # Wrong current password rejected
        bad_cur = self.client.post(
            "/api/admin/security/change-password",
            json={
                "current_password": "wrong",
                "new_password": "NewSecurePassword2026!",
                "confirm_password": "NewSecurePassword2026!",
            },
        )
        self.assertEqual(bad_cur.status_code, 400)

        # Short password rejected
        short_pwd = self.client.post(
            "/api/admin/security/change-password",
            json={
                "current_password": "CleanHarbors2026!",
                "new_password": "short",
                "confirm_password": "short",
            },
        )
        self.assertEqual(short_pwd.status_code, 400)

        # Valid password change succeeds
        ok_chg = self.client.post(
            "/api/admin/security/change-password",
            json={
                "current_password": "CleanHarbors2026!",
                "new_password": "NewSecurePassword2026!",
                "confirm_password": "NewSecurePassword2026!",
            },
        )
        self.assertEqual(ok_chg.status_code, 200)
        self.assertEqual(ok_chg.get_json()["password_info"]["source"], "DB_HASH")

        # Sign out, old password fails, new password succeeds on both /admin/login and /backups/login
        self._logout()
        old_attempt = self.client.post("/admin/login", data={"password": "CleanHarbors2026!"})
        self.assertEqual(old_attempt.status_code, 200)
        self.assertIn("Incorrect admin password", old_attempt.get_data(as_text=True))

        new_attempt = self._login("NewSecurePassword2026!")
        self.assertEqual(new_attempt.status_code, 302)

        # Audit log contains recorded events and supports module filtering
        audit_res = self.client.get("/api/admin/audit-log?module=SECURITY")
        self.assertEqual(audit_res.status_code, 200)
        sec_logs = audit_res.get_json()["logs"]
        self.assertTrue(any(e["action"] == "PASSWORD_CHANGED" and e["actor"] == "Admin" for e in sec_logs))

        all_audit = self.client.get("/api/admin/audit-log?module=ALL")
        self.assertEqual(all_audit.status_code, 200)
        all_actions = {e["action"] for e in all_audit.get_json()["logs"]}
        self.assertIn("LOGIN_SUCCESS", all_actions)
        self.assertIn("LOGIN_FAILED", all_actions)
        self.assertIn("PAD_CONDITIONS_UPDATED", all_actions)

        # Backup created via /backups/create with redirect_to=admin redirects back to /admin?tab=backups
        bk_res = self.client.post("/backups/create", data={"redirect_to": "admin"}, follow_redirects=False)
        self.assertEqual(bk_res.status_code, 302)
        self.assertIn("/admin?tab=backups", bk_res.headers["Location"])

    def test_07_modules_navigation_toggle_move_and_admin_preview(self):
        self._login("NewSecurePassword2026!")

        # 1. Admin Modules & Navigation tab loads with STU & Landfill department
        page_res = self.client.get("/admin?tab=modules")
        self.assertEqual(page_res.status_code, 200)
        page_html = page_res.get_data(as_text=True)
        self.assertIn("Modules &amp; Navigation", page_html)
        self.assertIn("Portal Modules &amp; Sidebar Navigation Manager", page_html)
        self.assertIn("STU &amp; Landfill", page_html)
        self.assertNotIn("/departments/landfill", page_html)

        # 2. Default API payload puts STU modules in stu_landfill and Schedule/Yellow Entry in lab
        get_res = self.client.get("/api/admin/navigation")
        self.assertEqual(get_res.status_code, 200)
        nav = get_res.get_json()["navigation"]
        mods_by_key = {m["key"]: m for m in nav["modules"]}
        self.assertEqual(mods_by_key["stu_hub"]["department"], "stu_landfill")
        self.assertEqual(mods_by_key["stu_sampling"]["department"], "stu_landfill")
        self.assertEqual(mods_by_key["stu_audit_trail"]["department"], "stu_landfill")
        self.assertEqual(mods_by_key["schedule"]["department"], "lab")
        self.assertEqual(mods_by_key["yellow_entry"]["department"], "lab")

        # 3. Disable Truck Receiving, Lab Inventory, Compliance, and Safety, move yellow_entry -> stu_landfill, and attempt to disable admin
        updated_mods = []
        for m in nav["modules"]:
            item = {"key": m["key"], "department": m["department"], "enabled": m["enabled"], "order": m["order"]}
            if m["key"] in ("dept_receiving", "receiving_log", "lab_inventory", "compliance", "safety"):
                item["enabled"] = False
            elif m["key"] == "yellow_entry":
                item["department"] = "stu_landfill"
            elif m["key"] == "admin":
                item["enabled"] = False
            updated_mods.append(item)

        save_res = self.client.post(
            "/api/admin/navigation",
            json={"default_home": "/", "modules": updated_mods},
        )
        self.assertEqual(save_res.status_code, 200)
        saved_nav = save_res.get_json()["navigation"]
        saved_by_key = {m["key"]: m for m in saved_nav["modules"]}
        self.assertTrue(saved_by_key["admin"]["enabled"])  # Permanently locked ON
        self.assertFalse(saved_by_key["dept_receiving"]["enabled"])
        self.assertFalse(saved_by_key["receiving_log"]["enabled"])
        self.assertEqual(saved_by_key["yellow_entry"]["department"], "stu_landfill")

        # 4. Sidebar hides Truck Receiving completely and renders Yellow Entry inside STU & Landfill
        stu_html = self.client.get("/stu/hub").get_data(as_text=True)
        self.assertNotIn('data-dept-key="receiving"', stu_html)
        self.assertNotIn('href="/receiving"', stu_html)
        self.assertIn('data-dept-key="stu_landfill"', stu_html)
        stu_section = stu_html.split('data-dept-key="stu_landfill"', 1)[1].split('data-dept-key="', 1)[0]
        self.assertIn("/yellow_entry", stu_section)

        # 5. Logged-in Admin can preview disabled Truck Receiving with banner
        admin_preview = self.client.get("/receiving")
        self.assertEqual(admin_preview.status_code, 200)
        preview_html = admin_preview.get_data(as_text=True)
        self.assertIn("HIDDEN MODULE — ADMIN PREVIEW", preview_html)
        self.assertIn('id="hiddenModuleAdminBanner"', preview_html)

        # 6. Signed-out visitor is redirected from hidden page URLs & blocked on hidden write APIs
        self._logout()
        anon_recv = self.client.get("/receiving", follow_redirects=False)
        self.assertEqual(anon_recv.status_code, 302)
        self.assertEqual(anon_recv.headers["Location"], "/")

        anon_dept = self.client.get("/departments/receiving", follow_redirects=False)
        self.assertEqual(anon_dept.status_code, 302)
        self.assertEqual(anon_dept.headers["Location"], "/")

        anon_api = self.client.post("/api/receiving/create", json={})
        self.assertEqual(anon_api.status_code, 403)

        # Hidden module write APIs for Lab Inventory, Compliance/DTSC, and Safety/SDS are also blocked (403)
        self.assertEqual(self.client.post("/api/lab/inventory/adjust", json={}).status_code, 403)
        self.assertEqual(self.client.post("/api/compliance/dtsc/item/1", json={}).status_code, 403)
        self.assertEqual(self.client.post("/api/safety/sds/item", json={}).status_code, 403)

        # Health endpoint always remains accessible (200) regardless of hidden modules
        self.assertEqual(self.client.get("/api/health").status_code, 200)

        # 7. Sign back in, reset defaults, verify Truck Receiving returns & audit logs recorded
        self._login("NewSecurePassword2026!")
        reset_res = self.client.post("/api/admin/navigation/reset")
        self.assertEqual(reset_res.status_code, 200)
        reset_nav = reset_res.get_json()["navigation"]
        reset_by_key = {m["key"]: m for m in reset_nav["modules"]}
        self.assertTrue(reset_by_key["receiving_log"]["enabled"])
        self.assertEqual(reset_by_key["yellow_entry"]["department"], "lab")

        nav_audit = self.client.get("/api/admin/audit-log?module=NAVIGATION").get_json()["logs"]
        nav_actions = {e["action"] for e in nav_audit}
        self.assertIn("NAVIGATION_UPDATED", nav_actions)
        self.assertIn("NAVIGATION_RESET", nav_actions)


if __name__ == "__main__":
    unittest.main()
