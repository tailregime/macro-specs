
"""Validate the dealer plumbing catalog, guard its accounting, and publish a local snapshot."""
import argparse
from calendar import monthrange
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
import json
import math
from pathlib import Path
import tempfile
from urllib.parse import urlsplit
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile
from zoneinfo import ZoneInfo

from jsonschema import Draft202012Validator, FormatChecker

from accounting import (
    AccountingError, assert_scaling, investor_class_crossfoot, pd_coupon_crossfoot,
    reconcile_investor_class_with_auctions,
)
from official_sources import (
    BREAK_RANGES, COUPON_BUCKETS, INVESTOR_CLASS_CLASSES, PD_KEYS, PRIMARY_HOSTS, SERIES_BREAKS, TIPS_BUCKETS,
    required_position_keys, read_auctions, read_investor_class, read_pd_survey,
)

ROOT = Path(__file__).resolve().parent
SNAPSHOT = ROOT / "local" / "snapshot.json"
SNAPSHOT_VERSION = 2  # v2 added available_at on every observation
DEFAULT_START = date(2009, 10, 1)
SPEC_IDS = {
    "treasury_auction_dealer_share", "treasury_auction_foreign_share",
    "treasury_auction_investment_fund_share", "treasury_auction_soma_share",
    "treasury_auction_bid_to_cover", "nyfed_pd_net_treasury_coupons", "nyfed_pd_treasury_repo_net",
    "nyfed_pd_treasury_fails",
}
ET = ZoneInfo("America/New_York")
PD_RELEASE_TIME = time(16, 15)
PD_RELEASE_LAG_DAYS = 8  # as of Wednesday, published the following week's Thursday at 4:15 PM ET
INVESTOR_CLASS_AVAILABLE_LAG_DAYS = 25  # month-end to the following month's second twice-monthly release
UNIT_DISPLAY_SYMBOLS = {"usd_billion": "$B", "percent": "%", "ratio": "x", "usd_million": "$M"}
AXIS_GROUP_UNITS = {
    "dealer_position_usd_b": "usd_billion", "auction_percent": "percent", "auction_ratio": "ratio",
}
SCALE = {("usd_million", "usd_billion"): Decimal("0.001"), ("usd", "ratio"): Decimal(1)}
COUPON_KEYS = set(sum(COUPON_BUCKETS.values(), ()))
POSITION_KEYS = {"PDPOSGST-TOT", "PDPOSGS-B", "PDPOSGS-BFRN"} | COUPON_KEYS | set(TIPS_BUCKETS)
SOURCE_ERRORS = (RuntimeError, ValueError, KeyError, ArithmeticError, OSError, ParseError, BadZipFile)


def series_specs(specs):
    for indicator_id, spec in specs.items():
        yield indicator_id, None, spec
        for variant, config in spec.get("variants", {}).items():
            yield indicator_id, variant, config


def convert(input_unit, output_unit):
    return Decimal(1) if input_unit == output_unit else SCALE[input_unit, output_unit]


def effective(target, parent):
    """View a variant as a full spec by inheriting family, unit and denominator from its parent."""
    if "family" in target:
        return target
    inherited = {key: parent[key] for key in ("family", "unit", "denominator") if key in parent}
    return inherited | target


def component_formula(spec):
    """Render the canonical formula from the structured components and unit."""
    parts = []
    for term in spec["components"]:
        source = term["source"]
        series_id = source["primary"]["series_id"]
        if spec["family"] == "treasury_auction":
            rendered = f"sum({series_id})"
        else:
            conversion = convert(source["unit"], spec["unit"])
            if conversion < 1:
                rendered = f"{series_id} / {1 / conversion:.0f}"
            elif conversion > 1:
                rendered = f"{series_id} * {conversion:.0f}"
            else:
                rendered = series_id
        if parts:
            parts.append(" + " if term["sign"] == 1 else " - ")
        elif term["sign"] == -1:
            parts.append("-")
        parts.append(rendered)
    formula = "".join(parts)
    if spec["family"] == "treasury_auction":
        formula += f" / sum({spec['denominator']['primary']['series_id']})"
        if spec["unit"] == "percent":
            formula += " * 100"
    return formula


