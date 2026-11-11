# test_code_quality_improvements.py
"""Unit tests for Phase 1-3 code quality, validation, security, and performance improvements."""

import unittest
import os
import io
import sqlite3
import tempfile
from datetime import datetime

import shared_state
from parsing_utils import parse_number, safe_float, ValidationError
from profile_services import parse_ph_range, get_voc_ppm
from routes_backups import run_restore_logic, run_backup_logic

class TestCodeQualityImprovements(unittest.TestCase):
    def setUp(self):
        import app as app_mod
        self.app = app_mod.app
        self.client = self.app.test_client()

    # -------------------------------------------------------------
    # 1. Parsing & Validation Tests
    # -------------------------------------------------------------
    def test_parse_number_valid(self):
        self.assertEqual(parse_number("12500"), 12500.0)
        self.assertEqual(parse_number("12,500.50"), 12500.50)
        self.assertEqual(parse_number(" $45,000 lbs "), 45000.0)
        self.assertEqual(parse_number(42), 42.0)
        self.assertEqual(parse_number(None, default=0.0), 0.0)
        self.assertIsNone(parse_number("", default=None))

    def test_parse_number_invalid_typos_raise_validation_error(self):
        # Letters in number like 12,5OO (letter O)
        with self.assertRaises(ValidationError) as ctx:
            parse_number("12,5OO", "Gross Weight")
        self.assertIn("Gross Weight", str(ctx.exception))
        self.assertIn("not a valid number", str(ctx.exception))

        with self.assertRaises(ValidationError):
            parse_number("abc", "Tare Weight")

    def test_parse_number_required_and_bounds(self):
        with self.assertRaises(ValidationError):
            parse_number("", "Manifest Weight", required=True)

        with self.assertRaises(ValidationError):
            parse_number(None, "Gross Weight", required=True)

        with self.assertRaises(ValidationError):
            parse_number("-5", "Weight", min_val=0.0)

        self.assertEqual(parse_number("10", "Weight", min_val=0.0, max_val=100.0), 10.0)

    def test_safe_float_fallback(self):
        self.assertEqual(safe_float("12,500"), 12500.0)
        self.assertEqual(safe_float("invalid", default=0.0), 0.0)
        self.assertEqual(safe_float(None, default=99.0), 99.0)

    # -------------------------------------------------------------
    # 2. pH and VOC Parsing Characterization Tests
    # -------------------------------------------------------------
    def test_parse_ph_range(self):
        self.assertEqual(parse_ph_range("7 (NEUTRAL)"), (4.0, 10.0))
        self.assertEqual(parse_ph_range("7 NEUTRAL"), (4.0, 10.0))
        self.assertEqual(parse_ph_range("7"), (4.0, 10.0))
        self.assertEqual(parse_ph_range("2.0 to 12.5"), (2.0, 12.5))
        self.assertEqual(parse_ph_range("6.5 - 8.5"), (6.5, 8.5))
        self.assertEqual(parse_ph_range("9.0"), (9.0, 9.0))
        self.assertEqual(parse_ph_range(None), (None, None))
        self.assertEqual(parse_ph_range("N/A"), (None, None))

    def test_get_voc_ppm(self):
        self.assertEqual(get_voc_ppm(250), 250.0)
        self.assertEqual(get_voc_ppm("120.5"), 120.5)
        self.assertIsNone(get_voc_ppm(None))
        self.assertIsNone(get_voc_ppm("N/A"))

    # -------------------------------------------------------------
    # 3. HTTP Header Cache-Control (Static vs Pages)
    # -------------------------------------------------------------
    def test_cache_control_headers(self):
        # Normal pages must be no-store
        page_resp = self.client.get("/")
        self.assertEqual(page_resp.status_code, 200)
        self.assertIn("no-store", page_resp.headers.get("Cache-Control", ""))

        # Static files must be public cached
        static_resp = self.client.get("/static/CLH_BIG.png")
        if static_resp.status_code == 200:
            self.assertIn("public", static_resp.headers.get("Cache-Control", ""))
            self.assertIn("max-age=86400", static_resp.headers.get("Cache-Control", ""))
            self.assertNotIn("Pragma", static_resp.headers)

    # -------------------------------------------------------------
    # 4. Destructive GET Route Blocked
    # -------------------------------------------------------------
    def test_clear_stale_drums_rejects_get(self):
        resp = self.client.get("/clear_stale_drums")
        self.assertEqual(resp.status_code, 405)

        resp2 = self.client.get("/stu/clear_stale_drums")
        self.assertEqual(resp2.status_code, 405)

if __name__ == '__main__':
    unittest.main()
