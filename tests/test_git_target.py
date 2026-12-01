"""The git publish target against a bare repository standing in for GitHub: races, expired writers, evidence-before-ledger, runner loss, history."""

import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import git_target as GT  # noqa: E402
import ledger  # noqa: E402
import ledger_journal as J  # noqa: E402
import publish_target as PT  # noqa: E402
from test_publish_target import make_remote  # noqa: E402

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
TTL = timedelta(hours=3)


def git(remote, *args):
    return subprocess.run(["git", "--git-dir", remote, *args], capture_output=True, text=True, check=True).stdout


class World:
    def __init__(self, tmp_path):
        self.tmp = tmp_path
        self.remote = make_remote(tmp_path)
        self.evidence = tmp_path / "evidence"
        self.shas = [ledger.store_blob(self.evidence, f"raw SEC bytes {i}".encode()) for i in range(5)]
        self.ledger, self.state = tmp_path / "ledger", tmp_path / "state"
        J.run_transaction(self.ledger, "t1", [(self.ledger / "a.csv", ["id", "v"], [{"id": "1", "v": "x"}])], self.evidence, self.shas[:1], now=lambda: T0)
        self.state.mkdir()
        (self.state / "company_state.json").write_text("{}")
        self.n = 0

    def clone(self, **kw):
        self.n += 1
        return GT.GitTarget(self.tmp / f"clone{self.n}", self.remote, "data", **kw)

    def commits(self):
        return int(git(self.remote, "rev-list", "--count", "data").strip())


@pytest.fixture
def w(tmp_path):
    return World(tmp_path)


def test_a_writer_who_fetched_before_a_competitor_pushed_is_rejected_not_merged(w):
    a, b = w.clone(), w.clone()
    b.sync = lambda: None                                   # b works from a copy that is now stale
    a.acquire("A", T0, TTL)
    with pytest.raises(PT.LeaseHeld, match="competing"):
        b.acquire("B", T0, TTL)
    assert json.loads(git(w.remote, "show", "data:pipeline/lease/000001.json"))["holder"] == "A"
    assert git(w.remote, "ls-tree", "--name-only", "data:pipeline/lease/").split() == ["000001.json"]            # b's version 1 never reached the remote


def test_an_expired_writer_that_resumes_with_a_stale_copy_cannot_publish_after_a_takeover(w):
    a = w.clone()
    fence_a = a.acquire("A", T0, TTL)
    later = T0 + timedelta(hours=4)
    b = w.clone()
    fence_b = b.takeover("B", later, TTL)
    assert fence_b.version == fence_a.version + 1
    a.sync = lambda: None                                   # A "wakes up" from a pause and does not refresh
    with pytest.raises(PT.LeaseLost, match="lost the race"):
        a.put_evidence(fence_a, T0 + timedelta(minutes=1), w.evidence, w.shas[:2])             # its own clock says the lease is live; the branch says no
    assert not any(w.shas[1] in line for line in git(w.remote, "ls-tree", "-r", "--name-only", "data").splitlines())


def test_an_expired_writer_that_refreshes_is_refused_by_the_current_lease_check(w):
    a = w.clone()
    fence_a = a.acquire("A", T0, TTL)
    w.clone().takeover("B", T0 + timedelta(hours=4), TTL)
    with pytest.raises(PT.LeaseLost, match="current lease"):
        a.put_evidence(fence_a, T0 + timedelta(minutes=1), w.evidence, w.shas[:1])
    with pytest.raises(PT.LeaseLost):
        a.advance_verified(fence_a, T0 + timedelta(minutes=1), 1, {})


def test_nothing_is_ever_force_pushed_and_history_stays_linear(w):
    a = w.clone()
    fence = a.acquire("A", T0, TTL)
    a.put_evidence(fence, T0, w.evidence, w.shas)
    ck = a.put_checkpoint(fence, T0, w.ledger, w.state, "A", w.shas[:1])
    a.advance_verified(fence, T0, ck["version"], {"run_id": "A"})
    a.release(fence, T0)
    log = git(w.remote, "log", "--format=%H %P", "data").strip().splitlines()
    assert all(len(line.split()) <= 2 for line in log)                     # no merge commits
    first_parent = git(w.remote, "rev-list", "--first-parent", "data").split()
    assert len(first_parent) == len(log)                                   # the whole history is one line
    assert w.commits() == len(log) >= 5


