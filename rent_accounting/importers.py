import re
import sqlite3
from datetime import datetime
from pathlib import Path

from openpyxl import load_workbook

MONTH_NUMBERS = {
    "января": 1, "февраля": 2, "марта": 3, "апреля": 4, "мая": 5, "июня": 6,
    "июля": 7, "августа": 8, "сентября": 9, "октября": 10, "ноября": 11, "декабря": 12,
}


def parse_russian_date(value):
    if isinstance(value, datetime):
        return value.date().isoformat()
    if not isinstance(value, str):
        return None
    match = re.search(
        r"\b(\d{1,2})\s+(января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря)\s+(\d{4})",
        value.lower(),
    )
    if not match:
        return None
    day, month, year = match.groups()
    return f"{year}-{MONTH_NUMBERS[month]:02d}-{int(day):02d}"


def import_owner_expenses(db, workbook_path, property_text):
    prop = db.find_property(property_text)
    if not prop:
        prop = db.get_property(db.ensure_property(property_text))
    workbook_path = Path(workbook_path)
    wb = load_workbook(workbook_path, read_only=True, data_only=False)
    imported = 0
    skipped_duplicates = 0
    try:
        if "Учет" not in wb.sheetnames:
            raise ValueError(f"В файле {workbook_path.name} нет листа «Учет»")
        ws = wb["Учет"]
        for row_number, row in enumerate(ws.iter_rows(min_col=1, max_col=4, values_only=True), 1):
            date_value, amount, category, comment = row
            expense_date = parse_russian_date(date_value)
            if not expense_date or not isinstance(amount, (int, float)) or isinstance(amount, bool):
                continue
            if amount <= 0 or not category:
                continue
            key = f"owner-excel:{workbook_path.name}:Учет:{row_number}"
            with db.connect() as conn:
                existing = conn.execute(
                    """SELECT id FROM expenses WHERE property_id = ? AND expense_date = ? AND amount = ?
                       AND lower(trim(category)) = lower(trim(?)) AND is_deleted = 0""",
                    (prop["id"], expense_date, amount, str(category)),
                ).fetchone()
            if existing:
                skipped_duplicates += 1
                continue
            try:
                db.add_expense(
                    prop["id"], expense_date, amount, str(category), str(comment or ""),
                    source=f"Excel: {workbook_path.name}", external_key=key,
                )
                imported += 1
            except sqlite3.IntegrityError:
                skipped_duplicates += 1
    finally:
        wb.close()
    return imported, skipped_duplicates


def apply_known_report_rules(db):
    if db.get_meta("known_report_rules_initialized"):
        return
    initialized = True
    for code in ("85/253", "81/79"):
        prop = db.find_property(code)
        if not prop:
            initialized = False
            continue
        db.save_property_settings(
            prop["id"], prop["owner_name"], 25, 75, 700, "интернет", prop["short_name"] or code,
        )
        initialized = True
    if initialized:
        db.set_meta("known_report_rules_initialized", "1")
