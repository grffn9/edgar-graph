"""Write the open-data downloads: one dated SQLite file, one CSV per table and a README.

Only the tables and columns listed in PUBLISHED are copied, into a new file, so a table or
column added to the graph later stays private until someone adds it here.
"""

import csv
import json
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from edgar_graph import store

FOLDER = "downloads"
MANIFEST = "index.json"  # what the site reads to know which files to link
LICENSE = "No license stated yet for this data."


@dataclass(frozen=True)
class Table:
    """A table to publish: its name in the graph, what a row is, and each column's meaning."""

    name: str
    about: str
    columns: dict[str, str]


ENTITY = Table(
    "entity",
    "One row per company, person or organization.",
    {
        "cik": "The SEC's ID for this filer (CIK). The only identity used.",
        "name": "Name as filed.",
        "display": "Readable name generated from the filed name. A heuristic.",
        "kind": "company, person or organization. Person or organization is guessed from the name.",
        "ticker": "Trading symbol as typed in the filing, tidied. Blank when none was given.",
        "name_seen": "Filing date the name was last seen (YYYY-MM-DD).",
    },
)
FILING = Table(
    "filing",
    "One row per Form 3, 4 or 5, including amendments.",
    {
        "accession": "The SEC's accession number, which identifies the filing on sec.gov.",
        "form": "Form type: 3, 4 or 5, with /A for an amendment.",
        "filed": "Date filed (YYYY-MM-DD).",
        "period": "Period of report (YYYY-MM-DD).",
        "issuer_cik": "The company the filing is about. Matches entity.cik.",
        "plan_10b5_1": "Rule 10b5-1 plan checkbox: 1 yes, 0 no, blank not answered.",
        "quarter": "The quarterly SEC data set the filing was loaded from.",
    },
)
ROLE = Table(
    "role",
    "One row per insider named on a filing. A joint filing has several.",
    {
        "accession": "Matches filing.accession.",
        "owner_cik": "The insider. Matches entity.cik.",
        "director": "1 if reported as a director, else 0.",
        "officer": "1 if reported as an officer, else 0.",
        "ten_pct": "1 if reported as a 10% owner, else 0.",
        "other": "1 if reported as another kind of insider, else 0.",
    },
)
TXN = Table(
    "txn",
    "One row per transaction reported on a filing. Join role on accession for who reported it.",
    {
        "accession": "Matches filing.accession.",
        "derivative": "1 for a derivative such as an option or RSU, 0 for the stock itself.",
        "seq": "The SEC data set's row number. Unique with accession and derivative.",
        "date": "Transaction date (YYYY-MM-DD).",
        "code": "SEC transaction code, such as P for a purchase or S for a sale.",
        "shares": "Number of shares or derivative units.",
        "price": "Reported price per share in US dollars, unchecked.",
        "acq_disp": "A if acquired, D if disposed of.",
        "shares_after": "Shares or units owned after the transaction.",
        "ownership": "D if held directly, I if indirectly.",
    },
)
LINK = Table(
    "link",
    "One row per insider and company: a summary of role and filing.",
    {
        "owner_cik": "The insider. Matches entity.cik.",
        "issuer_cik": "The company. Matches entity.cik.",
        "director": "1 if any loaded filing reported a director, else 0.",
        "officer": "1 if any loaded filing reported an officer, else 0.",
        "ten_pct": "1 if any loaded filing reported a 10% owner, else 0.",
        "other": "1 if any loaded filing reported another kind of insider, else 0.",
        "first_filed": "Date of the first loaded filing (YYYY-MM-DD).",
        "last_filed": "Date of the latest loaded filing (YYYY-MM-DD).",
        "filings": "Number of loaded filings.",
    },
)

# The allow list: add a Table here to publish it, remove it to stop. Left out on purpose are
# filing.remarks, role.title, link.title and txn.security, which are free text typed by filers
# and could hold anything, and load_log, which holds the names of local files.
PUBLISHED: tuple[Table, ...] = (
    ENTITY,
    FILING,
    ROLE,
    TXN,
    LINK,
)

LIMITS = (
    "Only the loaded filings are covered. Someone who filed nothing in that period is missing.",
    "Facts are as filed. Filings can contain mistakes, and these files don't correct them.",
    "Prices are typed by hand and are not checked here. Some are totals or typing errors.",
    "An amended filing (form ending in /A) is listed as well as the one it corrects, so adding "
    "up transactions can count a trade twice. So can one trade reported on several filings.",
    "People and organizations are identified only by CIK, never matched by name.",
    "Street addresses, CUSIPs, remarks, footnotes, officer titles and security names are left out.",
    "Nothing here is investment advice.",
)

# A second check behind the allow list, on column names that must never be published.
_REFUSED = re.compile(
    r"street|address|addr|(^|_)city|zip|post(al|_?code)|cusip"
    r"|remark|footnote|comment|narrative|explanation|phone|email",
    re.IGNORECASE,
)


class DownloadError(ValueError):
    """The allow list asks for something that can't or mustn't be published."""


@dataclass(frozen=True)
class DownloadResult:
    out_dir: Path
    files: tuple[Path, ...]
    bytes: int


