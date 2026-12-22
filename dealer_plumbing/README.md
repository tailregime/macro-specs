# Dealer plumbing and Treasury auction takedown

Eight [indicator specifications](indicators/) describe how much of each coupon
Treasury auction primary dealers end up owning and how they finance that
inventory. A shared [JSON Schema](indicator.schema.json) describes the
specification format. Every spec carries an explicit `publication_lag` and a
`pitfalls` list, because both source families are published after the date
printed on the observation.

| ID | Family | Frequency | Unit | What it measures |
| --- | --- | --- | --- | --- |
| `treasury_auction_dealer_share` | Treasury investor class | monthly | % | Dealers and brokers share of total accepted coupon auction allotments |
| `treasury_auction_foreign_share` | Treasury investor class | monthly | % | Foreign and international share of coupon auction allotments |
| `treasury_auction_investment_fund_share` | Treasury investor class | monthly | % | Investment funds share of coupon auction allotments |
| `treasury_auction_soma_share` | Treasury investor class | monthly | % | SOMA bids tendered inside coupon auctions (add-ons excluded) |
| `treasury_auction_bid_to_cover` | Treasury Fiscal Data | monthly | x | Total tendered divided by total accepted across coupon issues |
| `nyfed_pd_net_treasury_coupons` | NY Fed primary dealer | weekly | $B | Net outright position in Treasury coupons (bills, FRNs, TIPS excluded) |
| `nyfed_pd_treasury_repo_net` | NY Fed primary dealer | weekly | $B | Treasury repo minus reverse repo (dealer cash financing of inventory) |
| `nyfed_pd_treasury_fails` | NY Fed primary dealer | weekly | $B | Treasury fails to deliver; variant `fails_to_receive` |

```sh
python -m pip install -r dealer_plumbing/requirements.txt
python dealer_plumbing/refresh.py --validate
python dealer_plumbing/refresh.py
python dealer_plumbing/charts.py
python -m unittest discover -s dealer_plumbing
python dealer_plumbing/mcp_server.py
```

The refresh writes `dealer_plumbing/local/snapshot.json` (gitignored, format
version 2) with the full history, the latest observation, `available_at` on
every row, the source vintages and the accounting reports. A failed check
leaves the previous file untouched, and the MCP server rejects an outdated
snapshot version with a message to re-run the refresh. `--start` and `--end`
slice every indicator together, so a window must contain at least one
published observation of each series; the release calendar for coupon months is
always judged on the full Treasury workbook, never on the window alone. The MCP server
reads the snapshot on each call and makes no network requests.

## Point-in-time rules

Every observation carries three dates: `date` (the period it describes), `available_at`
(the first date it was public) and, in the MCP responses, the snapshot retrieval time.
`get_history(..., as_of=YYYY-MM-DD)` and `get_latest(..., as_of=...)` return only
observations whose `available_at` is on or before the cutoff.

- **Treasury Investor Class Auction Allotments** are released twice a month at
  3:00 PM ET, around the 8th and the 22nd to 25th, covering coupon issues that
  have already settled. Monthly aggregates are dated at month-end by issue date and
  carry `available_at = month-end + 25 days`, a conservative bound for the
  following month's second release. A query as of 2026-11-30 therefore never sees
  the November shares. Only complete months are served: the window must cover the
  whole month and the release must already contain a later month or reach the
  month's last weekday settlement. The snapshot records the workbook vintage (for
  example `December 7 2026`) so a reader can prove which release it saw. Keying a
  backtest on `auction_date` or `issue_date` without this lag is look-ahead bias.
- **Primary dealer statistics** are as of Wednesday and released the following
  Thursday 4:15 PM ET (+8 days; the live snapshot on Monday 2026-12-21
  still ended at 2026-12-09). `available_at` is that Thursday. The refresh drops
  any Wednesday whose release is still in the future, so the latest value is never
  served before it is public.
- **Fiscal Data auction results** are final on the auction date, so the monthly
  bid-to-cover aggregate carries `available_at = month-end`. A month is published
  only when every coupon auction in it has results; otherwise it is listed under
  `months_without_full_results` and waits.
- All history is the current published vintage. The investor-class workbook
  replaces the whole table since October 2009 on every release, and the New
  York Fed may revise weeks without notice.

## Accounting guards

The refresh refuses to publish unless the first two deterministic cross-foots and
the third reconciliation hold, and it checks magnitudes over the full history.

1. **Investor-class cross-foot.** For every coupon issue the eight class columns
   (SOMA, depository institutions, individuals, dealers and brokers, pension and
   retirement funds and insurance companies, investment funds, foreign and
   international, other) must be present and sum to the total issue amount within
   USD 500,000. The published table foots exactly, so every share is a percent of
   that total and the eight classes sum to 100 percent.
