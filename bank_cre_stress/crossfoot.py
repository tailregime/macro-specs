
"""Deterministic cross-footing checks on FDIC Call Report panel rows.

Every check is an accounting identity or a coverage floor that must hold on the
fetched rows before any indicator is computed. Dollar fields are in thousands
of dollars, so tolerances are expressed in thousands as well.
The FDIC RISVIEW ``EQ`` field is the RIAD total equity capital, which can differ
from the balance-sheet plug (ASSET minus LIAB) by small amounts (minority
interest, rounding, filing corrections), and about half a percent of rows break
an identity in a typical quarter. Exact equality on every row is therefore not
achievable; the guard fails when a quarter's failure share for any identity
exceeds ``MAX_FAILED_SHARE`` (or a quarter has no valid rows at all), when a
large bank's balance sheet breaks by more than ``MAX_LARGE_BANK_BALANCE_BREAK``
of assets, or when a quarter reports fewer than ``min_institutions`` rows.
Measured on the 2019-2026 panel, the persistent FDIC equity-definition gaps
never exceed 1.5% of assets for any bank above USD 1 billion, while a corrupted
panel (a 1,000x unit shift, a misaligned column or a wrong filter) breaks
identities on nearly every row. Individual rows that fail an identity are not
silently kept: ``metrics.excluded_families`` bars them from the indicators they
would distort, and the snapshot's coverage block records the counts.
"""
from collections import Counter, defaultdict

# Absolute slack for identity checks, in thousands of USD (1,000 = USD 1 million).
ABS_TOLERANCE_THOUSANDS = 1000
# Relative slack: the largest reporters round several Call Report items, so allow
# 0.01% of the base in addition to the absolute slack.
RELATIVE_TOLERANCE = 0.0001
MIN_INSTITUTIONS_PER_QUARTER = 4000
MAX_FAILED_SHARE = 0.02
MAX_LARGE_BANK_BALANCE_BREAK = 0.02
LARGE_BANK_MIN_ASSETS = 1_000_000
CRE_COMPONENTS = ("LNRECONS", "LNREMULT", "LNRENRES")
NONCURRENT_CRE_COMPONENTS = ("NCRECONS", "NCREMULT", "NCRENRES")
PAST_DUE_CRE_COMPONENTS = ("P9RECONS", "P9REMULT", "P9RENRES")
QUARTER_END_SUFFIXES = ("0331", "0630", "0930", "1231")

CHECKS = (
    "balance_sheet_assets_equal_liabilities_plus_equity",
    "domestic_deposits_within_total_deposits",
    "cre_components_within_gross_loans",
    "cre_components_within_real_estate_loans",
    "nonfarm_nonresidential_equals_owner_occupied_plus_other",
    "owner_occupied_within_nonfarm_nonresidential",
    "past_due_cre_within_noncurrent_cre",
    "noncurrent_cre_within_cre_loans",
    "brokered_within_total_deposits",
    "afs_fair_value_plus_htm_amortized_cost_within_securities",
)
BALANCE_CHECK = CHECKS[0]


class CrossFootError(ValueError):
    """One or more accounting identities failed on the fetched panel."""


def tolerance(base):
    return max(ABS_TOLERANCE_THOUSANDS, abs(base) * RELATIVE_TOLERANCE)


def total(row, fields):
    """Sum Call Report fields; a missing field makes the total unknown (None)."""
    values = [row.get(field) for field in fields]
    return None if any(value is None for value in values) else sum(values)


def _sum(*values):
    return None if any(value is None for value in values) else sum(values)


def within(left, right, base):
    """|left - right| within tolerance; None when any input is unreported."""
    if left is None or right is None or base is None:
        return None
    return abs(left - right) <= tolerance(base)


def at_most(left, right, base):
    if left is None or right is None or base is None:
        return None
    return left <= right + tolerance(base)


def balance_break(row):
    """Balance-sheet break as a share of assets; None when unreported."""
    assets, liab, equity = row.get("ASSET"), row.get("LIAB"), row.get("EQ")
    if assets is None or liab is None or equity is None or assets <= 0:
        return None
    return abs(assets - liab - equity) / assets


