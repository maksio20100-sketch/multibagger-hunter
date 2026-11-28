"""Filing-based eligibility checks for the engineering universe (revision r1).

WHY THIS EXISTS
---------------
The approved rules (ARCHITECTURE.md section 4.1) exclude financial companies, insurers, REITs, utilities, SPACs/shells, and
require a US-listed common stock that is still listed and still reporting. The first draw (r0) enforced only a SIC-code PROXY
and the SEC's current exchange label. Park Hotels & Resorts (SIC 7011, a REIT), two companies that had just been acquired and
deregistered, one whose common stock had just been delisted, and one delinquent filer were all selected.

These checks read what the company itself filed: the 10-K text, its XBRL concept names, and its filing list (Forms 25, 15, NT 10-Q...).
Each check ends in one of three results: nothing found, a CONFIRMED exclusion with its evidence, or UNRESOLVED (ambiguous: the draw stops
and a person looks). Nothing here hardcodes a company. The thresholds below are calibrated on the 113 stored 10-Ks of r0 (see docs).

ENGINEERING RULES, NOT COMPLIANCE FINDINGS. The timeliness thresholds (50 / 95 days, 14 days of calendar tolerance), the REIT statement
count and the other cut-offs are engineering eligibility rules for building a test universe. They are not determinations of anyone's
SEC compliance, filing status or REIT qualification, and a company excluded by them is not thereby accused of anything.

Pure functions only (no network): the draw supplies the text and filing list from stored evidence.
"""

import re
from datetime import date
from typing import Any, Dict, List, Optional, Tuple

import cover_page

RULES_REVISION = "r1-filing-based-eligibility-2026-11-28"

# ---------------------------------------------------------------------------------------------------------------
# 1. REIT: the registrant says so about itself
# ---------------------------------------------------------------------------------------------------------------
REIT_WORDS = r"(?:real estate investment trusts?|REITs?)"
FIRST_PERSON = re.compile(r"\b(?:we|our|us)\b|\bthe company\b", re.I)
REIT_SELF_CUES = re.compile(
    r"elected to be (?:taxed|treated) as an? " + REIT_WORDS
    + r"|qualif(?:y|ied|ies|ication) (?:as|for taxation as) an? " + REIT_WORDS
    + r"|(?:our|its) (?:qualification|status|election) as an? " + REIT_WORDS
    + r"|we are (?:a|an|one of the)\b[^.]{0,70}?" + REIT_WORDS
    + r"|(?:operate|operated|organized|taxed) as an? " + REIT_WORDS
    + r"|\bREIT status\b|\bstatus as a REIT\b", re.I)
# a sentence about a landlord, tenant or competitor that happens to be a REIT is not the registrant describing itself
NOT_SELF_REIT = re.compile(r"landlord|lessor|\btenants?\b|lessee|master lease|\bVICI\b|\bMGP\b|sponsor|competitor|compete with", re.I)
REIT_XBRL_NAME = re.compile(r"RealEstateInvestmentTrust|Reit", re.I)
REIT_SELF_CONFIRM = 2      # first-person statements needed to confirm (PK has 9; the other 99 stored 10-Ks have 0)
REIT_MENTION_AMBIGUOUS = 15  # many REIT mentions without self-statements: stop and look (PK 100; the highest other company has 7)


def _sentences(text: str) -> List[str]:
    return re.split(r"(?<=[.!?])\s+(?=[A-Z“\"(])", text)


def reit_assessment(text: str, concept_names: List[str]) -> Dict[str, Any]:
    self_statements = 0
    for s in _sentences(text):
        if FIRST_PERSON.search(s) and REIT_SELF_CUES.search(s) and not NOT_SELF_REIT.search(s):
            self_statements += 1
    xbrl = sorted({n for n in concept_names if REIT_XBRL_NAME.search(n)})
    mentions = len(re.findall(r"\bREITs?\b|real estate investment trusts?", text, re.I))
    if self_statements >= REIT_SELF_CONFIRM or xbrl:
        verdict = "CONFIRMED"
    elif mentions >= REIT_MENTION_AMBIGUOUS:
        verdict = "AMBIGUOUS"
    else:
        verdict = "NONE"
    return {"verdict": verdict, "self_statements": self_statements, "mentions": mentions, "xbrl_concepts": xbrl[:3]}


