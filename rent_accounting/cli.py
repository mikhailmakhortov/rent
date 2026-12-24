import argparse
import getpass
import logging
from datetime import date, datetime
from pathlib import Path

from .app import CREDENTIALS_PATH, DB_PATH, ROOT
from .db import Database
from .importers import apply_known_report_rules, import_owner_expenses
from .reports import default_owner_path, default_summary_path, export_owner_report, export_summary
from .security import save_credentials
from .site import sync


def parse_date(value):
    return datetime.strptime(value, "%Y-%m-%d").date()


def configure_logging():
    DATA_DIR = ROOT / "data"
    DATA_DIR.mkdir(exist_ok=True)
    logging.basicConfig(
        filename=DATA_DIR / "sync.log",
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        encoding="utf-8",
    )


def main():
    parser = argparse.ArgumentParser(description="Локальный учёт аренды")
    subparsers = parser.add_subparsers(dest="command", required=True)
    setup = subparsers.add_parser("setup")
    setup.add_argument("--login", required=True)
    sync_parser = subparsers.add_parser("sync")
    sync_parser.add_argument("--start", type=parse_date)
    sync_parser.add_argument("--end", type=parse_date)
    sync_parser.add_argument("--date-type", choices=("stay", "created_at", "arrival", "departure"), default="stay")
    summary = subparsers.add_parser("summary")
    summary.add_argument("--month", required=True)
    owner = subparsers.add_parser("owner-report")
    owner.add_argument("--month", required=True)
    owner.add_argument("--property", required=True)
    importer = subparsers.add_parser("import-expenses")
    importer.add_argument("file")
    importer.add_argument("--property", required=True)
    args = parser.parse_args()

    if args.command == "setup":
        save_credentials(CREDENTIALS_PATH, args.login, getpass.getpass("Пароль RealtyCalendar: "))
        print("Доступ сохранён в зашифрованном виде")
        return
    if args.command == "sync":
        configure_logging()
        try:
            counts = sync(
                DB_PATH, CREDENTIALS_PATH, start=args.start, end=args.end, date_type=args.date_type,
                progress=print,
            )
            db = Database(DB_PATH)
            apply_known_report_rules(db)
            message = f"Синхронизация завершена: {counts[0]} броней, {counts[1]} платежей, {counts[2]} расходов"
            logging.info(message)
            print(message)
        except Exception:
            logging.exception("Синхронизация завершилась ошибкой")
            raise
        return

    db = Database(DB_PATH)
    if args.command == "summary":
        path = default_summary_path(ROOT, args.month)
        export_summary(db, args.month, path)
        print(path)
    elif args.command == "owner-report":
        prop = db.find_property(args.property)
        if not prop:
            raise SystemExit("Объект не найден")
        data = db.report_data(prop["id"], args.month)
        path = default_owner_path(ROOT, data)
        export_owner_report(data, path)
        print(path)
    elif args.command == "import-expenses":
        imported, duplicates = import_owner_expenses(db, args.file, args.property)
        print(f"Добавлено: {imported}; уже были в базе: {duplicates}")


if __name__ == "__main__":
    main()
