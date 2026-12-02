# Multibagger Hunter: Architecture (Phase 3A, revised)

**Status:** approved direction; M0 experiments completed (see `M0_EXPERIMENTS.md`); M1 not started. Last updated 2026-11-24.
**How to read this file:** sections 1–2 are *decisions*. Section 12 lists what is *still open*. Nothing in section 12
may be treated as decided. Items marked **(unverified)** are claims we have not confirmed from a primary source.

---

## 1. Purpose and non-negotiable rules

Build a customizable stock-discovery engine. The owner's initial strategy: companies with a credible *fundamental*
path to 3–5x over 3–5 years, where the market may be under-estimating future performance.

Rules that override everything else:

1. **Never fabricate** financial data, analyst expectations or missing numbers. Missing stays missing (UNKNOWN).
2. **High growth is not undervaluation.** Fundamentals alone cannot show mispricing.
3. **Do not manufacture bullish assumptions** to reach a 3–5x target.
4. **The scanner may return zero candidates.** That is a valid, expected result.
5. **Deterministic Python** wherever possible. No black-box score.
6. **Operating cost target: $0.** No purchase or subscription without the owner's explicit approval.
7. **Preserve the working app and its tests.**

---

## 2. Approved decisions (owner, 2026-11-24)

| # | Decision |
|---|---|
| A1 | **SEC public float is the initial size proxy.** It is *not* market capitalization (see 2.1). |
| A2 | The 100-company **engineering test universe** is tentatively **10 micro / 35 small / 35 mid / 20 large** (by float proxy). Exact bucket boundaries are *proposed* in section 4 and still need approval (U1). |
| A3 | **Minimum financial history is configurable**, default **3 completed annual periods**, with a **separate short-history research track** for recent IPOs and thin histories. |
| A4 | **Quarterly extraction is built before the screening engine is completed.** |
| A5 | **Transparent qualification gates, configurable ranking, and rule-based evidence-confidence tiers.** UNKNOWN never silently becomes a zero or a pass. |
| A6 | **The GitHub repository stays public** for now. |
| A7 | **No purchases or subscriptions.** Initial operating-cost target is $0. |
| A8 | **Two modes:** a *public fundamental-screening* mode and a *private valuation* mode. Bring-your-own-key (BYO key) price access may be considered later, **only after the vendor's permission is confirmed in writing.** |
| A9 | **Historical snapshot logging starts early.** We do not assume the SEC API will always preserve every historical observation, so we keep the source evidence needed to reproduce our results. |
| A10 | **M1 universe parameters (owner, 2026-11-28):** public-float buckets micro $50M-<$300M, small $300M-<$2B, mid $2B-<$10B, large >=$10B with quotas 10/35/35/20; $100M annual-revenue floor in every bucket; nine-group SIC mapping; freeze **v1** now and consider a new version after the 2027 reporting season without overwriting v1; short-history companies on a separate future track; seed `multibagger-engineering-universe-v1`; config and seed frozen and committed before the final draw. |
| A11 | **M1 corrections (owner):** individual requests chosen over bulk archives at this scale (bulk revisited for the discovery universe); every candidate's float and measurement date verified against its real 10-K cover page (SEC notice of 21 July 2025); frames are discovery only, revenue and history decided from company-specific evidence; STALE_FLOAT kept distinct from NO_FLOAT; raw evidence for ALL decisions kept and backed up outside the repo; reproducibility depends on frozen inputs + config + seed; confirmed exclusions kept distinct from unresolved data errors (unresolved blocks the draw); common-stock eligibility and industry exclusions verified, not assumed from the ticker list. |

Also agreed earlier: two universes (engineering test + later size-aware discovery); revenue floor is a *configurable*
default ($100M), not a permanent exclusion; scheduled data pipeline separate from a read-only app; shared processed
dataset; strategies stored as data files; data-quality quarantine; reproducibility records on every run.

### 2.1 Public float is not market capitalization

`EntityPublicFloat` (a field on the cover page of each 10-K) is the market value of shares held by *non-affiliates*,
measured on the last business day of the company's *second fiscal quarter*. Compared with market cap it:

