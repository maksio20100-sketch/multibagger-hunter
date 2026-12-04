"""The INDEPENDENT quarterly checker (verification/m3_independent_quarterly_check.py) on a real, small M3 build: it passes the clean build and fails every planted
defect, including the ones Codex found on 2026-12-04 (an empty or partial dataset whose manifest was recomputed to match, a dropped company or row, a statement value
that is not on the statement, a TTM agreement label whose quarters do not add up)."""

import csv
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import m3_metrics  # noqa: E402
from test_pipeline_cloud import Cloud, with_quarters  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
CHECKER = ROOT / "verification" / "m3_independent_quarterly_check.py"


@pytest.fixture(scope="module")
def build(tmp_path_factory):
    """One gated M3 run; the verifier hook keeps a copy of exactly what the checker would see (ledger, evidence, quarterly dataset)."""
    tmp = tmp_path_factory.mktemp("m3check")
    cloud = Cloud(tmp)
    with_quarters(cloud)
    for cik in cloud.env.ciks:                                       # balance-sheet values (instants), so instant rows are published and traced too
        for slot, end, filed in ((1, "2026-03-31", "2026-05-05"), (2, "2026-06-30", "2026-08-05"), (3, "2026-09-30", "2026-11-05")):
            cloud.env.world.add_fact(cik, f"Q{slot}-{cik}", "Assets", 5000.0 + 10 * slot + cik % 7, start=None, end=end, form="10-Q", filed=filed)
    kept = {}

    def keep(ctx, dataset_dir):
        for name, src in (("ledger", ctx.ledger_dir), ("evidence", ctx.evidence_dir), ("quarterly", Path(dataset_dir) / "quarterly")):
            shutil.copytree(src, tmp / "kept" / name)
        return [], []
    r = cloud.run(quarterly_policy_path=cloud.qpolicy, scope=m3_metrics.M3, dataset_verifier=keep)
    assert r.gate_passed, r.gate_reasons
    return tmp / "kept"


def check(kept, tmp_path, plant=None):
    work = tmp_path / "w"
    shutil.copytree(kept, work)
    if plant:
        plant(work / "quarterly", work)
    proc = subprocess.run([sys.executable, "-I", str(CHECKER), str(work / "ledger"), str(work / "evidence"), str(work / "quarterly")], capture_output=True, text=True)
    report = json.loads(proc.stdout)
    return proc.returncode, report["problems"]


def rows(path):
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def write(path, data, columns=None):
    columns = columns or (list(data[0].keys()) if data else next(csv.reader(open(path, encoding="utf-8"))))
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, columns, lineterminator="\n")
        w.writeheader()
        w.writerows(data)


def rehash(out):
    """The attacker's (or the buggy builder's) move: recompute the manifest so its fingerprints match whatever the files now hold."""
    m = json.loads((out / "MANIFEST.json").read_text())
    m["outputs"] = {n: hashlib.sha256((out / n).read_bytes()).hexdigest() for n in m["outputs"] if (out / n).exists()}
    (out / "MANIFEST.json").write_text(json.dumps(m, indent=1, sort_keys=True) + "\n")


def test_the_clean_build_passes(build, tmp_path):
    code, problems = check(build, tmp_path)
    assert code == 0 and problems == []


def test_regression_header_only_tables_with_a_matching_manifest_fail(build, tmp_path):
    """Codex's reproduction: empty tables, hashes recomputed, the manifest still claiming every company. The old checker iterated zero rows and passed."""
    def plant(out, _):
        for name in ("quarterly.csv", "ttm.csv", "freshness.csv", "unreliable_inputs.csv"):
            write(out / name, [], next(csv.reader(open(out / name, encoding="utf-8"))))
        rehash(out)
    code, problems = check(build, tmp_path, plant)
    assert code == 1 and any("completeness" in p for p in problems)


def test_regression_a_dropped_company_fails(build, tmp_path):
    def plant(out, _):
        gone = rows(out / "quarterly.csv")[0]["cik"]
        for name in ("quarterly.csv", "ttm.csv", "freshness.csv"):
            write(out / name, [r for r in rows(out / name) if r["cik"] != gone], next(csv.reader(open(out / name, encoding="utf-8"))))
        m = json.loads((out / "MANIFEST.json").read_text())
        m["quarterly_rows"], m["ttm_rows"], m["companies"] = len(rows(out / "quarterly.csv")), len(rows(out / "ttm.csv")), m["companies"] - 1
        (out / "MANIFEST.json").write_text(json.dumps(m))
        rehash(out)
    code, problems = check(build, tmp_path, plant)
    assert code == 1 and any("has raw documents in the ledger but no rows" in p for p in problems)


