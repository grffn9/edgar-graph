import csv
import json
import sqlite3
from contextlib import closing

import pytest
from conftest import SECRET_ADDRESS
from test_auditors import notes_file
from test_companies import write_submissions
from test_daily import DAY, HEADER, INDEX, INDEX_2, fake_day
from test_daily import accession as daily_acc
from test_daily import submission as form_4
from test_daily import trade as traded
from test_events import event_file
from test_financials import MEMBERS as FACTS
from test_form144 import day_of
from test_form144 import notice as planned_sale
from test_formd import SECRETS, STARTUP, acc, notice, write
from test_outside import write_gleif, write_wikidata

from edgar_graph import (
    auditors,
    companies,
    daily,
    datasette,
    downloads,
    events,
    financials,
    form144,
    formd,
    outside,
)
from edgar_graph.cli import main


@pytest.fixture
def full(db, tmp_path):
    """The graph with every optional source loaded too."""
    noted = ("Pat", "", "Unlisted", "Promoter", "", "PRIVATE NOTE")
    amended = {"PREVIOUSACCESSIONNUMBER": acc(1), "TOTALAMOUNTSOLD": "9"}
    path = tmp_path / "2026q2_d.zip"
    formd.load_quarter(
        db, write(path, notice(1, people=[noted]), notice(2, "10-AUG-26", "D/A", **amended))
    )
    companies.load_companies(db, write_submissions(tmp_path / "submissions.zip"))
    events.load_events(db, event_file(tmp_path / "events.zip"))
    financials.load_financials(db, write_submissions(tmp_path / "companyfacts.zip", FACTS))
    auditors.load_auditors(db, notes_file(tmp_path / "2026q1_notes.zip"))
    outside.load_wikidata(db, write_wikidata(tmp_path / "wikidata.json"))
    outside.load_gleif(db, write_gleif(tmp_path / "gleif.zip"))
    client, _, _ = day_of({1: planned_sale(account="PRIVATE ACCOUNT")})
    daily.load_day(db, client, DAY, INDEX, forms=form144.FORMS)
    return db


def manifest(site):
    return json.loads((site / "downloads" / "index.json").read_text(encoding="utf-8"))


def schema(conn):
    names = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
    return {t: [r[1] for r in conn.execute(f"PRAGMA table_info({t})")] for t in names}


def test_sqlite_and_csv_hold_exactly_the_listed_tables_and_columns(full, tmp_path):
    result = downloads.write_downloads(full, tmp_path)
    info = manifest(tmp_path)
    folder = tmp_path / "downloads"
    listed = {table.name: list(table.columns) for table in downloads.PUBLISHED}

    assert info["generated"][:10] in info["database"]["name"]
    assert {p.name for p in folder.iterdir()} == {p.name for p in result.files} | {"index.json"}
    with closing(sqlite3.connect(folder / info["database"]["name"])) as copy:
        assert schema(copy) == listed
        for table in info["tables"]:
            rows = copy.execute(f"SELECT * FROM {table['name']}").fetchall()
            with (folder / table["csv"]["name"]).open(encoding="utf-8", newline="") as file:
                header, *lines = csv.reader(file)
            assert header == listed[table["name"]]
            assert lines == [["" if v is None else str(v) for v in row] for row in rows]
            source = full.execute(f"SELECT COUNT(*) FROM {table['name']}").fetchone()[0]
            assert len(rows) == table["rows"] == source > 0


def test_a_table_or_column_added_to_the_graph_is_not_published(db, tmp_path):
    db.execute("CREATE TABLE secret_table (note TEXT)")
    db.execute("ALTER TABLE entity ADD COLUMN later TEXT DEFAULT 'SECRET VALUE'")
    downloads.write_downloads(db, tmp_path)
    for path in (tmp_path / "downloads").iterdir():
        data = path.read_bytes()
        assert b"secret_table" not in data and b"SECRET VALUE" not in data


