"""Build, document and gate the quarterly dataset (M3.6): quarters, derived Q4, TTM, balance-sheet items, calendars, freshness, issues, manifest.

Long format (one row per company, period and metric) so that every value keeps its own code, flags, check and input trace. Everything is deterministic: the same ledger, policies
and statement checks give byte-identical files. Standard `build_*` functions never touch the network.
"""

import hashlib
import json
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import annual_dataset as AD
import annual_extract as AE
import fiscal_calendar as FC
import ledger
import ledger_scope
import ledger_seed
import ledger_v2
import m3_metrics as MM
import provenance
import quarterly as QT
import quarterly_freshness as QF
import statement_check as SC

FORMAT = "quarterly_dataset v1"
QUARTERLY_COLUMNS = ["cik", "ticker", "fiscal_year_end", "fiscal_year", "fiscal_quarter", "metric", "period_start", "period_end", "value", "unit", "concept", "definition", "code",
                     "source", "flags", "check", "origin", "accepted_utc", "accession", "currentness", "inputs"]
TTM_COLUMNS = ["cik", "ticker", "fiscal_year_end", "fiscal_year", "fiscal_quarter", "metric", "period_end", "ttm_value", "unit", "concept", "code", "check", "flags", "origin",
               "accepted_utc", "currentness", "inputs"]
RELIABILITY_COLUMNS = ["cik", "ticker", "table", "metric", "fiscal_year_end", "fiscal_year", "fiscal_quarter", "period_end", "reliability", "reason", "value", "currentness"]
# The machine-readable list of inputs a consumer (screening, scoring) must not trust blindly. `reliability` is one of:
VALUE_WITHHELD_CONFLICT = "VALUE_WITHHELD_CONFLICT"            # the value is EMPTY because the figures it rests on contradict each other (Q_CONFLICT, TTM_CONFLICT)
VALUE_KEPT_CHECK_DISAGREES = "VALUE_KEPT_CHECK_DISAGREES"      # a reported quarter is published as filed, but the year-to-date difference disagrees (INDEPENDENT_DISAGREE)
VALUE_KEPT_STATEMENT_DISAGREES = "VALUE_KEPT_STATEMENT_DISAGREES"  # published, but the filing's own income statement disagrees
VALUE_KEPT_WINDOW_CONFLICT = "VALUE_KEPT_WINDOW_CONFLICT"      # a TTM from cumulative figures is published, but its window holds a Q_CONFLICT quarter or one whose independent check failed at ANY vintage (INDEPENDENT_DISAGREE, INDEPENDENT_DISAGREE_AT_ORIGINAL_VINTAGE): flag QUARTER_CHECK_ISSUE_IN_WINDOW (bases may be mixed)
CALENDAR_COLUMNS = ["cik", "ticker", "fiscal_year_start", "fiscal_year_end", "closed", "q1_end", "q2_end", "q3_end", "flags"]
FRESHNESS_COLUMNS = ["cik", "ticker", "as_of_utc", "status", "issues", "info", "last_filing_accepted_utc", "last_filing_age_days", "expected_next_period_end",
                     "statutory_outer_deadline", "unclassified_facts"]
