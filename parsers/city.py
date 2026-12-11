"""City Bank Trade Transaction Advice Parser.

Extracts structured LC Acceptance, LC Amendment, IWLC Issuance, LC Issuance,
and Shipping Guarantee records from City Bank PLC trade transaction advices,
normalizing all charge descriptions to standard charge item names.
"""

import re
from typing import Any, Dict, List, Optional, Tuple

from engine.config import (
    STANDARD_CHARGE_NAMES,
    normalize_charge_name,
)
from engine.utils import _clean_text, _num, _parse_date_flexible

# Ordered (raw_label_regex, canonical_pdf_label, details_key) for known City Bank charges
_CHARGE_PATTERNS: Tuple[Tuple[re.Pattern, str, str], ...] = (
    (re.compile(r"Acceptance Commission\s*(?:\n?\s*BDT\s*)?\n?\s*([\d,]+\.?\d*)", re.I), "Acceptance Commission", "acceptance_commission"),
    (re.compile(r"Commission on Amendment\s*(?:\n?\s*BDT\s*)?\n?\s*([\d,]+\.?\d*)", re.I), "Commission on Amendment", "commission_on_amendment"),
    (re.compile(r"LC Commission\s*(?:\n?\s*BDT\s*)?\n?\s*([\d,]+\.?\d*)", re.I), "LC Commission", "lc_opening_commission"),
    (re.compile(r"SWIFT Charge\b[^\n\d]*?\s*(?:BDT\s*)?(\d[\d,]*(?:\.\d+)?)", re.I), "SWIFT Charge", "swift_charge"),
    (re.compile(r"SHGT Charge\s*(?:\n?\s*BDT\s*)?\n?\s*([\d,]+\.?\d*)", re.I), "SHGT Charge", "shipping_guarantee_charge"),
    (re.compile(r"LC Application Form\s*(?:\n?\s*BDT\s*)?\n?\s*([\d,]+\.?\d*)", re.I), "LC Application Form", "stationery_charge"),
    (re.compile(r"IMP Charge\s*(?:\n?\s*BDT\s*)?\n?\s*([\d,]+\.?\d*)", re.I), "IMP Charge", "imp_charge"),
    (re.compile(r"Stamp Charge(?:\s*\(TSD\))?\s*(?:\n?\s*BDT\s*)?\n?\s*([\d,]+\.?\d*)", re.I), "Stamp Charge (TSD)", "stamp_duty"),
    (re.compile(r"Contract Registration Fee\s*(?:\n?\s*BDT\s*)?\n?\s*([\d,]+\.?\d*)", re.I), "Contract Registration Fee", "contract_registration_fee"),
    (re.compile(r"Certificate Charge\s*(?:\n?\s*BDT\s*)?\n?\s*([\d,]+\.?\d*)", re.I), "Certificate Charge", "certificate_charge"),
)


def classify_city_advice(
    document_type: Optional[str],
    details: Dict[str, Any],
    charges: List[Dict[str, Any]],
) -> Optional[str]:
    """Classify an advice from its title and extracted field labels, not its filename."""
    doc_type = (document_type or "").upper()
    charge_labels = " ".join(
        f"{charge.get('description', '')} {charge.get('standard_name', '')}".upper()
        for charge in charges
    )

    if (
        ("IWLC" in doc_type and "AMENDMENT" in doc_type)
        or (
            (details.get("iwlc_number") or details.get("iwlc_value"))
            and details.get("no_of_amendment") is not None
        )
    ):
        return "IWLC Amendment"
    if (
        "AMENDMENT" in doc_type
        or details.get("no_of_amendment") is not None
        or "COMMISSION ON AMENDMENT" in charge_labels
        or "LC AMENDMENT COMMISSION" in charge_labels
    ):
        return "LC Amendment"
    if (
        "SHIPPING GUARANTEE" in doc_type
        or "SHGT" in doc_type
        or details.get("shipping_guarantee_charge") is not None
        or "SHGT CHARGE" in charge_labels
        or "SHIPPING GUARANTEE CHARGE" in charge_labels
    ):
        return "Shipping Guarantee"
    if (
        "IWLC" in doc_type
        or details.get("iwlc_value")
        or "CONTRACT REGISTRATION FEE" in charge_labels
        or "CERTIFICATE CHARGE" in charge_labels
    ):
        return "IWLC Issuance"
    if (
        "ACCEPTANCE" in doc_type
        or (
            (details.get("bill_value") or {}).get("USD") is not None
            and details.get("acceptance_commission") is not None
        )
    ):
        return "LC Acceptance"
    if (
        ("LC" in doc_type and ("ISSUANCE" in doc_type or "ISSUE" in doc_type or "OPENING" in doc_type))
        or details.get("lc_opening_commission") is not None
        or "LC OPENING COMMISSION" in charge_labels
        or "LC COMMISSION" in charge_labels
        or "LC APPLICATION FORM" in charge_labels
        or "STAMP CHARGE" in charge_labels
    ):
        return "LC Issuance"
    return None


