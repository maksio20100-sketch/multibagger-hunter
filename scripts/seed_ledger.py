"""Build the M2 ledger for the active universe from stored evidence (milestone M2.1).

    fetch-history-pages   the ONLY command that uses the network: download the older filing-list pages (about 70 requests) through the
                          shared fetch layer, store them as evidence and record them in the fetch manifest. Resumable; stops on a 403.
    seed                  offline: write the ledger for all companies of the active universe from stored evidence (journalled; resumable)
    verify                check the seeded ledger (v2 checks, deep re-read of the raw evidence, history chain, universe coverage)
    status                is the ledger clean, recoverable after an interruption, corrupt, or lost?
    recover               resolve interrupted transactions (verifies file prefixes and checksums first; refuses rather than guesses)

The M0 ledger (data/ledger_v2) and the frozen v0 ledger (data/ledger) are never touched.
"""

import argparse
import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import active_universe  # noqa: E402
import ledger  # noqa: E402
import ledger_journal as J  # noqa: E402
import ledger_seed  # noqa: E402
import provenance  # noqa: E402
import sec_client  # noqa: E402
import sec_fetch  # noqa: E402

LEDGER_DIR = ROOT / "data" / "ledger_engineering_v1"
EVIDENCE_DIR = ROOT / "evidence"
FETCH_COLUMNS = sec_fetch.BASE_COLUMNS + ["server_date", "run_context"]


def m1_manifest(universe: active_universe.ActiveUniverse) -> Path:
    return ROOT / "data" / "universe" / universe.universe_id / "revisions" / universe.revision / "inputs.csv"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--ledger-dir", type=Path, default=LEDGER_DIR)
    parser.add_argument("--evidence-dir", type=Path, default=EVIDENCE_DIR)
    sub = parser.add_subparsers(dest="command", required=True)
    f = sub.add_parser("fetch-history-pages")
    f.add_argument("--budget", type=int, default=150, help="most requests this run may make")
    sub.add_parser("seed")
    v = sub.add_parser("verify"); v.add_argument("--shallow", action="store_true", help="skip the deep re-read of the raw evidence")
    sub.add_parser("status")
    sub.add_parser("recover")
    args = parser.parse_args()

    universe = active_universe.load_active_universe(ROOT)
    manifest_path = args.ledger_dir / "fetch_manifest.csv"

    if args.command == "fetch-history-pages":
        with open(m1_manifest(universe), newline="", encoding="utf-8") as handle:
            m1 = {r["url"]: r for r in csv.DictReader(handle)}
        manifest = sec_fetch.Manifest(manifest_path, FETCH_COLUMNS, "run_context")
        collector = sec_fetch.Collector(manifest, args.evidence_dir, context="m2.1 history pages", fetch=sec_client.fetch_bytes,
                                        min_interval=0.2, request_budget=args.budget)
        wanted = failed = 0
        try:
            for member in sorted(universe.members, key=lambda m: m.cik):
                row = m1[sec_client.SUBMISSIONS_URL.format(cik=member.cik10)]
                main_list = json.loads(ledger.read_blob(args.evidence_dir, row["sha256"]))
                for page in main_list.get("filings", {}).get("files", []):
                    wanted += 1
                    result = collector.get("submissions_page", page["name"], sec_client.SUBMISSIONS_FILE_URL.format(name=page["name"]),
                                           sec_fetch.valid_json)
                    if result.outcome not in (sec_fetch.OK, sec_fetch.NOT_FOUND):
                        failed += 1
        except sec_fetch.CollectionBlocked as exc:
            print(f"STOPPED: the SEC refused a request (403). Wait, then re-run to resume. ({exc})")
            sys.exit(3)
        except sec_fetch.BudgetExceeded as exc:
            print(f"STOPPED: {exc}")
            sys.exit(2)
        print(f"history pages wanted {wanted}, requests made this run {collector.requests_made}, not stored: {failed}")
        sys.exit(0 if not failed else 2)

    if args.command == "seed":
        evidence, problems = ledger_seed.gather_evidence(universe, m1_manifest(universe), manifest_path, args.evidence_dir)
        if problems:
            print("CANNOT SEED: missing evidence")
            for p in problems[:20]:
                print("  ", p)
            sys.exit(2)
        prov = provenance.git_provenance(ROOT)
        summary = ledger_seed.seed_ledger(universe, evidence, args.ledger_dir, args.evidence_dir, prov=prov, progress=print)
        print(summary)
        sys.exit(0)

    if args.command == "verify":
        result = ledger_seed.verify_seed(universe, args.ledger_dir, args.evidence_dir, deep=not args.shallow)
        print("counts:", result["counts"])
        for p in result["problems"]:
            print("PROBLEM:", p)
        print("OK" if result["ok"] else "NOT OK")
        sys.exit(0 if result["ok"] else 1)

    if args.command == "status":
        print(J.classify_state(args.ledger_dir))
        return

    if args.command == "recover":
        with J.WriterLock(args.ledger_dir, run_id="recover"):
            print(J.recover(args.ledger_dir, args.evidence_dir))


if __name__ == "__main__":
    main()
