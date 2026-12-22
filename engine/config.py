"""Configuration and constants for the City Bank advice pipeline."""

import os
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Tuple

from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

# 1. Base paths
BASE_DIR = Path(__file__).resolve().parent.parent

# External dependencies (optional dotenv). python-dotenv is listed as an
# optional convenience in requirements.txt; the pipeline runs without it.
try:
    from dotenv import load_dotenv
    load_dotenv(BASE_DIR / ".env")
except ImportError:
    pass


def _env_float(name: str, default: float) -> float:
    """Read a positive float from the environment with a safe fallback."""
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw)
    except ValueError:
        print(f"Warning: {name}={raw!r} is not a number; using default {default}.", flush=True)
        return default
    if value <= 0:
        print(f"Warning: {name} must be positive; using default {default}.", flush=True)
        return default
    return value


INPUT_DIR = (BASE_DIR / os.getenv("INPUT_DIR", "inputs")).resolve()
OUTPUT_JSON = (BASE_DIR / os.getenv("OUTPUT_JSON", "data/records.json")).resolve()
TARGET_EXCEL = (BASE_DIR / os.getenv("TARGET_EXCEL", "City_Bank_Advice_Summary.xlsx")).resolve()
REGISTRY_PATH = (BASE_DIR / os.getenv("REGISTRY_PATH", "data/registry.json")).resolve()
DB_PATH = (BASE_DIR / os.getenv("DB_PATH", "data/trade_advices.db")).resolve()
POLL_INTERVAL = _env_float("POLL_INTERVAL", 3.0)

# Cross-process lock file: only one pipeline process (dashboard or CLI) syncs at a time.
LOCK_PATH = REGISTRY_PATH.parent / ".pipeline.lock"

# Active bank folders — focused exclusively on City Bank PLC
BANK_FOLDERS = ["CITY"]
BANK_DISPLAY_NAMES = {
    "CITY": "City Bank PLC.",
}

# Supported City Bank trade advice types (recorded in the Advice Type column)
ADVICE_TYPES: Tuple[str, ...] = (
    "LC Acceptance",
    "LC Amendment",
    "IWLC Issuance",
    "IWLC Amendment",
    "LC Issuance",
    "Shipping Guarantee",
    "Export Proceeds Realization",
)

# Standard Charge Item Normalization (PDF charge label -> Standard charge item name)
STANDARD_CHARGE_NAMES: Tuple[str, ...] = (
    "LC opening commission",
    "LC amendment commission",
    "Acceptance commission",
    "SWIFT Charge",
    "Shipping guarantee charge",
    "Stationery charge",
    "IMP charge",
    "Stamp duty",
    "Contract registration fee",
    "Certificate charge",
    "Export bill commission",
    "AIT",
    "Central fund for RMG",
    "Postage charge",
)

CHARGE_NAME_NORMALIZATION: Dict[str, str] = {
    "lc commission": "LC opening commission",
    "lc opening commission": "LC opening commission",
    "commission on amendment": "LC amendment commission",
    "lc amendment commission": "LC amendment commission",
    "acceptance commission": "Acceptance commission",
    "swift charge lc amendment": "SWIFT Charge",
    "swift charge import bills": "SWIFT Charge",
    "swift charge lc": "SWIFT Charge",
    "swift charge": "SWIFT Charge",
    "shgt charge": "Shipping guarantee charge",
    "shipping guarantee charge": "Shipping guarantee charge",
    "lc application form": "Stationery charge",
    "stationery charge": "Stationery charge",
    "imp charge": "IMP charge",
    "stamp charge (tsd)": "Stamp duty",
    "stamp charge": "Stamp duty",
    "stamp duty": "Stamp duty",
    "contract registration fee": "Contract registration fee",
    "certificate charge": "Certificate charge",
    "commission on export bills": "Export bill commission",
    "export bill commission": "Export bill commission",
    "ait": "AIT",
    "central fund for rmg": "Central fund for RMG",
    "postage charge (local)": "Postage charge",
    "postage charge": "Postage charge",
}


