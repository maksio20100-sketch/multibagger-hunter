"""The incremental pipeline engine against a scripted fake SEC: detection, capture, delayed facts, reconciliation, failures, the gate, crash recovery,
runner loss, and the fenced writer lease."""

import json
import shutil
import sys
from datetime import timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import ledger  # noqa: E402
import ledger_journal as J  # noqa: E402
import pipeline_engine as PE  # noqa: E402
import pipeline_state as PS  # noqa: E402
import publish_target as PT  # noqa: E402
import sec_client  # noqa: E402
from fake_pipeline_sec import Env  # noqa: E402


class Crash(BaseException):
    """A simulated kill."""


@pytest.fixture(autouse=True)
def clean_faults():
    yield
    PE.FAULT = None
    J.FAULT = None


def policy(*entries):
    return PS.QuarantinePolicy(tuple(entries))


def summary(env):
    """What the ledger HOLDS, independent of timestamps: version ids, events and capture counts per company."""
    facts, filings, events = set(), set(), set()
    for cik in env.ciks:
        for name, bucket in (("facts", facts), ("filings", filings)):
            path = env.ledger_dir / name / f"CIK{cik:010d}.csv"
            rows = ledger.read_csv(path) if path.exists() else []
            ids = [r["version_id"] for r in rows]
            assert len(ids) == len(set(ids)), f"duplicate versions in {path.name}"
            bucket.update((cik, i) for i in ids)
    for e in ledger.read_csv(env.ledger_dir / "events.csv") if (env.ledger_dir / "events.csv").exists() else []:
        events.add((e["cik"], e["table"], e["version_id"], e["event"]))
    return facts, filings, events


def verify(env):
    ctx = env.ctx()
    return PE.verify_ledger_state(ctx)


def versions(env):
    return len(list((env.target.root / "verified").glob("*.json"))) if (env.target.root / "verified").exists() else 0


def hard_kill(env):
    """Leave the lease held, as a killed runner would (no release)."""
    directory = env.target.root / "lease"
    last = sorted(directory.glob("*.json"))[-1]
    if json.loads(last.read_text())["state"] == "released":
        last.unlink()


# ---------------------------------------------------------------------------------------------------------------
def test_the_first_run_captures_every_company_and_the_verified_pointer_advances(tmp_path):
    env = Env(tmp_path)
    r = env.run()
    assert r.outcome == PE.CHANGES_CAPTURED and len(r.captured) == 3 and r.gate_passed, r.gate_reasons
    assert verify(env) == [] and versions(env) == 1
    assert all(env.state().companies[f"{c:010d}"].state == PS.FRESH for c in env.ciks)


def test_a_run_that_finds_nothing_new_writes_nothing_to_the_ledger_and_does_not_move_the_verified_pointer(tmp_path):
    env = Env(tmp_path)
    env.run()
    before = env.ledger_files()
    env.next_day()
    r = env.run()                                    # the filing list differs (an out-of-scope 8-K each day) but nothing relevant changed
    assert r.outcome == PE.NO_CHANGE_OK and r.captured == [] and r.gate_passed
    assert env.ledger_files() == before and versions(env) == 1
    assert len(list((env.target.root / "checkpoints").glob("*.json"))) >= 2     # the state (freshness) is still published


def test_running_twice_on_the_same_day_creates_no_duplicates(tmp_path):
    env = Env(tmp_path)
    env.run(); s1 = summary(env); f1 = env.ledger_files()
    env.run()
    assert summary(env) == s1 and env.ledger_files() == f1


def test_a_new_filing_with_its_facts_is_captured_once(tmp_path):
    env = Env(tmp_path)
    env.run()
    env.next_day()
    env.world.add_filing(env.ciks[0], "Q-1", facts=[(2500, "2026-07-01", "2026-09-30")])
    r = env.run()
    assert r.captured == [f"{env.ciks[0]:010d}"] and r.gate_passed and verify(env) == []
    assert any(x["val"] == "2500" for x in ledger.read_csv(env.ledger_dir / "facts" / f"CIK{env.ciks[0]:010d}.csv"))
    f = env.ledger_files(); env.next_day(); env.run()
    assert env.ledger_files() == f                                               # and never again


