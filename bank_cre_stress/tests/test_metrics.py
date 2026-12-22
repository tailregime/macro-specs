
from copy import deepcopy
from datetime import date, timedelta
import unittest

from metrics import (
    AVAILABLE_AFTER_DAYS, METHOD_FAMILY, METHODS, aggregate_ratio, breach_share, by_quarter, compute, coverage, derive,
    excluded_families, in_tier, large, percentile, regional, regulatory_capital, tail_ratio,
)
from refresh import load_specs
from tests.test_crossfoot import bank, panel

SPECS = load_specs()


class MetricTests(unittest.TestCase):
    def test_percentile_uses_linear_interpolation(self):
        self.assertEqual(percentile([], .9), None)
        self.assertEqual(percentile([5], .9), 5)
        self.assertEqual(percentile([1, 2, 3, 4], .5), 2.5)
        self.assertEqual(percentile(list(range(1, 11)), .9), 9.1)
        self.assertEqual(percentile(list(range(1, 11)), 1), 10)

    def test_regulatory_capital_uses_rbc_then_cblr_tier1_plus_allowance(self):
        self.assertEqual(regulatory_capital(bank(1, RBC=400_000, RBCT1J=300_000, LNATRES=20_000)), 400_000)
        cblr = bank(1, RBC=0, RBCT1J=300_000, LNATRES=20_000)
        self.assertEqual(regulatory_capital(cblr), 320_000)
        self.assertEqual(regulatory_capital(bank(1, RBC=None, RBCT1J=300_000, LNATRES=None)), 300_000)
        self.assertEqual(regulatory_capital(bank(1, RBC=0, RBCT1J=300_000, LNATRES=-5)), 300_000)
        # Before the CBLR framework existed, a zero RBC is undefined, never Tier 1.
        self.assertIsNone(regulatory_capital(bank(1, RBC=0, RBCT1J=300_000, REPDTE="20191231")))
        # Stub denominators: below USD 100 thousand, or below 0.5% of assets.
        self.assertIsNone(regulatory_capital(bank(1, RBC=99)))
        self.assertIsNone(regulatory_capital(bank(1, RBC=5_000, ASSET=2_000_000)))
        self.assertEqual(regulatory_capital(bank(1, RBC=10_000)), 10_000)
        self.assertIsNone(regulatory_capital(bank(1, RBC=0, RBCT1J=None)))

    def test_cblr_capital_keeps_the_regional_universe_continuous_across_2020(self):
        """CBLR reporters (RBC = 0 from 2020 Q1) must stay in the CRE ratio universe instead of dropping out."""
        rows = [bank(10000 + i) for i in range(4200)]
        before = by_quarter([dict(row, REPDTE="20191231") for row in rows])
        after = by_quarter([dict(row, REPDTE="20200331", RBC=0, RBCT1J=380_000) for row in rows])
        self.assertEqual(coverage(before)["20191231"]["capital_denominator"],
                         {"total_risk_based_capital": 4200, "cblr_tier1_plus_allowance": 0, "undefined": 0})
        self.assertEqual(coverage(after)["20200331"]["capital_denominator"],
                         {"total_risk_based_capital": 0, "cblr_tier1_plus_allowance": 4200, "undefined": 0})
        spec = SPECS["us_banks_cre_concentration_breach_share"]
        self.assertEqual([obs["n"] for obs in compute(spec, before)], [4200])
        self.assertEqual([obs["n"] for obs in compute(spec, after)], [4200])
        p90 = compute(SPECS["us_banks_cre_to_capital_p90"], after)
        self.assertAlmostEqual(p90[0]["value"], 225.0, places=3)  # 900,000 / (380,000 + 20,000)
        broken = deepcopy(rows[:10])
        for row in broken:
            row.update(RBC=0, RBCT1J=None, REPDTE="20200331")
        self.assertEqual(coverage(by_quarter(broken))["20200331"]["capital_denominator"]["undefined"], 10)

    def test_derive_computes_cre_securities_and_funding_measures(self):
        row = derive(bank(1))
        self.assertEqual(row["capital"], 400_000)
        self.assertEqual(row["cre_all"], 1_000_000)
        self.assertEqual(row["cre_non_owner"], 900_000)
        self.assertEqual(row["cre_to_capital_pct"], 900_000 / 400_000 * 100)
        self.assertEqual(row["noncurrent_cre"], 10_000)
        self.assertEqual(row["noncurrent_cre_pct"], 1.0)
        # (SCAA - SCAF) + (SCHA - SCHF) = 15,000 + 10,000 = 25,000 loss on 200,000 equity
        self.assertEqual(row["unrealized_securities_loss"], 25_000)
        self.assertEqual(row["unrealized_to_equity_pct"], 12.5)
        self.assertEqual(row["brokered_to_deposits_pct"], 100_000 / 1_600_000 * 100)
        gain = derive(bank(1, SCAF=310_000, SCHF=105_000))
        self.assertEqual(gain["unrealized_securities_loss"], -15_000)
        self.assertEqual(gain["unrealized_to_equity_pct"], -7.5)

    def test_unknown_is_never_coerced_to_zero(self):
        row = derive(bank(1, LNRENROW=None, RBC=None, RBCT1J=None, EQ=0, BRO=None))
        self.assertIsNone(row["cre_non_owner"])
        self.assertIsNone(row["cre_to_capital_pct"])
        self.assertIsNone(row["unrealized_to_equity_pct"])
        self.assertIsNone(row["brokered_to_deposits_pct"])
        self.assertIsNone(derive(bank(1, NCRENRES=None))["noncurrent_cre_pct"])

    def test_universe_tiers_come_from_spec_bounds(self):
        self.assertTrue(regional(bank(1, ASSET=1_000_000, LIAB=900_000, EQ=100_000)))
        self.assertFalse(regional(bank(1, ASSET=100_000_000, LIAB=90_000_000, EQ=10_000_000)))
        self.assertTrue(large(bank(1, ASSET=100_000_000, LIAB=90_000_000, EQ=10_000_000)))
        self.assertFalse(large(bank(1, ASSET=999_999, LIAB=899_999, EQ=100_000)))
        self.assertFalse(regional(bank(1, ASSET=None)))
        self.assertTrue(in_tier(bank(1, ASSET=0), 0, None))
        self.assertTrue(in_tier(bank(1, ASSET=3_000_000), 2_500_000, 5_000_000))
        self.assertFalse(in_tier(bank(1, ASSET=3_000_000), 0, 2_500_000))

    def test_negative_rbc_is_insolvency_and_never_rescued_by_the_cblr_fallback(self):
        insolvent = bank(1, RBC=-50_000, RBCT1J=300_000, LNATRES=20_000, REPDTE="20260930")
        self.assertIsNone(regulatory_capital(insolvent))
        self.assertIsNone(derive(insolvent)["cre_to_capital_pct"])
        self.assertEqual(coverage(by_quarter([insolvent]))["20260930"]["capital_denominator"]["undefined"], 1)
        zero = bank(2, RBC=0, RBCT1J=300_000, REPDTE="20260930")
        self.assertEqual(regulatory_capital(zero), 300_000 + 20_000)
        blank = bank(3, RBC=None, RBCT1J=300_000, REPDTE="20260930")
        self.assertEqual(regulatory_capital(blank), 320_000)

    def test_owner_occupied_and_past_due_identities_bar_rows_from_the_cre_family(self):
        # LNRENRES must equal LNRENROW + LNRENROT; a broken split would otherwise produce a negative CRE ratio.
        row = derive(bank(1, LNRENROT=900_000))
        self.assertFalse(row["row_checks"]["nonfarm_nonresidential_equals_owner_occupied_plus_other"])
        self.assertEqual(excluded_families(row), {"cre"})
        self.assertEqual(row["cre_non_owner"], 900_000)  # the ratio itself is still defined, so the bar matters
        past_due = derive(bank(2, P9RENRES=600_000))
        self.assertEqual(excluded_families(past_due), {"cre"})
        universe = by_quarter([bank(1, LNRENROT=900_000), bank(2, P9RENRES=600_000), bank(3)])["20260930"]
        history = compute(SPECS["us_banks_cre_to_capital_p90"], {"20260930": universe})
        self.assertEqual((history[0]["n"], history[0]["excluded"]), (1, 2))
        # Non-positive assets bar a row from the securities and deposit families too.
        for overrides, families in ((dict(ASSET=0), {"cre", "securities", "deposits"}),
                                    (dict(EQ=0), {"cre", "securities"})):  # zero equity also breaks the balance sheet
            self.assertEqual(excluded_families(derive(bank(4, **overrides))), families)

    def test_failed_rows_are_excluded_from_their_metric_families(self):
        broken = bank(1, EQ=100_000)  # balance sheet off by 100,000: assets 2,000,000 vs 1,800,000 + 100,000
        row = derive(broken)
        self.assertEqual(excluded_families(row), {"cre", "securities"})
        negative = derive(bank(2, BRO=-1))
        self.assertEqual(excluded_families(negative), {"deposits"})
        self.assertEqual(excluded_families(derive(bank(3, ASSET=-5))), {"cre", "securities", "deposits"})
        self.assertEqual(excluded_families(derive(bank(4, SCAF=500_000))), {"securities"})
        self.assertEqual(excluded_families(derive(bank(5))), set())
        rows = [derive(bank(1, EQ=100_000)), derive(bank(2))]
        self.assertEqual([r["CERT"] for r in rows if "securities" not in excluded_families(r)], [2])
        universe = by_quarter([bank(1, EQ=100_000), bank(2)])["20260930"]
        agg = compute(SPECS["us_banks_brokered_deposits_share"], {"20260930": universe})
        self.assertEqual((agg[0]["n"], agg[0]["excluded"]), (2, 0))  # deposits family ignores the balance-sheet gap
        sec = compute(SPECS["us_banks_securities_to_equity_tail"], {"20260930": universe})
        self.assertEqual((sec[0]["n"], sec[0]["excluded"]), (1, 1))
        self.assertEqual(METHOD_FAMILY["aggregate_brokered"], "deposits")

    def test_breach_share_counts_only_banks_above_the_threshold(self):
        rows = [derive(bank(1, RBC=300_000)),  # 300% exactly is not above the threshold
                derive(bank(2, RBC=299_999)), derive(bank(3, RBC=1_000_000)), derive(bank(4, RBC=None, RBCT1J=None))]
        self.assertEqual(breach_share(rows, "cre_to_capital_pct", 300), (1 / 3 * 100, 3))
        self.assertEqual(breach_share(rows, "cre_to_capital_pct", 300, "assets"), (1 / 3 * 100, 3))
        self.assertEqual(breach_share([], "cre_to_capital_pct", 300), (None, 0))
        self.assertEqual(breach_share([derive(bank(1, RBC=None, RBCT1J=None))], "cre_to_capital_pct", 300), (None, 0))

    def test_aggregate_and_tail_ratios(self):
        rows = [derive(bank(1, NCRENRES=0, P9RENRES=0)), derive(bank(2, NCRENRES=45_000, P9RENRES=0))]
        # (3,000 + 2,000 + 0) + (3,000 + 2,000 + 45,000) = 55,000 over 2 x 1,000,000 of CRE loans
        self.assertEqual(aggregate_ratio(rows, "noncurrent_cre"), (55_000 / 2_000_000 * 100, 2))
        # Bank-level rates 0.5% and 5.0%: the 90th percentile interpolates to 0.5 + 0.9 * 4.5 = 4.55
        self.assertEqual(tail_ratio(rows, "noncurrent_cre_pct", .9), (4.55, 2))
        self.assertEqual(aggregate_ratio([derive(bank(1, EQ=None))], "unrealized_securities_loss"), (None, 0))

    def test_by_quarter_and_coverage(self):
        rows = panel(4200) + [bank(50_000 + i, REPDTE="20261231", ASSET=500_000, LIAB=450_000, EQ=50_000)
                              for i in range(4200)]
        panel_by_quarter = by_quarter(rows)
        self.assertEqual(list(panel_by_quarter), ["20260930", "20261231"])
        report = coverage(panel_by_quarter)
        self.assertEqual(report["20261231"]["regional_banks"], 0)
        self.assertEqual(report["20260930"]["regional_banks"], 4200)
        self.assertEqual(report["20260930"]["large_banks"], 4200)
        self.assertEqual(report["20260930"]["with_cre_ratio"], 4200)
        self.assertEqual(report["20260930"]["regional_with_cre_ratio"], 4200)
        self.assertEqual(report["20260930"]["excluded_failed_rows"], {"cre": 0, "securities": 0, "deposits": 0})
        with self.assertRaisesRegex(ValueError, "Duplicate institution-quarter"):
            by_quarter(rows + [rows[0]])

    def test_compute_applies_publication_lag_and_universe(self):
        rows = panel(4200) + [bank(60_000 + i, REPDTE="20261231") for i in range(4200)]
        spec = SPECS["us_banks_cre_concentration_breach_share"]
        history = compute(spec, by_quarter(rows))
        self.assertEqual([obs["date"] for obs in history], ["2026-09-30", "2026-12-31"])
        self.assertEqual(history[0]["available_from"], (date(2026, 9, 30) + timedelta(days=AVAILABLE_AFTER_DAYS)).isoformat())
        self.assertEqual(history[0]["available_from"], "2026-11-24")
        self.assertEqual((history[0]["value"], history[0]["n"], history[0]["excluded"]), (0.0, 4200, 0))
        regional_only = compute(spec["variants"]["equity_capital_basis"], by_quarter(rows))
        self.assertEqual(regional_only[0]["value"], 100.0)  # 900,000 / 200,000 = 450% > 300% for every synthetic bank
        count = compute(SPECS["us_banks_cre_breach_count"], by_quarter(rows))
        self.assertEqual((count[0]["value"], count[0]["n"]), (0, 4200))
        p90 = compute(SPECS["us_banks_cre_to_capital_p90"], by_quarter(rows))
        self.assertEqual((p90[0]["value"], p90[0]["n"]), (225.0, 4200))
        brokered = compute(SPECS["us_banks_brokered_deposits_share"], by_quarter(rows))
        self.assertAlmostEqual(brokered[0]["value"], 100_000 / 1_600_000 * 100, places=4)

    def test_compute_reads_threshold_percentile_and_tier_bounds_from_the_spec(self):
        by_q = by_quarter(panel(4200))
        spec = deepcopy(SPECS["us_banks_cre_to_capital_p90"])
        self.assertEqual(compute(spec, by_q)[0]["value"], 225.0)
        spec["computation"]["percentile"] = 0.5
        self.assertEqual(compute(spec, by_q)[0]["value"], 225.0)  # every synthetic bank has the same ratio
        spec["computation"]["percentile"] = 0.9
        spec["universe"] = {"id": "large", "description": "narrow", "min_total_assets_thousands_usd": 2_500_000,
                            "max_total_assets_thousands_usd": None, "inclusion": spec["universe"]["inclusion"]}
        self.assertEqual(compute(spec, by_q), [])  # no synthetic bank has 2.5 billion in assets
        spec["universe"]["min_total_assets_thousands_usd"] = 1_500_000
        self.assertEqual(compute(spec, by_q)[0]["n"], 4200)
        mixed = by_quarter(panel(4200) + [bank(90_000 + i, RBC=800_000, ASSET=3_000_000, LIAB=2_700_000, EQ=300_000)
                                          for i in range(100)])
        share = deepcopy(SPECS["us_banks_cre_concentration_breach_share"])
        share["computation"]["threshold_pct"] = 100
        self.assertEqual(compute(share, mixed)[0]["value"], 100.0)  # 225% and 100% are both above a 100% threshold
        share["computation"]["threshold_pct"] = 300
        self.assertEqual(compute(share, mixed)[0]["value"], 0.0)  # 225% and 112.5% both stay below 300%
        share["computation"]["threshold_pct"] = 200
        self.assertAlmostEqual(compute(share, mixed)[0]["value"], 4200 / 4300 * 100, places=3)

    def test_every_spec_method_runs_on_the_synthetic_panel(self):
        by_q = by_quarter(panel(4200))
        for indicator_id, spec in SPECS.items():
            for variant, config in [("base", spec), *spec.get("variants", {}).items()]:
                with self.subTest(indicator=indicator_id, variant=variant):
                    history = compute(config, by_q)
                    self.assertEqual(len(history), 1)
                    self.assertGreaterEqual(history[0]["n"], 1)
                    self.assertEqual(history[0]["excluded"], 0)
                    self.assertIsInstance(history[0]["value"], (int, float))
        self.assertEqual(METHODS, {s["computation"]["method"] for s in SPECS.values()} |
                         {v["computation"]["method"] for s in SPECS.values() for v in s.get("variants", {}).values()})


if __name__ == "__main__":
    unittest.main()
