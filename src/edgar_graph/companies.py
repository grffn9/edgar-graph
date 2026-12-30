"""Former names, listed tickers and industry, from the SEC's bulk submissions file.

Only companies already in the graph get these details. The file covers people and funds too, but
an individual's entry can hold a home address and past names, so those are never opened. Only the
fields named here are picked out of a company's entry. Addresses and phone numbers are not stored.
"""

import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from edgar_graph import store
from edgar_graph.load import DatasetError, iso_date
from edgar_graph.submissions import read_submissions


@dataclass(frozen=True)
class LoadResult:
    companies: int
    former_names: int
    missing: int  # in the graph, but not in the file
    unreadable: int


@dataclass(frozen=True)
class FormerName:
    name: str
    first: str | None  # dates as the SEC gives them
    last: str | None


@dataclass(frozen=True)
class Profile:
    sic: str | None
    industry: str | None
    listings: tuple[tuple[str, str | None], ...]  # (ticker, exchange)
    former: tuple[FormerName, ...]  # latest first


def load_companies(conn: sqlite3.Connection, path: Path) -> LoadResult:
    """Replace every company's details from the zip. Either all of it lands, or none of it does."""
    wanted = {row[0] for row in conn.execute("SELECT cik FROM entity WHERE kind = 'company'")}
    found = former_names = unreadable = 0
    with conn:
        for table in ("company_detail", "company_listing", "former_name"):
            conn.execute(f"DELETE FROM {table}")
        for submission in read_submissions(path, wanted):
            cik, data = submission.cik, submission.data
            if data and "facts" in data:  # its files have the same names, but none of the details
                raise DatasetError(
                    f"{path.name} is the SEC's company facts file, which `edgar-graph financials` "
                    "reads. Company details are in submissions.zip"
                )
            if data is None or not _is_about(data, cik):
                unreadable += 1
                continue
            found += 1
            former = _former_names(data)
            former_names += len(former)
            conn.execute(
                "INSERT OR REPLACE INTO company_detail (cik, sic, industry) VALUES (?, ?, ?)",
                (cik, _text(data.get("sic")), _text(data.get("sicDescription"))),
            )
            conn.executemany(
                "INSERT OR REPLACE INTO company_listing (cik, ticker, exchange) VALUES (?, ?, ?)",
                [(cik, ticker, exchange) for ticker, exchange in _listings(data)],
            )
            conn.executemany(
                "INSERT INTO former_name (cik, name, first, last) VALUES (?, ?, ?, ?)",
                [(cik, name.name, name.first, name.last) for name in former],
            )
        if wanted and not found:
            raise DatasetError(f"{path.name} has none of the companies in the graph")
    return LoadResult(found, former_names, len(wanted) - found - unreadable, unreadable)


def profile(conn: sqlite3.Connection, entity: store.Entity) -> Profile | None:
    """What the SEC's file says about this company, or None if nothing was loaded for it."""
    row = conn.execute(
        "SELECT sic, industry FROM company_detail WHERE cik = ?", (entity.cik,)
    ).fetchone()
    if row is None or entity.kind != "company":
        return None
    listings = conn.execute(
        "SELECT ticker, exchange FROM company_listing WHERE cik = ? ORDER BY rowid", (entity.cik,)
    )
    former = conn.execute(
        "SELECT name, first, last FROM former_name WHERE cik = ? ORDER BY last DESC, first DESC",
        (entity.cik,),
    )
    return Profile(
        sic=row["sic"],
        industry=row["industry"],
        listings=tuple((ticker, exchange) for ticker, exchange in listings),
        former=tuple(FormerName(*name) for name in former if not _same(name["name"], entity)),
    )


def profile_json(conn: sqlite3.Connection, entity: store.Entity) -> dict[str, Any] | None:
    found = profile(conn, entity)
    if found is None:
        return None
    return {
        "sic": found.sic,
        "industry": found.industry,
        "listings": [list(listing) for listing in found.listings],
        "former": [[name.name, name.first, name.last] for name in found.former],
    }


def search_former(
    conn: sqlite3.Connection, text: str, limit: int = 15
) -> list[tuple[store.Entity, str]]:
    """Companies with a former name that contains every word, with that name, latest first."""
    words = text.lower().split()
    if not words:
        return []
    rows = conn.execute(
        f"""SELECT n.cik, n.name FROM former_name n JOIN entity e ON e.cik = n.cik
             WHERE e.kind = 'company' AND {" AND ".join(["lower(n.name) LIKE ?"] * len(words))}
             ORDER BY n.last DESC, n.name""",
        [f"%{word}%" for word in words],
    )
    found: dict[int, tuple[store.Entity, str]] = {}
    for cik, name in rows:
        if len(found) >= limit:
            break
        entity = store.get_entity(conn, cik)
        if cik not in found and entity and not _same(name, entity):
            found[cik] = (entity, name)
    return list(found.values())


def resolve_former(conn: sqlite3.Connection, name: str) -> store.Entity | None:
    """The company that once had exactly this name, unless more than one did."""
    rows = conn.execute(
        """SELECT DISTINCT n.cik FROM former_name n JOIN entity e ON e.cik = n.cik
            WHERE e.kind = 'company' AND lower(n.name) = lower(?)""",
        (name.strip(),),
    ).fetchall()
    return store.get_entity(conn, rows[0]["cik"]) if len(rows) == 1 else None


def former_index(conn: sqlite3.Connection) -> list[list[Any]]:
    """[cik, former name, ...] per company, for the site's search."""
    rows: dict[int, list[Any]] = {}
    for row in conn.execute(
        """SELECT e.cik, e.name, e.display, e.kind, n.name AS former
             FROM former_name n JOIN entity e ON e.cik = n.cik
            WHERE e.kind = 'company' ORDER BY e.cik, n.last DESC, n.first DESC"""
    ):
        entity = store.Entity(row["cik"], row["name"], row["display"], row["kind"])
        names = rows.setdefault(entity.cik, [entity.cik])
        if row["former"] not in names and not _same(row["former"], entity):
            names.append(row["former"])
    return [names for names in rows.values() if len(names) > 1]


def _is_about(data: dict[str, Any], cik: int) -> bool:
    """The file's name says whose it is; its own `cik` field has to agree."""
    try:
        return int(data["cik"]) == cik
    except (KeyError, TypeError, ValueError):
        return False


def _text(value: Any) -> str | None:
    """The file leaves unknown values as null or an empty string."""
    return str(value).strip() or None if isinstance(value, str | int) else None


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _listings(data: dict[str, Any]) -> list[tuple[str, str | None]]:
    """Tickers and exchanges are parallel lists; an exchange can be null."""
    exchanges = _list(data.get("exchanges"))
    return [
        (ticker, _text(exchanges[i]) if i < len(exchanges) else None)
        for i, raw in enumerate(_list(data.get("tickers")))
        if (ticker := _text(raw))
    ]


def _former_names(data: dict[str, Any]) -> list[FormerName]:
    """Each once, with '1994-01-26T00:00:00.000Z' cut down to its date."""
    found = [
        FormerName(name, *(iso_date((_text(row.get(key)) or "")[:10]) for key in ("from", "to")))
        for row in _list(data.get("formerNames"))
        if isinstance(row, dict) and (name := _text(row.get("name")))
    ]
    return list(dict.fromkeys(found))


def _same(former: str, entity: store.Entity) -> bool:
    """Whether a 'former' name only differs in case or punctuation: APPLE INC, now Apple Inc."""

    def bare(name: str) -> str:
        return re.sub(r"[\W_]+", "", name).casefold()

    return bare(former) in (bare(entity.name), bare(entity.display))
