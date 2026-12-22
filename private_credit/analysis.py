"""Point-in-time basket aggregation of issuer-quarter vintage records."""

from statistics import mean, median, pstdev

BASKET = ("ARCC", "OBDC", "BXSL", "FSK", "GBDC", "MAIN", "HTGC", "PSEC")
MIN_ISSUERS = 4
# Legs each indicator needs from a vintage record, and the guard that must pass, before it
# enters the basket: a missing leg, a non-positive denominator or a missing guard excludes the
# issuer from both the summed dollar legs and the issuer dictionary.
REQUIREMENTS = {
    "private_credit_bdc_fv_to_cost": ("investment_cost_usd", "investment_fair_value_usd"),
    "private_credit_bdc_pik_share": ("pik_income_usd", "total_investment_income_usd"),
    "private_credit_bdc_unrealized_depreciation_rate": (
        "unrealized_gain_loss_usd", "realized_gain_loss_usd", "average_cost_usd"),
    "private_credit_bdc_debt_to_nav": ("debt_usd", "net_assets_usd"),
}
GUARDS = {
    "private_credit_bdc_fv_to_cost": "balance_sheet",
    "private_credit_bdc_pik_share": "pik_bounds",
    "private_credit_bdc_unrealized_depreciation_rate": "balance_sheet",
    "private_credit_bdc_debt_to_nav": "balance_sheet",
}
METRIC = {
    "private_credit_bdc_fv_to_cost": "fv_to_cost_pct",
    "private_credit_bdc_pik_share": "pik_share_pct",
    "private_credit_bdc_unrealized_depreciation_rate": "net_rate_pct",
    "private_credit_bdc_debt_to_nav": "debt_to_nav_pct",
}
INDICATORS = tuple(REQUIREMENTS)


def qualifies(record, indicator):
    """A constituent counts only with complete legs, a passing guard and a valid ratio."""
    return (all(record.get(key) is not None for key in REQUIREMENTS[indicator])
            and record["guards"].get(GUARDS[indicator]) == "passes"
            and record["metrics"][METRIC[indicator]] is not None)


def calendar_quarter(end):
    year, month = int(end[:4]), int(end[5:7])
    return f"{year}-Q{(month - 1) // 3 + 1}"


def ratio(numerator, denominator, factor=1.0):
    """Return a scaled ratio only when both legs exist and the denominator is strictly positive."""
    if numerator is None or denominator is None or denominator <= 0:
        return None
    return factor * numerator / denominator


def issuer_metrics(record):
    """Per-issuer ratios for one vintage record; None whenever an input is missing or unphysical."""
    cost, prior = record["investment_cost_usd"], record["prior_quarter_cost_usd"]
    average_cost = (cost + prior) / 2 if None not in (cost, prior) and min(cost, prior) > 0 else None
    unrealized, realized = record["unrealized_gain_loss_usd"], record["realized_gain_loss_usd"]
    return {
        "fv_to_cost_pct": ratio(record["investment_fair_value_usd"], cost, 100),
        "pik_share_pct": ratio(record["pik_income_usd"], record["total_investment_income_usd"], 100),
        "debt_to_nav_pct": ratio(record["debt_usd"], record["net_assets_usd"], 100),
        "unrealized_rate_pct": ratio(-unrealized if unrealized is not None else None, average_cost, 100),
        "realized_rate_pct": ratio(-realized if realized is not None else None, average_cost, 100),
        "net_rate_pct": ratio(-(unrealized + realized) if None not in (unrealized, realized) else None, average_cost, 100),
        "average_cost_usd": average_cost,
    }


def _summary(values):
    values = [value for value in values if value is not None]
    if not values:
        return {"n": 0, "mean": None, "median": None, "dispersion": None, "min": None, "max": None}
    return {
        "n": len(values), "mean": mean(values), "median": median(values),
        "dispersion": pstdev(values) if len(values) > 1 else 0.0, "min": min(values), "max": max(values),
    }


def _sum(records, key):
    legs = [record[key] for record in records]
    return sum(legs) if legs and None not in legs else None


def point_in_time(records, as_of):
    """Keep only vintage records whose SEC filing date is on or before the as-of date."""
    return [record for record in records if record["filed"] <= as_of]


def eligible(records, as_of):
    """Non-rejected vintage records filed by the as-of date, earliest filing first."""
    return sorted((record for record in point_in_time(records, as_of) if not record["rejected"]),
                  key=lambda r: (r["filed"], r["amended_filing"], r["accession"]))


