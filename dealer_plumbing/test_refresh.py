
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import unittest
from unittest.mock import patch

from accounting import (
    KNOWN_PUBLISHER_DISAGREEMENTS, AccountingError, assert_scaling, investor_class_crossfoot, pd_coupon_crossfoot,
    reconcile_investor_class_with_auctions, share_percent,
)
from official_sources import (
    INVESTOR_CLASS_CLASSES, INVESTOR_CLASS_COLUMNS, SERIES_BREAKS, TruncatedResponse, excel_date, investor_class_link,
    parse_investor_class, read_auctions, read_pd_rows, required_position_keys,
)
from refresh import (
    INVESTOR_CLASS_AVAILABLE_LAG_DAYS, PD_RELEASE_LAG_DAYS, SPEC_IDS, build_pd_weeks, calculate_auctions,
    calculate_dealers, complete_months, component_formula, effective, evaluate, evaluate_auction, load_schema_validator,
    load_specs,
    pd_release, pd_released_through, validate_display_hints, validate_sources,
)
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")


def issue(cusip, day, total, dealer="10", **classes):
    base = {name: Decimal("0") for name in INVESTOR_CLASS_COLUMNS[6:]}
    base["Dealers and brokers"] = Decimal(dealer)
    base.update({key: Decimal(value) for key, value in classes.items()})
    return {"cusip": cusip, "issue_date": day, "maturity_date": "2036-11-15", "security_type": "10-Year Note",
            "coupon": "4.5", "total": Decimal(total), "classes": base}


class FakeSheet:
    nrows = 8
    ncols = 14

    def __init__(self, rows):
        self.rows = rows

    def cell_value(self, row, column):
        return self.rows[row][column] if row < len(self.rows) and column < len(self.rows[row]) else ""


class FakeBook:
    datemode = 0

    def __init__(self, sheet):
        self.sheet = sheet

    def sheet_by_index(self, index):
        return self.sheet


def workbook(rows):
    header = ["Issue \ndate", "Security type", " (%)\n Coupon \n rate \n Or\n Spread", "Cusip", "Maturity \n date",
              "Total \n issue", "(SOMA) \n Federal \n Reserve \n banks", "Depository \n institutions", "Individuals",
              "Dealers \n and \n brokers", "Pension \n and  \n Retirement \n funds and \n Ins. Co.", "Investment \n funds",
              "Foreign \n and  \n international", "Other"]
    return FakeBook(FakeSheet([[""], ["Title"], ["Source"], header, [""]] + rows + [[""], ["Totals may not add due to rounding."]]))


def issue_row(serial, cusip, total, soma, deposit, individuals, dealers, pension, funds, foreign, other):
    return [float(serial), "10-Year Note", 4.5, cusip, 50000.0, total, soma, deposit, individuals, dealers, pension,
            funds, foreign, other]


class CatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.specs = load_specs()

    def test_catalog_has_the_eight_batch_three_specs_with_release_lags_and_pitfalls(self):
        self.assertEqual(set(self.specs), SPEC_IDS)
        for spec in self.specs.values():
            if spec["components"][0]["source"]["primary"]["provider"] == "treasury_investor_class":
                self.assertIn("SOMA", " ".join(spec["pitfalls"]))
                self.assertRegex(spec["publication_lag"], r"twice[- ]monthly")
                self.assertIn("Look-ahead bias", spec["pitfalls"][0])
            elif spec["family"] == "treasury_auction":
                self.assertIn("month-end", spec["publication_lag"])
            else:
                self.assertIn("Thursday at 4:15 PM ET (as-of date + 8 days)", spec["publication_lag"])
                self.assertIn("Thursday at 4:15 PM ET (+8 days)", spec["pitfalls"][0])
                self.assertEqual(pd_release(date(2026, 12, 9)).date() - date(2026, 12, 9), timedelta(days=8))
                self.assertEqual([item["name"] for item in spec["series_breaks"]], list(SERIES_BREAKS))
        self.assertIn("PDPOSGST-TOT", " ".join(self.specs["nyfed_pd_net_treasury_coupons"]["pitfalls"]))
        self.assertIn("millions of USD", " ".join(self.specs["nyfed_pd_treasury_repo_net"]["pitfalls"]))

    def test_every_spec_validates_against_the_schema(self):
        validator = load_schema_validator()
        for spec in self.specs.values():
            self.assertEqual(list(validator.iter_errors(spec)), [])
        broken = deepcopy(self.specs["nyfed_pd_treasury_fails"])
        broken.pop("publication_lag")
        self.assertTrue(list(validator.iter_errors(broken)))
        broken = deepcopy(self.specs["nyfed_pd_treasury_fails"])
        broken["pitfalls"] = []
        self.assertTrue(list(validator.iter_errors(broken)))

    def test_formula_must_match_components_and_endpoints_are_pinned_to_official_hosts(self):
        cases = (
            ("formula", lambda s: s["treasury_auction_dealer_share"].__setitem__("formula", "Dealers and brokers"), "formula must match"),
            ("repo_sign", lambda s: s["nyfed_pd_treasury_repo_net"]["components"][1].__setitem__("sign", 1), "formula must match"),
            ("host", lambda s: s["nyfed_pd_treasury_fails"]["components"][0]["source"]["primary"].__setitem__(
                "endpoint", "https://example.invalid/pd"), "unexpected primary endpoint host"),
            ("breaks", lambda s: s["nyfed_pd_treasury_repo_net"].__setitem__("series_breaks", [
                {"name": "SBN2024", "starts": "2024-07-03"}]), "series_breaks must list"),
            ("denominator", lambda s: s["nyfed_pd_net_treasury_coupons"].__setitem__(
                "denominator", s["treasury_auction_dealer_share"]["denominator"]), "require series_breaks and no denominator"),
        )
        for name, mutate, pattern in cases:
            specs = deepcopy(self.specs)
            mutate(specs)
            with self.subTest(case=name), self.assertRaisesRegex(ValueError, pattern):
                validate_sources(specs)
        self.assertEqual(component_formula(self.specs["nyfed_pd_treasury_repo_net"]),
                         "PDSORA-UTSETTOT / 1000 - PDSIRRA-UTSETTOT / 1000")
        self.assertEqual(component_formula(self.specs["treasury_auction_dealer_share"]),
                         "sum(Dealers and brokers) / sum(Total issue) * 100")

    def test_display_hints_follow_units_and_known_peers(self):
        validate_display_hints(self.specs)
        specs = deepcopy(self.specs)
        specs["nyfed_pd_treasury_fails"]["display_hint"]["unit_display"]["symbol"] = "%"
        with self.assertRaisesRegex(ValueError, "display_hint symbol must be"):
            validate_display_hints(specs)
        specs = deepcopy(self.specs)
        specs["nyfed_pd_net_treasury_coupons"]["display_hint"]["overlay_compatible_with"].append("unknown_id")
        with self.assertRaisesRegex(ValueError, "unknown indicator"):
            validate_display_hints(specs)


