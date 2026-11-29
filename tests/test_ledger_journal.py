"""Journalled ledger writes: crash at every point, verified recovery, the history chain, locking, runner-loss classification."""

import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import ledger  # noqa: E402
import ledger_journal as J  # noqa: E402

NOW = lambda: datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)  # noqa: E731
COLS = ["id", "value"]


class Crash(BaseException):
    """A simulated kill of the process (BaseException so no ordinary handler swallows it)."""


@pytest.fixture(autouse=True)
def no_leftover_fault():
    yield
    J.FAULT = None


def crash_at(point):
    def fault(name):
        if name == point:
            raise Crash(name)
    J.FAULT = fault


@pytest.fixture
def world(tmp_path):
    led, ev = tmp_path / "ledger", tmp_path / "evidence"
    sha = ledger.store_blob(ev, b"raw SEC bytes")
    return led, ev, sha


def appends(led, tag, n=3):
    return [(led / f"file{i}.csv", COLS, [{"id": f"{tag}{i}", "value": str(i)}]) for i in range(n)]


def snapshot(led):
    """Every ledger file's exact bytes (journal and checkpoint excluded)."""
    return {str(p.relative_to(led)): p.read_bytes() for p in sorted(led.rglob("*"))
            if p.is_file() and p.relative_to(led).parts[0] != J.JOURNAL_DIR and p.name not in J.NOT_TRACKED}


def commit(led, ev, sha, txn, tag):
    return J.run_transaction(led, txn, appends(led, tag), ev, [sha], now=NOW)


def test_a_transaction_writes_all_files_then_a_commit_marker_and_history_verifies(world):
    led, ev, sha = world
    commit(led, ev, sha, "t1", "a"); commit(led, ev, sha, "t2", "b")
    assert J.txn_status(led, "t1") == J.txn_status(led, "t2") == "committed"
    assert (led / "file0.csv").read_text() == "id,value\na0,0\nb0,0\n"
    assert J.verify_history(led) == [] and J.classify_state(led)["state"] == "CLEAN"
    assert json.loads((led / J.CHECKPOINT_FILE).read_text())["committed_transactions"] == ["t1", "t2"]


@pytest.mark.parametrize("point,expected_action", [("after_prepare", "rolled_back"), ("after_op:0", "rolled_back"),
                                                   ("after_op:1", "rolled_back"), ("after_op:2", "rolled_forward"),
                                                   ("before_commit", "rolled_forward")])
def test_a_crash_at_any_point_is_recovered_exactly(world, point, expected_action):
    led, ev, sha = world
    commit(led, ev, sha, "t1", "a")
    before = snapshot(led)
    crash_at(point)
    with pytest.raises(Crash):
        commit(led, ev, sha, "t2", "b")
    J.FAULT = None
    assert J.classify_state(led)["state"] == "RECOVERABLE_LOCAL"
    report = J.recover(led, ev, now=NOW)
    assert [(r["txn_id"], r["action"]) for r in report] == [("t2", expected_action)]
    if expected_action == "rolled_back":
        assert snapshot(led) == before                                    # byte for byte the state before the transaction
    else:
        reference = snapshot(led)
        assert all(reference[f"file{i}.csv"].endswith(f"b{i},{i}\n".encode()) for i in range(3))
    assert J.classify_state(led)["state"] == "CLEAN" and J.verify_history(led) == []
    commit(led, ev, sha, "t3", "c")                                       # the ledger is fully usable afterwards
    assert J.verify_history(led) == []


def test_recovering_after_a_crash_gives_the_same_bytes_as_a_run_that_never_crashed(world, tmp_path):
    led, ev, sha = world
    commit(led, ev, sha, "t1", "a")
    crash_at("after_op:1")
    with pytest.raises(Crash):
        commit(led, ev, sha, "t2", "b")
    J.FAULT = None
    J.recover(led, ev, now=NOW)
    commit(led, ev, sha, "t2b", "b")
    clean = tmp_path / "clean"
    commit(clean, ev, sha, "t1", "a"); commit(clean, ev, sha, "t2b", "b")
    assert snapshot(led) == snapshot(clean)


