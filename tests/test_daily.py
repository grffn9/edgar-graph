"""The daily top-up, tested with invented filings in the layout EDGAR documents."""

import http.client
import json
import sqlite3
import urllib.error
from datetime import date

import pytest
from conftest import ACME, GLOBEX, JANE, SECRET_ADDRESS, write_dataset
from test_sec import FakeResponse

from edgar_graph import daily, export, load, sec, store
from edgar_graph.cli import main

FOLDER = "https://www.sec.gov/Archives/edgar/daily-index/2026/QTR4/"
INDEX = FOLDER + "master.20261001.idx"
HEADER = "Description: Daily Index\n\nCIK|Company Name|Form Type|Date Filed|File Name\n" + "-" * 80


def trade(code="S", shares="100", price="12.50", day="2026-09-30-05:00", ad="D", table="non"):
    kind = "nonDerivative" if table == "non" else "derivative"
    return f"""<{kind}Table><{kind}Transaction>
      <securityTitle><value>Common Stock</value></securityTitle>
      <transactionDate><value>{day}</value></transactionDate>
      <transactionCoding><transactionFormType>4</transactionFormType>
        <transactionCode>{code}</transactionCode></transactionCoding>
      <transactionAmounts>
        <transactionShares><value>{shares}</value></transactionShares>
        <transactionPricePerShare><value>{price}</value></transactionPricePerShare>
        <transactionAcquiredDisposedCode><value>{ad}</value></transactionAcquiredDisposedCode>
      </transactionAmounts>
      <postTransactionAmounts><sharesOwnedFollowingTransaction><value>900</value>
        </sharesOwnedFollowingTransaction></postTransactionAmounts>
      <ownershipNature><directOrIndirectOwnership><value>D</value>
        </directOrIndirectOwnership></ownershipNature>
    </{kind}Transaction></{kind}Table>"""


def submission(form="4", body=None, issuer="0000001000", owner="0000005001", name="DOE JANE A"):
    street, city, zipcode = SECRET_ADDRESS
    return f"""<SEC-DOCUMENT>x.txt : 20261001
<SEC-HEADER>
  STREET 1: {street}
  CITY: {city}
</SEC-HEADER>
<DOCUMENT>
<TYPE>{form}
<TEXT>
<XML>
<?xml version="1.0"?>
<ownershipDocument>
  <documentType>{form}</documentType><periodOfReport>2026-09-30</periodOfReport>
  <issuer><issuerCik>{issuer}</issuerCik><issuerName>ACME CORP /DE/</issuerName>
    <issuerTradingSymbol>NYSE: ACME</issuerTradingSymbol></issuer>
  <reportingOwner>
    <reportingOwnerId><rptOwnerCik>{owner}</rptOwnerCik><rptOwnerName>{name}</rptOwnerName>
    </reportingOwnerId>
    <reportingOwnerAddress><rptOwnerStreet1>{street}</rptOwnerStreet1>
      <rptOwnerCity>{city}</rptOwnerCity><rptOwnerZipCode>{zipcode}</rptOwnerZipCode>
    </reportingOwnerAddress>
    <reportingOwnerRelationship><isDirector>true</isDirector><isOfficer>0</isOfficer>
    </reportingOwnerRelationship>
  </reportingOwner>
  <aff10b5One>1</aff10b5One>
  {trade() if body is None else body}
</ownershipDocument>
</XML>
</TEXT>
</DOCUMENT>"""


def accession(n: int) -> str:
    return f"0000009000-26-{n:06d}"


def fake_day(filings: dict[int, str | int], forms: dict[int, str] | None = None):
    """A client for one day whose index lists each filing twice, as EDGAR does."""
    lines = [HEADER]
    answers: dict[str, bytes | int] = {}
    for n, body in filings.items():
        form = (forms or {}).get(n, "4")
        for cik in (1000, 5001):
            path = f"edgar/data/{cik}/{accession(n)}.txt"
            lines.append(f"{cik}|SOMEONE|{form}|20261001|{path}")
            answers[daily.ARCHIVES + path] = body if isinstance(body, int) else body.encode()
    lines.append("320193|OTHER CO|8-K|20261001|edgar/data/320193/0000320193-26-000001.txt")
    answers[INDEX] = "\n".join(lines).encode()
    names = ["form.20261001.idx", "master.20261001.idx", "master.20260930.idx", "sitemap.xml"]
    listing = {"directory": {"item": [{"name": name} for name in names]}}
    answers[FOLDER + "index.json"] = json.dumps(listing).encode()
    seen: list[str] = []

    def opener(request, timeout):
        seen.append(request.full_url)
        answer = answers.get(request.full_url, 404)
        if isinstance(answer, int):
            raise urllib.error.HTTPError(request.full_url, answer, "error", {}, None)  # type: ignore[arg-type]
        return FakeResponse(answer)

    client = sec.SecClient("Jane Doe jane@example.com", min_interval=0, opener=opener)
    return client, answers, seen


