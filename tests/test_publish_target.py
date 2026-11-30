"""The publish target: compare-and-swap leases, fencing of every mutation, takeover rules, evidence verified at the target, checkpoints and restore."""

import json
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import ledger  # noqa: E402
import git_target as GT  # noqa: E402
import ledger_journal as J  # noqa: E402
import publish_target as PT  # noqa: E402
import subprocess  # noqa: E402

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
TTL = timedelta(hours=3)


def make_remote(tmp_path, name="remote.git", branch="data"):
    """A bare repository standing in for GitHub, with the data branch already created (as a person would have pushed it)."""
    remote = tmp_path / name
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    GT.GitTarget(tmp_path / f"{name}.seed", str(remote), branch, create_branch=True)
    return str(remote)


def settle(target):
    """For the git target a change only counts once it is committed to the branch (a local edit is discarded by the next fetch)."""
    if isinstance(target, GT.GitTarget):
        target._push("test: damage the published state")


@pytest.fixture(params=["local", "git"])
def world(tmp_path, request):
    target = (PT.LocalDirTarget(tmp_path / "target") if request.param == "local"
              else GT.GitTarget(tmp_path / "clone", make_remote(tmp_path), "data"))
    ev = tmp_path / "evidence"
    sha = ledger.store_blob(ev, b"raw SEC bytes")
    led, state = tmp_path / "ledger", tmp_path / "state"
    J.run_transaction(led, "t1", [(led / "a.csv", ["id", "v"], [{"id": "1", "v": "x"}])], ev, [sha], now=lambda: T0)
    state.mkdir(); (state / "company_state.json").write_text("{}")
    return target, ev, sha, led, state


def test_only_one_writer_can_hold_a_live_lease_and_versions_increase(world):
    target, *_ = world
    a = target.acquire("A", T0, TTL)
    assert a.version == 1
    with pytest.raises(PT.LeaseHeld):
        target.acquire("B", T0 + timedelta(hours=1), TTL)
    target.release(a, T0 + timedelta(hours=1))
    assert target.acquire("B", T0 + timedelta(hours=1), TTL).version == 3        # acquire, release, acquire: every step is a new version


def test_two_simultaneous_acquirers_cannot_both_win(world):
    target, *_ = world
    if isinstance(target, GT.GitTarget):
        pytest.skip("one working copy cannot be shared by threads; the git race is tested with separate clones in test_git_target.py")
    wins, errors = [], []

    def go(name):
        try:
            wins.append(target.acquire(name, T0, TTL))
        except PT.TargetError as exc:
            errors.append(exc)
    threads = [threading.Thread(target=go, args=(f"W{i}",)) for i in range(8)]
    [t.start() for t in threads]; [t.join() for t in threads]
    assert len(wins) == 1 and len(errors) == 7


def test_every_mutation_requires_the_current_live_lease_version(world):
    target, ev, sha, led, state = world
    a = target.acquire("A", T0, TTL)
    assert target.put_evidence(a, T0, ev, [sha]) == 1
    later = T0 + timedelta(hours=4)                                               # A's lease has expired
    for call in (lambda: target.put_evidence(a, later, ev, [sha]), lambda: target.put_checkpoint(a, later, led, state, "A", [sha]),
                 lambda: target.renew(a, later, TTL), lambda: target.release(a, later)):
        with pytest.raises(PT.LeaseLost, match="expired"):
            call()


def test_a_writer_replaced_by_a_takeover_is_refused_even_though_it_once_held_the_lease(world):
    target, ev, sha, led, state = world
    a = target.acquire("A", T0, TTL)
    target.put_evidence(a, T0, ev, [sha])
    ck = target.put_checkpoint(a, T0, led, state, "A", [sha])
    later = T0 + timedelta(hours=4)
    b = target.acquire_or_takeover("B", later, TTL)
    assert b.version == a.version + 1 and target.current_lease()["takeover_of"] == a.version
    stale_but_unexpired = PT.Fence(a.version, "A")
    with pytest.raises(PT.LeaseLost, match="current lease"):
        target.advance_verified(stale_but_unexpired, T0 + timedelta(minutes=1), ck["version"], {})   # even with a clock that makes A's lease look live
    with pytest.raises(PT.LeaseLost):
        target.put_evidence(stale_but_unexpired, T0 + timedelta(minutes=1), ev, [sha])
    assert target.advance_verified(b, later, ck["version"], {"by": "B"})["lease_version"] == b.version


