"""The incremental collection engine (M2.2): detect, capture, reconcile, checkpoint, gate.

ONE RUN, in order
-----------------
 1. Take the writer LEASE at the publish target (automatic takeover only after the target verifies clean) and the local writer lock.
 2. Recover: resolve interrupted journal transactions; after loss of the runner restore ledger and state from the last published checkpoint.
 3. For each company (stalest first), within a request budget and a time cap:
      POLL     one GET of the filing list. A failure marks the company FAILED and never touches the ledger.
      DETECT   compare the filing list with what the ledger holds for the same window. Nothing relevant changed and nothing is due: write NOTHING.
      CAPTURE  only if something changed (or a recheck is due): fetch the company facts and append what is new as ONE journalled transaction.
 4. Delayed facts: a new periodic filing whose facts are not in the SEC company-facts data yet is PENDING and rechecked on a CALENDAR schedule
    (days 1, 2, 3, 7 after detection). A schedule in calendar days, not hours, means skipped or dropped runs simply catch up.
 5. Settle recheck 7 days after a company's facts were captured; monthly RECONCILIATION (a rotating slice per run) re-reads the facts to find
    corrections that did not come with a new filing. Differences become ledger events dated by when WE observed them.
 6. Publish: evidence first (copied and verified AT the target), then the ledger and state as a CHECKPOINT (a recovery point, may be partial),
    and only through the GATE the LATEST_VERIFIED pointer. Every publication re-checks the CURRENT lease version.

IDEMPOTENCY: ledger rows are keyed by content (`version_id`), so a repeated observation cannot duplicate anything; a capture that would change nothing
is not written; a run that finds nothing new writes nothing to the ledger.
"""

import contextlib
import json
import shutil
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

import active_universe
import annual_dataset as AD
import annual_extract as AE
import ledger
import ledger_journal as J
import ledger_scope
import ledger_seed
import ledger_v2
import provenance
import publish_target as PT
import quarterly_dataset as QD
import quarterly_freshness as QF
import sec_client
import sec_fetch
from pipeline_state import (FACTS_MISSING, FAILED, FRESH, PENDING_FACTS, CompanyState, PipelineConfig, QuarantinePolicy, StateStore, blocking_problems,
                            fmt, parse)

NO_CHANGE_OK, CHANGES_CAPTURED, PARTIAL, BLOCKED, FAILED_RUN = "NO_CHANGE_OK", "CHANGES_CAPTURED", "PARTIAL", "BLOCKED", "FAILED"
FETCH_COLUMNS = sec_fetch.BASE_COLUMNS + ["server_date", "run_context"]
TOOL = "m2.2 pipeline run (pipeline_engine)"

FAULT: Optional[Callable[[str], None]] = None  # tests only: called with a point name; may raise to simulate a crash


def _fault(point: str) -> None:
    if FAULT is not None:
        FAULT(point)


class PipelineAbort(Exception):
    """The run cannot continue safely (for example a corrupt ledger). A person must look."""


class CaptureError(Exception):
    pass


@dataclass
class RunContext:
    universe: active_universe.ActiveUniverse
    ledger_dir: Path
    evidence_dir: Path
    state_dir: Path
    config: PipelineConfig
    fetch: sec_fetch.FetchFn
    now: Callable[[], datetime]
    run_id: str
    target: Optional[PT.LocalDirTarget] = None
    policy: QuarantinePolicy = field(default_factory=QuarantinePolicy.none)
    prov: Optional[provenance.Provenance] = None
    quality_check: Optional[Callable[["RunContext"], List[Tuple[int, str]]]] = None  # M2.3: (cik, reason_code) for data that is unreliable
    scope: Optional[ledger_scope.Scope] = None     # M3.4: which concepts the ledger records; None = the M2 scope (the cloud ledger's)
    quarterly_policy_path: Optional[Path] = None   # M3: when set, the quarterly dataset, its freshness gate and its statement verification are ON (off by default: the cloud ledger is M2)
    freshness_policy_path: Optional[Path] = None   # M2.4: when set, statement verification, the freshness gate and the published dataset are ON
    expect_commit: Optional[str] = None            # M2.4: the source version this run MUST be running (the workflow's commit)
    require_clean_source: bool = False             # M2.4: refuse to publish from a modified source tree
    record_tags: Dict[str, str] = field(default_factory=dict)   # extra identity written into the verified record (M3: the GitHub run id and attempt)
    dataset_verifier: Optional[Callable[["RunContext", Path], Tuple[List[str], List[str]]]] = None   # M3 cutover: (ctx, built dataset folder) -> (problems, notes); a problem blocks the pointer
    state: Any = None
    log: Callable[[str], None] = lambda s: None


def scope_of(ctx: "RunContext") -> ledger_scope.Scope:
    return ctx.scope or ledger_scope.M2


@dataclass
class RunResult:
    outcome: str = NO_CHANGE_OK
    polled: int = 0
    captured: List[str] = field(default_factory=list)
    polls_failed: int = 0
    requests: int = 0
    gate_passed: bool = False
    gate_reasons: List[str] = field(default_factory=list)
    detail: str = ""
    verification_notes: List[str] = field(default_factory=list)   # what the dataset verifier checked (dry runs print this)
    datasets: Dict[str, Any] = field(default_factory=dict)       # summary of the datasets built in this run (annual / quarterly), for the report