- **excludes insiders and other affiliates**, so it understates founder-controlled companies;
- is **up to ~12 months stale** and dated differently per company (fiscal calendars differ);
- is **missing for some filers**, and multi-class companies may report awkwardly.

It is used only to place companies into coarse size buckets. Buckets are labelled "micro-cap *proxy*", etc.

---

## 3. System overview

```
 SEC EDGAR (free)
      |
      v
 [PIPELINE]  scheduled job (GitHub Actions, if the M0 test passes) or local run
   1. cheap check: has a company filed anything new?
   2. download only what changed, politely (identifying User-Agent, <=~6 requests/second)
   3. store the raw responses as EVIDENCE            -> evidence/        (local, git-ignored)
   4. append to the LEDGER (v2): new/changed fact versions, events, a capture log -> data/ledger_v2/ (small CSVs, committed)
   5. validate; quarantine any company that fails checks
   6. build the PROCESSED DATASET (+ manifest)       -> data/processed/  (small, committed)
      |
      v
 [APP]  Streamlit, read-only: loads the processed dataset, runs the user's strategy in memory,
        shows PASS / FAIL / UNKNOWN per rule and per company.
```

Why separate the pipeline from the app: a user visiting the site should never trigger hundreds of SEC downloads.
One shared prepared dataset serves any number of users at the same cost.

### 3.1 Data layers and where each lives

| Layer | What it is | Size (M0 measurement, 5 companies) | In git? |
|---|---|---|---|
| **Evidence** | The exact bytes the SEC sent, gzip-compressed, named by SHA-256 fingerprint (identical content stored once) | 16 files, **1.6 MB** | **No** (local). Location for long-term archive is open: U3 |
| **Ledger (v2)** | Three kinds of append-only file: immutable fact/filing *versions*, an *events* log (only when something changed), and a *capture* log (what was observed in each snapshot). Filing records carry the SEC's *acceptance timestamps* | 4,876 fact + 471 filing versions = 0.86 MB; each snapshot appends about **1.1 KB per company** | Yes (`data/ledger_v2/`) |
| **Processed dataset** | Output of the extraction code for the app to read, with a manifest (fingerprint, row count, inputs, code version) | 50 rows, 12 KB | Yes |
| **Snapshots table** | One row per snapshot run: time, code commit, universe, counts | tiny | Yes |

**Ledger v2 rules (see `ledger_v2.py`):** facts, state changes and observations are kept in *separate* append-only files.

- `facts/` and `filings/`: one **immutable** row per version of a fact (or filing record), written once and never edited.
  Each has a `version_id` (a fingerprint of its content, so an edited row is detected) and the snapshot it was first seen in.
- `events.csv`: a row **only when something changes**: `superseded` (the SEC changed a value; points at the new version),
  `removed`, `restored`, or `payload_changed` (descriptive tags). An unchanged fact writes nothing at all.
- `captures.csv`: one row per company per snapshot, naming exactly which stored evidence files were read (their
  fingerprints) and how many facts were observed. "We looked and nothing changed" lives here.
- `snapshots.csv` and `sources.csv`: snapshot metadata (with honest code provenance) and the fingerprint of every SEC download.
- **"Last seen" is not stored; it is derived.** A version still active was last seen in its company's latest capture; one
  that ended was last seen in the capture before the event that ended it.
- The state at **any past snapshot** can be rebuilt by replaying events, and checked against the stored SEC files
  (`verify --deep`). A company that was not captured in a snapshot is never treated as having had facts removed.
- **Why v2 replaced v0:** v0 stored "last seen" on every row, so a snapshot in which the SEC changed nothing rewrote
  every row: 10,711 changed lines (1.71 MB of git diff) for five companies. v2 appends 22 lines (9.2 KB) for the same case.
  The v0 files (`data/ledger/`) are kept untouched, frozen, for the audit trail; `ledger.py` remains for the migration and
  its own tests.

**What the ledger deliberately does not do (yet):** it records only the SEC concept names our extraction uses today
(plus cover-page float and share count). Because the raw evidence is kept, later milestones can re-read old
snapshots for new concepts.

---

## 4. Universe design

