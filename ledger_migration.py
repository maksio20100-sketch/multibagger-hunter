"""Migrate a v0 ledger to the v2 format: non-destructive, and verified before it is put in place.

SAFETY RULES
------------
* The v0 files are only ever READ. Their SHA-256 fingerprints are recorded before and compared after.
* The new ledger is built in a temporary folder next to the destination. It is moved into place (one atomic
  rename) only after EVERY check below passed. If anything fails, the temporary folder is removed and nothing is left behind.
* If the destination already exists the migration refuses to run. It never overwrites.

WHAT IS CHECKED (a failure of any check aborts the migration)
-------------------------------------------------------------
 1. every v0 fact / filing record exists in v2 with identical content (including accession numbers and SEC
    acceptance timestamps), and v2 contains nothing extra;
 2. each record's first-seen snapshot and descriptive fields are preserved;
 3. each record's status (active / superseded / removed) is the same after replaying v2's events;
 4. each record's "last seen" snapshot, now DERIVED from the capture log, equals the value v0 stored;
 5. sources.csv (the integrity fingerprint of every SEC download) is identical;
 6. every v0 snapshot row is preserved (including the legacy dirty flag, kept in its own column);
 7. the v2 ledger passes its own integrity checks;
 8. DEEP CHECK (when the stored SEC evidence is available): for every historical snapshot, the state rebuilt from
    v2 equals exactly what the stored SEC files contained at that moment.

WHAT v0 COULD NOT RECORD (so cannot be recovered)
-------------------------------------------------
v0 overwrote descriptive fields (fiscal-period tags) with their latest value and forgot if a fact had ever
disappeared and returned. Those histories start in v2; the migration report says so.
"""

import hashlib
import json
import os
import shutil
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import ledger as v0
import ledger_v2 as v2
from ledger import read_csv


class MigrationError(Exception):
    """The migration was aborted; nothing was changed."""


def file_hashes(root: Path) -> Dict[str, str]:
    """SHA-256 of every file below `root`, keyed by relative path."""
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file()}


def _cik_of(path: Path) -> str:
    return path.stem.replace("CIK", "")


def migrate_v0_to_v2(v0_dir: Path, out_dir: Path, evidence_dir: Path,
                     now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                     require_evidence: bool = False) -> Dict[str, Any]:
    v0_dir, out_dir = Path(v0_dir), Path(out_dir)
    if not (v0_dir / "snapshots.csv").exists():
        raise MigrationError(f"{v0_dir} does not look like a v0 ledger (no snapshots.csv)")
    if out_dir.exists():
        raise MigrationError(f"{out_dir} already exists. Refusing to overwrite; remove or rename it yourself first.")
    tmp = out_dir.parent / (out_dir.name + ".migrating")
    if tmp.exists():
        raise MigrationError(f"{tmp} is left over from an earlier attempt. Remove it, then try again.")

    before = file_hashes(v0_dir)
    try:
        report = _build_and_verify(v0_dir, tmp, evidence_dir, now, before, require_evidence)
        if file_hashes(v0_dir) != before:
            raise MigrationError("the v0 ledger changed during migration (it must never be written to)")
        os.replace(tmp, out_dir)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)  # only our own temporary folder
        raise
    report["v0_untouched"] = True
    return report


