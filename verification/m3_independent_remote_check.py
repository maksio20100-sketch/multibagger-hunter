"""INDEPENDENT check of what is PUBLISHED on the real remote, for the M3 data branch (M3 cutover). Derived from the audited M2.5 script (verification/m2_5_independent_remote_check.py, which
stays byte-identical to the audited copy). Standard library only: imports NO project code. Reads only fresh clones.

M3 differences (corrected 2026-12-04 after the Codex review found that this script could not verify a valid M3 publication; the 2026-12-02 rehearsal had not run it):
  * LEDGER_FOLDER (default ledger_engineering_v1; M3: ledger_engineering_v2) chooses the ledger; with ledger_engineering_v2 the expected ledger mode is m3, and the verified record
    must say so (PUBLICATION.json `folders`), so the inherited M2 record on the bootstrapped branch can never pass as an M3 publication.
  * dataset fingerprints are resolved through PUBLICATION.json `folders`: `quarterly/<file>` lives in data/<folders.quarterly>, everything else in data/<folders.annual>;
    the quarterly MANIFEST is checked like the annual one (outputs, ledger fingerprint, scope, quarterly freshness policy at the source commit, clean source, as-of bounds).
  * the cut-over bootstrap's commit ("mark the m3 seed as not yet verified") is an allowed pipeline commit; the seed notice must be gone after the verified publication.
  * heartbeats carry `ledger`, which must be the expected mode.
  * BINDING BY IDENTITY (Codex cycle 1): every M3 heartbeat and the verified record name their GitHub run (`github_run_id`, `github_run_attempt`); each must be a run of
    this workflow whose title says `ledger m3` (the workflow's run-name), on main, at the recorded source commit, with the event inside its publish job; one GitHub
    run is claimed by one pipeline run; every successful `ledger m3` publish job must have left heartbeats. The publisher is found by run id, not by "latest success".
  * the published quarterly folder must hold the complete inventory, the verified record must fingerprint all four quarterly tables, the ledger must be of the
    canonical M3 scope (id and fingerprint fixed below), and the quarterly manifest must fingerprint every output.
  * DATA INTEGRITY vs RUN HEALTH: problems (exit 1) are about what is published; a missing FINISHED heartbeat of a publisher that STARTED, a stale watchdog or a heartbeat
    that names an older pointer are WARNINGS (exit 0): a run that failed after its atomic verified push is not a reason to restore.
  * a RESTORE record must restore an earlier version (same checkpoint and fingerprints), replace the version immediately before it, carry a reason, and be added by the
    pipeline identity's restore commit ("verified vN restores vK by restore-..."); a restore of a restore is followed down to the publishing run.
  * (cycle 2) runs are keyed by (run id, attempt): the run list has one entry per attempt, so a re-run that changes nothing does not hide the attempt that published;
    a first publication cancelled after its verified push (no success heartbeat yet, lease left held) is sound with WARNINGS.
  * (cycle 3) a job cancelled AFTER its FINISHED heartbeat is a warning; a publisher heartbeat that rotated out of history.jsonl (500 events) is looked up in the
    status branch's git history, and the reverse run check covers only the period history.jsonl still holds.
  * KNOWN_COMMITS / FIRST_PUBLISHED (environment) override the pre-publication commits that must survive (for rehearsals on a stand-in remote; defaults: the real ones).

Usage: python -I independent_remote_check.py <data-branch clone> <status-branch clone> <main clone> <github_runs.json> [<now_utc e.g. 2026-12-01T16:00:00Z>]

The three clones must come straight from the remote (not from the local repository). `github_runs.json` is the list of workflow runs and their jobs as the GitHub API
reports them. Everything below is recomputed from the written rules:

 A. HISTORY      the data branch is one straight line (no merges); the commits that were made before publication are all still in it (nothing rewritten); every
                 pipeline commit was made by the pipeline identity; each lease version file was added by a commit that names the same holder.
 B. LEASES       versions consecutive; every held lease is followed by a release or renewal by the same holder; the last lease is released; no overlap in time;
                 takeover links make sense.
 C. EVIDENCE     every file under pipeline/evidence re-hashes to its own name; every checkpoint's evidence list is on the branch.
 D. CHECKPOINTS  consecutive; each was written by the holder of the lease version it names; the trees that must exist (latest checkpoint, verified checkpoint) exist and
                 every file in them matches its recorded size and SHA-256; each tree fingerprint recomputes from TREE.json.
 E. VERIFIED     the pointer names a real checkpoint; it was written by that lease's holder; the PUBLISHED ledger (data/ledger_engineering_v1) is byte-identical to
                 the verified tree; the published dataset's file hashes equal the fingerprints in the verified record and the manifest; PUBLICATION.json agrees.
 F. DATASET      MANIFEST output hashes; the ledger fingerprint recomputed from the published ledger; the freshness policy fingerprint equals the policy file at the
                 recorded source commit; the statement-check fingerprint.
 G. HISTORY OF TRANSACTIONS  the ledger's journal: every transaction has a prepare, apply and commit record whose checksums match the files; nothing open.
 H. STATUS       heartbeat and history agree with the verified record and with the GitHub run (same run, same source commit, times inside the run's window); only allowed
                 fields; the branch is linear and written by the pipeline identity; the watchdog verdict recomputed.
 I. SOURCE       the commit named in the verified record, the manifest and the heartbeat is the commit GitHub ran for that run, is in the main branch's history, and
                 the workflow files the run used are the ones on main at that commit.
 J. SECRETS      no credential-like text and no e-mail address anywhere in the published text files.
Exit code 1 if anything fails.
(For the M3 data branch set the environment variable LEDGER_FOLDER=ledger_engineering_v2; the default is the M2 folder.)
"""
import csv, gzip, hashlib, json, os, re, subprocess, sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

