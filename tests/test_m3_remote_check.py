"""The REAL independent remote checker (verification/m3_independent_remote_check.py) run on fresh clones after a simulated M3 cutover: bootstrap, a first publish, an
idempotent second publish, an M2 run of the same workflow in between, and the watchdog. Codex (2026-12-04) found that the script could not verify a valid M3 publication
(wrong dataset folder, the seed-notice commit, the heartbeat's `ledger` field, the latest healthy run taken for the publisher); the 2026-12-02 rehearsal had not run it."""

import json
import os
import shutil
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import provenance  # noqa: E402
from test_cutover import M3_DATA, M3_STATUS, cutover, m3_args  # noqa: E402,F401  (cutover is a fixture)
from test_git_target import git  # noqa: E402
from test_pipeline_cloud_script import PC  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
CHECKER = ROOT / "verification" / "m3_independent_remote_check.py"
T = "%Y-%m-%dT%H:%M:%SZ"


def main_repo(tmp_path, qpolicy):
    """A stand-in for the main branch: the workflow and both policy files at the source commit the pipeline reports."""
    repo = tmp_path / "main"
    (repo / ".github" / "workflows").mkdir(parents=True)
    (repo / "config").mkdir()
    shutil.copyfile(ROOT / ".github" / "workflows" / "pipeline.yml", repo / ".github" / "workflows" / "pipeline.yml")
    shutil.copyfile(ROOT / "config" / "freshness_policy.json", repo / "config" / "freshness_policy.json")
    shutil.copyfile(qpolicy, repo / "config" / "quarterly_freshness_policy.json")
    env = dict(os.environ, GIT_AUTHOR_NAME="owner", GIT_AUTHOR_EMAIL="o@example.invalid", GIT_COMMITTER_NAME="owner", GIT_COMMITTER_EMAIL="o@example.invalid")
    for cmd in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "-m", "source"]):
        subprocess.run(["git", *cmd], cwd=repo, check=True, env=env, capture_output=True)
    return repo, subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


def job(run_id, sha, at, name="M2 pipeline", conclusion="success", ledger="m3", attempt=1):
    return {"id": run_id, "name": name, "display_title": f"M2 pipeline: publish, ledger {ledger}", "run_attempt": attempt, "head_sha": sha, "head_branch": "main",
            "conclusion": conclusion, "created_at": (at - timedelta(minutes=2)).strftime(T),
            "jobs": [{"name": "publish", "conclusion": conclusion, "started_at": (at - timedelta(minutes=1)).strftime(T), "completed_at": (at + timedelta(minutes=1)).strftime(T)}]}


def clone(remote, branch, dest):
    subprocess.run(["git", "clone", "-q", "--branch", branch, "--single-branch", str(remote), str(dest)], check=True, capture_output=True)
    return dest


def run_checker(tmp_path, data, status, main, runs, now):
    (tmp_path / "runs.json").write_text(json.dumps(runs))
    env = dict(os.environ, LEDGER_FOLDER="ledger_engineering_v2", KNOWN_COMMITS="", FIRST_PUBLISHED="")
    proc = subprocess.run([sys.executable, "-I", str(CHECKER), str(data), str(status), str(main), str(tmp_path / "runs.json"), now.strftime(T)],
                          capture_output=True, text=True, env=env)
    assert proc.stdout, proc.stderr[-2000:]
    return proc.returncode, json.loads(proc.stdout)