def normalize_charge_name(raw_name: str) -> str:
    """Map a PDF charge label to its canonical standard charge item name."""
    cleaned = " ".join(str(raw_name or "").strip().split())
    if not cleaned:
        return ""
    lowered = cleaned.casefold()
    if lowered in CHARGE_NAME_NORMALIZATION:
        return CHARGE_NAME_NORMALIZATION[lowered]
    if lowered.startswith("ait ("):
        return "AIT"
    if lowered.startswith("central fund for rmg"):
        return "Central fund for RMG"
    if lowered.startswith("postage charge"):
        return "Postage charge"
    return cleaned


# Single Consolidated Master Excel Sheet
MASTER_SHEET_NAME = "Trade Advices"
SHEET_NAME = MASTER_SHEET_NAME

STANDARD_CHARGE_COLUMNS: Tuple[Tuple[str, float], ...] = (
    ("LC opening commission", 24.0),
    ("LC amendment commission", 26.0),
    ("Acceptance commission", 24.0),
    ("SWIFT Charge", 18.0),
    ("Shipping guarantee charge", 26.0),
    ("Stationery charge", 20.0),
    ("IMP charge", 16.0),
    ("Stamp duty", 16.0),
    ("Contract registration fee", 25.0),
    ("Certificate charge", 20.0),
    ("Export bill commission", 24.0),
    ("AIT", 16.0),
    ("Central fund for RMG", 22.0),
    ("Postage charge", 18.0),
)

_MASTER_COLUMN_DEFS: List[Tuple[str, float]] = [
    ("Advice Type", 20.0),
    ("Bank Name", 21.0),
    ("Bank Deduction Date", 20.0),
    ("Unit Name", 29.0),
    ("Vendor Name", 44.0),
    ("LC Number", 20.0),
    ("LC Issue Date", 18.0),
    ("LC Value (USD)", 22.0),
    ("Conversion Rate", 18.0),
    ("LC Value (BDT)", 22.0),
    ("Bill Value (USD)", 20.0),
    ("No of Amendment", 18.0),
    ("Value Increase (USD)", 22.0),
    ("Value Decrease (USD)", 22.0),
    ("New Shipment Date", 19.0),
    ("New Expiry Date", 19.0),
    ("Currency", 12.0),
    *STANDARD_CHARGE_COLUMNS,
    ("Total Debited", 18.0),
    ("Total Debited (USD Equivalent)", 29.0),
]

MASTER_SHEET_COLUMNS: List[Tuple[str, str, float]] = [
    (get_column_letter(idx), header, width)
    for idx, (header, width) in enumerate(_MASTER_COLUMN_DEFS, start=1)
]

CITY_SHEET_COLUMNS: Dict[str, List[Tuple[str, str, float]]] = {
    MASTER_SHEET_NAME: MASTER_SHEET_COLUMNS,
}

CITY_USD_EQUIVALENT_COLUMNS: Dict[str, Dict[str, Tuple[str, str]]] = {
    MASTER_SHEET_NAME: {
        "Total Debited (USD Equivalent)": ("Total Debited", "Conversion Rate"),
    },
}

CITY_SHEET_HEADERS: Dict[str, List[str]] = {
    sheet: [column[1] for column in columns]
    for sheet, columns in CITY_SHEET_COLUMNS.items()
}

CITY_LEGACY_SHEET_HEADERS: Dict[str, List[str]] = {
    sheet: [
        column[1] for column in columns
        if column[1] not in CITY_USD_EQUIVALENT_COLUMNS[sheet]
    ]
    for sheet, columns in CITY_SHEET_COLUMNS.items()
}

CITY_DOCUMENT_KEYS: Dict[str, Tuple[str, ...]] = {
    MASTER_SHEET_NAME: (
        "Advice Type",
        "LC Number",
        "Bank Deduction Date",
        "Bill Value (USD)",
        "No of Amendment",
        "Value Increase (USD)",
        "Value Decrease (USD)",
    ),
}

