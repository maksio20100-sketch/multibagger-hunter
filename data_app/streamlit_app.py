"""Data-only viewer for the verified annual dataset (M2.4). A SEPARATE app: the production app (app.py) is not touched.

It only READS the files the pipeline publishes on the data branch. It never calls the SEC, needs no secrets, and writes nothing. Set the data source with
the environment variable (or Streamlit secret) DATA_SOURCE: a local folder holding a checkout of the data branch, or
https://raw.githubusercontent.com/<owner>/<repo>/<data branch>. DATA_LEDGER (m2, the default, or m3) says which ledger's verified publication is expected; a
branch whose verified record belongs to another ledger is refused rather than shown as verified.
"""

import os
import sys
from pathlib import Path

import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parent))
import loader  # noqa: E402

st.set_page_config(page_title="Verified annual data (engineering)", layout="wide")
st.title("Verified annual data (engineering universe)")
st.warning("Engineering dataset for the Nov-2026 universe: NOT survivorship-bias-free and NOT for backtesting. Rows marked RECONSTRUCTED are placed in time "
           "from a later observation by filing acceptance time; they are not verified point-in-time data. This is research data, not investment advice.")


def setting(name: str, default: str = "") -> str:
    value = os.environ.get(name, "")
    if not value:
        try:
            value = str(st.secrets.get(name, ""))
        except Exception:  # no secrets file: fine
            value = ""
    return value or default


def source() -> str:
    return setting("DATA_SOURCE")


src = source()
if not src:
    st.info("No data source configured. Set DATA_SOURCE (see the app's description).")
    st.stop()

try:
    data = loader.load(src, setting("DATA_LEDGER", "m2"))
except (loader.DataUnavailable, ValueError, KeyError) as exc:
    st.error(f"The verified dataset could not be read: {exc}")
    st.stop()

manifest, publication = data["manifest"], data["publication"]
cols = st.columns(4)
cols[0].metric("Companies", manifest.get("companies", "?"))
cols[1].metric("Annual rows", manifest.get("rows", "?"))
cols[2].metric("Companies with issues", manifest.get("companies_with_issues", "?"))
cols[3].metric("As of (UTC)", manifest.get("as_of_utc", "?"))
if not publication:
    st.error("NOT A VERIFIED PUBLICATION: no PUBLICATION.json is published with this dataset, so it did not pass the pipeline's verification gate. "
             "Treat it as a draft engineering extract.")
if publication:
    st.caption(f"Verified {data['ledger']} publication v{publication.get('verified_version')} (checkpoint {publication.get('checkpoint_version')}), "
               f"ledger fingerprint {str(publication.get('ledger_tree_sha256', ''))[:12]}")
code = manifest.get("code", {})
st.caption(f"Built from source commit {code.get('code_commit', '?')} (source modified: {code.get('source_dirty', '?')}). Basis: {manifest.get('basis', '?')}.")

issues = data["issues"]
if len(issues):
    st.subheader("Open data-quality issues")
    st.dataframe(issues, hide_index=True)
else:
    st.success("No open data-quality issues at this publication.")

quality = data["quality"]
st.subheader("Latest annual revenue per company")
st.dataframe(quality, hide_index=True)

annual = data["annual"]
ticker = st.selectbox("Company", sorted(annual["ticker"].unique()))
rows = annual[annual["ticker"] == ticker].sort_values("period_end", ascending=False)
st.subheader(f"Annual rows for {ticker}")
st.dataframe(rows, hide_index=True)
st.download_button("Download all annual rows (CSV)", annual.to_csv(index=False), file_name="annual.csv", mime="text/csv")
