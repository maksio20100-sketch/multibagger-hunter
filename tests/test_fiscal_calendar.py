"""M3.1: the fiscal calendar is built from the company's own filings and a duration window alone never establishes a period's identity."""

import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import fiscal_calendar as FC  # noqa: E402
from m3_fixtures import Co, calendar_company, month_end, standard_year  # noqa: E402


def with_annual_facts(co: Co, concept="Revenues"):
    for y in co.years:
        co.fy(concept, y, 100.0)
    return co


def cal(co):
    return FC.build_calendar(co.view())


def test_a_calendar_year_company_gets_its_years_and_quarter_slots_from_its_own_filings():
    co = with_annual_facts(calendar_company(2022, 2025, open_slots=2))
    c = cal(co)
    assert [y.end for y in c.years] == [date(2022, 12, 31), date(2023, 12, 31), date(2024, 12, 31), date(2025, 12, 31), date(2026, 12, 31)]
    assert [y.closed for y in c.years] == [True, True, True, True, False]
    assert c.years[1].quarter_ends == {1: date(2023, 3, 31), 2: date(2023, 6, 30), 3: date(2023, 9, 30)}
    assert c.years[-1].quarter_ends == {1: date(2026, 3, 31), 2: date(2026, 6, 30)} and c.years[-1].label_year == 2026 and c.flags == []


@pytest.mark.parametrize("start,end,expected", [
    (date(2024, 1, 1), date(2024, 3, 31), ("Q", 1)), (date(2024, 4, 1), date(2024, 6, 30), ("Q", 2)), (date(2024, 7, 1), date(2024, 9, 30), ("Q", 3)),
    (date(2024, 10, 1), date(2024, 12, 31), ("Q", 4)), (date(2024, 1, 1), date(2024, 6, 30), ("H1", 2)), (date(2024, 1, 1), date(2024, 9, 30), ("M9", 3)),
    (date(2024, 1, 1), date(2024, 12, 31), ("FY", 4))])
def test_every_shape_is_identified_by_matching_the_calendar(start, end, expected):
    c = cal(with_annual_facts(calendar_company(2022, 2025)))
    pid = c.classify(start, end)
    assert (pid.shape, pid.slot) == expected and pid.fiscal_year_end == date(2024, 12, 31)


def test_an_instant_matches_only_a_calendar_end_exactly():
    c = cal(with_annual_facts(calendar_company(2022, 2025)))
    assert c.classify(None, date(2024, 6, 30)).shape == "INSTANT" and c.classify(None, date(2024, 6, 30)).slot == 2
    assert c.classify(None, date(2024, 6, 29)) is None and c.classify(None, date(2024, 7, 1)) is None


@pytest.mark.parametrize("start,end,why", [
    (date(2024, 5, 16), date(2024, 8, 14), "a 91-day fact whose end is not on the calendar: a window alone cannot make it a quarter"),
    (date(2024, 3, 4), date(2024, 6, 30), "ends on a calendar end but starts mid-quarter (118 days): wrong length AND not aligned"),
    (date(2024, 6, 3), date(2024, 6, 30), "ends on a calendar end but is only 27 days long"),
    (date(2024, 2, 1), date(2024, 6, 30), "ends on a calendar end, starts neither at the year start nor after the previous quarter"),
    (date(2024, 1, 1), date(2024, 3, 15), "starts at the year start but ends 16 days before the quarter end"),
    (date(2024, 4, 1), date(2024, 9, 30), "a six-month fact that does not start at the year start (not the H1 shape, not a quarter)")])
def test_a_window_alone_never_establishes_identity(start, end, why):
    assert cal(with_annual_facts(calendar_company(2022, 2025))).classify(start, end) is None, why


def test_a_fact_on_the_calendar_with_an_implausible_length_is_rejected():
    c = cal(with_annual_facts(calendar_company(2022, 2025)))
    assert c.classify(date(2024, 1, 1), date(2024, 9, 30)).shape == "M9"
    assert c.classify(date(2024, 3, 1), date(2024, 9, 30)) is None                      # starts near neither the year start nor Q2's end
    assert c.classify(date(2024, 1, 1), date(2024, 12, 31)).shape == "FY"
    assert c.classify(date(2024, 6, 1), date(2024, 12, 31)) is None


def test_a_52_53_week_company_with_saturday_year_ends_is_still_identified_by_its_filings():
    years = [{"start": date(2022, 1, 2), "q": [date(2022, 4, 2), date(2022, 7, 2), date(2022, 10, 1)], "end": date(2022, 12, 31)},
             {"start": date(2023, 1, 1), "q": [date(2023, 4, 1), date(2023, 7, 1), date(2023, 9, 30)], "end": date(2023, 12, 30)},
             {"start": date(2023, 12, 31), "q": [date(2024, 3, 30), date(2024, 6, 29), date(2024, 9, 28)], "end": date(2024, 12, 28)},
             {"start": date(2024, 12, 29), "q": [date(2025, 3, 29), date(2025, 6, 28), date(2025, 9, 27)], "end": date(2026, 1, 3)}]          # a 53-week year
    co = Co(years)
    for y in years:
        co.fy("Revenues", y, 1.0)
    c = cal(co)
    assert [y.quarter_ends[1] for y in c.years] == [date(2022, 4, 2), date(2023, 4, 1), date(2024, 3, 30), date(2025, 3, 29)] and c.flags == []
    assert c.classify(date(2025, 6, 29), date(2025, 9, 27)).slot == 3 and c.classify(date(2024, 12, 29), date(2026, 1, 3)).shape == "FY"     # 370 days: within 350-380