def validate_endpoints(source, label):
    primary = source["primary"]
    endpoint = urlsplit(primary["endpoint"])
    if endpoint.scheme != "https" or endpoint.netloc != PRIMARY_HOSTS[primary["provider"]]:
        raise ValueError(f"{label}: unexpected primary endpoint host")


def validate_sources(specs):
    keys = set()
    for indicator_id, variant, spec in series_specs(specs):
        spec = effective(spec, specs[indicator_id])
        label = f"{indicator_id}/{variant}" if variant else indicator_id
        if spec["formula"] != component_formula(spec):
            raise ValueError(f"{label}: formula must match the structured components and unit conversions")
        for term in spec["components"]:
            validate_endpoints(term["source"], label)
            if variant:
                continue
            key = term["source"]["primary"]["provider"], term["source"]["primary"]["series_id"]
            if key in keys:
                raise ValueError(f"{label}: duplicate component {key[1]}")
            keys.add(key)
        if spec["family"] == "treasury_auction":
            if "denominator" not in spec:
                raise ValueError(f"{label}: auction indicators require a denominator")
            validate_endpoints(spec["denominator"], label)
        else:
            if "denominator" in spec or (not variant and "series_breaks" not in spec):
                raise ValueError(f"{label}: primary dealer indicators require series_breaks and no denominator")
            for term in spec["components"]:
                convert(term["source"]["unit"], spec["unit"])
    for indicator_id, spec in specs.items():
        if spec["family"] == "nyfed_primary_dealer" and {
            item["name"] for item in spec["series_breaks"]} != set(SERIES_BREAKS):
            raise ValueError(f"{indicator_id}: series_breaks must list {SERIES_BREAKS}")


def validate_display_hints(specs):
    for indicator_id, variant, spec in series_specs(specs):
        hint = spec.get("display_hint")
        if hint is None:
            continue
        label = f"{indicator_id}/{variant}" if variant else indicator_id
        unit = specs[indicator_id]["unit"]
        if hint["unit_display"]["symbol"] != UNIT_DISPLAY_SYMBOLS[unit]:
            raise ValueError(f"{label}: display_hint symbol must be {UNIT_DISPLAY_SYMBOLS[unit]!r}")
        if AXIS_GROUP_UNITS[hint["suggested_y_axis"]["axis_group"]] != unit:
            raise ValueError(f"{label}: display_hint axis_group does not match unit {unit}")
        for line in hint.get("reference_lines", []):
            if not math.isfinite(line["value"]):
                raise ValueError(f"{label}: reference line value must be finite")
        for peer in hint["overlay_compatible_with"]:
            if peer == indicator_id or peer not in specs:
                raise ValueError(f"{label}: overlay_compatible_with references unknown indicator {peer!r}")


def load_schema_validator():
    schema = json.loads((ROOT / "indicator.schema.json").read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema, format_checker=FormatChecker())


def load_specs():
    validator = load_schema_validator()
    specs = {}
    for path in sorted((ROOT / "indicators").glob("*.json")):
        spec = json.loads(path.read_text(encoding="utf-8"))
        errors = list(validator.iter_errors(spec))
        if errors:
            raise ValueError(f"{path.name}: {errors[0].json_path}: {errors[0].message}")
        if path.stem != spec["id"]:
            raise ValueError(f"{path.name}: filename must match indicator ID")
        specs[spec["id"]] = spec
    if set(specs) != SPEC_IDS:
        raise ValueError(f"Expected exactly the Batch 3 indicators: {sorted(SPEC_IDS ^ specs.keys())}")
    validate_sources(specs)
    validate_display_hints(specs)
    return specs


# --- release calendars -----------------------------------------------------------
def pd_release(day):
    """Publication instant of the survey as of Wednesday ``day``: the following week's Thursday 4:15 PM ET."""
    return datetime.combine(day + timedelta(days=PD_RELEASE_LAG_DAYS), PD_RELEASE_TIME, tzinfo=ET)


def pd_released_through(now):
    """Most recent Thursday 4:15 PM ET publication instant at or before ``now``."""
    local = now.astimezone(ET)
    days_back = (local.weekday() - 3) % 7
    release = datetime.combine(local.date() - timedelta(days=days_back), PD_RELEASE_TIME, tzinfo=ET)
    return release if release <= local else release - timedelta(days=7)


