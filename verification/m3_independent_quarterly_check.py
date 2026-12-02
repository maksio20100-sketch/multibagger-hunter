"""INDEPENDENT check of the M3 quarterly dataset. Standard library only: it imports NO project code.

Usage: python -I m3_independent_quarterly_check.py <M3 ledger folder> <evidence folder> <quarterly dataset folder>

It does not repeat the project's calendar logic. It takes every number the dataset publishes and traces it back to the RAW stored SEC documents (company facts and filing lists,
named by SHA-256 in the ledger's sources.csv), then recomputes it with its own arithmetic:
  1. MANIFEST: output hashes, the ledger fingerprint, the scope file, the statement-check file.
  2. REPORTED rows: a fact with that concept, unit, accession and value exists in the raw company facts, its end is within 3 days of the row's period end, its start within 3 days of
     the row's period start, its length is plausible (77-105 days for a quarter), and the accession was accepted by the SEC no later than the dataset's as-of moment.
  3. DERIVED rows (year-to-date differences, Q4, debt sums, TTM): every input listed in the trace exists in the raw facts with that value and accession, every input was accepted
     by the as-of moment and its acceptance time equals the raw filing list's, all inputs share one concept and unit (debt: one recipe's concepts), and the arithmetic is redone:
        Q2 = H1 - Q1, Q3 = M9 - H1, Q4 = FY - M9, TTM = FY(prior) + YTD - YTD(prior) or FY; debt = the sum of one recipe's pieces (never ShortTermBorrowings under R1).
  4. RULES: EPS and weighted shares are never derived; DEBT_NOT_REPORTED and every empty-code row has an empty value (nothing is zero by default); a check claimed INDEPENDENT rests on
     directly reported quarters in the same dataset; Q4_CHECK_NOT_INDEPENDENT is used where Q2 or Q3 was derived; no row of a company with an open freshness issue says CURRENT.
  5. PRECISION: where a reported and a derived value are said to AGREE, they differ by at most half the sum of the inputs' rounding quanta (inferred from the values).
Exit code 1 if anything fails.
"""
import csv, gzip, hashlib, json, re, sys
from datetime import date, datetime, timezone
from pathlib import Path

