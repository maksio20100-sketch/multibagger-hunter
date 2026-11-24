"""Tests for the processed-dataset loader: it must accept a good file and reject every kind of bad one."""

import json
import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import dataset_loader as dl  # noqa: E402

REPO_DATASET = Path(__file__).resolve().parent.parent / "data" / "processed" / "annual_m0.csv"


def make_dataset(tmp_path, rows=2):
    frame = pd.DataFrame({c: ["x"] * rows for c in dl.REQUIRED_COLUMNS})
    for column in ("period_start", "period_end", "first_filed", "filed"):
        frame[column] = ["2024-01-01"] * rows
    csv_path = tmp_path / "d.csv"
    frame.to_csv(csv_path, index=False, lineterminator="\n")
    manifest = {"schema_version": 1, "csv_sha256": dl.sha256_file(csv_path), "rows": rows}
    dl.manifest_path_for(csv_path).write_text(json.dumps(manifest))
    return csv_path


def test_a_good_dataset_loads_and_dates_are_parsed(tmp_path):
    loaded = dl.load_verified_dataset(make_dataset(tmp_path))
    assert len(loaded.frame) == 2 and str(loaded.frame["period_end"].iloc[0].date()) == "2024-01-01"


def test_missing_file_and_missing_manifest_are_reported(tmp_path):
    with pytest.raises(dl.DatasetError, match="not found"):
        dl.load_verified_dataset(tmp_path / "nope.csv")
    csv_path = make_dataset(tmp_path)
    dl.manifest_path_for(csv_path).unlink()
    with pytest.raises(dl.DatasetError, match="Manifest file not found"):
        dl.load_verified_dataset(csv_path)


def test_an_edited_or_truncated_file_fails_the_fingerprint_check(tmp_path):
    csv_path = make_dataset(tmp_path)
    csv_path.write_text(csv_path.read_text() + "extra,row\n")
    with pytest.raises(dl.DatasetError, match="fingerprint"):
        dl.load_verified_dataset(csv_path)
    csv_path = make_dataset(tmp_path)
    csv_path.write_bytes(csv_path.read_bytes()[:-40])  # a half-uploaded file
    with pytest.raises(dl.DatasetError, match="fingerprint"):
        dl.load_verified_dataset(csv_path)


def test_wrong_schema_missing_column_and_row_count_mismatch_are_rejected(tmp_path):
    csv_path = make_dataset(tmp_path)
    manifest = json.loads(dl.manifest_path_for(csv_path).read_text())
    for change, message in (({"schema_version": 99}, "schema_version"), ({"rows": 5}, "rows")):
        dl.manifest_path_for(csv_path).write_text(json.dumps({**manifest, **change}))
        with pytest.raises(dl.DatasetError, match=message):
            dl.load_verified_dataset(csv_path)
    dl.manifest_path_for(csv_path).write_text(json.dumps(manifest))
    with pytest.raises(dl.DatasetError, match="missing required columns"):
        dl.load_verified_dataset(csv_path, required_columns=dl.REQUIRED_COLUMNS + ["not_there"])


def test_broken_manifest_json_is_reported(tmp_path):
    csv_path = make_dataset(tmp_path)
    dl.manifest_path_for(csv_path).write_text("{not json")
    with pytest.raises(dl.DatasetError, match="valid JSON"):
        dl.load_verified_dataset(csv_path)


@pytest.mark.skipif(not REPO_DATASET.exists(), reason="processed dataset not generated yet")
def test_the_committed_m0_dataset_matches_its_manifest_and_has_no_contact_details():
    loaded = dl.load_verified_dataset(REPO_DATASET)
    assert set(loaded.frame["ticker"]) == {"AAPL", "MSFT", "NVDA", "VRT", "GOOGL"}
    assert "@" not in REPO_DATASET.read_text() and "@" not in dl.manifest_path_for(REPO_DATASET).read_text()
