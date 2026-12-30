# edgar-graph

[![CI](https://github.com/grffn9/edgar-graph/actions/workflows/ci.yml/badge.svg)](https://github.com/grffn9/edgar-graph/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue.svg)

Turns SEC insider filings (Forms 3, 4 and 5) into a knowledge graph of who is an insider at which US public company, what they reported buying, selling, being granted or giving away, and which companies are tied together through shared insiders. It builds one SQLite file from the SEC's bulk data and exports a static website anyone can browse, with every transaction shown linked to its filing on sec.gov.

## What's in the graph

Nodes are companies, people and organizations (funds, trusts, holding companies), each keyed by its SEC CIK. Edges are insider roles (director, officer, 10% owner, other, with title and first and last filing date) and reported transactions. Connections between companies are derived from those edges: two companies are connected when they share an insider of any kind, so a fund that owns 10% of both counts as well as a shared director.

One quarter of data (2026q3, a single download of about 10 MB) gives:

| | Count |
|---|---:|
| Filings | 38,152 |
| Insider reports | 41,346 |
| Transactions | 79,090 |
| Companies | 4,716 |
| People | 22,122 |
| Funds and other organizations | 1,598 |
| Insider links (person or fund to company) | 26,133 |

Exported as a site, that quarter is about 9,400 files and 123 MB.

An example of what you can see. Apple's page lists its insiders and their roles, the companies it is connected to through them (NIKE through Timothy D Cook, Emerson Electric through Jennifer Newstead), and each transaction with its accession number:

```console
$ uv run edgar-graph show AAPL
Apple Inc. (AAPL)
company, SEC CIK 320193, https://www.sec.gov/edgar/browse/?CIK=320193

Insiders (6)
  Jennifer Newstead                   Officer                   SVP, GC and Government Af...  2026-08-13 to 2026-09-29
  John Ternus                         Director, Officer         CEO                           2026-09-01 to 2026-09-29
  ...
  Timothy D Cook                      Director, Officer         Executive Chair               2026-09-29 to 2026-09-29

Connected companies (shared insiders) (2)
  NIKE, Inc. (NKE)                          via Timothy D Cook
  EMERSON ELECTRIC CO (EMR)                 via Jennifer Newstead

Transactions (10 most recent of 23)
  2026-09-27  Timothy D Cook                  A Grant or award   +65,969   0001140361-26-038021  derivative: Restricted Stock Unit
  ...
```

The site adds search, a page for every company, person and fund (a connections map, roles, up to 300 of the latest transactions, each with its sec.gov link, and any proposed sales, private offerings, company events, annual figures, auditors, company details and outside facts you've loaded), a home page with the largest purchases and sales and the directors on the most boards, and an About page that explains the method and every transaction code.

Version 1 covers Forms 3, 4 and 5, loaded from the SEC's quarterly [insider transactions data sets](https://www.sec.gov/data-research/sec-markets-data/insider-transactions-data-sets), which go back to 2006q1. `update` adds newer filings day by day from the EDGAR daily index, along with Form 144 notices of proposed sales. Optional commands add private fundraises from the SEC's [Form D data sets](https://www.sec.gov/data-research/sec-markets-data/form-d-data-sets), each company's industry, listed tickers and former names from its bulk submissions file, events companies reported on Form 8-K from that same file, annual revenue, net income and shares outstanding from its XBRL company facts file, the audit firm of each annual report from the [Financial Statement and Notes data sets](https://www.sec.gov/data-research/financial-statement-notes-data-sets), and links to [Wikidata](https://www.wikidata.org/) and parent companies from [GLEIF](https://www.gleif.org/), which are labeled as coming from outside the SEC. [docs/roadmap.md](docs/roadmap.md) covers what comes next: ownership filings (13D/13G, 13F) and links to public officials.

## Install

Needs [uv](https://docs.astral.sh/uv/), which installs the Python version pinned in `.python-version` (3.15) if you don't have it. The code supports 3.12 and newer; CI tests the pinned version. There are no runtime dependencies outside the standard library.

```bash
git clone https://github.com/grffn9/edgar-graph.git
cd edgar-graph
uv sync
```

The SEC asks every automated client to identify itself with a name and contact email. Copy `.env.example` to `.env` and fill it in (`.env` is gitignored), or set the variable in your shell:

```bash
export EDGAR_USER_AGENT="Jane Doe jane@example.com"   # PowerShell: $env:EDGAR_USER_AGENT = "Jane Doe jane@example.com"
```

## Use

Load a quarter (or several, such as `2026q2 2026q3`):

```console
$ uv run edgar-graph ingest 2026q3
Downloading 2026q3 from sec.gov ...
Loaded 2026q3: 38,152 filings, 41,346 insider reports, 79,090 transactions
Graph: 4,716 companies, 22,122 people, 1,598 funds and other organizations, 26,133 insider links (data/edgar-graph.db)
```

Add filings newer than the last quarterly data set, from the EDGAR daily index (one request per filing, so a day takes a few minutes):

```bash
uv run edgar-graph update                      # from the day after what's loaded, up to today
uv run edgar-graph update --since 2026-10-01   # or from a day you choose
```

The same command loads Form 144 notices of proposed sales, shown apart from transactions on entity pages and in `show` ([docs/form-144.md](docs/form-144.md)).

This has been tested on invented filings only, not yet against live sec.gov. [docs/daily-top-up.md](docs/daily-top-up.md) covers how it works and what it skips.

Optionally add private fundraises (Form D, from 2008q1). They're an addition to the insider filings, so load at least one `ingest` quarter too:

```bash
uv run edgar-graph ingest-formd 2026q3
```

Each issuer of a Form D becomes a company or fund in the graph, which adds a page per issuer to an exported site.

Optionally add each company's industry, listed tickers and former names, from the SEC's nightly bulk file of company submissions:

```bash
uv run edgar-graph companies            # downloads submissions.zip (over 1 GB) to data/raw/ once
uv run edgar-graph companies --refresh  # downloads tonight's copy instead of reusing that one
```

It covers the companies in the graph at that moment, so run it after `ingest`, `update` and `ingest-formd`, and again after loading more filings.

Optionally add events that companies reported on Form 8-K, from that same file:

```bash
uv run edgar-graph events            # reuses data/raw/submissions.zip, or downloads it
```

This reads the item numbers in each 8-K's metadata, not its text, and keeps five of them: bankruptcy or receivership (1.03), completed acquisitions and disposals (2.01), changes of auditor (4.01), earlier financial statements that should no longer be relied on (4.02), and changes in directors, officers or officer pay (5.02). A company's page then lists them by date among its transactions. Like `companies`, it covers the companies in the graph at that moment, and running it again replaces what was loaded.

Optionally add each company's annual revenue, net income and shares outstanding, from the SEC's nightly bulk file of XBRL facts:

```bash
uv run edgar-graph financials            # downloads companyfacts.zip (over 1 GB) to data/raw/ once
uv run edgar-graph financials --refresh  # downloads tonight's copy instead of reusing that one
```

Like `companies`, it covers the companies in the graph at that moment, and running it again replaces what was loaded.

Optionally add who audited each annual report, from the SEC's Financial Statement and Notes data sets:

```bash
uv run edgar-graph auditors 2026_11 2025q3   # recent months have a file each, older ones a file per quarter
```

Each file is about 40 to 600 MB and covers the annual reports filed in that period, so most calendar-year companies are in the files for February and March. Filings give the auditor's ID from 2022 on. It covers the companies in the graph at that moment, and loading a file again replaces what came from it.

Optionally add facts from outside the SEC, matched by CIK only and labeled with their source:

```bash
uv run edgar-graph wikidata   # Wikidata items, and legal entity IDs (LEIs) of companies and funds
uv run edgar-graph gleif      # direct and ultimate parents of those LEIs
```

Run them in that order after loading filings, and both again after loading more. Each downloads one file to `data/raw/` and reuses it until you pass `--refresh`; `--file` loads one you already have. The requests name only this tool and never send `EDGAR_USER_AGENT`. Wikimedia asks automated clients for a contact and may refuse a request without one, so add `--contact` with a web address or email you're happy to share if that happens.

Look up a company, person or fund by ticker, CIK or name:

```bash
uv run edgar-graph show AAPL        # roles, connected companies and recent transactions
uv run edgar-graph show AAPL --as-of 2026-09-15   # only what had been filed by that date
uv run edgar-graph search "cook"    # find by any part of a name (former names too) or ticker
uv run edgar-graph stats            # what's loaded
```

Count repeated and malformed filings in what's loaded, with example accession numbers and the share of purchase and sale dollars each kind touches. It only reads the graph; [docs/data-quality.md](docs/data-quality.md) explains each case:

```bash
uv run edgar-graph quality
```

Build the public site and preview it:

```console
$ uv run edgar-graph export public
$ uv run edgar-graph serve public
Serving public at http://127.0.0.1:8000/  (Ctrl+C to stop)
```

### What was public on a date

Each entity page has a date box, and the date goes in the address (`#/e/320193?asof=2026-09-15`), so the view can be linked. It goes by filing date, not trade or event date: a trade made on the 10th and filed on the 14th is missing on the 12th, and so is an amendment filed later. The browser filters the entity data the site already has, so this adds no files to an export. What that means:

- Transactions, insiders, company events, auditors and Form 144 and Form D notices filed later are left out, and counts cover only what is left. The map draws direct connections only, because the export has no dates for the second step.
- A trade is marked as amended, or a Form 144 notice as replaced, only if the latest amendment of it had been filed by then. The export has only the latest one, so with several amendments a mark that an earlier one had already earned is missing too. The earlier amendment's own rows are still listed.
- An entity page holds its latest 300 transactions by trade date, 100 event filings by event date and 100 Form 144 notices by filing date. When older ones are missing the page says so, and it doesn't claim there were none.
- An annual figure goes by the latest report that gives it, the only one kept. A figure given again in a later report is therefore left out, even if an earlier report had made it public by then, and the page says so.
- Facts without a filing date are marked "current": company details, facts from outside the SEC, and the role and title of an insider who also filed later. Names and tickers are always the latest.
- A fundraise amended later shows its earlier notices without amounts, because the export has only the latest notice's facts.
- The home page always shows the latest.

`show --as-of` works from the database instead, so its roles, titles, counts, second-step connections, amendment marks, events and Form 144 and Form D facts are exactly those of the date. Annual figures have the same limit as on the pages. Names, tickers, company details and facts from outside the SEC are still the current ones. Neither can show insider filings from before the first loaded quarter, and after a daily top-up some days in between may be missing.

### Open-data downloads

Add open-data downloads to the site (optional):

```bash
uv run edgar-graph downloads public
```

This writes `public/downloads/`: a dated SQLite file, a CSV of each table, and a README that describes every column, the loaded quarters and days, and the known limits. The site's About page links them once they exist. Run it again after loading more data; earlier days' files stay until you delete them.

Only the tables and columns in the `PUBLISHED` list in `downloads.py` are written: `entity`, `filing`, `role`, `txn` and `link`, plus `superseded` and `amended` (the trades and filings that a later amendment appears to restate or amend) when there are any, `form144_notice` and `form144_line` once Form 144 notices are loaded, `formd_filing` and `formd_issuer` once Form D data is loaded, `company_detail`, `company_listing` and `former_name` once company details are, `company_event` once events are, `financial` once annual figures are, `auditor` once auditors are, and `wikidata_item` and `gleif_parent` once those sources are. To publish another table, describe it as a `Table` and add it to that list. Free text typed by filers (remarks, officer titles, security names, auditors' names, the account names on Form 144 notices) and the people named on Form D notices are left out. One exception: someone known only from Form 144 has no other name, so `entity` holds the one typed on the notice.

### Datasette

[Datasette](https://datasette.io) is a free program that lets people filter the tables and run queries in the browser. To try it on your computer:

```bash
uv run edgar-graph downloads public
uv run edgar-graph datasette public
uvx datasette -i data/datasette/edgar-graph.db -m data/datasette/metadata.json --setting sql_time_limit_ms 5000
```

Then open http://127.0.0.1:8001/. The setting gives a query 5 seconds instead of 1, which a graph of several years can need. The `datasette` command writes only those two files. The database is a copy of the latest file in `public/downloads/`, so remarks, officer titles, security names, Form 144 account names and the people named on Form D notices were never in it, and it refuses a file that holds anything off the `PUBLISHED` list. `metadata.json` describes every table and column and holds these example queries:

| Query | Question |
|---|---|
| `find` | Which company, person or fund has this name or ticker? |
| `company_insiders` | Who are a company's insiders? |
| `company_transactions` | What did a company's insiders report? |
| `several_boards` | Who is a director of more than one company? |
| `shared_directors` | Which companies share a director with this one? |
| `several_buyers` | Where did several insiders buy in the same month? |
| `sold_half_or_more` | Who sold half or more of a holding? |
| `private_offerings` | Which private offerings were reported? (once Form D data is loaded) |

None of them ranks trades by dollar value, because prices in the downloads aren't checked. To add a query, add a `Query` to the list in `datasette.py`. Run both commands again after loading more data, and restart Datasette.

Datasette runs on a server, unlike the static site, and no public copy is hosted yet.

## Publish

`public/` is plain static files, so any static host works: GitHub Pages, Netlify or a storage bucket. Nothing publishes it automatically yet.

Entity pages are combined into at most 10,000 files, however many quarters you load: the page for CIK 320193 is in `data/e/193.json`, the remainder of the CIK divided by 10,000. That leaves room for feeds and downloads under a 20,000-file limit such as [Cloudflare Pages' free plan](https://developers.cloudflare.com/pages/platform/limits/). More quarters make the files larger instead. On invented data of a realistic size:

| | Files | Total | Median page download, compressed |
|---|---:|---:|---:|
| 1 quarter (28,000 entities) | 9,370 | 123 MB | 2.6 KB |
| 4 quarters (62,000 entities) | 9,990 | 414 MB | 6.1 KB |

Total size is the next limit to watch: [GitHub Pages](https://docs.github.com/en/pages/getting-started-with-github-pages/github-pages-limits) allows 1 GB, and open-data downloads count toward it too. Cloudflare Pages also allows at most 25 MiB a file, which the SQLite download can pass once a few quarters are loaded.

### RSS feeds

Feeds are off by default. They need the site's public address, because a feed's links must be complete:

```bash
uv run edgar-graph export public --site-url https://example.org/insiders/ --feeds 200
```

A feed covers insider filings (Forms 3, 4 and 5), however they were loaded, not Form 144 or Form D notices. Each feed is one more file (`feeds/<CIK>.xml`), so only a limited number of companies, people and funds get one: those with the most filings in the last 90 days of the loaded data, 500 unless `--feeds` says otherwise. A page with a feed links to it. A feed lists the entity's 30 latest filings, each linked to sec.gov, with amendments labeled and trades marked when a later amendment appears to restate them. An item's ID is the filing's accession number, so exporting again doesn't bring back old filings as new. An entity that drops out of the busiest group loses its feed at the next export, so keep the limit steady or raise it once people subscribe.

## How it works

| Module | Job |
|---|---|
| `sec.py` | Checks the User-Agent, spaces requests (under 7 a second; the SEC allows 10), finds and downloads a quarter's zip |
| `load.py` | Reads the zip's tab-separated tables into SQLite in one transaction; reloading a quarter replaces it |
| `daily.py` | Reads the EDGAR daily index and each new filing's XML into the same tables; the quarter's data set replaces these rows later |
| `form144.py` | Reads Form 144 notices of proposed sales from the same daily index into their own tables |
| `amendments.py` | Finds the filing each amendment corrects and pairs their trades |
| `formd.py` | Downloads, loads and queries the Form D data sets, in their own `formd_*` tables |
| `submissions.py` | Streams the SEC's bulk `submissions.zip` and `companyfacts.zip`, one company file at a time, without holding the file list in memory |
| `companies.py` | Picks former names, listed tickers and industry out of `submissions.zip` for companies in the graph, and searches former names |
| `events.py` | Picks a few Form 8-K item numbers out of the same file as dated company events |
| `financials.py` | Picks annual revenue, net income and shares outstanding out of the SEC's bulk `companyfacts.zip` for companies in the graph |
| `auditors.py` | Streams auditors' PCAOB firm IDs out of the Financial Statement and Notes data sets, as "audited by" edges in their own table |
| `outside.py` | Downloads and loads Wikidata items, legal entity IDs and GLEIF parents, in their own tables |
| `store.py` | Schema and graph queries: links, transactions, two-hop neighborhoods, directors on several boards, largest trades, price check |
| `quality.py` | Counts repeated and malformed filings, with examples, on a read-only connection |
| `names.py` | Readable names ("COOK TIMOTHY D" becomes "Timothy D Cook"), person or organization guess, ticker cleanup |
| `export.py` | Writes the site: the app files plus JSON files that each hold a few entities' pages |
| `rss.py` | Writes the optional RSS feeds of recent insider filings |
| `downloads.py` | Writes the dated SQLite and CSV files from an explicit list of tables and columns |
| `datasette.py` | Copies the published SQLite file for Datasette, with table descriptions and example queries |
| `site/` | `index.html`, `app.js`, `style.css`, with no frameworks and no CDNs |

The graph: entities (company, person, organization) keyed by the SEC's CIK, filings, per-filing roles (director, officer, 10% owner, other), transactions, and a `link` table that rolls roles up per insider and company with first and last filing dates. Form 144 and Form D notices, company details, company events, annual figures, auditors and facts from outside the SEC sit in their own tables and add no links. `data/edgar-graph.db` is ordinary SQLite, so any SQLite tool can query it.

## Accuracy and privacy

- Facts are shown as filed, in neutral words. Transaction codes are explained, the 10b5-1 plan flag is shown, and amendments are labeled. An amendment is matched to its original by company, filer, form and the original filing date it names. When it repeats a trade or lists it with a correction, the entity page keeps both rows and marks the original "possibly restated". When it is unclear which row was corrected, or whether a trade was only added, the original is marked "filing amended" and still counts. The largest-trade lists use the amended figures only.
- Identity is the SEC's CIK only; people are never merged by name. Readable names are a heuristic, and each entity's own page also shows the filed name.
- Prices are typed by hand, so the largest-trade lists only include trades priced within 3× of the median price reported by at least three other filers at the same company. Each member of a joint filing counts as a filer, so this catches typing errors but isn't independent confirmation. Trades outside that range are marked "unusual price". Trades at one company with the same date, shares and price are listed once, with every filer. That is usually one block reported several times, but two separate identical trades would merge too.
- Form 144 notices are listed as proposed sales, apart from transactions. A notice is not a sale, so they are never matched to Form 4 trades, added to them or used to call anyone an insider. See [docs/form-144.md](docs/form-144.md).
- Industry, listed tickers and former names are the SEC's own record of a company. Only companies' entries are read, never those of people or funds. A former name that differs from the current one only in case or punctuation is stored but not shown. `show` accepts an old name only if one company alone has used it; `search` lists them all.
- A trade dated after its own filing is listed by its filing date, so that a year typed as 2206 doesn't stay at the top. The date is still shown as filed, with a note to check the filing.
- A company event is an item number from an 8-K's metadata, dated by the event date the filer gave (or the filing date if there is none). An item can cover several things: 5.02 includes departures, appointments and pay arrangements, and the number doesn't say which. Events and transactions are listed together by date only, and nothing presents one as the cause of the other. Amendments (8-K/A) are labeled and listed as well as the original. 8-Ks from before 23 August 2004 used other item numbers and are left out. The reader follows the documented layout of the submissions file and has been tested on invented files, not yet on the real one.
- Annual figures come only from annual reports (10-K, 10-KT, 20-F, 40-F and their amendments) and cover about a year, because a 10-Q mixes three-month and year-to-date numbers. Each keeps its period, unit, XBRL tag and filing. The latest filing that gives a figure is shown, with a note when an earlier filing gave a different number under the same tag. Different numbers aren't called errors: a sold business or a new accounting rule changes past years too.
- Companies tag the same figure differently, so `financials.py` has an ordered list of tags for each. The first one a filing uses is taken, and tags are never added up. So revenue isn't measured the same way everywhere, and net income includes minority owners' share at companies that tag only that. Banks that report no total get no revenue figure rather than their fee income alone. Share counts aren't adjusted for later splits, and companies that report each share class separately often have none.
- The annual figures reader follows public descriptions of the file's layout. It has been tested on invented files, not yet on the real download.
- An auditor is the firm ID that the Public Company Accounting Oversight Board (PCAOB) gave it, as tagged in a 10-K, 10-KT, 20-F, 40-F or amendment. Firms are never matched by name. The name shown is the one filed beside the ID, and is missing when a report gives several IDs together. A report without an ID adds nothing, and in a filing for several companies only the main filer gets the auditor.
- CEO pay versus performance isn't loaded: no SEC page says which bulk file holds it. [docs/auditor-and-pay-data.md](docs/auditor-and-pay-data.md) has the sources for this and for auditors, and the check that would settle it. The auditor reader has been tested on invented files in the documented layout, not yet on a real download.
- Form D notices name executives, directors and promoters, but the data sets give no CIK for them. They are shown as text on the offering, never as people in the graph and never matched to anyone by name, and they are left out of the downloads.
- Notices of the same fundraise are shown as one offering with the latest notice's facts and links to the earlier ones. Notices are grouped when an amendment names the notice it amends (and they share an issuer), or when one issuer filed identical facts twice. An amendment that names no earlier notice is listed on its own.
- The Form D reader follows the SEC's published [field reference](https://www.sec.gov/files/Form_D.pdf). It has been tested on invented files in that layout, not yet on a real download.
- Facts from outside the SEC sit in their own section, with links to their source, and add nothing to the graph's links:
  - Wikidata items are matched by the SEC CIK they list (property P5531), never by name. A CIK that several items share is left out, and so is one that is a person in only one of the two sources. For people, only the item ID is stored.
  - No open SEC or GLEIF file was found that ties a CIK to a legal entity ID, so the LEI is the one on the same Wikidata item (P1278). Volunteers edit Wikidata, so an LEI is kept only if its statement cites a source, its check digits are valid, and the CIK, item and LEI pair up one to one.
  - A GLEIF parent is one that includes the company in its consolidated accounts. Only active relationships with a current registration are used. A company without a parent here may still have one: parents without an LEI and lapsed records aren't covered.
  - The readers follow the published layouts (SPARQL JSON results and GLEIF's RR-CDF 2.1). They have been tested on invented files, and neither the query nor the downloads have been run against the live services yet.
- The filings' street address columns are never stored in the graph or published. The same goes for the addresses and phone numbers in the company file and on Form D and Form 144 notices. The downloaded zips in `data/raw/` still have them, filings fetched by `update` are never written to disk, and free-text remarks are kept in the database as filed but not exported to the site or the downloads.
- Nothing here is investment advice.

## Report an error

Every page of the site has a "Report an error" link, which opens a public [GitHub form](https://github.com/grffn9/edgar-graph/issues/new?template=data-error.yml). [CORRECTIONS.md](CORRECTIONS.md) explains what can be fixed here and what needs an amended SEC filing, and logs every correction.

## Develop

```bash
uv run pytest
uv run ruff check .
uv run ruff format .
uv run mypy
```

The tests use a small hand-written data set in the SEC's real file layout (`tests/conftest.py`) and never touch the network.

CI runs the tests, ruff and mypy on every pull request and every push to `main`.

## License

The code is [MIT](LICENSE). A license for the data hasn't been chosen yet.

Two optional sources have their own terms. [Wikidata](https://www.wikidata.org/wiki/Wikidata:Licensing)'s structured data and [GLEIF](https://www.gleif.org/en/meta/lei-data-terms-of-use)'s LEI data are both published under [CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/), which asks for no attribution. Wikidata still [asks to be credited](https://www.wikidata.org/wiki/Wikidata:Data_access), and GLEIF asks users not to suggest that it supports their service, so the site and the downloads name both and say neither endorses them. No logos are used.
