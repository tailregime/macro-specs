
from copy import deepcopy
from datetime import date, timedelta
import json
import unittest
from unittest.mock import patch

from crossfoot import CrossFootError
from fdic_bankfind import FINANCIALS
from metrics import AVAILABLE_AFTER_DAYS, by_quarter
from refresh import (
    ROOT, SNAPSHOT_VERSION, VINTAGE_MODE, VINTAGE_NOTE, build_snapshot, cached_capture_time, cached_latest_quarter,
    check_vintage, containing_quarter_end, latest_complete_quarter, load_specs, quarter_end_on_or_before, refresh,
    series_specs, validate_computation,
)
from tests.test_crossfoot import bank, panel

SPECS = load_specs()
QUARTER_ENDS = {date(2026, 3, 31), date(2026, 6, 30), date(2026, 9, 30), date(2026, 12, 31)}


class QuarterMathTests(unittest.TestCase):
    def test_quarter_end_helpers_only_return_real_quarter_ends(self):
        for day in (date(2026, 1, 15), date(2026, 2, 28), date(2026, 3, 31), date(2026, 7, 15), date(2026, 10, 15),
                    date(2026, 12, 31), date(2024, 2, 29)):
            self.assertIn(containing_quarter_end(day), QUARTER_ENDS | {date(2024, 3, 31), date(2024, 6, 30),
                                                                         date(2024, 9, 30), date(2024, 12, 31)})
            self.assertLessEqual(quarter_end_on_or_before(day), day)
            self.assertIn(quarter_end_on_or_before(day).strftime("%m-%d"), ("03-31", "06-30", "09-30", "12-31"))
        self.assertEqual(quarter_end_on_or_before(date(2026, 3, 30)), date(2025, 12, 31))
        self.assertEqual(quarter_end_on_or_before(date(2026, 3, 31)), date(2026, 3, 31))
        self.assertEqual(quarter_end_on_or_before(date(2026, 1, 1)), date(2025, 12, 31))

    def test_latest_complete_quarter_rolls_back_whole_quarters_at_every_boundary(self):
        # The audit's confirmed cases: one day minus from the wrong month produced month-end dates.
        cases = {
            date(2026, 1, 15): date(2025, 9, 30),   # 2025-12-31 + 55 days is 2026-02-24, not yet published
            date(2026, 7, 15): date(2026, 3, 31),   # 2026-06-30 + 55 days is 2026-08-24
            date(2026, 10, 15): date(2026, 6, 30),  # 2026-09-30 + 55 days is 2026-11-24
            date(2026, 11, 24): date(2026, 9, 30),  # release day itself
            date(2026, 11, 23): date(2026, 6, 30),
            date(2026, 2, 24): date(2025, 12, 31),
            date(2026, 5, 25): date(2026, 3, 31),
            date(2026, 8, 24): date(2026, 6, 30),
            date(2026, 12, 31): date(2026, 9, 30),
            date(2027, 2, 24): date(2026, 12, 31),
        }
        for today, expected in cases.items():
            with self.subTest(today=today):
                result = latest_complete_quarter(today)
                self.assertEqual(result, expected)
                self.assertIn(result.strftime("%m-%d"), ("03-31", "06-30", "09-30", "12-31"))
                self.assertLessEqual(result + timedelta(days=AVAILABLE_AFTER_DAYS), today)


class CatalogValidationTests(unittest.TestCase):
    def test_validate_computation_reads_tier_bounds_and_rejects_inverted_ones(self):
        spec = deepcopy(SPECS["us_banks_cre_concentration_breach_share"])
        validate_computation(spec["id"], None, spec)
        spec["universe"]["max_total_assets_thousands_usd"] = 500_000
        with self.assertRaisesRegex(ValueError, "upper bound must exceed"):
            validate_computation(spec["id"], None, spec)
        spec["universe"]["max_total_assets_thousands_usd"] = None
        spec["universe"]["min_total_assets_thousands_usd"] = 0
        spec["components"][0]["source"]["primary"]["fields"].remove("ASSET")
        spec["formula"] = spec["formula"].replace("ASSET", "assets")
        validate_computation(spec["id"], None, spec)  # a system-wide tier no longer needs ASSET
        spec["universe"]["min_total_assets_thousands_usd"] = 1_000_000
        with self.assertRaisesRegex(ValueError, "needs component fields"):
            validate_computation(spec["id"], None, spec)

    def test_every_spec_and_variant_validates_and_documents_the_vintage(self):
        for indicator_id, variant, spec in series_specs(SPECS):
            validate_computation(indicator_id, variant, spec)
            self.assertEqual(spec["publication_lag"]["vintage_mode"], VINTAGE_MODE)
            self.assertIn("revised RISVIEW panel", " ".join(spec["pitfalls"]))
        self.assertIn("does not reconstruct", VINTAGE_NOTE)
        self.assertIn("+55 calendar day", VINTAGE_NOTE)