def _build_and_verify(v0_dir: Path, tmp: Path, evidence_dir: Path, now: Callable[[], datetime],
                      before: Dict[str, str], require_evidence: bool) -> Dict[str, Any]:
    snapshots_v0 = read_csv(v0_dir / "snapshots.csv")
    sources_v0 = read_csv(v0_dir / "sources.csv")
    snapshot_ids = [s["snapshot_id"] for s in snapshots_v0]
    if snapshot_ids != sorted(snapshot_ids):
        raise MigrationError("v0 snapshots.csv is not in time order")

    v2.ensure_format(tmp, now(), migrated_from={"format_version": 0, "snapshots": snapshot_ids, "file_sha256": before})

    # --- sources: copied unchanged -------------------------------------------------------------------------
    v2.append_rows(tmp / "sources.csv", v0.SOURCE_COLUMNS, sources_v0)

    # --- captures: which evidence was read for each company in each snapshot --------------------------------
    captures: List[Dict[str, str]] = []
    for snap in snapshots_v0:
        for ticker in [t for t in snap["tickers"].split(";") if t]:
            mine = [s for s in sources_v0 if s["snapshot_id"] == snap["snapshot_id"] and s["ticker"] == ticker]
            by_kind = defaultdict(list)
            for s in mine:
                by_kind[s["kind"]].append(s)
            if len(by_kind["companyfacts"]) != 1 or len(by_kind["submissions"]) != 1:
                raise MigrationError(f"snapshot {snap['snapshot_id']} {ticker}: expected one companyfacts and one submissions source")
            captures.append({"snapshot_id": snap["snapshot_id"], "ticker": ticker, "cik": by_kind["companyfacts"][0]["cik"],
                             "companyfacts_sha256": by_kind["companyfacts"][0]["sha256"],
                             "submissions_sha256": by_kind["submissions"][0]["sha256"],
                             "submission_pages_sha256": ";".join(s["sha256"] for s in by_kind["submissions_page"])})
    capture_ids: Dict[str, List[str]] = defaultdict(list)
    for c in captures:
        capture_ids[c["cik"]].append(c["snapshot_id"])

    # --- versions + events, reconstructed from v0 rows -------------------------------------------------------
    events: List[Dict[str, str]] = []
    v0_rows: Dict[Tuple[str, str], List[Dict[str, str]]] = {}
    v2_rows: Dict[Tuple[str, str], List[Dict[str, str]]] = {}
    for spec, folder in ((v2.FACTS, "facts"), (v2.FILINGS, "submissions")):
        for path in sorted((v0_dir / folder).glob("CIK*.csv")):
            cik = _cik_of(path)
            rows = read_csv(path)
            versions = []
            for row in rows:
                key = v2.key_of(spec, row)
                versions.append(dict({c: row[c] for c in spec.key_cols + spec.payload_cols},
                                     version_id=v2.version_id(spec, key), first_seen_snapshot=row["first_seen_snapshot"]))
            by_slot: Dict[Tuple[str, ...], List[Dict[str, str]]] = defaultdict(list)
            for version in versions:
                by_slot[v2.slot_of(spec, version)].append(version)
            for row, version in zip(rows, versions):
                if row["status"] == "active":
                    continue
                later = [s for s in sorted(capture_ids[cik]) if s > row["last_seen_snapshot"]]
                if not later:
                    raise MigrationError(f"{path.name}: a {row['status']} row has no later capture to end in")
                ended = later[0]
                replacement = ""
                if row["status"] == "superseded":
                    candidates = sorted((v for v in by_slot[v2.slot_of(spec, version)]
                                         if v["first_seen_snapshot"] == ended and v["version_id"] != version["version_id"]),
                                        key=lambda v: v2.key_of(spec, v))
                    replacement = candidates[0]["version_id"] if candidates else ""
                events.append({"snapshot_id": ended, "cik": cik, "table": spec.name, "version_id": version["version_id"],
                               "event": row["status"], "superseded_by": replacement,
                               "detail": json.dumps({"reconstructed_from": "v0 status"})})
            v0_rows[(cik, spec.name)] = rows
            v2_rows[(cik, spec.name)] = versions
            v2.append_rows(v2.company_path(tmp, spec, cik), spec.version_cols, versions)
    events.sort(key=lambda e: (e["snapshot_id"], e["table"], e["version_id"]))
    v2.append_rows(tmp / "events.csv", v2.EVENT_COLUMNS, events)

    # --- capture counts, computed by replaying what was just written -------------------------------------------
    events_by = v2.load_events(tmp)
    for capture in captures:
        for spec in v2.TABLES:
            versions = v2_rows[(capture["cik"], spec.name)]
            evs = events_by.get((capture["cik"], spec.name), [])
            states = v2.replay(spec, versions, evs, upto=capture["snapshot_id"])
            here = [e for e in evs if e["snapshot_id"] == capture["snapshot_id"]]
            capture[f"{spec.name}_observed"] = str(sum(1 for s in states.values() if s.status == "active"))
            capture[f"{spec.name}_added"] = str(sum(1 for v in versions if v["first_seen_snapshot"] == capture["snapshot_id"]))
            for kind in ("superseded", "removed"):
                capture[f"{spec.name}_{kind}"] = str(sum(1 for e in here if e["event"] == kind))
            capture[f"{spec.name}_restored"] = "0"  # v0 could not record these
            capture[f"{spec.name}_payload_changed"] = "0"
    v2.append_rows(tmp / "captures.csv", v2.CAPTURE_COLUMNS, captures)

    # --- snapshots: keep every v0 value; the old whole-tree dirty flag moves to its own column -----------------
    snapshot_rows = []
    for snap in snapshots_v0:
        legacy = snap["code_dirty"]
        known_clean = legacy == "false"
        snapshot_rows.append({
            "snapshot_id": snap["snapshot_id"], "started_utc": snap["started_utc"], "finished_utc": snap["finished_utc"],
            "code_commit": snap["code_commit"],
            "source_dirty": "false" if known_clean else "unknown", "data_dirty": "false" if known_clean else "unknown",
            "source_dirty_paths": "", "dirty_basis": "legacy_whole_tree", "code_dirty_legacy": legacy,
            "tool": snap["tool"], "universe_id": snap["universe_id"], "tickers": snap["tickers"], "sources": snap["sources"],
            "facts_added": snap["facts_added"], "facts_superseded": snap["facts_superseded"],
            "facts_removed": snap["facts_removed"], "facts_restored": "", "filings_added": snap["submissions_added"]})
    v2.append_rows(tmp / "snapshots.csv", v2.SNAPSHOT_COLUMNS, snapshot_rows)

    # --- verification -----------------------------------------------------------------------------------------
    checks: List[Dict[str, Any]] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        checks.append({"check": name, "passed": bool(ok), "detail": detail})
        if not ok:
            raise MigrationError(f"verification failed: {name}. {detail}")

    totals = {"facts": 0, "filings": 0}
    for spec, folder in ((v2.FACTS, "facts"), (v2.FILINGS, "submissions")):
        for (cik, name), rows in v0_rows.items():
            if name != spec.name:
                continue
            new_versions = read_csv(v2.company_path(tmp, spec, cik))
            old_keys = {v2.key_of(spec, r) for r in rows}
            new_keys = {v2.key_of(spec, r) for r in new_versions}
            check(f"{spec.name} CIK{cik}: same records", old_keys == new_keys and len(rows) == len(new_versions),
                  f"v0 {len(rows)} rows, v2 {len(new_versions)} rows")
            totals[spec.name] += len(rows)
            new_by_key = {v2.key_of(spec, r): r for r in new_versions}
            check(f"{spec.name} CIK{cik}: first-seen and descriptive fields preserved",
                  all(new_by_key[v2.key_of(spec, r)]["first_seen_snapshot"] == r["first_seen_snapshot"]
                      and all(new_by_key[v2.key_of(spec, r)][c] == r[c] for c in spec.payload_cols) for r in rows))
            states = v2.replay(spec, new_versions, v2.load_events(tmp).get((cik, spec.name), []))
            id_by_key = {k: v["version_id"] for k, v in new_by_key.items()}
            check(f"{spec.name} CIK{cik}: status preserved",
                  all(states[id_by_key[v2.key_of(spec, r)]].status == r["status"] for r in rows))
            check(f"{spec.name} CIK{cik}: derived last-seen equals v0 last-seen",
                  all(v2.last_seen_snapshot(states[id_by_key[v2.key_of(spec, r)]], capture_ids[cik]) == r["last_seen_snapshot"]
                      for r in rows), "derived from the capture log")
    check("sources.csv identical (all evidence fingerprints preserved)", read_csv(tmp / "sources.csv") == sources_v0)
    migrated_snapshots = read_csv(tmp / "snapshots.csv")
    same_cols = ("snapshot_id", "started_utc", "finished_utc", "code_commit", "tool", "universe_id", "tickers", "sources",
                 "facts_added", "facts_superseded", "facts_removed")
    check("every v0 snapshot row preserved",
          len(migrated_snapshots) == len(snapshots_v0) and all(
              all(n[c] == o[c] for c in same_cols) and n["filings_added"] == o["submissions_added"]
              and n["code_dirty_legacy"] == o["code_dirty"] for n, o in zip(migrated_snapshots, snapshots_v0)))
    check("per-snapshot added counts agree with v0's own totals", all(
        sum(int(c["facts_added"]) for c in read_csv(tmp / "captures.csv") if c["snapshot_id"] == o["snapshot_id"])
        == int(o["facts_added"]) for o in snapshots_v0))

    integrity = v2.verify_ledger(tmp, evidence_dir, deep=True)
    skipped = integrity["counts"].get("deep_skipped_no_evidence", 0)
    check("v2 ledger passes its own integrity checks and the deep evidence cross-check", integrity["ok"],
          "; ".join(integrity["problems"][:3]))
    if require_evidence and skipped:
        raise MigrationError(f"{skipped} captures could not be deep-checked because their evidence is not stored locally")

    report = {"migrated_utc": now().strftime("%Y-%m-%dT%H:%M:%SZ"), "from_format": 0, "to_format": 2,
              "snapshots": snapshot_ids, "records_migrated": totals,
              "events_reconstructed": len(events),
              "captures_reconstructed": len(captures),
              "checks_passed": len(checks), "checks": checks,
              "integrity_counts": integrity["counts"],
              "deep_check": "complete" if not skipped else f"partial ({skipped} captures had no local evidence)",
              "v0_file_sha256": before,
              "not_recoverable_from_v0": [
                  "history of descriptive-field changes (v0 kept only the latest values)",
                  "history of facts that disappeared and returned (v0 showed them as simply active)",
                  "per-snapshot restored / payload-changed counts (recorded as 0)"]}
    (tmp / "MIGRATION_REPORT.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return report
