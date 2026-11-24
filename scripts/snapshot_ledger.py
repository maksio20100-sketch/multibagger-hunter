"""Command-line tool for the snapshot ledger (see ledger.py for the design).

Take a snapshot of the five audited fixture companies:
    python scripts/snapshot_ledger.py snapshot

Check that the ledger and the local evidence are intact:
    python scripts/snapshot_ledger.py verify

Needs SEC_USER_AGENT (environment variable or .streamlit/secrets.toml), exactly like the app.
Evidence goes to evidence/ (git-ignored); the small ledger files go to data/ledger/ (committable).
"""

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import ledger  # noqa: E402
import sec_client  # noqa: E402

FIXTURES = ["AAPL", "MSFT", "NVDA", "VRT", "GOOGL"]
LEDGER_DIR = ROOT / "data" / "ledger"
EVIDENCE_DIR = ROOT / "evidence"


def git_info() -> tuple:
    """Short commit hash of the code that ran, and whether it had uncommitted edits."""
    try:
        commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True,
                                text=True, check=True).stdout.strip()
        dirty = bool(subprocess.run(["git", "status", "--porcelain"], cwd=ROOT, capture_output=True,
                                    text=True, check=True).stdout.strip())
        return commit, dirty
    except Exception:
        return "unknown", False


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    snap = sub.add_parser("snapshot", help="download from the SEC, store evidence, update the ledger")
    snap.add_argument("--tickers", nargs="+", default=FIXTURES)
    snap.add_argument("--universe-id", default="m0-five-fixtures")
    sub.add_parser("verify", help="check ledger consistency and evidence fingerprints")
    args = parser.parse_args()

    if args.command == "snapshot":
        commit, dirty = git_info()
        summary = ledger.run_snapshot(args.tickers, sec_client.fetch_bytes, LEDGER_DIR, EVIDENCE_DIR,
                                      args.universe_id, code_commit=commit, code_dirty=dirty)
        print(f"snapshot {summary['snapshot_id']}: {summary['sources']} SEC downloads stored as evidence")
        for ticker, counts in summary["per_company"].items():
            print(f"  {ticker:6} " + ", ".join(f"{k}={v}" for k, v in sorted(counts.items())))
    else:
        result = ledger.verify_ledger(LEDGER_DIR, EVIDENCE_DIR)
        print("counts:", result["counts"])
        for problem in result["problems"]:
            print("PROBLEM:", problem)
        print("OK" if result["ok"] else "NOT OK")
        sys.exit(0 if result["ok"] else 1)


if __name__ == "__main__":
    main()
