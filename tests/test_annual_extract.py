"""Annual extraction: point-in-time visibility, annual periods by dates, consolidated revenue rules, statements, freshness, determinism and the gate."""

import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import annual_dataset as AD  # noqa: E402
import annual_extract as AE  # noqa: E402
import ledger  # noqa: E402
import pipeline_state as PS  # noqa: E402
from fake_pipeline_sec import Env  # noqa: E402

POLICY = AE.FreshnessPolicy()


def utc(text):
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def add_fact(env, cik, accn, concept, val, start="2025-01-01", end="2025-12-31", form="10-K", filed="2026-02-20"):
    env.world.co[cik]["facts"].append({"concept": concept, "val": val, "start": start, "end": end, "accn": accn, "form": form, "filed": filed,
                                       "visible_from": env.world.clock})


def annual(env, at, basis=AE.ACCEPTANCE, policy=POLICY, checks=None):
    return {c.cik10: c for c in AE.build_universe_annual(env.ledger_dir, env.universe.members, AE.AsOf(utc(at), basis), policy, checks or {})}


def seeded(tmp_path, **extra):
    env = Env(tmp_path, n=1)
    cik = env.ciks[0]
    for concept, val in extra.items():
        add_fact(env, cik, f"K-{cik}-0", concept, val)
    env.run()
    return env, cik, f"{cik:010d}"


# ---------------------------------------------------------------------------------------------------------------
# Point-in-time visibility
# ---------------------------------------------------------------------------------------------------------------
def test_acceptance_basis_shows_a_fact_from_the_second_it_was_accepted_and_not_before(tmp_path):
    env, cik, c10 = seeded(tmp_path)
    before = annual(env, "2026-02-20T21:29:59Z")[c10]
    at = annual(env, "2026-02-20T21:30:00Z")[c10]
    assert before.rows == [] and [r["revenue"] for r in at.rows] == [str(1000 + cik % 7)]


def test_before_the_seed_the_acceptance_basis_is_reconstructed_and_the_observed_basis_is_empty(tmp_path):
    env, cik, c10 = seeded(tmp_path)
    reconstructed = annual(env, "2026-06-01T00:00:00Z", AE.ACCEPTANCE)[c10]
    observed = annual(env, "2026-06-01T00:00:00Z", AE.OBSERVED)[c10]
    assert reconstructed.rows[0]["origin"] == "RECONSTRUCTED" and observed.rows == []


def test_observed_basis_shows_a_fact_from_our_observation_and_it_is_still_reconstructed(tmp_path):
    env, cik, c10 = seeded(tmp_path)
    row = annual(env, "2026-12-01T12:00:00Z", AE.OBSERVED)[c10].rows[0]
    assert row["revenue"] == str(1000 + cik % 7) and row["origin"] == "RECONSTRUCTED"


def test_a_correction_is_not_visible_before_it_was_observed_and_later_data_is_marked_observed(tmp_path):
    env, cik, c10 = seeded(tmp_path)
    old = str(1000 + cik % 7)
    env.world.change_fact(cik, f"K-{cik}-0", 5555)
    env.next_day(36)
    env.run()                                                              # reconciliation finds the correction on 2027-01-06
    between = annual(env, "2026-12-15T00:00:00Z")[c10].rows[0]
    after = annual(env, "2027-01-07T00:00:00Z")[c10].rows[0]
    assert between["revenue"] == old                                      # no look-ahead through the correction
    assert after["revenue"] == "5555" and after["origin"] == "OBSERVED"


def test_a_later_filing_that_changes_a_year_marks_it_restated_and_wins(tmp_path):
    env, cik, c10 = seeded(tmp_path)
    env.next_day()
    env.world.add_filing(cik, "K-NEXT", form="10-K", filed="2027-01-02", report="2025-12-31", accepted="2027-01-02T15:00:00.000Z",
                         facts=[(2222, "2025-01-01", "2025-12-31")])
    env.run()
    row = annual(env, "2027-01-03T00:00:00Z")[c10].rows[0]
    assert row["revenue"] == "2222" and row["restated"] == "yes"


