"""
Official Buttonwillow (68BL) Drum WVI (BLWVI) Template Engine.

Encodes all 4 official Clean Harbors Buttonwillow Drum WVI template sheets:
  1. NON_RCRA_LIQUIDS  (Non-RCRA Liquids in Drums WVI)
  2. NON_RCRA_SOLIDS   (Non-RCRA Solids in Drums WVI)
  3. RCRA_LIQUIDS      (RCRA Liquids in Drums WVI)
  4. RCRA_SOLIDS       (RCRA Solids in Drums WVI)
Plus the 2 standard SPECIAL INSTRUCTIONS toggles and automatic template
recommendation / fallback BLWVI builder for Receiving Reports and Waste Acceptance.
"""
from datetime import datetime
import json
import re

DRUM_WVI_CATEGORIES = [
    {"key": "NON_RCRA_LIQUIDS", "label": "Non-RCRA Liquids in Drums"},
    {"key": "NON_RCRA_SOLIDS", "label": "Non-RCRA Solids in Drums"},
    {"key": "RCRA_LIQUIDS", "label": "RCRA Liquids in Drums"},
    {"key": "RCRA_SOLIDS", "label": "RCRA Solids in Drums"},
]

DRUM_WVI_SPECIAL_FLAGS = [
    {
        "key": "wa_hold",
        "label": "Hold for W.A. Approval (Do Not Release / Final Code)",
        "text": "DO NOT RELEASE, DO NOT FINAL CODE UNTIL W.A. APPROVAL!!",
    },
    {
        "key": "cp1_next_shipment",
        "label": "Run CP-1 + VOC on Next Shipment (Forward to W.A.)",
        "text": "RUN CP-1 + VOC ON NEXT SHIPMENT, FORWARD TEST DIRECTLY TO W.A. WHEN COMPLETED.",
    },
]
_SPECIAL_FLAG_MAP = {item["key"]: item for item in DRUM_WVI_SPECIAL_FLAGS}


