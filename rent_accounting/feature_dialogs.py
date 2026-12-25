from datetime import date
import os
from pathlib import Path
import tkinter as tk
from tkinter import messagebox, ttk

from .db import money
from .services.backup import create_backup, list_backups
from .services.delivery import save_sending_settings, send_report


class FeatureModal(tk.Toplevel):
    def __init__(self, parent, title):
        super().__init__(parent)
        self.parent = parent
        self.db = parent.db
        self.title(title)
        self.transient(parent)
        self.previous_grab = self.grab_current()
        if self.previous_grab:
            self.previous_grab.grab_release()
        self.grab_set()
        self.body = ttk.Frame(self, padding=14)
        self.body.pack(fill="both", expand=True)

    def field(self, row, label, value=""):
        ttk.Label(self.body, text=label).grid(row=row, column=0, sticky="w", padx=(0, 8), pady=5)
        variable = tk.StringVar(value=str(value))
        ttk.Entry(self.body, textvariable=variable, width=42).grid(row=row, column=1, sticky="ew", pady=5)
        return variable

    def destroy(self):
        previous = self.previous_grab
        super().destroy()
        try:
            if previous and previous.winfo_exists():
                previous.grab_set()
        except tk.TclError:
            pass


class ReportPreviewDialog(FeatureModal):
    def __init__(self, parent, data, on_export):
        super().__init__(parent, "Предпросмотр отчёта")
        self.geometry("1100x650")
        summary = (
            f"{data['property']['name']} · {data['start']} — {data['end']}\n"
            f"Ночей: {data['nights']} · Доход без комиссии: {data['income']:.2f} ₽ · "
            f"Расходы: {data['expense_total']:.2f} ₽ · Собственнику: {data['owner_total']:.2f} ₽"
        )
        ttk.Label(self.body, text=summary, font=("Segoe UI Semibold", 11), wraplength=1000).pack(anchor="w", pady=6)
        columns = ("id", "dates", "property", "guest", "nights", "gross", "commission", "net")
        tree = ttk.Treeview(self.body, columns=columns, show="headings")
        for key, title, width in zip(columns, ("ID", "Период", "Объект", "Гость", "Ночей", "Сумма", "Комиссия", "Без комиссии"),
                                     (90, 150, 180, 170, 60, 100, 100, 110)):
            tree.heading(key, text=title)
            tree.column(key, width=width)
        tree.pack(fill="both", expand=True)
        for item in data["bookings"]:
            tree.insert("", "end", values=(
                item["id"], f"{item['checkin']} — {item['checkout']}", item["property_name"],
                item["guest_name"], item["effective_nights"], item["gross_amount"],
                item["platform_commission"], item["net_amount"],
            ))
        ttk.Button(self.body, text="Сформировать Excel", style="Accent.TButton",
                   command=on_export).pack(anchor="e", pady=8)


class ExpenseTemplateDialog(FeatureModal):
    def __init__(self, parent):
        super().__init__(parent, "Шаблон расхода")
        self.name = self.field(0, "Название")
        self.category = self.field(1, "Категория")
        self.amount = self.field(2, "Сумма")
        self.comment = self.field(3, "Комментарий")
        ttk.Button(self.body, text="Сохранить", command=self.save).grid(row=4, column=1, sticky="e", pady=8)

    def save(self):
        try:
            amount = money(float(self.amount.get().replace(" ", "").replace(",", ".") or 0))
            if not self.name.get().strip() or not self.category.get().strip():
                raise ValueError("Укажите название и категорию")
            with self.db.connect() as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO expense_templates(name, category, amount, comment) VALUES (?, ?, ?, ?)",
                    (self.name.get().strip(), self.category.get().strip(), amount, self.comment.get().strip()),
                )
            self.parent.refresh_all()
            self.destroy()
        except Exception as exc:
            messagebox.showerror("Шаблон расхода", str(exc), parent=self)


