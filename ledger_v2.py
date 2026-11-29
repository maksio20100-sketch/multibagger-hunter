"""Snapshot ledger, format v2: financial facts, state changes and observations kept SEPARATE.

WHY v2 EXISTS (problem U13)
---------------------------
In the first ledger format (v0, see ledger.py) every row stored three different things at once:
  1. the fact itself (permanent),
  2. whether it is still observed (can change),
  3. when it was last seen (changed in EVERY snapshot).
So a snapshot in which the SEC changed nothing still rewrote every row of every file
(5,347 rows, ~1.8 MB of git diff for five companies). That buries real changes and does not scale.

THE v2 DESIGN: three kinds of information, three kinds of file, all APPEND-ONLY
------------------------------------------------------------------------------
  facts/CIK*.csv, filings/CIK*.csv   FACT VERSIONS. One immutable row per distinct version of a fact
                                     (or filing record). Written once, never edited. Has a version_id
                                     (a fingerprint of the row's content) and first_seen_snapshot.
  events.csv                         STATE CHANGES. One row only when something CHANGES after a version was
                                     first seen: superseded (the SEC changed the value), removed (the SEC
                                     dropped it), restored (it came back), payload_changed (descriptive
                                     fields such as the fiscal-period tag changed). Unchanged facts write nothing.
  captures.csv                       OBSERVATIONS. One row per company per snapshot: exactly which stored
                                     evidence files were read (their fingerprints) and how many facts were
                                     observed. This is where "we looked and it was unchanged" lives.
  snapshots.csv, sources.csv         Snapshot metadata (including honest code provenance) and the
                                     fingerprint of every SEC download. Same idea as v0, append-only.

"Last seen" is no longer stored. It is DERIVED: a version that has not ended was last seen in the company's
latest capture; one that ended was last seen in the capture before the event that ended it.

The state of any version at any past snapshot can be rebuilt by replaying the events, and (when the evidence
is available) cross-checked against what the SEC actually sent at that moment: see verify_ledger(deep=True).

This module reuses the evidence store and SEC-JSON readers from ledger.py (v0), which is kept unchanged
for the migration and for its own tests.
"""

import csv
import hashlib
import io
import json
import os
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

import ledger as v0
import provenance
import sec_client
from ledger import FetchFn, SOURCE_COLUMNS, blob_path, read_blob, read_csv, sha256_hex, store_blob

FORMAT_VERSION = 2
FORMAT_FILE = "LEDGER_FORMAT.json"
TOOL_VERSION = "snapshot_ledger v2 (M0)"

VALID_EVENTS = {"superseded", "removed", "restored", "payload_changed"}
ENDING_EVENTS = {"superseded", "removed"}

EVENT_COLUMNS = ["snapshot_id", "cik", "table", "version_id", "event", "superseded_by", "detail"]
CAPTURE_COLUMNS = [
    "snapshot_id", "ticker", "cik", "companyfacts_sha256", "submissions_sha256", "submission_pages_sha256",
    "facts_observed", "facts_added", "facts_superseded", "facts_removed", "facts_restored", "facts_payload_changed",
    "filings_observed", "filings_added", "filings_superseded", "filings_removed", "filings_restored",
    "filings_payload_changed",
]
SNAPSHOT_COLUMNS = [
    "snapshot_id", "started_utc", "finished_utc", "code_commit", "source_dirty", "data_dirty", "source_dirty_paths",
    "dirty_basis", "code_dirty_legacy", "tool", "universe_id", "tickers", "sources", "facts_added",
    "facts_superseded", "facts_removed", "facts_restored", "filings_added",
]


# ---------------------------------------------------------------------------
# The two tables that have versions
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class TableSpec:
    name: str  # "facts" or "filings"
    key_cols: List[str]  # the columns that define "the same version"
    slot_cols: List[str]  # same slot + different value = an amendment of one thing
    payload_cols: List[str]  # descriptive extras, not part of the identity

    @property
    def version_cols(self) -> List[str]:
        return ["version_id"] + self.key_cols + self.payload_cols + ["first_seen_snapshot"]


FACTS = TableSpec("facts", v0.FACT_KEY, v0.FACT_SLOT, v0.FACT_PAYLOAD)
FILINGS = TableSpec("filings", v0.SUB_KEY, v0.SUB_SLOT, v0.SUB_PAYLOAD)
TABLES = (FACTS, FILINGS)


