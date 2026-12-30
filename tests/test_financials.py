"""Annual figures from an invented companyfacts.zip in the layout the SEC describes."""

import json
import sqlite3
from pathlib import Path

import pytest
from conftest import ACME, GLOBEX, JANE
from test_companies import Response, client, write_submissions

from edgar_graph import export, financials, sec, store
from edgar_graph.cli import main
from edgar_graph.financials import FIGURES, Fact
from edgar_graph.load import DatasetError

CONTRACT = "us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax"
COVER = "dei:EntityCommonStockSharesOutstanding"


def acc(year: int, n: int = 1) -> str:
    return f"0000001000-{year % 100:02}-{n:06}"


def fact(amount, year: int, /, by: int | None = None, **fields) -> dict:
    """A calendar year's figure, from the 10-K filed in year `by` (the next one by default)."""
    by = by or year + 1
    row = {
        "start": f"{year}-01-01",
        "end": f"{year}-12-31",
        "val": amount,
        "accn": acc(by),
        "fy": by - 1,  # the filing's year, whatever year the number is for
        "fp": "FY",
        "form": "10-K",
        "filed": f"{by}-02-20",
        **fields,
    }
    return {key: value for key, value in row.items() if value is not None}


def shares(amount, end: str, by: int, **fields) -> dict:
    return fact(amount, by - 1, start=None, end=end, **fields)


def facts(tags: dict[str, list], unit: str = "USD") -> dict:
    found: dict = {}
    for name, rows in tags.items():
        taxonomy, tag = name.split(":")
        kind = "shares" if "Shares" in tag else unit
        found.setdefault(taxonomy, {})[tag] = {"label": tag, "units": {kind: rows}}
    return found


def company(cik: int, tags: dict[str, list]) -> dict:
    return {"cik": cik, "entityName": "SOMEONE", "facts": facts(tags)}


def picked(tags: dict[str, list], key: str = "revenue", unit: str = "USD"):
    """[(period end, value, tag, accession, earlier value)] for one figure."""
    return [
        (
            r.latest.end,
            r.latest.value,
            r.latest.tag,
            r.latest.accession,
            r.earlier and r.earlier.value,
        )
        for r in financials.pick(facts(tags, unit))
        if r.figure.key == key
    ]


MEMBERS: dict[str, dict | str] = {
    f"CIK{ACME:010}.json": company(
        ACME,
        {
            "us-gaap:Revenues": [
                fact(900, 2023),
                fact(880, 2023, by=2025),
                fact(1000, 2024),
            ],
            "us-gaap:NetIncomeLoss": [fact(-50, 2024)],
            COVER: [shares(5_000_000, "2025-02-10", by=2025)],
        },
    ),
    f"CIK{GLOBEX:010}.json": "{}",  # many filers have an entry and no facts
    f"CIK{JANE:010}.json": company(JANE, {"us-gaap:Revenues": [fact(1, 2024)]}),
}


@pytest.fixture
def bulk(tmp_path: Path) -> Path:
    return write_submissions(tmp_path / "companyfacts.zip", MEMBERS)


@pytest.fixture
def loaded(db: sqlite3.Connection, bulk: Path) -> sqlite3.Connection:
    financials.load_financials(db, bulk)
    return db


# ---------- choosing figures ----------


def test_only_full_years_from_annual_reports_count():
    quarterly = {"form": "10-Q", "fp": "Q3", "filed": "2024-11-01"}
    rows = [
        fact(100, 2024),
        fact(70, 2024, end="2024-09-30", **quarterly),  # year to date
        fact(25, 2024, start="2024-07-01", end="2024-09-30", **quarterly),
        fact(95, 2024, end="2024-12-30", **quarterly),  # a year long, but not an annual report
        fact(30, 2024, start="2024-10-01"),  # a fourth quarter inside the 10-K
        fact(190, 2024, start="2023-01-01"),  # two years
        fact(1, 2024, start=None),
    ]
    assert picked({"us-gaap:Revenues": rows}) == [
        ("2024-12-31", 100, "us-gaap:Revenues", acc(2025), None)
    ]


@pytest.mark.parametrize("start", ["2023-10-01", "2023-09-24", "2024-10-01"])
def test_52_and_53_week_years_count_and_transition_periods_do_not(start):
    rows = [fact(100, 2024, start=start, end="2024-09-28")]
    assert len(picked({"us-gaap:Revenues": rows})) == (start < "2024")


def test_the_latest_filing_wins_and_the_different_number_before_is_kept():
    rows = [fact(90, 2022, by=2025), fact(100, 2022), fact(95, 2022, by=2024)]
    assert picked({"us-gaap:Revenues": rows}) == [
        ("2022-12-31", 90, "us-gaap:Revenues", acc(2025), 95)
    ]
    repeated = [fact(100, 2022), fact(100, 2022, by=2024)]
    assert picked({"us-gaap:Revenues": repeated}) == [
        ("2022-12-31", 100, "us-gaap:Revenues", acc(2024), None)
    ]


