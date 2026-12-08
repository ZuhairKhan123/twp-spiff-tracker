"""Spiff tracker logic, ported from the TWP Spiff Tracker notebook.

Pure functions over a DataFrame - no Streamlit, no notebook globals - so the
same code backs the app, a script, or a test. Behaviour matches the notebook
cell for cell; see the rules in AuditConfig.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

SPIFF_COLUMNS: List[str] = [
    "1st Month Spiff",
    "2nd Month Spiff",
    "3rd Month Spiff",
    "4th Month Spiff",
    "5th Month Spiff",
    "6th Month Spiff",
]

ALL_USERS = "All users"

#: Columns the carrier report must contain for the audit to run.
REQUIRED_COLUMNS: Tuple[str, ...] = (
    "Date",
    "IMEI",
    "SKU",
    "Sub Type",
    "Rebate",
    "User Name",
    "Spiff No Commission Reason",
    *SPIFF_COLUMNS,
)


@dataclass
class AuditConfig:
    """Every knob the audit exposes. Defaults match the notebook exactly.

    Due dates are measured from the ACTIVATION DATE, not the calendar month:
      1st Month Spiff -> due with the activation itself
      2nd Month Spiff -> due activation + 1 month + grace_days
      3rd .. 6th      -> due activation + 2..5 months + grace_days

    Three classification rules change what a row is expected to pay:
      1. No rebate is expected on byop activations or on ``no_rebate_skus``.
      2. An UPGRADE DEVICE is an ``upgrade_brands`` SKU, branded, with a rebate
         that posted and no 1st Month Spiff. Upgrades earn no monthly spiff.
      3. ``spiff_schedule_overrides`` SKUs pay only on the months listed, and
         are never treated as upgrade devices.
    """

    as_of_date: pd.Timestamp = field(
        default_factory=lambda: pd.Timestamp.today().normalize()
    )
    grace_days: int = 2
    first_spiff_grace_days: int = 0
    rebate_grace_days: int = 0
    exclude_twp: bool = True
    upgrade_brands: Tuple[str, ...] = ("samsung", "motorola")
    no_rebate_skus: Tuple[str, ...] = ("product not available",)
    spiff_schedule_overrides: Dict[str, Tuple[int, ...]] = field(
        default_factory=lambda: {"samsung galaxy tab a11+": (1, 4)}
    )

    @property
    def reference_month(self) -> pd.Period:
        return pd.Timestamp(self.as_of_date).to_period("M")


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------
def to_amount(series: pd.Series) -> pd.Series:
    """'$12.50', '($10.00)', 12.5, '' -> float (blank/garbage -> NaN)."""
    if pd.api.types.is_numeric_dtype(series):
        return pd.to_numeric(series, errors="coerce")
    cleaned = (
        series.astype(str)
        .str.replace("$", "", regex=False)
        .str.replace(",", "", regex=False)
        .str.replace("(", "-", regex=False)
        .str.replace(")", "", regex=False)
        .str.strip()
    )
    return pd.to_numeric(cleaned, errors="coerce")


def clean_imei(value) -> str:
    """Keep IMEI/SIM as plain digits - Excel sometimes reads them as floats."""
    if pd.isna(value):
        return ""
    if isinstance(value, float):
        return str(int(value))
    return str(value).strip()


def resolve_activation_type_col(frame: pd.DataFrame) -> str:
    """Whichever column actually carries the branded/byop values."""
    for candidate in ("Activation Type 2", "Activation Type"):
        if candidate in frame.columns and (
            frame[candidate]
            .astype(str)
            .str.strip()
            .str.lower()
            .isin({"byop", "branded"})
            .any()
        ):
            return candidate
    return "Activation Type 2"


def missing_columns(frame: pd.DataFrame) -> List[str]:
    """Required columns the uploaded report does not have."""
    return [c for c in REQUIRED_COLUMNS if c not in frame.columns]


def _sku_lower(frame: pd.DataFrame) -> pd.Series:
    return frame["SKU"].astype(str).str.strip().str.lower()


def _activation_lower(frame: pd.DataFrame, activation_col: str) -> pd.Series:
    return frame[activation_col].astype(str).str.strip().str.lower()


# --------------------------------------------------------------------------
# rules 1-3
# --------------------------------------------------------------------------
def has_custom_spiff_schedule(frame: pd.DataFrame, cfg: AuditConfig) -> pd.Series:
    """Rule 3: SKUs that pay only on certain months."""
    sku = _sku_lower(frame)
    hit = pd.Series(False, index=frame.index)
    for pattern in cfg.spiff_schedule_overrides:
        hit |= sku.str.contains(pattern, regex=False, na=False)
    return hit


def is_byop(frame: pd.DataFrame, activation_col: str) -> pd.Series:
    return _activation_lower(frame, activation_col) == "byop"


def rebate_expected(
    frame: pd.DataFrame, cfg: AuditConfig, activation_col: str
) -> pd.Series:
    """Rules 1 + 2: only branded upgrade-brand sales should pay a rebate."""
    sku = _sku_lower(frame)
    brand = sku.str.contains("|".join(cfg.upgrade_brands), regex=True, na=False)
    no_rebate_sku = pd.Series(False, index=frame.index)
    for pattern in cfg.no_rebate_skus:
        no_rebate_sku |= sku.str.contains(pattern, regex=False, na=False)
    return (
        brand
        & (_activation_lower(frame, activation_col) == "branded")
        & ~is_byop(frame, activation_col)
        & ~no_rebate_sku
    )


def is_device_upgrade(
    frame: pd.DataFrame, cfg: AuditConfig, activation_col: str
) -> pd.Series:
    """Rule 2: branded upgrade-brand, a rebate that posted, and no 1st spiff.

    The missing 1st Month Spiff is part of the signature: an upgrade earns a
    rebate instead of spiff, so a row that did collect a 1st spiff is an
    ordinary spiff-earning activation and stays in the spiff audit.
    """
    return (
        rebate_expected(frame, cfg, activation_col)
        & (to_amount(frame["Rebate"]).fillna(0) != 0)
        & (to_amount(frame[SPIFF_COLUMNS[0]]).fillna(0) == 0)
        & ~has_custom_spiff_schedule(frame, cfg)
    )


def label_skus(frame: pd.DataFrame, cfg: AuditConfig, activation_col: str) -> pd.Series:
    """The corrected SKU label: Device Upgrade / BYOP / Branded / as reported."""
    sku = _sku_lower(frame)
    act = _activation_lower(frame, activation_col)
    return pd.Series(
        np.select(
            [
                is_device_upgrade(frame, cfg, activation_col),
                (sku == "product not available") & (act == "byop"),
                (sku == "byop") & (act == "branded"),
            ],
            ["Device Upgrade", "BYOP", "Branded"],
            default=frame["SKU"],
        ),
        index=frame.index,
    )


# --------------------------------------------------------------------------
# due dates
# --------------------------------------------------------------------------
def spiff_due_date(activation_date, index: int, cfg: AuditConfig):
    """Date the (index + 1)-th spiff should have posted by."""
    if pd.isna(activation_date):
        return pd.NaT
    if index == 0:
        return activation_date + pd.Timedelta(days=cfg.first_spiff_grace_days)
    return (
        activation_date
        + pd.DateOffset(months=index)
        + pd.Timedelta(days=cfg.grace_days)
    )


def due_date_columns() -> List[str]:
    return [f"{col} Due" for col in SPIFF_COLUMNS]


# --------------------------------------------------------------------------
# the audit
# --------------------------------------------------------------------------
def build_audit(df: pd.DataFrame, cfg: AuditConfig) -> pd.DataFrame:
    """Return a per-row audit frame: classification, due dates, what is missing."""
    as_of = pd.Timestamp(cfg.as_of_date).normalize()
    activation_col = resolve_activation_type_col(df)

    spiff_df = df.copy()
    spiff_df["SKU Label"] = label_skus(spiff_df, cfg, activation_col)

    spiff_df["IMEI"] = spiff_df["IMEI"].apply(clean_imei)
    spiff_df["Activation Date"] = pd.to_datetime(spiff_df["Date"], errors="coerce")
    spiff_df["Activation Month"] = (
        spiff_df["Activation Date"].dt.to_period("M").astype(str)
    )

    for col in SPIFF_COLUMNS:
        spiff_df[col] = to_amount(spiff_df[col])

    spiff_df["Is Device Upgrade"] = is_device_upgrade(spiff_df, cfg, activation_col)
    spiff_df["Is BYOP Activation"] = is_byop(spiff_df, activation_col)
    spiff_df["Custom Spiff Schedule"] = has_custom_spiff_schedule(spiff_df, cfg)
    spiff_df["Rebate Expected"] = rebate_expected(spiff_df, cfg, activation_col)
    spiff_df["Rebate Amount"] = to_amount(spiff_df["Rebate"])
    spiff_df["Rebate Received"] = spiff_df["Rebate Amount"].fillna(0) != 0

    # a due date per spiff, per row - blanked where no spiff is ever paid
    sku_for_schedule = _sku_lower(spiff_df)
    due_cols = due_date_columns()
    for i, (col, due_col) in enumerate(zip(SPIFF_COLUMNS, due_cols)):
        month_no = i + 1
        if i == 0:
            spiff_df[due_col] = spiff_df["Activation Date"] + pd.Timedelta(
                days=cfg.first_spiff_grace_days
            )
        else:
            spiff_df[due_col] = (
                spiff_df["Activation Date"]
                + pd.DateOffset(months=i)
                + pd.Timedelta(days=cfg.grace_days)
            )
        # upgrade devices earn no spiff at all
        spiff_df.loc[spiff_df["Is Device Upgrade"], due_col] = pd.NaT
        # SKU-specific schedules: blank the months that SKU never pays
        for pattern, months_paid in cfg.spiff_schedule_overrides.items():
            if month_no not in months_paid:
                hit = sku_for_schedule.str.contains(pattern, regex=False, na=False)
                spiff_df.loc[hit, due_col] = pd.NaT

    is_due = pd.concat([spiff_df[c] <= as_of for c in due_cols], axis=1)
    spiff_df["Spiff Months Expected"] = is_due.sum(axis=1).astype(int)

    def _missing(row):
        missing = []
        for col, due_col in zip(SPIFF_COLUMNS, due_cols):
            due = row[due_col]
            if pd.isna(due) or due > as_of:
                continue
            if pd.isna(row[col]) or row[col] == 0:
                missing.append(col)
        return missing

    spiff_df["Missing Spiff Months"] = spiff_df.apply(_missing, axis=1)
    spiff_df["Spiff Months Missing"] = spiff_df["Missing Spiff Months"].apply(len)
    spiff_df["Spiff Months Received"] = (
        spiff_df["Spiff Months Expected"] - spiff_df["Spiff Months Missing"]
    )
    spiff_df["Spiff Received To Date"] = spiff_df[SPIFF_COLUMNS].sum(axis=1)

    # rebate check: upgrade-brand branded rows only, never byop
    spiff_df["Rebate Due"] = spiff_df["Activation Date"] + pd.Timedelta(
        days=cfg.rebate_grace_days
    )
    rebate_is_due = spiff_df["Rebate Due"].isna() | (spiff_df["Rebate Due"] <= as_of)
    spiff_df["Rebate Not Received"] = (
        spiff_df["Rebate Expected"] & rebate_is_due & ~spiff_df["Rebate Received"]
    )

    spiff_short = ~spiff_df["Is Device Upgrade"] & (spiff_df["Spiff Months Missing"] > 0)
    spiff_df["Issue"] = np.select(
        [
            spiff_df["Rebate Not Received"] & spiff_short,
            spiff_df["Rebate Not Received"],
            spiff_short,
        ],
        ["Rebate + spiff not received", "Rebate not received", "Spiff not received"],
        default="",
    )

    def _days_overdue(row):
        due_dates = [
            row[f"{col} Due"]
            for col in row["Missing Spiff Months"]
            if pd.notna(row[f"{col} Due"])
        ]
        if row["Rebate Not Received"] and pd.notna(row["Rebate Due"]):
            due_dates.append(row["Rebate Due"])
        return (as_of - min(due_dates)).days if due_dates else 0

    spiff_df["Days Overdue"] = spiff_df.apply(_days_overdue, axis=1)
    spiff_df["Next Spiff Due"] = (
        spiff_df[due_cols].where(spiff_df[due_cols] > as_of).min(axis=1)
    )
    return spiff_df


REPORT_COLUMNS: List[str] = [
    "Date",
    "Activation Month",
    "IMEI",
    "SKU",
    "SKU Label",
    "User Name",
    "Activation Order",
    "Activation Type 2",
    "Port Status",
    "Issue",
    "Days Overdue",
    "Spiff Months Expected",
    "Spiff Months Received",
    "Missing Spiff Months",
    "Spiff Received To Date",
    "Rebate Expected",
    "Rebate Amount",
    "Spiff No Commission Reason",
]


def audit_scope(spiff_df: pd.DataFrame, cfg: AuditConfig) -> pd.DataFrame:
    """Rows the audit covers (TWP line items dropped unless cfg says otherwise)."""
    if cfg.exclude_twp:
        return spiff_df[spiff_df["Sub Type"] != "TWP"]
    return spiff_df


def flag_activations(spiff_df: pd.DataFrame, cfg: AuditConfig) -> pd.DataFrame:
    """Rows worth chasing: a spiff past due and unpaid, a missing rebate, or both."""
    scope = audit_scope(spiff_df, cfg)
    flagged = scope[scope["Issue"] != ""].copy()
    flagged["Missing Spiff Months"] = flagged["Missing Spiff Months"].apply(
        lambda cols: ", ".join(c.replace(" Month Spiff", "") for c in cols)
    )
    cols = [c for c in REPORT_COLUMNS if c in flagged.columns]
    return (
        flagged[cols]
        .sort_values(
            ["Issue", "Days Overdue", "Activation Month", "IMEI"],
            ascending=[True, False, True, True],
        )
        .reset_index(drop=True)
    )


_MONTH_ORDINALS = {
    name.replace(" Month Spiff", ""): i + 1 for i, name in enumerate(SPIFF_COLUMNS)
}


def due_as_of_today(row: pd.Series, cfg: AuditConfig) -> str:
    """When each still-unpaid spiff month fell due - all of these are past due."""
    activation = pd.to_datetime(row["Date"], errors="coerce")
    parts = []
    for label in str(row["Missing Spiff Months"]).split(","):
        label = label.strip()
        ordinal = _MONTH_ORDINALS.get(label)
        if not ordinal:
            continue
        due = spiff_due_date(activation, ordinal - 1, cfg)
        parts.append(f"{label}: {due:%m/%d/%Y}" if pd.notna(due) else f"{label}: -")
    return ", ".join(parts)


def spiff_not_received(flagged: pd.DataFrame, cfg: AuditConfig) -> pd.DataFrame:
    """The dashboard's table: IMEIs with spiff outstanding, plus their due dates."""
    rows = flagged[flagged["Issue"].str.contains("spiff", case=False, na=False)]
    cols = [
        c
        for c in ["Date", "IMEI", "Activation Order", "SKU", "User Name",
                  "Missing Spiff Months"]
        if c in rows.columns
    ]
    table = rows[cols].copy()
    if "Activation Order" in table.columns:
        table["Activation Order"] = table["Activation Order"].map(
            lambda v: "" if pd.isna(v) else str(int(v))
        )
    if "Missing Spiff Months" in table.columns and len(table):
        table["Due As Of Today"] = table.apply(lambda r: due_as_of_today(r, cfg), axis=1)
    elif "Missing Spiff Months" in table.columns:
        table["Due As Of Today"] = pd.Series(dtype=str)
    return table.reset_index(drop=True)


