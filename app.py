#!/usr/bin/env python3
"""City Bank auto-sync pipeline and trade advice monitoring dashboard."""

import argparse
import email
import hashlib
import json
import mimetypes
import os
import re
import sys
import threading
import urllib.parse
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import openpyxl

from engine.config import (
    ADVICE_TYPES,
    BASE_DIR,
    CITY_DOCUMENT_KEYS,
    CITY_SHEET_HEADERS,
    CITY_TOTAL_COMPONENTS,
    CITY_USD_EQUIVALENT_COLUMNS,
    INPUT_DIR,
    MASTER_SHEET_NAME,
    OUTPUT_JSON,
    POLL_INTERVAL,
    REGISTRY_PATH,
    STANDARD_CHARGE_NAMES,
    TARGET_EXCEL,
    log,
    total_debited_formula,
)
from engine.dedup import load_registry
from engine.excel_sync import convert_bdt_to_usd, record_to_sheet_row
from engine.records import load_records
from engine.sharepoint import (
    SharePointAPIError,
    SharePointConfigurationError,
    SharePointError,
    SharePointGraphClient,
)
from engine.utils import parse_date
from engine.validation import analyze_city_record
from engine.watcher import scan_and_process
from parsers.city import classify_city_advice

TEMPLATES_DIR = BASE_DIR / "templates"
STATIC_DIR = BASE_DIR / "static"
MAX_UPLOAD_BYTES = 50 * 1024 * 1024  # 50 MB per request
MAX_CONCURRENT_REQUESTS = max(4, int(os.getenv("DASHBOARD_MAX_WORKERS", "16")))


def parse_multipart_form(
    body: bytes, content_type: str
) -> Tuple[Dict[str, str], List[Tuple[str, str, bytes]]]:
    """Parse multipart/form-data without external dependencies."""
    msg_bytes = b"Content-Type: " + content_type.encode("utf-8") + b"\r\n\r\n" + body
    msg = email.message_from_bytes(msg_bytes)
    fields: Dict[str, str] = {}
    files: List[Tuple[str, str, bytes]] = []

    for part in msg.walk():
        cd = part.get("Content-Disposition", "")
        if not cd or part.is_multipart():
            continue
        name_match = re.search(r'name="([^"]+)"', cd)
        filename_match = re.search(r'filename="([^"]+)"', cd)
        field_name = name_match.group(1) if name_match else None
        filename = filename_match.group(1) if filename_match else None
        payload = part.get_payload(decode=True) or b""

        if filename:
            clean_name = Path(filename.replace("\\", "/")).name
            files.append((field_name or "files", clean_name, payload))
        elif field_name:
            fields[field_name] = payload.decode("utf-8", errors="ignore").strip()

    return fields, files

_pipeline_lock = threading.Lock()
_state_lock = threading.Lock()
_pipeline_state: Dict[str, Any] = {
    "status": "starting",
    "last_sync": None,
    "last_error": None,
    "new_records": 0,
}

_cache_lock = threading.Lock()
_records_cache: Dict[str, Any] = {"key": None, "payload": None, "etag": None}
_stats_cache: Dict[str, Any] = {"key": None, "payload": None}
_registry_cache: Dict[str, Any] = {"key": None, "payload": None, "etag": None}
_sharepoint_client = SharePointGraphClient()


def _file_stamp(path: Path) -> Optional[Tuple[int, int]]:
    try:
        st = path.stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def background_auto_sync_loop(stop_event: threading.Event) -> None:
    """Scan input PDFs continuously and expose the latest worker status."""
    log(f"Auto-sync started; polling {INPUT_DIR / 'CITY'} every {POLL_INTERVAL:g}s.")
    while not stop_event.is_set():
        try:
            with _pipeline_lock:
                new_records = scan_and_process()
            with _state_lock:
                _pipeline_state.update(
                    status="running",
                    last_sync=datetime.now().isoformat(timespec="seconds"),
                    last_error=None,
                    new_records=new_records,
                )
        except Exception as exc:
            log(f"[AUTO-SYNC ERROR] {exc}")
            with _state_lock:
                _pipeline_state.update(status="error", last_error=str(exc))
        stop_event.wait(POLL_INTERVAL)


