"""Verify annual revenue against the filing's OWN income statement (M2.3).

WHY: the SEC company-facts data holds only facts tagged WITHOUT a dimension. A company that presents revenue only by segment (Meritage Homes) or
whose total sits under a different concept than its components (Harley-Davidson) cannot be read reliably from it. Every XBRL filing, however,
ships a rendered statement (`R<n>.htm`, listed in `FilingSummary.xml`) that shows exactly what the company presented. This module finds the income
statement, parses its table, and reads the CONSOLIDATED revenue from it. It never guesses: ambiguity is a status, not a number.

STATUSES of `read_revenue` (the order is the order of preference)
  STATEMENT_ROW            one presented, non-dimensional revenue line (a "Total revenues"-style line, or the only revenue line, or one that equals
                           the sum of the others). This is verification.
  DERIVED_SEGMENT_SUM      the statement presents no consolidated revenue line, only revenue by segment/member. The top-level members are summed
                           (a member that equals the sum of other members is a parent and is not added twice). This is a DERIVED value: usable for
                           the eligibility floor and flagged as derived, never called "verified consolidated revenue".
  AMBIGUOUS                several different non-dimensional revenue lines and none is the total: nothing is chosen.
  NOT_FOUND                no revenue-like line at all.
  NO_ANNUAL_COLUMN / NOT_USD  the table cannot be read safely.
Only the standard library is used for parsing.
"""

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional, Tuple
import xml.etree.ElementTree as ET

# Concept names that are revenue lines in an income statement.
REVENUE_CONCEPTS = (
    "Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "RevenueFromContractWithCustomerIncludingAssessedTax",
    "SalesRevenueNet", "SalesRevenueGoodsNet", "SalesRevenueServicesNet", "HomeBuildingRevenue", "RevenuesNetOfInterestExpense",
    "RealEstateRevenueNet", "OperatingLeasesIncomeStatementLeaseRevenue",
)
TOTAL_LABEL = re.compile(r"^(total\s+(net\s+)?(operating\s+)?(revenues?|sales)|net\s+(revenues?|sales)|(revenues?|sales)(,\s*net)?|total\s+revenues?\s+and\s+other.*)\s*$", re.I)
ANNUAL_GROUP = re.compile(r"(12 Months|52 Weeks|53 Weeks|1 Year|Year) Ended", re.I)
QUARTER_GROUP = re.compile(r"(3 Months|Three Months|13 Weeks|12 Weeks|14 Weeks) Ended", re.I)

OK_STATUSES = ("STATEMENT_ROW", "DERIVED_SEGMENT_SUM")
STATEMENT_ROW, DERIVED_SEGMENT_SUM, AMBIGUOUS, NOT_FOUND, NO_ANNUAL_COLUMN, NOT_USD = (
    "STATEMENT_ROW", "DERIVED_SEGMENT_SUM", "AMBIGUOUS", "NOT_FOUND", "NO_ANNUAL_COLUMN", "NOT_USD")


# ---------------------------------------------------------------------------------------------------------------
# FilingSummary.xml: which R page is the income statement?
# ---------------------------------------------------------------------------------------------------------------
_EXCLUDE = re.compile(r"parenthetical|balance sheet|financial (condition|position)|cash flow|equity|stockholders|shareholders|changes in|deficit|"
                      r"capital|segment|details|policies|tables?\b", re.I)
_INCOME_WORDS = re.compile(r"operations|income|earnings|loss|profit", re.I)


def find_income_statement(filing_summary_xml: bytes) -> Optional[Tuple[str, str]]:
    """(short name, R-page file name) of the filing's income statement, or None. Tiers: a plain statement of operations/income/earnings first;
    a combined statement ("... and Comprehensive Income") only if there is no plain one. Never returns a guess for a non-statement."""
    try:
        root = ET.fromstring(filing_summary_xml)
    except ET.ParseError:
        return None
    candidates: List[Tuple[int, int, str, str]] = []
    for order, report in enumerate(root.iter("Report")):
        if (report.findtext("MenuCategory") or "").strip() != "Statements":
            continue
        name, page = (report.findtext("ShortName") or "").strip(), (report.findtext("HtmlFileName") or "").strip()
        if not name or not page or _EXCLUDE.search(name) or not _INCOME_WORDS.search(name):
            continue
        tier = 1 if re.search(r"comprehensive", name, re.I) else 0
        candidates.append((tier, order, name, page))
    if not candidates:
        return None
    candidates.sort()
    return candidates[0][2], candidates[0][3]


