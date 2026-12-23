"""
Input validation.

Every value that arrives from the browser or from n8n is checked here before
it reaches the store. The browser also validates (for quick feedback), but
the server never trusts that: a request can always be sent without the page.

Each validator returns a *clean* dictionary (trimmed text, real dates, real
numbers) or raises ValidationError with one message per invalid field.
"""

from __future__ import annotations

import math
import re
from datetime import date, timedelta

QUANTITY_UNITS = ("Box / Pack", "Strip", "Bottle", "Piece", "Other")
PICKUP_METHODS = ("manual", "calculate")

# Egyptian mobile: 010, 011, 012 or 015 followed by 8 digits
EGYPT_MOBILE = re.compile(r"^01[0125]\d{8}$")
ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
RECORD_ID = re.compile(r"^MED-\d{4,}$")
CUSTOMER_ID = re.compile(r"^CUST-\d{4,}$")

MAX_DURATION_DAYS = 365
MAX_QUANTITY = 10_000


class ValidationError(Exception):
    """Raised with a {field_name: message} dictionary."""

    def __init__(self, errors: dict[str, str]):
        super().__init__("Validation failed")
        self.errors = errors


# ---------------------------------------------------------------- helpers

def _text(value) -> str:
    """Trim and collapse repeated spaces. None becomes an empty string."""
    if value is None:
        return ""
    if not isinstance(value, str):
        value = str(value)
    return " ".join(value.split())


def normalize_phone(raw: str) -> str:
    """
    Local and international forms become the same local form:
    '01012345678', '+201012345678', '+20 101-234-5678', '00201012345678'
    -> '01012345678'
    """
    compact = re.sub(r"[\s\-().]", "", raw)
    if compact.startswith("+20"):
        compact = "0" + compact[3:]
    elif compact.startswith("0020"):
        compact = "0" + compact[4:]
    return compact


def _parse_date(value, field, label, errors) -> date | None:
    if value in (None, ""):
        errors[field] = f"{label} is required."
        return None
    if not isinstance(value, str) or not ISO_DATE.match(value):
        errors[field] = f"{label} must be a date in YYYY-MM-DD format."
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        errors[field] = f"{label} is not a real calendar date."
        return None


def _parse_quantity(value, errors):
    if value in (None, ""):
        errors["quantity"] = "Quantity is required."
        return None
    if isinstance(value, bool):
        errors["quantity"] = "Quantity must be a number."
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        errors["quantity"] = "Quantity must be a number."
        return None
    if not math.isfinite(number) or number <= 0:
        errors["quantity"] = "Quantity must be greater than zero."
        return None
    if number > MAX_QUANTITY:
        errors["quantity"] = f"Quantity cannot be more than {MAX_QUANTITY}."
        return None
    number = round(number, 2)
    return int(number) if number.is_integer() else number


def _parse_duration(value, errors):
    field = "medicine_duration_days"
    if value in (None, ""):
        errors[field] = "Medicine duration is required."
        return None
    if isinstance(value, bool):
        errors[field] = "Duration must be a whole number of days."
        return None
    if isinstance(value, str):
        value = value.strip()
        if not value.isdigit():
            errors[field] = "Duration must be a whole number of days."
            return None
        value = int(value)
    elif isinstance(value, float):
        if not value.is_integer():
            errors[field] = "Duration must be a whole number of days."
            return None
        value = int(value)
    elif not isinstance(value, int):
        errors[field] = "Duration must be a whole number of days."
        return None
    if not 1 <= value <= MAX_DURATION_DAYS:
        errors[field] = f"Duration must be between 1 and {MAX_DURATION_DAYS} days."
        return None
    return value


# ------------------------------------------------------------- validators

