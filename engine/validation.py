"""Internal consistency checks for extracted City Bank advice records."""

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Dict, List, Optional

from engine.config import CITY_SHEET_HEADERS, CITY_TOTAL_COMPONENTS
from engine.utils import parse_date
from parsers.city import classify_city_advice

_TOLERANCE = 0.01


def _first_value(*values: Any) -> Any:
    return next((value for value in values if value is not None and value != ""), None)


def _charge_amount(record: Dict[str, Any], label: str) -> Any:
    details = record.get("details") or {}
    if details.get(label) is not None:
        return details[label]
    for charge in record.get("charges") or []:
        if str(charge.get("description", "")).strip().casefold() == label.casefold():
            return charge.get("amount")
    return None


def _extract_charge_components(record: Dict[str, Any], sheet_name: str) -> tuple:
    """Return the two sheet charge values without creating a circular import."""
    details = record.get("details") or {}
    if sheet_name == "LC Acceptance":
        return (
            _first_value(
                record.get("acceptance_commission_bdt"),
                details.get("acceptance_commission"),
                _charge_amount(record, "Acceptance Commission"),
            ),
            _first_value(
                record.get("swift_charge_bdt"),
                details.get("swift_charge"),
                _charge_amount(record, "SWIFT Charge Import Bills"),
            ),
        )
    if sheet_name == "LC Amendment":
        return (
            _first_value(
                details.get("commission_on_amendment"),
                _charge_amount(record, "Commission on Amendment"),
            ),
            _first_value(
                details.get("swift_charge"),
                _charge_amount(record, "SWIFT Charge LC Amendment"),
            ),
        )
    if sheet_name == "IWLC Issuance":
        return (
            _first_value(
                details.get("contract_registration_fee"),
                _charge_amount(record, "Contract Registration Fee"),
            ),
            _first_value(
                details.get("certificate_charge"),
                _charge_amount(record, "Certificate Charge"),
            ),
        )
    return (None, None)


