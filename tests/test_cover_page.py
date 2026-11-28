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


# A REAL cover (Ring Energy's FY2025 10-K, excerpted). Found during the final draw: it uses "registered under" (not "pursuant to"),
# plain letters for the check boxes ("Yes o No x"), and states the per-share price BEFORE the float amount.
RING = ("Securities registered under Section 12(b) of the Exchange Act: Title of Each Class Trading Symbol Name of Each Exchange on Which "
        "Registered Common Stock, par value $0.001 REI NYSE American Securities registered under Section 12(g) of the Exchange Act: None "
        "Indicate by check mark whether the registrant is shell company (as defined in Rule 12b-2 of the Act). Yes o No x "
        "As of June 30, 2025, the aggregate market value of the common voting stock held by non-affiliates of the registrant, based upon "
        "the closing stock price on that day on the NYSE American of $0.79 per share, was $ 155,602,776 . As of March 4, 2026, the "
        "registrant had outstanding 209,395,110 shares of common stock ($0.001 par value).")


def test_real_cover_with_letter_check_boxes_registered_under_wording_and_a_per_share_price():
    cover = cp.parse_cover(RING)
    assert cover.value == 155_602_776 and cover.measured == date(2025, 6, 30)  # the float, not the $0.79 share price
    assert cover.shell is False
    assert cover.common is True
    assert cp.verify_float(155_602_776.0, date(2025, 6, 30), cover).status == "VERIFIED"


def test_letter_check_boxes_are_read_in_both_directions_and_never_guessed():
    assert cp.parse_cover("registrant is a shell company (as defined in Rule 12b-2). Yes x No o").shell is True
    assert cp.parse_cover("registrant is a shell company (as defined in Rule 12b-2). Yes o No x").shell is False
    assert cp.parse_cover("shell company Yes o No o").shell is None   # nothing checked: unknown, not "no"
    assert cp.parse_cover("shell company Yes x No x").shell is None   # both checked: unknown


def test_a_cover_that_only_states_a_per_share_price_is_UNPARSED_not_mistaken_for_the_float():
    cover = cp.parse_cover("As of June 30, 2025, the aggregate market value held by non-affiliates, at $0.79 per share, was not computed.")
    assert cover.value is None
    assert cp.verify_float(155_602_776.0, date(2025, 6, 30), cover).status == "UNPARSED"


# A REAL cover (Neogen FY2026 10-K, excerpted): the dollar sign is missing from the float amount.
NEOGEN = ("Indicate by check mark whether the registrant is a shell company (as defined in Rule 12b-2 of the Act). Yes ☐ No ☒ Based on the "
          "closing sale price on November 30, 2025 the aggregate market value of the voting stock held by non-affiliates of the registrant "
          "was 972,141,875 . For these purposes, the registrant considers its Directors and executive officers to be its only affiliates. "
          "The number of outstanding shares of the registrant's Common Stock was 218,056,016 on June 30, 2026.")


def test_real_cover_without_a_dollar_sign_is_read_and_flagged_as_bare():
    cover = cp.parse_cover(NEOGEN)
    assert cover.value == 972_141_875 and cover.measured == date(2025, 11, 30) and cover.bare is True
    assert cp.verify_float(972_141_875.0, date(2025, 11, 30), cover).status == "VERIFIED"


def test_a_disagreement_on_a_bare_amount_is_UNPARSED_never_an_exclusion():
    cover = cp.parse_cover(NEOGEN)
    result = cp.verify_float(972_141.0, date(2025, 11, 30), cover)  # e.g. the cover might be in thousands: unit not certain
    assert result.status == "UNPARSED"
    assert cp.parse_cover(AAPL).bare is False  # amounts with a $ sign are unaffected


# A REAL cover (Transocean FY2025 10-K, excerpted): the registered class is plain "Shares, $0.10 par value" (a Swiss company),
# with zero-width characters between the table cells.
TRANSOCEAN = ("Securities registered pursuant to Section 12(b) of the Act: ​ ​ ​ Title of each class Trading symbol Name of each "
              "exchange on which registered Shares, $0.10 par value RIG New York Stock Exchange ​ Securities registered pursuant to "
              "Section 12(g) of the Act: None")


def test_plain_shares_registered_class_counts_as_the_ordinary_share_class():
    assert cp.parse_cover(cp.html_to_text(TRANSOCEAN)).common is True


