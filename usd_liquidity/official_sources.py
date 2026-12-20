
"""Readers for the USD liquidity catalog's official publication formats."""
from datetime import date, timedelta
from decimal import Decimal
from http.client import HTTPException, IncompleteRead
from io import BytesIO
import json
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from xml.etree import ElementTree
from zipfile import ZipFile

FRED_API = "https://api.stlouisfed.org/fred/series/observations"
SRF_START = date(2025, 12, 11)
TGA_ACCOUNT = "Treasury General Account (TGA)"
TGA_CLOSE = f"{TGA_ACCOUNT} Closing Balance"
DTS_CHANGE = date(2022, 4, 18)


class TruncatedResponse(RuntimeError):
    """A response ended before the HTTP message was complete."""


def fetch_bytes(url, query=None):
    request_url = f"{url}?{urlencode(query)}" if query else url
    request = Request(request_url, headers={"User-Agent": "TailRegime-local/1.0"})
    for attempt in range(2):
        try:
            with urlopen(request, timeout=25) as response:
                return response.read()
        except HTTPError as exc:
            if exc.code < 500 or attempt == 1:
                raise RuntimeError(f"Official endpoint returned HTTP {exc.code}: {url}") from None
        except IncompleteRead:
            if attempt == 1:
                raise TruncatedResponse(f"Official endpoint returned a truncated response: {url}") from None
        except (URLError, TimeoutError, HTTPException) as exc:
            if attempt == 1:
                raise RuntimeError(f"Official endpoint failed ({type(exc).__name__}): {url}") from None


def fetch_json(url, query):
    return json.loads(fetch_bytes(url, query), parse_float=Decimal)


def number(value):
    result = Decimal(value)
    if not result.is_finite():
        raise ValueError(f"Non-finite source value: {value}")
    return result


def add_observation(observations, day, value):
    if day in observations:
        raise ValueError(f"Duplicate observation date: {day}")
    observations[day] = number(value)


def read_board_archive(body, units_by_id, start, end):
    observations = {series_id: {} for series_id in units_by_id}
    seen = set()
    with ZipFile(BytesIO(body)) as archive:
        member, = (name for name in archive.namelist() if name.endswith("_data.xml"))
        with archive.open(member) as xml:
            for _, series in ElementTree.iterparse(xml, events=("end",)):
                if not series.tag.endswith("}Series"):
                    continue
                series_id = series.get("SERIES_NAME")
                if series_id in observations:
                    if series_id in seen:
                        raise ValueError(f"Duplicate Board series: {series_id}")
                    seen.add(series_id)
                    expected_unit = units_by_id[series_id]
                    unit = series.attrib["UNIT"]
                    multiplier = series.attrib["UNIT_MULT"]
                    if expected_unit == "usd_million":
                        valid = (unit, multiplier, series.get("CURRENCY")) == (
                            "Currency", "1000000", "USD"
                        )
                    else:
                        valid = expected_unit == "percent" and multiplier == "1" and unit in (
                            "Percent", "Percent:_Per_Year"
                        )
                    if not valid:
                        raise ValueError(f"Unexpected Board unit for {series_id}: {unit} × {multiplier}")
                    for row in series:
                        if not row.tag.endswith("}Obs"):
                            continue
                        value = row.get("OBS_VALUE")
                        day = date.fromisoformat(row.attrib["TIME_PERIOD"])
                        if (start <= day <= end and row.attrib["OBS_STATUS"] not in ("NA", "ND")
                                and value not in (None, "", ".", "-9999")):
                            add_observation(observations[series_id], day, value)
                series.clear()
    return observations


def date_windows(start, end, days=180):
    while start <= end:
        last = min(end, start + timedelta(days=days - 1))
        yield {"startDate": start.isoformat(), "endDate": last.isoformat()}
        start = last + timedelta(days=1)


def fetch_nyfed_rows(endpoint, params, dataset, field):
    try:
        payload = fetch_json(endpoint, params)
    except TruncatedResponse:
        first = date.fromisoformat(params["startDate"])
        last = date.fromisoformat(params["endDate"])
        if first >= last:
            raise
        middle = first + (last - first) // 2
        left = params | {"endDate": middle.isoformat()}
        right = params | {"startDate": (middle + timedelta(days=1)).isoformat()}
        return fetch_nyfed_rows(endpoint, left, dataset, field) + fetch_nyfed_rows(
            endpoint, right, dataset, field
        )
    return (payload[dataset] if dataset else payload)[field]


