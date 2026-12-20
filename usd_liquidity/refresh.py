
"""Validate the catalog and publish a local USD liquidity snapshot."""
import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import json
import math
import os
from pathlib import Path
import sys
import tempfile
from urllib.parse import urlsplit
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile
from zoneinfo import ZoneInfo

from jsonschema import Draft202012Validator, FormatChecker

from official_sources import (
    FRED_API, fetch_bytes, read_board_archive, read_dts, read_fred, read_nyfed_rate, read_repo,
)

ROOT = Path(__file__).resolve().parent
SNAPSHOT = ROOT / "local" / "snapshot.json"
SNAPSHOT_VERSION = 2
PRIMARY_HOSTS = {
    "board_ddp": "www.federalreserve.gov",
    "nyfed_rate": "markets.newyorkfed.org",
    "nyfed_repo": "markets.newyorkfed.org",
    "treasury_dts": "api.fiscaldata.treasury.gov",
}
ET = ZoneInfo("America/New_York")
FACTORS = {
    ("usd_million", "usd_billion"): Decimal("0.001"),
    ("usd", "usd_billion"): Decimal("0.000000001"),
    ("usd", "usd_million"): Decimal("0.000001"),
    ("percent", "basis_points"): Decimal("100"),
}
UNIT_DISPLAY_SYMBOLS = {
    "usd": "$",
    "usd_million": "$M",
    "usd_billion": "$B",
    "percent": "%",
    "basis_points": "bps",
}
AXIS_GROUP_UNITS = {
    "balance_sheet_usd_b": "usd_billion",
    "facility_usd_b": "usd_billion",
    "rate_pct": "percent",
    "spread_bps": "basis_points",
}
SOURCE_ERRORS = (RuntimeError, ValueError, KeyError, ArithmeticError, OSError, ParseError, BadZipFile)


def source_key(source):
    primary = source["primary"]
    return primary["provider"], primary["series_id"]


def scale(input_unit, output_unit):
    return Decimal(1) if input_unit == output_unit else FACTORS[input_unit, output_unit]


def series_specs(specs):
    for indicator_id, spec in specs.items():
        yield indicator_id, None, spec
        for variant, config in spec.get("variants", {}).items():
            yield indicator_id, variant, config


def component_formula(spec):
    """Render the calculation from its signed components and output unit."""
    parts = []
    for term in spec["components"]:
        source = term["source"]
        series_id = source["primary"]["series_id"]
        conversion = scale(source["unit"], spec["unit"])
        if conversion < 1:
            series_id += f" / {1 / conversion:.0f}"
        elif conversion > 1:
            series_id += f" * {conversion:.0f}"
        if parts:
            parts.append(" + " if term["sign"] == 1 else " - ")
        elif term["sign"] == -1:
            parts.append("-")
        parts.append(series_id)
    return "".join(parts)


def validate_endpoints(source):
    primary = source["primary"]
    endpoint = urlsplit(primary["endpoint"])
    if endpoint.scheme != "https" or endpoint.netloc != PRIMARY_HOSTS[primary["provider"]]:
        raise ValueError(f"{primary['series_id']}: unexpected primary endpoint host")
    check = source["crosscheck"]
    if check and check["endpoint"] != FRED_API:
        raise ValueError(f"{check['series_id']}: crosscheck endpoint must equal {FRED_API}")


def catalog_sources(specs):
    sources = {}
    for indicator_id, variant, spec in series_specs(specs):
        label = f"{indicator_id}/{variant}" if variant else indicator_id
        if spec["formula"] != component_formula(spec):
            raise ValueError(f"{label}: formula must match the signed components and unit conversions")
        keys = set()
        for term in spec["components"]:
            source = term["source"]
            key = source_key(source)
            if key in keys:
                raise ValueError(f"{label}: duplicate formula component {key[1]}")
            keys.add(key)
            validate_endpoints(source)
            if sources.setdefault(key, source) != source:
                raise ValueError(f"{indicator_id}: inconsistent metadata for {key}")
            check = source["crosscheck"]
            if check:
                scale(source["unit"], check["unit"])
    return sources


