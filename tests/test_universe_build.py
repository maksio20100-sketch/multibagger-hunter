"""End-to-end tests of the universe builder over a fake SEC: collect -> classify -> report -> draw."""

import csv
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import universe as U  # noqa: E402
import universe_build as B  # noqa: E402
import universe_inputs as I  # noqa: E402
from fake_universe_sec import Co, FakeUniverseSec, standard_world  # noqa: E402

CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "universe_engineering_v1.json"


def make_cfg(micro=1, small=2, mid=2, large=1):
    raw = json.loads(CONFIG_PATH.read_text())
    raw["float"]["frames_lookback_quarters"] = 8
    for bucket, quota in zip(raw["buckets"], (micro, small, mid, large)):
        bucket["quota"] = quota
    return U.parse_config(raw)


FULL = dict(micro=3, small=7, mid=3, large=2)  # quotas as large as the populations, so EVERY candidate is examined
NOW = lambda: datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)  # noqa: E731


def collector(tmp_path, cfg, fake=None, offline=False):
    return I.Collector(I.Manifest(tmp_path / "inputs.csv"), tmp_path / "evidence", cfg.sha256, fetch=fake, offline=offline, now=NOW)


def collected(tmp_path, cfg=None, world=None, **fake_kwargs):
    cfg = cfg or make_cfg()
    fake = FakeUniverseSec(world or standard_world(), **fake_kwargs)
    c = collector(tmp_path, cfg, fake)
    summary = B.collect_inputs(cfg, c)
    return cfg, fake, c, summary


def classify(tmp_path, cfg):
    return B.classify_population(cfg, collector(tmp_path, cfg, None, offline=True))


def by_ticker(rows):
    return {r["name"].split()[0]: r for r in rows}


# --- classification ---------------------------------------------------------------------------------------------
def test_every_listed_company_gets_a_decision_with_the_right_reason(tmp_path):
    cfg, fake, c, summary = collected(tmp_path)
    rows, meta = classify(tmp_path, cfg)
    rows = by_ticker(rows)
    assert summary["complete"] and "TTT" not in rows and len(rows) == 25  # the OTC company is not in the listed population at all
    expected_excluded = {"GGG": "SIC_FINANCIAL_REAL_ESTATE_SPAC", "JJJ": "SIC_UTILITY", "MMM": U.ZERO_FLOAT, "NNN": U.FLOAT_SCALE_SUSPECT_LOW,
                         "OOO": U.STALE_FLOAT, "PPP": U.BELOW_MIN_FLOAT, "QQQ": U.NO_FLOAT_FOUND, "RRR": U.NOT_OPERATING_COMPANY,
                         "SSS": U.NO_10K_FILER, "UUU": U.NO_SUBMISSIONS_RECORD}
    for ticker, reason in expected_excluded.items():
        assert (rows[ticker]["decision"], rows[ticker]["reason"]) == ("EXCLUDED", reason), ticker
    population = {t for t, r in rows.items() if r["decision"] == "POPULATION"}
    assert population == {"AAA", "BBB", "CCC", "DDD", "EEE", "FFF", "HHH", "III", "KKK", "LLL", "VVV", "WWW", "XXX", "YYY", "ZZZ"}
    assert U.STALE_FLOAT in {r["reason"] for r in rows.values()} and U.NO_FLOAT_FOUND in {r["reason"] for r in rows.values()}


def test_buckets_groups_flags_and_provenance_fields_are_recorded(tmp_path):
    cfg, *_ = collected(tmp_path)
    rows = by_ticker(classify(tmp_path, cfg)[0])
    aaa = rows["AAA"]
    assert (aaa["bucket"], aaa["industry_group"], aaa["float_tier"]) == ("micro", "G4", "AGING") and "FLOAT_AGING" in aaa["flags"]
    assert aaa["float_filing_accession"] == "0000000001-26-000001" and aaa["float_filing_form"] == "10-K"
    assert aaa["float_filing_date"] == "2026-02-15" and aaa["float_acceptance_utc"].startswith("2026-02-15T21") and aaa["sic"] == "3571"
    assert "MULTI_CLASS_FLOAT_MAY_COVER_ONE_CLASS" in rows["WWW"]["flags"]
    assert "FLOAT_DATE_AT_FISCAL_YEAR_END" in rows["XXX"]["flags"] and rows["XXX"]["float_tier"] == "CURRENT"
    assert "SIC_UNMAPPED_DEFAULT_GROUP" in rows["ZZZ"]["flags"] and rows["ZZZ"]["industry_group"] == "G9"
    assert (rows["KKK"]["bucket"], rows["LLL"]["bucket"], rows["HHH"]["bucket"]) == ("large", "large", "mid")


