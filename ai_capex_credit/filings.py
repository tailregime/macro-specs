"""SEC Company Facts, with fiscal-duration and filing-date checks."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from typing import NamedTuple

DAY = timedelta(days=1)
QUARTER_DAYS = range(75, 111)
YTD_DAYS = {1: QUARTER_DAYS, 2: range(160, 211), 3: range(245, 306), 4: range(350, 381)}
OCF = ("NetCashProvidedByUsedInOperatingActivities",)
CAPEX = ("PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets")
REVENUE = ("RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet", "SalesRevenueGoodsNet")
COST = ("CostOfRevenue", "CostOfGoodsAndServicesSold", "CostOfGoodsSold")
GROSS = ("GrossProfit",)
OP_INCOME = ("OperatingIncomeLoss",)
OPERATING_LEASE = "OperatingLeaseLiability"
FINANCE_LEASE = "FinanceLeaseLiability"
COMMITMENTS = "LesseeOperatingLeaseLiabilityPaymentsDue", "FinanceLeaseLiabilityPaymentsDue"
ANCHORS = (*REVENUE, *OCF, *OP_INCOME, "Assets")
TAGS = {
    *ANCHORS, *CAPEX, *COST, *GROSS, *COMMITMENTS,
    *(stem + part for stem in (OPERATING_LEASE, FINANCE_LEASE) for part in ("", "Current", "Noncurrent")),
}


@dataclass(frozen=True)
class Report:
    end: date
    filed: date
    quarter: int
    accession: str


class Fact(NamedTuple):
    filed: date
    accession: str
    value: int
    amended: bool


class CompanyFacts:
    def __init__(self, payload, cutoff, prior_reports=()):
        self.facts = defaultdict(list)
        anchors = {}
        gaap = payload["facts"]["us-gaap"]
        for tag in sorted(TAGS):
            for raw in gaap.get(tag, {}).get("units", {}).get("USD", []):
                self._register(tag, raw, cutoff, anchors)
        self.own_reports = {}
        for report in sorted(anchors.values(), key=lambda r: (r.filed, r.accession)):
            if report.quarter != 4:
                durations = {
                    (end - start).days + 1 for (tag, start, end), versions in self.facts.items()
                    if tag in OCF and start and end == report.end
                    and any(fact.accession == report.accession for fact in versions)
                }
                for quarter in (1, 2, 3):
                    if durations and max(durations) in YTD_DAYS[quarter]:
                        report = Report(report.end, report.filed, quarter, report.accession)
                        break
            self.own_reports.setdefault(report.end, report)
        self.reports = {**{r.end: r for r in prior_reports}, **self.own_reports}

    def _register(self, tag, raw, cutoff, anchors):
        form = raw.get("form")
        if form not in {"10-K", "10-Q", "10-K/A", "10-Q/A"} or not raw.get("filed"):
            return
        # Company Facts `fy` describes the reporting document, including comparative facts.
        filed = date.fromisoformat(raw["filed"])
        end = date.fromisoformat(raw["end"])
        if not end <= filed <= cutoff or type(raw.get("val")) is not int:
            return
        start = date.fromisoformat(raw["start"]) if raw.get("start") else None
        amended = form.endswith("/A")
        self.facts[tag, start, end].append(Fact(filed, raw["accn"], raw["val"], amended))
        quarter = {"Q1": 1, "Q2": 2, "Q3": 3, "FY": 4}.get(raw.get("fp"))
        if tag not in ANCHORS or (filed - end).days > 110 or not quarter or amended:
            return
        if (form == "10-K") != (quarter == 4):
            return
        accession = raw["accn"]
        if accession not in anchors or end > anchors[accession].end:
            anchors[accession] = Report(end, filed, quarter, accession)

    def get(self, tag, start, end, report):
        candidates = [
            fact for fact in self.facts.get((tag, start, end), ())
            if fact.filed <= report.filed and (end != report.end or fact.accession == report.accession)
        ]
        if not candidates:
            return None
        source = max(candidates, key=lambda fact: (not fact.amended, fact.filed, fact.accession))
        values = {fact.value for fact in candidates if (fact.filed, fact.accession) == (source.filed, source.accession)}
        return source.value if len(values) == 1 else None

    def windows(self, report):
        """Return successive period-ends and the fiscal start, preserving real 52/53-week dates."""
        ends = [report.end]
        for quarter in range(report.quarter - 1, 0, -1):
            matches = [
                end for end, candidate in self.reports.items()
                if candidate.filed <= report.filed and candidate.quarter == quarter
                and (ends[-1] - end).days in QUARTER_DAYS
            ]
            if len(matches) != 1:
                return None
            ends.append(matches[0])
        ends.reverse()
        preceding = [
            end + DAY for end, candidate in self.reports.items()
            if candidate.quarter == 4 and (ends[0] - end).days in QUARTER_DAYS
            and candidate.filed <= report.filed
        ]
        starts = preceding or sorted({
            start for (tag, start, end), versions in self.facts.items()
            if tag in ANCHORS and start is not None and end == report.end
            and (end - start).days + 1 in YTD_DAYS[report.quarter]
            and any(fact.accession == report.accession for fact in versions)
        })
        if len(starts) != 1 or any(
            (end - starts[0]).days + 1 not in YTD_DAYS[i] for i, end in enumerate(ends, 1)
        ):
            return None
        return starts[0], ends

    def flow(self, tags, fiscal_start, ends, report, *, cash=False):
        end = ends[-1]
        start = ends[-2] + DAY if len(ends) > 1 else fiscal_start
        for tag in tags:
            if not cash:
                direct = self.get(tag, start, end, report)
                if direct is not None:
                    return direct
            ytd = self.get(tag, fiscal_start, end, report)
            if ytd is None:
                continue
            if len(ends) == 1:
                return ytd
            prior = self.get(tag, fiscal_start, ends[-2], report)
            if prior is not None:
                return ytd - prior
            if cash:
                continue
            starts = [fiscal_start] + [day + DAY for day in ends[:-2]]
            prior_quarters = [self.get(tag, begin, finish, report) for begin, finish in zip(starts, ends[:-1])]
            if all(val is not None for val in prior_quarters):
                return ytd - sum(prior_quarters)
        return None

    def lease(self, stem, report):
        total = self.get(stem, None, report.end, report)
        if total is not None:
            return total
        current = self.get(stem + "Current", None, report.end, report)
        noncurrent = self.get(stem + "Noncurrent", None, report.end, report)
        return current + noncurrent if current is not None and noncurrent is not None else None

    def cloud(self, report, fiscal_start, ends):
        ocf = self.flow(OCF, fiscal_start, ends, report, cash=True)
        capex = self.flow(CAPEX, fiscal_start, ends, report, cash=True)
        if capex is not None and capex < 0:
            capex = None
        operating = self.lease(OPERATING_LEASE, report)
        finance = self.lease(FINANCE_LEASE, report)
        return {
            "ocf_usd": ocf, "capex_usd": capex,
            "fcf_usd": ocf - capex if None not in (ocf, capex) else None,
            "capex_ocf_pct": 100 * capex / ocf if ocf and ocf > 0 and capex is not None else None,
            "operating_lease_usd": operating, "finance_lease_usd": finance,
            "combined_lease_usd": operating + finance if None not in (operating, finance) else None,
            "undiscounted_operating_payments_usd": self.get(COMMITMENTS[0], None, report.end, report),
            "undiscounted_finance_payments_usd": self.get(COMMITMENTS[1], None, report.end, report),
        }

    def chips(self, report, fiscal_start, ends):
        revenue, gross, cost, income = [
            self.flow(tags, fiscal_start, ends, report) for tags in (REVENUE, GROSS, COST, OP_INCOME)
        ]
        if revenue is None and report.accession == "0001045810-21-000010" and len(ends) == 4:
            # NVIDIA changed its consolidated revenue tag at FY21. Its Q4 release reconciles the two.
            annual = self.get(REVENUE[0], fiscal_start, ends[-1], report)
            nine_months = self.get("Revenues", fiscal_start, ends[-2], report)
            if None not in (annual, nine_months):
                revenue = annual - nine_months
        if gross is None and None not in (revenue, cost):
            gross = revenue - cost
        return {
            "revenue_usd": revenue, "gross_profit_usd": gross, "operating_income_usd": income,
            "gross_margin_pct": 100 * gross / revenue if revenue and revenue > 0 and gross is not None else None,
        }

    def discrete_chips(self, report):
        """Use a unique native quarter context when the earlier fiscal calendar is incomplete."""
        if report.quarter == 4:
            return None
        starts = {
            start for (tag, start, end), versions in self.facts.items()
            if tag in (*REVENUE, *GROSS, *OP_INCOME) and start and end == report.end
            and (end - start).days + 1 in QUARTER_DAYS
            and any(fact.accession == report.accession for fact in versions)
        }
        if len(starts) == 1:
            return self.chips(report, starts.pop(), [report.end])
        return None

    def quarters(self, family):
        extract = self.cloud if family == "cloud" else self.chips
        quarters = []
        for end, report in sorted(self.own_reports.items()):
            windows = self.windows(report)
            data = extract(report, *windows) if windows else None
            if data is None and family == "chips":
                data = self.discrete_chips(report)
            if data is not None:
                quarters.append({
                    "end": end.isoformat(), "filed": report.filed.isoformat(), "accession": report.accession,
                    "fiscal_quarter": report.quarter, **data,
                })
        return quarters
