"""Crash-safe, journalled writes to the (append-only) ledger, with verified recovery (M2.1).

THE PROBLEM
-----------
One company capture changes several files (its facts, its filings, the shared sources and captures logs). Each single file write is atomic
(temporary file, then rename), but the SET of writes is not: a crash between two of them leaves a half-finished capture. Describing a
write as "atomic" is not enough, so every capture is a JOURNALLED TRANSACTION:

  1. PLAN     for each file, record what it looked like BEFORE (size and SHA-256) and what it will look like AFTER.
  2. PREPARE  write the journal entry durably (file flushed to disk, renamed, directory flushed) BEFORE touching any ledger file.
  3. APPLY    write each ledger file durably; before each, re-check that it still looks exactly as planned.
  4. COMMIT   write a tiny commit marker durably. A capture exists if and only if its commit marker exists.

RECOVERY (`recover`) after any interruption of the same machine
-----------------------------------------------------------------
For every journal entry with no commit marker, each file is classified by comparing it with the plan:
  PRE      exactly the planned "before" state          POST     exactly the planned "after" state
  anything else -> the whole recovery REFUSES and changes nothing (a person must look). It never guesses.
If every file is POST, the transaction is ROLLED FORWARD (the commit marker is written). Otherwise it is ROLLED BACK: each POST file is cut
back to its "before" size, but ONLY after the first `pre_size` bytes are re-hashed and proven identical to the recorded "before" checksum;
a file the transaction created is removed only after its whole content is proven to be the planned content. Bytes that belong to
earlier, committed transactions are therefore never touched, and recovery can never silently alter history.

THE HISTORY CHAIN (`verify_history`)
------------------------------------
Every committed transaction links to the previous one on each file (its "before" equals the previous "after"). `verify_history` re-hashes
every file prefix against the chain, so an edited, deleted or unjournalled change to committed records is detected.

WHAT LOCAL JOURNALS CAN AND CANNOT DO (the runner-loss problem)
---------------------------------------------------------------
On an ephemeral GitHub runner the whole disk can vanish, journal included. Journals only recover from interruptions where the files
survive ("recoverable local failure"). Complete runner loss is handled differently: the ledger is restored from the last PUBLISHED
checkpoint (`LEDGER_CHECKPOINT.json`, a derived summary of every ledger file's size and SHA-256 after each commit), and any work done after
that checkpoint is simply fetched again. `classify_state` tells the two situations apart. Publishing checkpoints (to the data branch) is a
later milestone; this module provides the checkpoint and the classification.

ONE WRITER AT A TIME
--------------------
`WriterLock` creates a lock file exclusively. A second writer on the same ledger folder is refused; a stale lock is never broken
automatically.
"""

import hashlib
import json
import os
import socket
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

import ledger
import ledger_v2

JOURNAL_DIR = "journal"
LOCK_FILE = ".writer.lock"
CHECKPOINT_FILE = "LEDGER_CHECKPOINT.json"
NOT_TRACKED = {LOCK_FILE, CHECKPOINT_FILE}

# Fault injection for tests only: called with a point name; a test can make it raise to simulate a crash there.
FAULT: Optional[Callable[[str], None]] = None


class JournalError(Exception):
    """A transaction could not be written or checked."""


class RecoveryRefused(JournalError):
    """Recovery found a file in a state it does not recognise and changed NOTHING."""


class LockHeld(JournalError):
    """Another writer holds the ledger."""


class EvidenceMissing(JournalError):
    """A capture refers to evidence that is not stored locally (or fails its fingerprint). Nothing was written."""


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _fault(point: str) -> None:
    if FAULT is not None:
        FAULT(point)


def _utc(now: Callable[[], datetime]) -> str:
    return now().strftime("%Y-%m-%dT%H:%M:%SZ")


