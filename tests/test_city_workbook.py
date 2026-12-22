import tempfile
import unittest
from pathlib import Path

import openpyxl

from engine.config import (
    CITY_LEGACY_SHEET_HEADERS,
    CITY_SHEET_COLUMN_LETTERS,
    CITY_SHEET_HEADERS,
    CITY_USD_EQUIVALENT_COLUMNS,
    MASTER_SHEET_NAME,
    STANDARD_CHARGE_NAMES,
)
from engine.excel_sync import record_to_sheet_row, sync_records_to_excel
from parsers.city import classify_city_advice


def sample_records():
    return [
        {
            "document_type": "IPLC BILL ACCEPTANCE",
            "sheet_name": "LC Acceptance",
            "bank_name": "CITY BANK PLC.",
            "bank_deduction_date": "2026-09-23",
            "unit_name": "TEST UNIT",
            "vendor_name": "TEST VENDOR",
            "lc_number": "000001",
            "lc_issue_date": "2026-06-25",
            "lc_value_usd": 1000.0,
            "conversion_rate": 123.55,
            "bill_value_usd": 500.0,
            "acceptance_commission_bdt": 100.0,
            "swift_charge_bdt": 20.0,
            "total_debited_bdt": 120.0,
            "details": {"lc_number": "000001", "bill_value": {"USD": 500.0}},
        },
        {
            "document_type": "LC AMENDMENT",
            "sheet_name": "LC Amendment",
            "bank_name": "CITY BANK PLC.",
            "bank_deduction_date": "2026-10-04",
            "unit_name": "TEST UNIT",
            "vendor_name": "TEST VENDOR",
            "details": {
                "lc_number": "000002",
                "lc_issue_date": "2026-08-03",
                "lc_value": {"USD": 1500.0, "BDT": 184950.0},
                "conversion_rate": 123.3,
                "no_of_amendment": 3,
                "value_increase": {"USD": 700.0},
                "value_decrease": {"USD": 0.0},
                "new_shipment_date": "2026-10-15",
                "new_expiry_date": "2026-10-25",
                "commission_on_amendment": 200.0,
                "swift_charge": 50.0,
            },
            "charges": [],
        },
        {
            "document_type": "IWLC ISSUANCE",
            "sheet_name": "IWLC Issuance",
            "bank_name": "CITY BANK PLC.",
            "bank_deduction_date": "2026-10-04",
            "unit_name": "TEST UNIT",
            "vendor_name": "TEST VENDOR",
            "details": {
                "iwlc_number": "000003",
                "iwlc_value": {"USD": 1500.0, "BDT": 184950.0},
                "conversion_rate": 123.3,
                "contract_registration_fee": 500.0,
                "certificate_charge": 250.0,
            },
        },
        {
            "document_type": "IWLC AMENDMENT",
            "sheet_name": "IWLC Amendment",
            "bank_name": "CITY BANK PLC.",
            "bank_deduction_date": "2026-12-10",
            "unit_name": "TEST UNIT",
            "vendor_name": "TEST VENDOR",
            "details": {
                "iwlc_number": "000006",
                "lc_issue_date": "2026-11-12",
                "iwlc_value": {"USD": 2000.0, "BDT": 246600.0},
                "conversion_rate": 123.3,
                "no_of_amendment": 4,
                "value_increase": {"USD": 500.0},
                "value_decrease": {"USD": 0.0},
                "new_shipment_date": "2027-01-31",
                "new_expiry_date": "2027-02-21",
                "contract_registration_fee": 500.0,
                "certificate_charge": 250.0,
            },
        },
        {
            "document_type": "LC ISSUANCE",
            "sheet_name": "LC Issuance",
            "bank_name": "CITY BANK PLC.",
            "bank_deduction_date": "2026-10-05",
            "unit_name": "TEST UNIT",
            "vendor_name": "TEST VENDOR",
            "details": {
                "lc_number": "000004",
                "lc_issue_date": "2026-10-05",
                "lc_value": {"USD": 2000.0, "BDT": 246600.0},
                "conversion_rate": 123.3,
            },
            "charges": [
                {"description": "LC Commission", "standard_name": "LC opening commission", "currency": "BDT", "amount": 1000.0},
                {"description": "SWIFT Charge LC", "standard_name": "SWIFT Charge", "currency": "BDT", "amount": 500.0},
            ],
            "total_debited": {"currency": "BDT", "amount": 1500.0},
        },
        {
            "document_type": "SHIPPING GUARANTEE",
            "sheet_name": "Shipping Guarantee",
            "bank_name": "CITY BANK PLC.",
            "bank_deduction_date": "2026-10-06",
            "unit_name": "TEST UNIT",
            "vendor_name": "TEST VENDOR",
            "details": {
                "lc_number": "000005",
                "lc_issue_date": "2026-09-01",
                "lc_value": {"USD": 2000.0},
                "bill_value": {"USD": 1000.0},
                "conversion_rate": 123.3,
            },
            "charges": [
                {"description": "SHGT Charge", "standard_name": "Shipping guarantee charge", "currency": "BDT", "amount": 1500.0},
            ],
            "total_debited": {"currency": "BDT", "amount": 1500.0},
        },
        {
            "document_type": "EXPORT PROCEEDS REALIZATION ADVICE",
            "sheet_name": "Export Proceeds Realization",
            "bank_name": "CITY BANK PLC.",
            "bank_deduction_date": "2026-11-19",
            "unit_name": "TEST UNIT",
            "vendor_name": "TEST BUYER",
            "details": {
                "lc_number": "000007",
                "bill_value": {"USD": 16793.54},
                "conversion_rate": 123.6,
            },
            "charges": [
                {"description": "AIT (0.83% of Proceed)", "standard_name": "AIT", "currency": "BDT", "amount": 17197.70},
                {"description": "Commission on Export Bills", "standard_name": "Export bill commission", "currency": "BDT", "amount": 500.0},
            ],
            "total_debited": {"currency": "BDT", "amount": 17697.70},
        },
    ]


