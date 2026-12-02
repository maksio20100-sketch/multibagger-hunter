"""The cloud run's dataset verifier (M3 cutover): before LATEST_VERIFIED may advance, the independent, standard-library-only checkers re-derive the built datasets from the
raw stored SEC documents and must find nothing wrong.

  annual     verification/m2_3_independent_annual_check.py   <ledger> <evidence> <annual dataset>
  quarterly  verification/m3_independent_quarterly_check.py  <ledger> <evidence> <quarterly dataset>     (only in a mode that builds the quarterly dataset)

Each checker runs as a separate `python -I` process that imports none of the project's code, so a bug shared with the dataset builders cannot hide here. A checker that
fails, crashes, times out, is missing or prints something unreadable is a PROBLEM (never silently a pass). The verifier returns (problems, notes); the engine turns problems into gate
reasons, so a dry run reports them and a publish run keeps the previous verified dataset.
"""

import json
import subprocess
import sys
from pathlib import Path
from typing import Callable, List, Tuple

CHECKER_TIMEOUT_SECONDS = 1500
ANNUAL_CHECKER = "m2_3_independent_annual_check.py"
QUARTERLY_CHECKER = "m3_independent_quarterly_check.py"


def run_checker(script: Path, ledger_dir: Path, evidence_dir: Path, dataset_dir: Path, timeout: int = CHECKER_TIMEOUT_SECONDS) -> Tuple[List[str], List[str]]:
    """Run one independent checker; (problems, notes)."""
    name = script.name
    if not script.exists():
        return [f"{name}: the checker script is missing"], []
    try:
        proc = subprocess.run([sys.executable, "-I", str(script), str(ledger_dir), str(evidence_dir), str(dataset_dir)], capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return [f"{name}: timed out after {timeout} s"], []
    try:
        report = json.loads(proc.stdout)
        problems, notes = [str(p) for p in report["problems"]], [str(n) for n in report["notes"]]
    except (ValueError, KeyError, TypeError):
        return [f"{name}: exit code {proc.returncode} and no readable report ({(proc.stderr or proc.stdout).strip()[-300:]})"], []
    if proc.returncode != 0 and not problems:
        problems = [f"{name}: exit code {proc.returncode} without a problem list"]
    if proc.returncode == 0 and problems:
        problems = problems + [f"{name}: reported problems but exited 0"]
    return [f"{name}: {p}" for p in problems], [f"{name}: {n}" for n in notes]


def make_verifier(repo_root: Path, quarterly: bool, timeout: int = CHECKER_TIMEOUT_SECONDS) -> Callable:
    """The `RunContext.dataset_verifier` hook: `(ctx, built dataset folder) -> (problems, notes)`."""
    folder = Path(repo_root) / "verification"

    def verify(ctx, dataset_dir: Path) -> Tuple[List[str], List[str]]:
        problems, notes = run_checker(folder / ANNUAL_CHECKER, ctx.ledger_dir, ctx.evidence_dir, Path(dataset_dir), timeout)
        if quarterly:
            q_problems, q_notes = run_checker(folder / QUARTERLY_CHECKER, ctx.ledger_dir, ctx.evidence_dir, Path(dataset_dir) / "quarterly", timeout)
            problems, notes = problems + q_problems, notes + q_notes
        if not problems:
            notes.append("independent checkers: no problems found" + (" (annual and quarterly)" if quarterly else " (annual)"))
        return problems, notes
    return verify
