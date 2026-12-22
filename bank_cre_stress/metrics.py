
"""Compute US banking CRE, securities and funding regime indicators from Call Report rows."""
from collections import defaultdict
from datetime import date, timedelta

from crossfoot import CRE_COMPONENTS, NONCURRENT_CRE_COMPONENTS, check_row

AVAILABLE_AFTER_DAYS = 55
# The Community Bank Leverage Ratio framework took effect in 2020 Q1; qualifying
# institutions stop filing Schedule RC-R Part II and report RBC as 0.
CBLR_EFFECTIVE_REPDTE = "20200331"
# Asset tiers in thousands of USD: USD 1 billion and USD 100 billion.
REGIONAL_MIN_ASSETS = 1_000_000
REGIONAL_MAX_ASSETS = 100_000_000
LARGE_BANK_MIN_ASSETS = 1_000_000
CRE_SUPERVISORY_THRESHOLD_PCT = 300.0
NONCURRENT_FIELDS = ("NCRECONS", "NCREMULT", "NCRENRES")
# Pathological denominators: capital below USD 100 thousand or below 0.5% of assets.
MIN_CAPITAL_THOUSANDS = 100
MIN_CAPITAL_TO_ASSETS = 0.005
# Accounting identities and sanity bounds that must hold for a row to enter each metric family. The balance-sheet
# identity guards the equity-based families; deposit aggregates depend on the deposit identities.
FAMILY_CHECKS = {
    "cre": ("balance_sheet_assets_equal_liabilities_plus_equity", "cre_components_within_gross_loans",
            "cre_components_within_real_estate_loans", "nonfarm_nonresidential_equals_owner_occupied_plus_other",
            "owner_occupied_within_nonfarm_nonresidential", "past_due_cre_within_noncurrent_cre",
            "noncurrent_cre_within_cre_loans"),
    "securities": ("balance_sheet_assets_equal_liabilities_plus_equity",
                   "afs_fair_value_plus_htm_amortized_cost_within_securities"),
    "deposits": ("domestic_deposits_within_total_deposits", "brokered_within_total_deposits"),
}
METHOD_FAMILY = {
    "breach_share_count": "cre", "breach_share_asset_weighted": "cre", "breach_share_equity_basis": "cre",
    "breach_count": "cre", "p90": "cre", "median": "cre",
    "aggregate_noncurrent": "cre", "bank_p90_noncurrent": "cre",
    "p90_unrealized": "securities", "aggregate_unrealized": "securities",
    "aggregate_brokered": "deposits", "bank_p90_brokered": "deposits",
}


def regulatory_capital(row):
    """Total-risk-based-capital-style denominator, honoring CBLR reporters.

    Banks with reported total risk-based capital (RBC > 0) use RBC. Since the
    Community Bank Leverage Ratio framework took effect in 2020 Q1, qualifying
    institutions do not file Schedule RC-R Part II and report RBC as 0 (or leave
    it blank); for them the denominator is Tier 1 capital (RBCT1J) plus the
    allowance for loan and lease losses floored at zero, max(LNATRES, 0). A
    negative RBC is genuine capital insolvency and is never rescued by the
    fallback: it yields None. Capital that is missing, below USD 100 thousand,
    or below 0.5% of total assets also yields None so a stub denominator can
    never produce an astronomical ratio.
    """
    rbc = row.get("RBC")
    capital = None
    if rbc is not None and rbc > 0:
        capital = rbc
    elif (rbc is None or rbc == 0) and str(row["REPDTE"]) >= CBLR_EFFECTIVE_REPDTE \
            and row.get("RBCT1J") is not None and row["RBCT1J"] > 0:
        capital = row["RBCT1J"] + max(row.get("LNATRES") or 0, 0)
    if capital is None or capital < MIN_CAPITAL_THOUSANDS:
        return None
    assets = row.get("ASSET")
    if assets is not None and assets > 0 and capital / assets < MIN_CAPITAL_TO_ASSETS:
        return None
    return capital