# ---------------------------------------------------------------------------------------------------------------
# Reading what the ledger holds
# ---------------------------------------------------------------------------------------------------------------
def _versions(ledger_dir: Path, spec: ledger_v2.TableSpec, cik10: str) -> List[Dict[str, str]]:
    return ledger.read_csv(ledger_v2.company_path(ledger_dir, spec, cik10))


def last_capture(ledger_dir: Path, cik10: str) -> Optional[Dict[str, str]]:
    caps = [c for c in ledger.read_csv(Path(ledger_dir) / "captures.csv") if c["cik"] == cik10]
    return sorted(caps, key=lambda c: c["snapshot_id"])[-1] if caps else None


def ledger_filing_keys(ledger_dir: Path, cik10: str, since: str) -> Set[Tuple[str, ...]]:
    capture = last_capture(ledger_dir, cik10)
    if capture is None:
        return set()
    keys = ledger_v2.keys_active_at(Path(ledger_dir), ledger_v2.FILINGS, cik10, capture["snapshot_id"])
    return {k for k in keys if k[2] >= since}  # key = (accession, form, filing_date, acceptance, report_date)


def detect_change(ledger_dir: Path, cik10: str, main: Dict[str, Any], capture_collector: sec_fetch.Collector) -> Tuple[bool, Dict[str, int]]:
    """Did the filing list change in a way the ledger must record? Only the window the `recent` block covers is compared, so older history that the
    block no longer lists is never mistaken for removed filings."""
    recent = main.get("filings", {}).get("recent", {})
    dates = [d for d in recent.get("filingDate", []) if d]
    since = min(dates) if dates else ""
    observed = {tuple(r[c] for c in ledger_scope.FILING_KEY) for r in ledger_scope.extract_filing_rows(main, [])}
    held = ledger_filing_keys(ledger_dir, cik10, since)
    new_pages = 0
    for page in main.get("filings", {}).get("files", []):
        known = capture_collector.manifest.latest(sec_client.SUBMISSIONS_FILE_URL.format(name=page["name"]))
        new_pages += 0 if known and known["outcome"] == sec_fetch.OK else 1
    detail = {"new_or_changed": len(observed - held), "missing": len(held - observed), "new_pages": new_pages}
    return bool(observed - held or held - observed or new_pages or last_capture(ledger_dir, cik10) is None), detail


def _fact_accessions(companyfacts: Dict[str, Any]) -> Set[str]:
    found: Set[str] = set()
    for concepts in companyfacts.get("facts", {}).values():
        for node in concepts.values():
            for entries in node.get("units", {}).values():
                found.update(e["accn"] for e in entries if e.get("accn"))
    return found


# ---------------------------------------------------------------------------------------------------------------
# Capture: one company, one journalled transaction, only what changed
# ---------------------------------------------------------------------------------------------------------------
def capture_company(ctx: RunContext, member: active_universe.Member, snapshot_id: str, poll_manifest: sec_fetch.Manifest,
                    capture_collector: sec_fetch.Collector) -> Optional[Dict[str, Any]]:
    cik10 = member.cik10
    sub_row = poll_manifest.latest(sec_client.SUBMISSIONS_URL.format(cik=cik10))
    facts_row = capture_collector.manifest.latest(sec_client.COMPANYFACTS_URL.format(cik=cik10))
    main = json.loads(ledger.read_blob(ctx.evidence_dir, sub_row["sha256"]))
    facts = json.loads(ledger.read_blob(ctx.evidence_dir, facts_row["sha256"]))
    page_rows = []
    for page in main.get("filings", {}).get("files", []):
        result = capture_collector.get("submissions_page", page["name"], sec_client.SUBMISSIONS_FILE_URL.format(name=page["name"]), sec_fetch.valid_json)
        if result.outcome != sec_fetch.OK:
            raise CaptureError(f"older filing-list page {page['name']} unavailable ({result.outcome})")
        page_rows.append(capture_collector.manifest.latest(sec_client.SUBMISSIONS_FILE_URL.format(name=page["name"])))
    pages = [json.loads(ledger.read_blob(ctx.evidence_dir, r["sha256"])) for r in page_rows]
    observed = {"facts": scope_of(ctx).extract_fact_rows(facts), "filings": ledger_scope.extract_filing_rows(main, pages)}
    events_all = ledger_v2.load_events(ctx.ledger_dir)
    capture = {"snapshot_id": snapshot_id, "ticker": member.primary_ticker, "cik": cik10, "companyfacts_sha256": facts_row["sha256"],
               "submissions_sha256": sub_row["sha256"], "submission_pages_sha256": ";".join(r["sha256"] for r in page_rows)}
    appends: List[Tuple[Path, List[str], List[Dict[str, Any]]]] = []
    new_events: List[Dict[str, str]] = []
    added_filings: List[Dict[str, str]] = []
    changed = False
    for spec in ledger_v2.TABLES:
        existing = _versions(ctx.ledger_dir, spec, cik10)
        versions, events, stats = ledger_v2.plan_observation(spec, cik10, existing, events_all.get((cik10, spec.name), []), observed[spec.name], snapshot_id)
        appends.append((ledger_v2.company_path(ctx.ledger_dir, spec, cik10), spec.version_cols, versions))
        new_events += events
        changed = changed or bool(versions or events)
        if spec.name == "filings":
            added_filings = versions
        for stat in ("observed", "added", "superseded", "removed", "restored", "payload_changed"):
            capture[f"{spec.name}_{stat}"] = str(stats[stat])
    if not changed:
        return None  # nothing differs from the ledger: record nothing (idempotent)
    appends.append((ctx.ledger_dir / "events.csv", ledger_v2.EVENT_COLUMNS, new_events))
    sources = [ledger_seed._source_row(snapshot_id, member.primary_ticker, cik10, "submissions", sub_row),
               ledger_seed._source_row(snapshot_id, member.primary_ticker, cik10, "companyfacts", facts_row)]
    sources += [ledger_seed._source_row(snapshot_id, member.primary_ticker, cik10, "submissions_page", r) for r in page_rows]  # carried forward with their own times
    appends.append((ctx.ledger_dir / "sources.csv", ledger_v2.SOURCE_COLUMNS, sources))
    appends.append((ctx.ledger_dir / "captures.csv", ledger_v2.CAPTURE_COLUMNS, [capture]))
    shas = [sub_row["sha256"], facts_row["sha256"]] + [r["sha256"] for r in page_rows]
    J.run_transaction(ctx.ledger_dir, J.fresh_txn_id(ctx.ledger_dir, f"{snapshot_id}-CIK{cik10}"), appends, ctx.evidence_dir, shas, now=ctx.now)
    capture["_added_filings"] = added_filings
    capture["_fact_accessions"] = _fact_accessions(facts)
    return capture


