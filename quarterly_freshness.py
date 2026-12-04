"""Quarterly freshness (policy FP-2): is a company's data current, and if not, WHY (M3.5; docs/M3_METHODOLOGY.md section 6).

Layers, kept apart so a person can tell what happened:
  STALE_FILINGS             backstop: the latest periodic filing was accepted more than `max_filing_gap_days` ago;
  FILING_OVERDUE            an expected periodic filing, from the company's OWN fiscal calendar, is past its statutory outer deadline (extended by an NT notice) and not filed:
                            a real-world event, not a data problem of ours;
  COMPANY_DEREGISTERED      a deregistration / delisting notice after the latest periodic filing: not "overdue", but flagged;
  INGESTION_FACTS_MISSING   a filing is in the filing list but the SEC company facts hold no facts for it after the grace period: an SEC-side lag;
  QUARTER_REVENUE_MISSING / QUARTER_REVENUE_AMBIGUOUS / QUARTER_REVENUE_UNVERIFIED
                            facts for the filing exist but the required metric is absent, ambiguous, or (latest filing only) a rule pick no income statement has confirmed.
  QUARTER_PERIOD_UNRESOLVED facts for the filing exist but its period is not on the company's fiscal calendar (for example two report dates compete for one quarter), so
                            the quarter cannot be published: the company is not CURRENT (fail closed; before 2026-12-04 such a filing was skipped silently).
Our own polling failures stay company states in the pipeline gate (FAILED, STALE, PENDING_FACTS) and are never mixed with these.
`LATE_FOR_CATEGORY` (the stricter accelerated-filer deadline, inferred from the public float), `HISTORIC_FACTS_GAP` and `OLDER_REVENUE_GAP` (gaps in filings older than
`blocking_window_days`) are information only: an old gap is recorded, it does not block.
Every company gets a currentness status; only CURRENT means current.
"""

import json
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from statistics import median
from typing import Any, Dict, List, Optional, Set, Tuple

import annual_extract as AE
import fiscal_calendar as FC
import ledger_scope

CURRENT, LAGGING, OVERDUE, STALE, DEREGISTERED = "CURRENT", "LAGGING", "OVERDUE", "STALE", "DEREGISTERED"
PRIORITY = (DEREGISTERED, OVERDUE, STALE, LAGGING)
DEREGISTRATION_FORMS = ("25", "25-NSE", "15-12B", "15-12G", "15-15D", "15F-12B", "15F-12G")
BLOCKING = ("STALE_FILINGS", "FILING_OVERDUE", "COMPANY_DEREGISTERED", "INGESTION_FACTS_MISSING", "QUARTER_REVENUE_MISSING", "QUARTER_REVENUE_AMBIGUOUS",
            "QUARTER_REVENUE_UNVERIFIED", "QUARTER_REVENUE_STATEMENT_CONFLICT", "QUARTER_PERIOD_UNRESOLVED")


@dataclass(frozen=True)
class QuarterlyFreshnessPolicy:
    policy_id: str = "FP-2"
    required_metrics: Tuple[str, ...] = ("revenue",)
    max_filing_gap_days: int = 150
    lag_grace_days: int = 14
    statutory_days_10q: int = 45
    statutory_days_10k: int = 90
    nt_extension_days_10q: int = 5
    nt_extension_days_10k: int = 15
    deadline_slack_days: int = 3
    default_period_days: int = 91
    blocking_window_days: int = 150         # issues about a filing block only while it is this recent; older gaps are recorded as information, never blocking

    @staticmethod
    def load(path: Path) -> "QuarterlyFreshnessPolicy":
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        known = {k: raw[k] for k in QuarterlyFreshnessPolicy.__dataclass_fields__ if k in raw}
        if "required_metrics" in known:
            known["required_metrics"] = tuple(known["required_metrics"])
        return QuarterlyFreshnessPolicy(**known)


@dataclass
class CompanyFreshness:
    cik10: str
    ticker: str
    as_of: datetime
    status: str
    issues: List[Tuple[str, str]] = field(default_factory=list)       # (blocking code, detail)
    info: List[Tuple[str, str]] = field(default_factory=list)         # informational codes (never block)
    last_filing_accepted: Optional[datetime] = None
    last_filing_age_days: Optional[int] = None
    expected_next_period_end: Optional[date] = None
    statutory_outer_deadline: Optional[date] = None

    @property
    def current(self) -> bool:
        return self.status == CURRENT