def derive(row):
    """Add bank-level CRE, securities and funding measures to one panel row.

    Measures stay ``None`` when a required Call Report field is unreported, a
    denominator is non-positive, or the row fails a sanity bound. Unknown is
    never coerced to zero.
    """
    def _sum(fields):
        values = [row.get(field) for field in fields]
        return None if any(value is None for value in values) else sum(values)

    def _ratio(numerator, denominator):
        if numerator is None or denominator is None or denominator <= 0:
            return None
        return numerator / denominator * 100

    cre_all = _sum(CRE_COMPONENTS)
    owner_occupied = row.get("LNRENROW")
    non_owner_cre = None if cre_all is None or owner_occupied is None else cre_all - owner_occupied
    noncurrent = _sum(NONCURRENT_FIELDS)
    capital = regulatory_capital(row)
    unrealized_loss = None
    if None not in (row.get("SCAA"), row.get("SCAF"), row.get("SCHA"), row.get("SCHF")):
        unrealized_loss = (row["SCAA"] - row["SCAF"]) + (row["SCHA"] - row["SCHF"])
    return row | {
        "assets": row.get("ASSET"),
        "capital": capital,
        "cre_all": cre_all,
        "cre_non_owner": non_owner_cre,
        "cre_to_capital_pct": _ratio(non_owner_cre, capital),
        "cre_to_equity_pct": _ratio(non_owner_cre, row.get("EQ")),
        "noncurrent_cre": noncurrent,
        "noncurrent_cre_pct": _ratio(noncurrent, cre_all),
        "unrealized_securities_loss": unrealized_loss,
        "unrealized_to_equity_pct": _ratio(unrealized_loss, row.get("EQ")),
        "brokered_to_deposits_pct": _ratio(row.get("BRO"), row.get("DEP")),
        "row_checks": check_row(row),
        "row_sane": sanity(row),
    }


def sanity(row):
    """Non-negativity and sign bounds; a False value excludes the row from every family it affects."""
    nonnegative = ("ASSET", "LIAB", "DEP", "DEPDOM", "BRO", "LNLSGR", "LNRE", "SC", "SCAA", "SCAF", "SCHA", "SCHF",
                   "EQ", *CRE_COMPONENTS, "LNRENROW", *NONCURRENT_FIELDS)
    negative = [field for field in nonnegative if row.get(field) is not None and row[field] < 0]
    return {
        "cre": not (set(negative) & {"ASSET", "LIAB", "LNLSGR", "LNRE", "EQ", *CRE_COMPONENTS, "LNRENROW", *NONCURRENT_FIELDS})
        and (row.get("ASSET") or 0) > 0,
        "securities": not (set(negative) & {"ASSET", "LIAB", "EQ", "SC", "SCAA", "SCAF", "SCHA", "SCHF"})
        and (row.get("ASSET") or 0) > 0 and (row.get("EQ") or 0) > 0,
        "deposits": not (set(negative) & {"ASSET", "LIAB", "DEP", "DEPDOM", "BRO"})
        and (row.get("ASSET") or 0) > 0 and (row.get("DEP") or 0) > 0,
    }


def excluded_families(row):
    """Metric families a row is barred from: failed identity or failed sanity bound."""
    barred = set()
    for family, checks in FAMILY_CHECKS.items():
        failed = [name for name in checks if row["row_checks"].get(name) is False]
        if failed or not row["row_sane"][family]:
            barred.add(family)
    return barred


def percentile(values, q):
    """Linear interpolation between order statistics (Hyndman & Fan type 7)."""
    ordered = sorted(values)
    if not ordered:
        return None
    position = (len(ordered) - 1) * q
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    weight = position - lower
    return ordered[lower] * (1 - weight) + ordered[upper] * weight


def total_assets(row):
    """ASSET in thousands of USD for raw or derived rows."""
    return row["assets"] if "assets" in row else row.get("ASSET")


def in_tier(row, minimum, maximum):
    """Tier membership from spec bounds (thousands of USD; maximum None means unbounded)."""
    assets = total_assets(row)
    if assets is None or (minimum and minimum > 0 and assets < minimum):
        return False
    return maximum is None or assets < maximum


def regional(row):
    return in_tier(row, REGIONAL_MIN_ASSETS, REGIONAL_MAX_ASSETS)


def large(row):
    return in_tier(row, LARGE_BANK_MIN_ASSETS, None)


def known(rows, key):
    return [row[key] for row in rows if row.get(key) is not None]


def aggregate(numerator, denominator):
    return numerator / denominator * 100 if numerator is not None and denominator else None