# ---------------------------------------------------------------------------------------------------------------
# Per-company processing
# ---------------------------------------------------------------------------------------------------------------
def _is_periodic(form: str) -> bool:
    return form.startswith(("10-K", "10-Q"))


def _update_pending(ctx: RunContext, s: CompanyState, accessions: Set[str], added_filings: List[Dict[str, str]]) -> None:
    now = ctx.now()
    for row in added_filings:  # new periodic filings: are their facts here yet?
        if not _is_periodic(row["form"]) or row["accession_number"] in accessions:
            if _is_periodic(row["form"]) and not s.settle_due_utc:
                s.settle_due_utc = fmt(now + timedelta(days=ctx.config.settle_days))
            continue
        xbrl = row.get("is_xbrl") in ("1", "True", "true")
        if not xbrl:
            ctx.state.event(now, ctx.run_id, s.cik, "NO_XBRL_FACTS_EXPECTED", row["accession_number"])
            continue
        if not any(p["accession"] == row["accession_number"] for p in s.pending):
            s.pending.append({"accession": row["accession_number"], "form": row["form"], "detected_utc": fmt(now), "attempts": 0,
                              "next_due_utc": fmt(now + timedelta(days=ctx.config.pending_days[0])), "exhausted": False})
            ctx.state.event(now, ctx.run_id, s.cik, "FACTS_PENDING", row["accession_number"])
    for p in list(s.pending):
        if p["accession"] in accessions:
            s.pending.remove(p)
            s.settle_due_utc = s.settle_due_utc or fmt(now + timedelta(days=ctx.config.settle_days))
            ctx.state.event(now, ctx.run_id, s.cik, "FACTS_ARRIVED", p["accession"])


def _advance_pending_schedule(ctx: RunContext, s: CompanyState, due: List[Dict[str, Any]]) -> None:
    now = ctx.now()
    for p in due:
        if p not in s.pending:
            continue  # resolved by this capture
        p["attempts"] += 1
        if p["attempts"] < len(ctx.config.pending_days):
            p["next_due_utc"] = fmt(parse(p["detected_utc"]) + timedelta(days=ctx.config.pending_days[p["attempts"]]))
        else:
            p["exhausted"] = True
            ctx.state.event(now, ctx.run_id, s.cik, "FACTS_MISSING", p["accession"])


def _settle_state(s: CompanyState) -> None:
    if any(p.get("exhausted") for p in s.pending):
        s.state = FACTS_MISSING
    elif s.pending:
        s.state = PENDING_FACTS
    else:
        s.state = FRESH


def process_company(ctx: RunContext, member: active_universe.Member, snapshot_id: str, poll: sec_fetch.Collector, cap: sec_fetch.Collector,
                    reconcile: bool) -> Tuple[str, Optional[Dict[str, Any]]]:
    """Returns (what happened, capture row or None): NO_CHANGE | CAPTURED | POLL_FAILED | CAPTURE_FAILED."""
    cik10, now = member.cik10, ctx.now()
    s = ctx.state.get(cik10)
    s.last_poll_attempt_utc = fmt(now)
    url = sec_client.SUBMISSIONS_URL.format(cik=cik10)
    result = poll.get_fresh("submissions_poll", cik10, url, sec_fetch.valid_json)
    if result.outcome != sec_fetch.OK:
        s.consecutive_failures += 1
        s.state, s.last_error = FAILED, f"POLL_{result.outcome}"
        ctx.state.event(now, ctx.run_id, cik10, "POLL_FAILED", result.error or result.outcome)
        return "POLL_FAILED", None
    main = json.loads(result.content)
    s.last_poll_ok_utc, s.consecutive_failures, s.last_error = fmt(now), 0, ""
    accepted = [a for a in main.get("filings", {}).get("recent", {}).get("acceptanceDateTime", []) if a]
    s.last_filing_accepted_utc = max(accepted) if accepted else s.last_filing_accepted_utc
    changed, detail = detect_change(ctx.ledger_dir, cik10, main, cap)
    due = [p for p in s.pending if not p.get("exhausted") and now >= parse(p["next_due_utc"])]
    settle = bool(s.settle_due_utc) and now >= parse(s.settle_due_utc)
    if not (changed or due or settle or reconcile):
        _settle_state(s)
        return "NO_CHANGE", None
    try:
        facts = cap.get_fresh("companyfacts", cik10, sec_client.COMPANYFACTS_URL.format(cik=cik10), sec_fetch.valid_json)
        if facts.outcome != sec_fetch.OK:
            raise CaptureError(f"company facts unavailable ({facts.outcome})")
        capture = capture_company(ctx, member, snapshot_id, poll.manifest, cap)
    except CaptureError as exc:
        s.consecutive_failures += 1
        s.state, s.last_error = FAILED, "CAPTURE_FAILED"
        ctx.state.event(now, ctx.run_id, cik10, "CAPTURE_FAILED", str(exc))
        return "CAPTURE_FAILED", None
    accessions = capture["_fact_accessions"] if capture else _fact_accessions(json.loads(facts.content))
    _update_pending(ctx, s, accessions, capture["_added_filings"] if capture else [])
    _advance_pending_schedule(ctx, s, due)
    if settle:
        s.settle_due_utc = ""
    if reconcile:
        s.last_reconciled_utc = fmt(now)
    if capture:
        s.last_capture_utc = fmt(now)
        ctx.state.event(now, ctx.run_id, cik10, "CAPTURED", json.dumps(detail, sort_keys=True))
    _settle_state(s)
    return ("CAPTURED" if capture else "NO_CHANGE"), capture


