
from copy import deepcopy
import json
from pathlib import Path
import unittest

from crossfoot import (
    ABS_TOLERANCE_THOUSANDS, BALANCE_CHECK, CHECKS, CrossFootError, balance_break, check_row, crossfoot, tolerance,
)
from fdic_bankfind import PANEL_FIELDS

REPDTE = "20260930"


def bank(cert, assets=2_000_000, **overrides):
    """A balanced regional bank in thousands of USD with a 200% CRE ratio."""
    row = dict.fromkeys(PANEL_FIELDS)
    equity = assets // 10
    row.update({
        "CERT": cert, "REPDTE": REPDTE, "NAME": f"Bank {cert}", "STALP": "OH", "ACTIVE": 1,
        "ASSET": assets, "LIAB": assets - equity, "EQ": equity, "RBC": equity + 200_000, "RWASSET": assets * 0.8,
        "DEP": int(assets * 0.8), "DEPDOM": int(assets * 0.7), "DEPFOR": int(assets * 0.1), "BRO": int(assets * 0.05),
        "LNLSGR": int(assets * 0.6), "LNLSNET": int(assets * 0.59), "LNATRES": int(assets * 0.01),
        "LNRECONS": 300_000, "LNREMULT": 200_000, "LNRENRES": 500_000, "LNRENROW": 100_000, "LNRENROT": 400_000,
        "LNRERES": 1_000_000, "LNRE": 2_000_000,
        "NCRECONS": 3_000, "NCREMULT": 2_000, "NCRENRES": 5_000, "P9RECONS": 1_000, "P9REMULT": 0, "P9RENRES": 1_500,
        "SC": 400_000, "SCAA": 300_000, "SCAF": 285_000, "SCHA": 100_000, "SCHF": 90_000,
    })
    row.update(overrides)
    return row


def panel(count=4200, **overrides):
    rows = [bank(10000 + i, **overrides) for i in range(count)]
    # Big enough that no single bank's quirks matter; the guard is share-based.
    return rows


