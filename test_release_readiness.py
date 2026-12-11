"""Release-readiness tests: :5002 sandbox isolation, phased rollout defaults, and Recently Deleted restore bin."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from datetime import date

os.environ["TESTING"] = "True"


class TestReleaseReadiness(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp_dir = tempfile.TemporaryDirectory()
        cls.db_path = os.path.join(cls.tmp_dir.name, "unit_release_readiness.db")
        cls.backup_dir = os.path.join(cls.tmp_dir.name, "backups")
        cls.i_drive_dir = os.path.join(cls.tmp_dir.name, "i_drive")

        cls.prev_env = {
            "DB_PATH": os.environ.get("DB_PATH"),
            "PORT": os.environ.get("PORT"),
            "BACKUP_ADMIN_PASSWORD": os.environ.get("BACKUP_ADMIN_PASSWORD"),
            "FORCE_PHASED_NAV_DEFAULTS": os.environ.get("FORCE_PHASED_NAV_DEFAULTS"),
        }
        os.environ["DB_PATH"] = cls.db_path
        os.environ.pop("BACKUP_ADMIN_PASSWORD", None)
        os.environ.pop("FORCE_PHASED_NAV_DEFAULTS", None)

        import shared_state
        cls.shared_state = shared_state
        cls.prev_shared_db = shared_state.DB_PATH
        cls.prev_shared_uploads = shared_state.UPLOADS_DIR
        shared_state.DB_PATH = cls.db_path
        shared_state.UPLOADS_DIR = os.path.join(cls.tmp_dir.name, "uploads")
        os.makedirs(shared_state.UPLOADS_DIR, exist_ok=True)

        import admin_services
        import app as app_mod
        import routes_backups

        cls.admin_services = admin_services
        cls.app_mod = app_mod
        cls.routes_backups = routes_backups

        cls.prev_rb = {
            "DB_PATH": routes_backups.DB_PATH,
            "BACKUP_DIR": routes_backups.BACKUP_DIR,
            "_INITIAL_BACKUP_DIR": routes_backups._INITIAL_BACKUP_DIR,
            "I_DRIVE_DIR": routes_backups.I_DRIVE_DIR,
            "I_DRIVE_UPLOADS_DIR": routes_backups.I_DRIVE_UPLOADS_DIR,
            "SECONDARY_BACKUP_DIR": routes_backups.SECONDARY_BACKUP_DIR,
        }
        routes_backups.DB_PATH = cls.db_path
        routes_backups.BACKUP_DIR = cls.backup_dir
        routes_backups.I_DRIVE_DIR = cls.i_drive_dir
        routes_backups.I_DRIVE_UPLOADS_DIR = os.path.join(cls.i_drive_dir, "uploads_backup")
        routes_backups.SECONDARY_BACKUP_DIR = os.path.join(cls.tmp_dir.name, "secondary_backups")

        cls.flask_app = app_mod.app
        cls.flask_app.config["TESTING"] = True
        cls.client = cls.flask_app.test_client()

        app_mod.upgrade_db(force=True)
        cls._seed_base_profile()

    @classmethod
    def _seed_base_profile(cls):
        from database import get_db_connection
        with closing(get_db_connection()) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO profiles
                    (profile_number, generator, waste_description, win_code, voc_percentage, status)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                ("TESTPROF1", "ACME GENERATOR", "SOLID WASTE", "CBP", 12.0, "ACTIVE"),
            )
            conn.commit()

    @classmethod
    def tearDownClass(cls):
        os.environ.pop("FORCE_PHASED_NAV_DEFAULTS", None)
        for k, v in cls.prev_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

        cls.shared_state.DB_PATH = cls.prev_shared_db
        cls.shared_state.UPLOADS_DIR = cls.prev_shared_uploads
        for attr, val in cls.prev_rb.items():
            setattr(cls.routes_backups, attr, val)

        cls.admin_services._invalidate_nav_cache()
        try:
            cls.tmp_dir.cleanup()
        except Exception:
            pass

    def _login_admin(self):
        return self.client.post("/admin/login", data={"password": "CleanHarbors2026!"}, follow_redirects=False)

    def _logout_admin(self):
        return self.client.post("/admin/logout", follow_redirects=False)

    def test_01_sandbox_isolation_mode_and_backup_guard(self):
        prev_port = os.environ.get("PORT")
        prev_db = os.environ.get("DB_PATH")
        try:
            os.environ["PORT"] = "5002"
            os.environ["DB_PATH"] = os.path.join(self.tmp_dir.name, "unit_release_readiness.db")
            self.assertTrue(self.shared_state.is_test_sandbox_mode())

            os.environ["PORT"] = "5000"
            os.environ["DB_PATH"] = "test_database.db"
            self.assertTrue(self.shared_state.is_test_sandbox_mode())

            os.environ["DB_PATH"] = "test_backup_runner.db"
            self.assertFalse(self.shared_state.is_test_sandbox_mode())

            # Sandbox local backup guard prevents syncing to I_DRIVE_DIR when BACKUP_DIR == _INITIAL_BACKUP_DIR
            os.environ["PORT"] = "5002"
            os.environ["DB_PATH"] = self.db_path
            self.routes_backups.BACKUP_DIR = self.backup_dir
            self.routes_backups._INITIAL_BACKUP_DIR = self.backup_dir
            os.makedirs(self.backup_dir, exist_ok=True)
            if os.path.exists(self.i_drive_dir):
                for root, _, files in os.walk(self.i_drive_dir):
                    for fn in files:
                        os.remove(os.path.join(root, fn))

            ok, msg = self.routes_backups.run_backup_logic()
            self.assertTrue(ok)
            self.assertIn("Sandbox local backup only", msg)
            self.assertFalse(os.path.exists(os.path.join(self.i_drive_dir, "database.db")))

            # #btnPullLiveDb is hidden from non-admin remote LAN visitors but shown to localhost/admin
            self._logout_admin()
            remote_res = self.client.get("/schedule", environ_base={"REMOTE_ADDR": "10.20.30.40"})
            self.assertEqual(remote_res.status_code, 200)
            self.assertNotIn("btnPullLiveDb", remote_res.get_data(as_text=True))

            local_res = self.client.get("/schedule", environ_base={"REMOTE_ADDR": "127.0.0.1"})
            self.assertEqual(local_res.status_code, 200)
            self.assertIn("btnPullLiveDb", local_res.get_data(as_text=True))

            self._login_admin()
            admin_remote_res = self.client.get("/schedule", environ_base={"REMOTE_ADDR": "10.20.30.40"})
            self.assertEqual(admin_remote_res.status_code, 200)
            self.assertIn("btnPullLiveDb", admin_remote_res.get_data(as_text=True))
        finally:
            self.routes_backups.BACKUP_DIR = self.backup_dir
            self.routes_backups._INITIAL_BACKUP_DIR = self.prev_rb["_INITIAL_BACKUP_DIR"]
            if prev_port is None:
                os.environ.pop("PORT", None)
            else:
                os.environ["PORT"] = prev_port
            if prev_db is None:
                os.environ.pop("DB_PATH", None)
            else:
                os.environ["DB_PATH"] = prev_db

    def test_02_phased_rollout_defaults_and_tonnage_toggle(self):
        from database import get_db_connection
        try:
            with closing(get_db_connection()) as conn:
                conn.execute("DELETE FROM app_settings WHERE key = ?", (self.admin_services.NAV_SETTINGS_KEY,))
                conn.commit()
            os.environ["FORCE_PHASED_NAV_DEFAULTS"] = "1"
            self.admin_services._invalidate_nav_cache()

            self._login_admin()
            nav_res = self.client.get("/api/admin/navigation")
            self.assertEqual(nav_res.status_code, 200)
            mods = {m["key"]: m for m in nav_res.get_json()["navigation"]["modules"]}

            for hidden_key in ("dept_receiving", "receiving_log", "lab_inventory", "compliance", "safety", "tonnage"):
                self.assertFalse(mods[hidden_key]["enabled"], f"{hidden_key} should start hidden in Phased Rollout")
            for active_key in ("home", "schedule", "yellow_entry", "chemist", "chemist_drums", "stu_hub", "stu_sampling", "stu_audit_trail", "approvals", "reports"):
                self.assertTrue(mods[active_key]["enabled"], f"{active_key} should start enabled in Phased Rollout")

            # Admin can preview hidden pages with preview banner
            adm_safety = self.client.get("/safety")
            self.assertEqual(adm_safety.status_code, 200)
            self.assertIn("HIDDEN MODULE", adm_safety.get_data(as_text=True))

            # Admin Modules tab renders preset buttons and Tonnage Tracker row
            mod_page = self.client.get("/admin?tab=modules")
            self.assertEqual(mod_page.status_code, 200)
            mod_html = mod_page.get_data(as_text=True)
            self.assertIn("Phased Rollout", mod_html)
            self.assertIn("Enable All", mod_html)
            self.assertIn("Tonnage Tracker", mod_html)

            # Anonymous visitors redirect cleanly from hidden routes back to '/'
            self._logout_admin()
            for hidden_path in ("/safety", "/compliance", "/lab/inventory", "/tonnage", "/receiving"):
                anon_res = self.client.get(hidden_path, follow_redirects=False)
                self.assertEqual(anon_res.status_code, 302, f"{hidden_path} should redirect when hidden")
                self.assertTrue(anon_res.headers["Location"].endswith("/"))
        finally:
            os.environ.pop("FORCE_PHASED_NAV_DEFAULTS", None)
            self.admin_services._invalidate_nav_cache()

    def test_03_schedule_delete_archives_and_restores_single_and_series(self):
        from database import get_db_connection
        today_str = date.today().isoformat()
        with closing(get_db_connection()) as conn:
            conn.execute("DELETE FROM deleted_records_bin WHERE source_table = 'daily_schedule'")
            cur1 = conn.execute(
                """
                INSERT INTO daily_schedule
                    (schedule_date, profile_number, load_count, waste_type, sales_order, generator, routing_code, voc_level, scheduler_initials)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (today_str, "TESTPROF1", 2, "SOLID WASTE", "SO12345", "ACME GENERATOR", "CBP", "12", "TP"),
            )
            single_id = cur1.lastrowid
            cur2 = conn.execute(
                """
                INSERT INTO daily_schedule
                    (schedule_date, profile_number, load_count, waste_type, sales_order, generator, routing_code, voc_level, scheduler_initials, series_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (today_str, "TESTPROF1", 1, "SOLID WASTE", "SO999", "ACME GENERATOR", "CBP", "12", "TP", "SER-TEST-1"),
            )
            series_row_id = cur2.lastrowid
            conn.execute(
                """
                INSERT INTO daily_schedule
                    (schedule_date, profile_number, load_count, waste_type, sales_order, generator, routing_code, voc_level, scheduler_initials, series_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                ("2026-12-01", "TESTPROF1", 1, "SOLID WASTE", "SO999", "ACME GENERATOR", "CBP", "12", "TP", "SER-TEST-1"),
            )
            conn.commit()

        # Single row delete archives & offers undo_token
        del_res = self.client.post(f"/delete_schedule/{single_id}", data={"schedule_date": today_str}, follow_redirects=False)
        self.assertEqual(del_res.status_code, 302)
        self.assertIn("undo_token=", del_res.headers["Location"])
        undo_token = del_res.headers["Location"].split("undo_token=")[1].split("&")[0]

        with closing(get_db_connection()) as conn:
            self.assertIsNone(conn.execute("SELECT id FROM daily_schedule WHERE id = ?", (single_id,)).fetchone())

        bin_res = self.client.get("/api/schedule/deleted_bin")
        self.assertEqual(bin_res.status_code, 200)
        bin_json = bin_res.get_json()
        self.assertEqual(bin_json["count"], 1)
        self.assertEqual(bin_json["items"][0]["batch_token"], undo_token)

        rest_res = self.client.post("/api/schedule/restore_deleted", json={"batch_token": undo_token})
        self.assertEqual(rest_res.status_code, 200)
        self.assertEqual(rest_res.get_json()["status"], "success")
        with closing(get_db_connection()) as conn:
            restored = conn.execute("SELECT sales_order FROM daily_schedule WHERE id = ?", (single_id,)).fetchone()
            self.assertIsNotNone(restored)
            self.assertEqual(restored["sales_order"], "SO12345")

        # Series delete archives both rows under one batch_token and restores both
        s_del_res = self.client.post(
            f"/delete_schedule/{series_row_id}",
            data={"schedule_date": today_str, "apply_to_series": "on"},
            follow_redirects=False,
        )
        self.assertEqual(s_del_res.status_code, 302)
        s_token = s_del_res.headers["Location"].split("undo_token=")[1].split("&")[0]
        with closing(get_db_connection()) as conn:
            cnt = conn.execute("SELECT COUNT(*) FROM daily_schedule WHERE series_id = 'SER-TEST-1'").fetchone()[0]
            self.assertEqual(cnt, 0)

        s_rest_res = self.client.post("/api/schedule/restore_deleted", json={"batch_token": s_token})
        self.assertEqual(s_rest_res.status_code, 200)
        with closing(get_db_connection()) as conn:
            cnt_after = conn.execute("SELECT COUNT(*) FROM daily_schedule WHERE series_id = 'SER-TEST-1'").fetchone()[0]
            self.assertEqual(cnt_after, 2)

    def test_04_yellow_entry_delete_archives_and_restores_and_unvoid_button(self):
        from database import get_db_connection
        today_str = date.today().isoformat()
        with closing(get_db_connection()) as conn:
            conn.execute("DELETE FROM deleted_records_bin WHERE source_table = 'truck_logs'")
            cur = conn.execute(
                """
                INSERT INTO truck_logs
                    (truck_id, manifest_number, profile_number, load_number, gross_weight, exit_weight, net_weight, test_status, date_received, cell_location)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                ("YE-101", "MAN-101", "TESTPROF1", "YE-101", 40000.0, 0.0, 20.0, "COMPLETED", today_str, "35"),
            )
            log_id = cur.lastrowid
            conn.commit()

        # Void then inspect rendered Unvoid button, then unvoid back
        void_res = self.client.post(f"/void_yellow_entry/{log_id}", data={"date_received": today_str}, follow_redirects=False)
        self.assertEqual(void_res.status_code, 302)
        page_res = self.client.get(f"/yellow_entry?date={today_str}")
        self.assertEqual(page_res.status_code, 200)
        self.assertIn("Unvoid", page_res.get_data(as_text=True))

        unvoid_res = self.client.post(f"/void_yellow_entry/{log_id}", data={"date_received": today_str}, follow_redirects=False)
        self.assertEqual(unvoid_res.status_code, 302)
        with closing(get_db_connection()) as conn:
            st = conn.execute("SELECT test_status FROM truck_logs WHERE id = ?", (log_id,)).fetchone()["test_status"]
            self.assertEqual(st, "COMPLETED")

        # Admin delete archives into deleted_records_bin + restores via /api/yellow_entry/restore_deleted
        self._login_admin()
        del_res = self.client.post(
            f"/delete_yellow_entry/{log_id}",
            data={"date_received": today_str, "sort_mode": "entry"},
            follow_redirects=False,
        )
        self.assertEqual(del_res.status_code, 302)
        self.assertIn("undo_token=", del_res.headers["Location"])
        y_token = del_res.headers["Location"].split("undo_token=")[1].split("&")[0]

        with closing(get_db_connection()) as conn:
            self.assertIsNone(conn.execute("SELECT id FROM truck_logs WHERE id = ?", (log_id,)).fetchone())

        bin_res = self.client.get("/api/yellow_entry/deleted_bin")
        self.assertEqual(bin_res.status_code, 200)
        self.assertEqual(bin_res.get_json()["count"], 1)

        # Even non-admin operator can restore from Recently Deleted bin
        self._logout_admin()
        rest_res = self.client.post("/api/yellow_entry/restore_deleted", json={"batch_token": y_token})
        self.assertEqual(rest_res.status_code, 200)
        with closing(get_db_connection()) as conn:
            row = conn.execute("SELECT truck_id, manifest_number FROM truck_logs WHERE id = ?", (log_id,)).fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row["truck_id"], "YE-101")
            self.assertEqual(row["manifest_number"], "MAN-101")

    def test_05_pyinstaller_spec_covers_all_app_modules(self):
        """Every non-test Python module in the project root must be explicitly listed in Truck_Log_App.spec."""
        import glob
        root_dir = os.path.dirname(os.path.abspath(__file__))
        spec_path = os.path.join(root_dir, "Truck_Log_App.spec")
        with open(spec_path, "r", encoding="utf-8") as fh:
            spec_text = fh.read()

        app_modules = sorted(
            os.path.splitext(os.path.basename(p))[0]
            for p in glob.glob(os.path.join(root_dir, "*.py"))
            if not os.path.basename(p).startswith("test_")
            and os.path.basename(p) not in ("app.py", "run_all_tests.py")
        )
        missing = [m for m in app_modules if f"'{m}'" not in spec_text and f'"{m}"' not in spec_text]
        self.assertEqual(missing, [], f"Modules missing from Truck_Log_App.spec hiddenimports: {missing}")

    def test_06_health_endpoint_bounded_bg_pool_and_500_logging(self):
        """Verify /api/health readiness endpoint, bounded background refresh pool, and global 500 error logging."""
        from concurrent.futures import ThreadPoolExecutor
        import routes_receiving

        res = self.client.get("/api/health")
        self.assertEqual(res.status_code, 200)
        body = res.get_json()
        self.assertEqual(body["status"], "ok")
        self.assertTrue(body["database"]["ok"])
        self.assertIn("uptime_seconds", body)
        self.assertIn("master_profile", body)

        self.assertIsInstance(routes_receiving._BG_PROFILE_REFRESH_EXECUTOR, ThreadPoolExecutor)
        self.assertLessEqual(routes_receiving._BG_PROFILE_REFRESH_EXECUTOR._max_workers, 4)

        # Verify unhandled 500 error handler logs traceback and returns structured JSON for /api/* paths
        from unittest.mock import patch
        import shared_state
        app_inst = self.app_mod.app
        prev_prop = app_inst.config.get("PROPAGATE_EXCEPTIONS")
        prev_testing = app_inst.config.get("TESTING")
        try:
            app_inst.config["TESTING"] = False
            app_inst.config["PROPAGATE_EXCEPTIONS"] = False
            with patch.object(shared_state, "get_master_excel_path", side_effect=RuntimeError("Simulated Horizon 0 crash")), \
                 patch.object(app_inst.logger, "exception") as mock_log_exc:
                err_res = self.client.get("/api/health")
                self.assertEqual(err_res.status_code, 500)
                err_json = err_res.get_json()
                self.assertEqual(err_json["status"], "error")
                self.assertIn("logs/app.log", err_json["error"])
                self.assertTrue(mock_log_exc.called)
        finally:
            app_inst.config["TESTING"] = prev_testing
            if prev_prop is None:
                app_inst.config.pop("PROPAGATE_EXCEPTIONS", None)
            else:
                app_inst.config["PROPAGATE_EXCEPTIONS"] = prev_prop


if __name__ == "__main__":
    unittest.main()