DRUM_WVI_TEMPLATES = [
    # =========================================================================
    # 1. NON-RCRA LIQUIDS IN DRUMS WVI
    # =========================================================================
    {
        "key": "nrl_cbps_ph7_neutral",
        "category": "NON_RCRA_LIQUIDS",
        "label": "CBPS — Profiled pH 7 (No Acidic / No Caustic)",
        "win_codes": ["CBPS", "CNOS"],
        "template": "BLWVI: Exp {EXP}. Sample: Coliwassa; Testing: Visual: OK; Color: Various; Flashpoint: >140 F; pH: 3-12; Sulfide: Neg; Cyanide: Neg; Free Liquids: Yes; LDR: None; Unloading: STU; Treatment: Solidification; VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "nrl_cbps_ph7_acidic",
        "category": "NON_RCRA_LIQUIDS",
        "label": "CBPS — Profiled pH 7 (Acidic)",
        "win_codes": ["CBPS", "CNOS"],
        "template": "BLWVI: Exp {EXP}. Sample: Coliwassa; Testing: Visual: OK; Color: Various; Flashpoint: >140 F; pH: 2.1-9; Sulfide: Neg; Cyanide: Neg; Free Liquids: Yes; LDR: None; Unloading: STU; Treatment: Solidification; VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "nrl_cbps_ph7_caustic",
        "category": "NON_RCRA_LIQUIDS",
        "label": "CBPS — Profiled pH 7 (Caustic)",
        "win_codes": ["CBPS", "CNOS"],
        "template": "BLWVI: Exp {EXP}. Sample: Coliwassa; Testing: Visual: OK; Color: Various; Flashpoint: >140 F; pH: 5-12.4; Sulfide: Neg; Cyanide: Neg; Free Liquids: Yes; LDR: None; Unloading: STU; Treatment: Solidification; VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "nrl_cbps_biodegradables",
        "category": "NON_RCRA_LIQUIDS",
        "label": "CBPS — Biodegradables (Special Handling)",
        "win_codes": ["CBPS", "CNOS"],
        "template": "**** SPECIAL HANDLING****. BLWVI: Exp {EXP}. Sample: Coliwassa; Testing: Visual: OK; Color: Various; Flashpoint: >140 F; pH: 3-12; Sulfide: Neg; Cyanide: Neg; Free Liquids: Yes; LDR: None; VOC: {VOC}; Unloading: STU; Treatment: due to presence of biodegradable absorbents, SOLIDIFICATION-MICROENCAPSULATION.{CP1_SUFFIX}",
    },
    {
        "key": "nrl_cbps_latex_vials_filters",
        "category": "NON_RCRA_LIQUIDS",
        "label": "CBPS — Latex Paint / Vials / Undrained Filters / Ion Exchange Resins",
        "win_codes": ["CBPS", "CNOS"],
        "template": "BLWVI: Exp {EXP}. Sample: Coliwassa; Testing: Visual: OK; Color: Various; Flashpoint: >140 F; pH: 3-12; Sulfide: Neg; Cyanide: Neg; Free Liquids: Yes; LDR: None; Unloading: STU; Treatment: Solidification; VOC: {VOC}. If sample has no free liquids, manage as CBPS. DO NOT manage as CBP under any circumstances.{CP1_SUFFIX}",
    },
    {
        "key": "nrl_cnosv",
        "category": "NON_RCRA_LIQUIDS",
        "label": "CNOSV — Test for Chlornoil",
        "win_codes": ["CNOSV", "CNOS"],
        "template": "BLWVI: Exp {EXP}. Sample: Coliwassa; Testing: Visual: OK; Color: Various; Flashpoint: >140 F; pH: 3-12; Sulfide: Neg; Cyanide: Neg; Free Liquids: Yes; LDR: None; Unloading: STU; Treatment: Solidification; VOC: {VOC}. TEST FOR CHLORNOIL.{CP1_SUFFIX}",
    },
    {
        "key": "nrl_cbps_norm",
        "category": "NON_RCRA_LIQUIDS",
        "label": "CBPS — NORM Liquid",
        "win_codes": ["CBPS", "CNOS", "CNON"],
        "template": "BLWVI: Exp {EXP}. Sample: Coliwassa; Testing: Visual: OK; Color: Various; Flashpoint: >140 F; pH: 5-12.4; Sulfide: Neg; Cyanide: Neg; Free Liquids: Yes; LDR: None; Unloading: STU; Treatment: Solidification; VOC: {VOC}. FOLLOW STANDARDIZED NORM PROTOCOL.{CP1_SUFFIX}",
    },
    {
        "key": "nrl_cbps_stabsolids8",
        "category": "NON_RCRA_LIQUIDS",
        "label": "CBPS — StabSolids 8 (Process Separately in Chamber)",
        "win_codes": ["CBPS", "CNOS"],
        "template": "BLWVI: Exp {EXP}. Sample: Coliwassa; Testing: Visual: OK; Color: Clear; Flashpoint: >140 F; pH: 3-12; Sulfide: Neg; Cyanide: Neg; Free Liquids: Yes; LDR: None; Unloading: STU; Treatment: Solidification; VOC: {VOC}. Final code as StabSolid 8. THIS WASTE TO BE PROCESSED SEPARATELY IN THE CHAMBER FROM OTHER WASTE.{CP1_SUFFIX}",
    },
    {
        "key": "nrl_bl_afff",
        "category": "NON_RCRA_LIQUIDS",
        "label": "BL-AFFF (3rd Party Incineration)",
        "win_codes": ["BL-AFFF", "CBPS"],
        "template": "BLWVI: Exp {EXP}. Sample: Coliwassa; Testing: Visual: OK; Color: Various; Flashpoint: >140 F; pH: 3-12; Sulfide: Neg; Cyanide: Neg; Free Liquids: Yes; LDR: None; Unloading: 3rd PARTY LOCATION; Treatment: Incineration; VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "nrl_cbps_cbp_borderline_20_50",
        "category": "NON_RCRA_LIQUIDS",
        "label": "CBPS–CBP Borderline — Profiled pH 7 (Liquids 20–50%)",
        "win_codes": ["CBPS", "CBP"],
        "template": "BLWVI: Exp {EXP}. Sample: Coliwassa; Testing: Visual: OK; Color: Various; Flashpoint: >140 F; pH: 3-12; Sulfide: Neg; Cyanide: Neg; Free Liquids: Yes; LDR: None; Unloading: STU; Treatment: Solidification; VOC: {VOC}. SPECIAL NOTES: If no free liquids present, inspect each drum in shipment; All drums that are 100% solids can go to landfill without treatment; for drums with free liquids, test 10% for flashpoint; if flashpoint > 140F, solidify through the STU. The profile composition reflects a borderline CBP/CBPS profile.{CP1_SUFFIX}",
    },
    {
        "key": "nrl_cbps_cbp_borderline_voc500",
        "category": "NON_RCRA_LIQUIDS",
        "label": "CBPS–CBP Borderline — Profiled pH 7 (VOCs > 500 ppm)",
        "win_codes": ["CBPS", "CBP"],
        "template": "BLWVI: Exp {EXP}. Sample: Coliwassa; Testing: Visual: OK; Color: Various; Flashpoint: >140 F; pH: 5-12.4; Sulfide: Neg; Cyanide: Neg; Free Liquids: Yes; LDR: None; Unloading: STU; Treatment: Solidification; VOC: {VOC} (Avg). SPECIAL NOTES: If no free liquids present, the average VOC could be used, otherwise evaluate based on individual container results. Inspect each drum in shipment; All drums that are 100% solids can go to landfill without treatment; for drums with free liquids, test individual VOC, 10% for flashpoint; if flashpoint > 140F, solidify through the STU. The profile composition reflects a borderline CBP/CBPS profile.{CP1_SUFFIX}",
    },
    {
        "key": "nrl_cbps_ph_21_69",
        "category": "NON_RCRA_LIQUIDS",
        "label": "CBPS — Profiled pH 2.1–6.9 (Acidic)",
        "win_codes": ["CBPS", "CNOS"],
        "template": "BLWVI: Exp {EXP}. Sample: Coliwassa; Testing: Visual: OK; Color: Various; Flashpoint: >140 F; pH: 2.1-9; Sulfide: Neg; Cyanide: Neg; Free Liquids: Yes; LDR: None; Unloading: STU; Treatment: Solidification; VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "nrl_cbps_ph_71_124",
        "category": "NON_RCRA_LIQUIDS",
        "label": "CBPS — Profiled pH 7.1–12.4 (Caustic)",
        "win_codes": ["CBPS", "CNOS"],
        "template": "BLWVI: Exp {EXP}. Sample: Coliwassa; Testing: Visual: OK; Color: Various; Flashpoint: >140 F; pH: 5-12.4; Sulfide: Neg; Cyanide: Neg; Free Liquids: Yes; LDR: None; Unloading: STU; Treatment: Solidification; VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "nrl_ccss_ca_ph_71_124",
        "category": "NON_RCRA_LIQUIDS",
        "label": "CCSS – CA — Profiled pH 7.1–12.4 (California LDR II-1; III-1)",
        "win_codes": ["CCSS", "CBPS"],
        "template": "BLWVI: Exp {EXP}. Sample: Coliwassa; Testing: Visual: OK; Color: Various; Flashpoint: >140 F; pH: 5-12.4; Sulfide: Neg; Cyanide: Neg; Free Liquids: Yes; LDR: CALIFORNIA, II-1; III-1; Unloading: STU; Treatment: Solidification; VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "nrl_cbps_cesqg_gt125",
        "category": "NON_RCRA_LIQUIDS",
        "label": "CBPS — CESQG pH > 12.5 (No D002)",
        "win_codes": ["CBPS", "CNOS"],
        "template": "**** CESQG ****. BLWVI: Exp {EXP}. Sample: Coliwassa; Testing: Visual: OK; Color: Various; Flashpoint: >140 F; pH: 10-14; Sulfide: Neg; Cyanide: Neg; Free Liquids: Yes; LDR: None; Unloading: STU; Treatment: standard stabilization recipe for Caustic liquid wastes, VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "nrl_cbps_hhw612_lt2",
        "category": "NON_RCRA_LIQUIDS",
        "label": "CBPS — HHW 612 CA Code pH < 2.0 (No D002)",
        "win_codes": ["CBPS", "CNOS"],
        "template": "**** HHW 612 CA Code ****. BLWVI: Exp {EXP}. Sample: Coliwassa; Testing: Visual: OK; Color: Various; Flashpoint: >140 F; pH: 1.0-4; Sulfide: Neg; Cyanide: Neg; Free Liquids: Yes; LDR: None; Unloading: STU; Treatment: standard stabilization recipe for Caustic liquid wastes, VOC: {VOC}.{CP1_SUFFIX}",
    },

    # =========================================================================
    # 2. NON-RCRA SOLIDS IN DRUMS WVI
    # =========================================================================
    {
        "key": "nrs_cbp_ph7_neutral",
        "category": "NON_RCRA_SOLIDS",
        "label": "CBP / CNO — Profiled pH 7 (No Acidic / No Caustic)",
        "win_codes": ["CBP", "CNO", "LLF"],
        "template": "BLWVI: Exp {EXP}. Sample: Scoop; Testing: Visual: OK; Color: Various; pH: 3-12; Sulfide: Neg; Cyanide: Neg; Free Liquids: No; LDR: None; Unloading: Landfill; Treatment: N/A, VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "nrs_cbp_ph7_acidic",
        "category": "NON_RCRA_SOLIDS",
        "label": "CBP / CNO — Profiled pH 7 (Acidic)",
        "win_codes": ["CBP", "CNO"],
        "template": "BLWVI: Exp {EXP}. Sample: Scoop; Testing: Visual: OK; Color: Various; pH: 2.1-9; Sulfide: Neg; Cyanide: Neg; Free Liquids: No; LDR: None; Unloading: Landfill; Treatment: N/A, VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "nrs_cbp_ph7_caustic",
        "category": "NON_RCRA_SOLIDS",
        "label": "CBP / CNO — Profiled pH 7 (Caustic)",
        "win_codes": ["CBP", "CNO"],
        "template": "BLWVI: Exp {EXP}. Sample: Scoop; Testing: Visual: OK; Color: Various; pH: 5-12.4; Sulfide: Neg; Cyanide: Neg; Free Liquids: No; LDR: None; Unloading: Landfill; Treatment: N/A, VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "nrs_cbp_aphis",
        "category": "NON_RCRA_SOLIDS",
        "label": "CBP — APHIS / Foreign Soils (StabSol. 14)",
        "win_codes": ["CBP", "CNO"],
        "template": "BLWVI: Exp {EXP}. Sample: Scoop; Testing: Visual: OK; Color: Various; pH: 3-12; Sulfide: Neg; Cyanide: Neg; Free Liquids: No; LDR: None; Unloading: Landfill; Treatment: N/A, VOC: {VOC}. NOTE: THIS WASTE IS SUBJECT TO FOREIGN SOILS REQUIREMENTS. Final code as StabSol. 14 and follow APHIS soils SOP.{CP1_SUFFIX}",
    },
    {
        "key": "nrs_cbp_norm",
        "category": "NON_RCRA_SOLIDS",
        "label": "CBP / CNON — NORM Solid",
        "win_codes": ["CNON", "CBP", "CNO"],
        "template": "BLWVI: Exp {EXP}. Sample: Scoop; Testing: Visual: OK; Color: Various; pH: 3-12; Sulfide: Neg; Cyanide: Neg; Free Liquids: No; LDR: None; Unloading: Landfill, FOLLOW STANDARDIZED NORM PROTOCOL.; Treatment: N/A, VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "nrs_cbp_electronics",
        "category": "NON_RCRA_SOLIDS",
        "label": "CBP — Electronics (Standard PPE Note 12/13/16)",
        "win_codes": ["CBP", "CNO"],
        "template": "BLWVI: Exp {EXP}. Sample: Scoop; Testing: Visual: OK; Color: Various; pH: 3-12; Sulfide: Neg; Cyanide: Neg; Free Liquids: No; LDR: None; Unloading: Landfill; Treatment: N/A, VOC: {VOC}. Health and Safety Note: Standard PPE acceptable when sampling these containers; upgraded PPE is not required per Ryan Taylor on 12/13/16.{CP1_SUFFIX}",
    },
    {
        "key": "nrs_cbp_cyanides",
        "category": "NON_RCRA_SOLIDS",
        "label": "CBP — Cyanides (Rattlers / Under Hood)",
        "win_codes": ["CBP", "CNO"],
        "template": "BLWVI: Exp {EXP}. Sample: Scoop; Testing: Visual: OK; Color: Various; pH: 3-12; Sulfide: Neg; Cyanide: Neg; Free Liquids: No; LDR: None; Unloading: Landfill; Treatment: N/A, VOC: {VOC}. Special Handling Notes: Sampler and persons working with this material require to wear cyanide rattlers; Lab: work w/ under hood.{CP1_SUFFIX}",
    },
    {
        "key": "nrs_cbp_mercury",
        "category": "NON_RCRA_SOLIDS",
        "label": "CBP — Mercury (Cartridges / StabSolids14)",
        "win_codes": ["CBP", "CNO"],
        "template": "BLWVI: Exp {EXP}. Sample: Scoop; Testing: Visual: OK; Color: Various; pH: 3-12; Sulfide: Neg; Cyanide: Neg; Free Liquids: No; LDR: None; Unloading: Landfill; Treatment: N/A, VOC: {VOC}. Special Handling Notes: Sampler and persons working with this material require to wear Mercury cartridges; Lab: work w/ under hood. Final code as StabSolids14. Take to landfill as a group and coordinate with Landfill to cover immediately with clean soil.{CP1_SUFFIX}",
    },
    {
        "key": "nrs_cbp_corn_cob_sawdust",
        "category": "NON_RCRA_SOLIDS",
        "label": "CBP — Corn Cob / Sawdust (Biodegradable — Stabsolids 11)",
        "win_codes": ["CBP", "CNO"],
        "template": "**** SPECIAL HANDLING****. BLWVI: Exp {EXP}. Sample: Scoop; Testing: Visual: OK; Color: Various; pH: 3-12; Sulfide: Neg; Cyanide: Neg; Free Liquids: No; LDR: None; VOC: {VOC}; Unloading: STU; Treatment: due to presence of biodegradable absorbents. Final code Stabsolids 11.{CP1_SUFFIX}",
    },
    {
        "key": "nrs_cbp_bottles",
        "category": "NON_RCRA_SOLIDS",
        "label": "CBP — Bottles (Potential Free Liquids / Monolith)",
        "win_codes": ["CBP", "CNO"],
        "template": "BLWVI: Exp {EXP}. Sample: Scoop or Coliwassa, May Be Monolith; Testing: Visual: OK; Color: Various; If free liquids, Flashpoint: >140 F; pH: 3-12; Sulfide: Neg; Cyanide: Neg; Free Liquids: Yes or No; LDR: None; Unloading: STU if free liquids; Treatment: Solidification, if no free liquids - direct to landfill; VOC: {VOC}. SPECIAL NOTES: If no free liquids present, inspect each drum in shipment; All drums that are 100% solids can go to landfill without treatment; for drums with free liquids, test 10% for flashpoint; if flashpoint > 140F, solidify through the STU. The profile composition reflects a potential for free liquids.{CP1_SUFFIX}",
    },
    {
        "key": "nrs_cbp_empty_drums",
        "category": "NON_RCRA_SOLIDS",
        "label": "CBP — Empty Drums (Inspect 10%)",
        "win_codes": ["CBP", "CNO"],
        "template": "BLWVI: Exp {EXP}. Sample: N/A, Monolith; Testing: Visual: OK; Color: Various; LDR: None; Unloading: Landfill; Treatment: N/A, VOC: {VOC}. SPECIAL NOTES: inspect 10% of the empty drums to confirm they are empty. In the event there are drums containing free liquids, we will have to inspect all drums to identify which drums are empty and which are not. Drums with free liquids will be OFFC and require further testing.{CP1_SUFFIX}",
    },
    {
        "key": "nrs_cbp_cbps_borderline",
        "category": "NON_RCRA_SOLIDS",
        "label": "CBP–CBPS Borderline (Scoop or Coliwassa)",
        "win_codes": ["CBP", "CBPS"],
        "template": "BLWVI: Exp {EXP}. Sample: Scoop or Coliwassa; Testing: Visual: OK; Color: Various; If free liquids, Flashpoint: >140 F; pH: 3-12; Sulfide: Neg; Cyanide: Neg; Free Liquids: Yes or No; LDR: None; Unloading: STU if free liquids; Treatment: Solidification, if no free liquids - direct to landfill; VOC: {VOC}. SPECIAL NOTES: If no free liquids present, inspect each drum in shipment; All drums that are 100% solids can go to landfill without treatment; for drums with free liquids, test 10% for flashpoint; if flashpoint > 140F, solidify through the STU. The profile composition reflects a borderline CBP/CBPS profile.{CP1_SUFFIX}",
    },
    {
        "key": "nrs_cbp_self_heating",
        "category": "NON_RCRA_SOLIDS",
        "label": "CBP — Self Heating (Encapsulate Fly Ash 350/1000)",
        "win_codes": ["CBP", "CNO"],
        "template": "**** SPECIAL HANDLING****. BLWVI: Exp {EXP}. Sample: Scoop, return samples to original container due to the potential of self-heating; Testing: Visual: OK; Color: Various; pH: 2.1-9; Sulfide: Neg; Cyanide: Neg; Free Liquids: No; LDR: None; Unloading: STU; Treatment: Encapsulate with fly ash (350 pounds/1000 pounds waste). Notify landfill to cover waste upon disposal, and avoid contact with organics; VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "nrs_cbp_kmno4",
        "category": "NON_RCRA_SOLIDS",
        "label": "CBP — KMnO4 / Oxidizer (Special Recipe)",
        "win_codes": ["CBP", "CNO"],
        "template": "**** SPECIAL RECIPE****. BLWVI: Exp {EXP}. Sample: Scoop, return samples to original container due to the potential of Oxidizers; Testing: Visual: OK; Color: Grey; pH: 3-12; Sulfide: Neg; Cyanide: Neg; Free Liquids: No; LDR: None; Unloading: STU; Treatment: 25 pounds of Sodium Metabisulfite /1000 pounds waste plus water to slurry; solidify with AKP ash. Waste can go to landfill after treatment; VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "nrs_cbp_sulfur",
        "category": "NON_RCRA_SOLIDS",
        "label": "CBP — Sulfur (Dust Check / StabSol. 14)",
        "win_codes": ["CBP", "CNO"],
        "template": "BLWVI: Exp {EXP}. Sample: Scoop; Testing: Visual: OK; Color: Various; pH: 3-12; Sulfide: Neg; Cyanide: Neg; Free Liquids: No; LDR: None; Unloading: Landfill; Treatment: N/A, VOC: {VOC}. NOTE: Inspect each container, if Sulfur is Dusty, Final code as StabSol. 14 with Special Handling: Use Water Truck to control dust while crushing, compacting and covering containers of this waste.{CP1_SUFFIX}",
    },
    {
        "key": "nrs_cbp_dust",
        "category": "NON_RCRA_SOLIDS",
        "label": "CBP — Dust (Water Truck Dust Control)",
        "win_codes": ["CBP", "CNO"],
        "template": "BLWVI: Exp {EXP}. Sample: Scoop; Testing: Visual: OK; Color: Various; pH: 3-12; Sulfide: Neg; Cyanide: Neg; Free Liquids: No; LDR: None; Unloading: Landfill; Treatment: N/A, VOC: {VOC}. Special Handling: Use Water Truck to control dust while crushing, compacting and covering containers of this waste.{CP1_SUFFIX}",
    },
    {
        "key": "nrs_cbp_potential_reactivity",
        "category": "NON_RCRA_SOLIDS",
        "label": "CBP — Potential Reactivity (StabSolids 14)",
        "win_codes": ["CBP", "CNO"],
        "template": "**** SPECIAL HANDLING****. BLWVI: Exp {EXP}. Sample: Scoop; Testing: Visual: OK; Color: Various; pH: 3-12; Sulfide: Neg; Cyanide: Neg; Free Liquids: No; LDR: None; Unloading: Landfill; Treatment: N/A, VOC: {VOC}. Transport by self to Landfill. Special Handling in Landfill: Place containers on clean soil, then compact. Final Code as StabSolids 14.{CP1_SUFFIX}",
    },
    {
        "key": "nrs_cbp_cbps_self_heating",
        "category": "NON_RCRA_SOLIDS",
        "label": "CBP–CBPS — Self Heating (Borderline Fly Ash Encapsulation)",
        "win_codes": ["CBP", "CBPS"],
        "template": "**** SPECIAL HANDLING****. BLWVI: Exp {EXP}. Sample: Coliwassa, return samples to original container due to the potential of self-heating; Testing: Visual: OK; Color: Various; Flashpoint: >140 F; pH: 3-12; Sulfide: Neg; Cyanide: Neg; Free Liquids: Yes; LDR: None; Unloading: STU; Treatment: Solidification - Encapsulate with fly ash (350 pounds/1000 pounds waste; add clay if needed). Notify landfill to cover waste upon disposal, and avoid contact with organics; VOC: {VOC}. SPECIAL NOTES: If no free liquids present, inspect each drum in shipment; All drums that are 100% solids can go to STU for treatment; for drums with free liquids, test 10% for flashpoint; if flashpoint > 140F, solidify-Encapsulate through the STU. The profile composition reflects a borderline CBP/CBPS profile.{CP1_SUFFIX}",
    },
    {
        "key": "nrs_cbp_ph_21_69_neutral",
        "category": "NON_RCRA_SOLIDS",
        "label": "CBP — Profiled pH 2.1–6.9 (No Acidic / No Caustic)",
        "win_codes": ["CBP", "CNO"],
        "template": "BLWVI: Exp {EXP}. Sample: Scoop; Testing: Visual: OK; Color: Various; pH: 2.1-9; Sulfide: Neg; Cyanide: Neg; Free Liquids: No; LDR: None; Unloading: Landfill; Treatment: N/A, VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "nrs_cbp_ph_21_69_acid_nonhomog",
        "category": "NON_RCRA_SOLIDS",
        "label": "CBP — Profiled pH 2.1–6.9 Acid (Non-Homogeneous, pH 1–9)",
        "win_codes": ["CBP", "CNO"],
        "template": "BLWVI: Exp {EXP}. Sample: Scoop; Testing: Visual: OK; Color: Various; pH: 1-9; Sulfide: Neg; Cyanide: Neg; Free Liquids: No; LDR: None; Unloading: Landfill; Treatment: N/A. VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "nrs_cbp_ph_21_69_acid_homog",
        "category": "NON_RCRA_SOLIDS",
        "label": "CBP — Profiled pH 2.1–6.9 Acid (Homogeneous, pH 1–7)",
        "win_codes": ["CBP", "CNO"],
        "template": "BLWVI: Exp {EXP}. Sample: Scoop; Testing: Visual: OK; Color: Various; pH: 1-7; Sulfide: Neg; Cyanide: Neg; Free Liquids: No; LDR: None; Unloading: Landfill; Treatment: N/A. VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "nrs_cbp_ph_71_124_neutral",
        "category": "NON_RCRA_SOLIDS",
        "label": "CBP — Profiled pH 7.1–12.4 (No Acidic / No Caustic)",
        "win_codes": ["CBP", "CNO"],
        "template": "BLWVI: Exp {EXP}. Sample: Scoop; Testing: Visual: OK; Color: Various; pH: 5-12.4; Sulfide: Neg; Cyanide: Neg; Free Liquids: No; LDR: None; Unloading: Landfill; Treatment: N/A, VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "nrs_cbp_ph_71_124_caustic_nonhomog",
        "category": "NON_RCRA_SOLIDS",
        "label": "CBP — Profiled pH 7.1–12.4 Caustic (Non-Homogeneous, pH 5–13.5)",
        "win_codes": ["CBP", "CNO"],
        "template": "BLWVI: Exp {EXP}. Sample: Scoop; Testing: Visual: OK; Color: Various; pH: 5-13.5; Sulfide: Neg; Cyanide: Neg; Free Liquids: No; LDR: None; Unloading: Landfill; Treatment: N/A, VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "nrs_cbp_ph_71_124_caustic_homog",
        "category": "NON_RCRA_SOLIDS",
        "label": "CBP — Profiled pH 7.1–12.4 Caustic (Homogeneous, pH 7–13.5)",
        "win_codes": ["CBP", "CNO"],
        "template": "BLWVI: Exp {EXP}. Sample: Scoop; Testing: Visual: OK; Color: Various; pH: 7-13.5; Sulfide: Neg; Cyanide: Neg; Free Liquids: No; LDR: None; Unloading: Landfill; Treatment: N/A. VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "nrs_cbp_ph_le2_acid_nonhomog",
        "category": "NON_RCRA_SOLIDS",
        "label": "CBP — Profiled pH <= 2 Acid (Non-Homogeneous, pH 0.5–9)",
        "win_codes": ["CBP", "CNO"],
        "template": "BLWVI: Exp {EXP}. Sample: Scoop; Testing: Visual: OK; Color: Various; pH: 0.5-9; Sulfide: Neg; Cyanide: Neg; Free Liquids: No; LDR: None; Unloading: Landfill; Treatment: N/A. VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "nrs_cbp_ph_le2_acid_homog",
        "category": "NON_RCRA_SOLIDS",
        "label": "CBP — Profiled pH <= 2 Acid (Homogeneous, pH 0.5–4)",
        "win_codes": ["CBP", "CNO"],
        "template": "BLWVI: Exp {EXP}. Sample: Scoop; Testing: Visual: OK; Color: Various; pH: 0.5-4; Sulfide: Neg; Cyanide: Neg; Free Liquids: No; LDR: None; Unloading: Landfill; Treatment: N/A. VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "nrs_cbp_ph_ge125_caustic_nonhomog",
        "category": "NON_RCRA_SOLIDS",
        "label": "CBP — Profiled pH >= 12.5 Caustic (Non-Homogeneous, pH 5–14)",
        "win_codes": ["CBP", "CNO"],
        "template": "BLWVI: Exp {EXP}. Sample: Scoop; Testing: Visual: OK; Color: Various; pH: 5-14; Sulfide: Neg; Cyanide: Neg; Free Liquids: No; LDR: None; Unloading: Landfill; Treatment: N/A. VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "nrs_cbp_ph_ge125_caustic_homog",
        "category": "NON_RCRA_SOLIDS",
        "label": "CBP — Profiled pH >= 12.5 Caustic (Homogeneous, pH 9–14)",
        "win_codes": ["CBP", "CNO"],
        "template": "BLWVI: Exp {EXP}. Sample: Scoop; Testing: Visual: OK; Color: Various; pH: 9-14; Sulfide: Neg; Cyanide: Neg; Free Liquids: No; LDR: None; Unloading: Landfill; Treatment: N/A. VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "nrs_cbp_fs",
        "category": "NON_RCRA_SOLIDS",
        "label": "CBP-FS — Foreign Soils SOP",
        "win_codes": ["CBP-FS", "CBP"],
        "template": "BLWVI: Exp {EXP}. Sample: Scoop; Testing: Visual: OK; Color: Various; pH: 3-12; Sulfide: Neg; Cyanide: Neg; Free Liquids: No; LDR: None; Unloading: Landfill - USE FOREIGN SOILS SOP; Treatment: N/A, VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "nrs_asbestos_612",
        "category": "NON_RCRA_SOLIDS",
        "label": "Asbestos — Non-Friable / 612 Coded (CNIA)",
        "win_codes": ["CNIA"],
        "template": "BLWVI: Exp {EXP}. Sample: N/A; Testing: (visual) Must be double bagged & wet; LDR: N/A; Unloading: Landfill; Treatment: N/A, VOC: {VOC}",
    },
    {
        "key": "nrs_asbestos_151",
        "category": "NON_RCRA_SOLIDS",
        "label": "Asbestos — 151 Code (CNIA — LDR CA II-2/III-6)",
        "win_codes": ["CNIA"],
        "template": "BLWVI: Exp {EXP}. Sample: N/A; Testing: (visual) Must be double bagged & wet; LDR: CA, II-2/III-6; Unloading: Landfill; Treatment: N/A, VOC: {VOC}",
    },
    {
        "key": "nrs_d80l_visual",
        "category": "NON_RCRA_SOLIDS",
        "label": "D80L — Visual Only / No Sample Required",
        "win_codes": ["D80L"],
        "template": "BLWVI: Exp {EXP}. Sample: N/A (Visual Only — D80L); Testing: Visual: OK; Color: Various; LDR: None; Unloading: Landfill; Treatment: N/A, VOC: {VOC}",
    },
    {
        "key": "nrs_monolith_ballasts",
        "category": "NON_RCRA_SOLIDS",
        "label": "Monolith — Ballasts (N/A Sample)",
        "win_codes": ["CBP", "CNO"],
        "template": "BLWVI: Exp {EXP}. Sample: N/A, Monolith; Testing: Visual: OK; Color: Various; LDR: None; Unloading: Landfill; Treatment: N/A, VOC: {VOC}",
    },
    {
        "key": "nrs_cbp_ca_ash_meets",
        "category": "NON_RCRA_SOLIDS",
        "label": "CBP-CA Ash (Meets Standards — LDR CA II-2/III-4)",
        "win_codes": ["CBP", "CNO"],
        "template": "BLWVI: Exp {EXP}. Sample: Scoop; Testing: Visual: OK; Color: Various; pH: 3-12; Sulfide: Neg; Cyanide: Neg; Free Liquids: No; LDR: CA, II-2/III-4; Unloading: Landfill; Treatment: N/A, VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "nrs_cbp_ca_ash_fails",
        "category": "NON_RCRA_SOLIDS",
        "label": "CBP-CA Ash (Does Not Meet Standards — STU Metals Treatment)",
        "win_codes": ["CBP", "CNO"],
        "template": "BLWVI: Exp {EXP}. Sample: Scoop; Testing: Visual: OK; Color: Various; pH: 3-12; Sulfide: Neg; Cyanide: Neg; Free Liquids: No; LDR: CA, II-1/III-4; Unloading: STU; Treatment: Metals requiring treatment. VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "nrs_cbp_ca_baghouse_meets",
        "category": "NON_RCRA_SOLIDS",
        "label": "CBP-CA Baghouse (Meets Standards — LDR CA II-2/III-4)",
        "win_codes": ["CBP", "CNO"],
        "template": "BLWVI: Exp {EXP}. Sample: Scoop; Testing: Visual: OK; Color: Various; pH: 3-12; Sulfide: Neg; Cyanide: Neg; Free Liquids: No; LDR: CA, II-2/III-4; Unloading: Landfill; Treatment: N/A, VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "nrs_cbp_ca_baghouse_fails",
        "category": "NON_RCRA_SOLIDS",
        "label": "CBP-CA Baghouse (Does Not Meet Standards — STU Metals Treatment)",
        "win_codes": ["CBP", "CNO"],
        "template": "BLWVI: Exp {EXP}. Sample: Scoop; Testing: Visual: OK; Color: Various; pH: 3-12; Sulfide: Neg; Cyanide: Neg; Free Liquids: No; LDR: CA, II-1/III-4; Unloading: STU; Treatment: Metals requiring treatment. VOC: {VOC}.{CP1_SUFFIX}",
    },

    # =========================================================================
    # 3. RCRA LIQUIDS IN DRUMS WVI
    # =========================================================================
    {
        "key": "rl_ccssn_norm",
        "category": "RCRA_LIQUIDS",
        "label": "CCSSN (Coded CCSN) — NORM Liquid pH 7",
        "win_codes": ["CCSSN", "CCSN", "CCSS"],
        "template": "BLWVI: Exp {EXP}. Sample: Coliwassa; Testing: Visual: OK; Color: Various; Flashpoint: >140 F; pH: 3-12; Sulfide: Neg; Cyanide: Neg; Free Liquids: Yes; LDR: RCRA NOTIFICATION, NWW, STABILIZATION; Unloading: STU; Treatment: standard stabilization recipe for liquid wastes, FOLLOW STANDARDIZED NORM PROTOCOL. VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "rl_ccsf_ph7",
        "category": "RCRA_LIQUIDS",
        "label": "CCSF — Liquid Profiled pH 7",
        "win_codes": ["CCSF"],
        "template": "BLWVI: Exp {EXP}. Sample: Coliwassa; Testing: Visual: OK; Color: Various; Flashpoint: >140 F; pH: 3-12; Sulfide: Neg; Cyanide: Neg; Free Liquids: Yes; LDR: RCRA NOTIFICATION/CERTIFICATION, NWW, STABILIZATION; Unloading: STU; Treatment: standard stabilization recipe for liquid wastes, VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "rl_ccss_ph7",
        "category": "RCRA_LIQUIDS",
        "label": "CCSS — Profiled pH 7 (No Acidic / No Caustic)",
        "win_codes": ["CCSS"],
        "template": "BLWVI: Exp {EXP}. Sample: Coliwassa; Testing: Visual: OK; Color: Various; Flashpoint: >140 F; pH: 3-12; Sulfide: Neg; Cyanide: Neg; Free Liquids: Yes; LDR: RCRA NOTIFICATION, NWW, STABILIZATION; Unloading: STU; Treatment: standard stabilization recipe for liquid wastes, VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "rl_ccss_ph_71_124",
        "category": "RCRA_LIQUIDS",
        "label": "CCSS — Profiled pH 7.1–12.4 (Caustic)",
        "win_codes": ["CCSS"],
        "template": "BLWVI: Exp {EXP}. Sample: Coliwassa; Testing: Visual: OK; Color: Various; Flashpoint: >140 F; pH: 5-12.4; Sulfide: Neg; Cyanide: Neg; Free Liquids: Yes; LDR: RCRA NOTIFICATION, NWW, STABILIZATION; Unloading: STU; Treatment: standard stabilization recipe for liquid wastes, VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "rl_ccss_ph_gt125_d002",
        "category": "RCRA_LIQUIDS",
        "label": "CCSS — Profiled pH > 12.5 (Must Carry D002, Caustic)",
        "win_codes": ["CCSS"],
        "template": "BLWVI: Exp {EXP}. Sample: Coliwassa; Testing: Visual: OK; Color: Various; Flashpoint: >140 F; pH: 10-14; Sulfide: Neg; Cyanide: Neg; Free Liquids: Yes; LDR: RCRA NOTIFICATION, NWW, STABILIZATION; Unloading: STU; Treatment: standard stabilization recipe for Caustic liquid wastes, VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "rl_ccss_ph_lt2_d002",
        "category": "RCRA_LIQUIDS",
        "label": "CCSS — Profiled pH < 2 (Must Carry D002, Acidic)",
        "win_codes": ["CCSS"],
        "template": "BLWVI: Exp {EXP}. Sample: Coliwassa; Testing: Visual: OK; Color: Various; Flashpoint: >140 F; pH: 1.0-4; Sulfide: Neg; Cyanide: Neg; Free Liquids: Yes; LDR: RCRA NOTIFICATION, NWW, STABILIZATION; Unloading: STU; Treatment: standard stabilization recipe for Acidic liquid wastes, VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "rl_ccss_ph_21_69",
        "category": "RCRA_LIQUIDS",
        "label": "CCSS — Profiled pH 2.1–6.9 (Acidic)",
        "win_codes": ["CCSS"],
        "template": "BLWVI: Exp {EXP}. Sample: Coliwassa; Testing: Visual: OK; Color: Various; Flashpoint: >140 F; pH: 2.1-9; Sulfide: Neg; Cyanide: Neg; Free Liquids: Yes; LDR: RCRA NOTIFICATION, NWW, STABILIZATION; Unloading: STU; Treatment: standard stabilization recipe for liquid wastes; VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "rl_ccss_ccs_borderline_21_69",
        "category": "RCRA_LIQUIDS",
        "label": "CCSS–CCS Borderline — Profiled pH 2.1–6.9 (Acidic)",
        "win_codes": ["CCSS", "CCS"],
        "template": "BLWVI: Exp {EXP}. Sample: Coliwassa or Scoop; Testing: Visual: OK; Color: Various; Flashpoint: >140 F; pH: 2.1-9; Sulfide: Neg; Cyanide: Neg; Free Liquids: Yes or No; LDR: RCRA NOTIFICATION/CERTIFICATION, NWW, STABILIZATION; Unloading: STU; VOC: {VOC}. Treatment SPECIAL NOTES: If no free liquids present, inspect each drum in shipment; All drums that are 100% solids can go to the STU for standard treatment recipe for nonsoil waste; for drums with free liquids, test 10% for flashpoint; if flashpoint > 140F, follow the standard stabilization recipe for liquid wastes. The profile composition reflects a borderline CCSS/CCS profile.{CP1_SUFFIX}",
    },
    {
        "key": "rl_ccss_ccs_borderline_ph7",
        "category": "RCRA_LIQUIDS",
        "label": "CCSS–CCS Borderline — Profiled pH 7",
        "win_codes": ["CCSS", "CCS"],
        "template": "BLWVI: Exp {EXP}. Sample: Coliwassa or Scoop; Testing: Visual: OK; Color: Various; Flashpoint: >140 F; pH: 3-12; Sulfide: Neg; Cyanide: Neg; Free Liquids: Yes or No; LDR: RCRA NOTIFICATION/CERTIFICATION, NWW, STABILIZATION; Unloading: STU; VOC: {VOC}. Treatment SPECIAL NOTES: If no free liquids present, inspect each drum in shipment; All drums that are 100% solids can go to the STU for standard treatment recipe for nonsoil waste; for drums with free liquids, test 10% for flashpoint; if flashpoint > 140F, follow the standard stabilization recipe for liquid wastes. The profile composition reflects a borderline CCSS/CCS profile.{CP1_SUFFIX}",
    },
    {
        "key": "rl_ccss_ccs_borderline_gt125",
        "category": "RCRA_LIQUIDS",
        "label": "CCSS–CCS Borderline — Profiled pH > 12.5 (Must Carry D002)",
        "win_codes": ["CCSS", "CCS"],
        "template": "BLWVI: Exp {EXP}. Sample: Coliwassa; Testing: Visual: OK; Color: Various; Flashpoint: >140 F; pH: 10-14; Sulfide: Neg; Cyanide: Neg; Free Liquids: Yes; LDR: RCRA NOTIFICATION, NWW, STABILIZATION; Unloading: STU; Treatment: standard stabilization recipe for Caustic liquid wastes, VOC: {VOC}. Treatment SPECIAL NOTES: If no free liquids present, inspect each drum in shipment; All drums that are 100% solids can go to the STU for standard treatment recipe for nonsoil waste; for drums with free liquids, test 10% for flashpoint; if flashpoint > 140F, follow the standard stabilization recipe for liquid wastes. The profile composition reflects a borderline CCSS/CCS profile.{CP1_SUFFIX}",
    },
    {
        "key": "rl_cbprs_ph7",
        "category": "RCRA_LIQUIDS",
        "label": "CBPRS — Profiled pH 7",
        "win_codes": ["CBPRS"],
        "template": "BLWVI: Exp {EXP}. Sample: Coliwassa; Testing: Visual: OK; Color: Various; Flashpoint: >140 F; pH: 3-12; Sulfide: Neg; Cyanide: Neg; Free Liquids: Yes; LDR: RCRA NOTIFICATION, NWW, STABILIZATION; Unloading: STU; Treatment: standard stabilization recipe for liquid wastes, VOC: {VOC}.{CP1_SUFFIX}",
    },

    # =========================================================================
    # 4. RCRA SOLIDS IN DRUMS WVI
    # =========================================================================
    {
        "key": "rs_ccsm_ccs_ph7",
        "category": "RCRA_SOLIDS",
        "label": "CCSM – CCS — Profiled pH 7 (Stabsolids1)",
        "win_codes": ["CCSM"],
        "template": "BLWVI: Exp {EXP}. Sample: Scoop; Testing: Visual: OK; Color: Various; pH: 3-12; Sulfide: Neg; Cyanide: Neg; Free Liquids: No; LDR: RCRA NOTIFICATION, NWW, DEBRIS, TOXICITY; Unloading: STU; Treatment: If found initially acceptable, final code as Stabsolids1 for management as CCS (stabilization) waste, VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "rs_ccsm_gm",
        "category": "RCRA_SOLIDS",
        "label": "CCSM – GM — Shipment to GM (Stabsolids13)",
        "win_codes": ["CCSM"],
        "template": "BLWVI: Exp {EXP}. Sample: Scoop; Testing: Visual: OK; Color: Various; pH: 3-12; Sulfide: Neg; Cyanide: Neg; Free Liquids: No; LDR: RCRA NOTIFICATION, NWW, DEBRIS, TOXICITY; Unloading: STU; Treatment: If acceptable, final code as Stabsolids13 for shipment to GM as CCSM waste, VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "rs_ccsm_ccs_eval",
        "category": "RCRA_SOLIDS",
        "label": "CCSM – CCS ? — Evaluate Size/Nature (Stabsolids1 vs Stabsolids13)",
        "win_codes": ["CCSM"],
        "template": "BLWVI: Exp {EXP}. Sample: Scoop; Testing: Visual: OK; Color: Various; pH: 3-12; Sulfide: Neg; Cyanide: Neg; Free Liquids: No; LDR: RCRA NOTIFICATION, NWW, DEBRIS, TOXICITY; Unloading: STU; Treatment: During the sampling process evaluate suitability to process through STU. If waste is suitable based on the size and nature, final code as Stabsolids1 for management as CCS (stabilization) waste; If found unsuitable, based on size and nature of the waste, final code as Stabsolids13 for shipment to GM as CCSM waste. VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "rs_ccsm_electronics",
        "category": "RCRA_SOLIDS",
        "label": "CCSM — Electronics (Micro-Encapsulation + Standard PPE Note)",
        "win_codes": ["CCSM"],
        "template": "BLWVI: Exp {EXP}. Sample: Scoop; Testing: Visual: OK; Color: Various; pH: 3-12; Sulfide: Neg; Cyanide: Neg; Free Liquids: No; LDR: RCRA NOTIFICATION, NWW, DEBRIS, TOXICITY; Unloading: STU; Treatment: standard micro-encapsulation procedures, VOC: {VOC}. Health and Safety Note: Standard PPE acceptable when sampling these containers; upgraded PPE is not required per Ryan Taylor on 12/13/16.{CP1_SUFFIX}",
    },
    {
        "key": "rs_ccsm_cyanides",
        "category": "RCRA_SOLIDS",
        "label": "CCSM — Cyanides (Rattlers / Under Hood)",
        "win_codes": ["CCSM"],
        "template": "BLWVI: Exp {EXP}. Sample: Scoop; Testing: Visual: OK; Color: Various; pH: 3-12; Sulfide: Neg; Cyanide: Neg or Pos; Free Liquids: No; LDR: RCRA NOTIFICATION, NWW, DEBRIS, TOXICITY; Unloading: STU; Treatment: standard micro-encapsulation procedures, VOC: {VOC}. Special Handling Notes: Sampler and persons working with this material require to wear cyanide rattlers; Lab: work w/ under hood.{CP1_SUFFIX}",
    },
    {
        "key": "rs_ccsm_monolith",
        "category": "RCRA_SOLIDS",
        "label": "CCSM — Monolith Profiled pH 7 (Stabsolids13)",
        "win_codes": ["CCSM"],
        "template": "BLWVI: Exp {EXP}. Sample: N/A, Monolith; Testing: Visual: OK; Color: Various; LDR: RCRA NOTIFICATION, NWW, DEBRIS, TOXICITY; Unloading: STU; Treatment: If acceptable, final code as Stabsolids13 for shipment to GM as CCSM waste, VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "rs_ccsm_ph_lt2",
        "category": "RCRA_SOLIDS",
        "label": "CCSM — Profiled pH < 2 (pH 0.5–9.0)",
        "win_codes": ["CCSM"],
        "template": "BLWVI: Exp {EXP}. Sample: Scoop; Testing: Visual: OK; Color: Various; pH: 0.5-9.0; Sulfide: Neg; Cyanide: Neg; Free Liquids: No; LDR: RCRA NOTIFICATION, NWW, DEBRIS, TOXICITY; Unloading: STU; Treatment: standard micro-encapsulation procedures, VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "rs_ccsm_ph_21_69",
        "category": "RCRA_SOLIDS",
        "label": "CCSM — Profiled pH 2.1–6.9 (pH 2.1–9)",
        "win_codes": ["CCSM"],
        "template": "BLWVI: Exp {EXP}. Sample: Scoop; Testing: Visual: OK; Color: Various; pH: 2.1-9; Sulfide: Neg; Cyanide: Neg; Free Liquids: No; LDR: RCRA NOTIFICATION, NWW, DEBRIS, TOXICITY; Unloading: STU; Treatment: standard micro-encapsulation procedures, VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "rs_ccsm_ph_71_124",
        "category": "RCRA_SOLIDS",
        "label": "CCSM — Profiled pH 7.1–12.4 (pH 5–12.4)",
        "win_codes": ["CCSM"],
        "template": "BLWVI: Exp {EXP}. Sample: Scoop; Testing: Visual: OK; Color: Various; pH: 5-12.4; Sulfide: Neg; Cyanide: Neg; Free Liquids: No; LDR: RCRA NOTIFICATION, NWW, DEBRIS, TOXICITY; Unloading: STU; Treatment: standard micro-encapsulation procedures, VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "rs_ccsmn_norm",
        "category": "RCRA_SOLIDS",
        "label": "CCSMN — NORM Profiled pH 7.1–12.4",
        "win_codes": ["CCSMN", "CCSM"],
        "template": "BLWVI: Exp {EXP}. CONTAINS NORM. Sample: Scoop; Testing: Visual: OK; Color: Various; pH: 5-12.4; Sulfide: Neg; Cyanide: Neg; Free Liquids: No; LDR: RCRA NOTIFICATION, NWW, DEBRIS, TOXICITY; Unloading: STU; Treatment: standard micro-encapsulation procedures, VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "rs_ccs_monolith",
        "category": "RCRA_SOLIDS",
        "label": "CCS — Monolith Profiled pH 7",
        "win_codes": ["CCS"],
        "template": "BLWVI: Exp {EXP}. Sample: N/A, Monolith; Testing: Visual: OK; Color: Various; LDR: RCRA NOTIFICATION, NWW; Unloading: STU; Treatment: standard treatment recipe for nonsoil waste, VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "rs_ccs_crushed_bulbs",
        "category": "RCRA_SOLIDS",
        "label": "CCS — Crushed Light Bulbs Profiled pH 7 (PPE Note 11/8/16)",
        "win_codes": ["CCS"],
        "template": "BLWVI: Exp {EXP}. Sample: Scoop; Testing: Visual: OK; Color: Various; pH: 3-12; Sulfide: Neg; Cyanide: Neg; Free Liquids: No; LDR: RCRA NOTIFICATION, NWW; Unloading: STU; Treatment: standard treatment recipe for nonsoil waste, VOC: {VOC}. Health and Safety Note: Standard PPE acceptable when sampling these containers; upgraded PPE is not required per Ryan Taylor on 11/8/16.{CP1_SUFFIX}",
    },
    {
        "key": "rs_ccs_ca1_cyanides",
        "category": "RCRA_SOLIDS",
        "label": "CCS – CA1 — Cyanides Profiled pH 7 (Rattlers / Under Hood)",
        "win_codes": ["CCS"],
        "template": "BLWVI: Exp {EXP}. Sample: Scoop; Testing: Visual: OK; Color: Various; pH: 3-12; Sulfide: Neg; Cyanide: Neg or POS; Free Liquids: No; LDR: RCRA NOTIFICATION, NWW; Unloading: STU; Treatment: standard treatment recipe for nonsoil waste, VOC: {VOC}. Special Handling Notes: Sampler and persons working with this material require to wear cyanide rattlers; Lab: work w/ under hood.{CP1_SUFFIX}",
    },
    {
        "key": "rs_ccs_ph7",
        "category": "RCRA_SOLIDS",
        "label": "CCS — Profiled pH 7 (No Acidic / No Caustic)",
        "win_codes": ["CCS"],
        "template": "BLWVI: Exp {EXP}. Sample: Scoop; Testing: Visual: OK; Color: Various; pH: 3-12; Sulfide: Neg; Cyanide: Neg; Free Liquids: No; LDR: RCRA NOTIFICATION, NWW; Unloading: STU; Treatment: standard treatment recipe for nonsoil waste, VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "rs_ccs_ph_21_69",
        "category": "RCRA_SOLIDS",
        "label": "CCS — Profiled pH 2.1–6.9 (pH 2.1–9.0)",
        "win_codes": ["CCS"],
        "template": "BLWVI: Exp {EXP}. Sample: Scoop; Testing: Visual: OK; Color: Various; pH: 2.1-9.0; Sulfide: Neg; Cyanide: Neg; Free Liquids: No; LDR: RCRA NOTIFICATION, NWW; Unloading: STU; Treatment: standard treatment recipe for nonsoil waste, VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "rs_ccs_ph_71_124",
        "category": "RCRA_SOLIDS",
        "label": "CCS — Profiled pH 7.1–12.4 (pH 5–12.4)",
        "win_codes": ["CCS"],
        "template": "BLWVI: Exp {EXP}. Sample: Scoop; Testing: Visual: OK; Color: Various; pH: 5-12.4; Sulfide: Neg; Cyanide: Neg; Free Liquids: No; LDR: RCRA NOTIFICATION, NWW; Unloading: STU; Treatment: standard treatment recipe for nonsoil waste, VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "rs_ccs_ph_lt2",
        "category": "RCRA_SOLIDS",
        "label": "CCS — Profiled pH < 2 (pH 0.5–9.0)",
        "win_codes": ["CCS"],
        "template": "BLWVI: Exp {EXP}. Sample: Scoop; Testing: Visual: OK; Color: Various; pH: 0.5-9.0; Sulfide: Neg; Cyanide: Neg; Free Liquids: No; LDR: RCRA NOTIFICATION, NWW; Unloading: STU; Treatment: standard treatment recipe for nonsoil waste, VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "rs_ccs_ph_gt125",
        "category": "RCRA_SOLIDS",
        "label": "CCS — Profiled pH > 12.5 (pH 5–14)",
        "win_codes": ["CCS"],
        "template": "BLWVI: Exp {EXP}. Sample: Scoop; Testing: Visual: OK; Color: Various; pH: 5-14; Sulfide: Neg; Cyanide: Neg; Free Liquids: No; LDR: RCRA NOTIFICATION, NWW; Unloading: STU; Treatment: standard treatment recipe for nonsoil waste, VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "rs_ccs_ccss_borderline",
        "category": "RCRA_SOLIDS",
        "label": "CCS–CCSS Borderline — Profiled pH 7.1–12.4",
        "win_codes": ["CCS", "CCSS"],
        "template": "BLWVI: Exp {EXP}. Sample: Coliwassa or Scoop; Testing: Visual: OK; Color: Various; Flashpoint: >140 F; pH: 5-12.4; Sulfide: Neg; Cyanide: Neg; Free Liquids: Yes or No; LDR: RCRA NOTIFICATION/CERTIFICATION, NWW, STABILIZATION; Unloading: STU; VOC: {VOC}. Treatment SPECIAL NOTES: If no free liquids present, inspect each drum in shipment; All drums that are 100% solids can go to the STU for standard treatment recipe for nonsoil waste; for drums with free liquids, test 10% for flashpoint; if flashpoint > 140F, follow the standard stabilization recipe for liquid wastes. The profile composition reflects a borderline CCS/CCSS profile.{CP1_SUFFIX}",
    },
    {
        "key": "rs_ccsn_norm",
        "category": "RCRA_SOLIDS",
        "label": "CCSN — NORM Solid Profiled pH 2.1–6.9",
        "win_codes": ["CCSN", "CCS"],
        "template": "BLWVI: Exp {EXP}. CONTAINS NORM. Sample: Scoop; Testing: Visual: OK; Color: Various; pH: 2.1-9; Sulfide: Neg; Cyanide: Neg; Free Liquids: No; LDR: RCRA NOTIFICATION, NWW; Unloading: STU; Treatment: standard treatment recipe for nonsoil waste, VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "rs_cbpr_ph7",
        "category": "RCRA_SOLIDS",
        "label": "CBPR — Profiled pH 7 (Direct to Landfill)",
        "win_codes": ["CBPR"],
        "template": "BLWVI: Exp {EXP}. Sample: Scoop; Testing: Visual: OK; Color: Various; pH: 3-12; Sulfide: Neg; Cyanide: Neg; Free Liquids: No; LDR: RCRA NOTIFICATION, CERTIFICATION, NWW, Must reflect waste meeting all treatment standards; Unloading: STU; Treatment: N/A, Direct to landfill, VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "rs_cbpr_soil_char",
        "category": "RCRA_SOLIDS",
        "label": "CBPR — Soil Characteristic Profiled pH 7",
        "win_codes": ["CBPR"],
        "template": "BLWVI: Exp {EXP}. Sample: Scoop; Testing: Visual: OK; Color: Various; pH: 3-12; Sulfide: Neg; Cyanide: Neg; Free Liquids: No; LDR: RCRA NOTIFICATION, CERTIFICATION, NWW, Must reflect waste meeting all treatment SOIL standards. Additional LDR information 'does contain characteristic hazardous waste & does not exhibit a listed hazardous waste & complies with soil treatment standards...'; Unloading: STU; Treatment: N/A, Direct to landfill, VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "rs_cbpr_soil_listed",
        "category": "RCRA_SOLIDS",
        "label": "CBPR — Soil Listed Profiled pH 7",
        "win_codes": ["CBPR"],
        "template": "BLWVI: Exp {EXP}. Sample: Scoop; Testing: Visual: OK; Color: Various; pH: 3-12; Sulfide: Neg; Cyanide: Neg; Free Liquids: No; LDR: RCRA NOTIFICATION, CERTIFICATION, NWW, Must reflect waste meeting all treatment SOIL standards. Additional LDR information 'does contain listed hazardous waste & does not exhibit a characteristic of hazardous waste & complies with soil treatment standards...'; Unloading: STU; Treatment: N/A, Direct to landfill, VOC: {VOC}.{CP1_SUFFIX}",
    },
    {
        "key": "rs_ccsf_ph7",
        "category": "RCRA_SOLIDS",
        "label": "CCSF — Solid Profiled pH 7 (Meets Cyanide Stds)",
        "win_codes": ["CCSF"],
        "requires_analytical_date": True,
        "template": "BLWVI: Exp {EXP}. Sample: Scoop; Testing: Visual: OK; Color: Various; pH: 3-12; Sulfide: Neg; Cyanide: Neg; Free Liquids: No; LDR: RCRA CERTIFICATION, NOTIFICATION, NWW (Stabilization), Must indicate meets cyanide standards; Unloading: STU; Treatment: standard treatment recipe for nonsoil waste, VOC: {VOC}. New Supporting Analytical Before: {ANALYTICAL_DATE}.{CP1_SUFFIX}",
    },
    {
        "key": "rs_ccsf_ph_71_124",
        "category": "RCRA_SOLIDS",
        "label": "CCSF — Solid Profiled pH 7.1–12.4 (Meets Cyanide Stds)",
        "win_codes": ["CCSF"],
        "requires_analytical_date": True,
        "template": "BLWVI: Exp {EXP}. Sample: Scoop; Testing: Visual: OK; Color: Various; pH: 5-12.4; Sulfide: Neg; Cyanide: Neg; Free Liquids: No; LDR: RCRA CERTIFICATION, NOTIFICATION, NWW (Stabilization), Must indicate meets cyanide standards; Unloading: STU; Treatment: standard treatment recipe for nonsoil waste, VOC: {VOC}. New Supporting Analytical Before: {ANALYTICAL_DATE}.{CP1_SUFFIX}",
    },
]

