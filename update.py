import argparse
import sys
from pathlib import Path
from zipfile import BadZipFile
from zlib import error as ZlibError

from treasury.source import download_archive, list_reports
from treasury.storage import load_state, record_download, temporary_archive
from treasury.sync import plan_updates


DEFAULT_DATA_DIR = Path(__file__).resolve().parent / "data"
REASONS = {
    "new": "новый отчёт",
    "updated": "отчёт обновился",
    "missing_archive": "локальный ZIP отсутствует",
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Скачать архивы отчётов Казначейства.")
    parser.add_argument("--year", type=int, required=True, help="Год подборки на сайте")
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
        return 0

    failed = 0
    for update in updates:
        report = update.report
        print(f"{report.report_date}: {REASONS[update.reason]}.", flush=True)
        try:
            with temporary_archive(args.data_dir) as temp_path:
                download_archive(report, temp_path)
                archive_path = record_download(report, temp_path, args.data_dir, state)
        except (OSError, ValueError, BadZipFile, RuntimeError, ZlibError) as exc:
            failed += 1
            print(f"{report.report_date}: не удалось сохранить архив: {exc}", file=sys.stderr)
            continue
        print(f"Сохранён: {archive_path}")

    print(f"Сохранено архивов: {len(updates) - failed}. Ошибок: {failed}.")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
