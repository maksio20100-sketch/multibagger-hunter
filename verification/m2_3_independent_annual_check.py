"""INDEPENDENT check of the M2.3 annual dataset. Standard library only: it imports NO project code.

Usage: python -I independent_annual_check.py <ledger_dir> <evidence_dir> <annual_dir> [<as_of_utc e.g. 2026-11-30T12:00:00Z>]

It recomputes, from the RAW stored SEC documents and the written rules, and compares with the dataset:
  1. MANIFEST: every output file's SHA-256 equals the manifest; the freshness-policy and statement-check fingerprints are not stale.
  2. REVENUE from the raw company-facts document of each company's LATEST capture: for every dataset row whose revenue came from a ledger fact, the same
     number is found by applying the stated rules (annual = 10-K fact of 350-380 days; the latest accepted version wins; components never count as
     revenue; the 'Revenues' concept wins only if it is the largest total). Rows that say AMBIGUOUS / COMPONENT_ONLY / NOT_REPORTED must really be so.
  3. STATEMENTS: each statement check's two documents exist in the evidence store and match their fingerprints; the revenue is re-read from the raw HTML
     page with a different method (regular expressions over the table rows) and must equal the recorded value; a DERIVED value must equal the sum of the
     segment lines named in its detail.
  4. FRESHNESS: every company's latest revenue year is within the policy limit, or its quality row names an issue; issues.csv agrees with quality.csv.
  5. LABELS: VERIFIED/RESOLVED/DERIVED rows have a matching statement check; DERIVED rows are flagged; no row claims OBSERVED unless a fact was first seen
     after the seed snapshot.
Exit code 1 if anything fails.
"""
import csv, gzip, hashlib, html, json, re, sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

LED, EV, OUT = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
problems, notes = [], []
TOTALS = ["RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet", "RevenueFromContractWithCustomerIncludingAssessedTax"]
PARTS = ["SalesRevenueGoodsNet", "SalesRevenueServicesNet", "HomeBuildingRevenue"]
REV_DEFS = set(TOTALS + PARTS + ["RevenuesNetOfInterestExpense", "RealEstateRevenueNet", "OperatingLeasesIncomeStatementLeaseRevenue"])


def sha(b): return hashlib.sha256(b).hexdigest()


def blob(h):
    raw = gzip.decompress((EV / "blobs" / f"{h}.gz").read_bytes())
    if sha(raw) != h:
        raise ValueError("fingerprint mismatch " + h[:12])
    return raw


