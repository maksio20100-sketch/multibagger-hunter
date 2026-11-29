"""INDEPENDENT check of the seeded M2 ledger (M2.1). Standard library only: it imports NO project code.

It re-reads the raw SEC evidence (gzip files named by their SHA-256) and the ledger CSVs, and compares them with an independently written
specification of what the ledger must contain (the scope approved for M2, written out below, not read from the code that wrote the ledger).
Usage: python -I independent_ledger_check.py <repo_root>        writes coverage.csv next to this file; exit code 1 if anything fails.
"""
import csv, gzip, hashlib, json, subprocess, sys
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

ROOT = Path(sys.argv[1])
LED = ROOT / "data" / "ledger_engineering_v1"
EV = ROOT / "evidence" / "blobs"
OUT = Path(__file__).parent
problems, notes = [], []

# ---- the approved scope, written independently --------------------------------------------------------------------------------------------
REVENUE = ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueNet",
           "SalesRevenueGoodsNet", "SalesRevenueServicesNet", "HomeBuildingRevenue"]
OTHER = ["OperatingIncomeLoss", "NetCashProvidedByUsedInOperatingActivities", "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations",
         "PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets", "PaymentsForCapitalImprovements",
         "WeightedAverageNumberOfDilutedSharesOutstanding"]
SCOPE = {"us-gaap": set(REVENUE + OTHER), "dei": {"EntityPublicFloat", "EntityCommonStockSharesOutstanding"}}
NOTICES = {"25", "25-NSE", "15-12B", "15-12G", "15-15D", "15F-12B", "15F-12G", "NT 10-K", "NT 10-K/A", "NT 10-Q", "NT 10-Q/A", "8-A12B", "8-A12B/A"}


def in_scope_form(f): return f.startswith(("10-K", "10-Q")) or f in NOTICES


def sha(b): return hashlib.sha256(b).hexdigest()


def blob(h):
    raw = gzip.decompress((EV / f"{h}.gz").read_bytes())
    if sha(raw) != h: raise ValueError("fingerprint mismatch " + h)
    return raw


def csvrows(p):
    with open(p, newline="", encoding="utf-8") as f: return list(csv.DictReader(f))


# ---- universe and manifests ----------------------------------------------------------------------------------------------------------------
pointer = json.loads((ROOT / "data/universe/active_universe.json").read_text())
rev_dir = ROOT / Path(pointer["active_universe_file"]).parent
members = csvrows(rev_dir / "universe.csv")
ciks = sorted(int(m["cik"]) for m in members)
m1 = {r["url"]: r for r in csvrows(rev_dir / "inputs.csv")}
hist = {r["url"]: r for r in csvrows(LED / "fetch_manifest.csv")}
SUB = "https://data.sec.gov/submissions/CIK{:010d}.json"; FACTS = "https://data.sec.gov/api/xbrl/companyfacts/CIK{:010d}.json"
PAGE = "https://data.sec.gov/submissions/{}"

# ---- the ledger ----------------------------------------------------------------------------------------------------------------------------
captures, sources, snapshots = csvrows(LED / "captures.csv"), csvrows(LED / "sources.csv"), csvrows(LED / "snapshots.csv")
if len(snapshots) != 1: problems.append(f"expected 1 snapshot, found {len(snapshots)}")
cap_by = defaultdict(list)
for c in captures: cap_by[int(c["cik"])].append(c)
if sorted(cap_by) != ciks: problems.append("captured CIKs differ from the active universe")
if any(len(v) != 1 for v in cap_by.values()): problems.append("a company has more than one capture")
snapshot_id = snapshots[0]["snapshot_id"] if snapshots else ""

