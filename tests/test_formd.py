"""Form D: an invented data set in the layout of https://www.sec.gov/files/Form_D.pdf."""

import json
import zipfile

import pytest
from conftest import ACME, JANE, write_dataset
from test_sec import fake_sec

from edgar_graph import export, formd, load, store
from edgar_graph.cli import main

COLUMNS = {
    "FORMDSUBMISSION": (
        "ACCESSIONNUMBER FILE_NUM FILING_DATE SIC_CODE SUBMISSIONTYPE OVER100PERSONSFLAG "
        "OVER100ISSUERFLAG"
    ),
    "ISSUERS": (
        "ACCESSIONNUMBER IS_PRIMARYISSUER_FLAG ISSUER_SEQ_KEY CIK ENTITYNAME STREET1 STREET2 CITY "
        "STATEORCOUNTRY STATEORCOUNTRYDESCRIPTION ZIPCODE ISSUERPHONENUMBER JURISDICTIONOFINC "
        "ISSUER_PREVIOUSNAME_1 ISSUER_PREVIOUSNAME_2 ISSUER_PREVIOUSNAME_3 EDGAR_PREVIOUSNAME_1 "
        "EDGAR_PREVIOUSNAME_2 EDGAR_PREVIOUSNAME_3 ENTITYTYPE ENTITYTYPEOTHERDESC "
        "YEAROFINC_TIMESPAN_CHOICE YEAROFINC_VALUE_ENTERED"
    ),
    "OFFERING": (
        "ACCESSIONNUMBER INDUSTRYGROUPTYPE INVESTMENTFUNDTYPE IS40ACT REVENUERANGE "
        "AGGREGATENETASSETVALUERANGE FEDERALEXEMPTIONS_ITEMS_LIST ISAMENDMENT "
        "PREVIOUSACCESSIONNUMBER SALE_DATE YETTOOCCUR MORETHANONEYEAR ISEQUITYTYPE ISDEBTTYPE "
        "ISOPTIONTOACQUIRETYPE ISSECURITYTOBEACQUIREDTYPE ISPOOLEDINVESTMENTFUNDTYPE "
        "ISTENANTINCOMMONTYPE ISMINERALPROPERTYTYPE ISOTHERTYPE DESCRIPTIONOFOTHERTYPE "
        "ISBUSINESSCOMBINATIONTRANS BUSCOMBCLARIFICATIONOFRESP MINIMUMINVESTMENTACCEPTED "
        "OVER100RECIPIENTFLAG TOTALOFFERINGAMOUNT TOTALAMOUNTSOLD TOTALREMAINING "
        "SALESAMTCLARIFICATIONOFRESP HASNONACCREDITEDINVESTORS NUMBERNONACCREDITEDINVESTORS "
        "TOTALNUMBERALREADYINVESTED SALESCOMM_DOLLARAMOUNT SALESCOMM_ISESTIMATE "
        "FINDERSFEE_DOLLARAMOUNT FINDERSFEE_ISESTIMATE FINDERFEECLARIFICATIONOFRESP "
        "GROSSPROCEEDSUSED_DOLLARAMOUNT GROSSPROCEEDSUSED_ISESTIMATE GROSSPROCEEDSUSED_CLAROFRESP "
        "AUTHORIZEDREPRESENTATIVE"
    ),
    "RECIPIENTS": "ACCESSIONNUMBER RECIPIENT_SEQ_KEY RECIPIENTNAME STREET1",
    "RELATEDPERSONS": (
        "ACCESSIONNUMBER RELATEDPERSON_SEQ_KEY FIRSTNAME MIDDLENAME LASTNAME STREET1 STREET2 CITY "
        "STATEORCOUNTRY STATEORCOUNTRYDESCRIPTION ZIPCODE RELATIONSHIP_1 RELATIONSHIP_2 "
        "RELATIONSHIP_3 RELATIONSHIPCLARIFICATION"
    ),
    "SIGNATURES": (
        "ACCESSIONNUMBER SIGNATURE_SEQ_KEY ISSUERNAME SIGNATURENAME NAMEOFSIGNER SIGNATURETITLE "
        "SIGNATUREDATE"
    ),
}
STARTUP, FUND_ONE = 7001, 7002
SECRETS = ("77 HOMEBODY COURT", "APT 9 UNSEEN", "QUIETVILLE", "98765-4321", "555-0100")
_ADDRESS = {
    "STREET1": SECRETS[0],
    "STREET2": SECRETS[1],
    "CITY": SECRETS[2],
    "ZIPCODE": SECRETS[3],
    "ISSUERPHONENUMBER": SECRETS[4],
}


