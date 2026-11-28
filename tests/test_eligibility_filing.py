"""Revision r1: filing-based eligibility (REIT, financial, utility, SPAC, delisted, deregistered, delinquent, exchange).

Wording in these tests is taken from the REAL filings that exposed the gaps in the first draw (excerpted):
Park Hotels & Resorts (a REIT with SIC 7011), Pacira and Integer (acquired, Forms 25 and 15), Accendra (common stock delisted),
SunPower (late filer), Fastly (moved from the NYSE to Nasdaq), and notes / warrants / depositary-share delistings that must NOT exclude.
"""

import csv
import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import cover_page  # noqa: E402
import eligibility_filing as EF  # noqa: E402
import universe as U  # noqa: E402
import universe_build as B  # noqa: E402
import universe_inputs as I  # noqa: E402
from fake_sec import companyfacts, fact  # noqa: E402

AS_OF = date(2026, 11, 28)
CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "universe_engineering_v1.json"


# ---------------------------------------------------------------------------------------------------------------
# REIT
# ---------------------------------------------------------------------------------------------------------------
PK_TEXT = ("Item 1. Business Our Company We are one of the largest publicly-traded lodging real estate investment trusts (“REIT”) with a "
           "diverse portfolio of iconic and market-leading hotels and resorts. We have elected to be taxed as a REIT for federal income tax "
           "purposes. Our qualification as a REIT depends on our ability to meet distribution requirements. If we fail to qualify as a REIT we "
           "would be taxed as a corporation.")
MGM_LIKE = ("We lease the real property of our principal casino resorts from VICI, a real estate investment trust, and we are its tenant. "
            "Our landlord's ability to qualify as a REIT is outside our control. We compete with other operators and with REITs. " * 2)


def test_a_company_that_describes_itself_as_a_REIT_is_confirmed_from_its_own_10K_wording():
    r = EF.reit_assessment(PK_TEXT, [])
    assert r["verdict"] == "CONFIRMED" and r["self_statements"] >= 3


def test_a_REIT_specific_XBRL_concept_alone_confirms_it():
    r = EF.reit_assessment("Hotels and resorts.", ["Revenues", "RealEstateInvestmentTrustDistributionTaxStatusOrdinaryIncomePerUnit"])
    assert r["verdict"] == "CONFIRMED" and r["xbrl_concepts"]


def test_a_tenant_of_a_REIT_or_a_competitor_of_REITs_is_not_a_REIT():
    r = EF.reit_assessment(MGM_LIKE, ["Revenues"])
    assert r["verdict"] == "NONE" and r["self_statements"] == 0


def test_many_REIT_mentions_without_a_self_statement_stop_the_draw_instead_of_guessing():
    text = "Our customers include a real estate investment trust and the REIT sector buys our products. " * 20
    assert EF.reit_assessment(text, [])["verdict"] == "AMBIGUOUS"
    assert EF.reit_assessment(text[:600], [])["verdict"] == "NONE"   # a few mentions are normal (the highest of the 99 other companies: 7)


# ---------------------------------------------------------------------------------------------------------------
# Financial company, insurer, BDC, SPAC, utility
# ---------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("text,reason", [
    ("We are a financial holding company registered under the Bank Holding Company Act.", U.FINANCIAL_COMPANY_FROM_FILING),
    ("The Company is a bank holding company headquartered in Ohio.", U.FINANCIAL_COMPANY_FROM_FILING),
    ("Zions Bancorporation, National Association (\u201cthe Bank,\u201d \u201cwe,\u201d \u201cour,\u201d \u201cus\u201d) is a bank headquartered in Salt Lake City, Utah.",
     U.FINANCIAL_COMPANY_FROM_FILING),
    ("We are a property and casualty insurance holding company.", U.FINANCIAL_COMPANY_FROM_FILING),
    ("We have elected to be regulated as a business development company under the Investment Company Act of 1940.", U.FINANCIAL_COMPANY_FROM_FILING),
    ("We are a blank check company incorporated as a Cayman Islands exempted company.", U.SPAC_FROM_FILING),
    ("We are a regulated electric utility serving two million customers.", U.UTILITY_FROM_FILING),
])
def test_first_person_statements_of_being_a_financial_company_SPAC_or_utility_exclude(text, reason):
    assert EF.registrant_kind_assessment(text)["reason"] == reason


