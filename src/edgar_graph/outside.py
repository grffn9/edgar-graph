"""Facts from outside the SEC: Wikidata items, legal entity IDs (LEIs) and GLEIF parents.

The only join to Wikidata is the SEC's CIK (property P5531). Names are never compared. No open
file of the SEC's or GLEIF's was found that ties a CIK to an LEI, so the LEI is Wikidata's own
(P1278), and only when that statement cites a source and nothing about the match is in doubt.
GLEIF's relationship file then gives the parents of those LEIs. People get a Wikidata item ID
and nothing else.

Both sources are CC0, which asks for no attribution. Wikidata still asks to be credited, and
GLEIF asks users not to suggest it backs their service, so the site names both and says neither
endorses it.
"""

import gzip
import http.client
import json
import re
import shutil
import sqlite3
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
import zlib
from collections import Counter, defaultdict
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any

from edgar_graph import __version__, store
from edgar_graph.load import DatasetError

# Ranks: wdt: and BestRank skip deprecated statements, and older ones when one is preferred.
# A source is a reference with "stated in" (P248) or "reference URL" (P854). One that only says
# "imported from Wikipedia" (P143) doesn't count.
QUERY = """\
SELECT DISTINCT ?item ?cik ?human ?lei ?source WHERE {
  ?item wdt:P5531 ?cik .
  OPTIONAL { ?item wdt:P31 wd:Q5 . BIND(true AS ?human) }
  OPTIONAL {
    ?item p:P1278 ?statement .
    ?statement a wikibase:BestRank ; ps:P1278 ?lei .
    OPTIONAL { ?statement prov:wasDerivedFrom/(pr:P248|pr:P854) ?source }
  }
}
"""
WIKIDATA_URL = "https://query.wikidata.org/sparql?" + urllib.parse.urlencode(
    {"query": QUERY, "format": "json"}
)
GLEIF_URL = "https://goldencopy.gleif.org/api/v2/golden-copies/publishes/rr/latest.xml"
WIKIDATA_FILE = "wikidata.json"
GLEIF_FILE = "gleif-relationships.xml.zip"

RELATIONS = {
    "IS_DIRECTLY_CONSOLIDATED_BY": "direct",
    "IS_ULTIMATELY_CONSOLIDATED_BY": "ultimate",
}
_ITEM = re.compile(r"https?://www\.wikidata\.org/entity/(Q[1-9]\d*)")
_CIK = re.compile(r"[0-9]{1,10}")
_LEI = re.compile(r"[0-9A-Z]{18}[0-9]{2}")


@dataclass
class Item:
    """One Wikidata item that has at least one CIK."""

    ciks: set[int] = field(default_factory=set)
    human: bool = False
    leis: set[str] = field(default_factory=set)
    sourced: set[str] = field(default_factory=set)  # the LEIs that cite a source


@dataclass(frozen=True)
class WikidataResult:
    items: int
    leis: int
    shared: int  # CIKs left out because several items claim them
    mismatched: int  # CIKs left out because only one side says it's a person
    doubtful_leis: int  # LEIs left out: no source, invalid, or not one-to-one


@dataclass(frozen=True)
class GleifResult:
    companies: int
    parents: int
    conflicting: int  # left out because two current records name different parents


@dataclass(frozen=True)
class Parent:
    relation: str  # "direct" or "ultimate"
    lei: str
    entity: store.Entity | None  # when Wikidata ties that LEI to someone in the graph


@dataclass(frozen=True)
class Facts:
    item: str
    lei: str | None
    parents: tuple[Parent, ...]


def item_url(item: str) -> str:
    return f"https://www.wikidata.org/wiki/{item}"


def lei_url(lei: str) -> str:
    return f"https://search.gleif.org/#/record/{lei}"


def is_lei(text: str) -> bool:
    """Whether the two check digits fit (ISO 17442: letters count as 10 to 35, mod 97 is 1)."""
    return bool(_LEI.fullmatch(text)) and int("".join(str(int(c, 36)) for c in text)) % 97 == 1


# ---------- Wikidata ----------


