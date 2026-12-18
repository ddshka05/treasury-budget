import re
from dataclasses import dataclass
from datetime import date, datetime
from html import unescape
from html.parser import HTMLParser

from .archives import ArchiveDocument


REGIONS = {
    8: ("Республика Марий Эл", "марий"),
    9: ("Республика Мордовия", "мордов"),
    11: ("Республика Татарстан", "татарстан"),
    13: ("Удмуртская Республика", "удмурт"),
    15: ("Чувашская Республика", "чуваш"),
    32: ("Нижегородская область", "нижегород"),
    40: ("Кировская область", "кировск"),
    42: ("Самарская область", "самарск"),
    55: ("Пензенская область", "пензен"),
    60: ("Саратовская область", "саратов"),
    68: ("Ульяновская область", "ульянов"),
}
SECTIONS = ("Доходы", "Расходы", "Источники")
BUDGETS = {
    "консолидированный бюджет субъекта": "консолидированный бюджет субъекта рф",
    "бюджет субъекта": "бюджет субъекта рф",
}
REGION_FILENAME = re.compile(r"Mes_428m_0?(\d+)\.html?$", re.IGNORECASE)


@dataclass(frozen=True)
class BudgetRow:
    section: str
    budget: str
    indicator: str
    article: str
    code: str
    region: str
    report_date: date
    raw_value: str
    unit: str
    source_file: str
    source_row: int
    source_column: int
    form_line: str
    source_sheet: str = ""


def _clean(text: str) -> str:
    return " ".join(text.split())


def _normalize_header(text: str) -> str:
    return _clean(text).casefold().replace("ё", "е")


def report_region(document: ArchiveDocument) -> str | None:
    match = REGION_FILENAME.search(document.member_path)
    if match is None:
        return None
    region = REGIONS.get(int(match.group(1)))
    return region[0] if region else None


