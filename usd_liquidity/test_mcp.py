
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from mcp_server import SPECS, read_indicator, server
from refresh import ROOT, SNAPSHOT_VERSION


class StrictMCPTests(unittest.IsolatedAsyncioTestCase):
    async def test_misspelled_arguments_are_rejected_before_reading_data(self):
        cases = (
            ("get_latest", {"indicator_id": "tga", "varaint": "daily_close"}, "varaint"),
            ("get_history", {"indicator_id": "sofr", "start_date": "2026-12-17", "end": "2026-12-17"}, "start_date"),
            ("list_indicators", {"unknown": True}, "unknown"),
            ("get_spec", {"indicator_id": "sofr", "extra": ""}, "extra"),
        )
        with patch("mcp_server.read_indicator") as read:
            for name, args, error in cases:
                with self.subTest(tool=name), self.assertRaisesRegex(ValueError, error):
                    await server.call_tool(name, args)
            read.assert_not_called()

    async def test_date_requires_canonical_valid_string(self):
        invalid = (1797465600, "1797465600", "2026-12-17T00:00:00+00:00",
                   "2026-12-17T00:00:00", "20261217", "2026-2-03", "2026-02-30",
                   "2026-12-17\n", True, None)
        with patch("mcp_server.read_indicator") as read:
            for field in ("start", "end"):
                for value in invalid:
                    with self.subTest(field=field, value=value), self.assertRaisesRegex(
                        ValueError, f"{field} must be a valid YYYY-MM-DD string"
                    ):
                        await server.call_tool("get_history", {"indicator_id": "sofr", field: value})
            read.assert_not_called()

    async def test_valid_variant_and_history_call_return_expected_rows(self):
        data = {
            "unit": "usd_billion",
            "latest": {"date": "2026-12-17", "value": 902.93},
            "history": [{"date": "2026-12-16", "value": 924.399},
                        {"date": "2026-12-17", "value": 902.93}],
        }
        metadata = {"id": "tga", "variant": "daily_close", "unit": "usd_billion",
                    "snapshot_start": "2026-12-16", "snapshot_end": "2026-12-17"}
        args = {"indicator_id": "tga", "variant": "daily_close"}
        with patch("mcp_server.read_indicator", return_value=(data, metadata)) as read:
            latest = await server.call_tool("get_latest", args)
            history = await server.call_tool(
                "get_history", args | {"start": "2026-12-17", "end": "2026-12-17"},
            )
        self.assertEqual(json.loads(latest[0].text)["value"], 902.93)
        self.assertEqual(json.loads(history[0].text)["observations"], [data["latest"]])
        self.assertEqual([call.args for call in read.call_args_list], [("tga", "daily_close")] * 2)

    def test_stale_snapshot_version_is_rejected(self):
        stale = Mock()
        stale.read_text.return_value = json.dumps({"schema_version": 1, "indicators": {}})
        with patch("mcp_server.SNAPSHOT", stale), self.assertRaisesRegex(
            ValueError, f"run usd_liquidity/refresh.py to build v{SNAPSHOT_VERSION}"
        ):
            read_indicator("tga")

    async def test_display_hint_exposed_across_tools_without_altering_numeric_values(self):
        sofr_obs = {"date": "2026-12-17", "value": 2.0}
        tga_obs = {"date": "2026-12-17", "value": 902.93}
        snapshot = {
            "schema_version": SNAPSHOT_VERSION,
            "retrieved_at_utc": "2026-12-20T00:00:00Z",
            "start": "2026-12-17",
            "end": "2026-12-17",
            "indicators": {
                "sofr_iorb": {"unit": "basis_points", "latest": sofr_obs, "history": [sofr_obs]},
            },
            "variants": {
                "tga": {"daily_close": {"unit": "usd_billion", "latest": tga_obs, "history": [tga_obs]}},
            },
            "unavailable": {},
        }
        mock_snapshot = Mock()
        mock_snapshot.read_text.return_value = json.dumps(snapshot)

        listed_blocks, listed_structured = await server.call_tool("list_indicators", {})
        listed = listed_structured["result"]
        self.assertEqual([json.loads(item.text) for item in listed_blocks], listed)
        self.assertEqual(len(listed), 13)
        for item in listed:
            self.assertEqual(item["display_hint"], SPECS[item["id"]]["display_hint"])

        spec = json.loads((await server.call_tool("get_spec", {"indicator_id": "sofr_iorb"}))[0].text)
        self.assertEqual(spec["display_hint"], SPECS["sofr_iorb"]["display_hint"])
        self.assertEqual(spec["display_hint"]["reference_lines"], [{"value": 0, "label": "Parity (SOFR = IORB)"}])

        with patch("mcp_server.SNAPSHOT", mock_snapshot):
            latest = json.loads((await server.call_tool("get_latest", {"indicator_id": "sofr_iorb"}))[0].text)
            history = json.loads((await server.call_tool(
                "get_history", {"indicator_id": "sofr_iorb", "start": "2026-12-17", "end": "2026-12-17"},
            ))[0].text)
            tga_latest = json.loads((await server.call_tool(
                "get_latest", {"indicator_id": "tga", "variant": "daily_close"},
            ))[0].text)
            tga_history = json.loads((await server.call_tool(
                "get_history", {"indicator_id": "tga", "variant": "daily_close", "start": "2026-12-17", "end": "2026-12-17"},
            ))[0].text)

        self.assertEqual((latest["date"], latest["value"]), ("2026-12-17", 2.0))
        self.assertEqual(latest["display_hint"], SPECS["sofr_iorb"]["display_hint"])
        self.assertEqual(history["observations"], [sofr_obs])
        self.assertEqual(history["display_hint"], SPECS["sofr_iorb"]["display_hint"])

        self.assertEqual((tga_latest["date"], tga_latest["value"]), ("2026-12-17", 902.93))
        self.assertEqual(tga_latest["display_hint"], SPECS["tga"]["variants"]["daily_close"]["display_hint"])
        self.assertEqual(tga_history["observations"], [tga_obs])
        self.assertEqual(tga_history["display_hint"], SPECS["tga"]["variants"]["daily_close"]["display_hint"])
        self.assertNotEqual(tga_latest["display_hint"]["compare_hint"], SPECS["tga"]["display_hint"]["compare_hint"])


