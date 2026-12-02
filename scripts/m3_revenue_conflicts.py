"""How much do the reported REVENUE conflicts in the M3 quarterly dataset matter for recent periods? (M3 cutover analysis; docs/M3_REVENUE_CONFLICTS.md)

    python scripts/m3_revenue_conflicts.py <M3 ledger folder> [--as-of 2026-12-01T15:25:28Z] [--out record.json]

It rebuilds the quarterly data exactly as the dataset builder does (same ledger, same as-of moment, the project's own `quarterly.Builder`), then, for every revenue row that the
dataset reports as a conflict, recomputes the OTHER figure the conflict is against and measures the gap:

    INDEPENDENT_DISAGREE[_AT_ORIGINAL_VINTAGE]   a directly reported quarter against the year-to-date difference (Q2 = H1 - Q1, Q3 = M9 - H1, Q4 = FY - M9). The reported figure is
                                                 what the dataset publishes; the gap is how far the alternative is from it.
    Q4_CHECK_INDEPENDENT_CONFLICT                Q4 is withheld (blank) because FY - (Q1+Q2+Q3) differs from FY - M9; the gap is how far apart those two are.
    TTM_CONFLICT                                 a trailing-twelve-month value is withheld because four reported quarters contradict the cumulative figures.

and answers, per measure: how many are in the RECENT window (periods ending in the last 24 months before the as-of moment) and in each company's latest four quarters; how big the gap
is relative to the reported figure (<0.1%, 0.1-1%, 1-5%, >=5%); whether the gap involves a figure that was restated (a different vintage) or inputs from different filings (a
restatement or a reclassification is then the likely cause); and what the conflicts do to each company's LATEST published quarter and TTM revenue.

It reads the ledger only, makes no request and writes only the optional --out record. Nothing here changes any dataset.
"""

import argparse
import json
import sys
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import active_universe  # noqa: E402
import annual_extract as AE  # noqa: E402
import ledger  # noqa: E402
import ledger_v2  # noqa: E402
import m3_metrics as MM  # noqa: E402
import quarterly as QT  # noqa: E402
import quarterly_dataset as QD  # noqa: E402

RECENT_MONTHS = 24
BINS = ((0.001, "<0.1%"), (0.01, "0.1-1%"), (0.05, "1-5%"), (float("inf"), ">=5%"))
SLOT_INPUTS = {2: ("H1", "Q1"), 3: ("M9", "H1"), 4: ("FY", "M9")}


def size_bin(relative: float) -> str:
    for limit, label in BINS:
        if relative < limit:
            return label
    return BINS[-1][1]


def _fact_summary(f: Any) -> Dict[str, Any]:
    return {"accession": f.accn, "value": f.value, "accepted_utc": f.accepted.strftime("%Y-%m-%dT%H:%M:%SZ") if hasattr(f.accepted, "strftime") else str(f.accepted),
            "restated": bool(f.restated), "versions": f.n_versions}


