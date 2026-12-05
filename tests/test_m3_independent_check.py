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


def gated_build(tmp, extra=None):
    """One gated M3 run; the verifier hook keeps a copy of exactly what the checker would see (ledger, evidence, quarterly dataset)."""
    cloud = Cloud(tmp)
    with_quarters(cloud)
    if extra:
        extra(cloud)
    for cik in cloud.env.ciks:                                       # balance-sheet values (instants) and cover-page shares, so those rows are published and traced too
        for slot, end, filed in ((1, "2026-03-31", "2026-05-05"), (2, "2026-06-30", "2026-08-05"), (3, "2026-09-30", "2026-11-05")):
            cloud.env.world.add_fact(cik, f"Q{slot}-{cik}", "Assets", 5000.0 + 10 * slot + cik % 7, start=None, end=end, form="10-Q", filed=filed)
            cloud.env.world.add_fact(cik, f"Q{slot}-{cik}", "EntityCommonStockSharesOutstanding", 1000.0 + slot, start=None, end=filed, form="10-Q", filed=filed,
                                     taxonomy="dei", unit="shares")
    kept = {}

    def keep(ctx, dataset_dir):
        for name, src in (("ledger", ctx.ledger_dir), ("evidence", ctx.evidence_dir), ("quarterly", Path(dataset_dir) / "quarterly")):
            shutil.copytree(src, tmp / "kept" / name)
        return [], []
    r = cloud.run(quarterly_policy_path=cloud.qpolicy, scope=m3_metrics.M3, dataset_verifier=keep)
    assert r.gate_passed, r.gate_reasons
    return tmp / "kept"


@pytest.fixture(scope="module")
def build(tmp_path_factory):
    return gated_build(tmp_path_factory.mktemp("m3check"))


def prior_year_quarters(cloud):
    """the three 10-Qs of the year before the open year, so a TTM from cumulative figures (FY 2025 + Q1 2026 - Q1 2025) is published"""
    for cik in cloud.env.ciks:
        for slot, (start, end, filed) in enumerate((("2025-01-01", "2025-03-31", "2025-05-05"), ("2025-04-01", "2025-06-30", "2025-08-05"),
                                                    ("2025-07-01", "2025-09-30", "2025-11-05")), 1):
            cloud.env.world.add_filing(cik, f"Q{slot}-2025-{cik}", form="10-Q", filed=filed, report=end, accepted=f"{filed}T12:00:00.000Z", facts=[(180 + slot, start, end)])


@pytest.fixture(scope="module")
def build_ttm(tmp_path_factory):
    return gated_build(tmp_path_factory.mktemp("m3check_ttm"), prior_year_quarters)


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


# ---- Codex review cycle 1 (2026-12-04): rows the checker did not verify, a moved history boundary, partial captures, statement columns -------------------
def mutate_row(pick, change):
    def plant(out, _):
        q = rows(out / "quarterly.csv")
        r = next(r for r in q if pick(r))
        change(r)
        write(out / "quarterly.csv", q)
        rehash(out)
    return plant


@pytest.mark.parametrize("name,pick,change,needle", [
    ("unknown code", lambda r: r["code"] == "Q_REPORTED", lambda r: r.update(code="Q_SOMETHING_NEW"), "not a combination the checker can verify"),
    ("blank source", lambda r: r["code"] == "Q_REPORTED", lambda r: r.update(source=""), "not a combination the checker can verify"),
    ("derived without trace", lambda r: r["code"] == "Q_REPORTED", lambda r: r.update(source="DERIVED", code="Q_FROM_YTD", inputs=""), "without its traced inputs"),
    ("not a number", lambda r: r["code"] == "REPORTED" and r["value"], lambda r: r.update(value="nan"), "not a finite number"),
    ("reported value blanked", lambda r: r["code"] == "REPORTED" and r["value"], lambda r: r.update(value=""), "not an allowed empty code"),
])
def test_regression_every_published_number_is_a_combination_the_checker_verifies(build, tmp_path, name, pick, change, needle):
    code, problems = check(build, tmp_path, mutate_row(pick, change))
    assert code == 1 and any(needle in p for p in problems), (name, problems[:5])


