"""The Datasette folder: built from the published file only, and every example query runs."""

import json
import re
import shutil
import sqlite3
from contextlib import closing

import pytest
from conftest import ACME, JANE, SECRET_ADDRESS
from test_downloads import full  # noqa: F401
from test_formd import SECRETS, STARTUP, acc

from edgar_graph import datasette, downloads, store
from edgar_graph.cli import main
from edgar_graph.names import ticker_symbols


@pytest.fixture
def site(full, tmp_path):  # noqa: F811
    """Published downloads of a graph where more than one insider trades and serves."""
    full.execute("UPDATE filing SET remarks = 'PRIVATE REMARK'")
    # John becomes a buyer in the same month as Jane, then a director at both companies.
    full.executescript(
        """
        INSERT INTO filing (accession, form, filed, issuer_cik, quarter)
            VALUES ('0000005005-26-000008', '4', '2026-08-21', 1000, '2026q3'),
                   ('0000005005-26-000009', '4', '2026-08-22', 2000, '2026q3');
        INSERT INTO role VALUES ('0000005005-26-000008', 5005, 1, 0, 0, 0, 'PRIVATE TITLE'),
                                ('0000005005-26-000009', 5005, 1, 0, 0, 0, 'PRIVATE TITLE');
        INSERT INTO txn VALUES
            ('0000005005-26-000008', 0, 8, 'PRIVATE CLASS', '2026-08-20', 'P', 5, 10, 'A', 5, 'D'),
            ('0000005005-26-000009', 0, 9, 'PRIVATE CLASS', '2026-08-22', 'S', 75, 9, 'D', 25, 'D'),
            ('0000005005-26-000009', 0, 10, 'PRIVATE CLASS', '2026-08-22', 'S', 9, 9, 'D', 91, 'D');
        """
    )
    store.rebuild_links(full)
    full.commit()
    downloads.write_downloads(full, tmp_path / "site")
    return tmp_path / "site"


