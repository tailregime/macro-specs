"""Cache federal observations, retaining the requested ALFRED vintage in each header."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import time

import pandas as pd
import requests

ROOT = Path(__file__).resolve().parent
CACHE = ROOT / "local"
CURVE = "DGS3MO DGS6MO DGS1 DGS2 DGS3 DGS5 DGS7 DGS10 DGS20 DFII10".split()
MONTHS = pd.period_range("2015-12", pd.Timestamp.today().to_period("M") - 1, freq="M")


def fetch(pair):
    key, day = pair
    host = "alfred" if day else "fred"
    url = f"https://{host}.stlouisfed.org/graph/{host}graph.csv?id={key}"
    if day:
        url += "&vintage_date=" + day
    path = CACHE / f"{key}{day}.csv"
    if day and path.exists():
        return
    for n in range(4):
        try:
            r = requests.get(url, timeout=35)
            r.raise_for_status()
            if key not in r.text.splitlines()[0] or len(r.content) < 5000:
                raise ValueError(r.text[:70])
            path.write_bytes(r.content)
            return
        except (requests.RequestException, ValueError, IndexError):
            time.sleep(2**n)
    print("Missing", key, day, flush=True)


if __name__ == "__main__":
    CACHE.mkdir(exist_ok=True)
    jobs = [(k, "") for k in CURVE]
    jobs += [
        (k, str(m.end_time.date())) for m in MONTHS for k in ("UNRATE", "CPILFESL")
    ]
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(fetch, jobs))
