# annual_engineering_v1 (engineering use only)

Written by the pipeline (`annual_dataset.build_dataset`) together with every publication of this dataset; the folder is replaced as a whole, so this note travels with it.

* NOT survivorship-bias-free and NOT for backtesting: the Nov-2026 engineering universe.
* Rows marked RECONSTRUCTED are placed in time from a later observation by filing acceptance time; they are not verified point-in-time data. OBSERVED means the
  pipeline itself saw the filing arrive.
* `MANIFEST.json` fingerprints every input and output (ledger, policies, statement checks, source commit, environment) and states the as-of moment and basis.
* `statement_checks.csv` holds the income-statement verifications with each document's TRUE retrieval time; the dataset column `revenue_evidence_retrieved_utc` repeats it.
  Verification is never back-dated. A DERIVED revenue (segment lines added) is labelled as such and is never called verified consolidated revenue.
* Research data, not investment advice.