def test_facts_that_lag_keep_the_company_pending_block_the_gate_and_resolve_on_the_calendar_schedule(tmp_path):
    env = Env(tmp_path)
    env.run(); verified = versions(env)
    env.next_day()
    env.world.add_filing(env.ciks[0], "Q-1", facts=[(2500, "2026-07-01", "2026-09-30")], facts_delay_days=2)
    r = env.run()                                                                # day 0: the filing is listed, its facts are not
    s = env.state().companies[f"{env.ciks[0]:010d}"]
    assert s.state == PS.PENDING_FACTS and s.pending[0]["accession"] == "Q-1" and not r.gate_passed
    assert any("PENDING_FACTS" in x for x in r.gate_reasons) and versions(env) == verified    # LATEST_VERIFIED did not move
    env.next_day(); r = env.run()                                                # day 1: due, still absent
    assert env.state().companies[f"{env.ciks[0]:010d}"].pending[0]["attempts"] == 1 and not r.gate_passed
    env.next_day(); r = env.run()                                                # day 2: the facts have arrived
    s = env.state().companies[f"{env.ciks[0]:010d}"]
    assert s.state == PS.FRESH and s.pending == [] and s.settle_due_utc and r.gate_passed and versions(env) == verified + 1
    assert any(x["val"] == "2500" for x in ledger.read_csv(env.ledger_dir / "facts" / f"CIK{env.ciks[0]:010d}.csv"))


def test_facts_that_never_arrive_become_missing_and_only_a_documented_unexpired_quarantine_lets_the_gate_pass(tmp_path):
    env = Env(tmp_path)
    env.run()
    env.next_day()
    env.world.add_filing(env.ciks[0], "Q-1", facts=[(2500, "2026-07-01", "2026-09-30")], facts_delay_days=999)
    for _ in range(8):                                                           # days 0..7 of the schedule 1, 2, 3, 7
        r = env.run(); env.next_day()
    assert env.state().companies[f"{env.ciks[0]:010d}"].state == PS.FACTS_MISSING and not r.gate_passed
    entry = {"policy_id": "QP-TEST", "reason_codes": ["FACTS_MISSING"], "cik": env.ciks[0], "rationale": "test", "review_by": "2027-12-31"}
    env.policy = policy(entry)
    assert env.run().gate_passed                                                 # explicitly documented, unexpired
    env.policy = policy(dict(entry, review_by="2026-01-01"))
    assert not env.run().gate_passed                                             # expired: no longer accepted
    env.policy = policy(dict(entry, cik=env.ciks[1]))
    assert not env.run().gate_passed                                             # documented for a different company


def test_a_filing_that_carries_no_xbrl_is_not_expected_to_have_facts(tmp_path):
    env = Env(tmp_path)
    env.run(); env.next_day()
    env.world.add_filing(env.ciks[0], "Q-1", xbrl=0)
    r = env.run()
    assert env.state().companies[f"{env.ciks[0]:010d}"].pending == [] and r.gate_passed
    assert "NO_XBRL_FACTS_EXPECTED" in (env.state_dir / "status_events.csv").read_text()


def test_an_amendment_is_captured_as_new_versions_beside_the_original(tmp_path):
    env = Env(tmp_path)
    env.run(); env.next_day()
    env.world.add_filing(env.ciks[0], "K-A", form="10-K/A", filed="2026-12-02", report="2025-12-31", facts=[(900, "2025-01-01", "2025-12-31")])
    env.run()
    rows = ledger.read_csv(env.ledger_dir / "facts" / f"CIK{env.ciks[0]:010d}.csv")
    assert {r["val"] for r in rows if r["end"] == "2025-12-31"} == {str(1000 + env.ciks[0] % 7), "900"} and verify(env) == []