def read_wikidata(path: Path) -> dict[str, Item]:
    """Items by ID, from the query's answer in the SPARQL 1.1 JSON results format."""
    try:
        data = json.loads(path.read_bytes())
        columns, rows = set(data["head"]["vars"]), data["results"]["bindings"]
        items: dict[str, Item] = defaultdict(Item)
        for row in rows:
            value = {name: str(cell["value"]).strip() for name, cell in row.items()}
            match = _ITEM.fullmatch(value.get("item", ""))
            cik = value.get("cik", "")
            # Wikidata holds the CIK as text, with or without its leading zeros.
            if not match or not _CIK.fullmatch(cik) or not int(cik):
                continue
            item = items[match[1]]
            item.ciks.add(int(cik))
            item.human = item.human or "human" in value
            if lei := value.get("lei"):
                item.leis.add(lei)
                if "source" in value:
                    item.sourced.add(lei)
    except (ValueError, KeyError, TypeError, AttributeError) as err:
        # A query that ran out of time ends in an error message instead of the closing brackets.
        raise DatasetError(
            f"{path.name} isn't a complete Wikidata query result in JSON. Download it again"
        ) from err
    if not {"item", "cik", "human", "lei", "source"} <= columns:
        raise DatasetError(f"{path.name} isn't the answer to this tool's Wikidata query")
    return dict(items)


def load_wikidata(conn: sqlite3.Connection, path: Path) -> WikidataResult:
    """Replace every Wikidata link from the file. Either all of it lands, or none of it does."""
    items = read_wikidata(path)
    claims: dict[int, list[str]] = defaultdict(list)
    for name, item in items.items():
        for cik in item.ciks:
            claims[cik].append(name)
    lei_uses = Counter(lei for item in items.values() for lei in item.leis)

    rows: list[tuple[int, str, str | None]] = []
    shared = mismatched = doubtful = 0
    for cik, kind in conn.execute("SELECT cik, kind FROM entity ORDER BY cik").fetchall():
        names = claims.get(cik, [])
        if len(names) != 1:
            shared += len(names) > 1
            continue
        item = items[names[0]]
        if item.human != (kind == "person"):
            mismatched += 1
            continue
        lei = None
        if item.leis and not item.human:
            lei = _sure_lei(item, lei_uses)
            doubtful += lei is None
        rows.append((cik, names[0], lei))
    if not rows:
        raise DatasetError(f"{path.name} has nothing that matches the graph by CIK")

    with conn:
        conn.execute("DELETE FROM wikidata_item")
        conn.executemany("INSERT INTO wikidata_item (cik, item, lei) VALUES (?, ?, ?)", rows)
        # A parent stands only as long as the LEI it was looked up with.
        conn.execute(
            """DELETE FROM gleif_parent WHERE NOT EXISTS (
                   SELECT 1 FROM wikidata_item w
                    WHERE w.cik = gleif_parent.cik AND w.lei = gleif_parent.lei)"""
        )
        _log(conn, "wikidata")
    leis = sum(lei is not None for _, _, lei in rows)
    return WikidataResult(len(rows), leis, shared, mismatched, doubtful)


def _sure_lei(item: Item, uses: Counter[str]) -> str | None:
    """The item's LEI if it cites a source and pairs with one CIK, one item and one LEI."""
    if len(item.ciks) != 1 or len(item.leis) != 1:
        return None
    (lei,) = item.leis
    return lei if lei in item.sourced and uses[lei] == 1 and is_lei(lei) else None


# ---------- GLEIF ----------


def read_relationships(path: Path) -> Iterator[tuple[str, str, str]]:
    """(child LEI, relation, parent LEI) for each current parent in a relationship record file.

    The layout is GLEIF's RR-CDF 2.1 XML, alone or in a zip. Ended relationships are skipped,
    and so are records whose registration lapsed, since no one has confirmed them lately.
    """
    try:
        if not zipfile.is_zipfile(path):
            with path.open("rb") as file:
                yield from _records(file, path.name)
            return
        with zipfile.ZipFile(path) as archive:
            names = [name for name in archive.namelist() if name.lower().endswith(".xml")]
            if len(names) != 1:
                raise DatasetError(f"{path.name} should hold one XML file, not {len(names)}")
            with archive.open(names[0]) as member:
                yield from _records(member, path.name)
    except (ET.ParseError, zipfile.BadZipFile, zlib.error) as err:
        raise DatasetError(f"{path.name} is damaged or isn't GLEIF's XML file") from err