def test_recovery_refuses_and_changes_nothing_if_a_file_is_not_in_a_recognised_state(world):
    led, ev, sha = world
    commit(led, ev, sha, "t1", "a")
    crash_at("after_op:0")
    with pytest.raises(Crash):
        commit(led, ev, sha, "t2", "b")
    J.FAULT = None
    (led / "file1.csv").write_bytes((led / "file1.csv").read_bytes() + b"someone,edited\n")   # an outsider changed a file meanwhile
    frozen = snapshot(led)
    assert J.classify_state(led)["state"] == "CORRUPT"
    with pytest.raises(J.RecoveryRefused, match="file1.csv"):
        J.recover(led, ev, now=NOW)
    assert snapshot(led) == frozen and J.txn_status(led, "t2") == "open"


def test_recovery_never_touches_records_committed_before_the_interrupted_transaction(world):
    led, ev, sha = world
    for n in range(3):
        commit(led, ev, sha, f"t{n}", f"r{n}")
    committed = {p: d for p, d in snapshot(led).items()}
    crash_at("after_op:2")
    with pytest.raises(Crash):
        commit(led, ev, sha, "t9", "x")
    J.FAULT = None
    J.recover(led, ev, now=NOW)
    for rel, old in committed.items():
        assert (led / rel).read_bytes().startswith(old)                   # every committed byte is still there, unchanged
    assert J.verify_history(led) == []


def test_history_verification_detects_edited_deleted_and_unjournalled_changes(world):
    led, ev, sha = world
    commit(led, ev, sha, "t1", "a"); commit(led, ev, sha, "t2", "b")
    good = (led / "file0.csv").read_bytes()
    (led / "file0.csv").write_bytes(good.replace(b"a0,0", b"a0,9"))
    assert any("altered" in p for p in J.verify_history(led))
    (led / "file0.csv").write_bytes(good + b"sneaked,in\n")
    assert any("beyond the last committed" in p for p in J.verify_history(led))
    (led / "file0.csv").write_bytes(good[: good.index(b"b0")])             # the last committed row removed
    assert any("altered or truncated" in p for p in J.verify_history(led))
    (led / "file0.csv").unlink()
    assert any("missing" in p for p in J.verify_history(led))
    (led / "file0.csv").write_bytes(good)
    assert J.verify_history(led) == []


def test_evidence_must_be_stored_and_intact_before_anything_is_written(world):
    led, ev, sha = world
    before = sorted(str(p) for p in led.rglob("*")) if led.exists() else []
    with pytest.raises(J.EvidenceMissing):
        J.run_transaction(led, "t1", appends(led, "a"), ev, ["0" * 64], now=NOW)             # not stored at all
    ledger.blob_path(ev, sha).write_bytes(ledger.compress(b"tampered"))
    with pytest.raises(J.EvidenceMissing):
        J.run_transaction(led, "t1", appends(led, "a"), ev, [sha], now=NOW)                  # stored but fails its fingerprint
    assert (sorted(str(p) for p in led.rglob("*")) if led.exists() else []) == before       # no journal, no ledger file


def test_an_open_transaction_blocks_new_writes_and_a_transaction_id_cannot_be_reused(world):
    led, ev, sha = world
    commit(led, ev, sha, "t1", "a")
    with pytest.raises(J.JournalError, match="already prepared"):
        commit(led, ev, sha, "t1", "again")
    crash_at("after_op:0")
    with pytest.raises(Crash):
        commit(led, ev, sha, "t2", "b")
    J.FAULT = None
    with pytest.raises(J.JournalError, match="still open"):
        commit(led, ev, sha, "t3", "c")


def test_a_file_that_changed_after_planning_stops_the_transaction_and_recovery_rolls_it_back(world):
    led, ev, sha = world
    commit(led, ev, sha, "t1", "a")

    def sneaky(point):
        if point == "after_op:0":                                  # a second, unlocked process touches a not-yet-written file
            (led / "file1.csv").write_bytes((led / "file1.csv").read_bytes() + b"x,y\n")
    J.FAULT = sneaky
    before_file0 = (led / "file0.csv").read_bytes()
    with pytest.raises(J.JournalError, match="changed after the transaction was planned"):
        commit(led, ev, sha, "t2", "b")
    J.FAULT = None
    with pytest.raises(J.RecoveryRefused):                          # file1 is now neither before nor after: a person must look
        J.recover(led, ev, now=NOW)
    assert (led / "file0.csv").read_bytes() != before_file0         # nothing was rolled back behind the person's back