DAY = date(2026, 10, 1)


def test_published_days_come_from_the_folder_listing():
    client, _, _ = fake_day({})
    assert daily.published_days(client, date(2026, 10, 1), date(2026, 10, 3)) == [(DAY, INDEX)]


def test_a_day_adds_each_filing_once_to_the_existing_graph(db):
    client, _, seen = fake_day({1: submission()})
    result = daily.load_day(db, client, DAY, INDEX)
    assert (result.filings, result.transactions, result.skipped) == (1, 1, 0)
    assert len(seen) == 2  # the index and one copy of the filing
    row = db.execute("SELECT * FROM filing WHERE accession = ?", (accession(1),)).fetchone()
    assert (row["filed"], row["quarter"], row["plan_10b5_1"]) == ("2026-10-01", "2026q4", 1)
    newest = store.transactions(db, JANE)[0][0]
    assert (newest.date, newest.shares, newest.price) == ("2026-09-30", 100, 12.5)
    link = next(link for link in store.links(db, JANE) if link.other.cik == ACME)
    assert (link.filings, link.last_filed) == (2, "2026-10-01")
    daily.load_day(db, client, DAY, INDEX)
    assert len(seen) == 3  # rerun: only the index again


def test_numbers_are_rounded_like_the_quarterly_data_sets(db):
    client, _, _ = fake_day({1: submission(body=trade(shares="10.0050", price="12.3456"))})
    daily.load_day(db, client, DAY, INDEX)
    row = db.execute("SELECT * FROM txn WHERE accession = ?", (accession(1),)).fetchone()
    assert (row["shares"], row["price"]) == (10.01, 12.35)


def test_bad_filings_are_skipped_and_recorded(db):
    nan = submission(body=trade(shares="NaN", price="", day="soon"))
    client, _, _ = fake_day(
        {
            1: submission().replace("</issuer>", ""),
            2: "<SEC-DOCUMENT>no xml here",
            3: submission(issuer=""),
            4: submission(owner="n/a"),
            5: submission().replace("<issuer>", "<!DOCTYPE x><issuer>"),
            6: 404,
            7: nan,
        }
    )
    result = daily.load_day(db, client, DAY, INDEX)
    assert (result.filings, result.skipped) == (1, 6)
    reasons = [row[0] for row in db.execute("SELECT reason FROM skipped ORDER BY accession")]
    assert reasons == [
        "malformed XML",
        "no ownership XML",
        "no issuer CIK",
        "no reporting owner CIK",
        "declares XML entities",
        "not found on sec.gov",
    ]
    row = db.execute("SELECT * FROM txn WHERE accession = ?", (accession(7),)).fetchone()
    assert (row["shares"], row["price"], row["date"]) == (None, None, None)


def test_an_interrupted_day_resumes_where_it_stopped(db):
    client, answers, seen = fake_day({1: submission(), 2: 429})
    with pytest.raises(sec.SecError, match="429"):
        daily.load_day(db, client, DAY, INDEX)
    assert store.loaded_days(db) == set()
    assert store.stats(db)["partial_days"] == 1
    blocked = f"{daily.ARCHIVES}edgar/data/1000/{accession(2)}.txt"
    answers[blocked] = submission().encode()
    seen.clear()
    daily.load_day(db, client, DAY, INDEX)
    assert seen == [INDEX, blocked]
    assert store.loaded_days(db) == {"2026-10-01"}


def test_an_amendment_marks_the_trade_it_restates_and_nothing_else(db):
    both = trade().replace("</nonDerivativeTable>", "") + trade(shares="70", price="13").replace(
        "<nonDerivativeTable>", ""
    )
    amended = submission("4/A", trade(price="12.75"))
    client, _, _ = fake_day({1: submission(body=both), 2: amended}, {2: "4/A"})
    daily.load_day(db, client, DAY, INDEX)
    trades = [t for t in store.transactions(db, JANE)[0] if t.filed == "2026-10-01"]
    marks = {(t.accession[-1], t.shares): t.superseded_by for t in trades}
    assert marks == {("1", 100): accession(2), ("1", 70): None, ("2", 100): None}
    assert (100, 12.5) not in [(t.shares, t.price) for t in store.largest_trades(db, "S")]


