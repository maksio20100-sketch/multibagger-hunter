"""Income-statement verification: finding the statement, reading the table, picking the consolidated revenue, and fetching with evidence."""

import csv
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import ledger  # noqa: E402
import sec_client  # noqa: E402
import sec_fetch  # noqa: E402
import statement_check as SC  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------------------------------------------------------
# Builders that reproduce the structure of the SEC's rendered statement pages (R<n>.htm)
# ---------------------------------------------------------------------------------------------------------------
def r_page(rows, title="CONSOLIDATED STATEMENTS OF OPERATIONS - USD ($)<br> shares in Thousands, $ in Thousands", group="12 Months Ended",
           dates=("Dec. 31, 2025", "Dec. 31, 2024", "Dec. 31, 2023")):
    """rows: (defref, label, [values as shown]) ; a defref containing '=' is a member header (no values)."""
    out = [f'<html><body><table class="report" id="id2"><tr><th class="tl" colspan="1" rowspan="2"><div><strong>{title}</strong></div></th>'
           f'<th class="th" colspan="{len(dates)}">{group}</th></tr><tr>' + "".join(f'<th class="th"><div>{d}</div></th>' for d in dates) + "</tr>"]
    for i, (defref, label, values) in enumerate(rows):
        out.append(f'<tr class="{"re" if i % 2 == 0 else "ro"}"><td class="pl" valign="top"><a class="a" href="javascript:void(0);" '
                   f'onclick="Show.showAR( this, \'defref_{defref}\', window );">{label}</a></td>'
                   + "".join(f'<td class="nump">{v}<span></span></td>' for v in values) + "</tr>")
    out.append("</table>" + " " * 1200 + "</body></html>")
    return "".join(out).encode()


def summary_xml(*reports):
    body = "".join(f"<Report><ShortName>{n}</ShortName><MenuCategory>{c}</MenuCategory><HtmlFileName>{f}</HtmlFileName></Report>" for n, c, f in reports)
    return f"<FilingSummary><MyReports>{body}</MyReports></FilingSummary>".encode()


# ---------------------------------------------------------------------------------------------------------------
# Finding the statement
# ---------------------------------------------------------------------------------------------------------------
def test_a_plain_statement_of_operations_is_preferred_over_a_combined_one():
    xml = summary_xml(("CONSOLIDATED BALANCE SHEETS", "Statements", "R2.htm"),
                      ("CONSOLIDATED STATEMENTS OF COMPREHENSIVE INCOME", "Statements", "R3.htm"),
                      ("CONSOLIDATED STATEMENTS OF OPERATIONS", "Statements", "R4.htm"))
    assert SC.find_income_statement(xml) == ("CONSOLIDATED STATEMENTS OF OPERATIONS", "R4.htm")


def test_a_combined_statement_is_used_only_when_there_is_no_plain_one():
    xml = summary_xml(("CONSOLIDATED BALANCE SHEETS", "Statements", "R2.htm"),
                      ("Consolidated Statements of Comprehensive (Loss) Income", "Statements", "R4.htm"))
    assert SC.find_income_statement(xml) == ("Consolidated Statements of Comprehensive (Loss) Income", "R4.htm")


@pytest.mark.parametrize("reports", [
    [("CONSOLIDATED BALANCE SHEETS", "Statements", "R2.htm"), ("CASH FLOWS", "Statements", "R3.htm")],
    [("CONSOLIDATED STATEMENTS OF INCOME (Parenthetical)", "Statements", "R3.htm")],
    [("Segment Information (Details)", "Details", "R9.htm")],
    [],
])
def test_no_income_statement_gives_none_and_never_a_guess(reports):
    assert SC.find_income_statement(summary_xml(*reports)) is None


def test_garbage_filing_summary_gives_none():
    assert SC.find_income_statement(b"not xml at all") is None


