"""Build the exported workbook, ported from the notebook's export cell.

Returns bytes so the app can hand it straight to a download button; nothing
here touches the filesystem.
"""

from __future__ import annotations

import io
from typing import Dict, List, Optional

import pandas as pd
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from spiff_core import (
    ALL_USERS,
    SPIFF_COLUMNS,
    AuditConfig,
    kpis,
    rows_for_user,
)

FONT = "Arial"
MONEY_FMT = "$#,##0.00"
COUNT_FMT = "#,##0"
INK = "191919"
MUTED = "666666"
HEAD_FILL = PatternFill("solid", fgColor="F2F2F2")
BOX = Border(bottom=Side(style="thin", color="D9D9D9"))

KPI_ROWS = [
    ("Rebate received", MONEY_FMT),
    ("Total spiff received", MONEY_FMT),
    ("Spiff pending approvals", COUNT_FMT),
    ("Total activations", COUNT_FMT),
    ("Actual activations (excl. TWP)", COUNT_FMT),
]


def _style_header(cell) -> None:
    cell.font = Font(name=FONT, bold=True, size=10, color=INK)
    cell.fill = HEAD_FILL
    cell.border = BOX
    cell.alignment = Alignment(horizontal="left", vertical="center")


def _autosize(ws, widths) -> None:
    for idx, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(idx)].width = width


def _build_data_sheet_frame(spiff_df: pd.DataFrame) -> pd.DataFrame:
    """The rows the Dashboard formulas read."""
    data = pd.DataFrame(
        {
            "User Name": spiff_df["User Name"].fillna("(blank)").astype(str),
            "Sub Type": spiff_df["Sub Type"].fillna("-").astype(str),
            "TWP Flag": (spiff_df["Sub Type"] == "TWP").astype(int),
            "Rebate Amount": spiff_df["Rebate Amount"].fillna(0.0),
        }
    )
    for col in SPIFF_COLUMNS:
        data[col] = spiff_df[col].fillna(0.0)
    data["Spiff No Commission Reason"] = (
        spiff_df["Spiff No Commission Reason"].fillna("-").astype(str)
    )
    data["Pending Flag"] = (
        spiff_df["Spiff No Commission Reason"]
        .astype(str)
        .str.contains("pending", case=False, na=False)
        .astype(int)
    )
    return data


