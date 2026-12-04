"""The data-only Streamlit viewer: loader safety and the app rendered headlessly (the production app.py is not involved)."""

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "data_app"))

import loader  # noqa: E402

APP = str(ROOT / "data_app" / "streamlit_app.py")


def publish(tmp_path, issues=""):
    d = tmp_path / "branch" / "data" / "annual_engineering_v1"
    d.mkdir(parents=True)
    (d / "annual.csv").write_text("cik,ticker,period_end,revenue,revenue_code,origin\n1,AAA,2025-12-31,100,SINGLE_CONCEPT,RECONSTRUCTED\n"
                                  "1,AAA,2024-12-31,90,SINGLE_CONCEPT,RECONSTRUCTED\n2,BBB,2025-12-31,5,DERIVED_FROM_STATEMENT,RECONSTRUCTED\n")
    (d / "quality.csv").write_text("cik,ticker,latest_period_end,latest_revenue,issues\n1,AAA,2025-12-31,100,\n2,BBB,2025-12-31,5,\n")
    (d / "issues.csv").write_text("cik,ticker,reason_code,detail\n" + issues)
    (d / "MANIFEST.json").write_text(json.dumps({"companies": 2, "rows": 3, "companies_with_issues": 0, "as_of_utc": "2026-11-29T23:50:00Z", "basis": "acceptance",
                                                 "code": {"code_commit": "abc1234", "source_dirty": "false"}}))
    (tmp_path / "branch" / "data" / "PUBLICATION.json").write_text(json.dumps({"verified_version": 3, "checkpoint_version": 7, "ledger_tree_sha256": "f" * 64}))
    return str(tmp_path / "branch")


def test_the_loader_reads_the_published_files_from_a_checkout(tmp_path):
    data = loader.load(publish(tmp_path))
    assert list(data["annual"]["ticker"]) == ["AAA", "AAA", "BBB"] and data["publication"]["verified_version"] == 3 and data["manifest"]["rows"] == 3


def test_regression_a_reader_expecting_m3_is_never_shown_the_inherited_m2_record_as_verified(tmp_path, monkeypatch):
    """Codex finding (2026-12-04): the bootstrapped M3 branch carries the M2 verified record (no `folders`); the loader showed it as a verified publication to anyone."""
    src = publish(tmp_path)                                                    # an M2-style record: no folders
    assert loader.load(src)["publication"]["verified_version"] == 3            # an M2 reader is unaffected
    with pytest.raises(loader.DataUnavailable, match="belongs to ledger m2, not to the expected ledger m3"):
        loader.load(src, "m3")
    record = tmp_path / "branch" / "data" / "PUBLICATION.json"
    record.write_text(json.dumps({"verified_version": 4, "folders": {"ledger": "ledger_engineering_v2", "annual": "annual_engineering_v1", "quarterly": "quarterly_engineering_v1"}}))
    assert loader.load(src, "m3")["publication"]["verified_version"] == 4
    with pytest.raises(loader.DataUnavailable, match="belongs to ledger m3"):
        loader.load(src)                                                       # and an M2 reader is not silently switched to M3
    record.write_text(json.dumps({"verified_version": 5, "folders": {"ledger": "ledger_engineering_v2", "annual": "../../etc"}}))
    with pytest.raises(loader.DataUnavailable, match="invalid dataset folder"):
        loader.load(src, "m3")
    AppTest = pytest.importorskip("streamlit.testing.v1").AppTest
    record.write_text(json.dumps({"verified_version": 3}))
    monkeypatch.setenv("DATA_SOURCE", src)
    monkeypatch.setenv("DATA_LEDGER", "m3")
    at = AppTest.from_file(APP, default_timeout=30).run()
    assert not at.exception and any("belongs to ledger m2" in e.value for e in at.error)


def test_regression_an_m3_reader_gets_nothing_when_the_publication_record_cannot_be_read(tmp_path):
    """Codex cycle 1: without PUBLICATION.json the loader still returned the shared annual folder under the requested ledger's label."""
    src = publish(tmp_path)
    (tmp_path / "branch" / "data" / "PUBLICATION.json").unlink()
    with pytest.raises(loader.DataUnavailable, match="no verified publication record"):
        loader.load(src, "m3")
    assert loader.load(src)["publication"] is None                             # an M2 reader still sees the draft, labelled NOT verified by the app


