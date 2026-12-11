# City Bank PLC Trade Advice Auto-Sync Pipeline

Automated extraction, charge normalization, validation, SQLite storage, Excel synchronization, and live web monitoring for City Bank PLC trade transaction advice PDFs.

## Workbook Schema & Charge Normalization

All advices are classified from their PDF title and field labels (never filenames) and written into **one unified sheet** (`Trade Advices`, 28 columns) in `City_Bank_Advice_Summary.xlsx`.

- **Column A (`Advice Type`)** identifies the document type: `LC Acceptance`, `LC Amendment`, `IWLC Issuance`, `IWLC Amendment`, `LC Issuance`, or `Shipping Guarantee`.
- **Missing non-charge fields** (e.g. `Bill Value (USD)`, `No of Amendment`, `New Shipment Date`, `LC Value (BDT)`) are kept empty.
- **All 10 standard charge columns** (without `(BDT)` suffix) are present on every row; any charge not on an advice defaults to `0.00`:

| PDF Charge Label | Standard Charge Column |
|---|---|
| `LC Commission` | `LC opening commission` |
| `Commission on Amendment` | `LC amendment commission` |
| `Acceptance Commission` | `Acceptance commission` |
| `SWIFT Charge LC` / `SWIFT Charge LC Amendment` / `SWIFT Charge Import Bills` | `SWIFT Charge` |
| `SHGT Charge` | `Shipping guarantee charge` |
| `LC Application Form` | `Stationery charge` |
| `IMP Charge` | `IMP charge` |
| `Stamp Charge (TSD)` | `Stamp duty` |
| `Contract Registration Fee` | `Contract registration fee` |
| `Certificate Charge` | `Certificate charge` |

## Calculation & Validation Rules

- **Calculated Total**: `Total Debited = SUM(Q:Z)` (all 10 standard charge columns)
- **USD Conversion**: Only `Total Debited` is converted to `Total Debited (USD Equivalent)` using `ROUND(Total Debited / Conversion Rate, 2)`.
- **Validation Status**:
  - `Difference = Calculated Total - Bank's Total Debited`
  - **PASS**: `Difference = 0.00` and no other consistency issues.
  - **FAIL**: `Difference != 0.00`.
  - **REVIEW**: Missing required values, unprinted/calculated-only total, unmapped charges, or FX/date discrepancy.
- **Excel Highlighting**: Flagged rows are shaded yellow (`#FFEB9C`) across the row, with the specific issue cell(s) highlighted red (`#FFC7CE`, bold `#9C0006`) and annotated with an Excel comment.

## Running the Project

### Dashboard + Background Auto-Sync (Recommended)

```powershell
.\run.ps1
# or directly:
python app.py
```

Open `http://localhost:5000`. You can:
- Upload single or bulk PDFs directly via **Upload PDFs** (`POST /api/upload`), or drop PDFs into `inputs/CITY/`.
- Filter by advice type, check status, month, or search query.
- Inspect grouped contract/charge details with highlighted issue blocks and `PASS` / `FAIL` / `REVIEW` badges.
- Download `City_Bank_Advice_Summary.xlsx` via **Download Excel**.

### CLI Pipeline Only

```powershell
.\run.ps1 once          # single batch run
.\run.ps1 pipeline      # continuous watcher
# or directly:
python main.py --once
python main.py
```

Run either `app.py` or `main.py` at one time; an OS-level lock (`data/.pipeline.lock`) prevents concurrent writes.

## Configuration & Storage

Copy `.env.example` to `.env` to override default paths or polling interval:
- `inputs/CITY/` — Incoming City Bank PDF advices
- `data/records.json` — Extracted JSON records
- `data/registry.json` — SHA-256 ingestion audit log
- `data/trade_advices.db` — Normalized SQLite database (`advices`, `advice_charges` with `standard_name`, `validation_issues`, `ingestion_registry`)
- `City_Bank_Advice_Summary.xlsx` — Master Excel workbook

Generated data files and source PDFs are excluded from Git via `.gitignore`.

## Tests

```powershell
python -m unittest discover -s tests -v
```
