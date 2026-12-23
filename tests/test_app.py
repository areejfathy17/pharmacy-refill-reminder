"""
Automated tests (real .xlsx files in a temporary folder).

Run from the project folder:
    python -m unittest discover -s tests -v

Nothing here touches your real pharmacy_data.xlsx, backups or settings.
"""

import os
import shutil
import sys
import tempfile
import threading
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from openpyxl import load_workbook                       # noqa: E402

import sample_data                                       # noqa: E402
from app import create_app, create_reminder_api          # noqa: E402
from auth import SettingsFile, set_pin                   # noqa: E402
from excel_store import ExcelBackend, WorkbookError      # noqa: E402
from store import PharmacyStore                          # noqa: E402

PIN = "2468"
TODAY = datetime(2026, 11, 2, 9, 0)
AJAX = {"X-Requested-With": "fetch"}


class Clock:
    """A fake clock so tests can say 'pretend today is ...'."""

    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, days):
        self.now += timedelta(days=days)


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.xlsx = self.dir / "pharmacy_data.xlsx"
        self.backups = self.dir / "backups"
        self.clock = Clock(TODAY)
        self.backend = ExcelBackend(self.xlsx, self.backups, keep_backups=200, lock_timeout=5)
        self.backend.initialize()
        self.store = PharmacyStore(self.backend, clock=self.clock)
        self.settings = SettingsFile(self.dir / "instance" / "settings.json")
        set_pin(self.settings, PIN)
        self.app = create_app(self.store, self.settings)
        self.client = self.app.test_client()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    # helpers
    def login(self, client=None):
        client = client or self.client
        r = client.post("/login", data={"pin": PIN})
        self.assertEqual(r.status_code, 302)
        return client

    def post(self, url, payload=None):
        return self.client.post(url, json=payload, headers=AJAX)

    def put(self, url, payload):
        return self.client.put(url, json=payload, headers=AJAX)

    def record(self, **overrides):
        payload = {"customer_name": "Ahmed Ali", "phone_number": "01012345678",
                   "medicine_name": "Amlodipine 5mg", "quantity": 1, "quantity_unit": "Box / Pack",
                   "pickup_method": "manual", "next_pickup_date": "2026-11-04", "notes": ""}
        payload.update(overrides)
        return payload

    def days(self, n):
        return (self.clock.now.date() + timedelta(days=n)).isoformat()

    def sheet_rows(self, sheet):
        wb = load_workbook(self.xlsx)
        rows = list(wb[sheet].iter_rows(values_only=True))
        wb.close()
        return rows


# --------------------------------------------------------------- workbook

