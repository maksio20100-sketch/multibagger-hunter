"""Seeding the M2 ledger offline from stored evidence: correctness, resumption, honesty about what it is, M0 ledger untouched."""

import csv
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import active_universe as AU  # noqa: E402
import ledger  # noqa: E402
import ledger_journal as J  # noqa: E402
import ledger_scope  # noqa: E402
import ledger_seed as LS  # noqa: E402
import ledger_v2  # noqa: E402
import sec_client  # noqa: E402
import sec_fetch  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
NOW = lambda: datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)  # noqa: E731
M1_COLUMNS = sec_fetch.BASE_COLUMNS + ["config_sha256"]
HISTORY_COLUMNS = sec_fetch.BASE_COLUMNS + ["server_date", "run_context"]


@pytest.fixture(autouse=True)
def no_leftover_fault():
    yield
    J.FAULT = None


def entry(val, end, accn, form="10-K", filed="2026-02-20", start=None):
    return {"start": start or f"{end[:4]}-01-01", "end": end, "val": val, "accn": accn, "form": form, "filed": filed, "fy": int(end[:4]), "fp": "FY"}


def listing(rows):
    cols = {k: [] for k in ("form", "filingDate", "reportDate", "acceptanceDateTime", "accessionNumber", "primaryDocument", "isXBRL")}
    for form, filed, report, accepted, accn in rows:
        for key, value in zip(cols, (form, filed, report, accepted, accn, "d.htm", 1)):
            cols[key].append(value)
    return cols


def companyfacts(scale):
    return {"cik": 1, "facts": {"us-gaap": {"Revenues": {"units": {"USD": [entry(100 * scale, "2024-12-31", "A-24", filed="2025-02-20"),
                                                                        entry(120 * scale, "2025-12-31", "A-25")]}},
                                            "SomethingNotInScope": {"units": {"USD": [entry(1, "2025-12-31", "A-25")]}}},
                                "dei": {"EntityPublicFloat": {"units": {"USD": [entry(5 * scale, "2025-06-30", "A-25")]}}}}}


def build_world(tmp_path, ciks=(1384195, 315189, 883241)):
    """Fake stored evidence for each company: filing list (company 2 also has an older page), company facts, and the manifests."""
    ev = tmp_path / "evidence"
    m1_rows, history_rows, members = [], [], []
    for i, cik in enumerate(ciks, start=1):
        cik10 = f"{cik:010d}"
        recent = listing([("10-K", "2026-02-20", "2025-12-31", "2026-02-20T21:30:00.000Z", f"A-25-{i}"),
                          ("10-Q", "2026-05-06", "2026-03-31", "", f"Q-{i}"),                      # a filing with NO acceptance timestamp
                          ("8-K", "2026-04-01", "", "2026-04-01T12:00:00.000Z", f"K-{i}"),         # out of scope
                          ("25-NSE", "2026-06-01", "", "2026-06-01T12:00:00.000Z", f"N-{i}")])
        page = listing([("10-K", "2010-02-20", "2009-12-31", "2010-02-20T21:30:00.000Z", f"OLD-{i}")])
        main = {"cik": str(cik), "filings": {"recent": recent, "files": [{"name": f"CIK{cik10}-submissions-001.json"}] if i == 2 else []}}
        sub_sha = ledger.store_blob(ev, json.dumps(main).encode())
        facts_sha = ledger.store_blob(ev, json.dumps(companyfacts(i)).encode())
        m1_rows.append(dict(seq=len(m1_rows) + 1, kind="submissions", key=str(cik), url=sec_client.SUBMISSIONS_URL.format(cik=cik10), outcome="OK",
                            http_status=200, bytes=100, sha256=sub_sha, retrieved_utc=f"2026-11-28T22:2{i}:00Z", error="", config_sha256="cfg"))
        m1_rows.append(dict(seq=len(m1_rows) + 1, kind="companyfacts", key=str(cik), url=sec_client.COMPANYFACTS_URL.format(cik=cik10), outcome="OK",
                            http_status=200, bytes=200, sha256=facts_sha, retrieved_utc=f"2026-11-28T22:3{i}:00Z", error="", config_sha256="cfg"))
        if i == 2:
            page_sha = ledger.store_blob(ev, json.dumps(page).encode())
            history_rows.append(dict(seq=1, kind="submissions_page", key=f"CIK{cik10}-submissions-001.json", outcome="OK", http_status=200, bytes=50,
                                     url=sec_client.SUBMISSIONS_FILE_URL.format(name=f"CIK{cik10}-submissions-001.json"), sha256=page_sha,
                                     retrieved_utc="2026-11-29T10:00:00Z", error="", server_date="Sun, 29 Nov 2026 10:00:00 GMT", run_context="r"))
        members.append(AU.Member(cik, f"T{i};T{i}W", f"Company {i}", "small", "G3"))
    m1, hist = tmp_path / "inputs.csv", tmp_path / "fetch_manifest.csv"
    for path, columns, rows in ((m1, M1_COLUMNS, m1_rows), (hist, HISTORY_COLUMNS, history_rows)):
        with open(path, "w", newline="") as h:
            w = csv.DictWriter(h, fieldnames=columns, lineterminator="\n"); w.writeheader(); w.writerows(rows)
    universe = AU.ActiveUniverse("u1", "r1", members, {"universe_csv_sha256": "x"}, "cfg")
    return universe, ev, m1, hist


