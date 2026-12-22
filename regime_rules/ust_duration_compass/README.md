# U.S. Treasury duration compass

A historical, impersonal research rule. Gear numbers identify maturity buckets.
They are neither prices nor personalized allocations. The split is retrospective.
The thresholds are design assumptions and the later sample is a chronological
holdout, with no claim of a live or independently preregistered test.

## Reproduce

From the repository root, install the dependencies in this directory's
`requirements.txt` in addition to the unified server test dependencies. Run
`python -m regime_rules.ust_duration_compass.research` and
`python -m regime_rules.ust_duration_compass.charts` offline. The former rebuilds
`snapshot.json`, plus daily and compounded monthly returns in ignored `local/`.
The last calendar month of returns can be partial. The MCP reader only needs the
JSON snapshot. Query `ust_duration_compass` with an explicit UTC as-of date.
The numeric value is the gear. Score contributions sum to valuation plus timing,
with the rounding residual assigned to each axis's largest leg. Each change
driver is a difference in score points. Gear changes are separate discrete steps.

To update from official endpoints run `python -m regime_rules.ust_duration_compass.fetch`
then add `--freeze` to the research command and regenerate the charts. Review
the new dates, data gaps and results before replacing a frozen publication.
Raw CSV files stay in the local cache. No API key is needed.

## Decision clock and factors

- [Federal Reserve H.15](https://www.federalreserve.gov/releases/h15/) via
  [FRED](https://fred.stlouisfed.org/series/DGS10) supplies daily percent rates.
  Use complete joint dates only, with the last curve through month end for
  decisions. The rate panel uses current historical prints. Late corrections
  are possible. It does not have the revision protection of the BLS panel.
- Each decision uses the entire last 24 observation months from one calendar
  month-end ALFRED vintage of BLS [unemployment](https://alfred.stlouisfed.org/series?seid=UNRATE)
  and [core CPI](https://alfred.stlouisfed.org/series?seid=CPILFESL). Validate the
  vintage in the CSV header. Exclude the decision month even if present.
  The vintage date is a conservative availability bound, not an inferred
  payroll or inflation release date. Publish the completed decision at the
  following UTC midnight. Trade at the first joint close thereafter, with
  the old gear earning that day's return. Initialize at the first 2016 close.
- The unemployment gap is the latest complete three-month mean less the
  minimum of the preceding twelve three-month means, in percentage points.
  Missing observations invalidate their overlapping means. Require at least
  eight valid baseline windows and expose the count. This is a gap-tolerant
  variant when surveys are missing. Core inflation momentum is the difference
  between two twelve-month percentage changes three months apart. Fall back
  separately to the latest computable month for each input. Reject lags over
  four observation months. Never fill a missing release with a later vintage.
- With percentage-point inputs, clip each term to 0 through 100 before averaging.
  Valuation averages 20 times nominal 10Y, 25 times (DFII10 + 1), and
  50 + 25 times the 10Y less 2Y spread. Timing averages 25 + 100 times the
  unemployment gap, 50 minus 50 times core momentum and 50 minus 100 times
  the three-month 10Y yield change. Round axes to two decimals.
- For the sum of both scores, use gear 1 below 70, 2 from 70 and 3 from 100.
  Only timing at or above 50 unlocks gear 4 from 130 and gear 5 from 155.
  Invalid inputs have no gear.

## Daily synthetic benchmarks

| Gear | Maturity | Par tenor | Shorter curve node |
|---|---|---:|---:|
| 1 | <1Y Cash/T-Bills | 6M | 3M |
| 2 | 1-3Y Short | 2Y | 1Y |
| 3 | 3-5Y Belly | 5Y | 3Y |
| 4 | 7-10Y Intermediate | 10Y | 7Y |
| 5 | 10Y+ Long | 20Y | 10Y |

Reset to par each close. For starting decimal yield y, shorter yield z, ending
same-tenor yield e, tenor M, shorter tenor L and elapsed years h (ACT/365.25),
use semiannual coupon pricing with q = 1 + y/2. Modified duration D and convexity
C follow by differentiating the fixed-coupon present value at par.

```
D = (1 - q^(-2M)) / y
C = 2 (D - M q^(-2M-1)) / y
roll = (z - y) h / (M - L)
move = e - y + roll
return = y h - D (e - y) - D roll + C move^2 / 2
```

At zero yield D = M and C = M (M + 0.5). The local slope approximates aging
along the starting curve. The approximation omits coupon calendars, higher
orders, financing and execution slippage beyond the assumed **10 bp of wealth**
deducted once per gear change, regardless of distance. At the first common
trading close of the next month (T+1 after the month-end signal), apply
`NAV[t] = NAV[t-1] * (1 + old_gear_return[t]) * (1 - 0.001 * switch[t])`.
Benchmark resets have no
cost. These are constant-maturity proxies with varying modified duration.
They do not replicate a tradable index or guarantee an arbitrage-free fitted curve.
Compound daily returns, annualize on calendar time and reset the high-water
mark to one for each comparison period. Gear 5 is a 20Y constant-maturity par
bond proxy with modified duration near 13 years at 4.5% (sample range 11.8 to
18.3 years). A 20Y+ index can hold longer maturities, so an illustrative
duration near 17 years for that broader basket is consistent with this gap.

CAGR uses the first included return's previous close through the final close.
The initial January 4, 2016 observation starts at par with zero elapsed days.
IS spans 1,823 days. OOS begins at the December 31, 2020 close and includes
four days through January 4, 2021, giving 2,178 days and 4,001 days in total.


## Frozen results through December 18, 2026

Each cell shows CAGR / maximum daily drawdown. The rule changed gear 10 times
in the first period and 23 in the second. The second period includes a partial
December. The five benchmarks use the same observation calendar.

| Series | IS 2016-2020 | OOS 2021-2026 | Full period |
|---|---:|---:|---:|
| Compass after costs | 2.52% / -1.06% | 0.73% / -6.28% | 1.54% / -6.28% |
| Cash / T-Bills | 1.46% / -0.12% | 3.22% / -0.35% | 2.42% / -0.35% |
| Short | 2.01% / -0.98% | 1.71% / -5.54% | 1.85% / -5.54% |
| Belly | 3.51% / -4.55% | -0.07% / -14.12% | 1.54% / -14.59% |
| Intermediate | 4.89% / -9.97% | -2.14% / -24.05% | 1.00% / -26.54% |
| Long | 6.64% / -17.73% | -5.20% / -37.37% | 0.02% / -42.85% |

The conservative rule gave up 2.37 and 4.13 annual percentage points against
intermediate and long duration in the first period. In the second it reduced
maximum drawdown by 17.77 and 31.09 points respectively. Both cash and short
duration beat the rule on return and drawdown in that second period and over
the full sample. Only ten monthly decisions reached gear 4. None reached gear 5,
so the uppermost gear has boundary tests but no observed holding experience.

The October 2025 gap in both BLS series affects several later windows. At the
November 2026 decision, nine unemployment baseline windows were complete and
the latest usable inflation comparison ended in September 2026. October 2026
core CPI was visible but lacked its year-earlier denominator.

[Wealth and drawdowns](ust_compass_nav_drawdown_2x.png) |
[Score plane and decisions](ust_compass_quadrant_gearbox_2x.png)
