
"""Validate the US banking stress catalog and publish a local snapshot from FDIC Call Report panel data."""
import argparse
from datetime import date, datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile

from jsonschema import Draft202012Validator, FormatChecker

from crossfoot import CrossFootError, crossfoot
from fdic_bankfind import (
    FINANCIALS, INSTITUTIONS, PANEL_FIELDS, SOURCE_ERRORS, fetch_capital_supplement, fetch_institutions, fetch_panel,
    merge_capital, quarter_end_containing, quarter_end_on_or_before, validate_schedule,
)
from metrics import AVAILABLE_AFTER_DAYS, METHODS, METHOD_FIELDS, by_quarter, compute, coverage, universe_fields

ROOT = Path(__file__).resolve().parent
LOCAL = ROOT / "local"
# Tests point the server at a fixture snapshot through BANK_CRE_SNAPSHOT.
SNAPSHOT = Path(os.environ.get("BANK_CRE_SNAPSHOT") or LOCAL / "snapshot.json")
PANEL_CACHE = LOCAL / "panel.json"
SNAPSHOT_VERSION = 2
FDIC_HOST = "api.fdic.gov"
VINTAGE_MODE = "publication_lag_gated_revised_panel"
VINTAGE_NOTE = ("as_of enforces the +55 calendar day Call Report bulk publication lag (available_from = "
                "quarter_end + 55 days) over the FDIC revised RISVIEW panel captured on snapshot_captured_at; it does "
                "not reconstruct unrevised initial-filing vintages, so values may include FDIC corrections.")
UNIT_DISPLAY_SYMBOLS = {"percent": "%", "count": "banks"}
AXIS_GROUP_UNITS = {"ratio_pct": "percent", "count": "count"}
TOKEN = re.compile(r"\b[A-Z][A-Z0-9_]+\b")
# Upper-case prose acronyms that may appear in formula text without naming a Call Report field.
NON_FIELD_TOKENS = {"FDIC", "AFS", "HTM", "PCA", "CRE", "RIAD", "NC", "CBLR"}
EXPECTED_SPECS = (5, 7)


def series_specs(specs):
    for indicator_id, spec in specs.items():
        yield indicator_id, None, spec
        for variant, config in spec.get("variants", {}).items():
            yield indicator_id, variant, config


def label(indicator_id, variant):
    return f"{indicator_id}/{variant}" if variant else indicator_id


