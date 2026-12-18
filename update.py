import argparse
import sys
from pathlib import Path
from zipfile import BadZipFile
from zlib import error as ZlibError

from treasury.source import download_archive, list_reports
from treasury.storage import load_state, record_download, temporary_archive
from treasury.sync import plan_updates, report_key
from extract import extract_archive, extraction_is_current


DEFAULT_DATA_DIR = Path(__file__).resolve().parent / "data"
REASONS = {
    "new": "новый отчёт",
    "updated": "отчёт обновился",
    "missing_archive": "локальный ZIP отсутствует",
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Скачать архивы отчётов Казначейства.")
    parser.add_argument("--year", type=int, required=True, help="Год подборки на сайте")
    parser.add_argument("--extract", action="store_true", help="Обработать новые и изменённые архивы после скачивания")
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=DEFAULT_DATA_DIR,
        help="Папка архивов и состояния (по умолчанию data/ в проекте)",
    )
    args = parser.parse_args(argv)
    if not 1 <= args.year <= 9999:
        parser.error("--year должен быть числом от 1 до 9999")

    try:
        state = load_state(args.data_dir)
        reports = list_reports(args.year)
        updates = plan_updates(reports, state, args.data_dir)
    except (OSError, ValueError) as exc:
        print(f"Не удалось подготовить обновление: {exc}", file=sys.stderr)
        return 1

    print(f"Найдено отчётов: {len(reports)}. Нужно скачать: {len(updates)}.", flush=True)
    if not updates:
        print("Новых или обновлённых архивов нет.")

    failed = 0
    failed_reports = set()
    for update in updates:
        report = update.report
        print(f"{report.report_date}: {REASONS[update.reason]}.", flush=True)
        try:
            with temporary_archive(args.data_dir) as temp_path:
                download_archive(report, temp_path)
                archive_path = record_download(report, temp_path, args.data_dir, state)
        except (OSError, ValueError, BadZipFile, RuntimeError, ZlibError) as exc:
            failed += 1
            failed_reports.add(report_key(report))
            print(f"{report.report_date}: не удалось сохранить архив: {exc}", file=sys.stderr)
            continue
        print(f"Сохранён: {archive_path}")

    print(f"Сохранено архивов: {len(updates) - failed}. Ошибок: {failed}.")
    if args.extract:
        pending = {report_key(item.report) for item in plan_updates(reports, state, args.data_dir)}
        processed = skipped = 0
        for report in reports:
            key = report_key(report)
            if key in pending or key in failed_reports:
                continue
            archive = args.data_dir / state[key]["archive_path"]
            output_dir = args.data_dir / "exports"
            try:
                if extraction_is_current(archive, output_dir, report.report_date):
                    skipped += 1
                    continue
                extract_archive(archive, output_dir, report.report_date)
                processed += 1
            except (OSError, ValueError, BadZipFile, RuntimeError, ZlibError) as exc:
                failed += 1
                print(f"{report.report_date}: ошибка обработки: {exc}", file=sys.stderr)
        print(f"Обработано архивов: {processed}. Уже актуальны: {skipped}.")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
