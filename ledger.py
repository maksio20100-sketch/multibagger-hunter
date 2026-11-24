"""Snapshot ledger: preserve the SOURCE EVIDENCE behind our numbers.

WHY THIS EXISTS
---------------
Our results come from the SEC's live API. We cannot assume the SEC will
always keep serving every historical observation exactly as it does today
(corrections, reformatting, removed facts...). To reproduce a result later we
keep two things:

1. EVIDENCE: the exact bytes the SEC sent us, stored as compressed files named
   by their SHA-256 fingerprint ("content addressing"). The same content is
   stored once. If a file is altered, its fingerprint no longer matches.
   These files can be large, so they stay OUT of git (see .gitignore).

2. LEDGER (small CSV files, safe to commit): an APPEND-ONLY history of every
   version of every SEC fact we use. Each row records the snapshot it was first
   seen in and last seen in. Rows are never deleted. If the SEC later changes a
   value, the old row is marked "superseded" and a new row is added; if a fact
   disappears, its row is marked "removed". So the ledger itself shows when the
   SEC changed its own history.

Nothing here knows about Streamlit, and the network is injected (`fetch`), so
everything can be tested offline.
"""

import csv
import gzip
import hashlib
import json
import os
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

import financials
import sec_client

FetchFn = Callable[[str], Tuple[bytes, int, Dict[str, str]]]  # url -> (content, status, headers)

TOOL_VERSION = "snapshot_ledger v0 (M0)"

FACT_COLUMNS = ["taxonomy", "concept", "unit", "start", "end", "val", "accn", "form", "filed",
                "fy", "fp", "frame", "first_seen_snapshot", "last_seen_snapshot", "status"]
FACT_KEY = ["taxonomy", "concept", "unit", "start", "end", "val", "accn", "form", "filed"]
FACT_SLOT = ["taxonomy", "concept", "unit", "start", "end", "accn", "form", "filed"]  # same slot, different val = modified
FACT_PAYLOAD = ["fy", "fp", "frame"]  # descriptive fields: keep the latest non-empty value

SUB_COLUMNS = ["accession_number", "form", "filing_date", "acceptance_datetime", "report_date",
               "primary_document", "is_xbrl", "first_seen_snapshot", "last_seen_snapshot", "status"]
SUB_KEY = ["accession_number", "form", "filing_date", "acceptance_datetime", "report_date"]
SUB_SLOT = ["accession_number"]
SUB_PAYLOAD = ["primary_document", "is_xbrl"]

SOURCE_COLUMNS = ["snapshot_id", "ticker", "cik", "kind", "url", "retrieved_utc", "http_status",
                  "content_bytes", "sha256", "etag", "last_modified", "server_date"]
SNAPSHOT_COLUMNS = ["snapshot_id", "started_utc", "finished_utc", "code_commit", "code_dirty", "tool",
                    "universe_id", "tickers", "sources", "facts_added", "facts_superseded",
                    "facts_removed", "submissions_added"]

VALID_STATUS = {"active", "superseded", "removed"}


# ---------------------------------------------------------------------------
# Small helpers: hashing, deterministic compression, CSV with atomic writes
# ---------------------------------------------------------------------------
def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def compress(data: bytes) -> bytes:
    """gzip with a fixed timestamp so the same input always gives the same bytes."""
    return gzip.compress(data, compresslevel=9, mtime=0)


