"""Wikidata and GLEIF links, from invented files in each source's published layout."""

import gzip
import io
import json
import sqlite3
import urllib.error
import urllib.parse
import zipfile
from pathlib import Path

import pytest
from conftest import ACME, FUND, GLOBEX, JANE, JOHN, RICHARD

from edgar_graph import export, outside, sec, store
from edgar_graph.cli import main
from edgar_graph.load import DatasetError


def lei(stem: str) -> str:
    """An invented LEI with valid check digits."""
    body = stem.ljust(18, "0")
    number = int("".join(str(int(c, 36)) for c in body + "00"))
    return f"{body}{98 - number % 97:02}"


ACME_LEI, GLOBEX_LEI, TOP_LEI, FUND_LEI = lei("ACME"), lei("GLOBEX"), lei("TOP"), lei("FUND")
SOURCE = "http://www.wikidata.org/entity/Q900"
VARS = ["item", "cik", "human", "lei", "source"]


def row(item: str, cik: str, **more: str) -> dict:
    values = {"item": f"http://www.wikidata.org/entity/{item}", "cik": cik, **more}
    return {
        name: {"type": "uri" if value.startswith("http") else "literal", "value": value}
        for name, value in values.items()
    }


ROWS = [
    row("Q1", "0000001000", lei=ACME_LEI, source=SOURCE),  # with leading zeros
    row("Q1", "0000001000", lei=ACME_LEI, source="https://example.org/lei"),
    row("Q2", "2000", lei=GLOBEX_LEI, source=SOURCE),  # without
    row("Q3", "0000005001", human="true"),
    row("Q4", "777", lei=lei("STRANGER"), source=SOURCE),  # not in the graph
]


def write_wikidata(path: Path, rows: list[dict] = ROWS, columns: list[str] = VARS) -> Path:
    path.write_text(json.dumps({"head": {"vars": columns}, "results": {"bindings": rows}}))
    return path


def record(
    child: str,
    parent: str,
    kind: str = "IS_DIRECTLY_CONSOLIDATED_BY",
    status: str = "ACTIVE",
    registration: str = "PUBLISHED",
    parent_type: str = "LEI",
) -> str:
    return f"""<rr:RelationshipRecord><rr:Relationship>
        <rr:StartNode><rr:NodeID>{child}</rr:NodeID><rr:NodeIDType>LEI</rr:NodeIDType></rr:StartNode>
        <rr:EndNode><rr:NodeID>{parent}</rr:NodeID><rr:NodeIDType>{parent_type}</rr:NodeIDType>
        </rr:EndNode>
        <rr:RelationshipType>{kind}</rr:RelationshipType>
        <rr:RelationshipStatus>{status}</rr:RelationshipStatus></rr:Relationship>
        <rr:Registration><rr:RegistrationStatus>{registration}</rr:RegistrationStatus>
        </rr:Registration></rr:RelationshipRecord>"""


ULTIMATE = "IS_ULTIMATELY_CONSOLIDATED_BY"
RECORDS = [
    record(ACME_LEI, GLOBEX_LEI),
    record(ACME_LEI, TOP_LEI, ULTIMATE),
    record(lei("STRANGER"), TOP_LEI),
]


def gleif_xml(records: list[str]) -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<rr:RelationshipData xmlns:rr="http://www.gleif.org/data/schema/rr/2016">'
        "<rr:Header><rr:ContentDate>2026-09-30T00:00:00Z</rr:ContentDate></rr:Header>"
        f"<rr:RelationshipRecords>{''.join(records)}</rr:RelationshipRecords></rr:RelationshipData>"
    )


def write_gleif(path: Path, records: list[str] = RECORDS) -> Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("rr.xml", gleif_xml(records))
    return path


def entity(conn: sqlite3.Connection, cik: int) -> store.Entity:
    found = store.get_entity(conn, cik)
    assert found
    return found


def linked(conn: sqlite3.Connection) -> dict[int, tuple[str, str | None]]:
    return {cik: (item, found) for cik, item, found in conn.execute("SELECT * FROM wikidata_item")}


@pytest.fixture
def loaded(db, tmp_path):
    outside.load_wikidata(db, write_wikidata(tmp_path / "wikidata.json"))
    outside.load_gleif(db, write_gleif(tmp_path / "gleif.zip"))
    return db


# ---------- Wikidata ----------


def test_items_join_by_cik_with_or_without_leading_zeros(db, tmp_path):
    result = outside.load_wikidata(db, write_wikidata(tmp_path / "w.json"))
    assert result == outside.WikidataResult(3, 2, shared=0, mismatched=0, doubtful_leis=0)
    assert linked(db) == {ACME: ("Q1", ACME_LEI), GLOBEX: ("Q2", GLOBEX_LEI), JANE: ("Q3", None)}


