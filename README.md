# Pharmacy Refill Reminder

A refill-reminder system for a small pharmacy. Staff register regular customers
and their medicines in a local web dashboard, and an n8n workflow emails a
reminder two days before each expected pickup, then catches up on any it missed.

**Built with:** n8n · Python (Flask) · REST API · Gmail · Excel (openpyxl) · Cloudflare Tunnel

> Personal case study, not a client project. Every customer, phone number and
> medicine record here is sample data.

![Demo: add a record, run the n8n workflow, receive the email](docs/demo.gif)

**[Watch the full demo video (1:42)](docs/demo.mp4)** · **[Arabic setup guide](SETUP_GUIDE_AR.md)**

## The problem

Customers on long-term medication come back every 30 or 60 days. When the
pharmacy tracks this from memory or a notebook, refills are missed: the customer
runs out, or the medicine is not in stock when they arrive.

## What the system does

* **Tracks pickups.** Enter the next pickup date, or let the app calculate it
  from the last pickup and how long the medicine lasts.
* **Shows what needs attention.** The dashboard separates upcoming, due and
  overdue pickups.
* **Sends reminders automatically.** Every hour during opening hours, n8n asks
  the app what is due and sends one email per reminder.
* **Guards against lost and repeated reminders.** A reminder is marked as sent
  only after Gmail accepts it. Failures stay unmarked and are retried the next hour.

![Dashboard with sample data](docs/images/dashboard.png)

## The n8n workflow

![n8n workflow after a successful run](docs/images/n8n-workflow.png)

| Step | What it does |
|---|---|
| Every hour / Run now | Scheduled trigger, plus a manual trigger for testing |
| Settings | Tunnel address, recipient email, opening and closing hours |
| Check settings & opening hours | Validates the settings and stops quietly when the pharmacy is closed |
| Get due reminders | Calls the reminder API with an `X-API-Key` header, with retries |
| Prepare emails | Validates each record, escapes the values and builds the HTML email |
| Valid record? | Sends bad records to the failure report instead of emailing them |
| Send reminder email | Sends through Gmail, with a separate error output |
| Mark as sent | Tells the app the reminder went out, so it is not sent again |
| Report failures | Fails the run with a clear message, so it appears in n8n's execution log |

<img src="docs/images/email-preview.png" alt="Reminder emails: upcoming and overdue" width="480">

## Architecture

```
Pharmacy PC                                               Internet
  run_server.py
    Dashboard      127.0.0.1:5000  (PIN login, never tunnelled)
    Reminder API   127.0.0.1:5001  (2 endpoints, X-API-Key)  <-- cloudflared quick tunnel <-- n8n Cloud --> Gmail
    pharmacy_data.xlsx (written only by run_server.py)
```

* `run_server.py` serves two Flask apps with Waitress, sharing ONE store
  (same locks, same workbook).
* The reminder API (`create_reminder_api` in `app.py`) contains only
  `GET /api/reminders/due` and `POST /api/reminders/mark-notified`, both
  requiring `X-API-Key`. Every other path returns 404 there, so the dashboard
  cannot be reached through the tunnel even if it is misconfigured.
* n8n Cloud checks every hour, continues only between `opening_hour` and
  `closing_hour` (Settings node, Cairo time; manual test runs always continue),
  sends **one Gmail email per reminder**, and marks a reminder as sent only
  after Gmail accepted it. Failures are left unmarked, reported as a failed
  execution, and retried next hour.

## Design decisions

* **Only two endpoints are reachable from the internet.** The dashboard and the
  reminder API are separate Flask apps on separate ports. The tunnel points to
  the API only, so customer records cannot be browsed or edited from outside.
* **Excel as the data store.** Staff can back up and open the file with tools they
  already know. The app adds file locking, a backup before every change, atomic
  saves and damaged-file checks.
* **A duplicate email is better than a missed one.** If the connection drops
  between sending and marking, the reminder may be sent once more.
* **Names are never used to match customers.** A repeated phone number asks staff
  to confirm whether it is the same person.

## Quick start (Windows)

```bat
pip install -r requirements.txt
python set_pin.py                    :: staff PIN
python init_workbook.py --sample     :: sample data for testing (only if empty)
scripts\start_pharmacy.bat           :: dashboard http://127.0.0.1:5000 + reminder API
winget install --id Cloudflare.cloudflared
scripts\start_tunnel.bat             :: prints https://<random>.trycloudflare.com
python set_pin.py --show-token       :: value for the n8n Header Auth credential
```

Then in n8n Cloud: import `n8n/pharmacy_reminder_workflow.json`, create the
Header Auth credential (`X-API-Key`) and a Gmail credential, fill in the
**Settings** node, **Execute workflow** to test, then **Publish**.

