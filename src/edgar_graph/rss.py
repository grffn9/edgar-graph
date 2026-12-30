"""Optional RSS feeds: recent filings for the entities with the most of them.

A feed needs absolute links and every feed is one more file for the host, so feeds are only
written when the export is given the site's address, and only for a limited number of entities.
The output depends on the data alone, so exporting the same data twice gives the same bytes.
"""

import html
import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from email.utils import format_datetime
from pathlib import Path
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET

from edgar_graph import codes, store

DEFAULT_FEEDS = 500
FILINGS_PER_FEED = 30
TRADES_PER_ITEM = 10
RECENT_DAYS = 90
FOLDER = "feeds"
ATOM = "http://www.w3.org/2005/Atom"

# Everything outside XML 1.0's Char production. A parser rejects the whole feed over one of these.
_NOT_XML = re.compile("[^\t\n\r\u0020-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")

_BUSIEST = """
SELECT cik FROM (
    SELECT issuer_cik AS cik, accession, filed FROM filing
    UNION
    SELECT r.owner_cik, f.accession, f.filed FROM role r JOIN filing f ON f.accession = r.accession)
 GROUP BY cik
 ORDER BY SUM(filed > (SELECT date(MAX(filed), ?) FROM filing)) DESC, MAX(filed) DESC, cik
 LIMIT ?
"""
_RECENT = """
SELECT accession, form, filed, issuer_cik FROM filing
 WHERE accession IN (SELECT accession FROM filing WHERE issuer_cik = :cik
                     UNION SELECT accession FROM role WHERE owner_cik = :cik)
 ORDER BY filed DESC, accession DESC LIMIT :limit
"""
_OWNERS = """
SELECT e.display FROM role r JOIN entity e ON e.cik = r.owner_cik
 WHERE r.accession = ? ORDER BY e.display, e.cik
"""


@dataclass(frozen=True)
class Item:
    accession: str
    form: str
    filed: str
    url: str
    title: str
    lines: tuple[str, ...]

    @property
    def amended(self) -> bool:
        return self.form.endswith("/A")


def site_base(url: str) -> str:
    """The public site's address, checked and ending in a slash."""
    text = url.strip()
    try:
        parts = urlsplit(text)
        valid = parts.scheme in ("http", "https") and bool(parts.hostname)
    except ValueError:
        valid = False
    if not valid or "@" in parts.netloc or re.search(r"[\s?#]", text):
        raise ValueError(
            f"'{url}' is not a site address. Use the full address the site is published at, "
            "e.g. https://example.org/insiders/"
        )
    return text.rstrip("/") + "/"


def busiest(conn: sqlite3.Connection, limit: int) -> list[int]:
    """CIKs with the most filings in the last RECENT_DAYS of the loaded data, busiest first."""
    return [row[0] for row in conn.execute(_BUSIEST, (f"-{RECENT_DAYS} days", limit))]


def recent_filings(
    conn: sqlite3.Connection, entity: store.Entity, check: store.PriceCheck
) -> list[Item]:
    """The newest filings about this company or by this insider, latest first."""
    rows = conn.execute(_RECENT, {"cik": entity.cik, "limit": FILINGS_PER_FEED}).fetchall()
    trades = store.filing_trades(conn, [row["accession"] for row in rows])
    items = []
    for row in rows:
        issuer = store.get_entity(conn, row["issuer_cik"])
        assert issuer is not None  # filing.issuer_cik always has an entity row
        owners = [owner["display"] for owner in conn.execute(_OWNERS, (row["accession"],))]
        form = f"Form {row['form']}" + (" (amendment)" if row["form"].endswith("/A") else "")
        by = owners[0] if owners else "unknown filer"
        if len(owners) > 1:
            by += f" and {len(owners) - 1} more"
        found = trades.get(row["accession"], [])
        lines = [_trade_line(trade, check) for trade in found[:TRADES_PER_ITEM]]
        if len(found) > TRADES_PER_ITEM:
            lines.append(f"{len(found) - TRADES_PER_ITEM} more in the filing.")
        items.append(
            Item(
                accession=row["accession"],
                form=row["form"],
                filed=row["filed"],
                url=store.filing_url(issuer.cik, row["accession"]),
                title=f"{form}: {issuer.label()}, reported by {by}",
                lines=tuple(lines) or ("No transactions reported in this filing.",),
            )
        )
    return items