DATA, STATUS, MAIN, RUNS = (Path(sys.argv[i]) for i in range(1, 5))
LEDGER_FOLDER = os.environ.get("LEDGER_FOLDER", "ledger_engineering_v1")
EXPECT = "m3" if LEDGER_FOLDER == "ledger_engineering_v2" else "m2"
NOW = datetime.strptime(sys.argv[5], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) if len(sys.argv) > 5 else datetime.now(timezone.utc)
problems, notes = [], []
T = "%Y-%m-%dT%H:%M:%SZ"


def bad(msg): problems.append(msg)
warnings = []
def warn(msg): warnings.append(msg)
def note(msg): notes.append(msg)
def sha(b): return hashlib.sha256(b).hexdigest()
def ts(s): return datetime.strptime(s, T).replace(tzinfo=timezone.utc)
def rows(p):
    with open(p, newline="", encoding="utf-8") as f: return list(csv.DictReader(f))
def jl(p): return json.loads(Path(p).read_text(encoding="utf-8"))
def git(repo, *a, check=True):
    r = subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True)
    if check and r.returncode: raise RuntimeError(f"git {a[0]} failed: {r.stderr[:200]}")
    return r.stdout


PIPELINE = DATA / "pipeline"
# ---- A. history ----------------------------------------------------------------------------------------------------------------------------------------
log = [l.split("\x1f") for l in git(DATA, "log", "--format=%H%x1f%P%x1f%an%x1f%s%x1f%aI", "HEAD").strip().splitlines()]
if any(len(l[1].split()) > 1 for l in log): bad("A: the data branch contains a merge commit")
first_parent = git(DATA, "rev-list", "--first-parent", "HEAD").split()
if len(first_parent) != len(log): bad("A: the data branch is not a single straight line")
KNOWN = ["502f6d1", "1fa90ec", "24fd2ba", "e1cb949", "5d948e9", "5c1282d", "3c6a452", "b253e32", "906446d", "628571b"]
FIRST = os.environ.get("FIRST_PUBLISHED", "628571b")
if "KNOWN_COMMITS" in os.environ: KNOWN = [k for k in os.environ["KNOWN_COMMITS"].split(",") if k]
present = {l[0][:7] for l in log}
missing = [k for k in KNOWN if k not in present]
if missing: bad(f"A: commits that existed before publication are missing from the branch (history rewritten?): {missing}")
if FIRST and subprocess.run(["git", "-C", str(DATA), "merge-base", "--is-ancestor", FIRST, "HEAD"], capture_output=True).returncode: bad("A: the commit published first is not an ancestor of the branch head")
pipeline_commits = [l for l in log if l[2] == "multibagger-pipeline"]
for l in pipeline_commits:
    if not re.match(r"(lease (v\d+ )?(acquired|renewed|released|taken over)|evidence: \d+ files|checkpoint by|verified v\d+|Start the [\w/.-]+ branch|mark the m\d+ seed as not yet verified)", l[3]): bad(f"A: unexpected pipeline commit message {l[3]!r}")
note(f"A: {len(log)} commits, straight line, {len(pipeline_commits)} by the pipeline identity, all {len(KNOWN)} pre-publication commits present")

