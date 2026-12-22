"""BDC Company Facts: fiscal calendars, filing vintages and cross-footing guards.

Every issuer quarter exists once per filing that reports it (original, comparative column or
amendment); each record keeps its own SEC `filed` date so point-in-time queries can rebuild the
basket from the constituents that had actually filed. Period structure follows
ai_capex_credit.filings: prior legs must have been filed by the record's filing date and
unamended facts are preferred. Balance-sheet, fair-value and PIK guards run on every record.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
import json
from typing import NamedTuple

from private_credit.edgar import HERE

DAY = timedelta(days=1)
QUARTER_DAYS = range(75, 111)
YTD_DAYS = {1: QUARTER_DAYS, 2: range(160, 211), 3: range(245, 306), 4: range(350, 381)}
FORMS = {"10-K", "10-Q", "10-K/A", "10-Q/A"}
COMPARATIVE_WINDOW_DAYS = 400
DICTIONARY = json.loads((HERE / "tag_dictionary.json").read_text(encoding="utf-8"))
CONCEPTS = {name: tuple(body["tags"]) for name, body in DICTIONARY["concepts"].items()}
ANCHORS = (*CONCEPTS["total_investment_income"], *CONCEPTS["total_assets"], *CONCEPTS["net_assets"])
TAGS = {tag for tags in CONCEPTS.values() for tag in tags}
# The first concept of a family is required; the remaining ones are added when reported.
PIK_FAMILIES = (
    ("pik_combined",),
    ("pik_interest", "pik_dividend"),
)
LEGS = (
    "investment_cost", "investment_fair_value", "tax_basis_cost", "unrealized_appreciation_gross",
    "unrealized_depreciation_gross", "unrealized_net", "total_assets", "total_liabilities",
    "temporary_equity", "debt_carrying", "long_term_debt",
)


@dataclass(frozen=True)
class Report:
    end: date
    filed: date
    quarter: int
    accession: str
    amended: bool = False
    comparative: bool = False


class Fact(NamedTuple):
    filed: date
    accession: str
    value: int
    amended: bool


def fiscal_quarter(end, fiscal_year_end):
    """Fiscal quarter number of a period end given the issuer's fiscal year end as MM-DD."""
    fye_month = int(fiscal_year_end[:2])
    return (end.month - fye_month - 1) % 12 // 3 + 1


def fiscal_year_start(end, fiscal_year_end):
    """First day of the fiscal year that contains the period end (for a month-end fiscal year)."""
    fye_month = int(fiscal_year_end[:2])
    year = end.year if end.month > fye_month or fye_month == 12 else end.year - 1
    return date(year, fye_month % 12 + 1, 1)


def is_annual(form):
    return form.startswith("10-K")


