import json
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import cast
from zipfile import BadZipFile, ZipFile

from .source import Report
from .sync import StateEntry, report_key


def load_state(data_dir: Path) -> dict[str, StateEntry]:
    path = data_dir / "state.json"
    try:
        with path.open(encoding="utf-8") as file:
            data = json.load(file)
    except FileNotFoundError:
        return {}
    except (ValueError, UnicodeError) as exc:
        raise ValueError(f"Не удалось прочитать состояние из {path}") from exc

    if not isinstance(data, dict):
        raise ValueError(f"Ожидался объект JSON в {path}")
    for key, entry in data.items():
        if not isinstance(entry, dict) or not all(
            isinstance(entry.get(field), str)
            for field in ("published_at", "archive_url", "archive_path")
        ):
            raise ValueError(f"Некорректная запись {key!r} в {path}")
        archive_path = Path(entry["archive_path"])
        if archive_path.is_absolute() or ".." in archive_path.parts:
            raise ValueError(f"Путь к архиву для {key!r} должен быть относительно {data_dir}")

    return cast(dict[str, StateEntry], data)


@contextmanager
def temporary_archive(data_dir: Path) -> Iterator[Path]:
    """Reserve a file on the same filesystem as the final archive."""
    data_dir.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=data_dir, suffix=".zip.part", delete=False) as file:
        path = Path(file.name)
    try:
        yield path
    finally:
        path.unlink(missing_ok=True)


def save_archive(report: Report, temp_path: Path, data_dir: Path) -> Path:
    try:
        with ZipFile(temp_path) as archive:
            if not any(not entry.is_dir() for entry in archive.infolist()):
                raise BadZipFile("архив не содержит файлов")
            damaged = archive.testzip()
            if damaged is not None:
                raise BadZipFile(f"повреждён файл {damaged}")
    except BadZipFile as exc:
        raise BadZipFile(f"Некорректный ZIP за {report.report_date}: {exc}") from exc

    date = report.report_date
    directory = data_dir / "archives" / str(date.year)
    directory.mkdir(parents=True, exist_ok=True)
    filename = f"{date.isoformat()}.zip"
    if report.report_type != "monthly":
        filename = f"{report.report_type}-{filename}"
    return temp_path.replace(directory / filename)


def save_state(data_dir: Path, state: Mapping[str, StateEntry]) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    target = data_dir / "state.json"
    temp_path = None
    try:
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=data_dir, suffix=".json.part", delete=False
        ) as file:
            temp_path = Path(file.name)
            json.dump(dict(state), file, ensure_ascii=False, indent=2, sort_keys=True)
            file.write("\n")
        temp_path.replace(target)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def record_download(
    report: Report, temp_path: Path, data_dir: Path, state: dict[str, StateEntry]
) -> Path:
    archive_path = save_archive(report, temp_path, data_dir)
    key = report_key(report)
    entry: StateEntry = {
        "published_at": report.published_at.isoformat(),
        "archive_url": report.archive_url,
        "archive_path": archive_path.relative_to(data_dir).as_posix(),
    }
    save_state(data_dir, {**state, key: entry})
    state[key] = entry
    return archive_path
