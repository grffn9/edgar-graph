"""Who audited a company's annual report, from the SEC's Financial Statement and Notes data sets.

Since late 2021 an annual report tags its auditor's name, office and PCAOB firm ID on the cover
page (`dei:AuditorName`, `dei:AuditorLocation`, `dei:AuditorFirmId`). The firm ID is text in the
SEC's schema, so it isn't among the numbers in `companyfacts.zip`. These data sets have a table
of text facts, TXT. docs/auditor-and-pay-data.md gives the sources, and says why pay versus
performance isn't read.

The rules here:

- The PCAOB's firm ID is the auditor's identity. A name is kept only as the label the filing gave
  beside that ID. A report that gives a name and no usable ID adds nothing.
- Only facts about the filer as a whole count: not those of a co-registrant, or of a part of the
  company.
- The files are gigabytes unpacked, so TXT is read as a stream and only auditor lines are split.
"""

import re
import sqlite3
import zipfile
import zlib
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any

from edgar_graph import sec, store
from edgar_graph.financials import ANNUAL_FORMS
from edgar_graph.load import DatasetError

DATASET = sec.Dataset(
    "https://www.sec.gov/data-research/financial-statement-notes-data-sets",
    ("https://www.sec.gov/files/dera/data/financial-statement-notes-data-sets/",),
    "notes",
    "Financial Statement and Notes data",
)
FIRST_YEAR = 2022  # the tags are required for periods ending after 15 December 2021

REQUIRED = {
    "sub": {"adsh", "cik", "form", "period", "filed"},
    "txt": {"adsh", "tag", "version", "dimh", "coreg", "context", "value"},
}
_PERIOD = re.compile(r"(\d{4})(?:q[1-4]|_(?:0[1-9]|1[0-2]))")
_ACCESSION = re.compile(r"\d{10}-\d{2}-\d{6}", re.ASCII)
_FIRM_ID = re.compile(r"[1-9]\d{0,4}", re.ASCII)  # five digits at most, by the PCAOB's rules


@dataclass(frozen=True)
class LoadResult:
    data_set: str
    reports: int  # annual reports of companies in the graph, with an auditor's firm ID
    companies: int
    firms: int
    without: int  # annual reports of companies in the graph that give no usable firm ID


@dataclass(frozen=True)
class Audit:
    """One "audited by" edge: a company, a PCAOB firm ID and the annual report that says so."""

    firm_id: int
    name: str | None  # as filed beside the ID; None when it can't be told whose name it is
    period: str | None
    form: str
    filed: str
    accession: str
    url: str


def parse_period(text: str) -> str:
    """'2025Q3' -> '2025q3', '2026-11' -> '2026_11': recent months have a file each."""
    period = text.strip().lower().replace("-", "_")
    match = _PERIOD.fullmatch(period)
    if not match:
        raise ValueError(f"'{text}' is not a quarter like 2025q3 or a month like 2026_11")
    if int(match.group(1)) < FIRST_YEAR:
        raise ValueError(f"'{text}' is too early: filings give auditor IDs from {FIRST_YEAR}q1")
    return period


def zip_name(period: str) -> str:
    return f"{period}_{DATASET.suffix}.zip"


def download(client: sec.SecClient, period: str, dest_dir: Path) -> Path:
    """Download one file (up to about 600 MB) into dest_dir."""
    for url in sec.candidate_urls(client, period, DATASET):
        try:
            path = sec.download_bulk(client, url, dest_dir)
        except sec.NotFound:
            continue
        return path.replace(dest_dir / zip_name(period))  # the SEC names a few _notes_1.zip
    raise sec.SecError(
        f"The SEC has no {period} {DATASET.label}. Recent months have a file each (2026_11) and "
        f"older ones are joined into quarters (2025q3). See {DATASET.page}"
    )


