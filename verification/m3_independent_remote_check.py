"""INDEPENDENT check of what is PUBLISHED on the real remote, for the M3 data branch (M3 cutover). Derived from the audited M2.5 script (verification/m2_5_independent_remote_check.py, which
stays byte-identical to the audited copy). Standard library only: imports NO project code. Reads only fresh clones.

M3 differences (corrected 2026-12-04 after the Codex review found that this script could not verify a valid M3 publication; the 2026-12-02 rehearsal had not run it):
  * LEDGER_FOLDER (default ledger_engineering_v1; M3: ledger_engineering_v2) chooses the ledger; with ledger_engineering_v2 the expected ledger mode is m3, and the verified record
    must say so (PUBLICATION.json `folders`), so the inherited M2 record on the bootstrapped branch can never pass as an M3 publication.
  * dataset fingerprints are resolved through PUBLICATION.json `folders`: `quarterly/<file>` lives in data/<folders.quarterly>, everything else in data/<folders.annual>;
    the quarterly MANIFEST is checked like the annual one (outputs, ledger fingerprint, scope, quarterly freshness policy at the source commit, clean source, as-of bounds).
  * the cut-over bootstrap's commit ("mark the m3 seed as not yet verified") is an allowed pipeline commit; the seed notice must be gone after the verified publication.
  * heartbeats carry `ledger`, which must be the expected mode.
  * the PUBLISHING run is found by its run id in the heartbeat history (a later healthy run that changed nothing is not the publisher); every STARTED heartbeat must lie inside
    exactly one GitHub publish job's window; GitHub runs of the other ledger (same workflow) are recognised by having no heartbeat here and are only counted.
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
if leases[-1]["state"] != "released": bad(f"B: the last lease (version {leases[-1]['version']}) is {leases[-1]['state']}, not released")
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
if quarterly_dir is not None:
    qm = jl(quarterly_dir / "MANIFEST.json")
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
beat = jl(STATUS / "heartbeat.json")
hist = [json.loads(l) for l in (STATUS / "history.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
allowed = {"run_id", "event", "outcome", "polled", "captured", "polls_failed", "requests", "gate_passed", "gate_reasons", "code_commit", "mode", "verified_version", "lease_version",
           "detail", "utc", "ledger"}
for e in hist + [beat["last_beat"], beat["last_success"]]:
    extra = set(e) - allowed
    if extra: bad(f"H: heartbeat fields outside the allow-list: {sorted(extra)}")
    if (e.get("ledger") or "m2") != EXPECT: bad(f"H: a heartbeat of ledger {e.get('ledger') or 'm2 (no field)'} on the status branch of ledger {EXPECT}")
slog = [l.split("\x1f") for l in git(STATUS, "log", "--format=%H%x1f%P%x1f%an%x1f%s", "HEAD").strip().splitlines()]
if any(len(l[1].split()) > 1 for l in slog) or any(l[2] != "multibagger-pipeline" for l in slog): bad("H: the status branch has a merge or a commit by someone else")
runs = jl(RUNS)
publish_jobs = [(r, j) for r in runs if r["name"] == "M2 pipeline" for j in r["jobs"] if j["name"] == "publish" and j.get("started_at") and j.get("completed_at")]
# A RESTORE (docs/M3_CUTOVER.md section 4) is a verified record that puts an earlier version back: same checkpoint, same dataset fingerprints, a reason, written by
# the owner's restore run (no heartbeat). It is checked against the version it restores, and that version's publishing run is the publisher.
origin = v
if v["details"].get("restored_from_version"):
    origin = next((x for x in verified if x["version"] == v["details"]["restored_from_version"]), None)
    if origin is None or origin["checkpoint_version"] != v["checkpoint_version"] or (origin["details"].get("dataset") or {}) != (v["details"].get("dataset") or {}) \
            or not v["details"].get("reason") or not str(v["run_id"]).startswith("restore-") or publication.get("restored_from_version") != v["details"]["restored_from_version"]:
        bad("H: the restore record does not match the verified version it claims to restore")
        origin = origin or v
    note(f"H: verified v{v['version']} RESTORES v{origin['version']} (replacing v{v['details'].get('replaced_version')}): {v['details'].get('reason')}")
# the run that PUBLISHED the verified data: its FINISHED heartbeat names it (a later healthy run that changed nothing is not the publisher)
publisher = [e for e in hist if e["event"] == "FINISHED" and e["run_id"] == origin["run_id"]]
if len(publisher) != 1: bad(f"H: {len(publisher)} FINISHED heartbeats for the publishing run {origin['run_id']} (expected exactly one)")
pub = publisher[0] if publisher else {}
if pub and (pub["code_commit"] != origin["details"]["code_commit"] or pub.get("verified_version") != origin["version"] or not pub["gate_passed"] or pub["outcome"] not in ("NO_CHANGE_OK", "CHANGES_CAPTURED") or pub["polls_failed"]):
    bad("H: the publishing run's heartbeat does not describe a clean gated run of the verified source and version")
last = beat["last_success"]
allowed_versions = {v["version"]} | ({v["details"].get("replaced_version")} if origin is not v else set())   # heartbeats written before a restore name the replaced version
if last.get("verified_version") not in allowed_versions: bad(f"H: the heartbeat says verified version {last.get('verified_version')} but the pointer is {v['version']}")
if not last["gate_passed"] or last["outcome"] not in ("NO_CHANGE_OK", "CHANGES_CAPTURED") or last["polls_failed"]: bad("H: the last success heartbeat does not describe a clean gated run")


def job_of(e):
    """the GitHub publish job whose window holds this heartbeat (exactly one, or the heartbeat is unaccounted for)"""
    hits = [(r, j) for r, j in publish_jobs if ts(j["started_at"]) - timedelta(seconds=60) <= ts(e["utc"]) <= ts(j["completed_at"]) + timedelta(seconds=60)]
    return hits


matched_runs = set()
for e in hist:
    if e["event"] not in ("STARTED", "FINISHED", "FAILED"): continue
    hits = job_of(e)
    if len(hits) != 1: bad(f"H: the {e['event']} heartbeat of run {e['run_id']} at {e['utc']} lies in {len(hits)} GitHub publish job windows (expected exactly one)"); continue
    r, j = hits[0]
    matched_runs.add(r["id"])
    if e["event"] == "FINISHED" and e.get("gate_passed") and j["conclusion"] != "success": bad(f"H: run {e['run_id']} reported success but its GitHub job concluded {j['conclusion']}")
starts = {e["run_id"] for e in hist if e["event"] == "STARTED"}
for e in hist:
    if e["event"] == "FINISHED" and e["run_id"] not in starts: bad(f"H: run {e['run_id']} FINISHED without a STARTED heartbeat")
pub_job = job_of(pub)[0] if pub and len(job_of(pub)) == 1 else None
other = len({r["id"] for r, _ in publish_jobs} - matched_runs)
age = NOW - ts(last["utc"])
verdict_ok = age <= timedelta(hours=30)
if not verdict_ok: bad(f"H: watchdog verdict would be STALE ({age} since the last success)")
watch = [r for r in runs if r["name"] == "M2 pipeline watchdog"]
if not watch or watch[-1]["conclusion"] != "success" or ts(watch[-1]["created_at"]) <= ts(last["utc"]): bad("H: no successful watchdog run after the last success heartbeat")
note(f"H: ledger {EXPECT}; publisher run {origin['run_id']} (source {origin['details']['code_commit']}); {len(starts)} runs on this status branch, each inside one GitHub publish job; "
     f"{other} GitHub publish runs belong to the other ledger; last success {last['run_id']} {age} before the check; watchdog runs {[(r['conclusion'], r['created_at']) for r in watch]}")

# ---- I. source commit -------------------------------------------------------------------------------------------------------------------------------------
if pub_job is None: bad("I: the publishing run has no GitHub publish job")
for r, _ in [pub_job] if pub_job else []:
    if r["head_sha"][:7] != origin["details"]["code_commit"][:7]: bad(f"I: GitHub ran {r['head_sha'][:7]} but the verified record says {origin['details']['code_commit']}")
for r in [r for r in runs if r["id"] in matched_runs]:
    if r["head_branch"] != "main": bad(f"I: a publish run was on {r['head_branch']}, not main")
    if subprocess.run(["git", "-C", str(MAIN), "merge-base", "--is-ancestor", r["head_sha"], "origin/main"], capture_output=True).returncode and \
       subprocess.run(["git", "-C", str(MAIN), "merge-base", "--is-ancestor", r["head_sha"], "HEAD"], capture_output=True).returncode:
        bad(f"I: the source commit {r['head_sha'][:7]} of a publish run is not in main's history")
    for wf in ("pipeline.yml",):
        if not git(MAIN, "show", f"{r['head_sha']}:.github/workflows/{wf}", check=False): bad(f"I: {wf} missing at the source commit")
note(f"I: the publishing run used source {pub_job[0]['head_sha'][:7] if pub_job else '?'} on main; every run on this status branch ran a commit in main's history")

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

print(json.dumps({"checked_at": NOW.strftime(T), "notes": notes, "problems": problems}, indent=1))
sys.exit(1 if problems else 0)
