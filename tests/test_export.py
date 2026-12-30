import json
import shutil
import subprocess
from pathlib import Path

import pytest
from conftest import ACME, FUND, GLOBEX, JANE, SECRET_ADDRESS, entity_page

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
    acme = entity_page(out, ACME)

    assert acme["display"] == "ACME CORP" and acme["ticker"] == "ACME"
    assert {link["ent"][0] for link in acme["links"]} == {JANE, FUND, 5004, 5005}
    assert all(t["url"].startswith("https://www.sec.gov/Archives/edgar/data/") for t in acme["tx"])
    rings = {node["id"]: node["ring"] for node in acme["graph"]["nodes"]}
    assert rings[ACME] == 0 and rings[JANE] == 1 and rings[GLOBEX] == 2


def test_entities_share_files_by_cik(db, tmp_path, monkeypatch):
    monkeypatch.setattr(export, "SHARDS", 2)
    out = tmp_path / "public"
    steps = []
    result = export.export_site(db, out, progress=lambda *step: steps.append(step))

    shards = {p.name: read(p) for p in (out / "data" / "e").iterdir()}
    assert set(shards) == {"0.json", "1.json"} and read(out / "data" / "meta.json")["shards"] == 2
    assert {f"{int(cik) % 2}.json" for cik in shards["1.json"]} == {"1.json"}
    pages = {int(cik): page for shard in shards.values() for cik, page in shard.items()}
    assert set(pages) == {row[0] for row in read(out / "data" / "search.json")}
    assert all(page["cik"] == cik for cik, page in pages.items())
    assert steps == [(7, 7)]
    written = [p for p in out.rglob("*") if p.is_file()]
    assert result.files == len(written) and result.bytes == sum(p.stat().st_size for p in written)

    before = {p.name: p.read_bytes() for p in (out / "data" / "e").iterdir()}
    export.export_site(db, out)
    assert {p.name: p.read_bytes() for p in (out / "data" / "e").iterdir()} == before


def test_the_file_count_leaves_room_under_a_20000_file_limit():
    # Every CIK the SEC could assign, sampled: there are never more files than SHARDS.
    assert len({export.shard_of(cik) for cik in range(1, 3_000_000, 7)}) == export.SHARDS <= 10_000


def test_the_site_reads_pages_that_share_a_file(db, tmp_path, monkeypatch):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    monkeypatch.setattr(export, "SHARDS", 1)
    out = tmp_path / "public"
    export.export_site(db, out)
    hashes = [f"#/e/{ACME}", f"#/e/{JANE}", f"#/e/{GLOBEX}?asof=2026-08-20", "#/e/424242"]
    done = subprocess.run(
        [node, str(REPO_ROOT / "tests" / "render_page.mjs"), str(out), *hashes],
        capture_output=True,
        encoding="utf-8",
        check=True,
        timeout=60,
    )
    acme, jane, globex, missing = map(json.loads, done.stdout.splitlines())
    assert acme["title"].startswith("ACME CORP ·") and f"SEC CIK {ACME} " in acme["text"]
    assert f"SEC CIK {JANE} " in jane["text"]
    assert globex["title"].startswith("Globex Inc. as of 2026-08-20")
    # The file exists but has no such entity.
    assert "That company or person isn't in this export." in missing["text"]


def test_reexport_removes_pages_of_entities_no_longer_in_the_graph(db, tmp_path):
    out = tmp_path / "public"
    pages = out / "data" / "e"
    pages.mkdir(parents=True)
    (pages / "4242.json").write_text("{}", encoding="utf-8")
    (pages / "424242.json").write_text("{}", encoding="utf-8")  # from before files were shared
    (pages / "notes.json").write_text("{}", encoding="utf-8")
    export.export_site(db, out)
    assert not (pages / "4242.json").exists()
    assert not (pages / "424242.json").exists()
    assert (pages / "notes.json").exists()  # not one of ours
    assert entity_page(out, ACME)["cik"] == ACME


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
