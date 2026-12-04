"""The git-branch publish target (M2.4): durable, fenced publication to a dedicated data branch.

It has exactly the interface of `publish_target.LocalDirTarget` and is a subclass of it: the same lease, fence, evidence, checkpoint and verified-pointer
rules apply. What changes is WHERE the state lives and HOW the atomic compare-and-swap is done.

THE COMPARE-AND-SWAP IS A FAST-FORWARD-ONLY PUSH
  Every mutation (a lease version, a batch of evidence, a checkpoint, the verified pointer) is ONE commit made on top of the branch head the writer
  just fetched, and pushed WITHOUT force. If anybody else committed in the meantime (a takeover, another writer, a person), the push is rejected: the
  branch head is the lock. So "check the current lease version, then write" cannot be split by a competing writer: an expired writer that wakes up
  and pushes is rejected, and `LeaseLost` is raised. History is never rewritten and the branch is never force-pushed.

LAYOUT on the data branch (everything the pipeline needs lives under `pipeline/`, so the runner can be lost completely)
    pipeline/lease/NNNNNN.json        write-once lease versions
    pipeline/evidence/blobs/<sha>.gz  content-addressed raw SEC bytes (git de-duplicates; a fingerprint is re-checked after every copy)
    pipeline/trees/<tree sha>/        ledger and pipeline-state copies named by checkpoints (only the latest checkpoint and the one LATEST_VERIFIED
                                      points at are kept in the branch HEAD; older ones remain in git history)
    pipeline/checkpoints/, pipeline/verified/   write-once records
    data/<ledger>/, data/annual_engineering_v1/, [data/quarterly_engineering_v1/], data/PUBLICATION.json
                                      the human- and app-readable VERIFIED dataset, replaced only in the SAME commit that advances LATEST_VERIFIED
                                      (folder names come from the ledger mode's `Layout`: the M2 branch uses ledger_engineering_v1, the M3 branch ledger_engineering_v2)
EVIDENCE BEFORE LEDGER: a checkpoint is refused unless every evidence file it names is already in the branch at the freshly fetched head.

CREDENTIALS: never in the repository, a remote URL or a command line. A token is read from an environment variable and handed to git through
GIT_CONFIG_* environment variables for the one process (an HTTP header), so it appears in no file and no `git remote -v`.
"""

import base64
import gzip
import json
import os
import shutil
import subprocess
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional

import ledger
import ledger_modes
import publish_target as PT
from publish_target import Fence, LeaseHeld, LeaseLost, TargetCorrupt, TargetError, _fmt, _sha

SUBDIR = "pipeline"
EVIDENCE_BATCH = 400
PUSH_ATTEMPTS = 3


class PushRejected(TargetError):
    """The branch moved since this writer fetched it: somebody else committed first."""


