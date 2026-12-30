"""Auditors from an invented Financial Statement and Notes zip in the SEC's documented layout."""

import zipfile
from pathlib import Path

import pytest
from conftest import ACME, GLOBEX, JANE, entity_page
from test_as_of import pages  # noqa: F401
from test_companies import Response

from edgar_graph import auditors, export, sec, store
from edgar_graph.cli import main
from edgar_graph.load import DatasetError

# The columns the SEC's reference lists for each table.
SUB = (
    "adsh cik name sic countryba stprba cityba zipba bas1 bas2 baph countryma stprma cityma zipma "
    "mas1 mas2 countryinc stprinc ein former changed afs wksi fye form period fy fp filed accepted "
    "prevrpt detail instance nciks aciks pubfloatusd floatdate floataxis floatmems"
)
TXT = (
    "adsh tag version ddate qtrs iprx lang dcml durp datp dimh dimn coreg escaped srclen txtlen "
    "footnote footlen context value"
)
UNKNOWN = 777  # files reports, but isn't in the graph


def acc(number: int, year: int = 26) -> str:
    return f"0000009000-{year:02}-{number:06}"


def report(number: int, cik: int, form: str = "10-K", filed: str = "20260220", **fields) -> dict:
    row = {"adsh": acc(number), "cik": cik, "form": form, "filed": filed, "period": "20251231"}
    return {**row, "cityba": "HIDDENVILLE", **fields}


def text(number: int, tag: str, value: object, **fields) -> dict:
    row = {"adsh": acc(number), "tag": tag, "version": "dei/2025", "value": value}
    return {"dimh": "0x00000000", "dimn": 0, "context": "c-1", **row, **fields}


def audit(number: int, firm_id: object, name: str = 'Ernest "Ernie" & Co', **fields) -> list[dict]:
    return [
        text(number, "AuditorName", name, **fields),
        text(number, "AuditorLocation", "Springfield", **fields),
        text(number, "AuditorFirmId", firm_id, **fields),
    ]


def table(listed: str, rows: list[dict]) -> str:
    columns = listed.split()
    lines = [columns, *([str(row.get(name, "")) for name in columns] for row in rows)]
    return "".join("\t".join(line) + "\n" for line in lines)


REPORTS = [
    report(1, ACME),
    report(2, ACME, "10-K/A", "20260810"),
    report(3, GLOBEX),
    report(4, UNKNOWN),
    report(5, ACME, "10-Q", "20260505"),
]
FACTS = [
    *audit(1, 42),
    text(1, "AccountingPoliciesTextBlock", "Notes", version="us-gaap/2025"),
    *audit(2, 185, "Another LLP"),
    *audit(4, 34),
    *audit(5, 99),
]


def notes_file(path: Path, reports=REPORTS, facts=FACTS, suffix: str = "tsv") -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(f"sub.{suffix}", table(SUB, reports))
        archive.writestr(f"txt.{suffix}", table(TXT, facts))
    return path


@pytest.fixture
def notes(tmp_path):
    return notes_file(tmp_path / "2026q1_notes.zip")


def edges(conn, cik=ACME):
    return [(a.accession, a.firm_id, a.name) for a in auditors.of_company(conn, cik)]


def test_load_keeps_firm_id_name_and_source_of_annual_reports(db, notes):
    result = auditors.load_auditors(db, notes)
    assert result == auditors.LoadResult("2026q1", reports=2, companies=1, firms=2, without=1)
    latest, first = auditors.of_company(db, ACME)
    assert first == auditors.Audit(
        firm_id=42,
        name='Ernest "Ernie" & Co',
        period="2025-12-31",
        form="10-K",
        filed="2026-02-20",
        accession=acc(1),
        url=f"https://www.sec.gov/Archives/edgar/data/{ACME}/000000900026000001/{acc(1)}-index.htm",
    )
    assert (latest.firm_id, latest.form, latest.filed) == (185, "10-K/A", "2026-08-10")
    # Reports of companies outside the graph add neither edges nor entities.
    assert {row[0] for row in db.execute("SELECT cik FROM auditor")} == {ACME}
    assert store.get_entity(db, UNKNOWN) is None


