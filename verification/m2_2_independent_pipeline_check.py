"""INDEPENDENT check of a pipeline ledger and its publish target (M2.2). Standard library only: it imports NO project code.

Usage: python -I independent_pipeline_check.py <ledger_dir> <evidence_dir> <target_dir> [<state_dir>]
Checks (all re-implemented here from the written rules):
  1. for every company, the ledger's ACTIVE versions at its LATEST capture equal what that capture's raw evidence contains (scope written below);
  2. no duplicate versions; events refer to real versions; every capture's snapshot has a snapshot row, in time order;
  3. the transaction journal chain: every committed prefix intact, no open transactions, no bytes beyond the last commit;
  4. the publish target: lease versions are consecutive; every checkpoint and every LATEST_VERIFIED record was written by the HOLDER of the lease version
     it names; verified points at an existing checkpoint; every tree file and every evidence file at the target matches its fingerprint.
Exit code 1 if anything fails.
"""
import csv, gzip, hashlib, json, sys
from collections import defaultdict
from pathlib import Path

LED, EV, TGT = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
STATE = Path(sys.argv[4]) if len(sys.argv) > 4 else None
problems = []
REVENUE = ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueNet",
           "SalesRevenueGoodsNet", "SalesRevenueServicesNet", "HomeBuildingRevenue"]
OTHER = ["OperatingIncomeLoss", "NetCashProvidedByUsedInOperatingActivities", "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations",
         "PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets", "PaymentsForCapitalImprovements",
         "WeightedAverageNumberOfDilutedSharesOutstanding"]
SCOPE = {"us-gaap": set(REVENUE + OTHER), "dei": {"EntityPublicFloat", "EntityCommonStockSharesOutstanding"}}
NOTICES = {"25", "25-NSE", "15-12B", "15-12G", "15-15D", "15F-12B", "15F-12G", "NT 10-K", "NT 10-K/A", "NT 10-Q", "NT 10-Q/A", "8-A12B", "8-A12B/A"}


def sha(b): return hashlib.sha256(b).hexdigest()
def blob(h):
    raw = gzip.decompress((EV / "blobs" / f"{h}.gz").read_bytes())
    if sha(raw) != h: raise ValueError("fingerprint mismatch")
    return raw
def rows(p):
    p = Path(p)
    if not p.exists(): return []
    with open(p, newline="", encoding="utf-8") as f: return list(csv.DictReader(f))


snapshots = rows(LED / "snapshots.csv"); captures = rows(LED / "captures.csv"); events = rows(LED / "events.csv")
ids = [s["snapshot_id"] for s in snapshots]
if ids != sorted(ids) or len(set(ids)) != len(ids): problems.append("snapshot ids are not unique and in time order")
for c in captures:
    if c["snapshot_id"] not in ids: problems.append(f"capture {c['cik']} {c['snapshot_id']} has no snapshot row")
per_company_captures = defaultdict(list)
for c in captures: per_company_captures[c["cik"]].append(c)
for cik, caps in per_company_captures.items():
    if len({c["snapshot_id"] for c in caps}) != len(caps): problems.append(f"CIK{cik}: two captures in one snapshot")

checked = 0
for cik, caps in sorted(per_company_captures.items()):
    last = sorted(caps, key=lambda c: c["snapshot_id"])[-1]
    try:
        main = json.loads(blob(last["submissions_sha256"])); facts = json.loads(blob(last["companyfacts_sha256"]))
        pages = [json.loads(blob(h)) for h in last["submission_pages_sha256"].split(";") if h]
    except Exception as e:
        problems.append(f"CIK{cik}: evidence of the latest capture unreadable ({e})"); continue
    exp_f = set()
    for tax, concepts in facts["facts"].items():
        for name, node in concepts.items():
            if name in SCOPE.get(tax, ()):
                for unit, es in node["units"].items():
                    for e in es: exp_f.add((tax, name, unit, e.get("start") or "", e.get("end") or "", str(e.get("val")), e.get("accn") or "", e.get("form") or "", e.get("filed") or ""))
    exp_s = set()
    for b in [main["filings"]["recent"]] + pages:
        for i, form in enumerate(b["form"]):
            if form.startswith(("10-K", "10-Q")) or form in NOTICES:
                exp_s.add((b["accessionNumber"][i], form, b["filingDate"][i], (b["acceptanceDateTime"][i] if i < len(b["acceptanceDateTime"]) else "") or "", b["reportDate"][i] or ""))
    for table, expected, key_cols in (("facts", exp_f, ["taxonomy", "concept", "unit", "start", "end", "val", "accn", "form", "filed"]),
                                      ("filings", exp_s, ["accession_number", "form", "filing_date", "acceptance_datetime", "report_date"])):
        versions = rows(LED / table / f"CIK{cik}.csv")
        seen = [v["version_id"] for v in versions]
        if len(seen) != len(set(seen)): problems.append(f"CIK{cik} {table}: duplicate version ids")
        # independent replay of the events up to the latest capture
        state = {v["version_id"]: "active" for v in versions if v["first_seen_snapshot"] <= last["snapshot_id"]}
        for e in events:
            if e["cik"] == cik and e["table"] == table and e["snapshot_id"] <= last["snapshot_id"] and e["version_id"] in state:
                if e["event"] in ("superseded", "removed"): state[e["version_id"]] = "ended"
                elif e["event"] == "restored": state[e["version_id"]] = "active"
            elif e["cik"] == cik and e["table"] == table and e["version_id"] not in {v["version_id"] for v in versions}:
                problems.append(f"CIK{cik} {table}: event for an unknown version")
        active = {tuple(v[c] for c in key_cols) for v in versions if state.get(v["version_id"]) == "active"}
        if active != expected: problems.append(f"CIK{cik} {table}: active ledger versions differ from the latest capture's raw evidence ({len(expected - active)} missing, {len(active - expected)} extra)")
    checked += 1