def test_a_human_commit_to_the_branch_invalidates_a_running_writer_instead_of_being_overwritten(w):
    a = w.clone()
    fence = a.acquire("A", T0, TTL)
    human = w.clone()
    (human.workdir / "NOTE.md").write_text("a person edited the branch")
    human._push("manual edit")
    a.sync = lambda: None
    with pytest.raises(PT.LeaseLost):
        a.put_evidence(fence, T0, w.evidence, w.shas[:2])
    assert (git(w.remote, "show", "data:NOTE.md")) == "a person edited the branch"


def test_a_checkpoint_is_refused_unless_its_evidence_is_already_on_the_remote(w):
    a = w.clone()
    fence = a.acquire("A", T0, TTL)
    ledger.store_blob(a.root / "evidence", b"only local")          # placed in the working copy but never pushed
    blob = ledger.store_blob(w.evidence, b"only local")
    a._blob(blob).parent.mkdir(parents=True, exist_ok=True)
    a._blob(blob).write_bytes(ledger.compress(b"only local"))
    with pytest.raises(PT.TargetError, match="BEFORE"):
        a.put_checkpoint(fence, T0, w.ledger, w.state, "A", [blob])
    assert a.verify_remote_evidence([blob]) == [f"{blob[:12]}: missing from the branch"]
    a.put_evidence(fence, T0, w.evidence, [blob])
    assert a.verify_remote_evidence([blob]) == []
    assert a.put_checkpoint(fence, T0, w.ledger, w.state, "A", [blob])["evidence_sha256"] == [blob]


def test_evidence_goes_in_batches_and_the_fence_is_rechecked_before_each(w, monkeypatch):
    monkeypatch.setattr(GT, "EVIDENCE_BATCH", 2)
    a = w.clone()
    fence = a.acquire("A", T0, TTL)
    before = w.commits()
    assert a.put_evidence(fence, T0, w.evidence, w.shas) == 5
    assert w.commits() == before + 3                                       # 2 + 2 + 1
    assert a.put_evidence(fence, T0, w.evidence, w.shas) == 0              # content-addressed: nothing is copied twice

    b = w.clone()
    b.acquire_or_takeover("B", T0 + timedelta(hours=4), TTL)     # takeover lands between A's batches
    extra = [ledger.store_blob(w.evidence, f"more {i}".encode()) for i in range(4)]
    with pytest.raises(PT.LeaseLost):
        a.put_evidence(fence, T0 + timedelta(minutes=2), w.evidence, extra)
    assert not any(e[:12] in " ".join(git(w.remote, "ls-tree", "-r", "--name-only", "data").splitlines()) for e in extra)


def test_runner_loss_a_fresh_machine_restores_ledger_state_and_evidence_from_the_branch(w, tmp_path):
    a = w.clone()
    fence = a.acquire("A", T0, TTL)
    a.put_evidence(fence, T0, w.evidence, w.shas)
    ck = a.put_checkpoint(fence, T0, w.ledger, w.state, "A", w.shas)
    a.advance_verified(fence, T0, ck["version"], {})
    # the runner is gone: nothing but the remote survives
    fresh = GT.GitTarget(tmp_path / "newrunner", w.remote, "data")
    assert fresh.verify_published() == [] and fresh.latest_verified()["checkpoint_version"] == ck["version"]
    new_ledger, new_state, new_evidence = tmp_path / "n_ledger", tmp_path / "n_state", tmp_path / "n_evidence"
    fresh.restore_checkpoint(fresh.latest_checkpoint(), new_ledger, new_state)
    assert (new_ledger / "a.csv").read_bytes() == (w.ledger / "a.csv").read_bytes() and (new_state / "company_state.json").exists()
    for sha in w.shas:
        fresh.get_evidence(sha, new_evidence)
        assert ledger.read_blob(new_evidence, sha)


def test_only_the_latest_and_the_verified_trees_stay_at_the_head_and_older_ones_stay_in_history(w):
    a = w.clone()
    fence = a.acquire("A", T0, TTL)
    a.put_evidence(fence, T0, w.evidence, w.shas[:1])
    first = a.put_checkpoint(fence, T0, w.ledger, w.state, "A", w.shas[:1])
    a.advance_verified(fence, T0, first["version"], {})
    for i in range(3):                                                     # three more checkpoints with changing ledgers
        J.run_transaction(w.ledger, f"t{i + 2}", [(w.ledger / "a.csv", ["id", "v"], [{"id": str(i + 2), "v": "y"}])], w.evidence, [], now=lambda: T0)
        last = a.put_checkpoint(fence, T0, w.ledger, w.state, "A", w.shas[:1])
    trees = {line.split("/")[2] for line in git(w.remote, "ls-tree", "-r", "--name-only", "data").splitlines() if line.startswith("pipeline/trees/")}
    assert trees == {first["tree_sha256"], first["state_tree_sha256"], last["tree_sha256"], last["state_tree_sha256"]}
    history = git(w.remote, "log", "--all", "--format=%H", "data").split()
    assert any(subprocess.run(["git", "--git-dir", w.remote, "cat-file", "-e", f"{c}:pipeline/checkpoints/000002.json"], capture_output=True).returncode == 0 for c in history)


