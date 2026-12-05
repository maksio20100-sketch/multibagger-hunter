"""M3.2 / M3.3: discrete quarters, derived Q4, instants, debt recipes and TTM, with every refinement: compatible inputs, precision-aware conflicts, independent versus
equivalent checks, never estimating, never zero for missing, point-in-time guards."""

import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import annual_extract as AE  # noqa: E402
import m3_metrics as MM  # noqa: E402
import quarterly as QT  # noqa: E402
from m3_fixtures import Co, calendar_company, dt  # noqa: E402

NI = "NetIncomeLoss"
OCF = "NetCashProvidedByUsedInOperatingActivities"
CAPEX = "PaymentsToAcquirePropertyPlantAndEquipment"
EPS, SHARES = "EarningsPerShareDiluted", "WeightedAverageNumberOfDilutedSharesOutstanding"
M = 1_000_000.0


def company(years=(2023, 2024, 2025), **kw):
    co = calendar_company(years[0], years[-1], **kw)
    for y in co.years:  # annual facts so the calendar exists
        co.fy("Revenues", y, 1000 * M)
    for f in list(co.filings):  # every filing also carries one unrelated value in whole millions: its presentation scale (real filings carry dozens of values)
        co.fact("OtherAssetsNoncurrent", None, date.fromisoformat(f["report_date"]), 7 * M, f["accession_number"], f["form"])
    return co


def build(co, metrics=None):
    return QT.build_company_quarterly(co.view(), "T1", metrics)


def row(result, metric, year, slot, instant=False):
    shape = "INSTANT" if instant else "Q"
    found = [r for r in result.rows if r.metric == metric and r.pid and r.pid.fiscal_year_end == date(year, 12, 31) and r.pid.slot == slot and r.pid.shape == shape]
    assert len(found) == 1, (metric, year, slot, [r.code for r in found])
    return found[0]


def ttm(result, metric, year, slot):
    found = [r for r in result.ttm if r.metric == metric and r.pid and r.pid.fiscal_year_end == date(year, 12, 31) and r.pid.slot == slot]
    assert len(found) == 1, (metric, year, slot)
    return found[0]


def income_year(co, y, q=(10, 12, 15), fy=None, ytd=True):
    """reported discrete Q1-Q3 (3-month facts) and the cumulative H1, M9 and FY for net income, in millions"""
    for k, v in enumerate(q, start=1):
        co.q(NI, y, k, v * M)
    if ytd:
        co.ytd(NI, y, 2, (q[0] + q[1]) * M)
        co.ytd(NI, y, 3, sum(q) * M)
    co.fy(NI, y, (fy if fy is not None else sum(q) + 18) * M)


def cash_year(co, y, q1=5, h1=14, m9=30, fy=44, concept=OCF):
    co.ytd(concept, y, 1, q1 * M)
    co.ytd(concept, y, 2, h1 * M)
    co.ytd(concept, y, 3, m9 * M)
    co.fy(concept, y, fy * M)


# ---------------------------------------------------------------------------------------------------------------
# quarters
# ---------------------------------------------------------------------------------------------------------------
def test_reported_quarters_are_used_as_reported_and_q4_is_fy_minus_nine_months_with_an_independent_check():
    co = company()
    income_year(co, co.years[1], q=(10, 12, 15), fy=55)
    r = build(co)
    y = 2024
    assert [(row(r, "net_income", y, k).value, row(r, "net_income", y, k).code) for k in (1, 2, 3)] == [(10 * M, "Q_REPORTED"), (12 * M, "Q_REPORTED"), (15 * M, "Q_REPORTED")]
    q4 = row(r, "net_income", y, 4)
    assert (q4.value, q4.code, q4.source, q4.check) == (18 * M, "Q4_DERIVED", "DERIVED", "Q4_CHECK_INDEPENDENT_AGREE")      # Q1..Q3 reported: the sum check is independent
    assert [i["role"] for i in q4.inputs] == ["FY", "M9"] and all(i["accession"] and i["accepted_utc"] for i in q4.inputs)


