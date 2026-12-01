"""The whole pipeline against the GIT publish target with the freshness and statement-verification gates ON: publication, concurrency, recovery."""

import csv
import json
import shutil
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import git_target as GT  # noqa: E402
import ledger  # noqa: E402
import pipeline_engine as PE  # noqa: E402
import provenance  # noqa: E402
import publish_target as PT  # noqa: E402
import sec_client  # noqa: E402
from fake_pipeline_sec import Env  # noqa: E402
from test_git_target import git  # noqa: E402
from test_publish_target import make_remote  # noqa: E402
from test_statement_check import r_page  # noqa: E402

POLICY = {"policy_id": "FP-T", "required_metrics": ["revenue"], "max_age_days": 548, "lag_grace_days": 14,
          "accepted_revenue_sources": ["LEDGER_FACT", "STATEMENT_ROW", "STATEMENT_DERIVED"]}


@pytest.fixture(autouse=True)
def clean_faults():
    yield
    PE.FAULT = None


class Cloud:
    """One simulated project: a fake SEC, a bare 'GitHub' repository, and any number of short-lived runners (fresh folders each time)."""

    def __init__(self, tmp_path, n=3):
        self.tmp = tmp_path
        self.env = Env(tmp_path / "env", n=n)
        self.remote = make_remote(tmp_path)
        self.policy = tmp_path / "freshness_policy.json"
        self.policy.write_text(json.dumps(POLICY))
        self.runners = 0

    def runner(self, clock_offset=timedelta(0), **ctx_over):
        """A brand-new machine: nothing local survives from earlier runners."""
        self.runners += 1
        base = self.tmp / f"runner{self.runners}"
        target = GT.GitTarget(base / "target", self.remote, "data")
        args = dict(universe=self.env.universe, ledger_dir=base / "ledger", evidence_dir=base / "evidence", state_dir=base / "state", config=self.env.config,
                    fetch=self.env.world.fetch, now=lambda: self.env.world.clock + clock_offset, run_id=f"cloud{self.runners}", target=target,
                    freshness_policy_path=self.policy)
        args.update(ctx_over)
        return PE.RunContext(**args)

    def run(self, **over):
        return PE.run_pipeline(self.runner(**over))

    def show(self, path):
        return git(self.remote, "show", f"data:{path}")

    def tree(self):
        return git(self.remote, "ls-tree", "-r", "--name-only", "data").splitlines()

    def verified(self):
        names = git(self.remote, "ls-tree", "--name-only", "data:pipeline/verified/").split() if any(t.startswith("pipeline/verified/") for t in self.tree()) else []
        return json.loads(self.show(f"pipeline/verified/{names[-1]}")) if names else None


def flag_company(cloud, index=0, with_statement=True, scale=None):
    """Make company `index` need an income-statement check: `Revenues` is larger than contract revenue, so the total is a rule pick."""
    w = cloud.env.world
    cik = cloud.env.ciks[index]
    accn = f"K-{cik}-0"
    w.add_fact(cik, accn, "RevenueFromContractWithCustomerExcludingAssessedTax", 600)
    if with_statement:
        revenue = f"{1000 + cik % 7:,}"
        w.serve_statement(cik, accn, r_page([("us-gaap_Revenues", "Total revenues", [f"$ {revenue}", "900", "800"])], title="STATEMENTS OF OPERATIONS - USD ($)"))
    return cik, accn


def test_a_clean_run_publishes_evidence_ledger_pointer_and_the_verified_dataset_to_the_branch(tmp_path):
    cloud = Cloud(tmp_path)
    r = cloud.run()
    assert r.gate_passed and r.outcome == PE.CHANGES_CAPTURED, r.gate_reasons
    verified = cloud.verified()
    assert verified["details"]["code_commit"] and verified["details"]["dataset"]["annual.csv"]
    rows = list(csv.DictReader(cloud.show("data/annual_engineering_v1/annual.csv").splitlines()))
    assert len(rows) == 3 and json.loads(cloud.show("data/PUBLICATION.json"))["checkpoint_version"] == verified["checkpoint_version"]
    assert any(t.startswith("data/ledger_engineering_v1/facts/") for t in cloud.tree())
    shas = {t.split("/")[-1][:-3] for t in cloud.tree() if t.startswith("pipeline/evidence/blobs/")}
    assert len(shas) >= 6                                                    # every company's filing list and company facts (and more)
    checkpoint = json.loads(cloud.show(f"pipeline/checkpoints/{verified['checkpoint_version']:06d}.json"))
    assert set(checkpoint["evidence_sha256"]) <= shas                       # nothing the ledger names is missing from the branch
    assert not any("TREE.json" in t for t in cloud.tree() if t.startswith("data/"))
    assert "data/annual_engineering_v1/README.md" in cloud.tree()                      # the disclaimer is published with the dataset


