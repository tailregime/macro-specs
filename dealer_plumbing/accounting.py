
"""Deterministic cross-footing and reconciliation guards for the dealer plumbing catalog."""
from decimal import Decimal

INVESTOR_CLASS_TOLERANCE = Decimal("0.0005")  # USD 500,000 on a billions scale
PD_TOLERANCE = Decimal("2")  # USD 2 million, publisher rounds to whole millions
RECONCILE_ABSOLUTE_TOLERANCE = Decimal(5_000_000)
RECONCILE_RELATIVE_TOLERANCE = Decimal("0.005")  # 0.5 percent of the Fiscal Data total
MAGNITUDE_BOUNDS = {
    "usd_billion": (Decimal(-10_000), Decimal(10_000)),
    "usd_million": (Decimal(-10_000_000), Decimal(10_000_000)),
    "percent": (Decimal(0), Decimal(100)),
    "ratio": (Decimal(0), Decimal(20)),
}


class AccountingError(ValueError):
    """A published table failed its accounting identity."""


# Issues on which the two Treasury publishers disagree beyond tolerance in every release checked.
# Each entry pins the observed difference so a correction by either publisher fails the refresh
# until the entry is removed; anything not listed here fails loudly.
KNOWN_PUBLISHER_DISAGREEMENTS = {
    ("912810TS7", "2023-07-31"): Decimal(-151_023_400),
    ("91282CHP9", "2023-07-31"): Decimal(-140_054_800),
}


def investor_class_crossfoot(issues, expected_classes, tolerance=INVESTOR_CLASS_TOLERANCE):
    """Assert every coupon issue's investor classes sum to its total allotment (100 percent).

    Returns a report with the largest residual and the largest share sum so a reader can see
    how tightly the published table foots.
    """
    if not issues:
        raise AccountingError("No investor class issues to cross-foot")
    seen, worst, worst_share = set(), Decimal(0), Decimal(0)
    for issue in issues:
        key = issue["cusip"], issue["issue_date"]
        if key in seen:
            raise AccountingError(f"Duplicate investor class issue: {key}")
        seen.add(key)
        total = issue["total"]
        if total <= 0:
            raise AccountingError(f"Non-positive total issue amount: {key}")
        classes = issue["classes"]
        if set(classes) != set(expected_classes) or len(classes) != len(expected_classes):
            raise AccountingError(f"Investor class columns incomplete for {key}: {sorted(classes)}")
        if any(value is None or value < 0 for value in classes.values()):
            raise AccountingError(f"Missing or negative investor class amount: {key}")
        residual = total - sum(classes.values(), Decimal(0))
        if abs(residual) > tolerance:
            raise AccountingError(f"Investor class classes do not sum to total issue for {key}: {residual}")
        worst = max(worst, abs(residual))
        worst_share = max(worst_share, sum(classes.values(), Decimal(0)) / total * 100)
    return {
        "issues_checked": len(issues),
        "largest_residual_usd_billion": float(worst),
        "shares_sum_max_percent": float(worst_share),
        "tolerance_usd": float(tolerance * Decimal(10 ** 9)),
    }


def share_percent(amounts, totals):
    """Value-weighted share in percent; raises when the denominator is missing or not positive."""
    if not amounts or len(amounts) != len(totals):
        raise AccountingError("Share numerator and denominator lengths differ")
    denominator = sum(totals, Decimal(0))
    if denominator <= 0:
        raise AccountingError("Share denominator must be positive")
    return sum(amounts, Decimal(0)) / denominator * 100


