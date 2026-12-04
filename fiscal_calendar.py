"""A company's fiscal calendar, built from ITS OWN filings, and the identity of a period (M3.1; docs/M3_METHODOLOGY.md section 2).

A duration window can only REJECT a fact (an implausible length). What ESTABLISHES which quarter a fact is, is the calendar:
  * fiscal years  = the annual facts of the company's 10-Ks (350-380 days), each corroborated by a 10-K's report date;
  * quarter ends  = the report dates of the company's 10-Qs, assigned to slot 1, 2 or 3 by their position inside the fiscal year;
  * a fact's end must equal a calendar end (+-3 days) AND its start must equal the fiscal-year start (cumulative shapes) or the previous quarter end + 1 day (discrete shapes).
The SEC's `fy` / `fp` labels are not used at all.
"""

from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Dict, List, Optional, Tuple

import annual_extract as AE

DATE_TOLERANCE = 3
SLOT_DRIFT_DAYS = 21           # 52/53-week drift allowed when a 10-Q end is assigned to a slot
WINDOWS = {"Q": (77, 105), "H1": (161, 203), "M9": (245, 294), "FY": (350, 380)}   # days from start to end (11-15, 23-29, 35-42 weeks, a year)

# shapes a fact can have
Q, H1, M9, FY, INSTANT = "Q", "H1", "M9", "FY", "INSTANT"


def d(text: str) -> Optional[date]:
    return AE.parse_day(text)


def near(a: date, b: date, days: int = DATE_TOLERANCE) -> bool:
    return abs((a - b).days) <= days


@dataclass
class FiscalYear:
    start: date
    end: date                         # the fiscal year end (expected, when the year is still open)
    closed: bool                      # a 10-K for this year is visible
    quarter_ends: Dict[int, date] = field(default_factory=dict)   # slot 1..3 -> a 10-Q's period end
    flags: List[str] = field(default_factory=list)

    @property
    def label_year(self) -> int:
        return self.end.year

    def end_of(self, slot: int) -> Optional[date]:
        return self.end if slot == 4 else self.quarter_ends.get(slot)

    def start_of(self, slot: int) -> Optional[date]:
        if slot == 1:
            return self.start
        previous = self.end_of(slot - 1)
        return previous + timedelta(days=1) if previous else None


@dataclass(frozen=True)
class PeriodId:
    """Where a fact sits in the company's calendar. For discrete quarters `slot` is 1-4 and shape Q; for cumulative shapes `slot` is the quarter it ends in."""
    shape: str
    fiscal_year_end: date
    slot: int


@dataclass
class Calendar:
    cik10: str
    years: List[FiscalYear]
    flags: List[str]                  # company-level: CALENDAR_BREAK, FY_START_CONFLICT, ...
    ambiguous_quarter_ends: List[date] = field(default_factory=list)

    def year_of_end(self, moment: date) -> Optional[Tuple[FiscalYear, int]]:
        for year in self.years:
            for slot in (1, 2, 3, 4):
                end = year.end_of(slot)
                if end and near(moment, end):
                    return year, slot
        return None

    def classify(self, start: Optional[date], end: date) -> Optional[PeriodId]:
        """The identity of a duration fact (start given) or an instant (start None); None = PERIOD_UNCLASSIFIED / not on this calendar."""
        located = self.year_of_end(end)
        if located is None:
            return None
        year, slot = located
        if start is None:
            return PeriodId(INSTANT, year.end, slot) if end == year.end_of(slot) else None
        days = (end - start).days
        first = near(start, year.start)
        previous = year.end_of(slot - 1) if slot > 1 else None
        discrete = previous is not None and near(start, previous + timedelta(days=1))
        lo, hi = WINDOWS[Q]
        if slot == 1:
            return PeriodId(Q, year.end, 1) if first and lo <= days <= hi else None
        if slot == 4:
            if first and WINDOWS[FY][0] <= days <= WINDOWS[FY][1]:
                return PeriodId(FY, year.end, 4)
            return PeriodId(Q, year.end, 4) if discrete and lo <= days <= hi else None
        if discrete and lo <= days <= hi:
            return PeriodId(Q, year.end, slot)
        shape = H1 if slot == 2 else M9
        return PeriodId(shape, year.end, slot) if first and WINDOWS[shape][0] <= days <= WINDOWS[shape][1] else None

    def year_for_end(self, year_end: date) -> Optional[FiscalYear]:
        return next((y for y in self.years if y.end == year_end), None)

    def previous_year(self, year: FiscalYear) -> Optional[FiscalYear]:
        index = self.years.index(year)
        return self.years[index - 1] if index else None

    def contiguous(self, earlier: FiscalYear, later: FiscalYear) -> bool:
        return near(earlier.end + timedelta(days=1), later.start)


