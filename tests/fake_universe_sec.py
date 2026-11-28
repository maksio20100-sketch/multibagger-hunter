"""A fake SEC "world" for universe tests: tickers, float frames, filing lists, company facts, 10-K cover pages."""

import json
from dataclasses import dataclass, field
from datetime import date
from typing import Dict, List, Optional, Tuple

import sec_client
import universe_inputs as I
from fake_sec import companyfacts, fact


@dataclass
class Co:
    cik: int
    ticker: str
    float_value: Optional[float] = 1e9
    sic: str = "3571"
    exchange: str = "Nasdaq"
    float_end: str = "2025-06-30"
    report: str = "2025-12-31"
    form: str = "10-K"
    entity: str = "operating"
    revenues: Tuple[float, ...] = (150e6, 160e6, 170e6, 180e6)
    cover_value: Optional[float] = None  # what the COVER says, when different from the tagged float
    tickers: Tuple[str, ...] = ()
    sub_exchanges: Optional[List[str]] = None
    no_submissions: bool = False
    no_facts: bool = False
    shell: bool = False
    primary_doc: str = "main.htm"  # empty string = the filing list does not name it (forces the index.json fallback)

    @property
    def accn(self) -> str:
        return f"{self.cik:010d}-26-000001"


def cover_html(co: Co) -> str:
    end = date.fromisoformat(co.float_end)
    value = co.cover_value if co.cover_value is not None else (co.float_value or 0)
    box = "Yes ☒ No ☐" if co.shell else "Yes ☐ No ☒"
    text = (f"Indicate by check mark whether the registrant is a shell company (as defined in Rule 12b-2 of the Act). {box} "
            f"The aggregate market value of the common stock held by non-affiliates as of {end:%B} {end.day}, {end.year} was approximately "
            f"$ {value:,.0f} . Securities registered pursuant to Section 12(b) of the Act: Title of each class Common Stock "
            f"Securities registered pursuant to Section 12(g) of the Act: None")
    return "<html><body><p>" + text + "</p>" + "<p>padding</p>" * 120 + "</body></html>"


def period_for(end: str) -> str:
    d = date.fromisoformat(end)
    return f"CY{d.year}Q{(d.month - 1) // 3 + 1}I"


class FakeUniverseSec:
    def __init__(self, companies: List[Co], fail: Optional[Dict[str, int]] = None, block_after: Optional[int] = None,
                 truncate: Optional[set] = None):
        self.cos = {c.cik: c for c in companies}
        self.fail = dict(fail or {})        # url fragment -> how many times it should fail before working
        self.block_after = block_after
        self.truncate = set(truncate or [])  # url fragments whose content is cut short ONCE
        self.requests: List[str] = []

    def _ticker_rows(self):
        rows = []
        for c in self.cos.values():
            for t in (c.tickers or (c.ticker,)):
                rows.append([c.cik, f"{c.ticker} Corp", t, c.exchange])
        return {"fields": ["cik", "name", "ticker", "exchange"], "data": rows}

    def _frame(self, period: str):
        rows = [{"accn": c.accn, "cik": c.cik, "entityName": c.ticker, "loc": "US", "end": c.float_end, "val": c.float_value}
                for c in self.cos.values() if c.float_value is not None and period_for(c.float_end) == period]
        if not rows:
            raise sec_client.SecNotFound("no frame")
        return {"data": rows}

    def __call__(self, url: str):
        self.requests.append(url)
        if self.block_after is not None and len(self.requests) > self.block_after:
            raise sec_client.SecBlocked("HTTP 403")
        for fragment in list(self.fail):
            if fragment in url and self.fail[fragment] > 0:
                self.fail[fragment] -= 1
                raise sec_client.SecError("network error: simulated")
        body = self._body(url)
        raw = body if isinstance(body, bytes) else json.dumps(body, sort_keys=True).encode()
        for fragment in list(self.truncate):
            if fragment in url:
                self.truncate.discard(fragment)
                raw = raw[: len(raw) // 2]
        return raw, 200, {}

    def _body(self, url: str):
        if url == I.TICKERS_EXCHANGE_URL:
            return self._ticker_rows()
        if "/frames/dei/EntityPublicFloat/USD/" in url:
            return self._frame(url.split("/")[-1].replace(".json", ""))
        for c in self.cos.values():
            cik10 = f"{c.cik:010d}"
            if url == sec_client.SUBMISSIONS_URL.format(cik=cik10):
                if c.no_submissions:
                    raise sec_client.SecNotFound("404")
                exchanges = c.sub_exchanges if c.sub_exchanges is not None else [c.exchange]
                return {"cik": cik10, "entityType": c.entity, "sic": c.sic, "sicDescription": f"SIC {c.sic}", "name": c.ticker,
                        "tickers": list(c.tickers or (c.ticker,)), "exchanges": exchanges, "fiscalYearEnd": "1231",
                        "filings": {"recent": {"accessionNumber": [c.accn], "form": [c.form], "filingDate": ["2026-02-15"],
                                               "reportDate": [c.report], "acceptanceDateTime": ["2026-02-15T21:00:00.000Z"],
                                               "primaryDocument": [c.primary_doc]}, "files": []}}
            if url == sec_client.COMPANYFACTS_URL.format(cik=cik10):
                if c.no_facts:
                    raise sec_client.SecNotFound("404")
                n = len(c.revenues)
                return companyfacts([fact(v, start=f"{2025 - n + 1 + i}-01-01", end=f"{2025 - n + 1 + i}-12-31",
                                          accn=f"{c.cik}-A{i}", filed=f"{2026 - n + 1 + i}-02-15") for i, v in enumerate(c.revenues)])
            base = f"https://www.sec.gov/Archives/edgar/data/{c.cik}/{c.accn.replace('-', '')}/"
            if url == base + "index.json":
                return {"directory": {"item": [{"name": "main.htm", "size": "50000"}, {"name": "R1.htm", "size": "100"}]}}
            if url == base + "main.htm":
                return cover_html(c).encode()
        raise sec_client.SecNotFound(f"unexpected URL {url}")


def standard_world() -> List[Co]:
    return [
        Co(1, "AAA", 100e6, "3571"), Co(2, "BBB", 200e6, "7372"), Co(3, "CCC", 80e6, "2834", revenues=(10e6, 20e6, 30e6, 50e6)),
        Co(4, "DDD", 500e6, "3674"), Co(5, "EEE", 800e6, "7372"), Co(6, "FFF", 1.2e9, "1311"), Co(7, "GGG", 1.5e9, "6021"),
        Co(8, "HHH", 3e9, "3711"), Co(9, "III", 5e9, "5812"), Co(10, "JJJ", 9e9, "4911"),
        Co(11, "KKK", 50e9, "3674"), Co(12, "LLL", 80e9, "7372"),
        Co(13, "MMM", 0.0), Co(14, "NNN", 78.0), Co(15, "OOO", 500e6, float_end="2025-03-31"), Co(16, "PPP", 20e6),
        Co(17, "QQQ", None), Co(18, "RRR", 400e6, entity="other"), Co(19, "SSS", 400e6, form="20-F"),
        Co(20, "TTT", 400e6, exchange="OTC"), Co(21, "UUU", 400e6, no_submissions=True),
        Co(22, "VVV", 600e6, "3674", revenues=(150e6, 160e6)), Co(23, "WWW", 700e6, "3674", tickers=("WWW", "WWW.B")),
        Co(24, "XXX", 4e9, "2086", float_end="2025-12-31"), Co(25, "YYY", 700e6, "7372", cover_value=1_000_000.0),
        Co(26, "ZZZ", 900e6, "9998"),
    ]
