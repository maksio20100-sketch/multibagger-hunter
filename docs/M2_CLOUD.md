# M2.4: the cloud pipeline (GitHub Actions + the data branch)

Status: **implemented and tested locally against a bare git repository standing in for GitHub; nothing has been pushed, no workflow has run on GitHub, and no
schedule is active.** This page explains what exists, what protects the data, and the exact manual steps to test it on GitHub.

## The idea in plain words

A GitHub runner is a fresh computer that disappears after every run. So everything that must survive lives on **a git branch**, and each run (1) restores
what it needs from the branch, (2) asks the SEC what changed, (3) collects only what is new, (4) checks the result against strict gates, and (5) publishes
to the branch in small, checked steps. If a run dies at any moment, the next run (on a completely new machine) picks up from the last published step.

| Piece | File | What it does |
|---|---|---|
| Git publish target | `git_target.py` | Same rules as the local-folder target (leases, fencing, evidence-before-ledger, checkpoints), but the state lives on the data branch. The atomic "compare-and-swap" is a **fast-forward-only push**: if anybody committed in between, the push is rejected. Never a force-push. |
| Status heartbeats | `status_branch.py` | A separate branch `status/m2-pipeline` holds `heartbeat.json` + a capped `history.jsonl`. The data branch stays quiet. A failed heartbeat never fails a run. |
| Engine additions | `pipeline_engine.py` | Statement verification of newly flagged reports, freshness gate, verified dataset publication, source-version check. |
| Entry point | `scripts/pipeline_cloud.py` | `bootstrap` (once), `run --mode dry-run|publish`, `watchdog`. |
| Workflows | `.github/workflows/ci.yml`, `pipeline.yml`, `pipeline-watchdog.yml` | CI on Python 3.12; the pipeline (manual, dry-run by default); the watchdog. |
| Pinned dependencies | `requirements-pipeline.txt` (exact versions **with SHA-256 hashes**), `requirements-ci.txt` | Installed with `--require-hashes`: a replaced package is refused. |
| Data-only viewer | `data_app/` | A separate, read-only Streamlit app for the published dataset. `app.py` is untouched. |

## What is on the data branch (`data/m2-ledger-engineering-v1`)

```
pipeline/lease/NNNNNN.json          write-once lease versions (who may write, until when)
pipeline/evidence/blobs/<sha>.gz    every raw SEC document the ledger refers to, named by its SHA-256 (git de-duplicates)
pipeline/trees/<sha>/               ledger + state copies named by checkpoints (HEAD keeps the latest checkpoint and the verified one; history keeps the rest)
pipeline/checkpoints/, verified/    write-once records (LATEST_VERIFIED is the highest verified/ record)
data/ledger_engineering_v1/         the VERIFIED ledger  \  replaced only inside the SAME commit that moves LATEST_VERIFIED,
data/annual_engineering_v1/         the VERIFIED dataset /  so they are visible if and only if verified
data/PUBLICATION.json
```
Raw evidence and credentials are never on `main` (`evidence/` and `.streamlit/secrets.toml` are git-ignored; the workflow keeps no token in the checkout).

## The order of every run, and why each step is safe

1. **Source version check** (before anything else): the run must be on exactly the commit the workflow passes (`--expect-commit "$GITHUB_SHA"`); a publish also
   needs an unmodified source tree. Otherwise it stops without taking a lease.
2. **Preflight**: the branch must have a checkpoint (bootstrapped) and everything published must verify, including every evidence file's SHA-256.
3. **Lease**: a new lease version is committed and pushed. Only one writer can win; an expired lease is taken over automatically, but only after the branch verifies clean.
4. **Restore** (a new runner has nothing): ledger, state and evidence come from the latest checkpoint; fingerprints are re-checked.
5. **Collect**: poll each company's filing list; capture facts only when something changed; pending-facts retries on days 1, 2, 3, 7; settle recheck after 7 days; monthly reconciliation (5 companies per run).
6. **Statement verification** (new): for each company whose revenue the facts cannot settle (freshness policy FP-1), the newest 10-K's income statement is read: at most two
   requests per filing, inside the same request budget, evidence kept. A failed download is NOT recorded as an answer, so the next run asks again.