# ---------------------------------------------------------------------------------------------------------------
# Verification and the gate
# ---------------------------------------------------------------------------------------------------------------
def verify_ledger_state(ctx: RunContext, deep: bool = True) -> List[str]:
    ledger_dir = ctx.ledger_dir
    result = ledger_v2.verify_ledger(ledger_dir, ctx.evidence_dir, deep=deep, extractors=(scope_of(ctx).extract_fact_rows, ledger_scope.extract_filing_rows))
    problems = list(result["problems"]) + [f"history: {p}" for p in J.verify_history(ledger_dir)]
    problems += [f"open journal transaction {e['txn_id']}" for e in J.open_transactions(ledger_dir)]
    scope_path = ledger_dir / ledger_seed.SCOPE_FILE
    if not scope_path.exists() or json.loads(scope_path.read_text(encoding="utf-8")).get("scope_sha256") != scope_of(ctx).sha256():
        problems.append("ledger scope file missing or different from the current scope")
    captured = {int(c["cik"]) for c in ledger.read_csv(ledger_dir / "captures.csv")}
    if captured != set(ctx.universe.ciks):
        problems.append("the companies captured in the ledger differ from the active universe")
    return problems


def statement_checks_path(ctx: RunContext) -> Path:
    return Path(ctx.state_dir) / "statement_checks.csv"


def quarterly_checks_path(ctx: RunContext) -> Path:
    return Path(ctx.state_dir) / "statement_checks_quarterly.csv"


def quality_problems(ctx: RunContext) -> List[Tuple[int, str]]:
    """(cik, reason code) for every company whose required data is stale/missing/ambiguous: the freshness policies plus any extra hook."""
    problems: List[Tuple[int, str]] = []
    if ctx.freshness_policy_path:
        problems += AD.make_quality_check(ctx.freshness_policy_path, statement_checks_path(ctx))(ctx)
    if ctx.quarterly_policy_path:
        problems += QD.make_quarterly_quality_check(ctx.quarterly_policy_path, checks_path=quarterly_checks_path(ctx))(ctx)
    if ctx.quality_check:
        problems += ctx.quality_check(ctx)
    return problems


def check_source_version(ctx: RunContext) -> None:
    """The run must be running the source version it is supposed to run (and, when asked, an unmodified one): checked BEFORE the lease is taken."""
    prov = ctx.prov or provenance.Provenance()
    if ctx.expect_commit:
        have = prov.commit or ""
        if have == "unknown" or not have or not (have.startswith(ctx.expect_commit) or ctx.expect_commit.startswith(have)):
            raise PipelineAbort(f"this run is on source version {have or 'unknown'} but must run {ctx.expect_commit}: refusing")
    if ctx.require_clean_source and prov.source_dirty is not False:
        raise PipelineAbort("the source tree is modified or its state is unknown: refusing to publish from it")


def evaluate_gate(ctx: RunContext, outcome: str, store: StateStore) -> Tuple[bool, List[str]]:
    """May LATEST_VERIFIED advance? Only if the run was clean, the ledger verifies deeply, every company is FRESH or explicitly quarantined by a
    documented unexpired policy, and no required data is pending, missing or unreliable without such a policy."""
    reasons: List[str] = []
    if outcome not in (NO_CHANGE_OK, CHANGES_CAPTURED):
        reasons.append(f"run outcome {outcome}")
    reasons += [f"{p['cik']} {p['state']}: {p['detail']}" for p in blocking_problems(store, ctx.universe.ciks, ctx.policy, ctx.now(), ctx.config)]
    for cik, code in quality_problems(ctx):
        if ctx.policy.match(cik, code, ctx.now().date()) is None:
            reasons.append(f"{cik:010d} {code}: unreliable data with no documented quarantine policy")
    if not reasons:
        if ctx.target:
            _pull_evidence(ctx)
        reasons += verify_ledger_state(ctx)
    return not reasons, reasons[:30]


