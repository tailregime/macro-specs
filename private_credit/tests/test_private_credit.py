"""Unit tests for the private credit BDC catalog: filings, guards, aggregation, MCP layout and isolation."""
import copy
from datetime import date, datetime, timedelta
import hashlib
import json
from pathlib import Path
import re
import subprocess
import unittest
from unittest import mock

import matplotlib.dates as mdates

from private_credit import edgar
from private_credit.analysis import aggregate, basket_series, calendar_quarter, eligible, observations
from private_credit.charts import build_figure
from private_credit.edgar import RateLimiter, fiscal_year_end
from private_credit.filings import (
    CONCEPTS, DICTIONARY, PIK_FAMILIES, CompanyFacts, balance_sheet_check, fair_value_check, fiscal_quarter,
    records, pik_check, rounding_unit, tolerance, tag_coverage,
)
from private_credit.layout import inspect
from private_credit.refresh import HERE, ROOT, basket_as_of, expand, load_snapshot, validate_specs

CUTOFF = date(2027, 3, 1)
ENDS = ("2025-03-31", "2025-06-30", "2025-09-30", "2025-12-31", "2026-03-31", "2026-06-30", "2026-09-30", "2026-12-31")
FILED = ("2025-05-08", "2025-08-06", "2025-11-10", "2026-02-20", "2026-05-07", "2026-08-05", "2026-11-09", "2027-02-18")
STARTS = ("2025-01-01", "2025-01-01", "2025-01-01", "2025-01-01", "2026-01-01", "2026-01-01", "2026-01-01", "2026-01-01")
INDICATORS = ("private_credit_bdc_fv_to_cost", "private_credit_bdc_pik_share",
              "private_credit_bdc_unrealized_depreciation_rate", "private_credit_bdc_debt_to_nav")


def fact(end, filed, value, *, start=None, form="10-Q", fp=None, accession=None, i=0):
    quarter = fp or ("FY" if form.startswith("10-K") else f"Q{(i % 4) + 1}")
    return dict(start=start, end=end, filed=filed, fp=quarter, form=form, val=value, accn=accession or f"acc-{i}")


def payload(*, pik_tag="InterestIncomeOperatingPaidInKind", temporary_equity=False, pik_scale=0.0, cost=1000,
            fair_value=980, appreciation=None, depreciation=None, tax_cost=None, net=None, net_assets_tag="StockholdersEquity",
            first_year_facts=True, forms=None, income_ytd=None):
    """Eight quarters of a December year-end issuer with year-to-date flows and instant balances."""
    gaap = {}
    income_ytd = income_ytd or [100, 220, 350, 500, 110, 230, 360, 520]
    for i, (end, filed, start) in enumerate(zip(ENDS, FILED, STARTS)):
        if not first_year_facts and i < 3:
            continue
        form = (forms or {}).get(i) or ("10-K" if end.endswith("12-31") else "10-Q")
        gaap.setdefault("GrossInvestmentIncomeOperating", {"units": {"USD": []}})["units"]["USD"].append(
            fact(end, filed, income_ytd[i], start=start, form=form, i=i))
        gaap.setdefault(pik_tag, {"units": {"USD": []}})["units"]["USD"].append(
            fact(end, filed, round(income_ytd[i] * pik_scale), start=start, form=form, i=i))
        instants = (("Assets", 1503), ("Liabilities", 401 if not temporary_equity else 301),
                    ("InvestmentOwnedAtCost", cost), ("InvestmentOwnedAtFairValue", fair_value), ("DebtInstrumentCarryingAmount", 800))
        for tag, value in instants:
            gaap.setdefault(tag, {"units": {"USD": []}})["units"]["USD"].append(fact(end, filed, value, form=form, i=i))
        equity = 1102 if net_assets_tag == "StockholdersEquity" else -1102
        gaap.setdefault(net_assets_tag, {"units": {"USD": []}})["units"]["USD"].append(fact(end, filed, equity, form=form, i=i))
        if temporary_equity:
            gaap.setdefault("TemporaryEquityCarryingAmountAttributableToParent", {"units": {"USD": []}})["units"]["USD"].append(
                fact(end, filed, 100, form=form, i=i))
        if None not in (appreciation, depreciation, tax_cost):
            for tag, value in (("TaxBasisOfInvestmentsCostForIncomeTaxPurposes", tax_cost),
                               ("TaxBasisOfInvestmentsGrossUnrealizedAppreciation", appreciation),
                               ("TaxBasisOfInvestmentsGrossUnrealizedDepreciation", depreciation),
                               ("TaxBasisOfInvestmentsUnrealizedAppreciationDepreciationNet", net)):
                if value is not None:
                    gaap.setdefault(tag, {"units": {"USD": []}})["units"]["USD"].append(fact(end, filed, value, form=form, i=i))
    return {"cik": 1, "facts": {"us-gaap": gaap}}


def rows_for(payload_, cutoff=CUTOFF, fye="12-31"):
    """Earliest-filed vintage per period end."""
    rows = records(CompanyFacts(payload_, cutoff, fye))
    return {row["end"]: row for row in sorted(rows, key=lambda r: (r["filed"], r["amended_filing"])) if not row["comparative_column"]}


def decorate(rows, ticker="TEST"):
    from private_credit.analysis import issuer_metrics
    for row in rows:
        row["ticker"] = ticker
        row["metrics"] = issuer_metrics(row)
        row["average_cost_usd"] = row["metrics"]["average_cost_usd"]
    return rows


