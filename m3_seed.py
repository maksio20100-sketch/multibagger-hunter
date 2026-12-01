"""Seed the M3 ledger (scope `m3-scope-1`) OFFLINE from the evidence the M2 ledger already refers to (M3.4; docs/M3_METHODOLOGY.md section 10).

The M2 ledger records which stored documents each of its captures was made from (`sources.csv`, `captures.csv`). This module replays exactly those documents, in the same
capture order and with the same snapshot ids and times, into a NEW ledger folder under the wider M3 scope. So:
  * no SEC request is made and no new evidence is needed (the stored company-facts documents hold every concept);
  * every fact version that M2 recorded gets the SAME version id and first-seen snapshot in the M3 ledger (a regression test compares them);
  * facts of the new concepts are first seen at the first replayed snapshot, i.e. they are RECONSTRUCTED like the rest of the seed-era data;
  * the M2 ledger folder is only READ: it is never written, and the new ledger refuses to share a folder with a different scope.
"""

import json
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import active_universe
import ledger
import ledger_scope
import ledger_seed
import m3_metrics

M3_NOTE = ("an OBSERVATION replayed OFFLINE from the stored evidence that the M2 ledger was seeded from, under the wider M3 scope: every fact's first_seen_snapshot is the "
           "seed snapshot, earlier history is RECONSTRUCTED from that single observation using filing acceptance times, and the facts of the concepts added in M3 are "
           "reconstructed in exactly the same sense. It is not verified point-in-time data.")


class M3SeedError(Exception):
    pass


def evidence_from_ledger(source_ledger: Path, universe: active_universe.ActiveUniverse, snapshot_id: Optional[str] = None) -> List[ledger_seed.CompanyEvidence]:
    """The CompanyEvidence of one snapshot of the M2 ledger (default: its first), rebuilt from its own sources and captures. Nothing is fetched."""
    source_ledger = Path(source_ledger)
    sources = ledger.read_csv(source_ledger / "sources.csv")
    captures = ledger.read_csv(source_ledger / "captures.csv")
    snapshot_id = snapshot_id or min(c["snapshot_id"] for c in captures)
    by_cik: Dict[str, Dict[str, List[Dict[str, str]]]] = {}
    for row in sources:
        if row["snapshot_id"] == snapshot_id:
            by_cik.setdefault(row["cik"], {}).setdefault(row["kind"], []).append(row)

    def manifest_row(src: Dict[str, str]) -> Dict[str, str]:     # the shape ledger_seed expects of a stored download
        return {"url": src["url"], "retrieved_utc": src["retrieved_utc"], "http_status": src["http_status"], "bytes": src["content_bytes"], "sha256": src["sha256"],
                "server_date": src.get("server_date", "")}

    out: List[ledger_seed.CompanyEvidence] = []
    for member in sorted(universe.members, key=lambda m: m.cik):
        kinds = by_cik.get(member.cik10, {})
        capture = next((c for c in captures if c["cik"] == member.cik10 and c["snapshot_id"] == snapshot_id), None)
        if not capture or len(kinds.get("submissions", [])) != 1 or len(kinds.get("companyfacts", [])) != 1:
            raise M3SeedError(f"CIK{member.cik10}: the M2 ledger has no complete capture for snapshot {snapshot_id}")
        by_sha = {r["sha256"]: r for r in kinds.get("submissions_page", [])}
        order = [s for s in capture["submission_pages_sha256"].split(";") if s]
        if sorted(order) != sorted(by_sha):
            raise M3SeedError(f"CIK{member.cik10}: the capture's page list does not match its recorded sources")
        out.append(ledger_seed.CompanyEvidence(member, manifest_row(kinds["submissions"][0]), manifest_row(kinds["companyfacts"][0]), [manifest_row(by_sha[s]) for s in order]))
    return out


def seed_m3(source_ledger: Path, evidence_dir: Path, target_ledger: Path, universe: active_universe.ActiveUniverse,
            progress: Callable[[str], None] = lambda s: None) -> Dict[str, Any]:
    """Replay the M2 ledger's seed snapshot into `target_ledger` under the M3 scope, with the same snapshot id, start time and provenance as the M2 seed."""
    source_ledger, target_ledger = Path(source_ledger).resolve(), Path(target_ledger).resolve()
    if source_ledger == target_ledger:
        raise M3SeedError("the target must be a NEW folder: the M2 ledger is never written")
    snapshots = ledger.read_csv(source_ledger / "snapshots.csv")
    if not snapshots:
        raise M3SeedError("the M2 ledger has no finished snapshot to replay")
    first = min(snapshots, key=lambda s: s["snapshot_id"])
    items = evidence_from_ledger(source_ledger, universe, first["snapshot_id"])
    from datetime import datetime, timezone
    started = datetime.strptime(first["started_utc"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    summary = ledger_seed.seed_ledger(universe, items, target_ledger, evidence_dir, snapshot_id=first["snapshot_id"], now=lambda: started, progress=progress,
                                      scope=m3_metrics.M3, what_this_is=M3_NOTE)
    return summary


def replay_matches_baseline(source_ledger: Path, target_ledger: Path) -> Dict[str, Any]:
    """Every fact and filing version of the M2 ledger must exist, unchanged, in the M3 ledger (same version id, same first-seen snapshot). The M3 ledger may hold MORE
    (the new concepts). Returns the counts and any differences."""
    problems: List[str] = []
    counts = {"m2_fact_versions": 0, "m3_fact_versions": 0, "new_concept_versions": 0, "filing_versions": 0}
    for table in ("facts", "filings"):
        for path in sorted((Path(source_ledger) / table).glob("CIK*.csv")):
            old = {r["version_id"]: r for r in ledger.read_csv(path)}
            new_path = Path(target_ledger) / table / path.name
            new = {r["version_id"]: r for r in ledger.read_csv(new_path)} if new_path.exists() else {}
            for vid, row in old.items():
                if vid not in new:
                    problems.append(f"{table}/{path.name}: version {vid} of the M2 ledger is missing from the M3 ledger")
                elif row != new[vid]:
                    problems.append(f"{table}/{path.name}: version {vid} differs")
            if table == "facts":
                counts["m2_fact_versions"] += len(old)
                counts["m3_fact_versions"] += len(new)
                counts["new_concept_versions"] += len(set(new) - set(old))
            else:
                counts["filing_versions"] += len(new)
                if set(new) != set(old):
                    problems.append(f"{table}/{path.name}: the filing versions differ between the ledgers")
    return {"counts": counts, "problems": problems[:20], "ok": not problems}
