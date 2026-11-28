"""Tests for the v0 -> v2 ledger migration: it must preserve everything, never touch v0, never overwrite,
leave nothing behind on failure, and refuse to invent history that v0 never recorded."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import ledger as v0  # noqa: E402
import ledger_migration as mig  # noqa: E402
import ledger_v2 as v2  # noqa: E402
from fake_sec import FakeSec, clock, companyfacts, day, fact, filing, submissions  # noqa: E402

CIK = "0000000001"
A = fact(100)
B = fact(50, end="2022-12-31", start="2022-01-01", accn="0000000001-23-000001", filed="2023-02-01")
C = fact(130, end="2024-12-31", start="2024-01-01", accn="0000000001-25-000001", filed="2025-02-01")
F1 = filing("A-1")
F2 = filing("A-2", form="10-Q", filed="2024-05-01", accepted="2024-05-01T20:00:00.000Z", report="2024-03-31")


def sec(facts, filings=None):
    return FakeSec.single(companyfacts(list(facts)), submissions(filings or [F1]))


def build_v0(tmp_path, scenarios, dirty_flags=None):
    """Create a real v0 ledger by running v0's own snapshot code over several snapshots."""
    v0_dir, evidence = tmp_path / "ledger_v0", tmp_path / "evidence"
    for n, (facts, filings) in enumerate(scenarios, start=1):
        flag = (dirty_flags or {}).get(n, False)
        v0.run_snapshot(["TEST"], sec(facts, filings), v0_dir, evidence, "test-universe", code_commit="abc1234",
                        code_dirty=flag, now=clock(day(n)))
    return v0_dir, evidence


BUSY = [((A, B), [F1]),              # 1: initial
        ((fact(110), B), [F1]),      # 2: A amended, B still there
        ((fact(110), C), [F1, F2]),  # 3: B removed, C added, a new filing
        ((fact(110), C), [F1, F2])]  # 4: nothing changed


def migrate(tmp_path, v0_dir, evidence, name="ledger_v2", **kwargs):
    fixed = clock(day(100))
    return mig.migrate_v0_to_v2(v0_dir, tmp_path / name, evidence, now=fixed, **kwargs)


def hashes(folder):
    return mig.file_hashes(Path(folder))


# --- preservation --------------------------------------------------------------------------------------------------
def test_every_v0_record_survives_with_identical_content_status_and_history(tmp_path):
    v0_dir, evidence = build_v0(tmp_path, BUSY)
    report = migrate(tmp_path, v0_dir, evidence)
    out = tmp_path / "ledger_v2"

    assert report["deep_check"] == "complete" and report["checks_passed"] >= 10
    assert v2.verify_ledger(out, evidence, deep=True)["ok"]

    old_facts = v0.read_csv(v0_dir / "facts" / f"CIK{CIK}.csv")
    new_facts = v0.read_csv(out / "facts" / f"CIK{CIK}.csv")
    assert {v2.key_of(v2.FACTS, r) for r in old_facts} == {v2.key_of(v2.FACTS, r) for r in new_facts}
    assert len(old_facts) == len(new_facts) and report["records_migrated"]["facts"] == len(old_facts)

    st = v2.replay(v2.FACTS, new_facts, v2.load_events(out)[(CIK, "facts")])
    by_val = {r["val"]: r["version_id"] for r in new_facts if r["concept"] == "Revenues"}
    assert st[by_val["100"]].status == "superseded" and st[by_val["100"]].superseded_by == by_val["110"]
    assert st[by_val["50"]].status == "removed" and st[by_val["110"]].status == "active"
    # history preserved: the amendment happened in snapshot 2, the removal in snapshot 3
    snapshot_ids = [s["snapshot_id"] for s in v0.read_csv(v0_dir / "snapshots.csv")]
    assert st[by_val["100"]].ended == snapshot_ids[1] and st[by_val["50"]].ended == snapshot_ids[2]


