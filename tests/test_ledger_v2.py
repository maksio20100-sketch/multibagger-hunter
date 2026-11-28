"""Regression tests for ledger v2: unchanged, added, amended, removed and restored facts; append-only behaviour;
integrity checks. A fake SEC is used, so these run offline and instantly."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import ledger as v0  # noqa: E402
import ledger_v2 as v2  # noqa: E402
import provenance  # noqa: E402
import sec_client  # noqa: E402
from fake_sec import FakeSec, clock, companyfacts, day, fact, filing, submissions  # noqa: E402

CIK = "0000000001"
A = fact(100)                                                         # FY2023 revenue
B = fact(50, end="2022-12-31", start="2022-01-01", accn="0000000001-23-000001", filed="2023-02-01")
C = fact(130, end="2024-12-31", start="2024-01-01", accn="0000000001-25-000001", filed="2025-02-01")


def snap(tmp_path, sec, n, tickers=("TEST",), prov=None):
    return v2.run_snapshot(list(tickers), sec, tmp_path / "ledger", tmp_path / "evidence", "test-universe",
                           prov=prov, now=clock(day(n)))


def ledger_files(tmp_path):
    """{relative path: bytes} for every ledger file."""
    root = tmp_path / "ledger"
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*.csv"))}


def rows(tmp_path, name):
    return v0.read_csv(tmp_path / "ledger" / name)


def versions(tmp_path, spec=v2.FACTS, cik=CIK):
    return v0.read_csv(v2.company_path(tmp_path / "ledger", spec, cik))


def events(tmp_path):
    return rows(tmp_path, "events.csv")


def state(tmp_path, spec=v2.FACTS, cik=CIK, upto=None):
    ev = v2.load_events(tmp_path / "ledger").get((cik, spec.name), [])
    return v2.replay(spec, versions(tmp_path, spec, cik), ev, upto=upto)


def revenue_versions(tmp_path):
    return [r for r in versions(tmp_path) if r["concept"] == "Revenues"]


def sec_with(*facts_list):
    return FakeSec.single(companyfacts(list(facts_list)))


def assert_only_appended(before, after):
    """Every earlier file must still be an exact prefix of the later file: nothing edited, nothing removed."""
    for name, old in before.items():
        assert name in after, f"{name} disappeared"
        assert after[name].startswith(old), f"{name} was edited, not just appended to"


# --- UNCHANGED ------------------------------------------------------------------------------------------------
def test_unchanged_snapshot_leaves_fact_filing_and_event_files_untouched(tmp_path):
    sec = sec_with(A, B)
    snap(tmp_path, sec, 1)
    before = ledger_files(tmp_path)
    mtimes = {p: p.stat().st_mtime_ns for p in (tmp_path / "ledger").rglob("*.csv")}
    snap(tmp_path, sec, 2)
    after = ledger_files(tmp_path)

    for name in before:
        if name.startswith(("facts/", "filings/")):
            assert after[name] == before[name], f"{name} was rewritten although nothing changed"
            assert (tmp_path / "ledger" / name).stat().st_mtime_ns == mtimes[tmp_path / "ledger" / name]
    assert "events.csv" not in after  # no change events: nothing happened
    assert len(rows(tmp_path, "captures.csv")) == 2  # but the observation WAS recorded


def test_the_git_diff_of_an_unchanged_snapshot_is_only_a_few_appended_lines(tmp_path):
    sec = FakeSec.single(companyfacts([fact(i, end=f"20{10 + i}-12-31", start=f"20{10 + i}-01-01", accn=f"A-{i}")
                                       for i in range(40)]))
    snap(tmp_path, sec, 1)
    before = ledger_files(tmp_path)
    snap(tmp_path, sec, 2)
    after = ledger_files(tmp_path)
    assert_only_appended(before, after)
    new_lines = sum(after[n].count(b"\n") - before[n].count(b"\n") for n in after if n in before)
    assert new_lines <= 12  # snapshot + captures + the 3 downloads' evidence rows; NOT ~40 rewritten fact rows
    assert sum(1 for n in after if n.startswith("facts/") and after[n] != before[n]) == 0


def test_capture_row_records_exactly_which_evidence_was_read_and_how_much_was_observed(tmp_path):
    summary = snap(tmp_path, sec_with(A, B), 1)
    capture = rows(tmp_path, "captures.csv")[0]
    sources = {s["kind"]: s["sha256"] for s in rows(tmp_path, "sources.csv")}
    assert capture["companyfacts_sha256"] == sources["companyfacts"]
    assert capture["submissions_sha256"] == sources["submissions"]
    assert (capture["facts_observed"], capture["facts_added"], capture["filings_observed"]) == ("2", "2", "1")
    assert summary["versions_written"] == 3  # 2 facts + 1 filing


# --- ADDED ----------------------------------------------------------------------------------------------------
def test_a_new_fact_appends_one_row_and_every_existing_line_is_preserved(tmp_path):
    snap(tmp_path, sec_with(A), 1)
    before = ledger_files(tmp_path)
    snap(tmp_path, sec_with(A, C), 2)
    after = ledger_files(tmp_path)
    assert_only_appended(before, after)
    assert sorted(r["val"] for r in revenue_versions(tmp_path)) == ["100", "130"]
    assert after[f"facts/CIK{CIK}.csv"].count(b"\n") == before[f"facts/CIK{CIK}.csv"].count(b"\n") + 1
    assert "events.csv" not in after


def test_added_fact_records_its_first_seen_snapshot(tmp_path):
    first = snap(tmp_path, sec_with(A), 1)
    second = snap(tmp_path, sec_with(A, C), 2)
    by_val = {r["val"]: r for r in revenue_versions(tmp_path)}
    assert by_val["100"]["first_seen_snapshot"] == first["snapshot_id"]
    assert by_val["130"]["first_seen_snapshot"] == second["snapshot_id"]


# --- AMENDED --------------------------------------------------------------------------------------------------
def test_an_amended_value_becomes_a_new_version_and_a_superseded_event_never_an_overwrite(tmp_path):
    first = snap(tmp_path, sec_with(A), 1)
    before = ledger_files(tmp_path)
    second = snap(tmp_path, sec_with(fact(110)), 2)  # same period + filing, different value
    assert_only_appended(before, ledger_files(tmp_path))

    by_val = {r["val"]: r for r in revenue_versions(tmp_path)}
    assert set(by_val) == {"100", "110"}
    old_id, new_id = by_val["100"]["version_id"], by_val["110"]["version_id"]
    [event] = [e for e in events(tmp_path) if e["table"] == "facts"]
    assert (event["event"], event["version_id"], event["superseded_by"], event["snapshot_id"]) == \
           ("superseded", old_id, new_id, second["snapshot_id"])
    st = state(tmp_path)
    assert st[old_id].status == "superseded" and st[new_id].status == "active"
    # the old value is still there to be audited, and its history is intact
    assert by_val["100"]["first_seen_snapshot"] == first["snapshot_id"]


def test_an_amended_filing_timestamp_is_a_superseded_filing_version(tmp_path):
    facts = companyfacts([A])
    snap(tmp_path, FakeSec.single(facts, submissions([filing(accepted="2024-02-01T21:30:00.000Z")])), 1)
    snap(tmp_path, FakeSec.single(facts, submissions([filing(accepted="2024-02-02T09:00:00.000Z")])), 2)
    filings = versions(tmp_path, v2.FILINGS)
    assert sorted(f["acceptance_datetime"] for f in filings) == ["2024-02-01T21:30:00.000Z", "2024-02-02T09:00:00.000Z"]
    [event] = [e for e in events(tmp_path) if e["table"] == "filings"]
    assert event["event"] == "superseded"


# --- REMOVED --------------------------------------------------------------------------------------------------
def test_a_vanished_fact_gets_a_removed_event_and_its_row_stays(tmp_path):
    snap(tmp_path, sec_with(A, B), 1)
    before = ledger_files(tmp_path)
    second = snap(tmp_path, sec_with(A), 2)
    assert_only_appended(before, ledger_files(tmp_path))
    assert len(revenue_versions(tmp_path)) == 2  # nothing deleted
    [event] = events(tmp_path)
    removed = next(r for r in revenue_versions(tmp_path) if r["val"] == "50")
    assert (event["event"], event["version_id"], event["snapshot_id"]) == ("removed", removed["version_id"], second["snapshot_id"])
    assert event["superseded_by"] == ""
    assert state(tmp_path)[removed["version_id"]].status == "removed"


# --- RESTORED -------------------------------------------------------------------------------------------------
def test_a_removed_fact_that_returns_gets_a_restored_event_and_is_active_again(tmp_path):
    snap(tmp_path, sec_with(A, B), 1)
    snap(tmp_path, sec_with(A), 2)
    third = snap(tmp_path, sec_with(A, B), 3)
    kinds = [e["event"] for e in events(tmp_path)]
    assert kinds == ["removed", "restored"]
    assert events(tmp_path)[1]["snapshot_id"] == third["snapshot_id"]
    b_id = next(r["version_id"] for r in revenue_versions(tmp_path) if r["val"] == "50")
    assert state(tmp_path)[b_id].status == "active"
    assert len(revenue_versions(tmp_path)) == 2  # still one row per version: no duplicate was added


def test_the_whole_history_of_a_fact_can_be_read_back_from_the_events(tmp_path):
    ids = {}
    for n, facts in enumerate([(A, B), (A,), (A, B), (A,)], start=1):
        snap(tmp_path, sec_with(*facts), n)
    b_id = next(r["version_id"] for r in revenue_versions(tmp_path) if r["val"] == "50")
    assert [(e["event"]) for e in events(tmp_path) if e["version_id"] == b_id] == ["removed", "restored", "removed"]


# --- history can be rebuilt for ANY past snapshot ---------------------------------------------------------------
def test_the_state_at_every_past_snapshot_can_be_rebuilt_and_equals_what_the_sec_sent_then(tmp_path):
    scenarios = [(A, B), (fact(110), B), (fact(110), C), (A, B, C)]
    snapshot_ids = [snap(tmp_path, sec_with(*s), n)["snapshot_id"] for n, s in enumerate(scenarios, start=1)]
    for snapshot_id, scenario in zip(snapshot_ids, scenarios):
        expected = {v2.key_of(v2.FACTS, r) for r in v0.extract_fact_rows(companyfacts(list(scenario)))}
        assert v2.keys_active_at(tmp_path / "ledger", v2.FACTS, CIK, snapshot_id) == expected
    assert v2.verify_ledger(tmp_path / "ledger", tmp_path / "evidence", deep=True)["ok"]


def test_last_seen_is_derived_from_the_capture_log_not_stored(tmp_path):
    ids = [snap(tmp_path, sec_with(*s), n)["snapshot_id"] for n, s in enumerate([(A, B), (A, B), (A,), (A,)], start=1)]
    capture_ids = v2.capture_ids_for(tmp_path / "ledger", CIK)
    st = state(tmp_path)
    a_id = next(r["version_id"] for r in revenue_versions(tmp_path) if r["val"] == "100")
    b_id = next(r["version_id"] for r in revenue_versions(tmp_path) if r["val"] == "50")
    assert v2.last_seen_snapshot(st[a_id], capture_ids) == ids[3]  # active: seen in the latest capture
    assert v2.last_seen_snapshot(st[b_id], capture_ids) == ids[1]  # removed in snapshot 3: last seen in snapshot 2
    assert "last_seen" not in ",".join(v2.FACTS.version_cols)


def test_descriptive_field_changes_are_recorded_as_events_but_blanks_are_ignored(tmp_path):
    snap(tmp_path, sec_with(fact(100, frame=None)), 1)
    snap(tmp_path, sec_with(fact(100, frame="CY2023")), 2)  # the SEC assigned a frame tag later
    snap(tmp_path, sec_with(fact(100, frame=None)), 3)      # blank again: ignored, not treated as a change
    changes = [e for e in events(tmp_path) if e["event"] == "payload_changed"]
    assert len(changes) == 1 and json.loads(changes[0]["detail"]) == {"frame": "CY2023"}
    assert state(tmp_path)[revenue_versions(tmp_path)[0]["version_id"]].payload["frame"] == "CY2023"
    assert len(revenue_versions(tmp_path)) == 1  # still one version


# --- append-only across a busy history -----------------------------------------------------------------------------
def test_no_file_is_ever_edited_across_a_busy_history(tmp_path):
    snapshots = [(A, B), (A, B), (fact(110), B), (fact(110),), (fact(110), B, C), (fact(110), B, C)]
    previous = {}
    for n, facts in enumerate(snapshots, start=1):
        snap(tmp_path, sec_with(*facts), n)
        current = ledger_files(tmp_path)
        assert_only_appended(previous, current)
        previous = current


def test_a_company_that_was_not_captured_is_never_treated_as_removed(tmp_path):
    sec = FakeSec({"AAA": {"cik": 1, "facts": companyfacts([A]), "subs": submissions(), "pages": {}},
                   "BBB": {"cik": 2, "facts": companyfacts([B]), "subs": submissions(), "pages": {}}})
    snap(tmp_path, sec, 1, tickers=("AAA", "BBB"))
    snap(tmp_path, sec, 2, tickers=("AAA",))  # BBB simply not looked at this time
    assert not (tmp_path / "ledger" / "events.csv").exists()  # no removal was invented for BBB
    captures = [(c["ticker"], c["snapshot_id"]) for c in rows(tmp_path, "captures.csv")]
    second = rows(tmp_path, "snapshots.csv")[1]["snapshot_id"]
    assert ("BBB", second) not in captures and ("AAA", second) in captures  # BBB was not captured in snapshot 2
    bbb_state = state(tmp_path, cik="0000000002")[versions(tmp_path, cik="0000000002")[0]["version_id"]]
    assert bbb_state.status == "active"
    # its derived "last seen" is its own last capture (snapshot 1), not the global latest snapshot
    assert v2.last_seen_snapshot(bbb_state, v2.capture_ids_for(tmp_path / "ledger", "0000000002")) == \
           rows(tmp_path, "snapshots.csv")[0]["snapshot_id"]


# --- integrity checks -------------------------------------------------------------------------------------------
def test_a_clean_ledger_verifies_including_the_deep_check(tmp_path):
    for n, facts in enumerate([(A, B), (A,), (A, B, C)], start=1):
        snap(tmp_path, sec_with(*facts), n)
    result = v2.verify_ledger(tmp_path / "ledger", tmp_path / "evidence", deep=True)
    assert result["ok"], result["problems"]
    assert result["counts"]["deep_matches"] == 6  # 3 captures x (facts + filings)


def test_verify_detects_an_edited_fact_row(tmp_path):
    snap(tmp_path, sec_with(A), 1)
    path = v2.company_path(tmp_path / "ledger", v2.FACTS, CIK)
    path.write_text(path.read_text().replace(",100,", ",999,"))  # quietly change a stored value
    result = v2.verify_ledger(tmp_path / "ledger", tmp_path / "evidence")
    assert not result["ok"] and any("does not match its content" in p for p in result["problems"])


def test_verify_detects_a_capture_count_that_disagrees_with_the_ledger(tmp_path):
    snap(tmp_path, sec_with(A, B), 1)
    path = tmp_path / "ledger" / "captures.csv"
    captures = v0.read_csv(path)
    captures[0]["facts_observed"] = "99"
    v0.write_csv(path, v2.CAPTURE_COLUMNS, captures)
    assert any("ledger replay gives" in p for p in v2.verify_ledger(tmp_path / "ledger", tmp_path / "evidence")["problems"])


def test_verify_detects_events_that_point_at_nothing_or_break_the_sequence(tmp_path):
    snap(tmp_path, sec_with(A, B), 1)
    snapshot_id = rows(tmp_path, "snapshots.csv")[0]["snapshot_id"]
    v2.append_rows(tmp_path / "ledger" / "events.csv", v2.EVENT_COLUMNS, [
        {"snapshot_id": snapshot_id, "cik": CIK, "table": "facts", "version_id": "deadbeefdeadbeef", "event": "removed",
         "superseded_by": "", "detail": ""},
        {"snapshot_id": snapshot_id, "cik": CIK, "table": "facts", "version_id": versions(tmp_path)[0]["version_id"],
         "event": "restored", "superseded_by": "", "detail": ""}])
    problems = " ".join(v2.verify_ledger(tmp_path / "ledger", tmp_path / "evidence")["problems"])
    assert "unknown version" in problems and "had not ended" in problems


def test_deep_check_detects_a_ledger_that_disagrees_with_the_stored_sec_files(tmp_path):
    snap(tmp_path, sec_with(A, B), 1)
    path = v2.company_path(tmp_path / "ledger", v2.FACTS, CIK)
    lines = path.read_text().splitlines()
    path.write_text("\n".join(lines[:-1]) + "\n")  # drop one fact row from the ledger
    result = v2.verify_ledger(tmp_path / "ledger", tmp_path / "evidence", deep=True)
    assert not result["ok"] and any("differs from the stored SEC data" in p for p in result["problems"])


def test_deep_check_skips_captures_whose_evidence_is_not_stored_and_says_so(tmp_path):
    snap(tmp_path, sec_with(A), 1)
    for blob in (tmp_path / "evidence" / "blobs").iterdir():
        blob.unlink()
    result = v2.verify_ledger(tmp_path / "ledger", tmp_path / "evidence", deep=True)
    assert result["ok"] and result["counts"]["deep_skipped_no_evidence"] == 1 and result["counts"]["evidence_missing_locally"] >= 3


def test_tampered_evidence_is_reported(tmp_path):
    snap(tmp_path, sec_with(A), 1)
    next((tmp_path / "evidence" / "blobs").iterdir()).write_bytes(v0.compress(b'{"edited": true}'))
    assert v2.verify_ledger(tmp_path / "ledger", tmp_path / "evidence")["counts"]["evidence_corrupted"] == 1


# --- safety rules -----------------------------------------------------------------------------------------------------
def test_a_snapshot_that_is_not_newer_than_the_last_one_is_refused(tmp_path):
    snap(tmp_path, sec_with(A), 1)
    with pytest.raises(ValueError, match="not be newer"):
        snap(tmp_path, sec_with(A), 1)


def test_appending_refuses_a_file_with_the_wrong_header_and_does_not_touch_it_when_there_is_nothing_to_add(tmp_path):
    path = tmp_path / "x.csv"
    path.write_text("a,b\n1,2\n")
    with pytest.raises(ValueError, match="unexpected header"):
        v2.append_rows(path, ["a", "c"], [{"a": "1", "c": "3"}])
    stamp = path.stat().st_mtime_ns
    v2.append_rows(path, ["a", "b"], [])
    assert path.stat().st_mtime_ns == stamp and path.read_text() == "a,b\n1,2\n"


def test_an_older_format_ledger_is_refused(tmp_path):
    (tmp_path / "ledger").mkdir()
    (tmp_path / "ledger" / v2.FORMAT_FILE).write_text(json.dumps({"format_version": 1}))
    with pytest.raises(ValueError, match="expected 2"):
        snap(tmp_path, sec_with(A), 1)


def test_provenance_is_recorded_on_the_snapshot_row_and_never_contains_contact_details(tmp_path):
    prov = provenance.summarize("abc1234", ["ledger_v2.py", "data/ledger_v2/events.csv", "docs/x.md"])
    snap(tmp_path, sec_with(A), 1, prov=prov)
    row = rows(tmp_path, "snapshots.csv")[0]
    assert (row["code_commit"], row["source_dirty"], row["data_dirty"], row["source_dirty_paths"], row["dirty_basis"]) == \
           ("abc1234", "true", "true", "ledger_v2.py", "source_files_only")
    assert "@" not in (tmp_path / "ledger" / "snapshots.csv").read_text()