def test_cash_flow_quarters_come_from_ytd_differences_and_the_q4_sum_check_is_not_called_independent():
    co = company()
    cash_year(co, co.years[1])
    r = build(co)
    got = [(row(r, "operating_cash_flow", 2024, k).value, row(r, "operating_cash_flow", 2024, k).code) for k in (1, 2, 3, 4)]
    assert got == [(5 * M, "Q_REPORTED"), (9 * M, "Q_FROM_YTD"), (16 * M, "Q_FROM_YTD"), (14 * M, "Q4_DERIVED")]
    q4 = row(r, "operating_cash_flow", 2024, 4)
    assert q4.check == "Q4_CHECK_NOT_INDEPENDENT"                                                                      # Q1+Q2+Q3 = M9 by algebra: never called verification
    assert row(r, "operating_cash_flow", 2024, 2).inputs[0]["role"] == "H1"


def test_a_reported_quarter_is_checked_against_the_ytd_difference_within_the_documents_precision():
    co = company()
    y = co.years[1]
    co.q(NI, y, 1, 10 * M); co.ytd(NI, y, 2, 22 * M); co.q(NI, y, 2, 12 * M)               # reported Q2 equals H1 - Q1
    assert row(build(co), "net_income", 2024, 2).check == "INDEPENDENT_AGREE"
    co2 = company()
    y = co2.years[1]
    for k, v in ((1, 10_400_000), (2, 15_300_000)):                                         # finer digits in both filings: they report to 100,000
        co2.q(NI, y, k, v)
    co2.ytd(NI, y, 2, 22_100_000)                                                           # derived Q2 = 11,700,000; reported 15,300,000: 3.6 million apart
    bad = row(build(co2), "net_income", 2024, 2)
    # the filing's own figure is primary evidence: KEPT, but the disagreement is reported (never blanked, never called verified)
    assert (bad.value, bad.code, bad.check) == (15_300_000, "Q_REPORTED", "INDEPENDENT_DISAGREE") and "CHECK_DISAGREES:MIXED_FILINGS" in bad.flags


def test_the_documents_own_scale_sets_the_tolerance_so_a_change_of_scale_between_filings_is_not_a_conflict():
    """NEOG-like: one 10-Q reports in thousands, the next in millions with one decimal (-3.3 million). The coarser document's precision is its own."""
    co = company()
    y = co.years[1]
    co.ytd(NI, y, 1, -7_000_000)
    co.ytd(NI, y, 2, -21_468_000)                                                           # H1 10-Q, in thousands
    co.fact(NI, y["q"][1] + timedelta(days=1), y["q"][2], -3_300_000, "10-Q-%s" % y["q"][2].isoformat(), "10-Q")   # Q3 10-Q: millions with one decimal
    co.ytd(NI, y, 3, -24_700_000)
    r = row(build(co), "net_income", 2024, 3)
    assert r.code == "Q_REPORTED" and r.check == "INDEPENDENT_AGREE"                          # |-3.3M - (-24.7M + 21.468M)| = 68,000 is within (100,000 + 100,000 + 1,000) / 2


def test_a_difference_below_the_rounding_of_the_inputs_is_not_a_disagreement():
    co = company()
    y = co.years[1]
    co.q(NI, y, 1, 10 * M); co.ytd(NI, y, 2, 22 * M); co.q(NI, y, 2, 13 * M)                 # derived 12M, reported 13M: one rounding unit apart
    r = row(build(co), "net_income", 2024, 2)
    assert r.code == "Q_REPORTED" and r.value == 13 * M and r.check == "INDEPENDENT_AGREE"


def test_the_reporting_quantum_is_the_documents_finest_scale_not_the_roundness_of_one_value():
    """10,000,000 looks accurate to 10^7 on its own, but its filing's other values are only multiples of 10^6, so the filing's quantum is 10^6."""
    co = company()
    y = co.years[1]
    co.q(NI, y, 3, 15 * M); co.ytd(NI, y, 3, 25 * M)                                          # both in the Q3 10-Q
    assert {f.q for k, f in QT.Builder(co.view(), "T1").table.items() if k[0] == NI} == {1_000_000.0}
    co.fact(NI, y["q"][1] + timedelta(days=1), y["q"][2], 15 * M, "10-Q-%s" % y["q"][2].isoformat(), "10-Q")
    co.fact("Revenues", y["start"], y["q"][2], 60_123_000, "10-Q-%s" % y["q"][2].isoformat(), "10-Q")   # a finer value in the same filing: its scale is thousands
    assert {f.q for k, f in QT.Builder(co.view(), "T1").table.items() if k[0] == NI and k[2].slot == 3} == {1_000.0}


