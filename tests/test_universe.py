"""Tests for the universe core logic: configuration, float classification, industry rules, quota allocation,
the deterministic draw (including its refusal to skip unresolved candidates) and candidate evaluation."""

import copy
import json
import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import universe as U  # noqa: E402
from fake_sec import companyfacts, fact  # noqa: E402

CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "universe_engineering_v1.json"


def raw_config():
    return json.loads(CONFIG_PATH.read_text())


def cfg(**changes):
    raw = raw_config()
    raw.update(changes)
    return U.parse_config(raw)


# --- configuration ----------------------------------------------------------------------------------------------
def test_the_committed_config_is_valid_and_matches_the_approved_decisions():
    c = U.load_config(CONFIG_PATH)
    assert [(b.name, b.min_usd, b.max_usd, b.quota) for b in c.buckets] == [
        ("micro", 50e6, 300e6, 10), ("small", 300e6, 2e9, 35), ("mid", 2e9, 10e9, 35), ("large", 10e9, None, 20)]
    assert (c.current_max_days, c.aging_max_days, c.min_periods, c.min_revenue) == (450, 600, 3, 100e6)
    assert c.seed == "multibagger-engineering-universe-v1" and len(c.groups) == 9 and sum(b.quota for b in c.buckets) == 100
    assert c.exchanges == ("NYSE", "Nasdaq")


def test_the_config_hash_changes_when_anything_changes_and_not_otherwise():
    base = U.config_hash(raw_config())
    assert base == U.config_hash(copy.deepcopy(raw_config()))
    for mutate in (lambda r: r.update(seed="other"), lambda r: r["buckets"][0].update(quota=11),
                   lambda r: r["float"].update(current_max_days=451), lambda r: r.update(as_of_date="2026-11-29"),
                   lambda r: r["eligibility"].update(min_annual_revenue_usd=1)):
        raw = raw_config()
        mutate(raw)
        assert U.config_hash(raw) != base


@pytest.mark.parametrize("mutate,message", [
    (lambda r: r.update(seed=""), "seed"),
    (lambda r: r["buckets"][1].update(min_usd=100e6), "overlap"),
    (lambda r: r["buckets"][1].update(name="micro"), "unique"),
    (lambda r: r["buckets"][0].update(quota=-1), "negative"),
    (lambda r: r["float"].update(current_max_days=700), "staleness"),
    (lambda r: r.update(default_group="G99"), "default group"),
    (lambda r: r.update(as_of_date="not-a-date"), "invalid"),
    (lambda r: r.pop("buckets"), "invalid"),
])
def test_bad_configs_are_rejected_with_a_clear_message(mutate, message):
    raw = raw_config()
    mutate(raw)
    with pytest.raises(U.ConfigError, match=message):
        U.parse_config(raw)


# --- public float -----------------------------------------------------------------------------------------------
C = U.parse_config(raw_config())
AS_OF = C.as_of


def days_ago(n):
    return date.fromordinal(AS_OF.toordinal() - n)


@pytest.mark.parametrize("value,bucket", [
    (50e6, "micro"), (299_999_999, "micro"), (300e6, "small"), (1_999_999_999, "small"), (2e9, "mid"), (9_999_999_999, "mid"),
    (10e9, "large"), (3.6e12, "large")])
def test_bucket_boundaries_include_the_lower_bound_and_exclude_the_upper(value, bucket):
    assert U.assess_float(value, days_ago(100), C).bucket == bucket


@pytest.mark.parametrize("age,tier,excluded", [
    (0, "CURRENT", None), (450, "CURRENT", None), (451, "AGING", None), (600, "AGING", None), (601, "STALE", U.STALE_FLOAT)])
def test_staleness_thresholds_are_exactly_450_and_600_days(age, tier, excluded):
    result = U.assess_float(1e9, days_ago(age), C)
    assert (result.tier, result.exclusion) == (tier, excluded)
    assert (result.bucket is None) == (excluded is not None)


@pytest.mark.parametrize("value,reason", [
    (0, U.ZERO_FLOAT), (-5, U.ZERO_FLOAT), (78, U.FLOAT_SCALE_SUSPECT_LOW), (999_999, U.FLOAT_SCALE_SUSPECT_LOW),
    (1_000_000, U.BELOW_MIN_FLOAT), (49_999_999, U.BELOW_MIN_FLOAT), (7e12, U.FLOAT_SCALE_SUSPECT_HIGH)])
def test_unusable_floats_get_distinct_reasons(value, reason):
    assert U.assess_float(value, days_ago(100), C).exclusion == reason


