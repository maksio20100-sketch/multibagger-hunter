"""Universe builder, orchestration (M1): collect SEC inputs -> classify the population -> report -> (later) draw.

Stage A  collect_inputs : the only stage that uses the network. Resumable. Stores every download as evidence.
Stage B  classify_population : pure, reads ONLY stored evidence (offline). One row per listed company, each with a
         decision: POPULATION (a candidate for the draw), EXCLUDED (confirmed reason) or UNRESOLVED (a data problem).
Stage C  dry_run_report : population, exclusions, allocation, data quality, resource usage. No company is selected.
Stage D  run_final_draw : the deterministic draw with the company-specific checks. Not executed in the dry run.

The frames API is a DISCOVERY tool here. No company is ever rejected because of a frame (revenue frames are not used at
all in decisions). Revenue and annual history are decided from each company's own filings, in the draw stage.
"""

import csv
import json
from collections import Counter, defaultdict
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import cover_page
import eligibility_filing as EF
import sec_client
import universe as U
import universe_inputs as I

CANDIDATE_COLUMNS = [
    "cik", "name", "tickers", "exchanges_ticker_file", "decision", "reason", "flags", "float_usd", "float_measured", "float_age_days",
    "float_tier", "bucket", "float_frame", "float_filing_accession", "float_filing_form", "float_filing_date",
    "float_acceptance_utc", "float_filing_period_of_report", "float_primary_document", "sic", "sic_description", "industry_group", "entity_type",
    "fiscal_year_end", "exchanges_submissions", "submissions_sha256",
]


# ---------------------------------------------------------------------------------------------------------------
# Reading the stored inputs
# ---------------------------------------------------------------------------------------------------------------
def listed_companies(tickers_json: Dict[str, Any], cfg: U.Config) -> Dict[int, Dict[str, Any]]:
    """Companies with at least one ticker on an eligible exchange, collapsed to one row per CIK."""
    fields = tickers_json["fields"]
    idx = {name: fields.index(name) for name in ("cik", "name", "ticker", "exchange")}
    out: Dict[int, Dict[str, Any]] = {}
    for row in tickers_json["data"]:
        if row[idx["exchange"]] in cfg.exchanges:
            c = out.setdefault(int(row[idx["cik"]]), {"name": row[idx["name"]], "tickers": [], "exchanges": set()})
            c["tickers"].append(row[idx["ticker"]])
            c["exchanges"].add(row[idx["exchange"]])
    return out


def latest_floats(frames: Dict[str, Dict[str, Any]]) -> Dict[int, Dict[str, Any]]:
    """Most recent float per company across all frames (ties broken by accession number so it is deterministic)."""
    best: Dict[int, Dict[str, Any]] = {}
    for period in sorted(frames):
        for row in frames[period].get("data", []):
            key = (row["end"], row["accn"])
            cik = int(row["cik"])
            if cik not in best or key > (best[cik]["end"], best[cik]["accn"]):
                best[cik] = {"value": float(row["val"]), "end": row["end"], "accn": row["accn"], "period": period}
    return best


def submissions_url(cik: int) -> str:
    return sec_client.SUBMISSIONS_URL.format(cik=f"{int(cik):010d}")


def read_frames(cfg: U.Config, collector: I.Collector) -> Tuple[Dict[str, Dict[str, Any]], List[str]]:
    """Read every configured frame. Returns (frames found, problems). A frame the SEC says does not exist is fine; a failure is not."""
    frames, problems = {}, []
    for period in I.frame_periods(cfg.as_of, cfg.lookback_quarters):
        outcome, data = collector.json("float_frame", period, I.FRAME_URL.format(period=period))
        if outcome == I.OK:
            frames[period] = data
        elif outcome != I.NOT_FOUND:
            problems.append(f"{period}: {outcome}")
    return frames, problems