class CatalogTests(unittest.TestCase):
    def test_catalog_validates_and_counts(self):
        specs = validate_specs()
        self.assertEqual(set(specs), set(INDICATORS))
        for spec in specs.values():
            self.assertIn("filed", spec["publication_lag"])
            self.assertTrue(any("filed" in pitfall or "leak" in pitfall for pitfall in spec["pitfalls"]))
            self.assertIn("PSEC", spec["publication_lag"])
            self.assertEqual(spec["components"][0]["endpoint"], "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json")
            self.assertTrue(all(component["concept"] in DICTIONARY["concepts"] for component in spec["components"]))
        # In-memory invalid specs keep the test free of temporary files.
        invalid = {f"{name}.json": copy.deepcopy(spec) for name, spec in specs.items()}
        del invalid["private_credit_bdc_pik_share.json"]["pitfalls"]
        with self.assertRaisesRegex(ValueError, "pitfalls"):
            validate_specs(invalid)
        invalid["private_credit_bdc_pik_share.json"]["pitfalls"] = specs["private_credit_bdc_pik_share"]["pitfalls"]
        del invalid["private_credit_bdc_pik_share.json"]["components"]
        with self.assertRaisesRegex(ValueError, "components"):
            validate_specs(invalid)

    def test_tag_dictionary_is_deterministic_and_family_safe(self):
        seen = {}
        for concept, body in DICTIONARY["concepts"].items():
            self.assertEqual(CONCEPTS[concept], tuple(body["tags"]))
            for tag in body["tags"]:
                self.assertNotIn(tag, seen, f"{tag} listed under {seen.get(tag)} and {concept}")
                seen[tag] = concept
        flat = [concept for family in PIK_FAMILIES for concept in family]
        self.assertEqual(len(flat), len(set(flat)))
        self.assertEqual(PIK_FAMILIES[0], ("pik_combined",))
        for legacy in ("PaidInKindInterest", "DividendsPaidinkind"):
            self.assertNotIn(legacy, seen)
            self.assertIn(legacy, DICTIONARY["excluded_tags"])
        self.assertIn("AssetsNet", CONCEPTS["net_assets"])
        self.assertNotIn("InvestmentOwnedUnrecognizedUnrealizedAppreciation", seen)
        self.assertIn("InvestmentOwnedUnrecognizedUnrealizedAppreciation", DICTIONARY["excluded_tags"])

    def test_frozen_tag_coverage_matches_the_dictionary(self):
        coverage = json.loads((HERE / "data" / "tag_coverage.json").read_text(encoding="utf-8"))
        self.assertEqual(coverage["as_of"], "2026-12-21")
        observed = {tag for tags in coverage["issuers"].values() for tag in tags}
        self.assertEqual(set(coverage["issuers"]), {"ARCC", "OBDC", "BXSL", "FSK", "GBDC", "MAIN", "HTGC", "PSEC"})
        dictionary_tags = {tag for tags in CONCEPTS.values() for tag in tags}
        self.assertTrue(observed <= dictionary_tags)
        for tags in coverage["issuers"].values():
            for entry in tags.values():
                self.assertLessEqual(entry["last_filed"], coverage["as_of"])
        for concept, tags in CONCEPTS.items():
            self.assertTrue(set(tags) & observed, f"no issuer reports any tag for {concept}")
        pik_issuers = [ticker for ticker, tags in coverage["issuers"].items() if "InterestIncomeOperatingPaidInKind" in tags]
        self.assertGreaterEqual(len(pik_issuers), 5)
        self.assertNotIn("MAIN", pik_issuers)
        self.assertIn("AssetsNet", coverage["issuers"]["HTGC"])

    def test_tag_coverage_respects_the_filed_cutoff(self):
        payload_ = payload()
        full = tag_coverage(payload_, CUTOFF)
        self.assertEqual(full["InvestmentOwnedAtCost"]["facts"], 8)
        early = tag_coverage(payload_, date(2025, 8, 7))
        self.assertEqual(early["InvestmentOwnedAtCost"]["facts"], 2)
        self.assertEqual(early["InvestmentOwnedAtCost"]["last_filed"], "2025-08-06")
        self.assertNotIn("PaidInKindInterest", full)


