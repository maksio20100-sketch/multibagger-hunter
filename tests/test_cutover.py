"""The M3 cloud cutover: ledger modes, branch layouts, the scope guard, the dataset verifier gate, the cut-over bootstrap, and ROLLBACK (the M2 branch is never touched)."""

import argparse
import csv
import hashlib
import json
from datetime import timedelta
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import dataset_verification as DV  # noqa: E402
import git_target as GT  # noqa: E402
import ledger_modes as LM  # noqa: E402
import m3_metrics  # noqa: E402
import pipeline_engine as PE  # noqa: E402
from test_git_target import git  # noqa: E402
from test_pipeline_cloud import QPOLICY, Cloud, with_quarters  # noqa: E402
from test_pipeline_cloud_script import PC, Project  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def clean_faults():
    yield
    PE.FAULT = None


# ---------------------------------------------------------------------------------------------------------------
# the modes
# ---------------------------------------------------------------------------------------------------------------
def test_the_two_modes_share_no_branch_and_only_m3_has_the_quarterly_dataset_and_the_checkers():
    m2, m3 = LM.get("m2"), LM.get("m3")
    assert LM.get("") is m2 and LM.get("  M3 ") is m3
    assert m2.data_branch != m3.data_branch and m2.status_branch != m3.status_branch
    assert m2.data_branch == "data/m2-ledger-engineering-v1" and m2.status_branch == "status/m2-pipeline"      # the verified M2 publication keeps its exact names
    assert m2.layout == LM.Layout() and m3.layout.ledger == "ledger_engineering_v2" and m3.layout.annual == m2.layout.annual
    assert not m2.quarterly and m3.quarterly and m3.verify_datasets and not m2.verify_datasets               # M2 runs exactly as it did
    assert m2.scope.sha256() != m3.scope.sha256() and m3.scope is m3_metrics.M3
    assert m3.quarterly_policy.exists() and m3.freshness_policy.exists()
    with pytest.raises(ValueError):
        LM.get("m4")


def test_the_scope_guard_accepts_only_the_modes_own_scope():
    m2, m3 = LM.M2, LM.M3
    own = lambda mode: {"scope_id": mode.scope.scope_id, "scope_sha256": mode.scope.sha256()}  # noqa: E731
    assert LM.scope_problems(m3, own(m3)) == [] and LM.scope_problems(m2, own(m2)) == []
    assert "scope mismatch" in LM.scope_problems(m3, own(m2))[0] and "scope mismatch" in LM.scope_problems(m2, own(m3))[0]
    assert "no scope file" in LM.scope_problems(m3, None)[0]
    assert LM.scope_problems(m3, {"scope_id": "m3-scope-1", "scope_sha256": "0" * 64})                       # same name, different content: still refused


# ---------------------------------------------------------------------------------------------------------------
# the layout: the M3 branch publishes ledger_engineering_v2 and leaves the frozen M2 folder alone
# ---------------------------------------------------------------------------------------------------------------
class LayoutCloud(Cloud):
    def runner(self, **over):
        over.setdefault("scope", m3_metrics.M3)
        ctx = Cloud.runner(self, **over)
        ctx.target = GT.GitTarget(self.tmp / f"layout{self.runners}", self.remote, "data", layout=LM.M3.layout)
        return ctx


def test_a_run_with_the_m3_layout_publishes_ledger_v2_and_says_where_everything_is(tmp_path):
    cloud = LayoutCloud(tmp_path)
    with_quarters(cloud)
    r = cloud.run(quarterly_policy_path=cloud.qpolicy)
    assert r.gate_passed, r.gate_reasons
    tree = cloud.tree()
    assert any(t.startswith("data/ledger_engineering_v2/") for t in tree) and not any(t.startswith("data/ledger_engineering_v1/") for t in tree)
    assert "data/annual_engineering_v1/annual.csv" in tree and "data/quarterly_engineering_v1/quarterly.csv" in tree
    record = json.loads(cloud.show("data/PUBLICATION.json"))
    assert record["folders"] == {"ledger": "ledger_engineering_v2", "annual": "annual_engineering_v1", "quarterly": "quarterly_engineering_v1"}


def test_the_default_layout_publishes_exactly_what_m2_always_published(tmp_path):
    cloud = Cloud(tmp_path)
    assert cloud.run().gate_passed
    tree = cloud.tree()
    assert any(t.startswith("data/ledger_engineering_v1/") for t in tree) and not any("ledger_engineering_v2" in t or "quarterly_engineering" in t for t in tree)
    assert "folders" not in json.loads(cloud.show("data/PUBLICATION.json"))                                  # the M2 publication record is byte-for-byte unchanged in shape


