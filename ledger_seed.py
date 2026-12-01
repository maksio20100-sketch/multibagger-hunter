"""Seed the M2 ledger OFFLINE from SEC evidence that is already stored (M2.1).

For the 100 companies of the active universe the M1 draw already downloaded and stored, as fingerprint-verified evidence, each company's
company-facts file and filing list. This module turns that evidence into the first state of the M2 ledger without a single request.
Older filing-list pages (the filing history before the `recent` block) come from the shared fetch layer's manifest.

WHAT THE SEED IS, HONESTLY
--------------------------
* It is an OBSERVATION made on 2026-11-28 (the M1 downloads), recorded with each download's own retrieval time in `sources.csv`.
  Every fact in it, including facts filed years ago, has `first_seen_snapshot` = this seed: that is when WE first saw it.
* The PAST is reconstructed from that single observation, using each filing's SEC acceptance timestamp as the "known at" time. That
  is a reconstruction, not a record of what the SEC published on those dates, and it is never described as fully verified point-in-time.
* The seed does not touch the M0 ledger (`data/ledger_v2`) or the frozen v0 ledger (`data/ledger`).

Every company is one journalled transaction (`ledger_journal`), so an interrupted seed resumes exactly where it stopped and produces the
same bytes as an uninterrupted one.
"""

import csv
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import ledger
import ledger_journal as J
import ledger_scope
import ledger_v2
import provenance
import sec_client
from active_universe import ActiveUniverse, Member

SCOPE_FILE = "LEDGER_SCOPE.json"
SEED_RECORD_FILE = "SEED_RECORD.json"
TOOL = "m2.1 seed from stored evidence (ledger_seed)"


class SeedError(Exception):
    """The seed cannot proceed honestly (missing evidence, mismatched files)."""


@dataclass
class CompanyEvidence:
    member: Member
    submissions: Dict[str, str]  # manifest row
    companyfacts: Dict[str, str]
    pages: List[Dict[str, str]]  # manifest rows of the older filing-list pages, in the order the filing list names them