class WorkbookTests(Base):
    def test_new_workbook_has_exact_sheets_and_columns(self):
        wb = load_workbook(self.xlsx)
        self.assertEqual(wb.sheetnames, ["Customers", "Medicine_Records"])
        self.assertEqual([c.value for c in wb["Customers"][1]],
                         ["Customer_ID", "Customer_Name", "Phone_Number", "Created_At"])
        self.assertEqual([c.value for c in wb["Medicine_Records"][1]], [
            "Record_ID", "Customer_ID", "Medicine_Name", "Quantity", "Quantity_Unit",
            "Last_Pickup_Date", "Medicine_Duration_Days", "Next_Pickup_Date", "Notes",
            "Record_Status", "Notification_Sent_For", "Notification_Sent_At",
            "Created_At", "Updated_At"])

    def test_record_is_written_to_excel_with_correct_types(self):
        self.login()
        r = self.post("/api/records", self.record(pickup_method="calculate", next_pickup_date=None,
                                                  last_pickup_date="2026-10-20",
                                                  medicine_duration_days=30, notes="=HYPERLINK(1)"))
        self.assertEqual(r.status_code, 201, r.get_json())
        cust = self.sheet_rows("Customers")[1]
        self.assertEqual(cust[:3], ("CUST-0001", "Ahmed Ali", "01012345678"))   # leading 0 kept
        rec = self.sheet_rows("Medicine_Records")[1]
        self.assertEqual(rec[0], "MED-0001")
        self.assertEqual(rec[5].date(), date(2026, 10, 20))
        self.assertEqual(rec[6], 30)
        self.assertEqual(rec[7].date(), date(2026, 11, 19))       # 20 Oct + 30 days
        self.assertEqual(rec[8], "=HYPERLINK(1)")                  # stays text, not a formula
        wb = load_workbook(self.xlsx)
        self.assertEqual(wb["Medicine_Records"]["I2"].data_type, "s")
        self.assertEqual(wb["Customers"]["C2"].number_format, "@")

    def test_backup_before_each_change_and_none_for_no_change(self):
        self.login()
        self.assertEqual(len(self.backend.list_backups()), 0)
        rid = self.post("/api/records", self.record()).get_json()["data"]["record_id"]
        self.assertEqual(len(self.backend.list_backups()), 1)
        self.post("/api/reminders/mark-notified", {"record_id": rid, "next_pickup_date": "2026-11-04"})
        self.assertEqual(len(self.backend.list_backups()), 2)
        # repeating the same mark changes nothing -> no extra backup or save
        self.post("/api/reminders/mark-notified", {"record_id": rid, "next_pickup_date": "2026-11-04"})
        self.assertEqual(len(self.backend.list_backups()), 2)

    def test_backup_rotation_keeps_newest(self):
        backend = ExcelBackend(self.xlsx, self.backups, keep_backups=3)
        store = PharmacyStore(backend, clock=self.clock)
        for i in range(6):
            store.add_record(self._clean(f"Med {i}", phone=""))
        self.assertEqual(len(backend.list_backups()), 3)

    def _clean(self, med, phone="01012345678"):
        from validation import validate_record_payload
        return validate_record_payload(self.record(medicine_name=med, phone_number=phone),
                                       self.clock.now.date())

    def test_corrupted_workbook_is_reported_and_never_overwritten(self):
        self.login()
        self.post("/api/records", self.record())
        self.xlsx.write_bytes(b"this is not an xlsx file")
        before = self.xlsx.read_bytes()
        r = self.client.get("/api/records")
        self.assertEqual(r.status_code, 503)
        self.assertEqual(r.get_json()["code"], "workbook_error")
        self.assertIn("backups", r.get_json()["error"])
        r = self.post("/api/records", self.record(phone_number=""))
        self.assertEqual(r.status_code, 503)
        self.assertEqual(self.xlsx.read_bytes(), before)

    def test_changed_columns_are_refused(self):
        wb = load_workbook(self.xlsx)
        wb["Customers"]["B1"] = "Name"
        wb.save(self.xlsx)
        self.login()
        r = self.client.get("/api/records")
        self.assertEqual(r.status_code, 503)
        self.assertIn("columns were changed", r.get_json()["error"])

    def test_invalid_cell_values_are_refused_with_row_numbers(self):
        self.login()
        self.post("/api/records", self.record())
        wb = load_workbook(self.xlsx)
        wb["Medicine_Records"]["H2"] = "next week"
        wb.save(self.xlsx)
        r = self.client.get("/api/records")
        self.assertEqual(r.status_code, 503)
        self.assertIn("Medicine_Records row 2", r.get_json()["error"])

    def test_values_typed_in_excel_are_understood(self):
        self.login()
        self.post("/api/records", self.record())
        wb = load_workbook(self.xlsx)
        wb["Customers"]["C2"] = 1012345678          # Excel dropped the leading zero
        wb.save(self.xlsx)
        rec = self.client.get("/api/records").get_json()["data"][0]
        self.assertEqual(rec["phone_number"], "01012345678")

    def test_missing_workbook_is_not_recreated_while_running(self):
        self.login()
        self.post("/api/records", self.record())
        self.xlsx.unlink()
        r = self.client.get("/api/records")
        self.assertEqual(r.status_code, 503)
        self.assertIn("backups exist", r.get_json()["error"])
        self.assertFalse(self.xlsx.exists())

    def test_startup_refuses_to_create_empty_workbook_when_backups_exist(self):
        self.login()
        self.post("/api/records", self.record())
        self.xlsx.unlink()
        with self.assertRaises(WorkbookError):
            ExcelBackend(self.xlsx, self.backups).initialize()
        self.assertFalse(self.xlsx.exists())

    def test_workbook_open_in_excel_blocks_writes_but_not_reads(self):
        self.login()
        self.post("/api/records", self.record())
        (self.dir / "~$pharmacy_data.xlsx").write_text("owner")
        before = self.xlsx.read_bytes()
        r = self.post("/api/records", self.record(phone_number=""))
        self.assertEqual(r.status_code, 503)
        self.assertIn("open in Excel", r.get_json()["error"])
        self.assertEqual(self.xlsx.read_bytes(), before)
        self.assertEqual(self.client.get("/api/records").status_code, 200)

    def test_failed_save_leaves_previous_workbook_intact(self):
        self.login()
        self.post("/api/records", self.record())
        before = self.xlsx.read_bytes()
        original = ExcelBackend._write_workbook

        def broken(data, target):
            Path(target).write_bytes(b"half written")
            raise OSError("disk full")

        ExcelBackend._write_workbook = staticmethod(broken)
        try:
            r = self.post("/api/records", self.record(phone_number=""))
        finally:
            ExcelBackend._write_workbook = staticmethod(original)
        self.assertEqual(r.status_code, 503)
        self.assertIn("nothing was saved", r.get_json()["error"])
        self.assertEqual(self.xlsx.read_bytes(), before)
        self.assertEqual(len(list(self.dir.glob("~tmp_*"))), 0)
        self.assertEqual(self.client.get("/api/records").get_json()["count"], 1)

    def test_simultaneous_writes_from_two_app_copies(self):
        """Two separate backends on one file (like two running apps) + threads."""
        stores = [PharmacyStore(ExcelBackend(self.xlsx, self.backups, lock_timeout=60),
                                clock=self.clock) for _ in range(2)]
        errors = []

        def worker(store, n):
            try:
                for i in range(6):
                    store.add_record(self._clean(f"Worker {n} med {i}", phone=""))
            except Exception as exc:   # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(stores[n % 2], n)) for n in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        data = self.backend.read()
        ids = [r["Record_ID"] for r in data["records"]]
        self.assertEqual(len(ids), 24)
        self.assertEqual(len(set(ids)), 24)                       # no duplicate IDs
        self.assertEqual(len({c["Customer_ID"] for c in data["customers"]}), 24)