coverage, tot = [], Counter()
for cik in ciks:
    cap = cap_by[cik][0]; row = {"cik": cik}
    sub_row, facts_row = m1.get(SUB.format(cik)), m1.get(FACTS.format(cik))
    try:
        main = json.loads(blob(sub_row["sha256"])); facts = json.loads(blob(facts_row["sha256"]))
    except Exception as e:
        problems.append(f"CIK{cik}: raw evidence unreadable: {e}"); continue
    if cap["submissions_sha256"] != sub_row["sha256"] or cap["companyfacts_sha256"] != facts_row["sha256"]:
        problems.append(f"CIK{cik}: capture names different evidence than the manifest")
    pages = []
    for p in main.get("filings", {}).get("files", []):
        pr = hist.get(PAGE.format(p["name"]))
        if not pr or pr["outcome"] != "OK": problems.append(f"CIK{cik}: page {p['name']} not stored"); continue
        pages.append(pr["sha256"]); 
    if cap["submission_pages_sha256"] != ";".join(pages):
        problems.append(f"CIK{cik}: capture page fingerprints differ from the manifest")
    # facts
    expected_f = set()
    for tax, concepts in facts["facts"].items():
        for name, node in concepts.items():
            if name in SCOPE.get(tax, ()):
                for unit, entries in node["units"].items():
                    for e in entries:
                        expected_f.add((tax, name, unit, e.get("start") or "", e.get("end") or "", str(e.get("val")), e.get("accn") or "", e.get("form") or "", e.get("filed") or ""))
    got_f = {(r["taxonomy"], r["concept"], r["unit"], r["start"], r["end"], r["val"], r["accn"], r["form"], r["filed"]) for r in csvrows(LED / "facts" / f"CIK{cik:010d}.csv")}
    if expected_f != got_f: problems.append(f"CIK{cik}: facts differ from the raw evidence ({len(expected_f - got_f)} missing, {len(got_f - expected_f)} extra)")
    # filings
    blocks = [main["filings"]["recent"]] + [json.loads(blob(h)) for h in pages]
    expected_s, blank_raw = set(), 0
    for b in blocks:
        for i, form in enumerate(b["form"]):
            if in_scope_form(form):
                acc = b["acceptanceDateTime"][i] if i < len(b["acceptanceDateTime"]) else ""
                expected_s.add((b["accessionNumber"][i], form, b["filingDate"][i], acc or "", b["reportDate"][i] or ""))
                blank_raw += 0 if acc else 1
    led_s = csvrows(LED / "filings" / f"CIK{cik:010d}.csv")
    got_s = {(r["accession_number"], r["form"], r["filing_date"], r["acceptance_datetime"], r["report_date"]) for r in led_s}
    if expected_s != got_s: problems.append(f"CIK{cik}: filings differ from the raw evidence ({len(expected_s - got_s)} missing, {len(got_s - expected_s)} extra)")
    blank_led = sum(1 for r in led_s if not r["acceptance_datetime"])
    if blank_led != blank_raw: problems.append(f"CIK{cik}: blank acceptance timestamps differ (raw {blank_raw}, ledger {blank_led}): a value was filled in or lost")
    # coverage figures
    annual = defaultdict(dict)
    for (tax, name, unit, start, end, val, accn, form, filed) in got_f:
        if tax == "us-gaap" and name in REVENUE and unit == "USD" and form.startswith("10-K") and start and 350 <= (date.fromisoformat(end) - date.fromisoformat(start)).days <= 380:
            annual[end].setdefault(name, set()).add(val)
    row.update(fact_versions=len(got_f), filings=len(led_s), annual_revenue_periods=len(annual),
               latest_annual_revenue_end=max(annual) if annual else "", revenue_concepts_present=len({c for d in annual.values() for c in d}),
               has_float=any(t[1] == "EntityPublicFloat" for t in got_f), has_diluted_shares=any(t[1] == "WeightedAverageNumberOfDilutedSharesOutstanding" and t[7].startswith("10-K") for t in got_f),
               has_operating_income=any(t[1] == "OperatingIncomeLoss" and t[7].startswith("10-K") for t in got_f),
               has_operating_cash_flow=any(t[1].startswith("NetCashProvidedByUsedInOperatingActivities") and t[7].startswith("10-K") for t in got_f),
               has_capex=any(t[1] in ("PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets", "PaymentsForCapitalImprovements") and t[7].startswith("10-K") for t in got_f),
               earliest_periodic_filing=min((r["filing_date"] for r in led_s if r["form"].startswith(("10-K", "10-Q"))), default=""),
               latest_fact_filed=max((t[8] for t in got_f), default=""), blank_acceptance=blank_led,
               notices_since_2025_06=";".join(sorted({f"{r['form']}@{r['filing_date']}" for r in led_s if r["form"] in NOTICES and r["filing_date"] >= "2025-06-01" and not r["form"].startswith("8-A")})))
    row["revenue_staleness_flag"] = "STALE_REVENUE" if row["latest_annual_revenue_end"] and (date.fromisoformat(snapshot_id[:4] + "-" + snapshot_id[4:6] + "-" + snapshot_id[6:8]) - date.fromisoformat(row["latest_annual_revenue_end"])).days > 730 else ""
    coverage.append(row)
    tot["facts"] += len(got_f); tot["filings"] += len(led_s); tot["blank_acceptance"] += blank_led

