from ..db import money

FIELDS = {
    "booking": (
        "gross_amount", "platform_commission", "net_amount", "effective_nights",
        "paid_amount", "debt", "overpayment", "advance_received",
    ),
    "payment": ("amount", "commission_amount", "net_amount"),
}


def matches_operator(value, operator, threshold):
    if operator == "empty":
        return value is None or value == ""
    if operator == "not_empty":
        return value is not None and value != ""
    if operator in (">", ">=", "<", "<="):
        left = float(value or 0)
        right = float(str(threshold).replace(",", "."))
        return {
            ">": left > right, ">=": left >= right,
            "<": left < right, "<=": left <= right,
        }[operator]
    if operator == "=":
        if isinstance(value, (int, float)):
            return float(value) == float(str(threshold).replace(",", "."))
        return str(value or "").casefold() == str(threshold or "").casefold()
    return False


def evaluate_custom_rules(db, start=None, end=None):
    with db.connect() as conn:
        rules = [dict(row) for row in conn.execute("SELECT * FROM custom_rules WHERE enabled = 1")]
    if not rules:
        return []
    bookings = db.list_bookings(start=start, end=end) if start else db.list_bookings()
    payments = db.list_payments(start=start, end=end) if start else db.list_payments()
    payment_groups = db.payments_by_booking()
    result = []
    for rule in rules:
        if rule["scope_type"] == "payment":
            records = payments
        else:
            records = bookings
        for record in records:
            if rule["property_id"] and record.get("property_id") != rule["property_id"]:
                continue
            linked_booking = db.get_booking(record["booking_id"]) if rule["scope_type"] == "payment" else record
            if rule["source"] and (linked_booking or {}).get("source") != rule["source"]:
                continue
            if rule["scope_type"] == "payment" and rule["property_id"]:
                if not linked_booking or linked_booking["property_id"] != rule["property_id"]:
                    continue
            value = record.get(rule["field"])
            if rule["field"] in ("debt", "overpayment"):
                booking = record if rule["scope_type"] == "booking" else db.get_booking(record["booking_id"])
                if not booking:
                    continue
                paid = money(sum(x["amount"] for x in payment_groups.get(booking["id"], [])))
                value = money(max(booking["gross_amount"] - paid, 0)) if rule["field"] == "debt" else money(max(paid - booking["gross_amount"], 0))
            elif rule["field"] == "advance_received":
                if rule["scope_type"] != "booking":
                    continue
                value = money(sum(
                    x["amount"] for x in payment_groups.get(record["id"], [])
                    if x["paid_at"][:10] <= record["checkin"]
                ))
            try:
                matched = matches_operator(value, rule["operator"], rule["threshold"])
            except (TypeError, ValueError):
                continue
            if matched:
                booking_id = record["id"] if rule["scope_type"] == "booking" else record["booking_id"]
                result.append({
                    "type": "custom_rule", "booking_id": booking_id,
                    "message": f"{rule['name']}: {rule['message']} (значение: {value})",
                    "rule_id": rule["id"],
                })
    return result