# ---------------------------------------------------------------------------------------------------------------
# Reading numbers, dates, scale
# ---------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("text,expected", [("$ 1,234", 1234.0), ("(404,405)", -404405.0), ("$ (12.5)", -12.5), ("—", None), ("", None), ("n/a", None), ("6.35", 6.35)])
def test_parse_number(text, expected):
    assert SC.parse_number(text) == expected


@pytest.mark.parametrize("text,expected", [("Dec. 31, 2025", date(2025, 12, 31)), ("Sep. 28, 2025", date(2025, 9, 28)), ("Sept. 28, 2025", date(2025, 9, 28)),
                                           ("June 30, 2025", date(2025, 6, 30)), ("rubbish", None)])
def test_parse_date(text, expected):
    assert SC.parse_date(text) == expected


def test_scale_is_read_from_the_header_and_applied():
    page = r_page([("us-gaap_Revenues", "Total revenues", ["1,000", "900", "800"])], title="STATEMENT - USD ($) $ in Millions")
    revenue = SC.read_revenue(SC.parse_statement(page))
    assert revenue.status == SC.STATEMENT_ROW and revenue.value_usd == 1_000_000_000 and revenue.period_end == "2025-12-31"


def test_no_scale_text_means_whole_dollars():
    page = r_page([("us-gaap_Revenues", "Revenues", ["1,000", "900", "800"])], title="STATEMENT - USD ($)")
    assert SC.read_revenue(SC.parse_statement(page)).value_usd == 1000


def test_a_non_dollar_statement_is_refused():
    page = r_page([("us-gaap_Revenues", "Revenues", ["1,000", "900", "800"])], title="STATEMENT - EUR (€) € in Thousands")
    assert SC.read_revenue(SC.parse_statement(page)).status == SC.NOT_USD


def test_quarterly_columns_are_never_read_as_annual():
    page = r_page([("us-gaap_Revenues", "Revenues", ["1", "2", "3"])], group="3 Months Ended")
    assert SC.read_revenue(SC.parse_statement(page)).status == SC.NO_ANNUAL_COLUMN


def test_the_newest_annual_column_is_used_whatever_the_column_order():
    page = r_page([("us-gaap_Revenues", "Total revenues", ["100", "300", "200"])], dates=("Dec. 31, 2023", "Dec. 31, 2025", "Dec. 31, 2024"))
    revenue = SC.read_revenue(SC.parse_statement(page))
    assert revenue.period_end == "2025-12-31" and revenue.value_usd == 300_000  # the default title says $ in Thousands


def test_a_page_without_a_table_is_unreadable():
    assert SC.parse_statement(b"<html><body>no table here</body></html>") is None


# ---------------------------------------------------------------------------------------------------------------
# Revenue rules
# ---------------------------------------------------------------------------------------------------------------
def test_total_line_wins_over_components_like_the_real_sarepta_and_harley_statements():
    page = r_page([("us-gaap_RevenuesAbstract", "Revenues:", []),
                   ("us-gaap_RevenueFromContractWithCustomerExcludingAssessedTax", "Products, net", ["$ 1,864,296", "1,787,960", "1,144,876"]),
                   ("us-gaap_RevenueFromCollaborativeArrangementExcludingRevenueFromContractWithCustomer", "Collaboration and other", ["333,941", "114,019", "98,460"]),
                   ("us-gaap_Revenues", "Total revenues", ["2,198,237", "1,901,979", "1,243,336"]),
                   ("us-gaap_NetIncomeLoss", "Net loss", ["(100)", "(200)", "(300)"])])
    revenue = SC.read_revenue(SC.parse_statement(page))
    assert (revenue.status, revenue.value_usd, revenue.label, revenue.concept) == (SC.STATEMENT_ROW, 2_198_237_000, "Total revenues", "Revenues")