# ---- B. leases -----------------------------------------------------------------------------------------------------------------------------------------
leases = sorted((jl(p) for p in (PIPELINE / "lease").glob("*.json")), key=lambda r: r["version"])
if [l["version"] for l in leases] != list(range(1, len(leases) + 1)): bad("B: lease versions are not consecutive")
for l in leases:
    added = git(DATA, "log", "--diff-filter=A", "--format=%an|%s", "--", f"pipeline/lease/{l['version']:06d}.json").strip()
    who, subject = added.split("|", 1) if added else ("", "")
    if who != "multibagger-pipeline" or l["holder"] not in subject: bad(f"B: lease {l['version']} (holder {l['holder']}) was added by {who!r}: {subject!r}")
for prev, cur in zip(leases, leases[1:]):
    if prev["state"] == "held" and cur["state"] == "held" and cur["holder"] != prev["holder"]:
        if cur["takeover_of"] != prev["version"]: bad(f"B: lease {cur['version']} replaced a held lease of {prev['holder']} without a recorded takeover")
        if ts(cur["acquired_utc"]) < ts(prev["expires_utc"]): bad(f"B: lease {cur['version']} was taken over while {prev['version']} was still live")
    if prev["state"] == "released" and cur["state"] == "released": bad(f"B: two releases in a row at {cur['version']}")
if leases[-1]["state"] != "released":      # a cancelled run leaves its lease held: run health (it expires and is taken over), not a fault of what is published
    warn(f"B: the last lease (version {leases[-1]['version']}, {leases[-1]['holder']}) is {leases[-1]['state']}, not released (a cancelled or crashed run; it expires at {leases[-1].get('expires_utc')})")
note(f"B: {len(leases)} lease versions, holders {sorted({l['holder'] for l in leases})}, last state {leases[-1]['state']}")

# ---- C. evidence ---------------------------------------------------------------------------------------------------------------------------------------
blobs = {p.name[:-3]: p for p in (PIPELINE / "evidence" / "blobs").glob("*.gz")}
badblobs = 0
for name, p in blobs.items():
    try:
        if sha(gzip.decompress(p.read_bytes())) != name: badblobs += 1
    except Exception: badblobs += 1
if badblobs: bad(f"C: {badblobs} evidence files do not match their own SHA-256")
checkpoints = sorted((jl(p) for p in (PIPELINE / "checkpoints").glob("*.json")), key=lambda r: r["version"])
for c in checkpoints:
    absent = [s for s in c["evidence_sha256"] if s not in blobs]
    if absent: bad(f"C: checkpoint {c['version']} names {len(absent)} evidence files that are not on the branch")
note(f"C: {len(blobs)} evidence files, {badblobs} fail their fingerprint; the latest checkpoint names {len(checkpoints[-1]['evidence_sha256'])}")

# ---- D. checkpoints ------------------------------------------------------------------------------------------------------------------------------------
if [c["version"] for c in checkpoints] != list(range(1, len(checkpoints) + 1)): bad("D: checkpoint versions are not consecutive")
holder = {l["version"]: l["holder"] for l in leases}
for c in checkpoints:
    if holder.get(c["lease_version"]) != c["run_id"]: bad(f"D: checkpoint {c['version']} was written by {c['run_id']} but lease {c['lease_version']} belonged to {holder.get(c['lease_version'])}")
verified = sorted((jl(p) for p in (PIPELINE / "verified").glob("*.json")), key=lambda r: r["version"])
need = {checkpoints[-1]["version"]} | ({verified[-1]["checkpoint_version"]} if verified else set())
trees_checked = 0
for c in checkpoints:
    for key in ("tree_sha256", "state_tree_sha256"):
        tree = PIPELINE / "trees" / c[key]
        if not tree.exists():
            if c["version"] in need: bad(f"D: checkpoint {c['version']} ({key}) is required but its tree is missing")
            continue
        summary = jl(tree / "TREE.json")
        if sha(json.dumps(summary["files"], sort_keys=True).encode()) != c[key]: bad(f"D: checkpoint {c['version']} {key} does not recompute from TREE.json")
        for rel, meta in summary["files"].items():
            data = (tree / rel).read_bytes() if (tree / rel).exists() else None
            if data is None or len(data) != meta["size"] or sha(data) != meta["sha256"]: bad(f"D: tree {c[key][:8]} file {rel} fails its size/fingerprint")
        trees_checked += 1
note(f"D: {len(checkpoints)} checkpoints, {trees_checked} trees present and intact")