# --------------------------------------------------------------------------
# headline figures
# --------------------------------------------------------------------------
def spiff_month_label(spiff_df: pd.DataFrame) -> str:
    """Which activation month(s) the report covers, for the heading."""
    keys = sorted(
        k for k in spiff_df["Activation Month"].dropna().unique() if k and k != "NaT"
    )
    if not keys:
        return "Month unknown"
    if len(keys) == 1:
        return pd.Period(keys[0], freq="M").strftime("%B %Y")
    return (
        f"{pd.Period(keys[0], freq='M').strftime('%b %Y')}"
        f" - {pd.Period(keys[-1], freq='M').strftime('%b %Y')}"
    )


def user_options(spiff_df: pd.DataFrame) -> List[str]:
    return [ALL_USERS] + sorted(spiff_df["User Name"].dropna().unique().tolist())


def rows_for_user(frame: pd.DataFrame, user: str) -> pd.DataFrame:
    if user == ALL_USERS:
        return frame
    return frame[frame["User Name"] == user]


def kpis(spiff_df: pd.DataFrame, user: str = ALL_USERS) -> Dict[str, float]:
    """The five dashboard figures.

    Money is summed then made positive: this carrier report records amounts
    received in parentheses (i.e. negative). Money totals and total activations
    include TWP line items; actual activations excludes them.
    """
    rows = rows_for_user(spiff_df, user)
    return {
        "Rebate received": round(abs(rows["Rebate Amount"].sum()), 2),
        "Total spiff received": round(
            sum(abs(rows[c].sum()) for c in SPIFF_COLUMNS), 2
        ),
        "Spiff pending approvals": int(
            rows["Spiff No Commission Reason"]
            .astype(str)
            .str.contains("pending", case=False, na=False)
            .sum()
        ),
        "Total activations": len(rows),
        "Actual activations (excl. TWP)": int((rows["Sub Type"] != "TWP").sum()),
    }


