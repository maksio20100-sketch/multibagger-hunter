"""Tests for the snapshot ledger. A fake SEC is used, so they run offline and instantly."""

import copy
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import ledger  # noqa: E402
import sec_client  # noqa: E402

CIK = "0000000001"


def fact(val, end="2023-12-31", start="2023-01-01", accn="0000000001-24-000001", form="10-K", filed="2024-02-01"):
    return {"start": start, "end": end, "val": val, "accn": accn, "form": form, "filed": filed, "fy": 2023, "fp": "FY"}


def companyfacts(revenue_facts, extra_concepts=None):
    facts = {"us-gaap": {"Revenues": {"units": {"USD": revenue_facts}}}}
    facts["us-gaap"].update(extra_concepts or {})
    return {"cik": 1, "entityName": "Test Corp", "facts": facts}


def submissions(forms=None, pages=None):
    forms = forms or [("0000000001-24-000001", "10-K", "2024-02-01", "2024-02-01T21:30:00.000Z", "2023-12-31")]
    recent = {"accessionNumber": [f[0] for f in forms], "form": [f[1] for f in forms],
              "filingDate": [f[2] for f in forms], "acceptanceDateTime": [f[3] for f in forms],
              "reportDate": [f[4] for f in forms], "primaryDocument": ["doc.htm"] * len(forms),
              "isXBRL": [1] * len(forms)}
    return {"cik": "1", "filings": {"recent": recent, "files": pages or []}}


class FakeSec:
    """Serves canned JSON by URL, like sec_client.fetch_bytes would."""

    def __init__(self, facts, subs=None, pages=None):
        self.facts, self.subs, self.pages = facts, subs or submissions(), pages or {}

    def __call__(self, url):
        if url == sec_client.TICKERS_URL:
            body = {"0": {"cik_str": 1, "ticker": "TEST", "title": "Test Corp"}}
        elif url == sec_client.SUBMISSIONS_URL.format(cik=CIK):
            body = self.subs
        elif url == sec_client.COMPANYFACTS_URL.format(cik=CIK):
            body = self.facts
        elif url in self.pages:
            body = self.pages[url]
        else:
            raise AssertionError(f"unexpected URL {url}")
        return json.dumps(body, sort_keys=True).encode(), 200, {"ETag": '"abc"', "Last-Modified": "x", "Date": "y"}


def clock(start):
    state = {"t": start}

    def now():
        state["t"] += timedelta(seconds=1)
        return state["t"]
    return now


T1 = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
T2 = datetime(2026, 1, 2, 12, 0, tzinfo=timezone.utc)
T3 = datetime(2026, 1, 3, 12, 0, tzinfo=timezone.utc)


def snap(tmp_path, sec, when):
    return ledger.run_snapshot(["TEST"], sec, tmp_path / "ledger", tmp_path / "evidence", "test-universe",
                               now=clock(when))


def facts_rows(tmp_path):
    return ledger.read_csv(tmp_path / "ledger" / "facts" / f"CIK{CIK}.csv")


def revenue_rows(tmp_path):
    return [r for r in facts_rows(tmp_path) if r["concept"] == "Revenues"]


# --- the first snapshot -------------------------------------------------------
def test_first_snapshot_stores_evidence_and_creates_active_rows(tmp_path):
    summary = snap(tmp_path, FakeSec(companyfacts([fact(100)])), T1)
    rows = revenue_rows(tmp_path)
    assert len(rows) == 1 and rows[0]["status"] == "active" and rows[0]["val"] == "100"
    assert rows[0]["first_seen_snapshot"] == rows[0]["last_seen_snapshot"] == summary["snapshot_id"]
    sources = ledger.read_csv(tmp_path / "ledger" / "sources.csv")
    assert {s["kind"] for s in sources} == {"tickers", "submissions", "companyfacts"}
    for source in sources:  # every download is stored and matches its fingerprint
        assert ledger.sha256_hex(ledger.read_blob(tmp_path / "evidence", source["sha256"])) == source["sha256"]
    assert ledger.verify_ledger(tmp_path / "ledger", tmp_path / "evidence")["ok"]


