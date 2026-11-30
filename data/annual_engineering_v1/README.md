# annual_engineering_v1 (engineering use only)

Built by `scripts/annual.py` (and, once the cloud pipeline publishes, by `scripts/pipeline_cloud.py`) from the ledger in `data/ledger_engineering_v1`.
Current contents: built from clean source commit 73bbba7 on `main`, acceptance basis, as of 2026-11-29T23:50:00Z. NOT survivorship-bias-free, NOT for
backtesting; every row is RECONSTRUCTED history (placed in time by filing acceptance from one later observation), not verified point-in-time data.
`MANIFEST.json` fingerprints every input and output. `statement_checks.csv` holds the income-statement verifications with the line-by-line trace of derived
revenue and each document's TRUE retrieval time (`retrieved_utc`; the dataset column `revenue_evidence_retrieved_utc`); verification is never back-dated.
