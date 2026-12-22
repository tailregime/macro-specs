"""SEC EDGAR access: rate-limited Company Facts and Submissions fetcher with a local cache."""

from datetime import date
import http.client
import json
from pathlib import Path
import re
import time

HERE = Path(__file__).resolve().parent
LOCAL = HERE / "local"
USER_AGENT = "TailRegimeSpecs/0.1 (research@tailregime.com)"
COMPANY_FACTS = "/api/xbrl/companyfacts/CIK{cik:010d}.json"
SUBMISSIONS = "/submissions/CIK{cik:010d}.json"
MIN_INTERVAL_SECONDS = 0.3  # Below the SEC fair-access ceiling of 5 requests per second.
ATTEMPTS = 6
RETRY_STATUS = {403, 408, 429, 500, 502, 503, 504}
CIK_PATTERN = re.compile(r"^[0-9]{10}$")


class RateLimiter:
    """Serialize requests and keep them at or below one per MIN_INTERVAL_SECONDS."""

    def __init__(self, clock=time.monotonic, sleep=time.sleep, interval=MIN_INTERVAL_SECONDS):
        self.clock, self.sleep, self.interval = clock, sleep, interval
        self.last = None
        self.requests = 0

    def wait(self):
        if self.last is not None:
            pause = self.interval - (self.clock() - self.last)
            if pause > 0:
                self.sleep(pause)
        self.last = self.clock()
        self.requests += 1


class HttpStatus(OSError):
    """Non-200 SEC response; `retryable` is False for client errors that will not improve."""

    def __init__(self, status, path):
        super().__init__(f"HTTP {status} for {path}")
        self.retryable = status in RETRY_STATUS


def _get(path, limiter):
    for attempt in range(ATTEMPTS):
        limiter.wait()
        try:
            connection = http.client.HTTPSConnection("data.sec.gov", timeout=90)
            try:
                connection.request("GET", path, headers={
                    "User-Agent": USER_AGENT, "Accept": "application/json",
                    "Accept-Encoding": "identity", "Connection": "close",
                })
                response = connection.getresponse()
                payload = response.read()
                status = response.status
            finally:
                connection.close()
            if status != 200:
                raise HttpStatus(status, path)
            return payload
        except (OSError, http.client.HTTPException) as exc:
            if attempt == ATTEMPTS - 1 or isinstance(exc, HttpStatus) and not exc.retryable:
                raise
            time.sleep(1.5 * (attempt + 1))


def _validate(payload, cik):
    item = json.loads(payload)
    # Company Facts carries an integer CIK; Submissions carries a zero-padded string.
    try:
        if not isinstance(item, dict) or int(item.get("cik")) != cik:
            raise ValueError
    except (TypeError, ValueError):
        raise ValueError(f"payload does not describe CIK {cik:010d}") from None
    return item


def cached(name):
    path = LOCAL / name
    return path.read_bytes() if path.exists() else None


class OfflineCacheMiss(OSError):
    """A payload is not cached and the caller did not allow network access."""


def company_facts(cik, limiter, fetch=True):
    """Return the Company Facts JSON for a CIK; without `fetch` a cache miss is an explicit error."""
    payload = cached(f"CIK{cik:010d}.json")
    if payload is None:
        if not fetch:
            raise OfflineCacheMiss(f"CIK{cik:010d}.json is not cached under local/; run once with --fetch")
        payload = _get(COMPANY_FACTS.format(cik=cik), limiter)
        _validate(payload, cik)
        (LOCAL / f"CIK{cik:010d}.json").write_bytes(payload)
    return json.loads(payload)


def submissions(cik, limiter, fetch=True):
    """Return filing metadata for a CIK, keeping only the small metadata block on disk."""
    name = f"CIK{cik:010d}-submissions.json"
    path = LOCAL / name
    if path.exists():
        return json.loads(path.read_bytes())
    if not fetch:
        raise OfflineCacheMiss(f"{name} is not cached under local/; run once with --fetch")
    item = _validate(_get(SUBMISSIONS.format(cik=cik), limiter), cik)
    meta = {key: item.get(key) for key in ("cik", "name", "tickers", "exchanges", "fiscalYearEnd", "sic", "stateOfIncorporation")}
    path.write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return meta


def fiscal_year_end(meta):
    """Return the calendar month and day of the issuer's fiscal year end from SEC metadata."""
    raw = meta.get("fiscalYearEnd") or ""
    match = re.fullmatch(r"(\d{2})(\d{2})", raw)
    if not match:
        raise ValueError(f"missing fiscalYearEnd metadata for CIK {meta.get('cik')}")
    return date(2000, int(match[1]), int(match[2])).strftime("%m-%d")
