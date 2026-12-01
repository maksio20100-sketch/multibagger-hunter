# M2 operations: schedules, the kill switch, emergency stop, costs

Status (2026-12-02): **nothing is scheduled.** The pipeline runs only when started by hand. A schedule is *prepared* (commented out) in `.github/workflows/pipeline.yml` and
`pipeline-watchdog.yml`. Turning it on, or off, is your decision and takes one edit.

## 1. What the prepared schedule does

| | Pipeline | Watchdog |
|---|---|---|
| when (UTC) | **06:41 and 18:41 every day** | 09:23 every day |
| what runs | the publish job (fenced writes, every gate) | reads the heartbeat on the status branch; fails if there was no successful run in **36 hours** |
| stands down when | the kill switch is off (the job is skipped) | the kill switch is off (so a deliberate stop raises no false alarm); a manual run always works |

**Why twice a day and why 36 hours.** GitHub does not promise start times: this repository's weekly M0 run started **11.6 hours late**, and GitHub may drop a scheduled run under load. Two runs 12 hours apart cover for each other
(a late, dropped or doubled run is harmless: every schedule inside the pipeline is in calendar days, a run is idempotent, and the lease plus the `concurrency` group allow only one writer). The worst expected gap between two successes is one dropped run plus one
delayed run: 12 + 12 + 12 = **36 h**, which is the watchdog limit. Odd minutes (`:41`, `:23`) because GitHub delays runs that start exactly on the hour.
A scheduled run is never a dry run: with the kill switch off it is simply skipped (no SEC requests, no Actions minutes beyond the instant skip).

**Every gate is kept on scheduled runs** (they run the same job as a manual publish; this is tested by switching the prepared schedule on in a copy and checking it):
source version = the workflow's commit and a clean tree; branch must be bootstrapped and verify clean (preflight); fenced lease with automatic takeover only after verification; evidence published and re-read before any checkpoint;
freshness policy FP-1 and statement verification; the verified pointer and dataset move only if the gate passes, in one commit; a failed run leaves the previous verified dataset untouched; `contents: write` only, runs on `main` only, one run at a time, 45-minute limit,
fast-forward-only pushes on protected branches.

## 2. Turning the schedule on (when you decide to)

1. Check that the repository variable `PIPELINE_PUBLISH_ENABLED` is `true` (Settings → Secrets and variables → Actions → Variables).
2. In `.github/workflows/pipeline.yml` remove the leading `# ` from the three lines `schedule:` / `- cron: "41 6 * * *"` / `- cron: "41 18 * * *"`; in `pipeline-watchdog.yml` from the two lines `schedule:` / `- cron: "23 9 * * *"`.
   (I will make this edit on request, tested, and you push it with GitHub Desktop.)
3. Push `main`. GitHub registers the schedules; the first run starts at the next 06:41 or 18:41 (possibly hours late).
4. After the first scheduled run: Actions tab → "M2 pipeline" shows a run with event `schedule`; the status branch `heartbeat.json` has a new `last_success`.

**Caveats.** (a) GitHub *automatically disables scheduled workflows in a public repository after 60 days without repository activity*; what counts as activity is not precisely documented, and the watchdog is scheduled too. GitHub emails the person who last edited a schedule when it disables the workflow (check Settings → Notifications → Actions);
also look at the status branch's `heartbeat.json` (or the viewer) about once a month. Repository activity such as a push should restart the 60-day clock; GitHub does not guarantee exactly what counts. (b) Only one *waiting* run per concurrency group is kept: a third trigger replaces a waiting one (harmless: runs are idempotent).

## 3. Emergency stop (publication kill switch)

Pick the first level that is enough; each is reversible and none can corrupt data (a stopped or cancelled run leaves at most an unreleased lease that expires after 3 hours and is taken over only after the branch verifies clean).

| Level | Do this | Effect |
|---|---|---|
| **1. Kill switch** (30 seconds) | Settings → Secrets and variables → Actions → Variables → `PIPELINE_PUBLISH_ENABLED` → edit the value to `false` (or delete the variable) | From the next job evaluation NO publish job starts, scheduled or manual; the scheduled watchdog also stands down. A run already in progress finishes. |
| **1b. Stop a run in progress** | Actions → the running "M2 pipeline" → **Cancel workflow** | The run stops; the data branch keeps its last verified state; the lease expires by itself. |
| **2. Disable the workflows** | Actions → "M2 pipeline" → ⋯ → **Disable workflow**; same for "M2 pipeline watchdog" | Nothing triggers, whatever the variable says. |
| **3. Freeze the data branch** | Settings → Rules → "M2 Pipeline Protection" → add the rule **Restrict updates** (or set enforcement so nobody can push) | Even a running or mistaken job cannot write: its push is rejected and it stops with `LEASE_LOST`. |
| **4. Everything off** | Settings → Actions → General → **Disable actions** | No workflow of any kind runs. |

