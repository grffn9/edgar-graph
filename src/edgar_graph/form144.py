"""Form 144: notices of proposed sales, loaded by the daily top-up.

A notice says a holder plans to sell. It is not a sale: the shares may never be sold, and an
unsold notice doesn't have to be amended. So notices live in their own tables, nothing here feeds
`role`, `link` or `txn`, and they are never matched to Form 4 trades or added to them.

The seller is the CIK the notice was filed under and the company is the CIK it names. A notice
without both is skipped, never matched by name. Only what Notice and Line below hold is read out
of the XML. Addresses, phone numbers, emails, brokers, signatures and remarks are never read.

docs/form-144.md lists the sources for the XML layout and what hasn't been checked.
"""

import math
import re
import sqlite3
import xml.etree.ElementTree as ET
from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from typing import Any

from edgar_graph import names, store

FORMS = frozenset({"144", "144/A"})
NOTICES_PER_ENTITY = 100
_XML = re.compile(
    r"<(?:[\w.-]+:)?edgarSubmission[\s>].*?</(?:[\w.-]+:)?edgarSubmission\s*>", re.DOTALL
)
_ACCESSION = re.compile(r"(\d{10})-?(\d{2})-?(\d{6})")
_PLACEHOLDER = "1933-01-01"  # filers enter 01/01/1933 where the form wants a date and has none

INSERT_NOTICE = """
INSERT OR REPLACE INTO form144_notice
    (accession, form, filed, issuer_cik, seller_cik, account, amends, plan_dates)
VALUES (?, ?, ?, ?, ?, ?, ?, ?)
"""
INSERT_LINE = """
INSERT OR REPLACE INTO form144_line (accession, seq, security, units, value, sale_date)
VALUES (?, ?, ?, ?, ?, ?)
"""
# The names in a notice are typed by whoever filed it, and the account can be a trust filed under
# its trustee's CIK. They only name entities the graph doesn't have yet, and with a blank
# name_seen, so the first Form 3, 4 or 5 to name the entity replaces them.
INSERT_ENTITY = """
INSERT INTO entity (cik, name, display, kind, ticker, name_seen) VALUES (?, ?, ?, ?, NULL, '')
ON CONFLICT (cik) DO NOTHING
"""


class NoticeError(ValueError):
    """One notice that can't be read. It is skipped and recorded; the rest still load."""


@dataclass
class Rows:
    """Parsed rows for any number of notices."""

    notices: dict[str, tuple] = field(default_factory=dict)
    lines: list[tuple] = field(default_factory=list)
    entities: dict[int, tuple] = field(default_factory=dict)


@dataclass(frozen=True)
class Line:
    """One class of stock on a notice. The value is the filer's estimate."""

    security: str | None
    units: float | None
    value: float | None
    sale_date: str | None  # approximate, as the filer planned it


@dataclass(frozen=True)
class Notice:
    accession: str
    form: str
    filed: str
    issuer: store.Entity
    seller: store.Entity
    account: str | None  # whose shares they are, when it says more than the seller's name
    amends: str | None  # the notice an amendment says it amends
    plan_dates: tuple[str, ...]
    lines: tuple[Line, ...]
    replaced_by: str | None = None  # the latest amendment of this notice
    replaced_on: str | None = None  # when that amendment was filed
    repeats: str | None = None  # an earlier notice with exactly the same contents

    @property
    def current(self) -> bool:
        return self.replaced_by is None and self.repeats is None


# ---------- parsing ----------


def add_notice(rows: Rows, submission: str, accession: str, filed: str) -> None:
    """Parse one full submission's Form 144 XML and add its rows. Raises NoticeError."""
    match = _XML.search(submission)
    if not match:
        raise NoticeError("no Form 144 XML")
    if "<!DOCTYPE" in match.group(0) or "<!ENTITY" in match.group(0):
        raise NoticeError("declares XML entities")
    try:
        root = ET.fromstring(match.group(0))
    except ET.ParseError as err:
        raise NoticeError("malformed XML") from err
    form = _text(root, "headerData//submissionType")
    if form not in FORMS:
        raise NoticeError(f"unexpected document type {form[:20]!r}")
    sellers = {
        int(cik)
        for filer in root.findall(_any("headerData/filerInfo/filer"))
        if _is_cik(cik := _text(filer, "filerCredentials/cik"))
    }
    issuer = _text(root, "formData/issuerInfo/issuerCik")
    if not sellers:
        raise NoticeError("no seller CIK")
    if len(sellers) > 1:
        raise NoticeError("more than one seller CIK")
    if not _is_cik(issuer):
        raise NoticeError("no issuer CIK")
    seller_cik, issuer_cik = sellers.pop(), int(issuer)
    if seller_cik == issuer_cik:  # filed under the company's CIK, so the seller has none
        raise NoticeError("seller CIK is the company's own")
    lines = [
        (
            accession,
            seq,
            _text(line, "securitiesClassTitle") or None,
            _number(_text(line, "noOfUnitsSold")),
            _number(_text(line, "aggregateMarketValue")),
            _date(_text(line, "approxSaleDate")),
        )
        for seq, line in enumerate(root.findall(_any("formData/securitiesInformation")), start=1)
    ]
    if not lines:
        raise NoticeError("no securities listed")

    info = "formData/issuerInfo/"
    account = _text(root, info + "nameOfPersonForWhoseAccountTheSecuritiesAreToBeSold")
    plans = {
        day
        for node in root.findall(_any("formData/noticeSignature//planAdoptionDate"))
        if (day := _date(node.text or ""))
    }
    rows.notices[accession] = (
        accession,
        form,
        filed,
        issuer_cik,
        seller_cik,
        account or None,
        _accession(_text(root, "headerData//previousAccessionNumber")) if form == "144/A" else None,
        " ".join(sorted(plans)) or None,
    )
    rows.lines.extend(lines)
    company = _text(root, info + "issuerName") or f"CIK {issuer_cik}"
    rows.entities[issuer_cik] = _entity(issuer_cik, company, "company")
    holder = account or f"CIK {seller_cik}"
    kind = "organization" if account and names.is_organization(account) else "person"
    rows.entities.setdefault(seller_cik, _entity(seller_cik, holder, kind))


