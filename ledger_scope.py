"""WHAT the M2 ledger records (the expanded scope approved for M2), and how a raw SEC file becomes ledger rows.

M0's ledger recorded only the concepts the five-company app uses, and only 10-K / 10-Q filings. M2 widens that, because the raw evidence is
kept and anything outside the scope can always be added later by re-reading it:

  FACTS    the concepts of `financials.METRICS` plus every revenue-candidate concept we know of (needed to identify CONSOLIDATED revenue and
           to notice when a company's total sits under a different name), plus the two cover-page facts (public float, shares outstanding).
  FILINGS  every 10-K and 10-Q family filing (annual and quarterly reports and their amendments) AND the filings that tell us a company
           is no longer a normal reporting, listed company: Forms 25 / 25-NSE (delisting), 15 (deregistration), NT 10-K / NT 10-Q (late
           filing notices) and 8-A12B (a new exchange registration, which marks a transfer rather than a delisting).

The rows have exactly the columns the v2 ledger already uses (`ledger_v2.FACTS`, `ledger_v2.FILINGS`), so v2's append-only machinery
and checks are reused unchanged. Nothing here uses `financials.py`'s extraction (it stays untouched, as decided).

POINT-IN-TIME HONESTY: a filing's ACCEPTANCE timestamp is stored exactly as the SEC gives it. If it is missing the field stays EMPTY. It is
never filled from the filing date (the filing date is a different thing: after 5:30 pm Eastern it is the next business day, and in rare old
cases it is even EARLIER than acceptance). `known_at()` returns None for a missing timestamp unless a caller explicitly asks for the labelled,
lower-confidence fallback.
"""

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import financials
import universe

SCOPE_ID = "m2-scope-1"

REVENUE_CANDIDATE_EXTRAS = ("SalesRevenueServicesNet",)  # beyond financials.METRICS["revenue"] and universe.FALLBACK_REVENUE_CONCEPTS
NOTICE_FORMS = ("25", "25-NSE", "15-12B", "15-12G", "15-15D", "15F-12B", "15F-12G",
                "NT 10-K", "NT 10-K/A", "NT 10-Q", "NT 10-Q/A", "8-A12B", "8-A12B/A")
PERIODIC_PREFIXES = ("10-K", "10-Q")

FACT_COLUMNS_KEY = ["taxonomy", "concept", "unit", "start", "end", "val", "accn", "form", "filed"]
FACT_PAYLOAD = ["fy", "fp", "frame"]
FILING_KEY = ["accession_number", "form", "filing_date", "acceptance_datetime", "report_date"]
FILING_PAYLOAD = ["primary_document", "is_xbrl"]


def ledger_concepts() -> Dict[str, List[str]]:
    us_gaap = {c for spec in financials.METRICS.values() for c in spec.concepts}
    us_gaap |= set(universe.FALLBACK_REVENUE_CONCEPTS) | set(REVENUE_CANDIDATE_EXTRAS)
    return {"us-gaap": sorted(us_gaap), "dei": ["EntityPublicFloat", "EntityCommonStockSharesOutstanding"]}


@dataclass(frozen=True)
class Scope:
    """Which concepts a ledger records. The M2 scope is the default everywhere (the cloud ledger is written under it); a wider scope is a DIFFERENT scope id
    with its own fingerprint, and a ledger folder refuses to mix scopes. A scope is a value, not a global, so two scopes can coexist."""
    scope_id: str
    extra_us_gaap: Tuple[str, ...] = ()
    extra_dei: Tuple[str, ...] = ()

    def concepts(self) -> Dict[str, List[str]]:
        base = ledger_concepts()
        # the M2 lists keep their exact order (it is part of the recorded fingerprint); extras are appended in sorted order
        return {"us-gaap": sorted(set(base["us-gaap"]) | set(self.extra_us_gaap)),
                "dei": base["dei"] + sorted(set(self.extra_dei) - set(base["dei"]))}

    def description(self) -> Dict[str, Any]:
        return {"scope_id": self.scope_id, "concepts": self.concepts(), "periodic_form_prefixes": list(PERIODIC_PREFIXES), "notice_forms": list(NOTICE_FORMS)}

    def sha256(self) -> str:
        return hashlib.sha256(json.dumps(self.description(), sort_keys=True).encode("utf-8")).hexdigest()

    def extract_fact_rows(self, companyfacts: Dict[str, Any]) -> List[Dict[str, str]]:
        return extract_fact_rows(companyfacts, self)

    @staticmethod
    def extract_filing_rows(main: Dict[str, Any], pages: List[Dict[str, Any]]) -> List[Dict[str, str]]:
        return extract_filing_rows(main, pages)


