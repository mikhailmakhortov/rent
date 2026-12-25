import re
from datetime import datetime
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from .db import money, period_bounds

MONTHS_RU = (
    "январь", "февраль", "март", "апрель", "май", "июнь",
    "июль", "август", "сентябрь", "октябрь", "ноябрь", "декабрь",
)
HEADER_FILL = PatternFill("solid", fgColor="D9EAF7")
TOTAL_FILL = PatternFill("solid", fgColor="E2F0D9")
REVIEWED_FILL = PatternFill("solid", fgColor="DCFCE7")
PENDING_FILL = PatternFill("solid", fgColor="FEF3C7")
NEW_FILL = PatternFill(fill_type=None)
THIN = Side(style="thin", color="B7B7B7")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
MONEY_FORMAT = '#,##0.00 ₽'


def month_title(month):
    year, number = month.split("-")
    return f"{MONTHS_RU[int(number) - 1]} {year}г"


def date_period_title(start, end):
    start, end = period_bounds(start=start, end=end)
    if start.year == end.year and start.month == end.month:
        _, month_end = period_bounds(start.strftime("%Y-%m"))
        if start.day == 1 and end == month_end:
            return month_title(start.strftime("%Y-%m"))
    return f"{start:%d.%m.%Y} — {end:%d.%m.%Y}"


def owner_report_title(data):
    if data["is_single_month"]:
        return month_title(data["month"])
    return date_period_title(data["start"], data["end"])


def safe_filename(value):
    return re.sub(r'[<>:"/\\|?*]', "_", value).strip()


def prepare_sheet(ws, widths):
    ws.freeze_panes = "A2"
    for index, width in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(index)].width = width
    ws.sheet_view.showGridLines = False


def append_header(ws, values):
    ws.append(values)
    for cell in ws[ws.max_row]:
        cell.font = Font(bold=True)
        cell.fill = HEADER_FILL
        cell.border = BORDER
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)


def style_table(ws, start_row=2):
    for row in ws.iter_rows(min_row=start_row, max_row=ws.max_row):
        for cell in row:
            cell.border = BORDER
            cell.alignment = Alignment(vertical="top", wrap_text=True)
    ws.auto_filter.ref = f"A1:{get_column_letter(ws.max_column)}{ws.max_row}"


def add_total_row(ws, label, columns):
    ws.append([label] + [None] * (ws.max_column - 1))
    row = ws.max_row
    for col in columns:
        letter = get_column_letter(col)
        ws.cell(row, col, f"=SUM({letter}2:{letter}{row - 1})")
    for cell in ws[row]:
        cell.font = Font(bold=True)
        cell.fill = TOTAL_FILL
        cell.border = BORDER


