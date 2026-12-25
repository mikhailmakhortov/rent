from datetime import datetime

from .closures import list_closures
from .custom_rules import evaluate_custom_rules
from ..db import money


def financial_state(db, booking_id, payments=None, advance=None, booking=None):
    booking = booking or db.get_booking(booking_id)
    if not booking:
        raise ValueError("Бронь не найдена")
    if payments is None:
        payments = [item for item in db.list_payments() if item["booking_id"] == booking_id]
    positive = money(sum(item["amount"] for item in payments if item["amount"] > 0))
    refunds = money(sum(item["amount"] for item in payments if item["amount"] < 0))
    paid = money(positive + refunds)
    gross = money(booking["gross_amount"])
    debt = money(max(gross - paid, 0))
    overpayment = money(max(paid - gross, 0))
    if booking["needs_review"]:
        status = "Требует сверки"
    elif overpayment:
        status = "Переплата"
    elif debt:
        status = "Долг гостя" if paid else "Нет поступлений"
    else:
        status = "Оплачено"
    return {
        "gross": gross, "positive": positive, "refunds": refunds, "paid": paid,
        "debt": debt, "overpayment": overpayment,
        "advance": advance or db.advance_info(booking_id, payments, booking),
        "deposit": money(booking["deposit_amount"]), "final_income": money(booking["net_amount"]),
        "status": status,
    }


def collect_anomalies(db, start=None, end=None):
    result = []
    bookings = db.list_bookings(include_inactive=False, start=start, end=end) if start else db.list_bookings(include_inactive=False)
    payment_groups = db.payments_by_booking()
    with db.connect() as conn:
        rules = {row["source"]: dict(row) for row in conn.execute(
            "SELECT * FROM commission_rules WHERE enabled = 1"
        )}
        enabled_rules = {row["code"]: row["enabled"] for row in conn.execute(
            "SELECT code, enabled FROM control_rules"
        )}
        duplicate_rows = conn.execute(
            """SELECT booking_id, amount, paid_at, COUNT(*) AS count FROM payments
               WHERE deleted = 0 AND local_deleted = 0 GROUP BY booking_id, amount, paid_at HAVING COUNT(*) > 1"""
        ).fetchall()
        payment_without_booking = conn.execute(
            """SELECT p.fingerprint, p.booking_id, p.amount FROM payments p
               LEFT JOIN bookings b ON b.id = p.booking_id
               WHERE p.deleted = 0 AND p.local_deleted = 0 AND b.id IS NULL"""
        ).fetchall()

    def add(item):
        if enabled_rules.get(item["type"], 1):
            result.append(item)
    for payment in payment_without_booking:
        add({"type": "payment_without_booking", "booking_id": payment["booking_id"],
                       "message": f"Платёж без связанной брони: {payment['amount']}"})
    for duplicate in duplicate_rows:
        add({"type": "duplicate_payment", "booking_id": duplicate["booking_id"],
                       "message": f"Повтор платежа {duplicate['amount']} от {duplicate['paid_at']}"})
    for booking in bookings:
        source = booking["source"]
        gross = booking["gross_amount"]
        commission = booking["platform_commission"]
        rule = rules.get(source)
        if rule and gross:
            percent = commission / gross * 100
            if commission <= 0:
                add({"type": "zero_commission", "booking_id": booking["id"],
                               "message": f"{source}: нулевая комиссия"})
            elif percent < rule["min_percent"] or percent > rule["max_percent"]:
                add({"type": "commission_rate", "booking_id": booking["id"],
                               "message": f"{source}: комиссия {percent:.2f}% вне правила"})
        if booking["net_amount"] < 0:
            add({"type": "negative_income", "booking_id": booking["id"],
                           "message": "Отрицательный доход брони"})
        state = financial_state(
            db, booking["id"], payment_groups.get(booking["id"], []), booking=booking
        )
        if gross > 0 and not state["positive"]:
            add({"type": "no_income", "booking_id": booking["id"],
                           "message": "Есть доход брони, но нет положительных поступлений"})
        if state["refunds"] and not state["positive"]:
            add({"type": "refund_without_payment", "booking_id": booking["id"],
                           "message": "Возврат без положительного платежа"})
        advance = state["advance"]
        if advance["expected"] and advance["status"] in ("Недоплата", "Оплачен с опозданием"):
            add({"type": "advance", "booking_id": booking["id"],
                           "message": f"Аванс: {advance['status']}; разница {advance['difference']}"})
    for closure in list_closures(db):
        if closure["changed_after_close"] and not closure["superseded"]:
            add({"type": "closed_period", "booking_id": None,
                           "message": f"Закрытый отчёт {closure['period_start']} — {closure['period_end']} изменился"})
    result.extend(evaluate_custom_rules(db, start, end))
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    with db.connect() as conn:
        snoozed = {(row["anomaly_type"], row["booking_id"]) for row in conn.execute(
            "SELECT anomaly_type, booking_id FROM anomaly_snoozes WHERE until > ?", (now,)
        )}
    return [item for item in result if (item["type"], item["booking_id"]) not in snoozed]


def task_counts(db, start, end, anomalies=None):
    payments = db.list_payments(start=start, end=end)
    anomalies = collect_anomalies(db, start, end) if anomalies is None else anomalies
    with db.connect() as conn:
        latest_sync = conn.execute("SELECT status FROM sync_runs ORDER BY id DESC LIMIT 1").fetchone()
        bank_unmatched = conn.execute(
            "SELECT COUNT(*) AS count FROM bank_transactions WHERE match_status != 'matched'"
        ).fetchone()["count"]
        deliveries = conn.execute(
            "SELECT COUNT(*) AS count FROM report_deliveries WHERE status = 'error'"
        ).fetchone()["count"]
    return {
        "unreviewed": sum(not item["reviewed"] for item in payments),
        "reviews": len(db.list_booking_reviews(start=start, end=end)),
        "anomalies": len(anomalies),
        "bank_unmatched": bank_unmatched,
        "sync_error": bool(latest_sync and latest_sync["status"] == "error"),
        "delivery_errors": deliveries,
    }
