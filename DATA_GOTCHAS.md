# Public macro data traps

The rules below describe the default specifications. Named variants can have
different calendars, units or denominators. Check the selected specification.

## USD liquidity

| Observation | Failure | Catalog control |
|---|---|---|
| FRED [WALCL](https://fred.stlouisfed.org/series/WALCL) and [WTREGEN](https://fred.stlouisfed.org/series/WTREGEN) are both USD millions. [RRPONTSYD](https://fred.stlouisfed.org/series/RRPONTSYD) is USD billions. | Subtracting raw TGA from assets expressed in billions inflates its drag 1,000 times. | For net_liquidity divide both Board series by 1,000. Leave the FRED reverse repo comparison in billions. The NY Fed primary operation amount is in dollars and requires division by one billion. |
| H.4.1 pairs Wednesday assets with a week-average TGA labeled Wednesday. Treasury DTS reports a daily closing balance. | Substituting the daily close changes both level and timing. | Join on the common Wednesday label with same-day ON RRP. Keep daily_close separate and observe the Thursday release. |
| FRED can replace history after corrections or seasonal re-estimation on adjusted series. A download date says when the extract was taken. | A lagged current extract can still leak future information into an earlier decision. | Keep FRED as a cross-check for Board and NY Fed inputs. Read revision notes, archive vintages and use release-specific history for research requiring original prints. The H.4.1 revision warning covers corrections even on unadjusted series. |
| SOFR prints the next business morning and may be corrected later. IORB has its own effective date. | Pairing release dates shifts the spread. Treating percent as basis points shrinks it 100 times. | sofr_iorb joins effective dates and scales both legs by 100. Wait for both releases and preserve gaps. |

## Dealer financing and Treasury auctions

| Observation | Failure | Catalog control |
|---|---|---|
| The FR 2004 Wednesday position appears the following week's Thursday. A star can mark an unavailable financing cell. | Trading on Wednesday uses unpublished information. Zero substitution creates artificial repo jumps. | Use available_at (+8 days), require both repo legs and respect maturity bucket breaks. |
| Auction results precede issuance. A reopening can reuse a CUSIP with a different settlement. Investor-class allocations arrive later. | Dating cash flows by auction day shifts month totals. Grouping by CUSIP alone drops reopenings. | Match CUSIP and issue date, verify the applicable settlement before cash-flow use, and group by issue month. Gate bid-to-cover at month-end and class shares at month-end plus 25 days. |
| The allotment workbook replaces prior rows. The post-auction SOMA add-on sits outside the class total. | Counting it twice depresses dealer shares and a later workbook may rewrite earlier ratios. | Reconcile the eight classes to Total issue, compare with Fiscal Data total accepted, and retain the workbook vintage. |

## Bank CRE stress

| Observation | Failure | Catalog control |
|---|---|---|
| FFIEC Call Reports describe consolidated bank filers. FDIC BankFind publishes a revised quarterly panel after report dates. | Combining parents with reporting subsidiaries double counts exposures. Today's active list also removes failed banks from history. | Use insured institutions reporting in each quarter, cross-foot balances and gate at quarter-end plus 55 calendar days. This conservative rule cannot recover the original filing. |
| Dollar fields use thousands. Some community banks report zero or blank RBC under CBLR. | Applying dollar bounds directly or dropping those banks distorts the CRE tail. | The regional breach count uses 1,000,000 to below 100,000,000 in reported units. From 2020 Q1 apply the specified Tier 1 plus allowance fallback for eligible filers, exclude invalid capital and count only ratios strictly above 300%. |

## AI capital spending and credit

| Observation | Failure | Catalog control |
|---|---|---|
| SEC cash flows are often cumulative and fiscal calendars differ. | Summing YTD observations overstates spending. Using quarter end anticipates the last filing. | Difference within a fiscal year, derive Q4 from FY less Q3 YTD and require the full Big Five cohort. Compute OCF less cash PP&E purchases. Keep uncommenced leases separate. |
| CDS trades can be sparse and corrected. Option quotes have separate usage restrictions. | Carrying stale quotes creates spurious credit gaps and redistributing private inputs violates the public export boundary. | Compare shared valid print dates only. Serve public research outputs and withhold private options and OAS data. |

## Private credit

| Observation | Failure | Catalog control |
|---|---|---|
| BDC issuer extensions and supplemental XBRL namespaces can disappear from Company Facts. ARCC's 2023 PIK lines illustrate this gap. | A smaller note-level interest amount can masquerade as a collapse in PIK income. Backdating a later comparative column leaks information. | Use the tag dictionary, reject note-only proxies and admit comparative facts on the filing date that first supplies them. Difference matching YTD tags and avoid double counting interest inside combined income. |
| Some BDCs report temporary equity outside net assets. Coverage changes as filings arrive. | A naive balance check rejects valid issuers and a changing basket can look like a leverage shock. | Include temporary equity in the balance guard. Rebuild the basket from filed accessions and inspect issuer counts and coverage before comparing periods. |
