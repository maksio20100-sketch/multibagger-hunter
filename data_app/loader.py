"""Read the VERIFIED dataset that the pipeline publishes on the data branch (M2.4). Read-only: no SEC calls, no secrets, no writes.

The source is either a local folder (tests, or a checkout of the data branch) or the branch's raw files over HTTPS. Only the fixed set of published
file names is ever read, only from raw.githubusercontent.com, with a timeout and a size cap.
"""

import io
import json
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import urlparse

import pandas as pd

ANNUAL, QUALITY, ISSUES, MANIFEST = "annual.csv", "quality.csv", "issues.csv", "MANIFEST.json"
PUBLICATION = "PUBLICATION.json"
ALLOWED_HOSTS = ("raw.githubusercontent.com",)
MAX_BYTES = 25_000_000
TIMEOUT = 20


class DataUnavailable(Exception):
    pass


def _fetch_url(url: str) -> bytes:
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.hostname not in ALLOWED_HOSTS:
        raise DataUnavailable(f"refusing to read {parsed.hostname!r}: only https://{ALLOWED_HOSTS[0]} is allowed")
    import requests
    try:
        response = requests.get(url, timeout=TIMEOUT, stream=True)
    except requests.RequestException as exc:
        raise DataUnavailable(f"could not reach the data branch: {exc.__class__.__name__}") from exc
    if response.status_code != 200:
        raise DataUnavailable(f"the data branch answered HTTP {response.status_code} for {Path(parsed.path).name}")
    content = response.raw.read(MAX_BYTES + 1, decode_content=True)
    if len(content) > MAX_BYTES:
        raise DataUnavailable("the file is larger than the size limit")
    return content


ALLOWED_NAMES = (ANNUAL, QUALITY, ISSUES, MANIFEST, PUBLICATION)


def read_bytes(source: str, name: str, subdir: str = "data/annual_engineering_v1") -> bytes:
    """`source` is a local folder (the branch checkout root) or the raw base URL of the branch, e.g. https://raw.githubusercontent.com/OWNER/REPO/BRANCH"""
    if name not in ALLOWED_NAMES:
        raise DataUnavailable(f"{name!r} is not one of the published files")
    relative = f"data/{name}" if name == PUBLICATION else f"{subdir}/{name}"
    if source.startswith("https://"):
        return _fetch_url(f"{source.rstrip('/')}/{relative}")
    path = Path(source) / relative
    if not path.exists():
        raise DataUnavailable(f"{name} is not published at {source}")
    return path.read_bytes()


# Which ledger a verified publication belongs to, from its PUBLICATION.json: the M2 record has no `folders` (it predates them); every other ledger names its folders.
LEDGER_FOLDERS = {"ledger_engineering_v1": "m2", "ledger_engineering_v2": "m3"}
DEFAULT_ANNUAL_DIR = "data/annual_engineering_v1"


def publication_ledger(publication: Dict[str, Any]) -> str:
    folders = publication.get("folders")
    if not folders:
        return "m2"
    return LEDGER_FOLDERS.get(str(folders.get("ledger", "")), "unknown")


def load(source: str, expected_ledger: str = "m2") -> Dict[str, Any]:
    """Read the verified dataset of the EXPECTED ledger (m2 or m3). A branch whose verified record belongs to another ledger is refused: the bootstrapped M3 branch
    carries the inherited M2 record until its first M3 publication, and showing that as "verified" to an M3 reader would mislabel M2 data (Codex review 2026-12-04)."""
    expected = (expected_ledger or "m2").strip().lower()
    publication: Optional[Dict[str, Any]]
    try:
        publication = json.loads(read_bytes(source, PUBLICATION))
    except DataUnavailable:
        publication = None
    subdir = DEFAULT_ANNUAL_DIR
    if publication is None and expected != "m2":
        # without a publication record the ledger cannot be established: an M3 reader must never be shown an unattributed (possibly M2) dataset
        raise DataUnavailable(f"no verified publication record could be read, so this cannot be shown as ledger {expected}'s data")
    if publication is not None:
        found = publication_ledger(publication)
        if found != expected:
            raise DataUnavailable(f"this branch's verified publication (v{publication.get('verified_version', '?')}) belongs to ledger {found}, not to the expected ledger "
                                  f"{expected}; nothing is shown (set DATA_LEDGER if you meant {found})")
        annual_folder = str((publication.get("folders") or {}).get("annual") or "")
        if annual_folder:
            if "/" in annual_folder or ".." in annual_folder:
                raise DataUnavailable("the publication names an invalid dataset folder")
            subdir = f"data/{annual_folder}"
    csvs = {n: pd.read_csv(io.BytesIO(read_bytes(source, n, subdir)), dtype=str, keep_default_na=False) for n in (ANNUAL, QUALITY, ISSUES)}
    manifest = json.loads(read_bytes(source, MANIFEST, subdir))
    return {"annual": csvs[ANNUAL], "quality": csvs[QUALITY], "issues": csvs[ISSUES], "manifest": manifest, "publication": publication, "ledger": expected}
