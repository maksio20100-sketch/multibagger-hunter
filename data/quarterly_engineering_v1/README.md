# quarterly_engineering_v1 (engineering use only)

Written by the pipeline (`quarterly_dataset.build_quarterly_dataset`) with every publication of this dataset.

* NOT survivorship-bias-free and NOT for backtesting (the Nov-2026 engineering universe). RECONSTRUCTED rows are placed in time from a later observation by filing acceptance time;
  they are not verified point-in-time data.
* Every value is REPORTED (read from a filing), DERIVED (by a written formula from compatible inputs, listed in `inputs`) or EMPTY with a reason `code`. Nothing is estimated:
  a missing metric is `NOT_REPORTED`, missing debt is never zero, EPS and weighted shares are never derived, and a TTM is only computed from consistent periods.
* `inputs` (derived values only) lists each input as `role|concept|start|end|value|accession|form|accepted_utc|first_seen`; a reported value names its filing in `accession`. The as-of moment and
  basis of the whole dataset are in `MANIFEST.json`, not repeated per row (so an unchanged value is byte-identical from one publication to the next).
* `check` says how a value was cross-checked and whether the check was INDEPENDENT; a check that is only the same arithmetic says `NOT_INDEPENDENT` and is not verification.
* `currentness` is CURRENT only if the company has no freshness issue (overdue filing, stale filings, deregistration, missing facts, unsettled revenue); `freshness.csv` says why not.
* `calendar.csv` is each company's fiscal calendar as built from its own filings; periods are never identified by duration alone.
* `MANIFEST.json` fingerprints every input and output. Research data, not investment advice.