def test_no_hidden_fall_back_a_missing_input_leaves_the_quarter_empty_with_a_reason():
    co = company()
    y = co.years[1]
    co.q(NI, y, 1, 10 * M)
    co.fy(NI, y, 50 * M)                                                                     # no H1, no M9, no discrete Q2/Q3
    r = build(co)
    assert [(row(r, "net_income", 2024, k).value, row(r, "net_income", 2024, k).code) for k in (2, 3, 4)] == [(None, "Q_MISSING"), (None, "Q_MISSING"), (None, "Q4_NOT_DERIVABLE")]


def test_derivations_need_the_same_accounting_concept_throughout():
    co = company()
    y = co.years[1]
    co.fy(CAPEX, y, 40 * M)                                                                  # FY under one tag ...
    co.ytd("PaymentsToAcquireProductiveAssets", y, 3, 30 * M)                                # ... nine months under another: different definition
    q4 = row(build(co), "capex", 2024, 4)
    assert (q4.value, q4.code) == (None, "CONCEPT_INCOMPATIBLE")


def test_a_metric_that_a_company_never_reports_is_not_reported_and_not_missing():
    r = build(company())
    assert {row(r, "gross_profit", 2024, k).code for k in (1, 2, 3, 4)} == {"NOT_REPORTED"}


def test_eps_and_weighted_shares_are_never_derived_but_a_reported_q4_is_kept():
    co = company()
    y = co.years[1]
    for concept, unit, vals in ((EPS, "USD/shares", (1.0, 1.1, 1.2, 4.6)), (SHARES, "shares", (100e6, 101e6, 102e6, 103e6))):
        co.q(concept, y, 1, vals[0], unit); co.q(concept, y, 2, vals[1], unit); co.q(concept, y, 3, vals[2], unit)
        co.ytd(concept, y, 3, vals[2] * 3, unit)
        co.fy(concept, y, vals[3], unit)                                                     # a fiscal-year figure; no Q4 fact
    r = build(co)
    assert row(r, "eps_diluted", 2024, 4).code == "Q4_NOT_REPORTED" and row(r, "eps_diluted", 2024, 4).value is None       # FY - M9 would be wrong
    assert row(r, "diluted_shares", 2024, 4).code == "Q4_NOT_REPORTED"
    assert row(r, "eps_diluted", 2024, 3).code == "Q_REPORTED" and row(r, "eps_diluted", 2024, 3).source == "REPORTED"
    co.q(EPS, y, 4, 1.4, "USD/shares")                                                       # now the 10-K reports Q4 directly (3 months inside the 10-K)
    q4 = row(build(co), "eps_diluted", 2024, 4)
    assert (q4.value, q4.code, q4.source) == (1.4, "Q_REPORTED", "REPORTED") and q4.inputs[0]["form"] == "10-K"


def test_the_q4_sum_check_is_independent_only_when_q1_q2_q3_are_all_reported_and_can_disagree():
    """Two derivations of the same Q4 from different filings disagree and there is no primary value: the quarter is empty and says why."""
    co = company()
    y = co.years[1]
    co.q(NI, y, 1, 10 * M); co.q(NI, y, 2, 12 * M); co.q(NI, y, 3, 15 * M)
    co.ytd(NI, y, 2, 22 * M); co.ytd(NI, y, 3, 40 * M)                                       # the reported quarters do NOT add up to the reported nine months
    co.fy(NI, y, 58 * M)
    q4 = row(build(co), "net_income", 2024, 4)
    assert (q4.value, q4.code, q4.check) == (None, "Q_CONFLICT", "Q4_CHECK_INDEPENDENT_CONFLICT")


def test_a_reported_q4_inside_the_10k_is_checked_against_fy_minus_nine_months():
    co = company()
    y = co.years[1]
    income_year(co, y, q=(10, 12, 15), fy=55)
    co.q(NI, y, 4, 18 * M)
    q4 = row(build(co), "net_income", 2024, 4)
    assert (q4.value, q4.code, q4.check, q4.source) == (18 * M, "Q_REPORTED", "INDEPENDENT_AGREE", "REPORTED")
    co2 = company()
    y2 = co2.years[1]
    income_year(co2, y2, q=(10, 12, 15), fy=55)
    co2.q(NI, y2, 4, 30 * M)
    d = row(build(co2), "net_income", 2024, 4)
    assert (d.value, d.code, d.check) == (30 * M, "Q_REPORTED", "INDEPENDENT_DISAGREE")        # the 10-K's own Q4 is kept; the disagreement with FY - M9 is reported


