"""The shared SEC fetch layer: outcomes, resumption, stop-on-403, budget, pacing, offline mode."""

import csv
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import ledger  # noqa: E402
import sec_client  # noqa: E402
import sec_fetch as F  # noqa: E402
import universe_inputs as I  # noqa: E402

NOW = lambda: datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)  # noqa: E731
COLUMNS = F.BASE_COLUMNS + ["server_date", "run_context"]
JSON_OK = b'{"filings": {"recent": {}}}'
HTML_OK = b"<html>" + b"x" * 1200 + b"</html>"


class FakeSec:
    """url -> bytes, or an exception to raise. Counts every call."""

    def __init__(self, responses):
        self.responses, self.calls = dict(responses), []

    def __call__(self, url):
        self.calls.append(url)
        outcome = self.responses[url]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome, 200, {"Date": "Sun, 29 Nov 2026 12:00:00 GMT", "Content-Type": "application/json"}


def make(tmp_path, responses=None, **kwargs):
    manifest = F.Manifest(tmp_path / "manifest.csv", COLUMNS, "run_context")
    fake = FakeSec(responses or {})
    return F.Collector(manifest, tmp_path / "evidence", "test-run", fetch=fake, now=NOW, **kwargs), fake, manifest


def rows(path):
    with open(path, newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def test_a_complete_download_is_stored_as_evidence_and_recorded_with_the_sec_date(tmp_path):
    c, fake, m = make(tmp_path, {"u1": JSON_OK})
    result = c.json("submissions", "1", "u1")
    assert result[0] == F.OK
    row = rows(m.path)[0]
    assert row["outcome"] == "OK" and row["server_date"] == "Sun, 29 Nov 2026 12:00:00 GMT" and row["run_context"] == "test-run"
    assert ledger.read_blob(tmp_path / "evidence", row["sha256"]) == JSON_OK  # in the existing content-addressed store


def test_a_finished_request_is_never_repeated_and_a_404_is_a_definitive_answer(tmp_path):
    c, fake, m = make(tmp_path, {"u1": JSON_OK, "u404": sec_client.SecNotFound("gone")})
    c.json("k", "1", "u1"); c.get("k", "2", "u404")
    c2 = F.Collector(F.Manifest(m.path, COLUMNS, "run_context"), tmp_path / "evidence", "second-run", fetch=fake, now=NOW)
    assert c2.json("k", "1", "u1")[0] == F.OK and c2.get("k", "2", "u404").outcome == F.NOT_FOUND
    assert fake.calls == ["u1", "u404"]  # the second run asked for nothing


def test_failed_and_truncated_downloads_are_not_evidence_and_are_retried_on_resumption(tmp_path):
    c, fake, m = make(tmp_path, {"net": sec_client.SecError("timeout"), "cut": b"<html>short"})
    assert c.get("k", "1", "net").outcome == F.FAILED
    assert c.get("k", "2", "cut", F.valid_html).outcome == F.FAILED
    assert not (tmp_path / "evidence").exists() or not list((tmp_path / "evidence" / "blobs").glob("*.gz"))
    fake.responses["net"], fake.responses["cut"] = JSON_OK, HTML_OK
    c2 = F.Collector(F.Manifest(m.path, COLUMNS, "run_context"), tmp_path / "evidence", "retry", fetch=fake, now=NOW)
    assert c2.get("k", "1", "net").outcome == F.OK and c2.get("k", "2", "cut", F.valid_html).outcome == F.OK


def test_a_403_stops_the_run_and_nothing_else_is_requested_in_that_run(tmp_path):
    c, fake, m = make(tmp_path, {"u1": JSON_OK, "u2": sec_client.SecBlocked("403"), "u3": JSON_OK})
    c.json("k", "1", "u1")
    with pytest.raises(F.CollectionBlocked):
        c.get("k", "2", "u2")
    with pytest.raises(F.CollectionBlocked):  # even an address that would work is not asked for any more in this run
        c.get("k", "3", "u3")
    assert fake.calls == ["u1", "u2"]
    assert [r["outcome"] for r in rows(m.path)] == ["OK", "BLOCKED"]


def test_the_next_run_after_a_403_starts_fresh_and_resumes_from_the_manifest(tmp_path):
    c, fake, m = make(tmp_path, {"u1": JSON_OK, "u2": sec_client.SecBlocked("403")})
    c.json("k", "1", "u1")
    with pytest.raises(F.CollectionBlocked):
        c.get("k", "2", "u2")
    fake.responses["u2"] = JSON_OK
    c2 = F.Collector(F.Manifest(m.path, COLUMNS, "run_context"), tmp_path / "evidence", "later", fetch=fake, now=NOW)
    assert c2.json("k", "2", "u2")[0] == F.OK and fake.calls == ["u1", "u2", "u2"]


def test_the_request_budget_stops_a_run_cleanly_and_the_next_run_finishes(tmp_path):
    urls = {f"u{i}": JSON_OK for i in range(5)}
    c, fake, m = make(tmp_path, urls, request_budget=3)
    done = 0
    with pytest.raises(F.BudgetExceeded):
        for url in urls:
            c.json("k", url, url); done += 1
    assert done == 3 and c.requests_made == 3
    c2 = F.Collector(F.Manifest(m.path, COLUMNS, "run_context"), tmp_path / "evidence", "next", fetch=fake, now=NOW, request_budget=3)
    for url in urls:
        c2.json("k", url, url)
    assert c2.requests_made == 2 and len(rows(m.path)) == 5


def test_requests_are_spaced_by_the_minimum_interval(tmp_path):
    ticks, slept = [0.0], []

    def clock():
        return ticks[0]

    def sleep(seconds):
        slept.append(round(seconds, 3)); ticks[0] += seconds

    c, fake, m = make(tmp_path, {f"u{i}": JSON_OK for i in range(3)}, min_interval=0.2, clock=clock, sleep=sleep)
    for i in range(3):
        c.json("k", str(i), f"u{i}")
    assert slept == [0.2, 0.2]  # nothing before the first request, then a full interval before each following one


def test_offline_mode_never_touches_the_network_and_altered_evidence_is_never_trusted(tmp_path):
    c, fake, m = make(tmp_path, {"u1": JSON_OK})
    c.json("k", "1", "u1")
    off = F.Collector(F.Manifest(m.path, COLUMNS, "run_context"), tmp_path / "evidence", "off", fetch=fake, offline=True, now=NOW)
    assert off.json("k", "1", "u1")[0] == F.OK
    assert off.get("k", "9", "never-seen").outcome == F.MISSING and fake.calls == ["u1"]
    sha = rows(m.path)[0]["sha256"]
    ledger.blob_path(tmp_path / "evidence", sha).write_bytes(ledger.compress(b"tampered"))
    assert off.get("k", "1", "u1").outcome == F.MISSING


def test_a_crash_that_left_half_a_manifest_line_costs_only_that_line(tmp_path):
    c, fake, m = make(tmp_path, {"u1": JSON_OK, "u2": JSON_OK})
    c.json("k", "1", "u1"); c.json("k", "2", "u2")
    with open(m.path, "ab") as handle:
        handle.write(b"3,k,3,u3,OK,200,9")  # a torn row
    reopened = F.Manifest(m.path, COLUMNS, "run_context")
    assert [r["url"] for r in reopened.rows] == ["u1", "u2"]


def test_the_m1_collector_is_the_shared_collector_with_an_unchanged_file_format(tmp_path):
    assert issubclass(I.Collector, F.Collector) and issubclass(I.Manifest, F.Manifest)
    assert I.MANIFEST_COLUMNS[-1] == "config_sha256" and I.MANIFEST_COLUMNS[:10] == F.BASE_COLUMNS
    assert I.CollectionBlocked is F.CollectionBlocked
    manifest = I.Manifest(tmp_path / "inputs.csv")
    collector = I.Collector(manifest, tmp_path / "evidence", "cfg-hash", fetch=FakeSec({"u": JSON_OK}), now=NOW)
    collector.json("k", "1", "u")
    assert manifest.config_hashes() == {"cfg-hash"} and collector.config_sha == "cfg-hash"
    assert list(rows(tmp_path / "inputs.csv")[0]) == I.MANIFEST_COLUMNS


def test_the_project_never_sends_HEAD_requests_to_the_sec():
    """The 403 seen on a HEAD to the company-facts address is observed endpoint behaviour. Only GET is used."""
    root = Path(__file__).resolve().parent.parent
    files = subprocess.check_output(["git", "ls-files", "*.py"], cwd=root, text=True).split()
    needles = ("requests.head(", "requests.request(\"HEAD\"", "requests.request('HEAD'", "method=\"HEAD\"", "method='HEAD'")
    offenders = [f for f in files if not f.startswith("tests/") and any(n in (root / f).read_text() for n in needles)]
    assert offenders == []
