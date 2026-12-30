"""Private fundraises: the SEC's Form D data sets.

Each quarterly zip holds the notices of exempt offerings filed that quarter as tab-separated
tables. The layout read here is the one in the SEC's field reference,
https://www.sec.gov/files/Form_D.pdf:

- FORMDSUBMISSION, ISSUERS, OFFERING and RELATEDPERSONS are read, joined on ACCESSIONNUMBER.
  RECIPIENTS (brokers) and SIGNATURES are not.
- An issuer has a CIK, so it is an entity in the graph. A related person has only a name, an
  address and up to three relationships. With no CIK they are kept as text on the notice, never
  as people in the graph and never matched to one.
- Street addresses and phone numbers are never read out of the file.

The reference names the tables but not the files inside the zip, so members are found by table
name in any folder, as .tsv or .txt.
"""

import csv
import io
import re
import sqlite3
import zipfile
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

from edgar_graph import load, names, sec, store

DATASET_PAGE = "https://www.sec.gov/data-research/sec-markets-data/form-d-data-sets"
KNOWN_FOLDERS = (
    "https://www.sec.gov/files/datastandardsinnovation/data/form-d-data-sets/",
    "https://www.sec.gov/files/structureddata/data/form-d-data-sets/",
)
FIRST_QUARTER = "2008q1"
OFFERINGS_PER_ENTITY = 100

REQUIRED = {
    "FORMDSUBMISSION": {"ACCESSIONNUMBER", "FILING_DATE", "SUBMISSIONTYPE"},
    "ISSUERS": {"ACCESSIONNUMBER", "IS_PRIMARYISSUER_FLAG", "ISSUER_SEQ_KEY", "CIK", "ENTITYNAME"},
    "OFFERING": {
        "ACCESSIONNUMBER",
        "INDUSTRYGROUPTYPE",
        "INVESTMENTFUNDTYPE",
        "FEDERALEXEMPTIONS_ITEMS_LIST",
        "PREVIOUSACCESSIONNUMBER",
        "SALE_DATE",
        "YETTOOCCUR",
        "MINIMUMINVESTMENTACCEPTED",
        "TOTALOFFERINGAMOUNT",
        "TOTALAMOUNTSOLD",
        "TOTALNUMBERALREADYINVESTED",
    },
    "RELATEDPERSONS": {
        "ACCESSIONNUMBER",
        "RELATEDPERSON_SEQ_KEY",
        "FIRSTNAME",
        "MIDDLENAME",
        "LASTNAME",
        "RELATIONSHIP_1",
        "RELATIONSHIP_2",
        "RELATIONSHIP_3",
        "RELATIONSHIPCLARIFICATION",
    },
}
SECURITIES = (
    ("ISEQUITYTYPE", "equity"),
    ("ISDEBTTYPE", "debt"),
    ("ISOPTIONTOACQUIRETYPE", "options or warrants"),
    ("ISSECURITYTOBEACQUIREDTYPE", "securities from an option or warrant"),
    ("ISPOOLEDINVESTMENTFUNDTYPE", "pooled fund interests"),
    ("ISTENANTINCOMMONTYPE", "tenant-in-common interests"),
    ("ISMINERALPROPERTYTYPE", "mineral property interests"),
    ("ISOTHERTYPE", "other"),
)
_EXEMPTIONS = {
    "04": "Rule 504",
    "06": "Rule 506",
    "06B": "Rule 506(b)",
    "06C": "Rule 506(c)",
    "3C": "Section 3(c)",
}
_FUND_EXEMPTION = re.compile(r"3C\.(\d+)")
_NO_NAME = frozenset({"", "-", "--", ".", "NA", "N/A", "NONE", "NULL"})
_ACCESSION = re.compile(r"(\d{10})-?(\d{2})-?(\d{6})")

