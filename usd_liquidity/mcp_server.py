
"""Serve local USD liquidity observations over MCP stdio."""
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
                    "start": DATE_ARGUMENT, "end": DATE_ARGUMENT,
                }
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
                if name == "get_history" and field in ("start", "end"):
                    raise ValueError(f"{field} must be a valid YYYY-MM-DD string") from None
                raise ValueError(f"Invalid arguments for {name}: {exc.message}") from None
            break
        return await super().call_tool(name, arguments)


server = StrictFastMCP("TailRegime USD Liquidity")
SPECS = load_specs()


def read_indicator(indicator_id, variant=None):
    if indicator_id not in SPECS:
        raise ValueError(f"Unknown indicator: {indicator_id}")
    if variant is not None and variant not in SPECS[indicator_id].get("variants", {}):
        raise ValueError(f"Unknown variant: {indicator_id}/{variant}")
    try:
        snapshot = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ValueError("Run usd_liquidity/refresh.py to build the local snapshot.") from None
    if snapshot.get("schema_version") != SNAPSHOT_VERSION:
        raise ValueError(
            f"Unsupported snapshot version; run usd_liquidity/refresh.py to build v{SNAPSHOT_VERSION}."
        )
    try:
        indicator = (snapshot.get("variants", {})[indicator_id][variant] if variant else
                     snapshot["indicators"][indicator_id])
    except KeyError:
        label = f"{indicator_id}/{variant}" if variant else indicator_id
        issue = snapshot.get("unavailable", {}).get(label, "no observations")
        raise ValueError(f"{label} unavailable in local snapshot: {issue}") from None
    metadata = {
        "id": indicator_id, "unit": indicator["unit"],
        "retrieved_at_utc": snapshot["retrieved_at_utc"],
        "snapshot_start": snapshot["start"], "snapshot_end": snapshot["end"],
    }
    if variant:
        metadata["variant"] = variant
    active_spec = SPECS[indicator_id]["variants"][variant] if variant else SPECS[indicator_id]
    display_hint = active_spec.get("display_hint")
    if display_hint is None and variant:
        display_hint = SPECS[indicator_id].get("display_hint")
    if display_hint is not None:
        metadata["display_hint"] = display_hint
    return indicator, metadata


@server.tool()
def list_indicators() -> list[dict]:
    """List USD liquidity indicators with ID, name, units, frequency, variants and optional display hints."""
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
    """Read a specification, including methods, primary and comparison sources."""
    if indicator_id not in SPECS:
        raise ValueError(f"Unknown indicator: {indicator_id}")
    return SPECS[indicator_id]


@server.tool()
def get_latest(indicator_id: str, variant: str | None = None) -> dict:
    """Return the latest observation. Use tga with variant=daily_close for Treasury DTS."""
    indicator, metadata = read_indicator(indicator_id, variant)
    return metadata | indicator["latest"]


@server.tool()
def get_history(
    indicator_id: str, start: str | None = None, end: str | None = None,
    variant: str | None = None,
) -> dict:
    """Read history with an optional named variant. Either inclusive date bound can be
    omitted. When supplied, start and end must be YYYY-MM-DD strings.
    """
    if start and end and start > end:
        raise ValueError("Start must be on or before end")
    indicator, metadata = read_indicator(indicator_id, variant)
    first = start if start is not None else metadata["snapshot_start"]
    last = end if end is not None else metadata["snapshot_end"]
    return metadata | {
        "observations": [row for row in indicator["history"] if first <= row["date"] <= last]
    }


if __name__ == "__main__":
    server.run(transport="stdio")