# ---------------------------------------------------------------------------------------------------------------
# Stage A: collect (network)
# ---------------------------------------------------------------------------------------------------------------
def collect_inputs(cfg: U.Config, collector: I.Collector, progress: Callable[[str], None] = lambda s: None,
                   limit: Optional[int] = None) -> Dict[str, Any]:
    """Download whatever is not yet stored. Safe to stop and re-run: finished work is never repeated."""
    outcome, tickers = collector.json("tickers", "exchange_list", I.TICKERS_EXCHANGE_URL)
    if outcome != I.OK:
        return {"complete": False, "problem": f"ticker list not available ({outcome})"}
    frames, problems = read_frames(cfg, collector)
    if problems:
        return {"complete": False, "problem": "float frames not available: " + ", ".join(problems)}
    listed, floats = listed_companies(tickers, cfg), latest_floats(frames)
    crawl = []
    for cik in sorted(listed):
        if cik in floats and U.assess_float(floats[cik]["value"], date.fromisoformat(floats[cik]["end"]), cfg).exclusion is None:
            crawl.append(cik)
    if limit:
        crawl = crawl[:limit]
    progress(f"listed companies: {len(listed)} | with a usable float: {len(crawl)} to crawl")
    failed = 0
    for n, cik in enumerate(crawl, start=1):
        result = collector.get("submissions", str(cik), submissions_url(cik), I.valid_json)
        if result.outcome in (I.FAILED, I.MISSING):
            failed += 1
        if n % 200 == 0:
            progress(f"  crawled {n}/{len(crawl)} (requests this run: {collector.requests_made}, still failing: {failed})")
    return {"complete": failed == 0, "crawl_size": len(crawl), "still_failing": failed, "requests_this_run": collector.requests_made}


# ---------------------------------------------------------------------------------------------------------------
# Stage B: classify (offline: stored evidence only)
# ---------------------------------------------------------------------------------------------------------------
def _recent_index(sub: Dict[str, Any]) -> Dict[str, Dict[str, str]]:
    recent = sub.get("filings", {}).get("recent", {})
    out = {}
    for i, accn in enumerate(recent.get("accessionNumber", [])):
        def col(name: str) -> str:
            values = recent.get(name, [])
            return str(values[i]) if i < len(values) and values[i] is not None else ""
        out[accn] = {"form": col("form"), "filingDate": col("filingDate"), "reportDate": col("reportDate"),
                     "acceptanceDateTime": col("acceptanceDateTime"), "primaryDocument": col("primaryDocument")}
    return out


def classify_population(cfg: U.Config, collector: I.Collector) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """One row per listed company with a decision. Reads only stored evidence; never touches the network."""
    _, tickers = collector.json("tickers", "exchange_list", I.TICKERS_EXCHANGE_URL)
    if tickers is None:
        raise U.Unresolved("TICKER_LIST_MISSING", "the stored ticker list is missing")
    frames, problems = read_frames(cfg, collector)
    meta = {"frame_problems": problems, "frames_found": sorted(frames)}
    listed, floats = listed_companies(tickers, cfg), latest_floats(frames)
    rows: List[Dict[str, Any]] = []
    for cik in sorted(listed):
        info = listed[cik]
        row: Dict[str, Any] = {c: "" for c in CANDIDATE_COLUMNS}
        row.update(cik=cik, name=info["name"], tickers=";".join(sorted(info["tickers"])),
                   exchanges_ticker_file=";".join(sorted(info["exchanges"])), decision="EXCLUDED", flags=[])
        flt = floats.get(cik)
        if flt is None:
            row["reason"] = U.NO_FLOAT_FOUND
            rows.append(row)
            continue
        measured = date.fromisoformat(flt["end"])
        assessment = U.assess_float(flt["value"], measured, cfg)
        row.update(float_usd=flt["value"], float_measured=flt["end"], float_age_days=assessment.age_days,
                   float_tier=assessment.tier, bucket=assessment.bucket or "", float_frame=flt["period"],
                   float_filing_accession=flt["accn"])
        if assessment.exclusion:
            row["reason"] = assessment.exclusion
            rows.append(row)
            continue
        outcome, sub = collector.json("submissions", str(cik), submissions_url(cik))
        if outcome == I.NOT_FOUND:
            row["reason"] = U.NO_SUBMISSIONS_RECORD
        elif outcome != I.OK:
            row.update(decision="UNRESOLVED", reason=U.UNRESOLVED_SUBMISSIONS)
        else:
            prior = collector.manifest.latest(submissions_url(cik))
            row["submissions_sha256"] = prior["sha256"] if prior else ""
            _classify_with_submissions(row, sub, info, measured, cfg)
        rows.append(row)
    return rows, meta