def test_inputs_of_different_restatement_vintages_are_never_combined_the_original_vintage_is_used_and_labelled():
    co = company()
    y = co.years[1]
    income_year(co, y, q=(10, 12, 15), fy=55)
    co._filing("10-K", y["end"], y["end"] + timedelta(days=400), accn="10-K-restated")             # a later filing restates FY2024 (55 -> 57)
    co.fact(NI, y["start"], y["end"], 57 * M, "10-K-restated", "10-K")
    co.fact("OtherAssetsNoncurrent", None, y["end"], 7 * M, "10-K-restated", "10-K")
    r = build(co)
    q4 = row(r, "net_income", 2024, 4)
    # FY is restated (two versions) while M9 comes from another filing: combining the restated FY with the unrestated nine months would mix accounting bases,
    # so BOTH are taken as first reported: 55 - 37 = 18, labelled, with the restatement flagged. (Never 57 - 37 = 20.)
    assert q4.value == 18 * M and "VINTAGE_ORIGINAL" in q4.flags and "INPUT_RESTATED" in q4.flags
    assert [i["accession"] for i in q4.inputs] == ["10-K-%s" % y["end"].isoformat(), "10-Q-%s" % y["q"][2].isoformat()]
    fy_row_inputs = {i["role"]: i["versions"] for i in q4.inputs}
    assert fy_row_inputs["FY"] == 2 and fy_row_inputs["M9"] == 1                                    # the trace still says the FY has been restated


def test_nothing_restated_means_the_current_vintage_and_no_vintage_flag():
    co = company()
    income_year(co, co.years[1], q=(10, 12, 15), fy=55)
    q4 = row(build(co), "net_income", 2024, 4)
    assert "VINTAGE_ORIGINAL" not in q4.flags and "INPUT_RESTATED" not in q4.flags


def test_sign_and_precision_flags_are_added_but_never_flip_or_hide_a_value():
    co = company()
    y = co.years[1]
    cash_year(co, y, concept=CAPEX, q1=5, h1=10, m9=14, fy=15)
    co.ytd(CAPEX, co.years[0], 1, -3 * M)                                                    # a negative payment: unusual
    r = build(co)
    assert "SIGN_UNEXPECTED" in row(r, "capex", 2023, 1).flags and row(r, "capex", 2023, 1).value == -3 * M
    assert row(r, "capex", 2024, 4).value == 1 * M and "BELOW_PRECISION" in row(r, "capex", 2024, 4).flags      # Q4 = 15 - 14 = 1 million, no larger than its inputs' rounding (kept, flagged)


def test_every_input_must_be_visible_at_the_as_of_moment_or_building_stops():
    co = company()
    income_year(co, co.years[1], q=(10, 12, 15), fy=55)
    co.as_of = datetime(2024, 11, 1, tzinfo=timezone.utc)                                    # BEFORE the FY2024 10-K was accepted
    view = co.view()
    with pytest.raises(AssertionError, match="after the as-of moment"):
        QT.build_company_quarterly(view, "T1")


# ---------------------------------------------------------------------------------------------------------------
# instants, debt
# ---------------------------------------------------------------------------------------------------------------
def inst(co, concept, y, slot, val):
    day = y["end"] if slot == 4 else y["q"][slot - 1]
    form, accn = ("10-K", f"10-K-{y['end'].isoformat()}") if slot == 4 else ("10-Q", f"10-Q-{day.isoformat()}")
    co.inst(concept, day, val, accn, form)


def test_balance_sheet_items_are_matched_by_exact_date_with_their_definition_class():
    co = company()
    y = co.years[1]
    inst(co, "Assets", y, 2, 500 * M)
    inst(co, "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents", y, 2, 60 * M)
    inst(co, "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest", y, 4, 200 * M)
    r = build(co)
    assert (row(r, "total_assets", 2024, 2, True).value, row(r, "total_assets", 2024, 2, True).code) == (500 * M, "REPORTED")
    cash = row(r, "cash", 2024, 2, True)
    assert (cash.value, cash.definition, cash.concept.startswith("CashCash")) == (60 * M, "INCLUDES_RESTRICTED", True)
    assert row(r, "equity", 2024, 4, True).definition == "INCLUDES_NCI" and row(r, "total_liabilities", 2024, 4, True).code == "NOT_REPORTED"
    assert row(r, "total_liabilities", 2024, 4, True).value is None                           # never computed as assets - equity