def test_regression_dropping_the_oldest_history_is_caught_from_the_raw_filing_list(build, tmp_path):
    """The old boundary was the earliest PUBLISHED period: dropping a whole prefix moved it and nothing was missed."""
    def plant(out, _):
        q = rows(out / "quarterly.csv")
        first = min(r["fiscal_year_end"] for r in q if r["fiscal_year_end"])
        q = [r for r in q if r["fiscal_year_end"] != first]
        t = [r for r in rows(out / "ttm.csv") if r["fiscal_year_end"] != first]
        write(out / "quarterly.csv", q)
        write(out / "ttm.csv", t)
        m = json.loads((out / "MANIFEST.json").read_text())
        m["quarterly_rows"], m["ttm_rows"] = len(q), len(t)
        (out / "MANIFEST.json").write_text(json.dumps(m))
        rehash(out)
    code, problems = check(build, tmp_path, plant)
    assert code == 1 and any("a period disappeared" in p for p in problems)


def test_regression_a_capture_counts_only_once_all_its_documents_were_in_hand(build, tmp_path):
    """The checker admitted each raw document at its own retrieval time; the builder admits a capture when its LAST document was retrieved."""
    def plant(out, work):
        led = work / "ledger"
        src = rows(led / "sources.csv")
        cik = rows(out / "quarterly.csv")[0]["cik"]
        snap = max(s["snapshot_id"] for s in src if s["cik"] == cik)
        late = json.loads((out / "MANIFEST.json").read_text())["as_of_utc"].replace("Z", "") + "Z"
        late = late[:11] + "23:59:59Z" if late[11:] < "23:59:59Z" else late
        target = next(s for s in src if s["cik"] == cik and s["snapshot_id"] == snap and s["kind"] != "companyfacts")
        target["retrieved_utc"] = "2099-01-01T00:00:00Z"                  # one document of the capture arrived after the as-of moment
        write(led / "sources.csv", src)
        m = json.loads((out / "MANIFEST.json").read_text())
        parts = []
        paths = sorted(p for sub in ("facts", "filings") for p in (led / sub).glob("*.csv")) + [led / n for n in ("events.csv", "captures.csv", "snapshots.csv", "sources.csv")]
        for p in paths: parts.append(f"{p.relative_to(led)}:{hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else ''}")
        m["inputs"]["ledger_tree_sha256"] = hashlib.sha256("\n".join(parts).encode()).hexdigest()
        (out / "MANIFEST.json").write_text(json.dumps(m))
    code, problems = check(build, tmp_path, plant)
    assert code == 1 and any("no raw fact" in p or "not in the raw" in p for p in problems)


def test_regression_a_ttm_agreement_without_a_value_or_four_quarters_fails(build, tmp_path):
    def plant(out, _):
        t = rows(out / "ttm.csv")
        r = next(r for r in t if r["ttm_value"] == "")
        r["check"] = "TTM_CHECK_INDEPENDENT_AGREE"
        write(out / "ttm.csv", t)
        rehash(out)
    code, problems = check(build, tmp_path, plant)
    assert code == 1 and any("agreement claimed for a TTM that has no value" in p for p in problems)


def statement_reader():
    """the checker's own statement-page reader, taken from its source (the checker is a script that imports no project code)"""
    import html as _html
    import re as _re
    from datetime import date as _date
    text = CHECKER.read_text()
    block = text[text.index("# reading an SEC rendered statement page"):text.index("# ---- 8. statement rows")]
    ns = {"re": _re, "html": _html, "date": _date}
    exec(block, ns)  # noqa: S102 - this repository's own checker source
    return ns