def test_shared_ciks_and_person_mismatches_are_left_out(db, tmp_path):
    rows = [
        row("Q1", "1000"),
        row("Q2", "0000002000"),
        row("Q22", "2000"),  # the same CIK, written another way
        row("Q3", str(JANE)),  # a person here, not on Wikidata
        row("Q4", str(FUND), human="true"),  # a fund here, a person on Wikidata
        row("Q5", str(JOHN), human="true"),
        row("Q6", "not a CIK"),
        row("Q7", "0"),
    ]
    result = outside.load_wikidata(db, write_wikidata(tmp_path / "w.json", rows))
    assert result == outside.WikidataResult(2, 0, shared=1, mismatched=2, doubtful_leis=0)
    assert linked(db) == {ACME: ("Q1", None), JOHN: ("Q5", None)}


@pytest.mark.parametrize(
    "rows",
    [
        [row("Q1", "1000", lei=ACME_LEI)],  # cites no source
        [row("Q1", "1000", lei=ACME_LEI[:-2] + "00", source=SOURCE)],  # wrong check digits
        [row("Q1", "1000", lei=x, source=SOURCE) for x in (ACME_LEI, TOP_LEI)],
        [row("Q1", cik, lei=ACME_LEI, source=SOURCE) for cik in ("1000", "888")],
        [row(q, c, lei=ACME_LEI, source=SOURCE) for q, c in (("Q1", "1000"), ("Q9", "888"))],
    ],
)
def test_a_doubtful_lei_is_left_out_but_the_item_stays(db, tmp_path, rows):
    result = outside.load_wikidata(db, write_wikidata(tmp_path / "w.json", rows))
    assert (result.items, result.leis, result.doubtful_leis) == (1, 0, 1)
    assert linked(db) == {ACME: ("Q1", None)}


def test_a_persons_lei_is_never_stored(db, tmp_path):
    rows = [row("Q3", str(RICHARD), human="true", lei=ACME_LEI, source=SOURCE)]
    outside.load_wikidata(db, write_wikidata(tmp_path / "w.json", rows))
    assert linked(db) == {RICHARD: ("Q3", None)}
    assert outside.page_json(db, entity(db, RICHARD)) == {
        "item": ["Q3", "https://www.wikidata.org/wiki/Q3"],
        "lei": None,
        "parents": [],
    }


def test_a_bad_wikidata_file_changes_nothing(loaded, tmp_path):
    before = list(loaded.iterdump())
    path = write_wikidata(tmp_path / "bad.json")
    text = path.read_text()
    for content, message in (
        (text[:-40] + "java.util.concurrent.TimeoutException", "complete"),
        ("[]", "complete"),
        (text.replace('"source"]', '"other"]'), "this tool's"),
    ):
        path.write_text(content)
        with pytest.raises(DatasetError, match=message):
            outside.load_wikidata(loaded, path)
    with pytest.raises(DatasetError, match="nothing that matches"):
        outside.load_wikidata(loaded, write_wikidata(path, [row("Q4", "777")]))
    assert list(loaded.iterdump()) == before


# ---------- GLEIF ----------


def test_parents_come_from_the_start_nodes_end_node(loaded):
    facts = outside.facts(loaded, entity(loaded, ACME))
    assert facts == outside.Facts(
        "Q1",
        ACME_LEI,
        (
            outside.Parent("direct", GLOBEX_LEI, entity(loaded, GLOBEX)),
            outside.Parent("ultimate", TOP_LEI, None),
        ),
    )
    globex = outside.facts(loaded, entity(loaded, GLOBEX))
    assert globex and globex.parents == ()  # the parent gets no parent of its own


def test_only_current_unambiguous_parents_count(loaded, tmp_path):
    records = [
        record(ACME_LEI, TOP_LEI, status="INACTIVE"),
        record(ACME_LEI, TOP_LEI, registration="LAPSED"),
        record(ACME_LEI, TOP_LEI, kind="IS_FUND-MANAGED_BY"),
        record(ACME_LEI, TOP_LEI, parent_type="PNI"),
        record(ACME_LEI, ACME_LEI),
        record(GLOBEX_LEI, TOP_LEI, ULTIMATE),
        record(GLOBEX_LEI, FUND_LEI, ULTIMATE),
        record(GLOBEX_LEI, TOP_LEI),
    ]
    path = tmp_path / "plain.xml"
    path.write_text(gleif_xml(records))
    assert outside.load_gleif(loaded, path) == outside.GleifResult(1, 1, conflicting=1)
    rows = [tuple(r) for r in loaded.execute("SELECT * FROM gleif_parent")]
    assert rows == [(GLOBEX, GLOBEX_LEI, "direct", TOP_LEI)]


def test_a_bad_gleif_file_changes_nothing(loaded, tmp_path):
    before = list(loaded.iterdump())
    path = tmp_path / "bad.xml"
    for content, message in (
        (gleif_xml(RECORDS)[:-30], "damaged"),
        ("<LEIData/>", "RR-CDF"),
        (gleif_xml([]), "no current parent"),
    ):
        path.write_text(content)
        with pytest.raises(DatasetError, match=message):
            outside.load_gleif(loaded, path)
    assert list(loaded.iterdump()) == before


