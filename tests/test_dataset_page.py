"""Regression test for the Streamlit dataset-check page: a data-only change must not be hidden by the cache.

Found while planning the "data-only push" Cloud test: the page originally keyed its cache on the CSV file
alone, so a push that changed only the manifest would keep showing the old manifest on a running server.
"""

import json
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

REPO = Path(__file__).resolve().parent.parent
pytestmark = pytest.mark.skipif(not (REPO / "data" / "processed" / "annual_m0.csv").exists(),
                                reason="processed dataset not generated yet")


def page_text(at) -> str:
    return " ".join(m.value for m in at.markdown)


def test_changing_only_the_manifest_is_picked_up_without_restarting_the_server(tmp_path):
    from streamlit.testing.v1 import AppTest

    shutil.copytree(REPO / "experiments", tmp_path / "experiments")
    shutil.copytree(REPO / "data" / "processed", tmp_path / "data" / "processed")
    manifest = tmp_path / "data" / "processed" / "annual_m0.manifest.json"

    at = AppTest.from_file(str(tmp_path / "experiments" / "m0_dataset_check.py"), default_timeout=30).run()
    assert not at.exception and at.success
    old_commit = json.loads(manifest.read_text())["code_commit"]
    assert old_commit in page_text(at)

    data = json.loads(manifest.read_text())
    data["code_commit"] = "newcommit99"  # a data-only change: the CSV itself is untouched
    manifest.write_text(json.dumps(data, indent=2) + "\n")

    at.run()  # same process, same cache: must notice the new manifest
    assert not at.exception and "newcommit99" in page_text(at)


def test_the_page_still_reports_a_damaged_csv_clearly(tmp_path):
    from streamlit.testing.v1 import AppTest

    shutil.copytree(REPO / "experiments", tmp_path / "experiments")
    shutil.copytree(REPO / "data" / "processed", tmp_path / "data" / "processed")
    csv_path = tmp_path / "data" / "processed" / "annual_m0.csv"
    csv_path.write_bytes(csv_path.read_bytes()[:-60])
    at = AppTest.from_file(str(tmp_path / "experiments" / "m0_dataset_check.py"), default_timeout=30).run()
    assert not at.exception and any("fingerprint" in e.value for e in at.error)
