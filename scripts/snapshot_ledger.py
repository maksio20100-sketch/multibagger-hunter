"""Command-line tool for the snapshot ledger (format v2: see ledger_v2.py for the design).

Take a snapshot of the five audited fixture companies:
    python scripts/snapshot_ledger.py snapshot

Check that the ledger and the local evidence are intact:
    python scripts/snapshot_ledger.py verify              (quick)
    python scripts/snapshot_ledger.py verify --deep       (also re-reads every stored SEC file and compares)

Test a BACKUP copy of the evidence folder (also reports missing files):
    python scripts/snapshot_ledger.py verify --evidence-dir /path/to/backup/evidence --strict

Needs SEC_USER_AGENT (environment variable or .streamlit/secrets.toml), exactly like the app.
Evidence goes to evidence/ (git-ignored); the small ledger files go to data/ledger_v2/ (committable).
"""

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import ledger_v2  # noqa: E402
import provenance  # noqa: E402
import sec_client  # noqa: E402

FIXTURES = ["AAPL", "MSFT", "NVDA", "VRT", "GOOGL"]
LEDGER_DIR = ROOT / "data" / "ledger_v2"
EVIDENCE_DIR = ROOT / "evidence"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    snap = sub.add_parser("snapshot", help="download from the SEC, store evidence, append what changed to the ledger")
    snap.add_argument("--tickers", nargs="+", default=FIXTURES)
    snap.add_argument("--universe-id", default="m0-five-fixtures")
    snap.add_argument("--ledger-dir", type=Path, default=LEDGER_DIR)
    snap.add_argument("--evidence-dir", type=Path, default=EVIDENCE_DIR)

    check = sub.add_parser("verify", help="check ledger consistency and evidence fingerprints")
    check.add_argument("--ledger-dir", type=Path, default=LEDGER_DIR)
    check.add_argument("--evidence-dir", type=Path, default=EVIDENCE_DIR,
                       help="evidence folder to check (default: evidence/). Point this at a BACKUP copy to test it.")
    check.add_argument("--strict", action="store_true",
                       help="also fail if any evidence file the ledger lists is missing (use this for backups)")
    check.add_argument("--deep", action="store_true",
                       help="also rebuild each snapshot's state from the ledger and compare it with the stored SEC files")
    args = parser.parse_args()

    if args.command == "snapshot":
        prov = provenance.git_provenance(ROOT)
        summary = ledger_v2.run_snapshot(args.tickers, sec_client.fetch_bytes, args.ledger_dir, args.evidence_dir,
                                         args.universe_id, prov=prov)
        fields = prov.csv_fields()
        print(f"snapshot {summary['snapshot_id']}: {summary['sources']} SEC downloads stored as evidence")
        print(f"code: commit {fields['code_commit']} | source code modified: {fields['source_dirty']} "
              f"| generated data modified: {fields['data_dirty']}"
              + (f" | modified source files: {fields['source_dirty_paths']}" if fields["source_dirty_paths"] else ""))
        for capture in summary["captures"]:
            print(f"  {capture['ticker']:6} facts observed={capture['facts_observed']} (added {capture['facts_added']}, "
                  f"superseded {capture['facts_superseded']}, removed {capture['facts_removed']}, "
                  f"restored {capture['facts_restored']}) | filings observed={capture['filings_observed']} "
                  f"(added {capture['filings_added']})")
        print(f"ledger lines written: {summary['versions_written']} new version rows, {summary['events_written']} events "
              f"(plus {len(summary['captures'])} capture rows)")
    else:
        result = ledger_v2.verify_ledger(args.ledger_dir, args.evidence_dir, deep=args.deep)
        print("counts:", result["counts"])
        problems = list(result["problems"])
        missing = result["counts"].get("evidence_missing_locally", 0)
        if args.strict and missing:
            problems.append(f"{missing} evidence file(s) listed in the ledger are missing from {args.evidence_dir}")
        for problem in problems:
            print("PROBLEM:", problem)
        print("OK" if not problems else "NOT OK")
        sys.exit(0 if not problems else 1)


if __name__ == "__main__":
    main()