def analyse_company(builder: QT.Builder, result: QT.CompanyQuarterly, as_of: datetime) -> Dict[str, Any]:
    """The revenue conflicts of one company, each with the figure it conflicts with and the gap."""
    cutoff = (as_of - timedelta(days=round(365.25 * RECENT_MONTHS / 12))).date()
    years = {y.end: y for y in builder.calendar.years}
    revenue_rows = [r for r in result.rows if r.metric == MM.REVENUE and r.pid is not None]
    period_ends = sorted({r.period_end for r in revenue_rows if r.period_end and r.period_end <= as_of.date()})
    latest4 = set(period_ends[-4:])
    cases: List[Dict[str, Any]] = []
    for r in revenue_rows:
        if r.check.startswith("INDEPENDENT_DISAGREE") and r.pid.slot in SLOT_INPUTS and r.value is not None:
            year, p = years[r.pid.fiscal_year_end], builder.year_pids(years[r.pid.fiscal_year_end])
            cum, prior = SLOT_INPUTS[r.pid.slot]
            a, b = builder.value_fact(MM.REVENUE, p[cum], r.concept), builder.value_fact(MM.REVENUE, p[prior], r.concept)
            rep = builder.value_fact(MM.REVENUE, p[f"Q{r.pid.slot}"], r.concept)
            if a is None or b is None or rep is None:
                continue
            original = r.check.endswith("_AT_ORIGINAL_VINTAGE")
            vintage, (fa, fb) = builder.vintage_set([a[0], b[0]])
            compare = builder.fact_at(rep[0], "ORIGINAL") if original else rep[0]
            derived = fa.value - fb.value
            gap = derived - compare.value
            relative = abs(gap) / abs(compare.value) if compare.value else float("inf")
            cases.append({"kind": "QUARTER_VS_YTD", "fiscal_year": year.end.year, "slot": r.pid.slot, "period_end": r.period_end.isoformat(), "published": r.value,
                          "reported_compared": compare.value, "other_figure": derived, "gap": gap, "relative_gap": relative, "size": size_bin(relative),
                          "tolerance": builder.tol([compare, fa, fb]), "vintage": "ORIGINAL" if original else vintage,
                          "mixed_filings": len({compare.accn, fa.accn, fb.accn}) > 1, "restated_input": any(f.restated for f in (rep[0], a[0], b[0])),
                          "reported": _fact_summary(compare), "inputs": [_fact_summary(fa), _fact_summary(fb)],
                          "recent": r.period_end >= cutoff, "latest4": r.period_end in latest4})
        elif r.check == "Q4_CHECK_INDEPENDENT_CONFLICT" and r.pid.slot == 4:
            year = years[r.pid.fiscal_year_end]
            p = builder.year_pids(year)
            found = [builder.value_fact(MM.REVENUE, p[f"Q{k}"], r.concept) for k in (1, 2, 3)]
            fy, m9 = builder.value_fact(MM.REVENUE, p["FY"], r.concept), builder.value_fact(MM.REVENUE, p["M9"], r.concept)
            if any(h is None for h in found) or fy is None or m9 is None:
                continue
            vintage, vset = builder.vintage_set([fy[0], m9[0]] + [h[0] for h in found])
            alt, base = vset[0].value - sum(f.value for f in vset[2:]), vset[0].value - vset[1].value
            relative = abs(alt - base) / abs(base) if base else float("inf")
            cases.append({"kind": "Q4_SUM_VS_NINE_MONTHS", "fiscal_year": year.end.year, "slot": 4, "period_end": r.period_end.isoformat(), "published": None, "reported_compared": base,
                          "other_figure": alt, "gap": alt - base, "relative_gap": relative, "size": size_bin(relative), "tolerance": builder.tol(vset), "vintage": vintage,
                          "mixed_filings": len({f.accn for f in vset}) > 1, "restated_input": any(f.restated for f in vset), "recent": r.period_end >= cutoff,
                          "latest4": r.period_end in latest4})
    ttm_revenue = [t for t in result.ttm if t.metric == MM.REVENUE and t.period_end and t.period_end <= as_of.date()]
    conflicts_ttm = [t for t in ttm_revenue if t.code == "TTM_CONFLICT"]
    latest_ttm = max(ttm_revenue, key=lambda t: t.period_end, default=None)
    published_q = {r.period_end: r.value for r in revenue_rows if r.pid.slot in (1, 2, 3, 4) and r.value is not None and r.period_end}
    ttm_basis = []
    for t in ttm_revenue:
        if t.value is None or "QUARTER_CHECK_ISSUE_IN_WINDOW" not in t.flags:
            continue
        ends = sorted(e for e in published_q if e <= t.period_end)[-4:]
        if len(ends) == 4 and 80 <= (ends[-1] - ends[0]).days <= 290 and ends[-1] == t.period_end:
            total = sum(published_q[e] for e in ends)       # the four quarters as the dataset publishes them (Q4 derived where not reported)
            ttm_basis.append({"period_end": t.period_end.isoformat(), "ttm": t.value, "sum_of_four_published_quarters": total, "relative_gap": abs(t.value - total) / abs(total) if total else None,
                              "recent": t.period_end >= cutoff, "latest": t is max(ttm_revenue, key=lambda x: x.period_end)})
    latest_q = max((r for r in revenue_rows if r.period_end and r.period_end <= as_of.date() and r.pid.slot in (1, 2, 3, 4)), key=lambda r: r.period_end, default=None)
    return {
        "cases": cases,
        "ttm_conflicts": [{"period_end": t.period_end.isoformat(), "recent": t.period_end >= cutoff, "latest4": t.period_end in latest4} for t in conflicts_ttm],
        "latest_quarter": None if latest_q is None else {"period_end": latest_q.period_end.isoformat(), "code": latest_q.code, "check": latest_q.check, "has_value": latest_q.value is not None},
        "latest_ttm": None if latest_ttm is None else {"period_end": latest_ttm.period_end.isoformat(), "code": latest_ttm.code, "check": latest_ttm.check, "has_value": latest_ttm.value is not None,
                                                        "flags": list(latest_ttm.flags)},
        "revenue_quarters": len([r for r in revenue_rows if r.pid.slot in (1, 2, 3, 4)]),
        "flagged_ttm_basis": ttm_basis,
    }


