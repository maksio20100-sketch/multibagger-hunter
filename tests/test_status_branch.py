"""Heartbeats on the separate status branch: written without touching the data branch, best-effort, sanitised, and the watchdog's verdict."""

import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import status_branch as SB  # noqa: E402
from test_git_target import git  # noqa: E402
from test_publish_target import make_remote  # noqa: E402

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)


def test_a_heartbeat_creates_the_status_branch_and_leaves_the_data_branch_alone(tmp_path):
    remote = make_remote(tmp_path)
    data_head = git(remote, "rev-parse", "data").strip()
    sb = SB.StatusBranch(tmp_path / "s", remote)
    assert sb.beat(T0, {"run_id": "r1", "event": "STARTED"})
    assert sb.beat(T0 + timedelta(minutes=5), {"run_id": "r1", "event": "FINISHED", "outcome": "NO_CHANGE_OK", "gate_passed": True}, success=True)
    beat = json.loads(git(remote, "show", "status/m2-pipeline:heartbeat.json"))
    assert beat["last_success"]["run_id"] == "r1" and beat["last_beat"]["event"] == "FINISHED" and beat["last_start_utc"] == "2026-12-01T12:00:00Z"
    assert git(remote, "rev-parse", "data").strip() == data_head                       # the data branch did not move
    assert git(remote, "log", "--format=%s", "status/m2-pipeline").splitlines()[-1] == "Start the status/m2-pipeline branch"


def test_a_failed_run_does_not_move_last_success(tmp_path):
    remote = make_remote(tmp_path)
    sb = SB.StatusBranch(tmp_path / "s", remote)
    sb.beat(T0, {"run_id": "good", "event": "FINISHED"}, success=True)
    sb.beat(T0 + timedelta(days=1), {"run_id": "bad", "event": "FINISHED", "outcome": "BLOCKED", "gate_passed": False})
    beat = sb.read()
    assert beat["last_success"]["run_id"] == "good" and beat["last_beat"]["run_id"] == "bad"


def test_only_the_allowed_fields_are_ever_written(tmp_path, monkeypatch):
    monkeypatch.setenv("SEC_USER_AGENT", "MultibaggerHunter secret@example.com")
    remote = make_remote(tmp_path)
    sb = SB.StatusBranch(tmp_path / "s", remote)
    sb.beat(T0, {"run_id": "r", "event": "FINISHED", "token": "ghs_SECRET", "env": dict(__import__("os").environ), "detail": "x" * 1000})
    text = git(remote, "show", "status/m2-pipeline:heartbeat.json") + git(remote, "show", "status/m2-pipeline:history.jsonl")
    assert "ghs_SECRET" not in text and "secret@example.com" not in text and "token" not in text and "x" * 301 not in text


def test_the_history_is_capped(tmp_path, monkeypatch):
    monkeypatch.setattr(SB, "HISTORY_LIMIT", 5)
    sb = SB.StatusBranch(tmp_path / "s", make_remote(tmp_path))
    for i in range(8):
        sb.beat(T0 + timedelta(minutes=i), {"run_id": f"r{i}", "event": "FINISHED"})
    lines = (tmp_path / "s" / SB.HISTORY).read_text().splitlines()
    assert [json.loads(l)["run_id"] for l in lines] == [f"r{i}" for i in range(3, 8)]


def test_two_writers_racing_both_get_their_heartbeat_in(tmp_path):
    remote = make_remote(tmp_path)
    a, b = SB.StatusBranch(tmp_path / "a", remote), SB.StatusBranch(tmp_path / "b", remote)
    a.beat(T0, {"run_id": "a1", "event": "STARTED"})
    real = b.sync
    state = {"first": True}

    def stale_first():
        if state["first"]:
            state["first"] = False
            return                                          # b starts from a stale copy, is rejected once, refetches and succeeds
        real()
    b.sync = stale_first
    assert b.beat(T0 + timedelta(minutes=1), {"run_id": "b1", "event": "STARTED"})
    ids = [json.loads(l)["run_id"] for l in git(remote, "show", "status/m2-pipeline:history.jsonl").splitlines()]
    assert ids == ["a1", "b1"]


def test_an_unreachable_remote_never_raises_it_only_warns(tmp_path):
    sb = SB.StatusBranch(tmp_path / "s", make_remote(tmp_path), sleep=lambda s: None)
    real = sb._git
    sb._git = lambda *args, check=True: subprocess.CompletedProcess(args, 1, "", "offline") if args[0] in ("fetch", "push", "ls-remote") else real(*args, check=check)
    assert sb.beat(T0, {"run_id": "r", "event": "STARTED"}) is False
    assert sb.warnings and "heartbeat not written" in sb.warnings[0]


def test_the_watchdog_flags_a_missing_or_old_success():
    assert SB.evaluate(None, T0, 30)[0] is False
    assert SB.evaluate({"last_beat": {}}, T0, 30)[0] is False
    beat = {"last_success": {"utc": "2026-12-01T00:00:00Z"}}
    assert SB.evaluate(beat, T0, 30)[0] is True                                         # 12 h old
    ok, message = SB.evaluate(beat, T0 + timedelta(hours=30), 30)
    assert ok is False and "42.0 hours" in message
