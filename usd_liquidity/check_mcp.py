
"""Exercise the server using the real MCP Python SDK client and local snapshot."""
import argparse
import asyncio
import json
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from refresh import ROOT


def result_data(result):
    if result.isError:
        raise RuntimeError(result.content[0].text)
    if result.structuredContent is not None:
        return result.structuredContent
    return json.loads(result.content[0].text)


async def check_rejections(client):
    cases = (
        ("get_latest", {"indicator_id": "tga", "varaint": "daily_close"}, "varaint"),
        ("get_history", {"indicator_id": "sofr", "start_date": "2026-12-17", "end": "2026-12-17"}, "start_date"),
        ("get_history", {"indicator_id": "sofr", "start": 1797465600}, "start must be a valid YYYY-MM-DD string"),
        ("get_history", {"indicator_id": "sofr", "end": "1797465600"}, "end must be a valid YYYY-MM-DD string"),
        ("get_history", {"indicator_id": "sofr", "start": "2026-12-17T00:00:00+00:00"}, "start must be a valid YYYY-MM-DD string"),
        ("get_history", {"indicator_id": "sofr", "end": "2026-02-30"}, "end must be a valid YYYY-MM-DD string"),
        ("get_history", {"indicator_id": "sofr", "start": None}, "start must be a valid YYYY-MM-DD string"),
    )
    for name, arguments, expected in cases:
        result = await client.call_tool(name, arguments)
        assert result.isError and result.structuredContent is None, (name, arguments, result)
        assert len(result.content) == 1 and result.content[0].type == "text", result
        message = result.content[0].text
        assert expected in message, message
        print(f"REJECT {name}: {message}")
    print(f"Rejected invalid calls: {len(cases)}/{len(cases)}")


async def optional_latest(client, indicator_id, variant=None):
    args = {"indicator_id": indicator_id}
    label = indicator_id
    if variant is not None:
        args["variant"] = variant
        label = f"{indicator_id}/{variant}"

    result = await client.call_tool("get_latest", args)
    unavailable = f"Error executing tool get_latest: {label} unavailable in local snapshot: "
    if (result.isError and result.structuredContent is None and len(result.content) == 1
            and result.content[0].type == "text" and result.content[0].text.startswith(unavailable)):
        print(f"SKIP {label}")
        return None
    return result_data(result)


async def check(indicator_id=None, variant=None):
    check_samples = indicator_id is None and variant is None
    if indicator_id is None:
        indicator_id = "standing_repo"
    command = StdioServerParameters(command=sys.executable, args=[str(ROOT / "mcp_server.py")])
    async with stdio_client(command) as (reader, writer):
        async with ClientSession(reader, writer) as client:
            await client.initialize()
            tool_names = sorted(tool.name for tool in (await client.list_tools()).tools)
            assert tool_names == ["get_history", "get_latest", "get_spec", "list_indicators"]
            listed = result_data(await client.call_tool("list_indicators"))
            items = listed["result"]
            assert len(items) == 13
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
            assert history["observations"] == [{"date": latest["date"], "value": latest["value"]}]
            active_spec = spec["variants"][variant] if variant is not None else spec
            expected_hint = active_spec.get("display_hint", spec.get("display_hint"))
            if expected_hint is not None:
                listed_by_id = {item["id"]: item for item in items}
                if "display_hint" in spec:
                    assert listed_by_id[indicator_id].get("display_hint") == spec["display_hint"]
                assert latest.get("display_hint") == expected_hint
                assert history.get("display_hint") == expected_hint
            print("get_latest", json.dumps(latest))
            print("get_history", json.dumps(history["observations"]))

            if check_samples:
                daily = await optional_latest(client, "tga", "daily_close")
                if daily is not None:
                    assert daily["id"] == "tga" and daily["variant"] == "daily_close"
                    print("get_latest daily_close", json.dumps(daily))
                sofr = await optional_latest(client, "sofr")
                if sofr is not None:
                    same_day = result_data(await client.call_tool("get_history", {
                        "indicator_id": "sofr", "start": sofr["date"], "end": sofr["date"],
                    }))
                    assert same_day["observations"] == [{"date": sofr["date"], "value": sofr["value"]}]
                    print("get_history same-day SOFR", json.dumps(same_day["observations"]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("indicator_id", nargs="?", help="indicator to check (default: standing_repo with sample probes)")
    parser.add_argument("--variant")
    args = parser.parse_args()
    asyncio.run(check(args.indicator_id, args.variant))
