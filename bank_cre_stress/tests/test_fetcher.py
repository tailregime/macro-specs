
from datetime import date
import unittest

from fdic_bankfind import (
    FINANCIALS, LEGACY_FINANCIALS, MIN_PAGE_LIMIT, MIN_QUARTER_INSTITUTIONS, PAGE_LIMIT, PANEL_FIELDS,
    TruncatedResponse, fetch_institutions, fetch_panel, merge_capital, page_query, quarter_ends, read_page,
    validate_schedule,
)

START, END = date(2019, 1, 1), date(2026, 12, 31)
QUARTER = date(2026, 9, 30)


def row(cert, repdte="20260930"):
    return {"data": {"CERT": cert, "REPDTE": repdte, "ASSET": 5 if cert % 2 else None, "RBCT1J": 7 if cert % 2 else None,
                     "ID": f"{cert}_{repdte}"}}


def page(items, total=None, index=("risview_test", "2026-11-19T16:41:28Z")):
    return {"meta": {"total": len(items) if total is None else total, "index": {"name": index[0], "createTimestamp": index[1]}},
            "data": items}


def quarter_panel(count=MIN_QUARTER_INSTITUTIONS):
    """One full quarter of rows so the schedule guard passes."""
    return page([row(i) for i in range(count)], total=count)


