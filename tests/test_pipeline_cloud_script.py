"""scripts/pipeline_cloud.py: bootstrap, dry-run (read-only), publish, preflight, source-version refusal, watchdog."""

import argparse
import importlib.util
import json
import sys
from datetime import timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import git_target as GT  # noqa: E402
import pipeline_engine as PE  # noqa: E402
import provenance  # noqa: E402
import sec_client  # noqa: E402
from fake_pipeline_sec import Env  # noqa: E402
from test_git_target import git  # noqa: E402
from test_publish_target import make_remote  # noqa: E402

spec = importlib.util.spec_from_file_location("pipeline_cloud", ROOT / "scripts" / "pipeline_cloud.py")
PC = importlib.util.module_from_spec(spec)
spec.loader.exec_module(PC)

PROV = provenance.Provenance(commit="abc1234", source_dirty=False, data_dirty=False)


@pytest.fixture(autouse=True)
def clean_faults():
    yield
    PE.FAULT = None


class Project:
    def __init__(self, tmp_path, monkeypatch):
        self.tmp = tmp_path
        self.env = Env(tmp_path / "env", n=3)
        self.remote = make_remote(tmp_path)
        monkeypatch.setattr(PC.active_universe, "load_active_universe", lambda root: self.env.universe)
        monkeypatch.setattr(sec_client, "fetch_bytes", lambda url: self.env.world.fetch(url))
        monkeypatch.setattr(PC, "now_utc", lambda: self.env.world.clock)
        monkeypatch.setattr(PC.provenance, "git_provenance", lambda root: PROV)
        monkeypatch.setattr(PC, "write_step_summary", lambda text: None)
        # a seeded ledger as the owner would have it locally
        self.env.run()
        self.annual = tmp_path / "annual"
        self.annual.mkdir()

    def args(self, command, **kw):
        base = dict(remote=self.remote, data_branch="data", status_branch="status/m2-pipeline", mode="dry-run", budget=400, expect_commit="abc1234",
                    ledger_dir=self.env.ledger_dir, evidence_dir=self.env.evidence_dir, annual_dir=self.annual, force_new_checkpoint=False, max_age_hours=30.0)
        base.update(kw)
        return argparse.Namespace(**base)

    def bootstrap(self, **kw):
        return PC.cmd_bootstrap(self.args("bootstrap", **kw))

    def run(self, **kw):
        return PC.cmd_run(self.args("run", **kw))

    def head(self, branch="data"):
        return git(self.remote, "rev-parse", branch).strip()

    def branches(self):
        return git(self.remote, "for-each-ref", "--format=%(refname:short)").split()


@pytest.fixture
def project(tmp_path, monkeypatch):
    return Project(tmp_path, monkeypatch)


def test_a_run_before_bootstrap_is_refused_before_anything_is_polled_or_written(project):
    head = project.head()
    calls = len(project.env.world.calls)
    assert project.run() == PC.EXIT_PREFLIGHT and project.run(mode="publish") == PC.EXIT_PREFLIGHT
    assert project.head() == head and len(project.env.world.calls) == calls


def test_bootstrap_publishes_all_referenced_evidence_and_the_seed_as_an_unverified_checkpoint(project, tmp_path):
    assert project.bootstrap() == PC.EXIT_OK
    target = GT.GitTarget(tmp_path / "audit", project.remote, "data")
    checkpoint = target.latest_checkpoint()
    assert checkpoint and target.latest_verified() is None and target.verify_published() == []
    assert target.verify_remote_evidence(checkpoint["evidence_sha256"]) == [] and len(checkpoint["evidence_sha256"]) >= 6
    assert project.bootstrap() == PC.EXIT_OK                               # a second bootstrap does nothing
    target.sync()
    assert target.latest_checkpoint()["version"] == checkpoint["version"]
    assert target.current_lease()["state"] == "released"                    # and the first one gave its lease back


def test_a_dry_run_runs_every_gate_but_changes_nothing_on_the_remote(project):
    project.bootstrap()
    heads = {b: project.head(b) for b in project.branches()}
    project.env.world.advance(days=1)
    cik = project.env.ciks[0]
    project.env.world.add_filing(cik, "Q-NEW", form="10-Q", filed="2026-12-02", accepted="2026-12-02T10:00:00.000Z", facts=[(3000, "2026-07-01", "2026-09-30")])
    code = project.run(mode="dry-run")
    assert code == PC.EXIT_OK
    assert {b: project.head(b) for b in project.branches()} == heads                      # no push of any kind, no new branch, no heartbeat


