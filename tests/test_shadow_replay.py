"""The shadow replay on REAL stored evidence: the incremental pipeline finds exactly the filings that are new, and ends with the same ledger content as
a ledger seeded straight from today's data. Skipped where the real evidence or the data branch is not available."""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import shadow_replay as SR  # noqa: E402

REF = "data/m2-ledger-engineering-v1"


@pytest.mark.skipif(not (ROOT / "evidence" / "blobs").exists() or not SR.data_ref_available(REF), reason="needs the real evidence and the local data branch")
def test_the_pipeline_detects_exactly_the_new_filings_in_real_data_and_reproduces_the_seeded_ledger(tmp_path):
    result = SR.run_shadow(tmp_path, REF)
    assert result["companies"] == 100 and result["sampled"] == 25
    assert result["captured_equals_sampled"] and result["false_alarms"] == [] and result["missed"] == []
    assert result["ledgers_identical_in_content"] and result["verify_problems"] == [] and result["target_problems"] == []
    assert result["fact_versions"] == 86200 and result["filing_versions"] == 8504
    assert result["requests"] <= 140                                              # 100 filing lists + 25 captures + a few reconciliations