INSERT_FILING = """
INSERT OR REPLACE INTO formd_filing
    (accession, form, filed, previous, issuer_cik, industry, fund_type, securities, exemptions,
     first_sale, yet_to_occur, amount, indefinite, sold, minimum, investors, quarter)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""


@dataclass(frozen=True)
class LoadResult:
    quarter: str
    notices: int
    issuers: int
    people: int
    skipped: int  # Form D rows without the date, issuer or offering a notice needs


@dataclass(frozen=True)
class RelatedPerson:
    """Someone a notice names. The data set gives no CIK, so this is text, not an entity."""

    name: str
    roles: tuple[str, ...]
    note: str | None


@dataclass(frozen=True)
class Notice:
    accession: str
    form: str
    filed: str
    url: str


@dataclass(frozen=True)
class Offering:
    """One fundraise: the facts of its latest loaded notice, plus the notices that one replaces."""

    latest: Notice
    industry: str | None
    fund_type: str | None
    securities: tuple[str, ...]
    exemptions: tuple[str, ...]
    first_sale: str | None
    yet_to_occur: bool
    amount: float | None
    indefinite: bool
    sold: float | None
    minimum: float | None
    investors: int | None
    people: tuple[RelatedPerson, ...]
    co_issuers: tuple[store.Entity, ...]
    earlier: tuple[Notice, ...]  # newest first


# ---------- download ----------


def parse_quarter(text: str) -> str:
    quarter = sec.parse_quarter(text)
    if quarter < FIRST_QUARTER:
        raise ValueError(f"'{text}' is too early: the Form D data sets start at {FIRST_QUARTER}")
    return quarter


def zip_name(quarter: str) -> str:
    return f"{quarter}_d.zip"


def candidate_urls(client: sec.SecClient, quarter: str) -> list[str]:
    """The link on the SEC's page first (some files are named like 2009q1_d_0.zip)."""
    try:
        page = client.get(DATASET_PAGE).decode("utf-8", errors="replace")
    except sec.NotFound:
        page = ""
    urls = []
    link = re.search(rf'href="([^"]*/{re.escape(quarter)}_d(?:_\d+)?\.zip)"', page, re.IGNORECASE)
    if link:
        found = link.group(1)
        urls.append(found if found.startswith("http") else "https://www.sec.gov" + found)
    urls += [folder + zip_name(quarter) for folder in KNOWN_FOLDERS]
    return list(dict.fromkeys(urls))


def download_quarter(client: sec.SecClient, quarter: str, dest_dir: Path) -> Path:
    """Download one quarter's zip into dest_dir. Later calls reuse the file."""
    dest = dest_dir / zip_name(quarter)
    if dest.exists():
        return dest
    for url in candidate_urls(client, quarter):
        try:
            body = client.get(url)
        except sec.NotFound:
            continue
        if not body.startswith(b"PK"):
            raise sec.SecError(f"sec.gov sent something other than a zip file for {url}")
        dest_dir.mkdir(parents=True, exist_ok=True)
        partial = dest.with_suffix(".part")
        partial.write_bytes(body)
        partial.replace(dest)
        return dest
    raise sec.SecError(
        f"The SEC hasn't published Form D data for {quarter} yet. "
        f"Published quarters are listed at {DATASET_PAGE}"
    )


# ---------- load ----------


def quarter_label(path: Path) -> str:
    return load.quarter_label(path)


def load_quarter(conn: sqlite3.Connection, path: Path, quarter: str | None = None) -> LoadResult:
    """Load or reload one quarter's zip. Either all of it lands, or none of it does."""
    quarter = quarter or quarter_label(path)
    try:
        archive = zipfile.ZipFile(path)
    except zipfile.BadZipFile as err:
        raise load.DatasetError(f"{path} is not a zip file") from err
    with archive:
        members = _members(archive, path)
        submitted, skipped = _read_submissions(archive, members)
        issuers, entities = _read_issuers(archive, members, submitted)
        filings = _read_offerings(archive, members, submitted, issuers)
        people = _read_people(archive, members, filings)
    if not filings:
        raise load.DatasetError(f"No usable Form D notices found in {path.name}")
    skipped += len(submitted) - len(filings)
    issuer_rows = [row for accession in filings for row in issuers[accession]]
    listed = {row[1] for row in issuer_rows}
    with conn:
        _forget(conn, quarter, filings)
        conn.executemany(
            store.UPSERT_ENTITY, [entity for cik, entity in entities.items() if cik in listed]
        )
        conn.executemany(INSERT_FILING, [(*row, quarter) for row in filings.values()])
        conn.executemany(
            "INSERT OR IGNORE INTO formd_issuer (accession, cik) VALUES (?, ?)", issuer_rows
        )
        conn.executemany(
            "INSERT OR REPLACE INTO formd_person (accession, seq, name, roles, note)"
            " VALUES (?, ?, ?, ?, ?)",
            people,
        )
        _group_offerings(conn)
        conn.execute(store.DELETE_ORPHAN_ENTITIES)
        conn.execute(
            "INSERT OR REPLACE INTO formd_load (quarter, source, loaded_at, notices)"
            " VALUES (?, ?, ?, ?)",
            (quarter, path.name, datetime.now(UTC).isoformat(timespec="seconds"), len(filings)),
        )
    return LoadResult(quarter, len(filings), len(listed), len(people), skipped)


