"""Engineering-universe builder, core logic (milestone M1). Pure functions: no network, no files, easy to test.

WHAT THIS IS
------------
A deterministic, reproducible way to pick a ~100-company ENGINEERING TEST SAMPLE spread across company sizes (by SEC
public float) and industries. It is NOT a statistically representative universe and must not be used for backtesting.
Selection looks only at float, industry and eligibility facts: never at prices, returns or growth.

THE RULES THAT MAKE IT TRUSTWORTHY
----------------------------------
* Everything tunable lives in ONE config file; its hash is recorded in every output.
* Order is decided by SHA-256(seed + CIK), not by any random-number generator, so it does not depend on the Python version.
* Reproducibility depends on FROZEN INPUTS (stored SEC evidence), the config and the seed together, never the seed alone.
* A candidate is either CONFIRMED-excluded (with a reason), ELIGIBLE, or UNRESOLVED (a data problem such as a failed
  download). An unresolved candidate NEVER gets skipped silently: the draw stops at it, because skipping would give a
  different universe than a successful download would have.
* Nothing is estimated. A missing number stays missing and is reported with its own reason code.
"""

import re
import hashlib
import json
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

import cover_page
import financials

# ---------------------------------------------------------------------------------------------------------------
# Reason codes. EXCLUDED_* are confirmed findings; UNRESOLVED_* are data problems that must be fixed, not skipped.
# ---------------------------------------------------------------------------------------------------------------
NO_FLOAT_FOUND = "NO_FLOAT_FOUND"  # no public float in any SEC frame in the look-back window
ZERO_FLOAT = "ZERO_FLOAT"
FLOAT_SCALE_SUSPECT_LOW = "FLOAT_SCALE_SUSPECT_LOW"  # implausibly small: a possible scaling error (SEC notice, July 2025)
FLOAT_SCALE_SUSPECT_HIGH = "FLOAT_SCALE_SUSPECT_HIGH"
FLOAT_DATE_IN_FUTURE = "FLOAT_DATE_IN_FUTURE"
FLOAT_OUTSIDE_BUCKETS = "FLOAT_OUTSIDE_BUCKETS"  # between two configured buckets (only possible if the config leaves a gap)
STALE_FLOAT = "STALE_FLOAT"  # kept distinct from NO_FLOAT_FOUND, as required
BELOW_MIN_FLOAT = "BELOW_MIN_FLOAT"
NO_SUBMISSIONS_RECORD = "NO_SUBMISSIONS_RECORD"
NOT_OPERATING_COMPANY = "NOT_OPERATING_COMPANY"
NO_10K_FILER = "NO_10K_FILER"
EXCHANGE_NOT_ELIGIBLE = "EXCHANGE_NOT_ELIGIBLE"
NO_SIC_CODE = "NO_SIC_CODE"
NO_COMPANYFACTS = "NO_COMPANYFACTS"
REVENUE_NOT_FOUND = "REVENUE_NOT_FOUND"  # no annual revenue under the concept names we know. NOT the same as low revenue
REVENUE_BELOW_FLOOR = "REVENUE_BELOW_FLOOR"
SHORT_HISTORY_TRACK = "SHORT_HISTORY_TRACK"  # fewer completed annual periods than required: goes to the separate track
SHELL_COMPANY_FLAG = "SHELL_COMPANY_FLAG"
NOT_COMMON_STOCK = "NOT_COMMON_STOCK"
FLOAT_COVER_MISMATCH = "FLOAT_COVER_MISMATCH"
STALE_FLOAT_AFTER_COVER_DATE = "STALE_FLOAT_AFTER_COVER_DATE"
# revision r1: confirmed from the company's own filings (see eligibility_filing.py)
REIT_FROM_FILING = "REIT_FROM_FILING"
FINANCIAL_COMPANY_FROM_FILING = "FINANCIAL_COMPANY_FROM_FILING"
UTILITY_FROM_FILING = "UTILITY_FROM_FILING"
SPAC_FROM_FILING = "SPAC_FROM_FILING"
DELISTED_COMMON_STOCK = "DELISTED_COMMON_STOCK"
REGISTRATION_TERMINATED = "REGISTRATION_TERMINATED"
REPORTING_DELINQUENT = "REPORTING_DELINQUENT"