def _report_dates(view: AE.CompanyView, prefix: str, exclude_amendments: bool = False) -> List[date]:
    out = set()
    for f in view.filings:
        if f["form"].startswith(prefix) and not (exclude_amendments and f["form"].endswith("/A")):
            day = d(f.get("report_date", ""))
            if day:
                out.add(day)
    return sorted(out)


def expected_year_end(closed_years: List[FiscalYear]) -> date:
    """Where an OPEN fiscal year will end: the same month and day next year when the company's year ends have kept one calendar date, otherwise (a 52/53-week
    calendar) 52 weeks after the last year end. An estimate used only for labelling an open year and for the next expected filing; it is never used as an identity."""
    last = closed_years[-1]
    same_date = len(closed_years) < 2 or (closed_years[-2].end.month, closed_years[-2].end.day) == (last.end.month, last.end.day)
    if same_date:
        try:
            return last.end.replace(year=last.end.year + 1)
        except ValueError:                                   # 29 February
            return date(last.end.year + 1, 2, 28)
    return last.end + timedelta(days=364)


def build_calendar(view: AE.CompanyView) -> Calendar:
    flags: List[str] = []
    # quarter slots are anchored on ORIGINAL 10-Qs only: an amendment one day off its original would otherwise compete for the slot and erase it (Codex cycle 3);
    # the amendment's facts are still used where they belong
    k_dates, q_dates = _report_dates(view, "10-K"), _report_dates(view, "10-Q", exclude_amendments=True)
    # fiscal years from annual facts of any concept, corroborated by a 10-K report date
    starts: Dict[date, Counter] = {}
    for f in view.facts:
        if f.start is not None and f.form.startswith("10-K") and 350 <= (f.end - f.start).days <= 380:
            starts.setdefault(f.end, Counter())[f.start] += 1
    years: List[FiscalYear] = []
    for end in sorted(starts):
        if not any(near(end, k) for k in k_dates):
            flags.append(f"FY_UNCORROBORATED:{end}")
            continue
        counts = starts[end].most_common()
        if len(counts) > 1 and counts[0][1] == counts[1][1]:
            flags.append(f"FY_START_CONFLICT:{end}")
            continue
        years.append(FiscalYear(counts[0][0], end, True))
    for earlier, later in zip(years, years[1:]):
        if not near(earlier.end + timedelta(days=1), later.start):
            flags.append(f"CALENDAR_BREAK:{earlier.end}")
            later.flags.append("CALENDAR_BREAK")
    # an open year: 10-Qs after the last closed year
    if years:
        last = years[-1]
        after = [q for q in q_dates if q > last.end + timedelta(days=DATE_TOLERANCE)]
        if after:
            years.append(FiscalYear(last.end + timedelta(days=1), expected_year_end(years), False))
    ambiguous: List[date] = []
    for year in years:
        length = ((year.end - year.start).days + 1) / 4.0
        slots: Dict[int, List[date]] = {}
        for q in q_dates:
            if year.start < q < year.end - timedelta(days=DATE_TOLERANCE):
                slot = round(((q - year.start).days + 1) / length)
                if slot in (1, 2, 3) and abs((q - (year.start + timedelta(days=slot * length))).days) <= SLOT_DRIFT_DAYS:
                    slots.setdefault(slot, []).append(q)
                else:
                    ambiguous.append(q)
                    year.flags.append(f"CALENDAR_AMBIGUOUS:{q}")
        for slot, found in slots.items():
            if len(found) == 1:
                year.quarter_ends[slot] = found[0]
            else:
                ambiguous += found
                year.flags.append(f"CALENDAR_AMBIGUOUS:slot{slot}")
    if not years:
        flags.append("FISCAL_CALENDAR_UNKNOWN")
    return Calendar(view.cik10, years, flags, ambiguous)