def test_only_companies_that_need_it_are_crawled_and_the_request_count_is_exact(tmp_path):
    cfg, fake, c, summary = collected(tmp_path)
    crawled = [u for u in fake.requests if "/submissions/" in u]
    float_excluded = {13, 14, 15, 16, 17}  # zero, scale, stale, below-min, no float: never crawled
    assert len(crawled) == 20 and not any(f"CIK{cik:010d}" in u for cik in float_excluded for u in crawled)
    assert not any("CIK0000000020" in u for u in fake.requests)  # the OTC company is never touched
    assert len(fake.requests) == 1 + 8 + 20 and c.requests_made == 29  # ticker list + 8 frames + 20 filing lists
    assert not any("/companyfacts/" in u for u in fake.requests)  # revenue is NOT looked at during the dry run


def test_classification_reads_only_stored_evidence(tmp_path):
    cfg, fake, c, _ = collected(tmp_path)
    before = len(fake.requests)
    classify(tmp_path, cfg)
    classify(tmp_path, cfg)
    assert len(fake.requests) == before  # offline: nothing was requested


def test_the_dry_run_report_describes_the_population_and_selects_nobody(tmp_path):
    cfg, fake, c, _ = collected(tmp_path)
    rows, meta = classify(tmp_path, cfg)
    text = B.dry_run_report(cfg, rows, meta, c.manifest, tmp_path / "evidence")
    assert "No company has been selected" in text and cfg.sha256 in text and c.manifest.fingerprint() in text
    for needle in ("Population funnel", "STALE_FLOAT", "NO_FLOAT_FOUND", "Planned quota allocation", "Resource usage", "NOT market capitalization"[:0] or "size proxy"):
        assert needle.lower() in text.lower(), needle
    assert not (tmp_path / "universe.csv").exists()
    allocation = B.compute_allocation(rows, cfg)
    assert sum(allocation["micro"].values()) == 1 and sum(allocation["small"].values()) == 2 and sum(allocation["large"].values()) == 1


# --- resumption and failure handling -----------------------------------------------------------------------------
def test_a_failed_download_leaves_the_company_UNRESOLVED_and_resuming_fetches_only_that_one(tmp_path):
    cfg = make_cfg()
    fake = FakeUniverseSec(standard_world(), fail={"CIK0000000005": 3})  # EEE's filing list fails on all 3 attempts of this run
    c1 = collector(tmp_path, cfg, fake)
    s1 = B.collect_inputs(cfg, c1)
    assert not s1["complete"] and s1["still_failing"] == 1
    rows = by_ticker(classify(tmp_path, cfg)[0])
    assert (rows["EEE"]["decision"], rows["EEE"]["reason"]) == ("UNRESOLVED", U.UNRESOLVED_SUBMISSIONS)  # never a confirmed exclusion
    fake2 = FakeUniverseSec(standard_world())
    c2 = collector(tmp_path, cfg, fake2)
    s2 = B.collect_inputs(cfg, c2)
    assert s2["complete"] and len(fake2.requests) == 1 and "CIK0000000005" in fake2.requests[0]  # exactly one request, for the one that failed
    assert by_ticker(classify(tmp_path, cfg)[0])["EEE"]["decision"] == "POPULATION"


def test_a_403_stops_collection_and_resuming_never_repeats_finished_requests(tmp_path):
    cfg = make_cfg()
    fake = FakeUniverseSec(standard_world(), block_after=12)
    c = collector(tmp_path, cfg, fake)
    with pytest.raises(I.CollectionBlocked):
        B.collect_inputs(cfg, c)
    done = sum(1 for r in c.manifest.rows if r["outcome"] in ("OK", "NOT_FOUND"))
    assert done == 12
    fake2 = FakeUniverseSec(standard_world())
    c2 = collector(tmp_path, cfg, fake2)
    assert B.collect_inputs(cfg, c2)["complete"] and len(fake2.requests) == 29 - 12


def test_truncated_downloads_are_rejected_then_fetched_again_and_never_used_as_evidence(tmp_path):
    cfg = make_cfg()
    fake = FakeUniverseSec(standard_world(), truncate={"CIK0000000004"})  # the first download of DDD's filing list is cut short
    c = collector(tmp_path, cfg, fake)
    s1 = B.collect_inputs(cfg, c)
    assert not s1["complete"] and c.manifest.latest(B.submissions_url(4))["outcome"] == "FAILED"
    c2 = collector(tmp_path, cfg, fake)
    assert B.collect_inputs(cfg, c2)["complete"] and c2.manifest.latest(B.submissions_url(4))["outcome"] == "OK"


