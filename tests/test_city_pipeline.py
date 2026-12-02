"""Unit tests for the City Bank trade advice pipeline."""

import tempfile
import unittest
from pathlib import Path

import openpyxl

from app import _resolve_workbook_formulas, parse_multipart_form
from engine.config import (
    CITY_LEGACY_SHEET_HEADERS,
    CITY_SHEET_HEADERS,
)
from engine.db import get_db_stats, query_advices, sync_to_db
from engine.excel_sync import (
    FILL_REVIEW_CELL_RED,
    FILL_REVIEW_ROW_YELLOW,
    convert_bdt_to_usd,
    record_to_sheet_row,
    sync_records_to_excel,
)
from engine.locking import try_process_lock
from engine.validation import analyze_city_record, validate_city_record
from parsers.city import classify_city_advice, parse_city_advice


SAMPLE_ACCEPTANCE_TEXT = """
City Bank PLC.
TRANSACTION ADVICE - IPLC BILL ACCEPTANCE
GREEN TEXTILE LIMITED 23-09-2026
NIJHURI, BARAID, 2 NO MEDURI, BHALUKA, MYMENSINGH
BENEFICIARY : SUZHOU HONGYANG TEXTILE AND DYEING
LC Number 075126061371 Bill Maturity Date 2026-12-16
LC Issue Date 2026-06-25 Tenor 90 Days
LC Value USD 4,533,623.04 Accpt Booked for USD 139,354.08
Conversion Rate 123.55 Bill ID 075126061371B07
Bill Value USD 139,354.08
CHARGE DETAILS
Acceptance Commission BDT 17,217.20
SWIFT Charge Import Bills BDT 300.00
Total Debited:1103483349001 BDT 17,517.20
"""

SAMPLE_AMENDMENT_TEXT = """
City Bank PLC.
TRANSACTION ADVICE - LC AMENDMENT
GREEN TEXTILE LIMITED 04-10-2026
NIJHURI, BARAID, 2 NO MEDURI, BHALUKA, MYMENSINGH, BANGLADESH
BENEFICIARY : SUZHOU HONGYANG TEXTILE AND DYEING
LC Number 075126061679
LC Issue Date 2026-08-03
LC Value USD 1,511,709.50
LC Value BDT 186,696,123.25
Conversion Rate 123.30
No of Amendment 3
Value Increase USD 733,690.08
New Shipment Date 2026-10-15
Value Decrease USD 0.00
New Expiry Date 2026-10-25
CHARGE DETAILS
Commission on Amendment BDT 90,463.99
SWIFT Charge LC Amendment BDT 500.00
Total Debited:1103483349001 BDT 90,963.99
"""

SAMPLE_IWLC_TEXT = """
City Bank PLC.
TRANSACTION ADVICE - IWLC ISSUANCE
GREEN TEXTILE LIMITED 04-10-2026
NIJHURI, BARAID, 2 NO MEDURI, BHALUKA, MYMENSINGH, BANGLADESH
BENEFICIARY : R.M. INTERLININGS LTD.
IWLC Number 075126320422
Conversion Rate 123.30
IWLC Value USD 1,501.76
IWLC Value BDT 185,167.01
CHARGE DETAILS
Contract Registration Fee BDT 500.00
Certificate Charge BDT 250.00
Total Debited:1103483349001 BDT 750.00
"""


