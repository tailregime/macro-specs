"""Unified, read-only TailRegime MCP server. Refresh jobs run separately."""
import argparse
import asyncio
from concurrent.futures import Future
import json
from threading import Lock, Thread

from jsonschema import Draft202012Validator
from mcp.server.fastmcp import FastMCP

from render_skill import MODULES, ROOT, catalog, units
from snapshots import finite, latest, load_rows, utc_time

TIMEOUT = 10
REQUIRED_GATE = {"regime_rules/ust_duration_compass": "available_at",
                 "dealer_plumbing": "available_at", "bank_cre_stress": "available_from"}


def lineage(module, spec, specs):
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


class Readers:
    """Share one in-flight read per module. Stalled reads cannot queue more threads."""

    def __init__(self):
        self.lock = Lock()
        self.active = {}

    def start(self, module):
        with self.lock:
            if module in self.active and not self.active[module].done():
                return self.active[module]
            job = self.active[module] = Future()

            def read():
                try:
                    job.set_result(load_rows(module))
                except (OSError, ValueError, KeyError, TypeError, AttributeError, ArithmeticError):
                    job.set_result("unavailable")
                except Exception:
                    # Keep unexpected adapter failures isolated and omit local paths.
                    job.set_result("invalid")

            Thread(target=read, daemon=True).start()
            return job

    async def fetch(self, modules):
        jobs = {m: self.start(m) for m in modules}
        waits = {m: asyncio.wrap_future(job) for m, job in jobs.items()}
        done, _ = await asyncio.wait(waits.values(), timeout=TIMEOUT)
        return {m: future.result() if future in done else "timeout" for m, future in waits.items()}


def build_server(modules=MODULES):
    specs = catalog(modules)
    common = Draft202012Validator(json.loads((ROOT / "contracts/indicator.schema.json").read_bytes()))
    validators = {m: Draft202012Validator(json.loads((ROOT / m / "indicator.schema.json").read_bytes()))
                  for m in modules}
    for module, spec in specs.values():
        common.validate(spec)
        validators[module].validate(spec)
    sources = {k: lineage(*pair, specs) for k, pair in specs.items()}
    server = FastMCP("TailRegime Macro")
    readers = Readers()

    def meta(keys):
        return {"sources": {k: sources[k] for k in keys if k in sources}}

    @server.tool()
    def list_indicators() -> dict:
        """List loaded IDs, units and frequencies."""
        return {"indicators": [{"id": k, "module": m, "name": s["name"], "unit": units(s),
                                "frequency": s["frequency"]} for k, (m, s) in specs.items()],
                "meta": meta(specs)}

    @server.tool()
    def get_indicator_spec(indicator_id: str) -> dict:
        """Return the catalog specification, including publication and revision controls."""
        if indicator_id not in specs:
            return {"status": "unknown", "meta": meta([])}
        return {"spec": specs[indicator_id][1], "meta": meta([indicator_id])}

    @server.tool()
    async def get_latest_snapshot(indicator_id: str | None = None, as_of: str | None = None) -> dict:
        """Apply release gates at a UTC date or offset timestamp (default now). Revisions remain possible."""
        if indicator_id is not None and indicator_id not in specs:
            return {"status": "unknown", "meta": meta([]), "indicators": {}}
        keys = [indicator_id] if indicator_id else list(specs)
        cutoff = utc_time(as_of)
        pending = []
        data = await readers.fetch({specs[k][0] for k in keys})
        result = {}
        for key in keys:
            module, spec = specs[key]
            rows = data[module]
            try:
                row = ({"status": rows} if isinstance(rows, str)
                       else latest(key, rows, cutoff, REQUIRED_GATE.get(module)))
                if row.pop("pending_publication", False) or row["status"] == "pending_publication":
                    pending.append(key)
                json.dumps(row, allow_nan=False)
            except (KeyError, TypeError, ValueError, ArithmeticError, AttributeError):
                row = {"status": "invalid"}
            row.setdefault("unit", units(spec))
            risk = spec.get("pit_profile", {})
            if risk.get("revision_risk") == "high":
                row["warning"] = "Revised history may leak later information. " + risk["revision_note"]
            result[key] = row
        return {"indicators": result, "meta": meta(keys) | {
            "as_of": cutoff.isoformat(), "pending_publication": pending}}

    @server.tool()
    async def evaluate_regime(indicator_id: str, threshold: float, as_of: str | None = None) -> dict:
        """Compare the latest value with a caller-supplied threshold in the same units."""
        response = await get_latest_snapshot(indicator_id, as_of)
        row = response["indicators"].get(indicator_id, {})
        regime = "unknown"
        if finite(threshold) and row.get("status") == "ok":
            value = row["value"]
            regime = "below" if value < threshold else "above" if value > threshold else "equal"
        return response | {"threshold": threshold if finite(threshold) else None, "regime": regime}

    return server


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--modules", nargs="+", default=MODULES, help="Space or comma separated module names")
    args = parser.parse_args()
    selected = list(dict.fromkeys(m for group in args.modules for m in group.split(",")))
    build_server(selected).run(transport="stdio")


if __name__ == "__main__":
    main()
