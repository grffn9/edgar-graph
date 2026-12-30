"""Company details from an invented submissions.zip in the SEC's documented layout."""

import io
import json
import sqlite3
import struct
import urllib.error
import zipfile
from pathlib import Path

import pytest
from conftest import ACME, GLOBEX, JANE, SECRET_ADDRESS, entity_page

from edgar_graph import companies, export, sec, store
from edgar_graph.cli import main
from edgar_graph.load import DatasetError
from edgar_graph.submissions import read_submissions

SECRET_PHONE = "555-0100-77"
FILINGS = {"accessionNumber": ["0000001000-26-000009"], "form": ["8-K"], "items": ["5.02,9.01"]}


def submission(cik: int, name: str, **fields) -> dict:
    address = {"street1": SECRET_ADDRESS[0], "city": SECRET_ADDRESS[1], "zipCode": "90210"}
    return {
        "cik": f"{cik:010}",
        "entityType": "operating",
        "sic": "",
        "sicDescription": "",
        "name": name,
        "tickers": [],
        "exchanges": [],
        "addresses": {"mailing": address, "business": address},
        "phone": SECRET_PHONE,
        "formerNames": [],
        "filings": {"recent": FILINGS, "files": []},
        **fields,
    }


def former(name: str, first: str | None, last: str | None) -> dict:
    return {"name": name, "from": first, "to": last}


MEMBERS: dict[str, dict | str] = {
    f"CIK{ACME:010}.json": submission(
        ACME,
        "ACME CORP",
        sic="3711",
        sicDescription="Motor Vehicles & Passenger Car Bodies",
        tickers=["ACME", "ACMEW"],
        exchanges=["NYSE", None],
        formerNames=[
            former("ACME CORP.", "2010-02-01T00:00:00.000Z", "2020-02-01T00:00:00.000Z"),
            former("ROADRUNNER WIDGETS", "2001-05-04T00:00:00.000Z", "2010-01-31T04:00:00.000Z"),
            former("COYOTE HOLDINGS", None, "2001-05-03T00:00:00.000Z"),
        ],
    ),
    f"CIK{ACME:010}-submissions-001.json": FILINGS,
    f"CIK{GLOBEX:010}.json": submission(GLOBEX, "Globex Inc.", tickers=None, exchanges=None),
    f"CIK{JANE:010}.json": submission(
        JANE, "DOE JANE A", formerNames=[former("MAIDEN JANE", "2001-01-01", "2002-01-01")]
    ),
    f"CIK{777:010}.json": submission(777, "Not In The Graph Co"),
    "placeholder.txt": "not a CIK file",
}


def write_submissions(path: Path, members: dict[str, dict | str] = MEMBERS) -> Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in members.items():
            archive.writestr(name, data if isinstance(data, str) else json.dumps(data))
    return path


@pytest.fixture
def bulk(tmp_path: Path) -> Path:
    return write_submissions(tmp_path / "submissions.zip")


@pytest.fixture
def loaded(db: sqlite3.Connection, bulk: Path) -> sqlite3.Connection:
    companies.load_companies(db, bulk)
    return db


def acme(conn: sqlite3.Connection) -> store.Entity:
    entity = store.get_entity(conn, ACME)
    assert entity
    return entity


# ---------- the zip reader ----------


def test_reader_yields_only_the_files_asked_for(bulk):
    main_only = list(read_submissions(bulk, {ACME, 777}))
    assert [(s.cik, s.part) for s in main_only] == [(ACME, 0), (777, 0)]
    with_older = list(read_submissions(bulk, {ACME}, older_filings=True))
    assert [(s.cik, s.part) for s in with_older] == [(ACME, 0), (ACME, 1)]
    assert with_older[1].data == FILINGS  # overflow files hold bare filing arrays


@pytest.mark.parametrize("method", [zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED])
def test_reader_handles_zip64_and_data_descriptors(tmp_path, method):
    class Unseekable(io.BytesIO):  # makes zipfile write sizes after the data, as streamers do
        def seekable(self):
            return False

        def seek(self, *args):
            raise io.UnsupportedOperation

        def tell(self):
            raise io.UnsupportedOperation

    buffer = Unseekable()
    with zipfile.ZipFile(buffer, "w", method) as archive:
        for cik in range(1, 66_001):  # more than a plain zip's 65,535-file limit
            archive.writestr(f"CIK{cik:010}.json", f'{{"cik": "{cik}"}}')
        archive.comment = b"a comment"
    path = tmp_path / "big.zip"
    path.write_bytes(buffer.getvalue())
    found = list(read_submissions(path, {1, 65_999}))
    assert [s.data for s in found] == [{"cik": "1"}, {"cik": "65999"}]