class _CellReader(HTMLParser):
    """Read cells in order, even when the report has unclosed HTML tags."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.kind: str | None = None
        self.text: list[str] = []
        self.cells: list[tuple[str, str]] = []

    def finish_cell(self) -> None:
        if self.kind is not None:
            self.cells.append((self.kind, _clean("".join(self.text))))
        self.kind = None
        self.text = []

    def handle_starttag(self, tag, attrs) -> None:
        if tag in ("td", "th"):
            self.finish_cell()
            self.kind = tag
        elif tag == "table":
            self.kind = None
            self.text = []
        elif tag == "br" and self.kind is not None:
            self.text.append(" ")

    def handle_endtag(self, tag) -> None:
        if tag == self.kind:
            self.finish_cell()

    def handle_data(self, data) -> None:
        if self.kind is not None:
            self.text.append(data)


def _read_sections(html: str) -> list[tuple[list[str], list[list[str]]]]:
    reader = _CellReader()
    reader.feed(html)
    reader.close()
    reader.finish_cell()

    groups: list[tuple[list[str], list[str]]] = []
    previous = None
    for kind, value in reader.cells:
        if kind == "th":
            if previous != "th":
                groups.append(([], []))
            groups[-1][0].append(value)
        elif groups:
            groups[-1][1].append(value)
        previous = kind

    result = []
    for headers, cells in groups:
        width = len(headers)
        if len(cells) % width:
            raise ValueError(f"Таблица содержит неполную строку: {len(cells)} ячеек, {width} граф")
        result.append((headers, [cells[i:i + width] for i in range(0, len(cells), width)]))
    return result


def _read_metadata(html: str, document: ArchiveDocument) -> tuple[str, date, str]:
    region = report_region(document)
    if region is None:
        raise ValueError("Файл не относится к выбранным 11 регионам")

    title = _clean(unescape(re.sub(r"<[^>]*>", " ", html[:6000])))
    region_id = int(REGION_FILENAME.search(document.member_path).group(1))
    identified = [key for key, (_, stem) in REGIONS.items() if stem in title.casefold()]
    if identified != [region_id]:
        raise ValueError(f"Заголовок не подтверждает регион {region}")

    date_match = re.search(r"\bна\s+(\d{2}\.\d{2}\.\d{4})\b", title, re.IGNORECASE)
    if not date_match:
        raise ValueError("Отчётная дата не найдена")
    report_date = datetime.strptime(date_match.group(1), "%d.%m.%Y").date()

    unit_match = re.search(r"Единица измерения:\s*((?:тыс\.)?\s*руб\.)", title, re.IGNORECASE)
    if not unit_match:
        raise ValueError("Единица измерения не найдена")
    unit = "тыс. руб." if "тыс" in unit_match.group(1).lower() else "руб."
    return region, report_date, unit


def _select_columns(headers: list[str]) -> tuple[int, list[tuple[str, str, int]]]:
    headers = [_normalize_header(header) for header in headers]
    if headers[:2] != ["наименование показателя", "код строки"]:
        raise ValueError("Неизвестная структура заголовка таблицы")
    code_end = next(
        (i for i, header in enumerate(headers) if header.startswith(("утвержден", "испол"))),
        None,
    )
    if code_end is None or code_end <= 2:
        raise ValueError("Не найден блок кодов бюджетной классификации")

    selected = []
    for budget, target in BUDGETS.items():
        for indicator, label in (
            ("исполнено", r"испол[н]?ено[:,]"),
            ("план", r"утвержденные бюджетные назначения:"),
        ):
            matches = [
                i for i, header in enumerate(headers)
                if re.fullmatch(label + r"\s*" + re.escape(target), header)
            ]
            if len(matches) != 1:
                raise ValueError(f"Ожидалась одна графа {indicator!r} для {budget!r}, найдено {len(matches)}")
            selected.append((budget, indicator, matches[0]))
    return code_end, selected


def parse_html(document: ArchiveDocument, expected_date: date | None = None) -> list[BudgetRow]:
    """Parse form 0503317 for the selected regions; retain original values and coordinates."""
    try:
        try:
            html = document.content.decode("utf-8-sig")
        except UnicodeDecodeError:
            html = document.content.decode("cp1251")
        region, report_date, unit = _read_metadata(html, document)
        if expected_date is not None and report_date != expected_date:
            raise ValueError(f"Дата отчёта {report_date} не соответствует архиву {expected_date}")

        tables = _read_sections(html)
        if len(tables) == 4:
            headers, rows = tables.pop()
            if headers[0] != "Рз Прз" or any(re.search(r"\d", value) for row in rows for value in row):
                raise ValueError("Неизвестная дополнительная таблица")
        if len(tables) != len(SECTIONS):
            raise ValueError(f"Ожидалось три раздела, найдено {len(tables)}")

        result = []
        for section, (headers, rows) in zip(SECTIONS, tables):
            code_end, columns = _select_columns(headers)
            if not rows:
                raise ValueError(f"Раздел {section} пуст")
            section_count = len(result)
            for row_number, cells in enumerate(rows, start=2):
                if not re.fullmatch(r"\d{3}", cells[1]):
                    continue
                article, form_line = cells[:2]
                code = "".join(cells[2:code_end])
                if code and not re.fullmatch(r"[\d*]+", code):
                    raise ValueError(f"Некорректный код {code!r} в разделе {section}, строка {row_number}")
                row_section = "Источники" if form_line == "450" else section
                for budget, indicator, column in columns:
                    result.append(BudgetRow(
                        row_section, budget, indicator, article, code, region,
                        report_date, cells[column], unit, document.member_path,
                        row_number, column + 1, form_line,
                    ))
            if len(result) == section_count:
                raise ValueError(f"В разделе {section} не найдено ни одной строки данных")
        return result
    except ValueError as exc:
        raise ValueError(f"{document.member_path}: {exc}") from exc
