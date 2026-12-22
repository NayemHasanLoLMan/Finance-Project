"""Synchronize all City Bank trade advices into one unified master sheet."""

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import openpyxl
from openpyxl.cell.cell import Cell
from openpyxl.comments import Comment
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from engine.config import (
    ADVICE_TYPES,
    ALIGN_CENTER,
    ALIGN_HEADER,
    BORDER_THIN,
    CITY_DOCUMENT_KEYS,
    CITY_LEGACY_SHEET_HEADERS,
    CITY_SHEET_COLUMNS,
    CITY_SHEET_HEADERS,
    CITY_USD_EQUIVALENT_COLUMNS,
    FILL_HEADER,
    FMT_CURRENCY,
    FMT_DATE,
    FMT_RATE,
    FMT_TEXT,
    FONT_DATA,
    FONT_HEADER,
    LEGACY_HEADER_RENAMES,
    MASTER_SHEET_NAME,
    STANDARD_CHARGE_NAMES,
    TARGET_EXCEL,
    log,
    total_debited_formula,
)
from engine.utils import parse_date
from engine.validation import analyze_city_record, extract_sheet_charge_components
from parsers.city import classify_city_advice

FILL_REVIEW_ROW_YELLOW = PatternFill(start_color="FFEB9C", end_color="FFEB9C", fill_type="solid")
FILL_REVIEW_CELL_RED = PatternFill(start_color="FFC7CE", end_color="FFC7CE", fill_type="solid")
FONT_REVIEW_CELL_RED = Font(name="Arial", size=11, bold=True, color="9C0006")

_CURRENCY_HEADERS = set(STANDARD_CHARGE_NAMES) | {"Total Debited"}


def _apply_review_highlights(
    ws: openpyxl.worksheet.worksheet.Worksheet,
    row_index: int,
    columns: Dict[str, int],
    record: Dict[str, Any],
) -> bool:
    """Highlight the entire flagged row yellow and targeted issue cells red with comments."""
    analysis = analyze_city_record(record)
    needs_review = analysis["status"] == "needs_review" and bool(analysis["issue_details"])

    changed = False
    field_messages: Dict[str, List[str]] = {}
    if needs_review:
        for detail in analysis["issue_details"]:
            message = detail.get("message", "")
            for field in detail.get("fields") or []:
                if field in columns:
                    field_messages.setdefault(field, [])
                    if message and message not in field_messages[field]:
                        field_messages[field].append(message)

    for field, col_idx in columns.items():
        cell = ws.cell(row_index, col_idx)
        if not needs_review:
            if cell.fill.fill_type == "solid" and cell.fill.start_color.rgb in (
                FILL_REVIEW_ROW_YELLOW.start_color.rgb,
                FILL_REVIEW_CELL_RED.start_color.rgb,
                "00FFF2CC",
                "00FCE4D6",
            ):
                cell.fill = PatternFill(fill_type=None)
                cell.font = FONT_DATA
                changed = True
            if cell.comment is not None and cell.comment.author == "Epic Advice Monitor":
                cell.comment = None
                changed = True
            continue

        if field in field_messages:
            note_text = "\n".join(field_messages[field])
            if cell.fill.start_color.rgb != FILL_REVIEW_CELL_RED.start_color.rgb or cell.fill.fill_type != "solid":
                cell.fill = FILL_REVIEW_CELL_RED
                changed = True
            if (
                not cell.font.bold
                or cell.font.color is None
                or cell.font.color.rgb != FONT_REVIEW_CELL_RED.color.rgb
            ):
                cell.font = FONT_REVIEW_CELL_RED
                changed = True
            if cell.comment is None or cell.comment.text != note_text:
                comment = Comment(note_text, "Epic Advice Monitor")
                comment.width = 320
                comment.height = 80
                cell.comment = comment
                changed = True
        else:
            if cell.fill.start_color.rgb != FILL_REVIEW_ROW_YELLOW.start_color.rgb or cell.fill.fill_type != "solid":
                cell.fill = FILL_REVIEW_ROW_YELLOW
                changed = True
            if cell.font.bold or (cell.font.color is not None and cell.font.color.rgb == FONT_REVIEW_CELL_RED.color.rgb):
                cell.font = FONT_DATA
                changed = True
            if cell.comment is not None and cell.comment.author == "Epic Advice Monitor":
                cell.comment = None
                changed = True

    return changed


def last_data_row(sheet: openpyxl.worksheet.worksheet.Worksheet) -> int:
    """Find the last row containing values or formulas."""
    row = sheet.max_row
    while row > 1 and all(cell.value in (None, "") for cell in sheet[row]):
        row -= 1
    return row


