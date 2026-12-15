"""
Regression tests for:
1. Drum WVI (BLWVI) templates pulling the profile VOC (Monolith etc. previously hardcoded "VOC: 0"),
   with decimals preserved (0.133 ppm) and zero-default fallback for no-sample templates.
2. Shared hub CSS/JS links carrying an automatic content-hash version (?v=...) so browsers
   fetch fresh files after each deploy without a Ctrl+F5.
"""
import os
import re
import tempfile
import unittest

os.environ['TESTING'] = 'True'

import drum_wvi_templates as dwt


class TestDrumWviVoc(unittest.TestCase):
    def test_no_hardcoded_zero_voc_in_templates(self):
        for tpl in dwt.DRUM_WVI_TEMPLATES:
            self.assertNotIn('VOC: 0', tpl['template'], tpl['key'])

    def test_monolith_uses_profile_voc_with_decimals(self):
        for key in ('nrs_monolith_ballasts', 'rs_ccsm_monolith', 'rs_ccs_monolith', 'nrs_cbp_empty_drums'):
            self.assertIn('VOC: 0.133', dwt.render_drum_wvi_text(key, exp_date='12/14/2027', voc=0.133))
            self.assertIn('VOC: 278', dwt.render_drum_wvi_text(key, exp_date='12/14/2027', voc='278.0'))
            self.assertIn('VOC: 0', dwt.render_drum_wvi_text(key, exp_date='12/14/2027', voc=None))

    def test_standard_template_blank_voc_is_placeholder(self):
        self.assertIn('VOC: XXX', dwt.render_drum_wvi_text('nrs_cbp_ph7_neutral', voc=''))
        self.assertIn('VOC: 12.5', dwt.render_drum_wvi_text('nrs_cbp_ph7_neutral', voc='12.5'))

    def test_resolve_profile_drum_wvi_monolith(self):
        res = dwt.resolve_profile_drum_wvi({
            'profile_number': 'MONO1', 'drum_wvi_template_key': 'nrs_monolith_ballasts',
            'expiration_date': '12/14/2027', 'voc_percentage': '45', 'status': 'ACTIVE',
        })
        self.assertIn('Sample: N/A, Monolith', res['text'])
        self.assertIn('VOC: 45', res['text'])


class TestHubAssetVersion(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp_dir = tempfile.TemporaryDirectory()
        cls.prev_env_db = os.environ.get('DB_PATH')
        cls.db_path = os.path.join(cls.tmp_dir.name, 'unit_test_asset_v.db')
        os.environ['DB_PATH'] = cls.db_path
        import shared_state
        cls.prev_shared_db = shared_state.DB_PATH
        shared_state.DB_PATH = cls.db_path
        import app as app_mod
        cls.app_mod = app_mod
        app_mod.app.config['TESTING'] = True
        cls.client = app_mod.app.test_client()
        app_mod.upgrade_db()

    @classmethod
    def tearDownClass(cls):
        import shared_state
        shared_state.DB_PATH = cls.prev_shared_db
        if cls.prev_env_db is None:
            os.environ.pop('DB_PATH', None)
        else:
            os.environ['DB_PATH'] = cls.prev_env_db
        cls.tmp_dir.cleanup()

    def test_version_is_stable_content_hash(self):
        v = self.app_mod.get_workbench_asset_version()
        self.assertRegex(v, r'^[0-9a-f]{10}$')
        self.assertEqual(v, self.app_mod.get_workbench_asset_version())

    def test_rendered_pages_use_versioned_assets(self):
        v = self.app_mod.get_workbench_asset_version()
        r = self.client.get('/')
        try:
            html = r.get_data(as_text=True)
        finally:
            r.close()
        self.assertIn(f'/static/js/workbench.js?v={v}', html)
        self.assertIn(f'/static/css/workbench.css?v={v}', html)
        self.assertIsNone(re.search(r'/static/js/workbench\.js"', html))

    def test_no_unversioned_links_in_templates(self):
        root = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'templates')
        for dirpath, _, files in os.walk(root):
            for fn in files:
                if not fn.endswith('.html'):
                    continue
                with open(os.path.join(dirpath, fn), encoding='utf-8') as fh:
                    s = fh.read()
                self.assertNotIn('/static/js/workbench.js"', s, fn)
                self.assertNotIn('workbench.css?v=20261207-2', s, fn)

    def test_consistent_hub_typography_no_unloaded_fonts_or_body_size_drift(self):
        repo_root = os.path.dirname(os.path.abspath(__file__))
        with open(os.path.join(repo_root, 'static', 'css', 'workbench.css'), encoding='utf-8') as fh:
            wb_css = fh.read()
        self.assertIn('font-size: 0.875rem;', wb_css)
        self.assertIn('--font-display: var(--font-sans);', wb_css)
        self.assertIn('.mono-num,\n.mono-code {', wb_css)
        self.assertIn('html[data-wb-scale="large"] {\n    font-size: 108%;', wb_css)

        tpl_root = os.path.join(repo_root, 'templates')
        forbidden_fonts = ("Space Grotesk", "JetBrains Mono", "'Inter'", "IBM Plex")
        for fn in os.listdir(tpl_root):
            if not fn.endswith('.html') or fn == 'tonnage_dashboard.html':
                continue
            with open(os.path.join(tpl_root, fn), encoding='utf-8') as fh:
                s = fh.read()
            for bad in forbidden_fonts:
                self.assertNotIn(bad, s, f"{fn} should inherit workbench.css fonts instead of {bad}")
            css_blocks = "\n".join(re.findall(r"<style[^>]*>(.*?)</style>", s, re.S | re.I))
            # Strip @media print { ... } blocks respecting nested braces (@page, body, etc.)
            out_chars = []
            i = 0
            n_len = len(css_blocks)
            while i < n_len:
                mp = re.match(r"@media\s+print\b[^{]*\{", css_blocks[i:], re.I)
                if mp:
                    i += mp.end()
                    depth = 1
                    while i < n_len and depth > 0:
                        if css_blocks[i] == '{':
                            depth += 1
                        elif css_blocks[i] == '}':
                            depth -= 1
                        i += 1
                else:
                    out_chars.append(css_blocks[i])
                    i += 1
            css_screen = "".join(out_chars)
            for body_block in re.findall(r"(?:^|\n)\s*body\s*\{([^}]*)\}", css_screen):
                self.assertNotRegex(body_block, r"font-size\s*:", f"{fn} should not override screen body font-size")


if __name__ == '__main__':
    unittest.main()
