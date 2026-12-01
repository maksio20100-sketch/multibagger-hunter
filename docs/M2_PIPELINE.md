# M2: the automated financial-data pipeline

Status: **M2.1 approved (2026-11-29). M2.2 (incremental pipeline) is implemented and committed locally; M2.3 (annual dataset, consolidated revenue, freshness, income-statement verification) is implemented and committed locally. M2.4 (cloud automation) is on GitHub and was verified independently (M2.5); no schedule is active. Operations, kill switch and costs: `docs/M2_OPERATIONS.md`; closure: `docs/M2_COMPLETION_REPORT.md`; next: `docs/M3_PLAN.md`. Nothing is pushed, deployed or published remotely, and no production automation is enabled.**
Approved architecture, decisions and safeguards: see the M2 proposal and checkpoints in the project history; this file records what exists.

## M2.1 in one paragraph

One shared SEC fetch layer, the active universe loaded by CIK, and a ledger for all 100 companies seeded **offline** from evidence the project already
holds, written through crash-safe journalled transactions and verified independently. No live SEC data was collected except the 70 older filing-list
pages (70 requests). The M0 ledger (`data/ledger_v2`) and the frozen v0 ledger (`data/ledger`) were not touched.

## The pieces

| Module | What it does |
|---|---|
| `sec_fetch.py` | The ONE shared fetch layer: append-only manifest, outcomes OK / NOT_FOUND / FAILED / BLOCKED, resumption, per-run request budget, minimum spacing, offline mode, the SEC `Date` header recorded. **A 403 stops the run and nothing else is requested in it** (a 403 seen on a HEAD request to the company-facts address is observed endpoint behaviour, not proof that GET cannot be blocked). Only GET is used. Evidence goes to the existing content-addressed store. The M1 collector (`universe_inputs.py`) is now a thin subclass: same behaviour, same file format (r0 and r1 replay byte for byte). |
| `active_universe.py` | Loads `data/universe/active_universe.json` by CIK and refuses an edited, incomplete or mismatched universe. Carries the label: selected 2026-11-28; not historical membership; not survivorship-bias-free; not for backtesting. |
| `ledger_scope.py` | What the M2 ledger records: the `financials.METRICS` concepts plus every revenue-candidate concept, the two cover-page facts, all 10-K/10-Q-family filings and the status notices (Forms 25, 25-NSE, 15, NT 10-K, NT 10-Q, 8-A12B). `known_at()` returns the SEC acceptance time and **None** when it is missing; the filing date is never a silent substitute (an explicit, labelled fallback exists for non-strict callers). |
| `ledger_journal.py` | Journalled, crash-safe writes with verified recovery, the history chain, one-writer locking, and durable checkpoints (see below). |
| `ledger_seed.py`, `scripts/seed_ledger.py` | Seed, verify, status and recover commands. |

## Crash safety, precisely

Each company is one journalled transaction over several files: plan (before/after size and SHA-256 per file) -> durable journal entry -> durable file writes
(flushed to disk, renamed, directory flushed) -> durable commit marker. Recovery after an interruption **classifies every file against the plan and refuses
(changing nothing) if any file is in an unrecognised state**; it rolls forward if everything was applied, otherwise back, and it restores a file only after
re-hashing its first `pre_size` bytes against the recorded checksum, so committed records can never be altered by recovery. `verify_history` re-hashes every
committed prefix and checks that consecutive transactions on a file chain together, so edits, deletions and unjournalled appends are detected.
Crashes were injected before the journal, after each file and before the commit marker; recovery reproduced the bytes of an uninterrupted run.

**Local journals cannot survive the loss of an ephemeral runner.** The design distinguishes the cases: a surviving disk is recovered from its journal; a lost runner
is restored from the last PUBLISHED `LEDGER_CHECKPOINT.json` (size and SHA-256 of every ledger file after each commit), and work after that checkpoint is fetched again.
`classify_state` reports CLEAN / RECOVERABLE_LOCAL / CORRUPT / RUNNER_LOSS_RESTORE / BEHIND_OR_DIVERGED. Publishing checkpoints is later work (M2.2+).

## What the seeded ledger is

