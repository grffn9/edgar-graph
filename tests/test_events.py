"""Company events from an invented submissions.zip in the SEC's documented layout."""

import json
from pathlib import Path

import pytest
from conftest import ACME, GLOBEX, JANE, entity_page
from test_companies import submission, write_submissions

from edgar_graph import events, export, load, store
from edgar_graph.cli import main
from edgar_graph.load import DatasetError


def acc(number: int, year: int = 26) -> str:
    return f"0000001000-{year:02}-{number:06}"


def filings(*rows: tuple[str, str, str, str, str]) -> dict[str, list]:
    """Parallel arrays from rows of (accession, form, filed, event date, items)."""
    names = ("accessionNumber", "form", "filingDate", "reportDate", "items")
    columns: list[list] = [list(column) for column in zip(*rows, strict=True)] or [[]] * 5
    return {**dict(zip(names, columns, strict=True)), "size": [1] * len(rows)}


def member(cik: int, *rows: tuple[str, str, str, str, str]) -> dict:
    return submission(cik, "Some Name", filings={"recent": filings(*rows), "files": []})


RECENT = (
    (acc(9), "8-K/A", "2026-08-20", "2026-08-03", "5.02"),
    (acc(8), "8-K", "2026-08-07", "2026-08-03", "5.02,2.01,9.01"),
    (acc(7), "10-Q", "2026-08-06", "2026-06-30", ""),
    (acc(6), "8-K", "2026-08-05", "2026-08-05", "2.02,9.01"),  # not an item we cover
    (acc(5), "8-K", "2026-07-02", "", "4.01"),
    (acc(4), "SC 13D", "2026-07-01", "", "5.02"),  # not an 8-K
)
OLDER = (
    (acc(3, 9), "8-K12B", "2009-03-04", "2009-03-01", "1.03, 4.02"),
    (acc(2, 3), "8-K", "2003-03-04", "2003-03-01", "4,5"),  # the numbering before August 2004
)


def event_file(path: Path, **extra: dict | str) -> Path:
    members: dict[str, dict | str] = {
        f"CIK{ACME:010}.json": member(ACME, *RECENT),
        f"CIK{ACME:010}-submissions-001.json": filings(*OLDER),
        f"CIK{GLOBEX:010}.json": member(GLOBEX),
        f"CIK{JANE:010}.json": member(JANE, RECENT[1]),
        f"CIK{777:010}.json": member(777, RECENT[1]),
    }
    return write_submissions(path, members | extra)


@pytest.fixture
def bulk(tmp_path: Path) -> Path:
    return event_file(tmp_path / "submissions.zip")


@pytest.fixture
def loaded(db, bulk):
    events.load_events(db, bulk)
    return db


def test_load_keeps_covered_items_with_dates_and_accession(db, bulk):
    result = events.load_events(db, bulk)
    assert result == events.LoadResult(companies=1, filings=4, missing=0, unreadable=0)
    found = events.of_company(db, ACME)
    assert [(e.accession, e.form, e.filed, e.event_date, e.items) for e in found] == [
        (acc(9), "8-K/A", "2026-08-20", "2026-08-03", ("5.02",)),
        (acc(8), "8-K", "2026-08-07", "2026-08-03", ("2.01", "5.02")),
        (acc(5), "8-K", "2026-07-02", None, ("4.01",)),
        (acc(3, 9), "8-K12B", "2009-03-04", "2009-03-01", ("1.03", "4.02")),  # older filings file
    ]
    assert [e.amended for e in found] == [True, False, False, False]
    assert found[2].date == "2026-07-02"  # no event date given, so the filing date
    assert found[0].url.endswith(f"/data/{ACME}/000000100026000009/{acc(9)}-index.htm")
    assert len(events.of_company(db, ACME, limit=2)) == 2


def test_only_companies_in_the_graph_get_events(loaded):
    assert {row[0] for row in loaded.execute("SELECT cik FROM company_event")} == {ACME}