def fsync_dir(path: Path) -> None:
    fd = os.open(str(path), os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def durable_write_bytes(path: Path, data: bytes, tag: str) -> None:
    """Write `data` to `path` so that after return it survives a crash: temp file flushed to disk, renamed, directory flushed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{tag}.tmp")
    with open(tmp, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)
    fsync_dir(path.parent)


# ---------------------------------------------------------------------------------------------------------------
# One writer at a time
# ---------------------------------------------------------------------------------------------------------------
class WriterLock:
    def __init__(self, ledger_dir: Path, run_id: str, now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self.ledger_dir, self.run_id, self.now = Path(ledger_dir), run_id, now
        self.path = self.ledger_dir / LOCK_FILE

    def __enter__(self) -> "WriterLock":
        self.ledger_dir.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                holder = json.loads(self.path.read_text(encoding="utf-8"))
            except Exception:
                holder = {"unreadable": True}
            raise LockHeld(f"the ledger is locked by another writer ({holder}); a stale lock is never broken automatically") from None
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"run_id": self.run_id, "pid": os.getpid(), "host": socket.gethostname(), "started_utc": _utc(self.now)}, handle)
            handle.flush()
            os.fsync(handle.fileno())
        return self

    def __exit__(self, *exc: Any) -> None:
        try:
            holder = json.loads(self.path.read_text(encoding="utf-8"))
            if holder.get("run_id") == self.run_id:
                self.path.unlink()
        except FileNotFoundError:
            pass


# ---------------------------------------------------------------------------------------------------------------
# Journal files
# ---------------------------------------------------------------------------------------------------------------
def _journal_dir(ledger_dir: Path) -> Path:
    return Path(ledger_dir) / JOURNAL_DIR


def _entry_path(ledger_dir: Path, txn_id: str) -> Path:
    return _journal_dir(ledger_dir) / f"{txn_id}.json"


def _marker_path(ledger_dir: Path, txn_id: str, kind: str) -> Path:
    return _journal_dir(ledger_dir) / f"{txn_id}.{kind}"  # kind: commit | rolledback


def read_entries(ledger_dir: Path) -> List[Dict[str, Any]]:
    """All journal entries in the order they were prepared."""
    directory = _journal_dir(ledger_dir)
    if not directory.exists():
        return []
    entries = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(directory.glob("*.json"))]
    return sorted(entries, key=lambda e: (e["prepared_seq"], e["txn_id"]))


def txn_status(ledger_dir: Path, txn_id: str) -> str:
    if _marker_path(ledger_dir, txn_id, "commit").exists():
        return "committed"
    if _marker_path(ledger_dir, txn_id, "rolledback").exists():
        return "rolledback"
    return "open"


def fresh_txn_id(ledger_dir: Path, base: str) -> str:
    """A transaction id that was never prepared: `base`, or `base-r2`, `base-r3`... after earlier attempts were rolled back."""
    candidate, attempt = base, 1
    while _entry_path(ledger_dir, candidate).exists():
        attempt += 1
        candidate = f"{base}-r{attempt}"
    return candidate


def is_committed(ledger_dir: Path, base: str) -> bool:
    """True if `base` (or any retry of it) was committed."""
    directory = _journal_dir(ledger_dir)
    if not directory.exists():
        return False
    return any(txn_status(ledger_dir, p.stem) == "committed" for p in directory.glob("*.json")
               if p.stem == base or p.stem.startswith(base + "-r"))


def open_transactions(ledger_dir: Path) -> List[Dict[str, Any]]:
    return [e for e in read_entries(ledger_dir) if txn_status(ledger_dir, e["txn_id"]) == "open"]


# ---------------------------------------------------------------------------------------------------------------
# Planning and applying a transaction
# ---------------------------------------------------------------------------------------------------------------
def plan_append(ledger_dir: Path, path: Path, columns: List[str], rows: List[Dict[str, Any]]) -> Tuple[Dict[str, Any], bytes]:
    """The journal description of appending `rows` to a CSV file, and the exact bytes the file will contain afterwards."""
    if path.exists():
        existing = path.read_bytes()
        if existing.split(b"\n", 1)[0].decode("utf-8") != ",".join(columns):
            raise JournalError(f"{path.name}: unexpected header (format mismatch); refusing to append")
        if existing and not existing.endswith(b"\n"):
            raise JournalError(f"{path.name}: does not end with a newline; refusing to append (run recovery or inspect the file)")
        appended = ledger_v2._csv_text(columns, rows, header=False).encode("utf-8")
        pre_exists = True
    else:
        existing, appended, pre_exists = b"", ledger_v2._csv_text(columns, rows, header=True).encode("utf-8"), False
    post = existing + appended
    op = {"path": str(Path(path).relative_to(ledger_dir)), "pre_exists": pre_exists, "pre_size": len(existing), "pre_sha256": _sha(existing),
          "appended_size": len(appended), "appended_sha256": _sha(appended), "post_size": len(post), "post_sha256": _sha(post)}
    return op, post


def run_transaction(ledger_dir: Path, txn_id: str, appends: List[Tuple[Path, List[str], List[Dict[str, Any]]]], evidence_dir: Path,
                    evidence_shas: Iterable[str], now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> Dict[str, Any]:
    """Append rows to several ledger files as ONE transaction. Returns the committed journal entry.

    Refuses (writing nothing) if any referenced evidence is missing or fails its fingerprint, if an earlier transaction is still open,
    or if a transaction with this id was ever prepared."""
    ledger_dir = Path(ledger_dir)
    evidence_shas = sorted(set(evidence_shas))
    for sha in evidence_shas:  # evidence must be stored and fingerprint-verified BEFORE the ledger may refer to it
        try:
            ledger.read_blob(evidence_dir, sha)
        except (FileNotFoundError, ValueError) as exc:
            raise EvidenceMissing(f"evidence {sha[:12]}... is not usable ({exc}); nothing was written") from exc
    if open_transactions(ledger_dir):
        raise JournalError("an earlier transaction is still open: run recovery first")
    if _entry_path(ledger_dir, txn_id).exists():
        raise JournalError(f"transaction {txn_id} was already prepared")

    ops, posts = [], []
    for path, columns, rows in appends:
        if not rows:
            continue
        op, post = plan_append(ledger_dir, Path(path), columns, rows)
        ops.append(op)
        posts.append(post)
    if not ops:
        return {}
    entries = read_entries(ledger_dir)
    entry = {"txn_id": txn_id, "prepared_seq": (entries[-1]["prepared_seq"] + 1) if entries else 1, "prepared_utc": _utc(now),
             "ops": ops, "evidence_sha256": evidence_shas}
    durable_write_bytes(_entry_path(ledger_dir, txn_id), json.dumps(entry, indent=1, sort_keys=True).encode("utf-8"), txn_id)
    _fault("after_prepare")
    for index, (op, post) in enumerate(zip(ops, posts)):
        path = ledger_dir / op["path"]
        current = path.read_bytes() if path.exists() else b""
        if (path.exists() != op["pre_exists"]) or _sha(current) != op["pre_sha256"]:
            raise JournalError(f"{op['path']} changed after the transaction was planned; stopping (recovery will roll back)")
        durable_write_bytes(path, post, txn_id)
        _fault(f"after_op:{index}")
    _fault("before_commit")
    _commit(ledger_dir, entry, how="applied", now=now)
    return entry


def _commit(ledger_dir: Path, entry: Dict[str, Any], how: str, now: Callable[[], datetime]) -> None:
    marker = {"txn_id": entry["txn_id"], "committed_utc": _utc(now), "how": how,
              "post_sha256": {op["path"]: op["post_sha256"] for op in entry["ops"]}}
    durable_write_bytes(_marker_path(ledger_dir, entry["txn_id"], "commit"), json.dumps(marker, indent=1, sort_keys=True).encode("utf-8"),
                        entry["txn_id"])
    write_checkpoint(ledger_dir, now=now)


# ---------------------------------------------------------------------------------------------------------------
# Recovery
# ---------------------------------------------------------------------------------------------------------------
def classify_op(ledger_dir: Path, op: Dict[str, Any]) -> str:
    path = ledger_dir / op["path"]
    if not path.exists():
        return "PRE" if not op["pre_exists"] else "UNKNOWN"
    data = path.read_bytes()
    if op["pre_exists"] and len(data) == op["pre_size"] and _sha(data) == op["pre_sha256"]:
        return "PRE"
    if len(data) == op["post_size"] and _sha(data) == op["post_sha256"]:
        return "POST"
    return "UNKNOWN"


def _tmp_files(ledger_dir: Path, txn_id: str) -> List[Path]:
    return [p for p in Path(ledger_dir).rglob(f"*.{txn_id}.tmp")]


def recover(ledger_dir: Path, evidence_dir: Optional[Path] = None,
            now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> List[Dict[str, Any]]:
    """Resolve every open transaction. Raises RecoveryRefused (changing nothing for that transaction) if any file is not in a state
    the journal recognises. Returns one report per transaction."""
    ledger_dir = Path(ledger_dir)
    reports = []
    for entry in open_transactions(ledger_dir):
        states = {op["path"]: classify_op(ledger_dir, op) for op in entry["ops"]}
        if "UNKNOWN" in states.values():
            bad = [p for p, s in states.items() if s == "UNKNOWN"]
            raise RecoveryRefused(f"transaction {entry['txn_id']}: {bad} is neither the planned 'before' nor the planned 'after' state; "
                                  "nothing was changed. Inspect it by hand.")
        if all(s == "POST" for s in states.values()):
            if evidence_dir is not None:
                for sha in entry["evidence_sha256"]:
                    ledger.read_blob(evidence_dir, sha)  # raises if the evidence it refers to is not usable
            _commit(ledger_dir, entry, how="rolled_forward", now=now)
            action = "rolled_forward"
        else:
            for op in entry["ops"]:
                if states[op["path"]] != "POST":
                    continue
                path = ledger_dir / op["path"]
                data = path.read_bytes()
                if op["pre_exists"]:
                    prefix = data[: op["pre_size"]]
                    if _sha(prefix) != op["pre_sha256"]:  # the committed records before this transaction must be exactly intact
                        raise RecoveryRefused(f"{op['path']}: the first {op['pre_size']} bytes no longer match the recorded checksum; "
                                              "refusing to restore anything")
                    durable_write_bytes(path, prefix, entry["txn_id"])
                else:
                    path.unlink()
                    fsync_dir(path.parent)
            durable_write_bytes(_marker_path(ledger_dir, entry["txn_id"], "rolledback"),
                                json.dumps({"txn_id": entry["txn_id"], "rolledback_utc": _utc(now), "states_found": states}, indent=1,
                                           sort_keys=True).encode("utf-8"), entry["txn_id"])
            action = "rolled_back"
        for tmp in _tmp_files(ledger_dir, entry["txn_id"]):
            tmp.unlink()
        reports.append({"txn_id": entry["txn_id"], "action": action, "states_found": states})
    return reports


# ---------------------------------------------------------------------------------------------------------------
# The history chain: committed records are never altered
# ---------------------------------------------------------------------------------------------------------------
def verify_history(ledger_dir: Path) -> List[str]:
    """Every committed transaction's 'after' prefix must still be present and unchanged, and consecutive transactions on a file must chain."""
    ledger_dir = Path(ledger_dir)
    problems: List[str] = []
    last_post: Dict[str, Tuple[int, str]] = {}
    for entry in read_entries(ledger_dir):
        if txn_status(ledger_dir, entry["txn_id"]) != "committed":
            continue
        for op in entry["ops"]:
            rel = op["path"]
            previous = last_post.get(rel)
            if previous is None:
                if op["pre_exists"] and op["pre_size"] != 0:
                    problems.append(f"{rel}: first journalled transaction {entry['txn_id']} starts from existing, un-journalled content")
            elif (op["pre_size"], op["pre_sha256"]) != previous:
                problems.append(f"{rel}: transaction {entry['txn_id']} does not continue from the previous committed state (history altered?)")
            path = ledger_dir / rel
            if not path.exists():
                problems.append(f"{rel}: committed file is missing")
            else:
                data = path.read_bytes()
                if len(data) < op["post_size"] or _sha(data[: op["post_size"]]) != op["post_sha256"]:
                    problems.append(f"{rel}: committed content of transaction {entry['txn_id']} has been altered or truncated")
            last_post[rel] = (op["post_size"], op["post_sha256"])
    explained: Dict[str, set] = {}  # sizes that an OPEN (not yet resolved) transaction accounts for; recovery handles those
    for entry in open_transactions(ledger_dir):
        for op in entry["ops"]:
            explained.setdefault(op["path"], set()).update({op["pre_size"], op["post_size"]})
    for rel, (size, _sha_value) in last_post.items():
        path = ledger_dir / rel
        if path.exists() and path.stat().st_size > size and path.stat().st_size not in explained.get(rel, set()):
            problems.append(f"{rel}: {path.stat().st_size - size} bytes exist beyond the last committed transaction (un-journalled change)")
    return problems


# ---------------------------------------------------------------------------------------------------------------
# Durable recovery checkpoints and the local-failure / runner-loss distinction
# ---------------------------------------------------------------------------------------------------------------
def _ledger_files(ledger_dir: Path) -> List[Path]:
    out = []
    for path in sorted(Path(ledger_dir).rglob("*")):
        rel = path.relative_to(ledger_dir)
        if path.is_file() and rel.parts[0] != JOURNAL_DIR and path.name not in NOT_TRACKED and not path.name.endswith(".tmp"):
            out.append(path)
    return out


def compute_checkpoint(ledger_dir: Path) -> Dict[str, Any]:
    ledger_dir = Path(ledger_dir)
    files = {}
    for path in _ledger_files(ledger_dir):
        data = path.read_bytes()
        files[str(path.relative_to(ledger_dir))] = {"size": len(data), "sha256": _sha(data)}
    committed = [e["txn_id"] for e in read_entries(ledger_dir) if txn_status(ledger_dir, e["txn_id"]) == "committed"]
    tree = _sha(json.dumps(files, sort_keys=True).encode("utf-8"))
    return {"committed_transactions": committed, "files": files, "tree_sha256": tree}


def write_checkpoint(ledger_dir: Path, now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> Dict[str, Any]:
    """A derived summary of the ledger after the latest commit; publishing it is what makes recovery from runner loss possible."""
    checkpoint = dict(compute_checkpoint(ledger_dir), written_utc=_utc(now),
                      note="derived summary: regenerate with write_checkpoint; the journal and ledger files are the record")
    durable_write_bytes(Path(ledger_dir) / CHECKPOINT_FILE, json.dumps(checkpoint, indent=1, sort_keys=True).encode("utf-8"), "ckpt")
    return checkpoint


def classify_state(ledger_dir: Path, published: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """What happened to this ledger folder?

    CLEAN                        nothing open, history verifies
    RECOVERABLE_LOCAL            open transactions whose files are all in a recognised state: run `recover`
    CORRUPT                      an open transaction with an unrecognised file state, or committed history that no longer verifies
    RUNNER_LOSS_RESTORE          (needs `published`) the local ledger is missing or empty although a published checkpoint exists
    BEHIND_OR_DIVERGED           (needs `published`) the local ledger does not contain the published checkpoint's state
    """
    ledger_dir = Path(ledger_dir)
    published_files = (published or {}).get("files", {})
    if published and (not ledger_dir.exists() or not _ledger_files(ledger_dir)) and published_files:
        return {"state": "RUNNER_LOSS_RESTORE", "detail": "no local ledger; restore it from the published checkpoint and fetch again what is newer"}
    problems = verify_history(ledger_dir)
    if problems:
        return {"state": "CORRUPT", "detail": problems[:5]}
    opened = open_transactions(ledger_dir)
    for entry in opened:
        if any(classify_op(ledger_dir, op) == "UNKNOWN" for op in entry["ops"]):
            return {"state": "CORRUPT", "detail": f"open transaction {entry['txn_id']} has an unrecognised file state"}
    if published_files:
        for rel, meta in published_files.items():
            path = ledger_dir / rel
            data = path.read_bytes() if path.exists() else b""
            if len(data) < meta["size"] or _sha(data[: meta["size"]]) != meta["sha256"]:
                return {"state": "BEHIND_OR_DIVERGED", "detail": f"{rel} does not contain the published state"}
    if opened:
        return {"state": "RECOVERABLE_LOCAL", "detail": [e["txn_id"] for e in opened]}
    return {"state": "CLEAN", "detail": ""}
