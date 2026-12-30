"""The as-of-date view: in `show`, and on exported pages read through the site's own app.js."""

import json
import shutil
import subprocess
from datetime import date
from pathlib import Path

import pytest
from conftest import ACME, FUND, GLOBEX, JANE, JOHN, RICHARD
from test_formd import acc, notice, write

from edgar_graph import export, formd, store
from edgar_graph.cli import main

ORIGINAL, AMENDMENT = "0000005002-26-000003", "0000005002-26-000004"  # filed Aug 20 and 25
RENDERER = Path(__file__).with_name("render_page.mjs")


@pytest.fixture
def graph(db, tmp_path):
    """The usual insider data, plus an ACME fundraise first noticed in August, amended in Sept."""
    acme = ((ACME, "ACME CORP /DE/"),)
    first = notice(1, issuers=acme, TOTALAMOUNTSOLD="1000000")
    later = notice(
        2,
        "05-SEP-26",
        "D/A",
        acme,
        PREVIOUSACCESSIONNUMBER=acc(1),
        TOTALAMOUNTSOLD="4000000",
    )
    formd.load_quarter(db, write(tmp_path / "2026q3_d.zip", first, later))
    db.execute("INSERT INTO company_detail VALUES (?, '3490', 'Metal Products')", (ACME,))
    db.commit()
    return db


@pytest.fixture
def pages(graph, tmp_path):
    """Export the site, then render addresses with node: {hash: {title, text, links, report}}."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    out = tmp_path / "public"

    def render(*hashes):
        export.export_site(graph, out)
        done = subprocess.run(
            [node, str(RENDERER), str(out), *hashes],
            capture_output=True,
            encoding="utf-8",
            check=True,
            timeout=60,
        )
        assert done.stderr == ""
        return [json.loads(line) for line in done.stdout.splitlines()]

    return render


def test_limited_queries_see_only_earlier_filings(graph):
    store.limit_to(graph, date(2026, 8, 20))  # the day itself counts

    trades, total = store.transactions(graph, RICHARD)
    assert total == 2 and {trade.accession for trade in trades} == {ORIGINAL}
    [cfo] = store.links(graph, RICHARD)
    assert (cfo.filings, cfo.last_filed) == (1, "2026-08-20")
    assert {link.other.cik for link in store.links(graph, ACME)} == {JANE}
    # The largest sales use the figures of the original again: its amendment isn't public yet.
    assert [t.accession for t in store.largest_trades(graph, "S")] == [ORIGINAL]
    [offering], count = formd.offerings(graph, ACME)
    assert (count, offering.sold, offering.earlier) == (1, 1_000_000, ())


def test_limited_queries_leave_the_stored_data_alone(graph, db_path):
    store.limit_to(graph, date(2026, 8, 1))
    assert store.links(graph, ACME) == [] and store.transactions(graph, ACME) == ([], 0)
    other = store.connect(db_path)
    try:
        assert len(store.links(other, ACME)) == 4
    finally:
        other.close()


def test_second_step_connections_need_both_filings(graph):
    store.limit_to(graph, date(2026, 8, 11))  # Jane has reported on ACME, not yet on Globex
    acme = store.get_entity(graph, ACME)
    hood = store.neighborhood(graph, acme, store.links(graph, ACME))
    assert [e.cik for e in hood.ring1] == [JANE] and hood.ring2 == ()


def test_show_as_of(capsys, db_path):
    assert main(["--db", str(db_path), "show", "GLBX", "--as-of", "2026-08-24"]) == 0
    out = capsys.readouterr().out
    assert "As of 2026-08-24" in out and "run from 2026-08-05 to 2026-09-02" in out
    assert ORIGINAL in out and AMENDMENT not in out
    assert "4 most recent of 4" in out

    assert main(["--db", str(db_path), "show", "GLBX", "--as-of", "24 Aug"]) == 1
    assert "not a date like 2026-08-15" in capsys.readouterr().err


def test_page_shows_only_what_was_filed_by_the_date(pages):
    now, then = pages(f"#/e/{ACME}", f"#/e/{ACME}?asof=2026-09-01")

    assert "4 insiders" in now["text"] and "John Q Smith" in now["text"]
    assert "As of" not in now["text"] and "current" not in now["text"]
    assert "$4.0M" in now["text"]

    assert then["title"] == "ACME CORP as of 2026-09-01 · EDGAR Graph"
    assert "3 insiders had reported on this company by 2026-09-01." in then["text"]
    assert "2 transactions reported by then." in then["text"]
    assert "John Q Smith" not in then["text"]
    assert not any(link.startswith(f"#/e/{JOHN}") for link in then["links"])
    # The second step of the map has no dates, so Globex isn't drawn.
    assert not any(link.startswith(f"#/e/{GLOBEX}") for link in then["links"])
    assert "Company details current" in then["text"]
    # The file has only the September notice's facts; the August notice is still linked.
    assert "$4.0M" not in then["text"] and "2026-09-05" not in then["text"]
    assert any(acc(1) in link for link in then["links"])
    assert not any(acc(2) in link for link in then["links"])
    # Links keep the date, one leads back to the latest, and error reports name the view.
    assert f"#/e/{FUND}?asof=2026-09-01" in then["links"] and f"#/e/{ACME}" in then["links"]
    assert then["report"].endswith(f"e%2F{ACME}%3Fasof%3D2026-09-01")


def test_page_ignores_later_amendments_and_marks_current_facts(pages):
    then, after = pages(f"#/e/{RICHARD}?asof=2026-08-24", f"#/e/{RICHARD}?asof=2026-08-25")
    assert any(ORIGINAL in link for link in then["links"])
    assert not any(AMENDMENT in link for link in then["links"])
    assert "2 transactions reported by then." in then["text"]
    assert "Officer currentChief Financial Officer2026-08-20——" in then["text"]
    assert "2026-08-25" not in then["text"]

    assert any(AMENDMENT in link for link in after["links"])
    assert "OfficerChief Financial Officer2026-08-202026-08-252" in after["text"]


def test_page_says_when_the_date_is_older_than_what_it_holds(pages, monkeypatch):
    monkeypatch.setattr(export, "TRADES_PER_ENTITY", 1)
    old, partly, before = pages(
        f"#/e/{ACME}?asof=2026-08-06",  # Jane's purchase was filed, but isn't in the file
        f"#/e/{ACME}?asof=2026-09-01",
        f"#/e/{ACME}?asof=2020-01-01",
    )
    assert "2026-08-06 is too far back for this page" in old["text"]
    assert "0 transactions" not in old["text"]
    assert "1 insider had reported on this company by 2026-08-06." in old["text"]
    assert "At least 1 transaction reported by then." in partly["text"]
    assert "Older ones filed by 2026-09-01 are not listed." in partly["text"]
    assert "The loaded insider filings start on 2026-08-05, after 2020-01-01" in before["text"]


def test_page_rejects_an_impossible_date(pages):
    [page] = pages(f"#/e/{ACME}?asof=2026-02-30")
    assert "isn't a date this page can use" in page["text"]
    assert f"#/e/{ACME}" in page["links"]


def test_the_view_adds_no_files(graph, tmp_path):
    result = export.export_site(graph, tmp_path / "public")
    assert result.files == result.entities + len(export.APP_FILES) + 5
