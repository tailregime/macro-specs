# Private Credit Stress: SEC-Reporting BDC Regime Indicators

Four [indicator specifications](indicators/) describe a US private credit stress index built from
a transparent basket of eight SEC-reporting business development companies: ARCC (CIK 1287750),
OBDC (1655888), BXSL (1736035), FSK (1422183), GBDC (1476765), MAIN (1396440), HTGC (1280784)
and PSEC (1287032). Every input is a US GAAP XBRL fact from [SEC Company Facts]
(https://www.sec.gov/search-filings/edgar-application-programming-interfaces); no other data source is used.

| ID | Measures | Reading |
| --- | --- | --- |
| `private_credit_bdc_fv_to_cost` | Portfolio fair value / amortized cost, % | Below 100% = broad loan markdowns before defaults surface |
| `private_credit_bdc_pik_share` | PIK income / total investment income, % | Interest paid with more debt instead of cash |
| `private_credit_bdc_unrealized_depreciation_rate` | Quarterly net markdown rate on average portfolio cost, % | Unrealized marks plus realized losses over matched legs, not annualized |
| `private_credit_bdc_debt_to_nav` | Total borrowings / net assets, % | Balance-sheet leverage of the lender |

Each observation reports the dollar-weighted aggregate (ratio of summed legs), the equal-weight
mean, median, minimum, maximum and population dispersion across issuers, the issuer list,
`complete_basket` and `sufficient_coverage` (at least four issuers). The markdown observation also
carries `unrealized_rate`, `realized_rate` and the unrealized-only aggregate over its wider issuer set.
[JSON Schema](indicator.schema.json) adds `publication_lag`, `pitfalls`, `tag_dictionary` and a
structured `components` array (role, dictionary concept, unit, SEC endpoint, description) to the
catalog format used by `ai_capex_credit`.

```sh
python -m pip install -r private_credit/requirements.txt
python private_credit/refresh.py --validate
python private_credit/refresh.py --fetch --as-of 2026-12-21   # network: collects SEC payloads into local/
python private_credit/refresh.py --as-of 2026-12-21 --freeze   # offline: rebuilds from cached payloads
python -m unittest discover -s private_credit/tests            # offline, uses the frozen snapshot
python private_credit/check_mcp.py                             # offline MCP round trip
```

`--fetch` is the only mode that touches the network; it caches Company Facts and Submissions
payloads under the gitignored `local/` directory and never downloads a file twice. Without
`--fetch` a missing payload raises an explicit offline cache-miss error instead of downloading. `data/frozen_snapshot.json` (schema version 2,
one record per filing vintage with its SEC `filed` date) and `data/tag_coverage.json` are the
committed evidence frozen on 2026-12-21, with the SHA-256 of each source payload in the snapshot.

## Tag resolution (live inspection on 2026-12-21)

`tag_dictionary.json` is the canonical, auditable map from concept to US GAAP element, in
precedence order. None of the eight issuers reports these line items through a company-specific
extension namespace in Company Facts; the "custom tag" problem is one of US GAAP element variants:

- **Total investment income** is `GrossInvestmentIncomeOperating` for all eight issuers.
- **PIK income** resolves through families that are never mixed: `InterestAndDividendIncomeOperatingPaidInKind`
  (OBDC), else `InterestIncomeOperatingPaidInKind` plus `DividendIncomeOperatingPaidInKind` when
  reported (ARCC, GBDC, FSK, HTGC, PSEC, sparse BXSL). ARCC tagged its 2023 face-statement PIK lines
  in the `us-gaap-supplement` namespace, which Company Facts omits; the note-level elements
  `PaidInKindInterest` and `DividendsPaidinkind` are therefore **excluded** because they understate
  PIK income (ARCC FY2022: $30M under the note element versus $138M on the statement of operations).
  ARCC's 2023 PIK quarters enter the series through the comparative columns of its 2024 filings,
  dated when those filings were made. MAIN and BXSL after June 2023 report no PIK line.
- **Cost and fair value** are `InvestmentOwnedAtCost` and `InvestmentOwnedAtFairValue`.
  `InvestmentOwnedUnrecognizedUnrealizedAppreciation` is not reported by the basket.
- **Debt** is `DebtInstrumentCarryingAmount` (all borrowings, including credit facilities and CLO or
  SPV debt); `LongTermDebt` is the fallback. **Net assets** is `StockholdersEquity`; HTGC filings
  through June 2023 tag it only as `AssetsNet`, a credit balance whose magnitude is used and must
  reconcile with the balance-sheet guard. FSK and PSEC present redeemable preferred in
  `TemporaryEquityCarryingAmountAttributableToParent`.
- **Marks** use `DebtAndEquitySecuritiesUnrealizedGainLoss` / `...RealizedGainLoss` (investments
  only) and fall back to the broad `InvestmentDerivativeAndForeignCurrency...OperatingAfterTax`
  statement lines used by ARCC, OBDC and BXSL, which also carry derivative and FX marks.

`data/tag_coverage.json` records, per issuer, which dictionary tags appear in Company Facts
**filed on or before the cutoff**, with fact counts and first and last period end and filing date.

## Publication lag and point-in-time vintages

Every issuer quarter exists once per filing that reports it: the original 10-Q or 10-K, a
comparative column in a later filing, or an amendment. Each record keeps its own SEC `filed` date,
and an `as_of` query rebuilds the basket from the records filed by that date, taking the earliest
filed vintage per issuer that carries the indicator's legs. On this basket, 10-Qs are filed
**24 to 43 days after the fiscal quarter end (median 37)** and 10-Ks **35 to 70 days (median 52)**;
the regulatory deadlines are 40 and 60 days for large accelerated filers (90 days otherwise).
Fiscal year-ends are staggered, verified from SEC submissions metadata: **PSEC June 30, GBDC
September 30**, the other six December 31. At `as_of=2026-11-08`, seven BDCs had filed their
September 2026 quarter and the server returns the seven-issuer aggregate (98.84%); GBDC's 10-K
arrives on 2026-11-17 and completes the basket (98.67%).

When Company Facts lacks the original filing (OBDC's Q3 2023 survives only as a 10-Q/A; PSEC's
September 2023 quarter only appears as a comparative in the February 2024 10-Q), the earliest
filing that carries the facts becomes the vintage, flagged `amended_filing` or
`comparative_column`; comparative income-statement columns count even when no balance sheet is
restated. An annual (10-K or 10-K/A, however late) flow is never emitted as a discrete Q4 unless
the nine-month, half-year or discrete prior-quarter legs have been filed and subtracted.

## Cross-footing guards (every ingested record)

- **Balance sheet**: `Assets = Liabilities + Temporary Equity + Net Assets` within twice the
  reporting rounding unit. A failure or a non-positive net-asset value rejects the record.
  `StockholdersEquity` is read as signed (negative means insolvency); the `AssetsNet` credit
  balance is normalized only when it reconciles with assets minus liabilities. Through 2026-09-30:
  270 records pass, 0 fail; 215 comparative-only records carry no complete balance sheet. A
  constituent enters an indicator only with complete legs, a passing guard and a valid ratio.
- **Fair value**: the GAAP schedule `Cost + |Appreciation| - |Depreciation| = Fair Value` and
  `|Appreciation| - |Depreciation| = Net` are checked only when the schedule tags sit on the
  GAAP cost basis (`gaap_cross_footed`, gap stored in `fair_value_gaap_gap_usd`); a same-basis
  schedule that does not reconcile is `fails` and rejects the record. When the tax footnote uses a
  different cost basis its legs are never compared with GAAP cost or fair value: its internal
  consistency is reported as `tax_schedule_consistent` or `tax_schedule_inconsistent` (FSK's net
  figure does not equal its gross legs, a $726M gap in 2026 Q3) without judging GAAP values.
  Statuses through 2026-09-30: `tax_schedule_consistent` 143, `cost_and_fv_verified_no_schedule`
  94, `tax_schedule_inconsistent` 36, `fails` 0; gross legs are read as magnitudes either sign.
- **PIK bounds**: `0 <= PIK <= Total investment income`. A failure withholds the PIK value and
  rejects the record; 156 records pass, none fails, 329 carry no PIK line.

## Frozen evidence through 2026-12-21 (latest quarter 2026 Q3, filed by 2026-11-17)

Coverage-qualified (at least four issuers) extremes:

- **Fair value / cost**: the aggregate trough of the 2022 rate-hike episode was **98.85% in 2022 Q4**
  (8 issuers); the basket recovered to **100.5% in 2025 Q1** and marked down again to **98.36% in
  2026 Q2**, the lowest reading of the series, and **98.67% in 2026 Q3**. The equal-weight dispersion
  widened from 3.6 to 6.9 points, with MAIN structurally above 100% (117%) and FSK at 91.0%.
- **PIK share**: **10.3% in 2022 Q3** and a peak of **17.3% in 2024 Q4** (6 issuers), easing to
  **13.2% in 2026 Q3**. ARCC alone runs at 14.9% (2023 Q1) to 16.4% (2026 Q3).
- **Net markdown rate**: the largest quarterly write-down is **1.49% of average cost in 2026 Q1**
  (8 issuers, unrealized marks plus realized losses), against 0.2-0.7% in most of 2025.
- **Debt / net assets**: **119% at the 2022 Q3 markdown trough**, deleveraged to **104% in 2023 Q4**,
  and **110-115% through 2026** as marks reduce net assets.

Structured XBRL for BDC financial statements (17 CFR 229.601) reaches Company Facts with the
FY2021 and FY2022 filings: the 2021 Q4 row carries 6 issuers, 2022 Q3 onward 7-8, and 2019-2021
values do not exist and are never interpolated. The chart therefore starts at 2021 Q4 and the
2020 COVID shock lies before coverage.

## Chart

`outputs/private-credit-bdc-fair-value-and-pik.png` (2360 x 1800 px, 2x of 11.8 x 9.0 in) is the
parchment `#FBF6EE`, burgundy `#9B2C2C`, steel blue `#234E70` editorial chart with a serif title,
thin ink top border and tabular numerals; a copy is committed at
`docs/assets/private-credit-bdc-fair-value-and-pik.png`. Both panels share an x-axis from 2021 Q4
through 2026, y-axes span the true data minimum and maximum with headroom, quarters with fewer
than four issuers are omitted, and the test suite asserts zero clipped data, zero overlapping text
and zero text outside the figure.

## MCP

`python private_credit/mcp_server.py` serves `list_indicators`, `get_spec`, `get_latest` and
`get_history` over stdio, reading `local/snapshot.json` when present and the frozen snapshot
otherwise. `get_latest` and `get_history` accept `as_of` (YYYY-MM-DD, not after the snapshot
cutoff) and reconstruct the basket from every vintage record filed on or before that date, with
at least four constituents, returning `snapshot_source`, `as_of`, `publication_lag` and the filing
date of every point.

Source: SEC EDGAR Company Facts and Submissions APIs, https://www.sec.gov/search-filings/edgar-application-programming-interfaces
