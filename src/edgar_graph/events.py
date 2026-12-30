"""Company events: a few item codes of Form 8-K, from the SEC's bulk submissions file.

A company files an 8-K to report certain events, and the filing's metadata lists the numbers of
the items it reports under. Only those numbers are read here, never the filing's text, so an
event says which kind of thing was reported and nothing about who, why or how much. Events are
shown by date next to insider transactions, and that is all: nothing links one to the other.

The item numbers are the ones in use since 23 August 2004. Earlier 8-Ks used another numbering
("5" for "Other events") and are left out.
"""

import re
import sqlite3
from dataclasses import dataclass
from itertools import groupby
from pathlib import Path
from typing import Any

from edgar_graph import store
from edgar_graph.load import DatasetError, iso_date
from edgar_graph.submissions import read_submissions

EVENTS_PER_PAGE = 100

# item: (plain label, the item's title on Form 8-K). An item can cover several kinds of event and
# the number doesn't say which, so the labels don't either.
ITEMS: dict[str, tuple[str, str]] = {
    "1.03": ("Bankruptcy or receivership", "Bankruptcy or Receivership"),
    "2.01": (
        "Completed acquisition or disposal",
        "Completion of Acquisition or Disposition of Assets",
    ),
    "4.01": ("Change of auditor", "Changes in Registrant's Certifying Accountant"),
    "4.02": (
        "Earlier financial statements should no longer be relied on",
        "Non-Reliance on Previously Issued Financial Statements or a Related Audit Report or "
        "Completed Interim Review",
    ),
    "5.02": (
        "Change in directors or officers, or officer pay",
        "Departure of Directors or Certain Officers; Election of Directors; Appointment of "
        "Certain Officers; Compensatory Arrangements of Certain Officers",
    ),
}

_ACCESSION = re.compile(r"\d{10}-\d{2}-\d{6}")
_COLUMNS = ("accessionNumber", "form", "filingDate", "reportDate", "items")
# An amendment can carry the date of the event it amends, so its filing date breaks the tie.
_OF_COMPANY = """
SELECT accession, form, filed, event_date, item FROM company_event WHERE cik = ?
 ORDER BY COALESCE(event_date, filed) DESC, filed DESC, accession DESC, item
"""


@dataclass(frozen=True)
class LoadResult:
    companies: int  # with at least one event
    filings: int
    missing: int  # in the graph, but not in the file
    unreadable: int  # files, of which a busy company has several


@dataclass(frozen=True)
class Event:
    """One 8-K or 8-K/A, with those of its items that are in ITEMS."""

    accession: str
    form: str
    filed: str
    event_date: str | None  # of the earliest event reported, as the filer gave it
    items: tuple[str, ...]
    url: str

    @property
    def date(self) -> str:
        return self.event_date or self.filed

    @property
    def amended(self) -> bool:
        return self.form.endswith("/A")


def load_events(conn: sqlite3.Connection, path: Path) -> LoadResult:
    """Replace every company's events from the zip. Either all of it lands, or none of it does."""
    wanted = {row[0] for row in conn.execute("SELECT cik FROM entity WHERE kind = 'company'")}
    found: set[int] = set()
    usable = unreadable = 0
    with conn:
        conn.execute("DELETE FROM company_event")
        for submission in read_submissions(path, wanted, older_filings=True):
            found.add(submission.cik)
            rows = _rows(submission.cik, submission.part, submission.data)
            if rows is None:
                unreadable += 1
                continue
            usable += 1
            conn.executemany(
                """INSERT OR REPLACE INTO company_event
                       (accession, cik, item, form, filed, event_date)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                rows,
            )
        if wanted and not usable:
            raise DatasetError(f"{path.name} has no readable filings of the companies in the graph")
        companies, filings = conn.execute(
            "SELECT COUNT(DISTINCT cik), COUNT(DISTINCT accession) FROM company_event"
        ).fetchone()
    return LoadResult(companies, filings, len(wanted - found), unreadable)


def of_company(conn: sqlite3.Connection, cik: int, limit: int | None = None) -> list[Event]:
    """This company's events, latest first."""
    found: list[Event] = []
    for accession, group in groupby(conn.execute(_OF_COMPANY, (cik,)), lambda row: row[0]):
        if limit is not None and len(found) >= limit:
            break
        rows = list(group)
        found.append(
            Event(
                accession=accession,
                form=rows[0]["form"],
                filed=rows[0]["filed"],
                event_date=rows[0]["event_date"],
                items=tuple(row["item"] for row in rows),
                url=store.filing_url(cik, accession),
            )
        )
    return found


def total(conn: sqlite3.Connection, cik: int) -> int:
    return conn.execute(
        "SELECT COUNT(DISTINCT accession) FROM company_event WHERE cik = ?", (cik,)
    ).fetchone()[0]


def stats(conn: sqlite3.Connection) -> dict[str, Any]:
    """What's loaded and what each item means, or an empty dict when no event is loaded."""
    filings, companies, first, last = conn.execute(
        """SELECT COUNT(DISTINCT accession), COUNT(DISTINCT cik), MIN(filed), MAX(filed)
             FROM company_event"""
    ).fetchone()
    if not filings:
        return {}
    return {
        "filings": filings,
        "companies": companies,
        "first_filed": first,
        "last_filed": last,
        "items": {item: {"label": label, "title": title} for item, (label, title) in ITEMS.items()},
    }


def page_json(conn: sqlite3.Connection, cik: int) -> dict[str, Any]:
    """The entity page's events: nothing at all for an entity without any."""
    found = of_company(conn, cik, EVENTS_PER_PAGE)
    if not found:
        return {}
    return {
        "events": [
            {
                "date": event.date,
                "filed": event.filed,
                "form": event.form,
                "items": list(event.items),
                "acc": event.accession,
                "url": event.url,
            }
            for event in found
        ],
        "events_total": total(conn, cik),
    }


def describe(conn: sqlite3.Connection, cik: int, limit: int = 10) -> list[str]:
    """Lines for `edgar-graph show`: empty for an entity with no events."""
    found = of_company(conn, cik, limit)
    if not found:
        return []
    lines = ["", f"Company events, Form 8-K ({len(found)} most recent of {total(conn, cik):,})"]
    for event in found:
        items = "; ".join(f"{item} {ITEMS[item][0]}" for item in event.items)
        note = "  amended" if event.amended else ""
        lines.append(f"  {event.date}  {items}  filed {event.filed}  {event.accession}{note}")
    return lines


def _rows(cik: int, part: int, data: dict[str, Any] | None) -> list[tuple] | None:
    """Rows for company_event, or None when the file's filings can't be read reliably.

    Filings are parallel arrays. If they don't line up, one filing's item could land on another.
    """
    if data is not None and part == 0:
        try:
            own = int(data["cik"]) == cik
            data = data["filings"]["recent"] if own else None
        except (KeyError, TypeError, ValueError):
            data = None
    if not isinstance(data, dict):
        return None
    columns = [data.get(name) for name in _COLUMNS]
    if not all(isinstance(column, list) for column in columns):
        return None
    rows = []
    try:
        for accession, form, filed, event_date, items in zip(*columns, strict=True):
            if not (isinstance(form, str) and form.startswith("8-K") and isinstance(items, str)):
                continue
            day = iso_date(str(filed or ""))
            if day is None or not _ACCESSION.fullmatch(str(accession)):
                continue
            happened = iso_date(str(event_date or ""))
            codes = dict.fromkeys(item.strip() for item in items.split(","))
            rows += [(accession, cik, item, form, day, happened) for item in codes if item in ITEMS]
    except ValueError:  # columns of different lengths
        return None
    return rows