def acc(n: int) -> str:
    return f"0000007001-26-{n:06}"


JANE_ROW = ("Jane", "A", "Doe", "Executive Officer", "Director", "")
GP_ROW = ("N/A", "", "Example GP, LLC", "Promoter", "", "General partner")


def notice(n, filed="05-AUG-26", form="D", issuers=((STARTUP, "Widgetry Labs, Inc."),), **fields):
    """One filing as {table: rows}. `people` is a list of (first, middle, last, r1, r2, note)."""
    people = fields.pop("people", [JANE_ROW])
    accession = {"ACCESSIONNUMBER": acc(n)}
    offering = {
        "INDUSTRYGROUPTYPE": "Other Technology",
        "FEDERALEXEMPTIONS_ITEMS_LIST": "06b",
        "ISAMENDMENT": "true" if form == "D/A" else "false",
        "SALE_DATE": "2026-08-01",
        "ISEQUITYTYPE": "true",
        "MINIMUMINVESTMENTACCEPTED": "25000",
        "TOTALOFFERINGAMOUNT": "5000000",
        "TOTALAMOUNTSOLD": "1000000",
        "TOTALNUMBERALREADYINVESTED": "4",
        **fields,
    }
    return {
        "FORMDSUBMISSION": [{**accession, "FILING_DATE": filed, "SUBMISSIONTYPE": form}],
        "ISSUERS": [
            {
                **accession,
                "IS_PRIMARYISSUER_FLAG": "No" if i else "Yes",
                "ISSUER_SEQ_KEY": str(i + 1),
                "CIK": f"{cik:010}",
                "ENTITYNAME": name,
                **_ADDRESS,
            }
            for i, (cik, name) in enumerate(issuers)
        ],
        "OFFERING": [{**accession, **offering}],
        "RELATEDPERSONS": [
            {
                **accession,
                "RELATEDPERSON_SEQ_KEY": str(i),
                "FIRSTNAME": first,
                "MIDDLENAME": middle,
                "LASTNAME": last,
                "RELATIONSHIP_1": r1,
                "RELATIONSHIP_2": r2,
                "RELATIONSHIPCLARIFICATION": note,
                **_ADDRESS,
            }
            for i, (first, middle, last, r1, r2, note) in enumerate(people, start=1)
        ],
        "RECIPIENTS": [{**accession, "RECIPIENTNAME": "A Broker", "STREET1": SECRETS[0]}],
    }


def write(path, *notices, folder="", suffix=".tsv", columns=COLUMNS):
    with zipfile.ZipFile(path, "w") as archive:
        for table, header in columns.items():
            names = header.split()
            rows = [row for filing in notices for row in filing.get(table, [])]
            lines = ["\t".join(names)]
            lines += ["\t".join(row.get(name, "") for name in names) for row in rows]
            archive.writestr(f"{folder}{table}{suffix}", "\n".join(lines) + "\n")
    return path


@pytest.fixture
def conn(tmp_path):
    conn = store.connect(tmp_path / "formd.db")
    yield conn
    conn.close()


@pytest.fixture
def load_notices(conn, tmp_path):
    def run(*notices, quarter="2026q3", **options):
        return formd.load_quarter(conn, write(tmp_path / f"{quarter}_d.zip", *notices, **options))

    return run


