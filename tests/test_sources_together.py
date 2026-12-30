"""Every optional source loaded at once: one date, one clean-up and one set of files for all."""

from datetime import date

import pytest
from conftest import ACME, JANE
from test_as_of import pages  # noqa: F401
from test_companies import write_submissions
from test_downloads import full  # noqa: F401
from test_events import acc as event
from test_financials import MEMBERS as FACTS
from test_financials import acc as report
from test_financials import company, fact
from test_outside import ACME_LEI, TOP_LEI

from edgar_graph import events, financials, store
from edgar_graph.cli import main


@pytest.fixture
def graph(full):  # noqa: F811
    """What test_as_of's `pages` exports: here, the graph with every optional source."""
    return full


def dated_tables(conn):
    """Tables whose rows come from a filing, going by their columns."""
    names = [r[0] for r in conn.execute("SELECT name FROM main.sqlite_master WHERE type = 'table'")]
    columns = {t: {r[1] for r in conn.execute(f"PRAGMA main.table_info({t})")} for t in names}
    return {t for t, found in columns.items() if found & {"accession", "filed", "last_filed"}}


def test_every_table_with_filings_follows_the_date(graph):
    expected = dated_tables(graph)
    assert {"auditor", "company_event", "financial", "formd_person", "link"} <= expected
    store.limit_to(graph, date(2024, 6, 1))
    limited = {r[0] for r in graph.execute("SELECT name FROM sqlite_temp_master")}
    assert limited == expected
    for table in ("company_event", "financial", "auditor"):
        latest = graph.execute(f"SELECT MAX(filed) FROM {table}").fetchone()[0]
        assert latest is None or latest <= "2024-06-01"


def test_page_hides_events_and_figures_filed_later(pages):  # noqa: F811
    now, then, before = pages(
        f"#/e/{ACME}", f"#/e/{ACME}?asof=2026-08-10", f"#/e/{ACME}?asof=2024-06-01"
    )
    assert "current" not in now["text"] and "left out" not in now["text"]
    assert any(event(9) in link for link in now["links"])

    # The amended 8-K gives the same event date as the first one, but was filed on August 20.
    assert not any(event(9) in link for link in then["links"])
    assert "2026-08-20" not in then["text"]
    assert all(any(event(n) in link for link in then["links"]) for n in (5, 8))
    assert "1,000 USD" in then["text"] and "An earlier filing gave 900 USD" in then["text"]
    assert "From outside the SEC current" in then["text"]
    assert "the latest facts loaded, not the ones of 2026-08-10" in then["text"]

    assert (
        "None of the figures on this page comes from a report filed by 2024-06-01."
        in (before["text"])
    )
    assert "USD" not in before["text"] and "5,000,000" not in before["text"]
    assert not any(report(2025) in link for link in before["links"])
    assert [link for link in before["links"] if "-26-" in link] == []
    assert any(event(3, 9) in link for link in before["links"])  # an 8-K of 2009


def test_page_says_when_older_events_are_missing(pages, monkeypatch):  # noqa: F811
    monkeypatch.setattr(events, "EVENTS_PER_PAGE", 2)
    now, then = pages(f"#/e/{ACME}", f"#/e/{ACME}?asof=2026-08-06")
    assert "The latest 2 of 4 event filings." in now["text"]
    assert "None of the event filings on this page had been made by 2026-08-06." in then["text"]
    assert "Older ones filed by 2026-08-06 are not listed." in then["text"]
    assert not any(event(5) in link for link in then["links"])


def test_about_names_each_source_loaded(pages):  # noqa: F811
    [about] = pages("#/about")
    for words in (
        "Form D,",
        "on Form 8-K",
        "companies' annual reports",
        "audit firms",
        "links to Wikidata",
    ):
        assert words in about["text"].split("Where the data comes from")[0]


def test_show_as_of_covers_every_source(capsys, graph, db_path):
    def show(*argv):
        assert main(["--db", str(db_path), "show", "ACME", *argv]) == 0
        return capsys.readouterr().out

    out = show("--as-of", "2026-08-10")
    assert event(8) in out and event(9) not in out and "3 most recent of 3" in out
    assert "1,000 USD" in out and ACME_LEI in out and TOP_LEI in out
    assert "from outside the SEC are the current ones" in out

    out = show("--as-of", "2024-06-01")
    assert "USD" not in out and "given again in a report filed after that are left out" in out
    assert event(3, 9) in out and event(5) not in out
    assert "left out" not in show()


def test_a_figure_given_again_later_is_missing_not_wrong(db, tmp_path):
    again = {"us-gaap:Revenues": [fact(900, 2023), fact(900, 2023, by=2026)]}
    path = write_submissions(tmp_path / "facts.zip", {f"CIK{ACME:010}.json": company(ACME, again)})
    financials.load_financials(db, path)
    store.limit_to(db, date(2025, 1, 1))
    assert financials.of(db, ACME) == []


def test_stats_lists_every_source(capsys, graph, db_path):
    assert main(["--db", str(db_path), "stats"]) == 0
    out = capsys.readouterr().out
    for heading in (
        "Form D:",
        "8-K events:",
        "Annual data:",
        "Auditors:",
        "Outside data:",
        "Filings:",
    ):
        assert heading in out
    assert "wikidata 20" in out and "gleif 20" in out


def test_nothing_describes_an_entity_that_left_the_graph(graph):
    tables = {
        *("company_detail", "company_listing", "former_name", "company_event"),
        *("financial", "auditor", "wikidata_item", "gleif_parent"),
    }
    assert all(graph.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables)
    with graph:
        for table in (
            *("txn", "role", "filing", "formd_person", "formd_issuer", "formd_filing"),
            *("form144_line", "form144_notice"),
        ):
            graph.execute(f"DELETE FROM {table}")
        store.rebuild_derived(graph)
        store.delete_orphans(graph)
    names = [r[0] for r in graph.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
    left = {t for t in names if graph.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]}
    assert left <= {"load_log", "formd_load", "outside_load", "form144_day"}


def test_companies_refuses_the_company_facts_file(capsys, graph, db_path, tmp_path):
    before = list(graph.iterdump())
    path = write_submissions(tmp_path / "wrong.zip", FACTS)
    assert main(["--db", str(db_path), "companies", "--file", str(path)]) == 1
    assert "wrong.zip is the SEC's company facts file" in capsys.readouterr().err
    assert list(graph.iterdump()) == before
    assert store.get_entity(graph, JANE)
