"""Where a pipeline run PUBLISHES its durable state, with a fenced writer lease (M2.2).

A GitHub runner's disk disappears after every run, so anything not published is lost if the runner dies. A "publish target" holds, durably:
  * the EVIDENCE (content-addressed raw SEC bytes),
  * LEDGER TREES (a full copy of the ledger files) with CHECKPOINTS pointing at them (recovery points: they may describe partial state),
  * the LATEST_VERIFIED pointer (only ever advanced through the verification gate; it never points at an unpublished checkpoint),
  * the writer LEASE.
`LocalDirTarget` is the implementation used now (a folder). The planned git-branch target uses the same interface: its commit-with-expected-parent
(a fast-forward-only push) is the atomic compare-and-swap that the folder version simulates with exclusive file creation and a file lock.

FENCING (why an expired writer can never publish)
-------------------------------------------------
Every lease has a VERSION. Acquiring, renewing, releasing and taking over each create the next version, exclusively. A writer receives a `Fence` (its
version and run id). EVERY mutating call re-reads the CURRENT lease under the target's lock and refuses unless
    the current version == the fence's version, it is held by this run, and it has not expired at the call's time.
So a writer whose lease lapsed, or who was replaced by a takeover (a higher version now exists), is refused at its next publish, including after it
"resumes" from a pause. Holding the lease at the start of a run is never enough: the CURRENT version is checked at each publication.

TAKEOVER of an expired lease is automatic but only after the target itself verifies clean (latest checkpoint's tree intact, every evidence file it
needs present and fingerprint-correct, the verified pointer referring to a real checkpoint). If that fails, nothing is taken over and a person must look.
"""

import fcntl
import gzip
import hashlib
import json
import os
import shutil
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional

import ledger
import ledger_journal as J

TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


class TargetError(Exception):
    pass


class LeaseHeld(TargetError):
    """Another writer holds a live lease."""


class LeaseLost(TargetError):
    """This writer no longer holds the CURRENT lease (expired, released, or replaced by a newer version)."""


class TakeoverRefused(TargetError):
    """The lease is expired but the published state did not verify clean: nothing was taken over."""


class TargetCorrupt(TargetError):
    pass


@dataclass(frozen=True)
class Fence:
    version: int
    run_id: str


def _parse(text: str) -> datetime:
    return datetime.strptime(text, TIME_FORMAT).replace(tzinfo=timezone.utc)


