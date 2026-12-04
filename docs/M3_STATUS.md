# M3 status: quarterly financial data (2026-12-04) — implemented, tested, verified locally; cutover PREPARED, REVIEWED (Codex, 4 rounds) and RE-REHEARSED on the final code; NOT published, NOT cut over

Approved scope: `docs/M3_METHODOLOGY.md` (v2). Nothing in this list has been pushed, deployed or scheduled, and the cloud ledger and workflows are unchanged (still the M2 scope).

| Milestone | What exists | Evidence |
|---|---|---|
| M3.1 period identity | `fiscal_calendar.py`: the calendar is built from the company's own filings; a duration window can only REJECT a fact; SEC `fy`/`fp` labels unused; breaks, ambiguity, unknown calendars flagged | 24 tests (calendar-year, 52/53-week, January year end, changed year end, ambiguity, no-annual-facts) |
| M3.2 quarters, Q4 | `quarterly.py`: reported quarters kept; Q2/Q3 from year-to-date differences and Q4 = FY − M9 for additive flows only with the same tag, unit and calendar; reported Q4 kept (EPS and weighted shares never derived); version-compatible inputs (else original vintage, labelled); per-filing precision; independent vs algebraically equivalent checks named | 32 tests |
| M3.3 TTM | FY(prior) + YTD − YTD(prior) / FY; independent cross-check only with four reported quarters; every input asserted visible at the as-of moment; calendar-break and non-additive rules | in the same tests |
| M3.4 ledger expansion | `m3_seed.py`, `ledger_scope.Scope`: new ledger folder under `m3-scope-1`, replayed OFFLINE from the M2 baseline's stored evidence; M2 ledger only read; scope mixing refused; `scripts/m3_regression.py` | M3 ledger: 244,446 fact versions, all 86,200 M2 versions reproduced with identical ids; deep re-read passes; **annual dataset rebuilt from it is byte-identical to the published M2 baseline** (record: `data/m3_regression/annual_regression_record.json` on the local branch) |
| M3.5 freshness and statements | `quarterly_freshness.py` + `config/quarterly_freshness_policy.json` (FP-2); `statement_check` reads the 3-month columns of a 10-Q; `quarterly_dataset.run_quarterly_statement_checks` (two requests per unsettled recent filing) | 18 SEC requests (9 filings) took 100 companies from 89 CURRENT + 11 LAGGING to 100 CURRENT, no open issue |
| M3.6 dataset, gate, independent check | `quarterly_dataset.py` (long format, manifest, README), engine opt-in (`RunContext.quarterly_policy_path`: dataset, gate and statement automation; the git target publishes `data/quarterly_engineering_v1` beside the annual dataset), `verification/m3_independent_quarterly_check.py` | 88,915 quarterly rows and 49,761 TTM rows; independent check traced 27,413 reported + 10,593 derived + 2,524 debt + 27,111 TTM values to the raw documents: no problems; catches 11 of 11 planted corruptions |

**Rule mutations:** 22 deliberate breaks of the M3 rules (window ignored, vintage ignored, EPS Q4 derived, false independence claims, missing debt as zero, double-counted borrowings, no precision tolerance, as-of guard removed, overdue/stale/old-gap logic, statement disagreement accepted, M2 folder as seed target, scope mixing) — all caught by the tests.

