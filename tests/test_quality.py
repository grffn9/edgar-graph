"""The `quality` command, on invented filings: one or more for each kind of case it counts."""

import json
import shutil
import sqlite3
import subprocess
from pathlib import Path

import pytest
from conftest import entity_page, write_dataset

from edgar_graph import export, load, quality, store
from edgar_graph.cli import main

ISSUER = 3000
ANN, BOB, GIL = 6001, 6002, 6003
FUND, MANAGER, PARTNER = 7001, 7002, 7003


def acc(n: int) -> str:
    return f"0000006000-26-{n:06d}"


def trade(date="08-SEP-2026", code="S", shares="100", price="20", after="900", **more) -> dict:
    return {
        "SECURITY_TITLE": "Common Stock",
        "TRANS_DATE": date,
        "TRANS_CODE": code,
        "TRANS_SHARES": shares,
        "TRANS_PRICEPERSHARE": price,
        "TRANS_ACQUIRED_DISP_CD": "D",
        "SHRS_OWND_FOLWNG_TRANS": after,
        "DIRECT_INDIRECT_OWNERSHIP": "D",
        **more,
    }


def filing(n: int, owners, *trades, issuer=ISSUER, ticker="WDGT", **submission) -> tuple:
    return (
        {
            "ACCESSION_NUMBER": acc(n),
            "FILING_DATE": "10-SEP-2026",
            "PERIOD_OF_REPORT": "08-SEP-2026",
            "DOCUMENT_TYPE": "4",
            "ISSUERCIK": str(issuer),
            "ISSUERNAME": f"WIDGET {issuer} INC",
            "ISSUERTRADINGSYMBOL": ticker,
            **submission,
        },
        [
            {
                "ACCESSION_NUMBER": acc(n),
                "RPTOWNERCIK": str(cik),
                "RPTOWNERNAME": f"FILER {cik} LLC",
                "RPTOWNER_RELATIONSHIP": "TenPercentOwner",
            }
            for cik in owners
        ],
        [{"ACCESSION_NUMBER": acc(n), **row} for row in trades],
    )


@pytest.fixture
def graph_of(tmp_path):
    """Load invented filings into a graph file and return its path."""

    def build(*filings) -> Path:
        rows = [row for _, _, trades in filings for row in trades]
        tables = {
            "SUBMISSION.tsv": [submission for submission, _, _ in filings],
            "REPORTINGOWNER.tsv": [owner for _, owners, _ in filings for owner in owners],
            "NONDERIV_TRANS.tsv": [
                {**row, "NONDERIV_TRANS_SK": str(i)} for i, row in enumerate(rows, start=1)
            ],
        }
        path = tmp_path / "graph.db"
        conn = store.connect(path)
        load.load_quarter(conn, write_dataset(tmp_path / "2026q3_form345.zip", tables))
        conn.close()
        return path

    return build


def cases(path: Path) -> dict[str, quality.Case]:
    """The cases that were found, by the start of their title."""
    conn = quality.open_read_only(path)
    try:
        return {case.title: case for case in quality.measure(conn).cases if case.count}
    finally:
        conn.close()


def only(path: Path, title: str) -> quality.Case:
    found = cases(path)
    assert [name for name in found if name.startswith(title)] == list(found), list(found)
    [case] = found.values()
    return case


def test_ordinary_filings_have_no_cases(graph_of):
    path = graph_of(
        filing(1, [ANN], trade()),
        filing(2, [BOB], trade(shares="150")),
        filing(3, [ANN], trade(date="09-SEP-2026", after="800")),
        # A whole board gets the same grant on the same day: not one block.
        filing(4, [ANN], trade(code="A", shares="50", price="0", after="50")),
        filing(5, [BOB], trade(code="A", shares="50", price="0", after="50")),
        # An amendment is meant to repeat the filing it corrects.
        filing(6, [ANN], trade(), DOCUMENT_TYPE="4/A", FILING_DATE="12-SEP-2026"),
    )
    assert cases(path) == {}


def test_a_filing_sent_twice(graph_of):
    lots = (trade(), trade(shares="300"))
    path = graph_of(filing(1, [ANN], *lots), filing(2, [ANN], *lots), filing(3, [BOB], trade("")))
    case = cases(path)["Filing sent more than once (same filers, same trades)"]
    assert (case.count, case.examples) == (1, (f"{acc(1)} = {acc(2)}",))
    assert dict(case.dollars) == {("S", False): 8000}  # one copy is extra, not both


