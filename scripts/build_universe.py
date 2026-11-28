"""Build the engineering universe (milestone M1). Run `--help` on each command.

    collect   download the SEC inputs (the only command that uses the network). Resumable: re-run after any stop.
    report    classify the population from STORED evidence and write the dry-run report (no company is selected)
    draw      the final deterministic draw (needs --confirm-final; never overwrites an existing universe)
    verify    check the stored evidence against the manifest (point --evidence-dir at a backup to test it)

Typical dry run:   collect  ->  report
Final draw (only after the configuration and seed are frozen and committed):   draw --confirm-final
"""

import argparse
import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import provenance  # noqa: E402
import sec_client  # noqa: E402
import universe as U  # noqa: E402
import universe_build as B  # noqa: E402
import universe_inputs as I  # noqa: E402

DEFAULT_CONFIG = ROOT / "config" / "universe_engineering_v1.json"
EVIDENCE = ROOT / "evidence"


def out_dir_for(cfg: U.Config) -> Path:
    return ROOT / "data" / "universe" / cfg.universe_id


def open_manifest(cfg: U.Config, out_dir: Path) -> I.Manifest:
    manifest = I.Manifest(out_dir / "inputs.csv")
    other = manifest.config_hashes() - {cfg.sha256}
    if other:
        sys.exit("REFUSED: the stored inputs were collected under a different configuration. A changed config means a NEW "
                 "universe version (new universe_id); it must never silently reuse or rewrite an existing version's inputs.")
    frozen = out_dir / "config.json"
    if frozen.exists() and U.config_hash(json.loads(frozen.read_text())) != cfg.sha256:
        sys.exit("REFUSED: this universe version already has a different frozen config.json.")
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--evidence-dir", type=Path, default=EVIDENCE)
    parser.add_argument("--revision", default=None, help="write/read a corrected REVISION of this universe under revisions/<name> "
                        "(same config, seed and allocation; r1 rules: filing-based eligibility). The original is never touched.")
    sub = parser.add_subparsers(dest="command", required=True)
    c = sub.add_parser("collect"); c.add_argument("--limit", type=int, default=None, help="only crawl the first N candidates (testing)")
    sub.add_parser("report")
    d = sub.add_parser("draw"); d.add_argument("--confirm-final", action="store_true"); d.add_argument("--offline", action="store_true")
    v = sub.add_parser("verify"); v.add_argument("--strict", action="store_true")
    args = parser.parse_args()

    cfg = U.load_config(args.config)
    out_dir = out_dir_for(cfg)
    if args.revision:
        if args.command in ("collect", "report"):
            sys.exit("REFUSED: `collect` and `report` work on the original universe version; a revision only re-decides from its inputs.")
        base, out_dir = out_dir, out_dir / "revisions" / args.revision
        out_dir.mkdir(parents=True, exist_ok=True)
        for name in ("inputs.csv", "config.json"):  # the revision starts from a COPY of the original's frozen inputs; the original stays untouched
            if not (out_dir / name).exists():
                shutil.copy2(base / name, out_dir / name)
    manifest = open_manifest(cfg, out_dir)

    if args.command == "collect":
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "config.json").write_text(json.dumps(cfg.raw, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        collector = I.Collector(manifest, args.evidence_dir, cfg.sha256, fetch=sec_client.fetch_bytes)
        try:
            summary = B.collect_inputs(cfg, collector, progress=lambda s: print(s, flush=True), limit=args.limit)
        except I.CollectionBlocked as exc:
            print(f"STOPPED: the SEC refused a request (403). Wait 10-15 minutes, then re-run `collect` to resume. ({exc})")
            sys.exit(3)
        print("collect:", summary)
        sys.exit(0 if summary["complete"] else 2)

    if args.command == "verify":
        result = I.verify_manifest(manifest, args.evidence_dir, strict=args.strict)
        print({k: result[k] for k in ("verified", "missing", "corrupted")})
        for problem in result["problems"]:
            print("PROBLEM:", problem)
        print("OK" if result["ok"] else "NOT OK")
        sys.exit(0 if result["ok"] else 1)

    offline = I.Collector(manifest, args.evidence_dir, cfg.sha256, fetch=None, offline=True)
    rows, meta = B.classify_population(cfg, offline)
    meta["frame_problems"] = meta.pop("frame_problems")

    if args.command == "report":
        B.write_candidates(out_dir / "candidates.csv", rows)
        text = B.dry_run_report(cfg, rows, meta, manifest, args.evidence_dir)
        (out_dir / "dry_run_report.md").write_text(text, encoding="utf-8")
        print(text)
        return

    # draw
    if not args.confirm_final:
        sys.exit("REFUSED: the final draw needs --confirm-final (and a frozen, committed config and seed).")
    if (out_dir / "universe.csv").exists():
        sys.exit("REFUSED: this universe version already exists. Never overwritten; create a new version instead.")
    collector = I.Collector(manifest, args.evidence_dir, cfg.sha256, fetch=None if args.offline else sec_client.fetch_bytes,
                            offline=args.offline)
    try:
        result = B.run_final_draw(cfg, rows, collector, filing_checks=bool(args.revision))
    except U.Unresolved as exc:
        sys.exit(f"REFUSED: {exc}")
    except I.CollectionBlocked as exc:
        sys.exit(f"STOPPED: the SEC refused a request (403): {exc}. Re-run later; finished work is kept.")
    prov = provenance.git_provenance(ROOT)
    B.write_draw_outputs(out_dir, cfg, result, manifest, prov.csv_fields(), collector.requests_made,
                         datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), revision_mode=bool(args.revision))
    print("draw complete" if result.complete else f"draw BLOCKED on {result.blocked_on}; fix and re-run (nothing was skipped)")
    sys.exit(0 if result.complete else 2)


if __name__ == "__main__":
    main()