# ---------------------------------------------------------------------------------------------------------------
# 2. Financial company, insurer, BDC, SPAC, utility: first-person statements about the registrant itself
# ---------------------------------------------------------------------------------------------------------------
# The subject must be the registrant itself: "we are", "the Company/Registrant ... is", or the defined-term form ("...," "we," "our," "us") is ...)
SUBJ = r"(?:\bwe are|\bthe (?:company|registrant|corporation)\b[^.]{0,40}?\bis|[\u201c\"]we,?[\u201d\"][^)]{0,40}\)\s+is)"
KIND_PATTERNS: List[Tuple[str, str, "re.Pattern"]] = [
    ("FINANCIAL_COMPANY_FROM_FILING", "bank or financial holding company",
     re.compile(SUBJ + r" an? (?:registered )?(?:bank|financial|savings and loan|thrift) holding company", re.I)),
    ("FINANCIAL_COMPANY_FROM_FILING", "bank",
     re.compile(SUBJ + r" an? (?:national |state |chartered |community |commercial )?(?:bank|savings bank)\b(?! holding)"
                r",? (?:headquartered|chartered|organized|with)", re.I)),
    ("FINANCIAL_COMPANY_FROM_FILING", "insurance holding company",
     re.compile(SUBJ + r" an? (?:[\w\-]+ ){0,3}insurance holding company", re.I)),
    ("FINANCIAL_COMPANY_FROM_FILING", "business development company or closed-end fund",
     re.compile(r"elected to be (?:regulated|treated) as a business development company"
                r"|\bwe are an? (?:[\w\-]+ ){0,4}(?:closed-end|business development company)", re.I)),
    ("SPAC_FROM_FILING", "blank check company",
     re.compile(SUBJ + r" an? (?:[\w\-]+ ){0,3}blank check company", re.I)),
    ("UTILITY_FROM_FILING", "public utility or utility holding company",
     re.compile(SUBJ + r" an? (?:[\w\-]+ ){0,4}(?:public utility|electric utility|gas utility|utility holding company)", re.I)),
]


def registrant_kind_assessment(text: str) -> Optional[Dict[str, str]]:
    for reason, label, pattern in KIND_PATTERNS:
        m = pattern.search(text)
        if m:
            return {"reason": reason, "label": label, "evidence": text[max(0, m.start() - 60): m.end() + 60]}
    return None


# ---------------------------------------------------------------------------------------------------------------
# 3. Still listed and still reporting: Forms 25 / 15 on the common stock, and timeliness
# ---------------------------------------------------------------------------------------------------------------
NOTICE_FORMS = ("25", "25-NSE", "15-12B", "15-12G", "15-15D", "15F-12B", "15F-12G")
RELISTING_FORMS = ("8-A12B", "8-A12B/A")
PERIODIC_FORMS = ("10-K", "10-K/A", "10-KT", "10-Q", "10-Q/A")
QUARTER_LAG_DAYS = 50   # a 10-Q is due 40-45 days after quarter end; 5 more days for a late-filing notice
ANNUAL_LAG_DAYS = 95    # a 10-K is due 60-90 days after year end, plus the notice extension
DATE_TOLERANCE_DAYS = 14  # 52/53-week fiscal calendars
RELISTING_WINDOW_DAYS = 10  # a transfer files the new exchange registration (Form 8-A12B) around the old exchange's Form 25

_PREFERRED_ETC = re.compile(r"\b(?:preferred|preference|notes?|warrants?|units?|debentures?|depositary|rights|plan|interests?)\b", re.I)


def security_class_kind(segment: str) -> str:
    """COMMON, OTHER (notes, warrants, units, preferred, depositary shares, plan interests...) or UNKNOWN (ambiguous or unreadable).

    When both kinds of words appear, the one named FIRST is the security: "Redeemable Warrants, each exercisable for one share of Common
    Stock" is a warrant. "Class A Common Stock and Warrants" names both together, so it is UNKNOWN (the draw stops)."""
    common = cover_page.COMMON_RE.search(segment) or cover_page.PLAIN_SHARES_RE.search(segment)
    other = _PREFERRED_ETC.search(segment)
    if common and other:
        return "OTHER" if other.start() < common.start() else "UNKNOWN"
    if common:
        return "COMMON"
    if other:
        return "OTHER"
    return "UNKNOWN"


def notice_class_segment(document_name: str, raw: bytes) -> str:
    """The words naming the class of securities in a Form 25 / 25-NSE / 15 document."""
    decoded = raw.decode("utf-8", errors="replace")
    tagged = re.search(r"<descriptionClassSecurity>(.*?)</descriptionClassSecurity>", decoded, re.S)  # Form 25-NSE names the class in a tag
    if tagged:
        return re.sub(r"\s+", " ", tagged.group(1)).strip()
    text = cover_page.html_to_text(decoded)
    if document_name.lower().endswith(".xml"):
        cut = re.search(r"17 CFR 240\.12d2-2", text)
        return text[max(0, (cut.start() if cut else 0) - 200): cut.start()] if cut else ""
    cut = (re.search(r"\(Description of class of securities\)", text, re.I)
           or re.search(r"\(Title of each class of securities covered by this Form\)", text, re.I))
    return text[max(0, cut.start() - 220): cut.start()] if cut else ""