def test_a_fact_whose_filing_has_no_acceptance_time_is_excluded_not_guessed(tmp_path):
    env = Env(tmp_path, n=1)
    cik = env.ciks[0]
    env.world.remove_filing(cik, f"K-{cik}-0")
    env.world.co[cik]["facts"] = []
    env.world.add_filing(cik, "K-NA", form="10-K", filed="2026-02-20", report="2025-12-31", accepted="", facts=[(777, "2025-01-01", "2025-12-31")])
    env.run()
    result = annual(env, "2026-11-30T00:00:00Z")[f"{cik:010d}"]
    assert result.rows == [] and result.excluded_no_acceptance == 1


def test_a_naive_as_of_time_is_refused():
    with pytest.raises(ValueError):
        AE.AsOf(datetime(2026, 1, 1))
    with pytest.raises(ValueError):
        AE.AsOf(utc("2026-01-01T00:00:00Z"), "whenever")


# ---------------------------------------------------------------------------------------------------------------
# Annual periods are found by dates
# ---------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("start,end,expected", [("2025-01-01", "2025-12-31", True), ("2024-12-30", "2025-12-28", True), ("2024-12-29", "2026-01-03", True),
                                                ("2025-07-01", "2025-12-31", False), ("2024-01-01", "2025-12-31", False), ("2025-01-01", "2026-03-01", False)])
def test_only_year_long_periods_count_as_annual(tmp_path, start, end, expected):
    env = Env(tmp_path, n=1)
    cik = env.ciks[0]
    env.world.co[cik]["facts"] = []
    add_fact(env, cik, f"K-{cik}-0", "Revenues", 100, start, end)
    env.run()
    rows = annual(env, "2026-11-30T00:00:00Z")[f"{cik:010d}"].rows
    assert bool(rows) is expected


def test_quarterly_filings_never_make_an_annual_row(tmp_path):
    env, cik, c10 = seeded(tmp_path)
    env.next_day()
    env.world.add_filing(cik, "Q-1", form="10-Q", filed="2026-12-02", report="2026-09-30", accepted="2026-12-02T10:00:00.000Z",
                         facts=[(300, "2026-07-01", "2026-09-30")])
    env.run()
    assert [r["period_end"] for r in annual(env, "2026-12-05T00:00:00Z")[c10].rows] == ["2025-12-31"]


# ---------------------------------------------------------------------------------------------------------------
# Consolidated revenue
# ---------------------------------------------------------------------------------------------------------------
def pv(concept, value):
    return AE.PeriodValue(concept, value, date(2025, 1, 1), date(2025, 12, 31), "A-1", utc("2026-02-20T21:30:00Z"), True, False)


def cons(**values):
    return AE.consolidate_revenue({c: pv(c, v) for c, v in values.items()})


def test_one_total_concept_is_used():
    r = cons(Revenues=100)
    assert (r.code, r.value, r.source, r.concept) == ("SINGLE_CONCEPT", 100, "LEDGER_FACT", "Revenues")


def test_concepts_that_agree_use_the_highest_priority_name():
    r = cons(Revenues=100, RevenueFromContractWithCustomerExcludingAssessedTax=100)
    assert r.code == "CONCEPTS_AGREE" and r.concept == "RevenueFromContractWithCustomerExcludingAssessedTax" and r.value == 100


def test_the_revenues_total_wins_over_a_smaller_contract_revenue_and_is_flagged():
    r = cons(Revenues=4473175, RevenueFromContractWithCustomerExcludingAssessedTax=3603979)      # the Harley-Davidson shape
    assert (r.code, r.value, r.flags) == ("TOTAL_REVENUES_CONCEPT", 4473175, ["MULTI_CONCEPT_DISAGREE"])


def test_disagreement_without_a_larger_revenues_total_is_ambiguous_and_gives_no_number():
    r = cons(Revenues=90, RevenueFromContractWithCustomerExcludingAssessedTax=100)
    assert (r.code, r.value) == ("AMBIGUOUS", None) and "MULTI_CONCEPT_DISAGREE" in r.flags
    r = cons(SalesRevenueNet=90, RevenueFromContractWithCustomerExcludingAssessedTax=100)
    assert (r.code, r.value) == ("AMBIGUOUS", None)


def test_components_alone_are_not_a_consolidated_revenue():
    r = cons(HomeBuildingRevenue=3186775)                                                           # the Meritage shape
    assert (r.code, r.value) == ("COMPONENT_ONLY", None)
    assert cons(SalesRevenueServicesNet=5).value is None