def test_reloading_replaces_and_a_bad_file_changes_nothing(loaded, tmp_path):
    before = list(loaded.iterdump())
    for data in ("not json", member(GLOBEX, RECENT[1]), submission(ACME, "No filing dates")):
        bad = write_submissions(tmp_path / "bad.zip", {f"CIK{ACME:010}.json": data})
        with pytest.raises(DatasetError, match="no readable filings"):
            events.load_events(loaded, bad)
        assert list(loaded.iterdump()) == before

    newer = write_submissions(
        tmp_path / "new.zip", {f"CIK{ACME:010}.json": member(ACME, RECENT[4])}
    )
    result = events.load_events(loaded, newer)
    assert result == events.LoadResult(companies=1, filings=1, missing=1, unreadable=0)
    assert [e.accession for e in events.of_company(loaded, ACME)] == [acc(5)]


def test_arrays_that_do_not_line_up_are_skipped_not_guessed_at(db, tmp_path):
    crooked = filings(*OLDER)
    crooked["items"].pop()
    path = event_file(
        tmp_path / "odd.zip",
        **{
            f"CIK{ACME:010}-submissions-001.json": crooked,
            f"CIK{GLOBEX:010}.json": member(
                GLOBEX,
                ("../evil", "8-K", "2026-08-07", "", "5.02"),
                (acc(1), "8-K", "soon", "", "5.02"),
            ),
        },
    )
    result = events.load_events(db, path)
    assert result == events.LoadResult(companies=1, filings=3, missing=0, unreadable=1)


def test_events_go_when_their_company_leaves_the_graph(loaded):
    with loaded:
        for table in ("txn", "role", "filing"):
            loaded.execute(f"DELETE FROM {table}")
        store.delete_orphans(loaded)
    assert events.stats(loaded) == {}


def test_events_add_no_links_and_survive_reloading_a_quarter(loaded, dataset):
    links = store.stats(loaded)["links"]
    load.load_quarter(loaded, dataset)
    assert store.stats(loaded)["links"] == links
    assert len(events.of_company(loaded, ACME)) == 4


def test_export_puts_events_on_the_company_page_only(loaded, tmp_path, monkeypatch):
    monkeypatch.setattr(events, "EVENTS_PER_PAGE", 3)
    out = tmp_path / "public"
    export.export_site(loaded, out)

    def read(name: str):
        return json.loads((out / "data" / name).read_text(encoding="utf-8"))

    page = entity_page(out, ACME)
    assert [(e["date"], e["filed"], e["items"]) for e in page["events"]] == [
        ("2026-08-03", "2026-08-20", ["5.02"]),
        ("2026-08-03", "2026-08-07", ["2.01", "5.02"]),
        ("2026-07-02", "2026-07-02", ["4.01"]),
    ]
    assert page["events_total"] == 4
    assert all(e["url"].startswith("https://www.sec.gov/Archives/") for e in page["events"])
    assert "events" not in entity_page(out, JANE) and "events" not in entity_page(out, GLOBEX)
    meta = read("meta.json")["events"]
    assert meta["filings"] == 4 and set(meta["items"]) == {"1.03", "2.01", "4.01", "4.02", "5.02"}


def test_export_works_before_any_events_are_loaded(db, tmp_path):
    export.export_site(db, tmp_path / "public")
    data = tmp_path / "public" / "data"
    assert json.loads((data / "meta.json").read_text(encoding="utf-8"))["events"] == {}


def test_command_line(capsys, db_path, bulk):
    def run(*argv):
        assert main(["--db", str(db_path), *map(str, argv)]) == 0
        return capsys.readouterr().out

    assert "8-K" not in run("stats") and "8-K" not in run("show", "ACME")
    assert "events from 4 Form 8-Ks of 1 companies" in run("events", "--file", bulk)
    assert "4 filings of 1 companies (2009-03-04 to 2026-08-20)" in run("stats")
    out = run("show", "ACME", "--limit", "2")
    assert "Company events, Form 8-K (2 most recent of 4)" in out
    assert f"filed 2026-08-20  {acc(9)}  amended" in out
    assert "4.01" not in out
    assert "8-K" not in run("show", str(JANE))

    data = bulk.parent / "raw"
    data.mkdir()
    bulk.rename(data / "submissions.zip")
    assert "downloaded earlier" in run("events", "--data-dir", data)
    assert main(["--db", str(db_path), "events", "--file", str(bulk)]) == 1
    assert "No such file" in capsys.readouterr().err
