"""M3.6: the quarterly dataset is deterministic, documented, fingerprinted, honest about currentness, and its gate hook names the blocking codes."""

import csv
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import annual_dataset as AD  # noqa: E402
import annual_extract as AE  # noqa: E402
import ledger  # noqa: E402
import m3_metrics as MM  # noqa: E402
import quarterly_dataset as QD  # noqa: E402
import quarterly_freshness as QF  # noqa: E402
from fake_pipeline_sec import Env  # noqa: E402

POLICY = {"policy_id": "FP-2", "required_metrics": ["revenue"], "max_filing_gap_days": 150, "lag_grace_days": 14}


def policy_file(tmp_path):
    p = tmp_path / "fp2.json"
    p.write_text(json.dumps(POLICY))
    return p


def utc(text):
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def world(tmp_path, n=2, filed_quarters=True):
    env = Env(tmp_path / "env", n=n)
    if filed_quarters:                                        # three 10-Qs of the open year: discrete quarters with revenue
        for cik in env.ciks:
            for slot, (start, end, filed) in enumerate((("2026-01-01", "2026-03-31", "2026-05-05"), ("2026-04-01", "2026-06-30", "2026-08-05"),
                                                        ("2026-07-01", "2026-09-30", "2026-11-05")), start=1):
                env.world.add_filing(cik, f"Q{slot}-{cik}", form="10-Q", filed=filed, report=end, accepted=f"{filed}T12:00:00.000Z", facts=[(200 + slot, start, end)])
    env.run()
    return env


def build(env, tmp_path, out="out", as_of="2026-12-01T12:00:00Z", policy=None):
    return QD.build_quarterly_dataset(env.ledger_dir, env.universe.members, AE.AsOf(utc(as_of)), policy or policy_file(tmp_path), tmp_path / out)


def read(path):
    return list(csv.DictReader(open(path, newline="", encoding="utf-8")))


def test_the_dataset_is_deterministic_documented_and_fingerprinted(tmp_path):
    env = world(tmp_path)
    m1, m2 = build(env, tmp_path, "a"), build(env, tmp_path, "b")
    for name in m1["outputs"]:
        assert (tmp_path / "a" / name).read_bytes() == (tmp_path / "b" / name).read_bytes()
    assert m1["outputs"] == m2["outputs"] and m1["inputs"] == m2["inputs"]
    assert m1["inputs"]["ledger_tree_sha256"] == AD.ledger_tree_sha256(env.ledger_dir) and m1["inputs"]["scope_id"] == "m2-scope-1"
    text = (tmp_path / "a" / "README.md").read_text()
    assert all(w in text for w in ("NOT for backtesting", "RECONSTRUCTED", "Nothing is estimated", "NOT_INDEPENDENT", "never zero", "currentness"))
    assert "NOT for backtesting" in m1["universe_note"] and m1["companies"] == 2 and json.loads((tmp_path / "a" / "MANIFEST.json").read_text())["outputs"] == m1["outputs"]


def test_every_row_has_a_code_and_nothing_is_filled_when_a_metric_is_outside_the_ledgers_scope(tmp_path):
    env = world(tmp_path)
    build(env, tmp_path)
    rows = read(tmp_path / "out" / "quarterly.csv")
    assert rows and all(r["code"] for r in rows)
    gross = [r for r in rows if r["metric"] == "gross_profit"]
    assert gross and {r["code"] for r in gross} == {"OUT_OF_LEDGER_SCOPE"} and {r["value"] for r in gross} == {""}      # an M2 ledger never recorded gross profit
    revenue = [r for r in rows if r["metric"] == "revenue" and r["fiscal_quarter"] in ("1", "2", "3") and r["fiscal_year"] == "2026"]
    assert {r["code"] for r in revenue} == {"Q_REPORTED"} and sorted(r["value"] for r in revenue)[:3] == ["201", "201", "202"]
    assert all(r["origin"] in ("RECONSTRUCTED", "OBSERVED") and r["currentness"] for r in rows)