def test_customers_subsidiaries_and_competitors_in_those_industries_do_not_exclude():
    for text in ("Our customers are electric utilities and public utility commissions approve their rate cases.",
                 "Our subsidiary is an SEC-registered investment adviser and our customers include bank holding companies.",
                 "We compete with insurance holding companies and finance subsidiaries of manufacturers.",
                 "We provide payroll services; client funds are held at banks and our insurance subsidiaries cover workers compensation.",
                 "Our largest customer is a bank headquartered in Ohio and we are a bank-grade security vendor."):
        assert EF.registrant_kind_assessment(text) is None


# ---------------------------------------------------------------------------------------------------------------
# The class of security named in a Form 25 / 25-NSE / 15
# ---------------------------------------------------------------------------------------------------------------
NSE_XML = ("<edgarSubmission><issuer><address>Ramaco Resources, Inc. 333-215363 250 West Main Street, Suite 1900 Lexington KY 40507 "
           "859-244-7455 {cls} 17 CFR 240.12d2-2(a)(2) Anthony Analyst</address></issuer></edgarSubmission>")
FORM_25_HTML = ("<html><body>FORM 25 NOTIFICATION OF REMOVAL FROM LISTING Commission File Number: 001-38897 Fastly, Inc. New York Stock Exchange "
                "(Exact name of Issuer) 475 Brannan Street (844) 432-7859 Class A Common Stock, par value $0.00002 per share "
                "(Description of class of securities) Please place an X in the box</body></html>")
FORM_15_HTML = ("<html><body>FORM 15 CERTIFICATION AND NOTICE OF TERMINATION OF REGISTRATION Commission File Number: 001-35060 Pacira BioSciences, "
                "Inc. (724) 514-1800 Common Stock, par value $0.001 per share (Title of each class of securities covered by this Form) None "
                "(Titles of all other classes) Please place an X</body></html>")


@pytest.mark.parametrize("cls,expected", [
    ("9.00% Senior Notes due 2026", "OTHER"), ("Warrant expiring 7/23/2026", "OTHER"),
    ("Depositary Shares each representing a 1/20th interest in a share of Series A Preferred", "OTHER"),
    ("Common Stock", "COMMON"), ("Class A Common Stock, par value $0.01", "COMMON"), ("Shares, $0.10 par value", "COMMON"),
    ("Redeemable Warrants, each whole warrant exercisable for one share of Common Stock at an exercise price of $11.50", "OTHER"),   # Holley
    ("Units, each consisting of one share of Class A common stock and one-third of one warrant", "OTHER"),     # a unit is not the common stock
    ("Class A Common Stock and Warrants", "UNKNOWN"),   # both named together: ambiguous, stop
    ("", "UNKNOWN"),
])
def test_class_of_security_in_a_delisting_notice(cls, expected):
    segment = EF.notice_class_segment("primary_doc.xml", NSE_XML.format(cls=cls).encode())
    assert EF.security_class_kind(segment) == expected


def test_forms_25_and_15_in_html_name_their_class_too():
    assert EF.security_class_kind(EF.notice_class_segment("x_25.htm", FORM_25_HTML.encode())) == "COMMON"
    assert EF.security_class_kind(EF.notice_class_segment("x_1512g.htm", FORM_15_HTML.encode())) == "COMMON"
    assert EF.security_class_kind("Interests in the AZZ Inc. 401(k) Plan") == "OTHER"


