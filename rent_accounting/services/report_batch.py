from datetime import datetime
from pathlib import Path

from .closures import create_closure, list_closures
from .controls import collect_anomalies
from .delivery import send_report
from ..reports import default_owner_path, export_owner_report


def owner_batch_rows(db, start, end):
    anomalies = collect_anomalies(db, start, end)
    closures = list_closures(db)
    result = []
    for owner in db.list_owner_directory():
        properties = db.list_properties(active_only=True, owner_name=owner["full_name"])
        if not properties:
            continue
        data = db.owner_report_data(owner["full_name"], start=start, end=end)
        property_ids = {item["id"] for item in properties}
        booking_ids = {
            item["id"] for item in db.list_bookings(start=start, end=end, owner_name=owner["full_name"])
        }
        issues = [item for item in anomalies if item["booking_id"] in booking_ids]
        closure = next((
            item for item in closures
            if item["owner_id"] == owner["id"] and item["period_start"] == start
            and item["period_end"] == end and not item["superseded"]
        ), None)
        contact = owner["email"] or owner["telegram_chat_id"]
        status = "Требует исправлений" if issues else "Готов" if contact else "Нет контакта"
        result.append({
            "owner": owner, "data": data, "properties": properties, "issues": issues,
            "contact": contact, "status": status, "closure": closure,
        })
    return result


def generate_owner_reports(db, rows, root):
    paths = {}
    for row in rows:
        data = row["data"]
        base = default_owner_path(root, data)
        path = Path(base).parent / "Пакеты" / f"{data['start']}_{data['end']}" / Path(base).name
        export_owner_report(data, path)
        paths[row["owner"]["id"]] = path
    return paths


def fix_owner_reports(db, rows, root):
    closure_ids = {}
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    for row in rows:
        data = row["data"]
        base = default_owner_path(root, data)
        path = Path(base).parent / "Пакеты" / f"{data['start']}_{data['end']}" / (
            f"{Path(base).stem}_v{timestamp}_{row['owner']['id']}.xlsx"
        )
        export_owner_report(data, path)
        closure_id, version = create_closure(db, data, path)
        closure_ids[row["owner"]["id"]] = (closure_id, version)
    return closure_ids


def send_owner_reports(db, rows):
    results = {}
    for row in rows:
        owner = row["owner"]
        closure = row.get("closure")
        if not closure or closure.get("changed_after_close"):
            results[owner["id"]] = "Требуется новая фиксация"
            continue
        try:
            if owner["email"]:
                send_report(db, closure["id"], "email", owner["email"], "Отчёт по аренде")
            elif owner["telegram_chat_id"]:
                send_report(db, closure["id"], "telegram", owner["telegram_chat_id"], "Отчёт по аренде")
            else:
                results[owner["id"]] = "Нет контакта"
                continue
            results[owner["id"]] = "Отправлено"
        except Exception as exc:
            results[owner["id"]] = str(exc)
    return results
