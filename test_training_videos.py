import os
import tempfile
import unittest
from contextlib import closing

os.environ["DB_PATH"] = "unit_test.db"
os.environ["PORT"] = "5099"
os.environ["TESTING"] = "true"

from app import app, upgrade_db
from admin_services import DEFAULT_ADMIN_PASSWORD
from database import get_db_connection
from video_services import invalidate_video_sync_cache, resolve_safe_video_path


class TestTrainingVideos(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        upgrade_db()

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.video_root = self.tmpdir.name
        self._prev_env = os.environ.get("VIDEO_LIBRARY_DIR")
        os.environ["VIDEO_LIBRARY_DIR"] = self.video_root
        invalidate_video_sync_cache()

        # Seed isolated video directory (never touches I:\)
        os.makedirs(os.path.join(self.video_root, "Lab"), exist_ok=True)
        os.makedirs(os.path.join(self.video_root, "Safety"), exist_ok=True)

        self.sample_bytes = b"0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz" * 20
        with open(os.path.join(self.video_root, "portal_quickstart.mp4"), "wb") as f:
            f.write(self.sample_bytes)
        with open(os.path.join(self.video_root, "Lab", "voc_analyzer_sop.mp4"), "wb") as f:
            f.write(self.sample_bytes)
        with open(os.path.join(self.video_root, "Lab", "voc_analyzer_sop.vtt"), "w", encoding="utf-8") as f:
            f.write("WEBVTT\n\n00:00.000 --> 00:05.000\nVerify zero-air baseline.\n")
        with open(os.path.join(self.video_root, "Lab", "voc_analyzer_sop.jpg"), "wb") as f:
            f.write(b"\xff\xd8\xff\xe0MOCKJPEG")
        with open(os.path.join(self.video_root, "Safety", "camcorder_clip.mov"), "wb") as f:
            f.write(self.sample_bytes)
        with open(os.path.join(self.video_root, "Safety", "legacy_clip.avi"), "wb") as f:
            f.write(b"UNSUPPORTED_AVI_BYTES")
        with open(os.path.join(self.video_root, ".hidden_temp.mp4"), "wb") as f:
            f.write(b"SHOULD_BE_IGNORED")

        with closing(get_db_connection()) as conn:
            conn.execute("DELETE FROM training_videos")
            conn.execute("DELETE FROM app_settings WHERE key = 'video_library_root'")
            conn.commit()

        self.client = app.test_client()

    def tearDown(self):
        invalidate_video_sync_cache()
        if self._prev_env is None:
            os.environ.pop("VIDEO_LIBRARY_DIR", None)
        else:
            os.environ["VIDEO_LIBRARY_DIR"] = self._prev_env
        self.tmpdir.cleanup()
        with closing(get_db_connection()) as conn:
            conn.execute("DELETE FROM training_videos")
            conn.execute("DELETE FROM app_settings WHERE key = 'video_library_root'")
            conn.commit()

    def _login_admin(self):
        res = self.client.post(
            "/admin/login",
            data={"password": DEFAULT_ADMIN_PASSWORD, "next": "/training"},
            follow_redirects=False,
        )
        self.assertIn(res.status_code, (200, 302))

    def test_01_auto_discovery_categories_sidecars_and_admin_advisory(self):
        res = self.client.get("/api/videos")
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertTrue(data["success"])
        self.assertTrue(data["drive_reachable"])
        # Staff sees only the 3 supported videos (.mp4 + .mov), never unsupported .avi or dotfiles
        self.assertEqual(len(data["videos"]), 3)
        self.assertEqual(data["unsupported_files"], [])

        by_rel = {v["rel_path"]: v for v in data["videos"]}
        self.assertIn("portal_quickstart.mp4", by_rel)
        self.assertEqual(by_rel["portal_quickstart.mp4"]["category"], "General")
        self.assertEqual(by_rel["portal_quickstart.mp4"]["title"], "Portal Quickstart")
        self.assertIn("Safety/camcorder_clip.mov", by_rel)
        self.assertEqual(by_rel["Safety/camcorder_clip.mov"]["mime_type"], "video/mp4")

        lab_v = by_rel["Lab/voc_analyzer_sop.mp4"]
        self.assertEqual(lab_v["category"], "Lab")
        self.assertEqual(lab_v["title"], "VOC Analyzer SOP")
        self.assertTrue(lab_v["has_poster"])
        self.assertTrue(lab_v["has_captions"])

        # Admin view sees unsupported .avi advisory
        self._login_admin()
        admin_data = self.client.get("/api/videos").get_json()
        self.assertEqual(len(admin_data["unsupported_files"]), 1)
        self.assertEqual(admin_data["unsupported_files"][0]["rel_path"], "Safety/legacy_clip.avi")

    def test_02_byte_range_206_streaming_sidecars_and_views(self):
        data = self.client.get("/api/videos").get_json()
        lab_v = next(v for v in data["videos"] if v["rel_path"] == "Lab/voc_analyzer_sop.mp4")
        vid_id = lab_v["id"]

        # Exact explicit byte slice
        r1 = self.client.get(f"/api/videos/{vid_id}/stream", headers={"Range": "bytes=0-15"})
        self.assertEqual(r1.status_code, 206)
        self.assertEqual(r1.headers.get("Accept-Ranges"), "bytes")
        self.assertEqual(r1.headers.get("Content-Range"), f"bytes 0-15/{len(self.sample_bytes)}")
        self.assertEqual(r1.data, self.sample_bytes[:16])

        # Open-ended range
        r2 = self.client.get(f"/api/videos/{vid_id}/stream", headers={"Range": "bytes=10-"})
        self.assertEqual(r2.status_code, 206)
        self.assertEqual(r2.data, self.sample_bytes[10:])

        # Suffix range
        r3 = self.client.get(f"/api/videos/{vid_id}/stream", headers={"Range": "bytes=-12"})
        self.assertEqual(r3.status_code, 206)
        self.assertEqual(r3.data, self.sample_bytes[-12:])

        # Out-of-bounds range -> 416
        r4 = self.client.get(f"/api/videos/{vid_id}/stream", headers={"Range": "bytes=999999-1000010"})
        self.assertEqual(r4.status_code, 416)
        self.assertEqual(r4.headers.get("Content-Range"), f"bytes */{len(self.sample_bytes)}")

        # Poster and VTT captions sidecars
        p_res = self.client.get(f"/api/videos/{vid_id}/poster")
        self.assertEqual(p_res.status_code, 200)
        self.assertIn("image/jpeg", p_res.content_type)
        p_res.close()

        c_res = self.client.get(f"/api/videos/{vid_id}/captions.vtt")
        self.assertEqual(c_res.status_code, 200)
        self.assertIn("text/vtt", c_res.content_type)
        self.assertIn(b"WEBVTT", c_res.data)
        c_res.close()

        # View increment + duration backfill
        v_res = self.client.post(f"/api/videos/{vid_id}/view", json={"duration_seconds": 142.5})
        self.assertEqual(v_res.status_code, 200)
        self.assertEqual(v_res.get_json()["view_count"], 1)

    def test_03_admin_metadata_edit_rescan_preservation_and_missing_cleanup(self):
        data = self.client.get("/api/videos").get_json()
        vid_id = data["videos"][0]["id"]

        # Unauthenticated PUT/DELETE/settings rejected with 401
        self.assertEqual(self.client.put(f"/api/videos/{vid_id}", json={"title": "Nope"}).status_code, 401)
        self.assertEqual(self.client.delete(f"/api/videos/{vid_id}").status_code, 401)
        self.assertEqual(self.client.put("/api/videos/settings", json={"root_path": self.video_root}).status_code, 401)

        # Authenticate as Admin and edit metadata + chapters
        self._login_admin()
        upd = self.client.put(
            f"/api/videos/{vid_id}",
            json={
                "title": "Custom VOC Calibration Guide",
                "category": "Lab Compliance",
                "description": "Official 68BL SOP",
                "tags": "VOC, GC, Subpart CC",
                "chapters_text": "0:00 Safety PPE\n1:15 Zero Air\n2:30 500 ppm Span",
                "is_pinned": True,
                "is_hidden": True,
                "sort_order": 5,
            },
        )
        self.assertEqual(upd.status_code, 200)
        v_saved = upd.get_json()["video"]
        self.assertEqual(v_saved["title"], "Custom VOC Calibration Guide")
        self.assertEqual(len(v_saved["chapters"]), 3)
        self.assertEqual(v_saved["chapters"][1]["seconds"], 75)
        self.assertTrue(v_saved["is_pinned"])
        self.assertTrue(v_saved["is_hidden"])

        # Force rescan -> all Admin edits preserved
        rescan = self.client.post("/api/videos/rescan").get_json()
        v_after = next(v for v in rescan["videos"] if v["id"] == vid_id)
        self.assertEqual(v_after["title"], "Custom VOC Calibration Guide")
        self.assertEqual(v_after["category"], "Lab Compliance")
        self.assertTrue(v_after["is_pinned"])

        # Hidden video blocked for unauthenticated staff, allowed for Admin
        self.assertEqual(self.client.get(f"/api/videos/{vid_id}/stream", headers={"Range": "bytes=0-3"}).status_code, 206)
        staff_client = app.test_client()
        self.assertEqual(staff_client.get(f"/api/videos/{vid_id}/stream").status_code, 404)

        # Cannot delete while file exists on disk
        del_live = self.client.delete(f"/api/videos/{vid_id}")
        self.assertEqual(del_live.status_code, 400)

        # Remove file on disk -> rescan flags is_available=0 -> Admin can clean up metadata row
        target_disk = os.path.join(self.video_root, *v_after["rel_path"].split("/"))
        os.remove(target_disk)
        rescan2 = self.client.post("/api/videos/rescan").get_json()
        v_missing = next(v for v in rescan2["videos"] if v["id"] == vid_id)
        self.assertFalse(v_missing["is_available"])
        self.assertEqual(self.client.delete(f"/api/videos/{vid_id}").status_code, 200)

    def test_04_drive_disconnect_guard_and_path_traversal_blocked(self):
        # Seed initial discovery
        init = self.client.get("/api/videos").get_json()
        self.assertEqual(len(init["videos"]), 3)

        # Path traversal attempts rejected
        self.assertIsNone(resolve_safe_video_path(self.video_root, "../secret.mp4"))
        self.assertIsNone(resolve_safe_video_path(self.video_root, "Safety/legacy_clip.avi"))
        self.assertIsNone(resolve_safe_video_path(self.video_root, ".hidden_temp.mp4"))

        # Simulate disconnected I:\ drive -> existing DB rows remain available (not wiped/flagged missing)
        os.environ["VIDEO_LIBRARY_DIR"] = os.path.join(self.video_root, "nonexistent_disconnected_share")
        invalidate_video_sync_cache()
        res = self.client.get("/api/videos").get_json()
        self.assertFalse(res["drive_reachable"])
        self.assertEqual(len(res["videos"]), 3)

    def test_05_page_routes_navigation_and_safety_crosslink(self):
        r_train = self.client.get("/training")
        self.assertEqual(r_train.status_code, 200)
        html = r_train.get_data(as_text=True)
        self.assertIn("Training &amp; SOP Videos", html)
        self.assertIn('id="trainingVideoPlayer"', html)
        self.assertIn("VOC Analyzer SOP", html)
        self.assertIn('"/training"', html)

        # /videos alias works
        r_alias = self.client.get("/videos")
        self.assertEqual(r_alias.status_code, 200)

        # Safety SOP Library tab links to /training while preserving existing heading
        r_safety = self.client.get("/safety")
        self.assertEqual(r_safety.status_code, 200)
        s_html = r_safety.get_data(as_text=True)
        self.assertIn("Safety SOP Library Ready", s_html)
        self.assertIn('href="/training"', s_html)

    def test_06_admin_custom_folder_path_persists_in_sandbox_mode_and_strips_quotes(self):
        # Unset env override so DB app_settings['video_library_root'] is exercised in TESTING/sandbox mode
        os.environ.pop("VIDEO_LIBRARY_DIR", None)
        invalidate_video_sync_cache()
        self._login_admin()

        with tempfile.TemporaryDirectory() as alt_dir:
            with open(os.path.join(alt_dir, "custom_sop_clip.mp4"), "wb") as f:
                f.write(self.sample_bytes)

            # Simulate Windows Explorer "Copy as path" with surrounding quotes
            res = self.client.put("/api/videos/settings", json={"root_path": f'"{alt_dir}"'})
            self.assertEqual(res.status_code, 200)
            payload = res.get_json()
            self.assertTrue(payload["success"])
            self.assertEqual(os.path.normcase(payload["root_path"]), os.path.normcase(os.path.abspath(alt_dir)))
            self.assertTrue(payload["drive_reachable"])
            self.assertTrue(any(v["filename"] == "custom_sop_clip.mp4" for v in payload["videos"]))

            # Subsequent GET /api/videos continues using the saved custom path
            res2 = self.client.get("/api/videos").get_json()
            self.assertEqual(os.path.normcase(res2["root_path"]), os.path.normcase(os.path.abspath(alt_dir)))

            # Bulk-clear missing videos from previous folder (only stale rows deleted; live custom_sop_clip kept)
            unauth_clear = app.test_client().delete("/api/videos/missing")
            self.assertEqual(unauth_clear.status_code, 401)
            clear_res = self.client.delete("/api/videos/missing")
            self.assertEqual(clear_res.status_code, 200)
            clear_data = clear_res.get_json()
            self.assertTrue(clear_data["success"])
            self.assertEqual(clear_data["kpi"]["missing_count"], 0)
            self.assertEqual(clear_data["kpi"]["available_count"], 1)


if __name__ == "__main__":
    unittest.main()
