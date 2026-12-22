# US Banking CRE Concentration and Funding Stress

Six [indicator definitions](indicators/) describe the US banking system's
commercial real estate concentration, right-tail solvency risk, securities
marks and funding fragility from quarterly FFIEC Call Report panel data served
by the FDIC BankFind Suite API. A shared [JSON Schema](indicator.schema.json)
describes the specification format.

```powershell
python -m pip install -r bank_cre_stress/requirements.txt
python bank_cre_stress/refresh.py --validate
python bank_cre_stress/refresh.py            # download panel + capital supplement, cross-foot, write local/snapshot.json
python bank_cre_stress/refresh.py --offline  # rebuild from the cached local/panel.json and local/capital_*.json, zero network
python bank_cre_stress/charts.py             # render assets/us_regional_bank_cre_tail.png
python bank_cre_stress/check_mcp.py
Push-Location bank_cre_stress; python -m unittest discover -s tests; Pop-Location
```

`local/` is gitignored and holds `snapshot.json`, the raw `panel.json` cache
(with its download timestamp) and the per-quarter capital caches. Without
`--offline` the refresh performs one paginated download of the panel plus a
four-column capital supplement (`RBCT1J`, `LNATRES`) merged by
`(CERT, REPDTE)`; both must come from the same RISVIEW index or the refresh
refuses to mix vintages. The FDIC server truncates pages larger than roughly
10,000 rows times 40 fields, so the client halves the page limit on a
truncated response and keeps the progress already made. `--offline` rebuilds
from the caches with zero network requests, defaults `--end` to the cached
panel's latest quarter, and preserves the original download time as
`snapshot_captured_at` (the rebuild time is `snapshot_rebuilt_at`).

## Indicators

| ID | Measures | Universe | Variants |
| --- | --- | --- | --- |
| `us_banks_cre_concentration_breach_share` | Share of banks with non-owner-occupied CRE above 300% of regulatory capital | USD 1bn-100bn assets | `asset_weighted`, `equity_capital_basis` |
| `us_banks_cre_to_capital_p90` | 90th percentile of non-owner-occupied CRE / regulatory capital | USD 1bn and above | `regional`, `median` |
| `us_banks_noncurrent_cre_rate` | Noncurrent CRE (90+ days past due or nonaccrual) / total CRE loans, dollar-weighted | All insured institutions | `regional`, `regional_bank_p90` |
| `us_banks_securities_to_equity_tail` | 90th percentile of AFS + HTM unrealized losses / equity capital | USD 1bn and above | `aggregate`, `regional` |
| `us_banks_brokered_deposits_share` | Brokered deposits / total deposits, dollar-weighted | All insured institutions | `regional`, `regional_bank_p90` |
| `us_banks_cre_breach_count` | Number of banks above the 300% threshold | USD 1bn-100bn assets | `system` |

Non-owner-occupied CRE is `LNRECONS + LNREMULT + LNRENRES - LNRENROW`
(construction and land development, multifamily, nonfarm nonresidential, less
owner-occupied nonfarm nonresidential). The 300% ratio is the interagency CRE
supervisory monitoring threshold; the 50%-growth prong of the guidance is not
part of these indicators. Percentiles interpolate linearly between order
statistics (Hyndman and Fan type 7). The regional tier is total assets from
USD 1 billion to under USD 100 billion; "large" is USD 1 billion and above.
Threshold, percentile and tier bounds are read from the validated spec JSON,
and the `asset_weighted` variant uses the same eligible reporter set as the
count share, weighted by `ASSET`.

## Capital denominator and the CBLR discontinuity

Regulatory capital `K` is total risk-based capital `RBC` whenever `RBC > 0`.
Since the Community Bank Leverage Ratio (CBLR) framework took effect in
2020 Q1, qualifying institutions do not file Schedule RC-R Part II and report
`RBC` as 0: 0 banks in 2019 Q4, 1,716 in 2020 Q1 and 1,926 (45.4% of all
reporters, including 248 regional banks holding USD 551 billion of assets) in
2026 Q3. For those reporters `K = RBCT1J + max(LNATRES, 0)` (Tier 1 capital
plus the allowance for loan and lease losses, floored at zero). A negative
`RBC` is capital insolvency, never rescued by the fallback: the ratio is left
undefined. Before 2020 Q1 a zero `RBC` is
undefined, and capital below USD 100 thousand or below 0.5% of total assets
leaves the ratio undefined, so a stub denominator can never produce an
astronomical ratio. The snapshot's coverage block reports the denominator mix
per quarter; before the fix only 772 of 1,033 regional banks entered the CRE
ratio, now 1,000 do (the other 33 are 13 branches of foreign banks that report
no capital and 20 rows barred by the row-level guard). Owner-occupied CRE
(`LNRENROW`) is reported by 1,020 of the 1,033 regional banks and is not the
cause of any exclusion.

