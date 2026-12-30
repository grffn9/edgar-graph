"""Top up the graph with filings the quarterly data sets don't hold yet.

The EDGAR daily index names each day's filings. Every Form 3, 4 and 5 in it is fetched once and
its ownership XML is turned into the same rows load.py makes. Form 144 notices are fetched the
same way and go to form144.py's own tables. Rows from Forms 3, 4 and 5 are labelled with their
quarter, so loading that quarter's data set later replaces them. Fetched filings are parsed in
memory and never written to disk, because their headers hold street addresses.
"""

import json
import re
import sqlite3
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from edgar_graph import form144, load, sec, store

FORMS = load.FORMS | form144.FORMS
ARCHIVES = "https://www.sec.gov/Archives/"
_INDEX_NAME = re.compile(r"^master\.(\d{8})\.idx(?:\.gz)?$")
_ACCESSION = re.compile(r"(\d{10}-\d{2}-\d{6})\.txt$")
_OWNERSHIP_XML = re.compile(r"<ownershipDocument[\s>].*?</ownershipDocument>", re.DOTALL)


class FilingError(ValueError):
    """One filing that can't be read. It is skipped and recorded; the rest still load."""


@dataclass(frozen=True)
class IndexEntry:
    accession: str
    form: str
    path: str


@dataclass
class Rows:
    """The same tuples load.py inserts, gathered over any number of filings."""

    filings: dict[str, tuple] = field(default_factory=dict)
    issuers: dict[int, tuple] = field(default_factory=dict)
    owners: dict[int, tuple] = field(default_factory=dict)
    roles: list[tuple] = field(default_factory=list)
    trades: list[tuple] = field(default_factory=list)


@dataclass(frozen=True)
class DayResult:
    day: str
    filings: int
    transactions: int
    skipped: int
    notices: int = 0


def quarter_of(day: date) -> str:
    return f"{day.year}q{(day.month - 1) // 3 + 1}"


def _folder(quarter: str) -> str:
    return f"{ARCHIVES}edgar/daily-index/{quarter[:4]}/QTR{quarter[-1]}/"


