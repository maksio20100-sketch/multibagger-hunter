"""Record WHICH CODE produced a result, and tell source code apart from generated data.

THE PROBLEM THIS FIXES (U14)
----------------------------
The first version of this flag asked git "is anything in the project different from the last commit?".
That is the wrong question for a data pipeline: running the pipeline itself changes files under data/
(and a build made before the commit that contains its own output always looks "dirty"). So the flag was
true even when every line of code was identical to the recorded commit.

THE RIGHT QUESTION
------------------
"Could the code that ran differ from what the recorded commit contains?" Only changes to files that
influence results count. Each changed path is therefore sorted into one of three kinds:

  source : Python files (outside tests/), GitHub workflow files, requirements files, config files.
           These decide what the pipeline does.
  data   : data/, evidence/, reports/, .sec_cache/. These are what the pipeline PRODUCES.
  other  : documentation, tests, README and everything else. They cannot change a result.

`source_dirty` is True only if a *source* path differs from the commit. The list of differing source
paths is recorded too, so the claim can be checked.
"""

import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

GENERATED_PREFIXES = ("data/", "evidence/", "reports/", ".sec_cache/")
MAX_PATHS_RECORDED = 10


def classify_path(path: str) -> str:
    """Return 'source', 'data' or 'other' for a repository-relative path."""
    p = path.replace("\\", "/")
    if p.startswith("./"):
        p = p[2:]
    if p.startswith(GENERATED_PREFIXES):
        return "data"
    if p.startswith("tests/"):
        return "other"  # a test cannot change what the pipeline produces
    name = p.rsplit("/", 1)[-1]
    if p.endswith(".py") or p.startswith(".github/"):
        return "source"
    if re.fullmatch(r"requirements.*\.txt", name):
        return "source"
    if p.endswith((".toml", ".cfg", ".ini")):  # note: '.toml.example' templates do not match
        return "source"
    return "other"


@dataclass
class Provenance:
    commit: str = "unknown"
    source_dirty: Optional[bool] = None  # None = could not be determined
    data_dirty: Optional[bool] = None
    source_dirty_paths: List[str] = field(default_factory=list)
    other_dirty_count: int = 0

    @staticmethod
    def _flag(value: Optional[bool]) -> str:
        return "unknown" if value is None else str(value).lower()

    def csv_fields(self) -> dict:
        shown = self.source_dirty_paths[:MAX_PATHS_RECORDED]
        extra = len(self.source_dirty_paths) - len(shown)
        paths = ";".join(shown) + (f";+{extra} more" if extra > 0 else "")
        return {"code_commit": self.commit, "source_dirty": self._flag(self.source_dirty),
                "data_dirty": self._flag(self.data_dirty), "source_dirty_paths": paths,
                "dirty_basis": "source_files_only"}


def parse_porcelain(output: str) -> List[str]:
    """Paths from `git status --porcelain` output (renames give the new path)."""
    paths = []
    for line in output.splitlines():
        if len(line) < 4:
            continue
        path = line[3:]
        if " -> " in path:
            path = path.split(" -> ")[-1]
        paths.append(path.strip().strip('"'))
    return paths


def summarize(commit: str, changed_paths: List[str]) -> Provenance:
    kinds = {p: classify_path(p) for p in changed_paths}
    source = sorted(p for p, k in kinds.items() if k == "source")
    return Provenance(commit=commit, source_dirty=bool(source),
                      data_dirty=any(k == "data" for k in kinds.values()),
                      source_dirty_paths=source,
                      other_dirty_count=sum(1 for k in kinds.values() if k == "other"))


def git_provenance(root: Path, run: Optional[Callable[[List[str]], str]] = None) -> Provenance:
    """Ask git about `root`. `run` is injectable so tests need no real repository."""
    def real_run(args: List[str]) -> str:
        return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=True).stdout

    run = run or real_run
    try:
        commit = run(["rev-parse", "--short", "HEAD"]).strip()
        status = run(["status", "--porcelain", "--untracked-files=all"])
    except Exception:
        return Provenance()  # git unavailable: say "unknown" instead of guessing
    return summarize(commit, parse_porcelain(status))


def environment_fingerprint() -> Dict[str, Any]:
    """Which Python and which installed packages produced a result (the "software environment" half of provenance, ARCHITECTURE U18).

    `sha256` covers the Python version and the sorted list of installed distributions with their versions; it does not include the
    machine, so the same environment gives the same fingerprint anywhere."""
    import hashlib
    import platform
    from importlib import metadata

    packages = sorted(f"{d.metadata['Name'].lower()}=={d.version}" for d in metadata.distributions() if d.metadata["Name"])
    text = platform.python_version() + "\n" + "\n".join(packages)
    return {"python": platform.python_version(), "platform": platform.platform(), "packages": len(packages),
            "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()}