M2 = Scope(SCOPE_ID)  # the scope the cloud ledger is written under (its fingerprint is recorded in every checkpoint and dataset manifest)


def in_scope_form(form: str) -> bool:
    return form.startswith(PERIODIC_PREFIXES) or form in NOTICE_FORMS


def scope_description(scope: Optional["Scope"] = None) -> Dict[str, Any]:
    return (scope or M2).description()


def scope_sha256(scope: Optional["Scope"] = None) -> str:
    return (scope or M2).sha256()


def extract_fact_rows(companyfacts: Dict[str, Any], scope: Optional["Scope"] = None) -> List[Dict[str, str]]:
    """Every version of every fact for the scope's concepts (default: the M2 scope), as flat string rows (one row per distinct key)."""
    rows: Dict[Tuple[str, ...], Dict[str, str]] = {}
    for taxonomy, concepts in (scope or M2).concepts().items():
        for concept in concepts:
            node = companyfacts.get("facts", {}).get(taxonomy, {}).get(concept)
            if not node:
                continue
            for unit, entries in node.get("units", {}).items():
                for entry in entries:
                    row = {"taxonomy": taxonomy, "concept": concept, "unit": unit,
                           "start": entry.get("start") or "", "end": entry.get("end") or "", "val": str(entry.get("val")),
                           "accn": entry.get("accn") or "", "form": entry.get("form") or "", "filed": entry.get("filed") or "",
                           "fy": "" if entry.get("fy") is None else str(entry["fy"]), "fp": entry.get("fp") or "",
                           "frame": entry.get("frame") or ""}
                    key = tuple(row[c] for c in FACT_COLUMNS_KEY)
                    if key in rows:
                        for column in FACT_PAYLOAD:  # a duplicate: keep the most informative copy
                            rows[key][column] = rows[key][column] or row[column]
                    else:
                        rows[key] = row
    return list(rows.values())


def extract_filing_rows(main: Dict[str, Any], pages: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    """In-scope filings from the company's filing list (its `recent` block and every older page).

    The acceptance timestamp is copied exactly; a blank stays blank."""
    rows: Dict[Tuple[str, ...], Dict[str, str]] = {}
    for block in [main.get("filings", {}).get("recent", {})] + list(pages):
        for i, form in enumerate(block.get("form", [])):
            if not in_scope_form(form):
                continue

            def col(name: str) -> str:
                values = block.get(name, [])
                value = values[i] if i < len(values) else ""
                return "" if value is None else str(value)

            row = {"accession_number": col("accessionNumber"), "form": form, "filing_date": col("filingDate"),
                   "acceptance_datetime": col("acceptanceDateTime"), "report_date": col("reportDate"),
                   "primary_document": col("primaryDocument"), "is_xbrl": col("isXBRL")}
            rows[tuple(row[c] for c in FILING_KEY)] = row
    return list(rows.values())


def known_at(filing: Dict[str, str], strict: bool = True, allow_filing_date_fallback: bool = False) -> Optional[datetime]:
    """When the filing could first be known: its acceptance time (UTC).

    A missing acceptance time gives None. The ONLY way to get anything else is to ask explicitly for the fallback, which returns the
    END of the filing date in UTC; the caller is then responsible for labelling the result lower-confidence. `strict` queries (the default)
    never use it."""
    text = (filing.get("acceptance_datetime") or "").strip()
    if text:
        return datetime.strptime(text[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    if strict or not allow_filing_date_fallback or not filing.get("filing_date"):
        return None
    day = datetime.strptime(filing["filing_date"], "%Y-%m-%d")
    return day.replace(hour=23, minute=59, second=59, tzinfo=timezone.utc)
