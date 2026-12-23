"""
Create or check pharmacy_data.xlsx (run on the pharmacy PC).

    python init_workbook.py           create the workbook if it does not exist,
                                      otherwise just check it (never changes it)
    python init_workbook.py --sample  also add sample records (only if the
                                      workbook has no records yet - for testing)
    python init_workbook.py --new     start a NEW empty workbook even though
                                      backups exist (the old file must be gone)

Stop the Flask app before using --new.
"""

import sys

import config
import sample_data
from excel_store import ExcelBackend, WorkbookError
from store import PharmacyStore


def main() -> int:
    args = set(sys.argv[1:])
    if not args <= {"--sample", "--new"}:
        print(__doc__)
        return 1

    backend = ExcelBackend(config.WORKBOOK_PATH, config.BACKUP_DIR, keep_backups=config.BACKUP_KEEP)
    try:
        if "--new" in args:
            if config.WORKBOOK_PATH.exists():
                print(f"{config.WORKBOOK_PATH.name} already exists; --new will not replace it.")
                return 1
            with backend._locked():
                backend._save({"customers": [], "records": []})
            print(f"Created a new empty {config.WORKBOOK_PATH.name}.")
        elif backend.initialize():
            print(f"Created {config.WORKBOOK_PATH}")
        else:
            data = backend.read()
            print(f"{config.WORKBOOK_PATH.name} is OK: {len(data['customers'])} customers, "
                  f"{len(data['records'])} medicine records.")

        if "--sample" in args:
            if backend.read()["records"]:
                print("The workbook already has records; sample data was NOT added.")
                return 1
            store = PharmacyStore(backend, reminder_days_ahead=config.REMINDER_DAYS_AHEAD,
                                  upcoming_window_days=config.UPCOMING_WINDOW_DAYS,
                                  reminder_lookback_days=config.REMINDER_LOOKBACK_DAYS)
            count = sample_data.seed(store)
            print(f"Added {count} sample medicine records.")
    except WorkbookError as exc:
        print("Problem:", exc.message)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
