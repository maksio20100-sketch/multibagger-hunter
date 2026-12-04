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
    restore-local  RECOVERY, NO network and NO credentials: on the local data branch, a new verified record that puts an EARLIER verified version back (its
                checkpoint and its published data, byte for byte). The owner pushes it as a fast-forward. Stop publication first (docs/M3_CUTOVER.md section 4).
    watchdog    read the heartbeat from the status branch; exit 1 if there has been no successful run within --max-age-hours.

LEDGER MODES (--ledger m2|m3, default: the PIPELINE_LEDGER environment variable, else m2; see ledger_modes.py and docs/M3_CUTOVER.md)
    m2  the verified M2 publication: branches data/m2-ledger-engineering-v1 and status/m2-pipeline, annual dataset.
    m3  the M3 ledger: branches data/m3-ledger-engineering-v2 and status/m3-pipeline, annual AND quarterly datasets, and the independent checkers must pass before the
        verified pointer moves. The two modes never touch each other's branches; a scope guard refuses a mode on a branch written under another scope.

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
import dataset_verification  # noqa: E402
import git_target as GT  # noqa: E402
import ledger  # noqa: E402
import ledger_modes as LM  # noqa: E402
import ledger_scope  # noqa: E402
import ledger_v2  # noqa: E402
import pipeline_engine as PE  # noqa: E402
import pipeline_state as PS  # noqa: E402
import provenance  # noqa: E402
import publish_target as PT  # noqa: E402
import sec_client  # noqa: E402
import status_branch as SB  # noqa: E402

QUARANTINE = ROOT / "data" / "universe" / "quarantine_policy.json"
DATA_BRANCH = LM.M2.data_branch        # kept for the M2 mode's callers and tests
STATUS_BRANCH = LM.M2.status_branch
EXIT_OK, EXIT_UNHEALTHY, EXIT_STOPPED, EXIT_PREFLIGHT = 0, 2, 3, 4


def default_remote() -> str:
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    return f"https://github.com/{repository}.git" if repository else ""


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def summary_lines(report: Dict[str, Any]) -> str:
    lines = [f"### Pipeline {report['mode']} run {report['run_id']} (ledger {report.get('ledger', 'm2')})", "",
             f"- outcome: **{report['outcome']}**, gate passed: **{report['gate_passed']}**",
             f"- polled {report['polled']}, captured {report['captured']}, poll failures {report['polls_failed']}, SEC requests {report['requests']}",
             f"- source commit: `{report['code_commit']}`"]
    for label, entry in (report.get("datasets") or {}).items():
        rows = ", ".join(f"{name} {n}" for name, n in entry.get("rows", {}).items())
        lines.append(f"- {label} dataset built: as of {entry.get('as_of_utc', '?')}, {entry.get('companies', '?')} companies; rows: {rows}"
                     + (f"; currentness {entry['currentness']}" if entry.get("currentness") else ""))
    for note in report.get("verification", []):
        lines.append(f"- independent check: {note}")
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


def github_run_tags(lm: LM.Mode) -> Dict[str, str]:
    """For an M3 run on GitHub: the Actions run id and attempt (GitHub sets GITHUB_RUN_ID / GITHUB_RUN_ATTEMPT for every step), written into its heartbeats and
    its verified record, so the independent remote check binds each pipeline run to exactly one GitHub run instead of guessing from times. M2 records are unchanged
    (their audited remote check is frozen)."""
    if lm.name == "m2" or not os.environ.get("GITHUB_RUN_ID"):
        return {}
    return {"github_run_id": os.environ.get("GITHUB_RUN_ID", ""), "github_run_attempt": os.environ.get("GITHUB_RUN_ATTEMPT", "1")}


def resolve_mode(args: argparse.Namespace) -> LM.Mode:
    return LM.get(getattr(args, "ledger", "") or os.environ.get(LM.LEDGER_VARIABLE, "") or "m2")


