"""Offline contract and MCP boundary tests."""
import asyncio
from decimal import Decimal
import json
import subprocess
import sys
from threading import Event
import time

import pytest
from jsonschema import Draft202012Validator

import mcp_server as api
import render_skill
from render_skill import MODULES, ROOT, SKILL, catalog, render
import snapshots


def call(server, method, **args):
    content = asyncio.run(server.call_tool(method, args))
    return json.loads(content[0].text)


def test_skill_bytes_and_clean_directory(tmp_path):
    assert render() == SKILL.read_bytes()
    standalone = tmp_path / "SKILL.md"
    standalone.write_bytes(SKILL.read_bytes())
    script = "from pathlib import Path; print(Path('SKILL.md').read_text(encoding='utf8'))"
    output = subprocess.check_output([sys.executable, "-I", "-S", "-X", "utf8", "-c", script], cwd=tmp_path)
    for key in catalog():
        assert f"| {key} |".encode() in output


def test_contract():
    schema = json.loads((ROOT / "contracts/indicator.schema.json").read_bytes())
    validator = Draft202012Validator(schema)
    for module in MODULES:
        local = json.loads((ROOT / module / "indicator.schema.json").read_bytes())
        assert local["properties"]["pit_profile"] == schema["properties"]["pit_profile"]
    spec = catalog()["net_liquidity"][1]
    for bad in ({"typical_lag_days": -1}, {"revision_risk": "medium"}, {"revision_note": " "}):
        assert not validator.is_valid(spec | {"pit_profile": spec["pit_profile"] | bad})


def test_catalog_and_sources():
    server = api.build_server()
    assert {t.name for t in asyncio.run(server.list_tools())} == {
        "list_indicators", "get_indicator_spec", "get_latest_snapshot", "evaluate_regime"}
    data = call(server, "list_indicators")
    assert len(data["indicators"]) == len(data["meta"]["sources"]) == 37
    for key, source in data["meta"]["sources"].items():
        assert source["urls"] and source["release_timing"], key
        assert call(server, "get_indicator_spec", indicator_id=key)["meta"]["sources"] == {key: source}
    subset = api.build_server(["private_credit"])
    assert len(call(subset, "list_indicators")["indicators"]) == 4
    assert call(subset, "get_indicator_spec", indicator_id="sofr")["status"] == "unknown"
    rows = call(subset, "get_latest_snapshot")["indicators"]
    assert all(row["filed"] <= row["snapshot_as_of"] for row in rows.values())


@pytest.mark.parametrize("value,expected", [(299, "below"), (300, "equal"), (301, "above"),
                                             (None, "unknown"), (float("nan"), "unknown")])
def test_threshold(monkeypatch, value, expected):
    key = "us_banks_cre_to_capital_p90"
    monkeypatch.setattr(api, "load_rows", lambda _: {key: [{"value": value, "available_from": "2020-01-01"}]})
    result = call(api.build_server(["bank_cre_stress"]), "evaluate_regime", indicator_id=key, threshold=300)
    assert result["regime"] == expected
    assert result["meta"]["sources"][key]["pit_profile"]["typical_lag_days"] == 55
    assert "Revised" in result["indicators"][key]["warning"]
    json.dumps(result, allow_nan=False)


def test_deadline_and_partial_success(monkeypatch):
    release = Event()

    def read(module):
        if module == "usd_liquidity":
            release.wait(30)
        return {"nyfed_pd_treasury_fails": [{"value": 0, "available_at": "2020-01-01"}]}

    monkeypatch.setattr(api, "load_rows", read)
    server = api.build_server(["usd_liquidity", "dealer_plumbing"])
    start = time.monotonic()
    try:
        rows = call(server, "get_latest_snapshot")["indicators"]
        assert 9.9 <= time.monotonic() - start < 13
        assert rows["sofr"]["status"] == "timeout"
        assert rows["nyfed_pd_treasury_fails"]["value"] == 0
    finally:
        release.set()


def test_drivers_through_public_files(tmp_path, monkeypatch):
    monkeypatch.setattr(snapshots, "ROOT", tmp_path)
    usd = tmp_path / "usd_liquidity/local/snapshot.json"
    usd.parent.mkdir(parents=True)
    series = {"fed_assets": [100, 103], "tga": [5, 7], "on_rrp": [3, 2], "net_liquidity": [92, 94],
              "sofr": [4.1, 4.17], "iorb": [4, 4.05], "sofr_iorb": [10, 12]}
    histories = {k: {"history": [{"date": d, "value": x} for d, x in zip(["2025-01-08", "2025-01-15"], v)]}
                 for k, v in series.items()}
    usd.write_text(json.dumps({"schema_version": 2, "indicators": histories}))
    ai = tmp_path / "ai_capex_credit/outputs/research.json"
    ai.parent.mkdir(parents=True)
    groups = {f"2025-Q{n}": {"big5": {"filed": date, "fcf_usd": 5 * (ocf - capex)},
                             "issuers": {k: {"ocf_usd": ocf, "capex_usd": capex}
                                         for k in ("ORCL", "MSFT", "AMZN", "META", "GOOGL")}}
              for n, date, ocf, capex in [(1, "2025-05-01", 10, 5), (2, "2025-08-01", 11, 8)]}
    ai.write_text(json.dumps({"cloud_groups": groups}))
    server = api.build_server(["usd_liquidity", "ai_capex_credit"])
    result = call(server, "get_latest_snapshot")
    for key, expected in {"net_liquidity": [3, -2, 1], "sofr_iorb": [7, -5],
                          "hyperscaler_fcf": [5, -15]}.items():
        drivers = result["indicators"][key]["change_drivers"]
        values = list(map(Decimal, drivers["contributions"].values()))
        assert values == expected
        assert sum(values) == Decimal(drivers["total_change"]) == sum(expected)
    del histories["tga"]
    usd.write_text(json.dumps({"schema_version": 2, "indicators": histories}))
    assert call(server, "get_latest_snapshot")["indicators"]["net_liquidity"]["change_drivers"] is None