def summarise(per_company: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    cases = [dict(c, ticker=t) for t, d in per_company.items() for c in d["cases"]]
    out: Dict[str, Any] = {"companies": len(per_company), "companies_with_a_conflict": sum(1 for d in per_company.values() if d["cases"] or d["ttm_conflicts"])}
    for label, selector in (("all", lambda c: True), ("recent_24_months", lambda c: c["recent"]), ("latest_four_quarters", lambda c: c["latest4"])):
        chosen = [c for c in cases if selector(c)]
        by_kind = {}
        for kind in ("QUARTER_VS_YTD", "Q4_SUM_VS_NINE_MONTHS"):
            of_kind = [c for c in chosen if c["kind"] == kind]
            by_kind[kind] = {"count": len(of_kind), "by_size": dict(Counter(c["size"] for c in of_kind)), "mixed_filings": sum(1 for c in of_kind if c["mixed_filings"]),
                             "restated_input": sum(1 for c in of_kind if c["restated_input"]), "original_vintage": sum(1 for c in of_kind if c["vintage"] == "ORIGINAL"),
                             "companies": len({c["ticker"] for c in of_kind}), "max_relative_gap": max((c["relative_gap"] for c in of_kind), default=0.0)}
        ttm = [dict(t, ticker=tk) for tk, d in per_company.items() for t in d["ttm_conflicts"] if selector(t)]
        out[label] = {"revenue_conflicts": by_kind, "ttm_conflicts": {"count": len(ttm), "companies": len({t["ticker"] for t in ttm})}}
    latest = {"latest_quarter_has_value": 0, "latest_quarter_conflict": 0, "latest_ttm_has_value": 0, "latest_ttm_withheld_conflict": 0, "latest_ttm_unavailable": 0, "latest_ttm_flagged_window": 0}
    withheld, flagged = [], []
    for ticker, d in per_company.items():
        q, t = d["latest_quarter"], d["latest_ttm"]
        if q and q["has_value"]:
            latest["latest_quarter_has_value"] += 1
        if q and q["check"].startswith(("INDEPENDENT_DISAGREE", "Q4_CHECK_INDEPENDENT_CONFLICT")) or (q and q["code"] == "Q_CONFLICT"):
            latest["latest_quarter_conflict"] += 1
        if t and t["has_value"]:
            latest["latest_ttm_has_value"] += 1
            if "QUARTER_CHECK_ISSUE_IN_WINDOW" in t["flags"]:
                latest["latest_ttm_flagged_window"] += 1
                flagged.append(ticker)
        elif t and t["code"] == "TTM_CONFLICT":
            latest["latest_ttm_withheld_conflict"] += 1
            withheld.append(ticker)
        else:
            latest["latest_ttm_unavailable"] += 1
    out["latest_published_state"] = latest
    out["flagged_ttm_basis_gaps_recent"] = sorted(({"ticker": tk, **b} for tk, d in per_company.items() for b in d["flagged_ttm_basis"] if b["recent"]),
                                                 key=lambda b: (-(b["relative_gap"] or 0.0), b["ticker"], b["period_end"]))
    out["companies_latest_ttm_withheld_by_conflict"] = sorted(withheld)
    out["companies_latest_ttm_published_with_window_flag"] = sorted(flagged)
    recent_big = sorted((c for c in cases if c["recent"] and c["size"] in ("1-5%", ">=5%")), key=lambda c: -c["relative_gap"])
    out["recent_cases_of_1_percent_or_more"] = [{k: c[k] for k in ("ticker", "kind", "fiscal_year", "slot", "period_end", "published", "reported_compared", "other_figure", "gap", "relative_gap",
                                                                    "vintage", "mixed_filings", "restated_input")} for c in recent_big]
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("ledger_dir", type=Path)
    parser.add_argument("--as-of", default="", help="UTC moment like 2026-12-01T15:25:28Z (default: the as-of of the quarterly dataset next to the ledger, if any)")
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args()
    ledger_dir = args.ledger_dir
    as_of_text = args.as_of
    if not as_of_text:
        manifest = ledger_dir.parent / "quarterly_engineering_v1" / "MANIFEST.json"
        if not manifest.exists():
            parser.error("no --as-of given and no quarterly dataset next to the ledger")
        as_of_text = json.loads(manifest.read_text())["as_of_utc"]
    as_of = datetime.strptime(as_of_text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    moment = AE.AsOf(as_of)
    members = active_universe.load_active_universe(ROOT).members
    seed, captures, events = AE.seed_snapshot_id(ledger_dir), ledger.read_csv(ledger_dir / "captures.csv"), ledger_v2.load_events(ledger_dir)
    in_scope = MM.metric_concepts_in_scope(QD._scope_of_ledger(ledger_dir))
    per_company: Dict[str, Dict[str, Any]] = {}
    for m in members:
        view = AE.load_company_view(ledger_dir, m.cik10, moment, seed, captures, events, taxonomies=("us-gaap", "dei"), include_instants=True)
        builder = QT.Builder(view, m.primary_ticker, metrics_in_scope=in_scope)
        per_company[m.primary_ticker] = analyse_company(builder, builder.build(), as_of)
    summary = summarise(per_company)
    summary["as_of_utc"], summary["recent_window_months"] = as_of_text, RECENT_MONTHS
    record = {"summary": summary, "cases": [dict(c, ticker=t) for t, d in per_company.items() for c in d["cases"]]}
    if args.out:
        args.out.write_text(json.dumps(record, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=1, sort_keys=True))


if __name__ == "__main__":
    main()
