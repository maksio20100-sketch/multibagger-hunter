"""The cloud pipeline's two LEDGER MODES (M3 cutover): everything that differs between running the frozen M2 ledger and the M3 ledger, in one place.

M2  the verified M2 publication. Branch `data/m2-ledger-engineering-v1`, status branch `status/m2-pipeline`, M2 scope, annual dataset only.
M3  the M3 ledger (scope `m3-scope-1`: the M2 concepts plus the 18 quarterly ones), annual AND quarterly datasets. Its OWN data branch `data/m3-ledger-engineering-v2` and its OWN
    status branch `status/m3-pipeline`.

The two modes never share a branch, a lease, a checkpoint or a verified pointer: choosing a mode chooses the branches, so a run of one mode cannot write to the other's.
That is the whole rollback story: the M2 branch is never touched by an M3 run, so going back is just choosing `m2` again (docs/M3_CUTOVER.md). A scope guard (`scope_problems`)
also refuses to run a mode against a branch whose latest checkpoint was written under a different scope.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

import ledger_scope
import m3_metrics

ROOT = Path(__file__).resolve().parent
LEDGER_VARIABLE = "PIPELINE_LEDGER"         # the repository variable that picks the ledger for scheduled runs (absent = m2)


@dataclass(frozen=True)
class Layout:
    """Folder names (under `data/`) of the published, human-readable verified dataset on a data branch."""
    ledger: str = "ledger_engineering_v1"
    annual: str = "annual_engineering_v1"
    quarterly: str = "quarterly_engineering_v1"


@dataclass(frozen=True)
class Mode:
    name: str
    scope: ledger_scope.Scope
    data_branch: str
    status_branch: str
    layout: Layout
    freshness_policy: Path
    quarterly_policy: Optional[Path]            # None: no quarterly dataset in this mode
    seed_state_from_checkpoint: bool            # bootstrap: carry the pipeline state (company states, run history, statement checks) of the branch's latest checkpoint forward
    verify_datasets: bool                       # the independent checkers must pass before LATEST_VERIFIED advances (off for M2: its verified publication runs exactly as it did)

    @property
    def quarterly(self) -> bool:
        return self.quarterly_policy is not None


M2 = Mode("m2", ledger_scope.M2, "data/m2-ledger-engineering-v1", "status/m2-pipeline", Layout(), ROOT / "config" / "freshness_policy.json", None, False, False)
M3 = Mode("m3", m3_metrics.M3, "data/m3-ledger-engineering-v2", "status/m3-pipeline", Layout(ledger="ledger_engineering_v2"), ROOT / "config" / "freshness_policy.json",
          ROOT / "config" / "quarterly_freshness_policy.json", True, True)
MODES = {m.name: m for m in (M2, M3)}


def get(name: str) -> Mode:
    try:
        return MODES[(name or "m2").strip().lower()]
    except KeyError:
        raise ValueError(f"unknown ledger mode {name!r}: choose one of {sorted(MODES)}")


def scope_problems(mode: Mode, tree_scope: Optional[dict]) -> List[str]:
    """Is the ledger a branch's latest checkpoint holds the one this mode is meant to run? `tree_scope` is that ledger's LEDGER_SCOPE.json (None when it has none)."""
    if tree_scope is None:
        return [f"the latest checkpoint on the {mode.data_branch} branch holds a ledger with no scope file; refusing to run mode {mode.name}"]
    have = tree_scope.get("scope_sha256")
    if have != mode.scope.sha256():
        return [f"scope mismatch: mode {mode.name} runs scope {mode.scope.scope_id} ({mode.scope.sha256()[:12]}) but the latest checkpoint on {mode.data_branch} was written under "
                f"{tree_scope.get('scope_id', '?')} ({str(have)[:12]}); refusing to run (use the matching --ledger, or bootstrap a new branch)"]
    return []


PROTECTED_BRANCHES = ("main", "master", "HEAD")


def _bare(branch: str) -> str:
    return (branch or "").strip().removeprefix("refs/heads/")


def branch_problems(mode: Mode, data_branch: Optional[str] = None, status_branch: Optional[str] = None) -> List[str]:
    """CROSS-LEDGER WRITE GUARD. A run, bootstrap or watchdog of `mode` may never be pointed at a branch that belongs to another ledger mode, nor use a data branch as a
    status branch or the other way round, whatever command-line overrides say (--data-branch / --status-branch / --force-new-checkpoint cannot lift this). The scope
    guard alone is not enough: a cut-over bootstrap deliberately accepts a checkpoint of another scope, so without this check an M3 bootstrap aimed at the M2 data
    branch would append an M3 checkpoint to it."""
    problems: List[str] = []
    data, status = _bare(data_branch or ""), _bare(status_branch or "")
    for name in (data, status):
        if name in PROTECTED_BRANCHES:
            problems.append(f"{name} is a source branch, never a pipeline data or status branch")
    data_names = {m.data_branch: m.name for m in MODES.values()}
    status_names = {m.status_branch: m.name for m in MODES.values()}
    if data:
        if data in data_names and data_names[data] != mode.name:
            problems.append(f"the data branch {data} belongs to ledger mode {data_names[data]}; mode {mode.name} may not use it")
        if data in status_names:
            problems.append(f"{data} is a status branch (of mode {status_names[data]}), not a data branch")
    if status:
        if status in status_names and status_names[status] != mode.name:
            problems.append(f"the status branch {status} belongs to ledger mode {status_names[status]}; mode {mode.name} may not use it")
        if status in data_names:
            problems.append(f"{status} is a data branch (of mode {data_names[status]}), not a status branch")
    if data and status and data == status:
        problems.append("the data branch and the status branch must differ")
    return problems
