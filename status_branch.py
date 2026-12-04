"""Heartbeats on a SEPARATE status branch (M2.4).

The data branch carries the data and its lease; it must stay quiet and linear. Liveness ("did the pipeline run recently, and did it succeed?") is
written to its own branch (`status/m2-pipeline`), so the data branch never changes just because a run happened, and a person (or the workflow's
own watchdog step) can see at a glance whether the automation is alive.

A heartbeat is best-effort: failing to write one NEVER fails or blocks a pipeline run (the warning is reported). Only a fixed list of fields is ever written
(ids, UTC times, counts, outcome, short reasons, the source commit); nothing from the environment can end up in it.
"""

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import git_target as GT
from git_target import GitClone, PushRejected

HEARTBEAT = "heartbeat.json"
HISTORY = "history.jsonl"
HISTORY_LIMIT = 500
ALLOWED = ("run_id", "event", "outcome", "polled", "captured", "polls_failed", "requests", "gate_passed", "gate_reasons", "code_commit", "mode", "ledger",
           "verified_version", "lease_version", "detail", "github_run_id", "github_run_attempt")
TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def _fmt(moment: datetime) -> str:
    return moment.strftime(TIME_FORMAT)


def clean(details: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for key in ALLOWED:
        if key in details:
            value = details[key]
            out[key] = value[:300] if isinstance(value, str) else (value if isinstance(value, (int, float, bool)) or value is None else str(value)[:300])
    return out


class StatusBranch(GitClone):
    def __init__(self, workdir: Path, remote: str, branch: str = "status/m2-pipeline", **kw: Any):
        kw.setdefault("create_branch", True)
        super().__init__(workdir, remote, branch, **kw)

    def read(self) -> Optional[Dict[str, Any]]:
        try:
            self.sync()
        except GT.TargetError:
            return None
        path = self.workdir / HEARTBEAT
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    @staticmethod
    def ledger_of(heartbeat: Optional[Dict[str, Any]]) -> Optional[str]:
        """The ledger a status branch belongs to: the one its heartbeats record (heartbeats from before the M3 cutover carry none and are M2's). None = empty branch."""
        if not heartbeat or "last_beat" not in heartbeat:
            return None
        return heartbeat["last_beat"].get("ledger") or "m2"

    def beat(self, now: datetime, details: Dict[str, Any], success: Optional[bool] = None) -> bool:
        """Record a heartbeat. `success=True` also moves `last_success_utc`. Returns False (and keeps a warning) if it could not be written.
        A status branch belongs to ONE ledger: a heartbeat of another ledger is refused (whatever branch name an override chose)."""
        entry = dict(clean(details), utc=_fmt(now))
        for attempt in range(3):
            try:
                self.sync()
                path = self.workdir / HEARTBEAT
                current = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
                owner = self.ledger_of(current)
                if owner is not None and owner != (entry.get("ledger") or "m2"):
                    self.warnings.append(f"heartbeat not written: {self.branch} belongs to ledger {owner}, not {entry.get('ledger') or 'm2'}")
                    return False
                current["last_beat"] = entry
                if success:
                    current["last_success"] = entry
                if details.get("event") == "STARTED":
                    current["last_start_utc"] = _fmt(now)
                path.write_text(json.dumps(current, indent=1, sort_keys=True) + "\n", encoding="utf-8")
                history = self.workdir / HISTORY
                lines = (history.read_text(encoding="utf-8").splitlines() if history.exists() else []) + [json.dumps(entry, sort_keys=True)]
                history.write_text("\n".join(lines[-HISTORY_LIMIT:]) + "\n", encoding="utf-8")
                self._push(f"heartbeat {entry.get('event', '')} {entry.get('run_id', '')}")
                return True
            except PushRejected:
                continue  # somebody else wrote a heartbeat in between: refetch and write again
            except GT.TargetError as exc:
                self.warnings.append(f"heartbeat not written: {exc}")
                return False
        self.warnings.append("heartbeat not written: the status branch kept moving")
        return False


def evaluate(heartbeat: Optional[Dict[str, Any]], now: datetime, max_age_hours: float, expected_ledger: Optional[str] = None) -> Tuple[bool, str]:
    """The watchdog's verdict: has there been a successful run recently, OF THE EXPECTED LEDGER? A heartbeat records its ledger mode ("ledger"); heartbeats written
    before the M3 cutover carry none and can only be M2 runs, so a missing field counts as m2."""
    if not heartbeat or "last_success" not in heartbeat:
        return False, "no successful run has ever been recorded"
    if expected_ledger:
        recorded = heartbeat["last_success"].get("ledger") or "m2"
        if recorded != expected_ledger:
            return False, f"the last successful run recorded here is a {recorded} run, but the watchdog expects ledger {expected_ledger}"
    last = datetime.strptime(heartbeat["last_success"]["utc"], TIME_FORMAT).replace(tzinfo=now.tzinfo)
    age = now - last
    if age > timedelta(hours=max_age_hours):
        return False, f"the last successful run was {age.total_seconds() / 3600:.1f} hours ago (limit {max_age_hours:g})"
    return True, f"the last successful run was {age.total_seconds() / 3600:.1f} hours ago"