def read_csv(path: Path) -> List[Dict[str, str]]:
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def write_csv(path: Path, columns: List[str], rows: Iterable[Dict[str, Any]]) -> None:
    """Write via a temporary file, then rename: a crash never leaves a half-written ledger."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({c: row.get(c, "") for c in columns})
    os.replace(tmp, path)


# ---------------------------------------------------------------------------
# Evidence store (content-addressed, local, not committed to git)
# ---------------------------------------------------------------------------
def blob_path(evidence_dir: Path, sha: str) -> Path:
    return evidence_dir / "blobs" / f"{sha}.gz"


def store_blob(evidence_dir: Path, content: bytes) -> str:
    """Save `content` once, under its SHA-256. Returns the fingerprint."""
    sha = sha256_hex(content)
    path = blob_path(evidence_dir, sha)
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(compress(content))
        os.replace(tmp, path)
    return sha


def read_blob(evidence_dir: Path, sha: str) -> bytes:
    """Load evidence and check its fingerprint. Raises ValueError if it was altered."""
    content = gzip.decompress(blob_path(evidence_dir, sha).read_bytes())
    if sha256_hex(content) != sha:
        raise ValueError(f"evidence {sha[:12]}... does not match its fingerprint (altered or corrupted)")
    return content


# ---------------------------------------------------------------------------
# Turning SEC JSON into ledger rows
# ---------------------------------------------------------------------------
def ledger_concepts() -> Dict[str, List[str]]:
    """Which SEC concept names the ledger records, per taxonomy.

    M0: the concepts our extraction uses today + two cover-page fields (public float
    and shares outstanding). Later milestones will add more; because the raw evidence
    is kept, older snapshots can be re-read for the new concepts.
    """
    us_gaap = sorted({c for spec in financials.METRICS.values() for c in spec.concepts})
    return {"us-gaap": us_gaap, "dei": ["EntityPublicFloat", "EntityCommonStockSharesOutstanding"]}


def extract_fact_rows(companyfacts: Dict[str, Any]) -> List[Dict[str, str]]:
    """Every version of every fact for the ledger's concepts, as flat string rows."""
    rows: Dict[Tuple[str, ...], Dict[str, str]] = {}
    for taxonomy, concepts in ledger_concepts().items():
        for concept in concepts:
            node = companyfacts.get("facts", {}).get(taxonomy, {}).get(concept)
            if not node:
                continue
            for unit, entries in node.get("units", {}).items():
                for entry in entries:
                    row = {
                        "taxonomy": taxonomy, "concept": concept, "unit": unit,
                        "start": entry.get("start") or "", "end": entry.get("end") or "",
                        "val": str(entry.get("val")), "accn": entry.get("accn") or "",
                        "form": entry.get("form") or "", "filed": entry.get("filed") or "",
                        "fy": "" if entry.get("fy") is None else str(entry["fy"]),
                        "fp": entry.get("fp") or "", "frame": entry.get("frame") or "",
                    }
                    key = tuple(row[c] for c in FACT_KEY)
                    if key in rows:
                        for column in FACT_PAYLOAD:  # duplicates: keep the most informative copy
                            rows[key][column] = rows[key][column] or row[column]
                    else:
                        rows[key] = row
    return list(rows.values())