def _members(archive: zipfile.ZipFile, path: Path) -> dict[str, str]:
    """Where each needed table is in the zip, after checking that it has the needed columns."""
    found = {}
    for member in archive.namelist():
        file = PurePosixPath(member)
        if file.suffix.lower() in (".tsv", ".txt"):
            found[file.stem.upper()] = member
    for table, columns in REQUIRED.items():
        if table not in found:
            raise load.DatasetError(f"{path.name} isn't an SEC Form D data set: no {table} table")
        with archive.open(found[table]) as raw:
            header = _header(raw.readline().decode("utf-8-sig", errors="replace"))
        missing = columns - set(header)
        if missing:
            raise load.DatasetError(f"{table} in {path.name} lacks {', '.join(sorted(missing))}")
    return found


def _header(line: str) -> list[str]:
    return [column.strip().upper() for column in line.rstrip("\r\n").split("\t")]


def _rows(archive: zipfile.ZipFile, member: str) -> Iterator[dict[str, str]]:
    with archive.open(member) as raw:
        text = io.TextIOWrapper(raw, encoding="utf-8-sig", errors="replace", newline="")
        header = _header(text.readline())
        # Names and descriptions can contain literal quote marks, so quoting must be off.
        reader = csv.DictReader(
            text, fieldnames=header, restval="", delimiter="\t", quoting=csv.QUOTE_NONE
        )
        for row in reader:
            yield {column: (row[column] or "").strip() for column in header}


def _accession(text: str) -> str | None:
    match = _ACCESSION.fullmatch(text.strip())
    return "-".join(match.groups()) if match else None


def _date(text: str) -> str | None:
    """The reference says DD-MMM-YY; four-digit years, ISO dates and a time after are fine too."""
    day = re.split(r"\s|(?<=\d)T", text.strip())[0]
    found = load.iso_date(day)
    if found is None:
        try:
            found = datetime.strptime(day, "%d-%b-%y").date().isoformat()
        except ValueError:
            return None
    return found


def _flag(text: str) -> int | None:
    """The reference shows Yes/No for one flag and no values for the rest: accept every style."""
    word = text.lower()
    return {"yes": 1, "y": 1, "no": 0, "n": 0}.get(word, load.flag(word))


def _amount(text: str) -> float | None:
    value = load.number(text.replace(",", "").lstrip("$"))
    # Also drops nan and inf, which float() accepts.
    return value if value is not None and 0 <= value < float("inf") else None


def _read_submissions(
    archive: zipfile.ZipFile, members: dict[str, str]
) -> tuple[dict[str, tuple[str, str]], int]:
    submitted: dict[str, tuple[str, str]] = {}
    skipped = 0
    for row in _rows(archive, members["FORMDSUBMISSION"]):
        form = row["SUBMISSIONTYPE"].upper()
        if form not in ("D", "D/A"):
            continue
        accession, filed = _accession(row["ACCESSIONNUMBER"]), _date(row["FILING_DATE"])
        if accession and filed:
            submitted[accession] = (form, filed)
        else:
            skipped += 1
    return submitted, skipped


