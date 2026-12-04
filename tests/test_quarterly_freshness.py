"""M3.5 freshness (FP-2): overdue filings from the company's own calendar, kept apart from ingestion lags and missing metrics; nothing stale is ever called current."""

import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import fiscal_calendar as FC  # noqa: E402
import quarterly as QT  # noqa: E402
import quarterly_freshness as QF  # noqa: E402
from m3_fixtures import Co, calendar_company  # noqa: E402

POLICY = QF.QuarterlyFreshnessPolicy()


def utc(y, m, d):
    return datetime(y, m, d, 12, 0, tzinfo=timezone.utc)


def healthy(open_slots=2):
    co = calendar_company(2022, 2025, open_slots=open_slots)
    for y in co.years + ([co.open_year] if co.open_year else []):
        for k in range(1, 4):
            if y is co.open_year and k > open_slots:
                continue
            co.q("Revenues", y, k, 100.0 * k)
        if y is not co.open_year:
            co.fy("Revenues", y, 1000.0)
    return co


def assess(co, as_of, public_float=None, policy=POLICY, drop_facts_of=None):
    co.as_of = as_of
    if drop_facts_of:
        co.facts = [f for f in co.facts if f.accn != drop_facts_of]
    view = co.view()
    result = QT.build_company_quarterly(view, "T1")
    return QF.assess_company(view, "T1", result.calendar, policy, {f.accn for f in view.facts}, result.revenue_status, public_float)


def codes(freshness):
    return sorted(c for c, _ in freshness.issues)


def test_a_company_that_filed_on_time_and_is_settled_is_current():
    f = assess(healthy(), utc(2026, 8, 20))                         # the Q2 2026 10-Q was accepted on 2026-08-04; the Q3 report is not due until after 2026-09-30
    assert f.status == QF.CURRENT and f.issues == [] and f.current


def test_an_overdue_filing_is_detected_from_the_companys_own_calendar_and_nt_notices_extend_the_deadline():
    co = healthy(open_slots=2)                                     # last periodic: the Q2 2026 10-Q (period 2026-06-30, accepted 2026-08-04); next: Q3 ending 2026-09-30
    assert codes(assess(co, utc(2026, 11, 17))) == []              # 2026-09-30 + 45 + 3 slack = 2026-11-17: still within
    f = assess(co, utc(2026, 11, 20))
    assert codes(f) == ["FILING_OVERDUE"] and f.status == QF.OVERDUE and f.expected_next_period_end == date(2026, 9, 30) and f.statutory_outer_deadline == date(2026, 11, 17)
    co2 = healthy(open_slots=2)
    co2._filing("NT 10-Q", date(2026, 9, 30), date(2026, 11, 10), accn="NT-1")                  # a late-filing notice: five more days
    assert codes(assess(co2, utc(2026, 11, 22))) == [] and codes(assess(co2, utc(2026, 11, 25))) == ["FILING_OVERDUE"]


def test_after_the_third_quarter_the_next_expected_report_is_the_annual_report_with_its_longer_deadline():
    co = calendar_company(2022, 2025, open_slots=0)
    co.filings = [f for f in co.filings if f["accession_number"] != "10-K-2025-12-31"]      # the FY2025 10-K has not been filed: the latest periodic report is the Q3 2025 10-Q
    for y in co.years:
        for k in (1, 2, 3):
            co.q("Revenues", y, k, 100.0)
        if y["end"].year < 2025:
            co.fy("Revenues", y, 1000.0)
    co.facts = [f for f in co.facts if f.accn != "10-K-2025-12-31"]
    f = assess(co, utc(2026, 3, 20))                                # FYE 2025-12-31 + 90 + 3 slack = 2026-04-03
    assert "FILING_OVERDUE" not in codes(f) and f.expected_next_period_end == date(2025, 12, 31) and f.statutory_outer_deadline == date(2026, 4, 3)
    assert "FILING_OVERDUE" in codes(assess(co, utc(2026, 4, 10)))


def test_an_open_year_ends_where_the_company_year_ends_have_kept_falling():
    from fiscal_calendar import FiscalYear, expected_year_end
    leap = [FiscalYear(date(2023, 1, 1), date(2023, 12, 31), True), FiscalYear(date(2024, 1, 1), date(2024, 12, 31), True)]
    assert expected_year_end(leap) == date(2025, 12, 31)                                     # same date, leap years included
    weeks = [FiscalYear(date(2023, 1, 1), date(2023, 12, 30), True), FiscalYear(date(2023, 12, 31), date(2024, 12, 28), True)]
    assert expected_year_end(weeks) == date(2025, 12, 27)                                    # 52 weeks later for a Saturday calendar