def build_context(args: argparse.Namespace, work: Path, target: GT.GitTarget, mode: str, lm: Optional[LM.Mode] = None) -> PE.RunContext:
    lm = lm or LM.M2
    prov = provenance.git_provenance(ROOT)
    run_id = f"{mode}-{now_utc():%Y%m%dT%H%M%SZ}"
    return PE.RunContext(
        universe=active_universe.load_active_universe(ROOT), ledger_dir=work / "ledger", evidence_dir=work / "evidence", state_dir=work / "state",
        config=PS.PipelineConfig(request_budget=args.budget), fetch=sec_client.fetch_bytes, now=now_utc, run_id=run_id, target=target,
        policy=PS.QuarantinePolicy.load(QUARANTINE) if QUARANTINE.exists() else PS.QuarantinePolicy.none(), prov=prov, freshness_policy_path=lm.freshness_policy,
        scope=lm.scope, quarterly_policy_path=lm.quarterly_policy, dataset_verifier=dataset_verification.make_verifier(ROOT, lm.quarterly) if lm.verify_datasets else None,
        expect_commit=args.expect_commit or None, require_clean_source=(mode == "publish"), log=print, record_tags=github_run_tags(lm))


def preflight(target: GT.GitTarget, lm: Optional[LM.Mode] = None) -> List[str]:
    """Before anything is polled or written: the branch must be bootstrapped, hold a ledger of THIS mode's scope, and everything it published must verify (including every
    evidence file)."""
    lm = lm or LM.M2
    if target.latest_checkpoint() is None:
        return ["the data branch has no checkpoint yet: run `bootstrap` first (a run on an empty branch would start a new ledger and lose the seed history)"]
    guard = LM.scope_problems(lm, target.latest_checkpoint_scope())
    if guard:
        return guard
    return target.verify_published()


def cmd_run(args: argparse.Namespace) -> int:
    mode = args.mode
    lm = resolve_mode(args)
    data_branch, status_branch = args.data_branch or lm.data_branch, args.status_branch or lm.status_branch
    remote = args.remote or default_remote()
    if not remote:
        print("no --remote and no GITHUB_REPOSITORY")
        return EXIT_STOPPED
    print(f"ledger mode {lm.name}: data branch {data_branch}, status branch {status_branch}, scope {lm.scope.scope_id}")
    crossed = LM.branch_problems(lm, data_branch, status_branch)
    if crossed:                                    # before anything is cloned, polled or written
        print("PREFLIGHT FAILED:", *crossed, sep="\n  ")
        write_step_summary("### Pipeline preflight failed\n" + "\n".join(f"- {p}" for p in crossed) + "\n")
        return EXIT_PREFLIGHT
    work = Path(tempfile.mkdtemp(prefix="pipeline_run_"))
    status: Optional[SB.StatusBranch] = None
    code = "unknown"
    try:
        target = GT.GitTarget(work / "data-branch", remote, data_branch, layout=lm.layout, read_only=(mode == "dry-run"), log=print)
        problems = preflight(target, lm)
        if problems:
            print("PREFLIGHT FAILED:", *problems[:5], sep="\n  ")
            write_step_summary("### Pipeline preflight failed\n" + "\n".join(f"- {p}" for p in problems[:5]) + "\n")
            return EXIT_PREFLIGHT
        ctx = build_context(args, work, target, mode, lm)
        code = (ctx.prov or provenance.Provenance()).commit
        if mode == "publish":
            status = SB.StatusBranch(work / "status-branch", remote, status_branch)
            owner = SB.StatusBranch.ledger_of(status.read())
            if owner is not None and owner != lm.name:          # a custom status branch already bound to the other ledger: refuse before anything is polled
                print(f"PREFLIGHT FAILED:\n  the status branch {status_branch} belongs to ledger {owner}, not {lm.name}")
                return EXIT_PREFLIGHT
            status.beat(now_utc(), dict({"run_id": ctx.run_id, "event": "STARTED", "mode": mode, "ledger": lm.name, "code_commit": code}, **github_run_tags(lm)))
        try:
            result = PE.run_pipeline(ctx)
        except (PE.PipelineAbort, PT.TargetError) as exc:
            print(f"STOPPED: {exc}")
            if status:
                status.beat(now_utc(), dict({"run_id": ctx.run_id, "event": "FAILED", "mode": mode, "ledger": lm.name, "detail": str(exc), "code_commit": code}, **github_run_tags(lm)))
            write_step_summary(f"### Pipeline stopped\n- {str(exc)[:300]}\n")
            return EXIT_STOPPED
        healthy = result.outcome in (PE.NO_CHANGE_OK, PE.CHANGES_CAPTURED) and result.gate_passed
        report = {"mode": mode, "run_id": ctx.run_id, "outcome": result.outcome, "gate_passed": result.gate_passed, "gate_reasons": result.gate_reasons,
                  "polled": result.polled, "captured": len(result.captured), "polls_failed": result.polls_failed, "requests": result.requests,
                  "code_commit": code, "warnings": list(target.warnings) + (status.warnings if status else []), "ledger": lm.name, "data_branch": data_branch,
                  "datasets": result.datasets, "verification": result.verification_notes, **github_run_tags(lm)}
        verified = target.latest_verified()
        if mode == "publish" and status:
            status.beat(now_utc(), dict({k: v for k, v in report.items() if k not in ("datasets", "verification")}, event="FINISHED", gate_reasons="; ".join(result.gate_reasons)[:300],
                                        verified_version=(verified or {}).get("version")), success=healthy)
            report["warnings"] = list(target.warnings) + status.warnings
        print(json.dumps(report, indent=1))
        write_step_summary(summary_lines(report))
        return EXIT_OK if healthy else EXIT_UNHEALTHY
    finally:
        shutil.rmtree(work, ignore_errors=True)  # nothing on the runner is kept: everything durable is on the branch