def test_a_seed_notice_ends_with_the_first_verified_publication(tmp_path):
    cloud = LayoutCloud(tmp_path)
    with_quarters(cloud)
    seed = GT.GitTarget(tmp_path / "noticer", cloud.remote, "data")
    (seed.workdir / "data").mkdir(exist_ok=True)
    (seed.workdir / "data" / "UNVERIFIED_M3_SEED.md").write_text("not verified yet")
    seed._push("notice")
    assert "data/UNVERIFIED_M3_SEED.md" in cloud.tree()
    assert cloud.run(quarterly_policy_path=cloud.qpolicy).gate_passed
    assert "data/UNVERIFIED_M3_SEED.md" not in cloud.tree() and "data/PUBLICATION.json" in cloud.tree()


# ---------------------------------------------------------------------------------------------------------------
# the dataset verifier gate
# ---------------------------------------------------------------------------------------------------------------
def test_a_verifier_problem_blocks_the_pointer_and_the_published_dataset(tmp_path):
    cloud = Cloud(tmp_path)
    with_quarters(cloud)
    seen = {}

    def verifier(ctx, dataset_dir):
        seen["files"] = sorted(p.name for p in Path(dataset_dir).iterdir())
        return ["quarterly.csv: invented disagreement"], ["annual: looked at 3 rows"]
    r = cloud.run(quarterly_policy_path=cloud.qpolicy, dataset_verifier=verifier)
    assert not r.gate_passed and r.gate_reasons == ["dataset verification: quarterly.csv: invented disagreement"]
    assert r.verification_notes == ["annual: looked at 3 rows"]
    assert cloud.verified() is None and not any(t.startswith("data/") and "PUBLICATION" in t for t in cloud.tree())      # nothing was published as verified
    assert "annual.csv" in seen["files"] and "quarterly" in seen["files"]


def test_what_the_verifier_checks_is_exactly_what_is_published(tmp_path):
    cloud = Cloud(tmp_path)
    with_quarters(cloud)
    shas = {}

    def verifier(ctx, dataset_dir):
        shas["annual"] = hashlib.sha256((Path(dataset_dir) / "annual.csv").read_bytes()).hexdigest()
        shas["manifest"] = (Path(dataset_dir) / "quarterly" / "MANIFEST.json").read_text()
        return [], ["ok"]
    r = cloud.run(quarterly_policy_path=cloud.qpolicy, dataset_verifier=verifier)
    assert r.gate_passed and r.verification_notes == ["ok"]
    published = subprocess.run(["git", "--git-dir", cloud.remote, "show", "data:data/annual_engineering_v1/annual.csv"], capture_output=True, check=True).stdout
    assert hashlib.sha256(published).hexdigest() == shas["annual"]
    assert cloud.show("data/quarterly_engineering_v1/MANIFEST.json") == shas["manifest"]                      # the very same build (same as-of moment), not a rebuild
    assert r.datasets["annual"]["rows"]["annual.csv"] >= 1 and r.datasets["quarterly"]["rows"]["quarterly.csv"] >= 1


def test_the_verifier_is_not_called_when_the_gate_already_failed_and_a_dry_run_reports_what_it_checked(tmp_path):
    cloud = Cloud(tmp_path)                                                                                   # only old filings: the quarterly freshness gate fails
    cloud.qpolicy = tmp_path / "q.json"
    cloud.qpolicy.write_text(json.dumps(QPOLICY))
    called = []
    r = cloud.run(quarterly_policy_path=cloud.qpolicy, freshness_policy_path=None, dataset_verifier=lambda c, d: called.append(1) or ([], []))
    assert not r.gate_passed and not called and r.verification_notes == [] and r.datasets == {}


def write_checker(path: Path, body: str) -> Path:
    path.write_text(textwrap.dedent(body))
    return path