DRUM_WVI_TEMPLATE_MAP = {t["key"]: t for t in DRUM_WVI_TEMPLATES}


def _parse_date_token(raw_date):
    s = str(raw_date or "").strip()
    if not s or s.lower() in ("none", "null", "nan", "no date", "tbd", "n/a", "xx/xx/xx"):
        return None
    token = s.split()[0].rstrip(".,;")
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%Y/%m/%d", "%m-%d-%Y", "%m-%d-%y"):
        try:
            return datetime.strptime(token, fmt).date()
        except ValueError:
            pass
    return None


def format_exp_date_for_wvi(raw_date):
    """Format expiration date cleanly as MM/DD/YYYY (fallback XX/XX/XX)."""
    if not raw_date:
        return "XX/XX/XX"
    dt = _parse_date_token(raw_date)
    if dt:
        return dt.strftime("%m/%d/%Y")
    s = str(raw_date).strip()
    return s if (s and s.lower() not in ("none", "null", "nan", "no date", "tbd", "n/a")) else "XX/XX/XX"


# Templates where a blank/unknown VOC should print as 0 (no sample taken / monolith / empty drums)
ZERO_DEFAULT_VOC_TEMPLATE_KEYS = (
    "nrs_asbestos_612",
    "nrs_asbestos_151",
    "nrs_d80l_visual",
    "nrs_monolith_ballasts",
    "nrs_cbp_empty_drums",
    "rs_ccsm_monolith",
    "rs_ccs_monolith",
    "nrl_cbps_hhw612_lt2",
    "nrs_cbp_mercury",
)