def _classify_with_submissions(row: Dict[str, Any], sub: Dict[str, Any], info: Dict[str, Any], measured: date, cfg: U.Config) -> None:
    flags: List[str] = row["flags"]
    entity = sub.get("entityType") or ""
    sic_text = str(sub.get("sic") or "").strip()
    sic = int(sic_text) if sic_text.isdigit() else 0
    exchanges = [e for e in (sub.get("exchanges") or []) if e]
    filing = _recent_index(sub).get(row["float_filing_accession"])
    row.update(entity_type=entity, sic=sic_text, sic_description=sub.get("sicDescription") or "",
               fiscal_year_end=sub.get("fiscalYearEnd") or "", exchanges_submissions=";".join(sorted(exchanges)))
    if entity and entity != "operating":
        row["reason"] = U.NOT_OPERATING_COMPANY
        return
    if filing is None:
        row.update(decision="UNRESOLVED", reason=U.UNRESOLVED_FLOAT_FILING)
        return
    row.update(float_filing_form=filing["form"], float_filing_date=filing["filingDate"],
               float_acceptance_utc=filing["acceptanceDateTime"], float_filing_period_of_report=filing["reportDate"],
               float_primary_document=filing["primaryDocument"])
    if filing["form"] not in U.TEN_K_FORMS:
        row["reason"] = U.NO_10K_FILER
        return
    if exchanges and not set(exchanges) & set(cfg.exchanges):
        row["reason"] = U.EXCHANGE_NOT_ELIGIBLE
        return
    if not sic:
        row["reason"] = U.NO_SIC_CODE
        return
    excluded = U.sic_exclusion(sic, cfg)
    if excluded:
        row["reason"] = excluded
        return
    group, mapped = U.industry_group(sic, cfg)
    row.update(decision="POPULATION", reason="", industry_group=group)
    if not mapped:
        flags.append("SIC_UNMAPPED_DEFAULT_GROUP")
    if row["float_tier"] == U.TIER_AGING:
        flags.append("FLOAT_AGING")
    if len(info["tickers"]) > 1:
        flags.append("MULTI_CLASS_FLOAT_MAY_COVER_ONE_CLASS")
    if filing["form"] == "10-K/A":
        flags.append("FLOAT_FROM_AMENDED_FILING")
    if not exchanges:
        flags.append("NO_EXCHANGE_IN_SUBMISSIONS")
    if not entity:
        flags.append("ENTITY_TYPE_MISSING")
    period = date.fromisoformat(filing["reportDate"]) if filing["reportDate"] else None
    flags.extend(U.float_date_flags(measured, period))


# ---------------------------------------------------------------------------------------------------------------
# Allocation + report (Stage C)
# ---------------------------------------------------------------------------------------------------------------
def population_matrix(rows: List[Dict[str, Any]], cfg: U.Config) -> Dict[str, Dict[str, int]]:
    matrix: Dict[str, Dict[str, int]] = {b: {g[0]: 0 for g in cfg.groups} for b in cfg.bucket_names}
    for r in rows:
        if r["decision"] == "POPULATION":
            matrix[r["bucket"]][r["industry_group"]] += 1
    return matrix


def compute_allocation(rows: List[Dict[str, Any]], cfg: U.Config) -> Dict[str, Dict[str, int]]:
    matrix = population_matrix(rows, cfg)
    return {b.name: U.allocate_quotas(matrix[b.name], b.quota) for b in cfg.buckets}


def _dir_size(paths: List[Path]) -> int:
    return sum(p.stat().st_size for p in paths if p.exists())