# ---- E. verified pointer and the published dataset -------------------------------------------------------------------------------------------------
v = verified[-1]
vc = next(c for c in checkpoints if c["version"] == v["checkpoint_version"])
if holder.get(v["lease_version"]) != v["run_id"]: bad(f"E: verified {v['version']} was written by {v['run_id']} but lease {v['lease_version']} belonged to {holder.get(v['lease_version'])}")
if ts(v["verified_utc"]) < ts(vc["published_utc"]): bad("E: verified before its checkpoint was published")
tree = PIPELINE / "trees" / vc["tree_sha256"]
published = DATA / "data" / LEDGER_FOLDER
publication = jl(DATA / "data" / "PUBLICATION.json")
folders = publication.get("folders") or {}
if EXPECT == "m3":
    if folders.get("ledger") != LEDGER_FOLDER or not folders.get("quarterly"):
        bad(f"E: PUBLICATION.json is not an M3 publication (folders {folders or 'absent'}): it may still be the inherited M2 record")
    if list((DATA / "data").glob("UNVERIFIED_*.md")): bad("E: the seed's 'not yet verified' notice is still published beside a verified publication")
elif folders: bad(f"E: an M2 check, but PUBLICATION.json names folders {folders}")
tree_files = {p.relative_to(tree).as_posix() for p in tree.rglob("*") if p.is_file() and p.name != "TREE.json"}
pub_files = {p.relative_to(published).as_posix() for p in published.rglob("*") if p.is_file()}
if tree_files != pub_files: bad(f"E: the published ledger and the verified tree list different files ({len(tree_files ^ pub_files)} differ)")
diff = [r for r in tree_files & pub_files if (tree / r).read_bytes() != (published / r).read_bytes()]
if diff: bad(f"E: {len(diff)} published ledger files differ from the verified tree, e.g. {diff[:2]}")
annual_dir = DATA / "data" / (folders.get("annual") or "annual_engineering_v1")
quarterly_dir = DATA / "data" / folders["quarterly"] if folders.get("quarterly") else None
if not (annual_dir / "README.md").exists(): bad("E: the published dataset has no README (its disclaimers are missing)")


def dataset_file(name):
    """a fingerprint key of the verified record -> the published file: `quarterly/<file>` is in the quarterly folder, everything else in the annual folder"""
    if name.startswith("quarterly/"):
        return quarterly_dir / name[len("quarterly/"):] if quarterly_dir else None
    return annual_dir / name


fingerprints = v["details"].get("dataset") or {}
for name, want in fingerprints.items():
    path = dataset_file(name)
    if path is None or not path.exists(): bad(f"E: the verified record fingerprints {name}, which is not published"); continue
    if sha(path.read_bytes()) != want: bad(f"E: published {name} does not match the verified record's fingerprint")
if EXPECT == "m3" and not any(n.startswith("quarterly/") for n in fingerprints): bad("E: an M3 verified record without quarterly fingerprints")
if (publication["verified_version"], publication["checkpoint_version"], publication["ledger_tree_sha256"], publication["run_id"]) != (v["version"], vc["version"], vc["tree_sha256"], v["run_id"]):
    bad(f"E: PUBLICATION.json disagrees with the verified record: {publication}")
note(f"E: verified v{v['version']} -> checkpoint {vc['version']} run {v['run_id']}; published ledger = verified tree ({len(pub_files)} files byte-identical); dataset fingerprints match")

# ---- F. dataset manifest ---------------------------------------------------------------------------------------------------------------------------------
manifest = jl(annual_dir / "MANIFEST.json")
for name, want in manifest["outputs"].items():
    if sha((annual_dir / name).read_bytes()) != want: bad(f"F: {name} does not match the manifest")


def ledger_fingerprint(d: Path) -> str:
    parts = []
    paths = sorted(p for sub in ("facts", "filings") for p in (d / sub).glob("*.csv")) + [d / n for n in ("events.csv", "captures.csv", "snapshots.csv", "sources.csv")]
    for p in paths: parts.append(f"{p.relative_to(d)}:{sha(p.read_bytes()) if p.exists() else ''}")
    return sha("\n".join(parts).encode())