def load_auditors(conn: sqlite3.Connection, path: Path, period: str | None = None) -> LoadResult:
    """Load or reload one file. Either all of it lands, or none of it does."""
    if period is None:
        named = _PERIOD.search(path.name.lower())
        period = named.group() if named else path.stem
    try:
        with zipfile.ZipFile(path) as archive:
            members = _members(archive, path)
            reports = _annual_reports(archive, members["sub"])
            audits = _audits(archive, members["txt"], reports)
    except (zipfile.BadZipFile, zlib.error, EOFError) as err:
        raise DatasetError(f"{path} is not a zip file, or is damaged") from err
    if not audits:
        raise DatasetError(
            f"{path.name} has no annual report with an auditor's PCAOB firm ID. "
            "Reports give one for periods ending after 15 December 2021"
        )
    wanted = {row[0] for row in conn.execute("SELECT cik FROM entity WHERE kind = 'company'")}
    ours = {accession for accession, report in reports.items() if report[0] in wanted}
    rows = [
        (accession, reports[accession][0], firm_id, name, *reports[accession][1:], period)
        for (accession, firm_id), name in audits.items()
        if accession in ours
    ]
    with conn:
        conn.execute("DELETE FROM auditor WHERE data_set = ?", (period,))
        # A month's file is later joined into a quarter's: the same report replaces itself.
        conn.executemany("DELETE FROM auditor WHERE accession = ?", [(each,) for each in ours])
        conn.executemany("INSERT INTO auditor VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)
    found = {row[0] for row in rows}
    return LoadResult(
        data_set=period,
        reports=len(found),
        companies=len({row[1] for row in rows}),
        firms=len({row[2] for row in rows}),
        without=len(ours - found),
    )


def of_company(conn: sqlite3.Connection, cik: int) -> list[Audit]:
    """A company's auditors, one row per annual report and firm, latest filing first."""
    return [
        Audit(
            firm_id=row["firm_id"],
            name=row["name"],
            period=row["period"],
            form=row["form"],
            filed=row["filed"],
            accession=row["accession"],
            url=store.filing_url(cik, row["accession"]),
        )
        for row in conn.execute(
            "SELECT * FROM auditor WHERE cik = ? ORDER BY filed DESC, accession DESC, firm_id",
            (cik,),
        )
    ]


def stats(conn: sqlite3.Connection) -> dict[str, Any]:
    """What's loaded, or an empty dict when nothing is."""
    reports, companies, firms, first, last = conn.execute(
        """SELECT COUNT(DISTINCT accession), COUNT(DISTINCT cik), COUNT(DISTINCT firm_id),
                  MIN(filed), MAX(filed) FROM auditor"""
    ).fetchone()
    if not reports:
        return {}
    data_sets = conn.execute("SELECT DISTINCT data_set FROM auditor ORDER BY 1")
    return {
        "data_sets": [row[0] for row in data_sets],
        "reports": reports,
        "companies": companies,
        "firms": firms,
        "first_filed": first,
        "last_filed": last,
    }


def page_json(conn: sqlite3.Connection, cik: int) -> dict[str, Any]:
    """The entity page's auditors: nothing at all for an entity without any."""
    rows = [
        {
            "firm": audit.firm_id,
            "name": audit.name,
            "period": audit.period,
            "form": audit.form,
            "filed": audit.filed,
            "acc": audit.accession,
            "url": audit.url,
        }
        for audit in of_company(conn, cik)
    ]
    return {"auditors": rows} if rows else {}


def describe(conn: sqlite3.Connection, cik: int) -> Iterator[str]:
    """Lines for `edgar-graph show`."""
    rows = of_company(conn, cik)
    if rows:
        yield "\nAudited by (PCAOB firm ID, with the name as filed)"
    for audit in rows:
        yield (
            f"  {audit.firm_id:>5}  {audit.name or 'name not clear':<40}  "
            f"period ending {audit.period or '?'}  {audit.form}, filed {audit.filed}  "
            f"{audit.accession}"
        )


def _members(archive: zipfile.ZipFile, path: Path) -> dict[str, str]:
    """Where the two tables are in the zip, after checking that they have the needed columns."""
    found = {
        file.stem.lower(): str(file)
        for file in map(PurePosixPath, archive.namelist())
        if file.suffix.lower() in (".tsv", ".txt")
    }
    for table, columns in REQUIRED.items():
        if table not in found:
            raise DatasetError(
                f"{path.name} isn't an SEC Financial Statement and Notes data set: no {table} table"
            )
        with archive.open(found[table]) as raw:
            missing = columns - set(_header(raw.readline()))
        if missing:
            raise DatasetError(f"{table} in {path.name} lacks {', '.join(sorted(missing))}")
    return found


def _header(line: bytes) -> list[str]:
    return [name.strip().lower() for name in line.decode("utf-8-sig", "replace").split("\t")]


def _rows(archive: zipfile.ZipFile, member: str, only: bytes = b"") -> Iterator[dict[str, str]]:
    """A table's rows. `only` skips lines without those bytes, before the work of splitting them.

    The SEC ends rows with a line feed, collapses white space inside values and quotes nothing.
    """
    with archive.open(member) as raw:
        header = _header(raw.readline())
        for line in raw:
            if only in line:
                values = [value.strip() for value in line.decode("utf-8", "replace").split("\t")]
                if len(values) == len(header):
                    yield dict(zip(header, values, strict=True))


def _annual_reports(
    archive: zipfile.ZipFile, member: str
) -> dict[str, tuple[int, str, str, str | None]]:
    """(CIK, form, filed, period) of each annual report, by accession number."""
    reports = {}
    for row in _rows(archive, member):
        filed = _day(row["filed"])
        if (
            row["form"] in ANNUAL_FORMS
            and filed
            and row["cik"].isdecimal()
            and _ACCESSION.fullmatch(row["adsh"])
        ):
            reports[row["adsh"]] = (int(row["cik"]), row["form"], filed, _day(row["period"]))
    return reports


def _audits(
    archive: zipfile.ZipFile, member: str, reports: dict[str, tuple[int, str, str, str | None]]
) -> dict[tuple[str, int], str | None]:
    """The name filed beside each (accession number, firm ID).

    An ID and a name go together when they are the only ones in the same XBRL context. With two
    auditors in one context nothing says whose name is whose, so the IDs are kept without names.
    """
    ids: dict[tuple[str, str], set[int]] = defaultdict(set)
    named: dict[tuple[str, str], set[str]] = defaultdict(set)
    for row in _rows(archive, member, only=b"\tAuditor"):
        # A tag of the filer's own could have the same name, but not the same taxonomy.
        if row["adsh"] not in reports or not row["version"].startswith("dei/"):
            continue
        if row["coreg"] or row["dimh"].strip("0x"):  # 0 means no dimensions
            continue
        key = row["adsh"], row["context"]
        if row["tag"] == "AuditorFirmId" and _FIRM_ID.fullmatch(row["value"]):
            ids[key].add(int(row["value"]))
        elif row["tag"] == "AuditorName" and row["value"]:
            named[key].add(row["value"])
    names: dict[tuple[str, int], set[str]] = defaultdict(set)
    for key, firms in ids.items():
        for firm_id in firms:
            names[key[0], firm_id] |= named[key] if len(firms) == 1 else set()
    return {edge: min(found) if len(found) == 1 else None for edge, found in names.items()}


def _day(text: str) -> str | None:
    """The data sets write dates as yyyymmdd."""
    try:
        return datetime.strptime(text, "%Y%m%d").date().isoformat() if len(text) == 8 else None
    except ValueError:
        return None