def test_a_single_revenue_line_is_the_revenue_even_without_the_word_total():
    page = r_page([("us-gaap_RevenueFromContractWithCustomerExcludingAssessedTax", "Revenue", ["9,035", "8,000", "7,000"])])
    assert SC.read_revenue(SC.parse_statement(page)).status == SC.STATEMENT_ROW


def test_several_revenue_lines_where_the_biggest_is_the_sum_of_the_rest_are_a_total():
    page = r_page([("us-gaap_RevenueFromContractWithCustomerExcludingAssessedTax", "Product", ["60", "50", "40"]),
                   ("us-gaap_SalesRevenueServicesNet", "Service", ["40", "30", "20"]),
                   ("us-gaap_Revenues", "Revenue stream", ["100", "80", "60"])])
    revenue = SC.read_revenue(SC.parse_statement(page))
    assert revenue.status == SC.STATEMENT_ROW and revenue.value_usd == 100_000


def test_unrelated_revenue_lines_are_ambiguous_and_nothing_is_chosen():
    page = r_page([("us-gaap_RevenueFromContractWithCustomerExcludingAssessedTax", "Product", ["60", "50", "40"]),
                   ("us-gaap_SalesRevenueServicesNet", "Service", ["25", "30", "20"])])
    revenue = SC.read_revenue(SC.parse_statement(page))
    assert revenue.status == SC.AMBIGUOUS and revenue.value_usd is None


def meritage_like():
    return r_page([("us-gaap_SellingAndMarketingExpense", "Commissions", ["$ (404,405)", "(409,069)", "(384,911)"]),
                   ("us-gaap_NetIncomeLoss", "Net earnings", ["$ 453,013", "786,186", "738,748"]),
                   ("srt_ProductOrServiceAxis=us-gaap_RealEstateMember", "Homebuilding", []),
                   ("us-gaap_RevenueFromContractWithCustomerExcludingAssessedTax", "Total closing revenue", ["$ 5,824,435", "6,363,872", "6,113,013"]),
                   ("srt_ProductOrServiceAxis=us-gaap_HomeBuildingMember", "Home closings", []),
                   ("us-gaap_RevenueFromContractWithCustomerExcludingAssessedTax", "Total closing revenue", ["5,763,597", "6,341,546", "6,056,784"]),
                   ("srt_ProductOrServiceAxis=us-gaap_LandMember", "Land", []),
                   ("us-gaap_RevenueFromContractWithCustomerExcludingAssessedTax", "Total closing revenue", ["60,838", "22,326", "56,229"]),
                   ("srt_ProductOrServiceAxis=us-gaap_FinancialServiceMember", "Financial Service", []),
                   ("us-gaap_RevenueFromContractWithCustomerExcludingAssessedTax", "Total closing revenue", ["33,202", "31,163", "25,250"])])


def test_revenue_shown_only_by_segment_is_derived_without_counting_a_parent_twice():
    """Meritage-like: Homebuilding (5,824,435) = Home closings (5,763,597) + Land (60,838); plus Financial Service (33,202). Consolidated = 5,857,637."""
    revenue = SC.read_revenue(SC.parse_statement(meritage_like()))
    assert revenue.status == SC.DERIVED_SEGMENT_SUM and revenue.value_usd == 5_857_637_000
    assert revenue.label == "Homebuilding + Financial Service" and "no consolidated revenue line" in revenue.detail
    assert revenue.ok


def test_a_derived_value_is_never_called_a_statement_row():
    assert SC.read_revenue(SC.parse_statement(meritage_like())).status != SC.STATEMENT_ROW


def test_dimensional_revenue_never_overrides_a_consolidated_line():
    page = r_page([("us-gaap_Revenues", "Total revenues", ["500", "400", "300"]),
                   ("srt_ProductOrServiceAxis=us-gaap_ProductMember", "Product", []),
                   ("us-gaap_Revenues", "Total revenues", ["300", "250", "200"])])
    assert SC.read_revenue(SC.parse_statement(page)).value_usd == 500_000


