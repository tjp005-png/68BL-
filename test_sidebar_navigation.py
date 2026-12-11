"""Unit tests for the unified Option A sidebar navigation, VOC Audit archival, and Tonnage default visibility."""

from __future__ import annotations

import html as html_lib
import json
import os
import re
import tempfile
import unittest
from contextlib import closing

os.environ["TESTING"] = "True"


def _extract_docked_sidebar_html(page_html: str) -> str:
    m = re.search(r"<aside[^>]*class=\"[^\"]*schedule-sidebar-docked[^\"]*\"[^>]*>(.*?)</aside>", page_html, re.S)
    if not m:
        return ""
    return m.group(1)


def _extract_nav_hrefs(sidebar_html: str) -> set[str]:
    nav_m = re.search(r"<nav[^>]*>(.*?)</nav>", sidebar_html, re.S)
    if not nav_m:
        return set()
    raw = re.findall(r'<a[^>]+href=["\'](/[^"\']*)["\']', nav_m.group(1))
    normalized = set()
    for href in raw:
        # Unescape HTML entities and strip dynamic ?date=YYYY-MM-DD so link sets compare identically across pages
        h = html_lib.unescape(href)
        h = re.sub(r"([?&])date=\d{4}-\d{2}-\d{2}&?", r"\1", h)
        h = h.rstrip("?&")
        normalized.add(h)
    return normalized