def test_every_evidence_file_the_ledger_references_is_on_the_branch_and_re_reads_clean(tmp_path):
    cloud = Cloud(tmp_path)
    flag_company(cloud)
    cloud.run()
    fresh = GT.GitTarget(tmp_path / "audit", cloud.remote, "data")
    referenced = set()
    for part in ("ledger_engineering_v1/sources.csv", "ledger_engineering_v1/fetch_manifest.csv"):
        path = tmp_path / "audit" / "data" / part
        if path.exists():
            referenced |= {r["sha256"] for r in csv.DictReader(path.open()) if r.get("sha256")}
    referenced |= {r["sha256"] for r in csv.DictReader((fresh.root / "trees" / fresh.latest_checkpoint()["state_tree_sha256"] / "statement_manifest.csv").open()) if r["outcome"] == "OK"}
    assert referenced and fresh.verify_remote_evidence(referenced) == []


def test_a_newly_flagged_report_is_verified_automatically_in_the_same_run_with_its_evidence_kept(tmp_path):
    cloud = Cloud(tmp_path)
    cik, accn = flag_company(cloud)
    r = cloud.run()
    assert r.gate_passed, r.gate_reasons
    assert r.requests == 3 * 2 + 2                                           # filing list + company facts per company, plus the two statement requests
    fresh = GT.GitTarget(tmp_path / "audit", cloud.remote, "data")
    state = fresh.root / "trees" / fresh.latest_checkpoint()["state_tree_sha256"]
    check = list(csv.DictReader((state / "statement_checks.csv").open()))
    assert len(check) == 1 and check[0]["status"] == "STATEMENT_ROW" and check[0]["accession"] == accn
    assert fresh.verify_remote_evidence([check[0]["page_sha256"], check[0]["summary_sha256"]]) == []
    row = [r for r in csv.DictReader(cloud.show("data/annual_engineering_v1/annual.csv").splitlines()) if r["cik"] == f"{cik:010d}"][0]
    assert row["revenue_code"] == "VERIFIED_FROM_STATEMENT"
    again = cloud.run()                                                      # nothing flagged any more: no statement request
    assert again.requests == 3 and again.outcome == PE.NO_CHANGE_OK


def test_a_failed_statement_download_is_not_recorded_as_an_answer_and_blocks_until_it_succeeds(tmp_path):
    cloud = Cloud(tmp_path)
    cik, accn = flag_company(cloud)
    cloud.env.world.fail("FilingSummary.xml", times=1)
    r = cloud.run()
    assert not r.gate_passed and any("REVENUE_UNVERIFIED" in x for x in r.gate_reasons)
    assert cloud.verified() is None and not any(t.startswith("data/annual_engineering_v1/") for t in cloud.tree())      # nothing was published as verified
    cloud.env.world.advance(days=1)
    r2 = cloud.run()
    assert r2.gate_passed, r2.gate_reasons
    assert cloud.verified() is not None


def test_a_statement_that_cannot_settle_revenue_blocks_the_gate_until_a_documented_quarantine_accepts_it(tmp_path):
    import pipeline_state as PS
    cloud = Cloud(tmp_path)
    cik, accn = flag_company(cloud, with_statement=False)
    cloud.env.world.serve_statement(cik, accn, r_page([("us-gaap_NetIncomeLoss", "Net income", ["1", "2", "3"])], title="STATEMENTS OF OPERATIONS - USD ($)"))
    r = cloud.run()
    assert not r.gate_passed and any("REVENUE_UNVERIFIED" in x for x in r.gate_reasons)
    entry = {"policy_id": "QP-T", "reason_codes": ["REVENUE_UNVERIFIED"], "cik": cik, "rationale": "documented", "review_by": "2030-01-01"}
    assert cloud.run(policy=PS.QuarantinePolicy((entry,))).gate_passed
    assert cloud.run().requests == 3                                         # the unusable statement was recorded: it is not requested again every day


