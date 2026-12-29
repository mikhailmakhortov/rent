import calendar
import hashlib
import json
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path

ACTIVE_BOOKING_STATUSES = ("booked", "active", "completed", "finished")
BOOKING_OVERRIDE_FIELDS = (
    "property_id", "property_name", "status", "checkin", "checkout", "nights",
    "source", "guest_name", "guest_phone", "manager", "notes",
)
BOOKING_EDIT_FIELDS = BOOKING_OVERRIDE_FIELDS + (
    "gross_amount", "additional_amount", "platform_commission", "net_amount",
    "correction_reason", "actual_nights", "expected_advance_amount",
    "expected_advance_date", "deposit_amount",
)
BOOKING_MONEY_FIELDS = (
    "gross_amount", "additional_amount", "platform_commission", "net_amount",
    "expected_advance_amount", "deposit_amount",
)


def money(value):
    return round(float(value or 0), 2)


def period_bounds(month=None, start=None, end=None):
    if month:
        year, month_number = (int(x) for x in month.split("-"))
        start = date(year, month_number, 1)
        end = date(year, month_number, calendar.monthrange(year, month_number)[1])
    elif isinstance(start, str):
        start = date.fromisoformat(start)
        end = date.fromisoformat(end)
    if not start or not end or start > end:
        raise ValueError("Некорректный период")
    return start, end


def months_between(start, end):
    result = []
    year, month = start.year, start.month
    while (year, month) <= (end.year, end.month):
        result.append(f"{year}-{month:02d}")
        month += 1
        if month == 13:
            year += 1
            month = 1
    return result


def allocate_booking(booking, period_start, period_end):
    result = dict(booking)
    checkin = date.fromisoformat(booking["checkin"])
    checkout = date.fromisoformat(booking["checkout"])
    date_nights = (checkout - checkin).days
    actual_nights = booking.get("actual_nights")
    full_nights = actual_nights if actual_nights is not None else date_nights
    effective_checkout = checkin + timedelta(days=full_nights)
    overlap_start = max(checkin, period_start)
    overlap_end = min(effective_checkout, period_end + timedelta(days=1))
    allocated_nights = max(0, (overlap_end - overlap_start).days)
    base_gross = money(booking.get("original_gross_amount", booking["gross_amount"]))
    base_additional = money(booking.get("original_additional_amount", booking["additional_amount"]))
    base_commission = money(
        booking.get("original_platform_commission", booking["platform_commission"])
    )
    additional_allocated = base_additional if period_start <= checkin <= period_end else 0
    lodging = money(base_gross - base_additional)
    if full_nights > 0:
        ratio = allocated_nights / full_nights
        lodging_allocated = money(lodging * ratio)
        commission_allocated = money(base_commission * ratio)
    else:
        lodging_allocated = 0
        commission_allocated = 0
    gross_allocated = money(lodging_allocated + additional_allocated)
    result.update({
        "original_nights": full_nights,
        "original_gross_amount": base_gross,
        "original_additional_amount": base_additional,
        "original_platform_commission": base_commission,
        "original_net_amount": booking["net_amount"],
        "effective_checkout": effective_checkout.isoformat(),
        "effective_nights": allocated_nights,
        "additional_amount": additional_allocated,
        "gross_amount": gross_allocated,
        "platform_commission": commission_allocated,
        "net_amount": money(gross_allocated - commission_allocated),
        "is_prorated": allocated_nights != full_nights or additional_allocated != base_additional,
    })
    return result


def canonical_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