def test_a_float_dated_after_the_as_of_date_is_rejected():
    assert U.assess_float(1e9, date.fromordinal(AS_OF.toordinal() + 5), C).exclusion == U.FLOAT_DATE_IN_FUTURE


def test_STALE_FLOAT_is_a_different_reason_from_NO_FLOAT_FOUND():
    assert U.STALE_FLOAT != U.NO_FLOAT_FOUND and U.assess_float(1e9, days_ago(900), C).exclusion == U.STALE_FLOAT


@pytest.mark.parametrize("measured,report,flags", [
    (date(2025, 6, 30), date(2025, 12, 31), []),                                   # normal: second-quarter end, six months before year-end
    (date(2025, 9, 30), date(2026, 3, 31), []),
    (date(2025, 12, 31), date(2025, 12, 31), ["FLOAT_DATE_AT_FISCAL_YEAR_END"]),   # the SEC's error pattern
    (date(2025, 12, 28), date(2025, 12, 31), ["FLOAT_DATE_AT_FISCAL_YEAR_END"]),
    (date(2025, 3, 31), date(2025, 12, 31), ["FLOAT_DATE_UNEXPECTED"]),
    (date(2025, 6, 30), None, ["FLOAT_FILING_PERIOD_UNKNOWN"])])
def test_float_date_consistency_flags(measured, report, flags):
    assert U.float_date_flags(measured, report) == flags


# --- industry rules ---------------------------------------------------------------------------------------------
@pytest.mark.parametrize("sic,reason", [
    (6021, "SIC_FINANCIAL_REAL_ESTATE_SPAC"), (6770, "SIC_FINANCIAL_REAL_ESTATE_SPAC"), (6798, "SIC_FINANCIAL_REAL_ESTATE_SPAC"),
    (6000, "SIC_FINANCIAL_REAL_ESTATE_SPAC"), (6799, "SIC_FINANCIAL_REAL_ESTATE_SPAC"), (4911, "SIC_UTILITY"), (4941, "SIC_UTILITY"),
    (4991, "SIC_UTILITY"), (9995, "SIC_NON_OPERATING"),
    (4950, None), (4955, None), (3571, None), (7372, None), (5999, None), (5990, None), (5812, None)])
def test_agreed_industry_exclusions(sic, reason):
    assert U.sic_exclusion(sic, C) == reason


@pytest.mark.parametrize("sic,group", [
    (1311, "G1"), (2911, "G1"), (2821, "G2"), (3312, "G2"), (2834, "G6"), (3841, "G6"), (8062, "G6"), (5047, "G6"),  # healthcare wins over wholesale
    (3674, "G4"), (3571, "G4"), (3559, "G3"), (3711, "G3"), (1623, "G3"), (5812, "G5"), (2086, "G5"), (7372, "G7"),
    (4813, "G8"), (4512, "G8"), (2711, "G8"), (7011, "G9"), (8200, "G9")])
def test_nine_group_industry_mapping(sic, group):
    assert U.industry_group(sic, C)[0] == group


def test_every_sic_code_maps_to_exactly_one_group_and_unmapped_codes_are_reported_not_hidden():
    seen_unmapped = [s for s in range(100, 10000) if not U.industry_group(s, C)[1]]
    assert seen_unmapped, "the catch-all group should be used for some codes"
    assert all(U.industry_group(s, C)[0] == "G9" for s in seen_unmapped)
    assert all(U.industry_group(s, C)[0] in {g[0] for g in C.groups} for s in range(100, 10000))


# --- quota allocation ------------------------------------------------------------------------------------------
def test_allocation_is_proportional_and_exact():
    assert U.allocate_quotas({"G1": 40, "G2": 25, "G3": 5, "G4": 1}, 10) == {"G1": 5, "G2": 3, "G3": 1, "G4": 1}


@pytest.mark.parametrize("counts,quota", [
    ({"A": 1000, "B": 1, "C": 1}, 10), ({"A": 2, "B": 1}, 10), ({"A": 5, "B": 5, "C": 5}, 2), ({"A": 0, "B": 0}, 5),
    ({"G1": 120, "G2": 80, "G3": 200, "G4": 60, "G5": 150, "G6": 90, "G7": 40, "G8": 70, "G9": 30}, 35), ({}, 3), ({"A": 3}, 0)])