README_TEXT = """# quarterly_engineering_v1 (engineering use only)

Written by the pipeline (`quarterly_dataset.build_quarterly_dataset`) with every publication of this dataset.

* NOT survivorship-bias-free and NOT for backtesting (the Nov-2026 engineering universe). RECONSTRUCTED rows are placed in time from a later observation by filing acceptance time;
  they are not verified point-in-time data.
* Every value is REPORTED (read from a filing), DERIVED (by a written formula from compatible inputs, listed in `inputs`) or EMPTY with a reason `code`. Nothing is estimated:
  a missing metric is `NOT_REPORTED`, missing debt is never zero, EPS and weighted shares are never derived, and a TTM is only computed from consistent periods.
* `inputs` (derived values only) lists each input as `role|concept|start|end|value|accession|form|accepted_utc|first_seen`; a reported value names its filing in `accession`. The as-of moment and
  basis of the whole dataset are in `MANIFEST.json`, not repeated per row (so an unchanged value is byte-identical from one publication to the next).
* `check` says how a value was cross-checked and whether the check was INDEPENDENT; a check that is only the same arithmetic says `NOT_INDEPENDENT` and is not verification.
* `currentness` is CURRENT only if the company has no freshness issue (overdue filing, stale filings, deregistration, missing facts, unsettled revenue); `freshness.csv` says why not.
* `unreliable_inputs.csv` is the MACHINE-READABLE list of values a consumer must not trust blindly: one row per quarterly or TTM row that is withheld because the figures it rests on
  contradict each other (`VALUE_WITHHELD_CONFLICT`), published as filed but contradicted by a cross-check (`VALUE_KEPT_CHECK_DISAGREES`, `VALUE_KEPT_STATEMENT_DISAGREES`), or a TTM from cumulative
  figures whose window holds a quarter withheld for a conflict or whose independent check failed, at the current or the original vintage (`VALUE_KEPT_WINDOW_CONFLICT`, flag
  `QUARTER_CHECK_ISSUE_IN_WINDOW`; the bases of its inputs may differ, for example after a restatement). Later milestones (M4 extended fields, M5 rule engine) must exclude or down-weight these rows by key
  (`cik`, `table`, `metric`, `period_end`); a row that is not listed has no known conflict, which is not a proof of correctness. The file is derived from `quarterly.csv` and `ttm.csv` by fixed rules and the
  independent checker re-derives it.
* `calendar.csv` is each company's fiscal calendar as built from its own filings; periods are never identified by duration alone.
* `MANIFEST.json` fingerprints every input and output. Research data, not investment advice.
"""


def _scope_of_ledger(ledger_dir: Path) -> ledger_scope.Scope:
    scope_file = Path(ledger_dir) / ledger_seed.SCOPE_FILE
    scope_id = json.loads(scope_file.read_text(encoding="utf-8")).get("scope_id") if scope_file.exists() else ledger_scope.SCOPE_ID
    return MM.M3 if scope_id == MM.M3.scope_id else ledger_scope.M2


def _fmt(moment: Optional[datetime]) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ") if moment else ""


def _num(value: Optional[float]) -> str:
    if value is None:
        return ""
    return str(int(value)) if float(value) == int(value) else repr(float(value))


def _public_float(view: AE.CompanyView) -> Optional[float]:
    facts = [f for f in view.facts if f.concept == "EntityPublicFloat" and f.unit == "USD"]
    return max(facts, key=lambda f: (f.end, f.accepted or datetime.min.replace(tzinfo=timezone.utc))).val if facts else None


OK_STATEMENT = ("STATEMENT_ROW", "DERIVED_SEGMENT_SUM")


def load_statement_checks(path: Optional[Path]) -> Dict[str, Dict[str, str]]:
    """accession -> the check row (statement_checks_quarterly.csv; same columns as the annual statement checks)."""
    if path is None or not Path(path).exists():
        return {}
    return {r["accession"]: r for r in sorted(ledger.read_csv(Path(path)), key=lambda r: (r["retrieved_utc"], r["accession"]))}


