
"""Readers for the dealer plumbing catalog's official publication formats."""
from datetime import date
from decimal import Decimal
from http.client import HTTPException, IncompleteRead
import json
import re
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import xlrd

NYFED_PD = "https://markets.newyorkfed.org/api/pd/"
INVESTOR_CLASS_PAGE = "https://home.treasury.gov/data/investor-class-auction-allotments"
AUCTIONS = "https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v1/accounting/od/auctions_query"
PRIMARY_HOSTS = {
    "nyfed_pd": "markets.newyorkfed.org",
    "treasury_investor_class": "home.treasury.gov",
    "treasury_auctions": "api.fiscaldata.treasury.gov",
}
# FR 2004 form breaks that share the key taxonomy used by the catalog (from April 2013).
SERIES_BREAKS = ("SBN2013", "SBN2015", "SBN2022", "SBN2024")
COUPON_BUCKETS = {
    "SBN2013": ("PDPOSGSC-L2", "PDPOSGSC-G2L3", "PDPOSGSC-G3L6", "PDPOSGSC-G6L7", "PDPOSGSC-G7L11", "PDPOSGSC-G11"),
    "SBN2015": ("PDPOSGSC-L2", "PDPOSGSC-G2L3", "PDPOSGSC-G3L6", "PDPOSGSC-G6L7", "PDPOSGSC-G7L11", "PDPOSGSC-G11"),
    "SBN2022": ("PDPOSGSC-L2", "PDPOSGSC-G2L3", "PDPOSGSC-G3L6", "PDPOSGSC-G6L7", "PDPOSGSC-G7L11", "PDPOSGSC-G11L21", "PDPOSGSC-G21"),
    "SBN2024": ("PDPOSGSC-L2", "PDPOSGSC-G2L3", "PDPOSGSC-G3L6", "PDPOSGSC-G6L7", "PDPOSGSC-G7L11", "PDPOSGSC-G11L21", "PDPOSGSC-G21"),
}
TIPS_BUCKETS = ("PDPOSTIPS-L2", "PDPOSTIPS-G2", "PDPOSTIPS-G6L11", "PDPOSTIPS-G11")
# Inclusive as-of date ranges published under each form break, with the series each regime must report.
BREAK_RANGES = {
    "SBN2013": (date(2013, 4, 1), date(2014, 12, 31), False),
    "SBN2015": (date(2015, 1, 1), date(2022, 1, 4), True),
    "SBN2022": (date(2022, 1, 5), date(2024, 7, 2), True),
    "SBN2024": (date(2024, 7, 3), date(9999, 12, 31), True),
}
REQUIRED_POSITION_KEYS = ("PDPOSGST-TOT", "PDPOSGS-B") + TIPS_BUCKETS
PD_KEYS = ("PDPOSGST-TOT", "PDPOSGS-B", "PDPOSGS-BFRN", "PDSORA-UTSETTOT", "PDSIRRA-UTSETTOT",
           "PDFTD-USTET", "PDFTR-USTET") + TIPS_BUCKETS + tuple(dict.fromkeys(sum(COUPON_BUCKETS.values(), ())))
INVESTOR_CLASS_COLUMNS = (
    "Issue date", "Security type", "(%) Coupon rate Or Spread", "Cusip", "Maturity date", "Total issue",
    "(SOMA) Federal Reserve banks", "Depository institutions", "Individuals", "Dealers and brokers",
    "Pension and Retirement funds and Ins. Co.", "Investment funds", "Foreign and international", "Other",
)
INVESTOR_CLASS_CLASSES = INVESTOR_CLASS_COLUMNS[6:]
CUSIP_PATTERN = re.compile(r"[A-Z0-9]{9}")


class TruncatedResponse(RuntimeError):
    """A response ended before the HTTP message was complete."""