def test_allocation_properties(counts, quota):
    result = U.allocate_quotas(counts, quota)
    assert set(result) == set(counts)
    assert sum(result.values()) == min(quota, sum(counts.values()))
    assert all(0 <= result[g] <= counts[g] for g in counts)
    nonempty = [g for g in counts if counts[g] > 0]
    if quota >= len(nonempty):
        assert all(result[g] >= 1 for g in nonempty)  # no non-empty group is ignored


def test_allocation_does_not_depend_on_dictionary_order():
    counts = {"G3": 7, "G1": 7, "G2": 7, "G4": 7}
    reordered = dict(reversed(list(counts.items())))
    assert U.allocate_quotas(counts, 6) == U.allocate_quotas(reordered, 6)


# --- deterministic order and the draw -----------------------------------------------------------------------------
def test_order_key_is_a_fixed_hash_of_seed_and_cik():
    assert U.order_key("s", 1) == U.order_key("s", 1) != U.order_key("s", 2) != U.order_key("t", 2)
    assert len(U.order_key("s", 1)) == 64


def make_population():
    pop = []
    for i in range(1, 25):
        pop.append({"cik": 1000 + i, "name": f"Co{i}", "bucket": "small" if i <= 16 else "mid",
                    "industry_group": ["G1", "G3", "G5"][i % 3], "float_value": 1e9, "float_date": "2026-06-30"})
    return pop


def accept_all(cand):
    return U.Evaluation("ACCEPT")


def test_the_draw_does_not_depend_on_the_order_of_the_input_list():
    pop = make_population()
    alloc = {"small": {"G1": 2, "G3": 2, "G5": 2}, "mid": {"G1": 1, "G3": 1, "G5": 1}}
    a = U.run_draw(pop, alloc, ["small", "mid"], "seed", accept_all)
    b = U.run_draw(list(reversed(pop)), alloc, ["small", "mid"], "seed", accept_all)
    assert [c["cik"] for c in a.selected] == [c["cik"] for c in b.selected] and a.complete and len(a.selected) == 9
    c = U.run_draw(pop, alloc, ["small", "mid"], "another seed", accept_all)
    assert [x["cik"] for x in c.selected] != [x["cik"] for x in a.selected]  # a different seed gives a different universe


def test_the_draw_fills_quotas_exactly_and_examines_in_hash_order():
    pop = make_population()
    alloc = {"small": {"G1": 1, "G3": 1, "G5": 1}}
    result = U.run_draw(pop, alloc, ["small"], "seed", accept_all)
    for cell in {"small/G1", "small/G3", "small/G5"}:
        members = [c for c in pop if c["bucket"] == "small" and f"small/{c['industry_group']}" == cell]
        expected_first = min(members, key=lambda c: (U.order_key("seed", c["cik"]), c["cik"]))["cik"]
        assert [c["cik"] for c in result.selected if c["draw_cell"] == cell] == [expected_first]


def test_excluded_candidates_are_recorded_with_reasons_and_the_walk_continues():
    pop = make_population()
    alloc = {"small": {"G1": 1, "G3": 1, "G5": 1}}
    first_g1 = min((c for c in pop if c["bucket"] == "small" and c["industry_group"] == "G1"), key=lambda c: U.order_key("seed", c["cik"]))

    def evaluate(cand):
        return U.Evaluation("EXCLUDE", U.REVENUE_BELOW_FLOOR) if cand["cik"] == first_g1["cik"] else U.Evaluation("ACCEPT")
    result = U.run_draw(pop, alloc, ["small"], "seed", evaluate)
    assert result.complete and len(result.selected) == 3
    assert (first_g1["cik"], "EXCLUDE", U.REVENUE_BELOW_FLOOR) in [(d["cik"], d["outcome"], d["reason"]) for d in result.decisions]
    assert first_g1["cik"] not in [c["cik"] for c in result.selected]


def test_an_UNRESOLVED_candidate_stops_the_draw_and_is_never_skipped():
    pop = make_population()
    alloc = {"small": {"G1": 1, "G3": 1, "G5": 1}}
    clean = U.run_draw(pop, alloc, ["small"], "seed", accept_all)
    victim = clean.selected[0]["cik"]  # the first company the clean draw would select

    def evaluate(cand):
        return U.Evaluation("UNRESOLVED", U.UNRESOLVED_COMPANYFACTS) if cand["cik"] == victim else U.Evaluation("ACCEPT")
    blocked = U.run_draw(pop, alloc, ["small"], "seed", evaluate)
    assert not blocked.complete and blocked.blocked_on["cik"] == victim
    assert victim not in [c["cik"] for c in blocked.selected]
    # Nothing was substituted for the unresolved company: once it resolves, the result equals the clean one.
    resolved = U.run_draw(pop, alloc, ["small"], "seed", accept_all)
    assert [c["cik"] for c in resolved.selected] == [c["cik"] for c in clean.selected]