def test_reader_takes_a_zip64_offset_from_the_extra_field(bulk):
    """Members past the 4 GB mark keep their real offset in an extra field."""
    raw = bulk.read_bytes()
    entry = raw.index(b"PK\x01\x02")
    (offset,) = struct.unpack_from("<L", raw, entry + 42)
    name_len = struct.unpack_from("<H", raw, entry + 28)[0]
    header = bytearray(raw[entry : entry + 46])
    struct.pack_into("<H", header, 30, 12)
    struct.pack_into("<L", header, 42, 0xFFFFFFFF)
    extra = struct.pack("<2HQ", 1, 8, offset)
    end = entry + 46 + name_len
    bulk.write_bytes(raw[:entry] + header + raw[entry + 46 : end] + extra + raw[end:])
    assert [s.cik for s in read_submissions(bulk, {ACME})] == [ACME]


def test_reader_rejects_damaged_and_unrelated_files(tmp_path, bulk):
    raw = bulk.read_bytes()
    cut = tmp_path / "cut.zip"
    cut.write_bytes(raw[: len(raw) // 2])
    with pytest.raises(DatasetError, match="not a zip file"):
        list(read_submissions(cut, {ACME}))

    flipped = bytearray(raw)
    flipped[200] ^= 0xFF  # inside the first member's packed data
    cut.write_bytes(flipped)
    with pytest.raises(DatasetError, match="can't be unpacked"):
        list(read_submissions(cut, {ACME}))

    other = write_submissions(tmp_path / "other.zip", {"README.txt": "hello"})
    with pytest.raises(DatasetError, match="no CIK files"):
        list(read_submissions(other, {ACME}))


# ---------- loading ----------


def test_load_keeps_names_dates_tickers_and_industry(db, bulk):
    result = companies.load_companies(db, bulk)
    assert result == companies.LoadResult(companies=2, former_names=3, missing=0, unreadable=0)
    assert companies.profile(db, acme(db)) == companies.Profile(
        sic="3711",
        industry="Motor Vehicles & Passenger Car Bodies",
        listings=(("ACME", "NYSE"), ("ACMEW", None)),
        former=(  # "ACME CORP." is the current name with other punctuation, so it isn't listed
            companies.FormerName("ROADRUNNER WIDGETS", "2001-05-04", "2010-01-31"),
            companies.FormerName("COYOTE HOLDINGS", None, "2001-05-03"),
        ),
    )
    globex = store.get_entity(db, GLOBEX)
    assert companies.profile(db, globex) == companies.Profile(None, None, (), ())


def test_people_and_strangers_are_left_alone(loaded):
    dump = "\n".join(loaded.iterdump())
    assert "MAIDEN" not in dump and "Not In The Graph" not in dump
    assert companies.profile(loaded, store.get_entity(loaded, JANE)) is None


def test_addresses_and_phones_are_never_stored_or_exported(loaded, tmp_path):
    export.export_site(loaded, tmp_path / "public")
    text = "\n".join(loaded.iterdump()) + "".join(
        p.read_text(encoding="utf-8") for p in (tmp_path / "public").rglob("*.json")
    )
    for secret in (*SECRET_ADDRESS, SECRET_PHONE):
        assert secret not in text


def test_reloading_replaces_and_a_bad_file_changes_nothing(loaded, tmp_path):
    before = list(loaded.iterdump())
    damaged = write_submissions(
        tmp_path / "damaged.zip", {f"CIK{777:010}.json": submission(777, "Someone Else")}
    )
    with pytest.raises(DatasetError, match="none of the companies"):
        companies.load_companies(loaded, damaged)
    assert list(loaded.iterdump()) == before

    newer = {f"CIK{ACME:010}.json": submission(ACME, "ACME CORP", sic="7372")}
    result = companies.load_companies(loaded, write_submissions(tmp_path / "new.zip", newer))
    assert (result.companies, result.missing) == (1, 1)
    assert companies.profile(loaded, acme(loaded)) == companies.Profile("7372", None, (), ())


def test_unusable_entries_are_counted_not_guessed_at(db, tmp_path):
    members: dict[str, dict | str] = {
        f"CIK{ACME:010}.json": submission(GLOBEX, "Filed under the wrong number"),
        f"CIK{GLOBEX:010}.json": submission(
            GLOBEX, "Globex Inc.", formerNames=[None, {"name": ""}, "?"], sic=None, tickers="GLBX"
        ),
    }
    path = write_submissions(tmp_path / "odd.zip", members)
    result = companies.load_companies(db, path)
    assert (result.companies, result.former_names, result.unreadable) == (1, 0, 1)
    assert companies.profile(db, acme(db)) is None


# ---------- finding and showing ----------


def test_former_names_are_searchable(loaded):
    assert companies.search_former(loaded, "widgets road") == [(acme(loaded), "ROADRUNNER WIDGETS")]
    assert companies.search_former(loaded, "acme") == []  # that's its current name
    assert companies.search_former(loaded, "roadrunner holdings") == []  # two different names
    assert companies.search_former(loaded, " ") == []


def test_a_former_name_two_companies_share_is_not_resolved(loaded):
    assert companies.resolve_former(loaded, "coyote holdings") == acme(loaded)
    loaded.execute("INSERT INTO former_name VALUES (?, 'Coyote Holdings', NULL, NULL)", (GLOBEX,))
    assert companies.resolve_former(loaded, "coyote holdings") is None
    assert len(companies.search_former(loaded, "coyote")) == 2


def test_export_carries_details_and_a_former_name_index(loaded, tmp_path):
    out = tmp_path / "public"
    export.export_site(loaded, out)

    def read(name: str):
        return json.loads((out / "data" / name).read_text(encoding="utf-8"))

    assert read("former.json") == [[ACME, "ROADRUNNER WIDGETS", "COYOTE HOLDINGS"]]
    profile = entity_page(out, ACME)["profile"]
    assert profile["industry"] == "Motor Vehicles & Passenger Car Bodies"
    assert profile["former"][0] == ["ROADRUNNER WIDGETS", "2001-05-04", "2010-01-31"]
    assert entity_page(out, JANE)["profile"] is None


def test_export_works_before_any_details_are_loaded(db, tmp_path):
    export.export_site(db, tmp_path / "public")
    assert (tmp_path / "public" / "data" / "former.json").read_text() == "[]"


def test_command_line(capsys, db_path, bulk):
    def run(*argv):
        assert main(["--db", str(db_path), *map(str, argv)]) == 0
        return capsys.readouterr().out

    assert "details of 2 companies, with 3 former names" in run("companies", "--file", bulk)
    out = run("search", "roadrunner")
    assert "ACME CORP (ACME)" in out and "formerly ROADRUNNER WIDGETS" in out
    assert "formerly" not in run("search", "acme")
    out = run("show", "Roadrunner Widgets")
    assert "Industry: Motor Vehicles & Passenger Car Bodies (SIC 3711)" in out
    assert "Listed as: ACME (NYSE), ACMEW" in out
    assert "2001-05-04 to 2010-01-31" in out and "? to 2001-05-03" in out


def test_command_line_reports_problems_before_downloading(capsys, tmp_path, db_path, monkeypatch):
    monkeypatch.delenv(sec.USER_AGENT_ENV, raising=False)
    for argv, message in (
        (["--file", "nope.zip"], "No such file"),
        (["--file", "nope.zip", "--refresh"], "not both"),
        ([], sec.USER_AGENT_ENV),
    ):
        assert main(["--db", str(db_path), "companies", *argv]) == 1
        assert message in capsys.readouterr().err
    assert not (tmp_path / "data").exists()


# ---------- downloading ----------


class Response(io.BytesIO):
    def __init__(self, body: bytes, length: int | None = None) -> None:
        super().__init__(body)
        self.headers = {"Content-Length": str(len(body) if length is None else length)}


def client(answer: Response | int, url: str = sec.SUBMISSIONS_URL) -> sec.SecClient:
    def opener(request, timeout):
        assert request.full_url == url
        if isinstance(answer, int):
            raise urllib.error.HTTPError(request.full_url, answer, "error", {}, None)  # type: ignore[arg-type]
        return answer

    return sec.SecClient("Jane Doe jane@example.com", min_interval=0, opener=opener)


def test_download_replaces_the_old_file_only_when_complete(tmp_path):
    path = tmp_path / "submissions.zip"
    path.write_bytes(b"old")
    for bad, message in (
        (Response(b"PK half", length=99), "cut short"),
        (Response(b"<html>blocked</html>"), "other than a zip"),
        (403, "HTTP 403"),
    ):
        with pytest.raises(sec.SecError, match=message):
            sec.download_submissions(client(bad), tmp_path)
        assert [p.name for p in tmp_path.iterdir()] == ["submissions.zip"]
        assert path.read_bytes() == b"old"
    assert sec.download_submissions(client(Response(b"PK new")), tmp_path) == path
    assert path.read_bytes() == b"PK new"