class MCPCheckCLITests(unittest.TestCase):
    def test_partial_snapshot_runs_selected_read_and_all_rejections_over_stdio(self):
        observation = {"date": "2026-12-18", "value": 1.002}
        snapshot = {
            "schema_version": SNAPSHOT_VERSION,
            "retrieved_at_utc": "2026-12-20T00:00:00Z",
            "start": observation["date"],
            "end": observation["date"],
            "indicators": {"standing_repo": {
                "unit": "usd_billion", "latest": observation, "history": [observation],
            }},
            "variants": {},
            "unavailable": {"tga/daily_close": "no observations", "sofr": "no observations"},
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "usd_liquidity"
            shutil.copytree(ROOT, root, ignore=shutil.ignore_patterns("local", "__pycache__"))
            (root / "local").mkdir()
            (root / "local" / "snapshot.json").write_text(json.dumps(snapshot), encoding="utf-8")
            for args in (["standing_repo"], []):
                with self.subTest(args=args):
                    result = subprocess.run(
                        [sys.executable, str(root / "check_mcp.py"), *args],
                        capture_output=True, text=True, timeout=30,
                    )
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertIn('"id": "standing_repo"', result.stdout)
                    self.assertIn('"display_hint":', result.stdout)
                    self.assertIn(f"get_history {json.dumps([observation])}", result.stdout)
                    self.assertEqual(result.stdout.count("REJECT "), 7)
                    self.assertIn("Rejected invalid calls: 7/7", result.stdout)
                    skips = [line for line in result.stdout.splitlines() if line.startswith("SKIP ")]
                    self.assertEqual(skips, [] if args else ["SKIP tga/daily_close", "SKIP sofr"])

    def test_stdio_check_verifies_display_hint_on_spread_and_variant(self):
        sofr_obs = {"date": "2026-12-18", "value": 2.5}
        tga_obs = {"date": "2026-12-18", "value": 815.4}
        snapshot = {
            "schema_version": SNAPSHOT_VERSION,
            "retrieved_at_utc": "2026-12-20T00:00:00Z",
            "start": "2026-12-18",
            "end": "2026-12-18",
            "indicators": {
                "sofr_iorb": {"unit": "basis_points", "latest": sofr_obs, "history": [sofr_obs]},
            },
            "variants": {
                "tga": {"daily_close": {"unit": "usd_billion", "latest": tga_obs, "history": [tga_obs]}},
            },
            "unavailable": {},
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "usd_liquidity"
            shutil.copytree(ROOT, root, ignore=shutil.ignore_patterns("local", "__pycache__"))
            (root / "local").mkdir()
            (root / "local" / "snapshot.json").write_text(json.dumps(snapshot), encoding="utf-8")
            for args, expected_obs, expected_snippet in (
                (["sofr_iorb"], sofr_obs, '"Parity (SOFR = IORB)"'),
                (["tga", "--variant", "daily_close"], tga_obs, "not directly interchangeable with H.4.1 weekly average."),
            ):
                with self.subTest(args=args):
                    result = subprocess.run(
                        [sys.executable, str(root / "check_mcp.py"), *args],
                        capture_output=True, text=True, timeout=30,
                    )
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertIn('"display_hint":', result.stdout)
                    self.assertIn(expected_snippet, result.stdout)
                    self.assertIn(f"get_history {json.dumps([expected_obs])}", result.stdout)


if __name__ == "__main__":
    unittest.main()