SEED_NOTICE = """# This branch is a bootstrapped SEED, not yet a verified publication

The folders `{ledger}/` and `{quarterly}/` on this branch were produced by an OFFLINE seed (scope `{scope}`) and checked independently on the owner's machine, but they have
NOT yet been through the cloud pipeline's verified gate. The one thing on this branch that says what is verified is `pipeline/verified/` (published as `data/PUBLICATION.json`):
until a pipeline run advances it for this scope, `data/PUBLICATION.json` still describes the previous (M2) verified publication, and `{annual}/` is that M2 annual dataset.

The first successful publish run replaces this notice with the verified datasets. Do not use these folders for anything until then.
"""


def seed_problems(lm: LM.Mode, ledger_dir: Path, evidence_dir: Path) -> List[str]:
    """Is the ledger about to be published a sound ledger of this mode's scope, with every piece of evidence readable? (Checked BEFORE anything is published.)"""
    problems: List[str] = []
    scope_path = Path(ledger_dir) / "LEDGER_SCOPE.json"
    if not scope_path.exists() or json.loads(scope_path.read_text(encoding="utf-8")).get("scope_sha256") != lm.scope.sha256():
        problems.append(f"the ledger's scope file is missing or is not scope {lm.scope.scope_id}")
    result = ledger_v2.verify_ledger(Path(ledger_dir), Path(evidence_dir), deep=True, extractors=(lm.scope.extract_fact_rows, ledger_scope.extract_filing_rows))
    problems += [f"ledger: {p}" for p in result["problems"]]
    missing = int(result.get("counts", {}).get("evidence_missing_locally", 0))
    if missing:                                    # a deep check needs every document; "already on the branch" is not a substitute for verifying the seed against it
        problems.append(f"ledger: {missing} source documents are missing from the local evidence folder, so the seed cannot be verified against them")
    return problems