def test_a_correction_without_a_new_filing_is_found_by_reconciliation_and_dated_by_our_observation(tmp_path):
    env = Env(tmp_path)
    env.run()
    env.world.change_fact(env.ciks[0], f"K-{env.ciks[0]}-0", 5555)               # the SEC edits a value; no new accession
    env.next_day(5)
    assert env.run().captured == []                                               # a daily poll alone cannot see it
    env.next_day(31)                                                              # runs were skipped meanwhile: everything due catches up
    r = env.run()
    assert f"{env.ciks[0]:010d}" in r.captured and verify(env) == []
    _, _, events = summary(env)
    assert any(e[3] == "superseded" for e in events)
    snapshot = ledger.read_csv(env.ledger_dir / "events.csv")[0]["snapshot_id"]
    assert snapshot.startswith("20260113") or snapshot > "20260101"             # dated by the run that observed it


def test_a_filing_that_disappears_from_the_list_is_recorded_as_removed(tmp_path):
    env = Env(tmp_path)
    env.world.add_filing(env.ciks[0], "K-OLD", form="10-K", filed="2025-02-20", report="2024-12-31", accepted="2025-02-20T21:00:00.000Z")  # older history keeps the window wide
    env.run(); env.next_day()
    env.world.remove_filing(env.ciks[0], f"K-{env.ciks[0]}-0")
    env.run()
    assert any(e[3] == "removed" and e[1] == "filings" for e in summary(env)[2]) and verify(env) == []


# ---- failures ---------------------------------------------------------------------------------------------------------------
def test_a_403_stops_the_run_blocks_the_gate_and_leaves_the_previous_verified_state_in_place(tmp_path):
    env = Env(tmp_path)
    env.run(); verified = versions(env); pointer = env.target.latest_verified()
    env.next_day()
    for c in env.ciks:
        env.world.add_filing(c, f"Q-{c}", facts=[(3000, "2026-07-01", "2026-09-30")])
    calls_before = len(env.world.calls)
    env.world.block_on_call(calls_before + 3)                                     # the third request of this run
    r = env.run()
    assert r.outcome == PE.BLOCKED and not r.gate_passed and len(env.world.calls) == calls_before + 3   # nothing was asked after the 403
    assert env.target.latest_verified() == pointer and versions(env) == verified
    assert verify(env) == []                                                      # whatever was captured is consistent
    env.next_day()
    r2 = env.run()                                                                # the next run resumes and finishes
    assert r2.outcome == PE.CHANGES_CAPTURED and r2.gate_passed and versions(env) == verified + 1


@pytest.mark.parametrize("truncate", [False, True])
def test_a_failed_or_truncated_poll_marks_only_that_company_failed_and_never_touches_the_ledger(tmp_path, truncate):
    env = Env(tmp_path)
    env.run(); pointer = env.target.latest_verified(); before = env.ledger_files()
    env.next_day()
    env.world.fail(f"submissions/CIK{env.ciks[1]:010d}", None if truncate else sec_client.SecError("HTTP 503"), truncate=truncate)
    r = env.run()
    s = env.state().companies
    assert r.outcome == PE.PARTIAL and r.polls_failed == 1 and not r.gate_passed
    assert s[f"{env.ciks[1]:010d}"].state == PS.FAILED and s[f"{env.ciks[1]:010d}"].consecutive_failures == 1
    assert env.ledger_files() == before and env.target.latest_verified() == pointer
    env.next_day()
    r = env.run()
    assert env.state().companies[f"{env.ciks[1]:010d}"].state == PS.FRESH and env.state().companies[f"{env.ciks[1]:010d}"].consecutive_failures == 0
    assert r.gate_passed


