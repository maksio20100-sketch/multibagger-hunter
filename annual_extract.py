"""Annual financial data from the ledger, as of a chosen moment (M2.3).

TWO QUESTIONS THIS ANSWERS
  1. "What did the SEC data show for company X's fiscal years, if I only look at what could be known at moment T?"  -> `AsOf`
  2. "Which revenue number is the company's CONSOLIDATED annual revenue, and can I trust it?"                       -> `consolidate_revenue`

AS-OF BASES (a fact version is visible at T under exactly these rules)
  acceptance basis  A fact is visible once the filing that carried it was ACCEPTED by the SEC (acceptance time, never the filing date), and it is
                    still in the ledger's observed state. A version first seen after the seed (a real observation, e.g. a correction) is also never
                    visible before the observation: no look-ahead through corrections. Versions first seen at the seed snapshot are RECONSTRUCTED
                    (placed in time by their acceptance time from one later observation): usable for engineering, never "verified point-in-time".
  observed basis    A version is visible once WE observed it (its first-seen snapshot). Before the seed snapshot nothing is visible.
A fact whose filing has no acceptance time is not visible on the acceptance basis (counted, never guessed).

REVENUE RULES (per fiscal year, reason code in `revenue_code`)
  SINGLE_CONCEPT          only one total-revenue concept is reported
  CONCEPTS_AGREE          several concepts, all the same number
  TOTAL_REVENUES_CONCEPT  several concepts disagree, and the `Revenues` concept is the largest: it is the total, the others are parts (flagged)
  COMPONENT_ONLY          only component concepts (goods-only, services-only, home-building-only) exist: no consolidated revenue; value is None
  AMBIGUOUS               concepts disagree and no rule resolves it, or a component exceeds the chosen total: value is None
  NOT_REPORTED            no revenue concept for that year
  VERIFIED_FROM_STATEMENT the ledger value equals the revenue line of the filing's own income statement (statement_check)
  RESOLVED_BY_STATEMENT   the ledger gave no usable value; the statement's single consolidated line was used
  DERIVED_FROM_STATEMENT  the statement shows revenue only by segment; the top-level segments were added (flagged derived, never "verified")
  STATEMENT_CONFLICT      the ledger and the statement disagree: value is None (quarantine candidate)
"""

import json
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

import financials
import ledger
import ledger_scope
import ledger_v2
import universe

TIME_ID = "%Y%m%dT%H%M%SZ"
ACCEPTANCE, OBSERVED = "acceptance", "observed"
MIN_ANNUAL_DAYS, MAX_ANNUAL_DAYS = 350, 380

REVENUE_COMPONENT_CONCEPTS = ("SalesRevenueGoodsNet", "SalesRevenueServicesNet", "HomeBuildingRevenue")
REVENUE_PRIORITY = tuple(financials.METRICS["revenue"].concepts) + tuple(universe.FALLBACK_REVENUE_CONCEPTS) + tuple(ledger_scope.REVENUE_CANDIDATE_EXTRAS)
STATEMENT_CODES = ("VERIFIED_FROM_STATEMENT", "RESOLVED_BY_STATEMENT", "DERIVED_FROM_STATEMENT", "STATEMENT_CONFLICT")
OTHER_METRICS = ("operating_income", "operating_cash_flow", "capex", "diluted_shares")

DATASET_COLUMNS = (["cik", "ticker", "period_start", "period_end", "revenue", "revenue_code", "revenue_source", "revenue_concept",
                    "revenue_flags", "revenue_detail", "revenue_evidence_retrieved_utc", "restated", "accepted_utc", "origin"]
                   + [c for m in OTHER_METRICS for c in (m, f"{m}_concept")])