AGGREGATE_KEYS = {
    "noncurrent_cre": ("noncurrent_cre", "cre_all"),
    "unrealized_securities_loss": ("unrealized_securities_loss", "EQ"),
    "brokered": ("BRO", "DEP"),
}
# Column of the per-observation n for each method, so a mutated spec percentile or threshold is honored.
PERCENTILE_METHODS = {"p90", "median", "bank_p90_noncurrent", "p90_unrealized", "bank_p90_brokered"}
RATIO_KEYS = {"breach_share_count": "cre_to_capital_pct", "breach_share_asset_weighted": "cre_to_capital_pct",
              "breach_count": "cre_to_capital_pct", "p90": "cre_to_capital_pct", "median": "cre_to_capital_pct",
              "breach_share_equity_basis": "cre_to_equity_pct", "bank_p90_noncurrent": "noncurrent_cre_pct",
              "p90_unrealized": "unrealized_to_equity_pct", "bank_p90_brokered": "brokered_to_deposits_pct"}


def eligible(rows, method):
    """Rows allowed into a method: not barred from its family by a failed identity or sanity bound."""
    family = METHOD_FAMILY[method]
    return [row for row in rows if family not in row["barred"]]


def breach_share(rows, ratio_key, threshold, weighted_by=None):
    """Share of banks whose ratio exceeds the threshold; optionally asset-weighted.

    The denominator is the count (or total assets) of every eligible bank with a
    defined ratio; asset weighting uses the same set of eligible reporters.
    """
    defined = [row for row in rows if row.get(ratio_key) is not None]
    if not defined:
        return None, 0
    breaches = [row for row in defined if row[ratio_key] > threshold]
    if weighted_by is None:
        return len(breaches) / len(defined) * 100, len(defined)
    weights = known(defined, weighted_by)
    if len(weights) != len(defined) or sum(weights) <= 0:
        return None, len(defined)
    return sum(row[weighted_by] for row in breaches) / sum(weights) * 100, len(defined)


def count_breaches(rows, ratio_key, threshold):
    defined = [row for row in rows if row.get(ratio_key) is not None]
    return sum(row[ratio_key] > threshold for row in defined), len(defined)


def aggregate_ratio(rows, key):
    numerator_field, denominator_field = AGGREGATE_KEYS[key]
    rows = [row for row in rows if row.get(numerator_field) is not None and row.get(denominator_field) is not None]
    return aggregate(sum(row[numerator_field] for row in rows), sum(row[denominator_field] for row in rows)), len(rows)


def tail_ratio(rows, key, q):
    values = known(rows, key)
    return (percentile(values, q), len(values)) if values else (None, 0)


def compute(spec, panel):
    """Return sorted quarterly observations for one spec or variant.

    Threshold, percentile and tier bounds are read from the validated spec. Each
    observation carries the report date, the first date the value could have
    been known (``available_from``), the number ``n`` of institutions that
    contributed, and the number ``excluded`` of institutions barred for a
    failed accounting identity or sanity bound.
    """
    computation = spec["computation"]
    method, q = computation["method"], computation["percentile"]
    threshold = computation["threshold_pct"]
    threshold = CRE_SUPERVISORY_THRESHOLD_PCT if threshold is None else float(threshold)
    q = 0.5 if method == "median" else 0.9 if q is None else float(q)
    minimum = spec["universe"]["min_total_assets_thousands_usd"]
    maximum = spec["universe"]["max_total_assets_thousands_usd"]
    family = METHOD_FAMILY[method]
    history = []
    for repdte, rows in panel.items():
        universe = [row for row in rows if in_tier(row, minimum, maximum)]
        rows = eligible(universe, method)
        if method == "breach_share_count":
            value, n = breach_share(rows, "cre_to_capital_pct", threshold)
        elif method == "breach_share_asset_weighted":
            value, n = breach_share(rows, "cre_to_capital_pct", threshold, "assets")
        elif method == "breach_share_equity_basis":
            value, n = breach_share(rows, "cre_to_equity_pct", threshold)
        elif method == "breach_count":
            value, n = count_breaches(rows, "cre_to_capital_pct", threshold)
        elif method in {"p90", "median"}:
            value, n = tail_ratio(rows, "cre_to_capital_pct", q)
        elif method == "aggregate_noncurrent":
            value, n = aggregate_ratio(rows, "noncurrent_cre")
        elif method == "aggregate_unrealized":
            value, n = aggregate_ratio(rows, "unrealized_securities_loss")
        elif method == "aggregate_brokered":
            value, n = aggregate_ratio(rows, "brokered")
        elif method in {"bank_p90_noncurrent", "p90_unrealized", "bank_p90_brokered"}:
            value, n = tail_ratio(rows, RATIO_KEYS[method], q)
        else:
            raise ValueError(f"Unknown computation method {method!r}")
        if value is None:
            continue
        report = date(int(repdte[:4]), int(repdte[4:6]), int(repdte[6:]))
        history.append({
            "date": report.isoformat(),
            "available_from": (report + timedelta(days=AVAILABLE_AFTER_DAYS)).isoformat(),
            "value": round(value, 4),
            "n": n,
            "excluded": sum(family in row["barred"] for row in universe),
        })
    return history