def pd_coupon_crossfoot(weeks, tolerance=PD_TOLERANCE):
    """Assert each week reports its regime's full bucket set and that the buckets foot to the total.

    ``weeks`` maps as-of dates to a dict with keys ``total``, ``bills``, ``frn``, ``coupons``,
    ``tips`` and ``regime_keys_present`` (USD millions). Every key the FR 2004 regime requires
    must be present, no key from another regime may be present, and
    ``total - bills - frn - coupons - tips`` must be zero.
    """
    if not weeks:
        raise AccountingError("No primary dealer weeks to cross-foot")
    worst = Decimal(0)
    for day, row in weeks.items():
        missing = sorted(set(row["required_keys"]) - set(row["present_keys"]))
        foreign = sorted(set(row["present_keys"]) - set(row["required_keys"]))
        if missing or foreign:
            raise AccountingError(
                f"Primary dealer series set for {day} does not match its FR 2004 regime: "
                f"missing {missing}, unexpected {foreign}"
            )
        residual = row["total"] - row["bills"] - row["frn"] - row["coupons"] - row["tips"]
        if abs(residual) > tolerance:
            raise AccountingError(
                f"Primary dealer coupon cross-foot failed for {day}: residual {residual} USD million"
            )
        worst = max(worst, abs(residual))
    return {"weeks_checked": len(weeks), "largest_residual_usd_million": float(worst)}


def reconcile_investor_class_with_auctions(issues, auctions, absolute=RECONCILE_ABSOLUTE_TOLERANCE,
                                           relative=RECONCILE_RELATIVE_TOLERANCE):
    """Compare investor class totals with Fiscal Data total_accepted for shared issues.

    Both publishers must agree within max(USD 5 million, 0.5 percent of the Fiscal Data total) for
    every shared issue; otherwise the refresh fails loudly. Investor-class issues that Fiscal Data
    has not matched yet are counted, not dropped.
    """
    by_issue = {}
    for row in auctions:
        key = row["cusip"], row["issue_date"]
        if key in by_issue:
            raise AccountingError(f"Duplicate Fiscal Data auction: {key}")
        by_issue[key] = row
    matched, pending, mismatches, compared, known_count = 0, 0, [], 0, 0
    for issue in issues:
        auction = by_issue.get((issue["cusip"], issue["issue_date"]))
        if auction is None or auction["total_accepted"] is None:
            pending += 1
            continue
        compared += 1
        difference = issue["total"] * Decimal(10 ** 9) - auction["total_accepted"]
        tolerance = max(absolute, abs(auction["total_accepted"]) * relative)
        known = KNOWN_PUBLISHER_DISAGREEMENTS.get((issue["cusip"], issue["issue_date"]))
        if known is not None:
            if abs(difference - known) > 1:
                raise AccountingError(f"Known publisher disagreement changed for {(issue['cusip'], issue['issue_date'])}: "
                                      f"{difference} vs {known}; remove it from the allowlist")
            known_count += 1
        if abs(difference) <= tolerance:
            matched += 1
        elif known is None:
            mismatches.append({"cusip": issue["cusip"], "issue_date": issue["issue_date"],
                               "difference_usd": float(difference),
                               "fiscal_data_total_usd": float(auction["total_accepted"])})
    mismatches.sort(key=lambda row: -abs(row["difference_usd"]))
    if mismatches:
        raise AccountingError(
            f"Investor class totals disagree with Fiscal Data for {len(mismatches)} of {compared} "
            f"shared issues beyond max(USD {absolute}, {relative * 100:.2f} percent): {mismatches[:3]}"
        )
    return {
        "compared_issues": compared,
        "matched_issues": matched,
        "known_publisher_disagreements": known_count,
        "investor_class_issues_not_in_fiscal_data": pending,
        "absolute_tolerance_usd": float(absolute),
        "relative_tolerance": float(relative),
        "investor_class_issues": len(issues),
        "fiscal_data_issues_with_results": sum(row["total_accepted"] is not None for row in auctions),
    }


def assert_scaling(values, unit):
    """Every observation must be finite, non-null and inside plausible bounds for its unit."""
    if not values:
        raise AccountingError("No observations to scale-check")
    if unit not in MAGNITUDE_BOUNDS:
        raise AccountingError(f"Unknown unit: {unit}")
    low, high = MAGNITUDE_BOUNDS[unit]
    for value in values:
        if value is None or value != value or value in (float("inf"), float("-inf")):
            raise AccountingError("Observation is null or non-finite")
        if not low <= Decimal(str(value)) <= high or (unit == "ratio" and value <= 0):
            raise AccountingError(f"{unit} observation outside plausible bounds [{low}, {high}]: {value}")