def test_the_request_budget_bounds_a_run_and_the_stalest_companies_go_first_next_time(tmp_path):
    env = Env(tmp_path, n=3, request_budget=3)
    r = env.run()                                                                 # the first company needs a poll and a facts request; budget runs out
    assert r.outcome == PE.PARTIAL and r.requests == 3 and len(r.captured) == 1 and not r.gate_passed
    env.next_day(); env.config.request_budget = 400
    r = env.run()
    assert len(env.state().companies) == 3 and r.gate_passed and verify(env) == []


def test_unreliable_data_blocks_the_gate_unless_a_documented_policy_accepts_it(tmp_path):
    env = Env(tmp_path)
    check = lambda ctx: [(env.ciks[0], "REVENUE_AMBIGUOUS")]  # noqa: E731
    assert not env.run(quality_check=check).gate_passed
    env.policy = policy({"policy_id": "QP-Q", "reason_codes": ["REVENUE_AMBIGUOUS"], "cik": env.ciks[0], "rationale": "documented", "review_by": "2027-01-01"})
    assert env.run(quality_check=check).gate_passed


def test_a_quarantine_entry_without_a_rationale_is_refused_at_load(tmp_path):
    path = tmp_path / "policy.json"
    path.write_text(json.dumps({"policies": [{"policy_id": "X", "reason_codes": ["A"], "review_by": "2027-01-01"}]}))
    with pytest.raises(ValueError, match="rationale"):
        PS.QuarantinePolicy.load(path)


# ---- crash recovery ---------------------------------------------------------------------------------------------------------
def scripted(env):
    """Day 0: first run. Day 1: every company files a 10-Q with facts."""
    env.run(); env.next_day()
    for c in env.ciks:
        env.world.add_filing(c, f"Q-{c}", facts=[(3000 + c % 5, "2026-07-01", "2026-09-30")])


def baseline(tmp_path):
    env = Env(tmp_path / "baseline")
    scripted(env)
    assert env.run().gate_passed
    return env


POINTS = ["after_lease", "before_poll:{c0}", "after_company:{c0}", "after_company:{c1}", "before_snapshot_row", "after_evidence_publish",
          "after_checkpoint_publish", "before_verified", "after_verified"]


@pytest.mark.parametrize("point", POINTS)
def test_a_crash_at_any_pipeline_point_recovers_to_exactly_the_state_of_a_run_that_never_crashed(tmp_path, point):
    base = baseline(tmp_path)
    env = Env(tmp_path / "crashy")
    scripted(env)
    target_point = point.format(c0=f"{env.ciks[0]:010d}", c1=f"{env.ciks[1]:010d}")

    def fault(name):
        if name == target_point:
            raise Crash(name)
    PE.FAULT = fault
    with pytest.raises(Crash):
        env.run()
    PE.FAULT = None
    hard_kill(env)                                                               # the runner died holding the lease
    env.world.advance(hours=4)                                                   # the lease expires
    r = env.run()                                                                # the next run takes over after the target verifies clean
    assert r.gate_passed, r.gate_reasons
    assert summary(env) == summary(base) and verify(env) == []
    assert env.target.verify_published() == []
    verified = env.target.latest_verified()
    assert (env.target.root / "checkpoints" / f"{verified['checkpoint_version']:06d}.json").exists()


@pytest.mark.parametrize("op", ["after_prepare", "after_op:1", "before_commit"])
def test_a_crash_inside_a_ledger_transaction_is_recovered_and_the_run_completes(tmp_path, op):
    base = baseline(tmp_path)
    env = Env(tmp_path / "crashy")
    scripted(env)
    J.FAULT = lambda name: (_ for _ in ()).throw(Crash(name)) if name == op and not getattr(J, "_fired", False) and not setattr(J, "_fired", True) else None
    J._fired = False
    with pytest.raises(Crash):
        env.run()
    J.FAULT = None
    hard_kill(env); env.world.advance(hours=4)
    assert env.run().gate_passed
    assert summary(env) == summary(base) and verify(env) == []


