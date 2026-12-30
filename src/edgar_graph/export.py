"""Write the public site: the static app plus JSON files, each holding a few entities' pages.

One file per entity would pass the 20,000 files some hosts allow with a single quarter. So the
pages are spread over at most SHARDS files by CIK, however many quarters are loaded.
"""

import json
import sqlite3
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.resources import files
from itertools import groupby
from pathlib import Path
from typing import Any

from edgar_graph import (
    auditors,
    codes,
    companies,
    events,
    financials,
    form144,
    formd,
    outside,
    rss,
    store,
)

APP_FILES = ("index.html", "app.js", "style.css")
TRADES_PER_ENTITY = 300
FEED_SIZE = 25
# An entity's page is in data/e/<CIK % SHARDS>.json. That keeps each entity in the same file from
# one export to the next, and leaves half of a 20,000-file limit for feeds and downloads. Fewer
# files would mean larger ones: with one quarter loaded, a page view downloads about 10 KB
# (compressed) from 2,000 files and 3 KB from 10,000.
SHARDS = 10_000


@dataclass(frozen=True)
class ExportResult:
    out_dir: Path
    entities: int
    files: int
    bytes: int
    feeds: int = 0


def ref(entity: store.Entity) -> list[Any]:
    """Compact pointer to an entity: [cik, display name, kind, ticker]."""
    return [entity.cik, entity.display, entity.kind, entity.ticker]


def trade_json(trade: store.Trade, check: store.PriceCheck) -> dict[str, Any]:
    flags: dict[str, Any] = {"odd": 1} if check.status(trade) == "unusual" else {}
    if trade.superseded_by:
        flags["by"] = trade.superseded_by
        flags["by_filed"] = trade.superseded_on
        flags["by_url"] = store.filing_url(trade.issuer.cik, trade.superseded_by)
    elif trade.filing_amended_by:
        flags["am"] = trade.filing_amended_by
        flags["am_filed"] = trade.filing_amended_on
        flags["am_url"] = store.filing_url(trade.issuer.cik, trade.filing_amended_by)
    return {
        **flags,
        "date": trade.date,
        "filed": trade.filed,
        "form": trade.form,
        "code": trade.code,
        "deriv": int(trade.derivative),
        "security": trade.security,
        "shares": trade.shares,
        "price": trade.price,
        "value": trade.value,
        "ad": trade.acq_disp,
        "after": trade.shares_after,
        "own": trade.ownership,
        "plan": trade.plan_10b5_1,
        "acc": trade.accession,
        "url": trade.url,
        "issuer": ref(trade.issuer),
        "owners": [ref(owner) for owner in trade.owners],
    }


def link_json(link: store.Link) -> dict[str, Any]:
    return {
        "ent": ref(link.other),
        "dir": link.direction,
        "roles": list(link.roles),
        "title": link.title,
        "first": link.first_filed,
        "last": link.last_filed,
        "filings": link.filings,
    }


def entity_json(
    conn: sqlite3.Connection, entity: store.Entity, check: store.PriceCheck
) -> dict[str, Any]:
    links = store.links(conn, entity.cik)
    restated = store.superseded_count(conn, entity.cik)
    trades, total = store.transactions(conn, entity.cik, limit=TRADES_PER_ENTITY)
    hood = store.neighborhood(conn, entity, links)
    rings = [(entity, 0)] + [(e, 1) for e in hood.ring1] + [(e, 2) for e in hood.ring2]
    return {
        "cik": entity.cik,
        "name": entity.name,
        "display": entity.display,
        "kind": entity.kind,
        "ticker": entity.ticker,
        "edgar": entity.edgar_url,
        "profile": companies.profile_json(conn, entity),
        "links": [link_json(link) for link in links],
        "tx": [trade_json(trade, check) for trade in trades],
        "tx_total": total,
        "tx_restated": restated,
        "graph": {
            "nodes": [
                {"id": e.cik, "label": e.display, "kind": e.kind, "ring": ring} for e, ring in rings
            ],
            "edges": [list(edge) for edge in hood.edges],
            "left_out": hood.left_out,
        },
        **financials.page_json(conn, entity.cik),
        **auditors.page_json(conn, entity.cik),
        "outside": outside.page_json(conn, entity),
        **formd.page_json(conn, entity.cik),
        **events.page_json(conn, entity.cik),
        **form144.page_json(conn, entity.cik),
    }


