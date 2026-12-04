"""A scripted fake SEC for the pipeline tests: filing lists and company facts that change over simulated days, facts that lag, corrections that
come without a new filing, and injected faults (403, 5xx, truncated JSON). Plus a test environment that runs the pipeline day after day."""

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import active_universe as AU  # noqa: E402
import ledger_journal as J  # noqa: E402
import pipeline_engine as PE  # noqa: E402
import pipeline_state as PS  # noqa: E402
import publish_target as PT  # noqa: E402
import sec_client  # noqa: E402

BASE = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)


class World:
    def __init__(self, ciks: List[int]):
        self.clock = BASE
        self.co: Dict[int, Dict[str, List[Dict[str, Any]]]] = {c: {"filings": [], "facts": []} for c in ciks}
        self.calls: List[str] = []
        self.faults: List[Dict[str, Any]] = []
        self.statements: Dict[str, bytes] = {}   # url -> document, for the income-statement pages (M2.4)
        for cik in ciks:
            self.add_filing(cik, f"K-{cik}-0", form="10-K", filed="2026-02-20", report="2025-12-31", accepted="2026-02-20T21:30:00.000Z",
                            facts=[(1000 + cik % 7, "2025-01-01", "2025-12-31")])

    def now(self) -> datetime:
        return self.clock

    def advance(self, **kw: float) -> None:
        self.clock += timedelta(**kw)

    def add_filing(self, cik: int, accn: str, form: str = "10-Q", filed: Optional[str] = None, report: str = "2026-09-30",
                   accepted: Optional[str] = None, xbrl: int = 1, facts: Optional[List[tuple]] = None, facts_delay_days: float = 0,
                   concept: str = "Revenues") -> None:
        filed = filed or self.clock.strftime("%Y-%m-%d")
        accepted = accepted if accepted is not None else self.clock.strftime("%Y-%m-%dT%H:%M:%S.000Z")
        self.co[cik]["filings"].append({"accn": accn, "form": form, "filed": filed, "report": report, "accepted": accepted, "xbrl": xbrl})
        for val, start, end in facts or []:
            self.co[cik]["facts"].append({"concept": concept, "val": val, "start": start, "end": end, "accn": accn, "form": form, "filed": filed,
                                          "visible_from": self.clock + timedelta(days=facts_delay_days)})

    def change_fact(self, cik: int, accn: str, new_val: float) -> None:
        for f in self.co[cik]["facts"]:
            if f["accn"] == accn:
                f["val"] = new_val

    def remove_filing(self, cik: int, accn: str) -> None:
        self.co[cik]["filings"] = [f for f in self.co[cik]["filings"] if f["accn"] != accn]

    def add_fact(self, cik: int, accn: str, concept: str, val: float, start: str = "2025-01-01", end: str = "2025-12-31", form: str = "10-K",
                 filed: str = "2026-02-20", taxonomy: str = "us-gaap", unit: str = "USD") -> None:
        self.co[cik]["facts"].append({"concept": concept, "val": val, "start": start, "end": end, "accn": accn, "form": form, "filed": filed,
                                      "visible_from": self.clock, "taxonomy": taxonomy, "unit": unit})

    def remove_fact(self, cik: int, accn: str, concept: str) -> None:
        """the SEC withdraws a fact from the company facts"""
        self.co[cik]["facts"] = [f for f in self.co[cik]["facts"] if not (f["accn"] == accn and f["concept"] == concept)]

    def serve_statement(self, cik: int, accn: str, page: bytes, short_name: str = "CONSOLIDATED STATEMENTS OF OPERATIONS", page_name: str = "R4.htm") -> None:
        base = f"https://www.sec.gov/Archives/edgar/data/{cik}/{accn.replace('-', '')}"
        summary = (f"<FilingSummary><MyReports><Report><ShortName>{short_name}</ShortName><MenuCategory>Statements</MenuCategory>"
                   f"<HtmlFileName>{page_name}</HtmlFileName></Report></MyReports></FilingSummary>").encode()
        self.statements[base + "/FilingSummary.xml"] = summary
        self.statements[base + "/" + page_name] = page

    def fail(self, fragment: str, exc: Optional[Exception] = None, times: int = 1, truncate: bool = False) -> None:
        self.faults.append({"fragment": fragment, "exc": exc, "times": times, "truncate": truncate})

    def block_on_call(self, n: int) -> None:
        self.faults.append({"call_number": n, "exc": sec_client.SecBlocked("HTTP 403"), "times": 1})

    # ---- the served documents ---------------------------------------------------------------------------------------------------------
    def _submissions(self, cik: int) -> Dict[str, Any]:
        cols = {k: [] for k in ("form", "filingDate", "reportDate", "acceptanceDateTime", "accessionNumber", "primaryDocument", "isXBRL")}
        for f in sorted(self.co[cik]["filings"], key=lambda f: f["accepted"], reverse=True):
            for key, value in zip(cols, (f["form"], f["filed"], f["report"], f["accepted"], f["accn"], "d.htm", f["xbrl"])):
                cols[key].append(value)
        cols["form"].append("8-K"); cols["filingDate"].append(self.clock.strftime("%Y-%m-%d")); cols["reportDate"].append("")
        cols["acceptanceDateTime"].append(self.clock.strftime("%Y-%m-%dT00:00:01.000Z")); cols["accessionNumber"].append(f"8K-{cik}-{self.clock:%Y%m%d}")
        cols["primaryDocument"].append("e.htm"); cols["isXBRL"].append(0)  # an out-of-scope filing that changes the list every day
        return {"cik": str(cik), "filings": {"recent": cols, "files": []}}

    def _facts(self, cik: int) -> Dict[str, Any]:
        out: Dict[str, Dict[str, Any]] = {"us-gaap": {}, "dei": {}}
        for f in self.co[cik]["facts"]:
            if f["visible_from"] <= self.clock:
                node = out.setdefault(f.get("taxonomy", "us-gaap"), {}).setdefault(f["concept"], {"units": {}})
                node["units"].setdefault(f.get("unit", "USD"), []).append(
                    {"start": f["start"], "end": f["end"], "val": f["val"], "accn": f["accn"], "form": f["form"], "filed": f["filed"], "fy": 2026, "fp": "FY"})
        return {"cik": cik, "facts": {tax: dict(sorted(concepts.items())) for tax, concepts in out.items()}}

    def fetch(self, url: str):
        self.calls.append(url)
        for fault in self.faults:
            hit = (fault.get("call_number") == len(self.calls)) or (fault.get("fragment") and fault["fragment"] in url)
            if hit and fault["times"] > 0:
                fault["times"] -= 1
                if fault.get("truncate"):
                    return b'{"cik": 1, "filings": {"rec', 200, {}
                raise fault["exc"] or sec_client.SecError("HTTP 503")
        if url.startswith("https://www.sec.gov/Archives/edgar/data/"):
            if url not in self.statements:
                raise sec_client.SecNotFound("404")
            return self.statements[url], 200, {"Date": self.clock.strftime("%a, %d %b %Y %H:%M:%S GMT")}
        for cik in self.co:
            if url == sec_client.SUBMISSIONS_URL.format(cik=f"{cik:010d}"):
                return json.dumps(self._submissions(cik), sort_keys=True).encode(), 200, {"Date": self.clock.strftime("%a, %d %b %Y %H:%M:%S GMT")}
            if url == sec_client.COMPANYFACTS_URL.format(cik=f"{cik:010d}"):
                return json.dumps(self._facts(cik), sort_keys=True).encode(), 200, {"Date": self.clock.strftime("%a, %d %b %Y %H:%M:%S GMT")}
        raise AssertionError(f"unexpected URL {url}")


