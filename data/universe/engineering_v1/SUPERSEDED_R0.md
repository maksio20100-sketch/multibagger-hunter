# Revision r0 is SUPERSEDED

The files in this folder (`universe.csv`, `draw_decisions.csv`, `run_record.json`, `candidates.csv`, `inputs.csv`) are revision **r0**, committed in `46e1294`. They are kept unchanged as the record of the first final draw.
**The active engineering universe is revision r1:** `revisions/r1/universe.csv` (see `../ACTIVE_AND_SUPERSEDED.md` and `../active_universe.json`).

Why: the owner's review and the follow-up audit found five selected companies that broke the approved eligibility rules: Park Hotels & Resorts (a REIT with SIC 7011), Pacira BioSciences and Integer Holdings (acquired; Forms 25
and 15 on the common stock), Accendra Health (common stock delisted by the NYSE) and SunPower (delinquent filer). r0 enforced those rules only through a SIC proxy.

Do not use r0 for new work. It can still be reproduced byte for byte (`git checkout 46e1294`, or the current code without `--revision`).