def _read_issuers(
    archive: zipfile.ZipFile, members: dict[str, str], submitted: dict[str, tuple[str, str]]
) -> tuple[dict[str, list[tuple[str, int]]], dict[int, tuple]]:
    """(accession, CIK) rows per notice, primary issuer first, and an entity row per CIK."""
    funds = {
        accession
        for row in _rows(archive, members["OFFERING"])
        if (accession := _accession(row["ACCESSIONNUMBER"])) and _is_fund(row)
    }
    listed: dict[str, list[tuple]] = defaultdict(list)
    entities: dict[int, tuple] = {}
    for row in _rows(archive, members["ISSUERS"]):
        accession, cik = _accession(row["ACCESSIONNUMBER"]), row["CIK"]
        if accession not in submitted or not cik.isdigit() or not int(cik):
            continue
        number, filed = int(cik), submitted[accession][1]
        order = (_flag(row["IS_PRIMARYISSUER_FLAG"]) != 1, _whole(row["ISSUER_SEQ_KEY"]) or 0)
        listed[accession].append((order, accession, number))
        if number not in entities or filed >= entities[number][5]:
            name = row["ENTITYNAME"] or f"CIK {number}"
            kind = "organization" if accession in funds else "company"
            display = names.display_name(name, kind)
            entities[number] = (number, name, display, kind, None, filed)
    return {
        accession: [(accession, cik) for _, _, cik in sorted(rows)]
        for accession, rows in listed.items()
    }, entities


def _is_fund(row: dict[str, str]) -> bool:
    return (
        bool(row["INVESTMENTFUNDTYPE"])
        or row["INDUSTRYGROUPTYPE"].lower() == "pooled investment fund"
    )


def _read_offerings(
    archive: zipfile.ZipFile,
    members: dict[str, str],
    submitted: dict[str, tuple[str, str]],
    issuers: dict[str, list[tuple[str, int]]],
) -> dict[str, tuple]:
    filings: dict[str, tuple] = {}
    for row in _rows(archive, members["OFFERING"]):
        accession = _accession(row["ACCESSIONNUMBER"])
        if accession not in submitted or accession not in issuers:
            continue
        form, filed = submitted[accession]
        total = row["TOTALOFFERINGAMOUNT"]
        securities = [label for column, label in SECURITIES if _flag(row.get(column, ""))]
        filings[accession] = (
            accession,
            form,
            filed,
            _accession(row["PREVIOUSACCESSIONNUMBER"]),
            issuers[accession][0][1],
            row["INDUSTRYGROUPTYPE"] or None,
            row["INVESTMENTFUNDTYPE"] or None,
            "; ".join(securities) or None,
            row["FEDERALEXEMPTIONS_ITEMS_LIST"] or None,
            _date(row["SALE_DATE"]),
            int(_flag(row["YETTOOCCUR"]) == 1),
            _amount(total),
            int(total.lower() == "indefinite" or load.number(total) == -1),
            _amount(row["TOTALAMOUNTSOLD"]),
            _amount(row["MINIMUMINVESTMENTACCEPTED"]),
            _whole(row["TOTALNUMBERALREADYINVESTED"]),
        )
    return filings


def _whole(text: str) -> int | None:
    value = _amount(text)
    return None if value is None else int(value)


def _read_people(
    archive: zipfile.ZipFile, members: dict[str, str], filings: dict[str, tuple]
) -> list[tuple]:
    people = []
    for row in _rows(archive, members["RELATEDPERSONS"]):
        accession, seq = _accession(row["ACCESSIONNUMBER"]), _whole(row["RELATEDPERSON_SEQ_KEY"])
        # A general partner or manager that is a firm is filed with "N/A" for a first name.
        parts = (row["FIRSTNAME"], row["MIDDLENAME"], row["LASTNAME"])
        name = " ".join(part for part in parts if part.upper() not in _NO_NAME)
        if accession not in filings or seq is None or not name:
            continue
        roles = [row[f"RELATIONSHIP_{n}"] for n in (1, 2, 3)]
        people.append(
            (
                accession,
                seq,
                name,
                "; ".join(dict.fromkeys(role for role in roles if role)),
                row["RELATIONSHIPCLARIFICATION"] or None,
            )
        )
    return people