**Principle:** the universe is produced by a script from written rules and a fixed seed, and stored as a data file.
Nobody hand-picks tickers. Rules are frozen *before* the results are examined.

### 4.1 Eligibility (all thresholds configurable; these are the defaults)

- US-listed common stock; files 10-Ks; reports in USD under `us-gaap`.
- Not a financial company, insurer, REIT, utility, SPAC/shell, or foreign (20-F/40-F) filer in v1.
- **Standard track:** at least 3 completed annual periods. **Short-history track:** fewer than that (kept separate).
- Latest annual revenue at least $100M (default).
- A float value must exist. Companies without one are *listed as rejected ("size unknown")*, never silently dropped.

### 4.2 Size buckets (PROPOSED, awaiting approval: U1)

Measured on the most recent `EntityPublicFloat` whose SEC acceptance time is on or before the universe freeze time.
Intervals are half-open (lower bound included, upper bound excluded). Boundaries are fixed dollar amounts, written down in
advance, and are not tuned.

| Bucket | Float range (USD) | Engineering-universe quota |
|---|---|---|
| Micro-cap proxy | $50M ≤ float < $300M | 10 |
| Small-cap proxy | $300M ≤ float < $2B | 35 |
| Mid-cap proxy | $2B ≤ float < $10B | 35 |
| Large-cap proxy | float ≥ $10B | 20 |
| (excluded: below $50M) | float < $50M | 0, but the count is reported |

Notes: the large bucket has no upper bound, so a mega-cap can qualify, but because draws are uniform at random (not
cap-weighted), most drawn "large" companies will be in the $10–100B range. The draw report must state how many are above
$100B. Fixed-dollar boundaries drift with inflation and markets, so a universe is re-frozen on a stated schedule, as a
new numbered version, never edited in place.

### 4.3 Reproducible random draw

1. Take the eligible population as of the freeze time.
2. Within each bucket, group by SIC industry division; allocate the bucket's quota across groups proportionally
   (largest-remainder rounding).
3. Order companies in each group by `SHA-256(seed + CIK)` and take the first N. Hash ordering does not depend on the
   Python version.
4. The seed is a fixed string committed to this repository **before** the draw runs. One run only; any redraw is a new
   numbered universe version, so there is no re-rolling until the sample looks nice.
5. Save the universe file, the rejected-candidates list and the draw report (population counts per bucket and group).

The five audited companies (AAPL, MSFT, NVDA, VRT, GOOGL) are **test fixtures**, not forced members.

### 4.4 Later: size-aware discovery universe

Same machinery, much larger, with small and mid-caps well represented and **no automatic exclusion of larger
companies**. Its rules are frozen before it is run.

---

## 5. Quarterly data methodology (approved direction; details to be built in M3)

- **Identify periods by dates, never labels.** Duration classes: quarter 78–105 days, six months 165–198, nine months
  255–290, year 350–380. The fiscal-year start comes from 10-K facts.
- **Derivation order for flow items** (revenue, income, cash flow, capex): direct 3-month fact → difference of two
  year-to-date facts from the same fiscal year → Q4 = full year − nine-month YTD. Every quarter records its method and
  source facts. **Non-additive items (share counts, ratios) are never derived**, so Q4 shares are UNKNOWN.
- **Cross-check** direct vs derived values where both exist; disagreement beyond tolerance marks the quarter Unreliable.
  (M0-time evidence on the five fixtures: direct and derived agreed to ≤0.01% wherever both existed.)
- **Concept names differ between 10-K and 10-Q** for the same company (observed for NVIDIA revenue and capex), so concept
  resolution is per company, per form, per period type.
- **TTM** = last full year + current YTD − same-period YTD of the prior year, cross-checked against the sum of the last
  four quarters.
- **Year-over-year only** (same fiscal quarter), never quarter-on-quarter. Use the **prior-year column printed in the same
  filing** so recasts compare like with like. Flag 13- vs 14-week quarters; do not silently normalize.
- **Acquisitions** are flagged, not adjusted (no standard "organic growth" in XBRL).
- **Acceleration** = this quarter's YoY growth minus last quarter's; needs 6 quarters. TTM growth needs 8.
- **Missing information** is UNKNOWN with a reason code. Never interpolated or forward-filled.

