# M3 cloud cutover: the exact sequence, the safety design and the rollback

Plain-language guide. Nothing here has been done on GitHub yet: every step below that touches GitHub is **yours**, and each is a click or a push in GitHub Desktop. The code, the bootstrapped branch and the rehearsal results are ready (section 6).

## 1. What changes and what does not

| | M2 (stays exactly as it is) | M3 (new) |
|---|---|---|
| data branch | `data/m2-ledger-engineering-v1` (verified record 1, published) | `data/m3-ledger-engineering-v2` (bootstrapped locally, never pushed yet) |
| status branch | `status/m2-pipeline` | `status/m3-pipeline` (created by the first publish run) |
| scope | `m2-scope-1` | `m3-scope-1` (the M2 concepts plus 18 quarterly ones) |
| published datasets | `ledger_engineering_v1`, `annual_engineering_v1` | `ledger_engineering_v2`, `annual_engineering_v1`, `quarterly_engineering_v1` (with `unreliable_inputs.csv`) |
| gate before the verified pointer moves | freshness + statement verification (as before) | the same, plus quarterly freshness and **the independent checkers must pass on the exact dataset that is published** |

The two never share a branch, a lease, a checkpoint or a verified pointer. An M3 run can only write to the M3 branches and an M2 run only to the M2 ones (tested: the M2 branch and its status branch are byte-for-byte unchanged by every M3 bootstrap, dry run and publish run). The frozen M2 ledger folder `data/ledger_engineering_v1` is also kept, untouched, on the M3 branch.

Which ledger a run uses: a manual run takes the workflow input **ledger** (`m2` or `m3`, default `m2`); a *scheduled* run takes the repository variable **PIPELINE_LEDGER** (it does not exist yet, so a schedule would run `m2`). The pipeline script reads it from the environment and refuses unknown values.

## 2. Safety design (why this cannot damage the M2 publication)

1. **Separate branches, reserved names.** Choosing a ledger chooses the branches. The command-line overrides `--data-branch` / `--status-branch` (never used by the workflows) can NOT name another ledger's data or status branch, nor swap a data branch for a status branch: `ledger_modes.branch_problems` refuses before anything is cloned, polled or written, for `run`, `bootstrap` (even with `--force-new-checkpoint`), `bootstrap-local`, `restore-local` and `watchdog`. (Added 2026-12-04: the Codex review showed that the cut-over bootstrap, which deliberately accepts a checkpoint of another scope, could otherwise append an M3 checkpoint to the M2 branch.)
2. **Scope guard.** Before anything is polled or written, the run reads the scope of the branch's newest checkpoint and refuses if it is not the chosen ledger's scope (M3 on the M2 branch, M2 on the M3 branch, a branch with no scope file).
3. **The bootstrapped M3 branch carries no M3 verified pointer.** Its only verified record is still the M2 one (record 1). The seed folders are marked by `data/UNVERIFIED_M3_SEED.md`, which the first successful M3 publish removes. `data/PUBLICATION.json` changes only when a gated run advances the pointer.
   **How to tell (for people and for code):** a publication on this branch is a verified **M3** publication only if `data/PUBLICATION.json` contains `folders` with `"ledger": "ledger_engineering_v2"` **and** its `ledger_tree_sha256` is not the M2 tree `88393fe1d6ef...`. The inherited record (`verified_version` 1, checkpoint 2, no `folders`, M2 tree) fails both tests: it describes only the M2 annual dataset, never `ledger_engineering_v2/` or `quarterly_engineering_v1/`. Until the first M3 publish, the seed `quarterly_engineering_v1/` on the branch is also an older build without `unreliable_inputs.csv`; nothing may consume it. The pipeline itself never relies on that record: its scope guard reads the newest checkpoint (M3), and the first gated M3 run writes verified record 2.
4. **Evidence before ledger.** The bootstrap verified the seed ledger deeply against all 316 evidence files locally, published the evidence first, verified every file at the branch by fingerprint, and only then wrote the checkpoint.
5. **Independent verification gate.** A run builds the annual and quarterly datasets once, runs `verification/m2_3_independent_annual_check.py` and `verification/m3_independent_quarterly_check.py` (standard library only, no project code) on those exact files, and only if both pass can the pointer move. A checker that fails, crashes, times out or prints nothing readable is a failure.
6. **Fast-forward-only pushes, fenced leases, kill switch.** The repository variable `PIPELINE_PUBLISH_ENABLED` (already `true`) stops every publish, manual or scheduled, when it is anything but exactly `true`. GitHub's `==` in the job condition ignores case, so the publish job's first step re-checks the value case-sensitively (`TRUE` or `True` stop the job before anything is checked out). The watchdog reads only the status branch of the ledger it is asked about and rejects a heartbeat of the other ledger.
7. **Dry runs write nothing** (their token is read-only; the push is not even attempted).