2. **Primary dealer regime check and coupon cross-foot.** Each Wednesday must
   report exactly the series its FR 2004 form regime requires (total, bills, four
   TIPS buckets, the regime's coupon maturity buckets, and FRNs from 2015); a
   missing bucket or a bucket from another regime fails the refresh. Then the key
   `PDPOSGST-TOT`, which is labelled as excluding TIPS but numerically includes
   them, must equal bills + FRN + coupon buckets + TIPS buckets within USD 2
   million before net coupons are derived from the coupon buckets.
3. **Cross-source reconciliation.** Investor-class totals must equal Fiscal Data
   `total_accepted` for every shared issue within max(USD 5 million, 0.5 percent
   of the Fiscal Data total). Two July 2023 reopenings (`912810TS7`, `91282CHP9`)
   disagree by about USD 140 to 151 million in every release checked; they are
   pinned in `KNOWN_PUBLISHER_DISAGREEMENTS` with their exact difference, and the
   refresh fails if that difference changes or any other issue exceeds the
   threshold. Investor-class issues Fiscal Data has not matched yet are counted
   under `investor_class_issues_not_in_fiscal_data`.

Formulas are evaluated from each spec's structured `components` (signs and unit
conversions), variants included, and the JSON `formula` string must equal the
canonical rendering, so a flipped sign cannot diverge from the computation.
Unit scaling is guarded over the whole history: observations must be finite,
shares inside 0 to 100 percent, bid-to-cover inside 0 to 20 and dollar series
inside 10,000 billion, so a millions-versus-billions error fails loudly.

## Denominator pitfalls

- Shares are a percent of `Total issue`, the auction's total accepted amount
  (competitive plus non-competitive tenders). That total includes the SOMA bids
  tendered inside the auction, reported as the `(SOMA) Federal Reserve banks`
  class, which is why the classes sum to exactly 100 percent. The post-auction
  SOMA add-on (`soma_accepted`, `soma_included=No`) is excluded from every class
  and from the total; adding it would understate every share.
- Treasury defines the published per-auction `bid_to_cover_ratio` as competitive
  tenders divided by competitive awards. The monthly aggregate uses total
  tendered over total accepted, so it reads slightly below the published ratio.

## FR 2004 form breaks

The New York Fed publishes primary dealer statistics in series breaks. This
catalog starts at `SBN2013` (April 2013, revised FR 2004A/B/C forms) and covers
`SBN2015`, `SBN2022` and `SBN2024`. Earlier breaks use a different key
taxonomy. Coupon maturity buckets change at the breaks: `PDPOSGSC-G11` exists
through 2021, `PDPOSGSC-G11L21` and `PDPOSGSC-G21` from January 2022, and the
FRN bucket `PDPOSGS-BFRN` from 2015. Levels can jump at a break for reporting
reasons alone. Values are published in millions of USD; the specs divide by
1,000. Fails are the cumulative amount of that week's settlements that failed to
deliver or receive as of Wednesday, not a daily flow. The publisher marks some
weekly repo or fails cells `*`; a series that needs a starred leg omits that week
rather than zero-filling it. The position and financing series are dealer
intermediation: a dealer's outright position and repo borrowing reflect market
making and client flow as well as directional inventory.

## Chart

`charts.py` renders
[docs/assets/dealer-plumbing-positioning-vs-auction-dealer-share.png](../docs/assets/dealer-plumbing-positioning-vs-auction-dealer-share.png),
a 2x (2360 x 1680) parchment chart with net coupon positioning, net Treasury
repo financing and the dealer share of coupon allotments with bid-to-cover.
It sets every y-axis to the true data minimum and maximum, and
`layout_report` fails the unit test if any two text boxes overlap, any text
leaves the canvas, or a data line crosses a label.

## Sources and rights

- [New York Fed Primary Dealer Statistics](https://www.newyorkfed.org/markets/primary-dealer-statistics)
  via the Markets Data API `pd` endpoints. Credit the Federal Reserve Bank of
  New York and apply its website [terms of use](https://www.newyorkfed.org/privacy/termsofuse.html);
  the separate benchmark-rate terms apply to reference rates, not to these
  survey series. The Bank does not audit the voluntarily reported surveys.
- [Treasury Investor Class Auction Allotments](https://home.treasury.gov/data/investor-class-auction-allotments)
  (Office of Debt Management, U.S. Department of the Treasury). The current
  coupon workbook link changes with every release, so the refresh reads the
  release page first.
- [Treasury Fiscal Data auction results](https://fiscaldata.treasury.gov/datasets/treasury-securities-auctions-data/).
  U.S. Government works are public domain under
  [17 U.S.C. 105](https://www.law.cornell.edu/uscode/text/17/105); apply the
  Fiscal Data [usage policies](https://fiscaldata.treasury.gov/usage-policies/).