def test_regression_a_statement_value_is_read_from_its_row_and_period_column_not_found_anywhere_on_the_page():
    """Codex: the old check searched the whole page for the number, so a comparative-year or nine-month figure, or another row, could validate it."""
    from datetime import date
    from test_statement_check import r_page_groups
    page = r_page_groups([("us-gaap_Revenues", "Total revenues", ["203,000", "190,000", "600,000", "560,000"]),
                          ("us-gaap_CostOfRevenue", "Cost of revenues", ["150,000", "140,000", "450,000", "420,000"])],
                         [("3 Months Ended", ["Sep. 30, 2026", "Sep. 30, 2025"]), ("9 Months Ended", ["Sep. 30, 2026", "Sep. 30, 2025"])],
                         title="STATEMENTS - USD ($) $ in Thousands").decode()
    ns = statement_reader()
    found, scale = ns["column_values"](page, "Total revenues", date(2026, 9, 30), 3)
    assert found == [203000.0] and scale == 1000.0
    assert ns["column_values"](page, "Total revenues", date(2026, 9, 30), 9)[0] == [600000.0]                 # the nine-month column is a different number
    assert ns["column_values"](page, "Total revenues", date(2025, 9, 30), 3)[0] == [190000.0]                 # the comparative year too
    assert ns["column_values"](page, "Total revenue", date(2026, 9, 30), 3)[0] == []                          # another label is not this row
    assert ns["number"]("(1,234)") == -1234.0 and ns["number"]("1234") == 1234.0                               # with or without thousands separators


# ---- Codex review cycle 2 (2026-12-04) -------------------------------------------------------------------------------------------------------------------
def test_regression_a_code_is_only_valid_for_its_kind_of_metric(build, tmp_path):
    """Codex: DERIVED/DEBT_R1 was accepted on a cash-flow row, whose number then went unchecked."""
    code, problems = check(build, tmp_path, mutate_row(lambda r: r["code"] == "Q_REPORTED", lambda r: r.update(source="DERIVED", code="DEBT_R1", value="9876543210123")))
    assert code == 1 and any("is not a valid code for the flow metric" in p for p in problems)


def test_regression_the_balance_sheet_rows_of_a_period_cannot_be_dropped_behind_the_flow_rows(build, tmp_path):
    def plant(out, _):
        q = rows(out / "quarterly.csv")
        victim = next((r["cik"], r["fiscal_year_end"], r["fiscal_quarter"]) for r in q if r["metric"] == "total_assets" and r["value"])
        q = [r for r in q if not ((r["cik"], r["fiscal_year_end"], r["fiscal_quarter"]) == victim and r["metric"] in ("cash", "debt", "equity", "liabilities_and_equity", "total_assets", "total_liabilities"))]
        write(out / "quarterly.csv", q)
        m = json.loads((out / "MANIFEST.json").read_text())
        m["quarterly_rows"] = len(q)
        (out / "MANIFEST.json").write_text(json.dumps(m))
        rehash(out)
    code, problems = check(build, tmp_path, plant)
    assert code == 1 and any("balance-sheet metrics have no slot" in p for p in problems)


def test_regression_a_cover_row_must_carry_the_shares_its_filing_states(build, tmp_path):
    code, problems = check(build, tmp_path, mutate_row(lambda r: r["metric"] == "shares_outstanding_cover" and r["value"], lambda r: r.update(value="", code="NOT_REPORTED", source="")))
    assert code == 1 and any("states shares outstanding, but no cover row" in p for p in problems)


def test_regression_a_statement_quarter_headed_in_weeks_is_read(tmp_path):
    """Codex: the builder accepts '13 Weeks Ended' quarters; the checker only read '3 Months', so such a filing would have blocked every publication."""
    from datetime import date
    from test_statement_check import r_page_groups
    page = r_page_groups([("us-gaap_Revenues", "Total revenues", ["203,000", "190,000", "800,000", "760,000"])],
                         [("13 Weeks Ended", ["Sep. 28, 2026", "Sep. 29, 2025"]), ("39 Weeks Ended", ["Sep. 28, 2026", "Sep. 29, 2025"])]).decode()
    ns = statement_reader()
    assert ns["column_values"](page, "Total revenues", date(2026, 9, 28), 3)[0] == [203000.0]


