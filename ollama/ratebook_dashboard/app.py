"""Entry point: streamlit run ratebook_dashboard/app.py"""
from __future__ import annotations

import streamlit as st

from ratebook_dashboard.config import DEFAULT_RATEBOOK_DIR, DATABASE_PATH
from ratebook_dashboard.db import connect, global_search, initialize
from ratebook_dashboard.parser import scan_folder

st.set_page_config(page_title="Ratebook Intelligence", page_icon="◈", layout="wide")
st.markdown("""<style>
.block-container{padding-top:1.5rem;max-width:1500px}
[data-testid=stMetric]{border:1px solid rgba(120,140,130,.22);padding:14px 16px;border-radius:10px;background:rgba(120,140,130,.04)}
.stCaption{opacity:.78}
</style>""", unsafe_allow_html=True)
initialize()

if "ratebook_folder" not in st.session_state:
    st.session_state.ratebook_folder = str(DEFAULT_RATEBOOK_DIR)

with st.sidebar:
    st.title("Ratebook Intelligence")
    st.caption("Offline XML analytics · local SQLite")
    st.text_input("Ratebook XML folder", key="ratebook_folder", help="All XML files below this folder are scanned recursively.")
    if st.button("↻ Re-scan folder", type="primary", use_container_width=True):
        progress = st.progress(0.0)
        message = st.empty()
        try:
            with st.spinner("Scanning changed XML files…"):
                with connect() as conn:
                    def update(done, total, file_name):
                        progress.progress(done / max(total, 1))
                        message.caption(f"{done:,}/{total:,} · {file_name}")
                    result = scan_folder(conn, st.session_state.ratebook_folder, update)
            st.cache_data.clear()
            st.success(f"Scan complete · {result['added']} added · {result['updated']} updated · {result['unchanged']} unchanged · {result['errors'].__len__()} errors")
            if result["errors"]:
                with st.expander("File errors"):
                    st.code("\n".join(result["errors"][:30]))
        except Exception as exc:
            st.error(f"Could not scan folder: {exc}")
    st.divider()
    st.caption(f"Database: {DATABASE_PATH}")
    query = st.text_input("Global search", placeholder="Table, routine, factor…")
    if query.strip():
        with connect() as conn:
            matches = global_search(conn, query, 24)
        st.caption(f"{len(matches)} results")
        for item in matches:
            st.write(f"**{item['type']}** · {item['label']}")

pages = st.navigation([
    st.Page("pages/overview.py", title="Overview", icon="◈", default=True),
    st.Page("pages/rate_tables.py", title="Rate Tables", icon="▦"),
    st.Page("pages/routines.py", title="Routines", icon="↗"),
    st.Page("pages/factors.py", title="Factors", icon="ƒ"),
    st.Page("pages/dependency_map.py", title="Dependency Map", icon="⌘"),
    st.Page("pages/compare.py", title="Compare", icon="⇄"),
    st.Page("pages/data_quality.py", title="Data Quality", icon="✓"),
])
pages.run()