def _forget(conn: sqlite3.Connection, quarter: str, incoming: dict[str, tuple]) -> None:
    """Drop an earlier load of this quarter, and any other quarter's copy of the same notices."""
    old = [
        row[0]
        for row in conn.execute("SELECT accession FROM formd_filing WHERE quarter = ?", (quarter,))
    ]
    gone = [(accession,) for accession in {*old, *incoming}]
    for table in ("formd_person", "formd_issuer", "formd_filing"):
        conn.executemany(f"DELETE FROM {table} WHERE accession = ?", gone)


def _group_offerings(conn: sqlite3.Connection) -> None:
    """Give every notice of one fundraise the same `offering`, so only the latest is current.

    Two notices belong together when an amendment names the other (or both name the same notice,
    even one that isn't loaded) and they share an issuer, or when the same issuer filed the same
    facts twice. An amendment that names no notice and changes something stays on its own,
    because which notice it amends would be a guess.
    """
    parent: dict[Any, Any] = {}

    def root(key: Any) -> Any:
        while (above := parent.setdefault(key, key)) != key:
            parent[key] = parent[above]
            key = above
        return key

    issuers: dict[str, set[int]] = defaultdict(set)
    for accession, cik in conn.execute("SELECT accession, cik FROM formd_issuer"):
        issuers[accession].add(cik)
    people: dict[str, list[tuple]] = defaultdict(list)
    for accession, *person in conn.execute(
        "SELECT accession, name, roles FROM formd_person ORDER BY accession, name, roles, seq"
    ):
        people[accession].append(tuple(person))
    facts = conn.execute(
        """SELECT accession, previous, issuer_cik, industry, fund_type, securities, exemptions,
                  first_sale, yet_to_occur, amount, indefinite, sold, minimum, investors
             FROM formd_filing"""
    ).fetchall()
    for accession, previous, issuer, *rest in facts:
        if previous and previous not in issuers:  # not loaded: hold its place per issuer
            parent[root(accession)] = root((previous, issuer))
        elif previous and issuers[previous] & issuers[accession]:
            parent[root(accession)] = root(previous)
        same = (issuer, *rest, tuple(people.get(accession, ())))
        parent[root(accession)] = root(same)
    # The first notice filed names the group.
    first: dict[Any, str] = {}
    order = conn.execute("SELECT accession FROM formd_filing ORDER BY filed, accession").fetchall()
    for (accession,) in order:
        first.setdefault(root(accession), accession)
    conn.executemany(
        "UPDATE formd_filing SET offering = ? WHERE accession = ?",
        [(first[root(accession)], accession) for (accession,) in order],
    )


# ---------- queries ----------


def exemption_label(code: str) -> str:
    """'06b' -> 'Rule 506(b)', '3C.1' -> 'Section 3(c)(1)'. Unknown codes are shown as filed."""
    key = code.upper()
    fund = _FUND_EXEMPTION.fullmatch(key)
    return f"Section 3(c)({fund.group(1)})" if fund else _EXEMPTIONS.get(key, code)


def offerings(
    conn: sqlite3.Connection, cik: int, limit: int | None = OFFERINGS_PER_ENTITY
) -> tuple[list[Offering], int]:
    """An issuer's fundraises, latest notice first, and how many there are in all."""
    versions: dict[str, list[sqlite3.Row]] = defaultdict(list)
    for row in conn.execute(
        """SELECT f.* FROM formd_filing f
            WHERE f.offering IN (SELECT o.offering FROM formd_filing o
                                   JOIN formd_issuer i ON i.accession = o.accession
                                  WHERE i.cik = ?)
            ORDER BY f.filed DESC, f.accession DESC""",
        (cik,),
    ):
        versions[row["offering"]].append(row)
    picked = list(versions.values())[:limit]
    return [_offering(conn, cik, rows) for rows in picked], len(versions)


def _notice(row: sqlite3.Row) -> Notice:
    url = store.filing_url(row["issuer_cik"], row["accession"])
    return Notice(row["accession"], row["form"], row["filed"], url)