def fetch_bytes(url, query=None):
    request_url = f"{url}?{urlencode(query)}" if query else url
    request = Request(request_url, headers={"User-Agent": "TailRegime-local/1.0"})
    for attempt in range(5):
        try:
            with urlopen(request, timeout=60) as response:
                return response.read()
        except HTTPError as exc:
            if exc.code < 500 or attempt == 4:
                raise RuntimeError(f"Official endpoint returned HTTP {exc.code}: {url}") from None
        except IncompleteRead:
            if attempt == 4:
                raise TruncatedResponse(f"Official endpoint returned a truncated response: {url}") from None
        except (URLError, TimeoutError, HTTPException) as exc:
            if attempt == 4:
                raise RuntimeError(f"Official endpoint failed ({type(exc).__name__}): {url}") from None
        time.sleep(1 + attempt)


def fetch_json(url, query=None):
    return json.loads(fetch_bytes(url, query), parse_float=Decimal)


def number(value):
    if value in (None, "", "*", "N/A", "null"):
        return None
    result = Decimal(str(value))
    if not result.is_finite():
        raise ValueError(f"Non-finite source value: {value}")
    return result


def add_observation(observations, day, value):
    if day in observations:
        raise ValueError(f"Duplicate observation date: {day}")
    observations[day] = value


# --- New York Fed primary dealer survey (FR 2004A/B/C) -----------------------
def regime_for(day):
    """Return the form break governing an as-of date."""
    for name, (first, last, _) in BREAK_RANGES.items():
        if first <= day <= last:
            return name
    raise ValueError(f"No FR 2004 form regime covers {day}")


def required_position_keys(day):
    """Position series that the governing form regime must report for this week, in USD millions."""
    name = regime_for(day)
    first, last, has_frn = BREAK_RANGES[name]
    return REQUIRED_POSITION_KEYS + (("PDPOSGS-BFRN",) if has_frn else ()) + COUPON_BUCKETS[name]


def read_pd_rows(rows, start, end):
    """Parse survey records into {key_id: {as_of_date: Decimal millions}} for the requested window.

    The survey endpoint returns full history per form break, so records outside [start, end] are
    filtered out rather than treated as errors.
    """
    series = {}
    for row in rows:
        day = date.fromisoformat(row["asofdate"])
        if not start <= day <= end:
            continue
        value = number(row["value"])
        if value is None:
            continue
        add_observation(series.setdefault(row["keyid"], {}), day, value)
    return series


def read_pd_survey(start, end):
    """Read the needed key IDs for every post-April-2013 series break."""
    series = {}
    for series_break in SERIES_BREAKS:
        payload = fetch_json(f"{NYFED_PD}get/{series_break}/timeseries/{'_'.join(PD_KEYS)}.json")
        for key, values in read_pd_rows(payload["pd"]["timeseries"], start, end).items():
            merged = series.setdefault(key, {})
            for day, value in values.items():
                add_observation(merged, day, value)
    return series


# --- Treasury investor class auction allotments -------------------------------
def excel_date(book, serial):
    year, month, day, *_ = xlrd.xldate_as_tuple(serial, book.datemode)
    return date(year, month, day)


