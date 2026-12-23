"""
Business operations on customers and medicine records.

How this file is organised
--------------------------
* PharmacyStore holds the business rules: ID generation, matching existing
  customers, archiving, choosing due reminders and blocking duplicate
  notifications.
* A *backend* only knows how to load and save two lists of rows
  (customers and records), using exactly the Excel column names, and how to
  make "load -> change -> save" safe so two requests never write at once.

Backends:
* ExcelBackend (excel_store.py) - the real storage, pharmacy_data.xlsx.
* MemoryBackend (below)         - throwaway storage, handy for experiments.
"""

from __future__ import annotations

import copy
import threading
from contextlib import contextmanager
from datetime import date, datetime, timedelta

STATUS_ACTIVE = "Active"
STATUS_ARCHIVED = "Archived"

CUSTOMER_COLUMNS = ["Customer_ID", "Customer_Name", "Phone_Number", "Created_At"]
RECORD_COLUMNS = [
    "Record_ID", "Customer_ID", "Medicine_Name", "Quantity", "Quantity_Unit",
    "Last_Pickup_Date", "Medicine_Duration_Days", "Next_Pickup_Date", "Notes",
    "Record_Status", "Notification_Sent_For", "Notification_Sent_At",
    "Created_At", "Updated_At",
]


# ------------------------------------------------------------------ errors

class StoreError(Exception):
    """A business-rule problem that should be reported to the caller."""
    status_code = 400
    code = None          # machine-readable reason, for the browser/n8n

    def __init__(self, message: str, details: dict | None = None):
        super().__init__(message)
        self.message = message
        self.details = details


class NotFoundError(StoreError):
    status_code = 404


class ConflictError(StoreError):
    status_code = 409


class CustomerConfirmationRequired(ConflictError):
    """The phone number belongs to existing customer(s): staff must choose."""
    code = "customer_confirmation_required"


# ---------------------------------------------------------------- backends

class MemoryBackend:
    """Throwaway in-memory storage (not used by the running app)."""

    def __init__(self):
        self._lock = threading.Lock()
        self._data = {"customers": [], "records": []}

    def read(self) -> dict:
        with self._lock:
            return copy.deepcopy(self._data)

    @contextmanager
    def transaction(self):
        # Changes are made on a copy. The copy replaces the real data only if
        # the whole block finishes without an error, so a failure halfway
        # through never leaves half-changed data behind.
        with self._lock:
            working = copy.deepcopy(self._data)
            yield working
            self._data = working


# ----------------------------------------------------------------- helpers

def _next_id(rows: list[dict], key: str, prefix: str) -> str:
    """Highest existing number + 1, e.g. MED-0007 -> MED-0008."""
    highest = 0
    for row in rows:
        head, _, number = str(row.get(key) or "").partition("-")
        if head == prefix and number.isdigit():
            highest = max(highest, int(number))
    return f"{prefix}-{highest + 1:04d}"


def _iso(value):
    if value in (None, ""):
        return None
    if isinstance(value, datetime):          # check before date (subclass)
        return value.isoformat(timespec="seconds")
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


# ------------------------------------------------------------------- store