class AccountingTests(unittest.TestCase):
    def test_investor_class_crossfoot_requires_exact_reconciliation(self):
        issues = [issue("A", "2026-11-30", "40", dealer="4", **{"Investment funds": "30", "Foreign and international": "5",
                                                                  "(SOMA) Federal Reserve banks": "1"}),
                  issue("B", "2026-12-15", "25", dealer="5", **{"Investment funds": "20"})]
        report = investor_class_crossfoot(issues, INVESTOR_CLASS_CLASSES)
        self.assertEqual(report["issues_checked"], 2)
        self.assertEqual(report["shares_sum_max_percent"], 100.0)
        self.assertEqual(report["largest_residual_usd_billion"], 0.0)
        self.assertEqual(report["tolerance_usd"], 500_000.0)  # matches the README and spec wording
        for name, mutate in (("residual", lambda i: i["classes"].__setitem__("Investment funds", Decimal("29.4"))),
                             ("negative", lambda i: i["classes"].__setitem__("Individuals", Decimal("-1"))),
                             ("zero_total", lambda i: i.__setitem__("total", Decimal(0))),
                             ("missing_class", lambda i: i["classes"].pop("Other"))):
            broken = issue("C", "2026-12-16", "10", dealer="4", **{"Investment funds": "6"})
            mutate(broken)
            with self.subTest(case=name), self.assertRaises(AccountingError):
                investor_class_crossfoot([broken], INVESTOR_CLASS_CLASSES)
        with self.assertRaisesRegex(AccountingError, "Duplicate"):
            investor_class_crossfoot(issues + [issues[0]], INVESTOR_CLASS_CLASSES)
        self.assertAlmostEqual(float(share_percent([Decimal(4), Decimal(5)], [Decimal(40), Decimal(25)])), 9 / 65 * 100)
        with self.assertRaises(AccountingError):
            share_percent([Decimal(1)], [Decimal(0)])

    def test_pd_crossfoot_enforces_the_regime_series_set_and_the_identity(self):
        required = set(required_position_keys(date(2026, 12, 9)))
        week = {"total": Decimal(1000), "bills": Decimal(300), "frn": Decimal(20), "coupons": Decimal(600),
                "tips": Decimal(80), "required_keys": required, "present_keys": required}
        weeks = {date(2026, 12, 9): week}
        self.assertEqual(pd_coupon_crossfoot(weeks)["largest_residual_usd_million"], 0.0)
        self.assertIn("PDPOSGSC-G21", required)
        self.assertNotIn("PDPOSGSC-G11", required)
        self.assertIn("PDPOSGSC-G11", required_position_keys(date(2020, 6, 3)))
        self.assertNotIn("PDPOSGS-BFRN", required_position_keys(date(2013, 6, 5)))
        for name, mutate in (
            ("identity", lambda w: w.__setitem__("coupons", Decimal(500))),
            ("missing_bucket", lambda w: w["present_keys"].discard("PDPOSGSC-L2")),
            ("foreign_bucket", lambda w: w["present_keys"].add("PDPOSGSC-G11")),
        ):
            broken = dict(week)
            broken["present_keys"] = set(week["present_keys"])
            mutate(broken)
            with self.subTest(case=name), self.assertRaisesRegex(AccountingError, "2026-12-09"):
                pd_coupon_crossfoot({date(2026, 12, 9): broken})
        with self.assertRaises(AccountingError):
            pd_coupon_crossfoot({})

    def test_reconciliation_fails_loudly_beyond_threshold_and_pins_known_disagreements(self):
        issues = [issue("A", "2026-11-30", "40"), issue("B", "2026-12-15", "25"),
                  issue("912810TS7", "2023-07-31", "11.848982"), issue("D", "2026-12-16", "10")]
        auctions = [
            {"cusip": "A", "issue_date": "2026-11-30", "total_accepted": Decimal(40_004_000_000), "total_tendered": Decimal(1)},
            {"cusip": "B", "issue_date": "2026-12-15", "total_accepted": Decimal(23_000_000_000), "total_tendered": Decimal(1)},
            {"cusip": "912810TS7", "issue_date": "2023-07-31", "total_accepted": Decimal(12_000_005_400), "total_tendered": Decimal(1)},
            {"cusip": "D", "issue_date": "2026-12-16", "total_accepted": None, "total_tendered": None},
        ]
        with self.assertRaisesRegex(AccountingError, "1 of 3 shared issues"):
            reconcile_investor_class_with_auctions(issues, auctions)
        auctions[1]["total_accepted"] = Decimal(25_004_000_000)
        report = reconcile_investor_class_with_auctions(issues, auctions)
        self.assertEqual((report["compared_issues"], report["matched_issues"], report["known_publisher_disagreements"],
                          report["investor_class_issues_not_in_fiscal_data"]), (3, 2, 1, 1))
        self.assertIn(("912810TS7", "2023-07-31"), KNOWN_PUBLISHER_DISAGREEMENTS)
        auctions[2]["total_accepted"] = Decimal(12_100_000_000)
        with self.assertRaisesRegex(AccountingError, "allowlist"):
            reconcile_investor_class_with_auctions(issues, auctions)
        auctions.append(dict(auctions[0]))
        with self.assertRaisesRegex(AccountingError, "Duplicate"):
            reconcile_investor_class_with_auctions(issues, auctions)

    def test_scaling_guard_covers_full_history_and_thousand_fold_errors(self):
        assert_scaling([12.5, 0.0, 100.0], "percent")
        assert_scaling([2.6, 0.5], "ratio")
        assert_scaling([-3.0, 433.752], "usd_billion")
        for values, unit in (([None], "percent"), ([float("nan")], "percent"), ([12.0, 120.0], "percent"),
                             ([2.6, 0.0], "ratio"), ([2.6, 25.0], "ratio"), ([313_753.0], "usd_billion"),
                             ([92_446.0], "usd_billion"), ([1.0], "cubits")):
            with self.subTest(values=values, unit=unit), self.assertRaises(AccountingError):
                assert_scaling(values, unit)


