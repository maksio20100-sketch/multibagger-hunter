# M1: the engineering universe (method, decisions and dry-run results)

Status: **dry run only.** No company has been selected. The final draw has not been run.
Config: `config/universe_engineering_v1.json` · Tool: `scripts/build_universe.py` · Output folder: `data/universe/engineering_v1/`

> **Purpose and limits.** The universe is a stratified **engineering test sample** for exercising the data pipeline across sizes
> and industries. It is **not** a statistically representative universe, it must **not** be used for backtesting, and no performance
> conclusion may be drawn from it. Selection uses only public float, industry and eligibility facts, never prices, returns or growth.
> Public float is a **size proxy**, not market capitalization: it is the value of shares held by non-affiliates on the last business
> day of the second fiscal quarter, so it excludes insiders and can be many months old.

## 1. How the selection works

1. **Population (offline, from stored evidence).** Start with the SEC exchange ticker list; keep companies with a ticker on NYSE or
   Nasdaq (one row per CIK). Read each company's most recent public float from the SEC's float "frames" (a **discovery** tool; revenue
   frames are not used at all).
2. **Float classification** (every company gets exactly one outcome and reason):
   `NO_FLOAT_FOUND` (none in the 16-quarter look-back) · `ZERO_FLOAT` · `FLOAT_SCALE_SUSPECT_LOW/HIGH` (implausible size, a possible scaling
   error) · `STALE_FLOAT` (older than 600 days; deliberately separate from NO_FLOAT_FOUND) · `BELOW_MIN_FLOAT` (under $50M) · otherwise a
   bucket and an age tier: **CURRENT** (up to 450 days) or **AGING** (451 to 600 days).
3. **Filing-list crawl** for companies with a usable float. Confirmed exclusions: not an operating company, float filing is not a 10-K,
   exchange not NYSE/Nasdaq, no SIC code, financials/REITs/SPACs (SIC 6000-6799), utilities (SIC 4900-4949, 4991), non-operating
   (SIC 9995). Survivors are the **candidate population**, each assigned to one of nine industry groups.
4. **Quotas.** Each bucket's quota (10/35/35/20) is split across industry groups in proportion to group size (largest remainder, at
   least one slot per non-empty group, ties by group id).
5. **Draw (not run yet).** Within each bucket and group, examine candidates in the order of `SHA-256(seed + CIK)`. For each one, apply the
   definitive **company-specific** checks from its own filings and cover page; accept until the quota fills.
6. **Definitive checks (draw stage).** From the company's own **company-facts** file, using only facts filed on or before the as-of date:
   at least 3 completed annual periods (otherwise `SHORT_HISTORY_TRACK`, the separate future track) and latest annual revenue of at least
   $100M (`REVENUE_BELOW_FLOOR`; a company with no recognised revenue concept is `REVENUE_NOT_FOUND`, a different reason, never "low"). From the
   10-K cover page: the shell-company box, a registered **common-stock** class (not only preferred/units/warrants/notes), and the float check below.
7. **Shortfalls.** If a group runs out of eligible companies its slots go to the other groups **in the same bucket** (round-robin by group id).
   Slots never cross buckets; if a bucket cannot fill, the shortfall is reported. No rule is ever relaxed.

## 2. Verifying the float against the real 10-K cover page

The SEC's staff notice **"Public Float Tagging Errors" (21 July 2025)** describes two recurring errors in the structured float data:
a **scaling error** (cover page says $78 million, tag says 78) and a **measurement-date error** (date tagged as the fiscal year-end although the
cover says the last business day of the second quarter). Matching the frames against the company-facts file cannot detect either, because both
carry the same tag. So:

* **Every candidate that reaches the final checks has its float and date compared with its actual 10-K cover page** (`cover_page.py`). The tagged value
  must match the cover's amount at the precision the cover states; the cover's date is recorded. A **value mismatch** (including suspected scaling)
  excludes the company (`FLOAT_COVER_MISMATCH`). A **date mismatch** with a matching value is accepted but flagged, and staleness is re-judged on the
  cover date. A cover that cannot be read is **UNRESOLVED**, never guessed.