def cmd_bootstrap(args: argparse.Namespace) -> int:
    """Publish the seed as the first recovery checkpoint: ALL referenced evidence first (verified at the branch), then ledger + state. Not verified.
    For a mode that CUTS OVER from another scope (m3) the branch's earlier pipeline state is carried forward, and the cut-over seed is clearly marked unverified."""
    lm = resolve_mode(args)
    remote = args.remote or default_remote()
    data_branch = args.data_branch or lm.data_branch
    crossed = LM.branch_problems(lm, data_branch)
    if crossed:                                    # --force-new-checkpoint does not lift this
        print("REFUSED:", *crossed, sep="\n  ")
        return EXIT_PREFLIGHT
    work = Path(tempfile.mkdtemp(prefix="pipeline_bootstrap_"))
    try:
        target = GT.GitTarget(work / "data-branch", remote, data_branch, layout=lm.layout, log=print)
        existing = target.latest_checkpoint()
        if existing is not None and not args.force_new_checkpoint:
            if not LM.scope_problems(lm, target.latest_checkpoint_scope()):
                print("the branch already has a checkpoint of this scope: nothing to bootstrap")
                return EXIT_OK
            if not lm.seed_state_from_checkpoint:
                print("the branch has a checkpoint of ANOTHER scope and mode", lm.name, "does not cut over from it: refusing (use --force-new-checkpoint only if you are sure)")
                return EXIT_PREFLIGHT
        ledger_dir, evidence_dir = Path(args.ledger_dir), Path(args.evidence_dir)
        problems = seed_problems(lm, ledger_dir, evidence_dir)
        if problems:
            print("THE SEED LEDGER DID NOT VERIFY (nothing was published):", *problems[:5], sep="\n  ")
            return EXIT_PREFLIGHT
        state_dir = work / "state"
        state_dir.mkdir()
        if existing is not None and lm.seed_state_from_checkpoint:      # the state of the checkpoint this one succeeds (company states, run history, statement checks)
            shutil.copytree(target.root / "trees" / existing["state_tree_sha256"], state_dir, dirs_exist_ok=True)
            (state_dir / "TREE.json").unlink(missing_ok=True)
        for folder, names in ((getattr(args, "annual_dir", None), ("statement_checks.csv", "statement_manifest.csv")),          # the verifications already made, with their true times
                              (getattr(args, "quarterly_dir", None), ("statement_checks_quarterly.csv", "statement_manifest_quarterly.csv"))):
            for name in names:
                if folder and (Path(folder) / name).exists() and not (state_dir / name).exists():
                    shutil.copyfile(Path(folder) / name, state_dir / name)
        now = now_utc()
        fence = target.acquire_or_takeover("bootstrap", now, timedelta(hours=3))
        shas = PE.evidence_shas(ledger_dir, state_dir)
        stored = target.put_evidence(fence, now_utc(), evidence_dir, shas)
        problems = target.verify_remote_evidence(shas)
        if problems:
            print("EVIDENCE DID NOT VERIFY AT THE BRANCH:", *problems[:5], sep="\n  ")
            return EXIT_PREFLIGHT
        checkpoint = target.put_checkpoint(fence, now_utc(), ledger_dir, state_dir, "bootstrap", shas)
        if existing is not None and lm.seed_state_from_checkpoint:
            target.sync()
            notice = target.workdir / "data" / f"UNVERIFIED_{lm.name.upper()}_SEED.md"
            notice.write_text(SEED_NOTICE.format(ledger=lm.layout.ledger, quarterly=lm.layout.quarterly, annual=lm.layout.annual, scope=lm.scope.scope_id), encoding="utf-8")
            target._push(f"mark the {lm.name} seed as not yet verified")
        target.release(fence, now_utc())
        print(f"bootstrap done ({lm.name}): {stored} evidence files published ({len(shas)} referenced), checkpoint {checkpoint['version']}")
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
    lm = resolve_mode(args)
    repo, branch = Path(args.repo_dir).resolve(), args.data_branch or lm.data_branch
    crossed = LM.branch_problems(lm, branch)
    if crossed:
        print("REFUSED:", *crossed, sep="\n  ")
        return EXIT_PREFLIGHT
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
        folders = [f"data/{lm.layout.ledger}", f"data/{lm.layout.annual}"] + ([f"data/{lm.layout.quarterly}"] if lm.quarterly else [])
        archive = subprocess.run(["git", "archive", branch, *folders], cwd=repo, capture_output=True, check=True).stdout
        subprocess.run(["tar", "-x", "-C", str(extract)], input=archive, check=True)
        code = cmd_bootstrap(argparse.Namespace(remote=str(bare), data_branch=branch, ledger=lm.name, ledger_dir=extract / "data" / lm.layout.ledger, evidence_dir=args.evidence_dir,
                                                annual_dir=extract / "data" / lm.layout.annual, quarterly_dir=(extract / "data" / lm.layout.quarterly) if lm.quarterly else None,
                                                force_new_checkpoint=False))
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