# ---------------------------------------------------------------------------------------------------------------
# Freshness policy (configurable)
# ---------------------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class FreshnessPolicy:
    policy_id: str = "FP-1"
    required_metrics: Tuple[str, ...] = ("revenue",)
    max_age_days: int = 548               # an annual period that ended longer ago than this is STALE (18 months)
    lag_grace_days: int = 14              # a newer 10-K accepted this long ago must already be reflected
    accepted_revenue_sources: Tuple[str, ...] = ("LEDGER_FACT", "STATEMENT_ROW", "STATEMENT_DERIVED")

    @staticmethod
    def load(path: Path) -> "FreshnessPolicy":
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        return FreshnessPolicy(raw["policy_id"], tuple(raw["required_metrics"]), int(raw["max_age_days"]), int(raw["lag_grace_days"]),
                               tuple(raw["accepted_revenue_sources"]))


# ---------------------------------------------------------------------------------------------------------------
# Time helpers
# ---------------------------------------------------------------------------------------------------------------
def snapshot_time(snapshot_id: str) -> datetime:
    return datetime.strptime(snapshot_id, TIME_ID).replace(tzinfo=timezone.utc)


def parse_day(text: str) -> Optional[date]:
    try:
        return date.fromisoformat(text) if text else None
    except ValueError:
        return None


@dataclass(frozen=True)
class AsOf:
    at: datetime
    basis: str = ACCEPTANCE

    def __post_init__(self) -> None:
        if self.basis not in (ACCEPTANCE, OBSERVED):
            raise ValueError(f"unknown as-of basis {self.basis!r}")
        if self.at.tzinfo is None:
            raise ValueError("as-of time must be timezone-aware (UTC)")


def assert_not_future(as_of: AsOf, now: datetime, slack_minutes: int = 2) -> None:
    """An as-of moment in the future would imply knowledge nobody has yet. Refused (used by the command line; tests use simulated clocks)."""
    if as_of.at > now + timedelta(minutes=slack_minutes):
        raise ValueError(f"as-of {as_of.at:%Y-%m-%dT%H:%M:%SZ} is in the future (now {now:%Y-%m-%dT%H:%M:%SZ}): refusing")


# ---------------------------------------------------------------------------------------------------------------
# Reading one company's visible facts
# ---------------------------------------------------------------------------------------------------------------
@dataclass
class VisibleFact:
    concept: str
    unit: str
    start: Optional[date]   # None for an instant (a balance-sheet fact); only when the view was asked to keep instants
    end: date
    val: float
    accn: str
    form: str
    filed: str
    accepted: Optional[datetime]
    first_seen: str
    reconstructed: bool


@dataclass
class CompanyView:
    cik10: str
    as_of: AsOf
    seed_snapshot: str
    capture_used: str                        # the observed state the view rests on ("" = none yet)
    facts: List[VisibleFact]
    filings: List[Dict[str, str]]            # visible filings (accepted by `at`; observed on the observed basis)
    excluded_no_acceptance: int = 0


def seed_snapshot_id(ledger_dir: Path) -> str:
    captures = ledger.read_csv(Path(ledger_dir) / "captures.csv")
    return min((c["snapshot_id"] for c in captures), default="")


def _capture_ids(captures: List[Dict[str, str]], cik10: str) -> List[str]:
    return sorted(c["snapshot_id"] for c in captures if c["cik"] == cik10)


_RETRIEVED_CACHE: Dict[Tuple[str, float], Dict[Tuple[str, str], datetime]] = {}