def test_only_selected_concepts_and_dei_fields_enter_the_ledger(tmp_path):
    data = companyfacts([fact(100)], {"SomethingWeNeverUse": {"units": {"USD": [fact(5)]}}})
    data["facts"]["dei"] = {"EntityPublicFloat": {"units": {"USD": [fact(9, start=None, end="2023-06-30")]}}}
    snap(tmp_path, FakeSec(data), T1)
    assert {r["concept"] for r in facts_rows(tmp_path)} == {"Revenues", "EntityPublicFloat"}


# --- later snapshots ------------------------------------------------------------
def test_identical_second_snapshot_changes_nothing_but_last_seen_and_stores_no_new_evidence(tmp_path):
    sec = FakeSec(companyfacts([fact(100)]))
    first = snap(tmp_path, sec, T1)
    blobs_before = sorted(p.name for p in (tmp_path / "evidence" / "blobs").iterdir())
    second = snap(tmp_path, sec, T2)
    rows = revenue_rows(tmp_path)
    assert len(rows) == 1 and rows[0]["status"] == "active"
    assert rows[0]["first_seen_snapshot"] == first["snapshot_id"]
    assert rows[0]["last_seen_snapshot"] == second["snapshot_id"]
    assert sorted(p.name for p in (tmp_path / "evidence" / "blobs").iterdir()) == blobs_before  # same bytes: stored once
    assert second["totals"]["facts_added"] == 0 and second["totals"]["facts_superseded"] == 0


def test_a_changed_past_value_is_recorded_as_superseded_never_overwritten(tmp_path):
    snap(tmp_path, FakeSec(companyfacts([fact(100)])), T1)
    snap(tmp_path, FakeSec(companyfacts([fact(110)])), T2)  # SEC silently changed the same fact
    by_val = {r["val"]: r for r in revenue_rows(tmp_path)}
    assert by_val["100"]["status"] == "superseded" and by_val["110"]["status"] == "active"
    assert by_val["100"]["last_seen_snapshot"] < by_val["110"]["first_seen_snapshot"]


def test_a_vanished_fact_is_marked_removed_not_deleted(tmp_path):
    snap(tmp_path, FakeSec(companyfacts([fact(100), fact(50, end="2022-12-31", start="2022-01-01", accn="OLD")])), T1)
    snap(tmp_path, FakeSec(companyfacts([fact(100)])), T2)
    rows = {r["accn"]: r for r in revenue_rows(tmp_path)}
    assert len(rows) == 2 and rows["OLD"]["status"] == "removed" and rows["0000000001-24-000001"]["status"] == "active"


def test_a_new_filing_adds_rows_and_old_rows_stay(tmp_path):
    snap(tmp_path, FakeSec(companyfacts([fact(100)])), T1)
    new = fact(130, end="2024-12-31", start="2024-01-01", accn="0000000001-25-000001", filed="2025-02-01")
    snap(tmp_path, FakeSec(companyfacts([fact(100), new])), T2)
    assert sorted(r["val"] for r in revenue_rows(tmp_path)) == ["100", "130"]
    assert all(r["status"] == "active" for r in revenue_rows(tmp_path))


def test_a_removed_fact_that_returns_becomes_active_again(tmp_path):
    both = companyfacts([fact(100), fact(50, end="2022-12-31", start="2022-01-01", accn="OLD")])
    snap(tmp_path, FakeSec(both), T1)
    snap(tmp_path, FakeSec(companyfacts([fact(100)])), T2)
    snap(tmp_path, FakeSec(both), T3)
    assert all(r["status"] == "active" for r in revenue_rows(tmp_path))


def test_the_ledger_never_loses_rows_across_snapshots(tmp_path):
    snap(tmp_path, FakeSec(companyfacts([fact(100), fact(1, accn="B")])), T1)
    n1 = len(facts_rows(tmp_path))
    snap(tmp_path, FakeSec(companyfacts([fact(7)])), T2)  # almost everything changed or vanished
    assert len(facts_rows(tmp_path)) >= n1