## Source and endpoint

- **FDIC BankFind Suite API.** The FDIC relocated the public REST interface
  from `banks.data.fdic.gov/api` to `https://api.fdic.gov/banks`; the legacy
  host now redirects there. The client uses the relocated
  [`/banks/financials`](https://api.fdic.gov/banks/docs/) endpoint, which serves
  the quarterly RISVIEW panel of every FDIC-insured institution (about 4,300 to
  5,400 reporters per quarter in 2019-2026). Data are US Government works in
  the public domain (17 U.S.C. 105).
- **Parameter names changed.** The new API reads `filters` (plural); the legacy
  singular `filter` is silently ignored and would return the whole index.
  `limit` is capped at 10,000, `fields` is a comma-separated list of upper-case
  RISVIEW names, and `sort_by=REPDTE,CERT` with `sort_order=ASC` gives a
  deterministic page order. Requesting a quarter that is not yet published
  (for example 2026 Q4 before 2027-02-24) can fail at the connection level, so
  the refresh default end is the last quarter whose release window has closed.
- **Optional key.** The endpoint is unauthenticated today. The FDIC has
  announced a future Data.gov API key requirement; set `FDIC_API_KEY` when that
  happens (the client passes it as `api_key`).

## Point-in-time rules

- **Publication lag.** `REPDTE` is the quarter-end report date, not the
  publication date. Call Reports are due 30 days after quarter-end for banks
  with USD 1.5 billion or more in assets (45 days for smaller banks), and the
  FDIC publishes the finalized quarter about 45 to 55 days after quarter-end;
  the 2026 Q3 panel (REPDTE 2026-09-30) appeared in the API index on 2026-11-19,
  50 days later. Every observation carries `available_from = REPDTE + 55
  calendar days`, and the MCP `as_of` argument drops observations that were not
  yet published, so a backtest keyed on `REPDTE` alone commits a 45-day
  look-ahead error. The refresh default end is the last quarter whose 55-day
  window has closed (`2025-09-30` on 2026-01-15, `2026-03-31` on 2026-07-15 and
  `2026-06-30` on 2026-10-15).
- **Revised panel, not archival vintages.** The API serves the current revised
  RISVIEW panel (`risview_index` names the index and its creation timestamp),
  not initial Call Report filings. The snapshot therefore declares
  `vintage_mode: "publication_lag_gated_revised_panel"` with `snapshot_captured_at`;
  `as_of` gates the +55-day bulk publication lag over that revised panel and
  never claims to reconstruct the vintage seen on a historical date. An `as_of`
  earlier than `snapshot_captured_at` returns `as_of_precedes_capture: true` and
  an explicit `vintage_note`.
- **Survivorship.** The panel is the historical `REPDTE` cross-section: every
  institution that filed in that quarter, including banks that later failed or
  merged. `ACTIVE` is the FDIC's current active flag (1 for institutions that
  are still open today, 0 for those that have since closed or merged); it is
  not a point-in-time status, so filtering `ACTIVE:1` or joining to the live
  institutions list drops the later-inactive banks and understates stress. The
  coverage block reports institution counts by tier and the count with
  `ACTIVE = 1`.
- **Units.** Call Report dollar fields are in thousands of dollars
  (`ASSET = 1,000,000` is USD 1 billion); FDIC ratio fields such as `RBCRWAJ`
  are in percent. All indicators are ratios or counts and never mix the two.
- **Unknown is not zero.** A bank missing any field of a ratio is excluded from
  that ratio; `n` on each observation counts the contributors and `excluded`
  counts institutions barred by the row-level guard.

## Cross-footing guard and row-level exclusion

Before any indicator is computed, `crossfoot.py` verifies ten accounting
identities on every institution-quarter: assets equal liabilities plus equity;
domestic deposits are within total deposits; CRE components are within gross
loans and within real estate loans; nonfarm nonresidential loans equal
owner-occupied plus other nonfarm nonresidential; owner-occupied nonfarm
nonresidential is within nonfarm nonresidential; 90+ day past-due CRE is within
noncurrent CRE (FDIC `NCRE*` totals already include past-due balances);
noncurrent CRE is within CRE loans; brokered deposits are within total
deposits; and AFS fair value plus HTM amortized cost is within total
securities. Tolerance is the
greater of USD 1 million and 0.01% of the base. The FDIC `EQ` field is the RIAD
total equity capital, which differs from the balance-sheet plug on about 0.7%
of rows in a typical quarter (and by up to 1.5% of assets for a handful of
banks above USD 1 billion), so exact equality on every row is unattainable. The
panel-wide circuit breaker fails when a quarter's failure share for any identity
exceeds 2%, when a bank with USD 1 billion or more in assets breaks its balance
sheet by more than 2% of assets, when a quarter reports fewer than 4,000
institutions, or when a quarter has no eligible reported observation at all
(every row unknown or failed); a 1,000x unit shift, a misaligned column or a
wrong filter always trips it. A quarter that silently drops out of the download
cannot pass either: the fetcher rejects any `REPDTE` outside the requested
window and requires every expected calendar quarter-end to be present with at
least 3,000 institutions, and the offline rebuild runs the same schedule check
on the cached panel.

