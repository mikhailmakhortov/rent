import os
from pathlib import Path
import sys
import traceback


def runtime_root():
    if os.environ.get("RENT_ACCOUNTING_HOME"):
        return Path(os.environ["RENT_ACCOUNTING_HOME"])
    if getattr(sys, "frozen", False):
        return Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "RentAccounting"
    return Path(__file__).resolve().parent


is_sync = "--sync" in sys.argv or "--sync-home" in sys.argv
try:
    if "--sync-home" in sys.argv:
        index = sys.argv.index("--sync-home")
        if index + 1 >= len(sys.argv):
            raise ValueError("Не указан путь рабочей папки для синхронизации")
        os.environ["RENT_ACCOUNTING_HOME"] = sys.argv[index + 1]
    if is_sync:
        from rent_accounting.cli import main
        sys.argv = [sys.argv[0], "sync"]
        main()
    else:
        from rent_accounting.app import main
        main()
except Exception:
    log_dir = runtime_root() / "data"
    log_dir.mkdir(parents=True, exist_ok=True)
    error_text = traceback.format_exc()
    (log_dir / "startup-error.log").write_text(error_text, encoding="utf-8")
    if is_sync:
        sys.exit(1)
    try:
        import tkinter as tk
        from tkinter import messagebox
        window = tk.Tk()
        window.withdraw()
        messagebox.showerror("Ошибка запуска", f"Подробности сохранены в:\n{log_dir / 'startup-error.log'}\n\n{error_text}")
        window.destroy()
    except Exception:
        pass
