"""Build, document and gate the annual dataset (M2.3).

  build_dataset        ledger + freshness policy + statement checks -> annual CSV, per-company quality CSV, and a MANIFEST that says exactly what produced them
  run_statement_checks the (few) income-statement verifications for companies whose revenue the ledger alone cannot settle
  make_quality_check   the hook the pipeline's gate calls: a company whose required data is stale/missing/ambiguous blocks LATEST_VERIFIED unless an
                       unexpired, documented quarantine policy accepts that exact reason code
Everything here is deterministic: the same ledger, policies and statement evidence give byte-identical output.
"""

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import annual_extract as AE
import ledger
import ledger_scope
import provenance
import sec_fetch
import statement_check as SC

STATEMENT_COLUMNS = ["cik", "accession", "form", "accepted_utc", "status", "period_end", "value_usd", "scale", "label", "detail", "page_name", "page",
                     "summary_sha256", "page_sha256", "retrieved_utc", "run_context", "lines"]
QUALITY_COLUMNS = ["cik", "ticker", "as_of_utc", "basis", "latest_period_end", "latest_revenue", "revenue_code", "revenue_source", "origin", "issues"]
STATEMENT_MANIFEST_COLUMNS = sec_fetch.BASE_COLUMNS + ["server_date", "run_context"]
FORMAT = "annual_dataset v1"
README_TEXT = """# annual_engineering_v1 (engineering use only)

Written by the pipeline (`annual_dataset.build_dataset`) together with every publication of this dataset; the folder is replaced as a whole, so this note travels with it.

* NOT survivorship-bias-free and NOT for backtesting: the Nov-2026 engineering universe.
* Rows marked RECONSTRUCTED are placed in time from a later observation by filing acceptance time; they are not verified point-in-time data. OBSERVED means the
  pipeline itself saw the filing arrive.
* `MANIFEST.json` fingerprints every input and output (ledger, policies, statement checks, source commit, environment) and states the as-of moment and basis.
* `statement_checks.csv` holds the income-statement verifications with each document's TRUE retrieval time; the dataset column `revenue_evidence_retrieved_utc` repeats it.
  Verification is never back-dated. A DERIVED revenue (segment lines added) is labelled as such and is never called verified consolidated revenue.
* Research data, not investment advice.
"""


def file_sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest() if Path(path).exists() else ""


def ledger_tree_sha256(ledger_dir: Path) -> str:
    """One fingerprint of the ledger's recorded content (facts, filings, events, captures, snapshots, sources)."""
    ledger_dir = Path(ledger_dir)
    parts: List[str] = []
    paths = sorted(p for sub in ("facts", "filings") for p in (ledger_dir / sub).glob("*.csv"))
    paths += [ledger_dir / n for n in ("events.csv", "captures.csv", "snapshots.csv", "sources.csv")]
    for p in paths:
        parts.append(f"{p.relative_to(ledger_dir)}:{file_sha256(p)}")
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()


# ---------------------------------------------------------------------------------------------------------------
# Statement checks (live: a few requests per flagged company; offline: only what is already stored)
# ---------------------------------------------------------------------------------------------------------------
def run_statement_checks(ledger_dir: Path, members: List[Any], as_of: AE.AsOf, policy: AE.FreshnessPolicy, checks_path: Path,
                         collector: Any, run_context: str, now: Callable[[], datetime], failures: Optional[List[str]] = None) -> List[Dict[str, str]]:
    """Check the newest 10-K of every company whose revenue is unsettled and not yet checked. Returns the rows appended."""
    existing = ledger.read_csv(checks_path) if Path(checks_path).exists() else []
    done = {r["accession"] for r in existing}
    checks = AE.load_checks(checks_path)
    todo = [r for r in AE.build_universe_annual(ledger_dir, members, as_of, policy, checks) if r.needs_statement_check and r.latest_annual_filing]
    added: List[Dict[str, str]] = []
    for company in todo:
        filing = company.latest_annual_filing
        if filing["accession_number"] in done:
            continue
        result = SC.check_filing(collector, int(company.cik10), filing["accession_number"])
        if result.status == "FETCH_FAILED":  # transient: NOT recorded as an answer, so the next run asks again
            if failures is not None:
                failures.append(f"{company.cik10} {filing['accession_number']}: {result.detail}")
            continue
        rev = result.revenue
        page_row = collector.manifest.latest(f"{SC.filing_base_url(int(company.cik10), filing['accession_number'])}/{result.page}") if result.page else None
        retrieved = (page_row or {}).get("retrieved_utc") or now().strftime("%Y-%m-%dT%H:%M:%SZ")  # the ORIGINAL download time, also on a re-run from stored evidence
        row = {"cik": company.cik10, "accession": filing["accession_number"], "form": filing["form"], "accepted_utc": filing["_accepted"],
               "status": result.status, "period_end": rev.period_end if rev else "", "value_usd": "" if not rev or rev.value_usd is None else f"{rev.value_usd:.0f}",
               "scale": str(rev.scale) if rev else "", "label": rev.label if rev else "", "detail": (result.detail or "")[:250], "page_name": result.page_name,
               "page": result.page, "summary_sha256": result.summary_sha256, "page_sha256": result.page_sha256,
               "retrieved_utc": retrieved, "run_context": run_context,
               "lines": json.dumps(rev.lines, sort_keys=True) if rev and rev.lines else ""}
        from ledger_v2 import append_rows
        append_rows(Path(checks_path), STATEMENT_COLUMNS, [row])
        added.append(row)
    return added