def month_available_at(period_end, lag_days=INVESTOR_CLASS_AVAILABLE_LAG_DAYS):
    """Conservative availability date for a month-end aggregate (YYYY-MM-DD)."""
    return (period_end + timedelta(days=lag_days)).isoformat()


def last_weekday(year, month):
    day = date(year, month, monthrange(year, month)[1])
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def complete_months(dated_items, start, end, key="issue_date", release_items=None):
    """Group items by month, keeping only months fully covered by the window and the release.

    A month is complete when the window starts on or before its first day, the window ends on or
    after its last day, and the release already contains a later month or reaches the month's last
    weekday settlement (the final coupon settlement can fall on the 28th, 30th or 31st).
    ``release_items`` is the unwindowed release used for that calendar check, so a window over one
    past month does not confuse "outside my window" with "not yet released".
    """
    if not dated_items:
        return {}
    release = dated_items if release_items is None else release_items
    latest = max(item[key] for item in release)
    latest_by_month = defaultdict(str)
    for item in release:
        latest_by_month[item[key][:7]] = max(latest_by_month[item[key][:7]], item[key])
    months = defaultdict(list)
    for item in dated_items:
        stamp = date.fromisoformat(item[key])
        year, month = stamp.year, stamp.month
        first, last = date(year, month, 1), date(year, month, monthrange(year, month)[1])
        later_month = max(latest_by_month) > item[key][:7]
        settled = date.fromisoformat(latest) >= last_weekday(year, month)
        if first >= start and last <= end and (later_month or settled):
            months[(year, month)].append(item)
    return months


# --- primary dealer weeks ----------------------------------------------------------
def build_pd_weeks(series, now):
    """Assemble one regime-checked record per Wednesday whose release has happened."""
    cutoff = pd_released_through(now)
    weeks = {}
    # Every Wednesday any survey series reports must also carry the total, so a week that the
    # publisher released without PDPOSGST-TOT fails loudly instead of disappearing.
    wednesdays = sorted({day for key in PD_KEYS for day in series.get(key, {})})
    for day in wednesdays:
        if pd_release(day) > cutoff:
            continue
        present = {key for key in POSITION_KEYS if day in series.get(key, {})}
        if "PDPOSGST-TOT" not in present:
            raise AccountingError(f"Primary dealer total PDPOSGST-TOT missing for published week {day}")
        weeks[day] = {
            "as_of": day,
            "available_at": pd_release(day).date().isoformat(),
            "required_keys": set(required_position_keys(day)),
            "present_keys": present,
            "total": series["PDPOSGST-TOT"][day],
            "bills": series.get("PDPOSGS-B", {}).get(day, Decimal(0)),
            "frn": series.get("PDPOSGS-BFRN", {}).get(day, Decimal(0)),
            "coupons": sum((series[key][day] for key in COUPON_KEYS & present), Decimal(0)),
            "tips": sum((series.get(key, {}).get(day, Decimal(0)) for key in TIPS_BUCKETS), Decimal(0)),
            "values": {key: series[key][day] for key in PD_KEYS if day in series.get(key, {})},
        }
    return weeks


def evaluate(spec, values, day):
    """Evaluate a primary dealer spec from its structured components for one week, or None.

    Components are read from the spec itself (signs and unit conversion included). Coupon bucket
    components that belong to another FR 2004 regime are ignored; any other missing leg makes the
    week unavailable for that indicator instead of being zero-filled.
    """
    regime = next(name for name, (_, last, _) in BREAK_RANGES.items() if day <= last)
    regime_buckets = set(COUPON_BUCKETS[regime])
    total, used = Decimal(0), 0
    for term in spec["components"]:
        key = term["source"]["primary"]["series_id"]
        if key in COUPON_KEYS and key not in regime_buckets:
            continue
        if key not in values:
            return None
        total += term["sign"] * convert(term["source"]["unit"], spec["unit"]) * values[key]
        used += 1
    return total if used else None


def block(unit, weeks, points):
    history = [{"date": day.isoformat(), "value": float(value), "available_at": weeks[day]["available_at"]}
               for day, value in sorted(points.items()) if value is not None]
    return {"unit": unit, "latest": history[-1] if history else None, "history": history}