def test_an_expired_lease_is_not_taken_over_when_the_published_state_is_damaged(world):
    target, ev, sha, led, state = world
    a = target.acquire("A", T0, TTL)
    target.put_evidence(a, T0, ev, [sha])
    ck = target.put_checkpoint(a, T0, led, state, "A", [sha])
    tree_file = next((target.root / "trees" / ck["tree_sha256"]).glob("a.csv"))
    tree_file.write_bytes(tree_file.read_bytes() + b"damage")
    settle(target)
    with pytest.raises(PT.TakeoverRefused):
        target.takeover("B", T0 + timedelta(hours=4), TTL)
    assert target.current_lease()["holder"] == "A"                                # nothing changed
    with pytest.raises(PT.LeaseHeld, match="EXPIRED"):
        target.acquire("B", T0 + timedelta(hours=4), TTL)                         # a plain acquire is not a way around the rule


def test_a_live_lease_cannot_be_taken_over(world):
    target, *_ = world
    target.acquire("A", T0, TTL)
    with pytest.raises(PT.LeaseHeld):
        target.takeover("B", T0 + timedelta(hours=1), TTL)


def test_evidence_is_verified_at_the_target_and_a_checkpoint_needs_its_evidence_first(world):
    target, ev, sha, led, state = world
    a = target.acquire("A", T0, TTL)
    with pytest.raises(PT.TargetError, match="BEFORE"):
        target.put_checkpoint(a, T0, led, state, "A", [sha])                      # the ledger may not be published ahead of its evidence
    ledger.blob_path(ev, sha).write_bytes(ledger.compress(b"tampered locally"))
    with pytest.raises(ValueError):
        target.put_evidence(a, T0, ev, [sha])                                     # a damaged local copy is never published


def test_a_verified_pointer_can_only_point_at_a_published_checkpoint_and_restore_rebuilds_the_ledger(world, tmp_path):
    target, ev, sha, led, state = world
    a = target.acquire("A", T0, TTL)
    with pytest.raises(PT.TargetError, match="published checkpoint"):
        target.advance_verified(a, T0, 5, {})
    target.put_evidence(a, T0, ev, [sha])
    ck = target.put_checkpoint(a, T0, led, state, "A", [sha])
    v = target.advance_verified(a, T0, ck["version"], {})
    assert target.latest_verified()["checkpoint_version"] == ck["version"] == v["checkpoint_version"] and target.verify_published() == []
    new_led, new_state = tmp_path / "new" / "ledger", tmp_path / "new" / "state"
    target.restore_checkpoint(ck, new_led, new_state)
    assert (new_led / "a.csv").read_bytes() == (led / "a.csv").read_bytes() and (new_state / "company_state.json").exists()
    assert J.verify_history(new_led) == []
    (target.root / "trees" / ck["tree_sha256"] / "a.csv").write_bytes(b"id,v\n9,z\n")
    settle(target)
    with pytest.raises(PT.TargetCorrupt):
        target.restore_checkpoint(ck, tmp_path / "again" / "ledger", tmp_path / "again" / "state")


def test_a_renewed_lease_makes_the_previous_version_of_the_same_writer_unusable(world):
    target, ev, sha, led, state = world
    first = target.acquire("A", T0, TTL)
    second = target.renew(first, T0 + timedelta(minutes=5), TTL)
    assert second.version == first.version + 1
    with pytest.raises(PT.LeaseLost, match="current lease"):
        target.put_evidence(first, T0 + timedelta(minutes=6), ev, [sha])             # same holder, same run id, but not the CURRENT version
    assert target.put_evidence(second, T0 + timedelta(minutes=6), ev, [sha]) == 1


def test_evidence_that_does_not_verify_after_being_stored_at_the_target_is_removed_and_reported(world, monkeypatch):
    target, ev, sha, led, state = world
    a = target.acquire("A", T0, TTL)
    original = ledger.compress
    monkeypatch.setattr(PT.ledger, "compress", lambda data: original(b"something else"))   # the store silently writes the wrong bytes
    with pytest.raises(PT.TargetCorrupt):
        target.put_evidence(a, T0, ev, [sha])
    assert not target.has_evidence(sha)