class _Writer:
    def __init__(self) -> None:
        self.files = 0
        self.bytes = 0

    def raw(self, path: Path, data: bytes) -> None:
        path.write_bytes(data)
        self.files += 1
        self.bytes += len(data)

    def json(self, path: Path, value: Any) -> None:
        self.raw(path, _compact(value))

    def shard(self, path: Path, pages: Iterable[tuple[int, dict[str, Any]]]) -> None:
        """Write one JSON object of pages by CIK, holding one page in memory at a time."""
        with path.open("wb") as file:
            size = file.write(b"{")
            for i, (cik, page) in enumerate(pages):
                size += file.write(b'%s"%d":' % (b"," if i else b"", cik) + _compact(page))
            size += file.write(b"}")
        self.files += 1
        self.bytes += size


def _compact(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


def shard_of(cik: int) -> int:
    """The number of the file in data/e/ that holds this entity's page."""
    return cik % SHARDS


def export_site(
    conn: sqlite3.Connection,
    out_dir: Path,
    progress: Callable[[int, int], None] | None = None,
    site_url: str | None = None,
    max_feeds: int = rss.DEFAULT_FEEDS,
) -> ExportResult:
    """Write index.html, app.js, style.css and data/ (meta, search index, feed, entity pages).

    With `site_url`, the site's public address, also write RSS feeds for at most `max_feeds`
    entities.
    """
    base = rss.site_base(site_url) if site_url is not None else None
    out_dir = Path(out_dir)
    data_dir = out_dir / "data"
    (data_dir / "e").mkdir(parents=True, exist_ok=True)
    writer = _Writer()
    app = files("edgar_graph") / "site"
    for name in APP_FILES:
        writer.raw(out_dir / name, (app / name).read_bytes())

    generated = datetime.now(UTC).isoformat(timespec="seconds")
    meta = {
        "generated": generated,
        "shards": SHARDS,  # app.js needs it to find an entity's file
        **store.stats(conn),
        "formd": formd.stats(conn),
        "events": events.stats(conn),
        "financials": financials.stats(conn),
        "auditors": auditors.stats(conn),
        "outside": outside.stats(conn),
        "form144": form144.stats(conn),
    }
    writer.json(data_dir / "meta.json", meta)
    writer.json(data_dir / "codes.json", codes.as_json())

    entities = store.all_entities(conn)
    activity = store.activity(conn)
    check = store.PriceCheck(conn)
    index = [[*ref(e), activity.get(e.cik, 0)] for e in entities]
    index.sort(key=lambda row: (-row[4], row[1]))  # busiest first, so search shows them first
    writer.json(data_dir / "search.json", index)
    writer.json(data_dir / "former.json", companies.former_index(conn))
    writer.json(
        data_dir / "feed.json",
        {
            "purchases": [
                trade_json(t, check) for t in store.largest_trades(conn, "P", FEED_SIZE, check)
            ],
            "sales": [
                trade_json(t, check) for t in store.largest_trades(conn, "S", FEED_SIZE, check)
            ],
            "directors": [
                {"person": ref(person), "companies": [ref(c) for c in companies]}
                for person, companies in store.top_directors(conn, FEED_SIZE)
            ],
        },
    )
    feeds = rss.write_feeds(conn, out_dir, base, max_feeds, check, writer.raw)
    done = 0

    def pages(group: Iterable[store.Entity]) -> Iterator[tuple[int, dict[str, Any]]]:
        nonlocal done
        for entity in group:
            content = entity_json(conn, entity, check)
            if entity.cik in feeds:
                content["feed"] = rss.path_of(entity.cik)
            yield entity.cik, content
            done += 1
            if progress and (done % 5000 == 0 or done == len(entities)):
                progress(done, len(entities))

    current = set()
    entities.sort(key=lambda entity: (shard_of(entity.cik), entity.cik))
    for shard, group in groupby(entities, key=lambda entity: shard_of(entity.cik)):
        current.add(f"{shard}.json")
        writer.shard(data_dir / "e" / f"{shard}.json", pages(group))
    # A re-export must not leave files whose entities are no longer in the graph.
    for page in (data_dir / "e").glob("*.json"):
        if page.stem.isdigit() and page.name not in current:
            page.unlink()
    return ExportResult(out_dir, len(entities), writer.files, writer.bytes, len(feeds))
