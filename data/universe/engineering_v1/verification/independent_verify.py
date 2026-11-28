"""INDEPENDENT re-check of the 100 selected companies. Deliberately shares NO code with universe.py, cover_page.py or financials.py:
only the standard library, the stored SEC evidence (data/universe/engineering_v1/inputs.csv + evidence/blobs) and the frozen config.
Usage: python -I independent_verify.py <repo_root>   (writes independent_verification.csv next to this file; prints a summary)"""
import csv, gzip, hashlib, html, json, re, sys
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

ROOT = Path(sys.argv[1])
D = ROOT / "data/universe/engineering_v1"
CFG = json.load(open(ROOT / "config/universe_engineering_v1.json"))
AS_OF = date.fromisoformat(CFG["as_of_date"])
MANIFEST = list(csv.DictReader(open(D / "inputs.csv")))
LATEST = {}
for r in MANIFEST:
    LATEST[r["url"]] = r


def blob(sha):
    raw = gzip.decompress((ROOT / "evidence/blobs" / f"{sha}.gz").read_bytes())
    assert hashlib.sha256(raw).hexdigest() == sha, "evidence file does not match its fingerprint"
    return raw


def by_kind_key(kind):
    return {r["key"]: r for r in LATEST.values() if r["kind"] == kind and r["outcome"] == "OK"}


FACTS, SUBS, DOCS = by_kind_key("companyfacts"), by_kind_key("submissions"), by_kind_key("filing_document")
DOC_BY_CIK = {}
for r in DOCS.values():
    DOC_BY_CIK[r["url"].split("/data/")[1].split("/")[0]] = r
MONTHS = {m: i + 1 for i, m in enumerate("january february march april may june july august september october november december".split())}
DATE = re.compile(r"(January|February|March|April|May|June|July|August|September|October|November|December)\s+(\d{1,2})\s*,?\s*(\d{4})", re.I)
MONEY = re.compile(r"\$?\s*([0-9][0-9,]*(?:\.[0-9]+)?)\s*(trillion|billion|million)?", re.I)
UNIT = {"trillion": 1e12, "billion": 1e9, "million": 1e6, None: 1.0}


def plain(raw):
    t = re.sub(r"(?is)<(script|style).*?</\1>", " ", raw)
    t = html.unescape(re.sub(r"<[^>]+>", " ", t))
    return re.sub(r"[\s​﻿\xa0]+", " ", t)


def bucket_of(v):
    for b in CFG["buckets"]:
        if v >= b["min_usd"] and (b["max_usd"] is None or v < b["max_usd"]):
            return b["name"]


def group_of(sic):
    for g in CFG["industry_groups"]:
        for lo, hi in g["sic_ranges"]:
            if lo <= sic <= hi:
                return g["id"]
    return CFG["default_group"]


def sic_excluded(sic):
    return any(r["from"] <= sic <= r["to"] for r in CFG["excluded_sic_ranges"])


def tier_of(age):
    f = CFG["float"]
    return "CURRENT" if age <= f["current_max_days"] else ("AGING" if age <= f["aging_max_days"] else "STALE")


REV = ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "RevenueFromContractWithCustomerIncludingAssessedTax",
       "SalesRevenueNet", "SalesRevenueGoodsNet", "SalesRevenueServicesNet", "RevenuesNetOfInterestExpense"]


def annual_revenue(cik):
    """-> (sorted [(period_end, max value over concepts)], {period_end: {all concept values}})"""
    raw = json.loads(blob(FACTS[cik]["sha256"]))
    per_end, every = defaultdict(float), defaultdict(set)
    for c in REV + ["HomeBuildingRevenue"]:
        for e in raw["facts"].get("us-gaap", {}).get(c, {}).get("units", {}).get("USD", []):
            if e.get("form") not in ("10-K", "10-K/A", "10-KT") or not e.get("start"):
                continue
            s, en = date.fromisoformat(e["start"]), date.fromisoformat(e["end"])
            if 350 <= (en - s).days <= 380 and date.fromisoformat(e["filed"]) <= AS_OF:
                per_end[en] = max(per_end[en], e["val"])
                every[en].add(round(e["val"]))
    return sorted(per_end.items()), every


