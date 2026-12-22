"""Internal consistency checks for extracted City Bank advice records."""

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Dict, List, Optional

from engine.config import (
    ADVICE_TYPES,
    STANDARD_CHARGE_NAMES,
    normalize_charge_name,
)
from engine.utils import parse_date
from parsers.city import classify_city_advice

_TOLERANCE = 0.01

# Legacy record/detail keys mapped to each standard charge name (for older JSON & test fixtures)
_LEGACY_CHARGE_KEYS: Dict[str, tuple] = {
    "LC opening commission": ("lc_opening_commission_bdt", "lc_opening_commission"),
    "LC amendment commission": ("commission_on_amendment_bdt", "commission_on_amendment"),
    "Acceptance commission": ("acceptance_commission_bdt", "acceptance_commission"),
    "SWIFT Charge": ("swift_charge_bdt", "swift_charge"),
    "Shipping guarantee charge": ("shipping_guarantee_charge_bdt", "shipping_guarantee_charge"),
    "Stationery charge": ("stationery_charge_bdt", "stationery_charge"),
    "IMP charge": ("imp_charge_bdt", "imp_charge"),
    "Stamp duty": ("stamp_duty_bdt", "stamp_duty"),
    "Contract registration fee": ("contract_registration_fee_bdt", "contract_registration_fee"),
    "Certificate charge": ("certificate_charge_bdt", "certificate_charge"),
}


def _first_value(*values: Any) -> Any:
    return next((value for value in values if value is not None and value != ""), None)


def extract_standard_charge_amount(record: Dict[str, Any], standard_name: str, default: float = 0.0) -> float:
    """Resolve a normalized charge amount from a record, defaulting unavailable charges to 0.0."""
    details = record.get("details") or {}
    std_map = details.get("standardized_charges") or {}
    for k, v in std_map.items():
        if str(k).strip().casefold() == standard_name.casefold() and v is not None:
            return float(v)

    for key in _LEGACY_CHARGE_KEYS.get(standard_name, ()):
        val = _first_value(record.get(key), details.get(key))
        if val is not None:
            return float(val)

    if details.get(standard_name) is not None:
        return float(details[standard_name])

    matched = [
        float(charge["amount"])
        for charge in (record.get("charges") or [])
        if charge.get("amount") is not None
        and normalize_charge_name(charge.get("standard_name") or charge.get("description", "")).casefold()
        == standard_name.casefold()
    ]
    if matched:
        return round(sum(matched), 2)

    return default


def extract_sheet_charge_components(record: Dict[str, Any], sheet_name: Optional[str] = None) -> List[tuple]:
    """Return [(standard_charge_name, amount_float), ...] for all 10 standard charges (0.0 if missing)."""
    return [
        (std_name, extract_standard_charge_amount(record, std_name, default=0.0))
        for std_name in STANDARD_CHARGE_NAMES
    ]