def apply_statements(result: QT.CompanyQuarterly, view: AE.CompanyView, checks: Dict[str, Dict[str, str]]) -> None:
    """Combine the ledger's revenue with the filing's OWN income statement for the same period (the 3-month column of a 10-Q, the 12-month column of a 10-K).
    Agreement within the statement's rounding verifies; where the ledger has nothing settled the statement's figure is used and labelled; a disagreement is a conflict.
    The statement keeps its TRUE retrieval time and is OBSERVED only if the pipeline saw the filing arrive first; nothing is back-dated."""
    seed = view.seed_snapshot
    for filing in view.filings:
        check = checks.get(filing["accession_number"])
        if not check or check["status"] not in OK_STATEMENT or not check["value_usd"]:
            continue
        period = AE.parse_day(check["period_end"])
        if period is None or period not in result.revenue_status:
            continue
        value, tolerance = float(check["value_usd"]), max(int(check["scale"] or 1), 1) / 2
        derived = check["status"] == "DERIVED_SEGMENT_SUM"
        first_seen = filing.get("_first_seen", seed)
        observed = first_seen != seed and check["retrieved_utc"] >= AE.snapshot_time(first_seen).strftime("%Y-%m-%dT%H:%M:%SZ")
        trace = {"role": "statement", "accession": check["accession"], "status": check["status"], "label": check["label"], "value_usd": value,
                 "retrieved_utc": check["retrieved_utc"], "page_sha256": check["page_sha256"]}
        status = result.revenue_status[period]
        rows = [r for r in result.rows if r.metric == MM.REVENUE and r.pid and r.pid.shape == FC.Q and r.pid.slot < 4 and r.period_end == period]
        if filing["form"].startswith("10-Q") and rows:
            row = rows[0]
            if row.value is None:
                row.value, row.code, row.source, row.concept, row.definition = value, "Q_DERIVED_FROM_STATEMENT" if derived else "Q_RESOLVED_BY_STATEMENT", "STATEMENT", check["label"], "STATEMENT"
                row.inputs, row.check, row.reconstructed = [trace], "STATEMENT_ONLY", not observed
                row.flags = [f for f in row.flags if f != "INPUT_RESTATED"] + (["DERIVED"] if derived else [])
                result.revenue_status[period] = "OK"
            elif abs(row.value - value) <= tolerance:
                row.check = "STATEMENT_AGREES"
                row.inputs = row.inputs + [trace]
                result.revenue_status[period] = "OK"
            else:
                row.flags = row.flags + ["STATEMENT_DISAGREES"]
                result.revenue_status[period] = "STATEMENT_CONFLICT"
        elif filing["form"].startswith("10-K"):
            fy = result.fy_revenue.get(period)
            if fy is None or status in ("AMBIGUOUS", "COMPONENT_ONLY", "NOT_REPORTED") or status.startswith("Q"):
                result.revenue_status[period] = "OK"
            elif abs(fy - value) <= tolerance:
                result.revenue_status[period] = "OK"
            else:
                result.revenue_status[period] = "STATEMENT_CONFLICT"


def compute(ledger_dir: Path, members: List[Any], as_of: AE.AsOf, policy: QF.QuarterlyFreshnessPolicy, checks: Optional[Dict[str, Dict[str, str]]] = None
            ) -> List[Tuple[QT.CompanyQuarterly, QF.CompanyFreshness]]:
    ledger_dir = Path(ledger_dir)
    seed = AE.seed_snapshot_id(ledger_dir)
    captures = ledger.read_csv(ledger_dir / "captures.csv")
    events = ledger_v2.load_events(ledger_dir)
    in_scope = MM.metric_concepts_in_scope(_scope_of_ledger(ledger_dir))
    out = []
    for m in members:
        view = AE.load_company_view(ledger_dir, m.cik10, as_of, seed, captures, events, taxonomies=("us-gaap", "dei"), include_instants=True)
        result = QT.build_company_quarterly(view, m.primary_ticker, in_scope)
        apply_statements(result, view, {a: c for a, c in (checks or {}).items() if c["accepted_utc"] <= as_of.at.strftime("%Y-%m-%dT%H:%M:%SZ")
                                        and (as_of.basis == AE.ACCEPTANCE or c["retrieved_utc"] <= as_of.at.strftime("%Y-%m-%dT%H:%M:%SZ"))})
        fresh = QF.assess_company(view, m.primary_ticker, result.calendar, policy, {f.accn for f in view.facts}, result.revenue_status, _public_float(view))
        out.append((result, fresh))
    return out


def trace_text(inputs: List[Dict[str, Any]]) -> str:
    """The input trace of a DERIVED value, compact: `role|concept|start|end|value|accession|form|accepted_utc|first_seen` per input, joined by ` ; `. (A reported value carries
    its filing in the `accession` column instead.) The as-of moment and basis of the whole dataset are in MANIFEST.json."""
    return " ; ".join("|".join(str(i.get(k, "")) for k in ("role", "concept", "start", "end", "value", "accession", "form", "accepted_utc", "first_seen")) for i in inputs)