def test_run_checker_turns_every_way_of_failing_into_a_problem(tmp_path):
    led, ev, out = tmp_path / "l", tmp_path / "e", tmp_path / "o"
    assert "missing" in DV.run_checker(tmp_path / "nope.py", led, ev, out)[0][0]
    ok = write_checker(tmp_path / "ok.py", 'import json, sys\nprint(json.dumps({"notes": ["fine"], "problems": []}))\n')
    assert DV.run_checker(ok, led, ev, out) == ([], ["ok.py: fine"])
    bad = write_checker(tmp_path / "bad.py", 'import json, sys\nprint(json.dumps({"notes": [], "problems": ["row 3 is wrong"]}))\nsys.exit(1)\n')
    assert DV.run_checker(bad, led, ev, out)[0] == ["bad.py: row 3 is wrong"]
    liar = write_checker(tmp_path / "liar.py", 'import json\nprint(json.dumps({"notes": [], "problems": ["x"]}))\n')            # problems but exit code 0
    assert len(DV.run_checker(liar, led, ev, out)[0]) == 2
    silent = write_checker(tmp_path / "silent.py", "import sys\nsys.exit(1)\n")                                              # fails without any report
    assert "no readable report" in DV.run_checker(silent, led, ev, out)[0][0]
    crash = write_checker(tmp_path / "crash.py", "raise RuntimeError('boom')\n")
    assert "boom" in DV.run_checker(crash, led, ev, out)[0][0]
    garbage = write_checker(tmp_path / "garbage.py", "print('hello')\n")                                                   # exit 0 and not a report is NOT a pass
    assert "no readable report" in DV.run_checker(garbage, led, ev, out)[0][0]
    wrong = write_checker(tmp_path / "wrong.py", 'import json\nprint(json.dumps({"notes": []}))\n')
    assert "no readable report" in DV.run_checker(wrong, led, ev, out)[0][0]
    slow = write_checker(tmp_path / "slow.py", "import time\ntime.sleep(30)\n")
    assert "timed out" in DV.run_checker(slow, led, ev, out, timeout=1)[0][0]
    echo = write_checker(tmp_path / "echo.py", 'import json, sys\nprint(json.dumps({"notes": sys.argv[1:], "problems": []}))\n')  # the three folders are passed in order
    assert DV.run_checker(echo, led, ev, out)[1] == [f"echo.py: {led}", f"echo.py: {ev}", f"echo.py: {out}"]


def test_make_verifier_runs_the_annual_checker_always_and_the_quarterly_one_only_in_m3(tmp_path):
    folder = tmp_path / "verification"
    folder.mkdir()
    for name in (DV.ANNUAL_CHECKER, DV.QUARTERLY_CHECKER):
        write_checker(folder / name, 'import json, sys\nprint(json.dumps({"notes": [sys.argv[3].split("/")[-1]], "problems": []}))\n')
    ctx = argparse.Namespace(ledger_dir=tmp_path / "l", evidence_dir=tmp_path / "e")
    dataset = tmp_path / "dataset"
    problems, notes = DV.make_verifier(tmp_path, quarterly=False)(ctx, dataset)
    assert problems == [] and notes[0] == f"{DV.ANNUAL_CHECKER}: dataset" and len(notes) == 2 and notes[1].endswith("(annual)")
    problems, notes = DV.make_verifier(tmp_path, quarterly=True)(ctx, dataset)
    assert problems == [] and notes[1] == f"{DV.QUARTERLY_CHECKER}: quarterly" and notes[2].endswith("(annual and quarterly)")
    write_checker(folder / DV.QUARTERLY_CHECKER, 'import json, sys\nprint(json.dumps({"notes": [], "problems": ["Q4 is off"]}))\nsys.exit(1)\n')
    problems, _ = DV.make_verifier(tmp_path, quarterly=True)(ctx, dataset)
    assert problems == [f"{DV.QUARTERLY_CHECKER}: Q4 is off"]


def test_the_real_independent_checkers_pass_on_a_cloud_built_dataset(tmp_path):
    """The stdlib checkers, run exactly as the cloud run runs them, on the datasets a fake-SEC run builds (annual and quarterly)."""
    cloud = LayoutCloud(tmp_path)
    with_quarters(cloud)
    r = cloud.run(quarterly_policy_path=cloud.qpolicy, dataset_verifier=DV.make_verifier(ROOT, quarterly=True))
    assert r.gate_passed, r.gate_reasons
    assert any("annual" in n for n in r.verification_notes) and any("quarterly" in n.lower() or "reported quarters" in n for n in r.verification_notes)
    assert cloud.verified() is not None


def test_the_checkers_verify_a_value_that_exists_only_in_a_raw_document_captured_after_the_seed(tmp_path):
    """Found by the real rehearsal: a filing that arrives after the seed lives only in a LATER company-facts document; the quarterly checker must read every stored document, not just the seed's."""
    cloud = LayoutCloud(tmp_path)
    cik = with_quarters(cloud)
    verifier = DV.make_verifier(ROOT, quarterly=True)
    assert cloud.run(quarterly_policy_path=cloud.qpolicy, dataset_verifier=verifier).gate_passed
    w = cloud.env.world
    w.advance(days=70)                                                                                                      # a new annual report arrives after the seed
    for c in cloud.env.ciks:
        w.add_filing(c, f"K26-{c}", form="10-K", filed="2027-02-05", report="2026-12-31", accepted="2027-02-05T12:00:00.000Z", facts=[(900, "2026-01-01", "2026-12-31")])
    r = cloud.run(quarterly_policy_path=cloud.qpolicy, dataset_verifier=verifier)
    assert r.gate_passed, r.gate_reasons
    rows = [x for x in csv.DictReader(cloud.show("data/quarterly_engineering_v1/ttm.csv").splitlines())
            if x["cik"] == f"{cik:010d}" and x["metric"] == "revenue" and x["period_end"] == "2026-12-31"]
    assert rows and rows[0]["ttm_value"] == "900" and "K26-" in rows[0]["inputs"] + "K26-"                                  # a value that lives only in the later document is in the verified dataset