def test_no_revenue_line_at_all_is_not_found():
    page = r_page([("us-gaap_NetIncomeLoss", "Net income", ["1", "2", "3"])])
    assert SC.read_revenue(SC.parse_statement(page)).status == SC.NOT_FOUND


# ---------------------------------------------------------------------------------------------------------------
# Fetching: two requests at most, nothing asked for a page that was not identified, evidence kept
# ---------------------------------------------------------------------------------------------------------------
class Net:
    def __init__(self, documents):
        self.documents, self.calls = documents, []

    def fetch(self, url):
        self.calls.append(url)
        if url not in self.documents:
            raise sec_client.SecNotFound("404")
        return self.documents[url], 200, {"Date": "Mon, 30 Nov 2026 12:00:00 GMT"}


def collector(tmp_path, net, **kw):
    manifest = sec_fetch.Manifest(tmp_path / "m.csv", sec_fetch.BASE_COLUMNS + ["server_date", "run_context"], "run_context")
    return sec_fetch.Collector(manifest, tmp_path / "evidence", "ctx", fetch=net.fetch, **kw)


BASE = "https://www.sec.gov/Archives/edgar/data/833079/000083307926000010"


def test_a_check_makes_two_requests_and_keeps_both_documents_as_evidence(tmp_path):
    net = Net({BASE + "/FilingSummary.xml": summary_xml(("CONSOLIDATED STATEMENTS OF OPERATIONS", "Statements", "R5.htm")), BASE + "/R5.htm": meritage_like()})
    result = SC.check_filing(collector(tmp_path, net), 833079, "0000833079-26-000010")
    assert result.status == SC.DERIVED_SEGMENT_SUM and len(net.calls) == 2
    assert ledger.read_blob(tmp_path / "evidence", result.page_sha256) == meritage_like()
    assert ledger.read_blob(tmp_path / "evidence", result.summary_sha256)


def test_a_repeated_check_asks_the_sec_nothing(tmp_path):
    net = Net({BASE + "/FilingSummary.xml": summary_xml(("CONSOLIDATED STATEMENTS OF OPERATIONS", "Statements", "R5.htm")), BASE + "/R5.htm": meritage_like()})
    c = collector(tmp_path, net)
    SC.check_filing(c, 833079, "0000833079-26-000010")
    again = SC.check_filing(c, 833079, "0000833079-26-000010")
    assert again.status == SC.DERIVED_SEGMENT_SUM and len(net.calls) == 2


def test_no_statement_found_means_no_second_request_and_never_a_request_for_none(tmp_path):
    net = Net({BASE + "/FilingSummary.xml": summary_xml(("BALANCE SHEETS", "Statements", "R2.htm"))})
    result = SC.check_filing(collector(tmp_path, net), 833079, "0000833079-26-000010")
    assert result.status == "NO_INCOME_STATEMENT" and len(net.calls) == 1 and not any("None" in u for u in net.calls)


def test_a_filing_without_a_summary_is_reported_not_guessed(tmp_path):
    net = Net({})
    assert SC.check_filing(collector(tmp_path, net), 833079, "0000833079-26-000010").status == "NO_FILING_SUMMARY"


def test_a_403_stops_the_check(tmp_path):
    def blocked(url):
        raise sec_client.SecBlocked("HTTP 403")
    c = sec_fetch.Collector(sec_fetch.Manifest(tmp_path / "m.csv", sec_fetch.BASE_COLUMNS + ["server_date", "run_context"], "run_context"), tmp_path / "e", "ctx", fetch=blocked)
    with pytest.raises(sec_fetch.CollectionBlocked):
        SC.check_filing(c, 833079, "0000833079-26-000010")
    with pytest.raises(sec_fetch.CollectionBlocked):
        SC.check_filing(c, 833079, "0000833079-26-000010")  # and nothing more is asked in this run