## 3. The exact publication sequence

Steps 1-4 are one-off set-up (about ten minutes). Nothing starts scheduling.

1. **Update the existing ruleset (one edit, no new ruleset).** GitHub → repository **Settings → Rules → Rulesets → "M2 Pipeline Protection"**. Under *Target branches*, the include list is today `refs/heads/data/m2-ledger-engineering-v1` and `refs/heads/status/**` (`status/**` already covers `status/m3-pipeline`). Click *Add target → Include by pattern* and add **`refs/heads/data/m3-ledger-engineering-v2`**. Leave the two rules (*Restrict deletions*, *Block force pushes*) and everything else as it is, and save. The desired final state is in `config/github_ruleset_pipeline_protection.json` for comparison (import it only if the ruleset were ever deleted).
2. **Push `main` with GitHub Desktop.** This pushes **every local commit on `main`** (section 6 lists them), not only the cutover: the M2 close-out and M3 methodology commits that were never pushed come along. All were reviewed for publication (no secrets, evidence, credentials or new schedules). Wait for the **CI** workflow to go green (it runs the whole test suite on Python 3.12).
3. **(Optional, recommended, as already planned in `docs/M2_OPERATIONS.md`) publish the one local commit on the M2 data branch** (`ebfc322`, the M2.5 checker and its recorded result): in GitHub Desktop switch to `data/m2-ledger-engineering-v1` and push. It is a plain fast-forward and changes no dataset. Do it only now, while no pipeline run is in progress. The M3 branch does not contain it and does not need it.
4. **Publish the M3 branch:** in GitHub Desktop switch the current branch to `data/m3-ledger-engineering-v2` and click **Publish branch**. One push; it already contains all evidence and the checkpoint.
5. **Dry run on GitHub.** Actions → **M2 pipeline** → *Run workflow*: branch `main`, **mode = dry-run**, **ledger = m3**. Expected: green; the run summary shows the annual and the quarterly dataset built, `independent check: no problems found (annual and quarterly)`, `gate passed: True`; the branches on GitHub do not move. **Stop here and tell me the result** (or just that it is green; I will verify it from the logs).
6. **First M3 publish.** Actions → **M2 pipeline** → *Run workflow*: **mode = publish**, **ledger = m3**. Expected: green; the M3 branch gets a verified record (`data/PUBLICATION.json` now lists the v2 folders, `UNVERIFIED_M3_SEED.md` is gone) and `status/m3-pipeline` appears with a heartbeat. Run it a second time to see the "nothing changed, nothing republished" case.
7. **Watchdog.** Actions → **M2 pipeline watchdog** → *Run workflow*, **ledger = m3**: expected "OK".
8. **Independent verification of the real M3 remote (me).** After step 7 I run, on fresh clones of `data/m3-ledger-engineering-v2`, `status/m3-pipeline` and `main`, with the GitHub run list: `LEDGER_FOLDER=ledger_engineering_v2 python -I verification/m3_independent_remote_check.py <data> <status> <main> <github_runs.json>` and the two dataset checkers. The remote check requires an M3 verified record (`folders`, the canonical M3 scope, the complete quarterly inventory), binds every M3 heartbeat and the verified record to their GitHub run by id (runs are titled with their ledger), finds the publisher by run id (the second, no-change run of step 6 is not mistaken for it), and separates data-integrity problems from run-health warnings. The run list it needs has one entry per run ATTEMPT (a re-run keeps the run id and increments the attempt): `gh api repos/<owner>/<repo>/actions/runs/<id>/attempts/<n>` with its jobs (`.../attempts/<n>/jobs`): id, name, display_title, run_attempt, head_sha, head_branch, conclusion, created_at, jobs. A lease left held by a cancelled run, and a publisher without a FINISHED heartbeat, are warnings; a restore may restore an earlier restore (the chain is followed to the publishing run). It was run in the 2026-12-04 rehearsal (section 6). Report follows.