class Env:
    def __init__(self, tmp_path: Path, n: int = 3, **config: Any):
        self.tmp = Path(tmp_path)
        self.ciks = [1000001 + i for i in range(n)]
        self.world = World(self.ciks)
        members = [AU.Member(c, f"T{i}", f"Company {i}", "small", "G3") for i, c in enumerate(self.ciks)]
        self.universe = AU.ActiveUniverse("u1", "r1", members, {"universe_csv_sha256": "x"}, "cfg")
        self.ledger_dir, self.evidence_dir, self.state_dir = self.tmp / "ledger", self.tmp / "evidence", self.tmp / "state"
        self.target = PT.LocalDirTarget(self.tmp / "target")
        self.config = PS.PipelineConfig(min_interval=0, checkpoint_every=2, **config)
        self.policy = PS.QuarantinePolicy.none()
        self.runs = 0

    def ctx(self, **over: Any) -> PE.RunContext:
        self.runs += 1
        args = dict(universe=self.universe, ledger_dir=self.ledger_dir, evidence_dir=self.evidence_dir, state_dir=self.state_dir, config=self.config,
                    fetch=self.world.fetch, now=self.world.now, run_id=f"run{self.runs}", target=self.target, policy=self.policy)
        args.update(over)
        return PE.RunContext(**args)

    def run(self, **over: Any) -> PE.RunResult:
        return PE.run_pipeline(self.ctx(**over))

    def next_day(self, days: float = 1) -> None:
        self.world.advance(days=days)

    def ledger_files(self, with_journal: bool = False) -> Dict[str, bytes]:
        out = {}
        for p in sorted(self.ledger_dir.rglob("*")):
            rel = p.relative_to(self.ledger_dir)
            if p.is_file() and p.name not in J.NOT_TRACKED and (with_journal or rel.parts[0] != J.JOURNAL_DIR) and not p.name.endswith(".lock"):
                out[str(rel)] = p.read_bytes()
        return out

    def state(self) -> PS.StateStore:
        return PS.StateStore(self.state_dir)