def published_days(client: sec.SecClient, since: date, until: date) -> list[tuple[date, str]]:
    """(day, index URL) for each daily index the SEC lists in the range, oldest first.

    The folder listing is read first because weekends and holidays have no index.
    """
    found: dict[date, str] = {}
    year, number = since.year, (since.month - 1) // 3 + 1
    while (year, number) <= (until.year, (until.month - 1) // 3 + 1):
        folder = _folder(f"{year}q{number}")
        try:
            listing = json.loads(client.get(folder + "index.json"))
            names = [str(item["name"]) for item in listing["directory"]["item"]]
        except sec.NotFound:
            names = []  # the quarter's first index isn't out yet
        except (ValueError, KeyError, TypeError) as err:
            raise sec.SecError(f"Could not read the SEC's list of daily indexes: {folder}") from err
        for name in names:
            match = _INDEX_NAME.match(name)
            if match and (iso := load.iso_date(_dashed(match.group(1)))):
                day = date.fromisoformat(iso)
                if since <= day <= until:
                    found.setdefault(day, folder + name)
        year, number = (year, number + 1) if number < 4 else (year + 1, 1)
    return sorted(found.items())


def _dashed(text: str) -> str:
    return f"{text[:4]}-{text[4:6]}-{text[6:]}" if len(text) == 8 and text.isdigit() else text


def parse_index(text: str, forms: frozenset[str] = FORMS) -> list[IndexEntry]:
    """Filings on these forms in a master index, once each.

    The index repeats a filing for its issuer and for every owner or seller, so rows are
    merged by accession.
    """
    entries: dict[str, IndexEntry] = {}
    for line in text.splitlines():
        parts = [part.strip() for part in line.split("|")]
        if len(parts) != 5 or parts[2] not in forms:
            continue
        match = _ACCESSION.search(parts[4])
        if match and parts[4].startswith("edgar/data/"):
            entries.setdefault(match.group(1), IndexEntry(match.group(1), parts[2], parts[4]))
    return list(entries.values())


def _text(node: ET.Element | None, path: str) -> str:
    found = node.find(path) if node is not None else None
    return " ".join((found.text or "").split()) if found is not None else ""


def _date(node: ET.Element, path: str) -> str | None:
    return load.iso_date(_text(node, path)[:10])  # some dates carry a zone: 2026-10-01-05:00


def add_filing(rows: Rows, submission: str, accession: str, filed: str) -> None:
    """Parse one full submission's ownership XML and add its rows. Raises FilingError."""
    match = _OWNERSHIP_XML.search(submission)
    if not match:
        raise FilingError("no ownership XML")
    if "<!DOCTYPE" in match.group(0) or "<!ENTITY" in match.group(0):
        raise FilingError("declares XML entities")
    try:
        root = ET.fromstring(match.group(0))
    except ET.ParseError as err:
        raise FilingError("malformed XML") from err
    form = _text(root, "documentType")
    issuer = _text(root, "issuer/issuerCik")
    if form not in load.FORMS:
        raise FilingError(f"unexpected document type {form[:20]!r}")
    if not _is_cik(issuer):
        raise FilingError("no issuer CIK")

    roles: dict[int, tuple] = {}
    names: dict[int, str] = {}
    for owner in root.findall("reportingOwner"):
        cik = _text(owner, "reportingOwnerId/rptOwnerCik")
        if not _is_cik(cik):
            continue
        relation = owner.find("reportingOwnerRelationship")
        flags = [
            load.flag(_text(relation, tag)) or 0
            for tag in ("isDirector", "isOfficer", "isTenPercentOwner", "isOther")
        ]
        title = _text(relation, "officerTitle") or _text(relation, "otherText") or None
        roles[int(cik)] = (accession, int(cik), *flags, title)
        names[int(cik)] = _text(owner, "reportingOwnerId/rptOwnerName")
    if not roles:
        raise FilingError("no reporting owner CIK")

    rows.filings[accession] = (
        accession,
        form,
        filed,
        _date(root, "periodOfReport"),
        int(issuer),
        None if form.startswith("3") else load.flag(_text(root, "aff10b5One")),
        _text(root, "remarks") or None,
        _date(root, "dateOfOriginalSubmission"),
    )
    load.note_issuer(
        rows.issuers,
        int(issuer),
        filed,
        _text(root, "issuer/issuerName"),
        _text(root, "issuer/issuerTradingSymbol"),
    )
    for owner_cik, name in names.items():
        load.note_owner(rows.owners, owner_cik, filed, name)
    rows.roles.extend(roles.values())
    for table, kind, derivative in (
        ("nonDerivativeTable", "nonDerivativeTransaction", 0),
        ("derivativeTable", "derivativeTransaction", 1),
    ):
        for seq, trade in enumerate(root.findall(f"{table}/{kind}"), start=1):
            rows.trades.append(_trade(trade, accession, derivative, seq))


def _number(text: str) -> float | None:
    """The XML allows 4 decimals and the data sets keep 2, so both routes must store 2."""
    value = load.number(text)
    if value is None or abs(value) >= 1e15:  # beyond any real share count or price
        return None
    return float(Decimal(repr(value)).quantize(Decimal("0.01"), ROUND_HALF_UP))


def _is_cik(text: str) -> bool:
    return text.isascii() and text.isdigit() and 0 < int(text) <= 9_999_999_999


def _trade(node: ET.Element, accession: str, derivative: int, seq: int) -> tuple:
    amounts = "transactionAmounts/"
    return (
        accession,
        derivative,
        seq,
        _text(node, "securityTitle/value") or None,
        _date(node, "transactionDate/value"),
        _text(node, "transactionCoding/transactionCode") or None,
        _number(_text(node, amounts + "transactionShares/value")),
        _number(_text(node, amounts + "transactionPricePerShare/value")),
        _text(node, amounts + "transactionAcquiredDisposedCode/value") or None,
        _number(_text(node, "postTransactionAmounts/sharesOwnedFollowingTransaction/value")),
        _text(node, "ownershipNature/directOrIndirectOwnership/value") or None,
    )


def load_day(
    conn: sqlite3.Connection,
    client: sec.SecClient,
    day: date,
    index_url: str,
    progress: Callable[[int, int], Any] | None = None,
    rebuild: bool = True,
    forms: frozenset[str] = FORMS,
) -> DayResult:
    """Load one day's filings on `forms`: load.FORMS, form144.FORMS or both.

    Rebuilding links and amendment matches covers the whole graph, so a run of several days passes
    rebuild=False and calls store.refresh_derived once at the end.

    If sec.gov fails partway, what was fetched is kept and the day isn't marked done, so the next
    run fetches only what is missing.
    """
    entries = parse_index(sec.text(client.get(index_url)), forms)
    have = {
        row[0]
        for table in ("filing", "form144_notice")
        for row in conn.execute(f"SELECT accession FROM {table}")
    }
    rows, notices = Rows(), form144.Rows()
    skipped: list[tuple] = []
    skipped_notices: list[tuple] = []
    failure: sec.SecError | None = None
    todo = [entry for entry in entries if entry.accession not in have]
    for done, entry in enumerate(todo, start=1):
        is_notice = entry.form in form144.FORMS
        unread = skipped_notices if is_notice else skipped
        try:
            submission = sec.text(client.get(ARCHIVES + entry.path))
            if is_notice:
                form144.add_notice(notices, submission, entry.accession, day.isoformat())
            else:
                add_filing(rows, submission, entry.accession, day.isoformat())
        except sec.NotFound:
            unread.append((entry.accession, day.isoformat(), "not found on sec.gov"))
        except (FilingError, form144.NoticeError) as err:
            unread.append((entry.accession, day.isoformat(), str(err)))
        except sec.SecError as err:
            failure = err
            break
        if progress and done % 100 == 0:
            progress(done, len(todo))
    with conn:
        load.insert_rows(
            conn,
            quarter_of(day),
            rows.filings,
            rows.issuers,
            rows.owners,
            rows.roles,
            rows.trades,
        )
        if forms >= load.FORMS:
            conn.execute("DELETE FROM skipped WHERE day = ?", (day.isoformat(),))
            conn.executemany("INSERT OR REPLACE INTO skipped VALUES (?, ?, ?)", skipped)
            if failure is None:
                conn.execute("INSERT OR REPLACE INTO daily_log VALUES (?)", (day.isoformat(),))
        if forms >= form144.FORMS:
            form144.insert_rows(conn, notices)
            form144.finish_day(conn, day.isoformat(), skipped_notices, complete=failure is None)
        if rebuild:
            store.rebuild_derived(conn)
        elif rows.filings:
            store.mark_stale(conn)
    if failure is not None:
        raise failure
    return DayResult(
        day.isoformat(),
        len(rows.filings),
        len(rows.trades),
        len(skipped) + len(skipped_notices),
        len(notices.notices),
    )
