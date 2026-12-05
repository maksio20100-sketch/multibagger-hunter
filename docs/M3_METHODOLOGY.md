# M3 methodology (v2: D1-D5 approved 2026-12-02 with the refinements below)

Status: approved; implemented milestone by milestone (see `docs/M3_PLAN.md` for the stage list and `docs/M3_STATUS.md` for what is done). Nothing here touches the cloud ledger: cutover, pushes and schedules need the owner's approval.
Numbers marked *measured* come from a read-only pass over the stored SEC documents of the 100 companies (no network, nothing written).

## 0. Rules everything below obeys

1. **Flag, never estimate.** A value is read from a filing, derived by a written formula from values read from filings, or EMPTY with a reason code. No interpolation, no averaging across periods, no nearest value, no zero for "missing".
2. **Every derived value carries its inputs** (role, concept, unit, period, value, accession, form, acceptance time, first-seen time) and a code. A derived value is never called "reported".
3. **Period identity comes from the company's own filings, not from durations.** A duration window can only *reject* a fact (implausible length); it never *establishes* which quarter a fact is (section 2). The SEC's `fy`/`fp` labels are not used.
4. **Compatibility before arithmetic.** Inputs of one derivation must share the company, the unit, the accounting concept (the same tag, not a similar one), the fiscal calendar and a consistent restatement snapshot. Otherwise: no number.
5. **Point in time**, exactly as in M2: the `acceptance` basis (visible from the filing's acceptance; a later version only from the moment it was observed) and the `observed` basis. Every input is checked to have been visible at the as-of moment; a restatement accepted after the as-of moment cannot change a historical figure.
6. **Independent versus equivalent checks are named as such.** A cross-check that is algebraically the same calculation is never called verification.
7. **Never present stale data as current.** Every company and every row carries a currentness status; an issue blocks `LATEST_VERIFIED` through the existing gate unless a documented, unexpired quarantine accepts that exact code.

## 1. D1: the metrics (accepted concepts, units, signs, priority)

All values are stored **as reported** (no sign flips, no scaling, no currency conversion). Units are checked: flows and instants in `USD`, per-share in `USD/shares`, share counts in `shares`; any other unit is excluded and counted (`UNIT_EXCLUDED`).
Each metric has an ordered concept list; the value for a period comes from the **first concept in the list that has a fact for that period**, and the row records the concept and its **definition class**. A **series** must not silently change definition: derivations and TTMs use the first concept that exists for ALL their input periods (same tag throughout), and if none does the result is empty (`CONCEPT_INCOMPATIBLE`).

| Metric | Kind | Concepts in priority order | Sign / definition notes | Measured (of 100) |
|---|---|---|---|---|
| revenue | flow | the M2 consolidation (`consolidate_revenue`: total vs component concepts, statement verification) | positive | all settled in M2 |
| gross_profit | flow | `GrossProfit` | as reported | 48 |
| operating_income | flow | `OperatingIncomeLoss` | loss negative | 92 |
| net_income | flow | `NetIncomeLoss` (attributable to the parent). `ProfitLoss` (including non-controlling interests) is a SEPARATE metric `net_income_incl_nci`, never a substitute | loss negative | 95 / 60 |
| operating_cash_flow | flow, **YTD only** | `NetCashProvidedByUsedInOperatingActivities`, `...ContinuingOperations` | outflow negative | 100 (discrete Q2/Q3 facts: 3) |
| capex | flow, **YTD only** | `PaymentsToAcquirePropertyPlantAndEquipment` [PPE]; then `PaymentsToAcquireProductiveAssets` [PRODUCTIVE_ASSETS]; `PaymentsForCapitalImprovements` [CAPITAL_IMPROVEMENTS] | tagged as a payment: **positive = cash out**; a negative value is flagged `SIGN_UNEXPECTED`, never flipped | 79 (discrete: 4) |
| eps_diluted | flow, **not additive** | `EarningsPerShareDiluted` (`USD/shares`) | as reported | 94 |
| diluted_shares | flow, **not additive** | `WeightedAverageNumberOfDilutedSharesOutstanding` (`shares`) | as reported, never split-adjusted | 97 |
| cash | instant | `CashAndCashEquivalentsAtCarryingValue` [UNRESTRICTED]; then `CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents` [INCLUDES_RESTRICTED] | the definition class is a column; the two are never mixed inside one series | 92 |
| total_assets | instant | `Assets` | | 100 |
| total_liabilities | instant | `Liabilities` (not tagged by about 17 companies: stays empty, **never computed as assets − equity**) | | 83 |
| equity | instant | `StockholdersEquity` [PARENT]; then `StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest` [INCLUDES_NCI] | definition class is a column; never mixed inside one series | 99 / 42 |
| debt | instant, derived by recipe | see below | leases excluded | see below |
| shares_outstanding_cover | instant at the COVER date | `dei:EntityCommonStockSharesOutstanding`, with its cover date (not a period-end balance) | | 100 |

**Debt: one recipe per company-period, never combined, never zero by default.** The concepts overlap (measured on 163 company-periods that report all three: `LongTermDebt` equals noncurrent + current in 136 and differs in 27; where `DebtCurrent` and `LongTermDebtCurrent` both exist, `DebtCurrent` is larger in 8 of 11 because it also holds short-term borrowings). So:

| Recipe (first complete one wins) | Formula | Class |
|---|---|---|
| R1 | `DebtCurrent` + `LongTermDebtNoncurrent` | TOTAL_DEBT |
| R2 | `LongTermDebtCurrent` + `LongTermDebtNoncurrent` (+ `ShortTermBorrowings` when tagged) | TOTAL_DEBT |
| R3 | `LongTermDebt` (it includes current maturities) (+ `ShortTermBorrowings` when tagged) | TOTAL_DEBT |
| R4 | `LongTermDebtAndCapitalLeaseObligations` (+ its `...Current` when tagged separately and not already included) | INCLUDES_FINANCE_LEASES |

`ShortTermBorrowings` is added only in R2 and R3 and **never in R1** (`DebtCurrent` already contains it). Pieces from different recipes are never added together. If a recipe is only partly present the debt is **empty with `DEBT_PARTIAL`** (the pieces that exist are still published as their own rows). A company with none of these concepts gets **`DEBT_NOT_REPORTED`**, not zero. An explicit tagged zero is a real zero. The result records the recipe and class; when a lower-priority recipe is also complete and differs beyond precision the row is flagged `DEBT_RECIPES_DISAGREE` (information, not a correction). A series must keep one class (no silent switch between plain and finance-lease-inclusive debt).

## 2. Fiscal calendar and period identity (D3 foundation)

The calendar of a company is built **from its own visible filings**, then facts are matched to it:
* **Fiscal years** come from the annual facts of its 10-Ks (10-K facts of 350-380 days give each year's start and end) and must coincide with a 10-K's report date. An open year (quarters filed, the 10-K not yet) starts the day after the previous year ends.
* **Quarter ends** are the report dates of the company's visible 10-Qs. Inside a fiscal year each 10-Q end is assigned to slot 1, 2 or 3 by its position in the year (distance from the year start measured in quarter-lengths, with at most 21 days of 52/53-week drift); each slot must be unique, otherwise `CALENDAR_AMBIGUOUS` for that quarter (it is recorded, not used).
* **Identity of a duration fact** = its **end equals a calendar end** (±3 days) **and** its start equals the year start (Q1, half-year, nine-month, year-to-date) or the previous quarter end + 1 day (discrete Q2, Q3, Q4), **and** its length is plausible: quarter 77-105 days, half-year 161-203, nine-month 245-294, year 350-380 (11-15, 23-29, 35-42 weeks; 52/53-week and 4-4-5 calendars fit). A fact that fits the calendar but not the window, or the window but not the calendar, is `PERIOD_UNCLASSIFIED` (measured: 14 facts in all, lengths 28, 157, 242 and 364 days) and is not used.
* **Fiscal-year differences.** A quarter is keyed by its end date and carries `fiscal_year_end` and `fiscal_quarter`; `fiscal_year` is the calendar year of the fiscal year end (no vendor convention imposed). Comparisons are "same fiscal quarter of the prior year" by position. A changed year end or transition period breaks the calendar (`CALENDAR_BREAK`): quarters on either side are fine, anything spanning the break (a TTM) is empty. A year with no usable annual period gives `FISCAL_CALENDAR_UNKNOWN` and no fiscal labels.
* **Instants** belong to the quarter whose end date equals theirs exactly.

## 3. Cumulative versus discrete quarters

| Quarter | Reported | Derived when not reported |
|---|---|---|
| Q1 | the 3-month fact from the year start | none (a Q1 10-Q's year-to-date is the quarter) |
| Q2 | the discrete 3-month fact | `H1 − Q1`, `Q_FROM_YTD` |
| Q3 | the discrete 3-month fact | `M9 − H1`, `Q_FROM_YTD` |
| Q4 | a 3-month fact inside the 10-K, if the company reports one (measured: 5-9 companies, EPS 8, weighted shares 5) | additive flows only: `FY − M9`, `Q4_DERIVED` |

Always the **reported value wins**. When a quarter is both reported and derivable, the derived value is computed as an **independent check** (the reported quarter is separate evidence from the cumulative figures): within precision `..._AGREE`; beyond it `Q_CONFLICT` and the quarter is empty. Derivations require compatible inputs (rule 4): same concept, same unit, calendar-matched periods, and every input's latest visible version at the as-of moment.

**Reporting precision (companyfacts has no `decimals` field).** The rounding quantum of a value is the largest power of ten (at most 10^9) that divides it exactly (10^-k for per-share values, from the shortest decimal form). The **reporting quantum of a company's concept** is the FINEST (smallest) quantum among all its visible values of that concept: a company reporting in millions has only multiples of a million, so one round figure such as 10,000,000 does not look more precise than the rest, and one value with finer digits reveals the true scale. An identity `x = Σ inputs` is **within precision** when `|difference| ≤ Σ quantum_i / 2` over its inputs (each input at its concept's reporting quantum; never less than one unit for whole-number data). This is deliberately conservative: it can hide a real difference smaller than the inputs' own rounding, and it cannot create false conflicts from rounded filings. A derived value smaller than twice its tolerance is flagged `BELOW_PRECISION`.

## 4. D3: Q4 (final rules)

1. **Reported Q4** (a 3-month fact inside the 10-K, calendar-matched, single consistent version) is used as is, for every metric including EPS and weighted shares: `Q_REPORTED`, source form 10-K. **EPS and weighted shares are never derived by subtraction** (their Q4 is `Q4_NOT_REPORTED`, empty, when no reliable reported value exists). Balance-sheet Q4 is the 10-K balance, direct.
2. **Derived Q4** (additive flows without a reported Q4): `FY − M9`, `Q4_DERIVED`, with the trace. Needs FY and M9 of the same concept, unit and calendar; if any is missing: `Q4_NOT_DERIVABLE`.
3. When a reported Q4 also exists, `FY − M9` is the independent check on it (agree within precision or `Q_CONFLICT`).
4. **The Q1+Q2+Q3 check is only performed when it is independent:** if Q2 and Q3 are both *reported* discrete facts, `FY − (Q1+Q2+Q3)` is compared with `FY − M9` (`Q4_CHECK_INDEPENDENT_AGREE` / `_CONFLICT`: it tests that the reported quarters add up to the reported cumulative figure). If Q2 or Q3 was derived from `H1`/`M9`, then `Q1 + Q2 + Q3 ≡ M9` by algebra, the check is **not performed** and the row says `Q4_CHECK_NOT_INDEPENDENT`. It is never described as verification.
5. **Restatement versions:** all inputs are the latest versions visible at the as-of moment; if any input has more than one visible version (it was restated) the result carries `INPUT_RESTATED`, and when the FY and M9 inputs come from filings on opposite sides of a restatement of the same fiscal year the Q4 is flagged `MIXED_VINTAGE` (detected when the independent check, if any, disagrees, and whenever an input has a superseded version accepted between the input filings).

## 5. D4: TTM (final rules)

For additive flows (revenue, gross profit, operating income, net income, operating cash flow, capex), fiscal quarter q of year t:
* **Primary (method B, reported figures only):** `TTM = FY(t−1) + YTD(t, q) − YTD(t−1, q)` for q = 1, 2, 3 (YTD of the same fiscal quarter, prior-year comparatives included); `TTM = FY(t)` for q = 4.
* **Requirements:** same concept and unit across all inputs, all periods matched to the same unbroken calendar, the earlier end to E spanning 350-380 days, no `Q_CONFLICT`/unclassified input, every input visible at the as-of moment (**asserted for every input; a violation is a programming error, not a data issue**).
* **Cross-check (method A, sum of four consecutive discrete quarters) is run only when the four quarters are all directly reported** (then it is independent evidence: reported quarters against reported cumulative figures): `TTM_CHECK_INDEPENDENT_AGREE`, or `TTM_CONFLICT` and no number. When any quarter is derived from year-to-date figures, method A is the same arithmetic as method B (it telescopes), so it is **not performed** and the row says `TTM_CHECK_NOT_INDEPENDENT`.
  *Correction 2026-12-04 (implementation brought in line with this rule; no value changes):* `TTM_CHECK_INDEPENDENT_AGREE` is claimed only when the four quarters **as published** add up to the TTM value **as published**. When the quarters agreed with the cumulative figures only at another restatement vintage (typically: the annual figure was later restated, e.g. for discontinued operations, and the separately filed quarters were not), the row keeps its value and says `TTM_CHECK_NOT_INDEPENDENT` with the flag `CHECK_AT_OTHER_VINTAGE`. In the baseline this relabelled 676 of 5,319 rows; the independent checker now re-adds the published quarters for every agreement claim.
* **Window flag:** a method-B TTM (`TTM_FY_PLUS_YTD_DELTA`) whose four-quarter window holds a quarter withheld for a conflict (`Q_CONFLICT`) or kept although its independent check failed, **at the current or the original vintage** (`INDEPENDENT_DISAGREE`, `INDEPENDENT_DISAGREE_AT_ORIGINAL_VINTAGE`), keeps its value and carries `QUARTER_CHECK_ISSUE_IN_WINDOW`; it is listed in `unreliable_inputs.csv` as `VALUE_KEPT_WINDOW_CONFLICT` (its inputs may rest on different bases).
  *Correction 2026-12-04 (Codex MVP review; no value changes):* the flag was set only for the exact `INDEPENDENT_DISAGREE`, so TTMs whose window held a check that failed at the original vintage were not listed. On the seed ledger as of 2026-12-01 this adds 220 TTM rows at 42 companies to `unreliable_inputs.csv` (2,127 → 2,347 rows; revenue 393 → 441); `quarterly.csv` is byte-identical and in `ttm.csv` only those rows' `flags` change. The independent checker now re-derives the window rule from the published quarters instead of reading the TTM row's flag, and requires the flag to match it.
* If method B cannot be computed but four reported discrete quarters exist, the sum is used and labelled `TTM_SUM_OF_REPORTED_QUARTERS`.
* No TTM for `eps_diluted`, `diluted_shares` and instants (`NOT_ADDITIVE`). Otherwise `TTM_NOT_AVAILABLE` naming the missing input, or `TTM_CALENDAR_BREAK`.
* **Provenance and timestamps:** each TTM row stores `as_of_utc`, the basis, and for every input its role, concept, period, value, accession, form, acceptance time and first-seen time. `INPUT_RESTATED` flags a TTM whose input has more than one visible version at the as-of moment. Because inputs are drawn only from versions visible at the as-of moment, a later restatement cannot change an earlier as-of result (tested with a restatement accepted after the as-of moment).
  *Correction 2026-12-04:* a pipeline capture becomes visible at the LATER of its snapshot id (the run's start) and the retrieval time of its last stored document (`sources.csv`), not at the run's start: a replay at a moment inside a run's window no longer sees a correction the pipeline had not fetched yet (`annual_extract.capture_time`; the independent checker applies the same rule). Live runs are unaffected (they build as of a moment after every retrieval).

## 6. D5: freshness (final rules, FP-2)

Layers, from loosest to most specific (all in a config file, like FP-1):
1. **Backstop `STALE_FILINGS`:** days since the acceptance of the company's latest visible 10-K/10-Q exceed **150** (longest legitimate gap is about 142 days).
2. **Overdue expected periodic filing `FILING_OVERDUE`**, from the company's own calendar: the next expected period end is the last period end plus the company's typical period length (median of its recent quarter gaps); the next filing is a 10-K if the last period was a third quarter, else a 10-Q. The **statutory outer deadline** is period end + 45 days (10-Q) or 90 days (10-K) (the most lenient schedule), extended by 5/15 days when a `NT 10-Q`/`NT 10-K` notice was filed, plus 3 days of weekend/holiday slack. Overdue = the as-of moment is past it and no periodic filing for that period is visible. **Informational only** (does not block): `LATE_FOR_CATEGORY`, using the filer category inferred from the cover-page public float (large accelerated ≥ $700M: 40/60 days; accelerated ≥ $75M: 40/75; otherwise 45/90), because the revenue-test exception can lengthen deadlines.
3. **Deregistration `COMPANY_DEREGISTERED`:** a Form 15/25 notice after the latest periodic filing: not "overdue", but flagged and blocking until a documented decision.
4. **Facts lagging, three different causes kept apart:**
   * `FILING_OVERDUE` (the company has not filed: a real-world event);
   * `INGESTION_FACTS_MISSING` (the filing is in the filing list but the SEC company facts hold no facts for its accession after the 14-day grace: an SEC-side lag, tracked by the M2 pending-facts schedule);
   * `QUARTER_REVENUE_MISSING` / `_AMBIGUOUS` / `_UNVERIFIED` (facts for the filing exist but the required metric is absent, ambiguous or unverified; the quarterly revenue goes through the M2 consolidation rules and, if flagged, the income statement of the newest 10-Q).
   * `QUARTER_PERIOD_UNRESOLVED` (added 2026-12-04, fail closed): facts for a recent filing exist but its period is not on the company's fiscal calendar (for example two report dates compete for one quarter), so the quarter cannot be published. Before, such a filing was skipped silently and the company stayed `CURRENT`. A report date within 3 days of a calendar period end counts as that period (52/53-week years). A recent filing with facts but **no usable report date** is also `QUARTER_PERIOD_UNRESOLVED` (Codex review cycle 1). Quarter slots are anchored on ORIGINAL 10-Qs only, so a 10-Q/A whose report date differs from its original by a day no longer makes the slot ambiguous (cycle 3; the real baseline output is byte-identical with this change). Older than the blocking window: `OLDER_REVENUE_GAP` information.
   * Our own polling or capture failure remains a company state (`FAILED`, `STALE`, `PENDING_FACTS`) in the existing gate, never mixed with these.
5. **Currentness status** on every company row and every dataset row: `CURRENT`, `LAGGING`, `OVERDUE`, `STALE`, `DEREGISTERED`. Only `CURRENT` companies' rows are labelled current; the others are published with their status or withheld by the gate. `required_metrics = ["revenue"]` blocks; other missing metrics are reported with codes and do not block.

## 7. Restatements (general)

Per (concept, start, end) the latest visible version wins; the chosen version's accession, form and acceptance time are recorded; `restated = yes` when visible versions differ (also for comparatives restated in later filings). Derived values and TTMs are computed from one consistent snapshot of latest visible versions at the as-of moment; an earlier as-of reproduces the earlier numbers. Amended filings absent from the SEC facts follow `FACTS_MISSING_AMENDMENT`.

## 8. What a consumer sees when data is missing

| Situation | Result |
|---|---|
| metric never reported by the company | `NOT_REPORTED`, empty |
| debt concepts all absent | `DEBT_NOT_REPORTED` (not zero) |
| quarter facts absent, not derivable | `Q_MISSING`, empty |
| inputs of different concepts, units, calendars | `CONCEPT_INCOMPATIBLE` / `CALENDAR_AMBIGUOUS`, empty |
| reported and derived disagree beyond precision | `Q_CONFLICT`, empty |
| derived value smaller than its precision | value kept, flagged `BELOW_PRECISION` |
| Q4 EPS/shares not reported | `Q4_NOT_REPORTED`, empty |
| TTM input empty / break / non-additive | `TTM_NOT_AVAILABLE` / `TTM_CALENDAR_BREAK` / `NOT_ADDITIVE` |
| metric not in the ledger's scope (M2 ledger) | `OUT_OF_LEDGER_SCOPE` (never shown as "not reported") |
Nothing here is replaced by a neighbouring period, an average or a model.

## 9. Limitations (stated up front)

* Seed-era history is RECONSTRUCTED (placed by acceptance time from one observation); the universe is not survivorship-bias-free and not for backtesting.
* Precision is inferred from values (no `decimals` in companyfacts) and conservative.
* Different companies tag the same economics differently; M3 reports the tag it used and never reconciles definitions across companies. Leases are excluded from debt. No split adjustment, no currency conversion, no pro-forma adjustment for acquisitions, spin-offs or restated segments.
* Cash-flow quarters are derived (differences of cumulative figures), so a restated year-to-date figure moves two quarters; the trace shows it.
* The filer-category deadline is inferred and informational; the statutory outer bound is deliberately lenient.

## 10. D2 (approved as proposed) and the baseline

* A **new** ledger folder `data/ledger_engineering_v2` with scope `m3-scope-1`, seeded **offline** from the evidence already stored, **on a new local branch `data/m3-ledger-engineering-v2`** (unpublished, so it cannot collide with the pipeline's writes). The M2 ledger, its history, evidence, checkpoints and published annual dataset are never modified.
* **Scope is a parameter, not a global:** the M2 scope stays the default for the pipeline, the checker and the cloud workflow, so the active cloud ledger keeps working unchanged until an approved cutover.
* **The exact M2 baseline for the annual regression comparison** is recorded in `verification/m3_baseline.json`: the M2 ledger tree fingerprint, the published `annual.csv`/`issues.csv`/`quality.csv`/manifest hashes, the data-branch head, the verified checkpoint, the source commit and the as-of moment. Acceptance: the annual dataset rebuilt from the new ledger **at the baseline as-of moment** is **byte-identical** to the baseline `annual.csv` and `issues.csv`; otherwise M3 stops and reports.
* The pipeline writes only one ledger. Cutover (switching the cloud ledger and the published folder name) is outside this approval.