class CityAdviceWorkbookTests(unittest.TestCase):
    def test_classifies_from_document_headers(self):
        self.assertEqual(
            classify_city_advice("LC AMENDMENT", {}, []),
            "LC Amendment",
        )
        self.assertEqual(
            classify_city_advice(None, {"iwlc_value": {"USD": 1}}, []),
            "IWLC Issuance",
        )
        self.assertEqual(
            classify_city_advice(
                None,
                {"bill_value": {"USD": 1}, "acceptance_commission": 1},
                [],
            ),
            "LC Acceptance",
        )
        self.assertIsNone(classify_city_advice("OTHER ADVICE", {}, []))

    def test_calculates_only_total_debited_as_usd_equivalent(self):
        acceptance, amendment, iwlc, iwlc_amd, issuance, shgt, export_real = sample_records()

        acceptance_row = record_to_sheet_row(acceptance)
        amendment_row = record_to_sheet_row(amendment)
        iwlc_row = record_to_sheet_row(iwlc)
        iwlc_amd_row = record_to_sheet_row(iwlc_amd)
        issuance_row = record_to_sheet_row(issuance)
        shgt_row = record_to_sheet_row(shgt)
        export_real_row = record_to_sheet_row(export_real)

        self.assertEqual(acceptance_row["Advice Type"], "LC Acceptance")
        self.assertIsNone(acceptance_row["No of Amendment"])
        self.assertIsNone(acceptance_row["LC Value (BDT)"])
        self.assertEqual(acceptance_row["Total Debited (USD Equivalent)"], 0.97)
        self.assertEqual(amendment_row["Advice Type"], "LC Amendment")
        self.assertIsNone(amendment_row["Bill Value (USD)"])
        self.assertEqual(amendment_row["Total Debited (USD Equivalent)"], 2.03)
        self.assertEqual(iwlc_row["Advice Type"], "IWLC Issuance")
        self.assertEqual(iwlc_row["LC Number"], "000003")
        self.assertIsNone(iwlc_row["LC Issue Date"])
        self.assertEqual(iwlc_row["Total Debited (USD Equivalent)"], 6.08)
        self.assertEqual(iwlc_amd_row["Advice Type"], "IWLC Amendment")
        self.assertEqual(iwlc_amd_row["Total Debited (USD Equivalent)"], 6.08)
        # Missing LC Issuance charges default to 0.0 and carry no "(BDT)" suffix
        self.assertEqual(issuance_row["LC opening commission"], 1000.0)
        self.assertEqual(issuance_row["SWIFT Charge"], 500.0)
        self.assertEqual(issuance_row["Stationery charge"], 0.0)
        self.assertEqual(issuance_row["IMP charge"], 0.0)
        self.assertEqual(issuance_row["Stamp duty"], 0.0)
        self.assertEqual(issuance_row["Total Debited (USD Equivalent)"], 12.17)
        self.assertEqual(shgt_row["Shipping guarantee charge"], 1500.0)
        self.assertEqual(shgt_row["Total Debited (USD Equivalent)"], 12.17)
        self.assertEqual(export_real_row["Advice Type"], "Export Proceeds Realization")
        self.assertEqual(export_real_row["AIT"], 17197.70)
        self.assertEqual(export_real_row["Export bill commission"], 500.0)
        self.assertEqual(export_real_row["Postage charge"], 0.0)
        self.assertEqual(export_real_row["Total Debited (USD Equivalent)"], 143.19)
        # No (BDT) suffix on charge columns and no individual charge USD Equivalent columns
        self.assertNotIn("Acceptance commission (BDT)", acceptance_row)
        self.assertNotIn("Acceptance commission (USD Equivalent)", acceptance_row)
        self.assertNotIn("LC Value (USD Equivalent)", amendment_row)

    def test_only_total_debited_has_a_usd_equivalent(self):
        self.assertEqual(
            CITY_USD_EQUIVALENT_COLUMNS[MASTER_SHEET_NAME],
            {"Total Debited (USD Equivalent)": ("Total Debited", "Conversion Rate")},
        )
        for name in STANDARD_CHARGE_NAMES:
            self.assertIn(name, CITY_SHEET_HEADERS[MASTER_SHEET_NAME])
            self.assertNotIn(f"{name} (BDT)", CITY_SHEET_HEADERS[MASTER_SHEET_NAME])

    def test_adds_and_deduplicates_all_advice_types(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / "summary.xlsx"
            records = sample_records()
            self.assertEqual(sync_records_to_excel(records, target), (7, 0))
            self.assertEqual(sync_records_to_excel(records, target), (0, 7))

            wb = openpyxl.load_workbook(target, data_only=False)
            self.assertEqual(wb.sheetnames, [MASTER_SHEET_NAME])
            ws = wb[MASTER_SHEET_NAME]
            headers = CITY_SHEET_HEADERS[MASTER_SHEET_NAME]
            self.assertEqual(ws.max_column, len(headers))
            self.assertEqual(
                [ws.cell(1, col).value for col in range(1, len(headers) + 1)],
                headers,
            )
            self.assertEqual(ws.max_row, 8)
            self.assertEqual(ws["A2"].value, "LC Acceptance")
            self.assertEqual(ws["F2"].value, "000001")
            self.assertIsNone(ws["L2"].value)  # No of Amendment empty for LC Acceptance
            self.assertEqual(ws["A3"].value, "LC Amendment")
            self.assertEqual(ws["A4"].value, "IWLC Issuance")
            self.assertEqual(ws["A5"].value, "IWLC Amendment")
            self.assertEqual(ws["A6"].value, "LC Issuance")
            self.assertEqual(ws["A7"].value, "Shipping Guarantee")
            self.assertEqual(ws["A8"].value, "Export Proceeds Realization")
            total_col = CITY_SHEET_COLUMN_LETTERS[MASTER_SHEET_NAME]["Total Debited"]
            usd_col = CITY_SHEET_COLUMN_LETTERS[MASTER_SHEET_NAME]["Total Debited (USD Equivalent)"]
            rate_col = CITY_SHEET_COLUMN_LETTERS[MASTER_SHEET_NAME]["Conversion Rate"]
            self.assertEqual(ws[f"{total_col}2"].value, "=SUM(R2:AE2)")
            self.assertEqual(
                ws[f"{usd_col}2"].value,
                f'=IF(OR({total_col}2="",{rate_col}2=""),"",IFERROR(ROUND({total_col}2/{rate_col}2,2),""))',
            )
            wb.close()

    def test_migrates_previous_charge_template_without_losing_rows(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / "old_charges.xlsx"
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = MASTER_SHEET_NAME
            new_charges = {"Export bill commission", "AIT", "Central fund for RMG", "Postage charge"}
            old_headers = [
                h for h in CITY_SHEET_HEADERS[MASTER_SHEET_NAME]
                if h not in new_charges | {"Currency"}
            ]
            for col, h in enumerate(old_headers, 1):
                ws.cell(1, col, h)
            ws.cell(2, 1, "LC Acceptance")
            ws.cell(2, 2, "CITY BANK PLC.")
            ws.cell(2, 3, "2026-09-23")
            ws.cell(2, 6, "PREV-LC-1")
            ws.cell(2, old_headers.index("LC opening commission") + 1, 75.0)
            ws.cell(2, 9, 123.55)
            ws.cell(2, 11, 500.0)
            ws.cell(2, old_headers.index("Total Debited") + 1, "=SUM(Q2:Z2)")
            ws.cell(
                2,
                old_headers.index("Total Debited (USD Equivalent)") + 1,
                '=IF(OR(AB2="",I2=""),"",IFERROR(ROUND(AB2/I2,2),""))',
            )
            wb.save(target)
            wb.close()

            sync_records_to_excel([], target)
            wb = openpyxl.load_workbook(target, data_only=False)
            ws = wb[MASTER_SHEET_NAME]
            headers = [ws.cell(1, c).value for c in range(1, ws.max_column + 1)]
            self.assertEqual(headers, CITY_SHEET_HEADERS[MASTER_SHEET_NAME])
            self.assertEqual(ws["F2"].value, "PREV-LC-1")
            self.assertEqual(ws["R2"].value, 75.0)  # Existing LC opening commission remains in its column.
            self.assertIsNone(ws["Q2"].value)  # Historical currency is unknown when no source record is supplied.
            self.assertEqual(ws[f'{CITY_SHEET_COLUMN_LETTERS[MASTER_SHEET_NAME]["AIT"]}2'].value, 0.0)
            total_col = CITY_SHEET_COLUMN_LETTERS[MASTER_SHEET_NAME]["Total Debited"]
            usd_col = CITY_SHEET_COLUMN_LETTERS[MASTER_SHEET_NAME]["Total Debited (USD Equivalent)"]
            self.assertEqual(ws[f"{total_col}2"].value, "=SUM(R2:AE2)")
            self.assertEqual(
                ws[f"{usd_col}2"].value,
                f'=IF(OR({total_col}2="",I2=""),"",IFERROR(ROUND({total_col}2/I2,2),""))',
            )
            wb.close()

    def test_migration_backfills_new_columns_from_matching_records(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / "old_intake.xlsx"
            record = sample_records()[0]
            record["currency"] = "USD"
            record["details"]["standardized_charges"] = {
                "Export bill commission": 18.5,
                "AIT": 2.0,
            }
            row = record_to_sheet_row(record)
            missing_headers = {
                "Currency",
                "Export bill commission",
                "AIT",
                "Central fund for RMG",
                "Postage charge",
            }
            old_headers = [
                header for header in CITY_SHEET_HEADERS[MASTER_SHEET_NAME]
                if header not in missing_headers
            ]
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = MASTER_SHEET_NAME
            for column, header in enumerate(old_headers, 1):
                ws.cell(1, column, header)
                ws.cell(2, column, row.get(header))
            ws.cell(2, old_headers.index("Total Debited") + 1, "=SUM(Q2:Z2)")
            ws.cell(
                2,
                old_headers.index("Total Debited (USD Equivalent)") + 1,
                '=IF(OR(AB2="",I2=""),"",IFERROR(ROUND(AB2/I2,2),""))',
            )
            wb.save(target)
            wb.close()

            sync_records_to_excel([record], target)
            wb = openpyxl.load_workbook(target, data_only=False)
            ws = wb[MASTER_SHEET_NAME]
            self.assertEqual(ws["Q2"].value, "USD")
            self.assertEqual(
                ws[f'{CITY_SHEET_COLUMN_LETTERS[MASTER_SHEET_NAME]["LC opening commission"]}2'].value,
                0.0,
            )
            self.assertEqual(
                ws[f'{CITY_SHEET_COLUMN_LETTERS[MASTER_SHEET_NAME]["Export bill commission"]}2'].value,
                18.5,
            )
            self.assertEqual(ws[f'{CITY_SHEET_COLUMN_LETTERS[MASTER_SHEET_NAME]["AIT"]}2'].value, 2.0)
            total_col = CITY_SHEET_COLUMN_LETTERS[MASTER_SHEET_NAME]["Total Debited"]
            usd_col = CITY_SHEET_COLUMN_LETTERS[MASTER_SHEET_NAME]["Total Debited (USD Equivalent)"]
            self.assertEqual(ws[f"{total_col}2"].value, "=SUM(R2:AE2)")
            self.assertEqual(
                ws[f"{usd_col}2"].value,
                f'=IF(OR({total_col}2="",I2=""),"",IFERROR(ROUND({total_col}2/I2,2),""))',
            )
            wb.close()

    def test_migrates_existing_sheet_without_losing_columns(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / "summary.xlsx"
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = MASTER_SHEET_NAME
            for col, header in enumerate(CITY_LEGACY_SHEET_HEADERS[MASTER_SHEET_NAME], 1):
                ws.cell(1, col, header)
            ws.cell(2, 1, "LC Acceptance")
            ws.cell(2, 2, "CITY BANK PLC.")
            ws.cell(2, 3, "2026-01-01")
            ws.cell(2, 6, "LEGACY-001")
            ws.cell(2, 11, 100.0)
            wb.save(target)
            wb.close()

            sync_records_to_excel(sample_records(), target)
            wb = openpyxl.load_workbook(target, data_only=False)
            self.assertEqual(wb.sheetnames, [MASTER_SHEET_NAME])
            self.assertEqual(wb[MASTER_SHEET_NAME]["F2"].value, "LEGACY-001")
            self.assertEqual(wb[MASTER_SHEET_NAME].max_column, len(CITY_SHEET_HEADERS[MASTER_SHEET_NAME]))
            total_col = CITY_SHEET_COLUMN_LETTERS[MASTER_SHEET_NAME]["Total Debited"]
            usd_col = CITY_SHEET_COLUMN_LETTERS[MASTER_SHEET_NAME]["Total Debited (USD Equivalent)"]
            rate_col = CITY_SHEET_COLUMN_LETTERS[MASTER_SHEET_NAME]["Conversion Rate"]
            self.assertEqual(
                wb[MASTER_SHEET_NAME][f"{usd_col}2"].value,
                f'=IF(OR({total_col}2="",{rate_col}2=""),"",IFERROR(ROUND({total_col}2/{rate_col}2,2),""))',
            )
            wb.close()

    def test_rejects_modified_headers_without_removing_columns(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / "summary.xlsx"
            records = sample_records()
            sync_records_to_excel(records, target)
            wb = openpyxl.load_workbook(target)
            wb[MASTER_SHEET_NAME]["A1"] = "Unexpected Header"
            wb.save(target)
            wb.close()

            with self.assertRaises(ValueError):
                sync_records_to_excel([], target)

            wb = openpyxl.load_workbook(target, read_only=True)
            self.assertEqual(
                wb[MASTER_SHEET_NAME].max_column,
                len(CITY_SHEET_HEADERS[MASTER_SHEET_NAME]),
            )
            self.assertEqual(wb[MASTER_SHEET_NAME]["A1"].value, "Unexpected Header")
            wb.close()


if __name__ == "__main__":
    unittest.main()