def test_a_missing_dataset_is_reported_not_guessed(tmp_path):
    with pytest.raises(loader.DataUnavailable):
        loader.load(str(tmp_path))


@pytest.mark.parametrize("url", ["http://raw.githubusercontent.com/o/r/b", "https://example.com/o/r/b", "https://raw.githubusercontent.com.evil.test/o/r/b",
                                 "file:///etc/passwd"])
def test_only_https_raw_github_is_ever_fetched(url):
    with pytest.raises(loader.DataUnavailable):
        loader.read_bytes(url, "annual.csv")


@pytest.mark.parametrize("name", ["../../../../etc/passwd", "nonexistent.csv", "annual.csv/../../x"])
def test_the_loader_reads_only_fixed_file_names(tmp_path, name):
    with pytest.raises(loader.DataUnavailable, match="not one of the published files"):
        loader.read_bytes(publish(tmp_path), name)


def test_the_app_renders_the_dataset_the_warning_and_the_company_table(tmp_path, monkeypatch):
    AppTest = pytest.importorskip("streamlit.testing.v1").AppTest
    monkeypatch.setenv("DATA_SOURCE", publish(tmp_path))
    at = AppTest.from_file(APP, default_timeout=30).run()
    assert not at.exception
    assert any("NOT for backtesting" in w.value for w in at.warning)
    assert [m.value for m in at.metric][:2] == ["2", "3"]
    assert at.selectbox[0].options == ["AAA", "BBB"]
    assert len(at.dataframe) == 2 and any("No open data-quality issues" in s.value for s in at.success)
    at.selectbox[0].select("BBB").run()
    assert not at.exception


def test_a_dataset_without_a_publication_record_is_labelled_as_not_verified(tmp_path, monkeypatch):
    AppTest = pytest.importorskip("streamlit.testing.v1").AppTest
    source = publish(tmp_path)
    (Path(source) / "data" / "PUBLICATION.json").unlink()
    monkeypatch.setenv("DATA_SOURCE", source)
    at = AppTest.from_file(APP, default_timeout=30).run()
    assert not at.exception and any("NOT A VERIFIED PUBLICATION" in e.value for e in at.error)
    monkeypatch.setenv("DATA_SOURCE", publish(tmp_path / "again"))
    at = AppTest.from_file(APP, default_timeout=30).run()
    assert not any("NOT A VERIFIED PUBLICATION" in e.value for e in at.error)


def test_the_app_shows_open_issues_prominently(tmp_path, monkeypatch):
    AppTest = pytest.importorskip("streamlit.testing.v1").AppTest
    monkeypatch.setenv("DATA_SOURCE", publish(tmp_path, issues="2,BBB,REVENUE_UNVERIFIED,x\n"))
    at = AppTest.from_file(APP, default_timeout=30).run()
    assert not at.exception and not at.success and any("Open data-quality issues" in s.value for s in at.subheader)


def test_the_app_without_a_source_or_with_a_broken_one_stops_politely(tmp_path, monkeypatch):
    AppTest = pytest.importorskip("streamlit.testing.v1").AppTest
    monkeypatch.delenv("DATA_SOURCE", raising=False)
    at = AppTest.from_file(APP, default_timeout=30).run()
    assert not at.exception and any("No data source" in i.value for i in at.info)
    monkeypatch.setenv("DATA_SOURCE", str(tmp_path / "nothing"))
    at = AppTest.from_file(APP, default_timeout=30).run()
    assert not at.exception and any("could not be read" in e.value for e in at.error)


def test_the_production_app_is_untouched_by_this_work():
    import subprocess
    changed = subprocess.run(["git", "diff", "--name-only", "d714a96", "--", "app.py", "financials.py", "sec_client.py", "dataset_loader.py"], cwd=ROOT,
                             capture_output=True, text=True).stdout.split()
    assert changed == []