CITY_TOTAL_COMPONENTS: Dict[str, Tuple[str, ...]] = {
    MASTER_SHEET_NAME: STANDARD_CHARGE_NAMES,
}

# Canonical column letter for every header of the master sheet.
CITY_SHEET_COLUMN_LETTERS: Dict[str, Dict[str, str]] = {
    sheet: {header: letter for letter, header, _width in columns}
    for sheet, columns in CITY_SHEET_COLUMNS.items()
}

LEGACY_HEADER_RENAMES: Dict[str, str] = {
    f"{name} (BDT)": name for name in STANDARD_CHARGE_NAMES
}
LEGACY_HEADER_RENAMES["Total Debited (BDT)"] = "Total Debited"


def total_debited_formula(sheet_name: str, columns: Dict[str, int], row_index: int) -> str:
    """Build the Excel SUM formula for Total Debited across all 10 standard charge columns."""
    indices = [columns[header] for header in CITY_TOTAL_COMPONENTS[sheet_name]]
    if len(indices) > 1 and indices == list(range(indices[0], indices[-1] + 1)):
        return f"=SUM({get_column_letter(indices[0])}{row_index}:{get_column_letter(indices[-1])}{row_index})"
    refs = [f"{get_column_letter(idx)}{row_index}" for idx in indices]
    return "=" + "+".join(refs)


def _validate_sheet_templates() -> None:
    """Fail fast if the sheet template and formula mappings drift apart."""
    for sheet, columns in CITY_SHEET_COLUMNS.items():
        headers = [header for _, header, _ in columns]
        letters = [letter for letter, _, _ in columns]
        expected_letters = [get_column_letter(i) for i in range(1, len(headers) + 1)]
        if letters != expected_letters:
            raise ValueError(f"Column letters of '{sheet}' do not match its order.")

        usd_map = CITY_USD_EQUIVALENT_COLUMNS[sheet]
        for usd_header, (bdt_header, rate_header) in usd_map.items():
            for required in (bdt_header, rate_header, usd_header):
                if required not in headers:
                    raise ValueError(
                        f"'{sheet}': USD column '{usd_header}' references missing column '{required}'."
                    )

        if usd_map != {"Total Debited (USD Equivalent)": ("Total Debited", "Conversion Rate")}:
            raise ValueError(
                f"'{sheet}': expected only Total Debited (USD Equivalent) conversion, got {usd_map}."
            )

        for key in CITY_DOCUMENT_KEYS[sheet]:
            if key not in headers:
                raise ValueError(f"'{sheet}': document key '{key}' is not a template header.")

        for component in CITY_TOTAL_COMPONENTS[sheet]:
            if component not in headers:
                raise ValueError(f"'{sheet}': total component '{component}' is not a template header.")


_validate_sheet_templates()

# Excel Formatting Constants
FMT_CURRENCY = r"#,##0.00"
FMT_RATE = r"0.00"
FMT_DATE = r"dd\-mm\-yyyy"
FMT_TEXT = "@"

FONT_HEADER = Font(name="Arial", size=11, bold=True, color="FFFFFFFF")
FILL_HEADER = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
ALIGN_HEADER = Alignment(horizontal="center", vertical="top", wrap_text=True)

FONT_DATA = Font(name="Arial", size=11, bold=False)
ALIGN_CENTER = Alignment(horizontal="center", vertical="center")
BORDER_THIN = Border(
    left=Side(style="thin", color="D9D9D9"),
    right=Side(style="thin", color="D9D9D9"),
    top=Side(style="thin", color="D9D9D9"),
    bottom=Side(style="thin", color="D9D9D9"),
)

# Canonical field order for record dictionary
FIELD_ORDER = (
    "document_type", "bank", "customer", "customer_address",
    "beneficiary", "details", "charges", "total_debited",
)


def log(msg: str) -> None:
    """Print timestamped console log."""
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{now_str}] {msg}", flush=True)