def test_the_original_filing_date_is_read_and_used(db):
    dated = submission("4/A", trade(code="G")).replace(
        "<issuer>", "<dateOfOriginalSubmission>2026-10-01</dateOfOriginalSubmission><issuer>"
    )
    client, _, _ = fake_day({1: submission(), 2: dated}, {2: "4/A"})
    daily.load_day(db, client, DAY, INDEX)
    stored = dict(
        db.execute("SELECT accession, original_filed FROM filing WHERE filed > '2026-10'")
    )
    assert stored == {accession(1): None, accession(2): "2026-10-01"}
    marks = {t.accession: t.superseded_by for t in store.transactions(db, JANE)[0]}
    assert marks[accession(1)] == accession(2)  # only the code changed


def test_an_ambiguous_amendment_marks_nothing(db):
    lots = trade(shares="100", price="10").replace("</nonDerivativeTable>", "") + trade(
        shares="200", price="10"
    ).replace("<nonDerivativeTable>", "")
    amended = submission("4/A", trade(shares="150", price="10"))
    client, _, _ = fake_day({1: submission(body=lots), 2: amended}, {2: "4/A"})
    daily.load_day(db, client, DAY, INDEX)
    assert store.superseded_count(db, JANE) == 0


def test_a_web_page_attached_to_a_filing_does_not_block_it(db):
    client, _, _ = fake_day({1: submission() + "<!DOCTYPE html><p>Power of attorney</p>"})
    assert daily.load_day(db, client, DAY, INDEX).skipped == 0


def test_absurd_numbers_are_dropped_not_fatal(db):
    client, _, _ = fake_day({1: submission(body=trade(price="1e30"))})
    daily.load_day(db, client, DAY, INDEX)
    assert store.transactions(db, JANE)[0][0].price is None


def test_a_dropped_connection_is_a_sec_error():
    def opener(request, timeout):
        raise http.client.RemoteDisconnected("gone")

    client = sec.SecClient("Jane Doe jane@example.com", min_interval=0, opener=opener)
    with pytest.raises(sec.SecError, match="broke"):
        client.get(INDEX)


def test_a_gap_left_by_since_is_filled_later(db):
    db.execute("INSERT INTO daily_log VALUES ('2026-12-01')")
    assert store.next_day(db) == DAY


def test_the_quarterly_data_set_replaces_daily_rows(db, tmp_path):
    client, _, _ = fake_day({1: submission(), 2: "junk"})
    daily.load_day(db, client, DAY, INDEX)
    load.load_quarter(db, write_dataset(tmp_path / "2026q4_form345.zip", {}))
    left = db.execute("SELECT COUNT(*) FROM filing WHERE quarter = '2026q4'").fetchone()[0]
    stats = store.stats(db)
    assert (left, stats["daily_days"], stats["skipped"]) == (0, 0, 0)


def test_graphs_made_before_this_version_get_their_amendments_matched(db, db_path):
    db.executescript("DELETE FROM superseded; PRAGMA user_version = 0")
    conn = store.connect(db_path)
    assert store.superseded_count(conn, GLOBEX) == 1
    conn.close()


def test_update_command_through_to_the_site(capsys, db_path, tmp_path, monkeypatch):
    client, _, _ = fake_day({1: submission(), 2: submission("4/A", trade(price="12.75"))})
    monkeypatch.setattr(sec, "SecClient", lambda agent: client)
    monkeypatch.setenv(sec.USER_AGENT_ENV, "Jane Doe jane@example.com")
    args = ["--db", str(db_path), "update", "--until", "2026-10-02"]
    assert main(args) == 0  # starts the day after 2026q3 ends
    assert "Loaded 2026-10-01: 2 filings, 2 transactions" in capsys.readouterr().out

    out = tmp_path / "public"
    conn = store.connect(db_path)
    export.export_site(conn, out)
    conn.close()
    page = json.loads((out / "data" / "e" / f"{JANE}.json").read_text(encoding="utf-8"))
    [old] = [t for t in page["tx"] if t["acc"] == accession(1)]
    assert old["by"] == accession(2) and accession(2) in old["by_url"]
    assert page["tx_restated"] == 1
    meta = json.loads((out / "data" / "meta.json").read_text(encoding="utf-8"))
    assert (meta["daily_days"], meta["daily_first"]) == (1, "2026-10-01")
    text = "".join(p.read_text(encoding="utf-8") for p in out.rglob("*.json"))
    conn = store.connect(db_path)
    text += "\n".join(conn.iterdump())
    conn.close()
    assert not any(secret in text for secret in SECRET_ADDRESS)