def test_a_component_larger_than_the_chosen_total_is_ambiguous():
    r = cons(Revenues=100, SalesRevenueGoodsNet=150)
    assert (r.code, r.value) == ("AMBIGUOUS", None) and r.flags == ["COMPONENT_EXCEEDS_TOTAL"]
    assert cons(Revenues=100, SalesRevenueGoodsNet=60).code == "SINGLE_CONCEPT"


def test_no_concept_is_not_reported():
    assert AE.consolidate_revenue({}).code == "NOT_REPORTED"


# ---------------------------------------------------------------------------------------------------------------
# Income statements applied to the ledger's revenue
# ---------------------------------------------------------------------------------------------------------------
def chk(status="STATEMENT_ROW", value=100_000.0, scale=1000, label="Total revenues"):
    return AE.StatementCheckRow("0000000001", "A-9", status, "2025-12-31", value, scale, "2026-02-20T21:30:00Z", "2026-11-30T00:00:00Z", label)


def test_a_matching_statement_verifies_the_ledger_value_within_its_rounding():
    base = cons(Revenues=100_400, RevenueFromContractWithCustomerExcludingAssessedTax=60_000)
    assert AE.apply_statement(base, chk(value=100_000)).code == "VERIFIED_FROM_STATEMENT"      # |100400-100000| <= 500 (half a thousand)
    assert AE.apply_statement(base, chk(value=99_000)).code == "STATEMENT_CONFLICT"


def test_a_conflict_gives_no_number():
    r = AE.apply_statement(cons(Revenues=100_000), chk(value=50_000))
    assert r.code == "STATEMENT_CONFLICT" and r.value is None


def test_a_statement_resolves_what_the_ledger_could_not_and_derived_values_stay_labelled():
    ambiguous = cons(Revenues=90, RevenueFromContractWithCustomerExcludingAssessedTax=100)
    resolved = AE.apply_statement(ambiguous, chk(value=2_659_108_000, scale=1000))
    assert (resolved.code, resolved.source, resolved.value) == ("RESOLVED_BY_STATEMENT", "STATEMENT_ROW", 2_659_108_000)
    derived = AE.apply_statement(AE.consolidate_revenue({}), chk("DERIVED_SEGMENT_SUM", 5_857_637_000, label="Homebuilding + Financial Service"))
    assert (derived.code, derived.source, "DERIVED" in derived.flags) == ("DERIVED_FROM_STATEMENT", "STATEMENT_DERIVED", True)


def test_unusable_statements_change_nothing():
    base = cons(Revenues=100)
    for status in ("AMBIGUOUS", "NOT_FOUND", "UNREADABLE", "NO_ANNUAL_COLUMN"):
        assert AE.apply_statement(base, chk(status, None)) is base
    assert AE.apply_statement(base, None) is base


def test_a_statement_is_only_visible_after_its_filing_was_accepted_or_retrieved():
    checks = {("0000000001", "2025-12-31"): chk()}
    assert AE.visible_checks(checks, AE.AsOf(utc("2026-02-20T21:29:59Z"), AE.ACCEPTANCE)) == {}
    assert AE.visible_checks(checks, AE.AsOf(utc("2026-02-20T21:30:00Z"), AE.ACCEPTANCE)) == checks
    assert AE.visible_checks(checks, AE.AsOf(utc("2026-02-20T21:30:00Z"), AE.OBSERVED)) == {}          # we had not read it yet
    assert AE.visible_checks(checks, AE.AsOf(utc("2026-11-30T00:00:00Z"), AE.OBSERVED)) == checks


# ---------------------------------------------------------------------------------------------------------------
# Freshness
# ---------------------------------------------------------------------------------------------------------------
def codes(company):
    return sorted({c for c, _ in company.issues})


def test_recent_annual_revenue_is_fresh(tmp_path):
    env, cik, c10 = seeded(tmp_path)
    assert annual(env, "2026-12-01T12:00:00Z")[c10].issues == []


def test_annual_revenue_older_than_the_limit_is_stale_and_the_limit_is_configurable(tmp_path):
    env, cik, c10 = seeded(tmp_path)
    assert codes(annual(env, "2027-07-01T00:00:00Z")[c10]) == []                      # 546 days after 2025-12-31
    assert codes(annual(env, "2027-07-04T00:00:00Z")[c10]) == ["STALE_REVENUE"]       # 549 days
    strict = AE.FreshnessPolicy(max_age_days=300)
    assert codes(annual(env, "2026-12-01T12:00:00Z", policy=strict)[c10]) == ["STALE_REVENUE"]