def test_a_filing_without_trades_sent_twice(graph_of):
    path = graph_of(
        filing(1, [ANN], DOCUMENT_TYPE="3"),
        filing(2, [ANN], DOCUMENT_TYPE="3"),
        filing(3, [BOB], DOCUMENT_TYPE="3"),
    )
    case = only(path, "Filing without trades sent more than once")
    assert (case.count, case.examples) == (1, (f"{acc(1)} = {acc(2)}",))


def test_one_trade_repeated_by_the_same_filers(graph_of):
    path = graph_of(
        filing(1, [ANN], trade(), trade()),  # two equal lots in one filing are not a repeat
        filing(2, [ANN], trade(), trade(shares="5")),
    )
    case = only(path, "Trade repeated in another filing by the same filers")
    assert (case.count, case.dollars["S", False]) == (1, 2000)


def test_joint_filers_split_across_filings(graph_of):
    path = graph_of(
        filing(1, [FUND, MANAGER], trade()),
        filing(2, [PARTNER], trade()),
        filing(3, [PARTNER], trade()),  # and one of them sent twice, which is its own case
    )
    found = cases(path)
    assert len(found) == 2
    case = found["Joint filers split across filings (same trades, different filers)"]
    assert (case.count, case.examples) == (1, (f"{acc(1)} = {acc(2)}",))


def test_a_fund_and_its_manager_reporting_the_same_shares(graph_of):
    path = graph_of(
        filing(1, [FUND], trade(after="1000")),
        filing(2, [MANAGER], trade(after="5000", DIRECT_INDIRECT_OWNERSHIP="I")),
    )
    case = only(path, "Trade also reported by other filers")
    assert (case.count, case.examples) == (1, (f"{acc(1)} = {acc(2)}",))


@pytest.mark.parametrize(
    ("change", "title"),
    [
        ({"date": ""}, "Trade date missing"),
        ({"date": "31-FEB-2026"}, "Trade date missing"),
        ({"date": "08-SEP-2206"}, "Trade dated after its filing"),
        ({"date": "08-SEP-0026"}, "Trade dated before 1934"),
        ({"date": "08-SEP-2016"}, "Trade dated more than two years before"),
        ({"shares": ""}, "Share count missing"),
        ({"shares": "0"}, "Zero shares"),
        ({"shares": "-100"}, "Negative shares"),
        ({"code": ""}, "Transaction code missing"),
        ({"code": "Q"}, "Transaction code the SEC doesn't define"),
    ],
)
def test_malformed_trades(graph_of, change, title):
    case = only(graph_of(filing(1, [ANN], trade(**change))), title)
    assert case.count == 1 and case.examples[0].startswith(f"{acc(1)}: dated ")


@pytest.mark.parametrize(
    ("change", "title"),
    [
        ({"PERIOD_OF_REPORT": ""}, "Period of report missing"),
        ({"PERIOD_OF_REPORT": "08-SEP-2206"}, "Period of report missing"),
        ({"ticker": "NONE"}, "Company without a ticker"),
        ({"ticker": "$WDGT?"}, "Ticker that doesn't look like"),
        ({"owners": [ISSUER]}, "Owner is also the issuer"),
    ],
)
def test_malformed_filings(graph_of, change, title):
    path = graph_of(filing(1, **{"owners": [ANN], **change}), filing(2, [BOB], issuer=4000))
    case = only(path, title)
    assert case.count == 1 and case.examples[0].startswith(acc(1))


def test_tickers_with_share_classes_are_not_odd(graph_of):
    assert cases(graph_of(filing(1, [ANN], ticker="NYSE: LEN, LEN.B"))) == {}