def _is_city_record(record: Dict[str, Any]) -> bool:
    bank = record.get("bank") or {}
    return (
        "CITY" in str(record.get("source_file") or "").upper()
        or "CITY" in str(bank.get("name") or "").upper()
    )


def _record_advice_type(record: Dict[str, Any]) -> Optional[str]:
    advice_type = record.get("advice_type") or record.get("sheet_name")
    if advice_type in ADVICE_TYPES:
        return advice_type
    return classify_city_advice(
        record.get("document_type"),
        record.get("details") or {},
        record.get("charges") or [],
    )


def _record_key_value(header: str, value: Any) -> str:
    if value is None:
        return ""
    if "Date" in header:
        parsed = parse_date(value)
        return parsed.strftime("%Y-%m-%d") if parsed else str(value).strip()
    if header.endswith("(USD)") or header.endswith("(BDT)") or header in STANDARD_CHARGE_NAMES or header == "Total Debited":
        try:
            return f"{float(value):.2f}"
        except (TypeError, ValueError):
            pass
    return str(value).strip().upper()


def _workbook_record_key(sheet_name: str, row: Dict[str, Any]) -> tuple:
    return tuple(
        _record_key_value(header, row.get(header))
        for header in CITY_DOCUMENT_KEYS[sheet_name]
    )


def _resolve_workbook_formulas(
    sheet_name: str,
    row: Dict[str, Any],
    row_index: int,
) -> Dict[str, Any]:
    columns = {
        header: index
        for index, header in enumerate(CITY_SHEET_HEADERS[sheet_name], 1)
    }

    total_header = "Total Debited"
    components = CITY_TOTAL_COMPONENTS[sheet_name]
    expected_total_formula = total_debited_formula(sheet_name, columns, row_index)
    if row.get(total_header) == expected_total_formula:
        row[total_header] = round(sum(float(row.get(header) or 0) for header in components), 2)

    for header, (bdt_header, rate_header) in CITY_USD_EQUIVALENT_COLUMNS[sheet_name].items():
        bdt_cell = f"{openpyxl.utils.get_column_letter(columns[bdt_header])}{row_index}"
        rate_cell = f"{openpyxl.utils.get_column_letter(columns[rate_header])}{row_index}"
        expected_formula = (
            f'=IF(OR({bdt_cell}="",{rate_cell}=""),"",'
            f'IFERROR(ROUND({bdt_cell}/{rate_cell},2),""))'
        )
        if row.get(header) == expected_formula:
            row[header] = convert_bdt_to_usd(row.get(bdt_header), row.get(rate_header))

    return {
        header: value.strftime("%Y-%m-%d") if isinstance(value, (datetime, date)) else value
        for header, value in row.items()
    }


