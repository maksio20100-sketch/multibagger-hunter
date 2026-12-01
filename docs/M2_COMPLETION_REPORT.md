# M2 completion report: the automated financial-data pipeline

**Outcome.** A daily-capable, fenced, recoverable pipeline publishes a verified annual dataset for the 100-company engineering universe to a protected git branch, with evidence by SHA-256, strict gates and an emergency stop.
It has run on GitHub: two dry runs, one publish, one watchdog, all green; the published result was verified independently from fresh clones. **Not active:** no schedule is switched on (it is prepared, see `docs/M2_OPERATIONS.md`).

| Milestone | What it delivered | Key numbers |
|---|---|---|
| M2.1 `1ca1fa7` | one shared SEC fetch layer; universe by CIK; ledger seeded offline through crash-safe journalled transactions | 100 companies; 70 filing-list pages (70 requests); 399 tests |
| M2.2 `d714a96` | incremental engine (detect, capture, pending-facts retries, settle rechecks, monthly reconciliation), fenced versioned leases with verified takeover, publish target, gate with documented quarantine | 485 tests; 17/17 rule mutations caught; 40 random fault schedules converge; shadow replay on real evidence 25/25; live dry run 105 requests |
| M2.3 `7cf5d8c` | annual dataset with point-in-time `as_of` (acceptance and observed bases), annual periods by dates, consolidated-revenue rules with reason codes, income-statement verification, freshness gate, manifest | 1,413 rows; 7 flagged companies settled from their statements (14 requests); Meritage derived and labelled; Benchmark Electronics' stale FY2016 revenue found; 572 tests |
| M2.4 `ffb9ab0` `73bbba7` `6ed179e` `cddd2ea` `e0b8e4e` | git publish target (fast-forward-only pushes as the compare-and-swap), status-branch heartbeats, automated statement verification, verified-dataset gate, hash-pinned dependencies, CI on Python 3.12, workflows (manual, dry-run default), data-only viewer | CI on CPython 3.12.16; 666-672 tests; two real bugs found by rehearsal and inspection (evidence hidden by an inherited `.gitignore`; the system git configuration hiding the login) and fixed with regression tests |
| M2.5 `626f98c` `3046042` | independent verification of the real remote on fresh clones | 11 sections, no integrity problem; 1 minor finding (README dropped on publication) fixed; 20-company live SEC cross-check: 81 filings, 0 missing |
| Close-out (this commit) | prepared schedules, kill-switch logic tested over every combination, 36-hour watchdog limit, operations runbook, cost review, M3 plan | 678 passed, 1 skipped |

**Final test result (on the close-out commit):** 678 passed, 1 skipped (a thread-race test that the git target covers with separate clones). GitHub CI (CPython 3.12.16) passed 662 with 5 skips that need local evidence or the local data branch.

**Integrity at closure.** Both evidence backups hold all 3,632 files (fingerprints re-checked); the 284 files the ledger needs are on the data branch (298 after the first publish); the M0 ledgers, the r1 universe and the seed ledger are unchanged; the production app files are unchanged since M2.2.

**Limitations that remain (all documented).**
1. Reconstructed history: the seed is one observation (2026-11-28/29); everything before it is placed in time by filing acceptance and is labelled RECONSTRUCTED; the universe is not survivorship-bias-free and not for backtesting.
2. Statement verification covers the newest 10-K of flagged companies; 147 of 1,413 annual rows (older years, 13 since FY2021) are empty with reason codes (`docs/M2_REVENUE_GAPS.md`).
3. One real publish run so far: takeover, concurrent writers and runner loss are proven by tests and a rehearsal, not by a fault on GitHub.
4. GitHub schedule timing is best-effort (an 11.6 h delay was observed) and scheduled workflows can be auto-disabled after 60 days of inactivity; two daily runs, a 36 h watchdog and a monthly look at the heartbeat cover this.
5. Settings that need sign-in (default workflow permission, the variable, the secret) cannot be read from outside; the successful runs show they work. `main` is not branch-protected.
6. Freshness limits (FP-1) are engineering defaults to review before M5; shares are as reported; the other annual metrics are first-match as reported.

**Needed from the owner to close M2.** Push the local `main` commits (README fix, schedules, docs) and, after the next publish, the data branch's local verification commit; decide when to switch the schedule on (`docs/M2_OPERATIONS.md` §2); approve or adjust the M3 decisions D1-D5 in `docs/M3_PLAN.md`.