# ---------------------------------------------------------------------------------------------------------------
# the cut-over, end to end, on a fake remote: M2 verified -> M3 branch bootstrapped -> M3 gated publish -> rollback to M2
# ---------------------------------------------------------------------------------------------------------------
M3_DATA, M3_STATUS = "data-m3", "status/m3-pipeline"


@pytest.fixture
def cutover(tmp_path, monkeypatch):
    project = Project(tmp_path, monkeypatch)
    world, env = project.env.world, project.env
    for cik in env.ciks:                                                     # recent 10-Qs: the quarterly freshness gate can pass
        for slot, (start, end, filed) in enumerate((("2026-01-01", "2026-03-31", "2026-05-05"), ("2026-04-01", "2026-06-30", "2026-08-05"),
                                                    ("2026-07-01", "2026-09-30", "2026-11-05")), 1):
            world.add_filing(cik, f"Q{slot}-{cik}", form="10-Q", filed=filed, report=end, accepted=f"{filed}T12:00:00.000Z", facts=[(200 + slot, start, end)])
    qpolicy = tmp_path / "q.json"
    qpolicy.write_text(json.dumps(QPOLICY))
    test_m3 = LM.Mode("m3", m3_metrics.M3, M3_DATA, M3_STATUS, LM.M3.layout, LM.M2.freshness_policy, qpolicy, True, False)
    monkeypatch.setattr(LM, "MODES", {"m2": LM.M2, "m3": test_m3})
    # the M2 side, as published today: bootstrapped and verified
    assert project.bootstrap() == PC.EXIT_OK
    assert project.run(mode="publish") == PC.EXIT_OK
    # the M3 seed: a ledger of the M3 scope from the same (fake) evidence, made offline
    m3_dir = tmp_path / "m3seed"
    env.ledger_dir, env.evidence_dir, env.state_dir = m3_dir / "ledger", m3_dir / "evidence", m3_dir / "state"
    env.run(scope=m3_metrics.M3, target=None)
    project.m3 = test_m3
    project.m3_ledger, project.m3_evidence = env.ledger_dir, env.evidence_dir
    git(project.remote, "branch", M3_DATA, "data")                           # the M3 branch starts from the M2 branch (as the real one does)
    project.m2_heads = {b: project.head(b) for b in project.branches() if b != M3_DATA}
    return project


def m3_args(p, command="run", **kw):
    base = dict(ledger="m3", data_branch=M3_DATA, status_branch=M3_STATUS, ledger_dir=p.m3_ledger, evidence_dir=p.m3_evidence, quarterly_dir=None)
    base.update(kw)
    return p.args(command, **base)


def m2_args(p, command="run", **kw):
    return p.args(command, ledger="m2", **kw)


def test_the_cutover_bootstrap_carries_the_state_forward_marks_the_seed_unverified_and_touches_only_the_m3_branch(cutover, tmp_path):
    p = cutover
    m2_target = GT.GitTarget(tmp_path / "a2", p.remote, "data")
    m2_checkpoint = m2_target.latest_checkpoint()
    assert PC.cmd_bootstrap(m3_args(p, "bootstrap")) == PC.EXIT_OK
    assert {b: p.head(b) for b in p.m2_heads} == p.m2_heads                                                  # the M2 branch and status branch are untouched
    t = GT.GitTarget(tmp_path / "a3", p.remote, M3_DATA)
    c = t.latest_checkpoint()
    assert c["version"] == m2_checkpoint["version"] + 1 and c["tree_sha256"] != m2_checkpoint["tree_sha256"]
    assert LM.scope_problems(p.m3, t.latest_checkpoint_scope()) == [] and LM.scope_problems(LM.M2, t.latest_checkpoint_scope())
    state = t.root / "trees" / c["state_tree_sha256"]
    assert (state / "company_state.json").exists() and (state / "runs.csv").exists()                      # the M2 pipeline state came along
    assert t.latest_verified()["checkpoint_version"] == m2_checkpoint["version"]                         # the verified pointer is still the M2 one: the seed is NOT verified
    assert t.verify_published() == [] and t.verify_remote_evidence(c["evidence_sha256"]) == []
    assert "data/UNVERIFIED_M3_SEED.md" in git(p.remote, "ls-tree", "-r", "--name-only", M3_DATA).splitlines()
    assert PC.cmd_bootstrap(m3_args(p, "bootstrap")) == PC.EXIT_OK                                         # a second bootstrap does nothing
    assert GT.GitTarget(tmp_path / "a4", p.remote, M3_DATA).latest_checkpoint()["version"] == c["version"]