def test_accession_numbers_and_sec_acceptance_timestamps_are_preserved(tmp_path):
    v0_dir, evidence = build_v0(tmp_path, BUSY)
    migrate(tmp_path, v0_dir, evidence)
    out = tmp_path / "ledger_v2"
    old = {(r["accession_number"], r["acceptance_datetime"], r["report_date"], r["filing_date"])
           for r in v0.read_csv(v0_dir / "submissions" / f"CIK{CIK}.csv")}
    new = {(r["accession_number"], r["acceptance_datetime"], r["report_date"], r["filing_date"])
           for r in v0.read_csv(out / "filings" / f"CIK{CIK}.csv")}
    assert old == new and ("A-2", "2024-05-01T20:00:00.000Z", "2024-03-31", "2024-05-01") in new
    old_accn = {r["accn"] for r in v0.read_csv(v0_dir / "facts" / f"CIK{CIK}.csv")}
    assert old_accn == {r["accn"] for r in v0.read_csv(out / "facts" / f"CIK{CIK}.csv")}


def test_all_integrity_fingerprints_and_snapshot_history_are_preserved(tmp_path):
    v0_dir, evidence = build_v0(tmp_path, BUSY, dirty_flags={1: True, 2: True, 3: False, 4: False})
    migrate(tmp_path, v0_dir, evidence)
    out = tmp_path / "ledger_v2"
    assert v0.read_csv(out / "sources.csv") == v0.read_csv(v0_dir / "sources.csv")  # every fingerprint, in order
    old = v0.read_csv(v0_dir / "snapshots.csv")
    new = v0.read_csv(out / "snapshots.csv")
    assert [r["snapshot_id"] for r in new] == [r["snapshot_id"] for r in old]
    assert [r["code_dirty_legacy"] for r in new] == ["true", "true", "false", "false"]  # the old flag is kept, renamed
    # the legacy whole-tree flag cannot be re-interpreted for snapshots that said "dirty"
    assert [r["source_dirty"] for r in new] == ["unknown", "unknown", "false", "false"]
    assert all(r["dirty_basis"] == "legacy_whole_tree" for r in new)
    assert [r["facts_added"] for r in new] == [r["facts_added"] for r in old]


def test_derived_last_seen_equals_the_last_seen_v0_stored_for_every_row(tmp_path):
    v0_dir, evidence = build_v0(tmp_path, BUSY)
    migrate(tmp_path, v0_dir, evidence)
    out = tmp_path / "ledger_v2"
    capture_ids = v2.capture_ids_for(out, CIK)
    new_rows = v0.read_csv(out / "facts" / f"CIK{CIK}.csv")
    states = v2.replay(v2.FACTS, new_rows, v2.load_events(out)[(CIK, "facts")])
    id_of = {v2.key_of(v2.FACTS, r): r["version_id"] for r in new_rows}
    for old in v0.read_csv(v0_dir / "facts" / f"CIK{CIK}.csv"):
        assert v2.last_seen_snapshot(states[id_of[v2.key_of(v2.FACTS, old)]], capture_ids) == old["last_seen_snapshot"]


def test_the_migrated_ledger_rebuilds_the_state_of_every_historical_snapshot_from_the_evidence(tmp_path):
    v0_dir, evidence = build_v0(tmp_path, BUSY)
    migrate(tmp_path, v0_dir, evidence)
    result = v2.verify_ledger(tmp_path / "ledger_v2", evidence, deep=True)
    assert result["ok"] and result["counts"]["deep_matches"] == 8  # 4 snapshots x (facts + filings)


# --- safety --------------------------------------------------------------------------------------------------------
def test_the_v0_ledger_is_never_modified(tmp_path):
    v0_dir, evidence = build_v0(tmp_path, BUSY)
    before = hashes(v0_dir)
    stamps = {p: p.stat().st_mtime_ns for p in v0_dir.rglob("*") if p.is_file()}
    report = migrate(tmp_path, v0_dir, evidence)
    assert hashes(v0_dir) == before and report["v0_untouched"] is True
    assert {p: p.stat().st_mtime_ns for p in v0_dir.rglob("*") if p.is_file()} == stamps
    assert json.loads((tmp_path / "ledger_v2" / "LEDGER_FORMAT.json").read_text())["migrated_from"]["file_sha256"] == before


def test_it_refuses_to_overwrite_an_existing_destination(tmp_path):
    v0_dir, evidence = build_v0(tmp_path, BUSY)
    out = tmp_path / "ledger_v2"
    out.mkdir()
    (out / "precious.txt").write_text("do not touch")
    with pytest.raises(mig.MigrationError, match="Refusing to overwrite"):
        migrate(tmp_path, v0_dir, evidence)
    assert [p.name for p in out.iterdir()] == ["precious.txt"] and (out / "precious.txt").read_text() == "do not touch"


