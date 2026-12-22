
"""Exercise the server using the real MCP Python SDK client and local snapshot."""
import argparse
import asyncio
import json
import os
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from refresh import ROOT, load_specs

EXPECTED_TOOLS = ["get_history", "get_latest", "get_spec", "list_indicators"]


def result_data(result):
    if result.isError:
        raise RuntimeError(result.content[0].text)
    if result.structuredContent is not None:
        return result.structuredContent
    return json.loads(result.content[0].text)


async def check_rejections(client):
    cases = (
        ("get_latest", {"indicator_id": "us_banks_cre_to_capital_p90", "varaint": "regional"}, "varaint"),
        ("get_history", {"indicator_id": "us_banks_noncurrent_cre_rate", "start_date": "2026-09-30"}, "start_date"),
        ("get_history", {"indicator_id": "us_banks_noncurrent_cre_rate", "start": 1797465600}, "start must be a valid YYYY-MM-DD string"),
        ("get_history", {"indicator_id": "us_banks_noncurrent_cre_rate", "end": "2026-02-30"}, "end must be a valid YYYY-MM-DD string"),
        ("get_history", {"indicator_id": "us_banks_noncurrent_cre_rate", "as_of": "2026-11-24T00:00:00"}, "as_of must be a valid YYYY-MM-DD string"),
        ("get_latest", {"indicator_id": "us_banks_noncurrent_cre_rate", "as_of": None}, "as_of must be a valid YYYY-MM-DD string"),
        ("list_indicators", {"unknown": True}, "unknown"),
        ("get_spec", {"indicator_id": "us_banks_noncurrent_cre_rate", "extra": ""}, "extra"),
    )
    for name, arguments, expected in cases:
        result = await client.call_tool(name, arguments)
        assert result.isError and result.structuredContent is None, (name, arguments, result)
        assert len(result.content) == 1 and result.content[0].type == "text", result
        message = result.content[0].text
        assert expected in message, message
        print(f"REJECT {name}: {message}")
    print(f"Rejected invalid calls: {len(cases)}/{len(cases)}")


async def optional_latest(client, indicator_id, variant=None, **extra):
    args = {"indicator_id": indicator_id} | extra
    name = indicator_id
    if variant is not None:
        args["variant"] = variant
        name = f"{indicator_id}/{variant}"
    result = await client.call_tool("get_latest", args)
    unavailable = f"Error executing tool get_latest: {name} unavailable in local snapshot: "
    if (result.isError and result.structuredContent is None and len(result.content) == 1
            and result.content[0].type == "text" and result.content[0].text.startswith(unavailable)):
        print(f"SKIP {name}")
        return None
    return result_data(result)


async def check(indicator_id=None, variant=None):
    check_samples = indicator_id is None and variant is None
    if indicator_id is None:
        indicator_id = "us_banks_cre_to_capital_p90"
    command = StdioServerParameters(command=sys.executable, args=[str(ROOT / "mcp_server.py")], env=dict(os.environ))
    async with stdio_client(command) as (reader, writer):
        async with ClientSession(reader, writer) as client:
            await client.initialize()
            tool_names = sorted(tool.name for tool in (await client.list_tools()).tools)
            assert tool_names == EXPECTED_TOOLS, tool_names
            listed = result_data(await client.call_tool("list_indicators"))
            items = listed["result"]
            assert len(items) == len(load_specs()), (len(items), len(load_specs()))
            print("tools", ", ".join(tool_names), "indicators", len(items))
            await check_rejections(client)
            spec = result_data(await client.call_tool("get_spec", {"indicator_id": indicator_id}))
            args = {"indicator_id": indicator_id}
            if variant is not None:
                assert variant in spec["variants"]
                args["variant"] = variant
            latest = result_data(await client.call_tool("get_latest", args))
            history = result_data(await client.call_tool("get_history", {
                **args, "start": latest["date"], "end": latest["date"],
            }))
            assert spec["id"] == latest["id"] == indicator_id
            assert history["observations"] == [{"date": latest["date"], "available_from": latest["available_from"],
                                                "value": latest["value"], "n": latest["n"],
                                                "excluded": latest["excluded"]}]
            assert latest["vintage_mode"] == "publication_lag_gated_revised_panel" and latest["risview_index"]["name"]
            active_spec = spec["variants"][variant] if variant is not None else spec
            expected_hint = active_spec.get("display_hint", spec.get("display_hint"))
            if expected_hint is not None:
                listed_by_id = {item["id"]: item for item in items}
                if "display_hint" in spec:
                    assert listed_by_id[indicator_id].get("display_hint") == spec["display_hint"]
                assert latest.get("display_hint") == expected_hint
                assert history.get("display_hint") == expected_hint
            assert latest["available_from"] > latest["date"]
            print("get_latest", json.dumps(latest))
            print("get_history", json.dumps(history["observations"]))

            # Point-in-time read: an as_of before the publication date hides the observation.
            before = (latest["date"][:8] + "01")
            stale = result_data(await client.call_tool("get_history", {
                **args, "start": latest["date"], "end": latest["date"], "as_of": before,
            }))
            assert stale["observations"] == [], stale
            published = result_data(await client.call_tool("get_history", {
                **args, "start": latest["date"], "end": latest["date"], "as_of": latest["available_from"],
            }))
            assert len(published["observations"]) == 1, published
            print(f"as_of {before} hides {latest['date']}; as_of {latest['available_from']} shows it")

            if check_samples:
                regional = await optional_latest(client, "us_banks_cre_concentration_breach_share", "asset_weighted")
                if regional is not None:
                    assert regional["id"] == "us_banks_cre_concentration_breach_share"
                    assert regional["variant"] == "asset_weighted"
                    print("get_latest asset_weighted", json.dumps(regional))
                counts = await optional_latest(client, "us_banks_cre_breach_count")
                if counts is not None:
                    assert counts["unit"] == "count"
                    print("get_latest count", json.dumps(counts))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("indicator_id", nargs="?", help="indicator to check (default: p90 with sample probes)")
    parser.add_argument("--variant")
    args = parser.parse_args()
    asyncio.run(check(args.indicator_id, args.variant))