def test_an_amended_report_replaces_the_original():
    amended = fact(98, 2024, form="10-K/A", accn=acc(2025, 2), filed="2025-06-01")
    assert picked({"us-gaap:Revenues": [amended, fact(100, 2024)]}) == [
        ("2024-12-31", 98, "us-gaap:Revenues", acc(2025, 2), 100)
    ]


def test_the_first_listed_tag_in_a_filing_is_used_and_tags_are_never_added():
    tags = {CONTRACT: [fact(80, 2024)], "us-gaap:Revenues": [fact(100, 2024)]}
    assert [row[1:3] for row in picked(tags)] == [(100, "us-gaap:Revenues")]


def test_a_company_that_changes_tags_keeps_every_year():
    tags = {
        "us-gaap:SalesRevenueNet": [fact(70, 2016), fact(80, 2017)],
        CONTRACT: [fact(78, 2017, by=2019), fact(90, 2018)],
    }
    assert picked(tags) == [
        ("2018-12-31", 90, CONTRACT, acc(2019), None),
        # Another tag can mean something else, so 80 isn't called an earlier version of 78.
        ("2017-12-31", 78, CONTRACT, acc(2019), None),
        ("2016-12-31", 70, "us-gaap:SalesRevenueNet", acc(2017), None),
    ]


def test_a_banks_fee_income_is_not_taken_for_its_revenue():
    bank = {
        CONTRACT: [fact(5, 2024)],
        "us-gaap:InterestAndDividendIncomeOperating": [fact(60, 2024)],
    }
    assert picked(bank) == []
    bank["us-gaap:Revenues"] = [fact(65, 2024)]
    assert [row[1] for row in picked(bank)] == [65]


def test_two_numbers_for_one_period_in_one_filing_are_not_chosen_between():
    assert picked({"us-gaap:Revenues": [fact(100, 2024), fact(101, 2024)]}) == []
    assert len(picked({"us-gaap:Revenues": [fact(100, 2024), fact(100, 2024)]})) == 1


def test_currencies_are_kept_apart():
    both = facts({"ifrs-full:Revenue": [fact(700, 2024, form="20-F")]}, "CNY")
    both["ifrs-full"]["Revenue"]["units"]["USD"] = [fact(100, 2024, form="20-F")]
    found = financials.pick(both)
    assert {(r.latest.unit, r.latest.value) for r in found} == {("CNY", 700), ("USD", 100)}
    assert all(r.earlier is None for r in found)


def test_share_counts_use_the_cover_page_then_the_balance_sheet():
    balance = [shares(480, "2023-12-31", by=2025), shares(490, "2024-12-31", by=2025)]
    tags = {"us-gaap:CommonStockSharesOutstanding": balance}
    assert [row[:2] for row in picked(tags, "shares_outstanding")] == [("2024-12-31", 490)]
    tags[COVER] = [
        shares(500, "2025-02-10", by=2025),
        shares(510, "2025-05-01", by=2025, form="10-Q", accn=acc(2025, 3)),
    ]
    assert [row[:3] for row in picked(tags, "shares_outstanding")] == [("2025-02-10", 500, COVER)]


@pytest.mark.parametrize(
    "bad",
    [
        {"val": "100"},
        {"val": None},
        {"val": True},
        {"val": float("nan")},
        {"val": 10**30},
        {"accn": "../../evil"},
        {"accn": None},
        {"end": "2024-13-31"},
        {"end": 20241231},
        {"filed": "2024-06-01"},  # before the year was over
        {"form": "8-K"},
    ],
)
def test_malformed_facts_are_skipped(bad):
    assert picked({"us-gaap:Revenues": [fact(100, 2024, **bad)]}) == []


def test_unexpected_shapes_are_skipped():
    for odd in ({"us-gaap": None}, {"us-gaap": {"Revenues": []}}, {"dei": {}}):
        assert financials.pick(odd) == []
    assert (
        financials.pick({"us-gaap": {"Revenues": {"units": {"USD": "x", "USD/shares": []}}}}) == []
    )


# ---------- loading ----------