def _read_manifest(path: Path) -> Dict[str, Dict[str, str]]:
    """The LATEST row per URL of an append-only manifest (the same rule the shared fetch layer uses)."""
    latest: Dict[str, Dict[str, str]] = {}
    with open(path, newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            latest[row["url"]] = row
    return latest


def gather_evidence(universe: ActiveUniverse, m1_manifest: Path, history_manifest: Optional[Path], evidence_dir: Path
                    ) -> Tuple[List[CompanyEvidence], List[str]]:
    """Locate each company's stored evidence. Returns (evidence, problems); a company with missing evidence is a PROBLEM, not skipped."""
    m1 = _read_manifest(m1_manifest)
    history = _read_manifest(history_manifest) if history_manifest and Path(history_manifest).exists() else {}
    found: List[CompanyEvidence] = []
    problems: List[str] = []
    for member in sorted(universe.members, key=lambda m: m.cik):
        sub_url = sec_client.SUBMISSIONS_URL.format(cik=member.cik10)
        facts_url = sec_client.COMPANYFACTS_URL.format(cik=member.cik10)
        sub, facts = m1.get(sub_url), m1.get(facts_url)
        if not sub or sub["outcome"] != "OK":
            problems.append(f"CIK{member.cik10}: no stored filing list"); continue
        if not facts or facts["outcome"] != "OK":
            problems.append(f"CIK{member.cik10}: no stored company facts"); continue
        main = json.loads(ledger.read_blob(evidence_dir, sub["sha256"]))
        pages, bad = [], False
        for page in main.get("filings", {}).get("files", []):
            row = history.get(sec_client.SUBMISSIONS_FILE_URL.format(name=page["name"]))
            if not row or row["outcome"] != "OK":
                problems.append(f"CIK{member.cik10}: older filing-list page {page['name']} is not stored")
                bad = True
                continue
            pages.append(row)
        if not bad:
            found.append(CompanyEvidence(member, sub, facts, pages))
    return found, problems


# ---------------------------------------------------------------------------------------------------------------
def _source_row(snapshot_id: str, ticker: str, cik10: str, kind: str, manifest_row: Dict[str, str]) -> Dict[str, str]:
    return {"snapshot_id": snapshot_id, "ticker": ticker, "cik": cik10, "kind": kind, "url": manifest_row["url"],
            "retrieved_utc": manifest_row["retrieved_utc"], "http_status": manifest_row["http_status"],
            "content_bytes": manifest_row["bytes"], "sha256": manifest_row["sha256"], "etag": "", "last_modified": "",
            "server_date": manifest_row.get("server_date", "")}  # blank when the download did not record the SEC's Date header


def capture_company(ledger_dir: Path, evidence_dir: Path, snapshot_id: str, item: CompanyEvidence,
                    now: Callable[[], datetime] = lambda: datetime.now(timezone.utc), scope: Optional[ledger_scope.Scope] = None) -> Dict[str, Any]:
    """One company, one journalled transaction. Returns the capture row."""
    member, cik10 = item.member, item.member.cik10
    main_bytes = ledger.read_blob(evidence_dir, item.submissions["sha256"])
    facts_bytes = ledger.read_blob(evidence_dir, item.companyfacts["sha256"])
    page_bytes = [ledger.read_blob(evidence_dir, r["sha256"]) for r in item.pages]
    observed = {"facts": (scope or ledger_scope.M2).extract_fact_rows(json.loads(facts_bytes)),
                "filings": ledger_scope.extract_filing_rows(json.loads(main_bytes), [json.loads(b) for b in page_bytes])}
    capture = {"snapshot_id": snapshot_id, "ticker": member.primary_ticker, "cik": cik10,
               "companyfacts_sha256": item.companyfacts["sha256"], "submissions_sha256": item.submissions["sha256"],
               "submission_pages_sha256": ";".join(r["sha256"] for r in item.pages)}
    appends: List[Tuple[Path, List[str], List[Dict[str, Any]]]] = []
    for spec in ledger_v2.TABLES:
        versions, events, stats = ledger_v2.plan_observation(spec, cik10, [], [], observed[spec.name], snapshot_id)
        appends.append((ledger_v2.company_path(ledger_dir, spec, cik10), spec.version_cols, versions))
        for stat in ("observed", "added", "superseded", "removed", "restored", "payload_changed"):
            capture[f"{spec.name}_{stat}"] = str(stats[stat])
    sources = [_source_row(snapshot_id, member.primary_ticker, cik10, "submissions", item.submissions),
               _source_row(snapshot_id, member.primary_ticker, cik10, "companyfacts", item.companyfacts)]
    sources += [_source_row(snapshot_id, member.primary_ticker, cik10, "submissions_page", r) for r in item.pages]
    appends.append((ledger_dir / "sources.csv", ledger_v2.SOURCE_COLUMNS, sources))
    appends.append((ledger_dir / "captures.csv", ledger_v2.CAPTURE_COLUMNS, [capture]))
    shas = [item.submissions["sha256"], item.companyfacts["sha256"]] + [r["sha256"] for r in item.pages]
    J.run_transaction(ledger_dir, J.fresh_txn_id(ledger_dir, f"{snapshot_id}-CIK{cik10}"), appends, evidence_dir, shas, now=now)
    return capture


def existing_seed_id(ledger_dir: Path) -> Optional[str]:
    """If an earlier seed was interrupted, its snapshot id (so a re-run resumes it); None if there is none or it finished."""
    captures = ledger.read_csv(Path(ledger_dir) / "captures.csv")
    finished = {s["snapshot_id"] for s in ledger.read_csv(Path(ledger_dir) / "snapshots.csv")}
    ids = sorted({c["snapshot_id"] for c in captures} - finished)
    return ids[-1] if ids else None


def seed_ledger(universe: ActiveUniverse, evidence: List[CompanyEvidence], ledger_dir: Path, evidence_dir: Path,
                prov: Optional[provenance.Provenance] = None, snapshot_id: Optional[str] = None,
                now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                progress: Callable[[str], None] = lambda s: None, scope: Optional[ledger_scope.Scope] = None,
                what_this_is: Optional[str] = None) -> Dict[str, Any]:
    """Seed (or resume seeding) the ledger from stored evidence. Idempotent: a finished seed is never repeated. `scope` defaults to the M2 scope."""
    scope = scope or ledger_scope.M2
    ledger_dir = Path(ledger_dir)
    prov = prov or provenance.Provenance()
    existing_scope = ledger_dir / SCOPE_FILE
    if existing_scope.exists() and json.loads(existing_scope.read_text(encoding="utf-8")).get("scope_sha256") != scope.sha256():
        raise SeedError("this ledger folder was started under a different scope; refusing to mix scopes")   # checked BEFORE anything else, even for a finished seed
    if (ledger_dir / "snapshots.csv").exists() and ledger.read_csv(ledger_dir / "snapshots.csv") and not existing_seed_id(ledger_dir):
        return {"status": "already_seeded", "captured": 0}
    started = now()
    with J.WriterLock(ledger_dir, run_id=f"seed-{started.strftime('%Y%m%dT%H%M%SZ')}", now=now):
        recovered = J.recover(ledger_dir, evidence_dir, now=now)
        snapshot_id = snapshot_id or existing_seed_id(ledger_dir) or started.strftime("%Y%m%dT%H%M%SZ")
        ledger_v2.ensure_format(ledger_dir, started)
        scope_path = ledger_dir / SCOPE_FILE
        if not scope_path.exists():
            J.durable_write_bytes(scope_path, json.dumps(dict(scope.description(), scope_sha256=scope.sha256()),
                                                         indent=1, sort_keys=True).encode("utf-8"), "scope")
        elif json.loads(scope_path.read_text(encoding="utf-8")).get("scope_sha256") != scope.sha256():
            raise SeedError("this ledger folder was started under a different scope; refusing to mix scopes")
        captured, skipped, totals = 0, 0, {"facts": 0, "filings": 0}
        for index, item in enumerate(evidence, start=1):
            if J.is_committed(ledger_dir, f"{snapshot_id}-CIK{item.member.cik10}"):
                skipped += 1
                continue
            capture = capture_company(ledger_dir, evidence_dir, snapshot_id, item, now=now, scope=scope)
            captured += 1
            totals["facts"] += int(capture["facts_added"])
            totals["filings"] += int(capture["filings_added"])
            progress(f"[{index}/{len(evidence)}] CIK{item.member.cik10} {item.member.primary_ticker}: "
                     f"{capture['facts_added']} fact versions, {capture['filings_added']} filings")
        all_captures = [c for c in ledger.read_csv(ledger_dir / "captures.csv") if c["snapshot_id"] == snapshot_id]
        if len(all_captures) != len(evidence):
            raise SeedError(f"{len(all_captures)} captures for {len(evidence)} companies; not writing the snapshot row")
        sources = [s for s in ledger.read_csv(ledger_dir / "sources.csv") if s["snapshot_id"] == snapshot_id]
        snapshot_row = dict(prov.csv_fields(), snapshot_id=snapshot_id, started_utc=started.strftime("%Y-%m-%dT%H:%M:%SZ"),
                            finished_utc=now().strftime("%Y-%m-%dT%H:%M:%SZ"), code_dirty_legacy="", tool=TOOL,
                            universe_id=f"{universe.universe_id}/{universe.revision}",
                            tickers=";".join(sorted(m.primary_ticker for m in universe.members)), sources=str(len(sources)),
                            facts_added=str(sum(int(c["facts_added"]) for c in all_captures)), facts_superseded="0", facts_removed="0",
                            facts_restored="0", filings_added=str(sum(int(c["filings_added"]) for c in all_captures)))
        J.run_transaction(ledger_dir, f"{snapshot_id}-SNAPSHOT", [(ledger_dir / "snapshots.csv", ledger_v2.SNAPSHOT_COLUMNS, [snapshot_row])],
                          evidence_dir, [], now=now)
        retrieved = sorted(s["retrieved_utc"] for s in sources)
        record = {"snapshot_id": snapshot_id, "universe": {"id": universe.universe_id, "revision": universe.revision,
                                                           "fingerprint": universe.fingerprint, "companies": len(universe.members),
                                                           "basis": universe.basis},
                  "scope_id": scope.scope_id, "scope_sha256": scope.sha256(), "evidence_retrieved_between_utc": [retrieved[0], retrieved[-1]],
                  "what_this_is": what_this_is or ("an OBSERVATION of 2026-11-28 recorded from stored M1 evidence (each download's own retrieval time is in "
                                   "sources.csv); every fact's first_seen_snapshot is this seed. Earlier history is RECONSTRUCTED from "
                                   "that single observation using filing acceptance times; it is not verified point-in-time data."),
                  "recovered_before_seeding": recovered}
        J.durable_write_bytes(ledger_dir / SEED_RECORD_FILE, json.dumps(record, indent=1, sort_keys=True).encode("utf-8"), "seedrec")
        J.write_checkpoint(ledger_dir, now=now)
    return {"status": "seeded", "snapshot_id": snapshot_id, "captured": captured, "resumed_skipped": skipped, "totals": totals}


# ---------------------------------------------------------------------------------------------------------------
def verify_seed(universe: ActiveUniverse, ledger_dir: Path, evidence_dir: Path, deep: bool = True, scope: Optional[ledger_scope.Scope] = None) -> Dict[str, Any]:
    """Everything that can be checked about a seeded ledger: v2 consistency, the deep re-read of the raw evidence under the M2 scope,
    the transaction history chain, closed journals, scope, and exact coverage of the active universe."""
    ledger_dir = Path(ledger_dir)
    scope = scope or ledger_scope.M2
    result = ledger_v2.verify_ledger(ledger_dir, evidence_dir, deep=deep,
                                     extractors=(scope.extract_fact_rows, ledger_scope.extract_filing_rows))
    problems = list(result["problems"])
    problems += [f"history: {p}" for p in J.verify_history(ledger_dir)]
    for entry in J.open_transactions(ledger_dir):
        problems.append(f"open journal transaction {entry['txn_id']}")
    scope_path = ledger_dir / SCOPE_FILE
    if not scope_path.exists() or json.loads(scope_path.read_text(encoding="utf-8")).get("scope_sha256") != scope.sha256():
        problems.append("ledger scope file missing or different from the current scope")
    captured = sorted({int(c["cik"]) for c in ledger.read_csv(ledger_dir / "captures.csv")})
    if captured != universe.ciks:
        problems.append(f"captured CIKs differ from the active universe: missing {sorted(set(universe.ciks) - set(captured))[:5]}, "
                        f"extra {sorted(set(captured) - set(universe.ciks))[:5]}")
    snapshots = ledger.read_csv(ledger_dir / "snapshots.csv")
    if len(snapshots) != 1:
        problems.append(f"expected exactly one snapshot row, found {len(snapshots)}")
    return {"counts": result["counts"], "problems": problems[:50], "ok": not problems}