def _parse_city_date(text: Optional[str]) -> Optional[str]:
    """Parse date from City Bank formats to YYYY-MM-DD."""
    if not text:
        return None
    return _parse_date_flexible(text)


def parse_city_advice(text: str) -> Optional[Dict[str, Any]]:
    """Parse a City Bank trade transaction advice PDF text."""
    if not text or "TRANSACTION ADVICE" not in text.upper():
        return None

    # Skip account statement reports
    if "STATEMENT ON DEMAND" in text.upper() or ("WITHDRAW" in text.upper() and "DEPOSIT" in text.upper()):
        return None

    text = _clean_text(text)
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]

    # 1. Bank Name
    bank_name = "CITY BANK PLC."
    if lines and "BANK" in lines[0].upper():
        bank_name = lines[0].upper().rstrip(".") + "."

    # 2. Document Type, Customer / Unit Name, Bank Advice Date
    doc_type = None
    customer = None
    advice_date = None
    address_lines: List[str] = []

    _DATE_TOKEN = r"(?:\d{4}-\d{2}-\d{2}|\d{2}-\d{2}-\d{4}|\d{1,2}-[A-Za-z]{3}-\d{4})"

    for i, ln in enumerate(lines):
        tm = re.search(r"TRANSACTION ADVICE\s*[-–—\ufffd]\s*(.+)", ln, re.IGNORECASE)
        if tm:
            doc_type = tm.group(1).strip()
            if i + 1 < len(lines):
                nxt = lines[i + 1]
                dm = re.search(rf"({_DATE_TOKEN})$", nxt)
                if dm:
                    customer = nxt[:dm.start()].strip()
                    advice_date = _parse_city_date(dm.group(1))
                else:
                    customer = nxt.strip()

            for sub_ln in lines[i + 1:]:
                if "BENEFICIARY" in sub_ln.upper():
                    break
                dm = re.search(rf"\b({_DATE_TOKEN})\b", sub_ln)
                if dm and not advice_date:
                    advice_date = _parse_city_date(dm.group(1))
                elif not dm and sub_ln != customer and "ADDRESS" not in sub_ln.upper():
                    address_lines.append(sub_ln)
            break

    if not doc_type:
        return None

    if not advice_date:
        dm = re.search(rf"\b({_DATE_TOKEN})\b", text)
        if dm:
            advice_date = _parse_city_date(dm.group(1))

    # 3. Beneficiary / Vendor Name
    vm = re.search(
        r"BENEFICIARY\s*:\s*\n?([^\n]+(?:\n(?!(?:LC Number|IWLC Number|Bill Maturity Date|CHARGE DETAILS|\d{4}-\d{2}-\d{2}))[^\n]+)*)",
        text,
        re.IGNORECASE,
    )
    beneficiary = " ".join(ln.strip() for ln in vm.group(1).splitlines() if ln.strip()) if vm else None
    if not beneficiary:
        bm = re.search(r"BENEFICIARY\s*:\s*(.+)", text, re.IGNORECASE)
        if bm:
            beneficiary = bm.group(1).strip()

    # 4. LC / Contract Identification & Values
    details: Dict[str, Any] = {}

    lm = re.search(r"(?:LC Number|IWLC Number)\s*:?\s*\n?\s*([A-Z0-9][A-Z0-9/-]*)", text, re.IGNORECASE)
    lc_number = lm.group(1).strip() if lm else None
    if lc_number:
        if "IWLC" in text.upper():
            details["iwlc_number"] = lc_number
        details["lc_number"] = lc_number

    idm = re.search(rf"LC Issue Date\s*:?\s*\n?\s*({_DATE_TOKEN})", text, re.IGNORECASE)
    if idm:
        details["lc_issue_date"] = _parse_city_date(idm.group(1))

    lvm_usd = re.search(r"(?:LC Value|IWLC Value)\s*:?\s*\n?\s*USD\s*([\d,]+\.?\d*)", text, re.IGNORECASE)
    if lvm_usd:
        details.setdefault("lc_value", {})["USD"] = _num(lvm_usd.group(1))
        if "IWLC" in text.upper():
            details.setdefault("iwlc_value", {})["USD"] = _num(lvm_usd.group(1))

    lvm_bdt = re.search(
        r"(?:LC Value|IWLC Value)\s*:?\s*(?:USD\s*[\d,]+\.?\d*\s*/\s*)?\n?\s*BDT\s*([\d,]+\.?\d*)",
        text,
        re.IGNORECASE,
    )
    if lvm_bdt:
        details.setdefault("lc_value", {})["BDT"] = _num(lvm_bdt.group(1))
        if "IWLC" in text.upper():
            details.setdefault("iwlc_value", {})["BDT"] = _num(lvm_bdt.group(1))

    crm = re.search(r"Conversion Rate\s*:?\s*\n?\s*([\d,]+\.?\d*)", text, re.IGNORECASE)
    if crm:
        details["conversion_rate"] = _num(crm.group(1))

    tnm = re.search(r"Tenor\s*:?\s*\n?\s*(\d+)", text, re.IGNORECASE)
    if tnm:
        details["tenor"] = int(tnm.group(1))

    bmm = re.search(rf"Bill Maturity Date\s*:?\s*\n?\s*({_DATE_TOKEN})", text, re.IGNORECASE)
    if bmm:
        details["bill_maturity_date"] = _parse_city_date(bmm.group(1))

    bidm = re.search(r"Bill ID\s*:?\s*\n?\s*([A-Z0-9][A-Z0-9/-]*)", text, re.IGNORECASE)
    if bidm:
        details["bill_id"] = bidm.group(1).strip()

    bvm = re.search(r"Bill Value\s*:?\s*\n?\s*USD\s*([\d,]+\.?\d*)", text, re.IGNORECASE)
    if not bvm:
        bvm = re.search(r"Accpt Booked for\s*:?\s*\n?\s*USD\s*([\d,]+\.?\d*)", text, re.IGNORECASE)
    if bvm:
        details.setdefault("bill_value", {})["USD"] = _num(bvm.group(1))

    abm = re.search(r"Accpt Booked for\s*:?\s*\n?\s*USD\s*([\d,]+\.?\d*)", text, re.IGNORECASE)
    if abm:
        details.setdefault("accpt_booked_for", {})["USD"] = _num(abm.group(1))

    no_amd = re.search(r"No of Amendment\s*:?\s*\n?\s*(\d+)", text, re.IGNORECASE)
    if no_amd:
        details["no_of_amendment"] = int(no_amd.group(1))

    val_inc = re.search(r"Value Increase\s*:?\s*\n?\s*USD\s*([\d,]+\.?\d*)", text, re.IGNORECASE)
    if val_inc:
        details.setdefault("value_increase", {})["USD"] = _num(val_inc.group(1))

    val_dec = re.search(r"Value Decrease\s*:?\s*\n?\s*USD\s*([\d,]+\.?\d*)", text, re.IGNORECASE)
    if val_dec:
        details.setdefault("value_decrease", {})["USD"] = _num(val_dec.group(1))

    new_shp = re.search(rf"New Shipment Date\s*:?\s*\n?\s*({_DATE_TOKEN})", text, re.IGNORECASE)
    if new_shp:
        details["new_shipment_date"] = _parse_city_date(new_shp.group(1))

    new_exp = re.search(rf"New Expiry Date\s*:?\s*\n?\s*({_DATE_TOKEN})", text, re.IGNORECASE)
    if new_exp:
        details["new_expiry_date"] = _parse_city_date(new_exp.group(1))

    # 5. Charges Section (extract all known and unknown BDT lines + normalize names)
    charges: List[Dict[str, Any]] = []
    seen_standard: set = set()

    for pattern, default_label, detail_key in _CHARGE_PATTERNS:
        m = pattern.search(text)
        if not m:
            continue
        desc = default_label
        if default_label == "SWIFT Charge":
            upper_text = text.upper()
            if "SWIFT CHARGE LC AMENDMENT" in upper_text:
                desc = "SWIFT Charge LC Amendment"
            elif "SWIFT CHARGE IMPORT BILLS" in upper_text:
                desc = "SWIFT Charge Import Bills"
            elif "SWIFT CHARGE LC" in upper_text:
                desc = "SWIFT Charge LC"
        val = _num(m.group(1))
        std_name = normalize_charge_name(desc)
        charges.append({
            "description": desc,
            "standard_name": std_name,
            "currency": "BDT",
            "amount": val,
        })
        details[detail_key] = val
        seen_standard.add(std_name.casefold())

    # Capture any additional unmapped fee lines in CHARGE DETAILS
    cd_split = re.split(r"CHARGE DETAILS", text, flags=re.IGNORECASE)
    if len(cd_split) > 1:
        known_descs = {str(c.get("description", "")).strip().casefold() for c in charges}
        charge_block = re.split(r"Total Debited", cd_split[-1], flags=re.IGNORECASE)[0]
        for cln in charge_block.splitlines():
            cln = cln.strip()
            cm = re.match(r"^(.+?)\s*:?\s+BDT\s+([\d,]+(?:\.\d+)?)$", cln, re.IGNORECASE)
            if cm:
                desc = cm.group(1).strip()
                std_name = normalize_charge_name(desc)
                if desc.casefold() not in known_descs and std_name.casefold() not in seen_standard:
                    charges.append({
                        "description": desc,
                        "standard_name": std_name,
                        "currency": "BDT",
                        "amount": _num(cm.group(2)),
                    })
                    known_descs.add(desc.casefold())
                    seen_standard.add(std_name.casefold())

    # 6. Total Debited
    tot_match = re.search(r"Total Debited:?\s*(\d*)\s*(?:\n?\s*BDT\s*)?\n?\s*([\d,]+\.?\d*)", text, re.IGNORECASE)
    if tot_match:
        account_num = tot_match.group(1).strip()
        total_amount = _num(tot_match.group(2))
        total_debited = {
            "account": account_num, "currency": "BDT", "amount": total_amount,
            "source": "advice",
        }
    else:
        sum_amt = round(sum(c["amount"] for c in charges), 2) if charges else 0.0
        total_debited = {
            "account": "", "currency": "BDT", "amount": sum_amt,
            "source": "charge_sum",
        }

    sheet_name = classify_city_advice(doc_type, details, charges)
    if sheet_name is None:
        return None

    # Populate standardized_charges map across all 10 standard charges, defaulting unavailable charges to 0.0
    standardized_charges: Dict[str, float] = {
        name: 0.0
        for name in STANDARD_CHARGE_NAMES
    }
    for ch in charges:
        std = ch.get("standard_name") or normalize_charge_name(ch.get("description", ""))
        if std:
            standardized_charges[std] = round(standardized_charges.get(std, 0.0) + float(ch["amount"]), 2)
    details["standardized_charges"] = standardized_charges

    lc_val_usd = (details.get("lc_value") or {}).get("USD")
    bill_val_usd = (details.get("bill_value") or {}).get("USD")

    doc: Dict[str, Any] = {
        "document_type": doc_type,
        "sheet_name": sheet_name,
        "bank": {"name": bank_name, "date": advice_date},
        "customer": customer or "",
        "customer_address": " ".join(address_lines[:3]),
        "beneficiary": beneficiary or "",
        "details": details,
        "charges": charges,
        "total_debited": total_debited,
        # Flattened template fields
        "bank_name": bank_name,
        "bank_deduction_date": advice_date,
        "unit_name": customer or "",
        "vendor_name": beneficiary or "",
        "lc_number": lc_number or "",
        "lc_issue_date": details.get("lc_issue_date"),
        "lc_value_usd": lc_val_usd,
        "conversion_rate": details.get("conversion_rate"),
        "bill_value_usd": bill_val_usd,
        "acceptance_commission_bdt": standardized_charges.get("Acceptance commission"),
        "swift_charge_bdt": standardized_charges.get("SWIFT Charge"),
        "total_debited_bdt": total_debited.get("amount"),
    }

    return doc