def test_a_failed_check_leaves_nothing_behind_and_v0_untouched(tmp_path):
    v0_dir, evidence = build_v0(tmp_path, BUSY)
    path = v0_dir / "facts" / f"CIK{CIK}.csv"
    rows = v0.read_csv(path)
    active = next(r for r in rows if r["status"] == "active")
    active["last_seen_snapshot"] = rows[0]["first_seen_snapshot"]  # corrupt v0: claims it was last seen long ago
    v0.write_csv(path, v0.FACT_COLUMNS, rows)
    before = hashes(v0_dir)
    with pytest.raises(mig.MigrationError, match="last-seen"):
        migrate(tmp_path, v0_dir, evidence)
    assert not (tmp_path / "ledger_v2").exists() and not (tmp_path / "ledger_v2.migrating").exists()
    assert hashes(v0_dir) == before


def test_it_refuses_to_invent_history_that_v0_never_recorded(tmp_path):
    # A fact vanished in snapshot 2 and came back in snapshot 3. v0 only shows it as "active", so the gap is lost.
    # The stored SEC evidence proves the gap existed, so the migration must abort instead of guessing.
    scenarios = [((A, B), [F1]), ((A,), [F1]), ((A, B), [F1])]
    v0_dir, evidence = build_v0(tmp_path, scenarios)
    with pytest.raises(mig.MigrationError, match="deep evidence cross-check"):
        migrate(tmp_path, v0_dir, evidence)
    assert not (tmp_path / "ledger_v2").exists() and not (tmp_path / "ledger_v2.migrating").exists()


def test_require_evidence_fails_when_the_deep_check_cannot_run_and_otherwise_reports_partial(tmp_path):
    v0_dir, evidence = build_v0(tmp_path, BUSY)
    for blob in (evidence / "blobs").iterdir():
        blob.unlink()
    with pytest.raises(mig.MigrationError, match="could not be deep-checked"):
        migrate(tmp_path, v0_dir, evidence, name="strict", require_evidence=True)
    assert not (tmp_path / "strict").exists()
    report = migrate(tmp_path, v0_dir, evidence, name="lenient")
    assert report["deep_check"].startswith("partial")  # honest about what could not be verified


def test_a_folder_that_is_not_a_v0_ledger_is_rejected(tmp_path):
    (tmp_path / "empty").mkdir()
    with pytest.raises(mig.MigrationError, match="does not look like a v0 ledger"):
        mig.migrate_v0_to_v2(tmp_path / "empty", tmp_path / "out", tmp_path / "evidence")


def test_migration_is_deterministic(tmp_path):
    v0_dir, evidence = build_v0(tmp_path, BUSY)
    migrate(tmp_path, v0_dir, evidence, name="first")
    migrate(tmp_path, v0_dir, evidence, name="second")
    assert hashes(tmp_path / "first") == hashes(tmp_path / "second")


# --- life after migration ---------------------------------------------------------------------------------------------
def test_an_unchanged_snapshot_after_migration_rewrites_nothing(tmp_path):
    v0_dir, evidence = build_v0(tmp_path, BUSY)
    migrate(tmp_path, v0_dir, evidence)
    out = tmp_path / "ledger_v2"
    before = hashes(out)
    v2.run_snapshot(["TEST"], sec((fact(110), C), [F1, F2]), out, evidence, "test-universe", now=clock(day(200)))
    after = hashes(out)
    changed = {name for name in before if after[name] != before[name]}
    assert changed <= {"snapshots.csv", "sources.csv", "captures.csv"}  # only the observation logs grew
    assert not any(name.startswith(("facts/", "filings/")) or name == "events.csv" for name in changed)
    assert v2.verify_ledger(out, evidence, deep=True)["ok"]


def test_a_real_change_after_migration_is_recorded_normally(tmp_path):
    v0_dir, evidence = build_v0(tmp_path, BUSY)
    migrate(tmp_path, v0_dir, evidence)
    out = tmp_path / "ledger_v2"
    summary = v2.run_snapshot(["TEST"], sec((fact(115), C), [F1, F2]), out, evidence, "test-universe", now=clock(day(200)))
    last = [e for e in v0.read_csv(out / "events.csv") if e["event"] == "superseded"][-1]
    assert last["snapshot_id"] == summary["snapshot_id"]  # the new amendment, recorded in the NEW snapshot
    assert summary["events_written"] == 1 and summary["versions_written"] == 1
    assert v2.verify_ledger(out, evidence, deep=True)["ok"]