UNRESOLVED_SUBMISSIONS = "UNRESOLVED_SUBMISSIONS_FETCH"
UNRESOLVED_FLOAT_FILING = "UNRESOLVED_FLOAT_FILING_NOT_IN_RECENT_LIST"
UNRESOLVED_COMPANYFACTS = "UNRESOLVED_COMPANYFACTS_FETCH"
UNRESOLVED_COVER = "UNRESOLVED_COVER_PAGE_FETCH"
UNRESOLVED_COVER_UNPARSED = "UNRESOLVED_COVER_PAGE_UNPARSED"
UNRESOLVED_COMMON_STOCK = "UNRESOLVED_COMMON_STOCK_UNVERIFIED"
UNRESOLVED_REVENUE_CONCEPT = "UNRESOLVED_REVENUE_CONCEPT_NOT_RECOGNISED"
UNRESOLVED_REIT_AMBIGUOUS = "UNRESOLVED_REIT_STATUS_AMBIGUOUS"
UNRESOLVED_STATUS_NOTICE = "UNRESOLVED_STATUS_NOTICE_UNREADABLE"
UNRESOLVED_EXCHANGE_NAME = "UNRESOLVED_EXCHANGE_NOT_CONFIRMED_ON_COVER"
UNRESOLVED_FILING_LIST = "UNRESOLVED_FILING_LIST_UNAVAILABLE"

TIER_CURRENT, TIER_AGING, TIER_STALE = "CURRENT", "AGING", "STALE"
TEN_K_FORMS = ("10-K", "10-K/A", "10-KT", "10-K405")


# ---------------------------------------------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------------------------------------------
class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Bucket:
    name: str
    min_usd: float
    max_usd: Optional[float]
    quota: int

    def contains(self, value: float) -> bool:
        return value >= self.min_usd and (self.max_usd is None or value < self.max_usd)


@dataclass(frozen=True)
class Config:
    raw: Dict[str, Any]
    sha256: str
    universe_id: str
    seed: str
    as_of: date
    buckets: Tuple[Bucket, ...]
    current_max_days: int
    aging_max_days: int
    lookback_quarters: int
    plausible_min: float
    plausible_max: float
    cover_tolerance: float
    exchanges: Tuple[str, ...]
    min_periods: int
    min_revenue: float
    excluded_sic: Tuple[Tuple[int, int, str], ...]
    groups: Tuple[Tuple[str, str, Tuple[Tuple[int, int], ...]], ...]
    default_group: str
    manual_resolutions: Dict[str, Dict[str, str]]

    def group_name(self, group_id: str) -> str:
        return next(name for gid, name, _ in self.groups if gid == group_id)

    @property
    def bucket_names(self) -> List[str]:
        return [b.name for b in self.buckets]