def check_tables(conn: sqlite3.Connection, tables: tuple[Table, ...]) -> None:
    """Refuse private columns, and columns or tables the graph doesn't have."""
    for table in tables:
        have = {row[1] for row in conn.execute(f'PRAGMA table_info("{table.name}")')}
        if not have:
            raise DownloadError(f"There is no table named {table.name} to publish")
        for column, meaning in table.columns.items():
            if _REFUSED.search(column):
                raise DownloadError(f"{table.name}.{column} must not be published")
            if column not in have:
                raise DownloadError(f"There is no column {table.name}.{column} to publish")
            if not meaning.strip():
                raise DownloadError(f"{table.name}.{column} needs a description")


def write_downloads(
    conn: sqlite3.Connection, site_dir: Path, tables: tuple[Table, ...] = PUBLISHED
) -> DownloadResult:
    """Write the files to <site_dir>/downloads, plus the index.json the site links them from.

    Building again on the same day replaces that day's files. Earlier days' files are kept.
    """
    check_tables(conn, tables)
    now = datetime.now(UTC)
    out_dir = Path(site_dir) / FOLDER
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = f"edgar-graph-{now.date().isoformat()}"
    # The manifest goes first and comes back last, so the site never links a half-written set.
    (out_dir / MANIFEST).unlink(missing_ok=True)
    for old in out_dir.glob(f"{stem}*"):
        old.unlink()

    database = out_dir / f"{stem}.sqlite"
    conn.execute("BEGIN")  # one snapshot, even if a load runs meanwhile
    try:
        stats = store.stats(conn)
        with closing(sqlite3.connect(database)) as target:
            rows = {
                t.name: _copy(conn, target, t, out_dir / f"{stem}-{t.name}.csv") for t in tables
            }
            target.commit()
    finally:
        conn.rollback()

    about = {
        "generated": now.isoformat(timespec="seconds"),
        "quarters": stats["quarters"],
        "first_filed": stats["first_filed"],
        "last_filed": stats["last_filed"],
        "license": LICENSE,
        "limits": list(LIMITS),
    }
    readme = out_dir / f"{stem}-README.txt"
    readme.write_text(_readme(about, tables, rows), encoding="utf-8")
    manifest = {
        **about,
        "database": _file(database),
        "readme": _file(readme),
        "tables": [
            {
                "name": table.name,
                "about": table.about,
                "rows": rows[table.name],
                "columns": table.columns,
                "csv": _file(out_dir / f"{stem}-{table.name}.csv"),
            }
            for table in tables
        ],
    }
    (out_dir / MANIFEST).write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    written = (database, *(out_dir / f"{stem}-{t.name}.csv" for t in tables), readme)
    return DownloadResult(out_dir, written, sum(path.stat().st_size for path in written))


def _copy(
    conn: sqlite3.Connection, target: sqlite3.Connection, table: Table, csv_path: Path
) -> int:
    """Copy one table's listed columns to the new database and a CSV. Returns the row count."""
    info = [row for row in conn.execute(f'PRAGMA table_info("{table.name}")')]
    types = {row[1]: row[2] for row in info}
    key = [row[1] for row in sorted(info, key=lambda row: row[5]) if row[5]]
    columns = list(table.columns)
    listed = ", ".join(f'"{column}"' for column in columns)
    definition = ", ".join(f'"{column}" {types[column]}' for column in columns)
    order = ""
    if key and set(key) <= set(columns):
        keys = ", ".join(f'"{column}"' for column in key)
        definition += f", PRIMARY KEY ({keys})"
        order = f" ORDER BY {keys}"
    target.execute(f'CREATE TABLE "{table.name}" ({definition})')

    insert = f'INSERT INTO "{table.name}" VALUES ({", ".join("?" * len(columns))})'
    count = 0
    with csv_path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(columns)
        for row in conn.execute(f'SELECT {listed} FROM "{table.name}"{order}'):
            values = tuple(row)
            target.execute(insert, values)
            writer.writerow(values)
            count += 1
    return count


def _file(path: Path) -> dict[str, Any]:
    return {"name": path.name, "bytes": path.stat().st_size}


def _readme(about: dict[str, Any], tables: tuple[Table, ...], rows: dict[str, int]) -> str:
    lines = [
        "EDGAR Graph open data",
        "",
        f"Built:         {about['generated']}",
        f"Loaded period: {', '.join(about['quarters'])}, "
        f"filed {about['first_filed']} to {about['last_filed']}",
        "Source:        SEC insider transactions data sets (Forms 3, 4 and 5)",
        f"License:       {about['license']}",
        "",
        "The SQLite file and the CSV files (UTF-8) hold the same tables. A blank CSV field means",
        "the value is missing.",
        "",
        "KNOWN LIMITS",
        "",
        *(f"- {limit}" for limit in about["limits"]),
        "",
        "TABLES AND COLUMNS",
    ]
    for table in tables:
        width = max(map(len, table.columns))
        lines += ["", f"{table.name} ({rows[table.name]:,} rows)", table.about]
        lines += [f"  {column:<{width}}  {text}" for column, text in table.columns.items()]
    return "\n".join(lines) + "\n"
