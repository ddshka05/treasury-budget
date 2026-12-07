from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, TypedDict

from .source import Report


class StateEntry(TypedDict):
    published_at: str
    archive_url: str
    archive_path: str


UpdateReason = Literal["new", "updated", "missing_archive"]


@dataclass(frozen=True)
class PlannedUpdate:
    report: Report
    reason: UpdateReason


def report_key(report: Report) -> str:
    return f"{report.report_type}:{report.report_date.isoformat()}"


def plan_updates(
    reports: Iterable[Report],
    state: Mapping[str, StateEntry],
    data_dir: Path,
) -> list[PlannedUpdate]:
    """Compare site reports with the last successful downloads."""
    updates: list[PlannedUpdate] = []

    for report in reports:
        previous = state.get(report_key(report))
        if previous is None:
            updates.append(PlannedUpdate(report, "new"))
        elif (
            previous["published_at"] != report.published_at.isoformat()
            or previous["archive_url"] != report.archive_url
        ):
            updates.append(PlannedUpdate(report, "updated"))
        elif not (data_dir / previous["archive_path"]).is_file():
            updates.append(PlannedUpdate(report, "missing_archive"))

    return updates