class TestCityParser(unittest.TestCase):
    def test_parse_lc_acceptance_single_line_swift_charge(self) -> None:
        record = parse_city_advice(SAMPLE_ACCEPTANCE_TEXT)
        self.assertIsNotNone(record)
        assert record is not None
        self.assertEqual(record["sheet_name"], "LC Acceptance")
        self.assertEqual(record["lc_number"], "075126061371")
        self.assertEqual(record["acceptance_commission_bdt"], 17217.20)
        self.assertEqual(record["swift_charge_bdt"], 300.00)
        self.assertEqual(record["total_debited_bdt"], 17517.20)

    def test_parse_lc_amendment_and_detect_fx_conflict(self) -> None:
        record = parse_city_advice(SAMPLE_AMENDMENT_TEXT)
        self.assertIsNotNone(record)
        assert record is not None
        self.assertEqual(record["sheet_name"], "LC Amendment")
        self.assertEqual(record["details"]["no_of_amendment"], 3)
        self.assertEqual(record["details"]["swift_charge"], 500.00)

        check = validate_city_record(record)
        self.assertEqual(check["status"], "needs_review")
        self.assertEqual(len(check["issues"]), 1)
        self.assertIn("LC Value: expected BDT 186,393,781.35", check["issues"][0])

    def test_parse_iwlc_issuance_verified(self) -> None:
        record = parse_city_advice(SAMPLE_IWLC_TEXT)
        self.assertIsNotNone(record)
        assert record is not None
        self.assertEqual(record["sheet_name"], "IWLC Issuance")
        check = validate_city_record(record)
        self.assertEqual(check["status"], "verified")
        self.assertEqual(check["issues"], [])

    def test_skip_non_advice_statement(self) -> None:
        statement_text = "CITY BANK PLC.\nTRANSACTION ADVICE\nSTATEMENT ON DEMAND\nWITHDRAW DEPOSIT BALANCE"
        self.assertIsNone(parse_city_advice(statement_text))

    def test_classify_city_advice_by_content(self) -> None:
        self.assertEqual(
            classify_city_advice("IPLC BILL ACCEPTANCE", {}, []),
            "LC Acceptance",
        )
        self.assertEqual(
            classify_city_advice("LC AMENDMENT", {"no_of_amendment": 1}, []),
            "LC Amendment",
        )
        self.assertEqual(
            classify_city_advice("IWLC ISSUANCE", {}, []),
            "IWLC Issuance",
        )


