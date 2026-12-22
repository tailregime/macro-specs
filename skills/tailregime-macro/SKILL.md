---
name: tailregime-macro
description: Look up public macro indicators and interpret liquidity, funding and credit snapshots with release and revision controls.
---

# TailRegime macro field guide

This index works offline. Use the ID to request get_indicator_spec before
get_latest_snapshot. For evaluate_regime supply a threshold in the returned
measure's units. Equality is a distinct result. Missing observations have no regime.

- For ust_duration_compass read the gear (1 to 5), valuation, timing and the
  six contributions. Check vintage and observation periods.
  Change drivers explain combined score points and report the gear step separately.
- Check the publication or filing date before comparing periods. A revised panel
  behind a publication delay can still leak later corrections. Archive vintages.
  Unrated revision risk means no assessment. Never infer zero risk.
- Convert units once. For net liquidity use Wednesday assets less
  week-average Treasury deposits labeled Wednesday and same-day overnight reverse repo, all in USD billions.
  For rate differences multiply percentage points by 100 to obtain basis points.
- Separate dealer survey dates from release dates and auction results from issue
  months. A missing repo leg invalidates the spread.
- Keep bank universes and capital definitions fixed. Wait for the bulk release.
  Reconcile original SEC accessions, fiscal periods and tag coverage before
  comparing issuer ratios. Difference cumulative cash flows within fiscal years.
- Use change_drivers only as signed arithmetic. Compare like periods and cohorts.
  Never fill missing quotes or infer economic causes from a decomposition.

<!-- BEGIN GENERATED SPECS -->

ust_duration_compass: Timing < 50 caps duration at G3 / 3-5Y Belly. G4 and G5 require Timing >= 50 and Sum >= 130.

| Module | ID | Measure | Frequency | Units | Revision risk | Typical lag (days) |
|---|---|---|---|---|---|---|
| usd_liquidity | commercial_paper_90d | 90-day AA financial commercial paper | business_daily | percent | unrated | - |
| usd_liquidity | commercial_paper_tbill | AA financial CP–T-bill spread | business_daily | basis_points | unrated | - |
| usd_liquidity | effr | Effective federal funds rate | business_daily | percent | unrated | - |
| usd_liquidity | fed_assets | Fed total assets | weekly | usd_billion | high | 1 |
| usd_liquidity | iorb | IORB | calendar_daily | percent | unrated | - |
| usd_liquidity | net_liquidity | Fed net liquidity proxy | weekly | usd_billion | high | 1 |
| usd_liquidity | on_rrp | Overnight reverse repo | business_daily | usd_billion | unrated | - |
| usd_liquidity | reserve_balances | Reserve balances | weekly | usd_billion | high | 1 |
| usd_liquidity | sofr | SOFR | business_daily | percent | unrated | - |
| usd_liquidity | sofr_iorb | SOFR–IORB spread | business_daily | basis_points | unrated | - |
| usd_liquidity | standing_repo | Standing repo usage | business_daily | usd_billion | unrated | - |
| usd_liquidity | tga | Treasury General Account | weekly | usd_billion | high | 1 |
| usd_liquidity | treasury_bill_3m | 3-month Treasury bill | business_daily | percent | unrated | - |
| ai_capex_credit | ai_credit_divergence | AI infrastructure credit divergence | trade_day | basis_points | high | 0 |
| ai_capex_credit | hyperscaler_fcf | Hyperscaler free cash flow and CapEx intensity | fiscal_quarter | USD, percent | unrated | - |
| ai_capex_credit | lease_liability_burden | Operating and finance lease burden | fiscal_quarter | USD | unrated | - |
| ai_capex_credit | orcl_tail_skew | ORCL June 2027 equity-option tail skew | quote_snapshot | volatility_percentage_points | unrated | - |
| ai_capex_credit | semiconductor_gm_inflection | Semiconductor gross-margin peak and profit contraction | fiscal_quarter | percentage_points, months, percent | unrated | - |
| dealer_plumbing | nyfed_pd_net_treasury_coupons | Primary dealer net Treasury coupon position | weekly | usd_billion | high | 8 |
| dealer_plumbing | nyfed_pd_treasury_fails | Primary dealer Treasury fails to deliver | weekly | usd_billion | high | 8 |
| dealer_plumbing | nyfed_pd_treasury_repo_net | Primary dealer net Treasury repo financing | weekly | usd_billion | high | 8 |
| dealer_plumbing | treasury_auction_bid_to_cover | Coupon auction bid-to-cover ratio | monthly | ratio | unrated | - |
| dealer_plumbing | treasury_auction_dealer_share | Dealer share of coupon auction allotments | monthly | percent | high | 25 |
| dealer_plumbing | treasury_auction_foreign_share | Foreign share of coupon auction allotments | monthly | percent | high | 25 |
| dealer_plumbing | treasury_auction_investment_fund_share | Investment fund share of coupon auction allotments | monthly | percent | high | 25 |
| dealer_plumbing | treasury_auction_soma_share | SOMA share of coupon auction allotments | monthly | percent | high | 25 |
| bank_cre_stress | us_banks_brokered_deposits_share | Brokered deposits share of total deposits, US banking system | quarterly | percent | high | 55 |
| bank_cre_stress | us_banks_cre_breach_count | Count of US regional banks above the 300% CRE concentration threshold | quarterly | count | high | 55 |
| bank_cre_stress | us_banks_cre_concentration_breach_share | US regional banks above the 300% CRE concentration threshold | quarterly | percent | high | 55 |
| bank_cre_stress | us_banks_cre_to_capital_p90 | 90th percentile CRE to regulatory capital, banks USD 1 billion and above | quarterly | percent | high | 55 |
| bank_cre_stress | us_banks_noncurrent_cre_rate | Noncurrent CRE loan rate, US banking system | quarterly | percent | high | 55 |
| bank_cre_stress | us_banks_securities_to_equity_tail | 90th percentile unrealized securities loss to equity, banks USD 1 billion and above | quarterly | percent | high | 55 |
| private_credit | private_credit_bdc_debt_to_nav | BDC balance-sheet leverage: total debt to net assets | fiscal_quarter | percent | unrated | - |
| private_credit | private_credit_bdc_fv_to_cost | BDC portfolio fair value to amortized cost ratio | fiscal_quarter | percent | unrated | - |
| private_credit | private_credit_bdc_pik_share | BDC payment-in-kind income share of total investment income | fiscal_quarter | percent | unrated | - |
| private_credit | private_credit_bdc_unrealized_depreciation_rate | BDC quarterly net markdown rate on portfolio cost | fiscal_quarter | percent | unrated | - |
| regime_rules/ust_duration_compass | ust_duration_compass | Treasury duration compass | monthly | gear (1-5) | low | 1 |

<!-- END GENERATED SPECS -->