def test_a_deregistration_notice_after_the_last_filing_is_flagged_and_is_not_called_overdue():
    co = healthy(open_slots=2)
    co._filing("25-NSE", date(2026, 9, 1), date(2026, 9, 1), accn="N-1")
    f = assess(co, utc(2027, 2, 1))
    assert codes(f) == ["COMPANY_DEREGISTERED"] and f.status == QF.DEREGISTERED
    co2 = healthy(open_slots=2)
    co2._filing("25-NSE", date(2026, 3, 1), date(2026, 3, 1), accn="N-0")                        # a notice BEFORE the latest 10-Q (a transfer, say): not a deregistration
    assert "COMPANY_DEREGISTERED" not in codes(assess(co2, utc(2026, 9, 1)))


def test_the_150_day_backstop_flags_a_company_whose_filings_simply_stopped():
    co = healthy(open_slots=2)
    f = assess(co, utc(2026, 8, 4) + timedelta(days=151), policy=QF.QuarterlyFreshnessPolicy(max_filing_gap_days=150))
    assert "STALE_FILINGS" in codes(f)
    assert "STALE_FILINGS" not in codes(assess(co, utc(2026, 8, 4) + timedelta(days=100)))


def test_facts_missing_for_a_filing_are_an_ingestion_problem_not_an_overdue_company_and_not_a_missing_metric():
    co = healthy(open_slots=2)
    accn = "10-Q-2026-06-30"
    soon = assess(co, utc(2026, 8, 4) + timedelta(days=10), drop_facts_of=accn)                 # inside the 14-day grace: nothing yet
    assert "INGESTION_FACTS_MISSING" not in codes(soon)
    later = assess(healthy(open_slots=2), utc(2026, 8, 4) + timedelta(days=30), drop_facts_of=accn)
    assert codes(later) == ["INGESTION_FACTS_MISSING"] and later.status == QF.LAGGING and "FILING_OVERDUE" not in codes(later)


def test_facts_present_but_no_revenue_is_a_missing_metric_not_an_ingestion_problem():
    co = healthy(open_slots=2)
    co.facts = [f for f in co.facts if not (f.accn == "10-Q-2026-06-30" and f.concept == "Revenues")]
    co.fact("OperatingIncomeLoss", date(2026, 4, 1), date(2026, 6, 30), 5.0, "10-Q-2026-06-30", "10-Q")      # the filing IS in the facts, but without revenue
    f = assess(co, utc(2026, 8, 4) + timedelta(days=30))
    assert codes(f) == ["QUARTER_REVENUE_MISSING"] and "INGESTION_FACTS_MISSING" not in codes(f)


def test_conflicting_revenue_concepts_are_an_ambiguity_and_a_rule_pick_on_the_newest_filing_is_unverified():
    co = healthy(open_slots=2)
    co.fact("RevenueFromContractWithCustomerExcludingAssessedTax", date(2026, 4, 1), date(2026, 6, 30), 150.0, "10-Q-2026-06-30", "10-Q")     # vs Revenues 200: Revenues is larger
    f = assess(co, utc(2026, 8, 4) + timedelta(days=30))
    assert codes(f) == ["QUARTER_REVENUE_UNVERIFIED"]
    co2 = healthy(open_slots=2)
    co2.fact("SalesRevenueNet", date(2026, 4, 1), date(2026, 6, 30), 300.0, "10-Q-2026-06-30", "10-Q")      # a total concept that disagrees and is larger than Revenues' priority sibling
    co2.fact("RevenueFromContractWithCustomerExcludingAssessedTax", date(2026, 4, 1), date(2026, 6, 30), 100.0, "10-Q-2026-06-30", "10-Q")
    assert "QUARTER_REVENUE_AMBIGUOUS" in codes(assess(co2, utc(2026, 8, 4) + timedelta(days=30)))


def test_the_filer_category_deadline_is_information_only():
    co = healthy(open_slots=2)
    f = assess(co, utc(2026, 11, 13), public_float=2e9)             # past 40 + 3 days after 2026-09-30 for a large accelerated filer, within the 45-day outer bound
    assert f.status == QF.CURRENT and f.issues == [] and [c for c, _ in f.info] == ["LATE_FOR_CATEGORY"]
    assert assess(healthy(open_slots=2), utc(2026, 11, 13), public_float=10e6).info == []


def test_an_unknown_calendar_uses_the_lenient_schedule_and_never_a_stricter_one():
    co = calendar_company(2022, 2025, open_slots=0)                 # no annual facts: the calendar is unknown
    co.as_of = utc(2026, 3, 1)
    view = co.view()
    f = QF.assess_company(view, "T1", FC.build_calendar(view), POLICY, {x.accn for x in view.facts}, {})
    assert f.statutory_outer_deadline is not None and (f.statutory_outer_deadline - f.expected_next_period_end).days == 90 + 3


