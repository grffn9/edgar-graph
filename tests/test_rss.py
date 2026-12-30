import json
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from xml.etree import ElementTree as ET

import pytest
from conftest import ACME, FUND, GLOBEX, JANE, JOHN, SECRET_ADDRESS, entity_page

from edgar_graph import cli, export, rss, store

SITE = "https://example.org/insiders"


def channel(path):
    found = ET.fromstring(path.read_bytes()).find("channel")
    assert found is not None
    return found


def test_no_feeds_unless_the_site_address_is_given(db, tmp_path):
    out = tmp_path / "public"
    result = export.export_site(db, out)
    assert result.feeds == 0 and not (out / "feeds").exists()
    assert "feed" not in entity_page(out, ACME)


def test_company_feed_lists_filings_with_amendment_labels_and_sources(db, tmp_path):
    out = tmp_path / "public"
    export.export_site(db, out, site_url=SITE)
    feed = channel(out / "feeds" / f"{GLOBEX}.xml")

    assert feed.findtext("link") == f"{SITE}/#/e/{GLOBEX}"
    self_link = feed.find(f"{{{rss.ATOM}}}link")
    assert self_link is not None and self_link.get("rel") == "self"
    assert self_link.get("href") == f"{SITE}/feeds/{GLOBEX}.xml"

    items = feed.findall("item")
    assert [item.findtext("guid") for item in items] == [
        "0000005002-26-000004",
        "0000005002-26-000003",
        "0000005001-26-000002",
    ]
    assert all(guid.get("isPermaLink") == "false" for guid in feed.iter("guid"))
    amended, original = items[0], items[1]
    assert amended.findtext("title") == (
        "Form 4/A (amendment): Globex Inc. (GLBX), reported by Richard Roe"
    )
    assert [c.text for c in amended.findall("category")] == ["Form 4/A", "amendment"]
    assert [c.text for c in original.findall("category")] == ["Form 4"]
    assert "amendment" not in (original.findtext("title") or "")
    assert amended.findtext("link") == (
        "https://www.sec.gov/Archives/edgar/data/2000/000000500226000004/"
        "0000005002-26-000004-index.htm"
    )
    assert amended.findtext("description") == (
        "2026-08-18: Sale, disposed of 500 (Common Stock) at $12.75, 10b5-1 plan"
    )
    filed = parsedate_to_datetime(amended.findtext("pubDate") or "")
    assert filed == datetime(2026, 8, 25, 12, tzinfo=UTC)


def test_people_and_joint_filers_get_feeds_too(db, tmp_path):
    out = tmp_path / "public"
    export.export_site(db, out, site_url=SITE)
    jane = channel(out / "feeds" / f"{JANE}.xml")
    assert [item.findtext("guid") for item in jane.findall("item")] == [
        "0000005001-26-000002",
        "0000005001-26-000001",
    ]
    fund = channel(out / "feeds" / f"{FUND}.xml")
    assert (fund.findtext("item/title") or "").endswith("and 1 more")
    john = channel(out / "feeds" / f"{JOHN}.xml")  # a Form 3 with holdings only
    assert john.findtext("item/description") == "No transactions reported in this filing."


def test_limit_keeps_the_entities_with_the_most_recent_filings(db, tmp_path):
    out = tmp_path / "public"
    plain = export.export_site(db, out)
    result = export.export_site(db, out, site_url=SITE, max_feeds=2)

    assert result.feeds == 2 and result.files == plain.files + 2
    # Three filings each; ACME's latest is newer.
    assert rss.busiest(db, 2) == [ACME, GLOBEX]
    assert {p.name for p in (out / "feeds").iterdir()} == {f"{ACME}.xml", f"{GLOBEX}.xml"}
    shards = [json.loads(p.read_text("utf-8")) for p in (out / "data/e").iterdir()]
    pages = {int(cik): page for shard in shards for cik, page in shard.items()}
    assert len(pages) == result.entities
    assert {cik: page["feed"] for cik, page in pages.items() if "feed" in page} == {
        ACME: f"feeds/{ACME}.xml",
        GLOBEX: f"feeds/{GLOBEX}.xml",
    }


def test_old_filings_do_not_count_as_recent(db):
    db.executemany(
        "INSERT INTO filing (accession, form, filed, issuer_cik, quarter) VALUES (?,?,?,?,?)",
        [(f"old-{n}", "4", "2020-01-02", GLOBEX, "2020q1") for n in range(9)],
    )
    assert rss.busiest(db, 2) == [ACME, GLOBEX]


