"""Run the incremental pipeline (milestone M2.2).

    dry-run   a COMPLETE run against the real SEC that writes ONLY to a scratch folder: the ledger is a copy of the one on a git ref, the evidence folder
              is a copy, the publish target is a scratch folder. Nothing in the repository (ledger, evidence, state) is touched.
    run       a normal run with explicit folders (use a lease-holding scheduled workflow for production; local runs are for testing)

The gate also applies the M2.3 freshness policy (config/freshness_policy.json) using the statement checks file given by --statement-checks.

Needs SEC_USER_AGENT (environment or .streamlit/secrets.toml), exactly like the other scripts. One 403 stops the run.
"""

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import active_universe  # noqa: E402
import annual_dataset as AD  # noqa: E402
import pipeline_engine as PE  # noqa: E402
import pipeline_state as PS  # noqa: E402
import provenance  # noqa: E402
import publish_target as PT  # noqa: E402
import sec_client  # noqa: E402

POLICY = ROOT / "data" / "universe" / "quarantine_policy.json"
FRESHNESS = ROOT / "config" / "freshness_policy.json"


def build_context(args, ledger_dir, state_dir, evidence_dir, target_dir) -> PE.RunContext:
    universe = active_universe.load_active_universe(ROOT)
    return PE.RunContext(universe=universe, ledger_dir=ledger_dir, evidence_dir=evidence_dir, state_dir=state_dir,
                         config=PS.PipelineConfig(request_budget=args.budget), fetch=sec_client.fetch_bytes, now=lambda: datetime.now(timezone.utc),
                         run_id=f"run-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}", target=PT.LocalDirTarget(target_dir),
                         policy=PS.QuarantinePolicy.load(POLICY) if POLICY.exists() else PS.QuarantinePolicy.none(),
                         prov=provenance.git_provenance(ROOT), log=print,
                         quality_check=AD.make_quality_check(FRESHNESS, args.statement_checks or Path(state_dir) / "statement_checks.csv"))


def report(result: PE.RunResult, ctx: PE.RunContext) -> None:
    print(json.dumps({"outcome": result.outcome, "polled": result.polled, "captured": len(result.captured), "polls_failed": result.polls_failed,
                      "requests": result.requests, "gate_passed": result.gate_passed, "gate_reasons": result.gate_reasons, "detail": result.detail},
                     indent=1))
    states = {}
    for cik in ctx.universe.ciks:
        s = PS.effective_state(ctx.state.get(f"{cik:010d}"), ctx.now(), ctx.config)
        states[s] = states.get(s, 0) + 1
    print("company states:", states)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    d = sub.add_parser("dry-run")
    d.add_argument("--data-ref", default="data/m2-ledger-engineering-v1", help="git ref holding the ledger to copy")
    d.add_argument("--workdir", type=Path, default=None)
    d.add_argument("--budget", type=int, default=400)
    d.add_argument("--statement-checks", type=Path, default=None, help="statement_checks.csv (M2.3); without it, companies whose revenue needs a statement check block the gate")
    r = sub.add_parser("run")
    for name in ("ledger-dir", "state-dir", "evidence-dir", "target-dir"):
        r.add_argument(f"--{name}", type=Path, required=True)
    r.add_argument("--budget", type=int, default=400)
    r.add_argument("--statement-checks", type=Path, default=None)
    args = parser.parse_args()

    if args.command == "dry-run":
        work = args.workdir or Path(tempfile.mkdtemp(prefix="pipeline_dryrun_"))
        work.mkdir(parents=True, exist_ok=True)
        archive = subprocess.run(["git", "archive", args.data_ref, "data/ledger_engineering_v1"], cwd=ROOT, capture_output=True, check=True).stdout
        subprocess.run(["tar", "-x", "-C", str(work)], input=archive, check=True)
        shutil.move(str(work / "data" / "ledger_engineering_v1"), str(work / "ledger"))
        shutil.rmtree(work / "data")
        subprocess.run(["cp", "-cR", str(ROOT / "evidence"), str(work / "evidence")], check=False)  # copy-on-write clone on APFS
        if not (work / "evidence").exists():
            shutil.copytree(ROOT / "evidence", work / "evidence")
        print(f"dry run in {work} (the repository is not touched)")
        ctx = build_context(args, work / "ledger", work / "state", work / "evidence", work / "target")
    else:
        ctx = build_context(args, args.ledger_dir, args.state_dir, args.evidence_dir, args.target_dir)
    try:
        result = PE.run_pipeline(ctx)
    except (PE.PipelineAbort, PT.TargetError) as exc:
        print(f"STOPPED: {exc}")
        sys.exit(3)
    report(result, ctx)
    sys.exit(0 if result.outcome in (PE.NO_CHANGE_OK, PE.CHANGES_CAPTURED) else 2)


if __name__ == "__main__":
    main()
