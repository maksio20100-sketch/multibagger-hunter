# M0 experiments: results and what you need to do

Date: 2026-11-24. M0 answers four small questions *before* we build the scanner. Nothing here changes the live app
(`app.py` is untouched). Nothing has been committed, pushed, deployed or purchased.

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
| 1 | Can GitHub Actions fetch SEC data while following SEC fair-access rules? | **Script verified locally (6/6 requests OK, 3.3 requests/second). The real answer needs YOU to run the workflow: PENDING** |
| 2 | Can Streamlit reliably load a small dataset from our repository? | **Local tests PASSED. Streamlit Cloud test needs YOU to create a second app: PENDING** |
| 3 | Snapshot ledger on the five audited companies | **DONE locally**: 2 snapshots, 4,876 fact rows, idempotent, tamper detection tested. Needs a back-up decision (U3) |
| 4 | Scheduled-workflow limits | **Documented below.** Most cannot be verified without weeks of waiting |

Automated tests: **53 passed** (the original 27 plus 26 new). Security review: **clean** (details at the end).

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

### Steps for you (one at a time). Stop and tell me if anything differs from this description.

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

### Steps for you (after Experiment 1, Step 1 has put the files on GitHub)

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
2. **Ledger** (`data/ledger/`, small CSVs that can go in git): an append-only history of every fact version. Each row
   says when it was first and last seen. If a value changes it is marked `superseded`; if it vanishes, `removed`.
   Rows are never deleted. Filing records include the SEC's **acceptance timestamp** (the moment a filing became public),
   which the facts file does not contain and which point-in-time analysis needs.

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
cd /Users/maksl/multibagger-hunter
.venv/bin/python scripts/snapshot_ledger.py snapshot   # new snapshot (uses your local contact setting)
.venv/bin/python scripts/snapshot_ledger.py verify     # check everything is intact
.venv/bin/python scripts/build_m0_dataset.py           # rebuild the processed dataset from stored evidence
```

### Two things to know

- **The snapshots were taken with uncommitted code** (`code_dirty = true` in `snapshots.csv`). After you commit M0, take
  one more snapshot and rebuild the dataset so provenance points at committed code. This costs 16 downloads.
- **Back up `evidence/`** (1.6 MB). It is the only copy of the raw SEC bytes and it is deliberately not in git. Copy the
  folder to iCloud Drive or an external disk. Where to keep it long-term is open question U3.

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
| Local file paths (e.g. your home folder) in committable files | none |
| Secret-like strings | none (one fake placeholder in a test was renamed so scanners don't flag it) |
| `.streamlit/secrets.toml` | git-ignored; not in git; permissions owner-only |
| `evidence/`, `.sec_cache/`, `reports/`, `.venv/` | git-ignored |
| Request headers (which carry the contact) in the ledger | never recorded (tested); only a few response headers |
| Workflow: permissions | `contents: read` only; no write access |
| Workflow: secret use | exactly one reference, passed to one step as an environment variable; the script never prints it (tested) |
| Workflow: triggers | manual + weekly schedule only (no `pull_request` / `pull_request_target`, so forks cannot reach the secret) |
| Workflow: supply chain | both actions pinned to commit hashes read from the official repositories' release tags; **please glance at the two actions' release pages before your first run** |
| Repository is public | logs and summaries are public: the spike prints only URLs, status codes, sizes, timings |

## Files changed

New: `ledger.py`, `dataset_loader.py`, `experiments/m0_dataset_check.py`, `scripts/snapshot_ledger.py`,
`scripts/build_m0_dataset.py`, `scripts/m0_sec_spike.py`, `.github/workflows/m0-sec-spike.yml`,
`tests/test_ledger.py`, `tests/test_dataset_loader.py`, `tests/test_spike.py`, `data/ledger/*`,
`data/processed/*`, `docs/ARCHITECTURE.md`, `docs/M0_EXPERIMENTS.md`.
Modified: `sec_client.py` (added `fetch_bytes`, three URL constants; existing behavior unchanged), `.gitignore` (adds `evidence/`).
Untouched: `app.py`, `financials.py`, `requirements*.txt`, the original 27 tests.