def test_the_remote_checker_verifies_a_real_m3_cutover_and_rejects_the_inherited_m2_record(cutover, tmp_path, monkeypatch):
    p = cutover
    repo, sha = main_repo(tmp_path, PC.LM.MODES["m3"].quarterly_policy)
    monkeypatch.setattr(PC.provenance, "git_provenance", lambda root: provenance.Provenance(commit=sha[:7], source_dirty=False, data_dirty=False))
    assert PC.cmd_bootstrap(m3_args(p, "bootstrap")) == PC.EXIT_OK
    runs = []
    p.env.world.advance(days=1)
    first = p.env.world.clock
    monkeypatch.setenv("GITHUB_RUN_ID", "1")
    assert PC.cmd_run(m3_args(p, mode="publish", expect_commit=sha[:7])) == PC.EXIT_OK                          # the first M3 publication
    runs.append(job(1, sha, first))
    p.env.world.advance(hours=6)
    runs.append(job(2, sha, p.env.world.clock, ledger="m2"))                                # an M2 run of the same workflow: no heartbeat on the M3 status branch
    monkeypatch.setenv("GITHUB_RUN_ID", "2")
    assert PC.cmd_run(p.args("run", ledger="m2", mode="publish", expect_commit=sha[:7])) == PC.EXIT_OK
    p.env.world.advance(hours=6)
    second = p.env.world.clock
    monkeypatch.setenv("GITHUB_RUN_ID", "1")                                                        # a RE-RUN of GitHub run 1: same id, attempt 2 (Codex cycle 2)
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    assert PC.cmd_run(m3_args(p, mode="publish", expect_commit=sha[:7])) == PC.EXIT_OK                          # nothing changed: nothing republished
    monkeypatch.delenv("GITHUB_RUN_ATTEMPT")
    runs.append(job(1, sha, second, attempt=2))
    runs.append({"id": 4, "name": "M2 pipeline watchdog", "head_sha": sha, "head_branch": "main", "conclusion": "success",
                 "created_at": (second + timedelta(minutes=30)).strftime(T), "jobs": []})
    data = clone(p.remote, M3_DATA, tmp_path / "data")
    status = clone(p.remote, M3_STATUS, tmp_path / "status")
    record = json.loads((data / "data" / "PUBLICATION.json").read_text())
    beat = json.loads((status / "heartbeat.json").read_text())
    assert beat["last_success"]["run_id"] != record["run_id"]                               # the latest healthy run is NOT the publisher (the old script's assumption)
    code, report = run_checker(tmp_path, data, status, repo, runs, second + timedelta(hours=1))
    assert code == 0 and report["problems"] == [], report["problems"]
    assert any("1 runs of the other ledger" in n for n in report["notes"]) and report["warnings"] == []
    # the inherited M2 record (no folders) is never accepted as an M3 publication
    (data / "data" / "PUBLICATION.json").write_text(json.dumps({k: v for k, v in record.items() if k != "folders"}))
    code, report = run_checker(tmp_path, data, status, repo, runs, second + timedelta(hours=1))
    assert code == 1 and any("not an M3 publication" in x for x in report["problems"])
    (data / "data" / "PUBLICATION.json").write_text(json.dumps(record))
    # binding by GitHub run id, both directions (Codex cycle 1: timestamps alone could credit the wrong job)
    code, report = run_checker(tmp_path, data, status, repo, [r for r in runs if not (r["id"] == 1 and r.get("run_attempt") == 2)], second + timedelta(hours=1))
    assert code == 1 and any("names GitHub run 1 attempt 2, which is not in the run list" in x for x in report["problems"])
    failed = [dict(r, jobs=[dict(r["jobs"][0], conclusion="failure")]) if (r["id"], r.get("run_attempt")) == (1, 1) else r for r in runs]
    code, report = run_checker(tmp_path, data, status, repo, failed, second + timedelta(hours=1))
    assert code == 0 and any("concluded failure" in w for w in report["warnings"])           # after FINISHED: run health, not a publication fault (cycle 3)
    relabelled = [dict(r, display_title="M2 pipeline: publish, ledger m2") if (r["id"], r.get("run_attempt")) == (1, 1) else r for r in runs]      # an M2 run offered as evidence for M3
    code, report = run_checker(tmp_path, data, status, repo, relabelled, second + timedelta(hours=1))
    assert code == 1 and any("is not an M2-pipeline run of ledger m3" in x for x in report["problems"])
    orphan = runs + [job(9, sha, second + timedelta(hours=2))]                                     # an M3 publish job that left no heartbeat
    code, report = run_checker(tmp_path, data, status, repo, orphan, second + timedelta(hours=3))
    assert code == 1 and any("GitHub run 9 attempt 1 published ledger m3 successfully but left no heartbeat" in x for x in report["problems"])
    overlapping = [dict(r, jobs=[dict(r["jobs"][0], started_at=(first - timedelta(hours=1)).strftime(T), completed_at=(second + timedelta(hours=1)).strftime(T))]) if r["id"] == 2 else r for r in runs]
    code, report = run_checker(tmp_path, data, status, repo, overlapping, second + timedelta(hours=1))
    assert code == 0, report["problems"]                                                          # a long, overlapping job of the OTHER ledger is no longer confusing
    # a run that failed right after its atomic verified push (no FINISHED heartbeat): a WARNING about run health, not a failed publication (Codex cycle 1)
    never = tmp_path / "status-never"                         # a status branch whose history NEVER held the publisher's FINISHED (deleting it from the working copy
    shutil.copytree(status, never, ignore=shutil.ignore_patterns(".git"))   # only looks like rotation: the checker then finds it in git history)
    hist_path = never / "history.jsonl"
    hist_path.write_text("\n".join(l for l in hist_path.read_text().splitlines() if not ('"FINISHED"' in l and record["run_id"] in l)) + "\n")
    ident = ["-c", "user.name=multibagger-pipeline", "-c", "user.email=pipeline@users.noreply.github.com"]
    for cmd in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "heartbeat"]):
        subprocess.run(["git", *ident, *cmd], cwd=never, check=True, capture_output=True)
    code, report = run_checker(tmp_path, data, never, repo, runs, second + timedelta(hours=1))
    assert code == 0 and any("has no FINISHED heartbeat" in w for w in report["warnings"]), report
    # the publication's file inventory and scope (Codex cycle 1)
    fresh = data / "data" / "quarterly_engineering_v1" / "freshness.csv"
    keep = fresh.read_bytes()
    fresh.unlink()
    code, report = run_checker(tmp_path, data, status, repo, runs, second + timedelta(hours=1))
    assert code == 1 and any("quarterly dataset is incomplete" in x for x in report["problems"])
    fresh.write_bytes(keep)
    # a quarterly file changed after verification
    q = data / "data" / "quarterly_engineering_v1" / "quarterly.csv"
    q.write_text(q.read_text() + "\n")
    code, report = run_checker(tmp_path, data, status, repo, runs, second + timedelta(hours=1))
    assert code == 1 and any("quarterly/quarterly.csv does not match" in x for x in report["problems"])


