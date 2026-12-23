"""
Set or change the shared staff PIN (run on the pharmacy PC).

    python set_pin.py              set / change the PIN (everyone is logged out)
    python set_pin.py --show-token show the token n8n uses
    python set_pin.py --new-token  create a new n8n token (update n8n afterwards)
"""

import getpass
import secrets
import sys

import config
from auth import SettingsFile, set_pin, validate_pin_format


def main() -> int:
    settings = SettingsFile(config.SETTINGS_PATH)
    args = sys.argv[1:]

    if args == ["--show-token"]:
        print(settings.get()["n8n_api_token"])
        return 0
    if args == ["--new-token"]:
        settings.update(n8n_api_token=secrets.token_urlsafe(32))
        print("New n8n token created. Update it in n8n:")
        print(settings.get()["n8n_api_token"])
        return 0
    if args:
        print(__doc__)
        return 1

    pin = getpass.getpass("New staff PIN (4-12 digits, hidden): ").strip()
    error = validate_pin_format(pin)
    if error:
        print(error)
        return 1
    if getpass.getpass("Repeat the PIN: ").strip() != pin:
        print("The two PINs do not match. Nothing was changed.")
        return 1
    set_pin(settings, pin)
    print("Staff PIN saved. Anyone already logged in must log in again with the new PIN.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
