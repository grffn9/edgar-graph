"""Count repeated and malformed filings in a loaded graph, without changing it.

Every case is counted from the graph as filed, amendments included. Rows the loader leaves out
(no readable accession number, filing date or company CIK) never reached it and aren't counted.
docs/data-quality.md says what each case means and what the site does with it today.
"""

import re
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from edgar_graph import store
from edgar_graph.codes import CODES
from edgar_graph.names import ticker_symbols

FIRST_POSSIBLE = "1934"  # insiders have reported trades since the Exchange Act of 1934
LATE_DAYS = 2 * 365
# Codes for which the same date, shares and price in two people's filings suggest one block.
# Grants, vesting and tax withholding are left out: a whole board often gets identical ones.
BLOCK_CODES = frozenset({"P", "S", "C", "J"})
_SYMBOL = re.compile(r"[A-Z]{1,5}([.-][A-Z]{1,2})?")

# Dollars by (transaction code, whether the price is out of line with other filers' prices).
Dollars = defaultdict[tuple[str, bool], float]


@dataclass(frozen=True)
class Filing:
    accession: str
    form: str
    filed: str
    period: str | None
    issuer: int
    ticker: str | None
    owners: frozenset[int]
    trades: tuple[store.Trade, ...]

    @property
    def amendment(self) -> bool:
        return self.form.endswith("/A")


@dataclass(frozen=True)
class Case:
    title: str
    count: int
    unit: str
    dollars: Dollars
    examples: tuple[str, ...]  # most dollars first


@dataclass(frozen=True)
class Report:
    quarters: tuple[str, ...]
    filings: int
    transactions: int
    dollars: Dollars
    cases: tuple[Case, ...]


def open_read_only(path: Path) -> sqlite3.Connection:
    """Open a graph so that SQLite itself refuses any write (store.connect can add tables)."""
    conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def measure(conn: sqlite3.Connection) -> Report:
    filings = _filings(conn)
    check = store.PriceCheck(conn)

    def dollars(trades: Iterable[store.Trade]) -> Dollars:
        """Dollar value of the purchases and sales that could count toward a total."""
        total: Dollars = defaultdict(float)
        for trade in trades:
            if trade.code in ("P", "S") and not trade.derivative and (trade.shares or 0) > 0:
                value = trade.value or 0
                if value > 0:
                    total[trade.code, check.status(trade) == "unusual"] += value
        return total

    trades = [trade for filing in filings for trade in filing.trades]
    return Report(
        quarters=tuple(row[0] for row in conn.execute("SELECT quarter FROM load_log ORDER BY 1")),
        filings=len(filings),
        transactions=len(trades),
        dollars=dollars(trades),
        cases=(
            *_repeats(filings, dollars),
            *_bad_trades(trades, dollars),
            *_bad_filings(filings, dollars),
        ),
    )


def describe(report: Report, examples: int = 3) -> Iterator[str]:
    """The report as lines of text."""
    yield (
        f"Checked {report.filings:,} filings and {report.transactions:,} transactions "
        f"({', '.join(report.quarters) or 'no full quarter'})"
    )
    for name, code in (("Purchases", "P"), ("Sales", "S")):
        plausible, unusual = report.dollars[code, False], report.dollars[code, True]
        yield f"{name}: ${plausible + unusual:,.0f}, or ${plausible:,.0f} without unusual prices"
    yield (
        "Shares of these totals below are for all prices, then without unusual ones. "
        "A filing can be in more than one case.\n"
    )
    for case in report.cases:
        yield f"{case.title}: {case.count:,} {case.unit}"
        if not case.count:
            continue
        parts = []
        for name, code in (("purchases", "P"), ("sales", "S")):
            plausible, unusual = case.dollars[code, False], case.dollars[code, True]
            total = report.dollars[code, False]
            every = _share(plausible + unusual, total + report.dollars[code, True])
            parts.append(f"{every} of {name} ({_share(plausible, total)})")
        yield f"  {', '.join(parts)}"
        for example in case.examples[:examples]:
            yield f"  {example}"


def _share(part: float, total: float) -> str:
    return f"{part / total if total else 0:.2%}"