# --- submissions (the "known at" timestamps) -------------------------------------
def test_submissions_keep_acceptance_timestamps_include_older_pages_and_skip_other_forms(tmp_path):
    page_url = sec_client.SUBMISSIONS_FILE_URL.format(name="CIK0000000001-submissions-001.json")
    main = submissions([("A-1", "10-K", "2024-02-01", "2024-02-01T21:30:00.000Z", "2023-12-31"),
                        ("A-2", "8-K", "2024-03-01", "2024-03-01T12:00:00.000Z", "2024-03-01")],
                       pages=[{"name": "CIK0000000001-submissions-001.json"}])
    page = {"accessionNumber": ["A-0"], "form": ["10-Q"], "filingDate": ["2019-05-01"],
            "acceptanceDateTime": ["2019-05-01T20:00:00.000Z"], "reportDate": ["2019-03-31"],
            "primaryDocument": ["q.htm"], "isXBRL": [1]}
    snap(tmp_path, FakeSec(companyfacts([fact(100)]), main, {page_url: page}), T1)
    rows = {r["accession_number"]: r for r in ledger.read_csv(tmp_path / "ledger" / "submissions" / f"CIK{CIK}.csv")}
    assert set(rows) == {"A-1", "A-0"}  # the 8-K is skipped; the older page is included
    assert rows["A-1"]["acceptance_datetime"] == "2024-02-01T21:30:00.000Z"
    assert any(s["kind"] == "submissions_page" for s in ledger.read_csv(tmp_path / "ledger" / "sources.csv"))


# --- integrity -------------------------------------------------------------------
def test_verify_detects_tampered_evidence(tmp_path):
    snap(tmp_path, FakeSec(companyfacts([fact(100)])), T1)
    victim = next((tmp_path / "evidence" / "blobs").iterdir())
    victim.write_bytes(ledger.compress(b'{"quietly": "edited"}'))  # valid gzip, wrong content
    result = ledger.verify_ledger(tmp_path / "ledger", tmp_path / "evidence")
    assert not result["ok"] and result["counts"]["evidence_corrupted"] == 1


def test_missing_local_evidence_is_reported_but_is_not_corruption(tmp_path):
    snap(tmp_path, FakeSec(companyfacts([fact(100)])), T1)
    for blob in (tmp_path / "evidence" / "blobs").iterdir():
        blob.unlink()  # e.g. a fresh git clone: evidence is not committed
    result = ledger.verify_ledger(tmp_path / "ledger", tmp_path / "evidence")
    assert result["ok"] and result["counts"]["evidence_missing_locally"] >= 3


def test_verify_detects_a_ledger_row_pointing_at_an_unknown_snapshot(tmp_path):
    snap(tmp_path, FakeSec(companyfacts([fact(100)])), T1)
    path = tmp_path / "ledger" / "facts" / f"CIK{CIK}.csv"
    rows = ledger.read_csv(path)
    rows[0]["last_seen_snapshot"] = "29990101T000000Z"
    ledger.write_csv(path, ledger.FACT_COLUMNS, rows)
    assert not ledger.verify_ledger(tmp_path / "ledger", tmp_path / "evidence")["ok"]


def test_compression_is_deterministic_and_content_addressing_is_stable():
    assert ledger.compress(b"same") == ledger.compress(b"same")
    assert ledger.sha256_hex(b"abc") == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"


def test_request_headers_with_contact_details_are_never_recorded():
    assert "User-Agent" not in sec_client.EVIDENCE_HEADERS
    assert not any("agent" in c.lower() for c in ledger.SOURCE_COLUMNS)


def test_unknown_ticker_is_an_error(tmp_path):
    with pytest.raises(ValueError):
        ledger.run_snapshot(["NOPE"], FakeSec(companyfacts([])), tmp_path / "l", tmp_path / "e", "u", now=clock(T1))
