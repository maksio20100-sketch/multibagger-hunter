"""A tiny fake SEC for ledger tests: serves canned JSON by URL, exactly like sec_client.fetch_bytes would."""

import json
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import sec_client


def fact(val, end="2023-12-31", start="2023-01-01", accn="0000000001-24-000001", form="10-K", filed="2024-02-01",
         fy=2023, fp="FY", frame=None):
    entry = {"start": start, "end": end, "val": val, "accn": accn, "form": form, "filed": filed, "fy": fy, "fp": fp}
    if frame:
        entry["frame"] = frame
    return entry


def companyfacts(revenue_facts: List[dict], dei_facts: Optional[Dict[str, List[dict]]] = None) -> dict:
    facts: Dict[str, Any] = {"us-gaap": {"Revenues": {"units": {"USD": revenue_facts}}}}
    if dei_facts:
        facts["dei"] = {name: {"units": {"USD": entries}} for name, entries in dei_facts.items()}
    return {"cik": 1, "entityName": "Test Corp", "facts": facts}


def filing(accn="A-1", form="10-K", filed="2024-02-01", accepted="2024-02-01T21:30:00.000Z", report="2023-12-31"):
    return (accn, form, filed, accepted, report)


def submissions(filings: Optional[List[tuple]] = None, pages: Optional[List[dict]] = None) -> dict:
    filings = filings if filings is not None else [filing()]
    recent = {"accessionNumber": [f[0] for f in filings], "form": [f[1] for f in filings],
              "filingDate": [f[2] for f in filings], "acceptanceDateTime": [f[3] for f in filings],
              "reportDate": [f[4] for f in filings], "primaryDocument": ["doc.htm"] * len(filings),
              "isXBRL": [1] * len(filings)}
    return {"cik": "1", "filings": {"recent": recent, "files": pages or []}}


class FakeSec:
    """companies = {ticker: {"cik": int, "facts": dict, "subs": dict, "pages": {url: dict}}}"""

    def __init__(self, companies: Dict[str, dict]):
        self.companies = companies

    @classmethod
    def single(cls, facts: dict, subs: Optional[dict] = None, ticker: str = "TEST", cik: int = 1,
               pages: Optional[Dict[str, dict]] = None) -> "FakeSec":
        return cls({ticker: {"cik": cik, "facts": facts, "subs": subs or submissions(), "pages": pages or {}}})

    def __call__(self, url):
        by_cik = {f"{c['cik']:010d}": c for c in self.companies.values()}
        if url == sec_client.TICKERS_URL:
            body = {str(i): {"cik_str": c["cik"], "ticker": t, "title": t} for i, (t, c) in enumerate(self.companies.items())}
        else:
            body = None
            for cik, company in by_cik.items():
                if url == sec_client.SUBMISSIONS_URL.format(cik=cik):
                    body = company["subs"]
                elif url == sec_client.COMPANYFACTS_URL.format(cik=cik):
                    body = company["facts"]
                elif url in company.get("pages", {}):
                    body = company["pages"][url]
            if body is None:
                raise AssertionError(f"unexpected URL {url}")
        return json.dumps(body, sort_keys=True).encode(), 200, {"ETag": '"abc"', "Last-Modified": "x", "Date": "y"}


def clock(start: datetime):
    state = {"t": start}

    def now():
        state["t"] += timedelta(seconds=1)
        return state["t"]
    return now


def day(n: int) -> datetime:
    """A fixed moment n days after 2026-01-01 12:00 UTC (each test snapshot gets its own day)."""
    return datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc) + timedelta(days=n)