def check_row(row):
    """Return {check_name: True/False/None} for one institution-quarter row."""
    cre = total(row, CRE_COMPONENTS)
    return {
        BALANCE_CHECK: within(row.get("ASSET"), _sum(row.get("LIAB"), row.get("EQ")), row.get("ASSET")),
        "domestic_deposits_within_total_deposits": at_most(row.get("DEPDOM"), row.get("DEP"), row.get("DEP")),
        "cre_components_within_gross_loans": at_most(cre, row.get("LNLSGR"), row.get("LNLSGR")),
        "cre_components_within_real_estate_loans": at_most(cre, row.get("LNRE"), row.get("LNRE")),
        "nonfarm_nonresidential_equals_owner_occupied_plus_other": within(
            row.get("LNRENRES"), _sum(row.get("LNRENROW"), row.get("LNRENROT")), row.get("LNRENRES")),
        "owner_occupied_within_nonfarm_nonresidential": at_most(
            row.get("LNRENROW"), row.get("LNRENRES"), row.get("LNRENRES")),
        "past_due_cre_within_noncurrent_cre": at_most(
            total(row, PAST_DUE_CRE_COMPONENTS), total(row, NONCURRENT_CRE_COMPONENTS), cre),
        "noncurrent_cre_within_cre_loans": at_most(total(row, NONCURRENT_CRE_COMPONENTS), cre, cre),
        "brokered_within_total_deposits": at_most(row.get("BRO"), row.get("DEP"), row.get("DEP")),
        "afs_fair_value_plus_htm_amortized_cost_within_securities": at_most(
            _sum(row.get("SCAF"), row.get("SCHA")), row.get("SC"), row.get("SC")),
    }


def quarter_name(repdte):
    repdte = str(repdte)
    if len(repdte) != 8 or not repdte.isdigit() or repdte[4:] not in QUARTER_END_SUFFIXES:
        raise CrossFootError(f"REPDTE {repdte!r} is not a calendar quarter end")
    return repdte


def crossfoot(rows, min_institutions=MIN_INSTITUTIONS_PER_QUARTER):
    """Run every check on every row and return a report.

    ``report["checks"][name]`` holds overall ``passed``, ``failed`` and ``unknown``
    counts, where unknown means a required field was not reported.
    ``report["quarters"]`` counts institutions per report date and the worst
    failure share and largest balance break observed in that quarter.
    """
    if not rows:
        raise CrossFootError("Empty panel")
    checks = {name: Counter() for name in CHECKS}
    quarters = defaultdict(Counter)
    failures, problems = [], []
    for row in rows:
        repdte = quarter_name(row["REPDTE"])
        quarters[repdte]["institutions"] += 1
        break_share = balance_break(row)
        if break_share is not None and break_share > quarters[repdte]["max_balance_break"]:
            quarters[repdte]["max_balance_break"] = break_share
        assets = row.get("ASSET")
        if break_share is not None and assets >= LARGE_BANK_MIN_ASSETS and break_share > MAX_LARGE_BANK_BALANCE_BREAK:
            problems.append(f"{repdte} CERT {row['CERT']} balance sheet breaks by {break_share:.2%} of assets")
        for name, result in check_row(row).items():
            if result is None:
                checks[name]["unknown"] += 1
            elif result:
                checks[name]["passed"] += 1
                quarters[repdte]["passed_" + name] += 1
            else:
                checks[name]["failed"] += 1
                quarters[repdte][name] += 1
                if len(failures) < 25:
                    failures.append({"cert": row["CERT"], "repdte": repdte, "check": name})
    quarter_report = {}
    for repdte in sorted(quarters):
        counts = quarters[repdte]
        overall_share = {name: counts[name] / (counts[name] + counts["passed_" + name])
                         if counts[name] + counts["passed_" + name] else 0 for name in CHECKS}
        worst = max(overall_share, key=overall_share.get)
        quarter_report[repdte] = {
            "institutions": counts["institutions"],
            "max_failed_share": round(overall_share[worst], 6), "max_failed_share_check": worst,
            "max_balance_break": round(counts["max_balance_break"], 6),
            "failed": {name: counts[name] for name in CHECKS if counts[name]},
        }
        if counts["institutions"] < min_institutions:
            problems.append(f"{repdte}: {counts['institutions']} institutions is below {min_institutions}")
        # A quarter whose every row is unknown or failed on the balance sheet has no eligible observation.
        if counts["passed_" + BALANCE_CHECK] == 0:
            problems.append(f"{repdte}: no eligible reported observations (every row unknown or failed)")
        for name, share in overall_share.items():
            if share > MAX_FAILED_SHARE:
                tested = counts[name] + counts["passed_" + name]
                problems.append(f"{repdte} {name}: {counts[name]} of {tested} rows failed ({share:.2%})")
    report = {
        "rows": len(rows),
        "tolerance": {"absolute_thousands_usd": ABS_TOLERANCE_THOUSANDS, "relative": RELATIVE_TOLERANCE,
                      "max_failed_share": MAX_FAILED_SHARE,
                      "max_large_bank_balance_break": MAX_LARGE_BANK_BALANCE_BREAK},
        "checks": {name: {"passed": c["passed"], "failed": c["failed"], "unknown": c["unknown"]}
                   for name, c in checks.items()},
        "quarters": quarter_report,
        "min_institutions_per_quarter": min_institutions,
        "failures": failures,
    }
    if problems:
        raise CrossFootError("Cross-footing failed: " + "; ".join(problems[:10]))
    return report