# ---------------------------------------------------------------------------------------------------------------
# The R page: a table with a label cell and one number cell per period
# ---------------------------------------------------------------------------------------------------------------
@dataclass
class Row:
    defref: str
    label: str
    values: List[Optional[float]]
    dimensional: bool = False
    member: str = ""   # the member header above a dimensional row ("Homebuilding", "Financial Service", ...)


@dataclass
class Statement:
    title: str
    currency_ok: bool
    scale: int
    column_dates: List[Optional[date]]   # one per value column
    column_annual: List[bool]
    rows: List[Row] = field(default_factory=list)
    column_quarter: List[bool] = field(default_factory=list)


class _TableParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: List[List[Dict[str, Any]]] = []
        self._row: Optional[List[Dict[str, Any]]] = None
        self._cell: Optional[Dict[str, Any]] = None
        self._depth_table = 0

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        a = dict(attrs)
        if tag == "table":
            self._depth_table += 1
        elif tag == "tr" and self._depth_table == 1:
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = {"tag": tag, "cls": a.get("class") or "", "colspan": int(a.get("colspan") or 1), "text": "", "defref": ""}
        elif tag == "a" and self._cell is not None:
            m = re.search(r"'(defref_[^']+)'", a.get("onclick") or "")
            if m and not self._cell["defref"]:
                self._cell["defref"] = m.group(1)[len("defref_"):]

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell["text"] += data

    def handle_endtag(self, tag: str) -> None:
        if tag in ("td", "th") and self._cell is not None and self._row is not None:
            self._cell["text"] = re.sub(r"\s+", " ", self._cell["text"]).strip()
            self._row.append(self._cell)
            self._cell = None
        elif tag == "tr" and self._row is not None:
            self.rows.append(self._row)
            self._row = None
        elif tag == "table":
            self._depth_table -= 1


def parse_date(text: str) -> Optional[date]:
    cleaned = re.sub(r"\.", "", text.strip()).replace("Sept ", "Sep ")
    for fmt in ("%b %d, %Y", "%B %d, %Y"):
        try:
            return datetime.strptime(cleaned, fmt).date()
        except ValueError:
            pass
    return None


def parse_number(text: str) -> Optional[float]:
    t = text.replace("$", "").replace(",", "").strip()
    if not t or t in ("-", "—", "–"):
        return None
    negative = t.startswith("(") and t.endswith(")")
    t = t.strip("()").strip()
    if not re.fullmatch(r"\d+(\.\d+)?", t):
        return None
    return -float(t) if negative else float(t)


def parse_statement(html: bytes) -> Optional[Statement]:
    parser = _TableParser()
    parser.feed(html.decode("utf-8", errors="replace"))
    rows = parser.rows
    if len(rows) < 3 or not rows[0] or rows[0][0]["tag"] != "th":
        return None
    title = rows[0][0]["text"]
    groups: List[str] = []
    for cell in rows[0][1:]:
        groups += [cell["text"]] * cell["colspan"]
    dates = [parse_date(c["text"]) for c in rows[1]] if len(rows) > 1 else []
    n = len(dates)
    groups = (groups + [""] * n)[:n]
    scale_match = re.search(r"\$ in (Thousands|Millions|Billions)", title, re.I)
    scale = {"thousands": 1_000, "millions": 1_000_000, "billions": 1_000_000_000}[scale_match.group(1).lower()] if scale_match else 1
    statement = Statement(title, "USD" in title.upper(), scale, dates, [bool(ANNUAL_GROUP.search(g)) for g in groups], column_quarter=[bool(QUARTER_GROUP.search(g)) for g in groups])
    dimensional, member = False, ""
    for r in rows[2:]:
        label = next((c for c in r if c["tag"] == "td" and "pl" in c["cls"].split()), None) or (r[0] if r else None)
        if label is None or not label["text"]:
            continue
        if "=" in label["defref"]:  # a member header: everything after it is dimensional
            dimensional, member = True, label["text"]
            continue
        numbers = [parse_number(c["text"]) for c in r if c is not label and c["tag"] == "td"]
        statement.rows.append(Row(label["defref"], label["text"], (numbers + [None] * n)[:n], dimensional, member))
    return statement