def test_preferred_or_preference_shares_do_not_count_as_common_even_when_worded_like_that():
    only_pref = ("Securities registered pursuant to Section 12(b) of the Act: Title of each class Trading symbol Exchange "
                 "Series A Cumulative Preferred Shares, $0.01 par value ABCPR NYSE Securities registered pursuant to Section 12(g): None")
    assert cp.parse_cover(only_pref).common is False
    only_preference = ("Securities registered pursuant to Section 12(b) of the Act: Title Symbol Exchange 6% Preference Shares, "
                       "$25 par value ABC NYSE Securities registered pursuant to Section 12(g): None")
    assert cp.parse_cover(only_preference).common is False
    mixed = only_pref.replace("Securities registered pursuant to Section 12(g)", "Shares, $0.10 par value ABC NYSE Section 12(g)")
    assert cp.parse_cover(mixed).common is True


# A REAL cover (BorgWarner FY2025 10-K, excerpted): the filer's HTML splits words with stray spaces ("marke t").
BORGWARNER = ("Yes ☐ No ☑ The aggregate marke t value of the voting common stock of the registrant held by stockholders (not including "
              "voting common stock held by directors and executive officers of the registrant) on June 30, 2025 (the last business day of "
              "the most recently completed second fiscal quarter) was approximately $ 7.2 billion. As of January 30, 2026, the registrant "
              "had 207,048,768 shares o f voting common stock outstanding.")


def test_real_cover_with_words_split_by_stray_spaces_is_read():
    cover = cp.parse_cover(BORGWARNER)
    assert cover.value == pytest.approx(7.2e9) and cover.measured == date(2025, 6, 30)


# A REAL cover (Deere FY2025 10-K, excerpted): "aggregate quoted market price" instead of "aggregate market value".
DEERE = ("The aggregate quoted market price of voting stock of the registrant held by non-affiliates at April 25, 2025, was "
         "$ 124,313,866,554 . At November 28, 2025, 270,445,437 shares of common stock, $1 par value, of the registrant were outstanding.")


def test_real_cover_worded_aggregate_quoted_market_price_is_read():
    cover = cp.parse_cover(DEERE)
    assert cover.value == 124_313_866_554 and cover.measured == date(2025, 4, 25)


# A REAL cover (Synopsys FY2025 10-K, excerpted): it names the measurement day but states no calendar date.
SYNOPSYS = ("Yes ☐ No ☒ The aggregate market value of the voting and non-voting common equity held by non-affiliates computed by reference "
            "to the price at which the common equity was last sold as of the last business day of the registrant’s most recently completed "
            "second fiscal quarter was approximately $ 59.3 billion. Aggregate market value excludes an aggregate of approximately 26.0 "
            "million shares of the registrant's common stock, par value of $0.01 per share (Common Stock) held by the registrant’s "
            "executive officers and directors.")


def test_a_cover_that_names_the_day_but_gives_no_date_is_UNPARSED_unless_the_derived_date_confirms_the_tagged_date():
    cover = cp.parse_cover(SYNOPSYS)
    assert cover.value == pytest.approx(59.3e9) and cover.measured is None and cover.second_quarter_phrase is True
    tag = date(2025, 4, 30)
    assert cp.verify_float(59.3e9, tag, cover).status == "UNPARSED"                                   # no derived date offered
    assert cp.verify_float(59.3e9, tag, cover, derived_date=date(2025, 4, 29)).status == "UNPARSED"   # derived date disagrees: nothing confirmed
    derived = cp.verify_float(59.3e9, tag, cover, derived_date=tag)
    assert derived.status == "VERIFIED_DATE_DERIVED" and derived.cover_date == tag
    assert cp.verify_float(40e9, tag, cover, derived_date=tag).status == "UNPARSED"                    # a wrong value is never rescued


def test_a_cover_with_no_date_and_no_second_quarter_wording_is_never_derived():
    cover = cp.parse_cover("The aggregate market value held by non-affiliates was approximately $ 59.3 billion.")
    assert cover.second_quarter_phrase is False
    assert cp.verify_float(59.3e9, date(2025, 4, 30), cover, derived_date=date(2025, 4, 30)).status == "UNPARSED"


def test_second_quarter_last_business_day_from_the_fiscal_year_end():
    assert cp.second_quarter_last_business_day("1031", date(2025, 4, 30)) == date(2025, 4, 30)   # Synopsys: Wednesday
    assert cp.second_quarter_last_business_day("1231", date(2025, 6, 30)) == date(2025, 6, 30)   # calendar-year company
    assert cp.second_quarter_last_business_day("0630", date(2025, 12, 31)) == date(2025, 12, 31) # December: the year does not roll over
    assert cp.second_quarter_last_business_day("0331", date(2025, 9, 30)) == date(2025, 9, 30)
    assert cp.second_quarter_last_business_day("0831", date(2025, 2, 28)) == date(2025, 2, 28)   # Feb 28, 2025 is a Friday
    assert cp.second_quarter_last_business_day("0831", date(2026, 2, 27)) == date(2026, 2, 27)   # Feb 28, 2026 is a Saturday -> Friday 27
    assert cp.second_quarter_last_business_day("", date(2025, 4, 30)) is None
