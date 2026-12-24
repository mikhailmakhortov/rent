import hashlib
import json
from datetime import datetime


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def data_checksum(data):
    return hashlib.sha256(canonical(data).encode("utf-8")).hexdigest()


def create_closure(db, data, report_path):
    owner_id = None
    property_id = None
    if data.get("is_group"):
        with db.connect() as conn:
            row = conn.execute("SELECT id FROM owners WHERE full_name = ?", (data["property"]["name"],)).fetchone()
            owner_id = row["id"] if row else None
    else:
        property_id = data["property"]["id"]
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    checksum = data_checksum(data)
    with db.connect() as conn:
        where = "period_start = ? AND period_end = ? AND owner_id IS ? AND property_id IS ?"
        params = (data["start"], data["end"], owner_id, property_id)
        previous = conn.execute(
            f"SELECT MAX(version) AS version FROM period_closures WHERE {where}", params
        ).fetchone()
        version = (previous["version"] or 0) + 1
        conn.execute(f"UPDATE period_closures SET superseded = 1 WHERE {where}", params)
        cur = conn.execute(
            """INSERT INTO period_closures(owner_id, property_id, period_start, period_end, version,
               data_json, checksum, report_path, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (owner_id, property_id, data["start"], data["end"], version, canonical(data),
             checksum, str(report_path), now),
        )
        return cur.lastrowid, version


def current_data_for_closure(db, closure):
    if closure["owner_id"]:
        owner = db.get_owner(closure["owner_id"])
        if not owner:
            return None
        return db.owner_report_data(
            owner["full_name"], start=closure["period_start"], end=closure["period_end"]
        )
    if closure["property_id"]:
        return db.report_data(
            closure["property_id"], start=closure["period_start"], end=closure["period_end"]
        )
    return None


def list_closures(db):
    with db.connect() as conn:
        rows = [dict(row) for row in conn.execute(
            """SELECT c.*, o.full_name AS owner_name, p.name AS property_name
               FROM period_closures c
               LEFT JOIN owners o ON o.id = c.owner_id
               LEFT JOIN properties p ON p.id = c.property_id
               ORDER BY c.id DESC"""
        )]
    for row in rows:
        current = current_data_for_closure(db, row)
        row["changed_after_close"] = bool(current and data_checksum(current) != row["checksum"])
    return rows