def test_form_25_NSE_xml_names_the_class_in_its_own_tag():
    xml = ("<notificationOfRemoval><issuer><entityName>Holley Inc.</entityName></issuer><descriptionClassSecurity>Redeemable Warrants, each "
           "whole warrant exercisable for one share of Common Stock</descriptionClassSecurity><ruleProvision>17 CFR 240.12d2-2(a)(3)"
           "</ruleProvision></notificationOfRemoval>")
    assert EF.security_class_kind(EF.notice_class_segment("primary_doc.xml", xml.encode())) == "OTHER"


def test_the_raw_xml_sits_next_to_the_stylesheet_rendered_path():
    assert EF.raw_notice_document_name("xslF25X02/primary_doc.xml") == "primary_doc.xml"
    assert EF.raw_notice_document_name("ef20085676_1512g.htm") == "ef20085676_1512g.htm"


def recent(*rows):
    """rows: (form, filingDate, reportDate, accession, primaryDocument)"""
    cols = list(zip(*rows)) if rows else [[]] * 5
    return {k: list(c) for k, c in zip(("form", "filingDate", "reportDate", "accessionNumber", "primaryDocument"), cols)}


def test_notices_before_the_float_filing_are_ignored_and_a_same_day_new_listing_means_a_transfer():
    r = recent(("10-K", "2026-02-25", "2025-12-31", "A-10K", "k.htm"),
               ("25", "2025-12-08", "", "A-25-old", "f25.htm"),                       # BEFORE the float filing: ignored
               ("25", "2026-06-01", "", "A-25", "f25.htm"), ("8-A12B", "2026-06-01", "", "A-8A", "8a.htm"),   # Fastly pattern: a transfer
               ("25-NSE", "2026-11-18", "", "A-NSE", "xslF25X02/primary_doc.xml"))   # Accendra pattern: nothing follows
    notices = EF.candidate_notices(r, "2026-02-25", AS_OF)
    assert [(n["accession"], n["relisted"]) for n in notices] == [("A-25", True), ("A-NSE", False)]


def test_a_new_listing_registration_months_before_a_delisting_is_not_a_transfer():
    r = recent(("8-A12B", "2026-08-10", "", "A-8A", "8a.htm"), ("25-NSE", "2026-11-18", "", "A-NSE", "p.xml"))
    assert EF.candidate_notices(r, "2026-02-20", AS_OF)[0]["relisted"] is False


# ---------------------------------------------------------------------------------------------------------------
# Timeliness (SunPower pattern: fiscal year end 2025-12-28, third-quarter 10-Q never filed)
# ---------------------------------------------------------------------------------------------------------------
def periodic(*pairs):
    return recent(*[(form, filed, report, f"A-{i}", "d.htm") for i, (form, filed, report) in enumerate(pairs)])


SUNPOWER = [("10-K", "2026-04-14", "2025-12-28"), ("10-Q", "2026-05-19", "2026-03-29"), ("10-Q", "2026-08-21", "2026-06-28"),
            ("NT 10-Q", "2026-11-12", "2026-09-27")]


def test_a_missing_third_quarter_report_makes_a_company_delinquent():
    t = EF.timeliness(periodic(*SUNPOWER), "2025-12-28", AS_OF)
    assert t["ok"] is False and t["required_period_end"] == "2026-09-28" and t["latest_periodic_period_end"] == "2026-06-28"
    assert t["late_notices"] == ["2026-11-12"]


def test_the_report_filed_late_after_a_notice_makes_it_timely_again():
    assert EF.timeliness(periodic(*SUNPOWER, ("10-Q", "2026-11-20", "2026-09-27")), "2025-12-28", AS_OF)["ok"] is True