def render(entity: store.Entity, items: list[Item], base: str) -> bytes:
    """One RSS 2.0 document. `base` is the site's address as returned by `site_base`."""
    ET.register_namespace("atom", ATOM)
    root = ET.Element("rss", version="2.0")
    channel = ET.SubElement(root, "channel")
    _add(channel, "title", _title(f"{entity.label()}: insider filings"))
    _add(channel, "link", f"{base}#/e/{entity.cik}")
    _add(
        channel,
        "description",
        _html(
            f"Latest SEC Forms 3, 4 and 5 involving {entity.label()}, as filed. "
            "Not investment advice."
        ),
    )
    _add(channel, "language", "en-us")
    if items:
        _add(channel, "pubDate", _rfc822(items[0].filed))
    _add(channel, "ttl", "1440")  # minutes; the SEC's data arrives daily at most
    self_url = f"{base}{path_of(entity.cik)}"
    link = {"href": self_url, "rel": "self", "type": "application/rss+xml"}
    ET.SubElement(channel, f"{{{ATOM}}}link", link)
    for item in items:
        node = ET.SubElement(channel, "item")
        _add(node, "title", _title(item.title))
        _add(node, "link", item.url)
        _add(node, "guid", item.accession).set("isPermaLink", "false")
        _add(node, "pubDate", _rfc822(item.filed))
        _add(node, "category", f"Form {item.form}")
        if item.amended:
            _add(node, "category", "amendment")
        _add(node, "description", "<br>".join(_html(line) for line in item.lines))
    ET.indent(root)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True) + b"\n"


def path_of(cik: int) -> str:
    """Where an entity's feed is, relative to the site's root."""
    return f"{FOLDER}/{cik}.xml"


def write_feeds(
    conn: sqlite3.Connection,
    out_dir: Path,
    base: str | None,
    limit: int,
    check: store.PriceCheck,
    write: Callable[[Path, bytes], None],
) -> set[int]:
    """Write up to `limit` feeds, none without a `base`, and return the CIKs that got one.

    Feeds from an earlier export that this one doesn't write again are removed.
    """
    chosen = busiest(conn, limit) if base else []
    folder = out_dir / FOLDER
    written: set[int] = set()
    if base and chosen:
        folder.mkdir(parents=True, exist_ok=True)
        for cik in chosen:
            entity = store.get_entity(conn, cik)
            if entity is None:
                continue
            write(out_dir / path_of(cik), render(entity, recent_filings(conn, entity, check), base))
            written.add(cik)
    current = {f"{cik}.xml" for cik in written}
    for old in folder.glob("*.xml"):
        if old.stem.isdigit() and old.name not in current:
            old.unlink()
    return written


def _trade_line(trade: store.Trade, check: store.PriceCheck) -> str:
    text = f"{trade.date or 'No date'}: {codes.label(trade.code)}"
    direction = {"A": "acquired ", "D": "disposed of "}.get(trade.acq_disp or "", "")
    if trade.shares is not None:
        text += f", {direction}{_number(trade.shares)}"
    if trade.security:
        text += f" ({trade.security})"
    if trade.price:
        text += f" at ${_number(trade.price, 2)}"
    if trade.plan_10b5_1 == 1:
        text += ", 10b5-1 plan"
    if check.status(trade) == "unusual":
        text += ", unusual price, check the filing"
    if trade.superseded_by:
        text += ", possibly restated by a later amendment"
    elif trade.filing_amended_by:
        text += ", filing later amended"
    return text


def _number(value: float, decimals: int = 0) -> str:
    """Up to four decimals, and at least `decimals` of them."""
    whole, _, fraction = f"{value:,.4f}".partition(".")
    fraction = fraction.rstrip("0").ljust(decimals, "0")
    return f"{whole}.{fraction}" if fraction else whole


def _rfc822(filed: str) -> str:
    """Filings carry a date but no time. Noon UTC shows as that same date across the US."""
    return format_datetime(datetime.combine(date.fromisoformat(filed), time(12), UTC), usegmt=True)


def _clean(text: str) -> str:
    """One line of text without characters that XML can't hold."""
    return " ".join(_NOT_XML.sub(" ", text).split())


def _title(text: str) -> str:
    """Some readers show titles as HTML and some as text, so no markup may survive in either."""
    return _clean(text).replace("<", "‹").replace(">", "›")


def _html(text: str) -> str:
    """Readers show descriptions as HTML, so filed text is escaped here and again by the XML."""
    return html.escape(_clean(text), quote=False)


def _add(parent: ET.Element, tag: str, text: str) -> ET.Element:
    node = ET.SubElement(parent, tag)
    node.text = text
    return node