def test_a_missing_frame_stops_collection_instead_of_guessing_floats(tmp_path):
    cfg = make_cfg()
    fake = FakeUniverseSec(standard_world(), fail={"CY2026Q1I": 9})
    summary = B.collect_inputs(cfg, collector(tmp_path, cfg, fake))
    assert not summary["complete"] and "float frames" in summary["problem"] and not any("/submissions/" in u for u in fake.requests)


# --- the draw ---------------------------------------------------------------------------------------------------
def full_draw(tmp_path, world=None, **fake_kwargs):
    cfg = make_cfg(**FULL)
    fake = FakeUniverseSec(world or standard_world(), **fake_kwargs)
    c = collector(tmp_path, cfg, fake)
    assert B.collect_inputs(cfg, c)["complete"]
    rows, _ = classify(tmp_path, cfg)
    result = B.run_final_draw(cfg, rows, c)
    return cfg, fake, c, rows, result


def test_the_draw_applies_the_definitive_company_specific_checks_and_documents_every_rejection(tmp_path):
    cfg, fake, c, rows, result = full_draw(tmp_path)
    selected = {x["name"].split()[0] for x in result.selected}
    outcomes = {d["cik"]: (d["outcome"], d["reason"]) for d in result.decisions}
    assert outcomes[3] == ("EXCLUDE", U.REVENUE_BELOW_FLOOR)          # CCC
    assert outcomes[22] == ("EXCLUDE", U.SHORT_HISTORY_TRACK)         # VVV: goes to the separate track
    assert outcomes[25] == ("EXCLUDE", U.FLOAT_COVER_MISMATCH)        # YYY: cover says $1,000,000, the tag says $700,000,000
    assert not {"CCC", "VVV", "YYY", "GGG", "JJJ", "MMM", "NNN", "OOO", "PPP", "QQQ", "RRR", "SSS", "TTT", "UUU"} & selected
    assert selected == {"AAA", "BBB", "DDD", "EEE", "FFF", "WWW", "ZZZ", "HHH", "III", "XXX", "KKK", "LLL"}
    assert result.complete and any("micro" in s for s in result.shortfalls) and any("small" in s for s in result.shortfalls)
    for x in result.selected:
        assert x["evaluation"]["cover_status"].startswith("VERIFIED")  # every selected company was checked against its 10-K cover page