def load_schema_validator():
    schema = json.loads((ROOT / "indicator.schema.json").read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema, format_checker=FormatChecker())


def validate_display_hints(specs):
    for indicator_id, variant, spec in series_specs(specs):
        hint = spec.get("display_hint")
        if hint is None:
            continue
        label = f"{indicator_id}/{variant}" if variant else indicator_id
        expected_symbol = UNIT_DISPLAY_SYMBOLS[spec["unit"]]
        if hint["unit_display"]["symbol"] != expected_symbol:
            raise ValueError(
                f"{label}: display_hint unit_display.symbol must be {expected_symbol!r} for unit {spec['unit']}"
            )
        axis_group = hint["suggested_y_axis"]["axis_group"]
        if AXIS_GROUP_UNITS[axis_group] != spec["unit"]:
            raise ValueError(
                f"{label}: display_hint axis_group {axis_group!r} does not match unit {spec['unit']}"
            )
        for line in hint.get("reference_lines", []):
            if not math.isfinite(line["value"]):
                raise ValueError(f"{label}: display_hint reference_lines value must be finite")
        for peer_id in hint["overlay_compatible_with"]:
            if peer_id == indicator_id:
                raise ValueError(f"{label}: display_hint overlay_compatible_with cannot include itself")
            if peer_id not in specs:
                raise ValueError(
                    f"{label}: display_hint overlay_compatible_with references unknown indicator {peer_id!r}"
                )
            if not hint["allow_dual_axis"] and specs[peer_id]["unit"] != spec["unit"]:
                raise ValueError(
                    f"{label}: display_hint single-axis overlay {peer_id!r} must share unit {spec['unit']}"
                )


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
    if not 10 <= len(specs) <= 15:
        raise ValueError("Expected 10 to 15 indicator specifications")
    catalog_sources(specs)
    validate_display_hints(specs)
    return specs


def fetch_group(provider, endpoint, sources, start, end):
    if provider == "board_ddp":
        units = {key[1]: spec["unit"] for key, spec in sources.items()}
        parsed = read_board_archive(fetch_bytes(endpoint), units, start, end)
        return {(provider, series_id): values for series_id, values in parsed.items()}
    key, = sources
    series_id = key[1]
    if provider == "nyfed_repo":
        # Exclude today's ET operations, since some sessions may still be pending.
        last_complete = datetime.now(ET).date() - timedelta(days=1)
        observations = read_repo(endpoint, series_id, start, min(end, last_complete))
    elif provider == "nyfed_rate":
        observations = read_nyfed_rate(endpoint, series_id, start, end)
    else:
        observations = read_dts(endpoint, start, end)
    return {key: observations}


def fetch_catalog(sources, start, end):
    groups = defaultdict(dict)
    for key, source in sources.items():
        primary = source["primary"]
        group = key[0], primary["endpoint"]
        if key[0] != "board_ddp":
            # Repo and reverse repo share a URL but require different queries.
            group += (key[1],)
        groups[group][key] = source

    data, failures = {}, {}
    with ThreadPoolExecutor(max_workers=4) as executor:
        pending = [
            (members, executor.submit(fetch_group, provider, endpoint, members, start, end))
            for (provider, endpoint, *_), members in groups.items()
        ]
        for members, task in pending:
            try:
                data.update(task.result())
            except SOURCE_ERRORS as exc:
                failures.update(dict.fromkeys(members, str(exc)))
    for key, reason in failures.items():
        print(f"Source {key[1]}: {reason}", file=sys.stderr)
    return data, failures


def calculate(spec, raw):
    inputs = [(term, raw[source_key(term["source"])]) for term in spec["components"]]
    dates = set.intersection(*(set(series) for _, series in inputs))
    rows = []
    for day in sorted(dates):
        if spec["alignment"] == "same_wednesday" and day.weekday() != 2:
            continue
        value = sum(
            term["sign"] * scale(term["source"]["unit"], spec["unit"]) * series[day]
            for term, series in inputs
        )
        rows.append({"date": day.isoformat(), "value": float(value)})
    return rows


