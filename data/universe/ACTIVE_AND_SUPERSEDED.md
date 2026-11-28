# Which engineering universe is active

**ACTIVE: `engineering_v1`, revision `r1`** -> `data/universe/engineering_v1/revisions/r1/universe.csv` (100 companies: 10 micro, 35 small, 35 mid, 20 large).
Approved by the owner on 2026-11-28. Machine-readable form with file fingerprints: `active_universe.json`.

**SUPERSEDED: revision `r0`** -> `data/universe/engineering_v1/universe.csv` (committed in `46e1294`). It is kept exactly as committed and is never deleted or edited.
Five of its companies broke the approved eligibility rules and were replaced in r1 (each by the next candidate in the same bucket and industry group; the other 95 are unchanged).

Same configuration (hash `547ebeed...`), seed, allocation and inputs in both. The difference is the eligibility rules: r1 reads each company's own filings (`eligibility_filing.py`).
This is an engineering test sample for exercising the data pipeline; it is not a representative universe and not for backtesting. The reporting-status thresholds are engineering eligibility rules, not SEC compliance determinations.
Limitations: `docs/M1_UNIVERSE.md` section 9.