# ---- evidence integrity: every download the ledger names is re-hashed from the stored file ---------------------------------------------------
bad = 0
for s in sources:
    try: blob(s["sha256"])
    except Exception: bad += 1
if bad: problems.append(f"{bad} evidence files in sources.csv are missing or fail their fingerprint")
notes.append(f"evidence files re-hashed: {len({s['sha256'] for s in sources})} distinct (of {len(sources)} source rows)")

# ---- the transaction chain, re-implemented -------------------------------------------------------------------------------------------------
entries = sorted((json.loads(p.read_text()) for p in (LED / "journal").glob("*.json")), key=lambda e: (e["prepared_seq"], e["txn_id"]))
last = {}
open_txn = 0
for e in entries:
    if not (LED / "journal" / f"{e['txn_id']}.commit").exists(): open_txn += 1; continue
    for op in e["ops"]:
        data = (LED / op["path"]).read_bytes()
        if len(data) < op["post_size"] or sha(data[: op["post_size"]]) != op["post_sha256"]: problems.append(f"{op['path']}: committed prefix altered ({e['txn_id']})")
        if op["path"] in last and last[op["path"]] != (op["pre_size"], op["pre_sha256"]): problems.append(f"{op['path']}: chain broken at {e['txn_id']}")
        last[op["path"]] = (op["post_size"], op["post_sha256"])
for path, (size, _) in last.items():
    if (LED / path).stat().st_size != size: problems.append(f"{path}: bytes beyond the last committed transaction")
if open_txn: problems.append(f"{open_txn} open journal transactions")
notes.append(f"journal: {len(entries)} transactions, all committed, chain intact" if not open_txn else "journal has open transactions")

# ---- the older ledgers are untouched (compared with what git committed) --------------------------------------------------------------------
dirty = subprocess.run(["git", "status", "--porcelain", "--", "data/ledger_v2", "data/ledger", "data/processed"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
if dirty: problems.append("the M0 ledger / v0 ledger / processed dataset differ from git: " + dirty[:200])
notes.append("M0 ledger (data/ledger_v2), frozen v0 ledger (data/ledger) and data/processed: identical to the committed versions" if not dirty else "")

with open(OUT / "coverage.csv", "w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=list(coverage[0]), lineterminator="\n"); w.writeheader(); w.writerows(coverage)
print(f"companies checked: {len(coverage)} | fact versions {tot['facts']} | filings {tot['filings']} | blank acceptance timestamps {tot['blank_acceptance']} | snapshot {snapshot_id}")
for n in notes: print("  note:", n)
stale = [r["cik"] for r in coverage if r["revenue_staleness_flag"]]
print("  flagged STALE_REVENUE (latest annual revenue older than 2 years at the seed):", stale or "none")
print("PROBLEMS:", len(problems))
for p in problems[:20]: print("  ", p)
sys.exit(1 if problems else 0)
