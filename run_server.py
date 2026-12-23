"""
Starts the Pharmacy Medicine Reminder system:

  1. Staff dashboard   http://127.0.0.1:5000   (PIN login, never on the internet)
  2. Reminder API      http://127.0.0.1:5001   (2 endpoints for n8n Cloud, token only;
                                               the Cloudflare tunnel points here)

Both share ONE store, so the Excel file is still written by this program only,
one change at a time.

Run:   python run_server.py        Stop:  Ctrl + C
"""

import logging
import threading

from waitress import create_server

import config
from app import (build_default_store, create_app, create_reminder_api,
                 setup_logging)
from auth import SettingsFile

log = logging.getLogger("pharmacy")


def main() -> None:
    setup_logging()
    settings = SettingsFile(config.SETTINGS_PATH)
    store = build_default_store()

    dashboard = create_server(create_app(store, settings),
                              host=config.HOST, port=config.PORT, threads=4)
    reminder_api = create_server(create_reminder_api(store, settings),
                                 host=config.REMINDER_API_HOST,
                                 port=config.REMINDER_API_PORT, threads=2)

    threading.Thread(target=reminder_api.run, daemon=True).start()

    if not settings.get().get("pin_hash"):
        log.warning("No staff PIN set yet. Run: python set_pin.py")
    log.info("Dashboard:    http://%s:%s", config.HOST, config.PORT)
    log.info("Reminder API: http://%s:%s  (start the tunnel: scripts\\start_tunnel.bat)",
             config.REMINDER_API_HOST, config.REMINDER_API_PORT)
    log.info("Press Ctrl + C to stop.")
    try:
        dashboard.run()
    except KeyboardInterrupt:
        pass
    finally:
        reminder_api.close()
        dashboard.close()
        log.info("Stopped.")


if __name__ == "__main__":
    main()