def add_captures(work, out, cik10, transforms):
    """Later captures of one company's Company Facts: each transform makes the next document from the CURRENT seed document (identity = the same bytes again).
    The as-of moment moves just after them; the ledger fingerprint in the manifest is recomputed (sources.csv is part of it)."""
    import gzip
    led, ev = work / "ledger", work / "evidence"
    src = rows(led / "sources.csv")
    base = next(s for s in reversed(src) if s["cik"] == cik10 and s["kind"] == "companyfacts")
    raw = gzip.decompress((ev / "blobs" / f"{base['sha256']}.gz").read_bytes())
    for n, transform in enumerate(transforms, 1):
        body = transform(raw)
        sha_ = hashlib.sha256(body).hexdigest()
        (ev / "blobs" / f"{sha_}.gz").write_bytes(gzip.compress(body))
        snap = f"20261202T0{n}0000Z"
        src.append(dict(base, snapshot_id=snap, sha256=sha_, retrieved_utc=f"2026-12-02T0{n}:00:00Z"))
    write(led / "sources.csv", src)
    m = json.loads((out / "MANIFEST.json").read_text())
    m["as_of_utc"] = "2026-12-02T09:00:00Z"
    parts = []
    paths = sorted(p for sub in ("facts", "filings") for p in (led / sub).glob("*.csv")) + [led / n for n in ("events.csv", "captures.csv", "snapshots.csv", "sources.csv")]
    for p in paths: parts.append(f"{p.relative_to(led)}:{hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else ''}")
    m["inputs"]["ledger_tree_sha256"] = hashlib.sha256("\n".join(parts).encode()).hexdigest()
    (out / "MANIFEST.json").write_text(json.dumps(m))


def changed(concept, accn_prefix, new=None, drop=False):
    def transform(raw):
        doc = json.loads(raw)
        for tax in doc["facts"].values():
            node = tax.get(concept)
            if not node: continue
            for unit, entries in node["units"].items():
                node["units"][unit] = [dict(e, val=new) if (e["accn"].startswith(accn_prefix) and new is not None) else e for e in entries
                                       if not (drop and e["accn"].startswith(accn_prefix))]
        return json.dumps(doc).encode()
    return transform


def test_regression_a_value_that_changes_and_changes_back_is_verified_against_the_active_value(build, tmp_path):
    """Codex: identical documents were collapsed before replay, so A -> B -> A was checked against B and the correct, active A was rejected."""
    def plant(out, work):
        cik10 = rows(out / "quarterly.csv")[0]["cik"]
        add_captures(work, out, cik10, [changed("Revenues", "Q2-", new=777.0), lambda raw: raw])     # B, then A again (byte-identical to the seed)
    code, problems = check(build, tmp_path, plant)
    assert code == 0 and problems == [], problems[:5]


def test_regression_a_withdrawn_fact_is_not_accepted(build, tmp_path):
    """Codex: a fact missing from the newest complete Company Facts document stayed eligible."""
    def plant(out, work):
        cik10 = rows(out / "quarterly.csv")[0]["cik"]
        add_captures(work, out, cik10, [changed("Assets", "Q1-", drop=True)])
    code, problems = check(build, tmp_path, plant)
    assert code == 1 and any("no raw instant fact" in p for p in problems)


