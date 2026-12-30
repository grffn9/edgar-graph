# Daily top-up and amended trades

The first part of phase 2. It adds insider filings newer than the last quarterly data set and matches amended trades to the rows they restate, from import to the site.

## Import

`edgar-graph update` starts the day after the newest loaded quarter and skips days it already has.

1. Read the quarter folder's `index.json` and take only the days it lists. Weekends and holidays have no index, and asking for one can return 403, which looks like a refusal.
2. Read each day's `master.YYYYMMDD.idx` and keep Forms 3, 4, 5 and their amendments. The index repeats a filing for its issuer and each owner, so rows are merged by accession.
3. Fetch each filing not already stored, one request each, and parse its `ownershipDocument` XML with the standard library.
4. Store the same rows `load.py` makes, labelled with the quarter of the index day.

Form 144 notices in the same index go to their own tables, see [form-144.md](form-144.md).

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

`amendments.py` runs after a load, in two steps.

**Find the filing.** An amendment names the date its original was filed: `DATE_OF_ORIG_SUB` in the data sets, `dateOfOriginalSubmission` in the XML, stored as `filing.original_filed`. The original is the filing with that date, the same company and form, and a shared owner CIK. The period isn't compared, because amendments correct it too. The named date can also be an earlier amendment's. Amendments of one original form a chain, and each is compared with every earlier version. The table `amended` records a filing's latest amendment.

**Pair the rows, one to one.** Both must be in the same table and have the same security title, ignoring case and punctuation.

| The amendment's row | What happens |
|---|---|
| Repeats date, code, shares, price and ownership | Matched |
| Changes one of those, or shares and price together, and starts from the same share balance | Matched |
| Changes them and is the only row not repeated in a full restatement | Matched |
| Its balance runs on from the original's rows, or into them | An added trade, not matched |
| Fits several rows, or has too few balances to tell | Not matched |

`superseded` records each matched row with the latest amendment that restates it. Both rows stay visible. The earlier one is greyed and marked "possibly restated" with a link to the amendment, and is left out of the largest-trade lists and the price check. An unmatched row of an amended filing is marked "filing amended" and still counts, because showing two rows is safer than hiding a separate trade.

Less certain cases:

- **Two filings on the named day.** Their rows are pooled, and a row counts only if it fits just one of them. Neither filing is noted as amended, since it isn't clear which was.
- **No filing on the named day.** Nothing is marked, except that amendments naming the same missing original are compared with each other.
- **No date.** The amendment is compared with every earlier filing on the same form, and only shares or price may differ. `edgar-graph stats` counts these.

Known limits:

- A correction to the shares that leaves the balance unchanged is missed, unless the amendment repeats every other row.
- Some filers may give the final balance on every row. A missed trade of the same size as the original could then look like a correction.
- Option tranches with the same date, code, shares and price can't be told apart, because strike prices aren't stored.

**Existing databases.** The next command adds the column and matches again. The dates themselves come from the filings, so run `edgar-graph ingest` again for each loaded quarter; a zip still in the data folder isn't downloaded again. Until then the rule for amendments without a date applies.

**On a past date.** `show --as-of` matches again using only the filings made by that date. A page on the site drops a mark if the latest amendment came later, because its file names only that one.

**Filing counts** still count both versions, in search order and on links. Each is a real filing, and the count is shown as filings and not as trades.

**Not measured.** The rule was written from the cases described in issue 13 and tested on invented filings only. The number of marks on a real quarter and their error rate are unknown.

## Not in this part

- **Schedules 13D/13G.** 13G identity seems to need the filing header, because the two published samples checked have no owner CIK in the XML. Confirm that on real filings before fixing a schema. Keep these holders out of `link`: they aren't insiders, and index funds would connect almost every company.
- **Form 13F.** Its holdings have a CUSIP and no issuer CIK, and no official crosswalk was found, so it can't meet the CIK-only rule yet.

## Not verified

No live request was made, because no contact User-Agent was configured. The index and submission layouts come from SEC documentation and secondary sources. Before relying on this, run one day with `EDGAR_USER_AGENT` set and compare a few filings with sec.gov.
