"""
Flask application: serves the pages and the JSON API.

Run:   python app.py
Open:  http://127.0.0.1:5000   (log in with the staff PIN)

Every API response has the same shape:
    success:  {"success": true,  "data": ..., "message": ...}
    failure:  {"success": false, "error": "...", "errors": {field: message},
               "code": "...", "details": {...}}   (code/details only when useful)
"""

from __future__ import annotations

import logging
from datetime import timedelta
from logging.handlers import RotatingFileHandler

from flask import (Flask, jsonify, redirect, render_template, request,
                   session, url_for)
from werkzeug.exceptions import HTTPException

import config
from auth import LoginThrottle, SettingsFile, check_api_token, check_pin
from excel_store import ExcelBackend
from store import PharmacyStore, StoreError
from validation import (QUANTITY_UNITS, ValidationError, validate_mark_notified,
                        validate_record_payload)

log = logging.getLogger("pharmacy")

# Pages/endpoints anyone can open without logging in
PUBLIC_ENDPOINTS = {"login", "login_submit", "static", "health"}
# Endpoints n8n may call with its X-API-Key token instead of a login
TOKEN_ENDPOINTS = {"due_reminders", "mark_notified"}


def setup_logging() -> None:
    config.LOG_DIR.mkdir(exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    file_handler = RotatingFileHandler(config.LOG_DIR / "app.log", maxBytes=1_000_000,
                                       backupCount=5, encoding="utf-8")
    file_handler.setFormatter(fmt)
    console = logging.StreamHandler()
    console.setFormatter(fmt)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(file_handler)
    root.addHandler(console)


def build_default_store() -> PharmacyStore:
    backend = ExcelBackend(config.WORKBOOK_PATH, config.BACKUP_DIR,
                           keep_backups=config.BACKUP_KEEP)
    try:
        if backend.initialize():
            log.info("Created a new empty workbook: %s", config.WORKBOOK_PATH)
        else:
            log.info("Using workbook: %s", config.WORKBOOK_PATH)
    except StoreError as exc:
        # Start anyway so staff see the problem on the dashboard instead of
        # a dead page; every request will report the same clear error.
        log.error("Workbook problem at startup: %s", exc.message)
    return PharmacyStore(backend,
                         reminder_days_ahead=config.REMINDER_DAYS_AHEAD,
                         upcoming_window_days=config.UPCOMING_WINDOW_DAYS,
                         reminder_lookback_days=config.REMINDER_LOOKBACK_DAYS)


def create_app(store: PharmacyStore | None = None,
               settings: SettingsFile | None = None) -> Flask:
    """Build the Flask app. Tests pass in their own store and settings."""
    app = Flask(__name__)
    app.json.sort_keys = False
    store = store or build_default_store()
    settings = settings or SettingsFile(config.SETTINGS_PATH)
    throttle = LoginThrottle(config.LOGIN_MAX_FAILURES, config.LOGIN_LOCKOUT_MINUTES * 60)

    app.secret_key = settings.get()["secret_key"]
    app.config.update(
        SESSION_COOKIE_NAME="pharmacy_session",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        PERMANENT_SESSION_LIFETIME=timedelta(hours=config.SESSION_HOURS),
    )

    # ------------------------------------------------------------ helpers
    def ok(data=None, status=200, message=None, **extra):
        body = {"success": True}
        if message:
            body["message"] = message
        if data is not None:
            body["data"] = data
        body.update(extra)
        return jsonify(body), status

    def fail(message, status, errors=None, code=None, details=None):
        body = {"success": False, "error": message}
        if errors:
            body["errors"] = errors
        if code:
            body["code"] = code
        if details:
            body["details"] = details
        return jsonify(body), status

    def json_body() -> dict:
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            raise ValidationError({"body": "Request body must be a JSON object."})
        return data

    def is_logged_in() -> bool:
        return (session.get("staff") is True
                and session.get("pin_version") == settings.get().get("pin_version"))

    # ------------------------------------------------------ access control
    @app.before_request
    def require_login():
        if request.endpoint in PUBLIC_ENDPOINTS:
            return None
        is_api = request.path.startswith("/api/")

        if is_logged_in():
            # Browser requests that change data must come from our own page
            # (blocks other websites from submitting forms on staff's behalf).
            if is_api and request.method in ("POST", "PUT", "DELETE") \
                    and request.headers.get("X-Requested-With") != "fetch":
                return fail("Request rejected: missing X-Requested-With header.", 403)
            return None

        if request.endpoint in TOKEN_ENDPOINTS:
            if check_api_token(settings, request.headers.get("X-API-Key")):
                return None
            if request.headers.get("X-API-Key"):
                log.warning("Rejected wrong n8n token from %s", request.remote_addr)
                return fail("Invalid n8n API token (X-API-Key). Compare the n8n credential "
                            "with: python set_pin.py --show-token", 401)

        if is_api:
            return fail("Login required. Open the app and enter the staff PIN.", 401)
        return redirect(url_for("login"))

    # -------------------------------------------------------------- login
    @app.get("/login")
    def login():
        if is_logged_in():
            return redirect(url_for("index"))
        return render_template("login.html", error=None,
                               pin_missing=not settings.get().get("pin_hash"))

    @app.post("/login")
    def login_submit():
        ip = request.remote_addr or "unknown"
        pin_missing = not settings.get().get("pin_hash")

        def page(error, status):
            return render_template("login.html", error=error, pin_missing=pin_missing), status

        wait = throttle.seconds_locked(ip)
        if wait:
            minutes = max(1, round(wait / 60))
            return page(f"Too many wrong PINs. Try again in about {minutes} minute(s).", 429)
        if pin_missing:
            return page("No staff PIN has been set yet.", 403)
        if not check_pin(settings, request.form.get("pin", "").strip()):
            throttle.record_failure(ip)
            log.warning("Wrong PIN from %s", ip)
            return page("Wrong PIN. Please try again.", 401)

        throttle.record_success(ip)
        session.clear()
        session.permanent = True
        session["staff"] = True
        session["pin_version"] = settings.get().get("pin_version")
        log.info("Staff login from %s", ip)
        return redirect(url_for("index"))

    @app.post("/logout")
    def logout():
        session.clear()
        return redirect(url_for("login"))

    # -------------------------------------------------------------- pages
    @app.get("/")
    def index():
        return render_template("index.html",
                               quantity_units=QUANTITY_UNITS,
                               upcoming_days=config.UPCOMING_WINDOW_DAYS,
                               reminder_days=config.REMINDER_DAYS_AHEAD)

    # ---------------------------------------------------------------- API
    @app.get("/api/health")
    def health():
        return ok({"status": "ok", "today": store.today().isoformat()})

    @app.get("/api/records")
    def list_records():
        status = request.args.get("status", "all").lower()
        if status not in ("all", "active", "archived"):
            return fail("status must be all, active or archived.", 400)
        rows, summary = store.list_records(status)
        return ok(rows, count=len(rows), summary=summary)

    @app.post("/api/records")
    def create_record():
        clean = validate_record_payload(json_body(), store.today())
        record, action = store.add_record(clean)
        log.info("Created %s for %s (%s)", record["record_id"], record["customer_id"], action)
        messages = {
            "linked": f"Record saved for existing customer {record['customer_name']}.",
            "created": "Record saved successfully!",
            "created_shared_phone": "Record saved as a new customer sharing this phone number.",
        }
        return ok(record, 201, messages[action], customer_action=action)

    @app.put("/api/records/<record_id>")
    def update_record(record_id):
        clean = validate_record_payload(json_body(), store.today())
        record = store.update_record(record_id, clean)
        log.info("Updated %s", record_id)
        return ok(record, message="Record updated successfully!")

    @app.post("/api/records/<record_id>/archive")
    def archive_record(record_id):
        record = store.archive_record(record_id)
        log.info("Archived %s", record_id)
        return ok(record, message="Record archived. It will no longer generate reminders.")

    @app.get("/api/reminders/due")
    def due_reminders():
        items = store.due_reminders()
        return ok(items, count=len(items), checked_on=store.today().isoformat(),
                  days_ahead=config.REMINDER_DAYS_AHEAD,
                  lookback_days=config.REMINDER_LOOKBACK_DAYS)

    @app.post("/api/reminders/mark-notified")
    def mark_notified():
        clean = validate_mark_notified(json_body())
        record, already = store.mark_notified(clean["record_id"], clean["next_pickup_date"])
        log.info("Marked %s notified for %s (already=%s)", clean["record_id"],
                 clean["next_pickup_date"], already)
        message = ("Already marked as notified for this pickup date." if already
                   else "Notification recorded.")
        return ok(record, message=message, already_notified=already)

    # ----------------------------------------------------- error handling
    @app.errorhandler(ValidationError)
    def handle_validation(e):
        return fail("Please correct the highlighted fields.", 400, e.errors)

    @app.errorhandler(StoreError)
    def handle_store(e):
        level = logging.ERROR if e.status_code >= 500 else logging.WARNING
        log.log(level, "%s: %s", request.path, e.message)
        return fail(e.message, e.status_code, code=e.code, details=e.details)

    @app.errorhandler(HTTPException)
    def handle_http(e):
        if request.path.startswith("/api/"):
            return fail(e.name, e.code)
        return e

    @app.errorhandler(Exception)
    def handle_unexpected(e):
        log.exception("Unexpected error on %s", request.path)
        return fail("Unexpected server error. Details were written to logs/app.log.", 500)

    return app


def create_reminder_api(store: PharmacyStore, settings: SettingsFile) -> Flask:
    """
    The ONLY part of the system that the internet (n8n Cloud, through the
    tunnel) can reach. It contains exactly two endpoints, both requiring the
    n8n token in the X-API-Key header. The dashboard, login, customer list
    and record editing do not exist here at all, so they can never be
    reached from outside, even if the tunnel is set up wrongly.
    It shares the same store (same Excel file, same locks) as the dashboard.
    """
    api = Flask("pharmacy_reminder_api")
    api.json.sort_keys = False
    api.config["MAX_CONTENT_LENGTH"] = 4 * 1024      # n8n only sends tiny JSON bodies

    def ok(data, **extra):
        return jsonify({"success": True, "data": data, **extra}), 200

    def fail(message, status, errors=None, code=None):
        body = {"success": False, "error": message}
        if errors:
            body["errors"] = errors
        if code:
            body["code"] = code
        return jsonify(body), status

    @api.before_request
    def require_token():
        if request.endpoint not in ("due_reminders", "mark_notified"):
            return fail("Not found.", 404)            # no hints about what exists
        if not check_api_token(settings, request.headers.get("X-API-Key")):
            log.warning("Reminder API: rejected request without a valid token")
            return fail("Invalid or missing API token (X-API-Key).", 401)
        return None

    @api.get("/api/reminders/due")
    def due_reminders():
        items = store.due_reminders()
        log.info("Reminder API: %d reminder(s) due", len(items))
        return ok(items, count=len(items), checked_on=store.today().isoformat(),
                  days_ahead=config.REMINDER_DAYS_AHEAD,
                  lookback_days=config.REMINDER_LOOKBACK_DAYS)

    @api.post("/api/reminders/mark-notified")
    def mark_notified():
        data = request.get_json(silent=True)
        clean = validate_mark_notified(data if isinstance(data, dict) else None)
        record, already = store.mark_notified(clean["record_id"], clean["next_pickup_date"])
        log.info("Reminder API: marked %s notified for %s (already=%s)",
                 clean["record_id"], clean["next_pickup_date"], already)
        return ok({"record_id": record["record_id"],
                   "next_pickup_date": record["next_pickup_date"],
                   "notification_sent_at": record["notification_sent_at"]},
                  already_notified=already,
                  message=("Already marked as notified for this pickup date." if already
                           else "Notification recorded."))

    @api.errorhandler(ValidationError)
    def handle_validation(e):
        return fail("Invalid request body.", 400, e.errors)

    @api.errorhandler(StoreError)
    def handle_store(e):
        log.warning("Reminder API %s: %s", request.path, e.message)
        return fail(e.message, e.status_code, code=e.code)

    @api.errorhandler(HTTPException)
    def handle_http(e):
        return fail(e.name, e.code)

    @api.errorhandler(Exception)
    def handle_unexpected(e):
        log.exception("Reminder API: unexpected error on %s", request.path)
        return fail("Unexpected server error.", 500)

    return api


if __name__ == "__main__":
    print("Start the system with:  python run_server.py")
    raise SystemExit(1)