# ---- Codex review cycle 3 (2026-12-04) -------------------------------------------------------------------------------------------------------------------
def test_regression_a_current_companys_recent_revenue_cannot_be_blanked(build, tmp_path):
    """Codex: a revenue row replaced by an allowed empty code (NOT_REPORTED) still counted as coverage, and the company stayed CURRENT."""
    latest = lambda r: r["metric"] == "revenue" and r["code"] == "Q_REPORTED" and r["period_end"] == "2026-09-30"  # noqa: E731
    code, problems = check(build, tmp_path, mutate_row(latest, lambda r: r.update(value="", code="NOT_REPORTED", source="", inputs="")))
    assert code == 1 and any("is CURRENT but its revenue for the recent 10-Q" in p for p in problems)


def test_regression_a_genuine_fact_of_another_concept_cannot_stand_for_a_metric(build, tmp_path):
    """Codex: a total_assets row carrying a genuine Liabilities fact (value, concept, accession all real) passed, because the concept was never tied to the metric."""
    code, problems = check(build, tmp_path, mutate_row(lambda r: r["metric"] == "total_assets" and r["value"], lambda r: r.update(concept="Liabilities")))
    assert code == 1 and any("the concept Liabilities may not stand for total_assets" in p for p in problems)


def test_regression_statement_scales_are_read_like_the_builder_reads_them():
    """Codex: '$ in Billions' (and other cases) was read as units, so a correct statement-backed revenue would block publication."""
    from datetime import date
    from test_statement_check import r_page_groups
    ns = statement_reader()
    for title, scale in (("STATEMENTS - USD ($) $ in Billions", 1e9), ("STATEMENTS - USD ($) shares in Millions, $ in thousands", 1e3), ("STATEMENTS - USD ($)", 1.0)):
        page = r_page_groups([("us-gaap_Revenues", "Total revenues", ["2", "1"])], [("13 Weeks Ended", ["Sep. 28, 2026", "Sep. 29, 2025"])], title=title).decode()
        assert ns["column_values"](page, "Total revenues", date(2026, 9, 28), 3) == ([2.0], scale), title


# ---- Codex MVP review (2026-12-04): the TTM window rule is re-derived from the window's quarters, not read from the TTM row's own flag -----------------------
def plant_window_quarter(check, flag_ttms, extra_flag=False):
    """Give the newest quarter inside a TTM window a failed independent check (or a later statement agreement over one: the CHECK_DISAGREES flag stays), list the
    quarter the way the builder does, and flag and list the TTMs from cumulative figures over it only if flag_ttms (the unfixed builder did not for a check that failed
    at the original vintage). extra_flag instead flags and lists a TTM whose window is clean."""
    def plant(out, _):
        q, t, u = rows(out / "quarterly.csv"), rows(out / "ttm.csv"), rows(out / "unreliable_inputs.csv")
        columns = next(csv.reader(open(out / "unreliable_inputs.csv", encoding="utf-8")))
        listing = lambda r, table, reliability, reason, value: {c: {"table": table, "reliability": reliability, "reason": reason, "value": value}.get(c, r.get(c, "")) for c in columns}  # noqa: E731
        published = [r for r in t if r["code"] == "TTM_FY_PLUS_YTD_DELTA" and r["ttm_value"]]
        assert published and not any("QUARTER_CHECK_ISSUE_IN_WINDOW" in r["flags"] for r in published)        # the fixture's windows are clean to start with
        target = max(published, key=lambda r: (r["fiscal_year_end"], r["fiscal_quarter"]))
        if extra_flag:
            target["flags"] = ";".join([f for f in target["flags"].split(";") if f] + ["QUARTER_CHECK_ISSUE_IN_WINDOW"])
            u.append(listing(target, "ttm", "VALUE_KEPT_WINDOW_CONFLICT", "QUARTER_CHECK_ISSUE_IN_WINDOW", target["ttm_value"]))
        else:
            key = (target["cik"], target["metric"])
            quarter = next(r for r in q if (r["cik"], r["metric"], r["fiscal_year_end"], r["fiscal_quarter"]) == key + (target["fiscal_year_end"], target["fiscal_quarter"]))
            quarter["check"] = check
            quarter["flags"] = ";".join([f for f in quarter["flags"].split(";") if f] + ["CHECK_DISAGREES"])
            if check.startswith("INDEPENDENT_DISAGREE"):
                u.append(listing(quarter, "quarterly", "VALUE_KEPT_CHECK_DISAGREES", check, quarter["value"]))
            ends = sorted({r["fiscal_year_end"] for r in q if (r["cik"], r["metric"]) == key and r["fiscal_year_end"]})
            covered = 0
            for r in published:
                if (r["cik"], r["metric"]) != key:
                    continue
                s, k, prev = int(r["fiscal_quarter"]), int(quarter["fiscal_quarter"]), ends[ends.index(r["fiscal_year_end"]) - 1] if ends.index(r["fiscal_year_end"]) else None
                if (quarter["fiscal_year_end"] == r["fiscal_year_end"] and k <= s) or (quarter["fiscal_year_end"] == prev and k > s):
                    covered += 1
                    if flag_ttms:
                        r["flags"] = ";".join([f for f in r["flags"].split(";") if f] + ["QUARTER_CHECK_ISSUE_IN_WINDOW"])
                        u.append(listing(r, "ttm", "VALUE_KEPT_WINDOW_CONFLICT", "QUARTER_CHECK_ISSUE_IN_WINDOW", r["ttm_value"]))
            assert covered >= 1
        write(out / "quarterly.csv", q)
        write(out / "ttm.csv", t)
        write(out / "unreliable_inputs.csv", sorted(u, key=lambda x: (x["cik"], x["table"], x["metric"], x["period_end"])), columns)
        rehash(out)
    return plant