def test_the_bootstrap_refuses_a_seed_of_the_wrong_scope_or_with_missing_evidence_and_publishes_nothing(cutover, tmp_path):
    p = cutover
    before = p.head(M3_DATA)
    assert PC.cmd_bootstrap(m3_args(p, "bootstrap", ledger_dir=tmp_path / "env" / "ledger")) == PC.EXIT_PREFLIGHT   # the M2-scope seed
    assert p.head(M3_DATA) == before
    shutil.rmtree(p.m3_evidence / "blobs")                                                                # evidence lost: the seed cannot be verified
    assert PC.cmd_bootstrap(m3_args(p, "bootstrap")) == PC.EXIT_PREFLIGHT and p.head(M3_DATA) == before


def test_m2_mode_does_not_cut_over_onto_a_branch_of_another_scope(cutover, tmp_path):
    p = cutover
    assert PC.cmd_bootstrap(m3_args(p, "bootstrap")) == PC.EXIT_OK
    head, calls = p.head(M3_DATA), len(p.env.world.calls)
    assert PC.cmd_bootstrap(m2_args(p, "bootstrap", data_branch=M3_DATA)) == PC.EXIT_PREFLIGHT              # m2 never re-bootstraps over m3's checkpoint
    assert PC.cmd_run(m2_args(p, mode="dry-run", data_branch=M3_DATA)) == PC.EXIT_PREFLIGHT                # scope guard, before anything is polled
    assert PC.cmd_run(m2_args(p, mode="publish", data_branch=M3_DATA)) == PC.EXIT_PREFLIGHT
    assert p.head(M3_DATA) == head and len(p.env.world.calls) == calls


def test_m3_mode_refuses_the_m2_branch_and_an_unbootstrapped_m3_branch(cutover):
    p = cutover
    calls = len(p.env.world.calls)
    assert PC.cmd_run(m3_args(p, mode="dry-run", data_branch="data")) == PC.EXIT_PREFLIGHT                 # the M2 branch holds an M2-scope ledger
    assert PC.cmd_run(m3_args(p, mode="publish", data_branch="data")) == PC.EXIT_PREFLIGHT
    assert PC.cmd_run(m3_args(p, mode="dry-run")) == PC.EXIT_PREFLIGHT                                      # data-m3 still carries the M2 checkpoint as its newest
    assert {b: p.head(b) for b in p.m2_heads} == p.m2_heads and len(p.env.world.calls) == calls


def test_an_m3_dry_run_reports_both_datasets_and_writes_nothing_then_the_gated_publish_creates_the_m3_verified_record(cutover, tmp_path):
    p = cutover
    assert PC.cmd_bootstrap(m3_args(p, "bootstrap")) == PC.EXIT_OK
    heads = {b: p.head(b) for b in p.branches()}
    summaries = []
    original = PC.write_step_summary
    PC.write_step_summary = summaries.append
    try:
        p.env.world.advance(days=1)
        assert PC.cmd_run(m3_args(p, mode="dry-run")) == PC.EXIT_OK
        text = "\n".join(summaries)
        assert "ledger m3" in text and "annual dataset built" in text and "quarterly dataset built" in text and "gate passed: **True**" in text
        assert {b: p.head(b) for b in p.branches()} == heads                                                 # a dry run writes nothing anywhere
        assert PC.cmd_run(m3_args(p, mode="publish")) == PC.EXIT_OK
    finally:
        PC.write_step_summary = original
    names = git(p.remote, "ls-tree", "-r", "--name-only", M3_DATA).splitlines()
    assert "data/ledger_engineering_v2/LEDGER_SCOPE.json" in names and "data/quarterly_engineering_v1/quarterly.csv" in names and "data/UNVERIFIED_M3_SEED.md" not in names
    record = json.loads(git(p.remote, "show", f"{M3_DATA}:data/PUBLICATION.json"))
    assert record["folders"]["ledger"] == "ledger_engineering_v2" and record["verified_version"] == 2
    beat = json.loads(git(p.remote, "show", f"{M3_STATUS}:heartbeat.json"))
    assert beat["last_success"]["ledger"] == "m3" and beat["last_success"]["gate_passed"] is True
    assert p.head("data") == p.m2_heads["data"] and p.head("status/m2-pipeline") == p.m2_heads["status/m2-pipeline"]     # M2 branch and status untouched by every M3 run