# ---- the transaction journal chain ---------------------------------------------------------------------------------------------------------
entries = sorted((json.loads(p.read_text()) for p in (LED / "journal").glob("*.json")), key=lambda e: (e["prepared_seq"], e["txn_id"])) if (LED / "journal").exists() else []
last_post, open_txn = {}, 0
for e in entries:
    if (LED / "journal" / f"{e['txn_id']}.rolledback").exists(): continue
    if not (LED / "journal" / f"{e['txn_id']}.commit").exists(): open_txn += 1; continue
    for op in e["ops"]:
        data = (LED / op["path"]).read_bytes()
        if len(data) < op["post_size"] or sha(data[: op["post_size"]]) != op["post_sha256"]: problems.append(f"{op['path']}: committed prefix altered ({e['txn_id']})")
        if op["path"] in last_post and last_post[op["path"]] != (op["pre_size"], op["pre_sha256"]): problems.append(f"{op['path']}: chain broken at {e['txn_id']}")
        last_post[op["path"]] = (op["post_size"], op["post_sha256"])
for path, (size, _) in last_post.items():
    if (LED / path).stat().st_size != size: problems.append(f"{path}: bytes beyond the last committed transaction")
if open_txn: problems.append(f"{open_txn} open journal transactions")

# ---- the publish target --------------------------------------------------------------------------------------------------------------------
def versions_of(folder): return [json.loads(p.read_text()) for p in sorted((TGT / folder).glob("*.json"))] if (TGT / folder).exists() else []
leases = sorted(versions_of("lease"), key=lambda r: r["version"])
if [l["version"] for l in leases] != list(range(1, len(leases) + 1)): problems.append("lease versions are not consecutive")
holder = {l["version"]: l["holder"] for l in leases}
for folder in ("checkpoints", "verified"):
    recs = sorted(versions_of(folder), key=lambda r: r["version"])
    if [r["version"] for r in recs] != list(range(1, len(recs) + 1)): problems.append(f"{folder}: versions are not consecutive")
    for r in recs:
        if holder.get(r["lease_version"]) != r["run_id"]: problems.append(f"{folder} {r['version']}: written by {r['run_id']} but lease version {r['lease_version']} belonged to {holder.get(r['lease_version'])}")
for v in versions_of("verified"):
    if not (TGT / "checkpoints" / f"{v['checkpoint_version']:06d}.json").exists(): problems.append("verified points at a checkpoint that does not exist")
# A git target keeps the tree copies of only the LATEST checkpoint and the one LATEST_VERIFIED points at (older trees stay in git history); the
# folder target keeps all. A tree is therefore REQUIRED for those two checkpoints, and checked wherever it is present.
all_checkpoints = versions_of("checkpoints")
required = set()
if all_checkpoints: required.add(max(c["version"] for c in all_checkpoints))
if versions_of("verified"): required.add(max(versions_of("verified"), key=lambda r: r["version"])["checkpoint_version"])
pruned = 0
for ck in all_checkpoints:
    for key in ("tree_sha256", "state_tree_sha256"):
        tree = TGT / "trees" / ck[key]
        if not tree.exists():
            if ck["version"] in required: problems.append(f"checkpoint {ck['version']}: {key} tree missing (it is the latest or the verified one)")
            else: pruned += 1
            continue
        for rel, meta in json.loads((tree / "TREE.json").read_text())["files"].items():
            if sha((tree / rel).read_bytes()) != meta["sha256"]: problems.append(f"tree {ck[key][:8]} file {rel} fails its fingerprint")
    for h in ck["evidence_sha256"]:
        p = TGT / "evidence" / "blobs" / f"{h}.gz"
        if not p.exists() or sha(gzip.decompress(p.read_bytes())) != h: problems.append(f"checkpoint {ck['version']}: evidence {h[:10]} missing or altered at the target")
print(f"companies checked: {checked} | captures {len(captures)} | snapshots {len(snapshots)} | events {len(events)} | journal transactions {len(entries)} | "
      f"lease versions {len(leases)} | checkpoints {len(versions_of('checkpoints'))} | verified records {len(versions_of('verified'))} | older trees pruned to git history {pruned}")
print("PROBLEMS:", len(problems))
for p in problems[:20]: print("  ", p)
sys.exit(1 if problems else 0)