def config_hash(raw: Dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(raw, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def parse_config(raw: Dict[str, Any]) -> Config:
    try:
        buckets = tuple(Bucket(b["name"], float(b["min_usd"]), None if b["max_usd"] is None else float(b["max_usd"]),
                               int(b["quota"])) for b in raw["buckets"])
        as_of = date.fromisoformat(raw["as_of_date"])
        f, e = raw["float"], raw["eligibility"]
        groups = tuple((g["id"], g["name"], tuple((int(lo), int(hi)) for lo, hi in g["sic_ranges"])) for g in raw["industry_groups"])
        excluded = tuple((int(r["from"]), int(r["to"]), r["reason"]) for r in raw["excluded_sic_ranges"])
        cfg = Config(raw=raw, sha256=config_hash(raw), universe_id=raw["universe_id"], seed=raw["seed"], as_of=as_of,
                     buckets=buckets, current_max_days=int(f["current_max_days"]), aging_max_days=int(f["aging_max_days"]),
                     lookback_quarters=int(f["frames_lookback_quarters"]), plausible_min=float(f["plausible_min_usd"]),
                     plausible_max=float(f["plausible_max_usd"]), cover_tolerance=float(f["cover_relative_tolerance"]),
                     exchanges=tuple(e["exchanges"]), min_periods=int(e["min_annual_periods"]),
                     min_revenue=float(e["min_annual_revenue_usd"]), excluded_sic=excluded, groups=groups,
                     default_group=raw["default_group"], manual_resolutions=dict(raw.get("manual_resolutions", {})))
    except (KeyError, TypeError, ValueError) as exc:
        raise ConfigError(f"invalid configuration: {exc!r}") from exc
    if not cfg.seed:
        raise ConfigError("seed must not be empty")
    names = [b.name for b in buckets]
    if len(set(names)) != len(names) or not buckets:
        raise ConfigError("bucket names must be unique and there must be at least one bucket")
    ordered = sorted(buckets, key=lambda b: b.min_usd)
    for lower, upper in zip(ordered, ordered[1:]):
        if lower.max_usd is None or lower.max_usd > upper.min_usd:
            raise ConfigError(f"buckets {lower.name} and {upper.name} overlap")
    if any(b.quota < 0 for b in buckets) or any(b.min_usd < 0 for b in buckets):
        raise ConfigError("bucket quotas and minimums must not be negative")
    if not 0 < cfg.current_max_days < cfg.aging_max_days:
        raise ConfigError("staleness limits must satisfy 0 < current_max_days < aging_max_days")
    ids = [g[0] for g in groups]
    if len(set(ids)) != len(ids) or cfg.default_group not in ids:
        raise ConfigError("industry group ids must be unique and include the default group")
    for lo, hi, _ in excluded:
        if lo > hi:
            raise ConfigError("an excluded SIC range has from > to")
    return cfg


def load_config(path) -> Config:
    from pathlib import Path
    try:
        return parse_config(json.loads(Path(path).read_text(encoding="utf-8")))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"configuration is not valid JSON: {exc}") from exc


# ---------------------------------------------------------------------------------------------------------------
# Public float: classification (never estimates anything)
# ---------------------------------------------------------------------------------------------------------------
@dataclass
class FloatAssessment:
    age_days: int
    tier: str  # CURRENT / AGING / STALE
    bucket: Optional[str]
    exclusion: Optional[str]


def float_tier(age_days: int, cfg: Config) -> str:
    return TIER_CURRENT if age_days <= cfg.current_max_days else (TIER_AGING if age_days <= cfg.aging_max_days else TIER_STALE)


def assess_float(value: float, measured: date, cfg: Config) -> FloatAssessment:
    """Priority of reasons: future date, zero, suspected scaling error, stale, below the smallest bucket."""
    age = (cfg.as_of - measured).days
    tier = float_tier(age, cfg) if age >= 0 else TIER_CURRENT
    bucket = next((b.name for b in cfg.buckets if b.contains(value)), None)
    exclusion = None
    if age < 0:
        exclusion = FLOAT_DATE_IN_FUTURE
    elif value <= 0:
        exclusion = ZERO_FLOAT
    elif value < cfg.plausible_min:
        exclusion = FLOAT_SCALE_SUSPECT_LOW
    elif value > cfg.plausible_max:
        exclusion = FLOAT_SCALE_SUSPECT_HIGH
    elif tier == TIER_STALE:
        exclusion = STALE_FLOAT
    elif bucket is None:
        exclusion = BELOW_MIN_FLOAT if value < min(b.min_usd for b in cfg.buckets) else FLOAT_OUTSIDE_BUCKETS
    return FloatAssessment(age, tier, bucket if exclusion is None else None, exclusion)


def float_date_flags(measured: date, period_of_report: Optional[date]) -> List[str]:
    """Internal-consistency check on the tagged float date (the SEC's measurement-date error pattern).

    A float is measured on the last business day of the SECOND fiscal quarter, about six months before the fiscal
    year-end. A tagged date at (or near) the year-end is the error the SEC described. This is a FLAG from structured
    data only; the definitive check is the cover page.
    """
    if period_of_report is None:
        return ["FLOAT_FILING_PERIOD_UNKNOWN"]
    gap = (period_of_report - measured).days
    if abs(gap) <= 10:
        return ["FLOAT_DATE_AT_FISCAL_YEAR_END"]
    if not 150 <= gap <= 215:
        return ["FLOAT_DATE_UNEXPECTED"]
    return []


# ---------------------------------------------------------------------------------------------------------------
# Industry
# ---------------------------------------------------------------------------------------------------------------
def sic_exclusion(sic: int, cfg: Config) -> Optional[str]:
    return next((reason for lo, hi, reason in cfg.excluded_sic if lo <= sic <= hi), None)


def industry_group(sic: int, cfg: Config) -> Tuple[str, bool]:
    """(group id, mapped). Groups are tested in the order listed in the config; the default group is the catch-all."""
    for gid, _, ranges in cfg.groups:
        if any(lo <= sic <= hi for lo, hi in ranges):
            return gid, True
    return cfg.default_group, False


# ---------------------------------------------------------------------------------------------------------------
# Deterministic order and quota allocation
# ---------------------------------------------------------------------------------------------------------------
def order_key(seed: str, cik: int) -> str:
    """The only 'randomness': a fixed hash of the seed and the CIK. Independent of Python version and input order."""
    return hashlib.sha256(f"{seed}|{int(cik)}".encode("utf-8")).hexdigest()


def allocate_quotas(counts: Dict[str, int], quota: int) -> Dict[str, int]:
    """Split `quota` slots across industry groups in proportion to group size (largest-remainder method).

    Rules: no group gets more slots than it has companies; every non-empty group gets at least one slot when the quota
    allows; ties are broken by group id so the result never depends on dictionary order.
    """
    result = {g: 0 for g in counts}
    present = sorted(g for g, c in counts.items() if c > 0)
    total = sum(counts[g] for g in present)
    target = min(quota, total)
    if target <= 0:
        return result
    if target < len(present):  # fewer slots than groups: one slot each to the largest groups
        for g in sorted(present, key=lambda g: (-counts[g], g))[:target]:
            result[g] = 1
        return result
    ideal = {g: target * counts[g] / total for g in present}
    for g in present:
        result[g] = min(counts[g], max(1, int(ideal[g])))
    while sum(result.values()) > target:  # too many: take from the group that is furthest above its ideal share
        giver = min((g for g in present if result[g] > 1), key=lambda g: (-(result[g] - ideal[g]), g))
        result[giver] -= 1
    while sum(result.values()) < target:  # too few: give to the group furthest below its ideal share
        receiver = min((g for g in present if result[g] < counts[g]), key=lambda g: (-(ideal[g] - result[g]), g))
        result[receiver] += 1
    return result


# ---------------------------------------------------------------------------------------------------------------
# Evaluating one candidate (the definitive, company-specific checks)
# ---------------------------------------------------------------------------------------------------------------
@dataclass
class Evaluation:
    status: str  # ACCEPT | EXCLUDE | UNRESOLVED
    reason: str = ""
    detail: Dict[str, Any] = field(default_factory=dict)


class Unresolved(Exception):
    """Raised by evidence getters for a data problem (failed download, missing evidence): never a confirmed exclusion."""

    def __init__(self, reason: str, message: str = ""):
        super().__init__(message or reason)
        self.reason = reason


# Revenue concepts used ONLY when none of the standard ones (financials.METRICS["revenue"]) has an annual value. Found by the independent
# check of the final draw: Meritage Homes (about $3 billion of revenue) tags it as HomeBuildingRevenue and was excluded as "not found".
FALLBACK_REVENUE_CONCEPTS = ("HomeBuildingRevenue",)
# Concept names that contain "Revenue"/"Sales" but are not revenue (costs, proceeds, comprehensive income, ...): ignored by the safety net.
NOT_REVENUE_PREFIX = re.compile(r"^(Cost|Proceeds|Payments|OtherComprehensive|IncreaseDecrease|Deferred|Tax|Gain|Loss|Equity|Unrecognized|"
                                r"Concentration|Percent|Allowance|Accounts|Contract|Disposal|Discontinued|Segment)|SalesOf|SaleOf|"
                                r"ProceedsFrom|CostOf|CostsOf|Excluding|EquityMethod|Financing|Interest|Other.*Income", re.I)


def unrecognised_revenue_like_concepts(raw_facts: Dict[str, Any], floor: float, as_of: date) -> List[str]:
    """Concepts named like revenue, with an annual (10-K, about one year) value at or above the revenue floor, that we do not read.
    If any exist, "no revenue found" is NOT a confirmed absence: the draw must stop and a person must look."""
    hits = []
    known = set(financials.METRICS["revenue"].concepts) | set(FALLBACK_REVENUE_CONCEPTS)
    for name, concept in raw_facts.get("facts", {}).get("us-gaap", {}).items():
        if name in known or not re.search(r"Revenue|Sales", name) or NOT_REVENUE_PREFIX.search(name):
            continue
        for e in concept.get("units", {}).get("USD", []):
            try:
                start, end, filed = (date.fromisoformat(e[k]) for k in ("start", "end", "filed"))
            except (KeyError, ValueError):
                continue
            if (str(e.get("form", "")).startswith("10-K") and 350 <= (end - start).days <= 380 and filed <= as_of
                    and isinstance(e.get("val"), (int, float)) and e["val"] >= floor):
                hits.append(name)
                break
    return sorted(hits)


def revenue_facts(raw_facts: Dict[str, Any], as_of: date) -> List[Tuple[date, float, date, str]]:
    """Annual revenue per fiscal-year end, using only facts FILED on or before the as-of date.

    Returns [(period_end, value, filed, accession)] for the newest filing of each period, oldest period first.
    This is company-specific evidence from the company's own filings. It does not depend on any calendar-year frame.
    """
    out = []
    candidates = financials.annual_candidates(raw_facts, "revenue")
    if not candidates:
        us_gaap = raw_facts.get("facts", {}).get("us-gaap", {})
        for concept in FALLBACK_REVENUE_CONCEPTS:  # read under the standard name so the same, audited annual-period logic applies
            if concept in us_gaap:
                candidates = financials.annual_candidates({"facts": {"us-gaap": {"Revenues": us_gaap[concept]}}}, "revenue")
                if candidates:
                    break
    for end, versions in candidates.items():
        known = [v for v in versions if v.filed <= as_of]
        if known:
            newest = known[-1]
            out.append((end, newest.value, newest.filed, newest.accn))
    return sorted(out)


def revenue_basis(raw_facts: Dict[str, Any], as_of: date) -> Dict[str, str]:
    """Which concept the reported revenue came from, and whether another STANDARD revenue concept at the same fiscal year end is larger.

    The reported figure is the first standard concept that has a value (the audited priority list), which can be a COMPONENT of total
    revenue (Harley-Davidson excluding financial services, Sarepta excluding collaboration revenue). A flag is raised only when a larger
    standard concept is actually tagged; a component with no tagged total cannot be detected."""
    us_gaap = raw_facts.get("facts", {}).get("us-gaap", {})
    series = revenue_facts(raw_facts, as_of)
    if not series:
        return {"revenue_concept_used": "", "revenue_basis_flag": ""}
    end, value = series[-1][0], series[-1][1]
    per_concept: Dict[str, float] = {}
    for name in list(financials.METRICS["revenue"].concepts) + list(FALLBACK_REVENUE_CONCEPTS):
        newest = None
        for e in us_gaap.get(name, {}).get("units", {}).get("USD", []):
            try:
                start, stop, filed = (date.fromisoformat(e[k]) for k in ("start", "end", "filed"))
            except (KeyError, ValueError):
                continue
            if (stop == end and str(e.get("form", "")).startswith("10-K") and 350 <= (stop - start).days <= 380 and filed <= as_of
                    and isinstance(e.get("val"), (int, float)) and (newest is None or filed >= newest[0])):
                newest = (filed, float(e["val"]))
        if newest:
            per_concept[name] = newest[1]
    used = next((n for n, v in per_concept.items() if abs(v - value) < 1), "")
    larger = {n: v for n, v in per_concept.items() if v > value * 1.02}
    flag = ""
    if larger:
        name, big = max(larger.items(), key=lambda kv: kv[1])
        flag = f"POSSIBLE_COMPONENT: {name}={big:.0f}"
    return {"revenue_concept_used": used, "revenue_basis_flag": flag}


def fiscal_q2_end(raw: Dict[str, Any], period_end: Optional[date]) -> Optional[date]:
    """End of the fiscal second quarter before the fiscal year ending `period_end`, taken from the company's OWN second-quarter 10-Q
    filings in its company facts (so 52/53-week calendars are handled). Returns None unless exactly one date fits."""
    if period_end is None:
        return None
    lo, hi = period_end.toordinal() - 215, period_end.toordinal() - 150  # about six months before the year end
    ends = set()
    # Only us-gaap financial-statement facts: their period ends ARE the quarter end. The dei cover facts (shares outstanding) carry the
    # date of the share count, a different date that must not be mistaken for the quarter end.
    for concept in raw.get("facts", {}).get("us-gaap", {}).values():
        for entries in concept.get("units", {}).values():
            for e in entries:
                if e.get("form") == "10-Q" and e.get("fp") == "Q2" and e.get("end"):
                    try:
                        d = date.fromisoformat(e["end"])
                    except ValueError:
                        continue
                    if lo <= d.toordinal() <= hi:
                        ends.add(d)
    return next(iter(ends)) if len(ends) == 1 else None


def evaluate_candidate(cand: Dict[str, Any], cfg: Config,
                       get_facts: Callable[[Dict[str, Any]], Optional[Dict[str, Any]]],
                       get_cover_text: Callable[[Dict[str, Any]], str],
                       filing_checker: Optional[Callable[..., Optional["Evaluation"]]] = None) -> Evaluation:
    """Company-specific checks, cheapest first. Getters raise Unresolved for data problems and return None for a 404."""
    manual = cfg.manual_resolutions.get(str(cand["cik"]))
    if manual:  # an explicit, documented human decision recorded in the (hashed) config
        return Evaluation("ACCEPT" if manual["decision"] == "accept" else "EXCLUDE",
                          manual.get("reason", "MANUAL_RESOLUTION"), {"manual_resolution": True})
    try:
        raw = get_facts(cand)
    except Unresolved as exc:
        return Evaluation("UNRESOLVED", exc.reason, {"message": str(exc)})
    if raw is None:
        return Evaluation("EXCLUDE", NO_COMPANYFACTS)
    series = revenue_facts(raw, cfg.as_of)
    if not series:
        like = unrecognised_revenue_like_concepts(raw, cfg.min_revenue, cfg.as_of)
        if like:
            return Evaluation("UNRESOLVED", UNRESOLVED_REVENUE_CONCEPT,
                              {"note": "no revenue under the concept names we read, but revenue-like concepts exist", "concepts": like})
        return Evaluation("EXCLUDE", REVENUE_NOT_FOUND, {"note": "no annual revenue under the concept names we recognise"})
    latest_end, latest_value, _, _ = series[-1]
    detail = {"annual_periods": len(series), "latest_revenue_usd": latest_value, "latest_revenue_period_end": str(latest_end)}
    if filing_checker is not None:  # r1 only: label which revenue concept was reported and whether it may be a component
        detail.update(revenue_basis(raw, cfg.as_of))
    if len(series) < cfg.min_periods:
        return Evaluation("EXCLUDE", SHORT_HISTORY_TRACK, detail)
    if latest_value < cfg.min_revenue:
        return Evaluation("EXCLUDE", REVENUE_BELOW_FLOOR, detail)

    try:
        text = get_cover_text(cand)
    except Unresolved as exc:
        return Evaluation("UNRESOLVED", exc.reason, dict(detail, message=str(exc)))
    cover = cover_page.parse_cover(text)
    detail["shell_box"] = {True: "YES", False: "NO", None: "UNREAD"}[cover.shell]  # UNREAD is recorded, never silently treated as "no"
    if cover.shell is True:
        return Evaluation("EXCLUDE", SHELL_COMPANY_FLAG, detail)
    if cover.common is False:
        return Evaluation("EXCLUDE", NOT_COMMON_STOCK, dict(detail, registered_securities=cover.security_titles))
    if cover.common is None:
        return Evaluation("UNRESOLVED", UNRESOLVED_COMMON_STOCK, dict(detail, note="could not read the Section 12(b) block"))
    if filing_checker is not None:  # r1: eligibility the SIC code cannot express (REIT, financial, utility, SPAC, delisted, delinquent)
        outcome = filing_checker(cand, raw, text, cover, detail)
        if outcome is not None:
            return outcome
    tag_date = date.fromisoformat(cand["float_date"])
    q2_end = fiscal_q2_end(raw, date.fromisoformat(cand["period_of_report"]) if cand.get("period_of_report") else None)
    check = cover_page.verify_float(cand["float_value"], tag_date, cover, cfg.cover_tolerance,
                                    derived_date=cover_page.last_weekday_on_or_before(q2_end) if q2_end else None)
    detail.update(cover_status=check.status, cover_value_text=cover.value_text,
                  cover_date=str(check.cover_date) if check.cover_date else "", cover_detail=check.detail)
    if check.status == "UNPARSED":
        return Evaluation("UNRESOLVED", UNRESOLVED_COVER_UNPARSED, detail)
    if check.status == "VALUE_MISMATCH":
        return Evaluation("EXCLUDE", FLOAT_COVER_MISMATCH, detail)
    if check.status in ("VERIFIED_DATE_CORRECTED", "VERIFIED_DATE_DERIVED_CORRECTED") and check.cover_date:
        age = (cfg.as_of - check.cover_date).days
        if float_tier(age, cfg) == TIER_STALE:
            return Evaluation("EXCLUDE", STALE_FLOAT_AFTER_COVER_DATE, detail)
        detail["float_age_days_from_cover"] = age
        detail["float_tier_from_cover"] = float_tier(age, cfg)  # the tier follows the corrected date, not the tagged one
    return Evaluation("ACCEPT", "", detail)


# ---------------------------------------------------------------------------------------------------------------
# The draw
# ---------------------------------------------------------------------------------------------------------------
@dataclass
class DrawResult:
    selected: List[Dict[str, Any]] = field(default_factory=list)
    decisions: List[Dict[str, Any]] = field(default_factory=list)
    shortfalls: List[str] = field(default_factory=list)
    blocked_on: Optional[Dict[str, Any]] = None  # set when an UNRESOLVED candidate stopped the draw

    @property
    def complete(self) -> bool:
        return self.blocked_on is None


def run_draw(population: List[Dict[str, Any]], allocation: Dict[str, Dict[str, int]], bucket_order: List[str], seed: str,
             evaluate: Callable[[Dict[str, Any]], Evaluation]) -> DrawResult:
    """Walk each (bucket, industry group) cell in a fixed order, examining candidates in hash order.

    * ACCEPT   -> selected until the cell's quota is full.
    * EXCLUDE  -> recorded with its reason; the walk continues.
    * UNRESOLVED -> the draw STOPS and reports it. It is never skipped, because skipping would silently change the result.
    Shortfalls (a cell runs out of eligible candidates) are filled by the other groups of the SAME bucket in group-id
    order, one slot per round. Slots never cross buckets and no rule is relaxed.
    """
    result = DrawResult()
    cells: Dict[Tuple[str, str], List[Dict[str, Any]]] = defaultdict(list)
    for cand in population:
        cells[(cand["bucket"], cand["industry_group"])].append(cand)
    for key in cells:
        cells[key].sort(key=lambda c: (order_key(seed, c["cik"]), c["cik"]))
    cursor: Dict[Tuple[str, str], int] = defaultdict(int)
    taken: Dict[Tuple[str, str], int] = defaultdict(int)
    cache: Dict[int, Evaluation] = {}

    def take(cell: Tuple[str, str], want: int) -> bool:
        """Examine candidates until the cell holds `want` accepted ones. Returns False if the draw is blocked."""
        while taken[cell] < want and cursor[cell] < len(cells[cell]):
            cand = cells[cell][cursor[cell]]
            if cand["cik"] not in cache:
                cache[cand["cik"]] = evaluate(cand)
            ev = cache[cand["cik"]]
            cursor[cell] += 1
            result.decisions.append({"cik": cand["cik"], "bucket": cell[0], "industry_group": cell[1], "examined_index": cursor[cell],
                                     "outcome": ev.status, "reason": ev.reason, "detail": ev.detail})
            if ev.status == "UNRESOLVED":
                result.blocked_on = {"cik": cand["cik"], "bucket": cell[0], "industry_group": cell[1], "reason": ev.reason}
                return False
            if ev.status == "ACCEPT":
                taken[cell] += 1
                result.selected.append(dict(cand, draw_cell=f"{cell[0]}/{cell[1]}", selection_key=order_key(seed, cand["cik"]),
                                            examined_index=cursor[cell], evaluation=ev.detail))
        return True

    for bucket in bucket_order:
        groups = sorted(g for (b, g) in cells if b == bucket)
        target = sum(allocation.get(bucket, {}).values())
        for g in groups:
            if not take((bucket, g), allocation.get(bucket, {}).get(g, 0)):
                return result
        got = sum(taken[(bucket, g)] for g in groups)
        while got < target:  # fill shortfalls inside this bucket only, one slot per group per round
            progressed = False
            for g in groups:
                if got >= target:
                    break
                cell = (bucket, g)
                if cursor[cell] < len(cells[cell]):
                    before = taken[cell]
                    if not take(cell, before + 1):
                        return result
                    if taken[cell] > before:
                        got += 1
                        progressed = True
            if not progressed:
                break
        if got < target:
            result.shortfalls.append(f"bucket {bucket}: {got} of {target} slots filled; no eligible candidates remain")
    return result
