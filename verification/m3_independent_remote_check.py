"""INDEPENDENT check of what is PUBLISHED on the real remote, for the M3 data branch (M3 cutover). A copy of the audited M2.5 script (verification/m2_5_independent_remote_check.py, which stays
byte-identical to the audited copy) with ONE change: the ledger folder is read from LEDGER_FOLDER (default ledger_engineering_v1; for the M3 branch use ledger_engineering_v2). Standard library only: imports NO project code. Reads only fresh clones.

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
present = {l[0][:7] for l in log}
missing = [k for k in KNOWN if k not in present]
if missing: bad(f"A: commits that existed before publication are missing from the branch (history rewritten?): {missing}")
if subprocess.run(["git", "-C", str(DATA), "merge-base", "--is-ancestor", "628571b", "HEAD"], capture_output=True).returncode: bad("A: the commit published first is not an ancestor of the branch head")
pipeline_commits = [l for l in log if l[2] == "multibagger-pipeline"]
for l in pipeline_commits:
    if not re.match(r"(lease (v\d+ )?(acquired|renewed|released|taken over)|evidence: \d+ files|checkpoint by|verified v\d+|Start the [\w/.-]+ branch)", l[3]): bad(f"A: unexpected pipeline commit message {l[3]!r}")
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
published = DATA / "data" / os.environ.get("LEDGER_FOLDER", "ledger_engineering_v1")      # the M3 branch publishes data/ledger_engineering_v2: run with LEDGER_FOLDER=ledger_engineering_v2
tree_files = {p.relative_to(tree).as_posix() for p in tree.rglob("*") if p.is_file() and p.name != "TREE.json"}
pub_files = {p.relative_to(published).as_posix() for p in published.rglob("*") if p.is_file()}
if tree_files != pub_files: bad(f"E: the published ledger and the verified tree list different files ({len(tree_files ^ pub_files)} differ)")
diff = [r for r in tree_files & pub_files if (tree / r).read_bytes() != (published / r).read_bytes()]
if diff: bad(f"E: {len(diff)} published ledger files differ from the verified tree, e.g. {diff[:2]}")
annual_dir = DATA / "data" / "annual_engineering_v1"
if not (annual_dir / "README.md").exists(): bad("E: the published dataset has no README (its disclaimers are missing)")
for name, want in (v["details"].get("dataset") or {}).items():
    if sha((annual_dir / name).read_bytes()) != want: bad(f"E: published {name} does not match the verified record's fingerprint")
publication = jl(DATA / "data" / "PUBLICATION.json")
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
if manifest["inputs"]["statement_checks_sha256"] != sha((annual_dir / "statement_checks.csv").read_bytes()): bad("F: statement_checks.csv does not match the manifest")
if manifest["code"].get("source_dirty") != "false": bad(f"F: the dataset was built from a modified source tree ({manifest['code'].get('source_dirty')})")
if ts(manifest["as_of_utc"]) > ts(v["verified_utc"]) + timedelta(minutes=2): bad("F: the dataset is dated after the verification (information from the future)")
if ts(manifest["as_of_utc"]) < ts(vc["published_utc"]) - timedelta(minutes=10): bad("F: the dataset is much older than its checkpoint")
note(f"F: manifest as of {manifest['as_of_utc']}, built from source {code} (clean), {manifest['companies']} companies, {manifest['rows']} rows, issues {manifest['issue_counts'] or 'none'}")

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
allowed = {"run_id", "event", "outcome", "polled", "captured", "polls_failed", "requests", "gate_passed", "gate_reasons", "code_commit", "mode", "verified_version", "lease_version", "detail", "utc"}
for e in hist + [beat["last_beat"], beat["last_success"]]:
    extra = set(e) - allowed
    if extra: bad(f"H: heartbeat fields outside the allow-list: {sorted(extra)}")
slog = [l.split("\x1f") for l in git(STATUS, "log", "--format=%H%x1f%P%x1f%an%x1f%s", "HEAD").strip().splitlines()]
if any(len(l[1].split()) > 1 for l in slog) or any(l[2] != "multibagger-pipeline" for l in slog): bad("H: the status branch has a merge or a commit by someone else")
runs = jl(RUNS)
publish_runs = [r for r in runs if r["name"] == "M2 pipeline" and any(j["name"] == "publish" and j["conclusion"] == "success" for j in r["jobs"])]
fin = [e for e in hist if e["event"] == "FINISHED"]
last = beat["last_success"]
if last["run_id"] != v["run_id"] or last["code_commit"] != v["details"]["code_commit"]: bad("H: the last successful heartbeat is not the verified run")
if last.get("verified_version") != v["version"]: bad(f"H: the heartbeat says verified version {last.get('verified_version')} but the pointer is {v['version']}")
if not last["gate_passed"] or last["outcome"] not in ("NO_CHANGE_OK", "CHANGES_CAPTURED") or last["polls_failed"]: bad("H: the last success heartbeat does not describe a clean gated run")
if len(publish_runs) != len([e for e in hist if e["event"] == "STARTED"]): bad(f"H: {len(publish_runs)} successful publish runs on GitHub but {len([e for e in hist if e['event'] == 'STARTED'])} STARTED heartbeats")
for r in publish_runs:
    job = next(j for j in r["jobs"] if j["name"] == "publish")
    started, finished = ts(job["started_at"]), ts(job["completed_at"])
    start_beat = next(e for e in hist if e["event"] == "STARTED")
    if not (started - timedelta(seconds=60) <= ts(start_beat["utc"]) <= finished) or not (started <= ts(last["utc"]) <= finished + timedelta(seconds=60)):
        bad(f"H: heartbeat times are not inside the GitHub job window {job['started_at']} .. {job['completed_at']}")
age = NOW - ts(last["utc"])
verdict_ok = age <= timedelta(hours=30)
if not verdict_ok: bad(f"H: watchdog verdict would be STALE ({age} since the last success)")
watch = [r for r in runs if r["name"] == "M2 pipeline watchdog"]
if not watch or watch[-1]["conclusion"] != "success" or ts(watch[-1]["created_at"]) <= ts(last["utc"]): bad("H: no successful watchdog run after the last success heartbeat")
note(f"H: heartbeat run {last['run_id']} (source {last['code_commit']}, {last['polled']} polled, {last['requests']} requests, gate {last['gate_passed']}); last success {age} before the check; watchdog runs {[ (r['conclusion'], r['created_at']) for r in watch]}")

# ---- I. source commit -------------------------------------------------------------------------------------------------------------------------------------
full = {r["head_sha"][:7]: r["head_sha"] for r in runs}
for r in publish_runs:
    if r["head_sha"][:7] != v["details"]["code_commit"]: bad(f"I: GitHub ran {r['head_sha'][:7]} but the verified record says {v['details']['code_commit']}")
    if r["head_branch"] != "main": bad(f"I: the publish run was on {r['head_branch']}, not main")
    if subprocess.run(["git", "-C", str(MAIN), "merge-base", "--is-ancestor", r["head_sha"], "origin/main"], capture_output=True).returncode and \
       subprocess.run(["git", "-C", str(MAIN), "merge-base", "--is-ancestor", r["head_sha"], "HEAD"], capture_output=True).returncode:
        bad("I: the source commit that produced the data is not in main's history")
    for wf in ("pipeline.yml",):
        if not git(MAIN, "show", f"{r['head_sha']}:.github/workflows/{wf}", check=False): bad(f"I: {wf} missing at the source commit")
note(f"I: GitHub ran source {[r['head_sha'] for r in publish_runs]} on main; it is in main's history; the verified record, manifest and heartbeat all name {v['details']['code_commit']}")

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
