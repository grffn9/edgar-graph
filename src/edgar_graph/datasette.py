"""Prepare a folder for Datasette (https://datasette.io), which lets people query the data online.

It starts from the SQLite file that `edgar-graph downloads` wrote, never from the graph itself.
Remarks, officer titles and the people named on Form D notices aren't in that file, so there is
nothing to hide. Datasette isn't a dependency: this only writes the two files it reads.
"""

import json
import os
import shutil
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from edgar_graph.downloads import FOLDER, MANIFEST, PUBLISHED, DownloadError

DATABASE = "edgar-graph"  # a name without a date, so links to a query survive an update
METADATA = "metadata.json"
SOURCE_URL = "https://www.sec.gov/data-research/sec-markets-data"
ABOUT_URL = "https://github.com/grffn9/edgar-graph"

# The published tables have only their primary keys. These keep the example queries fast.
_INDEXES = (
    "CREATE INDEX filing_issuer ON filing (issuer_cik)",
    "CREATE INDEX link_issuer ON link (issuer_cik)",
    "CREATE INDEX txn_code ON txn (code, derivative)",
)


@dataclass(frozen=True)
class Query:
    """An example query. It is offered only when every table it needs was published."""

    name: str
    title: str
    about: str
    sql: str
    needs: tuple[str, ...] = ()


def _company(blank_means_all: bool) -> str:
    """The companies that match the :company box: a CIK, a ticker or the exact name."""
    everything = "trim(:company) = '' OR " if blank_means_all else ""
    return f"""company AS (
  SELECT cik, display, ticker FROM entity
   WHERE kind = 'company'
     AND ({everything}CAST(cik AS TEXT) = ltrim(trim(:company), '0')
          OR upper(display) = upper(trim(:company))
          OR (trim(:company) <> ''
              AND instr(' ' || replace(replace(upper(ticker), ',', ' '), '/', ' ') || ' ',
                        ' ' || upper(trim(:company)) || ' ') > 0))
)"""


def _filing_url(cik: str, accession: str) -> str:
    """SQL for the filing's page on sec.gov. Must build the same address as store.filing_url."""
    return (
        f"'https://www.sec.gov/Archives/edgar/data/' || {cik} || '/' || "
        f"replace({accession}, '-', '') || '/' || {accession} || '-index.htm'"
    )


def _roles(alias: str) -> str:
    return (
        f"ltrim(CASE WHEN {alias}.director THEN ', Director' ELSE '' END"
        f" || CASE WHEN {alias}.officer THEN ', Officer' ELSE '' END"
        f" || CASE WHEN {alias}.ten_pct THEN ', 10% owner' ELSE '' END"
        f" || CASE WHEN {alias}.other THEN ', Other insider' ELSE '' END, ', ')"
    )


_REPORTED_BY = """(SELECT group_concat(e.display, '; ') FROM role r
           JOIN entity e ON e.cik = r.owner_cik WHERE r.accession = f.accession)"""
_COMPANY_BOX = "Type a ticker, a CIK or the exact name in the company box."