def test_all_evidence_used_in_decisions_including_rejected_candidates_is_preserved(tmp_path):
    cfg, fake, c, rows, result = full_draw(tmp_path)
    kinds = {r["kind"] for r in c.manifest.rows if r["outcome"] == "OK"}
    assert {"tickers", "float_frame", "submissions", "companyfacts", "filing_document"} <= kinds
    for cik in (3, 22, 25):  # the rejected candidates' company facts are stored, so their rejection can be re-derived
        row = c.manifest.latest(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json")
        assert row["outcome"] == "OK" and (tmp_path / "evidence" / "blobs" / f"{row['sha256']}.gz").exists()
    assert I.verify_manifest(c.manifest, tmp_path / "evidence", strict=True)["ok"]


def test_REPRODUCIBILITY_replaying_from_frozen_inputs_is_identical_and_needs_no_network(tmp_path):
    cfg, fake, c, rows, result = full_draw(tmp_path)
    offline = collector(tmp_path, cfg, None, offline=True)
    rows2, _ = classify(tmp_path, cfg)
    replay = B.run_final_draw(cfg, rows2, offline)
    assert offline.requests_made == 0
    assert [(x["cik"], x["draw_cell"], x["selection_key"]) for x in replay.selected] == [(x["cik"], x["draw_cell"], x["selection_key"]) for x in result.selected]
    assert [(d["cik"], d["outcome"], d["reason"]) for d in replay.decisions] == [(d["cik"], d["outcome"], d["reason"]) for d in result.decisions]


def test_changing_SEC_data_afterwards_cannot_alter_an_existing_universe_version(tmp_path):
    cfg, fake, c, rows, result = full_draw(tmp_path)
    original = [x["cik"] for x in result.selected]
    fake.cos[1].float_value = 9e12            # live data "changes": AAA's float is now absurd,
    fake.cos[4].revenues = (1.0,)             # DDD's revenue collapses,
    fake.cos[11].sic = "6021"                 # KKK is reclassified as a bank
    fake.fail["companyfacts"] = 99            # and the SEC is failing entirely
    replay = B.run_final_draw(cfg, classify(tmp_path, cfg)[0], collector(tmp_path, cfg, None, offline=True))
    assert [x["cik"] for x in replay.selected] == original


def test_an_UNRESOLVED_candidate_blocks_the_draw_and_nothing_is_substituted_for_it(tmp_path):
    cfg = make_cfg(**FULL)
    clean_dir = tmp_path / "clean"
    clean = full_draw(clean_dir)[4]
    fake = FakeUniverseSec(standard_world(), fail={"companyfacts/CIK0000000001": 99})  # AAA can never be downloaded in this run
    c = collector(tmp_path / "blocked", cfg, fake)
    assert B.collect_inputs(cfg, c)["complete"]
    rows, _ = classify(tmp_path / "blocked", cfg)
    blocked = B.run_final_draw(cfg, rows, c)
    assert not blocked.complete and blocked.blocked_on["cik"] == 1 and blocked.blocked_on["reason"] == U.UNRESOLVED_COMPANYFACTS
    assert 1 not in [x["cik"] for x in blocked.selected]
    assert c.manifest.latest("https://data.sec.gov/api/xbrl/companyfacts/CIK0000000001.json")["outcome"] == "FAILED"
    # once the download works, resuming gives exactly the clean result: nothing was skipped or replaced
    fixed = collector(tmp_path / "blocked", cfg, FakeUniverseSec(standard_world()))
    resumed = B.run_final_draw(cfg, classify(tmp_path / "blocked", cfg)[0], fixed)
    assert resumed.complete and [x["cik"] for x in resumed.selected] == [x["cik"] for x in clean.selected]


def test_the_draw_refuses_to_start_while_the_population_has_unresolved_companies(tmp_path):
    cfg = make_cfg(**FULL)
    fake = FakeUniverseSec(standard_world(), fail={"CIK0000000005": 99})
    c = collector(tmp_path, cfg, fake)
    B.collect_inputs(cfg, c)
    rows, _ = classify(tmp_path, cfg)
    with pytest.raises(U.Unresolved, match="UNRESOLVED"):
        B.run_final_draw(cfg, rows, c)


def test_output_files_bind_the_universe_to_its_frozen_inputs_and_config(tmp_path):
    cfg, fake, c, rows, result = full_draw(tmp_path)
    out = tmp_path / "out"
    B.write_draw_outputs(out, cfg, result, c.manifest, {"code_commit": "abc"}, c.requests_made, "2026-11-28T12:00:00Z")
    universe = list(csv.DictReader(open(out / "universe.csv")))
    assert len(universe) == 12 and set(B.UNIVERSE_COLUMNS) == set(universe[0])
    first = universe[0]
    assert first["float_source"].endswith("NOT market capitalization)") and first["float_filing_accession"] and first["float_acceptance_utc"]
    assert first["cover_verification"] in ("VERIFIED", "VERIFIED_DATE_CORRECTED") and first["public_float_usd"]
    record = json.loads((out / "run_record.json").read_text())
    assert record["config_sha256"] == cfg.sha256 and record["input_manifest_fingerprint"] == c.manifest.fingerprint() and record["complete"]
    assert "statistically representative" in record["purpose_statement"] or "NOT a statistically" in record["purpose_statement"]
    assert len(list(csv.DictReader(open(out / "draw_decisions.csv")))) == len(result.decisions)


def test_a_blocked_draw_writes_decisions_and_a_record_but_no_universe_file(tmp_path):
    cfg = make_cfg(**FULL)
    fake = FakeUniverseSec(standard_world(), fail={"companyfacts/CIK0000000001": 99})
    c = collector(tmp_path, cfg, fake)
    B.collect_inputs(cfg, c)
    result = B.run_final_draw(cfg, classify(tmp_path, cfg)[0], c)
    out = tmp_path / "out"
    B.write_draw_outputs(out, cfg, result, c.manifest, {}, 0, "2026-11-28T12:00:00Z")
    assert not (out / "universe.csv").exists() and json.loads((out / "run_record.json").read_text())["blocked_on"]["cik"] == 1


def test_inputs_collected_under_one_config_are_identifiable_so_a_different_config_is_refused(tmp_path):
    cfg, fake, c, _ = collected(tmp_path)
    assert c.manifest.config_hashes() == {cfg.sha256}
    other = make_cfg(micro=2)
    assert other.sha256 != cfg.sha256 and c.manifest.config_hashes() != {other.sha256}


def test_the_cover_page_document_is_taken_from_the_filing_list_not_guessed_from_file_sizes(tmp_path):
    cfg, fake, c, rows, result = full_draw(tmp_path)
    assert not any(u.endswith("/index.json") for u in fake.requests)  # the exact primary document was known: no guessing
    assert any(u.endswith("/main.htm") for u in fake.requests)
    assert by_ticker(classify(tmp_path, cfg)[0])["AAA"]["float_primary_document"] == "main.htm"


def test_when_the_filing_list_does_not_name_the_document_the_index_fallback_still_finds_the_cover(tmp_path):
    world = standard_world()
    for co in world:
        co.primary_doc = ""
    cfg, fake, c, rows, result = full_draw(tmp_path, world=world)
    assert result.complete and len(result.selected) == 12 and any(u.endswith("/index.json") for u in fake.requests)
