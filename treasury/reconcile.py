import re
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal

from .html_parser import BudgetRow
from .normalize import NormalizedRow, normalize_row


Group = tuple[date, str, str, str, str]


@dataclass(frozen=True)
class ReconciliationIssue:
    status: str
    reason: str
    excel: NormalizedRow
    html: tuple[BudgetRow, ...] = ()
    alternatives: tuple[NormalizedRow, ...] = ()


@dataclass(frozen=True)
class ReconciliationResult:
    rows: list[NormalizedRow]
    statistics: dict[str, int]
    issues: list[ReconciliationIssue]


def _group(row: BudgetRow) -> Group:
    return row.report_date, row.region, row.section, row.budget, row.indicator


def _name(row: BudgetRow) -> str:
    return re.sub(r"[^\w]+", "", row.article.casefold().replace("ё", "е"))


def _compatible_line(first: BudgetRow, second: BudgetRow) -> bool:
    return not first.form_line or not second.form_line or first.form_line == second.form_line


def _compatible_code(first: BudgetRow, second: BudgetRow) -> bool:
    return first.code == second.code or not first.code or not second.code


def _preferred(rows: list[NormalizedRow]) -> NormalizedRow:
    def priority(row: NormalizedRow):
        source = row.source
        path = source.source_file.casefold()
        transposed = "roskazna" in path or "по графам" in path
        return transposed, path, source.source_sheet, source.source_row, source.source_column

    return min(rows, key=priority)


def reconcile_rows(
    html_rows: Iterable[BudgetRow],
    excel_rows: Iterable[BudgetRow],
) -> ReconciliationResult:
    """Keep published HTML values and supplement only unambiguous records from Excel."""
    html = list(html_rows)
    html_values = [normalize_row(row) for row in html]
    by_code = defaultdict(list)
    by_name = defaultdict(list)
    by_line = defaultdict(list)
    for index, row in enumerate(html):
        group = _group(row)
        if row.code:
            by_code[group, row.code].append(index)
        by_name[group, _name(row)].append(index)
        if row.form_line:
            by_line[group, row.form_line].append(index)

    statistics = Counter({
        key: 0 for key in (
            "html_rows", "excel_cells", "excel_missing", "excel_numeric",
            "matched", "filled", "added", "excel_duplicates",
            "conflict", "ambiguous", "unresolved", "output_rows",
        )
    })
    statistics["html_rows"] = sum(row is not None for row in html_values)
    issues: list[ReconciliationIssue] = []
    fills = defaultdict(list)
    additions = defaultdict(list)

    def issue(status: str, reason: str, excel: NormalizedRow, indices=(), alternatives=()):
        statistics[status] += 1
        issues.append(ReconciliationIssue(
            status, reason, excel, tuple(html[index] for index in indices), tuple(alternatives)
        ))

    def resolve(excel: NormalizedRow, candidates: list[int], allow_fill: bool) -> None:
        equal = [
            index for index in candidates
            if html_values[index] is not None and html_values[index].value == excel.value
        ]
        if len(equal) == 1:
            statistics["matched"] += 1
        elif len(equal) > 1:
            issue("ambiguous", "Несколько HTML-строк с одинаковой суммой", excel, equal)
        elif len(candidates) == 1 and allow_fill:
            index = candidates[0]
            if html_values[index] is None:
                fills[index].append(excel)
            else:
                issue("conflict", "Суммы HTML и Excel расходятся", excel, candidates)
        else:
            issue("ambiguous", "Нет однозначного соответствия HTML", excel, candidates)

    for raw in excel_rows:
        statistics["excel_cells"] += 1
        excel = normalize_row(raw)
        if excel is None:
            statistics["excel_missing"] += 1
            continue
        statistics["excel_numeric"] += 1
        group = _group(raw)
        code_matches = by_code.get((group, raw.code), [])
        name_matches = by_name.get((group, _name(raw)), [])
        comparable_codes = [i for i in code_matches if _compatible_line(raw, html[i])]
        comparable_names = [
            i for i in name_matches
            if _compatible_line(raw, html[i]) and _compatible_code(raw, html[i])
        ]
        exact = [i for i in comparable_names if html[i].code == raw.code]
        if exact:
            resolve(excel, exact, allow_fill=True)
            continue
        if comparable_names:
            resolve(excel, comparable_names, allow_fill=True)
            continue
        if comparable_codes:
            resolve(excel, comparable_codes, allow_fill=False)
            continue

        # Published aggregate rows sometimes have an empty code or a different
        # title in Excel. The same form line and exact value can confirm them.
        if raw.form_line and (not raw.code or "*" in raw.code):
            aggregates = [
                i for i in by_line.get((group, raw.form_line), [])
                if "*" in html[i].code
                and html_values[i] is not None
                and html_values[i].value == excel.value
            ]
            if aggregates:
                resolve(excel, aggregates, allow_fill=False)
                continue

        possible = list(dict.fromkeys([*code_matches, *name_matches]))
        if possible:
            issue("ambiguous", "Код или название встречаются в HTML с другими признаками", excel, possible)
        elif re.fullmatch(r"[0-9]{20}", raw.code) and raw.form_line and raw.article:
            additions[group, raw.code, raw.form_line].append(excel)
        else:
            issue("unresolved", "Для новой строки недостаточно идентификаторов", excel)

    for index, candidates in fills.items():
        if len({row.value for row in candidates}) != 1:
            issue("conflict", "Источники Excel предлагают разные значения для пустой HTML-ячейки",
                  candidates[0], [index], candidates[1:])
            continue
        selected = _preferred(candidates)
        original = html[index]
        # Use the HTML article and code, but retain the Excel source coordinates.
        source = replace(
            selected.source, article=original.article, code=original.code, form_line=original.form_line
        )
        html_values[index] = NormalizedRow(source, selected.value)
        statistics["filled"] += 1
        statistics["excel_duplicates"] += len(candidates) - 1

    rows = [row for row in html_values if row is not None]
    for candidates in additions.values():
        identities = {(_name(row.source), row.value) for row in candidates}
        if len(identities) != 1:
            issue("conflict", "Несовпадающие записи Excel для новой статьи",
                  candidates[0], alternatives=candidates[1:])
            continue
        rows.append(_preferred(candidates))
        statistics["added"] += 1
        statistics["excel_duplicates"] += len(candidates) - 1

    statistics["output_rows"] = len(rows)
    return ReconciliationResult(rows, dict(statistics), issues)