# ------------------------------------------------------------------- CRUD

class CrudTests(Base):
    def setUp(self):
        super().setUp()
        self.login()

    def test_add_list_edit_archive(self):
        r = self.post("/api/records", self.record())
        self.assertEqual(r.status_code, 201)
        rid = r.get_json()["data"]["record_id"]

        lst = self.client.get("/api/records").get_json()
        self.assertEqual(lst["count"], 1)
        self.assertEqual(lst["data"][0]["days_remaining"], 2)

        r = self.put(f"/api/records/{rid}", self.record(medicine_name="Amlodipine 10mg",
                                                       quantity="2", quantity_unit="Strip",
                                                       next_pickup_date="2026-11-10", notes="dose changed"))
        self.assertEqual(r.status_code, 200, r.get_json())
        d = r.get_json()["data"]
        self.assertEqual((d["medicine_name"], d["quantity"], d["quantity_unit"], d["next_pickup_date"]),
                         ("Amlodipine 10mg", 2, "Strip", "2026-11-10"))
        self.assertEqual(self.sheet_rows("Medicine_Records")[1][2], "Amlodipine 10mg")

        r = self.post(f"/api/records/{rid}/archive")
        self.assertEqual(r.get_json()["data"]["record_status"], "Archived")
        self.assertEqual(self.sheet_rows("Medicine_Records")[1][9], "Archived")
        self.assertEqual(self.post(f"/api/records/{rid}/archive").status_code, 409)
        self.assertEqual(self.put(f"/api/records/{rid}", self.record()).status_code, 409)
        self.assertEqual(self.client.get("/api/records?status=archived").get_json()["count"], 1)
        self.assertEqual(self.client.get("/api/records?status=active").get_json()["count"], 0)

    def test_calculated_next_pickup_date(self):
        r = self.post("/api/records", self.record(pickup_method="calculate", next_pickup_date=None,
                                                  last_pickup_date="2026-10-03",
                                                  medicine_duration_days="30"))
        self.assertEqual(r.get_json()["data"]["next_pickup_date"], "2026-11-02")
        self.assertEqual(r.get_json()["data"]["medicine_duration_days"], 30)

    def test_validation_errors(self):
        r = self.post("/api/records", {"customer_name": "", "phone_number": "123",
                                       "medicine_name": "", "quantity": 0, "quantity_unit": "Kg",
                                       "pickup_method": "calculate",
                                       "last_pickup_date": "2026-12-01",
                                       "medicine_duration_days": "30.5"})
        self.assertEqual(r.status_code, 400)
        self.assertTrue({"customer_name", "phone_number", "medicine_name", "quantity",
                         "quantity_unit", "last_pickup_date", "medicine_duration_days"}
                        <= set(r.get_json()["errors"]))
        r = self.client.post("/api/records", data="not json", content_type="text/plain", headers=AJAX)
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.post("/api/records", self.record(next_pickup_date="2026-02-30")).status_code, 400)
        self.assertEqual(len(self.backend.read()["records"]), 0)    # nothing written

    def test_unknown_routes_and_records(self):
        self.assertEqual(self.put("/api/records/MED-9999", self.record()).status_code, 404)
        self.assertEqual(self.post("/api/records/MED-9999/archive").status_code, 404)
        r = self.client.get("/api/nothing")
        self.assertEqual((r.status_code, r.get_json()["success"]), (404, False))
        self.assertEqual(self.client.delete("/api/records", headers=AJAX).status_code, 405)
        self.assertEqual(self.client.get("/api/records?status=nope").status_code, 400)


