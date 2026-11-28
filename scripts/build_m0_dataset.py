"""Build the small M0 processed dataset from the snapshot ledger's stored EVIDENCE.

    python scripts/build_m0_dataset.py

Reads the newest snapshot's stored SEC files (evidence/, local; found through data/ledger_v2/sources.csv), runs the existing audited
extraction (financials.build_annual_result), and writes:
    data/processed/annual_m0.csv            the annual tables for the five fixture companies
    data/processed/annual_m0.manifest.json  its receipt (fingerprint, row count, inputs, code version)

Because the inputs are the stored evidence (not a fresh download), anyone holding the same
evidence can rebuild an identical CSV. NOTE: this is a "latest view" dataset (restated values,
today's date for staleness flags), NOT a point-in-time dataset; that comes in milestone M2.
"""

import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pandas as pd  # noqa: E402

import dataset_loader  # noqa: E402
import financials  # noqa: E402
import ledger  # noqa: E402  (evidence-store helpers, shared with the v2 ledger)
import provenance  # noqa: E402

LEDGER_DIR = ROOT / "data" / "ledger_v2"
EVIDENCE_DIR = ROOT / "evidence"
OUT_DIR = ROOT / "data" / "processed"
CSV_NAME = "annual_m0.csv"


def main() -> None:
    sources = ledger.read_csv(LEDGER_DIR / "sources.csv")
    snapshot_id = max(s["snapshot_id"] for s in sources)
    facts_sources = [s for s in sources if s["snapshot_id"] == snapshot_id and s["kind"] == "companyfacts"]
    if not facts_sources:
        raise SystemExit("No companyfacts evidence found. Run scripts/snapshot_ledger.py snapshot first.")

    frames, inputs = [], []
    for source in sorted(facts_sources, key=lambda s: s["ticker"]):
        raw = json.loads(ledger.read_blob(EVIDENCE_DIR, source["sha256"]))  # fingerprint-checked
        result = financials.build_annual_result(raw, max_years=10)
        table = result.table.copy()
        table.insert(0, "entity_name", result.company_name)
        table.insert(0, "cik", result.cik)
        table.insert(0, "ticker", source["ticker"])
        frames.append(table)
        inputs.append({"ticker": source["ticker"], "cik": result.cik, "snapshot_id": snapshot_id,
                       "companyfacts_sha256": source["sha256"]})

    frame = pd.concat(frames, ignore_index=True)[dataset_loader.REQUIRED_COLUMNS]
    frame["fiscal_year"] = frame["fiscal_year"].astype("Int64")  # whole numbers (blank when unknown)
    frame["days"] = frame["days"].astype("Int64")
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    csv_path = OUT_DIR / CSV_NAME
    frame.to_csv(csv_path, index=False, lineterminator="\n")

    prov = provenance.git_provenance(ROOT)
    manifest = {
        "schema_version": 1,
        "dataset": "annual_m0",
        "mode": "latest_view (restated values, not point-in-time)",
        "generated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "code_commit": prov.commit,
        # True only if SOURCE CODE differs from the commit. Changes to generated data (data/, evidence/) and to
        # docs/tests are deliberately not counted; see provenance.py.
        "code_dirty": prov.source_dirty,
        "source_dirty_paths": prov.source_dirty_paths[:provenance.MAX_PATHS_RECORDED],
        "data_dirty": prov.data_dirty,
        "provenance_basis": "source_files_only",
        "csv_file": CSV_NAME,
        "csv_sha256": dataset_loader.sha256_file(csv_path),
        "rows": len(frame),
        "columns": list(frame.columns),
        "tickers": sorted({i["ticker"] for i in inputs}),
        "inputs": inputs,
    }
    dataset_loader.manifest_path_for(csv_path).write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {csv_path.relative_to(ROOT)}: {len(frame)} rows, {csv_path.stat().st_size:,} bytes, "
          f"sha256 {manifest['csv_sha256'][:12]}...")


if __name__ == "__main__":
    main()
