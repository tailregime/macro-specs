
from copy import deepcopy
import json
from pathlib import Path
import unittest

from jsonschema import Draft202012Validator, FormatChecker

from fdic_bankfind import FINANCIALS, PANEL_FIELDS
from metrics import METHODS
from refresh import (
    ROOT, component_fields, load_schema_validators, load_specs, series_specs, validate_computation,
    validate_display_hints,
)

COMMON_PITFALLS = ("look-ahead", "thousands of dollars", "active:1", "survivorship", "revised risview panel",
                   "row-level accounting guard")
CRE_SPECS = {"us_banks_cre_concentration_breach_share", "us_banks_cre_to_capital_p90", "us_banks_cre_breach_count"}


class CatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.specs = load_specs()
        cls.validator, cls.variant_validator = load_schema_validators()

    def test_catalog_has_six_specs_matching_filenames_and_schema(self):
        self.assertEqual(len(self.specs), 6)
        self.assertEqual(
            set(self.specs),
            {"us_banks_cre_concentration_breach_share", "us_banks_cre_to_capital_p90", "us_banks_noncurrent_cre_rate",
             "us_banks_securities_to_equity_tail", "us_banks_brokered_deposits_share", "us_banks_cre_breach_count"},
        )
        for indicator_id, variant, spec in series_specs(self.specs):
            validator = self.variant_validator if variant else self.validator
            self.assertEqual(list(validator.iter_errors(spec)), [], f"{indicator_id}/{variant}")
            self.assertEqual(spec["frequency"], "quarterly")
            self.assertEqual(spec["publication_lag"], {
                "filing_deadline_days": 30, "release_days_min": 45, "release_days_max": 55,
                "available_from_rule": "report_date + 55 calendar days",
                "vintage_mode": "publication_lag_gated_revised_panel",
                "vintage_note": ("as_of enforces the +55 calendar day Call Report bulk publication lag (available_from = "
                                 "quarter_end + 55 days) over the FDIC revised RISVIEW panel captured on "
                                 "snapshot_captured_at; it does not reconstruct unrevised initial-filing vintages, so "
                                 "values may include FDIC corrections."),
            })
            self.assertIn("+55", spec["publication_lag"]["vintage_note"])
            self.assertIn("not reconstruct", spec["publication_lag"]["vintage_note"].replace("does not reconstruct", "not reconstruct"))
            self.assertIn(spec["computation"]["method"], METHODS)
            equity_basis = indicator_id == "us_banks_cre_concentration_breach_share" and variant == "equity_capital_basis"
            self.assertEqual("capital_denominator" in spec, indicator_id in CRE_SPECS and not equity_basis)
            for term in spec["components"]:
                primary = term["source"]["primary"]
                self.assertEqual(primary["endpoint"], FINANCIALS)
                self.assertEqual(primary["provider"], "fdic_bankfind")
                self.assertEqual(primary["rights"]["commercial_use"], "permitted")
                self.assertEqual(term["source"]["crosscheck"], None)

    def test_cre_specs_define_the_cblr_aware_capital_denominator(self):
        for indicator_id in CRE_SPECS:
            for variant, spec in [("base", self.specs[indicator_id]), *self.specs[indicator_id].get("variants", {}).items()]:
                if indicator_id == "us_banks_cre_concentration_breach_share" and variant == "equity_capital_basis":
                    self.assertNotIn("capital_denominator", spec)
                    continue
                with self.subTest(indicator=indicator_id, variant=variant):
                    self.assertEqual(spec["capital_denominator"], {
                        "primary": "RBC", "cblr_fallback": "RBCT1J + max(LNATRES, 0)", "cblr_effective_repdte": "20200331",
                        "min_capital_thousands_usd": 100, "min_capital_to_assets": 0.005})
                    self.assertIn("RBCT1J", spec["formula"])
                    self.assertIn("max(LNATRES, 0)", spec["formula"])
                    self.assertTrue({"RBC", "RBCT1J", "LNATRES", "REPDTE"} <= component_fields(spec))
                    self.assertIn("cblr discontinuity", " ".join(spec["pitfalls"]).lower())
                    self.assertFalse(any("report LNRENROW" in pitfall for pitfall in spec["pitfalls"]),
                                     "owner-occupied CRE is reported by nearly all regional banks, do not blame LNRENROW")

    def test_every_spec_documents_lag_units_survivorship_and_merge_pitfalls(self):
        for indicator_id, variant, spec in series_specs(self.specs):
            joined = " ".join(spec["pitfalls"]).lower()
            for fragment in COMMON_PITFALLS:
                self.assertIn(fragment, joined, f"{indicator_id}/{variant} lacks pitfall {fragment!r}")
            self.assertGreaterEqual(len(spec["pitfalls"]), 5)
            self.assertGreaterEqual(len(spec["caveats"]), 1)

    def test_universe_tiers_use_thousands_of_dollars(self):
        regional = self.specs["us_banks_cre_concentration_breach_share"]["universe"]
        self.assertEqual((regional["min_total_assets_thousands_usd"], regional["max_total_assets_thousands_usd"]),
                         (1_000_000, 100_000_000))
        self.assertEqual(self.specs["us_banks_cre_to_capital_p90"]["universe"]["min_total_assets_thousands_usd"], 1_000_000)
        self.assertIsNone(self.specs["us_banks_noncurrent_cre_rate"]["universe"]["max_total_assets_thousands_usd"])

    def test_schema_rejects_weekly_frequency_domestic_sources_and_fabricated_lags(self):
        base = deepcopy(self.specs["us_banks_brokered_deposits_share"])
        cases = (
            ("weekly", lambda s: s.__setitem__("frequency", "weekly"), "frequency"),
            ("lag_rule", lambda s: s["publication_lag"].__setitem__("available_from_rule", "report_date + 1 day"),
             "available_from_rule"),
            ("release_days", lambda s: s["publication_lag"].__setitem__("release_days_max", 30), "release_days_max"),
            ("vintage_mode", lambda s: s["publication_lag"].__setitem__("vintage_mode", "archival_vintages"),
             "vintage_mode"),
            ("unit", lambda s: s.__setitem__("unit", "usd_billion"), "unit"),
            ("provider", lambda s: s["components"][0]["source"]["primary"].__setitem__("provider", "example_vendor"),
             "provider"),
            ("endpoint", lambda s: s["components"][0]["source"]["primary"].__setitem__(
                "endpoint", "https://example.invalid/financials"), "endpoint"),
            ("rights", lambda s: s["components"][0]["source"]["primary"]["rights"].__setitem__(
                "commercial_use", "free_for_all"), "commercial_use"),
            ("missing_pitfalls", lambda s: s.__setitem__("pitfalls", []), "pitfalls"),
            ("method", lambda s: s["computation"].__setitem__("method", "average"), "method"),
            ("crosscheck", lambda s: s["components"][0]["source"].__setitem__("crosscheck", {"provider": "example_vendor"}),
             "crosscheck"),
            ("extra_key", lambda s: s.__setitem__("domestic_source", "x"), "domestic_source"),
        )
        for name, mutate, path in cases:
            spec = deepcopy(base)
            mutate(spec)
            errors = list(self.validator.iter_errors(spec))
            self.assertTrue(errors, f"Expected schema error for {name}")
            error = errors[0]
            self.assertTrue(path in str(error.json_path) or path in error.message,
                            f"{name}: unexpected first error {error.json_path}: {error.message}")
        capital = deepcopy(self.specs["us_banks_cre_to_capital_p90"])
        capital["capital_denominator"]["min_capital_to_assets"] = 0.5
        self.assertTrue(list(self.validator.iter_errors(capital)))

    def test_computation_validation_rejects_inconsistent_specs(self):
        cases = (
            ("unknown_method", lambda s: s["computation"].__setitem__("method", "p95"), "unknown computation method"),
            ("missing_field", lambda s: s["components"][0]["source"]["primary"]["fields"].remove("RBC"),
             "needs component fields"),
            ("stray_formula_field", lambda s: s.__setitem__("formula", s["formula"] + " + NUMBR"),
             "outside its components"),
            ("formula_omits_method_field", lambda s: s.__setitem__(
                "formula", "100 * count(1) / count(defined ratio)"), "must mention every field"),
            ("endpoint", lambda s: s["components"][0]["source"]["primary"].__setitem__(
                "endpoint", "https://example.invalid"), "primary endpoint must be"),
            ("undownloaded_field", lambda s: s["components"][0]["source"]["primary"]["fields"].append("NOPE"),
             "not downloaded by the fetcher"),
        )
        for name, mutate, pattern in cases:
            spec = deepcopy(self.specs["us_banks_cre_concentration_breach_share"])
            mutate(spec)
            with self.subTest(case=name), self.assertRaisesRegex(ValueError, pattern):
                validate_computation(spec["id"], None, spec)
        for spec in self.specs.values():
            for name, variant in spec.get("variants", {}).items():
                validate_computation(spec["id"], name, variant)

    def test_component_fields_are_all_downloaded_by_the_fetcher(self):
        for _, _, spec in series_specs(self.specs):
            self.assertLessEqual(component_fields(spec), set(PANEL_FIELDS))

    def test_display_hints_are_consistent_and_threshold_lines_are_canonical(self):
        validate_display_hints(self.specs)
        for indicator_id, variant, spec in series_specs(self.specs):
            hint = spec.get("display_hint")
            if hint is None:
                continue
            self.assertEqual(hint["polarity"], "higher_riskier")
            self.assertFalse(hint["allow_dual_axis"])
            self.assertTrue(hint["suggested_y_axis"]["zero_baseline"])
            for line in hint.get("reference_lines", []):
                self.assertEqual(line["value"], spec["computation"]["threshold_pct"])
        self.assertEqual(
            self.specs["us_banks_cre_to_capital_p90"]["display_hint"]["reference_lines"],
            [{"value": 300, "label": "Interagency CRE supervisory threshold (300%)"}],
        )
        self.assertEqual(self.specs["us_banks_cre_concentration_breach_share"]["display_hint"]["reference_lines"], [])

    def test_display_hint_semantic_validation(self):
        cases = (
            ("symbol", lambda s: s["us_banks_cre_breach_count"]["display_hint"]["unit_display"].__setitem__("symbol", "%"),
             "unit_display.symbol must be"),
            ("axis_group", lambda s: s["us_banks_noncurrent_cre_rate"]["display_hint"]["suggested_y_axis"].__setitem__(
                "axis_group", "count"), "does not match unit"),
            ("self_overlay", lambda s: s["us_banks_noncurrent_cre_rate"]["display_hint"]["overlay_compatible_with"].append(
                "us_banks_noncurrent_cre_rate"), "cannot include itself"),
            ("unknown_peer", lambda s: s["us_banks_noncurrent_cre_rate"]["display_hint"]["overlay_compatible_with"].append(
                "sofr"), "unknown indicator"),
            ("fabricated_line", lambda s: s["us_banks_noncurrent_cre_rate"]["display_hint"].__setitem__(
                "reference_lines", [{"value": 300, "label": "Made up"}]), "may only restate the spec threshold"),
            ("cross_unit_overlay", lambda s: s["us_banks_noncurrent_cre_rate"]["display_hint"]["overlay_compatible_with"].append(
                "us_banks_cre_breach_count"), "must share unit"),
        )
        for name, mutate, pattern in cases:
            specs = deepcopy(self.specs)
            mutate(specs)
            with self.subTest(case=name), self.assertRaisesRegex(ValueError, pattern):
                validate_display_hints(specs)

    def test_count_indicator_has_count_symbol_and_spec_files_are_ascii(self):
        hint = self.specs["us_banks_cre_breach_count"]["display_hint"]
        self.assertEqual((hint["unit_display"]["symbol"], hint["suggested_y_axis"]["axis_group"]), ("banks", "count"))
        for path in (ROOT / "indicators").glob("*.json"):
            self.assertTrue(path.read_text(encoding="utf-8").isascii(), path.name)
            self.assertIsInstance(json.loads(path.read_text(encoding="utf-8"))["schema_version"], int)

    def test_brokered_deposit_caveat_states_the_rc_o_uninsured_deposit_position_accurately(self):
        caveats = " ".join(self.specs["us_banks_brokered_deposits_share"]["caveats"]).lower()
        self.assertIn("schedule rc-o, memorandum item 2", caveats)
        self.assertIn("depuna", caveats)
        self.assertIn("usd 1 billion or more", caveats)
        self.assertIn("uniformly", caveats)
        self.assertNotIn("not reported in the call report", caveats)

    def test_asset_weighted_breach_share_states_one_denominator_everywhere(self):
        spec = self.specs["us_banks_cre_concentration_breach_share"]["variants"]["asset_weighted"]
        for text in (spec["definition"], spec["formula"], spec["unit_conversion"]):
            self.assertIn("defined ratio", text.lower())
        self.assertIn("total assets", spec["definition"].lower())
        self.assertIn("sum(ASSET", spec["formula"])
        self.assertEqual(spec["computation"]["threshold_pct"], 300)
        self.assertEqual(self.specs["us_banks_cre_to_capital_p90"]["computation"]["percentile"], 0.9)
        regional = self.specs["us_banks_cre_concentration_breach_share"]["universe"]
        self.assertEqual((regional["min_total_assets_thousands_usd"], regional["max_total_assets_thousands_usd"]),
                         (1_000_000, 100_000_000))


if __name__ == "__main__":
    unittest.main()