def test_a_run_that_fails_the_gate_leaves_the_previous_verified_dataset_and_pointer_untouched(tmp_path):
    cloud = Cloud(tmp_path)
    cloud.run()
    before = (cloud.verified(), cloud.show("data/annual_engineering_v1/annual.csv"), cloud.show("data/PUBLICATION.json"))
    cloud.env.world.advance(days=1)
    cloud.env.world.fail(f"CIK{cloud.env.ciks[1]:010d}.json", exc=sec_client.SecError("HTTP 503"), times=5)     # one company cannot be polled
    r = cloud.run()
    assert not r.gate_passed and r.outcome == PE.PARTIAL
    after = (cloud.verified(), cloud.show("data/annual_engineering_v1/annual.csv"), cloud.show("data/PUBLICATION.json"))
    assert after == before                                                   # the last verified dataset is exactly what it was


def test_a_403_during_statement_verification_stops_the_run_and_publishes_nothing_as_verified(tmp_path):
    cloud = Cloud(tmp_path)
    flag_company(cloud)
    cloud.env.world.fail("FilingSummary.xml", exc=sec_client.SecBlocked("HTTP 403"), times=1)
    r = cloud.run()
    assert r.outcome == PE.BLOCKED and not r.gate_passed and cloud.verified() is None


def test_a_run_with_unchanged_data_republishes_nothing(tmp_path):
    cloud = Cloud(tmp_path)
    cloud.run()
    cloud.env.world.advance(days=1)
    verified = cloud.verified()
    dataset = cloud.show("data/annual_engineering_v1/annual.csv")
    r = cloud.run()
    assert r.gate_passed and r.outcome == PE.NO_CHANGE_OK
    assert cloud.verified() == verified and cloud.show("data/annual_engineering_v1/annual.csv") == dataset


def test_runner_loss_a_brand_new_machine_continues_from_what_the_branch_holds(tmp_path):
    cloud = Cloud(tmp_path)
    cloud.run()
    cloud.env.world.advance(days=1)
    cik = cloud.env.ciks[0]
    cloud.env.world.add_filing(cik, "Q-NEW", form="10-Q", filed="2026-12-02", accepted="2026-12-02T10:00:00.000Z", facts=[(3000, "2026-07-01", "2026-09-30")])
    r = cloud.run()                                                          # runner 2 is a different folder: ledger, state, evidence all restored
    assert f"{cik:010d}" in r.captured and r.gate_passed, r.gate_reasons
    fresh = GT.GitTarget(tmp_path / "audit", cloud.remote, "data")
    ledger_dir, state_dir = tmp_path / "a_ledger", tmp_path / "a_state"
    fresh.restore_checkpoint(fresh.latest_checkpoint(), ledger_dir, state_dir)
    facts = list(csv.DictReader((ledger_dir / "facts" / f"CIK{cik:010d}.csv").open()))
    assert any(f["accn"] == "Q-NEW" for f in facts)
    assert len(list(csv.DictReader((ledger_dir / "captures.csv").open()))) == 3 + 1


def test_a_crash_between_evidence_and_checkpoint_leaves_a_branch_that_the_next_runner_can_continue(tmp_path):
    cloud = Cloud(tmp_path)

    class Crash(BaseException):
        pass

    def boom(point):
        if point == "after_evidence_publish":
            raise Crash()
    PE.FAULT = boom
    dying = cloud.runner()
    dying.target.release = lambda fence, now: None                           # a killed process never gets to release its lease
    with pytest.raises(Crash):
        PE.run_pipeline(dying)
    PE.FAULT = None
    assert cloud.verified() is None and any(t.startswith("pipeline/evidence/blobs/") for t in cloud.tree())      # evidence is there, no ledger refers to it yet
    cloud.env.world.advance(hours=4)                                          # the dead runner's lease expires
    r = cloud.run()
    assert r.gate_passed, r.gate_reasons
    leases = [json.loads(cloud.show(t)) for t in cloud.tree() if t.startswith("pipeline/lease/")]
    assert [l["takeover_of"] for l in leases if l["takeover_of"]] and any(l["state"] == "released" for l in leases[-1:])     # B took over, then released


def test_a_paused_runner_that_wakes_up_after_a_takeover_cannot_publish(tmp_path):
    """Runner A is paused just before it advances LATEST_VERIFIED; its lease expires; runner B takes over and publishes; A resumes and is refused."""
    cloud = Cloud(tmp_path)
    cloud.run()                                                              # a first verified state
    cloud.env.world.advance(days=1)
    cik = cloud.env.ciks[0]
    cloud.env.world.add_filing(cik, "Q-NEW", form="10-Q", filed="2026-12-02", accepted="2026-12-02T10:00:00.000Z", facts=[(3000, "2026-07-01", "2026-09-30")])
    ctx_a = cloud.runner()
    seen = {}

    def pause(point):
        if point == "before_verified" and "b" not in seen:
            seen["b"] = True
            PE.FAULT = None
            seen["result_b"] = PE.run_pipeline(cloud.runner(clock_offset=timedelta(hours=4)))   # B's clock says A's lease is long expired
    PE.FAULT = pause
    with pytest.raises(PT.LeaseLost):
        PE.run_pipeline(ctx_a)
    assert seen["result_b"].gate_passed, seen["result_b"].gate_reasons
    verified = cloud.verified()
    assert verified["details"]["run_id"] == "cloud3" and verified["lease_version"] > 1       # B's record; A never wrote its own
    assert len([t for t in cloud.tree() if t.startswith("pipeline/verified/")]) == 2          # the first run's and B's