def format_voc_for_wvi(raw_voc, is_zero_default=False):
    """Format VOC ppm value cleanly for BLWVI text."""
    if raw_voc is None or str(raw_voc).strip().upper() in ("", "NONE", "NAN", "NULL", "TBD"):
        return "0" if is_zero_default else "XXX"
    try:
        val = float(raw_voc)
        if val < 0:
            return "0" if is_zero_default else "XXX"
        # Preserve meaningful decimals (e.g. 0.133 ppm) while keeping whole numbers clean (278.0 -> 278)
        txt = f"{round(val, 3):.3f}".rstrip("0").rstrip(".")
        return txt or "0"
    except (ValueError, TypeError):
        return str(raw_voc).strip()


def _extract_ph_midpoint(ph_str):
    if not ph_str:
        return None
    s = str(ph_str).strip().upper()
    if s == "7" or "NEUTRAL" in s:
        return 7.0
    if "<2" in s or "< 2" in s or "<=2" in s or "<= 2" in s:
        return 1.5
    if ">12.5" in s or "> 12.5" in s or ">=12.5" in s or ">= 12.5" in s:
        return 13.0
    nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", s)]
    if not nums:
        return None
    if len(nums) == 1:
        return nums[0]
    lo, hi = min(nums), max(nums)
    # Broad neutral screening bands stored in BL DB (e.g. '3-12', '4-10', '2.5-12') map to Neutral pH 7 (3-12)
    if lo <= 4.5 and hi >= 9.5:
        return 7.0
    return (lo + hi) / 2.0


