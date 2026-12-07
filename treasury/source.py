from dataclasses import dataclass
from datetime import date, datetime, time
from pathlib import Path
from urllib.parse import urldefrag, urljoin, urlsplit

from bs4 import BeautifulSoup
from curl_cffi import CurlOpt, requests


REPORTS_URL = (
    "https://roskazna.gov.ru/ispolnenie-byudzhetov/"
    "konsolidirovannye-byudzhety-subektov-rossijskoj-federacii"
)

MONTHS = {
    "января": 1,
    "февраля": 2,
    "марта": 3,
    "апреля": 4,
    "мая": 5,
    "июня": 6,
    "июля": 7,
    "августа": 8,
    "сентября": 9,
    "октября": 10,
    "ноября": 11,
    "декабря": 12,
}

REPORT_LINK = "a.news-card-body[href]"
CA_BUNDLE = Path(__file__).with_name("roskazna-ca.pem")


@dataclass(frozen=True)
class Report:
    report_type: str
    report_date: date
    published_at: datetime
    archive_url: str


def parse_russian_date(value: str) -> date:
    day, month, year = value.casefold().split()
    return date(int(year), MONTHS[month], int(day))


def parse_reports(html: str, page_url: str) -> list[Report]:
    soup = BeautifulSoup(html, "html.parser")
    reports = []

    for link in soup.select(REPORT_LINK):
        heading = link.select_one("h3.h3-nd-card")
        if heading is None:
            continue

        archive_url, _ = urldefrag(urljoin(page_url, link["href"]))
        if not urlsplit(archive_url).path.lower().endswith(".zip"):
            continue

        # Поднимаемся от заголовка к общему блоку карточки.
        # Останавливаемся, как только попадаем в контейнер с несколькими отчётами.
        published_node = None
        for parent in link.parents:
            if len(parent.select(REPORT_LINK)) != 1:
                break
            dates = parent.select("p.date-doc")
            if len(dates) == 1:
                published_node = dates[0]
                break
            if len(dates) > 1:
                break

        title = heading.get_text(" ", strip=True)
        if published_node is None:
            raise ValueError(f"В карточке «{title}» не найдена дата публикации")

        published_text = published_node.get_text(" ", strip=True)
        date_text, time_text = published_text.rsplit(maxsplit=1)

        try:
            report_date = parse_russian_date(title.casefold().removeprefix("на "))
            published_at = datetime.combine(
                parse_russian_date(date_text),
                time.fromisoformat(time_text),
            )
        except (ValueError, KeyError) as exc:
            raise ValueError(
                f"Не удалось разобрать даты карточки «{title}»: {published_text!r}"
            ) from exc

        reports.append(
            Report(
                report_type="monthly",
                report_date=report_date,
                published_at=published_at,
                archive_url=archive_url,
            )
        )

    if not reports:
        raise ValueError(f"На странице не найдены карточки с ZIP: {page_url}")

    return reports



def treasury_session() -> requests.Session:
    return requests.Session(curl_options={CurlOpt.CAINFO: str(CA_BUNDLE)})


def list_reports(year: int) -> list[Report]:
    reports: list[Report] = []
    seen: set[date] = set()
    page = 1

    with treasury_session() as session:
        while True:
            response = session.get(
                REPORTS_URL,
                params={"filter_year": year, "page": page},
                timeout=30,
            )
            response.raise_for_status()
            soup = BeautifulSoup(response.text, "html.parser")
            selected = soup.select_one("#inputYear option[selected]")
            if selected is None or selected.get("value") != str(year):
                raise ValueError(f"Сайт не подтвердил выбор года {year}: {response.url}")

            for report in parse_reports(response.text, response.url):
                if report.report_date in seen:
                    raise ValueError(f"На странице {page} повторился отчёт {report.report_date}")
                seen.add(report.report_date)
                reports.append(report)

            if soup.select_one('button[dusk="nextPage"]:not([disabled])') is None:
                return reports
            page += 1

def download_archive(report: Report, temp_path: Path) -> None:
    with treasury_session() as session:
        with session.stream("GET", report.archive_url, timeout=60) as response:
            response.raise_for_status()
            with temp_path.open("wb") as file:
                for chunk in response.iter_content():
                    file.write(chunk)