def test_reexport_is_identical_and_removes_feeds_no_longer_written(db, tmp_path):
    out = tmp_path / "public"
    export.export_site(db, out, site_url=SITE)
    first = {p.name: p.read_bytes() for p in (out / "feeds").iterdir()}
    (out / "feeds" / "notes.xml").write_text("<mine/>", encoding="utf-8")

    export.export_site(db, out, site_url=SITE, max_feeds=1)
    assert {p.name for p in (out / "feeds").iterdir()} == {f"{ACME}.xml", "notes.xml"}
    assert (out / "feeds" / f"{ACME}.xml").read_bytes() == first[f"{ACME}.xml"]

    export.export_site(db, out)
    assert {p.name for p in (out / "feeds").iterdir()} == {"notes.xml"}


def test_filed_text_cannot_break_the_xml_or_inject_markup(db, tmp_path):
    nasty = "A&B\x00\x0b\ufffe\ud800 <script>x</script> ]]>\nCo"
    # SQLite can't store a lone surrogate, so that one is only checked through render().
    db.execute("UPDATE entity SET display = ? WHERE cik = ?", (nasty.replace("\ud800", ""), GLOBEX))
    db.execute("UPDATE txn SET security = ?", (nasty.replace("\ud800", ""),))
    out = tmp_path / "public"
    export.export_site(db, out, site_url=SITE)
    item = channel(out / "feeds" / f"{GLOBEX}.xml").find("item")
    assert item is not None
    assert "A&B ‹script›x‹/script› ]]› Co" in (item.findtext("title") or "")
    # Still escaped once after XML parsing, since readers treat a description as HTML.
    assert "A&amp;B &lt;script&gt;x&lt;/script&gt;" in (item.findtext("description") or "")

    entity = store.Entity(1, nasty, nasty, "company")
    ET.fromstring(rss.render(entity, [], rss.site_base(SITE)))


def test_long_filings_and_long_histories_are_cut(db, monkeypatch):
    monkeypatch.setattr(rss, "TRADES_PER_ITEM", 1)
    monkeypatch.setattr(rss, "FILINGS_PER_FEED", 2)
    globex = store.get_entity(db, GLOBEX)
    assert globex is not None
    items = rss.recent_filings(db, globex, store.PriceCheck(db))
    assert len(items) == 2
    assert len(items[1].lines) == 2 and items[1].lines[1] == "1 more in the filing."


def test_unusual_prices_are_marked(db):
    class Unusual(store.PriceCheck):
        def status(self, trade):
            return "unusual"

    acme = store.get_entity(db, ACME)
    assert acme is not None
    lines = rss.recent_filings(db, acme, Unusual(db))[1].lines
    assert lines[0].endswith("at $9.50, unusual price, check the filing")


def test_feeds_contain_no_street_addresses(db, tmp_path):
    export.export_site(db, tmp_path / "public", site_url=SITE)
    text = "".join(p.read_text("utf-8") for p in (tmp_path / "public" / "feeds").iterdir())
    for secret in SECRET_ADDRESS:
        assert secret not in text


@pytest.mark.parametrize(
    "url",
    ["", "example.org", "/insiders/", "ftp://example.org", "https://", "https://a b.org",
     "https://example.org/?x=1", "https://example.org/#/", "https://me:pw@example.org/",
     "https://[bad/"],
)  # fmt: skip
def test_site_address_must_be_a_full_web_address(url):
    with pytest.raises(ValueError, match="not a site address"):
        rss.site_base(url)


def test_cli_turns_feeds_on_and_explains_bad_options(capsys, db_path, tmp_path):
    out = tmp_path / "site"
    base = ["--db", str(db_path), "export", str(out)]
    assert cli.main([*base, "--site-url", SITE, "--feeds", "3"]) == 0
    assert "Included 3 RSS feeds" in capsys.readouterr().out
    assert len(list((out / "feeds").iterdir())) == 3

    assert cli.main([*base, "--feeds", "3"]) == 1
    assert "--feeds needs --site-url" in capsys.readouterr().err
    assert cli.main([*base, "--site-url", SITE, "--feeds", "0"]) == 1
    assert "1 or more" in capsys.readouterr().err
    assert cli.main([*base, "--site-url", "example.org"]) == 1
    assert "not a site address" in capsys.readouterr().err