def cmd_restore_local(args: argparse.Namespace) -> int:
    """RECOVERY (docs/M3_CUTOVER.md section 4), with NO network and NO credentials, like bootstrap-local: on the LOCAL data branch, append a verified record that
    puts an EARLIER verified version back (its checkpoint and its published data, byte for byte as published then). The owner then pushes the branch (a plain
    fast-forward; rejected if the remote moved). First stop publication (PIPELINE_PUBLISH_ENABLED not "true"), or the next run republishes from the latest ledger."""
    lm = resolve_mode(args)
    repo, branch = Path(args.repo_dir).resolve(), args.data_branch or lm.data_branch
    crossed = LM.branch_problems(lm, branch)
    if crossed:
        print("REFUSED:", *crossed, sep="\n  ")
        return EXIT_PREFLIGHT
    if not (args.reason or "").strip():
        print("a --reason is required (it is recorded in the verified record)")
        return EXIT_PREFLIGHT
    if git_in(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", check=False).returncode:
        print(f"the local branch {branch} does not exist")
        return EXIT_PREFLIGHT
    if git_in(repo, "symbolic-ref", "--short", "-q", "HEAD", check=False).stdout.strip() == branch:
        print(f"{branch} is checked out: switch to another branch (for example main) first, so it can be updated safely")
        return EXIT_PREFLIGHT
    record_path = f"pipeline/verified/{args.to_version:06d}.json"
    added = git_in(repo, "log", "--diff-filter=A", "--format=%H", branch, "--", record_path).stdout.split()
    if len(added) != 1:
        print(f"verified version {args.to_version} is not on {branch}")
        return EXIT_PREFLIGHT
    published_at = added[0]
    work = Path(tempfile.mkdtemp(prefix="pipeline_restore_local_"))
    try:
        snapshot = work / "snapshot"
        snapshot.mkdir()
        archive = subprocess.run(["git", "archive", published_at, "data", "pipeline/trees"], cwd=repo, capture_output=True, check=True).stdout
        subprocess.run(["tar", "-x", "-C", str(snapshot)], input=archive, check=True)
        bare = work / "restore.git"
        subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
        git_in(repo, "push", "-q", str(bare), f"refs/heads/{branch}:refs/heads/{branch}")
        target = GT.GitTarget(work / "data-branch", str(bare), branch, layout=lm.layout, log=print)
        now = now_utc()
        run_id = f"restore-{now:%Y%m%dT%H%M%SZ}"
        try:            # a cancelled writer leaves its lease HELD: once it has expired it is taken over (the takeover verifies the published state first)
            fence = target.acquire_or_takeover(run_id, now, timedelta(hours=1))
        except (PT.LeaseHeld, PT.TargetError) as exc:
            print(f"the branch's lease is held (a run may be in progress): {exc}. Stop publication, wait for the lease to expire, then retry. Nothing changed.")
            return EXIT_PREFLIGHT
        try:
            record = target.restore_verified(fence, now_utc(), args.to_version, args.reason, snapshot)
        except PT.TargetError as exc:
            print(f"RESTORE REFUSED: {exc}")
            return EXIT_PREFLIGHT
        finally:
            target.release(fence, now_utc())
        problems = target.verify_published()
        if problems:
            print("THE RESTORED BRANCH DOES NOT VERIFY (the local branch was NOT changed):", *problems[:5], sep="\n  ")
            return EXIT_PREFLIGHT
        before = git_in(repo, "rev-parse", branch).stdout.strip()
        fetched = git_in(repo, "fetch", "-q", str(bare), f"refs/heads/{branch}:refs/heads/{branch}", check=False)  # no '+': only a fast-forward
        if fetched.returncode:
            print("the branch could not be advanced as a fast-forward; nothing was changed:", fetched.stderr.strip()[:200])
            return EXIT_PREFLIGHT
        after = git_in(repo, "rev-parse", branch).stdout.strip()
        print(f"restored: verified v{record['version']} = v{args.to_version} (checkpoint {record['checkpoint_version']}); local branch {branch} {before[:7]} -> {after[:7]}; "
              "nothing was pushed. Push it (a fast-forward), then run the independent remote check. If the push is REJECTED (the remote moved): reset the local "
              "branch to the remote's head (GitHub Desktop: discard the local branch and check it out again from origin), then run restore-local again.")
        return EXIT_OK
    finally:
        shutil.rmtree(work, ignore_errors=True)


def cmd_watchdog(args: argparse.Namespace) -> int:
    remote = args.remote or default_remote()
    lm = resolve_mode(args)
    status_branch = args.status_branch or lm.status_branch
    crossed = LM.branch_problems(lm, status_branch=status_branch)
    if crossed:
        print("STALE: " + "; ".join(crossed))
        write_step_summary("### Watchdog\n- **REFUSED**: " + "; ".join(crossed) + "\n")
        return EXIT_UNHEALTHY
    work = Path(tempfile.mkdtemp(prefix="pipeline_watchdog_"))
    try:
        status = SB.StatusBranch(work / "s", remote, status_branch, create_branch=False, read_only=True)
        ok, message = SB.evaluate(status.read(), now_utc(), args.max_age_hours, expected_ledger=lm.name)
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
    for name in ("run", "bootstrap", "bootstrap-local", "restore-local", "watchdog"):
        p = sub.add_parser(name)
        p.add_argument("--remote", default="", help="default: https://github.com/$GITHUB_REPOSITORY.git")
        p.add_argument("--ledger", default="", choices=["", *sorted(LM.MODES)], help="m2 (default) or m3; default from the PIPELINE_LEDGER environment variable")
        p.add_argument("--data-branch", default="", help="default: the ledger mode's data branch")
        p.add_argument("--status-branch", default="", help="default: the ledger mode's status branch")
        if name == "run":
            p.add_argument("--mode", choices=["dry-run", "publish"], default="dry-run")
            p.add_argument("--budget", type=int, default=400)
            p.add_argument("--expect-commit", default="", help="the source commit this run must be on (the workflow passes its own commit)")
        if name == "bootstrap":
            p.add_argument("--ledger-dir", type=Path, required=True)
            p.add_argument("--evidence-dir", type=Path, required=True)
            p.add_argument("--annual-dir", type=Path, required=True, help="folder with the statement_checks.csv / statement_manifest.csv to start from")
            p.add_argument("--quarterly-dir", type=Path, default=None, help="folder with statement_checks_quarterly.csv / statement_manifest_quarterly.csv (m3)")
            p.add_argument("--force-new-checkpoint", action="store_true")
        if name == "bootstrap-local":
            p.add_argument("--repo-dir", type=Path, default=ROOT)
            p.add_argument("--evidence-dir", type=Path, required=True)
        if name == "restore-local":
            p.add_argument("--repo-dir", type=Path, default=ROOT)
            p.add_argument("--to-version", type=int, required=True, help="the earlier verified version to put back")
            p.add_argument("--reason", required=True, help="why (recorded in the new verified record)")
        if name == "watchdog":
            p.add_argument("--max-age-hours", type=float, default=36.0)
    args = parser.parse_args()
    try:
        resolve_mode(args)
    except ValueError as exc:                      # for example a PIPELINE_LEDGER variable with a typo: say so plainly, change nothing
        print(f"STOPPED: {exc}")
        sys.exit(EXIT_STOPPED)
    sys.exit({"run": cmd_run, "bootstrap": cmd_bootstrap, "bootstrap-local": cmd_bootstrap_local, "restore-local": cmd_restore_local, "watchdog": cmd_watchdog}[args.command](args))


if __name__ == "__main__":
    main()
