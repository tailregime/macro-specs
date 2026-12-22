
"""Fetch quarterly FFIEC Call Report panel rows from the FDIC BankFind Suite API.

The FDIC moved the BankFind Suite REST interface from
``https://banks.data.fdic.gov/api`` to ``https://api.fdic.gov/banks``; the legacy
host now redirects there. Both hosts serve the same public-domain RISVIEW index
and accept an optional ``api_key`` query parameter. The legacy singular
``filter`` parameter is silently ignored, so this client only sends ``filters``.
"""
from datetime import date, timedelta
from http.client import HTTPException, IncompleteRead
import json
import os
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

FINANCIALS = "https://api.fdic.gov/banks/financials"
LEGACY_FINANCIALS = "https://banks.data.fdic.gov/api/financials"
INSTITUTIONS = "https://api.fdic.gov/banks/institutions"
PAGE_LIMIT = 10000
MIN_PAGE_LIMIT = 1000
# A calendar quarter of the US banking system never reports fewer institutions.
MIN_QUARTER_INSTITUTIONS = 3000
# Dollar fields are reported in thousands of dollars; ratio fields in percent.
PANEL_FIELDS = (
    "CERT", "REPDTE", "NAME", "STALP", "ACTIVE",
    "ASSET", "LIAB", "EQ", "RBC", "RBCT1J", "RWASSET",
    "DEP", "DEPDOM", "DEPFOR", "BRO",
    "LNLSGR", "LNLSNET", "LNATRES", "LNRE",
    "LNRECONS", "LNREMULT", "LNRENRES", "LNRENROW", "LNRERES", "LNRECNFM", "LNRECNOT", "LNRENROT", "LNREAG",
    "NCRECONS", "NCREMULT", "NCRENRES", "P9RECONS", "P9REMULT", "P9RENRES", "P9RENROW",
    "SC", "SCAA", "SCAF", "SCHA", "SCHF",
)
# Tier 1 capital and allowance, the CBLR-reporter capital denominator; mergeable by (CERT, REPDTE).
CAPITAL_FIELDS = ("CERT", "REPDTE", "RBCT1J", "LNATRES")
IDENTITY_FIELDS = ("CERT", "REPDTE")
SOURCE_ERRORS = (RuntimeError, ValueError, KeyError, ArithmeticError, OSError, HTTPException)


class TruncatedResponse(RuntimeError):
    """A response ended before the HTTP message was complete."""


def fetch_json(url, query, attempts=2):
    request = Request(f"{url}?{urlencode(query)}", headers={"User-Agent": "TailRegime-local/1.0"})
    key = api_key()
    if key:
        query = dict(query, api_key=key)
        request = Request(f"{url}?{urlencode(query)}", headers={"User-Agent": "TailRegime-local/1.0"})
    for attempt in range(attempts):
        try:
            with urlopen(request, timeout=180) as response:
                return json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            if exc.code < 500 or attempt == attempts - 1:
                raise RuntimeError(f"FDIC endpoint returned HTTP {exc.code}: {url}") from None
        except IncompleteRead:
            if attempt == attempts - 1:
                raise TruncatedResponse(f"FDIC endpoint returned a truncated response: {url}") from None
        except (URLError, TimeoutError, HTTPException) as exc:
            if attempt == attempts - 1:
                raise RuntimeError(f"FDIC endpoint failed ({type(exc).__name__}): {url}") from None


def page_query(filters, offset, fields=PANEL_FIELDS, limit=PAGE_LIMIT, sort_by=("REPDTE", "CERT")):
    if not 0 < limit <= PAGE_LIMIT:
        raise ValueError(f"limit must be between 1 and {PAGE_LIMIT}")
    return {
        "filters": filters, "fields": ",".join(fields), "limit": limit, "offset": offset,
        "format": "json", "sort_by": ",".join(sort_by), "sort_order": "ASC",
    }


def read_page(body, fields=PANEL_FIELDS, identity=IDENTITY_FIELDS):
    """Return (rows, total, index metadata) from one JSON page.

    Rows are keyed by field name; missing numeric fields stay ``None`` rather than
    being coerced to zero, because an unreported Call Report item is unknown.
    ``identity`` lists the fields every row must carry (CERT and REPDTE for the
    financial panel, CERT alone for the institution directory).
    """
    try:
        meta = body["meta"]
        total = int(meta["total"])
        rows = []
        for item in body["data"]:
            data = item["data"]
            row = {field: data.get(field) for field in fields}
            for field in identity:
                if row[field] is None:
                    raise ValueError(f"Row without {field}: {data.get('ID')}")
            rows.append(row)
    except (KeyError, TypeError) as exc:
        raise ValueError(f"Unexpected FDIC page shape: {exc}") from None
    index = meta.get("index") or {}
    return rows, total, {"index_name": index.get("name"), "index_created": index.get("createTimestamp")}