def test_a_52_53_week_calendar_is_tolerated_and_quarters_not_yet_due_are_not_required():
    assert EF.timeliness(periodic(("10-K", "2026-02-20", "2025-12-31"), ("10-Q", "2026-11-05", "2026-09-26")), "2025-12-31", AS_OF)["ok"]
    fresh = EF.timeliness(periodic(("10-K", "2026-11-24", "2026-09-30")), "2026-09-30", AS_OF)   # Becton-Dickinson pattern: year just ended
    assert fresh["ok"] is True and fresh["required_period_end"] == ""
    # the next 10-K is not yet due (95 days) for a year that ended 2026-09-30; one that ended 2026-06-30 and is still missing in late November is
    late_annual = periodic(("10-K", "2025-08-27", "2025-06-30"), ("10-Q", "2025-11-05", "2025-09-30"), ("10-Q", "2026-02-05", "2025-12-31"),
                           ("10-Q", "2026-05-06", "2026-03-31"))
    t = EF.timeliness(late_annual, "2025-06-30", AS_OF)
    assert t["ok"] is False and t["required_period_end"] == "2026-06-30"


# ---------------------------------------------------------------------------------------------------------------
# Exchange named on the cover
# ---------------------------------------------------------------------------------------------------------------
def cover_with(block):
    return cover_page.parse_cover("Securities registered pursuant to Section 12(b) of the Act: Title of each class Symbol Name of each exchange "
                                  f"on which registered {block} Securities registered pursuant to Section 12(g) of the Act: None")


def test_cover_exchange_names_and_the_NYSE_American_flag():
    ok = EF.exchange_assessment(EF.cover_exchanges(cover_with("Common Stock ABC The Nasdaq Stock Market LLC")))
    assert ok["eligible_name_found"] and not ok["nyse_american"]
    texas = EF.exchange_assessment(EF.cover_exchanges(cover_with("Common Stock ABC NYSE Texas New York Stock Exchange")))
    assert texas["eligible_name_found"] and not texas["unrecognised_only"]
    american = EF.exchange_assessment(EF.cover_exchanges(cover_with("Common Stock, par value $0.001 REI NYSE American")))
    assert american["nyse_american"] and american["eligible_name_found"] and not american["unrecognised_only"]
    other = EF.exchange_assessment(EF.cover_exchanges(cover_with("Common Stock ABC Cboe BZX Exchange")))
    assert other["unrecognised_only"] is True
    assert EF.exchange_assessment([])["unrecognised_only"] is False   # nothing readable: recorded, not a reason to stop


# ---------------------------------------------------------------------------------------------------------------
# The checker inside the draw (stored evidence only; the fake "SEC" serves a filing list and the notice documents)
# ---------------------------------------------------------------------------------------------------------------
GOOD_COVER = ("Indicate by check mark whether the registrant is a shell company (as defined in Rule 12b-2 of the Act). Yes ☐ No ☒ "
              "The aggregate market value held by non-affiliates as of June 30, 2025 was approximately $ 1,000,000,000 . "
              "Securities registered pursuant to Section 12(b) of the Act: Title of each class Trading Symbol Name of each exchange on which "
              "registered Common Stock ABC The Nasdaq Stock Market LLC Securities registered pursuant to Section 12(g) of the Act: None")
HEALTHY = [("10-K", "2026-02-25", "2025-12-31"), ("10-Q", "2026-05-06", "2026-03-31"), ("10-Q", "2026-08-05", "2026-06-30"),
           ("10-Q", "2026-11-05", "2026-09-30")]


def cfg():
    return U.parse_config(json.loads(CONFIG_PATH.read_text()))


