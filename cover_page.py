"""Read the cover page of a 10-K and check the structured public-float data against what the company actually wrote.

WHY (the SEC's July 2025 notice on public-float tagging errors)
---------------------------------------------------------------
The SEC found two recurring errors in the structured (XBRL) public-float data:
  * SCALING errors: a cover page says "$78 million" but the tagged value is 78.
  * MEASUREMENT-DATE errors: the float is tagged with the fiscal-year-end date, although the cover page says it was
    measured on the last business day of the second fiscal quarter.
Matching one structured source against another (frames vs company facts) cannot find these: both carry the same tag.
This module reads the human-readable cover page, which is the actual disclosure.

It also reads two other cover-page facts needed for eligibility: the "shell company" check box, and the class of
security registered under Section 12(b) (we want common stock, not only preferred shares, units, warrants or notes).

Cover pages are written many ways. Real examples handled (from our own five audited 10-Ks):
    "was approximately $ 3,647,099,000,000 ."     exact dollars
    "was $ 3.6 trillion based on the closing ..."  rounded, with a unit word
    "As of December 31, 2025, the aggregate market value ..."   date BEFORE the amount
    "as of June 30, 2025 (the last business day ...) was approximately $ 48,225,235,174"   date AFTER the phrase
"""

import html
import re
from dataclasses import dataclass
from datetime import date
from typing import Optional

MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november",
     "december"], start=1)}
DATE_RE = re.compile(r"\b(" + "|".join(m.capitalize() for m in MONTHS) + r")\s+(\d{1,2}),?\s+(\d{4})\b", re.I)
AMOUNT_RE = re.compile(r"\$\s*([0-9][0-9,]*(?:\.[0-9]+)?)\s*(trillion|billion|million|thousand)?", re.I)
UNITS = {"trillion": 1e12, "billion": 1e9, "million": 1e6, "thousand": 1e3, None: 1.0}
COMMON_RE = re.compile(r"\b(common\s+(?:stock|shares)|ordinary\s+shares|class\s+[a-z]\s+common)", re.I)
# Non-US-style wording: "Shares, $0.10 par value" is the company's ordinary share class. Preferred/preference shares do NOT count.
PLAIN_SHARES_RE = re.compile(r"(?<!preferred\s)(?<!preference\s)\b(?:registered\s+)?shares,\s*(?:\$|US\$|CHF\s*)?[0-9.]+\s+(?:nominal|par)\s+value", re.I)
# Some covers lose the dollar sign: "...of the registrant was 972,141,875 ." Accepted only as a fallback, and flagged (see Cover.bare)
BARE_AMOUNT_RE = re.compile(r"\b(?:was|were|is|of)\s+(?:approximately\s+)?([0-9]{1,3}(?:,[0-9]{3})+)(?![0-9,])", re.I)
# Some filers' HTML splits words with stray spaces ("aggregate marke t value"): allow one optional space inside each word
def _loose(word: str) -> str:
    return r"\s?".join(word)


# "aggregate market value", and the variant "aggregate quoted market price" (Deere)
AGGREGATE_RE = re.compile(_loose("aggregate") + r"\s+(?:" + _loose("quoted") + r"\s+)?" + _loose("market") + r"\s+(?:" + _loose("value")
                          + "|" + _loose("price") + ")", re.I)
SECOND_QUARTER_RE = re.compile(r"last\s+business\s+day\s+of\s+(?:the\s+)?(?:registrant.s\s+)?(?:most\s+recently\s+completed\s+)?"
                               r"second\s+(?:fiscal\s+)?quarter", re.I)
PER_SHARE_RE = re.compile(r"\s*(?:per\s+(?:common\s+)?share|a\s+share|/\s*share)\b", re.I)
MARK = "☒☐☑□xXoO✓✔"  # check boxes appear as symbols, or as plain letters in some filings: "Yes o No x"
CHECKED = "☒☑xX✓✔"
NOT_COMMON_HINT_RE = re.compile(r"\b(preferred|preference|notes?|warrants?|units?|debentures?|depositary)\b", re.I)