def test_the_verified_dataset_appears_only_with_the_verified_pointer_and_a_failed_run_leaves_it_untouched(w, tmp_path):
    a = w.clone()
    fence = a.acquire("A", T0, TTL)
    a.put_evidence(fence, T0, w.evidence, w.shas[:1])
    ck = a.put_checkpoint(fence, T0, w.ledger, w.state, "A", w.shas[:1])
    dataset = tmp_path / "dataset"
    dataset.mkdir()
    (dataset / "annual.csv").write_text("cik,revenue\n1,100\n")
    assert "data/annual_engineering_v1" not in git(w.remote, "ls-tree", "-r", "--name-only", "data")      # a checkpoint alone publishes no dataset
    a.advance_verified(fence, T0, ck["version"], {"code_commit": "abc1234"}, dataset_dir=dataset)
    assert git(w.remote, "show", "data:data/annual_engineering_v1/annual.csv") == "cik,revenue\n1,100\n"
    assert json.loads(git(w.remote, "show", "data:data/PUBLICATION.json"))["checkpoint_version"] == ck["version"]
    published_files = git(w.remote, "ls-tree", "-r", "--name-only", "data").splitlines()
    assert "data/ledger_engineering_v1/a.csv" in published_files and "data/ledger_engineering_v1/TREE.json" not in published_files
    assert "Code-Commit: abc1234" in git(w.remote, "log", "-1", "--format=%B", "data")
    # a later run produces a checkpoint but fails the gate: nothing in data/ changes
    J.run_transaction(w.ledger, "t2", [(w.ledger / "a.csv", ["id", "v"], [{"id": "2", "v": "z"}])], w.evidence, [], now=lambda: T0)
    a.put_checkpoint(fence, T0, w.ledger, w.state, "A", w.shas[:1])
    assert git(w.remote, "show", "data:data/annual_engineering_v1/annual.csv") == "cik,revenue\n1,100\n"
    assert a.latest_verified()["checkpoint_version"] == ck["version"] and a.verify_published() == []


def test_a_push_that_arrives_but_reports_an_error_is_not_repeated_and_a_lost_one_is_retried(w):
    a = w.clone(sleep=lambda s: None)
    real = a._git
    state = {"fail": 0}

    def flaky(*args, check=True):
        if args and args[0] == "push" and state["fail"] > 0:
            state["fail"] -= 1
            if state.get("arrive"):
                real(*args)                                       # the remote got it, the client saw an error
            return subprocess.CompletedProcess(args, 1, "", "network dropped")
        return real(*args, check=check)
    a._git = flaky
    state.update(fail=2, arrive=False)
    fence = a.acquire("A", T0, TTL)                                # two lost pushes, then success
    assert json.loads(git(w.remote, "show", "data:pipeline/lease/000001.json"))["holder"] == "A"
    state.update(fail=1, arrive=True)
    a.renew(fence, T0 + timedelta(minutes=1), TTL)                 # arrived with an error report: counted once
    assert git(w.remote, "ls-tree", "--name-only", "data:pipeline/lease/").split() == ["000001.json", "000002.json"]
    state.update(fail=GT.PUSH_ATTEMPTS, arrive=False)
    with pytest.raises(PT.TargetError, match="push failed"):
        a.renew(PT.Fence(2, "A"), T0 + timedelta(minutes=2), TTL)


def test_a_release_that_cannot_reach_the_remote_is_a_warning_and_the_lease_simply_expires(w):
    a = w.clone(sleep=lambda s: None)
    fence = a.acquire("A", T0, TTL)
    real = a._git
    a._git = lambda *args, check=True: subprocess.CompletedProcess(args, 1, "", "offline") if args[0] == "push" else real(*args, check=check)
    a.release(fence, T0 + timedelta(minutes=1))
    assert a.warnings and "expire" in a.warnings[0]
    nxt = w.clone().acquire_or_takeover("B", T0 + timedelta(hours=4), TTL)      # the next run verifies and takes over
    assert nxt.version == fence.version + 1


