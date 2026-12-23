"""
Realistic sample records, with dates relative to today so the dashboard
always shows something due in 2 days, something overdue, and so on.

Records go through the same validation and store code as real input,
including the customer-matching rules (a second medicine for the same
customer is linked explicitly, the way staff confirm it in the form).
"""

from datetime import timedelta

from validation import validate_record_payload

# (customer, phone, medicine, qty, unit, method, date_offset_days, duration, notes)
# manual    -> next pickup = today + offset
# calculate -> last pickup = today + offset, next = last + duration
SAMPLES = [
    ("Ahmed Ali", "01012345678", "Amlodipine 5mg", 1, "Box / Pack", "calculate", -28, 30, "Regular blood pressure medicine"),
    ("Ahmed Ali", "01012345678", "Atorvastatin 20mg", 1, "Box / Pack", "manual", 12, None, ""),
    ("Mona Hassan", "01098765432", "Metformin 500mg", 2, "Box / Pack", "calculate", -58, 60, ""),
    ("Sara Ahmed", "+20 105 566 7788", "Levothyroxine 50mcg", 1, "Box / Pack", "calculate", -29, 30, "Prefers morning pickup"),
    ("Khaled Mohamed", "01122334455", "Losartan 50mg", 1, "Box / Pack", "manual", 5, None, ""),
    ("Youssef Ibrahim", "", "Insulin Glargine 100 IU/ml", 1, "Box / Pack", "manual", -3, None, "Call before ordering"),
    ("Nour El-Sayed", "01234567890", "Omeprazole 20mg", 2, "Strip", "manual", 20, None, ""),
    ("Hany Farouk", "01511223344", "Salbutamol Inhaler", 1, "Piece", "calculate", -10, 30, ""),
    ("Hany Farouk", "01511223344", "Amoxicillin 500mg", 1, "Box / Pack", "manual", 2, None, "Short course - archived sample"),
]


def seed(store) -> int:
    today = store.today()
    customer_by_phone = {}
    for name, phone, med, qty, unit, method, offset, duration, notes in SAMPLES:
        payload = {"customer_name": name, "phone_number": phone, "medicine_name": med,
                   "quantity": qty, "quantity_unit": unit, "pickup_method": method,
                   "notes": notes}
        day = (today + timedelta(days=offset)).isoformat()
        if method == "manual":
            payload["next_pickup_date"] = day
        else:
            payload["last_pickup_date"] = day
            payload["medicine_duration_days"] = duration
        clean = validate_record_payload(payload, today)
        if clean["phone_number"] in customer_by_phone:
            clean["customer_id"] = customer_by_phone[clean["phone_number"]]
        record, _ = store.add_record(clean)
        if clean["phone_number"]:
            customer_by_phone[clean["phone_number"]] = record["customer_id"]
        if "archived sample" in notes:
            store.archive_record(record["record_id"])
    return len(SAMPLES)