def test_a_truncated_page_is_not_kept_as_evidence(tmp_path):
    net = Net({BASE + "/FilingSummary.xml": summary_xml(("CONSOLIDATED STATEMENTS OF OPERATIONS", "Statements", "R5.htm")), BASE + "/R5.htm": b"<html><table>"})
    result = SC.check_filing(collector(tmp_path, net), 833079, "0000833079-26-000010")
    assert result.status == "FETCH_FAILED"


# ---------------------------------------------------------------------------------------------------------------
# The three real statements, when the stored evidence and the data branch are present
# ---------------------------------------------------------------------------------------------------------------
def real_checks():
    ref = "data/m2-ledger-engineering-v1"
    if subprocess.run(["git", "rev-parse", "--verify", "--quiet", ref], cwd=ROOT, capture_output=True).returncode:
        pytest.skip("data branch not available")
    listing = subprocess.run(["git", "ls-tree", "--name-only", ref, "data/annual_engineering_v1/"], cwd=ROOT, capture_output=True, text=True).stdout
    if "statement_checks.csv" not in listing:
        pytest.skip("statement checks not committed on the data branch yet")
    text = subprocess.check_output(["git", "show", f"{ref}:data/annual_engineering_v1/statement_checks.csv"], cwd=ROOT, text=True)
    return list(csv.DictReader(text.splitlines()))


def test_real_statement_pages_parse_to_the_recorded_values():
    rows = real_checks()
    evidence = ROOT / "evidence"
    if not evidence.exists():
        pytest.skip("no local evidence store")
    checked = 0
    for r in rows:
        if r["status"] not in ("STATEMENT_ROW", "DERIVED_SEGMENT_SUM"):
            continue
        try:
            page = ledger.read_blob(evidence, r["page_sha256"])
        except (FileNotFoundError, ValueError):
            continue
        revenue = SC.read_revenue(SC.parse_statement(page))
        assert (revenue.status, f"{revenue.value_usd:.0f}", revenue.period_end) == (r["status"], r["value_usd"], r["period_end"])
        checked += 1
    assert checked >= 1


# ---------------------------------------------------------------------------------------------------------------
# Traceability of derived revenue: every line is listed, parts are never added again
# ---------------------------------------------------------------------------------------------------------------
def test_derived_revenue_lists_every_line_and_what_was_done_with_it():
    revenue = SC.read_revenue(SC.parse_statement(meritage_like()))
    treatments = {line["member"]: line["treatment"] for line in revenue.lines}
    assert treatments == {"Homebuilding": "ADDED", "Home closings": "NOT_ADDED: part of Homebuilding", "Land": "NOT_ADDED: part of Homebuilding", "Financial Service": "ADDED"}
    added = sum(line["value_in_statement_units"] for line in revenue.lines if line["treatment"] == "ADDED")
    assert added * 1000 == revenue.value_usd


def test_a_parent_of_a_parent_is_still_counted_once():
    rows = [("srt_ProductOrServiceAxis=a", "Everything", []), ("us-gaap_Revenues", "r", ["100", "90", "80"]),
            ("srt_ProductOrServiceAxis=b", "North", []), ("us-gaap_Revenues", "r", ["60", "55", "50"]),
            ("srt_ProductOrServiceAxis=c", "South", []), ("us-gaap_Revenues", "r", ["40", "35", "30"]),
            ("srt_ProductOrServiceAxis=d", "North-A", []), ("us-gaap_Revenues", "r", ["35", "30", "30"]),
            ("srt_ProductOrServiceAxis=e", "North-B", []), ("us-gaap_Revenues", "r", ["25", "25", "20"])]
    revenue = SC.read_revenue(SC.parse_statement(r_page(rows)))
    assert revenue.value_usd == 100_000 and revenue.label == "Everything"
    assert sum(1 for line in revenue.lines if line["treatment"] == "ADDED") == 1


