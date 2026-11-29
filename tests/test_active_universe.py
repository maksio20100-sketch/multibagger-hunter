"""Loading the active universe by CIK, and refusing anything that does not match its recorded fingerprints."""

import csv
import hashlib
import json
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import active_universe as AU  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def build_tree(tmp_path, rows):
    """A minimal universe tree: universe.csv + the files the pointer fingerprints + active_universe.json."""
    rev = tmp_path / "data" / "universe" / "u1" / "revisions" / "r1"
    rev.mkdir(parents=True)
    with open(rev / "universe.csv", "w", newline="") as h:
        w = csv.DictWriter(h, fieldnames=["bucket", "industry_group", "cik", "tickers", "name"], lineterminator="\n")
        w.writeheader(); w.writerows(rows)
    (rev / "draw_decisions.csv").write_text("x\n")
    (rev / "inputs.csv").write_text("y\n")
    (rev / "run_record.json").write_text(json.dumps({"config_sha256": "cfg", "complete": True}))
    counts = {}
    for r in rows:
        counts[r["bucket"]] = counts.get(r["bucket"], 0) + 1
    pointer = {"universe_id": "u1", "active_revision": "r1", "active_universe_file": "data/universe/u1/revisions/r1/universe.csv",
               "active": {"universe_csv_sha256": sha(rev / "universe.csv"), "draw_decisions_csv_sha256": sha(rev / "draw_decisions.csv"),
                          "run_record_json_sha256": sha(rev / "run_record.json"), "inputs_csv_sha256": sha(rev / "inputs.csv"),
                          "config_sha256": "cfg", "selected_by_bucket": counts}}
    (tmp_path / "data" / "universe" / "active_universe.json").write_text(json.dumps(pointer))
    return rev


ROWS = [{"bucket": "micro", "industry_group": "G1", "cik": "1384195", "tickers": "REI", "name": "Ring"},
        {"bucket": "large", "industry_group": "G3", "cik": "315189", "tickers": "DE;DE2", "name": "Deere"}]


def test_the_real_active_universe_loads_by_cik_and_matches_its_fingerprints():
    u = AU.load_active_universe(ROOT)
    assert (u.universe_id, u.revision) == ("engineering_v1", "r1") and len(u.members) == 100
    assert all(isinstance(c, int) for c in u.ciks) and u.ciks == sorted(set(u.ciks))
    assert {m.bucket for m in u.members} == {"micro", "small", "mid", "large"}
    assert u.config_sha256.startswith("547ebeed") and "NOT survivorship-bias-free" in u.basis and "NOT for backtesting" in u.basis
    assert u.fingerprint == AU.load_active_universe(ROOT).fingerprint  # stable


def test_members_are_keyed_by_cik_with_a_padded_form_and_a_primary_ticker(tmp_path):
    build_tree(tmp_path, ROWS)
    u = AU.load_active_universe(tmp_path)
    member = u.by_cik()[315189]
    assert member.cik10 == "0000315189" and member.primary_ticker == "DE" and u.ciks == [315189, 1384195]


def test_an_edited_universe_file_is_refused(tmp_path):
    rev = build_tree(tmp_path, ROWS)
    (rev / "universe.csv").write_text((rev / "universe.csv").read_text().replace("Ring", "Edited"))
    with pytest.raises(AU.UniverseError, match="does not match the fingerprint"):
        AU.load_active_universe(tmp_path)


def test_a_missing_file_a_duplicate_cik_and_wrong_bucket_counts_are_refused(tmp_path):
    rev = build_tree(tmp_path, ROWS)
    (rev / "inputs.csv").unlink()
    with pytest.raises(AU.UniverseError, match="missing"):
        AU.load_active_universe(tmp_path)
    shutil.rmtree(tmp_path / "data")
    build_tree(tmp_path, ROWS + [dict(ROWS[0])])
    with pytest.raises(AU.UniverseError, match="duplicate CIK"):
        AU.load_active_universe(tmp_path)
    shutil.rmtree(tmp_path / "data")
    rev = build_tree(tmp_path, ROWS)
    pointer_path = tmp_path / "data" / "universe" / "active_universe.json"
    pointer = json.loads(pointer_path.read_text()); pointer["active"]["selected_by_bucket"] = {"micro": 5}
    pointer_path.write_text(json.dumps(pointer))
    with pytest.raises(AU.UniverseError, match="bucket counts"):
        AU.load_active_universe(tmp_path)
