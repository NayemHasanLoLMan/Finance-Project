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

## Microsoft Graph SharePoint Read Access

The application has a read-only client for the **LCDA Bank Advice Automation** SharePoint list. It uses MSAL client-credentials authentication and does not write to SharePoint. A live check on 2026-12-22 confirmed 38 list columns, retrieved all 733 items across Graph pages, and returned 190 items with `IntakeStatus` equal to `Stored`.

Confirmed business columns include `DocumentID` (`Document_ID`), `BankID` (`Bank_ID`), `DocumentType` (`Document_Type`), `SenderEmail` (`Sender_Email`), `EmailSubject` (`Email_Subject`), `EmailMessageID` (`Email_Message_ID`), `AttachmentID` (`Attachment_ID`), `OriginalFilename` (`Original_Filename`), `ReceivedDate` (`Received_Date`), `DocumentURL` (`Document_URL`), `IntakeStatus` (`Intake_Status`), `ProcessingStatus` (`Processing_Status`), `ReconciliationStatus` (`Reconciliation_Status`), and `ErrorDetails` (`Error_Details`). List item `fields` keys use the internal names.

These columns describe intake and document tracking; they don’t contain the LC transaction and charge values expected by the City Bank workbook. The integration returns SharePoint list records read-only and does not yet download `DocumentURL` files or map intake metadata into trade advice records. No transaction mapping has been inferred.

Create `.env` from `.env.example` and replace `AZURE_CLIENT_SECRET` with the Entra application secret. `.env` is excluded from Git. The app registration needs Microsoft Graph application permission `Sites.Read.All` with admin consent, or `Sites.Selected` plus an explicit site-level `read` grant for this site.

Verify authentication and access without printing the secret, bearer token, or record field values:

```powershell
python test_graph_api.py
```

Read-only dashboard endpoints:

- `GET /api/sharepoint/status` — local configuration status and the live verification endpoint.
- `GET /api/sharepoint/test` — authenticate and check site, list columns, and up to five item IDs.
- `GET /api/sharepoint/site` — site metadata.
- `GET /api/sharepoint/columns` — actual list column definitions, including internal names.
- `GET /api/sharepoint/items` — all list items, following Graph pagination.
- `GET /api/sharepoint/items?stored=1` — Stored items, using the discovered `IntakeStatus` column and complete local filtering if Graph rejects the server-side filter.
- `GET /api/sharepoint/items/{item_id}` — one item.

The integration has no write methods. The SharePoint source fields are intentionally not mapped to the current City Bank workbook until the live column definitions have been inspected.

## Container Deployment

This Windows Server uses the Docker Engine and Compose plugin already installed in its Ubuntu 24.04 WSL2 distro. Run Docker commands through WSL because the Docker CLI is not on the Windows PATH. The server forwards LAN TCP 5000 to the WSL Docker port.

```powershell
Copy-Item .env.example .env
# Edit .env and set AZURE_CLIENT_SECRET to the real secret.
wsl -d Ubuntu-24.04 -u root -- bash -lc 'cd /mnt/c/Users/Administrator/Music/Finance-Project && docker compose up -d --build'
wsl -d Ubuntu-24.04 -u root -- bash -lc 'cd /mnt/c/Users/Administrator/Music/Finance-Project && docker compose ps'
wsl -d Ubuntu-24.04 -u root -- bash -lc 'cd /mnt/c/Users/Administrator/Music/Finance-Project && docker compose logs -f finance-dashboard'
wsl -d Ubuntu-24.04 -u root -- bash -lc 'cd /mnt/c/Users/Administrator/Music/Finance-Project && docker compose exec -T finance-dashboard python test_graph_api.py'
```

The container runs as an unprivileged user, has an 8-request default concurrency cap, and persists `inputs/`, `data/`, and `outputs/` on the host. Set `DASHBOARD_MAX_WORKERS` to tune concurrency. The dashboard is available at `http://<server-LAN-IP>:5000`. Allow inbound TCP 5000 in the effective host firewall policy for the intended office clients. Current dashboard and SharePoint endpoints have no user authentication; restrict network access accordingly.

Stop or restart the container with `docker compose down` or `docker compose restart`, run through the same WSL command form above.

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