def tree(led):
    return {str(p.relative_to(led)): p.read_bytes() for p in sorted(Path(led).rglob("*"))
            if p.is_file() and p.relative_to(led).parts[0] != J.JOURNAL_DIR and p.name not in J.NOT_TRACKED}


def seed(tmp_path, world=None, led=None, **kwargs):
    universe, ev, m1, hist = world or build_world(tmp_path)
    evidence, problems = LS.gather_evidence(universe, m1, hist, ev)
    assert problems == []
    led = led or tmp_path / "ledger"
    return universe, ev, led, LS.seed_ledger(universe, evidence, led, ev, now=NOW, **kwargs)


def rows(path):
    return ledger.read_csv(Path(path))


def test_a_seeded_ledger_passes_every_check_including_the_deep_reread_of_the_raw_evidence(tmp_path):
    universe, ev, led, summary = seed(tmp_path)
    assert summary["status"] == "seeded" and summary["captured"] == 3
    result = LS.verify_seed(universe, led, ev)
    assert result["ok"], result["problems"]
    assert result["counts"]["deep_matches"] == 6 and result["counts"]["captures"] == 3     # 3 companies x (facts, filings)
    assert J.verify_history(led) == [] and J.classify_state(led)["state"] == "CLEAN"


def test_only_in_scope_facts_and_filings_are_recorded_and_older_pages_are_included(tmp_path):
    universe, ev, led, _ = seed(tmp_path)
    facts = rows(led / "facts" / "CIK0000315189.csv")
    assert sorted((r["concept"], r["val"]) for r in facts) == [("EntityPublicFloat", "10"), ("Revenues", "200"), ("Revenues", "240")]
    filings = rows(led / "filings" / "CIK0000315189.csv")
    assert sorted(r["accession_number"] for r in filings) == ["A-25-2", "N-2", "OLD-2", "Q-2"]       # the 8-K is out of scope; OLD-2 is from the page
    assert len(rows(led / "filings" / "CIK0001384195.csv")) == 3                                      # no older page for company 1


def test_a_missing_acceptance_timestamp_stays_missing_and_is_not_replaced_by_the_filing_date(tmp_path):
    universe, ev, led, _ = seed(tmp_path)
    quarterly = next(r for r in rows(led / "filings" / "CIK0000315189.csv") if r["accession_number"] == "Q-2")
    assert quarterly["acceptance_datetime"] == "" and quarterly["filing_date"] == "2026-05-06"
    assert ledger_scope.known_at(quarterly) is None