def test_currentness_says_why_a_company_is_not_current(tmp_path):
    env = world(tmp_path)
    build(env, tmp_path, "now", as_of="2026-12-01T12:00:00Z")
    fresh = {r["cik"]: r for r in read(tmp_path / "now" / "freshness.csv")}
    assert {r["status"] for r in fresh.values()} == {"CURRENT"} and all(r["issues"] == "" for r in fresh.values())
    # far in the future: the same ledger is stale; every row says so and nothing is labelled current
    late = build(env, tmp_path, "late", as_of="2027-12-01T12:00:00Z")
    assert late["currentness_counts"] == {"STALE": 2} or set(late["currentness_counts"]) <= {"STALE", "OVERDUE"}
    assert {r["currentness"] for r in read(tmp_path / "late" / "quarterly.csv")} <= {"STALE", "OVERDUE"}
    assert {r["currentness"] for r in read(tmp_path / "late" / "ttm.csv")} <= {"STALE", "OVERDUE"} and read(tmp_path / "late" / "issues.csv")


def test_the_quality_hook_names_only_blocking_codes_and_stands_aside_when_everything_is_current(tmp_path):
    env = world(tmp_path)

    class Ctx:
        ledger_dir, universe = env.ledger_dir, env.universe
        now = staticmethod(lambda: utc("2026-12-01T12:00:00Z"))
    hook = QD.make_quarterly_quality_check(policy_file(tmp_path))
    assert hook(Ctx) == []
    Ctx.now = staticmethod(lambda: utc("2027-12-01T12:00:00Z"))
    problems = hook(Ctx)
    assert {c for _, c in problems} <= set(QF.BLOCKING)
    assert sorted({cik for cik, _ in problems}) == sorted(env.ciks) and {c for _, c in problems} & {"STALE_FILINGS", "FILING_OVERDUE"}


def test_an_as_of_in_the_future_is_refused_by_the_command_line():
    import subprocess
    r = subprocess.run([sys.executable, "-W", "ignore", str(Path(__file__).resolve().parent.parent / "scripts" / "quarterly.py"), "build", "--ledger-dir", "/nonexistent",
                        "--out-dir", "/tmp/never", "--as-of", "2099-01-01T00:00:00Z"], capture_output=True, text=True)
    assert r.returncode != 0 and "in the future" in (r.stderr + r.stdout)


def test_the_m3_scope_ledger_is_recognised_from_its_scope_file(tmp_path):
    import test_ledger_seed as TLS
    universe, ev, led, _ = TLS.seed(tmp_path)
    assert QD._scope_of_ledger(led).scope_id == "m2-scope-1" and QD._scope_of_ledger(tmp_path / "empty").scope_id == "m2-scope-1"


# ---------------------------------------------------------------------------------------------------------------
# statements, old gaps, the runner
# ---------------------------------------------------------------------------------------------------------------
from m3_fixtures import calendar_company  # noqa: E402
import fiscal_calendar as FC  # noqa: E402
import quarterly as QT  # noqa: E402


def healthy_company(open_slots=2):
    co = calendar_company(2022, 2025, open_slots=open_slots)
    for y in co.years + ([co.open_year] if co.open_year else []):
        for k in range(1, 4):
            if y is co.open_year and k > open_slots:
                continue
            co.q("Revenues", y, k, 100.0 * k)
        if y is not co.open_year:
            co.fy("Revenues", y, 1000.0)
    return co


def assess_with(co, as_of, checks):
    co.as_of = as_of
    view = co.view()
    result = QT.build_company_quarterly(view, "T1")
    QD.apply_statements(result, view, checks)
    fresh = QF.assess_company(view, "T1", result.calendar, QF.QuarterlyFreshnessPolicy(), {f.accn for f in view.facts}, result.revenue_status)
    return result, fresh


def check_row(accession, value, period_end="2026-06-30", status="STATEMENT_ROW", retrieved="2026-12-05T10:00:00Z", scale="1", label="Total revenues"):
    return {"cik": "0000000001", "accession": accession, "form": "10-Q", "accepted_utc": "2026-08-04T12:00:00Z", "status": status, "period_end": period_end, "value_usd": str(value),
            "scale": scale, "label": label, "detail": "", "page_name": "S", "page": "R4.htm", "summary_sha256": "a" * 64, "page_sha256": "b" * 64, "retrieved_utc": retrieved,
            "run_context": "t", "lines": ""}


def revenue_q(result, slot):
    return next(r for r in result.rows if r.metric == "revenue" and r.pid and r.pid.shape == "Q" and r.pid.slot == slot and r.pid.fiscal_year_end == date(2026, 12, 31))


