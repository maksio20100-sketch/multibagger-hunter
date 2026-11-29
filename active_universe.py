"""Load the ACTIVE engineering universe by CIK, refusing anything that does not match its recorded fingerprints (M2.1).

`data/universe/active_universe.json` names the active revision (r1) and the SHA-256 of its files. This module reads the universe file
only after those fingerprints check out, so a pipeline can never run against an edited or half-written universe.

The universe is keyed by CIK (the SEC's company number), never by ticker: tickers change and one company can have several.

HONEST LABEL, carried into every dataset built from this universe:
the November 2026 engineering universe was selected on 2026-11-28 using the listing status and filings known THEN. It is not
historical index membership, it is not free of survivorship bias, and it must not be used for backtesting.
"""

import csv
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List

ROOT = Path(__file__).resolve().parent
ACTIVE_FILE = ROOT / "data" / "universe" / "active_universe.json"

UNIVERSE_BASIS = ("selected 2026-11-28 from the listing status and filings known on that date; NOT historical membership; "
                  "NOT survivorship-bias-free; NOT for backtesting")


class UniverseError(Exception):
    """The active universe is missing, inconsistent or does not match its recorded fingerprints."""


@dataclass(frozen=True)
class Member:
    cik: int
    tickers: str
    name: str
    bucket: str
    industry_group: str

    @property
    def cik10(self) -> str:
        return f"{self.cik:010d}"

    @property
    def primary_ticker(self) -> str:
        return self.tickers.split(";")[0]


@dataclass(frozen=True)
class ActiveUniverse:
    universe_id: str
    revision: str
    members: List[Member]
    fingerprints: Dict[str, str]
    config_sha256: str
    basis: str = UNIVERSE_BASIS

    @property
    def ciks(self) -> List[int]:
        return sorted(m.cik for m in self.members)

    def by_cik(self) -> Dict[int, Member]:
        return {m.cik: m for m in self.members}

    @property
    def fingerprint(self) -> str:
        """One fingerprint for exactly this membership (CIKs plus the file fingerprints it was verified against)."""
        text = "\n".join([self.universe_id, self.revision, self.fingerprints["universe_csv_sha256"]] + [str(c) for c in self.ciks])
        return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_active_universe(root: Path = ROOT) -> ActiveUniverse:
    pointer_path = Path(root) / "data" / "universe" / "active_universe.json"
    if not pointer_path.exists():
        raise UniverseError(f"{pointer_path} is missing")
    pointer = json.loads(pointer_path.read_text(encoding="utf-8"))
    active = pointer["active"]
    revision_dir = Path(root) / Path(pointer["active_universe_file"]).parent
    expected = {"universe_csv_sha256": "universe.csv", "draw_decisions_csv_sha256": "draw_decisions.csv",
                "run_record_json_sha256": "run_record.json", "inputs_csv_sha256": "inputs.csv"}
    for key, filename in expected.items():
        path = revision_dir / filename
        if not path.exists():
            raise UniverseError(f"{path} is missing")
        if _sha256(path) != active[key]:
            raise UniverseError(f"{filename} does not match the fingerprint recorded in active_universe.json (edited or replaced?)")
    record = json.loads((revision_dir / "run_record.json").read_text(encoding="utf-8"))
    if record.get("config_sha256") != active["config_sha256"] or not record.get("complete"):
        raise UniverseError("run_record.json does not describe a complete draw under the recorded configuration")

    with open(revision_dir / "universe.csv", newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    members, seen = [], set()
    for row in rows:
        cik = int(row["cik"])
        if cik in seen:
            raise UniverseError(f"duplicate CIK {cik} in the universe file")
        seen.add(cik)
        members.append(Member(cik, row["tickers"], row["name"], row["bucket"], row["industry_group"]))
    counts: Dict[str, int] = {}
    for m in members:
        counts[m.bucket] = counts.get(m.bucket, 0) + 1
    if counts != active["selected_by_bucket"]:
        raise UniverseError(f"bucket counts {counts} differ from the recorded {active['selected_by_bucket']}")
    return ActiveUniverse(pointer["universe_id"], pointer["active_revision"], members,
                          {k: active[k] for k in expected}, active["config_sha256"])