def test_recovery_restore_local_puts_an_earlier_verified_version_back_and_the_remote_checker_verifies_it(cutover, tmp_path, monkeypatch):
    """Codex finding (2026-12-04): section 4 had no way to undo a gate-passed bad publication. `restore-local` appends a verified record that puts an earlier version
    back (same checkpoint, byte-identical published data), offline, as one fast-forward the owner pushes; the independent remote check then verifies it."""
    import argparse
    p = cutover
    repo, sha = main_repo(tmp_path, PC.LM.MODES["m3"].quarterly_policy)
    monkeypatch.setattr(PC.provenance, "git_provenance", lambda root: provenance.Provenance(commit=sha[:7], source_dirty=False, data_dirty=False))
    assert PC.cmd_bootstrap(m3_args(p, "bootstrap")) == PC.EXIT_OK
    p.env.world.advance(days=1)
    good_at = p.env.world.clock
    monkeypatch.setenv("GITHUB_RUN_ID", "1")
    assert PC.cmd_run(m3_args(p, mode="publish", expect_commit=sha[:7])) == PC.EXIT_OK            # v2: the good publication
    good = {n: git(p.remote, "show", f"{M3_DATA}:data/{n}") for n in ("quarterly_engineering_v1/quarterly.csv", "annual_engineering_v1/annual.csv")}
    cik = p.env.ciks[0]
    p.env.world.add_filing(cik, f"Q4-{cik}", form="10-Q", filed="2026-12-02", report="2026-10-31", accepted="2026-12-02T12:00:00.000Z", facts=[(999, "2026-08-01", "2026-10-31")])
    p.env.world.advance(days=2)
    bad_at = p.env.world.clock
    monkeypatch.setenv("GITHUB_RUN_ID", "2")
    assert PC.cmd_run(m3_args(p, mode="publish", expect_commit=sha[:7])) == PC.EXIT_OK            # v3: suppose this one is wrong
    assert json.loads(git(p.remote, "show", f"{M3_DATA}:data/PUBLICATION.json"))["verified_version"] == 3
    m2_heads = {b: p.head(b) for b in ("data", "status/m2-pipeline")}
    # a writer that was CANCELLED: its lease stays held (Codex cycle 1: restore used acquire(), which never takes over an expired, unreleased lease)
    import git_target as GT
    GT.GitTarget(tmp_path / "cancelled", p.remote, M3_DATA, layout=PC.LM.MODES["m3"].layout).acquire("publish-cancelled", p.env.world.clock, timedelta(hours=3))
    def fresh_owner_clone(name):
        local = tmp_path / name
        subprocess.run(["git", "clone", "-q", str(p.remote), str(local)], check=True, capture_output=True)
        subprocess.run(["git", "branch", "-q", M3_DATA, f"origin/{M3_DATA}"], cwd=local, check=True, capture_output=True)
        return local
    live = fresh_owner_clone("owner-live")
    assert PC.cmd_restore_local(argparse.Namespace(repo_dir=live, data_branch="", ledger="m3", to_version=2, reason="too early")) == PC.EXIT_PREFLIGHT   # still live: refused
    p.env.world.advance(hours=4)                                                                      # the cancelled writer's lease has expired, unreleased
    # the owner's machine: a full clone, main checked out
    local = tmp_path / "owner"
    subprocess.run(["git", "clone", "-q", str(p.remote), str(local)], check=True, capture_output=True)
    subprocess.run(["git", "branch", "-q", M3_DATA, f"origin/{M3_DATA}"], cwd=local, check=True, capture_output=True)
    ns = lambda **kw: argparse.Namespace(**dict(dict(repo_dir=local, data_branch="", ledger="m3", to_version=2, reason="v3 published a wrong quarter"), **kw))  # noqa: E731
    assert PC.cmd_restore_local(ns(to_version=3)) == PC.EXIT_PREFLIGHT                         # not EARLIER than the latest
    assert PC.cmd_restore_local(ns(to_version=9)) == PC.EXIT_PREFLIGHT                         # not on the branch
    assert PC.cmd_restore_local(ns(reason=" ")) == PC.EXIT_PREFLIGHT                           # a reason is required
    assert PC.cmd_restore_local(ns(to_version=1)) == PC.EXIT_PREFLIGHT                         # v1 is the M2 record the M3 branch inherited: never restored as M3
    p.env.world.advance(hours=1)
    assert PC.cmd_restore_local(ns()) == PC.EXIT_OK
    pushed = subprocess.run(["git", "push", "-q", "origin", f"{M3_DATA}:{M3_DATA}"], cwd=local, capture_output=True, text=True)   # GitHub Desktop: a plain push
    assert pushed.returncode == 0, pushed.stderr
    record = json.loads(git(p.remote, "show", f"{M3_DATA}:data/PUBLICATION.json"))
    assert (record["verified_version"], record["restored_from_version"]) == (4, 2)
    assert {n: git(p.remote, "show", f"{M3_DATA}:data/{n}") for n in good} == good                    # byte-identical to what v2 published
    assert {b: p.head(b) for b in m2_heads} == m2_heads                                                # M2 untouched
    runs = [job(1, sha, good_at), job(2, sha, bad_at),
            {"id": 3, "name": "M2 pipeline watchdog", "head_sha": sha, "head_branch": "main", "conclusion": "success",
             "created_at": (bad_at + timedelta(minutes=30)).strftime(T), "jobs": []}]
    data = clone(p.remote, M3_DATA, tmp_path / "data")
    status = clone(p.remote, M3_STATUS, tmp_path / "status")
    code, report = run_checker(tmp_path, data, status, repo, runs, bad_at + timedelta(hours=2))
    assert code == 0 and report["problems"] == [], report["problems"]
    assert any("RESTORES v2 (replacing v3)" in n for n in report["notes"])
    # a pushed restore cannot be faked: a record that claims to restore v2 but serves other data fails
    q = data / "data" / "quarterly_engineering_v1" / "quarterly.csv"
    keep = q.read_bytes()
    q.write_text(q.read_text() + "\n")
    code, report = run_checker(tmp_path, data, status, repo, runs, bad_at + timedelta(hours=2))
    assert code == 1
    q.write_bytes(keep)
    # nor one that claims to replace a version other than the one immediately before it (Codex cycle 1)
    rec = data / "pipeline" / "verified" / "000004.json"
    forged = json.loads(rec.read_text())
    forged["details"]["replaced_version"] = 2
    rec.write_text(json.dumps(forged))
    code, report = run_checker(tmp_path, data, status, repo, runs, bad_at + timedelta(hours=2))
    assert code == 1 and any("restore record v4 does not match" in x for x in report["problems"])
    # a restore OF a restore (Codex cycle 2): v5 is bad again, v6 puts v4 (= v2) back; the chain leads to v2's publishing run
    cik2 = p.env.ciks[1]
    p.env.world.add_filing(cik2, f"Q4-{cik2}", form="10-Q", filed="2026-12-05", report="2026-10-31", accepted="2026-12-05T12:00:00.000Z", facts=[(555, "2026-08-01", "2026-10-31")])
    p.env.world.advance(days=3)
    worse_at = p.env.world.clock
    monkeypatch.setenv("GITHUB_RUN_ID", "5")
    assert PC.cmd_run(m3_args(p, mode="publish", expect_commit=sha[:7])) == PC.EXIT_OK
    assert json.loads(git(p.remote, "show", f"{M3_DATA}:data/PUBLICATION.json"))["verified_version"] == 5
    again = fresh_owner_clone("owner-again")
    p.env.world.advance(hours=1)
    assert PC.cmd_restore_local(argparse.Namespace(repo_dir=again, data_branch="", ledger="m3", to_version=4, reason="v5 wrong as well")) == PC.EXIT_OK
    assert subprocess.run(["git", "push", "-q", "origin", f"{M3_DATA}:{M3_DATA}"], cwd=again, capture_output=True).returncode == 0
    assert {n: git(p.remote, "show", f"{M3_DATA}:data/{n}") for n in good} == good
    runs2 = runs[:2] + [job(5, sha, worse_at), {"id": 6, "name": "M2 pipeline watchdog", "head_sha": sha, "head_branch": "main", "conclusion": "success",
                                                 "created_at": (worse_at + timedelta(minutes=30)).strftime(T), "jobs": []}]
    data2 = clone(p.remote, M3_DATA, tmp_path / "data2")
    status2 = clone(p.remote, M3_STATUS, tmp_path / "status2")
    code, report = run_checker(tmp_path, data2, status2, repo, runs2, worse_at + timedelta(hours=2))
    assert code == 0 and report["problems"] == [], report["problems"]
    assert any("RESTORES v4" in n for n in report["notes"]) and any("RESTORES v2" in n for n in report["notes"])