def quarter_end_containing(day):
    """Quarter-end (03-31, 06-30, 09-30 or 12-31) of the calendar quarter containing ``day``."""
    month = 3 * ((day.month - 1) // 3) + 4  # first month of the following quarter
    year, month = (day.year + 1, 1) if month > 12 else (day.year, month)
    return date(year, month, 1) - timedelta(days=1)


def quarter_end_on_or_before(day):
    """Latest calendar quarter-end on or before ``day``."""
    end = quarter_end_containing(day)
    if end <= day:
        return end
    return date(day.year, 3 * ((day.month - 1) // 3) + 1, 1) - timedelta(days=1)


def quarter_ends(start, end):
    """Calendar quarter-ends (03-31, 06-30, 09-30, 12-31) with start <= q <= end."""
    quarter = quarter_end_on_or_before(start)
    while quarter <= end:
        if quarter >= start:
            yield quarter
        quarter = quarter_end_containing(quarter + timedelta(days=1))


def validate_schedule(rows, start, end, min_institutions=MIN_QUARTER_INSTITUTIONS):
    """Reject rows outside [start, end] and any expected quarter that is missing or implausibly thin."""
    counts = {}
    for row in rows:
        repdte = str(row["REPDTE"])
        if not (f"{start:%Y%m%d}" <= repdte <= f"{end:%Y%m%d}"):
            raise ValueError(f"FDIC returned REPDTE {repdte} outside [{start:%Y%m%d}, {end:%Y%m%d}]")
        counts[repdte] = counts.get(repdte, 0) + 1
    missing = [q for q in quarter_ends(start, end) if f"{q:%Y%m%d}" not in counts]
    thin = {q: counts[f"{q:%Y%m%d}"] for q in quarter_ends(start, end) if 0 < counts.get(f"{q:%Y%m%d}", 0) < min_institutions}
    if missing or thin:
        detail = "".join(f"; {q} missing" for q in missing) + "".join(f"; {q}: {n} institutions" for q, n in thin.items())
        raise ValueError(f"FDIC panel quarter schedule incomplete{detail}")
    return counts


def fetch_panel(start, end, *, limit=PAGE_LIMIT, fields=PANEL_FIELDS, fetch_json=fetch_json):
    """Download every institution-quarter row with ``start <= REPDTE <= end``.

    Pages are requested in ascending report-date then certificate order with a
    ``limit`` of at most 10,000 rows. The FDIC server truncates very large
    pages, so a truncated page is retried with the page limit halved (never
    below 1,000) while progress already made is kept. The result is rejected
    when the server-side total moves between pages, a page repeats a row, a
    row falls outside the requested window, or any expected calendar quarter
    is missing or thinner than ``MIN_QUARTER_INSTITUTIONS`` reporters.
    """
    if start > end:
        raise ValueError("Require start <= end")
    filters = f"REPDTE:[{start:%Y%m%d} TO {end:%Y%m%d}]"
    rows, expected, index = [], None, None
    offset, pages = 0, 0
    while True:
        try:
            body = fetch_json(FINANCIALS, page_query(filters, offset, fields=fields, limit=limit))
        except TruncatedResponse:
            if limit <= MIN_PAGE_LIMIT:
                raise
            limit = max(MIN_PAGE_LIMIT, limit // 2)
            continue
        page, total, page_index = read_page(body, fields=fields)
        pages += 1
        if expected is None:
            expected, index = total, page_index
        elif total != expected or page_index != index:
            raise RuntimeError(
                f"FDIC index changed during pagination (total {expected} -> {total}, index {index} -> {page_index})"
            )
        rows.extend(page)
        offset += len(page)
        if not page or offset >= expected:
            break
    if offset != expected:
        raise RuntimeError(f"FDIC pagination stopped at {offset} of {expected} rows")
    identities = [(row["CERT"], row["REPDTE"]) for row in rows]
    if len(set(identities)) != len(identities):
        raise ValueError("Duplicate institution-quarter rows in the FDIC panel")
    counts = validate_schedule(rows, start, end)
    return rows, {"filters": filters, "total": expected, "pages": pages, "page_limit": limit,
                  "quarter_institutions": counts} | index


def fetch_capital_supplement(start, end, *, fetch_json=fetch_json):
    """Download Tier 1 capital (RBCT1J) and allowance (LNATRES) for every panel row."""
    rows, meta = fetch_panel(start, end, fields=CAPITAL_FIELDS, fetch_json=fetch_json)
    return rows, meta


def merge_capital(rows, supplement):
    """Attach RBCT1J to panel rows by (CERT, REPDTE); every panel row must have a supplement row."""
    key = lambda row: (row["CERT"], str(row["REPDTE"]))
    extra = {key(row): row for row in supplement}
    if len(extra) != len(supplement):
        raise ValueError("Duplicate institution-quarter rows in the capital supplement")
    missing = [key(row) for row in rows if key(row) not in extra]
    if missing:
        raise ValueError(f"Capital supplement lacks {len(missing)} panel rows, e.g. {missing[0]}")
    return [row | {"RBCT1J": extra[key(row)]["RBCT1J"]} for row in rows]


def fetch_institutions(fields=("CERT", "NAME", "ACTIVE", "STALP", "ASSET", "REPDTE"), *, fetch_json=fetch_json):
    """Return one row per FDIC-insured institution that is active today."""
    body = fetch_json(INSTITUTIONS, {
        "filters": "ACTIVE:1", "fields": ",".join(fields), "limit": PAGE_LIMIT, "offset": 0, "format": "json",
        "sort_by": "CERT", "sort_order": "ASC",
    })
    rows, total, _ = read_page(body, fields=fields, identity=("CERT",))
    if len(rows) != total:
        raise RuntimeError(f"Active institution list truncated: {len(rows)} of {total}")
    return rows


def api_key():
    """Optional Data.gov API key; the endpoint is unauthenticated today."""
    return os.environ.get("FDIC_API_KEY")
