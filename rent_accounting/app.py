import calendar as calendar_module
import json
import os
import subprocess
import sys
import threading
from datetime import date, datetime, timedelta
from pathlib import Path
import sv_ttk
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk
from tkinter import font as tkfont

from .db import BOOKING_MONEY_FIELDS, Database, money, period_bounds
from .ui import ModalWindow, StyledMenu, install_standard_editing
from .importers import apply_known_report_rules, import_owner_expenses
from .feature_dialogs import (
    BackupManagerDialog, DeliveryDialog, ExpenseTemplateDialog, MassPaymentDialog, ReportPreviewDialog,
    RulesDialog, SendingSettingsDialog, SharedExpenseDialog, SiteChangePopup,
)
from .reports import default_owner_path, default_summary_path, export_owner_report, export_summary
from .security import load_credentials, save_credentials
from .services.backup import clear_database, create_backup, restore_backup
from .services.bank import import_statement, list_bank_transactions, rematch_transactions
from .services.closures import create_closure, list_closures
from .services.controls import collect_anomalies, financial_state, task_counts
from .services.delivery import list_deliveries
from .services.report_batch import (
    fix_owner_reports, generate_owner_reports, owner_batch_rows, send_owner_reports,
)
from .services.updater import check_for_updates as check_latest_release, download_update, launch_update
from .services.watch import check_site_changes
from .site import RealtyCalendarReadOnly, default_period, sync
from . import __version__

ROOT = (
    Path(os.environ["RENT_ACCOUNTING_HOME"])
    if os.environ.get("RENT_ACCOUNTING_HOME")
    else Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "RentAccounting"
    if getattr(sys, "frozen", False)
    else Path(__file__).resolve().parent.parent
)
ROOT.mkdir(parents=True, exist_ok=True)
DATA_DIR = ROOT / "data"
DB_PATH = DATA_DIR / "rent.db"
CREDENTIALS_PATH = DATA_DIR / "realtycalendar.dat"
EXPENSE_CATEGORIES = (
    "Уборка", "Прачка", "Коммун. пл.", "интернет", "Реалти календарь",
    "Банк,сайт,склад", "Комиссия Банка", "Хоз. расходы", "Гости", "Кап. вложения", "налог",
)


def fmt_money(value):
    return f"{money(value):,.2f}".replace(",", " ").replace(".", ",")


def current_month():
    return date.today().strftime("%Y-%m")


def period_key(start, end):
    month = start[:7]
    month_start, month_end = period_bounds(month)
    if start == month_start.isoformat() and end == month_end.isoformat():
        return month
    return f"{start}_{end}"


