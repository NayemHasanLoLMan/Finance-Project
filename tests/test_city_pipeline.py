"""Unit tests for the City Bank trade advice pipeline."""

import tempfile
import unittest
from pathlib import Path

import openpyxl

from app import _resolve_workbook_formulas, parse_multipart_form
from engine.config import (
    CITY_LEGACY_SHEET_HEADERS,
    CITY_SHEET_HEADERS,
    MASTER_SHEET_NAME,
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
                ws = wb[MASTER_SHEET_NAME]
                headers = [cell.value for cell in ws[1]]
                self.assertEqual(headers, CITY_SHEET_HEADERS[MASTER_SHEET_NAME])
                row_values = [cell.value for cell in ws[2]]
                row_dict = dict(zip(headers, row_values))
                resolved = _resolve_workbook_formulas(MASTER_SHEET_NAME, row_dict, 2)
                self.assertEqual(resolved["Advice Type"], "LC Acceptance")
                self.assertAlmostEqual(resolved["Total Debited"], 17517.20, places=2)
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
        row_data = record_to_sheet_row(rec, MASTER_SHEET_NAME)

        with tempfile.TemporaryDirectory() as tmpdir:
            excel_path = Path(tmpdir) / "Legacy.xlsx"
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = MASTER_SHEET_NAME
            legacy_headers = CITY_LEGACY_SHEET_HEADERS[MASTER_SHEET_NAME]
            ws.append(legacy_headers)
            ws.append([row_data[h] for h in legacy_headers])
            wb.save(excel_path)
            wb.close()

            added, skipped = sync_records_to_excel([rec], excel_path=excel_path)
            self.assertEqual((added, skipped), (0, 1))

            wb2 = openpyxl.load_workbook(excel_path, data_only=False)
            try:
                migrated_headers = [c.value for c in wb2[MASTER_SHEET_NAME][1]]
                self.assertEqual(migrated_headers, CITY_SHEET_HEADERS[MASTER_SHEET_NAME])
            finally:
                wb2.close()

    def test_excel_highlights_flagged_issue_cells_and_comments(self) -> None:
        rec = parse_city_advice(SAMPLE_AMENDMENT_TEXT)
        assert rec is not None
        analysis = analyze_city_record(rec)
        self.assertIn("LC Value (BDT)", analysis["flagged_fields"])
        self.assertNotIn("Conversion Rate", analysis["flagged_fields"])
        self.assertNotIn("LC Value (USD)", analysis["flagged_fields"])

        with tempfile.TemporaryDirectory() as tmpdir:
            excel_path = Path(tmpdir) / "Highlighted.xlsx"
            sync_records_to_excel([rec], excel_path=excel_path)

            wb = openpyxl.load_workbook(excel_path, data_only=False)
            try:
                ws = wb[MASTER_SHEET_NAME]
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

    def test_standard_charge_normalization_and_zero_defaults(self) -> None:
        lc_issuance_text = """
CITY BANK PLC.
Date: 10-OCT-2026
TRANSACTION ADVICE - LC ISSUANCE
GREEN TEXTILE LIMITED
Plot # 12, Gazipur
Beneficiary : ALPHA FABRICS LTD
LC Number : 075126099001
LC Issue Date : 10-OCT-2026
LC Value : USD 10,000.00 / BDT 1,233,000.00
Conversion Rate : 123.30
CHARGE DETAILS
LC Commission BDT 3,500.00
SWIFT Charge LC BDT 1,000.00
Stamp Charge (TSD) BDT 300.00
Total Debited:1103483349001 BDT 4,800.00
"""
        rec = parse_city_advice(lc_issuance_text)
        self.assertIsNotNone(rec)
        assert rec is not None
        self.assertEqual(rec["sheet_name"], "LC Issuance")
        self.assertEqual(rec["lc_number"], "075126099001")
        self.assertEqual(rec["bank_deduction_date"], "2026-10-10")
        self.assertEqual(rec["lc_issue_date"], "2026-10-10")
        self.assertEqual(rec["details"]["lc_value"], {"USD": 10000.0, "BDT": 1233000.0})
        self.assertEqual(rec["conversion_rate"], 123.3)
        std = rec["details"]["standardized_charges"]
        self.assertEqual(std["LC opening commission"], 3500.0)
        self.assertEqual(std["SWIFT Charge"], 1000.0)
        self.assertEqual(std["Stationery charge"], 0.0)
        self.assertEqual(std["IMP charge"], 0.0)
        self.assertEqual(std["Stamp duty"], 300.0)
        self.assertEqual(std["Acceptance commission"], 0.0)
        analysis = analyze_city_record(rec)
        self.assertEqual(analysis["status"], "verified")
        self.assertEqual(analysis["validation_result"], "PASS")

        shgt_text = """
CITY BANK PLC.
Date: 11-OCT-2026
TRANSACTION ADVICE - SHIPPING GUARANTEE
GREEN TEXTILE LIMITED
Beneficiary : ALPHA FABRICS LTD
LC Number : 075126099001
LC Issue Date : 10-OCT-2026
LC Value : USD 10,000.00
Bill Value : USD 4,000.00
Conversion Rate : 123.30
CHARGE DETAILS
SHGT Charge BDT 1,500.00
Total Debited:1103483349001 BDT 1,500.00
"""
        shgt = parse_city_advice(shgt_text)
        self.assertIsNotNone(shgt)
        assert shgt is not None
        self.assertEqual(shgt["sheet_name"], "Shipping Guarantee")
        self.assertEqual(shgt["lc_number"], "075126099001")
        self.assertEqual(shgt["bank_deduction_date"], "2026-10-11")
        self.assertEqual(shgt["bill_value_usd"], 4000.0)
        self.assertEqual(shgt["charges"][0]["standard_name"], "Shipping guarantee charge")
        self.assertEqual(shgt["details"]["standardized_charges"]["Shipping guarantee charge"], 1500.0)
        shgt_analysis = analyze_city_record(shgt)
        self.assertEqual(shgt_analysis["status"], "verified")
        self.assertEqual(shgt_analysis["validation_result"], "PASS")

    def test_usd_epz_lc_issuance_and_shipping_guarantee_extraction(self) -> None:
        usd_lc_issue = """
City Bank PLC.
Trade Services Division.
TRANSACTION ADVICE – IPLC ISSUANCE
EPIC GARMENTS MANUFACTURING 14-12-2026
CO. LTD. FAC-(UNIT-1,3,4,5,6)
PLOT-11-22, 26-34, ADAMJEE EPZ,
BENEFICIARY : ARTHANARI LOOM CENTRE
LC Number 4400191826250347 Conversion Rate 1
LC Value USD 382,570.32 LC Value USD 382570.32
CHARGE DETAILS
LC Commission USD 382.57
SWIFT Charge LC USD 4.01
LC Application Form USD 0.40
IMP Charge USD 0.40
Total Debited:1913483355001 USD 387.38
"""
        rec = parse_city_advice(usd_lc_issue)
        assert rec is not None
        self.assertEqual(rec["sheet_name"], "LC Issuance")
        self.assertEqual(rec["unit_name"], "EPIC GARMENTS MANUFACTURING CO. LTD. FAC-(UNIT-1,3,4,5,6)")
        self.assertEqual(rec["bank_deduction_date"], "2026-12-14")
        self.assertEqual(rec["lc_issue_date"], "2026-12-14")
        self.assertEqual(rec["currency"], "USD")
        self.assertEqual(rec["total_debited"]["account"], "1913483355001")
        self.assertEqual(rec["total_debited"]["amount"], 387.38)
        std = rec["details"]["standardized_charges"]
        self.assertEqual(std["LC opening commission"], 382.57)
        self.assertEqual(std["SWIFT Charge"], 4.01)
        self.assertEqual(std["Stationery charge"], 0.40)
        self.assertEqual(std["IMP charge"], 0.40)
        self.assertEqual(std["Stamp duty"], 0.0)
        self.assertEqual(analyze_city_record(rec)["validation_result"], "PASS")

        usd_sg = """
City Bank PLC.
Trade Services Division.
TRANSACTION ADVICE – SHIPPING GUARANTEE ISSUANCE
EPIC GARMENTS MANUFACTURING CO. LTD 20-12-2026
BENEFICIARY : CHANGZHOU WUJIN DAYUAN YARN DYED
LC Number 4400191826250278 SG Number 191826250278SG01
LC Issue Date 2026-12-20 SG Issue Date 2026-12-20
LC Value USD 52,767.42 SG Value USD 8,460.00
CHARGE DETAILS
SHGT Charge USD 4.00
Total Debited:1913483355003 USD 4.00
"""
        sg = parse_city_advice(usd_sg)
        assert sg is not None
        self.assertEqual(sg["sheet_name"], "Shipping Guarantee")
        self.assertEqual(sg["currency"], "USD")
        self.assertEqual(sg["conversion_rate"], 1.0)
        self.assertEqual(sg["bill_value_usd"], 8460.0)
        self.assertEqual(sg["details"]["sg_number"], "191826250278SG01")
        self.assertEqual(sg["total_debited"]["account"], "1913483355003")
        self.assertEqual(sg["total_debited"]["amount"], 4.0)
        self.assertEqual(sg["details"]["standardized_charges"]["Shipping guarantee charge"], 4.0)
        self.assertEqual(analyze_city_record(sg)["validation_result"], "PASS")

    def test_in_place_legacy_charge_header_migration(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / "LegacyHeaders.xlsx"
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = MASTER_SHEET_NAME
            legacy_map = {
                "Acceptance commission": "Acceptance commission (BDT)",
                "SWIFT Charge": "SWIFT Charge (BDT)",
                "Total Debited": "Total Debited (BDT)",
            }
            old_headers = [legacy_map.get(h, h) for h in CITY_SHEET_HEADERS[MASTER_SHEET_NAME]]
            for col, h in enumerate(old_headers, 1):
                ws.cell(1, col, h)
            ws.cell(2, 1, "LC Acceptance")
            ws.cell(2, 2, "CITY BANK PLC.")
            ws.cell(2, 3, "2026-09-23")
            ws.cell(2, 6, "OLD-LC-1")
            ws.cell(2, 11, 500.0)
            wb.save(target)
            wb.close()

            sync_records_to_excel([], target)
            wb = openpyxl.load_workbook(target, data_only=False)
            headers = [
                wb[MASTER_SHEET_NAME].cell(1, c).value
                for c in range(1, len(CITY_SHEET_HEADERS[MASTER_SHEET_NAME]) + 1)
            ]
            self.assertEqual(headers, CITY_SHEET_HEADERS[MASTER_SHEET_NAME])
            self.assertEqual(wb[MASTER_SHEET_NAME]["F2"].value, "OLD-LC-1")
            wb.close()

    def test_export_proceeds_realization_bdt_usd_and_bank_restriction(self) -> None:
        bdt_text = """
Export Proceeds Realization Advice
Date : 2026-11-19
COSMOPOLITAN INDUSTRIES PVT. LTD
KHEJUR BAGAN, BARA ASHULIA,
SAVAR, DHAKA-1341, BANGLADESH.
Customer ID: CB3483358
Bill No. 186FDBCL2602534 Buyer EPIC GARMENTS
MANUFACTURING
Bill Date 2026-10-25 NOSTRO Name COSMOPOLITAN INDUSTRIES
PVT. LTD
USD 16,793.54
Bill Amount NOSTRO Value Date 2026-11-19
Settlement Amount USD 16,793.54 Realization Amount USD 16,763.54
LC/ Contract No. 4400191826270283 Foreign Bank Charges & USD 30.00
Deductions
Advice No. 186ELC2605961 Realization Date 2026-11-19
Group Reference GR2630480
Our Charges and Deductions
Item CCY & Amount Exchange Settled Amount
Rate
AIT (0.83% of Proceed) USD 139.14 123.6 BDT 17,197.70
Central Fund for RMG (0.03% of Proceed)
USD 5.03 123.6 BDT 621.71
Postage Charge (Local)
BDT 100.00 1 BDT 100.00
Commission on Export Bills BDT 500.00 1 BDT 500.00
Total
BDT 18,419.41
Charges have been deducted from your operative account no. 1103483358001
"""
        rec_bdt = parse_city_advice(bdt_text)
        self.assertIsNotNone(rec_bdt)
        assert rec_bdt is not None
        self.assertEqual(rec_bdt["sheet_name"], "Export Proceeds Realization")
        self.assertEqual(rec_bdt["unit_name"], "COSMOPOLITAN INDUSTRIES PVT. LTD")
        self.assertEqual(rec_bdt["vendor_name"], "EPIC GARMENTS MANUFACTURING")
        self.assertEqual(rec_bdt["lc_number"], "4400191826270283")
        self.assertEqual(rec_bdt["bill_value_usd"], 16793.54)
        self.assertEqual(rec_bdt["conversion_rate"], 123.6)
        self.assertEqual(rec_bdt["currency"], "BDT")
        self.assertEqual(rec_bdt["total_debited"]["account"], "1103483358001")
        self.assertEqual(rec_bdt["total_debited"]["amount"], 18419.41)
        std = rec_bdt["details"]["standardized_charges"]
        self.assertEqual(std["AIT"], 17197.70)
        self.assertEqual(std["Central fund for RMG"], 621.71)
        self.assertEqual(std["Postage charge"], 100.00)
        self.assertEqual(std["Export bill commission"], 500.00)
        self.assertEqual(analyze_city_record(rec_bdt)["validation_result"], "PASS")

        usd_text = """
Export Proceeds Realization Advice
Date : 2026-11-02
EPIC GARMENTS MANUFACTURING
CO. LTD. FAC-(UNIT-1,3,4,5,6)
PLOT-11-22, 26-34, ADAMJEE EPZ,
Customer ID: CB3483355
Bill No. 999FDBCN2601517 Buyer EPIC DESIGNERS LTD (HONG
KONG)
Bill Date 2026-11-02 NOSTRO Name BWFB-MASHREQ BANK - USD
Bill Amount USD 112,328.00 NOSTRO Value Date
2026-11-02
USD 112,328.00 USD 112,287.03
Settlement Amount Realization Amount
LC/ Contract No. EGU2/CITY/HK/042/26 Foreign Bank Charges & USD 40.97
Deductions
Advice No. 999CON2600311 Realization Date 2026-11-02
Group Reference GR2629535
Our Charges and Deductions
Item CCY & Amount Exchange Settled Amount
Rate
Commission on Export Bills
USD 4.05 1 USD 4.05
AIT (0.83% of Proceed) USD 931.98 1 USD 931.98
Total
USD 936.03
Charges have been deducted from your operative account no. 1913483355002
"""
        rec_usd = parse_city_advice(usd_text)
        self.assertIsNotNone(rec_usd)
        assert rec_usd is not None
        self.assertEqual(rec_usd["sheet_name"], "Export Proceeds Realization")
        self.assertEqual(rec_usd["unit_name"], "EPIC GARMENTS MANUFACTURING CO. LTD. FAC-(UNIT-1,3,4,5,6)")
        self.assertEqual(rec_usd["vendor_name"], "EPIC DESIGNERS LTD (HONG KONG)")
        self.assertEqual(rec_usd["lc_number"], "EGU2/CITY/HK/042/26")
        self.assertEqual(rec_usd["bill_value_usd"], 112328.00)
        self.assertEqual(rec_usd["conversion_rate"], 1.0)
        self.assertEqual(rec_usd["currency"], "USD")
        self.assertEqual(rec_usd["total_debited"]["amount"], 936.03)
        self.assertEqual(analyze_city_record(rec_usd)["validation_result"], "PASS")

        # Non-City Bank Export Proceeds Realization Advice must be ignored
        non_city = bdt_text.replace("CB3483358", "EB9999999")
        self.assertIsNone(parse_city_advice(non_city))


if __name__ == "__main__":
    unittest.main()
