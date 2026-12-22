"""One-shot public-source collection. Frozen inputs live under local/."""

import csv
from datetime import date, datetime, timezone
from hashlib import sha256
from http.client import HTTPException
import io
import json
import math
import os
from pathlib import Path
import tempfile
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

HERE = Path(__file__).resolve().parent
LOCAL = HERE / "local"
SEC_AGENT = "TailRegimeResearch/1.0 (tailregime@proton.me)"
SEC = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"
CLOUD = dict(MSFT=789019, GOOGL=1652044, META=1326801, AMZN=1018724, ORCL=1341439)
CHIPS = {
    "NVDA": (1045810,), "AVGO": (1441634, 1649338, 1730168), "MU": (723125,),
    "AMD": (2488,), "TXN": (97476,), "INTC": (50863,),
}
CDS = ("oracle", "coreweave", "microsoft", "alphabet", "meta", "amazon")
OAS = ("BAMLC0A0CM", "BAMLC0A4CBBB", "BAMLH0A0HYM2")
FRED = "https://api.stlouisfed.org/fred/series/observations"
IRATES = "https://irates.today/name/{slug}.csv"
OPTIONS = (
    "https://api.nasdaq.com/api/quote/ORCL/option-chain?assetclass=stocks&limit=300"
    "&fromdate=2027-05-01&todate=2027-08-31&callput=callput&money=all&type=all"
)


def write_bytes(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        pending = Path(temp.name)
        temp.write(payload)
    try:
        pending.replace(path)
    finally:
        pending.unlink(missing_ok=True)


def write_json(path, data):
    write_bytes(path, (json.dumps(data, indent=2, allow_nan=False) + "\n").encode())


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def credit_rows(payload, cutoff, series=None):
    reader = csv.DictReader(io.StringIO(payload.decode("utf-8-sig")))
    date_field = "date" if series is None else "observation_date"
    value_field = "cds_5y_bp" if series is None else series
    fields = {date_field, value_field}
    if series is None:
        fields.add("cds_prints")
    if not fields.issubset(reader.fieldnames or ()):
        raise ValueError("unexpected credit CSV columns")
    rows = {}
    for raw in reader:
        stamp = raw[date_field]
        if not stamp or stamp.startswith("#"):
            continue
        day = date.fromisoformat(stamp)
        value = raw[value_field]
        if day > cutoff or value in ("", ".", None):
            continue
        bp = float(value) * (100 if series else 1)
        if not math.isfinite(bp) or (bp < 0 if series else bp <= 0):
            continue
        result = {"date": day.isoformat(), "bp": bp}
        if series is None:
            result["cds_prints_all_tenors"] = int(raw["cds_prints"] or "0")
        if day in rows:
            raise ValueError(f"duplicate date {day}")
        rows[day] = result
    return [rows[day] for day in sorted(rows)]


def fetch_one(url, check):
    for attempt in range(4):
        try:
            request = Request(url, headers={"User-Agent": SEC_AGENT, "Accept": "application/json,text/csv"})
            # The default opener honors environment and system proxy discovery.
            with urlopen(request, timeout=16) as response:
                payload = response.read()
            check(payload)
            return payload
        except (OSError, HTTPException, ValueError) as exc:
            if isinstance(exc, HTTPError) and exc.code not in {408, 429, 500, 502, 503, 504}:
                raise
            if attempt == 3:
                raise
            time.sleep(1.5 * (attempt + 1))


def check_company(payload, cik):
    item = json.loads(payload)
    if item.get("cik") != cik or not item.get("facts", {}).get("us-gaap"):
        raise ValueError(f"invalid Company Facts payload for CIK {cik:010d}")


def fetch_sources():
    requests = []
    for cik in (*CLOUD.values(), *(cik for group in CHIPS.values() for cik in group)):
        requests.append((f"CIK{cik:010d}.json", SEC.format(cik=cik), lambda b, c=cik: check_company(b, c)))
    for slug in CDS:
        requests.append((f"{slug}.csv", IRATES.format(slug=slug), lambda b: credit_rows(b, date.max)))
    errors = {}
    for name, url, check in requests:
        path = LOCAL / name
        try:
            payload = path.read_bytes() if path.exists() else fetch_one(url, check)
            check(payload)
            if not path.exists():
                write_bytes(path, payload)
            print(f"Cached {name} ({len(payload):,} bytes)", flush=True)
        except (OSError, HTTPException, ValueError) as exc:
            errors[name] = str(exc)
            print(f"Unavailable {name}: {exc}", flush=True)
        time.sleep(0.15)
    return errors


def fetch_fred():
    """Optional internal cross-check using the registered FRED API."""
    key = os.environ.get("FRED_API_KEY")
    if not key:
        return {"FRED": "FRED_API_KEY is unset"}
    errors = {}
    for series in OAS:
        path = LOCAL / f"{series}.csv"
        if path.exists():
            continue
        params = urlencode({"series_id": series, "api_key": key, "file_type": "json"})
        try:
            def validate(payload):
                if not isinstance(json.loads(payload).get("observations"), list):
                    raise ValueError(f"invalid FRED {series} response")

            payload = fetch_one(f"{FRED}?{params}", validate)
            output = io.StringIO()
            writer = csv.writer(output, lineterminator="\n")
            writer.writerow(["observation_date", series])
            writer.writerows((row["date"], row["value"]) for row in json.loads(payload)["observations"])
            write_bytes(LOCAL / f"{series}.json", payload)
            write_bytes(path, output.getvalue().encode())
        except (OSError, HTTPException, ValueError) as exc:
            errors[series] = f"{type(exc).__name__} {getattr(exc, 'code', '')}".strip()
    return errors


def manifest():
    snapshots = {}
    for path in sorted(LOCAL.glob("*")):
        if path.suffix in {".csv", ".json", ".xml"} and path.is_file():
            snapshots[path.name] = {
                "sha256": sha256(path.read_bytes()).hexdigest(),
                "modified_utc": datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat(timespec="seconds"),
            }
    return snapshots
