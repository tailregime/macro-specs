"""Serve the private credit BDC regime indicators over MCP stdio with point-in-time guards.

Every data tool filters observations on the SEC `filed` date, so an `as_of` query never
returns a quarter that had not been filed on that date.
"""

import json
from pathlib import Path
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from jsonschema import Draft202012Validator, FormatChecker, ValidationError
from mcp.server.fastmcp import FastMCP

from private_credit.analysis import observations
from private_credit.refresh import basket_as_of, load_snapshot, validate_specs

DATE_ARGUMENT = {"type": "string", "format": "date", "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}$"}
INDICATORS = ("private_credit_bdc_fv_to_cost", "private_credit_bdc_pik_share",
              "private_credit_bdc_unrealized_depreciation_rate", "private_credit_bdc_debt_to_nav")


class StrictFastMCP(FastMCP):
    async def list_tools(self):
        tools = []
        for tool in await super().list_tools():
            schema = tool.inputSchema | {"additionalProperties": False}
            if tool.name == "get_history":
                schema["properties"] = schema["properties"] | {"start": DATE_ARGUMENT, "end": DATE_ARGUMENT}
            if tool.name in {"get_history", "get_latest"}:
                schema["properties"] = schema["properties"] | {"as_of": DATE_ARGUMENT}
            tools.append(tool.model_copy(update={"inputSchema": schema}))
        return tools

    async def call_tool(self, name, arguments):
        for tool in await self.list_tools():
            if tool.name != name:
                continue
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


server = StrictFastMCP("TailRegime Private Credit BDC")
SPECS = validate_specs()


def read_indicator(indicator_id, as_of):
    """Rebuild the basket as of the cutoff from every vintage record filed by that date."""
    if indicator_id not in SPECS:
        raise ValueError(f"Unknown indicator: {indicator_id}")
    snapshot, path = load_snapshot()
    cutoff = as_of or snapshot["as_of"]
    if cutoff > snapshot["as_of"]:
        raise ValueError(f"as_of {cutoff} is after the snapshot cutoff {snapshot['as_of']}; refresh the snapshot first.")
    metadata = {
        "id": indicator_id, "unit": "percent", "frequency": "fiscal_quarter",
        "snapshot_source": path.name, "snapshot_as_of": snapshot["as_of"], "as_of": cutoff,
        "min_issuers": snapshot.get("min_issuers", 4),
        "publication_lag": SPECS[indicator_id]["publication_lag"],
    }
    series = basket_as_of(snapshot, cutoff)
    rows = [row for row in observations(series)[indicator_id] if row["sufficient_coverage"]]
    return metadata, rows


@server.tool()
def list_indicators() -> list[dict]:
    """List the four private credit BDC regime indicators with name, universe and units."""
    return [
        {"id": spec["id"], "name": spec["name"], "unit": "percent", "frequency": spec["frequency"],
         "universe": spec["universe"]}
        for spec in SPECS.values()
    ]


@server.tool()
def get_spec(indicator_id: str) -> dict:
    """Read a specification including formula, publication lag, pitfalls and sources."""
    if indicator_id not in SPECS:
        raise ValueError(f"Unknown indicator: {indicator_id}")
    return SPECS[indicator_id]


@server.tool()
def get_latest(indicator_id: str, as_of: str | None = None) -> dict:
    """Return the latest observation filed on or before as_of (YYYY-MM-DD). Default: the snapshot cutoff."""
    metadata, rows = read_indicator(indicator_id, as_of)
    if not rows:
        raise ValueError(f"{indicator_id} has no observation filed by {metadata['as_of']}")
    return metadata | rows[-1]


@server.tool()
def get_history(
    indicator_id: str, start: str | None = None, end: str | None = None, as_of: str | None = None,
) -> dict:
    """Read observations by period-end date within inclusive start/end bounds (YYYY-MM-DD),
    keeping only quarters filed on or before as_of. Either bound can be omitted."""
    if start and end and start > end:
        raise ValueError("Start must be on or before end")
    metadata, rows = read_indicator(indicator_id, as_of)
    first, last = start or "0000-00-00", end or "9999-12-31"
    return metadata | {"observations": [row for row in rows if first <= row["date"] <= last]}


if __name__ == "__main__":
    server.run(transport="stdio")
