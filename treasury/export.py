import csv
import json
from collections import Counter
from collections.abc import Iterable
from contextlib import ExitStack
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from .normalize import CSV_COLUMNS, NormalizedRow
from .reconcile import ReconciliationResult
from .validation import ValidationResult


SECTION_FILES = {
    "Доходы": "income.csv",
    "Расходы": "expenses.csv",
    "Источники": "financing.csv",
}
PROVENANCE_COLUMNS = (
    "таблица", "строка CSV", "архив", "файл", "лист", "строка",
    "графа", "код строки формы", "исходное значение", "единица измерения",
)
EXPORT_VERSION = 2
EXPORT_FILES = {*SECTION_FILES.values(), "provenance.csv", "validation.json", "reconciliation.json"}


def _write_tables(
    rows: Iterable[NormalizedRow],
    archive_path: Path,
    directory: Path,
    validation: ValidationResult,
    reconciliation: ReconciliationResult | None,
    archive_sha256: str | None,
) -> None:
    counts = Counter()
    with ExitStack() as stack:
        writers = {}
        for section, filename in SECTION_FILES.items():
            file = stack.enter_context((directory / filename).open("w", encoding="utf-8-sig", newline=""))
            writer = csv.writer(file, delimiter=";")
            writer.writerow(CSV_COLUMNS)
            writers[section] = writer

        provenance_file = stack.enter_context(
            (directory / "provenance.csv").open("w", encoding="utf-8-sig", newline="")
        )
        provenance = csv.writer(provenance_file, delimiter=";")
        provenance.writerow(PROVENANCE_COLUMNS)

        for row in rows:
            source = row.source
            if source.report_date != validation.report_date:
                raise ValueError(f"Выгрузка содержит запись за другую дату: {source.report_date}")
            if row.section not in writers:
                raise ValueError(f"Неизвестный раздел: {row.section}")

            writers[row.section].writerow(row.csv_values())
            counts[row.section] += 1
            provenance.writerow((
                SECTION_FILES[row.section],
                counts[row.section] + 1,
                archive_path.name,
                source.source_file,
                source.source_sheet,
                source.source_row,
                source.source_column,
                source.form_line,
                source.raw_value,
                source.unit,
            ))

    expected_counts = Counter()
    for item in validation.coverage:
        expected_counts[item.section] += item.row_count
    if sum(counts.values()) != validation.row_count or counts != expected_counts:
        raise ValueError("Количество выгруженных строк не соответствует результатам проверки")

    report = asdict(validation)
    report["ok"] = validation.ok
    report["archive"] = archive_path.name
    report["currency_unit"] = "руб."
    report["exported_rows"] = dict(counts)
    if reconciliation is not None:
        report["export_version"] = EXPORT_VERSION
        report["archive_sha256"] = archive_sha256
        with (directory / "reconciliation.json").open("w", encoding="utf-8") as file:
            json.dump({
                "statistics": reconciliation.statistics,
                "issues": [asdict(issue) for issue in reconciliation.issues],
            }, file, ensure_ascii=False, indent=2, default=str)
            file.write("\n")
    with (directory / "validation.json").open("w", encoding="utf-8") as file:
        json.dump(report, file, ensure_ascii=False, indent=2, default=str)
        file.write("\n")


def export_report(
    rows: Iterable[NormalizedRow],
    validation: ValidationResult,
    archive_path: Path,
    output_root: Path,
    *,
    reconciliation: ReconciliationResult | None = None,
    archive_sha256: str | None = None,
) -> Path:
    """Write all output files for a date and replace the old export only on success."""
    if not validation.ok:
        raise ValueError("Выгрузка невозможна: проверка данных выявила ошибки")

    day = validation.report_date
    parent = Path(output_root) / str(day.year)
    parent.mkdir(parents=True, exist_ok=True)
    target = parent / day.isoformat()
    expected_files = EXPORT_FILES

    if target.is_symlink() or (target.exists() and not target.is_dir()):
        raise ValueError(f"Недопустимый путь выгрузки: {target}")
    if target.exists() and any(
        entry.name not in expected_files or entry.is_symlink() or not entry.is_file()
        for entry in target.iterdir()
    ):
        raise ValueError(f"В папке выгрузки есть неизвестные файлы: {target}")

    with TemporaryDirectory(prefix=".export-", dir=parent) as temporary:
        temporary = Path(temporary)
        staged = temporary / "new"
        staged.mkdir()
        _write_tables(rows, Path(archive_path), staged, validation, reconciliation, archive_sha256)

        # Keep the backup outside the temporary directory so a failed restore
        # cannot cause the last successful export to be cleaned up.
        previous = parent / f".previous-{uuid4().hex}"
        if target.exists():
            target.rename(previous)
        try:
            staged.rename(target)
        except OSError:
            if previous.exists():
                previous.rename(target)
            raise

        if previous.exists():
            for entry in previous.iterdir():
                entry.unlink()
            previous.rmdir()

    return target
