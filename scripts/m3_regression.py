"""The M3 annual regression (milestone M3.4 acceptance): rebuild the ANNUAL dataset from the M3 ledger at the baseline as-of moment and compare it, byte for byte, with the
published M2 baseline recorded in verification/m3_baseline.json.

    python scripts/m3_regression.py --m3-ledger <folder> --statement-checks-dir <folder with the baseline statement_checks.csv + statement_manifest.csv> [--record out.json]

Exit code 0 only if annual.csv, issues.csv and quality.csv are byte-identical to the baseline; otherwise M3 stops and reports (it does not cut over).
"""
import argparse
import hashlib
import json
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import active_universe  # noqa: E402
import annual_dataset as AD  # noqa: E402
import annual_extract as AE  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--m3-ledger", type=Path, required=True)
    parser.add_argument("--statement-checks-dir", type=Path, required=True)
    parser.add_argument("--baseline", type=Path, default=ROOT / "verification" / "m3_baseline.json")
    parser.add_argument("--policy", type=Path, default=ROOT / "config" / "freshness_policy.json")
    parser.add_argument("--record", type=Path, default=None)
    args = parser.parse_args()
    baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
    base = baseline["annual_dataset"]
    universe = active_universe.load_active_universe(ROOT)
    as_of = AE.AsOf(datetime.strptime(base["as_of_utc"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc), base["basis"])
    out = Path(tempfile.mkdtemp(prefix="m3_regression_"))
    try:
        for name in ("statement_checks.csv", "statement_manifest.csv"):
            shutil.copyfile(args.statement_checks_dir / name, out / name)
        manifest = AD.build_dataset(args.m3_ledger, universe.members, as_of, args.policy, out / "statement_checks.csv", out)
        results = {}
        for name in ("annual.csv", "issues.csv", "quality.csv"):
            got = hashlib.sha256((out / name).read_bytes()).hexdigest()
            results[name] = {"baseline_sha256": base["sha256"][name], "rebuilt_sha256": got, "identical": got == base["sha256"][name]}
        policy_ok = manifest["inputs"]["freshness_policy_sha256"] == base["freshness_policy_sha256"]
        record = {"recorded_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "baseline_data_branch_head": baseline["data_branch_head"],
                  "baseline_source_commit": baseline["source_commit"], "m3_ledger_tree_sha256": manifest["inputs"]["ledger_tree_sha256"], "m3_scope_id": "m3-scope-1",
                  "as_of_utc": base["as_of_utc"], "freshness_policy_matches_baseline": policy_ok, "results": results,
                  "all_identical": all(r["identical"] for r in results.values())}
        print(json.dumps(record, indent=1))
        if args.record:
            args.record.parent.mkdir(parents=True, exist_ok=True)
            args.record.write_text(json.dumps(record, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        sys.exit(0 if record["all_identical"] and policy_ok else 1)
    finally:
        shutil.rmtree(out, ignore_errors=True)


if __name__ == "__main__":
    main()
