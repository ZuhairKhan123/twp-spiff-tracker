"""TWP Spiff Tracker - Streamlit app.

Upload the carrier's Spiff Dashboard report, read the dashboard, download the
workbook. All the analysis lives in spiff_core.py; this file is only the UI.

Run with:  streamlit run app.py
"""

from __future__ import annotations

import io
from datetime import date

import pandas as pd
import streamlit as st

import spiff_core as core
from spiff_excel import build_workbook

st.set_page_config(
    page_title="TWP Spiff Tracker",
    page_icon="chart_with_upwards_trend",
    layout="wide",
)

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


# --------------------------------------------------------------------------
# data loading / audit, cached on the uploaded bytes + settings
# --------------------------------------------------------------------------
@st.cache_data(show_spinner=False)
def load_report(file_bytes: bytes, filename: str) -> pd.DataFrame:
    """Read the carrier report. pandas picks the engine from the file's bytes."""
    return pd.read_excel(io.BytesIO(file_bytes))


@st.cache_data(show_spinner=False)
def run_audit(
    file_bytes: bytes,
    filename: str,
    as_of: date,
    grace_days: int,
    first_spiff_grace_days: int,
    rebate_grace_days: int,
    exclude_twp: bool,
) -> dict:
    """Everything derived from one report + one set of settings."""
    cfg = core.AuditConfig(
        as_of_date=pd.Timestamp(as_of),
        grace_days=grace_days,
        first_spiff_grace_days=first_spiff_grace_days,
        rebate_grace_days=rebate_grace_days,
        exclude_twp=exclude_twp,
    )
    df = load_report(file_bytes, filename)
    spiff_df = core.build_audit(df, cfg)
    flagged = core.flag_activations(spiff_df, cfg)
    return {
        "cfg": cfg,
        "raw": df,
        "spiff_df": spiff_df,
        "flagged": flagged,
        "detail": core.spiff_not_received(flagged, cfg),
        "month_label": core.spiff_month_label(spiff_df),
        "users": core.user_options(spiff_df),
        "due_schedule": core.due_schedule(spiff_df, cfg),
        "breakdown": core.sku_breakdown(spiff_df, cfg),
        "money": core.money_totals(df),
        "summaries": core.summaries(flagged),
    }


def money(value: float) -> str:
    return f"${value:,.2f}"


# --------------------------------------------------------------------------
# sidebar
# --------------------------------------------------------------------------
st.sidebar.title("Spiff Tracker")
upload = st.sidebar.file_uploader(
    "Carrier report",
    type=["xls", "xlsx", "xlsm"],
    help="The SpiffDashboardReport file exported from the incentive dashboard.",
)

st.sidebar.subheader("Audit settings")
as_of = st.sidebar.date_input(
    "As of date",
    value=date.today(),
    help="A spiff is late once its own due date is on or before this date.",
)
grace_days = st.sidebar.number_input(
    "Grace days (2nd - 6th spiff)", min_value=0, max_value=31, value=2,
    help="Days after the monthly anniversary before a spiff counts as late.",
)
first_grace = st.sidebar.number_input(
    "Grace days (1st spiff)", min_value=0, max_value=31, value=0,
    help="0 means the 1st spiff is due with the activation itself.",
)
rebate_grace = st.sidebar.number_input(
    "Grace days (rebate)", min_value=0, max_value=31, value=0,
)
exclude_twp = st.sidebar.checkbox(
    "Exclude TWP line items from the audit", value=True,
    help="TWP rows are tracked separately and are not spiff-bearing.",
)

# --------------------------------------------------------------------------
# empty state
# --------------------------------------------------------------------------
if upload is None:
    st.title("TWP Spiff Tracker")
    st.caption(
        "Upload a Spiff Dashboard report to see what the carrier still owes you."
    )
    st.info("Choose a report in the sidebar to begin.", icon="⬅️")
    with st.expander("What this checks", expanded=True):
        st.markdown(
            """
Each spiff has its own due date measured from the **activation date**, not the
calendar month:

| Spiff | Due |
|---|---|
| 1st | activation date |
| 2nd | activation + 1 month + grace |
| 3rd | activation + 2 months + grace |
| 4th / 5th / 6th | activation + 3 / 4 / 5 months + grace |

Three classification rules change what a row is expected to pay:

- **No rebate expected** on byop activations or on `Product Not Available`.
- **Upgrade devices** — a Samsung or Motorola SKU, branded, with a rebate that
  posted and no 1st Month Spiff — earn no monthly spiff and are never
  spiff-flagged. A branded Samsung/Motorola row with **no** rebate is not an
  upgrade: it is flagged for the missing rebate and still checked for its spiff.
- **Schedule overrides** — `Samsung Galaxy Tab A11+` pays only the 1st and 4th
  Month Spiff. Such SKUs are never treated as upgrade devices.
"""
        )
    st.stop()

# --------------------------------------------------------------------------
# load + validate
# --------------------------------------------------------------------------
file_bytes = upload.getvalue()
try:
    raw = load_report(file_bytes, upload.name)
except Exception as exc:  # noqa: BLE001 - surfaced to the user verbatim
    st.error(f"Could not read **{upload.name}**: {exc}")
    st.caption(
        "An .xls file needs the `xlrd` package; .xlsx and .xlsm need `openpyxl`. "
        "Both are in requirements.txt."
    )
    st.stop()

gaps = core.missing_columns(raw)
if gaps:
    st.error(
        f"**{upload.name}** is missing {len(gaps)} column(s) the audit needs: "
        + ", ".join(f"`{c}`" for c in gaps)
    )
    st.caption(
        "This usually means a different report was uploaded, or the export "
        "format changed. The columns found were:"
    )
    st.code(", ".join(map(str, raw.columns)), language=None)
    st.stop()