# -------------------------------------------------------- customer matching

class CustomerMatchingTests(Base):
    def setUp(self):
        super().setUp()
        self.login()

    def customers(self):
        return self.backend.read()["customers"]

    def test_phone_formats(self):
        valid = {"01012345678": "01012345678", "+201012345678": "01012345678",
                 "+20 101 234 5678": "01012345678", "0020-101-234-5678": "01012345678",
                 "01112345678": "01112345678", "01212345678": "01212345678",
                 "+201512345678": "01512345678"}
        for phone, stored in valid.items():
            r = self.post("/api/records", self.record(phone_number=phone, create_new_customer=True))
            self.assertEqual(r.status_code, 201, (phone, r.get_json()))
            self.assertEqual(r.get_json()["data"]["phone_number"], stored)
        for phone in ["0101234567", "010123456789", "01312345678", "+2001012345678", "12345678901", "abc"]:
            r = self.post("/api/records", self.record(phone_number=phone))
            self.assertEqual(r.status_code, 400, phone)
            self.assertIn("phone_number", r.get_json()["errors"])

    def test_international_and_local_formats_match_the_same_customer(self):
        self.post("/api/records", self.record(phone_number="01012345678"))
        r = self.post("/api/records", self.record(phone_number="+20 1012345678", medicine_name="X"))
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.get_json()["code"], "customer_confirmation_required")

    def test_no_phone_always_creates_new_customer_even_with_same_name(self):
        self.post("/api/records", self.record(phone_number=""))
        r = self.post("/api/records", self.record(phone_number="", medicine_name="Other"))
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.get_json()["customer_action"], "created")
        self.assertEqual([c["Customer_Name"] for c in self.customers()], ["Ahmed Ali", "Ahmed Ali"])

    def test_same_name_different_phone_is_a_different_customer(self):
        self.post("/api/records", self.record(phone_number="01012345678"))
        r = self.post("/api/records", self.record(phone_number="01198765432"))
        self.assertEqual(r.status_code, 201)
        self.assertEqual(len(self.customers()), 2)

    def test_phone_match_requires_confirmation_and_saves_nothing(self):
        self.post("/api/records", self.record())
        backups = len(self.backend.list_backups())
        r = self.post("/api/records", self.record(customer_name="A. Ali", medicine_name="Aspirin"))
        body = r.get_json()
        self.assertEqual(r.status_code, 409)
        self.assertEqual(body["code"], "customer_confirmation_required")
        cand = body["details"]["candidates"]
        self.assertEqual(len(cand), 1)
        self.assertEqual(cand[0]["customer_id"], "CUST-0001")
        self.assertEqual(cand[0]["active_medicines"], ["Amlodipine 5mg"])
        self.assertEqual(body["details"]["entered_name"], "A. Ali")
        self.assertEqual(len(self.backend.read()["records"]), 1)
        self.assertEqual(len(self.backend.list_backups()), backups)

    def test_confirmed_link_never_changes_existing_customer(self):
        self.post("/api/records", self.record())
        r = self.post("/api/records", self.record(customer_name="Different Spelling",
                                                  medicine_name="Aspirin", customer_id="CUST-0001"))
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.get_json()["customer_action"], "linked")
        self.assertEqual(r.get_json()["data"]["customer_name"], "Ahmed Ali")
        self.assertEqual(self.customers(), [{"Customer_ID": "CUST-0001", "Customer_Name": "Ahmed Ali",
                                             "Phone_Number": "01012345678",
                                             "Created_At": TODAY}])

    def test_different_person_with_shared_phone(self):
        self.post("/api/records", self.record())
        r = self.post("/api/records", self.record(customer_name="Fatma Ali", medicine_name="Insulin",
                                                  create_new_customer=True))
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.get_json()["customer_action"], "created_shared_phone")
        self.assertEqual(len(self.customers()), 2)
        # the next record with this phone must offer BOTH customers
        r = self.post("/api/records", self.record(medicine_name="Third"))
        self.assertEqual(len(r.get_json()["details"]["candidates"]), 2)

    def test_link_is_only_allowed_to_a_customer_with_the_same_phone(self):
        self.post("/api/records", self.record())
        self.post("/api/records", self.record(customer_name="Mona", phone_number="01098765432"))
        r = self.post("/api/records", self.record(phone_number="01098765432", customer_id="CUST-0001"))
        self.assertEqual(r.status_code, 409)
        r = self.post("/api/records", self.record(phone_number="", customer_id="CUST-0001"))
        self.assertEqual(r.status_code, 400)
        r = self.post("/api/records", self.record(customer_id="CUST-0001", create_new_customer=True))
        self.assertEqual(r.status_code, 400)
        self.assertEqual(len(self.backend.read()["records"]), 2)

    def test_edit_changes_only_that_customer(self):
        self.post("/api/records", self.record())
        self.post("/api/records", self.record(customer_name="Fatma Ali", create_new_customer=True,
                                              medicine_name="Insulin"))
        r = self.put("/api/records/MED-0002", self.record(customer_name="Fatma Mahmoud",
                                                          medicine_name="Insulin"))
        self.assertEqual(r.status_code, 200)
        names = {c["Customer_ID"]: c["Customer_Name"] for c in self.customers()}
        self.assertEqual(names, {"CUST-0001": "Ahmed Ali", "CUST-0002": "Fatma Mahmoud"})