An **observation** made on 2026-11-28 (the M1 downloads, each with its own retrieval time in `sources.csv`), plus the 70 older pages fetched on 2026-11-29.
Every fact's `first_seen_snapshot` is the seed, because that is when this project first saw it. Earlier history is **reconstructed** from that one observation using
SEC acceptance times; it is not verified point-in-time data. The four clocks stay separate: filing date, acceptance time, public availability (SEC dissemination,
not recorded per filing) and our observation time.

## Known limitations at the M2.1 checkpoint

* Consolidated revenue is not decided yet (M2.3). In the seeded data 78 of 100 companies carry two or more revenue-candidate concepts across their history.
  **Meritage Homes has no annual revenue after FY2017 in the SEC company-facts data** (no non-dimensional total is published); the M1 draw accepted it using that
  FY2017 figure (`latest_revenue_period_end` 2017-12-31) without flagging the age. Its current revenue needs the income-statement verification planned for M2.3.
* Coverage gaps by concept: operating income is missing for 4 companies, capex for 2, diluted shares for 1 (extended concept resolution is M2.3/M4).
* Journal files add about 1.2 KB per capture (0.24 MB for the seed); compaction is a later decision.
* The writer lock is a local file. Cross-machine exclusion (workflow versus local runs) is designed (writer lease on the data branch, fast-forward-only pushes) but not built.

## Owner decisions at the M2.1 checkpoint (2026-11-29)

1. **Ledger scope unchanged** (`ledger_scope.SCOPE_ID` `m2-scope-1`).
2. **Meritage Homes (CIK 833079) stays in the engineering universe, explicitly flagged:** its latest annual revenue in the SEC data is FY2017, and its current revenue
   eligibility is **unverified** (the M1 draw accepted it using the FY2017 figure; its revenue is very probably far above the $100M floor, but our data cannot show it).
   The flag is recorded in `data/universe/known_flags.json`. It is investigated in M2.3. The r1 files are not edited.
3. **Requirement recorded (before M5):** configurable **financial-data freshness requirements**, for example the maximum age of a company's latest annual revenue and of
   the filing a metric comes from, applied as an explicit rule with its own reason code, never implicitly. See ARCHITECTURE U24.
4. **The 70 older filing-list pages are NEWLY RETRIEVED evidence** (2026-11-29, 22:45 UTC, each with its fingerprint, retrieval time and the SEC `Date` header in
   `data/ledger_engineering_v1/fetch_manifest.csv`). The originals fetched in M2.0 were lost when a scratch folder was wiped; equal total size (10,329,836 bytes against the
   10,329 KB recorded then) does **not** prove the new files are identical to the lost ones, and nothing relies on that.
5. **The remaining limitations listed above are accepted** for this checkpoint.

## Where things live (local branches; nothing is published)

* `main`: code, tests, docs and the small universe files. **No raw evidence and no credentials ever go on `main`** (`evidence/` and `.streamlit/secrets.toml` are git-ignored).
* `data/m2-ledger-engineering-v1` (local branch, based on the M2.1 code commit): the seeded ledger (`data/ledger_engineering_v1/`) and its verification outputs
  (`data/pipeline_verification/m2_1/`). It is not an approved remote publication; durable evidence publication is a later checkpoint.
* The seeded ledger was regenerated offline from clean, committed source code; its snapshot row records `source_dirty = false` and the code commit.


## M2.2: the incremental pipeline (`pipeline_engine.py`, `pipeline_state.py`, `publish_target.py`, `scripts/pipeline_run.py`)

**One run:** take the writer lease (and the local lock) -> recover or restore -> for each company, stalest first, within a request budget (400) and a time cap:
POLL the filing list (1 GET), DETECT (compare with the ledger over the window the `recent` block covers), CAPTURE only if something changed or a recheck is due
(one journalled transaction) -> snapshot row (one per run that captured anything) -> checkpoint -> gate -> LATEST_VERIFIED.

* **Delayed facts:** a new periodic filing whose facts are not yet in the SEC company-facts data is PENDING, rechecked on a CALENDAR schedule (days 1, 2, 3, 7 after detection;
  a skipped or dropped run just catches up); then FACTS_MISSING. A filing with `isXBRL = 0` is not expected to have facts. After capture a **7-day settle recheck** and a
  **30-day reconciliation** (at most 5 companies a run, oldest first) re-read the facts; differences become ledger events dated by OUR observation.