**Confirm it worked:** the Actions tab shows the jobs as *skipped* (or no new runs); the data branch head (`git ls-remote`, or the branch page) does not move; `heartbeat.json`'s `last_start_utc` stops advancing.
**What stopping costs:** nothing is lost. The last verified dataset stays published; the ledger simply stops growing; evidence is append-only. When you resume, calendar-day schedules catch up (pending-facts retries, settle rechecks, reconciliation).
**To resume:** reverse the level you used (variable back to `true`, enable the workflow, remove the rule), run **"M2 pipeline" → dry-run** once by hand, then one manual publish, then let the schedule run.
**If wrong data was published:** stop (level 1 or 3), keep the evidence, and tell me: the verified pointer is append-only by design and history is never rewritten, so the repair is a new, reviewed commit that restores the earlier dataset files from history, followed by a normal gated run. Do not force-push.

## 3b. Human-written files and the data branch (so people and the pipeline never collide)

The pipeline is the only writer the data branch expects: its lock is the branch's own history (fast-forward-only pushes). A person's commit is not forbidden, but it races with the pipeline: whoever pushes second is rejected
(a pipeline run stops safely with `LEASE_LOST`; a person gets "branch moved, pull first"). **A merge commit must never be made on this branch** (it must stay one straight line; the M2.5 checker flags merges).

* **Now:** the local data branch holds one extra commit (`ebfc322`, the M2.5 checker and its recorded result) on top of the remote head. Publish it **before the schedule is switched on** (no run is in progress while nothing is scheduled and the lease is released), as a plain fast-forward push from GitHub Desktop.
* **From then on:** put new human-written material on `main` (the independent checkers now live in `verification/` on `main`, see its README; the audited copies and recorded results stay on the data branch unchanged) or on a branch of its own; do not commit to the data branch while automation is on.
* **If you ever must:** turn the kill switch off first (level 1 above), wait for any run to end, `git fetch`, put your commit on top of the new remote head with a **rebase** (never a merge), push, then turn the switch back on.
* The checkers are plain files; keeping them in git history on the data branch is enough to preserve them, and nothing the pipeline writes can delete them (it only replaces `data/ledger_engineering_v1`, `data/annual_engineering_v1`, `data/PUBLICATION.json` and its own `pipeline/` folder).

## 4. Expected GitHub usage and operating cost

Measured on this repository (runs of 2026-12-01): publish job **88 s**, dry run **66-75 s**, watchdog **17 s**, CI **224-281 s**. GitHub bills each job in whole minutes.

| Item | Expected | Cost |
|---|---|---|
| Actions minutes | pipeline 2 runs/day × 2 min ≈ 120 min/month; watchdog 1 min/day ≈ 30; CI ≈ 5 min per push ≈ 50-100 → **about 200-250 min/month** | **$0**: standard runners are free and unmetered for public repositories. (If the repository were ever made private, the free plan's 2,000 min/month would still cover it.) |
| SEC requests | about 105 per run (100 filing lists + about 5 reconciliation reads) → **about 210 per day**; the client spaces requests at 0.2 s (at most 5/s against a 10/s limit); one run asks the SEC for about 20-25 s in total | $0 (free data; fair-access rules respected; a 403 stops the run) |
| Repository storage | 25 MB today. Growth: new filing-list snapshots (about 21 KB each, about 5-30 per day) and company-facts re-reads on new filings (about 178 KB each, about 400 per year), plus small ledger and history objects → **roughly 100-400 MB per year** | $0 (GitHub recommends staying under about 5 GB; at this rate that is more than a decade; evidence can move to its own branch without changing the format) |
| Logs / artifacts | no artifacts; logs kept 90 days | $0 |
| Streamlit Community Cloud (viewer) | one extra free app; reads the public branch | $0 |
| Paid services, API keys, new accounts | none | $0 |

## 5. Where to look (monitoring)

* Actions tab: red = a failed or unhealthy run; the job summary lists outcome, gate reasons, request count.
* Status branch `status/m2-pipeline`: `heartbeat.json` (last beat and last success) and `history.jsonl`.
* The watchdog's red run (GitHub emails failures of a scheduled workflow to the person who last edited its schedule, subject to your notification settings: Settings → Notifications → Actions).
* The viewer banner: "NOT A VERIFIED PUBLICATION" appears if the dataset has no publication record.