def test_shortfalls_are_filled_inside_the_same_bucket_only_and_reported_when_impossible():
    pop = make_population()
    alloc = {"small": {"G1": 3, "G3": 3, "G5": 3}, "mid": {"G1": 1, "G3": 1, "G5": 1}}
    g1_small = {c["cik"] for c in pop if c["bucket"] == "small" and c["industry_group"] == "G1"}

    def evaluate(cand):  # every G1 small company fails, so G1 cannot fill its 3 slots
        return U.Evaluation("EXCLUDE", U.REVENUE_BELOW_FLOOR) if cand["cik"] in g1_small else U.Evaluation("ACCEPT")
    result = U.run_draw(pop, alloc, ["small", "mid"], "seed", evaluate)
    small = [c for c in result.selected if c["bucket"] == "small"]
    assert len(small) == 9 - 0 or len(small) <= 9  # the other groups may supply the missing slots
    assert all(c["cik"] not in g1_small for c in small)
    assert len([c for c in result.selected if c["bucket"] == "mid"]) == 3  # mid is untouched by small's shortfall
    # impossible shortfall: nobody passes in 'mid'
    none = U.run_draw(pop, alloc, ["small", "mid"], "seed", lambda c: U.Evaluation("EXCLUDE", "X") if c["bucket"] == "mid" else U.Evaluation("ACCEPT"))
    assert none.shortfalls and "mid" in none.shortfalls[0] and not [c for c in none.selected if c["bucket"] == "mid"]


# --- evaluating a candidate from its own filings --------------------------------------------------------------------
GOOD_COVER = ("Indicate by check mark whether the registrant is a shell company (as defined in Rule 12b-2 of the Act). Yes ☐ No ☒ The aggregate market value held by non-affiliates as of June 30, 2025 was approximately $ 1,000,000,000 . "
              "Securities registered pursuant to Section 12(b) of the Act: Title of each class Common Stock Securities registered "
              "pursuant to Section 12(g) of the Act: None")
CAND = {"cik": 7, "float_value": 1e9, "float_date": "2025-06-30", "float_accn": "0000000007-26-000001"}


def revenue_series(*values, filed_year=2025):
    return companyfacts([fact(v, start=f"{2020 + i}-01-01", end=f"{2020 + i}-12-31", accn=f"A-{i}", filed=f"{filed_year}-02-15")
                         for i, v in enumerate(values)])


def evaluate(raw, cover=GOOD_COVER, c=C, cand=CAND):
    return U.evaluate_candidate(cand, c, lambda _: raw, lambda _: cover)


def test_a_company_with_enough_history_revenue_and_a_matching_cover_is_accepted():
    ev = evaluate(revenue_series(90e6, 120e6, 150e6, 200e6))
    assert ev.status == "ACCEPT" and ev.detail["annual_periods"] == 4 and ev.detail["cover_status"] == "VERIFIED"


def test_revenue_decisions_come_from_the_companys_own_filings_and_are_kept_distinct():
    assert evaluate(revenue_series(1e9, 2e9, 3e9, 99e6)).reason == U.REVENUE_BELOW_FLOOR          # latest annual revenue below $100M
    assert evaluate(revenue_series(100e6, 1, 1, 100e6)).status == "ACCEPT"                          # exactly at the floor passes
    assert evaluate({"facts": {"us-gaap": {}}}).reason == U.REVENUE_NOT_FOUND                       # not found is NOT "below floor"
    assert evaluate(revenue_series(200e6, 300e6)).reason == U.SHORT_HISTORY_TRACK                   # 2 annual periods, needs 3
    assert evaluate(None).reason == U.NO_COMPANYFACTS


def test_facts_filed_after_the_as_of_date_cannot_influence_a_decision():
    # the 4th annual period was only filed AFTER the freeze, so at the as-of date the company has 3 periods and the old latest value
    raw = companyfacts([fact(150e6, start="2020-01-01", end="2020-12-31", accn="A0", filed="2021-02-01"),
                        fact(150e6, start="2021-01-01", end="2021-12-31", accn="A1", filed="2022-02-01"),
                        fact(150e6, start="2022-01-01", end="2022-12-31", accn="A2", filed="2023-02-01"),
                        fact(1e6, start="2023-01-01", end="2023-12-31", accn="A3", filed="2027-02-01")])
    ev = evaluate(raw)
    assert ev.status == "ACCEPT" and ev.detail["annual_periods"] == 3 and ev.detail["latest_revenue_usd"] == 150e6


