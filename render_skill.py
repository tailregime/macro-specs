"""Render the offline catalog from the native JSON specifications."""
import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MODULES = ("usd_liquidity", "ai_capex_credit", "dealer_plumbing", "bank_cre_stress", "private_credit",
           "regime_rules/ust_duration_compass")
SKILL = ROOT / "skills/tailregime-macro/SKILL.md"
BEGIN = "<!-- BEGIN GENERATED SPECS -->"
END = "<!-- END GENERATED SPECS -->"


def catalog(modules=MODULES):
    result = {}
    for module in modules:
        if module not in MODULES:
            raise ValueError(f"Unknown module {module}")
        files = sorted((ROOT / module / "indicators").glob("*.json"))
        if not files:
            raise ValueError(f"Empty catalog {module}")
        for path in files:
            spec = json.loads(path.read_bytes())
            if path.stem != spec["id"] or path.stem in result:
                raise ValueError(f"Invalid or duplicate ID {path.stem}")
            result[path.stem] = (module, spec)
    return result


def units(spec):
    return spec.get("unit") or ", ".join(spec["units"])


def lineage(module, spec, specs):
    """Return the source metadata used by the MCP server and static catalog."""
    urls = set()

    def collect(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if key in ("endpoint", "reference") and isinstance(value, str) and value.startswith("https://"):
                    urls.add(value)
                elif key != "variants":
                    collect(value)
        elif isinstance(node, list):
            for item in node:
                collect(item)

    collect(spec)
    if spec.get("family") == "treasury_auction":
        # The workbook defines the issue schedule. Fiscal Data reconciles issue totals.
        for key in ("treasury_auction_dealer_share", "treasury_auction_bid_to_cover"):
            collect(specs[key][1]["components"][0]["source"]["primary"])
    if module == "bank_cre_stress":
        urls.add("https://cdr.ffiec.gov/public/")
    timing = spec.get("release_timing") or spec.get("publication_lag")
    if not timing:
        timing = {"trade_day": "Shared trade dates only. Publication can lag the print.",
                  "quote_snapshot": "Timestamped option quote in New York time."}.get(
                      spec["frequency"], "Original SEC filing date, latest required filing for aggregates.")
    return {"module": module, "urls": sorted(urls), "release_timing": timing,
            "publication_lag": spec.get("publication_lag"), "pit_profile": spec.get("pit_profile")}


def render():
    header, marker, tail = SKILL.read_text(encoding="utf-8").partition(BEGIN)
    if not marker or tail.count(END) != 1 or BEGIN in tail or tail.split(END)[1].strip():
        raise ValueError("Expected a single generated section at the end")
    from regime_rules.ust_duration_compass.model import ATTACK_SUM, TIMING_FLOOR, GEARS
    rule = (f"ust_duration_compass: Timing < {TIMING_FLOOR} caps duration at G3 / {GEARS[2]}. "
            f"G4 and G5 require Timing >= {TIMING_FLOOR} and Sum >= {ATTACK_SUM}.")
    lines = [header + BEGIN, "", rule, "", "| Module | ID | Measure | Frequency | Units | Revision risk | Typical lag (days) |",
             "|---|---|---|---|---|---|---|"]
    for key, (module, spec) in catalog().items():
        profile = spec.get("pit_profile", {})
        fields = (module, key, spec["name"], spec["frequency"], units(spec),
                  profile.get("revision_risk", "unrated"), str(profile.get("typical_lag_days", "-")))
        lines.append("| " + " | ".join(s.replace("|", "&#124;") for s in fields) + " |")
    return "\n".join([*lines, "", END, ""]).encode()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Check the rendered skill without writing it")
    args = parser.parse_args()
    rendered = render()
    if args.check:
        if rendered != SKILL.read_bytes():
            parser.exit(1, "Rendered skill differs. Run python render_skill.py to update it.\n")
        print("Rendered skill is up to date.")
    else:
        SKILL.write_bytes(rendered)


if __name__ == "__main__":
    main()
