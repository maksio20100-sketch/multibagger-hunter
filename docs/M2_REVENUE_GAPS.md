# Remaining revenue gaps (reviewed at M2.4; documented, not expanded)

Measured on the committed annual dataset (100 companies, 1,413 annual rows, as of 2026-11-29 23:50 UTC). A "gap" is a fiscal year whose consolidated revenue
could not be settled and is left EMPTY with a reason code (never guessed).

| Window | Rows | Gap rows | Reason codes |
|---|---|---|---|
| all history (FY2007-FY2025) | 1,413 | 147 (10.4 %) | COMPONENT_ONLY 63, NOT_REPORTED 43, AMBIGUOUS 41 |
| FY2021 and later | 520 | **13 (2.5 %)** | AMBIGUOUS 8, NOT_REPORTED 5 |
| newest fiscal year of every company | 100 | **0** | settled by the ledger rules, or by the income statement (7 companies) |

Where the recent gaps are (all in years BEFORE the company's newest year, so none blocks the gate):

| Company | Years | Why |
|---|---|---|
| Meritage Homes (MTH) | FY2021-FY2024 | the company never tags a consolidated revenue total (it presents revenue by segment only); only FY2025 was read from its income statement |
| Benchmark Electronics (BHE) | FY2021-FY2024 | two revenue concepts disagree and no rule resolves it; FY2025 came from the statement |
| Antero Resources (AR) | FY2021, FY2022 | `Revenues` and the contract-revenue concept disagree in a way no rule explains (commodity derivative effects); FY2023-FY2025 settle |
| Neogen (NEOG) | FY2024, FY2025 (May year-ends) | two concepts disagree; FY2026 settles |
| Stoke Therapeutics (STOK) | FY2021 | no revenue concept (collaboration revenue began in FY2022) |

**Why they are left open.** M2's job is a trustworthy, current dataset and a gate that cannot be fooled; the newest year of every company is settled and
verified, and every older gap is visible with its reason. Closing them is a data-completeness task for a later milestone, not a safety problem:

1. Optional, cheap, within the existing machinery: read the income statement of older 10-Ks for the 5 companies above (two requests per filing year, about 26
   requests in all). `statement_check.py` already does this; `scripts/annual.py check-statements` only looks at the newest 10-K, so a small extension (a
   `--years` option) would cover them.
2. Keep the rule that a gap year never blocks the gate unless it is the company's NEWEST year (`REVENUE_AMBIGUOUS` / `REVENUE_MISSING` / `STALE_REVENUE`).
3. Any later feature that needs multi-year revenue (growth rates) must treat an empty year as missing, never interpolate.