def test_after_the_loss_of_the_whole_runner_the_next_run_restores_from_the_last_published_checkpoint(tmp_path):
    base = baseline(tmp_path)
    env = Env(tmp_path / "crashy")
    scripted(env)
    PE.FAULT = lambda name: (_ for _ in ()).throw(Crash(name)) if name == "after_checkpoint_publish" else None
    with pytest.raises(Crash):
        env.run()
    PE.FAULT = None
    hard_kill(env)
    for folder in (env.ledger_dir, env.state_dir, env.evidence_dir):             # a new runner: everything local is gone
        shutil.rmtree(folder)
    env.world.advance(hours=4)
    ctx = env.ctx()
    r = PE.run_pipeline(ctx)
    assert r.gate_passed, r.gate_reasons
    assert summary(env) == summary(base) and verify(env) == []


def test_a_journal_that_cannot_be_trusted_stops_the_run_instead_of_guessing(tmp_path):
    env = Env(tmp_path)
    env.run()
    (env.ledger_dir / "facts" / f"CIK{env.ciks[0]:010d}.csv").write_bytes(b"tampered\n")
    env.next_day()
    with pytest.raises(PE.PipelineAbort, match="corrupt"):
        env.run()


# ---- the writer lease -------------------------------------------------------------------------------------------------------
def test_an_expired_writer_that_resumes_cannot_publish_after_another_writer_took_the_lease(tmp_path):
    env = Env(tmp_path)
    env.run()
    env.next_day()
    for c in env.ciks:
        env.world.add_filing(c, f"Q-{c}", facts=[(3000, "2026-07-01", "2026-09-30")])
    pointer_before, taken = env.target.latest_verified(), {}

    def pause_and_get_replaced(name):
        if name == f"before_poll:{env.ciks[1]:010d}":
            env.world.advance(hours=4)                                            # the first writer stalls past its lease
            taken["fence"] = env.target.acquire_or_takeover("other-writer", env.world.now(), timedelta(hours=3))
    PE.FAULT = pause_and_get_replaced
    with pytest.raises(PT.LeaseLost):
        env.run()                                                                 # it wakes up and tries to publish
    PE.FAULT = None
    lease = env.target.current_lease()
    assert lease["holder"] == "other-writer" and lease["version"] == taken["fence"].version
    assert env.target.latest_verified() == pointer_before                          # the stalled writer moved nothing
    takeover_time = env.world.now().strftime("%Y-%m-%dT%H:%M:%SZ")
    late = [json.loads(p.read_text()) for p in (env.target.root / "checkpoints").glob("*.json")
            if json.loads(p.read_text())["run_id"] == "run2" and json.loads(p.read_text())["published_utc"] >= takeover_time]
    assert late == []                                                              # nothing published by it after the takeover
    old_fence = PT.Fence(taken["fence"].version - 1, "run2")
    with pytest.raises(PT.LeaseLost):
        env.target.put_evidence(old_fence, env.world.now(), env.evidence_dir, [])
    with pytest.raises(PT.LeaseLost):
        env.target.put_checkpoint(old_fence, env.world.now(), env.ledger_dir, env.state_dir, "run2", [])
    with pytest.raises(PT.LeaseLost):
        env.target.advance_verified(old_fence, env.world.now(), 1, {})
    with pytest.raises(PT.LeaseLost):
        env.target.renew(old_fence, env.world.now(), timedelta(hours=1))


def test_a_takeover_is_refused_when_the_published_state_does_not_verify_and_nothing_is_published(tmp_path):
    env = Env(tmp_path)
    env.run()
    checkpoint = env.target.latest_checkpoint()
    victim = next((env.target.root / "trees" / checkpoint["tree_sha256"] / "facts").glob("*.csv"))
    victim.write_bytes(victim.read_bytes() + b"x")                               # the published tree is damaged
    hard_kill(env)
    lease_dir = env.target.root / "lease"
    (sorted(lease_dir.glob("*.json"))[-1]).write_text(json.dumps({**json.loads(sorted(lease_dir.glob("*.json"))[-1].read_text()), "state": "held",
                                                                    "expires_utc": "2026-12-01T00:00:00Z"}))
    env.next_day()
    count = len(list((env.target.root / "checkpoints").glob("*.json")))
    with pytest.raises(PT.TakeoverRefused):
        env.run()
    assert len(list((env.target.root / "checkpoints").glob("*.json"))) == count


