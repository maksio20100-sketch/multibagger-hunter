"""Tests for the resumable, evidence-preserving collector and the manifest."""

import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import ledger  # noqa: E402
import sec_client  # noqa: E402
import universe_inputs as I  # noqa: E402

NOW = lambda: datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)  # noqa: E731
URL = "https://example.test/a.json"


def collector(tmp_path, fetch=None, offline=False):
    return I.Collector(I.Manifest(tmp_path / "inputs.csv"), tmp_path / "evidence", "cfg-hash", fetch=fetch, offline=offline, now=NOW)


def ok_fetch(body=b'{"a": 1}'):
    calls = []

    def fetch(url):
        calls.append(url)
        return body, 200, {}
    fetch.calls = calls
    return fetch


def test_a_good_download_is_stored_as_evidence_and_recorded(tmp_path):
    fetch = ok_fetch()
    c = collector(tmp_path, fetch)
    result = c.get("k", "key", URL, I.valid_json)
    assert result.outcome == I.OK and json.loads(result.content) == {"a": 1}
    row = c.manifest.latest(URL)
    assert row["outcome"] == "OK" and row["config_sha256"] == "cfg-hash" and row["sha256"] == ledger.sha256_hex(b'{"a": 1}')
    assert ledger.read_blob(tmp_path / "evidence", row["sha256"]) == b'{"a": 1}'


def test_finished_work_is_never_requested_again_even_after_a_restart(tmp_path):
    fetch = ok_fetch()
    collector(tmp_path, fetch).get("k", "key", URL, I.valid_json)
    fresh = collector(tmp_path, fetch)  # a new process reading the same manifest
    assert fresh.get("k", "key", URL, I.valid_json).outcome == I.OK
    assert len(fetch.calls) == 1


def test_a_404_is_a_definitive_answer_recorded_once_and_not_retried(tmp_path):
    def fetch(url):
        raise sec_client.SecNotFound("404")
    c = collector(tmp_path, fetch)
    assert c.get("k", "key", URL).outcome == I.NOT_FOUND
    again = collector(tmp_path, ok_fetch())
    assert again.get("k", "key", URL).outcome == I.NOT_FOUND and not again.fetch.calls
    assert again.manifest.latest(URL)["sha256"] == ""  # a 404 has no content to store


def test_a_failed_download_is_not_evidence_and_is_retried_on_the_next_run(tmp_path):
    def broken(url):
        raise sec_client.SecError("network error: timeout")
    c = collector(tmp_path, broken)
    assert c.get("k", "key", URL).outcome == I.FAILED
    assert c.manifest.latest(URL)["outcome"] == "FAILED" and not (tmp_path / "evidence").exists()
    retry = collector(tmp_path, ok_fetch())
    assert retry.get("k", "key", URL, I.valid_json).outcome == I.OK
    assert [r["outcome"] for r in retry.manifest.rows] == ["FAILED", "OK"]  # the failure stays on record


def test_incomplete_or_invalid_content_never_becomes_evidence(tmp_path):
    c = collector(tmp_path, ok_fetch(b'{"a": 1, "b": [1, 2'))  # truncated JSON
    result = c.get("k", "key", URL, I.valid_json)
    assert result.outcome == I.FAILED and "incomplete" in result.error
    assert not (tmp_path / "evidence").exists() and c.manifest.latest(URL)["sha256"] == ""
    short_html = collector(tmp_path / "h", ok_fetch(b"<html><body>cut off"))
    assert short_html.get("k", "key", URL, I.valid_html).outcome == I.FAILED


def test_a_403_stops_the_run_and_is_recorded(tmp_path):
    def blocked(url):
        raise sec_client.SecBlocked("HTTP 403")
    c = collector(tmp_path, blocked)
    with pytest.raises(I.CollectionBlocked):
        c.get("k", "key", URL)
    assert c.manifest.latest(URL)["outcome"] == "BLOCKED"


