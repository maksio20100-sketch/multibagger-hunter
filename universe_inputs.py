"""Collecting the SEC data for the universe builder: resumable, evidence-preserving, honest about failures.

KEY IDEAS
---------
* EVERY download is stored (compressed, named by its SHA-256) and recorded in an append-only MANIFEST (inputs.csv).
  Rejected candidates' evidence is kept too, because a fingerprint alone cannot reproduce a decision.
* Each request ends in exactly one of four outcomes:
      OK         complete, valid content: stored as evidence
      NOT_FOUND  the SEC answered 404: a real, definitive answer (e.g. "no such filing")
      FAILED     network trouble, a server error, or content that is incomplete/invalid: NOT evidence, will be retried
      BLOCKED    the SEC answered 403: the run STOPS (never hammer a server that has refused us)
* Safe RESUMPTION: URLs already stored (OK) or definitively absent (NOT_FOUND) are never requested again. FAILED ones are retried.
* OFFLINE mode never touches the network. It reads only stored evidence, which is how a universe version is reproduced
  from FROZEN INPUTS even if the live SEC data has changed since.
"""

from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable, List, Optional

import ledger  # noqa: F401  (universe_build reaches the evidence store through this module)
import sec_fetch
from sec_fetch import (BLOCKED, FAILED, MISSING, NOT_FOUND, OK, CollectionBlocked, FetchFn, Fetched,  # noqa: F401  (re-exported)
                       valid_html, valid_json)

MANIFEST_COLUMNS = sec_fetch.BASE_COLUMNS + ["config_sha256"]

TICKERS_EXCHANGE_URL = "https://www.sec.gov/files/company_tickers_exchange.json"
FRAME_URL = "https://data.sec.gov/api/xbrl/frames/dei/EntityPublicFloat/USD/{period}.json"
FILING_INDEX_URL = "https://www.sec.gov/Archives/edgar/data/{cik}/{accn_nodash}/index.json"
FILING_DOC_URL = "https://www.sec.gov/Archives/edgar/data/{cik}/{accn_nodash}/{name}"


class Manifest(sec_fetch.Manifest):
    """The M1 manifest (inputs.csv): the shared manifest with the configuration hash as its context column."""

    def __init__(self, path: Path):
        super().__init__(path, MANIFEST_COLUMNS, "config_sha256")

    def config_hashes(self) -> set:
        """Which configuration(s) the stored inputs were collected under. More than one means the inputs are not usable."""
        return self.context_values()


class Collector(sec_fetch.Collector):
    """The M1 collector: the shared collector bound to a configuration hash. Behaviour and file format are unchanged."""

    def __init__(self, manifest: Manifest, evidence_dir: Path, config_sha: str, fetch: Optional[FetchFn] = None,
                 offline: bool = False, now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        super().__init__(manifest, evidence_dir, config_sha, fetch=fetch, offline=offline, now=now)

    @property
    def config_sha(self) -> str:
        return self.context


verify_manifest = sec_fetch.verify_manifest


# ---------------------------------------------------------------------------------------------------------------
# Which calendar-quarter "frames" to read for the public float
# ---------------------------------------------------------------------------------------------------------------
def frame_periods(as_of: date, lookback_quarters: int) -> List[str]:
    """Calendar-quarter instant frames, oldest first, ending with the last quarter completed before `as_of`."""
    year, quarter = as_of.year, (as_of.month - 1) // 3 + 1
    quarter -= 1  # the most recent COMPLETED quarter
    if quarter == 0:
        year, quarter = year - 1, 4
    periods = []
    for _ in range(lookback_quarters):
        periods.append(f"CY{year}Q{quarter}I")
        quarter -= 1
        if quarter == 0:
            year, quarter = year - 1, 4
    return list(reversed(periods))