@pytest.mark.parametrize("firm_id", ["", "0", "042", "123456", "KPMG", "-5", "4.2", "٤٢"])
def test_a_name_without_a_usable_id_is_not_an_auditor(db, tmp_path, firm_id):
    path = notes_file(tmp_path / "n.zip", facts=[*audit(1, firm_id), *audit(3, 7)])
    auditors.load_auditors(db, path)
    assert edges(db) == [] and edges(db, GLOBEX) == [(acc(3), 7, 'Ernest "Ernie" & Co')]


def test_only_facts_about_the_whole_filer_count(db, tmp_path):
    facts = [
        *audit(1, 42),
        *audit(1, 11, coreg="SubsidiaryCo", context="c-2"),
        *audit(1, 12, dimh="0x9f00ab00", dimn=1, context="c-3"),
        *audit(1, 13, version=acc(1), context="c-4"),  # a tag of the filer's own
    ]
    auditors.load_auditors(db, notes_file(tmp_path / "n.zip", facts=facts))
    assert [firm_id for _, firm_id, _ in edges(db)] == [42]


def test_names_are_paired_only_when_it_is_clear_whose_they_are(db, tmp_path):
    facts = [
        # Two auditors with a context each, then two that share one.
        *audit(1, 42, "First LLP"),
        *audit(1, 185, "Second LLP", context="c-2"),
        *audit(3, 42, "First LLP"),
        *audit(3, 185, "Second LLP", iprx=1),
    ]
    auditors.load_auditors(db, notes_file(tmp_path / "n.zip", facts=facts))
    assert edges(db) == [(acc(1), 42, "First LLP"), (acc(1), 185, "Second LLP")]
    assert edges(db, GLOBEX) == [(acc(3), 42, None), (acc(3), 185, None)]


def test_one_firm_under_two_names_is_one_firm(db, tmp_path):
    facts = [*audit(1, 42, "Name LLP"), *audit(3, 42, "NAME, L.L.P.")]
    result = auditors.load_auditors(db, notes_file(tmp_path / "n.zip", facts=facts))
    assert (result.companies, result.firms) == (2, 1)


def test_reloading_and_joined_months_do_not_repeat_a_report(db, tmp_path):
    month = notes_file(tmp_path / "2026_02_notes.zip")
    auditors.load_auditors(db, month)
    before = list(db.iterdump())
    auditors.load_auditors(db, month)
    assert list(db.iterdump()) == before

    corrected = [*audit(1, 43), *audit(2, 185)]
    auditors.load_auditors(db, notes_file(tmp_path / "2026q1_notes.zip", facts=corrected))
    assert [firm_id for _, firm_id, _ in edges(db)] == [185, 43]
    assert auditors.stats(db)["data_sets"] == ["2026q1"]


def test_unusable_files_change_nothing(db, notes, tmp_path):
    auditors.load_auditors(db, notes)
    before = list(db.iterdump())

    def refuse(path, message):
        with pytest.raises(DatasetError, match=message):
            auditors.load_auditors(db, path)
        assert list(db.iterdump()) == before

    bad = tmp_path / "bad.zip"
    bad.write_bytes(b"PK nonsense")
    refuse(bad, "not a zip file")
    refuse(notes_file(bad, facts=[]), "no annual report with an auditor's PCAOB firm ID")
    with zipfile.ZipFile(bad, "w") as archive:
        archive.writestr("sub.tsv", table(SUB, REPORTS))
        archive.writestr("num.tsv", "adsh\ttag\n")
    refuse(bad, "no txt table")
    with zipfile.ZipFile(bad, "w") as archive:
        archive.writestr("sub.tsv", table(SUB, REPORTS))
        archive.writestr("txt.tsv", "adsh\ttag\n")
    refuse(bad, "lacks context, coreg, dimh, value, version")


def test_tables_may_be_named_txt_as_the_reference_says(db, tmp_path):
    path = notes_file(tmp_path / "n.zip", suffix="txt")
    assert auditors.load_auditors(db, path).reports == 2