def read_nyfed_rate(endpoint, series_id, start, end):
    observations = {}
    for params in date_windows(start, end, days=366):
        for row in fetch_nyfed_rows(endpoint, params, None, "refRates"):
            day = date.fromisoformat(row["effectiveDate"])
            if row["type"] != series_id or not start <= day <= end:
                raise ValueError(f"Unexpected NY Fed rate observation for {series_id}: {day}")
            add_observation(observations, day, row["percentRate"])
    return observations


def read_repo_rows(rows, series_id, start, end):
    operations = {}
    totals = {}
    operation_type = "Repo" if series_id == "SRF" else "Reverse Repo"
    for row in rows:
        day = date.fromisoformat(row["operationDate"])
        if not start <= day <= end or (
            row["auctionStatus"], row["operationType"], row["term"]
        ) != ("Results", operation_type, "Overnight"):
            continue
        if series_id == "SRF":
            if (row["operationMethod"], row["settlementType"]) != ("Full Allotment", "Same Day"):
                continue
            accepted = [row["totalAmtAccepted"]]
        else:
            accepted = [item["amtAccepted"] for item in row["details"]
                        if item["securityType"] == "Treasury"]
        if not accepted:
            continue
        operation_id = row["operationId"]
        if operation_id in operations:
            if operations[operation_id] != row:
                raise ValueError(f"Conflicting NY Fed results: {operation_id}")
            continue
        operations[operation_id] = row
        amounts = [number(value) for value in accepted]
        if any(amount < 0 for amount in amounts):
            raise ValueError(f"Negative NY Fed accepted amount: {operation_id}")
        totals[day] = totals.get(day, Decimal(0)) + sum(amounts)
    return totals


def read_repo(endpoint, series_id, start, end):
    if series_id == "SRF":
        start = max(start, SRF_START)
    operation_type = "Repo" if series_id == "SRF" else "Reverse Repo"
    results = []
    for dates in date_windows(start, end):
        params = dates | {"operationTypes": operation_type, "term": "overnight"}
        results.extend(fetch_nyfed_rows(endpoint, params, "repo", "operations"))
    return read_repo_rows(results, series_id, start, end)


def read_dts_rows(rows, start, end):
    observations = {}
    for row in rows:
        day = date.fromisoformat(row["record_date"])
        if not start <= day <= end:
            raise ValueError(f"Unexpected FiscalData record date: {day}")
        label = row["account_type"]
        if label == TGA_ACCOUNT and day < DTS_CHANGE:
            value = row["close_today_bal"]
        elif label == TGA_CLOSE and day >= DTS_CHANGE:
            # After the format change, the closing line uses the daily-value column.
            value = row["open_today_bal"]
        else:
            continue
        if value in (None, "", "null"):
            raise ValueError(f"Missing FiscalData balance for {day}")
        add_observation(observations, day, value)
    return observations


def read_dts(endpoint, start, end):
    rows = []
    ranges = (
        (start, min(end, DTS_CHANGE - timedelta(days=1)), TGA_ACCOUNT),
        (max(start, DTS_CHANGE), end, TGA_CLOSE),
    )
    for first, last, label in ranges:
        if first > last:
            continue
        query = {
            "filter": f"record_date:gte:{first},record_date:lte:{last},account_type:eq:{label}",
            "fields": "record_date,account_type,close_today_bal,open_today_bal",
            "sort": "record_date", "page[size]": 200,
        }
        payload = fetch_json(endpoint, query | {"page[number]": 1})
        entries = payload["data"]
        for page in range(2, payload["meta"]["total-pages"] + 1):
            entries.extend(fetch_json(endpoint, query | {"page[number]": page})["data"])
        if len(entries) != payload["meta"]["total-count"]:
            raise ValueError("Incomplete FiscalData paginated response")
        rows.extend(entries)
    return read_dts_rows(rows, start, end)



def read_fred(series_id, api_key, start, end):
    payload = fetch_json(FRED_API, {
        "api_key": api_key, "series_id": series_id, "file_type": "json",
        "observation_start": start.isoformat(), "observation_end": end.isoformat(),
    })
    if payload["count"] != len(payload["observations"]):
        raise ValueError(f"{series_id}: incomplete FRED API response")
    observations = {}
    for row in payload["observations"]:
        day = date.fromisoformat(row["date"])
        if start <= day <= end and row["value"] not in ("", "."):
            add_observation(observations, day, row["value"])
    return observations