def test_a_company_with_no_revenue_at_all_is_missing(tmp_path):
    env = Env(tmp_path, n=1)
    env.world.co[env.ciks[0]]["facts"] = []
    env.run()
    assert codes(annual(env, "2026-12-01T12:00:00Z")[f"{env.ciks[0]:010d}"]) == ["REVENUE_MISSING"]


def test_a_new_10k_whose_revenue_is_not_in_the_data_is_lagging_after_the_grace_period(tmp_path):
    env, cik, c10 = seeded(tmp_path)
    env.next_day(81)                                                                  # 2027-02-20
    env.world.add_filing(cik, "K-2026", form="10-K", filed="2027-02-20", report="2026-12-31", accepted="2027-02-20T10:00:00.000Z")   # no facts
    env.run()
    assert codes(annual(env, "2027-03-01T00:00:00Z")[c10]) == []                       # 9 days: still within the grace period
    assert codes(annual(env, "2027-03-10T00:00:00Z")[c10]) == ["REVENUE_LAGGING"]


def test_an_unverified_rule_pick_is_reported_until_a_statement_confirms_it(tmp_path):
    env, cik, c10 = seeded(tmp_path, RevenueFromContractWithCustomerExcludingAssessedTax=600)
    assert codes(annual(env, "2026-12-01T12:00:00Z")[c10]) == ["REVENUE_UNVERIFIED"]          # Revenues (1000+) > contract revenue (600)
    confirm = {(c10, "2025-12-31"): AE.StatementCheckRow(c10, "A", "STATEMENT_ROW", "2025-12-31", float(1000 + cik % 7), 1, "2026-02-20T21:30:00Z", "2026-11-30T00:00:00Z", "Revenue")}
    done = annual(env, "2026-12-01T12:00:00Z", checks=confirm)[c10]
    assert done.issues == [] and done.rows[0]["revenue_code"] == "VERIFIED_FROM_STATEMENT"


def test_a_stale_company_is_resolved_by_a_derived_statement_of_its_newest_year(tmp_path):
    env = Env(tmp_path, n=1)
    cik = env.ciks[0]
    env.world.co[cik]["facts"] = []
    add_fact(env, cik, f"K-{cik}-0", "HomeBuildingRevenue", 3186775000, "2017-01-01", "2017-12-31")
    env.run()
    c10 = f"{cik:010d}"
    assert codes(annual(env, "2026-12-01T12:00:00Z")[c10]) == ["REVENUE_MISSING"]
    check = {(c10, "2025-12-31"): AE.StatementCheckRow(c10, "A", "DERIVED_SEGMENT_SUM", "2025-12-31", 5857637000.0, 1000, "2026-02-20T21:30:00Z",
                                                       "2026-11-30T00:00:00Z", "Homebuilding + Financial Service")}
    resolved = annual(env, "2026-12-01T12:00:00Z", checks=check)[c10]
    assert resolved.issues == []
    latest = [r for r in resolved.rows if r["period_end"] == "2025-12-31"][0]
    assert latest["revenue_code"] == "DERIVED_FROM_STATEMENT" and latest["revenue_source"] == "STATEMENT_DERIVED"
    strict = AE.FreshnessPolicy(accepted_revenue_sources=("LEDGER_FACT", "STATEMENT_ROW"))
    assert codes(annual(env, "2026-12-01T12:00:00Z", policy=strict, checks=check)[c10]) == ["REVENUE_UNVERIFIED"]


def test_other_required_metrics_follow_the_same_freshness_rule(tmp_path):
    env, cik, c10 = seeded(tmp_path)
    wide = AE.FreshnessPolicy(required_metrics=("revenue", "operating_income"))
    assert codes(annual(env, "2026-12-01T12:00:00Z", policy=wide)[c10]) == ["OPERATING_INCOME_MISSING"]


# ---------------------------------------------------------------------------------------------------------------
# Dataset, manifest, determinism
# ---------------------------------------------------------------------------------------------------------------
def policy_file(tmp_path):
    p = tmp_path / "fp.json"
    p.write_text(json.dumps({"policy_id": "FP-T", "required_metrics": ["revenue"], "max_age_days": 548, "lag_grace_days": 14,
                             "accepted_revenue_sources": ["LEDGER_FACT", "STATEMENT_ROW", "STATEMENT_DERIVED"]}))
    return p


