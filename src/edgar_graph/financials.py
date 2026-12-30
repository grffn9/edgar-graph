"""Annual revenue, net income and shares outstanding, from the SEC's bulk XBRL file.

`companyfacts.zip` holds a `CIK##########.json` per filer, laid out as facts > taxonomy > tag >
units > unit > a list of facts. Each fact is one number as one filing gave it, so a year shows
up once in its own annual report and again as a comparison in later ones.

The rules here:

- Annual only. A fact counts if an annual report gave it and it spans about a year. Quarters are
  left out because a 10-Q mixes three-month and year-to-date figures. A fact's own `fy` and `fp`
  aren't used: they describe the filing it came from, not the period the number is for.
- The latest filing that gives a figure wins, and the last different number an earlier filing
  gave under the same tag is kept beside it.
- Companies tag the same figure differently, so each figure has an ordered list of tags. Within
  a filing the first one present is used. Tags are never added together.
"""

import re
import sqlite3
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from edgar_graph import store
from edgar_graph.load import DatasetError
from edgar_graph.submissions import read_submissions

YEARS = 5  # shown per figure; the database keeps them all
ANNUAL_FORMS = frozenset(
    form + suffix for form in ("10-K", "10-KT", "20-F", "40-F") for suffix in ("", "/A")
)
ANNUAL_DAYS = range(350, 381)  # 52- and 53-week years are 364 and 371 days


@dataclass(frozen=True)
class Figure:
    key: str
    label: str
    tags: tuple[str, ...]  # best first
    shares: bool = False  # a count on one date; the others are amounts over a year


FIGURES = (
    Figure(
        "revenue",
        "Revenue",
        (
            "us-gaap:Revenues",
            "us-gaap:RevenuesNetOfInterestExpense",
            "us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax",
            "us-gaap:RevenueFromContractWithCustomerIncludingAssessedTax",
            "us-gaap:SalesRevenueNet",  # until 2018
            "ifrs-full:Revenue",
        ),
    ),
    Figure(
        "net_income",
        "Net income",
        (
            "us-gaap:NetIncomeLoss",
            "us-gaap:ProfitLoss",  # includes the share of minority owners
            "ifrs-full:ProfitLossAttributableToOwnersOfParent",
            "ifrs-full:ProfitLoss",
        ),
    ),
    Figure(
        "shares_outstanding",
        "Shares outstanding",
        (
            "dei:EntityCommonStockSharesOutstanding",  # the cover page
            "us-gaap:CommonStockSharesOutstanding",
            "ifrs-full:NumberOfSharesOutstanding",
        ),
        shares=True,
    ),
)
# A bank's contract revenue is only its fees. Without a total there is no revenue figure to show.
_LENDER_TAGS = (
    "us-gaap:InterestAndDividendIncomeOperating",
    "us-gaap:InterestIncomeExpenseAfterProvisionForLoanLoss",
)
_CONTRACT = "us-gaap:RevenueFromContractWithCustomer"
_CURRENCY = re.compile(r"[A-Z]{3}")
_ACCESSION = re.compile(r"\d{10}-\d{2}-\d{6}", re.ASCII)


@dataclass(frozen=True)
class LoadResult:
    companies: int  # with at least one figure
    figures: int
    without: int  # in the file, but with none of these figures
    missing: int  # in the graph, but not in the file
    unreadable: int


@dataclass(frozen=True)
class Fact:
    """One number as one filing gave it."""

    tag: str
    unit: str
    start: str | None  # None for a count on one date
    end: str
    value: int | float
    accession: str
    form: str
    filed: str


@dataclass(frozen=True)
class Reported:
    """A figure for one period, with the last different number from before, if there was one."""

    figure: Figure
    latest: Fact
    earlier: Fact | None


