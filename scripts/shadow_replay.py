"""Shadow replay of the incremental pipeline on REAL stored evidence (offline, no network, nothing in the repository is changed).

The 100 companies' real filing lists and company facts (stored when the ledger was seeded) play the role of "today's SEC".
"Yesterday" is made by removing, for every 4th company, its NEWEST periodic filing from the filing list and that filing's facts from the company facts.
A ledger is seeded from "yesterday", and the pipeline then polls "today". It must:
  * detect exactly those companies (no false alarms for the other 75, whose filing lists are identical),
  * capture each of them once,
  * and end with a ledger holding exactly the same fact and filing versions as a ledger seeded directly from "today".

    python scripts/shadow_replay.py [--workdir DIR] [--data-ref data/m2-ledger-engineering-v1]
"""

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import active_universe  # noqa: E402
import ledger  # noqa: E402
import ledger_scope  # noqa: E402
import ledger_seed  # noqa: E402
import ledger_v2  # noqa: E402
import pipeline_engine as PE  # noqa: E402
import pipeline_state as PS  # noqa: E402
import publish_target as PT  # noqa: E402
import sec_client  # noqa: E402


def git_show(ref: str, path: str) -> bytes:
    return subprocess.check_output(["git", "show", f"{ref}:{path}"], cwd=ROOT)


def data_ref_available(ref: str) -> bool:
    return subprocess.run(["git", "rev-parse", "--verify", "--quiet", ref], cwd=ROOT, capture_output=True).returncode == 0


def drop_newest_periodic_filing(main: Dict[str, Any], facts: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any], str]:
    recent = main["filings"]["recent"]
    candidates = [(recent["acceptanceDateTime"][i], i) for i, form in enumerate(recent["form"]) if form.startswith(("10-K", "10-Q")) and recent["acceptanceDateTime"][i]]
    _, index = max(candidates)
    accession = recent["accessionNumber"][index]
    for key, values in recent.items():
        if isinstance(values, list) and len(values) > index:
            del values[index]
    for concepts in facts.get("facts", {}).values():
        for node in concepts.values():
            for unit, entries in node.get("units", {}).items():
                node["units"][unit] = [e for e in entries if e.get("accn") != accession]
    return main, facts, accession


def run_shadow(workdir: Path, data_ref: str, sample_every: int = 4) -> Dict[str, Any]:
    workdir = Path(workdir)
    universe = active_universe.load_active_universe(ROOT)
    real_evidence = ROOT / "evidence"
    m1_path = ROOT / "data" / "universe" / universe.universe_id / "revisions" / universe.revision / "inputs.csv"
    pages_manifest = workdir / "pages_manifest.csv"
    pages_manifest.write_bytes(git_show(data_ref, "data/ledger_engineering_v1/fetch_manifest.csv"))
    scratch_evidence = workdir / "evidence"
    shutil.copytree(real_evidence, scratch_evidence)

    # ---- "today": the real evidence, served by URL -------------------------------------------------------------------------------------
    today_items, problems = ledger_seed.gather_evidence(universe, m1_path, pages_manifest, real_evidence)
    assert not problems, problems[:3]
    served = {}
    for item in today_items:
        served[sec_client.SUBMISSIONS_URL.format(cik=item.member.cik10)] = item.submissions["sha256"]
        served[sec_client.COMPANYFACTS_URL.format(cik=item.member.cik10)] = item.companyfacts["sha256"]
        for page in item.pages:
            served[page["url"]] = page["sha256"]

    def fetch(url: str):
        return ledger.read_blob(real_evidence, served[url]), 200, {"Date": "Mon, 30 Nov 2026 12:00:00 GMT"}

    # ---- "yesterday": the same evidence minus the newest periodic filing of every Nth company ----------------------------------------
    sampled: Dict[str, str] = {}
    yesterday_items: List[ledger_seed.CompanyEvidence] = []
    for index, item in enumerate(sorted(today_items, key=lambda i: i.member.cik)):
        if index % sample_every:
            yesterday_items.append(item)
            continue
        main = json.loads(ledger.read_blob(real_evidence, item.submissions["sha256"]))
        facts = json.loads(ledger.read_blob(real_evidence, item.companyfacts["sha256"]))
        main, facts, accession = drop_newest_periodic_filing(main, facts)
        sampled[item.member.cik10] = accession
        sub_sha = ledger.store_blob(scratch_evidence, json.dumps(main).encode())
        facts_sha = ledger.store_blob(scratch_evidence, json.dumps(facts).encode())
        yesterday_items.append(ledger_seed.CompanyEvidence(item.member, dict(item.submissions, sha256=sub_sha), dict(item.companyfacts, sha256=facts_sha), item.pages))

    clock = {"now": datetime(2026, 11, 29, 23, 0, tzinfo=timezone.utc)}
    ledger_dir, state_dir = workdir / "ledger", workdir / "state"
    ledger_seed.seed_ledger(universe, yesterday_items, ledger_dir, scratch_evidence, now=lambda: clock["now"])
    shutil.copyfile(pages_manifest, ledger_dir / "fetch_manifest.csv")  # the older pages are already evidence; the capture manifest knows them

    # ---- run the pipeline against "today" ----------------------------------------------------------------------------------------------
    clock["now"] = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)
    target = PT.LocalDirTarget(workdir / "target")
    config = PS.PipelineConfig(min_interval=0, request_budget=400)
    ctx = PE.RunContext(universe=universe, ledger_dir=ledger_dir, evidence_dir=scratch_evidence, state_dir=state_dir, config=config, fetch=fetch,
                        now=lambda: clock["now"], run_id="shadow1", target=target)
    result = PE.run_pipeline(ctx)

    # ---- the reference: a ledger seeded straight from "today" -----------------------------------------------------------------------
    reference_dir = workdir / "reference"
    ledger_seed.seed_ledger(universe, today_items, reference_dir, real_evidence, now=lambda: clock["now"] + timedelta(hours=1))

    def versions(directory: Path) -> Dict[str, set]:
        out: Dict[str, set] = {}
        for table in ("facts", "filings"):
            for path in sorted((directory / table).glob("*.csv")):
                out.setdefault(table, set()).update((path.stem, r["version_id"]) for r in ledger.read_csv(path))
        return out
    got, want = versions(ledger_dir), versions(reference_dir)
    captured_ciks = set(result.captured)
    return {"companies": len(universe.members), "sampled": len(sampled), "captured": len(captured_ciks), "captured_equals_sampled": captured_ciks == set(sampled),
            "false_alarms": sorted(captured_ciks - set(sampled)), "missed": sorted(set(sampled) - captured_ciks),
            "ledgers_identical_in_content": got == want, "fact_versions": len(got["facts"]), "filing_versions": len(got["filings"]),
            "gate_passed": result.gate_passed, "gate_reasons": result.gate_reasons, "outcome": result.outcome, "requests": result.requests,
            "verify_problems": PE.verify_ledger_state(ctx), "target_problems": target.verify_published()}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--workdir", type=Path, default=None)
    parser.add_argument("--data-ref", default="data/m2-ledger-engineering-v1")
    args = parser.parse_args()
    workdir = args.workdir or Path(tempfile.mkdtemp(prefix="shadow_replay_"))
    workdir.mkdir(parents=True, exist_ok=True)
    result = run_shadow(workdir, args.data_ref)
    print(json.dumps(result, indent=1, sort_keys=True, default=str))
    sys.exit(0 if result["captured_equals_sampled"] and result["ledgers_identical_in_content"] and not result["verify_problems"] and not result["target_problems"] else 1)


if __name__ == "__main__":
    main()
