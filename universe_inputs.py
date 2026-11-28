"""Collecting the SEC data for the universe builder: resumable, evidence-preserving, honest about failures.

KEY IDEAS
---------
* EVERY download is stored (compressed, named by its SHA-256) and recorded in an append-only MANIFEST (inputs.csv).
  Rejected candidates' evidence is kept too, because a fingerprint alone cannot reproduce a decision.
* Each request ends in exactly one of four outcomes:
      OK         complete, valid content: stored as evidence
      NOT_FOUND  the SEC answered 404: a real, definitive answer (e.g. "no such filing")
      FAILED     network trouble, a server error, or content that is incomplete/invalid: NOT evidence, will be retried
      BLOCKED    the SEC answered 403: the run STOPS (never hammer a server that has refused us)
* Safe RESUMPTION: URLs already stored (OK) or definitively absent (NOT_FOUND) are never requested again. FAILED ones are retried.
* OFFLINE mode never touches the network. It reads only stored evidence, which is how a universe version is reproduced
  from FROZEN INPUTS even if the live SEC data has changed since.
"""

import csv
import json
import os
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import ledger
import sec_client

FetchFn = Callable[[str], Tuple[bytes, int, Dict[str, str]]]

MANIFEST_COLUMNS = ["seq", "kind", "key", "url", "outcome", "http_status", "bytes", "sha256", "retrieved_utc", "error",
                    "config_sha256"]
OK, NOT_FOUND, FAILED, BLOCKED, MISSING = "OK", "NOT_FOUND", "FAILED", "BLOCKED", "MISSING"

TICKERS_EXCHANGE_URL = "https://www.sec.gov/files/company_tickers_exchange.json"
FRAME_URL = "https://data.sec.gov/api/xbrl/frames/dei/EntityPublicFloat/USD/{period}.json"
FILING_INDEX_URL = "https://www.sec.gov/Archives/edgar/data/{cik}/{accn_nodash}/index.json"
FILING_DOC_URL = "https://www.sec.gov/Archives/edgar/data/{cik}/{accn_nodash}/{name}"


class CollectionBlocked(Exception):
    """The SEC refused a request (HTTP 403). Stop; the run can be resumed later."""


# ---------------------------------------------------------------------------------------------------------------
# Validators: reject truncated or wrong content so it can never become "evidence"
# ---------------------------------------------------------------------------------------------------------------
def valid_json(content: bytes) -> bool:
    try:
        json.loads(content)
        return True
    except ValueError:
        return False


def valid_html(content: bytes) -> bool:
    tail = content[-4000:].lower()
    return len(content) > 1000 and (b"</html>" in tail or b"</document>" in tail or b"</xbrl>" in tail)


# ---------------------------------------------------------------------------------------------------------------
# The manifest: an append-only record of every request and its outcome
# ---------------------------------------------------------------------------------------------------------------
class Manifest:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.rows: List[Dict[str, str]] = []
        self._latest: Dict[str, Dict[str, str]] = {}
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        raw = self.path.read_bytes()
        if raw and not raw.endswith(b"\n"):  # a crash left a half-written last line: drop only that line
            raw = raw[: raw.rfind(b"\n") + 1]
            self.path.write_bytes(raw)
        with open(self.path, newline="", encoding="utf-8") as handle:
            for row in csv.DictReader(handle):
                self.rows.append(row)
                self._latest[row["url"]] = row

    def latest(self, url: str) -> Optional[Dict[str, str]]:
        return self._latest.get(url)

    def append(self, row: Dict[str, Any]) -> None:
        row = {c: str(row.get(c, "")) for c in MANIFEST_COLUMNS}
        row["seq"] = str(len(self.rows) + 1)
        new_file = not self.path.exists() or self.path.stat().st_size == 0
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "a", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=MANIFEST_COLUMNS, lineterminator="\n")
            if new_file:
                writer.writeheader()
            writer.writerow(row)
            handle.flush()
        self.rows.append(row)
        self._latest[row["url"]] = row

    def config_hashes(self) -> set:
        """Which configuration(s) the stored inputs were collected under. More than one means the inputs are not usable."""
        return {r["config_sha256"] for r in self.rows}

    def fingerprint(self) -> str:
        """Fingerprint of WHAT data was used (url + content hash), ignoring timestamps and failed attempts."""
        used = sorted({f"{r['url']}|{r['sha256']}|{r['outcome']}" for r in self._latest.values() if r["outcome"] in (OK, NOT_FOUND)})
        return ledger.sha256_hex("\n".join(used).encode("utf-8"))

    def counts(self) -> Dict[str, int]:
        out: Dict[str, int] = {}
        for row in self._latest.values():
            out[row["outcome"]] = out.get(row["outcome"], 0) + 1
        return out