def test_the_dataset_is_deterministic_and_the_manifest_fingerprints_inputs_and_outputs(tmp_path):
    env = Env(tmp_path / "env", n=3)
    env.run()
    checks = tmp_path / "statement_checks.csv"
    a, b = tmp_path / "a", tmp_path / "b"
    as_of = AE.AsOf(utc("2026-12-01T12:00:00Z"))
    m1 = AD.build_dataset(env.ledger_dir, env.universe.members, as_of, policy_file(tmp_path), checks, a)
    m2 = AD.build_dataset(env.ledger_dir, env.universe.members, as_of, policy_file(tmp_path), checks, b)
    for name in ("annual.csv", "quality.csv", "issues.csv"):
        assert (a / name).read_bytes() == (b / name).read_bytes()
    assert m1["outputs"] == m2["outputs"] and m1["inputs"] == m2["inputs"]
    assert m1["inputs"]["ledger_tree_sha256"] == AD.ledger_tree_sha256(env.ledger_dir) and len(m1["inputs"]["ledger_tree_sha256"]) == 64
    assert m1["inputs"]["freshness_policy_id"] == "FP-T" and m1["companies"] == 3 and m1["rows"] == 3
    assert "NOT for backtesting" in m1["universe_note"] and "RECONSTRUCTED" in m1["origin_meaning"]
    on_disk = json.loads((a / "MANIFEST.json").read_text())
    assert on_disk["outputs"]["annual.csv"] == m1["outputs"]["annual.csv"]


def test_every_dataset_build_carries_its_readme_with_the_disclaimers(tmp_path):
    """Regression (found by the remote verification): the published dataset folder is replaced as a whole, which silently dropped the README that had been committed
    beside it. The README is now written by the builder, so every publication carries its disclaimer."""
    env = Env(tmp_path / "env", n=1)
    env.run()
    AD.build_dataset(env.ledger_dir, env.universe.members, AE.AsOf(utc("2026-12-01T12:00:00Z")), policy_file(tmp_path), tmp_path / "none.csv", tmp_path / "out")
    text = (tmp_path / "out" / "README.md").read_text()
    assert "NOT for backtesting" in text and "RECONSTRUCTED" in text and "never back-dated" in text and "not investment advice" in text
    again = tmp_path / "again"
    AD.build_dataset(env.ledger_dir, env.universe.members, AE.AsOf(utc("2026-12-02T12:00:00Z")), policy_file(tmp_path), tmp_path / "none.csv", again)
    assert (again / "README.md").read_text() == text                                   # static: it never changes the dataset fingerprint


def test_the_ledger_fingerprint_changes_when_the_ledger_changes(tmp_path):
    env = Env(tmp_path, n=2)
    env.run()
    before = AD.ledger_tree_sha256(env.ledger_dir)
    env.next_day()
    env.world.add_filing(env.ciks[0], "Q-1", filed="2026-12-02", accepted="2026-12-02T10:00:00.000Z", facts=[(5, "2026-07-01", "2026-09-30")])
    env.run()
    assert AD.ledger_tree_sha256(env.ledger_dir) != before


def test_the_quality_table_has_one_row_per_company_with_its_issues(tmp_path):
    env = Env(tmp_path / "env", n=2)
    env.world.co[env.ciks[1]]["facts"] = []
    env.run()
    AD.build_dataset(env.ledger_dir, env.universe.members, AE.AsOf(utc("2026-12-01T12:00:00Z")), policy_file(tmp_path), tmp_path / "none.csv", tmp_path / "out")
    rows = {r["cik"]: r for r in ledger.read_csv(tmp_path / "out" / "quality.csv")}
    assert rows[f"{env.ciks[0]:010d}"]["issues"] == "" and rows[f"{env.ciks[1]:010d}"]["issues"] == "REVENUE_MISSING"


