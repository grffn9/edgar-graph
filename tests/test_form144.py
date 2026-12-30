"""Form 144 notices, tested with invented filings in the layout docs/form-144.md describes."""

import json
from datetime import date

import pytest
from conftest import ACME, GLOBEX, JANE, SECRET_ADDRESS, write_dataset
from test_daily import DAY, HEADER, INDEX, accession, fake_day, submission

from edgar_graph import daily, export, form144, load, sec, store
from edgar_graph.cli import main

SELLER = 7001  # known only from notices
PRIVATE = (
    *SECRET_ADDRESS,
    "555-0100",
    "agent@example.com",
    "/s/ Secret Signer",
    "Secret Broker",
    "Secret remark",
)


def line(units="500", value="6250.00", day="10/05/2026", title="Common"):
    return f"""<securitiesInformation><securitiesClassTitle>{title}</securitiesClassTitle>
      <brokerOrMarketmakerDetails><name>Secret Broker</name><address>
        <com:street1>{SECRET_ADDRESS[0]}</com:street1></address></brokerOrMarketmakerDetails>
      <noOfUnitsSold>{units}</noOfUnitsSold><aggregateMarketValue>{value}</aggregateMarketValue>
      <noOfUnitsOutstanding>1000000</noOfUnitsOutstanding>
      <approxSaleDate>{day}</approxSaleDate>
      <securitiesExchangeName>NYSE</securitiesExchangeName></securitiesInformation>"""


def notice(
    seller="0000005001",
    issuer="0000001000",
    account="Jane Doe",
    lines=None,
    amends=None,
    plan="03/02/2026",
    form="144",
):
    street, city, zipcode = SECRET_ADDRESS
    previous = f"<previousAccessionNumber>{amends}</previousAccessionNumber>" if amends else ""
    filers = "".join(
        f"<filer><filerCredentials><cik>{cik}</cik><ccc>XXXXXXXX</ccc></filerCredentials></filer>"
        for cik in ([seller] if isinstance(seller, str) else seller)
    )
    return f"""<SEC-HEADER>STREET 1: {street}</SEC-HEADER>
<DOCUMENT><TYPE>{form}<TEXT><XML>
<?xml version="1.0"?>
<edgarSubmission xmlns="http://www.sec.gov/edgar/ownership"
    xmlns:com="http://www.sec.gov/edgar/common">
  <headerData><submissionType>{form}</submissionType>{previous}
    <filerInfo>{filers}<contact><contactPhoneNumber>555-0100</contactPhoneNumber>
      <contactEmailAddress>agent@example.com</contactEmailAddress></contact></filerInfo>
  </headerData>
  <formData>
    <issuerInfo><issuerCik>{issuer}</issuerCik><issuerName>Acme Corporation</issuerName>
      <issuerAddress><com:street1>{street}</com:street1><com:city>{city}</com:city>
        <com:zipCode>{zipcode}</com:zipCode></issuerAddress>
      <issuerContactPhone>555-0100</issuerContactPhone>
      <nameOfPersonForWhoseAccountTheSecuritiesAreToBeSold>{account}
      </nameOfPersonForWhoseAccountTheSecuritiesAreToBeSold>
      <relationshipsToIssuer><relationshipToIssuer>Director</relationshipToIssuer>
      </relationshipsToIssuer></issuerInfo>
    {line() if lines is None else lines}
    <securitiesSoldInPast3Months><saleDate>09/01/2026</saleDate>
      <amountOfSecuritiesSold>77777</amountOfSecuritiesSold></securitiesSoldInPast3Months>
    <remarks>Secret remark</remarks>
    <noticeSignature><noticeDate>10/01/2026</noticeDate>
      <planAdoptionDates><planAdoptionDate>{plan}</planAdoptionDate></planAdoptionDates>
      <signature>/s/ Secret Signer</signature></noticeSignature>
  </formData>
</edgarSubmission></XML></TEXT></DOCUMENT>"""


def day_of(filings):
    """A fake day where every filing is a 144 or 144/A, by what its XML says."""
    forms = {n: "144/A" if ">144/A<" in str(body) else "144" for n, body in filings.items()}
    return fake_day(filings, forms)