def validate_record_payload(data, today: date) -> dict:
    """Validate the body of POST /api/records and PUT /api/records/<id>."""
    if not isinstance(data, dict):
        raise ValidationError({"body": "Request body must be a JSON object."})

    errors: dict[str, str] = {}

    # Customer
    name = _text(data.get("customer_name"))
    if not name:
        errors["customer_name"] = "Customer name is required."
    elif len(name) < 2:
        errors["customer_name"] = "Customer name is too short."
    elif len(name) > 100:
        errors["customer_name"] = "Customer name must be 100 characters or fewer."

    phone_raw = _text(data.get("phone_number"))
    phone = normalize_phone(phone_raw) if phone_raw else ""
    if phone and not EGYPT_MOBILE.match(phone):
        errors["phone_number"] = ("Enter a valid Egyptian mobile number: "
                                  "01012345678 or +201012345678.")

    # Customer link decision (only sent after staff confirm a phone match)
    customer_id = _text(data.get("customer_id"))
    if customer_id and not CUSTOMER_ID.match(customer_id):
        errors["customer_id"] = "customer_id must look like CUST-0001."
    create_new = data.get("create_new_customer", False)
    if create_new not in (True, False):
        errors["create_new_customer"] = "create_new_customer must be true or false."
        create_new = False
    if customer_id and create_new:
        errors["customer_id"] = "Choose either an existing customer or a new customer, not both."

    # Medicine
    medicine = _text(data.get("medicine_name"))
    if not medicine:
        errors["medicine_name"] = "Medicine name is required."
    elif len(medicine) > 150:
        errors["medicine_name"] = "Medicine name must be 150 characters or fewer."

    quantity = _parse_quantity(data.get("quantity"), errors)

    unit = data.get("quantity_unit")
    if unit not in QUANTITY_UNITS:
        errors["quantity_unit"] = "Choose a unit: " + ", ".join(QUANTITY_UNITS) + "."

    # Pickup
    method = data.get("pickup_method")
    last_pickup = duration = next_pickup = None
    if method not in PICKUP_METHODS:
        errors["pickup_method"] = "Choose how to set the next pickup date."
    elif method == "manual":
        next_pickup = _parse_date(data.get("next_pickup_date"), "next_pickup_date",
                                  "Next pickup date", errors)
        if next_pickup and not (today - timedelta(days=365) <= next_pickup
                                <= today + timedelta(days=730)):
            errors["next_pickup_date"] = ("Next pickup date must be within the last year "
                                          "or the next two years.")
            next_pickup = None
    else:  # calculate
        last_pickup = _parse_date(data.get("last_pickup_date"), "last_pickup_date",
                                  "Last pickup date", errors)
        if last_pickup and last_pickup > today:
            errors["last_pickup_date"] = "Last pickup date cannot be in the future."
            last_pickup = None
        elif last_pickup and last_pickup < today - timedelta(days=730):
            errors["last_pickup_date"] = "Last pickup date is more than two years ago."
            last_pickup = None
        duration = _parse_duration(data.get("medicine_duration_days"), errors)
        if last_pickup and duration:
            # The business formula: Next Pickup = Last Pickup + Duration
            next_pickup = last_pickup + timedelta(days=duration)

    # Notes (keeps line breaks, only trims the ends)
    notes = data.get("notes") or ""
    if not isinstance(notes, str):
        errors["notes"] = "Notes must be text."
        notes = ""
    notes = notes.strip()
    if len(notes) > 500:
        errors["notes"] = "Notes must be 500 characters or fewer."

    if errors:
        raise ValidationError(errors)

    return {
        "customer_name": name,
        "phone_number": phone,
        "medicine_name": medicine,
        "quantity": quantity,
        "quantity_unit": unit,
        "pickup_method": method,
        "last_pickup_date": last_pickup,
        "medicine_duration_days": duration,
        "next_pickup_date": next_pickup,
        "notes": notes,
        "customer_id": customer_id or None,
        "create_new_customer": create_new,
    }


def validate_mark_notified(data) -> dict:
    """Validate the body of POST /api/reminders/mark-notified."""
    if not isinstance(data, dict):
        raise ValidationError({"body": "Request body must be a JSON object."})
    errors: dict[str, str] = {}

    record_id = _text(data.get("record_id"))
    if not record_id:
        errors["record_id"] = "record_id is required."
    elif not RECORD_ID.match(record_id):
        errors["record_id"] = "record_id must look like MED-0001."

    pickup = _parse_date(data.get("next_pickup_date"), "next_pickup_date",
                         "next_pickup_date", errors)
    if errors:
        raise ValidationError(errors)
    return {"record_id": record_id, "next_pickup_date": pickup}