# ---------------------------------------------------------------------------------------------------------------
# Reading the consolidated revenue
# ---------------------------------------------------------------------------------------------------------------
@dataclass
class StatementRevenue:
    status: str
    period_end: str = ""
    value_usd: Optional[float] = None
    label: str = ""
    concept: str = ""
    scale: int = 1
    detail: str = ""
    lines: List[Dict[str, Any]] = field(default_factory=list)  # every revenue line considered and what was done with it (derived values only)

    @property
    def ok(self) -> bool:
        return self.status in OK_STATUSES


def _concept(defref: str) -> str:
    return defref.split("_", 1)[1] if "_" in defref else defref


def _is_revenue(row: Row) -> bool:
    return _concept(row.defref) in REVENUE_CONCEPTS


def read_revenue(statement: Statement, period: str = "annual") -> StatementRevenue:
    """The consolidated revenue of the NEWEST column of the requested kind: `annual` = the 12-month columns of a 10-K, `quarter` = the 3-month columns of a 10-Q."""
    if not statement.currency_ok:
        return StatementRevenue(NOT_USD, detail=statement.title[:80])
    flags = statement.column_quarter if period == "quarter" else statement.column_annual
    annual = [i for i, ok in enumerate(flags) if ok and statement.column_dates[i]]
    if not annual:
        return StatementRevenue(NO_ANNUAL_COLUMN, detail=f"no {'3' if period == 'quarter' else '12'}-month column with a readable date")
    col = max(annual, key=lambda i: statement.column_dates[i])
    period = statement.column_dates[col].isoformat()
    usd = lambda v: None if v is None else v * statement.scale  # noqa: E731

    def result(status: str, value: float, label: str, concept: str, detail: str = "") -> StatementRevenue:
        return StatementRevenue(status, period, usd(value), label, concept, statement.scale, detail)

    plain = [r for r in statement.rows if _is_revenue(r) and not r.dimensional and r.values[col] is not None]
    if plain:
        totals = [r for r in plain if TOTAL_LABEL.match(r.label)]
        pool = totals or plain
        distinct = {r.values[col] for r in pool}
        if len(pool) == 1 or len(distinct) == 1:
            r = max(pool, key=lambda r: r.values[col])
            return result(STATEMENT_ROW, r.values[col], r.label, _concept(r.defref))
        biggest = max(pool, key=lambda r: r.values[col])
        others = [r for r in pool if r is not biggest]
        if all(abs(sum(o.values[i] or 0 for o in others) - (biggest.values[i] or 0)) < 1 for i in annual if biggest.values[i] is not None):
            return result(STATEMENT_ROW, biggest.values[col], biggest.label, _concept(biggest.defref), "equals the sum of the other revenue lines")
        return StatementRevenue(AMBIGUOUS, period, None, detail="several different revenue lines: " + "; ".join(f"{r.label}={r.values[col]}" for r in pool)[:200])

    members = [r for r in statement.rows if _is_revenue(r) and r.dimensional and r.values[col] is not None]
    if members:
        # A member that equals the sum of a subset (at least two) of the smaller members, in EVERY annual column, is a PARENT of that subset.
        # Its parts are components: they are listed but never added again. The result is the sum of the members that are not components.
        component_of: Dict[int, str] = {}
        for parent in sorted(members, key=lambda m: -m.values[col]):
            pool = [m for m in members if m is not parent and id(m) not in component_of and m.values[col] <= parent.values[col]]
            for size in range(2, min(len(pool), 4) + 1):
                found = _find_subset(parent, pool, size, annual)
                if found:
                    for m in found:
                        component_of[id(m)] = parent.member or parent.label
                    break
        top = [m for m in members if id(m) not in component_of]
        total = sum(m.values[col] for m in top)
        lines = [{"member": m.member or m.label, "label": m.label, "concept": _concept(m.defref), "value_in_statement_units": m.values[col],
                  "treatment": "ADDED" if id(m) not in component_of else f"NOT_ADDED: part of {component_of[id(m)]}"} for m in members]
        return StatementRevenue(DERIVED_SEGMENT_SUM, period, usd(total), " + ".join(m.member or m.label for m in top),
                                "+".join(_concept(m.defref) for m in top), statement.scale,
                                "no consolidated revenue line is presented; top-level member revenues added: "
                                + ", ".join(f"{m.member or m.label}={m.values[col]:.0f}" for m in top), lines)
    return StatementRevenue(NOT_FOUND, period, detail="no revenue line in the income statement")