def test_unrelated_segments_are_all_added_and_none_is_dropped():
    rows = [("srt_ProductOrServiceAxis=a", "Alpha", []), ("us-gaap_Revenues", "r", ["70", "60", "50"]),
            ("srt_ProductOrServiceAxis=b", "Beta", []), ("us-gaap_Revenues", "r", ["20", "20", "10"]),
            ("srt_ProductOrServiceAxis=c", "Gamma", []), ("us-gaap_Revenues", "r", ["5", "5", "5"])]
    revenue = SC.read_revenue(SC.parse_statement(r_page(rows)))
    assert revenue.value_usd == 95_000 and all(line["treatment"] == "ADDED" for line in revenue.lines)


# ---------------------------------------------------------------------------------------------------------------
# Quarterly statements (10-Q): the 3-month columns, never the year-to-date ones (M3.5)
# ---------------------------------------------------------------------------------------------------------------
def r_page_groups(rows, groups, title="CONDENSED CONSOLIDATED STATEMENTS OF OPERATIONS - USD ($) $ in Thousands"):
    """a 10-Q-style page: several column groups, for example 3 Months Ended (two dates) and 9 Months Ended (two dates)"""
    head = [f'<html><body><table class="report"><tr><th class="tl" rowspan="2"><div><strong>{title}</strong></div></th>']
    head += [f'<th class="th" colspan="{len(dates)}">{name}</th>' for name, dates in groups] + ["</tr><tr>"]
    head += [f'<th class="th"><div>{d}</div></th>' for _, dates in groups for d in dates] + ["</tr>"]
    for i, (defref, label, values) in enumerate(rows):
        head.append(f'<tr class="re"><td class="pl"><a class="a" href="javascript:void(0);" onclick="Show.showAR( this, \'defref_{defref}\', window );">{label}</a></td>'
                    + "".join(f'<td class="nump">{v}<span></span></td>' for v in values) + "</tr>")
    head.append("</table>" + " " * 1200 + "</body></html>")
    return "".join(head).encode()


def tenq_page():
    return r_page_groups([("us-gaap_Revenues", "Total revenues", ["1,200", "1,100", "3,500", "3,100"])],
                         [("3 Months Ended", ["Sep. 30, 2026", "Sep. 30, 2025"]), ("9 Months Ended", ["Sep. 30, 2026", "Sep. 30, 2025"])])


def test_a_10q_statement_gives_the_three_month_revenue_not_the_nine_month_figure():
    statement = SC.parse_statement(tenq_page())
    q = SC.read_revenue(statement, period="quarter")
    assert (q.status, q.value_usd, q.period_end) == (SC.STATEMENT_ROW, 1_200_000, "2026-09-30")
    assert SC.read_revenue(statement).status == SC.NO_ANNUAL_COLUMN                       # asking for an annual figure from a 10-Q finds none: never the 9-month number


def test_a_10k_page_has_no_quarter_column_and_the_default_stays_annual():
    page = r_page([("us-gaap_Revenues", "Total revenues", ["100", "90", "80"])])
    assert SC.read_revenue(SC.parse_statement(page), "quarter").status == SC.NO_ANNUAL_COLUMN
    assert SC.read_revenue(SC.parse_statement(page)).value_usd == 100_000


def test_check_filing_can_verify_a_10q_with_its_three_month_column(tmp_path):
    base10q = "https://www.sec.gov/Archives/edgar/data/833079/000083307926000099"
    net = Net({base10q + "/FilingSummary.xml": summary_xml(("CONDENSED CONSOLIDATED STATEMENTS OF OPERATIONS", "Statements", "R4.htm")), base10q + "/R4.htm": tenq_page()})
    result = SC.check_filing(collector(tmp_path, net), 833079, "0000833079-26-000099", period="quarter")
    assert result.status == SC.STATEMENT_ROW and result.revenue.value_usd == 1_200_000 and len(net.calls) == 2
