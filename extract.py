import argparse
import hashlib
import json
import re
import sys
from datetime import date, datetime
from pathlib import Path
from zipfile import BadZipFile
from zlib import error as ZlibError

from treasury.archives import EXCEL_EXTENSIONS, iter_documents
from treasury.excel_parser import parse_excel
from treasury.export import EXPORT_FILES, EXPORT_VERSION, export_report
from treasury.html_parser import BudgetRow, parse_html, report_region
from treasury.reconcile import reconcile_rows
from treasury.validation import DEFAULT_REGIONS, validate_rows


DEFAULT_OUTPUT_DIR = Path(__file__).resolve().parent / "data" / "exports"
ARCHIVE_DATE = re.compile(r"(?<!\d)(\d{4}-\d{2}-\d{2}|\d{2}\.\d{2}\.\d{4})(?!\d)")


def archive_digest(archive_path: Path) -> str:
    with archive_path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def extraction_is_current(archive_path: Path, output_dir: Path, report_date: date) -> bool:
    target = output_dir / str(report_date.year) / report_date.isoformat()
    if not all((target / name).is_file() for name in EXPORT_FILES):
        return False
    try:
        with (target / "validation.json").open(encoding="utf-8") as file:
            state = json.load(file)
    except (OSError, ValueError):
        return False
    return (
        isinstance(state, dict)
        and state.get("ok") is True
        and state.get("export_version") == EXPORT_VERSION
        and state.get("report_date") == report_date.isoformat()
        and state.get("archive_sha256") == archive_digest(archive_path)
    )


def date_from_filename(archive_path: Path) -> date | None:
    matches = ARCHIVE_DATE.findall(archive_path.stem)
    if not matches:
        return None
    dates = {
        datetime.strptime(value, "%d.%m.%Y").date() if "." in value else date.fromisoformat(value)
        for value in matches
    }
    if len(dates) != 1:
        raise ValueError(f"В названии архива несколько отчётных дат: {archive_path.name}")
    return dates.pop()


def extract_archive(
    archive_path: Path,
    output_dir: Path,
    expected_date: date | None = None,
) -> Path:
    archive_path = Path(archive_path)
    digest = archive_digest(archive_path)
    filename_date = date_from_filename(archive_path)
    if expected_date is not None and filename_date is not None and expected_date != filename_date:
        raise ValueError(f"Указанная дата {expected_date} не совпадает с названием архива {filename_date}")
    report_date = expected_date or filename_date
    html_rows: list[BudgetRow] = []
    html_regions = set()

    print(f"Обработка архива: {archive_path.name}", flush=True)
    for document in iter_documents(archive_path):
        region = report_region(document)
        if region is None:
            continue

        parsed = parse_html(document, report_date)
        if report_date is None:
            report_date = parsed[0].report_date
        if region in html_regions:
            raise ValueError(f"В архиве несколько региональных HTML-файлов для {region}")
        html_regions.add(region)
        html_rows.extend(parsed)
        print(f"{region}: {len(parsed)} ячеек HTML", flush=True)

    if report_date is None or not html_regions:
        raise ValueError("В архиве не найдены HTML-отчёты выбранных регионов")
    missing_html = set(DEFAULT_REGIONS) - html_regions
    if missing_html:
        raise ValueError(f"Нет региональных HTML-отчётов: {', '.join(sorted(missing_html))}")

    excel_rows = []
    excel_documents = 0
    for document in iter_documents(archive_path, EXCEL_EXTENSIONS, require_documents=False):
        parsed = parse_excel(document, report_date)
        if parsed:
            excel_documents += 1
            excel_rows.extend(parsed)
    reconciliation = reconcile_rows(html_rows, excel_rows)
    stats = reconciliation.statistics
    print(
        f"Excel: {excel_documents} книг, {stats['excel_numeric']} числовых значений, "
        f"подтверждено {stats['matched']}, дополнено {stats['filled']}, добавлено {stats['added']}.",
        flush=True,
    )

    validation = validate_rows(reconciliation.rows, report_date)
    missing_excel = html_regions - {row.region for row in excel_rows}
    if missing_excel:
        validation.warnings.append(f"Нет Excel-данных для сверки: {', '.join(sorted(missing_excel))}")
    if reconciliation.issues:
        validation.warnings.append(f"При сверке HTML и Excel требуется проверить {len(reconciliation.issues)} записей")
    print(f"Проверено групп: {len(validation.coverage)}. Всего строк: {validation.row_count}.")
    for warning in validation.warnings:
        print(f"Предупреждение: {warning}", file=sys.stderr)
    if not validation.ok:
        details = "\n".join(validation.errors)
        raise ValueError(f"Обнаружены ошибки проверки:\n{details}")

    if archive_digest(archive_path) != digest:
        raise ValueError("Архив изменился во время обработки")
    target = export_report(
        reconciliation.rows, validation, archive_path, output_dir,
        reconciliation=reconciliation, archive_sha256=digest,
    )
    print(f"Выгрузка сохранена: {target}", flush=True)
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Обработать один ZIP-отчёт Казначейства и выгрузить CSV.")
    parser.add_argument("--archive", required=True, type=Path, help="Путь к скачанному ZIP")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR, help="Папка выгрузок")
    parser.add_argument("--date", type=date.fromisoformat, help="Ожидаемая отчётная дата (YYYY-MM-DD)")
    args = parser.parse_args(argv)

    try:
        extract_archive(args.archive, args.output_dir, args.date)
    except (OSError, ValueError, BadZipFile, RuntimeError, ZlibError) as exc:
        print(f"Ошибка обработки: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