class FilingTests(unittest.TestCase):
    def test_year_to_date_becomes_discrete_quarters_and_q4(self):
        rows = rows_for(payload(pik_scale=.2))
        self.assertEqual(rows["2025-06-30"]["total_investment_income_usd"], 120)
        self.assertEqual(rows["2025-12-31"]["total_investment_income_usd"], 150)
        self.assertEqual(rows["2026-03-31"]["total_investment_income_usd"], 110)
        self.assertEqual(rows["2025-09-30"]["pik_income_usd"], 26)
        self.assertEqual(rows["2025-09-30"]["pik_tag_family"], "pik_interest")

    def test_annual_flow_is_withheld_when_the_nine_month_leg_is_missing(self):
        rows = rows_for(payload(pik_scale=.2, first_year_facts=False))
        # FY2025 is the first filing: no Q1-Q3 legs exist, so no discrete Q4 may be published.
        self.assertIsNone(rows["2025-12-31"]["total_investment_income_usd"])
        self.assertIsNone(rows["2025-12-31"]["pik_income_usd"])
        self.assertEqual(rows["2025-12-31"]["investment_cost_usd"], 1000)
        # The next fiscal year has every quarter, so its Q4 is FY minus nine months.
        self.assertEqual(rows["2026-12-31"]["total_investment_income_usd"], 160)
        # A nine-month leg filed with the Q3 10-Q is enough: Q4 becomes FY minus nine months.
        only_q3 = payload(pik_scale=.2, first_year_facts=False)
        gaap = only_q3["facts"]["us-gaap"]
        for tag, value in (("GrossInvestmentIncomeOperating", 350), ("InterestIncomeOperatingPaidInKind", 70),
                           ("Assets", 1503), ("Liabilities", 401), ("StockholdersEquity", 1102), ("InvestmentOwnedAtCost", 1000),
                           ("InvestmentOwnedAtFairValue", 980), ("DebtInstrumentCarryingAmount", 800)):
            start = "2025-01-01" if tag in ("GrossInvestmentIncomeOperating", "InterestIncomeOperatingPaidInKind") else None
            gaap.setdefault(tag, {"units": {"USD": []}})["units"]["USD"].append(
                fact("2025-09-30", "2025-11-10", value, start=start, form="10-Q", i=2, accession="q3-acc"))
        rows = rows_for(only_q3)
        self.assertEqual(rows["2025-12-31"]["total_investment_income_usd"], 150)
        self.assertEqual(rows["2025-12-31"]["pik_income_usd"], 30)

    def test_point_in_time_guard_uses_filed_not_period_end(self):
        rows = rows_for(payload(pik_scale=.2), cutoff=date(2026, 11, 1))
        self.assertIn("2026-06-30", rows)
        self.assertNotIn("2026-09-30", rows)
        full = rows_for(payload(pik_scale=.2))
        self.assertEqual(full["2026-09-30"]["filed"], "2026-11-09")
        series = basket_series(decorate(list(records(CompanyFacts(payload(pik_scale=.2), CUTOFF)))), as_of="2026-10-01")
        self.assertEqual(series[-1]["quarter"], "2026-Q2")

    def test_comparative_column_is_dated_when_it_was_filed(self):
        base = payload(pik_scale=.2)
        gaap = base["facts"]["us-gaap"]
        gaap["StockholdersEquity"]["units"]["USD"].append(fact("2024-12-31", "2025-05-08", 1050, i=0))
        gaap["InvestmentOwnedAtCost"]["units"]["USD"].append(fact("2024-12-31", "2025-05-08", 950, i=0))
        vintages = [row for row in records(CompanyFacts(base, CUTOFF)) if row["end"] == "2024-12-31"]
        self.assertTrue(all(row["comparative_column"] for row in vintages))
        self.assertEqual(vintages[0]["filed"], "2025-05-08")
        self.assertEqual(vintages[0]["investment_cost_usd"], 950)
        self.assertIsNone(vintages[0]["total_investment_income_usd"])
        self.assertEqual(records(CompanyFacts(base, date(2025, 5, 7))), [])

    def test_amendment_cannot_leak_into_original_report(self):
        base = payload(pik_scale=.2)
        gaap = base["facts"]["us-gaap"]
        gaap["InvestmentOwnedAtFairValue"]["units"]["USD"].append(fact("2026-09-30", "2026-11-09", 900, form="10-Q/A", i=2, accession="amend"))
        self.assertEqual(rows_for(base)["2026-09-30"]["investment_fair_value_usd"], 980)
        for tag in gaap.values():
            for item in tag["units"]["USD"]:
                if item["end"] == "2026-09-30" and item["accn"] == "acc-6":
                    item.update(form="10-Q/A", accn="amend")
        gaap["InvestmentOwnedAtFairValue"]["units"]["USD"].append(fact("2026-09-30", "2026-11-09", 980, form="10-Q/A", accession="amend"))
        row = rows_for(base)["2026-09-30"]
        self.assertEqual((row["filed"], row["amended_filing"]), ("2026-11-09", True))
        self.assertNotIn("2026-09-30", rows_for(base, cutoff=date(2026, 11, 8)))

    def test_annual_amendment_keeps_its_own_filing_date(self):
        base = payload(pik_scale=.2, forms={3: "10-K/A"})
        rows = rows_for(base)
        self.assertEqual((rows["2025-12-31"]["filed"], rows["2025-12-31"]["amended_filing"], rows["2025-12-31"]["fiscal_quarter"]),
                         ("2026-02-20", True, 4))
        self.assertEqual(rows["2025-12-31"]["total_investment_income_usd"], 150)
        self.assertNotIn("2025-12-31", rows_for(base, cutoff=date(2026, 2, 19)))

    def test_balance_sheet_identity_with_temporary_equity_and_rejection(self):
        rows = rows_for(payload(temporary_equity=True))
        self.assertEqual(rows["2026-09-30"]["guards"]["balance_sheet"], "passes")
        self.assertFalse(rows["2026-09-30"]["rejected"])
        broken = payload(temporary_equity=True)
        broken["facts"]["us-gaap"]["Assets"]["units"]["USD"][6]["val"] = 1603
        rows = rows_for(broken)
        self.assertEqual(rows["2026-09-30"]["guards"]["balance_sheet"], "fails")
        self.assertTrue(rows["2026-09-30"]["rejected"])
        self.assertEqual(balance_sheet_check(30_596, 16_650, None, 13_946), "passes")
        self.assertEqual(balance_sheet_check(30_596, 16_500, None, 13_946), "fails")
        self.assertEqual(balance_sheet_check(6_038_758, 1_612_574, 1_551_095, 2_875_089), "passes")
        self.assertEqual(balance_sheet_check(6_038_758, 1_612_574, None, 2_875_089), "fails")
        self.assertEqual(balance_sheet_check(None, 1, None, 1), "missing")
        self.assertEqual((rounding_unit(30_596_000_000, 16_650_000_000), rounding_unit(6_038_758)), (1_000_000, 1))
        self.assertEqual(tolerance(30_596_000_000, 16_650_000_000), 2_000_000)

    def test_assets_net_recovers_net_assets_with_sign_normalisation(self):
        rows = rows_for(payload(net_assets_tag="AssetsNet", pik_scale=.2))
        row = rows["2026-09-30"]
        self.assertEqual(row["net_assets_usd"], 1102)
        self.assertEqual(row["guards"]["balance_sheet"], "passes")
        broken = payload(net_assets_tag="AssetsNet")
        broken["facts"]["us-gaap"]["AssetsNet"]["units"]["USD"][6]["val"] = -1000
        row = rows_for(broken)["2026-09-30"]
        self.assertEqual((row["net_assets_usd"], row["guards"]["balance_sheet"], row["rejected"]), (-1000, "unphysical", True))
        # A negative StockholdersEquity is insolvency, never flipped to a positive net asset value.
        insolvent = payload(pik_scale=.2)
        insolvent["facts"]["us-gaap"]["StockholdersEquity"]["units"]["USD"][6]["val"] = -1102
        row = rows_for(insolvent)["2026-09-30"]
        self.assertEqual((row["net_assets_usd"], row["guards"]["balance_sheet"]), (-1102, "unphysical"))
        self.assertTrue(row["rejected"])
        # When both tags exist, StockholdersEquity wins and the credit-balance duplicate is ignored.
        both = payload(net_assets_tag="AssetsNet")
        both["facts"]["us-gaap"]["StockholdersEquity"] = {"units": {"USD": [
            fact(end, filed, 1102, form="10-K" if end.endswith("12-31") else "10-Q", i=i)
            for i, (end, filed) in enumerate(zip(ENDS, FILED))]}}
        self.assertEqual(rows_for(both)["2026-09-30"]["net_assets_usd"], 1102)

    def test_fair_value_cross_foot_statuses(self):
        consistent = payload(cost=1003, fair_value=983, tax_cost=1003, appreciation=60, depreciation=80, net=-20)
        self.assertEqual(rows_for(consistent)["2026-09-30"]["guards"]["fair_value"], "gaap_cross_footed")
        # A tax footnote on a different cost basis is judged only on its own consistency and
        # never produces a gap against GAAP cost or fair value.
        tax_only = payload(cost=1003, fair_value=973, tax_cost=993, appreciation=60, depreciation=80, net=-20)
        row = rows_for(tax_only)["2026-09-30"]
        self.assertEqual((row["guards"]["fair_value"], row["fair_value_gaap_gap_usd"], row["tax_schedule_gap_usd"]),
                         ("tax_schedule_consistent", None, None))
        self.assertFalse(row["rejected"])
        self.assertEqual(rows_for(payload())["2026-09-30"]["guards"]["fair_value"], "cost_and_fv_verified_no_schedule")
        inconsistent = payload(cost=1003, fair_value=983, tax_cost=1003, appreciation=60, depreciation=80, net=5)
        self.assertEqual(rows_for(inconsistent)["2026-09-30"]["guards"]["fair_value"], "fails")
        footnote = payload(cost=1003, fair_value=973, tax_cost=993, appreciation=60, depreciation=80, net=5)
        row = rows_for(footnote)["2026-09-30"]
        self.assertEqual(row["guards"]["fair_value"], "tax_schedule_inconsistent")
        self.assertFalse(row["rejected"])
        self.assertEqual(row["net_implied_unrealized_usd"], -30)
        failing = payload(cost=1003, fair_value=993, tax_cost=1003, appreciation=60, depreciation=80, net=-20)
        row = rows_for(failing)["2026-09-30"]
        self.assertEqual((row["guards"]["fair_value"], row["rejected"], row["fair_value_gaap_gap_usd"]), ("fails", True, -10))
        # Gross legs are magnitudes: a signed negative depreciation reconciles like a positive one.
        signed = payload(cost=1003, fair_value=983, tax_cost=1003, appreciation=60, depreciation=-80, net=-20)
        self.assertEqual(rows_for(signed)["2026-09-30"]["guards"]["fair_value"], "gaap_cross_footed")
        self.assertEqual(fair_value_check(1003, 983, 1003, 60, -80, 20)[:2], ("gaap_cross_footed", 0))
        self.assertEqual(fair_value_check(1003, 983, 1003, 60, 80, 5)[0], "fails")
        self.assertEqual(fair_value_check(1003, 973, 993, 60, 80, -20), ("tax_schedule_consistent", None, None))
        self.assertEqual(fair_value_check(1003, 973, 998, 60, 80, -20)[0], "tax_schedule_consistent")
        self.assertEqual(fair_value_check(1000, 0, 1000, 60, 80, -20)[0], "unphysical")
        self.assertEqual(fair_value_check(1000, 980, None, None, None, None)[0], "cost_and_fv_verified_no_schedule")

    def test_failed_cross_foot_suppresses_the_observation(self):
        good = payload(pik_scale=.2)
        basket = decorate(list(records(CompanyFacts(good, CUTOFF))), "GOOD")
        bad = payload(cost=1003, fair_value=993, tax_cost=1003, appreciation=60, depreciation=80, net=-20, pik_scale=.2)
        basket += decorate(list(records(CompanyFacts(bad, CUTOFF))), "BAD")
        series = basket_series(basket, "2026-12-31")
        block = series[-1]["private_credit_bdc_fv_to_cost"]
        self.assertEqual(sorted(block["issuers"]), ["GOOD"])
        observation = observations(series)["private_credit_bdc_fv_to_cost"][-1]
        self.assertNotIn("BAD", observation["issuers"])

    def test_late_annual_amendment_still_anchors_to_its_year_end(self):
        base = payload(pik_scale=.2, forms={3: "10-K/A"})
        gaap = base["facts"]["us-gaap"]
        for tag in gaap.values():
            for item in tag["units"]["USD"]:
                if item["end"] == "2025-12-31":
                    item["filed"] = "2026-06-30"  # 181 days after the fiscal year end
        row = rows_for(base)["2025-12-31"]
        self.assertEqual((row["filed"], row["fiscal_quarter"], row["total_investment_income_usd"]), ("2026-06-30", 4, 150))
        self.assertNotIn("2025-12-31", rows_for(base, cutoff=date(2026, 6, 29)))

    def test_discrete_quarters_and_half_year_derive_q4(self):
        def with_legs(legs, filed=("2025-05-08", "2025-08-06", "2025-11-10")):
            base = payload(pik_scale=.2, first_year_facts=False)
            gaap = base["facts"]["us-gaap"]
            for i, ((start, end, value), day) in enumerate(zip(legs, filed)):
                gaap["GrossInvestmentIncomeOperating"]["units"]["USD"].append(
                    fact(end, day, value, start=start, form="10-Q", i=2, accession=f"legs-{i}"))
            return base
        quarters = (("2025-01-01", "2025-03-31", 100), ("2025-04-01", "2025-06-30", 120), ("2025-07-01", "2025-09-30", 130))
        rows = rows_for(with_legs(list(quarters)))
        self.assertEqual(rows["2025-12-31"]["total_investment_income_usd"], 150)
        # A lone discrete Q2 or Q3 fact is classified by the fiscal calendar, not as fiscal Q1.
        self.assertEqual(rows["2025-06-30"]["fiscal_quarter"], 2)
        self.assertEqual(rows["2025-06-30"]["total_investment_income_usd"], 120)
        self.assertEqual(rows["2025-09-30"]["fiscal_quarter"], 3)
        half = with_legs([("2025-01-01", "2025-06-30", 220), ("2025-07-01", "2025-09-30", 130)], ("2025-08-06", "2025-11-10"))
        self.assertEqual(rows_for(half)["2025-12-31"]["total_investment_income_usd"], 150)

    def test_comparative_flow_only_vintage_is_kept(self):
        base = payload(pik_scale=.2)
        base["facts"]["us-gaap"]["GrossInvestmentIncomeOperating"]["units"]["USD"].append(
            fact("2025-03-31", "2026-05-07", 100, start="2025-01-01", form="10-Q", i=0, accession="acc-4"))
        base["facts"]["us-gaap"]["InterestIncomeOperatingPaidInKind"]["units"]["USD"].append(
            fact("2025-03-31", "2026-05-07", 20, start="2025-01-01", form="10-Q", i=0, accession="acc-4"))
        vintages = [row for row in records(CompanyFacts(base, CUTOFF)) if row["end"] == "2025-03-31"]
        self.assertIn(("2026-05-07", 100, 20), [(row["filed"], row["total_investment_income_usd"], row["pik_income_usd"]) for row in vintages])

    def test_offline_mode_never_reaches_the_network(self):
        with (mock.patch.object(edgar, "cached", return_value=None), mock.patch.object(edgar, "LOCAL", ROOT / "missing"),
              mock.patch.object(edgar, "_get") as network):
            with self.assertRaisesRegex(edgar.OfflineCacheMiss, "--fetch"):
                edgar.company_facts(1287750, RateLimiter(), fetch=False)
            with self.assertRaisesRegex(edgar.OfflineCacheMiss, "--fetch"):
                edgar.submissions(1287750, RateLimiter(), fetch=False)
            network.assert_not_called()

    def test_pik_bounds_withhold_values(self):
        rows = rows_for(payload(pik_scale=1.5))
        self.assertEqual(rows["2026-09-30"]["guards"]["pik_bounds"], "fails")
        self.assertIsNone(rows["2026-09-30"]["pik_income_usd"])
        self.assertTrue(rows["2026-09-30"]["rejected"])
        self.assertEqual(pik_check(0, 100), "passes")
        self.assertEqual(pik_check(-1, 100), "fails")
        self.assertEqual(pik_check(5, 0), "unphysical")

    def test_pik_family_precedence_and_note_level_elements_are_excluded(self):
        combined = payload(pik_tag="InterestAndDividendIncomeOperatingPaidInKind", pik_scale=.3)
        rows = rows_for(combined)
        self.assertEqual((rows["2026-09-30"]["pik_income_usd"], rows["2026-09-30"]["pik_tag_family"]), (39, "pik_combined"))
        combined["facts"]["us-gaap"]["InterestIncomeOperatingPaidInKind"] = {"units": {"USD": [
            fact(end, filed, 60, start=start, form="10-K" if end.endswith("12-31") else "10-Q", i=i)
            for i, (end, filed, start) in enumerate(zip(ENDS, FILED, STARTS))]}}
        self.assertEqual(rows_for(combined)["2026-09-30"]["pik_income_usd"], 39)
        both = payload(pik_scale=.1)
        both["facts"]["us-gaap"]["DividendIncomeOperatingPaidInKind"] = {"units": {"USD": [
            fact(end, filed, 30, start=start, form="10-K" if end.endswith("12-31") else "10-Q", i=i)
            for i, (end, filed, start) in enumerate(zip(ENDS, FILED, STARTS))]}}
        row = rows_for(both)["2025-09-30"]
        self.assertEqual((row["pik_income_usd"], row["pik_tag_family"]), (13, "pik_interest+pik_dividend"))
        legacy = payload(pik_tag="PaidInKindInterest", pik_scale=.1)
        self.assertIsNone(rows_for(legacy)["2025-09-30"]["pik_income_usd"])

    def test_staggered_fiscal_year_ends(self):
        self.assertEqual([fiscal_quarter(date(2026, m, d), "06-30") for m, d in ((9, 30), (12, 31), (3, 31), (6, 30))], [1, 2, 3, 4])
        self.assertEqual([fiscal_quarter(date(2026, m, d), "09-30") for m, d in ((12, 31), (3, 31), (6, 30), (9, 30))], [1, 2, 3, 4])
        self.assertEqual(calendar_quarter("2026-09-30"), "2026-Q3")
        self.assertEqual(calendar_quarter("2026-06-30"), "2026-Q2")
        self.assertEqual(fiscal_year_end({"fiscalYearEnd": "0630"}), "06-30")
        with self.assertRaises(ValueError):
            fiscal_year_end({"fiscalYearEnd": ""})


