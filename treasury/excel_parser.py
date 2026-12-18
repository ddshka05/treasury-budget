import re
from datetime import date
from decimal import Decimal

from .archives import ArchiveDocument
from .excel_reader import CellValue, ExcelSheet, ExcelWorkbook, read_workbook
from .html_parser import BudgetRow, REGIONS


REGIONAL_BUDGETS = {
    "консолидированный бюджет субъекта": "консолидированный бюджет субъекта российской федерации",
    "бюджет субъекта": "бюджет субъекта российской федерации",
}
METRICS = {"утвержденные бюджетные назначения": "план", "исполнено": "исполнено"}
TRANSPOSED_BUDGETS = {
    **{label: budget for budget, label in REGIONAL_BUDGETS.items()},
    "кб субъекта рф": "консолидированный бюджет субъекта",
    "консолидированный бюджет субъекта рф": "консолидированный бюджет субъекта",
    "бюджет субъекта рф": "бюджет субъекта",
}


def _text(value: CellValue | None) -> str:
    return "" if value is None else " ".join(str(value).split())


def _header(value: CellValue | None) -> str:
    return re.sub(r"(?<=\w)-\s+(?=\w)", "", _text(value).casefold().replace("ё", "е"))


def _value(value: CellValue | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        raise ValueError(f"Логическое значение в денежной графе: {value}")
    if isinstance(value, (int, float)):
        return format(Decimal(str(value)), "f")
    if not isinstance(value, str):
        raise ValueError(f"Неизвестный тип значения в денежной графе: {value!r}")
    return _text(value)


def _form_line(value: CellValue | None) -> str:
    if isinstance(value, (int, float)) and 0 <= value <= 999 and value == int(value):
        return f"{int(value):03d}"
    return _text(value)


def _regional_code(sheet: ExcelSheet, row: int, start: int, end: int) -> str:
    components = [_text(sheet.value_at(row, col)).removesuffix(".0") for col in range(start, end)]
    code = "".join(components).replace(" ", "")
    if re.fullmatch(r"[0-9*]{1,20}", code):
        return code
    if all(not part or re.fullmatch(r"[хxХX]+", part) for part in components):
        return ""
    raise ValueError(f"Некорректный бюджетный код: {components}")


def _title(sheet: ExcelSheet, max_rows: int = 9) -> str:
    return " ".join(_text(value) for (row, col), value in sorted(sheet.cells.items()) if row <= max_rows)


def _report_unit(title: str, expected_date: date) -> str:
    if expected_date.strftime("%d.%m.%Y") not in title:
        raise ValueError(f"Заголовок не подтверждает отчётную дату {expected_date}")
    match = re.search(r"(?:единица|ед\.)\s*измерения:\s*((?:тыс\.)?\s*руб\.)", title, re.IGNORECASE)
    if match is None:
        raise ValueError("Единица измерения не найдена")
    return "тыс. руб." if "тыс" in match.group(1).casefold() else "руб."


def _section_from_path(member_path: str) -> str | None:
    for part in reversed(re.split(r"[\\/!]", member_path.casefold())):
        names = [
            section for stem, section in (
                ("доход", "Доходы"), ("расход", "Расходы"), ("сточ", "Источники")
            ) if stem in part
        ]
        if len(names) == 1:
            return names[0]
    return None


def _regional_section(sheet: ExcelSheet) -> str | None:
    title = _title(sheet, max_rows=20).casefold()
    for pattern, section in (
        (r"1\.\s*доходы бюджета", "Доходы"),
        (r"2\.\s*расходы бюджета", "Расходы"),
        (r"3\.\s*источники", "Источники"),
    ):
        if re.search(pattern, title):
            return section
    return None


def _parse_regional(book: ExcelWorkbook, region: str, day: date, unit: str) -> list[BudgetRow]:
    result = []
    seen_sections = set()
    for sheet in book.sheets:
        section = _regional_section(sheet)
        if section is None:
            continue
        seen_sections.add(section)
        cells = sheet.cells
        heads = [(r, c, _header(v)) for (r, c), v in cells.items() if _header(v) in METRICS]
        if not heads:
            raise ValueError(f"На листе {sheet.name} не найдены графы плана и исполнения")
        rows = sorted({r for r, _ in cells})
        max_column = max(c for _, c in cells)
        for header_row, start, metric in heads:
            boundary = min(
                (c for r, c, _ in heads if r == header_row and c > start),
                default=max_column + 1,
            )
            bases = [
                c for (r, c), value in cells.items()
                if header_row - 1 <= r <= header_row + 1 and c < start
                and _header(value) == "наименование показателя"
            ]
            if not bases:
                raise ValueError(f"На листе {sheet.name} не найдено наименование показателя")
            base = max(bases)
            for budget, target in REGIONAL_BUDGETS.items():
                columns = [
                    c for (r, c), value in cells.items()
                    if r in (header_row + 1, header_row + 2)
                    and start <= c < boundary and _header(value) == target
                ]
                if len(columns) != 1:
                    raise ValueError(f"На листе {sheet.name} неоднозначная графа {budget}: {columns}")
                column = columns[0]
                for row in rows:
                    if row <= header_row + 2:
                        continue
                    line = _form_line(sheet.value_at(row, base + 1))
                    article = _text(sheet.value_at(row, base))
                    if not article or not re.fullmatch(r"\d{3}", line):
                        continue
                    code = _regional_code(sheet, row, base + 2, start)
                    row_section = "Источники" if line == "450" else section
                    result.append(BudgetRow(
                        row_section, budget, METRICS[metric], article, code, region, day,
                        _value(sheet.value_at(row, column)), unit, book.source_file,
                        row, column, line, sheet.name,
                    ))
    if seen_sections != {"Доходы", "Расходы", "Источники"}:
        raise ValueError(f"Не найдены все разделы регионального отчёта: {seen_sections}")
    return result


def _article_heading(value: CellValue | None) -> tuple[str, str, str] | None:
    parts = _text(value).split()
    index = 0
    while index < len(parts) and re.fullmatch(r"[0-9*]+", parts[index]):
        index += 1
    code = "".join(parts[:index])
    line = ""
    if len(code) == 23 and code[:3].isdigit():
        line, code = code[:3], code[3:]
    article = " ".join(parts[index:])
    if len(code) != 20 or not article:
        return None
    return code, article, line


def _section_from_line(line: str, default: str) -> str:
    if not line:
        return default
    number = int(line)
    return "Доходы" if number < 200 else "Расходы" if number < 450 else "Источники"


def _parse_transposed(book: ExcelWorkbook, default_section: str, day: date) -> list[BudgetRow]:
    result = []
    for sheet in book.sheets:
        headings = [
            (row, col, heading)
            for (row, col), value in sheet.cells.items()
            if row <= 20 and col > 1 and isinstance(value, str)
            and (heading := _article_heading(value)) is not None
        ]
        if not headings:
            continue
        header_row = min(row for row, _, _ in headings)
        label = _header(sheet.value_at(header_row, 1) or sheet.value_at(header_row + 1, 2))
        budget = TRANSPOSED_BUDGETS.get(label)
        if budget is None:
            continue
        unit = _report_unit(_title(sheet), day)
        region_rows = [
            (row, _header(re.sub(r"^\s*\d+\s*-\s*", "", value)))
            for (row, col), value in sheet.cells.items()
            if col == 1 and row > header_row and isinstance(value, str)
        ]
        for region, stem in REGIONS.values():
            matches = [row for row, name in region_rows if name == _header(region)]
            if not matches:
                matches = [row for row, name in region_rows if stem in name]
            if len(matches) != 1:
                raise ValueError(f"На листе {sheet.name} неоднозначная строка региона {region}: {matches}")
            row = matches[0]
            for head_row, column, (code, article, line) in headings:
                if head_row != header_row:
                    continue
                section = _section_from_line(line, default_section)
                if code[3:] == "79000000000000000":
                    section = "Источники"
                result.append(BudgetRow(
                    section, budget, "исполнено", article, code, region, day,
                    _value(sheet.value_at(row, column)), unit, book.source_file,
                    row, column, line, sheet.name,
                ))
    return result


def parse_excel(document: ArchiveDocument, expected_date: date) -> list[BudgetRow]:
    """Extract regional and transposed reports for the configured regions."""
    try:
        book = read_workbook(document)
        section = _section_from_path(document.member_path)
        if section is not None:
            return _parse_transposed(book, section, expected_date)

        title = _title(book.sheets[0])
        regions = [name for name, stem in REGIONS.values() if stem in title.casefold()]
        if not regions:
            return []
        if len(regions) != 1:
            raise ValueError(f"Неоднозначный регион в заголовке: {regions}")
        return _parse_regional(book, regions[0], expected_date, _report_unit(title, expected_date))
    except ValueError as exc:
        raise ValueError(f"{document.member_path}: {exc}") from exc