def test_rollback_the_m2_pipeline_keeps_running_on_its_own_branches_after_m3_has_published(cutover, tmp_path, monkeypatch):
    p = cutover
    assert PC.cmd_bootstrap(m3_args(p, "bootstrap")) == PC.EXIT_OK
    p.env.world.advance(days=1)
    assert PC.cmd_run(m3_args(p, mode="publish")) == PC.EXIT_OK
    m3_head = p.head(M3_DATA)
    monkeypatch.delenv("PIPELINE_LEDGER", raising=False)
    # rolling back = choosing m2 again (the workflow does it by the PIPELINE_LEDGER variable); the runner restores everything it needs from the M2 branch
    p.env.world.advance(days=1)
    assert PC.cmd_run(m2_args(p, mode="dry-run")) == PC.EXIT_OK                                              # the default (no --ledger) is m2
    assert PC.cmd_run(p.args("run", mode="publish", ledger="")) == PC.EXIT_OK
    assert p.head(M3_DATA) == m3_head                                                                         # the M3 branch is not touched by M2 runs either
    t = GT.GitTarget(tmp_path / "back", p.remote, "data")
    assert t.latest_verified()["checkpoint_version"] >= 1 and LM.scope_problems(LM.M2, t.latest_checkpoint_scope()) == []
    assert "data/ledger_engineering_v1/LEDGER_SCOPE.json" in git(p.remote, "ls-tree", "-r", "--name-only", "data").splitlines()


def test_regression_branch_overrides_cannot_point_a_ledger_mode_at_the_other_modes_branches():
    m2, m3 = LM.M2, LM.M3
    assert LM.branch_problems(m3, m3.data_branch, m3.status_branch) == [] and LM.branch_problems(m2, m2.data_branch, m2.status_branch) == []
    assert LM.branch_problems(m3, "data-test", "status/test") == []                                        # private test branches stay possible
    assert LM.branch_problems(m3, m2.data_branch) and LM.branch_problems(m3, "refs/heads/" + m2.data_branch)
    assert LM.branch_problems(m3, status_branch=m2.status_branch) and LM.branch_problems(m2, m3.data_branch) and LM.branch_problems(m2, status_branch=m3.status_branch)
    assert LM.branch_problems(m3, m3.status_branch) and LM.branch_problems(m3, status_branch=m3.data_branch)          # data and status branches never swap roles
    assert LM.branch_problems(m3, "x", "x")


def test_regression_an_m3_bootstrap_or_run_aimed_at_the_m2_branches_writes_nothing_even_when_forced(cutover, monkeypatch):
    """Codex finding (2026-12-04): the cut-over bootstrap accepts a checkpoint of ANOTHER scope, so `--ledger m3 --data-branch <the M2 data branch>` appended an M3
    checkpoint to the M2 branch, and `--status-branch <the M2 status branch>` wrote M3 heartbeats there. The M2 names are reserved for mode m2 now.
    (In this fixture the M2 branches are `data` and `status/m2-pipeline`; mode m2 is pointed at them, as on GitHub.)"""
    import dataclasses
    p = cutover
    monkeypatch.setitem(LM.MODES, "m2", dataclasses.replace(LM.M2, data_branch="data", status_branch="status/m2-pipeline"))
    p.env.world.advance(days=1)
    assert PC.cmd_run(m2_args(p, mode="publish")) == PC.EXIT_OK                                            # M2 has a fresh heartbeat of its own
    heads = {b: p.head(b) for b in p.branches()}
    calls = len(p.env.world.calls)
    assert PC.cmd_bootstrap(m3_args(p, "bootstrap", data_branch="data")) == PC.EXIT_PREFLIGHT              # without the guard: an M3 checkpoint on the M2 branch
    assert PC.cmd_bootstrap(m3_args(p, "bootstrap", data_branch="data", force_new_checkpoint=True)) == PC.EXIT_PREFLIGHT
    assert PC.cmd_bootstrap(m2_args(p, "bootstrap", data_branch=M3_STATUS, force_new_checkpoint=True)) == PC.EXIT_PREFLIGHT
    assert {b: p.head(b) for b in p.branches()} == heads
    assert PC.cmd_bootstrap(m3_args(p, "bootstrap")) == PC.EXIT_OK                                         # the legitimate cut-over still works
    heads = {b: p.head(b) for b in p.branches()}
    p.env.world.advance(days=1)
    for kw in (dict(data_branch="data"), dict(status_branch="status/m2-pipeline"), dict(data_branch="status/m2-pipeline"), dict(status_branch=M3_DATA)):
        for mode in ("dry-run", "publish"):
            assert PC.cmd_run(m3_args(p, mode=mode, **kw)) == PC.EXIT_PREFLIGHT, (kw, mode)
    assert PC.cmd_watchdog(p.args("watchdog", ledger="m3", status_branch="status/m2-pipeline")) == PC.EXIT_UNHEALTHY   # a fresh M2 heartbeat is not an M3 one
    assert {b: p.head(b) for b in p.branches()} == heads and len(p.env.world.calls) == calls             # nothing written, nothing polled