def ambiguous_q2():
    co = healthy_company()
    co.facts = [f for f in co.facts if not (f.accn == "10-Q-2026-06-30" and f.concept == "Revenues")]
    co.fact("SalesRevenueNet", date(2026, 4, 1), date(2026, 6, 30), 300.0, "10-Q-2026-06-30", "10-Q")
    co.fact("RevenueFromContractWithCustomerExcludingAssessedTax", date(2026, 4, 1), date(2026, 6, 30), 100.0, "10-Q-2026-06-30", "10-Q")
    return co


def test_a_10q_statement_resolves_an_ambiguous_revenue_labelled_and_never_back_dated():
    before_result, before = assess_with(ambiguous_q2(), utc("2026-08-04T12:00:00Z") + timedelta(days=30), {})
    assert "QUARTER_REVENUE_AMBIGUOUS" in {c for c, _ in before.issues} and revenue_q(before_result, 2).value is None
    result, fresh = assess_with(ambiguous_q2(), utc("2026-08-04T12:00:00Z") + timedelta(days=30), {"10-Q-2026-06-30": check_row("10-Q-2026-06-30", 250)})
    row = revenue_q(result, 2)
    assert (row.value, row.code, row.source, row.check) == (250.0, "Q_RESOLVED_BY_STATEMENT", "STATEMENT", "STATEMENT_ONLY") and fresh.issues == []
    assert row.inputs[0]["role"] == "statement" and row.inputs[0]["retrieved_utc"] == "2026-12-05T10:00:00Z" and row.reconstructed is True     # seed-era filing: RECONSTRUCTED
    derived, _ = assess_with(ambiguous_q2(), utc("2026-08-04T12:00:00Z") + timedelta(days=30), {"10-Q-2026-06-30": check_row("10-Q-2026-06-30", 250, status="DERIVED_SEGMENT_SUM")})
    assert revenue_q(derived, 2).code == "Q_DERIVED_FROM_STATEMENT" and "DERIVED" in revenue_q(derived, 2).flags


def test_a_statement_that_agrees_verifies_a_rule_pick_and_one_that_disagrees_is_a_blocking_conflict():
    co = healthy_company()
    co.fact("RevenueFromContractWithCustomerExcludingAssessedTax", date(2026, 4, 1), date(2026, 6, 30), 150.0, "10-Q-2026-06-30", "10-Q")     # Revenues (200) is the rule pick
    as_of = utc("2026-08-04T12:00:00Z") + timedelta(days=30)
    assert "QUARTER_REVENUE_UNVERIFIED" in {c for c, _ in assess_with(co, as_of, {})[1].issues}
    ok_result, ok = assess_with(co, as_of, {"10-Q-2026-06-30": check_row("10-Q-2026-06-30", 200)})
    assert ok.issues == [] and revenue_q(ok_result, 2).check == "STATEMENT_AGREES"
    bad_result, bad = assess_with(co, as_of, {"10-Q-2026-06-30": check_row("10-Q-2026-06-30", 999)})
    assert [c for c, _ in bad.issues] == ["QUARTER_REVENUE_STATEMENT_CONFLICT"] and "STATEMENT_DISAGREES" in revenue_q(bad_result, 2).flags and revenue_q(bad_result, 2).value == 200.0


def test_an_unusable_statement_changes_nothing_and_the_statement_rounding_is_respected():
    co = ambiguous_q2()
    as_of = utc("2026-08-04T12:00:00Z") + timedelta(days=30)
    for status in ("AMBIGUOUS", "NOT_FOUND", "NO_ANNUAL_COLUMN"):
        _, fresh = assess_with(co, as_of, {"10-Q-2026-06-30": check_row("10-Q-2026-06-30", "", status=status)})
        assert "QUARTER_REVENUE_AMBIGUOUS" in {c for c, _ in fresh.issues}
    co2 = healthy_company()
    co2.fact("RevenueFromContractWithCustomerExcludingAssessedTax", date(2026, 4, 1), date(2026, 6, 30), 150.0, "10-Q-2026-06-30", "10-Q")
    _, fresh = assess_with(co2, as_of, {"10-Q-2026-06-30": check_row("10-Q-2026-06-30", 200_400, scale="1000")})      # 200 vs 200,400 USD? scale 1000: |200 - 200400| is large
    assert fresh.issues and fresh.issues[0][0] == "QUARTER_REVENUE_STATEMENT_CONFLICT"


