"""Export only the data already authorized for the JSON report."""

import csv
from datetime import date
from io import BytesIO, StringIO

from fastapi import Response
from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
DOWNLOADS = {200: {"content": {mime: {"schema": {"type": "string", "format": "binary"}}
                               for mime in ("text/csv", XLSX)}}}


def csv_value(value):
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@", "＝", "＋", "－", "＠")):
        return "'" + value
    return value


def csv_file(tables):
    # One rectangular table, with a section column for multi-part reports.
    fields = list(dict.fromkeys(k for rows in tables.values() for row in rows for k in row))
    stream = StringIO(newline="")
    writer = csv.writer(stream, quoting=csv.QUOTE_ALL)
    writer.writerow(["section", *fields])
    for section, rows in tables.items():
        for row in rows:
            writer.writerow([section, *(csv_value(row.get(key)) for key in fields)])
    return stream.getvalue().encode("utf-8-sig")


def excel_file(tables):
    workbook = Workbook()
    workbook.remove(workbook.active)
    for name, rows in tables.items():
        sheet = workbook.create_sheet(name)
        sheet.sheet_view.showGridLines = False
        sheet.freeze_panes = "B2"
        if not rows:
            sheet["A1"] = "No records for this period"
            sheet.column_dimensions["A"].width = 36
            continue
        fields = list(rows[0])
        sheet.append([field.replace("_", " ").title() for field in fields])
        for cell in sheet[1]:
            cell.font = Font(color="FFFFFF", bold=True)
            cell.fill = PatternFill("solid", fgColor="163C56")
            cell.alignment = Alignment(vertical="center")
        sheet.row_dimensions[1].height = 26
        for i, key in enumerate(fields, 1):
            width = max(len(key), *(len(str(row[key])) for row in rows))
            sheet.column_dimensions[get_column_letter(i)].width = min(max(15, width + 4), 50)
        for index, row in enumerate(rows, 2):
            for col, key in enumerate(fields, 1):
                cell = sheet.cell(index, col)
                value = row[key]
                if isinstance(value, str):
                    cell.value = ILLEGAL_CHARACTERS_RE.sub("", value)
                    cell.data_type = "s"  # User-entered names must never become formulas.
                elif key.endswith("percentage") and value is not None:
                    cell.value = value / 100
                    cell.number_format = "0.00%"
                else:
                    cell.value = value
                    if isinstance(value, date):
                        cell.number_format = "yyyy-mm-dd hh:mm" if key.endswith("_at") else "yyyy-mm-dd"
                if index % 2 == 0:
                    cell.fill = PatternFill("solid", fgColor="EAF4F6")
        sheet.auto_filter.ref = sheet.dimensions
    stream = BytesIO()
    workbook.save(stream)
    return stream.getvalue()


def deliver(report, file_format, filename):
    if file_format == "json":
        return report
    tables = {"Summary": [{**report["period"], **report["summary"]}]}
    for key, rows in report.items():
        if key not in ("period", "summary"):
            tables[key.replace("_", " ").title()] = rows
    csv_requested = file_format == "csv"
    return Response(
        content=csv_file(tables) if csv_requested else excel_file(tables),
        media_type="text/csv" if csv_requested else XLSX,
        headers={"Content-Disposition": f'attachment; filename="{filename}.{file_format}"',
                 "Cache-Control": "private, no-store"},
    )
