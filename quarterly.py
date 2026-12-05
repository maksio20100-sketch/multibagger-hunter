"""Discrete quarters, derived Q4, instants, debt and TTM for one company, as of a chosen moment (M3.2 / M3.3; docs/M3_METHODOLOGY.md sections 1-5, 7-8).

Everything is read from the company's VISIBLE facts (point in time, exactly as in the annual dataset), matched to its own fiscal calendar (fiscal_calendar), and
every number is either REPORTED, DERIVED by a written formula from compatible inputs (with a trace), or EMPTY with a reason code. Nothing is estimated.
"""

import json
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import annual_extract as AE
import fiscal_calendar as FC
import m3_metrics as MM

REPORTED, DERIVED = "REPORTED", "DERIVED"
TIME = "%Y-%m-%dT%H:%M:%SZ"


def window_conflict(code: str, check: str) -> bool:
    """A quarter that makes a TTM built from cumulative figures over its window unreliable (QUARTER_CHECK_ISSUE_IN_WINDOW; docs/M3_METHODOLOGY.md section 5): withheld
    for a conflict (Q_CONFLICT), or published as filed although its independent check failed, at the current OR the original vintage (every check that starts with
    INDEPENDENT_DISAGREE)."""
    return code == "Q_CONFLICT" or check.startswith("INDEPENDENT_DISAGREE")


@dataclass
class Fact:
    """The latest visible version of one (concept, unit, calendar period)."""
    concept: str
    unit: str
    start: Optional[date]
    end: date
    value: float
    accn: str
    form: str
    accepted: Optional[datetime]
    first_seen: str
    reconstructed: bool
    n_versions: int
    versions: List[Tuple[Optional[datetime], float, str]]       # every visible version: (accepted, value, accn)
    q: float = 1.0                                              # rounding quantum of the document that carried it (see Builder._scales)
    raw: List[AE.VisibleFact] = field(default_factory=list)     # every visible version, oldest acceptance first

    @property
    def restated(self) -> bool:
        return len({v[1] for v in self.versions}) > 1


@dataclass
class Row:
    metric: str
    pid: Optional[FC.PeriodId]
    value: Optional[float]
    code: str
    source: str = ""
    concept: str = ""
    definition: str = ""
    unit: str = ""
    flags: List[str] = field(default_factory=list)
    check: str = ""
    inputs: List[Dict[str, Any]] = field(default_factory=list)
    period_start: Optional[date] = None
    period_end: Optional[date] = None
    reconstructed: bool = True
    accepted: Optional[datetime] = None


@dataclass
class CompanyQuarterly:
    cik10: str
    ticker: str
    calendar: FC.Calendar
    rows: List[Row]
    ttm: List[Row]
    checks: List[Dict[str, str]]
    unclassified: int
    excluded_units: int
    revenue_status: Dict[date, str] = field(default_factory=dict)   # period end -> OK | the reason the required metric is not settled for that period
    fy_revenue: Dict[date, float] = field(default_factory=dict)     # fiscal year end -> consolidated annual revenue (for comparing with a 10-K income statement)


def trace(role: str, f: Fact) -> Dict[str, Any]:
    return {"role": role, "concept": f.concept, "unit": f.unit, "start": f.start.isoformat() if f.start else "", "end": f.end.isoformat(), "value": f.value,
            "accession": f.accn, "form": f.form, "accepted_utc": f.accepted.strftime(TIME) if f.accepted else "", "first_seen": f.first_seen,
            "versions": len(f.versions)}


def visible_at(inputs: List[Fact], as_of: AE.AsOf) -> None:
    """A programming-error guard, not a data check: every input of every derived number must have been visible at the as-of moment (acceptance basis: accepted by
    then; observed basis: first seen by then). A restatement accepted after the as-of moment can therefore never reach an earlier result."""
    for f in inputs:
        if as_of.basis == AE.ACCEPTANCE:
            assert f.accepted is not None and f.accepted <= as_of.at, f"input {f.concept} {f.end} accepted {f.accepted} is after the as-of moment {as_of.at}"
        else:
            assert AE.snapshot_time(f.first_seen) <= as_of.at, f"input {f.concept} {f.end} first seen {f.first_seen} is after the as-of moment {as_of.at}"
        for accepted, _, accn in f.versions:
            if as_of.basis == AE.ACCEPTANCE:
                assert accepted is not None and accepted <= as_of.at, f"a version of {f.concept} {f.end} ({accn}) accepted {accepted} leaked past the as-of moment"


def flags_for(inputs: List[Fact], derived: bool) -> List[str]:
    return ["INPUT_RESTATED"] if any(f.restated for f in inputs) else []


def origin_reconstructed(inputs: List[Fact]) -> bool:
    return any(f.reconstructed for f in inputs)