def key_of(spec: TableSpec, row: Dict[str, str]) -> Tuple[str, ...]:
    return tuple(row[c] for c in spec.key_cols)


def slot_of(spec: TableSpec, row: Dict[str, str]) -> Tuple[str, ...]:
    return tuple(row[c] for c in spec.slot_cols)


def version_id(spec: TableSpec, key: Tuple[str, ...]) -> str:
    """A short, stable fingerprint of a version's content. Editing a row breaks its id (verify detects this)."""
    return hashlib.sha256("\x1f".join((spec.name,) + tuple(key)).encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------------------
# Append-only file writing
# ---------------------------------------------------------------------------
def _csv_text(columns: List[str], rows: Iterable[Dict[str, Any]], header: bool) -> str:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=columns, lineterminator="\n")
    if header:
        writer.writeheader()
    for row in rows:
        writer.writerow({c: row.get(c, "") for c in columns})
    return buffer.getvalue()


def append_rows(path: Path, columns: List[str], rows: List[Dict[str, Any]]) -> None:
    """Add rows to the END of a CSV file. Existing bytes are never changed, and the file is not touched at all
    when there is nothing to add. Written via a temporary file then renamed, so a crash cannot corrupt it."""
    if not rows:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        existing = path.read_bytes()
        header = existing.split(b"\n", 1)[0].decode("utf-8")
        if header != ",".join(columns):
            raise ValueError(f"{path.name}: unexpected header (format mismatch); refusing to append")
        if existing and not existing.endswith(b"\n"):
            raise ValueError(f"{path.name}: does not end with a newline; refusing to append")
        new_bytes = existing + _csv_text(columns, rows, header=False).encode("utf-8")
    else:
        new_bytes = _csv_text(columns, rows, header=True).encode("utf-8")
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(new_bytes)
    os.replace(tmp, path)