class SharedExpenseDialog(FeatureModal):
    def __init__(self, parent, start, end):
        super().__init__(parent, "Распределение общего расхода")
        self.start, self.end = start, end
        self.properties = self.db.list_properties(active_only=True)
        self.date = self.field(0, "Дата", start)
        self.amount = self.field(1, "Общая сумма")
        self.category = self.field(2, "Категория")
        self.comment = self.field(3, "Комментарий")
        ttk.Label(self.body, text="Способ").grid(row=4, column=0, sticky="w", pady=5)
        self.method = tk.StringVar(value="Поровну")
        ttk.Combobox(self.body, textvariable=self.method, state="readonly",
                     values=("Поровну", "Пропорционально доходу"), width=39).grid(row=4, column=1, pady=5)
        ttk.Label(self.body, text="Объекты").grid(row=5, column=0, sticky="nw", pady=5)
        self.listbox = tk.Listbox(self.body, selectmode="extended", width=50, height=12)
        self.listbox.grid(row=5, column=1, pady=5)
        for prop in self.properties:
            self.listbox.insert("end", prop["name"])
        ttk.Button(self.body, text="Распределить", style="Accent.TButton", command=self.save).grid(
            row=6, column=1, sticky="e", pady=8
        )

    def save(self):
        try:
            selected = self.listbox.curselection()
            if not selected:
                raise ValueError("Выберите объекты")
            props = [self.properties[index] for index in selected]
            total = money(float(self.amount.get().replace(" ", "").replace(",", ".")))
            if total <= 0:
                raise ValueError("Сумма должна быть больше нуля")
            if self.method.get() == "Поровну":
                shares = [money(total / len(props)) for _ in props]
            else:
                incomes = [max(self.db.report_data(prop["id"], start=self.start, end=self.end)["income"], 0)
                           for prop in props]
                income_total = sum(incomes)
                shares = [money(total * income / income_total) if income_total else money(total / len(props))
                          for income in incomes]
            shares[-1] = money(total - sum(shares[:-1]))
            for prop, share in zip(props, shares):
                self.db.add_expense(
                    prop["id"], self.date.get(), share, self.category.get(),
                    f"{self.comment.get()} · общий расход: {total} ₽ ({self.method.get()})",
                )
            self.parent.refresh_all()
            self.destroy()
        except Exception as exc:
            messagebox.showerror("Общий расход", str(exc), parent=self)


class SendingSettingsDialog(FeatureModal):
    def __init__(self, parent):
        super().__init__(parent, "Настройка отправки отчётов")
        self.host = self.field(0, "SMTP-сервер")
        self.port = self.field(1, "SMTP-порт", "465")
        self.username = self.field(2, "Почта отправителя")
        self.password = self.field(3, "Пароль приложения")
        self.telegram = self.field(4, "Токен Telegram-бота")
        ttk.Label(self.body, text="Секреты шифруются средствами Windows. Telegram требует chat_id собственника.",
                  wraplength=440).grid(row=5, column=0, columnspan=2, pady=8)
        ttk.Button(self.body, text="Сохранить", command=self.save).grid(row=6, column=1, sticky="e")

    def save(self):
        try:
            from .app import ROOT
            save_sending_settings(
                ROOT, self.host.get(), self.port.get(), self.username.get(),
                self.password.get(), self.telegram.get(),
            )
            self.destroy()
        except Exception as exc:
            messagebox.showerror("Отправка", str(exc), parent=self)


class DeliveryDialog(FeatureModal):
    def __init__(self, parent, closure_id, owner):
        super().__init__(parent, "Отправка отчёта")
        self.closure_id = closure_id
        self.owner = owner
        ttk.Label(self.body, text="Канал").grid(row=0, column=0, sticky="w", pady=5)
        self.channel = tk.StringVar(value="email" if owner.get("email") else "telegram")
        channel_box = ttk.Combobox(self.body, textvariable=self.channel, state="readonly",
                                   values=("email", "telegram"), width=39)
        channel_box.grid(row=0, column=1, pady=5)
        channel_box.bind("<<ComboboxSelected>>", lambda event: self.update_recipient())
        self.recipient = self.field(1, "Получатель")
        self.text = self.field(2, "Комментарий", "Отчёт по аренде из локальной базы")
        self.update_recipient()
        ttk.Button(self.body, text="Отправить с подтверждением", style="Accent.TButton",
                   command=self.send).grid(row=3, column=1, sticky="e", pady=8)

    def update_recipient(self):
        value = self.owner.get("email", "") if self.channel.get() == "email" else self.owner.get("telegram_chat_id", "")
        self.recipient.set(value)

    def send(self):
        if not self.recipient.get().strip():
            messagebox.showerror("Отправка", "Укажите получателя", parent=self)
            return
        if not messagebox.askyesno("Подтверждение", f"Отправить отчёт через {self.channel.get()}:\n{self.recipient.get()}?", parent=self):
            return
        try:
            send_report(self.db, self.closure_id, self.channel.get(), self.recipient.get().strip(), self.text.get())
            messagebox.showinfo("Отправка", "Отчёт отправлен и записан в журнал", parent=self)
            self.parent.refresh_all()
            self.destroy()
        except Exception as exc:
            messagebox.showerror("Отправка", f"Ошибка записана в журнал:\n{exc}", parent=self)