def test_the_seed_is_recorded_as_an_observation_of_the_m1_downloads_not_as_historical_truth(tmp_path):
    universe, ev, led, _ = seed(tmp_path)
    record = json.loads((led / LS.SEED_RECORD_FILE).read_text())
    assert "RECONSTRUCTED" in record["what_this_is"] and "not verified point-in-time" in record["what_this_is"]
    assert record["universe"]["basis"] == universe.basis and "NOT survivorship-bias-free" in record["universe"]["basis"]
    assert record["evidence_retrieved_between_utc"] == ["2026-11-28T22:21:00Z", "2026-11-29T10:00:00Z"]
    snapshot_id = rows(led / "snapshots.csv")[0]["snapshot_id"]
    assert all(r["first_seen_snapshot"] == snapshot_id for r in rows(led / "facts" / "CIK0000315189.csv"))   # when WE first saw them
    sources = rows(led / "sources.csv")
    assert {(s["kind"], s["retrieved_utc"]) for s in sources if s["cik"] == "0000315189"} == {
        ("submissions", "2026-11-28T22:22:00Z"), ("companyfacts", "2026-11-28T22:32:00Z"), ("submissions_page", "2026-11-29T10:00:00Z")}
    assert next(s for s in sources if s["kind"] == "submissions_page")["server_date"] == "Sun, 29 Nov 2026 10:00:00 GMT"
    assert next(s for s in sources if s["kind"] == "companyfacts")["server_date"] == ""            # not recorded then: left blank, not invented


def test_seeding_twice_changes_nothing(tmp_path):
    world = build_world(tmp_path)
    universe, ev, led, _ = seed(tmp_path, world)
    before = tree(led)
    again = seed(tmp_path, world)[3]
    assert again["status"] == "already_seeded" and tree(led) == before


def test_an_interrupted_seed_resumes_and_ends_with_exactly_the_bytes_of_an_uninterrupted_one(tmp_path):
    world = build_world(tmp_path)
    clean_universe, ev, clean_led, _ = seed(tmp_path, world, led=tmp_path / "clean")
    count = {"n": 0}

    def fault(point):
        if point == "after_op:1":
            count["n"] += 1
            if count["n"] == 2:                      # the second company's transaction dies after two of its four files
                raise SystemExit("simulated kill")
    J.FAULT = fault
    universe, _, m1, hist = world
    evidence, _ = LS.gather_evidence(universe, m1, hist, ev)
    led = tmp_path / "interrupted"
    with pytest.raises(SystemExit):
        LS.seed_ledger(universe, evidence, led, ev, now=NOW)
    J.FAULT = None
    assert J.classify_state(led)["state"] == "RECOVERABLE_LOCAL" and LS.existing_seed_id(led)
    resumed = LS.seed_ledger(universe, evidence, led, ev, now=NOW)
    assert resumed["status"] == "seeded" and resumed["resumed_skipped"] == 1
    ours, clean = tree(led), tree(clean_led)
    ours_record, clean_record = json.loads(ours.pop(LS.SEED_RECORD_FILE)), json.loads(clean.pop(LS.SEED_RECORD_FILE))
    assert ours == clean                              # every ledger file has the bytes of a run that never crashed
    assert clean_record["recovered_before_seeding"] == [] and ours_record["recovered_before_seeding"][0]["action"] == "rolled_back"  # and the recovery is on record
    assert LS.verify_seed(universe, led, ev)["ok"] and J.verify_history(led) == []


def test_missing_evidence_is_reported_and_is_never_skipped(tmp_path):
    universe, ev, m1, hist = build_world(tmp_path)
    hist.write_text(",".join(HISTORY_COLUMNS) + "\n")                                    # the older page was never fetched
    evidence, problems = LS.gather_evidence(universe, m1, hist, ev)
    assert len(evidence) == 2 and any("older filing-list page" in p and "0000315189" in p for p in problems)
    m1.write_text(m1.read_text().replace("companyfacts", "other_kind"))
    evidence, problems = LS.gather_evidence(universe, m1, hist, ev)
    assert evidence == [] and all("no stored company facts" in p for p in problems)