# ------------------------------------------------- reminders and catch-up

class ReminderTests(Base):
    def setUp(self):
        super().setUp()
        self.login()

    def due(self, client=None):
        return (client or self.client).get("/api/reminders/due").get_json()

    def add(self, offset_days, phone="", status_archive=False, **kw):
        r = self.post("/api/records", self.record(phone_number=phone,
                                                  next_pickup_date=self.days(offset_days), **kw))
        rid = r.get_json()["data"]["record_id"]
        if status_archive:
            self.post(f"/api/records/{rid}/archive")
        return rid

    def test_due_list_window_and_fields(self):
        due2 = self.add(2)
        self.add(3)                              # too early
        self.add(2, status_archive=True)         # archived
        overdue = self.add(-3)                   # missed while PC was off
        self.add(-8)                             # older than the 7-day catch-up
        body = self.due()
        ids = [d["record_id"] for d in body["data"]]
        self.assertEqual(ids, [overdue, due2])
        for item in body["data"]:
            self.assertTrue({"record_id", "customer_name", "phone_number", "medicine_name",
                             "quantity", "quantity_unit", "next_pickup_date",
                             "days_remaining"} <= set(item))
        self.assertEqual(body["data"][0]["days_remaining"], -3)

    def test_catch_up_after_pc_was_off_and_no_duplicates(self):
        rid = self.add(2)
        self.assertEqual([d["record_id"] for d in self.due()["data"]], [rid])
        self.clock.advance(3)                    # PC off 3 days; pickup was yesterday
        item = self.due()["data"][0]
        self.assertEqual((item["record_id"], item["days_remaining"]), (rid, -1))
        r = self.post("/api/reminders/mark-notified", {"record_id": rid,
                                                        "next_pickup_date": item["next_pickup_date"]})
        self.assertFalse(r.get_json()["already_notified"])
        self.assertEqual(self.due()["count"], 0)
        self.clock.advance(1)                    # next day: still not repeated
        self.assertEqual(self.due()["count"], 0)

    def test_mark_notified_rules(self):
        rid = self.add(2)
        pickup = self.days(2)
        r = self.post("/api/reminders/mark-notified", {"record_id": rid, "next_pickup_date": pickup})
        self.assertEqual(r.status_code, 200)
        r = self.post("/api/reminders/mark-notified", {"record_id": rid, "next_pickup_date": pickup})
        self.assertTrue(r.get_json()["already_notified"])
        row = self.sheet_rows("Medicine_Records")[1]
        self.assertEqual(row[10].date().isoformat(), pickup)        # Notification_Sent_For
        self.assertIsNotNone(row[11])                               # Notification_Sent_At
        self.assertEqual(self.post("/api/reminders/mark-notified",
                                   {"record_id": rid, "next_pickup_date": self.days(5)}).status_code, 409)
        self.assertEqual(self.post("/api/reminders/mark-notified",
                                   {"record_id": "MED-9999", "next_pickup_date": pickup}).status_code, 404)
        self.assertEqual(self.post("/api/reminders/mark-notified",
                                   {"record_id": "bad", "next_pickup_date": "x"}).status_code, 400)

    def test_new_pickup_date_gets_its_own_reminder(self):
        rid = self.add(2)
        self.post("/api/reminders/mark-notified", {"record_id": rid, "next_pickup_date": self.days(2)})
        self.put(f"/api/records/{rid}", self.record(phone_number="", next_pickup_date=self.days(1)))
        self.assertEqual([d["record_id"] for d in self.due()["data"]], [rid])

    def test_dashboard_definitions(self):
        for offset in (-2, -1, 0, 2, 2, 7, 8):
            self.add(offset)
        self.add(2, status_archive=True)
        s = self.client.get("/api/records").get_json()["summary"]
        self.assertEqual(s["upcoming_reminders"], 4)      # 0, 2, 2, 7
        self.assertEqual(s["due_in_2_days"], 2)           # exactly +2, active only
        self.assertEqual(s["overdue_pickups"], 2)         # -2, -1
        self.assertEqual(s["active_records"], 7)


