"""Filings from the daily index, amendment marks and Form 144 notices, next to every other feature.

Each is tested on its own elsewhere. Here they share one graph: the as-of date, the clean-up of
entities, the feeds and the wording that says what is loaded.
"""

import json
from datetime import date

import pytest
from conftest import ACME, JANE, write_dataset
from test_as_of import pages  # noqa: F401
from test_daily import accession as acc
from test_daily import submission, trade
from test_form144 import line, notice
from test_formd import STARTUP, write
from test_formd import notice as fundraise

from edgar_graph import daily, export, form144, formd, load, rss, store
from edgar_graph.cli import main

SELLER = 7901  # known only from notices
DAYS = ("2026-10-01", "2026-10-02", "2026-10-05")


def top_up(conn, day, *, filings=(), notices=()):
    """Store parsed submissions as `update` does, without a client. Both are {number: text}."""
    rows, planned = daily.Rows(), form144.Rows()
    for n, text in dict(filings).items():
        daily.add_filing(rows, text, acc(n), day)
    for n, text in dict(notices).items():
        form144.add_notice(planned, text, acc(n), day)
    quarter = daily.quarter_of(date.fromisoformat(day))
    with conn:
        load.insert_rows(
            conn, quarter, rows.filings, rows.issuers, rows.owners, rows.roles, rows.trades
        )
        conn.execute("INSERT INTO daily_log VALUES (?)", (day,))
        form144.insert_rows(conn, planned)
        form144.finish_day(conn, day, [], complete=True)
        store.rebuild_derived(conn)


@pytest.fixture
def graph(db):
    """One sale and one notice on October 1, both amended on October 2 and again on October 5."""
    top_up(db, DAYS[0], filings={1: submission()}, notices={11: notice()})
    for n, day, price in ((2, DAYS[1], "12.75"), (3, DAYS[2], "13.00")):
        top_up(
            db,
            day,
            filings={n: submission("4/A", trade(price=price))},
            notices={
                10 + n: notice(form="144/A", amends=acc(9 + n), lines=line(units=str(n * 1000)))
            },
        )
    return db


def test_limited_queries_match_amendments_as_they_stood(graph):
    def marks():
        found = {t.accession: t.superseded_by for t in store.transactions(graph, JANE)[0]}
        planned = {n.accession: n.replaced_by for n in form144.notices(graph, JANE)[0]}
        return [{a: by for a, by in side.items() if by} for side in (found, planned)]

    assert marks() == [{acc(1): acc(3), acc(2): acc(3)}, {acc(11): acc(13), acc(12): acc(13)}]
    store.limit_to(graph, date(2026, 10, 2))
    # Not only is the last amendment gone: the one before it takes its place.
    assert marks() == [{acc(1): acc(2)}, {acc(11): acc(12)}]
    assert store.superseded_count(graph, JANE) == 1


def test_limited_queries_without_any_amendment_mark_nothing(graph):
    store.limit_to(graph, date(2026, 10, 1))
    [first, *_] = store.transactions(graph, JANE)[0]
    assert (first.accession, first.superseded_by, first.filing_amended_by) == (acc(1), None, None)
    [planned], total = form144.notices(graph, JANE)
    assert (total, planned.accession, planned.replaced_by) == (1, acc(11), None)
    assert acc(1) in {t.accession for t in store.largest_trades(graph, "S")}


def test_show_as_of_leaves_later_amendments_out(capsys, graph, db_path):
    assert main(["--db", str(db_path), "show", str(JANE), "--as-of", "2026-10-02"]) == 0
    out = capsys.readouterr().out
    assert f"possibly restated by {acc(2)}" in out and f"replaced by {acc(12)}" in out
    assert acc(3) not in out and acc(13) not in out and "3,000" not in out
    assert "2 most recent of 2 notices" in out
    assert "Days in between may be missing" in out


def test_page_as_of_leaves_later_amendments_and_notices_out(pages):  # noqa: F811
    now, before, first, second, last = pages(
        f"#/e/{JANE}", *(f"#/e/{JANE}?asof={day}" for day in ("2026-09-30", *DAYS))
    )

    def linked(page, *numbers):
        return [any(acc(n) in link for link in page["links"]) for n in numbers]

    marks = ("possibly restated", "replaced by amendment")
    everything = (1, 2, 3, 11, 12, 13)
    for page in (now, last):
        assert linked(page, *everything) == [True] * 6
        assert [page["text"].count(mark) for mark in marks] == [2, 2]
    assert "including 2 that a later amendment appears to restate" in last["text"]

    # Nothing hints at the amendments: no mark, no link, and no count.
    assert linked(first, *everything) == [True, False, False, True, False, False]
    assert "4 transactions reported by then." in first["text"]
    assert linked(second, *everything) == [True, True, False, True, True, False]
    assert "5 transactions reported by then." in second["text"]
    for page in (first, second):
        assert not any(mark in page["text"] for mark in marks)
        assert "only if the latest amendment of it had been filed by then" in page["text"]
        assert "days in between may be missing" in page["text"]
    assert "3,000" not in second["text"]

    assert linked(before, *everything) == [False] * 6
    assert "None of the notices on this page had been filed by 2026-09-30." in before["text"]


