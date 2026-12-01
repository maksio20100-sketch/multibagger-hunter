"""The independent verification scripts on main: they compile, use only the standard library, and the M2 copies are byte-identical to the audited ones on the data branch."""

import ast
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = sorted((ROOT / "verification").glob("m*_independent_*.py"))
AUDITED = {"m2_1_independent_ledger_check.py": "m2_1/independent_ledger_check.py", "m2_2_independent_pipeline_check.py": "m2_2/independent_pipeline_check.py",
           "m2_3_independent_annual_check.py": "m2_3/independent_annual_check.py", "m2_5_independent_remote_check.py": "m2_5/independent_remote_check.py"}
PROJECT_MODULES = {p.stem for p in ROOT.glob("*.py")} | {"annual_dataset", "annual_extract", "pipeline_engine", "git_target", "sec_client", "ledger", "financials"}


def test_the_expected_scripts_exist():
    assert set(AUDITED) <= {p.name for p in SCRIPTS}


@pytest.mark.parametrize("path", SCRIPTS, ids=lambda p: p.name)
def test_each_script_compiles_and_imports_only_the_standard_library(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert imported, path.name
    assert imported <= set(sys.stdlib_module_names if hasattr(sys, "stdlib_module_names") else imported), imported
    assert not (imported & PROJECT_MODULES), f"{path.name} imports project code: {imported & PROJECT_MODULES}"
    assert ast.get_docstring(tree) and "standard library" in ast.get_docstring(tree).lower()


@pytest.mark.parametrize("name", sorted(AUDITED))
def test_the_copies_on_main_are_byte_identical_to_the_audited_copies_on_the_data_branch(name):
    ref = "data/m2-ledger-engineering-v1"
    if subprocess.run(["git", "rev-parse", "--verify", "--quiet", ref], cwd=ROOT, capture_output=True).returncode:
        pytest.skip("data branch not available")
    shown = subprocess.run(["git", "show", f"{ref}:data/pipeline_verification/{AUDITED[name]}"], cwd=ROOT, capture_output=True)
    if shown.returncode:
        pytest.skip("audited copy not on this checkout's data branch")
    assert (ROOT / "verification" / name).read_bytes() == shown.stdout