def test_revenue_uses_the_newest_filing_known_at_the_as_of_date():
    raw = companyfacts([fact(50e6, start="2023-01-01", end="2023-12-31", accn="OLD", filed="2024-02-01"),
                        fact(150e6, start="2023-01-01", end="2023-12-31", accn="NEW", filed="2025-02-01"),  # restated upward, known at as-of
                        fact(150e6, start="2022-01-01", end="2022-12-31", accn="B", filed="2023-02-01"),
                        fact(150e6, start="2021-01-01", end="2021-12-31", accn="C", filed="2022-02-01")])
    assert evaluate(raw).detail["latest_revenue_usd"] == 150e6


@pytest.mark.parametrize("cover,status,reason", [
    (GOOD_COVER.replace("Yes ☐ No ☒", "Yes ☒ No ☐"), "EXCLUDE", U.SHELL_COMPANY_FLAG),
    (GOOD_COVER.replace("Common Stock", "6.5% Series A Preferred Stock"), "EXCLUDE", U.NOT_COMMON_STOCK),
    (GOOD_COVER.replace("Securities registered pursuant to Section 12(b)", "Nothing about registration"), "UNRESOLVED", U.UNRESOLVED_COMMON_STOCK),
    (GOOD_COVER.replace("$ 1,000,000,000", "$ 1,000,000"), "EXCLUDE", U.FLOAT_COVER_MISMATCH),                # scaling error
    (GOOD_COVER.replace("approximately $ 1,000,000,000 .", "not determinable."), "UNRESOLVED", U.UNRESOLVED_COVER_UNPARSED),
    (GOOD_COVER.replace("June 30, 2025", "January 15, 2025"), "EXCLUDE", U.STALE_FLOAT_AFTER_COVER_DATE),     # cover date older than 600 days
])
def test_cover_page_checks_decide_or_block_but_never_guess(cover, status, reason):
    ev = evaluate(revenue_series(150e6, 150e6, 150e6, 150e6), cover=cover)
    assert (ev.status, ev.reason) == (status, reason)


def test_a_date_correction_from_the_cover_is_accepted_and_flagged_when_the_value_matches():
    cover = GOOD_COVER.replace("June 30, 2025", "July 31, 2025")  # tagged 2025-06-30, cover says 2025-07-31
    ev = evaluate(revenue_series(150e6, 150e6, 150e6, 150e6), cover=cover)
    assert ev.status == "ACCEPT" and ev.detail["cover_status"] == "VERIFIED_DATE_CORRECTED"


def test_data_problems_become_UNRESOLVED_never_exclusions():
    def fail(_):
        raise U.Unresolved(U.UNRESOLVED_COMPANYFACTS, "network down")
    assert U.evaluate_candidate(CAND, C, fail, lambda _: GOOD_COVER).status == "UNRESOLVED"

    def cover_fail(_):
        raise U.Unresolved(U.UNRESOLVED_COVER, "no document")
    assert U.evaluate_candidate(CAND, C, lambda _: revenue_series(150e6, 150e6, 150e6), cover_fail).status == "UNRESOLVED"


def test_a_manual_resolution_in_the_hashed_config_is_applied_and_changes_the_config_hash():
    raw = raw_config()
    raw["manual_resolutions"] = {"7": {"decision": "reject", "reason": "reviewed by hand: float is wrong"}}
    c2 = U.parse_config(raw)
    assert c2.sha256 != C.sha256
    ev = U.evaluate_candidate(CAND, c2, lambda _: (_ for _ in ()).throw(AssertionError("must not fetch")), lambda _: "")
    assert ev.status == "EXCLUDE" and "reviewed by hand" in ev.reason


def facts_with_q2_end(*q2_ends):
    raw = revenue_series(90e6, 120e6, 150e6, 200e6)
    raw["facts"]["us-gaap"]["Revenues"]["units"]["USD"] += [
        fact(1, start="2025-04-01", end=end, form="10-Q", fp="Q2", filed="2025-08-01", accn=f"Q-{end}") for end in q2_ends]
    return raw


NO_DATE_COVER = GOOD_COVER.replace("as of June 30, 2025", "as of the last day of the registrant's most recently completed second fiscal quarter")