class CompanyFacts:
    def __init__(self, payload, cutoff, fiscal_year_end="12-31"):
        self.fiscal_year_end = fiscal_year_end
        self.facts = defaultdict(list)
        anchors = {}
        gaap = payload["facts"]["us-gaap"]
        for tag in sorted(TAGS):
            for raw in gaap.get(tag, {}).get("units", {}).get("USD", []):
                self._register(tag, raw, cutoff, anchors)
        # Fiscal quarter numbers follow the issuer's fiscal calendar; cumulative durations only
        # confirm the choice, so a lone discrete quarter fact is never read as a fiscal Q1 cue.
        resolved = {}
        for report in anchors.values():
            if report.quarter != 4:
                report = Report(report.end, report.filed, fiscal_quarter(report.end, fiscal_year_end),
                                report.accession, report.amended)
            resolved[report.accession] = report
        anchors = resolved
        self.vintages = defaultdict(list)
        for report in sorted(anchors.values(), key=lambda r: (r.end, r.filed, r.amended, r.accession)):
            self.vintages[report.end].append(report)
        earliest = min(self.vintages, default=None)
        if earliest is not None:
            floor = earliest - timedelta(days=370)
            # Comparative columns add earlier period ends at the filing date that carries them,
            # whether the column restates a balance-sheet total or only an income-statement flow.
            for report in sorted(anchors.values(), key=lambda r: (r.filed, r.accession)):
                ends = sorted({
                    end for (tag, start, end), versions in self.facts.items()
                    if tag in ANCHORS and floor <= end < report.end
                    and (report.end - end).days <= COMPARATIVE_WINDOW_DAYS
                    and any(fact.accession == report.accession for fact in versions)
                })
                for end in ends:
                    self.vintages[end].append(Report(end, report.filed, fiscal_quarter(end, fiscal_year_end),
                                                     report.accession, report.amended, True))
        for end, reports in self.vintages.items():
            self.vintages[end] = sorted(set(reports), key=lambda r: (r.filed, r.amended, r.accession))

    def _register(self, tag, raw, cutoff, anchors):
        form = raw.get("form")
        if form not in FORMS or not raw.get("filed"):
            return
        filed = date.fromisoformat(raw["filed"])
        end = date.fromisoformat(raw["end"])
        if not end <= filed <= cutoff or type(raw.get("val")) is not int:
            return
        start = date.fromisoformat(raw["start"]) if raw.get("start") else None
        amended = form.endswith("/A")
        self.facts[tag, start, end].append(Fact(filed, raw["accn"], raw["val"], amended))
        quarter = {"Q1": 1, "Q2": 2, "Q3": 3, "FY": 4}.get(raw.get("fp"))
        if tag not in ANCHORS or not quarter:
            return
        if is_annual(form) != (quarter == 4):
            return
        # Annual reports and amendments anchor to their fiscal year end however late they are
        # filed; the filing date itself is the point-in-time availability date.
        if not is_annual(form) and (filed - end).days > 110:
            return
        accession = raw["accn"]
        known = anchors.get(accession)
        if known is None or (end, filed, amended) > (known.end, known.filed, known.amended):
            anchors[accession] = Report(end, filed, quarter, accession, amended)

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

    def concept(self, name, start, end, report):
        for tag in CONCEPTS[name]:
            value = self.get(tag, start, end, report)
            if value is not None:
                return value
        return None

    def net_assets(self, report):
        """Total net assets with the Reg S-X credit-sign convention applied only to AssetsNet.

        StockholdersEquity is read as signed: a negative value is genuine insolvency and fails the
        balance-sheet guard. AssetsNet is normalized to its magnitude only when it is a credit
        balance (negative) and reconciles, so a positive or unreconciled value is kept as signed.
        """
        for tag in CONCEPTS["net_assets"]:
            value = self.get(tag, None, report.end, report)
            if value is None:
                continue
            if tag != "AssetsNet" or value >= 0:
                return value
            assets, liabilities = self.concept("total_assets", None, report.end, report), self.concept("total_liabilities", None, report.end, report)
            if None in (assets, liabilities) or assets - liabilities <= 0:
                return value
            return -value if abs(assets + value - liabilities) <= tolerance(assets, liabilities, value) else value
        return None

    def windows(self, report):
        """Return the fiscal start and successive quarter ends, preserving real fiscal calendars.

        Quarter ends come from filed reports when available and otherwise from cumulative or
        discrete facts filed by the record's filing date. The immediately preceding quarter end
        is required so a year-to-date fact is never mistaken for a discrete quarter.
        """
        starts = sorted({
            start for (tag, start, end), versions in self.facts.items()
            if tag in CONCEPTS["total_investment_income"] and start is not None and end == report.end
            and (end - start).days + 1 in YTD_DAYS[report.quarter]
            and any(fact.accession == report.accession for fact in versions)
        })
        if len(starts) > 1:
            return None
        # A filing that reports only discrete quarters still has a fiscal start: the first day
        # of the fiscal year that contains the period end.
        fiscal_start = starts[0] if starts else fiscal_year_start(report.end, self.fiscal_year_end)
        ends = [report.end]
        for quarter in range(report.quarter - 1, 0, -1):
            from_reports = [
                end for end, reports in self.vintages.items() for candidate in reports
                if candidate.filed <= report.filed and candidate.quarter == quarter
                and (ends[-1] - end).days in QUARTER_DAYS
            ]
            from_facts = {
                end for (tag, start, end), versions in self.facts.items()
                if tag in CONCEPTS["total_investment_income"] and any(fact.filed <= report.filed for fact in versions)
                and ((start == fiscal_start and (end - start).days + 1 in YTD_DAYS[quarter])
                     or ((ends[-1] - end).days in QUARTER_DAYS and (end - start).days + 1 in QUARTER_DAYS))
            }
            if len(set(from_reports)) == 1:
                end = from_reports[0]
            elif not from_reports and len(from_facts) == 1:
                end = from_facts.pop()
            elif quarter == report.quarter - 1:
                return None
            else:
                break
            if (end - fiscal_start).days + 1 not in YTD_DAYS[quarter]:
                return None
            ends.append(end)
        ends.reverse()
        return fiscal_start, ends

    def flow(self, name, fiscal_start, ends, report):
        """Derive the discrete quarter flow from direct, year-to-date or prior-quarter facts."""
        end = ends[-1]
        start = ends[-2] + DAY if len(ends) > 1 else fiscal_start
        for tag in CONCEPTS[name]:
            direct = self.get(tag, start, end, report)
            if direct is not None:
                return direct
            ytd = self.get(tag, fiscal_start, end, report)
            if ytd is None:
                continue
            if len(ends) == 1:
                if report.quarter == 1:
                    return ytd
                continue
            prior = self.get(tag, fiscal_start, ends[-2], report)
            if prior is not None:
                return ytd - prior
            starts = [fiscal_start] + [day + DAY for day in ends[:-2]]
            prior_quarters = [self.get(tag, begin, finish, report) for begin, finish in zip(starts, ends[:-1])]
            if all(val is not None for val in prior_quarters):
                return ytd - sum(prior_quarters)
        return None

    def pik(self, fiscal_start, ends, report):
        """Resolve PIK income through the canonical family precedence; never mix families.

        Only income-statement lines count. Legacy note-level elements such as PaidInKindInterest
        and DividendsPaidinkind are excluded because they are not total PIK investment income.
        """
        for family in PIK_FAMILIES:
            parts = [self.flow(name, fiscal_start, ends, report) for name in family]
            if parts[0] is not None:
                return sum(part for part in parts if part is not None), "+".join(
                    name for name, part in zip(family, parts) if part is not None)
        return None, None