def test_regression_a_first_publication_cancelled_after_its_verified_push_is_sound_with_warnings(cutover, tmp_path, monkeypatch):
    """Codex cycle 2: with no success heartbeat yet the checker crashed, and the lease the cancelled run left held was reported as a publication fault."""
    p = cutover
    repo, sha = main_repo(tmp_path, PC.LM.MODES["m3"].quarterly_policy)
    monkeypatch.setattr(PC.provenance, "git_provenance", lambda root: provenance.Provenance(commit=sha[:7], source_dirty=False, data_dirty=False))
    assert PC.cmd_bootstrap(m3_args(p, "bootstrap")) == PC.EXIT_OK
    p.env.world.advance(days=1)
    at = p.env.world.clock
    monkeypatch.setenv("GITHUB_RUN_ID", "1")
    assert PC.cmd_run(m3_args(p, mode="publish", expect_commit=sha[:7])) == PC.EXIT_OK
    data = clone(p.remote, M3_DATA, tmp_path / "data")
    status = clone(p.remote, M3_STATUS, tmp_path / "status")
    # what a cancellation right after the verified push leaves: only the STARTED heartbeat, and a lease still held
    hist = [l for l in (status / "history.jsonl").read_text().splitlines() if '"STARTED"' in l]
    (status / "history.jsonl").write_text("\n".join(hist) + "\n")
    (status / "heartbeat.json").write_text(json.dumps({"last_beat": json.loads(hist[-1])}))
    leases = sorted((data / "pipeline" / "lease").glob("*.json"))
    last = json.loads(leases[-1].read_text())
    held = dict(last, version=last["version"] + 1, holder="publish-cancelled", state="held", acquired_utc=at.strftime(T), expires_utc=(at + timedelta(hours=3)).strftime(T), takeover_of=None)
    (data / "pipeline" / "lease" / f"{held['version']:06d}.json").write_text(json.dumps(held))
    ident = ["-c", "user.name=multibagger-pipeline", "-c", "user.email=pipeline@users.noreply.github.com"]
    for repo_dir, msg in ((data, f"lease v{held['version']} acquired by publish-cancelled"), (status, "heartbeat")):
        subprocess.run(["git", *ident, "add", "-A"], cwd=repo_dir, check=True, capture_output=True)
        subprocess.run(["git", *ident, "commit", "-q", "-m", msg], cwd=repo_dir, check=True, capture_output=True)
    runs = [job(1, sha, at, conclusion="cancelled")]
    code, report = run_checker(tmp_path, data, status, repo, runs, at + timedelta(hours=1))
    assert code == 0, report["problems"]
    assert any("no successful run is recorded" in w for w in report["warnings"]) and any("is held, not released" in w for w in report["warnings"])