def test_offline_mode_never_touches_the_network_and_reports_missing_evidence(tmp_path):
    boom = ok_fetch()
    c = collector(tmp_path, boom, offline=True)
    assert c.get("k", "key", URL).outcome == I.MISSING and not boom.calls and not c.manifest.rows
    # but it DOES read what is stored
    collector(tmp_path, ok_fetch()).get("k", "key", URL, I.valid_json)
    assert collector(tmp_path, None, offline=True).get("k", "key", URL).outcome == I.OK


def test_stored_evidence_that_was_altered_or_deleted_is_never_silently_trusted(tmp_path):
    collector(tmp_path, ok_fetch()).get("k", "key", URL, I.valid_json)
    blob = next((tmp_path / "evidence" / "blobs").iterdir())
    blob.write_bytes(ledger.compress(b'{"tampered": true}'))
    assert collector(tmp_path, None, offline=True).get("k", "key", URL).outcome == I.MISSING
    blob.unlink()
    assert collector(tmp_path, None, offline=True).get("k", "key", URL).outcome == I.MISSING


def test_the_manifest_survives_a_crash_that_left_a_half_written_line(tmp_path):
    c = collector(tmp_path, ok_fetch())
    c.get("k", "one", URL, I.valid_json)
    c.get("k", "two", URL + "2", I.valid_json)
    path = tmp_path / "inputs.csv"
    path.write_bytes(path.read_bytes() + b"3,k,three,https://exam")  # power cut mid-write
    reloaded = I.Manifest(path)
    assert len(reloaded.rows) == 2 and reloaded.latest(URL + "2")["outcome"] == "OK"
    reloaded.append({"kind": "k", "key": "three", "url": URL + "3", "outcome": "OK", "sha256": "x"})
    assert len(I.Manifest(path).rows) == 3


def test_the_input_fingerprint_depends_on_data_used_not_on_timestamps_or_failed_attempts(tmp_path):
    a = collector(tmp_path / "a", ok_fetch())
    a.get("k", "key", URL, I.valid_json)
    b = collector(tmp_path / "b", ok_fetch())
    b.now = lambda: datetime(2030, 1, 1, tzinfo=timezone.utc)  # different retrieval time
    b.fetch = ok_fetch()
    failing = collector(tmp_path / "b", lambda u: (_ for _ in ()).throw(sec_client.SecError("x")))
    failing.get("k", "key", URL)  # a failed attempt first
    b.manifest = failing.manifest
    b.get("k", "key", URL, I.valid_json)
    assert a.manifest.fingerprint() == b.manifest.fingerprint()
    c = collector(tmp_path / "c", ok_fetch(b'{"a": 2}'))
    c.get("k", "key", URL, I.valid_json)
    assert c.manifest.fingerprint() != a.manifest.fingerprint()  # different CONTENT -> different fingerprint


def test_frame_periods_cover_the_look_back_window_and_end_at_the_last_completed_quarter():
    periods = I.frame_periods(date(2026, 11, 28), 5)
    assert periods == ["CY2025Q3I", "CY2025Q4I", "CY2026Q1I", "CY2026Q2I", "CY2026Q3I"]
    assert I.frame_periods(date(2027, 1, 15), 2) == ["CY2026Q3I", "CY2026Q4I"]  # crossing a year boundary
    assert len(I.frame_periods(date(2026, 11, 28), 16)) == 16


def test_verify_manifest_detects_missing_and_corrupted_evidence_and_works_on_a_backup(tmp_path):
    c = collector(tmp_path, ok_fetch())
    c.get("k", "key", URL, I.valid_json)
    assert I.verify_manifest(c.manifest, tmp_path / "evidence", strict=True)["ok"]
    backup = tmp_path / "backup"
    backup.mkdir()
    assert not I.verify_manifest(c.manifest, backup, strict=True)["ok"]    # empty backup: strict flags it
    assert I.verify_manifest(c.manifest, backup, strict=False)["ok"]       # non-strict tolerates missing files
    next((tmp_path / "evidence" / "blobs").iterdir()).write_bytes(ledger.compress(b"{}"))
    assert I.verify_manifest(c.manifest, tmp_path / "evidence")["corrupted"] == 1