def test_page_as_of_says_when_older_notices_are_missing(pages, monkeypatch):  # noqa: F811
    monkeypatch.setattr(form144, "page_json", _latest_only)
    now, then = pages(f"#/e/{JANE}", f"#/e/{JANE}?asof=2026-10-02")
    assert "The latest 1 of 3 notices." in now["text"]
    assert (
        "This page holds only the latest 1 notice. Older ones filed by 2026-10-02" in (then["text"])
    )
    assert "of 3" not in then["text"]


def _latest_only(conn, cik):
    shown, total = form144.notices(conn, cik, limit=1)
    return {"notices": [form144._json(n) for n in shown], "notices_total": total} if total else {}


def test_a_bad_date_page_still_works_for_an_entity_with_notices(pages):  # noqa: F811
    [page] = pages(f"#/e/{JANE}?asof=2026-02-30")
    assert "isn't a date this page can use" in page["text"]


def test_every_loader_keeps_entities_known_only_from_other_forms(db, tmp_path):
    top_up(db, DAYS[0], notices={11: notice(seller=str(SELLER), issuer="8001", account="Al Poe")})
    formd.load_quarter(db, write(tmp_path / "2026q3_d.zip", fundraise(1)))
    load.load_quarter(db, write_dataset(tmp_path / "2026q3_form345.zip"))
    for cik in (SELLER, 8001, STARTUP):
        assert store.get_entity(db, cik), cik
    with db:
        db.execute("DELETE FROM form144_line")
        db.execute("DELETE FROM form144_notice")
        store.delete_orphans(db)
    assert store.get_entity(db, SELLER) is None and store.get_entity(db, 8001) is None
    assert store.get_entity(db, STARTUP) and store.get_entity(db, ACME)


def test_a_notice_name_gives_way_to_the_name_on_a_form_d(db, tmp_path):
    top_up(db, DAYS[0], notices={11: notice(seller=str(SELLER), issuer=str(STARTUP))})
    assert store.get_entity(db, STARTUP).name == "Acme Corporation"
    formd.load_quarter(db, write(tmp_path / "2026q3_d.zip", fundraise(1)))
    assert store.get_entity(db, STARTUP).name != "Acme Corporation"


def test_an_interrupted_update_is_repaired_before_another_loader_runs(graph, db_path, tmp_path):
    with graph:
        graph.execute("DELETE FROM link")
        store.mark_stale(graph)
    path = write(tmp_path / "2026q3_d.zip", fundraise(1))
    assert main(["--db", str(db_path), "ingest-formd", "--file", str(path)]) == 0
    assert not store.is_stale(graph) and store.links(graph, JANE)


def test_feeds_label_filings_from_the_daily_index(graph):
    check = store.PriceCheck(graph)
    entity = store.get_entity(graph, JANE)
    items = {item.accession: item for item in rss.recent_filings(graph, entity, check)}
    assert [items[acc(n)].filed for n in (1, 2, 3)] == list(DAYS)
    assert items[acc(3)].title == "Form 4/A (amendment): ACME CORP (ACME), reported by Jane A Doe"
    assert "restated" not in items[acc(3)].lines[0]
    for n in (1, 2):
        assert items[acc(n)].lines[0].endswith("possibly restated by a later amendment")
    assert not any(acc(n) in items for n in (11, 12, 13))  # notices aren't insider filings
    feed = rss.render(entity, list(items.values()), "https://example.org/").decode("utf-8")
    assert feed.count("possibly restated by a later amendment") == 2


def test_about_and_stats_say_which_days_are_loaded(pages, capsys, graph, db_path):  # noqa: F811
    [about] = pages("#/about")
    assert (
        "SEC insider data sets 2026q3; 3 daily filing indexes dated 2026-10-01 to"
        in (about["text"])
    )
    assert "notices of proposed sales" in about["text"].split("Where the data comes from")[0]
    assert "3 notices of proposed sales (Form 144) from 3 filing days" in about["text"]
    assert main(["--db", str(db_path), "stats"]) == 0
    out = capsys.readouterr().out
    assert "3 filing days between 2026-10-01 and 2026-10-05" in out and "Proposed:" in out


def test_exported_marks_carry_the_date_the_site_filters_on(graph, tmp_path):
    export.export_site(graph, tmp_path)
    page = json.loads((tmp_path / "data" / "e" / f"{JANE}.json").read_text(encoding="utf-8"))
    for row in (*page["tx"], *page["notices"]):
        for mark in ("by", "am"):
            assert (mark in row) == (f"{mark}_filed" in row), row["acc"]
    assert {t["by_filed"] for t in page["tx"] if "by" in t} == {"2026-10-05"}