---

## 6. Metrics, gates, ranking, evidence confidence (approved direction; built in M3–M5)

- Every metric is a pure function returning one of: **a value, Not Applicable, Missing (reason), Unreliable (reason).**
- **Gates are absolute thresholds** with three outcomes: PASS, FAIL, UNKNOWN.
  A company with every required gate PASS is **QUALIFIED**; a required gate that is UNKNOWN gives
  **INSUFFICIENT EVIDENCE** (neither qualified nor failed). Zero qualified is a normal result; near-misses are shown.
- **Ranking applies only to QUALIFIED companies** and is configured in the strategy file. No randomness; values rounded
  to fixed decimals before sorting; ties broken alphabetically by ticker; the same inputs give the same output. Modes
  proposed: lexicographic (default) and weighted rank-sum (optional, with visible components). UNKNOWN in a ranking
  component is shown and handled by a stated policy; it is never imputed.
- **Evidence-confidence tiers** (High / Medium / Low) come from a published rule table (history length, share of rules
  evaluable, data-quality flags, data age). They are categorical, shown beside results, optionally usable as a gate,
  and never fed into the ranking.
- **Strategies are data files** (JSON/YAML) naming metrics from a fixed registry. The app never runs user-supplied code.
  Each result records the strategy hash, data snapshot id and code version.

---

## 7. Point-in-time integrity (for future backtests)

**Today's extraction is NOT point-in-time safe.** It uses the latest restated value, uses future filings as split
evidence, labels fiscal years using full history and judges staleness against today's date. It is correct for showing
current data and wrong for historical testing. M2 adds an `as_of(date)` mode.

What must be retained, append-only: the facts ledger (all versions, including amendments, with SEC acceptance
timestamps); dated filing lists; dated ticker/CIK/exchange mappings; universe definitions and every candidate's
eligibility result; extraction/concept-map/split-detection versions and the git commit; a dated corporate-actions
table; raw unadjusted prices plus corporate actions stored separately (private mode only); delisting dates and
returns; every scanner run record; and a research ledger of every configuration tried.

The v2 ledger already captures the first four on the five fixtures, and can rebuild its state at every past snapshot.

**Forward testing** is the primary validation: every run stores an immutable, timestamped snapshot that is evaluated
1, 3 and 5 years later against a base rate (random companies in the same universe) and an equal-weight benchmark.

---

## 8. Price data policy

- **Public fundamental-screening mode** uses only SEC data. Nothing price-derived is ever committed to this public
  repository, because git history is permanent and cannot honour a vendor's "delete when the plan ends" terms.
- **Private valuation mode** (prices, valuation ratios, reverse DCF, expectations gaps, 3x/5x scenarios) runs only
  locally or in a private deployment until a vendor's written permission says otherwise.
- **BYO key** (each user supplies their own vendor token) may be considered later, only after the vendor's permission is
  confirmed in writing.
- **Nothing is purchased or subscribed to** (A7).

Research summary (official vendor pages read 2026-11-24; prices change; full detail in the Phase 3A review):
the self-serve plans we examined (Tiingo, Massive, EODHD) are personal/internal use and do not permit public display
or redistribution; Tiingo and others sell separate redistribution/business licences at costs above the $0 target;
Tiingo's documentation says software where each user supplies their own token is not distributing Tiingo's data
(needs written confirmation). Delisted-company coverage was not confirmed for Tiingo or Massive price bars.
Third-party claims about Alpha Vantage, Alpaca, Sharadar and Stooq remain **(unverified)**.

---

## 9. Hosting and cost limits