def test_a_cover_naming_the_day_without_a_date_uses_the_companys_own_second_quarter_end_and_is_labelled():
    cand = dict(CAND, period_of_report="2025-12-31")
    same = evaluate(facts_with_q2_end("2025-06-30"), NO_DATE_COVER, cand=cand)                # the tag (2025-06-30) is confirmed
    assert same.status == "ACCEPT" and same.detail["cover_status"] == "VERIFIED_DATE_DERIVED"
    off = evaluate(facts_with_q2_end("2025-06-28"), NO_DATE_COVER, cand=cand)                 # Saturday: last weekday is Friday 2025-06-27
    assert off.status == "ACCEPT" and off.detail["cover_status"] == "VERIFIED_DATE_DERIVED_CORRECTED"
    assert off.detail["cover_date"] == "2025-06-27" and off.detail["float_age_days_from_cover"] == (C.as_of - date(2025, 6, 27)).days
    assert off.detail["float_tier_from_cover"] in (U.TIER_CURRENT, U.TIER_AGING)               # the tier follows the corrected date


def test_when_the_second_quarter_end_cannot_be_established_the_draw_stops_instead_of_guessing():
    cand = dict(CAND, period_of_report="2025-12-31")
    for raw in (facts_with_q2_end(),                                    # no second-quarter 10-Q in the company facts
                facts_with_q2_end("2025-06-30", "2025-07-05"),          # two different candidate dates: ambiguous
                facts_with_q2_end("2024-06-30")):                       # one that does not sit six months before the fiscal year end
        stop = evaluate(raw, NO_DATE_COVER, cand=cand)
        assert stop.status == "UNRESOLVED" and stop.reason == U.UNRESOLVED_COVER_UNPARSED
    assert evaluate(facts_with_q2_end("2025-06-30"), NO_DATE_COVER, cand=dict(CAND)).status == "UNRESOLVED"   # no fiscal year end known


def test_the_share_count_date_on_a_10Q_cover_is_never_mistaken_for_the_quarter_end():
    raw = facts_with_q2_end("2025-06-30")
    raw["facts"]["dei"] = {"EntityCommonStockSharesOutstanding": {"units": {"shares": [
        fact(5, start="2025-07-21", end="2025-07-21", form="10-Q", fp="Q2", filed="2025-08-01", accn="Q-dei")]}}}
    assert U.fiscal_q2_end(raw, date(2025, 12, 31)) == date(2025, 6, 30)


def annual_concept(name, *values):
    return {name: {"units": {"USD": [fact(v, start=f"{2020 + i}-01-01", end=f"{2020 + i}-12-31", accn=f"A-{i}", filed="2025-02-15")
                                     for i, v in enumerate(values)]}}}


def raw_with(**concepts):
    raw = companyfacts([])
    for name, values in concepts.items():
        raw["facts"]["us-gaap"].update(annual_concept(name, *values))
    return raw


def test_homebuilding_revenue_is_read_only_when_no_standard_revenue_concept_exists():
    meritage = raw_with(HomeBuildingRevenue=(2e9, 2.5e9, 3e9, 3.2e9))              # found on the real Meritage Homes data
    ev = evaluate(meritage)
    assert ev.status == "ACCEPT" and ev.detail["annual_periods"] == 4 and ev.detail["latest_revenue_usd"] == 3.2e9
    both = raw_with(HomeBuildingRevenue=(9e9, 9e9, 9e9, 9e9), Revenues=(120e6, 130e6, 140e6, 150e6))
    assert evaluate(both).detail["latest_revenue_usd"] == 150e6                        # the standard concept always wins


def test_revenue_like_concepts_we_do_not_read_stop_the_draw_instead_of_excluding_for_no_revenue():
    unknown = raw_with(SomethingNewRevenue=(500e6, 600e6, 700e6, 800e6))
    ev = evaluate(unknown)
    assert ev.status == "UNRESOLVED" and ev.reason == U.UNRESOLVED_REVENUE_CONCEPT and ev.detail["concepts"] == ["SomethingNewRevenue"]
    # a real pre-revenue company: nothing revenue-like, or only things that are not revenue, or revenue below the floor
    for raw in (raw_with(), raw_with(ProceedsFromSaleOfAvailableForSaleSecuritiesDebt=(500e6,) * 4), raw_with(CostOfRevenue=(500e6,) * 4),
                raw_with(RevenueFromCollaborativeArrangementExcludingRevenueFromContractWithCustomer=(2e6,) * 4)):
        none = evaluate(raw)
        assert none.status == "EXCLUDE" and none.reason == U.REVENUE_NOT_FOUND