def by_accession(conn, cik):
    return {n.accession: n for n in form144.notices(conn, cik)[0]}


def everything(conn):
    return "\n".join(conn.iterdump())


def test_a_notice_is_stored_apart_from_trades_and_links(db):
    before = {t: db.execute(f"SELECT * FROM {t}").fetchall() for t in ("txn", "role", "link")}
    stats = store.stats(db)
    client, _, seen = day_of({1: notice(), 2: notice(seller=f"{SELLER}", issuer="2000")})
    result = daily.load_day(db, client, DAY, INDEX)
    assert (result.filings, result.transactions, result.notices, result.skipped) == (0, 0, 2, 0)
    assert len(seen) == 3  # the index lists each notice twice; each is fetched once

    [found] = form144.notices(db, JANE)[0]
    assert (found.issuer.cik, found.seller.cik, found.filed) == (ACME, JANE, "2026-10-01")
    assert found.lines == (form144.Line("Common", 500, 6250, "2026-10-05"),)
    assert found.plan_dates == ("2026-03-02",)
    assert found.account is None  # "Jane Doe" adds nothing to "DOE JANE A"
    assert found.current
    for table, rows in before.items():
        assert db.execute(f"SELECT * FROM {table}").fetchall() == rows
    after = store.stats(db)
    assert (after["filings"], after["transactions"]) == (stats["filings"], stats["transactions"])
    assert store.links(db, SELLER) == []


def test_nothing_private_is_stored_or_exported(db, tmp_path):
    client, _, _ = day_of({1: notice()})
    daily.load_day(db, client, DAY, INDEX)
    out = tmp_path / "public"
    export.export_site(db, out)
    text = everything(db) + "".join(p.read_text(encoding="utf-8") for p in out.rglob("*.json"))
    assert not [secret for secret in (*PRIVATE, "77777") if secret in text]


def test_unreadable_notices_are_skipped_and_recorded(db):
    client, _, _ = day_of(
        {
            1: notice().replace("</issuerInfo>", ""),
            2: "<SEC-DOCUMENT>no xml here",
            3: notice(issuer=""),
            4: notice(seller="", account="DOE JANE A"),  # a name the graph knows is no substitute
            5: notice().replace("<headerData>", "<!DOCTYPE x><headerData>"),
            6: 404,
            7: notice(seller=("5001", "5002")),
            8: notice(seller="1000"),
            9: notice(lines=""),
            10: notice(form="10-K"),
        }
    )
    result = daily.load_day(db, client, DAY, INDEX)
    assert (result.notices, result.skipped) == (0, 10)
    rows = db.execute("SELECT reason FROM form144_skipped ORDER BY accession")
    assert [row[0] for row in rows] == [
        "malformed XML",
        "no Form 144 XML",
        "no issuer CIK",
        "no seller CIK",
        "declares XML entities",
        "not found on sec.gov",
        "more than one seller CIK",
        "seller CIK is the company's own",
        "no securities listed",
        "unexpected document type '10-K'",
    ]
    assert store.stats(db)["skipped"] == 0  # that count is for Forms 3, 4 and 5


def test_unreadable_values_are_empty_not_zero(db):
    lines = line(units="NaN", value="-5", day="soon") + line(units="1e30", day="01/01/1933")
    client, _, _ = day_of({1: notice(lines=lines, plan="01/01/1933")})
    daily.load_day(db, client, DAY, INDEX)
    [found] = form144.notices(db, JANE)[0]
    assert found.lines == (
        form144.Line("Common", None, None, None),
        form144.Line("Common", None, 6250, None),
    )
    assert found.plan_dates == ()


def test_the_same_seller_twice_is_one_seller(db):
    client, _, _ = day_of({1: notice(seller=("5001", "0000005001"))})
    assert daily.load_day(db, client, DAY, INDEX).notices == 1


def test_an_amendment_replaces_only_the_notice_it_names(db):
    client, _, _ = day_of(
        {
            1: notice(),
            2: notice(lines=line(units="900")),
            3: notice(form="144/A", amends=accession(1), lines=line(units="400")),
            4: notice(form="144/A", amends=accession(3).replace("-", ""), lines=line(units="300")),
            5: notice(form="144/A", lines=line(units="200")),  # names nothing
            6: notice(form="144/A", amends=accession(2), seller="5002"),  # another seller
        }
    )
    daily.load_day(db, client, DAY, INDEX)
    marks = {a[-1]: n.replaced_by for a, n in by_accession(db, ACME).items()}
    last = accession(4)
    assert marks == {"1": last, "2": None, "3": last, "4": None, "5": None, "6": None}