class ReaderTests(unittest.TestCase):
    def test_pd_rows_skip_star_cells_and_filter_dates_outside_the_window(self):
        day = date(2026, 12, 9)
        rows = [{"asofdate": "2026-12-09", "keyid": "PDSIRRA-UTSETTOT", "value": "2835065"},
                {"asofdate": "2026-12-09", "keyid": "PDSORA-UTSETTOT", "value": "*"},
                {"asofdate": "2026-12-09", "keyid": "PDPOSGST-TOT", "value": "474717"},
                {"asofdate": "2013-04-03", "keyid": "PDPOSGST-TOT", "value": "108014"}]
        self.assertEqual(read_pd_rows(rows, day, day), {
            "PDSIRRA-UTSETTOT": {day: Decimal("2835065")}, "PDPOSGST-TOT": {day: Decimal("474717")}})
        self.assertEqual(read_pd_rows(rows, date(2026, 12, 1), date(2026, 12, 8)), {})
        self.assertEqual(read_pd_rows(rows, date(2013, 1, 1), date(2013, 12, 31)),
                         {"PDPOSGST-TOT": {date(2013, 4, 3): Decimal("108014")}})

    def test_investor_class_workbook_parses_all_eight_classes_and_skips_footnotes(self):
        serial = (date(2026, 11, 30) - date(1899, 12, 30)).days
        book = workbook([
            issue_row(serial, "91282CRR4", 26.0000285, 0, 0, 0, 3.4, 0, 20.0000285, 2.6, 0),
            issue_row(serial - 14, "912810UX4", 13.0000009, 1, 0.1, 0, 2, 0.2, 7.0000009, 2.7, 0),
            ["", "", "", "", "", "", "", "", "", "", "", "", "", ""],
        ])
        with patch("official_sources.xlrd.open_workbook", return_value=book):
            issues = parse_investor_class(b"")
        self.assertEqual([i["cusip"] for i in issues], ["912810UX4", "91282CRR4"])
        self.assertEqual(issues[1]["issue_date"], "2026-11-30")
        self.assertEqual(issues[1]["classes"]["Investment funds"], Decimal("20.0000285"))
        self.assertEqual(len(issues[1]["classes"]), 8)
        self.assertEqual(investor_class_crossfoot(issues, INVESTOR_CLASS_CLASSES)["issues_checked"], 2)
        self.assertEqual(excel_date(book, float(serial)), date(2026, 11, 30))

    def test_investor_class_rejects_blank_cusip_missing_classes_and_layout_drift(self):
        serial = (date(2026, 11, 30) - date(1899, 12, 30)).days
        good = issue_row(serial, "912810AAA", 10, 0, 0, 0, 4, 0, 6, 0, 0)
        for name, row, pattern in (("blank_cusip", issue_row(serial, "", 10, 0, 0, 0, 4, 0, 6, 0, 0), "no CUSIP"),
                                   ("whitespace_cusip", issue_row(serial, "   ", 10, 0, 0, 0, 4, 0, 6, 0, 0), "no CUSIP"),
                                   ("malformed_cusip", issue_row(serial, "91282CR", 10, 0, 0, 0, 4, 0, 6, 0, 0), "malformed CUSIP"),
                                   ("blank_class", good[:12] + [""] + [good[13]], "amount"),
                                   ("no_date", [""] + good[1:], "issue date")):
            with self.subTest(case=name), patch("official_sources.xlrd.open_workbook", return_value=workbook([row])):
                with self.assertRaisesRegex(ValueError, pattern):
                    parse_investor_class(b"")
        book = workbook([good])
        with patch("official_sources.xlrd.open_workbook", return_value=FakeBook(FakeSheet(book.sheet.rows[1:]))):
            with self.assertRaisesRegex(ValueError, "layout changed"):
                parse_investor_class(b"")

    def test_fiscal_data_rows_reject_duplicates(self):
        row = {"cusip": "A", "issue_date": "2026-11-30", "security_type": "Note", "total_accepted": "40",
               "total_tendered": "100", "soma_accepted": None, "soma_included": "No", "bid_to_cover_ratio": "2.5"}
        payload = {"data": [row, row], "meta": {"total-pages": 1, "total-count": 2}}
        with patch("official_sources.fetch_json", return_value=payload):
            with self.assertRaisesRegex(ValueError, "Duplicate FiscalData auction"):
                read_auctions("https://example.invalid", date(2026, 11, 1), date(2026, 12, 31))
        payload = {"data": [row], "meta": {"total-pages": 1, "total-count": 1}}
        with patch("official_sources.fetch_json", return_value=payload):
            parsed = read_auctions("https://example.invalid", date(2026, 11, 1), date(2026, 12, 31))
        self.assertEqual((parsed[0]["total_accepted"], parsed[0]["soma_accepted"], parsed[0]["soma_included"]),
                         (Decimal(40), Decimal(0), False))

    def test_release_page_link_is_extracted_and_vintage_parsed(self):
        page = b'<a href=/system/files/276/December-7-2026-IC-Coupons.xls><strong>Coupon Auctions</strong></a>'
        self.assertEqual(investor_class_link(page), "/system/files/276/December-7-2026-IC-Coupons.xls")
        with self.assertRaises(ValueError):
            investor_class_link(b"<html>no table</html>")
        with self.assertRaises(TruncatedResponse):
            raise TruncatedResponse("x")

    def test_truncated_response_is_retried_then_raised(self):
        import io
        from official_sources import fetch_bytes
        with patch("official_sources.urlopen", side_effect=[__import__("http.client").client.IncompleteRead(b""), io.BytesIO(b"ok")]) as request, patch("official_sources.time.sleep"):
            self.assertEqual(fetch_bytes("https://example.invalid"), b"ok")
            self.assertEqual(request.call_count, 2)