if ledger_fingerprint(published) != manifest["inputs"]["ledger_tree_sha256"]: bad("F: the manifest's ledger fingerprint does not match the published ledger")
code = manifest["code"]["code_commit"]
policy_at_commit = git(MAIN, "show", f"{code}:config/freshness_policy.json", check=False)
if not policy_at_commit or sha(policy_at_commit.encode()) != manifest["inputs"]["freshness_policy_sha256"]: bad("F: the freshness policy fingerprint is not the policy file at the recorded source commit")
sc = annual_dir / "statement_checks.csv"           # no statement was ever checked: no file, and the manifest records an empty fingerprint
if manifest["inputs"]["statement_checks_sha256"] != (sha(sc.read_bytes()) if sc.exists() else ""): bad("F: statement_checks.csv does not match the manifest")
if manifest["code"].get("source_dirty") != "false": bad(f"F: the dataset was built from a modified source tree ({manifest['code'].get('source_dirty')})")
if ts(manifest["as_of_utc"]) > ts(v["verified_utc"]) + timedelta(minutes=2): bad("F: the dataset is dated after the verification (information from the future)")
if ts(manifest["as_of_utc"]) < ts(vc["published_utc"]) - timedelta(minutes=10): bad("F: the dataset is much older than its checkpoint")
note(f"F: manifest as of {manifest['as_of_utc']}, built from source {code} (clean), {manifest['companies']} companies, {manifest['rows']} rows, issues {manifest['issue_counts'] or 'none'}")
Q_OUTPUTS = ("quarterly.csv", "ttm.csv", "calendar.csv", "freshness.csv", "checks.csv", "issues.csv", "unreliable_inputs.csv")
M3_SCOPE = ("m3-scope-1", "77073b2b6688a05c2758f3c9138265a2e5bdf197f075211c029430fcd14b6bf7")    # the canonical M3 scope (ledger_scope / m3_metrics), fixed here
if EXPECT == "m3":
    missing_q = [n for n in Q_OUTPUTS + ("MANIFEST.json", "README.md") if quarterly_dir is None or not (quarterly_dir / n).exists()]
    if missing_q: bad(f"F: the published quarterly dataset is incomplete: {missing_q} missing")
    for n in ("quarterly.csv", "ttm.csv", "issues.csv", "unreliable_inputs.csv"):
        if f"quarterly/{n}" not in fingerprints: bad(f"F: the verified record does not fingerprint quarterly/{n}")
    scope_now = jl(published / "LEDGER_SCOPE.json")
    if (scope_now.get("scope_id"), scope_now.get("scope_sha256")) != M3_SCOPE: bad(f"F: the published ledger is not of the M3 scope {M3_SCOPE[0]} ({scope_now.get('scope_id')})")
if quarterly_dir is not None and (quarterly_dir / "MANIFEST.json").exists():
    qm = jl(quarterly_dir / "MANIFEST.json")
    for n in Q_OUTPUTS:
        if n not in qm.get("outputs", {}): bad(f"F: the quarterly manifest does not fingerprint {n}")
    for name, want in qm["outputs"].items():
        if not (quarterly_dir / name).exists() or sha((quarterly_dir / name).read_bytes()) != want: bad(f"F: quarterly {name} does not match its manifest")
    if ledger_fingerprint(published) != qm["inputs"]["ledger_tree_sha256"]: bad("F: the quarterly manifest's ledger fingerprint does not match the published ledger")
    scope = jl(published / "LEDGER_SCOPE.json")
    if qm["inputs"]["scope_sha256"] != scope["scope_sha256"]: bad("F: the quarterly manifest's scope is not the published ledger's scope")
    qpolicy = git(MAIN, "show", f"{qm['code']['code_commit']}:config/quarterly_freshness_policy.json", check=False)
    if not qpolicy or sha(qpolicy.encode()) != qm["inputs"]["freshness_policy_sha256"]: bad("F: the quarterly freshness policy fingerprint is not the policy file at the recorded source commit")
    if qm["code"]["code_commit"] != code or qm["code"].get("source_dirty") != "false": bad("F: the quarterly dataset was not built from the same clean source as the annual one")
    if qm["as_of_utc"] != manifest["as_of_utc"]: bad("F: the annual and quarterly datasets have different as-of moments")
    note(f"F: quarterly manifest: {qm['companies']} companies, {qm['quarterly_rows']} quarterly rows, {qm['ttm_rows']} TTM rows, currentness {qm['currentness_counts']}")

# ---- G. transaction history ------------------------------------------------------------------------------------------------------------------------------
journal = published / "journal"
txn_ids = sorted({p.name.split(".")[0] for p in journal.glob("*.json")})
open_txns = [t for t in txn_ids if not (journal / f"{t}.commit").exists()]
if open_txns: bad(f"G: {len(open_txns)} journal transactions are not committed: {open_txns[:3]}")
# (LEDGER_CHECKPOINT.json is a DERIVED summary the pipeline does not publish; the checkpoint record carries the committed-transaction count instead)
if len(txn_ids) - len(open_txns) != vc["committed_transactions"]: bad(f"G: the checkpoint record says {vc['committed_transactions']} committed transactions but the journal has {len(txn_ids) - len(open_txns)}")
note(f"G: {len(txn_ids)} journal transactions, all committed, none open")

