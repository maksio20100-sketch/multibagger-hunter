"""The M2 ledger scope: which concepts and filings are recorded, and that a missing acceptance time is never replaced silently."""

import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import ledger_scope as S  # noqa: E402


def facts(**concepts):
    out = {"facts": {"us-gaap": {}, "dei": {}}}
    for name, entries in concepts.items():
        taxonomy = "dei" if name.startswith("Entity") else "us-gaap"
        out["facts"][taxonomy][name] = {"units": {"shares" if taxonomy == "dei" else "USD": entries}}
    return out


def entry(val, end="2025-12-31", accn="A-1", form="10-K", filed="2026-02-20", start="2025-01-01", **extra):
    return dict({"start": start, "end": end, "val": val, "accn": accn, "form": form, "filed": filed, "fy": 2025, "fp": "FY"}, **extra)


def test_the_scope_covers_every_revenue_candidate_the_universe_work_found_plus_the_cover_page_facts():
    concepts = S.ledger_concepts()
    for name in ("Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "RevenueFromContractWithCustomerIncludingAssessedTax",
                 "SalesRevenueNet", "SalesRevenueGoodsNet", "SalesRevenueServicesNet", "HomeBuildingRevenue", "OperatingIncomeLoss"):
        assert name in concepts["us-gaap"]
    assert concepts["dei"] == ["EntityPublicFloat", "EntityCommonStockSharesOutstanding"]


def test_only_concepts_in_scope_become_fact_rows_and_duplicates_collapse():
    raw = facts(Revenues=[entry(100), entry(100, frame="CY2025"), entry(110, accn="A-2", filed="2026-05-01")],
                SomethingElse=[entry(5)], EntityPublicFloat=[entry(7)])
    raw["facts"]["us-gaap"]["SomethingElse"] = {"units": {"USD": [entry(5)]}}
    rows = S.extract_fact_rows(raw)
    assert sorted((r["concept"], r["val"], r["accn"]) for r in rows) == [("EntityPublicFloat", "7", "A-1"), ("Revenues", "100", "A-1"),
                                                                       ("Revenues", "110", "A-2")]
    assert next(r for r in rows if r["val"] == "100")["frame"] == "CY2025"  # the more informative duplicate is kept


def listing(forms):
    cols = {"form": [], "filingDate": [], "reportDate": [], "acceptanceDateTime": [], "accessionNumber": [], "primaryDocument": [], "isXBRL": []}
    for i, (form, accepted) in enumerate(forms):
        cols["form"].append(form); cols["filingDate"].append("2026-03-02"); cols["reportDate"].append("2025-12-31")
        cols["acceptanceDateTime"].append(accepted); cols["accessionNumber"].append(f"0000000001-26-{i:06d}")
        cols["primaryDocument"].append("d.htm"); cols["isXBRL"].append(1)
    return cols


def test_periodic_reports_and_the_status_notices_are_in_scope_and_other_forms_are_not():
    main = {"filings": {"recent": listing([("10-K", "2026-03-02T16:00:00.000Z"), ("10-Q/A", "2026-05-02T16:00:00.000Z"), ("8-K", "2026-03-01T01:00:00.000Z"),
                                           ("25-NSE", "2026-06-01T12:00:00.000Z"), ("NT 10-Q", "2026-11-12T20:00:00.000Z"),
                                           ("8-A12B", "2026-06-01T12:00:00.000Z"), ("15-12G", "2026-11-27T12:00:00.000Z"),
                                           ("S-8", "2026-01-01T12:00:00.000Z"), ("10-KT", "2026-01-02T12:00:00.000Z")])}}
    page = listing([("10-K405", "1999-03-30T13:00:00.000Z"), ("4", "1999-03-30T13:00:00.000Z")])
    forms = sorted(r["form"] for r in S.extract_filing_rows(main, [page]))
    assert forms == ["10-K", "10-K405", "10-KT", "10-Q/A", "15-12G", "25-NSE", "8-A12B", "NT 10-Q"]


def test_a_missing_acceptance_time_stays_missing_in_the_ledger_rows():
    main = {"filings": {"recent": listing([("10-K", ""), ("10-Q", None)])}}
    rows = S.extract_filing_rows(main, [])
    assert [r["acceptance_datetime"] for r in rows] == ["", ""] and all(r["filing_date"] == "2026-03-02" for r in rows)


def test_known_at_is_the_acceptance_time_and_never_silently_the_filing_date():
    accepted = {"acceptance_datetime": "2026-03-02T22:15:30.000Z", "filing_date": "2026-03-03"}  # accepted after 5:30 pm ET: dated the next day
    assert S.known_at(accepted) == datetime(2026, 3, 2, 22, 15, 30, tzinfo=timezone.utc)
    missing = {"acceptance_datetime": "", "filing_date": "2026-03-03"}
    assert S.known_at(missing) is None                                                   # strict is the default
    assert S.known_at(missing, strict=True, allow_filing_date_fallback=True) is None     # strict wins over the fallback flag
    fallback = S.known_at(missing, strict=False, allow_filing_date_fallback=True)       # explicit, labelled by the caller
    assert fallback == datetime(2026, 3, 3, 23, 59, 59, tzinfo=timezone.utc)
    assert S.known_at(missing, strict=False) is None                                     # not strict is still not a silent fallback


def test_the_scope_has_a_fingerprint_that_changes_when_the_scope_changes(monkeypatch):
    before = S.scope_sha256()
    assert before == S.scope_sha256()
    monkeypatch.setattr(S, "REVENUE_CANDIDATE_EXTRAS", ("SalesRevenueServicesNet", "AnotherRevenueConcept"))
    assert S.scope_sha256() != before
