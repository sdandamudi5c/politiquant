"""
PolitiQuant · Video Kit
One click → this week's YouTube kit: script, Shorts, titles, description and
chart images (16:9 + 9:16), zipped for download. See video_kit.py.
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from datetime import date

import streamlit as st

import video_kit as vk
from sidebar_jobs import render as _render_sidebar

st.set_page_config(page_title="PolitiQuant · Video Kit", page_icon="🎬", layout="wide")
_render_sidebar()

st.title("🎬 Video Kit")
st.caption("Builds this week's YouTube script, Shorts, titles, description and charts from "
           "PolitiQuant data. Review every number against the source filings before you publish.")

with st.form("kit"):
    c1, c2, c3 = st.columns([1, 1, 2])
    as_of = c1.date_input("Week ending", value=date.today(), max_value=date.today())
    days = c2.number_input("Days covered", min_value=3, max_value=31, value=7, step=1)
    channel = c3.text_input("Channel name (optional, used in the outro)", value="")
    include_earnings = st.checkbox("Look up upcoming earnings dates for the top stocks (yfinance, ~10s)",
                                   value=True)
    go = st.form_submit_button("Generate Video Kit", type="primary")

if go:
    status = st.status("Building kit…", expanded=True)
    try:
        data = vk.collect_week_data(as_of=as_of, days=int(days), include_earnings=include_earnings,
                                    progress=lambda m: status.write(f"Fetching {m}…"))
        kit = vk.build_kit(data, channel_name=channel.strip(),
                           progress=lambda m: status.write(f"Drawing {m}…"))
        st.session_state["video_kit"] = {"data": data, "kit": kit}
        status.update(label="Kit ready", state="complete", expanded=False)
    except Exception as e:
        status.update(label="Kit failed", state="error")
        st.exception(e)

state = st.session_state.get("video_kit")
if not state:
    st.info("Tip: run a Congress scan on the Home page first so this week's disclosures are cached.")
    st.stop()

data, kit = state["data"], state["kit"]
c = data["congress"]

if data.get("errors"):
    with st.expander(f"⚠️ {len(data['errors'])} data source(s) had problems; the kit skips them", expanded=False):
        for k, v in data["errors"].items():
            st.write(f"**{k}:** {v}")

if c["filings"] == 0:
    st.warning("No congressional disclosures fall in this window. Run a scan on the Home page, "
               "or widen the date range.")

m1, m2, m3, m4 = st.columns(4)
m1.metric("Disclosures", c["filings"])
m2.metric("Purchases / sales", f"{c['buy_trades']} / {c['sell_trades']}")
m3.metric("Politicians", c["unique_politicians"])
m4.metric("Median filing delay", f"{c['median_disclosure_lag_days']} days"
          if c["median_disclosure_lag_days"] is not None else "n/a")

with open(kit["zip"], "rb") as f:
    st.download_button("⬇️ Download kit (.zip)", f.read(), file_name=os.path.basename(kit["zip"]),
                       mime="application/zip", type="primary")
st.caption(f"Saved to `{kit['dir']}`")

t_script, t_shorts, t_titles, t_charts, t_data = st.tabs(
    ["📝 Script", "📱 Shorts", "🏷️ Titles & description", "📊 Charts", "🔢 Data"])

with t_script:
    st.markdown(kit["texts"]["script.md"])
with t_shorts:
    st.markdown(kit["texts"]["shorts.md"])
with t_titles:
    st.markdown(kit["texts"]["titles.md"])
with t_charts:
    fmt = st.radio("Format", ["16x9", "9x16"], horizontal=True,
                   format_func=lambda x: "Long video 16:9" if x == "16x9" else "Shorts 9:16")
    paths = kit["charts"].get(fmt, [])
    if not paths:
        st.info("No charts. The data sources for them were empty.")
    cols = st.columns(2 if fmt == "16x9" else 3)
    for i, p in enumerate(paths):
        cols[i % len(cols)].image(p, use_container_width=True)
with t_data:
    if c["top_buys"]:
        st.dataframe([{k: r[k] for k in ("ticker", "asset_name", "politician_count", "parties",
                                         "bipartisan", "trade_count", "amount_low", "amount_high")}
                      for r in c["top_buys"]], use_container_width=True, hide_index=True)
    st.json(data, expanded=False)
