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
  6. COMPLETENESS (independent of the builder's own manifest): every required output file exists and is fingerprinted; the companies are exactly those the ledger holds raw
     documents for; every company has rows for every metric; the flow metrics share one set of fiscal slots and so do the balance-sheet metrics; no key is published twice;
     every original XBRL 10-Q/10-K the raw filing list shows (accepted by the as-of moment, inside the company's published history) has a published fiscal slot ending
     within 7 days of its report date (a period that silently disappeared fails here; only a filing accepted more than 365 days before the as-of moment may instead be
     covered by an undated, labelled slot of its fiscal year); TTM rows exist for every dated flow slot after the first fiscal year and only for published slots.
  7. INSTANT and COVER rows (balance-sheet values, reported debt, cover-page shares): a raw fact with that concept, unit, accession and value, without a start date, ending within
     3 days of the row's date, accepted by the as-of moment.
  8. STATEMENT rows (revenue taken from the filed income statement): the statement-check file is the one the manifest names; the accession's check row has that period and value;
     the stored statement page (by SHA-256) is in the evidence and shows the number (or every added segment number); the filing was accepted by the as-of moment.
  9. TTM AGREEMENT: a TTM value labelled TTM_CHECK_INDEPENDENT_AGREE equals the sum of the four published, directly reported quarters of its window (within the rounding of
     the quarters and of the TTM's own traced inputs).
 10. UNRELIABLE INPUTS: unreliable_inputs.csv is re-derived from the published rows by the written rules (nothing missing, nothing extra). A TTM from cumulative figures
     (TTM_FY_PLUS_YTD_DELTA) is unreliable when a quarter of its window is Q_CONFLICT or failed its independent check at any vintage (INDEPENDENT_DISAGREE...,
     CHECK_DISAGREES); this is re-derived from the window's published quarters, and the TTM row's flag QUARTER_CHECK_ISSUE_IN_WINDOW must say exactly that.
Exit code 1 if anything fails.
"""
import csv, gzip, hashlib, html, json, re, sys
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
REQUIRED = ("quarterly.csv", "ttm.csv", "calendar.csv", "freshness.csv", "checks.csv", "issues.csv", "unreliable_inputs.csv")
missing_files = [n for n in REQUIRED if n not in manifest.get("outputs", {}) or not (OUT / n).exists()]
if missing_files:
    print(json.dumps({"notes": [], "problems": [f"completeness: required output {n} is missing or not fingerprinted in the manifest" for n in missing_files]}, indent=1))
    sys.exit(1)
for name, want in manifest["outputs"].items():
    if not (OUT / name).exists(): bad(f"manifest: {name} is listed but missing"); continue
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
def known_at(s):
    """a stored document counts from its capture's snapshot id or its own retrieval time, whichever is LATER (a run gives every capture the run's start time)"""
    t = s["snapshot_id"][:4] + "-" + s["snapshot_id"][4:6] + "-" + s["snapshot_id"][6:11] + ":" + s["snapshot_id"][11:13] + ":" + s["snapshot_id"][13:]
    return max(t, s.get("retrieved_utc") or "")


# A capture (snapshot id x company) counts as a WHOLE, from the moment its LAST document was in hand (as the builder replays it): never one document early.
capture_known = {}
for s in sources:
    k = (s["snapshot_id"], s["cik"])
    capture_known[k] = max(capture_known.get(k, ""), known_at(s))
admitted = sorted(((capture_known[(s["snapshot_id"], s["cik"])], s["snapshot_id"], n, s) for n, s in enumerate(sources) if capture_known[(s["snapshot_id"], s["cik"])] <= AS_OF.strftime(T)),
                  key=lambda x: x[:3])
for _, _, _, s in admitted:                       # in the order they became known: a later capture's version of a fact supersedes an earlier one
    if s["kind"] == "companyfacts": facts_shas.setdefault(s["cik"], []).append(s["sha256"])
    elif s["kind"] in ("submissions", "submissions_page"): sub_shas.setdefault(s["cik"], []).append(s["sha256"])
if manifest.get("basis", "acceptance") != "acceptance": bad(f"manifest: basis {manifest.get('basis')!r}: this checker verifies the acceptance basis only")
_cache = {}


def _facts_index(doc):
    index = {}
    for tax, concepts in doc["facts"].items():
        for concept, node in concepts.items():
            for unit, entries in node["units"].items():
                for e in entries: index.setdefault((concept, unit, e["accn"]), []).append(e)
    return index


def raw_facts(cik):
    """the ACTIVE facts: the newest admitted Company Facts document is the company's complete state at that capture (a fact the SEC withdrew is gone, a value it
    restored is back: A -> B -> A ends at A). Order is the order the captures became known; identical documents are NOT collapsed."""
    if _cache.get("cik") != cik:
        docs = facts_shas.get(cik, [])
        index = _facts_index(json.loads(blob(docs[-1]))) if docs else {}
        ever = {}                              # every version any admitted capture showed: only for inputs a row labels VINTAGE_ORIGINAL (as first reported)
        for h in dict.fromkeys(docs):
            for k, entries in _facts_index(json.loads(blob(h))).items(): ever.setdefault(k, []).extend(entries)
        accepted = {}
        for h in dict.fromkeys(sub_shas.get(cik, [])):
            j = json.loads(blob(h))
            block = j["filings"]["recent"] if "filings" in j else j
            for i, a in enumerate(block.get("accessionNumber", [])):
                t = (block.get("acceptanceDateTime") or [""] * (i + 1))[i]
                if t: accepted[a] = t[:19] + "Z"
        _cache.update(cik=cik, index=index, accepted=accepted, ever=ever)
    return _cache["index"], _cache["accepted"]


def raw_facts_ever(cik):
    raw_facts(cik)
    return _cache["ever"]


def find(cik, concept, unit, accn, start, end, value, original=False):
    index = raw_facts_ever(cik) if original else raw_facts(cik)[0]
    for e in index.get((concept, unit, accn), []):
        if str(e.get("start") or "") == start and str(e.get("end")) == end and abs(float(e["val"]) - float(value)) < 1e-9:
            return e
    return None


def input_checks(cik, label, inputs, original=False):
    """every traced input exists in the ACTIVE raw facts (or, for a row labelled VINTAGE_ORIGINAL, in some admitted version) with its value and accession, and was
    accepted by the as-of moment, at the time the raw filing list states"""
    _, accepted = raw_facts(cik)
    for i in inputs:
        if i["role"] == "statement": continue
        if find(cik, i["concept"], i["unit"] if i.get("unit") else None, i["accession"], i["start"], i["end"], i["value"], original) is None:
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
# EVERY published number must belong to a combination this checker verifies; an unknown code, a blank source or a derived value without its trace is a problem,
# not a row that silently goes unchecked.
VALUE_CODES = {("REPORTED", "Q_REPORTED"), ("REPORTED", "REPORTED"), ("REPORTED", "REPORTED_AT_COVER_DATE"), ("DERIVED", "Q_FROM_YTD"), ("DERIVED", "Q4_DERIVED"),
               ("STATEMENT", "Q_DERIVED_FROM_STATEMENT"), ("STATEMENT", "Q_RESOLVED_BY_STATEMENT")} | {(src, f"DEBT_R{k}") for src in ("REPORTED", "DERIVED") for k in (1, 2, 3, 4)}
TTM_VALUE_CODES = {"TTM_FY_REPORTED", "TTM_FY_PLUS_YTD_DELTA"}
FLOW = ("revenue", "gross_profit", "operating_income", "net_income", "net_income_incl_nci", "operating_cash_flow", "capex", "eps_diluted", "diluted_shares")
INSTANT = ("cash", "debt", "equity", "liabilities_and_equity", "total_assets", "total_liabilities")
# WHICH CONCEPTS MAY STAND FOR A METRIC (docs/M3_METHODOLOGY.md D1, copied here as the written rule; Codex cycle 3: a genuine fact of the wrong concept was accepted)
REVENUE_CONCEPTS = {"RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet", "RevenueFromContractWithCustomerIncludingAssessedTax",
                    "SalesRevenueGoodsNet", "HomeBuildingRevenue", "SalesRevenueServicesNet", "RevenuesNetOfInterestExpense", "RealEstateRevenueNet",
                    "OperatingLeasesIncomeStatementLeaseRevenue"}
METRIC_CONCEPTS = {"revenue": REVENUE_CONCEPTS, "gross_profit": {"GrossProfit"}, "operating_income": {"OperatingIncomeLoss"}, "net_income": {"NetIncomeLoss"},
                   "net_income_incl_nci": {"ProfitLoss"}, "operating_cash_flow": {"NetCashProvidedByUsedInOperatingActivities", "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"},
                   "capex": {"PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets", "PaymentsForCapitalImprovements"},
                   "eps_diluted": {"EarningsPerShareDiluted"}, "diluted_shares": {"WeightedAverageNumberOfDilutedSharesOutstanding"},
                   "cash": {"CashAndCashEquivalentsAtCarryingValue", "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"}, "total_assets": {"Assets"},
                   "total_liabilities": {"Liabilities"}, "liabilities_and_equity": {"LiabilitiesAndStockholdersEquity"},
                   "equity": {"StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"},
                   "debt": {"LongTermDebt", "LongTermDebtAndCapitalLeaseObligations"}, "shares_outstanding_cover": {"EntityCommonStockSharesOutstanding"}}
TTM_EMPTY_OK = {"NOT_ADDITIVE", "TTM_NOT_AVAILABLE", "TTM_CALENDAR_BREAK", "TTM_CONFLICT", "CONCEPT_INCOMPATIBLE", "OUT_OF_LEDGER_SCOPE"}


def finite(text):
    try:
        x = float(text)
    except ValueError:
        return False
    return x == x and x not in (float("inf"), float("-inf"))


for r in quarterly:
    label = f"{r['ticker']} {r['metric']} {r['period_end'] or r['fiscal_year_end'] + ' Q' + r['fiscal_quarter']}"
    if r["value"] == "":
        if r["code"] not in EMPTY_OK: bad(f"{label}: code {r['code']!r} with no value is not an allowed empty code")
        continue
    if not finite(r["value"]): bad(f"{label}: value {r['value']!r} is not a finite number"); continue
    if (r["source"], r["code"]) not in VALUE_CODES: bad(f"{label}: source {r['source']!r} with code {r['code']!r} is not a combination the checker can verify"); continue
    kind = "debt" if r["metric"] == "debt" else "cover" if r["metric"] == "shares_outstanding_cover" else "instant" if r["metric"] in INSTANT else "flow" if r["metric"] in FLOW else "?"
    allowed_codes = {"debt": {f"DEBT_R{k}" for k in (1, 2, 3, 4)}, "cover": {"REPORTED_AT_COVER_DATE"}, "instant": {"REPORTED"},
                     "flow": {"Q_REPORTED", "Q_FROM_YTD", "Q4_DERIVED"} | ({"Q_DERIVED_FROM_STATEMENT", "Q_RESOLVED_BY_STATEMENT"} if r["metric"] == "revenue" else set())}.get(kind, set())
    if r["code"] not in allowed_codes: bad(f"{label}: code {r['code']} is not a valid code for the {kind} metric {r['metric']} (its number would go unverified)"); continue
    if r["source"] == "REPORTED" and r["concept"] not in METRIC_CONCEPTS.get(r["metric"], set()): bad(f"{label}: the concept {r['concept']} may not stand for {r['metric']}")
    if r["source"] == "DERIVED" and r["metric"] != "debt" and r["inputs"]:
        for part in r["inputs"].split(" ; "):
            concept = part.split("|")[1] if "|" in part else ""
            if concept and concept not in METRIC_CONCEPTS.get(r["metric"], set()): bad(f"{label}: the traced input concept {concept} may not stand for {r['metric']}")
    if r["source"] == "DERIVED" and not r["inputs"]: bad(f"{label}: a derived value without its traced inputs")
for r in ttm:
    label = f"{r['ticker']} TTM {r['metric']} {r['fiscal_year_end']} Q{r['fiscal_quarter']}"
    if r["ttm_value"] == "":
        if r["code"] not in TTM_EMPTY_OK: bad(f"{label}: code {r['code']!r} with no value is not an allowed empty code")
        if r["check"] == "TTM_CHECK_INDEPENDENT_AGREE": bad(f"{label}: an agreement claimed for a TTM that has no value")
        continue
    if not finite(r["ttm_value"]): bad(f"{label}: value {r['ttm_value']!r} is not a finite number"); continue
    if r["code"] not in TTM_VALUE_CODES: bad(f"{label}: code {r['code']!r} is not a TTM the checker can verify")
    if not r["inputs"]: bad(f"{label}: a TTM value without its traced inputs")
    for part in r["inputs"].split(" ; "):
        concept = part.split("|")[1] if "|" in part else ""
        if concept and concept not in METRIC_CONCEPTS.get(r["metric"], set()): bad(f"{label}: the traced input concept {concept} may not stand for {r['metric']}")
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
        input_checks(r["cik"], label, inputs, "VINTAGE_ORIGINAL" in r["flags"])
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
        input_checks(r["cik"], label, inputs, "VINTAGE_ORIGINAL" in r["flags"])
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
    input_checks(r["cik"], label, inputs, "VINTAGE_ORIGINAL" in r["flags"])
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

# ---- 7. instant and cover rows -------------------------------------------------------------------------------------------------------------------------
checked["instant"] = 0
for r in quarterly:
    if r["source"] != "REPORTED" or not (r["code"] in ("REPORTED", "REPORTED_AT_COVER_DATE") or r["code"].startswith("DEBT_R")) or r["value"] == "":
        continue
    label = f"{r['ticker']} {r['metric']} {r['period_end']}"
    unit = "shares" if r["metric"] == "shares_outstanding_cover" else "USD"
    index, accepted = raw_facts(r["cik"])
    fact = None
    for e in index.get((r["concept"], unit, r["accession"]), []):
        if not e.get("start") and abs(float(e["val"]) - float(r["value"])) < 1e-9 and r["period_end"] and abs((day(e["end"]) - day(r["period_end"])).days) <= 3:
            fact = e
    if fact is None: bad(f"{label}: no raw instant fact {r['concept']} = {r['value']} in {r['accession']} at that date")
    elif accepted.get(r["accession"], "9999") > AS_OF.strftime(T): bad(f"{label}: accession accepted after the as-of moment")
    checked["instant"] += 1

# reading an SEC rendered statement page (R*.htm): the row by its label, the column by its period (header dates) and length ("3 Months Ended" / "12 Months Ended")
QUARTER_GROUP = re.compile(r"(3 Months|Three Months|13 Weeks|12 Weeks|14 Weeks) Ended", re.I)      # the period headers SEC statement pages use for a quarter
ANNUAL_GROUP = re.compile(r"(12 Months|Twelve Months|52 Weeks|53 Weeks|1 Year|Year) Ended", re.I)       # ... and for a year
MON = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}


def page_rows(text):
    out = []
    for r in re.findall(r"<tr[^>]*>(.*?)</tr>", text, re.S | re.I):
        cells = []
        for attrs, body in re.findall(r"<t[hd]([^>]*)>(.*?)</t[hd]>", r, re.S | re.I):
            span = re.search(r'colspan="?(\d+)', attrs)
            cells.append((html.unescape(re.sub(r"<[^>]+>", " ", body)).replace("\xa0", " ").strip(), int(span.group(1)) if span else 1))
        if cells: out.append(cells)
    return out


def header_date(t):
    m = re.match(r"([A-Za-z]{3})[a-z]*\.?\s+(\d{1,2}),\s+(\d{4})", t)
    return date(int(m.group(3)), MON[m.group(1).lower()], int(m.group(2))) if m and m.group(1).lower() in MON else None


def number(t):
    t = t.replace("$", "").replace(",", "").replace(" ", "")
    neg = t.startswith("(") and t.endswith(")")
    try: return -float(t.strip("()")) if neg else float(t.strip("()"))
    except ValueError: return None


def statement_layout(text, period_end, months):
    """(rows, the data-column indexes of the `months`-month period ending within 3 days of period_end, the page's scale from its title)"""
    rows = page_rows(text)
    if not rows: return [], [], 1.0
    title = rows[0][0][0]
    m = re.search(r"\$ in (thousands|millions|billions)", title, re.I)       # the DOLLAR scale ("shares in Millions, $ in Thousands" is $ thousands)
    scale = {"thousands": 1e3, "millions": 1e6, "billions": 1e9}[m.group(1).lower()] if m else 1.0
    groups = [g for g, span in rows[0][1:] for _ in range(span)]
    second = rows[1] if len(rows) > 1 else []
    if second and all(header_date(c) for c, _ in second if c):
        dates = [header_date(c) for c, _ in second]
    else:
        dates, groups = [header_date(c) for c, _ in rows[0][1:]], [""] * len(rows[0][1:])
    group_rule = QUARTER_GROUP if months == 3 else ANNUAL_GROUP if months == 12 else re.compile(rf"{months} Months Ended", re.I)
    cols = [i for i, d in enumerate(dates) if d and abs((d - period_end).days) <= 3 and (not groups[i] or group_rule.search(groups[i]))]
    return rows, cols, scale


def row_value(row, cols):
    vals = [c for c, _ in row[1:]]
    got = [number(vals[i]) for i in cols if i < len(vals)]
    return got[0] if got else None


def column_values(text, label, period_end, months):
    """the number in the FIRST row labelled `label`, in the target column; and the page's scale"""
    rows, cols, scale = statement_layout(text, period_end, months)
    hit = next((r for r in rows if r[0][0].strip() == label.strip()), None)
    return ([row_value(hit, cols)] if hit else []), scale


def member_value(text, member, period_end, months):
    """a segment member is a heading row without numbers; its revenue is the first row below it with a number in the target column"""
    rows, cols, scale = statement_layout(text, period_end, months)
    for i, r in enumerate(rows):
        if r[0][0].strip() == member and row_value(r, cols) is None:
            for below in rows[i + 1:i + 4]:
                got = row_value(below, cols)
                if got is not None: return got, scale
            return None, scale
    return None, scale


# ---- 8. statement rows -------------------------------------------------------------------------------------------------------------------------------
statement_rows = [r for r in quarterly if r["source"] == "STATEMENT"]
checked["statement"] = 0
if statement_rows:
    sc_path = OUT / "statement_checks_quarterly.csv"
    if not sc_path.exists(): bad("statement: rows taken from income statements but statement_checks_quarterly.csv is missing")
    else:
        if sha(sc_path.read_bytes()) != manifest["inputs"].get("statement_checks_sha256"): bad("statement: statement_checks_quarterly.csv is not the file the manifest names")
        by_accn = {}
        for c in rows(sc_path): by_accn.setdefault(c["accession"], []).append(c)
        for r in statement_rows:
            label = f"{r['ticker']} {r['metric']} {r['period_end']} (statement)"
            cands = [c for c in by_accn.get(r["accession"], []) if c["status"] in ("STATEMENT_ROW", "DERIVED_SEGMENT_SUM") and c["period_end"] and r["period_end"]
                     and abs((day(c["period_end"]) - day(r["period_end"])).days) <= 3 and c["value_usd"] and abs(float(c["value_usd"]) - float(r["value"])) < 0.5]
            if r["metric"] != "revenue": bad(f"{label}: only revenue may come from a statement")
            if not cands: bad(f"{label}: no statement check of {r['accession']} has this period and value"); continue
            c = cands[0]
            page = EV / "blobs" / f"{c['page_sha256']}.gz"
            if not page.exists(): bad(f"{label}: the statement page {c['page_sha256'][:12]} is not in the evidence"); continue
            text = gzip.decompress(page.read_bytes()).decode("utf-8", "replace")
            if sha(text.encode("utf-8")) != c["page_sha256"] and sha(gzip.decompress(page.read_bytes())) != c["page_sha256"]: bad(f"{label}: the statement page does not match its SHA-256")
            months = 3 if c["form"].startswith("10-Q") else 12
            pe = day(c["period_end"])
            if c["status"] == "STATEMENT_ROW":
                found, scale = column_values(text, c["label"], pe, months)
                if not found or found[0] is None or abs(found[0] * scale - float(r["value"])) > 0.5 * scale:
                    bad(f"{label}: the statement row {c['label']!r} does not show {r['value']} in the {months}-month column ending {pe} (it shows {found[:1]} x {scale:g})")
            else:                                 # a segment sum: each added member's own Revenue row (the first number below its member heading) in the right column
                parts = re.findall(r"([^=,;:]+)=(-?[\d.]+)", c["detail"].split(":", 1)[-1])
                total, scale = 0.0, None
                for name, _ in parts:
                    got, scale = member_value(text, name.strip(), pe, months)
                    if got is None: bad(f"{label}: the statement shows no {months}-month revenue for the segment {name.strip()!r}"); break
                    total += got
                else:
                    if not parts or abs(total * scale - float(r["value"])) > 0.5 * scale * len(parts): bad(f"{label}: the segment revenues on the statement add up to {total * (scale or 1):g}, not {r['value']}")
            _, accepted = raw_facts(r["cik"])
            if accepted.get(r["accession"], "9999") > AS_OF.strftime(T): bad(f"{label}: accession accepted after the as-of moment")
            checked["statement"] += 1

# ---- 9. TTM agreement is a real sum of the window's reported quarters ---------------------------------------------------------------------------------
for r in ttm:
    if r["check"] != "TTM_CHECK_INDEPENDENT_AGREE" or not r["ttm_value"]: continue
    label = f"{r['ticker']} TTM {r['metric']} {r['fiscal_year_end']} Q{r['fiscal_quarter']}"
    year_end, slot = r["fiscal_year_end"], int(r["fiscal_quarter"])
    ends = sorted({x[2] for x in by_key if x[0] == r["cik"] and x[1] == r["metric"]})
    need = [(year_end, str(k)) for k in range(1, slot + 1)]
    if slot < 4 and year_end in ends and ends.index(year_end) > 0:
        need += [(ends[ends.index(year_end) - 1], str(k)) for k in range(slot + 1, 5)]
    quarters = [by_key.get((r["cik"], r["metric"], fye, q)) for fye, q in need]
    if len(quarters) != 4 or any(q is None or q["value"] == "" or q["code"] != "Q_REPORTED" for q in quarters):
        bad(f"{label}: labelled TTM_CHECK_INDEPENDENT_AGREE without four consecutive directly reported quarters"); continue
    total = sum(float(q["value"]) for q in quarters)
    tol = 0.5 * (sum(quantum(q["value"]) for q in quarters) + sum(quantum(i["value"]) for i in parse_trace(r["inputs"])))    # every number on both sides carries its own rounding
    if abs(total - float(r["ttm_value"])) > tol: bad(f"{label}: labelled TTM_CHECK_INDEPENDENT_AGREE but its four reported quarters add up to {total:g}, not {r['ttm_value']}")

# ---- 6b. completeness -------------------------------------------------------------------------------------------------------------------------------
FLOW = ("revenue", "gross_profit", "operating_income", "net_income", "net_income_incl_nci", "operating_cash_flow", "capex", "eps_diluted", "diluted_shares")
INSTANT = ("cash", "debt", "equity", "liabilities_and_equity", "total_assets", "total_liabilities")
expected_ciks = set(facts_shas) | set(sub_shas)
for name, got in (("freshness.csv", set(fresh)), ("quarterly.csv", {r["cik"] for r in quarterly})):
    for c in sorted(expected_ciks - got)[:10]: bad(f"completeness: company {c} has raw documents in the ledger but no rows in {name}")
    for c in sorted(got - expected_ciks)[:10]: bad(f"completeness: {name} has company {c}, for which the ledger holds no raw documents")
if manifest.get("companies") != len(expected_ciks): bad(f"completeness: the manifest counts {manifest.get('companies')} companies, the ledger holds {len(expected_ciks)}")
if manifest.get("quarterly_rows") != len(quarterly) or manifest.get("ttm_rows") != len(ttm): bad("completeness: the manifest's row counts differ from the files")
seen_keys = set()
for r in quarterly:
    # a cover-page row is one filing's statement of shares outstanding at its cover date (two filings may state the same date): its key includes the accession
    if not r["fiscal_year_end"] and r["metric"] != "shares_outstanding_cover": bad(f"completeness: a {r['metric']} row without a fiscal period ({r['cik']} {r['period_end']})")
    key = (r["cik"], r["metric"], r["fiscal_year_end"], r["fiscal_quarter"]) if r["fiscal_year_end"] else (r["cik"], r["metric"], r["period_end"], r["accession"])
    if key in seen_keys: bad(f"completeness: the key {key} is published twice")
    seen_keys.add(key)
tkeys = [(r["cik"], r["metric"], r["fiscal_year_end"], r["fiscal_quarter"]) for r in ttm]
if len(set(tkeys)) != len(tkeys): bad("completeness: a TTM key is published twice")
slots, slot_ends, slot_dated, group_ends = {}, {}, {}, {}
for r in quarterly:
    if not r["fiscal_year_end"]: continue
    slots.setdefault(r["cik"], {}).setdefault(r["metric"], set()).add((r["fiscal_year_end"], r["fiscal_quarter"]))
    slot_dated.setdefault((r["cik"], r["fiscal_year_end"], r["fiscal_quarter"]), False)
    if r["period_end"]:
        slot_ends.setdefault(r["cik"], set()).add(day(r["period_end"]))
        group_ends.setdefault((r["cik"], "flow" if r["metric"] in FLOW else "balance-sheet" if r["metric"] in INSTANT else "other"), set()).add(day(r["period_end"]))
        slot_dated[(r["cik"], r["fiscal_year_end"], r["fiscal_quarter"])] = True
undated = {}                                     # fiscal slots the calendar could not date (published as Q_MISSING / NOT_REPORTED without a period end)
for (cik, fye, fq), dated in slot_dated.items():
    if not dated: undated.setdefault(cik, []).append(day(fye))
uncorroborated = {}                              # FY_UNCORROBORATED:<date> flags of the published calendar: years it could not corroborate (only OLD filings may rest on them)
for c in rows(OUT / "calendar.csv"):
    for f in (c.get("flags") or "").split(";"):
        if f.startswith("FY_UNCORROBORATED:") and day(f.split(":", 1)[1]): uncorroborated.setdefault(c["cik"], []).append(day(f.split(":", 1)[1]))
used_flags = {}
RECENT_DAYS = 150                                # FP-2 blocking window: recent filings must be settled for a CURRENT company
HISTORIC_DAYS = 365                              # an undated slot may stand for an OLD filing's period (an honest, labelled gap); a recent filing must have a dated slot
ttm_slots = {}
for r in ttm: ttm_slots.setdefault((r["cik"], r["metric"]), set()).add((r["fiscal_year_end"], r["fiscal_quarter"]))
for cik in sorted(expected_ciks):
    m = slots.get(cik, {})
    for group, names in (("flow", FLOW), ("balance-sheet", INSTANT)):
        absent = [n for n in names if not m.get(n)]
        if absent: bad(f"completeness: company {cik} has no rows for {absent}"); continue
        if len({frozenset(m[n]) for n in names}) != 1: bad(f"completeness: company {cik}: the {group} metrics do not share one set of fiscal slots (a row is missing)")
    if not m.get("revenue"): continue
    first_year = min(fye for fye, _ in m["revenue"])
    for n in FLOW:
        want = {s for s in m[n] if s[0] != first_year and slot_dated.get((cik, s[0], s[1]))}
        got = ttm_slots.get((cik, n), set())
        if not got <= m[n]: bad(f"completeness: company {cik} {n}: TTM rows for slots that have no quarterly row")
        for s in sorted(want - got)[:3]: bad(f"completeness: company {cik} {n}: no TTM row for {s}")
    # every original XBRL periodic filing has a slot. The history starts at the company's FIRST such filing in the raw filing list (not at the earliest published row,
    # which a dropped prefix would move); only an OLD filing may be covered by an undated, labelled slot, and each undated slot covers at most one filing.
    ends = slot_ends.get(cik, set())
    if not ends: bad(f"completeness: company {cik} has no fiscal period ends at all"); continue
    filings = {}
    for h in dict.fromkeys(sub_shas.get(cik, [])):
        j = json.loads(blob(h))
        block = j["filings"]["recent"] if "filings" in j else j
        for i, form in enumerate(block.get("form", [])):
            def col(name, i=i): return (block.get(name) or [""] * (i + 1))[i] if i < len(block.get(name) or []) else ""
            if form not in ("10-Q", "10-K") or str(col("isXBRL")) not in ("1", "True", "true"): continue
            t = col("acceptanceDateTime")
            if not t or t[:19] + "Z" > AS_OF.strftime(T): continue
            filings[col("accessionNumber")] = (form, col("reportDate"), t[:19] + "Z")
    dated = [day(rd) for _, rd, _ in filings.values() if rd]
    boundary = min(dated) if dated else None
    free_undated = sorted(undated.get(cik, []))
    index, _ = raw_facts(cik)
    with_facts = {accn for (_, _, accn) in index}
    for accn, (form, report, t) in sorted(filings.items(), key=lambda x: x[1][1] or ""):
        old_enough = (AS_OF.date() - day(t[:10])).days > HISTORIC_DAYS
        if not report:
            if not old_enough and accn in with_facts: bad(f"completeness: company {cik}: the recent {form} {accn} has no report date, so its quarter cannot be placed")
            continue
        rd = day(report)
        # the flow metrics AND the balance-sheet metrics must each have a dated slot for the filing's period (one group cannot vouch for the other)
        lacking = [g for g in ("flow", "balance-sheet") if not any(abs((rd - e).days) <= 7 for e in group_ends.get((cik, g), ()))]
        if not lacking: continue
        if accn not in with_facts: continue                      # no facts at all for it (an SEC-side gap the freshness check reports); nothing to place
        if len(lacking) == 1 and any(abs((rd - e).days) <= 7 for e in ends):
            bad(f"completeness: company {cik}: the {lacking[0]} metrics have no slot for the period ending {report} of {form} {accn} (rows of one group were dropped)"); continue
        use = next((fye for fye in free_undated if 0 <= (fye - rd).days <= 380), None) if old_enough else None
        if use is not None:
            free_undated.remove(use); continue                    # an old period, published as an undated, labelled gap (used once)
        flag = next((d for d in uncorroborated.get(cik, []) if -7 <= (d - rd).days <= 372 and used_flags.get((cik, d), 0) < 4), None)
        if old_enough and rd < min(ends) and flag is not None:   # an old filing INSIDE a fiscal year the calendar flagged as uncorroborated (at most its 4 periods)
            used_flags[(cik, flag)] = used_flags.get((cik, flag), 0) + 1
            checked["before_calendar"] = checked.get("before_calendar", 0) + 1; continue
        bad(f"completeness: company {cik}: the {form} {accn} for the period ending {report} has no published fiscal slot (a period disappeared)")
    # REQUIRED METRIC (FP-2: revenue): a company published as CURRENT has its revenue settled for every recent original 10-Q, so that quarter's revenue row must
    # carry a number (Codex cycle 3: a blanked revenue row with an allowed empty code passed)
    if fresh.get(cik, {}).get("status") == "CURRENT":
        rev = {day(r["period_end"]): r for r in quarterly if r["cik"] == cik and r["metric"] == "revenue" and r["fiscal_year_end"] and r["period_end"] and r["fiscal_quarter"] != "4"}
        for accn, (form, report, t) in filings.items():
            if form != "10-Q" or not report or (AS_OF.date() - day(t[:10])).days > RECENT_DAYS or accn not in with_facts: continue
            hit = next((r for d, r in rev.items() if abs((d - day(report)).days) <= 7), None)
            if hit is None or hit["value"] == "": bad(f"completeness: company {cik} is CURRENT but its revenue for the recent 10-Q {accn} (period {report}) is not published")
    # cover-page shares: every original periodic filing whose cover states shares outstanding has a cover row
    cover_accns = {r["accession"] for r in quarterly if r["cik"] == cik and r["metric"] == "shares_outstanding_cover" and r["value"] != ""}   # a NUMERIC cover row (its value is traced in section 7)
    for (concept, unit, accn) in index:
        if concept == "EntityCommonStockSharesOutstanding" and unit == "shares" and accn in filings and accn not in cover_accns:
            bad(f"completeness: company {cik}: the cover of {filings[accn][0]} {accn} states shares outstanding, but no cover row is published")
checked["companies"] = len(expected_ciks)

# ---- 6. the machine-readable list of unreliable inputs: re-derived from the published rows by the written rules; nothing missing, nothing extra -------------------------------------------
expected = set()
for r in quarterly:
    flags = r["flags"].split(";") if r["flags"] else []
    if r["code"] == "Q_CONFLICT": expected.add((r["cik"], "quarterly", r["metric"], r["period_end"], "VALUE_WITHHELD_CONFLICT"))
    elif r["check"].startswith("INDEPENDENT_DISAGREE"): expected.add((r["cik"], "quarterly", r["metric"], r["period_end"], "VALUE_KEPT_CHECK_DISAGREES"))
    elif "STATEMENT_DISAGREES" in flags: expected.add((r["cik"], "quarterly", r["metric"], r["period_end"], "VALUE_KEPT_STATEMENT_DISAGREES"))
# A TTM built from cumulative figures (FY + YTD - YTD) whose four-quarter window holds a quarter whose figures contradict each other is unreliable: a quarter withheld for
# a conflict (Q_CONFLICT) or kept although its independent check failed, at ANY vintage (every check starting INDEPENDENT_DISAGREE; the CHECK_DISAGREES flag that comes with
# it stays on the row when the filing's statement later agrees, which happens after the TTM is built). Re-derived here from the published quarters, NOT read from the TTM's
# own flag: the builder once missed INDEPENDENT_DISAGREE_AT_ORIGINAL_VINTAGE (Codex MVP review 2026-12-04), and a checker that trusted the flag could not see it.
fyes = {}
for (cik, metric, fye, _) in by_key: fyes.setdefault((cik, metric), set()).add(fye)
fyes = {k: sorted(v) for k, v in fyes.items()}


def window_conflict(q):
    return q["code"] == "Q_CONFLICT" or q["check"].startswith("INDEPENDENT_DISAGREE") or any(f.startswith("CHECK_DISAGREES") for f in q["flags"].split(";"))


def window_issue(r):
    """The window of a TTM to fiscal quarter q of year t: quarters 1..q of t and q+1..4 of the fiscal year before (the previous published fiscal year end)."""
    fye, slot, ends = r["fiscal_year_end"], int(r["fiscal_quarter"]), fyes.get((r["cik"], r["metric"]), [])
    keys = [(fye, str(k)) for k in range(1, slot + 1)]
    if slot < 4 and fye in ends and ends.index(fye) > 0:
        keys += [(ends[ends.index(fye) - 1], str(k)) for k in range(slot + 1, 5)]
    return any(q is not None and window_conflict(q) for q in (by_key.get((r["cik"], r["metric"], a, b)) for a, b in keys))


for r in ttm:
    flags = r["flags"].split(";") if r["flags"] else []
    label = f"{r['ticker']} TTM {r['metric']} {r['fiscal_year_end']} Q{r['fiscal_quarter']}"
    if r["code"] == "TTM_FY_PLUS_YTD_DELTA" and r["ttm_value"] != "" and not r["fiscal_quarter"].isdigit():
        bad(f"{label}: a TTM from cumulative figures without a fiscal quarter, so its window cannot be checked"); continue
    issue = r["code"] == "TTM_FY_PLUS_YTD_DELTA" and r["ttm_value"] != "" and window_issue(r)
    if issue != ("QUARTER_CHECK_ISSUE_IN_WINDOW" in flags):
        bad(f"{label}: " + ("its window holds a quarter with a conflict or a failed independent check, but the flag QUARTER_CHECK_ISSUE_IN_WINDOW is missing" if issue else
                            "flagged QUARTER_CHECK_ISSUE_IN_WINDOW, but it is not a published TTM from cumulative figures whose window holds such a quarter"))
    if r["code"] == "TTM_CONFLICT": expected.add((r["cik"], "ttm", r["metric"], r["period_end"], "VALUE_WITHHELD_CONFLICT"))
    elif issue: expected.add((r["cik"], "ttm", r["metric"], r["period_end"], "VALUE_KEPT_WINDOW_CONFLICT"))
listed_rows = rows(OUT / "unreliable_inputs.csv")
listed = {(r["cik"], r["table"], r["metric"], r["period_end"], r["reliability"]) for r in listed_rows}
if len(listed) != len(listed_rows): bad("unreliable_inputs.csv: duplicate rows")
for k in sorted(expected - listed)[:20]: bad(f"unreliable_inputs.csv: missing the unreliable input {k}")
for k in sorted(listed - expected)[:20]: bad(f"unreliable_inputs.csv: lists {k}, which the published rows do not make unreliable")
notes.append(f"unreliable inputs listed and re-derived: {len(listed)} ({sum(1 for k in listed if k[2] == 'revenue')} revenue)")
notes.append(f"checked against the raw documents: {checked['reported']} reported quarters, {checked['derived']} derived quarters, {checked['debt']} debt sums, {checked['ttm']} TTM values, "
             f"{checked['instant']} instant/cover values, {checked['statement']} statement values; completeness checked for {checked['companies']} companies "
             f"({checked.get('before_calendar', 0)} old filings precede a calendar year flagged FY_UNCORROBORATED)")
notes.append(f"as of {manifest['as_of_utc']}; {manifest['companies']} companies; currentness {manifest['currentness_counts']}; issues {manifest['issue_counts'] or 'none'}")
print(json.dumps({"notes": notes, "problems": problems}, indent=1))
sys.exit(1 if problems else 0)