def test_the_balance_identity_is_checked_where_the_pieces_exist():
    co = company()
    y = co.years[1]
    inst(co, "Assets", y, 4, 500 * M); inst(co, "LiabilitiesAndStockholdersEquity", y, 4, 500 * M)
    inst(co, "Liabilities", y, 4, 300 * M); inst(co, "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest", y, 4, 200 * M)
    inst(co, "Assets", y, 2, 400 * M); inst(co, "LiabilitiesAndStockholdersEquity", y, 2, 430 * M)
    inst(co, "Assets", y, 1, 412_345_000); inst(co, "LiabilitiesAndStockholdersEquity", y, 1, 412_345_000)       # finer digits establish the reporting scale (thousands)
    checks = {(c["period_end"], c["check"]): c["status"] for c in build(co).checks}
    assert checks[("2024-12-31", "ASSETS_EQUAL_LIABILITIES_AND_EQUITY")] == "AGREE" and checks[("2024-12-31", "ASSETS_EQUAL_LIABILITIES_PLUS_EQUITY")] == "AGREE"
    assert checks[("2024-06-30", "ASSETS_EQUAL_LIABILITIES_AND_EQUITY")] == "CONFLICT"


def debt_row(co, slot=4):
    return row(build(co), "debt", 2024, slot, True)


def test_debt_uses_one_recipe_and_never_double_counts_short_term_borrowings():
    co = company()
    y = co.years[1]
    for concept, v in (("DebtCurrent", 30), ("LongTermDebtNoncurrent", 100), ("ShortTermBorrowings", 20), ("LongTermDebtCurrent", 10), ("LongTermDebt", 110)):
        inst(co, concept, y, 4, v * M)
    r = debt_row(co)
    assert (r.value, r.code) == (130 * M, "DEBT_R1")                                           # DebtCurrent (30) + noncurrent (100); short-term borrowings are INSIDE DebtCurrent
    assert [i["concept"] for i in r.inputs] == ["DebtCurrent", "LongTermDebtNoncurrent"]
    assert r.flags == []                                                                       # the other complete recipes (R2: 130, R3: 130) agree


def test_debt_recipes_two_and_three_and_the_disagreement_flag():
    co = company()
    y = co.years[1]
    for concept, v in (("LongTermDebtCurrent", 10), ("LongTermDebtNoncurrent", 100), ("ShortTermBorrowings", 20)):
        inst(co, concept, y, 4, v * M)
    r = debt_row(co)
    assert (r.value, r.code) == (130 * M, "DEBT_R2") and [i["concept"] for i in r.inputs] == ["LongTermDebtCurrent", "LongTermDebtNoncurrent", "ShortTermBorrowings"]
    inst(co, "LongTermDebt", y, 4, 400 * M)                                                   # a complete lower-priority recipe that differs a lot
    r2 = debt_row(co)
    assert r2.value == 130 * M and any(f.startswith("DEBT_RECIPES_DISAGREE:R2/R3") for f in r2.flags)           # information, not a correction
    only = company()
    inst(only, "LongTermDebt", only.years[1], 4, 90 * M)
    assert (debt_row(only).value, debt_row(only).code) == (90 * M, "DEBT_R3")


def test_a_company_with_no_debt_tags_is_not_reported_never_zero_and_partial_debt_is_empty():
    none = debt_row(company())
    assert (none.value, none.code) == (None, "DEBT_NOT_REPORTED")
    partial = company()
    inst(partial, "LongTermDebtNoncurrent", partial.years[1], 4, 100 * M)                      # only one piece
    r = debt_row(partial)
    assert (r.value, r.code) == (None, "DEBT_PARTIAL") and "PIECES:LongTermDebtNoncurrent" in r.flags


def test_an_explicit_tagged_zero_is_a_real_zero_and_finance_lease_debt_keeps_its_own_class():
    zero = company()
    inst(zero, "LongTermDebt", zero.years[1], 4, 0.0)
    assert (debt_row(zero).value, debt_row(zero).code) == (0.0, "DEBT_R3")
    fl = company()
    inst(fl, "LongTermDebtAndCapitalLeaseObligations", fl.years[1], 4, 70 * M)
    r = debt_row(fl)
    assert (r.value, r.code, r.definition) == (70 * M, "DEBT_R4", "INCLUDES_FINANCE_LEASES")