def test_regression_a_dropped_row_of_one_metric_fails(build, tmp_path):
    def plant(out, _):
        q = rows(out / "quarterly.csv")
        victim = next(i for i, r in enumerate(q) if r["metric"] == "net_income" and r["fiscal_year_end"])
        del q[victim]
        write(out / "quarterly.csv", q)
        m = json.loads((out / "MANIFEST.json").read_text())
        m["quarterly_rows"] = len(q)
        (out / "MANIFEST.json").write_text(json.dumps(m))
        rehash(out)
    code, problems = check(build, tmp_path, plant)
    assert code == 1 and any("do not share one set of fiscal slots" in p for p in problems)


def test_regression_a_recent_quarter_that_disappeared_fails(build, tmp_path):
    """Codex's freshness finding at the checker's end: a recent 10-Q's period vanished from every metric (as when two report dates compete for one quarter)."""
    def plant(out, _):
        q = rows(out / "quarterly.csv")
        latest = max(r["period_end"] for r in q if r["fiscal_year_end"] and r["fiscal_quarter"] != "4" and r["period_end"])
        cik = next(r["cik"] for r in q if r["period_end"] == latest)
        slot = next((r["fiscal_year_end"], r["fiscal_quarter"]) for r in q if r["cik"] == cik and r["period_end"] == latest and r["fiscal_year_end"])
        q = [r for r in q if not (r["cik"] == cik and (r["fiscal_year_end"], r["fiscal_quarter"]) == slot)]
        t = [r for r in rows(out / "ttm.csv") if not (r["cik"] == cik and (r["fiscal_year_end"], r["fiscal_quarter"]) == slot)]
        write(out / "quarterly.csv", q)
        write(out / "ttm.csv", t)
        m = json.loads((out / "MANIFEST.json").read_text())
        m["quarterly_rows"], m["ttm_rows"] = len(q), len(t)
        (out / "MANIFEST.json").write_text(json.dumps(m))
        rehash(out)
    code, problems = check(build, tmp_path, plant)
    assert code == 1 and any("a period disappeared" in p for p in problems)


def test_regression_a_missing_required_file_fails_cleanly(build, tmp_path):
    def plant(out, _):
        (out / "unreliable_inputs.csv").unlink()
        m = json.loads((out / "MANIFEST.json").read_text())
        m["outputs"].pop("unreliable_inputs.csv")
        (out / "MANIFEST.json").write_text(json.dumps(m))
    code, problems = check(build, tmp_path, plant)
    assert code == 1 and problems == ["completeness: required output unreliable_inputs.csv is missing or not fingerprinted in the manifest"]


def test_regression_a_changed_instant_value_fails(build, tmp_path):
    """Balance-sheet values were never traced to the raw facts before (only quarter-length flows were)."""
    def plant(out, _):
        q = rows(out / "quarterly.csv")
        r = next(r for r in q if r["code"] == "REPORTED" and r["value"])
        r["value"] = str(float(r["value"]) + 1000)
        write(out / "quarterly.csv", q)
        rehash(out)
    code, problems = check(build, tmp_path, plant)
    assert code == 1 and any("no raw instant fact" in p for p in problems)


def test_regression_a_ttm_agreement_label_whose_quarters_do_not_add_up_fails(build, tmp_path):
    def plant(out, _):
        t = rows(out / "ttm.csv")
        r = next(r for r in t if r["check"] in ("TTM_CHECK_INDEPENDENT_AGREE", "TTM_CHECK_NOT_INDEPENDENT") and r["ttm_value"] and r["code"] == "TTM_FY_REPORTED")
        r["check"] = "TTM_CHECK_INDEPENDENT_AGREE"
        r["ttm_value"] = str(float(r["ttm_value"]) * 1.5)
        write(out / "ttm.csv", t)
        rehash(out)
    code, problems = check(build, tmp_path, plant)
    assert code == 1 and any("TTM" in p for p in problems)


def test_regression_a_duplicated_key_fails(build, tmp_path):
    def plant(out, _):
        q = rows(out / "quarterly.csv")
        q.append(dict(next(r for r in q if r["fiscal_year_end"])))
        write(out / "quarterly.csv", q)
        m = json.loads((out / "MANIFEST.json").read_text())
        m["quarterly_rows"] = len(q)
        (out / "MANIFEST.json").write_text(json.dumps(m))
        rehash(out)
    code, problems = check(build, tmp_path, plant)
    assert code == 1 and any("published twice" in p for p in problems)
