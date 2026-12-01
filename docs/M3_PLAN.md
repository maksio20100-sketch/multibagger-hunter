# M3 plan: quarterly financial data (approved with refinements; implemented locally: see docs/M3_STATUS.md)

**Goal.** A point-in-time, verified, published QUARTERLY dataset for the 100 engineering-universe companies, built on the same ledger, pipeline, gates and publication as M2: discrete quarters
(including a derived Q4), trailing twelve months (TTM), and the balance-sheet items later stages will need. **Not in M3:** prices, valuation, scoring or ranking, new data sources, the production app.

**What M2 already gives M3.** The ledger already holds every 10-Q fact for the revenue, operating-income, operating-cash-flow, capex and diluted-share concepts (all forms are in scope), with acceptance times and first-seen snapshots. The stored company-facts documents (178 KB each,
all 100 companies, on the data branch) contain EVERY concept, so the metric set can grow with no new SEC requests. Point-in-time `as_of`, reconstructed-versus-observed labels, reason codes, freshness policy, statement verification, the verified-publication gate and the independent-checker pattern all carry over.

## Decisions needed before M3.1 (the only approval points)

| # | Decision | Recommendation |
|---|---|---|
| D1 | Metric set | Flows: revenue, gross profit, operating income, net income, operating cash flow, capex, diluted EPS and shares. Instants: cash, total assets, total liabilities, stockholders' equity, long-term and short-term debt, shares outstanding. |
| D2 | How the ledger scope grows (a **material change**: the ledger refuses to mix scopes) | A new scope id (`m3-scope-1`) seeded OFFLINE from the stored company-facts evidence into a NEW ledger folder; the M2 ledger and its history stay untouched. New-concept facts are first seen at that snapshot and are therefore labelled RECONSTRUCTED, as the M2 seed was. Zero SEC requests. |
| D3 | Q4 rule | Q4 = fiscal year minus the three discrete quarters, only when all are present and consistent; always labelled DERIVED with its lines listed (same traceability as derived revenue). |
| D4 | TTM rule | Sum of four consecutive discrete quarters, none missing or conflicting; otherwise empty with a reason code; never interpolated. |
| D5 | Quarterly freshness (policy FP-2) | **Superseded by `docs/M3_METHODOLOGY.md` §6:** based on the days since the latest periodic filing's ACCEPTANCE (limit 150) plus a 14-day lag rule; the first draft (135 days from the quarter end) was wrong around the 10-K. Configurable like FP-1. |

## Stages (each ends with tests, an independent check and a local commit; the standing autonomy rules apply between stages)

**M3.1 Period model** (no scope change; uses revenue and the four other metrics already in the ledger). Classify duration facts by dates, never by the SEC's `fp`/`fy` labels:
quarter 80-100 days, half-year 170-200, nine months 260-290, year 350-380 (52/53-week years fit); instants for the balance sheet. Assign fiscal quarters from the company's own year end. Same restatement rule as annual (latest visible version wins, flagged).
*Done when:* every quarter of all 100 companies is classified or reported with a reason; property tests on invented calendars (calendar year, 52/53-week, a changed fiscal year end).

**M3.2 Discrete quarters.** Q1 and Q3 from 3-month facts; Q2 and Q3 from year-to-date differences when the 3-month fact is absent; Q4 by D3. Reason codes: `Q_DIRECT`, `Q_FROM_YTD`, `Q4_DERIVED`, `Q_MISSING`, `Q_CONFLICT`. A conflict gives no number.
*Done when:* Q1+Q2+Q3+Q4 equals the year within rounding for every company-year that has all four, and every exception is listed.

**M3.3 TTM and comparability.** TTM by D4; year-over-year pairs only for the same fiscal quarter; a restated quarter flags every TTM that contains it.

**M3.4 Scope extension (D2) and balance sheet.** Seed `m3-scope-1` offline; verify against the stored documents with the independent checker; balance-sheet items with the identity assets = liabilities + equity (within 1 unit of the filing's scale) as an independent consistency gate.

**M3.5 Verification and gates.** Quarterly revenue goes through the same consolidation rules as annual. `statement_check.py` learns the "3 Months Ended" and "9 Months Ended" columns so the newest 10-Q of a flagged company is verified from its own income statement (two requests per flagged filing, about 40 extra requests a year at the M2 flag rate). FP-2 as a pipeline gate with its own reason codes; a quarterly issue blocks `LATEST_VERIFIED` unless an unexpired documented quarantine accepts it.

**M3.6 Publication and independent verification.** `quarterly_engineering_v1` is published in the same verified commit as the annual dataset, with a manifest (inputs, policies, source commit, environment) and README disclaimers; a stdlib-only independent checker recomputes quarters, Q4, TTM and the balance-sheet identity from the raw company-facts documents and re-verifies the remote as M2.5 did. No change to the schedule, the kill switch or the permissions.

## Acceptance criteria for M3 as a whole
Deterministic rebuild byte-identical from the published ledger; every derived figure traceable line by line; no figure visible before its filing's acceptance time (acceptance basis) or our observation (observed basis); reconstructed history never labelled verified; all earlier tests unchanged and passing; the gate blocks on every new reason code (mutation-tested); the independent checker catches deliberate corruptions; the published dataset verified on the real remote.

## Costs and requests
SEC: about 0 new requests for M3.1-M3.4 (stored documents), about 40 per year for statement checks, about 210 per day unchanged for polling. GitHub: $0 (public repository); repository growth about 100-400 MB per year unchanged, plus about 1-2 MB for the new quarterly tables.

## Risks and how M3 handles them
Q4 derived from inconsistent inputs (D3 refuses and reports); year-to-date versus discrete confusion (classified by dates, tested on invented calendars); 52/53-week years and changed year ends (date-based, tested); restatements and amended 10-Qs (latest-visible-version rule, flags; amendments missing from company facts follow the existing `FACTS_MISSING_AMENDMENT` policy); companies whose revenue is only by segment (statement-derived and labelled, as Meritage); spin-offs and acquisitions distorting quarters (out of scope: recorded as a limitation, not corrected).