def due_schedule(spiff_df: pd.DataFrame, cfg: AuditConfig) -> pd.DataFrame:
    """The due-date rule, worked through on the oldest standard activation."""
    as_of = pd.Timestamp(cfg.as_of_date).normalize()
    standard = ~spiff_df["Is Device Upgrade"] & ~spiff_df["Custom Spiff Schedule"]
    example = spiff_df.loc[standard, "Activation Date"].min()
    rows = []
    for i, col in enumerate(SPIFF_COLUMNS):
        due = spiff_due_date(example, i, cfg) if pd.notna(example) else pd.NaT
        rows.append(
            {
                "Spiff": col.replace(" Month Spiff", ""),
                "Due Rule": (
                    "activation date"
                    if i == 0
                    else f"activation + {i} month(s) + {cfg.grace_days} days"
                ),
                "Example Activation": "" if pd.isna(example) else f"{example:%m/%d/%Y}",
                "Due Date": "" if pd.isna(due) else f"{due:%m/%d/%Y}",
                "Due As Of Today": (
                    "" if pd.isna(due) else ("yes" if due <= as_of else "not yet")
                ),
            }
        )
    return pd.DataFrame(rows)


def money_totals(df: pd.DataFrame) -> pd.DataFrame:
    """The notebook's "Total Received From Total Wireless" breakdown."""
    fields = [
        "Rebate",
        "Perfect Sale",
        "Device Margin",
        "Fee's Margin",
        *SPIFF_COLUMNS,
    ]
    rows = []
    total = 0.0
    for name in fields:
        if name not in df.columns:
            continue
        amount = abs(to_amount(df[name]).sum())
        total += amount
        rows.append({"Line": name, "Amount": round(amount, 2)})
    rows.append({"Line": "Total Received From Total Wireless", "Amount": round(total, 2)})
    return pd.DataFrame(rows)