def test_the_order_on_one_day_comes_from_what_amendments_name(db):
    client, _, _ = day_of(
        {
            1: notice(form="144/A", amends=accession(2)),
            2: notice(form="144/A", amends=accession(3)),
            3: notice(),
        }
    )
    daily.load_day(db, client, DAY, INDEX)
    marks = {a[-1]: n.replaced_by for a, n in by_accession(db, JANE).items()}
    assert marks == {"1": None, "2": accession(1), "3": accession(1)}


def test_amendments_of_a_notice_that_is_not_loaded_replace_each_other(db):
    client, _, _ = day_of(
        {n: notice(form="144/A", amends=accession(99), lines=line(str(n))) for n in (1, 2)}
        | {3: notice(form="144/A", amends=accession(3))}  # names itself
    )
    daily.load_day(db, client, DAY, INDEX)
    marks = {a[-1]: n.replaced_by for a, n in by_accession(db, JANE).items()}
    assert marks == {"1": accession(2), "2": None, "3": None}


def test_a_notice_filed_twice_is_marked_and_a_new_plan_is_not(db):
    client, _, _ = day_of({1: notice(), 2: notice(), 3: notice(lines=line(day="11/05/2026"))})
    daily.load_day(db, client, DAY, INDEX)
    found = by_accession(db, JANE)
    assert {a[-1]: n.repeats for a, n in found.items()} == {"1": None, "2": accession(1), "3": None}
    assert [n.current for n in found.values()] == [True, False, True]


def test_a_notice_never_renames_an_entity_and_a_later_form_4_does(db):
    trust = "Doe Family Trust"
    client, _, _ = day_of({1: notice(account=trust), 2: notice(seller=f"{SELLER}", account=trust)})
    daily.load_day(db, client, DAY, INDEX)
    assert store.get_entity(db, JANE).name == "DOE JANE A"
    assert store.get_entity(db, ACME).name == "ACME CORP /DE/"
    assert by_accession(db, JANE)[accession(1)].account == trust
    seller = store.get_entity(db, SELLER)
    assert (seller.name, seller.kind) == (trust, "organization")

    client, _, _ = fake_day({3: submission(owner=f"{SELLER}", name="ROE RITA")})
    daily.load_day(db, client, date(2026, 9, 1), INDEX)  # even one filed before the notice
    seller = store.get_entity(db, SELLER)
    assert (seller.display, seller.kind) == ("Rita Roe", "person")
    assert by_accession(db, SELLER)[accession(2)].account == trust


def test_loading_a_quarter_keeps_notices_and_the_entities_they_name(db, tmp_path):
    client, _, _ = day_of({1: notice(seller=f"{SELLER}", issuer="8000"), 2: "junk"})
    daily.load_day(db, client, DAY, INDEX)
    load.load_quarter(db, write_dataset(tmp_path / "2026q4_form345.zip", {}))
    assert store.get_entity(db, SELLER) and store.get_entity(db, 8000)
    assert form144.stats(db) == {
        "notices": 1,
        "skipped": 1,
        "days": 1,
        "first": "2026-10-01",
        "last": "2026-10-01",
    }


def test_an_interrupted_day_fetches_only_the_missing_notices(db):
    client, answers, seen = day_of({1: notice(), 2: 429})
    with pytest.raises(sec.SecError, match="429"):
        daily.load_day(db, client, DAY, INDEX)
    assert form144.loaded_days(db) == set()
    blocked = f"{daily.ARCHIVES}edgar/data/1000/{accession(2)}.txt"
    answers[blocked] = notice().encode()
    seen.clear()
    daily.load_day(db, client, DAY, INDEX)
    assert seen == [INDEX, blocked]
    assert form144.loaded_days(db) == {"2026-10-01"}