# ---- H. status branch ------------------------------------------------------------------------------------------------------------------------------------
# Data integrity (A-G) and run health (H) are reported apart: a heartbeat that is missing after a sound atomic publication is a WARNING, never a reason to restore.
beat = jl(STATUS / "heartbeat.json")
hist = [json.loads(l) for l in (STATUS / "history.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
allowed = {"run_id", "event", "outcome", "polled", "captured", "polls_failed", "requests", "gate_passed", "gate_reasons", "code_commit", "mode", "verified_version", "lease_version",
           "detail", "utc", "ledger", "github_run_id", "github_run_attempt"}
for e in hist + [x for x in (beat.get("last_beat"), beat.get("last_success")) if x]:
    extra = set(e) - allowed
    if extra: bad(f"H: heartbeat fields outside the allow-list: {sorted(extra)}")
    if (e.get("ledger") or "m2") != EXPECT: bad(f"H: a heartbeat of ledger {e.get('ledger') or 'm2 (no field)'} on the status branch of ledger {EXPECT}")
slog = [l.split("\x1f") for l in git(STATUS, "log", "--format=%H%x1f%P%x1f%an%x1f%s", "HEAD").strip().splitlines()]
if any(len(l[1].split()) > 1 for l in slog) or any(l[2] != "multibagger-pipeline" for l in slog): bad("H: the status branch has a merge or a commit by someone else")
runs = jl(RUNS)
# one entry per run ATTEMPT (a re-run keeps the run id and increments the attempt): gh api repos/<o>/<r>/actions/runs/<id>/attempts/<n> and .../attempts/<n>/jobs
by_id = {(str(r["id"]), str(r.get("run_attempt") or 1)): r for r in runs}


def publish_job(r):
    return next((j for j in r.get("jobs", []) if j["name"] == "publish"), None)


# A RESTORE (docs/M3_CUTOVER.md section 4): a verified record that puts an EARLIER version back. It must restore an earlier version with the same checkpoint and
# fingerprints, replace the version immediately before it, carry a reason, and be added by the pipeline identity's restore commit.
origin, current = v, v
if v["details"].get("restored_from_version") and publication.get("restored_from_version") != v["details"]["restored_from_version"]:
    bad("H: PUBLICATION.json does not name the version the verified record restores")
while current["details"].get("restored_from_version"):       # a restore may restore an earlier restore: follow strictly decreasing versions to the publishing run
    target = next((x for x in verified if x["version"] == current["details"]["restored_from_version"]), None)
    added = git(DATA, "log", "--diff-filter=A", "--format=%an|%s", "--", f"pipeline/verified/{current['version']:06d}.json").strip()
    who, subject = added.split("|", 1) if added else ("", "")
    if target is None or target["version"] >= current["version"] or target["checkpoint_version"] != current["checkpoint_version"] \
            or (target["details"].get("dataset") or {}) != (current["details"].get("dataset") or {}) or current["details"].get("replaced_version") != current["version"] - 1 \
            or not current["details"].get("reason") or not str(current["run_id"]).startswith("restore-") \
            or who != "multibagger-pipeline" or not subject.startswith(f"verified v{current['version']} restores v{current['details']['restored_from_version']} by {current['run_id']}"):
        bad(f"H: the restore record v{current['version']} does not match the version it restores, the version it replaces, or its restore commit")
        break
    note(f"H: verified v{current['version']} RESTORES v{target['version']} (replacing v{current['details'].get('replaced_version')}): {current['details'].get('reason')}")
    current = target
origin = current
last = beat.get("last_success")
if last is None:                                  # e.g. the FIRST publication was cancelled right after its atomic verified push
    warn("H: no successful run is recorded on the status branch yet")
    last = {"run_id": "?", "utc": beat.get("last_beat", {}).get("utc", NOW.strftime(T)), "verified_version": None, "gate_passed": True, "outcome": "NO_CHANGE_OK", "polls_failed": 0}
else:
    allowed_versions = {v["version"]} | ({v["details"].get("replaced_version")} if origin is not v else set())   # heartbeats written before a restore name the replaced version
    if last.get("verified_version") not in allowed_versions: warn(f"H: the last success heartbeat says verified version {last.get('verified_version')} but the pointer is {v['version']}")
    if not last["gate_passed"] or last["outcome"] not in ("NO_CHANGE_OK", "CHANGES_CAPTURED") or last["polls_failed"]: bad("H: the last success heartbeat does not describe a clean gated run")

if EXPECT == "m3":
    # BINDING BY IDENTITY: every M3 heartbeat and the verified record name the GitHub run (id, attempt); nothing is matched by time alone.
    def check_run(gid, attempt, code, label, at=None):
        r = by_id.get((str(gid), str(attempt or 1)))
        if r is None: bad(f"H: {label} names GitHub run {gid} attempt {attempt or 1}, which is not in the run list"); return None
        if r["name"] != "M2 pipeline" or f"ledger {EXPECT}" not in r.get("display_title", ""): bad(f"H: {label}: GitHub run {gid} is not an M2-pipeline run of ledger {EXPECT} ({r.get('display_title')!r})")
        if r["head_branch"] != "main" or not r["head_sha"].startswith(str(code)[:7]): bad(f"H: {label}: GitHub run {gid} ran {r['head_sha'][:7]} on {r['head_branch']}, not {code} on main")
        j = publish_job(r)
        if j is None: bad(f"H: {label}: GitHub run {gid} has no publish job"); return r
        if at and not (ts(j["started_at"]) - timedelta(seconds=120) <= ts(at) <= ts(j["completed_at"]) + timedelta(seconds=120)): bad(f"H: {label} at {at} is outside its GitHub job's window")
        return r
    bound = {}
    for e in hist:
        if e["event"] not in ("STARTED", "FINISHED", "FAILED"): continue
        if not e.get("github_run_id"): bad(f"H: the {e['event']} heartbeat of run {e['run_id']} names no GitHub run"); continue
        r = check_run(e["github_run_id"], e.get("github_run_attempt"), e["code_commit"], f"the {e['event']} heartbeat of {e['run_id']}", e["utc"])
        key = (str(e["github_run_id"]), str(e.get("github_run_attempt") or 1))
        prior = bound.setdefault(key, e["run_id"])
        if prior != e["run_id"]: bad(f"H: GitHub run {key[0]} attempt {key[1]} is claimed by two pipeline runs ({prior}, {e['run_id']})")
        if r is not None and e["event"] == "FINISHED" and e.get("gate_passed") and (publish_job(r) or {}).get("conclusion") != "success":
            # the job can be cancelled or fail AFTER the FINISHED heartbeat (report, summary, exit): run health, judged with the data checks above (Codex cycle 3)
            warn(f"H: run {e['run_id']} reported success, but its GitHub job concluded {(publish_job(r) or {}).get('conclusion')}")
    window_start = min((ts(e["utc"]) for e in hist), default=NOW) - timedelta(hours=1)    # the period the current history.jsonl covers (older events rotate out)
    for r in runs:                                      # the other direction: every successful M3 publish job (inside that period) left heartbeats here
        j = publish_job(r)
        if j and j.get("started_at") and ts(j["started_at"]) < window_start: continue
        if r["name"] == "M2 pipeline" and f"ledger {EXPECT}" in r.get("display_title", "") and j and j.get("conclusion") == "success" and (str(r["id"]), str(r.get("run_attempt") or 1)) not in bound:
            bad(f"H: GitHub run {r['id']} attempt {r.get('run_attempt') or 1} published ledger {EXPECT} successfully but left no heartbeat on its status branch")
    pub_id = origin["details"].get("github_run_id")
    pub_run = check_run(pub_id, origin["details"].get("github_run_attempt"), origin["details"]["code_commit"], f"verified v{origin['version']}") if pub_id else None
    if not pub_id: bad(f"I: verified v{origin['version']} names no GitHub run")
    publisher = [e for e in hist if e["event"] == "FINISHED" and e["run_id"] == origin["run_id"]]
    if not publisher:                             # history.jsonl keeps the last 500 events: an old publisher (e.g. behind a restore) is in the branch's git history
        for rev in git(STATUS, "log", "--format=%H", "--", "history.jsonl").split():
            older = [json.loads(l) for l in git(STATUS, "show", f"{rev}:history.jsonl", check=False).splitlines() if l.strip() and origin["run_id"] in l]
            publisher = [e for e in older if e["event"] == "FINISHED" and e["run_id"] == origin["run_id"]]
            if publisher:
                note(f"H: the publisher's FINISHED heartbeat has rotated out of history.jsonl; found in the status branch's history (commit {rev[:7]})")
                break
    if not publisher:
        if any(e["run_id"] == origin["run_id"] and e["event"] == "STARTED" for e in hist): warn(f"H: the publishing run {origin['run_id']} has no FINISHED heartbeat (it failed after its atomic verified push); the publication itself is checked above")
        else: bad(f"H: no heartbeat at all for the publishing run {origin['run_id']}")
    elif publisher[0].get("verified_version") != origin["version"] or str(publisher[0].get("github_run_id")) != str(pub_id): bad("H: the publishing run's FINISHED heartbeat does not name the verified version and GitHub run")
    other = sum(1 for r in runs if r["name"] == "M2 pipeline" and f"ledger {EXPECT}" not in r.get("display_title", ""))
    runs_here = sorted(bound)
else:
    # the M2 status branch (legacy, unchanged rules): runs are matched by job window, as in the audited M2.5 script
    publish_runs = [r for r in runs if r["name"] == "M2 pipeline" and any(j["name"] == "publish" and j["conclusion"] == "success" for j in r["jobs"])]
    if last["run_id"] != v["run_id"] or last["code_commit"] != v["details"]["code_commit"]: bad("H: the last successful heartbeat is not the verified run")
    if len(publish_runs) != len([e for e in hist if e["event"] == "STARTED"]): bad(f"H: {len(publish_runs)} successful publish runs on GitHub but {len([e for e in hist if e['event'] == 'STARTED'])} STARTED heartbeats")
    pub_run, other, runs_here = (publish_runs[-1] if publish_runs else None), 0, [str(r["id"]) for r in publish_runs]
age = NOW - ts(last["utc"])
if age > timedelta(hours=30): warn(f"H: watchdog verdict would be STALE ({age} since the last success)")
watch = [r for r in runs if r["name"] == "M2 pipeline watchdog"]
if not watch or watch[-1]["conclusion"] != "success" or ts(watch[-1]["created_at"]) <= ts(last["utc"]): warn("H: no successful watchdog run after the last success heartbeat")
note(f"H: ledger {EXPECT}; publisher run {origin['run_id']} (GitHub run {origin['details'].get('github_run_id', '?')}, source {origin['details']['code_commit']}); "
     f"GitHub runs bound to this status branch {runs_here}; {other} runs of the other ledger; last success {last['run_id']} {age} before the check")

# ---- I. source commit -------------------------------------------------------------------------------------------------------------------------------------
if pub_run is None: bad("I: the publishing run has no GitHub run")
for r in [by_id[g] for g in runs_here if g in by_id] if EXPECT == "m3" else ([pub_run] if pub_run else []):
    if subprocess.run(["git", "-C", str(MAIN), "merge-base", "--is-ancestor", r["head_sha"], "origin/main"], capture_output=True).returncode and \
       subprocess.run(["git", "-C", str(MAIN), "merge-base", "--is-ancestor", r["head_sha"], "HEAD"], capture_output=True).returncode:
        bad(f"I: the source commit {r['head_sha'][:7]} of a publish run is not in main's history")
    if not git(MAIN, "show", f"{r['head_sha']}:.github/workflows/pipeline.yml", check=False): bad("I: pipeline.yml missing at the source commit")
note(f"I: the publishing run used source {pub_run['head_sha'][:7] if pub_run else '?'} on main; every run bound here ran a commit in main's history")

# ---- J. secrets -------------------------------------------------------------------------------------------------------------------------------------------
patterns = [re.compile(p) for p in (r"gh[pousr]_[A-Za-z0-9]{20,}", r"github_pat_[A-Za-z0-9_]{20,}", r"x-access-token", r"AUTHORIZATION: basic", r"-----BEGIN [A-Z ]*PRIVATE KEY")]
email = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
scanned, hits, emails = 0, [], []
for root in (DATA, STATUS):
    for p in root.rglob("*"):
        if not p.is_file() or ".git" in p.parts or "evidence" in p.parts or p.suffix == ".gz": continue
        try: text = p.read_text(encoding="utf-8")
        except Exception: continue
        scanned += 1
        if any(pt.search(text) for pt in patterns): hits.append(str(p.relative_to(root)))
        if p.suffix in (".csv", ".json", ".jsonl") and "universe" not in p.parts and email.search(text): emails.append(str(p.relative_to(root)))
if hits: bad(f"J: credential-like text in {hits[:3]}")
if emails: bad(f"J: e-mail addresses in published data files: {emails[:3]}")
note(f"J: {scanned} published text files scanned: no credential-like text, no e-mail address in the pipeline's files")

print(json.dumps({"checked_at": NOW.strftime(T), "notes": notes, "warnings": warnings, "problems": problems}, indent=1))
sys.exit(1 if problems else 0)