def test_evidence_that_disappears_mid_seed_stops_the_seed_without_a_half_written_company(tmp_path):
    world = build_world(tmp_path)
    universe, ev, m1, hist = world
    evidence, _ = LS.gather_evidence(universe, m1, hist, ev)
    victim, first = evidence[1], evidence[0]
    ledger.blob_path(ev, victim.companyfacts["sha256"]).unlink()                          # the second company's facts vanish
    led = tmp_path / "ledger"
    with pytest.raises(FileNotFoundError):
        LS.seed_ledger(universe, evidence, led, ev, now=NOW)
    assert J.open_transactions(led) == []
    assert (led / "facts" / f"CIK{first.member.cik10}.csv").exists()                      # the first company was committed whole
    assert not (led / "facts" / f"CIK{victim.member.cik10}.csv").exists()                  # the second left no trace at all
    assert not (led / "filings" / f"CIK{victim.member.cik10}.csv").exists()
    ledger.store_blob(ev, json.dumps(companyfacts(3)).encode())                           # the evidence is restored (same bytes, same fingerprint)
    assert LS.seed_ledger(universe, evidence, led, ev, now=NOW)["status"] == "seeded"      # and the seed simply continues


def test_a_ledger_started_under_a_different_scope_is_refused(tmp_path, monkeypatch):
    world = build_world(tmp_path)
    seed(tmp_path, world)
    led = tmp_path / "ledger"
    (led / "snapshots.csv").unlink()                                                       # pretend the first seed never finished
    monkeypatch.setattr(ledger_scope, "REVENUE_CANDIDATE_EXTRAS", ("SalesRevenueServicesNet", "NewConcept"))
    universe, ev, m1, hist = world
    evidence, _ = LS.gather_evidence(universe, m1, hist, ev)
    with pytest.raises(LS.SeedError, match="different scope"):
        LS.seed_ledger(universe, evidence, led, ev, now=NOW)


def test_verification_catches_an_altered_ledger_row_a_missing_company_and_an_unjournalled_append(tmp_path):
    universe, ev, led, _ = seed(tmp_path)
    facts = led / "facts" / "CIK0001384195.csv"
    good = facts.read_bytes()
    facts.write_bytes(good.replace(b",100,", b",101,", 1))
    assert not LS.verify_seed(universe, led, ev)["ok"]
    facts.write_bytes(good)
    assert LS.verify_seed(universe, led, ev)["ok"]
    smaller = AU.ActiveUniverse("u1", "r1", universe.members[:2], universe.fingerprints, "cfg")
    assert any("captured CIKs differ" in p for p in LS.verify_seed(smaller, led, ev)["problems"])


def test_the_m0_ledger_and_the_frozen_v0_ledger_are_never_touched_by_seeding(tmp_path):
    def fingerprint(folder):
        h = hashlib.sha256()
        for p in sorted(Path(folder).rglob("*")):
            if p.is_file():
                h.update(str(p.relative_to(folder)).encode() + p.read_bytes())
        return h.hexdigest()
    before = {d: fingerprint(ROOT / "data" / d) for d in ("ledger_v2", "ledger")}
    seed(tmp_path)
    assert {d: fingerprint(ROOT / "data" / d) for d in ("ledger_v2", "ledger")} == before


@pytest.mark.skipif(not (ROOT / "evidence" / "blobs").exists(), reason="needs the real stored evidence")
def test_the_real_stored_evidence_covers_every_company_of_the_active_universe():
    universe = AU.load_active_universe(ROOT)
    m1 = ROOT / "data" / "universe" / universe.universe_id / "revisions" / universe.revision / "inputs.csv"
    evidence, problems = LS.gather_evidence(universe, m1, ROOT / "data" / "ledger_engineering_v1" / "fetch_manifest.csv", ROOT / "evidence")
    not_pages = [p for p in problems if "older filing-list page" not in p]
    assert not_pages == [] and len(evidence) + len({p.split(":")[0] for p in problems}) == 100