# ---------------------------------------------------------------------------------------------------------------
# Publication
# ---------------------------------------------------------------------------------------------------------------
def evidence_shas(ledger_dir: Path, state_dir: Path, poll_rows: Iterable[Dict[str, str]] = ()) -> Set[str]:
    """Every evidence file (SHA-256) that a ledger and a pipeline-state folder refer to: ledger sources and capture fetches, every filing-list poll, and the pages and
    filing summaries of the annual and quarterly statement checks."""
    ledger_dir, state_dir = Path(ledger_dir), Path(state_dir)
    shas = {s["sha256"] for s in ledger.read_csv(ledger_dir / "sources.csv")}
    shas |= {r["sha256"] for r in poll_rows if r["outcome"] == sec_fetch.OK}      # every filing-list response a decision was based on
    if (state_dir / "poll_manifest.csv").exists():
        shas |= {r["sha256"] for r in ledger.read_csv(state_dir / "poll_manifest.csv") if r["outcome"] == sec_fetch.OK}
    cap_manifest = ledger_dir / "fetch_manifest.csv"
    if cap_manifest.exists():
        shas |= {r["sha256"] for r in ledger.read_csv(cap_manifest) if r["outcome"] == sec_fetch.OK}
    for manifest_name, checks_name in (("statement_manifest.csv", "statement_checks.csv"), ("statement_manifest_quarterly.csv", "statement_checks_quarterly.csv")):
        if (state_dir / manifest_name).exists():                # income-statement pages and filing summaries (M2.3/M2.4, quarterly M3)
            shas |= {r["sha256"] for r in ledger.read_csv(state_dir / manifest_name) if r["outcome"] == sec_fetch.OK}
        if (state_dir / checks_name).exists():
            for r in ledger.read_csv(state_dir / checks_name):
                shas |= {r["page_sha256"], r["summary_sha256"]}
    return {s for s in shas if s}


def referenced_evidence(ctx: RunContext, poll_manifest: sec_fetch.Manifest) -> Set[str]:
    return evidence_shas(ctx.ledger_dir, ctx.state_dir, poll_manifest.rows)


def publish_checkpoint(ctx: RunContext, fence: PT.Fence, poll_manifest: sec_fetch.Manifest, store: StateStore) -> Dict[str, Any]:
    """Evidence first (verified at the target), then the ledger and state. The lease is re-checked at each step by the target itself."""
    store.save()
    shas = referenced_evidence(ctx, poll_manifest)
    ctx.target.put_evidence(fence, ctx.now(), ctx.evidence_dir, shas)
    _fault("after_evidence_publish")
    checkpoint = ctx.target.put_checkpoint(fence, ctx.now(), ctx.ledger_dir, ctx.state_dir, ctx.run_id, shas)
    _fault("after_checkpoint_publish")
    return checkpoint


def new_snapshot_id(ledger_dir: Path, started: datetime) -> str:
    """This run's own snapshot id: its start time, but always strictly later than every id already in the ledger (ids are time-ordered and unique)."""
    existing = {x["snapshot_id"] for x in ledger.read_csv(Path(ledger_dir) / "snapshots.csv")} | \
               {c["snapshot_id"] for c in ledger.read_csv(Path(ledger_dir) / "captures.csv")}
    moment = started
    while moment.strftime("%Y%m%dT%H%M%SZ") <= max(existing, default=""):
        moment += timedelta(seconds=1)
    return moment.strftime("%Y%m%dT%H%M%SZ")


def write_snapshot_row(ctx: RunContext, snapshot_id: str, started: datetime, finalised_after_interruption: bool = False) -> None:
    """The snapshot row that a run's captures refer to (written once). `snapshot_id` is the run's own id: one run, one snapshot, and so at most one
    capture per company per snapshot, which the ledger's replay counts rely on."""
    prov = ctx.prov or provenance.Provenance()
    captures = [c for c in ledger.read_csv(ctx.ledger_dir / "captures.csv") if c["snapshot_id"] == snapshot_id]
    sources = [x for x in ledger.read_csv(ctx.ledger_dir / "sources.csv") if x["snapshot_id"] == snapshot_id]
    row = dict(prov.csv_fields(), snapshot_id=snapshot_id, started_utc=fmt(started), finished_utc=fmt(ctx.now()), code_dirty_legacy="",
               tool=TOOL + (" (finalised after an interrupted run)" if finalised_after_interruption else ""),
               universe_id=f"{ctx.universe.universe_id}/{ctx.universe.revision}", tickers=";".join(sorted(c["ticker"] for c in captures)),
               sources=str(len(sources)), facts_added=str(sum(int(c["facts_added"]) for c in captures)),
               facts_superseded=str(sum(int(c["facts_superseded"]) for c in captures)), facts_removed=str(sum(int(c["facts_removed"]) for c in captures)),
               facts_restored=str(sum(int(c["facts_restored"]) for c in captures)), filings_added=str(sum(int(c["filings_added"]) for c in captures)))
    J.run_transaction(ctx.ledger_dir, J.fresh_txn_id(ctx.ledger_dir, f"{snapshot_id}-SNAPSHOT"),
                      [(ctx.ledger_dir / "snapshots.csv", ledger_v2.SNAPSHOT_COLUMNS, [row])], ctx.evidence_dir, [], now=ctx.now)