| Item | Finding | Status |
|---|---|---|
| GitHub Actions on public repos | Free for standard runners; jobs max 6 h; scheduled runs can be delayed or dropped under load | verified in GitHub docs, 2026-11-24 |
| Scheduled workflows | **Disabled automatically after 60 days with no repository activity** in a public repo; what counts as activity is undefined; commits by the workflow's own token may not count | docs verified; keep-alive behaviour **unverified** (needs weeks) |
| GitHub repository | Recommended ≤10 GB on disk; single objects recommended <1 MB, blocked at 100 MB; 6 pushes/minute | verified |
| Streamlit Community Cloud | Memory ~690 MB–2.7 GB and CPU 0.078–2 cores *as of Feb 2024, may change without notice*; apps sleep after 12 h without traffic; redeploys on push (max 5/min); multiple apps per repo allowed | verified in docs. **Verified in M0:** a committed 11.7 KB dataset loads on Cloud, fingerprint matches, one disk read shared across visitors. Wake-from-sleep, data-only-push redeploy and concurrency not yet tested |
| SEC access | 10 requests/second total, regardless of machine count; the SEC may block IP addresses; third parties claim cloud IP ranges were blocked in the past | official rule verified. **Verified from a GitHub-hosted runner:** M0 run #1, 6/6 requests HTTP 200 at 6.6 requests/second. One run only; long-run reliability unknown |

Free operation is a target, not a guarantee. Any of these limits can change.

---

## 10. Repository layout (as of M0)

```
app.py                          live Streamlit app (unchanged by M0)
sec_client.py, financials.py    SEC download + audited annual extraction (sec_client gained fetch_bytes in M0)
ledger.py                       LEGACY v0 ledger (frozen; evidence store + SEC-JSON readers reused by v2; kept for migration and its tests)
ledger_v2.py                    v2 ledger: immutable versions + events + capture log, replay, verify (quick and deep)
ledger_migration.py             verified, non-destructive v0 -> v2 migration
provenance.py                   which code produced a result: source code vs generated data
dataset_loader.py               M0: load + integrity-check a processed dataset
experiments/m0_dataset_check.py M0: separate test page (not the live app)
scripts/                        verify_filings.py (Phase 2), snapshot_ledger.py (v2), migrate_ledger_v2.py, build_m0_dataset.py, m0_sec_spike.py
.github/workflows/              m0-sec-spike.yml (read-only, manual + weekly)
data/ledger_v2/                 the live ledger (v2) + MIGRATION_REPORT.json
data/ledger/                    legacy v0 ledger (frozen, untouched by the migration)
data/processed/                 processed datasets (see 3.1)
evidence/                       raw SEC bytes (local, git-ignored)
tests/                          offline tests
docs/                           this file and M0_EXPERIMENTS.md
```

---

## 11. Milestones

| Milestone | Content | State |
|---|---|---|
| **M0** | Experiments: SEC access from GitHub Actions; Streamlit loading a committed dataset; snapshot ledger on five fixtures; scheduled-workflow limits documented | **done**: both cloud experiments passed; the two design issues found (ledger churn U13, provenance flag U14) were fixed in M0 at the owner's request: ledger v2 + verified migration + corrected provenance |
| M1 | Universe builder: deterministic engineering universe from SEC public float (details in `docs/M1_UNIVERSE.md`) | **done**: universe revision r1 (100 companies), `docs/M1_UNIVERSE.md` |
| M2 | Pipeline, the ledger at scale (v2 foundation exists; add incremental capture so companies are captured only when they file, U16), `as_of(date)` mode, quarantine, snapshots for the universe | **done**: verified annual dataset published on the data branch; schedules prepared, not active (`docs/M2_COMPLETION_REPORT.md`) |
| M3 | Metric result types, then quarterly extraction (per-form concept resolution, direct/derived/TTM, reconciliation, audits) | **implemented and verified locally; cloud cutover prepared and rehearsed, not published** (`docs/M3_STATUS.md`, `docs/M3_CUTOVER.md`) |
| M4 | Extended fields (net income, stock comp, buybacks, acquisitions, debt, cash, depreciation), each audited; must honour `unreliable_inputs.csv` (net income, debt and cash already come with M3) | not started |
| M5 | Rule engine: gates, evidence tiers, ranking, strategy files | not started |
| M6 | Scanner UI | not started |
| 3B | Prices, valuation, reverse DCF, scenarios, in private mode, only after licensing is resolved | not started |
| 3C | `as_of` backtest harness with explicit limits | not started |

---

## 12. UNRESOLVED questions (not decided)