def build_workbook(
    spiff_df: pd.DataFrame,
    detail: pd.DataFrame,
    cfg: AuditConfig,
    month_label: str,
    source_name: str,
    users: List[str],
    live_formulas: bool = True,
) -> bytes:
    """Return a three-sheet workbook as bytes.

    Dashboard          - the KPI tiles, one column per user
    Spiff Not Received - the table the dashboard shows, with autofilter
    Data               - the rows the Dashboard formulas read

    With live_formulas the KPI cells are Excel formulas over the Data sheet, so
    they recalculate if the data is edited; they read as blank in previewers
    that do not compute formulas. Set it False for plain numbers instead.
    """
    export_data = _build_data_sheet_frame(spiff_df)
    last_row = len(export_data) + 1
    col_letter = {
        name: get_column_letter(i + 1) for i, name in enumerate(export_data.columns)
    }

    def rng(name: str) -> str:
        letter = col_letter[name]
        return f"Data!${letter}$2:${letter}${last_row}"

    def kpi_formulas(user: Optional[str]) -> List[str]:
        users_rng = rng("User Name")
        if user is None:
            scope = lambda value_range: f"SUM({value_range})"  # noqa: E731
            count = f"COUNTA({users_rng})"
        else:
            safe = str(user).replace('"', '""')
            scope = lambda v: f'SUMIFS({v},{users_rng},"{safe}")'  # noqa: E731
            count = f'COUNTIF({users_rng},"{safe}")'
        spiff_terms = "+".join(f"ABS({scope(rng(c))})" for c in SPIFF_COLUMNS)
        return [
            f"=ABS({scope(rng('Rebate Amount'))})",
            f"={spiff_terms}",
            f"={scope(rng('Pending Flag'))}",
            f"={count}",
            f"={count}-{scope(rng('TWP Flag'))}",
        ]

    def kpi_values(user: Optional[str]) -> List[float]:
        return list(kpis(spiff_df, ALL_USERS if user is None else user).values())

    wb = Workbook()

    # ---- Sheet 1: Dashboard ------------------------------------------------
    ws = wb.active
    ws.title = "Dashboard"
    ws.sheet_view.showGridLines = False

    as_of = pd.Timestamp(cfg.as_of_date)
    ws["A1"] = f"Spiff Dashboard - {month_label}"
    ws["A1"].font = Font(name=FONT, bold=True, size=15, color=INK)
    ws["A2"] = f"As of {as_of:%b %d, %Y}  |  source: {source_name}"
    ws["A2"].font = Font(name=FONT, size=9, color=MUTED)

    columns: List[Optional[str]] = [None] + [u for u in users if u != ALL_USERS]
    header_row = 4
    ws.cell(row=header_row, column=1, value="Metric")
    _style_header(ws.cell(row=header_row, column=1))
    for offset, user in enumerate(columns):
        cell = ws.cell(
            row=header_row, column=2 + offset, value=ALL_USERS if user is None else user
        )
        _style_header(cell)
        cell.alignment = Alignment(horizontal="right")

    for row_offset, (label, fmt) in enumerate(KPI_ROWS):
        r = header_row + 1 + row_offset
        label_cell = ws.cell(row=r, column=1, value=label)
        label_cell.font = Font(name=FONT, size=10, color=INK)
        label_cell.border = BOX
        for col_offset, user in enumerate(columns):
            value = (
                kpi_formulas(user)[row_offset]
                if live_formulas
                else kpi_values(user)[row_offset]
            )
            cell = ws.cell(row=r, column=2 + col_offset, value=value)
            cell.font = Font(name=FONT, size=10, bold=(col_offset == 0), color=INK)
            cell.number_format = fmt
            cell.border = BOX
            cell.alignment = Alignment(horizontal="right")

    note_row = header_row + len(KPI_ROWS) + 2
    notes = [
        "Notes",
        (
            "Every figure above is an Excel formula over the Data sheet, so editing "
            "or correcting Data updates these cells."
        )
        if live_formulas
        else "Figures above are static values exported from the app.",
        "Money is summed then made positive: this carrier report records amounts "
        "received in parentheses (negative).",
        'Money totals and "Total activations" include TWP line items; "Actual '
        'activations" excludes them.',
        f"Source file: {source_name}, exported {as_of:%Y-%m-%d} "
        f"from the Spiff tracker app.",
        f"Audit settings: grace {cfg.grace_days}d on 2nd-6th spiff, "
        f"{cfg.first_spiff_grace_days}d on 1st, {cfg.rebate_grace_days}d on rebate; "
        f"TWP {'excluded' if cfg.exclude_twp else 'included'}.",
    ]
    for line in notes:
        cell = ws.cell(row=note_row, column=1, value=line)
        cell.font = Font(name=FONT, size=9, bold=(line == "Notes"), color=MUTED)
        note_row += 1

    _autosize(ws, [32] + [16] * len(columns))

    # ---- Sheet 2: the spiff-not-received table -----------------------------
    ws2 = wb.create_sheet("Spiff Not Received")
    ws2.append(list(detail.columns))
    for record in detail.itertuples(index=False):
        ws2.append(["" if pd.isna(v) else v for v in record])
    for cell in ws2[1]:
        _style_header(cell)
    for row in ws2.iter_rows(min_row=2):
        for cell in row:
            cell.font = Font(name=FONT, size=10, color=INK)
            cell.border = BOX
    ws2.freeze_panes = "A2"
    if len(detail):
        ws2.auto_filter.ref = (
            f"A1:{get_column_letter(len(detail.columns))}{len(detail) + 1}"
        )
    _autosize(ws2, [12, 19, 17, 34, 14, 20, 30][: len(detail.columns)])

    # ---- Sheet 3: the data the formulas read -------------------------------
    ws3 = wb.create_sheet("Data")
    ws3.append(list(export_data.columns))
    for record in export_data.itertuples(index=False):
        ws3.append(list(record))
    for cell in ws3[1]:
        _style_header(cell)
    money_cols = ["Rebate Amount"] + list(SPIFF_COLUMNS)
    for row in ws3.iter_rows(min_row=2):
        for cell in row:
            cell.font = Font(name=FONT, size=10, color=INK)
            if export_data.columns[cell.column - 1] in money_cols:
                cell.number_format = MONEY_FMT
    ws3.freeze_panes = "A2"
    ws3.auto_filter.ref = (
        f"A1:{get_column_letter(len(export_data.columns))}{last_row}"
    )
    _autosize(ws3, [14, 10, 10, 15] + [15] * len(SPIFF_COLUMNS) + [28, 13])

    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()
