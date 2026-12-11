"""Normalized SQLite database layer for City Bank trade advices and audit logs."""

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

from engine.config import DB_PATH, normalize_charge_name
from engine.dedup import get_transaction_fingerprint
from engine.validation import analyze_city_record
from parsers.city import classify_city_advice

SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS ingestion_registry (
    file_hash TEXT PRIMARY KEY,
    filename TEXT NOT NULL,
    bank TEXT NOT NULL DEFAULT 'CITY',
    status TEXT NOT NULL,
    fingerprint TEXT,
    document_type TEXT,
    sheet_name TEXT,
    error TEXT,
    timestamp TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS advices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fingerprint TEXT NOT NULL UNIQUE,
    source_sha256 TEXT,
    source_file TEXT,
    sheet_name TEXT,
    document_type TEXT,
    bank_name TEXT NOT NULL,
    advice_date TEXT,
    customer TEXT,
    customer_address TEXT,
    beneficiary TEXT,
    lc_number TEXT,
    iwlc_number TEXT,
    lc_issue_date TEXT,
    lc_value_usd REAL,
    lc_value_bdt REAL,
    conversion_rate REAL,
    bill_id TEXT,
    bill_value_usd REAL,
    bill_maturity_date TEXT,
    tenor INTEGER,
    accpt_booked_usd REAL,
    no_of_amendment INTEGER,
    value_increase_usd REAL,
    value_decrease_usd REAL,
    new_shipment_date TEXT,
    new_expiry_date TEXT,
    debit_account TEXT,
    debit_currency TEXT,
    total_debited_bdt REAL,
    total_debited_source TEXT,
    validation_status TEXT NOT NULL DEFAULT 'verified',
    validation_result TEXT NOT NULL DEFAULT 'PASS',
    raw_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS advice_charges (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    advice_id INTEGER NOT NULL,
    seq INTEGER NOT NULL,
    description TEXT NOT NULL,
    standard_name TEXT NOT NULL DEFAULT '',
    currency TEXT NOT NULL DEFAULT 'BDT',
    amount_bdt REAL NOT NULL,
    FOREIGN KEY (advice_id) REFERENCES advices(id) ON DELETE CASCADE,
    UNIQUE (advice_id, seq)
);

CREATE TABLE IF NOT EXISTS validation_issues (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    advice_id INTEGER NOT NULL,
    category TEXT NOT NULL,
    message TEXT NOT NULL,
    flagged_fields_json TEXT NOT NULL DEFAULT '[]',
    FOREIGN KEY (advice_id) REFERENCES advices(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_advices_sheet_date ON advices(sheet_name, advice_date);
CREATE INDEX IF NOT EXISTS idx_advices_lc_number ON advices(lc_number);
CREATE INDEX IF NOT EXISTS idx_advices_iwlc_number ON advices(iwlc_number);
CREATE INDEX IF NOT EXISTS idx_advices_validation_status ON advices(validation_status);
CREATE INDEX IF NOT EXISTS idx_registry_status_bank ON ingestion_registry(status, bank);
"""


@contextmanager
def _connect(db_path: Optional[Path] = None) -> Iterator[sqlite3.Connection]:
    target = Path(db_path or DB_PATH)
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target), timeout=15.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA journal_mode = WAL;")
        yield conn
    finally:
        conn.close()


def init_db(db_path: Optional[Path] = None) -> Path:
    """Create the SQLite database schema and indexes if they do not exist."""
    target = Path(db_path or DB_PATH)
    with _connect(target) as conn:
        conn.executescript(SCHEMA_SQL)
        cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(advice_charges)").fetchall()
        }
        if "standard_name" not in cols:
            conn.execute(
                "ALTER TABLE advice_charges ADD COLUMN standard_name TEXT NOT NULL DEFAULT ''"
            )
        advice_cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(advices)").fetchall()
        }
        if "validation_result" not in advice_cols:
            conn.execute(
                "ALTER TABLE advices ADD COLUMN validation_result TEXT NOT NULL DEFAULT 'PASS'"
            )
        conn.commit()
    return target


def _advice_row_params(record: Dict[str, Any], now_iso: str) -> Dict[str, Any]:
    details = record.get("details") or {}
    bank = record.get("bank") or {}
    lc_val = details.get("lc_value") or {}
    iwlc_val = details.get("iwlc_value") or {}
    bill_val = details.get("bill_value") or {}
    accpt_val = details.get("accpt_booked_for") or {}
    inc_val = details.get("value_increase") or {}
    dec_val = details.get("value_decrease") or {}
    total = record.get("total_debited") or {}

    sheet_name = record.get("sheet_name") or classify_city_advice(
        record.get("document_type"), details, record.get("charges") or []
    )
    analysis = analyze_city_record(record)

    return {
        "fingerprint": get_transaction_fingerprint(record),
        "source_sha256": record.get("source_sha256"),
        "source_file": record.get("source_file"),
        "sheet_name": sheet_name,
        "document_type": record.get("document_type"),
        "bank_name": record.get("bank_name") or bank.get("name") or "CITY BANK PLC.",
        "advice_date": record.get("bank_deduction_date") or bank.get("date"),
        "customer": record.get("unit_name") or record.get("customer"),
        "customer_address": record.get("customer_address"),
        "beneficiary": record.get("vendor_name") or record.get("beneficiary"),
        "lc_number": details.get("lc_number") or record.get("lc_number"),
        "iwlc_number": details.get("iwlc_number"),
        "lc_issue_date": record.get("lc_issue_date") or details.get("lc_issue_date"),
        "lc_value_usd": lc_val.get("USD") if lc_val.get("USD") is not None else iwlc_val.get("USD", record.get("lc_value_usd")),
        "lc_value_bdt": lc_val.get("BDT") if lc_val.get("BDT") is not None else iwlc_val.get("BDT"),
        "conversion_rate": record.get("conversion_rate") if record.get("conversion_rate") is not None else details.get("conversion_rate"),
        "bill_id": details.get("bill_id"),
        "bill_value_usd": bill_val.get("USD") if bill_val.get("USD") is not None else record.get("bill_value_usd"),
        "bill_maturity_date": details.get("bill_maturity_date"),
        "tenor": details.get("tenor"),
        "accpt_booked_usd": accpt_val.get("USD"),
        "no_of_amendment": details.get("no_of_amendment"),
        "value_increase_usd": inc_val.get("USD"),
        "value_decrease_usd": dec_val.get("USD"),
        "new_shipment_date": details.get("new_shipment_date"),
        "new_expiry_date": details.get("new_expiry_date"),
        "debit_account": total.get("account", ""),
        "debit_currency": total.get("currency", "BDT"),
        "total_debited_bdt": record.get("total_debited_bdt") if record.get("total_debited_bdt") is not None else total.get("amount"),
        "total_debited_source": total.get("source", "advice"),
        "validation_status": analysis["status"],
        "validation_result": analysis["validation_result"],
        "raw_json": json.dumps(record, ensure_ascii=False),
        "created_at": now_iso,
        "updated_at": now_iso,
        "_issue_details": analysis["issue_details"],
    }


def sync_to_db(
    records: List[Dict[str, Any]],
    registry: Optional[Dict[str, Any]] = None,
    db_path: Optional[Path] = None,
) -> Path:
    """Upsert advice records, charges, validation issues, and registry rows into SQLite."""
    target = init_db(db_path)
    now_iso = datetime.now().isoformat()

    with _connect(target) as conn:
        if registry:
            for file_hash, entry in registry.items():
                conn.execute(
                    """
                    INSERT INTO ingestion_registry (
                        file_hash, filename, bank, status, fingerprint,
                        document_type, sheet_name, error, timestamp
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(file_hash) DO UPDATE SET
                        filename = excluded.filename,
                        bank = excluded.bank,
                        status = excluded.status,
                        fingerprint = excluded.fingerprint,
                        document_type = excluded.document_type,
                        sheet_name = excluded.sheet_name,
                        error = excluded.error,
                        timestamp = excluded.timestamp
                    """,
                    (
                        file_hash,
                        entry.get("filename", ""),
                        entry.get("bank", "CITY"),
                        entry.get("status", "unknown"),
                        entry.get("fingerprint"),
                        entry.get("document_type"),
                        entry.get("sheet_name"),
                        entry.get("error"),
                        entry.get("timestamp", now_iso),
                    ),
                )

        for record in records:
            params = _advice_row_params(record, now_iso)
            issue_details = params.pop("_issue_details")

            conn.execute(
                """
                INSERT INTO advices (
                    fingerprint, source_sha256, source_file, sheet_name, document_type,
                    bank_name, advice_date, customer, customer_address, beneficiary,
                    lc_number, iwlc_number, lc_issue_date, lc_value_usd, lc_value_bdt,
                    conversion_rate, bill_id, bill_value_usd, bill_maturity_date, tenor,
                    accpt_booked_usd, no_of_amendment, value_increase_usd, value_decrease_usd,
                    new_shipment_date, new_expiry_date, debit_account, debit_currency,
                    total_debited_bdt, total_debited_source, validation_status, validation_result,
                    raw_json, created_at, updated_at
                ) VALUES (
                    :fingerprint, :source_sha256, :source_file, :sheet_name, :document_type,
                    :bank_name, :advice_date, :customer, :customer_address, :beneficiary,
                    :lc_number, :iwlc_number, :lc_issue_date, :lc_value_usd, :lc_value_bdt,
                    :conversion_rate, :bill_id, :bill_value_usd, :bill_maturity_date, :tenor,
                    :accpt_booked_usd, :no_of_amendment, :value_increase_usd, :value_decrease_usd,
                    :new_shipment_date, :new_expiry_date, :debit_account, :debit_currency,
                    :total_debited_bdt, :total_debited_source, :validation_status, :validation_result,
                    :raw_json, :created_at, :updated_at
                )
                ON CONFLICT(fingerprint) DO UPDATE SET
                    source_sha256 = excluded.source_sha256,
                    source_file = excluded.source_file,
                    sheet_name = excluded.sheet_name,
                    document_type = excluded.document_type,
                    bank_name = excluded.bank_name,
                    advice_date = excluded.advice_date,
                    customer = excluded.customer,
                    customer_address = excluded.customer_address,
                    beneficiary = excluded.beneficiary,
                    lc_number = excluded.lc_number,
                    iwlc_number = excluded.iwlc_number,
                    lc_issue_date = excluded.lc_issue_date,
                    lc_value_usd = excluded.lc_value_usd,
                    lc_value_bdt = excluded.lc_value_bdt,
                    conversion_rate = excluded.conversion_rate,
                    bill_id = excluded.bill_id,
                    bill_value_usd = excluded.bill_value_usd,
                    bill_maturity_date = excluded.bill_maturity_date,
                    tenor = excluded.tenor,
                    accpt_booked_usd = excluded.accpt_booked_usd,
                    no_of_amendment = excluded.no_of_amendment,
                    value_increase_usd = excluded.value_increase_usd,
                    value_decrease_usd = excluded.value_decrease_usd,
                    new_shipment_date = excluded.new_shipment_date,
                    new_expiry_date = excluded.new_expiry_date,
                    debit_account = excluded.debit_account,
                    debit_currency = excluded.debit_currency,
                    total_debited_bdt = excluded.total_debited_bdt,
                    total_debited_source = excluded.total_debited_source,
                    validation_status = excluded.validation_status,
                    validation_result = excluded.validation_result,
                    raw_json = excluded.raw_json,
                    updated_at = excluded.updated_at
                """,
                params,
            )

            row = conn.execute(
                "SELECT id FROM advices WHERE fingerprint = ?",
                (params["fingerprint"],),
            ).fetchone()
            advice_id = row["id"]

            conn.execute("DELETE FROM advice_charges WHERE advice_id = ?", (advice_id,))
            for seq, charge in enumerate(record.get("charges") or [], start=1):
                description = str(charge.get("description") or "")
                standard_name = str(
                    charge.get("standard_name") or normalize_charge_name(description)
                )
                conn.execute(
                    """
                    INSERT INTO advice_charges (advice_id, seq, description, standard_name, currency, amount_bdt)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        advice_id,
                        seq,
                        description,
                        standard_name,
                        str(charge.get("currency") or "BDT"),
                        float(charge.get("amount") or 0.0),
                    ),
                )

            conn.execute("DELETE FROM validation_issues WHERE advice_id = ?", (advice_id,))
            for issue in issue_details:
                conn.execute(
                    """
                    INSERT INTO validation_issues (advice_id, category, message, flagged_fields_json)
                    VALUES (?, ?, ?, ?)
                    """,
                    (
                        advice_id,
                        issue["category"],
                        issue["message"],
                        json.dumps(issue["fields"], ensure_ascii=False),
                    ),
                )

        conn.commit()
    return target


def query_advices(
    sheet_name: Optional[str] = None,
    validation_status: Optional[str] = None,
    db_path: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    """Query structured advice records from SQLite."""
    target = Path(db_path or DB_PATH)
    if not target.exists():
        return []
    clauses = []
    args: List[Any] = []
    if sheet_name:
        clauses.append("sheet_name = ?")
        args.append(sheet_name)
    if validation_status:
        clauses.append("validation_status = ?")
        args.append(validation_status)

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with _connect(target) as conn:
        rows = conn.execute(
            f"SELECT * FROM advices {where_sql} ORDER BY advice_date DESC, id DESC",
            args,
        ).fetchall()
        return [dict(row) for row in rows]


def get_db_stats(db_path: Optional[Path] = None) -> Dict[str, Any]:
    """Return summary counts grouped by sheet_name and validation_status."""
    target = Path(db_path or DB_PATH)
    if not target.exists():
        return {"total_advices": 0, "by_sheet": {}, "by_status": {}, "total_issues": 0}
    with _connect(target) as conn:
        total = conn.execute("SELECT COUNT(*) FROM advices").fetchone()[0]
        by_sheet = {
            row["sheet_name"]: row["cnt"]
            for row in conn.execute(
                "SELECT sheet_name, COUNT(*) AS cnt FROM advices GROUP BY sheet_name"
            ).fetchall()
        }
        by_status = {
            row["validation_status"]: row["cnt"]
            for row in conn.execute(
                "SELECT validation_status, COUNT(*) AS cnt FROM advices GROUP BY validation_status"
            ).fetchall()
        }
        by_result = {
            row["validation_result"]: row["cnt"]
            for row in conn.execute(
                "SELECT validation_result, COUNT(*) AS cnt FROM advices GROUP BY validation_result"
            ).fetchall()
        }
        total_issues = conn.execute("SELECT COUNT(*) FROM validation_issues").fetchone()[0]
        return {
            "total_advices": total,
            "by_sheet": by_sheet,
            "by_status": by_status,
            "by_result": by_result,
            "total_issues": total_issues,
        }