def test_no_tracked_raw_cache():
    assert not subprocess.check_output(["git", "ls-files", "-ci", "--exclude-standard"], cwd=ROOT)
    for module in MODULES:
        assert subprocess.run(["git", "check-ignore", "-q", f"{module}/local/probe.json"], cwd=ROOT).returncode == 0

def test_stdio_selected_catalog(tmp_path):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    async def check():
        params = StdioServerParameters(command=sys.executable, cwd=str(tmp_path),
                                       args=[str(ROOT / "mcp_server.py"), "--modules", "usd_liquidity,private_credit"])
        async with stdio_client(params) as streams, ClientSession(*streams) as client:
            await client.initialize()
            response = await client.call_tool("list_indicators", {})
            assert not response.isError
            assert len(json.loads(response.content[0].text)["indicators"]) == 17

    asyncio.run(asyncio.wait_for(check(), 45))


@pytest.mark.parametrize("module,key,field,period,release", [
    ("dealer_plumbing", "treasury_auction_dealer_share", "available_at", "2025-11-30", "2025-12-25"),
    ("bank_cre_stress", "us_banks_cre_to_capital_p90", "available_from", "2025-09-30", "2025-11-24"),
])
@pytest.mark.parametrize("fallback", [False, True])
def test_publication_gate(monkeypatch, tmp_path, module, key, field, period, release, fallback):
    monkeypatch.setattr(snapshots, "ROOT", tmp_path)
    path = tmp_path / module / "local/snapshot.json"
    path.parent.mkdir(parents=True)
    history = [{"date": period, field: release, "value": 310}]
    if fallback:
        history.insert(0, {"date": "2025-06-30", field: "2025-08-24", "value": 290})
    path.write_text(json.dumps({"schema_version": 2, "indicators": {key: {"history": history}}}))
    server = api.build_server([module])
    for method, args in (("get_latest_snapshot", {}), ("evaluate_regime", {"threshold": 300})):
        result = call(server, method, indicator_id=key, as_of=release + "T07:59:59+08:00", **args)
        assert result["meta"]["pending_publication"] == [key]
        row = result["indicators"][key]
        assert row["status"] == ("ok" if fallback else "pending_publication")
        assert row.get("value") == (290 if fallback else None)
        assert row.get("date") != period
        if args:
            assert result["regime"] == ("below" if fallback else "unknown")
        visible = call(server, method, indicator_id=key, as_of=release + "T00:00:00Z", **args)
        assert visible["meta"]["pending_publication"] == []
        assert visible["indicators"][key]["value"] == 310
        if args:
            assert visible["regime"] == "above"


def test_default_cutoff_and_joint_gates(monkeypatch):
    key = "treasury_auction_dealer_share"
    row = {"value": 310, "available_at": "2020-01-01", "available_from": "2099-01-01T15:00:00-05:00"}
    monkeypatch.setattr(api, "load_rows", lambda _: {key: [row]})
    server = api.build_server(["dealer_plumbing"])
    for cutoff in (None, "2099-01-01T19:59:59Z"):
        result = call(server, "evaluate_regime", indicator_id=key, threshold=300, as_of=cutoff)
        assert result["regime"] == "unknown"
    assert call(server, "evaluate_regime", indicator_id=key, threshold=300,
                as_of="2099-01-01T20:00:00Z")["regime"] == "above"
    del row["available_at"]
    assert call(server, "get_latest_snapshot", indicator_id=key)["indicators"][key]["status"] == "invalid"


def test_auction_lineage(monkeypatch):
    monkeypatch.setattr(api, "load_rows", lambda _: {})
    server = api.build_server(["dealer_plumbing"])
    endpoints = {"https://home.treasury.gov/data/investor-class-auction-allotments",
                 "https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v1/accounting/od/auctions_query"}
    for key in ("treasury_auction_bid_to_cover", "treasury_auction_dealer_share"):
        for method, args in (("list_indicators", {}), ("get_indicator_spec", {"indicator_id": key}),
                             ("get_latest_snapshot", {}), ("evaluate_regime", {"indicator_id": key, "threshold": 1})):
            assert endpoints <= set(call(server, method, **args)["meta"]["sources"][key]["urls"])


def test_skill_tracks_publication_lag(monkeypatch):
    specs = catalog()
    monkeypatch.setattr(render_skill, "catalog", lambda: specs)
    specs["treasury_auction_dealer_share"][1]["pit_profile"]["typical_lag_days"] += 1
    assert render() != SKILL.read_bytes()
