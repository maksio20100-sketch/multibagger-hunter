"""Seed the M3 ledger offline from the M2 ledger's stored evidence (milestone M3.4).

    python scripts/seed_ledger_m3.py --source-ledger <M2 ledger folder> --target-ledger <NEW folder> [--evidence-dir evidence]
    python scripts/seed_ledger_m3.py verify --source-ledger ... --target-ledger ...      (replay check + deep re-read under the M3 scope)

No network. The M2 ledger folder is only read. Run it on a local branch of its own (see docs/M3_STATUS.md), never on the branch the cloud pipeline writes.
"""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import active_universe  # noqa: E402
import ledger_seed  # noqa: E402
import m3_metrics  # noqa: E402
import m3_seed  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", nargs="?", choices=["seed", "verify"], default="seed")
    parser.add_argument("--source-ledger", type=Path, required=True)
    parser.add_argument("--target-ledger", type=Path, required=True)
    parser.add_argument("--evidence-dir", type=Path, default=ROOT / "evidence")
    args = parser.parse_args()
    universe = active_universe.load_active_universe(ROOT)
    if args.command == "seed":
        print(json.dumps(m3_seed.seed_m3(args.source_ledger, args.evidence_dir, args.target_ledger, universe, progress=print), indent=1, default=str))
    replay = m3_seed.replay_matches_baseline(args.source_ledger, args.target_ledger)
    verify = ledger_seed.verify_seed(universe, args.target_ledger, args.evidence_dir, scope=m3_metrics.M3)
    print(json.dumps({"replay_matches_the_m2_ledger": replay, "verify_under_the_m3_scope": verify}, indent=1, default=str))
    sys.exit(0 if replay["ok"] and verify["ok"] else 1)


if __name__ == "__main__":
    main()