def parse_investor_class(body):
    """Parse the coupon investor-class workbook into one record per issue (USD billions)."""
    book = xlrd.open_workbook(file_contents=body)
    sheet = book.sheet_by_index(0)
    header = tuple(" ".join(str(sheet.cell_value(3, column)).split()) for column in range(sheet.ncols))
    if header != INVESTOR_CLASS_COLUMNS:
        raise ValueError(f"Investor class layout changed: {header}")
    issues = []
    for row_index in range(5, sheet.nrows):
        cells = [sheet.cell_value(row_index, column) for column in range(sheet.ncols)]
        dated = isinstance(cells[0], float)
        cusip = str(cells[3]).strip() if cells[3] is not None else ""
        if cells[3] in ("", None) or not cusip:
            if dated or any(cell not in ("", None) for cell in cells[5:]):
                raise ValueError(f"Investor class row with amounts but no CUSIP: {cells[0]}")
            continue  # blank or footnote row such as the rounding note
        if not CUSIP_PATTERN.fullmatch(cusip):
            raise ValueError(f"Investor class row with malformed CUSIP {cusip!r}")
        if not dated:
            raise ValueError(f"Investor class row {cells[3]} without an issue date")
        amounts = [number(cell) for cell in cells[5:]]
        if len(amounts) != 1 + len(INVESTOR_CLASS_CLASSES) or any(amount is None or amount < 0 for amount in amounts):
            raise ValueError(f"Missing or negative investor class amount for {cells[3]}")
        issues.append({
            "cusip": cusip,
            "issue_date": excel_date(book, cells[0]).isoformat(),
            "maturity_date": excel_date(book, cells[4]).isoformat(),
            "security_type": cells[1],
            "coupon": str(cells[2]),
            "total": amounts[0],
            "classes": dict(zip(INVESTOR_CLASS_CLASSES, amounts[1:])),
        })
    if not issues:
        raise ValueError("Investor class workbook contains no issues")
    issues.sort(key=lambda issue: (issue["issue_date"], issue["cusip"]))
    return issues


def investor_class_link(page):
    """Return the current coupon workbook path from the Treasury release page."""
    text = page.decode("utf-8", "replace")
    marker = "IC-Coupons.xls"
    position = text.find(marker)
    if position < 0:
        raise ValueError("Treasury investor class page no longer links the coupon workbook")
    start = text.rfind("/system/files/", 0, position)
    if start < 0:
        raise ValueError("Treasury investor class coupon link is not a system file")
    return text[start:position + len(marker)]


def read_investor_class(start, end):
    page = fetch_bytes(INVESTOR_CLASS_PAGE)
    link = investor_class_link(page)
    release_issues = parse_investor_class(fetch_bytes("https://home.treasury.gov" + link))
    issues = release_issues
    vintage = link.rsplit("/", 1)[-1].removesuffix("IC-Coupons.xls").strip("-").replace("-", " ")
    window = [issue for issue in issues if start.isoformat() <= issue["issue_date"] <= end.isoformat()]
    return link, vintage, window, release_issues


# --- Treasury Fiscal Data auction results ------------------------------------
def read_auctions(endpoint, start, end):
    query = {
        "filter": f"issue_date:gte:{start},issue_date:lte:{end},security_type:in:(Note,Bond)",
        "fields": "cusip,security_type,auction_date,issue_date,record_date,total_accepted,total_tendered,"
                  "soma_accepted,soma_included,bid_to_cover_ratio",
        "sort": "issue_date", "page[size]": 1000,
    }
    rows = []
    payload = fetch_json(endpoint, query | {"page[number]": 1})
    rows.extend(payload["data"])
    for page in range(2, payload["meta"]["total-pages"] + 1):
        rows.extend(fetch_json(endpoint, query | {"page[number]": page})["data"])
    if len(rows) != payload["meta"]["total-count"]:
        raise ValueError("Incomplete FiscalData paginated response")
    auctions, seen = [], set()
    for row in rows:
        day = date.fromisoformat(row["issue_date"])
        if not start <= day <= end:
            raise ValueError(f"Unexpected FiscalData issue date: {day}")
        if (row["cusip"], row["issue_date"]) in seen:
            raise ValueError(f"Duplicate FiscalData auction: {row['cusip']} {row['issue_date']}")
        seen.add((row["cusip"], row["issue_date"]))
        auctions.append({
            "cusip": row["cusip"], "issue_date": row["issue_date"], "security_type": row["security_type"],
            "total_accepted": number(row["total_accepted"]),
            "total_tendered": number(row["total_tendered"]),
            "soma_accepted": number(row["soma_accepted"]) or Decimal(0),
            "soma_included": row["soma_included"] == "Yes",
            "bid_to_cover": number(row["bid_to_cover_ratio"]),
        })
    return auctions
