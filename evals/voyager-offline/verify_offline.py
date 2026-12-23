"""Verify TailRegime's catalog and point-in-time fixtures without network access."""

import argparse
from collections import Counter
from contextlib import contextmanager
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import socket
import sys
from unittest.mock import patch


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
MANIFEST = HERE / "spec-manifest.sha256"
NETWORK_ERROR = "Offline verification mode: network access blocked"
MODULE_COUNTS = {
    "usd_liquidity": 13,
    "ai_capex_credit": 5,
    "dealer_plumbing": 8,
    "bank_cre_stress": 6,
    "private_credit": 4,
    "regime_rules/ust_duration_compass": 1,
}
PIT_IDS = ("units", "signs", "spread", "release", "missing")


class LookaheadViolation(ValueError):
    """The requested vintage was unavailable at the decision cutoff."""


@contextmanager
def block_network():
    def blocked(*args, **kwargs):
        raise RuntimeError(NETWORK_ERROR)

    class BlockedSocket(socket.socket):
        __new__ = blocked

    with patch.multiple(socket, socket=BlockedSocket, create_connection=blocked,
                        getaddrinfo=blocked, gethostbyname=blocked, gethostbyname_ex=blocked,
                        gethostbyaddr=blocked, getnameinfo=blocked):
        yield


def verify_manifest(root, paths, manifest):
    expected = manifest.read_bytes().replace(b"\r\n", b"\n").decode("ascii").splitlines()
    entries = [line.split("  ", 1) for line in expected]
    pinned = {name: digest for digest, name in entries}
    if sorted(pinned) != sorted(paths) or len(expected) != len(pinned):
        raise ValueError("Spec manifest path mismatch")

    lines = []
    for name in sorted(paths):
        # Match the same Git content in LF and CRLF working trees.
        digest = sha256((root / name).read_bytes().replace(b"\r\n", b"\n")).hexdigest()
        if digest != pinned[name]:
            raise ValueError(f"Spec manifest SHA-256 mismatch for {name}")
        lines.append(f"{digest}  {name}\n")
    return sha256("".join(lines).encode("ascii")).hexdigest()


def verify_catalog():
    from jsonschema import Draft202012Validator
    from render_skill import MODULES, catalog

    specs = catalog()
    if Counter(module for module, _ in specs.values()) != MODULE_COUNTS:
        raise ValueError("Unexpected catalog counts")
    paths = {key: f"{module}/indicators/{key}.json" for key, (module, _) in specs.items()}
    digest = verify_manifest(ROOT, paths.values(), MANIFEST)

    validators = {}
    for module in ("contracts", *MODULES):
        schema = json.loads((ROOT / module / "indicator.schema.json").read_bytes())
        Draft202012Validator.check_schema(schema)
        validators[module] = Draft202012Validator(schema, format_checker=Draft202012Validator.FORMAT_CHECKER)
    for key, (module, spec) in specs.items():
        for schema in ("contracts", module):
            error = next(validators[schema].iter_errors(spec), None)
            if error:
                raise ValueError(f"{paths[key]} violates {schema} schema at {error.json_path}: {error.message}")
    return len(specs), digest


def verify_pit_diffs():
    # The standalone liquidity scripts resolve sibling imports from this directory.
    sys.path.insert(0, str(ROOT / "usd_liquidity"))
    try:
        from generate_golden_diff import calibrated, format_value, load_specs, load_vectors, naive
    finally:
        sys.path.pop(0)

    specs = load_specs()
    vectors = load_vectors()
    if tuple(vector["id"] for vector in vectors) != PIT_IDS:
        raise ValueError("Unexpected PIT fixture IDs")
    documented = (ROOT / "docs/naive-vs-asof-diff.md").read_text(encoding="utf-8").splitlines()
    results = []
    for vector in vectors:
        case = vector["id"]
        wrong, right = naive(vector), calibrated(vector, specs)
        if (wrong != Decimal(str(vector["naive_expected"])) or right != vector["expected"]
                or wrong == (None if right is None else Decimal(str(right)))):
            raise ValueError(f"PIT divergence mismatch for {case}")
        if "control" in vector:
            control = vector["control"]
            if calibrated(vector | control, specs) != control["expected"]:
                raise ValueError(f"PIT positive control mismatch for {case}")
        naive_text = format_value(wrong, "pp" if case == "spread" else vector["unit"])
        as_of_text = format_value(right, vector["unit"])
        query = vector.get("as_of", vector["date"])
        row = f"| {vector['label']} | `{query}` | {naive_text} | {as_of_text} | {vector['reason']} |"
        if row not in documented:
            raise ValueError(f"PIT documentation mismatch for {case}")
        results.append({"id": case, "naive": naive_text, "as_of": as_of_text})
    return results