def register_scheduled_sync_task(executable, home_root):
    if os.name != "nt":
        return False
    action = f'"{executable}" --sync-home "{home_root}"'
    result = subprocess.run(
        [
            "schtasks", "/Create", "/TN", "RentAccountingReadOnlySync", "/SC", "HOURLY",
            "/MO", "6", "/ST", "09:17", "/TR", action, "/F",
        ],
        capture_output=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return result.returncode == 0


def ensure_windows_scheduler():
    if not getattr(sys, "frozen", False) or os.name != "nt":
        return
    register_scheduled_sync_task(sys.executable, ROOT)


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Учёт аренды")
        install_standard_editing(self)
        screen_width, screen_height = self.winfo_screenwidth(), self.winfo_screenheight()
        max_width = max(800, screen_width - 40)
        max_height = max(500, screen_height - 60)
        self.minsize(min(1000, max_width), min(620, max_height))
        width = min(1360, max_width)
        height = min(820, max_height)
        self.geometry(f"{width}x{height}+{(screen_width - width) // 2}+{(screen_height - height) // 2}")
        self.configure(bg="#F4F7FB")
        self.db = Database(DB_PATH)
        create_backup(DB_PATH)
        today = date.today()
        self.from_var = tk.StringVar(value=today.replace(day=1).isoformat())
        self.to_var = tk.StringVar(value=today.isoformat())
        self.owner_var = tk.StringVar(value="Все собственники")
        self.property_var = tk.StringVar(value="Все объекты")
        self.search_var = tk.StringVar()
        self._search_debounce_job = None
        self._last_applied_search = ""
        self.status_var = tk.StringVar(value="Локальная база готова")
        self.last_sync_error = ""
        self.watch_running = False
        self.watch_snooze_until = None
        self.site_change_popup = None
        self.navigation_history = []
        self.tooltip = None
        self.tooltip_row = None
        self.sync_running = False
        self.properties = []
        self._configure_styles()
        self.apply_saved_density()
        self._build()
        self.search_var.trace_add("write", lambda *args: self._schedule_dynamic_search())
        self.reload_properties()
        self.refresh_all()
        self.bind("<Control-p>", lambda event: self.toggle_payments())
        self.bind("<Control-f>", lambda event: self.search_entry.focus_set())
        self.bind("<F5>", lambda event: self.start_sync())
        self.bind("<Alt-Left>", lambda event: self.go_back())
        ensure_windows_scheduler()
        self.after(1500, self.sync_if_stale)
        self.after(2500, self.auto_update_at_startup)
        self.after(15000, self.background_watch)
        self.after(6 * 60 * 60 * 1000, self.periodic_sync)

    def _configure_styles(self):
        style = ttk.Style(self)
        sv_ttk.set_theme("light")
        background = "#F4F7FB"
        foreground = "#172B4D"
        accent = "#2563EB"
        style.configure("TFrame", background=background)
        style.configure("Card.TFrame", background="#FFFFFF")
        style.configure("TLabel", background=background, foreground=foreground, font=("Segoe UI", 10))
        style.configure("Card.TLabel", background="#FFFFFF", foreground=foreground, font=("Segoe UI", 10))
        style.configure("Title.TLabel", background="#FFFFFF", foreground="#0F172A",
                        font=("Segoe UI Semibold", 19))
        style.configure("Subtitle.TLabel", background="#FFFFFF", foreground="#64748B",
                        font=("Segoe UI", 10))
        style.configure("CalendarTitle.TLabel", background="#FFFFFF", foreground=foreground,
                        font=("Segoe UI Semibold", 12))
        style.configure("CalendarWeekday.TLabel", background="#FFFFFF", foreground="#64748B")
        style.configure("TButton", padding=(12, 8), foreground=foreground,
                        font=("Segoe UI", 10))
        style.configure("Accent.TButton", background=accent, foreground="#FFFFFF",
                        font=("Segoe UI Semibold", 10))
        style.map("Accent.TButton", background=[("active", "#1D4ED8"), ("pressed", "#1E40AF")])
        style.configure("Date.TButton", background="#FFFFFF", foreground=foreground,
                        padding=(10, 7), arrowcolor=foreground)
        style.map("Date.TButton", background=[("active", "#EFF6FF")])
        style.configure("TEntry", fieldbackground="#FFFFFF", foreground=foreground, padding=7)
        style.configure("TCombobox", fieldbackground="#FFFFFF", background="#FFFFFF",
                        foreground=foreground, padding=6, arrowcolor="#64748B")
        style.configure("TCheckbutton", background=background, foreground=foreground)
        style.configure("TLabelframe", background=background, foreground=foreground)
        style.configure("TLabelframe.Label", background=background, foreground=foreground,
                        font=("Segoe UI Semibold", 10))
        style.configure("TNotebook", background=background, borderwidth=0)
        style.configure("TNotebook.Tab", padding=(18, 10), background="#E8EEF6",
                        foreground="#475569", font=("Segoe UI", 10))
        style.map("TNotebook.Tab", background=[("selected", "#FFFFFF")],
                  foreground=[("selected", accent)])
        style.configure("Treeview", background="#FFFFFF", fieldbackground="#FFFFFF",
                        foreground=foreground, rowheight=32, borderwidth=0,
                        font=("Segoe UI", 10))
        style.configure("Treeview.Heading", background="#E8EEF6", foreground="#334155",
                        padding=(10, 10), font=("Segoe UI Semibold", 9), relief="flat",
                        bordercolor="#CBD5E1")
        style.map("Treeview", background=[("selected", "#1E3A8A")],
                  foreground=[("selected", "#FFFFFF")])

    def set_density(self, mode, save=True):
        font_size, row_height = {"compact": (9, 25), "normal": (10, 32), "large": (11, 39)}[mode]
        ttk.Style(self).configure("Treeview", font=("Segoe UI", font_size), rowheight=row_height)
        if save:
            self.db.set_meta("table_density", mode)
            self.status_var.set("Плотность таблиц сохранена")

    def apply_saved_density(self):
        self.set_density(self.db.get_meta("table_density", "normal"), save=False)

    def _build(self):
        header = ttk.Frame(self, style="Card.TFrame", padding=(14, 10))
        header.pack(fill="x", pady=(0, 4))
        filters = ttk.Frame(header, style="Card.TFrame")
        filters.pack(side="left", fill="x", expand=True)
        ttk.Label(filters, text="Период", style="Card.TLabel").pack(side="left", padx=(0, 5))
        self.range_entry = DateRangeEntry(filters, self.from_var, self.to_var, self.refresh_all)
        self.range_entry.button.configure(width=21)
        self.range_entry.pack(side="left")
        ttk.Label(filters, text="Собственник", style="Card.TLabel").pack(side="left", padx=(12, 5))
        self.owner_box = ttk.Combobox(filters, textvariable=self.owner_var, state="readonly", width=18)
        self.owner_box.pack(side="left")
        self.owner_box.bind("<<ComboboxSelected>>", lambda event: self.owner_selected())
        ttk.Label(filters, text="Объект", style="Card.TLabel").pack(side="left", padx=(12, 5))
        self.property_box = ttk.Combobox(filters, textvariable=self.property_var, state="readonly", width=22)
        self.property_box.pack(side="left")
        self.property_box.bind("<<ComboboxSelected>>", lambda event: self.refresh_all())

        search_group = ttk.Frame(filters, style="Card.TFrame")
        search_group.pack(side="left", padx=(12, 0))
        ttk.Label(search_group, text="Поиск", style="Card.TLabel").pack(side="left", padx=(0, 6))
        self.search_entry = ttk.Entry(search_group, textvariable=self.search_var, width=19)
        self.search_entry.pack(side="left")
        self.search_entry.bind("<Return>", lambda event: self.refresh_all())

        actions = ttk.Frame(header, style="Card.TFrame")
        actions.pack(side="right")
        ttk.Button(actions, text="Настройки", command=self.open_settings).pack(side="left")
        ttk.Button(actions, text="Синхронизировать", style="Accent.TButton",
                   command=self.start_sync).pack(side="left", padx=(8, 0))
        self.saved_menu = StyledMenu(self)

        self.notebook = ttk.Notebook(self)
        self.notebook.pack(fill="both", expand=True, padx=14, pady=(4, 8))
        self._summary_tab()
        self._bookings_tab()
        self._payments_tab()
        self._reviews_tab()
        self._expenses_tab()
        self._owner_tab()
        self._owners_tab()
        self._bank_tab()
        self._report_history_tab()
        self._setup_context_menus()
        self.global_action_button = ttk.Button(
            self.notebook, text="Действия ▸", command=self.toggle_active_action_panel
        )
        self.global_action_button.place(relx=1.0, x=-8, y=5, anchor="ne")
        self.global_action_button.lift()
        self.notebook.bind("<<NotebookTabChanged>>", lambda event: self._update_global_action_button(), add="+")
        self.control_center_notebook.bind("<<NotebookTabChanged>>", lambda event: self._update_global_action_button(), add="+")
        self.owner_report_notebook.bind("<<NotebookTabChanged>>", lambda event: self._update_global_action_button(), add="+")
        self._update_global_action_button()
        ttk.Label(self, textvariable=self.status_var, anchor="w", padding=(16, 7),
                  foreground="#475569").pack(fill="x", side="bottom")

    def _setup_context_menus(self):
        self.summary_tree.set_row_menu(lambda: [
            ("Открыть объект в отчётах", self.open_summary_object),
            ("Платежи к проверке", lambda: self._select_tab_by_title("Платежи")),
            ("Перейти к сверке", lambda: self._select_tab_by_title("Контроль")),
            ("Перейти в банк", lambda: self._select_tab_by_title("Банк")),
            ("Выгрузить общую сводку", self.export_summary),
        ])
        self.bookings_tree.set_row_menu(lambda: [
            ("Изменить бронь", self.edit_booking),
            ("Открыть платежи брони", self.open_booking_payments),
            ("Прочитано", lambda: self.mark_selected_read(self.bookings_tree, "booking")),
            ("-", None),
            ("Удалить / вернуть", self.toggle_bookings_deleted),
        ])
        self.payments_tree.set_row_menu(lambda: [
            ("Изменить платёж", self.edit_payment),
            ("Провести / снять отметку", self.toggle_payments, "Ctrl+P"),
            ("Изменить выбранные…", self.edit_selected_payments),
            ("Прочитано", lambda: self.mark_selected_read(self.payments_tree, "payment")),
            ("-", None),
            ("Удалить / вернуть", self.toggle_payments_deleted),
            ("Провести все видимые…", self.review_all_visible),
        ])
        self.reviews_tree.set_row_menu(lambda: [
            ("Открыть корректировку", self.edit_review_booking),
            ("Принять данные сайта", lambda: self.resolve_review(True)),
            ("Оставить локальные", lambda: self.resolve_review(False)),
            ("История брони", self.show_booking_history),
        ])
        self.expenses_tree.set_row_menu(lambda: [
            ("Изменить расход", self.edit_expense),
            ("Добавить расход", self.add_expense),
            ("Шаблон расхода", lambda: ExpenseTemplateDialog(self)),
            ("Общий расход", self.add_shared_expense),
            ("Импорт из старого Excel", self.import_expenses),
            ("-", None),
            ("Удалить / вернуть", self.toggle_expense_deleted),
        ])
        self.adjustments_tree.set_row_menu(lambda: [
            ("Сформировать Excel", self.export_owner),
            ("Предпросмотр отчёта", self.preview_owner),
            ("Зафиксировать версию", self.close_owner_period),
            ("Отправить отчёт…", self.send_owner_report),
            ("Настроить отправку", lambda: SendingSettingsDialog(self)),
            ("Проценты и реквизиты", self.edit_property),
            ("Назначить объекты собственнику", self.assign_owner),
            ("Добавить корректировку", self.add_adjustment),
            ("-", None),
            ("Удалить выбранную корректировку", self.delete_adjustment),
        ])
        self.bank_tree.set_row_menu(lambda: [
            ("Повторить сопоставление", self.rematch_bank),
            ("Импорт CSV / Excel…", self.import_bank),
        ])
        self.control_tree.set_row_menu(lambda: [
            ("Перейти к броне", lambda: self.open_anomaly_target(1)),
            ("Показать платежи", lambda: self.open_anomaly_target(2)),
            ("Открыть корректировку", self.edit_anomaly),
            ("Провести связанные", self.conduct_anomaly_payments),
            ("Отложить на 7 дней", self.snooze_anomaly),
            ("Назначить ответственного", self.assign_anomaly_responsible),
        ])
        self.closures_tree.set_row_menu(lambda: [
            ("Открыть файл отчёта", self.open_closure_report),
        ])
        self.batch_tree.set_row_menu(lambda: [
            ("Предпросмотр отчёта", self.preview_batch_owner),
            ("Зафиксировать выбранные…", self.fix_report_batch),
            ("-", None),
            ("Отправить выбранные…", self.send_report_batch),
            ("Сформировать все", self.generate_report_batch),
        ])
        self.owners_tree.set_row_menu(lambda: [
            ("Изменить контакты", self.edit_owner),
            ("Назначить объекты", self.assign_selected_owner),
            ("Открыть отчёты собственника", self.open_owner_reports),
            ("Добавить собственника…", self.add_owner),
        ])

    def _select_tab_by_title(self, title):
        for index in range(self.notebook.index("end")):
            if self.notebook.tab(index, "text") == title:
                self.notebook.select(index)
                return

    def open_booking_payments(self):
        selected = self.bookings_tree.selection()
        if len(selected) != 1:
            messagebox.showinfo("Бронь", "Выберите одну бронь")
            return
        self.owner_var.set("Все собственники")
        self.update_property_values()
        self.property_var.set("Все объекты")
        self.from_var.set("2000-01-01")
        self.to_var.set("2100-12-31")
        self.search_var.set(str(selected[0]))
        self.refresh_all()
        self._select_tab_by_title("Платежи")

    def open_summary_object(self):
        selected = self.summary_tree.selection()
        if not selected:
            return
        name = str(self.summary_tree.item(selected[0], "values")[0])
        self.owner_var.set("Все собственники")
        self.update_property_values()
        self.property_var.set(name)
        self.refresh_all()
        self.owner_report_notebook.select(0)
        self._select_tab_by_title("Отчёты")

    def open_owner_reports(self):
        owner = self.selected_directory_owner()
        if not owner:
            return
        self.owner_var.set(owner["full_name"])
        self.update_property_values()
        self.property_var.set("Все объекты")
        self.refresh_all()
        self.owner_report_notebook.select(0)
        self._select_tab_by_title("Отчёты")

    def _action_panel(self, frame, key, pady=4):
        if not hasattr(self, "_action_panels"):
            self._action_panels = {}
        panel = ttk.Frame(frame)
        panel.pack(fill="x")
        panel.pack_propagate(False)
        content = ttk.Frame(panel)
        expanded = self.db.get_meta(f"action_panel_{key}", "0") == "1"
        self._action_panels[key] = (panel, content, frame, expanded, pady)
        self._apply_action_panel(key)
        return content

    def _apply_action_panel(self, key):
        panel, content, frame, expanded, pady = self._action_panels[key]
        top_pad = pady if isinstance(pady, (int, float)) else 4
        if expanded:
            panel.configure(height=1)
            panel.pack_configure(pady=(top_pad, 0))
            content.pack(fill="x")
            panel.update_idletasks()
            content.update_idletasks()
            panel.configure(height=max(1, content.winfo_reqheight() + 4))
        else:
            content.pack_forget()
            panel.pack_configure(pady=0)
            panel.configure(height=1)

    def _top_level_tab(self, widget):
        current = widget
        while current.master is not self.notebook and current.master is not None:
            current = current.master
        return current

    def _active_action_keys(self):
        selected = self.notebook.select()
        inner_selected = self.control_center_notebook.select()
        owner_inner_selected = self.owner_report_notebook.select()
        return [
            key for key, (panel, content, frame, expanded, pady) in self._action_panels.items()
            if str(self._top_level_tab(frame)) == selected
            and (str(frame) == selected or str(frame) == inner_selected or str(frame) == owner_inner_selected)
        ]

    def _update_global_action_button(self):
        if not hasattr(self, "global_action_button"):
            return
        keys = self._active_action_keys()
        enabled = bool(keys)
        expanded = any(self._action_panels[key][3] for key in keys)
        self.global_action_button.configure(
            text="Действия ▾" if expanded else "Действия ▸",
            state="normal" if enabled else "disabled",
        )

    def toggle_active_action_panel(self):
        keys = self._active_action_keys()
        if not keys:
            return
        new_state = not all(self._action_panels[key][3] for key in keys)
        for key in keys:
            panel, content, frame, expanded, pady = self._action_panels[key]
            self._action_panels[key] = (panel, content, frame, new_state, pady)
            self.db.set_meta(f"action_panel_{key}", "1" if new_state else "0")
            self._apply_action_panel(key)
        self._update_global_action_button()

    def _tab(self, title):
        frame = ttk.Frame(self.notebook, padding=6)
        self.notebook.add(frame, text=title)
        return frame

    def _tree(self, frame, columns, widths, totals=False):
        container = ttk.Frame(frame)
        container.pack(fill="both", expand=True)
        tree = ModernTreeview(container, columns=[x[0] for x in columns], show="headings")
        tree.tag_configure("even", background="#F8FAFC")
        numeric_columns = {
            "count", "nights", "gross", "commission", "net", "expenses", "profit", "amount",
            "paid", "income", "owner_total", "advance_expected", "advance_received",
            "advance_difference", "debt", "overpayment", "deposit", "version",
        }
        for (key, title), width in zip(columns, widths):
            anchor = "e" if key in numeric_columns else "w"
            tree.heading(key, text=title, anchor=anchor, command=lambda column=key: tree.sort_by(column))
            tree.column(key, width=width, anchor=anchor, stretch=True)
        yscroll = ttk.Scrollbar(container, orient="vertical", command=tree.yview)
        xscroll = ttk.Scrollbar(container, orient="horizontal", command=tree.xview)
        tree.configure(yscrollcommand=yscroll.set)
        tree.grid(row=0, column=0, sticky="nsew")
        yscroll.grid(row=0, column=1, sticky="ns")
        container.rowconfigure(0, weight=1)
        container.columnconfigure(0, weight=1)
        if totals:
            footer = ttk.Treeview(
                container, columns=[x[0] for x in columns], show="", selectmode="none", height=1,
            )
            for (key, _), width in zip(columns, widths):
                anchor = "e" if key in numeric_columns else "w"
                footer.column(key, width=width, anchor=anchor, stretch=True)
            footer.tag_configure("totals", background="#E8EEF6", foreground="#172B4D", font=("Segoe UI", 10, "bold"))
            footer.grid(row=1, column=0, sticky="ew")
            tree.attach_footer(footer)

            def update_xscroll(first, last):
                xscroll.set(first, last)
                footer.xview("moveto", first)

            tree.configure(xscrollcommand=update_xscroll)
            xscroll.grid(row=2, column=0, sticky="ew")
        else:
            tree.configure(xscrollcommand=xscroll.set)
            xscroll.grid(row=1, column=0, sticky="ew")
        tree.configure_layout(self.db, f"{frame.winfo_name()}:{len(frame.children)}:{columns[0][0]}")
        return tree

    def _summary_tab(self):
        frame = self._tab("Сводка")
        tasks = self._action_panel(frame, "summary", pady=(0, 4))
        self.task_vars = {}
        for key, label, target in (
            ("unreviewed", "Платежи к проверке", 2), ("reviews", "Сверка", 3),
            ("anomalies", "Контроль", 3), ("bank_unmatched", "Банк", 7),
        ):
            self.task_vars[key] = tk.StringVar(value=label)
            ttk.Button(tasks, textvariable=self.task_vars[key],
                       command=lambda index=target: self.notebook.select(index)).pack(side="left", padx=4)
        self.task_vars["sync_error"] = tk.StringVar(value="Синхронизация")
        ttk.Button(tasks, textvariable=self.task_vars["sync_error"], command=self.start_sync).pack(side="left", padx=4)
        self.task_vars["suggestion"] = tk.StringVar(value="Исправление")
        ttk.Button(tasks, textvariable=self.task_vars["suggestion"], command=self.open_search_suggestion).pack(side="left", padx=4)
        self.summary_totals_var = tk.StringVar()

        self.summary_tree = self._tree(
            frame,
            [("name", "Объект"), ("count", "Броней"), ("nights", "Ночей"),
             ("gross", "С комиссией"), ("commission", "Комиссия"), ("net", "Без комиссии"),
             ("expenses", "Расходы"), ("profit", "Прибыль")],
            [240, 65, 65, 115, 105, 115, 110, 115], totals=True,
        )
        ttk.Button(tasks, text="Выгрузить общую сводку в Excel", command=self.export_summary).pack(side="left", padx=(6, 0))

    def _bookings_tab(self):
        frame = self._tab("Брони")
        buttons = self._action_panel(frame, "bookings")
        ttk.Button(buttons, text="Изменить", command=self.edit_booking).pack(side="left")
        ttk.Button(buttons, text="Удалить / вернуть выбранные", command=self.toggle_bookings_deleted).pack(side="left", padx=6)
        ttk.Button(buttons, text="Прочитано", command=lambda: self.mark_selected_read(self.bookings_tree, "booking")).pack(side="left", padx=6)
        self.bookings_tree = self._tree(
            frame,
            [("id", "№"), ("checkin", "Заезд"), ("checkout", "Выезд"), ("property", "Объект"),
             ("guest", "Гость"), ("source", "Источник"), ("nights", "Ночей"),
             ("gross", "Сумма"), ("commission", "Комиссия"), ("net", "Без комиссии"),
             ("advance_expected", "Аванс ожид."), ("advance_received", "Аванс получен"),
             ("advance_difference", "Разница"), ("advance_status", "Статус аванса"),
             ("financial_status", "Состояние"), ("debt", "Долг"), ("overpayment", "Переплата"),
             ("deposit", "Залог"), ("responsible", "Ответственный")],
            [90, 85, 85, 170, 150, 105, 55, 90, 90, 95, 95, 95, 85, 135, 125, 90, 95, 85, 140],
            totals=True,
        )
        self.bookings_tree.tag_configure("unread", background="#DBEAFE", foreground="#172B4D")
        self.bookings_tree.tag_configure("local_deleted", font=tkfont.Font(self, family="Segoe UI", size=10, overstrike=True))
        self.bookings_tree.configure(selectmode="extended")
        self.bookings_tree.tag_configure("advance_ok", background="#FFFFFF", foreground="#16A34A")
        self.bookings_tree.tag_configure("advance_attention", background="#FFFFFF", foreground="#B45309")
        self.bookings_tree.bind("<<TreeviewSelect>>", lambda event: self.mark_selected_read(self.bookings_tree, "booking"))
        self.bookings_tree.bind("<Double-1>", lambda event: self.edit_booking())

    def _payments_tab(self):
        frame = self._tab("Платежи")
        buttons = self._action_panel(frame, "payments")
        ttk.Button(buttons, text="Изменить", command=self.edit_payment).pack(side="left")
        ttk.Button(buttons, text="Провести / снять отметку", command=self.toggle_payments).pack(side="left", padx=6)
        ttk.Button(buttons, text="Провести все видимые", command=self.review_all_visible).pack(side="left")
        ttk.Button(buttons, text="Удалить / вернуть", command=self.toggle_payments_deleted).pack(side="left", padx=6)
        ttk.Button(buttons, text="Изменить выбранные", command=self.edit_selected_payments).pack(side="left")
        ttk.Button(buttons, text="Прочитано", command=lambda: self.mark_selected_read(self.payments_tree, "payment")).pack(side="left", padx=6)
        ttk.Label(buttons, text="Чистый доход = по сайту − комиссия").pack(side="left", padx=12)
        self.payments_totals_var = tk.StringVar()

        self.payments_tree = self._tree(
            frame,
            [("date", "Дата"), ("booking", "№ брони"), ("property", "Объект"), ("guest", "Гость"),
             ("invoice", "Счёт"), ("amount", "По сайту"), ("commission", "Комиссия"),
             ("net", "Чистый доход"), ("reviewed", "Проведено"), ("edited", "Изменён"),
             ("comment", "Комментарий")],
            [140, 85, 160, 145, 105, 90, 90, 95, 70, 70, 180], totals=True,
        )
        self.payments_tree.tag_configure("local_deleted", font=tkfont.Font(self, family="Segoe UI", size=10, overstrike=True))
        self.payments_tree.tag_configure("unread", background="#DBEAFE", foreground="#172B4D")
        self.payments_tree.tag_configure("new", background="#FFFFFF", foreground="#172B4D")
        self.payments_tree.tag_configure("reviewed", background="#DCFCE7", foreground="#172B4D")
        self.payments_tree.tag_configure("attention", background="#FEF3C7", foreground="#172B4D")
        self.payments_tree.configure(selectmode="extended")
        self.payments_tree.bind("<Double-1>", lambda event: self.edit_payment())
        self.payments_tree.bind("<Motion>", self.show_payment_tooltip, add="+")
        self.payments_tree.bind("<Leave>", lambda event: self.hide_tooltip(), add="+")
        self.payments_tree.bind("<<TreeviewSelect>>", lambda event: self.mark_selected_read(self.payments_tree, "payment"))

    def _reviews_tab(self):
        page = self._tab("Контроль")
        self.control_center_notebook = ttk.Notebook(page)
        self.control_center_notebook.pack(fill="both", expand=True)
        frame = ttk.Frame(self.control_center_notebook, padding=6)
        self.control_center_notebook.add(frame, text="Требует сверки")
        self.reviews_frame = frame
        self.review_tab_index = 0
        buttons = self._action_panel(frame, "reviews")
        ttk.Button(buttons, text="Принять данные сайта", command=lambda: self.resolve_review(True)).pack(side="left")
        ttk.Button(buttons, text="Оставить локальные", command=lambda: self.resolve_review(False)).pack(side="left", padx=5)
        ttk.Button(buttons, text="Открыть корректировку", command=self.edit_review_booking).pack(side="left")
        ttk.Button(buttons, text="История", command=self.show_booking_history).pack(side="left", padx=5)
        self.reviews_tree = self._tree(
            frame,
            [("id", "№ брони"), ("property", "Объект"), ("dates", "Даты"),
             ("payments", "Платежи итого"), ("site", "Сайт: сумма / комиссия"),
             ("local", "Локально: сумма / комиссия"), ("changes", "Причина сверки")],
            [90, 170, 165, 120, 180, 190, 300], totals=True,
        )
        self.reviews_tree.bind("<<TreeviewSelect>>", lambda event: self.load_review_editor())
        editor = ttk.LabelFrame(frame, text="Локальная корректировка выбранной брони", padding=10)
        editor.pack(fill="x", pady=(8, 0))
        self.review_cash_var = tk.StringVar(value="Выберите бронь для просмотра разницы")
        ttk.Label(editor, textvariable=self.review_cash_var).grid(row=0, column=0, columnspan=8, sticky="w", pady=4)
        self.review_total_var = tk.StringVar()
        self.review_commission_var = tk.StringVar()
        self.review_nights_var = tk.StringVar()
        self.review_reason_var = tk.StringVar()
        ttk.Label(editor, text="Стоимость").grid(row=1, column=0, sticky="w")
        ttk.Entry(editor, textvariable=self.review_total_var, width=14).grid(row=2, column=0, padx=(0, 8))
        ttk.Label(editor, text="Комиссия").grid(row=1, column=1, sticky="w")
        ttk.Entry(editor, textvariable=self.review_commission_var, width=14).grid(row=2, column=1, padx=8)
        ttk.Label(editor, text="Фактически суток").grid(row=1, column=2, sticky="w")
        ttk.Entry(editor, textvariable=self.review_nights_var, width=12).grid(row=2, column=2, padx=8)
        ttk.Label(editor, text="Причина").grid(row=1, column=3, sticky="w")
        reason_box = ttk.Combobox(
            editor, textvariable=self.review_reason_var, state="readonly", width=20,
            values=("", "незаезд", "ранний выезд", "частичный возврат", "другое"),
        )
        reason_box.grid(row=2, column=3, padx=8)
        reason_box.bind("<<ComboboxSelected>>", lambda event: self.review_reason_changed())
        ttk.Button(editor, text="Сохранить в локальную базу", style="Accent.TButton",
                   command=self.save_review_edit).grid(row=2, column=4, padx=(16, 0))
        self._control_tab(parent=self.control_center_notebook)

    def _expenses_tab(self):
        frame = self._tab("Расходы")
        buttons = self._action_panel(frame, "expenses")
        ttk.Button(buttons, text="Добавить", command=self.add_expense).pack(side="left")
        ttk.Button(buttons, text="Изменить", command=self.edit_expense).pack(side="left", padx=5)
        ttk.Button(buttons, text="Удалить / вернуть", command=self.toggle_expense_deleted).pack(side="left")
        ttk.Button(buttons, text="Шаблон", command=lambda: ExpenseTemplateDialog(self)).pack(side="left", padx=6)
        ttk.Button(buttons, text="Общий расход", command=self.add_shared_expense).pack(side="left")
        ttk.Button(buttons, text="Импорт из старого Excel", command=self.import_expenses).pack(side="right")
        self.expenses_tree = self._tree(
            frame,
            [("id", "ID"), ("date", "Дата"), ("property", "Объект"), ("category", "Категория"),
             ("amount", "Сумма"), ("comment", "Комментарий"), ("source", "Источник")],
            [55, 90, 180, 180, 100, 300, 180], totals=True,
        )
        self.expenses_tree.tag_configure("local_deleted", font=tkfont.Font(self, family="Segoe UI", size=10, overstrike=True))

    def _owner_tab(self):
        frame = self._tab("Отчёты")
        self.owner_report_notebook = ttk.Notebook(frame)
        self.owner_report_notebook.pack(fill="both", expand=True)
        report_frame = ttk.Frame(self.owner_report_notebook, padding=6)
        batch_frame = ttk.Frame(self.owner_report_notebook, padding=6)
        self.owner_report_notebook.add(report_frame, text="Отчёт собственнику")
        self.owner_report_notebook.add(batch_frame, text="Пакет отчётов")

        self.owner_info_var = tk.StringVar(value="Выберите объект и период")
        ttk.Label(report_frame, textvariable=self.owner_info_var, font=("Segoe UI", 11, "bold"), wraplength=900).pack(anchor="w", pady=(2, 6))
        self.owner_detail_var = tk.StringVar()
        ttk.Label(report_frame, textvariable=self.owner_detail_var, justify="left", wraplength=900).pack(anchor="w", pady=(0, 4))
        buttons = self._action_panel(report_frame, "owner_report", pady=4)
        ttk.Button(buttons, text="Сформировать Excel", command=self.export_owner).pack(side="left")
        ttk.Button(buttons, text="Предпросмотр", command=self.preview_owner).pack(side="left", padx=6)
        ttk.Button(buttons, text="Зафиксировать версию", command=self.close_owner_period).pack(side="left")
        ttk.Button(buttons, text="Отправить", command=self.send_owner_report).pack(side="left", padx=6)
        ttk.Button(buttons, text="Настроить отправку", command=lambda: SendingSettingsDialog(self)).pack(side="left")
        ttk.Button(buttons, text="Проценты и реквизиты", command=self.edit_property).pack(side="left", padx=6)
        ttk.Button(buttons, text="Назначить объекты собственнику", command=self.assign_owner).pack(side="left")
        ttk.Button(buttons, text="Добавить корректировку", command=self.add_adjustment).pack(side="left", padx=6)

        self.adjustments_tree = self._tree(
            report_frame,
            [("id", "ID"), ("property", "Объект"), ("amount", "Сумма"), ("comment", "Комментарий")],
            [60, 230, 120, 520], totals=True,
        )
        ttk.Button(buttons, text="Удалить выбранную корректировку", command=self.delete_adjustment).pack(side="left", padx=6)
        self._report_batch_tab(batch_frame)

    def _bank_tab(self):
        frame = self._tab("Банк")
        buttons = self._action_panel(frame, "bank")
        ttk.Button(buttons, text="Импорт CSV / Excel", style="Accent.TButton",
                   command=self.import_bank).pack(side="left")
        ttk.Button(buttons, text="Повторить сопоставление", command=self.rematch_bank).pack(side="left", padx=6)
        self.bank_tree = self._tree(
            frame,
            [("id", "ID"), ("date", "Дата"), ("amount", "Сумма"), ("counterparty", "Контрагент"),
             ("purpose", "Назначение"), ("booking", "Бронь"), ("status", "Статус"), ("details", "Сопоставление")],
            [50, 90, 100, 170, 300, 90, 110, 300], totals=True,
        )

    def _control_tab(self, parent=None):
        if parent:
            frame = ttk.Frame(parent, padding=6)
            parent.add(frame, text="Проверки")
        else:
            frame = self._tab("Контроль")
        self.anomalies_frame = frame
        buttons = self._action_panel(frame, "control")
        ttk.Button(buttons, text="Обновить", command=self.refresh_all).pack(side="left")
        ttk.Button(buttons, text="Перейти к броне", style="Accent.TButton",
                   command=lambda: self.open_anomaly_target(1)).pack(side="left", padx=6)
        ttk.Button(buttons, text="Показать платежи", command=lambda: self.open_anomaly_target(2)).pack(side="left")
        ttk.Button(buttons, text="Открыть корректировку", command=self.edit_anomaly).pack(side="left", padx=6)
        ttk.Button(buttons, text="Провести связанные", command=self.conduct_anomaly_payments).pack(side="left")
        ttk.Button(buttons, text="Отложить на 7 дней", command=self.snooze_anomaly).pack(side="left", padx=6)
        ttk.Button(buttons, text="Ответственный", command=self.assign_anomaly_responsible).pack(side="left")
        ttk.Label(buttons, text="Двойной щелчок — переход к броне").pack(side="left", padx=12)
        self.control_detail_var = tk.StringVar(value="Выберите проблему для диагностики")
        ttk.Label(frame, textvariable=self.control_detail_var, wraplength=1200,
                  foreground="#475569").pack(anchor="w", pady=5)
        self.control_tree = self._tree(
            frame, [("type", "Правило"), ("booking", "ID брони"), ("message", "Описание")],
            [200, 110, 700],
        )
        self.control_tree.bind("<<TreeviewSelect>>", lambda event: self.show_anomaly_details())
        self.control_tree.bind("<Double-1>", lambda event: self.open_anomaly_target(1))

    def _report_history_tab(self):
        frame = self._tab("История отчётов")
        ttk.Label(frame, text="Зафиксированные версии", font=("Segoe UI Semibold", 11)).pack(anchor="w")
        self.closures_tree = self._tree(
            frame,
            [("id", "ID"), ("period", "Период"), ("scope", "Отчёт"), ("version", "Версия"),
             ("created", "Зафиксирован"), ("changed", "Изменился"), ("path", "Файл")],
            [45, 180, 220, 60, 160, 85, 400],
        )
        self.closures_tree.configure(height=8)
        self.closures_tree.bind("<Double-1>", lambda event: self.open_closure_report())
        ttk.Label(frame, text="Журнал отправок", font=("Segoe UI Semibold", 11)).pack(anchor="w", pady=(10, 0))
        self.deliveries_tree = self._tree(
            frame,
            [("id", "ID"), ("owner", "Собственник"), ("channel", "Канал"), ("recipient", "Получатель"),
             ("status", "Статус"), ("created", "Создано"), ("error", "Ошибка")],
            [45, 180, 80, 220, 90, 160, 350],
        )
        self.deliveries_tree.configure(height=7)

    def _report_batch_tab(self, parent=None):
        frame = parent or self._tab("Пакет отчётов")
        if parent:
            ttk.Label(frame, text="Все собственники — пакетная обработка",
                      font=("Segoe UI Semibold", 11)).pack(anchor="w", pady=(12, 0))
        buttons = self._action_panel(frame, "batch", pady=4)
        ttk.Button(buttons, text="Сформировать все", style="Accent.TButton",
                   command=self.generate_report_batch).pack(side="left")
        ttk.Button(buttons, text="Зафиксировать выбранные", command=self.fix_report_batch).pack(side="left", padx=6)
        ttk.Button(buttons, text="Отправить выбранные", command=self.send_report_batch).pack(side="left")
        ttk.Button(buttons, text="Предпросмотр", command=self.preview_batch_owner).pack(side="left", padx=6)
        self.batch_tree = self._tree(
            frame,
            [("owner", "Собственник"), ("objects", "Объектов"), ("income", "Доход"),
             ("owner_total", "Собственнику"), ("contact", "Контакт"), ("status", "Статус"),
             ("issues", "Проблем"), ("closure", "Версия"), ("delivery", "Отправка")],
            [200, 70, 110, 115, 220, 135, 75, 70, 100], totals=True,
        )
        self.batch_tree.configure(selectmode="extended", height=8)
        self.batch_tree.bind("<Double-1>", lambda event: self.preview_batch_owner())

    def _owners_tab(self):
        frame = self._tab("Собственники")
        buttons = self._action_panel(frame, "owners")
        ttk.Button(buttons, text="Добавить собственника", style="Accent.TButton",
                   command=self.add_owner).pack(side="left")
        ttk.Button(buttons, text="Изменить контакты", command=self.edit_owner).pack(side="left", padx=6)
        ttk.Button(buttons, text="Назначить объекты", command=self.assign_selected_owner).pack(side="left")
        ttk.Label(buttons, text="Контакты используются локально для последующей отправки отчётов").pack(
            side="left", padx=16
        )
        self.owners_tree = self._tree(
            frame,
            [("id", "ID"), ("name", "ФИО"), ("phone", "Телефон"), ("email", "Почта"),
             ("telegram", "Telegram"), ("count", "Объектов"), ("objects", "Объекты")],
            [50, 190, 140, 200, 140, 75, 400],
        )
        self.owners_tree.bind("<Double-1>", lambda event: self.edit_owner())

    def _refresh_bank(self):
        self.bank_tree.delete(*self.bank_tree.get_children())
        visible_amounts = []
        labels = {"matched": "Сопоставлено", "unmatched": "Не найдено", "ambiguous": "Неоднозначно"}
        for item in list_bank_transactions(self.db):
            if not self._matches(item):
                continue
            visible_amounts.append(item["amount"])
            self.bank_tree.insert("", "end", iid=str(item["id"]), values=(
                item["id"], item["transaction_date"], fmt_money(item["amount"]), item["counterparty"],
                item["purpose"], item["booking_id"] or "—", labels.get(item["match_status"], item["match_status"]),
                item["match_details"],
            ))
        self.bank_tree.set_totals(
            {"amount": fmt_money(sum(visible_amounts))}, label=f"Итого ({len(visible_amounts)})"
        )

    def _refresh_control(self, start, end):
        self.control_tree.delete(*self.control_tree.get_children())
        for item in self.current_anomalies:
            if not self._matches(item):
                continue
            self.control_tree.insert("", "end", values=(
                item["type"], item["booking_id"] or "—", item["message"],
            ))

    def selected_anomaly_booking(self):
        selected = self.control_tree.selection()
        if not selected:
            return None
        value = str(self.control_tree.item(selected[0], "values")[1]).lstrip("│ ").strip()
        return int(value) if value.isdigit() else None

    def remember_navigation(self):
        self.navigation_history.append({
            "search": self.search_var.get(), "start": self.from_var.get(), "end": self.to_var.get(),
            "owner": self.owner_var.get(), "property": self.property_var.get(),
            "tab": self.notebook.index(self.notebook.select()),
        })

    def go_back(self):
        if not self.navigation_history:
            self.status_var.set("История переходов пуста")
            return
        state = self.navigation_history.pop()
        self.search_var.set(state["search"])
        self.from_var.set(state["start"])
        self.to_var.set(state["end"])
        self.owner_var.set(state["owner"])
        self.update_property_values()
        self.property_var.set(state["property"])
        self.refresh_all()
        self.notebook.select(state["tab"])

    def open_anomaly_target(self, tab_index):
        booking_id = self.selected_anomaly_booking()
        if not booking_id:
            messagebox.showinfo("Контроль", "Выберите проблему с ID брони")
            return
        booking = self.db.get_booking(booking_id)
        if not booking:
            messagebox.showinfo("Контроль", "Бронь не найдена. Синхронизируйте данные")
            return
        self.remember_navigation()
        self.search_var.set(str(booking_id))
        self.owner_var.set("Все собственники")
        self.update_property_values()
        self.property_var.set("Все объекты")
        checkin = date.fromisoformat(booking["checkin"])
        checkout = date.fromisoformat(booking["checkout"])
        period_end = checkout - timedelta(days=1) if checkout > checkin else checkout
        payment_dates = [
            date.fromisoformat(item["paid_at"][:10])
            for item in self.db.list_payments() if item["booking_id"] == booking_id
        ]
        if payment_dates:
            checkin = min(checkin, min(payment_dates))
            period_end = max(period_end, max(payment_dates))
        self.from_var.set(checkin.isoformat())
        self.to_var.set(period_end.isoformat())
        self.refresh_all()
        self.notebook.select(tab_index)

    def show_anomaly_details(self):
        booking_id = self.selected_anomaly_booking()
        if not booking_id:
            self.control_detail_var.set("Выберите проблему с ID брони")
            return
        state = financial_state(self.db, booking_id)
        self.control_detail_var.set(
            f"Бронь {booking_id} · {state['status']} · стоимость {fmt_money(state['gross'])} ₽ · "
            f"поступления {fmt_money(state['positive'])} ₽ · возвраты {fmt_money(state['refunds'])} ₽ · "
            f"долг {fmt_money(state['debt'])} ₽ · переплата {fmt_money(state['overpayment'])} ₽ · "
            f"залог {fmt_money(state['deposit'])} ₽ · аванс: {state['advance']['status']}"
        )

    def edit_anomaly(self):
        booking_id = self.selected_anomaly_booking()
        if not booking_id:
            messagebox.showinfo("Контроль", "Выберите проблему с ID брони")
            return
        payment = next((x for x in self.db.list_payments() if x["booking_id"] == booking_id), None)
        if not payment:
            messagebox.showinfo("Корректировка", "У брони нет платежа для открытия редактора")
            return
        PaymentDialog(self, self.db, payment)
        self.refresh_all()

    def conduct_anomaly_payments(self):
        booking_id = self.selected_anomaly_booking()
        if not booking_id:
            return
        for payment in self.db.list_payments():
            if payment["booking_id"] == booking_id:
                self.db.set_payment_reviewed(payment["fingerprint"], True)
        self.refresh_all()

    def snooze_anomaly(self):
        booking_id = self.selected_anomaly_booking()
        if not booking_id:
            return
        selected = self.control_tree.selection()
        anomaly_type = self.control_tree.item(selected[0], "values")[0]
        until = (datetime.now().astimezone() + timedelta(days=7)).isoformat(timespec="seconds")
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        with self.db.connect() as conn:
            conn.execute(
                """INSERT INTO anomaly_snoozes(anomaly_type, booking_id, until, created_at)
                   VALUES (?, ?, ?, ?) ON CONFLICT(anomaly_type, booking_id)
                   DO UPDATE SET until = excluded.until, created_at = excluded.created_at""",
                (anomaly_type, booking_id, until, now),
            )
        self.refresh_all()

    def assign_anomaly_responsible(self):
        booking_id = self.selected_anomaly_booking()
        if not booking_id:
            return
        name = simpledialog.askstring("Ответственный", "ФИО или имя ответственного:", parent=self)
        if name and name.strip():
            self.db.assign_responsible([booking_id], name)
            self.refresh_all()

    def open_search_suggestion(self):
        booking_id = getattr(self, "suggested_booking_id", None)
        if not booking_id:
            messagebox.showinfo("Исправление", "Введите в поиск ID, гостя или сумму проблемной брони")
            return
        payment = next((x for x in self.db.list_payments() if x["booking_id"] == booking_id), None)
        if payment:
            PaymentDialog(self, self.db, payment)
            self.refresh_all()

    def _refresh_report_history(self):
        self.closures_tree.delete(*self.closures_tree.get_children())
        for item in list_closures(self.db):
            self.closures_tree.insert("", "end", iid=str(item["id"]), values=(
                item["id"], f"{item['period_start']} — {item['period_end']}",
                item["owner_name"] or item["property_name"], item["version"], item["created_at"],
                "Да" if item["changed_after_close"] else "Нет", item["report_path"],
            ))
        self.deliveries_tree.delete(*self.deliveries_tree.get_children())
        for item in list_deliveries(self.db):
            self.deliveries_tree.insert("", "end", iid=str(item["id"]), values=(
                item["id"], item["owner_name"], item["channel"], item["recipient"],
                item["status"], item["created_at"], item["error"],
            ))

    def _refresh_report_batch(self, start, end):
        self.batch_tree.delete(*self.batch_tree.get_children())
        self.batch_rows = owner_batch_rows(self.db, start, end)
        latest_deliveries = {}
        for delivery in list_deliveries(self.db):
            if delivery["owner_id"] not in latest_deliveries:
                latest_deliveries[delivery["owner_id"]] = delivery["status"]
        for row in self.batch_rows:
            owner = row["owner"]
            data = row["data"]
            self.batch_tree.insert("", "end", iid=str(owner["id"]), values=(
                owner["full_name"], len(row["properties"]), fmt_money(data["income"]),
                fmt_money(data["owner_total"]), row["contact"] or "—", row["status"], len(row["issues"]),
                row["closure"]["version"] if row["closure"] else "—",
                latest_deliveries.get(owner["id"], "—"),
            ))
        self.batch_tree.set_totals({
            "income": fmt_money(sum(row["data"]["income"] for row in self.batch_rows)),
            "owner_total": fmt_money(sum(row["data"]["owner_total"] for row in self.batch_rows)),
        }, label=f"Итого ({len(self.batch_rows)})")

    def selected_batch_rows(self):
        selected = self.batch_tree.selection()
        return [row for row in self.batch_rows if str(row["owner"]["id"]) in selected]

    def generate_report_batch(self):
        try:
            start, end = self.validate_period()
            paths = generate_owner_reports(self.db, self.batch_rows, ROOT)
            self.status_var.set(f"Сформировано отчётов: {len(paths)}")
            messagebox.showinfo("Пакет отчётов", f"Сформировано: {len(paths)}\nПапка: {ROOT / 'отчеты' / 'Пакеты' / f'{start}_{end}'}")
        except Exception as exc:
            messagebox.showerror("Пакет отчётов", str(exc))

    def fix_report_batch(self):
        rows = self.selected_batch_rows()
        if not rows:
            messagebox.showinfo("Пакет отчётов", "Выберите собственников")
            return
        try:
            result = fix_owner_reports(self.db, rows, ROOT)
            self.refresh_all()
            messagebox.showinfo("Пакет отчётов", f"Зафиксировано отчётов: {len(result)}")
        except Exception as exc:
            messagebox.showerror("Пакет отчётов", str(exc))

    def send_report_batch(self):
        rows = self.selected_batch_rows()
        if not rows:
            messagebox.showinfo("Пакет отчётов", "Выберите собственников")
            return
        names = ", ".join(row["owner"]["full_name"] for row in rows)
        if not messagebox.askyesno("Пакетная отправка", f"Отправить выбранные зафиксированные отчёты?\n{names}"):
            return
        try:
            results = send_owner_reports(self.db, rows)
            self.refresh_all()
            messagebox.showinfo("Пакетная отправка", "\n".join(
                f"{row['owner']['full_name']}: {results[row['owner']['id']]}" for row in rows
            ))
        except Exception as exc:
            messagebox.showerror("Пакетная отправка", str(exc))

    def preview_batch_owner(self):
        rows = self.selected_batch_rows()
        if len(rows) != 1:
            messagebox.showinfo("Предпросмотр", "Выберите одного собственника")
            return
        self.owner_var.set(rows[0]["owner"]["full_name"])
        self.update_property_values()
        self.property_var.set("Все объекты")
        self.preview_owner()

    def _refresh_owners(self):
        self.owners_tree.delete(*self.owners_tree.get_children())
        for item in self.db.list_owner_directory():
            if not self._matches(item):
                continue
            self.owners_tree.insert("", "end", iid=str(item["id"]), values=(
                item["id"], item["full_name"], item["phone"], item["email"], item["telegram"],
                item["properties_count"], item["property_names"] or "",
            ))

    def selected_directory_owner(self):
        selected = self.owners_tree.selection()
        if not selected:
            return None
        return self.db.get_owner(int(selected[0]))

    def add_owner(self):
        OwnerDialog(self, self.db)

    def edit_owner(self):
        owner = self.selected_directory_owner()
        if not owner:
            messagebox.showinfo("Собственники", "Выберите собственника")
            return
        OwnerDialog(self, self.db, owner)

    def assign_selected_owner(self):
        owner = self.selected_directory_owner()
        if not owner:
            messagebox.showinfo("Собственники", "Выберите собственника")
            return
        self.owner_var.set(owner["full_name"])
        self.update_property_values()
        OwnerAssignmentDialog(self, self.db)

    def validate_period(self):
        parsed = []
        for value in (self.from_var.get().strip(), self.to_var.get().strip()):
            for pattern in ("%Y-%m-%d", "%d.%m.%Y"):
                try:
                    parsed.append(datetime.strptime(value, pattern).date())
                    break
                except ValueError:
                    continue
            else:
                raise ValueError("Дата должна быть в формате ГГГГ-ММ-ДД или ДД.ММ.ГГГГ")
        start, end = parsed
        if start > end:
            raise ValueError("Дата начала должна быть не позже даты окончания")
        self.from_var.set(start.isoformat())
        self.to_var.set(end.isoformat())
        return start.isoformat(), end.isoformat()

    def set_current_month(self):
        start, end = period_bounds(current_month())
        self.from_var.set(start.isoformat())
        self.to_var.set(end.isoformat())
        self.refresh_all()

    def selected_property_id(self):
        name = self.property_var.get()
        for prop in self.properties:
            if prop["name"] == name:
                return prop["id"]
        return None

    def selected_property(self, required=True):
        property_id = self.selected_property_id()
        prop = self.db.get_property(property_id) if property_id else None
        if required and not prop:
            raise ValueError("Выберите конкретный объект в верхнем поле")
        return prop

    def _schedule_dynamic_search(self):
        if self._search_debounce_job is not None:
            self.after_cancel(self._search_debounce_job)
        delay = 60 if not self.search_var.get().strip() else 350
        self._search_debounce_job = self.after(delay, self._apply_dynamic_search)

    def _apply_dynamic_search(self):
        self._search_debounce_job = None
        current = self.search_var.get()
        if current == self._last_applied_search:
            return
        self.refresh_all()

    def _matches(self, item):
        query = self.search_var.get().strip().casefold()
        return not query or query in json.dumps(item, ensure_ascii=False, default=str).casefold()

    def refresh_saved_filters(self):
        self.saved_menu.delete(0, "end")
        self.saved_menu.add_command(label="Сохранить текущий фильтр…", command=self.save_current_filter)
        self.saved_menu.add_separator()
        with self.db.connect() as conn:
            rows = conn.execute("SELECT * FROM saved_filters ORDER BY name").fetchall()
        for row in rows:
            self.saved_menu.add_command(label=row["name"], command=lambda key=row["id"]: self.apply_saved_filter(key))

    def save_current_filter(self):
        try:
            start, end = self.validate_period()
            name = simpledialog.askstring("Мой фильтр", "Название:", parent=self)
            if not name or not name.strip():
                return
            now = datetime.now().astimezone().isoformat(timespec="seconds")
            with self.db.connect() as conn:
                conn.execute(
                    """INSERT OR REPLACE INTO saved_filters(name, period_start, period_end, owner_name,
                       property_id, created_at) VALUES (?, ?, ?, ?, ?, ?)""",
                    (name.strip(), start, end, self.selected_owner() or "", self.selected_property_id(), now),
                )
            self.refresh_saved_filters()
        except Exception as exc:
            messagebox.showerror("Фильтр", str(exc))

    def apply_saved_filter(self, filter_id):
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM saved_filters WHERE id = ?", (filter_id,)).fetchone()
        if not row:
            return
        self.from_var.set(row["period_start"])
        self.to_var.set(row["period_end"])
        self.owner_var.set(row["owner_name"] or "Все собственники")
        self.update_property_values()
        if row["property_id"]:
            prop = self.db.get_property(row["property_id"])
            self.property_var.set(prop["name"] if prop else "Все объекты")
        self.refresh_all()

    def reload_properties(self):
        current_owner = self.owner_var.get()
        owners = ["Все собственники"] + self.db.list_owners()
        self.owner_box["values"] = owners
        self.owner_var.set(current_owner if current_owner in owners else "Все собственники")
        self.properties = self.db.list_properties(active_only=True)
        self.update_property_values()
        self.refresh_saved_filters()

    def update_property_values(self):
        owner = self.owner_var.get()
        owner_name = None if owner == "Все собственники" else owner
        current = self.property_var.get()
        available = self.db.list_properties(active_only=True, owner_name=owner_name)
        names = ["Все объекты"] + [x["name"] for x in available]
        self.property_box["values"] = names
        self.property_var.set(current if current in names else "Все объекты")

    def owner_selected(self):
        self.property_var.set("Все объекты")
        self.update_property_values()
        self.refresh_all()

    def selected_owner(self):
        value = self.owner_var.get()
        return None if value == "Все собственники" else value

    def refresh_all(self):
        try:
            start, end = self.validate_period()
        except ValueError as exc:
            messagebox.showerror("Период", str(exc))
            return
        self._last_applied_search = self.search_var.get()
        property_id = self.selected_property_id()
        owner_name = self.selected_owner()
        self.current_anomalies = collect_anomalies(self.db, start, end)
        self._refresh_tasks(start, end)
        self._refresh_summary(start, end, property_id, owner_name)
        self._refresh_bookings(start, end, property_id, owner_name)
        self._refresh_payments(start, end, property_id, owner_name)
        self._refresh_reviews(start, end)
        self._refresh_expenses(start, end, property_id, owner_name)
        self._refresh_owner(start, end, property_id, owner_name)
        self._refresh_owners()
        self._refresh_bank()
        self._refresh_control(start, end)
        self._refresh_report_history()
        self._refresh_report_batch(start, end)

    def _refresh_tasks(self, start, end):
        counts = task_counts(self.db, start, end, self.current_anomalies)
        self.task_vars["unreviewed"].set(f"Платежи к проверке: {counts['unreviewed']}")
        self.task_vars["reviews"].set(f"Сверка: {counts['reviews']}")
        self.task_vars["anomalies"].set(f"Контроль: {counts['anomalies']}")
        self.task_vars["bank_unmatched"].set(f"Банк: {counts['bank_unmatched']}")
        self.task_vars["sync_error"].set(
            "Повторить синхронизацию — ошибка" if counts["sync_error"] else "Синхронизация: успешно"
        )
        query = self.search_var.get().strip().casefold()
        self.suggested_booking_id = None
        if query:
            for booking in self.db.list_booking_reviews(start=start, end=end):
                if query in json.dumps(booking, ensure_ascii=False, default=str).casefold():
                    self.suggested_booking_id = booking["id"]
                    break
        self.task_vars["suggestion"].set(
            f"Исправить {self.suggested_booking_id}" if self.suggested_booking_id else "Исправление"
        )

    def _refresh_summary(self, start, end, property_id, owner_name):
        self.summary_tree.delete(*self.summary_tree.get_children())
        rows = [item for item in self.db.summary(
            start=start, end=end, property_id=property_id, owner_name=owner_name
        ) if self._matches(item)]
        totals = {"gross": 0, "commission": 0, "net": 0, "expenses": 0, "profit": 0}
        for item in rows:
            for key in totals:
                totals[key] += item[key]
            self.summary_tree.insert("", "end", values=(
                item["name"], item["bookings_count"], item["nights"], fmt_money(item["gross"]),
                fmt_money(item["commission"]), fmt_money(item["net"]), fmt_money(item["expenses"]),
                fmt_money(item["profit"]),
            ))
        self.summary_totals_var.set(
            f"Итого: доход без комиссии {fmt_money(totals['net'])} ₽; "
            f"расходы {fmt_money(totals['expenses'])} ₽; прибыль {fmt_money(totals['profit'])} ₽"
        )
        self.summary_tree.set_totals({
            "count": sum(item["bookings_count"] for item in rows),
            "nights": sum(item["nights"] for item in rows),
            "gross": fmt_money(totals["gross"]), "commission": fmt_money(totals["commission"]),
            "net": fmt_money(totals["net"]), "expenses": fmt_money(totals["expenses"]),
            "profit": fmt_money(totals["profit"]),
        }, label=f"Итого ({len(rows)})")

    def _refresh_bookings(self, start, end, property_id, owner_name):
        self.bookings_tree.delete(*self.bookings_tree.get_children())
        payment_groups = self.db.payments_by_booking()
        totals_rows = []
        for item in self.db.list_bookings(property_id=property_id, start=start, end=end, owner_name=owner_name,
                                          include_local_deleted=True):
            if not self._matches(item):
                continue
            payments = payment_groups.get(item["id"], [])
            advance = self.db.advance_info(item["id"], payments, item)
            state = financial_state(self.db, item["id"], payments, advance, item)
            totals_rows.append((item, advance, state))
            if advance["expected"]:
                advance_values = (
                    fmt_money(advance["expected"]), fmt_money(advance["received"]),
                    fmt_money(advance["difference"]), advance["status"],
                )
                tag = "advance_ok" if advance["status"] == "Оплачен" else "advance_attention"
            else:
                advance_values = ("—", "—", "—", "Не задан")
                tag = None
            if item["local_deleted"]:
                tag = "local_deleted"
            elif item["is_unread"]:
                tag = "unread"
            self.bookings_tree.insert(
                "", "end", iid=str(item["id"]), tags=(tag,) if tag else (), values=(
                    item["id"], item["checkin"], item["checkout"], item["property_name"], item["guest_name"],
                    item["source"], item["effective_nights"], fmt_money(item["gross_amount"]),
                    fmt_money(item["platform_commission"]), fmt_money(item["net_amount"]),
                    *advance_values, state["status"], fmt_money(state["debt"]),
                    fmt_money(state["overpayment"]), fmt_money(state["deposit"]), item["responsible"],
                ),
            )
        active = [entry for entry in totals_rows if not entry[0]["local_deleted"]]
        advance_items = [entry for entry in active if entry[1]["expected"]]
        self.bookings_tree.set_totals({
            "nights": sum(entry[0]["effective_nights"] for entry in active),
            "gross": fmt_money(sum(entry[0]["gross_amount"] for entry in active)),
            "commission": fmt_money(sum(entry[0]["platform_commission"] for entry in active)),
            "net": fmt_money(sum(entry[0]["net_amount"] for entry in active)),
            "advance_expected": fmt_money(sum(entry[1]["expected"] for entry in advance_items)),
            "advance_received": fmt_money(sum(entry[1]["received"] for entry in advance_items)),
            "advance_difference": fmt_money(sum(entry[1]["difference"] for entry in advance_items)),
            "debt": fmt_money(sum(entry[2]["debt"] for entry in active)),
            "overpayment": fmt_money(sum(entry[2]["overpayment"] for entry in active)),
            "deposit": fmt_money(sum(entry[0]["deposit_amount"] for entry in active)),
        }, label=f"Итого ({len(active)})")

    def _refresh_payments(self, start, end, property_id, owner_name):
        self.payments_tree.delete(*self.payments_tree.get_children())
        rows = [item for item in self.db.list_payments(
            property_id=property_id, start=start, end=end, owner_name=owner_name,
            include_local_deleted=True
        ) if self._matches(item)]
        for item in rows:
            self.payments_tree.insert(
                "", "end", iid=item["fingerprint"],
                tags=("local_deleted" if item["local_deleted"] else "attention" if item["needs_attention"] else "unread" if item["is_unread"] else "reviewed" if item["reviewed"] else "new",), values=(
                    item["paid_at"].replace("T", " ")[:16], item["booking_id"], item["property_name"],
                    item["guest_name"], item["invoice_name"], fmt_money(item["amount"]),
                    fmt_money(item["commission_amount"]), fmt_money(item["net_amount"]),
                    "Да" if item["reviewed"] else "Нет", "Да" if item["edited"] else "Нет", item["comment"],
                ),
            )
        active_rows = [item for item in rows if not item["local_deleted"]]
        self.payments_totals_var.set(
            f"По сайту: {fmt_money(sum(x['amount'] for x in active_rows))} ₽  ·  "
            f"Комиссия: {fmt_money(sum(x['commission_amount'] for x in active_rows))} ₽  ·  "
            f"Чистый доход: {fmt_money(sum(x['net_amount'] for x in active_rows))} ₽"
        )
        self.payments_tree.set_totals({
            "amount": fmt_money(sum(x["amount"] for x in active_rows)),
            "commission": fmt_money(sum(x["commission_amount"] for x in active_rows)),
            "net": fmt_money(sum(x["net_amount"] for x in active_rows)),
        }, label=f"Итого ({len(active_rows)})")

    def load_review_editor(self):
        selected = self.reviews_tree.selection()
        if not selected:
            return
        booking_id = int(selected[0])
        booking = self.db.get_booking(booking_id)
        paid_total = money(sum(
            item["amount"] for item in self.db.list_payments() if item["booking_id"] == booking_id
        ))
        difference = money(paid_total - booking["gross_amount"])
        self.review_cash_var.set(
            f"Платежи: {fmt_money(paid_total)} ₽; локальная стоимость: {fmt_money(booking['gross_amount'])} ₽; "
            f"разница: {fmt_money(difference)} ₽"
        )
        self.review_total_var.set(f"{booking['gross_amount'] - booking['additional_amount']:.2f}")
        self.review_commission_var.set(f"{booking['platform_commission']:.2f}")
        self.review_nights_var.set(str(booking["actual_nights"] if booking["actual_nights"] is not None else booking["nights"]))
        self.review_reason_var.set(booking["correction_reason"] or "")

    def review_reason_changed(self):
        if self.review_reason_var.get() == "незаезд":
            self.review_nights_var.set("0")

    def save_review_edit(self):
        booking_id = self._selected_review_booking()
        if not booking_id:
            return
        try:
            total = float(self.review_total_var.get().replace(" ", "").replace(",", "."))
            commission = float(self.review_commission_var.get().replace(" ", "").replace(",", "."))
            reason = self.review_reason_var.get()
            actual_nights = int(self.review_nights_var.get()) if reason else None
            self.db.update_booking_financials(booking_id, total, commission, reason, actual_nights)
            self.refresh_all()
            self.status_var.set(f"Бронь {booking_id}: корректировка сохранена в локальную базу")
        except Exception as exc:
            messagebox.showerror("Локальная корректировка", str(exc))

    def _refresh_reviews(self, start, end):
        self.reviews_tree.delete(*self.reviews_tree.get_children())
        rows = self.db.list_booking_reviews(start=start, end=end)
        visible_rows = []
        labels = {
            "checkin": "заезд", "checkout": "выезд", "nights": "сутки",
            "gross_amount": "стоимость", "additional_amount": "допуслуги",
            "platform_commission": "комиссия",
        }
        for item in rows:
            if not self._matches(item):
                continue
            visible_rows.append(item)
            try:
                details = json.loads(item["change_details"] or "{}")
            except ValueError:
                details = {}
            changes = []
            for key, values in details.items():
                if key == "payment_reconciliation":
                    changes.append(values.get("message", "Требуется сверка возврата"))
                else:
                    changes.append(
                        f"{labels.get(key, key)}: {values.get('before')} → {values.get('after')}"
                    )
            paid_total = money(sum(
                payment["amount"] for payment in self.db.list_payments()
                if payment["booking_id"] == item["id"]
            ))
            self.reviews_tree.insert("", "end", iid=str(item["id"]), values=(
                item["id"], item["property_name"], f"{item['checkin']} — {item['checkout']}",
                fmt_money(paid_total),
                f"{fmt_money(item['site_gross_amount'])} / {fmt_money(item['site_platform_commission'])}",
                f"{fmt_money(item['gross_amount'])} / {fmt_money(item['platform_commission'])}",
                "; ".join(changes),
            ))
        self.control_center_notebook.tab(self.review_tab_index, text=f"Требует сверки ({len(rows)})")
        self.reviews_tree.set_totals({
            "payments": fmt_money(sum(
                payment["amount"] for item in visible_rows for payment in self.db.list_payments()
                if payment["booking_id"] == item["id"]
            )),
            "site": f"{fmt_money(sum(x['site_gross_amount'] for x in visible_rows))} / {fmt_money(sum(x['site_platform_commission'] for x in visible_rows))}",
            "local": f"{fmt_money(sum(x['gross_amount'] for x in visible_rows))} / {fmt_money(sum(x['platform_commission'] for x in visible_rows))}",
        }, label=f"Итого ({len(visible_rows)})")

    def _selected_review_booking(self):
        selected = self.reviews_tree.selection()
        if not selected:
            messagebox.showinfo("Сверка", "Выберите бронь")
            return None
        return int(selected[0])

    def resolve_review(self, accept_site):
        booking_id = self._selected_review_booking()
        if not booking_id:
            return
        text = "Заменить локальные суммы текущими данными сайта?" if accept_site else "Оставить локальную версию и завершить сверку?"
        if messagebox.askyesno("Сверка", text):
            self.db.resolve_booking_review(booking_id, accept_site)
            self.refresh_all()

    def edit_review_booking(self):
        booking_id = self._selected_review_booking()
        if not booking_id:
            return
        payment = next((x for x in self.db.list_payments() if x["booking_id"] == booking_id), None)
        if not payment:
            messagebox.showinfo("Корректировка", "У этой брони нет платежа. Откройте её через список броней после синхронизации")
            return
        PaymentDialog(self, self.db, payment)
        self.refresh_all()

    def show_booking_history(self):
        booking_id = self._selected_review_booking()
        if not booking_id:
            return
        rows = self.db.booking_history(booking_id)
        window = tk.Toplevel(self)
        window.title(f"История брони {booking_id}")
        window.geometry("850x500")
        text = tk.Text(window, wrap="word", font=("Consolas", 10))
        scrollbar = ttk.Scrollbar(window, orient="vertical", command=text.yview)
        text.configure(yscrollcommand=scrollbar.set)
        text.pack(side="left", fill="both", expand=True, padx=(8, 0), pady=8)
        scrollbar.pack(side="right", fill="y", padx=(0, 8), pady=8)
        for row in rows:
            text.insert("end", f"{row['changed_at']} — {row['event_type']}\n")
            try:
                details = json.dumps(json.loads(row["details"]), ensure_ascii=False, indent=2)
            except ValueError:
                details = row["details"]
            text.insert("end", f"{details}\n\n")
        text.configure(state="disabled")

    def _refresh_expenses(self, start, end, property_id, owner_name):
        self.expenses_tree.delete(*self.expenses_tree.get_children())
        visible_amounts = []
        for item in self.db.list_expenses(property_id=property_id, start=start, end=end, owner_name=owner_name,
                                          include_local_deleted=True):
            if not self._matches(item):
                continue
            if not item["local_deleted"]:
                visible_amounts.append(item["amount"])
            self.expenses_tree.insert("", "end", iid=str(item["id"]),
                                      tags=("local_deleted",) if item["local_deleted"] else (), values=(
                item["id"], item["expense_date"], item["property_name"], item["category"],
                fmt_money(item["amount"]), item["comment"], item["source"],
            ))
        self.expenses_tree.set_totals(
            {"amount": fmt_money(sum(visible_amounts))}, label=f"Итого ({len(visible_amounts)})"
        )

    def _refresh_owner(self, start, end, property_id, owner_name):
        self.adjustments_tree.delete(*self.adjustments_tree.get_children())
        self.adjustments_tree.set_totals({"amount": fmt_money(0)}, label="Итого (0)")
        prop_names = {p["id"]: p["name"] for p in self.db.list_properties(active_only=False)}
        if not property_id and not owner_name:
            with self.db.connect() as conn:
                adjustments = [dict(row) for row in conn.execute(
                    """SELECT a.*, p.name AS property_name FROM adjustments a
                       JOIN properties p ON p.id = a.property_id
                       WHERE a.month BETWEEN ? AND ? ORDER BY a.month, a.id""",
                    (start[:7], end[:7]),
                )]
            adjustments = [item for item in adjustments if self._matches(item)]
            total_adjustments = money(sum(item["amount"] for item in adjustments))
            self.owner_info_var.set(f"Все корректировки — {start} … {end}")
            self.owner_detail_var.set(
                f"Записей: {len(adjustments)}; сумма корректировок: {fmt_money(total_adjustments)} ₽"
            )
        else:
            if property_id:
                data = self.db.report_data(property_id, start=start, end=end)
                prop = data["property"]
                self.owner_info_var.set(
                    f"{prop['name']} — {start} … {end}; управление {prop['manager_percent']:g}%, "
                    f"собственнику {prop['owner_percent']:g}%"
                )
            else:
                data = self.db.owner_report_data(owner_name, start=start, end=end)
                self.owner_info_var.set(
                    f"{owner_name} — объектов: {len(data['properties'])}; период: {start} … {end}"
                )
            self.owner_detail_var.set(
                f"Ночей: {data['nights']}; доход без комиссии: {fmt_money(data['income'])} ₽; "
                f"расходы: {fmt_money(data['expense_total'])} ₽; прибыль: {fmt_money(data['profit'])} ₽.\n"
                f"Управление: {fmt_money(data['manager'])} ₽; собственнику после корректировок: "
                f"{fmt_money(data['owner_total'])} ₽."
            )
            adjustments = [
                dict(item, property_name=prop_names.get(item["property_id"], ""))
                for item in data["adjustments"] if self._matches(item)
            ]
        for item in adjustments:
            self.adjustments_tree.insert("", "end", iid=str(item["id"]), values=(
                item["id"], item["property_name"], fmt_money(item["amount"]), item["comment"],
            ))
        self.adjustments_tree.set_totals(
            {"amount": fmt_money(sum(item["amount"] for item in adjustments))},
            label=f"Итого ({len(adjustments)})",
        )

    def background_watch(self):
        if self.db.get_meta("background_watch_enabled", "1") != "1":
            return
        if self.sync_running or self.watch_running:
            self.after(60000, self.background_watch)
            return
        if self.watch_snooze_until and datetime.now().astimezone() < self.watch_snooze_until:
            self.after(5 * 60 * 1000, self.background_watch)
            return
        try:
            username, password = load_credentials(CREDENTIALS_PATH)
        except Exception:
            return
        self.watch_running = True
        start, end = default_period()
        today = date.today()

        def worker():
            client = None
            try:
                client = RealtyCalendarReadOnly(username, password)
                changes = check_site_changes(self.db, client, start, end, start, today)
                if changes["total"]:
                    self.after(0, self.offer_site_changes, changes, start, end)
            except Exception:
                pass
            finally:
                if client:
                    client.close()
                self.watch_running = False
                try:
                    if self.winfo_exists():
                        self.after(5 * 60 * 1000, self.background_watch)
                except tk.TclError:
                    pass

        threading.Thread(target=worker, daemon=True).start()

    def offer_site_changes(self, changes, start, end):
        if self.site_change_popup and self.site_change_popup.winfo_exists():
            self.site_change_popup.close()
        self.site_change_popup = SiteChangePopup(self, changes, start, end)

    def accept_site_changes(self, start, end):
        self.from_var.set(start.isoformat())
        self.to_var.set(end.isoformat())
        self.start_sync(manual=False)

    def postpone_site_changes(self):
        self.watch_snooze_until = datetime.now().astimezone() + timedelta(minutes=15)
        self.status_var.set("Загрузка новых записей отложена")

    def sync_if_stale(self):
        last = self.db.get_meta("last_sync")
        if not last:
            self.status_var.set("Нажмите «Синхронизировать» для первого чтения данных")
            return
        try:
            age = datetime.now().astimezone() - datetime.fromisoformat(last)
            if age.total_seconds() > 6 * 3600:
                self.start_sync(manual=False)
        except ValueError:
            pass

    def periodic_sync(self):
        self.start_sync(manual=False)
        self.after(6 * 60 * 60 * 1000, self.periodic_sync)

    def start_sync(self, manual=True):
        if self.sync_running:
            return
        try:
            start, end = self.validate_period()
            load_credentials(CREDENTIALS_PATH)
        except ValueError as exc:
            messagebox.showerror("Период", str(exc))
            return
        except Exception:
            self.status_var.set("Сначала укажите доступ к RealtyCalendar в настройках")
            self.open_settings()
            return
        period_start, period_end = date.fromisoformat(start), date.fromisoformat(end)
        payments_start = period_start
        payments_end = period_end
        self.sync_running = True
        self.status_var.set("Синхронизация выбранного периода: только чтение данных с сайта…")

        def worker():
            try:
                bookings, payments, expenses = sync(
                    DB_PATH, CREDENTIALS_PATH, start=period_start, end=period_end,
                    payments_start=payments_start, payments_end=payments_end,
                    progress=lambda text: self.after(0, self.status_var.set, text),
                )
                apply_known_report_rules(self.db)
                self.after(0, self.sync_done, bookings, payments, expenses)
            except Exception as exc:
                self.after(0, self.sync_failed, str(exc), manual)

        threading.Thread(target=worker, daemon=True).start()

    def sync_done(self, bookings, payments, expenses):
        self.sync_running = False
        self.last_sync_error = ""
        self.reload_properties()
        self.refresh_all()
        self.status_var.set(f"Синхронизировано: {bookings} броней, {payments} платежей, {expenses} расходов")

    def sync_failed(self, error, manual=True):
        self.sync_running = False
        self.last_sync_error = error
        self.status_var.set("Ошибка синхронизации — доступен повторный запуск")
        self.refresh_all()
        if manual or self.db.get_meta("sync_error_notifications", "0") == "1":
            messagebox.showerror("Синхронизация", error)

    def show_payment_tooltip(self, event):
        row = self.payments_tree.identify_row(event.y)
        if not row:
            self.hide_tooltip()
            return
        if self.tooltip_row == row and self.tooltip:
            return
        tags = self.payments_tree.item(row, "tags")
        text = (
            "Локально удалена; не участвует в расчётах" if "local_deleted" in tags
            else "Есть нерешённая сверка" if "attention" in tags
            else "Новая или изменённая запись; выделение снимается после просмотра" if "unread" in tags
            else "Проверен и проведён" if "reviewed" in tags
            else "Новый или ещё не проверенный платёж"
        )
        self.hide_tooltip()
        self.tooltip = tk.Toplevel(self)
        self.tooltip.wm_overrideredirect(True)
        self.tooltip.wm_geometry(f"+{event.x_root + 12}+{event.y_root + 12}")
        tk.Label(self.tooltip, text=text, bg="#FFFFE0", relief="solid", borderwidth=1,
                 padx=8, pady=5).pack()
        self.tooltip_row = row

    def hide_tooltip(self):
        self.tooltip_row = None
        if self.tooltip:
            self.tooltip.destroy()
            self.tooltip = None

    def edit_payment(self):
        selected = self.payments_tree.selection()
        if len(selected) != 1:
            messagebox.showinfo("Платежи", "Выберите один платёж для редактирования")
            return
        item = self.db.get_payment(selected[0])
        if item:
            PaymentDialog(self, self.db, item)
            self.refresh_all()

    def toggle_payments(self):
        selected = self.payments_tree.selection()
        if not selected:
            messagebox.showinfo("Платежи", "Выберите один или несколько платежей")
            return
        for fingerprint in selected:
            item = self.db.get_payment(fingerprint)
            if item:
                self.db.set_payment_reviewed(fingerprint, not item["reviewed"])
        self.refresh_all()
        self.status_var.set(f"Обновлено платежей: {len(selected)}. Изменения сохранены локально")

    def mark_selected_read(self, tree, record_type):
        selected = tree.selection()
        unread = []
        for record_id in selected:
            if "unread" in tree.item(record_id, "tags"):
                unread.append(record_id)
        if not unread:
            return
        self.db.mark_read(record_type, unread)
        for record_id in unread:
            tags = [tag for tag in tree.item(record_id, "tags") if tag != "unread"]
            if record_type == "payment" and not tags:
                payment = self.db.get_payment(record_id)
                tags = ["reviewed"] if payment and payment["reviewed"] else ["new"]
            tree.item(record_id, tags=tags)

    def edit_selected_payments(self):
        selected = self.payments_tree.selection()
        if not selected:
            messagebox.showinfo("Массовое редактирование", "Выберите платежи")
            return
        MassPaymentDialog(self, list(selected))

    def _toggle_local_deleted(self, tree, record_type):
        selected = tree.selection()
        if not selected:
            messagebox.showinfo("Удаление", "Выберите одну или несколько записей")
            return
        table, key = {"payment": ("payments", "fingerprint"),
                      "booking": ("bookings", "id"), "expense": ("expenses", "id")}[record_type]
        for record_id in selected:
            with self.db.connect() as conn:
                row = conn.execute(f"SELECT local_deleted FROM {table} WHERE {key} = ?", (record_id,)).fetchone()
            if row:
                self.db.set_local_deleted(record_type, record_id, not row["local_deleted"])
        self.refresh_all()

    def edit_booking(self):
        selected = self.bookings_tree.selection()
        if len(selected) != 1:
            messagebox.showinfo("Бронь", "Выберите одну бронь")
            return
        booking = self.db.get_booking(int(selected[0]))
        if not booking:
            messagebox.showerror("Бронь", "Бронь не найдена в локальной базе")
            return
        BookingDialog(self, self.db, booking)

    def toggle_bookings_deleted(self):
        self._toggle_local_deleted(self.bookings_tree, "booking")

    def toggle_payments_deleted(self):
        self._toggle_local_deleted(self.payments_tree, "payment")

    def toggle_expense_deleted(self):
        self._toggle_local_deleted(self.expenses_tree, "expense")

    def review_all_visible(self):
        ids = self.payments_tree.get_children()
        if not ids:
            return
        if messagebox.askyesno("Массовое проведение", f"Отметить как проведённые все видимые платежи: {len(ids)}?"):
            for fingerprint in ids:
                self.db.set_payment_reviewed(fingerprint, True)
            self.refresh_all()

    def export_summary(self):
        try:
            start, end = self.validate_period()
            path = default_summary_path(ROOT, period_key(start, end))
            export_summary(
                self.db, None, path, start=start, end=end,
                property_id=self.selected_property_id(), owner_name=self.selected_owner(),
            )
            self.status_var.set(f"Файл сохранён: {path}")
            if messagebox.askyesno("Excel", f"Сводка сохранена:\n{path}\n\nОткрыть файл?"):
                os.startfile(path)
        except Exception as exc:
            messagebox.showerror("Выгрузка", str(exc))

    def current_owner_data(self):
        start, end = self.validate_period()
        property_id = self.selected_property_id()
        owner_name = self.selected_owner()
        if property_id:
            return self.db.report_data(property_id, start=start, end=end)
        if owner_name:
            return self.db.owner_report_data(owner_name, start=start, end=end)
        raise ValueError("Выберите собственника или конкретный объект")

    def export_owner(self):
        try:
            data = self.current_owner_data()
            path = default_owner_path(ROOT, data)
            export_owner_report(data, path, self.db)
            self.status_var.set(f"Файл сохранён: {path}")
            if messagebox.askyesno("Отчёт собственнику", f"Отчёт сохранён:\n{path}\n\nОткрыть файл?"):
                os.startfile(path)
        except Exception as exc:
            messagebox.showerror("Отчёт собственнику", str(exc))

    def preview_owner(self):
        try:
            ReportPreviewDialog(self, self.current_owner_data(), self.export_owner)
        except Exception as exc:
            messagebox.showerror("Предпросмотр", str(exc))

    def close_owner_period(self):
        try:
            data = self.current_owner_data()
            base = default_owner_path(ROOT, data)
            version_path = base.with_name(f"{base.stem}_v{datetime.now():%Y%m%d-%H%M%S-%f}.xlsx")
            export_owner_report(data, version_path, self.db)
            closure_id, version = create_closure(self.db, data, version_path)
            self.refresh_all()
            self.status_var.set(f"Отчёт зафиксирован: версия {version}, ID {closure_id}")
        except Exception as exc:
            messagebox.showerror("Закрытие периода", str(exc))

    def send_owner_report(self):
        try:
            data = self.current_owner_data()
            if data["is_group"]:
                with self.db.connect() as conn:
                    row = conn.execute("SELECT id FROM owners WHERE full_name = ?", (data["property"]["name"],)).fetchone()
                owner_id = row["id"] if row else None
                property_id = None
            else:
                prop = data["property"]
                owner_id = prop["owner_id"]
                property_id = prop["id"]
            if not owner_id:
                raise ValueError("Сначала заполните собственника и его контакты в справочнике")
            with self.db.connect() as conn:
                closure = conn.execute(
                    """SELECT id FROM period_closures WHERE period_start = ? AND period_end = ?
                       AND owner_id IS ? AND property_id IS ? AND superseded = 0 ORDER BY id DESC LIMIT 1""",
                    (data["start"], data["end"], owner_id, property_id),
                ).fetchone()
            if not closure:
                raise ValueError("Сначала нажмите «Зафиксировать версию»")
            current = next((x for x in list_closures(self.db) if x["id"] == closure["id"]), None)
            if current and current["changed_after_close"]:
                raise ValueError("Данные изменились после фиксации. Создайте новую версию перед отправкой")
            DeliveryDialog(self, closure["id"], self.db.get_owner(owner_id))
        except Exception as exc:
            messagebox.showerror("Отправка отчёта", str(exc))

    def open_closure_report(self):
        selected = self.closures_tree.selection()
        if selected:
            with self.db.connect() as conn:
                row = conn.execute("SELECT report_path FROM period_closures WHERE id = ?", (int(selected[0]),)).fetchone()
            if row and Path(row["report_path"]).exists():
                os.startfile(row["report_path"])

    def add_expense(self):
        prop = self.selected_property(required=False)
        start, _ = self.validate_period()
        ExpenseDialog(self, self.db, self.properties, prop["id"] if prop else None, start)
        self.refresh_all()

    def edit_expense(self):
        selected = self.expenses_tree.selection()
        if not selected:
            messagebox.showinfo("Расходы", "Выберите расход")
            return
        expense_id = int(selected[0])
        item = next(x for x in self.db.list_expenses() if x["id"] == expense_id)
        ExpenseDialog(self, self.db, self.properties, item["property_id"], self.from_var.get(), item)
        self.refresh_all()

    def delete_expense(self):
        selected = self.expenses_tree.selection()
        if not selected:
            return
        if messagebox.askyesno("Удаление", "Удалить выбранный расход из локальной базы?"):
            self.db.delete_expense(int(selected[0]))
            self.refresh_all()

    def import_bank(self):
        filename = filedialog.askopenfilename(
            title="Банковская выписка", filetypes=[("Выписки", "*.csv *.xlsx"), ("Все файлы", "*.*")]
        )
        if not filename:
            return
        try:
            imported, duplicates = import_statement(self.db, filename)
            self.refresh_all()
            messagebox.showinfo("Банк", f"Импортировано: {imported}; повторные строки: {duplicates}")
        except Exception as exc:
            messagebox.showerror("Банк", str(exc))

    def rematch_bank(self):
        rematch_transactions(self.db)
        self.refresh_all()

    def add_shared_expense(self):
        start, end = self.validate_period()
        SharedExpenseDialog(self, start, end)

    def import_expenses(self):
        try:
            prop = self.selected_property()
            filename = filedialog.askopenfilename(
                title="Файл со листом «Учет»", filetypes=[("Excel", "*.xlsx")], initialdir=ROOT
            )
            if not filename:
                return
            imported, duplicates = import_owner_expenses(self.db, filename, prop["name"])
            self.refresh_all()
            messagebox.showinfo("Импорт", f"Добавлено: {imported}; уже были в базе: {duplicates}")
        except Exception as exc:
            messagebox.showerror("Импорт расходов", str(exc))

    def edit_property(self):
        try:
            prop = self.selected_property()
            PropertyDialog(self, self.db, prop)
            self.reload_properties()
            self.refresh_all()
        except Exception as exc:
            messagebox.showerror("Объект", str(exc))

    def assign_owner(self):
        OwnerAssignmentDialog(self, self.db)

    def add_adjustment(self):
        try:
            prop = self.selected_property()
            start, _ = self.validate_period()
            AdjustmentDialog(self, self.db, prop["id"], start[:7])
            self.refresh_all()
        except Exception as exc:
            messagebox.showerror("Корректировка", str(exc))

    def delete_adjustment(self):
        selected = self.adjustments_tree.selection()
        if selected and messagebox.askyesno("Удаление", "Удалить выбранную корректировку?"):
            self.db.delete_adjustment(int(selected[0]))
            self.refresh_all()

    def clear_local_data(self):
        if self.sync_running or self.watch_running:
            messagebox.showerror("Очистка базы", "Дождитесь завершения синхронизации или фоновой проверки")
            return
        answer = simpledialog.askstring(
            "Очистка локальной базы",
            "Будет создана резервная копия, затем удалены все локальные записи.\nДля продолжения введите ОЧИСТИТЬ:",
            parent=self,
        )
        if answer != "ОЧИСТИТЬ":
            return
        try:
            backup = clear_database(self.db.path)
            self.db = Database(DB_PATH)
            self.reload_properties()
            self.refresh_all()
            messagebox.showinfo("Очистка базы", f"База очищена. Резервная копия:\n{backup}\nТеперь можно выполнить синхронизацию заново.")
        except Exception as exc:
            messagebox.showerror("Очистка базы", str(exc))

    def restore_selected_backup(self, backup_path):
        if self.sync_running or self.watch_running:
            raise ValueError("Дождитесь завершения синхронизации или фоновой проверки")
        database_path = self.db.path
        safety_copy = restore_backup(database_path, backup_path)
        self.db = Database(database_path)
        self.reload_properties()
        self.refresh_all()
        self.status_var.set(f"База восстановлена. Страховочная копия: {safety_copy}")

    def auto_update_at_startup(self):
        if self.sync_running:
            self.after(30000, self.auto_update_at_startup)
            return

        def worker():
            try:
                update = check_latest_release(ROOT)
                if update["is_newer"]:
                    self.after(0, self.status_var.set, f"Новая версия {update['version']}: скачивание…")
                    installer = download_update(ROOT, update)
                    self.after(0, self.apply_automatic_update, installer)
            except Exception:
                self.after(0, self.status_var.set, "Автопроверка обновления не удалась; доступна ручная проверка")

        threading.Thread(target=worker, daemon=True).start()

    def apply_automatic_update(self, installer):
        self.status_var.set("Установка новой версии…")
        launch_update(ROOT, installer)
        self.destroy()

    def check_program_update(self):
        self.status_var.set("Проверка новой версии на GitHub…")

        def worker():
            try:
                update = check_latest_release(ROOT)
                self.after(0, self.show_update_result, update)
            except Exception as exc:
                self.after(0, self.update_failed, str(exc))

        threading.Thread(target=worker, daemon=True).start()

    def show_update_result(self, update):
        if not update["is_newer"]:
            self.status_var.set(f"Установлена актуальная версия {__version__}")
            messagebox.showinfo("Обновление", f"У вас актуальная версия {__version__}")
            return
        notes = update["notes"].strip()
        text = (
            f"Доступна версия {update['version']} (у вас {__version__}).\n\n"
            f"{notes[:1500]}\n\nСкачать установщик и проверить контрольную сумму?"
        )
        if messagebox.askyesno("Обновление программы", text):
            self.status_var.set("Скачивание обновления…")

            def worker():
                try:
                    installer = download_update(ROOT, update)
                    self.after(0, self.install_downloaded_update, installer)
                except Exception as exc:
                    self.after(0, self.update_failed, str(exc))

            threading.Thread(target=worker, daemon=True).start()

    def install_downloaded_update(self, installer):
        if messagebox.askyesno(
            "Установка обновления",
            "Файл скачан и проверен. Программа закроется, обновится и запустится снова. Продолжить?",
        ):
            launch_update(ROOT, installer)
            self.destroy()
        else:
            self.status_var.set(f"Обновление скачано: {installer}")

    def update_failed(self, error):
        self.status_var.set("Обновление не выполнено")
        messagebox.showerror("Обновление программы", error)

    def open_settings(self):
        SettingsDialog(self)


class ModernTreeview(ttk.Treeview):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._hover_row = None
        self._row_menu_provider = None
        self._context_row = None
        self._context_column = None
        self.tag_configure("hover", background="#E8F0FE", foreground="#172B4D")
        self.tag_configure("selection_override", background="#1E3A8A", foreground="#FFFFFF")
        self.bind("<Motion>", self._on_hover_motion, add="+")
        self.bind("<Leave>", self._on_hover_leave, add="+")
        self.bind("<<TreeviewSelect>>", self._on_select_style, add="+")
        self.bind("<Button-3>", self._on_right_click)
        self.bind("<F2>", self._run_primary_action)
        self.bind("<Control-c>", self.copy_selected_rows)
        self.bind("<Escape>", self._clear_selection)

    def insert(self, parent, index, **kwargs):
        kwargs.setdefault("tags", ("even",) if len(self.get_children(parent)) % 2 else ())
        return super().insert(parent, index, **kwargs)

    def set_row_menu(self, provider):
        self._row_menu_provider = provider

    def attach_footer(self, footer):
        self._footer = footer
        self._sync_footer_layout()

    def _sync_footer_layout(self):
        if not hasattr(self, "_footer"):
            return
        footer = self._footer
        footer.configure(displaycolumns=self._display_columns())
        for column in self["columns"]:
            footer.column(
                column, width=self.column(column, "width"),
                anchor=self.column(column, "anchor"), stretch=self.column(column, "stretch"),
            )

    def set_totals(self, values, label="Итого"):
        if not hasattr(self, "_footer"):
            return
        footer = self._footer
        row_values = {column: "" for column in self["columns"]}
        first_column = list(self["columns"])[0]
        row_values[first_column] = label
        row_values.update(values)
        self._sync_footer_layout()
        children = footer.get_children()
        if children:
            footer.item(children[0], values=[row_values[column] for column in self["columns"]])
        else:
            footer.insert("", "end", iid="totals", values=[row_values[column] for column in self["columns"]], tags=("totals",))

    def _on_hover_motion(self, event):
        row = self.identify_row(event.y) if self.identify_region(event.x, event.y) != "heading" else ""
        if row == self._hover_row:
            return
        self._remove_hover_tag(self._hover_row)
        self._hover_row = row or None
        if self._hover_row:
            self._add_hover_tag(self._hover_row)

    def _on_hover_leave(self, event=None):
        self._remove_hover_tag(self._hover_row)
        self._hover_row = None

    def _add_hover_tag(self, row):
        if not row or not self.exists(row) or row in self.selection():
            return
        tags = [tag for tag in self.item(row, "tags") if tag != "hover"]
        position = 1 if tags and tags[0] == "selection_override" else 0
        tags.insert(position, "hover")
        self.item(row, tags=tags)

    def _remove_hover_tag(self, row):
        if not row or not self.exists(row):
            return
        tags = [tag for tag in self.item(row, "tags") if tag != "hover"]
        self.item(row, tags=tags)

    def _on_select_style(self, event=None):
        selected = set(self.selection())
        for row in self.get_children(""):
            tags = [tag for tag in self.item(row, "tags") if tag != "selection_override"]
            if row in selected:
                tags.insert(0, "selection_override")
            self.item(row, tags=tags)
        if self._hover_row and self._hover_row not in selected:
            self._add_hover_tag(self._hover_row)

    def _clear_selection(self, event=None):
        self.selection_remove(self.selection())
        return "break"

    def _provider_entries(self):
        if not self._row_menu_provider:
            return []
        entries = self._row_menu_provider()
        return list(entries or [])

    def _run_primary_action(self, event=None):
        for entry in self._provider_entries():
            if entry and entry[0] != "-" and entry[1]:
                entry[1]()
                break
        return "break"

    def _display_columns(self):
        value = self["displaycolumns"]
        columns = list(value or ()) if not isinstance(value, str) else list(self.tk.splitlist(value))
        if not columns or columns == ["#all"]:
            return list(self["columns"])
        return columns

    def copy_selected_rows(self, event=None):
        rows = list(self.selection()) or ([self._context_row] if self._context_row else [])
        if not rows:
            return "break"
        columns = self._display_columns()
        lines = ["\t".join(str(self.set(row, column) or "") for column in columns) for row in rows]
        self.clipboard_clear()
        self.clipboard_append("\n".join(lines))
        return "break"

    def _copy_cell_value(self):
        row = self._context_row
        column = self._context_column
        if row and column and self.exists(row):
            self.clipboard_clear()
            self.clipboard_append(str(self.set(row, column) or ""))

    def _copy_row_value(self):
        self.copy_selected_rows()

    def _on_right_click(self, event):
        if self.identify_region(event.x, event.y) == "heading":
            return self.show_heading_menu(event)
        row = self.identify_row(event.y)
        if row:
            if row not in self.selection():
                self.selection_set(row)
            self.focus(row)
        self._context_row = row or (self.selection()[0] if self.selection() else None)
        column_id = self.identify_column(event.x)
        column_index = int(column_id.lstrip("#")) - 1 if column_id else -1
        columns = self._display_columns()
        self._context_column = (
            columns[column_index] if 0 <= column_index < len(columns) else (columns[0] if columns else None)
        )

        menu = StyledMenu(self)
        first_action = True
        for entry in self._provider_entries():
            if not entry:
                continue
            label = entry[0]
            if label in (None, "-"):
                menu.add_separator()
                continue
            command = entry[1]
            if not command:
                continue
            accelerator = entry[2] if len(entry) > 2 else None
            if first_action and not accelerator:
                accelerator = "F2"
            menu.add_command(label=label, command=command, accelerator=accelerator)
            first_action = False
        if menu.index("end") is not None:
            menu.add_separator()

        if self._context_row:
            menu.add_command(label="Копировать значение ячейки", command=self._copy_cell_value)
            menu.add_command(label="Копировать строку", command=self._copy_row_value, accelerator="Ctrl+C")
        if self.selection():
            menu.add_command(label="Снять выделение", command=self._clear_selection, accelerator="Esc")
        if menu.index("end") is not None:
            menu.add_separator()
        column_menu = StyledMenu(menu)
        self._fill_columns_menu(column_menu, self._context_column)
        menu.add_cascade(label="Столбцы", menu=column_menu)

        menu.update_idletasks()
        width, height = menu.winfo_reqwidth(), menu.winfo_reqheight()
        x = min(event.x_root, self.winfo_screenwidth() - width - 8)
        y = min(event.y_root, self.winfo_screenheight() - height - 8)
        menu.tk_popup(max(0, x), max(0, y))

    def _fill_columns_menu(self, menu, column):
        if column:
            menu.add_command(label="Скрыть этот столбец", command=lambda: self.hide_column(column))
            menu.add_command(label="Переместить влево", command=lambda: self.move_column(column, -1))
            menu.add_command(label="Переместить вправо", command=lambda: self.move_column(column, 1))
        menu.add_command(label="Показать все столбцы", command=self.reset_columns)

    @staticmethod
    def _sort_value(value):
        text = str(value).strip().lstrip("│").strip()
        if not text or text in ("—", "-"):
            return None
        for pattern in ("%Y-%m-%d %H:%M", "%Y-%m-%d", "%d.%m.%Y"):
            try:
                parsed = datetime.strptime(text, pattern)
                return 0, parsed.isoformat()
            except ValueError:
                pass
        normalized = text.replace("₽", "").replace("%", "").replace(" ", "").replace(",", ".")
        try:
            return 1, float(normalized)
        except ValueError:
            return 2, text.casefold()

    def sort_by(self, column):
        if not hasattr(self, "_sort_state"):
            self._sort_state = {}
            self._heading_texts = {}
        previous = self._sort_state.get(column) if getattr(self, "_last_sort_column", None) == column else None
        reverse = previous == "asc"
        items = list(self.get_children(""))
        nonempty = []
        empty = []
        for item in items:
            value = self._sort_value(self.set(item, column))
            (empty if value is None else nonempty).append((value, item))
        nonempty.sort(key=lambda pair: pair[0], reverse=reverse)
        for index, (_, item) in enumerate(nonempty + empty):
            self.move(item, "", index)
        for name in self["columns"]:
            if name not in self._heading_texts:
                self._heading_texts[name] = self.heading(name, "text")
            suffix = ""
            if name == column:
                suffix = "  ▼" if reverse else "  ▲"
            self.heading(name, text=self._heading_texts[name] + suffix)
        self._sort_state[column] = "desc" if reverse else "asc"
        self._last_sort_column = column

    def configure_layout(self, db, tree_id):
        self.layout_db = db
        self.tree_id = tree_id
        self.load_layout()

    def load_layout(self):
        with self.layout_db.connect() as conn:
            row = conn.execute("SELECT * FROM table_layouts WHERE tree_id = ?", (self.tree_id,)).fetchone()
        if not row:
            return
        try:
            columns = json.loads(row["columns_json"])
            widths = json.loads(row["widths_json"])
            if columns and set(columns).issubset(set(self["columns"])):
                self.configure(displaycolumns=columns)
                for column, width in widths.items():
                    self.column(column, width=int(width))
        except (ValueError, tk.TclError):
            return

    def save_layout(self):
        if not hasattr(self, "layout_db"):
            return
        columns = self._display_columns()
        widths = {column: self.column(column, "width") for column in self["columns"]}
        with self.layout_db.connect() as conn:
            conn.execute(
                """INSERT INTO table_layouts(tree_id, columns_json, widths_json) VALUES (?, ?, ?)
                   ON CONFLICT(tree_id) DO UPDATE SET columns_json = excluded.columns_json,
                   widths_json = excluded.widths_json""",
                (self.tree_id, json.dumps(columns), json.dumps(widths)),
            )

    def show_heading_menu(self, event):
        if self.identify_region(event.x, event.y) != "heading":
            return
        column_index = int(self.identify_column(event.x).lstrip("#")) - 1
        displayed = self._display_columns()
        if column_index < 0 or column_index >= len(displayed):
            return
        column = displayed[column_index]
        menu = StyledMenu(self)
        self._fill_columns_menu(menu, column)
        menu.update_idletasks()
        menu.tk_popup(event.x_root, event.y_root)

    def hide_column(self, column):
        displayed = self._display_columns()
        if len(displayed) > 1 and column in displayed:
            displayed.remove(column)
            self.configure(displaycolumns=displayed)
            self.save_layout()
            self._sync_footer_layout()

    def move_column(self, column, offset):
        displayed = self._display_columns()
        index = displayed.index(column)
        target = index + offset
        if 0 <= target < len(displayed):
            displayed[index], displayed[target] = displayed[target], displayed[index]
            self.configure(displaycolumns=displayed)
            self.save_layout()
            self._sync_footer_layout()

    def reset_columns(self):
        self.configure(displaycolumns=list(self["columns"]))
        self.save_layout()
        self._sync_footer_layout()


class DateEntry(ttk.Frame):
    def __init__(self, parent, textvariable, on_select=None):
        super().__init__(parent, style="Card.TFrame")
        self.variable = textvariable
        self.on_select = on_select
        self.display = tk.StringVar()
        self.button = ttk.Button(
            self, textvariable=self.display, command=self.open_calendar,
            style="Date.TButton", width=15,
        )
        self.button.pack()
        self.variable.trace_add("write", lambda *args: self.update_text())
        self.update_text()

    def update_text(self):
        try:
            value = date.fromisoformat(self.variable.get())
            self.display.set(f"{value:%d.%m.%Y}  ▾")
        except ValueError:
            self.display.set("Выберите дату")

    def open_calendar(self):
        CalendarPopup(self, self.variable, self.on_select)


class DateRangeEntry(ttk.Frame):
    SHORT_MONTHS = ("янв", "фев", "мар", "апр", "мая", "июн", "июл", "авг", "сен", "окт", "ноя", "дек")

    def __init__(self, parent, start_variable, end_variable, on_select=None):
        super().__init__(parent, style="Card.TFrame")
        self.start_variable = start_variable
        self.end_variable = end_variable
        self.on_select = on_select
        self.display = tk.StringVar()
        self.button = ttk.Button(
            self, textvariable=self.display, command=self.open_calendar,
            style="Date.TButton", width=25,
        )
        self.button.pack()
        self.start_variable.trace_add("write", lambda *args: self.update_text())
        self.end_variable.trace_add("write", lambda *args: self.update_text())
        self.update_text()

    def format_date(self, value, include_year=True):
        suffix = f" {value.year}" if include_year else ""
        return f"{value.day} {self.SHORT_MONTHS[value.month - 1]}{suffix}"

    def update_text(self):
        try:
            start = date.fromisoformat(self.start_variable.get())
            end = date.fromisoformat(self.end_variable.get())
            if start == end:
                text = self.format_date(start)
            elif start.year == end.year and start.month == end.month:
                text = f"{start.day} – {self.format_date(end)}"
            elif start.year == end.year:
                text = f"{self.format_date(start, False)} – {self.format_date(end)}"
            else:
                text = f"{self.format_date(start)} – {self.format_date(end)}"
            self.display.set(text + "  ▾")
        except ValueError:
            self.display.set("Выберите период")

    def open_calendar(self):
        DateRangePopup(self, self.start_variable, self.end_variable, self.on_select)


class CalendarPopup(tk.Toplevel):
    MONTHS = ("Январь", "Февраль", "Март", "Апрель", "Май", "Июнь",
              "Июль", "Август", "Сентябрь", "Октябрь", "Ноябрь", "Декабрь")

    def __init__(self, parent, variable, on_select):
        super().__init__(parent)
        self.variable = variable
        self.on_select = on_select
        current = date.fromisoformat(variable.get())
        self.year = current.year
        self.month = current.month
        self.title("Выбор даты")
        self.configure(bg="#FFFFFF")
        self.resizable(False, False)
        self.transient(parent.winfo_toplevel())
        self.popup_parent = parent
        self.body = ttk.Frame(self, style="Card.TFrame", padding=12)
        self.body.pack(fill="both", expand=True)
        self.render()

    def _place_near_parent(self):
        self.update_idletasks()
        screen_width, screen_height = self.winfo_screenwidth(), self.winfo_screenheight()
        width = min(self.winfo_reqwidth(), screen_width - 20)
        height = min(self.winfo_reqheight(), screen_height - 60)
        x = self.popup_parent.winfo_rootx()
        y = self.popup_parent.winfo_rooty() + self.popup_parent.winfo_height() + 4
        if y + height > screen_height - 50:
            y = self.popup_parent.winfo_rooty() - height - 4
        x = max(4, min(x, screen_width - width - 4))
        y = max(4, min(y, screen_height - height - 4))
        self.geometry(f"{width}x{height}+{x}+{y}")

    def render(self):
        for child in self.body.winfo_children():
            child.destroy()
        header = ttk.Frame(self.body, style="Card.TFrame")
        header.pack(fill="x", pady=(0, 10))
        ttk.Button(header, text="‹", width=3, command=lambda: self.move(-1)).pack(side="left")
        ttk.Label(header, text=f"{self.MONTHS[self.month - 1]} {self.year}",
                  style="CalendarTitle.TLabel", anchor="center").pack(side="left", fill="x", expand=True)
        ttk.Button(header, text="›", width=3, command=lambda: self.move(1)).pack(side="right")
        weekdays = ttk.Frame(self.body, style="Card.TFrame")
        weekdays.pack()
        for column, name in enumerate(("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")):
            ttk.Label(weekdays, text=name, style="CalendarWeekday.TLabel", width=5,
                      anchor="center").grid(row=0, column=column)
        selected = self.variable.get()
        grid = ttk.Frame(self.body, style="Card.TFrame")
        grid.pack()
        weeks = calendar_module.Calendar(firstweekday=0).monthdayscalendar(self.year, self.month)
        for row, week in enumerate(weeks):
            for column, day in enumerate(week):
                if not day:
                    ttk.Label(grid, text="", width=5).grid(row=row, column=column)
                    continue
                value = date(self.year, self.month, day).isoformat()
                is_selected = value == selected
                button = tk.Button(
                    grid, text=str(day), width=4, relief="flat", cursor="hand2",
                    bg="#2563EB" if is_selected else "#FFFFFF",
                    fg="#FFFFFF" if is_selected else "#1F2937",
                    activebackground="#DBEAFE", activeforeground="#1E3A8A",
                    font=("Segoe UI", 10), command=lambda v=value: self.select(v),
                )
                button.grid(row=row, column=column, padx=2, pady=2, sticky="nsew")
        ttk.Button(self.body, text="Сегодня", command=self.select_today).pack(pady=(10, 0))
        self._place_near_parent()

    def move(self, offset):
        self.month += offset
        if self.month == 0:
            self.month = 12
            self.year -= 1
        elif self.month == 13:
            self.month = 1
            self.year += 1
        self.render()

    def select(self, value):
        self.variable.set(value)
        if self.on_select:
            self.on_select()
        self.destroy()

    def select_today(self):
        self.select(date.today().isoformat())


class DateRangePopup(tk.Toplevel):
    def __init__(self, parent, start_variable, end_variable, on_select):
        super().__init__(parent)
        self.start_variable = start_variable
        self.end_variable = end_variable
        self.on_select = on_select
        self.draft_start = date.fromisoformat(start_variable.get())
        self.draft_end = date.fromisoformat(end_variable.get())
        self.visible_start = self.shift_month(date.today().replace(day=1), -1)
        self.selecting_second = False
        self.title("Выбор периода")
        self.configure(bg="#FFFFFF")
        self.resizable(False, False)
        self.transient(parent.winfo_toplevel())
        self.popup_parent = parent
        screen_width = self.winfo_screenwidth()
        self.month_count = 3 if screen_width >= 1200 else 2 if screen_width >= 850 else 1
        self.body = ttk.Frame(self, style="Card.TFrame", padding=14)
        self.body.pack(fill="both", expand=True)
        self.render()

    @staticmethod
    def shift_month(value, offset):
        month_index = value.year * 12 + value.month - 1 + offset
        return date(month_index // 12, month_index % 12 + 1, 1)

    def render(self):
        for child in self.body.winfo_children():
            child.destroy()
        presets = ttk.Frame(self.body, style="Card.TFrame")
        presets.pack(fill="x", pady=(0, 12))
        today = date.today()
        items = [
            ("Эта неделя", "this_week"), ("Прошлая неделя", "previous_week"),
            ("Этот месяц", "this_month"), ("Прошлый месяц", "previous_month"),
            ("Последние 3 месяца", "three_months"), (f"{today.year} год", "this_year"),
            (f"{today.year - 1} год", "previous_year"),
        ]
        for index, (label, key) in enumerate(items):
            ttk.Button(presets, text=label, command=lambda k=key: self.apply_preset(k)).grid(
                row=index // 4, column=index % 4, padx=2, pady=2, sticky="ew"
            )
        navigation = ttk.Frame(self.body, style="Card.TFrame")
        navigation.pack(fill="x")
        ttk.Button(navigation, text="←", width=3, command=lambda: self.move(-1)).pack(side="left")
        ttk.Button(navigation, text="→", width=3, command=lambda: self.move(1)).pack(side="right")
        months = ttk.Frame(self.body, style="Card.TFrame")
        months.pack(fill="x")
        for offset in range(self.month_count):
            month = self.shift_month(self.visible_start, offset)
            month_frame = ttk.Frame(months, style="Card.TFrame", padding=12)
            month_frame.pack(side="left", fill="both", expand=True)
            self.render_month(month_frame, month)
        footer = ttk.Frame(self.body, style="Card.TFrame")
        footer.pack(fill="x", pady=(12, 0))
        days = (self.draft_end - self.draft_start).days + 1
        day_word = "день" if days == 1 else "дня" if 2 <= days % 10 <= 4 and not 12 <= days <= 14 else "дней"
        text = f"{self.draft_start:%d.%m.%Y}  —  {self.draft_end:%d.%m.%Y}   ·   {days} {day_word}"
        ttk.Label(footer, text=text, style="CalendarTitle.TLabel").pack(side="left")
        ttk.Button(footer, text="Применить", style="Accent.TButton", command=self.apply).pack(side="right")
        self._place_near_parent()

    def _place_near_parent(self):
        self.update_idletasks()
        screen_width, screen_height = self.winfo_screenwidth(), self.winfo_screenheight()
        width = min(self.winfo_reqwidth(), screen_width - 24)
        height = min(self.winfo_reqheight(), screen_height - 70)
        x = self.popup_parent.winfo_rootx() - 250
        y = self.popup_parent.winfo_rooty() + self.popup_parent.winfo_height() + 5
        if y + height > screen_height - 50:
            y = self.popup_parent.winfo_rooty() - height - 5
        x = max(8, min(x, screen_width - width - 8))
        y = max(8, min(y, screen_height - height - 8))
        self.geometry(f"{width}x{height}+{x}+{y}")

    def render_month(self, parent, month):
        ttk.Label(parent, text=f"{CalendarPopup.MONTHS[month.month - 1]} {month.year}",
                  style="CalendarTitle.TLabel", anchor="center").pack(pady=(0, 10))
        grid = ttk.Frame(parent, style="Card.TFrame")
        grid.pack()
        for column, name in enumerate(("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")):
            ttk.Label(grid, text=name, style="CalendarWeekday.TLabel", width=5,
                      anchor="center").grid(row=0, column=column)
        weeks = calendar_module.Calendar(firstweekday=0).monthdayscalendar(month.year, month.month)
        for row, week in enumerate(weeks, 1):
            for column, day in enumerate(week):
                if not day:
                    ttk.Label(grid, text="", width=5).grid(row=row, column=column)
                    continue
                value = date(month.year, month.month, day)
                in_range = self.draft_start <= value <= self.draft_end
                endpoint = value == self.draft_start or value == self.draft_end
                background = "#2563EB" if endpoint else "#DBEAFE" if in_range else "#FFFFFF"
                foreground = "#FFFFFF" if endpoint else "#1E3A8A" if in_range else "#1F2937"
                tk.Button(
                    grid, text=str(day), width=4, relief="flat", cursor="hand2",
                    bg=background, fg=foreground, activebackground="#BFDBFE",
                    activeforeground="#1E3A8A", font=("Segoe UI", 10),
                    command=lambda v=value: self.select_day(v),
                ).grid(row=row, column=column, padx=1, pady=1, sticky="nsew")

    def select_day(self, value):
        if not self.selecting_second:
            self.draft_start = self.draft_end = value
            self.selecting_second = True
        else:
            self.draft_start, self.draft_end = sorted((self.draft_start, value))
            self.selecting_second = False
        self.render()

    def move(self, offset):
        self.visible_start = self.shift_month(self.visible_start, offset)
        self.render()

    def apply_preset(self, key):
        today = date.today()
        this_month_start, this_month_end = period_bounds(today.strftime("%Y-%m"))
        if key == "this_week":
            start = today - timedelta(days=today.weekday())
            end = start + timedelta(days=6)
        elif key == "previous_week":
            end = today - timedelta(days=today.weekday() + 1)
            start = end - timedelta(days=6)
        elif key == "this_month":
            start, end = this_month_start, this_month_end
        elif key == "previous_month":
            previous_end = this_month_start - timedelta(days=1)
            start, end = period_bounds(previous_end.strftime("%Y-%m"))
        elif key == "three_months":
            start = self.shift_month(this_month_start, -2)
            end = this_month_end
        elif key == "this_year":
            start, end = date(today.year, 1, 1), date(today.year, 12, 31)
        else:
            start, end = date(today.year - 1, 1, 1), date(today.year - 1, 12, 31)
        self.draft_start, self.draft_end = start, end
        self.visible_start = self.shift_month(start.replace(day=1), -1)
        self.selecting_second = False
        self.apply()

    def apply(self):
        self.start_variable.set(self.draft_start.isoformat())
        self.end_variable.set(self.draft_end.isoformat())
        if self.on_select:
            self.on_select()
        self.destroy()


class Modal(ModalWindow):
    pass


class SettingsDialog(Modal):
    def __init__(self, parent):
        super().__init__(parent, "Доступ к RealtyCalendar")
        try:
            username, _ = load_credentials(CREDENTIALS_PATH)
        except Exception:
            username = ""
        self.username = self.field(0, "Логин", username)
        self.password = self.field(1, "Пароль", "", "*")
        ttk.Label(self.body, text="Пароль шифруется средствами Windows и доступен только текущему пользователю.",
                  wraplength=420).grid(row=2, column=0, columnspan=2, pady=8)
        ttk.Button(self.body, text="Сохранить", command=self.save).grid(row=3, column=1, sticky="e")
        ttk.Button(self.body, text="Резервные копии и восстановление",
                   command=lambda: BackupManagerDialog(self.master)).grid(
            row=4, column=0, columnspan=2, sticky="ew", pady=(12, 0)
        )
        ttk.Button(self.body, text="Проверить обновление программы",
                   command=self.master.check_program_update).grid(
            row=5, column=0, columnspan=2, sticky="ew", pady=(8, 0)
        )
        ttk.Label(self.body, text=f"Текущая версия: {__version__}").grid(
            row=6, column=0, columnspan=2, sticky="w", pady=(8, 0)
        )
        ttk.Button(self.body, text="Очистить локальную базу…",
                   command=self.master.clear_local_data).grid(
            row=7, column=0, columnspan=2, sticky="ew", pady=(12, 0)
        )
        ttk.Button(self.body, text="Правила контроля и комиссии",
                   command=lambda: RulesDialog(self.master)).grid(
            row=8, column=0, columnspan=2, sticky="ew", pady=(8, 0)
        )
        ttk.Label(self.body, text="Плотность таблиц").grid(row=9, column=0, sticky="w", pady=(12, 0))
        current_density = self.master.db.get_meta("table_density", "normal")
        self.density = tk.StringVar(value={"compact": "Компактный", "normal": "Обычный", "large": "Крупный"}[current_density])
        density_box = ttk.Combobox(self.body, textvariable=self.density, state="readonly",
                                   values=("Компактный", "Обычный", "Крупный"), width=20)
        density_box.grid(row=9, column=1, sticky="e", pady=(12, 0))
        density_box.bind("<<ComboboxSelected>>", lambda event: self.master.set_density(
            {"Компактный": "compact", "Обычный": "normal", "Крупный": "large"}[self.density.get()]
        ))
        self.background_watch = tk.BooleanVar(
            value=self.master.db.get_meta("background_watch_enabled", "1") == "1"
        )
        ttk.Checkbutton(self.body, text="Фоновая проверка новых записей",
                        variable=self.background_watch, command=self.toggle_watch).grid(
            row=10, column=0, columnspan=2, sticky="w", pady=(12, 0)
        )
        self.sync_notifications = tk.BooleanVar(
            value=self.master.db.get_meta("sync_error_notifications", "0") == "1"
        )
        ttk.Checkbutton(self.body, text="Уведомлять об ошибках фоновой синхронизации",
                        variable=self.sync_notifications, command=self.toggle_sync_notifications).grid(
            row=11, column=0, columnspan=2, sticky="w", pady=(6, 0)
        )

    def toggle_watch(self):
        enabled = self.background_watch.get()
        self.master.db.set_meta("background_watch_enabled", "1" if enabled else "0")
        if enabled:
            self.master.background_watch()

    def toggle_sync_notifications(self):
        self.master.db.set_meta(
            "sync_error_notifications", "1" if self.sync_notifications.get() else "0"
        )

    def save(self):
        try:
            save_credentials(CREDENTIALS_PATH, self.username.get(), self.password.get())
            self.destroy()
        except Exception as exc:
            messagebox.showerror("Настройки", str(exc), parent=self)


class PaymentDialog(Modal):
    def __init__(self, parent, db, item):
        super().__init__(parent, "Платёж и стоимость брони — локально")
        self.db = db
        self.item = item
        self.booking = db.get_booking(item["booking_id"]) if item["booking_id"] else None
        self._updating = False
        ttk.Label(self.body, text=f"ID брони: {item['booking_id'] or '—'}").grid(
            row=0, column=0, columnspan=2, sticky="w", pady=5
        )

        booking_frame = ttk.LabelFrame(self.body, text="Стоимость брони", padding=10)
        booking_frame.grid(row=1, column=0, columnspan=2, sticky="ew", pady=6)
        self.booking_entries = []
        if self.booking:
            checkin = date.fromisoformat(self.booking["checkin"])
            checkout = date.fromisoformat(self.booking["checkout"])
            self.date_nights = (checkout - checkin).days
            self.nights = self.booking["actual_nights"]
            if self.nights is None:
                self.nights = self.date_nights
            self.additional = self.booking["additional_amount"]
            lodging = self.booking["gross_amount"] - self.additional
            price = lodging / self.nights if self.nights else 0
            dates_text = f"Заезд {checkin:%d.%m.%Y}; выезд {checkout:%d.%m.%Y}; между датами суток: {self.date_nights}"
        else:
            self.date_nights = self.nights = 0
            self.additional = 0
            lodging = price = 0
            dates_text = "Бронь не найдена. Синхронизируйте выбранный период."
        ttk.Label(booking_frame, text=dates_text).grid(row=0, column=0, columnspan=2, sticky="w", pady=4)
        self.price = self._booking_field(booking_frame, 1, "Цена за сутки", f"{price:.2f}")
        self.total_title = tk.StringVar(value=f"Стоимость за {self.nights} суток")
        self.total = self._booking_field(booking_frame, 2, self.total_title, f"{lodging:.2f}")
        self.actual_nights = self._booking_field(
            booking_frame, 3, "Фактически суток", str(self.nights)
        )
        self.commission = self._booking_field(
            booking_frame, 4, "Комиссия площадки", f"{self.booking['platform_commission'] if self.booking else 0:.2f}"
        )
        ttk.Label(booking_frame, text="Причина корректировки").grid(row=5, column=0, sticky="w", pady=4)
        self.correction_reason = tk.StringVar(value=self.booking["correction_reason"] if self.booking else "")
        reason_box = ttk.Combobox(
            booking_frame, textvariable=self.correction_reason, state="readonly",
            values=("", "незаезд", "ранний выезд", "частичный возврат", "другое"),
        )
        reason_box.grid(row=5, column=1, sticky="ew", pady=4)
        if not self.booking:
            reason_box.configure(state="disabled")
        ttk.Label(booking_frame, text=f"Допуслуги: {fmt_money(self.additional)} ₽").grid(
            row=6, column=0, columnspan=2, sticky="w", pady=4
        )
        self.net_var = tk.StringVar()
        ttk.Label(booking_frame, textvariable=self.net_var, font=("Segoe UI", 10, "bold")).grid(
            row=7, column=0, columnspan=2, sticky="w", pady=4
        )
        self.price.trace_add("write", lambda *args: self._recalculate("price"))
        self.total.trace_add("write", lambda *args: self._recalculate("total"))
        self.actual_nights.trace_add("write", lambda *args: self._recalculate("nights"))
        self.commission.trace_add("write", lambda *args: self._update_net())
        reason_box.bind("<<ComboboxSelected>>", lambda event: self._reason_changed())
        self._update_net()
        self.expected_advance = self._booking_field(
            booking_frame, 8, "Ожидаемый аванс",
            f"{self.booking['expected_advance_amount'] if self.booking else 0:.2f}",
        )
        ttk.Label(booking_frame, text="Ожидаемая дата аванса").grid(row=9, column=0, sticky="w", pady=4)
        advance_date = (
            self.booking["expected_advance_date"] or self.booking["checkin"]
            if self.booking else date.today().isoformat()
        )
        self.expected_advance_date = tk.StringVar(value=advance_date)
        DateEntry(booking_frame, self.expected_advance_date).grid(row=9, column=1, sticky="w", pady=4)
        advance = db.advance_info(item["booking_id"]) if self.booking else None
        self.advance_status_var = tk.StringVar(value=(
            f"Аванс: {advance['status']}; получено {fmt_money(advance['received'])} ₽; "
            f"разница {fmt_money(advance['difference'])} ₽" if advance else ""
        ))
        ttk.Label(booking_frame, textvariable=self.advance_status_var).grid(
            row=10, column=0, columnspan=2, sticky="w", pady=4
        )
        self.deposit = self._booking_field(
            booking_frame, 11, "Залог (не доход)", f"{self.booking['deposit_amount'] if self.booking else 0:.2f}"
        )
        state = financial_state(db, item["booking_id"]) if self.booking else None
        ttk.Label(booking_frame, text=(
            f"Состояние: {state['status']}; долг {fmt_money(state['debt'])} ₽; "
            f"переплата {fmt_money(state['overpayment'])} ₽" if state else ""
        )).grid(row=12, column=0, columnspan=2, sticky="w", pady=4)

        self.paid_at = self.field(2, "Дата и время платежа", item["paid_at"][:19])
        self.amount = self.field(3, "Сумма платежа по сайту", item["amount"])
        self.net_amount = self.field(4, "Чистый доход (авто)", item["net_amount"])
        self.payment_commission = self.field(5, "Комиссия платежа (авто)", item["commission_amount"])
        self.invoice = self.field(6, "Счёт", item["invoice_name"])
        self.guest = self.field(7, "Гость", item["guest_name"])
        self.phone = self.field(8, "Телефон гостя", item["guest_phone"])
        self.comment = self.field(9, "Комментарий", item["comment"])
        self.reviewed = tk.BooleanVar(value=bool(item["reviewed"]))
        ttk.Checkbutton(self.body, text="Проведено", variable=self.reviewed).grid(
            row=10, column=1, sticky="w", pady=6
        )
        ttk.Label(self.body, text="Изменения не отправляются в RealtyCalendar и сохраняются при синхронизации.",
                  wraplength=470).grid(row=11, column=0, columnspan=2, pady=6)
        ttk.Button(self.body, text="Сохранить", command=self.save).grid(row=12, column=1, sticky="e", pady=6)
        self._payment_updating = False
        self.amount.trace_add("write", lambda *args: self._recalculate_payment("amount"))
        self.payment_commission.trace_add("write", lambda *args: self._recalculate_payment("commission"))
        self.net_amount.trace_add("write", lambda *args: self._recalculate_payment("net"))

    def _booking_field(self, frame, row, label, value):
        label_options = {"textvariable": label} if isinstance(label, tk.Variable) else {"text": label}
        ttk.Label(frame, **label_options).grid(row=row, column=0, sticky="w", padx=(0, 10), pady=4)
        variable = tk.StringVar(value=value)
        entry = ttk.Entry(frame, textvariable=variable, width=24)
        entry.grid(row=row, column=1, sticky="ew", pady=4)
        if not self.booking:
            entry.configure(state="disabled")
        return variable

    @staticmethod
    def _number(variable):
        text = variable.get().strip().replace(" ", "").replace(",", ".")
        return float(text) if text else 0.0

    def _recalculate(self, source):
        if self._updating or not self.booking:
            return
        try:
            self._updating = True
            if source == "nights":
                self.nights = int(self._number(self.actual_nights))
                self.total_title.set(f"Стоимость за {self.nights} суток")
                total = self._number(self.price) * self.nights
                self.total.set(f"{total:.2f}")
            elif source == "price":
                total = self._number(self.price) * self.nights
                self.total.set(f"{total:.2f}")
            else:
                total = self._number(self.total)
                if self.nights:
                    self.price.set(f"{total / self.nights:.2f}")
            self._update_net()
        except ValueError:
            pass
        finally:
            self._updating = False

    def _reason_changed(self):
        if self.correction_reason.get() == "незаезд":
            self.actual_nights.set("0")
        elif not self.correction_reason.get():
            self.actual_nights.set(str(self.date_nights))

    def _update_net(self):
        try:
            total = self._number(self.total) + self.additional - self._number(self.commission)
            self.net_var.set(f"Доход без комиссии площадки: {fmt_money(total)} ₽")
        except ValueError:
            self.net_var.set("Проверьте числовые поля")

    def _recalculate_payment(self, source):
        if self._payment_updating:
            return
        try:
            self._payment_updating = True
            amount = self._number(self.amount)
            if source == "commission":
                self.net_amount.set(f"{amount - self._number(self.payment_commission):.2f}")
            elif source == "net":
                self.payment_commission.set(f"{amount - self._number(self.net_amount):.2f}")
            else:
                self.net_amount.set(f"{amount - self._number(self.payment_commission):.2f}")
        except ValueError:
            pass
        finally:
            self._payment_updating = False

    def save(self):
        try:
            payment_amount = self._number(self.amount)
            net_amount = self._number(self.net_amount)
            paid_at = datetime.fromisoformat(self.paid_at.get().strip())
            current_paid_at = datetime.fromisoformat(self.item["paid_at"]).replace(tzinfo=None)
            payment_changed = any((
                paid_at != current_paid_at,
                money(payment_amount) != money(self.item["amount"]),
                self.invoice.get() != self.item["invoice_name"],
                self.guest.get() != self.item["guest_name"],
                self.phone.get() != self.item["guest_phone"],
                self.comment.get() != self.item["comment"],
                money(net_amount) != money(self.item["net_amount"]),
            ))
            if payment_changed:
                self.db.update_payment(
                    self.item["fingerprint"], self.paid_at.get(), payment_amount, self.invoice.get(),
                    self.guest.get(), self.phone.get(), self.comment.get(), self.reviewed.get(), net_amount,
                )
            elif bool(self.reviewed.get()) != bool(self.item["reviewed"]):
                self.db.set_payment_reviewed(self.item["fingerprint"], self.reviewed.get())
            if self.booking:
                lodging_total = self._number(self.total)
                commission = self._number(self.commission)
                reason = self.correction_reason.get()
                actual_nights = int(self._number(self.actual_nights)) if reason else None
                booking_changed = any((
                    money(lodging_total) != money(self.booking["gross_amount"] - self.booking["additional_amount"]),
                    money(commission) != money(self.booking["platform_commission"]),
                    reason != (self.booking["correction_reason"] or ""),
                    actual_nights != self.booking["actual_nights"],
                ))
                if booking_changed:
                    self.db.update_booking_financials(
                        self.booking["id"], lodging_total, commission, reason, actual_nights
                    )
                expected_advance = self._number(self.expected_advance)
                expected_date = self.expected_advance_date.get()
                current_advance_date = self.booking["expected_advance_date"] or self.booking["checkin"]
                if (expected_advance != self.booking["expected_advance_amount"]
                        or expected_date != current_advance_date):
                    self.db.update_booking_advance(
                        self.booking["id"], expected_advance, expected_date,
                    )
                deposit = self._number(self.deposit)
                if deposit != self.booking["deposit_amount"]:
                    self.db.update_booking_deposit(self.booking["id"], deposit)
            self.destroy()
        except Exception as exc:
            messagebox.showerror("Платёж", str(exc), parent=self)


class ExpenseDialog(Modal):
    def __init__(self, parent, db, properties, property_id, default_date, item=None):
        super().__init__(parent, "Расход")
        self.db = db
        self.item = item
        self.property_names = [x["name"] for x in properties]
        current = db.get_property(item["property_id"] if item else property_id) if (item or property_id) else None
        ttk.Label(self.body, text="Объект").grid(row=0, column=0, sticky="w", pady=5)
        self.property = tk.StringVar(value=current["name"] if current else "")
        self.property_box = ttk.Combobox(self.body, textvariable=self.property, values=self.property_names,
                                         state="readonly", width=40)
        self.property_box.grid(row=0, column=1, pady=5)
        expense_date = item["expense_date"] if item else default_date
        self.date = self.field(1, "Дата (ГГГГ-ММ-ДД)", expense_date)
        self.amount = self.field(2, "Сумма", item["amount"] if item else "")
        self.category = self.field(3, "Категория", item["category"] if item else "")
        self.comment = self.field(4, "Комментарий", item["comment"] if item else "")
        with db.connect() as conn:
            self.templates = conn.execute("SELECT * FROM expense_templates WHERE active = 1 ORDER BY name").fetchall()
        self.template_var = tk.StringVar(value="Выберите шаблон")
        template_box = ttk.Combobox(
            self.body, textvariable=self.template_var, state="readonly",
            values=[row["name"] for row in self.templates], width=38,
        )
        template_box.grid(row=5, column=1, sticky="ew", pady=5)
        template_box.bind("<<ComboboxSelected>>", lambda event: self.apply_template())
        ttk.Label(self.body, text="Шаблон").grid(row=5, column=0, sticky="w")
        ttk.Button(self.body, text="Сохранить", command=self.save).grid(row=6, column=1, sticky="e", pady=8)

    def apply_template(self):
        template = next((row for row in self.templates if row["name"] == self.template_var.get()), None)
        if template:
            self.category.set(template["category"])
            self.amount.set(str(template["amount"]))
            self.comment.set(template["comment"])

    def save(self):
        try:
            prop = next(x for x in self.db.list_properties() if x["name"] == self.property.get())
            datetime.strptime(self.date.get(), "%Y-%m-%d")
            amount = float(self.amount.get().replace(" ", "").replace(",", "."))
            if self.item:
                self.db.update_expense(self.item["id"], self.date.get(), amount,
                                       self.category.get(), self.comment.get(), prop["id"])
            else:
                self.db.add_expense(prop["id"], self.date.get(), amount,
                                    self.category.get(), self.comment.get())
            self.destroy()
        except Exception as exc:
            messagebox.showerror("Расход", str(exc), parent=self)


class OwnerDialog(Modal):
    def __init__(self, parent, db, owner=None):
        super().__init__(parent, "Контакты собственника")
        self.parent = parent
        self.db = db
        self.owner = owner or {}
        self.full_name = self.field(0, "ФИО *", self.owner.get("full_name", ""))
        self.phone = self.field(1, "Телефон", self.owner.get("phone", ""))
        self.email = self.field(2, "Электронная почта", self.owner.get("email", ""))
        self.telegram = self.field(3, "Telegram (@username)", self.owner.get("telegram", ""))
        self.telegram_chat_id = self.field(4, "Telegram chat_id", self.owner.get("telegram_chat_id", ""))
        self.notes = self.field(5, "Примечание", self.owner.get("notes", ""))
        ttk.Label(self.body, text="Контакты хранятся только в локальной базе").grid(
            row=6, column=0, columnspan=2, sticky="w", pady=8
        )
        ttk.Button(self.body, text="Сохранить", style="Accent.TButton", command=self.save).grid(
            row=7, column=1, sticky="e", pady=6
        )

    def save(self):
        try:
            self.db.save_owner(
                self.full_name.get(), self.phone.get(), self.email.get(), self.telegram.get(),
                self.notes.get(), self.owner.get("id"),
                telegram_chat_id=self.telegram_chat_id.get(),
            )
            self.parent.reload_properties()
            self.parent.refresh_all()
            self.destroy()
        except Exception as exc:
            messagebox.showerror("Собственник", str(exc), parent=self)


class OwnerAssignmentDialog(Modal):
    def __init__(self, parent, db):
        super().__init__(parent, "Назначение объектов собственнику")
        self.parent = parent
        self.db = db
        self.properties = db.list_properties(active_only=True)
        ttk.Label(self.body, text="Собственник").grid(row=0, column=0, sticky="w", pady=6)
        self.owner = tk.StringVar(value=parent.selected_owner() or "")
        ttk.Combobox(self.body, textvariable=self.owner, values=db.list_owners(), width=38).grid(
            row=0, column=1, sticky="ew", pady=6
        )
        ttk.Label(self.body, text="Выберите один или несколько объектов").grid(
            row=1, column=0, columnspan=2, sticky="w", pady=6
        )
        self.listbox = tk.Listbox(self.body, selectmode="extended", width=58, height=14,
                                  font=("Segoe UI", 10), relief="flat", bg="#FFFFFF")
        self.listbox.grid(row=2, column=0, columnspan=2, sticky="nsew")
        for prop in self.properties:
            suffix = f" — {prop['owner_name']}" if prop["owner_name"] else ""
            self.listbox.insert("end", f"{prop['name']}{suffix}")
        ttk.Button(self.body, text="Сохранить", command=self.save).grid(
            row=3, column=1, sticky="e", pady=10
        )

    def save(self):
        try:
            selected = self.listbox.curselection()
            if not selected:
                raise ValueError("Выберите объекты")
            self.db.assign_owner([self.properties[index]["id"] for index in selected], self.owner.get())
            self.parent.reload_properties()
            self.parent.refresh_all()
            self.destroy()
        except Exception as exc:
            messagebox.showerror("Собственник", str(exc), parent=self)


class PropertyDialog(Modal):
    def __init__(self, parent, db, prop):
        super().__init__(parent, "Настройки отчёта собственнику")
        self.db = db
        self.prop = prop
        self.owner = self.field(0, "Собственник", prop["owner_name"])
        self.short_name = self.field(1, "Короткое название", prop["short_name"])
        self.manager = self.field(2, "Управление, %", prop["manager_percent"])
        self.owner_percent = self.field(3, "Собственнику, %", prop["owner_percent"])
        self.recurring = self.field(4, "Ежемесячная доплата/удержание", prop["monthly_owner_adjustment"])
        self.comment = self.field(5, "Комментарий к корректировке", prop["monthly_adjustment_comment"])
        ttk.Button(self.body, text="Сохранить", command=self.save).grid(row=6, column=1, sticky="e", pady=8)

    def save(self):
        try:
            self.db.save_property_settings(
                self.prop["id"], self.owner.get(), self.manager.get(), self.owner_percent.get(),
                self.recurring.get().replace(",", "."), self.comment.get(), self.short_name.get(),
            )
            self.destroy()
        except Exception as exc:
            messagebox.showerror("Объект", str(exc), parent=self)


class BookingDialog(Modal):
    def __init__(self, parent, db, booking):
        super().__init__(parent, f"Бронь {booking['id']} — локальное редактирование")
        self.parent = parent
        self.db = db
        self.initial = dict(booking)
        self._updating = False
        self.body.columnconfigure(0, weight=1)
        self.body.columnconfigure(1, weight=1)

        ttk.Label(
            self.body, text="Изменения сохраняются только локально и не отправляются на сайт.",
            wraplength=680,
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 8))

        basic = ttk.LabelFrame(self.body, text="Основное", padding=10)
        basic.grid(row=1, column=0, sticky="nsew", padx=(0, 6), pady=4)
        finance = ttk.LabelFrame(self.body, text="Стоимость и комиссия", padding=10)
        finance.grid(row=1, column=1, sticky="nsew", padx=(6, 0), pady=4)
        guest = ttk.LabelFrame(self.body, text="Гость, источник и отметки", padding=10)
        guest.grid(row=2, column=0, sticky="nsew", padx=(0, 6), pady=4)
        advances = ttk.LabelFrame(self.body, text="Аванс и залог", padding=10)
        advances.grid(row=2, column=1, sticky="nsew", padx=(6, 0), pady=4)

        self.properties = db.list_properties(active_only=True)
        if self.initial["property_id"] not in {p["id"] for p in self.properties}:
            current = db.get_property(self.initial["property_id"])
            if current:
                self.properties.append(current)
        ttk.Label(basic, text="Объект").grid(row=0, column=0, sticky="w", pady=4)
        self.property = tk.StringVar(value=self.initial["property_name"])
        ttk.Combobox(
            basic, textvariable=self.property, state="readonly",
            values=[p["name"] for p in self.properties], width=28,
        ).grid(row=0, column=1, sticky="ew", pady=4)
        basic.columnconfigure(1, weight=1)

        self.checkin = tk.StringVar(value=self.initial["checkin"])
        self.checkout = tk.StringVar(value=self.initial["checkout"])
        ttk.Label(basic, text="Заезд").grid(row=1, column=0, sticky="w", pady=4)
        DateEntry(basic, self.checkin).grid(row=1, column=1, sticky="w", pady=4)
        ttk.Label(basic, text="Выезд").grid(row=2, column=0, sticky="w", pady=4)
        DateEntry(basic, self.checkout).grid(row=2, column=1, sticky="w", pady=4)
        self.date_nights_var = tk.StringVar()
        ttk.Label(basic, textvariable=self.date_nights_var).grid(
            row=3, column=0, columnspan=2, sticky="w", pady=4
        )
        ttk.Label(basic, text="Статус").grid(row=4, column=0, sticky="w", pady=4)
        self.status = tk.StringVar(value=self.initial["status"] or "booked")
        self.status_box = ttk.Combobox(
            basic, textvariable=self.status,
            values=("booked", "active", "completed", "finished", "canceled"), width=25,
        )
        self.status_box.grid(row=4, column=1, sticky="ew", pady=4)
        self.responsible = self._field(
            basic, 5, "Ответственный", self.initial["responsible"]
        )

        self.additional = self.initial["additional_amount"]
        self.additional_var = tk.StringVar(value=f"{self.additional:.2f}")
        lodging = self.initial["gross_amount"] - self.additional
        checkin_date = date.fromisoformat(self.initial["checkin"])
        checkout_date = date.fromisoformat(self.initial["checkout"])
        date_nights = max(0, (checkout_date - checkin_date).days)
        initial_nights = (
            self.initial["actual_nights"]
            if self.initial["actual_nights"] is not None else date_nights
        )
        price = lodging / initial_nights if initial_nights else lodging
        self.actual_nights = self._field(
            finance, 0, "Фактические сутки", initial_nights
        )
        self.price = self._field(finance, 1, "Цена за сутки", f"{price:.2f}")
        self.lodging = self._field(finance, 2, "Стоимость проживания", f"{lodging:.2f}")
        self.additional_amount = self._field(
            finance, 3, "Допуслуги (внутри суммы)", f"{self.additional:.2f}"
        )
        self.gross = self._field(
            finance, 4, "Сумма брони с допуслугами", f"{self.initial['gross_amount']:.2f}"
        )
        self.commission = self._field(
            finance, 5, "Комиссия площадки", f"{self.initial['platform_commission']:.2f}"
        )
        self.net = self._field(
            finance, 6, "Доход без комиссии", f"{self.initial['net_amount']:.2f}"
        )
        ttk.Label(finance, text="Причина корректировки").grid(row=7, column=0, sticky="w", pady=4)
        self.correction_reason = tk.StringVar(value=self.initial["correction_reason"] or "")
        ttk.Combobox(
            finance, textvariable=self.correction_reason,
            values=("", "незаезд", "ранний выезд", "частичный возврат", "другое"), width=25,
        ).grid(row=7, column=1, sticky="ew", pady=4)

        self.guest_name = self._field(guest, 0, "Гость", self.initial["guest_name"])
        self.guest_phone = self._field(guest, 1, "Телефон гостя", self.initial["guest_phone"])
        self.source = self._field(guest, 2, "Источник", self.initial["source"])
        self.manager = self._field(guest, 3, "Менеджер", self.initial["manager"])
        self.notes = self._field(guest, 4, "Примечание", self.initial["notes"])

        self.expected_advance = self._field(
            advances, 0, "Ожидаемый аванс", f"{self.initial['expected_advance_amount']:.2f}"
        )
        self.initial_advance_date = (
            self.initial["expected_advance_date"] or self.initial["checkin"]
        )
        self.expected_advance_date = tk.StringVar(value=self.initial_advance_date)
        ttk.Label(advances, text="Ожидаемая дата аванса").grid(row=1, column=0, sticky="w", pady=4)
        DateEntry(advances, self.expected_advance_date).grid(row=1, column=1, sticky="w", pady=4)
        self.deposit = self._field(
            advances, 2, "Залог (не доход)", f"{self.initial['deposit_amount']:.2f}"
        )

        self._update_date_nights()
        self.price.trace_add("write", lambda *args: self._recalculate("price"))
        self.lodging.trace_add("write", lambda *args: self._recalculate("lodging"))
        self.actual_nights.trace_add("write", lambda *args: self._recalculate("nights"))
        self.additional_amount.trace_add("write", lambda *args: self._recalculate("additional"))
        self.gross.trace_add("write", lambda *args: self._recalculate("gross"))
        self.commission.trace_add("write", lambda *args: self._recalculate("commission"))
        self.net.trace_add("write", lambda *args: self._recalculate("net"))
        self.checkin.trace_add("write", lambda *args: self._update_date_nights())
        self.checkout.trace_add("write", lambda *args: self._update_date_nights())

        buttons = ttk.Frame(self.body)
        buttons.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        ttk.Button(
            buttons, text="Сбросить правки к сайту", command=self.reset_to_site
        ).pack(side="left")
        ttk.Button(
            buttons, text="Отмена", command=self.destroy
        ).pack(side="right", padx=(6, 0))
        ttk.Button(
            buttons, text="Сохранить", style="Accent.TButton", command=self.save
        ).pack(side="right")

    def _field(self, frame, row, label, value):
        ttk.Label(frame, text=label).grid(row=row, column=0, sticky="w", padx=(0, 8), pady=4)
        variable = tk.StringVar(value=str(value or ""))
        ttk.Entry(frame, textvariable=variable, width=26).grid(
            row=row, column=1, sticky="ew", pady=4
        )
        frame.columnconfigure(1, weight=1)
        return variable

    @staticmethod
    def _number(variable):
        text = variable.get().strip().replace(" ", "").replace(",", ".")
        return float(text) if text else 0.0

    def _update_date_nights(self):
        try:
            days = (
                date.fromisoformat(self.checkout.get()) - date.fromisoformat(self.checkin.get())
            ).days
            self.date_nights_var.set(f"Между датами суток: {days}" if days >= 0 else "Проверьте даты заезда и выезда")
        except ValueError:
            self.date_nights_var.set("Введите даты в формате ГГГГ-ММ-ДД")

    def _recalculate(self, source):
        if self._updating:
            return
        try:
            self._updating = True
            nights = self._number(self.actual_nights)
            price = self._number(self.price)
            lodging = self._number(self.lodging)
            additional = self._number(self.additional_amount)
            gross = self._number(self.gross)
            commission = self._number(self.commission)
            net = self._number(self.net)
            if source in ("price", "nights"):
                lodging = price * nights
            elif source == "lodging":
                price = lodging / nights if nights else 0
            elif source == "additional":
                pass
            elif source == "gross":
                lodging = gross - additional
                price = lodging / nights if nights else 0
            gross = lodging + additional
            if source == "net":
                commission = gross - net
            else:
                net = gross - commission
            self.lodging.set(f"{lodging:.2f}")
            self.price.set(f"{price:.2f}")
            self.gross.set(f"{gross:.2f}")
            self.commission.set(f"{commission:.2f}")
            self.net.set(f"{net:.2f}")
        except ValueError:
            pass
        finally:
            self._updating = False

    def save(self):
        try:
            checkin = date.fromisoformat(self.checkin.get().strip())
            checkout = date.fromisoformat(self.checkout.get().strip())
            date_nights = (checkout - checkin).days
            if date_nights < 0:
                raise ValueError("Дата выезда не может быть раньше даты заезда")
            actual_nights = int(self._number(self.actual_nights))
            if actual_nights < 0:
                raise ValueError("Фактические сутки не могут быть отрицательными")
            lodging = money(self._number(self.lodging))
            additional = money(self._number(self.additional_amount))
            commission = money(self._number(self.commission))
            gross = money(lodging + additional)
            net = money(gross - commission)
            property_name = self.property.get()
            prop = next(p for p in self.properties if p["name"] == property_name)
            initial_actual = (
                self.initial["actual_nights"]
                if self.initial["actual_nights"] is not None else (date.fromisoformat(self.initial["checkout"]) - date.fromisoformat(self.initial["checkin"])).days
            )
            values = {
                "property_id": prop["id"], "status": self.status.get(),
                "checkin": checkin.isoformat(), "checkout": checkout.isoformat(),
                "nights": date_nights,
                "actual_nights": self.initial["actual_nights"] if actual_nights == initial_actual else actual_nights,
                "gross_amount": gross, "additional_amount": additional,
                "platform_commission": commission, "net_amount": net,
                "source": self.source.get(), "guest_name": self.guest_name.get(),
                "guest_phone": self.guest_phone.get(), "manager": self.manager.get(),
                "notes": self.notes.get(), "responsible": self.responsible.get(),
                "correction_reason": self.correction_reason.get(),
                "expected_advance_amount": money(self._number(self.expected_advance)),
                "expected_advance_date": self.expected_advance_date.get().strip() or None,
                "deposit_amount": money(self._number(self.deposit)),
            }
            original = dict(self.initial)
            original["expected_advance_date"] = self.initial_advance_date
            original["correction_reason"] = original.get("correction_reason") or ""
            changes = {}
            for field, value in values.items():
                old = original.get(field)
                if field in BOOKING_MONEY_FIELDS and old is not None and money(old) == money(value):
                    continue
                if field in BOOKING_MONEY_FIELDS and old is None and money(value) == 0:
                    continue
                if field == "actual_nights" and value == original.get(field):
                    continue
                if field not in BOOKING_MONEY_FIELDS and field != "actual_nights" and value == old:
                    continue
                changes[field] = value
            self.db.update_booking_local(self.initial["id"], changes)
            self.parent.refresh_all()
            self.destroy()
        except Exception as exc:
            messagebox.showerror("Бронь", str(exc), parent=self)

    def reset_to_site(self):
        if not messagebox.askyesno(
            "Сброс правок", "Вернуть значения с сайта? Ручные правки брони будут сброшены.",
            parent=self,
        ):
            return
        try:
            self.db.reset_booking_to_site(self.initial["id"])
            self.parent.refresh_all()
            self.destroy()
        except Exception as exc:
            messagebox.showerror("Бронь", str(exc), parent=self)


class AdjustmentDialog(Modal):
    def __init__(self, parent, db, property_id, month):
        super().__init__(parent, "Корректировка отчёта")
        self.db = db
        self.property_id = property_id
        self.month = month
        self.amount = self.field(0, "Сумма (+ или −)")
        self.comment = self.field(1, "Комментарий")
        ttk.Button(self.body, text="Сохранить", command=self.save).grid(row=2, column=1, sticky="e", pady=8)

    def save(self):
        try:
            amount = float(self.amount.get().replace(" ", "").replace(",", "."))
            self.db.add_adjustment(self.property_id, self.month, amount, self.comment.get())
            self.destroy()
        except Exception as exc:
            messagebox.showerror("Корректировка", str(exc), parent=self)


def main():
    app = App()
    app.mainloop()


if __name__ == "__main__":
    main()