def _entity(cik: int, name: str, kind: str) -> tuple:
    # A notice doesn't say which part of a person's name is the surname, so it is shown as filed
    # and not turned around the way names.display_name turns names on Forms 3, 4 and 5.
    display = name if kind == "person" else names.display_name(name, kind)
    return (cik, name, display, kind)


def _any(path: str) -> str:
    """'a/b' -> '{*}a/{*}b': match by local name, whatever the namespace."""
    return "/".join(f"{{*}}{step}" if step else step for step in path.split("/"))


def _text(node: ET.Element, path: str) -> str:
    found = node.find(_any(path))
    return " ".join((found.text or "").split()) if found is not None else ""


def _date(text: str) -> str | None:
    """Notices write 10/01/2026. ISO dates are accepted too."""
    for fmt in ("%m/%d/%Y", "%Y-%m-%d"):
        try:
            day = datetime.strptime(text.strip()[:10], fmt).date().isoformat()
        except ValueError:
            continue
        return None if day == _PLACEHOLDER else day
    return None


def _number(text: str) -> float | None:
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) and 0 <= value < 1e15 else None


def _is_cik(text: str) -> bool:
    return text.isascii() and text.isdigit() and 0 < int(text) <= 9_999_999_999


def _accession(text: str) -> str | None:
    match = _ACCESSION.fullmatch(text)
    return "-".join(match.groups()) if match else None


# ---------- storing ----------


def insert_rows(conn: sqlite3.Connection, rows: Rows) -> None:
    """Write parsed notices (call inside a transaction, after any Forms 3, 4 and 5)."""
    conn.executemany("DELETE FROM form144_line WHERE accession = ?", [(a,) for a in rows.notices])
    conn.executemany(INSERT_ENTITY, rows.entities.values())
    conn.executemany(INSERT_NOTICE, rows.notices.values())
    conn.executemany(INSERT_LINE, rows.lines)


def finish_day(conn: sqlite3.Connection, day: str, skipped: list[tuple], complete: bool) -> None:
    """Record a day's unreadable notices, and that it is done if every notice was fetched."""
    conn.execute("DELETE FROM form144_skipped WHERE day = ?", (day,))
    conn.executemany("INSERT OR REPLACE INTO form144_skipped VALUES (?, ?, ?)", skipped)
    if complete:
        conn.execute("INSERT OR REPLACE INTO form144_day VALUES (?)", (day,))


def loaded_days(conn: sqlite3.Connection) -> set[str]:
    return {row[0] for row in conn.execute("SELECT day FROM form144_day")}


def resume_day(conn: sqlite3.Connection, start: date | None, earliest: date) -> date | None:
    """Move a top-up's start back to where the notices stop, unless that is before `earliest`.

    A quarterly data set moves the start past its quarter, but has no Form 144.
    """
    last = conn.execute("SELECT MAX(day) FROM form144_day").fetchone()[0]
    if start is None or last is None:
        return start
    resume = date.fromisoformat(last) + timedelta(days=1)
    return resume if earliest <= resume < start else start


# ---------- queries ----------