@pytest.fixture
def update(db_path, monkeypatch):
    monkeypatch.setenv(sec.USER_AGENT_ENV, "Jane Doe jane@example.com")

    def run(client, *args):
        monkeypatch.setattr(sec, "SecClient", lambda agent: client)
        return main(["--db", str(db_path), "update", *args])

    return run


def test_days_loaded_before_this_version_get_only_their_notices(db, update, capsys):
    client, _, seen = fake_day({1: submission(), 2: notice()}, {2: "144"})
    daily.load_day(db, client, DAY, INDEX, forms=load.FORMS)
    db.execute("INSERT INTO skipped VALUES ('x', '2026-10-01', 'kept')")
    db.commit()
    assert not form144.loaded_days(db)
    seen.clear()
    assert update(client, "--until", "2026-10-02") == 0
    assert seen[1:] == [INDEX, f"{daily.ARCHIVES}edgar/data/1000/{accession(2)}.txt"]
    assert "0 filings, 0 transactions, 1 notices of proposed sales" in capsys.readouterr().out
    assert store.stats(db)["skipped"] == 1
    seen.clear()
    assert update(client, "--until", "2026-10-02") == 0
    assert INDEX not in seen


def test_a_day_in_a_loaded_quarter_gets_notices_but_no_other_filings(db, update, tmp_path):
    load.load_quarter(db, write_dataset(tmp_path / "2026q4_form345.zip", {}))
    client, _, _ = fake_day({1: submission(), 2: notice()}, {2: "144"})
    assert update(client, "--since", "2026-10-01", "--until", "2026-10-02") == 0
    assert form144.stats(db)["notices"] == 1
    assert store.stats(db)["last_filed"] < "2026-10-01"
    assert store.loaded_days(db) == set()


def test_a_top_up_resumes_where_notices_stop():
    conn = store.connect(":memory:")
    start, earliest = date(2027, 1, 1), date(2026, 9, 10)
    assert form144.resume_day(conn, start, earliest) == start
    conn.execute("INSERT INTO form144_day VALUES ('2026-11-20')")
    assert form144.resume_day(conn, start, earliest) == date(2026, 11, 21)
    assert form144.resume_day(conn, start, date(2026, 12, 1)) == start  # too long ago
    assert form144.resume_day(conn, None, earliest) is None
    conn.close()


def test_show_stats_and_site_call_them_proposed_sales(db, db_path, tmp_path, capsys):
    client, _, _ = day_of({1: notice(), 2: notice(form="144/A", amends=accession(1))})
    daily.load_day(db, client, DAY, INDEX)
    assert main(["--db", str(db_path), "show", str(ACME)]) == 0
    shown = capsys.readouterr().out
    assert "Proposed sales, not completed sales (Form 144, 2 most recent of 2 notices)" in shown
    assert f"replaced by {accession(2)}" in shown and "planned 2026-10-05" in shown
    assert main(["--db", str(db_path), "stats"]) == 0
    assert "2 notices of proposed sales (Form 144) from 1 filing days" in capsys.readouterr().out

    out = tmp_path / "public"
    export.export_site(db, out)
    pages = out / "data" / "e"
    page = json.loads((pages / f"{JANE}.json").read_text(encoding="utf-8"))
    assert page["notices_total"] == 2 and page["tx_total"] == 3
    old = page["notices"][1]
    assert old["by"] == accession(2) and accession(2) in old["by_url"]
    assert old["lines"] == [
        {"security": "Common", "units": 500, "value": 6250, "date": "2026-10-05"}
    ]
    assert "notices" not in json.loads((pages / f"{GLOBEX}.json").read_text(encoding="utf-8"))
    assert dict(store.search(db, "Doe Jane"))[store.get_entity(db, JANE)] == 4
    assert store.activity(db)[JANE] == 4


def test_the_index_filter_keeps_only_the_forms_asked_for():
    rows = [
        f"1|X|{form}|20261001|edgar/data/1/{accession(n)}.txt"
        for n, form in enumerate(("4", "144", "144/A", "14A"))
    ]
    text = "\n".join([HEADER, *rows])
    assert [e.form for e in daily.parse_index(text)] == ["4", "144", "144/A"]
    assert [e.form for e in daily.parse_index(text, load.FORMS)] == ["4"]