def test_a_notice_becomes_an_offering_on_its_issuer(conn, load_notices):
    result = load_notices(notice(1, people=[JANE_ROW, GP_ROW]))
    assert (result.quarter, result.notices, result.issuers, result.people, result.skipped) == (
        "2026q3",
        1,
        1,
        2,
        0,
    )
    [offering], total = formd.offerings(conn, STARTUP)
    assert total == 1
    assert offering.latest.filed == "2026-08-05"
    assert offering.latest.url == (
        "https://www.sec.gov/Archives/edgar/data/7001/000000700126000001/"
        "0000007001-26-000001-index.htm"
    )
    assert (offering.amount, offering.sold, offering.minimum, offering.investors) == (
        5_000_000,
        1_000_000,
        25_000,
        4,
    )
    assert offering.first_sale == "2026-08-01"
    assert offering.securities == ("equity",) and offering.exemptions == ("Rule 506(b)",)
    jane, partner = offering.people
    assert jane == formd.RelatedPerson("Jane A Doe", ("Executive Officer", "Director"), None)
    assert partner == formd.RelatedPerson("Example GP, LLC", ("Promoter",), "General partner")


def test_related_persons_never_become_people_or_insider_links(db, tmp_path):
    before = store.stats(db)
    # Same name as an insider already in the graph: still not a match.
    path = write(tmp_path / "2026q3_d.zip", notice(1, issuers=((ACME, "ACME CORP"),)))
    formd.load_quarter(db, path)
    after = store.stats(db)
    assert (after["people"], after["links"]) == (before["people"], before["links"])
    assert formd.offerings(db, ACME)[1] == 1
    assert formd.offerings(db, JANE) == ([], 0)
    acme = store.get_entity(db, ACME)
    assert acme and (acme.kind, acme.ticker) == ("company", "ACME")


def test_amendments_replace_the_notices_they_name(conn, load_notices):
    load_notices(
        notice(1),
        notice(2, "10-AUG-26", "D/A", PREVIOUSACCESSIONNUMBER=acc(1), TOTALAMOUNTSOLD="2000000"),
        # Names the original again, not the first amendment.
        notice(3, "20-AUG-26", "D/A", PREVIOUSACCESSIONNUMBER=acc(1), TOTALAMOUNTSOLD="3000000"),
        notice(4, "21-AUG-26", TOTALOFFERINGAMOUNT="900000"),  # a separate raise
    )
    rows, total = formd.offerings(conn, STARTUP)
    assert total == 2
    assert [o.latest.accession for o in rows] == [acc(4), acc(3)]
    assert rows[1].sold == 3_000_000
    assert [n.accession for n in rows[1].earlier] == [acc(2), acc(1)]


def test_amendments_group_across_quarters_in_any_load_order(conn, load_notices):
    load_notices(
        notice(2, "10-OCT-26", "D/A", PREVIOUSACCESSIONNUMBER=acc(1), TOTALAMOUNTSOLD="2"),
        notice(3, "20-OCT-26", "D/A", PREVIOUSACCESSIONNUMBER=acc(1), TOTALAMOUNTSOLD="3"),
        quarter="2026q4",
    )
    # The original isn't loaded, but both amendments name it.
    assert formd.offerings(conn, STARTUP)[1] == 1
    load_notices(notice(1), quarter="2026q3")
    [offering], total = formd.offerings(conn, STARTUP)
    assert total == 1
    assert offering.latest.accession == acc(3) and len(offering.earlier) == 2


def test_an_amendment_naming_another_issuers_notice_is_not_grouped_with_it(conn, load_notices):
    load_notices(
        notice(1),
        notice(
            2,
            "10-AUG-26",
            "D/A",
            issuers=((FUND_ONE, "Example Fund I, LP"),),
            PREVIOUSACCESSIONNUMBER=acc(1),
        ),
        notice(3, "11-AUG-26", "D/A", TOTALAMOUNTSOLD="7"),  # names no notice: not guessed
    )
    assert formd.offerings(conn, STARTUP)[1] == 2
    [fund], _ = formd.offerings(conn, FUND_ONE)
    assert fund.earlier == ()


def test_a_notice_filed_twice_is_one_offering(conn, load_notices):
    load_notices(notice(1), notice(2, "06-AUG-26"), notice(3, "07-AUG-26", people=[GP_ROW]))
    rows, total = formd.offerings(conn, STARTUP)
    assert total == 2  # the third names someone else, so it isn't the same notice
    assert [n.accession for n in rows[1].earlier] == [acc(1)]