def capture_retrieval_times(ledger_dir: Path) -> Dict[Tuple[str, str], datetime]:
    """(snapshot id, cik) -> the moment the LAST raw document of that capture was retrieved (sources.csv). A run gives every capture the run's START time as its
    snapshot id, but a company polled twenty minutes into the run was not known at the start."""
    path = Path(ledger_dir) / "sources.csv"
    if not path.exists():
        return {}
    key = (str(path.resolve()), path.stat().st_mtime)
    if key not in _RETRIEVED_CACHE:
        out: Dict[Tuple[str, str], datetime] = {}
        for r in ledger.read_csv(path):
            try:
                t = datetime.strptime(r.get("retrieved_utc", ""), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            except ValueError:
                continue
            k = (r["snapshot_id"], r["cik"])
            if k not in out or t > out[k]:
                out[k] = t
        _RETRIEVED_CACHE.clear()
        _RETRIEVED_CACHE[key] = out
    return _RETRIEVED_CACHE[key]


def capture_time(snapshot_id: str, cik10: str, retrieved: Dict[Tuple[str, str], datetime]) -> datetime:
    """When a capture became KNOWN: never before its snapshot id, and never before the retrieval of its last document."""
    at = snapshot_time(snapshot_id)
    got = retrieved.get((snapshot_id, cik10))
    return got if got is not None and got > at else at


def load_company_view(ledger_dir: Path, cik10: str, as_of: AsOf, seed: str, captures: List[Dict[str, str]],
                      events: Dict[Tuple[str, str], List[Dict[str, str]]], taxonomies: Tuple[str, ...] = ("us-gaap",),
                      include_instants: bool = False) -> CompanyView:
    ledger_dir = Path(ledger_dir)
    caps = _capture_ids(captures, cik10)
    retrieved = capture_retrieval_times(ledger_dir)
    seen = [s for s in caps if capture_time(s, cik10, retrieved) <= as_of.at]     # a capture counts from the moment its documents were in hand
    upto = seen[-1] if seen else ""
    if not upto and as_of.basis == OBSERVED:
        return CompanyView(cik10, as_of, seed, "", [], [])
    state_snapshot = upto or seed  # acceptance basis before the seed: the seed state, with versions placed by their acceptance time
    # filings
    filing_rows = ledger.read_csv(ledger_v2.company_path(ledger_dir, ledger_v2.FILINGS, cik10))
    filing_states = ledger_v2.replay(ledger_v2.FILINGS, filing_rows, events.get((cik10, "filings"), []), upto=state_snapshot)
    accepted_by_accn: Dict[str, Optional[datetime]] = {}
    visible_filings: List[Dict[str, str]] = []
    for row in filing_rows:
        state = filing_states.get(row["version_id"])
        if state is None or state.status != "active":
            continue
        accepted = ledger_scope.known_at(row, strict=True)
        prior = accepted_by_accn.get(row["accession_number"])
        accepted_by_accn[row["accession_number"]] = accepted if prior is None or (accepted and accepted < prior) else prior
        seen_at = capture_time(state.first_seen, cik10, retrieved)
        visible = (accepted is not None and accepted <= as_of.at) if as_of.basis == ACCEPTANCE else seen_at <= as_of.at
        if visible:
            visible_filings.append(dict(row, _accepted=accepted.strftime("%Y-%m-%dT%H:%M:%SZ") if accepted else "", _first_seen=state.first_seen))
    # facts
    fact_rows = ledger.read_csv(ledger_v2.company_path(ledger_dir, ledger_v2.FACTS, cik10))
    fact_states = ledger_v2.replay(ledger_v2.FACTS, fact_rows, events.get((cik10, "facts"), []), upto=state_snapshot)
    facts: List[VisibleFact] = []
    excluded = 0
    for row in fact_rows:
        state = fact_states.get(row["version_id"])
        if state is None or state.status != "active" or row["taxonomy"] not in taxonomies:
            continue
        reconstructed = state.first_seen == seed
        accepted = accepted_by_accn.get(row["accn"])
        if as_of.basis == ACCEPTANCE:
            if accepted is None:
                excluded += 1
                continue
            if accepted > as_of.at:
                continue
        else:
            if capture_time(state.first_seen, cik10, retrieved) > as_of.at:
                continue
        start, end = parse_day(row["start"]), parse_day(row["end"])
        try:
            val = float(row["val"])
        except ValueError:
            continue
        if end is None or (start is None and not include_instants):
            continue
        facts.append(VisibleFact(row["concept"], row["unit"], start, end, val, row["accn"], row["form"], row["filed"], accepted,
                                 state.first_seen, reconstructed))
    return CompanyView(cik10, as_of, seed, upto, facts, visible_filings, excluded)


# ---------------------------------------------------------------------------------------------------------------
# Annual periods
# ---------------------------------------------------------------------------------------------------------------
@dataclass
class PeriodValue:
    concept: str
    value: float
    start: date
    end: date
    accn: str
    accepted: Optional[datetime]
    reconstructed: bool
    restated: bool                          # visible versions of this period disagree (a later filing changed the number)


def annual_values(view: CompanyView, concepts: Iterable[str], unit: str) -> Dict[date, Dict[str, PeriodValue]]:
    """period end -> concept -> the LATEST visible version's value, for 10-K facts spanning 350-380 days."""
    wanted = set(concepts)
    grouped: Dict[Tuple[date, str], List[VisibleFact]] = {}
    for f in view.facts:
        if f.concept not in wanted or f.unit != unit or not f.form.startswith("10-K") or f.start is None:
            continue
        if not MIN_ANNUAL_DAYS <= (f.end - f.start).days <= MAX_ANNUAL_DAYS:
            continue
        grouped.setdefault((f.end, f.concept), []).append(f)
    out: Dict[date, Dict[str, PeriodValue]] = {}
    for (end, concept), versions in grouped.items():
        versions.sort(key=lambda f: (f.accepted or datetime.min.replace(tzinfo=timezone.utc), f.filed, f.accn, f.val))
        latest = versions[-1]
        out.setdefault(end, {})[concept] = PeriodValue(concept, latest.val, latest.start, end, latest.accn, latest.accepted, latest.reconstructed,
                                                       len({v.val for v in versions}) > 1)
    return out


# ---------------------------------------------------------------------------------------------------------------
# Consolidated revenue
# ---------------------------------------------------------------------------------------------------------------
@dataclass
class RevenueResult:
    code: str
    value: Optional[float] = None
    source: str = ""                       # LEDGER_FACT | STATEMENT_ROW | STATEMENT_DERIVED
    concept: str = ""
    flags: List[str] = field(default_factory=list)
    detail: str = ""
    period: Optional[PeriodValue] = None


def consolidate_revenue(candidates: Dict[str, PeriodValue]) -> RevenueResult:
    if not candidates:
        return RevenueResult("NOT_REPORTED")
    totals = {c: v for c, v in candidates.items() if c not in REVENUE_COMPONENT_CONCEPTS}
    parts = {c: v for c, v in candidates.items() if c in REVENUE_COMPONENT_CONCEPTS}
    if not totals:
        return RevenueResult("COMPONENT_ONLY", None, "", "", [], "only component concepts: " + ", ".join(f"{c}={v.value:.0f}" for c, v in parts.items()),
                             max(parts.values(), key=lambda v: v.value))
    ordered = sorted(totals, key=lambda c: REVENUE_PRIORITY.index(c) if c in REVENUE_PRIORITY else 99)
    values = {c: totals[c].value for c in ordered}
    flags: List[str] = []
    if len(set(values.values())) == 1:
        concept = ordered[0]
        code = "SINGLE_CONCEPT" if len(ordered) == 1 else "CONCEPTS_AGREE"
    elif "Revenues" in values and values["Revenues"] >= max(values.values()):
        concept, code = "Revenues", "TOTAL_REVENUES_CONCEPT"
        flags.append("MULTI_CONCEPT_DISAGREE")
    else:
        return RevenueResult("AMBIGUOUS", None, "", "", ["MULTI_CONCEPT_DISAGREE"], "concepts disagree: " + ", ".join(f"{c}={v:.0f}" for c, v in values.items()),
                             totals[ordered[0]])
    chosen = totals[concept]
    for c, v in parts.items():
        if v.value > chosen.value * (1 + 1e-9):
            return RevenueResult("AMBIGUOUS", None, "", "", ["COMPONENT_EXCEEDS_TOTAL"], f"component {c}={v.value:.0f} exceeds total {concept}={chosen.value:.0f}", chosen)
    return RevenueResult(code, chosen.value, "LEDGER_FACT", concept, flags, "", chosen)


@dataclass
class StatementCheckRow:
    cik: str
    accession: str
    status: str
    period_end: str
    value_usd: Optional[float]
    scale: int
    accepted_utc: str
    retrieved_utc: str
    label: str = ""
    detail: str = ""


def apply_statement(result: RevenueResult, check: Optional[StatementCheckRow]) -> RevenueResult:
    """Combine the ledger's revenue with the filing's own income statement for the same fiscal year."""
    if check is None or check.value_usd is None or check.status not in ("STATEMENT_ROW", "DERIVED_SEGMENT_SUM"):
        return result
    derived = check.status == "DERIVED_SEGMENT_SUM"
    source = "STATEMENT_DERIVED" if derived else "STATEMENT_ROW"
    tolerance = max(check.scale, 1) / 2  # the statement is rounded to its own scale
    if result.value is not None:
        if abs(result.value - check.value_usd) <= tolerance:
            return RevenueResult("VERIFIED_FROM_STATEMENT", result.value, "LEDGER_FACT", result.concept, result.flags, f"statement: {check.label} = {check.value_usd:.0f}",
                                 result.period)
        return RevenueResult("STATEMENT_CONFLICT", None, "", "", result.flags + ["STATEMENT_CONFLICT"],
                             f"ledger {result.concept}={result.value:.0f} but the income statement shows {check.value_usd:.0f} ({check.label})", result.period)
    code = "DERIVED_FROM_STATEMENT" if derived else "RESOLVED_BY_STATEMENT"
    return RevenueResult(code, check.value_usd, source, check.label, result.flags + (["DERIVED"] if derived else []),
                         (check.detail or f"income statement line: {check.label}")[:250], result.period)


# ---------------------------------------------------------------------------------------------------------------
# One company's annual rows and quality
# ---------------------------------------------------------------------------------------------------------------
@dataclass
class CompanyAnnual:
    cik10: str
    ticker: str
    rows: List[Dict[str, Any]]
    issues: List[Tuple[str, str]]           # (reason_code, detail)
    latest_period_end: str
    latest_annual_filing: Optional[Dict[str, str]]   # the newest visible original 10-K (for a statement check)
    needs_statement_check: bool
    excluded_no_acceptance: int


def latest_annual_filing(view: CompanyView) -> Optional[Dict[str, str]]:
    originals = [f for f in view.filings if f["form"] == "10-K" and f.get("_accepted")]
    return max(originals, key=lambda f: (f["_accepted"], f["accession_number"]), default=None)


def _statement_origin(view: CompanyView, check: Optional[StatementCheckRow]) -> str:
    """A statement-sourced figure is OBSERVED only if the pipeline itself saw that filing arrive after the seed and read its statement afterwards. A
    statement read long after the filing (the seed-era ones) is RECONSTRUCTED: the figure is placed at the filing's acceptance time, but the evidence
    was collected later, and `revenue_evidence_retrieved_utc` says exactly when. Verification is never back-dated."""
    if check is None:
        return "RECONSTRUCTED"
    filing = next((f for f in view.filings if f["accession_number"] == check.accession), None)
    if filing is None or filing["_first_seen"] == view.seed_snapshot:
        return "RECONSTRUCTED"
    seen = snapshot_time(filing["_first_seen"]).strftime("%Y-%m-%dT%H:%M:%SZ")
    return "OBSERVED" if check.retrieved_utc >= seen else "RECONSTRUCTED"


def build_company(view: CompanyView, ticker: str, policy: FreshnessPolicy, checks: Dict[Tuple[str, str], StatementCheckRow]) -> CompanyAnnual:
    revenue_by_period = annual_values(view, REVENUE_PRIORITY, "USD")
    metric_values = {m: annual_values(view, financials.METRICS[m].concepts, financials.METRICS[m].unit) for m in OTHER_METRICS}
    periods = set(revenue_by_period)
    for values in metric_values.values():
        periods |= set(values)
    periods |= {date.fromisoformat(pe) for (cik, pe) in checks if cik == view.cik10}  # a year known only from its income statement
    rows: List[Dict[str, Any]] = []
    revenue_results: Dict[date, RevenueResult] = {}
    for end in sorted(periods):
        result = consolidate_revenue(revenue_by_period.get(end, {}))
        check = checks.get((view.cik10, end.isoformat()))
        result = apply_statement(result, check)
        revenue_results[end] = result
        pv = result.period
        row: Dict[str, Any] = {"cik": view.cik10, "ticker": ticker, "period_start": pv.start.isoformat() if pv else "", "period_end": end.isoformat(),
                               "revenue": "" if result.value is None else f"{result.value:.0f}", "revenue_code": result.code, "revenue_source": result.source,
                               "revenue_concept": result.concept, "revenue_flags": ";".join(result.flags), "revenue_detail": result.detail,
                               "revenue_evidence_retrieved_utc": check.retrieved_utc if check and result.code in STATEMENT_CODES else "",
                               "restated": "", "accepted_utc": "", "origin": ""}
        origins: Set[str] = set()
        restated = pv.restated if pv else False
        accepted = [pv.accepted] if pv and pv.accepted else []
        if pv:
            origins.add("RECONSTRUCTED" if pv.reconstructed else "OBSERVED")
        if result.code in STATEMENT_CODES:  # the figure rests (also) on a statement read by us: its collection time counts
            origins.add(_statement_origin(view, check))
        for m in OTHER_METRICS:
            candidates = metric_values[m].get(end, {})
            pick = next((candidates[c] for c in financials.METRICS[m].concepts if c in candidates), None)
            row[m], row[f"{m}_concept"] = ("" if pick is None else f"{pick.value:.0f}", pick.concept if pick else "")
            if pick:
                origins.add("RECONSTRUCTED" if pick.reconstructed else "OBSERVED")
                restated = restated or pick.restated
                if pick.accepted:
                    accepted.append(pick.accepted)
        row["restated"] = "yes" if restated else ""
        row["accepted_utc"] = max(accepted).strftime("%Y-%m-%dT%H:%M:%SZ") if accepted else ""
        row["origin"] = "RECONSTRUCTED" if "RECONSTRUCTED" in origins else ("OBSERVED" if origins else "")
        rows.append(row)

    issues: List[Tuple[str, str]] = []
    today = view.as_of.at.date()
    latest_filing = latest_annual_filing(view)
    latest_end_with_revenue = max((e for e, r in revenue_results.items() if r.value is not None), default=None)
    latest_period = max(revenue_results, default=None)
    for metric in policy.required_metrics:
        if metric == "revenue":
            if latest_period is None or latest_end_with_revenue is None:
                code = revenue_results[latest_period].code if latest_period else "NOT_REPORTED"
                issues.append(("REVENUE_MISSING", f"no usable annual revenue ({code})"))
            else:
                age = (today - latest_end_with_revenue).days
                if age > policy.max_age_days:
                    issues.append(("STALE_REVENUE", f"latest annual revenue is for the year ended {latest_end_with_revenue} ({age} days old; limit {policy.max_age_days})"))
                latest = revenue_results[latest_end_with_revenue]
                if latest.source == "STATEMENT_DERIVED" and "STATEMENT_DERIVED" not in policy.accepted_revenue_sources:
                    issues.append(("REVENUE_UNVERIFIED", "revenue is derived from segment lines and the policy does not accept derived revenue"))
                if "MULTI_CONCEPT_DISAGREE" in latest.flags and latest.code == "TOTAL_REVENUES_CONCEPT":
                    issues.append(("REVENUE_UNVERIFIED", "total chosen by a rule (Revenues > other concepts); no income-statement verification yet"))
            if latest_end_with_revenue is not None and latest_period != latest_end_with_revenue:
                bad = revenue_results[latest_period]
                issues.append(("REVENUE_AMBIGUOUS" if bad.code in ("AMBIGUOUS", "STATEMENT_CONFLICT", "COMPONENT_ONLY") else "REVENUE_MISSING",
                               f"year ended {latest_period}: {bad.code} {bad.detail}"[:250]))
            if latest_filing and latest_end_with_revenue:
                reported = parse_day(latest_filing.get("report_date", ""))
                accepted = datetime.strptime(latest_filing["_accepted"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
                if reported and reported > latest_end_with_revenue + timedelta(days=300) and view.as_of.at - accepted > timedelta(days=policy.lag_grace_days):
                    issues.append(("REVENUE_LAGGING", f"10-K for the year ended {reported} was accepted {accepted:%Y-%m-%d} but no revenue for it is in the data"))
        else:
            values = metric_values.get(metric, {})
            if not values:
                issues.append((f"{metric.upper()}_MISSING", "no annual values"))
            elif (today - max(values)).days > policy.max_age_days:
                issues.append((f"STALE_{metric.upper()}", f"latest annual period ended {max(values)}"))
    return CompanyAnnual(view.cik10, ticker, rows, issues, latest_period.isoformat() if latest_period else "", latest_filing, bool(issues),
                         view.excluded_no_acceptance)


# ---------------------------------------------------------------------------------------------------------------
# Whole-universe build
# ---------------------------------------------------------------------------------------------------------------
def load_checks(path: Path) -> Dict[Tuple[str, str], StatementCheckRow]:
    """(cik, period_end) -> the check of the newest accepted filing for that year that produced a usable value."""
    out: Dict[Tuple[str, str], StatementCheckRow] = {}
    path = Path(path)
    if not path.exists():
        return out
    for r in sorted(ledger.read_csv(path), key=lambda r: (r["accepted_utc"], r["accession"])):
        value = float(r["value_usd"]) if r["value_usd"] else None
        out[(r["cik"], r["period_end"])] = StatementCheckRow(r["cik"], r["accession"], r["status"], r["period_end"], value, int(r["scale"] or 1),
                                                             r["accepted_utc"], r["retrieved_utc"], r["label"], r["detail"])
    return out


def visible_checks(checks: Dict[Tuple[str, str], StatementCheckRow], as_of: AsOf) -> Dict[Tuple[str, str], StatementCheckRow]:
    """A statement check is information from a filing and from our retrieval: both must be on or before the as-of time (acceptance basis: the
    filing's acceptance; observed basis: our retrieval)."""
    limit = "accepted_utc" if as_of.basis == ACCEPTANCE else "retrieved_utc"
    stamp = as_of.at.strftime("%Y-%m-%dT%H:%M:%SZ")
    return {k: c for k, c in checks.items() if getattr(c, limit) and getattr(c, limit) <= stamp}


def build_universe_annual(ledger_dir: Path, members: List[Any], as_of: AsOf, policy: FreshnessPolicy,
                          checks: Optional[Dict[Tuple[str, str], StatementCheckRow]] = None) -> List[CompanyAnnual]:
    ledger_dir = Path(ledger_dir)
    seed = seed_snapshot_id(ledger_dir)
    captures = ledger.read_csv(ledger_dir / "captures.csv")
    events = ledger_v2.load_events(ledger_dir)
    usable = visible_checks(checks or {}, as_of)
    return [build_company(load_company_view(ledger_dir, m.cik10, as_of, seed, captures, events), m.primary_ticker, policy, usable) for m in members]