7. **Publish, in this order** (each step is its own fast-forward-only push, and each re-checks the CURRENT lease version first):
   evidence (in batches, then re-read from the branch) → checkpoint (refused unless every evidence file it names is already on the branch) → *only if the gate passes*:
   the verified dataset **and** the LATEST_VERIFIED pointer in one commit.
8. **Gate**: every company FRESH or explicitly quarantined by a documented, unexpired policy; the ledger verifies deeply; freshness policy satisfied; run outcome clean.
   If it fails, the previous verified dataset and pointer are exactly as they were.
9. **Heartbeat** on the status branch, then the lease is released.

**Why an expired writer can never publish:** the branch head is the lock. A writer that paused and wakes up after a takeover has a stale head; its push is rejected
(`LeaseLost`), and if it re-fetches first, the current-lease check refuses it. Both paths are tested.

## Reconstructed versus observed (nothing is back-dated)

* Facts first seen at the seed snapshot are RECONSTRUCTED (placed in time by filing acceptance). Facts first seen by a later run are OBSERVED.
* A statement verification keeps its **true retrieval time** (`revenue_evidence_retrieved_utc`, `retrieved_utc` in `statement_checks.csv`). A statement read long after its filing
  (the seven seed-era ones) stays RECONSTRUCTED; only a statement read after the pipeline itself saw the filing arrive is OBSERVED.
* On the `acceptance` as-of basis a value is knowable from the filing's acceptance time (that is what the filing said); on the `observed` basis it is visible only from the moment we retrieved it.

## Workflow safety (all checked by `tests/test_workflows.py`)

* `pipeline.yml` is **manual only**; the `schedule:` block is commented out. Its default mode is `dry-run`.
* `dry-run` job: `permissions: contents: read` (the server itself refuses writes) and the pipeline opens the branch read-only: its commits stay in a throw-away clone.
* `publish` job: `permissions: contents: write` and nothing else; it runs only if started by hand with mode `publish`, on `main`, **and** the repository variable `PIPELINE_PUBLISH_ENABLED` is exactly `true`.
* Top-level `permissions: {}`; every action pinned to a full commit SHA; checkouts keep no token; no `pull_request_target`; no `${{ }}` expression inside shell scripts;
  the only secret is `SEC_USER_AGENT`, passed as an environment variable to the one step that needs it; the git token is the workflow's own short-lived `GITHUB_TOKEN`
  handed to git through its environment for single commands (never in a file, URL or log).
* One run at a time (`concurrency`, never cancelled mid-publish) and, independently, the lease on the branch.
* Python 3.12 and hash-pinned dependencies in every job.

## GitHub status (checked 2026-12-01)