def finalise_interrupted_snapshots(ctx: RunContext) -> List[str]:
    """Captures written by a run that died before its snapshot row get that row now, under THEIR OWN snapshot id; this run then uses a new id."""
    done = []
    finished = {x["snapshot_id"] for x in ledger.read_csv(ctx.ledger_dir / "snapshots.csv")}
    for snapshot_id in sorted({c["snapshot_id"] for c in ledger.read_csv(ctx.ledger_dir / "captures.csv")} - finished):
        started = datetime.strptime(snapshot_id, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        write_snapshot_row(ctx, snapshot_id, started, finalised_after_interruption=True)
        done.append(snapshot_id)
    return done


def _ensure_ledger(ctx: RunContext, started: datetime) -> None:
    scope = scope_of(ctx)
    ledger_v2.ensure_format(ctx.ledger_dir, started)
    scope_path = ctx.ledger_dir / ledger_seed.SCOPE_FILE
    if not scope_path.exists():
        J.durable_write_bytes(scope_path, json.dumps(dict(scope.description(), scope_sha256=scope.sha256()), indent=1,
                                                     sort_keys=True).encode("utf-8"), "scope")
    elif json.loads(scope_path.read_text(encoding="utf-8")).get("scope_sha256") != scope.sha256():
        raise PipelineAbort("this ledger was written under a different scope; refusing to mix scopes")


def _pull_evidence(ctx: RunContext) -> int:
    """Bring evidence the ledger and the statement checks refer to from the target into the local store (after loss of the runner): the independent
    dataset checkers re-read the raw documents, so the statement pages must be local too."""
    pulled = 0
    for sha in evidence_shas(ctx.ledger_dir, ctx.state_dir):
        if not ledger.blob_path(ctx.evidence_dir, sha).exists() and ctx.target.has_evidence(sha):
            ctx.target.get_evidence(sha, ctx.evidence_dir)
            pulled += 1
    return pulled


def _prepare_local_state(ctx: RunContext) -> str:
    """Recover from an interrupted run, or restore from the last published checkpoint after runner loss. Returns what was done."""
    published = ctx.target.latest_checkpoint() if ctx.target else None
    published_summary = None
    if published:
        published_summary = json.loads((ctx.target.root / "trees" / published["tree_sha256"] / "TREE.json").read_text(encoding="utf-8"))
    status = J.classify_state(ctx.ledger_dir, published_summary)
    if status["state"] == "CORRUPT":
        raise PipelineAbort(f"the local ledger is corrupt: {status['detail']}")
    if status["state"] in ("RUNNER_LOSS_RESTORE", "BEHIND_OR_DIVERGED"):
        if Path(ctx.ledger_dir).exists() and any(Path(ctx.ledger_dir).iterdir()):  # never delete what is there: move it aside
            Path(ctx.ledger_dir).rename(Path(str(ctx.ledger_dir) + f".replaced-{ctx.run_id}"))
        ctx.target.restore_checkpoint(published, ctx.ledger_dir, ctx.state_dir)
        J.write_checkpoint(ctx.ledger_dir, now=ctx.now)
        _pull_evidence(ctx)
        return "restored_from_published_checkpoint"
    if status["state"] == "RECOVERABLE_LOCAL":
        J.recover(ctx.ledger_dir, ctx.evidence_dir, now=ctx.now)
        return "recovered_from_journal"
    if published and not (Path(ctx.state_dir) / "company_state.json").exists():
        shutil_state = ctx.target.root / "trees" / published["state_tree_sha256"]
        import shutil
        shutil.rmtree(ctx.state_dir, ignore_errors=True)
        shutil.copytree(shutil_state, ctx.state_dir)
        (Path(ctx.state_dir) / "TREE.json").unlink()
        return "state_restored"
    return "clean"


def _build_dataset(ctx: RunContext, out_dir: Path) -> Tuple[Path, Dict[str, str]]:
    """The annual dataset for the verified ledger, built into `out_dir`, with its statement evidence tables. The fingerprint (annual rows and issues) is
    what decides whether the published dataset changed."""
    fingerprint: Dict[str, str] = {}
    as_of = AE.AsOf(ctx.now().replace(microsecond=0))   # ONE as-of moment for both datasets (two clock reads could straddle a second: Codex review 2026-12-04)
    if ctx.freshness_policy_path:
        AD.build_dataset(ctx.ledger_dir, ctx.universe.members, as_of, ctx.freshness_policy_path, statement_checks_path(ctx), out_dir, ctx.prov)
        for name in ("statement_checks.csv", "statement_manifest.csv"):
            if (Path(ctx.state_dir) / name).exists():
                shutil.copyfile(Path(ctx.state_dir) / name, out_dir / name)
        fingerprint.update({name: AD.file_sha256(out_dir / name) for name in ("annual.csv", "issues.csv")})
    if ctx.quarterly_policy_path:                      # published beside the annual dataset, in the same verified commit (as data/quarterly_engineering_v1)
        qdir = out_dir / "quarterly"
        QD.build_quarterly_dataset(ctx.ledger_dir, ctx.universe.members, as_of, ctx.quarterly_policy_path, qdir, ctx.prov,
                                   statement_checks_path=quarterly_checks_path(ctx))
        for name in ("statement_checks_quarterly.csv", "statement_manifest_quarterly.csv"):
            if (Path(ctx.state_dir) / name).exists():
                shutil.copyfile(Path(ctx.state_dir) / name, qdir / name)
        fingerprint.update({f"quarterly/{name}": AD.file_sha256(qdir / name) for name in ("quarterly.csv", "ttm.csv", "issues.csv", "unreliable_inputs.csv")})
    return out_dir, fingerprint


def dataset_summary(dataset_dir: Path) -> Dict[str, Any]:
    """What the built annual and quarterly datasets contain (rows per file, as-of moment), for the run report."""
    out: Dict[str, Any] = {}
    for label, folder, files in (("annual", Path(dataset_dir), ("annual.csv", "issues.csv", "quality.csv")),
                                 ("quarterly", Path(dataset_dir) / "quarterly", ("quarterly.csv", "ttm.csv", "issues.csv", "freshness.csv", "unreliable_inputs.csv"))):
        if not folder.exists():
            continue
        entry: Dict[str, Any] = {"rows": {f: max(0, len(ledger.read_csv(folder / f))) for f in files if (folder / f).exists()}}
        if (folder / "MANIFEST.json").exists():
            manifest = json.loads((folder / "MANIFEST.json").read_text(encoding="utf-8"))
            entry["as_of_utc"] = manifest.get("as_of_utc", "")
            entry["companies"] = manifest.get("companies", "")
            if "currentness_counts" in manifest:
                entry["currentness"] = manifest["currentness_counts"]
        out[label] = entry
    return out


# ---------------------------------------------------------------------------------------------------------------
# One run
# ---------------------------------------------------------------------------------------------------------------
def run_pipeline(ctx: RunContext) -> RunResult:
    started = ctx.now()
    result = RunResult()
    check_source_version(ctx)
    ttl = timedelta(hours=ctx.config.lease_ttl_hours)
    fence: Optional[PT.Fence] = ctx.target.acquire_or_takeover(ctx.run_id, started, ttl) if ctx.target else None
    lost_lease = False
    try:
        _fault("after_lease")
        with J.WriterLock(ctx.ledger_dir, ctx.run_id, now=ctx.now):
            ctx.log(f"prepare: {_prepare_local_state(ctx)}")
            _ensure_ledger(ctx, started)
            finalised = finalise_interrupted_snapshots(ctx)
            if finalised:
                ctx.log(f"finalised the snapshot rows of interrupted runs: {finalised}")
            store = StateStore(ctx.state_dir)
            ctx.state = store
            counter = {"n": 0}

            def counted(url: str):
                if counter["n"] >= ctx.config.request_budget:
                    raise sec_fetch.BudgetExceeded(f"request budget of {ctx.config.request_budget} used up")
                counter["n"] += 1
                return ctx.fetch(url)

            poll_manifest = sec_fetch.Manifest(Path(ctx.state_dir) / "poll_manifest.csv", FETCH_COLUMNS, "run_context")
            poll = sec_fetch.Collector(poll_manifest, ctx.evidence_dir, ctx.run_id, fetch=counted, now=ctx.now, min_interval=ctx.config.min_interval)
            cap = sec_fetch.Collector(sec_fetch.Manifest(ctx.ledger_dir / "fetch_manifest.csv", FETCH_COLUMNS, "run_context"), ctx.evidence_dir, ctx.run_id,
                                      fetch=counted, now=ctx.now, min_interval=ctx.config.min_interval)
            snapshot_id = new_snapshot_id(ctx.ledger_dir, started)
            members = sorted(ctx.universe.members, key=lambda m: (store.get(m.cik10).last_poll_ok_utc, m.cik))
            reconcile_ids = {m.cik10 for m in sorted(
                (m for m in ctx.universe.members if not store.get(m.cik10).last_reconciled_utc
                 or started - parse(store.get(m.cik10).last_reconciled_utc) >= timedelta(days=ctx.config.reconcile_days)),
                key=lambda m: (store.get(m.cik10).last_reconciled_utc, m.cik))[: ctx.config.reconcile_cap]}
            since_checkpoint = 0
            try:
                for member in members:
                    if (ctx.now() - started).total_seconds() > ctx.config.time_cap_seconds:
                        result.outcome, result.detail = PARTIAL, "time cap reached"
                        break
                    _fault(f"before_poll:{member.cik10}")
                    what, capture = process_company(ctx, member, snapshot_id, poll, cap, member.cik10 in reconcile_ids)
                    result.polled += 1
                    _fault(f"after_company:{member.cik10}")
                    if what in ("POLL_FAILED", "CAPTURE_FAILED"):
                        result.polls_failed += 1
                    if capture:
                        result.captured.append(member.cik10)
                        since_checkpoint += 1
                        if ctx.target and since_checkpoint >= ctx.config.checkpoint_every:
                            fence = ctx.target.renew(fence, ctx.now(), ttl)
                            publish_checkpoint(ctx, fence, poll_manifest, store)
                            since_checkpoint = 0
            except sec_fetch.CollectionBlocked as exc:
                result.outcome, result.detail = BLOCKED, str(exc)[:200]
            except sec_fetch.BudgetExceeded as exc:
                result.outcome, result.detail = PARTIAL, str(exc)[:200]
            if (ctx.freshness_policy_path or ctx.quarterly_policy_path) and result.outcome != BLOCKED:  # income-statement verification of newly flagged reports (at most 2 requests each)
                try:
                    failures: List[str] = []
                    if ctx.freshness_policy_path:
                        stmt = sec_fetch.Collector(sec_fetch.Manifest(Path(ctx.state_dir) / "statement_manifest.csv", FETCH_COLUMNS, "run_context"), ctx.evidence_dir,
                                                   ctx.run_id, fetch=counted, now=ctx.now, min_interval=ctx.config.min_interval)
                        added = AD.run_statement_checks(ctx.ledger_dir, ctx.universe.members, AE.AsOf(ctx.now()), AE.FreshnessPolicy.load(ctx.freshness_policy_path),
                                                        statement_checks_path(ctx), stmt, ctx.run_id, ctx.now, failures)
                        ctx.log(f"statement checks: {len(added)} filings checked, {len(failures)} failed and will be retried")
                    if ctx.quarterly_policy_path:
                        stmtq = sec_fetch.Collector(sec_fetch.Manifest(Path(ctx.state_dir) / "statement_manifest_quarterly.csv", FETCH_COLUMNS, "run_context"), ctx.evidence_dir,
                                                    ctx.run_id, fetch=counted, now=ctx.now, min_interval=ctx.config.min_interval)
                        addedq = QD.run_quarterly_statement_checks(ctx.ledger_dir, ctx.universe.members, AE.AsOf(ctx.now()), QF.QuarterlyFreshnessPolicy.load(ctx.quarterly_policy_path),
                                                                   quarterly_checks_path(ctx), stmtq, ctx.run_id, ctx.now, failures)
                        ctx.log(f"quarterly statement checks: {len(addedq)} filings checked, {len(failures)} failed in all and will be retried")
                except sec_fetch.CollectionBlocked as exc:
                    result.outcome, result.detail = BLOCKED, str(exc)[:200]
                except sec_fetch.BudgetExceeded as exc:
                    result.outcome, result.detail = PARTIAL, str(exc)[:200]
            result.requests = counter["n"]
            if result.outcome == NO_CHANGE_OK:
                if result.polls_failed:
                    result.outcome = PARTIAL
                elif result.captured:
                    result.outcome = CHANGES_CAPTURED
            # the snapshot row that this run's captures refer to (written once, last)
            if result.captured:
                _fault("before_snapshot_row")
                write_snapshot_row(ctx, snapshot_id, started)
            J.write_checkpoint(ctx.ledger_dir, now=ctx.now)
            store.write_status_csv(ctx.now(), ctx.config)
            gate_ok, reasons = evaluate_gate(ctx, result.outcome, store)
            scratch_stack = contextlib.ExitStack()      # holds the built dataset open until it is published: what is verified is exactly what is published
            dataset_dir, fingerprint = None, None
            if gate_ok and ctx.target and (ctx.freshness_policy_path or ctx.quarterly_policy_path):
                dataset_dir, fingerprint = _build_dataset(ctx, Path(scratch_stack.enter_context(tempfile.TemporaryDirectory(prefix="dataset_"))))
                result.datasets = dataset_summary(dataset_dir)
                if ctx.dataset_verifier:
                    problems, notes = ctx.dataset_verifier(ctx, dataset_dir)
                    result.verification_notes = list(notes)
                    if problems:
                        gate_ok, reasons = False, [f"dataset verification: {p}" for p in problems][:30]
            result.gate_passed, result.gate_reasons = gate_ok, reasons
            if ctx.target:
                fence = ctx.target.renew(fence, ctx.now(), ttl)
            store.record_run({"run_id": ctx.run_id, "started_utc": fmt(started), "finished_utc": fmt(ctx.now()), "outcome": result.outcome,
                              "polled": result.polled, "captured": len(result.captured), "polls_failed": result.polls_failed, "requests": result.requests,
                              "gate_passed": gate_ok, "gate_reasons": " | ".join(reasons)[:500],
                              "code_commit": (ctx.prov or provenance.Provenance()).csv_fields().get("code_commit", ""),
                              "environment_sha256": provenance.environment_fingerprint()["sha256"], "lease_version": fence.version if fence else ""})
            store.save()
            if ctx.target:  # the final checkpoint includes the run record; LATEST_VERIFIED may only point at it, and only through the gate
                checkpoint = publish_checkpoint(ctx, fence, poll_manifest, store)
                verified = ctx.target.latest_verified()
                held_tree = (json.loads((ctx.target.root / "checkpoints" / f"{verified['checkpoint_version']:06d}.json").read_text())["tree_sha256"]
                             if verified else None)
                try:
                    if gate_ok:
                        previous = ((verified or {}).get("details") or {}).get("dataset")
                        if checkpoint["tree_sha256"] != held_tree or (fingerprint is not None and fingerprint != previous):  # nothing new: the pointer stays
                            _fault("before_verified")
                            details = {"run_id": ctx.run_id, "outcome": result.outcome,
                                       "code_commit": (ctx.prov or provenance.Provenance()).csv_fields().get("code_commit", "unknown")}
                            if fingerprint is not None:
                                details["dataset"] = fingerprint
                            details.update(ctx.record_tags)
                            ctx.target.advance_verified(fence, ctx.now(), checkpoint["version"], details, dataset_dir=dataset_dir)
                            _fault("after_verified")
                finally:
                    scratch_stack.close()
            else:
                scratch_stack.close()
    except PT.LeaseLost:
        lost_lease = True
        result.outcome, result.detail = FAILED_RUN, "LEASE_LOST: another writer holds the current lease; nothing further was published"
        raise
    finally:
        if fence and ctx.target and not lost_lease:
            try:
                ctx.target.release(fence, ctx.now())
            except PT.LeaseLost:
                pass
    return result