def test_repeated_and_reloaded_filings_are_stored_once(conn, load_notices):
    load_notices(notice(1), notice(1))
    load_notices(notice(1), notice(2, TOTALAMOUNTSOLD="5"), quarter="2026q4")
    load_notices(notice(1), notice(2, TOTALAMOUNTSOLD="5"), quarter="2026q4")
    assert conn.execute("SELECT COUNT(*) FROM formd_filing").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM formd_person").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM formd_issuer").fetchone()[0] == 2


def test_reloads_of_either_source_keep_the_others_entities(db, dataset, tmp_path):
    path = tmp_path / "2026q3_d.zip"
    formd.load_quarter(db, write(path, notice(1)))
    load.load_quarter(db, dataset)
    assert store.get_entity(db, STARTUP)
    formd.load_quarter(db, write(path, notice(5, issuers=((FUND_ONE, "Example Fund I, LP"),))))
    assert store.get_entity(db, STARTUP) is None
    assert store.get_entity(db, JANE) and store.get_entity(db, FUND_ONE)


def test_details_of_an_issuer_go_when_the_issuer_does(db, tmp_path):
    path = tmp_path / "2026q3_d.zip"
    formd.load_quarter(db, write(path, notice(1)))
    for cik in (STARTUP, ACME):
        db.execute("INSERT INTO company_detail VALUES (?, '7372', 'Software')", (cik,))
        db.execute("INSERT INTO company_listing VALUES (?, 'WDGT', NULL)", (cik,))
        db.execute("INSERT INTO former_name VALUES (?, 'Old Name', NULL, NULL)", (cik,))
    formd.load_quarter(db, write(path, notice(5, issuers=((FUND_ONE, "Example Fund I, LP"),))))
    for table in ("company_detail", "company_listing", "former_name"):
        assert [row[0] for row in db.execute(f"SELECT cik FROM {table}")] == [ACME]


def test_pooled_funds_are_organizations_and_co_issuers_share_the_offering(conn, load_notices):
    load_notices(
        notice(
            1,
            issuers=((FUND_ONE, "Example Fund I, LP"), (STARTUP, "Example Feeder, LP")),
            INDUSTRYGROUPTYPE="Pooled Investment Fund",
            INVESTMENTFUNDTYPE="Venture Capital Fund",
            ISPOOLEDINVESTMENTFUNDTYPE="true",
            FEDERALEXEMPTIONS_ITEMS_LIST="06c,3C,3C.7,9Z",
            TOTALOFFERINGAMOUNT="Indefinite",
            SALE_DATE="",
            YETTOOCCUR="true",
        )
    )
    fund = store.get_entity(conn, FUND_ONE)
    assert fund and fund.kind == "organization"
    [offering], _ = formd.offerings(conn, STARTUP)
    assert offering.co_issuers == (fund,)
    assert offering.indefinite and offering.amount is None and offering.yet_to_occur
    assert offering.exemptions == ("Rule 506(c)", "Section 3(c)", "Section 3(c)(7)", "9Z")
    assert "/data/7002/" in offering.latest.url  # filed under the primary issuer


@pytest.mark.parametrize(
    "text", ["05-AUG-26", "05-AUG-2026", "2026-08-05", "2026-08-05 16:31:07", "05-Aug-2026 16:31"]
)
def test_filing_dates_in_every_likely_style(text):
    assert formd._date(text) == "2026-08-05"


def test_october_is_not_mistaken_for_a_time():
    assert formd._date("10-OCT-26") == "2026-10-10"


def test_files_may_sit_in_a_folder_and_end_in_txt(conn, load_notices):
    assert load_notices(notice(1), folder="2026Q3_d/", suffix=".txt").notices == 1


def test_incomplete_and_other_submissions_are_left_out(conn, load_notices):
    no_issuer = notice(3)
    no_issuer["ISSUERS"] = []
    result = load_notices(notice(1), notice(2, filed="soon"), no_issuer, notice(4, form="REGDEX"))
    assert (result.notices, result.skipped) == (1, 2)