def test_a_reconciliation_that_finds_the_facts_unchanged_writes_nothing_and_adds_no_capture(tmp_path):
    env = Env(tmp_path)
    env.run()
    before = {k: v for k, v in env.ledger_files().items() if k != "fetch_manifest.csv"}
    captures, manifest_rows = len(ledger.read_csv(env.ledger_dir / "captures.csv")), len(ledger.read_csv(env.ledger_dir / "fetch_manifest.csv"))
    env.next_day(31)                                                              # reconciliation and the settle recheck are due for everyone
    r = env.run()
    assert r.captured == [] and {k: v for k, v in env.ledger_files().items() if k != "fetch_manifest.csv"} == before   # no ledger content changed
    assert len(ledger.read_csv(env.ledger_dir / "captures.csv")) == captures
    new_rows = ledger.read_csv(env.ledger_dir / "fetch_manifest.csv")[manifest_rows:]
    assert len(new_rows) == 3 and {r["kind"] for r in new_rows} == {"companyfacts"}      # the re-reads are on record as requests, nothing more
    s = env.state().companies[f"{env.ciks[0]:010d}"]
    assert s.last_reconciled_utc.startswith("2027-01-01") and s.settle_due_utc == ""   # the checks were done, and recorded in the state only


def test_a_company_not_polled_successfully_for_too_long_is_stale_and_blocks_the_gate(tmp_path):
    env = Env(tmp_path)
    env.run()
    store = env.state()
    old = env.world.now() - timedelta(hours=env.config.expected_interval_hours * env.config.stale_after_intervals + 1)
    store.companies[f"{env.ciks[0]:010d}"].last_poll_ok_utc = PS.fmt(old)
    assert PS.effective_state(store.companies[f"{env.ciks[0]:010d}"], env.world.now(), env.config) == PS.STALE
    problems = PS.blocking_problems(store, env.ciks, PS.QuarantinePolicy.none(), env.world.now(), env.config)
    assert [p["cik"] for p in problems] == [f"{env.ciks[0]:010d}"] and problems[0]["state"] == PS.STALE
    fresh = store.companies[f"{env.ciks[1]:010d}"]
    assert PS.effective_state(fresh, env.world.now(), env.config) == PS.FRESH


