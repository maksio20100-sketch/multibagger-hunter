# Dry-run report: engineering_v1

*A stratified ENGINEERING TEST SAMPLE for exercising the data pipeline across sizes and industries. It is NOT a statistically representative universe, and it must not be used as a backtesting universe or to draw performance conclusions.*

- Config hash: `547ebeed6d468573af3de476e47256816a9e96805169273f2c1780965da0b8e4`  (as-of date 2026-11-28, seed `multibagger-engineering-universe-v1`)
- Input manifest fingerprint (what data was used): `7e12b19783a3e63ec4814eb73cd10ab14b16017264a537b5160b5d35f34ceefd`
- Size proxy: SEC dei:EntityPublicFloat: the market value of shares held by NON-AFFILIATES on the last business day of the company's second fiscal quarter. It is NOT market capitalization.
- **No company has been selected.** This report only describes the population and the planned allocation.

## 1. Population funnel

- Companies with a ticker on NYSE, Nasdaq: **6022**
- Candidates for the draw (POPULATION): **2225**
- Confirmed exclusions: **3797**
- UNRESOLVED (data problems, not exclusions): **0**

| Reason | Companies | Kind |
|---|---|---|
| NO_FLOAT_FOUND | 1839 | confirmed exclusion |
| SIC_FINANCIAL_REAL_ESTATE_SPAC | 849 | confirmed exclusion |
| BELOW_MIN_FLOAT | 655 | confirmed exclusion |
| ZERO_FLOAT | 209 | confirmed exclusion |
| STALE_FLOAT | 99 | confirmed exclusion |
| SIC_UTILITY | 91 | confirmed exclusion |
| NO_SIC_CODE | 45 | confirmed exclusion |
| FLOAT_SCALE_SUSPECT_LOW | 8 | confirmed exclusion |
| FLOAT_SCALE_SUSPECT_HIGH | 1 | confirmed exclusion |
| NOT_OPERATING_COMPANY | 1 | confirmed exclusion |

## 2. Candidate population by size bucket and industry group

| Bucket | G1 | G2 | G6 | G4 | G3 | G5 | G7 | G8 | G9 | Total | Quota |
|---|---|---|---|---|---|---|---|---|---|---|---|
| micro | 28 | 25 | 220 | 62 | 44 | 51 | 48 | 32 | 57 | 567 | 10 |
| small | 53 | 47 | 189 | 72 | 79 | 80 | 62 | 43 | 64 | 689 | 35 |
| mid | 35 | 39 | 73 | 49 | 91 | 63 | 66 | 29 | 69 | 514 | 35 |
| large | 21 | 36 | 52 | 74 | 69 | 63 | 59 | 28 | 53 | 455 | 20 |

Groups: G1 Energy & mining; G2 Materials & chemicals; G6 Healthcare; G4 Technology hardware & electronics; G3 Industrials & construction; G5 Consumer goods & retail; G7 Software, internet & IT services; G8 Transportation, telecom & media; G9 Other services & unmapped

## 3. Planned quota allocation (proportional, largest-remainder, at least one slot per non-empty group)

| Bucket | G1 | G2 | G6 | G4 | G3 | G5 | G7 | G8 | G9 | Slots |
|---|---|---|---|---|---|---|---|---|---|---|
| micro | 1 | 1 | 2 | 1 | 1 | 1 | 1 | 1 | 1 | 10 |
| small | 3 | 2 | 10 | 4 | 4 | 4 | 3 | 2 | 3 | 35 |
| mid | 2 | 3 | 5 | 3 | 6 | 4 | 5 | 2 | 5 | 35 |
| large | 1 | 2 | 2 | 3 | 3 | 3 | 3 | 1 | 2 | 20 |

*This allocation is based on the candidate population BEFORE revenue, history, common-stock and cover-page checks (those are company-specific and run in the draw). If a group runs out of eligible companies, its slots go to other groups in the same bucket.*

## 4. Data quality

- Float age tiers among candidates: CURRENT 359, AGING 1866 (limits: CURRENT up to 450 days, AGING up to 600, STALE beyond; STALE is excluded as STALE_FLOAT)
- Float measurement dates flagged against the filing's fiscal year-end (SEC's July 2025 error pattern): at fiscal year-end 25, unexpected 11, unknown 0
- Floats flagged as possible scaling errors: too small 8, too large 1
- Multi-class companies (float may cover one class): 113
- Float taken from an amended 10-K/A: 136
- Unmapped SIC codes sent to the default group: 243
- No exchange recorded in the filing list: 0
- Frame problems: none | frames found: 16

## 5. Resource usage

- Requests recorded: **3228** | by kind: {'float_frame': {'OK': 16}, 'submissions': {'OK': 3211}, 'tickers': {'OK': 1}}
- Data volume (decoded): **0.43 GB** | evidence stored: 3228 files, **68 MB** compressed on disk
- Time: 2026-11-28T22:05:25Z to 2026-11-28T22:26:04Z (20.6 minutes elapsed)