def extract_submission_rows(main: Dict[str, Any], pages: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    """Annual/quarterly report filings (10-K / 10-Q families) with their SEC acceptance timestamps.

    `main` is the company's submissions file; `pages` are the older-history files it points to.
    The acceptance timestamp is the moment the SEC accepted the filing, i.e. when the
    information became public: the right "known at" time for point-in-time analysis.
    """
    rows: Dict[Tuple[str, ...], Dict[str, str]] = {}
    blocks = [main.get("filings", {}).get("recent", {})] + list(pages)
    for block in blocks:
        forms = block.get("form", [])
        for i, form in enumerate(forms):
            if not (form.startswith("10-K") or form.startswith("10-Q")):
                continue

            def col(name: str) -> str:
                values = block.get(name, [])
                value = values[i] if i < len(values) else ""
                return "" if value is None else str(value)

            row = {"accession_number": col("accessionNumber"), "form": form, "filing_date": col("filingDate"),
                   "acceptance_datetime": col("acceptanceDateTime"), "report_date": col("reportDate"),
                   "primary_document": col("primaryDocument"), "is_xbrl": col("isXBRL")}
            rows[tuple(row[c] for c in SUB_KEY)] = row
    return list(rows.values())


# ---------------------------------------------------------------------------
# The append-only merge: the heart of the ledger
# ---------------------------------------------------------------------------
def merge_rows(existing: List[Dict[str, str]], new: List[Dict[str, str]], key_cols: List[str],
               slot_cols: List[str], payload_cols: List[str], snapshot_id: str
               ) -> Tuple[List[Dict[str, str]], Counter]:
    """Combine the ledger so far with a fresh snapshot. NEVER deletes a row.

    - row seen again            -> last_seen_snapshot updated ("unchanged")
    - brand-new row             -> appended, first_seen = last_seen = this snapshot ("added")
    - row missing now, and a row for the same slot with a different value exists
                                -> marked "superseded" (the SEC changed a past value)
    - row missing now, nothing replaced it
                                -> marked "removed" (the SEC dropped a past observation)
    - a removed/superseded row that comes back -> "active" again ("reappeared")
    """
    stats: Counter = Counter()
    key = lambda r: tuple(r[c] for c in key_cols)  # noqa: E731
    slot = lambda r: tuple(r[c] for c in slot_cols)  # noqa: E731

    merged = {key(r): dict(r) for r in existing}
    fresh: Dict[Tuple[str, ...], Dict[str, str]] = {}
    for row in new:
        fresh.setdefault(key(row), row)

    for k, row in fresh.items():
        if k in merged:
            current = merged[k]
            stats["reappeared" if current["status"] != "active" else "unchanged"] += 1
            current["status"], current["last_seen_snapshot"] = "active", snapshot_id
            for column in payload_cols:
                if row.get(column):
                    current[column] = row[column]
        else:
            merged[k] = dict(row, first_seen_snapshot=snapshot_id, last_seen_snapshot=snapshot_id, status="active")
            stats["added"] += 1

    fresh_slots = {slot(r) for r in fresh.values()}
    for k, row in merged.items():
        if k in fresh or row["status"] != "active":
            continue
        if slot(row) in fresh_slots:
            row["status"] = "superseded"
            stats["superseded"] += 1
        else:
            row["status"] = "removed"
            stats["removed"] += 1

    return sorted(merged.values(), key=key), stats


# ---------------------------------------------------------------------------
# One snapshot run
# ---------------------------------------------------------------------------
def _utc_stamp(moment: datetime) -> str:
    return moment.strftime("%Y%m%dT%H%M%SZ")


def run_snapshot(tickers: List[str], fetch: FetchFn, ledger_dir: Path, evidence_dir: Path, universe_id: str,
                 code_commit: str = "unknown", code_dirty: bool = False,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> Dict[str, Any]:
    """Download, store evidence, and update the ledger for `tickers`. Returns a summary."""
    started = now()
    snapshot_id = _utc_stamp(started)
    sources: List[Dict[str, str]] = []
    totals: Counter = Counter()

    def get(url: str, ticker: str, cik: str, kind: str) -> bytes:
        content, status, headers = fetch(url)
        sha = store_blob(evidence_dir, content)
        sources.append({"snapshot_id": snapshot_id, "ticker": ticker, "cik": cik, "kind": kind, "url": url,
                        "retrieved_utc": now().strftime("%Y-%m-%dT%H:%M:%SZ"), "http_status": str(status),
                        "content_bytes": str(len(content)), "sha256": sha, "etag": headers.get("ETag", ""),
                        "last_modified": headers.get("Last-Modified", ""), "server_date": headers.get("Date", "")})
        return content

    ticker_json = json.loads(get(sec_client.TICKERS_URL, "", "", "tickers"))
    cik_by_ticker = {str(e["ticker"]).upper(): int(e["cik_str"]) for e in ticker_json.values()}

    per_company: Dict[str, Counter] = {}
    for ticker in tickers:
        if ticker.upper() not in cik_by_ticker:
            raise ValueError(f"{ticker} is not in the SEC ticker list")
        cik = f"{cik_by_ticker[ticker.upper()]:010d}"

        main = json.loads(get(sec_client.SUBMISSIONS_URL.format(cik=cik), ticker, cik, "submissions"))
        pages = [json.loads(get(sec_client.SUBMISSIONS_FILE_URL.format(name=f["name"]), ticker, cik, "submissions_page"))
                 for f in main.get("filings", {}).get("files", [])]
        facts = json.loads(get(sec_client.COMPANYFACTS_URL.format(cik=cik), ticker, cik, "companyfacts"))

        fact_path = ledger_dir / "facts" / f"CIK{cik}.csv"
        merged_facts, fact_stats = merge_rows(read_csv(fact_path), extract_fact_rows(facts), FACT_KEY, FACT_SLOT,
                                              FACT_PAYLOAD, snapshot_id)
        write_csv(fact_path, FACT_COLUMNS, merged_facts)

        sub_path = ledger_dir / "submissions" / f"CIK{cik}.csv"
        merged_subs, sub_stats = merge_rows(read_csv(sub_path), extract_submission_rows(main, pages), SUB_KEY,
                                            SUB_SLOT, SUB_PAYLOAD, snapshot_id)
        write_csv(sub_path, SUB_COLUMNS, merged_subs)

        per_company[ticker] = Counter({f"facts_{k}": v for k, v in fact_stats.items()})
        per_company[ticker].update({f"subs_{k}": v for k, v in sub_stats.items()})
        totals.update({"facts_added": fact_stats["added"], "facts_superseded": fact_stats["superseded"],
                       "facts_removed": fact_stats["removed"], "submissions_added": sub_stats["added"]})

    write_csv(ledger_dir / "sources.csv", SOURCE_COLUMNS, read_csv(ledger_dir / "sources.csv") + sources)
    snapshot_row = {"snapshot_id": snapshot_id, "started_utc": started.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "finished_utc": now().strftime("%Y-%m-%dT%H:%M:%SZ"), "code_commit": code_commit,
                    "code_dirty": str(code_dirty).lower(), "tool": TOOL_VERSION, "universe_id": universe_id,
                    "tickers": ";".join(tickers), "sources": str(len(sources)),
                    "facts_added": str(totals["facts_added"]), "facts_superseded": str(totals["facts_superseded"]),
                    "facts_removed": str(totals["facts_removed"]), "submissions_added": str(totals["submissions_added"])}
    write_csv(ledger_dir / "snapshots.csv", SNAPSHOT_COLUMNS, read_csv(ledger_dir / "snapshots.csv") + [snapshot_row])
    return {"snapshot_id": snapshot_id, "sources": len(sources), "per_company": per_company, "totals": totals}


# ---------------------------------------------------------------------------
# Integrity check
# ---------------------------------------------------------------------------
def verify_ledger(ledger_dir: Path, evidence_dir: Path) -> Dict[str, Any]:
    """Check the ledger is internally consistent and the local evidence still matches its fingerprints."""
    problems: List[str] = []
    snapshots = read_csv(ledger_dir / "snapshots.csv")
    snapshot_ids = [s["snapshot_id"] for s in snapshots]
    if snapshot_ids != sorted(snapshot_ids) or len(set(snapshot_ids)) != len(snapshot_ids):
        problems.append("snapshots.csv: snapshot ids are not unique and in time order")

    counts = Counter()
    for source in read_csv(ledger_dir / "sources.csv"):
        if source["snapshot_id"] not in snapshot_ids:
            problems.append(f"sources.csv: unknown snapshot {source['snapshot_id']}")
        path = blob_path(evidence_dir, source["sha256"])
        if not path.exists():
            counts["evidence_missing_locally"] += 1
            continue
        try:
            read_blob(evidence_dir, source["sha256"])
            counts["evidence_verified"] += 1
        except Exception as exc:  # corrupted gzip or wrong fingerprint
            counts["evidence_corrupted"] += 1
            problems.append(f"{source['kind']} {source['ticker']}: {exc}")

    for folder in ("facts", "submissions"):
        for path in sorted((ledger_dir / folder).glob("CIK*.csv")):
            for row in read_csv(path):
                counts[f"{folder}_rows"] += 1
                if row["status"] not in VALID_STATUS:
                    problems.append(f"{path.name}: bad status {row['status']!r}")
                if row["first_seen_snapshot"] > row["last_seen_snapshot"]:
                    problems.append(f"{path.name}: first_seen after last_seen")
                for column in ("first_seen_snapshot", "last_seen_snapshot"):
                    if row[column] not in snapshot_ids:
                        problems.append(f"{path.name}: unknown snapshot {row[column]}")
    return {"counts": dict(counts), "problems": problems[:50], "ok": not problems}
