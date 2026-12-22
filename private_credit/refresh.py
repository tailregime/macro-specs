"""Validate the catalog, collect SEC inputs, or rebuild the private credit stress snapshot offline."""

import argparse
from datetime import date
from hashlib import sha256
import json
from pathlib import Path
import statistics
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from private_credit.analysis import (
    BASKET, INDICATORS, MIN_ISSUERS, basket_series, calendar_quarter, issuer_metrics, observations,
)
from private_credit.edgar import LOCAL, RateLimiter, company_facts, fiscal_year_end, submissions
from private_credit.filings import CompanyFacts, records, tag_coverage

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
DATA = HERE / "data"
SNAPSHOT = LOCAL / "snapshot.json"
FROZEN = DATA / "frozen_snapshot.json"
TAG_COVERAGE = DATA / "tag_coverage.json"
SNAPSHOT_VERSION = 2
RECORD_FIELDS = (
    "end", "filed", "accession", "fiscal_quarter", "fiscal_start", "amended_filing", "comparative_column",
    "investment_cost_usd", "investment_fair_value_usd", "prior_quarter_cost_usd", "average_cost_usd",
    "total_investment_income_usd", "pik_income_usd", "pik_tag_family", "unrealized_gain_loss_usd",
    "realized_gain_loss_usd", "debt_usd", "net_assets_usd", "total_assets_usd", "total_liabilities_usd",
    "temporary_equity_usd", "net_implied_unrealized_usd", "fair_value_gaap_gap_usd", "tax_schedule_gap_usd",
    "guards", "rejected",
)
BDC = {
    "ARCC": 1287750, "OBDC": 1655888, "BXSL": 1736035, "FSK": 1422183,
    "GBDC": 1476765, "MAIN": 1396440, "HTGC": 1280784, "PSEC": 1287032,
}
SPEC_IDS = set(INDICATORS)


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def validate_specs(directory=HERE / "indicators", schema_path=HERE / "indicator.schema.json"):
    """Validate every spec; `directory` may be a path or an in-memory {filename: spec} mapping."""
    from jsonschema import Draft202012Validator

    schema = load_json(schema_path)
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema, format_checker=Draft202012Validator.FORMAT_CHECKER)
    specs = {}
    items = directory.items() if isinstance(directory, dict) else ((path.name, load_json(path)) for path in sorted(directory.glob("*.json")))
    for name, spec in items:
        errors = list(validator.iter_errors(spec))
        if errors:
            raise ValueError(f"{name} {errors[0].json_path}: {errors[0].message}")
        if Path(name).stem != spec["id"]:
            raise ValueError(f"{name}: id must match filename")
        specs[spec["id"]] = spec
    if set(specs) != SPEC_IDS:
        raise ValueError(f"unexpected or missing indicator(s): {', '.join(sorted(SPEC_IDS ^ specs.keys()))}")
    return specs


def decorate(records_, fiscal_year_end=None):
    """Attach derived legs (metrics, calendar quarter) to vintage records."""
    for record in records_:
        record["fiscal_year_end"] = record.get("fiscal_year_end") or fiscal_year_end
        record["quarter"] = calendar_quarter(record["end"])
        record["metrics"] = issuer_metrics(record)
        record["average_cost_usd"] = record["metrics"]["average_cost_usd"]
    return records_


def collect(as_of, fetch=True):
    """Load the cached SEC payloads (or collect them when `fetch` is allowed) and extract vintages."""
    limiter = RateLimiter()
    basket, issues, sources, coverage = {}, {}, {}, {}
    for ticker, cik in BDC.items():
        try:
            payload = company_facts(cik, limiter, fetch=fetch)
            meta = submissions(cik, limiter, fetch=fetch)
            sources[ticker] = {
                "cik": f"{cik:010d}", "entity_name": meta.get("name"),
                "fiscal_year_end": fiscal_year_end(meta), "tickers": meta.get("tickers"),
                "company_facts_sha256": sha256((LOCAL / f"CIK{cik:010d}.json").read_bytes()).hexdigest(),
            }
            basket[ticker] = decorate(records(CompanyFacts(payload, as_of, sources[ticker]["fiscal_year_end"])),
                                      sources[ticker]["fiscal_year_end"])
            for record in basket[ticker]:
                record["ticker"], record["cik"] = ticker, f"{cik:010d}"
            coverage[ticker] = tag_coverage(payload, as_of)
        except (OSError, ValueError, KeyError) as exc:
            issues[ticker] = str(exc)
    return basket, issues, sources, coverage