def ensure_format(ledger_dir: Path, now: datetime, migrated_from: Optional[dict] = None) -> None:
    path = ledger_dir / FORMAT_FILE
    if path.exists():
        info = json.loads(path.read_text(encoding="utf-8"))
        if info.get("format_version") != FORMAT_VERSION:
            raise ValueError(f"{path} is format {info.get('format_version')}, expected {FORMAT_VERSION}")
        return
    ledger_dir.mkdir(parents=True, exist_ok=True)
    info = {"format_version": FORMAT_VERSION, "created_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "append_only_files": ["snapshots.csv", "sources.csv", "captures.csv", "events.csv", "facts/*.csv",
                                  "filings/*.csv"]}
    if migrated_from:
        info["migrated_from"] = migrated_from
    path.write_text(json.dumps(info, indent=2, sort_keys=True) + "\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# Rebuilding state by replaying events
# ---------------------------------------------------------------------------
@dataclass
class VersionState:
    status: str  # active | superseded | removed
    first_seen: str
    ended: str  # snapshot in which it was first NOT observed ("" while active)
    superseded_by: str
    payload: Dict[str, str]


def replay(spec: TableSpec, versions: List[Dict[str, str]], events: List[Dict[str, str]],
           upto: Optional[str] = None) -> Dict[str, VersionState]:
    """State of every version as of snapshot `upto` (or now). 'active' means: observed in that snapshot."""
    states: Dict[str, VersionState] = {}
    for row in versions:
        if upto is not None and row["first_seen_snapshot"] > upto:
            continue
        states[row["version_id"]] = VersionState("active", row["first_seen_snapshot"], "", "",
                                                 {c: row[c] for c in spec.payload_cols})
    for event in events:  # file order = time order
        if upto is not None and event["snapshot_id"] > upto:
            continue
        state = states.get(event["version_id"])
        if state is None:
            continue
        kind = event["event"]
        if kind in ENDING_EVENTS:
            state.status, state.ended, state.superseded_by = kind, event["snapshot_id"], event.get("superseded_by", "")
        elif kind == "restored":
            state.status, state.ended, state.superseded_by = "active", "", ""
        elif kind == "payload_changed":
            state.payload.update(json.loads(event.get("detail") or "{}"))
    return states


def last_seen_snapshot(state: VersionState, capture_ids: List[str]) -> str:
    """DERIVED 'last seen': the company's latest capture if the version is active, else the capture before it ended."""
    ordered = sorted(capture_ids)
    if state.status == "active":
        return ordered[-1] if ordered else ""
    earlier = [s for s in ordered if s < state.ended]
    return earlier[-1] if earlier else ""


def company_path(ledger_dir: Path, spec: TableSpec, cik: str) -> Path:
    return ledger_dir / spec.name / f"CIK{cik}.csv"


def load_events(ledger_dir: Path) -> Dict[Tuple[str, str], List[Dict[str, str]]]:
    grouped: Dict[Tuple[str, str], List[Dict[str, str]]] = defaultdict(list)
    for event in read_csv(ledger_dir / "events.csv"):
        grouped[(event["cik"], event["table"])].append(event)
    return grouped


def capture_ids_for(ledger_dir: Path, cik: str) -> List[str]:
    return sorted(c["snapshot_id"] for c in read_csv(ledger_dir / "captures.csv") if c["cik"] == cik)


def keys_active_at(ledger_dir: Path, spec: TableSpec, cik: str, snapshot_id: str) -> Set[Tuple[str, ...]]:
    """The set of fact/filing versions that were observed in `snapshot_id` (rebuilt from the ledger alone)."""
    versions = read_csv(company_path(ledger_dir, spec, cik))
    events = load_events(ledger_dir).get((cik, spec.name), [])
    states = replay(spec, versions, events, upto=snapshot_id)
    by_id = {v["version_id"]: v for v in versions}
    return {key_of(spec, by_id[vid]) for vid, s in states.items() if s.status == "active"}


# ---------------------------------------------------------------------------
# Planning one observation: what (if anything) must be appended?
# ---------------------------------------------------------------------------
def plan_observation(spec: TableSpec, cik: str, existing_versions: List[Dict[str, str]],
                     existing_events: List[Dict[str, str]], observed_rows: List[Dict[str, str]],
                     snapshot_id: str) -> Tuple[List[Dict[str, str]], List[Dict[str, str]], Counter]:
    """Compare what the SEC sent now with the ledger. Returns ONLY the new version rows and new events."""
    stats: Counter = Counter()
    observed: Dict[Tuple[str, ...], Dict[str, str]] = {}
    for row in observed_rows:
        observed.setdefault(key_of(spec, row), row)
    stats["observed"] = len(observed)

    states = replay(spec, existing_versions, existing_events)
    rows_by_id = {v["version_id"]: v for v in existing_versions}
    observed_by_id = {version_id(spec, k): (k, r) for k, r in observed.items()}

    observed_slots: Dict[Tuple[str, ...], List[str]] = defaultdict(list)
    for vid, (key, row) in sorted(observed_by_id.items(), key=lambda kv: kv[1][0]):
        observed_slots[slot_of(spec, row)].append(vid)

    new_versions: List[Dict[str, str]] = []
    new_events: List[Dict[str, str]] = []

    def event(vid: str, kind: str, superseded_by: str = "", detail: str = "") -> None:
        new_events.append({"snapshot_id": snapshot_id, "cik": cik, "table": spec.name, "version_id": vid,
                           "event": kind, "superseded_by": superseded_by, "detail": detail})

    for vid, (key, row) in sorted(observed_by_id.items(), key=lambda kv: kv[1][0]):
        state = states.get(vid)
        if state is None:
            new_versions.append(dict(row, version_id=vid, first_seen_snapshot=snapshot_id))
            stats["added"] += 1
            continue
        if state.status != "active":
            event(vid, "restored")
            stats["restored"] += 1
        drift = {c: row[c] for c in spec.payload_cols if row.get(c) and row[c] != state.payload.get(c, "")}
        if drift:
            event(vid, "payload_changed", detail=json.dumps(drift, sort_keys=True))
            stats["payload_changed"] += 1

    for vid in sorted(states):
        state = states[vid]
        if state.status != "active" or vid in observed_by_id:
            continue
        replacements = observed_slots.get(slot_of(spec, rows_by_id[vid]), [])
        if replacements:
            event(vid, "superseded", superseded_by=replacements[0])
            stats["superseded"] += 1
        else:
            event(vid, "removed")
            stats["removed"] += 1
    return new_versions, new_events, stats


# ---------------------------------------------------------------------------
# One snapshot run
# ---------------------------------------------------------------------------
def _utc_stamp(moment: datetime) -> str:
    return moment.strftime("%Y%m%dT%H%M%SZ")


def run_snapshot(tickers: List[str], fetch: FetchFn, ledger_dir: Path, evidence_dir: Path, universe_id: str,
                 prov: Optional[provenance.Provenance] = None,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> Dict[str, Any]:
    """Download, store evidence, and append to the ledger ONLY what changed. Returns a summary."""
    prov = prov or provenance.Provenance()
    started = now()
    snapshot_id = _utc_stamp(started)
    ensure_format(ledger_dir, started)
    if any(s["snapshot_id"] >= snapshot_id for s in read_csv(ledger_dir / "snapshots.csv")):
        raise ValueError(f"snapshot id {snapshot_id} would not be newer than the existing snapshots; wait a second")

    sources: List[Dict[str, str]] = []

    def get(url: str, ticker: str, cik: str, kind: str) -> Tuple[bytes, str]:
        content, status, headers = fetch(url)
        sha = store_blob(evidence_dir, content)
        sources.append({"snapshot_id": snapshot_id, "ticker": ticker, "cik": cik, "kind": kind, "url": url,
                        "retrieved_utc": now().strftime("%Y-%m-%dT%H:%M:%SZ"), "http_status": str(status),
                        "content_bytes": str(len(content)), "sha256": sha, "etag": headers.get("ETag", ""),
                        "last_modified": headers.get("Last-Modified", ""), "server_date": headers.get("Date", "")})
        return content, sha

    ticker_content, _ = get(sec_client.TICKERS_URL, "", "", "tickers")
    cik_by_ticker = {str(e["ticker"]).upper(): int(e["cik_str"]) for e in json.loads(ticker_content).values()}

    all_events = load_events(ledger_dir)
    pending_versions: Dict[Path, Tuple[TableSpec, List[Dict[str, str]]]] = {}
    pending_events: List[Dict[str, str]] = []
    captures: List[Dict[str, str]] = []
    totals: Counter = Counter()

    for ticker in tickers:
        if ticker.upper() not in cik_by_ticker:
            raise ValueError(f"{ticker} is not in the SEC ticker list")
        cik = f"{cik_by_ticker[ticker.upper()]:010d}"

        main_bytes, main_sha = get(sec_client.SUBMISSIONS_URL.format(cik=cik), ticker, cik, "submissions")
        main = json.loads(main_bytes)
        pages, page_shas = [], []
        for page in main.get("filings", {}).get("files", []):
            page_bytes, page_sha = get(sec_client.SUBMISSIONS_FILE_URL.format(name=page["name"]), ticker, cik,
                                       "submissions_page")
            pages.append(json.loads(page_bytes))
            page_shas.append(page_sha)
        facts_bytes, facts_sha = get(sec_client.COMPANYFACTS_URL.format(cik=cik), ticker, cik, "companyfacts")

        observed = {"facts": v0.extract_fact_rows(json.loads(facts_bytes)),
                    "filings": v0.extract_submission_rows(main, pages)}
        capture = {"snapshot_id": snapshot_id, "ticker": ticker, "cik": cik, "companyfacts_sha256": facts_sha,
                   "submissions_sha256": main_sha, "submission_pages_sha256": ";".join(page_shas)}
        for spec in TABLES:
            path = company_path(ledger_dir, spec, cik)
            versions = read_csv(path)
            new_versions, new_events, stats = plan_observation(spec, cik, versions,
                                                               all_events.get((cik, spec.name), []),
                                                               observed[spec.name], snapshot_id)
            if new_versions:
                pending_versions[path] = (spec, new_versions)
            pending_events.extend(new_events)
            for stat in ("observed", "added", "superseded", "removed", "restored", "payload_changed"):
                capture[f"{spec.name}_{stat}"] = str(stats[stat])
            totals.update({f"{spec.name}_{k}": v for k, v in stats.items()})
        captures.append(capture)

    # Append in an order that makes a crash detectable: the snapshot row is written LAST, so any partial
    # run leaves rows that point at an unknown snapshot, which verify_ledger reports.
    append_rows(ledger_dir / "sources.csv", SOURCE_COLUMNS, sources)
    for path, (spec, rows) in pending_versions.items():
        append_rows(path, spec.version_cols, rows)
    append_rows(ledger_dir / "events.csv", EVENT_COLUMNS, pending_events)
    append_rows(ledger_dir / "captures.csv", CAPTURE_COLUMNS, captures)
    snapshot_row = dict(prov.csv_fields(), snapshot_id=snapshot_id, started_utc=started.strftime("%Y-%m-%dT%H:%M:%SZ"),
                        finished_utc=now().strftime("%Y-%m-%dT%H:%M:%SZ"), code_dirty_legacy="", tool=TOOL_VERSION,
                        universe_id=universe_id, tickers=";".join(tickers), sources=str(len(sources)),
                        facts_added=str(totals["facts_added"]), facts_superseded=str(totals["facts_superseded"]),
                        facts_removed=str(totals["facts_removed"]), facts_restored=str(totals["facts_restored"]),
                        filings_added=str(totals["filings_added"]))
    append_rows(ledger_dir / "snapshots.csv", SNAPSHOT_COLUMNS, [snapshot_row])
    return {"snapshot_id": snapshot_id, "sources": len(sources), "captures": captures, "totals": totals,
            "events_written": len(pending_events),
            "versions_written": sum(len(r) for _, r in pending_versions.values())}


# ---------------------------------------------------------------------------
# Integrity check
# ---------------------------------------------------------------------------
def verify_ledger(ledger_dir: Path, evidence_dir: Path, deep: bool = False,
                  extractors: Optional[Tuple[Callable[..., Any], Callable[..., Any]]] = None) -> Dict[str, Any]:
    """Check the ledger is internally consistent; optionally cross-check it against the stored SEC evidence.

    Shallow checks: file format; version ids still match their content (catches edited rows); events and
    captures point at things that exist; counts in each capture equal what replaying the ledger gives.
    Deep check (needs the local evidence): for every capture, re-read the SEC files that were stored then and
    confirm the ledger's rebuilt state for that snapshot is EXACTLY what the SEC sent.

    `extractors` = (fact extractor, filing extractor) when the ledger was written under a different scope than M0's
    (the M2 ledger passes `ledger_scope`'s); the default is the M0 scope, so every M0 call behaves exactly as before.
    """
    problems: List[str] = []
    counts: Counter = Counter()

    format_path = ledger_dir / FORMAT_FILE
    if not format_path.exists():
        return {"counts": {}, "problems": [f"{FORMAT_FILE} is missing: not a v2 ledger"], "ok": False}
    if json.loads(format_path.read_text(encoding="utf-8")).get("format_version") != FORMAT_VERSION:
        problems.append("unsupported ledger format version")

    snapshots = read_csv(ledger_dir / "snapshots.csv")
    snapshot_ids = [s["snapshot_id"] for s in snapshots]
    if snapshot_ids != sorted(snapshot_ids) or len(set(snapshot_ids)) != len(snapshot_ids):
        problems.append("snapshots.csv: snapshot ids are not unique and in time order")
    snapshot_set = set(snapshot_ids)

    sources = read_csv(ledger_dir / "sources.csv")
    sources_by_snapshot_ticker: Dict[Tuple[str, str], Set[str]] = defaultdict(set)
    for source in sources:
        if source["snapshot_id"] not in snapshot_set:
            problems.append(f"sources.csv: unknown snapshot {source['snapshot_id']}")
        sources_by_snapshot_ticker[(source["snapshot_id"], source["ticker"])].add(source["sha256"])
        if not blob_path(evidence_dir, source["sha256"]).exists():
            counts["evidence_missing_locally"] += 1
            continue
        try:
            read_blob(evidence_dir, source["sha256"])
            counts["evidence_verified"] += 1
        except Exception as exc:
            counts["evidence_corrupted"] += 1
            problems.append(f"{source['kind']} {source['ticker']}: {exc}")

    captures = read_csv(ledger_dir / "captures.csv")
    captures_by_cik: Dict[str, List[Dict[str, str]]] = defaultdict(list)
    for capture in captures:
        if capture["snapshot_id"] not in snapshot_set:
            problems.append(f"captures.csv: unknown snapshot {capture['snapshot_id']}")
        captures_by_cik[capture["cik"]].append(capture)
        listed = {capture["companyfacts_sha256"], capture["submissions_sha256"]} | \
                 {s for s in capture["submission_pages_sha256"].split(";") if s}
        if not listed <= sources_by_snapshot_ticker.get((capture["snapshot_id"], capture["ticker"]), set()):
            problems.append(f"captures.csv: {capture['ticker']} {capture['snapshot_id']} names evidence not in sources.csv")
    counts["captures"] = len(captures)

    events_by = load_events(ledger_dir)
    for cik, cik_captures in captures_by_cik.items():
        capture_ids = {c["snapshot_id"] for c in cik_captures}
        for spec in TABLES:
            versions = read_csv(company_path(ledger_dir, spec, cik))
            events = events_by.get((cik, spec.name), [])
            ids: Set[str] = set()
            for row in versions:
                counts[f"{spec.name}_versions"] += 1
                if row["version_id"] != version_id(spec, key_of(spec, row)):
                    problems.append(f"{spec.name} CIK{cik}: version {row['version_id']} does not match its content (row edited?)")
                if row["version_id"] in ids:
                    problems.append(f"{spec.name} CIK{cik}: duplicate version {row['version_id']}")
                ids.add(row["version_id"])
                if row["first_seen_snapshot"] not in capture_ids:
                    problems.append(f"{spec.name} CIK{cik}: first seen in a snapshot with no capture ({row['first_seen_snapshot']})")
            ended: Set[str] = set()
            for event in events:
                counts[f"{spec.name}_events"] += 1
                if event["event"] not in VALID_EVENTS:
                    problems.append(f"{spec.name} CIK{cik}: unknown event {event['event']!r}")
                if event["version_id"] not in ids:
                    problems.append(f"{spec.name} CIK{cik}: event for unknown version {event['version_id']}")
                if event["snapshot_id"] not in capture_ids:
                    problems.append(f"{spec.name} CIK{cik}: event in a snapshot with no capture ({event['snapshot_id']})")
                if event["event"] in ENDING_EVENTS:
                    if event["version_id"] in ended:
                        problems.append(f"{spec.name} CIK{cik}: version {event['version_id']} ended twice without a restore")
                    ended.add(event["version_id"])
                elif event["event"] == "restored":
                    if event["version_id"] not in ended:
                        problems.append(f"{spec.name} CIK{cik}: restore of a version that had not ended")
                    ended.discard(event["version_id"])
                if event["superseded_by"] and event["superseded_by"] not in ids:
                    problems.append(f"{spec.name} CIK{cik}: superseded_by names an unknown version")
            for capture in sorted(cik_captures, key=lambda c: c["snapshot_id"]):
                states = replay(spec, versions, events, upto=capture["snapshot_id"])
                active = sum(1 for s in states.values() if s.status == "active")
                if str(active) != capture[f"{spec.name}_observed"]:
                    problems.append(f"{spec.name} {capture['ticker']} {capture['snapshot_id']}: capture says "
                                    f"{capture[f'{spec.name}_observed']} observed, ledger replay gives {active}")

    if deep:
        deep_counts, deep_problems = deep_check(ledger_dir, evidence_dir, captures, extractors)
        counts.update(deep_counts)
        problems.extend(deep_problems)

    return {"counts": dict(counts), "problems": problems[:50], "ok": not problems}


def deep_check(ledger_dir: Path, evidence_dir: Path, captures: List[Dict[str, str]],
               extractors: Optional[Tuple[Callable[..., Any], Callable[..., Any]]] = None) -> Tuple[Counter, List[str]]:
    """For each capture whose evidence is stored locally, rebuild the ledger's state for that snapshot and
    compare it, version by version, with what the stored SEC files contain."""
    counts: Counter = Counter()
    problems: List[str] = []
    for capture in captures:
        try:
            facts_json = json.loads(read_blob(evidence_dir, capture["companyfacts_sha256"]))
            main = json.loads(read_blob(evidence_dir, capture["submissions_sha256"]))
            pages = [json.loads(read_blob(evidence_dir, s)) for s in capture["submission_pages_sha256"].split(";") if s]
        except FileNotFoundError:
            counts["deep_skipped_no_evidence"] += 1
            continue
        except Exception as exc:
            problems.append(f"deep check {capture['ticker']} {capture['snapshot_id']}: evidence unreadable ({exc})")
            continue
        extract_facts, extract_filings = extractors or (v0.extract_fact_rows, v0.extract_submission_rows)
        for spec, rows in ((FACTS, extract_facts(facts_json)), (FILINGS, extract_filings(main, pages))):
            expected = {key_of(spec, r) for r in rows}
            rebuilt = keys_active_at(ledger_dir, spec, capture["cik"], capture["snapshot_id"])
            if expected == rebuilt:
                counts["deep_matches"] += 1
            else:
                problems.append(f"deep check {capture['ticker']} {capture['snapshot_id']} {spec.name}: ledger state differs "
                                f"from the stored SEC data ({len(expected - rebuilt)} missing, {len(rebuilt - expected)} extra)")
    return counts, problems