def _offering(conn: sqlite3.Connection, cik: int, rows: list[sqlite3.Row]) -> Offering:
    row = rows[0]
    people = conn.execute(
        "SELECT name, roles, note FROM formd_person WHERE accession = ? ORDER BY seq",
        (row["accession"],),
    )
    others = conn.execute(
        """SELECT e.cik, e.name, e.display, e.kind, e.ticker
             FROM formd_issuer i JOIN entity e ON e.cik = i.cik
            WHERE i.accession = ? AND i.cik <> ? ORDER BY e.display""",
        (row["accession"], cik),
    )
    return Offering(
        latest=_notice(row),
        industry=row["industry"],
        fund_type=row["fund_type"],
        securities=_split(row["securities"]),
        exemptions=tuple(
            exemption_label(code) for code in re.split(r"[,;|\s]+", row["exemptions"] or "") if code
        ),
        first_sale=row["first_sale"],
        yet_to_occur=bool(row["yet_to_occur"]),
        amount=row["amount"],
        indefinite=bool(row["indefinite"]),
        sold=row["sold"],
        minimum=row["minimum"],
        investors=row["investors"],
        people=tuple(RelatedPerson(p["name"], _split(p["roles"]), p["note"]) for p in people),
        co_issuers=tuple(store.Entity(*other) for other in others),
        earlier=tuple(_notice(version) for version in rows[1:]),
    )


def _split(text: str | None) -> tuple[str, ...]:
    return tuple(text.split("; ")) if text else ()


def stats(conn: sqlite3.Connection) -> dict[str, Any]:
    """What's loaded, or an empty dict when no Form D quarter is."""
    quarters = [row[0] for row in conn.execute("SELECT quarter FROM formd_load ORDER BY 1")]
    if not quarters:
        return {}
    notices, groups, first, last = conn.execute(
        "SELECT COUNT(*), COUNT(DISTINCT offering), MIN(filed), MAX(filed) FROM formd_filing"
    ).fetchone()
    return {
        "quarters": quarters,
        "notices": notices,
        "offerings": groups,
        "first_filed": first,
        "last_filed": last,
    }


# ---------- output ----------


def page_json(conn: sqlite3.Connection, cik: int) -> dict[str, Any]:
    """The entity page's Form D part: nothing at all for an entity with no notices."""
    rows, total = offerings(conn, cik)
    if not rows:
        return {}
    return {
        "offerings_total": total,
        "offerings": [
            {
                **_notice_json(o.latest),
                "industry": o.fund_type or o.industry,
                "securities": list(o.securities),
                "exemptions": list(o.exemptions),
                "first_sale": o.first_sale,
                "yet": int(o.yet_to_occur),
                "amount": o.amount,
                "indefinite": int(o.indefinite),
                "sold": o.sold,
                "minimum": o.minimum,
                "investors": o.investors,
                "people": [[p.name, list(p.roles), p.note] for p in o.people],
                "with": [[e.cik, e.display, e.kind, e.ticker] for e in o.co_issuers],
                "earlier": [_notice_json(n) for n in o.earlier],
            }
            for o in rows
        ],
    }


def _notice_json(notice: Notice) -> dict[str, str]:
    return {
        "acc": notice.accession,
        "form": notice.form,
        "filed": notice.filed,
        "url": notice.url,
    }


def describe(conn: sqlite3.Connection, cik: int, limit: int = 10) -> list[str]:
    """Lines for `edgar-graph show`: empty for an entity with no notices."""
    rows, total = offerings(conn, cik, limit)
    if not rows:
        return []
    lines = ["", f"Private offerings, Form D ({len(rows)} most recent of {total:,})"]
    for o in rows:
        goal = "indefinite" if o.indefinite else _dollars(o.amount)
        replaced = f"  replaces {len(o.earlier)} earlier" if o.earlier else ""
        lines.append(
            f"  {o.latest.filed}  {o.latest.form:<3}  offering {goal}, sold {_dollars(o.sold)}  "
            f"{', '.join(o.exemptions)}  {o.latest.accession}{replaced}"
        )
        lines += [f"      {p.name}: {', '.join(p.roles) or p.note or '?'}" for p in o.people]
    return lines


def _dollars(value: float | None) -> str:
    return "?" if value is None else f"${value:,.0f}"