def test_wrong_files_are_rejected(conn, dataset, tmp_path):
    with pytest.raises(load.DatasetError, match="no FORMDSUBMISSION table"):
        formd.load_quarter(conn, dataset)
    fewer = {**COLUMNS, "ISSUERS": "ACCESSIONNUMBER ENTITYNAME"}
    with pytest.raises(load.DatasetError, match="ISSUERS in x.zip lacks CIK"):
        formd.load_quarter(conn, write(tmp_path / "x.zip", notice(1), columns=fewer))
    with pytest.raises(load.DatasetError, match="No usable Form D notices"):
        formd.load_quarter(conn, write(tmp_path / "y.zip"))


def test_addresses_and_phone_numbers_never_reach_the_database_or_site(db, tmp_path):
    formd.load_quarter(db, write(tmp_path / "2026q3_d.zip", notice(1)))
    stored = "\n".join(db.iterdump())
    out = tmp_path / "public"
    export.export_site(db, out)
    published = "".join(p.read_text(encoding="utf-8") for p in out.rglob("*.json"))
    assert "Widgetry Labs" in stored and "Widgetry Labs" in published
    for secret in SECRETS:
        assert secret not in stored and secret not in published


def test_entity_pages_link_each_offering_to_its_filing(db, tmp_path):
    formd.load_quarter(
        db,
        write(
            tmp_path / "2026q3_d.zip",
            notice(1),
            notice(2, "10-AUG-26", "D/A", PREVIOUSACCESSIONNUMBER=acc(1), TOTALAMOUNTSOLD="9"),
        ),
    )
    out = tmp_path / "public"
    export.export_site(db, out)

    def page(cik):
        return json.loads((out / "data" / "e" / f"{cik}.json").read_text(encoding="utf-8"))

    startup = page(STARTUP)
    [offering] = startup["offerings"]
    assert startup["offerings_total"] == 1
    assert offering["form"] == "D/A" and offering["url"].endswith(f"{acc(2)}-index.htm")
    assert [n["acc"] for n in offering["earlier"]] == [acc(1)]
    assert offering["people"] == [["Jane A Doe", ["Executive Officer", "Director"], None]]
    assert "offerings" not in page(ACME)
    meta = json.loads((out / "data" / "meta.json").read_text(encoding="utf-8"))
    assert (meta["formd"]["notices"], meta["formd"]["offerings"]) == (2, 1)


def test_command_line(capsys, tmp_path):
    db = str(tmp_path / "graph.db")
    path = write(tmp_path / "2026q3_d.zip", notice(1))
    assert main(["--db", db, "ingest-formd", "--file", str(path)]) == 0
    assert "Loaded Form D 2026q3: 1 notices, 1 issuers" in capsys.readouterr().out
    assert main(["--db", db, "stats"]) == 0
    out = capsys.readouterr().out
    assert "1 notices of 1 offerings (2026q3)" in out and "No insider filings loaded yet" in out
    insiders = write_dataset(tmp_path / "2026q3_form345.zip")
    assert main(["--db", db, "ingest", "--file", str(insiders)]) == 0
    assert main(["--db", db, "show", str(STARTUP)]) == 0
    out = capsys.readouterr().out
    assert "Private offerings, Form D (1 most recent of 1)" in out
    assert "Jane A Doe: Executive Officer, Director" in out and acc(1) in out
    assert main(["--db", db, "ingest-formd", "2007q4"]) == 1
    assert "start at 2008q1" in capsys.readouterr().err


def test_download_follows_the_pages_link_then_known_folders(tmp_path):
    link = "https://www.sec.gov/files/x/2009q1_d_0.zip"
    html = b'<a href="/files/x/2009q1_d_0.zip">2009 Q1</a>'
    known = formd.KNOWN_FOLDERS[1] + "2026q3_d.zip"
    client, _ = fake_sec({formd.DATASET_PAGE: html, link: b"PK one", known: b"PK two"})
    assert formd.download_quarter(client, "2009q1", tmp_path).read_bytes() == b"PK one"
    assert formd.download_quarter(client, "2026q3", tmp_path).read_bytes() == b"PK two"