def _find_subset(parent: Row, pool: List[Row], size: int, columns: List[int]) -> Optional[List[Row]]:
    from itertools import combinations
    for combo in combinations(pool, size):
        if all(parent.values[i] is not None and abs(sum(m.values[i] or 0 for m in combo) - parent.values[i]) < 1 for i in columns
               if all(m.values[i] is not None for m in combo)):
            return list(combo)
    return None


# ---------------------------------------------------------------------------------------------------------------
# Fetching (shared fetch layer: manifest, evidence, budget, stop on 403)
# ---------------------------------------------------------------------------------------------------------------
def filing_base_url(cik: int, accession: str) -> str:
    return f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}"


@dataclass
class CheckResult:
    cik: str
    accession: str
    status: str                    # a StatementRevenue status, or NO_FILING_SUMMARY / NO_INCOME_STATEMENT / FETCH_FAILED / UNREADABLE
    revenue: Optional[StatementRevenue] = None
    page: str = ""
    page_name: str = ""
    summary_sha256: str = ""
    page_sha256: str = ""
    detail: str = ""


def check_filing(collector: Any, cik: int, accession: str, period: str = "annual") -> CheckResult:
    """At most TWO requests: FilingSummary.xml and the income-statement page. Both are kept as evidence. Requests are never made for a page that
    could not be identified (no request for "None")."""
    import sec_fetch
    cik10 = f"{int(cik):010d}"
    base = filing_base_url(cik, accession)
    summary = collector.get("filing_summary", f"{cik10}:{accession}", base + "/FilingSummary.xml", None)
    if summary.outcome == sec_fetch.NOT_FOUND:
        return CheckResult(cik10, accession, "NO_FILING_SUMMARY", detail="the SEC has no FilingSummary.xml for this filing (not an XBRL filing?)")
    if summary.outcome != sec_fetch.OK or summary.content is None:
        return CheckResult(cik10, accession, "FETCH_FAILED", detail=summary.error or summary.outcome)
    found = find_income_statement(summary.content)
    if found is None:
        return CheckResult(cik10, accession, "NO_INCOME_STATEMENT", detail="no statement in FilingSummary.xml is recognisable as an income statement")
    name, page = found
    fetched = collector.get("income_statement", f"{cik10}:{accession}", f"{base}/{page}", sec_fetch.valid_html)
    if fetched.outcome != sec_fetch.OK or fetched.content is None:
        return CheckResult(cik10, accession, "FETCH_FAILED", page=page, page_name=name, detail=fetched.error or fetched.outcome)
    statement = parse_statement(fetched.content)
    if statement is None:
        return CheckResult(cik10, accession, "UNREADABLE", page=page, page_name=name, detail="the page has no readable statement table")
    revenue = read_revenue(statement, period)
    import hashlib
    return CheckResult(cik10, accession, revenue.status, revenue, page, name, hashlib.sha256(summary.content).hexdigest(),
                       hashlib.sha256(fetched.content).hexdigest(), revenue.detail)