class FetcherTests(unittest.TestCase):
    def test_page_query_uses_limit_10000_filters_and_uppercase_fields(self):
        query = page_query("REPDTE:[20190331 TO 20260930]", 20000)
        self.assertEqual(query["limit"], PAGE_LIMIT)
        self.assertEqual(query["offset"], 20000)
        self.assertEqual(query["filters"], "REPDTE:[20190331 TO 20260930]")
        self.assertEqual(query["sort_by"], "REPDTE,CERT")
        self.assertEqual(query["sort_order"], "ASC")
        self.assertEqual(query["format"], "json")
        self.assertEqual(query["fields"], ",".join(PANEL_FIELDS))
        self.assertIn("RBCT1J", PANEL_FIELDS)
        self.assertTrue(all(field.isupper() for field in query["fields"].split(",")))
        with self.assertRaises(ValueError):
            page_query("REPDTE:20260930", 0, limit=PAGE_LIMIT + 1)

    def test_endpoint_is_the_relocated_fdic_api(self):
        self.assertEqual(FINANCIALS, "https://api.fdic.gov/banks/financials")
        self.assertEqual(LEGACY_FINANCIALS, "https://banks.data.fdic.gov/api/financials")
        self.assertTrue(FINANCIALS.startswith("https://api.fdic.gov/"))

    def test_read_page_keeps_missing_fields_unknown(self):
        rows, total, index = read_page(page([row(1), row(2)], total=2))
        self.assertEqual(total, 2)
        self.assertEqual(index, {"index_name": "risview_test", "index_created": "2026-11-19T16:41:28Z"})
        self.assertIsNone(rows[1]["ASSET"])
        self.assertEqual(rows[0]["ASSET"], 5)
        self.assertEqual(rows[0]["RBCT1J"], 7)
        self.assertIsNone(rows[0]["EQ"])
        self.assertEqual(rows[0]["REPDTE"], "20260930")
        with self.assertRaisesRegex(ValueError, "Row without CERT"):
            read_page(page([{"data": {"REPDTE": "20260930", "ID": "x"}}]))
        with self.assertRaisesRegex(ValueError, "Unexpected FDIC page shape"):
            read_page({"data": []})

    def test_quarter_ends_follow_the_calendar(self):
        self.assertEqual(list(quarter_ends(date(2019, 1, 1), date(2020, 3, 1))),
                         [date(2019, 3, 31), date(2019, 6, 30), date(2019, 9, 30), date(2019, 12, 31)])
        self.assertEqual(list(quarter_ends(date(2019, 3, 31), date(2019, 3, 31))), [date(2019, 3, 31)])
        self.assertEqual(list(quarter_ends(date(2019, 4, 1), date(2019, 6, 29))), [])

    def test_schedule_guard_rejects_out_of_range_rows_missing_or_thin_quarters(self):
        rows = [row(i)["data"] for i in range(3000)]
        self.assertEqual(validate_schedule(rows, QUARTER, QUARTER), {"20260930": 3000})
        with self.assertRaisesRegex(ValueError, "outside \\[20190101, 20261231\\]"):
            validate_schedule([dict(rows[0], REPDTE="20270331")], START, END)
        with self.assertRaisesRegex(ValueError, "outside"):
            validate_schedule([dict(rows[0], REPDTE="20181231")], START, END)
        with self.assertRaisesRegex(ValueError, "2026-12-31 missing"):
            validate_schedule(rows, date(2026, 6, 30), date(2026, 12, 31))
        with self.assertRaisesRegex(ValueError, "2026-09-30: 2999 institutions"):
            validate_schedule(rows[:2999], QUARTER, QUARTER)
        with self.assertRaisesRegex(ValueError, "missing"):
            validate_schedule([], QUARTER, QUARTER)

    def test_fetch_panel_paginates_until_the_reported_total(self):
        calls = []

        def fake(url, query):
            self.assertEqual(url, FINANCIALS)
            calls.append(query["offset"])
            offset = query["offset"]
            if offset == 0:
                return page([row(i) for i in range(10000)], total=25000)
            if offset == 10000:
                return page([row(i) for i in range(10000, 20000)], total=25000)
            return page([row(i) for i in range(20000, 25000)], total=25000)

        rows, meta = fetch_panel(QUARTER, QUARTER, fetch_json=fake)
        self.assertEqual(len(rows), 25000)
        self.assertEqual(calls, [0, 10000, 20000])
        self.assertEqual(meta["total"], 25000)
        self.assertEqual(meta["pages"], 3)
        self.assertEqual(meta["quarter_institutions"], {"20260930": 25000})
        self.assertEqual(meta["index_name"], "risview_test")

    def test_fetch_panel_rejects_a_moving_index_duplicates_and_short_pages(self):
        moving = [page([row(1)], total=2), page([row(2)], total=3)]
        with self.assertRaisesRegex(RuntimeError, "index changed during pagination"):
            fetch_panel(QUARTER, QUARTER, limit=1, fetch_json=lambda url, query: moving.pop(0))
        duplicated = [page([row(1)], total=2), page([row(1)], total=2)]
        with self.assertRaisesRegex(ValueError, "Duplicate institution-quarter rows"):
            fetch_panel(QUARTER, QUARTER, limit=1, fetch_json=lambda url, query: duplicated.pop(0))
        short = [page([row(1)], total=3), page([row(2)], total=3), page([], total=3)]
        with self.assertRaisesRegex(RuntimeError, "stopped at 2 of 3"):
            fetch_panel(QUARTER, QUARTER, limit=1, fetch_json=lambda url, query: short.pop(0))

    def test_truncated_pages_are_retried_with_a_halved_limit(self):
        limits = []

        def fake(url, query):
            limits.append(query["limit"])
            if query["limit"] > 2500:
                raise TruncatedResponse("truncated")
            offset = query["offset"]
            return page([row(offset + i) for i in range(min(query["limit"], 3000 - offset))], total=3000)

        rows, meta = fetch_panel(QUARTER, QUARTER, fetch_json=fake)
        self.assertEqual(limits, [10000, 5000, 2500, 2500])
        self.assertEqual(len(rows), 3000)
        self.assertEqual((meta["page_limit"], meta["pages"]), (2500, 2))

        def always_truncated(url, query):
            raise TruncatedResponse("truncated")

        with self.assertRaises(TruncatedResponse):
            fetch_panel(QUARTER, QUARTER, limit=MIN_PAGE_LIMIT, fetch_json=always_truncated)

    def test_fetch_panel_requires_start_on_or_before_end(self):
        with self.assertRaises(ValueError):
            fetch_panel(END, START, fetch_json=lambda url, query: self.fail("no request expected"))

    def test_fetch_panel_drops_a_quarter_that_the_server_silently_omits(self):
        def one_quarter(url, query):
            return quarter_panel()

        rows, meta = fetch_panel(QUARTER, QUARTER, fetch_json=one_quarter)
        self.assertEqual(len(rows), MIN_QUARTER_INSTITUTIONS)
        self.assertEqual(meta["quarter_institutions"], {"20260930": MIN_QUARTER_INSTITUTIONS})

        def only_latest(url, query):
            # The server answers the two-quarter filter with the latest quarter alone.
            return quarter_panel()

        with self.assertRaisesRegex(ValueError, "quarter schedule incomplete; 2026-06-30 missing"):
            fetch_panel(date(2026, 6, 30), date(2026, 9, 30), fetch_json=only_latest)

    def test_capital_supplement_merges_by_cert_and_repdte(self):
        rows = [row(1)["data"], row(3)["data"]]
        supplement = [row(1)["data"] | {"RBCT1J": 11}, row(3)["data"] | {"RBCT1J": 13}]
        merged = merge_capital(rows, supplement)
        self.assertEqual([r["RBCT1J"] for r in merged], [11, 13])
        with self.assertRaisesRegex(ValueError, "lacks 1 panel rows"):
            merge_capital(rows, supplement[:1])
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            merge_capital(rows, supplement + supplement[:1])

    def test_fetch_institutions_reads_only_active_institutions(self):
        def fake(url, query):
            self.assertEqual(url, "https://api.fdic.gov/banks/institutions")
            self.assertEqual(query["filters"], "ACTIVE:1")
            self.assertEqual(query["limit"], PAGE_LIMIT)
            return page([{"data": {"CERT": 10, "NAME": "A", "ACTIVE": 1}}], total=1)

        self.assertEqual(fetch_institutions(fields=("CERT", "NAME", "ACTIVE"), fetch_json=fake),
                         [{"CERT": 10, "NAME": "A", "ACTIVE": 1}])
        with self.assertRaisesRegex(RuntimeError, "truncated"):
            fetch_institutions(fetch_json=lambda url, query: page([], total=5))

    def test_real_fetch_honors_the_documented_filters_parameter(self):
        # The legacy singular "filter" parameter is silently ignored by the new API.
        self.assertNotIn("filter", page_query("REPDTE:20260930", 0))
        self.assertEqual(page_query("REPDTE:20260930", 0)["offset"], 0)


if __name__ == "__main__":
    unittest.main()
