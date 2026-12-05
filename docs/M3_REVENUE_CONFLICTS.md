# M3 revenue conflicts: do they matter for recent periods?

**Short answer.** The reported revenue conflicts are overwhelmingly historical. In the last 24 months before the dataset's as-of moment (2026-12-01) there are **four conflicts of 15-25 % at three companies (SPGI, AHCO, BDX)** that matter, plus two rounding-level cases at a fourth (CCOI). The other 126 of the 132 conflicts are older than that window. Two companies' latest quarter is involved (SPGI: published as filed and flagged; BDX: its fiscal Q4 is withheld on purpose), and **no company's latest TTM revenue is withheld**. The conflicts **do not block the M3 cutover**: they are reported openly, never hidden. They do mean that the latest TTM revenue of two companies (SPGI, AHCO) must not be trusted without reading their filings.

How to reproduce: `python scripts/m3_revenue_conflicts.py <M3 ledger folder> --out record.json` (reads the ledger only; makes no request). The full record of this analysis is `verification/records/m3_revenue_conflicts_2026-12-01.json` (summary and all 132 cases, with the accession numbers of every input).

## What "a revenue conflict" is

The quarterly dataset states a quarter's revenue two ways when it can, and reports it when the two do not agree within the documents' rounding (`docs/M3_METHODOLOGY.md`):

| Dataset code | Meaning | What the dataset publishes |
|---|---|---|
| `INDEPENDENT_DISAGREE` (and `..._AT_ORIGINAL_VINTAGE`) | a directly reported quarter against the year-to-date difference (Q2 = H1 − Q1, Q3 = M9 − H1, Q4 = FY − M9) | the reported quarter, flagged `CHECK_DISAGREES` |
| `Q4_CHECK_INDEPENDENT_CONFLICT` | Q4 = FY − (Q1+Q2+Q3) differs from FY − M9 | **nothing** (Q4 is blank) |
| `TTM_CONFLICT` | four reported quarters contradict the cumulative figures | **nothing** (that TTM is blank) |

A disagreement between a quarter and a year-to-date difference always involves figures from **different filings** (all 132 cases do). A company that restates earlier periods in a later filing (a divestiture reclassified to discontinued operations, a segment change, a correction) produces exactly this pattern: the later filing's cumulative figure is on the new basis, the earlier filing's quarter stays on the old one.

## The numbers (as of 2026-12-01T15:25:28Z)

| Window | Quarter vs year-to-date | Q4 sum vs nine months | TTM withheld |
|---|---|---|---|
| everything (since 2008) | 117 cases, 34 companies | 15 cases, 10 companies | 153 values, 22 companies |
| last 24 months | **5** cases, 4 companies | **1** case, 1 company | **0** |
| each company's latest four quarters | 3 cases, 3 companies | 1 case, 1 company | 0 |

Size of the gap relative to the reported figure, all 117 quarter-versus-year-to-date cases: under 0.1 %: 63; 0.1–1 %: 19; 1–5 %: 7; 5 % or more: 28. 78 of the 117 involve a figure that was itself restated, and 60 were compared at the original vintage (the vintage rule at work). In the last 24 months: two cases under 0.1 % (CCOI, differences of 3,000 and 5,000 dollars on a quarter of 246 and 242 million, rounding across three filings in thousands) and **four cases of 15–25 %**.

## The recent cases that matter

| Company | Period | Published (as filed) | The other figure | Gap | Likely reason |
|---|---|---|---|---|---|
| SPGI | Q3 2026 (to 2026-09-30) | 3,678 million | 2,756 million (M9 − H1) | −922 million, 25 % | the nine-month figure in the Q3 10-Q is on a different basis from the six-month figure filed earlier |
| AHCO | Q2 2026 (to 2026-06-30) | 740.3 million | 600.4 million | −139.9 million, 19 % | same pattern |
| BDX | Q2 fiscal 2026 (to 2026-03-31) | 4,714 million | 3,948 million | −766 million, 16 % | same pattern |
| BDX | Q4 fiscal 2026 (to 2026-09-30) | blank (withheld) | 4,508 million (alternative) | 15 % between the two Q4 computations | Q1–Q3 as filed do not add up to the nine months now on file |

The reason in the last column is an inference from the shape of the data (different filings, current vintage, the later figure lower), not something the pipeline can prove: the income-statement notes that explain a recast are text, not data.

### What this does to each company's published numbers

* **Quarterly revenue**: the published quarter is the filing's own number and is correct *as filed*. It is on a different basis from later recast periods, so quarter-over-quarter and year-over-year comparisons involving these quarters can be wrong.
* **TTM revenue**: nothing is withheld, but the latest TTM of **SPGI and AHCO** carries the flag `QUARTER_CHECK_ISSUE_IN_WINDOW` and is a mixture of bases. Against the sum of the same company's four published quarters it differs by **5.8 % (SPGI)** and **4.4 % (AHCO)**. SPGI's TTM falls 7 % in a single quarter (16,122 → 14,990 million), which is the basis change, not the business. BDX's latest TTM (to 2026-09-30) is the reported fiscal-year figure and is not flagged; its TTM for the two quarters before carries the flag (gaps 3.7 % and 0.1 %).
* **Annual dataset**: not affected. It uses the fiscal-year facts and the income-statement checks, not quarterly sums.
* **Freshness / currentness**: not affected. A company is CURRENT when its filings are present and its revenue is settled for the newest filing; a recast does not make the newest filing missing.

## Decision and recommendation

1. **The cutover is not blocked.** Conflicts are reported, never resolved silently and never counted as verified; nothing in the data hides them (`flags`, `check`, `QUARTER_CHECK_ISSUE_IN_WINDOW`).
2. **Machine-readable**: every conflict above is listed in the published `quarterly_engineering_v1/unreliable_inputs.csv` (class `VALUE_WITHHELD_CONFLICT`, `VALUE_KEPT_CHECK_DISAGREES` or `VALUE_KEPT_WINDOW_CONFLICT`, keyed by `cik`, `table`, `metric`, `period_end`; for all metrics, 393 revenue rows as of 2026-12-01; 441 once the TTM window rule also covers checks that failed at the original vintage, `docs/M3_METHODOLOGY.md` section 5, correction 2026-12-04: none of the 48 added revenue TTMs falls in the last 24 months, so the findings above are unchanged), re-derived by the independent checker. M4 and M5 (extended fields, rule engine) must read that file and exclude or down-weight listed inputs; they must not rely on a human reading this page.
3. **Use of the data**: treat the latest TTM revenue of any company whose TTM row carries `QUARTER_CHECK_ISSUE_IN_WINDOW` (today SPGI and AHCO) as unreliable, and do not compute growth across a flagged quarter. The independent quarterly checker verifies that these rows say what they say; it cannot, and does not claim to, resolve a recast.
4. **No methodology change is proposed for M3.** Resolving a recast needs the later filing's restated comparatives (a 10-K shows them for the year, a 10-Q only for the same quarter a year earlier), and a pipeline rule that picked a side would be an estimate. If it matters in M5 (the rule engine's gates and ranking on growth), the cleanest fix is a screening rule that *excludes* a company-period carrying the flag, not a repair of the number. That is a decision for M5 and is listed, not started.
5. **Watch**: re-run the script after each quarterly filing season; a new 10-K usually shows the restated year and clears most flags on its own.