# ---------------------------------------------------------------------------------------------------------------
# The statement runner (offline: a fake SEC) and the gate
# ---------------------------------------------------------------------------------------------------------------
def test_the_runner_checks_only_flagged_companies_once_and_records_evidence(tmp_path):
    import sec_fetch
    from test_statement_check import meritage_like, summary_xml
    env = Env(tmp_path / "env", n=2)
    first = env.ciks[0]
    env.world.co[first]["facts"] = []                                  # company 0 has no revenue; company 1 is healthy
    env.run()
    accession = f"K-{first}-0"
    base = f"https://www.sec.gov/Archives/edgar/data/{first}/{accession.replace('-', '')}"
    docs = {base + "/FilingSummary.xml": summary_xml(("CONSOLIDATED STATEMENTS OF OPERATIONS", "Statements", "R5.htm")), base + "/R5.htm": meritage_like()}
    calls = []

    def fetch(url):
        calls.append(url)
        import sec_client
        if url not in docs:
            raise sec_client.SecNotFound("404")
        return docs[url], 200, {}

    manifest = sec_fetch.Manifest(tmp_path / "sm.csv", AD.STATEMENT_MANIFEST_COLUMNS, "run_context")
    collector = sec_fetch.Collector(manifest, tmp_path / "evidence", "ctx", fetch=fetch)
    checks = tmp_path / "statement_checks.csv"
    now = lambda: utc("2026-12-01T13:00:00Z")  # noqa: E731
    added = AD.run_statement_checks(env.ledger_dir, env.universe.members, AE.AsOf(utc("2026-12-01T12:00:00Z")), POLICY, checks, collector, "r1", now)
    assert len(added) == 1 and added[0]["cik"] == f"{first:010d}" and added[0]["status"] == "DERIVED_SEGMENT_SUM" and added[0]["value_usd"] == "5857637000"
    assert len(calls) == 2
    assert added[0]["retrieved_utc"] == manifest.latest(base + "/R5.htm")["retrieved_utc"]            # the real download time, not the runner's clock
    assert {l["treatment"] for l in json.loads(added[0]["lines"])} == {"ADDED", "NOT_ADDED: part of Homebuilding"}
    ledger.read_blob(tmp_path / "evidence", added[0]["page_sha256"])
    again = AD.run_statement_checks(env.ledger_dir, env.universe.members, AE.AsOf(utc("2026-12-01T12:00:00Z")), POLICY, checks, collector, "r2", now)
    assert again == [] and len(calls) == 2


def test_the_gate_blocks_stale_revenue_and_only_an_exact_unexpired_policy_unblocks_it(tmp_path):
    env = Env(tmp_path, n=2)
    check = AD.make_quality_check(policy_file(tmp_path), tmp_path / "none.csv")
    assert env.run(quality_check=check).gate_passed                    # fresh data: the gate passes
    env.next_day(560)                                                  # 2027-06-14 + ... annual revenue is now older than 548 days
    result = env.run(quality_check=check)
    assert not result.gate_passed and any("STALE_REVENUE" in r for r in result.gate_reasons)
    entry = {"policy_id": "QP-T", "reason_codes": ["STALE_REVENUE"], "rationale": "documented", "review_by": "2030-01-01"}
    env.policy = PS.QuarantinePolicy(({**entry, "cik": env.ciks[0]},))
    assert not env.run(quality_check=check).gate_passed                # only company 0 is accepted; company 1 still blocks
    env.policy = PS.QuarantinePolicy(({**entry, "cik": env.ciks[0]}, {**entry, "policy_id": "QP-U", "cik": env.ciks[1]}))
    assert env.run(quality_check=check).gate_passed
    env.policy = PS.QuarantinePolicy(({**entry, "cik": None, "review_by": "2020-01-01"},))
    assert not env.run(quality_check=check).gate_passed                # expired accepts nothing
    env.policy = PS.QuarantinePolicy(({**entry, "cik": None, "status": "superseded"},))
    assert not env.run(quality_check=check).gate_passed                # superseded accepts nothing


def test_an_advancing_pointer_is_withheld_while_required_data_is_unreliable(tmp_path):
    env = Env(tmp_path, n=1)
    env.world.co[env.ciks[0]]["facts"] = []
    check = AD.make_quality_check(policy_file(tmp_path), tmp_path / "none.csv")
    result = env.run(quality_check=check)
    assert not result.gate_passed and any("REVENUE_MISSING" in r for r in result.gate_reasons)
    assert env.target.latest_verified() is None                         # nothing was ever verified, so the pointer never moved


# ---------------------------------------------------------------------------------------------------------------
# Regression tests added after mutation testing of the rules above
# ---------------------------------------------------------------------------------------------------------------
def test_a_correction_observed_later_never_leaks_into_a_date_before_the_seed(tmp_path):
    env, cik, c10 = seeded(tmp_path)
    old = str(1000 + cik % 7)
    env.world.change_fact(cik, f"K-{cik}-0", 5555)
    env.next_day(36)
    env.run()
    assert annual(env, "2026-06-01T00:00:00Z")[c10].rows[0]["revenue"] == old        # accepted in February, corrected only in 2027