def issuer_record(ticker, end, filed, **legs):
    from private_credit.analysis import issuer_metrics
    record = {"ticker": ticker, "end": end, "filed": filed, "accession": f"{ticker}-{filed}", "amended_filing": False,
              "rejected": False, "guards": {"balance_sheet": "passes", "fair_value": "passes", "pik_bounds": "passes"},
              "total_assets_usd": 1500, "investment_cost_usd": 1000, "investment_fair_value_usd": 980, "debt_usd": 500,
              "net_assets_usd": 1000, "unrealized_gain_loss_usd": -10, "realized_gain_loss_usd": None,
              "prior_quarter_cost_usd": 1000, "total_investment_income_usd": 100, "pik_income_usd": None, **legs}
    record["metrics"] = issuer_metrics(record)
    record["average_cost_usd"] = record["metrics"]["average_cost_usd"]
    return record


class AnalysisTests(unittest.TestCase):
    def test_aggregate_ratio_of_sums_and_equal_weight_dispersion(self):
        rows = [issuer_record("A", "2026-09-30", "2026-11-10", investment_cost_usd=3000, investment_fair_value_usd=2940,
                              total_investment_income_usd=300, pik_income_usd=30, realized_gain_loss_usd=-5),
                issuer_record("B", "2026-09-30", "2026-11-10"),
                issuer_record("C", "2026-09-30", "2026-11-20", investment_fair_value_usd=950, total_investment_income_usd=100,
                              pik_income_usd=20, realized_gain_loss_usd=5)]
        result = aggregate(rows, "private_credit_bdc_fv_to_cost")
        self.assertAlmostEqual(result["aggregate_pct"], 100 * 4870 / 5000)
        self.assertAlmostEqual(result["equal_weight"]["mean"], (98 + 98 + 95) / 3)
        self.assertAlmostEqual(result["equal_weight"]["mean"], 97.0)
        self.assertEqual(result["available_on"], "2026-11-20")
        result = aggregate(rows, "private_credit_bdc_pik_share")
        self.assertAlmostEqual(result["aggregate_pct"], 12.5)
        self.assertEqual(result["equal_weight"]["n"], 2)
        result = aggregate(rows, "private_credit_bdc_unrealized_depreciation_rate")
        # B lacks a realized leg, so the headline uses the matched issuers A and C only.
        self.assertEqual(result["issuers"], {"A": .75, "C": .5})
        self.assertAlmostEqual(result["aggregate_net_markdown_pct"], 100 * 20 / 3000)
        self.assertAlmostEqual(result["aggregate_unrealized_markdown_pct"], 100 * 20 / 3000)
        self.assertAlmostEqual(result["aggregate_realized_loss_pct"], 0.0)
        self.assertAlmostEqual(result["unrealized_only"]["equal_weight"]["n"], 3)

    def test_earliest_complete_vintage_wins_per_indicator_and_as_of(self):
        early = [issuer_record(t, "2026-09-30", "2026-11-0" + str(i + 1), total_investment_income_usd=100, pik_income_usd=None)
                 for i, t in enumerate("ABCDE")]
        late = [dict(issuer_record(t, "2026-09-30", "2026-11-20", total_investment_income_usd=100, pik_income_usd=15))
                for t in "ABCD"]
        rows = early + late
        series = basket_series(rows, "2026-12-31")
        block = series[-1]["private_credit_bdc_pik_share"]
        self.assertEqual((block["available_on"], block["equal_weight"]["n"]), ("2026-11-20", 4))
        self.assertEqual(series[-1]["private_credit_bdc_fv_to_cost"]["available_on"], "2026-11-05")
        self.assertEqual(basket_series(rows, "2026-11-10")[-1]["private_credit_bdc_pik_share"]["aggregate_pct"], None)

    def test_frozen_snapshot_reconstructs_staggered_constituents(self):
        snapshot, _ = load_snapshot()
        self.assertEqual(snapshot["schema_version"], 2)
        self.assertTrue(all(record["filed"] <= snapshot["as_of"] for record in snapshot["records"]))
        partial = basket_as_of(snapshot, "2026-11-08")[-1]
        block = partial["private_credit_bdc_fv_to_cost"]
        self.assertEqual(partial["quarter"], "2026-Q3")
        self.assertEqual(block["equal_weight"]["n"], 7)
        self.assertNotIn("GBDC", block["issuers"])
        self.assertAlmostEqual(block["aggregate_pct"], 98.84, places=2)
        complete = basket_as_of(snapshot, "2026-11-17")[-1]["private_credit_bdc_fv_to_cost"]
        self.assertEqual((complete["equal_weight"]["n"], complete["complete_basket"]), (8, True))
        self.assertEqual(expand(snapshot["records"])[0]["ticker"], snapshot["records"][0]["ticker"])

    def test_invalid_ratio_or_missing_guard_excludes_constituent(self):
        rows = [issuer_record(t, "2026-09-30", "2026-11-10") for t in "ABCD"]
        zero_nav = issuer_record("E", "2026-09-30", "2026-11-10", net_assets_usd=0)
        no_guard = issuer_record("F", "2026-09-30", "2026-11-10", total_assets_usd=None)
        no_guard["guards"] = {"balance_sheet": "missing", "fair_value": "missing", "pik_bounds": "missing"}
        rows += [zero_nav, no_guard]
        block = aggregate(rows, "private_credit_bdc_debt_to_nav")
        self.assertEqual(sorted(block["issuers"]), ["A", "B", "C", "D"])
        self.assertEqual(block["equal_weight"]["n"], 4)
        self.assertAlmostEqual(block["aggregate_pct"], 50.0)
        # Fair value to cost needs the balance-sheet guard too, but not a positive net-asset value.
        block = aggregate(rows, "private_credit_bdc_fv_to_cost")
        self.assertEqual(sorted(block["issuers"]), ["A", "B", "C", "D", "E"])

    def test_markdown_observation_keeps_separate_legs(self):
        rows = [issuer_record(t, "2026-09-30", "2026-11-10", realized_gain_loss_usd=-2, unrealized_gain_loss_usd=-8) for t in "ABCD"]
        observation = observations(basket_series(rows, "2026-12-31"))["private_credit_bdc_unrealized_depreciation_rate"][-1]
        self.assertAlmostEqual(observation["unrealized_rate"], .8)
        self.assertAlmostEqual(observation["realized_rate"], .2)
        self.assertAlmostEqual(observation["value"], 1.0)
        self.assertEqual(observation["n_issuers"], 4)
        self.assertTrue(observation["sufficient_coverage"])