def test_two_runners_started_together_cannot_both_publish(tmp_path):
    cloud = Cloud(tmp_path)
    a, b = cloud.runner(), cloud.runner()
    PE.run_pipeline(a)                                                       # A holds the lease while it runs and releases it at the end
    ctx_b_stale = b                                                          # B was created before A finished and started from the older branch head
    b.target.sync = lambda: None
    with pytest.raises(PT.TargetError):
        PE.run_pipeline(ctx_b_stale)                                         # its stale view cannot take a lease: the branch head moved
    assert cloud.verified()["details"]["run_id"] == "cloud1"


def test_the_run_refuses_a_source_version_other_than_the_one_it_was_told_to_run(tmp_path):
    cloud = Cloud(tmp_path)
    prov = provenance.Provenance(commit="abc1234", source_dirty=False, data_dirty=False)
    leases_before = cloud.tree()
    with pytest.raises(PE.PipelineAbort, match="must run"):
        cloud.run(prov=prov, expect_commit="ffff999")
    with pytest.raises(PE.PipelineAbort, match="modified"):
        cloud.run(prov=provenance.Provenance(commit="abc1234", source_dirty=True), require_clean_source=True)
    with pytest.raises(PE.PipelineAbort, match="modified"):
        cloud.run(prov=provenance.Provenance(), require_clean_source=True)       # state unknown is not clean
    assert cloud.tree() == leases_before                                     # refused BEFORE any lease or write
    assert cloud.run(prov=prov, expect_commit="abc1234", require_clean_source=True).gate_passed
    assert cloud.verified()["details"]["code_commit"] == "abc1234"
    assert "Code-Commit: abc1234" in git(cloud.remote, "log", "--format=%B", "data")


def test_the_branch_never_contains_credentials_or_main_only_files(tmp_path, monkeypatch):
    monkeypatch.setenv("PIPELINE_GIT_TOKEN", "ghs_SECRETSECRET1234567890")
    cloud = Cloud(tmp_path)
    cloud.run()
    dump = subprocess.run(["git", "--git-dir", cloud.remote, "grep", "-I", "-l", "ghs_SECRET", "data"], capture_output=True, text=True)
    assert dump.stdout == ""
    assert not any(t in ("app.py", "financials.py") or t.startswith(".streamlit") for t in cloud.tree())


# ---------------------------------------------------------------------------------------------------------------
# M3: the quarterly dataset, its gate and its statement verification (opt-in; the cloud ledger stays M2 until an approved cutover)
# ---------------------------------------------------------------------------------------------------------------
QPOLICY = {"policy_id": "FP-2", "required_metrics": ["revenue"], "max_filing_gap_days": 150, "lag_grace_days": 14}


def with_quarters(cloud, flag_latest=False):
    """three 10-Qs of the open year for every company (recent by the fake clock); optionally make company 0's newest revenue a rule pick that needs a statement"""
    w = cloud.env.world
    for cik in cloud.env.ciks:
        for slot, (start, end, filed) in enumerate((("2026-01-01", "2026-03-31", "2026-05-05"), ("2026-04-01", "2026-06-30", "2026-08-05"),
                                                    ("2026-07-01", "2026-09-30", "2026-11-05")), 1):
            w.add_filing(cik, f"Q{slot}-{cik}", form="10-Q", filed=filed, report=end, accepted=f"{filed}T12:00:00.000Z", facts=[(200 + slot, start, end)])
    cloud.qpolicy = cloud.tmp / "quarterly_policy.json"
    cloud.qpolicy.write_text(json.dumps(QPOLICY))
    cik = cloud.env.ciks[0]
    if flag_latest:
        w.add_fact(cik, f"Q3-{cik}", "RevenueFromContractWithCustomerExcludingAssessedTax", 100.0, "2026-07-01", "2026-09-30", form="10-Q", filed="2026-11-05")
        from test_statement_check import r_page_groups
        page = r_page_groups([("us-gaap_Revenues", "Total revenues", ["203", "190"])], [("3 Months Ended", ["Sep. 30, 2026", "Sep. 30, 2025"])], title="STATEMENTS - USD ($)")
        w.serve_statement(cik, f"Q3-{cik}", page, short_name="CONDENSED CONSOLIDATED STATEMENTS OF OPERATIONS")
    return cik