def _create_sheet(wb: openpyxl.Workbook, sheet_name: str = MASTER_SHEET_NAME) -> None:
    ws = wb.create_sheet(sheet_name)
    for column, (letter, header, width) in enumerate(CITY_SHEET_COLUMNS[sheet_name], 1):
        cell = ws.cell(1, column, header)
        cell.font = FONT_HEADER
        cell.fill = FILL_HEADER
        cell.alignment = ALIGN_HEADER
        cell.border = BORDER_THIN
        ws.column_dimensions[letter].width = width
    ws.row_dimensions[1].height = 28.0
    ws.freeze_panes = "A2"


def create_acceptance_workbook(excel_path: Path) -> openpyxl.Workbook:
    """Create the single-sheet City Bank master workbook."""
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for sheet_name in CITY_SHEET_COLUMNS:
        _create_sheet(wb, sheet_name)
    return wb


def validate_template_headers(
    sheet: openpyxl.worksheet.worksheet.Worksheet, sheet_name: str = MASTER_SHEET_NAME
) -> None:
    """Reject header changes instead of adding, deleting, or reordering columns."""
    headers = [
        cell.value
        for cell in sheet[1]
        if cell.value is not None and str(cell.value).strip()
    ]
    if headers != CITY_SHEET_HEADERS[sheet_name]:
        raise ValueError(f"Headers in '{sheet_name}' do not match the workbook template.")