def cover_checks(cik, tag_value, date_used, derived_flag):
    r = DOC_BY_CIK[cik]
    t = plain(blob(r["sha256"]).decode("utf-8", "replace"))
    out = {}
    # the float sentence follows the shell-company check box on essentially every cover: search the 1,800 characters after it
    # (and, as a second anchor, the text around "non-affiliates")
    shell_at = [m.end() for m in re.finditer(r"shell\s+company", t, re.I)][:3]
    anchors = [a - 1 for a in shell_at] + [m.start() for m in re.finditer(r"non-?affiliates", t[:150000], re.I)][:4]
    found_amount, found_date = False, False
    for a in anchors[:6]:
        seg = t[max(0, a - 300): a + 1800]
        for m in MONEY.finditer(seg):
            amt = float(m.group(1).replace(",", "")) * UNIT[(m.group(2) or "").lower() or None]
            digits = len(m.group(1).split(".")[1]) if "." in m.group(1) else 0
            prec = UNIT[(m.group(2) or "").lower() or None] * 10 ** -digits
            if amt >= 1e5 and abs(amt - tag_value) <= max(0.5 * prec, 0.001 * amt):
                found_amount = True
                out["cover_amount_text"] = m.group(0).strip()
        for m in DATE.finditer(seg):
            if date(int(m.group(3)), MONTHS[m.group(1).lower()], int(m.group(2))) == date_used:
                found_date = True
    out["cover_amount_found"] = found_amount
    out["cover_date_found"] = True if derived_flag else found_date   # derived dates are checked separately (see q2 column)
    # registered securities
    m = re.search(r"Securities\s+registered\s+(?:pursuant\s+to|under)\s+Section\s+12\(b\)", t, re.I)
    block = t[m.end(): m.end() + 900] if m else ""
    end = re.search(r"12\(g\)", block)
    block = block[: end.start()] if end else block
    out["registered_block"] = block[:160]
    stripped = re.sub(r"(?i)(preferred|preference)\s+(stock|shares)", "", block)
    out["common_stock_registered"] = bool(re.search(r"(?i)common\s+(stock|shares|units)|ordinary\s+shares|shares,\s*\$|class\s+[a-z]\s+common|common\s+equity", stripped))
    sh = re.search(r"shell\s+company.{0,260}", t, re.I)
    out["shell_context"] = sh.group(0)[:130] if sh else ""
    return out


def q2_end(cik, period_end):
    raw = json.loads(blob(FACTS[cik]["sha256"]))
    ends = set()
    for c in raw["facts"].get("us-gaap", {}).values():
        for es in c.get("units", {}).values():
            for e in es:
                if e.get("form") == "10-Q" and e.get("fp") == "Q2":
                    d = date.fromisoformat(e["end"])
                    if period_end.toordinal() - 215 <= d.toordinal() <= period_end.toordinal() - 150:
                        ends.add(d)
    return sorted(ends)


universe = list(csv.DictReader(open(D / "universe.csv")))
cands = {r["cik"]: r for r in csv.DictReader(open(D / "candidates.csv"))}
frames = {}
for r in LATEST.values():
    if r["kind"] == "float_frame" and r["outcome"] == "OK":
        for e in json.loads(blob(r["sha256"]))["data"]:
            frames.setdefault(str(e["cik"]), []).append(e)