class EdgarTests(unittest.TestCase):
    def test_rate_limiter_spaces_requests(self):
        clock = {"now": 0.0}
        slept = []

        def sleep(seconds):
            slept.append(seconds)
            clock["now"] += seconds

        limiter = RateLimiter(clock=lambda: clock["now"], sleep=sleep, interval=.3)
        for _ in range(6):
            limiter.wait()
            clock["now"] += .05
        self.assertEqual(limiter.requests, 6)
        self.assertTrue(all(abs(pause - .25) < 1e-9 for pause in slept[1:]))
        self.assertLessEqual(1 / .3, 5)

    def test_retry_and_non_retryable_status(self):
        limiter = RateLimiter(clock=lambda: 0.0, sleep=lambda s: None)
        connection = mock.MagicMock()
        response = mock.MagicMock(status=404)
        response.read.return_value = b"{}"
        connection.getresponse.return_value = response
        with mock.patch.object(edgar.http.client, "HTTPSConnection", return_value=connection), mock.patch.object(edgar.time, "sleep") as pause:
            with self.assertRaisesRegex(OSError, "HTTP 404"):
                edgar._get("/missing", limiter)
            pause.assert_not_called()
        response.status = 503
        with mock.patch.object(edgar.http.client, "HTTPSConnection", return_value=connection), \
                mock.patch.object(edgar.time, "sleep") as pause, mock.patch.object(edgar, "ATTEMPTS", 3):
            with self.assertRaisesRegex(OSError, "HTTP 503"):
                edgar._get("/busy", limiter)
            self.assertEqual(pause.call_count, 2)
        self.assertEqual(edgar._validate(b'{"cik": "0001287032"}', 1287032)["cik"], "0001287032")
        self.assertEqual(edgar._validate(b'{"cik": 1287032}', 1287032)["cik"], 1287032)
        with self.assertRaises(ValueError):
            edgar._validate(b'{"cik": 1287750}', 1287032)
        self.assertLessEqual(1 / edgar.MIN_INTERVAL_SECONDS, 5)