QUERIES: tuple[Query, ...] = (
    Query(
        "find",
        "Find a company, person or fund",
        "Type part of a name or ticker. The CIK in the result is the SEC's ID, which is the only "
        "way to tell two people with the same name apart.",
        """SELECT cik, display AS name, name AS name_as_filed, kind, ticker,
       'https://www.sec.gov/edgar/browse/?CIK=' || cik AS sec_page
  FROM entity
 WHERE display LIKE '%' || trim(:text) || '%'
    OR name LIKE '%' || trim(:text) || '%'
    OR ticker LIKE '%' || trim(:text) || '%'
 ORDER BY display, cik
 LIMIT 1000""",
    ),
    Query(
        "company_insiders",
        "Who are a company's insiders?",
        f"{_COMPANY_BOX} Roles are every one reported in the loaded filings, so someone who has "
        "left still shows. Look at the last filing date.",
        f"""WITH {_company(False)}
SELECT c.display AS company, e.display AS insider, e.kind, {_roles("l")} AS roles,
       l.first_filed, l.last_filed, l.filings, l.owner_cik AS insider_cik
  FROM company c JOIN link l ON l.issuer_cik = c.cik JOIN entity e ON e.cik = l.owner_cik
 ORDER BY l.last_filed DESC, e.display
 LIMIT 1000""",
    ),
    Query(
        "company_transactions",
        "What did a company's insiders report?",
        f"{_COMPANY_BOX} Codes: P is a purchase, S a sale, A a grant or award, F shares withheld "
        "for tax, G a gift, M an option exercise. An amended filing (form ending in /A) is listed "
        "as well as the one it corrects. Prices are as typed by the filer and aren't checked, so "
        "open the filing before quoting one.",
        f"""WITH {_company(False)}
SELECT t.date, c.display AS company, {_REPORTED_BY} AS reported_by, t.code,
       CASE t.acq_disp WHEN 'A' THEN 'acquired' WHEN 'D' THEN 'disposed of' END AS direction,
       t.shares, t.price AS price_as_filed, t.derivative, f.plan_10b5_1, f.form, f.filed,
       {_filing_url("f.issuer_cik", "f.accession")} AS filing
  FROM company c JOIN filing f ON f.issuer_cik = c.cik JOIN txn t ON t.accession = f.accession
 ORDER BY f.filed DESC, f.accession, t.derivative, t.seq
 LIMIT 1000""",
    ),
    Query(
        "several_boards",
        "Who is a director of more than one company?",
        "People who reported as a director of two or more companies in the loaded filings. They "
        "may have left a board since.",
        """SELECT e.display AS person, COUNT(*) AS boards,
       group_concat(c.display, '; ') AS companies,
       MAX(l.last_filed) AS last_filed, e.cik AS person_cik
  FROM link l JOIN entity e ON e.cik = l.owner_cik JOIN entity c ON c.cik = l.issuer_cik
 WHERE l.director = 1 AND e.kind = 'person'
 GROUP BY e.cik
HAVING COUNT(*) > 1
 ORDER BY boards DESC, person, person_cik
 LIMIT 1000""",
    ),
    Query(
        "shared_directors",
        "Which companies share a director with this one?",
        f"{_COMPANY_BOX} Only people reported as a director of both companies count. The dates "
        "they served may not overlap.",
        f"""WITH {_company(False)}
SELECT c.display AS company, o.display AS other_company, o.ticker AS other_ticker,
       COUNT(*) AS shared, group_concat(p.display, '; ') AS directors, o.cik AS other_cik
  FROM company c
  JOIN link here ON here.issuer_cik = c.cik AND here.director = 1
  JOIN link there ON there.owner_cik = here.owner_cik AND there.director = 1
       AND there.issuer_cik <> c.cik
  JOIN entity p ON p.cik = here.owner_cik AND p.kind = 'person'
  JOIN entity o ON o.cik = there.issuer_cik
 GROUP BY c.cik, o.cik
 ORDER BY shared DESC, other_company, other_cik
 LIMIT 1000""",
    ),
    Query(
        "several_buyers",
        "Where did several insiders buy in the same month?",
        "Companies where two or more people reported a purchase (code P) dated in the same month. "
        "Leave the company box blank for every company. Funds aren't counted. People who filed "
        "jointly, such as spouses, count separately though it may be one purchase.",
        f"""WITH {_company(True)},
buyer AS (
  SELECT DISTINCT f.issuer_cik, substr(t.date, 1, 7) AS month, r.owner_cik
    FROM txn t JOIN filing f ON f.accession = t.accession JOIN role r ON r.accession = f.accession
   WHERE t.code = 'P' AND t.derivative = 0 AND t.date IS NOT NULL
)
SELECT b.month, c.display AS company, c.ticker, COUNT(*) AS people,
       group_concat(e.display, '; ') AS buyers, c.cik AS company_cik
  FROM buyer b JOIN company c ON c.cik = b.issuer_cik
  JOIN entity e ON e.cik = b.owner_cik AND e.kind = 'person'
 GROUP BY b.month, c.cik
HAVING COUNT(*) > 1
 ORDER BY b.month DESC, people DESC, company, company_cik
 LIMIT 1000""",
    ),
    Query(
        "sold_half_or_more",
        "Who sold half or more of a holding?",
        "Sales (code S) where the shares sold were at least half of what was held just before, "
        "going by the filing's own figures, latest filing first. Leave the company box blank for "
        "every company. A holding is one line of a filing: the same person may hold more through "
        "a trust, a spouse or options. plan_10b5_1 is 1 when the filer ticked the box for a sale "
        "planned in advance. An amended filing is listed as well as the one it corrects.",
        f"""WITH {_company(True)}
SELECT f.filed, t.date, c.display AS company, {_REPORTED_BY} AS reported_by,
       t.shares AS sold, t.shares_after AS left_after,
       round(100.0 * t.shares / (t.shares + t.shares_after), 1) AS percent_sold,
       CASE t.ownership WHEN 'D' THEN 'direct' WHEN 'I' THEN 'indirect' END AS held,
       f.plan_10b5_1, f.form, {_filing_url("f.issuer_cik", "f.accession")} AS filing
  FROM txn t JOIN filing f ON f.accession = t.accession JOIN company c ON c.cik = f.issuer_cik
 WHERE t.code = 'S' AND t.derivative = 0 AND t.acq_disp = 'D'
   AND t.shares > 0 AND t.shares_after >= 0 AND t.shares >= t.shares_after
 ORDER BY f.filed DESC, f.accession, t.seq
 LIMIT 1000""",
    ),
    Query(
        "private_offerings",
        "Which private offerings were reported?",
        "Form D notices, one row per fundraise with the figures of its latest notice, latest "
        "first. Type part of an issuer's name or an industry, or leave the box blank for all. "
        "Amounts are in US dollars, as filed.",
        f"""WITH notice AS (
  SELECT *, ROW_NUMBER() OVER (PARTITION BY coalesce(offering, accession)
                               ORDER BY filed DESC, accession DESC) AS age
    FROM formd_filing
)
SELECT n.filed, e.display AS issuer, n.industry, n.fund_type, n.amount AS offered, n.indefinite,
       n.sold, n.investors, n.form, {_filing_url("n.issuer_cik", "n.accession")} AS filing
  FROM notice n JOIN entity e ON e.cik = n.issuer_cik
 WHERE n.age = 1 AND (e.display LIKE '%' || trim(:text) || '%'
                      OR n.industry LIKE '%' || trim(:text) || '%'
                      OR trim(:text) = '')
 ORDER BY n.filed DESC, n.accession
 LIMIT 1000""",
        needs=("formd_filing",),
    ),
)


