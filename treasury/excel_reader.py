from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from io import BytesIO
from typing import Literal

import xlrd
from openpyxl import load_workbook

from .archives import ArchiveDocument


OLE_SIGNATURE = bytes.fromhex("D0CF11E0A1B11AE1")
CellValue = str | int | float | bool | date | datetime | time | timedelta
ExcelFormat = Literal["xls", "xlsx"]


class ExcelReadError(ValueError):
    """The report workbook could not be read reliably."""


@dataclass(frozen=True)
class ExcelSheet:
    name: str
    cells: dict[tuple[int, int], CellValue]

    def value_at(self, row: int, column: int) -> CellValue | None:
        """Return the value at a one-based Excel coordinate."""
        return self.cells.get((row, column))


@dataclass(frozen=True)
class ExcelWorkbook:
    source_file: str
    format: ExcelFormat
    sheets: list[ExcelSheet]


def _read_xls(content: bytes, max_rows: int | None) -> list[ExcelSheet]:
    book = xlrd.open_workbook(file_contents=content, on_demand=True)
    sheets = []
    try:
        for name in book.sheet_names():
            if name == "XDO_METADATA":
                continue
            sheet = book.sheet_by_name(name)
            cells = {}
            row_count = sheet.nrows if max_rows is None else min(sheet.nrows, max_rows)
            for row in range(row_count):
                for column, cell in enumerate(sheet.row(row)):
                    if cell.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
                        continue
                    if cell.ctype == xlrd.XL_CELL_ERROR:
                        raise ExcelReadError(f"Ошибка Excel на листе {name!r}, строка {row + 1}, графа {column + 1}")
                    value = cell.value
                    if cell.ctype == xlrd.XL_CELL_BOOLEAN:
                        value = bool(value)
                    elif cell.ctype == xlrd.XL_CELL_DATE:
                        value = xlrd.xldate_as_datetime(value, book.datemode)
                    cells[row + 1, column + 1] = value
            sheets.append(ExcelSheet(name, cells))
            book.unload_sheet(name)
    finally:
        book.release_resources()
    return sheets


def _read_xlsx(content: bytes, max_rows: int | None) -> list[ExcelSheet]:
    book = load_workbook(BytesIO(content), read_only=True, data_only=True)
    sheets = []
    try:
        for sheet in book.worksheets:
            if sheet.title == "XDO_METADATA":
                continue
            cells = {}
            for row, values in enumerate(sheet.iter_rows(max_row=max_rows), start=1):
                for column, cell in enumerate(values, start=1):
                    if cell.data_type == "e":
                        raise ExcelReadError(f"Ошибка Excel на листе {sheet.title!r}, строка {row}, графа {column}")
                    if cell.value is not None:
                        cells[row, column] = cell.value
            sheets.append(ExcelSheet(sheet.title, cells))
    finally:
        book.close()
    return sheets


def read_workbook(document: ArchiveDocument, max_rows: int | None = None) -> ExcelWorkbook:
    """Read workbook cells from bytes, using the actual format rather than the filename."""
    if max_rows is not None and max_rows < 1:
        raise ValueError("max_rows должен быть положительным")

    try:
        if document.content.startswith(OLE_SIGNATURE):
            file_format = "xls"
            sheets = _read_xls(document.content, max_rows)
        elif document.content.startswith(b"PK"):
            file_format = "xlsx"
            sheets = _read_xlsx(document.content, max_rows)
        else:
            raise ExcelReadError("Неизвестный формат Excel")

        if not sheets:
            raise ExcelReadError("В книге не найдены листы данных")
        return ExcelWorkbook(document.member_path, file_format, sheets)
    except Exception as exc:
        raise ExcelReadError(f"Не удалось прочитать {document.member_path}: {exc}") from exc