def notices(
    conn: sqlite3.Connection, cik: int, limit: int | None = NOTICES_PER_ENTITY
) -> tuple[list[Notice], int]:
    """Notices about this company or filed by this seller: (latest first, total as filed)."""
    lines: dict[str, list[Line]] = defaultdict(list)
    where = "n.issuer_cik = :cik OR n.seller_cik = :cik"
    for row in conn.execute(
        f"""SELECT l.* FROM form144_line l JOIN form144_notice n ON n.accession = l.accession
             WHERE {where} ORDER BY l.accession, l.seq""",
        {"cik": cik},
    ):
        line = Line(row["security"], row["units"], row["value"], row["sale_date"])
        lines[row["accession"]].append(line)
    found = []
    for row in conn.execute(
        f"""SELECT n.*, i.name AS i_name, i.display AS i_display, i.kind AS i_kind,
                   i.ticker AS i_ticker, s.name AS s_name, s.display AS s_display,
                   s.kind AS s_kind, s.ticker AS s_ticker
              FROM form144_notice n JOIN entity i ON i.cik = n.issuer_cik
              JOIN entity s ON s.cik = n.seller_cik
             WHERE {where} ORDER BY n.filed DESC, n.accession DESC""",
        {"cik": cik},
    ):
        issuer, seller = (
            store.Entity(row[f"{side}_cik"], *(row[f"{side[0]}_{part}"] for part in _PARTS))
            for side in ("issuer", "seller")
        )
        account = row["account"]
        found.append(
            Notice(
                accession=row["accession"],
                form=row["form"],
                filed=row["filed"],
                issuer=issuer,
                seller=seller,
                account=account if _words(account or "") - _words(seller.name) else None,
                amends=row["amends"],
                plan_dates=tuple((row["plan_dates"] or "").split()),
                lines=tuple(lines[row["accession"]]),
            )
        )
    return _mark(found)[:limit], len(found)


_PARTS = ("name", "display", "kind", "ticker")


def _words(name: str) -> set[str]:
    """A name's words without initials, so 'Jane Doe' adds nothing to 'DOE JANE A'."""
    return {word for word in re.findall(r"\w+", name.lower()) if len(word) > 1}


def _mark(found: list[Notice]) -> list[Notice]:
    """Mark notices that a later amendment replaces or that repeat an earlier one exactly.

    An amendment is tied to a notice only by the accession number it names, and only when seller
    and company are the same. One that names nothing, or something else, stands on its own.
    """
    parties = {n.accession: (n.issuer.cik, n.seller.cik) for n in found}
    parent: dict[tuple, tuple] = {}

    def root(key: tuple) -> tuple:
        while (above := parent.get(key, key)) != key:
            key = above
        return key

    named = set()
    for notice in found:
        # Keyed by parties, so amendments of one original that isn't loaded still meet.
        party = parties[notice.accession]
        if notice.amends and notice.amends != notice.accession:
            named.add((party, notice.amends))
            parent[root((party, notice.accession))] = root((party, notice.amends))
    chains: dict[tuple, list[Notice]] = defaultdict(list)
    for notice in found:
        chains[root((parties[notice.accession], notice.accession))].append(notice)
    replaced: dict[str, str] = {}
    for chain in chains.values():
        # One day's accession numbers don't give the order, so prefer one nobody amends.
        last = [n for n in chain if (parties[n.accession], n.accession) not in named] or chain
        latest = max(last, key=lambda n: (n.filed, n.accession)).accession
        replaced.update({n.accession: latest for n in chain if n.accession != latest})

    first: dict[tuple, str] = {}
    repeats: dict[str, str] = {}
    for n in sorted(found, key=lambda n: (n.filed, n.accession)):
        same = (parties[n.accession], n.form, n.amends, n.account, n.plan_dates, n.lines)
        original = first.setdefault(same, n.accession)
        if original != n.accession and n.accession not in replaced:
            repeats[n.accession] = original
    filed = {n.accession: n.filed for n in found}
    return [
        replace(
            n,
            replaced_by=replaced.get(n.accession),
            replaced_on=filed.get(replaced.get(n.accession, "")),
            repeats=repeats.get(n.accession),
        )
        for n in found
    ]


def stats(conn: sqlite3.Connection) -> dict[str, Any]:
    days, first, last = conn.execute(
        "SELECT COUNT(*), MIN(day), MAX(day) FROM form144_day"
    ).fetchone()
    return {
        "notices": conn.execute("SELECT COUNT(*) FROM form144_notice").fetchone()[0],
        "skipped": conn.execute("SELECT COUNT(*) FROM form144_skipped").fetchone()[0],
        "days": days,
        "first": first,
        "last": last,
    }


def page_json(conn: sqlite3.Connection, cik: int) -> dict[str, Any]:
    """What an entity's page shows. Empty for the many entities without a notice."""
    shown, total = notices(conn, cik)
    if not total:
        return {}
    return {"notices": [_json(notice) for notice in shown], "notices_total": total}


def _json(notice: Notice) -> dict[str, Any]:
    def side(entity: store.Entity) -> list[Any]:
        return [entity.cik, entity.display, entity.kind, entity.ticker]

    out: dict[str, Any] = {
        "acc": notice.accession,
        "form": notice.form,
        "filed": notice.filed,
        "url": store.filing_url(notice.issuer.cik, notice.accession),
        "issuer": side(notice.issuer),
        "seller": side(notice.seller),
        "account": notice.account,
        "plans": list(notice.plan_dates),
        "lines": [
            {"security": x.security, "units": x.units, "value": x.value, "date": x.sale_date}
            for x in notice.lines
        ],
    }
    for key, other in (("by", notice.replaced_by), ("repeats", notice.repeats)):
        if other:
            out[key] = other
            out[f"{key}_url"] = store.filing_url(notice.issuer.cik, other)
    if notice.replaced_on:
        out["by_filed"] = notice.replaced_on
    return out
