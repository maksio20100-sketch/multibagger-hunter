# M2: the automated financial-data pipeline

Status: **M2.1 approved (2026-11-29). M2.2 (incremental pipeline) is implemented and committed locally; M2.3 (annual dataset, consolidated revenue, freshness) is in progress. Nothing is pushed, deployed or published remotely, and no production automation is enabled.**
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