class BackupManagerDialog(FeatureModal):
    def __init__(self, parent):
        super().__init__(parent, "Резервные копии")
        self.geometry("820x460")
        self.backups = []
        buttons = ttk.Frame(self.body)
        buttons.pack(fill="x", pady=(0, 8))
        ttk.Button(buttons, text="Создать копию сейчас", command=self.create).pack(side="left")
        ttk.Button(buttons, text="Восстановить выбранную", style="Accent.TButton",
                   command=self.restore).pack(side="left", padx=6)
        ttk.Button(buttons, text="Открыть папку", command=self.open_folder).pack(side="left")
        self.tree = ttk.Treeview(self.body, columns=("name", "created", "size"), show="headings")
        for key, title, width in (("name", "Файл", 360), ("created", "Создана", 220), ("size", "Размер", 120)):
            self.tree.heading(key, text=title)
            self.tree.column(key, width=width, anchor="w")
        self.tree.pack(fill="both", expand=True)
        self.refresh()

    def refresh(self):
        self.tree.delete(*self.tree.get_children())
        self.backups = list_backups(self.db.path)
        for index, item in enumerate(self.backups):
            self.tree.insert("", "end", iid=str(index), values=(
                item["name"], item["created"].strftime("%d.%m.%Y %H:%M:%S"),
                f"{item['size'] / 1024 / 1024:.2f} МБ",
            ))

    def create(self):
        path = create_backup(self.db.path)
        self.refresh()
        messagebox.showinfo("Резервная копия", f"Создана и проверена:\n{path}", parent=self)

    def restore(self):
        selected = self.tree.selection()
        if not selected:
            messagebox.showinfo("Восстановление", "Выберите копию", parent=self)
            return
        item = self.backups[int(selected[0])]
        if self.parent.sync_running:
            messagebox.showerror("Восстановление", "Дождитесь завершения синхронизации", parent=self)
            return
        if not messagebox.askyesno(
            "Восстановление",
            f"Восстановить базу из {item['name']}?\nПеред этим будет создана страховочная копия текущей базы.",
            parent=self,
        ):
            return
        try:
            self.parent.restore_selected_backup(item["path"])
            messagebox.showinfo("Восстановление", "База восстановлена и проверена", parent=self)
            self.destroy()
        except Exception as exc:
            messagebox.showerror("Восстановление", str(exc), parent=self)

    def open_folder(self):
        os.startfile(Path(self.db.path).parent / "backups")