def test_only_accepted_filings_are_visible_on_the_acceptance_basis(tmp_path):
    env = Env(tmp_path, n=1)
    cik = env.ciks[0]
    env.world.add_filing(cik, "K-NA", form="10-K", filed="2026-03-01", report="2025-12-31", accepted="", facts=[(5, "2025-01-01", "2025-12-31")])
    env.run()
    seed = AE.seed_snapshot_id(env.ledger_dir)
    import ledger_v2
    captures, events = ledger.read_csv(env.ledger_dir / "captures.csv"), ledger_v2.load_events(env.ledger_dir)
    view = AE.load_company_view(env.ledger_dir, f"{cik:010d}", AE.AsOf(utc("2026-12-01T12:00:00Z")), seed, captures, events)
    assert {f["accession_number"] for f in view.filings} == {f"K-{cik}-0"}


def test_a_year_long_figure_inside_a_quarterly_filing_is_not_an_annual_figure(tmp_path):
    env = Env(tmp_path, n=1)
    cik = env.ciks[0]
    env.world.co[cik]["facts"] = []
    env.world.add_filing(cik, "Q-1", form="10-Q", filed="2026-02-20", report="2025-12-31", accepted="2026-02-20T10:00:00.000Z", facts=[(500, "2025-01-01", "2025-12-31")])
    env.run()
    assert annual(env, "2026-12-01T12:00:00Z")[f"{cik:010d}"].rows == []


# ---------------------------------------------------------------------------------------------------------------
# The real ledger (when the local data branch is present)
# ---------------------------------------------------------------------------------------------------------------
def _real_ledger(tmp_path):
    import subprocess
    ref = "data/m2-ledger-engineering-v1"
    root = Path(__file__).resolve().parent.parent
    if subprocess.run(["git", "rev-parse", "--verify", "--quiet", ref], cwd=root, capture_output=True).returncode:
        pytest.skip("data branch not available")
    archive = subprocess.run(["git", "archive", ref, "data/ledger_engineering_v1", "data/annual_engineering_v1"], cwd=root, capture_output=True)
    if archive.returncode:
        pytest.skip("annual outputs not committed on the data branch yet")
    subprocess.run(["tar", "-x", "-C", str(tmp_path)], input=archive.stdout, check=True)
    return root, tmp_path / "data" / "ledger_engineering_v1", tmp_path / "data" / "annual_engineering_v1"


def test_on_the_real_ledger_seven_companies_need_statements_and_the_stored_checks_settle_them(tmp_path):
    import active_universe
    root, ledger_dir, annual_dir = _real_ledger(tmp_path)
    members = active_universe.load_active_universe(root).members
    policy = AE.FreshnessPolicy.load(root / "config" / "freshness_policy.json")
    as_of = AE.AsOf(utc("2026-11-30T12:00:00Z"))
    without = [c for c in AE.build_universe_annual(ledger_dir, members, as_of, policy, {}) if c.issues]
    assert {c.ticker for c in without} == {"BHE", "SRPT", "ARQT", "MTH", "HOG", "AR", "XYL"}
    with_checks = [c for c in AE.build_universe_annual(ledger_dir, members, as_of, policy, AE.load_checks(annual_dir / "statement_checks.csv")) if c.issues]
    assert with_checks == []
    mth = [c for c in AE.build_universe_annual(ledger_dir, members, as_of, policy, AE.load_checks(annual_dir / "statement_checks.csv")) if c.ticker == "MTH"][0]
    latest = [r for r in mth.rows if r["period_end"] == "2025-12-31"][0]
    assert latest["revenue_code"] == "DERIVED_FROM_STATEMENT" and latest["revenue"] == "5857637000" and latest["revenue_source"] == "STATEMENT_DERIVED"


def test_an_as_of_in_the_future_is_refused_by_the_command_line_guard():
    now = utc("2026-11-29T23:55:00Z")
    AE.assert_not_future(AE.AsOf(utc("2026-11-29T23:50:00Z")), now)
    AE.assert_not_future(AE.AsOf(utc("2026-11-29T23:56:00Z")), now)          # a minute or two of clock slack
    with pytest.raises(ValueError):
        AE.assert_not_future(AE.AsOf(utc("2026-11-30T12:00:00Z")), now)


