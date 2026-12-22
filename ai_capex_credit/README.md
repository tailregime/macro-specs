# AI CapEx and Credit

Five [indicator definitions](indicators/) describe hyperscaler cash flow, lease
liabilities, single-name credit, Oracle option skew, and semiconductor margins.
The CLI builds offline from frozen inputs and writes three 2× PNGs, a standalone
HTML card, a research JSON, and a snapshot hash manifest.

```sh
python -m pip install -r ai_capex_credit/requirements.txt -r usd_liquidity/requirements.txt
python ai_capex_credit/refresh.py --validate
python ai_capex_credit/refresh.py --fetch --as-of 2026-12-21
python ai_capex_credit/refresh.py --as-of 2026-12-21
python -m unittest discover -s ai_capex_credit/tests
python -m unittest discover -s usd_liquidity
```

`--fetch` collects missing SEC and Observatory files into `ai_capex_credit/local/`
using standard proxy discovery. Preserve those files to reproduce the same
vintage. `--as-of` defaults to the current date and gates data availability on
an inclusive date. A later download can include provider corrections. Compare
the hashes in `outputs/snapshot_manifest.json` before comparing rebuilds.
Without `--fetch`, the CLI performs zero network requests.

## Filings and fiscal calendars

- **OCF, CapEx and FCF.** SEC 10-Q cash-flow facts are year-to-date. Q2 and Q3
  subtract the preceding cumulative fact with the same concept and fiscal
  start. Q4 subtracts the nine-month value from FY, equivalent to FY minus
  Q1 through Q3. The extractor checks exact interval boundaries, permits 52-
  and 53-week years, and rejects missing or incompatible legs. Cash CapEx
  measures PP&E purchases. The denominator must be positive for an intensity
  reading. [SEC Company Facts](https://www.sec.gov/search-filings/edgar-application-programming-interfaces)
- **Availability.** Each company-quarter is frozen at its original 10-Q or
  10-K `filed` date. Current-period facts must share the original accession.
  Prior cumulative legs must have been filed by that date, with unamended
  filings preferred. `fy` and `fp` in a comparative can describe the filing that carries
  it. The extractor identifies the current accounting period, uses cash-flow
  durations to disambiguate fiscal quarters when available, and retains
  missing values. The filings clock has daily resolution. The original fiscal
  quarters of Microsoft, Oracle and NVIDIA differ from calendar fiscal
  quarters. For the cloud cohort, each member is assigned to the calendar
  quarter containing its fiscal end. Aggregate cash flow and the ratio of sums
  require every constituent and are available on the last member's filing date.
- **Lease commitments.** Discounted operating and finance lease liabilities
  use a disclosed total or current plus noncurrent. The combined amount is
  available only with both legs. Keep undiscounted maturity schedules and
  uncommenced lease commitments separate to avoid double counting. Uncommenced
  commitments use consolidated USD filing-note contexts tied to the original
  accession. The collection fetches the latest snapshot for all five issuers
  and Oracle filings from 2025 onward. Company-specific tags and disclosure
  scope limit coverage. Meta's latest filing does not present a separately
  identifiable finance lease liability in the available facts.
  [Oracle lease note](https://www.sec.gov/Archives/edgar/data/1341439/000119312526497485/orcl-20261130.htm)
  [Meta Form 10-Q](https://www.sec.gov/Archives/edgar/data/1326801/000162828026066773/meta-20260930.htm)

## Market inputs

- **CDS.** The issuer CSVs contain derived daily aggregates from the SEC
  security-based swap tape disseminated by DTCC. The publisher permits
  derived-series use with attribution to **Open-Sourced Rates Observatory,
  irates.today**. Local snapshots are excluded from Git. The pipeline keeps
  only finite `cds_5y_bp > 0` observations. `cds_prints` counts all tenors.
  Comparisons use intersecting print dates and are affected by sparse trading,
  upfront conversions and historical corrections. Published observations can
  include extreme individual prints. [Observatory methodology and terms](https://irates.today/about.html)
- **ICE BofA OAS via FRED.** `BAMLC0A0CM` (IG), `BAMLC0A4CBBB` (BBB), and
  `BAMLH0A0HYM2` (HY) are copyrighted and marked pre-approval required. Run
  `--private --fetch` with an authorized `FRED_API_KEY`, or place authorized
  FRED CSVs under `local/` named by series ID with `observation_date` and the
  named series columns. Internal reports express OAS in bp and compare on
  shared dates. ICE Data Indices' terms prohibit reproduction and distribution
  without prior written permission. ICE and BofA marks require prior approval
  and ICE Data does not sponsor, endorse or recommend FRED or its products.
  [FRED terms](https://fred.stlouisfed.org/legal/terms/)
  [ICE index notices](https://fred.stlouisfed.org/series/BAMLC0A0CM)
- **ORCL options.** `--private` accepts an authorized
  `local/ORCL-options.json` Nasdaq chain and `local/ORCL-options.meta.json` with
  `observed_at` (ISO timestamp with timezone), `spot`, decimal continuous
  `rate` and `dividend_yield`, and an `authorization_reference`. Source those
  assumptions on the observation date. The solver uses positive, uncrossed
  bid/ask mids, a single June 2027 expiry nearest June 18 with usable prices,
  and ACT/365 based on the New York observation date, which also gates cutoff
  eligibility. The targets are 80% put minus 120% call and 65% or 50% put minus
  ATM put IV. A target needs an exact strike or same-side brackets no wider
  than 10 moneyness points. The European-equivalent IVs simplify American
  exercise and discrete dividends. The public Nasdaq endpoint returned HTTP
  403 and its website terms restrict automated extraction and research reuse.
  The public card uses CDS. The authorized options and OAS paths write only
  under `local/internal/`.
  [Nasdaq terms](https://www.nasdaq.com/legal)

## Semiconductor event study

The requested window is 2009–2026 over NVDA, AVGO, MU, AMD, TXN and INTC.
Broadcom uses Avago (CIK 1441634), Broadcom Ltd (1649338) and Broadcom Inc.
(1730168). This follows the acquiring issuer's reporting history. Early
Company Facts coverage varies by issuer, with AMD's usable history starting
in June 2010 and Avago's in January 2011. Gaps break the fiscal-quarter
sequence and are visible in the HTML coverage table. Gross profit can be
recovered as revenue less cost. NVIDIA's FY2021 Q4 bridges a verified
consolidated revenue-tag change. [NVIDIA FY2021 Q4 financial results](https://nvidianews.nvidia.com/news/nvidia-announces-financial-results-for-fourth-quarter-and-fiscal-2021)

A peak exceeds the immediately prior quarter, followed by a drop of at least
150 bp within two contiguous quarters that both stay below the peak. Each
confirmation enters the episode list. An issuer with flat or growing YoY
operating income at the peak records a hit at its first YoY decline within
four quarters. A false alarm requires all four observations to be available
and none declining. Missing follow-up is censored. A peak coinciding with
ongoing contraction is counted separately. YoY contraction means dollar
operating income fell relative to the same fiscal quarter a year earlier,
including quarters with negative prior income. The YoY margin diagnostic
flags peaks where the year-over-year margin change weakened relative to the
preceding quarter’s year-over-year margin change.

Peak-quarter lead is known retrospectively. Signal lead is the filing date of
the YoY operating-income turn minus the latest filing date of the quarters
needed to establish the peak and confirming drop. Leads retain their sign and
use elapsed days divided by 30.4375 for months. Both the 150 bp study and the
200 bp material subset use their own confirmation dates. The chart shows the
material sample's gross-margin change from its peak as the median and middle
50% at each offset, with the deepest observed declines listed separately.
`research.json` retains both sets of episodes and their margin and income
paths. Rates are shares of scored alarms and episodes can overlap.

The calendar panel assigns issuer fiscal quarters to the nearest calendar
quarter end. Aggregate margins divide the six issuers' summed gross profit
or operating income by summed revenue. YoY contraction means the six-issuer
operating-income sum is below the same calendar quarter one year earlier.
The latest constituent filing dates determine aggregate availability. Each
contraction window compares its first observed filing with the filing for
the highest aggregate gross margin from four quarters before through onset.
The first observed contraction is marked when earlier comparisons are missing.

## Frozen evidence through 2026-12-21

- **Cash flow.** Big 5 FCF moved from **+$4.836bn in 2026 Q2** to **−$31.822bn
  in 2026 Q3**, the latest complete cohort quarter. Big 4 ex Oracle was
  **−$26.426bn** in Q3. Oracle, Amazon, Alphabet and Meta had at least one
  negative quarter in 2025–26. Microsoft stayed positive and exceeded 80%
  once. Every issuer exceeded 80% at least once. Oracle's November 2026
  quarter reported **−$24.418bn** FCF, **$53.003bn** recognized lease liabilities,
  and **$263bn** additional uncommenced commitments.
  [Oracle Form 10-Q](https://www.sec.gov/Archives/edgar/data/1341439/000119312526497485/orcl-20261130.htm)
- **Credit.** On shared print dates, Oracle's median premium versus Microsoft
  was **151.25 bp (30 days)** and CoreWeave's was **698.55 bp (28 days)**.
  Matched medians versus Alphabet were **149.25 bp (36 days)** and **750.95 bp
  (30 days)**. [Oracle tape](https://irates.today/name/oracle.html)
  [CoreWeave tape](https://irates.today/name/coreweave.html)
- **Chips.** **49 confirmed peaks** yielded **30 scored alarms**,
  **15 already contracting** and **4 censored**. **21 hits (70%)** and
  **9 false alarms (30%)** gave a median lead among hits of **5.98 months**
  from the quarter-end peak and **0.00 months** from the confirming SEC
  filing. **9 of 21** hits were filed after signal confirmation, **9** on
  the same day, and **3** before. The **39 material rollovers** yielded
  **19 hits**, **5 false alarms**, **12 already contracting**, and **3 censored**.
  Their median filing lead was **0.00 months**. **8 of 19** hits were filed
  after confirmation, **8** on the same day, and **3** before.
  [SEC source](https://www.sec.gov/search-filings/edgar-application-programming-interfaces)