Row-level failures are not kept in the aggregates. A row that fails an
identity relevant to a metric family, or that reports negative balances,
non-positive assets or equity, is barred from that family: the balance-sheet
and the CRE loan-category identities (including the owner-occupied split and
the past-due/noncurrent identity) gate the CRE concentration and percentile
indicators, the balance-sheet and securities identities gate the securities
marks, and the two deposit identities gate the brokered-deposit aggregates (a
balance-sheet plug gap does not distort a deposit ratio). In 2026 Q3 that
bars rows from each family under `excluded_failed_rows` in the coverage block
and as `excluded` on every observation. `--crosscheck` also compares the
latest quarter's reporter count with the live `ACTIVE:1` count.

## MCP server

`python bank_cre_stress/mcp_server.py` serves the same four tools as the USD
liquidity catalog over stdio: `list_indicators`, `get_spec(indicator_id)`,
`get_latest(indicator_id, variant?, as_of?)` and `get_history(indicator_id,
start?, end?, variant?, as_of?)`. Observation rows are `{date, available_from,
value, n, excluded}`; `start` and `end` bound the report-date window, `as_of`
applies the publication lag to the revised panel. Every response carries
`vintage_mode`, `vintage_note`, `risview_index` and `snapshot_captured_at`. The
server reads `local/snapshot.json` on each call and makes no network requests.

## Securities marks and equity

The securities tail measures amortized cost less fair value on AFS and HTM
debt securities. AFS marks already flow through accumulated other comprehensive
income into `EQ`, so the ratio compares total mark-to-market depreciation
against a book equity figure that has absorbed the AFS part; HTM losses are not
in equity at all. It is a stress gauge, not a booked loss.

## Uninsured deposits

Banks with USD 1 billion or more in assets disclose estimated uninsured domestic
deposits on Schedule RC-O memorandum items (FDIC RIS field `DEPUNA`); smaller
banks are exempt from that estimate and it excludes foreign-office deposits.
`BRO / DEP` is used because brokered deposits are reported uniformly by every
Call Report filer, so one wholesale-funding fragility measure covers all 4,000-plus
banks; it is a proxy for non-core funding, not for the uninsured share.

## Frozen evidence through 2026 Q3 (REPDTE 2026-09-30, usable 2026-11-24)

Panel: 149,112 institution-quarters across 31 quarters (5,428 reporters in
2019 Q1 falling to 4,284 in 2026 Q3), FDIC index `risview_20261119164126`
created 2026-11-19, captured 2026-12-21. All cross-footing circuit breakers
passed (worst per-quarter failure share 0.74%).

- **CRE tail.** The 90th percentile regional non-owner-occupied CRE to
  regulatory capital ratio has stayed above the 300% supervisory threshold for
  the whole window: 352% in 2019 Q1, a trough of 329% in 2021 Q1, a peak of
  367% in 2024 Q1 and 344% in 2026 Q3. The share of regional banks above 300%
  rose from 15.7% (2021 Q2-Q3) to 23.5% (2023 Q1) and eased to 17.9% (179 of
  1,000 eligible regional banks, 20 barred by the row guard) in 2026 Q3; the
  asset-weighted share is 15.6%.
- **Delinquency.** The system noncurrent CRE rate bottomed at 0.43% in 2022 Q3
  and has held near 1.2% since 2024 Q2 (1.21% in 2026 Q3); the regional
  aggregate is 1.04% and the regional bank-level 90th percentile 2.19%.
- **Securities marks.** The 90th percentile AFS plus HTM unrealized loss to
  equity for banks above USD 1 billion jumped from 2.6% (2021 Q4) to 80% (2022
  Q3), eased to 26% by 2026 Q2 and rebounded to 40% in 2026 Q3; the aggregate
  system-wide ratio is 18.4%.
- **Funding.** Brokered deposits were 7.8% of total deposits in 2019, fell to
  3.0% in 2022 Q1, climbed back to 7.2% in 2023 Q4 and stand at 5.6% in 2026
  Q3 (regional aggregate 6.0%, regional bank-level 90th percentile 14.0%).

The chart `assets/us_regional_bank_cre_tail.png` is regenerated by
`charts.py` from the snapshot; the renderer measures every text box at the
export resolution and refuses to save when any text leaves the canvas margin or
overlaps other text.