class SnapshotTests(unittest.TestCase):
    def source(self):
        return {"index_name": "risview_test", "index_created": "2026-11-19T16:41:28Z", "total": 4200, "pages": 1}

    def test_build_snapshot_preserves_the_capture_time_and_records_the_rebuild(self):
        rows = panel(4200)
        snapshot = build_snapshot(SPECS, rows, self.source(), date(2026, 1, 1), date(2026, 12, 31),
                                  captured_at="2026-12-20T10:00:00+00:00")
        self.assertEqual(snapshot["snapshot_captured_at"], "2026-12-20T10:00:00+00:00")
        self.assertEqual(snapshot["retrieved_at_utc"], "2026-12-20T10:00:00+00:00")
        self.assertEqual(snapshot["source"]["captured_at"], "2026-12-20T10:00:00+00:00")
        self.assertGreaterEqual(snapshot["snapshot_rebuilt_at"], "2026-12-20T10:00:00+00:00")
        self.assertNotEqual(snapshot["snapshot_rebuilt_at"], snapshot["snapshot_captured_at"])

    def test_capital_supplement_vintage_must_match_the_panel(self):
        source = self.source() | {"capital_supplement": "local per-quarter cache"}
        matched = check_vintage(source, {"risview_test": "2026-11-19T16:41:28Z"})
        self.assertEqual(matched["capital_supplement_index"], {"name": "risview_test", "created": "2026-11-19T16:41:28Z"})
        with self.assertRaisesRegex(ValueError, "Capital supplement comes from RISVIEW index"):
            check_vintage(source, {"risview_other": "2026-12-01T00:00:00Z"})

    def test_offline_rebuild_runs_the_schedule_check_and_defaults_end_to_the_cached_quarter(self):
        cached = {"meta": self.source() | {"index_name": "risview_test"}, "rows": panel(4200)}
        with patch("refresh.cached_panel", return_value=cached), patch("refresh.PANEL_CACHE") as cache, \
                patch("refresh.write_json"), patch("refresh.load_capital_cache", return_value=([], {})), \
                patch("refresh.merge_capital", side_effect=lambda rows, supplement: rows):
            cache.stat.return_value.st_mtime = 1_800_000_000
            self.assertEqual(cached_latest_quarter(), date(2026, 9, 30))
            snapshot = refresh(SPECS, date(2026, 9, 30), cached_latest_quarter(), offline=True)
            self.assertEqual(snapshot["end"], "2026-09-30")
            self.assertEqual(snapshot["snapshot_captured_at"], "2027-01-15T08:00:00+00:00")  # the cache mtime, not now
            # Two quarters requested but only one cached: the offline rebuild must refuse, not drop silently.
            with self.assertRaisesRegex(ValueError, "2026-06-30 missing"):
                refresh(SPECS, date(2026, 6, 30), date(2026, 9, 30), offline=True)

    def test_cached_capture_time_prefers_the_recorded_timestamp(self):
        self.assertEqual(cached_capture_time({"captured_at": "2026-12-19T00:00:00+00:00"}), "2026-12-19T00:00:00+00:00")
        with patch("refresh.PANEL_CACHE") as cache:
            cache.stat.return_value.st_mtime = 1_800_000_000
            self.assertEqual(cached_capture_time({}), "2027-01-15T08:00:00+00:00")

    def test_build_snapshot_exposes_vintage_metadata_and_exclusions(self):
        # Five large banks break their balance sheet by 1.5% (allowed by the panel ceiling, barred row by row);
        # one large bank reports negative brokered deposits.
        rows = panel(4200) + [bank(70_000 + i, EQ=170_000) for i in range(5)] + [bank(80_000, BRO=-1)]
        snapshot = build_snapshot(SPECS, rows, self.source(), date(2026, 1, 1), date(2026, 12, 31))
        self.assertEqual(snapshot["schema_version"], SNAPSHOT_VERSION)
        self.assertEqual(snapshot["vintage_mode"], VINTAGE_MODE)
        self.assertEqual(snapshot["source"]["vintage_mode"], VINTAGE_MODE)
        self.assertEqual(snapshot["source"]["endpoint"], FINANCIALS)
        self.assertEqual(snapshot["risview_index"], {"name": "risview_test", "created": "2026-11-19T16:41:28Z"})
        self.assertEqual(snapshot["publication_lag"]["vintage_mode"], VINTAGE_MODE)
        self.assertEqual(snapshot["snapshot_captured_at"], snapshot["retrieved_at_utc"])
        self.assertEqual(snapshot["coverage"]["20260930"]["excluded_failed_rows"], {"cre": 5, "securities": 5, "deposits": 1})
        latest = snapshot["indicators"]["us_banks_securities_to_equity_tail"]["latest"]
        self.assertEqual((latest["n"], latest["excluded"]), (4201, 5))  # the negative-brokered bank still has valid securities
        self.assertEqual(latest["available_from"], "2026-11-24")
        self.assertEqual(set(snapshot["unavailable"]), set())
        self.assertEqual(len(snapshot["indicators"]), 6)

    def test_build_snapshot_refuses_a_panel_that_fails_the_cross_foot(self):
        rows = panel(4200)
        for row in rows[:400]:
            row["EQ"] *= 1000
        with self.assertRaises(CrossFootError):
            build_snapshot(SPECS, rows, self.source(), date(2026, 1, 1), date(2026, 12, 31))

    def test_by_quarter_rejects_duplicate_institution_quarters(self):
        rows = panel(10)
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            by_quarter(rows + [rows[0]])


if __name__ == "__main__":
    unittest.main()