def test_publish_moves_the_pointer_writes_heartbeats_and_a_second_run_changes_nothing(project, tmp_path):
    project.bootstrap()
    assert project.run(mode="publish") == PC.EXIT_OK
    target = GT.GitTarget(tmp_path / "audit", project.remote, "data")
    verified = target.latest_verified()
    assert verified and verified["details"]["code_commit"] == "abc1234"
    beat = json.loads(git(project.remote, "show", "status/m2-pipeline:heartbeat.json"))
    assert beat["last_success"]["event"] == "FINISHED" and beat["last_success"]["gate_passed"] is True and beat["last_success"]["code_commit"] == "abc1234"
    project.env.world.advance(days=1)
    assert project.run(mode="publish") == PC.EXIT_OK
    assert GT.GitTarget(tmp_path / "audit2", project.remote, "data").latest_verified()["version"] == verified["version"]


def test_publish_refuses_a_different_source_version_and_says_so_on_the_status_branch(project):
    project.bootstrap()
    head = project.head()
    assert project.run(mode="publish", expect_commit="deadbee") == PC.EXIT_STOPPED
    assert project.head() == head
    beat = json.loads(git(project.remote, "show", "status/m2-pipeline:heartbeat.json"))
    assert beat["last_beat"]["event"] == "FAILED" and "must run" in beat["last_beat"]["detail"] and "last_success" not in beat


def test_publish_refuses_a_modified_source_tree(project, monkeypatch):
    project.bootstrap()
    monkeypatch.setattr(PC.provenance, "git_provenance", lambda root: provenance.Provenance(commit="abc1234", source_dirty=True, source_dirty_paths=["x.py"]))
    assert project.run(mode="publish") == PC.EXIT_STOPPED


def test_a_dry_run_stops_when_a_publisher_holds_a_live_lease(project, tmp_path):
    project.bootstrap()
    holder = GT.GitTarget(tmp_path / "holder", project.remote, "data")
    holder.acquire("a-live-publisher", project.env.world.clock, timedelta(hours=3))
    assert project.run(mode="dry-run") == PC.EXIT_STOPPED


def test_an_unhealthy_run_returns_failure_and_does_not_move_last_success(project):
    project.bootstrap()
    project.run(mode="publish")
    project.env.world.advance(days=1)
    project.env.world.fail(f"CIK{project.env.ciks[0]:010d}.json", exc=sec_client.SecError("HTTP 503"), times=9)
    assert project.run(mode="publish") == PC.EXIT_UNHEALTHY
    beat = json.loads(git(project.remote, "show", "status/m2-pipeline:heartbeat.json"))
    assert beat["last_beat"]["gate_passed"] is False and beat["last_success"]["utc"] != beat["last_beat"]["utc"]


def test_the_watchdog_reports_a_fresh_stale_or_missing_heartbeat(project):
    project.bootstrap()
    assert project.run(mode="publish") == PC.EXIT_OK
    assert PC.cmd_watchdog(project.args("watchdog")) == PC.EXIT_OK
    project.env.world.advance(hours=31)
    assert PC.cmd_watchdog(project.args("watchdog")) == PC.EXIT_UNHEALTHY
    assert PC.cmd_watchdog(project.args("watchdog", status_branch="status/never-written")) == PC.EXIT_UNHEALTHY


# ---------------------------------------------------------------------------------------------------------------
# bootstrap-local: no network, no credentials, one atomic publication later
# ---------------------------------------------------------------------------------------------------------------
import shutil  # noqa: E402
import subprocess  # noqa: E402


def make_repo(project, tmp_path, checked_out="main"):
    """A working repository like the owner's: `main` checked out, and a local DATA branch holding the seed ledger and the annual folder."""
    repo = tmp_path / "repo"
    repo.mkdir()
    run = lambda *a: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *a], cwd=repo, check=True, capture_output=True)  # noqa: E731
    run("init", "-q", "-b", "main")
    (repo / "README.md").write_text("code lives here")
    run("add", "-A"); run("commit", "-q", "-m", "main")
    run("checkout", "-q", "--orphan", "data"); run("rm", "-rq", "--cached", "."); shutil.rmtree(repo / "README.md", ignore_errors=True)
    shutil.copytree(project.env.ledger_dir, repo / "data" / "ledger_engineering_v1")
    (repo / "data" / "annual_engineering_v1").mkdir(parents=True)
    (repo / "data" / "annual_engineering_v1" / "README.md").write_text("draft")
    run("add", "-A", "-f"); run("commit", "-q", "-m", "seed")
    run("checkout", "-q", checked_out)
    return repo


def branches_of(repo):
    return subprocess.run(["git", "for-each-ref", "--format=%(refname:short)"], cwd=repo, capture_output=True, text=True).stdout.split()


