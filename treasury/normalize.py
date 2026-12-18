import re
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal

from .html_parser import BudgetRow


CSV_COLUMNS = ("бюджет", "показатель", "статья", "код", "регион", "дата", "значение")
MISSING_VALUES = {"", "-", "—", "–", "null"}
UNIT_MULTIPLIERS = {"руб.": 1, "тыс. руб.": 1000}


@dataclass(frozen=True)
class NormalizedRow:
    source: BudgetRow
    value: Decimal

    @property
    def section(self) -> str:
        return self.source.section

    def csv_values(self) -> tuple[str, ...]:
        row = self.source
        return (
            row.budget,
            row.indicator,
            row.article,
            row.code,
            row.region,
            row.report_date.isoformat(),
            format(self.value, "f"),
        )


def parse_amount(raw_value: str | None) -> Decimal | None:
    """Parse a source amount exactly, preserving zero and distinguishing missing values."""
    if raw_value is None:
        return None

    text = raw_value.strip()
    if text.casefold() in MISSING_VALUES:
        return None

    if not re.fullmatch(
        r"[+-]?(?:[0-9]+|[0-9]{1,3}(?:[ \u00a0\u202f][0-9]{3})+)(?:[.,][0-9]+)?",
        text,
    ):
        raise ValueError(f"Некорректная запись суммы: {raw_value!r}")

    return Decimal(re.sub(r"[ \u00a0\u202f]", "", text).replace(",", "."))


def normalize_row(row: BudgetRow) -> NormalizedRow | None:
    """Normalize money to rubles and retain the original source for later verification."""
    try:
        amount = parse_amount(row.raw_value)
        if amount is None:
            return None

        multiplier = UNIT_MULTIPLIERS.get(row.unit)
        if multiplier is None:
            raise ValueError(f"Неизвестная единица измерения: {row.unit!r}")

        # Multiplying by a power of ten shifts the exact decimal exponent.
        # This avoids rounding large source values in the Decimal context.
        if multiplier == 1000:
            sign, digits, exponent = amount.as_tuple()
            amount = Decimal((sign, digits, exponent + 3))

        return NormalizedRow(source=row, value=amount)
    except ValueError as exc:
        raise ValueError(
            f"{row.source_file}, раздел {row.section}, "
            f"строка {row.source_row}, графа {row.source_column}: {exc}"
        ) from exc


def normalize_rows(rows: Iterable[BudgetRow]) -> list[NormalizedRow]:
    result = []
    for row in rows:
        normalized = normalize_row(row)
        if normalized is not None:
            result.append(normalized)
    return result