def run_checker(tmp_path, text=GOOD_COVER, filings=HEALTHY, extra_filings=(), docs=None, raw=None, cand_extra=None):
    """Evaluate one candidate with the r1 checker. docs: {url-suffix: bytes} served for notice documents."""
    rows = [(x[0], x[1], x[2], f"0000000001-26-{i:06d}", x[3] if len(x) > 3 else "doc.htm")
            for i, x in enumerate(list(filings) + list(extra_filings))]
    sub = {"cik": "1", "filings": {"recent": recent(*rows), "files": []}}
    docs = docs or {}

    def fetch(url):
        if url == B.submissions_url(1):
            return json.dumps(sub).encode(), 200, {}
        for suffix, body in docs.items():
            if url.endswith(suffix):
                return body, 200, {}
        raise AssertionError(f"unexpected URL {url}")

    config = cfg()
    collector = I.Collector(I.Manifest(tmp_path / "inputs.csv"), tmp_path / "evidence", config.sha256, fetch=fetch,
                            now=lambda: datetime(2026, 11, 28, tzinfo=timezone.utc))
    cand = {"cik": 1, "float_value": 1e9, "float_date": "2025-06-30", "float_accn": "0000000001-26-000000", "float_filing_date": "2026-02-25",
            "period_of_report": "2025-12-31", "primary_document": "k.htm"}
    cand.update(cand_extra or {})
    raw = raw or companyfacts([fact(v, start=f"{2020 + i}-01-01", end=f"{2020 + i}-12-31", accn=f"A-{i}", filed="2026-02-15")
                               for i, v in enumerate((90e6, 120e6, 150e6, 200e6, 250e6))])
    checker = B.make_filing_checker(config, collector)
    return U.evaluate_candidate(cand, config, lambda _: raw, lambda _: text, filing_checker=checker), collector


def test_a_healthy_company_passes_and_the_evidence_for_each_check_is_recorded(tmp_path):
    ev, _ = run_checker(tmp_path)
    assert ev.status == "ACCEPT"
    e = ev.detail["eligibility"]
    assert e["rules_revision"] == EF.RULES_REVISION and e["reit"]["verdict"] == "NONE" and e["timeliness"]["ok"] is True
    assert e["cover_exchanges"] == ["Nasdaq"] and e["status_notices"] == []
    assert ev.detail["revenue_concept_used"] == "Revenues" and ev.detail["revenue_basis_flag"] == ""


def test_a_REIT_with_an_ordinary_SIC_is_excluded_from_its_own_10K(tmp_path):
    ev, _ = run_checker(tmp_path, text=GOOD_COVER + " " + PK_TEXT)
    assert ev.status == "EXCLUDE" and ev.reason == U.REIT_FROM_FILING and ev.detail["eligibility"]["reit"]["self_statements"] >= 3


def test_a_company_that_calls_itself_a_bank_holding_company_is_excluded(tmp_path):
    ev, _ = run_checker(tmp_path, text=GOOD_COVER + " The Company is a bank holding company.")
    assert ev.status == "EXCLUDE" and ev.reason == U.FINANCIAL_COMPANY_FROM_FILING


def test_acquired_company_with_a_Form_25_and_Form_15_for_its_common_stock_is_excluded(tmp_path):
    ev, c = run_checker(tmp_path, extra_filings=[("25-NSE", "2026-11-17", "", "xslF25X02/primary_doc.xml"), ("15-12G", "2026-11-27", "", "form15.htm")],
                        docs={"primary_doc.xml": NSE_XML.format(cls="common stock").encode(), "form15.htm": FORM_15_HTML.encode()})
    assert ev.status == "EXCLUDE" and ev.reason in (U.DELISTED_COMMON_STOCK, U.REGISTRATION_TERMINATED)
    assert any(r["kind"] == "status_notice" and r["outcome"] == "OK" for r in c.manifest.rows)   # the notice is stored as evidence


def test_delisting_of_notes_or_warrants_is_recorded_but_does_not_exclude(tmp_path):
    ev, _ = run_checker(tmp_path, extra_filings=[("25-NSE", "2026-10-15", "", "xslF25X02/primary_doc.xml")],
                        docs={"primary_doc.xml": NSE_XML.format(cls="1.875% Notes due 2026").encode()})
    assert ev.status == "ACCEPT" and ev.detail["eligibility"]["status_notices"] == [
        {"form": "25-NSE", "date": "2026-10-15", "class": "OTHER", "relisted": False}]


