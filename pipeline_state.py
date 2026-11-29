"""Per-company freshness and failure tracking, run records, and the documented QUARANTINE policy (M2.2).

This state is deliberately SEPARATE from the ledger: a poll that finds nothing, or fails, must never touch ledger files. It lives in its own folder
(the future status branch) and is published inside every checkpoint, so a lost runner restores it too.

STATES of a company (what the pipeline knows about the freshness of ITS data)
  FRESH          polled successfully recently and nothing is outstanding
  PENDING_FACTS  a new periodic filing is in the filing list but its facts are not yet in the SEC company-facts data (rechecked on a schedule)
  FACTS_MISSING  the schedule is exhausted and an XBRL filing's facts are still absent
  FAILED         the last poll or capture failed (consecutive failures are counted)
  STALE          (computed) the last successful poll is older than `stale_after_intervals` expected run intervals
  QUARANTINED    (computed at the gate) a problem that a documented, unexpired quarantine policy explicitly accepts
The gate that advances LATEST_VERIFIED treats every state except FRESH as blocking unless an explicit policy quarantines it.
"""

import json
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import ledger
import ledger_journal as J
import ledger_v2

TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
FRESH, PENDING_FACTS, FACTS_MISSING, FAILED, STALE, QUARANTINED = "FRESH", "PENDING_FACTS", "FACTS_MISSING", "FAILED", "STALE", "QUARANTINED"
EVENT_COLUMNS = ["utc", "run_id", "cik", "event", "detail"]
RUN_COLUMNS = ["run_id", "started_utc", "finished_utc", "outcome", "polled", "captured", "polls_failed", "requests", "gate_passed", "gate_reasons",
               "code_commit", "environment_sha256", "lease_version"]