def _fiscal_cells(row: QT.Row) -> Tuple[str, str, str]:
    if row.pid is None:
        return "", "", ""
    return row.pid.fiscal_year_end.isoformat(), str(row.pid.fiscal_year_end.year), (str(row.pid.slot) if row.pid.shape != FC.FY else "4")


def quarterly_rows(results: List[Tuple[QT.CompanyQuarterly, QF.CompanyFreshness]]) -> List[Dict[str, Any]]:
    rows = []
    for company, fresh in results:
        for r in company.rows:
            fye, fy, fq = _fiscal_cells(r)
            rows.append({"cik": company.cik10, "ticker": company.ticker, "fiscal_year_end": fye, "fiscal_year": fy, "fiscal_quarter": fq, "metric": r.metric,
                         "period_start": r.period_start.isoformat() if r.period_start else "", "period_end": r.period_end.isoformat() if r.period_end else "",
                         "value": _num(r.value), "unit": r.unit, "concept": r.concept, "definition": r.definition, "code": r.code, "source": r.source,
                         "flags": ";".join(r.flags), "check": r.check, "origin": "RECONSTRUCTED" if r.reconstructed else "OBSERVED", "accepted_utc": _fmt(r.accepted),
                         "accession": r.inputs[0].get("accession", "") if r.source in ("REPORTED", "STATEMENT") and r.inputs else "", "currentness": fresh.status,
                         "inputs": trace_text(r.inputs) if r.source not in ("REPORTED", "") and r.inputs else ""})
    return sorted(rows, key=lambda x: (x["cik"], x["fiscal_year_end"], x["fiscal_quarter"], x["metric"], x["period_end"]))


def ttm_rows(results: List[Tuple[QT.CompanyQuarterly, QF.CompanyFreshness]], as_of: AE.AsOf) -> List[Dict[str, Any]]:
    rows = []
    for company, fresh in results:
        for r in company.ttm:
            fye, fy, fq = _fiscal_cells(r)
            rows.append({"cik": company.cik10, "ticker": company.ticker, "fiscal_year_end": fye, "fiscal_year": fy, "fiscal_quarter": fq, "metric": r.metric,
                         "period_end": r.period_end.isoformat() if r.period_end else "", "ttm_value": _num(r.value), "unit": r.unit, "concept": r.concept, "code": r.code,
                         "check": r.check, "flags": ";".join(r.flags), "origin": "RECONSTRUCTED" if r.reconstructed else "OBSERVED", "accepted_utc": _fmt(r.accepted),
                         "currentness": fresh.status, "inputs": trace_text(r.inputs) if r.inputs else ""})
    return sorted(rows, key=lambda x: (x["cik"], x["fiscal_year_end"], x["fiscal_quarter"], x["metric"]))


