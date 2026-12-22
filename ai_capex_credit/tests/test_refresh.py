from datetime import date
import json
import tempfile
from pathlib import Path
import unittest

from ai_capex_credit.analysis import benchmark_overlap, chip_calendar, cloud_groups, event_study
from ai_capex_credit.filings import CAPEX, OCF, OPERATING_LEASE, CompanyFacts
from ai_capex_credit.leases import OBLIGATION, uncommenced_bucket
from ai_capex_credit.options import black_scholes, chain_snapshot, implied_vol, interpolate
from ai_capex_credit.refresh import HERE, validate_specs
from ai_capex_credit.sources import CHIPS, credit_rows


def fact(start, end, filed, fp, form, val, accession):
    return dict(start=start, end=end, filed=filed, fp=fp, form=form, val=val, accn=accession)


def cash_payload():
    return {"facts": {"us-gaap": {
        tag: {"units": {"USD": [
            fact("2024-01-01", "2024-12-31", "2025-02-03", "FY", "10-K", scale * 100, "fy24"),
            fact("2025-01-01", "2025-03-31", "2025-04-29", "Q1", "10-Q", scale * 20, "q1"),
            fact("2025-01-01", "2025-06-30", "2025-07-28", "Q2", "10-Q", scale * 50, "q2"),
            fact("2025-01-01", "2025-09-30", "2025-10-27", "Q3", "10-Q", scale * 80, "q3"),
            fact("2025-01-01", "2025-12-31", "2026-02-03", "FY", "10-K", scale * 140, "fy25"),
            fact("2025-01-01", "2025-09-30", "2026-10-26", "Q3", "10-Q", scale * 114, "q3-later"),
        ]}}
        for tag, scale in [(OCF[0], 3), (CAPEX[0], 2)]
    }}}


class FilingTests(unittest.TestCase):
    def test_ytd_to_quarter_and_q4(self):
        records = CompanyFacts(cash_payload(), date(2026, 2, 3)).quarters("cloud")
        quarterly = {r["end"]: r for r in records}
        self.assertEqual(quarterly["2025-06-30"]["ocf_usd"], 90)
        self.assertEqual(quarterly["2025-06-30"]["capex_usd"], 60)
        self.assertEqual(quarterly["2025-06-30"]["fcf_usd"], 30)
        self.assertEqual(quarterly["2025-12-31"]["ocf_usd"], 180)
        self.assertEqual(quarterly["2025-12-31"]["capex_usd"], 120)

    def test_file_date_and_vintage(self):
        before = CompanyFacts(cash_payload(), date(2025, 7, 27)).quarters("cloud")
        self.assertNotIn("2025-06-30", {r["end"] for r in before})
        original = CompanyFacts(cash_payload(), date(2026, 10, 27)).quarters("cloud")
        self.assertEqual({r["end"]: r for r in original}["2025-12-31"]["ocf_usd"], 180)

    def test_same_day_amendment_cannot_leak_into_original_report(self):
        for original, expected_fcf in ((1, 20), (2, 30), (4, 60)):
            with self.subTest(fiscal_quarter=original):
                payload = cash_payload()
                gaap = payload["facts"]["us-gaap"]
                cash = gaap[OCF[0]]["units"]["USD"]
                report = cash[original]
                amendment = dict(report, form=report["form"] + "/A", val=report["val"] + 100, accn="z-amended")
                cash.append(amendment)
                if original > 1:
                    # This earlier leg was amended before the selected original report was filed.
                    cash.append(dict(cash[original - 1], form="10-Q/A", val=1, filed=report["filed"], accn="z-prior"))
                gaap[OPERATING_LEASE] = {"units": {"USD": [
                    dict(report, start=None, val=100), dict(amendment, start=None, val=180),
                ]}}
                gaap[OPERATING_LEASE + "Current"] = {"units": {"USD": [dict(amendment, start=None, val=80)]}}
                records = CompanyFacts(payload, date.fromisoformat(report["filed"])).quarters("cloud")
                row = {record["end"]: record for record in records}[report["end"]]
                self.assertEqual((row["accession"], row["fcf_usd"], row["operating_lease_usd"]),
                                 (report["accn"], expected_fcf, 100))
                del gaap[OPERATING_LEASE]["units"]["USD"][0]
                records = CompanyFacts(payload, date.fromisoformat(report["filed"])).quarters("cloud")
                self.assertIsNone({record["end"]: record for record in records}[report["end"]]["operating_lease_usd"])

    def test_does_not_subtract_comparative_from_wrong_year(self):
        payload = cash_payload()
        raw = payload["facts"]["us-gaap"][CAPEX[0]]["units"]["USD"]
        raw[3] = fact("2024-01-01", "2024-09-30", "2025-10-27", "Q3", "10-Q", 123, "q3")
        records = CompanyFacts(payload, date(2026, 2, 3)).quarters("cloud")
        self.assertIsNone({r["end"]: r for r in records}["2025-12-31"]["capex_usd"])

    def test_incomplete_big5_never_shows_total(self):
        issuer = {"end": "2026-09-30", "filed": "2026-10-29", "ocf_usd": 100, "capex_usd": 88, "fcf_usd": 12}
        rows = cloud_groups({ticker: [issuer] for ticker in ("MSFT", "GOOGL", "META", "AMZN")} | {"ORCL": []})
        self.assertNotIn("big5", rows["2026-Q3"])
        self.assertEqual(rows["2026-Q3"]["big4"]["fcf_usd"], 48)