def pd_series(day, values):
    return {key: {day: Decimal(value)} for key, value in values.items()}


class SnapshotLogicTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.specs = load_specs()

    def test_release_is_the_following_thursday_415_and_the_cutoff_is_always_a_thursday(self):
        self.assertEqual(PD_RELEASE_LAG_DAYS, 8)
        self.assertEqual(pd_release(date(2026, 12, 9)).isoformat(), "2026-12-17T16:15:00-05:00")
        self.assertEqual(pd_release(date(2026, 12, 16)).isoformat(), "2026-12-24T16:15:00-05:00")
        for stamp, expected in ((datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc), date(2026, 12, 10)),
                                (datetime(2026, 12, 17, 21, 0, tzinfo=timezone.utc), date(2026, 12, 10)),
                                (datetime(2026, 12, 17, 21, 20, tzinfo=timezone.utc), date(2026, 12, 17)),
                                (datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc), date(2026, 12, 17)),
                                (datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc), date(2026, 12, 17)),
                                (datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc), date(2026, 12, 17))):
            cutoff = pd_released_through(stamp)
            self.assertEqual(cutoff.date(), expected)
            self.assertEqual(cutoff.weekday(), 3)

    def released_week(self):
        released, pending = date(2026, 12, 9), date(2026, 12, 16)
        values = (("PDPOSGST-TOT", "474717"), ("PDPOSGS-B", "100814"), ("PDPOSGS-BFRN", "7105"),
                  ("PDSORA-UTSETTOT", "3148818"), ("PDSIRRA-UTSETTOT", "2835065"), ("PDFTD-USTET", "92446"),
                  ("PDFTR-USTET", "116466"), ("PDPOSGSC-L2", "59773"), ("PDPOSGSC-G2L3", "27360"),
                  ("PDPOSGSC-G3L6", "52034"), ("PDPOSGSC-G6L7", "32745"), ("PDPOSGSC-G7L11", "36207"),
                  ("PDPOSGSC-G11L21", "72057"), ("PDPOSGSC-G21", "86582"),
                  ("PDPOSTIPS-L2", "10"), ("PDPOSTIPS-G2", "10"), ("PDPOSTIPS-G6L11", "10"), ("PDPOSTIPS-G11", "10"))
        series = {key: {released: Decimal(value), pending: Decimal("1")} for key, value in values}
        return released, pending, series

    def test_pd_weeks_wait_eight_days_enforce_the_regime_and_carry_available_at(self):
        released, pending, series = self.released_week()
        now = datetime(2026, 12, 17, 21, 20, tzinfo=timezone.utc)  # Thursday 16:20 ET: the Dec 9 week is public
        weeks = build_pd_weeks(series, now)
        self.assertEqual(list(weeks), [released])
        self.assertEqual(weeks[released]["available_at"], "2026-12-17")
        self.assertEqual(pd_coupon_crossfoot(weeks)["weeks_checked"], 1)
        dealers, variants = calculate_dealers(self.specs, weeks)
        self.assertEqual(dealers["nyfed_pd_net_treasury_coupons"]["latest"],
                         {"date": "2026-12-09", "value": 366.758, "available_at": "2026-12-17"})
        self.assertEqual(dealers["nyfed_pd_treasury_repo_net"]["latest"]["value"], 313.753)
        self.assertEqual(variants["nyfed_pd_treasury_fails"]["fails_to_receive"]["latest"]["value"], 116.466)
        # A missing reverse repo leg omits the week rather than zero-filling it.
        series["PDSIRRA-UTSETTOT"] = {}
        self.assertEqual(calculate_dealers(self.specs, build_pd_weeks(series, now))[0]["nyfed_pd_treasury_repo_net"]["history"], [])
        for key, pattern in (("PDPOSTIPS-L2", "missing"), ("PDPOSGSC-L2", "missing")):
            saved = series.pop(key)
            with self.subTest(key=key), self.assertRaisesRegex(AccountingError, pattern):
                pd_coupon_crossfoot(build_pd_weeks(series, now))
            series[key] = saved
        series["PDPOSGSC-G11"] = {released: Decimal(0)}
        with self.assertRaisesRegex(AccountingError, "unexpected"):
            pd_coupon_crossfoot(build_pd_weeks(series, now))

    def test_a_published_wednesday_without_the_total_fails_instead_of_vanishing(self):
        released, pending, series = self.released_week()
        del series["PDPOSGST-TOT"][released]
        with self.assertRaisesRegex(AccountingError, "PDPOSGST-TOT missing for published week 2026-12-09"):
            build_pd_weeks(series, datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc))
        # A week that only the financing section reports is caught the same way.
        series["PDPOSGST-TOT"][released] = Decimal("474717")
        series["PDFTD-USTET"][date(2026, 11, 25)] = Decimal("1")
        with self.assertRaisesRegex(AccountingError, "2026-11-25"):
            build_pd_weeks(series, datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc))

    def test_a_missing_wednesday_is_never_served_before_its_release(self):
        released, pending, series = self.released_week()
        now = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)  # Monday Dec 21: Dec 16 is still unpublished
        self.assertEqual(list(build_pd_weeks(series, now)), [released])

    def test_evaluation_is_driven_by_the_spec_components(self):
        released, pending, series = self.released_week()
        weeks = build_pd_weeks(series, datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc))
        values = weeks[released]["values"]
        spec = self.specs["nyfed_pd_treasury_repo_net"]
        self.assertEqual(evaluate(spec, values, released), Decimal("313.753"))
        flipped = deepcopy(spec)
        flipped["components"][1]["sign"] = 1
        self.assertEqual(evaluate(flipped, values, released), Decimal("5983.883"))
        self.assertEqual(evaluate(self.specs["nyfed_pd_net_treasury_coupons"], values, released), Decimal("366.758"))
        legacy = dict(values, **{"PDPOSGSC-G11": Decimal(5)})
        self.assertEqual(evaluate(self.specs["nyfed_pd_net_treasury_coupons"], legacy, date(2020, 6, 3)), Decimal("208.124"))
        with self.assertRaisesRegex(ValueError, "formula must match"):
            validate_sources({**self.specs, "nyfed_pd_treasury_repo_net": flipped})
        flipped_variant = deepcopy(self.specs)
        flipped_variant["nyfed_pd_treasury_fails"]["variants"]["fails_to_receive"]["components"][0]["sign"] = -1
        with self.assertRaisesRegex(ValueError, "fails_to_receive: formula must match"):
            validate_sources(flipped_variant)
        fails = self.specs["nyfed_pd_treasury_fails"]
        self.assertEqual(evaluate(effective(fails["variants"]["fails_to_receive"], fails), values, released), Decimal("116.466"))

    def test_auction_months_need_full_window_coverage_and_a_complete_release(self):
        issues = [issue("A", "2026-11-16", "40", dealer="20"), issue("B", "2026-11-30", "60", dealer="0"),
                  issue("C", "2026-12-15", "50", dealer="5")]
        self.assertEqual(sorted(complete_months(issues, date(2026, 1, 1), date(2026, 12, 31))), [(2026, 11)])
        self.assertEqual(complete_months(issues, date(2026, 11, 30), date(2026, 12, 31)), {})  # single-day November
        self.assertEqual(complete_months([issue("H", "2026-11-20", "10")], date(2026, 1, 1), date(2026, 12, 31)), {})
        # A final coupon settlement on the 28th still completes February when the release reaches it.
        february = [issue("F", "2026-02-28", "10"), issue("G", "2026-01-15", "10")]
        self.assertEqual(sorted(complete_months(february, date(2026, 1, 1), date(2026, 12, 31))), [(2026, 1), (2026, 2)])
        self.assertEqual(complete_months([], date(2026, 1, 1), date(2026, 12, 31)), {})

    def test_release_calendar_is_judged_on_the_full_workbook_not_the_window(self):
        # The last May coupon settled on the 28th, before the month's last weekday, so the window alone
        # cannot prove May is complete; the June rows in the full workbook can.
        window = [issue("A", "2026-05-15", "40"), issue("B", "2026-05-28", "60")]
        release = window + [issue("C", "2026-06-15", "50")]
        self.assertEqual(complete_months(window, date(2026, 5, 1), date(2026, 5, 31)), {})  # window alone cannot confirm
        months = complete_months(window, date(2026, 5, 1), date(2026, 5, 31), release_items=release)
        self.assertEqual(sorted(months), [(2026, 5)])
        self.assertEqual(len(months[(2026, 5)]), 2)
        data = calculate_auctions(self.specs, window, [], date(2026, 5, 1), date(2026, 5, 31), release_issues=release)
        self.assertEqual([row["date"] for row in data["treasury_auction_dealer_share"]["history"]], ["2026-05-31"])
        self.assertEqual(data["treasury_auction_bid_to_cover"]["history"], [])
        self.assertEqual(data["treasury_auction_bid_to_cover"]["months_without_full_results"], ["2026-05"])

    def test_auction_shares_sum_every_component_with_its_sign(self):
        spec = deepcopy(self.specs["treasury_auction_dealer_share"])
        spec["components"].append({"sign": -1, "source": deepcopy(spec["components"][0]["source"])})
        spec["components"][1]["source"]["primary"]["series_id"] = "Individuals"
        rows = [issue("A", "2026-11-30", "40", dealer="8", Individuals="2"), issue("B", "2026-11-30", "60", dealer="4")]
        self.assertEqual(evaluate_auction(spec, rows), Decimal(10))  # (8 + 4 - 2) / 100 * 100
        self.assertEqual(evaluate_auction(self.specs["treasury_auction_dealer_share"], rows), Decimal(12))
        with self.assertRaises(AccountingError):
            evaluate_auction(self.specs["treasury_auction_dealer_share"], [])

    def test_auction_months_are_complete_value_weighted_and_carry_available_at(self):
        issues = [issue("A", "2026-11-16", "40", dealer="20"), issue("B", "2026-11-30", "60", dealer="0"),
                  issue("C", "2026-12-15", "50", dealer="5")]
        auctions = [
            {"cusip": "A", "issue_date": "2026-11-16", "total_accepted": Decimal(40_000_000_000), "total_tendered": Decimal(120_000_000_000)},
            {"cusip": "B", "issue_date": "2026-11-30", "total_accepted": None, "total_tendered": None},
            {"cusip": "D", "issue_date": "2026-12-01", "total_accepted": Decimal(10_000_000_000), "total_tendered": Decimal(30_000_000_000)},
            {"cusip": "E", "issue_date": "2026-12-15", "total_accepted": None, "total_tendered": None},
        ]
        window = date(2026, 1, 1), date(2026, 12, 31)
        data = calculate_auctions(self.specs, issues, auctions, *window)
        share = data["treasury_auction_dealer_share"]["history"]
        self.assertEqual(share, [{"date": "2026-11-30", "value": 20.0,
                                  "available_at": (date(2026, 11, 30) + timedelta(days=INVESTOR_CLASS_AVAILABLE_LAG_DAYS)).isoformat()}])
        self.assertEqual(share[0]["available_at"], "2026-12-25")
        # Bid-to-cover comes from Fiscal Data alone: November is published even without an investor-class row for D,
        # but December waits until every auction has results.
        # November's bid-to-cover waits because Fiscal Data has not posted every November result.
        self.assertEqual(data["treasury_auction_bid_to_cover"]["history"], [])
        self.assertEqual(data["treasury_auction_bid_to_cover"]["latest"], None)
        self.assertEqual(data["treasury_auction_bid_to_cover"]["months_without_full_results"], ["2026-11"])
        for indicator_id in ("treasury_auction_foreign_share", "treasury_auction_investment_fund_share",
                             "treasury_auction_soma_share"):
            self.assertEqual(data[indicator_id]["history"][0]["value"], 0.0)
        with self.assertRaisesRegex(AccountingError, "Duplicate"):
            calculate_auctions(self.specs, issues + [issues[0]], auctions, *window)


if __name__ == "__main__":
    unittest.main()