@pytest.fixture
def ask(site, tmp_path):
    """Run an example query as Datasette does: read-only, with '' for a box left empty."""
    result = datasette.write_folder(site, tmp_path / "out")
    about = json.loads(result.metadata.read_text(encoding="utf-8"))["databases"]["edgar-graph"]

    def run(name, **boxes):
        sql = about["queries"][name]["sql"]
        values = dict.fromkeys(re.findall(r":([a-z]+)", sql), "") | boxes
        with closing(sqlite3.connect(f"file:{result.database}?mode=ro", uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            return [dict(row) for row in conn.execute(sql, values)]

    return run


def test_only_published_tables_and_columns_reach_datasette(site, tmp_path):
    out = tmp_path / "out"
    result = datasette.write_folder(site, out)
    assert {path.name for path in out.iterdir()} == {"edgar-graph.db", "metadata.json"}
    with closing(sqlite3.connect(result.database)) as conn:
        names = conn.execute(
            "SELECT name FROM sqlite_master WHERE type <> 'index' AND name NOT LIKE 'sqlite_%'"
        )
        held = {
            name: [row[1] for row in conn.execute(f"PRAGMA table_info({name})")]
            for (name,) in names.fetchall()
        }
    assert held == {table.name: list(table.columns) for table in downloads.PUBLISHED}
    for path in out.iterdir():
        data = path.read_bytes()
        for private in (
            *("PRIVATE REMARK", "PRIVATE TITLE", "PRIVATE CLASS"),
            *("PRIVATE NOTE", "Unlisted", "formd_person"),
            *(*SECRET_ADDRESS, *SECRETS),
        ):
            assert private.encode() not in data, f"{private} in {path.name}"


def test_the_graph_itself_is_refused_even_if_it_replaces_the_published_file(
    site, tmp_path, db_path
):
    [published] = (site / "downloads").glob("*.sqlite")
    shutil.copyfile(db_path, published)
    with pytest.raises(downloads.DownloadError, match="isn't on the list to publish"):
        datasette.write_folder(site, tmp_path / "out")
    assert not list((tmp_path / "out").iterdir())


def test_metadata_describes_every_table_column_and_limit(site, tmp_path):
    result = datasette.write_folder(site, tmp_path / "out")
    about = json.loads(result.metadata.read_text(encoding="utf-8"))
    tables = about["databases"]["edgar-graph"]["tables"]
    for table in downloads.PUBLISHED:
        assert tables[table.name] == {"description": table.about, "columns": table.columns}
    assert all(limit in about["description"] for limit in downloads.LIMITS)
    assert about["license"] == downloads.LICENSE
    queries = about["databases"]["edgar-graph"]["queries"]
    assert list(queries) == [query.name for query in datasette.QUERIES]
    assert all(query["title"] and query["description"] for query in queries.values())


@pytest.mark.parametrize("query", datasette.QUERIES, ids=lambda query: query.name)
def test_every_query_runs_with_its_boxes_empty(ask, query):
    needs_company = query.name in {"company_insiders", "company_transactions", "shared_directors"}
    assert bool(ask(query.name)) is not needs_company


def test_find(ask):
    [jane] = ask("find", text="jane a")
    assert (jane["cik"], jane["name"], jane["name_as_filed"]) == (JANE, "Jane A Doe", "DOE JANE A")


@pytest.mark.parametrize("company", ["acme", "1000", "0000001000", " ACME "])
def test_a_company_is_found_by_ticker_or_cik(ask, company):
    rows = ask("company_insiders", company=company)
    assert {row["company"] for row in rows} == {"ACME CORP"}
    roles = {row["insider"]: row["roles"] for row in rows}
    assert roles["John Q Smith Jr"] == "Director, Officer"
    assert roles["Big Fund, L.P."] == "10% owner"


@pytest.mark.parametrize("ticker", ["LEN, LEN.B", "LEN/LEN.B", "LEN LEN.B", "LEN AND LEN.B"])
def test_a_ticker_box_matches_whole_symbols_only(ticker):
    sql = f"WITH {datasette._company(False)} SELECT COUNT(*) FROM company"
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.execute("CREATE TABLE entity (cik INTEGER, display TEXT, ticker TEXT, kind TEXT)")
        conn.execute("INSERT INTO entity VALUES (1, 'Lennar', ?, 'company')", (ticker,))
        for box in ("LEN", "len.b", "LE", "B"):
            matched = conn.execute(sql, {"company": box}).fetchone()[0] == 1
            assert matched is (box.upper() in ticker_symbols(ticker))


def test_company_transactions_link_to_the_filing(ask):
    rows = ask("company_transactions", company="ACME")
    purchase = next(row for row in rows if row["reported_by"] == "Jane A Doe")
    assert (purchase["code"], purchase["shares"], purchase["direction"]) == ("P", 1000, "acquired")
    assert purchase["filing"] == store.filing_url(ACME, "0000005001-26-000001")
    joint = next(row for row in rows if row["shares"] == 250000)
    assert set(joint["reported_by"].split("; ")) == {"Big Fund, L.P.", "Big Fund GP, LLC"}


def test_board_queries(ask):
    assert [(row["person"], row["boards"]) for row in ask("several_boards")] == [
        ("Jane A Doe", 2),
        ("John Q Smith Jr", 2),
    ]
    [other] = ask("shared_directors", company="ACME")
    assert (other["other_company"], other["shared"]) == ("Globex Inc.", 2)
    assert set(other["directors"].split("; ")) == {"Jane A Doe", "John Q Smith Jr"}


def test_several_buyers_counts_people_not_filings(ask):
    [row] = ask("several_buyers")
    assert (row["month"], row["company"], row["people"]) == ("2026-08", "ACME CORP", 2)
    assert ask("several_buyers", company="GLBX") == []


def test_sold_half_or_more_leaves_out_smaller_sales(ask):
    [row] = ask("sold_half_or_more")
    assert (row["sold"], row["left_after"], row["percent_sold"]) == (75, 25, 75.0)
    assert (row["company"], row["reported_by"], row["held"]) == (
        "Globex Inc.",
        "John Q Smith Jr",
        "direct",
    )


def test_an_offering_is_listed_once_with_its_latest_notice(ask):
    [row] = ask("private_offerings", text="technology")
    assert (row["form"], row["sold"]) == ("D/A", 9)
    assert row["filing"] == store.filing_url(STARTUP, acc(2))
    assert ask("private_offerings", text="no such issuer") == []


def test_form_d_query_is_left_out_until_form_d_is_loaded(db, tmp_path):
    downloads.write_downloads(db, tmp_path / "site")
    result = datasette.write_folder(tmp_path / "site", tmp_path / "out")
    about = json.loads(result.metadata.read_text(encoding="utf-8"))["databases"]["edgar-graph"]
    assert "private_offerings" not in about["queries"] and "formd_filing" not in about["tables"]
    assert result.queries == len(datasette.QUERIES) - 1


def test_datasette_command(capsys, tmp_path, site):
    out = tmp_path / "data" / "datasette"
    assert main(["datasette", str(tmp_path / "nothing")]) == 1
    assert "Run: edgar-graph downloads" in capsys.readouterr().err
    for _ in range(2):  # the second run replaces the first
        assert main(["datasette", str(site), "--out", str(out)]) == 0
    assert f"uvx datasette -i {out / 'edgar-graph.db'}" in capsys.readouterr().out
