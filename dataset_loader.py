"""Load a small processed dataset from the repository, and prove it is intact.

A "processed dataset" is the finished output of the data pipeline: a CSV file plus
a small "manifest" (a JSON receipt) that says what the file should contain:
its SHA-256 fingerprint, row count, columns, when and from what it was built.

The Streamlit app only ever READS these files. Checking the fingerprint on every
load means a half-uploaded, edited or corrupted file is reported clearly instead
of silently showing wrong numbers.
"""

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd

# The columns the M0 dataset must have (the app refuses a file that lacks one).
REQUIRED_COLUMNS = [
    "ticker", "cik", "entity_name", "fiscal_year", "period_start", "period_end", "days", "first_filed", "filed",
    "revenue", "operating_income", "operating_cash_flow", "capex", "diluted_shares", "diluted_shares_adjusted",
    "revenue_growth", "operating_margin", "free_cash_flow", "notes",
]
SUPPORTED_SCHEMA_VERSIONS = {1}


class DatasetError(Exception):
    """The dataset is missing, malformed, or does not match its manifest."""


@dataclass
class LoadedDataset:
    frame: pd.DataFrame
    manifest: Dict[str, Any]
    csv_path: Path
    sha256: str
    size_bytes: int


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def manifest_path_for(csv_path: Path) -> Path:
    return csv_path.with_suffix(".manifest.json")


def load_verified_dataset(csv_path: Path, manifest_path: Optional[Path] = None,
                          required_columns: Optional[List[str]] = None) -> LoadedDataset:
    """Read the CSV and check it against its manifest. Raises DatasetError with a plain message."""
    csv_path = Path(csv_path)
    manifest_path = Path(manifest_path) if manifest_path else manifest_path_for(csv_path)
    required = required_columns or REQUIRED_COLUMNS

    if not csv_path.is_file():
        raise DatasetError(f"Dataset file not found: {csv_path}")
    if not manifest_path.is_file():
        raise DatasetError(f"Manifest file not found: {manifest_path}")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise DatasetError(f"Manifest is not valid JSON: {exc}") from exc

    if manifest.get("schema_version") not in SUPPORTED_SCHEMA_VERSIONS:
        raise DatasetError(f"Unsupported schema_version {manifest.get('schema_version')!r}")

    actual = sha256_file(csv_path)
    if actual != manifest.get("csv_sha256"):
        raise DatasetError("Dataset fingerprint does not match its manifest "
                           f"(file {actual[:12]}..., manifest {str(manifest.get('csv_sha256'))[:12]}...). "
                           "The file was changed, corrupted, or only partly uploaded.")

    try:
        frame = pd.read_csv(csv_path)
    except Exception as exc:
        raise DatasetError(f"Dataset could not be read as CSV: {exc}") from exc

    missing = [c for c in required if c not in frame.columns]
    if missing:
        raise DatasetError(f"Dataset is missing required columns: {', '.join(missing)}")
    if len(frame) != manifest.get("rows"):
        raise DatasetError(f"Dataset has {len(frame)} rows but its manifest says {manifest.get('rows')}")

    for column in ("period_start", "period_end", "first_filed", "filed"):
        frame[column] = pd.to_datetime(frame[column], errors="coerce")
    return LoadedDataset(frame, manifest, csv_path, actual, csv_path.stat().st_size)
