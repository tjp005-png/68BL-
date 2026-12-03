"""
test_drum_tagging_rules.py

Comprehensive test suite verifying all 20+ regulatory and operational 
rules in the Clean Harbors Buttonwillow Drum Auto-Coding Rule Engine.
"""

import unittest
from drum_tagging_rules import evaluate_drum_coding, RECIPE_OVERRIDE_OPTIONS


class TestDrumTaggingRules(unittest.TestCase):

    # -------------------------------------------------------------------------
    # 1. PRIORITY 0: HOLDS / REJECTS / OFF-SPEC
    # -------------------------------------------------------------------------
    def test_01_hold_exception_notes(self):
        drum = {'wcc': 'CCS', 'status_or_notes': '[EXCEPTION: HOLD DRUM] Color mismatch'}
        res = evaluate_drum_coding(drum)
        self.assertEqual(res['tag_code'], 'H')
        self.assertEqual(res['process_description'], 'Stabsolids15')
        self.assertEqual(res['rule_id'], 'RULE-00-HOLD-REJECT')
        self.assertTrue(res['is_hold'])
        self.assertEqual(res['operational_group'], 'QUARANTINE_OFFSITE')

    def test_02_flashpoint_fail_sub_140(self):
        drum = {'wcc': 'CBP', 'flashpoint': '<140 (FAIL)', 'has_free_liquids': False}
        res = evaluate_drum_coding(drum)
        self.assertEqual(res['tag_code'], 'H')
        self.assertEqual(res['process_description'], 'Stabsolids15')
        self.assertTrue(res['is_hold'])
        self.assertTrue(any('Flashpoint <140' in w for w in res['warnings']))

    def test_03_sulfide_cyanide_positive(self):
        drum1 = {'wcc': 'CCS', 'sulfide_positive': True}
        res1 = evaluate_drum_coding(drum1)
        self.assertEqual(res1['tag_code'], 'H')

        drum2 = {'wcc': 'CCS', 'cyanide_positive': True}
        res2 = evaluate_drum_coding(drum2)
        self.assertEqual(res2['tag_code'], 'H')

    def test_04_voc_threshold_exceeded(self):
        drum = {'wcc': 'CBP', 'voc_ppm': 650.0}
        res = evaluate_drum_coding(drum)
        self.assertEqual(res['tag_code'], 'H')
        self.assertTrue(res['is_hold'])

    def test_05_permit_violations_ccsm_and_cnia_wet(self):
        # Asbestos (CNIA) cannot contain free liquids under landfill permit
        drum_asbes = {'wcc': 'CNIA', 'has_free_liquids': True}
        res_asbes = evaluate_drum_coding(drum_asbes)
        self.assertEqual(res_asbes['tag_code'], 'H')
        self.assertTrue(res_asbes['is_hold'])

        # CCSM cannot contain free liquids or pH <= 2.0
        drum_ccsm_liq = {'wcc': 'CCSM', 'has_free_liquids': True}
        res_ccsm_liq = evaluate_drum_coding(drum_ccsm_liq)
        self.assertEqual(res_ccsm_liq['tag_code'], 'H')

        drum_ccsm_acid = {'wcc': 'CCSM', 'ph': 1.5}
        res_ccsm_acid = evaluate_drum_coding(drum_ccsm_acid)
        self.assertEqual(res_ccsm_acid['tag_code'], 'H')

    # -------------------------------------------------------------------------
    # 2. PRIORITY 1: OFFSITE TRANSFER TO GRASSY MOUNTAIN (GM)
    # -------------------------------------------------------------------------
    def test_06_offsite_grassy_mountain_precedence(self):
        # Verify it is NOT shadowed by CBP or CCS direct landfill/stabilization
        drum1 = {'wcc': 'CBP', 'is_offsite_gm': True}
        res1 = evaluate_drum_coding(drum1)
        self.assertEqual(res1['tag_code'], '13')
        self.assertEqual(res1['process_description'], 'Stabsolids13')
        self.assertEqual(res1['rule_id'], 'RULE-01-OFFSITE-GM')
        self.assertEqual(res1['operational_group'], 'QUARANTINE_OFFSITE')

        wvi = {'treatment_information': 'Total HOC > 1000 ppm - ship to GM Grassy Mountain'}
        drum2 = {'wcc': 'CCS'}
        res2 = evaluate_drum_coding(drum2, wvi=wvi)
        self.assertEqual(res2['tag_code'], '13')

    # -------------------------------------------------------------------------
    # 3. PRIORITY 2: ASBESTOS (CNIA)
    # -------------------------------------------------------------------------
    def test_07_asbestos_dry_solid(self):
        drum = {'wcc': 'CNIA', 'has_free_liquids': False}
        res = evaluate_drum_coding(drum)
        self.assertEqual(res['tag_code'], 'A')
        self.assertEqual(res['process_description'], 'DirectLandAsbes')
        self.assertEqual(res['storage_directive'], 'Unit 31 Asbestos Direct Landfill')
        self.assertEqual(res['operational_group'], 'UNIT_31_LANDFILL')

    # -------------------------------------------------------------------------
    # 4. PRIORITY 3: CALIFORNIA LDR RESTRICTED (591, 571, 613)
    # -------------------------------------------------------------------------
    def test_08_ca_ldr_restricted_codes(self):
        # Dry baghouse dust (591)
        drum1 = {'wcc': 'CBP', 'state_waste_code': '591', 'has_free_liquids': False}
        res1 = evaluate_drum_coding(drum1)
        self.assertEqual(res1['tag_code'], 'CT')
        self.assertEqual(res1['process_description'], 'Stabsolids6')
        self.assertEqual(res1['rule_id'], 'RULE-03-CA-LDR')
        self.assertFalse(res1['has_discrepancy_warning'])

        # Wet fly ash (571) - must NOT silently fall through to 'S', keeps CT with discrepancy warning
        drum2 = {'wcc': 'CBP', 'state_waste_code': '571', 'has_free_liquids': True}
        res2 = evaluate_drum_coding(drum2)
        self.assertEqual(res2['tag_code'], 'CT')
        self.assertEqual(res2['process_description'], 'Stabsolids6')
        self.assertTrue(res2['has_discrepancy_warning'])
        self.assertTrue(any('contains free liquids' in w for w in res2['warnings']))

    # -------------------------------------------------------------------------
    # 5. PRIORITY 4 & 5: DIRECT LANDFILL (DX & D)
    # -------------------------------------------------------------------------
    def test_09_special_direct_landfill_dx(self):
        drum = {'wcc': 'CBP', 'has_free_liquids': False, 'status_or_notes': 'USDA Foreign Soil Quarantine'}
        res = evaluate_drum_coding(drum)
        self.assertEqual(res['tag_code'], 'DX')
        self.assertEqual(res['process_description'], 'Stabsolids14')
        self.assertEqual(res['operational_group'], 'UNIT_31_LANDFILL')

    def test_10_direct_landfill_haz_and_nonhaz(self):
        # Haz (CBP)
        drum_haz = {'wcc': 'CBP', 'has_free_liquids': False}
        res_haz = evaluate_drum_coding(drum_haz)
        self.assertEqual(res_haz['tag_code'], 'D')
        self.assertEqual(res_haz['process_description'], 'Direct Land Haz')

        # Non-Haz (CNO)
        drum_nh = {'wcc': 'CNO', 'has_free_liquids': False}
        res_nh = evaluate_drum_coding(drum_nh)
        self.assertEqual(res_nh['tag_code'], 'D')
        self.assertEqual(res_nh['process_description'], 'Direct Land NH')

    def test_11_direct_landfill_wcc_with_unexpected_liquids(self):
        # CBP with unexpected free liquids must flag discrepancy and fall through to Solidify Normal (S)
        drum = {'wcc': 'CBP', 'has_free_liquids': True}
        res = evaluate_drum_coding(drum)
        self.assertEqual(res['tag_code'], 'S')
        self.assertEqual(res['process_description'], 'Solidify Normal')
        self.assertTrue(res['has_discrepancy_warning'])
        self.assertTrue(any('Free liquids detected on nominal solid WCC' in w for w in res['warnings']))

    # -------------------------------------------------------------------------
    # 6. PRIORITY 6: ENCAPSULATION (CCSM)
    # -------------------------------------------------------------------------
    def test_12_encapsulation_standard_vs_bulk(self):
        # Standard container (55DM)
        drum_std = {'wcc': 'CCSM', 'container_type': '55DM', 'has_free_liquids': False, 'ph': 7.5}
        res_std = evaluate_drum_coding(drum_std)
        self.assertEqual(res_std['tag_code'], 'E')
        self.assertEqual(res_std['process_description'], 'Stabsolids11')

        # Bulk / Oversize container
        drum_bulk = {'wcc': 'CCSM', 'container_type': 'CYB', 'is_oversize': True, 'has_free_liquids': False, 'ph': 8.0}
        res_bulk = evaluate_drum_coding(drum_bulk)
        self.assertEqual(res_bulk['tag_code'], 'EX')
        self.assertEqual(res_bulk['process_description'], 'Stabsolids12')
        self.assertEqual(res_bulk['storage_directive'], 'Bulk Encapsulation Bay')

    # -------------------------------------------------------------------------
    # 7. PRIORITY 7 & 8: SOLIDIFICATION (SX & S)
    # -------------------------------------------------------------------------
    def test_13_solidification_standard_and_special(self):
        # Standard solidification (CBPS)
        drum_s = {'wcc': 'CBPS', 'has_free_liquids': True}
        res_s = evaluate_drum_coding(drum_s)
        self.assertEqual(res_s['tag_code'], 'S')
        self.assertEqual(res_s['process_description'], 'Solidify Normal')

        # Special solidification (High heat / Odor / Standalone STU)
        drum_sx = {'wcc': 'CBPS', 'has_free_liquids': True, 'status_or_notes': 'High heat and intense odor - standalone run'}
        res_sx = evaluate_drum_coding(drum_sx)
        self.assertEqual(res_sx['tag_code'], 'SX')
        self.assertEqual(res_sx['process_description'], 'Stabsolids8')
        self.assertTrue(res_sx['requires_special_recipe'])

    # -------------------------------------------------------------------------
    # 8. PRIORITY 9: ACIDIC RCRA CORROSIVE BOUNDARY (pH <= 2.0)
    # -------------------------------------------------------------------------
    def test_14_acidic_rcra_exact_boundary_ph_2_0(self):
        # Exact regulatory boundary pH 2.0 on solid -> TA, Area 4
        drum_solid = {'wcc': 'CCS', 'ph': 2.0, 'has_free_liquids': False}
        res_solid = evaluate_drum_coding(drum_solid)
        self.assertEqual(res_solid['tag_code'], 'TA')
        self.assertEqual(res_solid['process_description'], 'Stabsolids5')
        self.assertEqual(res_solid['operational_group'], 'AREA_4_ACID')
        self.assertTrue(res_solid['is_acid'])

        # Acidic liquid pH 1.8 -> TLA, Area 4
        drum_liq = {'wcc': 'CCSS', 'ph': 1.8, 'has_free_liquids': True}
        res_liq = evaluate_drum_coding(drum_liq)
        self.assertEqual(res_liq['tag_code'], 'TLA')
        self.assertEqual(res_liq['process_description'], 'Stabsolids5')
        self.assertTrue(res_liq['is_acid'])

    def test_15_alkaline_corrosive_ph_12_8(self):
        # pH >= 12.5 is an alkaline corrosive: must trigger warning to isolate from Area 4 acids
        drum = {'wcc': 'CCS', 'ph': 12.8, 'has_free_liquids': False}
        res = evaluate_drum_coding(drum)
        self.assertEqual(res['tag_code'], 'T')
        self.assertTrue(res['is_alkaline_corrosive'])
        self.assertTrue(res['has_discrepancy_warning'])
        self.assertTrue(any('D002 Alkaline Corrosive' in w for w in res['warnings']))

    # -------------------------------------------------------------------------
    # 9. PRIORITY 10 & 11: REAGENT DISAMBIGUATION (TF vs. TX/TLX)
    # -------------------------------------------------------------------------
    def test_16_hex_chrome_ferrous_sulfate(self):
        # High Hex Chrome >= 5 ppm
        drum1 = {'wcc': 'CCS', 'hex_chrome_ppm': 12.0, 'ph': 7.0, 'has_free_liquids': False}
        res1 = evaluate_drum_coding(drum1)
        self.assertEqual(res1['tag_code'], 'TF')
        self.assertEqual(res1['process_description'], 'Stabsolids2')

        # WVI notes ferrous sulfate
        wvi = {'treatment_information': 'Requires Ferrous Sulfate reduction'}
        drum2 = {'wcc': 'CCS', 'ph': 7.5, 'has_free_liquids': False}
        res2 = evaluate_drum_coding(drum2, wvi=wvi)
        self.assertEqual(res2['tag_code'], 'TF')

    def test_17_special_stabilization_reagent_tx_tlx(self):
        # Solid with Metal Mag -> TX
        wvi_mag = {'treatment_information': 'Standard stabilization with 5% Metal Mag additive'}
        drum_tx = {'wcc': 'CCS', 'ph': 8.0, 'has_free_liquids': False}
        res_tx = evaluate_drum_coding(drum_tx, wvi=wvi_mag)
        self.assertEqual(res_tx['tag_code'], 'TX')
        self.assertEqual(res_tx['process_description'], 'Stabsolids9')
        self.assertTrue(res_tx['requires_special_recipe'])

        # Liquid with Metal Mag + TSP -> TLX
        wvi_multi = {'treatment_information': 'Multi-reagent recipe: TSP and Metal Mag'}
        drum_tlx = {'wcc': 'CCSS', 'ph': 7.0, 'has_free_liquids': True}
        res_tlx = evaluate_drum_coding(drum_tlx, wvi=wvi_multi)
        self.assertEqual(res_tlx['tag_code'], 'TLX')
        self.assertEqual(res_tlx['process_description'], 'Stabsolids9')

    # -------------------------------------------------------------------------
    # 10. PRIORITY 12 & 13: STANDARD STABILIZATION (TL & T)
    # -------------------------------------------------------------------------
    def test_18_standard_liquid_stabilization_tl(self):
        drum = {'wcc': 'CCSS', 'ph': 7.2, 'has_free_liquids': True}
        res = evaluate_drum_coding(drum)
        self.assertEqual(res['tag_code'], 'TL')
        self.assertEqual(res['process_description'], 'Stabsolids3')

        # CCS with unexpected liquids
        drum_ccs_liq = {'wcc': 'CCS', 'ph': 6.8, 'has_free_liquids': True}
        res_ccs_liq = evaluate_drum_coding(drum_ccs_liq)
        self.assertEqual(res_ccs_liq['tag_code'], 'TL')
        self.assertTrue(res_ccs_liq['has_discrepancy_warning'])

    def test_19_standard_solid_stabilization_t(self):
        drum = {'wcc': 'CCS', 'ph': 7.4, 'has_free_liquids': False}
        res = evaluate_drum_coding(drum)
        self.assertEqual(res['tag_code'], 'T')
        self.assertEqual(res['process_description'], 'Stabsolids1')
        self.assertEqual(res['operational_group'], 'STU_TREATMENT')

    # -------------------------------------------------------------------------
    # 11. PRIORITY 14 & RECIPE OVERRIDE DICTIONARY
    # -------------------------------------------------------------------------
    def test_20_dummy_code_and_recipe_overrides(self):
        drum_dummy = {'is_dummy': True}
        res_dummy = evaluate_drum_coding(drum_dummy)
        self.assertEqual(res_dummy['tag_code'], '')
        self.assertEqual(res_dummy['process_description'], 'Stabsolids7')
        self.assertEqual(res_dummy['operational_group'], 'ADMIN')

        # Verify RECIPE_OVERRIDE_OPTIONS dictionary completeness
        for key in ('D', 'A', 'DX', 'CT', 'S', 'SX', 'T', 'TL', 'TA', 'TLA', 'TF', 'TX', 'TLX', 'E', 'EX', '13', 'H', 'R'):
            self.assertIn(key, RECIPE_OVERRIDE_OPTIONS)
            opt = RECIPE_OVERRIDE_OPTIONS[key]
            self.assertIn('tag_code', opt)
            self.assertIn('process_description', opt)
            self.assertIn('storage_directive', opt)
            self.assertIn('operational_group', opt)

    def test_21_database_schema_has_auto_coding_columns(self):
        from app import get_db_connection, upgrade_db
        upgrade_db()
        expected_cols = [
            'auto_tag_code', 'auto_process_desc', 'rule_id_triggered', 'rule_explanation',
            'final_tag_code', 'final_process_desc', 'tag_code', 'process_description',
            'tag_override_reason', 'storage_location_suggested', 'has_discrepancy_warning',
            'discrepancy_warnings_json', 'coding_status', 'tag_committed_by', 'tag_committed_at'
        ]
        with get_db_connection() as conn:
            for tbl in ('drum_inventory', 'drum_lab_queue', 'cp1_lab_stamps'):
                cols = [r[1] for r in conn.execute(f"PRAGMA table_info({tbl})").fetchall()]
                for ec in expected_cols:
                    self.assertIn(ec, cols, f"Column {ec} missing from table {tbl}")

    def test_22_area3_storage_directive_for_flammables_and_rejects(self):
        # Flammable / ignitable fail (<140F) directs to Area-3 (Flammables / Rejects)
        res_flam = evaluate_drum_coding({'flashpoint': '115F', 'ph': 7.0, 'voc_ppm': 10})
        self.assertEqual(res_flam['storage_directive'], 'Area-3 (Flammables / Rejects)')

        # Explicit reject directs to Area-3 (Flammables / Rejects)
        res_rej = evaluate_drum_coding({'status': 'REJECTED', 'ph': 7.0, 'voc_ppm': 10})
        self.assertEqual(res_rej['tag_code'], 'R')
        self.assertEqual(res_rej['storage_directive'], 'Area-3 (Flammables / Rejects)')
        self.assertEqual(RECIPE_OVERRIDE_OPTIONS['R']['storage_directive'], 'Area-3 (Flammables / Rejects)')


if __name__ == '__main__':
    unittest.main()
