from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from itertools import product

from .html_parser import BUDGETS, REGIONS, SECTIONS
from .normalize import NormalizedRow


INDICATORS = ("план", "исполнено")
DEFAULT_REGIONS = tuple(name for name, _ in REGIONS.values())
TOTALS = {
    ("Доходы", "010"): "85000000000000000",
    ("Расходы", "200"): "96000000000000000",
    ("Источники", "450"): "79000000000000000",
    ("Источники", "500"): "90000000000000000",
}


@dataclass(frozen=True)
class Coverage:
    region: str
    budget: str
    indicator: str
    section: str
    row_count: int


@dataclass(frozen=True)
class BalanceCheck:
    region: str
    budget: str
    indicator: str
    check: str
    difference: Decimal | None


@dataclass(frozen=True)
class ValidationResult:
    report_date: date
    row_count: int
    coverage: list[Coverage]
    balance_checks: list[BalanceCheck]
    errors: list[str]
    warnings: list[str]

    @property
    def ok(self) -> bool:
        return not self.errors


def validate_rows(
    rows: Iterable[NormalizedRow],
    expected_date: date,
    expected_regions: Iterable[str] = DEFAULT_REGIONS,
) -> ValidationResult:
    """Validate one reporting date while preserving published totals and details."""
    regions = tuple(sorted(set(expected_regions)))
    if not regions:
        raise ValueError("Нужно указать хотя бы один регион")

    expected_groups = list(product(regions, BUDGETS, INDICATORS, SECTIONS))
    expected_keys = set(expected_groups)
    counts = Counter()
    files = defaultdict(set)
    positions = set()
    business_keys = Counter()
    totals = defaultdict(list)
    errors = []
    warnings = []
    row_count = 0

    for row in rows:
        row_count += 1
        source = row.source
        context = f"{source.source_file}, {source.source_sheet or source.section}, строка {source.source_row}, графа {source.source_column}"
        if source.report_date != expected_date:
            errors.append(f"{context}: неожиданная дата {source.report_date}")
            continue
        group = (source.region, source.budget, source.indicator, source.section)
        if group not in expected_keys:
            errors.append(f"{context}: неожиданная комбинация {group}")
            continue
        if not source.article or not row.value.is_finite():
            errors.append(f"{context}: отсутствует статья или сумма некорректна")
            continue

        counts[group] += 1
        if not source.source_sheet:
            files[source.region].add(source.source_file)
        position = (
            source.source_file, source.source_sheet or source.section,
            "" if source.source_sheet else source.form_line,
            source.source_row, source.source_column,
        )
        if position in positions:
            errors.append(f"{context}: повторно прочитана та же ячейка")
        positions.add(position)

        business_keys[(*group, source.code, source.article)] += 1

        total_code = TOTALS.get((source.section, source.form_line))
        if total_code is not None and source.code[3:] == total_code:
            totals[(*group[:3], source.form_line)].append(row.value)

    coverage = [Coverage(*group, counts[group]) for group in expected_groups]
    for item in coverage:
        if item.row_count == 0:
            errors.append(
                f"Нет данных: {item.region}, {item.budget}, {item.indicator}, {item.section}"
            )
    for region, sources in files.items():
        if len(sources) > 1:
            errors.append(f"{region}: несколько региональных HTML-файлов: {', '.join(sorted(sources))}")

    repeated = sum(count - 1 for count in business_keys.values() if count > 1)
    if repeated:
        warnings.append(
            f"Найдено {repeated} дополнительных строк с повторяющимися кодом и названием; "
            "исходные строки формы необходимо сохранить"
        )

    checks = []
    for region, budget, indicator in product(regions, BUDGETS, INDICATORS):
        key = (region, budget, indicator)
        values = {}
        for line in ("010", "200", "450", "500"):
            candidates = totals[(*key, line)]
            if len(candidates) == 1:
                values[line] = candidates[0]
            else:
                warnings.append(
                    f"{region}, {budget}, {indicator}: для итога {line} найдено {len(candidates)} значений"
                )

        equations = (
            ("Доходы − расходы = финансовый результат", ("010", "200", "450"), (1, -1, -1)),
            ("Финансовый результат + источники = 0", ("450", "500"), (1, 1)),
            ("Доходы − расходы + источники = 0", ("010", "200", "500"), (1, -1, 1)),
        )
        for label, lines, signs in equations:
            difference = None
            if all(line in values for line in lines):
                difference = sum(
                    (values[line] * sign for line, sign in zip(lines, signs)), Decimal(0)
                )
            checks.append(BalanceCheck(*key, label, difference))

    nonzero = sum(check.difference is not None and check.difference != 0 for check in checks)
    unavailable = sum(check.difference is None for check in checks)
    if nonzero:
        warnings.append(f"Контрольные равенства с ненулевым расхождением: {nonzero}")
    if unavailable:
        warnings.append(f"Контрольные равенства без однозначных исходных итогов: {unavailable}")

    return ValidationResult(expected_date, row_count, coverage, checks, errors, warnings)
