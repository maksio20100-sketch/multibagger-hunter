"""Tests for the code-provenance flag (U14): modified SOURCE CODE must be told apart from modified GENERATED DATA."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import provenance as pv  # noqa: E402


@pytest.mark.parametrize("path,kind", [
    ("financials.py", "source"), ("scripts/snapshot_ledger.py", "source"), ("experiments/m0_dataset_check.py", "source"),
    (".github/workflows/m0-sec-spike.yml", "source"), ("requirements.txt", "source"), ("requirements-dev.txt", "source"),
    (".streamlit/config.toml", "source"),
    ("data/ledger_v2/captures.csv", "data"), ("data/processed/annual_m0.csv", "data"), ("evidence/blobs/ab.gz", "data"),
    ("reports/verification_report.md", "data"), (".sec_cache/companyfacts/AAPL.json", "data"),
    ("docs/ARCHITECTURE.md", "other"), ("README.md", "other"), ("tests/test_ledger.py", "other"),
    (".streamlit/secrets.toml.example", "other"), (".gitignore", "other"), ("./ledger.py", "source"),
])
def test_paths_are_sorted_into_source_data_or_other(path, kind):
    assert pv.classify_path(path) == kind


def test_REGRESSION_changes_to_generated_data_alone_do_not_make_the_code_dirty():
    # The original bug: running the pipeline changed data/ files, and the flag then claimed the CODE was modified.
    prov = pv.summarize("8c20adb", ["data/ledger/facts/CIK0000320193.csv", "data/processed/annual_m0.manifest.json",
                                    "evidence/blobs/abc.gz"])
    assert prov.source_dirty is False and prov.data_dirty is True and prov.source_dirty_paths == []


def test_a_modified_source_file_makes_the_code_dirty_and_is_named():
    prov = pv.summarize("8c20adb", ["ledger_v2.py", "data/ledger_v2/events.csv", "docs/ARCHITECTURE.md"])
    assert prov.source_dirty is True and prov.source_dirty_paths == ["ledger_v2.py"] and prov.data_dirty is True


def test_documentation_and_tests_cannot_change_a_result_so_they_do_not_count():
    prov = pv.summarize("8c20adb", ["docs/M0_EXPERIMENTS.md", "tests/test_ledger_v2.py", "README.md"])
    assert prov.source_dirty is False and prov.data_dirty is False and prov.other_dirty_count == 3


def test_a_clean_tree_is_clean():
    prov = pv.summarize("8c20adb", [])
    assert (prov.source_dirty, prov.data_dirty, prov.source_dirty_paths) == (False, False, [])


def test_a_new_untracked_source_file_counts_as_modified_source():
    assert pv.summarize("abc", ["brand_new_module.py"]).source_dirty is True


def test_porcelain_parsing_handles_modified_untracked_and_renamed_files():
    output = " M financials.py\n?? scripts/new.py\nR  old_name.py -> new_name.py\n M data/ledger/sources.csv\n"
    assert pv.parse_porcelain(output) == ["financials.py", "scripts/new.py", "new_name.py", "data/ledger/sources.csv"]


def test_git_provenance_uses_the_git_output_end_to_end():
    def fake_git(args):
        return "8c20adb\n" if args[0] == "rev-parse" else " M data/ledger_v2/captures.csv\n M ledger_v2.py\n"
    prov = pv.git_provenance(Path("."), run=fake_git)
    assert prov.commit == "8c20adb" and prov.source_dirty and prov.source_dirty_paths == ["ledger_v2.py"]


def test_when_git_is_unavailable_the_flag_says_unknown_instead_of_guessing():
    def broken(args):
        raise OSError("no git here")
    prov = pv.git_provenance(Path("."), run=broken)
    fields = prov.csv_fields()
    assert prov.source_dirty is None and fields["source_dirty"] == "unknown" and fields["data_dirty"] == "unknown"


def test_the_recorded_path_list_is_capped_but_says_how_many_were_left_out():
    paths = [f"module_{i:02d}.py" for i in range(15)]
    fields = pv.summarize("abc", paths).csv_fields()
    assert fields["source_dirty_paths"].count(";") == pv.MAX_PATHS_RECORDED  # 10 names + the "+5 more" note
    assert fields["source_dirty_paths"].endswith(";+5 more")


def test_csv_fields_state_what_the_flag_means():
    fields = pv.summarize("abc1234", ["data/x.csv"]).csv_fields()
    assert fields == {"code_commit": "abc1234", "source_dirty": "false", "data_dirty": "true",
                      "source_dirty_paths": "", "dirty_basis": "source_files_only"}
