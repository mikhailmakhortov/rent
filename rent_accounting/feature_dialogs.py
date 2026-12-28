from datetime import datetime
import os
from pathlib import Path
import tkinter as tk
from tkinter import messagebox, ttk

from .db import money
from .services.backup import create_backup, list_backups
from .services.delivery import save_sending_settings, send_report
from .services.custom_rules import FIELDS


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
        self.after_idle(self.fit_to_screen)

    def fit_to_screen(self):
        self.update_idletasks()
        screen_width = self.winfo_screenwidth()
        screen_height = self.winfo_screenheight()
        width = min(max(self.winfo_width(), self.winfo_reqwidth()), screen_width - 40)
        height = min(max(self.winfo_height(), self.winfo_reqheight()), screen_height - 80)
        width = max(420, width)
        height = max(300, height)
        x = max(0, (screen_width - width) // 2)
        y = max(0, (screen_height - height) // 2)
        self.geometry(f"{width}x{height}+{x}+{y}")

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
        self.geometry("1100x760")
        self.minsize(1000, 700)
        self.notebook = ttk.Notebook(self.body)
        self.notebook.pack(fill="both", expand=True)
        self.commission_tab = ttk.Frame(self.notebook, padding=10)
        self.control_tab = ttk.Frame(self.notebook, padding=10)
        self.custom_tab = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(self.commission_tab, text="Комиссии площадок")
        self.notebook.add(self.control_tab, text="Правила контроля")
        self.notebook.add(self.custom_tab, text="Мои правила")
        self.build_commission_tab()
        self.build_control_tab()
        self.build_custom_tab()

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

    def build_custom_tab(self):
        self.custom_tree = ttk.Treeview(
            self.custom_tab,
            columns=("id", "name", "scope", "field", "operator", "threshold", "enabled"),
            show="headings",
        )
        for key, title, width in (("id", "ID", 40), ("name", "Название", 190), ("scope", "Записи", 90),
                                  ("field", "Поле", 150), ("operator", "Условие", 80),
                                  ("threshold", "Порог", 90), ("enabled", "Включено", 80)):
            self.custom_tree.heading(key, text=title)
            self.custom_tree.column(key, width=width, anchor="w")
        self.custom_tree.configure(height=12)
        self.custom_tree.pack(fill="both", expand=True)
        self.custom_tree.bind("<<TreeviewSelect>>", lambda event: self.load_custom_rule())
        form = ttk.Frame(self.custom_tab)
        form.pack(fill="x", pady=8)
        self.custom_id = None
        self.custom_name = tk.StringVar()
        self.custom_scope = tk.StringVar(value="booking")
        self.custom_field = tk.StringVar(value="gross_amount")
        self.custom_operator = tk.StringVar(value=">")
        self.custom_threshold = tk.StringVar()
        self.custom_source = tk.StringVar()
        self.custom_property = tk.StringVar(value="Все объекты")
        self.custom_message = tk.StringVar()
        for column in range(4):
            form.columnconfigure(column, weight=1)
        entries = (
            (0, 0, "Название", self.custom_name),
            (0, 1, "Поле", self.custom_field),
            (0, 3, "Порог", self.custom_threshold),
            (1, 1, "Источник (необязательно)", self.custom_source),
        )
        for row, column, label, variable in entries:
            ttk.Label(form, text=label).grid(row=row * 2, column=column, sticky="w", padx=4)
            if label == "Поле":
                self.custom_field_box = ttk.Combobox(
                    form, textvariable=variable, state="readonly",
                    values=sorted(set(FIELDS["booking"] + FIELDS["payment"])),
                )
                self.custom_field_box.grid(row=row * 2 + 1, column=column, sticky="ew", padx=4)
            else:
                ttk.Entry(form, textvariable=variable).grid(row=row * 2 + 1, column=column, sticky="ew", padx=4)
        ttk.Label(form, text="Условие").grid(row=0, column=2, sticky="w", padx=4)
        ttk.Combobox(form, textvariable=self.custom_operator, state="readonly",
                     values=(">", ">=", "<", "<=", "=", "empty", "not_empty")).grid(
            row=1, column=2, sticky="ew", padx=4
        )
        ttk.Label(form, text="Тип записей").grid(row=2, column=0, sticky="w", padx=4)
        scope_box = ttk.Combobox(form, textvariable=self.custom_scope, state="readonly", values=("booking", "payment"))
        scope_box.grid(row=3, column=0, sticky="ew", padx=4)
        scope_box.bind("<<ComboboxSelected>>", lambda event: self.update_custom_fields())
        ttk.Label(form, text="Объект").grid(row=2, column=2, sticky="w", padx=4)
        self.custom_property_box = ttk.Combobox(form, textvariable=self.custom_property, state="readonly")
        self.custom_property_box.grid(row=3, column=2, sticky="ew", padx=4)
        ttk.Label(form, text="Текст предупреждения").grid(row=4, column=0, sticky="w", padx=4)
        ttk.Entry(form, textvariable=self.custom_message).grid(
            row=5, column=0, columnspan=4, sticky="ew", padx=4
        )
        buttons = ttk.Frame(self.custom_tab)
        buttons.pack(fill="x")
        ttk.Button(buttons, text="Новое", command=self.new_custom_rule).pack(side="left")
        ttk.Button(buttons, text="Сохранить", style="Accent.TButton", command=self.save_custom_rule).pack(side="left", padx=6)
        ttk.Button(buttons, text="Включить / выключить", command=self.toggle_custom_rule).pack(side="left")
        ttk.Button(buttons, text="Удалить", command=self.delete_custom_rule).pack(side="left", padx=6)
        self.refresh_custom_rules()

    def refresh_custom_rules(self):
        self.custom_tree.delete(*self.custom_tree.get_children())
        properties = self.db.list_properties(active_only=True)
        self.custom_property_box["values"] = ["Все объекты"] + [x["name"] for x in properties]
        with self.db.connect() as conn:
            rows = conn.execute("SELECT * FROM custom_rules ORDER BY name").fetchall()
        for row in rows:
            self.custom_tree.insert("", "end", iid=str(row["id"]), values=(
                row["id"], row["name"], row["scope_type"], row["field"], row["operator"],
                row["threshold"], "Да" if row["enabled"] else "Нет",
            ))

    def update_custom_fields(self):
        fields = FIELDS[self.custom_scope.get()]
        self.custom_field_box["values"] = fields
        if self.custom_field.get() not in fields:
            self.custom_field.set(fields[0])

    def new_custom_rule(self):
        self.custom_id = None
        for variable in (self.custom_name, self.custom_threshold, self.custom_source, self.custom_message):
            variable.set("")
        self.custom_scope.set("booking")
        self.custom_field.set("gross_amount")
        self.custom_operator.set(">")
        self.custom_property.set("Все объекты")

    def load_custom_rule(self):
        selected = self.custom_tree.selection()
        if not selected:
            return
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM custom_rules WHERE id = ?", (int(selected[0]),)).fetchone()
        self.custom_id = row["id"]
        self.custom_name.set(row["name"])
        self.custom_scope.set(row["scope_type"])
        self.custom_field.set(row["field"])
        self.custom_operator.set(row["operator"])
        self.custom_threshold.set(row["threshold"])
        self.custom_source.set(row["source"])
        self.custom_message.set(row["message"])
        prop = self.db.get_property(row["property_id"]) if row["property_id"] else None
        self.custom_property.set(prop["name"] if prop else "Все объекты")

    def save_custom_rule(self):
        try:
            if not self.custom_name.get().strip() or not self.custom_message.get().strip():
                raise ValueError("Укажите название и текст предупреждения")
            if self.custom_scope.get() not in FIELDS:
                raise ValueError("Выберите тип записей")
            if self.custom_field.get().strip() not in FIELDS[self.custom_scope.get()]:
                raise ValueError("Выберите поле из списка доступных для этого типа записей")
            if self.custom_operator.get() not in (">", ">=", "<", "<=", "=", "empty", "not_empty"):
                raise ValueError("Выберите условие из списка")
            if self.custom_operator.get() not in ("empty", "not_empty"):
                float(self.custom_threshold.get().replace(",", "."))
            property_id = None
            if self.custom_property.get() != "Все объекты":
                property_id = self.db.find_property(self.custom_property.get())["id"]
            values = (
                self.custom_name.get().strip(), self.custom_scope.get(), self.custom_field.get().strip(),
                self.custom_operator.get(), self.custom_threshold.get().strip(), property_id,
                self.custom_source.get().strip(), self.custom_message.get().strip(),
            )
            with self.db.connect() as conn:
                if self.custom_id:
                    conn.execute(
                        """UPDATE custom_rules SET name = ?, scope_type = ?, field = ?, operator = ?,
                           threshold = ?, property_id = ?, source = ?, message = ? WHERE id = ?""",
                        values + (self.custom_id,),
                    )
                else:
                    conn.execute(
                        """INSERT INTO custom_rules(name, scope_type, field, operator, threshold,
                           property_id, source, message) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                        values,
                    )
            self.refresh_custom_rules()
            self.parent.refresh_all()
        except Exception as exc:
            messagebox.showerror("Моё правило", str(exc), parent=self)

    def toggle_custom_rule(self):
        selected = self.custom_tree.selection()
        if selected:
            with self.db.connect() as conn:
                conn.execute("UPDATE custom_rules SET enabled = 1 - enabled WHERE id = ?", (int(selected[0]),))
            self.refresh_custom_rules()
            self.parent.refresh_all()

    def delete_custom_rule(self):
        if self.custom_id and messagebox.askyesno("Удаление", "Удалить пользовательское правило?", parent=self):
            with self.db.connect() as conn:
                conn.execute("DELETE FROM custom_rules WHERE id = ?", (self.custom_id,))
            self.new_custom_rule()
            self.refresh_custom_rules()
            self.parent.refresh_all()


class MassPaymentDialog(FeatureModal):
    def __init__(self, parent, fingerprints):
        super().__init__(parent, "Массовое редактирование платежей")
        self.fingerprints = fingerprints
        ttk.Label(self.body, text=f"Выбрано платежей: {len(fingerprints)}").grid(row=0, column=0, columnspan=2, sticky="w")
        self.invoice = self.field(1, "Новый счёт (необязательно)")
        self.comment = self.field(2, "Новый комментарий (необязательно)")
        ttk.Label(self.body, text="Проведение").grid(row=3, column=0, sticky="w")
        self.reviewed = tk.StringVar(value="Не менять")
        ttk.Combobox(self.body, textvariable=self.reviewed, state="readonly",
                     values=("Не менять", "Проведено", "Не проведено"), width=39).grid(row=3, column=1)
        ttk.Button(self.body, text="Применить", style="Accent.TButton", command=self.save).grid(
            row=4, column=1, sticky="e", pady=8
        )

    def save(self):
        try:
            now = datetime.now().astimezone().isoformat(timespec="seconds")
            with self.db.connect() as conn:
                for fingerprint in self.fingerprints:
                    if self.invoice.get().strip():
                        conn.execute(
                            "UPDATE payments SET invoice_name = ?, edited = 1, edited_at = ? WHERE fingerprint = ?",
                            (self.invoice.get().strip(), now, fingerprint),
                        )
                    if self.comment.get().strip():
                        conn.execute(
                            "UPDATE payments SET comment = ?, edited = 1, edited_at = ? WHERE fingerprint = ?",
                            (self.comment.get().strip(), now, fingerprint),
                        )
                    if self.reviewed.get() != "Не менять":
                        conn.execute(
                            "UPDATE payments SET reviewed = ?, reviewed_at = ? WHERE fingerprint = ?",
                            (int(self.reviewed.get() == "Проведено"), now, fingerprint),
                        )
            self.parent.refresh_all()
            self.destroy()
        except Exception as exc:
            messagebox.showerror("Массовое редактирование", str(exc), parent=self)


class SiteChangePopup(tk.Toplevel):
    def __init__(self, parent, changes, start, end):
        super().__init__(parent)
        self.parent = parent
        self.start = start
        self.end = end
        self.overrideredirect(True)
        self.attributes("-topmost", True)
        self.configure(bg="#CBD5E1")
        card = tk.Frame(self, bg="#FFFFFF", bd=0)
        card.pack(fill="both", expand=True, padx=1, pady=1)
        accent = tk.Frame(card, bg="#2563EB", height=5)
        accent.pack(fill="x")
        header = tk.Frame(card, bg="#FFFFFF")
        header.pack(fill="x", padx=18, pady=(14, 4))
        tk.Label(header, text="Новые данные на сайте", bg="#FFFFFF", fg="#0F172A",
                 font=("Segoe UI Semibold", 14)).pack(side="left")
        tk.Button(header, text="×", bg="#FFFFFF", fg="#64748B", relief="flat", bd=0,
                  font=("Segoe UI", 16), command=self.later).pack(side="right")
        text = (
            f"Брони: {changes['bookings_new']} новых, {changes['bookings_changed']} изменённых\n"
            f"Платежи: {changes['payments_new']} новых, {changes['payments_changed']} изменённых"
        )
        tk.Label(card, text=text, bg="#FFFFFF", fg="#475569", justify="left",
                 font=("Segoe UI", 11)).pack(anchor="w", padx=18, pady=10)
        tk.Label(card, text="Загрузить изменения в локальную базу?", bg="#FFFFFF", fg="#172B4D",
                 font=("Segoe UI", 10)).pack(anchor="w", padx=18, pady=(0, 12))
        buttons = tk.Frame(card, bg="#FFFFFF")
        buttons.pack(fill="x", padx=18, pady=(0, 18))
        tk.Button(buttons, text="Позже", bg="#F1F5F9", fg="#334155", relief="flat", bd=0,
                  padx=20, pady=9, font=("Segoe UI", 10), command=self.later).pack(side="right")
        tk.Button(buttons, text="Загрузить", bg="#2563EB", fg="#FFFFFF", relief="flat", bd=0,
                  padx=22, pady=9, font=("Segoe UI Semibold", 10), command=self.load).pack(side="right", padx=8)
        self.update_idletasks()
        width, height = 430, 270
        x = self.winfo_screenwidth() - width - 24
        y = self.winfo_screenheight() - height - 70
        self.geometry(f"{width}x{height}+{x}+{y}")

    def close(self):
        if self.parent.site_change_popup is self:
            self.parent.site_change_popup = None
        self.destroy()

    def later(self):
        self.close()
        self.parent.postpone_site_changes()

    def load(self):
        self.close()
        self.parent.accept_site_changes(self.start, self.end)