@dataclass
class Fetched:
    outcome: str
    content: Optional[bytes] = None
    error: str = ""


class Collector:
    def __init__(self, manifest: Manifest, evidence_dir: Path, config_sha: str, fetch: Optional[FetchFn] = None,
                 offline: bool = False, now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self.manifest, self.evidence_dir, self.config_sha = manifest, Path(evidence_dir), config_sha
        self.fetch, self.offline, self.now = fetch, offline, now
        self.requests_made = 0

    def get(self, kind: str, key: str, url: str, validator: Optional[Callable[[bytes], bool]] = None) -> Fetched:
        prior = self.manifest.latest(url)
        if prior and prior["outcome"] == OK:
            try:
                return Fetched(OK, ledger.read_blob(self.evidence_dir, prior["sha256"]))
            except (FileNotFoundError, ValueError) as exc:  # evidence missing or altered: never silently trusted
                return Fetched(MISSING, None, f"stored evidence unusable: {exc}")
        if prior and prior["outcome"] == NOT_FOUND:
            return Fetched(NOT_FOUND)
        if self.offline or self.fetch is None:
            return Fetched(MISSING, None, "not in stored evidence and network access is disabled")
        return self._download(kind, key, url, validator)

    def _record(self, kind: str, key: str, url: str, outcome: str, status: Any = "", size: Any = "", sha: str = "",
                error: str = "") -> None:
        self.manifest.append({"kind": kind, "key": key, "url": url, "outcome": outcome, "http_status": status, "bytes": size,
                              "sha256": sha, "retrieved_utc": self.now().strftime("%Y-%m-%dT%H:%M:%SZ"), "error": error[:200],
                              "config_sha256": self.config_sha})

    def _download(self, kind: str, key: str, url: str, validator) -> Fetched:
        self.requests_made += 1
        try:
            content, status, _ = self.fetch(url)
        except sec_client.SecNotFound:
            self._record(kind, key, url, NOT_FOUND, 404)
            return Fetched(NOT_FOUND)
        except sec_client.SecBlocked as exc:
            self._record(kind, key, url, BLOCKED, 403, error=str(exc))
            raise CollectionBlocked(str(exc)) from exc
        except sec_client.SecError as exc:
            self._record(kind, key, url, FAILED, error=str(exc))
            return Fetched(FAILED, None, str(exc))
        if validator and not validator(content):
            self._record(kind, key, url, FAILED, status, len(content), error="incomplete or invalid content")
            return Fetched(FAILED, None, "incomplete or invalid content")
        sha = ledger.store_blob(self.evidence_dir, content)
        self._record(kind, key, url, OK, status, len(content), sha)
        return Fetched(OK, content)

    def json(self, kind: str, key: str, url: str) -> Tuple[str, Any]:
        result = self.get(kind, key, url, valid_json)
        return result.outcome, (json.loads(result.content) if result.content is not None else None)


# ---------------------------------------------------------------------------------------------------------------
# Which calendar-quarter "frames" to read for the public float
# ---------------------------------------------------------------------------------------------------------------
def frame_periods(as_of: date, lookback_quarters: int) -> List[str]:
    """Calendar-quarter instant frames, oldest first, ending with the last quarter completed before `as_of`."""
    year, quarter = as_of.year, (as_of.month - 1) // 3 + 1
    quarter -= 1  # the most recent COMPLETED quarter
    if quarter == 0:
        year, quarter = year - 1, 4
    periods = []
    for _ in range(lookback_quarters):
        periods.append(f"CY{year}Q{quarter}I")
        quarter -= 1
        if quarter == 0:
            year, quarter = year - 1, 4
    return list(reversed(periods))


def verify_manifest(manifest: Manifest, evidence_dir: Path, strict: bool = False) -> Dict[str, Any]:
    """Check every stored download against its recorded fingerprint (use a backup folder as evidence_dir to test a backup)."""
    verified = missing = corrupted = 0
    problems: List[str] = []
    for url, row in sorted(manifest._latest.items()):
        if row["outcome"] != OK:
            continue
        try:
            ledger.read_blob(evidence_dir, row["sha256"])
            verified += 1
        except FileNotFoundError:
            missing += 1
        except Exception as exc:
            corrupted += 1
            problems.append(f"{row['kind']} {row['key']}: {exc}")
    if strict and missing:
        problems.append(f"{missing} evidence files listed in the manifest are missing from {evidence_dir}")
    return {"verified": verified, "missing": missing, "corrupted": corrupted, "problems": problems[:20], "ok": not problems and not corrupted}