# ------------------------------------------------------------------- login

class AuthTests(Base):
    def test_pages_and_api_require_login(self):
        r = self.client.get("/")
        self.assertEqual(r.status_code, 302)
        self.assertIn("/login", r.headers["Location"])
        for method, url in [("get", "/api/records"), ("post", "/api/records"),
                            ("get", "/api/reminders/due"), ("post", "/api/reminders/mark-notified")]:
            r = getattr(self.client, method)(url, json={}, headers=AJAX)
            self.assertEqual(r.status_code, 401, url)
        self.assertEqual(self.client.get("/login").status_code, 200)
        self.assertEqual(self.client.get("/api/health").status_code, 200)

    def test_login_logout(self):
        self.assertEqual(self.client.post("/login", data={"pin": "9999"}).status_code, 401)
        self.login()
        self.assertEqual(self.client.get("/").status_code, 200)
        self.assertEqual(self.client.get("/api/records").status_code, 200)
        self.client.post("/logout")
        self.assertEqual(self.client.get("/api/records").status_code, 401)

    def test_lockout_after_five_wrong_pins(self):
        for _ in range(5):
            self.client.post("/login", data={"pin": "0000"})
        r = self.client.post("/login", data={"pin": PIN})          # even the right PIN
        self.assertEqual(r.status_code, 429)
        other_device = self.app.test_client()
        r = other_device.post("/login", data={"pin": PIN},
                              environ_overrides={"REMOTE_ADDR": "192.168.1.50"})
        self.assertEqual(r.status_code, 302)

    def test_pin_change_logs_everyone_out(self):
        self.login()
        set_pin(self.settings, "8642")
        self.assertEqual(self.client.get("/api/records").status_code, 401)
        self.assertEqual(self.client.post("/login", data={"pin": "8642"}).status_code, 302)

    def test_pin_is_stored_only_as_hash(self):
        text = (self.dir / "instance" / "settings.json").read_text()
        self.assertNotIn(f'"{PIN}"', text)
        with self.assertRaises(ValueError):
            set_pin(self.settings, "1234")
        with self.assertRaises(ValueError):
            set_pin(self.settings, "12a4")

    def test_changes_require_header_from_own_page(self):
        self.login()
        r = self.client.post("/api/records", json=self.record())     # no X-Requested-With
        self.assertEqual(r.status_code, 403)

    def test_n8n_token_only_works_on_reminder_endpoints(self):
        token = self.settings.get()["n8n_api_token"]
        n8n = self.app.test_client()
        ok = n8n.get("/api/reminders/due", headers={"X-API-Key": token})
        self.assertEqual(ok.status_code, 200)
        wrong = n8n.get("/api/reminders/due", headers={"X-API-Key": "wrong"})
        self.assertEqual(wrong.status_code, 401)
        self.assertIn("Invalid n8n API token", wrong.get_json()["error"])
        self.assertEqual(n8n.get("/api/records", headers={"X-API-Key": token}).status_code, 401)
        self.assertEqual(n8n.post("/api/records", json=self.record(),
                                  headers={"X-API-Key": token}).status_code, 401)
        r = n8n.post("/api/reminders/mark-notified", json={"record_id": "MED-9999",
                                                            "next_pickup_date": "2026-11-04"},
                     headers={"X-API-Key": token})
        self.assertEqual(r.status_code, 404)                      # passed auth, record unknown

    def test_no_pin_set_blocks_login(self):
        settings = SettingsFile(self.dir / "instance2" / "settings.json")
        client = create_app(self.store, settings).test_client()
        r = client.get("/login")
        self.assertIn(b"set_pin.py", r.data)
        self.assertEqual(client.post("/login", data={"pin": PIN}).status_code, 403)