def filing_lags(basket):
    """Publication lag in days between the fiscal period end and the earliest filing that reports it."""
    lags = {"10-Q": [], "10-K": []}
    earliest = {}
    for rows_ in basket.values():
        for record in sorted(rows_, key=lambda r: (r["filed"], r["amended_filing"], r["accession"])):
            if not record["comparative_column"]:
                earliest.setdefault((record["ticker"], record["end"]), record)
    for record in earliest.values():
        form = "10-K" if record["fiscal_quarter"] == 4 else "10-Q"
        lags[form].append((date.fromisoformat(record["filed"]) - date.fromisoformat(record["end"])).days)
    return {
        form: {"n": len(days), "min": min(days), "median": statistics.median(days), "max": max(days)}
        for form, days in lags.items() if days
    }


def compact(records_):
    return [{key: record[key] for key in RECORD_FIELDS} | {"ticker": record["ticker"], "cik": record["cik"],
                                                            "fiscal_year_end": record["fiscal_year_end"]}
            for record in records_]


def expand(records_):
    """Rebuild the derived legs of compact snapshot records."""
    return decorate([dict(record) for record in records_])


def build(as_of, basket, issues, sources, coverage=None):
    rows = [record for ticker in BASKET for record in basket.get(ticker, [])]
    series = basket_series(rows, as_of.isoformat())
    guards = {}
    for record in rows:
        for name, status in record["guards"].items():
            guards.setdefault(name, {}).setdefault(status, 0)
            guards[name][status] += 1
    rejected = [f"{record['ticker']} {record['end']} {record['filed']}" for record in rows if record["rejected"]]
    snapshot = {
        "schema_version": SNAPSHOT_VERSION, "as_of": as_of.isoformat(), "min_issuers": MIN_ISSUERS,
        "basket": {ticker: f"{cik:010d}" for ticker, cik in BDC.items()},
        "sources": sources, "filing_lag_days": filing_lags(basket), "guard_status_counts": guards,
        "rejected_records": rejected, "records": compact(rows), "indicators": observations(series),
    }
    research = {**snapshot, "tag_coverage": coverage or {}, "issues": issues, "series": series,
                "issuer_quarters": {ticker: rows_ for ticker, rows_ in basket.items()}}
    return snapshot, research


def load_snapshot(path=None):
    """Read the local or frozen snapshot and recompute the derived legs."""
    path = Path(path) if path else (SNAPSHOT if SNAPSHOT.exists() else FROZEN)
    if not path.exists():
        raise ValueError("No snapshot. Run private_credit/refresh.py or keep data/frozen_snapshot.json.")
    snapshot = json.loads(path.read_text(encoding="utf-8"))
    if snapshot.get("schema_version") != SNAPSHOT_VERSION:
        raise ValueError(f"Unsupported snapshot version; rebuild with private_credit/refresh.py for v{SNAPSHOT_VERSION}.")
    return snapshot, path


def basket_as_of(snapshot, as_of=None):
    """Calendar-quarter series reconstructed from the vintage records filed by the as-of date."""
    return basket_series(expand(snapshot["records"]), as_of or snapshot["as_of"])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    run = parser.add_mutually_exclusive_group()
    run.add_argument("--validate", action="store_true", help="validate the four catalog specifications only")
    run.add_argument("--fetch", action="store_true", help="collect missing SEC Company Facts and Submissions first")
    parser.add_argument("--as-of", type=date.fromisoformat, default=date.today(), help="inclusive SEC filed-date cutoff")
    parser.add_argument("--freeze", action="store_true", help="also write the committed frozen snapshot and tag coverage under data/")
    args = parser.parse_args(argv)
    try:
        specs = validate_specs()
        print(f"Validated {len(specs)} indicator specifications.", flush=True)
        if args.validate:
            return 0
        if args.fetch:
            LOCAL.mkdir(parents=True, exist_ok=True)
        basket, issues, sources, coverage = collect(args.as_of, fetch=args.fetch)
        if not any(basket.values()):
            raise ValueError("No usable SEC snapshots. Run once with --fetch or place frozen inputs under local/.")
        snapshot, research = build(args.as_of, basket, issues, sources, coverage)
        from private_credit.charts import render

        outputs = HERE / "outputs"
        outputs.mkdir(parents=True, exist_ok=True)
        card = render(snapshot, outputs)
        write_json(outputs / "research.json", research)
        write_json(SNAPSHOT, snapshot)
        if args.freeze:
            write_json(FROZEN, snapshot)
            write_json(TAG_COVERAGE, {"as_of": args.as_of.isoformat(), "issuers": coverage})
        for ticker, reason in issues.items():
            print(f"Source limitation {ticker}: {reason}", file=sys.stderr)
        print(f"Built {card}")
        print(f"{sum(len(v) for v in snapshot['indicators'].values())} observations, {len(snapshot['records'])} vintage records "
              f"through {snapshot['as_of']}")
        print(SNAPSHOT, flush=True)
        return 0
    except (OSError, ValueError, KeyError) as exc:
        print(f"Private credit refresh failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