def _periodic(view: AE.CompanyView) -> List[Dict[str, str]]:
    return [f for f in view.filings if f["form"].startswith(("10-K", "10-Q")) and f.get("_accepted")]


def _parse_utc(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def _accepted(f: Dict[str, str]) -> datetime:
    return _parse_utc(f["_accepted"])


def typical_gap_days(report_dates: List[date], default: int) -> int:
    gaps = [(b - a).days for a, b in zip(report_dates, report_dates[1:]) if 60 <= (b - a).days <= 130]
    return int(round(median(gaps[-8:]))) if gaps else default


def category_days(public_float: Optional[float], kind: str) -> Optional[int]:
    """Large accelerated filers (float >= $700M): 40 days (10-Q) / 60 days (10-K); accelerated (>= $75M): 40 / 75. Otherwise the lenient schedule: None (no extra information)."""
    if public_float is None:
        return None
    if public_float >= 700e6:
        return 40 if kind == "10-Q" else 60
    if public_float >= 75e6:
        return 40 if kind == "10-Q" else 75
    return None


def assess_company(view: AE.CompanyView, ticker: str, calendar: FC.Calendar, policy: QuarterlyFreshnessPolicy, accns_with_facts: Set[str],
                   revenue_status: Dict[date, str], public_float: Optional[float] = None) -> CompanyFreshness:
    as_of = view.as_of.at
    out = CompanyFreshness(view.cik10, ticker, as_of, CURRENT)
    periodic = _periodic(view)
    if not periodic:
        out.issues.append(("STALE_FILINGS", "no periodic filing is visible at the as-of moment"))
        out.status = STALE
        return out
    latest = max(periodic, key=lambda f: (f["_accepted"], f["accession_number"]))
    out.last_filing_accepted = _accepted(latest)
    out.last_filing_age_days = (as_of - out.last_filing_accepted).days
    # deregistration after the latest periodic filing
    notices = [f for f in view.filings if f["form"] in DEREGISTRATION_FORMS and f.get("_accepted") and f["_accepted"] > latest["_accepted"]]
    if notices:
        out.issues.append(("COMPANY_DEREGISTERED", f"{notices[0]['form']} accepted {notices[0]['_accepted']}"))
    elif out.last_filing_age_days > policy.max_filing_gap_days:
        out.issues.append(("STALE_FILINGS", f"the latest periodic filing was accepted {out.last_filing_age_days} days ago (limit {policy.max_filing_gap_days})"))
    # expected next periodic filing, from the company's own calendar
    originals = sorted({AE.parse_day(f.get("report_date", "")) for f in periodic if not f["form"].endswith("/A") and AE.parse_day(f.get("report_date", ""))})
    if originals and not notices:
        last_end = originals[-1]
        located = calendar.year_of_end(last_end)
        gap = typical_gap_days(originals, policy.default_period_days)
        if located is not None and located[1] == 3:
            next_end, kind = located[0].end, "10-K"               # after the third quarter the next periodic report is the annual report
        elif located is None:
            next_end, kind = last_end + timedelta(days=gap), "10-K"   # the calendar does not tell which report is next: use the more lenient 90-day schedule
        else:
            next_end, kind = last_end + timedelta(days=gap), "10-Q"   # after a first or second quarter, or after the annual report
        base = policy.statutory_days_10k if kind == "10-K" else policy.statutory_days_10q
        nt_form = "NT 10-K" if kind == "10-K" else "NT 10-Q"
        nt = any(f["form"].startswith(nt_form) and f.get("_accepted") and _accepted(f).date() > next_end for f in view.filings)
        extension = (policy.nt_extension_days_10k if kind == "10-K" else policy.nt_extension_days_10q) if nt else 0
        deadline = next_end + timedelta(days=base + extension + policy.deadline_slack_days)
        out.expected_next_period_end, out.statutory_outer_deadline = next_end, deadline
        if as_of.date() > deadline:
            out.issues.append(("FILING_OVERDUE", f"expected a {kind} for the period ending about {next_end}; the statutory outer deadline {deadline} has passed"
                                                 + (" (an NT notice extended it)" if nt else "")))
        else:
            days = category_days(public_float, kind)
            if days is not None and as_of.date() > next_end + timedelta(days=days + policy.deadline_slack_days):
                out.info.append(("LATE_FOR_CATEGORY", f"past the {days}-day deadline of its inferred filer category (informational)"))
    # facts for the filings that are in the list
    for f in periodic:
        accepted = _accepted(f)
        age = (as_of - accepted).days
        if f["form"].endswith("/A") or f.get("is_xbrl") not in ("1", 1) or age <= policy.lag_grace_days:
            continue
        recent = age <= policy.blocking_window_days
        bucket = out.issues if recent else out.info
        if f["accession_number"] not in accns_with_facts:
            bucket.append(("INGESTION_FACTS_MISSING" if recent else "HISTORIC_FACTS_GAP",
                           f"{f['form']} {f['accession_number']} (period {f.get('report_date', '')}) was accepted {age} days ago; the SEC facts hold none of its facts"))
            continue
        period = AE.parse_day(f.get("report_date", ""))
        if "revenue" in policy.required_metrics and period is None:      # FAIL CLOSED: no usable report date, so no period can be published for it
            bucket.append(("QUARTER_PERIOD_UNRESOLVED" if recent else "OLDER_REVENUE_GAP",
                           f"{f['form']} {f['accession_number']}: the filing list gives no usable report date ({f.get('report_date', '')!r}), so its quarter cannot be placed"))
            continue
        if "revenue" in policy.required_metrics and period is not None:
            state = revenue_status.get(period)
            if state is None:                      # the report date may differ from the calendar's period end by a few days (52/53-week years)
                near = sorted((abs((end - period).days), end) for end in revenue_status if abs((end - period).days) <= 3)
                state = revenue_status[near[0][1]] if near else None
            if state is None:
                # FAIL CLOSED: a periodic filing with facts whose period is not on the company's calendar (two report dates competing for one quarter, a fiscal
                # transition the calendar could not place) would otherwise vanish from the dataset without a word, and the company would still say CURRENT.
                ambiguous = any(abs((end - period).days) <= 7 for end in getattr(calendar, "ambiguous_quarter_ends", []) or [])
                bucket.append(("QUARTER_PERIOD_UNRESOLVED" if recent else "OLDER_REVENUE_GAP",
                               f"{f['form']} {f['accession_number']} period {period}: the period is not on the fiscal calendar"
                               + (" (two report dates compete for one quarter)" if ambiguous else "") + ", so its revenue cannot be published"))
                continue
            if state.startswith("AMBIGUOUS") or state.startswith("COMPONENT_ONLY"):
                bucket.append(("QUARTER_REVENUE_AMBIGUOUS" if recent else "OLDER_REVENUE_GAP", f"{f['form']} period {period}: {state}"))
            elif state == "TOTAL_REVENUES_CONCEPT" and f["accession_number"] == latest["accession_number"]:
                out.issues.append(("QUARTER_REVENUE_UNVERIFIED", f"newest filing {f['accession_number']}: revenue is a rule pick (Revenues over other concepts); no income statement confirmed it"))
            elif state.startswith("STATEMENT_CONFLICT"):
                bucket.append(("QUARTER_REVENUE_STATEMENT_CONFLICT" if recent else "OLDER_REVENUE_GAP", f"{f['form']} period {period}: the income statement disagrees with the facts"))
            elif state not in ("OK",) and state != "TOTAL_REVENUES_CONCEPT":
                bucket.append(("QUARTER_REVENUE_MISSING" if recent else "OLDER_REVENUE_GAP", f"{f['form']} period {period}: {state}"))
    codes = {c for c, _ in out.issues}
    if "COMPANY_DEREGISTERED" in codes:
        out.status = DEREGISTERED
    elif "FILING_OVERDUE" in codes:
        out.status = OVERDUE
    elif "STALE_FILINGS" in codes:
        out.status = STALE
    elif codes:
        out.status = LAGGING
    return out