def test_load_keeps_period_unit_and_source_for_companies_in_the_graph(db, bulk):
    result = financials.load_financials(db, bulk)
    assert result == financials.LoadResult(1, 4, without=1, missing=0, unreadable=0)
    revenue, net_income, share_count = FIGURES

    def usd(value, year, filed, tag="us-gaap:Revenues"):
        start, end = f"{year}-01-01", f"{year}-12-31"
        return Fact(tag, "USD", start, end, value, acc(filed), "10-K", f"{filed}-02-20")

    assert financials.of(db, ACME) == [
        financials.Reported(revenue, usd(1000, 2024, 2025), None),
        financials.Reported(revenue, usd(880, 2023, 2025), usd(900, 2023, 2024)),
        financials.Reported(net_income, usd(-50, 2024, 2025, "us-gaap:NetIncomeLoss"), None),
        financials.Reported(
            share_count,
            Fact(COVER, "shares", None, "2025-02-10", 5_000_000, acc(2025), "10-K", "2025-02-20"),
            None,
        ),
    ]
    assert [r.latest.end for r in financials.of(db, ACME, years=1)][:1] == ["2024-12-31"]
    assert len(financials.of(db, ACME, years=1)) == 3
    assert financials.of(db, JANE) == []


def test_reloading_replaces_and_a_bad_file_changes_nothing(loaded, tmp_path):
    before = list(loaded.iterdump())
    submissions = write_submissions(tmp_path / "submissions.zip")
    with pytest.raises(DatasetError, match="no facts"):
        financials.load_financials(loaded, submissions)
    assert list(loaded.iterdump()) == before

    members: dict[str, dict | str] = {
        f"CIK{ACME:010}.json": company(ACME, {"us-gaap:Revenues": [fact(7, 2025)]}),
        f"CIK{GLOBEX:010}.json": company(ACME, {"us-gaap:Revenues": [fact(8, 2025)]}),
    }
    result = financials.load_financials(loaded, write_submissions(tmp_path / "new.zip", members))
    assert result == financials.LoadResult(1, 1, without=0, missing=0, unreadable=1)
    assert loaded.execute("SELECT cik, value FROM financial").fetchall()[0][:] == (ACME, 7)


def test_figures_go_when_their_company_leaves_the_graph(loaded):
    loaded.execute("DELETE FROM filing WHERE issuer_cik = ?", (ACME,))
    loaded.execute("DELETE FROM role")
    store.delete_orphans(loaded)
    assert loaded.execute("SELECT COUNT(*) FROM financial").fetchone()[0] == 0


# ---------- showing ----------


def test_export_carries_the_figures_with_their_filings(loaded, tmp_path):
    export.export_site(loaded, tmp_path / "public")

    def page(cik: int) -> dict:
        return json.loads((tmp_path / f"public/data/e/{cik}.json").read_text(encoding="utf-8"))

    rows = page(ACME)["financials"]
    assert [row["label"] for row in rows] == [
        "Revenue",
        "Revenue",
        "Net income",
        "Shares outstanding",
    ]
    assert rows[1] == {
        "label": "Revenue",
        "start": "2023-01-01",
        "end": "2023-12-31",
        "unit": "USD",
        "tag": "us-gaap:Revenues",
        "value": 880,
        "form": "10-K",
        "filed": "2025-02-20",
        "acc": acc(2025),
        "url": store.filing_url(ACME, acc(2025)),
        "earlier": {
            "value": 900,
            "form": "10-K",
            "filed": "2024-02-20",
            "acc": acc(2024),
            "url": store.filing_url(ACME, acc(2024)),
        },
    }
    assert "financials" not in page(GLOBEX) and "financials" not in page(JANE)


def test_command_line(capsys, db_path, bulk):
    def run(*argv):
        assert main(["--db", str(db_path), *map(str, argv)]) == 0
        return capsys.readouterr().out

    assert "Annual figures" not in run("show", "ACME")
    out = run("financials", "--file", bulk)
    assert "Loaded 4 annual figures of 1 companies" in out
    assert "No such figures: 1 companies" in out
    out = run("show", "ACME")
    assert "2024-01-01 to 2024-12-31" in out and "1,000 USD" in out and "-50 USD" in out
    assert f"An earlier filing gave 900 USD: {acc(2024)}, filed 2024-02-20" in out
    assert "5,000,000 shares" in out


def test_command_line_reports_problems_before_downloading(capsys, db_path, monkeypatch):
    monkeypatch.delenv(sec.USER_AGENT_ENV, raising=False)
    for argv, message in (
        (["--file", "nope.zip"], "No such file"),
        (["--file", "nope.zip", "--refresh"], "not both"),
        ([], sec.USER_AGENT_ENV),
    ):
        assert main(["--db", str(db_path), "financials", *argv]) == 1
        assert message in capsys.readouterr().err


def test_download_saves_under_the_files_own_name(tmp_path):
    answer = client(Response(b"PK facts"), sec.COMPANYFACTS_URL)
    path = sec.download_bulk(answer, sec.COMPANYFACTS_URL, tmp_path)
    assert path == tmp_path / "companyfacts.zip" and path.read_bytes() == b"PK facts"