class PharmacyStore:
    def __init__(self, backend, reminder_days_ahead: int = 2,
                 upcoming_window_days: int = 7, reminder_lookback_days: int = 7,
                 clock=datetime.now):
        self.backend = backend
        self.reminder_days_ahead = reminder_days_ahead
        self.upcoming_window_days = upcoming_window_days
        self.reminder_lookback_days = reminder_lookback_days
        self._clock = clock          # replaceable in tests ("pretend today is…")

    def now(self) -> datetime:
        return self._clock().replace(microsecond=0)

    def today(self) -> date:
        return self.now().date()

    # ............................................................. reading

    def list_records(self, status: str = "all"):
        data = self.backend.read()
        today = self.today()
        customers = {c["Customer_ID"]: c for c in data["customers"]}
        rows = [
            self._to_api(r, customers, today)
            for r in data["records"]
            if status == "all" or r["Record_Status"].lower() == status
        ]
        rows.sort(key=lambda r: (r["record_status"] != STATUS_ACTIVE,
                                 r["next_pickup_date"], r["customer_name"].casefold()))
        return rows, self._summary(data, today)

    def due_reminders(self) -> list[dict]:
        """
        Active records that have NOT been notified for their current pickup
        date, with a pickup date from 7 days ago up to 2 days ahead.

        Normally a record appears here exactly 2 days before pickup, is
        notified, and never appears again for that date. The wider window is
        the catch-up: if the PC was off on the reminder day, the record is
        still picked up on the next run (days_remaining 1, 0 or negative).
        """
        data = self.backend.read()
        today = self.today()
        first_day = today - timedelta(days=self.reminder_lookback_days)
        last_day = today + timedelta(days=self.reminder_days_ahead)
        customers = {c["Customer_ID"]: c for c in data["customers"]}
        due = []
        for r in data["records"]:
            pickup = r["Next_Pickup_Date"]
            if (r["Record_Status"] == STATUS_ACTIVE
                    and first_day <= pickup <= last_day
                    and r.get("Notification_Sent_For") != pickup):
                c = customers.get(r["Customer_ID"], {})
                days = (pickup - today).days
                due.append({
                    "record_id": r["Record_ID"],
                    "customer_id": r["Customer_ID"],
                    "customer_name": c.get("Customer_Name", ""),
                    "phone_number": c.get("Phone_Number") or "",
                    "medicine_name": r["Medicine_Name"],
                    "quantity": r["Quantity"],
                    "quantity_unit": r["Quantity_Unit"],
                    "last_pickup_date": _iso(r.get("Last_Pickup_Date")),
                    "next_pickup_date": pickup.isoformat(),
                    "days_remaining": days,
                    # "upcoming" (1-2 days ahead), "due_today" or "overdue" (catch-up)
                    "status": "upcoming" if days > 0 else "due_today" if days == 0 else "overdue",
                })
        due.sort(key=lambda d: (d["next_pickup_date"], d["customer_name"].casefold()))
        return due

    # ............................................................. writing

    def add_record(self, clean: dict):
        """Returns (record, customer_action): "linked", "created" or "created_shared_phone"."""
        with self.backend.transaction() as data:
            now = self.now()
            customer, action = self._resolve_customer(data, clean, now)
            record = {
                "Record_ID": _next_id(data["records"], "Record_ID", "MED"),
                "Customer_ID": customer["Customer_ID"],
                "Record_Status": STATUS_ACTIVE,
                "Notification_Sent_For": None,
                "Notification_Sent_At": None,
                "Created_At": now,
                "Updated_At": now,
            }
            self._apply_medicine_fields(record, clean)
            data["records"].append(record)
            result = self._to_api(record, {customer["Customer_ID"]: customer}, now.date())
        return result, action

    def update_record(self, record_id: str, clean: dict) -> dict:
        with self.backend.transaction() as data:
            record = self._find_record(data, record_id)
            if record["Record_Status"] != STATUS_ACTIVE:
                raise ConflictError("Archived records cannot be edited.")

            customer = next(c for c in data["customers"]
                            if c["Customer_ID"] == record["Customer_ID"])

            # An explicit edit by staff. It changes only THIS customer (all of
            # their records), never another customer, even one sharing the phone.
            customer["Customer_Name"] = clean["customer_name"]
            customer["Phone_Number"] = clean["phone_number"]

            self._apply_medicine_fields(record, clean)
            now = self.now()
            record["Updated_At"] = now
            result = self._to_api(record, {customer["Customer_ID"]: customer}, now.date())
        return result

    def archive_record(self, record_id: str) -> dict:
        with self.backend.transaction() as data:
            record = self._find_record(data, record_id)
            if record["Record_Status"] == STATUS_ARCHIVED:
                raise ConflictError(f"Record {record_id} is already archived.")
            now = self.now()
            record["Record_Status"] = STATUS_ARCHIVED
            record["Updated_At"] = now
            customers = {c["Customer_ID"]: c for c in data["customers"]}
            result = self._to_api(record, customers, now.date())
        return result

    def mark_notified(self, record_id: str, pickup_date: date):
        """Returns (record, already_marked). Called by n8n after a toast succeeds."""
        with self.backend.transaction() as data:
            record = self._find_record(data, record_id)
            if record["Record_Status"] != STATUS_ACTIVE:
                raise ConflictError(f"Record {record_id} is archived; not marked.")
            if record["Next_Pickup_Date"] != pickup_date:
                raise ConflictError(
                    f"Pickup date for {record_id} changed to "
                    f"{record['Next_Pickup_Date'].isoformat()}; not marked.")
            already = record.get("Notification_Sent_For") == pickup_date
            if not already:
                record["Notification_Sent_For"] = pickup_date
                record["Notification_Sent_At"] = self.now()
            customers = {c["Customer_ID"]: c for c in data["customers"]}
            result = self._to_api(record, customers, self.today())
        return result, already

    # ............................................................ internals

    def _find_record(self, data: dict, record_id: str) -> dict:
        for r in data["records"]:
            if r["Record_ID"] == record_id:
                return r
        raise NotFoundError(f"Record {record_id} was not found.")

    def _resolve_customer(self, data: dict, clean: dict, now: datetime):
        """
        Customer matching rules (names are NEVER used to match):

        * No phone                         -> always a new customer.
        * Phone not registered             -> new customer.
        * Phone registered, no decision    -> stop and ask staff
                                              (CustomerConfirmationRequired).
        * Staff chose an existing customer -> link to it (customer_id must
                                              be one with this same phone).
        * Staff chose "new customer"       -> new customer sharing the phone.

        An existing customer's name/phone is never changed here.
        """
        customers = data["customers"]
        phone = clean["phone_number"]
        link_id = clean.get("customer_id")
        force_new = clean.get("create_new_customer", False)

        if not phone:
            if link_id:
                raise StoreError("A record can only be linked to an existing customer "
                                 "through a matching phone number.")
            return self._new_customer(customers, clean, now), "created"

        matches = [c for c in customers if c["Phone_Number"] == phone]
        if link_id:
            customer = next((c for c in matches if c["Customer_ID"] == link_id), None)
            if customer is None:
                raise ConflictError(f"Customer {link_id} is not registered with phone "
                                    f"{phone}; the record was not linked.")
            return customer, "linked"
        if not matches:
            return self._new_customer(customers, clean, now), "created"
        if force_new:
            return self._new_customer(customers, clean, now), "created_shared_phone"

        raise CustomerConfirmationRequired(
            f"Phone {phone} is already registered. Confirm whether this medicine "
            "belongs to an existing customer.",
            {"phone_number": phone,
             "entered_name": clean["customer_name"],
             "candidates": [self._candidate(c, data["records"]) for c in matches]})

    @staticmethod
    def _new_customer(customers: list, clean: dict, now: datetime) -> dict:
        customer = {
            "Customer_ID": _next_id(customers, "Customer_ID", "CUST"),
            "Customer_Name": clean["customer_name"],
            "Phone_Number": clean["phone_number"],
            "Created_At": now,
        }
        customers.append(customer)
        return customer

    @staticmethod
    def _candidate(customer: dict, records: list) -> dict:
        active = [r["Medicine_Name"] for r in records
                  if r["Customer_ID"] == customer["Customer_ID"]
                  and r["Record_Status"] == STATUS_ACTIVE]
        return {
            "customer_id": customer["Customer_ID"],
            "customer_name": customer["Customer_Name"],
            "phone_number": customer["Phone_Number"],
            "active_medicines": active,
            "customer_since": _iso(customer.get("Created_At")),
        }

    @staticmethod
    def _apply_medicine_fields(record: dict, clean: dict) -> None:
        record["Medicine_Name"] = clean["medicine_name"]
        record["Quantity"] = clean["quantity"]
        record["Quantity_Unit"] = clean["quantity_unit"]
        record["Last_Pickup_Date"] = clean["last_pickup_date"]
        record["Medicine_Duration_Days"] = clean["medicine_duration_days"]
        record["Next_Pickup_Date"] = clean["next_pickup_date"]
        record["Notes"] = clean["notes"]
        # Notification_Sent_For is NOT reset: if the pickup date changes, it
        # no longer matches, so the new date gets its own reminder.

    def _summary(self, data: dict, today: date) -> dict:
        active = [r for r in data["records"] if r["Record_Status"] == STATUS_ACTIVE]
        days = [(r["Next_Pickup_Date"] - today).days for r in active]
        return {
            "today": today.isoformat(),
            "total_customers": len(data["customers"]),
            "active_records": len(active),
            # Upcoming: today .. today+7 | Due in 2 days: exactly today+2 | Overdue: before today
            "upcoming_reminders": sum(1 for d in days if 0 <= d <= self.upcoming_window_days),
            "due_in_2_days": sum(1 for d in days if d == self.reminder_days_ahead),
            "overdue_pickups": sum(1 for d in days if d < 0),
            "upcoming_window_days": self.upcoming_window_days,
            "reminder_days_ahead": self.reminder_days_ahead,
        }

    @staticmethod
    def _to_api(record: dict, customers: dict, today: date) -> dict:
        c = customers.get(record["Customer_ID"], {})
        pickup = record["Next_Pickup_Date"]
        return {
            "record_id": record["Record_ID"],
            "customer_id": record["Customer_ID"],
            "customer_name": c.get("Customer_Name", ""),
            "phone_number": c.get("Phone_Number") or "",
            "medicine_name": record["Medicine_Name"],
            "quantity": record["Quantity"],
            "quantity_unit": record["Quantity_Unit"],
            "last_pickup_date": _iso(record.get("Last_Pickup_Date")),
            "medicine_duration_days": record.get("Medicine_Duration_Days"),
            "next_pickup_date": _iso(pickup),
            "days_remaining": (pickup - today).days,
            "notes": record.get("Notes") or "",
            "record_status": record["Record_Status"],
            "notification_sent_for": _iso(record.get("Notification_Sent_For")),
            "notification_sent_at": _iso(record.get("Notification_Sent_At")),
            "created_at": _iso(record.get("Created_At")),
            "updated_at": _iso(record.get("Updated_At")),
        }