def save_workbook(wb, path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.calculation.fullCalcOnLoad = True
    wb.calculation.forceFullCalc = True
    wb.save(path)
    return path


def export_summary(db, month, path, start=None, end=None, property_id=None, owner_name=None):
    period_start, period_end = period_bounds(month, start, end)
    title = date_period_title(period_start, period_end)
    wb = Workbook()
    ws = wb.active
    ws.title = "Сводка"
    prepare_sheet(ws, [28, 12, 10, 16, 18, 16, 16, 16])
    append_header(ws, ["Объект", "Броней", "Ночей", "Доход с комиссией", "Комиссия площадки",
                       "Доход без комиссии", "Расходы", "Прибыль"])
    for item in db.summary(month, start=start, end=end, property_id=property_id, owner_name=owner_name):
        ws.append([
            item["name"], item["bookings_count"], item["nights"], item["gross"], item["commission"],
            item["net"], item["expenses"], item["profit"],
        ])
    add_total_row(ws, f"Итого {title}", range(2, 9))
    style_table(ws)
    for row in ws.iter_rows(min_row=2, min_col=4, max_col=8):
        for cell in row:
            cell.number_format = MONEY_FORMAT

    ws = wb.create_sheet("Брони")
    prepare_sheet(ws, [12, 12, 12, 28, 26, 18, 16, 18, 16, 16, 16, 40])
    append_header(ws, ["№ брони", "Заезд", "Выезд", "Объект", "Гость", "Источник", "Ночей",
                       "Сумма брони", "Комиссия", "Без комиссии", "Оплачено", "Примечание"])
    for item in db.list_bookings(month, start=start, end=end, property_id=property_id, owner_name=owner_name):
        ws.append([
            item["id"], item["checkin"], item["checkout"], item["property_name"], item["guest_name"],
            item["source"], item["effective_nights"], item["gross_amount"], item["platform_commission"],
            item["net_amount"], item["paid_amount"], item["notes"],
        ])
    if ws.max_row > 1:
        add_total_row(ws, "Итого", (7, 8, 9, 10, 11))
    style_table(ws)
    for row in ws.iter_rows(min_row=2, min_col=8, max_col=11):
        for cell in row:
            cell.number_format = MONEY_FORMAT

    ws = wb.create_sheet("Платежи")
    prepare_sheet(ws, [20, 12, 28, 26, 18, 16, 16, 16, 30, 35, 14, 16])
    append_header(ws, ["Дата платежа", "№ брони", "Объект", "Гость", "Счёт", "Сумма", "Комиссия", "Чистый доход", "Комментарий", "Пользователь", "Проведено", "Изменён локально"])
    for item in db.list_payments(month, start=start, end=end, property_id=property_id, owner_name=owner_name):
        ws.append([
            item["paid_at"], item["booking_id"], item["property_name"], item["guest_name"],
            item["invoice_name"], item["amount"], item["commission_amount"], item["net_amount"], item["comment"], item["user_name"],
            "Да" if item["reviewed"] else "Нет", "Да" if item["edited"] else "Нет",
        ])
    if ws.max_row > 1:
        add_total_row(ws, "Итого", (6, 7, 8))
    style_table(ws)
    payment_rows = db.list_payments(month, start=start, end=end, property_id=property_id, owner_name=owner_name)
    for row_number, item in enumerate(payment_rows, 2):
        fill = PENDING_FILL if item["needs_attention"] else REVIEWED_FILL if item["reviewed"] else NEW_FILL
        for cell in ws[row_number]:
            cell.fill = fill
    for row in ws.iter_rows(min_row=2, min_col=6, max_col=8):
        for cell in row:
            cell.number_format = MONEY_FORMAT

    ws = wb.create_sheet("Расходы")
    prepare_sheet(ws, [14, 28, 28, 16, 45, 18])
    append_header(ws, ["Дата", "Объект", "Категория", "Сумма", "Комментарий", "Источник"])
    for item in db.list_expenses(month, start=start, end=end, property_id=property_id, owner_name=owner_name):
        ws.append([item["expense_date"], item["property_name"], item["category"], item["amount"],
                   item["comment"], item["source"]])
    if ws.max_row > 1:
        add_total_row(ws, "Итого", (4,))
    style_table(ws)
    for cell in ws["D"][1:]:
        cell.number_format = MONEY_FORMAT
    return save_workbook(wb, path)


def export_owner_report(data, path):
    if data.get("is_group"):
        return export_owner_group_report(data, path)
    prop = data["property"]
    title = owner_report_title(data)
    wb = Workbook()
    ws = wb.active
    ws.title = "Аренда"
    prepare_sheet(ws, [18, 28, 10, 10, 16, 18, 18, 20, 12, 45])
    append_header(ws, ["Период", "Гость", "Гостей", "Ночей", "Цена за ночь", "Комиссия площадки",
                       "Доход без комиссии", "Источник", "№ брони", "Примечание"])
    for item in data["bookings"]:
        ws.append([
            f"{item['checkin'][8:10]}.{item['checkin'][5:7]}-{item['checkout'][8:10]}.{item['checkout'][5:7]}",
            item["guest_name"], None, item["effective_nights"],
            money((item["gross_amount"] - item["additional_amount"]) / item["effective_nights"])
            if item["effective_nights"] else item["gross_amount"] - item["additional_amount"],
            item["platform_commission"], item["net_amount"], item["source"], item["id"], item["notes"],
        ])
    add_total_row(ws, title, (4, 6, 7))
    style_table(ws)
    for row in ws.iter_rows(min_row=2, min_col=5, max_col=7):
        for cell in row:
            cell.number_format = MONEY_FORMAT

    ws = wb.create_sheet("Учет")
    prepare_sheet(ws, [22, 16, 32, 55])
    append_header(ws, ["Дата", "Сумма", "Наименование", "Комментарий"])
    for item in data["expenses"]:
        ws.append([item["expense_date"], item["amount"], item["category"], item["comment"]])
    add_total_row(ws, "Итого расходы", (2,))
    expense_total_cell = f"B{ws.max_row}"
    style_table(ws)
    for cell in ws["B"][1:]:
        cell.number_format = MONEY_FORMAT

    ws = wb.create_sheet("расчет %")
    prepare_sheet(ws, [30, 18, 18, 18, 20, 18, 18, 18])
    append_header(ws, ["Месяц", "Заполняемость", "Доход без комиссии", "Расходы",
                       "Комиссия площадки", "Прибыль", "Управление, %", "Собственнику, %"])
    ws.append([
        title, data["nights"], data["income"], data["expense_total"], data["commission"],
        "=C2-D2", f"=F2*{prop['manager_percent'] / 100}", f"=F2*{prop['owner_percent'] / 100}",
    ])
    ws["G1"] = f"Управление, {prop['manager_percent']:g}%"
    ws["H1"] = f"Собственнику, {prop['owner_percent']:g}%"
    if data["recurring"]:
        ws.append([prop["monthly_adjustment_comment"] or "Ежемесячная корректировка",
                   None, None, None, None, None, None, data["recurring"]])
    for item in data["adjustments"]:
        ws.append([item["comment"], None, None, None, None, None, None, item["amount"]])
    ws.append([f"Итого {title}", None, None, None, None, None, None,
               f"=SUM(H2:H{ws.max_row})"])
    for row in ws.iter_rows(min_row=2, max_row=ws.max_row):
        for cell in row:
            cell.border = BORDER
    for cell in ws[ws.max_row]:
        cell.font = Font(bold=True)
        cell.fill = TOTAL_FILL
    for row in ws.iter_rows(min_row=2, min_col=3, max_col=8):
        for cell in row:
            cell.number_format = MONEY_FORMAT
    ws.freeze_panes = None
    ws.auto_filter.ref = None
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.print_area = f"A1:H{ws.max_row}"
    wb.properties.creator = "Локальный учёт аренды"
    wb.properties.description = "Сформировано из локальной базы; доход указан без комиссии площадки"
    return save_workbook(wb, path)


def export_owner_group_report(data, path):
    title = owner_report_title(data)
    wb = Workbook()
    ws = wb.active
    ws.title = "Сводка"
    prepare_sheet(ws, [28, 12, 16, 18, 16, 16, 16, 16, 18])
    append_header(ws, ["Объект", "Ночей", "Доход с комиссией", "Комиссия площадки",
                       "Доход без комиссии", "Расходы", "Прибыль", "Управление", "Собственнику"])
    for part in data["parts"]:
        ws.append([
            part["property"]["name"], part["nights"], part["gross"], part["commission"],
            part["income"], part["expense_total"], part["profit"], part["manager"], part["owner_total"],
        ])
    add_total_row(ws, f"Итого {title}", range(2, 10))
    style_table(ws)
    for row in ws.iter_rows(min_row=2, min_col=3, max_col=9):
        for cell in row:
            cell.number_format = MONEY_FORMAT

    ws = wb.create_sheet("Аренда")
    prepare_sheet(ws, [26, 18, 26, 10, 16, 18, 18, 18, 12])
    append_header(ws, ["Объект", "Период", "Гость", "Ночей", "Цена за ночь",
                       "Комиссия площадки", "Доход без комиссии", "Источник", "№ брони"])
    for item in data["bookings"]:
        nights = item["effective_nights"]
        lodging = item["gross_amount"] - item["additional_amount"]
        ws.append([
            item["property_name"],
            f"{item['checkin'][8:10]}.{item['checkin'][5:7]}-{item['checkout'][8:10]}.{item['checkout'][5:7]}",
            item["guest_name"], nights, money(lodging / nights) if nights else lodging,
            item["platform_commission"], item["net_amount"], item["source"], item["id"],
        ])
    add_total_row(ws, title, (4, 6, 7))
    style_table(ws)
    for row in ws.iter_rows(min_row=2, min_col=5, max_col=7):
        for cell in row:
            cell.number_format = MONEY_FORMAT

    ws = wb.create_sheet("Учет")
    prepare_sheet(ws, [26, 16, 16, 30, 45])
    append_header(ws, ["Объект", "Дата", "Сумма", "Наименование", "Комментарий"])
    for item in data["expenses"]:
        ws.append([item["property_name"], item["expense_date"], item["amount"],
                   item["category"], item["comment"]])
    add_total_row(ws, "Итого расходы", (3,))
    style_table(ws)
    for cell in ws["C"][1:]:
        cell.number_format = MONEY_FORMAT

    ws = wb.create_sheet("расчет %")
    prepare_sheet(ws, [30, 16, 18, 18, 20, 18, 18, 20])
    append_header(ws, ["Период", "Заполняемость", "Доход без комиссии", "Расходы",
                       "Комиссия площадки", "Прибыль", "Управление", "Собственнику"])
    ws.append([title, data["nights"], data["income"], data["expense_total"], data["commission"],
               data["profit"], data["manager"], data["owner_base"]])
    for part in data["parts"]:
        for item in part["adjustments"]:
            ws.append([f"{part['property']['name']}: {item['comment']}",
                       None, None, None, None, None, None, item["amount"]])
    if data["recurring"]:
        ws.append(["Ежемесячные корректировки", None, None, None, None, None, None, data["recurring"]])
    ws.append([f"Итого {title}", None, None, None, None, None, None, f"=SUM(H2:H{ws.max_row})"])
    for row in ws.iter_rows(min_row=2, max_row=ws.max_row):
        for cell in row:
            cell.border = BORDER
    for cell in ws[ws.max_row]:
        cell.font = Font(bold=True)
        cell.fill = TOTAL_FILL
    for row in ws.iter_rows(min_row=2, min_col=3, max_col=8):
        for cell in row:
            cell.number_format = MONEY_FORMAT
    ws.freeze_panes = None
    ws.auto_filter.ref = None
    return save_workbook(wb, path)


def default_summary_path(root, period):
    return Path(root) / "отчеты" / safe_filename(f"Сводка {period}.xlsx")


def default_owner_path(root, data):
    name = data["property"]["short_name"] or data["property"]["name"]
    return Path(root) / "отчеты" / safe_filename(f"Отчет {name} {data['period_key']}.xlsx")