def test_the_command_reports_counts_shares_and_examples(graph_of, capsys):
    typo = trade(price="60000", shares="1")
    path = graph_of(
        *(filing(n, [ANN], trade()) for n in range(1, 5)),
        filing(5, [BOB], trade(shares="150")),
        filing(6, [GIL], trade(shares="150", date="07-SEP-2026")),
        filing(7, [FUND], trade(shares="200")),
        filing(8, [MANAGER], typo),
    )
    before = path.read_bytes()
    assert main(["--db", str(path), "quality", "--examples", "0"]) == 0
    out = capsys.readouterr().out
    assert "Checked 8 filings and 8 transactions (2026q3)" in out
    assert "Sales: $78,000, or $18,000 without unusual prices" in out
    # Three extra copies of $2,000 each, of all sales and of those with plausible prices.
    assert (
        "same trades): 3 extra filings\n  0.00% of purchases (0.00%), 7.69% of sales (33.33%)"
        in (out)
    )
    assert "\nNegative shares: 0 trades\n" in out
    assert acc(1) not in out

    assert main(["--db", str(path), "quality"]) == 0
    assert " = ".join(acc(n) for n in range(1, 5)) in capsys.readouterr().out
    assert path.read_bytes() == before


def test_the_graph_is_opened_read_only(db_path):
    conn = quality.open_read_only(db_path)
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        conn.execute("DELETE FROM txn")
    conn.close()


def test_a_missing_empty_or_foreign_file_is_a_friendly_error(tmp_path, capsys):
    path = tmp_path / "graph.db"
    assert main(["--db", str(path), "quality"]) == 1
    assert "No database at" in capsys.readouterr().err and not path.exists()
    path.write_bytes(b"")
    assert main(["--db", str(path), "quality"]) == 1
    assert "as a graph" in capsys.readouterr().err
    store.connect(path).close()
    assert main(["--db", str(path), "quality"]) == 1
    assert "no filings yet" in capsys.readouterr().err


# What the site does with the cases that would mislead.


def test_a_trade_dated_after_its_filing_does_not_head_the_list(graph_of, tmp_path, capsys):
    path = graph_of(
        filing(1, [ANN], trade("08-SEP-2206")),
        filing(2, [ANN], trade("20-SEP-2026"), FILING_DATE="21-SEP-2026"),
        filing(3, [ANN], trade("01-SEP-2026"), FILING_DATE="02-SEP-2026"),
        filing(4, [ANN], trade("")),
    )
    conn = store.connect(path)
    trades, _ = store.transactions(conn, ISSUER)
    assert [t.accession for t in trades] == [acc(2), acc(1), acc(3), acc(4)]
    assert [t.misdated for t in trades] == [False, True, False, False]
    assert trades[1].date == "2206-09-08"  # still shown as filed

    # With company events on the page, app.js sorts both together.
    conn.execute(
        "INSERT INTO company_event VALUES ('0000003000-26-000001', ?, '5.02', '8-K',"
        " '2026-09-15', '2026-09-15')",
        (ISSUER,),
    )
    conn.commit()
    site = tmp_path / "public"
    export.export_site(conn, site)
    conn.close()

    main(["--db", str(path), "show", str(ISSUER)])
    assert capsys.readouterr().out.count("dated after the filing, check it") == 1

    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    renderer = Path(__file__).with_name("render_page.mjs")
    done = subprocess.run(
        [node, str(renderer), str(site), f"#/e/{ISSUER}"],
        capture_output=True,
        encoding="utf-8",
        check=True,
        timeout=60,
    )
    text = json.loads(done.stdout)["text"]
    places = [text.index(mark) for mark in ("2026-09-20", "2026-09-15", "2206-09-08", "2026-09-01")]
    assert places == sorted(places)
    assert text.count("date after filing") == 1


def test_an_owner_that_is_the_issuer_is_not_its_own_insider(graph_of, tmp_path):
    path = graph_of(filing(1, [ISSUER], trade()), filing(2, [ANN], trade(shares="5")))
    conn = store.connect(path)
    export.export_site(conn, tmp_path / "public")
    page = entity_page(tmp_path / "public", ISSUER)
    assert [link["ent"][0] for link in page["links"]] == [ANN]
    assert (page["kind"], page["tx_total"]) == ("company", 2)
    conn.close()


def test_the_largest_sales_leave_out_zero_and_negative_shares_and_missing_codes(graph_of):
    path = graph_of(
        filing(1, [ANN], trade(shares="0"), trade(shares="-9000"), trade(code="")),
        filing(2, [BOB], trade(shares="5")),
    )
    conn = store.connect(path)
    assert [t.accession for t in store.largest_trades(conn, "S")] == [acc(2)]
    conn.close()