# ---------------------------------------------------------------------------------------------------------------
# TTM
# ---------------------------------------------------------------------------------------------------------------
def two_years(reported=True):
    co = company()
    p, y = co.years[1], co.years[2]
    if reported:
        income_year(co, p, q=(10, 12, 15), fy=55)           # FY2024: quarters 10, 12, 15, 18
        income_year(co, y, q=(11, 13, 16), fy=60)           # FY2025: 11, 13, 16, 20
        co.q(NI, p, 4, 18 * M); co.q(NI, y, 4, 20 * M)      # Q4 reported in each 10-K
    else:
        cash_year(co, p, concept=NI, q1=10, h1=22, m9=37, fy=55)
        cash_year(co, y, concept=NI, q1=11, h1=24, m9=40, fy=60)
    return co


def test_ttm_is_fy_plus_ytd_minus_prior_ytd_and_the_independent_check_needs_four_reported_quarters():
    r = build(two_years(reported=True))
    t = ttm(r, "net_income", 2025, 3)
    assert (t.value, t.code, t.check) == (55 * M + 40 * M - 37 * M, "TTM_FY_PLUS_YTD_DELTA", "TTM_CHECK_INDEPENDENT_AGREE")
    assert [i["role"] for i in t.inputs] == ["FY(prior)", "YTD(M9)", "YTD(M9, prior)"] and all(i["accepted_utc"] and i["first_seen"] for i in t.inputs)
    q4 = ttm(r, "net_income", 2025, 4)
    assert (q4.value, q4.code, q4.check) == (60 * M, "TTM_FY_REPORTED", "TTM_CHECK_INDEPENDENT_AGREE")


def test_when_quarters_come_from_ytd_figures_the_ttm_cross_check_is_the_same_arithmetic_and_says_so():
    r = build(two_years(reported=False))
    t = ttm(r, "net_income", 2025, 2)
    assert (t.value, t.check) == (55 * M + 24 * M - 22 * M, "TTM_CHECK_NOT_INDEPENDENT") and ttm(r, "net_income", 2025, 4).check == "TTM_CHECK_NOT_INDEPENDENT"


def test_ttm_conflict_when_four_reported_quarters_disagree_with_the_cumulative_figures():
    co = two_years(reported=True)
    co.q(NI, co.years[2], 2, 20 * M)                                                          # a reported Q2 2025 that contradicts H1 (24 - 11 = 13)
    r = build(co)
    assert row(r, "net_income", 2025, 2).code == "Q_REPORTED" and row(r, "net_income", 2025, 2).check == "INDEPENDENT_DISAGREE"      # kept, flagged
    t = ttm(r, "net_income", 2025, 2)
    assert (t.value, t.code) == (None, "TTM_CONFLICT") and "QUARTERS_DISAGREE_WITH_CUMULATIVE" in t.flags       # two independent routes to the TTM disagree: no number
    assert "QUARTER_CHECK_ISSUE_IN_WINDOW" in ttm(r, "net_income", 2025, 3).flags or ttm(r, "net_income", 2025, 3).code == "TTM_CONFLICT"


def test_regression_a_check_that_failed_at_the_original_vintage_flags_every_ttm_window_it_falls_in():
    """Codex MVP review (2026-12-04; 220 TTM rows of the seed as of 2026-12-01): a TTM from cumulative figures was flagged QUARTER_CHECK_ISSUE_IN_WINDOW only for the exact
    INDEPENDENT_DISAGREE, so the TTMs over a quarter whose independent check failed at the ORIGINAL vintage were neither flagged nor listed in unreliable_inputs.csv.
    The values themselves do not change."""
    co = company()
    p, y = co.years[1], co.years[2]
    income_year(co, p, q=(10, 12, 15), fy=55)                                                 # FY2024: Q1-Q3 reported, H1 22, M9 37, FY 55
    co.q(NI, p, 4, 30 * M)                                                                    # the 10-K's own Q4 (30) disagrees with FY - M9 (55 - 37 = 18)
    co._filing("10-K", p["end"], p["end"] + timedelta(days=400), accn="10-K-restated")         # FY2024 restated later (55 -> 57): the check runs at the original vintage
    co.fact(NI, p["start"], p["end"], 57 * M, "10-K-restated", "10-K")
    co.fact("OtherAssetsNoncurrent", None, p["end"], 7 * M, "10-K-restated", "10-K")
    co.q(NI, y, 1, 11 * M); co.ytd(NI, y, 2, 24 * M); co.q(NI, y, 3, 16 * M); co.ytd(NI, y, 3, 40 * M); co.fy(NI, y, 60 * M)    # FY2025: Q2 only as H1 - Q1
    r = build(co)
    q4 = row(r, "net_income", 2024, 4)
    assert (q4.value, q4.code, q4.check) == (30 * M, "Q_REPORTED", "INDEPENDENT_DISAGREE_AT_ORIGINAL_VINTAGE") and "CHECK_DISAGREES:MIXED_FILINGS" in q4.flags
    assert row(r, "net_income", 2025, 2).code == "Q_FROM_YTD"                                  # not four reported quarters: method A is not run, the TTMs keep their values
    for slot, value in ((2, 55 + 24 - 22), (3, 55 + 40 - 37)):                                 # windows 2024 Q3-Q4 + 2025 Q1-Q2 and 2024 Q4 + 2025 Q1-Q3 hold the failed check
        t = ttm(r, "net_income", 2025, slot)
        assert (t.value, t.code, t.check) == (value * M, "TTM_FY_PLUS_YTD_DELTA", "TTM_CHECK_NOT_INDEPENDENT") and "VINTAGE_ORIGINAL" in t.flags
        assert "QUARTER_CHECK_ISSUE_IN_WINDOW" in t.flags, (slot, t.flags)
    assert "QUARTER_CHECK_ISSUE_IN_WINDOW" not in ttm(r, "net_income", 2024, 3).flags           # a window without the failed quarter stays unflagged