def test_a_torn_or_foreign_file_is_refused_not_appended_to(world):
    led, ev, sha = world
    commit(led, ev, sha, "t1", "a")
    (led / "file0.csv").write_bytes((led / "file0.csv").read_bytes() + b"half,a ro")        # no trailing newline
    with pytest.raises(J.JournalError, match="does not end with a newline"):
        commit(led, ev, sha, "t2", "b")
    (led / "file0.csv").write_bytes(b"other,header\n")
    with pytest.raises(J.JournalError, match="unexpected header"):
        commit(led, ev, sha, "t3", "c")


def test_leftover_temporary_files_of_an_interrupted_transaction_are_removed_by_recovery(world):
    led, ev, sha = world
    commit(led, ev, sha, "t1", "a")
    crash_at("after_op:0")
    with pytest.raises(Crash):
        commit(led, ev, sha, "t2", "b")
    J.FAULT = None
    (led / "file2.csv.t2.tmp").write_bytes(b"half written")
    J.recover(led, ev, now=NOW)
    assert not list(led.rglob("*.t2.tmp"))


def test_only_one_writer_may_hold_the_ledger_and_a_stale_lock_is_never_broken_automatically(tmp_path):
    led = tmp_path / "ledger"
    with J.WriterLock(led, "run-1", now=NOW):
        with pytest.raises(J.LockHeld, match="run-1"):
            with J.WriterLock(led, "run-2", now=NOW):
                pass
    assert not (led / J.LOCK_FILE).exists()                         # released
    (led / J.LOCK_FILE).write_text(json.dumps({"run_id": "dead-run"}))   # a runner killed while holding the lock
    with pytest.raises(J.LockHeld, match="dead-run"):
        with J.WriterLock(led, "run-3", now=NOW):
            pass
    assert (led / J.LOCK_FILE).exists()                             # still there: a person decides


def test_local_failure_and_complete_runner_loss_are_told_apart(world, tmp_path):
    led, ev, sha = world
    commit(led, ev, sha, "t1", "a"); commit(led, ev, sha, "t2", "b")
    published = J.write_checkpoint(led, now=NOW)                    # what had been pushed to the data branch
    commit(led, ev, sha, "t3", "c")                                 # newer local work, not yet published
    assert J.classify_state(led, published)["state"] == "CLEAN"     # ahead of the published state is fine
    crash_at("after_op:1")
    with pytest.raises(Crash):
        commit(led, ev, sha, "t4", "d")
    J.FAULT = None
    assert J.classify_state(led, published)["state"] == "RECOVERABLE_LOCAL"     # the disk survived: recover from the journal
    # the runner is lost: the disk is gone, only the published checkpoint remains
    lost = tmp_path / "fresh_runner" / "ledger"
    assert J.classify_state(lost, published)["state"] == "RUNNER_LOSS_RESTORE"
    # a restored copy that is older than the published checkpoint, or that diverged, is not trusted
    older = tmp_path / "older"
    commit(older, ev, sha, "t1", "a")
    assert J.classify_state(older, published)["state"] == "BEHIND_OR_DIVERGED"
    (led / "file0.csv").write_bytes(b"id,value\nz,9\n")
    assert J.classify_state(led, published)["state"] == "CORRUPT"


def test_removing_a_committed_transaction_from_the_journal_breaks_the_chain_and_is_detected(world):
    led, ev, sha = world
    for n in range(3):
        commit(led, ev, sha, f"t{n}", f"r{n}")
    assert J.verify_history(led) == []
    for suffix in (".json", ".commit"):                                   # a middle transaction is erased from the record only
        (led / J.JOURNAL_DIR / f"t1{suffix}").unlink()
    assert any("does not continue from the previous committed state" in p for p in J.verify_history(led))
    assert J.classify_state(led)["state"] == "CORRUPT"
