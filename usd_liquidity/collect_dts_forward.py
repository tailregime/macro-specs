"""Capture the latest U.S. Treasury DTS TGA close as local forward evidence."""
import argparse
from base64 import b64encode
from datetime import date, datetime, timezone
from decimal import InvalidOperation
from hashlib import sha256
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import uuid4

from official_sources import DTS_CHANGE, TGA_CLOSE, read_dts_rows

ENDPOINT = ("https://api.fiscaldata.treasury.gov/services/api/fiscal_service/"
            "v1/accounting/dts/operating_cash_balance")
QUERY = {
    "filter": f"record_date:gte:{DTS_CHANGE},account_type:eq:{TGA_CLOSE}",
    "fields": "record_date,account_type,open_today_bal",
    "sort": "-record_date",
    "page[size]": 1,
    "page[number]": 1,
}
DEFAULT_OUT = Path(__file__).resolve().parent / "local" / "dts-forward"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def parse_close(body):
    try:
        data = json.loads(body)["data"]
        if not isinstance(data, list) or len(data) != 1:
            raise ValueError("Expected one latest DTS row")
        day = date.fromisoformat(data[0]["record_date"])
        observations = read_dts_rows(data, DTS_CHANGE, date.max)
        value = observations[day]
    except (ValueError, TypeError, KeyError, InvalidOperation) as exc:
        raise ValueError(f"Invalid DTS response: {exc}") from exc
    return {"record_date": day.isoformat(), "tga_close": str(value), "unit": "usd_million"}


def collect(out_dir, endpoint=ENDPOINT):
    url = urlsplit(endpoint)
    if (url.scheme, url.netloc) != ("https", "api.fiscaldata.treasury.gov"):
        raise ValueError("DTS endpoint must use HTTPS on api.fiscaldata.treasury.gov")
    if endpoint != ENDPOINT:
        raise ValueError("Expected the official DTS operating cash balance endpoint")

    request = Request(f"{endpoint}?{urlencode(QUERY)}", headers={
        "Accept": "application/json", "User-Agent": "TailRegime-local/1.0",
    })
    with build_opener(ProxyHandler({}), NoRedirect()).open(request, timeout=25) as response:
        if response.status != 200:
            raise ValueError(f"Unexpected DTS HTTP status: {response.status}")
        body = response.read()
        captured = datetime.now(timezone.utc)

    record = {
        "captured_at_utc": captured.isoformat(),
        "request": {"method": "GET", "url": request.full_url},
        "sha256": sha256(body).hexdigest(),
        "response_body_base64": b64encode(body).decode("ascii"),
        "observation": parse_close(body),
    }
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    batch = out_dir / f"{captured:%Y%m%dT%H%M%S%fZ}-{uuid4().hex}.json"
    stream = NamedTemporaryFile(mode="w", encoding="utf-8", dir=out_dir, delete=False)
    temp = Path(stream.name)
    try:
        with stream:
            json.dump(record, stream, indent=2)
            stream.write("\n")
        # Publish the complete file atomically and fail if the batch already exists.
        batch.hardlink_to(temp)
    finally:
        temp.unlink()
    return batch


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT)
    print(collect(parser.parse_args().out_dir))