def raw_notice_document_name(name: str) -> str:
    """25-NSE filings list a stylesheet-rendered path ("xslF25X02/primary_doc.xml"); the raw XML sits next to it."""
    return name.split("/")[-1] if name.lower().startswith("xsl") else name


def _filings(recent: Dict[str, List[str]]) -> List[Dict[str, str]]:
    keys = ("form", "filingDate", "reportDate", "accessionNumber", "primaryDocument")
    return [dict(zip(keys, row)) for row in zip(*(recent.get(k, []) for k in keys))]


def candidate_notices(recent: Dict[str, List[str]], float_filing_date: str, as_of: date) -> List[Dict[str, Any]]:
    """Delisting / deregistration filings made on or after the float filing, with whether a relisting followed."""
    filings = _filings(recent)
    out = []
    for f in filings:
        if f["form"] in NOTICE_FORMS and float_filing_date <= f["filingDate"] <= str(as_of):
            filed = date.fromisoformat(f["filingDate"])
            relisted = any(g["form"] in RELISTING_FORMS and (date.fromisoformat(g["filingDate"]) - filed).days >= -RELISTING_WINDOW_DAYS
                           and g["filingDate"] <= str(as_of) for g in filings)
            out.append({"form": f["form"], "date": f["filingDate"], "accession": f["accessionNumber"], "document": f["primaryDocument"],
                        "relisted": relisted})
    return out


def _add_months(day: date, months: int) -> date:
    month_index = day.month - 1 + months
    year, month = day.year + month_index // 12, month_index % 12 + 1
    last = (date(year + (month == 12), month % 12 + 1, 1) - date(year, month, 1)).days
    return date(year, month, min(day.day, last))


def timeliness(recent: Dict[str, List[str]], period_of_report: str, as_of: date) -> Dict[str, Any]:
    """Every fiscal quarter (and the next fiscal year) that ended long enough ago must have a filed 10-Q / 10-K."""
    fiscal_year_end = date.fromisoformat(period_of_report)
    required: Optional[date] = None
    for k, lag in ((3, QUARTER_LAG_DAYS), (6, QUARTER_LAG_DAYS), (9, QUARTER_LAG_DAYS), (12, ANNUAL_LAG_DAYS)):
        end = _add_months(fiscal_year_end, k)
        if (as_of - end).days > lag:
            required = end
    filed = [f["reportDate"] for f in _filings(recent)
             if f["form"] in PERIODIC_FORMS and f["reportDate"] and f["filingDate"] <= str(as_of)]
    latest = max(filed) if filed else ""
    notices = sorted(f["filingDate"] for f in _filings(recent) if f["form"].startswith("NT 10") and f["filingDate"] <= str(as_of))
    ok = True
    if required is not None:
        ok = bool(latest) and (required - date.fromisoformat(latest)).days <= DATE_TOLERANCE_DAYS
    return {"ok": ok, "required_period_end": str(required) if required else "", "latest_periodic_period_end": latest,
            "late_notices": notices[-3:]}


# ---------------------------------------------------------------------------------------------------------------
# 4. Exchange named on the cover
# ---------------------------------------------------------------------------------------------------------------
EXCHANGE_NAME = re.compile(r"(NYSE American|NYSE Arca|NYSE Texas|New York Stock Exchange|\bNYSE\b|Nasdaq|NASDAQ|Cboe[A-Za-z ]*|Toronto Stock Exchange)")


def cover_exchanges(cover: "cover_page.Cover") -> List[str]:
    return sorted(set(m.group(1).strip() for m in EXCHANGE_NAME.finditer(cover.security_titles or "")))


def exchange_assessment(names: List[str]) -> Dict[str, Any]:
    """Names printed in the Section 12(b) table. NYSE American is accepted but FLAGGED: the SEC labels it plain 'NYSE'."""
    lowered = [n.lower() for n in names]
    eligible = [n for n in lowered if n.startswith("nasdaq") or n in ("nyse", "new york stock exchange", "nyse texas")]
    american = "nyse american" in lowered
    return {"names": names, "eligible_name_found": bool(eligible) or american, "nyse_american": american,
            "unrecognised_only": bool(names) and not (eligible or american)}