def test_the_window_rule_covers_every_failed_independent_check_and_nothing_else():
    assert QT.window_conflict("Q_CONFLICT", "Q4_CHECK_INDEPENDENT_CONFLICT")
    assert QT.window_conflict("Q_REPORTED", "INDEPENDENT_DISAGREE") and QT.window_conflict("Q_REPORTED", "INDEPENDENT_DISAGREE_AT_ORIGINAL_VINTAGE")
    assert not any(QT.window_conflict(code, check) for code, check in (("Q_REPORTED", ""), ("Q_REPORTED", "INDEPENDENT_AGREE"), ("Q_REPORTED", "INDEPENDENT_AGREE_AT_ORIGINAL_VINTAGE"),
                                                                        ("Q4_DERIVED", "Q4_CHECK_NOT_INDEPENDENT"), ("Q_MISSING", "")))


def test_regression_ttm_agreement_is_claimed_only_for_the_value_and_quarters_actually_published():
    """Codex finding (2026-12-04), seen 610 times in the real seed (e.g. AZZ FY2021 restated for discontinued operations): the four quarters agreed with the ORIGINAL annual
    figure, the row published the RESTATED annual figure, and still said TTM_CHECK_INDEPENDENT_AGREE. The value stays the latest annual figure; the label no longer claims
    an agreement the published numbers do not show."""
    co = two_years(reported=True)                                                               # FY2025 quarters 11, 13, 16, 20 = 60 = FY
    y = co.years[2]
    co._filing("10-K", y["end"], y["end"] + timedelta(days=400), accn="10-K-restated")
    co.fact(NI, y["start"], y["end"], 90 * M, "10-K-restated", "10-K")                         # the annual figure is restated to 90; the quarters are not
    co.fact("OtherAssetsNoncurrent", None, y["end"], 7 * M, "10-K-restated", "10-K")
    t = ttm(build(co), "net_income", 2025, 4)
    assert t.value == 90 * M and t.code == "TTM_FY_REPORTED"
    assert t.check == "TTM_CHECK_NOT_INDEPENDENT" and "CHECK_AT_OTHER_VINTAGE" in t.flags
    plain = ttm(build(two_years(reported=True)), "net_income", 2025, 4)                         # nothing restated: the agreement is real and still claimed
    assert plain.check == "TTM_CHECK_INDEPENDENT_AGREE" and "CHECK_AT_OTHER_VINTAGE" not in plain.flags


def test_ttm_needs_the_same_concept_and_names_what_is_missing():
    co = company()
    p, y = co.years[1], co.years[2]
    co.fy(CAPEX, p, 40 * M); co.ytd("PaymentsToAcquireProductiveAssets", y, 3, 30 * M); co.ytd("PaymentsToAcquireProductiveAssets", p, 3, 28 * M)
    t = ttm(build(co), "capex", 2025, 3)
    assert t.value is None and t.code == "CONCEPT_INCOMPATIBLE"
    gap = company()
    gap.fy(NI, gap.years[1], 55 * M); gap.ytd(NI, gap.years[2], 3, 40 * M)                    # prior-year YTD missing
    g = ttm(build(gap), "net_income", 2025, 3)
    assert g.value is None and g.code == "TTM_NOT_AVAILABLE" and any("MISSING" in f for f in g.flags)