class RulesDialog(FeatureModal):
    def __init__(self, parent):
        super().__init__(parent, "Правила контроля и комиссии")
        self.geometry("900x600")
        self.notebook = ttk.Notebook(self.body)
        self.notebook.pack(fill="both", expand=True)
        self.commission_tab = ttk.Frame(self.notebook, padding=10)
        self.control_tab = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(self.commission_tab, text="Комиссии площадок")
        self.notebook.add(self.control_tab, text="Правила контроля")
        self.build_commission_tab()
        self.build_control_tab()

    def build_commission_tab(self):
        self.commission_tree = ttk.Treeview(
            self.commission_tab, columns=("id", "source", "min", "max", "enabled"), show="headings"
        )
        for key, title, width in (("id", "ID", 45), ("source", "Источник", 220),
                                  ("min", "Мин. %", 90), ("max", "Макс. %", 90), ("enabled", "Включено", 100)):
            self.commission_tree.heading(key, text=title)
            self.commission_tree.column(key, width=width, anchor="w")
        self.commission_tree.pack(fill="both", expand=True)
        self.commission_tree.bind("<<TreeviewSelect>>", lambda event: self.load_commission())
        form = ttk.Frame(self.commission_tab)
        form.pack(fill="x", pady=10)
        self.rule_id = None
        self.rule_source = tk.StringVar()
        self.rule_min = tk.StringVar()
        self.rule_max = tk.StringVar()
        self.rule_enabled = tk.BooleanVar(value=True)
        for column, label, variable in ((0, "Источник", self.rule_source), (1, "Мин. %", self.rule_min),
                                        (2, "Макс. %", self.rule_max)):
            ttk.Label(form, text=label).grid(row=0, column=column, sticky="w")
            ttk.Entry(form, textvariable=variable, width=24 if column == 0 else 12).grid(row=1, column=column, padx=5)
        ttk.Checkbutton(form, text="Включено", variable=self.rule_enabled).grid(row=1, column=3)
        ttk.Button(form, text="Новое", command=self.new_commission).grid(row=1, column=4, padx=5)
        ttk.Button(form, text="Сохранить", style="Accent.TButton", command=self.save_commission).grid(row=1, column=5)
        ttk.Button(form, text="Удалить", command=self.delete_commission).grid(row=1, column=6, padx=5)
        self.refresh_commission()

    def refresh_commission(self):
        self.commission_tree.delete(*self.commission_tree.get_children())
        with self.db.connect() as conn:
            rows = conn.execute("SELECT * FROM commission_rules ORDER BY source").fetchall()
        for row in rows:
            self.commission_tree.insert("", "end", iid=str(row["id"]), values=(
                row["id"], row["source"], row["min_percent"], row["max_percent"],
                "Да" if row["enabled"] else "Нет",
            ))

    def load_commission(self):
        selected = self.commission_tree.selection()
        if not selected:
            return
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM commission_rules WHERE id = ?", (int(selected[0]),)).fetchone()
        self.rule_id = row["id"]
        self.rule_source.set(row["source"])
        self.rule_min.set(str(row["min_percent"]))
        self.rule_max.set(str(row["max_percent"]))
        self.rule_enabled.set(bool(row["enabled"]))

    def new_commission(self):
        self.rule_id = None
        self.rule_source.set("")
        self.rule_min.set("1")
        self.rule_max.set("30")
        self.rule_enabled.set(True)

    def save_commission(self):
        try:
            minimum = float(self.rule_min.get().replace(",", "."))
            maximum = float(self.rule_max.get().replace(",", "."))
            if not self.rule_source.get().strip() or minimum < 0 or maximum < minimum:
                raise ValueError("Проверьте источник и проценты")
            with self.db.connect() as conn:
                if self.rule_id:
                    conn.execute(
                        """UPDATE commission_rules SET source = ?, min_percent = ?, max_percent = ?, enabled = ?
                           WHERE id = ?""",
                        (self.rule_source.get().strip(), minimum, maximum, int(self.rule_enabled.get()), self.rule_id),
                    )
                else:
                    conn.execute(
                        "INSERT INTO commission_rules(source, min_percent, max_percent, enabled) VALUES (?, ?, ?, ?)",
                        (self.rule_source.get().strip(), minimum, maximum, int(self.rule_enabled.get())),
                    )
            self.refresh_commission()
            self.parent.refresh_all()
        except Exception as exc:
            messagebox.showerror("Правило комиссии", str(exc), parent=self)

    def delete_commission(self):
        if not self.rule_id:
            return
        if messagebox.askyesno("Удаление правила", "Удалить правило комиссии?", parent=self):
            with self.db.connect() as conn:
                conn.execute("DELETE FROM commission_rules WHERE id = ?", (self.rule_id,))
            self.new_commission()
            self.refresh_commission()
            self.parent.refresh_all()

    def build_control_tab(self):
        self.control_tree = ttk.Treeview(
            self.control_tab, columns=("code", "title", "enabled"), show="headings"
        )
        for key, title, width in (("code", "Код", 230), ("title", "Проверка", 400), ("enabled", "Включено", 100)):
            self.control_tree.heading(key, text=title)
            self.control_tree.column(key, width=width, anchor="w")
        self.control_tree.pack(fill="both", expand=True)
        ttk.Button(self.control_tab, text="Включить / выключить выбранное",
                   command=self.toggle_control).pack(anchor="e", pady=10)
        self.refresh_control()

    def refresh_control(self):
        self.control_tree.delete(*self.control_tree.get_children())
        with self.db.connect() as conn:
            rows = conn.execute("SELECT * FROM control_rules ORDER BY title").fetchall()
        for row in rows:
            self.control_tree.insert("", "end", iid=row["code"], values=(
                row["code"], row["title"], "Да" if row["enabled"] else "Нет",
            ))

    def toggle_control(self):
        selected = self.control_tree.selection()
        if not selected:
            return
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE control_rules SET enabled = 1 - enabled WHERE code = ?", (selected[0],)
            )
        self.refresh_control()
        self.parent.refresh_all()