def _filings(conn: sqlite3.Connection) -> list[Filing]:
    owners: dict[str, set[int]] = defaultdict(set)
    for accession, cik in conn.execute("SELECT accession, owner_cik FROM role"):
        owners[accession].add(cik)
    rows = conn.execute(
        """SELECT f.accession, f.form, f.filed, f.period, f.issuer_cik, e.ticker
             FROM filing f JOIN entity e ON e.cik = f.issuer_cik ORDER BY f.accession"""
    ).fetchall()
    trades = store.filing_trades(conn, [row["accession"] for row in rows])
    return [
        Filing(
            accession=row["accession"],
            form=row["form"],
            filed=row["filed"],
            period=row["period"],
            issuer=row["issuer_cik"],
            ticker=row["ticker"],
            owners=frozenset(owners[row["accession"]]),
            trades=tuple(trades.get(row["accession"], ())),
        )
        for row in rows
    ]


def _repeats(
    filings: list[Filing], dollars: Callable[[Iterable[store.Trade]], Dollars]
) -> Iterator[Case]:
    """Originals only: an amendment is meant to repeat the filing it corrects."""
    originals = [filing for filing in filings if not filing.amendment]
    with_trades = [filing for filing in originals if filing.trades]

    def whole(title: str, groups: Iterable[list[Filing]]) -> Case:
        found = []
        for group in groups:
            extra = dollars(trade for filing in group[1:] for trade in filing.trades)
            found.append((extra, " = ".join(filing.accession for filing in group)))
        return _case(title, "extra filings", found, sum(len(group) - 1 for group in groups))

    def content(filing: Filing) -> frozenset:
        return frozenset(Counter(map(_row, filing.trades)).items())

    twice = _groups(with_trades, lambda f: (f.issuer, f.owners, content(f)))
    yield whole("Filing sent more than once (same filers, same trades)", twice)
    empty = [filing for filing in originals if not filing.trades and filing.period]
    yield whole(
        "Filing without trades sent more than once (same form, filers and period; "
        "holdings aren't loaded, so not compared)",
        _groups(empty, lambda f: (f.form, f.issuer, f.owners, f.period)),
    )

    # From here on, one filing stands for each group already counted.
    repeated = {filing.accession for group in twice for filing in group[1:]}
    kept = [filing for filing in with_trades if filing.accession not in repeated]
    yield _shared_trades(
        "Trade repeated in another filing by the same filers",
        ((f, t) for f in kept for t in f.trades if t.date and t.shares),
        lambda f, t: (f.issuer, f.owners, _row(t)),
        dollars,
    )
    split = _groups(
        [f for f in kept if any(map(_is_block, f.trades))], lambda f: (f.issuer, content(f))
    )
    yield whole("Joint filers split across filings (same trades, different filers)", split)
    repeated = {filing.accession for group in split for filing in group[1:]}
    yield _shared_trades(
        "Trade also reported by other filers, such as a fund and its manager",
        ((f, t) for f in kept if f.accession not in repeated for t in f.trades if _is_block(t)),
        lambda f, t: (f.issuer, t.derivative, t.date, t.code, t.shares, t.price),
        dollars,
        other_filers=True,
    )


def _row(trade: store.Trade) -> tuple:
    return (
        trade.derivative,
        trade.security,
        trade.date,
        trade.code,
        trade.shares,
        trade.price,
        trade.acq_disp,
        trade.shares_after,
        trade.ownership,
    )


def _is_block(trade: store.Trade) -> bool:
    return trade.code in BLOCK_CODES and bool(trade.date and trade.shares)


def _groups(filings: list[Filing], key: Callable[[Filing], tuple]) -> list[list[Filing]]:
    groups: dict[tuple, list[Filing]] = defaultdict(list)
    for filing in filings:
        groups[key(filing)].append(filing)
    return [group for group in groups.values() if len(group) > 1]