def resource_usage(manifest: I.Manifest, evidence_dir: Path) -> Dict[str, Any]:
    by_kind: Dict[str, Counter] = defaultdict(Counter)
    for row in manifest.rows:
        by_kind[row["kind"]][row["outcome"]] += 1
    ok_rows = [r for r in manifest._latest.values() if r["outcome"] == I.OK]
    blobs = {r["sha256"] for r in ok_rows}
    stamps = sorted(r["retrieved_utc"] for r in manifest.rows if r["retrieved_utc"])
    elapsed = (datetime.fromisoformat(stamps[-1].replace("Z", "+00:00")) - datetime.fromisoformat(stamps[0].replace("Z", "+00:00"))).total_seconds() if len(stamps) > 1 else 0
    return {"requests_recorded": len(manifest.rows), "by_kind": {k: dict(v) for k, v in sorted(by_kind.items())},
            "decoded_bytes": sum(int(r["bytes"] or 0) for r in ok_rows),
            "evidence_files": len(blobs), "evidence_compressed_bytes": _dir_size([I.ledger.blob_path(evidence_dir, s) for s in blobs]),
            "first_request_utc": stamps[0] if stamps else "", "last_request_utc": stamps[-1] if stamps else "",
            "elapsed_seconds": elapsed}


def write_candidates(path: Path, rows: List[Dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=CANDIDATE_COLUMNS, lineterminator="\n")
        writer.writeheader()
        for r in rows:
            writer.writerow({c: (";".join(r[c]) if c == "flags" else r.get(c, "")) for c in CANDIDATE_COLUMNS})


def dry_run_report(cfg: U.Config, rows: List[Dict[str, Any]], meta: Dict[str, Any], manifest: I.Manifest, evidence_dir: Path) -> str:
    matrix, allocation = population_matrix(rows, cfg), compute_allocation(rows, cfg)
    by_decision = Counter(r["decision"] for r in rows)
    reasons = Counter(r["reason"] for r in rows if r["decision"] != "POPULATION")
    population = [r for r in rows if r["decision"] == "POPULATION"]
    flags = Counter(f for r in population for f in r["flags"])
    use = resource_usage(manifest, evidence_dir)
    L: List[str] = []
    L += [f"# Dry-run report: {cfg.universe_id}", "",
          f"*{cfg.raw['purpose_statement']}*", "",
          f"- Config hash: `{cfg.sha256}`  (as-of date {cfg.as_of}, seed `{cfg.seed}`)",
          f"- Input manifest fingerprint (what data was used): `{manifest.fingerprint()}`",
          f"- Size proxy: {cfg.raw['size_proxy']}", "- **No company has been selected.** This report only describes the population and the planned allocation.", ""]
    L += ["## 1. Population funnel", "", f"- Companies with a ticker on {', '.join(cfg.exchanges)}: **{len(rows)}**",
          f"- Candidates for the draw (POPULATION): **{by_decision['POPULATION']}**",
          f"- Confirmed exclusions: **{by_decision['EXCLUDED']}**",
          f"- UNRESOLVED (data problems, not exclusions): **{by_decision['UNRESOLVED']}**", "",
          "| Reason | Companies | Kind |", "|---|---|---|"]
    for reason, n in sorted(reasons.items(), key=lambda kv: (-kv[1], kv[0])):
        L.append(f"| {reason} | {n} | {'UNRESOLVED (data problem)' if reason.startswith('UNRESOLVED') else 'confirmed exclusion'} |")
    L += ["", "## 2. Candidate population by size bucket and industry group", "",
          "| Bucket | " + " | ".join(g[0] for g in cfg.groups) + " | Total | Quota |", "|---|" + "---|" * (len(cfg.groups) + 2)]
    for b in cfg.buckets:
        L.append(f"| {b.name} | " + " | ".join(str(matrix[b.name][g[0]]) for g in cfg.groups) + f" | {sum(matrix[b.name].values())} | {b.quota} |")
    L += ["", "Groups: " + "; ".join(f"{g[0]} {g[1]}" for g in cfg.groups), "",
          "## 3. Planned quota allocation (proportional, largest-remainder, at least one slot per non-empty group)", "",
          "| Bucket | " + " | ".join(g[0] for g in cfg.groups) + " | Slots |", "|---|" + "---|" * (len(cfg.groups) + 1)]
    for b in cfg.buckets:
        L.append(f"| {b.name} | " + " | ".join(str(allocation[b.name][g[0]]) for g in cfg.groups) + f" | {sum(allocation[b.name].values())} |")
    L += ["", "*This allocation is based on the candidate population BEFORE revenue, history, common-stock and cover-page checks "
              "(those are company-specific and run in the draw). If a group runs out of eligible companies, its slots go to other "
              "groups in the same bucket.*", "", "## 4. Data quality", ""]
    tier = Counter(r["float_tier"] for r in population)
    L += [f"- Float age tiers among candidates: CURRENT {tier['CURRENT']}, AGING {tier['AGING']} "
          f"(limits: CURRENT up to {cfg.current_max_days} days, AGING up to {cfg.aging_max_days}, STALE beyond; STALE is excluded as STALE_FLOAT)",
          f"- Float measurement dates flagged against the filing's fiscal year-end (SEC's July 2025 error pattern): "
          f"at fiscal year-end {flags['FLOAT_DATE_AT_FISCAL_YEAR_END']}, unexpected {flags['FLOAT_DATE_UNEXPECTED']}, unknown {flags['FLOAT_FILING_PERIOD_UNKNOWN']}",
          f"- Floats flagged as possible scaling errors: too small {reasons['FLOAT_SCALE_SUSPECT_LOW']}, too large {reasons['FLOAT_SCALE_SUSPECT_HIGH']}",
          f"- Multi-class companies (float may cover one class): {flags['MULTI_CLASS_FLOAT_MAY_COVER_ONE_CLASS']}",
          f"- Float taken from an amended 10-K/A: {flags['FLOAT_FROM_AMENDED_FILING']}",
          f"- Unmapped SIC codes sent to the default group: {flags['SIC_UNMAPPED_DEFAULT_GROUP']}",
          f"- No exchange recorded in the filing list: {flags['NO_EXCHANGE_IN_SUBMISSIONS']}",
          f"- Frame problems: {meta['frame_problems'] or 'none'} | frames found: {len(meta['frames_found'])}", ""]
    unresolved = [r for r in rows if r["decision"] == "UNRESOLVED"]
    if unresolved:
        L += ["### Unresolved candidates (must be fixed before a final draw)", "", "| CIK | Name | Reason |", "|---|---|---|"]
        L += [f"| {r['cik']} | {r['name']} | {r['reason']} |" for r in unresolved[:25]]
        L += [""] if len(unresolved) <= 25 else [f"| ... | {len(unresolved) - 25} more | |", ""]
    L += ["## 5. Resource usage", "",
          f"- Requests recorded: **{use['requests_recorded']}** | by kind: {use['by_kind']}",
          f"- Data volume (decoded): **{use['decoded_bytes'] / 1e9:.2f} GB** | evidence stored: {use['evidence_files']} files, "
          f"**{use['evidence_compressed_bytes'] / 1e6:.0f} MB** compressed on disk",
          f"- Time: {use['first_request_utc']} to {use['last_request_utc']} ({use['elapsed_seconds'] / 60:.1f} minutes elapsed)", ""]
    return "\n".join(L) + "\n"


# ---------------------------------------------------------------------------------------------------------------
# Stage D: the final draw (implemented and tested; NOT executed in the dry run)
# ---------------------------------------------------------------------------------------------------------------
def _main_document_name(index_json: Dict[str, Any]) -> Optional[str]:
    import re
    docs = [i for i in index_json.get("directory", {}).get("item", [])
            if i["name"].lower().endswith(".htm") and not re.match(r"R\d", i["name"])]
    return max(docs, key=lambda i: int(i.get("size") or 0))["name"] if docs else None


def make_filing_checker(cfg: U.Config, collector: I.Collector):
    """Revision r1: eligibility from the company's own filings. Returns an Evaluation to stop on, or None to continue."""
    def check(cand: Dict[str, Any], raw: Dict[str, Any], text: str, cover: "cover_page.Cover", detail: Dict[str, Any]):
        info: Dict[str, Any] = {"rules_revision": EF.RULES_REVISION}
        detail["eligibility"] = info

        def stop(status: str, reason: str) -> U.Evaluation:
            return U.Evaluation(status, reason, detail)

        # 1. REIT
        concept_names = [n for tax, concepts in raw.get("facts", {}).items() if tax != "dei" for n in concepts]
        reit = EF.reit_assessment(text, concept_names)
        info["reit"] = {k: reit[k] for k in ("verdict", "self_statements", "mentions", "xbrl_concepts")}
        if reit["verdict"] == "CONFIRMED":
            return stop("EXCLUDE", U.REIT_FROM_FILING)
        if reit["verdict"] == "AMBIGUOUS":
            return stop("UNRESOLVED", U.UNRESOLVED_REIT_AMBIGUOUS)
        # 2. financial company, insurer, BDC, SPAC, utility (first-person statements only)
        kind = EF.registrant_kind_assessment(text)
        if kind:
            info["registrant_kind"] = kind["label"]
            info["registrant_kind_evidence"] = kind["evidence"]
            return stop("EXCLUDE", kind["reason"])
        # 3. still listed and reporting: the filing list from stored evidence
        outcome, sub = collector.json("submissions", str(cand["cik"]), submissions_url(cand["cik"]))
        if outcome != I.OK:
            return stop("UNRESOLVED", U.UNRESOLVED_FILING_LIST)
        recent = sub.get("filings", {}).get("recent", {})
        notices = EF.candidate_notices(recent, cand["float_filing_date"], cfg.as_of)
        considered = []
        for n in notices:
            name = EF.raw_notice_document_name(n["document"])
            url = I.FILING_DOC_URL.format(cik=cand["cik"], accn_nodash=n["accession"].replace("-", ""), name=name)
            result = collector.get("status_notice", n["accession"], url, lambda c: len(c) > 200)
            if result.outcome != I.OK:
                info["status_notices"] = considered
                return stop("UNRESOLVED", U.UNRESOLVED_STATUS_NOTICE)
            kind_of_class = EF.security_class_kind(EF.notice_class_segment(name, result.content))
            considered.append({"form": n["form"], "date": n["date"], "class": kind_of_class, "relisted": n["relisted"]})
            if kind_of_class == "UNKNOWN":
                info["status_notices"] = considered
                return stop("UNRESOLVED", U.UNRESOLVED_STATUS_NOTICE)
            if kind_of_class == "COMMON":
                if n["form"].startswith("15"):
                    info["status_notices"] = considered
                    return stop("EXCLUDE", U.REGISTRATION_TERMINATED)
                if not n["relisted"]:
                    info["status_notices"] = considered
                    return stop("EXCLUDE", U.DELISTED_COMMON_STOCK)
        info["status_notices"] = considered
        timely = EF.timeliness(recent, cand["period_of_report"], cfg.as_of)
        info["timeliness"] = timely
        if not timely["ok"]:
            return stop("EXCLUDE", U.REPORTING_DELINQUENT)
        # 4. exchange printed on the cover (NYSE American is accepted but flagged: the SEC labels it plain "NYSE")
        names = EF.cover_exchanges(cover)
        exchange = EF.exchange_assessment(names)
        info["cover_exchanges"] = names
        if exchange["unrecognised_only"]:
            return stop("UNRESOLVED", U.UNRESOLVED_EXCHANGE_NAME)
        if exchange["nyse_american"]:
            info["exchange_flag"] = "EXCHANGE_NYSE_AMERICAN_NOT_NYSE"
        return None
    return check


def make_evaluator(cfg: U.Config, collector: I.Collector, filing_checks: bool = False) -> Callable[[Dict[str, Any]], U.Evaluation]:
    def get_facts(cand: Dict[str, Any]):
        outcome, data = collector.json("companyfacts", str(cand["cik"]), sec_client.COMPANYFACTS_URL.format(cik=f"{cand['cik']:010d}"))
        if outcome == I.OK:
            return data
        if outcome == I.NOT_FOUND:
            return None
        raise U.Unresolved(U.UNRESOLVED_COMPANYFACTS, f"company facts not available ({outcome})")

    def get_cover_text(cand: Dict[str, Any]) -> str:
        accn = cand["float_accn"]
        base = {"cik": cand["cik"], "accn_nodash": accn.replace("-", "")}
        name = cand.get("primary_document") or None  # the filing list names the 10-K document exactly
        if not name:  # fallback: the largest non-exhibit .htm file in the filing
            outcome, index = collector.json("filing_index", accn, I.FILING_INDEX_URL.format(**base))
            name = _main_document_name(index) if outcome == I.OK else None
            if not name:
                raise U.Unresolved(U.UNRESOLVED_COVER, f"filing index for {accn} not available ({outcome})")
        result = collector.get("filing_document", accn, I.FILING_DOC_URL.format(name=name, **base), I.valid_html)
        if result.outcome != I.OK:
            raise U.Unresolved(U.UNRESOLVED_COVER, f"10-K document for {accn} not available ({result.outcome})")
        return cover_page.html_to_text(result.content.decode("utf-8", errors="replace"))

    checker = make_filing_checker(cfg, collector) if filing_checks else None
    return lambda cand: U.evaluate_candidate(cand, cfg, get_facts, get_cover_text, filing_checker=checker)


def population_for_draw(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [{"cik": int(r["cik"]), "name": r["name"], "tickers": r["tickers"], "bucket": r["bucket"],
             "industry_group": r["industry_group"], "float_value": float(r["float_usd"]), "float_date": r["float_measured"],
             "float_accn": r["float_filing_accession"], "float_tier": r["float_tier"], "flags": ";".join(r["flags"]),
             "period_of_report": r.get("float_filing_period_of_report", ""),
             "sic": r["sic"], "sic_description": r["sic_description"], "float_filing_form": r["float_filing_form"],
             "float_filing_date": r["float_filing_date"], "float_acceptance_utc": r["float_acceptance_utc"],
             "primary_document": r["float_primary_document"]}
            for r in rows if r["decision"] == "POPULATION"]


def run_final_draw(cfg: U.Config, rows: List[Dict[str, Any]], collector: I.Collector, filing_checks: bool = False) -> U.DrawResult:
    """Refuses to start while any candidate is UNRESOLVED at the population stage, so nothing is silently skipped."""
    unresolved = [r for r in rows if r["decision"] == "UNRESOLVED"]
    if unresolved:
        raise U.Unresolved("POPULATION_HAS_UNRESOLVED", f"{len(unresolved)} candidates are UNRESOLVED; resolve them (re-run collect) first")
    allocation = compute_allocation(rows, cfg)
    return U.run_draw(population_for_draw(rows), allocation, cfg.bucket_names, cfg.seed, make_evaluator(cfg, collector, filing_checks))


# ---------------------------------------------------------------------------------------------------------------
# Draw outputs: the universe file, every decision, and a run record that binds the result to its frozen inputs
# ---------------------------------------------------------------------------------------------------------------
UNIVERSE_COLUMNS = [
    "bucket", "industry_group", "industry_group_name", "cik", "tickers", "name", "sic", "sic_description", "public_float_usd",
    "float_measured_date_tagged", "float_measured_date_cover", "float_age_days_at_as_of", "float_tier", "float_status",
    "float_filing_accession", "float_filing_form", "float_filing_date", "float_acceptance_utc",
    "float_source", "cover_verification", "cover_value_text", "latest_annual_revenue_usd", "latest_revenue_period_end",
    "annual_periods", "flags", "draw_cell", "selection_key", "examined_index",
]
UNIVERSE_COLUMNS_R1 = UNIVERSE_COLUMNS + ["revenue_concept_used", "revenue_basis_flag", "cover_exchanges", "eligibility_rules_revision"]
DECISION_COLUMNS = ["bucket", "industry_group", "examined_index", "cik", "outcome", "reason", "detail_json"]


def write_draw_outputs(out_dir: Path, cfg: U.Config, result: U.DrawResult, manifest: I.Manifest, provenance: Dict[str, Any],
                       requests_this_run: int, created_utc: str, revision_mode: bool = False) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    decisions_path = out_dir / "draw_decisions.csv"
    with open(decisions_path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=DECISION_COLUMNS, lineterminator="\n")
        writer.writeheader()
        for d in result.decisions:
            writer.writerow({"bucket": d["bucket"], "industry_group": d["industry_group"], "examined_index": d["examined_index"],
                             "cik": d["cik"], "outcome": d["outcome"], "reason": d["reason"],
                             "detail_json": json.dumps(d["detail"], sort_keys=True)})
    if result.complete:
        order = {b: i for i, b in enumerate(cfg.bucket_names)}
        selected = sorted(result.selected, key=lambda c: (order[c["bucket"]], c["industry_group"], c["selection_key"]))
        with open(out_dir / "universe.csv", "w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=UNIVERSE_COLUMNS_R1 if revision_mode else UNIVERSE_COLUMNS, lineterminator="\n")
            writer.writeheader()
            for c in selected:
                ev = c["evaluation"]
                writer.writerow({
                    "bucket": c["bucket"], "industry_group": c["industry_group"], "industry_group_name": cfg.group_name(c["industry_group"]),
                    "cik": c["cik"], "tickers": c["tickers"], "name": c["name"], "sic": c["sic"], "sic_description": c["sic_description"],
                    "public_float_usd": f"{c['float_value']:.0f}", "float_measured_date_tagged": c["float_date"],
                    "float_measured_date_cover": ev.get("cover_date", ""),  # for derived statuses this is the DERIVED date (see cover_verification)
                    "float_age_days_at_as_of": ev.get("float_age_days_from_cover", (cfg.as_of - date.fromisoformat(c["float_date"])).days),
                    "float_tier": ev.get("float_tier_from_cover", c["float_tier"]),
                    "float_status": ("VERIFIED_VALUE_DATE_DERIVED" if ev.get("cover_status", "").startswith("VERIFIED_DATE_DERIVED") else "VERIFIED_AGAINST_10K_COVER")
                    if ev.get("cover_status", "").startswith("VERIFIED") else ev.get("cover_status", "MANUAL"),
                    "float_filing_accession": c["float_accn"], "float_filing_form": c["float_filing_form"],
                    "float_filing_date": c["float_filing_date"], "float_acceptance_utc": c["float_acceptance_utc"],
                    "float_source": "SEC frames dei:EntityPublicFloat (a size proxy, NOT market capitalization)",
                    "cover_verification": ev.get("cover_status", ""), "cover_value_text": ev.get("cover_value_text", ""),
                    "latest_annual_revenue_usd": f"{ev['latest_revenue_usd']:.0f}" if "latest_revenue_usd" in ev else "",
                    "latest_revenue_period_end": ev.get("latest_revenue_period_end", ""), "annual_periods": ev.get("annual_periods", ""),
                    "flags": c["flags"] + (";" + ev["eligibility"]["exchange_flag"] if ev.get("eligibility", {}).get("exchange_flag") else "")
                    + (";" + "REVENUE_" + ev["revenue_basis_flag"].split(":")[0] if ev.get("revenue_basis_flag") else "")
                    + (";FLOAT_DATE_CORRECTED_FROM_COVER" if ev.get("cover_status") == "VERIFIED_DATE_CORRECTED" else "")
                    + (";FLOAT_DATE_DERIVED_NOT_STATED_ON_COVER" if ev.get("cover_status", "").startswith("VERIFIED_DATE_DERIVED") else "")
                    + (";FLOAT_DATE_CORRECTED_BY_DERIVATION" if ev.get("cover_status") == "VERIFIED_DATE_DERIVED_CORRECTED" else ""),
                    "draw_cell": c["draw_cell"], "selection_key": c["selection_key"], "examined_index": c["examined_index"],
                    **({"revenue_concept_used": ev.get("revenue_concept_used", ""), "revenue_basis_flag": ev.get("revenue_basis_flag", ""),
                        "cover_exchanges": ";".join(ev.get("eligibility", {}).get("cover_exchanges", [])),
                        "eligibility_rules_revision": ev.get("eligibility", {}).get("rules_revision", "")} if revision_mode else {})})
    record = {
        "universe_id": cfg.universe_id, "complete": result.complete, "created_utc": created_utc,
        "config_sha256": cfg.sha256, "input_manifest_fingerprint": manifest.fingerprint(), "seed": cfg.seed, "as_of_date": str(cfg.as_of),
        "selected_by_bucket": dict(Counter(c["bucket"] for c in result.selected)), "candidates_examined": len(result.decisions),
        "outcomes": dict(Counter(d["outcome"] for d in result.decisions)), "shortfalls": result.shortfalls,
        "blocked_on": result.blocked_on, "network_requests_this_run": requests_this_run, "code": provenance,
        "reproduction": "Re-run `draw --offline` against the stored evidence and the same config: the result must be byte-identical.",
        "purpose_statement": cfg.raw["purpose_statement"]}
    if revision_mode:
        record["eligibility_rules_revision"] = EF.RULES_REVISION
    (out_dir / "run_record.json").write_text(json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8")
