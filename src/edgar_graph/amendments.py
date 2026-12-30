"""Match amended trades to the rows they restate.

An amendment (a form ending in /A) names the date its original was filed. The filing it amends is
the one by a shared filer, about the same company, on the same form and with that filing date. The
reported period isn't compared, because amendments correct it too. Rows of the two filings are then
paired one to one. A missed pair shows a trade twice, while a wrong one hides a valid trade from the
largest-trade lists, so anything uncertain is left unpaired and only the filing is noted as amended.
"""

import sqlite3
from collections import defaultdict
from collections.abc import Callable, Hashable, Iterable
from dataclasses import dataclass, field
from itertools import groupby

FIELDS = ("date", "code", "shares", "price", "ownership")


@dataclass(frozen=True)
class Row:
    accession: str
    derivative: int
    seq: int
    security: str | None
    date: str | None
    code: str | None
    shares: float | None
    price: float | None
    acq_disp: str | None
    after: float | None
    ownership: str | None

    @property
    def key(self) -> tuple[str, int, int]:
        return (self.accession, self.derivative, self.seq)

    @property
    def group(self) -> tuple[int, str]:
        """Only rows of one table and security title are ever paired."""
        words = "".join(c if c.isalnum() else " " for c in (self.security or "").casefold())
        return (self.derivative, " ".join(words.split()))

    @property
    def before(self) -> float | None:
        """Shares owned before the trade, when the row says enough to tell."""
        if self.shares is None or self.after is None or self.acq_disp not in ("A", "D"):
            return None
        change = self.shares if self.acq_disp == "A" else -self.shares
        return round(self.after - change, 2)


@dataclass(frozen=True)
class Matches:
    trades: dict[tuple[str, int, int], str]  # row -> the latest amendment that restates it
    filings: dict[str, str]  # filing -> its latest amendment


@dataclass
class _Filing:
    accession: str
    form: str
    filed: str
    original_filed: str | None
    owners: set[int] = field(default_factory=set)

    @property
    def amendment(self) -> bool:
        return self.form.endswith("/A")

    @property
    def order(self) -> tuple[str, bool, str]:
        return (self.filed, self.amendment, self.accession)


def pair_rows(
    earlier: Iterable[Row], amended: Iterable[Row], *, dated: bool = True
) -> list[tuple[Row, Row]]:
    """(earlier row, amended row) for each row the amendment appears to restate, one to one.

    First come rows repeated unchanged, then rows with one field corrected, then a lone row with
    both shares and price corrected. Without the original's filing date (dated=False) the filings
    may be unrelated, so a changed date, code or ownership isn't accepted.
    """
    old, new = list(earlier), list(amended)
    pairs: list[tuple[Row, Row]] = []

    def take(found: list[tuple[Row, Row]]) -> None:
        pairs.extend(found)
        used = {row.key for pair in found for row in pair}
        old[:] = [row for row in old if row.key not in used]
        new[:] = [row for row in new if row.key not in used]

    def comparable(row: Row) -> bool:
        return None not in (row.date, row.code, row.shares)

    def unchanged(row: Row) -> tuple:
        return (row.group, *(getattr(row, name) for name in FIELDS))

    take(
        _repeated(
            filter(comparable, old), filter(comparable, new), lambda r: (*unchanged(r), r.after)
        )
    )
    additions = _additions(old, new)
    take(
        _repeated(
            filter(comparable, old),
            (row for row in new if comparable(row) and row.key not in additions),
            unchanged,
        )
    )
    # An unchanged row that couldn't be settled isn't evidence of a correction to another row.
    settled = {unchanged(row) for row in old} & {unchanged(row) for row in new}
    old = [row for row in old if unchanged(row) not in settled]
    new = [row for row in new if unchanged(row) not in settled]

    allowed = set(FIELDS) if dated else {"shares", "price"}
    lone = len(old) == len(new) == 1
    # In a full restatement, the one row that isn't repeated took the place of the one left over.
    one_filing = len({row.accession for row in [*old, *(a for a, _ in pairs)]}) == 1
    replaces = lone and bool(pairs) and one_filing and new[0].key not in additions

    def corrected(a: Row, b: Row) -> bool:
        changed = {name for name in FIELDS if getattr(a, name) != getattr(b, name)}
        if a.group != b.group or not changed <= allowed:
            return False
        if len(changed) != 1 and not (lone and changed == {"shares", "price"}):
            return False
        return replaces or _same_position(a, b, changed)

    candidates = [(a, b) for a in old for b in new if corrected(a, b)]
    take(
        [
            (a, b)
            for a, b in candidates
            if sum(a is other for other, _ in candidates) == 1
            and sum(b is other for _, other in candidates) == 1
        ]
    )
    return pairs


def _repeated(
    old: Iterable[Row], new: Iterable[Row], key: Callable[[Row], Hashable]
) -> list[tuple[Row, Row]]:
    """Pair equal rows in order. If the amendment has fewer copies, it is unclear which it means."""
    groups: dict[Hashable, tuple[list[Row], list[Row]]] = defaultdict(lambda: ([], []))
    for side, rows in enumerate((old, new)):
        for row in rows:
            groups[key(row)][side].append(row)
    return [
        pair for a, b in groups.values() if len(a) <= len(b) for pair in zip(a, b, strict=False)
    ]


