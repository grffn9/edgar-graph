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

from edgar_graph import events, form144, formd, store

FOLDER = "downloads"
MANIFEST = "index.json"  # what the site reads to know which files to link
LICENSE = "No license stated yet for this data."


@dataclass(frozen=True)
class Table:
    """A table to publish: its name in the graph, what a row is, and each column's meaning."""

    name: str
    about: str
    columns: dict[str, str]
    optional: bool = False  # left out of a build while empty, because its source is optional


ENTITY = Table(
    "entity",
    "One row per company, person or organization.",
    {
        "cik": "The SEC's ID for this filer (CIK). The only identity used.",
        "name": "Name as filed. For someone seen only on Form 144, the name typed on the notice.",
        "display": "Readable name generated from the filed name. A heuristic.",
        "kind": "company, person or organization. For insiders, person or organization "
        "is guessed from the name. A Form D issuer that is a fund is an organization.",
        "ticker": "Trading symbol as typed in the filing, tidied. Blank when none was given.",
        "name_seen": "Filing date the name was last seen (YYYY-MM-DD). Blank when only a Form 144 "
        "gives it.",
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
        "original_filed": "On an amendment, the date the filing it amends was filed, as reported "
        "(YYYY-MM-DD).",
        "quarter": "The quarterly SEC data set the filing was loaded from. For a filing read from "
        "the EDGAR daily index instead, the quarter it was filed in.",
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
        "seq": "The SEC data set's row number, or the row's place on the form when read from the "
        "EDGAR daily index. Unique with accession and derivative.",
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
SUPERSEDED = Table(
    "superseded",
    "One row per transaction that a later amendment appears to restate. An automatic match, "
    "which can be wrong.",
    {
        "accession": "The filing with the earlier version. Matches filing.accession.",
        "derivative": "With accession and seq, matches one row of txn.",
        "seq": "With accession and derivative, matches one row of txn.",
        "by_accession": "The latest amendment that restates it. Matches filing.accession.",
    },
    optional=True,
)
AMENDED = Table(
    "amended",
    "One row per filing that a later amendment appears to amend, whether or not its transactions "
    "were matched.",
    {
        "accession": "The amended filing. Matches filing.accession.",
        "by_accession": "Its latest amendment. Matches filing.accession.",
    },
    optional=True,
)
FORM144_NOTICE = Table(
    "form144_notice",
    "One row per Form 144, a notice of a proposed sale, including amendments. Not a sale.",
    {
        "accession": "The SEC's accession number, which identifies the notice on sec.gov.",
        "form": "Form type: 144, or 144/A for an amendment.",
        "filed": "Date filed (YYYY-MM-DD).",
        "issuer_cik": "The company whose stock may be sold. Matches entity.cik.",
        "seller_cik": "The CIK the notice was filed under as seller. Matches entity.cik.",
        "amends": "Accession number of the notice an amendment says it amends.",
        "plan_dates": "Adoption dates of the Rule 10b5-1 plans it names (YYYY-MM-DD), separated by "
        "spaces.",
    },
    optional=True,
)
FORM144_LINE = Table(
    "form144_line",
    "One row per class of stock on a Form 144. What the filer plans to sell, not what was sold.",
    {
        "accession": "Matches form144_notice.accession.",
        "seq": "The row's place on the notice.",
        "units": "Number of shares or units proposed for sale.",
        "value": "The filer's estimate of their market value in US dollars.",
        "sale_date": "Approximate date the filer plans to sell (YYYY-MM-DD).",
    },
    optional=True,
)

COMPANY_DETAIL = Table(
    "company_detail",
    "One row per company found in the SEC's bulk submissions file.",
    {
        "cik": "The company. Matches entity.cik.",
        "sic": "Standard Industrial Classification code the SEC lists for the company.",
        "industry": "The SEC's description of that code.",
    },
    optional=True,
)
COMPANY_LISTING = Table(
    "company_listing",
    "One row per ticker the SEC lists for a company.",
    {
        "cik": "The company. Matches entity.cik.",
        "ticker": "Trading symbol.",
        "exchange": "Where it is listed. Blank when the SEC gives none.",
    },
    optional=True,
)
FORMER_NAME = Table(
    "former_name",
    "One row per former name of a company. Never of a person or fund.",
    {
        "cik": "The company. Matches entity.cik.",
        "name": "Former name. It can differ from the current one only in case or punctuation.",
        "first": "First date the SEC gives for the name (YYYY-MM-DD).",
        "last": "Last date the SEC gives for the name (YYYY-MM-DD).",
    },
    optional=True,
)
COMPANY_EVENT = Table(
    "company_event",
    "One row per item reported on a company's Form 8-K, for a few items only.",
    {
        "accession": "The SEC's accession number, which identifies the filing on sec.gov.",
        "cik": "The company. Matches entity.cik.",
        "item": "Form 8-K item number: "
        + "; ".join(f"{item} {title}" for item, (_, title) in events.ITEMS.items())
        + ".",
        "form": "Form type: 8-K or a variant such as 8-K12B, with /A for an amendment.",
        "filed": "Date filed (YYYY-MM-DD).",
        "event_date": "Date of the earliest event the filing reports (YYYY-MM-DD).",
    },
    optional=True,
)
FINANCIAL = Table(
    "financial",
    "One row per company, figure, unit and year, from its annual reports.",
    {
        "cik": "The company. Matches entity.cik.",
        "figure": "revenue, net_income or shares_outstanding.",
        "unit": "Currency code such as USD, or shares.",
        "period_start": "First day of the year covered (YYYY-MM-DD). Blank for a share count.",
        "period_end": "Last day of the year covered, or the date of a share count (YYYY-MM-DD).",
        "value": "The figure, from the latest annual report that gives it.",
        "tag": "The XBRL tag the company filed it under. Companies differ in which one they use.",
        "accession": "The SEC's accession number of the filing that gave the value.",
        "form": "Form type of that filing, such as 10-K.",
        "filed": "Date that filing was filed (YYYY-MM-DD).",
        "earlier_value": "The last different value an earlier annual report gave for the same tag "
        "and period. Blank when none did.",
        "earlier_accession": "Accession number of that earlier report.",
        "earlier_form": "Form type of that earlier report.",
        "earlier_filed": "Date that earlier report was filed (YYYY-MM-DD).",
    },
    optional=True,
)
AUDITOR = Table(
    "auditor",
    "One row per annual report and audit firm: the company was audited by that firm.",
    {
        "accession": "The SEC's accession number of the annual report.",
        "cik": "The company. Matches entity.cik.",
        "firm_id": "The auditor's ID at the Public Company Accounting Oversight Board (PCAOB), as "
        "filed.",
        "form": "Form type, such as 10-K, with /A for an amendment.",
        "filed": "Date filed (YYYY-MM-DD).",
        "period": "Balance sheet date (YYYY-MM-DD), which the SEC may round to a month end.",
        "data_set": "The SEC data set the report was loaded from: a quarter or a month.",
    },
    optional=True,
)
FORMD_FILING = Table(
    "formd_filing",
    "One row per Form D notice of a private offering, including amendments.",
    {
        "accession": "The SEC's accession number, which identifies the notice on sec.gov.",
        "form": "Form type: D, or D/A for an amendment.",
        "filed": "Date filed (YYYY-MM-DD).",
        "previous": "Accession number of the notice an amendment says it amends.",
        "offering": "Accession number of the first loaded notice of the same fundraise. Notices "
        "that share it are versions of one offering.",
        "issuer_cik": "The primary issuer. Matches entity.cik.",
        "industry": "Industry group ticked on the form.",
        "fund_type": "Kind of fund, for a pooled investment fund.",
        "securities": "Types of securities offered, separated by semicolons.",
        "exemptions": "Codes of the exemptions claimed, as filed. 06b is Rule 506(b).",
        "first_sale": "Date of the first sale (YYYY-MM-DD).",
        "yet_to_occur": "1 if the first sale had yet to occur, else 0.",
        "amount": "Total offering amount in US dollars. Blank when indefinite or not given.",
        "indefinite": "1 if the total offering amount is indefinite, else 0.",
        "sold": "Total amount sold so far in US dollars.",
        "minimum": "Minimum investment accepted from an outside investor in US dollars.",
        "investors": "Number of investors so far.",
        "quarter": "The quarterly Form D data set the notice was loaded from.",
    },
    optional=True,
)
FORMD_ISSUER = Table(
    "formd_issuer",
    "One row per issuer named on a Form D notice. A joint notice has several.",
    {
        "accession": "Matches formd_filing.accession.",
        "cik": "The issuer. Matches entity.cik.",
    },
    optional=True,
)
WIKIDATA_ITEM = Table(
    "wikidata_item",
    "One row per entity with a Wikidata item. From Wikidata, not the SEC.",
    {
        "cik": "The entity. Matches entity.cik, and the CIK that Wikidata lists (P5531).",
        "item": "Wikidata item ID. Its page is https://www.wikidata.org/wiki/ plus this ID.",
        "lei": "Legal entity ID that Wikidata lists (P1278), with a source and one-to-one with "
        "the CIK. Always blank for a person.",
    },
    optional=True,
)
GLEIF_PARENT = Table(
    "gleif_parent",
    "One row per parent of a company or fund. From GLEIF, not the SEC.",
    {
        "cik": "The company or fund. Matches entity.cik.",
        "lei": "Its legal entity ID, taken from wikidata_item.",
        "relation": "direct for the closest parent that consolidates its accounts, ultimate for "
        "the highest one.",
        "parent_lei": "The parent's legal entity ID.",
    },
    optional=True,
)

# The allow list: add a Table here to publish it, remove it to stop. Left out on purpose are
# filing.remarks, role.title, link.title, txn.security, auditor.name,
# form144_notice.account and form144_line.security, which are free text typed by filers and could
# hold anything;
# formd_person, which names people the SEC gives no ID for, with notes typed by filers; load_log
# and formd_load, which hold the names of local files; and daily_log, skipped, form144_day and
# form144_skipped, which only track the daily top-up. The README sums up the days loaded.
PUBLISHED: tuple[Table, ...] = (
    ENTITY,
    FILING,
    ROLE,
    TXN,
    LINK,
    SUPERSEDED,
    AMENDED,
    COMPANY_DETAIL,
    COMPANY_LISTING,
    FORMER_NAME,
    COMPANY_EVENT,
    FINANCIAL,
    AUDITOR,
    FORMD_FILING,
    FORMD_ISSUER,
    FORM144_NOTICE,
    FORM144_LINE,
    WIKIDATA_ITEM,
    GLEIF_PARENT,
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
AMENDMENT_LIMITS = (
    "The tables superseded and amended come from an automatic match and can be wrong. Leaving out "
    "the transactions listed in superseded avoids most, not all, double counting of amendments.",
)
DAILY_LIMITS = (
    "Filings newer than the last quarterly data set come from the EDGAR daily index. Days in "
    "between may be missing, and filings that couldn't be read are left out.",
)
FORM_144_LIMITS = (
    "A Form 144 is a plan to sell, not a sale. The shares may never be sold, and any sale an "
    "insider made is in txn. The two are not matched, so don't add them together.",
    "A 144/A is listed as well as the notice it amends, and a notice filed twice is listed twice.",
    "Only the days read from the EDGAR daily index have Form 144 notices. The names of the "
    "accounts the stock is sold for are left out.",
)
FORM_D_LIMITS = (
    "A Form D amendment is listed as well as the notice it amends. To count each fundraise once, "
    "keep only the latest notice for each value of formd_filing.offering.",
    "The people a Form D notice names are left out: the SEC's data gives no ID for them.",
)
DETAIL_LIMITS = (
    "Industries, listed tickers and former names are the SEC's record of a company on the day "
    "they were loaded, not on the date of any filing.",
)
EVENT_LIMITS = (
    "An event is the item number a company reported under on Form 8-K. It doesn't say who or what "
    "was involved. An event dated near a transaction is not shown to have anything to do with it.",
    "An amended 8-K (form ending in /A) is listed as well as the one it amends.",
)
FINANCIAL_LIMITS = (
    "Annual figures come from XBRL data in annual reports (10-K, 10-KT, 20-F, 40-F and their "
    "amendments), never from quarterly reports. Years shorter or longer than usual are left out.",
    "Companies choose their own XBRL tag, so two companies' revenue or net income may not mean "
    "the same thing. A blank is left where no listed tag gives a total, as at many banks.",
    "Share counts are as of the date given and are not adjusted for later stock splits. "
    "Companies that report each share class separately often have none.",
)
AUDITOR_LIMITS = (
    "Auditors are identified only by PCAOB firm ID. The name a report gives is left out, and a "
    "report without an ID is missing. Reports give one for periods ending after 15 December 2021.",
)
OUTSIDE_LIMITS = (
    "Tables named wikidata_* and gleif_* come from outside the SEC. Both sources publish under "
    "CC0. Neither endorses these files.",
    "Wikidata is edited by volunteers. Its items are matched by CIK only, never by name, and a "
    "CIK that several items share is left out.",
)

# A second check behind the allow list, on column names that must never be published.
_REFUSED = re.compile(
    r"street|address|addr|(^|_)city|zip|post(al|_?code)|cusip"
    r"|remark|footnote|comment|narrative|explanation|phone|email",
    re.IGNORECASE,
)
_REFUSED_TABLES = frozenset({"formd_person"})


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
        if table.name in _REFUSED_TABLES:
            raise DownloadError(f"{table.name} must not be published")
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

    Optional tables that hold nothing yet are left out. Building again on the same day replaces
    that day's files. Earlier days' files are kept.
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
        tables = tuple(t for t in tables if not t.optional or _has_rows(conn, t))
        stats = store.stats(conn)
        form_d = formd.stats(conn) if FORMD_FILING in tables else {}
        planned = form144.stats(conn) if FORM144_NOTICE in tables else {}
        with closing(sqlite3.connect(database)) as target:
            rows = {
                t.name: _copy(conn, target, t, out_dir / f"{stem}-{t.name}.csv") for t in tables
            }
            target.commit()
    finally:
        conn.rollback()

    topped_up = bool(stats["daily_days"] or stats["partial_days"])
    details = COMPANY_DETAIL in tables
    has_events = COMPANY_EVENT in tables
    has_figures = FINANCIAL in tables
    has_auditors = AUDITOR in tables
    limits = [
        *LIMITS,
        *(AMENDMENT_LIMITS if SUPERSEDED in tables or AMENDED in tables else ()),
        *(DAILY_LIMITS if topped_up else ()),
        *(FORM_144_LIMITS if planned else ()),
        *(FORM_D_LIMITS if form_d else ()),
        *(DETAIL_LIMITS if details else ()),
        *(EVENT_LIMITS if has_events else ()),
        *(FINANCIAL_LIMITS if has_figures else ()),
        *(AUDITOR_LIMITS if has_auditors else ()),
        *(OUTSIDE_LIMITS if WIKIDATA_ITEM in tables else ()),
    ]
    sources = ["SEC insider transactions data sets (Forms 3, 4 and 5)"]
    if topped_up:
        sources.append("SEC EDGAR daily index and the filings it lists (Forms 3, 4 and 5)")
    if planned:
        sources.append("SEC EDGAR daily index and the notices it lists (Form 144)")
    if form_d:
        sources.append("SEC Form D data sets")
    if details:
        sources.append("SEC bulk submissions file (industries, listed tickers, former names)")
    if has_events:
        sources.append("SEC bulk submissions file (item numbers of Form 8-K filings)")
    if has_figures:
        sources.append("SEC company facts file (annual figures from XBRL)")
    if has_auditors:
        sources.append("SEC Financial Statement and Notes data sets (auditors' PCAOB firm IDs)")
    if WIKIDATA_ITEM in tables:
        sources.append("Wikidata, wikidata.org (Wikidata items, legal entity IDs)")
    if GLEIF_PARENT in tables:
        sources.append("GLEIF, gleif.org (parent companies)")
    about = {
        "generated": now.isoformat(timespec="seconds"),
        "quarters": stats["quarters"],
        "first_filed": stats["first_filed"],
        "last_filed": stats["last_filed"],
        **{key: stats[key] for key in ("daily_days", "daily_first", "daily_last")},
        **{key: stats[key] for key in ("partial_days", "skipped")},
        "form144": planned or None,
        "form_d": {key: form_d[key] for key in ("quarters", "first_filed", "last_filed")}
        if form_d
        else None,
        "sources": sources,
        "license": LICENSE,
        "limits": limits,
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


def _has_rows(conn: sqlite3.Connection, table: Table) -> bool:
    return conn.execute(f'SELECT 1 FROM "{table.name}" LIMIT 1').fetchone() is not None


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


def _days(count: int, first: str | None = None, last: str | None = None) -> str:
    text = f"{count:,} filing day{'' if count == 1 else 's'}"
    if first == last:
        return f"{text} ({first})" if first else text
    return f"{text} from {first} to {last}"


def period(loaded: dict[str, Any]) -> str:
    """The quarters loaded, any days on top of them, and the filing dates they span."""
    parts = [", ".join(loaded["quarters"])] if loaded["quarters"] else []
    if loaded.get("daily_days"):
        parts.append(_days(loaded["daily_days"], loaded["daily_first"], loaded["daily_last"]))
    if loaded.get("partial_days"):
        parts.append(f"part of {_days(loaded['partial_days'])}")
    return f"{' plus '.join(parts)}, filed {loaded['first_filed']} to {loaded['last_filed']}"


def _readme(about: dict[str, Any], tables: tuple[Table, ...], rows: dict[str, int]) -> str:
    form_d, planned = about["form_d"], about["form144"]
    lines = [
        "EDGAR Graph open data",
        "",
        f"Built:         {about['generated']}",
        f"Loaded period: {period(about)}",
        *([f"Form D period: {period(form_d)}"] if form_d else []),
        *(
            [f"Form 144 days: {_days(planned['days'], planned['first'], planned['last'])}"]
            if planned
            else []
        ),
        f"Source:        {about['sources'][0]}",
        *(f"               {source}" for source in about["sources"][1:]),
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