def aggregate(group, indicator):
    """Earliest filed vintage per issuer with complete legs, then ratio of sums and cross-section."""
    by_issuer = {}
    for record in group:
        if qualifies(record, indicator):
            by_issuer.setdefault(record["ticker"], record)
    members = list(by_issuer.values())
    key = METRIC[indicator]
    available = {"available_on": max((record["filed"] for record in members), default=None),
                 "issuers": {record["ticker"]: record["metrics"][key] for record in members},
                 "complete_basket": len(members) == len(BASKET)}
    if indicator == "private_credit_bdc_fv_to_cost":
        return {**available, "aggregate_pct": ratio(_sum(members, "investment_fair_value_usd"), _sum(members, "investment_cost_usd"), 100),
                "equal_weight": _summary(record["metrics"][key] for record in members)}
    if indicator == "private_credit_bdc_pik_share":
        return {**available, "aggregate_pct": ratio(_sum(members, "pik_income_usd"), _sum(members, "total_investment_income_usd"), 100),
                "equal_weight": _summary(record["metrics"][key] for record in members)}
    if indicator == "private_credit_bdc_unrealized_depreciation_rate":
        # Headline and issuer values share one definition: net markdown over issuers with matched
        # unrealized and realized legs. Unrealized-only statistics cover a wider issuer set.
        unrealized_only = {}
        for record in group:
            if (record["metrics"]["unrealized_rate_pct"] is not None
                    and record["guards"].get("balance_sheet") == "passes"):
                unrealized_only.setdefault(record["ticker"], record)
        unrealized_only = list(unrealized_only.values())
        cost = _sum(members, "average_cost_usd")
        unrealized, realized = _sum(members, "unrealized_gain_loss_usd"), _sum(members, "realized_gain_loss_usd")
        aggregate_unrealized = ratio(-unrealized if unrealized is not None else None, cost, 100)
        aggregate_realized = ratio(-realized if realized is not None else None, cost, 100)
        return {**available,
                "aggregate_unrealized_markdown_pct": aggregate_unrealized,
                "aggregate_realized_loss_pct": aggregate_realized,
                "aggregate_net_markdown_pct": None if aggregate_unrealized is None or aggregate_realized is None
                else aggregate_unrealized + aggregate_realized,
                "equal_weight": _summary(record["metrics"][key] for record in members),
                "unrealized_only": {
                    "aggregate_pct": ratio(-_sum(unrealized_only, "unrealized_gain_loss_usd") if unrealized_only else None,
                                           _sum(unrealized_only, "average_cost_usd"), 100),
                    "equal_weight": _summary(record["metrics"]["unrealized_rate_pct"] for record in unrealized_only),
                    "issuers": {record["ticker"]: record["metrics"]["unrealized_rate_pct"] for record in unrealized_only},
                }}
    return {**available, "aggregate_pct": ratio(_sum(members, "debt_usd"), _sum(members, "net_assets_usd"), 100),
            "equal_weight": _summary(record["metrics"][key] for record in members)}


def basket_series(records, as_of, min_issuers=MIN_ISSUERS):
    """Rebuild the calendar-quarter basket from the vintage records filed by the as-of date."""
    groups = {}
    for record in eligible(records, as_of):
        groups.setdefault(calendar_quarter(record["end"]), []).append(record)
    series = []
    for quarter in sorted(groups):
        row = {"quarter": quarter, "period_end": max(record["end"] for record in groups[quarter]),
               "issuers": sorted({record["ticker"] for record in groups[quarter]})}
        for indicator in INDICATORS:
            block = aggregate(groups[quarter], indicator)
            block["sufficient_coverage"] = block["equal_weight"]["n"] >= min_issuers
            row[indicator] = block
        series.append(row)
    return series


def observations(series, min_issuers=MIN_ISSUERS):
    """Flatten the basket series into indicator-keyed observations for the snapshot."""
    keys = {
        "private_credit_bdc_fv_to_cost": "aggregate_pct",
        "private_credit_bdc_pik_share": "aggregate_pct",
        "private_credit_bdc_unrealized_depreciation_rate": "aggregate_net_markdown_pct",
        "private_credit_bdc_debt_to_nav": "aggregate_pct",
    }
    result = {}
    for indicator, key in keys.items():
        rows = []
        for row in series:
            block = row[indicator]
            if block[key] is None:
                continue
            observation = {
                "date": row["period_end"], "quarter": row["quarter"], "filed": block["available_on"],
                "value": block[key], "equal_weight_mean": block["equal_weight"]["mean"],
                "equal_weight_median": block["equal_weight"]["median"],
                "issuer_min": block["equal_weight"]["min"], "issuer_max": block["equal_weight"]["max"],
                "equal_weight_dispersion": block["equal_weight"]["dispersion"],
                "n_issuers": block["equal_weight"]["n"], "issuers": block["issuers"],
                "complete_basket": block["complete_basket"], "sufficient_coverage": block["sufficient_coverage"],
            }
            if indicator == "private_credit_bdc_unrealized_depreciation_rate":
                observation.update(
                    unrealized_rate=block["aggregate_unrealized_markdown_pct"],
                    realized_rate=block["aggregate_realized_loss_pct"],
                    unrealized_only_aggregate=block["unrealized_only"]["aggregate_pct"],
                    unrealized_only_issuers=block["unrealized_only"]["issuers"])
            rows.append(observation)
        result[indicator] = rows
    return result