def sku_breakdown(spiff_df: pd.DataFrame, cfg: AuditConfig) -> Dict[str, pd.DataFrame]:
    """The value-count tables the notebook prints before the audit."""
    def _counts(series: pd.Series, name: str) -> pd.DataFrame:
        counts = series.value_counts()
        out = counts.rename_axis(name).reset_index(name="Count")
        out.loc[len(out)] = ["Total", int(counts.sum())]
        return out

    non_twp = spiff_df[spiff_df["Sub Type"] != "TWP"]
    result = {
        "All activations incl. TWP": _counts(spiff_df["SKU"], "SKU"),
        "TWP line items": _counts(
            spiff_df[spiff_df["Sub Type"] == "TWP"]["SKU"], "SKU"
        ),
        "Actual activations (corrected labels)": _counts(
            non_twp["SKU Label"], "SKU Label"
        ),
    }
    reasons = spiff_df["Spiff No Commission Reason"].value_counts(dropna=False)
    reasons_df = reasons.rename_axis("Spiff No Commission Reason").reset_index(
        name="Count"
    )
    reasons_df["Spiff No Commission Reason"] = reasons_df[
        "Spiff No Commission Reason"
    ].fillna("(none)")
    reasons_df.loc[len(reasons_df)] = ["Total", int(reasons.sum())]
    result["Spiff No Commission Reason"] = reasons_df
    return result