def test_read_only_mode_commits_locally_and_never_changes_the_remote(w):
    head = git(w.remote, "rev-parse", "data").strip()
    a = w.clone(read_only=True)
    fence = a.acquire("A", T0, TTL)
    a.put_evidence(fence, T0, w.evidence, w.shas)
    assert a.has_evidence(w.shas[0])                                       # the local clone has it (so a dry run can verify), the remote does not
    assert git(w.remote, "rev-parse", "data").strip() == head and a.pushes == 0


def test_a_missing_branch_is_an_error_unless_creation_is_asked_for(tmp_path):
    remote = tmp_path / "empty.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    with pytest.raises(PT.TargetError, match="cannot read branch"):
        GT.GitTarget(tmp_path / "c1", str(remote), "data")
    GT.GitTarget(tmp_path / "c2", str(remote), "data", create_branch=True)
    assert git(str(remote), "rev-parse", "data").strip()


def test_a_token_reaches_git_only_through_the_environment_never_a_file_url_or_argument(tmp_path, monkeypatch):
    monkeypatch.setenv("PIPELINE_GIT_TOKEN", "ghs_SECRETSECRET1234567890")
    remote = make_remote(tmp_path)
    target = GT.GitTarget(tmp_path / "c", remote, "data")
    target.remote = "https://github.com/example/repo.git"
    env = target._env()
    assert env["GIT_CONFIG_KEY_0"] == "http.https://github.com/.extraheader" and "PIPELINE_GIT_TOKEN" not in env
    assert "ghs_SECRETSECRET1234567890" not in env["GIT_CONFIG_VALUE_0"]      # it is base64 inside an authorization header, not the bare token
    target.remote = remote
    assert "GIT_CONFIG_COUNT" not in target._env() or "extraheader" not in target._env().get("GIT_CONFIG_KEY_0", "")
    for path in (tmp_path / "c" / ".git").rglob("*"):
        if path.is_file() and path.stat().st_size < 2_000_000:
            assert b"ghs_SECRETSECRET" not in path.read_bytes()


def test_a_gitignore_inherited_on_the_branch_cannot_hide_evidence_from_the_remote(tmp_path):
    """Regression (found in the end-to-end rehearsal): the data branch inherited main's `.gitignore`, which ignores `evidence/`. `git add -A` then skipped every
    evidence file, while the leftover ignored files in the working folder made the local checks pass. The remote must be checked as the REMOTE has it."""
    remote = make_remote(tmp_path)
    seed = GT.GitTarget(tmp_path / "seed2", remote, "data")
    (seed.workdir / ".gitignore").write_text("evidence/\n*.gz\n.streamlit/secrets.toml\n")
    seed._push("branch inherits an ignore file")
    world = World.__new__(World)
    World.__init__(world, tmp_path)
    world.remote = remote
    a = world.clone()
    fence = a.acquire("A", T0, TTL)
    a.put_evidence(fence, T0, world.evidence, world.shas)
    on_remote = git(remote, "ls-tree", "-r", "--name-only", "data").splitlines()
    assert sum(1 for t in on_remote if t.startswith("pipeline/evidence/blobs/")) == len(world.shas)
    assert a.verify_remote_evidence(world.shas) == []
    ck = a.put_checkpoint(fence, T0, world.ledger, world.state, "A", world.shas)
    assert any(t.startswith(f"pipeline/trees/{ck['tree_sha256']}/") for t in on_remote + git(remote, "ls-tree", "-r", "--name-only", "data").splitlines())
    assert not any(t.endswith(".tmp") for t in on_remote)


def test_remote_verification_reads_the_remote_not_the_working_folder(w):
    a = w.clone()
    fence = a.acquire("A", T0, TTL)
    a.put_evidence(fence, T0, w.evidence, w.shas[:2])
    blob = ledger.store_blob(w.evidence, b"never pushed")
    a._blob(blob).write_bytes(ledger.compress(b"never pushed"))                  # present in the folder, absent from the branch
    assert a.has_evidence(blob)
    problems = GT.GitTarget(w.tmp / "other", w.remote, "data").verify_remote_evidence(w.shas[:2] + [blob])
    assert problems == [f"{blob[:12]}: missing from the branch"]


def test_the_system_git_configuration_stays_visible_so_the_owners_own_login_can_push(tmp_path):
    """Regression (found by comparing the pipeline's git environment with this Mac's setup): the macOS keychain credential helper is configured in the
    SYSTEM gitconfig; hiding that file (GIT_CONFIG_NOSYSTEM) would make a bootstrap push fail to authenticate."""
    target = GT.GitTarget(tmp_path / "c", make_remote(tmp_path), "data")
    assert "GIT_CONFIG_NOSYSTEM" not in target._env()
    assert target._env()["GIT_TERMINAL_PROMPT"] == "0"                         # but nothing may ever wait for keyboard input
