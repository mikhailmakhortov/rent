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
        self.body = ttk.Frame(self, padding=14)
        self.body.pack(fill="both", expand=True)

    def field(self, row, label, value=""):
        ttk.Label(self.body, text=label).grid(row=row, column=0, sticky="w", padx=(0, 8), pady=5)
        variable = tk.StringVar(value=str(value))
        ttk.Entry(self.body, textvariable=variable, width=42).grid(row=row, column=1, sticky="ew", pady=5)
        return variable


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