def summaries(flagged: pd.DataFrame) -> Dict[str, pd.DataFrame]:
    """By issue, by issue + month, by issue + user."""
    if flagged.empty:
        empty = pd.DataFrame()
        return {"By issue": empty, "By issue and month": empty, "By issue and user": empty}

    agg = dict(
        Activations=("IMEI", "size"),
        Unique_IMEIs=("IMEI", "nunique"),
        Spiff_Months_Expected=("Spiff Months Expected", "sum"),
        Spiff_Months_Received=("Spiff Months Received", "sum"),
    )

    def _with_missing(frame: pd.DataFrame) -> pd.DataFrame:
        frame = frame.copy()
        frame["Spiff_Months_Missing"] = (
            frame["Spiff_Months_Expected"] - frame["Spiff_Months_Received"]
        )
        return frame.reset_index()

    by_issue = (
        flagged.groupby("Issue")
        .agg(
            Activations=("IMEI", "size"),
            Unique_IMEIs=("IMEI", "nunique"),
            Max_Days_Overdue=("Days Overdue", "max"),
        )
        .reset_index()
    )
    return {
        "By issue": by_issue,
        "By issue and month": _with_missing(
            flagged.groupby(["Issue", "Activation Month"]).agg(**agg)
        ),
        "By issue and user": _with_missing(
            flagged.groupby(["Issue", "User Name"]).agg(**agg)
        ),
    }
