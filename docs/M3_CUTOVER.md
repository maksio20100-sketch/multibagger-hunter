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

1. **Separate branches.** Choosing a ledger chooses the branches; there is no flag that points an M3 run at the M2 branch.
2. **Scope guard.** Before anything is polled or written, the run reads the scope of the branch's newest checkpoint and refuses if it is not the chosen ledger's scope (M3 on the M2 branch, M2 on the M3 branch, a branch with no scope file).
3. **The bootstrapped M3 branch carries no M3 verified pointer.** Its only verified record is still the M2 one (record 1). The seed folders are marked by `data/UNVERIFIED_M3_SEED.md`, which the first successful M3 publish removes. `data/PUBLICATION.json` changes only when a gated run advances the pointer.
4. **Evidence before ledger.** The bootstrap verified the seed ledger deeply against all 316 evidence files locally, published the evidence first, verified every file at the branch by fingerprint, and only then wrote the checkpoint.
5. **Independent verification gate.** A run builds the annual and quarterly datasets once, runs `verification/m2_3_independent_annual_check.py` and `verification/m3_independent_quarterly_check.py` (standard library only, no project code) on those exact files, and only if both pass can the pointer move. A checker that fails, crashes, times out or prints nothing readable is a failure.
6. **Fast-forward-only pushes, fenced leases, kill switch**, all unchanged. The repository variable `PIPELINE_PUBLISH_ENABLED` (already `true`) still stops every publish, manual or scheduled, when it is anything but `true`.
7. **Dry runs write nothing** (their token is read-only; the push is not even attempted).

## 3. The exact publication sequence

Steps 1-4 are one-off set-up (about ten minutes). Nothing starts scheduling.

1. **Update the existing ruleset (one edit, no new ruleset).** GitHub → repository **Settings → Rules → Rulesets → "M2 Pipeline Protection"**. Under *Target branches*, the include list is today `refs/heads/data/m2-ledger-engineering-v1` and `refs/heads/status/**` (`status/**` already covers `status/m3-pipeline`). Click *Add target → Include by pattern* and add **`refs/heads/data/m3-ledger-engineering-v2`**. Leave the two rules (*Restrict deletions*, *Block force pushes*) and everything else as it is, and save. The desired final state is in `config/github_ruleset_pipeline_protection.json` for comparison (import it only if the ruleset were ever deleted).
2. **Push `main` with GitHub Desktop** (the cutover commits; section 6 lists them). Wait for the **CI** workflow to go green (it runs the whole test suite on Python 3.12).
3. **(Optional, recommended, as already planned in `docs/M2_OPERATIONS.md`) publish the one local commit on the M2 data branch** (`ebfc322`, the M2.5 checker and its recorded result): in GitHub Desktop switch to `data/m2-ledger-engineering-v1` and push. It is a plain fast-forward and changes no dataset. Do it only now, while no pipeline run is in progress. The M3 branch does not contain it and does not need it.
4. **Publish the M3 branch:** in GitHub Desktop switch the current branch to `data/m3-ledger-engineering-v2` and click **Publish branch**. One push; it already contains all evidence and the checkpoint.
5. **Dry run on GitHub.** Actions → **M2 pipeline** → *Run workflow*: branch `main`, **mode = dry-run**, **ledger = m3**. Expected: green; the run summary shows the annual and the quarterly dataset built, `independent check: no problems found (annual and quarterly)`, `gate passed: True`; the branches on GitHub do not move. **Stop here and tell me the result** (or just that it is green; I will verify it from the logs).
6. **First M3 publish.** Actions → **M2 pipeline** → *Run workflow*: **mode = publish**, **ledger = m3**. Expected: green; the M3 branch gets a verified record (`data/PUBLICATION.json` now lists the v2 folders, `UNVERIFIED_M3_SEED.md` is gone) and `status/m3-pipeline` appears with a heartbeat. Run it a second time to see the "nothing changed, nothing republished" case.
7. **Watchdog.** Actions → **M2 pipeline watchdog** → *Run workflow*, **ledger = m3**: expected "OK".
8. **Independent verification of the real M3 remote (me).** After step 6 I run, on fresh clones: `verification/m3_independent_remote_check.py` (the M2.5 remote check with the ledger folder set by `LEDGER_FOLDER=ledger_engineering_v2`) and the two dataset checkers. Report follows.

**Later, only when you approve**: (a) *switch the scheduled ledger*: create the repository variable `PIPELINE_LEDGER` = `m3` (Settings → Secrets and variables → Actions → Variables); (b) *activate schedules*: uncomment them as described in `docs/M2_OPERATIONS.md`. Until you do (a) a schedule runs `m2`; until you do (b) nothing is scheduled.

## 4. Rollback

| Situation | What to do | Effect |
|---|---|---|
| anything wrong before step 6 | nothing | M3 has only a bootstrapped seed; M2 is untouched and keeps working |
| M3 publish run is unhealthy or the checker fails | nothing: the verified pointer does not move and the previous verified dataset stays | the failure shows in the run and on `status/m3-pipeline` |
| after `PIPELINE_LEDGER=m3`: M3 misbehaves | set the variable to `m2` (or delete it) | scheduled runs are M2 runs again on the unchanged M2 branches; the M3 branch is left as it is, as history |
| emergency | set `PIPELINE_PUBLISH_ENABLED` to anything but `true` (or delete it) | no publish job starts, either ledger |
| consumers (data-only app) | none of them reads the M3 branch until you point it there | unaffected |

Nothing is ever rewritten or force-pushed, and the ruleset forbids deleting or force-pushing every pipeline branch.

## 5. Status tracking

* `status/m3-pipeline` has its own heartbeat and history (fields include `ledger: m3`); the watchdog workflow reads the branch of the chosen ledger.
* `data/PUBLICATION.json` on the M3 branch lists the verified version, the checkpoint, the ledger fingerprint and, for M3, `folders` (where each dataset is). `data/UNVERIFIED_M3_SEED.md` exists exactly while no M3 record is verified.
* Each dry or publish run writes a summary (datasets built, rows, checker notes, gate result) to the run page.

## 6. Preparation results

See the "Rehearsal" section at the end of this file (filled in with the measured results).

## 7. Revenue conflicts and unreliable inputs (for M4 and M5)

The quarterly dataset now publishes **`unreliable_inputs.csv`**: one row per quarterly or TTM row that is withheld because the figures it rests on contradict each other (`VALUE_WITHHELD_CONFLICT`), published as filed but contradicted by a cross-check (`VALUE_KEPT_CHECK_DISAGREES`, `VALUE_KEPT_STATEMENT_DISAGREES`), or a TTM whose window contains such a quarter (`VALUE_KEPT_WINDOW_CONFLICT`). Key: `cik`, `table`, `metric`, `period_end`. M4 screening and M5 scoring should exclude or down-weight these rows by key. The independent checker re-derives the list from the published rows (nothing missing, nothing extra) and a mutation test shows it fails if a row is removed or invented. Analysis of what the revenue conflicts mean for recent periods: `docs/M3_REVENUE_CONFLICTS.md`.