* **Idempotent:** rows are keyed by content (`version_id`); a capture that would change nothing is not written; a run that finds nothing writes nothing to the ledger
  (the SEC lists are compared; the 8-K-type churn of the filing list is not a ledger change). Each run has its own, strictly later, snapshot id; captures of an interrupted run
  get their snapshot row at the next run (found by random fault schedules: reusing an id let one company be captured twice in one snapshot).
* **Per-company freshness and failures** (`company_state.json`, `status_events.csv`, `runs.csv`, `company_status.csv`) live in a separate state folder (the future status branch),
  so a no-change or failed poll never touches the ledger. States: FRESH, PENDING_FACTS, FACTS_MISSING, FAILED, STALE (computed), QUARANTINED (computed).
* **The gate and LATEST_VERIFIED.** The pointer advances only when the run was clean, the ledger verifies deeply, every company is FRESH or covered by a **documented, unexpired
  quarantine policy** (`data/universe/quarantine_policy.json`: reason codes, rationale, review-by date; an entry without a rationale is refused), and no required data is pending,
  missing or unreliable without such a policy. Otherwise the pointer stays on the last good state and the failure is recorded in the state files only. A poll that changed nothing
  does not move the pointer (no churn). Amendments whose facts never appear are FACTS_MISSING_AMENDMENT (policy QP-3; measured 1 of 77 XBRL amendments since 2012);
  an original filing's missing facts are never covered by it.
* **Publication order:** evidence (copied to the target and re-read there) -> ledger tree and state as a checkpoint (a recovery point that may be partial) -> the verified
  pointer. A crash anywhere leaves at worst harmless orphan evidence; the pointer never points at an unpublished checkpoint.
* **Runner loss:** restore ledger and state from the last published checkpoint (the local copy is moved aside, never deleted), pull the evidence the ledger refers to, continue.
* **Fenced lease:** every lease change creates the next VERSION exclusively. Every publication re-reads the CURRENT lease under the target's lock and refuses unless the writer's
  version is the current one, held by that run, and unexpired, so an expired or replaced writer cannot publish after resuming. An expired lease is taken over automatically only
  after the target verifies clean (latest checkpoint's trees, every evidence file, the verified pointer); otherwise TakeoverRefused and a person must look. Local runs never take over.
  The target here is a folder (`LocalDirTarget`); the git-branch target (commit with expected parent = the same compare-and-swap) is M2.4 and needs approval.

**Tests:** fake-SEC scenarios (new filing, lag, never-arriving facts, amendment, silent correction, removal, 403, 5xx, truncation, budget), a crash at every pipeline point and
inside ledger transactions, loss of the whole runner, the lease and fencing rules, 17 safety rules mutation-tested, **40 random crash/failure schedules that must converge to the
state of a fault-free history**, and a **shadow replay on the real evidence** (100 companies, 25 simulated new filings): exactly those 25 captured, 0 false alarms, a ledger
with the same 86,200 fact versions and 8,504 filings as one seeded directly. A **limited live dry run** (real SEC, scratch folder only): 105 requests, 100 polls OK, outcome NO_CHANGE_OK.
Independent checks: `data/pipeline_verification/m2_2/independent_pipeline_check.py` (standard library only).


## M2.3: the annual dataset (`statement_check.py`, `annual_extract.py`, `annual_dataset.py`, `scripts/annual.py`, `config/freshness_policy.json`)

**What it answers.** (1) "What did the SEC data show for company X's fiscal years if I only look at what could be known at moment T?"
(2) "Which number is the company's *consolidated* annual revenue, and how far can it be trusted?" (3) "Is every company's required data fresh enough
to advance `LATEST_VERIFIED`?"

**Point-in-time `as_of` (two bases, both explicit).**

| basis | a fact version is visible when |
|---|---|
| `acceptance` (default) | the filing that carried it was **accepted** (acceptance time, never the filing date), it is active in the ledger's observed state, and, if it was first seen after the seed, we had observed it. A correction found in 2027 never leaks into 2026. |
| `observed` | we **observed** it (first-seen snapshot). Before the seed snapshot nothing is visible. |

A fact whose filing has no acceptance time is *excluded and counted*, never guessed. Facts first seen at the seed snapshot are labelled
`RECONSTRUCTED` (placed in time from one later observation); only versions first seen by a later real run are `OBSERVED`. The dataset never calls
reconstructed history verified point-in-time data.

**Annual periods are found by dates**, not by the SEC's fiscal-year labels: a 10-K fact spanning 350-380 days (this admits 52/53-week years and
excludes quarters, half-years and multi-year totals; a figure inside a 10-Q is never annual). Where later filings change a year's number, the latest visible
version is used and the row carries `restated = yes`.

