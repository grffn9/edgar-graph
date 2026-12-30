# Daily top-up and amended trades

The first slice of phase 2. It adds insider filings newer than the last quarterly data set and matches amended trades to the rows they restate, from import to the site.

## Import

`edgar-graph update` starts the day after the newest loaded quarter and skips days it already has.

1. Read the quarter folder's `index.json` and take only the days it lists. Weekends and holidays have no index, and asking for one can return 403, which looks like a refusal.
2. Read each day's `master.YYYYMMDD.idx` and keep Forms 3, 4, 5 and their amendments. The index repeats a filing for its issuer and each owner, so rows are merged by accession.
3. Fetch each filing not already stored, one request each, and parse its `ownershipDocument` XML with the standard library.
4. Store the same rows `load.py` makes, labelled with the quarter of the index day.

Loading that quarter's data set later deletes the daily rows and uses the SEC's own tables. The 2026q3 set averages 596 filings a day and peaks at 2,212, so a normal day should take about 3 to 5 minutes at the existing request spacing. That is an estimate, not a live measurement.

| Case | What happens |
|---|---|
| Malformed XML, no issuer CIK, no owner CIK, XML entities | Skipped, counted, and recorded in `skipped` with a reason |
| The run is killed between days | Loaded days are kept. The next command of any kind rebuilds links and amendment matches first |
| sec.gov stops answering partway | Fetched filings are kept, the day isn't marked done, and the next run fetches the rest |
| Missing or unreadable numbers and dates | Stored as empty, never as 0 |
| More than 2 decimals | Rounded to 2, as the data sets do, so both routes give equal prices |
| Street addresses | Submissions are parsed in memory and never written to disk; address elements are never read |

Links and amendment matches are rebuilt over the whole graph, so a run does it once: after its last day, or when sec.gov or Ctrl+C stops it. Each day's transaction also sets `PRAGMA user_version` to 0, which means "out of date"; the rebuild sets it back. Every command checks it when it opens the graph and rebuilds if needed, so none reads new filings with old links. If you query the file with another SQLite tool during an update or after a kill, check that `PRAGMA user_version` isn't 0.

## Amended trades

After a load, `superseded` records each trade that a later amendment restates. The amendment must cover the same company and share an owner CIK, and the row must have the same date, code and table, with the same shares or the same price. If the amendment repeats one row exactly, only that row is marked. Otherwise the amended row must have only one candidate in the earlier filing; with several, none is marked. A price of 0 never counts as a match, since grants usually have one.

Both rows stay visible. The earlier one is greyed and marked "possibly restated" with a link to the amendment. It is left out of the largest-trade lists and the price check.

An amendment that changes the date or code, or both the shares and the price, isn't matched, so both rows show unmarked. Showing two rows is safer than hiding a separate trade.

## Not in this slice

- **Schedules 13D/13G.** 13G identity seems to need the filing header, because the two published samples checked have no owner CIK in the XML. Confirm that on real filings before fixing a schema. Keep these holders out of `link`: they aren't insiders, and index funds would connect almost every company.
- **Form 144.** Fits this importer, since seller and issuer both have CIKs. It needs its own table, because a notice is a planned sale and not a trade.
- **Form 13F.** Its holdings have a CUSIP and no issuer CIK, and no official crosswalk was found, so it can't meet the CIK-only rule yet.

## Not verified

No live request was made, because no contact User-Agent was configured. The index and submission layouts come from SEC documentation and secondary sources. Before relying on this, run one day with `EDGAR_USER_AGENT` set and compare a few filings with sec.gov.
