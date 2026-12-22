
"""Serve local Treasury supply and dealer plumbing observations over MCP stdio."""
import json

from jsonschema import Draft202012Validator, FormatChecker, ValidationError
from mcp.server.fastmcp import FastMCP

from refresh import SNAPSHOT, SNAPSHOT_VERSION, load_specs

DATE_ARGUMENT = {"type": "string", "format": "date", "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}$"}


class StrictFastMCP(FastMCP):
    async def list_tools(self):
        tools = []
        for tool in await super().list_tools():
            schema = tool.inputSchema | {"additionalProperties": False}
            if tool.name == "get_history":
                schema["properties"] = schema["properties"] | {
                    "start": DATE_ARGUMENT, "end": DATE_ARGUMENT, "as_of": DATE_ARGUMENT,
                }
            if tool.name == "get_latest":
                schema["properties"] = schema["properties"] | {"as_of": DATE_ARGUMENT}
            tools.append(tool.model_copy(update={"inputSchema": schema}))
        return tools

    async def call_tool(self, name, arguments):
        for tool in await self.list_tools():
            if tool.name != name:
                continue
            # Validate raw protocol arguments before FastMCP can coerce them.
            validator = Draft202012Validator(tool.inputSchema, format_checker=FormatChecker())
            try:
                validator.validate(arguments)
            except ValidationError as exc:
                field = next(iter(exc.absolute_path), None)
                if (name == "get_history" and field in ("start", "end", "as_of")) or (name == "get_latest" and field == "as_of"):
                    raise ValueError(f"{field} must be a valid YYYY-MM-DD string") from None
                raise ValueError(f"Invalid arguments for {name}: {exc.message}") from None
            break
        return await super().call_tool(name, arguments)


server = StrictFastMCP("TailRegime Dealer Plumbing")
SPECS = load_specs()


def read_snapshot():
    try:
        snapshot = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ValueError("Run dealer_plumbing/refresh.py to build the local snapshot.") from None
    if snapshot.get("schema_version") != SNAPSHOT_VERSION:
        raise ValueError(
            f"Snapshot version {snapshot.get('schema_version')} is outdated; re-run dealer_plumbing/refresh.py "
            f"to rebuild it as v{SNAPSHOT_VERSION} with available_at on every observation."
        )
    return snapshot


def read_indicator(indicator_id, variant=None):
    if indicator_id not in SPECS:
        raise ValueError(f"Unknown indicator: {indicator_id}")
    if variant is not None and variant not in SPECS[indicator_id].get("variants", {}):
        raise ValueError(f"Unknown variant: {indicator_id}/{variant}")
    snapshot = read_snapshot()
    try:
        indicator = (snapshot.get("variants", {})[indicator_id][variant] if variant else
                     snapshot["indicators"][indicator_id])
    except KeyError:
        label = f"{indicator_id}/{variant}" if variant else indicator_id
        raise ValueError(f"{label} missing from local snapshot") from None
    metadata = {
        "id": indicator_id, "unit": indicator["unit"],
        "retrieved_at_utc": snapshot["retrieved_at_utc"],
        "snapshot_start": snapshot["start"], "snapshot_end": snapshot["end"],
        "publication_lag": SPECS[indicator_id]["publication_lag"],
        "pitfalls": SPECS[indicator_id]["pitfalls"],
        "source_vintages": snapshot.get("sources", {}),
        "accounting_checks": snapshot.get("checks", {}),
    }
    if variant:
        metadata["variant"] = variant
    active_spec = SPECS[indicator_id]["variants"][variant] if variant else SPECS[indicator_id]
    display_hint = active_spec.get("display_hint") or SPECS[indicator_id].get("display_hint")
    if display_hint is not None:
        metadata["display_hint"] = display_hint
    return indicator, metadata


@server.tool()
def list_indicators() -> dict:
    """List Treasury auction and primary dealer plumbing indicators with units, frequency, release lag and variants."""
    fields = ("id", "name", "family", "unit", "frequency")
    items = []
    for spec in SPECS.values():
        item = {field: spec[field] for field in fields} | {
            "variants": sorted(spec.get("variants", {})),
            "release_timing": spec["release_timing"],
            "publication_lag": spec["publication_lag"],
        }
        if "display_hint" in spec:
            item["display_hint"] = spec["display_hint"]
        items.append(item)
    return {"indicators": items}


@server.tool()
def get_spec(indicator_id: str) -> dict:
    """Read a specification, including formula, pitfalls, release lag and source rights."""
    if indicator_id not in SPECS:
        raise ValueError(f"Unknown indicator: {indicator_id}")
    return SPECS[indicator_id]


def available_as_of(rows, as_of):
    """Keep only observations whose recorded available_at is on or before the point-in-time cutoff."""
    missing = [row for row in rows if not row.get("available_at")]
    if missing:
        raise ValueError("Snapshot rows lack available_at; re-run dealer_plumbing/refresh.py to rebuild it.")
    if as_of is None:
        return rows
    return [row for row in rows if row["available_at"] <= as_of]


@server.tool()
def get_latest(indicator_id: str, variant: str | None = None, as_of: str | None = None) -> dict:
    """Return the latest released observation, optionally as known at an as_of YYYY-MM-DD point in time.
    nyfed_pd_treasury_fails also serves variant fails_to_receive. Without as_of the current latest is returned;
    with as_of only observations whose available_at is on or before as_of are considered."""
    indicator, metadata = read_indicator(indicator_id, variant)
    rows = available_as_of(indicator["history"], as_of)
    if not rows:
        raise ValueError(f"No observation of {indicator_id} was available on or before {as_of}")
    return metadata | ({"as_of": as_of} if as_of else {}) | rows[-1]


@server.tool()
def get_history(
    indicator_id: str, start: str | None = None, end: str | None = None,
    variant: str | None = None, as_of: str | None = None,
) -> dict:
    """Read history with an optional named variant. Either inclusive date bound can be
    omitted. When supplied, start, end and as_of must be YYYY-MM-DD strings. as_of is a
    point-in-time cutoff: observations are returned only if their available_at is on or before
    as_of, so a query as of 2026-11-30 never reads November investor-class shares.
    """
    if start and end and start > end:
        raise ValueError("Start must be on or before end")
    indicator, metadata = read_indicator(indicator_id, variant)
    first = start if start is not None else metadata["snapshot_start"]
    last = end if end is not None else metadata["snapshot_end"]
    rows = available_as_of(indicator["history"], as_of)
    return metadata | {"observations": [row for row in rows if first <= row["date"] <= last]}


if __name__ == "__main__":
    server.run(transport="stdio")