def fmt(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime(TIME_FORMAT)


def parse(text: str) -> datetime:
    return datetime.strptime(text, TIME_FORMAT).replace(tzinfo=timezone.utc)


@dataclass
class PipelineConfig:
    expected_interval_hours: int = 24      # how often a run is expected: every schedule below is in calendar days, so skipped runs just catch up
    stale_after_intervals: int = 3
    request_budget: int = 400
    time_cap_seconds: int = 2700
    checkpoint_every: int = 10             # publish a recovery point after this many captured companies
    pending_days: Tuple[int, ...] = (1, 2, 3, 7)
    settle_days: int = 7
    reconcile_days: int = 30
    reconcile_cap: int = 5
    lease_ttl_hours: int = 3
    min_interval: float = 0.2


@dataclass
class CompanyState:
    cik: str
    state: str = FRESH
    last_poll_attempt_utc: str = ""
    last_poll_ok_utc: str = ""
    last_filing_accepted_utc: str = ""
    last_capture_utc: str = ""
    last_reconciled_utc: str = ""
    settle_due_utc: str = ""
    consecutive_failures: int = 0
    last_error: str = ""
    pending: List[Dict[str, Any]] = field(default_factory=list)  # {accession, form, detected_utc, attempts, next_due_utc, xbrl}


class StateStore:
    def __init__(self, state_dir: Path):
        self.dir = Path(state_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / "company_state.json"
        self.companies: Dict[str, CompanyState] = {}
        if self.path.exists():
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            self.companies = {k: CompanyState(**v) for k, v in raw["companies"].items()}

    def get(self, cik10: str) -> CompanyState:
        return self.companies.setdefault(cik10, CompanyState(cik10))

    def save(self) -> None:
        payload = {"companies": {k: v.__dict__ for k, v in sorted(self.companies.items())}}
        J.durable_write_bytes(self.path, json.dumps(payload, indent=1, sort_keys=True).encode("utf-8"), "state")

    def event(self, now: datetime, run_id: str, cik10: str, event: str, detail: str = "") -> None:
        ledger_v2.append_rows(self.dir / "status_events.csv", EVENT_COLUMNS,
                              [{"utc": fmt(now), "run_id": run_id, "cik": cik10, "event": event, "detail": detail[:300]}])

    def record_run(self, row: Dict[str, Any]) -> None:
        ledger_v2.append_rows(self.dir / "runs.csv", RUN_COLUMNS, [row])

    def write_status_csv(self, now: datetime, config: PipelineConfig) -> None:
        """A human-readable copy of the per-company freshness (derived: regenerated, never the record)."""
        rows = []
        for cik, s in sorted(self.companies.items()):
            rows.append({"cik": cik, "state": effective_state(s, now, config), "last_poll_ok_utc": s.last_poll_ok_utc,
                         "last_filing_accepted_utc": s.last_filing_accepted_utc, "last_capture_utc": s.last_capture_utc,
                         "last_reconciled_utc": s.last_reconciled_utc, "consecutive_failures": s.consecutive_failures,
                         "pending_filings": len(s.pending), "last_error": s.last_error})
        ledger.write_csv(self.dir / "company_status.csv", list(rows[0]) if rows else ["cik"], rows)


def effective_state(s: CompanyState, now: datetime, config: PipelineConfig) -> str:
    """The stored state, except that a company that has not been polled successfully for too long is STALE."""
    if s.state == FRESH:
        if not s.last_poll_ok_utc:
            return STALE
        if now - parse(s.last_poll_ok_utc) > timedelta(hours=config.expected_interval_hours * config.stale_after_intervals):
            return STALE
    return s.state


# ---------------------------------------------------------------------------------------------------------------
# The documented quarantine policy
# ---------------------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class QuarantinePolicy:
    policies: Tuple[Dict[str, Any], ...]

    @staticmethod
    def load(path: Path) -> "QuarantinePolicy":
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        for entry in raw["policies"]:
            for required in ("policy_id", "reason_codes", "rationale", "review_by"):
                if not entry.get(required):
                    raise ValueError(f"quarantine policy entry {entry.get('policy_id')} lacks '{required}': a quarantine must be explicitly documented")
        return QuarantinePolicy(tuple(raw["policies"]))

    @staticmethod
    def none() -> "QuarantinePolicy":
        return QuarantinePolicy(())

    def match(self, cik: int, reason_code: str, today: date) -> Optional[str]:
        """The id of an UNEXPIRED policy that explicitly accepts this reason for this company, else None."""
        for entry in self.policies:
            if entry.get("status") == "superseded":  # kept as documentation, accepts nothing
                continue
            if reason_code in entry["reason_codes"] and entry.get("cik") in (None, cik) and date.fromisoformat(entry["review_by"]) >= today:
                return entry["policy_id"]
        return None


def quarantine_code(s: Optional[CompanyState], state: str) -> str:
    """The reason code a quarantine policy is matched against. A company whose only missing facts belong to AMENDMENTS (10-K/A, 10-Q/A) is
    FACTS_MISSING_AMENDMENT: the SEC facts data may list nothing new for an amendment that restates no number, which a policy can document."""
    if s and state == FACTS_MISSING:
        exhausted = [p for p in s.pending if p.get("exhausted")]
        if exhausted and all(p["form"].endswith("/A") for p in exhausted):
            return "FACTS_MISSING_AMENDMENT"
    return state


def blocking_problems(store: StateStore, ciks: List[int], policy: QuarantinePolicy, now: datetime, config: PipelineConfig) -> List[Dict[str, str]]:
    """Every company whose freshness blocks LATEST_VERIFIED: a problem state with no documented quarantine."""
    problems = []
    for cik in ciks:
        cik10 = f"{cik:010d}"
        s = store.companies.get(cik10)
        state = effective_state(s, now, config) if s else STALE
        if state == FRESH:
            continue
        accepted_by = policy.match(cik, quarantine_code(s, state), now.date()) or policy.match(cik, state, now.date())
        if accepted_by is None:
            problems.append({"cik": cik10, "state": state, "detail": (s.last_error if s else "never polled") or state})
    return problems
