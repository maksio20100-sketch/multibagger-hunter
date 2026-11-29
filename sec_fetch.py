"""The ONE shared layer for fetching SEC data and keeping it as evidence (M2.1).

Before M2 there were two collection mechanisms with the same job: the M0 snapshot (`ledger_v2.run_snapshot`, which writes
`sources.csv`) and the M1 universe builder (`universe_inputs.Collector`, which writes an `inputs.csv` manifest). This module is the
consolidated layer. The M1 collector is now a thin subclass of it (same behaviour, same file format), and new M2 code uses it directly.
The evidence store itself is NOT new: every download is kept in the existing content-addressed store (`ledger.store_blob`).

RULES (all tested)
------------------
* Every request ends in exactly one outcome and is recorded in an append-only MANIFEST:
      OK         complete, valid content: stored as evidence
      NOT_FOUND  the SEC answered 404: a real, definitive answer
      FAILED     network trouble, a server error, or incomplete/invalid content: NOT evidence, retried on resumption
      BLOCKED    the SEC answered 403: the run STOPS and never retries or continues in that run.
                 (A 403 seen on a HEAD request to the company-facts address is an observed endpoint behaviour, not proof that GET
                 requests cannot be blocked: normal collection keeps the conservative stop-on-403 rule. Only GET is ever used.)
* Safe RESUMPTION: addresses already stored (OK) or definitively absent (NOT_FOUND) are never requested again; FAILED ones are retried.
* A per-run REQUEST BUDGET and a minimum spacing between requests keep a run polite and bounded. Hitting the budget stops the run
  cleanly; the next run resumes.
* OFFLINE mode never touches the network. It reads only stored, fingerprint-verified evidence.
* The SEC's own `Date` response header is recorded when the manifest has a `server_date` column, so a download's time is not only our clock.
"""

import csv
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import ledger
import sec_client
import json

FetchFn = Callable[[str], Tuple[bytes, int, Dict[str, str]]]

OK, NOT_FOUND, FAILED, BLOCKED, MISSING = "OK", "NOT_FOUND", "FAILED", "BLOCKED", "MISSING"

BASE_COLUMNS = ["seq", "kind", "key", "url", "outcome", "http_status", "bytes", "sha256", "retrieved_utc", "error"]


class CollectionBlocked(Exception):
    """The SEC refused a request (HTTP 403). Stop; the run can be resumed later."""


class BudgetExceeded(Exception):
    """The per-run request budget is used up. Stop cleanly; the run can be resumed later."""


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
    """Append-only CSV of requests. `columns` = BASE_COLUMNS plus the context column (and optionally `server_date`)."""

    def __init__(self, path: Path, columns: Sequence[str], context_column: str):
        self.path = Path(path)
        self.columns = list(columns)
        self.context_column = context_column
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
        row = {c: str(row.get(c, "")) for c in self.columns}
        row["seq"] = str(len(self.rows) + 1)
        new_file = not self.path.exists() or self.path.stat().st_size == 0
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "a", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=self.columns, lineterminator="\n")
            if new_file:
                writer.writeheader()
            writer.writerow(row)
            handle.flush()
        self.rows.append(row)
        self._latest[row["url"]] = row

    def context_values(self) -> set:
        """Which context(s) (M1: the configuration hash) the stored requests were made under."""
        return {r[self.context_column] for r in self.rows}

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
    """Fetch (or reuse) SEC downloads, keep them as evidence, record every outcome."""

    def __init__(self, manifest: Manifest, evidence_dir: Path, context: str, fetch: Optional[FetchFn] = None,
                 offline: bool = False, now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 min_interval: float = 0.0, request_budget: Optional[int] = None,
                 clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep):
        self.manifest, self.evidence_dir, self.context = manifest, Path(evidence_dir), context
        self.fetch, self.offline, self.now = fetch, offline, now
        self.min_interval, self.request_budget, self._clock, self._sleep = min_interval, request_budget, clock, sleep
        self.requests_made = 0
        self.blocked = False
        self._last_request: Optional[float] = None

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

    def get_fresh(self, kind: str, key: str, url: str, validator: Optional[Callable[[bytes], bool]] = None) -> Fetched:
        """Always ask the SEC again, even if this address was fetched before (polling a filing list, re-reading company facts).
        Same budget, spacing and stop-on-403 rules as `get`; every attempt is recorded in the manifest as a new row."""
        if self.offline or self.fetch is None:
            return Fetched(MISSING, None, "network access is disabled")
        return self._download(kind, key, url, validator)

    def _record(self, kind: str, key: str, url: str, outcome: str, status: Any = "", size: Any = "", sha: str = "",
                error: str = "", headers: Optional[Dict[str, str]] = None) -> None:
        row = {"kind": kind, "key": key, "url": url, "outcome": outcome, "http_status": status, "bytes": size, "sha256": sha,
               "retrieved_utc": self.now().strftime("%Y-%m-%dT%H:%M:%SZ"), "error": error[:200],
               self.manifest.context_column: self.context}
        if "server_date" in self.manifest.columns:
            row["server_date"] = (headers or {}).get("Date", "")
        self.manifest.append(row)

    def _wait_for_turn(self) -> None:
        if self.min_interval and self._last_request is not None:
            remaining = self.min_interval - (self._clock() - self._last_request)
            if remaining > 0:
                self._sleep(remaining)
        self._last_request = self._clock()

    def _download(self, kind: str, key: str, url: str, validator) -> Fetched:
        if self.blocked:  # one 403 ends the run: never keep asking a server that refused us
            raise CollectionBlocked("an earlier request in this run was refused (HTTP 403); not asking again in this run")
        if self.request_budget is not None and self.requests_made >= self.request_budget:
            raise BudgetExceeded(f"request budget of {self.request_budget} used up; resume in the next run")
        self._wait_for_turn()
        self.requests_made += 1
        try:
            content, status, headers = self.fetch(url)
        except sec_client.SecNotFound:
            self._record(kind, key, url, NOT_FOUND, 404)
            return Fetched(NOT_FOUND)
        except sec_client.SecBlocked as exc:
            self.blocked = True
            self._record(kind, key, url, BLOCKED, 403, error=str(exc))
            raise CollectionBlocked(str(exc)) from exc
        except sec_client.SecError as exc:
            self._record(kind, key, url, FAILED, error=str(exc))
            return Fetched(FAILED, None, str(exc))
        if validator and not validator(content):
            self._record(kind, key, url, FAILED, status, len(content), error="incomplete or invalid content", headers=headers)
            return Fetched(FAILED, None, "incomplete or invalid content")
        sha = ledger.store_blob(self.evidence_dir, content)
        self._record(kind, key, url, OK, status, len(content), sha, headers=headers)
        return Fetched(OK, content)

    def json(self, kind: str, key: str, url: str) -> Tuple[str, Any]:
        result = self.get(kind, key, url, valid_json)
        return result.outcome, (json.loads(result.content) if result.content is not None else None)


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