def load_schema_validators():
    schema = json.loads((ROOT / "indicator.schema.json").read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    defs = {"$defs": schema["$defs"]}
    checker = FormatChecker()
    return (Draft202012Validator(schema, format_checker=checker),
            Draft202012Validator({"$ref": "#/$defs/variant"} | defs, format_checker=checker))


def component_fields(spec):
    fields = set()
    for term in spec["components"]:
        fields.update(term["source"]["primary"]["fields"])
    return fields


def validate_computation(indicator_id, variant, spec, fetch_fields=PANEL_FIELDS):
    name = label(indicator_id, variant)
    method = spec["computation"]["method"]
    if method not in METHODS:
        raise ValueError(f"{name}: unknown computation method {method!r}")
    fields = component_fields(spec)
    unknown = sorted(fields - set(fetch_fields))
    if unknown:
        raise ValueError(f"{name}: fields not downloaded by the fetcher: {', '.join(unknown)}")
    required = METHOD_FIELDS[method] | universe_fields(spec["universe"])
    missing = sorted(required - fields)
    if missing:
        raise ValueError(f"{name}: method {method} needs component fields {', '.join(missing)}")
    referenced = set(TOKEN.findall(spec["formula"])) - NON_FIELD_TOKENS
    stray = sorted(referenced - fields)
    if stray:
        raise ValueError(f"{name}: formula references fields outside its components: {', '.join(stray)}")
    if required - referenced:
        raise ValueError(f"{name}: formula must mention every field used by {method}: {', '.join(sorted(required - referenced))}")
    threshold = spec["computation"]["threshold_pct"]
    if threshold is not None and method.startswith("breach"):
        # Breach formulas express the threshold either in percent (300) or as a ratio (> 3).
        ratios = (f"> {threshold / 100:g})", f"> {threshold / 100:.1f})", f"{threshold:g}")
        if not any(fragment in spec["formula"] for fragment in ratios):
            raise ValueError(f"{name}: formula must state the {threshold:g}% threshold")
    endpoints = {term["source"]["primary"]["endpoint"] for term in spec["components"]}
    if endpoints != {FINANCIALS}:
        raise ValueError(f"{name}: primary endpoint must be {FINANCIALS}")
    universe = spec["universe"]
    if universe["max_total_assets_thousands_usd"] is not None and \
            universe["max_total_assets_thousands_usd"] <= universe["min_total_assets_thousands_usd"]:
        raise ValueError(f"{name}: universe upper bound must exceed its lower bound")


def validate_display_hints(specs):
    for indicator_id, variant, spec in series_specs(specs):
        hint = spec.get("display_hint")
        if hint is None:
            continue
        name = label(indicator_id, variant)
        if hint["unit_display"]["symbol"] != UNIT_DISPLAY_SYMBOLS[spec["unit"]]:
            raise ValueError(f"{name}: display_hint unit_display.symbol must be {UNIT_DISPLAY_SYMBOLS[spec['unit']]!r}")
        if AXIS_GROUP_UNITS[hint["suggested_y_axis"]["axis_group"]] != spec["unit"]:
            raise ValueError(f"{name}: display_hint axis_group does not match unit {spec['unit']}")
        threshold = spec["computation"]["threshold_pct"]
        for line in hint.get("reference_lines", []):
            if not math.isfinite(line["value"]):
                raise ValueError(f"{name}: display_hint reference_lines value must be finite")
            if threshold is None or line["value"] != threshold:
                raise ValueError(f"{name}: reference_lines may only restate the spec threshold ({threshold})")
        for peer in hint["overlay_compatible_with"]:
            if peer == indicator_id:
                raise ValueError(f"{name}: display_hint overlay_compatible_with cannot include itself")
            if peer not in specs:
                raise ValueError(f"{name}: display_hint overlay_compatible_with references unknown indicator {peer!r}")
            if specs[peer]["unit"] != spec["unit"]:
                raise ValueError(f"{name}: single-axis overlay {peer!r} must share unit {spec['unit']}")


def load_specs(fetch_fields=PANEL_FIELDS):
    validator, variant_validator = load_schema_validators()
    specs = {}
    for path in sorted((ROOT / "indicators").glob("*.json")):
        spec = json.loads(path.read_text(encoding="utf-8"))
        errors = list(validator.iter_errors(spec))
        if errors:
            raise ValueError(f"{path.name}: {errors[0].json_path}: {errors[0].message}")
        if path.stem != spec["id"]:
            raise ValueError(f"{path.name}: filename must match indicator ID")
        for variant, config in spec.get("variants", {}).items():
            errors = list(variant_validator.iter_errors(config))
            if errors:
                raise ValueError(f"{path.name}: variants.{variant}: {errors[0].json_path}: {errors[0].message}")
        specs[spec["id"]] = spec
    if not EXPECTED_SPECS[0] <= len(specs) <= EXPECTED_SPECS[1]:
        raise ValueError(f"Expected {EXPECTED_SPECS[0]} to {EXPECTED_SPECS[1]} indicator specifications")
    for indicator_id, variant, spec in series_specs(specs):
        validate_computation(indicator_id, variant, spec, fetch_fields)
    validate_display_hints(specs)
    return specs


def containing_quarter_end(day):
    """Quarter-end (03-31, 06-30, 09-30 or 12-31) of the calendar quarter containing ``day``."""
    return quarter_end_containing(day)


def previous_quarter_end(day):
    """Quarter-end strictly before ``day``."""
    return quarter_end_on_or_before(day - timedelta(days=1))


def latest_complete_quarter(today):
    """Last quarter-end whose FDIC release window (55 days) has closed."""
    quarter = quarter_end_on_or_before(today)
    for _ in range(8):  # at most two rollbacks are ever needed; a loop here means a calendar bug
        if quarter + timedelta(days=AVAILABLE_AFTER_DAYS) <= today:
            return quarter
        previous = previous_quarter_end(quarter)
        if previous >= quarter:
            raise ValueError(f"Quarter rollback stalled at {quarter}")
        quarter = previous
    raise ValueError(f"No completed quarter found before {today}")


def write_json(path, payload):
    path.parent.mkdir(exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as handle:
        temp = Path(handle.name)
        try:
            json.dump(payload, handle, allow_nan=False, separators=(",", ":"))
            handle.close()
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def build_snapshot(specs, rows, source, start, end, captured_at=None):
    """Compute every indicator; ``captured_at`` is when the panel was downloaded (preserved on offline rebuilds)."""
    if captured_at is None:
        captured_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    report = crossfoot(rows)
    panel = by_quarter(rows)
    indicators, variants, unavailable = {}, {}, {}
    for indicator_id, variant, spec in series_specs(specs):
        history = compute(spec, panel)
        if not history:
            unavailable[label(indicator_id, variant)] = "no quarter with a defined value in the requested window"
            continue
        data = {"unit": spec["unit"], "latest": history[-1], "history": history}
        if variant:
            variants.setdefault(indicator_id, {})[variant] = data
        else:
            indicators[indicator_id] = data
    rebuilt = datetime.now(timezone.utc).isoformat(timespec="seconds")
    return {
        "unavailable": unavailable, "schema_version": SNAPSHOT_VERSION,
        "retrieved_at_utc": captured_at, "snapshot_captured_at": captured_at, "snapshot_rebuilt_at": rebuilt,
        "vintage_mode": VINTAGE_MODE, "vintage_note": VINTAGE_NOTE,
        "start": start.isoformat(), "end": end.isoformat(),
        "source": source | {"provider": "fdic_bankfind", "endpoint": FINANCIALS, "panel_units": "thousands_usd",
                            "vintage_mode": VINTAGE_MODE, "captured_at": captured_at},
        "risview_index": {"name": source.get("index_name"), "created": source.get("index_created")},
        "capital_supplement_index": source.get("capital_supplement_index"),
        "publication_lag": {"filing_deadline_days": 30, "release_days_min": 45, "release_days_max": 55,
                            "available_from_rule": f"report_date + {AVAILABLE_AFTER_DAYS} calendar days",
                            "vintage_mode": VINTAGE_MODE},
        "crossfoot": report, "coverage": coverage(panel),
        "indicators": indicators, "variants": variants,
    }


def check_institution_count(snapshot, rows):
    """Compare the latest panel quarter with the live active-institution list."""
    latest = max(str(row["REPDTE"]) for row in rows)
    active = fetch_institutions(fields=("CERT", "ACTIVE"))
    snapshot["institution_crosscheck"] = {
        "endpoint": INSTITUTIONS, "active_institutions": len({row["CERT"] for row in active}),
        "panel_institutions_latest_quarter": snapshot["coverage"][latest]["institutions"],
        "panel_active_flag_latest_quarter": snapshot["coverage"][latest]["active_flag_1"],
    }
    return snapshot


def cached_panel():
    """The gitignored local/panel.json cache."""
    return json.loads(PANEL_CACHE.read_text(encoding="utf-8"))


def cached_latest_quarter():
    """Latest quarter-end present in the cached panel (YYYYMMDD REPDTE to date)."""
    repdte = max(str(row["REPDTE"]) for row in cached_panel()["rows"])
    return date(int(repdte[:4]), int(repdte[4:6]), int(repdte[6:]))


def load_capital_cache(start, end):
    """Supplement rows cached per quarter under local/ (CERT, REPDTE, RBCT1J, LNATRES) with their RISVIEW indexes."""
    rows, indexes = [], {}
    for path in sorted(LOCAL.glob("capital_*.json")):
        repdte = path.stem[-8:]
        if start.strftime("%Y%m%d") <= repdte <= end.strftime("%Y%m%d"):
            cache = json.loads(path.read_text(encoding="utf-8"))
            rows.extend(cache["rows"])
            meta = cache.get("meta") or {}
            indexes[meta.get("index_name")] = meta.get("index_created")
    return rows, indexes


def check_vintage(source, supplement_index):
    """Refuse to mix a capital supplement from a different RISVIEW index than the panel."""
    name = source.get("index_name")
    unknown = sorted(k for k in supplement_index if k != name)
    if unknown:
        raise ValueError(
            f"Capital supplement comes from RISVIEW index {unknown} but the panel from {name}; "
            "re-download both so one vintage is used"
        )
    return source | {"capital_supplement_index": {"name": name, "created": supplement_index.get(name)}}


def cached_capture_time(meta):
    """Original download time of the cached panel: recorded timestamp, else the cache file's mtime."""
    if meta.get("captured_at"):
        return meta["captured_at"]
    return datetime.fromtimestamp(PANEL_CACHE.stat().st_mtime, timezone.utc).isoformat(timespec="seconds")


def refresh(specs, start, end, *, offline=False, allow_partial=False, crosscheck=False):
    if offline:
        cached = cached_panel()
        rows, source = cached["rows"], cached["meta"]
        rows = [row for row in rows if start.strftime("%Y%m%d") <= str(row["REPDTE"]) <= end.strftime("%Y%m%d")]
        validate_schedule(rows, start, end)  # a cached panel with a dropped quarter must not rebuild silently
        if any("RBCT1J" not in row for row in rows):
            supplement, supplement_index = load_capital_cache(start, end)
            source = check_vintage(source, supplement_index) | {"capital_supplement": "local per-quarter cache"}
            rows = merge_capital(rows, supplement)
        captured_at = cached_capture_time(source)
    else:
        rows, source = fetch_panel(start, end)
        supplement, supplement_meta = fetch_capital_supplement(start, end)
        source = check_vintage(source, {supplement_meta.get("index_name"): supplement_meta.get("index_created")})
        rows = merge_capital(rows, supplement)
        captured_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        write_json(PANEL_CACHE, {"meta": source | {"captured_at": captured_at}, "rows": rows})
    snapshot = build_snapshot(specs, rows, source, start, end, captured_at)
    if crosscheck:
        snapshot = check_institution_count(snapshot, rows)
    if not snapshot["indicators"] or (snapshot["unavailable"] and not allow_partial):
        raise ValueError(f"No snapshot written. Unavailable: {', '.join(snapshot['unavailable'])}")
    write_json(SNAPSHOT, snapshot)
    return snapshot


def main():
    today = datetime.now(timezone.utc).date()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--validate", action="store_true", help="validate specs without network")
    parser.add_argument("--offline", action="store_true", help="rebuild from the cached local/panel.json without network")
    parser.add_argument("--allow-partial", action="store_true", help="write available observations with explicit failures")
    parser.add_argument("--crosscheck", action="store_true", help="compare the panel with the live active-institution list")
    parser.add_argument("--start", type=date.fromisoformat, default=date(2019, 1, 1))
    parser.add_argument("--end", type=date.fromisoformat, default=None)
    args = parser.parse_args()
    try:
        specs = load_specs()
        if args.validate:
            for indicator_id in specs:
                print(f"PASS {indicator_id}")
            print(f"{len(specs)} specs passed")
            return
        if args.end:
            end = args.end
        else:
            # Offline: the cached panel's latest quarter; online: the last quarter whose release window closed.
            end = cached_latest_quarter() if args.offline else latest_complete_quarter(today)
        if args.start > end:
            raise ValueError("Require start <= end")
        snapshot = refresh(specs, args.start, end, offline=args.offline, allow_partial=args.allow_partial,
                           crosscheck=args.crosscheck)
        for indicator_id, variant, _ in series_specs(specs):
            data = (snapshot["variants"].get(indicator_id, {}).get(variant) if variant else
                    snapshot["indicators"].get(indicator_id))
            if data is not None:
                latest = data["latest"]
                print(f"{label(indicator_id, variant)}\t{latest['date']}\t{latest['value']}\t{data['unit']}\t"
                      f"n={latest['n']}\texcluded={latest['excluded']}")
        for name, error in snapshot["unavailable"].items():
            print(f"UNAVAILABLE {name}: {error}", file=sys.stderr)
        report = snapshot["crossfoot"]
        print(f"{len(snapshot['indicators'])}/{len(specs)} indicators; cross-foot {report['rows']} rows, "
              f"{len(report['quarters'])} quarters, all identities passed; {VINTAGE_MODE}")
        print(SNAPSHOT, flush=True)
        if snapshot["unavailable"]:
            parser.exit(2, "Wrote a partial snapshot.\n")
    except (*SOURCE_ERRORS, CrossFootError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