class OptionTests(unittest.TestCase):
    def test_recovers_known_put_and_call_vols_and_rejects_bad_quote(self):
        for side in ("put", "call"):
            args = 110, 93, .55, .034, .012
            price = black_scholes(side, *args, .378)
            self.assertAlmostEqual(implied_vol(side, price, *args), .378, places=9)
            self.assertIsNone(implied_vol(side, 800, *args))
        self.assertIsNone(interpolate({.8: .4, 1.: .3}, .5))
        self.assertIsNone(interpolate({.5: .6, .8: .4}, .65))

    def test_chain_expiry_filter_and_put_skew(self):
        start = date(2026, 12, 21)
        expiry = date(2027, 6, 18)
        years = (expiry - start).days / 365
        vol_by_strike = {50: .56, 65: .49, 80: .42, 100: .34, 120: .31}
        rows = [{"expirygroup": "June 18, 2027"}]
        for strike, vol in vol_by_strike.items():
            values = dict(strike=f"{strike:.2f}", expiryDate="Jun 18")
            for side in ("put", "call"):
                price = black_scholes(side, 100, strike, years, .04, .01, vol)
                values[f"{side[0]}_Bid"] = str(price * .99)
                values[f"{side[0]}_Ask"] = str(price * 1.01)
            rows.append(values)
        payload = {"data": {"table": {"rows": rows}}}
        meta = {"observed_at": "2026-12-21T16:00:00-05:00", "spot": 100, "rate": .04,
                "dividend_yield": .01, "authorization_reference": "test fixture"}
        result = chain_snapshot(payload, meta, start)
        self.assertEqual(result["expiry"], expiry.isoformat())
        self.assertEqual(result["pricing_model"], "European-equivalent Black-Scholes")
        self.assertEqual(result["quote_basis"], "bid_ask_midpoint")
        self.assertAlmostEqual(result["put80_minus_call120_vol_pp"], 11.)
        self.assertAlmostEqual(result["put65_minus_atm_put_vol_pp"], 15.)
        self.assertAlmostEqual(result["put50_minus_atm_put_vol_pp"], 22.)
        with self.assertRaisesRegex(ValueError, "cutoff"):
            chain_snapshot(payload, meta, date(2026, 12, 20))
        with self.assertRaisesRegex(ValueError, "cutoff"):
            chain_snapshot(payload, dict(meta, observed_at="2026-12-21T21:00:00-10:00"), start)
        # A UTC timestamp on the following day still uses the New York day for ACT/365.
        next_utc_day = chain_snapshot(payload, dict(meta, observed_at="2026-12-22T02:00:00+00:00"), start)
        self.assertEqual(result["smile"], next_utc_day["smile"])


class CatalogAndCreditTests(unittest.TestCase):
    def test_catalog(self):
        self.assertEqual(len(validate_specs()), 5)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "ai_credit_divergence.json"
            invalid = json.loads((HERE / "indicators" / path.name).read_text(encoding="utf-8"))
            del invalid["sources"][0]["reuse_notes"]
            path.write_text(json.dumps(invalid), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "reuse_notes"):
                validate_specs(Path(directory))

    def test_only_positive_cds_print_days_and_no_footer(self):
        source = (b"date,cds_5y_bp,cds_prints\n2026-01-01,,3\n2026-01-02,0,1\n2026-01-03,-2,2\n"
                  b"2026-01-04,50,1\n2026-01-05,70,3\n# Source: Observatory\n")
        rows = credit_rows(source, date(2026, 1, 4))
        self.assertEqual(rows, [{"date": "2026-01-04", "bp": 50., "cds_prints_all_tenors": 1}])

    def test_benchmark_units_and_exact_date_alignment(self):
        oas = b"observation_date,BAMLC0A0CM\n2026-01-03,1.10\n2026-01-04,1.25\n2026-01-05,.\n"
        rows = credit_rows(oas, date(2026, 1, 4), "BAMLC0A0CM")
        benchmark = benchmark_overlap({"oracle": [{"date": "2026-01-04", "bp": 64.}]}, {"ig": rows})
        self.assertEqual(benchmark["oracle"]["ig"]["n_shared_dates"], 1)
        self.assertEqual(benchmark["oracle"]["ig"]["median_oas_bp"], 125.)

    def test_microsoft_note_markers_are_both_for_the_combined_commitment(self):
        for member in ("OperatingLeaseMember", "FinanceLeaseMember"):
            self.assertEqual(uncommenced_bucket(789019, "0001193125-26-436133", OBLIGATION, [member]), "combined")
        self.assertIsNone(uncommenced_bucket(789019, "unknown accession", OBLIGATION, ["OperatingLeaseMember"]))