def _is_liquid_profile(profile_dict):
    win = str(profile_dict.get("win_code") or "").strip().upper()
    if win in ("CBPS", "CNOS", "CNOSV", "CCSS", "CCSSN", "CBPRS", "BL-AFFF"):
        return True
    if win in ("CBP", "CNO", "CNON", "CNIA", "CCS", "CCSM", "CCSMN", "CBPR", "D80L", "LLF"):
        return False
    fl = str(profile_dict.get("free_liquids") or "").strip().upper()
    phys = str(profile_dict.get("physical_appearance") or profile_dict.get("physical_description") or "").strip().upper()
    if fl in ("YES", "Y", "TRUE") or "LIQUID" in phys or "SLUDGE" in phys:
        return True
    return False


def _is_rcra_profile(profile_dict):
    win = str(profile_dict.get("win_code") or "").strip().upper()
    if win in ("CCS", "CCSS", "CCSM", "CCSMN", "CCSN", "CCSSN", "CBPR", "CBPRS", "CCSF"):
        return True
    if win in ("CBP", "CBPS", "CNO", "CNOS", "CNOSV", "CNON", "CNIA", "D80L"):
        return False
    fed = str(profile_dict.get("federal_waste_code") or profile_dict.get("federal_waste_codes") or "").strip().upper()
    rcra = str(profile_dict.get("rcra") or "").strip().upper()
    if rcra in ("YES", "Y", "1", "TRUE", "RCRA"):
        return True
    if fed and fed not in ("NONE", "N/A", "NA", "NON-RCRA", "-"):
        return True
    return False