class TestSidebarNavigation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp_dir = tempfile.TemporaryDirectory()
        cls.db_path = os.path.join(cls.tmp_dir.name, "unit_sidebar_nav.db")
        cls.prev_env_db = os.environ.get("DB_PATH")
        cls.prev_phased = os.environ.get("FORCE_PHASED_NAV_DEFAULTS")
        os.environ["DB_PATH"] = cls.db_path
        os.environ.pop("FORCE_PHASED_NAV_DEFAULTS", None)

        import shared_state
        cls.shared_state = shared_state
        cls.prev_shared_db = shared_state.DB_PATH
        shared_state.DB_PATH = cls.db_path

        import admin_services
        import app as app_mod
        cls.admin_services = admin_services
        cls.app_mod = app_mod
        cls.flask_app = app_mod.app
        cls.flask_app.config["TESTING"] = True
        cls.client = cls.flask_app.test_client()
        app_mod.upgrade_db(force=True)

    @classmethod
    def tearDownClass(cls):
        cls.shared_state.DB_PATH = cls.prev_shared_db
        if cls.prev_env_db is None:
            os.environ.pop("DB_PATH", None)
        else:
            os.environ["DB_PATH"] = cls.prev_env_db
        if cls.prev_phased is None:
            os.environ.pop("FORCE_PHASED_NAV_DEFAULTS", None)
        else:
            os.environ["FORCE_PHASED_NAV_DEFAULTS"] = cls.prev_phased
        cls.admin_services._invalidate_nav_cache()
        try:
            cls.tmp_dir.cleanup()
        except Exception:
            pass

    def _login_admin(self):
        return self.client.post("/admin/login", data={"password": "CleanHarbors2026!"}, follow_redirects=False)

    def _logout_admin(self):
        return self.client.post("/admin/logout", follow_redirects=False)

    def test_01_home_sidebar_lists_all_department_sub_views_and_toggle_headers(self):
        self._logout_admin()
        res = self.client.get("/")
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        sidebar = _extract_docked_sidebar_html(html)
        self.assertTrue(sidebar, "Expected docked sidebar on /")

        # All key deep links present upfront on Facility Overview
        hrefs = _extract_nav_hrefs(sidebar)
        for expected in (
            "/",
            "/departments/lab",
            "/schedule",
            "/yellow_entry",
            "/chemist",
            "/stu/hub?view=inventory",
            "/stu/hub?view=pipeline",
            "/stu/hub?view=put_piles",
            "/stu/hub?view=disposals",
            "/stu/sampling",
            "/stu/audit_trail",
            "/approvals",
            "/approvals?view=registry",
            "/approvals?view=drum_wvi",
            "/compliance?tab=tonnage",
            "/compliance?tab=search",
            "/compliance?tab=permit",
            "/compliance?tab=regulations",
            "/compliance?tab=checker",
            "/compliance?tab=dtsc",
            "/reports?view=summary",
            "/reports?view=logs",
            "/reports?view=charts",
            "/safety?tab=active",
            "/safety?tab=sops",
        ):
            self.assertIn(expected, hrefs, f"Missing upfront sidebar link {expected} on /")

        # Redundant Schedule Master Profiles & duplicate /chemist/drums sidebar links removed
        self.assertNotIn("/schedule?tab=registry", hrefs)
        self.assertNotIn("/chemist/drums", hrefs)
        self.assertEqual(sidebar.count('href="/stu/hub?view=pipeline"'), 1)

        # Department headers are pure <button> toggles without href
        header_btns = re.findall(r"<button[^>]*class=\"[^\"]*dept-nav-header-btn[^\"]*\"[^>]*>", sidebar)
        self.assertGreaterEqual(len(header_btns), 5)
        for btn in header_btns:
            self.assertNotIn("href=", btn)

        # Updated clean labels present
        self.assertIn("Lab Overview", sidebar)
        self.assertIn("Permit &amp; DTSC Hub", sidebar)
        self.assertIn("<span>Schedule</span>", sidebar)
        self.assertNotIn("Daily Schedule", sidebar)
        self.assertNotIn("Schedule Board", sidebar)

        # Yellow Entry in-page actions removed from sidebar
        self.assertNotIn("Add New Ticket", sidebar)
        self.assertNotIn("Move / Copy Tickets", sidebar)

    def test_02_sidebar_links_identical_across_all_pages_no_shape_shifting(self):
        self._logout_admin()
        pages = ["/", "/compliance", "/approvals", "/stu/hub", "/schedule", "/reports", "/yellow_entry", "/safety"]
        baseline_hrefs = None
        for route in pages:
            res = self.client.get(route)
            self.assertEqual(res.status_code, 200, f"GET {route} failed")
            sidebar = _extract_docked_sidebar_html(res.get_data(as_text=True))
            hrefs = _extract_nav_hrefs(sidebar)
            if baseline_hrefs is None:
                baseline_hrefs = hrefs
            else:
                self.assertEqual(
                    hrefs,
                    baseline_hrefs,
                    f"Sidebar link set drifted on {route}: diff={hrefs ^ baseline_hrefs}",
                )

    def test_03_voc_audit_archived_and_404(self):
        self.assertFalse(os.path.exists("templates/voc_audit.html"))
        self.assertTrue(os.path.exists("archive/voc_audit/README.md"))
        self.assertTrue(os.path.exists("archive/voc_audit/voc_audit.html"))
        self.assertTrue(os.path.exists("archive/voc_audit/voc_audit_route.py.txt"))

        res = self.client.get("/voc_audit")
        self.assertEqual(res.status_code, 404)

        # Even if a stale voc_audit entry was saved in app_settings, normalization drops it
        from database import get_db_connection
        with closing(get_db_connection()) as conn:
            stale = {
                "default_home": "/",
                "modules": [
                    {"key": "voc_audit", "department": "compliance", "enabled": True, "order": 160},
                    {"key": "reports", "department": "compliance", "enabled": True, "order": 150},
                ],
            }
            conn.execute(
                "INSERT OR REPLACE INTO app_settings (key, value, updated_at) VALUES (?, ?, '2026-12-01 00:00:00')",
                (self.admin_services.NAV_SETTINGS_KEY, json.dumps(stale)),
            )
            conn.commit()
            cfg = self.admin_services.get_navigation_config(conn, bypass_cache=True)
            keys = {m["key"] for m in cfg["modules"]}
            self.assertNotIn("voc_audit", keys)
            # Clean up override for subsequent tests
            conn.execute("DELETE FROM app_settings WHERE key = ?", (self.admin_services.NAV_SETTINGS_KEY,))
            conn.commit()
        self.admin_services._invalidate_nav_cache()

        home_html = self.client.get("/").get_data(as_text=True)
        self.assertNotIn("/voc_audit", home_html)

    def test_04_tonnage_hidden_by_default_and_appears_under_compliance_when_enabled(self):
        self._logout_admin()
        home_html = self.client.get("/").get_data(as_text=True)
        sidebar = _extract_docked_sidebar_html(home_html)
        self.assertNotIn("/tonnage", sidebar)

        self._login_admin()
        nav = self.client.get("/api/admin/navigation").get_json()["navigation"]
        mods_by_key = {m["key"]: m for m in nav["modules"]}
        self.assertFalse(mods_by_key["tonnage"]["enabled"], "Tonnage Tracker must default to disabled")

        # Enable tonnage via Admin API and confirm it immediately renders under Compliance on /
        updated_mods = [
            {
                "key": m["key"],
                "department": m["department"],
                "enabled": True if m["key"] == "tonnage" else m["enabled"],
                "order": m["order"],
            }
            for m in nav["modules"]
        ]
        save_res = self.client.post("/api/admin/navigation", json={"default_home": "/", "modules": updated_mods})
        self.assertEqual(save_res.status_code, 200)

        home_after = self.client.get("/").get_data(as_text=True)
        sidebar_after = _extract_docked_sidebar_html(home_after)
        comp_section = sidebar_after.split('data-dept-key="compliance"', 1)[1].split('data-dept-key="', 1)[0]
        self.assertIn('href="/tonnage"', comp_section)
        self.assertIn("Tonnage Tracker", comp_section)

        # Reset defaults so tonnage returns to disabled
        self.assertEqual(self.client.post("/api/admin/navigation/reset").status_code, 200)
        self._logout_admin()

    def test_05_admin_tabs_visible_on_home_only_when_signed_in(self):
        self._logout_admin()
        anon_sidebar = _extract_docked_sidebar_html(self.client.get("/").get_data(as_text=True))
        self.assertNotIn("/admin?tab=modules", anon_sidebar)
        self.assertIn("LOCK", anon_sidebar)

        self._login_admin()
        adm_sidebar = _extract_docked_sidebar_html(self.client.get("/").get_data(as_text=True))
        for tab in ("backups", "safety", "pad", "email", "modules", "system", "security"):
            self.assertIn(f"/admin?tab={tab}", adm_sidebar)
        self._logout_admin()

    def test_06_home_weekly_schedule_toggle_and_api(self):
        from database import get_db_connection

        self._logout_admin()
        with closing(get_db_connection()) as conn:
            conn.execute("DELETE FROM daily_schedule WHERE schedule_date BETWEEN '2026-12-07' AND '2026-12-13'")
            conn.execute("DELETE FROM truck_logs WHERE date_received BETWEEN '2026-12-07' AND '2026-12-13'")
            # Seed Mon..Wed schedules across all 4 facility units (UNIT35, UNIT31, STU, DRUM)
            conn.executemany(
                """
                INSERT INTO daily_schedule (schedule_date, profile_number, load_count, generator, routing_code)
                VALUES (?, ?, ?, ?, ?)
                """,
                [
                    ("2026-12-07", "P-SOIL", 10, "Acme", "CBP"),
                    ("2026-12-07", "P-LIQ", 4, "Heritage", "CNOS"),
                    ("2026-12-07", "P-STU", 2, "Chem", "CCS"),
                    ("2026-12-07", "CHDRUMLOAD", 1, "CHES", "CBP"),
                    ("2026-12-09", "P-SOIL", 5, "Acme", "CBP"),
                ],
            )
            # Seed 2 valid received tickets + 1 VOID ticket (excluded) on Mon Dec 7
            conn.executemany(
                """
                INSERT INTO truck_logs (truck_id, profile_number, cell_location, date_received, test_status)
                VALUES (?, 'P-SOIL', '35-7', '2026-12-07', ?)
                """,
                [("T-1", "COMPLETED"), ("T-2", "COMPLETED"), ("T-VOID", "VOID")],
            )
            conn.commit()

        # Verify Home page renders Today / Weekly toggle controls & weekly view container
        home_res = self.client.get("/")
        self.assertEqual(home_res.status_code, 200)
        html = home_res.get_data(as_text=True)
        for marker in ("btnHomeSchedViewToday", "btnHomeSchedViewWeekly", "homeScheduleWeeklyView", "homeWeeklyGrid"):
            self.assertIn(marker, html)

        # Verify Weekly Schedule API returns accurate per-day totals, unit breakdown, and received count
        api_res = self.client.get("/api/home/weekly-schedule?week_start=2026-12-09")
        self.assertEqual(api_res.status_code, 200)
        data = api_res.get_json()
        self.assertTrue(data["success"])
        self.assertEqual(data["week_start"], "2026-12-07")
        self.assertEqual(data["prev_week_start"], "2026-11-30")
        self.assertEqual(data["next_week_start"], "2026-12-14")
        self.assertFalse(data["include_sunday"])
        self.assertEqual(len(data["days"]), 7)

        mon = data["days"][0]
        self.assertEqual(mon["day_short"], "MON")
        self.assertEqual(mon["total_loads"], 17)
        self.assertEqual(mon["received_loads"], 2)  # VOID excluded
        self.assertEqual(mon["units"], {"UNIT35": 10, "UNIT31": 4, "STU": 2, "DRUM": 1})

        totals = data["totals"]
        self.assertEqual(totals["total_loads"], 22)
        self.assertEqual(totals["received_loads"], 2)
        self.assertEqual(totals["units"], {"UNIT35": 15, "UNIT31": 4, "STU": 2, "DRUM": 1})
        self.assertEqual(totals["active_days"], 2)
        self.assertAlmostEqual(totals["avg_per_active_day"], 11.0, places=1)


if __name__ == "__main__":
    unittest.main()