def load_financials(conn: sqlite3.Connection, path: Path) -> LoadResult:
    """Replace every company's figures from the zip. Either all of it lands, or none of it does."""
    wanted = {row[0] for row in conn.execute("SELECT cik FROM entity WHERE kind = 'company'")}
    seen = companies = figures = unreadable = 0
    any_facts = False
    with conn:
        conn.execute("DELETE FROM financial")
        for member in read_submissions(path, wanted):
            seen += 1
            data = member.data
            if data is None or (data.get("facts") and not _is_about(data, member.cik)):
                unreadable += 1
                continue
            facts = data.get("facts")
            if not isinstance(facts, dict):
                continue  # many filers have an entry without facts
            any_facts = True
            found = pick(facts)
            companies += bool(found)
            figures += len(found)
            conn.executemany(
                f"INSERT INTO financial VALUES ({', '.join('?' * 14)})",
                [_row(member.cik, reported) for reported in found],
            )
        if wanted and not any_facts:
            raise DatasetError(f"{path.name} has no facts for the companies in the graph")
    return LoadResult(
        companies=companies,
        figures=figures,
        without=seen - companies - unreadable,
        missing=len(wanted) - seen,
        unreadable=unreadable,
    )


def pick(facts: dict[str, Any]) -> list[Reported]:
    """The figures to keep from one company's `facts`, latest period first."""
    lenders = {fact.accession for tag in _LENDER_TAGS for fact in _facts(facts, tag, shares=False)}
    found = []
    for figure in FIGURES:
        by_filing: dict[str, list[Fact]] = defaultdict(list)
        for tag in figure.tags:
            for fact in _facts(facts, tag, figure.shares):
                if not (tag.startswith(_CONTRACT) and fact.accession in lenders):
                    by_filing[fact.accession].append(fact)
        every = [fact for filing in by_filing.values() for fact in filing]
        chosen: dict[tuple[str, str], Fact] = {}
        candidates = (fact for filing in by_filing.values() for fact in _best(filing, figure))
        for fact in sorted(candidates, key=_age):
            chosen[fact.unit, fact.end] = fact
        for (unit, end), latest in sorted(chosen.items(), key=lambda item: item[0][1])[::-1]:
            before = [
                fact
                for fact in every
                if (fact.tag, fact.unit, fact.end) == (latest.tag, unit, end)
                and fact.value != latest.value
                and _age(fact) < _age(latest)
            ]
            found.append(Reported(figure, latest, max(before, key=_age, default=None)))
    return found


def of(conn: sqlite3.Connection, cik: int, years: int = YEARS) -> list[Reported]:
    """A company's figures in FIGURES order, the latest `years` of each, latest first."""
    found = []
    for figure in FIGURES:
        shown: dict[str, int] = defaultdict(int)
        for row in conn.execute(
            "SELECT * FROM financial WHERE cik = ? AND figure = ? ORDER BY period_end DESC, unit",
            (cik, figure.key),
        ):
            shown[row["unit"]] += 1
            if shown[row["unit"]] > years:
                continue
            tag, unit, start, end = (
                row[column] for column in ("tag", "unit", "period_start", "period_end")
            )
            latest = Fact(
                tag, unit, start, end, row["value"], row["accession"], row["form"], row["filed"]
            )
            earlier = None
            if row["earlier_accession"]:
                earlier = Fact(
                    tag,
                    unit,
                    start,
                    end,
                    row["earlier_value"],
                    row["earlier_accession"],
                    row["earlier_form"],
                    row["earlier_filed"],
                )
            found.append(Reported(figure, latest, earlier))
    return found


def stats(conn: sqlite3.Connection) -> dict[str, Any]:
    """What's loaded, or an empty dict when no figure is."""
    figures, companies, first, last = conn.execute(
        "SELECT COUNT(*), COUNT(DISTINCT cik), MIN(filed), MAX(filed) FROM financial"
    ).fetchone()
    if not figures:
        return {}
    return {
        "figures": figures,
        "companies": companies,
        "first_filed": first,
        "last_filed": last,
    }