class ChartAndIsolationTests(unittest.TestCase):
    def snapshot(self):
        rows = [{"date": f"{year}-{md}", "quarter": f"{year}-Q{q}", "filed": f"{year}-{md}", "value": value,
                 "equal_weight_mean": value + 1, "equal_weight_median": value + 1, "issuer_min": value - 6,
                 "issuer_max": value + 12, "equal_weight_dispersion": 4., "n_issuers": 8, "issuers": {}, "complete_basket": True,
                 "sufficient_coverage": True}
                for year, md, q, value in ((2021, "12-31", 4, 101.2), (2022, "09-30", 3, 99.0), (2023, "03-31", 1, 98.8),
                                           (2024, "06-30", 2, 100.4), (2025, "12-31", 4, 100.2), (2026, "09-30", 3, 98.7))]
        return {"as_of": "2026-12-21", "filing_lag_days": {"10-Q": {"min": 24, "median": 37, "max": 43}, "10-K": {"min": 35, "median": 52, "max": 70}},
                "indicators": {"private_credit_bdc_fv_to_cost": rows,
                               "private_credit_bdc_pik_share": [dict(row, value=row["value"] - 86, issuer_min=row["value"] - 90,
                                                                     issuer_max=row["value"] - 80) for row in rows]}}

    def test_chart_has_no_clipping_or_overlapping_text_and_starts_with_coverage(self):
        fig = build_figure(self.snapshot())
        findings = inspect(fig)
        self.assertEqual(findings, {"clipped": [], "overlaps": [], "outside": []})
        for ax in fig.axes:
            low, high = ax.get_ylim()
            self.assertEqual(mdates.num2date(ax.get_xlim()[0]).date(), date(2021, 10, 1))
            for line in ax.get_lines():
                if line.get_transform() is ax.transData:
                    self.assertTrue(all(low < y < high for y in line.get_ydata() if y == y))

    # SHA-256 digests, never plaintext, of vendor names, mail domains and local paths that must
    # not appear anywhere in the worktree. Tokens are hashed lowercase after splitting on
    # punctuation, so both whole paths and their pieces are covered.
    FORBIDDEN = {
        "bb880b5de83195f76650615b5331a9ae2c94f7f8e1dc0d05e2f6ee48292030ad", "076eb97e10eefb6e7469959a278dd3f1979cdae0e3da9c982cf2c89e49d946fa",
        "cb4f9267fb864dbd6162123b2a658e82eb0ca1609a163ffa250b05fdf269365f", "3e135931def5eec3aed6b61a4ec299b128b2b82b5076ee945d03d4abd7ea2b03",
        "f54ca2c39469937ca1c8a8993eb05c074bc8a50ca07e3e0b5138eaaf1c9a59b1", "db8fd859fb1b398b26890091366163f513657be90238f5458e9499770692c168",
        "8b2d0f21ba710a74ff25597283e33840552233f267670059bdd1fcbf4fd1eb40", "22484c375ae1e0605305fdcafb40ba177b9410f7d3501fe12232fa9d52ba2975",
        "55d27184dbbc8f532b869a0a5ba495d89ea91e829cb1c28568c491f2bfeea486", "77f3e4bca5e8a0be07cf5ad6c4d2f4bff369c458965e6767f59d4a5aa7edfe7c",
        "c1adff28035f67f7337edf46a392df14645e9a3e7774d15027729ac82c5c6be1", "f2105a9402cdba00b20994a2fc88d44aea2a3f8b82e630447f7c3d6c98692075",
        "d9440e97ae58a143baf5b4fee0a1cfc388ec3c7097b43f8f658a88d2f02126b7", "dc5c34fc587aa0b1b2d15ce7805e6afb3ca37fb00df9249b4dc92cb32402a2f2",
        "85a7ba2ce061d4a839cf504b544e0d7163ed61d6bbc3910bd121f0f744177f42", "8d999df9876a45c8af9c3fd265806ce4d38f02dec1bf170b710da15be9d6663e",
        "23dee17252be011cdcc75f1897fb5212462073c4c94446ae8cf07bcb77a4307f", "8288faf63dd2052a7a74e8c4e8d84d88afc1ad0223c223a3fee7894b4dfab27c",
        "7d037f3db2767377543684283ed75e260dd04b46b9d65b8add67f8572a644f5e", "6993135a046fe0306f010f7722a8da96e63f1fde090e5241610ccf4aa22dc847",
        "d058cd34e05fa1d09df54d1f9b0dc70b11c1a4826ad6b7b9ee66abb045c9bf6c", "649276bd9e2e6b8c32e781adf859596fd1b9d0aa914ae7240b9e526a4d81227a",
        "eadf9e44b824fcc1532fd86ade5f96c300ed166e5bf6599e132c623d58f23602",
    }
    CJK = re.compile(r"[\u3000-\u303f\u3400-\u4dbf\u4e00-\u9fff\uff00-\uffef\u2e80-\u2fdf]")
    BINARY_SUFFIXES = {".png", ".jpg", ".jpeg", ".ico", ".woff", ".woff2", ".ttf", ".pdf"}

    def test_repository_text_is_english_only(self):
        branch = subprocess.run(["git", "branch", "--show-current"], capture_output=True, text=True, cwd=ROOT, check=True).stdout.strip()
        self.assertRegex(branch, r"^[A-Za-z0-9._/-]+$")
        listed = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"], capture_output=True, cwd=ROOT, check=True).stdout
        files = [ROOT / name.decode("utf-8") for name in listed.split(b"\0") if name]
        # Gitignored helper scripts under local/ are scanned too; only the raw SEC cache payloads
        # (Company Facts and Submissions JSON, rendered EDGAR reports) are left out.
        files += [path for path in (ROOT / "private_credit" / "local").rglob("*")
                  if path.is_file() and path.suffix in {".py", ".sh", ".ps1", ".md", ".txt"}]
        self.assertGreater(len(files), 20)
        cjk_files, token_files = [], []
        for path in files:
            if path.suffix.lower() in self.BINARY_SUFFIXES or not path.is_file():
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            if self.CJK.search(text):
                cjk_files.append(path.relative_to(ROOT).as_posix())
            for token in re.findall(r"[A-Za-z0-9_./\\:-]+", text):
                pieces = {token} | set(re.split(r"[./\\:_-]", token))
                if any(hashlib.sha256(piece.lower().encode()).hexdigest() in self.FORBIDDEN for piece in pieces if piece):
                    token_files.append(path.relative_to(ROOT).as_posix())
        self.assertEqual(cjk_files, [])
        self.assertEqual(token_files, [])


if __name__ == "__main__":
    unittest.main()
