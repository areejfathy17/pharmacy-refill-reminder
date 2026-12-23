"""
Excel storage for pharmacy_data.xlsx.

Flask is the only program that writes this file. Safety rules:

1. One writer at a time
   A thread lock (requests inside this Flask app) plus a file lock
   (pharmacy_data.xlsx.lock) so even a second copy of the app has to wait.

2. Backup first
   Before every change, the current workbook is copied to backups/
   (the newest BACKUP_KEEP copies are kept).

3. Atomic save
   The new workbook is written to a temporary file in the same folder,
   re-opened and compared with what was meant to be saved, and only then
   swapped in with os.replace(). A crash or power cut during saving leaves
   the previous workbook untouched.

4. Never guess
   - A missing workbook is only created at startup, and only when there
     are no backups (otherwise a moved/renamed file would silently be
     replaced by an empty one).
   - A damaged workbook, or one whose columns were changed, stops all
     writes with a clear message. It is never "repaired" or overwritten.
   - If Excel has the file open, saving is refused with a clear message.
"""

from __future__ import annotations

import copy
import os
import shutil
import threading
import zipfile
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path

from filelock import FileLock, Timeout
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.utils.exceptions import InvalidFileException

from store import (CUSTOMER_COLUMNS, RECORD_COLUMNS, STATUS_ACTIVE,
                   STATUS_ARCHIVED, StoreError)

SHEET_CUSTOMERS = "Customers"
SHEET_RECORDS = "Medicine_Records"

DATE_COLUMNS = {"Last_Pickup_Date", "Next_Pickup_Date", "Notification_Sent_For"}
DATETIME_COLUMNS = {"Created_At", "Updated_At", "Notification_Sent_At"}

COLUMN_WIDTHS = {
    "Customer_ID": 13, "Customer_Name": 26, "Phone_Number": 16, "Created_At": 20,
    "Record_ID": 12, "Medicine_Name": 28, "Quantity": 10, "Quantity_Unit": 14,
    "Last_Pickup_Date": 16, "Medicine_Duration_Days": 12, "Next_Pickup_Date": 16,
    "Notes": 36, "Record_Status": 13, "Notification_Sent_For": 18,
    "Notification_Sent_At": 20, "Updated_At": 20,
}


class WorkbookError(StoreError):
    """The workbook cannot be used right now. Nothing was changed."""
    status_code = 503
    code = "workbook_error"