def test_the_quarterly_dataset_is_published_beside_the_annual_one_in_the_verified_commit(tmp_path):
    cloud = Cloud(tmp_path)
    with_quarters(cloud)
    r = cloud.run(quarterly_policy_path=cloud.qpolicy)
    assert r.gate_passed, r.gate_reasons
    tree = cloud.tree()
    assert {f"data/quarterly_engineering_v1/{n}" for n in ("quarterly.csv", "ttm.csv", "freshness.csv", "calendar.csv", "issues.csv", "MANIFEST.json", "README.md")} <= set(tree)
    assert "data/annual_engineering_v1/annual.csv" in tree and not any(t.startswith("data/annual_engineering_v1/quarterly") for t in tree)    # separate folders
    details = cloud.verified()["details"]["dataset"]
    assert "quarterly/quarterly.csv" in details and "annual.csv" in details
    manifest = json.loads(cloud.show("data/quarterly_engineering_v1/MANIFEST.json"))
    assert manifest["currentness_counts"] == {"CURRENT": 3} and manifest["inputs"]["scope_id"] == "m2-scope-1"
    again = cloud.run(quarterly_policy_path=cloud.qpolicy)                                # nothing changed: nothing republished
    assert again.gate_passed and cloud.verified()["version"] == 1


def test_a_quarterly_freshness_issue_blocks_the_pointer_and_only_a_documented_quarantine_accepts_it(tmp_path):
    import pipeline_state as PS
    cloud = Cloud(tmp_path)
    cloud.qpolicy = tmp_path / "quarterly_policy.json"
    cloud.qpolicy.write_text(json.dumps(QPOLICY))                                          # the default fake world: the only filings are old (a 10-K from February)
    r = cloud.run(quarterly_policy_path=cloud.qpolicy, freshness_policy_path=None)
    assert not r.gate_passed and any("STALE_FILINGS" in x for x in r.gate_reasons)
    assert cloud.verified() is None and not any(t.startswith("data/quarterly_engineering_v1/") for t in cloud.tree())
    entries = tuple({"policy_id": f"QP-{i}", "reason_codes": ["STALE_FILINGS", "FILING_OVERDUE"], "cik": cik, "rationale": "documented", "review_by": "2030-01-01"} for i, cik in enumerate(cloud.env.ciks))
    ok = cloud.run(quarterly_policy_path=cloud.qpolicy, freshness_policy_path=None, policy=PS.QuarantinePolicy(entries))
    assert ok.gate_passed and "data/quarterly_engineering_v1/freshness.csv" in cloud.tree()
    assert "STALE" in cloud.show("data/quarterly_engineering_v1/freshness.csv")            # accepted, but never labelled current


def test_a_flagged_newest_10q_is_verified_automatically_and_its_statement_evidence_is_published_first(tmp_path):
    cloud = Cloud(tmp_path)
    cik = with_quarters(cloud, flag_latest=True)
    r = cloud.run(quarterly_policy_path=cloud.qpolicy)
    assert r.gate_passed, r.gate_reasons
    assert r.requests == 3 * 2 + 2                                                          # polls + company facts, plus the two statement requests
    fresh = GT.GitTarget(tmp_path / "audit", cloud.remote, "data")
    state = fresh.root / "trees" / fresh.latest_checkpoint()["state_tree_sha256"]
    checks = list(csv.DictReader((state / "statement_checks_quarterly.csv").open()))
    assert len(checks) == 1 and checks[0]["form"] == "10-Q" and checks[0]["status"] == "STATEMENT_ROW" and checks[0]["period_end"] == "2026-09-30"
    assert fresh.verify_remote_evidence([checks[0]["page_sha256"], checks[0]["summary_sha256"]]) == []
    rows = [x for x in csv.DictReader(cloud.show("data/quarterly_engineering_v1/quarterly.csv").splitlines())
            if x["cik"] == f"{cik:010d}" and x["metric"] == "revenue" and x["fiscal_year"] == "2026" and x["fiscal_quarter"] == "3"]
    assert len(rows) == 1 and rows[0]["check"] == "STATEMENT_AGREES"
    assert cloud.run(quarterly_policy_path=cloud.qpolicy).requests == 3                      # the answer is on file