def analyze_city_record(record: Dict[str, Any]) -> Dict[str, Any]:
    """Check extracted values and return issues alongside exact affected sheet columns."""
    issue_details: List[Dict[str, Any]] = []
    details = record.get("details") or {}
    review_note = details.get("review_notes") or record.get("review_notes")

    sheet_name = record.get("sheet_name")
    if sheet_name not in CITY_SHEET_HEADERS:
        sheet_name = classify_city_advice(
            record.get("document_type"), details, record.get("charges") or []
        )

    if sheet_name not in CITY_SHEET_HEADERS:
        issue_details.append({
            "category": "classification",
            "message": "Advice type could not be classified for validation.",
            "fields": [],
        })
    else:
        first_charge, second_charge = CITY_TOTAL_COMPONENTS[sheet_name]
        charge_values = _extract_charge_components(record, sheet_name)
        total_data = record.get("total_debited") or {}
        total = _first_value(record.get("total_debited_bdt"), total_data.get("amount"))
        total_fields = ["Total Debited (BDT)", "Total Debited (USD Equivalent)"]

        # Check for negative charge or total values
        for header, value in (
            (first_charge, charge_values[0]),
            (second_charge, charge_values[1]),
            ("Total Debited (BDT)", total),
        ):
            if value is not None:
                try:
                    if Decimal(str(value)) < 0:
                        issue_details.append({
                            "category": "total_debited",
                            "message": f"{header}: negative amount ({value}) is invalid.",
                            "fields": [header],
                        })
                except (InvalidOperation, TypeError, ValueError):
                    pass

        # Detect any extra charge lines in record["charges"] not mapped to the two template columns
        raw_charges = record.get("charges") or []
        if raw_charges and all(v is not None for v in charge_values):
            try:
                mapped_sum = sum(Decimal(str(v)) for v in charge_values)
                raw_sum = sum(Decimal(str(c.get("amount", 0))) for c in raw_charges)
                if abs(raw_sum - mapped_sum) > Decimal(str(_TOLERANCE)):
                    extra_labels = [
                        str(c.get("description", "Unknown")).strip()
                        for c in raw_charges
                        if str(c.get("description", "")).strip().casefold()
                        not in {
                            first_charge.replace(" (BDT)", "").casefold(),
                            second_charge.replace(" (BDT)", "").casefold(),
                        }
                    ]
                    extra_note = f" ({', '.join(extra_labels)})" if extra_labels else ""
                    issue_details.append({
                        "category": "total_debited",
                        "message": (
                            f"Unmapped charges detected{extra_note}: all listed charges sum to "
                            f"BDT {raw_sum:,.2f} vs template columns BDT {mapped_sum:,.2f}."
                        ),
                        "fields": total_fields,
                    })
            except (InvalidOperation, TypeError, ValueError):
                pass

        if total_data.get("source") == "charge_sum":
            issue_details.append({
                "category": "total_debited",
                "message": "Total Debited: not printed; value was calculated from listed charges.",
                "fields": ["Total Debited (BDT)", "Total Debited (USD Equivalent)"],
            })
        if any(value is None for value in charge_values) or total is None:
            missing = [
                header for header, value in zip((first_charge, second_charge), charge_values)
                if value is None
            ]
            if total is None:
                missing.append("Total Debited (BDT)")
            issue_details.append({
                "category": "total_debited",
                "message": (
                    "Total Debited check unavailable; missing "
                    + ", ".join(missing)
                    + "."
                ),
                "fields": missing,
            })
        else:
            try:
                charges_total = sum(Decimal(str(value)) for value in charge_values)
                printed_total = Decimal(str(total))
                difference = printed_total - charges_total
                if abs(difference) > Decimal(str(_TOLERANCE)):
                    issue_details.append({
                        "category": "total_debited",
                        "message": (
                            f"Total Debited: expected BDT {charges_total:,.2f}; "
                            f"document BDT {printed_total:,.2f}; "
                            f"mismatch {difference:+,.2f} BDT."
                        ),
                        "fields": total_fields,
                    })
            except (InvalidOperation, TypeError, ValueError):
                issue_details.append({
                    "category": "total_debited",
                    "message": "Total Debited check failed: amount is not numeric.",
                    "fields": total_fields,
                })

        conversion_values: Optional[tuple] = None
        fx_value_fields: List[str] = []
        if sheet_name == "LC Amendment":
            lc_value = details.get("lc_value") or {}
            conversion_values = (lc_value.get("USD"), lc_value.get("BDT"))
            fx_value_fields = ["LC Value (BDT)", "LC Value (USD Equivalent)"]
        elif sheet_name == "IWLC Issuance":
            iwlc_value = details.get("iwlc_value") or details.get("lc_value") or {}
            conversion_values = (iwlc_value.get("USD"), iwlc_value.get("BDT"))
            fx_value_fields = ["IWLC Value (BDT)", "IWLC Value (USD Equivalent)"]

        rate = _first_value(details.get("conversion_rate"), record.get("conversion_rate"))
        fx_mismatch_detected = False
        if rate is not None and not (conversion_values and all(value is not None for value in conversion_values)):
            try:
                parsed_rate = Decimal(str(rate))
                if not parsed_rate.is_finite() or parsed_rate <= 0:
                    raise ValueError("Rate must be positive.")
            except (InvalidOperation, TypeError, ValueError):
                issue_details.append({
                    "category": "fx_conversion",
                    "message": "Conversion Rate is invalid or non-positive.",
                    "fields": ["Conversion Rate"],
                })

        if conversion_values and all(value is not None for value in conversion_values) and rate is not None:
            try:
                usd_value, bdt_value = (Decimal(str(value)) for value in conversion_values)
                conversion_rate = Decimal(str(rate))
                if (
                    not usd_value.is_finite()
                    or not bdt_value.is_finite()
                    or not conversion_rate.is_finite()
                    or conversion_rate <= 0
                ):
                    raise ValueError("Conversion values must be finite and the rate positive.")
                expected_bdt = (usd_value * conversion_rate).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
                difference = (bdt_value - expected_bdt).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
                if abs(difference) > Decimal(str(_TOLERANCE)):
                    fx_mismatch_detected = True
                    value_label = "LC Value" if sheet_name == "LC Amendment" else "IWLC Value"
                    issue_details.append({
                        "category": "fx_conversion",
                        "message": (
                            f"{value_label}: expected BDT {expected_bdt:,.2f}; "
                            f"document BDT {bdt_value:,.2f}; "
                            f"mismatch {difference:+,.2f} BDT."
                        ),
                        "fields": fx_value_fields,
                    })
            except (InvalidOperation, TypeError, ValueError):
                fx_mismatch_detected = True
                issue_details.append({
                    "category": "fx_conversion",
                    "message": "Currency conversion check failed: amount or rate is invalid.",
                    "fields": fx_value_fields + ["Conversion Rate"],
                })

        # LC Acceptance: Bill Value should not exceed LC Value
        if sheet_name == "LC Acceptance":
            lc_usd = _first_value((details.get("lc_value") or {}).get("USD"), record.get("lc_value_usd"))
            bill_usd = _first_value((details.get("bill_value") or {}).get("USD"), record.get("bill_value_usd"))
            if lc_usd is not None and bill_usd is not None:
                try:
                    lc_dec = Decimal(str(lc_usd))
                    bill_dec = Decimal(str(bill_usd))
                    if bill_dec > lc_dec + Decimal(str(_TOLERANCE)):
                        issue_details.append({
                            "category": "value_check",
                            "message": (
                                f"Bill Value (USD {bill_dec:,.2f}) exceeds LC Value (USD {lc_dec:,.2f})."
                            ),
                            "fields": ["Bill Value (USD)"],
                        })
                except (InvalidOperation, TypeError, ValueError):
                    pass

        # Date consistency checks when dates are present
        bank = record.get("bank") or {}
        deduction_dt = parse_date(_first_value(record.get("bank_deduction_date"), bank.get("date")))
        issue_dt = parse_date(_first_value(record.get("lc_issue_date"), details.get("lc_issue_date")))
        if deduction_dt and issue_dt and issue_dt > deduction_dt:
            issue_details.append({
                "category": "date_check",
                "message": (
                    f"LC Issue Date ({issue_dt.strftime('%Y-%m-%d')}) is after "
                    f"Bank Deduction Date ({deduction_dt.strftime('%Y-%m-%d')})."
                ),
                "fields": ["LC Issue Date"],
            })

        if sheet_name == "LC Amendment":
            ship_dt = parse_date(details.get("new_shipment_date"))
            exp_dt = parse_date(details.get("new_expiry_date"))
            if ship_dt and exp_dt and ship_dt > exp_dt:
                issue_details.append({
                    "category": "date_check",
                    "message": (
                        f"New Shipment Date ({ship_dt.strftime('%Y-%m-%d')}) is after "
                        f"New Expiry Date ({exp_dt.strftime('%Y-%m-%d')})."
                    ),
                    "fields": ["New Shipment Date", "New Expiry Date"],
                })

    if review_note:
        note_str = str(review_note)
        is_duplicate_fx_note = (
            fx_mismatch_detected
            and "USD/BDT values do not reconcile" in note_str
        )
        if not is_duplicate_fx_note:
            fallback_fields = []
            if "USD/BDT" in note_str and sheet_name in ("LC Amendment", "IWLC Issuance"):
                prefix = "LC Value" if sheet_name == "LC Amendment" else "IWLC Value"
                fallback_fields = [f"{prefix} (BDT)", f"{prefix} (USD Equivalent)"]
            issue_details.append({
                "category": "review_note",
                "message": note_str,
                "fields": fallback_fields,
            })

    flagged_fields: List[str] = []
    seen_fields = set()
    for item in issue_details:
        for field in item["fields"]:
            if field not in seen_fields:
                seen_fields.add(field)
                flagged_fields.append(field)

    issues = [item["message"] for item in issue_details]
    return {
        "status": "needs_review" if issues else "verified",
        "issues": issues,
        "issue_details": issue_details,
        "flagged_fields": flagged_fields,
    }


def validate_city_record(record: Dict[str, Any]) -> Dict[str, Any]:
    """Check extracted values against arithmetic relationships printed in an advice."""
    result = analyze_city_record(record)
    return {
        "status": result["status"],
        "issues": result["issues"],
    }