rows, fails = [], Counter()
for u in universe:
    cik = u["cik"]
    c = cands[cik]
    fl = float(u["public_float_usd"])
    checks = {}
    # 1. float value + tagged date exist in SEC frames and equal what was used
    fr = [e for e in frames.get(cik, []) if abs(e["val"] - fl) < 1 and e["end"] == u["float_measured_date_tagged"]]
    checks["frame_has_value_and_tagged_date"] = bool(fr)
    # 2. which date did the draw use, and what does the cover/10-Q evidence say
    derived = u["cover_verification"].startswith("VERIFIED_DATE_DERIVED")
    date_used = date.fromisoformat(u["float_measured_date_cover"] or u["float_measured_date_tagged"])
    cv = cover_checks(cik, fl, date_used, derived)
    checks["cover_amount_matches_tagged_float"] = cv["cover_amount_found"]
    checks["cover_states_the_date_used"] = cv["cover_date_found"]
    pe = date.fromisoformat(c["float_filing_period_of_report"])
    q2 = q2_end(cik, pe)
    if derived:
        # the derived date must be the last weekday on or before the single Q2 end found in the company's own 10-Q filings
        ok = len(q2) == 1
        if ok:
            d = q2[0]
            while d.weekday() >= 5:
                d = date.fromordinal(d.toordinal() - 1)
            ok = d == date_used
        checks["derived_date_equals_company_Q2_end"] = ok
    checks["common_stock_registered"] = cv["common_stock_registered"]
    # 3. float age + tier from the date used
    age = (AS_OF - date_used).days
    checks["age_matches"] = age == int(u["float_age_days_at_as_of"])
    checks["tier_matches"] = tier_of(age) == u["float_tier"]
    checks["not_stale"] = tier_of(age) != "STALE"
    # 4. bucket, SIC group, SIC exclusions
    checks["bucket_matches"] = bucket_of(fl) == u["bucket"]
    sic = int(u["sic"])
    checks["industry_group_matches"] = group_of(sic) == u["industry_group"]
    checks["sic_not_excluded"] = not sic_excluded(sic)
    # 5. listing
    sub = json.loads(blob(SUBS[cik]["sha256"]))
    exch = set(sub.get("exchanges") or [])
    checks["listed_on_NYSE_or_Nasdaq"] = bool(exch & set(CFG["eligibility"]["exchanges"]))
    checks["sic_matches_sec_submissions"] = int(sub.get("sic") or -1) == sic
    # 6. revenue + history
    rev, every = annual_revenue(cik)
    checks["at_least_3_annual_periods"] = len(rev) >= CFG["eligibility"]["min_annual_periods"]
    checks["latest_revenue_at_least_100M"] = bool(rev) and rev[-1][1] >= CFG["eligibility"]["min_annual_revenue_usd"]
    checks["latest_revenue_is_one_of_the_companys_reported_revenue_concepts"] = bool(rev) and round(float(u["latest_annual_revenue_usd"])) in every[rev[-1][0]]
    checks["draw_period_count_not_above_independent_count"] = len(rev) >= int(u["annual_periods"])
    ok = all(checks.values())
    for k, v in checks.items():
        if not v:
            fails[k] += 1
    rows.append({"cik": cik, "ticker": u["tickers"], "name": u["name"], "all_checks_pass": ok,
                 "failed": ";".join(k for k, v in checks.items() if not v),
                 "float_usd": u["public_float_usd"], "date_used": str(date_used), "cover_verification": u["cover_verification"],
                 "cover_amount_text": cv.get("cover_amount_text", ""), "company_q2_end_candidates": ",".join(map(str, q2)),
                 "shell_context": cv["shell_context"], "registered_block": cv["registered_block"],
                 "annual_periods": len(rev), "latest_revenue_end": str(rev[-1][0]) if rev else "",
                 "latest_revenue_usd": f"{rev[-1][1]:.0f}" if rev else ""})
with open(Path(__file__).parent / "independent_verification.csv", "w", newline="", encoding="utf-8") as h:
    w = csv.DictWriter(h, fieldnames=list(rows[0]), lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
print("companies checked:", len(rows), "| all checks pass:", sum(r["all_checks_pass"] for r in rows))
print("failed checks:", dict(fails) or "none")
for r in rows:
    if not r["all_checks_pass"]:
        print("  FAIL", r["cik"], r["ticker"], r["name"][:30], "->", r["failed"])