def test_no_address_remarks_or_cusip_column_is_on_the_allow_list(db):
    downloads.check_tables(db, downloads.PUBLISHED)
    banned = ("street", "address", "city", "zip", "remark", "cusip")
    for table in downloads.PUBLISHED:
        for column in table.columns:
            assert not any(word in column.lower() for word in banned), f"{table.name}.{column}"


@pytest.mark.parametrize(
    "column",
    [
        "remarks",
        "RPTOWNER_STREET1",
        "address",
        "city",
        "RPTOWNER_CITY",
        "zipcode",
        "cusip",
        "CUSIP9",
    ],
)
def test_private_columns_are_refused_even_when_listed(db, tmp_path, column):
    db.execute(f"CREATE TABLE extra (id INTEGER, {column} TEXT)")
    table = downloads.Table("extra", "Extra.", {"id": "ID.", column: "Private."})
    with pytest.raises(downloads.DownloadError, match="must not be published"):
        downloads.write_downloads(db, tmp_path, (*downloads.PUBLISHED, table))
    assert not (tmp_path / "downloads").exists()


def test_filers_free_text_and_addresses_are_not_in_any_file(db, tmp_path):
    db.execute("UPDATE filing SET remarks = 'PRIVATE REMARK'")
    db.commit()
    downloads.write_downloads(db, tmp_path)
    secrets = (*SECRET_ADDRESS, "PRIVATE REMARK", "Chief Financial Officer", "Common Stock")
    for path in (tmp_path / "downloads").iterdir():
        for secret in secrets:
            assert secret.encode() not in path.read_bytes(), f"{secret} in {path.name}"


@pytest.mark.parametrize(
    ("table", "message"),
    [
        (downloads.Table("nope", "Missing.", {"id": "ID."}), "no table named nope"),
        (downloads.Table("entity", "Typo.", {"cikk": "ID."}), "no column entity.cikk"),
        (downloads.Table("entity", "Undescribed.", {"cik": " "}), "needs a description"),
    ],
)
def test_mistakes_in_the_allow_list_are_reported(db, table, message):
    with pytest.raises(downloads.DownloadError, match=message):
        downloads.check_tables(db, (table,))


def test_readme_and_manifest_state_columns_period_limits_and_license(full, tmp_path):
    downloads.write_downloads(full, tmp_path)
    info = manifest(tmp_path)
    readme = (tmp_path / "downloads" / info["readme"]["name"]).read_text(encoding="utf-8")

    assert info["quarters"] == ["2026q3"]
    assert "2026q3, filed 2026-08-05 to 2026-09-02" in readme
    assert "No license stated yet" in readme and info["license"] in readme
    assert info["form_d"]["quarters"] == ["2026q2"]
    assert "Form D period: 2026q2, filed 2026-08-05 to 2026-08-10" in readme
    assert len(info["sources"]) == 9 and all(source in readme for source in info["sources"])
    for limit in (
        *downloads.LIMITS,
        *downloads.AMENDMENT_LIMITS,
        *downloads.FORM_144_LIMITS,
        *downloads.FORM_D_LIMITS,
        *downloads.DETAIL_LIMITS,
        *downloads.EVENT_LIMITS,
        *downloads.FINANCIAL_LIMITS,
        *downloads.AUDITOR_LIMITS,
        *downloads.OUTSIDE_LIMITS,
    ):
        assert limit in readme and limit in info["limits"]
    for table, listed in zip(downloads.PUBLISHED, info["tables"], strict=True):
        assert listed["columns"] == table.columns
        for column, meaning in table.columns.items():
            assert column in readme and meaning in readme


def test_optional_sources_are_not_mentioned_until_loaded(db, tmp_path):
    downloads.write_downloads(db, tmp_path)
    info = manifest(tmp_path)
    assert [table["name"] for table in info["tables"]] == [
        "entity",
        "filing",
        "role",
        "txn",
        "link",
        "superseded",  # not a source of its own: the data set holds an amended sale
        "amended",
    ]
    assert info["form_d"] is None and info["form144"] is None and len(info["sources"]) == 1
    readme = (tmp_path / "downloads" / info["readme"]["name"]).read_text(encoding="utf-8")
    for column in ("kind", "name", "name_seen"):
        readme = readme.replace(downloads.ENTITY.columns[column], "")
    assert "Form D" not in readme and "Form 144" not in readme and "filing day" not in readme