DAY_2 = date(2026, 10, 2)
INDEX_2 = FOLDER + "master.20261002.idx"


@pytest.fixture
def two_days(db_path, monkeypatch):
    """Day 1 holds a sale, day 2 its amendment. Returns the answers and a list of rebuilds."""
    client, answers, _ = fake_day({1: submission()})
    path = f"edgar/data/1000/{accession(2)}.txt"
    answers[INDEX_2] = f"{HEADER}\n1000|SOMEONE|4/A|20261002|{path}".encode()
    answers[daily.ARCHIVES + path] = submission("4/A", trade(price="12.75")).encode()
    names = [{"name": url.rsplit("/", 1)[1]} for url in (INDEX, INDEX_2)]
    answers[FOLDER + "index.json"] = json.dumps({"directory": {"item": names}}).encode()
    monkeypatch.setattr(sec, "SecClient", lambda agent: client)
    monkeypatch.setenv(sec.USER_AGENT_ENV, "Jane Doe jane@example.com")
    rebuilds = []
    rebuild = store.rebuild_derived

    def counted(conn):
        rebuilds.append(1)
        rebuild(conn)

    monkeypatch.setattr(store, "rebuild_derived", counted)
    return client, answers, rebuilds


def assert_derived_is_current(path, filings, restated):
    """Read the tables as they are on disk: opening through store.connect would repair them."""
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        assert not store.is_stale(conn)
        link = next(link for link in store.links(conn, JANE) if link.other.cik == ACME)
        assert (link.filings, store.superseded_count(conn, JANE)) == (filings, restated)
    finally:
        conn.close()


def test_a_run_of_several_days_rebuilds_once(two_days, db_path):
    _, _, rebuilds = two_days
    assert main(["--db", str(db_path), "update", "--until", "2026-10-03"]) == 0
    assert len(rebuilds) == 1
    assert_derived_is_current(db_path, filings=3, restated=1)
    assert main(["--db", str(db_path), "update", "--until", "2026-10-03"]) == 0
    assert len(rebuilds) == 1  # nothing new, nothing rebuilt


def test_a_run_that_stops_early_still_rebuilds(two_days, db_path, capsys):
    _, answers, rebuilds = two_days
    answers[INDEX_2] = 429
    assert main(["--db", str(db_path), "update", "--until", "2026-10-03"]) == 1
    assert "429" in capsys.readouterr().err
    assert len(rebuilds) == 1
    assert_derived_is_current(db_path, filings=2, restated=0)


def test_ctrl_c_still_rebuilds(two_days, db_path, monkeypatch):
    client, _, rebuilds = two_days
    get = client.get

    def interrupted(url):
        if url == INDEX_2:
            raise KeyboardInterrupt
        return get(url)

    monkeypatch.setattr(client, "get", interrupted)
    with pytest.raises(KeyboardInterrupt):
        main(["--db", str(db_path), "update", "--until", "2026-10-03"])
    assert len(rebuilds) == 1
    assert_derived_is_current(db_path, filings=2, restated=0)


def test_after_a_kill_between_days_the_next_command_rebuilds(two_days, db_path, capsys):
    client, _, rebuilds = two_days
    conn = store.connect(db_path)
    for day, url in ((DAY, INDEX), (DAY_2, INDEX_2)):
        daily.load_day(conn, client, day, url, rebuild=False)
    conn.close()  # what a killed run leaves: both days committed, no rebuild
    conn = sqlite3.connect(db_path)
    assert store.is_stale(conn) and rebuilds == []
    conn.close()
    assert main(["--db", str(db_path), "stats"]) == 0
    assert "2 matched to a later amendment" in capsys.readouterr().out
    assert len(rebuilds) == 1
    assert_derived_is_current(db_path, filings=3, restated=1)


def test_a_failed_rebuild_leaves_the_graph_marked_stale(two_days, db, monkeypatch):
    client, _, _ = two_days
    daily.load_day(db, client, DAY, INDEX, rebuild=False)
    monkeypatch.setattr(store, "_REBUILD_SUPERSEDED", "not sql")
    links = db.execute("SELECT COUNT(*) FROM link").fetchone()[0]
    with pytest.raises(sqlite3.OperationalError):
        store.refresh_derived(db)
    assert store.is_stale(db)
    assert db.execute("SELECT COUNT(*) FROM link").fetchone()[0] == links


def test_update_on_an_empty_graph_needs_a_first_day(capsys, tmp_path):
    assert main(["--db", str(tmp_path / "new.db"), "update"]) == 1
    assert "--since" in capsys.readouterr().err