def test_the_build_with_the_prior_year_publishes_ttms_from_cumulative_figures_and_passes(build_ttm, tmp_path):
    t = rows(build_ttm / "quarterly" / "ttm.csv")
    assert any(r["code"] == "TTM_FY_PLUS_YTD_DELTA" and r["ttm_value"] for r in t)
    assert check(build_ttm, tmp_path) == (0, [])


@pytest.mark.parametrize("quarter_check,flag_ttms,passes", [
    ("INDEPENDENT_DISAGREE_AT_ORIGINAL_VINTAGE", False, False),    # the unfixed builder: the TTMs over the quarter neither flagged nor listed, and the old checker agreed
    ("INDEPENDENT_DISAGREE_AT_ORIGINAL_VINTAGE", True, True),
    ("INDEPENDENT_DISAGREE", False, False),
    ("INDEPENDENT_DISAGREE", True, True),
    ("STATEMENT_AGREES", True, True),                              # the filing's statement agreed AFTER the TTMs were built: CHECK_DISAGREES stays, so do the TTM flags
    ("STATEMENT_AGREES", False, False),
])
def test_regression_the_ttm_window_rule_is_rederived_from_the_published_quarters(build_ttm, tmp_path, quarter_check, flag_ttms, passes):
    code, problems = check(build_ttm, tmp_path, plant_window_quarter(quarter_check, flag_ttms))
    if passes:
        assert (code, problems) == (0, []), problems[:5]
    else:
        assert code == 1 and any("the flag QUARTER_CHECK_ISSUE_IN_WINDOW is missing" in p for p in problems), problems[:5]
        assert any("missing the unreliable input" in p and "VALUE_KEPT_WINDOW_CONFLICT" in p for p in problems), problems[:5]


def test_regression_a_ttm_flagged_and_listed_without_a_window_issue_fails(build_ttm, tmp_path):
    code, problems = check(build_ttm, tmp_path, plant_window_quarter("", False, extra_flag=True))
    assert code == 1 and any("flagged QUARTER_CHECK_ISSUE_IN_WINDOW, but" in p for p in problems), problems[:5]
    assert any("which the published rows do not make unreliable" in p for p in problems), problems[:5]