def recommend_drum_wvi_template(profile_dict):
    """Smart rule-based matcher picking the best Buttonwillow Drum WVI template key."""
    if not profile_dict:
        return "nrs_cbp_ph7_neutral"

    win = str(profile_dict.get("win_code") or "").strip().upper()
    prof_num = str(profile_dict.get("profile_number") or profile_dict.get("profile") or "").strip().upper()
    desc = " ".join(
        str(profile_dict.get(k) or "")
        for k in (
            "waste_description",
            "waste_name",
            "dot_description",
            "special_handling",
            "special_instructions",
            "treatment_recipe",
            "physical_appearance",
            "physical_description",
            "lab_number",
            "lab_num",
        )
    ).upper()
    state_codes = str(profile_dict.get("state_waste_code") or profile_dict.get("state_waste_codes") or "").upper()
    ph_mid = _extract_ph_midpoint(profile_dict.get("ph_range"))

    # 1. Visual-Only / Asbestos / D80L
    if win == "CNIA" or "CNIA" in prof_num or "ASBESTOS" in desc:
        if "151" in state_codes:
            return "nrs_asbestos_151"
        return "nrs_asbestos_612"
    if win == "D80L" or "D80L" in prof_num:
        return "nrs_d80l_visual"

    # 2. Specific WIN code & specialty keywords
    is_liq = _is_liquid_profile(profile_dict)
    is_rcra = _is_rcra_profile(profile_dict)
    has_norm = (win in ("CNON", "CCSN", "CCSSN", "CCSMN")) or ("NORM" in desc)
    has_mono = "MONOLITH" in desc or "MONO" in str(profile_dict.get("lab_number") or "").upper()

    if is_rcra and is_liq:
        if has_norm or win == "CCSSN":
            return "rl_ccssn_norm"
        if win == "CCSF":
            return "rl_ccsf_ph7"
        if win == "CBPRS":
            return "rl_cbprs_ph7"
        if ph_mid is not None:
            if ph_mid > 12.5:
                return "rl_ccss_ph_gt125_d002"
            if ph_mid < 2.0:
                return "rl_ccss_ph_lt2_d002"
            if ph_mid < 6.95:
                return "rl_ccss_ph_21_69"
            if ph_mid > 7.05:
                return "rl_ccss_ph_71_124"
        return "rl_ccss_ph7"

    if is_rcra and not is_liq:
        if win == "CBPR":
            if "SOIL" in desc and "LISTED" in desc:
                return "rs_cbpr_soil_listed"
            if "SOIL" in desc:
                return "rs_cbpr_soil_char"
            return "rs_cbpr_ph7"
        if win == "CCSF":
            if ph_mid is not None and ph_mid > 7.05:
                return "rs_ccsf_ph_71_124"
            return "rs_ccsf_ph7"
        if win in ("CCSM", "CCSMN"):
            if has_norm or win == "CCSMN":
                return "rs_ccsmn_norm"
            if has_mono:
                return "rs_ccsm_monolith"
            if "ELECTRONIC" in desc:
                return "rs_ccsm_electronics"
            if "CYANIDE" in desc:
                return "rs_ccsm_cyanides"
            if ph_mid is not None:
                if ph_mid < 2.0:
                    return "rs_ccsm_ph_lt2"
                if ph_mid < 6.95:
                    return "rs_ccsm_ph_21_69"
                if ph_mid > 7.05:
                    return "rs_ccsm_ph_71_124"
            return "rs_ccsm_ccs_ph7"
        # CCS / CCSN
        if has_norm or win == "CCSN":
            return "rs_ccsn_norm"
        if has_mono:
            return "rs_ccs_monolith"
        if "BULB" in desc or "LAMP" in desc:
            return "rs_ccs_crushed_bulbs"
        if "CYANIDE" in desc:
            return "rs_ccs_ca1_cyanides"
        if ph_mid is not None:
            if ph_mid < 2.0:
                return "rs_ccs_ph_lt2"
            if ph_mid > 12.5:
                return "rs_ccs_ph_gt125"
            if ph_mid < 6.95:
                return "rs_ccs_ph_21_69"
            if ph_mid > 7.05:
                return "rs_ccs_ph_71_124"
        return "rs_ccs_ph7"

    if not is_rcra and is_liq:
        if "AFFF" in desc or win == "BL-AFFF":
            return "nrl_bl_afff"
        if win == "CNOSV" or "CHLORNOIL" in desc:
            return "nrl_cnosv"
        if has_norm:
            return "nrl_cbps_norm"
        if "BIODEG" in desc or "CORN COB" in desc or "SAWDUST" in desc:
            return "nrl_cbps_biodegradables"
        if any(k in desc for k in ("LATEX", "VIAL", "ION EXCHANGE", "UNDRAINED FILTER")):
            return "nrl_cbps_latex_vials_filters"
        if "STABSOLID 8" in desc or "STABSOLIDS 8" in desc:
            return "nrl_cbps_stabsolids8"
        if ph_mid is not None:
            if ph_mid > 12.5:
                return "nrl_cbps_cesqg_gt125"
            if ph_mid < 2.0:
                return "nrl_cbps_hhw612_lt2"
            if ph_mid < 6.95:
                return "nrl_cbps_ph_21_69"
            if ph_mid > 7.05:
                return "nrl_cbps_ph_71_124"
        return "nrl_cbps_ph7_neutral"

    # Non-RCRA Solids (CBP / CNO / CNON)
    if "APHIS" in desc:
        return "nrs_cbp_aphis"
    if "FOREIGN SOIL" in desc or win == "CBP-FS":
        return "nrs_cbp_fs"
    if has_norm:
        return "nrs_cbp_norm"
    if "KMNO4" in desc or "PERMANGANATE" in desc:
        return "nrs_cbp_kmno4"
    if "SELF-HEAT" in desc or "SELF HEAT" in desc:
        return "nrs_cbp_self_heating"
    if "MERCURY" in desc:
        return "nrs_cbp_mercury"
    if "CYANIDE" in desc:
        return "nrs_cbp_cyanides"
    if "CORN COB" in desc or "SAWDUST" in desc or "BIODEG" in desc:
        return "nrs_cbp_corn_cob_sawdust"
    if "ELECTRONIC" in desc:
        return "nrs_cbp_electronics"
    if "BALLAST" in desc or has_mono:
        return "nrs_monolith_ballasts"
    if "EMPTY DRUM" in desc:
        return "nrs_cbp_empty_drums"
    if "BOTTLE" in desc:
        return "nrs_cbp_bottles"
    if "SULFUR" in desc:
        return "nrs_cbp_sulfur"
    if "BAGHOUSE" in desc:
        return "nrs_cbp_ca_baghouse_meets"
    if "ASH" in desc and "FLY ASH" not in desc:
        return "nrs_cbp_ca_ash_meets"
    if "DUST" in desc and "SANDING" not in desc:
        return "nrs_cbp_dust"
    if ph_mid is not None:
        if ph_mid <= 2.0:
            return "nrs_cbp_ph_le2_acid_nonhomog"
        if ph_mid >= 12.5:
            return "nrs_cbp_ph_ge125_caustic_nonhomog"
        if ph_mid < 6.95:
            return "nrs_cbp_ph_21_69_neutral"
        if ph_mid > 7.05:
            return "nrs_cbp_ph_71_124_neutral"
    return "nrs_cbp_ph7_neutral"


