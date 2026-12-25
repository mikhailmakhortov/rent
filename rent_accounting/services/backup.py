import sqlite3
from datetime import datetime
from pathlib import Path


def create_backup(db_path, backup_dir=None, keep=20):
    db_path = Path(db_path)
    backup_dir = Path(backup_dir) if backup_dir else db_path.parent / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    target = backup_dir / f"rent-{timestamp}.db"
    source = sqlite3.connect(db_path)
    try:
        destination = sqlite3.connect(target)
        with destination:
            source.backup(destination)
        destination.close()
    finally:
        source.close()
    check = sqlite3.connect(target.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        result = check.execute("PRAGMA integrity_check").fetchone()[0]
        if result != "ok":
            raise RuntimeError(f"Резервная копия повреждена: {result}")
    finally:
        check.close()
    backups = sorted(backup_dir.glob("rent-*.db"), key=lambda path: path.stat().st_mtime, reverse=True)
    for old in backups[keep:]:
        old.unlink()
    return target


def list_backups(db_path):
    backup_dir = Path(db_path).parent / "backups"
    result = []
    for path in sorted(backup_dir.glob("rent-*.db"), key=lambda item: item.stat().st_mtime, reverse=True):
        result.append({
            "path": path, "name": path.name, "size": path.stat().st_size,
            "created": datetime.fromtimestamp(path.stat().st_mtime),
        })
    return result


def verify_backup(path):
    connection = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
    try:
        result = connection.execute("PRAGMA integrity_check").fetchone()[0]
        if result != "ok":
            raise ValueError(f"Копия повреждена: {result}")
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        required = {"properties", "bookings", "payments", "owners"}
        if not required.issubset(tables):
            raise ValueError("Это не резервная копия учёта аренды")
    finally:
        connection.close()


def restore_backup(db_path, backup_path):
    db_path = Path(db_path)
    backup_path = Path(backup_path)
    verify_backup(backup_path)
    safety_copy = create_backup(db_path)
    source = sqlite3.connect(backup_path.resolve().as_uri() + "?mode=ro", uri=True)
    target = sqlite3.connect(db_path)
    try:
        with target:
            source.backup(target)
    finally:
        source.close()
        target.close()
    verify_backup(db_path)
    return safety_copy


def clear_database(db_path):
    backup = create_backup(db_path)
    connection = sqlite3.connect(db_path)
    try:
        connection.execute("PRAGMA foreign_keys = OFF")
        tables = [row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )]
        with connection:
            for table in tables:
                connection.execute(f'DELETE FROM "{table}"')
            connection.execute("DELETE FROM sqlite_sequence")
    finally:
        connection.close()
    return backup