class MonitoringDashboardHandler(BaseHTTPRequestHandler):
    """Serve the monitoring dashboard and read-only pipeline data APIs."""

    def log_message(self, format: str, *args: Any) -> None:
        message = format % args
        sys.stdout.write(f"[{self.log_date_time_string()}] {self.command} {self.path} - {message}\n")
        sys.stdout.flush()

    def send_json(self, data: Any, status: int = 200, etag: Optional[str] = None) -> None:
        if etag and self.headers.get("If-None-Match") == etag:
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            return
        content = json.dumps(data, indent=2, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        if etag:
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self) -> None:
        path = urllib.parse.urlparse(self.path).path
        if path in ("/", "/index.html"):
            self.send_file(TEMPLATES_DIR / "index.html", "text/html; charset=utf-8")
        elif path.startswith("/static/"):
            relative_path = path[len("/static/"):]
            static_root = STATIC_DIR.resolve()
            file_path = (static_root / relative_path).resolve()
            if static_root not in file_path.parents or not file_path.is_file():
                self.send_error(404, "File not found")
                return
            content_type = mimetypes.guess_type(str(file_path))[0] or "application/octet-stream"
            self.send_file(file_path, content_type)
        elif path == "/api/stats":
            self.handle_api_stats()
        elif path == "/api/records":
            self.handle_api_records()
        elif path == "/api/registry":
            self.handle_api_registry()
        elif path == "/api/download":
            self.handle_api_download()
        elif path == "/api/sharepoint/status":
            self.send_json({
                "configured": _sharepoint_client.configured,
                "verification_endpoint": "/api/sharepoint/test",
            })
        elif path == "/api/sharepoint/site":
            self.handle_api_sharepoint("site")
        elif path == "/api/sharepoint/columns":
            self.handle_api_sharepoint("columns")
        elif path == "/api/sharepoint/items":
            stored = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("stored", ["0"])[0]
            self.handle_api_sharepoint("stored_items" if stored.casefold() in ("1", "true", "yes") else "items")
        elif path.startswith("/api/sharepoint/items/"):
            item_id = urllib.parse.unquote(path.rsplit("/", 1)[-1])
            self.handle_api_sharepoint("item", item_id)
        elif path == "/api/sharepoint/test":
            self.handle_api_sharepoint("test")
        else:
            self.send_error(404, "Endpoint not found")

    def do_POST(self) -> None:
        path = urllib.parse.urlparse(self.path).path
        if path == "/api/upload":
            self.handle_api_upload()
        else:
            self.send_error(404, "Endpoint not found")

    def send_file(self, file_path: Path, content_type: str) -> None:
        if not file_path.is_file():
            self.send_error(404, "File not found")
            return
        content = file_path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
        self.end_headers()
        self.wfile.write(content)

    def handle_api_stats(self) -> None:
        cache_key = (_file_stamp(OUTPUT_JSON), _file_stamp(REGISTRY_PATH), TARGET_EXCEL.exists())
        with _cache_lock:
            cached = _stats_cache["payload"] if _stats_cache["key"] == cache_key else None

        if cached is None:
            records = [record for record in load_records() if _is_city_record(record)]
            records_by_sheet = {advice_type: 0 for advice_type in ADVICE_TYPES}
            for record in records:
                advice_type = _record_advice_type(record)
                if advice_type in records_by_sheet:
                    records_by_sheet[advice_type] += 1
            records = [
                record for record in records
                if _record_advice_type(record) in ADVICE_TYPES
            ]
            checks = [analyze_city_record(record) for record in records]
            registry = load_registry(REGISTRY_PATH)
            received_statuses = {"success", "duplicate", "failed"}
            total_received = sum(
                1 for entry in registry.values()
                if str(entry.get("bank", "CITY")).upper() == "CITY"
                and entry.get("status") in received_statuses
            )
            cached = {
                "total_received": total_received,
                "total_records": sum(records_by_sheet.values()),
                "records_by_sheet": records_by_sheet,
                "verified_records": sum(1 for check in checks if check["status"] == "verified"),
                "records_needing_review": sum(
                    1 for check in checks if check["status"] == "needs_review"
                ),
                "validation_counts": {
                    "PASS": sum(1 for check in checks if check["validation_result"] == "PASS"),
                    "FAIL": sum(1 for check in checks if check["validation_result"] == "FAIL"),
                    "REVIEW": sum(1 for check in checks if check["validation_result"] == "REVIEW"),
                },
                "excel_exists": TARGET_EXCEL.exists(),
                "excel_filename": TARGET_EXCEL.name,
            }
            with _cache_lock:
                _stats_cache["key"] = cache_key
                _stats_cache["payload"] = cached

        with _state_lock:
            state = dict(_pipeline_state)

        payload = {**cached, "pipeline": state}
        etag = f'"{hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()[:16]}"'
        self.send_json(payload, etag=etag)

    def handle_api_records(self) -> None:
        cache_key = (_file_stamp(TARGET_EXCEL), _file_stamp(OUTPUT_JSON))
        with _cache_lock:
            if _records_cache["key"] == cache_key and _records_cache["payload"] is not None:
                self.send_json(_records_cache["payload"], etag=_records_cache["etag"])
                return

        records_by_key = {}
        for record in load_records():
            if not _is_city_record(record):
                continue
            advice_type = _record_advice_type(record)
            if advice_type not in ADVICE_TYPES:
                continue
            records_by_key[_workbook_record_key(
                MASTER_SHEET_NAME,
                record_to_sheet_row(record, MASTER_SHEET_NAME),
            )] = record

        if not TARGET_EXCEL.exists():
            payload = {"records": []}
            etag = '"empty-records"'
            with _cache_lock:
                _records_cache.update(key=cache_key, payload=payload, etag=etag)
            self.send_json(payload, etag=etag)
            return

        records = []
        with _pipeline_lock:
            workbook = openpyxl.load_workbook(TARGET_EXCEL, read_only=True, data_only=False)
            try:
                if MASTER_SHEET_NAME in workbook.sheetnames:
                    worksheet = workbook[MASTER_SHEET_NAME]
                    rows = worksheet.iter_rows(values_only=True)
                    headers = next(rows, ())
                    headers = [header for header in headers if header is not None]
                    for row_index, values in enumerate(rows, start=2):
                        if not any(value not in (None, "") for value in values):
                            continue
                        row = {
                            header: value
                            for header, value in zip(headers, values)
                        }
                        row = _resolve_workbook_formulas(MASTER_SHEET_NAME, row, row_index)
                        record = records_by_key.get(
                            _workbook_record_key(MASTER_SHEET_NAME, row)
                        )
                        check = analyze_city_record(record) if record else {
                            "status": "not_checked",
                            "validation_result": "",
                            "calculated_total": None,
                            "bank_total": None,
                            "difference": None,
                            "issues": [],
                            "issue_details": [],
                            "flagged_fields": [],
                        }
                        records.append({
                            "advice_type": row.get("Advice Type") or "",
                            "advice_date": row.get("Bank Deduction Date"),
                            "reference": row.get("LC Number"),
                            "unit_name": row.get("Unit Name"),
                            "vendor_name": row.get("Vendor Name"),
                            "data_check": check["status"],
                            "validation_result": check["validation_result"],
                            "calculated_total_bdt": check["calculated_total"],
                            "bank_total_bdt": check["bank_total"],
                            "difference_bdt": check["difference"],
                            "data_check_details": check["issues"],
                            "issue_details": check["issue_details"],
                            "flagged_fields": check["flagged_fields"],
                            "values": row,
                        })
            finally:
                workbook.close()

        records.sort(key=lambda item: str(item.get("advice_date") or ""), reverse=True)
        payload = {"records": records}
        etag = f'"{hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]}"'
        with _cache_lock:
            _records_cache.update(key=cache_key, payload=payload, etag=etag)
        self.send_json(payload, etag=etag)

    def handle_api_registry(self) -> None:
        cache_key = (_file_stamp(REGISTRY_PATH), _file_stamp(OUTPUT_JSON))
        with _cache_lock:
            if _registry_cache["key"] == cache_key and _registry_cache["payload"] is not None:
                self.send_json(_registry_cache["payload"], etag=_registry_cache["etag"])
                return

        entries = []
        records_by_hash = {
            record.get("source_sha256"): record
            for record in load_records()
            if record.get("source_sha256")
        }
        for file_hash, entry in load_registry(REGISTRY_PATH).items():
            if str(entry.get("bank", "CITY")).upper() != "CITY":
                continue
            item = dict(entry)
            record = records_by_hash.get(file_hash)
            if record:
                check = analyze_city_record(record)
                item["data_check"] = check["status"]
                item["validation_result"] = check["validation_result"]
                item["data_check_details"] = check["issues"]
                details = record.get("details") or {}
                item["reference"] = (
                    details.get("lc_number")
                    or details.get("iwlc_number")
                    or record.get("lc_number")
                    or ""
                )
            else:
                item["data_check"] = "not_checked"
                item["data_check_details"] = []
                item["reference"] = ""
            item["hash"] = file_hash[:12]
            entries.append(item)
        entries.sort(key=lambda item: item.get("timestamp", ""), reverse=True)
        payload = entries[:100]
        etag = f'"{hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]}"'
        with _cache_lock:
            _registry_cache.update(key=cache_key, payload=payload, etag=etag)
        self.send_json(payload, etag=etag)

    def handle_api_download(self) -> None:
        if not TARGET_EXCEL.exists():
            self.send_json({"error": f"Workbook '{TARGET_EXCEL.name}' not found."}, status=404)
            return
        try:
            with _pipeline_lock:
                data = TARGET_EXCEL.read_bytes()
        except OSError as exc:
            self.send_json({"error": f"Could not read workbook: {exc}"}, status=500)
            return

        self.send_response(200)
        self.send_header(
            "Content-Type",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        self.send_header("Content-Disposition", f'attachment; filename="{TARGET_EXCEL.name}"')
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def handle_api_sharepoint(self, operation: str, item_id: Optional[str] = None) -> None:
        client = _sharepoint_client
        try:
            if operation == "site":
                result = client.get_site()
            elif operation == "columns":
                result = {"columns": client.get_list_columns()}
            elif operation == "items":
                result = {"items": client.get_list_items()}
            elif operation == "stored_items":
                result = {"items": client.get_stored_items()}
            elif operation == "item":
                result = client.get_item(item_id or "")
            else:
                result = client.test_connection()
            self.send_json(result)
        except SharePointConfigurationError as exc:
            self.send_json({"error": str(exc)}, status=503)
        except SharePointAPIError as exc:
            log(f"[SHAREPOINT API ERROR] HTTP {exc.status_code}: {exc}")
            self.send_json(
                {"error": str(exc), "upstream_status": exc.status_code, "code": exc.code},
                status=502,
            )
        except SharePointError as exc:
            log(f"[SHAREPOINT ERROR] {exc}")
            self.send_json({"error": str(exc)}, status=502)
        except ValueError as exc:
            self.send_json({"error": str(exc)}, status=400)

    def handle_api_upload(self) -> None:
        content_type = self.headers.get("Content-Type", "")
        if not content_type.lower().startswith("multipart/form-data"):
            self.send_json({"error": "Invalid Content-Type; expected multipart/form-data."}, status=400)
            return

        try:
            content_length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self.send_json({"error": "Invalid Content-Length header."}, status=400)
            return

        if content_length <= 0:
            self.send_json({"error": "Empty upload request."}, status=400)
            return
        if content_length > MAX_UPLOAD_BYTES:
            self.send_json({"error": "Upload exceeds 50 MB batch limit."}, status=413)
            return

        body = self.rfile.read(content_length)
        _, files = parse_multipart_form(body, content_type)
        if not files:
            self.send_json({"error": "No files were included in the upload."}, status=400)
            return

        target_dir = INPUT_DIR / "CITY"
        target_dir.mkdir(parents=True, exist_ok=True)

        saved_files: List[str] = []
        skipped_invalid: List[str] = []

        for _, filename, payload in files:
            if not filename or filename.startswith(("~", ".")) or not filename.lower().endswith(".pdf"):
                skipped_invalid.append(filename or "(unnamed)")
                continue
            if not payload or not payload.lstrip().startswith(b"%PDF-"):
                skipped_invalid.append(filename)
                continue
            dest = (target_dir / filename).resolve()
            if target_dir.resolve() not in dest.parents:
                skipped_invalid.append(filename)
                continue
            if dest.exists() and dest.read_bytes() != payload:
                stem, suffix = dest.stem, dest.suffix
                counter = 2
                while dest.exists() and dest.read_bytes() != payload:
                    dest = (target_dir / f"{stem}_{counter}{suffix}").resolve()
                    counter += 1
            dest.write_bytes(payload)
            saved_files.append(dest.name)

        if not saved_files:
            self.send_json(
                {
                    "error": "No valid PDF files found in upload.",
                    "skipped_invalid": skipped_invalid,
                },
                status=400,
            )
            return

        try:
            with _pipeline_lock:
                new_records = scan_and_process()
            with _state_lock:
                _pipeline_state.update(
                    status="running",
                    last_sync=datetime.now().isoformat(timespec="seconds"),
                    last_error=None,
                    new_records=new_records,
                )
        except Exception as exc:
            log(f"[UPLOAD SYNC ERROR] {exc}")
            with _state_lock:
                _pipeline_state.update(status="error", last_error=str(exc))
            self.send_json({"error": f"Files saved, but extraction failed: {exc}"}, status=500)
            return

        self.send_json(
            {
                "success": True,
                "uploaded": saved_files,
                "skipped_invalid": skipped_invalid,
                "new_records": new_records,
                "message": (
                    f"Uploaded {len(saved_files)} PDF(s) to inputs/CITY. "
                    f"Extracted {new_records} new advice record(s)."
                ),
            }
        )


class _ExclusiveHTTPServer(ThreadingHTTPServer):
    # Bound request threads so concurrent uploads and API responses cannot exhaust memory.
    allow_reuse_address = False
    request_queue_size = 128
    daemon_threads = True
    block_on_close = False

    def __init__(self, server_address, request_handler, max_workers=MAX_CONCURRENT_REQUESTS):
        self._request_slots = threading.BoundedSemaphore(max_workers)
        super().__init__(server_address, request_handler)

    def process_request(self, request, client_address):
        self._request_slots.acquire()
        try:
            super().process_request(request, client_address)
        except Exception:
            self._request_slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._request_slots.release()


def run_server(host: str = "0.0.0.0", port: int = 5000) -> None:
    httpd = _ExclusiveHTTPServer((host, port), MonitoringDashboardHandler)

    stop_event = threading.Event()
    sync_thread = threading.Thread(
        target=background_auto_sync_loop,
        args=(stop_event,),
        name="city-bank-auto-sync",
        daemon=True,
    )
    sync_thread.start()

    print("=" * 72)
    print("   CITY BANK PLC — AUTO-SYNC PIPELINE & MONITORING DASHBOARD   ")
    print("=" * 72)
    print(f" Dashboard URL : http://localhost:{port}")
    print(f" Network URL   : http://<server-ip>:{port}")
    print(f" Request limit : {MAX_CONCURRENT_REQUESTS} concurrent clients")
    print(f" Auto-sync     : every {POLL_INTERVAL:g} seconds")
    print(f" Input folder  : {INPUT_DIR / 'CITY'}")
    print(f" Master Excel  : {TARGET_EXCEL}")
    print(" Upload PDFs from the dashboard or drop them into inputs/CITY/.")
    print("=" * 72 + "\n", flush=True)

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n[STOPPED] Dashboard and auto-sync stopped.")
    finally:
        stop_event.set()
        httpd.server_close()
        sync_thread.join(timeout=POLL_INTERVAL + 1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="City Bank Auto-Sync Monitoring Dashboard")
    parser.add_argument("--host", default="0.0.0.0", help="Host interface (default: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=int(os.getenv("PORT", "5000")), help="Port (default: 5000)")
    args = parser.parse_args()
    run_server(host=args.host, port=args.port)