def calculate_dealers(specs, weeks):
    indicators, variants = {}, {}
    for indicator_id, spec in specs.items():
        if spec["family"] != "nyfed_primary_dealer":
            continue
        indicators[indicator_id] = block(spec["unit"], weeks, {
            day: evaluate(spec, week["values"], day) for day, week in weeks.items()})
        for variant, config in spec.get("variants", {}).items():
            variants.setdefault(indicator_id, {})[variant] = block(spec["unit"], weeks, {
                day: evaluate(effective(config, spec), week["values"], day) for day, week in weeks.items()})
    return indicators, variants


# --- Treasury auction months -------------------------------------------------------
def evaluate_auction(spec, rows):
    """Evaluate an auction spec from all of its components divided by its denominator.

    Each component contributes sign times its raw value (class amounts in USD billions, Fiscal
    Data amounts in USD); the denominator is summed the same way, so the ratio is unit-free before
    the percent conversion. Share rows are investor-class issues; ratio rows are Fiscal Data auctions.
    """
    denominator_key = spec["denominator"]["primary"]["series_id"]

    def value_of(row, series_id):
        if series_id == "Total issue":
            return row["total"]
        if series_id in row.get("classes", {}):
            return row["classes"][series_id]
        return row[series_id]

    numerator = sum((term["sign"] * value_of(row, term["source"]["primary"]["series_id"])
                     for term in spec["components"] for row in rows), Decimal(0))
    denominator = sum((value_of(row, denominator_key) for row in rows), Decimal(0))
    if not rows or denominator <= 0:
        raise AccountingError("Share denominator must be positive")
    return numerator / denominator * (100 if spec["unit"] == "percent" else 1)


def calculate_auctions(specs, issues, auctions, start, end, release_issues=None):
    indicators = {}
    seen = set()
    for issue in issues:
        key = issue["cusip"], issue["issue_date"]
        if key in seen:
            raise AccountingError(f"Duplicate investor class issue: {key}")
        seen.add(key)
    issue_months = complete_months(issues, start, end, release_items=release_issues)
    by_issue = {(row["cusip"], row["issue_date"]): row for row in auctions}
    incomplete = []
    for indicator_id, spec in specs.items():
        if spec["family"] != "treasury_auction":
            continue
        if spec["components"][0]["source"]["primary"]["provider"] == "treasury_auctions":
            # The investor-class workbook is the authoritative coupon schedule. A month's ratio is
            # published only when every scheduled coupon issue in that month has Fiscal Data results;
            # otherwise the month is withheld and recorded instead of averaged over a subset.
            months, available = issue_months, 0
        else:
            months, available = issue_months, INVESTOR_CLASS_AVAILABLE_LAG_DAYS
        points = {}
        for (year, month), group in sorted(months.items()):
            period_end = date(year, month, monthrange(year, month)[1])
            if spec["unit"] == "ratio":
                rows = [by_issue[(i["cusip"], i["issue_date"])] for i in group
                        if (i["cusip"], i["issue_date"]) in by_issue]
                ready = [row for row in rows if row["total_tendered"] is not None and row["total_accepted"]]
                if len(ready) != len(group):
                    incomplete.append(f"{year}-{month:02d}")
                    continue
                value = evaluate_auction(spec, ready)
            else:
                value = evaluate_auction(spec, group)
            points[period_end] = value
        weeks = {day: {"available_at": month_available_at(day, available)} for day in points}
        indicators[indicator_id] = block(spec["unit"], weeks, points)
    indicators["treasury_auction_bid_to_cover"]["months_without_full_results"] = sorted(set(incomplete))
    return indicators


def fetch_inputs(specs, start, end):
    auctions_endpoint = specs["treasury_auction_bid_to_cover"]["components"][0]["source"]["primary"]["endpoint"]
    with ThreadPoolExecutor(max_workers=3) as executor:
        pd_task = executor.submit(read_pd_survey, start, end)
        ic_task = executor.submit(read_investor_class, start, end)
        auction_task = executor.submit(read_auctions, auctions_endpoint, start, end)
        series = pd_task.result()
        link, vintage, issues, release_issues = ic_task.result()
        auctions = auction_task.result()
    return series, (link, vintage, issues, release_issues), auctions