class GitClone:
    """A working copy of ONE branch of a remote, with fetch-and-reset (`sync`) and commit-and-push-without-force (`_push`)."""

    def __init__(self, workdir: Path, remote: str, branch: str, token_env: str = "PIPELINE_GIT_TOKEN", read_only: bool = False,
                 create_branch: bool = False, sleep: Callable[[float], None] = time.sleep, log: Callable[[str], None] = lambda s: None,
                 identity: Dict[str, str] = None):
        self.workdir, self.remote, self.branch = Path(workdir), remote, branch
        self.token_env, self.read_only, self.create_branch, self._sleep, self._log = token_env, read_only, create_branch, sleep, log
        self.identity = identity or {"name": "multibagger-pipeline", "email": "pipeline@users.noreply.github.com"}
        self.warnings: List[str] = []
        self._synced_once = False
        self.pushes = 0
        self.workdir.mkdir(parents=True, exist_ok=True)
        if not (self.workdir / ".git").exists():
            self._git("init", "-q")
            self._git("remote", "add", "origin", remote)
        (self.workdir / ".git" / "info").mkdir(parents=True, exist_ok=True)
        (self.workdir / ".git" / "info" / "exclude").write_text("*.tmp\n.*.tmp/\n", encoding="utf-8")

    # ---- git plumbing --------------------------------------------------------------------------------------------------------------------
    def _env(self) -> Dict[str, str]:
        # Deliberately NOT hiding the system git configuration: on macOS the keychain credential helper lives there, and it is what lets the owner's own
        # login push without a token. (Hooks are disabled per command instead.)
        env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_AUTHOR_NAME=self.identity["name"], GIT_AUTHOR_EMAIL=self.identity["email"],
                   GIT_COMMITTER_NAME=self.identity["name"], GIT_COMMITTER_EMAIL=self.identity["email"])
        token = os.environ.get(self.token_env, "")
        env.pop(self.token_env, None)
        if token and self.remote.startswith("https://github.com/"):
            header = "AUTHORIZATION: basic " + base64.b64encode(f"x-access-token:{token}".encode()).decode()
            env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="http.https://github.com/.extraheader", GIT_CONFIG_VALUE_0=header)
        return env

    def _git(self, *args: str, check: bool = True) -> subprocess.CompletedProcess:
        result = subprocess.run(["git", "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args], cwd=self.workdir, env=self._env(),
                                capture_output=True, text=True)
        if check and result.returncode:
            raise TargetError(f"git {args[0]} failed: {result.stderr.strip()[:300]}")
        return result

    def remote_head(self) -> Optional[str]:
        out = self._git("ls-remote", "origin", f"refs/heads/{self.branch}").stdout.split()
        return out[0] if out else None

    def head(self) -> str:
        return self._git("rev-parse", "HEAD", check=False).stdout.strip()

    def sync(self) -> None:
        """Make the working copy EXACTLY the remote branch head (discarding anything half-done locally). A READ-ONLY target (a dry run) does this once, at
        the start: afterwards its own local commits are its world, and nothing is ever pushed."""
        if self.read_only and self._synced_once:
            return
        self._synced_once = True
        fetched = self._git("fetch", "-q", "--depth", "1", "origin", f"+refs/heads/{self.branch}:refs/remotes/origin/{self.branch}", check=False)
        if fetched.returncode:
            if self.create_branch and self.remote_head() is None:
                self._git("checkout", "-q", "--orphan", self.branch, check=False)
                self._git("reset", "-q", "--hard", check=False)
                self._git("commit", "-q", "--allow-empty", "-m", f"Start the {self.branch} branch")
                self._push(f"Start the {self.branch} branch", force_new=True)
                return
            raise TargetError(f"cannot read branch {self.branch} from the remote: {fetched.stderr.strip()[:200]}")
        self._git("checkout", "-q", "-B", self.branch, f"origin/{self.branch}")
        self._git("reset", "-q", "--hard", f"origin/{self.branch}")
        self._git("clean", "-fdxq")  # -x: ALSO remove ignored files, so the working copy is exactly the remote and nothing ignored can make a check pass falsely

    def _push(self, message: str, force_new: bool = False) -> bool:
        """Commit everything and push WITHOUT force on top of the head this writer started from. Returns False if there was nothing to commit."""
        # -f: a .gitignore inherited on the branch (for example main's `evidence/`) must never decide what gets published; temporary files are still excluded
        self._git("add", "-A", "-f", "--", ".", ":(exclude)*.tmp", ":(exclude).*.tmp")
        if self._git("diff", "--cached", "--quiet", check=False).returncode == 0 and not force_new:
            return False
        base = self._git("rev-parse", "HEAD", check=False).stdout.strip() if not force_new else ""
        if not force_new:
            self._git("commit", "-q", "-m", message)
        if self.read_only:
            return True
        mine = self.head()
        for attempt in range(PUSH_ATTEMPTS):
            pushed = self._git("push", "-q", "origin", f"HEAD:refs/heads/{self.branch}", check=False)
            if pushed.returncode == 0:
                self.pushes += 1
                return True
            remote = self.remote_head()
            if remote == mine:                       # the push did arrive even though git reported an error
                self.pushes += 1
                return True
            if remote is not None and remote != base:  # the branch moved: a competing writer committed first
                raise PushRejected(f"the branch {self.branch} moved while this writer was working (competing write); nothing of ours was published")
            self._sleep(1 + attempt)
        raise TargetError(f"push failed after {PUSH_ATTEMPTS} attempts: {pushed.stderr.strip()[:200]}")


class GitTarget(GitClone, PT.LocalDirTarget):
    def __init__(self, workdir: Path, remote: str, branch: str, layout: Optional[ledger_modes.Layout] = None, **kw: Any):
        self.layout = layout or ledger_modes.Layout()
        GitClone.__init__(self, workdir, remote, branch, **kw)
        PT.LocalDirTarget.__init__(self, self.workdir / SUBDIR)
        self._lock_path = self.workdir / ".git" / "target.lock"   # never committed
        self.sync()

    def sync(self) -> None:
        GitClone.sync(self)
        self.root.mkdir(parents=True, exist_ok=True)

    # ---- lease -------------------------------------------------------------------------------------------------------------------------
    def acquire(self, run_id: str, now: datetime, ttl: timedelta) -> Fence:
        self.sync()
        fence = super().acquire(run_id, now, ttl)
        try:
            self._push(f"lease v{fence.version} acquired by {run_id}")
        except PushRejected as exc:
            raise LeaseHeld(f"a competing writer won the lease: {exc}") from exc
        return fence

    def takeover(self, run_id: str, now: datetime, ttl: timedelta) -> Fence:
        self.sync()
        fence = super().takeover(run_id, now, ttl)
        try:
            self._push(f"lease v{fence.version} taken over by {run_id}")
        except PushRejected as exc:
            raise LeaseHeld(f"a competing writer took the lease first: {exc}") from exc
        return fence

    def acquire_or_takeover(self, run_id: str, now: datetime, ttl: timedelta) -> Fence:
        self.sync()
        return super().acquire_or_takeover(run_id, now, ttl)

    def _fenced(self, fence: Fence, now: datetime, action: Callable[[], Any], message: str) -> Any:
        """sync (see the CURRENT remote lease), run the action (it re-checks the fence), then push without force."""
        self.sync()
        result = action()
        try:
            self._push(message)
        except PushRejected as exc:
            raise LeaseLost(f"run {fence.run_id} (lease version {fence.version}) lost the race: {exc}") from exc
        return result

    def assert_fence(self, fence: Fence, now: datetime) -> None:
        self.sync()
        super().assert_fence(fence, now)

    def renew(self, fence: Fence, now: datetime, ttl: timedelta) -> Fence:
        return self._fenced(fence, now, lambda: super(GitTarget, self).renew(fence, now, ttl), f"lease renewed by {fence.run_id}")

    def release(self, fence: Fence, now: datetime) -> None:
        try:
            self._fenced(fence, now, lambda: super(GitTarget, self).release(fence, now), f"lease released by {fence.run_id}")
        except LeaseLost:
            raise
        except TargetError as exc:  # could not even reach the remote: the lease simply expires and the next run takes over after verifying
            self.warnings.append(f"lease not released ({exc}); it will expire")

    # ---- evidence ----------------------------------------------------------------------------------------------------------------------
    def put_evidence(self, fence: Fence, now: datetime, evidence_dir: Path, shas: Iterable[str]) -> int:
        """Batches; before every batch the CURRENT remote lease is re-checked, and every batch is pushed (fast-forward only) before the next."""
        todo = sorted(set(shas))
        stored = 0
        if not todo:
            self.assert_fence(fence, now)
        for start in range(0, len(todo), EVIDENCE_BATCH):
            batch = todo[start:start + EVIDENCE_BATCH]
            self.sync()
            n = super().put_evidence(fence, now, evidence_dir, batch)  # re-checks the fence even when everything is already there
            if n:
                try:
                    self._push(f"evidence: {n} files")
                except PushRejected as exc:
                    raise LeaseLost(f"run {fence.run_id} lost the race while publishing evidence: {exc}") from exc
                stored += n
        return stored

    def _remote_bytes(self, path: str) -> Optional[bytes]:
        """The bytes of a file as the fetched REMOTE branch head has it (read from git's object store, never from the working folder)."""
        result = subprocess.run(["git", "cat-file", "blob", f"refs/remotes/origin/{self.branch}:{path}"], cwd=self.workdir, env=self._env(), capture_output=True)
        return result.stdout if result.returncode == 0 else None

    def verify_remote_evidence(self, shas: Iterable[str]) -> List[str]:
        """Re-read every named evidence file from the branch as the REMOTE has it (fresh fetch, straight from git's objects) and check its fingerprint."""
        self.sync()
        problems = []
        for sha in sorted(set(shas)):
            data = self._remote_bytes(f"{SUBDIR}/evidence/blobs/{sha}.gz")
            if data is None:
                problems.append(f"{sha[:12]}: missing from the branch")
                continue
            try:
                if _sha(gzip.decompress(data)) != sha:
                    problems.append(f"{sha[:12]}: fingerprint mismatch")
            except OSError:
                problems.append(f"{sha[:12]}: not readable")
        return problems

    # ---- checkpoints and the verified pointer ------------------------------------------------------------------------------------------------
    def _prune_trees(self) -> None:
        keep = set()
        for record in (self.latest_checkpoint(), self._verified_checkpoint()):
            if record:
                keep |= {record["tree_sha256"], record["state_tree_sha256"]}
        trees = self.root / "trees"
        for entry in trees.glob("*") if trees.exists() else []:
            if entry.is_dir() and entry.name not in keep:
                shutil.rmtree(entry)  # older trees stay in git history

    def _verified_checkpoint(self) -> Optional[Dict[str, Any]]:
        verified = self.latest_verified()
        if not verified:
            return None
        path = self.root / "checkpoints" / f"{verified['checkpoint_version']:06d}.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    def put_checkpoint(self, fence: Fence, now: datetime, ledger_dir: Path, state_dir: Path, run_id: str, evidence_shas: Iterable[str]) -> Dict[str, Any]:
        def action() -> Dict[str, Any]:
            record = super(GitTarget, self).put_checkpoint(fence, now, ledger_dir, state_dir, run_id, evidence_shas)
            self._prune_trees()
            return record
        return self._fenced(fence, now, action, f"checkpoint by {run_id}")

    def latest_checkpoint_scope(self) -> Optional[Dict[str, Any]]:
        """The LEDGER_SCOPE.json of the ledger the latest checkpoint holds (None if there is no checkpoint or the ledger has no scope file)."""
        checkpoint = self.latest_checkpoint()
        if not checkpoint:
            return None
        path = self.root / "trees" / checkpoint["tree_sha256"] / "LEDGER_SCOPE.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    def _write_dataset(self, version: int, checkpoint_version: int, dataset_dir: Path) -> None:
        """The VERIFIED dataset at stable paths, written into the very commit that advances LATEST_VERIFIED (so it is visible if and only if verified)."""
        checkpoint = json.loads((self.root / "checkpoints" / f"{checkpoint_version:06d}.json").read_text(encoding="utf-8"))
        data = self.workdir / "data"
        quarterly = Path(dataset_dir) / "quarterly"        # the quarterly dataset (M3) travels in a sub-folder and is published beside the annual one
        for name, source in ((self.layout.annual, Path(dataset_dir)), (self.layout.ledger, self.root / "trees" / checkpoint["tree_sha256"])):
            shutil.rmtree(data / name, ignore_errors=True)
            shutil.copytree(source, data / name, ignore=(lambda directory, names: ["quarterly"] if Path(directory) == Path(dataset_dir) and name == self.layout.annual else
                                                         ["TREE.json"] if name == self.layout.ledger else []))
        if quarterly.exists():
            shutil.rmtree(data / self.layout.quarterly, ignore_errors=True)
            shutil.copytree(quarterly, data / self.layout.quarterly)
        for notice in data.glob("UNVERIFIED_*.md"):         # a bootstrap's "this seed is not yet verified" notice ends with the first verified publication
            notice.unlink()
        record = {"verified_version": version, "checkpoint_version": checkpoint_version, "ledger_tree_sha256": checkpoint["tree_sha256"],
                  "published_utc": checkpoint["published_utc"], "run_id": checkpoint["run_id"]}
        if self.layout != ledger_modes.Layout():            # a non-default layout says where its datasets are (the M2 record is unchanged)
            record["folders"] = {"ledger": self.layout.ledger, "annual": self.layout.annual, "quarterly": self.layout.quarterly if quarterly.exists() else ""}
        (data / "PUBLICATION.json").write_text(json.dumps(record, indent=1, sort_keys=True) + "\n")

    def advance_verified(self, fence: Fence, now: datetime, checkpoint_version: int, details: Dict[str, Any], dataset_dir: Optional[Path] = None) -> Dict[str, Any]:
        trailer = f"\n\nCode-Commit: {details.get('code_commit', 'unknown')}" if details else ""

        def action() -> Dict[str, Any]:
            record = super(GitTarget, self).advance_verified(fence, now, checkpoint_version, details, dataset_dir)
            self._prune_trees()
            return record
        return self._fenced(fence, now, action, f"verified v{checkpoint_version} by {fence.run_id}{trailer}")

    def restore_verified(self, fence: Fence, now: datetime, to_version: int, reason: str, snapshot_dir: Path) -> Dict[str, Any]:
        """RECOVERY from a bad publication (docs/M3_CUTOVER.md section 4). Appends a NEW verified record that points at the checkpoint of an EARLIER verified version
        `to_version`, and puts back the published `data/` exactly as it was when that version was published (`snapshot_dir` holds the branch's files at that commit,
        taken from the owner's full-history clone). Nothing is rewritten or force-pushed: it is one fenced, fast-forward commit, refused if anybody wrote in between.
        Every dataset fingerprint of the restored record is re-checked before the commit is made."""
        snapshot_dir = Path(snapshot_dir)

        def action() -> Dict[str, Any]:
            with self._locked():
                self._check(fence, now)
                current = self.latest_verified()
                old_path = self.root / "verified" / f"{to_version:06d}.json"
                if current is None or not old_path.exists() or to_version >= current["version"]:
                    raise TargetError(f"verified version {to_version} is not an earlier verified version of this branch (latest: {current and current['version']})")
                old = json.loads(old_path.read_text(encoding="utf-8"))
                checkpoint = json.loads((self.root / "checkpoints" / f"{old['checkpoint_version']:06d}.json").read_text(encoding="utf-8"))
                for key in ("tree_sha256", "state_tree_sha256"):           # the restored checkpoint's trees must be in the branch head again
                    tree = self.root / "trees" / checkpoint[key]
                    if not tree.exists():
                        source = snapshot_dir / SUBDIR / "trees" / checkpoint[key]
                        if not source.exists():
                            raise TargetCorrupt(f"the {key} tree of checkpoint {checkpoint['version']} is not in the snapshot")
                        shutil.copytree(source, tree)
                    summary = json.loads((tree / "TREE.json").read_text(encoding="utf-8"))
                    if _sha(json.dumps(summary["files"], sort_keys=True).encode("utf-8")) != checkpoint[key] or any(
                            not (tree / rel).exists() or _sha((tree / rel).read_bytes()) != meta["sha256"] for rel, meta in summary["files"].items()):
                        raise TargetCorrupt(f"the {key} tree of checkpoint {checkpoint['version']} does not match its fingerprint")
                then = json.loads((snapshot_dir / "data" / "PUBLICATION.json").read_text(encoding="utf-8"))
                then_ledger = (then.get("folders") or {}).get("ledger") or ledger_modes.Layout().ledger
                if then.get("verified_version") != to_version or then_ledger != self.layout.ledger:
                    raise TargetError(f"verified version {to_version} is a publication of ledger folder {then_ledger}, not of this branch's {self.layout.ledger} "
                                      "(for example the M2 record the M3 branch inherited): refusing to restore it")
                data = self.workdir / "data"
                shutil.rmtree(data, ignore_errors=True)
                shutil.copytree(snapshot_dir / "data", data)
                for name, want in (old.get("details", {}).get("dataset") or {}).items():
                    path = data / self.layout.quarterly / name[len("quarterly/"):] if name.startswith("quarterly/") else data / self.layout.annual / name
                    if not path.exists() or _sha(path.read_bytes()) != want:
                        raise TargetCorrupt(f"the snapshot's {name} does not match verified version {to_version}'s fingerprint: nothing restored")
                record = self._append_version("verified", {"checkpoint_version": old["checkpoint_version"], "lease_version": fence.version, "run_id": fence.run_id,
                                                           "verified_utc": _fmt(now), "details": dict(old.get("details") or {}, restored_from_version=to_version,
                                                                                                         replaced_version=current["version"], reason=reason[:300])})
                publication = json.loads((data / "PUBLICATION.json").read_text(encoding="utf-8"))
                publication.update(verified_version=record["version"], run_id=fence.run_id, restored_from_version=to_version)
                (data / "PUBLICATION.json").write_text(json.dumps(publication, indent=1, sort_keys=True) + "\n")
                self._prune_trees()
                return record
        return self._fenced(fence, now, action, f"verified v{(self._versions('verified') or [0])[-1] + 1} restores v{to_version} by {fence.run_id}: {reason[:120]}")

    def restore_checkpoint(self, checkpoint: Dict[str, Any], ledger_dir: Path, state_dir: Path) -> None:
        self.sync()
        super().restore_checkpoint(checkpoint, ledger_dir, state_dir)

    def verify_published(self) -> List[str]:
        self.sync()
        return super().verify_published()