def html_to_text(raw: str) -> str:
    raw = re.sub(r"<(script|style)\b.*?</\1>", " ", raw, flags=re.S | re.I)
    text = html.unescape(re.sub(r"<[^>]+>", " ", raw)).replace("\xa0", " ")
    text = re.sub("[\u200b\u200c\u200d\ufeff]", " ", text)  # zero-width characters some filers put between cells
    return re.sub(r"\s+", " ", text)


@dataclass
class Cover:
    value: Optional[float] = None  # the float in US dollars, exactly as the cover states it
    value_text: str = ""
    precision: Optional[float] = None  # the smallest unit the cover states (1 for exact dollars, 1e11 for "4.0 trillion")
    measured: Optional[date] = None
    shell: Optional[bool] = None  # True / False from the check box, None if it could not be read
    security_titles: str = ""
    second_quarter_phrase: bool = False  # the cover names the measurement day ("last business day of the second fiscal quarter") but gives no date
    bare: bool = False  # True when the amount was read without a "$" sign: weaker evidence, never used to EXCLUDE a company
    common: Optional[bool] = None  # True = a common-stock class is registered; False = only other classes; None = unknown


def _parse_date(match: "re.Match") -> Optional[date]:
    try:
        return date(int(match.group(3)), MONTHS[match.group(1).lower()], int(match.group(2)))
    except ValueError:
        return None


def parse_cover(text: str) -> Cover:
    cover = Cover()
    phrase = AGGREGATE_RE.search(text)
    if phrase:
        window_start = max(0, phrase.start() - 150)
        # a per-share price ("$0.79 per share") is the stock price, not the float: skip it
        amount = next((a for a in AMOUNT_RE.finditer(text, phrase.start(), phrase.start() + 1200)
                       if not PER_SHARE_RE.match(text, a.end())), None)
        bare = None if amount else BARE_AMOUNT_RE.search(text, phrase.start(), phrase.start() + 1200)
        if bare:
            cover.value, cover.precision, cover.bare = float(bare.group(1).replace(",", "")), 1.0, True
            cover.value_text = bare.group(1)
            for _, m in sorted([(abs(m.start() - phrase.start()), m) for m in DATE_RE.finditer(text, window_start, bare.end() + 250)],
                               key=lambda c: c[0]):
                parsed = _parse_date(m)
                if parsed:
                    cover.measured = parsed
                    break
        if amount:
            number, unit = amount.group(1), (amount.group(2) or "").lower() or None
            decimals = len(number.split(".")[1]) if "." in number else 0
            cover.value = float(number.replace(",", "")) * UNITS[unit]
            cover.precision = UNITS[unit] * (10 ** -decimals)
            cover.value_text = amount.group(0).strip()
            candidates = [(abs(m.start() - phrase.start()), m) for m in DATE_RE.finditer(text, window_start, amount.end() + 250)]
            for _, m in sorted(candidates, key=lambda c: c[0]):
                parsed = _parse_date(m)
                if parsed:
                    cover.measured = parsed
                    break
    if phrase and cover.value is not None and cover.measured is None:
        cover.second_quarter_phrase = bool(SECOND_QUARTER_RE.search(text, max(0, phrase.start() - 50), phrase.start() + 1200))
    shell = re.search(r"shell\s+company[^☒☐☑□]{0,200}?Yes\s*([" + MARK + r"])\s*No\s*([" + MARK + r"])(?![A-Za-z])", text, re.I)
    if shell:
        yes_checked, no_checked = shell.group(1) in CHECKED, shell.group(2) in CHECKED
        cover.shell = True if yes_checked and not no_checked else (False if no_checked and not yes_checked else None)
    block_start = re.search(r"Securities\s+registered\s+(?:pursuant\s+to|under)\s+Section\s+12\(b\)", text, re.I)
    if block_start:
        block = text[block_start.end(): block_start.end() + 900]
        end = re.search(r"Section\s+12\(g\)", block, re.I)
        block = block[: end.start()] if end else block
        cover.security_titles = block.strip()[:400]
        cover.common = True if (COMMON_RE.search(block) or PLAIN_SHARES_RE.search(block)) else (False if NOT_COMMON_HINT_RE.search(block) else None)
    return cover