def test_a_transfer_between_exchanges_does_not_exclude(tmp_path):
    ev, _ = run_checker(tmp_path, extra_filings=[("25", "2026-06-01", "", "form25.htm"), ("8-A12B", "2026-06-01", "")], docs={"form25.htm": FORM_25_HTML.encode()})
    assert ev.status == "ACCEPT" and ev.detail["eligibility"]["status_notices"][0]["relisted"] is True


def test_an_unreadable_notice_stops_the_draw_and_a_failed_download_does_too(tmp_path):
    ev, _ = run_checker(tmp_path, extra_filings=[("25", "2026-11-18", "", "form25.htm")], docs={"form25.htm": b"<html>" + b"x" * 400 + b"</html>"})
    assert ev.status == "UNRESOLVED" and ev.reason == U.UNRESOLVED_STATUS_NOTICE


def test_a_delinquent_filer_is_excluded(tmp_path):
    ev, _ = run_checker(tmp_path, filings=SUNPOWER, cand_extra={"period_of_report": "2025-12-28"})
    assert ev.status == "EXCLUDE" and ev.reason == U.REPORTING_DELINQUENT


def test_NYSE_American_is_accepted_but_flagged_and_an_unrecognised_exchange_stops(tmp_path):
    american = GOOD_COVER.replace("The Nasdaq Stock Market LLC", "NYSE American")
    ev, _ = run_checker(tmp_path, text=american)
    assert ev.status == "ACCEPT" and ev.detail["eligibility"]["exchange_flag"] == "EXCHANGE_NYSE_AMERICAN_NOT_NYSE"
    other = GOOD_COVER.replace("The Nasdaq Stock Market LLC", "Cboe BZX Exchange")
    ev, _ = run_checker(tmp_path / "x", text=other) if (tmp_path / "x").mkdir() is None else None
    assert ev.status == "UNRESOLVED" and ev.reason == U.UNRESOLVED_EXCHANGE_NAME


# ---------------------------------------------------------------------------------------------------------------
# Revenue labels and the output files
# ---------------------------------------------------------------------------------------------------------------
def two_concept_facts(used, other, used_name="RevenueFromContractWithCustomerExcludingAssessedTax", other_name="Revenues"):
    raw = companyfacts([])
    for name, value in ((used_name, used), (other_name, other)):
        raw["facts"]["us-gaap"][name] = {"units": {"USD": [fact(value, start=f"{2020 + i}-01-01", end=f"{2020 + i}-12-31", accn=f"{name}-{i}",
                                                              filed="2026-02-15") for i in range(5)]}}
    return raw


def test_revenue_is_labelled_when_a_larger_standard_concept_exists_for_the_same_year():
    flagged = U.revenue_basis(two_concept_facts(3.604e9, 4.473e9), AS_OF)       # Harley-Davidson pattern
    assert flagged["revenue_concept_used"] == "RevenueFromContractWithCustomerExcludingAssessedTax"
    assert flagged["revenue_basis_flag"] == "POSSIBLE_COMPONENT: Revenues=4473000000"
    assert U.revenue_basis(two_concept_facts(1.0e9, 1.01e9), AS_OF)["revenue_basis_flag"] == ""     # within 2%: the same figure rounded differently
    assert U.revenue_basis(two_concept_facts(1.0e9, 0.5e9), AS_OF)["revenue_basis_flag"] == ""      # the other one is smaller
    assert U.revenue_basis(companyfacts([]), AS_OF) == {"revenue_concept_used": "", "revenue_basis_flag": ""}


def test_revision_outputs_carry_the_new_columns_and_the_original_format_is_unchanged():
    assert set(B.UNIVERSE_COLUMNS) < set(B.UNIVERSE_COLUMNS_R1)
    assert B.UNIVERSE_COLUMNS_R1[len(B.UNIVERSE_COLUMNS):] == ["revenue_concept_used", "revenue_basis_flag", "cover_exchanges",
                                                              "eligibility_rules_revision"]