def _fmt(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime(TIME_FORMAT)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _create_exclusive(path: Path, data: bytes) -> bool:
    """Create `path` with `data` only if it does not exist (the compare-and-swap primitive). Durable. False if it already existed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return False
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    J.fsync_dir(path.parent)
    return True


class LocalDirTarget:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock_path = self.root / "target.lock"

    # ---- locking -----------------------------------------------------------------------------------------------------------------------
    class _Locked:
        def __init__(self, path: Path):
            self.path = path

        def __enter__(self):
            self.handle = open(self.path, "a+")
            fcntl.flock(self.handle, fcntl.LOCK_EX)
            return self

        def __exit__(self, *exc):
            fcntl.flock(self.handle, fcntl.LOCK_UN)
            self.handle.close()

    def _locked(self) -> "LocalDirTarget._Locked":
        return LocalDirTarget._Locked(self._lock_path)

    # ---- versioned write-once records ----------------------------------------------------------------------------------------------------
    def _versions(self, folder: str) -> List[int]:
        directory = self.root / folder
        return sorted(int(p.stem) for p in directory.glob("*.json")) if directory.exists() else []

    def _latest(self, folder: str) -> Optional[Dict[str, Any]]:
        versions = self._versions(folder)
        return json.loads((self.root / folder / f"{versions[-1]:06d}.json").read_text(encoding="utf-8")) if versions else None

    def _append_version(self, folder: str, record: Dict[str, Any]) -> Dict[str, Any]:
        version = (self._versions(folder) or [0])[-1] + 1
        record = dict(record, version=version)
        if not _create_exclusive(self.root / folder / f"{version:06d}.json", json.dumps(record, indent=1, sort_keys=True).encode("utf-8")):
            raise TargetError(f"{folder} version {version} already exists (a concurrent writer won)")
        return record

    # ---- lease -------------------------------------------------------------------------------------------------------------------------
    def current_lease(self) -> Optional[Dict[str, Any]]:
        return self._latest("lease")

    def _live(self, lease: Optional[Dict[str, Any]], now: datetime) -> bool:
        return bool(lease) and lease["state"] == "held" and _parse(lease["expires_utc"]) > now

    def acquire(self, run_id: str, now: datetime, ttl: timedelta) -> Fence:
        with self._locked():
            lease = self.current_lease()
            if self._live(lease, now):
                raise LeaseHeld(f"lease version {lease['version']} is held by {lease['holder']} until {lease['expires_utc']}")
            if lease and lease["state"] == "held":
                raise LeaseHeld("the lease is EXPIRED but was never released: use takeover (it verifies the published state first)")
            record = self._append_version("lease", {"holder": run_id, "state": "held", "acquired_utc": _fmt(now),
                                                    "expires_utc": _fmt(now + ttl), "takeover_of": None})
            return Fence(record["version"], run_id)

    def takeover(self, run_id: str, now: datetime, ttl: timedelta) -> Fence:
        with self._locked():
            lease = self.current_lease()
            if not lease or lease["state"] != "held":
                raise TargetError("there is nothing to take over: acquire the lease instead")
            if self._live(lease, now):
                raise LeaseHeld(f"lease version {lease['version']} is still live until {lease['expires_utc']}")
            problems = self.verify_published()
            if problems:
                raise TakeoverRefused("the published state did not verify clean, nothing was taken over: " + "; ".join(problems[:3]))
            record = self._append_version("lease", {"holder": run_id, "state": "held", "acquired_utc": _fmt(now),
                                                    "expires_utc": _fmt(now + ttl), "takeover_of": lease["version"]})
            return Fence(record["version"], run_id)

    def acquire_or_takeover(self, run_id: str, now: datetime, ttl: timedelta) -> Fence:
        lease = self.current_lease()
        if lease and lease["state"] == "held" and not self._live(lease, now):
            return self.takeover(run_id, now, ttl)
        return self.acquire(run_id, now, ttl)

    def _check(self, fence: Fence, now: datetime) -> None:
        """Called under the lock before EVERY mutation: the fence must be the CURRENT, live lease."""
        lease = self.current_lease()
        if not lease or lease["version"] != fence.version or lease["holder"] != fence.run_id or lease["state"] != "held":
            raise LeaseLost(f"run {fence.run_id} holds lease version {fence.version}, but the current lease is "
                            f"{None if not lease else (lease['version'], lease['holder'], lease['state'])}")
        if _parse(lease["expires_utc"]) <= now:
            raise LeaseLost(f"lease version {fence.version} expired at {lease['expires_utc']}")

    def assert_fence(self, fence: Fence, now: datetime) -> None:
        with self._locked():
            self._check(fence, now)

    def renew(self, fence: Fence, now: datetime, ttl: timedelta) -> Fence:
        with self._locked():
            self._check(fence, now)
            record = self._append_version("lease", {"holder": fence.run_id, "state": "held", "acquired_utc": _fmt(now),
                                                    "expires_utc": _fmt(now + ttl), "takeover_of": None, "renewal_of": fence.version})
            return Fence(record["version"], fence.run_id)

    def release(self, fence: Fence, now: datetime) -> None:
        with self._locked():
            self._check(fence, now)
            self._append_version("lease", {"holder": fence.run_id, "state": "released", "acquired_utc": _fmt(now),
                                           "expires_utc": _fmt(now), "takeover_of": None})

    # ---- evidence ------------------------------------------------------------------------------------------------------------------------
    def _blob(self, sha: str) -> Path:
        return self.root / "evidence" / "blobs" / f"{sha}.gz"

    def has_evidence(self, sha: str) -> bool:
        return self._blob(sha).exists()

    def put_evidence(self, fence: Fence, now: datetime, evidence_dir: Path, shas: Iterable[str]) -> int:
        """Copy evidence to the target and VERIFY each copy by re-reading it from the target. Returns how many were newly stored."""
        stored = 0
        with self._locked():
            self._check(fence, now)
            for sha in sorted(set(shas)):
                if self._blob(sha).exists():
                    continue
                content = ledger.read_blob(evidence_dir, sha)  # the local copy must itself be intact
                path = self._blob(sha)
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_suffix(".tmp")
                with open(tmp, "wb") as handle:
                    handle.write(ledger.compress(content))
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(tmp, path)
                J.fsync_dir(path.parent)
                if _sha(gzip.decompress(path.read_bytes())) != sha:  # verified at the target, not just written
                    path.unlink()
                    raise TargetCorrupt(f"evidence {sha[:12]}... did not verify after being stored at the target")
                stored += 1
        return stored

    def get_evidence(self, sha: str, evidence_dir: Path) -> None:
        content = gzip.decompress(self._blob(sha).read_bytes())
        if _sha(content) != sha:
            raise TargetCorrupt(f"evidence {sha[:12]}... at the target fails its fingerprint")
        ledger.store_blob(evidence_dir, content)

    # ---- checkpoints and the verified pointer -----------------------------------------------------------------------------------------------------
    def latest_checkpoint(self) -> Optional[Dict[str, Any]]:
        return self._latest("checkpoints")

    def latest_verified(self) -> Optional[Dict[str, Any]]:
        return self._latest("verified")

    @staticmethod
    def _dir_summary(directory: Path) -> Dict[str, Any]:
        files = {}
        for path in sorted(Path(directory).rglob("*")):
            if path.is_file() and not path.name.endswith(".tmp"):
                data = path.read_bytes()
                files[str(path.relative_to(directory))] = {"size": len(data), "sha256": _sha(data)}
        return {"files": files, "tree_sha256": _sha(json.dumps(files, sort_keys=True).encode("utf-8"))}

    def _put_tree(self, source: Path, summary: Dict[str, Any], extra_dirs: Iterable[str] = ()) -> None:
        tree = self.root / "trees" / summary["tree_sha256"]
        if tree.exists():
            return
        tmp = self.root / "trees" / f".{summary['tree_sha256']}.tmp"
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir(parents=True)
        for rel in summary["files"]:
            destination = tmp / rel
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(Path(source) / rel, destination)
        for name in extra_dirs:  # e.g. the ledger journal, which is not part of the fingerprinted file set
            directory = Path(source) / name
            for entry in directory.glob("*") if directory.exists() else []:
                (tmp / name).mkdir(parents=True, exist_ok=True)
                shutil.copyfile(entry, tmp / name / entry.name)
        (tmp / "TREE.json").write_text(json.dumps(summary, sort_keys=True), encoding="utf-8")
        os.replace(tmp, tree)

    def put_checkpoint(self, fence: Fence, now: datetime, ledger_dir: Path, state_dir: Path, run_id: str,
                       evidence_shas: Iterable[str]) -> Dict[str, Any]:
        """Publish a recovery point: full copies of the ledger and of the pipeline state, then a checkpoint record that names both.
        Every evidence file it refers to must ALREADY be at the target: evidence is published BEFORE the ledger that refers to it."""
        shas = sorted(set(evidence_shas))
        with self._locked():
            self._check(fence, now)
            missing = [s for s in shas if not self.has_evidence(s)]
            if missing:
                raise TargetError(f"{len(missing)} evidence files are not at the target yet; evidence is published BEFORE the ledger that refers to it")
            ledger_summary = J.compute_checkpoint(ledger_dir)
            state_summary = self._dir_summary(state_dir)
            self._put_tree(Path(ledger_dir), ledger_summary, extra_dirs=(J.JOURNAL_DIR,))
            self._put_tree(Path(state_dir), state_summary)
            return self._append_version("checkpoints", {"tree_sha256": ledger_summary["tree_sha256"], "state_tree_sha256": state_summary["tree_sha256"],
                                                       "lease_version": fence.version, "run_id": run_id, "published_utc": _fmt(now),
                                                       "evidence_sha256": shas,
                                                       "committed_transactions": len(ledger_summary["committed_transactions"])})

    def _write_dataset(self, version: int, checkpoint_version: int, dataset_dir: Path) -> None:
        """Publish the human-readable dataset that belongs to a verified version. Here: a versioned folder written BEFORE the pointer record, so a
        reader that follows LATEST_VERIFIED never sees a half-written dataset (an unreferenced folder from a crash is harmless garbage)."""
        destination = self.root / "published" / f"{version:06d}"
        tmp = self.root / "published" / f".{version:06d}.tmp"
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(dataset_dir, tmp)
        shutil.rmtree(destination, ignore_errors=True)
        os.replace(tmp, destination)

    def advance_verified(self, fence: Fence, now: datetime, checkpoint_version: int, details: Dict[str, Any],
                         dataset_dir: Optional[Path] = None) -> Dict[str, Any]:
        """Move LATEST_VERIFIED to an already published checkpoint (together with its dataset, if given). Re-checks the CURRENT lease version at
        the moment of the write."""
        with self._locked():
            self._check(fence, now)
            checkpoint_path = self.root / "checkpoints" / f"{checkpoint_version:06d}.json"
            if not checkpoint_path.exists():
                raise TargetError("LATEST_VERIFIED can only point at a published checkpoint")
            if dataset_dir is not None:
                self._write_dataset((self._versions("verified") or [0])[-1] + 1, checkpoint_version, Path(dataset_dir))
            return self._append_version("verified", {"checkpoint_version": checkpoint_version, "lease_version": fence.version,
                                                    "run_id": fence.run_id, "verified_utc": _fmt(now), "details": details})

    def restore_checkpoint(self, checkpoint: Dict[str, Any], ledger_dir: Path, state_dir: Path) -> None:
        """Rebuild the ledger and the pipeline state from a published checkpoint (runner loss). Refuses a tree that does not match its fingerprint."""
        for key, destination, check in (("tree_sha256", Path(ledger_dir), lambda d: J.compute_checkpoint(d)["tree_sha256"]),
                                        ("state_tree_sha256", Path(state_dir), lambda d: self._dir_summary(d)["tree_sha256"])):
            tree = self.root / "trees" / checkpoint[key]
            if not tree.exists():
                raise TargetCorrupt(f"the checkpoint's {key} tree is missing from the target")
            shutil.rmtree(destination, ignore_errors=True)
            shutil.copytree(tree, destination)
            (destination / "TREE.json").unlink()
            if check(destination) != checkpoint[key]:
                shutil.rmtree(destination, ignore_errors=True)
                raise TargetCorrupt(f"the restored {key} does not match the checkpoint fingerprint")

    # ---- verification of what is published -----------------------------------------------------------------------------------------------------
    def verify_published(self) -> List[str]:
        problems: List[str] = []
        checkpoint = self.latest_checkpoint()
        if checkpoint:
            for key in ("tree_sha256", "state_tree_sha256"):
                tree = self.root / "trees" / checkpoint[key]
                if not tree.exists():
                    problems.append(f"latest checkpoint's {key} tree is missing")
                    continue
                summary = json.loads((tree / "TREE.json").read_text(encoding="utf-8"))
                for rel, meta in summary["files"].items():
                    path = tree / rel
                    if not path.exists() or _sha(path.read_bytes()) != meta["sha256"]:
                        problems.append(f"{key} file {rel} does not match its fingerprint")
            for sha in checkpoint["evidence_sha256"]:
                try:
                    if not self.has_evidence(sha):
                        problems.append(f"evidence {sha[:12]}... is missing at the target")
                    elif _sha(gzip.decompress(self._blob(sha).read_bytes())) != sha:
                        problems.append(f"evidence {sha[:12]}... fails its fingerprint at the target")
                except Exception as exc:
                    problems.append(f"evidence {sha[:12]}...: {exc}")
        verified = self.latest_verified()
        if verified and not (self.root / "checkpoints" / f"{verified['checkpoint_version']:06d}.json").exists():
            problems.append("LATEST_VERIFIED refers to a checkpoint that does not exist")
        return problems[:20]