@dataclass
class FloatVerification:
    status: str  # VERIFIED | VERIFIED_DATE_CORRECTED | VERIFIED_DATE_DERIVED | VALUE_MISMATCH | UNPARSED
    detail: str = ""
    cover_value: Optional[float] = None
    cover_date: Optional[date] = None


def second_quarter_last_business_day(fiscal_year_end: str, tag_end: date) -> Optional[date]:
    """The last weekday of the fiscal Q2 month, derived from the company's fiscal year end ("1031" = October 31) in tag_end's year.
    Holidays are ignored, so on a holiday it can differ from the true date: then nothing is confirmed (never a wrong confirmation)."""
    try:
        month = (int(fiscal_year_end[:2]) + 6 - 1) % 12 + 1
    except (ValueError, TypeError):
        return None
    year = tag_end.year
    day = date(year + (month == 12), month % 12 + 1, 1).toordinal() - 1  # last day of that month
    result = date.fromordinal(day)
    while result.weekday() >= 5:
        result = date.fromordinal(result.toordinal() - 1)
    return result


def verify_float(tag_value: float, tag_end: date, cover: Cover, rel_tol: float = 0.001,
                 derived_date: Optional[date] = None) -> FloatVerification:
    """Compare the tagged float and date with the cover page. Never substitutes either value for the other."""
    if (cover.value is not None and cover.measured is None and cover.second_quarter_phrase and not cover.bare
            and derived_date is not None and derived_date == tag_end
            and abs(tag_value - cover.value) <= max(0.5 * (cover.precision or 1.0), rel_tol * cover.value)):
        # The cover names the day but not the date. The value matches, and the date computed from the fiscal year end equals the tagged date.
        # This can only CONFIRM the tagged date (never correct it), and it is recorded as its own, weaker status.
        return FloatVerification("VERIFIED_DATE_DERIVED", f"value matches; the cover says 'last business day of the second fiscal quarter' "
                                 f"without a date; derived from the fiscal year end: {derived_date}, equal to the tagged date",
                                 cover.value, derived_date)
    if cover.value is None or cover.measured is None:
        return FloatVerification("UNPARSED", "the cover page amount or its date could not be read", cover.value, cover.measured)
    tolerance = max(0.5 * (cover.precision or 1.0), rel_tol * cover.value)
    if abs(tag_value - cover.value) > tolerance and cover.bare:
        # without a "$" sign the unit is not certain (dollars? thousands?): a disagreement is not enough to exclude. Stop and look.
        return FloatVerification("UNPARSED", f"the cover amount {cover.value_text} has no $ sign and differs from the tagged "
                                 f"{tag_value:,.0f}; unit uncertain", cover.value, cover.measured)
    if abs(tag_value - cover.value) > tolerance:
        ratio = tag_value / cover.value if cover.value else float("inf")
        scale = " (looks like a SCALING error: off by a power of 1,000)" if any(
            abs(ratio / (1000.0 ** k) - 1) < 0.02 for k in (-3, -2, -1, 1, 2, 3)) else ""
        return FloatVerification("VALUE_MISMATCH", f"tagged {tag_value:,.0f} but the cover states {cover.value_text}{scale}",
                                 cover.value, cover.measured)
    if cover.measured != tag_end:
        return FloatVerification("VERIFIED_DATE_CORRECTED",
                                 f"value matches; the cover date {cover.measured} differs from the tagged date {tag_end}",
                                 cover.value, cover.measured)
    return FloatVerification("VERIFIED", "value and date match the cover page", cover.value, cover.measured)