The quick-tunnel address changes whenever `start_tunnel.bat` restarts; update
`tunnel_url` in n8n and Publish again. A permanent address needs a Cloudflare
named tunnel (domain on Cloudflare).

**Automated tests** (temporary files only, never your data):

```bat
python -m unittest discover -s tests -v
```

## Everyday rules for staff

* **Do not keep `pharmacy_data.xlsx` open in Excel while the app is running.**
  Saving is refused (with a clear message) while Excel has it open. To look at
  the data in Excel, open a copy, or close Excel before saving in the app.
* A phone number that is already registered opens a confirmation:
  *Same person* links the medicine to that customer; *Different person*
  creates a new customer sharing the phone. Customers without a phone are
  always new customers. Names are never used to match.

## Files

| File | Purpose |
|---|---|
| `run_server.py` | Starts the dashboard (5000) and the reminder API (5001) |
| `app.py` | Flask apps: dashboard/login/API (`create_app`) and the public reminder API (`create_reminder_api`) |
| `store.py` | Business rules: IDs, customer matching, archive, reminders, duplicate guard |
| `excel_store.py` | Excel storage: file lock, backups, atomic save, damaged-file checks |
| `validation.py` | Checks every input (required fields, phone, quantity, dates) |
| `auth.py` | PIN hashing, login lockout, n8n token |
| `config.py` | Host, port, paths, reminder and login settings |
| `set_pin.py` | Set/change the PIN, show/renew the n8n token |
| `init_workbook.py` | Create or check the workbook, optional sample data |
| `sample_data.py` | Realistic sample records |
| `templates/`, `static/` | Pages, styles and browser code |
| `tests/test_app.py` | 44 automated tests |
| `n8n/pharmacy_reminder_workflow.json` | Importable n8n Cloud workflow (Gmail) |
| `scripts/start_pharmacy.bat` | Starts `run_server.py` |
| `scripts/start_tunnel.bat` | Starts the Cloudflare quick tunnel to port 5001 |
| `SETUP_GUIDE_AR.md` | Step-by-step setup guide (Arabic) |
| `docs/` | Demo video and screenshots |

Created automatically (keep them private, do not share or delete):

| Folder / file | Contains |
|---|---|
| `instance/settings.json` | PIN hash, session key, n8n token |
| `backups/` | Copy of the workbook before each change (newest 200) |
| `logs/app.log` | App log (logins, saves, errors) |
| `pharmacy_data.xlsx.lock` | Temporary lock while saving (harmless) |

## Restoring a backup

1. Stop the app (close the `start_pharmacy.bat` window).
2. In `backups/`, copy the newest good file (names are `pharmacy_data_YYYYMMDD_HHMMSS_….xlsx`).
3. Paste it into the project folder and rename it to `pharmacy_data.xlsx`.
4. Run `python init_workbook.py` to check it, then start the app.

## API

**Dashboard server (port 5000)** - all endpoints need a logged-in browser session
(the two reminder endpoints also accept `X-API-Key`).
**Reminder API (port 5001, tunnelled)** - only the two reminder endpoints, token only.

| Method | Endpoint | Purpose |
|---|---|---|
| GET | `/api/records?status=all\|active\|archived` | Records + dashboard summary |
| POST | `/api/records` | Add a record (see customer matching above) |
| PUT | `/api/records/<record_id>` | Edit an active record |
| POST | `/api/records/<record_id>/archive` | Archive (stops reminders) |
| GET | `/api/reminders/due` | Not-yet-notified active records, pickup from 7 days ago to 2 days ahead. Each item: record_id, customer_id, customer_name, phone_number, medicine_name, quantity, quantity_unit, last_pickup_date, next_pickup_date, days_remaining, status (`upcoming` / `due_today` / `overdue`) |
| POST | `/api/reminders/mark-notified` | Body `{"record_id", "next_pickup_date"}` |
| GET | `/api/health` | "Is the server up?" (no login needed, no data) |

Success: `{"success": true, "data": ..., "message": ...}`
Failure: `{"success": false, "error": "...", "errors": {...}, "code": "...", "details": {...}}`

A new record whose phone is already registered returns **409** with
`code: "customer_confirmation_required"` and the matching customers in
`details.candidates`. Nothing is saved; send the request again with either
`"customer_id": "CUST-0001"` or `"create_new_customer": true`.

## Limitations

* The PC, the app and the tunnel must be running for reminders to go out.
  Missed reminders are caught up for 7 days.
* The free tunnel address changes on every restart. Permanent use needs a
  Cloudflare named tunnel.
* Reminders go to one pharmacy inbox, not directly to customers.
* Emails contain customer names and medicines. Real use needs a dedicated,
  secured mailbox and a review of local privacy rules.
