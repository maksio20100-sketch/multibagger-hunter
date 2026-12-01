"""The cloud pipeline entry point (milestone M2.4): bootstrap, run (dry-run or publish), watchdog.

    bootstrap   ONE-TIME, run on the owner's machine: publish the seeded ledger, the pipeline state and ALL the evidence it needs to the data branch as the
                first recovery checkpoint (NOT verified). Nothing is polled. Needs the evidence folder and a token that may push the data branch.
    run         one pipeline run on a fresh machine (a GitHub runner has nothing local):
                  --mode dry-run  (default) the real SEC is polled and every gate runs, but the data branch is only READ: the run's commits stay in a
                                  throw-away local clone, no heartbeat is written, nothing is pushed. A live lease held by a publisher makes it stop.
                  --mode publish  fenced writes (fast-forward-only pushes) to the data branch, heartbeats on the status branch. Refuses to start unless the
                                  source commit is exactly --expect-commit and the source tree is unmodified.
    bootstrap-local  the same, with NO network and NO credentials: the checkpoint and evidence are committed onto the LOCAL data branch, which the owner
                then publishes once (GitHub Desktop is enough). The branch arrives on GitHub in one atomic push that includes the evidence.
    watchdog    read the heartbeat from the status branch; exit 1 if there has been no successful run within --max-age-hours.

SECRETS: SEC_USER_AGENT (identifies us to the SEC) and, for publish/bootstrap/watchdog writes, PIPELINE_GIT_TOKEN (the workflow's GITHUB_TOKEN). Neither is ever
written to a file, the repository, a URL or a log; the token is handed to git through its environment for one process.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import active_universe  # noqa: E402
import git_target as GT  # noqa: E402
import ledger  # noqa: E402
import pipeline_engine as PE  # noqa: E402
import pipeline_state as PS  # noqa: E402
import provenance  # noqa: E402
import publish_target as PT  # noqa: E402
import sec_client  # noqa: E402
import status_branch as SB  # noqa: E402

QUARANTINE = ROOT / "data" / "universe" / "quarantine_policy.json"
FRESHNESS = ROOT / "config" / "freshness_policy.json"
DATA_BRANCH = "data/m2-ledger-engineering-v1"
STATUS_BRANCH = "status/m2-pipeline"
EXIT_OK, EXIT_UNHEALTHY, EXIT_STOPPED, EXIT_PREFLIGHT = 0, 2, 3, 4


def default_remote() -> str:
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    return f"https://github.com/{repository}.git" if repository else ""


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def summary_lines(report: Dict[str, Any]) -> str:
    lines = [f"### Pipeline {report['mode']} run {report['run_id']}", "",
             f"- outcome: **{report['outcome']}**, gate passed: **{report['gate_passed']}**",
             f"- polled {report['polled']}, captured {report['captured']}, poll failures {report['polls_failed']}, SEC requests {report['requests']}",
             f"- source commit: `{report['code_commit']}`"]
    for reason in report["gate_reasons"][:10]:
        lines.append(f"- gate: {reason}")
    for warning in report.get("warnings", []):
        lines.append(f"- warning: {warning}")
    return "\n".join(lines) + "\n"


def write_step_summary(text: str) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(text)


def build_context(args: argparse.Namespace, work: Path, target: GT.GitTarget, mode: str) -> PE.RunContext:
    prov = provenance.git_provenance(ROOT)
    run_id = f"{mode}-{now_utc():%Y%m%dT%H%M%SZ}"
    return PE.RunContext(
        universe=active_universe.load_active_universe(ROOT), ledger_dir=work / "ledger", evidence_dir=work / "evidence", state_dir=work / "state",
        config=PS.PipelineConfig(request_budget=args.budget), fetch=sec_client.fetch_bytes, now=now_utc, run_id=run_id, target=target,
        policy=PS.QuarantinePolicy.load(QUARANTINE) if QUARANTINE.exists() else PS.QuarantinePolicy.none(), prov=prov, freshness_policy_path=FRESHNESS,
        expect_commit=args.expect_commit or None, require_clean_source=(mode == "publish"), log=print)


def preflight(target: GT.GitTarget) -> List[str]:
    """Before anything is polled or written: the branch must be bootstrapped and everything it published must verify (including every evidence file)."""
    if target.latest_checkpoint() is None:
        return ["the data branch has no checkpoint yet: run `bootstrap` first (a run on an empty branch would start a new ledger and lose the seed history)"]
    return target.verify_published()


def cmd_run(args: argparse.Namespace) -> int:
    mode = args.mode
    remote = args.remote or default_remote()
    if not remote:
        print("no --remote and no GITHUB_REPOSITORY")
        return EXIT_STOPPED
    work = Path(tempfile.mkdtemp(prefix="pipeline_run_"))
    status: Optional[SB.StatusBranch] = None
    code = "unknown"
    try:
        target = GT.GitTarget(work / "data-branch", remote, args.data_branch, read_only=(mode == "dry-run"), log=print)
        problems = preflight(target)
        if problems:
            print("PREFLIGHT FAILED:", *problems[:5], sep="\n  ")
            write_step_summary("### Pipeline preflight failed\n" + "\n".join(f"- {p}" for p in problems[:5]) + "\n")
            return EXIT_PREFLIGHT
        ctx = build_context(args, work, target, mode)
        code = (ctx.prov or provenance.Provenance()).commit
        if mode == "publish":
            status = SB.StatusBranch(work / "status-branch", remote, args.status_branch)
            status.beat(now_utc(), {"run_id": ctx.run_id, "event": "STARTED", "mode": mode, "code_commit": code})
        try:
            result = PE.run_pipeline(ctx)
        except (PE.PipelineAbort, PT.TargetError) as exc:
            print(f"STOPPED: {exc}")
            if status:
                status.beat(now_utc(), {"run_id": ctx.run_id, "event": "FAILED", "mode": mode, "detail": str(exc), "code_commit": code})
            write_step_summary(f"### Pipeline stopped\n- {str(exc)[:300]}\n")
            return EXIT_STOPPED
        healthy = result.outcome in (PE.NO_CHANGE_OK, PE.CHANGES_CAPTURED) and result.gate_passed
        report = {"mode": mode, "run_id": ctx.run_id, "outcome": result.outcome, "gate_passed": result.gate_passed, "gate_reasons": result.gate_reasons,
                  "polled": result.polled, "captured": len(result.captured), "polls_failed": result.polls_failed, "requests": result.requests,
                  "code_commit": code, "warnings": list(target.warnings) + (status.warnings if status else [])}
        verified = target.latest_verified()
        if mode == "publish" and status:
            status.beat(now_utc(), dict(report, event="FINISHED", gate_reasons="; ".join(result.gate_reasons)[:300],
                                        verified_version=(verified or {}).get("version")), success=healthy)
            report["warnings"] = list(target.warnings) + status.warnings
        print(json.dumps(report, indent=1))
        write_step_summary(summary_lines(report))
        return EXIT_OK if healthy else EXIT_UNHEALTHY
    finally:
        shutil.rmtree(work, ignore_errors=True)  # nothing on the runner is kept: everything durable is on the branch


def cmd_bootstrap(args: argparse.Namespace) -> int:
    """Publish the seed as the first recovery checkpoint: ALL referenced evidence first (verified at the branch), then ledger + state. Not verified."""
    remote = args.remote or default_remote()
    work = Path(tempfile.mkdtemp(prefix="pipeline_bootstrap_"))
    try:
        target = GT.GitTarget(work / "data-branch", remote, args.data_branch, log=print)
        if target.latest_checkpoint() is not None and not args.force_new_checkpoint:
            print("the branch already has a checkpoint: nothing to bootstrap")
            return EXIT_OK
        ledger_dir, evidence_dir = Path(args.ledger_dir), Path(args.evidence_dir)
        state_dir = work / "state"
        state_dir.mkdir()
        for name in ("statement_checks.csv", "statement_manifest.csv"):  # the verifications already made, with their true retrieval times
            source = Path(args.annual_dir) / name
            if source.exists():
                shutil.copyfile(source, state_dir / name)
        now = now_utc()
        fence = target.acquire_or_takeover("bootstrap", now, timedelta(hours=3))
        shas = {s["sha256"] for s in ledger.read_csv(ledger_dir / "sources.csv")}
        manifest = ledger_dir / "fetch_manifest.csv"
        if manifest.exists():
            shas |= {r["sha256"] for r in ledger.read_csv(manifest) if r["outcome"] == "OK"}
        for table in ("statement_manifest.csv",):
            if (state_dir / table).exists():
                shas |= {r["sha256"] for r in ledger.read_csv(state_dir / table) if r["outcome"] == "OK"}
        shas.discard("")
        stored = target.put_evidence(fence, now_utc(), evidence_dir, shas)
        problems = target.verify_remote_evidence(shas)
        if problems:
            print("EVIDENCE DID NOT VERIFY AT THE BRANCH:", *problems[:5], sep="\n  ")
            return EXIT_PREFLIGHT
        checkpoint = target.put_checkpoint(fence, now_utc(), ledger_dir, state_dir, "bootstrap", shas)
        target.release(fence, now_utc())
        print(f"bootstrap done: {stored} evidence files published ({len(shas)} referenced), checkpoint {checkpoint['version']}")
        return EXIT_OK
    finally:
        shutil.rmtree(work, ignore_errors=True)


def git_in(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    result = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", *args], cwd=repo, capture_output=True, text=True, env=dict(os.environ, GIT_TERMINAL_PROMPT="0"))
    if check and result.returncode:
        raise RuntimeError(f"git {args[0]} failed: {result.stderr.strip()[:300]}")
    return result


def cmd_bootstrap_local(args: argparse.Namespace) -> int:
    """Bootstrap WITHOUT any network or credentials: the seed checkpoint and ALL the evidence it needs are committed onto the LOCAL data branch (in a
    scratch repository first, then brought back as a fast-forward). The owner then publishes that branch once (for example with GitHub Desktop): the branch
    reaches GitHub in one atomic push that already contains the evidence and the checkpoint, and it never contains a verified pointer."""
    repo, branch = Path(args.repo_dir).resolve(), args.data_branch
    if git_in(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", check=False).returncode:
        print(f"the local branch {branch} does not exist")
        return EXIT_PREFLIGHT
    if git_in(repo, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip() == branch:
        print(f"{branch} is checked out: switch to another branch (for example main) first, so it can be updated safely")
        return EXIT_PREFLIGHT
    work = Path(tempfile.mkdtemp(prefix="pipeline_bootstrap_local_"))
    try:
        bare = work / "seed.git"
        subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
        git_in(repo, "push", "-q", str(bare), f"refs/heads/{branch}:refs/heads/{branch}")
        extract = work / "extract"
        extract.mkdir()
        archive = subprocess.run(["git", "archive", branch, "data/ledger_engineering_v1", "data/annual_engineering_v1"], cwd=repo, capture_output=True, check=True).stdout
        subprocess.run(["tar", "-x", "-C", str(extract)], input=archive, check=True)
        code = cmd_bootstrap(argparse.Namespace(remote=str(bare), data_branch=branch, ledger_dir=extract / "data" / "ledger_engineering_v1", evidence_dir=args.evidence_dir,
                                                annual_dir=extract / "data" / "annual_engineering_v1", force_new_checkpoint=False))
        if code != EXIT_OK:
            return code
        before = git_in(repo, "rev-parse", branch).stdout.strip()
        fetched = git_in(repo, "fetch", "-q", str(bare), f"refs/heads/{branch}:refs/heads/{branch}", check=False)  # no '+': only a fast-forward is accepted
        if fetched.returncode:
            print("the branch could not be advanced as a fast-forward; nothing was changed:", fetched.stderr.strip()[:200])
            return EXIT_PREFLIGHT
        after = git_in(repo, "rev-parse", branch).stdout.strip()
        print(f"local branch {branch}: {before[:7]} -> {after[:7]} ({git_in(repo, 'rev-list', '--count', f'{before}..{after}').stdout.strip()} new commits); nothing was pushed")
        return EXIT_OK
    finally:
        shutil.rmtree(work, ignore_errors=True)


def cmd_watchdog(args: argparse.Namespace) -> int:
    remote = args.remote or default_remote()
    work = Path(tempfile.mkdtemp(prefix="pipeline_watchdog_"))
    try:
        status = SB.StatusBranch(work / "s", remote, args.status_branch, create_branch=False, read_only=True)
        ok, message = SB.evaluate(status.read(), now_utc(), args.max_age_hours)
    except GT.TargetError as exc:
        ok, message = False, f"the status branch could not be read: {exc}"
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print(("OK: " if ok else "STALE: ") + message)
    write_step_summary(f"### Watchdog\n- {'OK' if ok else '**STALE**'}: {message}\n")
    return EXIT_OK if ok else EXIT_UNHEALTHY


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("run", "bootstrap", "bootstrap-local", "watchdog"):
        p = sub.add_parser(name)
        p.add_argument("--remote", default="", help="default: https://github.com/$GITHUB_REPOSITORY.git")
        p.add_argument("--data-branch", default=DATA_BRANCH)
        p.add_argument("--status-branch", default=STATUS_BRANCH)
        if name == "run":
            p.add_argument("--mode", choices=["dry-run", "publish"], default="dry-run")
            p.add_argument("--budget", type=int, default=400)
            p.add_argument("--expect-commit", default="", help="the source commit this run must be on (the workflow passes its own commit)")
        if name == "bootstrap":
            p.add_argument("--ledger-dir", type=Path, required=True)
            p.add_argument("--evidence-dir", type=Path, required=True)
            p.add_argument("--annual-dir", type=Path, required=True, help="folder with the statement_checks.csv / statement_manifest.csv to start from")
            p.add_argument("--force-new-checkpoint", action="store_true")
        if name == "bootstrap-local":
            p.add_argument("--repo-dir", type=Path, default=ROOT)
            p.add_argument("--evidence-dir", type=Path, required=True)
        if name == "watchdog":
            p.add_argument("--max-age-hours", type=float, default=30.0)
    args = parser.parse_args()
    sys.exit({"run": cmd_run, "bootstrap": cmd_bootstrap, "bootstrap-local": cmd_bootstrap_local, "watchdog": cmd_watchdog}[args.command](args))


if __name__ == "__main__":
    main()