**Consolidated revenue (rules, applied per fiscal year; the reason code is a column).**

| code | meaning |
|---|---|
| `SINGLE_CONCEPT` / `CONCEPTS_AGREE` | one total concept, or several with the same number |
| `TOTAL_REVENUES_CONCEPT` | concepts disagree and `Revenues` is the largest: it is the total, the rest are parts (flag `MULTI_CONCEPT_DISAGREE`) |
| `COMPONENT_ONLY` | only goods-only / services-only / home-building-only concepts: **no consolidated revenue, value empty** |
| `AMBIGUOUS` | concepts disagree and no rule resolves it, or a component exceeds the total: value empty |
| `NOT_REPORTED` | no revenue concept for that year |
| `VERIFIED_FROM_STATEMENT` | the ledger value equals the revenue line of the filing's own income statement (within the statement's rounding) |
| `RESOLVED_BY_STATEMENT` | the ledger gave no usable value; the statement's single consolidated line is used |
| `DERIVED_FROM_STATEMENT` | the statement shows revenue only by segment; top-level segments are added (a segment equal to the sum of others is a parent and is not counted twice). Flagged `DERIVED`, source `STATEMENT_DERIVED`; **never called verified consolidated revenue** |
| `STATEMENT_CONFLICT` | ledger and statement disagree: value empty |

Other metrics (operating income, operating cash flow, capex, diluted shares) are *as reported, first matching concept*, without consolidation or
split adjustment.

**Income-statement verification (`statement_check.py`).** Every XBRL filing ships rendered statements. For the few companies the ledger cannot settle,
`FilingSummary.xml` is read, the income statement is found (a plain "Statements of Operations/Income/Earnings" first; a combined
"... Comprehensive (Loss) Income" statement only if there is no plain one; parentheticals, balance sheets etc. excluded), its table is parsed (scale from the
header, annual columns by their dates), and the revenue line is read. At most **two requests** per company, only for companies whose revenue is
unsettled, never for a page that could not be identified; both documents are kept as evidence with their SHA-256 and recorded in a request manifest.
Statement results are labelled by their own source, never merged silently into ledger facts.

**Freshness policy (`config/freshness_policy.json`, FP-1, configurable).** Required metric: `revenue`. Latest annual revenue must be for a year that ended
within **548 days** of the as-of date (`STALE_REVENUE`); a 10-K accepted more than **14 days** ago must already be reflected (`REVENUE_LAGGING`); a
company with no usable revenue is `REVENUE_MISSING`; an unresolved ambiguity is `REVENUE_AMBIGUOUS`; a rule-picked total with no statement
confirmation is `REVENUE_UNVERIFIED`. These are engineering defaults chosen by the implementation within the approved architecture; revisit before M5.

**The gate.** `annual_dataset.make_quality_check` is the pipeline's `quality_check` hook: each issue blocks `LATEST_VERIFIED` unless an **unexpired,
documented quarantine policy** names that exact reason code (and company). A quarantine entry marked `"status": "superseded"` accepts nothing and stays
only as documentation (QP-1, Meritage, is superseded by the statement verification below). `scripts/pipeline_run.py` applies the hook, reading
`statement_checks.csv`.

**The dataset and its manifest.** `scripts/annual.py build` writes `annual.csv`, `quality.csv`, `issues.csv` and `MANIFEST.json` (inputs: ledger tree
SHA-256, scope id and SHA, freshness policy id and SHA, statement-check SHA, seed snapshot; outputs: SHA-256 of each file; code commit and dirty flag;
environment fingerprint; row, issue and origin counts; limitations). The build is deterministic: the same inputs give byte-identical files.

**Measured on the real ledger (as of 2026-11-29 23:50:00 UTC, acceptance basis; see "The as-of moment" below).** 100 companies, 1,413 annual rows. Without statement checks, 7 companies were flagged
(Meritage, Benchmark Electronics, Harley-Davidson, Sarepta, Arcutis, Antero Resources, Xylem; 10 issues). Their newest 10-K income statements were read (14 requests); with them,
no company has an issue. Meritage's statement shows no consolidated revenue line, only Homebuilding $5,824,435K and Financial Service $33,202K (Homebuilding
itself equals Home closings plus Land): FY2025 revenue is recorded as **$5,857,637,000, derived from the statement, flagged as derived**. The Meritage
flag in `known_flags.json` now carries this resolution; the original M1 acceptance (an FY2017 homebuilding-only figure) is not edited. Benchmark
Electronics (BHE) had the same defect that was not noticed in M1: its latest annual revenue in the SEC facts is for FY2016 (STALE_REVENUE); the statement
gives FY2025 sales of $2,659,108,000.

