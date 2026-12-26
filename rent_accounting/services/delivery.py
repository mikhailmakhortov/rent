import json
import smtplib
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path

import requests

from ..security import load_credentials, save_credentials


def config_paths(root):
    data = Path(root) / "data"
    return data / "sending.json", data / "smtp.dat", data / "telegram.dat"


def save_sending_settings(root, host, port, username, password, telegram_token):
    config_path, smtp_path, telegram_path = config_paths(root)
    config_path.write_text(json.dumps({
        "host": host.strip(), "port": int(port), "username": username.strip(),
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    if username.strip() and password:
        save_credentials(smtp_path, username, password)
    if telegram_token:
        save_credentials(telegram_path, "telegram_bot", telegram_token)


def load_sending_settings(root):
    config_path, smtp_path, telegram_path = config_paths(root)
    config = json.loads(config_path.read_text(encoding="utf-8")) if config_path.exists() else {}
    return config, smtp_path, telegram_path


def send_email(config, credentials_path, recipient, report_path, text):
    username, password = load_credentials(credentials_path)
    if not config.get("host"):
        raise ValueError("SMTP-сервер не настроен")
    message = EmailMessage()
    message["From"] = username
    message["To"] = recipient
    message["Subject"] = f"Отчёт по аренде: {Path(report_path).stem}"
    message.set_content(text or "Отчёт сформирован из локальной базы учёта аренды.")
    message.add_attachment(
        Path(report_path).read_bytes(),
        maintype="application",
        subtype="vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename=Path(report_path).name,
    )
    port = int(config.get("port", 465))
    smtp_class = smtplib.SMTP_SSL if port == 465 else smtplib.SMTP
    with smtp_class(config["host"], port, timeout=30) as server:
        if port == 587:
            server.starttls()
        server.login(username, password)
        server.send_message(message)


def send_telegram(credentials_path, recipient, report_path, text):
    _, token = load_credentials(credentials_path)
    response = requests.post(
        f"https://api.telegram.org/bot{token}/sendDocument",
        data={"chat_id": recipient, "caption": text or "Отчёт по аренде"},
        files={"document": (Path(report_path).name, Path(report_path).read_bytes())},
        timeout=45,
    )
    payload = response.json()
    if response.status_code != 200 or not payload.get("ok"):
        raise RuntimeError(payload.get("description") or f"Telegram HTTP {response.status_code}")


def send_report(db, closure_id, channel, recipient, text=""):
    with db.connect() as conn:
        closure = conn.execute("SELECT * FROM period_closures WHERE id = ?", (closure_id,)).fetchone()
        if not closure:
            raise ValueError("Зафиксированный отчёт не найден")
    if not Path(closure["report_path"]).exists():
        raise ValueError("Файл отчёта не найден")
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    with db.connect() as conn:
        delivery_id = conn.execute(
            """INSERT INTO report_deliveries(closure_id, owner_id, channel, recipient, report_path,
               status, created_at) VALUES (?, ?, ?, ?, ?, 'pending', ?)""",
            (closure_id, closure["owner_id"], channel, recipient, closure["report_path"], now),
        ).lastrowid
    try:
        if channel == "email":
            config, smtp_path, _ = load_sending_settings(Path(db.path).parent.parent)
            send_email(config, smtp_path, recipient, closure["report_path"], text)
        elif channel == "telegram":
            _, _, telegram_path = config_paths(Path(db.path).parent.parent)
            send_telegram(telegram_path, recipient, closure["report_path"], text)
        else:
            raise ValueError("Неизвестный канал отправки")
        status, error, sent_at = "sent", "", datetime.now().astimezone().isoformat(timespec="seconds")
    except Exception as exc:
        status, error, sent_at = "error", str(exc), None
    with db.connect() as conn:
        conn.execute(
            "UPDATE report_deliveries SET status = ?, error = ?, sent_at = ? WHERE id = ?",
            (status, error, sent_at, delivery_id),
        )
    if status == "error":
        raise RuntimeError(error)
    return delivery_id


def list_deliveries(db):
    with db.connect() as conn:
        return [dict(row) for row in conn.execute(
            """SELECT d.*, o.full_name AS owner_name FROM report_deliveries d
               LEFT JOIN owners o ON o.id = d.owner_id ORDER BY d.id DESC"""
        )]
