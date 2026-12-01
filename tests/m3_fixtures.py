"""Invented companies for the M3 tests: a CompanyView built straight from filings and facts (no ledger), with explicit fiscal calendars."""

import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import annual_extract as AE  # noqa: E402

UTC = timezone.utc


def dt(day: date, hours: int = 12) -> datetime:
    return datetime(day.year, day.month, day.day, hours, 0, tzinfo=UTC)


def month_end(year: int, month: int) -> date:
    return (date(year + (month == 12), month % 12 + 1, 1) - timedelta(days=1))


def standard_year(fye_year: int, fye_month: int = 12) -> Dict[str, Any]:
    """A calendar-month fiscal year ending at the end of `fye_month` of `fye_year`: start, three quarter ends, end."""
    end = month_end(fye_year, fye_month)
    ends = []
    for k in (9, 6, 3):
        m = fye_month - k
        y = fye_year + (0 if m > 0 else -1)
        ends.append(month_end(y, m if m > 0 else m + 12))
    start = month_end(fye_year - 1, fye_month) + timedelta(days=1)
    return {"start": start, "q": sorted(ends), "end": end}


class Co:
    """Builds a CompanyView. Years are dicts like `standard_year`. `open_slots` = how many 10-Qs of the open (not yet closed) year exist."""

    def __init__(self, years: List[Dict[str, Any]], open_year: Optional[Dict[str, Any]] = None, open_slots: int = 0, as_of: Optional[datetime] = None,
                 k_lag: int = 60, q_lag: int = 35):
        self.years, self.open_year, self.open_slots = years, open_year, open_slots
        self.k_lag, self.q_lag = k_lag, q_lag
        self.facts: List[AE.VisibleFact] = []
        self.filings: List[Dict[str, str]] = []
        self.as_of = as_of or datetime(2030, 1, 1, tzinfo=UTC)
        self.versions: Dict[Tuple, int] = {}
        for y in years:
            self._filing("10-K", y["end"], y["end"] + timedelta(days=k_lag))
            for q in y["q"]:
                self._filing("10-Q", q, q + timedelta(days=q_lag))
        if open_year:
            for q in open_year["q"][:open_slots]:
                self._filing("10-Q", q, q + timedelta(days=q_lag))

    def _filing(self, form: str, report: date, accepted: date, accn: Optional[str] = None, report_override: Optional[str] = None) -> str:
        accn = accn or f"{form}-{report.isoformat()}"
        acc = dt(accepted)
        self.filings.append({"accession_number": accn, "form": form, "filing_date": accepted.isoformat(), "acceptance_datetime": acc.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
                             "report_date": report_override or report.isoformat(), "primary_document": "x.htm", "is_xbrl": "1",
                             "_accepted": acc.strftime("%Y-%m-%dT%H:%M:%SZ"), "_first_seen": "20260101T000000Z", "version_id": accn})
        return accn

    def accepted_of(self, accn: str) -> datetime:
        f = next(f for f in self.filings if f["accession_number"] == accn)
        return datetime.strptime(f["_accepted"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)

    def fact(self, concept: str, start: Optional[date], end: date, val: float, accn: str, form: str, unit: str = "USD", first_seen: str = "20260101T000000Z",
             accepted: Optional[datetime] = None) -> AE.VisibleFact:
        f = AE.VisibleFact(concept, unit, start, end, val, accn, form, "", accepted or self.accepted_of(accn), first_seen, first_seen == "20260101T000000Z")
        self.facts.append(f)
        return f

    # ---- shapes, each attached to the filing that would carry it -------------------------------------------------------------------------
    def year_spec(self, fye_year: int) -> Dict[str, Any]:
        return next(y for y in self.years + ([self.open_year] if self.open_year else []) if y["end"].year == fye_year or y["end"] == fye_year)

    def fy(self, concept: str, y: Dict[str, Any], val: float, unit: str = "USD", accn: Optional[str] = None) -> None:
        self.fact(concept, y["start"], y["end"], val, accn or f"10-K-{y['end'].isoformat()}", "10-K", unit)

    def q(self, concept: str, y: Dict[str, Any], slot: int, val: float, unit: str = "USD", accn: Optional[str] = None) -> None:
        """a discrete 3-month fact of slot 1-3 in that quarter's 10-Q, or slot 4 inside the 10-K"""
        start = y["start"] if slot == 1 else (y["q"][slot - 2] + timedelta(days=1))
        end = y["q"][slot - 1] if slot < 4 else y["end"]
        form, filing_end = ("10-K", y["end"]) if slot == 4 else ("10-Q", end)
        self.fact(concept, start, end, val, accn or f"{form}-{filing_end.isoformat()}", form, unit)

    def ytd(self, concept: str, y: Dict[str, Any], slot: int, val: float, unit: str = "USD", accn: Optional[str] = None) -> None:
        """a cumulative fact from the year start to the end of slot 1-3 (slot 1's cumulative is the quarter), in that 10-Q"""
        end = y["q"][slot - 1]
        self.fact(concept, y["start"], end, val, accn or f"10-Q-{end.isoformat()}", "10-Q", unit)

    def inst(self, concept: str, day: date, val: float, accn: str, form: str, unit: str = "USD") -> None:
        self.fact(concept, None, day, val, accn, form, unit)

    def view(self, cik10: str = "0000000001") -> AE.CompanyView:
        asof = AE.AsOf(self.as_of)
        return AE.CompanyView(cik10, asof, "20260101T000000Z", "20260101T000000Z", list(self.facts), list(self.filings))


def calendar_company(first: int = 2022, last: int = 2025, open_slots: int = 0, fye_month: int = 12) -> Co:
    years = [standard_year(y, fye_month) for y in range(first, last + 1)]
    open_year = standard_year(last + 1, fye_month) if open_slots else None
    return Co(years, open_year, open_slots)