def page_json(conn: sqlite3.Connection, cik: int) -> dict[str, Any]:
    """What a company's page needs, or nothing if no figures are loaded for it."""

    def source(fact: Fact) -> dict[str, Any]:
        return {
            "value": fact.value,
            "form": fact.form,
            "filed": fact.filed,
            "acc": fact.accession,
            "url": store.filing_url(cik, fact.accession),
        }

    rows = [
        {
            "label": reported.figure.label,
            "start": reported.latest.start,
            "end": reported.latest.end,
            "unit": reported.latest.unit,
            "tag": reported.latest.tag,
            **source(reported.latest),
            "earlier": source(reported.earlier) if reported.earlier else None,
        }
        for reported in of(conn, cik)
    ]
    return {"financials": rows} if rows else {}


def describe(conn: sqlite3.Connection, cik: int) -> Iterator[str]:
    """Lines for the command line."""
    rows = of(conn, cik)
    if rows:
        yield "\nAnnual figures (as filed)"
    for reported in rows:
        fact = reported.latest
        period = f"{fact.start} to {fact.end}" if fact.start else fact.end
        yield (
            f"  {reported.figure.label:<18}  {period:<24}  {amount(fact):>26}  "
            f"{fact.accession}  {fact.tag}"
        )
        if old := reported.earlier:
            yield f"    An earlier filing gave {amount(old)}: {old.accession}, filed {old.filed}"


def amount(fact: Fact) -> str:
    return f"{fact.value:,} {fact.unit}"


def _row(cik: int, reported: Reported) -> tuple[Any, ...]:
    new, old = reported.latest, reported.earlier
    return (
        cik,
        reported.figure.key,
        new.unit,
        new.start,
        new.end,
        new.value,
        new.tag,
        new.accession,
        new.form,
        new.filed,
        *((old.value, old.accession, old.form, old.filed) if old else (None,) * 4),
    )


def _best(filing: Iterable[Fact], figure: Figure) -> Iterator[Fact]:
    """One filing's own answer per period: its first listed tag.

    A filing that gives two different numbers for one tag and period gives no answer.
    """
    groups: dict[tuple[str, ...], list[Fact]] = defaultdict(list)
    for fact in filing:
        groups[() if figure.shares else (fact.unit, fact.end)].append(fact)
    for group in groups.values():
        first = min((fact.tag for fact in group), key=figure.tags.index)
        facts = [fact for fact in group if fact.tag == first]
        end = max(fact.end for fact in facts)  # a share count from last year isn't news
        facts = [fact for fact in facts if fact.end == end]
        if len({fact.value for fact in facts}) == 1:
            yield facts[0]


def _age(fact: Fact) -> tuple[str, str]:
    return fact.filed, fact.accession


def _facts(facts: dict[str, Any], name: str, shares: bool) -> Iterator[Fact]:
    """The usable annual facts under one tag. Anything malformed is skipped."""
    taxonomy, _, tag = name.partition(":")
    units = _dict(_dict(_dict(facts.get(taxonomy)).get(tag)).get("units"))
    for unit, rows in units.items():
        if unit != "shares" if shares else not _CURRENCY.fullmatch(unit):
            continue
        for row in rows if isinstance(rows, list) else ():
            if not isinstance(row, dict) or row.get("form") not in ANNUAL_FORMS:
                continue
            start, end, filed = (_date(row.get(key)) for key in ("start", "end", "filed"))
            value, accession = row.get("val"), row.get("accn")
            if not end or not filed or end > filed:
                continue
            if shares != (start is None) or (start and (end - start).days + 1 not in ANNUAL_DAYS):
                continue
            if not isinstance(value, int | float) or isinstance(value, bool):
                continue
            if not abs(value) < 10**18:  # NaN too
                continue
            if not isinstance(accession, str) or not _ACCESSION.fullmatch(accession):
                continue
            yield Fact(
                name,
                unit,
                start.isoformat() if start else None,
                end.isoformat(),
                value,
                accession,
                row["form"],
                filed.isoformat(),
            )


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _date(value: Any) -> date | None:
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def _is_about(data: dict[str, Any], cik: int) -> bool:
    """The file's name says whose it is; its own `cik` field has to agree."""
    try:
        return int(data["cik"]) == cik
    except (KeyError, TypeError, ValueError):
        return False
