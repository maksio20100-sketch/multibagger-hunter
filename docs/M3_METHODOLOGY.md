# M3 methodology proposal: quarterly financial data (for approval; no M3 code exists)

D2 (grow the ledger by offline seeding from existing evidence) is approved in principle. This page gives the exact proposed defaults for D1, D3, D4 and D5, and every rule they depend on. Where a number comes from the data, it was
**measured read-only from the stored SEC documents** of the 100 companies (no network, nothing written). Nothing is implemented until you approve.

## 0. The rules everything below obeys

1. **Flag, never estimate.** A value is either read from a filing, derived by a written formula from values read from filings, or EMPTY with a reason code. There is no interpolation, no averaging across periods, no "closest" value.
2. **Every derived value carries its inputs** (a line-by-line trace: concept, period, value, accession, form) and a code. A derived value is never called "reported".
3. **Periods are found by dates**, never by the SEC's `fy` / `fp` labels (they are unreliable). Quarters are identified relative to the company's own fiscal year, taken from its 10-K periods.
4. **Point in time** exactly as in M2: the `acceptance` basis (a value is visible from its filing's acceptance time; later versions only from the moment they were observed) and the `observed` basis; reconstructed history is labelled RECONSTRUCTED.
5. **One failure never hides another**: an empty value keeps its reason, and quality issues that matter block publication through the existing gate unless a documented, unexpired quarantine accepts them.

## 1. D1: the metric set (exact)

Measured availability: companies (of 100) with 10-Q facts since 2024 in the stated shape. "Q1 / discrete Q2-Q3 / six-month YTD / nine-month YTD".

| Metric | Type | Concepts, first match wins (us-gaap, USD unless noted) | Companies reporting | Shapes in 10-Qs |
|---|---|---|---|---|
| revenue | flow | the M2 consolidation rules (`Revenues`, `RevenueFromContractWithCustomerExcludingAssessedTax`, ...) plus statement verification | all 100 settled in M2 | 3-month and YTD |
| gross_profit | flow | `GrossProfit` | 48 | 48 / 48 / 48 / 48 |
| operating_income | flow | `OperatingIncomeLoss` | 92 | 92 / 92 / 92 / 92 |
| net_income | flow | `NetIncomeLoss` (attributable to the parent); `ProfitLoss` only as a separate column, never a substitute | 95 (`ProfitLoss`: 60) | 95 / 95 / 95 / 95 |
| operating_cash_flow | flow, **YTD only** | `NetCashProvidedByUsedInOperatingActivities`, then the `...ContinuingOperations` variant | 100 | 100 / **3** / 99 / 99 |
| capex | flow, **YTD only** | `PaymentsToAcquirePropertyPlantAndEquipment`, then `PaymentsToAcquireProductiveAssets`, `PaymentsForCapitalImprovements` (as in M2; sign as reported, positive = cash out) | 79 | 79 / **4** / 78 / 78 |
| eps_diluted | flow, **not additive** (USD per share) | `EarningsPerShareDiluted` | 94 | 94 / 94 / 94 / 94 |
| diluted_shares | flow, **not additive** (shares) | `WeightedAverageNumberOfDilutedSharesOutstanding` | 97 | 97 / 97 / 97 / 97 |
| cash | instant | `CashAndCashEquivalentsAtCarryingValue`, then `CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents` | 92 | at quarter ends |
| total_assets | instant | `Assets` | 100 | |
| total_liabilities | instant | `Liabilities` (many companies do not tag it) | 83 | |
| liabilities_and_equity | instant | `LiabilitiesAndStockholdersEquity` (used only for a check against assets) | 100 | |
| equity | instant | `StockholdersEquity`, then `StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest` (recorded with which one was used) | 99 / 42 | |
| debt_noncurrent | instant | `LongTermDebtNoncurrent`, then `LongTermDebt` | 62 / 45 | |
| debt_current | instant | `DebtCurrent`, then `LongTermDebtCurrent` | 16 / 46 | |
| total_debt | instant, derived | `debt_noncurrent + debt_current`, **only if both are present**, else empty with `DEBT_PARTIAL` | | |
| shares_outstanding_cover | instant at the COVER date | `dei:EntityCommonStockSharesOutstanding` with its cover date (not a period-end figure) | | |

Consequences, stated plainly: gross profit is simply not reported by 52 companies; total liabilities by 17; debt definitions differ between companies, so `total_debt` exists only where the pieces do and leases are excluded. Those are **NOT_REPORTED**, flagged, never filled from another concept.
**The measurement that matters most:** cash-flow items are reported **year-to-date only**: discrete Q2/Q3 facts exist for just 3 (operating cash flow) and 4 (capex) companies, while income-statement items have discrete quarters for 92-95. Quarterly cash flow is therefore normally DERIVED from year-to-date differences (section 3).

## 2. Periods and fiscal years

Fiscal year ends come from each company's own 10-K annual periods (350-380 days, as in M2). For a duration fact, with `FYS` = the day after the previous fiscal year end:

| Shape | Duration (days) | Start must be |
|---|---|---|
| Q (3-month) | 77-105 | `FYS` ± 7 d → **Q1**; the day after Q1's end ± 7 d → **Q2**; after Q2's end → **Q3** |
| H1 (six-month YTD) | 161-203 | `FYS` ± 7 d |
| M9 (nine-month YTD) | 245-294 | `FYS` ± 7 d |
| FY | 350-380 | `FYS` ± 7 d |

The windows (11-15 weeks, 23-29 weeks, 35-42 weeks) admit 52/53-week years and 4-4-5 / 4-5-4 calendars and do not overlap. Instants belong to the quarter whose end date equals their date exactly (a balance sheet carries the period's own end date).
**Fiscal-year differences.** Quarters are keyed by their end date and carry `fiscal_year_end` (the date) and `fiscal_quarter` 1-4 inside that year. The label `fiscal_year` is the calendar year of the fiscal year end; no vendor convention is imposed (a January year end is labelled by the January it ends in; consumers can relabel). Consequences: a company's fiscal Q1 can end in any month; comparisons are always "same fiscal quarter of the prior year" by position, never by calendar month.
**Calendar breaks** (a changed fiscal year end, a transition period, a short first year after an IPO): a duration that fits no window is recorded as `PERIOD_UNCLASSIFIED` (measured: only 14 facts across the 100 companies, durations 28, 157, 242 and 364 days) and is never forced into a quarter; quarters inside a year with no valid annual period carry `FISCAL_CALENDAR_UNKNOWN` and get no fiscal label; any TTM that spans a break is empty (`TTM_CALENDAR_BREAK`).

## 3. Cumulative versus discrete

For every flow concept, per company, gather the visible versions of each (start, end) period and classify by the table above.

| Fiscal quarter | Preferred (reported) | If missing, derived |
|---|---|---|
| Q1 | the 3-month fact that starts at `FYS` (a Q1 10-Q's year-to-date is the quarter) | none |
| Q2 | the discrete 3-month fact | **H1 − Q1** (both required) |
| Q3 | the discrete 3-month fact | **M9 − H1** (both required) |
| Q4 | never reported discretely | **FY − M9** (section 4) |

Codes: `Q_REPORTED`, `Q_FROM_YTD` (derived by a year-to-date difference), `Q4_DERIVED`, `Q_MISSING`, `Q_CONFLICT`. When a quarter is both reported and derivable, **the reported value is used and the derived value is computed as a check**: if they disagree by more than the tolerance the quarter is `Q_CONFLICT` and empty. Tolerance everywhere: `max(1, 0.0001 × |larger value|)` in the fact's own units (0.01 %: it only absorbs reporting in rounded millions, it cannot hide a real difference).

## 4. D3: Q4 (exact)

`Q4 = FY − M9`, using the 10-K's annual fact and the Q3 10-Q's nine-month fact. Required and checked:
1. FY and M9 present, same company, same unit, both visible at the as-of moment, `FYS` aligned (section 2).
2. Cross-check when Q1, Q2, Q3 are all available: `FY − (Q1 + Q2 + Q3)` must equal `FY − M9` within the tolerance; otherwise `Q_CONFLICT` (Q4 empty and the three quarters flagged `CONFLICT_PARTNER`).
3. The result is labelled `Q4_DERIVED`, with the trace (FY value and accession, M9 value and accession). If any input is missing: **`Q4_NOT_DERIVABLE`, empty**.
**Not derived, by rule:** `eps_diluted` and `diluted_shares` (share counts change during the year, so a difference of annual and nine-month figures is not the fourth quarter's figure): their Q4 is `Q4_NOT_REPORTED`, empty. **Instants are never derived:** the fourth-quarter balance is the 10-K's balance at the fiscal year end (direct).
**Limitation:** a Q4 is only as current as the 10-K; it appears when the 10-K facts appear and is recomputed if either input is restated.

## 5. D4: trailing twelve months (exact)

For additive flows (revenue, gross profit, operating income, net income, operating cash flow, capex) for fiscal quarter q of year t ending at date E:

* **Method B (primary, uses reported figures only):** `TTM = FY(t−1) + YTD(t, q) − YTD(t−1, q)` for q = 1, 2, 3 (YTD = the cumulative figure for the same fiscal quarter), and `TTM = FY(t)` for q = 4.
* **Method A (cross-check):** `TTM = Q(q) + Q(q−1) + Q(q−2) + Q(q−3)`, four consecutive discrete quarters, each present.
* Rules: every period involved must be on one continuous fiscal calendar (no break), consecutive (each start the day after the previous end ± 7 d), and the total span from the earlier end to E must be 350-380 days (`TTM_CALENDAR_BREAK` otherwise); no input may be `Q_CONFLICT` or unclassified.
* When both methods can be computed they must agree within the tolerance: `TTM_BOTH_AGREE`; a disagreement gives **`TTM_CONFLICT` and no number**. When only one can be computed it is used and labelled (`TTM_FY_PLUS_YTD_DELTA` or `TTM_SUM_OF_QUARTERS`). Otherwise `TTM_NOT_AVAILABLE` with the missing input named.
* `eps_diluted`, `diluted_shares` and every instant have **no TTM** (`NOT_ADDITIVE`): the sum of four quarterly EPS is an approximation and is not produced; consumers get net income and shares separately.
Any input that was restated flags the TTM (`INPUT_RESTATED`); the TTM then uses the latest visible versions (consistent snapshot) and the flag says it moved.

## 6. D5: quarterly freshness policy FP-2 (exact; corrects the draft in `M3_PLAN.md`)

My first draft proposed "latest quarter within 135 days". Working through the filing deadlines shows it is wrong: after the third quarter the next filing is the 10-K, due 60-90 days after year end, so the latest *period* can legitimately be about 180 days old. The rule is therefore based on **filing acceptance**, which is observable:

| Parameter (config file, like FP-1) | Default | Why |
|---|---|---|
| `max_filing_gap_days` | **150** | the longest legitimate gap between two periodic filings is about 142 days (a Q3 10-Q filed 40 days after quarter end to a 10-K filed 90 days after the year end); 150 adds a week of slack |
| `lag_grace_days` | **14** | a periodic filing accepted more than 14 days ago must already be in the dataset (same as FP-1) |
| `required_metrics` | `["revenue"]` | the others are reported with codes but do not block |

Issue codes: `STALE_FILINGS` (days since the company's latest visible 10-K or 10-Q acceptance exceed `max_filing_gap_days`), `QUARTER_LAGGING` (an accepted 10-Q or 10-K whose period has no required value in the dataset after the grace period), `QUARTER_REVENUE_MISSING`, `QUARTER_REVENUE_AMBIGUOUS`, `QUARTER_REVENUE_UNVERIFIED` (revenue consolidation rules, then statement verification of the newest 10-Q's income statement with the "3 Months Ended" column; two requests per flagged filing). Each blocks `LATEST_VERIFIED` unless an unexpired documented quarantine accepts that exact code. A gap in an OLDER quarter is recorded but does not block (as with annual gaps).

## 7. Restatements

Same as M2, per (concept, start, end): the latest visible version wins (an amended filing or a later 10-Q/10-K comparative column restating a prior quarter is just a newer version); the value records its accession, form and acceptance time; `restated = yes` when the visible versions differ. Point in time: the earlier value is visible until the restating version's acceptance (or our observation of it, whichever is later). Derived values (Q4, YTD differences, TTM) are computed from one consistent snapshot of latest visible versions and are flagged `INPUT_RESTATED` if any input changed; mixed vintages (inputs from filings before and after a restatement) cannot occur within one snapshot, but the flag tells a consumer that an earlier snapshot would give a different number. Amended filings absent from the SEC facts follow the existing `FACTS_MISSING_AMENDMENT` policy.

## 8. Missing quarters (what a consumer sees)

| Situation | Result |
|---|---|
| a company did not report a metric at all (e.g. gross profit) | `NOT_REPORTED`, empty |
| quarter facts absent and not derivable | `Q_MISSING`, empty |
| Q4 inputs absent | `Q4_NOT_DERIVABLE`, empty |
| reported and derived values disagree | `Q_CONFLICT`, empty |
| a TTM needs a quarter that is empty | `TTM_NOT_AVAILABLE`, naming the missing quarter |
| a period fits no window | `PERIOD_UNCLASSIFIED` (recorded, not used) |
| no valid fiscal calendar for the year | `FISCAL_CALENDAR_UNKNOWN`, no fiscal label |
| filing newer than the data | `QUARTER_LAGGING` (blocks after 14 days) |
Nothing in this table is ever replaced by a neighbouring period, an average or a model.

## 9. Edge cases and limitations (stated up front)

* Companies change fiscal year end, make acquisitions or divestitures, spin off units: the SEC's figures are as filed (with no pro-forma adjustment); a break is flagged, not corrected. M3 does not adjust for splits (shares as reported) or for currency (non-USD facts are excluded and counted).
* Different companies tag the same economics with different concepts (the revenue problem, again, for debt and liabilities): M3 reports what is tagged, in a fixed priority order, and says which concept it used; it does not reconcile definitions across companies.
* `total_liabilities` is empty for about 17 % of companies; the accounting identity check (`Assets = Liabilities + Equity` and `Assets = LiabilitiesAndStockholdersEquity`, both within the tolerance of section 3) runs only where the pieces exist.
* Cash-flow quarters are always derived (differences of cumulative figures), so a restated year-to-date figure changes two quarters; the trace shows it.
* Everything stays the November-2026 engineering universe: reconstructed history, not survivorship-bias-free, not for backtesting.

## 10. A worked example (invented numbers)

Fiscal year ends 31 Dec 2025. Net income: Q1 10 (3-month fact, start 1 Jan), Q2 12 (3-month fact, start 1 Apr), H1 22, Q3 15 (3-month fact), M9 37, FY 55. Then Q4 = FY − M9 = 18 (`Q4_DERIVED`); cross-check FY − (10+12+15) = 18 ✓. Operating cash flow reports only YTD: Q1 5, H1 14, M9 30, FY 44: Q1 = 5 (`Q_REPORTED`), Q2 = 14 − 5 = 9 and Q3 = 30 − 14 = 16 (`Q_FROM_YTD`), Q4 = 44 − 30 = 14 (`Q4_DERIVED`). TTM at Q3 2026 with FY2025 = 55, YTD Q3 2026 = 40, YTD Q3 2025 = 37: `55 + 40 − 37 = 58` (method B); method A needs Q4 2025 = 18 plus Q1-Q3 2026 and must also give 58, else `TTM_CONFLICT`. EPS has no Q4 and no TTM.

## 11. D2 in detail (approved in principle; the plan I will follow)

* A **new** ledger folder (`data/ledger_engineering_v2`, scope id `m3-scope-1`), seeded **offline** by replaying the stored evidence in the M2 ledger's own capture order (the seed snapshot, then each later capture), so that concepts that already existed keep their first-seen snapshots and the new concepts are first seen at the first replayed snapshot and labelled RECONSTRUCTED. No SEC request.
* The M2 ledger (`data/ledger_engineering_v1`), its history, its evidence, its checkpoints and its published annual dataset are **never modified**; at cutover the M2 ledger is frozen at its last verified state and stays published read-only.
* **Reproducibility acceptance test (before any cutover):** the annual dataset rebuilt from the new ledger must be **byte-identical** to the M2 published annual dataset for every M2 metric and the independent checker must pass on both.
* The pipeline then writes only the new ledger; the published ledger folder name becomes configurable so the old one is not overwritten.
* If the replay cannot reproduce the M2 annual dataset exactly, M3 stops and reports; it does not cut over.

## 12. What I am asking you to approve

D1 (the table in section 1, including the explicit NOT_REPORTED / derivation limits), D3 (section 4), D4 (section 5), D5 (section 6, which replaces the 135-day draft), and the D2 plan in section 11. Anything you change I will fold into the documents before writing code.
