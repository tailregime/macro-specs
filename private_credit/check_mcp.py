"""Exercise the private credit MCP server with the real SDK client and the local or frozen snapshot."""

import argparse
import asyncio
import json
import sys
from datetime import date, timedelta
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

HERE = Path(__file__).resolve().parent
INDICATOR = "private_credit_bdc_fv_to_cost"


def result_data(result):
    """Return the tool payload; list and dict tools wrap the value under "result" differently by SDK version."""
    if result.isError:
        raise RuntimeError(result.content[0].text)
    data = result.structuredContent if result.structuredContent is not None else json.loads(result.content[0].text)
    return data.get("result", data) if isinstance(data, dict) and set(data) == {"result"} else data


async def check_rejections(client):
    cases = (
        ("get_latest", {"indicator_id": INDICATOR, "asof": "2026-12-21"}, "asof"),
        ("get_history", {"indicator_id": INDICATOR, "start_date": "2026-01-01"}, "start_date"),
        ("get_history", {"indicator_id": INDICATOR, "start": 1797465600}, "start must be a valid YYYY-MM-DD string"),
        ("get_history", {"indicator_id": INDICATOR, "as_of": "2026-02-30"}, "as_of must be a valid YYYY-MM-DD string"),
        ("get_history", {"indicator_id": INDICATOR, "start": "2026-12-17", "end": "2026-12-16"}, "Start must be on or before end"),
        ("get_latest", {"indicator_id": "tga"}, "Unknown indicator"),
    )
    for name, arguments, expected in cases:
        result = await client.call_tool(name, arguments)
        assert result.isError and result.structuredContent is None, (name, arguments, result)
        message = result.content[0].text
        assert expected in message, message
        print(f"REJECT {name}: {message}")
    print(f"Rejected invalid calls: {len(cases)}/{len(cases)}")


async def check():
    command = StdioServerParameters(command=sys.executable, args=[str(HERE / "mcp_server.py")])
    async with stdio_client(command) as (reader, writer):
        async with ClientSession(reader, writer) as client:
            await client.initialize()
            tools = sorted(tool.name for tool in (await client.list_tools()).tools)
            assert tools == ["get_history", "get_latest", "get_spec", "list_indicators"], tools
            listed = result_data(await client.call_tool("list_indicators"))
            items = listed
            assert len(items) == 4, items
            print("tools", ", ".join(tools), "indicators", len(items))
            await check_rejections(client)
            spec = result_data(await client.call_tool("get_spec", {"indicator_id": INDICATOR}))
            assert "PSEC" in spec["publication_lag"] and spec["tag_dictionary"] == "tag_dictionary.json"
            latest = result_data(await client.call_tool("get_latest", {"indicator_id": INDICATOR}))
            print("get_latest", json.dumps({k: latest[k] for k in ("date", "filed", "value", "n_issuers", "snapshot_source")}))
            history = result_data(await client.call_tool("get_history", {
                "indicator_id": INDICATOR, "start": latest["date"], "end": latest["date"]}))
            assert history["observations"] and history["observations"][0].items() <= latest.items(), history
            # Point-in-time guard: one day before the last constituent files, the same quarter is
            # already served from the constituents that had filed (seven instead of eight), and one
            # day before the first constituent files the previous quarter is the latest visible.
            day_before = (date.fromisoformat(latest["filed"]) - timedelta(days=1)).isoformat()
            before = result_data(await client.call_tool("get_history", {"indicator_id": INDICATOR, "as_of": day_before}))
            assert before["as_of"] == day_before
            partial = before["observations"][-1]
            assert partial["date"] == latest["date"] and partial["n_issuers"] == latest["n_issuers"] - 1, partial
            assert partial["filed"] <= day_before and not partial["complete_basket"]
            print(f"as_of {day_before}: {partial['date']} from {partial['n_issuers']} issuers = {partial['value']:.2f}%")
            early = result_data(await client.call_tool("get_history", {"indicator_id": INDICATOR, "as_of": "2026-10-26"}))
            assert early["observations"][-1]["date"] < latest["date"], early
            print(f"as_of 2026-10-26: latest visible quarter {early['observations'][-1]['date']}")
            for item in items:
                row = result_data(await client.call_tool("get_latest", {"indicator_id": item["id"]}))
                assert row["filed"] <= row["as_of"] if "as_of" in row else True
                print(f"{item['id']}: {row['date']} filed {row['filed']} = {row['value']:.2f}%")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    asyncio.run(check())