def rounding_unit(*values):
    """Smallest power-of-ten scale, up to one million, that every non-zero value is a multiple of."""
    unit = 1
    while unit < 1_000_000 and all(value % (unit * 10) == 0 for value in values if value):
        unit *= 10
    return unit


def tolerance(*values):
    """Twice the reporting rounding unit, which absorbs rounding of up to four summed legs."""
    return 2 * rounding_unit(*values)


def balance_sheet_check(assets, liabilities, temporary_equity, net_assets):
    """Total assets must equal liabilities plus redeemable preferred plus net assets."""
    if None in (assets, liabilities, net_assets):
        return "missing"
    temporary_equity = temporary_equity or 0
    if min(assets, net_assets) <= 0 or liabilities < 0 or temporary_equity < 0:
        return "unphysical"
    gap = assets - liabilities - temporary_equity - net_assets
    return "passes" if abs(gap) <= tolerance(assets, liabilities, temporary_equity, net_assets) else "fails"


def fair_value_check(cost, fair_value, tax_cost, appreciation, depreciation, net):
    """Audit the investment schedule against fair value on one cost basis at a time.

    Returns (status, gaap_gap, tax_gap). Gross legs are magnitudes. The schedule tags describe
    the GAAP schedule only when their cost equals portfolio cost: then cost + appreciation -
    depreciation must equal fair value and the net figure must agree, otherwise the record
    `fails`. On a different cost basis the legs are a tax footnote whose internal consistency is
    reported (`tax_schedule_consistent` or `tax_schedule_inconsistent`) without judging GAAP
    cost or fair value; no gap is computed across bases.
    """
    if cost is None or fair_value is None:
        return "missing", None, None
    if cost <= 0 or fair_value <= 0:
        return "unphysical", None, None
    if None in (tax_cost, appreciation, depreciation):
        return "cost_and_fv_verified_no_schedule", None, None
    appreciation, depreciation = abs(appreciation), abs(depreciation)
    unrealized = appreciation - depreciation
    tol = tolerance(cost, fair_value, tax_cost, appreciation, depreciation, net or 0)
    net_ok = net is None or min(abs(unrealized - net), abs(-unrealized - net)) <= tol
    if abs(tax_cost - cost) > tol:
        return ("tax_schedule_consistent" if net_ok else "tax_schedule_inconsistent"), None, None
    gaap_gap = cost + unrealized - fair_value
    if not net_ok or abs(gaap_gap) > tol:
        return "fails", gaap_gap, gaap_gap
    return "gaap_cross_footed", gaap_gap, gaap_gap


def pik_check(pik, total_income):
    if pik is None or total_income is None:
        return "missing"
    if total_income <= 0:
        return "unphysical"
    return "passes" if 0 <= pik <= total_income else "fails"