class CrossFootTests(unittest.TestCase):
    def test_balanced_rows_pass_every_identity(self):
        report = crossfoot(panel())
        self.assertEqual(report["rows"], 4200)
        for name in CHECKS:
            self.assertEqual((report["checks"][name]["failed"], report["checks"][name]["unknown"]), (0, 0), name)
        self.assertEqual(report["quarters"][REPDTE]["institutions"], 4200)
        self.assertEqual(report["quarters"][REPDTE]["max_failed_share"], 0)

    def test_balance_sheet_breaks_accumulate_into_the_failure_share(self):
        rows = panel()
        rows[0]["EQ"] -= ABS_TOLERANCE_THOUSANDS + 1
        self.assertFalse(check_row(rows[0])[BALANCE_CHECK])
        rows[1]["EQ"] -= ABS_TOLERANCE_THOUSANDS - 1  # within rounding tolerance
        self.assertTrue(check_row(rows[1])[BALANCE_CHECK])
        self.assertTrue(check_row(bank(1, LIAB=None))[BALANCE_CHECK] is None)
        report = crossfoot(rows)
        self.assertEqual(report["checks"][BALANCE_CHECK]["failed"], 1)
        self.assertEqual(report["failures"], [{"cert": 10000, "repdte": REPDTE, "check": BALANCE_CHECK}])
        self.assertGreater(report["quarters"][REPDTE]["max_failed_share"], 0)

    def test_unit_shift_or_column_misalignment_fails_the_guard(self):
        rows = panel()
        for row in rows[:300]:  # 7% of the quarter with a 1,000x unit shift on equity
            row["EQ"] *= 1000
        with self.assertRaisesRegex(CrossFootError, "CERT 10000 balance sheet breaks by 9990.00%"):
            crossfoot(rows)
        rows = panel()
        for row in rows[:300]:  # same shift on banks under the large-bank floor: only the share rule fires
            row.update(ASSET=900_000, LIAB=700_000)
            row["EQ"] *= 1000
        with self.assertRaisesRegex(CrossFootError, "balance_sheet_assets_equal_liabilities_plus_equity: 300 of 4200"):
            crossfoot(rows)
        rows = panel()
        for row in rows[:300]:
            row["LNRECONS"], row["LNLSGR"] = row["LNLSGR"], row["LNRECONS"]
        with self.assertRaisesRegex(CrossFootError, "cre_components_within_gross_loans"):
            crossfoot(rows)

    def test_large_bank_balance_break_above_one_percent_fails(self):
        rows = panel()
        rows[0]["EQ"] -= 50_000  # 2.5% of assets
        self.assertAlmostEqual(balance_break(rows[0]), 0.025)
        with self.assertRaisesRegex(CrossFootError, "CERT 10000 balance sheet breaks by 2.50%"):
            crossfoot(rows)
        rows[0]["EQ"] += 25_000  # 1.25% for a large bank matches the largest persistent FDIC gap and is tolerated
        crossfoot(rows)

    def test_subcategory_identities(self):
        row = bank(1)
        self.assertTrue(check_row(row)["owner_occupied_within_nonfarm_nonresidential"])
        self.assertTrue(check_row(row)["nonfarm_nonresidential_equals_owner_occupied_plus_other"])
        row["LNRENROT"] = row["LNRENRES"]  # owner-occupied + other no longer sums to nonfarm nonresidential
        self.assertFalse(check_row(row)["nonfarm_nonresidential_equals_owner_occupied_plus_other"])
        rows = panel()
        for r in rows[:300]:
            r["LNRENROT"] = r["LNRENRES"]
        with self.assertRaisesRegex(CrossFootError, "nonfarm_nonresidential_equals_owner_occupied_plus_other: 300 of 4200"):
            crossfoot(rows)
        row["LNRENROW"] = row["LNRENRES"] + ABS_TOLERANCE_THOUSANDS + 1
        self.assertFalse(check_row(row)["owner_occupied_within_nonfarm_nonresidential"])
        row = bank(1)
        row["P9RENRES"] = row["NCRENRES"] + row["NCRECONS"] + row["NCREMULT"] + ABS_TOLERANCE_THOUSANDS + 1
        self.assertFalse(check_row(row)["past_due_cre_within_noncurrent_cre"])
        row = bank(1)
        row["SCAF"] = row["SC"] - row["SCHA"] + ABS_TOLERANCE_THOUSANDS + 1
        self.assertFalse(check_row(row)["afs_fair_value_plus_htm_amortized_cost_within_securities"])
        row = bank(1)
        row["BRO"] = row["DEP"] + ABS_TOLERANCE_THOUSANDS + 1
        self.assertFalse(check_row(row)["brokered_within_total_deposits"])

    def test_unreported_fields_are_unknown_not_failures(self):
        row = bank(1, LNRENROW=None, BRO=None, DEPFOR=None)
        results = check_row(row)
        self.assertIsNone(results["owner_occupied_within_nonfarm_nonresidential"])
        self.assertIsNone(results["brokered_within_total_deposits"])
        self.assertTrue(results[BALANCE_CHECK])
        rows = panel()
        for row in rows[:100]:
            row["BRO"] = None
        report = crossfoot(rows)
        self.assertEqual(report["checks"]["brokered_within_total_deposits"]["unknown"], 100)

    def test_thin_quarter_and_non_quarter_dates_are_rejected(self):
        with self.assertRaisesRegex(CrossFootError, "below 4000"):
            crossfoot(panel(3999))
        rows = panel()
        rows[0]["REPDTE"] = "20260915"
        with self.assertRaisesRegex(CrossFootError, "not a calendar quarter end"):
            crossfoot(rows)
        with self.assertRaisesRegex(CrossFootError, "Empty panel"):
            crossfoot([])

    def test_quarter_without_any_eligible_reported_observation_is_rejected(self):
        """A quarter of all-null rows has nothing to publish and must not vanish from indicator histories."""
        rows = panel(4200, ASSET=None, LIAB=None, EQ=None)
        with self.assertRaisesRegex(CrossFootError, "20260930: no eligible reported observations"):
            crossfoot(rows)
        rows = panel(4200) + [bank(90_000 + i, REPDTE="20261231", ASSET=None, LIAB=None, EQ=None) for i in range(4200)]
        with self.assertRaisesRegex(CrossFootError, "20261231: no eligible reported observations"):
            crossfoot(rows)
        mixed = panel(4200) + [bank(90_000 + i, REPDTE="20261231") for i in range(4200)]
        for r in mixed[4200:][:100]:
            r.update(ASSET=None, LIAB=None, EQ=None)
        self.assertEqual(set(crossfoot(mixed)["quarters"]), {"20260930", "20261231"})

    def test_tolerance_is_absolute_plus_relative(self):
        self.assertEqual(tolerance(1_000), ABS_TOLERANCE_THOUSANDS)
        self.assertEqual(tolerance(1_000_000_000), 100_000)

    def test_cached_real_quarters_pass_if_present(self):
        local = Path(__file__).resolve().parents[1] / "local"
        paths = sorted(local.glob("panel_*.json")) if local.exists() else []
        if not paths:
            self.skipTest("no cached FDIC panel; run the refresh to populate local/")
        for path in paths:
            with self.subTest(path=path.name):
                report = crossfoot(json.loads(path.read_text(encoding="utf-8"))["rows"])
                repdte = path.stem[-8:]
                self.assertGreaterEqual(report["quarters"][repdte]["institutions"], 4000)
                self.assertLessEqual(report["quarters"][repdte]["max_failed_share"], 0.02)


if __name__ == "__main__":
    unittest.main()
