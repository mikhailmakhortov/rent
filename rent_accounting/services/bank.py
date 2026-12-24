import csv
import hashlib
import json
import re
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path

from openpyxl import load_workbook

from ..db import money

HEADER_ALIASES = {
    "date": ("дата", "дата операции", "дата платежа", "дата проводки", "date"),
    "amount": ("сумма", "сумма операции", "сумма платежа", "amount"),
    "purpose": ("назначение", "назначение платежа", "комментарий", "описание", "purpose"),
    "counterparty": ("контрагент", "получатель", "плательщик", "отправитель", "counterparty"),
}


def parse_date(value):
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value or "").strip()
    for pattern in ("%Y-%m-%d", "%d.%m.%Y", "%d.%m.%y", "%Y-%m-%d %H:%M:%S", "%d.%m.%Y %H:%M:%S"):
        try:
            return datetime.strptime(text, pattern).date().isoformat()
        except ValueError:
            pass
    raise ValueError(f"Неизвестная дата: {value}")


def parse_amount(value):
    if isinstance(value, (int, float)):
        return money(value)
    text = str(value or "").strip().replace("₽", "").replace(" ", "")
    if text.startswith("(") and text.endswith(")"):
        text = "-" + text[1:-1]
    if "," in text and "." in text:
        text = text.replace(".", "").replace(",", ".")
    else:
        text = text.replace(",", ".")
    return money(float(text))


def normalize_header(value):
    return " ".join(str(value or "").strip().lower().split())


def rows_from_file(path):
    path = Path(path)
    if path.suffix.lower() == ".xlsx":
        wb = load_workbook(path, read_only=True, data_only=True)
        ws = wb.active
        rows = [list(row) for row in ws.iter_rows(values_only=True)]
        wb.close()
    else:
        raw = path.read_bytes()
        for encoding in ("utf-8-sig", "cp1251"):
            try:
                text = raw.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        else:
            raise ValueError("Не удалось определить кодировку CSV")
        sample = text[:4096]
        delimiter = csv.Sniffer().sniff(sample, delimiters=";,\t").delimiter
        rows = list(csv.reader(text.splitlines(), delimiter=delimiter))
    if not rows:
        raise ValueError("Выписка пустая")
    headers = [normalize_header(value) for value in rows[0]]
    mapping = {}
    for field, aliases in HEADER_ALIASES.items():
        for alias in aliases:
            if alias in headers:
                mapping[field] = headers.index(alias)
                break
    if "date" not in mapping or "amount" not in mapping:
        raise ValueError("Нужны колонки «Дата» и «Сумма»")
    result = []
    for row in rows[1:]:
        if not any(value not in (None, "") for value in row):
            continue
        try:
            item = {
                "transaction_date": parse_date(row[mapping["date"]]),
                "amount": parse_amount(row[mapping["amount"]]),
                "purpose": str(row[mapping["purpose"]] or "") if "purpose" in mapping else "",
                "counterparty": str(row[mapping["counterparty"]] or "") if "counterparty" in mapping else "",
            }
        except (IndexError, ValueError) as exc:
            raise ValueError(f"Ошибка строки {len(result) + 2}: {exc}") from exc
        result.append(item)
    return result


def fingerprint(item, occurrence):
    raw = json.dumps([
        item["transaction_date"], item["amount"], item["purpose"], item["counterparty"], occurrence,
    ], ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def match_transaction(db, item):
    payments = db.list_payments()
    purpose_ids = re.findall(r"\b\d{9}\b", item["purpose"])
    candidates = []
    if purpose_ids:
        candidates = [
            payment for payment in payments
            if str(payment["booking_id"]) in purpose_ids and abs(payment["amount"] - item["amount"]) < 0.01
        ]
    if not candidates:
        candidates = [
            payment for payment in payments
            if abs(payment["amount"] - item["amount"]) < 0.01
            and abs((date.fromisoformat(payment["paid_at"][:10]) - date.fromisoformat(item["transaction_date"])).days) <= 3
        ]
    if not candidates:
        return None, "unmatched", "Не найден платёж с такой суммой, датой или ID брони"
    candidates.sort(key=lambda payment: abs(
        (date.fromisoformat(payment["paid_at"][:10]) - date.fromisoformat(item["transaction_date"])).days
    ))
    best = candidates[0]
    same_day = [payment for payment in candidates if payment["paid_at"][:10] == best["paid_at"][:10]]
    if len(same_day) > 1:
        return None, "ambiguous", f"Несколько одинаковых платежей: {len(same_day)}"
    return best["fingerprint"], "matched", f"Бронь {best['booking_id']}; платёж {best['paid_at']}"


def rematch_transactions(db):
    with db.connect() as conn:
        rows = conn.execute("SELECT * FROM bank_transactions").fetchall()
    for row in rows:
        item = {"transaction_date": row["transaction_date"], "amount": row["amount"],
                "purpose": row["purpose"], "counterparty": row["counterparty"]}
        matched, status, details = match_transaction(db, item)
        with db.connect() as conn:
            conn.execute(
                """UPDATE bank_transactions SET matched_payment = ?, match_status = ?, match_details = ?
                   WHERE id = ?""",
                (matched, status, details, row["id"]),
            )


def import_statement(db, path):
    items = rows_from_file(path)
    occurrences = defaultdict(int)
    imported = 0
    duplicates = 0
    for item in items:
        base = [item["transaction_date"], item["amount"], item["purpose"], item["counterparty"]]
        occurrence_key = json.dumps(base, ensure_ascii=False)
        occurrence = occurrences[occurrence_key]
        occurrences[occurrence_key] += 1
        key = fingerprint(item, occurrence)
        matched, status, details = match_transaction(db, item)
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        with db.connect() as conn:
            exists = conn.execute("SELECT id FROM bank_transactions WHERE fingerprint = ?", (key,)).fetchone()
            if exists:
                duplicates += 1
                continue
            conn.execute(
                """INSERT INTO bank_transactions(transaction_date, amount, purpose, counterparty,
                   fingerprint, matched_payment, match_status, match_details, raw_json, imported_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (item["transaction_date"], item["amount"], item["purpose"], item["counterparty"],
                 key, matched, status, details, json.dumps(item, ensure_ascii=False), now),
            )
        imported += 1
    return imported, duplicates


def list_bank_transactions(db):
    with db.connect() as conn:
        return [dict(row) for row in conn.execute(
            """SELECT b.*, p.booking_id, p.invoice_name
               FROM bank_transactions b LEFT JOIN payments p ON p.fingerprint = b.matched_payment
               ORDER BY b.transaction_date DESC, b.id DESC"""
        )]