* `main` is on GitHub at `c7c1313` (the first M2.4 commit and the two fixes are all included). Local `main` equals `origin/main`.
* **CI passed** (run #1 on `c7c1313`): CPython **3.12.16**, hash-verified install, **662 passed, 5 skipped**, 4 m 8 s. The 5 skips are all expected and all need things that are deliberately NOT on GitHub:
  the real evidence store (2 tests: ledger seed, shadow replay), the local data branch (2 tests: real-ledger annual check, real statement pages), and 1 thread race test that the git target covers with separate clones.
  Locally the same suite gives 666 passed, 1 skipped (the 4 extra pass because the evidence and data branch exist on the Mac). This is the first proof that the suite passes on Python 3.12.
* The **data branch is NOT on GitHub** (`data/m2-ledger-engineering-v1` exists only locally), the **status branch does not exist**, and no pipeline run has happened on GitHub. The seed has been bootstrapped LOCALLY (see the manual steps).
* The weekly M0 spike workflow has now run on its schedule once and succeeded, but GitHub started it **about 11.6 hours late** (scheduled 05:17 UTC Monday, started 16:53 UTC). Daily runs can therefore be late; the watchdog limit is now 36 hours with two runs a day (see docs/M2_OPERATIONS.md).

## Manual steps to test on GitHub (in this order; DONE marks what has been done)

Why the bootstrap is now local: this Mac has no GitHub login that the command line can use (GitHub Desktop keeps its own), so nothing here asks for a token. The seed checkpoint and ALL the
evidence it needs were committed onto the LOCAL data branch with `scripts/pipeline_cloud.py bootstrap-local` (no network, no credentials; verified; never a verified pointer). Publishing that branch is
ONE atomic push: GitHub never sees the branch without its evidence, and the branch carries no `verified/` record and no `PUBLICATION.json`, so nothing can appear as a verified dataset.

1. **DONE** - `main` was pushed and **CI** ran on Python 3.12.16 and is green (662 passed, 5 skipped).
2. **DONE** - the offline bootstrap: local data branch at `628571b` holds checkpoint 1 and the 284 evidence files (all fingerprints re-checked), no verified pointer.
3. **Push `main` again with GitHub Desktop** (it has later local commits: the git-login fix and `bootstrap-local`). Current Branch = `main` → Push origin. CI runs again by itself.
4. **Publish the data branch with GitHub Desktop**: Current Branch → choose `data/m2-ledger-engineering-v1` → **Publish branch**. Before you click, open the *Changes* tab: it must show **0 changed files**
   (the branch has its own `.gitignore`, so your raw evidence, `.streamlit/secrets.toml`, `.sec_cache/` and `reports/` stay hidden). If it lists anything, stop and tell me. Afterwards switch back to `main`
   (Current Branch → `main`): switching branches swaps the files in the folder, and your ignored/untracked local files stay as they are.
5. **SEC_USER_AGENT: nothing to do.** The M0 spike already uses it and its scheduled run succeeded on 2026-11-30 (the spike stops with an error if the secret is missing or has no contact e-mail). The pipeline workflows read the same secret name.
6. **Settings → Actions → General → Workflow permissions**: choose "Read repository contents and packages permissions". The jobs ask for what they need.
7. **Protect the data and status branches** (Settings → Rules → New branch ruleset; target patterns `data/m2-ledger-engineering-v1` and `status/**`): block force pushes and deletions; do NOT require pull requests (the pipeline pushes directly).
   Do this right after step 4. (The status branch does not exist yet; the pattern covers it when the first publish run creates it.)
8. **Dry run**: Actions → "M2 pipeline" → Run workflow → mode `dry-run`. It polls the SEC (about 105 requests), runs every gate, writes nothing. Read the job summary: outcome, gate, requests.
9. **Only if the dry run is clean**: Settings → Secrets and variables → Actions → Variables → New repository variable `PIPELINE_PUBLISH_ENABLED` = `true`; run the workflow once by hand with mode `publish`.
   Check: the data branch has a new `pipeline/verified/` record and updated `data/annual_engineering_v1/` and `data/PUBLICATION.json`; the status branch has `heartbeat.json`.
10. **Production schedule (later, your decision)**: uncomment the `schedule:` block in `pipeline.yml` (and in `pipeline-watchdog.yml`) and push. Until then nothing runs by itself.
11. **Data-only viewer test**: locally, `DATA_SOURCE=<a checkout of the data branch> .venv/bin/streamlit run data_app/streamlit_app.py`. On Streamlit Community Cloud create a NEW app (repository, branch `main`, main file
    `data_app/streamlit_app.py`) and add the secret `DATA_SOURCE = "https://raw.githubusercontent.com/<owner>/<repo>/data/m2-ledger-engineering-v1"`. The production app is not modified.
    Before step 9 the viewer shows the dataset with a red "NOT A VERIFIED PUBLICATION" banner (there is no `PUBLICATION.json` yet).

## If something goes wrong

| Symptom | Meaning | What to do |
|---|---|---|
| Preflight failed: "no checkpoint yet" | bootstrap not done | step 6 |
| Preflight failed: evidence or tree fails its fingerprint | the branch is damaged | stop; do not run; restore the branch from your local data branch / evidence backups and investigate |
| `STOPPED: this run is on source version X but must run Y` | the workflow ran a different commit than expected | normally impossible; check the run's commit |
| Run unhealthy (red) but "gate" lists a company | that company needs attention (stale revenue, failed poll, unverifiable statement) | read the job summary; a documented quarantine entry (with rationale and review date) is the only way to accept it |
| Watchdog red | no successful run in 36 hours | open the last pipeline run |
| `LEASE_LOST` | another writer (or a person's commit) moved the branch | nothing was lost; the next run continues; look at who committed |

## Rehearsal results (2026-11-30; a local bare repository stood in for GitHub; the real SEC and the real evidence were used)

Source: clean `main` at `73bbba7` (the workflow's `--expect-commit` check passed). Each run started from empty folders, as a GitHub runner does.

| Step | Result |
|---|---|
| bootstrap | 284 evidence files published and re-read from the branch (all fingerprints correct), seed checkpoint 1, no SEC requests, about 12 s |
| dry-run | restored from the checkpoint, polled 100 companies (105 requests, 63 s), freshness + statement gates on, 0 new statements needed, **gate passed; the remote did not change at all** (no commit, no new branch, no heartbeat) |
| publish | same polling, gate passed, evidence + checkpoint + verified record + `data/annual_engineering_v1` (1,413 rows, no issues) published; heartbeat written on the new status branch |
| second publish | NO_CHANGE; ledger records only the monthly-reconciliation reads, so the verified pointer moved again (it moves whenever the ledger tree changes: during the first ~20 days every run reads 5 companies for reconciliation) |
| watchdog | OK (0.0 hours since the last success) |
| independent checks on what the BRANCH holds | annual checker: 1,411 rows recomputed from raw facts, the 2 statement-only rows confirmed, no problems; pipeline checker: leases consecutive, every record written by its lease holder, latest and verified trees and all evidence intact, no problems |

**A bug the rehearsal found (fixed, with a regression test verified to fail without the fix).** The data branch inherited `main`'s `.gitignore`, which ignores `evidence/`. `git add -A`
silently skipped every evidence file, while the leftover ignored files in the working folder made the local checks pass. Now commits use `git add -A -f`, sync removes ignored files too, and
`verify_remote_evidence` reads each file from git's objects as the REMOTE has it. The branch was also made data-only (its inherited source tree removed from the head; it stays in history).

## M2.5: independent verification of the real remote (2026-12-01, after the first GitHub publication)

Done on FRESH clones of the data, status and main branches made straight from GitHub (no local leftovers), plus the GitHub API's record of the runs. Remote state checked:
data branch `c31e3e4`, status branch `d193546`, main `e0b8e4e`. Runs: M2 pipeline #1 dry-run, #2 dry-run, #3 publish (all success; #2 and #3 were serialised by the concurrency group), watchdog #1 success.

| What | Result |
|---|---|
| history of the data branch | 37 commits in one straight line, no merges, every pre-publication commit still present (nothing rewritten), the pipeline's 10 commits all by the pipeline identity |
| leases | 5 versions (bootstrap acquire/release; publish run acquire, renew, release), consecutive, each added by a commit naming its holder, no overlap, last one released |
| evidence | 298 files (284 bootstrap + 14 changed filing lists polled by run #3), every one re-hashes to its own SHA-256; re-read from the remote's own git objects by the project code too; all named by the checkpoint |
| checkpoints and trees | 2 checkpoints; the latest and the verified checkpoint's trees present, every file matches its recorded size and SHA-256; tree fingerprints recompute; the ledger restored from the checkpoint matches its fingerprint |
| verified pointer | one record, written by the holder of lease 4 for run `publish-20261201T152429Z`, pointing at checkpoint 2; the PUBLISHED ledger (409 files) is byte-identical to the verified tree; `PUBLICATION.json`, the record and the manifest agree |
| dataset | manifest hashes correct; ledger fingerprint recomputed independently; policy fingerprint equals the policy file at the source commit; built from a clean source tree; **rebuilt from the published ledger with the source at `e0b8e4e` it is byte-identical** (annual, quality, issues); 1,413 rows recomputed from raw company facts, the 2 statement-only rows confirmed, no issues |
| transaction history | 101 journal transactions, all committed, none open; the checkpoint record agrees; the project's history verification agrees |
| status branch | 3 commits, linear, pipeline identity; heartbeat and history agree with the verified record and the GitHub job window (run id, source commit, `NO_CHANGE_OK`, 100 polled, 0 failures, 105 requests, gate passed, verified version 1); only allow-listed fields |
| watchdog | success on GitHub after the last heartbeat; recomputed verdict OK (about 7 minutes since the last success against a 30-hour limit) |
| source commit | GitHub ran `e0b8e4e` on `main` for the publish run; the verified record, manifest and heartbeat all name it; it is in main's history |
| secrets | 922 published text files scanned: no credential-like text, no e-mail address |
| live SEC cross-check | 20 companies (the 14 whose filing list changed since the seed + 6 random): 81 periodic filings since 2026-01-01 at the SEC, **0 missing** from the published ledger |
| branch protection | the data and status branches report `protected: true` (ruleset "M2 Pipeline Protection" active); `main` is not protected |
| checker strength | the checker catches 11 of 11 deliberate corruptions of copies (a flipped evidence byte, an edited ledger file, an edited dataset, a wrong publication record, an unreleased lease, a damaged tree file, a wrong verified fingerprint, a planted credential, a planted e-mail address, a wrong heartbeat commit, an extra heartbeat field) |

**Findings and what was done.**
1. *The published dataset folder has no README* (genuine, minor): the pipeline replaces `data/annual_engineering_v1` as a whole, which dropped the README that had been committed beside it. The manifest still carries every disclaimer. Fixed in code
   (`annual_dataset.build_dataset` now writes a static README into every build; regression test), commit `626f98c` on `main`; it reaches the remote with the next push of `main` and the next publication. Nothing on the remote was edited by hand.
2. *`LEDGER_CHECKPOINT.json` is not in the published ledger* (by design, not a defect): it is a derived summary that the pipeline regenerates and does not fingerprint; the seed publication had it, the verified publication does not. The checkpoint record carries the committed-transaction count instead.
3. The status branch's first commit says "Start the data branch" (cosmetic; the code now says "Start the status/m2-pipeline branch"; history is not rewritten).

**Remaining limitations (M2.5).** The remote cannot be checked for settings that need sign-in: the default workflow permission, the repository variable, the secret (the successful runs show they work). `main` is unprotected. One publish run so far, so lease takeover, concurrent-writer and runner-loss recovery were proven by tests and the rehearsal, not by a real fault on GitHub. Python 3.12 is proven by CI (CPython 3.12.16).

## Known limitations (tracked)

* Python 3.12 is proven only once CI has run on GitHub (not available on this Mac; the suite passes on 3.9 here).
* The git target keeps whole ledger copies only for two checkpoints at HEAD; the branch grows with evidence (about 130 MB now) and history. If it approaches GitHub's size guidance, evidence can move to its own branch without changing the format.
* A GitHub outage mid-run leaves a lease that expires after 3 hours; the next run takes over only after verification.
* Statement verification covers the newest 10-K of flagged companies; older gap years are documented in `docs/M2_REVENUE_GAPS.md`.
* The status-branch heartbeat proves the pipeline ran, not that the data is right; the gate does that.
