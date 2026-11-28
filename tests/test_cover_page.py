"""Tests for the 10-K cover-page reader. The sentences below are real wordings from the five audited 10-K filings
(Apple, Microsoft, NVIDIA, Vertiv, Alphabet), plus the two error patterns the SEC described in July 2025."""

import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import cover_page as cp  # noqa: E402

AAPL = ("Indicate by check mark whether the Registrant is a shell company (as defined in Rule 12b-2 of the Act). Yes ☐ No ☒ "
        "The aggregate market value of the voting and non-voting stock held by non-affiliates of the Registrant, as of March 27, 2026, "
        "the last business day of the Registrant’s most recently completed second fiscal quarter, was approximately $ 3,647,099,000,000 . "
        "Solely for purposes of this disclosure, shares held by executive officers have been excluded.")
MSFT = ("Yes ☐ No ☒ As of December 31, 2025, the aggregate market value of the registrant’s common stock held by non-affiliates of the "
        "registrant was $ 3.6 trillion based on the closing sale price as reported on the NASDAQ. As of July 23, 2026, there were "
        "7,425,545,491 shares of common stock outstanding.")
NVDA = ("The aggregate market value of the voting stock held by non-affiliates of the registrant as of July 25, 2025 was approximately "
        "$ 4.0 trillion (based on the closing sales price on the Nasdaq on July 25, 2025). This calculation excludes 1.0 billion shares.")
VRT = ("The aggregate market value of Common Shares held by non-affiliates as of June 30, 2025 (the last business day of the most "
       "recently completed second quarter) was approximately $ 48,225,235,174 As of February 9, 2026, there were 382,598,464 shares.")
GOOGL = ("As of June 30, 2025, the aggregate market value of shares held by non-affiliates of the registrant (based upon the closing "
         "sale prices on the Nasdaq Global Select Market on June 30, 2025) was approximately $ 1.9 trillion.")
REGISTERED = ("Securities registered pursuant to Section 12(b) of the Act: Title of each class Trading symbol(s) Name of each exchange "
              "on which registered Common Stock, $0.00001 par value NVDA The Nasdaq Stock Market LLC Securities registered pursuant to "
              "Section 12(g) of the Act: None")


@pytest.mark.parametrize("text,value,when", [
    (AAPL, 3_647_099_000_000, date(2026, 3, 27)),   # exact dollars; date AFTER the phrase
    (MSFT, 3_600_000_000_000, date(2025, 12, 31)),  # unit word; date BEFORE the phrase; a second date later must be ignored
    (NVDA, 4_000_000_000_000, date(2025, 7, 25)),
    (VRT, 48_225_235_174, date(2025, 6, 30)),
    (GOOGL, 1_900_000_000_000, date(2025, 6, 30)),
])
def test_real_cover_wordings_are_read_correctly(text, value, when):
    cover = cp.parse_cover(text)
    assert cover.value == pytest.approx(value) and cover.measured == when


def test_matching_value_and_date_are_verified():
    cover = cp.parse_cover(AAPL)
    assert cp.verify_float(3_647_099_000_000, date(2026, 3, 27), cover).status == "VERIFIED"


def test_rounded_cover_figures_are_compared_at_the_precision_the_cover_states():
    cover = cp.parse_cover(MSFT)  # "$ 3.6 trillion" means anything within 0.05 trillion
    assert cp.verify_float(3_620_000_000_000, date(2025, 12, 31), cover).status == "VERIFIED"
    assert cp.verify_float(3_700_000_000_000, date(2025, 12, 31), cover).status == "VALUE_MISMATCH"


def test_SEC_SCALING_ERROR_pattern_is_detected():
    # The SEC's example: the cover said $78 million; the structured data said 78.
    cover = cp.parse_cover("The aggregate market value held by non-affiliates as of June 30, 2025 was $78 million.")
    result = cp.verify_float(78.0, date(2025, 6, 30), cover)
    assert result.status == "VALUE_MISMATCH" and "SCALING" in result.detail
    # and the opposite direction (tagged in thousands too large)
    assert "SCALING" in cp.verify_float(78_000_000_000.0, date(2025, 6, 30), cover).detail


def test_SEC_MEASUREMENT_DATE_error_pattern_is_detected_and_not_silently_trusted():
    # tagged with the fiscal year-end (Dec 31) although the cover says the second-quarter end (June 30)
    cover = cp.parse_cover(GOOGL)
    result = cp.verify_float(1_900_000_000_000, date(2025, 12, 31), cover)
    assert result.status == "VERIFIED_DATE_CORRECTED" and result.cover_date == date(2025, 6, 30)


def test_a_cover_without_a_readable_amount_or_date_is_UNPARSED_not_guessed():
    for text in ("The aggregate market value cannot be determined because there is no market for the shares.",
                 "no relevant sentence at all", "The aggregate market value was $ 5 million."):  # amount but no date
        assert cp.verify_float(5e6, date(2025, 6, 30), cp.parse_cover(text)).status == "UNPARSED"


def test_shell_company_check_box():
    assert cp.parse_cover("whether the registrant is a shell company (as defined in Rule 12b-2). Yes ☒ No ☐").shell is True
    assert cp.parse_cover("whether the registrant is a shell company (as defined in Rule 12b-2 of the Act). Yes ☐ No ☒").shell is False
    assert cp.parse_cover("shell company Yes ☐ No ☐").shell is None


def test_registered_security_class():
    assert cp.parse_cover(REGISTERED).common is True
    only_other = ("Securities registered pursuant to Section 12(b) of the Act: Title of each class Trading Symbol Exchange "
                  "6.5% Series A Cumulative Preferred Stock ABCPR NYSE Warrants to purchase shares ABCW NYSE "
                  "Securities registered pursuant to Section 12(g) of the Act: None")
    assert cp.parse_cover(only_other).common is False
    assert cp.parse_cover("no registration table here").common is None
    units_and_common = ("Securities registered pursuant to Section 12(b): Units ABC.U Class A common stock ABC Warrants ABC.W "
                        "Securities registered pursuant to Section 12(g): None")
    assert cp.parse_cover(units_and_common).common is True


def test_html_is_converted_to_plain_text():
    text = cp.html_to_text("<html><body><p>The&nbsp;aggregate <b>market</b> value</p><script>x=1</script></body></html>")
    assert text == " The aggregate market value " or text.strip() == "The aggregate market value"