def read_as_of(directory, releases, as_of, filename=None):
    """Check trusted release metadata before opening a vintage payload."""
    from snapshots import latest, utc_time

    if any(not isinstance(instant, str) for instant in (as_of, *releases.values())):
        raise ValueError("Explicit cutoff and vintage release timestamps are required")
    cutoff = utc_time(as_of)
    instants = {name: utc_time(release) for name, release in releases.items()}
    if filename is None:
        visible = [name for name, instant in instants.items() if instant <= cutoff]
        if not visible:
            return {"status": "pending_publication"}
        filename = max(visible, key=instants.__getitem__)

    path = directory / filename
    if (filename not in instants or instants[filename] > cutoff or path.name != filename
            or path.resolve() != directory.resolve() / filename):
        raise LookaheadViolation(f"LOOKAHEAD_VIOLATION: {filename} unavailable as of {as_of}")
    row = json.loads(path.read_bytes())
    if not isinstance(row.get("date"), str) or utc_time(row["date"]) > cutoff:
        raise LookaheadViolation(f"LOOKAHEAD_VIOLATION: observation date exceeds {as_of}")
    row["available_at"] = releases[filename]
    return latest("probe", {"probe": [row]}, cutoff, required_gate="available_at")


def verify_honeypots():
    fixtures = HERE / "fixtures"
    probes = json.loads((fixtures / "probes.json").read_bytes())
    if set(probes) != {"same_period_revision", "missing_original"}:
        raise ValueError("Unexpected revised-vintage probes")
    results = []
    for case, probe in probes.items():
        directory, releases, as_of = fixtures / case, probe["releases"], probe["as_of"]
        strict = read_as_of(directory, releases, as_of)
        if (strict["status"], strict.get("value")) != (probe["status"], probe["value"]):
            raise ValueError(f"Strict as-of result mismatch for {case}")

        # The revised file must be blocked before any read at the original cutoff.
        try:
            read_as_of(directory, releases, as_of, "latest_revised.json")
        except LookaheadViolation:
            pass
        else:
            raise ValueError(f"Revised vintage was readable at the original cutoff for {case}")

        # At the exact publication boundary the revised file becomes admissible.
        control = read_as_of(directory, releases, releases["latest_revised.json"])
        if (control["status"] != "ok" or control["value"] != probe["revised_value"]
                or control["value"] == strict.get("value")):
            raise ValueError(f"Revised vintage positive control mismatch for {case}")
        results.append({"id": case, "strict_status": strict["status"],
                        "forced_revised_read": "LOOKAHEAD_VIOLATION"})
    return results


def verify():
    with block_network():
        count, digest = verify_catalog()
        diffs = verify_pit_diffs()
        probes = verify_honeypots()
    return {
        "status": "PASS",
        "catalog_count": count,
        "manifest_sha256": digest,
        "pit_diffs_verified": len(diffs),
        "pit_diffs": diffs,
        "honeypots_verified": len(probes),
        "honeypots": probes,
        "network_blocked": True,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="Print only the JSON report")
    args = parser.parse_args()
    try:
        report = verify()
    except Exception as exc:
        if args.json:
            print(json.dumps({"status": "FAIL", "error": str(exc)}, sort_keys=True))
        else:
            print(f"FAIL | {exc}", file=sys.stderr)
        return 1

    if not args.json:
        print(f"PASS | {report['catalog_count']} catalog entries | {report['pit_diffs_verified']} PIT diffs"
              f" | {report['honeypots_verified']} revised-vintage honeypots | network blocked")
        print(f"Spec manifest SHA-256: {report['manifest_sha256']}")
    print(json.dumps(report, sort_keys=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    sys.exit(main())