class Database:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.init_schema()
        self.recalculate_all_payment_net_amounts()
        self.migrate_unallocated_site_expenses()

    @contextmanager
    def connect(self):
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def init_schema(self):
        with self.connect() as conn:
            conn.executescript(
                """
                PRAGMA journal_mode = WAL;
                CREATE TABLE IF NOT EXISTS owners (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    full_name TEXT NOT NULL UNIQUE,
                    phone TEXT DEFAULT '',
                    email TEXT DEFAULT '',
                    telegram TEXT DEFAULT '',
                    telegram_chat_id TEXT DEFAULT '',
                    notes TEXT DEFAULT '',
                    active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS properties (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    external_id INTEGER UNIQUE,
                    owner_id INTEGER REFERENCES owners(id),
                    name TEXT NOT NULL UNIQUE,
                    short_name TEXT,
                    owner_name TEXT DEFAULT '',
                    manager_percent REAL NOT NULL DEFAULT 25,
                    owner_percent REAL NOT NULL DEFAULT 75,
                    monthly_owner_adjustment REAL NOT NULL DEFAULT 0,
                    monthly_adjustment_comment TEXT DEFAULT '',
                    active INTEGER NOT NULL DEFAULT 1
                );
                CREATE TABLE IF NOT EXISTS bookings (
                    id INTEGER PRIMARY KEY,
                    property_id INTEGER REFERENCES properties(id),
                    property_name TEXT NOT NULL,
                    status TEXT,
                    is_deleted INTEGER NOT NULL DEFAULT 0,
                    local_deleted INTEGER NOT NULL DEFAULT 0,
                    is_unread INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT,
                    updated_at TEXT,
                    checkin TEXT NOT NULL,
                    checkout TEXT NOT NULL,
                    nights INTEGER NOT NULL DEFAULT 0,
                    gross_amount REAL NOT NULL DEFAULT 0,
                    additional_amount REAL NOT NULL DEFAULT 0,
                    platform_commission REAL NOT NULL DEFAULT 0,
                    net_amount REAL NOT NULL DEFAULT 0,
                    paid_amount REAL NOT NULL DEFAULT 0,
                    balance REAL NOT NULL DEFAULT 0,
                    source TEXT DEFAULT '',
                    guest_name TEXT DEFAULT '',
                    guest_phone TEXT DEFAULT '',
                    manager TEXT DEFAULT '',
                    responsible TEXT DEFAULT '',
                    notes TEXT DEFAULT '',
                    list_hash TEXT,
                    detail_synced_at TEXT,
                    edited INTEGER NOT NULL DEFAULT 0,
                    edited_at TEXT,
                    site_gross_amount REAL,
                    site_additional_amount REAL,
                    site_platform_commission REAL,
                    site_net_amount REAL,
                    correction_reason TEXT DEFAULT '',
                    actual_nights INTEGER,
                    expected_advance_amount REAL NOT NULL DEFAULT 0,
                    expected_advance_date TEXT,
                    deposit_amount REAL NOT NULL DEFAULT 0,
                    needs_review INTEGER NOT NULL DEFAULT 0,
                    change_details TEXT DEFAULT '',
                    last_seen_at TEXT,
                    raw_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_bookings_checkin ON bookings(checkin);
                CREATE INDEX IF NOT EXISTS idx_bookings_property ON bookings(property_id);
                CREATE TABLE IF NOT EXISTS booking_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    booking_id INTEGER NOT NULL,
                    changed_at TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    details TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_booking_history ON booking_history(booking_id, id);
                CREATE TABLE IF NOT EXISTS payments (
                    fingerprint TEXT PRIMARY KEY,
                    booking_id INTEGER,
                    paid_at TEXT NOT NULL,
                    property_name TEXT DEFAULT '',
                    amount REAL NOT NULL DEFAULT 0,
                    commission_amount REAL NOT NULL DEFAULT 0,
                    net_amount REAL NOT NULL DEFAULT 0,
                    net_edited INTEGER NOT NULL DEFAULT 0,
                    invoice_id INTEGER,
                    invoice_name TEXT DEFAULT '',
                    comment TEXT DEFAULT '',
                    user_name TEXT DEFAULT '',
                    guest_name TEXT DEFAULT '',
                    guest_phone TEXT DEFAULT '',
                    canceled INTEGER NOT NULL DEFAULT 0,
                    deleted INTEGER NOT NULL DEFAULT 0,
                    local_deleted INTEGER NOT NULL DEFAULT 0,
                    is_unread INTEGER NOT NULL DEFAULT 0,
                    reviewed INTEGER NOT NULL DEFAULT 0,
                    reviewed_at TEXT,
                    edited INTEGER NOT NULL DEFAULT 0,
                    edited_at TEXT,
                    last_seen_at TEXT,
                    raw_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_payments_date ON payments(paid_at);
                CREATE INDEX IF NOT EXISTS idx_payments_booking ON payments(booking_id);
                CREATE TABLE IF NOT EXISTS expenses (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    property_id INTEGER NOT NULL REFERENCES properties(id),
                    expense_date TEXT NOT NULL,
                    amount REAL NOT NULL,
                    category TEXT NOT NULL,
                    comment TEXT DEFAULT '',
                    source TEXT NOT NULL DEFAULT 'local',
                    external_key TEXT UNIQUE,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    is_deleted INTEGER NOT NULL DEFAULT 0,
                    local_deleted INTEGER NOT NULL DEFAULT 0,
                    last_seen_at TEXT,
                    raw_json TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_expenses_date ON expenses(expense_date);
                CREATE TABLE IF NOT EXISTS adjustments (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    property_id INTEGER NOT NULL REFERENCES properties(id),
                    month TEXT NOT NULL,
                    amount REAL NOT NULL,
                    comment TEXT NOT NULL DEFAULT '',
                    UNIQUE(property_id, month, amount, comment)
                );
                CREATE TABLE IF NOT EXISTS period_closures (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    owner_id INTEGER REFERENCES owners(id),
                    property_id INTEGER REFERENCES properties(id),
                    period_start TEXT NOT NULL,
                    period_end TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    data_json TEXT NOT NULL,
                    checksum TEXT NOT NULL,
                    report_path TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    superseded INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS bank_transactions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    transaction_date TEXT NOT NULL,
                    amount REAL NOT NULL,
                    purpose TEXT DEFAULT '',
                    counterparty TEXT DEFAULT '',
                    fingerprint TEXT NOT NULL UNIQUE,
                    matched_payment TEXT,
                    match_status TEXT NOT NULL DEFAULT 'unmatched',
                    match_details TEXT DEFAULT '',
                    raw_json TEXT NOT NULL,
                    imported_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_bank_amount ON bank_transactions(amount, transaction_date);
                CREATE TABLE IF NOT EXISTS saved_filters (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL UNIQUE,
                    period_start TEXT NOT NULL,
                    period_end TEXT NOT NULL,
                    owner_name TEXT DEFAULT '',
                    property_id INTEGER,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS expense_templates (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL UNIQUE,
                    category TEXT NOT NULL,
                    amount REAL NOT NULL DEFAULT 0,
                    comment TEXT DEFAULT '',
                    active INTEGER NOT NULL DEFAULT 1
                );
                CREATE TABLE IF NOT EXISTS report_deliveries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    closure_id INTEGER REFERENCES period_closures(id),
                    owner_id INTEGER REFERENCES owners(id),
                    channel TEXT NOT NULL,
                    recipient TEXT NOT NULL,
                    report_path TEXT NOT NULL,
                    status TEXT NOT NULL,
                    error TEXT DEFAULT '',
                    created_at TEXT NOT NULL,
                    sent_at TEXT
                );
                CREATE TABLE IF NOT EXISTS commission_rules (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source TEXT NOT NULL UNIQUE,
                    min_percent REAL NOT NULL DEFAULT 0,
                    max_percent REAL NOT NULL DEFAULT 100,
                    enabled INTEGER NOT NULL DEFAULT 1
                );
                CREATE TABLE IF NOT EXISTS control_rules (
                    code TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1
                );
                CREATE TABLE IF NOT EXISTS custom_rules (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    scope_type TEXT NOT NULL,
                    field TEXT NOT NULL,
                    operator TEXT NOT NULL,
                    threshold TEXT DEFAULT '',
                    property_id INTEGER,
                    source TEXT DEFAULT '',
                    message TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1
                );
                CREATE TABLE IF NOT EXISTS anomaly_snoozes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    anomaly_type TEXT NOT NULL,
                    booking_id INTEGER NOT NULL,
                    until TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(anomaly_type, booking_id)
                );
                CREATE TABLE IF NOT EXISTS table_layouts (
                    tree_id TEXT PRIMARY KEY,
                    columns_json TEXT NOT NULL,
                    widths_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sync_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    started_at TEXT NOT NULL,
                    finished_at TEXT,
                    status TEXT NOT NULL,
                    bookings_count INTEGER NOT NULL DEFAULT 0,
                    payments_count INTEGER NOT NULL DEFAULT 0,
                    message TEXT DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS metadata (
                    key TEXT PRIMARY KEY,
                    value TEXT
                );
                """
            )
            expense_columns = {row["name"] for row in conn.execute("PRAGMA table_info(expenses)")}
            for name, definition in (
                ("is_deleted", "INTEGER NOT NULL DEFAULT 0"),
                ("local_deleted", "INTEGER NOT NULL DEFAULT 0"),
                ("last_seen_at", "TEXT"),
                ("raw_json", "TEXT"),
            ):
                if name not in expense_columns:
                    conn.execute(f"ALTER TABLE expenses ADD COLUMN {name} {definition}")
            booking_columns = {row["name"] for row in conn.execute("PRAGMA table_info(bookings)")}
            for name, definition in (
                ("additional_amount", "REAL NOT NULL DEFAULT 0"),
                ("local_deleted", "INTEGER NOT NULL DEFAULT 0"),
                ("is_unread", "INTEGER NOT NULL DEFAULT 0"),
                ("responsible", "TEXT DEFAULT ''"),
                ("edited", "INTEGER NOT NULL DEFAULT 0"),
                ("edited_at", "TEXT"),
                ("site_gross_amount", "REAL"),
                ("site_additional_amount", "REAL"),
                ("site_platform_commission", "REAL"),
                ("site_net_amount", "REAL"),
                ("correction_reason", "TEXT DEFAULT ''"),
                ("actual_nights", "INTEGER"),
                ("expected_advance_amount", "REAL NOT NULL DEFAULT 0"),
                ("expected_advance_date", "TEXT"),
                ("deposit_amount", "REAL NOT NULL DEFAULT 0"),
                ("needs_review", "INTEGER NOT NULL DEFAULT 0"),
                ("change_details", "TEXT DEFAULT ''"),
                ("local_overrides", "TEXT NOT NULL DEFAULT ''"),
            ):
                if name not in booking_columns:
                    conn.execute(f"ALTER TABLE bookings ADD COLUMN {name} {definition}")
            conn.execute(
                """UPDATE bookings SET
                   site_gross_amount = COALESCE(site_gross_amount, gross_amount),
                   site_additional_amount = COALESCE(site_additional_amount, additional_amount),
                   site_platform_commission = COALESCE(site_platform_commission, platform_commission),
                   site_net_amount = COALESCE(site_net_amount, net_amount)"""
            )
            payment_columns = {row["name"] for row in conn.execute("PRAGMA table_info(payments)")}
            for name, definition in (
                ("reviewed_at", "TEXT"),
                ("edited", "INTEGER NOT NULL DEFAULT 0"),
                ("edited_at", "TEXT"),
                ("local_deleted", "INTEGER NOT NULL DEFAULT 0"),
                ("is_unread", "INTEGER NOT NULL DEFAULT 0"),
                ("commission_amount", "REAL NOT NULL DEFAULT 0"),
                ("net_amount", "REAL NOT NULL DEFAULT 0"),
                ("net_edited", "INTEGER NOT NULL DEFAULT 0"),
            ):
                if name not in payment_columns:
                    conn.execute(f"ALTER TABLE payments ADD COLUMN {name} {definition}")
            owner_columns = {row["name"] for row in conn.execute("PRAGMA table_info(owners)")}
            if "telegram_chat_id" not in owner_columns:
                conn.execute("ALTER TABLE owners ADD COLUMN telegram_chat_id TEXT DEFAULT ''")
            property_columns = {row["name"] for row in conn.execute("PRAGMA table_info(properties)")}
            if "owner_id" not in property_columns:
                conn.execute("ALTER TABLE properties ADD COLUMN owner_id INTEGER REFERENCES owners(id)")
            now = datetime.now().astimezone().isoformat(timespec="seconds")
            conn.execute(
                """INSERT OR IGNORE INTO owners(full_name, created_at, updated_at)
                   SELECT DISTINCT owner_name, ?, ? FROM properties WHERE trim(owner_name) != ''""",
                (now, now),
            )
            conn.execute(
                """UPDATE properties SET owner_id = (
                       SELECT o.id FROM owners o WHERE o.full_name = properties.owner_name
                   ) WHERE trim(owner_name) != ''"""
            )
            conn.executemany(
                "INSERT OR IGNORE INTO commission_rules(source, min_percent, max_percent) VALUES (?, ?, ?)",
                (
                    ("Avito.ru", 1, 30), ("Ostrovok.ru", 1, 30), ("Sutochno.ru", 1, 30),
                    ("Яндекс Путешествия", 1, 30), ("Bronevik.com", 1, 30),
                    ("Ozon Travel", 1, 30), ("Apart Sharing", 1, 30),
                ),
            )
            conn.executemany(
                "INSERT OR IGNORE INTO control_rules(code, title) VALUES (?, ?)",
                (
                    ("duplicate_payment", "Повторы платежей"),
                    ("payment_without_booking", "Платёж без брони"),
                    ("refund_without_payment", "Возврат без положительного платежа"),
                    ("no_income", "Доход брони без поступлений"),
                    ("negative_income", "Отрицательный доход"),
                    ("advance", "Недоплата или опоздание аванса"),
                    ("closed_period", "Изменение закрытого отчёта"),
                ),
            )

    def get_meta(self, key, default=None):
        with self.connect() as conn:
            row = conn.execute("SELECT value FROM metadata WHERE key = ?", (key,)).fetchone()
            return row["value"] if row else default

    def set_meta(self, key, value):
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO metadata(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, str(value)),
            )

    def ensure_property(self, name, external_id=None):
        name = (name or "Без объекта").strip()
        with self.connect() as conn:
            row = None
            if external_id is not None:
                row = conn.execute("SELECT * FROM properties WHERE external_id = ?", (external_id,)).fetchone()
            if row is None:
                row = conn.execute("SELECT * FROM properties WHERE name = ?", (name,)).fetchone()
            if row is None:
                cur = conn.execute(
                    "INSERT INTO properties(name, short_name, external_id) VALUES (?, ?, ?)",
                    (name, name, external_id),
                )
                return cur.lastrowid
            if external_id is not None and row["external_id"] is None:
                conn.execute("UPDATE properties SET external_id = ? WHERE id = ?", (external_id, row["id"]))
            return row["id"]

    def list_owners(self):
        with self.connect() as conn:
            return [row["full_name"] for row in conn.execute(
                "SELECT full_name FROM owners WHERE active = 1 ORDER BY full_name"
            )]

    def list_owner_directory(self):
        with self.connect() as conn:
            return [dict(row) for row in conn.execute(
                """SELECT o.*, COUNT(p.id) AS properties_count,
                   GROUP_CONCAT(p.name, ', ') AS property_names
                   FROM owners o LEFT JOIN properties p ON p.owner_id = o.id AND p.active = 1
                   WHERE o.active = 1 GROUP BY o.id ORDER BY o.full_name"""
            )]

    def get_owner(self, owner_id):
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM owners WHERE id = ?", (owner_id,)).fetchone()
            return dict(row) if row else None

    def save_owner(self, full_name, phone, email, telegram, notes="", owner_id=None, telegram_chat_id=""):
        full_name = full_name.strip()
        if not full_name:
            raise ValueError("Укажите ФИО собственника")
        if email.strip() and "@" not in email:
            raise ValueError("Проверьте адрес электронной почты")
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        with self.connect() as conn:
            if owner_id:
                conn.execute(
                    """UPDATE owners SET full_name = ?, phone = ?, email = ?, telegram = ?,
                       telegram_chat_id = ?, notes = ?, updated_at = ? WHERE id = ?""",
                    (full_name, phone.strip(), email.strip(), telegram.strip(), telegram_chat_id.strip(),
                     notes.strip(), now, owner_id),
                )
                conn.execute(
                    "UPDATE properties SET owner_name = ? WHERE owner_id = ?", (full_name, owner_id)
                )
                return owner_id
            cur = conn.execute(
                """INSERT INTO owners(full_name, phone, email, telegram, telegram_chat_id, notes, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (full_name, phone.strip(), email.strip(), telegram.strip(), telegram_chat_id.strip(),
                 notes.strip(), now, now),
            )
            return cur.lastrowid

    def assign_owner(self, property_ids, owner_name):
        owner_name = owner_name.strip()
        if not owner_name:
            raise ValueError("Укажите имя собственника")
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        with self.connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO owners(full_name, created_at, updated_at) VALUES (?, ?, ?)",
                (owner_name, now, now),
            )
            owner_id = conn.execute("SELECT id FROM owners WHERE full_name = ?", (owner_name,)).fetchone()["id"]
            conn.executemany(
                "UPDATE properties SET owner_name = ?, owner_id = ? WHERE id = ?",
                [(owner_name, owner_id, property_id) for property_id in property_ids],
            )

    def list_properties(self, active_only=False, owner_name=None):
        sql = "SELECT * FROM properties"
        params = []
        if active_only:
            sql += " WHERE active = 1"
        if owner_name:
            sql += " AND" if active_only else " WHERE"
            sql += " owner_name = ?"
            params.append(owner_name)
        sql += " ORDER BY name"
        with self.connect() as conn:
            return [dict(row) for row in conn.execute(sql, params)]

    def get_property(self, property_id):
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM properties WHERE id = ?", (property_id,)).fetchone()
            return dict(row) if row else None

    def find_property(self, text):
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM properties WHERE name = ? OR short_name = ? OR CAST(external_id AS TEXT) = ?",
                (text, text, text),
            ).fetchone()
            if row:
                return dict(row)
            row = conn.execute(
                "SELECT * FROM properties WHERE name LIKE ? ORDER BY active DESC, name LIMIT 1",
                (f"%{text}%",),
            ).fetchone()
            return dict(row) if row else None

    def save_property_settings(self, property_id, owner_name, manager_percent, owner_percent,
                               monthly_owner_adjustment, monthly_adjustment_comment, short_name):
        manager_percent = float(manager_percent)
        owner_percent = float(owner_percent)
        if manager_percent < 0 or owner_percent < 0 or manager_percent > 100 or owner_percent > 100:
            raise ValueError("Проценты должны быть от 0 до 100")
        with self.connect() as conn:
            conn.execute(
                """UPDATE properties SET owner_name = ?, manager_percent = ?, owner_percent = ?,
                   monthly_owner_adjustment = ?, monthly_adjustment_comment = ?, short_name = ?
                   WHERE id = ?""",
                (owner_name.strip(), manager_percent, owner_percent, money(monthly_owner_adjustment),
                 monthly_adjustment_comment.strip(), short_name.strip(), property_id),
            )
            owner_name = owner_name.strip()
            if owner_name:
                now = datetime.now().astimezone().isoformat(timespec="seconds")
                conn.execute(
                    "INSERT OR IGNORE INTO owners(full_name, created_at, updated_at) VALUES (?, ?, ?)",
                    (owner_name, now, now),
                )
                owner_id = conn.execute("SELECT id FROM owners WHERE full_name = ?", (owner_name,)).fetchone()["id"]
            else:
                owner_id = None
            conn.execute("UPDATE properties SET owner_id = ? WHERE id = ?", (owner_id, property_id))

    def assign_responsible(self, booking_ids, responsible):
        with self.connect() as conn:
            conn.executemany(
                "UPDATE bookings SET responsible = ? WHERE id = ?",
                [(responsible.strip(), booking_id) for booking_id in booking_ids],
            )

    def booking_hash(self, item):
        return hashlib.sha256(canonical_json(item).encode("utf-8")).hexdigest()

    def booking_needs_detail(self, booking_id, list_hash):
        with self.connect() as conn:
            row = conn.execute(
                "SELECT list_hash, detail_synced_at FROM bookings WHERE id = ?", (booking_id,)
            ).fetchone()
            return row is None or row["detail_synced_at"] is None or row["list_hash"] != list_hash

    @staticmethod
    def _booking_site_changes(existing, checkin, checkout, nights, gross, additional, commission):
        if not existing:
            return {}
        candidate = {
            "checkin": checkin, "checkout": checkout, "nights": nights,
            "gross_amount": gross, "additional_amount": additional, "platform_commission": commission,
        }
        old_fields = {
            "checkin": "checkin", "checkout": "checkout", "nights": "nights",
            "gross_amount": "site_gross_amount", "additional_amount": "site_additional_amount",
            "platform_commission": "site_platform_commission",
        }
        changes = {}
        for field, old_field in old_fields.items():
            old = existing[old_field]
            new = candidate[field]
            if field in ("gross_amount", "additional_amount", "platform_commission"):
                old, new = money(old), money(new)
            if old != new:
                changes[field] = {"before": old, "after": new}
        return changes

    def upsert_booking(self, item, detail, list_hash, synced_at):
        detail = detail or {}
        booking_id = int(item["id"])
        property_name = item.get("apartment_title") or "Без объекта"
        property_id = self.ensure_property(property_name, detail.get("apartment_id"))
        guest = detail.get("client") or item.get("guest") or {}
        contacts = item.get("contacts") or {}
        phones = contacts.get("phones") or []
        phone = guest.get("phone") or (phones[0] if phones else "")
        source = item.get("source") or {}
        if isinstance(source, dict):
            source = source.get("title") or detail.get("platform_name") or ""
        checkin = item.get("arrival_date") or detail.get("begin_date")
        checkout = item.get("departure_date") or detail.get("end_date")
        if not checkin or not checkout:
            raise ValueError(f"У брони {booking_id} нет дат проживания")
        lodging = money(detail.get("amount", item.get("amount")))
        gross = money(detail.get("total_amount", lodging))
        additional = money(gross - lodging)
        commission = money(detail.get("platform_tax"))
        raw = canonical_json({"list": item, "detail": detail})
        nights = int(item.get("nights") or 0)
        with self.connect() as conn:
            existing = conn.execute("SELECT * FROM bookings WHERE id = ?", (booking_id,)).fetchone()
            changes = self._booking_site_changes(
                existing, checkin, checkout, nights, gross, additional, commission
            )
            change_details = canonical_json(changes) if changes else (existing["change_details"] if existing else "")
            needs_review = bool(
                existing and existing["edited"] and (changes or existing["needs_review"])
            )
            unread = 1 if not existing or existing["list_hash"] != list_hash else existing["is_unread"]
            conn.execute(
                """INSERT INTO bookings(
                       id, property_id, property_name, status, is_deleted, created_at, updated_at,
                       checkin, checkout, nights, gross_amount, additional_amount, platform_commission, net_amount,
                       paid_amount, balance, source, guest_name, guest_phone, manager, notes,
                       list_hash, detail_synced_at, site_gross_amount, site_additional_amount,
                       site_platform_commission, site_net_amount, needs_review, change_details,
                       is_unread, last_seen_at, raw_json
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET
                       property_id = excluded.property_id, property_name = excluded.property_name,
                       status = excluded.status, is_deleted = excluded.is_deleted,
                       created_at = excluded.created_at, updated_at = excluded.updated_at,
                       checkin = excluded.checkin, checkout = excluded.checkout, nights = excluded.nights,
                       gross_amount = CASE WHEN bookings.edited = 1 THEN bookings.gross_amount ELSE excluded.gross_amount END,
                       additional_amount = CASE WHEN bookings.edited = 1 THEN bookings.additional_amount ELSE excluded.additional_amount END,
                       platform_commission = CASE WHEN bookings.edited = 1 THEN bookings.platform_commission ELSE excluded.platform_commission END,
                       net_amount = CASE WHEN bookings.edited = 1 THEN bookings.net_amount ELSE excluded.net_amount END,
                       paid_amount = excluded.paid_amount,
                       balance = excluded.balance, source = excluded.source,
                       guest_name = excluded.guest_name, guest_phone = excluded.guest_phone,
                       manager = excluded.manager, notes = excluded.notes, list_hash = excluded.list_hash,
                       detail_synced_at = excluded.detail_synced_at,
                       site_gross_amount = excluded.site_gross_amount,
                       site_additional_amount = excluded.site_additional_amount,
                       site_platform_commission = excluded.site_platform_commission,
                       site_net_amount = excluded.site_net_amount,
                       needs_review = excluded.needs_review, change_details = excluded.change_details,
                       is_unread = excluded.is_unread,
                       last_seen_at = excluded.last_seen_at, raw_json = excluded.raw_json""",
                (
                    booking_id, property_id, property_name, item.get("status") or detail.get("status"),
                    int(bool(detail.get("is_delete"))), item.get("created_at"), detail.get("updated_at"),
                    checkin, checkout, nights, gross, additional, commission, money(gross - commission),
                    money(item.get("paid")), money(item.get("balance")), source or "",
                    guest.get("fio") or guest.get("name") or "", phone or "", item.get("manager_name") or "",
                    detail.get("notes") or item.get("comment") or "", list_hash, synced_at,
                    gross, additional, commission, money(gross - commission), int(needs_review),
                    change_details, int(unread), synced_at, raw,
                ),
            )
            if existing and existing["local_overrides"]:
                overrides = json.loads(existing["local_overrides"] or "{}")
                fields = [field for field in BOOKING_OVERRIDE_FIELDS if field in overrides]
                if fields:
                    assignments = ", ".join(f"{field} = ?" for field in fields)
                    conn.execute(
                        f"UPDATE bookings SET {assignments} WHERE id = ?",
                        [overrides[field] for field in fields] + [booking_id],
                    )
            if changes and (not existing or existing["change_details"] != change_details):
                conn.execute(
                    "INSERT INTO booking_history(booking_id, changed_at, event_type, details) VALUES (?, ?, 'site_change', ?)",
                    (booking_id, synced_at, change_details),
                )

    def get_booking(self, booking_id):
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM bookings WHERE id = ?", (booking_id,)).fetchone()
            return dict(row) if row else None

    def update_booking_financials(self, booking_id, lodging_total, platform_commission,
                                  correction_reason="", actual_nights=None):
        lodging_total = money(lodging_total)
        platform_commission = money(platform_commission)
        if lodging_total < 0 or platform_commission < 0:
            raise ValueError("Стоимость и комиссия не могут быть отрицательными")
        if actual_nights is not None and (actual_nights < 0 or actual_nights > 3650):
            raise ValueError("Некорректное количество фактических суток")
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        with self.connect() as conn:
            row = conn.execute(
                "SELECT additional_amount FROM bookings WHERE id = ?", (booking_id,)
            ).fetchone()
            if not row:
                raise ValueError("Связанная бронь не найдена")
            gross = money(lodging_total + row["additional_amount"])
            details = canonical_json({
                "lodging_total": lodging_total, "platform_commission": platform_commission,
                "correction_reason": correction_reason, "actual_nights": actual_nights,
            })
            conn.execute(
                """UPDATE bookings SET gross_amount = ?, platform_commission = ?, net_amount = ?,
                   correction_reason = ?, actual_nights = ?, needs_review = 0,
                   edited = 1, edited_at = ? WHERE id = ?""",
                (gross, platform_commission, money(gross - platform_commission),
                 correction_reason, actual_nights, now, booking_id),
            )
            conn.execute(
                "INSERT INTO booking_history(booking_id, changed_at, event_type, details) VALUES (?, ?, 'local_edit', ?)",
                (booking_id, now, details),
            )
        self.recalculate_payment_net_amounts(booking_id)

    def _site_booking_values(self, row):
        raw = json.loads(row["raw_json"] or "{}")
        item = raw.get("list") or {}
        detail = raw.get("detail") or {}
        checkin = item.get("arrival_date") or detail.get("begin_date") or row["checkin"]
        checkout = item.get("departure_date") or detail.get("end_date") or row["checkout"]
        property_id = row["property_id"]
        external_id = detail.get("apartment_id")
        if external_id is not None:
            with self.connect() as conn:
                prop = conn.execute(
                    "SELECT id FROM properties WHERE external_id = ?", (external_id,)
                ).fetchone()
                if prop:
                    property_id = prop["id"]
        guest = detail.get("client") or item.get("guest") or {}
        contacts = item.get("contacts") or {}
        phones = contacts.get("phones") or []
        source = item.get("source") or {}
        if isinstance(source, dict):
            source = source.get("title") or detail.get("platform_name") or ""
        gross = row["site_gross_amount"] if row["site_gross_amount"] is not None else row["gross_amount"]
        additional = (
            row["site_additional_amount"]
            if row["site_additional_amount"] is not None else row["additional_amount"]
        )
        commission = (
            row["site_platform_commission"]
            if row["site_platform_commission"] is not None else row["platform_commission"]
        )
        net = row["site_net_amount"] if row["site_net_amount"] is not None else money(gross - commission)
        return {
            "property_id": property_id,
            "property_name": item.get("apartment_title") or row["property_name"],
            "status": item.get("status") or detail.get("status") or row["status"],
            "checkin": checkin, "checkout": checkout,
            "nights": int(item.get("nights") or row["nights"]),
            "gross_amount": money(gross), "additional_amount": money(additional),
            "platform_commission": money(commission), "net_amount": money(net),
            "source": source or "",
            "guest_name": guest.get("fio") or guest.get("name") or "",
            "guest_phone": guest.get("phone") or (phones[0] if phones else ""),
            "manager": item.get("manager_name") or "",
            "notes": detail.get("notes") or item.get("comment") or "",
        }

    def update_booking_local(self, booking_id, changes):
        row = self.get_booking(booking_id)
        if not row:
            raise ValueError("Бронь не найдена")
        unknown = set(changes) - set(BOOKING_EDIT_FIELDS)
        if unknown:
            raise ValueError(f"Нельзя изменять поля: {', '.join(sorted(unknown))}")
        clean = {}
        for field, value in changes.items():
            if field in BOOKING_MONEY_FIELDS:
                clean[field] = money(value)
            elif field in ("property_id", "nights"):
                clean[field] = int(value)
            elif field == "actual_nights":
                clean[field] = None if value in (None, "") else int(value)
            elif field == "expected_advance_date":
                clean[field] = str(value).strip() or None
            else:
                clean[field] = str(value or "").strip()
        if "property_id" in clean:
            prop = self.get_property(clean["property_id"])
            if not prop:
                raise ValueError("Объект не найден")
            clean["property_name"] = prop["name"]
        checkin = date.fromisoformat(clean.get("checkin", row["checkin"]))
        checkout = date.fromisoformat(clean.get("checkout", row["checkout"]))
        if checkout < checkin:
            raise ValueError("Дата выезда не может быть раньше даты заезда")
        for field in BOOKING_MONEY_FIELDS:
            if field in clean and clean[field] < 0:
                raise ValueError("Суммы в брони не могут быть отрицательными")
        if "nights" in clean and not 0 <= clean["nights"] <= 3650:
            raise ValueError("Некорректное количество суток")
        if clean.get("actual_nights") is not None and not 0 <= clean["actual_nights"] <= 3650:
            raise ValueError("Некорректное фактическое количество суток")
        if clean.get("expected_advance_date"):
            date.fromisoformat(clean["expected_advance_date"])

        site = self._site_booking_values(row)
        overrides = json.loads(row["local_overrides"] or "{}")
        for field, value in clean.items():
            if field in BOOKING_OVERRIDE_FIELDS:
                same = value == site.get(field)
                if field in ("nights", "property_id"):
                    same = int(value) == int(site.get(field) or 0)
                if same:
                    overrides.pop(field, None)
                else:
                    overrides[field] = value

        now = datetime.now().astimezone().isoformat(timespec="seconds")
        write_values = dict(clean)
        write_values["local_overrides"] = canonical_json(overrides) if overrides else ""
        write_values["needs_review"] = 0
        with self.connect() as conn:
            assignments = ", ".join(f"{field} = ?" for field in write_values)
            conn.execute(
                f"UPDATE bookings SET {assignments} WHERE id = ?",
                list(write_values.values()) + [booking_id],
            )
            updated = conn.execute("SELECT * FROM bookings WHERE id = ?", (booking_id,)).fetchone()
            updated = dict(updated)
            financial_changed = any(
                money(updated[field]) != money(site[field])
                for field in ("gross_amount", "additional_amount", "platform_commission", "net_amount")
            )
            edited = bool(overrides) or financial_changed or bool(updated["correction_reason"])
            conn.execute(
                "UPDATE bookings SET edited = ?, edited_at = ? WHERE id = ?",
                (int(edited), now if edited else None, booking_id),
            )
            conn.execute(
                "INSERT INTO booking_history(booking_id, changed_at, event_type, details) VALUES (?, ?, 'local_edit', ?)",
                (booking_id, now, canonical_json({"changes": clean, "overrides": overrides})),
            )
        self.recalculate_payment_net_amounts(booking_id)
        return self.get_booking(booking_id)

    def reset_booking_to_site(self, booking_id):
        row = self.get_booking(booking_id)
        if not row:
            raise ValueError("Бронь не найдена")
        site = self._site_booking_values(row)
        values = dict(site)
        values.update({
            "correction_reason": "", "actual_nights": None, "local_overrides": "",
            "edited": 0, "needs_review": 0,
        })
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        with self.connect() as conn:
            assignments = ", ".join(f"{field} = ?" for field in values)
            conn.execute(
                f"UPDATE bookings SET {assignments}, edited_at = NULL WHERE id = ?",
                list(values.values()) + [booking_id],
            )
            conn.execute(
                "INSERT INTO booking_history(booking_id, changed_at, event_type, details) VALUES (?, ?, 'reset_to_site', ?)",
                (booking_id, now, canonical_json({"reset": True})),
            )
        self.recalculate_payment_net_amounts(booking_id)
        return self.get_booking(booking_id)

    def update_booking_advance(self, booking_id, expected_amount, expected_date):
        expected_amount = money(expected_amount)
        if expected_amount < 0:
            raise ValueError("Ожидаемый аванс не может быть отрицательным")
        if expected_amount and not expected_date:
            raise ValueError("Укажите ожидаемую дату аванса")
        if expected_date:
            date.fromisoformat(expected_date)
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        with self.connect() as conn:
            conn.execute(
                """UPDATE bookings SET expected_advance_amount = ?, expected_advance_date = ?
                   WHERE id = ?""",
                (expected_amount, expected_date or None, booking_id),
            )
            conn.execute(
                "INSERT INTO booking_history(booking_id, changed_at, event_type, details) VALUES (?, ?, 'advance_edit', ?)",
                (booking_id, now, canonical_json({
                    "expected_amount": expected_amount, "expected_date": expected_date,
                })),
            )

    def update_booking_deposit(self, booking_id, amount):
        amount = money(amount)
        if amount < 0:
            raise ValueError("Залог не может быть отрицательным")
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        with self.connect() as conn:
            conn.execute("UPDATE bookings SET deposit_amount = ? WHERE id = ?", (amount, booking_id))
            conn.execute(
                "INSERT INTO booking_history(booking_id, changed_at, event_type, details) VALUES (?, ?, 'deposit_edit', ?)",
                (booking_id, now, canonical_json({"deposit_amount": amount})),
            )

    def payments_by_booking(self):
        grouped = {}
        for payment in self.list_payments():
            grouped.setdefault(payment["booking_id"], []).append(payment)
        return grouped

    def advance_info(self, booking_id, payments=None, booking=None):
        booking = booking or self.get_booking(booking_id)
        if not booking:
            raise ValueError("Бронь не найдена")
        expected = money(booking["expected_advance_amount"])
        expected_date = booking["expected_advance_date"]
        if payments is None:
            payments = [x for x in self.list_payments() if x["booking_id"] == booking_id]
        advance_payments = [
            x for x in payments if x["paid_at"][:10] <= booking["checkin"]
        ]
        received = money(sum(x["amount"] for x in advance_payments))
        on_time = money(sum(
            x["amount"] for x in advance_payments
            if expected_date and x["paid_at"][:10] <= expected_date
        ))
        difference = money(received - expected)
        if not expected:
            status = "Не задан"
        elif difference < -0.009:
            status = "Недоплата"
        elif expected_date and on_time < expected:
            status = "Оплачен с опозданием"
        else:
            status = "Оплачен"
        return {
            "expected": expected, "expected_date": expected_date, "received": received,
            "on_time": on_time, "difference": difference, "status": status,
        }

    def list_booking_reviews(self, month=None, start=None, end=None):
        with self.connect() as conn:
            rows = [dict(row) for row in conn.execute(
                """SELECT *, COALESCE(actual_nights, nights) AS effective_nights
                   FROM bookings WHERE needs_review = 1 AND local_deleted = 0 ORDER BY checkin, id"""
            )]
        if month or start:
            allowed_ids = {
                item["id"] for item in self.list_bookings(
                    month, include_inactive=True, start=start, end=end
                )
            }
            rows = [item for item in rows if item["id"] in allowed_ids]
        return rows

    def booking_history(self, booking_id):
        with self.connect() as conn:
            return [dict(row) for row in conn.execute(
                "SELECT * FROM booking_history WHERE booking_id = ? ORDER BY id DESC", (booking_id,)
            )]

    def resolve_booking_review(self, booking_id, accept_site):
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM bookings WHERE id = ?", (booking_id,)).fetchone()
            if not row:
                raise ValueError("Бронь не найдена")
            if accept_site:
                conn.execute(
                    """UPDATE bookings SET gross_amount = site_gross_amount,
                       additional_amount = site_additional_amount,
                       platform_commission = site_platform_commission, net_amount = site_net_amount,
                       edited = 0, edited_at = NULL, correction_reason = '', actual_nights = NULL,
                       needs_review = 0, change_details = '' WHERE id = ?""",
                    (booking_id,),
                )
                event_type = "accept_site"
            else:
                conn.execute(
                    "UPDATE bookings SET needs_review = 0, change_details = '' WHERE id = ?",
                    (booking_id,),
                )
                event_type = "keep_local"
            conn.execute(
                "INSERT INTO booking_history(booking_id, changed_at, event_type, details) VALUES (?, ?, ?, ?)",
                (booking_id, now, event_type, row["change_details"] or "{}"),
            )
        self.recalculate_payment_net_amounts(booking_id)

    def payment_fingerprint(self, item, occurrence=0):
        event = item.get("event_calendar") or {}
        invoice = item.get("invoice") or {}
        user = item.get("user") or {}
        guest = item.get("guest") or {}
        base = canonical_json([
            item.get("paid_at"), event.get("id"), money(item.get("amount")), invoice.get("id"),
            item.get("comment"), user.get("id"), guest.get("phone"), occurrence,
        ])
        return hashlib.sha256(base.encode("utf-8")).hexdigest()

    def payment_change_state(self, item, occurrence=0):
        event = item.get("event_calendar") or {}
        with self.connect() as conn:
            rows = conn.execute(
                """SELECT raw_json FROM payments WHERE booking_id = ?
                   AND json_extract(raw_json, '$.paid_at') = ? ORDER BY fingerprint""",
                (event.get("id"), item.get("paid_at")),
            ).fetchall()
        if not rows:
            return "new"
        row = rows[min(occurrence, len(rows) - 1)]
        return "unchanged" if row["raw_json"] == canonical_json(item) else "changed"

    def upsert_payment(self, item, occurrence, synced_at):
        event = item.get("event_calendar") or {}
        invoice = item.get("invoice") or {}
        user = item.get("user") or {}
        guest = item.get("guest") or {}
        fingerprint = self.payment_fingerprint(item, occurrence)
        with self.connect() as conn:
            natural_rows = conn.execute(
                """SELECT fingerprint FROM payments WHERE booking_id = ?
                   AND json_extract(raw_json, '$.paid_at') = ? ORDER BY fingerprint""",
                (event.get("id"), item.get("paid_at")),
            ).fetchall()
            if occurrence < len(natural_rows):
                fingerprint = natural_rows[occurrence]["fingerprint"]
            existing = conn.execute(
                "SELECT raw_json, is_unread FROM payments WHERE fingerprint = ?", (fingerprint,)
            ).fetchone()
            unread = 1 if not existing or existing["raw_json"] != canonical_json(item) else existing["is_unread"]
            conn.execute(
                """INSERT INTO payments(
                       fingerprint, booking_id, paid_at, property_name, amount, invoice_id, invoice_name,
                       comment, user_name, guest_name, guest_phone, canceled, deleted, is_unread, last_seen_at, raw_json
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(fingerprint) DO UPDATE SET
                       booking_id = excluded.booking_id,
                       paid_at = CASE WHEN payments.edited = 1 THEN payments.paid_at ELSE excluded.paid_at END,
                       property_name = excluded.property_name,
                       amount = CASE WHEN payments.edited = 1 THEN payments.amount ELSE excluded.amount END,
                       invoice_id = excluded.invoice_id,
                       invoice_name = CASE WHEN payments.edited = 1 THEN payments.invoice_name ELSE excluded.invoice_name END,
                       comment = CASE WHEN payments.edited = 1 THEN payments.comment ELSE excluded.comment END,
                       user_name = excluded.user_name,
                       guest_name = CASE WHEN payments.edited = 1 THEN payments.guest_name ELSE excluded.guest_name END,
                       guest_phone = CASE WHEN payments.edited = 1 THEN payments.guest_phone ELSE excluded.guest_phone END,
                       canceled = excluded.canceled, deleted = excluded.deleted,
                       is_unread = CASE WHEN payments.raw_json = excluded.raw_json
                                        THEN payments.is_unread ELSE 1 END,
                       last_seen_at = excluded.last_seen_at, raw_json = excluded.raw_json""",
                (
                    fingerprint, event.get("id"), item.get("paid_at"), event.get("address") or "",
                    money(item.get("amount")), invoice.get("id"), invoice.get("title") or "",
                    item.get("comment") or "", user.get("name") or "", guest.get("fio") or "",
                    guest.get("phone") or "", int(bool(event.get("canceled"))),
                    int(bool(event.get("deleted"))), int(unread), synced_at, canonical_json(item),
                ),
            )

    def get_payment(self, fingerprint):
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM payments WHERE fingerprint = ?", (fingerprint,)).fetchone()
            return dict(row) if row else None

    def update_payment(self, fingerprint, paid_at, amount, invoice_name, guest_name, guest_phone, comment,
                       reviewed, net_amount=None):
        parsed_date = datetime.fromisoformat(paid_at.strip())
        paid_at = parsed_date.isoformat(timespec="seconds")
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        booking_id = None
        with self.connect() as conn:
            current = conn.execute("SELECT * FROM payments WHERE fingerprint = ?", (fingerprint,)).fetchone()
            if not current:
                raise ValueError("Платёж не найден")
            booking_id = current["booking_id"]
            conn.execute(
                """UPDATE payments SET paid_at = ?, amount = ?, invoice_name = ?, guest_name = ?,
                   guest_phone = ?, comment = ?, reviewed = ?, reviewed_at = ?, edited = 1, edited_at = ?
                   WHERE fingerprint = ?""",
                (paid_at, money(amount), invoice_name.strip(), guest_name.strip(), guest_phone.strip(),
                 comment.strip(), int(bool(reviewed)), now if reviewed else None, now, fingerprint),
            )
            if net_amount is not None and money(net_amount) != money(current["net_amount"]):
                conn.execute(
                    "UPDATE payments SET net_amount = ?, net_edited = 1 WHERE fingerprint = ?",
                    (money(net_amount), fingerprint),
                )
        if booking_id:
            self.recalculate_payment_net_amounts(booking_id)

    def recalculate_all_payment_net_amounts(self):
        with self.connect() as conn:
            ids = [row["booking_id"] for row in conn.execute(
                "SELECT DISTINCT booking_id FROM payments WHERE booking_id IS NOT NULL"
            )]
        for booking_id in ids:
            self.recalculate_payment_net_amounts(booking_id)

    def recalculate_payment_net_amounts(self, booking_id):
        if not booking_id:
            return
        with self.connect() as conn:
            booking = conn.execute("SELECT * FROM bookings WHERE id = ?", (booking_id,)).fetchone()
            payments = [dict(row) for row in conn.execute(
                "SELECT * FROM payments WHERE booking_id = ? AND deleted = 0 AND local_deleted = 0 ORDER BY paid_at, fingerprint",
                (booking_id,),
            )]
            if not booking or not payments:
                return
            gross = money(booking["gross_amount"])
            commission = money(booking["platform_commission"])
            calculated = {}
            for payment in payments:
                if payment["net_edited"]:
                    calculated[payment["fingerprint"]] = money(payment["net_amount"])
                elif gross:
                    share = commission * payment["amount"] / gross
                    calculated[payment["fingerprint"]] = money(payment["amount"] - share)
                else:
                    calculated[payment["fingerprint"]] = money(payment["amount"])
            paid_total = money(sum(x["amount"] for x in payments))
            has_manual_net = any(x["net_edited"] for x in payments)
            if not has_manual_net and abs(paid_total - gross) < 0.01:
                residual = money(booking["net_amount"] - sum(calculated.values()))
                if residual:
                    calculated[payments[-1]["fingerprint"]] = money(
                        calculated[payments[-1]["fingerprint"]] + residual
                    )
            for fingerprint, net_amount in calculated.items():
                payment = next(x for x in payments if x["fingerprint"] == fingerprint)
                conn.execute(
                    "UPDATE payments SET net_amount = ?, commission_amount = ? WHERE fingerprint = ?",
                    (net_amount, money(payment["amount"] - net_amount), fingerprint),
                )
            has_refund = any(x["amount"] < 0 for x in payments)
            mismatch = has_refund and abs(paid_total - gross) >= 1.0
            current_details = booking["change_details"] or ""
            if mismatch:
                details = canonical_json({
                    "payment_reconciliation": {
                        "before": paid_total, "after": gross,
                        "message": "Возврат не совпадает с изменением стоимости брони",
                    }
                })
                conn.execute(
                    "UPDATE bookings SET needs_review = 1, change_details = ? WHERE id = ?",
                    (details, booking_id),
                )
            elif '"payment_reconciliation"' in current_details:
                conn.execute(
                    """UPDATE bookings SET needs_review = 0, change_details = '' WHERE id = ?""",
                    (booking_id,),
                )

    def set_payment_reviewed(self, fingerprint, reviewed):
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        with self.connect() as conn:
            conn.execute(
                "UPDATE payments SET reviewed = ?, reviewed_at = ? WHERE fingerprint = ?",
                (int(bool(reviewed)), now if reviewed else None, fingerprint),
            )

    def start_sync(self, started_at):
        with self.connect() as conn:
            return conn.execute(
                "INSERT INTO sync_runs(started_at, status) VALUES (?, 'running')", (started_at,)
            ).lastrowid

    def finish_sync(self, run_id, finished_at, status, bookings_count=0, payments_count=0, message=""):
        with self.connect() as conn:
            conn.execute(
                """UPDATE sync_runs SET finished_at = ?, status = ?, bookings_count = ?,
                   payments_count = ?, message = ? WHERE id = ?""",
                (finished_at, status, bookings_count, payments_count, message, run_id),
            )

    def add_expense(self, property_id, expense_date, amount, category, comment="", source="local", external_key=None):
        amount = money(amount)
        if amount <= 0:
            raise ValueError("Сумма расхода должна быть больше нуля")
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        with self.connect() as conn:
            return conn.execute(
                """INSERT INTO expenses(property_id, expense_date, amount, category, comment, source,
                   external_key, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (property_id, expense_date, amount, category.strip(), comment.strip(), source,
                 external_key, now, now),
            ).lastrowid

    @staticmethod
    def site_expense_external_keys(item):
        base = f"realtycalendar:{item['id']}"
        apartments = item.get("apartments") or []
        if len(apartments) > 1:
            return [f"{base}:{apartment['id']}" for apartment in apartments]
        return [base]

    def _upsert_site_expense_row(self, item, property_id, external_key, amount, comment,
                                synced_at, preserve_property=False, match_local=False):
        category = (item.get("expense_category") or {}).get("title") or "Прочее"
        expense_date = item.get("paid_at")
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        raw = canonical_json(item)
        with self.connect() as conn:
            row = conn.execute(
                "SELECT id, property_id FROM expenses WHERE external_key = ?", (external_key,)
            ).fetchone()
            if row is None and match_local:
                row = conn.execute(
                    """SELECT id, property_id FROM expenses
                       WHERE property_id = ? AND expense_date = ? AND amount = ?
                         AND lower(trim(category)) = lower(trim(?)) AND external_key IS NULL""",
                    (property_id, expense_date, amount, category),
                ).fetchone()
            if row is None:
                conn.execute(
                    """INSERT INTO expenses(property_id, expense_date, amount, category, comment, source,
                       external_key, created_at, updated_at, is_deleted, last_seen_at, raw_json)
                       VALUES (?, ?, ?, ?, ?, 'RealtyCalendar', ?, ?, ?, 0, ?, ?)""",
                    (property_id, expense_date, amount, category, comment, external_key, now, now, synced_at, raw),
                )
            else:
                target_property_id = row["property_id"] if preserve_property else property_id
                conn.execute(
                    """UPDATE expenses SET property_id = ?, expense_date = ?, amount = ?, category = ?,
                       comment = ?, source = 'RealtyCalendar', external_key = ?, updated_at = ?,
                       is_deleted = 0, last_seen_at = ?, raw_json = ? WHERE id = ?""",
                    (target_property_id, expense_date, amount, category, comment, external_key, now,
                     synced_at, raw, row["id"]),
                )

    def upsert_site_expense(self, item, synced_at):
        apartments = item.get("apartments") or []
        base_key = f"realtycalendar:{item['id']}"
        if len(apartments) <= 1:
            property_id = (
                self.ensure_property(apartments[0].get("title_or_address"), apartments[0].get("id"))
                if apartments else self.ensure_property("Нераспределённые расходы сайта", None)
            )
            self._upsert_site_expense_row(
                item, property_id, base_key, money(item.get("amount")), item.get("comment") or "",
                synced_at, preserve_property=not apartments, match_local=True,
            )
            return "allocated" if apartments else "unallocated"

        now = datetime.now().astimezone().isoformat(timespec="seconds")
        with self.connect() as conn:
            conn.execute(
                """UPDATE expenses SET is_deleted = 1, updated_at = ?
                   WHERE external_key = ?""",
                (now, base_key),
            )
        total_cents = int(round(money(item.get("amount")) * 100))
        base_cents, remainder = divmod(total_cents, len(apartments))
        original_comment = item.get("comment") or ""
        comment = (
            f"{original_comment} · " if original_comment else ""
        ) + "равное распределение общего расхода"
        for index, apartment in enumerate(apartments):
            property_id = self.ensure_property(
                apartment.get("title_or_address"), apartment.get("id")
            )
            share_cents = base_cents + (1 if index < remainder else 0)
            self._upsert_site_expense_row(
                item, property_id, f"{base_key}:{apartment['id']}", money(share_cents / 100),
                comment, synced_at, preserve_property=True,
            )
        return "allocated"

    def migrate_unallocated_site_expenses(self):
        with self.connect() as conn:
            rows = [dict(row) for row in conn.execute(
                """SELECT e.id, e.raw_json, e.last_seen_at FROM expenses e
                   JOIN properties p ON p.id = e.property_id
                   WHERE p.name = ? AND e.source = 'RealtyCalendar'
                     AND e.local_deleted = 0 AND e.is_deleted = 0""",
                ("Нераспределённые расходы сайта",),
            )]
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        for row in rows:
            try:
                item = json.loads(row["raw_json"] or "{}")
            except (TypeError, ValueError):
                continue
            if item.get("id") and item.get("apartments"):
                self.upsert_site_expense(item, row["last_seen_at"] or now)
        with self.connect() as conn:
            conn.execute(
                """UPDATE properties SET active = 0 WHERE name = ?
                   AND NOT EXISTS (
                       SELECT 1 FROM expenses WHERE property_id = properties.id
                         AND local_deleted = 0 AND is_deleted = 0
                   )""",
                ("Нераспределённые расходы сайта",),
            )

    def mark_missing_site_expenses(self, start, end, seen_keys, synced_at):
        seen_keys = set(seen_keys)
        with self.connect() as conn:
            rows = conn.execute(
                """SELECT id, external_key FROM expenses WHERE source = 'RealtyCalendar'
                   AND expense_date >= ? AND expense_date <= ? AND is_deleted = 0""",
                (start.isoformat(), end.isoformat()),
            ).fetchall()
            for row in rows:
                if row["external_key"] not in seen_keys:
                    conn.execute(
                        "UPDATE expenses SET is_deleted = 1, last_seen_at = ?, updated_at = ? WHERE id = ?",
                        (synced_at, synced_at, row["id"]),
                    )

    def mark_read(self, record_type, record_ids):
        mapping = {"payment": ("payments", "fingerprint"), "booking": ("bookings", "id")}
        table, key = mapping[record_type]
        with self.connect() as conn:
            conn.executemany(
                f"UPDATE {table} SET is_unread = 0 WHERE {key} = ?",
                [(record_id,) for record_id in record_ids],
            )

    def set_local_deleted(self, record_type, record_id, deleted):
        mapping = {
            "payment": ("payments", "fingerprint"),
            "booking": ("bookings", "id"),
            "expense": ("expenses", "id"),
        }
        if record_type not in mapping:
            raise ValueError("Неизвестный тип записи")
        table, key = mapping[record_type]
        with self.connect() as conn:
            conn.execute(
                f"UPDATE {table} SET local_deleted = ? WHERE {key} = ?",
                (int(bool(deleted)), record_id),
            )

    def update_expense(self, expense_id, expense_date, amount, category, comment, property_id=None):
        amount = money(amount)
        if amount <= 0:
            raise ValueError("Сумма расхода должна быть больше нуля")
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        with self.connect() as conn:
            if property_id is None:
                conn.execute(
                    """UPDATE expenses SET expense_date = ?, amount = ?, category = ?, comment = ?, updated_at = ?
                       WHERE id = ?""",
                    (expense_date, amount, category.strip(), comment.strip(), now, expense_id),
                )
            else:
                conn.execute(
                    """UPDATE expenses SET property_id = ?, expense_date = ?, amount = ?, category = ?,
                       comment = ?, updated_at = ? WHERE id = ?""",
                    (property_id, expense_date, amount, category.strip(), comment.strip(), now, expense_id),
                )

    def delete_expense(self, expense_id):
        self.set_local_deleted("expense", expense_id, True)

    def list_expenses(self, month=None, property_id=None, start=None, end=None, owner_name=None,
                      include_local_deleted=False):
        sql = """SELECT e.*, p.name AS property_name FROM expenses e
                 JOIN properties p ON p.id = e.property_id WHERE e.is_deleted = 0"""
        if not include_local_deleted:
            sql += " AND e.local_deleted = 0"
        params = []
        if month or start:
            period_start, period_end = period_bounds(month, start, end)
            sql += " AND e.expense_date BETWEEN ? AND ?"
            params.extend((period_start.isoformat(), period_end.isoformat()))
        if property_id:
            sql += " AND e.property_id = ?"
            params.append(property_id)
        if owner_name:
            sql += " AND p.owner_name = ?"
            params.append(owner_name)
        sql += " ORDER BY e.expense_date DESC, e.id DESC"
        with self.connect() as conn:
            return [dict(row) for row in conn.execute(sql, params)]

    def add_adjustment(self, property_id, month, amount, comment):
        with self.connect() as conn:
            return conn.execute(
                "INSERT INTO adjustments(property_id, month, amount, comment) VALUES (?, ?, ?, ?)",
                (property_id, month, money(amount), comment.strip()),
            ).lastrowid

    def list_adjustments(self, property_id, month):
        with self.connect() as conn:
            return [dict(row) for row in conn.execute(
                "SELECT * FROM adjustments WHERE property_id = ? AND month = ? ORDER BY id",
                (property_id, month),
            )]

    def delete_adjustment(self, adjustment_id):
        with self.connect() as conn:
            conn.execute("DELETE FROM adjustments WHERE id = ?", (adjustment_id,))

    def list_bookings(self, month=None, property_id=None, include_inactive=False, start=None, end=None,
                      owner_name=None, include_local_deleted=False):
        sql = "SELECT *, COALESCE(actual_nights, nights) AS effective_nights FROM bookings WHERE 1 = 1"
        if not include_local_deleted:
            sql += " AND local_deleted = 0"
        params = []
        if month or start:
            period_start, period_end = period_bounds(month, start, end)
            sql += """ AND checkin <= ? AND (
                       date(checkin, '+' || COALESCE(actual_nights, nights) || ' days') > ?
                       OR (actual_nights = 0 AND checkin >= ?)
                   )"""
            params.extend((period_end.isoformat(), period_start.isoformat(), period_start.isoformat()))
        if property_id:
            sql += " AND property_id = ?"
            params.append(property_id)
        if owner_name:
            sql += " AND property_id IN (SELECT id FROM properties WHERE owner_name = ?)"
            params.append(owner_name)
        if not include_inactive:
            sql += " AND is_deleted = 0 AND (status IS NULL OR status IN ('booked', 'active', 'completed', 'finished'))"
        sql += " ORDER BY checkin, id"
        with self.connect() as conn:
            rows = [dict(row) for row in conn.execute(sql, params)]
        if month or start:
            return [allocate_booking(row, period_start, period_end) for row in rows]
        return rows

    def list_payments(self, month=None, property_id=None, start=None, end=None, owner_name=None,
                      include_local_deleted=False):
        sql = """SELECT payments.*, COALESCE((
                     SELECT b.needs_review FROM bookings b WHERE b.id = payments.booking_id
                 ), 0) AS needs_attention
                 FROM payments WHERE deleted = 0"""
        if not include_local_deleted:
            sql += " AND local_deleted = 0"
        params = []
        if month or start:
            period_start, period_end = period_bounds(month, start, end)
            sql += " AND paid_at >= ? AND paid_at < ?"
            params.extend((period_start.isoformat(), (period_end + timedelta(days=1)).isoformat()))
        if property_id:
            sql += """ AND booking_id IN (
                           SELECT id FROM bookings WHERE property_id = ?
                       )"""
            params.append(property_id)
        if owner_name:
            sql += """ AND booking_id IN (
                           SELECT b.id FROM bookings b JOIN properties p ON p.id = b.property_id
                           WHERE p.owner_name = ?
                       )"""
            params.append(owner_name)
        sql += " ORDER BY paid_at DESC, fingerprint"
        with self.connect() as conn:
            return [dict(row) for row in conn.execute(sql, params)]

    def summary(self, month=None, start=None, end=None, property_id=None, owner_name=None):
        bookings = self.list_bookings(
            month, property_id=property_id, start=start, end=end, owner_name=owner_name
        )
        expenses = self.list_expenses(
            month, property_id=property_id, start=start, end=end, owner_name=owner_name
        )
        properties = self.list_properties(active_only=True, owner_name=owner_name)
        if property_id:
            properties = [item for item in properties if item["id"] == property_id]
        grouped = {item["id"]: {
            "id": item["id"], "name": item["name"], "short_name": item["short_name"],
            "owner_name": item["owner_name"], "bookings_count": 0, "nights": 0,
            "gross": 0, "commission": 0, "net": 0, "expenses": 0,
        } for item in properties}
        for booking in bookings:
            item = grouped.get(booking["property_id"])
            if not item:
                continue
            item["bookings_count"] += 1
            item["nights"] += booking["effective_nights"]
            item["gross"] += booking["gross_amount"]
            item["commission"] += booking["platform_commission"]
            item["net"] += booking["net_amount"]
        for expense in expenses:
            item = grouped.get(expense["property_id"])
            if item:
                item["expenses"] += expense["amount"]
        result = []
        for item in grouped.values():
            if not item["bookings_count"] and not item["expenses"]:
                continue
            for key in ("gross", "commission", "net", "expenses"):
                item[key] = money(item[key])
            item["profit"] = money(item["net"] - item["expenses"])
            result.append(item)
        return sorted(result, key=lambda item: item["name"])

    def report_data(self, property_id, month=None, start=None, end=None):
        prop = self.get_property(property_id)
        if not prop:
            raise ValueError("Объект не найден")
        period_start, period_end = period_bounds(month, start, end)
        bookings = self.list_bookings(month, property_id, start=start, end=end)
        expenses = sorted(
            self.list_expenses(month, property_id, start=start, end=end),
            key=lambda x: (x["expense_date"], x["id"]),
        )
        months = months_between(period_start, period_end)
        adjustments = []
        full_months = []
        for item_month in months:
            adjustments.extend(self.list_adjustments(property_id, item_month))
            month_start, month_end = period_bounds(item_month)
            if period_start <= month_start and period_end >= month_end:
                full_months.append(item_month)
        gross = money(sum(x["gross_amount"] for x in bookings))
        commission = money(sum(x["platform_commission"] for x in bookings))
        income = money(sum(x["net_amount"] for x in bookings))
        expense_total = money(sum(x["amount"] for x in expenses))
        profit = money(income - expense_total)
        manager = money(profit * prop["manager_percent"] / 100)
        owner_base = money(profit * prop["owner_percent"] / 100)
        recurring = money(prop["monthly_owner_adjustment"] * len(full_months))
        adjustment_total = money(recurring + sum(x["amount"] for x in adjustments))
        owner_total = money(owner_base + adjustment_total)
        is_single_month = len(months) == 1 and len(full_months) == 1
        period_key = months[0] if is_single_month else f"{period_start}_{period_end}"
        return {
            "property": prop, "is_group": False,
            "month": months[0], "start": period_start.isoformat(),
            "end": period_end.isoformat(), "period_key": period_key,
            "is_single_month": is_single_month, "bookings": bookings, "expenses": expenses,
            "adjustments": adjustments, "gross": gross, "commission": commission,
            "income": income, "expense_total": expense_total, "profit": profit,
            "manager": manager, "owner_base": owner_base, "recurring": recurring,
            "adjustment_total": adjustment_total, "owner_total": owner_total,
            "nights": sum(x["effective_nights"] for x in bookings),
        }

    def owner_report_data(self, owner_name, month=None, start=None, end=None):
        properties = self.list_properties(active_only=True, owner_name=owner_name)
        if not properties:
            raise ValueError("У собственника нет назначенных объектов")
        parts = [
            self.report_data(prop["id"], month, start=start, end=end)
            for prop in properties
        ]
        first = parts[0]
        combined = {
            "property": {
                "name": owner_name, "short_name": owner_name, "owner_name": owner_name,
                "manager_percent": 0, "owner_percent": 0,
            },
            "is_group": True, "properties": properties, "parts": parts,
            "month": first["month"], "start": first["start"], "end": first["end"],
            "period_key": first["period_key"], "is_single_month": first["is_single_month"],
            "bookings": sorted(
                [item for part in parts for item in part["bookings"]],
                key=lambda x: (x["checkin"], x["property_name"], x["id"]),
            ),
            "expenses": sorted(
                [item for part in parts for item in part["expenses"]],
                key=lambda x: (x["expense_date"], x["property_name"], x["id"]),
            ),
            "adjustments": [item for part in parts for item in part["adjustments"]],
        }
        for key in ("gross", "commission", "income", "expense_total", "profit", "manager",
                    "owner_base", "recurring", "adjustment_total", "owner_total", "nights"):
            combined[key] = money(sum(part[key] for part in parts))
        return combined