**Later, only when you approve**: (a) *switch the scheduled ledger*: create the repository variable `PIPELINE_LEDGER` = `m3` (Settings → Secrets and variables → Actions → Variables); (b) *activate schedules*: uncomment them as described in `docs/M2_OPERATIONS.md`. Until you do (a) a schedule runs `m2`; until you do (b) nothing is scheduled.

## 4. Rollback and recovery

| Situation | What to do | Effect |
|---|---|---|
| anything wrong before step 6 | nothing | M3 has only a bootstrapped seed; M2 is untouched and keeps working |
| M3 publish run is unhealthy or a checker fails | nothing: the verified pointer does not move and the previous verified dataset stays | the failure shows in the run and on `status/m3-pipeline` |
| a run failed AFTER its verified push (red job or stale heartbeat, new data visible) | run the remote check (step 8) on fresh clones | no problems (only a WARNING that the publisher has no FINISHED heartbeat): the publication is sound; the next healthy run refreshes the heartbeat. Problems: the recovery below |
| **a verified publication is wrong** (it passed the gates, but is bad) | **the recovery below** | the previous good version is put back, byte for byte, as a new verified record |
| after `PIPELINE_LEDGER=m3`: M3 misbehaves | set the variable to `m2` (or delete it) | scheduled runs are M2 runs again on the unchanged M2 branches; the M3 branch is left as it is, as history |
| emergency | set `PIPELINE_PUBLISH_ENABLED` to `false` (or delete it) | no publish job starts, either ledger; a run already in progress finishes |

**If the FIRST M3 publication (verified v2) is bad** (Codex review cycle 3): there is no earlier M3 version to restore. v1 on the M3 branch is the inherited M2 record, and `restore-local` refuses it on purpose. Containment instead:
1. `PIPELINE_PUBLISH_ENABLED` → `false` (as below).
2. **Nothing reads the M3 branch yet** (section 3 keeps every consumer on M2 until step 8 passes and you decide to switch). If you already switched a reader (for example the data app with `DATA_LEDGER=m3`), switch it back to the M2 branch with `DATA_LEDGER=m2`: the verified M2 publication is untouched.
3. Fix the cause, then publish a corrected M3 version through the normal gate (it becomes v3; v2 stays in history) and run the step 8 check before any reader moves to M3.

**Recovery from a bad verified publication** (added 2026-12-04; tested end to end, including the independent remote check of the restored branch and a restore of a restore):
1. **Stop new publications:** `PIPELINE_PUBLISH_ENABLED` → `false`. Otherwise the next run rebuilds the datasets from the newest ledger and publishes them again.
2. **Stop the active writer, if any:** Actions → the running *M2 pipeline* run → *Cancel workflow*. A cancelled run leaves its lease held; it expires within 3 hours. A restore refuses to start while a lease is still live, and takes an expired one over (after verifying the published state), so nothing races.
3. **Readers who cannot wait** can be pointed at the last good commit instead of the branch: `DATA_SOURCE=https://raw.githubusercontent.com/<owner>/<repo>/<commit of the good publication>` (the data app also needs `DATA_LEDGER=m3` for the M3 branch; it refuses a publication of the other ledger).
4. **Restore offline** (no network, no credentials; me on request, or you): fetch the branch in GitHub Desktop, switch to `main`, then
   `python scripts/pipeline_cloud.py restore-local --ledger m3 --to-version <good version> --reason "<why>"`.
   It appends verified record N+1 that points at the good version's checkpoint and puts `data/` back exactly as that version published it (every dataset fingerprint re-checked), in one fenced commit on the LOCAL branch. It refuses a version that is not earlier, not on the branch, or of another ledger (the M2 record the M3 branch inherited can never be restored as M3).
5. **Push the branch** with GitHub Desktop: a plain fast-forward. If it is rejected (something was written meanwhile), the local branch now has commits the remote does not: discard the local branch, check it out again from origin, and repeat from 4.
6. **Verify:** the remote check of step 8 recognises the restore record (same checkpoint and fingerprints as the version it restores, replacing the version immediately before it, a reason, the restore commit) and must report no problems; check that the M2 branches and their `PUBLICATION.json` did not move.
7. Fix the cause, then switch `PIPELINE_PUBLISH_ENABLED` back to `true`. Nothing is ever rewritten or force-pushed: the bad version stays in history, marked as replaced.

The ruleset forbids deleting or force-pushing every pipeline branch.

## 5. Status tracking