def _shared_trades(
    title: str,
    trades: Iterable[tuple[Filing, store.Trade]],
    key: Callable[[Filing, store.Trade], tuple],
    dollars: Callable[[Iterable[store.Trade]], Dollars],
    other_filers: bool = False,
) -> Case:
    groups: dict[tuple, dict[str, list[store.Trade]]] = defaultdict(lambda: defaultdict(list))
    filers: dict[tuple, set[frozenset[int]]] = defaultdict(set)
    for filing, trade in trades:
        groups[key(filing, trade)][filing.accession].append(trade)
        filers[key(filing, trade)].add(filing.owners)
    found = []
    count = 0
    for same, by_filing in groups.items():
        if len(by_filing) < 2 or (other_filers and len(filers[same]) < 2):
            continue
        # Equal rows within one filing are separate lots, so the filing with most of them counts.
        lots = sorted(by_filing.values(), key=len, reverse=True)
        extra = [trade for rows in lots[1:] for trade in rows]
        count += len(extra)
        found.append((dollars(extra), " = ".join(by_filing)))
    return _case(title, "extra trades", found, count)


def _bad_trades(
    trades: list[store.Trade], dollars: Callable[[Iterable[store.Trade]], Dollars]
) -> Iterator[Case]:
    def long_before(trade: store.Trade) -> bool:
        if not trade.date or trade.date < FIRST_POSSIBLE:
            return False
        gap = date.fromisoformat(trade.filed) - date.fromisoformat(trade.date)
        return gap.days > LATE_DAYS

    tests: tuple[tuple[str, Callable[[store.Trade], bool]], ...] = (
        ("Trade date missing or unreadable", lambda t: not t.date),
        ("Trade dated after its filing", lambda t: t.misdated),
        (f"Trade dated before {FIRST_POSSIBLE}", lambda t: (t.date or "9999") < FIRST_POSSIBLE),
        ("Trade dated more than two years before its filing (may be a late report)", long_before),
        ("Share count missing or unreadable", lambda t: t.shares is None),
        ("Zero shares", lambda t: t.shares == 0),
        ("Negative shares", lambda t: (t.shares or 0) < 0),
        ("Transaction code missing", lambda t: not t.code),
        ("Transaction code the SEC doesn't define", lambda t: bool(t.code) and t.code not in CODES),
    )
    for title, test in tests:
        found = [
            (
                dollars([t]),
                f"{t.accession}: dated {t.date or '?'}, filed {t.filed}, code {t.code or '?'}, "
                f"{'?' if t.shares is None else f'{t.shares:,.15g}'} shares",
            )
            for t in trades
            if test(t)
        ]
        yield _case(title, "trades", found)


def _bad_filings(
    filings: list[Filing], dollars: Callable[[Iterable[store.Trade]], Dollars]
) -> Iterator[Case]:
    tests: tuple[tuple[str, Callable[[Filing], bool]], ...] = (
        ("Period of report missing or after the filing", lambda f: (f.period or "9999") > f.filed),
        ("Owner is also the issuer", lambda f: f.issuer in f.owners),
    )
    for title, test in tests:
        found = [
            (dollars(f.trades), f"{f.accession}: Form {f.form}, filed {f.filed}")
            for f in filings
            if test(f)
        ]
        yield _case(title, "filings", found)

    companies: dict[int, list[Filing]] = defaultdict(list)
    for filing in filings:
        companies[filing.issuer].append(filing)

    def odd(ticker: str | None) -> bool:
        symbols = ticker_symbols(ticker)
        return bool(ticker) and not (symbols and all(map(_SYMBOL.fullmatch, symbols)))

    ticker_tests: tuple[tuple[str, Callable[[str | None], bool]], ...] = (
        ("Company without a ticker", lambda ticker: not ticker),
        ("Ticker that doesn't look like a US symbol", odd),
    )
    for title, wrong in ticker_tests:
        found = []
        for cik, group in companies.items():
            if wrong(group[0].ticker):
                latest = max(group, key=lambda f: (f.filed, f.accession))
                typed = f", ticker {group[0].ticker!r}" if group[0].ticker else ""
                total = dollars(trade for filing in group for trade in filing.trades)
                found.append((total, f"{latest.accession}: company CIK {cik}{typed}"))
        yield _case(title, "companies", found)


def _case(
    title: str, unit: str, found: list[tuple[Dollars, str]], count: int | None = None
) -> Case:
    total: Dollars = defaultdict(float)
    for amounts, _ in found:
        for key, amount in amounts.items():
            total[key] += amount
    found.sort(key=lambda item: (-sum(item[0].values()), item[1]))
    examples = tuple(dict.fromkeys(text for _, text in found))
    return Case(title, len(found) if count is None else count, unit, total, examples)
