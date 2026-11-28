# M0 experiments: results and what you need to do

Date: 2026-11-24 (updated after the two cloud runs). M0 answers four small questions *before* we build the scanner.
Nothing here changes the live app (`app.py` is untouched). Commit `8c20adb` is on GitHub. Changes made since then (including the
ledger v2 fix described below) are **uncommitted** and listed under "Files changed". Nothing has been purchased.

**Plain-language glossary**

- **GitHub Actions**: GitHub's free "robot" that can run a program on a schedule or when you press a button.
- **Workflow**: the instruction file for that robot (`.github/workflows/m0-sec-spike.yml`).
- **Secret**: a private setting (like your contact email) that GitHub stores for the robot and hides from logs.
- **Spike**: a tiny throw-away test that answers one question before we rely on the answer.
- **Fingerprint (SHA-256)**: a short code computed from a file's contents. Change one letter and the code changes,
  so a matching fingerprint proves a file is unaltered.

---

## Summary

| # | Question | Result now |
|---|---|---|
| 1 | Can GitHub Actions fetch SEC data while following SEC fair-access rules? | **PASSED** (run #1: 6/6 requests HTTP 200, 6.6 requests/second, 15 s). One manual run only; long-run reliability unknown |
| 2 | Can Streamlit reliably load a small dataset from our repository? | **PASSED on Streamlit Community Cloud** (50 rows, fingerprint matches, 1 disk read). Wake-from-sleep and data-only-push redeploy not yet tested |
| 3 | Snapshot ledger on the five audited companies | **DONE**: 3 snapshots migrated to the **v2 ledger** (churn fixed: no-change snapshot diff 1.71 MB -> 9.2 KB); dataset rebuild byte-identical; backup procedure tested; provenance flag corrected |
| 4 | Scheduled-workflow limits | **Documented below.** Most cannot be verified without weeks of waiting |

Automated tests: **123 passed** (the 55 existing plus 68 new for ledger v2, the migration and provenance). Security review: **clean** (details at the end).

---

## Experiment 1: GitHub Actions to SEC

### What was built

`scripts/m0_sec_spike.py` makes 6 polite requests (the ticker list, four filing lists, one company-facts file) using
the same `sec_client.py` the real pipeline will use: an identifying User-Agent, spaced-out requests, careful retries,
and an immediate stop (no hammering) on HTTP 403. `.github/workflows/m0-sec-spike.yml` runs it on GitHub's computers.

### What was verified locally (this proves the script and code, NOT GitHub's network)

- 6 of 6 requests succeeded; average 3.3 requests/second (SEC limit: 10).
- Failure handling tested offline: a 403 is reported as a failure, not a crash; an unexpected error is a failed probe.
- The report never contains your contact details (tested), because logs of a public repository are public.
- The workflow file parses correctly. It has read-only permissions, actions pinned to exact commits, the secret
  passed to one step only, no `pull_request` triggers, no write access.

### What cannot be verified until the workflow runs on GitHub

Whether the SEC accepts requests from GitHub's shared network addresses. The SEC says it may block IP addresses.
Third parties claim cloud ranges have been blocked before **(unverified)**. Our live app already reaches the SEC from
Streamlit Cloud, but GitHub's runners are a different network.

### Result: PASSED (run #1)

Reported by the owner and independently re-read from the public run page on 2026-11-24.

| Item | Observed |
|---|---|
| Workflow run | "M0 SEC access spike" #1, run ID 45480632498, manually triggered, on commit `8c20adb` |
| Status / duration | Success; 15 s in total (the job itself 7 s) |
| SEC requests | **6 of 6 returned HTTP 200** (ticker list, four filing lists, Vertiv company facts) |
| Average request rate | 6.6 per second (SEC limit: 10) |
| Runner | Python 3.12 on Linux (GitHub-hosted); run time 2026-11-24 20:25 UTC |
| User-Agent | sent; its value is shown nowhere in the log or the summary (re-checked on the public page) |

**What this proves:** a GitHub-hosted runner can reach both SEC hosts (`www.sec.gov` and `data.sec.gov`) using our client
and an identifying contact, at least once.

**What it does not prove:** that the SEC will keep accepting GitHub's shared network addresses. Each run may use a
different address, and this was a single run. The weekly scheduled run (Mondays 05:17 UTC) will add evidence.

**Pacing note:** 6.6 requests/second is essentially our own pacing ceiling (a minimum of 0.15 s between requests is
about 6.7/s) and about two-thirds of the SEC's limit, which counts *all machines together*. A future pipeline must use
one shared pacer and never run parallel downloaders. (Locally the same script averaged 3.3/s because responses were slower.)

### Steps that were followed (kept for reference)

**Step 1: put the M0 files on GitHub (you do this in GitHub Desktop; I never push).**

1. Open GitHub Desktop and select the `multibagger-hunter` repository.
2. In the left "Changes" list you should see the new and changed M0 files. **Check these are NOT in the list:**
   `.streamlit/secrets.toml`, anything in `evidence/`, `.venv/`, `.sec_cache/`, `reports/`. (They are ignored, so they
   should not appear. If any does, stop and tell me.)
3. Type a summary such as `Add M0 experiments, snapshot ledger and architecture docs`, click **Commit to main**,
   then **Push origin**.

**Step 2: create the secret on GitHub (private; hidden from logs).**

1. In your browser open the repository page on github.com.
2. Click the **Settings** tab, then in the left sidebar **Secrets and variables**, then **Actions**.
3. Click **New repository secret**.
4. Name: `SEC_USER_AGENT` (exactly, capital letters).
5. Secret: `MultibaggerHunter` then a space, then your contact email, for example
   `MultibaggerHunter your-contact@example.com`. Use the same contact you used locally.
6. Click **Add secret**. Do not paste this value anywhere else, including chats.

**Step 3: run the workflow once by hand.**

1. Click the **Actions** tab. (If GitHub shows a button to enable workflows, click it.)
2. In the left list click **M0 SEC access spike**.
3. Click the **Run workflow** drop-down on the right, keep branch `main`, click the green **Run workflow** button.
4. Wait about 30–60 seconds, refresh the page, and click the new run at the top of the list.

**Step 4: read the result.**

1. On the run page, scroll to the **Summary** section. It shows "M0 SEC access spike" with a table.
2. A green check with "Result: PASS: every request succeeded" is what we hope for. Copy the table and send it to me
   (it contains no secrets).
3. If it failed, do **not** run it again repeatedly. See the next section.

### If the SEC refuses (HTTP 403)

1. Wait at least 10–15 minutes before one retry. Repeated retries can extend a block.
2. Check that the secret value contains a real email address in the format above.
3. If it still fails, that is a legitimate finding: GitHub's network may be blocked. Fallbacks, all $0: run the pipeline
   on your own Mac on a schedule and commit the results yourself; or use a self-hosted runner on your Mac. We would decide
   together before building M2 around Actions.

---

## Experiment 2: Streamlit loading a committed dataset

### What was built

- `data/processed/annual_m0.csv` (50 rows, 12 KB: annual tables for the five companies) with
  `annual_m0.manifest.json` (its receipt: fingerprint, row count, inputs, code version). It is built **from the stored
  evidence**, and rebuilding gives a byte-identical file (tested).
- `dataset_loader.py` refuses a file that is missing, edited, truncated, wrongly formatted or inconsistent with its manifest.
- `experiments/m0_dataset_check.py`: a **separate test page** (the live app is untouched).

### Verified locally

| Check | Result |
|---|---|
| Page starts from a different folder than the repository | works (paths are built from the file's own location) |
| 20 page runs in a row | **1** disk read in total (the rest served from cache) |
| Full browser reload (new session) | disk reads stay at 1: the cache is shared between visitors |
| Edited file / truncated ("half-uploaded") file | clear error message, no crash |
| Missing file | clear error message, no crash |
| Fingerprint recomputed on the page equals the manifest | True |
| Real browser (Streamlit 1.50, Python 3.9) | renders correctly |

### What cannot be verified until it runs on Streamlit Community Cloud

That Cloud's checkout contains the data files at the expected path (Streamlit's docs are silent on reading committed
data at runtime), how it behaves after the app sleeps (12 hours without traffic), and what happens after a data-only push.

### Result: PASSED on Streamlit Community Cloud

Reported by the owner and independently re-checked by opening the public test app as a separate visitor on 2026-11-24.

| Item | Observed |
|---|---|
| Test app | a second app from the same repository (`multibagger-hunter-m0-test`), main file `experiments/m0_dataset_check.py` |
| Dataset | 50 rows, 5 companies, 11.7 KB |
| Integrity | recomputed SHA-256 equals the manifest: True (fingerprint starts `20adf48b9a8bab15`) |
| Page run time | 1 ms (served from cache) |
| Disk reads since the server started | **1**, unchanged after the owner's refreshes and after a separate visit: the cache is shared between visitors |

This also settles an open question: Streamlit Cloud *does* have the committed data files available at runtime.

**Not yet tested:**

- **Waking after sleep** (apps sleep after 12 hours without traffic). Open the test app tomorrow and confirm it loads.
- **A push that changes only data.** While planning this I found and fixed a flaw in the test page: its cache key covered
  only the CSV file, so a push changing only the manifest would not have appeared on a running server (a regression test
  now covers it; it fails on the old logic). Note the page fix itself is a code change, so pushing it refreshes the cache
  anyway. To test properly: push the fix first; later, take a new snapshot, rebuild the dataset, commit **only data
  files**, push, and check that the page shows the new build time and commit.

### Steps that were followed (kept for reference)

1. Go to share.streamlit.io and sign in.
2. Click **Create app** (or **New app**), choose **Deploy a public app from GitHub**.
3. Repository: your `multibagger-hunter` repository. Branch: `main`.
4. **Main file path:** `experiments/m0_dataset_check.py` (NOT `app.py`; that is your real app).
5. Open **Advanced settings** and leave everything empty (this page needs no secrets). Click **Deploy**.
6. When the page loads, check: a green "Dataset loaded and verified" box; Rows 50; Companies 5; "Recomputed
   fingerprint equals the manifest: True".
7. Reload the browser page 3–4 times. "Real disk reads since this server process started" should stay at 1.
8. Tell me what you see (a screenshot is fine). When finished you may delete this test app from your Streamlit
   workspace; your real app is a separate app and is not affected.

---

## Experiment 3: the snapshot ledger

### Design in plain language

Two kinds of preservation, because the SEC could change its history:

1. **Evidence**: the exact bytes the SEC sent, compressed, named by fingerprint, stored under `evidence/` on your Mac
   (not in git). If anyone alters a file, its fingerprint stops matching (`verify` detects this: tested).
2. **Ledger** (`data/ledger_v2/`, small CSVs that can go in git): an append-only record, split into three kinds of file
   (details in the next section and in ARCHITECTURE.md): immutable fact *versions*, an *events* log written only when something
   changed, and a *capture* log of what was observed in each snapshot. Rows are never deleted. Filing records include the
   SEC's **acceptance timestamp** (the moment a filing became public), which the facts file does not contain and which
   point-in-time analysis needs.

*(The results table below describes the original v0 ledger, which is kept frozen in `data/ledger/`; the same numbers hold in v2.)*

### Results on the five audited companies

| Item | Result |
|---|---|
| Snapshots taken | 2 (live SEC, 16 downloads each, a few seconds apart) |
| Fact rows / filing records | 4,876 / 471 |
| Snapshot 2 vs snapshot 1 | **0 added, 0 superseded, 0 removed**, all rows unchanged (correct, nothing changed in seconds) |
| Evidence stored | 32 downloads became **16 files, 1.6 MB** (identical content stored once) |
| `verify` | OK: 32 of 32 evidence fingerprints matched |
| Ledger file sizes | 84–245 KB per company facts file (below GitHub's 1 MB per-object recommendation) |
| Tests | change/removal/reappearance/tampering/missing-evidence/determinism: 15 tests |

### How to run it yourself

```bash
cd ~/multibagger-hunter
.venv/bin/python scripts/snapshot_ledger.py snapshot        # new snapshot (uses your local contact setting)
.venv/bin/python scripts/snapshot_ledger.py verify          # quick integrity check
.venv/bin/python scripts/snapshot_ledger.py verify --deep   # also rebuild every snapshot from the ledger and compare with the stored SEC files
.venv/bin/python scripts/build_m0_dataset.py                # rebuild the processed dataset from stored evidence
.venv/bin/python scripts/migrate_ledger_v2.py               # (done once) v0 -> v2 migration; refuses to overwrite anything
```

### Snapshot 3: taken from committed code

| Item | Result |
|---|---|
| Snapshot | `20261124T203328Z`, code commit `8c20adb`, **`dirty = false`** (the working tree was clean and equal to GitHub's `main`) |
| SEC changes since snapshot 1 (about 35 minutes) | none: 0 added, 0 superseded, 0 removed, no new filings |
| Evidence | 16 files, 1.6 MB (3 snapshots x 16 downloads = 48 records, still 16 files: identical content is stored once) |
| `verify` | **OK**: all 48 evidence records match their fingerprints; 4,876 fact rows and 471 filing rows consistent |
| Dataset rebuild | 50 rows, **byte-identical** to the dataset built earlier the same day under commit `1214cc8` (fingerprint `20adf48b9a8bab15`). The manifest changed only in its build stamp, commit and snapshot ids; the five input-evidence fingerprints are unchanged |
| Dataset integrity | the loader accepts it; fingerprint matches the manifest; every input listed in the manifest exists in the evidence and matches its fingerprint |

That the same evidence produced a byte-identical dataset under two different code commits is the reproducibility we wanted.

### Ledger v2: the churn fix (U13) and honest provenance (U14)

Two design issues were found in v0. At the owner's request both were **fixed now**, not postponed to M2.

**U13, what was wrong.** Each v0 row mixed three things: the fact, whether it is still observed, and when it was last seen.
The last of these changes in *every* snapshot, so a snapshot in which the SEC changed nothing still rewrote every row.

**What v2 does instead** (append-only files; "last seen" is derived, not stored):

| File | Holds | Written when |
|---|---|---|
| `facts/`, `filings/` | one immutable row per fact/filing *version* (with a content fingerprint `version_id`) | a new or amended fact appears |
| `events.csv` | `superseded`, `removed`, `restored`, `payload_changed` | something actually changes at the SEC |
| `captures.csv` | per company per snapshot: the exact evidence fingerprints read, and counts observed | every snapshot (a few lines) |
| `snapshots.csv`, `sources.csv` | snapshot metadata with provenance; fingerprint of every download | every snapshot (appended) |

**Measured git churn** for a snapshot in which the SEC changed nothing (same five companies, real SEC, 16 downloads):

| | v0 (before) | v2 (after) |
|---|---|---|
| Files touched | 12 | 3 (`captures.csv`, `snapshots.csv`, `sources.csv`) |
| Fact / filing / event files rewritten | 10 of 10 | **0** |
| Lines changed | 5,364 added + 5,347 removed = **10,711** | **22 added, 0 removed** |
| Git diff size | **1.71 MB** (1,789,151 bytes) | **9.2 KB** (9,462 bytes) |
| Reduction | | about **189x** smaller diff, **487x** fewer lines |

Projected to 100 companies (assuming cost grows in proportion to companies; not yet measured at that size):
v0 about 34 MB of diff per snapshot (about 12 GB a year if daily); v2 about 106 KB appended per snapshot (about 38 MB a year if
daily). The observation logs still grow with companies x snapshots (open item U16), but a real change now appears as a few lines.

**Migration details.** `scripts/migrate_ledger_v2.py` reads `data/ledger/` (never modified) and writes `data/ledger_v2/`:

- It builds into a temporary folder, runs every check, and only then moves the result into place with one rename. It refuses
  to overwrite an existing destination. If any check fails it removes its own temporary folder and leaves nothing behind.
- **44 checks passed**, including: every fact and filing record identical (accession numbers and SEC acceptance timestamps
  included); first-seen snapshot and descriptive fields preserved; each record's status (active/superseded/removed) preserved;
  each record's "last seen", now derived, equals what v0 stored; `sources.csv` (all evidence fingerprints) byte-identical;
  every snapshot row preserved; and a **deep check** that, for all 15 historical captures, the state rebuilt from v2 equals
  exactly what the stored SEC files contained at that moment (30 of 30 comparisons matched).
- **Independently re-checked** with a separate script that uses only plain CSV reading (no ledger code): 4,876 fact records
  and 471 filing records identical in v0 and v2.
- The v0 folder's fingerprint is identical before and after (12 files, `290d80e9428a...`).
- What the migration reconstructed: 15 capture rows and 0 events (all 5,347 records were still active; nothing had ever changed).
- **Not recoverable from v0** (stated in `data/ledger_v2/MIGRATION_REPORT.json`): the history of descriptive-field changes, and the
  history of facts that vanished and returned. The migration is built to **refuse** (and does, in a test) if the stored evidence
  ever contradicts the old record, instead of guessing.

**U14, what was wrong.** The old "code dirty" flag asked git whether *anything* in the project differed from the commit. Running
the pipeline itself changes files under `data/`, so the flag read "dirty" even when every line of code matched the commit.

**The fix** (`provenance.py`): changed paths are sorted into **source code** (Python files outside `tests/`, workflow files,
requirements and config files), **generated data** (`data/`, `evidence/`, `reports/`) and **other** (docs, tests, README). Only
source changes set `source_dirty`, and the changed source files are listed. Tested against real git, including the original
bug case: a pipeline run that changes only data files now reports `source_dirty=false, data_dirty=true`. The three migrated
snapshot rows keep the old flag in its own column (`code_dirty_legacy`); where it said "dirty" the new field says `unknown`,
because the old flag cannot be re-interpreted. The dataset manifest's `code_dirty` now means *source code only*.

**What is still limited:** the flag covers files, not installed library versions (U18); and the ledger logs still grow
linearly with how often each company is captured (U16).

**The old v0 folder, and its backup.** Before anything was removed, an exact copy of v0 *as the migration read it* (including the
uncommitted snapshot 3) was saved **outside the repository**, so it can never be committed by accident:
`~/multibagger-hunter-backups/ledger_v0_pre_migration_20261124/` (read-only; it holds the `ledger` copy, a `SHA256SUMS` file and
a `BACKUP_INFO.txt`). It was proven exact four ways: a byte-for-byte comparison with the live v0 folder; a tree fingerprint equal to the
one recorded before the migration (`290d80e9428a...`); agreement with the per-file fingerprints the migration recorded in
`LEDGER_FORMAT.json`; and `shasum -a 256 -c` reporting OK for all 12 files. Check it any time:

```bash
cd ~/multibagger-hunter-backups/ledger_v0_pre_migration_20261124/ledger && shasum -a 256 -c ../SHA256SUMS
```

Only then were v0's uncommitted working-tree changes set aside (`git checkout -- data/ledger`; 12 files, 5,364 lines added and 5,347
removed). `data/ledger/` in the repository therefore equals the committed version (snapshots 1 and 2). Nothing historical was lost:
snapshot 3's information is in v2 (verified), in the backup, and the raw evidence was not touched (its fingerprint is identical before
and after).

**v2 does not depend on v0 data.** Tested in scratch copies of the project with `data/ledger/` deleted, and again with it replaced by
garbage: in both, `verify --deep` passed, the dataset rebuilt byte-identical to the committed one, and all 123 tests passed.
(One *code* dependency remains: `ledger_v2.py` reuses the evidence-store and SEC-reading helper functions in `ledger.py`, so that
file must stay until those helpers move to a shared module; a small M2 task, not needed now.)

Note: `LEDGER_FORMAT.json` and `MIGRATION_REPORT.json` record the fingerprints of v0 *as it was when migrated* (with snapshot 3). They
match the **backup**, not the restored v0 files in the repository. That is expected.

### How to back up the raw evidence folder

**What it is and why it matters.** `evidence/` (16 files, 1.6 MB) holds the exact bytes the SEC sent us. It is the only
copy: git ignores it. The committed ledger (`data/ledger/sources.csv`) records the fingerprint every file *should* have,
so a backup can be checked against it.

**Why this is easy to protect.** Every file is named after its own fingerprint and never changes after it is created.
So a backup is simply "keep a copy of every file". There are no versions to manage. New snapshots only ever *add* files.

**Do this (a few minutes, then a few seconds after each new snapshot):**

1. Pick **two places that are not only on your Mac's internal disk**: an external drive, and a cloud-synced folder such as
   iCloud Drive. Keep both: a synced folder can propagate a deletion, so it should not be your only copy.
2. Copy the folder. Replace `YOUR_DRIVE` with your drive's name:

   ```bash
   cd ~/multibagger-hunter
   rsync -a evidence/ "/Volumes/YOUR_DRIVE/multibagger-evidence/"
   rsync -a evidence/ ~/Library/Mobile\ Documents/com~apple~CloudDocs/multibagger-evidence/
   ```

   `rsync -a` copies everything faithfully and later runs copy only new files. **Never add `--delete`**: it would remove
   backup files if a source file ever vanished.
3. **Check each copy.** This compares every file with the fingerprints in the ledger, so it catches both damaged and
   *missing* files. It should end with `OK`:

   ```bash
   .venv/bin/python scripts/snapshot_ledger.py verify --evidence-dir "/Volumes/YOUR_DRIVE/multibagger-evidence" --strict
   ```

   (The count shows 48 because three snapshots refer to the same 16 files.)
4. **Restoring:** copy a backup back with `rsync -a "/Volumes/YOUR_DRIVE/multibagger-evidence/" evidence/`, then run
   `.venv/bin/python scripts/snapshot_ledger.py verify`. If a file is damaged, copy again from your other backup.
5. Repeat step 2 and 3 after each new snapshot.

**Tested on temporary copies:** a good copy passes; one flipped byte is reported as damaged; one deleted file is reported
as missing with `--strict` (and, without `--strict`, is *not* flagged, which is why the flag matters); re-copying from the
original repairs both.

**Do not:** rename or edit files inside `evidence/`; zip it into one file and keep overwriting that file; or commit it to
GitHub yet (where to archive it long-term is still open question U3, and git history cannot be undone). If you use Time
Machine, your project folder is already included, which is a useful extra but should not be your only copy.

---

## Experiment 4: scheduled-workflow limitations

| Limitation | What GitHub's docs say (read 2026-11-24) | Verifiable now? | How we will find out |
|---|---|---|---|
| Free for public repos | Standard runners are free in public repositories; jobs may run up to 6 hours | Yes (docs); usage visible on first run | Watch the run time of the spike |
| Minimum schedule interval | Every 5 minutes at most | Yes (docs) | n/a |
| Delayed or dropped runs | Scheduled runs "can be delayed", especially at the start of an hour; "some queued jobs may be dropped" under high load | **No.** Needs many scheduled runs | The workflow runs Mondays at 05:17 UTC (an odd minute on purpose). Keep a note of any Monday with no run |
| Auto-disable | In a public repo, scheduled workflows are **disabled after 60 days with no repository activity**; "activity" is not defined | **No.** Earliest evidence is about 60 days away | If runs stop appearing, check the Actions tab for a "disabled" banner. Re-enable with the Enable workflow button |
| Do the workflow's own commits count as activity? | Not stated. Commits made with the workflow's built-in token are documented not to trigger other workflows | **No** | Would need a pipeline that commits (M2) and a 60-day wait. Fallback: an occasional manual commit, or re-enabling by hand |
| Runs only on the default branch | Yes: scheduled workflows run the latest commit on the default branch | Yes (docs) | n/a |
| Forks | Scheduled workflows are disabled by default in forks | Yes (docs) | n/a |
| Artifact/log retention on public repos | Not found on the pages read | **No** | Do not rely on artifacts for evidence retention |
| Streamlit Cloud limits | Resource figures date from February 2024 and "may change at any time without notice"; sleep after 12 hours | Partly: Experiment 2 tests loading | Observe over time |

Summary: right now we can verify "does it work at all from GitHub's network" (Experiment 1) and "does the dataset load"
(Experiment 2). We cannot verify long-run schedule reliability or the 60-day rule; the weekly run is there to collect that evidence.

---

## Security review

| Check | Result |
|---|---|
| Real email addresses in anything that would be committed (35 files scanned) | none |
| Local file paths (e.g. your home folder) in committable files | **one found after the first scan:** the docs were written after the scan and an example command in commit `8c20adb` contains the local account name. Now replaced by `~/multibagger-hunter` in the working copy; the pushed copy still has it (low sensitivity: a local username, not a contact or login). Scans now cover the docs too |
| Secret-like strings | none (one fake placeholder in a test was renamed so scanners don't flag it) |
| `.streamlit/secrets.toml` | git-ignored; not in git; permissions owner-only |
| `evidence/`, `.sec_cache/`, `reports/`, `.venv/` | git-ignored |
| Request headers (which carry the contact) in the ledger | never recorded (tested); only a few response headers |
| Workflow: permissions | `contents: read` only; no write access |
| Workflow: secret use | exactly one reference, passed to one step as an environment variable; the script never prints it (tested) |
| Workflow: triggers | manual + weekly schedule only (no `pull_request` / `pull_request_target`, so forks cannot reach the secret) |
| Workflow: supply chain | both actions pinned to commit hashes read from the official repositories' release tags; **please glance at the two actions' release pages before your first run** |
| Repository is public | logs and summaries are public: the spike prints only URLs, status codes, sizes, timings |
| Public pages re-read after the cloud runs (GitHub run summary, Streamlit test app) | no contact details visible on either |

## Files changed

**Committed in `8c20adb`** (already on GitHub): `ledger.py`, `dataset_loader.py`, `experiments/m0_dataset_check.py`,
`scripts/snapshot_ledger.py`, `scripts/build_m0_dataset.py`, `scripts/m0_sec_spike.py`,
`.github/workflows/m0-sec-spike.yml`, three test files, `data/ledger/*`, `data/processed/*`, both docs,
`sec_client.py` (added `fetch_bytes` and URL constants), `.gitignore` (adds `evidence/`).

**Uncommitted since then:**

| File | Change |
|---|---|
| `ledger_v2.py` | new: ledger v2 (immutable versions, events, capture log, replay, verify incl. deep check) |
| `ledger_migration.py`, `scripts/migrate_ledger_v2.py` | new: verified, non-destructive v0 -> v2 migration |
| `provenance.py` | new: source-code vs generated-data provenance flag |
| `data/ledger_v2/` | new: the migrated ledger (3 snapshots) + `MIGRATION_REPORT.json` + `LEDGER_FORMAT.json` |
| `scripts/snapshot_ledger.py` | now writes v2; `verify` has `--deep`, `--strict`, `--evidence-dir`; `snapshot` has `--ledger-dir`, `--evidence-dir` |
| `scripts/build_m0_dataset.py` | reads the v2 ledger; manifest uses the corrected provenance (`code_dirty` = source code only, plus `source_dirty_paths`, `data_dirty`) |
| `data/processed/annual_m0.manifest.json` | rebuilt (the CSV is byte-identical to the committed one) |
| `experiments/m0_dataset_check.py` | cache key now includes the manifest; wording of the provenance line |
| `tests/test_ledger_v2.py`, `test_ledger_migration.py`, `test_provenance.py`, `test_dataset_page.py`, `fake_sec.py` | new: 68 tests (+ shared fake SEC) |
| `data/ledger/*` | restored to the committed version (snapshots 1-2) after an exact, verified backup; no pending changes |
| `docs/ARCHITECTURE.md`, `docs/M0_EXPERIMENTS.md` | updated |

Untouched: `app.py`, `financials.py`, `sec_client.py`, `ledger.py`, `dataset_loader.py`, `requirements*.txt`, the workflow, and all 55 earlier tests.