| ID | Question | Notes |
|---|---|---|
| U1 | Approve the exact float bucket boundaries and the revenue floor in section 4 | Proposed above; must be approved before M1 is implemented |
| U2 | Short-history track: entry thresholds, and whether a small recent-IPO sample belongs in the engineering test | A3 approves the concept, not the numbers |
| U3 | Where to archive raw evidence long-term at $0 | M0 measured ~1.6 MB per 5 companies (~0.3 MB per company per change). 100 companies is roughly 35 MB per full snapshot. Options: commit it (fine at this size, grows with scale), GitHub release assets (size limits **(unverified)**), or owner-managed backups. **Interim:** local-only with the tested two-copy backup procedure in `M0_EXPERIMENTS.md` (`verify --evidence-dir ... --strict`) |
| U4 | Can GitHub Actions reach the SEC without being blocked? | **Answered for one run: yes** (M0 run #1, 6/6 HTTP 200, 6.6 requests/second). Still open: whether it stays unblocked over weeks, since runners share changing addresses. The weekly scheduled run adds evidence |
| U5 | Does the pipeline's own commit keep a scheduled workflow from being auto-disabled? | Needs weeks of observation; M0 adds a weekly run to observe |
| U6 | Does Streamlit Cloud serve a committed dataset reliably, including after a data-only push and after sleeping? | **Loading verified on Cloud.** Still untested: waking after 12 h asleep, and a push that changes only data (a stale-cache bug in the test page was found and fixed while planning this) |
| U7 | Vendor permissions for any price access (public display, derived data, BYO key) | No vendor has been contacted |
| U8 | Default ranking mode and the evidence-tier rule table | Decided in M5 |
| U9 | Concept resolution rules per form and period type | Decided in M3 |
| U10 | Point-in-time share-split handling without a paid corporate-actions feed | SEC-only split evidence arrives late; needs a design in M2 |
| U11 | Whether old filings' acceptance timestamps are fully available for the whole universe | M0 captured them for the five fixtures only |
| U12 | The size and cadence of the discovery universe and its re-freeze schedule | After the engineering universe works |
| U13 | **RESOLVED 2026-11-24** (fixed in M0 at the owner's request, not deferred). Ledger churn | v2 format: immutable versions + events + capture log. **Measured:** a no-change snapshot used to rewrite 12 files / 10,711 lines (1.71 MB git diff); it now appends 22 lines to 3 files (9.2 KB), a 189x smaller diff, with 0 fact/filing/event files touched. Migration from v0 passed 44 checks including a deep cross-check against the stored SEC evidence; v0 was left untouched. Residual cost: see U16 |
| U14 | **RESOLVED 2026-11-24.** Provenance flag | `provenance.py` sorts changed paths into source code / generated data / other and flags only *source* changes, listing the paths. Verified with real git, including the original bug case (a pipeline run that only changes data files). Old snapshots keep their legacy flag in its own column and read `unknown` where it said dirty. Residual: see U18 |
| U15 | **Request pacing.** Our pacer allows ~6.7 requests/second; the SEC's limit (10/s) is shared by all machines | Observed 6.6/s from Actions. A multi-source pipeline needs one shared pacer, no parallel downloaders, and probably a lower ceiling |
| U16 | **Observation logs still grow with (companies x snapshots)** | Measured 1,088 bytes appended per company per snapshot (captures 256 B, sources 764 B, snapshot row amortized). 100 companies is about 106 KB per snapshot, about 38 MB per year if captured *daily*; v0 would have been about 12 GB per year. Plan for M2: capture a company only when a new filing is detected, and consider compacting `sources.csv` |
| U17 | **v0 retirement and what v0 could not record** | `data/ledger/` stays frozen (restored to its committed state, snapshots 1-2); an exact copy of v0 as it stood at migration (with snapshot 3) is kept outside the repository, verified by SHA-256; the owner decides when to retire v0 (it remains in git history). v2 was shown to work with v0 data deleted or replaced by garbage; one code dependency remains (`ledger_v2.py` imports helper functions from `ledger.py`) Not recoverable from v0, and recorded as such in `MIGRATION_REPORT.json`: history of descriptive-tag changes, and history of facts that vanished and returned (v0 showed them as simply active). In the actual data there were 0 such cases; the migration is built to *refuse* if the stored evidence ever contradicts the record, rather than guess |
| U18 | **Provenance covers files, not the software environment** | The flag says whether source files differ from the commit; it does not record Python or library versions. Add a hash of the installed packages to snapshot and manifest records in M2 |
| U19 | **Allocation basis for the draw** | Slots are split by candidate counts BEFORE the revenue check. Healthcare (many pre-revenue companies) gets 10 of 35 small-cap slots (29%); a planning estimate that only counts companies able to pass the revenue floor would give 8 (23%). Modest; recommended to keep (simple, uses only confirmed data). Alternative: weight by the planning estimate |
| U20 | **Inputs are bound to the whole config hash** | Any config edit, even adding explicit SIC ranges to G9, makes the stored inputs unusable and forces a re-collect (about 20 minutes, 3,228 requests). Safe but strict. A refinement would bind inputs only to the collection parameters (as-of date, look-back, float limits, exchanges, buckets) and bind the final universe to the full hash. Not needed if the proposed config is kept as is |
| U21 | **Suspected float scaling errors are excluded by rule, not verified** | 9 companies (for example Universal Display, tagged at $6.8 trillion) are excluded as `FLOAT_SCALE_SUSPECT_*` without reading their cover pages. They may be genuine mid-size companies. Optional: read those 9 cover pages for the record (no substitution of values either way). Errors that do NOT look implausible cannot be screened; they are caught by the cover-page check for companies reaching the draw |
| U22 | **Evidence volume and iCloud confirmation** | Evidence is now 73 MB (3,243 files). Backed up to the two approved locations and verified locally; iCloud upload completion is still not confirmed from the Mac (tracked separately) |
| U23 | **Universe v2** | Approved: consider a new version after the 2027 reporting season (floats dated June 2026), never overwriting v1 |
| U24 | **Financial-data freshness requirements (record before M5)** | The M1 draw accepted a company on an FY2017 revenue figure without flagging its age (Meritage Homes). The rule engine needs CONFIGURABLE freshness requirements (maximum age of the latest annual revenue and of the filing behind each metric), applied explicitly with their own reason codes and never implicitly. Decided by the owner 2026-11-29 as a requirement to meet before M5. **M2.3 (2026-11-30): implemented as `config/freshness_policy.json` (FP-1, engineering defaults) and applied by the pipeline gate with its own reason codes; defaults to be reviewed before M5** |
| U25 | **Meritage Homes: stale and unverified revenue** | Kept in the engineering universe and flagged in `data/universe/known_flags.json`: the SEC company-facts data has no annual revenue after FY2017 (no non-dimensional total). Its consolidated annual revenue is investigated in M2.3 (income-statement verification). **RESOLVED 2026-11-30:** the FY2025 income statement has no consolidated line; Homebuilding + Financial Service = $5,857,637,000, recorded as DERIVED (not verified consolidated). The same check found Benchmark Electronics (BHE) with FY2016 as its latest annual revenue in the SEC facts |
| U26 | **Annual dataset, consolidated revenue and statement verification (M2.3)** | `annual_extract.py`, `statement_check.py`, `annual_dataset.py`: point-in-time `as_of` on two bases, annual periods by dates, rule-based consolidated revenue with reason codes, income-statement verification for unsettled companies, freshness gate. Details: `docs/M2_PIPELINE.md` (M2.3). Open: statement checks are not yet run by the daily pipeline; the other metrics are as reported and unconsolidated |

---

## 13. Known limitations

- Fundamentals alone cannot prove mispricing; expectations are not observable for free; reverse DCF yields *implied*
  expectations that depend on stated assumptions. The product is a research shortlist, never a prediction or advice.
- Reports arrive 40–60 days after a period ends, and a forward test needs years to give evidence.
- XBRL has no non-GAAP adjustments; one-offs distort operating income; acquisitions inflate growth.
- Q4 share counts cannot be derived; 52/53-week years distort year-over-year comparisons.
- 100 companies give few independent outcomes; no statistical claims.
- Current ticker lists carry survivorship bias; free delisted-company price data may not exist.
- Financials, REITs, utilities and foreign filers are out of scope in v1.
