
from copy import deepcopy
from datetime import date
from decimal import Decimal
from http.client import IncompleteRead
import io
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from official_sources import (
    TGA_ACCOUNT, TGA_CLOSE, TruncatedResponse, fetch_bytes, fetch_nyfed_rows, read_board_archive, read_dts_rows, read_fred,
    read_repo_rows,
)
from refresh import (
    calculate, catalog_sources, crosscheck_fred, load_schema_validator, load_specs, validate_display_hints,
)


class LiquidityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.specs = load_specs()

    def test_incomplete_http_response_is_retried(self):
        with patch("official_sources.urlopen", side_effect=[
            IncompleteRead(b""), io.BytesIO(b"complete")
        ]) as request:
            self.assertEqual(fetch_bytes("https://example.invalid"), b"complete")
            self.assertEqual(request.call_count, 2)

    def test_truncated_nyfed_date_window_splits_without_losing_a_date(self):
        window = {"startDate": "2026-12-16", "endDate": "2026-12-18", "term": "overnight"}
        with patch("official_sources.fetch_json", side_effect=[
            TruncatedResponse(), {"refRates": ["left"]}, {"refRates": ["right"]},
        ]) as request:
            self.assertEqual(fetch_nyfed_rows("https://example.invalid", window, None, "refRates"),
                             ["left", "right"])
            left, right = (call.args[1] for call in request.call_args_list[1:])
            self.assertEqual(left, window | {"endDate": "2026-12-17"})
            self.assertEqual(right, window | {"startDate": "2026-12-18"})

    def test_net_liquidity_uses_same_wednesday_and_units(self):
        tue = date(2026, 12, 15)
        wed = date(2026, 12, 16)
        holiday = date(2026, 11, 11)
        raw = {
            ("board_ddp", "RESPPMA_N.WW"): {tue: Decimal(5000), wed: Decimal(6000), holiday: Decimal(6000)},
            ("board_ddp", "RESPPLLDT_XAW_N.WW"): {tue: Decimal(500), wed: Decimal(700), holiday: Decimal(700)},
            ("nyfed_repo", "RRPONTSYD"): {tue: Decimal("4000000000"), wed: Decimal("100000000")},
        }
        self.assertEqual(calculate(self.specs["net_liquidity"], raw), [
            {"date": "2026-12-16", "value": 5.2},
        ])

    def test_spread_uses_same_date_and_basis_points(self):
        trade_day = date(2026, 12, 17)
        next_day = date(2026, 12, 18)
        raw = {
            ("nyfed_rate", "SOFR"): {trade_day: Decimal("4.17")},
            ("board_ddp", "RESBM_N.D"): {trade_day: Decimal("4.15"), next_day: Decimal("4.20")},
        }
        self.assertEqual(calculate(self.specs["sofr_iorb"], raw), [
            {"date": "2026-12-17", "value": 2.0},
        ])

    def test_board_excludes_sdmx_missing_sentinels_and_future_dates(self):
        xml = b"""<Dataset xmlns="urn:fed">
          <Series SERIES_NAME="RESBM_N.D" UNIT="Percent" UNIT_MULT="1">
            <Obs TIME_PERIOD="2026-12-16" OBS_STATUS="ND" OBS_VALUE="-9999" />
            <Obs TIME_PERIOD="2026-12-17" OBS_STATUS="NA" OBS_VALUE="-9999" />
            <Obs TIME_PERIOD="2026-12-18" OBS_STATUS="A" OBS_VALUE="0" />
            <Obs TIME_PERIOD="2026-12-21" OBS_STATUS="A" OBS_VALUE="4.15" />
          </Series></Dataset>"""
        zipped = io.BytesIO()
        with ZipFile(zipped, "w") as archive:
            archive.writestr("PRATES_data.xml", xml)
        parsed = read_board_archive(
            zipped.getvalue(), {"RESBM_N.D": "percent"}, date(2026, 12, 16), date(2026, 12, 20),
        )
        self.assertEqual(parsed["RESBM_N.D"], {date(2026, 12, 18): Decimal(0)})

    def test_dts_change_reads_only_the_correct_close_column(self):
        before, after = date(2022, 4, 15), date(2022, 4, 18)
        rows = [
            dict(record_date=str(before), account_type=TGA_ACCOUNT,
                 close_today_bal="578473", open_today_bal="602292"),
            dict(record_date=str(after), account_type=f"{TGA_ACCOUNT} Opening Balance",
                 close_today_bal="null", open_today_bal="578473"),
            dict(record_date=str(after), account_type=TGA_CLOSE,
                 close_today_bal="null", open_today_bal="841253"),
        ]
        self.assertEqual(read_dts_rows(rows, before, after), {before: Decimal(578473), after: Decimal(841253)})

    def test_standing_repo_sums_sessions_and_skips_other_methods(self):
        day = date(2026, 12, 18)
        first = {
            "operationId": "AM", "operationDate": day.isoformat(),
            "operationType": "Repo", "auctionStatus": "Results", "term": "Overnight",
            "operationMethod": "Full Allotment", "settlementType": "Same Day",
            "totalAmtAccepted": 100,
        }
        second = first | {"operationId": "PM", "totalAmtAccepted": 50}
        other = first | {"operationId": "SVE", "operationMethod": "Multiple Price"}
        self.assertEqual(
            read_repo_rows([first, second, first, other], "SRF", day, day), {day: Decimal(150)},
        )

    def test_rrp_uses_treasury_line_and_ignores_repo_and_term(self):
        day = date(2026, 12, 18)
        operation = {
            "operationId": "RRP", "operationDate": str(day),
            "operationType": "Reverse Repo", "auctionStatus": "Results", "term": "Overnight",
            "details": [{"securityType": "Treasury", "amtAccepted": 468},
                        {"securityType": "Agency", "amtAccepted": 100}],
        }
        rows = [operation, operation | {"operationId": "other", "term": "Term"},
                operation | {"operationId": "repo", "operationType": "Repo"}]
        self.assertEqual(read_repo_rows(rows, "RRPONTSYD", day, day), {day: Decimal(468)})

    def test_optional_fred_skips_without_key_and_compares_in_same_units(self):
        day = date(2026, 12, 18)
        key = ("nyfed_repo", "RRPONTSYD")
        sources = {key: catalog_sources(self.specs)[key]}
        raw = {key: {day: Decimal(468000000)}}
        with patch.dict("os.environ", {}, clear=True), patch("refresh.read_fred") as read:
            self.assertEqual(crosscheck_fred(sources, raw, day, day)["status"], "skipped_no_key")
            read.assert_not_called()
        with patch.dict("os.environ", {"FRED_API_KEY": "test-only"}), patch(
            "refresh.read_fred", return_value={day: Decimal("0.468")}
        ) as read:
            result = crosscheck_fred(sources, raw, day, day)["series"]["nyfed_repo:RRPONTSYD"]
            read.assert_called_once_with("RRPONTSYD", "test-only", day, day)
            self.assertEqual((result["matched_dates"], result["mismatches"]), (1, 0))

    def test_catalog_rejects_formula_and_endpoint_mismatches(self):
        for field in ("formula", "sign", "primary", "crosscheck"):
            spec = deepcopy(self.specs["net_liquidity"])
            term = spec["components"][1]
            if field == "formula":
                spec["formula"] = "reversed arithmetic"
                error = "formula must match"
            elif field == "sign":
                term["sign"] = 1
                error = "formula must match"
            elif field == "primary":
                term["source"]["primary"]["endpoint"] = "https://example.invalid/primary"
                error = "unexpected primary endpoint host"
            else:
                term["source"]["crosscheck"]["endpoint"] += "?redirect=true"
                error = "crosscheck endpoint must equal"
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, error):
                catalog_sources({"net_liquidity": spec})

    def test_fred_missing_is_not_zero(self):
        day = date(2026, 12, 18)
        rows = [{"date": "2026-12-17", "value": "."}, {"date": str(day), "value": "0"}]
        with patch("official_sources.fetch_json", return_value={"count": 2, "observations": rows}):
            self.assertEqual(read_fred("IORB", "test-only", date(2026, 12, 17), day), {day: Decimal(0)})

    def test_all_specs_have_valid_display_hint_and_canonical_reference_lines(self):
        validator = load_schema_validator()
        self.assertEqual(len(self.specs), 13)
        validate_display_hints(self.specs)
        canonical_ref_ids = {"sofr_iorb", "commercial_paper_tbill"}
        for indicator_id, spec in self.specs.items():
            self.assertIn("display_hint", spec)
            self.assertEqual(list(validator.iter_errors(spec)), [])
            refs = spec["display_hint"].get("reference_lines", [])
            if indicator_id in canonical_ref_ids:
                self.assertEqual([line["value"] for line in refs], [0])
            else:
                self.assertEqual(refs, [])
        self.assertIn("display_hint", self.specs["tga"]["variants"]["daily_close"])
        self.assertEqual(self.specs["tga"]["variants"]["daily_close"]["display_hint"]["reference_lines"], [])

        # Confirm display_hint remains optional for schema v2 backward compatibility.
        without_hint = deepcopy(self.specs)
        without_hint["tga"].pop("display_hint")
        without_hint["tga"]["variants"]["daily_close"].pop("display_hint")
        self.assertEqual(list(validator.iter_errors(without_hint["tga"])), [])
        validate_display_hints(without_hint)

    def test_display_hint_schema_rejects_invalid_shapes(self):
        validator = load_schema_validator()
        cases = (
            ("chart_type", lambda h: h.__setitem__("chart_type", "pie")),
            ("polarity", lambda h: h.__setitem__("polarity", "bullish")),
            ("extra_key", lambda h: h.__setitem__("color", "#000000")),
            ("float_decimals", lambda h: h["unit_display"].__setitem__("decimals", 1.5)),
            ("negative_decimals", lambda h: h["unit_display"].__setitem__("decimals", -1)),
            ("missing_compare_hint", lambda h: h.pop("compare_hint")),
            ("bad_reference_line", lambda h: h.__setitem__("reference_lines", [{"value": "zero", "label": "Zero"}])),
        )
        for name, mutate in cases:
            spec = deepcopy(self.specs["sofr_iorb"])
            mutate(spec["display_hint"])
            with self.subTest(case=name):
                self.assertTrue(list(validator.iter_errors(spec)), f"Expected schema error for {name}")

    def test_display_hint_semantic_validation_rejects_mismatches(self):
        cases = (
            ("symbol_mismatch", lambda s: s["fed_assets"]["display_hint"]["unit_display"].__setitem__("symbol", "%"),
             "unit_display.symbol must be"),
            ("axis_group_mismatch", lambda s: s["fed_assets"]["display_hint"]["suggested_y_axis"].__setitem__("axis_group", "rate_pct"),
             "does not match unit"),
            ("self_overlay", lambda s: s["fed_assets"]["display_hint"]["overlay_compatible_with"].append("fed_assets"),
             "cannot include itself"),
            ("unknown_peer", lambda s: s["fed_assets"]["display_hint"]["overlay_compatible_with"].append("missing_id"),
             "unknown indicator"),
            ("cross_unit_overlay", lambda s: s["fed_assets"]["display_hint"]["overlay_compatible_with"].append("sofr"),
             "must share unit"),
            ("non_finite_ref", lambda s: s["sofr_iorb"]["display_hint"].__setitem__(
                "reference_lines", [{"value": float("nan"), "label": "Invalid"}]
            ), "must be finite"),
        )
        for name, mutate, pattern in cases:
            specs = deepcopy(self.specs)
            mutate(specs)
            with self.subTest(case=name), self.assertRaisesRegex(ValueError, pattern):
                validate_display_hints(specs)


if __name__ == "__main__":
    unittest.main()
