# ledger_engineering_v2 (M3 ledger; local branch, NOT published)

Scope `m3-scope-1` (the M2 scope plus gross profit, net income, EPS, cash, assets, liabilities, equity and the debt concepts), seeded OFFLINE by replaying the stored evidence that the
M2 ledger (`data/ledger_engineering_v1`, unchanged beside it) was seeded from: same snapshot id, same times, same fact and filing version ids for every M2 concept. No SEC request was made.
Everything in it is the single seed observation; earlier history is RECONSTRUCTED from it using filing acceptance times (the new concepts too). Engineering universe, NOT survivorship-bias-free, NOT for backtesting.
The annual dataset rebuilt from this ledger is byte-identical to the published M2 baseline: see `data/m3_regression/annual_regression_record.json`.