**The as-of moment, explained.** The dataset is built as of **2026-11-29T23:50:00Z**: after everything it uses and before the moment it was built. The newest
ledger information is the seed observation (snapshot `20261129T225528Z`; its downloads were retrieved 2026-11-28 22:05Z to 2026-11-29 22:45Z) and the newest
statement document was retrieved at 2026-11-29T23:43:31Z; the build ran afterwards (its time is `built_utc` in the manifest). Nothing in the ledger, the statement checks or the evidence is dated
after the as-of moment, and `scripts/annual.py` **refuses an as-of moment later than the clock** (`assert_not_future`). Early exploratory builds used a round
2026-11-30T12:00Z; no future information existed to be included (nothing is dated after 2026-11-29T23:43:31Z), but that value was replaced and the guard added.
The tests use simulated clocks in December 2026 inside a fake SEC; they never touch real data.

**Derived revenue is traceable.** `statement_checks.csv` has a `lines` column: every revenue line the parser considered, its member, concept, value in the statement's
units, and its treatment: `ADDED`, or `NOT_ADDED: part of <parent>` (a member equal to the sum of two or more smaller members in every annual column is a parent;
its parts are listed and never added again, including parent-of-parent chains). The independent checker re-adds the `ADDED` lines, re-checks that each parent
equals its listed parts, and finds every line on the stored page. For Meritage: Homebuilding 5,824,435 (added; Home closings 5,763,597 + Land 60,838 not added) +
Financial Service 33,202 (added) = 5,857,637 (thousands).

**Independent check.** `data/pipeline_verification/m2_3/independent_annual_check.py` (standard library only, imports no project code) recomputes revenue from
each company's raw company-facts document, re-reads each stored statement page with a different method, and checks manifest hashes, labels and freshness.

**Limitations.** Statement verification covers the newest 10-K of flagged companies only (older years are as the ledger shows them, with their reason codes);
statements are read as rendered (a layout the parser does not recognise gives a status, never a number); the freshness limits are engineering defaults; the
dataset is for the Nov-2026 engineering universe (not survivorship-bias-free, not for backtesting); statement checks are run by `scripts/annual.py`, not yet by the daily pipeline
(a new flagged 10-K blocks the gate until the check is run); shares are as reported.

## Tracked for M2.4 (not done; each needs the M2.4 scope or an approval)

1. ~~**Statement-verification automation.**~~ **DONE in M2.4** (the engine runs it for newly flagged filings; see `docs/M2_CLOUD.md`). Original note: `scripts/annual.py check-statements` is run by hand. The daily pipeline does not run it, so a new 10-K for a company whose revenue the
   ledger cannot settle blocks `LATEST_VERIFIED` (`REVENUE_UNVERIFIED` / `REVENUE_LAGGING` / `REVENUE_MISSING`) until someone runs it. M2.4 should call it inside the pipeline
   run (only for newly flagged filings, at most two requests each, inside the run's request budget, evidence published before the pointer moves), and add the check rows to the checkpoint.
2. The git-based publish target (the local-folder target copies whole trees per checkpoint), and the scheduled, lease-holding workflow (needs the owner's approval to enable).
3. Python 3.12 is unproven until CI can run; the M0 weekly spike workflow results are unverified.
4. Statement checks cover the newest 10-K of flagged companies only; older flagged years keep their ledger reason codes.
5. Freshness defaults (FP-1) are engineering values to be reviewed before M5.

## M2.4 summary

Cloud automation is in `docs/M2_CLOUD.md`: the git-based publish target (fast-forward-only pushes as the compare-and-swap), status-branch heartbeats, automated statement
verification, the verified-dataset publication gate, GitHub workflows (CI on Python 3.12, pipeline in safe dry-run mode, watchdog; no schedule active), hash-pinned dependencies,
and the data-only Streamlit viewer. Remaining revenue gaps: `docs/M2_REVENUE_GAPS.md`.