class TestValidationAndExcelSync(unittest.TestCase):
    def test_duplicate_legacy_review_note_is_suppressed(self) -> None:
        record = parse_city_advice(SAMPLE_AMENDMENT_TEXT)
        assert record is not None
        record["details"]["review_notes"] = (
            "Source conflict: printed LC USD/BDT values do not reconcile at the printed conversion rate."
        )
        check = validate_city_record(record)
        self.assertEqual(check["status"], "needs_review")
        self.assertEqual(len(check["issues"]), 1)

    def test_sync_records_to_excel_routing_and_dedup(self) -> None:
        rec1 = parse_city_advice(SAMPLE_ACCEPTANCE_TEXT)
        rec2 = parse_city_advice(SAMPLE_AMENDMENT_TEXT)
        rec3 = parse_city_advice(SAMPLE_IWLC_TEXT)
        assert rec1 and rec2 and rec3
        records = [rec1, rec2, rec3]

        with tempfile.TemporaryDirectory() as tmpdir:
            excel_path = Path(tmpdir) / "Summary.xlsx"
            added, skipped = sync_records_to_excel(records, excel_path=excel_path)
            self.assertEqual((added, skipped), (3, 0))
            self.assertTrue(excel_path.exists())

            # Second sync should skip all 3 and not rewrite the file
            mtime_before = excel_path.stat().st_mtime
            added_again, skipped_again = sync_records_to_excel(records, excel_path=excel_path)
            self.assertEqual((added_again, skipped_again), (0, 3))
            self.assertEqual(excel_path.stat().st_mtime, mtime_before)

            # Verify formula resolution for dashboard API
            wb = openpyxl.load_workbook(excel_path, data_only=False)
            try:
                ws = wb["LC Acceptance"]
                headers = [cell.value for cell in ws[1]]
                self.assertEqual(headers, CITY_SHEET_HEADERS["LC Acceptance"])
                row_values = [cell.value for cell in ws[2]]
                row_dict = dict(zip(headers, row_values))
                resolved = _resolve_workbook_formulas("LC Acceptance", row_dict, 2)
                self.assertAlmostEqual(resolved["Total Debited (BDT)"], 17517.20, places=2)
                self.assertAlmostEqual(
                    resolved["Total Debited (USD Equivalent)"],
                    convert_bdt_to_usd(17517.20, 123.55),
                    places=2,
                )
            finally:
                wb.close()

    def test_legacy_workbook_migration(self) -> None:
        rec = parse_city_advice(SAMPLE_ACCEPTANCE_TEXT)
        assert rec is not None
        row_data = record_to_sheet_row(rec, "LC Acceptance")

        with tempfile.TemporaryDirectory() as tmpdir:
            excel_path = Path(tmpdir) / "Legacy.xlsx"
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = "LC Acceptance"
            legacy_headers = CITY_LEGACY_SHEET_HEADERS["LC Acceptance"]
            ws.append(legacy_headers)
            ws.append([row_data[h] for h in legacy_headers])
            wb.save(excel_path)
            wb.close()

            added, skipped = sync_records_to_excel([rec], excel_path=excel_path)
            self.assertEqual((added, skipped), (0, 1))

            wb2 = openpyxl.load_workbook(excel_path, data_only=False)
            try:
                migrated_headers = [c.value for c in wb2["LC Acceptance"][1]]
                self.assertEqual(migrated_headers, CITY_SHEET_HEADERS["LC Acceptance"])
            finally:
                wb2.close()

    def test_excel_highlights_flagged_issue_cells_and_comments(self) -> None:
        rec = parse_city_advice(SAMPLE_AMENDMENT_TEXT)
        assert rec is not None
        analysis = analyze_city_record(rec)
        self.assertIn("LC Value (BDT)", analysis["flagged_fields"])
        self.assertIn("LC Value (USD Equivalent)", analysis["flagged_fields"])
        self.assertNotIn("Conversion Rate", analysis["flagged_fields"])
        self.assertNotIn("LC Value (USD)", analysis["flagged_fields"])

        with tempfile.TemporaryDirectory() as tmpdir:
            excel_path = Path(tmpdir) / "Highlighted.xlsx"
            sync_records_to_excel([rec], excel_path=excel_path)

            wb = openpyxl.load_workbook(excel_path, data_only=False)
            try:
                ws = wb["LC Amendment"]
                headers = [c.value for c in ws[1]]
                bdt_col = headers.index("LC Value (BDT)") + 1
                rate_col = headers.index("Conversion Rate") + 1

                # Targeted issue column is red with bold text and comment
                cell = ws.cell(2, bdt_col)
                self.assertEqual(cell.fill.fill_type, "solid")
                self.assertEqual(cell.fill.start_color.rgb, FILL_REVIEW_CELL_RED.start_color.rgb)
                self.assertTrue(cell.font.bold)
                self.assertIsNotNone(cell.comment)
                self.assertIn("LC Value: expected BDT", cell.comment.text)

                # Non-targeted columns in the same flagged row are yellow
                rate_cell = ws.cell(2, rate_col)
                self.assertEqual(rate_cell.fill.fill_type, "solid")
                self.assertEqual(rate_cell.fill.start_color.rgb, FILL_REVIEW_ROW_YELLOW.start_color.rgb)
                self.assertFalse(rate_cell.font.bold)
            finally:
                wb.close()

            # Second pass should not rewrite the workbook
            mtime_before = excel_path.stat().st_mtime
            self.assertEqual(sync_records_to_excel([rec], excel_path=excel_path), (0, 1))
            self.assertEqual(excel_path.stat().st_mtime, mtime_before)

    def test_sqlite_db_sync_and_queries(self) -> None:
        rec1 = parse_city_advice(SAMPLE_ACCEPTANCE_TEXT)
        rec2 = parse_city_advice(SAMPLE_AMENDMENT_TEXT)
        assert rec1 and rec2
        registry = {
            "hash1": {
                "filename": "acc.pdf",
                "bank": "CITY",
                "status": "success",
                "document_type": rec1["document_type"],
                "sheet_name": "LC Acceptance",
                "timestamp": "2026-12-02T12:00:00",
            }
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "trade_advices.db"
            sync_to_db([rec1, rec2], registry, db_path=db_path)
            # Re-sync should be idempotent
            sync_to_db([rec1, rec2], registry, db_path=db_path)

            stats = get_db_stats(db_path=db_path)
            self.assertEqual(stats["total_advices"], 2)
            self.assertEqual(stats["by_status"].get("verified"), 1)
            self.assertEqual(stats["by_status"].get("needs_review"), 1)
            self.assertEqual(stats["total_issues"], 1)

            flagged = query_advices(validation_status="needs_review", db_path=db_path)
            self.assertEqual(len(flagged), 1)
            self.assertEqual(flagged[0]["lc_number"], "075126061679")

    def test_parse_multipart_single_and_bulk_pdf_upload(self) -> None:
        boundary = "----TestBoundary123"
        body = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="files"; filename="C:\\fakepath\\advice_1.pdf"\r\n'
            f"Content-Type: application/pdf\r\n\r\n"
            f"%PDF-1.4\nfirst\r\n"
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="files"; filename="advice_2.pdf"\r\n'
            f"Content-Type: application/pdf\r\n\r\n"
            f"%PDF-1.4\nsecond\r\n"
            f"--{boundary}--\r\n"
        ).encode("utf-8")
        fields, files = parse_multipart_form(body, f"multipart/form-data; boundary={boundary}")
        self.assertEqual(fields, {})
        self.assertEqual(len(files), 2)
        self.assertEqual(files[0][1], "advice_1.pdf")
        self.assertTrue(files[0][2].startswith(b"%PDF-1.4"))
        self.assertEqual(files[1][1], "advice_2.pdf")

    def test_validation_catches_extra_charges_dates_bill_exceeds_lc_and_none_total(self) -> None:
        # 1. Explicit total_debited_bdt=None should fall back to total_debited.amount
        rec_none = parse_city_advice(SAMPLE_IWLC_TEXT)
        assert rec_none is not None
        rec_none["total_debited_bdt"] = None
        self.assertEqual(analyze_city_record(rec_none)["status"], "verified")

        # 2. Extra unmapped charge line in CHARGE DETAILS is captured and flagged
        extra_text = SAMPLE_IWLC_TEXT.replace(
            "Total Debited:1103483349001 BDT 750.00",
            "VAT on Commission BDT 112.50\nTotal Debited:1103483349001 BDT 862.50",
        )
        rec_extra = parse_city_advice(extra_text)
        assert rec_extra is not None
        extra_analysis = analyze_city_record(rec_extra)
        self.assertEqual(extra_analysis["status"], "needs_review")
        self.assertTrue(any("Unmapped charges detected" in m for m in extra_analysis["issues"]))

        # 3. Bill Value > LC Value and LC Issue Date > Bank Deduction Date
        rec_acc = parse_city_advice(SAMPLE_ACCEPTANCE_TEXT)
        assert rec_acc is not None
        rec_acc["details"]["bill_value"]["USD"] = 5000000.00
        rec_acc["bill_value_usd"] = 5000000.00
        rec_acc["details"]["lc_issue_date"] = "2026-10-01"
        rec_acc["lc_issue_date"] = "2026-10-01"
        acc_analysis = analyze_city_record(rec_acc)
        self.assertIn("Bill Value (USD)", acc_analysis["flagged_fields"])
        self.assertIn("LC Issue Date", acc_analysis["flagged_fields"])

        # 4. New Shipment Date > New Expiry Date on LC Amendment
        rec_amd = parse_city_advice(SAMPLE_AMENDMENT_TEXT)
        assert rec_amd is not None
        rec_amd["details"]["new_shipment_date"] = "2026-11-01"
        rec_amd["details"]["new_expiry_date"] = "2026-10-25"
        amd_analysis = analyze_city_record(rec_amd)
        self.assertIn("New Shipment Date", amd_analysis["flagged_fields"])
        self.assertIn("New Expiry Date", amd_analysis["flagged_fields"])

    def test_process_lock_reentrancy_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            lock_file = Path(tmpdir) / ".pipeline.lock"
            with try_process_lock(lock_file) as first:
                self.assertTrue(first)
                with try_process_lock(lock_file) as second:
                    self.assertFalse(second)


if __name__ == "__main__":
    unittest.main()
