"""Amended trades, tested with invented filings.

The cases come from issue 13, which names a real pair or chain of filings for each. Those filings
were not read, so the numbers here only model what the issue says about them.
"""

import sqlite3
from itertools import count

import pytest
from conftest import write_dataset

from edgar_graph import export, load, store
from edgar_graph.cli import main

OWNER, OTHER = 6001, 6002
MONTHS = ["", "JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]


def sec_date(iso: str) -> str:
    year, month, day = iso.split("-")
    return f"{day}-{MONTHS[int(month)]}-{year}"


def row(
    shares, price, after, *, day="2026-07-01", code="S", ad=None, own="D", title="Common Stock"
):
    return {
        "SECURITY_TITLE": title,
        "TRANS_DATE": sec_date(day),
        "TRANS_CODE": code,
        "TRANS_SHARES": str(shares),
        "TRANS_PRICEPERSHARE": str(price),
        "TRANS_ACQUIRED_DISP_CD": ad or ("A" if code in "PAM" else "D"),
        "SHRS_OWND_FOLWNG_TRANS": "" if after is None else str(after),
        "DIRECT_INDIRECT_OWNERSHIP": own,
    }


def filing(filed, rows, *, amends=None, owner=OWNER, form="4", period="2026-07-01", options=()):
    return {
        "filed": filed,
        "rows": rows,
        "amends": amends,
        "owner": owner,
        "form": form + ("/A" if amends is not None else ""),
        "period": period,
        "options": options,
    }


def accession(n: int) -> str:
    return f"0000007000-26-{n:06d}"


def tables(filings):
    seq = count(1)
    out = {name: [] for name in ("SUBMISSION", "REPORTINGOWNER", "NONDERIV_TRANS", "DERIV_TRANS")}
    for n, f in enumerate(filings, start=1):
        key = {"ACCESSION_NUMBER": accession(n)}
        out["SUBMISSION"].append(
            {
                **key,
                "FILING_DATE": sec_date(f["filed"]),
                "PERIOD_OF_REPORT": sec_date(f["period"]),
                "DATE_OF_ORIG_SUB": sec_date(f["amends"]) if f["amends"] else "",
                "DOCUMENT_TYPE": f["form"],
                "ISSUERCIK": "3000",
                "ISSUERNAME": "WIDGET INC",
            }
        )
        out["REPORTINGOWNER"].append(
            {
                **key,
                "RPTOWNERCIK": str(f["owner"]),
                "RPTOWNERNAME": "ALPHA ANN" if f["owner"] == OWNER else "BETA BOB",
                "RPTOWNER_RELATIONSHIP": "Officer",
            }
        )
        for table, rows in (("NONDERIV_TRANS", f["rows"]), ("DERIV_TRANS", f["options"])):
            out[table] += [{**key, f"{table}_SK": str(next(seq)), **r} for r in rows]
    return {f"{name}.tsv": rows for name, rows in out.items()}


@pytest.fixture
def graph(tmp_path):
    """Load the filings, numbered from 1, and return a connection."""
    opened = []

    def make(*filings, path=":memory:"):
        conn = store.connect(path)
        opened.append(conn)
        load.load_quarter(conn, write_dataset(tmp_path / "2026q3_form345.zip", tables(filings)))
        return conn

    yield make
    for conn in opened:
        conn.close()


def marks(conn):
    """(filing, shares) of each restated row -> the filing that restates it."""
    return {
        (int(acc[-2:]), shares): int(by[-2:])
        for acc, shares, by in conn.execute(
            """SELECT s.accession, t.shares, s.by_accession FROM superseded s
                 JOIN txn t USING (accession, derivative, seq)"""
        )
    }


def amended(conn):
    rows = conn.execute("SELECT accession, by_accession FROM amended")
    return {int(a[-2:]): int(b[-2:]) for a, b in rows}


SALE = row(100, 10, 900)


def test_the_original_filing_date_is_stored_from_the_data_set(graph):
    conn = graph(filing("2026-07-02", [SALE]), filing("2026-07-09", [SALE], amends="2026-07-02"))
    stored = [r[0] for r in conn.execute("SELECT original_filed FROM filing ORDER BY accession")]
    assert stored == [None, "2026-07-02"]
    assert (marks(conn), amended(conn)) == ({(1, 100): 2}, {1: 2})


@pytest.mark.parametrize(
    "missed",
    [
        row(150, 10, 750),  # the balance runs on from the original's
        row(150, 11, 750),
        row(100, 10, 800),  # even with the same shares and price
        row(100, 10, 1000),  # or made just before the original's
        row(100, 10, 400, own="I"),
        row(100, 10, 900, title="Class B Common Stock"),
        row(100, 10, None, code="G", day="2026-07-02"),
    ],
)
def test_adding_a_missed_trade_keeps_the_original_valid(graph, missed):
    conn = graph(filing("2026-07-02", [SALE]), filing("2026-07-09", [missed], amends="2026-07-02"))
    assert (marks(conn), amended(conn)) == ({}, {1: 2})


def test_trades_added_at_the_same_date_and_price_mark_only_the_repeated_one(graph):
    added = [row(50, 10, 850), row(100, 10, 750)]
    conn = graph(
        filing("2026-07-02", [SALE]), filing("2026-07-09", [SALE, *added], amends="2026-07-02")
    )
    assert marks(conn) == {(1, 100): 2}
    conn = graph(filing("2026-07-02", [SALE]), filing("2026-07-09", added, amends="2026-07-02"))
    assert marks(conn) == {}


@pytest.mark.parametrize(
    "correction",
    [
        row(100, 10, 900, code="F"),
        row(100, 10, 900, day="2026-06-30"),
        row(100, 12, 900),
        row(110, 10, 890),
        row(110, 12, 890),
        row(100, 10, 1100, code="P"),  # a sale that was a purchase
    ],
    ids=["code", "date", "price", "shares", "shares and price", "code and direction"],
)
def test_a_corrected_trade_is_matched_even_when_the_period_changed(graph, correction):
    conn = graph(
        filing("2026-07-02", [SALE]),
        filing("2026-07-09", [correction], amends="2026-07-02", period="2026-06-30"),
    )
    assert marks(conn) == {(1, 100): 2}


def test_an_amendment_of_an_amendment_marks_both_earlier_versions(graph):
    first, second = row(100, 12, 900), row(100, 12, 900, code="F")
    for named in ("2026-07-02", "2026-07-09"):  # the original's date, or the first amendment's
        conn = graph(
            filing("2026-07-02", [SALE, row(30, 10, 870)]),
            filing("2026-07-09", [first], amends="2026-07-02"),
            filing("2026-07-16", [second], amends=named),
        )
        # The last one differs from the original twice, so only the first amendment marks that.
        assert marks(conn) == {(1, 100): 2, (2, 100): 3}
        assert amended(conn) == {1: 3, 2: 3}


def test_a_chain_is_matched_when_its_original_is_not_loaded(graph):
    conn = graph(
        filing("2026-07-09", [SALE], amends="2026-06-02"),
        filing("2026-07-16", [row(100, 10, 900, code="F")], amends="2026-06-02"),
    )
    assert marks(conn) == {(1, 100): 2}
    assert amended(conn) == {}  # both may amend different filings of that day


def test_rows_pair_one_to_one_or_not_at_all(graph):
    lots = [row(100, 10, 900), row(100, 11, 800)]
    # One corrected row that fits both lots' share count, and says nothing about the balance.
    conn = graph(
        filing("2026-07-02", lots),
        filing("2026-07-09", [row(100, 12, None)], amends="2026-07-02"),
    )
    assert (marks(conn), amended(conn)) == ({}, {1: 2})
    # The balance tells which lot it is.
    conn = graph(
        filing("2026-07-02", [row(100, 10, 900), row(200, 11, 700)]),
        filing("2026-07-09", [row(200, 12, 700)], amends="2026-07-02"),
    )
    assert marks(conn) == {(1, 200): 2}
    # Two copies, one repeated: it isn't clear which.
    conn = graph(
        filing("2026-07-02", [SALE, SALE]), filing("2026-07-09", [SALE], amends="2026-07-02")
    )
    assert marks(conn) == {}


def test_the_one_row_left_in_a_full_restatement_was_replaced(graph):
    kept = row(30, 10, 870)
    conn = graph(
        filing("2026-07-02", [row(1000, 10, 900), kept]),
        filing("2026-07-09", [SALE, kept], amends="2026-07-02"),  # a typo in the shares only
    )
    assert marks(conn) == {(1, 1000): 2, (1, 30): 2}


def test_two_filings_on_the_named_day_are_told_apart_by_their_rows_or_not_at_all(graph):
    other = row(40, 11, 500)
    conn = graph(
        filing("2026-07-02", [SALE]),
        filing("2026-07-02", [other]),
        filing("2026-07-09", [SALE, row(70, 9, 1200)], amends="2026-07-02"),
    )
    assert (marks(conn), amended(conn)) == ({(1, 100): 3}, {})
    conn = graph(
        filing("2026-07-02", [SALE]),
        filing("2026-07-02", [SALE]),
        filing("2026-07-09", [SALE], amends="2026-07-02"),
    )
    assert marks(conn) == {}


def test_filings_the_date_does_not_point_to_are_left_alone(graph):
    conn = graph(
        filing("2026-07-02", [SALE], owner=OTHER),
        filing("2026-07-02", [SALE], form="5"),
        filing("2026-07-03", [SALE]),
        filing("2026-07-09", [SALE], amends="2026-07-02"),
    )
    assert (marks(conn), amended(conn)) == ({}, {})


def test_a_second_grant_of_options_is_not_a_correction(graph):
    def grant(shares, price=0, day="2026-07-01"):
        return row(shares, price, shares, code="A", day=day, title="Stock Option")

    for added in (grant(500), grant(1000, day="2026-07-02"), grant(1000, price=3)):
        conn = graph(
            filing("2026-07-02", [], options=[grant(1000)]),
            filing("2026-07-09", [], amends="2026-07-02", options=[added]),
        )
        assert marks(conn) == {}


def test_without_the_original_date_only_shares_or_price_may_change(graph):
    for correction, expected in (
        (row(100, 12, 900), {(1, 100): 2}),
        (row(100, 10, 900, code="F"), {}),
        (row(100, 10, 900, day="2026-06-30"), {}),
    ):
        conn = graph(filing("2026-07-02", [SALE]), filing("2026-07-09", [correction], amends=""))
        assert marks(conn) == expected
        assert store.stats(conn)["undated_amendments"] == 1


def test_an_unmatched_row_says_its_filing_was_amended(graph, tmp_path, capsys):
    path = tmp_path / "graph.db"
    conn = graph(
        filing("2026-07-02", [SALE]),
        filing("2026-07-09", [row(150, 10, 750)], amends="2026-07-02"),
        path=path,
    )
    assert store.largest_trades(conn, "S")[1].accession == accession(1)  # still counted
    page = export.entity_json(conn, store.get_entity(conn, OWNER), store.PriceCheck(conn))
    [old] = [t for t in page["tx"] if t["acc"] == accession(1)]
    assert old["am"] == accession(2) and accession(2) in old["am_url"] and "by" not in old
    assert main(["--db", str(path), "show", str(OWNER)]) == 0
    out = capsys.readouterr().out
    assert f"filing later amended by {accession(2)}" in out and "possibly restated" not in out


def test_a_graph_from_an_older_version_is_upgraded_in_place(graph, tmp_path, capsys):
    path = tmp_path / "graph.db"
    filings = (
        filing("2026-07-02", [SALE]),
        filing("2026-07-09", [row(100, 10, 900, code="F")], amends="2026-07-02"),
    )
    graph(*filings, path=path).close()
    old = sqlite3.connect(path)
    old.executescript(
        "ALTER TABLE filing DROP COLUMN original_filed; DROP TABLE amended;"
        "DELETE FROM superseded; PRAGMA user_version = 1"
    )
    old.close()

    assert main(["--db", str(path), "stats"]) == 0
    assert "1 amendments without the original's filing date" in capsys.readouterr().out
    conn = graph(*filings, path=path)  # loading the quarter again fills in the date
    assert not store.is_stale(conn) and marks(conn) == {(1, 100): 2}
