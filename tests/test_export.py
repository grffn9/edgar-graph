import json
from pathlib import Path

from conftest import ACME, FUND, GLOBEX, JANE, SECRET_ADDRESS

from edgar_graph import export

REPO_ROOT = Path(__file__).resolve().parents[1]


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_export_writes_app_and_data(db, tmp_path):
    out = tmp_path / "public"
    result = export.export_site(db, out)

    assert result.entities == 7
    for name in ("index.html", "app.js", "style.css"):
        assert (out / name).is_file()
    meta = read(out / "data" / "meta.json")
    assert meta["quarters"] == ["2026q3"] and meta["filings"] == 6
    assert read(out / "data" / "codes.json")["P"]["label"] == "Purchase"

    index = read(out / "data" / "search.json")
    assert len(index) == 7
    assert {row[0] for row in index} >= {ACME, GLOBEX, JANE}

    feed = read(out / "data" / "feed.json")
    # Too few other insiders reported prices at these companies to vouch for any trade.
    assert feed["purchases"] == [] and feed["sales"] == []
    assert feed["directors"][0]["person"][0] == JANE


def test_entity_pages_carry_links_trades_sources_and_map(db, tmp_path):
    out = tmp_path / "public"
    export.export_site(db, out)
    acme = read(out / "data" / "e" / f"{ACME}.json")

    assert acme["display"] == "ACME CORP" and acme["ticker"] == "ACME"
    assert {link["ent"][0] for link in acme["links"]} == {JANE, FUND, 5004, 5005}
    assert all(t["url"].startswith("https://www.sec.gov/Archives/edgar/data/") for t in acme["tx"])
    rings = {node["id"]: node["ring"] for node in acme["graph"]["nodes"]}
    assert rings[ACME] == 0 and rings[JANE] == 1 and rings[GLOBEX] == 2


def test_reexport_removes_pages_of_entities_no_longer_in_the_graph(db, tmp_path):
    out = tmp_path / "public"
    pages = out / "data" / "e"
    pages.mkdir(parents=True)
    (pages / "424242.json").write_text("{}", encoding="utf-8")
    (pages / "notes.json").write_text("{}", encoding="utf-8")
    export.export_site(db, out)
    assert not (pages / "424242.json").exists()
    assert (pages / "notes.json").exists()  # not one of ours
    assert (pages / f"{ACME}.json").exists()


def test_exported_site_contains_no_street_addresses(db, tmp_path):
    out = tmp_path / "public"
    export.export_site(db, out)
    text = "".join(p.read_text(encoding="utf-8") for p in out.rglob("*.json"))
    for secret in SECRET_ADDRESS:
        assert secret not in text


def test_every_page_links_to_the_error_form_and_corrections_log(db, tmp_path):
    out = tmp_path / "public"
    export.export_site(db, out)
    # The footer in index.html sits outside #app, so every route shows it.
    footer = (out / "index.html").read_text(encoding="utf-8").split("</main>")[1]
    assert 'id="report-link"' in footer
    assert "https://github.com/grffn9/edgar-graph/issues/new?template=data-error.yml" in footer
    assert "https://github.com/grffn9/edgar-graph/blob/main/CORRECTIONS.md" in footer
    assert (REPO_ROOT / "CORRECTIONS.md").is_file()

    # GitHub prefills a form field from the query parameter named after its id.
    form = (REPO_ROOT / ".github/ISSUE_TEMPLATE/data-error.yml").read_text(encoding="utf-8")
    assert "    id: page\n" in form
    assert "template=data-error.yml`" in (out / "app.js").read_text(encoding="utf-8")
    assert "&page=${encodeURIComponent(" in (out / "app.js").read_text(encoding="utf-8")
