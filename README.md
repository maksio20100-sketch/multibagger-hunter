# Data branch (`data/m2-ledger-engineering-v1`)

This branch holds DATA ONLY: the ledger, the annual dataset, the pipeline's durable state (`pipeline/`: leases, checkpoints, evidence by SHA-256) and
verification records. The code lives on `main`; a published checkpoint records the source commit that produced it. The source files this branch inherited
when it was created (they stay in its history) were removed from its head so that nothing here can be mistaken for the running code.

Never force-push this branch: the pipeline's only lock is its fast-forward-only history. See `docs/M2_CLOUD.md` on `main`.