class ReminderApiTests(Base):
    """The public reminder API (port 5001) that n8n Cloud reaches through the tunnel."""

    def setUp(self):
        super().setUp()
        self.api = create_reminder_api(self.store, self.settings).test_client()
        self.key = {"X-API-Key": self.settings.get()["n8n_api_token"]}
        self.login()

    def test_only_two_endpoints_exist_and_all_need_the_token(self):
        for method, url in [("get", "/"), ("get", "/login"), ("post", "/login"),
                            ("get", "/api/records"), ("post", "/api/records"),
                            ("put", "/api/records/MED-0001"), ("post", "/api/records/MED-0001/archive"),
                            ("get", "/api/health"), ("get", "/static/js/app.js"), ("post", "/logout")]:
            r = getattr(self.api, method)(url, headers=self.key, json={})
            self.assertEqual(r.status_code, 404, (method, url))   # does not exist here, even with the token
        self.assertEqual(self.api.get("/api/reminders/due").status_code, 401)
        self.assertEqual(self.api.get("/api/reminders/due", headers={"X-API-Key": "wrong"}).status_code, 401)
        self.assertEqual(self.api.post("/api/reminders/mark-notified", json={}).status_code, 401)
        self.assertEqual(self.api.get("/api/reminders/due", headers=self.key).status_code, 200)

    def test_due_items_include_identifying_fields_and_status(self):
        self.post("/api/records", self.record(pickup_method="calculate", next_pickup_date=None,
                                              last_pickup_date="2026-10-03", medicine_duration_days=32))
        self.post("/api/records", self.record(phone_number="", customer_name="Mona",
                                              next_pickup_date="2026-11-02"))
        self.post("/api/records", self.record(phone_number="", customer_name="Hany",
                                              next_pickup_date="2026-10-30"))
        items = self.api.get("/api/reminders/due", headers=self.key).get_json()["data"]
        by_name = {i["customer_name"]: i for i in items}
        a = by_name["Ahmed Ali"]
        self.assertEqual((a["customer_id"], a["phone_number"], a["last_pickup_date"], a["status"],
                          a["days_remaining"]), ("CUST-0001", "01012345678", "2026-10-03", "upcoming", 2))
        self.assertEqual(by_name["Mona"]["status"], "due_today")
        self.assertEqual(by_name["Hany"]["status"], "overdue")
        self.assertNotIn("notes", a)                     # free-text notes never leave the PC

    def test_mark_notified_through_public_api(self):
        rid = self.post("/api/records", self.record()).get_json()["data"]["record_id"]
        r = self.api.post("/api/reminders/mark-notified", headers=self.key,
                          json={"record_id": rid, "next_pickup_date": "2026-11-04"})
        body = r.get_json()
        self.assertEqual(r.status_code, 200)
        self.assertFalse(body["already_notified"])
        self.assertEqual(set(body["data"]), {"record_id", "next_pickup_date", "notification_sent_at"})
        self.assertEqual(self.api.get("/api/reminders/due", headers=self.key).get_json()["count"], 0)
        r = self.api.post("/api/reminders/mark-notified", headers=self.key,
                          json={"record_id": rid, "next_pickup_date": "2026-11-04"})
        self.assertTrue(r.get_json()["already_notified"])
        r = self.api.post("/api/reminders/mark-notified", headers=self.key, data="x" * 10_000,
                          content_type="application/json")
        self.assertEqual(r.status_code, 413)            # oversized bodies refused
        r = self.api.post("/api/reminders/mark-notified", headers=self.key, json={"record_id": "bad"})
        self.assertEqual(r.status_code, 400)

    def test_workbook_problem_is_reported_without_details_leaking(self):
        self.xlsx.write_bytes(b"broken")
        r = self.api.get("/api/reminders/due", headers=self.key)
        self.assertEqual(r.status_code, 503)
        self.assertFalse(r.get_json()["success"])


class SampleDataTests(Base):
    def test_sample_data_loads_through_the_real_rules(self):
        self.assertEqual(sample_data.seed(self.store), 9)
        data = self.backend.read()
        self.assertEqual(len(data["records"]), 9)
        self.assertEqual(len(data["customers"]), 7)              # Ahmed & Hany linked by phone
        self.assertEqual(sum(r["Record_Status"] == "Archived" for r in data["records"]), 1)


if __name__ == "__main__":
    unittest.main()
