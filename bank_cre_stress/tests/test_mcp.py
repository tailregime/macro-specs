
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

from mcp_server import SPECS, read_indicator, server, visible
from refresh import ROOT, SNAPSHOT_VERSION, load_specs, series_specs

OBS = {"date": "2026-09-30", "available_from": "2026-11-24", "value": 123.4, "n": 4200, "excluded": 34}
OLD = {"date": "2026-06-30", "available_from": "2026-08-24", "value": 110.0, "n": 4250, "excluded": 31}


def fixture_snapshot():
    return {
        "schema_version": SNAPSHOT_VERSION,
        "retrieved_at_utc": "2026-12-21T00:00:00+00:00",
        "snapshot_captured_at": "2026-12-21T00:00:00+00:00",
        "vintage_mode": "publication_lag_gated_revised_panel",
        "vintage_note": "as_of gates the +55-day publication lag over the revised RISVIEW panel; no archival reconstruction.",
        "start": OLD["date"], "end": OBS["date"],
        "source": {"provider": "fdic_bankfind", "endpoint": "https://api.fdic.gov/banks/financials",
                   "panel_units": "thousands_usd"},
        "risview_index": {"name": "risview_test", "created": "2026-11-19T16:41:28Z"},
        "publication_lag": {"available_from_rule": "report_date + 55 calendar days"},
        "indicators": {"us_banks_cre_to_capital_p90": {"unit": "percent", "latest": OBS, "history": [OLD, OBS]}},
        "variants": {"us_banks_cre_concentration_breach_share": {
            "asset_weighted": {"unit": "percent", "latest": OBS, "history": [OLD, OBS]}}},
        "unavailable": {"us_banks_noncurrent_cre_rate": "no quarter with a defined value"},
    }