def record(index, report):
    """Build one issuer-quarter vintage record with every cross-footing guard applied."""
    windows = index.windows(report)
    flows = {"total_investment_income_usd": None, "pik_income_usd": None, "unrealized_gain_loss_usd": None,
             "realized_gain_loss_usd": None, "fiscal_start": None, "pik_tag_family": None}
    if windows:
        fiscal_start, ends = windows
        pik, family = index.pik(fiscal_start, ends, report)
        flows = {
            "total_investment_income_usd": index.flow("total_investment_income", fiscal_start, ends, report),
            "pik_income_usd": pik, "pik_tag_family": family,
            "unrealized_gain_loss_usd": index.flow("unrealized_gain_loss_flow", fiscal_start, ends, report),
            "realized_gain_loss_usd": index.flow("realized_gain_loss_flow", fiscal_start, ends, report),
            "fiscal_start": fiscal_start.isoformat(),
        }
    instant = {name: index.concept(name, None, report.end, report) for name in LEGS if name != "long_term_debt"}
    instant["long_term_debt"] = index.concept("long_term_debt", None, report.end, report)
    instant["net_assets"] = index.net_assets(report)
    if windows is None and not any(value is not None for value in instant.values()):
        return None
    previous_end = max(
        (end for end in index.vintages if (report.end - end).days in QUARTER_DAYS), default=None)
    prior_cost = index.concept("investment_cost", None, previous_end, report) if previous_end else None
    fair_status, gaap_gap, tax_gap = fair_value_check(
        instant["investment_cost"], instant["investment_fair_value"], instant["tax_basis_cost"],
        instant["unrealized_appreciation_gross"], instant["unrealized_depreciation_gross"], instant["unrealized_net"])
    guards = {
        "balance_sheet": balance_sheet_check(
            instant["total_assets"], instant["total_liabilities"], instant["temporary_equity"], instant["net_assets"]),
        "fair_value": fair_status,
        "pik_bounds": pik_check(flows["pik_income_usd"], flows["total_investment_income_usd"]),
    }
    failed = any(status in {"fails", "unphysical"} for status in guards.values())
    return {
        "end": report.end.isoformat(), "filed": report.filed.isoformat(), "accession": report.accession,
        "fiscal_quarter": report.quarter, "amended_filing": report.amended, "comparative_column": report.comparative,
        "fiscal_start": flows["fiscal_start"], "pik_tag_family": flows["pik_tag_family"],
        "total_investment_income_usd": flows["total_investment_income_usd"],
        "pik_income_usd": flows["pik_income_usd"] if guards["pik_bounds"] == "passes" else None,
        "unrealized_gain_loss_usd": flows["unrealized_gain_loss_usd"],
        "realized_gain_loss_usd": flows["realized_gain_loss_usd"],
        **{f"{name}_usd": value for name, value in instant.items()},
        "debt_usd": instant["debt_carrying"] if instant["debt_carrying"] is not None else instant["long_term_debt"],
        "prior_quarter_cost_usd": prior_cost,
        "net_implied_unrealized_usd": (
            instant["investment_fair_value"] - instant["investment_cost"]
            if None not in (instant["investment_fair_value"], instant["investment_cost"]) else None),
        "fair_value_gaap_gap_usd": gaap_gap, "tax_schedule_gap_usd": tax_gap,
        "guards": guards, "rejected": failed,
    }


def records(index):
    """Every filing vintage of every issuer quarter, earliest filing first."""
    rows = []
    for end, reports in sorted(index.vintages.items()):
        for report in reports:
            row = record(index, report)
            if row is not None:
                rows.append(row)
    return rows


def tag_coverage(payload, cutoff):
    """Observed coverage of every dictionary tag in Company Facts filed on or before the cutoff."""
    gaap = payload["facts"].get("us-gaap", {})
    coverage = {}
    for concept, tags in CONCEPTS.items():
        for tag in tags:
            facts = [
                fact for fact in gaap.get(tag, {}).get("units", {}).get("USD", [])
                if fact.get("form") in FORMS and fact["filed"] <= cutoff.isoformat() and type(fact.get("val")) is int
            ]
            if facts:
                coverage[tag] = {"concept": concept, "facts": len(facts), "first_end": min(f["end"] for f in facts),
                                 "last_end": max(f["end"] for f in facts),
                                 "first_filed": min(f["filed"] for f in facts), "last_filed": max(f["filed"] for f in facts)}
    return coverage
