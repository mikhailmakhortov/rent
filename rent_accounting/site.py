import time
from collections import defaultdict
from datetime import date, datetime, timedelta

import requests

from .db import Database
from .security import load_credentials
from .services.backup import create_backup

BASE_URL = "https://realtycalendar.ru/v2/"


class RealtyCalendarReadOnly:
    def __init__(self, username, password, timeout=45, progress=None):
        self.timeout = timeout
        self.progress = progress or (lambda text: None)
        self.session = requests.Session()
        self.session.headers.update({"X-Locale": "ru", "Content-Type": "application/json"})
        response = self._request(
            "POST", "sign_in", json={"username": username, "password": password}
        )
        if response.status_code != 200:
            raise RuntimeError(f"Вход в RealtyCalendar не выполнен (HTTP {response.status_code})")
        token = response.json().get("auth_token")
        if not token:
            raise RuntimeError("RealtyCalendar не вернул токен доступа")
        self.session.headers["X-User-Token"] = token

    def _request(self, method, path, **kwargs):
        attempts = 4
        for attempt in range(attempts):
            try:
                response = self.session.request(
                    method, BASE_URL + path, timeout=self.timeout, **kwargs
                )
                if response.status_code not in (429, 500, 502, 503, 504) or attempt == attempts - 1:
                    return response
                self.progress(f"Сайт временно недоступен, повтор {attempt + 2}/{attempts}…")
            except requests.RequestException as exc:
                if attempt == attempts - 1:
                    raise RuntimeError(
                        f"RealtyCalendar не ответил после {attempts} попыток: {exc}"
                    ) from exc
                self.progress(f"Соединение прервалось, повтор {attempt + 2}/{attempts}…")
            time.sleep(2 ** attempt)
        raise RuntimeError("RealtyCalendar не ответил")

    def _get(self, path, params=None):
        response = self._request("GET", path, params=params)
        if response.status_code != 200:
            raise RuntimeError(f"Ошибка чтения RealtyCalendar: HTTP {response.status_code} ({path})")
        return response.json()

    def _read_payments_page(self, start, end, page, per_page=100):
        response = self._request(
            "POST", "statistics/payments",
            json={
                "period": {"begin_date": start.isoformat(), "end_date": end.isoformat()},
                "page": page,
                "per_page": per_page,
            },
        )
        if response.status_code != 200:
            raise RuntimeError(f"Ошибка чтения платежей: HTTP {response.status_code}")
        return response.json()

    @staticmethod
    def _page_count(payload, per_page):
        pagination = payload.get("pagination") or {}
        for key in ("total_pages", "pages", "last_page"):
            if pagination.get(key):
                return int(pagination[key])
        total = pagination.get("total") or pagination.get("total_count")
        if total is not None:
            return max(1, (int(total) + per_page - 1) // per_page)
        return None

    def iter_bookings(self, start, end, date_type="stay"):
        page = 1
        per_page = 100
        pages = None
        while pages is None or page <= pages:
            payload = self._get(
                "bookings",
                {
                    "date_type": date_type,
                    "date_from": start.isoformat(),
                    "date_to": end.isoformat(),
                    "sort": "created_at",
                    "order": "desc",
                    "page": page,
                    "per_page": per_page,
                },
            )
            items = payload.get("items") or []
            pages = self._page_count(payload, per_page)
            yield from items
            if not items or (pages is None and len(items) < per_page):
                break
            page += 1

    def booking_detail(self, booking_id):
        return self._get(f"event_calendars/{booking_id}")

    def apartment_titles(self):
        options = self._get("bookings/filter_options")
        return {
            item["id"]: item["title"]
            for item in options.get("apartments") or []
        }

    def list_expenses(self, start, end):
        options = self._get("bookings/filter_options")
        apartment_ids = [item["id"] for item in options.get("apartments") or []]
        response = self._request(
            "POST", "statistics/expenses",
            json={
                "apartment_ids": apartment_ids,
                "period": {"begin_date": start.isoformat(), "end_date": end.isoformat()},
            },
        )
        if response.status_code != 200:
            raise RuntimeError(f"Ошибка чтения расходов: HTTP {response.status_code}")
        return response.json().get("items") or []

    def iter_payments(self, start, end):
        page = 1
        per_page = 100
        pages = None
        while pages is None or page <= pages:
            payload = self._read_payments_page(start, end, page, per_page)
            items = payload.get("items") or []
            pages = self._page_count(payload, per_page)
            yield from items
            if not items or (pages is None and len(items) < per_page):
                break
            page += 1

    def close(self):
        self.session.close()


def default_period():
    today = date.today()
    first_this_month = today.replace(day=1)
    start = (first_this_month - timedelta(days=1)).replace(day=1)
    end = today + timedelta(days=370)
    return start, end


def month_ranges(start, end):
    current = start
    while current <= end:
        next_month = (current.replace(day=28) + timedelta(days=4)).replace(day=1)
        month_end = min(end, next_month - timedelta(days=1))
        yield current, month_end
        current = month_end + timedelta(days=1)


def sync(db_path, credentials_path, start=None, end=None, payments_start=None, payments_end=None,
         date_type="stay", progress=None):
    notify = progress or (lambda text: None)
    db = Database(db_path)
    create_backup(db_path)
    if start is None or end is None:
        default_start, default_end = default_period()
        start = start or default_start
        end = end or default_end
    payments_start = payments_start or start
    payments_end = payments_end or end
    started = datetime.now().astimezone().isoformat(timespec="seconds")
    run_id = db.start_sync(started)
    bookings_count = 0
    payments_count = 0
    expenses_count = 0
    unallocated_count = 0
    client = None
    try:
        username, password = load_credentials(credentials_path)
        notify("Вход в RealtyCalendar…")
        client = RealtyCalendarReadOnly(username, password, progress=notify)
        months = list(month_ranges(min(start, payments_start), max(end, payments_end)))
        occurrences = defaultdict(int)
        apartment_titles = None
        for month_number, (month_start, month_end) in enumerate(months, 1):
            month_booking_ids = set()
            payment_contexts = {}
            month_bookings = 0
            month_payments = 0
            month_expenses = 0
            try:
                booking_start = max(start, month_start)
                booking_end = min(end, month_end)
                if booking_start <= booking_end:
                    notify(f"{month_start:%m.%Y} ({month_number}/{len(months)}): чтение броней…")
                    for item in client.iter_bookings(booking_start, booking_end, date_type):
                        booking_id = int(item["id"])
                        month_booking_ids.add(booking_id)
                        list_hash = db.booking_hash(item)
                        if db.booking_needs_detail(booking_id, list_hash):
                            detail = client.booking_detail(booking_id)
                            time.sleep(0.04)
                        else:
                            detail = None
                        if detail is None:
                            with db.connect() as conn:
                                row = conn.execute(
                                    "SELECT raw_json FROM bookings WHERE id = ?", (booking_id,)
                                ).fetchone()
                                import json
                                detail = json.loads(row["raw_json"])["detail"]
                        synced_at = datetime.now().astimezone().isoformat(timespec="seconds")
                        db.upsert_booking(item, detail, list_hash, synced_at)
                        bookings_count += 1
                        month_bookings += 1
                        if bookings_count % 10 == 0:
                            notify(f"{month_start:%m.%Y}: обработано броней всего {bookings_count}…")

                payment_start = max(payments_start, month_start)
                payment_end = min(payments_end, month_end)
                if payment_start <= payment_end:
                    notify(f"{month_start:%m.%Y} ({month_number}/{len(months)}): чтение платежей…")
                    for item in client.iter_payments(payment_start, payment_end):
                        event = item.get("event_calendar") or {}
                        base = (event.get("id"), item.get("paid_at"))
                        occurrence = occurrences[base]
                        occurrences[base] += 1
                        db.upsert_payment(
                            item, occurrence, datetime.now().astimezone().isoformat(timespec="seconds")
                        )
                        booking_id = event.get("id")
                        if booking_id:
                            month_booking_ids.add(booking_id)
                            payment_contexts[booking_id] = event
                        payments_count += 1
                        month_payments += 1

                    missing_booking_ids = [
                        booking_id for booking_id in month_booking_ids if not db.get_booking(booking_id)
                    ]
                    if missing_booking_ids:
                        notify(f"{month_start:%m.%Y}: догрузка связанных броней: {len(missing_booking_ids)}…")
                        if apartment_titles is None:
                            apartment_titles = client.apartment_titles()
                        for booking_id in missing_booking_ids:
                            detail = client.booking_detail(booking_id)
                            checkin = date.fromisoformat(detail["begin_date"])
                            checkout = date.fromisoformat(detail["end_date"])
                            client_data = detail.get("client") or {}
                            item = {
                                "id": booking_id,
                                "status": detail.get("status"),
                                "apartment_title": apartment_titles.get(
                                    detail.get("apartment_id"),
                                    payment_contexts.get(booking_id, {}).get("address") or "Без объекта",
                                ),
                                "arrival_date": detail["begin_date"],
                                "departure_date": detail["end_date"],
                                "nights": (checkout - checkin).days,
                                "created_at": None,
                                "amount": detail.get("amount"),
                                "paid": detail.get("prepaid_amount"),
                                "balance": None,
                                "source": {"title": detail.get("platform_name") or ""},
                                "guest": {"name": client_data.get("fio") or ""},
                                "contacts": {
                                    "phones": [client_data["phone"]] if client_data.get("phone") else []
                                },
                                "comment": detail.get("notes") or "",
                            }
                            db.upsert_booking(
                                item, detail, db.booking_hash(item),
                                datetime.now().astimezone().isoformat(timespec="seconds"),
                            )
                            bookings_count += 1
                            month_bookings += 1
                            time.sleep(0.04)

                    notify(f"{month_start:%m.%Y} ({month_number}/{len(months)}): чтение расходов…")
                    expense_items = client.list_expenses(payment_start, payment_end)
                    synced_at = datetime.now().astimezone().isoformat(timespec="seconds")
                    seen_expense_keys = set()
                    for item in expense_items:
                        seen_expense_keys.update(db.site_expense_external_keys(item))
                        synced_at = datetime.now().astimezone().isoformat(timespec="seconds")
                        status = db.upsert_site_expense(item, synced_at)
                        expenses_count += 1
                        month_expenses += 1
                        if status == "unallocated":
                            unallocated_count += 1
                    db.mark_missing_site_expenses(payment_start, payment_end, seen_expense_keys, synced_at)
                notify(f"{month_start:%m.%Y}: автоматический расчёт чистого дохода…")
                for booking_id in month_booking_ids:
                    db.recalculate_payment_net_amounts(booking_id)
                notify(
                    f"{month_start:%m.%Y}: сохранено — брони {month_bookings}, "
                    f"платежи {month_payments}, расходы {month_expenses}"
                )
            except Exception as exc:
                raise RuntimeError(
                    f"Ошибка загрузки за {month_start:%m.%Y}: {exc}. "
                    "Завершённые месяцы сохранены; повторите синхронизацию."
                ) from exc

        finished = datetime.now().astimezone().isoformat(timespec="seconds")
        message = f"Брони: {bookings_count}; платежи: {payments_count}; расходы: {expenses_count}"
        if unallocated_count:
            message += f"; требуют распределения по объектам: {unallocated_count}"
        db.finish_sync(run_id, finished, "ok", bookings_count, payments_count, message)
        db.set_meta("last_sync", finished)
        notify(f"Готово: {bookings_count} броней, {payments_count} платежей, {expenses_count} расходов")
        return bookings_count, payments_count, expenses_count
    except Exception as exc:
        finished = datetime.now().astimezone().isoformat(timespec="seconds")
        db.finish_sync(run_id, finished, "error", bookings_count, payments_count, str(exc))
        raise
    finally:
        if client:
            client.close()