# ---------------------------------------------------------------------------------------------------------------
# The dataset
# ---------------------------------------------------------------------------------------------------------------
def quality_rows(results: List[AE.CompanyAnnual], as_of: AE.AsOf) -> List[Dict[str, Any]]:
    out = []
    for r in results:
        revenue_rows = [row for row in r.rows if row["revenue"] != ""]
        latest = max(revenue_rows, key=lambda row: row["period_end"], default=None)
        out.append({"cik": r.cik10, "ticker": r.ticker, "as_of_utc": as_of.at.strftime("%Y-%m-%dT%H:%M:%SZ"), "basis": as_of.basis,
                    "latest_period_end": latest["period_end"] if latest else "", "latest_revenue": latest["revenue"] if latest else "",
                    "revenue_code": latest["revenue_code"] if latest else "", "revenue_source": latest["revenue_source"] if latest else "",
                    "origin": latest["origin"] if latest else "", "issues": ";".join(sorted({c for c, _ in r.issues}))})
    return out


def build_dataset(ledger_dir: Path, members: List[Any], as_of: AE.AsOf, policy_path: Path, checks_path: Path, out_dir: Path,
                  prov: Optional[provenance.Provenance] = None, extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    policy = AE.FreshnessPolicy.load(policy_path)
    results = AE.build_universe_annual(ledger_dir, members, as_of, policy, AE.load_checks(checks_path))
    rows = sorted((row for r in results for row in r.rows), key=lambda row: (row["cik"], row["period_end"]))
    ledger.write_csv(out_dir / "annual.csv", AE.DATASET_COLUMNS, rows)
    quality = quality_rows(results, as_of)
    ledger.write_csv(out_dir / "quality.csv", QUALITY_COLUMNS, quality)
    issues = [{"cik": r.cik10, "ticker": r.ticker, "reason_code": c, "detail": d} for r in results for c, d in r.issues]
    ledger.write_csv(out_dir / "issues.csv", ["cik", "ticker", "reason_code", "detail"], issues)
    prov = prov or provenance.Provenance()
    manifest = {
        "format": FORMAT, "built_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "as_of_utc": as_of.at.strftime("%Y-%m-%dT%H:%M:%SZ"), "basis": as_of.basis,
        "basis_meaning": ("a fact is visible once its filing was ACCEPTED (acceptance time), versions first seen after the seed are never visible before they were observed"
                          if as_of.basis == AE.ACCEPTANCE else "a fact is visible once we OBSERVED it; nothing is visible before the seed snapshot"),
        "origin_meaning": "RECONSTRUCTED = placed in time from one later observation by acceptance time (NOT verified point-in-time data); OBSERVED = first seen by a later real observation",
        "universe_note": "Nov-2026 engineering universe: NOT survivorship-bias-free, NOT for backtesting",
        "companies": len(results), "rows": len(rows), "companies_with_issues": sum(1 for r in results if r.issues),
        "issue_counts": _counts(c for r in results for c, _ in r.issues),
        "revenue_code_counts": _counts(row["revenue_code"] for row in rows),
        "origin_counts": _counts(row["origin"] for row in rows),
        "excluded_facts_without_acceptance_time": sum(r.excluded_no_acceptance for r in results),
        "inputs": {"ledger_tree_sha256": ledger_tree_sha256(ledger_dir), "scope_sha256": ledger_scope.scope_sha256(), "scope_id": ledger_scope.SCOPE_ID,
                   "freshness_policy_sha256": file_sha256(policy_path), "freshness_policy_id": policy.policy_id,
                   "statement_checks_sha256": file_sha256(checks_path), "seed_snapshot_id": AE.seed_snapshot_id(ledger_dir)},
        "outputs": {n: file_sha256(out_dir / n) for n in ("annual.csv", "quality.csv", "issues.csv")},
        "code": prov.csv_fields(), "environment": provenance.environment_fingerprint(),
        "limitations": ["shares as reported (no split adjustment)", "other metrics are first-match as reported, not consolidated",
                        "annual periods are identified by dates (350-380 days) in 10-K facts only"],
    }
    manifest.update(extra or {})
    (out_dir / "README.md").write_text(README_TEXT, encoding="utf-8")
    (out_dir / "MANIFEST.json").write_text(json.dumps(manifest, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return manifest


def _counts(values) -> Dict[str, int]:
    out: Dict[str, int] = {}
    for v in values:
        out[v or ""] = out.get(v or "", 0) + 1
    return dict(sorted(out.items()))


# ---------------------------------------------------------------------------------------------------------------
# The gate hook
# ---------------------------------------------------------------------------------------------------------------
def make_quality_check(policy_path: Path, checks_path: Path, basis: str = AE.ACCEPTANCE) -> Callable[[Any], List[Tuple[int, str]]]:
    """A `RunContext.quality_check`: (cik, reason_code) for every company whose required annual data is unreliable at the run's moment.
    The engine then blocks LATEST_VERIFIED for each unless a documented, unexpired quarantine policy accepts that exact code for that company."""
    def check(ctx: Any) -> List[Tuple[int, str]]:
        policy = AE.FreshnessPolicy.load(policy_path)
        as_of = AE.AsOf(ctx.now(), basis)
        results = AE.build_universe_annual(ctx.ledger_dir, ctx.universe.members, as_of, policy, AE.load_checks(checks_path))
        problems = []
        for company in results:
            for code in sorted({c for c, _ in company.issues}):
                problems.append((int(company.cik10), code))
        return problems
    return check