def parse_special_flags(raw_flags):
    """Normalize special flags from list, JSON string, or comma-separated string."""
    if not raw_flags:
        return []
    if isinstance(raw_flags, (list, tuple, set)):
        items = list(raw_flags)
    else:
        s = str(raw_flags).strip()
        if not s:
            return []
        try:
            parsed = json.loads(s)
            items = parsed if isinstance(parsed, list) else [str(parsed)]
        except Exception:
            items = [x.strip() for x in s.split(",") if x.strip()]
    return [k for k in items if k in _SPECIAL_FLAG_MAP]


def render_drum_wvi_text(
    template_key,
    exp_date="",
    voc="",
    cp1_lab="",
    special_flags=None,
    analytical_date="",
):
    """Interpolate placeholders and append any enabled standard SPECIAL INSTRUCTIONS."""
    tpl = DRUM_WVI_TEMPLATE_MAP.get(template_key) or DRUM_WVI_TEMPLATE_MAP["nrs_cbp_ph7_neutral"]
    exp_fmt = format_exp_date_for_wvi(exp_date)
    is_zero_tpl = template_key in ZERO_DEFAULT_VOC_TEMPLATE_KEYS
    voc_fmt = format_voc_for_wvi(voc, is_zero_default=is_zero_tpl)
    cp1_clean = str(cp1_lab or "").strip()
    if cp1_clean.lower() in ("none", "null", "nan", "-", "n/a"):
        cp1_clean = ""
    cp1_suffix = f" CP-1: {cp1_clean}" if cp1_clean else ""
    anal_fmt = format_exp_date_for_wvi(analytical_date) if analytical_date else "XX/XX/XX"

    body = tpl["template"].format(
        EXP=exp_fmt,
        VOC=voc_fmt,
        CP1_SUFFIX=cp1_suffix,
        ANALYTICAL_DATE=anal_fmt,
    ).strip()

    flags = parse_special_flags(special_flags)
    if flags:
        extras = [_SPECIAL_FLAG_MAP[k]["text"] for k in flags]
        body = body + "  " + " ".join(extras)
    return body