def test_bootstrap_local_commits_the_checkpoint_and_all_evidence_locally_without_pushing_or_verifying(project, tmp_path):
    repo = make_repo(project, tmp_path)
    args = argparse.Namespace(repo_dir=repo, data_branch="data", evidence_dir=project.env.evidence_dir)
    before = subprocess.run(["git", "rev-parse", "data"], cwd=repo, capture_output=True, text=True).stdout.strip()
    assert PC.cmd_bootstrap_local(args) == PC.EXIT_OK
    after = subprocess.run(["git", "rev-parse", "data"], cwd=repo, capture_output=True, text=True).stdout.strip()
    assert after != before and subprocess.run(["git", "merge-base", "--is-ancestor", before, after], cwd=repo).returncode == 0     # a pure fast-forward
    names = subprocess.run(["git", "ls-tree", "-r", "--name-only", "data"], cwd=repo, capture_output=True, text=True).stdout.splitlines()
    assert any(n.startswith("pipeline/evidence/blobs/") for n in names) and any(n.startswith("pipeline/checkpoints/") for n in names)
    assert not any(n.startswith("pipeline/verified/") for n in names) and "data/PUBLICATION.json" not in names          # NEVER verified by a bootstrap
    assert branches_of(repo) == ["data", "main"]                                                                       # no remote, nothing pushed, no new branch
    target = GT.GitTarget(tmp_path / "audit", str(repo), "data")                                                     # the checkpoint and evidence verify as a unit
    assert target.latest_checkpoint() and target.latest_verified() is None and target.verify_published() == []
    assert target.verify_remote_evidence(target.latest_checkpoint()["evidence_sha256"]) == []


def test_after_bootstrap_local_a_dry_run_changes_nothing_and_the_first_verified_record_comes_only_from_a_gated_publish_run(project, tmp_path):
    repo = make_repo(project, tmp_path)
    assert PC.cmd_bootstrap_local(argparse.Namespace(repo_dir=repo, data_branch="data", evidence_dir=project.env.evidence_dir)) == PC.EXIT_OK
    head = lambda: subprocess.run(["git", "rev-parse", "data"], cwd=repo, capture_output=True, text=True).stdout.strip()  # noqa: E731
    bootstrapped = head()
    assert PC.cmd_run(project.args("run", remote=str(repo), mode="dry-run")) == PC.EXIT_OK
    assert head() == bootstrapped                                                      # a dry run never writes
    assert PC.cmd_run(project.args("run", remote=str(repo), mode="publish")) == PC.EXIT_OK
    names = subprocess.run(["git", "ls-tree", "-r", "--name-only", "data"], cwd=repo, capture_output=True, text=True).stdout.splitlines()
    assert any(n.startswith("pipeline/verified/") for n in names) and "data/PUBLICATION.json" in names


def test_bootstrap_local_refuses_the_checked_out_branch_a_missing_branch_and_a_second_run(project, tmp_path):
    repo = make_repo(project, tmp_path, checked_out="data")
    assert PC.cmd_bootstrap_local(argparse.Namespace(repo_dir=repo, data_branch="data", evidence_dir=project.env.evidence_dir)) == PC.EXIT_PREFLIGHT
    subprocess.run(["git", "checkout", "-q", "main"], cwd=repo, check=True, capture_output=True)
    assert PC.cmd_bootstrap_local(argparse.Namespace(repo_dir=repo, data_branch="nope", evidence_dir=project.env.evidence_dir)) == PC.EXIT_PREFLIGHT
    assert PC.cmd_bootstrap_local(argparse.Namespace(repo_dir=repo, data_branch="data", evidence_dir=project.env.evidence_dir)) == PC.EXIT_OK
    head = subprocess.run(["git", "rev-parse", "data"], cwd=repo, capture_output=True, text=True).stdout.strip()
    assert PC.cmd_bootstrap_local(argparse.Namespace(repo_dir=repo, data_branch="data", evidence_dir=project.env.evidence_dir)) == PC.EXIT_OK
    assert subprocess.run(["git", "rev-parse", "data"], cwd=repo, capture_output=True, text=True).stdout.strip() == head      # already bootstrapped: no change


def test_bootstrap_local_stops_and_changes_nothing_when_evidence_is_missing(project, tmp_path):
    repo = make_repo(project, tmp_path)
    empty = tmp_path / "empty_evidence"
    empty.mkdir()
    before = subprocess.run(["git", "rev-parse", "data"], cwd=repo, capture_output=True, text=True).stdout.strip()
    # the seed is now verified against the local evidence BEFORE anything is published, so missing evidence is a clean refusal (it used to fail later, inside the publication)
    assert PC.cmd_bootstrap_local(argparse.Namespace(repo_dir=repo, data_branch="data", evidence_dir=empty)) == PC.EXIT_PREFLIGHT
    assert subprocess.run(["git", "rev-parse", "data"], cwd=repo, capture_output=True, text=True).stdout.strip() == before