def _records(file: IO[bytes], name: str) -> Iterator[tuple[str, str, str]]:
    container = root = None
    for event, element in ET.iterparse(file, events=("start", "end")):
        tag = element.tag.rpartition("}")[2]
        if event == "start":
            if root is None:
                root = element
                if tag != "RelationshipData":
                    raise DatasetError(f"{name} isn't a GLEIF relationship record (RR-CDF) file")
            if tag == "RelationshipRecords":
                container = element
        elif tag == "RelationshipRecord":
            if found := _parent(element):
                yield found
            if container is not None:
                container.clear()  # keeps memory flat over a very large file


def _parent(record: ET.Element) -> tuple[str, str, str] | None:
    def text(path: str) -> str:
        return (record.findtext("/".join(f"{{*}}{part}" for part in path.split("/"))) or "").strip()

    relation = RELATIONS.get(text("Relationship/RelationshipType"))
    child, parent = (text(f"Relationship/{node}/NodeID") for node in ("StartNode", "EndNode"))
    current = (
        text("Relationship/RelationshipStatus") == "ACTIVE"
        and text("Registration/RegistrationStatus") == "PUBLISHED"
        and text("Relationship/StartNode/NodeIDType") == "LEI"
        and text("Relationship/EndNode/NodeIDType") == "LEI"
    )
    if not relation or not current or child == parent or not is_lei(child) or not is_lei(parent):
        return None
    return child, relation, parent


def load_gleif(conn: sqlite3.Connection, path: Path) -> GleifResult:
    """Replace every parent from the file. Either all of it lands, or none of it does."""
    ciks = dict(conn.execute("SELECT lei, cik FROM wikidata_item WHERE lei IS NOT NULL").fetchall())
    if not ciks:
        raise DatasetError("No legal entity IDs loaded yet. Run: edgar-graph wikidata")
    parents: dict[tuple[str, str], set[str]] = defaultdict(set)
    seen = 0
    for child, relation, parent in read_relationships(path):
        seen += 1
        if child in ciks:
            parents[child, relation].add(parent)
    if not seen:
        raise DatasetError(f"{path.name} has no current parent relationships")
    rows = [
        (ciks[child], child, relation, *found)
        for (child, relation), found in parents.items()
        if len(found) == 1
    ]
    with conn:
        conn.execute("DELETE FROM gleif_parent")
        conn.executemany(
            "INSERT INTO gleif_parent (cik, lei, relation, parent_lei) VALUES (?, ?, ?, ?)", rows
        )
        _log(conn, "gleif")
    return GleifResult(len({row[0] for row in rows}), len(rows), len(parents) - len(rows))


# ---------- reading back ----------


def facts(conn: sqlite3.Connection, entity: store.Entity) -> Facts | None:
    row = conn.execute(
        "SELECT item, lei FROM wikidata_item WHERE cik = ?", (entity.cik,)
    ).fetchone()
    if row is None:
        return None
    if entity.kind == "person":
        return Facts(row["item"], None, ())
    parents = conn.execute(
        """SELECT p.relation, p.parent_lei, w.cik
             FROM gleif_parent p LEFT JOIN wikidata_item w ON w.lei = p.parent_lei
            WHERE p.cik = ? ORDER BY p.relation""",
        (entity.cik,),
    ).fetchall()
    return Facts(
        row["item"],
        row["lei"],
        tuple(
            Parent(relation, lei, store.get_entity(conn, cik) if cik else None)
            for relation, lei, cik in parents
        ),
    )