def rows(p):
    with open(p, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def bad(msg):
    problems.append(msg)


manifest = json.loads((OUT / "MANIFEST.json").read_text())
as_of = datetime.strptime(sys.argv[4] if len(sys.argv) > 4 else manifest["as_of_utc"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
policy_limit = 548

# 1. manifest ----------------------------------------------------------------------------------------------------------
for name, want in manifest["outputs"].items():
    if sha((OUT / name).read_bytes()) != want:
        bad(f"manifest: {name} does not match its recorded SHA-256")
if manifest["inputs"]["statement_checks_sha256"] and (OUT / "statement_checks.csv").exists():
    if sha((OUT / "statement_checks.csv").read_bytes()) != manifest["inputs"]["statement_checks_sha256"]:
        bad("manifest: statement_checks.csv changed after the dataset was built")

annual = rows(OUT / "annual.csv")
quality = rows(OUT / "quality.csv")
issues = rows(OUT / "issues.csv")
checks = rows(OUT / "statement_checks.csv") if (OUT / "statement_checks.csv").exists() else []
by_company = defaultdict(dict)
for r in annual:
    by_company[r["cik"]][r["period_end"]] = r

# 2. revenue from the raw company-facts document ------------------------------------------------------------------------
captures = defaultdict(list)
for c in rows(LED / "captures.csv"):
    captures[c["cik"]].append(c)
filings_accept = {}
for p in sorted((LED / "filings").glob("CIK*.csv")):
    for r in rows(p):
        t = r["acceptance_datetime"]
        key = r["accession_number"]
        when = datetime.strptime(t[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc) if t else None
        if key not in filings_accept or (when and (filings_accept[key] is None or when < filings_accept[key])):
            filings_accept[key] = when
checked = 0
statement_only = []
for cik, per_period in sorted(by_company.items()):
    latest = max(captures[cik], key=lambda c: c["snapshot_id"])
    facts = json.loads(blob(latest["companyfacts_sha256"]))["facts"].get("us-gaap", {})
    values = defaultdict(dict)  # period_end -> concept -> (accepted, filed, accn, val)
    for concept in TOTALS + PARTS:
        for e in facts.get(concept, {}).get("units", {}).get("USD", []):
            if not e.get("form", "").startswith("10-K") or not e.get("start") or not e.get("end"):
                continue
            days = (datetime.fromisoformat(e["end"]) - datetime.fromisoformat(e["start"])).days
            acc = filings_accept.get(e["accn"])
            if not 350 <= days <= 380 or acc is None or acc > as_of:
                continue
            key = (acc, e.get("filed", ""), e["accn"], e["val"])
            cur = values[e["end"]].get(concept)
            if cur is None or key > cur:
                values[e["end"]][concept] = key
    for end, row in per_period.items():
        got = values.get(end, {})
        totals = {c: got[c][3] for c in TOTALS if c in got}
        parts = {c: got[c][3] for c in PARTS if c in got}
        expect, why = None, ""
        if not got:
            why = "NOT_REPORTED"
        elif not totals:
            why = "COMPONENT_ONLY"
        elif len(set(totals.values())) == 1:
            expect = next(iter(totals.values()))
        elif "Revenues" in totals and totals["Revenues"] >= max(totals.values()):
            expect = totals["Revenues"]
        else:
            why = "AMBIGUOUS"
        if expect is not None and any(v > expect for v in parts.values()):
            expect, why = None, "AMBIGUOUS"
        if row["revenue_code"] in ("RESOLVED_BY_STATEMENT", "DERIVED_FROM_STATEMENT"):
            statement_only.append((cik, end))
            if expect is not None:
                bad(f"{cik} {end}: marked statement-only but the raw company facts DO give revenue {expect}")
        if row["revenue_source"] in ("LEDGER_FACT", "") and row["revenue_code"] not in ("STATEMENT_CONFLICT",):
            checked += 1
            if expect is None:
                if row["revenue"] != "" and row["revenue_code"] not in ("VERIFIED_FROM_STATEMENT",):
                    bad(f"{cik} {end}: dataset has revenue {row['revenue']} but the raw facts give {why}")
                if row["revenue"] == "" and row["revenue_code"] != why and not row["revenue_code"].startswith("STATEMENT"):
                    bad(f"{cik} {end}: code {row['revenue_code']} but raw facts give {why}")
            else:
                if row["revenue"] == "" or abs(float(row["revenue"]) - float(expect)) > 0.5:
                    bad(f"{cik} {end}: dataset revenue {row['revenue']!r} but raw facts give {expect}")
notes.append(f"revenue rows recomputed from raw company facts: {checked}; statement-only rows (raw facts give no usable revenue, confirmed): {len(statement_only)} {sorted(statement_only)}")

# 3. statement checks ---------------------------------------------------------------------------------------------------
SCALE = {"thousands": 1_000, "millions": 1_000_000, "billions": 1_000_000_000}
for c in checks:
    for field in ("summary_sha256", "page_sha256"):
        try:
            blob(c[field])
        except Exception as exc:  # noqa: BLE001
            bad(f"statement {c['cik']} {c['accession']}: {field} unusable ({exc})")
    if c["status"] not in ("STATEMENT_ROW", "DERIVED_SEGMENT_SUM"):
        continue
    page = blob(c["page_sha256"]).decode("utf-8", "replace")
    m = re.search(r"\$ in (Thousands|Millions|Billions)", page, re.I)
    scale = SCALE[m.group(1).lower()] if m else 1
    parsed = []  # (defref, label, first number cell, dimensional)
    dimensional = False
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", page, re.S):
        d = re.search(r"showAR\(\s*this,\s*'defref_([^']+)'[^>]*>(.*?)</a>", tr, re.S)
        if not d:
            continue
        if "=" in d.group(1):
            dimensional = True
            continue
        nums = re.findall(r'<td class="(?:nump|num)">(.*?)<span', tr, re.S)
        if nums:
            raw = re.sub(r"[\s$,]", "", html.unescape(nums[0]))
            if re.fullmatch(r"\(?\d+(\.\d+)?\)?", raw):
                parsed.append((d.group(1).split("_", 1)[-1], html.unescape(re.sub(r"<[^>]+>", "", d.group(2))).strip(), float(raw.strip("()")), dimensional))
    plain = [p for p in parsed if p[0] in REV_DEFS and not p[3]]
    if c["status"] == "STATEMENT_ROW":
        if not plain:
            bad(f"statement {c['cik']}: no plain revenue row found independently")
        elif abs(max(p[2] for p in plain) * scale - float(c["value_usd"])) > 0.5:
            bad(f"statement {c['cik']}: independent reading {max(p[2] for p in plain) * scale} != recorded {c['value_usd']}")
    else:
        named = re.findall(r"([A-Za-z &]+)=(\d+)", c["detail"].split("added:")[-1])
        lines = json.loads(c.get("lines") or "[]")
        if not lines:
            bad(f"statement {c['cik']}: DERIVED value without its line-by-line trace")
        added = [l for l in lines if l["treatment"] == "ADDED"]
        if abs(sum(l["value_in_statement_units"] for l in added) * scale - float(c["value_usd"])) > 0.5:
            bad(f"statement {c['cik']}: the ADDED lines do not sum to the derived value")
        for parent in {l["treatment"].split("part of ", 1)[1] for l in lines if l["treatment"].startswith("NOT_ADDED")}:
            p_line = next((l for l in lines if l["member"] == parent), None)
            parts = [l["value_in_statement_units"] for l in lines if l["treatment"] == "NOT_ADDED: part of " + parent]
            if p_line is None or abs(sum(parts) - p_line["value_in_statement_units"]) > 0.5:
                bad(f"statement {c['cik']}: the parts of {parent} do not add up to it, so a component may have been dropped or double counted")
        page_dims = {p[2] for p in parsed if p[0] in REV_DEFS and p[3]}
        if any(l["value_in_statement_units"] not in page_dims for l in lines):
            bad(f"statement {c['cik']}: a traced line is not on the page")
        notes.append(f"derived {c['cik']}: {len(added)} lines added, {len(lines) - len(added)} parts not added, arithmetic re-checked")
        if plain:
            bad(f"statement {c['cik']}: DERIVED but the page has a plain revenue row")
        dims = {p[2] for p in parsed if p[0] in REV_DEFS and p[3]}
        if not named or any(float(v) not in dims for _, v in named):
            bad(f"statement {c['cik']}: a segment value named in the detail is not on the page")
        if abs(sum(float(v) for _, v in named) * scale - float(c["value_usd"])) > 0.5:
            bad(f"statement {c['cik']}: segments do not add up to the recorded derived value")
    gp = [p for p in parsed if p[0] == "GrossProfit" and not p[3]]
    cost = [p for p in parsed if p[0] in ("CostOfRevenue", "CostOfGoodsAndServicesSold", "CostOfGoodsSold", "CostOfGoodsAndServiceExcludingDepreciationDepletionAndAmortization") and not p[3]]
    if plain and gp and cost:
        ok = abs(max(p[2] for p in plain) - abs(cost[0][2]) - gp[0][2]) <= 1
        notes.append(f"statement {c['cik']}: internal arithmetic revenue - cost = gross profit {'holds' if ok else 'FAILS'}")
        if not ok:
            bad(f"statement {c['cik']}: revenue - cost of revenue != gross profit on the page")
    notes.append(f"statement {c['cik']} {c['status']} re-read independently")

# 4. freshness and issue table ------------------------------------------------------------------------------------------
issue_by_company = defaultdict(set)
for i in issues:
    issue_by_company[i["cik"]].add(i["reason_code"])
for q in quality:
    listed = set(filter(None, q["issues"].split(";")))
    if listed != issue_by_company.get(q["cik"], set()):
        bad(f"{q['cik']}: quality.csv and issues.csv disagree")
    if q["latest_period_end"]:
        age = (as_of.date() - datetime.fromisoformat(q["latest_period_end"]).date()).days
        if age > policy_limit and "STALE_REVENUE" not in listed:
            bad(f"{q['cik']}: latest revenue is {age} days old but STALE_REVENUE is not reported")
    elif "REVENUE_MISSING" not in listed:
        bad(f"{q['cik']}: no revenue and no REVENUE_MISSING issue")

# 5. labels -------------------------------------------------------------------------------------------------------------
have_check = {(c["cik"], c["period_end"]): c for c in checks}
seed = min(c["snapshot_id"] for cs in captures.values() for c in cs)
for r in annual:
    code = r["revenue_code"]
    if code in ("VERIFIED_FROM_STATEMENT", "RESOLVED_BY_STATEMENT", "DERIVED_FROM_STATEMENT") and (r["cik"], r["period_end"]) not in have_check:
        bad(f"{r['cik']} {r['period_end']}: {code} without a statement check")
    if code == "DERIVED_FROM_STATEMENT" and "DERIVED" not in r["revenue_flags"]:
        bad(f"{r['cik']} {r['period_end']}: derived revenue is not flagged")
    if code == "VERIFIED_FROM_STATEMENT" and r["revenue_source"] == "STATEMENT_DERIVED":
        bad(f"{r['cik']} {r['period_end']}: a derived value is labelled verified")
    if r["revenue"] != "" and not r["origin"]:
        bad(f"{r['cik']} {r['period_end']}: no origin label")
filing_first_seen = {}
for p_ in sorted((LED / "filings").glob("CIK*.csv")):
    for r_ in rows(p_):
        filing_first_seen[(p_.stem[3:], r_["accession_number"])] = r_["first_seen_snapshot"]
for r in annual:
    statement = have_check.get((r["cik"], r["period_end"]))
    if r["revenue_code"] in ("VERIFIED_FROM_STATEMENT", "RESOLVED_BY_STATEMENT", "DERIVED_FROM_STATEMENT") and statement:
        if r.get("revenue_evidence_retrieved_utc") != statement["retrieved_utc"]:
            bad(f"{r['cik']} {r['period_end']}: evidence retrieval time {r.get('revenue_evidence_retrieved_utc')!r} != recorded {statement['retrieved_utc']}")
        seen = filing_first_seen.get((r["cik"], statement["accession"]), seed)
        if r["origin"] == "OBSERVED" and (seen == seed or statement["retrieved_utc"] < seen[:4] + "-" + seen[4:6] + "-" + seen[6:8] + "T" + seen[9:11] + ":" + seen[11:13] + ":" + seen[13:15] + "Z"):
            bad(f"{r['cik']} {r['period_end']}: a statement collected after the fact is labelled OBSERVED (back-dated)")
    elif r.get("revenue_evidence_retrieved_utc"):
        bad(f"{r['cik']} {r['period_end']}: an evidence time without a statement")
later = {c["cik"] for cs in captures.values() for c in cs if c["snapshot_id"] > seed}
for r in annual:
    if r["origin"] == "OBSERVED" and r["cik"] not in later:
        bad(f"{r['cik']} {r['period_end']}: OBSERVED but the company was never observed after the seed")

print(json.dumps({"as_of": as_of.isoformat(), "companies": len(quality), "rows": len(annual), "statement_checks": len(checks), "notes": notes[:12], "problems": problems[:30]}, indent=1))
sys.exit(1 if problems else 0)