class ExcelBackend:
    def __init__(self, path, backup_dir, keep_backups: int = 200, lock_timeout: float = 10):
        self.path = Path(path)
        self.backup_dir = Path(backup_dir)
        self.keep_backups = keep_backups
        self._thread_lock = threading.RLock()
        self._file_lock = FileLock(str(self.path) + ".lock", timeout=lock_timeout)

    # ------------------------------------------------------------ public

    def initialize(self) -> bool:
        """
        Called at startup. Creates an empty workbook if none exists and no
        backups exist. Returns True if a new workbook was created.
        If the workbook exists, it is only checked (never changed).
        """
        with self._locked():
            if self.path.exists():
                self._load()
                return False
            if self._backups():
                raise WorkbookError(self._missing_message())
            self._save({"customers": [], "records": []})
            return True

    def read(self) -> dict:
        with self._locked():
            return self._load()

    @contextmanager
    def transaction(self):
        with self._locked():
            original = self._load()
            working = copy.deepcopy(original)
            yield working                      # the store changes `working`
            if working == original:            # nothing changed: no backup, no save
                return
            self._check_not_open_in_excel()
            self._backup()
            self._save(working)

    def list_backups(self) -> list[Path]:
        return self._backups()

    # ----------------------------------------------------------- locking

    @contextmanager
    def _locked(self):
        with self._thread_lock:
            try:
                self._file_lock.acquire()
            except Timeout:
                raise WorkbookError("The workbook is busy with another save. "
                                    "Please try again in a few seconds.") from None
            try:
                yield
            finally:
                self._file_lock.release()

    # ----------------------------------------------------------- reading

    def _load(self, path: Path | None = None) -> dict:
        path = path or self.path
        if not path.exists():
            raise WorkbookError(self._missing_message())
        try:
            wb = load_workbook(path, read_only=True, data_only=True)
        except (InvalidFileException, zipfile.BadZipFile, KeyError, ValueError, OSError) as exc:
            raise WorkbookError(
                f"{path.name} could not be opened ({type(exc).__name__}); it may be damaged. "
                "No changes were made. Restore the newest copy from the backups folder.") from None
        try:
            errors: list[str] = []
            customer_rows = self._read_sheet(wb, SHEET_CUSTOMERS, CUSTOMER_COLUMNS)
            record_rows = self._read_sheet(wb, SHEET_RECORDS, RECORD_COLUMNS)
        finally:
            wb.close()

        customers = [self._clean_customer(n, raw, errors) for n, raw in customer_rows]
        records = [self._clean_record(n, raw, errors) for n, raw in record_rows]
        self._check_integrity(customers, records, errors)
        if errors:
            shown = "; ".join(errors[:5]) + (f" (+{len(errors) - 5} more)" if len(errors) > 5 else "")
            raise WorkbookError(f"{path.name} contains invalid data: {shown}. "
                                "Fix the cells in Excel or restore a backup. No changes were made.")
        return {"customers": customers, "records": records}

    @staticmethod
    def _read_sheet(wb, sheet: str, columns: list[str]):
        if sheet not in wb.sheetnames:
            raise WorkbookError(f"Worksheet '{sheet}' is missing from the workbook. No changes were made.")
        rows = wb[sheet].iter_rows(values_only=True)
        header = [str(h).strip() if h is not None else "" for h in (next(rows, None) or [])]
        while header and header[-1] == "":
            header.pop()
        if header != columns:
            raise WorkbookError(
                f"Worksheet '{sheet}' columns were changed. Expected: {', '.join(columns)}. "
                "No changes were made.")
        result = []
        for excel_row, values in enumerate(rows, start=2):
            values = list(values or [])
            extra = [v for v in values[len(columns):] if v not in (None, "")]
            values = (values + [None] * len(columns))[:len(columns)]
            if all(v in (None, "") for v in values) and not extra:
                continue                                   # blank row
            if extra:
                raise WorkbookError(f"{sheet} row {excel_row} has values outside the "
                                    "expected columns. No changes were made.")
            result.append((excel_row, dict(zip(columns, values))))
        return result

    # ---- cell converters (they also accept values a person typed in Excel)

    @staticmethod
    def _text(value) -> str:
        if value is None:
            return ""
        if isinstance(value, float) and value.is_integer():
            value = int(value)
        return str(value).strip()

    @classmethod
    def _phone(cls, value) -> str:
        text = cls._text(value)
        # Excel turns 01012345678 typed as a number into 1012345678
        if text.isdigit() and len(text) == 10 and text.startswith("1"):
            text = "0" + text
        return text

    @staticmethod
    def _date(value, label, where, errors):
        if value in (None, ""):
            return None
        if isinstance(value, datetime):
            return value.date()
        if isinstance(value, date):
            return value
        try:
            return date.fromisoformat(str(value).strip()[:10])
        except ValueError:
            errors.append(f"{where}: {label} is not a date")
            return None

    @staticmethod
    def _datetime(value, label, where, errors):
        if value in (None, ""):
            return None
        if isinstance(value, datetime):
            return value.replace(microsecond=0)
        if isinstance(value, date):
            return datetime(value.year, value.month, value.day)
        try:
            return datetime.fromisoformat(str(value).strip()).replace(microsecond=0)
        except ValueError:
            errors.append(f"{where}: {label} is not a date/time")
            return None

    @staticmethod
    def _number(value, label, where, errors, whole=False):
        if value in (None, ""):
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float, str)):
            errors.append(f"{where}: {label} is not a number")
            return None
        try:
            number = float(value)
        except ValueError:
            errors.append(f"{where}: {label} is not a number")
            return None
        if number.is_integer():
            return int(number)
        if whole:
            errors.append(f"{where}: {label} must be a whole number")
            return None
        return number

    def _clean_customer(self, row_no, raw, errors) -> dict:
        where = f"{SHEET_CUSTOMERS} row {row_no}"
        c = {
            "Customer_ID": self._text(raw["Customer_ID"]),
            "Customer_Name": self._text(raw["Customer_Name"]),
            "Phone_Number": self._phone(raw["Phone_Number"]),
            "Created_At": self._datetime(raw["Created_At"], "Created_At", where, errors),
        }
        if not c["Customer_ID"]:
            errors.append(f"{where}: Customer_ID is empty")
        if not c["Customer_Name"]:
            errors.append(f"{where}: Customer_Name is empty")
        return c

    def _clean_record(self, row_no, raw, errors) -> dict:
        where = f"{SHEET_RECORDS} row {row_no}"
        r = {}
        for col in RECORD_COLUMNS:
            value = raw[col]
            if col in DATE_COLUMNS:
                r[col] = self._date(value, col, where, errors)
            elif col in DATETIME_COLUMNS:
                r[col] = self._datetime(value, col, where, errors)
            elif col == "Quantity":
                r[col] = self._number(value, col, where, errors)
            elif col == "Medicine_Duration_Days":
                r[col] = self._number(value, col, where, errors, whole=True)
            else:
                r[col] = self._text(value)
        for col in ("Record_ID", "Customer_ID", "Medicine_Name", "Quantity_Unit"):
            if not r[col]:
                errors.append(f"{where}: {col} is empty")
        if raw["Quantity"] in (None, "") or (r["Quantity"] is not None and r["Quantity"] <= 0):
            errors.append(f"{where}: Quantity must be a number greater than zero")
        if raw["Next_Pickup_Date"] in (None, ""):
            errors.append(f"{where}: Next_Pickup_Date is empty")
        if r["Record_Status"] not in (STATUS_ACTIVE, STATUS_ARCHIVED):
            errors.append(f"{where}: Record_Status must be Active or Archived")
        return r

    @staticmethod
    def _check_integrity(customers, records, errors):
        ids = [c["Customer_ID"] for c in customers]
        for dup in sorted({i for i in ids if i and ids.count(i) > 1}):
            errors.append(f"Customer_ID {dup} appears more than once")
        rids = [r["Record_ID"] for r in records]
        for dup in sorted({i for i in rids if i and rids.count(i) > 1}):
            errors.append(f"Record_ID {dup} appears more than once")
        known = set(ids)
        for r in records:
            if r["Customer_ID"] and r["Customer_ID"] not in known:
                errors.append(f"Record {r['Record_ID']} points to unknown customer {r['Customer_ID']}")

    # ----------------------------------------------------------- writing

    def _check_not_open_in_excel(self):
        owner_file = self.path.with_name("~$" + self.path.name)
        if owner_file.exists():
            raise WorkbookError(
                f"{self.path.name} is open in Excel. Close it and try again; nothing was saved. "
                f"(If Excel is already closed, delete the hidden file {owner_file.name}.)")

    def _backups(self) -> list[Path]:
        if not self.backup_dir.exists():
            return []
        return sorted(self.backup_dir.glob(f"{self.path.stem}_*.xlsx"))

    def _backup(self):
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        shutil.copy2(self.path, self.backup_dir / f"{self.path.stem}_{stamp}.xlsx")
        for old in self._backups()[:-self.keep_backups]:
            old.unlink(missing_ok=True)

    def _save(self, data: dict):
        temp = self.path.with_name(f"~tmp_{self.path.name}")
        try:
            try:
                self._write_workbook(data, temp)
            except OSError as exc:
                raise WorkbookError(f"Saving failed ({exc}). The previous workbook is unchanged; "
                                    "nothing was saved.") from None
            # Prove the new file opens and holds exactly what we meant to save
            if self._load(temp) != data:
                raise WorkbookError("Saving was cancelled: the new workbook did not read back "
                                    "correctly. The previous workbook is unchanged.")
            try:
                os.replace(temp, self.path)
            except PermissionError:
                raise WorkbookError(f"{self.path.name} is locked by another program (usually Excel). "
                                    "Close it and try again; nothing was saved.") from None
        finally:
            if temp.exists():
                temp.unlink()

    @staticmethod
    def _write_workbook(data: dict, target: Path):
        wb = Workbook()
        ws = wb.active
        ws.title = SHEET_CUSTOMERS
        ExcelBackend._write_sheet(ws, CUSTOMER_COLUMNS, data["customers"])
        ExcelBackend._write_sheet(wb.create_sheet(SHEET_RECORDS), RECORD_COLUMNS, data["records"])
        wb.save(target)

    @staticmethod
    def _write_sheet(ws, columns, rows):
        ws.append(columns)
        header_font = Font(bold=True, color="FFFFFF")
        header_fill = PatternFill("solid", fgColor="4F5BD5")
        for cell in ws[1]:
            cell.font = header_font
            cell.fill = header_fill

        for row in rows:
            ws.append([row.get(col) for col in columns])
            for col_idx, col in enumerate(columns, start=1):
                cell = ws.cell(row=ws.max_row, column=col_idx)
                if isinstance(cell.value, str) and cell.value.startswith("="):
                    cell.data_type = "s"     # store as text, never as an Excel formula
                if col == "Phone_Number":
                    cell.number_format = "@"
                elif col in DATE_COLUMNS:
                    cell.number_format = "yyyy-mm-dd"
                elif col in DATETIME_COLUMNS:
                    cell.number_format = "yyyy-mm-dd hh:mm:ss"

        for col_idx, col in enumerate(columns, start=1):
            ws.column_dimensions[get_column_letter(col_idx)].width = COLUMN_WIDTHS.get(col, 14)
        ws.freeze_panes = "A2"
        ws.auto_filter.ref = ws.dimensions

    def _missing_message(self) -> str:
        if self._backups():
            return (f"{self.path.name} is missing but backups exist. Restore the newest file from "
                    f"the backups folder (rename it to {self.path.name}) or run "
                    "'python init_workbook.py --new' to start an empty workbook.")
        return f"{self.path.name} is missing. Run 'python init_workbook.py' to create it."
