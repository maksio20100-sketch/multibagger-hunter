"""scripts/m3_revenue_conflicts.py: the analysis measures the gap of a reported revenue conflict against the figure it conflicts with, and where it falls in time."""

import importlib.util
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import quarterly as QT  # noqa: E402
from test_quarterly import M, company  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("m3_revenue_conflicts", ROOT / "scripts" / "m3_revenue_conflicts.py")
RC = importlib.util.module_from_spec(spec)
spec.loader.exec_module(RC)

REV = "Revenues"
AS_OF = datetime(2030, 1, 1, tzinfo=timezone.utc)


def analysed(co):
    builder = QT.Builder(co.view(), "T1")
    return RC.analyse_company(builder, builder.build(), AS_OF)


def test_a_reported_quarter_that_disagrees_with_the_ytd_difference_is_measured_against_that_difference():
    co = company()
    y = co.years[1]
    co.q(REV, y, 1, 250 * M)
    co.q(REV, y, 2, 260 * M)                      # reported Q2
    co.ytd(REV, y, 2, 470 * M)                    # H1: the year-to-date difference says Q2 = 220
    out = analysed(co)
    cases = [c for c in out["cases"] if c["kind"] == "QUARTER_VS_YTD"]
    assert len(cases) == 1
    c = cases[0]
    assert (c["fiscal_year"], c["slot"], c["published"], c["reported_compared"], c["other_figure"]) == (2024, 2, 260 * M, 260 * M, 220 * M)
    assert c["gap"] == -40 * M and abs(c["relative_gap"] - 40 / 260) < 1e-9 and c["size"] == ">=5%" and c["mixed_filings"] and c["gap"] != 0
    assert c["recent"] is False and c["latest4"] is False                       # 2024 is not within 24 months of the 2030 as-of moment


def test_a_small_gap_goes_in_the_small_bin_and_no_conflict_means_no_case():
    co = company()
    y = co.years[1]
    co.q(REV, y, 1, 250 * M)
    co.q(REV, y, 2, 260 * M)
    co.ytd(REV, y, 2, 510 * M)                    # derived Q2 = 260: agrees exactly
    assert analysed(co)["cases"] == []
    assert RC.size_bin(0.0005) == "<0.1%" and RC.size_bin(0.005) == "0.1-1%" and RC.size_bin(0.03) == "1-5%" and RC.size_bin(0.05) == ">=5%" and RC.size_bin(1.7) == ">=5%"


def test_the_summary_counts_cases_by_window_and_size_and_names_the_latest_published_state():
    co = company()
    y = co.years[1]
    co.q(REV, y, 1, 250 * M)
    co.q(REV, y, 2, 260 * M)
    co.ytd(REV, y, 2, 470 * M)
    summary = RC.summarise({"T1": analysed(co)})
    assert summary["all"]["revenue_conflicts"]["QUARTER_VS_YTD"] == {"count": 1, "by_size": {">=5%": 1}, "mixed_filings": 1, "restated_input": 0, "original_vintage": 0, "companies": 1,
                                                                    "max_relative_gap": summary["all"]["revenue_conflicts"]["QUARTER_VS_YTD"]["max_relative_gap"]}
    assert summary["recent_24_months"]["revenue_conflicts"]["QUARTER_VS_YTD"]["count"] == 0 and summary["companies_with_a_conflict"] == 1
    assert summary["latest_published_state"]["latest_ttm_withheld_conflict"] == 0
