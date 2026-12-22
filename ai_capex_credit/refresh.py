"""Validate the catalog, freeze public inputs, or rebuild the research card offline."""

import argparse
from datetime import date
from pathlib import Path
import sys
from xml.etree.ElementTree import ParseError

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ai_capex_credit.analysis import (
    benchmark_overlap, chip_calendar, cloud_findings, cloud_groups, credit_summary, event_study,
)
from ai_capex_credit.filings import CompanyFacts
from ai_capex_credit.leases import fetch_lease, lease_notes
from ai_capex_credit.options import chain_snapshot
from ai_capex_credit.sources import (
    CDS, CHIPS, CLOUD, HERE, LOCAL, OAS, credit_rows, fetch_fred, fetch_sources, load_json, manifest, write_json,
)

SPEC_IDS = {
    "hyperscaler_fcf", "lease_liability_burden", "ai_credit_divergence",
    "orcl_tail_skew", "semiconductor_gm_inflection",
}


def validate_specs(directory=HERE / "indicators", schema_path=HERE / "indicator.schema.json"):
    from jsonschema import Draft202012Validator

    schema = load_json(schema_path)
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema, format_checker=Draft202012Validator.FORMAT_CHECKER)
    specs = {}
    for path in sorted(directory.glob("*.json")):
        spec = load_json(path)
        errors = list(validator.iter_errors(spec))
        if errors:
            raise ValueError(f"{path.name} {errors[0].json_path}: {errors[0].message}")
        if path.stem != spec["id"]:
            raise ValueError(f"{path.name}: id must match filename")
        specs[spec["id"]] = spec
    if set(specs) != SPEC_IDS:
        raise ValueError(f"unexpected or missing indicator(s): {', '.join(sorted(SPEC_IDS ^ specs.keys()))}")
    return specs


def study_inputs(cutoff, issues, *, fetch=False):
    cloud, chips = {}, {}
    families = {"cloud": {name: (cik,) for name, cik in CLOUD.items()}, "chips": CHIPS}
    for family, target in (("cloud", cloud), ("chips", chips)):
        for name, ciks in families[family].items():
            quarters, reports = {}, []
            for cik in ciks:
                name_in_cache = f"CIK{cik:010d}.json"
                try:
                    payload = load_json(LOCAL / name_in_cache)
                    if payload["cik"] != cik:
                        raise ValueError("CIK does not match")
                    index = CompanyFacts(payload, cutoff, prior_reports=reports)
                except (OSError, ValueError, KeyError) as exc:
                    issues[name_in_cache] = str(exc)
                    continue
                rows = index.quarters(family)
                reports.extend(index.own_reports.values())
                if family == "cloud":
                    notes = rows[-1:] if name != "ORCL" else [row for row in rows if row["end"] >= "2025-01-01"]
                    if fetch:
                        for row in notes:
                            if error := fetch_lease(cik, row):
                                issues[f"lease:{row['accession']}"] = error
                    for row in rows:
                        try:
                            row.update(lease_notes(cik, row))
                        except (OSError, ValueError, ParseError) as exc:
                            issues[f"lease:{row['accession']}"] = str(exc)
                for row in rows:
                    row["cik"] = f"{cik:010d}"
                    existing = quarters.get(row["end"])
                    if existing is None or row["filed"] < existing["filed"]:
                        quarters[row["end"]] = row
            start = "2019-" if family == "cloud" else "2008-"
            target[name] = [row for end, row in sorted(quarters.items()) if end >= start]
    return cloud, chips


def credit_inputs(cutoff, private, issues):
    cds, oas, options = {}, {}, None
    for source, names in ((cds, CDS), (oas, OAS if private else ())):
        for name in names:
            try:
                source[name] = credit_rows((LOCAL / f"{name}.csv").read_bytes(), cutoff, name if source is oas else None)
            except (OSError, ValueError) as exc:
                issues[name] = str(exc)
    if private:
        try:
            options = chain_snapshot(
                load_json(LOCAL / "ORCL-options.json"), load_json(LOCAL / "ORCL-options.meta.json"), cutoff,
            )
        except (OSError, ValueError, KeyError) as exc:
            issues["ORCL-options"] = str(exc)
    return cds, oas, options


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    run = parser.add_mutually_exclusive_group()
    run.add_argument("--validate", action="store_true", help="validate the five catalog specifications only")
    run.add_argument("--fetch", action="store_true", help="collect missing SEC and CDS snapshots before building")
    parser.add_argument("--private", action="store_true", help="build under local/internal using authorized market data")
    parser.add_argument("--as-of", type=date.fromisoformat, default=date.today(), help="inclusive SEC filed-date cutoff")
    args = parser.parse_args(argv)
    try:
        specs = validate_specs()
        print(f"Validated {len(specs)} indicator specifications.", flush=True)
        if args.validate:
            return 0
        issues = fetch_sources() if args.fetch else {}
        if args.fetch and args.private:
            issues.update(fetch_fred())
        cloud, chips = study_inputs(args.as_of, issues, fetch=args.fetch)
        cds, oas, options = credit_inputs(args.as_of, args.private, issues)
        if not any(cloud.values()) and not any(chips.values()) and not any(cds.values()):
            raise ValueError("No usable snapshots. Run once with --fetch or supply frozen inputs under local/.")
        groups = cloud_groups(cloud)
        outputs = LOCAL / "internal" if args.private else HERE / "outputs"
        result = {
            "as_of": args.as_of.isoformat(), "cloud_groups": groups, "cloud_findings": cloud_findings(groups),
            "chip_coverage": {
                ticker: {"first": rows[0]["end"], "last": rows[-1]["end"],
                         "gm_quarters": sum(r["gross_margin_pct"] is not None for r in rows)}
                for ticker, rows in chips.items() if rows
            },
            "study": event_study(chips), "chip_calendar": chip_calendar(chips),
            "credit": credit_summary(cds), "options": options,
            "issues": issues,
        }
        if args.private:
            result["internal_oas"] = oas
            result["internal_oas_on_cds_dates"] = benchmark_overlap(cds, oas)
        from ai_capex_credit.charts import render

        outputs.mkdir(parents=True, exist_ok=True)
        card = render(result, cds, outputs, private=args.private)
        write_json(outputs / "research.json", result)
        write_json(outputs / "snapshot_manifest.json", manifest())
        for key, reason in issues.items():
            print(f"Source limitation {key}: {reason}", file=sys.stderr)
        print(f"Built {card}")
        return 0
    except (OSError, ValueError, KeyError) as exc:
        print(f"AI CapEx refresh failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