def test_nothing_with_an_issue_is_ever_current():
    co = healthy(open_slots=2)
    for as_of in (utc(2026, 11, 20), utc(2027, 2, 1), utc(2026, 8, 4) + timedelta(days=200)):
        f = assess(co, as_of)
        assert (f.status == QF.CURRENT) == (f.issues == []) and f.current == (f.status == QF.CURRENT)


def test_the_policy_loads_from_a_config_file_and_unknown_keys_are_ignored(tmp_path):
    p = tmp_path / "fp2.json"
    p.write_text('{"policy_id": "FP-2", "max_filing_gap_days": 120, "required_metrics": ["revenue"], "note": "x"}')
    policy = QF.QuarterlyFreshnessPolicy.load(p)
    assert policy.max_filing_gap_days == 120 and policy.lag_grace_days == 14 and policy.required_metrics == ("revenue",)


def test_regression_a_recent_quarter_the_calendar_cannot_place_is_blocking_not_silently_skipped():
    """Codex finding (2026-12-04): a second 10-Q one day after the first competes for the Q2 slot, the calendar drops the slot, and freshness skipped both filings
    (no revenue status for their dates) and still said CURRENT, while the quarter vanished from the dataset. Now it fails closed."""
    co = healthy(open_slots=2)
    co._filing("10-Q", date(2026, 7, 1), date(2026, 8, 5), accn="10-Q-dup")
    co.fact("OperatingIncomeLoss", date(2026, 4, 2), date(2026, 7, 1), 5.0, "10-Q-dup", "10-Q")
    f = assess(co, utc(2026, 8, 4) + timedelta(days=30))
    assert f.status != QF.CURRENT and "QUARTER_PERIOD_UNRESOLVED" in codes(f)
    assert "QUARTER_PERIOD_UNRESOLVED" in QF.BLOCKING and any("two report dates compete" in d for _, d in f.issues)


def test_an_old_quarter_the_calendar_cannot_place_is_information_only():
    co = healthy(open_slots=2)
    co._filing("10-Q", date(2026, 7, 1), date(2026, 8, 5), accn="10-Q-dup")
    co.fact("OperatingIncomeLoss", date(2026, 4, 2), date(2026, 7, 1), 5.0, "10-Q-dup", "10-Q")
    f = assess(co, utc(2026, 8, 4) + timedelta(days=400))
    assert "QUARTER_PERIOD_UNRESOLVED" not in codes(f) and any(c == "OLDER_REVENUE_GAP" and "not on the fiscal calendar" in d for c, d in f.info)


def test_a_report_date_a_few_days_off_the_calendar_end_still_finds_its_period():
    co = healthy(open_slots=2)
    f = next(x for x in co.filings if x["accession_number"] == "10-Q-2026-06-30")
    f["report_date"] = "2026-07-02"                                    # a 52/53-week style date two days after the period end the facts carry
    assert assess(co, utc(2026, 8, 4) + timedelta(days=30)).status == QF.CURRENT


def test_regression_a_recent_filing_without_a_usable_report_date_is_blocking_not_skipped():
    """Codex cycle 1 (2026-12-04): a blank or malformed report date skipped the unresolved-period rule and the company stayed CURRENT."""
    for bad_date in ("", "2026-13-45"):
        co = healthy(open_slots=2)
        co._filing("10-Q", date(2026, 9, 30), date(2026, 11, 4), accn="10-Q-nodate")
        next(f for f in co.filings if f["accession_number"] == "10-Q-nodate")["report_date"] = bad_date
        co.fact("OperatingIncomeLoss", date(2026, 7, 1), date(2026, 9, 30), 5.0, "10-Q-nodate", "10-Q")
        f = assess(co, utc(2026, 11, 4) + timedelta(days=20))
        assert f.status != QF.CURRENT and "QUARTER_PERIOD_UNRESOLVED" in codes(f), bad_date


def test_regression_an_amendment_a_day_off_its_original_does_not_erase_the_quarter():
    """Codex cycle 3: the calendar anchored slots on 10-Q/A report dates too, so an amendment one day off its original made the slot ambiguous and blocked a
    company whose revenue was fine. Two competing ORIGINALS still block (test above)."""
    co = healthy(open_slots=2)
    co._filing("10-Q/A", date(2026, 7, 1), date(2026, 8, 20), accn="10-Q-A")
    co.fact("Revenues", date(2026, 4, 1), date(2026, 6, 30), 200.0, "10-Q-A", "10-Q/A")
    f = assess(co, utc(2026, 8, 4) + timedelta(days=30))
    assert f.status == QF.CURRENT and "QUARTER_PERIOD_UNRESOLVED" not in codes(f), f.issues
