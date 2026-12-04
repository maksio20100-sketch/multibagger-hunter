# Independent verification scripts (human-maintained)

These scripts live on `main` because people maintain them; the pipeline writes only to the data branch, so nothing here can race with an automated write.
Each one uses **only the Python standard library and imports no project code**: it re-reads raw documents and re-implements the written rules, so a bug in the project cannot hide itself.

| Script | Checks | Run with |
|---|---|---|
| `m2_1_independent_ledger_check.py` | the seeded ledger against the raw stored SEC evidence | `python -I verification/m2_1_independent_ledger_check.py <ledger_dir> <evidence_dir> ...` |
| `m2_2_independent_pipeline_check.py` | a pipeline ledger and its publish target (leases, checkpoints, trees, journal) | `python -I ... <ledger_dir> <evidence_dir> <target_dir> [<state_dir>]` |
| `m2_3_independent_annual_check.py` | the annual dataset: revenue recomputed from raw company facts, statements re-read, labels | `python -I ... <ledger_dir> <evidence_dir> <annual_dir>` |
| `m2_5_independent_remote_check.py` | the real remote on FRESH clones: history, leases, evidence, checkpoints, verified pointer, dataset, heartbeat, GitHub runs, secrets | `python -I ... <data clone> <status clone> <main clone> <github_runs.json>` |
| `m3_independent_quarterly_check.py` | (M3.6) the quarterly dataset recomputed from raw company facts (every stored raw document KNOWN by the as-of moment: snapshot id or retrieval time, whichever is later), and the `unreliable_inputs.csv` list re-derived. Since 2026-12-04 also: completeness established independently of the builder's manifest (required files, companies = the ledger's, every metric, shared fiscal slots, unique keys, every recent original XBRL 10-Q/10-K has a slot, TTM coverage), balance-sheet and cover-page values traced to raw instant facts, statement-sourced revenue checked against the stored statement page, and every TTM agreement claim re-added from the published quarters | see its docstring |
| `m3_independent_remote_check.py` | the remote check for the M3 data branch, derived from M2.5 (which stays byte-identical). Since 2026-12-04 it can verify a real M3 publication: M3 identity required, datasets resolved through `PUBLICATION.json` `folders`, the quarterly manifest checked, the publishing run found by its run id, every heartbeat matched to one GitHub publish job, other-ledger runs counted, restore records verified against the version they restore. Tested end to end (`tests/test_m3_remote_check.py`) and in the 2026-12-04 rehearsal | `LEDGER_FOLDER=ledger_engineering_v2 python -I ... <data clone> <status clone> <main clone> <github_runs.json>` (`KNOWN_COMMITS` / `FIRST_PUBLISHED` only for a stand-in remote) |

**Audit records are preserved where they were made.** The recorded results (`independent_check_result.json`, `remote_check_result_2026-12-01.json`, `coverage.csv`) and the earlier copies of these scripts stay on the data
branch under `data/pipeline_verification/`; they are history and are never moved or edited. A test (`tests/test_verification_scripts.py`) checks that the copies here are byte-identical to the audited ones, that they
compile, and that none imports project code.
New scripts and new recorded results go here (results under `verification/records/`), never to the data branch while automation is on (`docs/M2_OPERATIONS.md` section 3b).