def reliability_rows(quarterly: List[Dict[str, Any]], ttm: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The list of unreliable inputs, derived from the PUBLISHED rows by fixed rules (so a consumer or a checker can re-derive it)."""
    out: List[Dict[str, Any]] = []

    def add(table: str, r: Dict[str, Any], reliability: str, reason: str, value: str) -> None:
        out.append({"cik": r["cik"], "ticker": r["ticker"], "table": table, "metric": r["metric"], "fiscal_year_end": r["fiscal_year_end"], "fiscal_year": r["fiscal_year"],
                    "fiscal_quarter": r["fiscal_quarter"], "period_end": r["period_end"], "reliability": reliability, "reason": reason, "value": value, "currentness": r["currentness"]})
    for r in quarterly:
        flags = r["flags"].split(";") if r["flags"] else []
        if r["code"] == "Q_CONFLICT":
            add("quarterly", r, VALUE_WITHHELD_CONFLICT, r["check"] or r["code"], r["value"])
        elif r["check"].startswith("INDEPENDENT_DISAGREE"):
            add("quarterly", r, VALUE_KEPT_CHECK_DISAGREES, r["check"], r["value"])
        elif "STATEMENT_DISAGREES" in flags:
            add("quarterly", r, VALUE_KEPT_STATEMENT_DISAGREES, "STATEMENT_DISAGREES", r["value"])
    for r in ttm:
        flags = r["flags"].split(";") if r["flags"] else []
        if r["code"] == "TTM_CONFLICT":
            add("ttm", r, VALUE_WITHHELD_CONFLICT, r["code"], r["ttm_value"])
        elif r["ttm_value"] != "" and "QUARTER_CHECK_ISSUE_IN_WINDOW" in flags:
            add("ttm", r, VALUE_KEPT_WINDOW_CONFLICT, "QUARTER_CHECK_ISSUE_IN_WINDOW", r["ttm_value"])
    return sorted(out, key=lambda x: (x["cik"], x["table"], x["metric"], x["period_end"]))


def calendar_rows(results: List[Tuple[QT.CompanyQuarterly, QF.CompanyFreshness]]) -> List[Dict[str, Any]]:
    rows = []
    for company, _ in results:
        cal = company.calendar
        for y in cal.years:
            rows.append({"cik": company.cik10, "ticker": company.ticker, "fiscal_year_start": y.start.isoformat(), "fiscal_year_end": y.end.isoformat(),
                         "closed": "yes" if y.closed else "no (expected end)", "q1_end": y.quarter_ends.get(1, "") and y.quarter_ends[1].isoformat(),
                         "q2_end": y.quarter_ends.get(2, "") and y.quarter_ends[2].isoformat(), "q3_end": y.quarter_ends.get(3, "") and y.quarter_ends[3].isoformat(),
                         "flags": ";".join(y.flags + (cal.flags if y is cal.years[0] else []))})
        if not cal.years:
            rows.append({"cik": company.cik10, "ticker": company.ticker, "fiscal_year_start": "", "fiscal_year_end": "", "closed": "", "q1_end": "", "q2_end": "", "q3_end": "",
                         "flags": ";".join(cal.flags)})
    return sorted(rows, key=lambda x: (x["cik"], x["fiscal_year_end"]))


def freshness_rows(results: List[Tuple[QT.CompanyQuarterly, QF.CompanyFreshness]]) -> List[Dict[str, Any]]:
    return sorted(({"cik": c.cik10, "ticker": c.ticker, "as_of_utc": _fmt(f.as_of), "status": f.status, "issues": ";".join(sorted({code for code, _ in f.issues})),
                    "info": ";".join(sorted({code for code, _ in f.info})), "last_filing_accepted_utc": _fmt(f.last_filing_accepted),
                    "last_filing_age_days": "" if f.last_filing_age_days is None else str(f.last_filing_age_days),
                    "expected_next_period_end": f.expected_next_period_end.isoformat() if f.expected_next_period_end else "",
                    "statutory_outer_deadline": f.statutory_outer_deadline.isoformat() if f.statutory_outer_deadline else "", "unclassified_facts": str(c.unclassified)}
                   for c, f in results), key=lambda x: x["cik"])


def _counts(values) -> Dict[str, int]:
    out: Dict[str, int] = {}
    for v in values:
        out[v or ""] = out.get(v or "", 0) + 1
    return dict(sorted(out.items()))


def build_quarterly_dataset(ledger_dir: Path, members: List[Any], as_of: AE.AsOf, policy_path: Path, out_dir: Path, prov: Optional[provenance.Provenance] = None,
                            extra: Optional[Dict[str, Any]] = None, statement_checks_path: Optional[Path] = None) -> Dict[str, Any]:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    policy = QF.QuarterlyFreshnessPolicy.load(policy_path)
    results = compute(ledger_dir, members, as_of, policy, load_statement_checks(statement_checks_path))
    quarterly, ttm = quarterly_rows(results), ttm_rows(results, as_of)
    ledger.write_csv(out_dir / "quarterly.csv", QUARTERLY_COLUMNS, quarterly)
    ledger.write_csv(out_dir / "ttm.csv", TTM_COLUMNS, ttm)
    reliability = reliability_rows(quarterly, ttm)
    ledger.write_csv(out_dir / "unreliable_inputs.csv", RELIABILITY_COLUMNS, reliability)
    ledger.write_csv(out_dir / "calendar.csv", CALENDAR_COLUMNS, calendar_rows(results))
    ledger.write_csv(out_dir / "freshness.csv", FRESHNESS_COLUMNS, freshness_rows(results))
    checks = [{"cik": c.cik10, "ticker": c.ticker, **x} for c, _ in results for x in c.checks]
    ledger.write_csv(out_dir / "checks.csv", ["cik", "ticker", "period_end", "check", "status", "detail"], sorted(checks, key=lambda x: (x["cik"], x["period_end"], x["check"])))
    issues = [{"cik": f.cik10, "ticker": f.ticker, "reason_code": code, "detail": detail} for _, f in results for code, detail in f.issues]
    ledger.write_csv(out_dir / "issues.csv", ["cik", "ticker", "reason_code", "detail"], sorted(issues, key=lambda x: (x["cik"], x["reason_code"], x["detail"])))
    (out_dir / "README.md").write_text(README_TEXT, encoding="utf-8")
    prov = prov or provenance.Provenance()
    scope = _scope_of_ledger(ledger_dir)
    manifest = {
        "format": FORMAT, "built_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "as_of_utc": _fmt(as_of.at), "basis": as_of.basis,
        "universe_note": "Nov-2026 engineering universe: NOT survivorship-bias-free, NOT for backtesting",
        "origin_meaning": "RECONSTRUCTED = placed in time from one later observation by acceptance time (NOT verified point-in-time data); OBSERVED = first seen by a later real observation",
        "companies": len(results), "quarterly_rows": len(quarterly), "ttm_rows": len(ttm), "companies_with_issues": sum(1 for _, f in results if f.issues),
        "currentness_counts": _counts(f.status for _, f in results), "issue_counts": _counts(code for _, f in results for code, _ in f.issues),
        "code_counts": _counts(r["code"] for r in quarterly), "ttm_code_counts": _counts(r["code"] for r in ttm),
        "check_counts": _counts(r["check"] for r in quarterly if r["check"]), "reliability_counts": _counts(r["reliability"] for r in reliability), "unclassified_facts": sum(c.unclassified for c, _ in results),
        "inputs": {"ledger_tree_sha256": AD.ledger_tree_sha256(ledger_dir), "scope_id": scope.scope_id, "scope_sha256": scope.sha256(),
                   "freshness_policy_id": policy.policy_id, "freshness_policy_sha256": AD.file_sha256(policy_path), "seed_snapshot_id": AE.seed_snapshot_id(ledger_dir),
                   "statement_checks_sha256": AD.file_sha256(statement_checks_path) if statement_checks_path else ""},
        "outputs": {n: AD.file_sha256(out_dir / n) for n in ("quarterly.csv", "ttm.csv", "calendar.csv", "freshness.csv", "checks.csv", "issues.csv", "unreliable_inputs.csv")},
        "code": prov.csv_fields(), "environment": provenance.environment_fingerprint(),
        "limitations": ["reconstructed history; engineering universe", "precision inferred from values (companyfacts has no decimals)", "no split, currency or pro-forma adjustment",
                        "debt excludes leases; one recipe per company-period", "filer-category deadlines are informational"],
    }
    manifest.update(extra or {})
    (out_dir / "MANIFEST.json").write_text(json.dumps(manifest, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return manifest


def run_quarterly_statement_checks(ledger_dir: Path, members: List[Any], as_of: AE.AsOf, policy: QF.QuarterlyFreshnessPolicy, checks_path: Path, collector: Any,
                                   run_context: str, now: Callable[[], datetime], failures: Optional[List[str]] = None) -> List[Dict[str, str]]:
    """Verify the income statement (the 3-month column for a 10-Q, the 12-month column for a 10-K) of every RECENT periodic filing (inside the blocking window) whose revenue is
    not settled. At most two requests per filing; a transient failure is not recorded as an answer (the next run asks again)."""
    existing = ledger.read_csv(checks_path) if Path(checks_path).exists() else []
    done = {r["accession"] for r in existing}
    checks = load_statement_checks(checks_path)
    results = compute(ledger_dir, members, as_of, policy, checks)
    seed = AE.seed_snapshot_id(ledger_dir)
    captures, events = ledger.read_csv(Path(ledger_dir) / "captures.csv"), ledger_v2.load_events(Path(ledger_dir))
    added: List[Dict[str, str]] = []
    for (company, fresh), member in zip(results, members):
        if not ({c for c, _ in fresh.issues} & {"QUARTER_REVENUE_MISSING", "QUARTER_REVENUE_AMBIGUOUS", "QUARTER_REVENUE_UNVERIFIED", "QUARTER_REVENUE_STATEMENT_CONFLICT"}):
            continue
        view = AE.load_company_view(ledger_dir, member.cik10, as_of, seed, captures, events)
        periodic = [f for f in view.filings if f["form"] in ("10-K", "10-Q") and f.get("_accepted")]
        if not periodic:
            continue
        newest = max(periodic, key=lambda f: (f["_accepted"], f["accession_number"]))
        # every RECENT filing whose revenue is not settled (the newest one also when it is only a rule pick): older gaps are information and are not chased
        for filing in sorted(periodic, key=lambda f: f["_accepted"]):
            age = (as_of.at - datetime.strptime(filing["_accepted"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)).days
            state = company.revenue_status.get(AE.parse_day(filing.get("report_date", "")) or date.min)
            if filing["accession_number"] in done or age > policy.blocking_window_days or age <= policy.lag_grace_days or state in (None, "OK", "STATEMENT_CONFLICT"):
                continue
            if state == "TOTAL_REVENUES_CONCEPT" and filing is not newest:
                continue
            result = SC.check_filing(collector, int(member.cik10), filing["accession_number"], "quarter" if filing["form"] == "10-Q" else "annual")
            if result.status == "FETCH_FAILED":
                if failures is not None:
                    failures.append(f"{member.cik10} {filing['accession_number']}: {result.detail}")
                continue
            rev = result.revenue
            page_row = collector.manifest.latest(f"{SC.filing_base_url(int(member.cik10), filing['accession_number'])}/{result.page}") if result.page else None
            row = {"cik": member.cik10, "accession": filing["accession_number"], "form": filing["form"], "accepted_utc": filing["_accepted"], "status": result.status,
                   "period_end": rev.period_end if rev else "", "value_usd": "" if not rev or rev.value_usd is None else f"{rev.value_usd:.0f}",
                   "scale": str(rev.scale) if rev else "", "label": rev.label if rev else "", "detail": (result.detail or "")[:250], "page_name": result.page_name,
                   "page": result.page, "summary_sha256": result.summary_sha256, "page_sha256": result.page_sha256,
                   "retrieved_utc": (page_row or {}).get("retrieved_utc") or now().strftime("%Y-%m-%dT%H:%M:%SZ"), "run_context": run_context,
                   "lines": json.dumps(rev.lines, sort_keys=True) if rev and rev.lines else ""}
            ledger_v2.append_rows(Path(checks_path), AD.STATEMENT_COLUMNS, [row])
            done.add(filing["accession_number"])
            added.append(row)
    return added


def make_quarterly_quality_check(policy_path: Path, basis: str = AE.ACCEPTANCE, checks_path: Optional[Path] = None) -> Callable[[Any], List[Tuple[int, str]]]:
    """A `RunContext.quality_check`-style hook: (cik, code) for every blocking freshness issue at the run's moment. The engine blocks LATEST_VERIFIED for each unless a documented,
    unexpired quarantine policy accepts that exact code for that company."""
    def check(ctx: Any) -> List[Tuple[int, str]]:
        policy = QF.QuarterlyFreshnessPolicy.load(policy_path)
        results = compute(ctx.ledger_dir, ctx.universe.members, AE.AsOf(ctx.now(), basis), policy, load_statement_checks(checks_path))
        return [(int(f.cik10), code) for _, f in results for code in sorted({c for c, _ in f.issues if c in QF.BLOCKING})]
    return check
