from collections import defaultdict


def check_site_changes(db, client, start, end, payments_start, payments_end):
    result = {"bookings_new": 0, "bookings_changed": 0, "payments_new": 0, "payments_changed": 0}
    for item in client.iter_bookings(start, end):
        list_hash = db.booking_hash(item)
        with db.connect() as conn:
            row = conn.execute("SELECT list_hash FROM bookings WHERE id = ?", (item["id"],)).fetchone()
        if not row:
            result["bookings_new"] += 1
        elif row["list_hash"] != list_hash:
            result["bookings_changed"] += 1
    occurrences = defaultdict(int)
    for item in client.iter_payments(payments_start, payments_end):
        event = item.get("event_calendar") or {}
        base = (event.get("id"), item.get("paid_at"))
        occurrence = occurrences[base]
        occurrences[base] += 1
        state = db.payment_change_state(item, occurrence)
        if state == "new":
            result["payments_new"] += 1
        elif state == "changed":
            result["payments_changed"] += 1
    result["total"] = sum(result.values())
    return result