results = run_audit(
    file_bytes,
    upload.name,
    as_of,
    int(grace_days),
    int(first_grace),
    int(rebate_grace),
    bool(exclude_twp),
)
cfg = results["cfg"]
spiff_df = results["spiff_df"]
flagged = results["flagged"]

user = st.sidebar.selectbox("User", results["users"], index=0)

# --------------------------------------------------------------------------
# header + KPIs
# --------------------------------------------------------------------------
st.title(f"Spiff Dashboard — {results['month_label']}")
st.caption(
    f"Showing {'all users' if user == core.ALL_USERS else user}"
    f" · as of {pd.Timestamp(as_of):%b %d, %Y}"
    f" · source: {upload.name}"
)

figures = core.kpis(spiff_df, user)
cols = st.columns(5)
cols[0].metric("Rebate received", money(figures["Rebate received"]))
cols[1].metric("Total spiff received", money(figures["Total spiff received"]))
cols[2].metric("Spiff pending approvals", f"{figures['Spiff pending approvals']:,}")
cols[3].metric("Total activations", f"{figures['Total activations']:,}")
cols[4].metric(
    "Actual activations", f"{figures['Actual activations (excl. TWP)']:,}",
    help="Excludes TWP line items.",
)

user_flagged = core.rows_for_user(flagged, user)
user_detail = core.rows_for_user(results["detail"], user)
n_spiff = int(user_flagged["Issue"].str.contains("spiff", case=False, na=False).sum())
n_rebate = int(user_flagged["Issue"].str.contains("rebate", case=False, na=False).sum())

tab_dash, tab_flagged, tab_summary, tab_analysis = st.tabs(
    ["Spiff not received", "All flagged", "Summaries", "Report analysis"]
)

with tab_dash:
    st.subheader(
        f"{len(user_detail)} activation(s), "
        f"{user_detail['IMEI'].nunique() if len(user_detail) else 0} IMEI(s)"
    )
    if len(user_detail):
        st.dataframe(user_detail, hide_index=True)
    else:
        st.success("No spiff outstanding for this selection.")

with tab_flagged:
    st.caption(
        f"{n_spiff} row(s) with spiff outstanding · {n_rebate} with a missing rebate"
        " · a row can be both."
    )
    if len(user_flagged):
        st.dataframe(user_flagged, hide_index=True)
    else:
        st.success("Nothing flagged for this selection.")

with tab_summary:
    for title, frame in results["summaries"].items():
        st.markdown(f"**{title}**")
        if frame.empty:
            st.caption("Nothing flagged.")
        else:
            st.dataframe(frame, hide_index=True)

with tab_analysis:
    st.markdown("**Spiff due schedule** (standard SKUs)")
    st.dataframe(results["due_schedule"], hide_index=True)

    left, right = st.columns(2)
    with left:
        st.markdown("**Received from Total Wireless**")
        st.dataframe(results["money"], hide_index=True)
    with right:
        st.markdown("**Classification counts**")
        st.dataframe(
            pd.DataFrame(
                [
                    {"Measure": "Upgrade devices (no spiff due)",
                     "Count": int(spiff_df["Is Device Upgrade"].sum())},
                    {"Measure": "Rows where a rebate is due",
                     "Count": int(spiff_df["Rebate Expected"].sum())},
                    {"Measure": "Custom spiff schedule (e.g. Tab A11+)",
                     "Count": int(spiff_df["Custom Spiff Schedule"].sum())},
                    {"Measure": "BYOP activations",
                     "Count": int(spiff_df["Is BYOP Activation"].sum())},
                    {"Measure": "Rows with an unreadable Date",
                     "Count": int(spiff_df["Activation Date"].isna().sum())},
                ]
            ),
            hide_index=True,
        )

    for title, frame in results["breakdown"].items():
        st.markdown(f"**{title}**")
        st.dataframe(frame, hide_index=True)

# --------------------------------------------------------------------------
# export
# --------------------------------------------------------------------------
st.sidebar.subheader("Export")
export_user_only = st.sidebar.checkbox(
    "Limit export to the selected user", value=False,
    help="Off: the workbook carries every user, one KPI column each.",
)
live_formulas = st.sidebar.checkbox(
    "Live Excel formulas", value=True,
    help=(
        "On: KPI cells recalculate in Excel, but look blank in previewers that "
        "do not compute formulas. Off: plain numbers."
    ),
)

export_spiff_df = (
    core.rows_for_user(spiff_df, user) if export_user_only else spiff_df
)
export_detail = user_detail if export_user_only else results["detail"]
export_users = (
    [core.ALL_USERS, user] if export_user_only and user != core.ALL_USERS
    else results["users"]
)

workbook = build_workbook(
    spiff_df=export_spiff_df,
    detail=export_detail,
    cfg=cfg,
    month_label=results["month_label"],
    source_name=upload.name,
    users=export_users,
    live_formulas=live_formulas,
)

st.sidebar.download_button(
    "Download Excel workbook",
    data=workbook,
    file_name=f"Spiff_Dashboard_{cfg.reference_month}.xlsx",
    mime=XLSX_MIME,
    width="stretch",
)
st.sidebar.download_button(
    "Download flagged rows (CSV)",
    data=user_flagged.to_csv(index=False).encode("utf-8"),
    file_name=f"Flagged_Activations_{cfg.reference_month}.csv",
    mime="text/csv",
    width="stretch",
)