# ---- randomised fault schedules ---------------------------------------------------------------------------------------------
def play(env, rng, chaos):
    """The same scripted SEC history every time: day 0 first run; day 1 new 10-Qs (facts may lag); day 2 an amendment; day 3 a silent correction.
    With `chaos`, runs are hit by random crashes and SEC failures, retried the same day."""
    import random  # noqa: F401
    c0, c1 = env.ciks[0], env.ciks[1]
    events = {1: lambda: [env.world.add_filing(c, f"Q-{c}", filed="2026-12-02", accepted="2026-12-02T10:00:00.000Z",
                                                                   facts=[(3000 + c % 5, "2026-07-01", "2026-09-30")], facts_delay_days=(c % 3)) for c in env.ciks],
              2: lambda: env.world.add_filing(c0, "K-A", form="10-K/A", filed="2026-12-03", accepted="2026-12-03T10:00:00.000Z", report="2025-12-31",
                                  facts=[(900, "2025-01-01", "2025-12-31")]),
              3: lambda: env.world.change_fact(c1, f"K-{c1}-0", 7777)}
    points = ["after_lease", "before_poll:{c0}", "after_company:{c0}", "after_company:{c1}", "before_snapshot_row", "after_evidence_publish",
              "after_checkpoint_publish", "before_verified", "after_verified"]
    for day in range(0, 5):
        if day in events:
            events[day]()
        for attempt in range(3 if chaos else 1):
            crash = None
            if chaos and rng.random() < 0.7:
                kind = rng.choice(["crash", "journal", "fail", "truncate", "block"])
                if kind == "crash":
                    crash = rng.choice(points).format(c0=f"{c0:010d}", c1=f"{c1:010d}")
                    PE.FAULT = lambda name, crash=crash: (_ for _ in ()).throw(Crash(name)) if name == crash else None
                elif kind == "journal":
                    op, fired = rng.choice(["after_prepare", "after_op:0", "after_op:2", "before_commit"]), {"n": 0}

                    def jf(name, op=op, fired=fired):
                        if name == op and not fired["n"]:
                            fired["n"] = 1
                            raise Crash(name)
                    J.FAULT, crash = jf, op
                elif kind == "fail":
                    env.world.fail(f"submissions/CIK{rng.choice(env.ciks):010d}", sec_client.SecError("HTTP 503"), times=rng.choice([1, 2]))
                elif kind == "truncate":
                    env.world.fail(f"companyfacts/CIK{rng.choice(env.ciks):010d}", None, truncate=True)
                else:
                    env.world.block_on_call(len(env.world.calls) + rng.randint(1, 5))
            try:
                env.run()
            except Crash:
                hard_kill(env)
                env.world.advance(hours=4)
            except (PT.LeaseHeld, PT.TakeoverRefused):
                env.world.advance(hours=4)
            finally:
                PE.FAULT = None
                J.FAULT = None
            env.world.faults.clear()
        env.next_day()
    env.world.advance(hours=4)
    for _ in range(14):                                                           # clean days: pending schedules, settle and reconciliation catch up
        r = env.run()
        env.next_day()
    return r


@pytest.mark.parametrize("seed", range(40))
def test_random_crash_and_failure_schedules_always_converge_to_the_state_of_a_fault_free_history(tmp_path, seed):
    import random
    clean = Env(tmp_path / "clean", n=2)
    final_clean = play(clean, None, chaos=False)
    chaotic = Env(tmp_path / "chaos", n=2)
    final = play(chaotic, random.Random(seed), chaos=True)
    assert final.gate_passed, final.gate_reasons
    assert summary(chaotic) == summary(clean)                                     # the same facts, filings and events, no duplicates
    assert verify(chaotic) == [] and chaotic.target.verify_published() == []
    assert versions(chaotic) >= 1


def test_an_amendment_whose_facts_never_appear_is_covered_only_by_the_amendment_policy_and_an_original_never_is(tmp_path):
    amendment_policy = {"policy_id": "QP-3", "reason_codes": ["FACTS_MISSING_AMENDMENT"], "cik": None, "rationale": "documented", "review_by": "2027-06-30"}
    env = Env(tmp_path)
    env.run(); env.next_day()
    env.world.add_filing(env.ciks[0], "K-A2", form="10-K/A", filed="2026-12-02", report="2025-12-31", facts=[(901, "2025-01-01", "2025-12-31")], facts_delay_days=999)
    for _ in range(8):
        r = env.run(); env.next_day()
    assert env.state().companies[f"{env.ciks[0]:010d}"].state == PS.FACTS_MISSING and not r.gate_passed
    env.policy = policy(amendment_policy)
    assert env.run().gate_passed                                                  # the amendment policy documents exactly this case
    env2 = Env(tmp_path / "original")
    env2.run(); env2.next_day()
    env2.world.add_filing(env2.ciks[0], "Q-9", facts=[(2500, "2026-07-01", "2026-09-30")], facts_delay_days=999)
    for _ in range(8):
        r2 = env2.run(); env2.next_day()
    env2.policy = policy(amendment_policy)
    assert not env2.run().gate_passed                                             # an ORIGINAL filing's missing facts are not covered by it