class Builder:
    def __init__(self, view: AE.CompanyView, ticker: str, calendar: Optional[FC.Calendar] = None, metrics_in_scope: Optional[Dict[str, bool]] = None):
        self.view, self.ticker = view, ticker
        self.calendar = calendar or FC.build_calendar(view)
        self.in_scope = metrics_in_scope
        self.table: Dict[Tuple[str, str, FC.PeriodId], Fact] = {}
        self.unclassified = 0
        self.excluded_units = 0
        self.rows: List[Row] = []
        self.checks: List[Dict[str, str]] = []
        self._load()

    def _scales(self) -> Dict[Tuple[str, str], float]:
        """Per (filing, unit), the document's presentation scale: the FINEST (smallest) quantum among all the values that filing carries in that unit. A filing in
        millions has only multiples of a million, so a round 10,000,000 does not look more precise than its neighbours; one value with finer digits shows the scale.
        (A company can change its scale between filings, so the scale belongs to the filing, not to the company.)"""
        out: Dict[Tuple[str, str], float] = {}
        for f in self.view.facts:
            q = MM.quantum(f.val)
            if q > 0:
                key = (f.accn, f.unit)
                out[key] = min(out.get(key, q), q)
        return out

    def tol(self, facts: List[Fact]) -> float:
        """The most an identity over these (rounded) facts can disagree by: half the sum of their documents' quanta, never below one unit for whole-number data."""
        quanta = [f.q for f in facts]
        half = sum(quanta) / 2.0
        return max(1.0, half) if all(q >= 1 for q in quanta) else half

    # ---- the visible facts, matched to the calendar ------------------------------------------------------------------------------------------
    def _load(self) -> None:
        wanted = {c: u for m in list(MM.METRICS.values()) for c, _ in m.concepts for u in [m.unit]}
        wanted.update({c: MM.USD for c in MM.DEBT_CONCEPTS})
        wanted.update({c: MM.USD for c in AE.REVENUE_PRIORITY})
        groups: Dict[Tuple[str, str, FC.PeriodId], List[AE.VisibleFact]] = {}
        for f in self.view.facts:
            if f.concept not in wanted:
                continue
            if f.unit != wanted[f.concept]:
                self.excluded_units += 1
                continue
            pid = self.calendar.classify(f.start, f.end)
            if pid is None:
                self.unclassified += 1
                continue
            groups.setdefault((f.concept, f.unit, pid), []).append(f)
        scales = self.scales = self._scales()
        for key, versions in groups.items():
            versions.sort(key=lambda f: (f.accepted or datetime.min.replace(tzinfo=timezone.utc), f.accn, f.val))
            last = versions[-1]
            self.table[key] = Fact(last.concept, last.unit, last.start, last.end, last.val, last.accn, last.form, last.accepted, last.first_seen, last.reconstructed,
                                   len(versions), [(v.accepted, v.val, v.accn) for v in versions], scales.get((last.accn, last.unit), MM.quantum(last.val) or 1.0), list(versions))

    # ---- lookups ---------------------------------------------------------------------------------------------------------------------------
    def get(self, concept: str, pid: FC.PeriodId) -> Optional[Fact]:
        return self.table.get((concept, self._unit(concept), pid))

    @staticmethod
    def _unit(concept: str) -> str:
        for m in MM.METRICS.values():
            if any(c == concept for c, _ in m.concepts):
                return m.unit
        return MM.USD

    def first_reported(self, metric: MM.Metric, pid: FC.PeriodId) -> Optional[Tuple[Fact, str]]:
        for concept, definition in metric.concepts:
            fact = self.get(concept, pid)
            if fact is not None:
                return fact, definition
        return None

    def definition_of(self, metric: MM.Metric, concept: str) -> str:
        return next(d for c, d in metric.concepts if c == concept)

    def revenue_fact(self, pid: FC.PeriodId) -> Tuple[Optional[Fact], str]:
        """Consolidated revenue for a calendar period through the M2 rules (statement verification is applied by the freshness/gate layer for flagged filings)."""
        candidates = {}
        for concept in AE.REVENUE_PRIORITY:
            f = self.get(concept, pid)
            if f is not None:
                candidates[concept] = AE.PeriodValue(concept, f.value, f.start or f.end, f.end, f.accn, f.accepted, f.reconstructed, f.restated)
        result = AE.consolidate_revenue(candidates)
        if result.value is None:
            return None, result.code
        chosen = self.get(result.concept, pid)
        return chosen, result.code

    def value_fact(self, metric_name: str, pid: FC.PeriodId, concept: Optional[str] = None) -> Optional[Tuple[Fact, str]]:
        """(fact, definition class) for a flow shape. For revenue, the consolidated concept; `concept` forces one concept (compatibility)."""
        if metric_name == MM.REVENUE:
            f, _ = self.revenue_fact(pid)
            if f is None or (concept and f.concept != concept):
                return None
            return f, "CONSOLIDATED"
        metric = MM.METRICS[metric_name]
        if concept:
            f = self.get(concept, pid)
            return (f, self.definition_of(metric, concept)) if f else None
        return self.first_reported(metric, pid)

    def concepts_of(self, metric_name: str) -> List[str]:
        return list(AE.REVENUE_PRIORITY) if metric_name == MM.REVENUE else [c for c, _ in MM.METRICS[metric_name].concepts]

    def common_concept(self, metric_name: str, pids: List[FC.PeriodId]) -> Optional[str]:
        """The first concept (in priority order) for which ALL the given periods have a value: the same tag throughout a derivation."""
        if metric_name == MM.REVENUE:
            found = [self.revenue_fact(p)[0] for p in pids]
            return found[0].concept if all(found) and len({f.concept for f in found}) == 1 else None
        for concept in self.concepts_of(metric_name):
            if all(self.get(concept, p) is not None for p in pids):
                return concept
        return None

    # ---- flows: quarters --------------------------------------------------------------------------------------------------------------------
    def year_pids(self, year: FC.FiscalYear) -> Dict[str, FC.PeriodId]:
        e = year.end
        return {"Q1": FC.PeriodId(FC.Q, e, 1), "Q2": FC.PeriodId(FC.Q, e, 2), "Q3": FC.PeriodId(FC.Q, e, 3), "Q4": FC.PeriodId(FC.Q, e, 4),
                "H1": FC.PeriodId(FC.H1, e, 2), "M9": FC.PeriodId(FC.M9, e, 3), "FY": FC.PeriodId(FC.FY, e, 4)}

    # ---- restatement versions: inputs of one derivation must be of one vintage ---------------------------------------------------------------
    def fact_at(self, f: Fact, vintage: str) -> Fact:
        """The fact as of a vintage: CURRENT = the latest visible version; ORIGINAL = the first visible version (as first reported)."""
        if vintage == "CURRENT" or not f.restated:
            return f
        first = f.raw[0]
        return Fact(first.concept, first.unit, first.start, first.end, first.val, first.accn, first.form, first.accepted, first.first_seen, first.reconstructed, f.n_versions,
                    f.versions, self.scales.get((first.accn, first.unit), MM.quantum(first.val) or 1.0), [first])

    @staticmethod
    def compatible(facts: List[Fact]) -> bool:
        """Version-compatible: no input has versions with different values (a later filing repeating the same figure is not a restatement), or everything comes from one filing. A restated input next to inputs from other filings could be on
        a different accounting basis, so the set is not combined as it stands."""
        return all(not f.restated for f in facts) or len({f.accn for f in facts}) == 1

    def vintage_set(self, facts: List[Fact]) -> Tuple[str, List[Fact]]:
        if self.compatible(facts):
            return "CURRENT", facts
        return "ORIGINAL", [self.fact_at(f, "ORIGINAL") for f in facts]

    def _agree(self, a: float, b: float, facts: List[Fact]) -> bool:
        return abs(a - b) <= self.tol(facts)

    def _row(self, metric: str, pid: FC.PeriodId, year: FC.FiscalYear, value: Optional[float], code: str, source: str = "", concept: str = "", definition: str = "",
             unit: str = "", used: Optional[List[Fact]] = None, roles: Optional[List[str]] = None, flags: Optional[List[str]] = None, check: str = "") -> Row:
        used = used or []
        derived = source == DERIVED
        all_flags = list(flags or []) + flags_for(used, derived)
        spec = MM.METRICS.get(metric)
        if value is not None and spec and spec.expect_positive and value < 0:
            all_flags.append("SIGN_UNEXPECTED")
        if derived and value is not None and used:
            if abs(value) < 2 * self.tol(used):
                all_flags.append("BELOW_PRECISION")
        if used:
            visible_at(used, self.view.as_of)
        row = Row(metric, pid, value, code, source, concept, definition, unit, all_flags, check, [trace(r, f) for r, f in zip(roles or [], used)],
                  year.start_of(pid.slot) if pid.shape == FC.Q else (year.start if pid.shape != FC.INSTANT else None), year.end_of(pid.slot),
                  origin_reconstructed(used) if used else True, max([f.accepted for f in used if f.accepted], default=None))
        self.rows.append(row)
        return row

    def flow_quarters(self, metric_name: str, year: FC.FiscalYear) -> Dict[int, Row]:
        spec = MM.METRICS.get(metric_name)
        additive = True if metric_name == MM.REVENUE else spec.additive
        unit = MM.USD if metric_name == MM.REVENUE else spec.unit
        p = self.year_pids(year)
        out: Dict[int, Row] = {}
        reported: Dict[int, Optional[Tuple[Fact, str]]] = {k: self.value_fact(metric_name, p[f"Q{k}"]) for k in (1, 2, 3, 4)}
        direct = {k: v is not None for k, v in reported.items()}

        def finish(slot: int, rep: Optional[Tuple[Fact, str]], derived_value: Optional[float], derived_inputs: List[Fact], roles: List[str], derived_code: str,
                   concept: Optional[str], vflags: Optional[List[str]] = None) -> None:
            vflags = vflags or []
            if not (year.closed or (slot < 4 and year.end_of(slot) is not None)):
                return                                               # a quarter of an OPEN year that has not been filed yet is not "missing"
            pid = p[f"Q{slot}"]
            if rep is not None:
                fact, definition = rep
                flags: List[str] = []
                check = ""
                if derived_value is not None:
                    compare = self.fact_at(fact, "ORIGINAL") if vflags else fact          # compare like with like: the reported figure at the same vintage
                    if concept == fact.concept and self._agree(compare.value, derived_value, [compare] + derived_inputs):
                        check = "INDEPENDENT_AGREE" + ("_AT_ORIGINAL_VINTAGE" if vflags else "")
                    elif concept == fact.concept:
                        # The filing's own figure is primary evidence and is kept. The year-to-date difference mixes figures from different filings, so a disagreement
                        # cannot tell a restatement or reclassification from an error: it is reported as a disagreement, never as a verified or a blank value.
                        check = "INDEPENDENT_DISAGREE" + ("_AT_ORIGINAL_VINTAGE" if vflags else "")
                        flags.append("CHECK_DISAGREES" + (":MIXED_FILINGS" if len({f.accn for f in [compare] + derived_inputs}) > 1 else ""))
                out[slot] = self._row(metric_name, pid, year, fact.value, "Q_REPORTED", REPORTED, fact.concept, definition, unit, [fact], ["reported"], flags, check)
            elif derived_value is not None:
                out[slot] = self._row(metric_name, pid, year, derived_value, derived_code, DERIVED, concept or "", self._definition(metric_name, concept), unit,
                                      derived_inputs, roles, vflags)
            else:
                missing = "NOT_REPORTED" if not self.has_any_fact(metric_name) else (
                    derived_code if derived_code.endswith(("NOT_DERIVABLE", "NOT_REPORTED", "INCOMPATIBLE")) else "Q_MISSING")
                out[slot] = self._row(metric_name, pid, year, None, missing, unit=unit)

        # slot 1: the 3-month fact from the year start, nothing else
        finish(1, reported[1], None, [], [], "Q_MISSING", None)
        if not additive:
            for k in (2, 3):
                finish(k, reported[k], None, [], [], "Q_MISSING", None)
            finish(4, reported[4], None, [], [], "Q4_NOT_REPORTED", None)
            return out
        # slots 2 and 3: reported, else a year-to-date difference (same concept throughout)
        for slot, cum, prior in ((2, "H1", "Q1"), (3, "M9", "H1")):
            concept = self.common_concept(metric_name, [p[cum], p["Q1"] if prior == "Q1" else p[prior]])
            d_value, d_inputs, roles = None, [], []
            vflags: List[str] = []
            if concept is not None:
                a = self.value_fact(metric_name, p[cum], concept)[0]
                b = self.value_fact(metric_name, p["Q1"] if prior == "Q1" else p[prior], concept)[0]
                label, (a, b) = self.vintage_set([a, b])
                d_value, d_inputs, roles = a.value - b.value, [a, b], [cum, prior]
                vflags = ["VINTAGE_ORIGINAL"] if label == "ORIGINAL" else []
            pair = [p[cum], p["Q1"] if prior == "Q1" else p[prior]]
            code = "Q_FROM_YTD" if concept is not None else ("CONCEPT_INCOMPATIBLE" if all(self.value_fact(metric_name, q) is not None for q in pair) else "Q_MISSING")
            finish(slot, reported[slot], d_value, d_inputs, roles, code, concept, vflags)
        # slot 4: reported inside the 10-K, else FY - M9
        concept = self.common_concept(metric_name, [p["FY"], p["M9"]])
        d_value, d_inputs, roles = None, [], []
        vflags4: List[str] = []
        if concept is not None:
            a = self.value_fact(metric_name, p["FY"], concept)[0]
            b = self.value_fact(metric_name, p["M9"], concept)[0]
            label, (a, b) = self.vintage_set([a, b])
            d_value, d_inputs, roles = a.value - b.value, [a, b], ["FY", "M9"]
            vflags4 = ["VINTAGE_ORIGINAL"] if label == "ORIGINAL" else []
        both = all(self.value_fact(metric_name, p[k]) is not None for k in ("FY", "M9"))
        code = "Q4_DERIVED" if concept is not None else ("CONCEPT_INCOMPATIBLE" if both else "Q4_NOT_DERIVABLE")
        finish(4, reported[4], d_value, d_inputs, roles, code, concept, vflags4)
        self._q4_sum_check(metric_name, year, out, direct, p)
        return out

    def has_any_fact(self, metric_name: str) -> bool:
        names = set(self.concepts_of(metric_name))
        return any(k[0] in names for k in self.table)

    def _have_any(self, metric_name: str, pids: List[FC.PeriodId]) -> bool:
        return any(self.value_fact(metric_name, q) is not None for q in pids)

    def _definition(self, metric_name: str, concept: Optional[str]) -> str:
        if metric_name == MM.REVENUE:
            return "CONSOLIDATED"
        return self.definition_of(MM.METRICS[metric_name], concept) if concept else ""

    def _q4_sum_check(self, metric_name: str, year: FC.FiscalYear, out: Dict[int, Row], direct: Dict[int, bool], p: Dict[str, FC.PeriodId]) -> None:
        """FY - (Q1+Q2+Q3) against FY - M9. Algebraically the same number whenever Q2 or Q3 was derived from year-to-date figures: then it is NOT performed and the row
        says so. It is an independent check only when Q1, Q2 and Q3 are all directly reported."""
        q4 = out.get(4)
        if q4 is None or q4.code != "Q4_DERIVED":
            return
        if not (direct[1] and direct[2] and direct[3]):
            q4.check = "Q4_CHECK_NOT_INDEPENDENT"
            return
        concept = q4.concept
        found = [self.value_fact(metric_name, p[f"Q{k}"], concept) for k in (1, 2, 3)]
        fy_hit = self.value_fact(metric_name, p["FY"], concept)
        if any(h is None for h in found) or fy_hit is None:      # the reported quarters use another tag: not comparable, so the check is not performed
            q4.check = "Q4_CHECK_NOT_COMPARABLE"
            return
        m9_hit = self.value_fact(metric_name, p["M9"], concept)
        facts, fy = [h[0] for h in found], fy_hit[0]
        label, vset = self.vintage_set([fy, m9_hit[0]] + facts)
        fy_v, m9_v, facts_v = vset[0], vset[1], vset[2:]
        alt, base = fy_v.value - sum(f.value for f in facts_v), fy_v.value - m9_v.value
        suffix = "_AT_ORIGINAL_VINTAGE" if label == "ORIGINAL" else ""
        if self._agree(alt, base, vset):
            q4.check = "Q4_CHECK_INDEPENDENT_AGREE" + suffix
        else:
            q4.value, q4.code, q4.check = None, "Q_CONFLICT", "Q4_CHECK_INDEPENDENT_CONFLICT"
            q4.flags.append("REPORTED_QUARTERS_DISAGREE_WITH_YTD")

    # ---- instants ---------------------------------------------------------------------------------------------------------------------------
    def instants(self, year: FC.FiscalYear) -> None:
        for name, spec in MM.METRICS.items():
            if spec.kind != MM.INSTANT:
                continue
            for slot in (1, 2, 3, 4):
                if year.end_of(slot) is None:
                    continue
                pid = FC.PeriodId(FC.INSTANT, year.end, slot)
                hit = self.first_reported(spec, pid)
                if hit is None:
                    self._row(name, pid, year, None, "NOT_REPORTED", unit=spec.unit)
                    continue
                fact, definition = hit
                self._row(name, pid, year, fact.value, "REPORTED", REPORTED, fact.concept, definition, spec.unit, [fact], ["reported"])
        self._debt(year)
        self._balance_identity(year)

    def _debt(self, year: FC.FiscalYear) -> None:
        for slot in (1, 2, 3, 4):
            if year.end_of(slot) is None:
                continue
            pid = FC.PeriodId(FC.INSTANT, year.end, slot)
            have = {c: self.get(c, pid) for c in MM.DEBT_CONCEPTS}
            present = {c: f for c, f in have.items() if f is not None}
            if not present:
                self._row("debt", pid, year, None, "DEBT_NOT_REPORTED", unit=MM.USD)          # never zero
                continue
            complete = [r for r in MM.DEBT_RECIPES if all(have[c] is not None for c in r.required)]
            if not complete:
                self._row("debt", pid, year, None, "DEBT_PARTIAL", unit=MM.USD, flags=["PIECES:" + ",".join(sorted(present))])
                continue
            recipe = complete[0]
            pieces = [have[c] for c in recipe.required] + [have[c] for c in recipe.optional if have[c] is not None]
            roles = list(recipe.required) + [c for c in recipe.optional if have[c] is not None]
            flags = []
            for other in complete[1:]:
                alt = [have[c] for c in other.required] + [have[c] for c in other.optional if have[c] is not None]
                total = sum(f.value for f in pieces)
                if abs(total - sum(f.value for f in alt)) > self.tol(pieces + alt):
                    flags.append(f"DEBT_RECIPES_DISAGREE:{recipe.name}/{other.name}")
            self._row("debt", pid, year, sum(f.value for f in pieces), f"DEBT_{recipe.name}", DERIVED if len(pieces) > 1 else REPORTED, "+".join(roles), recipe.definition,
                      MM.USD, pieces, roles, flags)

    def _balance_identity(self, year: FC.FiscalYear) -> None:
        for slot in (1, 2, 3, 4):
            if year.end_of(slot) is None:
                continue
            pid = FC.PeriodId(FC.INSTANT, year.end, slot)
            a = self.first_reported(MM.METRICS["total_assets"], pid)
            le = self.first_reported(MM.METRICS["liabilities_and_equity"], pid)
            if a and le:
                ok = abs(a[0].value - le[0].value) <= self.tol([a[0], le[0]])
                self.checks.append({"period_end": year.end_of(slot).isoformat(), "check": "ASSETS_EQUAL_LIABILITIES_AND_EQUITY", "status": "AGREE" if ok else "CONFLICT",
                                    "detail": f"{a[0].value} vs {le[0].value}"})
            li, eq = self.first_reported(MM.METRICS["total_liabilities"], pid), self.first_reported(MM.METRICS["equity"], pid)
            if a and li and eq and eq[1] == "INCLUDES_NCI":
                ok = abs(a[0].value - (li[0].value + eq[0].value)) <= self.tol([a[0], li[0], eq[0]])
                self.checks.append({"period_end": year.end_of(slot).isoformat(), "check": "ASSETS_EQUAL_LIABILITIES_PLUS_EQUITY", "status": "AGREE" if ok else "CONFLICT",
                                    "detail": f"{a[0].value} vs {li[0].value}+{eq[0].value}"})

    # ---- TTM --------------------------------------------------------------------------------------------------------------------------------
    def ttm(self, metric_name: str, year: FC.FiscalYear, quarters: Dict[Tuple[date, int], Row]) -> None:
        spec = MM.METRICS.get(metric_name)
        if spec is not None and not spec.additive:
            for slot in (1, 2, 3, 4):
                if year.end_of(slot) and (year.closed or slot < 4):
                    self.ttm_rows.append(Row(metric_name, FC.PeriodId(FC.Q, year.end, slot), None, "NOT_ADDITIVE", period_end=year.end_of(slot)))
            return
        prior = self.calendar.previous_year(year)
        for slot in (1, 2, 3, 4):
            end = year.end_of(slot)
            if end is None:
                continue
            pid = FC.PeriodId(FC.Q, year.end, slot)
            if slot == 4:
                if year.closed:
                    self._ttm_fy(metric_name, year, quarters, pid, end)
                continue
            if prior is None or not prior.closed:
                self.ttm_rows.append(Row(metric_name, pid, None, "TTM_NOT_AVAILABLE", flags=["NO_PRIOR_YEAR"], period_end=end))
                continue
            if not self.calendar.contiguous(prior, year) or "CALENDAR_BREAK" in year.flags:
                self.ttm_rows.append(Row(metric_name, pid, None, "TTM_CALENDAR_BREAK", period_end=end))
                continue
            cum = {1: "Q1", 2: "H1", 3: "M9"}[slot]
            pp, py = self.year_pids(prior), self.year_pids(year)
            pids = [pp["FY"], py[cum], pp[cum]]
            concept = self.common_concept(metric_name, pids)
            if concept is None:
                missing = [n for n, q in zip(("FY(prior)", f"YTD({cum})", f"YTD({cum}, prior)"), pids) if self.value_fact(metric_name, q) is None]
                self.ttm_rows.append(Row(metric_name, pid, None, "TTM_NOT_AVAILABLE" if missing else "CONCEPT_INCOMPATIBLE", flags=["MISSING:" + ",".join(missing)] if missing else [],
                                         period_end=end))
                continue
            label, (fy_p, ytd, ytd_p) = self.vintage_set([self.value_fact(metric_name, q, concept)[0] for q in pids])
            span = (end - prior.end_of(slot)).days if prior.end_of(slot) else 0
            if not 350 <= span <= 380:
                self.ttm_rows.append(Row(metric_name, pid, None, "TTM_CALENDAR_BREAK", flags=[f"SPAN_{span}_DAYS"], period_end=end))
                continue
            value = fy_p.value + ytd.value - ytd_p.value
            used = [fy_p, ytd, ytd_p]
            check = "TTM_CHECK_NOT_INDEPENDENT"
            # method A is independent only when the four discrete quarters are all DIRECTLY reported
            qrows = [quarters.get((year.end, k)) for k in range(slot, 0, -1)] + [quarters.get((prior.end, k)) for k in range(4, slot, -1)]
            # a quarter of the window whose figures contradict each other: a conflict, or a failed independent check at ANY vintage (INDEPENDENT_DISAGREE and
            # INDEPENDENT_DISAGREE_AT_ORIGINAL_VINTAGE; Codex MVP review 2026-12-04: the original-vintage failures were missed)
            window_issue = ["QUARTER_CHECK_ISSUE_IN_WINDOW"] if any(r is not None and window_conflict(r.code, r.check) for r in qrows) else []
            vintage_flags: List[str] = []
            if all(r is not None and r.code == "Q_REPORTED" and r.concept == concept for r in qrows):
                qfacts = [self.fact_at(self.value_fact(metric_name, r.pid, concept)[0], label) for r in qrows]    # the quarters at the SAME vintage as the cumulative figures
                total = sum(f.value for f in qfacts)
                if abs(total - value) <= self.tol(qfacts + used):
                    check, vintage_flags = self._published_agreement(metric_name, qrows, concept, value, used)
                else:
                    self.ttm_rows.append(Row(metric_name, pid, None, "TTM_CONFLICT", flags=["QUARTERS_DISAGREE_WITH_CUMULATIVE"], period_end=end))
                    continue
            self._ttm_row(metric_name, pid, year, end, value, "TTM_FY_PLUS_YTD_DELTA", concept, used, ["FY(prior)", f"YTD({cum})", f"YTD({cum}, prior)"], check,
                          window_issue + (["VINTAGE_ORIGINAL"] if label == "ORIGINAL" else []) + vintage_flags)

    def _published_agreement(self, metric_name: str, qrows: List[Row], concept: str, value: float, used: List[Fact]) -> Tuple[str, List[str]]:
        """The quarters agreed with the cumulative figures at ONE vintage. TTM_CHECK_INDEPENDENT_AGREE is claimed only if the four quarters AS PUBLISHED in this dataset add up
        to the TTM value AS PUBLISHED (docs/M3_METHODOLOGY.md: reported quarters against reported cumulative figures). Otherwise the agreement held only at another vintage
        (a restatement of the cumulative figure that the published quarters do not reflect, or the other way round): the row says TTM_CHECK_NOT_INDEPENDENT and
        CHECK_AT_OTHER_VINTAGE, and its value is unchanged."""
        current = [self.value_fact(metric_name, r.pid, concept)[0] for r in qrows]
        if all(r.value is not None for r in qrows) and abs(sum(r.value for r in qrows) - value) <= self.tol(current + used):
            return "TTM_CHECK_INDEPENDENT_AGREE", []
        return "TTM_CHECK_NOT_INDEPENDENT", ["CHECK_AT_OTHER_VINTAGE"]

    def _ttm_fy(self, metric_name: str, year: FC.FiscalYear, quarters: Dict[Tuple[date, int], Row], pid: FC.PeriodId, end: date) -> None:
        fy = self.value_fact(metric_name, self.year_pids(year)["FY"])
        if fy is None or not year.closed:
            self.ttm_rows.append(Row(metric_name, pid, None, "TTM_NOT_AVAILABLE", flags=["FY_NOT_REPORTED"], period_end=end))
            return
        fact, _ = fy
        check, flags = "TTM_CHECK_NOT_INDEPENDENT", []
        qrows = [quarters.get((year.end, k)) for k in (1, 2, 3, 4)]
        if all(r is not None and r.code == "Q_REPORTED" and r.concept == fact.concept for r in qrows):
            label, vset = self.vintage_set([fact] + [self.value_fact(metric_name, r.pid, fact.concept)[0] for r in qrows])
            fact_v, qfacts = vset[0], vset[1:]
            if abs(sum(f.value for f in qfacts) - fact_v.value) <= self.tol([fact_v] + qfacts):
                check, flags = self._published_agreement(metric_name, qrows, fact.concept, fact.value, [fact])     # the value published is the LATEST annual figure
            else:
                self.ttm_rows.append(Row(metric_name, pid, None, "TTM_CONFLICT", flags=["QUARTERS_DISAGREE_WITH_FY"], period_end=end))
                return
        self._ttm_row(metric_name, pid, year, end, fact.value, "TTM_FY_REPORTED", fact.concept, [fact], ["FY"], check, flags)

    def _ttm_row(self, metric_name: str, pid: FC.PeriodId, year: FC.FiscalYear, end: date, value: float, code: str, concept: str, used: List[Fact], roles: List[str],
                 check: str, extra_flags: Optional[List[str]] = None) -> None:
        visible_at(used, self.view.as_of)
        self.ttm_rows.append(Row(metric_name, pid, value, code, DERIVED, concept, "", MM.USD if metric_name == MM.REVENUE else MM.METRICS[metric_name].unit,
                                 flags_for(used, True) + list(extra_flags or []), check, [trace(r, f) for r, f in zip(roles, used)], None, end, origin_reconstructed(used),
                                 max([f.accepted for f in used if f.accepted], default=None)))

    def cover_shares(self) -> None:
        """Shares outstanding at the COVER date of each 10-K/10-Q (not a period-end balance); the latest visible version per filing."""
        by_accn: Dict[str, AE.VisibleFact] = {}
        for f in self.view.facts:
            if f.concept == MM.COVER_SHARES.concepts[0][0] and f.unit == MM.SHARES and f.form[:4] in ("10-K", "10-Q"):
                if f.accn not in by_accn or (f.accepted or datetime.min.replace(tzinfo=timezone.utc)) >= (by_accn[f.accn].accepted or datetime.min.replace(tzinfo=timezone.utc)):
                    by_accn[f.accn] = f
        for accn, f in sorted(by_accn.items(), key=lambda kv: kv[1].end):
            fact = Fact(f.concept, f.unit, None, f.end, f.val, f.accn, f.form, f.accepted, f.first_seen, f.reconstructed, 1, [(f.accepted, f.val, f.accn)], 1.0)
            visible_at([fact], self.view.as_of)
            self.rows.append(Row("shares_outstanding_cover", None, f.val, "REPORTED_AT_COVER_DATE", REPORTED, f.concept, "COVER", MM.SHARES, [], "", [trace("reported", fact)],
                                 None, f.end, f.reconstructed, f.accepted))

    # ---- everything ---------------------------------------------------------------------------------------------------------------------------
    def build(self) -> CompanyQuarterly:
        self.ttm_rows: List[Row] = []
        flow_names = [MM.REVENUE] + [n for n, m in MM.METRICS.items() if m.kind == MM.FLOW]
        for year in self.calendar.years:
            quarters: Dict[Tuple[date, int], Row] = {}
            for name in flow_names:
                if self.in_scope is not None and not self.in_scope.get(name, True) and name != MM.REVENUE:
                    self._row(name, FC.PeriodId(FC.Q, year.end, 1), year, None, "OUT_OF_LEDGER_SCOPE", unit=MM.METRICS[name].unit)
                    continue
                rows = self.flow_quarters(name, year)
                quarters.update({(year.end, k): r for k, r in rows.items()})
                self._remember(name, year, rows)
            if self.in_scope is None or self.in_scope.get("total_assets", True):
                self.instants(year)
        for name in flow_names:
            if self.in_scope is not None and not self.in_scope.get(name, True) and name != MM.REVENUE:
                continue
            for year in self.calendar.years:
                self.ttm(name, year, self._quarter_rows.get(name, {}))
        self.cover_shares()
        status = self._revenue_status()
        fy = {}
        for year in self.calendar.years:
            fact, _ = self.revenue_fact(self.year_pids(year)["FY"])
            if fact is not None and year.closed:
                fy[year.end] = fact.value
        return CompanyQuarterly(self.view.cik10, self.ticker, self.calendar, self.rows, self.ttm_rows, self.checks, self.unclassified, self.excluded_units, status, fy)

    def _revenue_status(self) -> Dict[date, str]:
        """For each period end of the calendar: is the required metric (revenue) settled for the filing of that period, and if not, why."""
        out: Dict[date, str] = {}
        quarters = getattr(self, "_quarter_rows", {}).get(MM.REVENUE, {})
        for year in self.calendar.years:
            p = self.year_pids(year)
            for slot in (1, 2, 3, 4):
                end = year.end_of(slot)
                if end is None or (slot == 4 and not year.closed):
                    continue
                pid = p["FY"] if slot == 4 else p[f"Q{slot}"]
                fact, code = self.revenue_fact(pid)
                row = quarters.get((year.end, slot))
                if slot < 4 and row is not None and row.value is not None:
                    out[end] = "TOTAL_REVENUES_CONCEPT" if code == "TOTAL_REVENUES_CONCEPT" and fact is not None else "OK"
                elif fact is not None:
                    out[end] = "TOTAL_REVENUES_CONCEPT" if code == "TOTAL_REVENUES_CONCEPT" else "OK"
                else:
                    out[end] = code if code in ("AMBIGUOUS", "COMPONENT_ONLY", "NOT_REPORTED") else (row.code if row is not None else code)
        return out

    _quarter_rows: Dict[str, Dict[Tuple[date, int], Row]]

    def _remember(self, name: str, year: FC.FiscalYear, rows: Dict[int, Row]) -> None:
        if not hasattr(self, "_quarter_rows"):
            self._quarter_rows = {}
        self._quarter_rows.setdefault(name, {}).update({(year.end, k): r for k, r in rows.items()})


def build_company_quarterly(view: AE.CompanyView, ticker: str, metrics_in_scope: Optional[Dict[str, bool]] = None) -> CompanyQuarterly:
    return Builder(view, ticker, metrics_in_scope=metrics_in_scope).build()