def test_ttm_is_empty_across_a_calendar_break_and_for_non_additive_metrics():
    from m3_fixtures import standard_year
    old, new, newer = standard_year(2023, 6), standard_year(2024, 12), standard_year(2025, 12)
    co = Co([old, new, newer])
    for y in co.years:
        co.fy("Revenues", y, 1.0)
    for y, fy, ytd3 in ((new, 55, 37), (newer, 60, 40)):
        co.fy(NI, y, fy * M); co.ytd(NI, y, 3, ytd3 * M)
    r = build(co)
    assert ttm(r, "net_income", 2024, 3).code == "TTM_CALENDAR_BREAK" and ttm(r, "net_income", 2024, 3).value is None     # FY2024 follows a break: nothing spans it
    assert ttm(r, "net_income", 2025, 3).code == "TTM_FY_PLUS_YTD_DELTA" and ttm(r, "net_income", 2025, 3).value == 55 * M + 40 * M - 37 * M
    assert ttm(r, "eps_diluted", 2025, 3).code == "NOT_ADDITIVE" and ttm(r, "diluted_shares", 2025, 4).code == "NOT_ADDITIVE"


def test_a_restatement_accepted_after_the_as_of_moment_cannot_reach_an_earlier_ttm():
    """The view for an earlier as-of moment contains only versions visible then; the builder asserts it. A view that wrongly carried a later version is refused."""
    co = two_years(reported=False)
    restated = co.fact(NI, co.years[1]["start"], co.years[1]["end"], 999 * M, "10-K-restated", "10-K", accepted=dt(date(2027, 1, 1)))
    co._filing("10-K", co.years[1]["end"], date(2027, 1, 1), accn="10-K-restated")
    co.as_of = datetime(2026, 6, 1, tzinfo=timezone.utc)                                    # after the FY2025 10-K (March 2026), before the restating 10-K (January 2027)
    with pytest.raises(AssertionError):
        build(co)
    co.facts.remove(restated)
    assert ttm(build(co), "net_income", 2025, 3).value == 58 * M


def test_metrics_outside_the_ledgers_scope_are_labelled_so_not_called_unreported():
    r = build(company(), {"gross_profit": False, "net_income": False, "operating_income": True})
    assert {x.code for x in r.rows if x.metric == "gross_profit"} == {"OUT_OF_LEDGER_SCOPE"}
    assert all(x.metric != "net_income" or x.code == "OUT_OF_LEDGER_SCOPE" for x in r.rows)
    assert not any(x.metric == "gross_profit" for x in r.ttm)


def test_net_income_attributable_to_the_parent_is_never_replaced_by_profit_loss():
    co = company()
    y = co.years[1]
    co.q("ProfitLoss", y, 1, 99 * M)
    r = build(co)
    assert row(r, "net_income", 2024, 1).code in ("NOT_REPORTED", "Q_MISSING") and row(r, "net_income_incl_nci", 2024, 1).value == 99 * M


def test_cover_page_shares_are_kept_with_their_cover_date():
    co = company()
    co.fact("EntityCommonStockSharesOutstanding", None, date(2025, 2, 20), 123_000_000, "10-K-2024-12-31", "10-K", "shares")
    r = build(co)
    cover = [x for x in r.rows if x.metric == "shares_outstanding_cover"]
    assert len(cover) == 1 and cover[0].value == 123_000_000 and cover[0].period_end == date(2025, 2, 20) and cover[0].code == "REPORTED_AT_COVER_DATE"


def test_quarters_of_an_open_year_that_are_not_filed_yet_are_not_reported_as_missing():
    co = company((2023, 2024, 2025), open_slots=2)                                                     # FY2026 is open: Q1 and Q2 10-Qs exist
    y = co.open_year
    co.ytd(NI, y, 1, 4 * M); co.ytd(NI, y, 2, 9 * M)
    r = build(co)
    slots = sorted(x.pid.slot for x in r.rows if x.metric == "net_income" and x.pid.fiscal_year_end == y["end"] and x.pid.shape == "Q")
    assert slots == [1, 2]                                                                     # no Q3 or Q4 row for a year that has not got there
    assert not any(t.pid.fiscal_year_end == y["end"] and t.pid.slot == 4 for t in r.ttm)       # and no fiscal-year TTM before the 10-K exists