* `status/m3-pipeline` has its own heartbeat and history (fields include `ledger: m3`); the watchdog workflow reads the branch of the chosen ledger.
* `data/PUBLICATION.json` on the M3 branch lists the verified version, the checkpoint, the ledger fingerprint and, for M3, `folders` (where each dataset is). `data/UNVERIFIED_M3_SEED.md` exists exactly while no M3 record is verified.
* Each dry or publish run writes a summary (datasets built, rows, checker notes, gate result) to the run page.

## 6. Preparation results (2026-12-02)

* **Commits on `main` (local, 12 ahead of GitHub's `e0b8e4e` before this correction, nothing pushed):** M2 close-out and M3 methodology `626f98c` `3046042` `b153e82` `6324f6e` `8fe4179`; the M3 work `ffadb1e` `7aea4c8` `4bcb3de` `ece6a2e`; the cutover preparation `0ecd5bb`; the checker fix found by the rehearsal `33825b2`; the rehearsal documentation `a336656` (plus later documentation-only corrections).
* **Local M3 data branch** `data/m3-ledger-engineering-v2` = `731d590` (7 local commits on top of the remote M2 head `c31e3e4`: the offline seed `e9e7a27`, the first quarterly dataset `c6eedf0`, and the 5 bootstrap commits ending `731d590`; nothing pushed): checkpoint 3 (M3 ledger tree `7a0154b3...`), **316 evidence files referenced, all verified at the branch by fingerprint (298 were already there from M2, 18 new: the quarterly statement documents)**, no M3 verified pointer, `data/UNVERIFIED_M3_SEED.md` present. The seed ledger was verified deeply against all local evidence before anything was published.
* **Local M2 data branch** `data/m2-ledger-engineering-v1` = `ebfc322` (unchanged: one unpublished fast-forward commit on top of the remote `c31e3e4`).
* **Rehearsal** (a local bare repository standing in for GitHub, the real SEC, recorded in `verification/records/m3_cutover_rehearsal_2026-12-02.json`):
  1. The **first dry run failed its own gate** (nothing was published): the independent quarterly checker only read the seed's raw documents and could not find the values of a filing captured after the seed. The gate did exactly what it is for. The checker now reads every stored raw document up to the as-of moment (`33825b2`); a regression test reproduces the failure without the fix.
  2. **M3 dry run** (231 requests): 100 polled, 1 captured, gate passed, 100 companies CURRENT, annual 1,413 rows, quarterly 88,931 rows, TTM 49,770 rows, `unreliable_inputs.csv` 2,127 rows (393 revenue); both independent checkers found no problems; **no branch moved**.
  3. **M3 publish** (231 requests): verified version 2, checkpoint 4, 356 evidence files on the branch, `data/PUBLICATION.json` lists the v2 folders, the seed notice is gone, `status/m3-pipeline` created with its heartbeat.
  4. **Fresh clone of the M3 branch**: the annual and the quarterly checkers re-run on the published files: no problems. Watchdog: OK for both ledgers.
  5. **Rollback check**: an M2 dry run after the M3 publish (106 requests): gate passed.
  6. **The M2 data branch (`c31e3e4`) and the M2 status branch (`d193546`) were byte-identical before and after every step.**
* **Tests:** the full suite: **812 passed, 1 skipped (the expected skip), on Python 3.9 locally; GitHub CI runs it on 3.12**; the cutover itself has 25 tests, including the whole M2 -> M3 -> rollback sequence on a fake remote.
* **Not yet exercised on the real GitHub:** the actual workflow runs, the push through GitHub Desktop, `verification/m3_independent_remote_check.py` (it needs the GitHub run list), the ruleset edit.

## 7. Revenue conflicts and unreliable inputs (for M4 and M5)

The quarterly dataset now publishes **`unreliable_inputs.csv`**: one row per quarterly or TTM row that is withheld because the figures it rests on contradict each other (`VALUE_WITHHELD_CONFLICT`), published as filed but contradicted by a cross-check (`VALUE_KEPT_CHECK_DISAGREES`, `VALUE_KEPT_STATEMENT_DISAGREES`), or a TTM whose window contains such a quarter (`VALUE_KEPT_WINDOW_CONFLICT`). Key: `cik`, `table`, `metric`, `period_end`. M4 (extended fields) and M5 (the rule engine: gates, evidence tiers, ranking; `docs/ARCHITECTURE.md` §11) must exclude or down-weight these rows by key. The independent checker re-derives the list from the published rows (nothing missing, nothing extra) and a mutation test shows it fails if a row is removed or invented. Analysis of what the revenue conflicts mean for recent periods: `docs/M3_REVENUE_CONFLICTS.md`.
