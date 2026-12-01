"""M3.4: the M3 ledger is seeded offline from the M2 ledger's own stored evidence under a wider scope; the M2 ledger is never touched; M2 facts are reproduced exactly."""

import hashlib
import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import annual_dataset as AD  # noqa: E402
import annual_extract as AE  # noqa: E402
import ledger  # noqa: E402
import ledger_scope  # noqa: E402
import ledger_seed as LS  # noqa: E402
import m3_metrics as MM  # noqa: E402
import m3_seed as M3S  # noqa: E402
import test_ledger_seed as TLS  # noqa: E402


@pytest.fixture
def world(tmp_path, monkeypatch):
    def richer(scale):
        base = TLS.companyfacts.__wrapped__(scale) if hasattr(TLS.companyfacts, "__wrapped__") else original(scale)
        base["facts"]["us-gaap"]["GrossProfit"] = {"units": {"USD": [TLS.entry(40 * scale, "2025-12-31", "A-25")]}}
        base["facts"]["us-gaap"]["Assets"] = {"units": {"USD": [{"end": "2025-12-31", "val": 900 * scale, "accn": "A-25", "form": "10-K", "filed": "2026-02-20", "fy": 2025, "fp": "FY"}]}}
        base["facts"]["us-gaap"]["EarningsPerShareDiluted"] = {"units": {"USD/shares": [TLS.entry(1.5, "2025-12-31", "A-25")]}}
        return base
    original = TLS.companyfacts
    monkeypatch.setattr(TLS, "companyfacts", richer)
    universe, ev, led, summary = TLS.seed(tmp_path)               # the M2 ledger, seeded under the M2 scope from stored evidence
    return universe, ev, led, tmp_path


def folder_hash(path: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(Path(path).rglob("*")):
        if p.is_file():
            h.update(str(p.relative_to(path)).encode() + p.read_bytes())
    return h.hexdigest()


def seed_m3(world):
    universe, ev, led, tmp = world
    target = tmp / "ledger_m3"
    return universe, ev, led, target, M3S.seed_m3(led, ev, target, universe)


def test_the_m3_ledger_reproduces_every_m2_fact_and_filing_version_exactly_and_adds_the_new_concepts(world):
    universe, ev, led, target, summary = seed_m3(world)
    assert summary["status"] == "seeded" and summary["captured"] == 3
    replay = M3S.replay_matches_baseline(led, target)
    assert replay["ok"], replay["problems"]
    assert replay["counts"]["new_concept_versions"] == 9 and replay["counts"]["m3_fact_versions"] == replay["counts"]["m2_fact_versions"] + 9     # 3 new concepts x 3 companies
    m2 = {r["concept"] for r in ledger.read_csv(led / "facts" / "CIK0000315189.csv")}
    m3 = {r["concept"] for r in ledger.read_csv(target / "facts" / "CIK0000315189.csv")}
    assert m3 - m2 == {"GrossProfit", "Assets", "EarningsPerShareDiluted"} and m2 <= m3


def test_the_m2_ledger_is_never_written(world):
    universe, ev, led, tmp = world
    before = folder_hash(led)
    M3S.seed_m3(led, ev, tmp / "ledger_m3", universe)
    assert folder_hash(led) == before
    with pytest.raises(M3S.M3SeedError, match="NEW folder"):
        M3S.seed_m3(led, ev, led, universe)
    assert folder_hash(led) == before


def test_same_snapshot_id_same_times_same_first_seen_and_a_different_scope_fingerprint(world):
    universe, ev, led, target, _ = seed_m3(world)
    old, new = ledger.read_csv(led / "snapshots.csv")[0], ledger.read_csv(target / "snapshots.csv")[0]
    assert (old["snapshot_id"], old["started_utc"]) == (new["snapshot_id"], new["started_utc"])
    assert {r["first_seen_snapshot"] for r in ledger.read_csv(target / "facts" / "CIK0000315189.csv")} == {old["snapshot_id"]}
    m2_scope = json.loads((led / LS.SCOPE_FILE).read_text())
    m3_scope = json.loads((target / LS.SCOPE_FILE).read_text())
    assert m2_scope["scope_sha256"] == ledger_scope.M2.sha256() != m3_scope["scope_sha256"] == MM.M3.sha256()
    assert m3_scope["scope_id"] == "m3-scope-1" and "RECONSTRUCTED" in json.loads((target / LS.SEED_RECORD_FILE).read_text())["what_this_is"]


def test_the_m3_ledger_verifies_deeply_under_its_own_scope_and_not_under_the_m2_scope(world):
    universe, ev, led, target, _ = seed_m3(world)
    assert LS.verify_seed(universe, target, ev, scope=MM.M3)["ok"]
    wrong = LS.verify_seed(universe, target, ev, scope=ledger_scope.M2)
    assert not wrong["ok"] and any("scope" in p for p in wrong["problems"])                  # the M3 ledger is not an M2 ledger
    assert LS.verify_seed(universe, led, ev)["ok"]                                           # and the M2 ledger still verifies under the default scope


def test_one_folder_never_mixes_two_scopes(world):
    universe, ev, led, tmp = world
    items = M3S.evidence_from_ledger(led, universe)
    with pytest.raises(LS.SeedError, match="different scope"):
        LS.seed_ledger(universe, items, led, ev, scope=MM.M3, snapshot_id="20990101T000000Z")   # an M3 seed into the M2 folder is refused


def test_seeding_is_idempotent(world):
    universe, ev, led, target, first = seed_m3(world)
    before = folder_hash(target)
    assert M3S.seed_m3(led, ev, target, universe)["status"] == "already_seeded"
    assert folder_hash(target) == before


def test_the_annual_dataset_from_the_m3_ledger_is_byte_identical_to_the_m2_one(world, tmp_path):
    """The regression acceptance: the same annual dataset (annual, issues, quality) from the wider ledger at the same as-of moment."""
    universe, ev, led, target, _ = seed_m3(world)
    policy = tmp_path / "fp.json"
    policy.write_text(json.dumps({"policy_id": "FP-T", "required_metrics": ["revenue"], "max_age_days": 20000, "lag_grace_days": 14,
                                  "accepted_revenue_sources": ["LEDGER_FACT", "STATEMENT_ROW", "STATEMENT_DERIVED"]}))
    as_of = AE.AsOf(datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc))
    for name, ledger_dir in (("m2", led), ("m3", target)):
        AD.build_dataset(ledger_dir, universe.members, as_of, policy, tmp_path / "none.csv", tmp_path / name)
    for f in ("annual.csv", "issues.csv", "quality.csv"):
        assert (tmp_path / "m2" / f).read_bytes() == (tmp_path / "m3" / f).read_bytes(), f


def test_a_ledger_missing_evidence_or_a_broken_capture_is_refused_not_guessed(world):
    universe, ev, led, tmp = world
    import csv
    sources = ledger.read_csv(led / "sources.csv")
    broken = tmp / "broken"
    import shutil
    shutil.copytree(led, broken)
    rows = [r for r in sources if not (r["kind"] == "companyfacts" and r["cik"] == "0000315189")]
    with open(broken / "sources.csv", "w", newline="") as h:
        w = csv.DictWriter(h, fieldnames=list(sources[0]), lineterminator="\n"); w.writeheader(); w.writerows(rows)
    with pytest.raises(M3S.M3SeedError, match="no complete capture"):
        M3S.seed_m3(broken, ev, tmp / "target_b", universe)