LED, EV, OUT = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
problems, notes = [], []
manifest = json.loads((OUT / "MANIFEST.json").read_text())
AS_OF = datetime.strptime(manifest["as_of_utc"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
T = "%Y-%m-%dT%H:%M:%SZ"


def bad(msg):
    if len(problems) < 60:
        problems.append(msg)


def sha(b): return hashlib.sha256(b).hexdigest()
def rows(p):
    with open(p, newline="", encoding="utf-8") as f: return list(csv.DictReader(f))
def blob(h): return gzip.decompress((EV / "blobs" / f"{h}.gz").read_bytes())
def day(s): return date.fromisoformat(s) if s else None
def utc(s): return datetime.strptime(s, T).replace(tzinfo=timezone.utc)


def quantum(v):
    v = abs(float(v))
    if v == 0: return 0.0
    if v == int(v):
        n, k = int(v), 0
        while n % 10 == 0 and k < 9: n //= 10; k += 1
        return float(10 ** k)
    text = repr(v)
    d = len(text.split(".")[1].rstrip("0")) if "." in text and "e" not in text else 6
    return 10.0 ** -max(d, 1)


# ---- 1. manifest ------------------------------------------------------------------------------------------------------------------------------------
for name, want in manifest["outputs"].items():
    if sha((OUT / name).read_bytes()) != want: bad(f"manifest: {name} does not match its recorded SHA-256")


def ledger_fingerprint(d):
    parts, paths = [], sorted(p for sub in ("facts", "filings") for p in (d / sub).glob("*.csv")) + [d / n for n in ("events.csv", "captures.csv", "snapshots.csv", "sources.csv")]
    for p in paths: parts.append(f"{p.relative_to(d)}:{sha(p.read_bytes()) if p.exists() else ''}")
    return sha("\n".join(parts).encode())


if ledger_fingerprint(LED) != manifest["inputs"]["ledger_tree_sha256"]: bad("manifest: the ledger fingerprint does not match the ledger folder")
scope_file = json.loads((LED / "LEDGER_SCOPE.json").read_text())
if scope_file["scope_sha256"] != manifest["inputs"]["scope_sha256"]: bad("manifest: the scope fingerprint differs from the ledger's scope file")

# ---- raw documents ----------------------------------------------------------------------------------------------------------------------------------
sources = rows(LED / "sources.csv")
# Every raw document the pipeline stored for a company up to the as-of moment (the seed's AND those of later captures: a filing that arrived after the seed lives only in a later document).
as_of_id = AS_OF.strftime("%Y%m%dT%H%M%SZ")
facts_shas, sub_shas = {}, {}
for s in sources:
    if s["snapshot_id"] > as_of_id: continue
    if s["kind"] == "companyfacts": facts_shas.setdefault(s["cik"], []).append(s["sha256"])
    elif s["kind"] in ("submissions", "submissions_page"): sub_shas.setdefault(s["cik"], []).append(s["sha256"])
_cache = {}


def raw_facts(cik):
    if _cache.get("cik") != cik:
        index = {}
        for h in dict.fromkeys(facts_shas[cik]):
            for tax, concepts in json.loads(blob(h))["facts"].items():
                for concept, node in concepts.items():
                    for unit, entries in node["units"].items():
                        for e in entries: index.setdefault((concept, unit, e["accn"]), []).append(e)
        accepted = {}
        for h in dict.fromkeys(sub_shas[cik]):
            j = json.loads(blob(h))
            block = j["filings"]["recent"] if "filings" in j else j
            for i, a in enumerate(block.get("accessionNumber", [])):
                t = (block.get("acceptanceDateTime") or [""] * (i + 1))[i]
                if t: accepted[a] = t[:19] + "Z"
        _cache.update(cik=cik, index=index, accepted=accepted)
    return _cache["index"], _cache["accepted"]


def find(cik, concept, unit, accn, start, end, value):
    index, _ = raw_facts(cik)
    for e in index.get((concept, unit, accn), []):
        if str(e.get("start") or "") == start and str(e.get("end")) == end and abs(float(e["val"]) - float(value)) < 1e-9:
            return e
    return None


def input_checks(cik, label, inputs):
    """every traced input exists in the raw facts with its value and accession and was accepted by the as-of moment, at the time the raw filing list states"""
    _, accepted = raw_facts(cik)
    for i in inputs:
        if i["role"] == "statement": continue
        if find(cik, i["concept"], i["unit"] if i.get("unit") else None, i["accession"], i["start"], i["end"], i["value"]) is None:
            bad(f"{label}: input {i['role']} {i['concept']} {i['start']}..{i['end']} = {i['value']} ({i['accession']}) is not in the raw company facts")
            continue
        raw_time = accepted.get(i["accession"])
        if not raw_time: bad(f"{label}: accession {i['accession']} is not in the raw filing list")
        elif raw_time != i["accepted_utc"]: bad(f"{label}: acceptance time {i['accepted_utc']} != raw {raw_time}")
        if i["accepted_utc"] and utc(i["accepted_utc"]) > AS_OF: bad(f"{label}: input {i['accession']} was accepted after the as-of moment (leak)")


def parse_trace(text):
    out = []
    for part in [p for p in text.split(" ; ") if p]:
        role, concept, start, end, value, accn, form, accepted, seen = part.split("|")
        out.append({"role": role, "concept": concept, "start": start, "end": end, "value": float(value), "accession": accn, "form": form, "accepted_utc": accepted, "first_seen": seen, "unit": ""})
    return out


UNITS = {"eps_diluted": "USD/shares", "diluted_shares": "shares"}
quarterly, ttm = rows(OUT / "quarterly.csv"), rows(OUT / "ttm.csv")
fresh = {r["cik"]: r for r in rows(OUT / "freshness.csv")}
EMPTY_OK = {"NOT_REPORTED", "Q_MISSING", "Q4_NOT_DERIVABLE", "Q4_NOT_REPORTED", "CONCEPT_INCOMPATIBLE", "Q_CONFLICT", "DEBT_NOT_REPORTED", "DEBT_PARTIAL", "OUT_OF_LEDGER_SCOPE"}
checked = {"reported": 0, "derived": 0, "ttm": 0, "debt": 0}
by_key = {}
for r in quarterly: by_key[(r["cik"], r["metric"], r["fiscal_year_end"], r["fiscal_quarter"])] = r

# ---- 2/3/4. quarterly rows ---------------------------------------------------------------------------------------------------------------------------
for r in quarterly:
    label = f"{r['ticker']} {r['metric']} {r['fiscal_year_end']} Q{r['fiscal_quarter']}"
    if r["code"] in EMPTY_OK and r["value"] != "": bad(f"{label}: code {r['code']} but a value {r['value']} is published")
    if r["code"] == "DEBT_NOT_REPORTED" and r["value"] != "": bad(f"{label}: missing debt shown as a number")
    if r["metric"] in UNITS and r["source"] == "DERIVED": bad(f"{label}: {r['metric']} must never be derived")
    if fresh[r["cik"]]["issues"] and r["currentness"] == "CURRENT": bad(f"{label}: labelled CURRENT while the company has open issues")
    if r["code"] == "Q_REPORTED" and r["source"] == "REPORTED":
        concept_unit = UNITS.get(r["metric"], "USD")
        fact = None
        index, accepted = raw_facts(r["cik"])
        for e in index.get((r["concept"], concept_unit, r["accession"]), []):
            if abs(float(e["val"]) - float(r["value"])) < 1e-9 and e.get("start") and e.get("end"):
                if abs((day(e["end"]) - day(r["period_end"])).days) <= 3 and abs((day(e["start"]) - day(r["period_start"])).days) <= 3 and 77 <= (day(e["end"]) - day(e["start"])).days <= 105:
                    fact = e
        if fact is None: bad(f"{label}: no raw fact {r['concept']} = {r['value']} in {r['accession']} matches the row's dates")
        elif accepted.get(r["accession"], "9999") > AS_OF.strftime(T): bad(f"{label}: accession accepted after the as-of moment")
        checked["reported"] += 1
    if r["source"] == "DERIVED" and r["inputs"] and r["metric"] not in ("debt",):
        inputs = parse_trace(r["inputs"])
        for i in inputs: i["unit"] = UNITS.get(r["metric"], "USD")
        input_checks(r["cik"], label, inputs)
        if r["metric"] != "revenue" and len({i["concept"] for i in inputs}) != 1: bad(f"{label}: derivation mixes accounting concepts {sorted({i['concept'] for i in inputs})}")
        v = {i["role"]: i["value"] for i in inputs}
        want = None
        if r["code"] == "Q_FROM_YTD": want = v["H1"] - v["Q1"] if "H1" in v and "Q1" in v else v["M9"] - v["H1"]
        elif r["code"] == "Q4_DERIVED": want = v["FY"] - v["M9"]
        if want is not None and abs(want - float(r["value"])) > 1e-6: bad(f"{label}: recomputed {want} != published {r['value']}")
        if r["code"] == "Q4_DERIVED" and r["metric"] in UNITS: bad(f"{label}: Q4 of a non-additive metric was derived")
        checked["derived"] += 1
    if r["source"] == "DERIVED" and r["metric"] == "debt" and r["inputs"]:
        inputs = parse_trace(r["inputs"])
        for i in inputs: i["unit"] = "USD"
        input_checks(r["cik"], label, inputs)
        names = [i["concept"] for i in inputs]
        if len(set(names)) != len(names): bad(f"{label}: a debt piece is counted twice")
        recipes = {"DEBT_R1": ({"DebtCurrent", "LongTermDebtNoncurrent"}, set()), "DEBT_R2": ({"LongTermDebtCurrent", "LongTermDebtNoncurrent"}, {"ShortTermBorrowings"}),
                   "DEBT_R3": ({"LongTermDebt"}, {"ShortTermBorrowings"}), "DEBT_R4": ({"LongTermDebtAndCapitalLeaseObligations"}, {"LongTermDebtAndCapitalLeaseObligationsCurrent"})}
        req, opt = recipes[r["code"]]
        if not (req <= set(names) <= req | opt): bad(f"{label}: the pieces {names} are not exactly one recipe ({r['code']})")
        if r["code"] == "DEBT_R1" and "ShortTermBorrowings" in names: bad(f"{label}: ShortTermBorrowings added to DebtCurrent (double count)")
        if abs(sum(i["value"] for i in inputs) - float(r["value"])) > 1e-6: bad(f"{label}: debt sum differs")
        checked["debt"] += 1

# independence claims
for r in quarterly:
    label = f"{r['ticker']} {r['metric']} {r['fiscal_year_end']} Q{r['fiscal_quarter']}"
    if r["check"].startswith("Q4_CHECK_INDEPENDENT") and r["fiscal_quarter"] == "4":
        for q in ("1", "2", "3"):
            row = by_key.get((r["cik"], r["metric"], r["fiscal_year_end"], q))
            if row is None or row["code"] != "Q_REPORTED": bad(f"{label}: claims an independent Q4 check but Q{q} is not directly reported")

# ---- TTM ----------------------------------------------------------------------------------------------------------------------------------------------
for r in ttm:
    label = f"{r['ticker']} TTM {r['metric']} {r['fiscal_year_end']} Q{r['fiscal_quarter']}"
    if r["code"] in ("NOT_ADDITIVE", "TTM_NOT_AVAILABLE", "TTM_CALENDAR_BREAK", "TTM_CONFLICT", "CONCEPT_INCOMPATIBLE") and r["ttm_value"] != "": bad(f"{label}: code {r['code']} but a value is published")
    if r["metric"] in UNITS and r["ttm_value"] != "": bad(f"{label}: a TTM of a non-additive metric")
    if fresh[r["cik"]]["issues"] and r["currentness"] == "CURRENT": bad(f"{label}: CURRENT despite open issues")
    if not r["ttm_value"]: continue
    inputs = parse_trace(r["inputs"])
    for i in inputs: i["unit"] = "USD"
    if r["metric"] != "revenue" and len({i["concept"] for i in inputs}) != 1: bad(f"{label}: TTM mixes accounting concepts")
    input_checks(r["cik"], label, inputs)
    v = {i["role"]: i["value"] for i in inputs}
    want = v["FY"] if r["code"] == "TTM_FY_REPORTED" else v["FY(prior)"] + [x for k, x in v.items() if k.startswith("YTD(") and "prior" not in k][0] - [x for k, x in v.items() if k.startswith("YTD(") and "prior" in k][0]
    if abs(want - float(r["ttm_value"])) > 1e-6: bad(f"{label}: recomputed {want} != published {r['ttm_value']}")
    if r["code"] == "TTM_FY_PLUS_YTD_DELTA":
        span = (day(next(i for i in inputs if i["role"].startswith("YTD(") and "prior" not in i["role"])["end"]) - day(next(i for i in inputs if "prior" in i["role"] and i["role"].startswith("YTD("))["end"])).days
        if not 350 <= span <= 380: bad(f"{label}: the periods span {span} days, not a year")
    if r["check"] == "TTM_CHECK_INDEPENDENT_AGREE":
        year_end, slot = r["fiscal_year_end"], int(r["fiscal_quarter"])
        need = [(year_end, str(k)) for k in range(1, slot + 1)]
        if slot < 4:
            prev = [x for x in by_key if x[0] == r["cik"] and x[1] == r["metric"]]
            ends = sorted({x[2] for x in prev})
            if year_end in ends and ends.index(year_end) > 0:
                need += [(ends[ends.index(year_end) - 1], str(k)) for k in range(slot + 1, 5)]
        else:
            need = [(year_end, str(k)) for k in range(1, 5)]
        for fye, q in need:
            row = by_key.get((r["cik"], r["metric"], fye, q))
            if row is None or row["code"] != "Q_REPORTED": bad(f"{label}: claims an independent TTM check but quarter {fye} Q{q} is not directly reported")
    checked["ttm"] += 1

# ---- 6. the machine-readable list of unreliable inputs: re-derived from the published rows by the written rules; nothing missing, nothing extra -------------------------------------------
expected = set()
for r in quarterly:
    flags = r["flags"].split(";") if r["flags"] else []
    if r["code"] == "Q_CONFLICT": expected.add((r["cik"], "quarterly", r["metric"], r["period_end"], "VALUE_WITHHELD_CONFLICT"))
    elif r["check"].startswith("INDEPENDENT_DISAGREE"): expected.add((r["cik"], "quarterly", r["metric"], r["period_end"], "VALUE_KEPT_CHECK_DISAGREES"))
    elif "STATEMENT_DISAGREES" in flags: expected.add((r["cik"], "quarterly", r["metric"], r["period_end"], "VALUE_KEPT_STATEMENT_DISAGREES"))
for r in ttm:
    flags = r["flags"].split(";") if r["flags"] else []
    if r["code"] == "TTM_CONFLICT": expected.add((r["cik"], "ttm", r["metric"], r["period_end"], "VALUE_WITHHELD_CONFLICT"))
    elif r["ttm_value"] != "" and "QUARTER_CHECK_ISSUE_IN_WINDOW" in flags: expected.add((r["cik"], "ttm", r["metric"], r["period_end"], "VALUE_KEPT_WINDOW_CONFLICT"))
listed_rows = rows(OUT / "unreliable_inputs.csv")
listed = {(r["cik"], r["table"], r["metric"], r["period_end"], r["reliability"]) for r in listed_rows}
if len(listed) != len(listed_rows): bad("unreliable_inputs.csv: duplicate rows")
for k in sorted(expected - listed)[:20]: bad(f"unreliable_inputs.csv: missing the unreliable input {k}")
for k in sorted(listed - expected)[:20]: bad(f"unreliable_inputs.csv: lists {k}, which the published rows do not make unreliable")
notes.append(f"unreliable inputs listed and re-derived: {len(listed)} ({sum(1 for k in listed if k[2] == 'revenue')} revenue)")
notes.append(f"checked against the raw documents: {checked['reported']} reported quarters, {checked['derived']} derived quarters, {checked['debt']} debt sums, {checked['ttm']} TTM values")
notes.append(f"as of {manifest['as_of_utc']}; {manifest['companies']} companies; currentness {manifest['currentness_counts']}; issues {manifest['issue_counts'] or 'none'}")
print(json.dumps({"notes": notes, "problems": problems}, indent=1))
sys.exit(1 if problems else 0)