def test_a_statement_read_after_the_pipeline_saw_the_filing_arrive_is_observed():
    co = ambiguous_q2()
    for f in co.filings:
        if f["accession_number"] == "10-Q-2026-06-30":
            f["_first_seen"] = "20260805T000000Z"
    as_of = utc("2026-12-10T00:00:00Z")
    after, _ = assess_with(co, as_of, {"10-Q-2026-06-30": check_row("10-Q-2026-06-30", 250, retrieved="2026-08-06T00:00:00Z")})
    before, _ = assess_with(co, as_of, {"10-Q-2026-06-30": check_row("10-Q-2026-06-30", 250, retrieved="2026-08-04T23:00:00Z")})
    assert revenue_q(after, 2).reconstructed is False and revenue_q(before, 2).reconstructed is True


def test_gaps_in_older_filings_are_recorded_as_information_and_never_block():
    co = healthy_company()
    old = "10-Q-2025-06-30"
    co.facts = [f for f in co.facts if f.accn != old]                                       # an old filing without any facts in the SEC data
    co.fact("SalesRevenueNet", date(2025, 7, 1), date(2025, 9, 30), 400.0, "10-Q-2025-09-30", "10-Q")      # and an old ambiguity (larger than Revenues 300)
    co.fact("RevenueFromContractWithCustomerExcludingAssessedTax", date(2025, 7, 1), date(2025, 9, 30), 100.0, "10-Q-2025-09-30", "10-Q")
    _, fresh = assess_with(co, utc("2026-08-04T12:00:00Z") + timedelta(days=30), {})
    assert fresh.issues == [] and fresh.status == QF.CURRENT
    assert {"HISTORIC_FACTS_GAP", "OLDER_REVENUE_GAP"} <= {c for c, _ in fresh.info}


def test_the_runner_verifies_the_newest_10q_of_a_flagged_company_with_two_requests_and_clears_the_issue(tmp_path):
    import sec_fetch
    import test_statement_check as TSC
    env = Env(tmp_path / "env", n=1)
    cik = env.ciks[0]
    for slot, (start, end, filed) in enumerate((("2026-01-01", "2026-03-31", "2026-05-05"), ("2026-04-01", "2026-06-30", "2026-08-05"), ("2026-07-01", "2026-09-30", "2026-11-05")), 1):
        env.world.add_filing(cik, f"Q{slot}-{cik}", form="10-Q", filed=filed, report=end, accepted=f"{filed}T12:00:00.000Z", facts=[(200 + slot, start, end)])
    env.world.add_fact(cik, f"Q3-{cik}", "RevenueFromContractWithCustomerExcludingAssessedTax", 100.0, "2026-07-01", "2026-09-30", form="10-Q", filed="2026-11-05")   # Revenues 203 is a rule pick
    page = TSC.r_page_groups([("us-gaap_Revenues", "Total revenues", ["203", "190"])], [("3 Months Ended", ["Sep. 30, 2026", "Sep. 30, 2025"])], title="STATEMENTS - USD ($)")
    env.world.serve_statement(cik, f"Q3-{cik}", page, short_name="CONDENSED CONSOLIDATED STATEMENTS OF OPERATIONS")
    env.run()
    as_of = AE.AsOf(utc("2026-12-01T12:00:00Z"))
    policy = QF.QuarterlyFreshnessPolicy()
    assert "QUARTER_REVENUE_UNVERIFIED" in {c for _, f in QD.compute(env.ledger_dir, env.universe.members, as_of, policy) for c, _ in f.issues}
    manifest = sec_fetch.Manifest(tmp_path / "sm.csv", AD.STATEMENT_MANIFEST_COLUMNS, "run_context")
    collector = sec_fetch.Collector(manifest, tmp_path / "evidence", "ctx", fetch=env.world.fetch)
    checks = tmp_path / "statement_checks_quarterly.csv"
    calls = len(env.world.calls)
    added = QD.run_quarterly_statement_checks(env.ledger_dir, env.universe.members, as_of, policy, checks, collector, "r1", lambda: utc("2026-12-01T13:00:00Z"))
    assert len(added) == 1 and added[0]["status"] == "STATEMENT_ROW" and added[0]["value_usd"] == "203" and len(env.world.calls) - calls == 2
    ledger.read_blob(tmp_path / "evidence", added[0]["page_sha256"])
    assert [c for _, f in QD.compute(env.ledger_dir, env.universe.members, as_of, policy, QD.load_statement_checks(checks)) for c, _ in f.issues] == []
    again = QD.run_quarterly_statement_checks(env.ledger_dir, env.universe.members, as_of, policy, checks, collector, "r2", lambda: utc("2026-12-01T14:00:00Z"))
    assert again == [] and len(env.world.calls) - calls == 2                                  # the answer is on file: nothing is asked again
    manifest_data = build(env, tmp_path, "withchecks", as_of="2026-12-01T12:00:00Z")
    assert manifest_data["inputs"]["statement_checks_sha256"] == ""                           # (no statement path given to build: the fingerprint field is empty, not invented)