* Cheaper structured-data screens run on everyone first (`FLOAT_SCALE_SUSPECT_LOW/HIGH`; `FLOAT_DATE_AT_FISCAL_YEAR_END` and `FLOAT_DATE_UNEXPECTED`
  comparing the float date with the filing's period of report).
* The 10-K document to read is taken from the filing list's own `primaryDocument` field (all 2,225 candidates have one); only if that is missing does the tool fall back to the largest non-exhibit file in the filing.
* The parser was validated against the five real cover pages we hold (Apple, Microsoft, NVIDIA, Vertiv, Alphabet): all five matched on value and date.

## 3. Reproducibility: frozen inputs + configuration + seed

* **Every download is kept** as compressed evidence (named by SHA-256) and listed in an append-only manifest (`inputs.csv`), **including rejected candidates'**
  evidence, because a fingerprint alone cannot reproduce a decision.
* The manifest records the **config hash** with every request. Inputs collected under one config can never be reused under another: a changed config is a
  new universe version (new `universe_id`).
* The draw's `--offline` mode reads **only** stored evidence; re-running it must give a byte-identical result even if the live SEC data has changed.
  An existing `universe.csv` is never overwritten.
* The run record stores the config hash, the **input-manifest fingerprint** (what data was used), the seed, the as-of date and the code provenance.

## 4. Confirmed exclusions versus unresolved data problems

| Outcome | Meaning | Effect |
|---|---|---|
| `EXCLUDED` + reason | The SEC (or the company's own filing) definitively says the company does not qualify, or the SEC says 404 | Recorded; never revisited |
| `UNRESOLVED` + reason | A data problem: failed or incomplete download, unreadable cover page, unverified security class | **Blocks the draw.** Never skipped or treated as an exclusion |

* Each request ends as **OK** (complete, valid, stored), **NOT_FOUND** (a real 404), **FAILED** (network error, server error, or truncated/invalid content: not
  evidence, retried next run) or **BLOCKED** (HTTP 403: the run stops).
* Resuming never repeats finished requests. The draw stops at the first unresolved candidate and, once it is resolved, gives exactly the result an uninterrupted
  run would have given (tested). A documented human override can be recorded in `manual_resolutions` inside the hashed config.

## 5. Bulk archives versus individual requests (decision: individual requests at this scale)

Sizes were measured **without downloading the archives** (HTTP HEAD for compressed size; HTTP byte ranges to read only each zip's table of contents, 88 MB transferred in total).

| | `submissions.zip` | `companyfacts.zip` | Both |
|---|---|---|---|
| Compressed download | 1.58 GB | 1.43 GB | **3.0 GB** (2 requests) |
| Extracted size | 5.8 GB | 19.6 GB | **25.4 GB** (or 3.0 GB if read in place from the zips) |
| Members | 1,000,152 | 20,629 | 1,020,781 |

| | Individual requests (chosen) | Bulk archives |
|---|---|---|
| Requests | about 4,000 (about 3,200 crawl + about 800 draw) | 2 |
| Data volume | about 2.6 GB decoded (before HTTP compression) | 3.0 GB compressed |
| Disk | only what is examined, about 0.2 to 0.3 GB compressed evidence | 3.0 GB minimum; 25.4 GB if extracted |
| Evidence/reproducibility | natural: each examined file is stored and fingerprinted | the archive is rebuilt nightly, so reproducing a result means **keeping the 3 GB zips**, beyond our $0 backup plan; we would still extract and store the needed members |
| Processing | simple, resumable per file | must index 1,020,781 members to find about 3,700 |
| Break-even | | bulk beats individual requests above roughly **720 companies needing both files** (or about 8,800 filing lists alone), i.e. for the future **discovery universe** |

At 100 companies the individual approach moves fewer bytes, needs no multi-gigabyte temporary storage, and produces exactly the per-company evidence we must keep.
Revisit the bulk archives when the discovery universe is built.

## 6. Dry-run results (executed 2026-11-28; no company selected)

**Resources.** 3,228 requests (1 ticker list, 16 float frames, 3,211 filing lists), **0 failed, 0 unresolved**; 0.43 GB decoded; 20.6 minutes (about 2.6 requests per
second, under our 6.6 cap and the SEC's 10); **3,228 evidence files, 68 MB compressed**; every file verified against its fingerprint. The evidence was backed up to the
two approved locations and verified there with `build_universe.py --evidence-dir <folder> verify --strict`.

**Population.** 6,022 companies with a ticker on NYSE or Nasdaq -> **2,225 candidates** for the draw, 3,797 confirmed exclusions, 0 unresolved.

| Confirmed exclusion | Companies | Notes |
|---|---|---|
| NO_FLOAT_FOUND | 1,839 | 374 look like ETFs/funds; the rest not individually investigated (new listings, foreign filers and others) |
| SIC_FINANCIAL_REAL_ESTATE_SPAC | 849 | |
| BELOW_MIN_FLOAT | 655 | float under $50M |
| ZERO_FLOAT | 209 | |
| STALE_FLOAT | 99 | float 606 to 1,428 days old (kept distinct from NO_FLOAT_FOUND) |
| SIC_UTILITY | 91 | |
| NO_SIC_CODE | 45 | mostly business-development / closed-end style companies (financial in spirit) |
| FLOAT_SCALE_SUSPECT_LOW / HIGH | 8 / 1 | listed for review; includes Universal Display, tagged at $6.8 **trillion** (almost certainly $6.8 billion) |
| NOT_OPERATING_COMPANY | 1 | a REIT filed as an investment entity |

**Candidates by bucket and group** (Healthcare is the largest group in every bucket):

| Bucket | G1 | G2 | G6 | G4 | G3 | G5 | G7 | G8 | G9 | Total | Slots |
|---|---|---|---|---|---|---|---|---|---|---|---|
| micro | 28 | 25 | 220 | 62 | 44 | 51 | 48 | 32 | 57 | 567 | 10 |
| small | 53 | 47 | 189 | 72 | 79 | 80 | 62 | 43 | 64 | 689 | 35 |
| mid | 35 | 39 | 73 | 49 | 91 | 63 | 66 | 29 | 69 | 514 | 35 |
| large | 21 | 36 | 52 | 74 | 69 | 63 | 59 | 28 | 53 | 455 | 20 |

Planned allocation (G1, G2, G6, G4, G3, G5, G7, G8, G9): micro 1,1,2,1,1,1,1,1,1 · small 3,2,10,4,4,4,3,2,3 · mid 2,3,5,3,6,4,5,2,5 · large 1,2,2,3,3,3,3,1,2.
G1 Energy & mining; G2 Materials & chemicals; G3 Industrials & construction; G4 Technology hardware & electronics; G5 Consumer goods & retail; G6 Healthcare;
G7 Software, internet & IT services; G8 Transportation, telecom & media; G9 Other services & unmapped.

**Data quality.**
* Float age among candidates: CURRENT 359, AGING 1,866 (84%). This is structural: most companies' latest float is dated 30 June 2025.
* Measurement-date screen (the SEC's error pattern): **25** candidates have a float date at the filing's fiscal year-end (for example Caterpillar and Brown-Forman) and **11** have an
  unexpected date. They remain candidates, flagged; the cover page decides at the draw.
* 113 multi-class companies (the float may cover one class), 136 floats from an amended 10-K/A, 243 companies in 35 SIC codes that the mapping sends to the catch-all group G9
  (mostly business services, hotels, education, consulting: genuinely "other services").
* Measured crawl pass rate (survive the industry, 10-K, exchange and operating-company screens): micro 67%, small 69%, mid 70%, large 72%.

**Reconciling the micro-cap figures.** 267/862 = **31.0%** is the share of all micro-float companies whose calendar-2025 revenue frame showed at least $100M, before any exclusion. The earlier "22%" was
31.0% x 75% x 95%, where 75% (not excluded by industry) and 95% (other eligibility) were **assumptions I did not label clearly**. Measured now: 67% survive the crawl screens (close to the assumed 71%),
and 40% of the 567 micro candidates show frame revenue of at least $100M (up to 64% counting those with no frame figure). Frames are used for this planning estimate **only**; no decision uses them.

**Draw-phase estimate (planning range).** About 125 to 155 companies examined, about 110 reaching the cover-page stage, roughly **350 to 380 requests (about 520 to 560 with a safety margin) and about 0.5 to 0.6 GB**.
This is lower than the earlier 700 to 1,000 request estimate, because the measured population is better than the assumptions. It assumes 90% of companies that pass revenue also pass the history, cover-page and
common-stock checks, which will only be known when the draw runs.

## 7. Proposed frozen configuration

`config/universe_engineering_v1.json`, SHA-256 `547ebeed6d468573af3de476e47256816a9e96805169273f2c1780965da0b8e4`, as-of date 2026-11-28, seed `multibagger-engineering-universe-v1`:
buckets micro $50M-<$300M (10), small $300M-<$2B (35), mid $2B-<$10B (35), large >=$10B (20); float tiers CURRENT <=450 days, AGING 451-600, STALE >600 (excluded as STALE_FLOAT);
plausible float $1M to $6T; 16-quarter frame look-back; NYSE and Nasdaq; at least 3 annual periods; revenue floor $100M; SIC exclusions 6000-6799, 4900-4949, 4991, 9995; nine industry groups; empty `manual_resolutions`.

**Any change to this file, even a one-line edit, changes the hash, and the stored inputs were collected under this hash.** The tool refuses to reuse them under a different config (re-collecting would take about 20 minutes).


## 8. Final draw (executed 2026-11-28, approved by the owner)

Result: 100 companies selected (micro 10, small 35, mid 35, large 20), 40 rejected, 0 unresolved; 140 examined; 266 SEC requests (152 company facts, 114 cover pages), all successful.
Files in `data/universe/engineering_v1/`: `universe.csv` (the selection), `draw_decisions.csv` (every decision, including rejections, with its evidence details), `run_record.json`
(config hash, input fingerprint, seed, code commit), `verification/` (independent re-check, the superseded draws kept for the record). Produced by code commit `0353953` from the frozen config, seed and inputs.

**The draw needed parser and reader fixes while running.** Each was a separate commit with regression tests built from the real cover wording; none changed the configuration, seed, thresholds or eligibility rules:
`6cae9dd` (Ring Energy: "registered under", letter check boxes, per-share price read as the float), `18016c3` (Neogen: float printed without a "$"; can confirm, never exclude),
`3e19e51` (Transocean: "Shares, $0.10 par value"), `669e578` (BorgWarner: words split by stray spaces), `754bc84` (Deere: "aggregate quoted market price"),
`951773e` and `c180614` (covers that name the float day without a date: see below), `6d109ed` (audit of nine wrongly excluded float "mismatches", wrong measurement dates, unread shell boxes),
`0353953` (Meritage Homes: `HomeBuildingRevenue`; unrecognised revenue-like concepts now stop the draw instead of excluding for "no revenue").

**Float date when the cover names the day but gives no date (decision of the owner).** The date is the end of the company's fiscal Q2, taken from its own us-gaap facts in its second-quarter 10-Q filings
(never from the tag; dei share-count dates are ignored), then the last weekday on or before it. Statuses: `VERIFIED_DATE_DERIVED` (the tag equals it) and `VERIFIED_DATE_DERIVED_CORRECTED` (the tag differs and is
replaced). Both require a matching dollar amount on the cover and the second-quarter wording; otherwise the candidate stays UNRESOLVED and the draw stops. In the selection: 5 confirmed, 1 corrected (Urban Outfitters,
tagged 2026-07-31, a date after its own filing). The float tier follows any corrected date.

**Verification.** All 100 selected pass an independent re-check that shares no code with the draw; the 37 revenue-based rejections were re-checked the same way. An offline replay in a clean clone from the backup
evidence, with network access blocked, reproduced `universe.csv` and `draw_decisions.csv` byte for byte. Both evidence backups hold the 3,508 files and pass the strict checks.

**Known limitations and judgment calls.** Float is a size proxy and 84 of 100 floats are AGING (none STALE). LP common units (Kimbell, Suburban Propane) and American depositary shares (Amarin) are excluded as not
common stock. TG Therapeutics is excluded because its cover states a 2024 measurement date (possibly a company typo, not confirmed). The revenue shown in `universe.csv` is the first standard concept and can be a component
of total revenue (Harley-Davidson, Sarepta); it is used only for the $100M floor and the history count, and period counts can understate history. 11 selected companies use the default industry group, 4 have a float that may
cover one share class, 4 take their float from an amended filing. Covers of candidates the draw never examined were not read.
