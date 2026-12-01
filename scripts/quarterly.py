"""Build the quarterly dataset from a ledger (milestone M3.6). `build` is offline and deterministic; `check-statements` makes at most two SEC requests per flagged filing.

    python scripts/quarterly.py check-statements --ledger-dir <ledger folder> --out-dir <folder> --evidence-dir evidence [--budget 40]
    python scripts/quarterly.py build --ledger-dir <ledger folder> --out-dir <folder> [--as-of 2026-12-01T15:25:28Z] [--basis acceptance|observed]

The ledger may be the M2 ledger (metrics outside its scope are labelled OUT_OF_LEDGER_SCOPE) or the M3 ledger. An as-of moment in the future is refused.
"""
import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import active_universe  # noqa: E402
import annual_extract as AE  # noqa: E402
import provenance  # noqa: E402
import quarterly_dataset as QD  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["build", "check-statements"])
    parser.add_argument("--evidence-dir", type=Path, default=ROOT / "evidence")
    parser.add_argument("--budget", type=int, default=40)
    parser.add_argument("--ledger-dir", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--as-of", default="")
    parser.add_argument("--basis", choices=[AE.ACCEPTANCE, AE.OBSERVED], default=AE.ACCEPTANCE)
    parser.add_argument("--policy", type=Path, default=ROOT / "config" / "quarterly_freshness_policy.json")
    args = parser.parse_args()
    moment = datetime.strptime(args.as_of, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) if args.as_of else datetime.now(timezone.utc)
    as_of = AE.AsOf(moment, args.basis)
    AE.assert_not_future(as_of, datetime.now(timezone.utc))
    universe = active_universe.load_active_universe(ROOT)
    checks_path = args.out_dir / "statement_checks_quarterly.csv"
    if args.command == "check-statements":
        import annual_dataset as AD
        import quarterly_freshness as QF
        import sec_client
        import sec_fetch
        args.out_dir.mkdir(parents=True, exist_ok=True)
        manifest = sec_fetch.Manifest(args.out_dir / "statement_manifest_quarterly.csv", AD.STATEMENT_MANIFEST_COLUMNS, "run_context")
        run_id = f"qstmt-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}"
        collector = sec_fetch.Collector(manifest, args.evidence_dir, run_id, fetch=sec_client.fetch_bytes, min_interval=0.2, request_budget=args.budget)
        failures = []
        try:
            added = QD.run_quarterly_statement_checks(args.ledger_dir, universe.members, as_of, QF.QuarterlyFreshnessPolicy.load(args.policy), checks_path, collector, run_id,
                                                      lambda: datetime.now(timezone.utc), failures)
        except (sec_fetch.CollectionBlocked, sec_fetch.BudgetExceeded) as exc:
            print(f"STOPPED: {exc}")
            sys.exit(2)
        for r in added:
            print(f"{r['cik']} {r['accession']} {r['form']} {r['status']} period_end={r['period_end']} revenue={r['value_usd']} ({r['label']})")
        print(f"{len(added)} filings checked, {collector.requests_made} requests, {len(failures)} failures")
        return
    manifest = QD.build_quarterly_dataset(args.ledger_dir, universe.members, as_of, args.policy, args.out_dir, provenance.git_provenance(ROOT), statement_checks_path=checks_path)
    print(f"{manifest['companies']} companies, {manifest['quarterly_rows']} quarterly rows, {manifest['ttm_rows']} TTM rows; currentness {manifest['currentness_counts']}; "
          f"issues {manifest['issue_counts']}")


if __name__ == "__main__":
    main()
