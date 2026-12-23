"""
Settings for the Pharmacy Medicine Reminder app.

Values can be overridden with environment variables, so you never need to
edit code to change the host or port, for example (Windows cmd):

    set PHARMACY_HOST=0.0.0.0
    set PHARMACY_PORT=5000
    python app.py
"""

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent

# 127.0.0.1 = only this computer can open the app.
# 0.0.0.0   = other devices on the same Wi-Fi can open it.
HOST = os.environ.get("PHARMACY_HOST", "127.0.0.1")
PORT = int(os.environ.get("PHARMACY_PORT", "5000"))

# Reminder API: the only part n8n Cloud reaches (through the Cloudflare tunnel).
# Always 127.0.0.1: only the tunnel program on this PC connects to it.
REMINDER_API_HOST = "127.0.0.1"
REMINDER_API_PORT = int(os.environ.get("PHARMACY_REMINDER_API_PORT", "5001"))

# Files and folders
WORKBOOK_PATH = Path(os.environ.get("PHARMACY_WORKBOOK", BASE_DIR / "pharmacy_data.xlsx"))
BACKUP_DIR = BASE_DIR / "backups"
BACKUP_KEEP = 200                    # newest workbook backups kept
LOG_DIR = BASE_DIR / "logs"
INSTANCE_DIR = BASE_DIR / "instance" # private settings: PIN hash, keys
SETTINGS_PATH = INSTANCE_DIR / "settings.json"

# Business settings
REMINDER_DAYS_AHEAD = 2      # reminder is due 2 days before pickup
REMINDER_LOOKBACK_DAYS = 7   # catch-up: still remind for pickups missed up to 7 days ago
UPCOMING_WINDOW_DAYS = 7     # dashboard "Upcoming Reminders" window

# Staff login
SESSION_HOURS = 12           # stay logged in for a shift
LOGIN_MAX_FAILURES = 5       # wrong PINs before a device is locked out
LOGIN_LOCKOUT_MINUTES = 5