@dataclass(frozen=True)
class DatasetteResult:
    database: Path
    metadata: Path
    tables: int
    queries: int


def write_folder(site_dir: Path, out_dir: Path) -> DatasetteResult:
    """Copy the latest published SQLite file to out_dir and describe it in metadata.json."""
    folder = Path(site_dir) / FOLDER
    try:
        manifest = json.loads((folder / MANIFEST).read_text(encoding="utf-8"))
        source = folder / Path(manifest["database"]["name"]).name
    except FileNotFoundError as err:
        raise DownloadError(
            f"No downloads in {folder}. Run: edgar-graph downloads {site_dir}"
        ) from err
    if not source.is_file():
        raise DownloadError(f"{source} is missing. Run: edgar-graph downloads {site_dir}")

    database = Path(out_dir) / f"{DATABASE}.db"
    database.parent.mkdir(parents=True, exist_ok=True)
    draft = database.with_suffix(".tmp")
    try:
        shutil.copyfile(source, draft)
        with closing(sqlite3.connect(draft)) as conn:
            tables = _check(conn, source)
            for statement in _INDEXES:
                conn.execute(statement)
            conn.execute("ANALYZE")
            conn.commit()
        os.replace(draft, database)
    finally:
        draft.unlink(missing_ok=True)

    about = metadata(manifest, tables)
    path = database.with_name(METADATA)
    path.write_text(json.dumps(about, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return DatasetteResult(
        database, path, len(tables), len(about["databases"][DATABASE]["queries"])
    )


def _check(conn: sqlite3.Connection, source: Path) -> set[str]:
    """Refuse a file that holds anything not on today's allow list. Returns its table names."""
    allowed = {table.name: set(table.columns) for table in PUBLISHED}
    names = {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type <> 'index' AND name NOT LIKE 'sqlite_%'"
        )
    }
    for name in sorted(names):
        columns = {row[1] for row in conn.execute(f'PRAGMA table_info("{name}")')}
        if not columns <= allowed.get(name, set()):
            raise DownloadError(
                f"{source} holds data that isn't on the list to publish ({name}). "
                "Run edgar-graph downloads again"
            )
    return names


def metadata(manifest: dict[str, Any], tables: set[str]) -> dict[str, Any]:
    """Datasette's metadata: what the data is, each table and column, and the example queries."""
    period = f"{manifest['first_filed']} to {manifest['last_filed']}"
    return {
        "title": "EDGAR Graph",
        "description": f"Insider filings (SEC Forms 3, 4 and 5) filed {period}. "
        + " ".join(manifest["limits"]),
        "source": "; ".join(manifest["sources"]),
        "source_url": SOURCE_URL,
        "license": manifest["license"],
        "about": "How this data was made",
        "about_url": ABOUT_URL,
        "databases": {
            DATABASE: {
                "tables": {
                    table.name: {"description": table.about, "columns": table.columns}
                    for table in PUBLISHED
                    if table.name in tables
                },
                "queries": {
                    query.name: {
                        "title": query.title,
                        "description": query.about,
                        "sql": query.sql,
                    }
                    for query in QUERIES
                    if tables.issuperset(query.needs)
                },
            }
        },
    }
