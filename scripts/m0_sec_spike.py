"""M0 experiment: can GitHub Actions fetch SEC data while following the SEC's fair-access rules?

A "spike" is a tiny throw-away test that answers one question before we build on the answer.
This one makes 6 polite requests to the SEC using exactly the same code the real pipeline will
use (sec_client.py: identifying User-Agent, spaced-out requests, careful retries) and reports
whether each one succeeded.

Run locally:   python scripts/m0_sec_spike.py
In GitHub:     the "M0 SEC access spike" workflow (see docs/M0_EXPERIMENTS.md)

PRIVACY: logs of a public repository are public. This script prints only URLs, status codes,
sizes and timings. It never prints the User-Agent (which contains a contact email).
"""

import os
import platform
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import sec_client  # noqa: E402

FetchFn = Callable[[str], Tuple[bytes, int, Dict[str, str]]]
FIXTURE_TICKERS = ["AAPL", "MSFT", "NVDA", "GOOGL"]
SEC_HARD_LIMIT_PER_SECOND = 10  # the SEC's published maximum


@dataclass
class Probe:
    label: str
    url: str
    ok: bool
    status: str  # "200" or a short failure description
    bytes_received: int
    seconds: float


def run_probes(fetch: FetchFn) -> List[Probe]:
    """Make the 6 requests, one after another, recording what happened to each."""
    probes: List[Probe] = []

    def probe(label: str, url: str) -> Optional[bytes]:
        started = time.perf_counter()
        try:
            content, status, _ = fetch(url)
            probes.append(Probe(label, url, True, str(status), len(content), time.perf_counter() - started))
            return content
        except sec_client.SecError as exc:
            probes.append(Probe(label, url, False, str(exc)[:160], 0, time.perf_counter() - started))
        except Exception as exc:  # anything unexpected is a failed probe, not a crash
            probes.append(Probe(label, url, False, f"{type(exc).__name__}", 0, time.perf_counter() - started))
        return None

    import json

    tickers = probe("ticker list (www.sec.gov)", sec_client.TICKERS_URL)
    ciks: Dict[str, int] = {}
    if tickers:
        for entry in json.loads(tickers).values():
            ciks[str(entry["ticker"]).upper()] = int(entry["cik_str"])

    for ticker in FIXTURE_TICKERS:
        if ticker in ciks:
            probe(f"filing list {ticker} (data.sec.gov)", sec_client.SUBMISSIONS_URL.format(cik=f"{ciks[ticker]:010d}"))
    if "VRT" in ciks:
        probe("company facts VRT (data.sec.gov, ~2 MB)", sec_client.COMPANYFACTS_URL.format(cik=f"{ciks['VRT']:010d}"))
    return probes


def render_report(probes: List[Probe], total_seconds: float) -> str:
    """A Markdown report with no secrets in it."""
    n_ok = sum(p.ok for p in probes)
    rate = len(probes) / total_seconds if total_seconds else 0.0
    verdict = ("PASS: every request succeeded" if n_ok == len(probes) and probes
               else "FAIL: at least one request was refused or failed")
    event = os.environ.get("GITHUB_EVENT_NAME", "local run")
    lines = [
        "## M0 SEC access spike",
        "",
        f"**Result: {verdict}** ({n_ok}/{len(probes)} requests succeeded)",
        "",
        "| Request | Result | Bytes | Seconds |",
        "|---|---|---|---|",
    ]
    lines += [f"| {p.label} | {'OK ' + p.status if p.ok else 'FAILED: ' + p.status} | {p.bytes_received:,} | {p.seconds:.2f} |"
              for p in probes]
    lines += [
        "",
        f"- Average request rate: {rate:.1f} per second (SEC limit: {SEC_HARD_LIMIT_PER_SECOND}); "
        f"within the limit: **{rate <= SEC_HARD_LIMIT_PER_SECOND}**",
        f"- Trigger: {event} · run time (UTC): {datetime.now(timezone.utc):%Y-%m-%d %H:%M:%S}",
        f"- Environment: Python {platform.python_version()} on {platform.system()}",
        "- Identifying User-Agent was sent: yes (value deliberately not shown)",
    ]
    if n_ok != len(probes):
        lines += ["", "If the failure says HTTP 403, the SEC rejected this network address or the contact details. "
                      "Do not retry in a loop. See docs/M0_EXPERIMENTS.md, section 'If the SEC refuses'."]
    return "\n".join(lines) + "\n"


def main() -> int:
    try:
        sec_client.get_user_agent()  # fail early, with a clear message, if the secret is missing
    except sec_client.MissingUserAgentError:
        print("SEC_USER_AGENT is not set. In GitHub: Settings -> Secrets and variables -> Actions -> "
              "New repository secret named SEC_USER_AGENT. Locally: see README.")
        return 2

    started = time.perf_counter()
    probes = run_probes(sec_client.fetch_bytes)
    report = render_report(probes, time.perf_counter() - started)
    print(report)
    summary_file = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_file:
        with open(summary_file, "a", encoding="utf-8") as handle:
            handle.write(report)
    return 0 if probes and all(p.ok for p in probes) else 1


if __name__ == "__main__":
    sys.exit(main())