def test_regression_a_job_cancelled_after_finished_and_a_rotated_publisher_heartbeat_are_sound(cutover, tmp_path, monkeypatch):
    """Codex cycle 3: (a) a job cancelled AFTER its FINISHED heartbeat failed the audit; (b) once history.jsonl rotated past the publisher (500 events), a sound
    publication (for example one a restore points back to) failed. Both are run-health facts, not publication faults."""
    p = cutover
    repo, sha = main_repo(tmp_path, PC.LM.MODES["m3"].quarterly_policy)
    monkeypatch.setattr(PC.provenance, "git_provenance", lambda root: provenance.Provenance(commit=sha[:7], source_dirty=False, data_dirty=False))
    assert PC.cmd_bootstrap(m3_args(p, "bootstrap")) == PC.EXIT_OK
    p.env.world.advance(days=1)
    first = p.env.world.clock
    monkeypatch.setenv("GITHUB_RUN_ID", "1")
    assert PC.cmd_run(m3_args(p, mode="publish", expect_commit=sha[:7])) == PC.EXIT_OK
    p.env.world.advance(hours=6)
    later = p.env.world.clock
    monkeypatch.setenv("GITHUB_RUN_ID", "2")
    assert PC.cmd_run(m3_args(p, mode="publish", expect_commit=sha[:7])) == PC.EXIT_OK          # nothing changed
    runs = [job(1, sha, first, conclusion="cancelled"), job(2, sha, later),
            {"id": 3, "name": "M2 pipeline watchdog", "head_sha": sha, "head_branch": "main", "conclusion": "success", "created_at": (later + timedelta(minutes=30)).strftime(T), "jobs": []}]
    data = clone(p.remote, M3_DATA, tmp_path / "data")
    status = clone(p.remote, M3_STATUS, tmp_path / "status")
    code, report = run_checker(tmp_path, data, status, repo, runs, later + timedelta(hours=1))
    assert code == 0 and any("concluded cancelled" in w for w in report["warnings"]), report
    # (b) the publisher's heartbeats rotate out of history.jsonl; they remain in the branch's git history
    record = json.loads((data / "data" / "PUBLICATION.json").read_text())
    lines = [l for l in (status / "history.jsonl").read_text().splitlines() if record["run_id"] not in l]
    (status / "history.jsonl").write_text("\n".join(lines) + "\n")
    ident = ["-c", "user.name=multibagger-pipeline", "-c", "user.email=pipeline@users.noreply.github.com"]
    subprocess.run(["git", *ident, "commit", "-qam", "heartbeat rotation"], cwd=status, check=True, capture_output=True)
    code, report = run_checker(tmp_path, data, status, repo, runs, later + timedelta(hours=1))
    assert code == 0, report["problems"]
    assert any("rotated out of history.jsonl" in n for n in report["notes"])