def _additions(old: list[Row], new: list[Row]) -> set[tuple[str, int, int]]:
    """Amended rows whose share balance runs on from, or into, the original's rows.

    That is what trades missing from the original look like, not corrections of it. A row that
    runs on from such an addition is one too.
    """
    found: set[tuple[str, int, int]] = set()
    reached = list(old)
    while reached:
        reached = [
            row
            for row in new
            if row.key not in found and any(_adjoin(row, other) for other in reached)
        ]
        found.update(row.key for row in reached)
    return found


def _adjoin(a: Row, b: Row) -> bool:
    if a.before is None or b.before is None:
        return False
    if (a.group, a.ownership) != (b.group, b.ownership):
        return False
    return a.before == b.after or a.after == b.before


def _same_position(a: Row, b: Row, changed: set[str]) -> bool:
    """Whether both rows start from the same share balance, so they can't both be valid.

    A balance that is 0 on one side says nothing for a derivative or an indirect holding: every
    new grant starts from 0, and two trusts can each sell all they own. If only the code changed,
    everything else is equal, which is enough.
    """
    if a.before is None or b.before is None or a.after is None or b.after is None:
        return False
    if a.before != b.before:
        return False
    if changed == {"code"} and a.after == b.after:
        return True
    distinct = a.derivative == 0 and a.ownership == b.ownership == "D"
    return distinct or min(a.before, a.after, b.before, b.after) > 0


def find(conn: sqlite3.Connection) -> Matches:
    """Match every amendment in the graph, oldest first, so the latest one wins."""
    matches = Matches({}, {})
    rows = conn.execute(
        """SELECT f.issuer_cik, rtrim(f.form, '/A') AS family, f.accession, f.form, f.filed,
                  f.original_filed, r.owner_cik
             FROM filing f JOIN role r ON r.accession = f.accession
            WHERE f.issuer_cik IN (SELECT issuer_cik FROM filing WHERE form LIKE '%/A')
            ORDER BY f.issuer_cik, family"""
    )
    for _, group in groupby(rows, key=lambda row: (row[0], row[1])):
        filings: dict[str, _Filing] = {}
        for row in group:
            filing = filings.setdefault(row[2], _Filing(row[2], row[3], row[4], row[5]))
            filing.owners.add(row[6])
        if any(filing.amendment for filing in filings.values()):
            _match_group(conn, sorted(filings.values(), key=lambda f: f.order), matches)
    return matches


def _match_group(conn: sqlite3.Connection, filings: list[_Filing], matches: Matches) -> None:
    """Match the amendments among one company's filings on one form, given oldest first."""
    root: dict[str, str] = {}  # amendment -> the filing its chain of amendments starts from
    known: set[str] = set()  # chains whose starting filing was found, not guessed
    cache: dict[str, list[Row]] = {}

    def trades(filing: _Filing) -> list[Row]:
        if filing.accession not in cache:
            cache[filing.accession] = _rows(conn, filing.accession)
        return cache[filing.accession]

    def mark(filing: _Filing, earlier: list[Row], dated: bool = True) -> None:
        for old, _ in pair_rows(earlier, trades(filing), dated=dated):
            matches.trades[old.key] = filing.accession

    for position, filing in enumerate(filings):
        if not filing.amendment:
            continue
        related = [f for f in filings[:position] if f.owners & filing.owners]
        if filing.original_filed is None:  # loaded before the date was stored, or left blank
            for other in related:
                mark(filing, trades(other), dated=False)
            continue
        same_day = [f for f in related if f.filed == filing.original_filed]
        # The named date can be the first filing's, or an earlier amendment's.
        originals = [f for f in same_day if not f.amendment] or same_day
        if len(originals) > 1:
            # One of them was amended, but not which: a row counts only if it fits just one.
            mark(filing, [row for original in originals for row in trades(original)])
            continue
        if originals:
            start = root.get(originals[0].accession, originals[0].accession)
            known.add(start)
        else:  # not loaded, but earlier amendments of it may be
            starts = {
                root[f.accession]
                for f in related
                if f.original_filed == filing.original_filed and f.accession in root
            }
            if len(starts) > 1:
                continue
            start = starts.pop() if starts else filing.accession
        root[filing.accession] = start
        for other in filings[:position]:
            if start in (other.accession, root.get(other.accession)):
                mark(filing, trades(other))
                if start in known:
                    matches.filings[other.accession] = filing.accession


def _rows(conn: sqlite3.Connection, accession: str) -> list[Row]:
    return [
        Row(*row)
        for row in conn.execute(
            """SELECT accession, derivative, seq, security, date, code, shares, price, acq_disp,
                      shares_after, ownership
                 FROM txn WHERE accession = ? ORDER BY derivative, seq""",
            (accession,),
        )
    ]