# ---------------------------------------------------------------------------------------------------------------
# Statement evidence is never back-dated (M2.4)
# ---------------------------------------------------------------------------------------------------------------
def test_a_seed_era_statement_is_reconstructed_and_shows_when_its_evidence_was_really_retrieved(tmp_path):
    env, cik, c10 = seeded(tmp_path, RevenueFromContractWithCustomerExcludingAssessedTax=600)
    check = {(c10, "2025-12-31"): AE.StatementCheckRow(c10, f"K-{cik}-0", "STATEMENT_ROW", "2025-12-31", float(1000 + cik % 7), 1, "2026-02-20T21:30:00Z",
                                                       "2026-11-29T23:43:27Z", "Revenue")}
    row = annual(env, "2026-12-01T12:00:00Z", checks=check)[c10].rows[0]
    assert row["origin"] == "RECONSTRUCTED" and row["revenue_evidence_retrieved_utc"] == "2026-11-29T23:43:27Z"       # collected nine months after the filing
    assert annual(env, "2026-12-01T12:00:00Z")[c10].rows[0]["revenue_evidence_retrieved_utc"] == ""                 # no statement, no evidence time


def test_a_statement_read_after_the_pipeline_saw_the_filing_arrive_is_observed(tmp_path):
    env, cik, c10 = seeded(tmp_path)
    env.next_day()
    env.world.add_filing(cik, "K-NEW", form="10-K", filed="2026-12-02", report="2026-12-31", accepted="2026-12-02T10:00:00.000Z",
                         facts=[(2000, "2026-01-01", "2026-12-31")])
    add_fact(env, cik, "K-NEW", "RevenueFromContractWithCustomerExcludingAssessedTax", 900, "2026-01-01", "2026-12-31", filed="2026-12-02")
    env.run()                                                                         # first seen on 2026-12-02: after the seed
    def check(retrieved):
        return {(c10, "2026-12-31"): AE.StatementCheckRow(c10, "K-NEW", "STATEMENT_ROW", "2026-12-31", 2000.0, 1, "2026-12-02T10:00:00Z", retrieved, "Revenue")}
    later = [r for r in annual(env, "2026-12-05T00:00:00Z", checks=check("2026-12-03T00:00:00Z"))[c10].rows if r["period_end"] == "2026-12-31"][0]
    assert later["origin"] == "OBSERVED" and later["revenue_code"] == "VERIFIED_FROM_STATEMENT"
    stale = [r for r in annual(env, "2026-12-05T00:00:00Z", checks=check("2026-12-01T00:00:00Z"))[c10].rows if r["period_end"] == "2026-12-31"][0]
    assert stale["origin"] == "RECONSTRUCTED"                                         # a statement dated before we even saw the filing cannot be "observed"


def test_regression_a_capture_counts_from_when_its_documents_were_retrieved_not_from_the_runs_start(tmp_path):
    """Codex finding (2026-12-04): every capture of a run carries the run's START time as its snapshot id, so a historical replay at a moment between the start and the
    company's actual retrieval saw a correction the pipeline did not have yet. A capture now counts from the latest retrieval of its documents (sources.csv)."""
    import csv as _csv
    from datetime import timedelta
    env, cik, c10 = seeded(tmp_path)
    old = str(1000 + cik % 7)
    env.world.change_fact(cik, f"K-{cik}-0", 5555)                        # a correction to an already-accepted filing
    env.next_day(36)
    env.run()
    sources = env.ledger_dir / "sources.csv"
    rows_ = list(_csv.DictReader(open(sources, newline="", encoding="utf-8")))
    snap = max(r["snapshot_id"] for r in rows_ if r["cik"] == c10)
    start = AE.snapshot_time(snap)
    late = (start + timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%SZ")
    for r in rows_:
        if r["snapshot_id"] == snap and r["cik"] == c10:
            r["retrieved_utc"] = late                                      # this company was polled twenty minutes into the run
    with open(sources, "w", newline="", encoding="utf-8") as f:
        w = _csv.DictWriter(f, list(rows_[0].keys()), lineterminator="\n")
        w.writeheader()
        w.writerows(rows_)
    at = lambda minutes: (start + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
    for basis in (AE.ACCEPTANCE, AE.OBSERVED):
        assert annual(env, at(10), basis)[c10].rows[0]["revenue"] == old, basis          # the run had started, but this company's documents were not in hand
        assert annual(env, at(30), basis)[c10].rows[0]["revenue"] == "5555", basis
