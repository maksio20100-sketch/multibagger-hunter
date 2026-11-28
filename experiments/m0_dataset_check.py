"""M0 experiment: can a Streamlit app reliably load a small processed dataset from the repository?

This is a SEPARATE test page. The real app (app.py) is not touched. To try it on Streamlit
Community Cloud, create a second app from the same repository with this file as the main file.

What it checks every time the page runs:
  1. the dataset file and its manifest are found, wherever the app was started from;
  2. the file's SHA-256 fingerprint matches the manifest (not edited, corrupted or half-uploaded);
  3. the file loads quickly, and later page views reuse a cached copy instead of re-reading the disk.
"""

import platform
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import streamlit as st

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))  # so `import dataset_loader` works wherever the app is launched from

import dataset_loader  # noqa: E402

DATASET = ROOT / "data" / "processed" / "annual_m0.csv"

st.set_page_config(page_title="M0 dataset check", page_icon="🧪", layout="wide")


@st.cache_resource
def counters() -> dict:
    """A tiny object that lives as long as the server process: counts real disk reads."""
    return {"disk_loads": 0}


@st.cache_data(ttl=3600, show_spinner="Reading dataset from disk...")
def load(path_text: str, csv_mtime_ns: int, csv_size: int, manifest_mtime_ns: int, manifest_size: int):
    """Cached load. The modified-time and size of BOTH the CSV and its manifest are part of the
    cache key, so replacing either one (for example after a data-only commit is deployed) forces
    a fresh, verified read. (Keying on the CSV alone would keep showing an old manifest.)"""
    counters()["disk_loads"] += 1
    return dataset_loader.load_verified_dataset(Path(path_text))


st.title("M0 experiment: dataset load check")
st.caption("Not the real app. This page only proves that a small processed dataset can be loaded from the "
           "repository, verified, and cached.")

st.session_state["views"] = st.session_state.get("views", 0) + 1

started = time.perf_counter()
try:
    stat = DATASET.stat()
    mstat = dataset_loader.manifest_path_for(DATASET).stat()
    loaded = load(str(DATASET), stat.st_mtime_ns, stat.st_size, mstat.st_mtime_ns, mstat.st_size)
except FileNotFoundError:
    st.error("Dataset file or manifest not found in the repository checkout.")
    st.stop()
except dataset_loader.DatasetError as exc:
    st.error(f"Dataset check FAILED: {exc}")
    st.stop()
elapsed_ms = (time.perf_counter() - started) * 1000

st.success("Dataset loaded and verified against its manifest.")

generated = datetime.strptime(loaded.manifest["generated_utc"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
age_days = (datetime.now(timezone.utc) - generated).days

c1, c2, c3, c4 = st.columns(4)
c1.metric("Rows", len(loaded.frame))
c2.metric("Companies", loaded.frame["ticker"].nunique())
c3.metric("File size", f"{loaded.size_bytes / 1024:.1f} KB")
c4.metric("This page run took", f"{elapsed_ms:.0f} ms")

st.markdown("#### Integrity")
recomputed = dataset_loader.sha256_file(DATASET)
st.write(f"Fingerprint (SHA-256, first 16 characters): `{recomputed[:16]}`")
st.write(f"Recomputed fingerprint equals the manifest: **{recomputed == loaded.manifest['csv_sha256']}**")
st.write(f"Built {generated:%Y-%m-%d %H:%M} UTC ({age_days} days ago) from code commit "
         f"`{loaded.manifest['code_commit']}` (uncommitted SOURCE-CODE edits at build time: "
         f"{'unknown' if loaded.manifest['code_dirty'] is None else loaded.manifest['code_dirty']}).")
st.write(f"Dataset mode: {loaded.manifest['mode']}")

st.markdown("#### Reliability facts")
st.write(f"- Real disk reads since this server process started: **{counters()['disk_loads']}**")
st.write(f"- Page runs in this browser session: **{st.session_state['views']}** "
         f"(a full reload starts a NEW session, so this restarts at 1; if the disk-read count above stays "
         f"put after reloads or after other visitors arrive, the cache is shared between visitors)")
st.write(f"- Started from the repository root folder: **{Path.cwd().resolve() == ROOT}** "
         f"(the page works either way: paths are built from the file's own location)")
st.write(f"- Python {platform.python_version()} · Streamlit {st.__version__} · {platform.system()}")

st.markdown("#### Data preview")
st.dataframe(loaded.frame.groupby("ticker").agg(rows=("fiscal_year", "size"),
                                                first_year=("fiscal_year", "min"),
                                                last_year=("fiscal_year", "max")), width="stretch")
st.dataframe(loaded.frame[["ticker", "fiscal_year", "period_end", "revenue", "operating_income", "free_cash_flow"]]
             .sort_values(["ticker", "period_end"], ascending=[True, False]).head(15),
             hide_index=True, width="stretch")
