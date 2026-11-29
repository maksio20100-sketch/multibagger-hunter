"""Annual dataset and income-statement checks (milestone M2.3).

    check-statements   verify revenue against the filing's own income statement for the few companies the ledger alone cannot settle (live SEC requests,
                       at most two per company, within --budget; every response is kept as evidence)
    build              build the annual dataset, quality table, issues and MANIFEST from a ledger (offline; deterministic)

Needs SEC_USER_AGENT for check-statements (environment or .streamlit/secrets.toml). One 403 stops the run.
"""

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import active_universe  # noqa: E402
import annual_dataset as AD  # noqa: E402
import annual_extract as AE  # noqa: E402
import provenance  # noqa: E402
import sec_client  # noqa: E402
import sec_fetch  # noqa: E402

POLICY = ROOT / "config" / "freshness_policy.json"


def parse_as_of(text: str) -> datetime:
    if not text:
        return datetime.now(timezone.utc)
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("check-statements", "build"):
        p = sub.add_parser(name)
        p.add_argument("--ledger-dir", type=Path, required=True)
        p.add_argument("--out-dir", type=Path, required=True, help="holds statement_checks.csv and the dataset")
        p.add_argument("--as-of", default="", help="UTC moment, e.g. 2026-11-30T12:00:00Z (default: now)")
        p.add_argument("--basis", choices=[AE.ACCEPTANCE, AE.OBSERVED], default=AE.ACCEPTANCE)
        if name == "check-statements":
            p.add_argument("--evidence-dir", type=Path, required=True)
            p.add_argument("--budget", type=int, default=60)
    args = parser.parse_args()
    universe = active_universe.load_active_universe(ROOT)
    as_of = AE.AsOf(parse_as_of(args.as_of), args.basis)
    AE.assert_not_future(as_of, datetime.now(timezone.utc))
    policy = AE.FreshnessPolicy.load(POLICY)
    checks_path = args.out_dir / "statement_checks.csv"
    args.out_dir.mkdir(parents=True, exist_ok=True)
    if args.command == "check-statements":
        manifest = sec_fetch.Manifest(args.out_dir / "statement_manifest.csv", AD.STATEMENT_MANIFEST_COLUMNS, "run_context")
        run_id = f"stmt-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}"
        collector = sec_fetch.Collector(manifest, args.evidence_dir, run_id, fetch=sec_client.fetch_bytes, min_interval=0.2, request_budget=args.budget)
        try:
            added = AD.run_statement_checks(args.ledger_dir, universe.members, as_of, policy, checks_path, collector, run_id, lambda: datetime.now(timezone.utc))
        except (sec_fetch.CollectionBlocked, sec_fetch.BudgetExceeded) as exc:
            print(f"STOPPED: {exc}")
            sys.exit(2)
        for r in added:
            print(f"{r['cik']} {r['accession']} {r['status']} period_end={r['period_end']} revenue={r['value_usd']} ({r['label']})")
        print(f"{len(added)} filings checked, {collector.requests_made} requests")
    else:
        manifest = AD.build_dataset(args.ledger_dir, universe.members, as_of, POLICY, checks_path, args.out_dir, provenance.git_provenance(ROOT))
        print(f"{manifest['companies']} companies, {manifest['rows']} rows, {manifest['companies_with_issues']} with issues {manifest['issue_counts']}")


if __name__ == "__main__":
    main()