# ---------------------------------------------------------------------------------------------------------------
# the machine-readable list of unreliable inputs (cutover: M4/M5 must be able to exclude conflicted inputs by key)
# ---------------------------------------------------------------------------------------------------------------
def _qrow(**kw):
    base = {"cik": "0000000001", "ticker": "T1", "fiscal_year_end": "2025-12-31", "fiscal_year": "2025", "fiscal_quarter": "2", "metric": "revenue", "period_end": "2025-06-30",
            "value": "100", "code": "Q_REPORTED", "check": "", "flags": "", "currentness": "CURRENT"}
    base.update(kw)
    return base


def _trow(**kw):
    base = {"cik": "0000000001", "ticker": "T1", "fiscal_year_end": "2025-12-31", "fiscal_year": "2025", "fiscal_quarter": "2", "metric": "revenue", "period_end": "2025-06-30",
            "ttm_value": "400", "code": "TTM_FY_PLUS_YTD_DELTA", "check": "", "flags": "", "currentness": "CURRENT"}
    base.update(kw)
    return base


def test_the_reliability_list_names_every_conflicted_input_with_a_machine_readable_class():
    import quarterly_dataset as QD
    quarterly = [_qrow(),                                                                                                   # clean: not listed
                 _qrow(period_end="2025-09-30", check="INDEPENDENT_DISAGREE", flags="CHECK_DISAGREES:MIXED_FILINGS"),
                 _qrow(period_end="2025-12-31", check="INDEPENDENT_DISAGREE_AT_ORIGINAL_VINTAGE"),
                 _qrow(period_end="2026-03-31", value="", code="Q_CONFLICT", check="Q4_CHECK_INDEPENDENT_CONFLICT"),
                 _qrow(period_end="2026-06-30", flags="STATEMENT_DISAGREES"),
                 _qrow(metric="net_income", check="INDEPENDENT_AGREE")]
    ttm = [_trow(),                                                                                                         # clean
           _trow(period_end="2025-09-30", flags="INPUT_RESTATED;QUARTER_CHECK_ISSUE_IN_WINDOW"),
           _trow(period_end="2025-12-31", ttm_value="", code="TTM_CONFLICT"),
           _trow(period_end="2026-03-31", ttm_value="", code="TTM_NOT_AVAILABLE", flags="QUARTER_CHECK_ISSUE_IN_WINDOW")]  # nothing published: nothing to distrust
    got = [(r["table"], r["period_end"], r["reliability"], r["reason"], r["value"]) for r in QD.reliability_rows(quarterly, ttm)]
    assert got == [("quarterly", "2025-09-30", "VALUE_KEPT_CHECK_DISAGREES", "INDEPENDENT_DISAGREE", "100"),
                   ("quarterly", "2025-12-31", "VALUE_KEPT_CHECK_DISAGREES", "INDEPENDENT_DISAGREE_AT_ORIGINAL_VINTAGE", "100"),
                   ("quarterly", "2026-03-31", "VALUE_WITHHELD_CONFLICT", "Q4_CHECK_INDEPENDENT_CONFLICT", ""),
                   ("quarterly", "2026-06-30", "VALUE_KEPT_STATEMENT_DISAGREES", "STATEMENT_DISAGREES", "100"),
                   ("ttm", "2025-09-30", "VALUE_KEPT_WINDOW_CONFLICT", "QUARTER_CHECK_ISSUE_IN_WINDOW", "400"),
                   ("ttm", "2025-12-31", "VALUE_WITHHELD_CONFLICT", "TTM_CONFLICT", "")]
    assert set(QD.RELIABILITY_COLUMNS) == set(QD.reliability_rows(quarterly, ttm)[0])
    assert QD.reliability_rows([_qrow()], [_trow()]) == []
