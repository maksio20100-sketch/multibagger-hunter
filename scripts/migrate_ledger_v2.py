"""Migrate the v0 snapshot ledger to the v2 format, safely.

    python scripts/migrate_ledger_v2.py

Reads  data/ledger/     (v0, never modified)
Writes data/ledger_v2/  (only if every verification check passes; refuses to overwrite)

See ledger_migration.py for the safety rules and the list of checks. Needs the stored SEC evidence in
evidence/ for the deepest check (it is skipped, and reported as skipped, for any snapshot whose evidence is missing).
"""

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import ledger_migration  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--v0-dir", type=Path, default=ROOT / "data" / "ledger")
    parser.add_argument("--out-dir", type=Path, default=ROOT / "data" / "ledger_v2")
    parser.add_argument("--evidence-dir", type=Path, default=ROOT / "evidence")
    parser.add_argument("--require-evidence", action="store_true",
                        help="fail instead of skipping the deep check when any evidence file is missing")
    args = parser.parse_args()
    try:
        report = ledger_migration.migrate_v0_to_v2(args.v0_dir, args.out_dir, args.evidence_dir,
                                                   require_evidence=args.require_evidence)
    except ledger_migration.MigrationError as exc:
        print(f"MIGRATION ABORTED, nothing was changed: {exc}")
        sys.exit(1)
    print(f"migrated {report['records_migrated']} records from {len(report['snapshots'])} snapshots")
    print(f"checks passed: {report['checks_passed']} | deep evidence check: {report['deep_check']}")
    print(f"v0 ledger untouched: {report['v0_untouched']} | written to {args.out_dir}")


if __name__ == "__main__":
    main()