def refresh(specs, start, end):
    now = datetime.now(timezone.utc)
    series, (link, vintage, issues, release_issues), auctions = fetch_inputs(specs, start, end)
    weeks = build_pd_weeks(series, now)
    reports = {
        "pd_coupon_crossfoot": pd_coupon_crossfoot(weeks),
        "investor_class_crossfoot": investor_class_crossfoot(issues, expected_classes=INVESTOR_CLASS_CLASSES),
        "investor_class_vs_fiscal_data": reconcile_investor_class_with_auctions(issues, auctions),
    }
    dealers, variants = calculate_dealers(specs, weeks)
    indicators = dealers | calculate_auctions(specs, issues, auctions, start, end, release_issues)
    for indicator_id, spec in specs.items():
        for data in [indicators[indicator_id], *variants.get(indicator_id, {}).values()]:
            if not data["history"]:
                raise AccountingError(f"{indicator_id}: no observations in the requested window")
            assert_scaling([row["value"] for row in data["history"]], spec["unit"])
    snapshot = {
        "schema_version": SNAPSHOT_VERSION,
        "retrieved_at_utc": now.isoformat(),
        "start": start.isoformat(), "end": end.isoformat(),
        "release_rules": {
            "nyfed_pd": f"as of Wednesday, available_at = following Thursday 4:15 PM ET (as-of date + {PD_RELEASE_LAG_DAYS} days)",
            "treasury_investor_class": f"month-end aggregate, available_at = month-end + {INVESTOR_CLASS_AVAILABLE_LAG_DAYS} days (twice-monthly release)",
            "treasury_auctions": "month-end aggregate of results final on each auction day, available_at = month-end",
        },
        "indicators": indicators,
        "variants": variants,
        "sources": {
            "nyfed_pd": {"latest_as_of_date": max(weeks).isoformat(), "form_breaks": list(SERIES_BREAKS)},
            "treasury_investor_class": {
                "workbook": link, "vintage": vintage,
                "latest_issue_date": max(issue["issue_date"] for issue in issues),
                "issues_in_window": len(issues), "issues_in_release": len(release_issues),
            },
            "treasury_auctions": {
                "endpoint": specs["treasury_auction_bid_to_cover"]["components"][0]["source"]["primary"]["endpoint"],
                "issues_with_results": reports["investor_class_vs_fiscal_data"]["fiscal_data_issues_with_results"],
            },
        },
        "checks": reports,
    }
    write_snapshot(snapshot)
    return snapshot


def write_snapshot(snapshot):
    SNAPSHOT.parent.mkdir(exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=SNAPSHOT.parent, mode="w", encoding="utf-8", delete=False) as handle:
        temp = Path(handle.name)
        try:
            json.dump(snapshot, handle, allow_nan=False, separators=(",", ":"))
            handle.close()
            temp.replace(SNAPSHOT)
        finally:
            temp.unlink(missing_ok=True)


def main():
    today = datetime.now(ET).date()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--validate", action="store_true", help="validate specs without network")
    parser.add_argument("--start", type=date.fromisoformat, default=DEFAULT_START)
    parser.add_argument("--end", type=date.fromisoformat, default=today)
    args = parser.parse_args()
    try:
        specs = load_specs()
        if args.validate:
            for indicator_id in specs:
                print(f"PASS {indicator_id}")
            print(f"{len(specs)} specs passed")
            return
        if args.start > args.end or args.end > today:
            raise ValueError("Require start <= end <= current New York date")
        snapshot = refresh(specs, args.start, args.end)
        for indicator_id, variant, _ in series_specs(specs):
            data = (snapshot["variants"].get(indicator_id, {}).get(variant) if variant else
                    snapshot["indicators"].get(indicator_id))
            if data is not None:
                print(f"{indicator_id}{'/' + variant if variant else ''}\t{data['latest']['date']}\t"
                      f"{data['latest']['value']}\tavailable {data['latest']['available_at']}\t{data['unit']}")
        print(json.dumps(snapshot["checks"], indent=2))
        print(SNAPSHOT, flush=True)
    except SOURCE_ERRORS as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