def test_people_named_on_form_d_notices_are_never_published(full, tmp_path):
    downloads.write_downloads(full, tmp_path)
    files = [path.read_bytes() for path in (tmp_path / "downloads").iterdir()]
    assert any(str(STARTUP).encode() in data for data in files)
    for private in ("Unlisted", "PRIVATE NOTE", "formd_person", *SECRETS):
        assert not any(private.encode() in data for data in files), private
    people = downloads.Table("formd_person", "People.", {"accession": "Notice."})
    with pytest.raises(downloads.DownloadError, match="must not be published"):
        downloads.check_tables(full, (people,))


def test_rebuilding_replaces_todays_files_and_keeps_earlier_ones(db, tmp_path):
    downloads.write_downloads(db, tmp_path)
    folder = tmp_path / "downloads"
    earlier = folder / "edgar-graph-2020-01-01.sqlite"
    earlier.write_bytes(b"")
    downloads.write_downloads(db, tmp_path, (downloads.ENTITY,))
    assert earlier.exists()
    assert [path.name[-10:] for path in folder.glob("*.csv")] == ["entity.csv"]


def test_downloads_command(capsys, tmp_path, db_path):
    site = tmp_path / "site"
    assert main(["--db", str(db_path), "downloads", str(site)]) == 0
    assert "Wrote 9 files" in capsys.readouterr().out
    assert manifest(site)["tables"][0]["name"] == "entity"


def test_account_names_and_securities_on_form_144_are_never_published(full, tmp_path):
    full.execute("UPDATE form144_line SET security = 'PRIVATE CLASS'")
    full.commit()
    downloads.write_downloads(full, tmp_path)
    files = [path.read_bytes() for path in (tmp_path / "downloads").iterdir()]
    assert any(daily_acc(1).encode() in data for data in files)
    for private in ("PRIVATE ACCOUNT", "PRIVATE CLASS", "form144_skipped", "daily_log"):
        assert not any(private.encode() in data for data in files), private


def test_loaded_days_are_stated_as_well_as_quarters(db, tmp_path):
    day_2 = DAY.replace(day=2)
    client, answers, _ = fake_day({1: form_4(), 2: "no XML here"})
    daily.load_day(db, client, DAY, INDEX)
    downloads.write_downloads(db, tmp_path)
    info = manifest(tmp_path)
    readme = (tmp_path / "downloads" / info["readme"]["name"]).read_text(encoding="utf-8")
    period = "2026q3 plus 1 filing day (2026-10-01), filed 2026-08-05 to 2026-10-01"
    assert f"Loaded period: {period}" in readme
    assert (info["daily_days"], info["skipped"], info["partial_days"]) == (1, 1, 0)
    assert any("daily index" in source for source in info["sources"])
    assert set(downloads.DAILY_LIMITS) <= set(info["limits"])
    about = datasette.metadata(info, {"filing"})
    assert period in about["description"]

    # An amendment from a later day marks the rows it restates in the published copy too.
    path = f"edgar/data/1000/{daily_acc(3)}.txt"
    answers[INDEX_2] = f"{HEADER}\n1000|SOMEONE|4/A|20261002|{path}".encode()
    answers[daily.ARCHIVES + path] = form_4("4/A", traded(price="12.75")).encode()
    daily.load_day(db, client, day_2, INDEX_2)
    downloads.write_downloads(db, tmp_path)
    folder = tmp_path / "downloads"
    with closing(sqlite3.connect(folder / manifest(tmp_path)["database"]["name"])) as copy:
        marks = dict(copy.execute("SELECT accession, by_accession FROM superseded").fetchall())
    assert marks[daily_acc(1)] == daily_acc(3)