def test_periods():
    assert [auditors.parse_period(t) for t in ("2025Q3", "2026_11", "2026-02")] == [
        "2025q3",
        "2026_11",
        "2026_02",
    ]
    for bad, message in (
        ("2025q5", "not a quarter"),
        ("2026_13", "not a quarter"),
        ("2021q4", "too early"),
    ):
        with pytest.raises(ValueError, match=message):
            auditors.parse_period(bad)


def test_download_uses_the_page_link_and_one_file_name(tmp_path):
    asked = []

    def opener(request, timeout):
        asked.append(request.full_url)
        if request.full_url == auditors.DATASET.page:
            return Response(b'<a href="/files/x/2025q3_notes_1.zip">2025 Q3</a>')
        return Response(b"PK new")

    client = sec.SecClient("Jane Doe jane@example.com", min_interval=0, opener=opener)
    path = auditors.download(client, "2025q3", tmp_path)
    assert path == tmp_path / "2025q3_notes.zip" and path.read_bytes() == b"PK new"
    assert asked == [auditors.DATASET.page, "https://www.sec.gov/files/x/2025q3_notes_1.zip"]
    assert list(tmp_path.iterdir()) == [path]


def test_export_puts_auditors_on_the_company_page_only(db, notes, tmp_path):
    links = store.stats(db)["links"]
    auditors.load_auditors(db, notes)
    out = tmp_path / "public"
    export.export_site(db, out)
    rows = entity_page(out, ACME)["auditors"]
    assert [(row["firm"], row["filed"], row["acc"]) for row in rows] == [
        (185, "2026-08-10", acc(2)),
        (42, "2026-02-20", acc(1)),
    ]
    assert "auditors" not in entity_page(out, JANE) and "auditors" not in entity_page(out, GLOBEX)
    assert store.stats(db)["links"] == links
    assert not any(b"HIDDENVILLE" in path.read_bytes() for path in out.rglob("*.json"))


@pytest.fixture
def graph(db, notes):
    """What test_as_of's `pages` exports."""
    auditors.load_auditors(db, notes)
    return db


def test_page_shows_only_auditors_filed_by_the_date(pages):  # noqa: F811
    now, then, before, person = pages(
        f"#/e/{ACME}",
        f"#/e/{ACME}?asof=2026-08-09",
        f"#/e/{ACME}?asof=2026-01-31",
        f"#/e/{JANE}",
    )
    assert "Another LLP" in now["text"] and any(acc(2) in link for link in now["links"])
    assert 'Ernest "Ernie" & Co' in then["text"] and "Another LLP" not in then["text"]
    assert not any(acc(2) in link for link in then["links"])
    assert "None of the annual reports loaded for this company" in before["text"]
    assert not any("0000009000" in link for link in before["links"])
    assert "Audited by" not in person["text"]


def test_command_line(capsys, db_path, notes):
    def run(*argv, code=0):
        assert main(["--db", str(db_path), *map(str, argv)]) == code
        captured = capsys.readouterr()
        return captured.err if code else captured.out

    assert "Audit" not in run("show", "ACME") and "Audit" not in run("stats")
    out = run("auditors", "--file", notes)
    assert "Loaded auditors 2026q1: 2 annual reports of 1 companies, audited by 2 firms" in out
    assert "No auditor ID:  1 annual reports" in out
    assert "2 annual reports of 1 companies (2026q1)" in run("stats")
    out = run("show", "ACME")
    assert "Audited by" in out and "185  Another LLP" in out and acc(1) in out
    out = run("show", "ACME", "--as-of", "2026-08-09")
    assert acc(1) in out and acc(2) not in out

    assert "Loaded auditors 2026q1" in run("auditors", "2026q1", "--data-dir", notes.parent)
    assert "Name a period" in run("auditors", code=1)
    assert "too early" in run("auditors", "2020q1", code=1)
    assert "No such file" in run("auditors", "--file", "nope.zip", code=1)