def is_profile_expired_for_wvi(profile_dict, today_date=None):
    """
    Return True if the profile is expired (or pending/inactive) and therefore needs a
    WINWeb WVI update; non-expired active profiles are assumed current with WINWeb unless
    explicitly modified in the Hub or manually flagged unsynced.
    """
    p = profile_dict or {}
    raw_status = str(p.get("status") or "").strip().upper()
    if raw_status in ("EXPIRED", "EXP", "INACTIVE", "RECERTIFICATION", "S", "PENDING", "NOT APPROVED", "NOT FOUND", "NEW PROFILE", "NEW"):
        return True
    if "EXPIRED" in raw_status or "RECERT" in raw_status or "PENDING" in raw_status or "NEW PROFILE" in raw_status:
        return True

    exp_raw = str(p.get("expiration_date") or "").strip()
    if not exp_raw or exp_raw.lower() in ("none", "null", "nan", "no date", "tbd", "n/a", "xx/xx/xx"):
        return False

    today_dt = today_date or datetime.now().date()
    exp_dt = _parse_date_token(exp_raw)
    if exp_dt:
        return exp_dt < today_dt
    return False


def resolve_profile_drum_wvi(profile_dict, today_date=None):
    """
    Resolve the effective BLWVI instruction string and WINWeb sync state for a profile.

    Sync Rule:
      - Explicitly marked Synced (`drum_wvi_winweb_synced == 1`):
            is_synced=True, needs_winweb_update=False, source='SAVED_SYNCED'
      - Explicitly flagged Unsynced (`drum_wvi_winweb_synced == -1`) OR user saved custom
        `drum_wvi_text` in the Hub without marking Synced yet:
            is_synced=False, needs_winweb_update=True, source='SAVED_UNSYNCED' | 'FLAGGED_UNSYNCED'
      - Untouched in Hub (`drum_wvi_text` empty and `drum_wvi_winweb_synced in (0, None)`):
          * If profile is NOT expired -> Assumed current with WINWeb:
                is_synced=True, assumed_current=True, needs_winweb_update=False, source='ASSUMED_CURRENT'
          * If profile IS expired/pending -> Flagged for WINWeb WVI update:
                is_synced=False, assumed_current=False, needs_winweb_update=True, source='EXPIRED_NEEDS_UPDATE'
    """
    p = profile_dict or {}
    saved_text = str(p.get("drum_wvi_text") or "").strip()
    try:
        raw_sync_val = int(p.get("drum_wvi_winweb_synced") or 0)
    except (ValueError, TypeError):
        raw_sync_val = 1 if bool(p.get("drum_wvi_winweb_synced")) else 0

    synced_at = str(p.get("drum_wvi_synced_at") or "").strip()
    saved_flags = parse_special_flags(p.get("drum_wvi_special_flags"))
    rec_key = str(p.get("drum_wvi_template_key") or "").strip()
    if rec_key not in DRUM_WVI_TEMPLATE_MAP:
        rec_key = recommend_drum_wvi_template(p)
    tpl_obj = DRUM_WVI_TEMPLATE_MAP.get(rec_key, DRUM_WVI_TEMPLATE_MAP["nrs_cbp_ph7_neutral"])

    is_expired = is_profile_expired_for_wvi(p, today_date=today_date)

    eff_text = saved_text or render_drum_wvi_text(
        rec_key,
        exp_date=p.get("expiration_date") or "",
        voc=p.get("voc_percentage") if p.get("voc_percentage") is not None else p.get("voc_ppm"),
        cp1_lab=p.get("lab_number") or p.get("lab_num") or "",
        special_flags=saved_flags,
    )

    if raw_sync_val == 1:
        return {
            "text": eff_text,
            "template_key": rec_key,
            "template_label": tpl_obj["label"],
            "source": "SAVED_SYNCED",
            "is_synced": True,
            "assumed_current": False,
            "needs_winweb_update": False,
            "synced_at": synced_at,
            "special_flags": saved_flags,
        }

    if raw_sync_val == -1:
        return {
            "text": eff_text,
            "template_key": rec_key,
            "template_label": tpl_obj["label"],
            "source": "SAVED_UNSYNCED" if saved_text else "FLAGGED_UNSYNCED",
            "is_synced": False,
            "assumed_current": False,
            "needs_winweb_update": True,
            "synced_at": "",
            "special_flags": saved_flags,
        }

    if saved_text:
        return {
            "text": saved_text,
            "template_key": rec_key,
            "template_label": tpl_obj["label"],
            "source": "SAVED_UNSYNCED",
            "is_synced": False,
            "assumed_current": False,
            "needs_winweb_update": True,
            "synced_at": "",
            "special_flags": saved_flags,
        }

    if not is_expired:
        return {
            "text": eff_text,
            "template_key": rec_key,
            "template_label": tpl_obj["label"],
            "source": "ASSUMED_CURRENT",
            "is_synced": True,
            "assumed_current": True,
            "needs_winweb_update": False,
            "synced_at": "",
            "special_flags": saved_flags,
        }

    return {
        "text": eff_text,
        "template_key": rec_key,
        "template_label": tpl_obj["label"],
        "source": "EXPIRED_NEEDS_UPDATE",
        "is_synced": False,
        "assumed_current": False,
        "needs_winweb_update": True,
        "synced_at": "",
        "special_flags": saved_flags,
    }


def get_drum_wvi_catalog():
    """Return JSON-serializable catalog of categories, templates, and special flags for UI."""
    return {
        "categories": DRUM_WVI_CATEGORIES,
        "templates": DRUM_WVI_TEMPLATES,
        "special_flags": DRUM_WVI_SPECIAL_FLAGS,
    }
