# TWP Spiff Tracker

Streamlit version of the `twp_spiff_tracker` notebook. Upload the carrier's
Spiff Dashboard report, read the dashboard, download the workbook.

## Run it

```bash
pip install -r requirements.txt
streamlit run app.py
```

It opens at <http://localhost:8501>. Drop a `SpiffDashboardReport_*.xls` into the
sidebar uploader; everything else follows from that. Nothing is written to disk —
the report is held in memory and the workbook is produced as a download.

## What it does

**Dashboard.** Five figures — rebate received, total spiff received, spiff
pending approvals, total activations, actual activations excluding TWP — plus the
table of IMEIs with spiff outstanding, each row carrying the month(s) missing and
the date each one fell due. The **User** selector in the sidebar re-scopes every
figure and table on the page.

**Export.** *Download Excel workbook* produces the same three-sheet file the
notebook built:

| Sheet | Contents |
|---|---|
| `Dashboard` | the five KPIs, one column per user |
| `Spiff Not Received` | the dashboard table, with autofilter and frozen headers |
| `Data` | the rows the Dashboard formulas read |

KPI cells are live Excel formulas (`SUMIFS`/`COUNTIF`/`ABS`) over the `Data`
sheet, so correcting a figure in `Data` updates them. openpyxl writes formulas
without cached values, so Excel, Sheets and LibreOffice compute them on open but
a quick-look preview may show those rows blank — untick **Live Excel formulas**
for plain numbers if you are emailing it to someone who will preview rather than
open it.

## The rules

Each spiff has its own due date measured from the **activation date**, not the
calendar month:

| Spiff | Due |
|---|---|
| 1st | activation date |
| 2nd | activation + 1 month + grace |
| 3rd | activation + 2 months + grace |
| 4th / 5th / 6th | activation + 3 / 4 / 5 months + grace |

So an 11/01/2026 activation is flagged for a missing 2nd spiff from 12/03/2026,
while an 11/04/2026 activation waits until 12/06/2026. The window rolls forward
on its own because it is measured against the **As of date**.

Three classification rules change what a row is expected to pay:

- **No rebate expected** on byop activations or on `Product Not Available`.
- **Upgrade devices** — a Samsung or Motorola SKU, branded, with a rebate that
  posted and no 1st Month Spiff — earn no monthly spiff and are never
  spiff-flagged. A branded Samsung/Motorola row with **no** rebate is not an
  upgrade: it is flagged for the missing rebate and still checked for its spiff.
- **Schedule overrides** — `Samsung Galaxy Tab A11+` pays only the 1st and 4th
  Month Spiff. Such SKUs are never treated as upgrade devices.

A row can fail both checks, in which case its issue reads
`Rebate + spiff not received`.

Money is summed then made positive, because this report records amounts received
in parentheses (negative). Money totals and *Total activations* include TWP line
items; *Actual activations* excludes them.

## Changing the rules

Everything lives in `AuditConfig` and the rule functions in `spiff_core.py`:

```python
upgrade_brands = ("samsung", "motorola")
no_rebate_skus = ("product not available",)
spiff_schedule_overrides = {"samsung galaxy tab a11+": (1, 4)}
```

Add a SKU with its own payout months by extending that last dict — the audit
blanks the due dates for every month not listed, so those months are never
expected and never flagged.

Grace periods, the as-of date and TWP handling are exposed in the sidebar rather
than hard-coded, so you can re-run a past cycle without editing anything.

## Layout

```
app.py            Streamlit UI only
spiff_core.py     the audit: classification, due dates, flagging, KPIs
spiff_excel.py    builds the exported workbook, returns bytes
tests/            parity against the notebook, plus an app smoke test
```

## Tests

`test_parity.py` runs the original notebook and this app's core over the same
report and compares them cell for cell — every classification column, the flagged
table, the per-user KPIs, and the exported workbook:

```bash
python tests/test_parity.py path/to/twp_spiff_tracker.ipynb path/to/report.xls
python tests/test_app.py path/to/report.xls
```

Run the first one after changing any rule in `spiff_core.py` and it will tell you
whether you have drifted from the notebook.

## Notes

- `.xls` reports need `xlrd`; `.xlsx`/`.xlsm` need `openpyxl`. Both are pinned.
- The app validates the upload and names any missing columns rather than failing
  with a `KeyError`, so a wrong file gives a readable message.
- Results are cached per uploaded file and per settings combination, so changing
  the user selector is instant and only a settings change re-runs the audit.