## Cutover preparation (2026-12-02)
Everything needed to publish M3 safely is prepared locally; **nothing was pushed, deployed, scheduled or switched**. The full plan, the exact manual sequence, the rollback table and the rehearsal results are in `docs/M3_CUTOVER.md`.
* Ledger modes `m2` / `m3` (`ledger_modes.py`): separate branches, scope guard, the independent checkers as a gate before the verified pointer moves (`dataset_verification.py`), a cut-over bootstrap that carries the pipeline state forward and marks the seed unverified.
* The M3 branch is bootstrapped locally (`731d590`, 316 evidence files, no M3 verified pointer). A rehearsal on a local bare repository with the real SEC passed: M3 dry run, M3 publish, fresh-clone verification, watchdog and an M2 rollback dry run, with the M2 branches byte-identical throughout. The first rehearsal run found and fixed a real checker defect (it read only the seed's raw documents).
* Revenue conflicts: `docs/M3_REVENUE_CONFLICTS.md` (4 recent material cases at 3 companies; 126 of 132 conflicts are older than 24 months) and the machine-readable `unreliable_inputs.csv` published with the quarterly dataset (re-derived by the independent checker) for M4 and M5.
* Workflows have a `ledger` input and read the `PIPELINE_LEDGER` variable for scheduled runs; `config/github_ruleset_pipeline_protection.json` is the desired state of the EXISTING ruleset (one added branch pattern).

## Review and re-rehearsal (2026-12-04)
* An independent Codex review of the cutover found real defects (cross-ledger writes through CLI overrides, a fail-open independent checker, silently skipped freshness cases, TTM agreement labels claimed at another restatement vintage, a remote check that could not verify M3, no recovery path). They were fixed in `988ddf5`, and three further Codex review-and-fix cycles (`b670f9c`, `52e5326`, `8bbd340`) closed every finding confirmed in code, each with a regression test that fails without its fix. Details: `docs/M3_CUTOVER.md` sections 2, 4 and 6; methodology corrections dated 2026-12-04 in `docs/M3_METHODOLOGY.md` (no published values change; 676 TTM rows lose an agreement label they did not earn).
* Re-rehearsal on `8bbd340` with the real SEC: dry run, two publishes, M2 rollback, the independent remote check on fresh clones (no problems, no warnings), a restore exercised end to end; M2 branches byte-identical throughout. Record: `verification/records/m3_cutover_rehearsal_2026-12-04.json`.

## Real-data results (the 100 companies, as of the baseline moment 2026-12-01T15:25:28Z)
* Recent fiscal years resolve about 97% of quarter slots: reported 73-75%, derived Q4 about 22%, missing 3-6%.
* Reported-versus-derived checks: revenue 2,426 agree (202 of them at the original vintage), 117 disagree (kept as reported, flagged); operating income similar. TTM: 27,111 values published; 721 of the 38,703 additive TTM slots are `TTM_CONFLICT` (four reported quarters contradict the cumulative figures: no number published), 10,326 `TTM_NOT_AVAILABLE`, 356 `CONCEPT_INCOMPATIBLE`, 189 `TTM_CALENDAR_BREAK`.
* 100 `Q4` values are empty because the reported Q1-Q3 contradict the reported nine months (`Q4_CHECK_INDEPENDENT_CONFLICT`); 6,781 facts are not on a calendar (mostly the oldest comparatives, which no 10-K in the ledger corroborates) and are counted, not used.
* Debt: R2 1,630, R1 606, R3 465, R4 376 company-periods; partial 589; not reported 1,956 (none shown as zero).
* The seven statement-verified newest 10-Qs (Meritage derived from segments; Benchmark, Sarepta, TSSI, Harley, Antero, Xylem read directly) and the two Q2 filings of Meritage and Benchmark are recorded with their true retrieval times (all RECONSTRUCTED: seed-era filings).

## Where things are (all local)
* `main` holds all code, tests, policies and the independent checkers (`verification/`), and the records `verification/records/m3_quarterly_check_2026-12-01.json`, `m3_revenue_conflicts_2026-12-01.json`, `m3_cutover_rehearsal_2026-12-02.json`, `m3_cutover_rehearsal_2026-12-04.json`.
* Local branch `data/m3-ledger-engineering-v2` = `731d590` (7 commits on the M2 baseline `c31e3e4`): `data/ledger_engineering_v2`, the seed quarterly dataset `data/quarterly_engineering_v1` (an older build, superseded by the first M3 publish), the regression record, and the cut-over bootstrap (checkpoint 3, 316 evidence files, `data/UNVERIFIED_M3_SEED.md`; its only verified record is the inherited M2 one, see `docs/M3_CUTOVER.md` §2.3). **Unpublished** so that it cannot collide with the pipeline's writes.
* Evidence: both backups updated (3,650 files each, fingerprints re-checked).

## Reproduce
```bash
python scripts/seed_ledger_m3.py --source-ledger <M2 ledger> --target-ledger <NEW folder>     # offline
python scripts/m3_regression.py --m3-ledger <M3 ledger> --statement-checks-dir <annual folder>   # must exit 0
python scripts/quarterly.py check-statements --ledger-dir <M3 ledger> --out-dir <folder> --evidence-dir evidence   # only if something is unsettled (at most 2 requests each)
python scripts/quarterly.py build --ledger-dir <M3 ledger> --out-dir <folder>                  # offline, deterministic
python -I verification/m3_independent_quarterly_check.py <M3 ledger> evidence <folder>
```

## Not done on purpose (needs the owner)
1. **Cutover**: the cloud pipeline still writes the M2 ledger. Switching it to the M3 ledger (a new publish folder name, a new bootstrap of the M3 ledger and its evidence to the data branch, `quarterly_policy_path` set in the workflow) is outside the approval.
2. **Publishing** the local M3 branch or the quarterly dataset.
3. Enabling any schedule. The existing kill switch, permissions and gates are unchanged.

## Limitations (also in the methodology)
Reconstructed history; precision inferred from values; reclassifications that restate a cumulative figure without restating an earlier quarter's separately-filed figure cannot always be seen (the independent reported-quarter check catches many and reports the rest as disagreements); no split/currency/pro-forma adjustment; debt excludes leases and uses one recipe per company-period; filer-category deadlines are informational; the unclassified-fact count is dominated by the oldest comparatives.