def page_json(conn: sqlite3.Connection, entity: store.Entity) -> dict[str, Any] | None:
    found = facts(conn, entity)
    if found is None:
        return None
    return {
        "item": [found.item, item_url(found.item)],
        "lei": [found.lei, lei_url(found.lei)] if found.lei else None,
        "parents": [
            {
                "relation": parent.relation,
                "lei": [parent.lei, lei_url(parent.lei)],
                "ent": [who.cik, who.display, who.kind, who.ticker]
                if (who := parent.entity)
                else None,
            }
            for parent in found.parents
        ],
    }


def describe(conn: sqlite3.Connection, entity: store.Entity) -> list[str]:
    """Lines for `edgar-graph show`, or none when nothing was loaded for this entity."""
    found = facts(conn, entity)
    if found is None:
        return []
    lines = ["", "From outside the SEC", f"  Wikidata item    {item_url(found.item)}"]
    if found.lei:
        lines.append(f"  Legal entity ID  {found.lei} (from Wikidata), {lei_url(found.lei)}")
    for parent in found.parents:
        who = f"{parent.entity.label()}, LEI {parent.lei}" if parent.entity else parent.lei
        label = f"{parent.relation.capitalize()} parent"
        lines.append(f"  {label:<15}  {who} (from GLEIF), {lei_url(parent.lei)}")
    return lines


def stats(conn: sqlite3.Connection) -> dict[str, str]:
    """The day each source was loaded, for the sources that were."""
    rows = conn.execute("SELECT source, loaded_at FROM outside_load ORDER BY source DESC")
    return {source: loaded_at[:10] for source, loaded_at in rows}


def _log(conn: sqlite3.Connection, source: str) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO outside_load (source, loaded_at) VALUES (?, ?)",
        (source, datetime.now(UTC).isoformat(timespec="seconds")),
    )


# ---------- downloading ----------


def user_agent(contact: str | None = None) -> str:
    """Names the tool only. The SEC contact in EDGAR_USER_AGENT is never sent here."""
    about = f"; {contact.strip()}" if contact and contact.strip() else ""
    python = f"{sys.version_info.major}.{sys.version_info.minor}"
    agent = f"edgar-graph/{__version__} (open-source SEC filings graph{about}) Python/{python}"
    if not (agent.isascii() and agent.isprintable()):
        raise DatasetError("The contact can only hold plain letters, digits and punctuation")
    return agent


def download_wikidata(
    dest_dir: Path, contact: str | None = None, opener: Callable[..., Any] = urllib.request.urlopen
) -> Path:
    """Run the query once and keep the answer, replacing any earlier one when complete."""
    dest = dest_dir / WIKIDATA_FILE
    return _download(WIKIDATA_URL, dest, user_agent(contact), read_wikidata, opener)


def download_gleif(
    dest_dir: Path, contact: str | None = None, opener: Callable[..., Any] = urllib.request.urlopen
) -> Path:
    """Download today's relationship file, replacing any earlier one when complete."""
    dest = dest_dir / GLEIF_FILE
    return _download(GLEIF_URL, dest, user_agent(contact), _check_zip, opener)


def _check_zip(path: Path) -> None:
    if not zipfile.is_zipfile(path):
        raise DatasetError("GLEIF sent something other than a complete zip file")


def _download(
    url: str, dest: Path, agent: str, check: Callable[[Path], object], opener: Callable[..., Any]
) -> Path:
    host = urllib.parse.urlsplit(url).netloc
    request = urllib.request.Request(url, headers={"User-Agent": agent, "Accept-Encoding": "gzip"})
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = dest.with_name(dest.name + ".part")
    try:
        with opener(request, timeout=120) as response, partial.open("wb") as file:
            packed = (response.headers.get("Content-Encoding") or "").lower() == "gzip"
            shutil.copyfileobj(gzip.GzipFile(fileobj=response) if packed else response, file)
        check(partial)
        partial.replace(dest)
    except urllib.error.HTTPError as err:
        hint = (
            ". Wait a while, then try again with --contact and a web address or email"
            if err.code in (403, 429)
            else ""
        )
        raise DatasetError(f"{host} returned HTTP {err.code}{hint}") from err
    except (OSError, EOFError, http.client.HTTPException) as err:
        raise DatasetError(f"The download from {host} failed: {err}") from err
    finally:
        partial.unlink(missing_ok=True)
    return dest