def convert_bdt_to_usd(amount: Any, conversion_rate: Any) -> Optional[float]:
    if amount in (None, "") or conversion_rate in (None, ""):
        return None
    try:
        bdt = Decimal(str(amount))
        rate = Decimal(str(conversion_rate))
    except InvalidOperation as exc:
        raise ValueError("BDT amount and conversion rate must be numeric.") from exc
    if not bdt.is_finite() or not rate.is_finite() or rate <= 0:
        raise ValueError("BDT amount must be finite and conversion rate must be positive.")
    return float((bdt / rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _usd_formula(
    sheet_name: str,
    header: str,
    columns: Dict[str, int],
    row_index: int,
) -> str:
    bdt_header, rate_header = CITY_USD_EQUIVALENT_COLUMNS[sheet_name][header]
    bdt_cell = f"{get_column_letter(columns[bdt_header])}{row_index}"
    rate_cell = f"{get_column_letter(columns[rate_header])}{row_index}"
    return f'=IF(OR({bdt_cell}="",{rate_cell}=""),"",IFERROR(ROUND({bdt_cell}/{rate_cell},2),""))'


def _write_usd_formula(cell: Cell, formula: str) -> None:
    cell.font = FONT_DATA
    cell.alignment = ALIGN_CENTER
    cell.border = BORDER_THIN
    cell.value = formula
    cell.number_format = FMT_CURRENCY


def _migrate_legacy_header_names(
    sheet: openpyxl.worksheet.worksheet.Worksheet,
    sheet_name: str,
) -> bool:
    """Rename legacy charge headers in place (e.g. removing ' (BDT)' suffix)."""
    header_cells = [
        (idx, cell)
        for idx, cell in enumerate(sheet[1], 1)
        if cell.value is not None and str(cell.value).strip()
    ]
    raw_headers = [cell.value for _, cell in header_cells]
    mapped_headers = [LEGACY_HEADER_RENAMES.get(val, val) for val in raw_headers]
    if mapped_headers == raw_headers:
        return False
    if mapped_headers not in (
        CITY_SHEET_HEADERS[sheet_name],
        CITY_LEGACY_SHEET_HEADERS[sheet_name],
    ):
        return False
    for (_, cell), new_header in zip(header_cells, mapped_headers):
        if cell.value != new_header:
            cell.value = new_header
    return True


def _migrate_missing_charge_columns(
    sheet: openpyxl.worksheet.worksheet.Worksheet,
    sheet_name: str,
    records: Optional[List[Dict[str, Any]]] = None,
) -> bool:
    """Insert known missing template columns without moving existing values out of their fields."""
    headers = [
        cell.value
        for cell in sheet[1]
        if cell.value is not None and str(cell.value).strip()
    ]
    header_positions = [
        index
        for index, cell in enumerate(sheet[1], 1)
        if cell.value is not None and str(cell.value).strip()
    ]
    if header_positions != list(range(1, len(headers) + 1)):
        return False

    for target_headers in (CITY_SHEET_HEADERS[sheet_name], CITY_LEGACY_SHEET_HEADERS[sheet_name]):
        if headers == target_headers:
            return False
        missing = [
            (index, header)
            for index, header in enumerate(target_headers, 1)
            if header not in headers
        ]
        allowed_missing_headers = set(STANDARD_CHARGE_NAMES) | {"Currency"}
        if not missing or not all(header in allowed_missing_headers for _, header in missing):
            continue
        missing_names = {header for _, header in missing}
        if [header for header in target_headers if header not in missing_names] != headers:
            continue

        record_rows: Dict[Tuple[str, ...], Dict[str, Any]] = {}
        for record in records or []:
            if _advice_type_for_record(record) is None:
                continue
            row = record_to_sheet_row(record, sheet_name)
            record_rows[_fingerprint(sheet_name, row)] = row

        # Insert from left to right so earlier insertions account for later template indices.
        for index, _header in missing:
            sheet.insert_cols(index, amount=1)

        width_by_header = {h: w for _, h, w in CITY_SHEET_COLUMNS[sheet_name]}
        for idx, header in enumerate(target_headers, 1):
            cell = sheet.cell(1, idx)
            if cell.value != header:
                cell.value = header
                cell.font = FONT_HEADER
                cell.fill = FILL_HEADER
                cell.alignment = ALIGN_HEADER
                cell.border = BORDER_THIN
            sheet.column_dimensions[get_column_letter(idx)].width = width_by_header[header]
        sheet.row_dimensions[1].height = 28.0

        columns = {header: idx for idx, header in enumerate(target_headers, 1)}
        for row_index in range(2, last_data_row(sheet) + 1):
            row_fill = sheet.cell(row_index, 1).fill
            copy_fill = (
                PatternFill(
                    start_color=row_fill.start_color.rgb,
                    end_color=row_fill.end_color.rgb,
                    fill_type=row_fill.fill_type,
                )
                if row_fill and row_fill.fill_type == "solid"
                else None
            )
            row = {header: sheet.cell(row_index, col).value for header, col in columns.items()}
            row_data = record_rows.get(_fingerprint(sheet_name, row), {})
            for column_index, header in missing:
                new_cell = sheet.cell(row_index, column_index)
                default_value = row_data.get(header)
                if header in STANDARD_CHARGE_NAMES and default_value is None:
                    default_value = 0.0
                _write_cell(new_cell, header, default_value)
                if copy_fill is not None:
                    new_cell.fill = copy_fill
            tot_cell = sheet.cell(row_index, columns["Total Debited"])
            if isinstance(tot_cell.value, str) and tot_cell.value.startswith("="):
                tot_cell.value = total_debited_formula(sheet_name, columns, row_index)
            for usd_header in CITY_USD_EQUIVALENT_COLUMNS[sheet_name]:
                if usd_header in columns:
                    usd_cell = sheet.cell(row_index, columns[usd_header])
                    if isinstance(usd_cell.value, str) and usd_cell.value.startswith("="):
                        usd_cell.value = _usd_formula(sheet_name, usd_header, columns, row_index)
        return True
    return False


def _migrate_usd_equivalent_columns(
    sheet: openpyxl.worksheet.worksheet.Worksheet,
    sheet_name: str,
) -> bool:
    headers = [
        cell.value
        for cell in sheet[1]
        if cell.value is not None and str(cell.value).strip()
    ]
    if headers != CITY_LEGACY_SHEET_HEADERS[sheet_name]:
        return False

    legacy_column_count = len(headers)
    if sheet.max_column > legacy_column_count:
        extra_values = [
            cell.value
            for row in sheet.iter_rows(min_col=legacy_column_count + 1)
            for cell in row
            if cell.value not in (None, "")
        ]
        if extra_values:
            raise ValueError(
                f"Cannot add USD equivalent columns to '{sheet_name}': "
                "unexpected data exists beyond the legacy template."
            )

    conversion_headers = list(CITY_USD_EQUIVALENT_COLUMNS[sheet_name])
    template_columns = CITY_SHEET_COLUMNS[sheet_name]
    for column_index, header in enumerate(conversion_headers, legacy_column_count + 1):
        cell = sheet.cell(1, column_index, header)
        cell.font = FONT_HEADER
        cell.fill = FILL_HEADER
        cell.alignment = ALIGN_HEADER
        cell.border = BORDER_THIN
        sheet.column_dimensions[template_columns[column_index - 1][0]].width = (
            template_columns[column_index - 1][2]
        )
    sheet.row_dimensions[1].height = 28.0

    columns = {
        header: index
        for index, header in enumerate(CITY_SHEET_HEADERS[sheet_name], 1)
    }
    for row_index in range(2, last_data_row(sheet) + 1):
        for header in conversion_headers:
            cell = sheet.cell(row_index, columns[header])
            _write_usd_formula(
                cell,
                _usd_formula(sheet_name, header, columns, row_index),
            )
    return True


def _first_value(*values: Any) -> Any:
    return next((value for value in values if value is not None and value != ""), None)


def _advice_type_for_record(record: Dict[str, Any]) -> Optional[str]:
    advice_type = record.get("advice_type") or record.get("sheet_name")
    if advice_type in ADVICE_TYPES:
        return advice_type
    return classify_city_advice(
        record.get("document_type"),
        record.get("details") or {},
        record.get("charges") or [],
    )


def record_to_sheet_row(
    record: Dict[str, Any], sheet_name: str = MASTER_SHEET_NAME
) -> Dict[str, Any]:
    """Map any City Bank advice record into the unified single-sheet row.

    Missing non-charge data fields are kept empty (None); missing standard
    charge values default to 0.0 so Total Debited always sums cleanly.
    """
    details = record.get("details") or {}
    bank = record.get("bank") or {}
    lc_value = details.get("lc_value") or {}
    iwlc_value = details.get("iwlc_value") or {}
    increases = details.get("value_increase") or {}
    decreases = details.get("value_decrease") or {}
    bill_value = details.get("bill_value") or {}

    advice_type = (
        sheet_name if sheet_name in ADVICE_TYPES else _advice_type_for_record(record)
    )
    charge_components = extract_sheet_charge_components(record)
    charge_columns = {name: amount for name, amount in charge_components}

    total = record.get("total_debited") or {}
    charge_currency = _first_value(record.get("currency"), total.get("currency"), "BDT")

    row: Dict[str, Any] = {
        "Advice Type": advice_type,
        "Bank Name": _first_value(record.get("bank_name"), bank.get("name"), "CITY BANK PLC."),
        "Bank Deduction Date": _first_value(record.get("bank_deduction_date"), bank.get("date")),
        "Unit Name": _first_value(record.get("unit_name"), record.get("customer")),
        "Vendor Name": _first_value(record.get("vendor_name"), record.get("beneficiary")),
        "LC Number": _first_value(details.get("lc_number"), details.get("iwlc_number"), record.get("lc_number")),
        "LC Issue Date": _first_value(record.get("lc_issue_date"), details.get("lc_issue_date")),
        "LC Value (USD)": _first_value(record.get("lc_value_usd"), lc_value.get("USD"), iwlc_value.get("USD")),
        "Conversion Rate": _first_value(record.get("conversion_rate"), details.get("conversion_rate")),
        "LC Value (BDT)": _first_value(lc_value.get("BDT"), iwlc_value.get("BDT")),
        "Bill Value (USD)": _first_value(record.get("bill_value_usd"), bill_value.get("USD")),
        "No of Amendment": details.get("no_of_amendment"),
        "Value Increase (USD)": increases.get("USD"),
        "Value Decrease (USD)": decreases.get("USD"),
        "New Shipment Date": details.get("new_shipment_date"),
        "New Expiry Date": details.get("new_expiry_date"),
        "Currency": charge_currency,
        **charge_columns,
    }

    total_amount = _first_value(record.get("total_debited_bdt"), total.get("amount"))
    if total_amount is None:
        total_amount = round(sum(amount for _, amount in charge_components), 2)
    row["Total Debited"] = total_amount

    row = {header: row.get(header) for header in CITY_SHEET_HEADERS[MASTER_SHEET_NAME]}
    for usd_header, (bdt_header, rate_header) in CITY_USD_EQUIVALENT_COLUMNS[MASTER_SHEET_NAME].items():
        row[usd_header] = convert_bdt_to_usd(row.get(bdt_header), row.get(rate_header))
    return row


def _normalize_key(value: Any, header: str) -> str:
    if value is None:
        return ""
    if "Date" in header:
        parsed = parse_date(value)
        return parsed.strftime("%Y-%m-%d") if parsed else str(value).strip()
    if header.endswith("(USD)") or header.endswith("(BDT)") or header in _CURRENCY_HEADERS:
        try:
            return f"{float(value):.2f}"
        except (TypeError, ValueError):
            pass
    return str(value).strip().upper()


def _fingerprint(sheet_name: str, row: Dict[str, Any]) -> Tuple[str, ...]:
    return tuple(
        _normalize_key(row.get(header), header)
        for header in CITY_DOCUMENT_KEYS[sheet_name]
    )


def _write_cell(cell: Cell, header: str, value: Any) -> None:
    cell.font = FONT_DATA
    cell.alignment = ALIGN_CENTER
    cell.border = BORDER_THIN

    if value is None or value == "":
        cell.value = None
        return

    if "Date" in header:
        cell.value = parse_date(value)
        if cell.value:
            cell.number_format = FMT_DATE
    elif header == "LC Number":
        cell.value = str(value)
        cell.number_format = FMT_TEXT
    elif header == "Conversion Rate":
        cell.value = float(value)
        cell.number_format = FMT_RATE
    elif header == "No of Amendment":
        cell.value = int(value)
        cell.number_format = "0"
    elif "USD" in header or "BDT" in header or header in _CURRENCY_HEADERS:
        cell.value = float(value)
        cell.number_format = FMT_CURRENCY
    else:
        cell.value = value


def sync_records_to_excel(
    records: List[Dict[str, Any]],
    excel_path: Optional[Path] = None,
) -> Tuple[int, int]:
    """Append all City Bank records into the single master Excel sheet."""
    target = Path(excel_path or TARGET_EXCEL)
    target.parent.mkdir(parents=True, exist_ok=True)

    if target.exists():
        wb = openpyxl.load_workbook(target)
        dirty = False
    else:
        log(f"Creating City Bank summary workbook at '{target}'")
        wb = create_acceptance_workbook(target)
        dirty = True

    try:
        sheet_name = MASTER_SHEET_NAME
        if sheet_name not in wb.sheetnames:
            _create_sheet(wb, sheet_name)
            dirty = True
        else:
            if _migrate_legacy_header_names(wb[sheet_name], sheet_name):
                dirty = True
            if _migrate_missing_charge_columns(wb[sheet_name], sheet_name, records):
                dirty = True
            if _migrate_usd_equivalent_columns(wb[sheet_name], sheet_name):
                dirty = True
        validate_template_headers(wb[sheet_name], sheet_name)

        ws = wb[sheet_name]
        headers = CITY_SHEET_HEADERS[sheet_name]
        columns = {header: index for index, header in enumerate(headers, 1)}
        next_row = last_data_row(ws)
        existing_rows: Dict[Tuple[str, ...], int] = {}

        for row_index in range(2, next_row + 1):
            row = {header: ws.cell(row_index, col).value for header, col in columns.items()}
            if row.get("LC Number"):
                existing_rows[_fingerprint(sheet_name, row)] = row_index

        added = skipped = 0
        for record in records:
            advice_type = _advice_type_for_record(record)
            if advice_type is None:
                log(f"[SKIPPED] Unclassified City Bank advice: {record.get('document_type', 'unknown')}")
                continue

            row = record_to_sheet_row(record, sheet_name)
            if not row.get("LC Number"):
                log(f"[SKIPPED] {record.get('document_type', 'Advice')} has no LC Number")
                continue

            key = _fingerprint(sheet_name, row)
            if key in existing_rows:
                if _apply_review_highlights(ws, existing_rows[key], columns, record):
                    dirty = True
                skipped += 1
                continue

            next_row += 1
            ws.row_dimensions[next_row].height = 20.0

            for header in headers:
                cell = ws.cell(next_row, columns[header])
                if header == "Total Debited":
                    cell.font = FONT_DATA
                    cell.alignment = ALIGN_CENTER
                    cell.border = BORDER_THIN
                    cell.value = total_debited_formula(sheet_name, columns, next_row)
                    cell.number_format = FMT_CURRENCY
                elif header in CITY_USD_EQUIVALENT_COLUMNS[sheet_name]:
                    _write_usd_formula(
                        cell,
                        _usd_formula(sheet_name, header, columns, next_row),
                    )
                else:
                    _write_cell(cell, header, row.get(header))

            _apply_review_highlights(ws, next_row, columns, record)
            existing_rows[key] = next_row
            added += 1
            dirty = True

        if dirty:
            wb.calculation.fullCalcOnLoad = True
            wb.calculation.forceFullCalc = True
            wb.calculation.calcMode = "auto"
            temp_path = target.with_name(f"{target.stem}.tmp{target.suffix}")
            try:
                wb.save(temp_path)
                temp_path.replace(target)
            finally:
                temp_path.unlink(missing_ok=True)
    finally:
        wb.close()

    return added, skipped