METHODS = {
    "breach_share_count", "breach_share_asset_weighted", "breach_share_equity_basis", "breach_count", "p90", "median",
    "aggregate_noncurrent", "bank_p90_noncurrent", "p90_unrealized", "aggregate_unrealized", "aggregate_brokered",
    "bank_p90_brokered",
}

# Call Report fields each method reads, used to check spec formulas against components.
CAPITAL_FIELDS = {"RBC", "RBCT1J", "LNATRES", "REPDTE"}
METHOD_FIELDS = {
    "breach_share_count": {"LNRECONS", "LNREMULT", "LNRENRES", "LNRENROW"} | CAPITAL_FIELDS,
    "breach_share_asset_weighted": {"LNRECONS", "LNREMULT", "LNRENRES", "LNRENROW", "ASSET"} | CAPITAL_FIELDS,
    "breach_share_equity_basis": {"LNRECONS", "LNREMULT", "LNRENRES", "LNRENROW", "EQ"},
    "breach_count": {"LNRECONS", "LNREMULT", "LNRENRES", "LNRENROW"} | CAPITAL_FIELDS,
    "p90": {"LNRECONS", "LNREMULT", "LNRENRES", "LNRENROW"} | CAPITAL_FIELDS,
    "median": {"LNRECONS", "LNREMULT", "LNRENRES", "LNRENROW"} | CAPITAL_FIELDS,
    "aggregate_noncurrent": {"NCRECONS", "NCREMULT", "NCRENRES", "LNRECONS", "LNREMULT", "LNRENRES"},
    "bank_p90_noncurrent": {"NCRECONS", "NCREMULT", "NCRENRES", "LNRECONS", "LNREMULT", "LNRENRES"},
    "p90_unrealized": {"SCAA", "SCAF", "SCHA", "SCHF", "EQ"},
    "aggregate_unrealized": {"SCAA", "SCAF", "SCHA", "SCHF", "EQ"},
    "aggregate_brokered": {"BRO", "DEP"},
    "bank_p90_brokered": {"BRO", "DEP"},
}


def universe_fields(universe):
    """Fields the tier filter needs: ASSET whenever the spec bounds a tier."""
    if universe["min_total_assets_thousands_usd"] > 0 or universe["max_total_assets_thousands_usd"] is not None:
        return {"ASSET"}
    return set()


def by_quarter(rows):
    """Group derived rows by report date, keeping one row per institution."""
    panel = defaultdict(list)
    seen = set()
    for row in rows:
        key = row["CERT"], str(row["REPDTE"])
        if key in seen:
            raise ValueError(f"Duplicate institution-quarter row: {key}")
        seen.add(key)
        derived = derive(row)
        derived["barred"] = excluded_families(derived)
        panel[key[1]].append(derived)
    return {repdte: panel[repdte] for repdte in sorted(panel)}


def coverage(panel):
    """Per-quarter institution counts, capital-denominator mix and row exclusions for the snapshot."""
    return {
        repdte: {
            "institutions": len(rows),
            "large_banks": sum(large(row) for row in rows),
            "regional_banks": sum(regional(row) for row in rows),
            "with_cre_ratio": sum(row["cre_to_capital_pct"] is not None for row in rows),
            "regional_with_cre_ratio": sum(regional(row) and row["cre_to_capital_pct"] is not None for row in rows),
            "capital_denominator": {
                "total_risk_based_capital": sum(row.get("RBC") is not None and row["RBC"] > 0 for row in rows),
                "cblr_tier1_plus_allowance": sum(
                    (row.get("RBC") is None or row["RBC"] <= 0) and row["capital"] is not None for row in rows),
                "undefined": sum(row["capital"] is None for row in rows),
            },
            "excluded_failed_rows": {family: sum(family in row["barred"] for row in rows)
                                     for family in FAMILY_CHECKS},
            "active_flag_1": sum(row.get("ACTIVE") == 1 for row in rows),
        }
        for repdte, rows in panel.items()
    }