def test_a_january_year_end_retailer_is_labelled_by_its_year_end_and_keeps_its_own_quarter_months():
    years = [{"start": date(2023, 1, 29), "q": [date(2023, 4, 29), date(2023, 7, 29), date(2023, 10, 28)], "end": date(2024, 2, 3)},
             {"start": date(2024, 2, 4), "q": [date(2024, 5, 4), date(2024, 8, 3), date(2024, 11, 2)], "end": date(2025, 2, 1)}]
    co = Co(years)
    for y in years:
        co.fy("Revenues", y, 1.0)
    c = cal(co)
    assert [y.label_year for y in c.years] == [2024, 2025]
    assert c.classify(date(2024, 5, 5), date(2024, 8, 3)).slot == 2 and c.classify(date(2024, 2, 4), date(2025, 2, 1)).shape == "FY"


def test_a_changed_year_end_is_a_calendar_break_and_nothing_is_forced_across_it():
    old = standard_year(2023, 6)                                                              # year ending June 2023
    new = standard_year(2024, 12)                                                             # then a calendar year (the 6-month transition period is not an annual period)
    co = Co([old, new])
    co.fy("Revenues", old, 1.0)
    co.fy("Revenues", new, 1.0)
    c = cal(co)
    assert any(f.startswith("CALENDAR_BREAK") for f in c.flags) and "CALENDAR_BREAK" in c.years[1].flags and not c.contiguous(c.years[0], c.years[1])
    assert c.classify(date(2023, 7, 1), date(2023, 12, 31)) is None                            # the transition period fits no shape


def test_an_annual_fact_without_a_matching_10k_report_date_does_not_make_a_fiscal_year():
    co = calendar_company(2023, 2024)
    co.fact("Revenues", date(2022, 1, 1), date(2022, 12, 31), 5.0, "10-K-2023-12-31", "10-K")      # a comparative whose own 10-K is not in the filing list
    co.fy("Revenues", co.years[0], 1.0)
    co.fy("Revenues", co.years[1], 1.0)
    c = cal(co)
    assert [y.end for y in c.years] == [date(2023, 12, 31), date(2024, 12, 31)] and any(f.startswith("FY_UNCORROBORATED") for f in c.flags)


def test_two_10qs_in_one_slot_make_the_quarter_ambiguous_and_neither_is_used():
    co = with_annual_facts(calendar_company(2022, 2025))
    co._filing("10-Q", date(2024, 3, 29), date(2024, 5, 5), accn="10-Q-extra")                # a second report date inside slot 1
    c = cal(co)
    assert 1 not in c.years[2].quarter_ends and any("CALENDAR_AMBIGUOUS" in f for f in c.years[2].flags)
    assert c.classify(date(2024, 1, 1), date(2024, 3, 31)) is None


def test_a_company_with_no_annual_facts_has_an_unknown_calendar_and_no_identities():
    co = calendar_company(2022, 2025)
    c = cal(co)
    assert c.years == [] and "FISCAL_CALENDAR_UNKNOWN" in c.flags and c.classify(date(2024, 1, 1), date(2024, 3, 31)) is None


def test_the_sec_fiscal_labels_play_no_part():
    """Nothing in the calendar reads fy/fp: a view has no such fields at all, and the module does not mention them as inputs."""
    import inspect
    source = inspect.getsource(FC)
    assert "entry.get(\"fp\")" not in source and ".fp" not in source.replace("fp` labels", "")


def test_the_length_window_still_rejects_a_fact_whose_dates_fit_a_malformed_calendar():
    """Identity needs the calendar AND a plausible length. A hand-made calendar whose quarter ends are far from where a quarter would end shows the window doing its job."""
    year = FC.FiscalYear(date(2024, 1, 1), date(2024, 12, 31), True, {1: date(2024, 5, 10), 2: date(2024, 8, 18), 3: date(2024, 11, 20)})     # Q1 ends after 130 days
    c = FC.Calendar("0000000001", [year], [])
    assert c.classify(date(2024, 1, 1), date(2024, 5, 10)) is None                          # aligned with the calendar, but 130 days is not a quarter
    assert c.classify(date(2024, 1, 1), date(2024, 8, 18)) is None                          # 230 days is not a half-year (161-203)
    assert c.classify(date(2024, 1, 1), date(2024, 11, 20)) is None                         # 324 days is not nine months (245-294)
    ok = FC.Calendar("0000000001", [FC.FiscalYear(date(2024, 1, 1), date(2024, 12, 31), True, {1: date(2024, 3, 31), 2: date(2024, 6, 30), 3: date(2024, 9, 30)})], [])
    assert ok.classify(date(2024, 1, 1), date(2024, 3, 31)).shape == "Q" and ok.classify(date(2024, 1, 1), date(2024, 6, 30)).shape == "H1" and ok.classify(date(2024, 1, 1), date(2024, 9, 30)).shape == "M9"
