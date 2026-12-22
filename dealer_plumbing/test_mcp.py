
import json
import unittest
from unittest.mock import patch

try:
    import mcp.server.fastmcp  # noqa: F401  the optional MCP runtime is installed from requirements.txt
    HAS_MCP = True
except ImportError:
    HAS_MCP = False
from refresh import SNAPSHOT_VERSION


def text_of(result):
    """Accept both a content-block list and the (content_blocks, structured_content) tuple layouts."""
    blocks = result[0] if isinstance(result, tuple) else result
    return blocks[0].text


@unittest.skipUnless(HAS_MCP, "mcp package not installed")
class StrictMCPTests(unittest.IsolatedAsyncioTestCase):
    async def test_misspelled_arguments_are_rejected_before_reading_data(self):
        from mcp_server import server
        cases = (
            ("get_latest", {"indicator_id": "treasury_auction_dealer_share", "varaint": "x"}, "varaint"),
            ("get_history", {"indicator_id": "nyfed_pd_treasury_fails", "start_date": "2026-12-01"}, "start_date"),
            ("get_history", {"indicator_id": "nyfed_pd_treasury_fails", "as_of": "20261231"}, "as_of"),
            ("get_latest", {"indicator_id": "nyfed_pd_treasury_fails", "as_of": 20261231}, "as_of"),
            ("list_indicators", {"unknown": True}, "unknown"),
            ("get_spec", {"indicator_id": "nyfed_pd_treasury_fails", "extra": ""}, "extra"),
        )
        with patch("mcp_server.read_indicator") as read:
            for name, args, error in cases:
                with self.subTest(tool=name), self.assertRaisesRegex(ValueError, error):
                    await server.call_tool(name, args)
            read.assert_not_called()

    async def test_date_requires_canonical_valid_string(self):
        from mcp_server import server
        invalid = (1797465600, "20261209", "2026-12-09T00:00:00", "2026-12-09 ", None)
        with patch("mcp_server.read_indicator") as read:
            for field in ("start", "end"):
                for value in invalid:
                    if value is None:
                        continue
                    with self.subTest(field=field, value=value), self.assertRaisesRegex(
                        ValueError, f"{field} must be a valid YYYY-MM-DD string"
                    ):
                        await server.call_tool("get_history", {"indicator_id": "nyfed_pd_treasury_fails", field: value})
            read.assert_not_called()

    async def test_listing_describes_every_batch_three_spec_with_release_lag(self):
        from mcp_server import server
        listed = json.loads(text_of(await server.call_tool("list_indicators", {})))["indicators"]
        self.assertEqual(len(listed), 8)
        dealer = next(item for item in listed if item["id"] == "treasury_auction_dealer_share")
        self.assertIn("twice-monthly", dealer["publication_lag"])
        fails = next(item for item in listed if item["id"] == "nyfed_pd_treasury_fails")
        self.assertEqual(fails["variants"], ["fails_to_receive"])
        self.assertEqual(fails["unit"], "usd_billion")
        spec = json.loads(text_of(await server.call_tool("get_spec", {"indicator_id": "nyfed_pd_treasury_fails"})))
        self.assertEqual(spec["formula"], "PDFTD-USTET / 1000")
        self.assertEqual(len(spec["series_breaks"]), 4)

    async def test_valid_variant_and_history_call_return_expected_rows(self):
        from mcp_server import server
        data = {
            "unit": "usd_billion",
            "latest": {"date": "2026-12-09", "value": 116.466},
            "history": [{"date": "2026-12-02", "value": 118.1}, {"date": "2026-12-09", "value": 116.466}],
        }
        data["history"] = [dict(row, available_at="2026-12-17") for row in data["history"]]
        data["latest"] = data["history"][-1]
        metadata = {"id": "nyfed_pd_treasury_fails", "variant": "fails_to_receive", "unit": "usd_billion",
                    "snapshot_start": "2013-04-03", "snapshot_end": "2026-12-09",
                    "publication_lag": "Thursday 4:15 PM ET", "pitfalls": ["lag"], "source_vintages": {},
                    "accounting_checks": {}}
        args = {"indicator_id": "nyfed_pd_treasury_fails", "variant": "fails_to_receive"}
        with patch("mcp_server.read_indicator", return_value=(data, metadata)) as read:
            latest = json.loads(text_of(await server.call_tool("get_latest", args)))
            history = json.loads(text_of(await server.call_tool(
                "get_history", args | {"start": "2026-12-09", "end": "2026-12-09"})))
            as_of = json.loads(text_of(await server.call_tool("get_history", args | {"as_of": "2026-12-01"})))
            latest_as_of = json.loads(text_of(await server.call_tool("get_latest", args | {"as_of": "2026-12-31"})))
        self.assertEqual((latest["value"], latest["variant"], latest["publication_lag"]), (116.466, "fails_to_receive", "Thursday 4:15 PM ET"))
        self.assertEqual(history["observations"], [data["latest"]])
        self.assertEqual([call.args for call in read.call_args_list], [("nyfed_pd_treasury_fails", "fails_to_receive")] * 4)
        self.assertEqual(as_of["observations"], [])  # nothing from December was available on 2026-12-01
        self.assertEqual(latest_as_of["value"], 116.466)

    async def test_unknown_indicator_and_missing_snapshot_are_explicit(self):
        from mcp_server import read_indicator
        with self.assertRaisesRegex(ValueError, "Unknown indicator"):
            read_indicator("not_a_series")
        with self.assertRaisesRegex(ValueError, "Unknown variant"):
            read_indicator("nyfed_pd_treasury_fails", "nope")


class SnapshotContractTests(unittest.TestCase):
    def test_snapshot_version_constant_is_exported(self):
        self.assertEqual(SNAPSHOT_VERSION, 2)


if __name__ == "__main__":
    unittest.main()