def chip_quarters(margins):
    ends = ("03-31", "06-30", "09-30", "12-31")
    return [{
        "end": f"{2024 + i // 4}-{ends[i % 4]}", "filed": f"{2024 + i // 4}-{ends[i % 4]}",
        "fiscal_quarter": i % 4 + 1, "gross_margin_pct": gm, "revenue_usd": 300,
        "operating_income_usd": 100 + i,
    } for i, gm in enumerate(margins)]


class ChipStudyTests(unittest.TestCase):
    def test_event_study_counts_hits_false_alarms_and_censoring(self):
        rows = chip_quarters((46, 46, 46, 46, 47, 51, 50, 49, 49, 49))
        hit = [dict(row) for row in rows]
        hit[8]["operating_income_usd"] = 99
        study = event_study({"HIT": hit, "MISS": rows, "CEN": rows[:8]})
        self.assertEqual(study["n_confirmed"], 3)
        self.assertEqual(study["counts"], {"hit": 1, "false_alarm": 1, "already_contracting": 0, "censored": 1})
        self.assertEqual(study["hit_rate_pct"], 50.)
        self.assertGreater(study["median_hit_peak_lead_months"], study["median_hit_filing_lead_months"])

    def test_late_peak_filing_preserves_negative_lead(self):
        rows = chip_quarters((46, 46, 46, 46, 47, 51, 48))
        rows[5]["filed"] = "2025-11-07"
        rows[6].update(filed="2025-10-31", operating_income_usd=99)
        study = event_study({"NVDA": rows})
        event, = study["episodes"]
        self.assertEqual(event["decline_filed"], "2025-10-31")
        self.assertEqual(event["confirmation_filed"], "2025-11-07")
        self.assertEqual(event["filing_lead_days"], -7)
        self.assertEqual(event["filing_lead_months"], -.23)
        self.assertAlmostEqual(event["filing_lead_quarters"], -7 / 91.3125, places=4)
        self.assertEqual(study["median_hit_filing_lead_days"], -7)
        self.assertEqual(study["hits_known_after_confirmation"], 0)
        self.assertEqual(study["hits_known_before_confirmation"], 1)

    def test_material_threshold_waits_for_its_own_confirmation(self):
        rows = chip_quarters((46, 46, 46, 46, 47, 51, 49.4, 49, 49, 49))
        rows[6]["filed"] = "2025-11-03"
        rows[7].update(filed="2026-01-30", operating_income_usd=99)
        study = event_study({"NVDA": rows, "AMD": rows[:7]})
        self.assertEqual(study["n_confirmed"], 2)
        self.assertEqual(study["material"]["n_confirmed"], 1)
        self.assertEqual(study["episodes"][0]["filing_lead_days"], 88)
        material, = study["material"]["episodes"]
        self.assertEqual(material["filing_lead_days"], 0)
        rows[6]["filed"] = "2026-02-02"
        material, = event_study({"NVDA": rows})["material"]["episodes"]
        self.assertEqual(material["filing_lead_days"], -3)

    def test_calendar_uses_weighted_margins_complete_cohorts_and_filing_dates(self):
        companies = {}
        for ticker in CHIPS:
            rows = chip_quarters((50, 50, 50, 50, 65, 55, 54, 53))
            for i, row in enumerate(rows):
                revenue = 750 if ticker == "NVDA" else 150
                gross = revenue * row["gross_margin_pct"] / 100 if ticker == "NVDA" else revenue * .4
                row.update(revenue_usd=revenue, gross_profit_usd=gross,
                           operating_income_usd=10 if i in (5, 6) else 20 + i)
            companies[ticker] = rows
        companies["NVDA"][4].update(end="2025-04-27", filed="2025-05-28")
        companies["MU"][5]["filed"] = "2025-07-10"
        companies["MU"].pop()
        calendar = chip_calendar(companies)
        quarters = {row["quarter"]: row for row in calendar["quarters"]}
        peak = quarters["2025 Q1"]
        self.assertEqual((peak["n_issuers"], peak["gross_margin_pct"], peak["filed"]), (6, 52.5, "2025-05-28"))
        self.assertAlmostEqual(peak["operating_margin_pct"], 100 * 144 / 1500)
        self.assertIsNone(quarters["2025 Q4"]["gross_margin_pct"])
        self.assertIsNone(quarters["2025 Q4"]["operating_income_contracting"])
        cycle, = calendar["contractions"]
        self.assertEqual((cycle["start"], cycle["end"], cycle["n_quarters"]), ("2025-06-30", "2025-09-30", 2))
        self.assertEqual(cycle["peak_filing_lead_days"], 43)
        self.assertTrue(cycle["onset_observed"])


if __name__ == "__main__":
    unittest.main()