def analyze_city_record(record: Dict[str, Any]) -> Dict[str, Any]:
    """Check extracted values and return issues alongside exact affected sheet columns."""
    issue_details: List[Dict[str, Any]] = []
    details = record.get("details") or {}
    review_note = details.get("review_notes") or record.get("review_notes")

    advice_type = record.get("advice_type") or record.get("sheet_name")
    if advice_type not in ADVICE_TYPES:
        advice_type = classify_city_advice(
            record.get("document_type"), details, record.get("charges") or []
        )

    fx_mismatch_detected = False
    total_failed = False
    calculated_total_val: Optional[float] = None
    bank_total_val: Optional[float] = None
    difference_val: Optional[float] = None

    if advice_type not in ADVICE_TYPES:
        issue_details.append({
            "category": "classification",
            "message": "Advice type could not be classified for validation.",
            "fields": [],
        })
    else:
        charge_pairs = extract_sheet_charge_components(record)
        total_data = record.get("total_debited") or {}
        charge_currency = str(_first_value(record.get("currency"), total_data.get("currency"), "BDT")).upper()
        total = _first_value(record.get("total_debited_bdt"), total_data.get("amount"))
        total_fields = ["Total Debited", "Total Debited (USD Equivalent)"]

        # Check for negative charge or total values
        for header, value in charge_pairs + [("Total Debited", total)]:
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

        # Detect any extra charge lines in record["charges"] not mapped to the 10 standard charges
        raw_charges = record.get("charges") or []
        expected_std_names = {name.casefold() for name, _ in charge_pairs}
        if raw_charges:
            try:
                mapped_sum = sum((Decimal(str(v)) for _, v in charge_pairs), Decimal("0.00"))
                raw_sum = sum((Decimal(str(c.get("amount", 0))) for c in raw_charges), Decimal("0.00"))
                extra_labels = [
                    normalize_charge_name(c.get("standard_name") or c.get("description", "Unknown"))
                    for c in raw_charges
                    if normalize_charge_name(c.get("standard_name") or c.get("description", "")).casefold()
                    not in expected_std_names
                ]
                if extra_labels or abs(raw_sum - mapped_sum) > Decimal(str(_TOLERANCE)):
                    extra_note = f" ({', '.join(extra_labels)})" if extra_labels else ""
                    issue_details.append({
                        "category": "total_debited",
                        "message": (
                            f"Unmapped charges detected{extra_note}: all listed charges sum to "
                            f"{charge_currency} {raw_sum:,.2f} vs template columns {charge_currency} {mapped_sum:,.2f}."
                        ),
                        "fields": total_fields,
                    })
            except (InvalidOperation, TypeError, ValueError):
                pass

        if total_data.get("source") == "charge_sum":
            issue_details.append({
                "category": "total_debited",
                "message": "Total Debited: not printed; value was calculated from listed charges.",
                "fields": total_fields,
            })

        try:
            calculated_total_dec = sum(
                (Decimal(str(v)) for _, v in charge_pairs), Decimal("0.00")
            ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            calculated_total_val = float(calculated_total_dec)
        except (InvalidOperation, TypeError, ValueError):
            calculated_total_dec = None

        if total is None:
            issue_details.append({
                "category": "total_debited",
                "message": "Total Debited check unavailable; missing Total Debited (REVIEW).",
                "fields": ["Total Debited"],
            })
        else:
            try:
                calculated_total = calculated_total_dec if calculated_total_dec is not None else sum(
                    (Decimal(str(v)) for _, v in charge_pairs), Decimal("0.00")
                )
                bank_total = Decimal(str(total)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                difference = (calculated_total - bank_total).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                bank_total_val = float(bank_total)
                difference_val = float(difference)
                if difference != Decimal("0.00"):
                    total_failed = True
                    issue_details.append({
                        "category": "total_debited",
                        "message": (
                            f"Total Debited: calculated {charge_currency} {calculated_total:,.2f}; "
                            f"bank total {charge_currency} {bank_total:,.2f}; "
                            f"difference {difference:+,.2f} {charge_currency} (FAIL)."
                        ),
                        "fields": total_fields,
                    })
            except (InvalidOperation, TypeError, ValueError):
                issue_details.append({
                    "category": "total_debited",
                    "message": "Total Debited check failed: amount is not numeric (REVIEW).",
                    "fields": total_fields,
                })

        conversion_values: Optional[tuple] = None
        fx_value_fields: List[str] = ["LC Value (BDT)"]
        if advice_type in ("LC Amendment", "LC Issuance"):
            lc_value = details.get("lc_value") or {}
            conversion_values = (lc_value.get("USD"), lc_value.get("BDT"))
        elif advice_type in ("IWLC Issuance", "IWLC Amendment"):
            iwlc_value = details.get("iwlc_value") or details.get("lc_value") or {}
            conversion_values = (iwlc_value.get("USD"), iwlc_value.get("BDT"))

        rate = _first_value(details.get("conversion_rate"), record.get("conversion_rate"))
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
                    value_label = "IWLC Value" if advice_type in ("IWLC Issuance", "IWLC Amendment") else "LC Value"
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

        # LC Acceptance & Shipping Guarantee: Bill Value should not exceed LC Value
        if advice_type in ("LC Acceptance", "Shipping Guarantee"):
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

        if advice_type in ("LC Amendment", "IWLC Amendment"):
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
            if "USD/BDT" in note_str and advice_type in ("LC Amendment", "LC Issuance", "IWLC Issuance", "IWLC Amendment"):
                fallback_fields = ["LC Value (BDT)"]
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
    validation_result = "PASS"
    if issues:
        validation_result = "FAIL" if total_failed else "REVIEW"
    return {
        "status": "needs_review" if issues else "verified",
        "validation_result": validation_result,
        "calculated_total": calculated_total_val,
        "bank_total": bank_total_val,
        "difference": difference_val,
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