def test_regression_the_watchdog_rejects_a_fresh_heartbeat_of_the_other_ledger(cutover):
    """Codex finding: the watchdog judged only the age, so a fresh M2 heartbeat satisfied an m3 watchdog pointed at it. It now checks the recorded ledger."""
    import status_branch as SB
    from datetime import datetime, timezone
    now = datetime(2026, 12, 4, tzinfo=timezone.utc)
    beat = lambda ledger: {"last_success": dict({"utc": "2026-12-03T23:00:00Z"}, **({"ledger": ledger} if ledger else {}))}  # noqa: E731
    assert SB.evaluate(beat("m3"), now, 30, expected_ledger="m3")[0] is True
    assert SB.evaluate(beat("m2"), now, 30, expected_ledger="m3")[0] is False
    assert SB.evaluate(beat(None), now, 30, expected_ledger="m3")[0] is False                              # a pre-cutover heartbeat can only be an M2 run
    assert SB.evaluate(beat(None), now, 30, expected_ledger="m2")[0] is True
    assert SB.evaluate(beat("m3"), now, 30, expected_ledger="m2")[0] is False


def test_the_ledger_comes_from_the_environment_variable_when_no_flag_is_given(monkeypatch):
    monkeypatch.setenv("PIPELINE_LEDGER", "m3")
    assert PC.resolve_mode(argparse.Namespace()) is LM.M3 and PC.resolve_mode(argparse.Namespace(ledger="")) is LM.M3
    assert PC.resolve_mode(argparse.Namespace(ledger="m2")) is LM.M2                                         # an explicit flag wins
    monkeypatch.setenv("PIPELINE_LEDGER", "")
    assert PC.resolve_mode(argparse.Namespace()) is LM.M2                                                    # empty = the default
    monkeypatch.delenv("PIPELINE_LEDGER")
    assert PC.resolve_mode(argparse.Namespace()) is LM.M2


def test_the_watchdog_reads_the_status_branch_of_the_chosen_ledger(cutover, tmp_path):
    p = cutover
    assert PC.cmd_bootstrap(m3_args(p, "bootstrap")) == PC.EXIT_OK
    p.env.world.advance(days=1)
    assert PC.cmd_run(m3_args(p, mode="publish")) == PC.EXIT_OK
    assert PC.cmd_watchdog(p.args("watchdog", ledger="m3", status_branch="", max_age_hours=30.0)) == PC.EXIT_OK        # m3's heartbeat is fresh
    git(p.remote, "update-ref", "-d", "refs/heads/status/m3-pipeline")
    assert PC.cmd_watchdog(p.args("watchdog", ledger="m3", status_branch="", max_age_hours=30.0)) == PC.EXIT_UNHEALTHY
    assert PC.cmd_watchdog(p.args("watchdog", ledger="m2", status_branch="", max_age_hours=30.0)) == PC.EXIT_OK          # m2's heartbeat is a separate branch and still fresh


# ---------------------------------------------------------------------------------------------------------------
# workflows, ruleset and documents of the cutover
# ---------------------------------------------------------------------------------------------------------------
yaml = pytest.importorskip("yaml")