def test_parents_go_when_the_lei_or_the_company_does(loaded, tmp_path):
    outside.load_wikidata(loaded, write_wikidata(tmp_path / "w.json", [row("Q1", "1000")]))
    assert loaded.execute("SELECT COUNT(*) FROM gleif_parent").fetchone()[0] == 0
    for table in ("txn", "role", "filing"):
        loaded.execute(f"DELETE FROM {table}")
    store.delete_orphans(loaded)
    assert linked(loaded) == {}


# ---------- showing ----------


def test_export_marks_the_facts_and_links_their_source(loaded, tmp_path):
    export.export_site(loaded, tmp_path / "public")
    data = tmp_path / "public" / "data"
    page = json.loads((data / "e" / f"{ACME}.json").read_text(encoding="utf-8"))["outside"]
    assert page["item"] == ["Q1", "https://www.wikidata.org/wiki/Q1"]
    assert page["lei"] == [ACME_LEI, f"https://search.gleif.org/#/record/{ACME_LEI}"]
    assert [parent["ent"] for parent in page["parents"]] == [
        [GLOBEX, "Globex Inc.", "company", "GLBX"],
        None,
    ]
    fund = json.loads((data / "e" / f"{FUND}.json").read_text(encoding="utf-8"))
    assert fund["outside"] is None
    meta = json.loads((data / "meta.json").read_text(encoding="utf-8"))
    assert set(meta["outside"]) == {"wikidata", "gleif"}


def test_command_line(capsys, tmp_path, db_path):
    def run(*argv, code=0):
        assert main(["--db", str(db_path), *map(str, argv)]) == code
        captured = capsys.readouterr()
        return captured.err if code else captured.out

    gleif = write_gleif(tmp_path / "gleif.zip")
    assert "Run: edgar-graph wikidata" in run("gleif", "--file", gleif, code=1)
    assert "outside the SEC" not in run("show", "ACME")
    rows = [*ROWS, row("Q8", str(FUND)), row("Q9", str(FUND))]
    out = run("wikidata", "--file", write_wikidata(tmp_path / "w.json", rows))
    assert "Linked 3 entities to Wikidata, 2 with a legal entity ID" in out
    assert "Left out: 1 CIKs that several Wikidata items share" in out
    assert "2 parents of 1 companies" in run("gleif", "--file", gleif)
    out = run("show", "ACME")
    assert "From outside the SEC" in out and "https://www.wikidata.org/wiki/Q1" in out
    assert f"Direct parent    Globex Inc. (GLBX), LEI {GLOBEX_LEI} (from GLEIF)" in out
    assert "No such file" in run("wikidata", "--file", "nope", code=1)
    assert "not both" in run("gleif", "--file", gleif, "--refresh", code=1)


# ---------- downloading ----------


class Response(io.BytesIO):
    def __init__(self, body: bytes, **headers: str) -> None:
        super().__init__(body)
        self.headers = headers


def test_download_sends_no_personal_details(tmp_path, monkeypatch):
    monkeypatch.setenv(sec.USER_AGENT_ENV, "Jane Doe jane@example.com")
    body = write_wikidata(tmp_path / "source.json").read_bytes()
    seen = []

    def opener(request, timeout):
        seen.append(request)
        return Response(gzip.compress(body), **{"Content-Encoding": "gzip"})

    path = outside.download_wikidata(tmp_path / "raw", opener=opener)
    assert path.read_bytes() == body
    assert "Jane" not in str(seen[0].headers) and "@" not in str(seen[0].headers)
    assert seen[0].get_header("User-agent").startswith("edgar-graph/")
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(seen[0].full_url).query)
    assert query["query"] == [outside.QUERY]
    outside.download_wikidata(tmp_path / "raw", "https://example.org/me", opener=opener)
    assert "https://example.org/me" in seen[1].get_header("User-agent")
    with pytest.raises(DatasetError, match="contact"):
        outside.user_agent("a\r\nX-Evil: 1")


def test_a_failed_download_keeps_the_old_file(tmp_path):
    old = tmp_path / outside.WIKIDATA_FILE
    old.write_bytes(b"old")

    def answer(body: bytes | int, **headers: str):
        def opener(request, timeout):
            if isinstance(body, int):
                raise urllib.error.HTTPError(request.full_url, body, "no", {}, None)  # type: ignore[arg-type]
            return Response(body, **headers)

        return opener

    packed = gzip.compress(b"x" * 1000)[:-12]
    for opener, message in (
        (answer(b'{"head": '), "complete"),
        (answer(packed, **{"Content-Encoding": "gzip"}), "failed"),
        (answer(429), "HTTP 429.*--contact"),
    ):
        with pytest.raises(DatasetError, match=message):
            outside.download_wikidata(tmp_path, opener=opener)
    with pytest.raises(DatasetError, match="zip"):
        outside.download_gleif(tmp_path, opener=answer(b"<html>"))
    assert [p.name for p in tmp_path.iterdir()] == [old.name] and old.read_bytes() == b"old"