def crosscheck_fred(sources, raw, start, end):
    api_key = os.environ.get("FRED_API_KEY")
    if not api_key:
        return {"status": "skipped_no_key", "series": {}}
    results = {}
    for key, source in sources.items():
        check = source["crosscheck"]
        if not check or not raw.get(key):
            continue
        series_id = check["series_id"]
        label = f"{key[0]}:{key[1]}"
        try:
            reference = read_fred(series_id, api_key, start, end)
        except SOURCE_ERRORS as exc:
            results[label] = {"series_id": series_id, "status": "request_failed"}
            print(f"FRED comparison {series_id}: {type(exc).__name__}", file=sys.stderr)
            continue
        primary = raw[key]
        shared = sorted(primary.keys() & reference.keys())
        factor = scale(source["unit"], check["unit"])
        mismatches = sum(primary[day] * factor != reference[day] for day in shared)
        results[label] = {
            "series_id": series_id, "status": "compared" if shared else "no_overlap",
            "matched_dates": len(shared), "mismatches": mismatches,
            "latest_common_date": shared[-1].isoformat() if shared else None,
        }
    return {"status": "enabled", "series": results}


def write_snapshot(snapshot):
    SNAPSHOT.parent.mkdir(exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=SNAPSHOT.parent, mode="w", encoding="utf-8", delete=False
    ) as handle:
        temp = Path(handle.name)
        try:
            json.dump(snapshot, handle, allow_nan=False, separators=(",", ":"))
            handle.close()
            temp.replace(SNAPSHOT)
        finally:
            temp.unlink(missing_ok=True)


def refresh(specs, start, end, allow_partial=False):
    sources = catalog_sources(specs)
    raw, failures = fetch_catalog(sources, start, end)
    indicators, variants, unavailable = {}, {}, {}
    for indicator_id, variant, spec in series_specs(specs):
        label = f"{indicator_id}/{variant}" if variant else indicator_id
        missing = [source_key(term["source"])[1] for term in spec["components"]
                   if source_key(term["source"]) in failures]
        if missing:
            unavailable[label] = f"source download failed: {', '.join(missing)}"
            continue
        history = calculate(spec, raw)
        if not history:
            unavailable[label] = "no aligned observations in requested window"
            continue
        data = {"unit": spec["unit"], "latest": history[-1], "history": history}
        if variant:
            variants.setdefault(indicator_id, {})[variant] = data
        else:
            indicators[indicator_id] = data

    if not indicators or (unavailable and not allow_partial):
        raise ValueError(f"No snapshot written. Unavailable indicators: {', '.join(unavailable)}")
    snapshot = {
        "unavailable": unavailable, "schema_version": SNAPSHOT_VERSION,
        "retrieved_at_utc": datetime.now(timezone.utc).isoformat(),
        "start": start.isoformat(), "end": end.isoformat(), "indicators": indicators,
        "variants": variants, "fred_crosscheck": crosscheck_fred(sources, raw, start, end),
    }
    write_snapshot(snapshot)
    return snapshot


def main():
    today = datetime.now(ET).date()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--validate", action="store_true", help="validate specs without network")
    parser.add_argument("--allow-partial", action="store_true", help="write available observations with explicit failures")
    parser.add_argument("--start", type=date.fromisoformat, default=date(2022, 1, 1))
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
        snapshot = refresh(specs, args.start, args.end, args.allow_partial)
        for indicator_id, variant, _ in series_specs(specs):
            label = f"{indicator_id}/{variant}" if variant else indicator_id
            data = (snapshot["variants"].get(indicator_id, {}).get(variant) if variant else
                    snapshot["indicators"].get(indicator_id))
            if data is not None:
                latest = data["latest"]
                print(f"{label}\t{latest['date']}\t{latest['value']}\t{data['unit']}")
        for label, error in snapshot["unavailable"].items():
            print(f"UNAVAILABLE {label}: {error}", file=sys.stderr)
        print(f"{len(snapshot['indicators'])}/{len(specs)} indicators; "
              f"FRED cross-check: {snapshot['fred_crosscheck']['status']}")
        print(SNAPSHOT, flush=True)
        if snapshot["unavailable"]:
            parser.exit(2, "Wrote a partial snapshot.\n")
    except SOURCE_ERRORS as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