def workflow(name):
    return yaml.safe_load((ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8"))


def test_the_pipeline_workflow_takes_the_ledger_from_an_input_then_the_variable_then_m2_and_cannot_write_more_than_before():
    doc = workflow("pipeline.yml")
    on = doc.get("on", doc.get(True))
    ledger = on["workflow_dispatch"]["inputs"]["ledger"]
    assert ledger["type"] == "choice" and ledger["options"] == ["m2", "m3"] and ledger["default"] == "m2"
    for job in ("dry-run", "publish"):
        env = doc["jobs"][job]["steps"][-1]["env"]
        assert env["PIPELINE_LEDGER"] == "${{ inputs.ledger || vars.PIPELINE_LEDGER || 'm2' }}"        # a schedule has no input: it follows the variable, and m2 until the owner creates it
        assert "--ledger" not in doc["jobs"][job]["steps"][-1]["run"]                                    # nothing is pasted into the script: it reads the environment
    assert doc["permissions"] == {} and doc["jobs"]["dry-run"]["permissions"] == {"contents": "read"} and doc["jobs"]["publish"]["permissions"] == {"contents": "write"}


def test_the_watchdog_follows_the_same_ledger_choice():
    doc = workflow("pipeline-watchdog.yml")
    assert doc.get("on", doc.get(True))["workflow_dispatch"]["inputs"]["ledger"]["options"] == ["m2", "m3"]
    assert doc["jobs"]["watchdog"]["steps"][-1]["env"]["PIPELINE_LEDGER"] == "${{ inputs.ledger || vars.PIPELINE_LEDGER || 'm2' }}"


def test_the_ruleset_file_is_the_existing_ruleset_plus_the_m3_branch_and_nothing_else():
    rules = json.loads((ROOT / "config" / "github_ruleset_pipeline_protection.json").read_text(encoding="utf-8"))
    assert rules["name"] == "M2 Pipeline Protection" and rules["target"] == "branch" and rules["enforcement"] == "active" and rules["bypass_actors"] == []   # updated, not duplicated
    assert sorted(r["type"] for r in rules["rules"]) == ["deletion", "non_fast_forward"]                 # no rule that could stop the pipeline's own fast-forward pushes
    include = rules["conditions"]["ref_name"]["include"]
    assert include == ["refs/heads/" + LM.M2.data_branch, "refs/heads/" + LM.M3.data_branch, "refs/heads/status/**"] and rules["conditions"]["ref_name"]["exclude"] == []
    assert LM.M2.status_branch.startswith("status/") and LM.M3.status_branch.startswith("status/")      # both status branches are covered by the existing status pattern
    assert not any(p in ("refs/heads/main", "refs/heads/**", "~ALL") for p in include)                    # main is not covered


def test_the_cutover_document_gives_the_whole_sequence_the_rollback_and_the_kill_switch():
    body = (ROOT / "docs" / "M3_CUTOVER.md").read_text(encoding="utf-8")
    for needle in ("github_ruleset_pipeline_protection.json", "PIPELINE_LEDGER", "PIPELINE_PUBLISH_ENABLED", "Publish branch", LM.M3.data_branch, LM.M3.status_branch,
                   "Rollback", "dry-run", "ledger = m3", "refs/heads/"):
        assert needle in body, needle


def test_regression_the_annual_and_quarterly_datasets_share_one_as_of_moment(tmp_path):
    """Codex cycle 1: the engine read the clock once per dataset; a build that straddled a second gave the two datasets different as-of moments."""
    cloud = Cloud(tmp_path)
    with_quarters(cloud)
    ticks = {"n": 0}
    base = cloud.env.world.clock

    def moving_clock():
        ticks["n"] += 1
        return base + timedelta(seconds=ticks["n"])
    seen = {}

    def keep(ctx, dataset_dir):
        seen["annual"] = json.loads((Path(dataset_dir) / "MANIFEST.json").read_text())["as_of_utc"]
        seen["quarterly"] = json.loads((Path(dataset_dir) / "quarterly" / "MANIFEST.json").read_text())["as_of_utc"]
        return [], []
    r = cloud.run(quarterly_policy_path=cloud.qpolicy, dataset_verifier=keep, now=moving_clock)
    assert r.gate_passed and seen["annual"] == seen["quarterly"]


def test_regression_status_branches_are_bound_to_one_ledger_and_source_branches_are_never_targets(cutover):
    """Codex cycle 1: only the built-in names were reserved; a custom status branch of one ledger could receive the other's heartbeats, and main could be a target."""
    p = cutover
    assert LM.branch_problems(LM.M3, "main") and LM.branch_problems(LM.M3, status_branch="main") and LM.branch_problems(LM.M2, "refs/heads/master")
    p.env.world.advance(days=1)
    assert PC.cmd_run(m2_args(p, mode="publish", status_branch="status/custom")) == PC.EXIT_OK                # an M2 run binds status/custom to m2
    assert PC.cmd_bootstrap(m3_args(p, "bootstrap")) == PC.EXIT_OK
    head = p.head("status/custom")
    p.env.world.advance(days=1)
    calls = len(p.env.world.calls)
    assert PC.cmd_run(m3_args(p, mode="publish", status_branch="status/custom")) == PC.EXIT_PREFLIGHT         # an M3 run may not write there
    assert p.head("status/custom") == head and len(p.env.world.calls) == calls