class StrictMCPTests(unittest.IsolatedAsyncioTestCase):
    async def test_misspelled_and_malformed_arguments_are_rejected_before_reading_data(self):
        cases = (
            ("get_latest", {"indicator_id": "us_banks_cre_to_capital_p90", "varaint": "regional"}, "varaint"),
            ("get_history", {"indicator_id": "us_banks_cre_to_capital_p90", "start_date": "2026-09-30"}, "start_date"),
            ("list_indicators", {"unknown": True}, "unknown"),
            ("get_spec", {"indicator_id": "us_banks_cre_to_capital_p90", "extra": ""}, "extra"),
            ("get_history", {"indicator_id": "us_banks_cre_to_capital_p90", "as_of": "20261124"}, "as_of must be a valid YYYY-MM-DD string"),
            ("get_latest", {"indicator_id": "us_banks_cre_to_capital_p90", "as_of": 1797465600}, "as_of must be a valid YYYY-MM-DD string"),
            ("get_history", {"indicator_id": "us_banks_cre_to_capital_p90", "start": "2026-02-30"}, "start must be a valid YYYY-MM-DD string"),
            ("get_history", {"indicator_id": "us_banks_cre_to_capital_p90", "end": None}, "end must be a valid YYYY-MM-DD string"),
        )
        with patch("mcp_server.read_indicator") as read:
            for name, args, error in cases:
                with self.subTest(tool=name, args=args), self.assertRaisesRegex(ValueError, error):
                    await server.call_tool(name, args)
            read.assert_not_called()

    def test_visible_applies_the_publication_lag_rule(self):
        history = [OLD, OBS]
        self.assertEqual(visible(history, None), history)
        self.assertEqual(visible(history, "2026-08-23"), [])
        self.assertEqual(visible(history, "2026-09-30"), [OLD])
        self.assertEqual(visible(history, "2026-11-24"), history)

    def test_read_indicator_reports_unavailable_and_stale_snapshots(self):
        stale = Mock()
        stale.read_text.return_value = json.dumps({"schema_version": 0, "indicators": {}})
        with patch("mcp_server.SNAPSHOT", stale), self.assertRaisesRegex(
            ValueError, f"run bank_cre_stress/refresh.py to build v{SNAPSHOT_VERSION}"
        ):
            read_indicator("us_banks_cre_to_capital_p90")
        snapshot = Mock()
        snapshot.read_text.return_value = json.dumps(fixture_snapshot())
        with patch("mcp_server.SNAPSHOT", snapshot):
            with self.assertRaisesRegex(ValueError, "us_banks_noncurrent_cre_rate unavailable in local snapshot"):
                read_indicator("us_banks_noncurrent_cre_rate")
            with self.assertRaisesRegex(ValueError, "Unknown variant"):
                read_indicator("us_banks_cre_to_capital_p90", "no_such_variant")
            with self.assertRaisesRegex(ValueError, "Unknown indicator"):
                read_indicator("sofr")
            indicator, metadata = read_indicator("us_banks_cre_concentration_breach_share", "asset_weighted")
            # as_of reads must also use the fixture: a fresh clone has no gitignored local snapshot.
            _, before_capture = read_indicator("us_banks_cre_to_capital_p90", None, "2026-10-01")
            _, after_capture = read_indicator("us_banks_cre_to_capital_p90", None, "2027-01-01")
        self.assertEqual(indicator["latest"], OBS)
        self.assertEqual(metadata["variant"], "asset_weighted")
        self.assertEqual(metadata["risview_index"], {"name": "risview_test", "created": "2026-11-19T16:41:28Z"})
        self.assertEqual(metadata["vintage_mode"], "publication_lag_gated_revised_panel")
        self.assertEqual(metadata["snapshot_captured_at"], "2026-12-21T00:00:00+00:00")
        self.assertNotIn("as_of_precedes_capture", metadata)
        self.assertTrue(before_capture["as_of_precedes_capture"])
        self.assertIn("predates the panel captured at 2026-12-21", before_capture["vintage_note"])
        self.assertFalse(after_capture["as_of_precedes_capture"])
        self.assertEqual(metadata["available_from_rule"], "report_date + 55 calendar days")
        self.assertEqual(metadata["display_hint"], SPECS["us_banks_cre_concentration_breach_share"]["display_hint"])
        missing = Mock()
        missing.read_text.side_effect = FileNotFoundError()
        with patch("mcp_server.SNAPSHOT", missing), self.assertRaisesRegex(ValueError, "Run bank_cre_stress/refresh.py"):
            read_indicator("us_banks_cre_to_capital_p90")

    async def test_tools_return_history_latest_and_point_in_time_reads(self):
        snapshot = Mock()
        snapshot.read_text.return_value = json.dumps(fixture_snapshot())
        with patch("mcp_server.SNAPSHOT", snapshot):
            listed_blocks, listed_structured = await server.call_tool("list_indicators", {})
            listed = listed_structured["result"]
            self.assertEqual([json.loads(item.text) for item in listed_blocks], listed)
            self.assertEqual(len(listed), 6)
            self.assertEqual({item["id"] for item in listed}, set(SPECS))
            self.assertEqual(listed[0]["display_hint"], SPECS[listed[0]["id"]]["display_hint"])
            self.assertTrue(all(item["frequency"] == "quarterly" for item in listed))

            spec = json.loads((await server.call_tool("get_spec", {"indicator_id": "us_banks_cre_to_capital_p90"}))[0].text)
            self.assertEqual(spec["publication_lag"]["release_days_max"], 55)
            self.assertIn("look-ahead", " ".join(spec["pitfalls"]))

            latest = json.loads((await server.call_tool("get_latest", {"indicator_id": "us_banks_cre_to_capital_p90"}))[0].text)
            self.assertEqual((latest["date"], latest["value"], latest["available_from"]), ("2026-09-30", 123.4, "2026-11-24"))
            self.assertEqual((latest["excluded"], latest["vintage_mode"]), (34, "publication_lag_gated_revised_panel"))
            self.assertIn("revised RISVIEW panel", latest["vintage_note"])
            self.assertEqual(latest["risview_index"]["name"], "risview_test")
            self.assertEqual(latest["display_hint"]["reference_lines"], [{"value": 300, "label": "Interagency CRE supervisory threshold (300%)"}])

            history = json.loads((await server.call_tool(
                "get_history", {"indicator_id": "us_banks_cre_to_capital_p90", "start": "2026-07-01", "end": "2026-09-30"},
            ))[0].text)
            self.assertEqual(history["observations"], [OBS])
            pit = json.loads((await server.call_tool(
                "get_history", {"indicator_id": "us_banks_cre_to_capital_p90", "as_of": "2026-10-15"},
            ))[0].text)
            self.assertEqual(pit["observations"], [OLD])
            pit_latest = json.loads((await server.call_tool(
                "get_latest", {"indicator_id": "us_banks_cre_to_capital_p90", "as_of": "2026-10-15"},
            ))[0].text)
            self.assertEqual(pit_latest["value"], 110.0)
            # FastMCP wraps tool exceptions; the message survives for the client as an error result.
            with self.assertRaisesRegex(Exception, "no observation published on or before as_of=2026-01-01"):
                await server.call_tool("get_latest", {"indicator_id": "us_banks_cre_to_capital_p90", "as_of": "2026-01-01"})
            with self.assertRaisesRegex(Exception, "Start must be on or before end"):
                await server.call_tool("get_history", {"indicator_id": "us_banks_cre_to_capital_p90", "start": "2026-09-30",
                                                       "end": "2026-06-30"})
            variant = json.loads((await server.call_tool(
                "get_history", {"indicator_id": "us_banks_cre_concentration_breach_share", "variant": "asset_weighted",
                                "start": OBS["date"], "end": OBS["date"]},
            ))[0].text)
            self.assertEqual(variant["observations"], [OBS])
            self.assertEqual(variant["display_hint"], SPECS["us_banks_cre_concentration_breach_share"]["display_hint"])

    async def test_tool_schemas_expose_as_of_and_reject_extra_properties(self):
        tools = {tool.name: tool.inputSchema for tool in await server.list_tools()}
        self.assertEqual(set(tools), {"get_history", "get_latest", "get_spec", "list_indicators"})
        for name in ("get_history", "get_latest"):
            self.assertFalse(tools[name]["additionalProperties"])
            self.assertEqual(tools[name]["properties"]["as_of"]["pattern"], "^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
        self.assertEqual(set(tools["get_history"]["properties"]), {"indicator_id", "start", "end", "variant", "as_of"})
        self.assertEqual(set(tools["list_indicators"]["properties"]), set())


class MCPCheckCLITests(unittest.TestCase):
    def test_stdio_check_runs_against_a_fixture_snapshot(self):
        local = ROOT / "local"
        local.mkdir(exist_ok=True)
        fixture = local / "test_snapshot.json"
        fixture.write_text(json.dumps(fixture_snapshot()), encoding="utf-8")
        env = os.environ | {"BANK_CRE_SNAPSHOT": str(fixture)}

        def run(*args):
            return subprocess.run([sys.executable, str(ROOT / "check_mcp.py"), *args],
                                  capture_output=True, text=True, timeout=60, env=env, cwd=str(ROOT))

        probe = run("us_banks_cre_to_capital_p90")
        if probe.returncode != 0 and ("WinError 5" in probe.stderr or "PermissionError" in probe.stderr):
            self.skipTest("sandbox forbids child-process stdio pipes; run check_mcp.py outside the sandbox")
        cases = (
            (["us_banks_cre_to_capital_p90"], '"id": "us_banks_cre_to_capital_p90"'),
            ([], "SKIP us_banks_cre_breach_count"),
            (["us_banks_cre_concentration_breach_share", "--variant", "asset_weighted"], '"variant": "asset_weighted"'),
        )
        for args, snippet in cases:
            with self.subTest(args=args):
                result = run(*args)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn(snippet, result.stdout)
                self.assertIn('"display_hint":', result.stdout)
                self.assertIn(f"get_history {json.dumps([OBS])}", result.stdout)
                self.assertIn("Rejected invalid calls: 8/8", result.stdout)
                self.assertIn("as_of 2026-09-01 hides 2026-09-30; as_of 2026-11-24 shows it", result.stdout)
        result = run("us_banks_noncurrent_cre_rate")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unavailable in local snapshot", result.stdout + result.stderr)


class SpecExposureTests(unittest.TestCase):
    def test_server_exposes_every_spec_and_variant(self):
        specs = load_specs()
        self.assertEqual({indicator_id for indicator_id, _, _ in series_specs(specs)}, set(SPECS))
        for indicator_id, spec in specs.items():
            for variant in spec.get("variants", {}):
                self.assertIn(variant, spec["variants"])
        self.assertEqual(sum(len(s.get("variants", {})) for s in specs.values()), 11)


if __name__ == "__main__":
    unittest.main()
