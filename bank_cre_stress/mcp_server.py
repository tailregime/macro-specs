
"""Serve local US banking stress observations over MCP stdio."""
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
            if tool.name in ("get_history", "get_latest"):
                schema["properties"] = schema["properties"] | {"as_of": DATE_ARGUMENT}
            if tool.name == "get_history":
                schema["properties"] = schema["properties"] | {"start": DATE_ARGUMENT, "end": DATE_ARGUMENT}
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
                if field in ("start", "end", "as_of"):
                    raise ValueError(f"{field} must be a valid YYYY-MM-DD string") from None
                raise ValueError(f"Invalid arguments for {name}: {exc.message}") from None
            break
        return await super().call_tool(name, arguments)


server = StrictFastMCP("TailRegime US Banking Stress")
SPECS = load_specs()


def read_indicator(indicator_id, variant=None, as_of=None):
    if indicator_id not in SPECS:
        raise ValueError(f"Unknown indicator: {indicator_id}")
    if variant is not None and variant not in SPECS[indicator_id].get("variants", {}):
        raise ValueError(f"Unknown variant: {indicator_id}/{variant}")
    try:
        snapshot = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ValueError("Run bank_cre_stress/refresh.py to build the local snapshot.") from None
    if snapshot.get("schema_version") != SNAPSHOT_VERSION:
        raise ValueError(
            f"Unsupported snapshot version; run bank_cre_stress/refresh.py to build v{SNAPSHOT_VERSION}."
        )
    try:
        indicator = (snapshot.get("variants", {})[indicator_id][variant] if variant else
                     snapshot["indicators"][indicator_id])
    except KeyError:
        name = f"{indicator_id}/{variant}" if variant else indicator_id
        issue = snapshot.get("unavailable", {}).get(name, "no observations")
        raise ValueError(f"{name} unavailable in local snapshot: {issue}") from None
    metadata = {
        "id": indicator_id, "unit": indicator["unit"],
        "retrieved_at_utc": snapshot["retrieved_at_utc"],
        "snapshot_captured_at": snapshot["snapshot_captured_at"],
        "snapshot_start": snapshot["start"], "snapshot_end": snapshot["end"],
        "available_from_rule": snapshot["publication_lag"]["available_from_rule"],
        "vintage_mode": snapshot["vintage_mode"],
        "vintage_note": snapshot["vintage_note"],
        "risview_index": snapshot["risview_index"],
        "source": {key: snapshot["source"][key] for key in ("provider", "endpoint", "panel_units")},
    }
    if as_of is not None:
        # An as_of earlier than the capture date is a lag-gated read of the revised panel,
        # never a reconstruction of the initially filed vintage.
        metadata["as_of_precedes_capture"] = as_of < snapshot["snapshot_captured_at"][:10]
        if metadata["as_of_precedes_capture"]:
            metadata["vintage_note"] = (
                f"as_of={as_of} predates the panel captured at {snapshot['snapshot_captured_at']}; values are the "
                "revised RISVIEW panel gated by the +55-day publication lag, not the initial filings seen on that date."
            )
    if variant:
        metadata["variant"] = variant
    active_spec = SPECS[indicator_id]["variants"][variant] if variant else SPECS[indicator_id]
    display_hint = active_spec.get("display_hint")
    if display_hint is None and variant:
        display_hint = SPECS[indicator_id].get("display_hint")
    if display_hint is not None:
        metadata["display_hint"] = display_hint
    return indicator, metadata


def visible(history, as_of):
    """Apply the point-in-time rule: drop rows that were not yet published on as_of."""
    if as_of is None:
        return history
    return [row for row in history if row["available_from"] <= as_of]


@server.tool()
def list_indicators() -> list[dict]:
    """List US banking stress indicators with ID, name, units, frequency, variants and optional display hints."""
    fields = ("id", "name", "unit", "frequency")
    items = []
    for spec in SPECS.values():
        item = {field: spec[field] for field in fields} | {"variants": sorted(spec.get("variants", {}))}
        if "display_hint" in spec:
            item["display_hint"] = spec["display_hint"]
        items.append(item)
    return items


@server.tool()
def get_spec(indicator_id: str) -> dict:
    """Read a specification, including the formula, publication lag, pitfalls and source rights."""
    if indicator_id not in SPECS:
        raise ValueError(f"Unknown indicator: {indicator_id}")
    return SPECS[indicator_id]


@server.tool()
def get_latest(indicator_id: str, variant: str | None = None, as_of: str | None = None) -> dict:
    """Return the latest observation published on or before as_of (YYYY-MM-DD). as_of enforces the +55-day Call
    Report publication lag over FDIC's revised RISVIEW panel (vintage_mode in the response); it does not
    reconstruct initial-filing vintages. Omit it for the latest captured vintage."""
    indicator, metadata = read_indicator(indicator_id, variant, as_of)
    rows = visible(indicator["history"], as_of)
    if not rows:
        raise ValueError(f"{indicator_id} has no observation published on or before as_of={as_of}")
    return metadata | rows[-1]


@server.tool()
def get_history(
    indicator_id: str, start: str | None = None, end: str | None = None,
    variant: str | None = None, as_of: str | None = None,
) -> dict:
    """Read quarterly history with an optional named variant. start and end bound the inclusive report-date
    window; as_of (YYYY-MM-DD) drops observations whose available_from is later, applying the publication lag to
    the revised RISVIEW panel (vintage_mode and vintage_note describe what is and is not reconstructed)."""
    if start and end and start > end:
        raise ValueError("Start must be on or before end")
    indicator, metadata = read_indicator(indicator_id, variant, as_of)
    first = start if start is not None else metadata["snapshot_start"]
    last = end if end is not None else metadata["snapshot_end"]
    return metadata | {
        "observations": [row for row in visible(indicator["history"], as_of) if first <= row["date"] <= last]
    }


if __name__ == "__main__":
    server.run(transport="stdio")
