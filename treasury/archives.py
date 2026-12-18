from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from zipfile import BadZipFile, ZipFile


HTML_EXTENSIONS = (".html", ".htm")
EXCEL_EXTENSIONS = (".xls", ".xlsx")


@dataclass(frozen=True)
class ArchiveDocument:
    archive_path: Path
    member_path: str
    content: bytes


def _iter_members(
    archive: ZipFile,
    archive_path: Path,
    parent: str,
    extensions: set[str],
) -> Iterator[ArchiveDocument]:
    for info in archive.infolist():
        if info.is_dir():
            continue

        name = info.filename
        member_path = f"{parent}!{name}" if parent else name
        suffix = Path(name).suffix.lower()

        if suffix in (".zip", ".rar"):
            content = archive.read(info)
            if content.startswith(b"Rar!"):
                raise ValueError(f"Вложенный RAR пока не поддерживается: {member_path}")
            try:
                # CP866 используется в старых ZIP Казначейства с русскими именами.
                # Имена, явно записанные в UTF-8, Python декодирует автоматически.
                with ZipFile(BytesIO(content), metadata_encoding="cp866") as nested:
                    yield from _iter_members(nested, archive_path, member_path, extensions)
            except BadZipFile as exc:
                raise BadZipFile(f"Не удалось прочитать {member_path}: {exc}") from exc
        elif suffix in extensions:
            yield ArchiveDocument(archive_path, member_path, archive.read(info))


def iter_documents(
    archive_path: Path,
    extensions: Iterable[str] = HTML_EXTENSIONS,
    *,
    require_documents: bool = True,
) -> Iterator[ArchiveDocument]:
    """Read documents from a ZIP and its nested ZIPs without extracting to disk."""
    archive_path = Path(archive_path)
    extensions = {suffix.lower() for suffix in extensions}
    found = False

    with ZipFile(archive_path, metadata_encoding="cp866") as archive:
        for document in _iter_members(archive, archive_path, "", extensions):
            found = True
            yield document

    if not found and require_documents:
        raise ValueError(f"В архиве {archive_path} нет файлов форматов {sorted(extensions)}")
