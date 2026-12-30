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

Exported as a site, that quarter is 28,443 files (123.4 MB).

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

The site adds search, a page for every company, person and fund (a connections map, roles, up to 300 of the latest transactions, each with its sec.gov link, and any private offerings and company details you've loaded), a home page with the largest purchases and sales and the directors on the most boards, and an About page that explains the method and every transaction code.

Version 1 covers Forms 3, 4 and 5, loaded from the SEC's quarterly [insider transactions data sets](https://www.sec.gov/data-research/sec-markets-data/insider-transactions-data-sets), which go back to 2006q1. Two optional commands add private fundraises from the SEC's [Form D data sets](https://www.sec.gov/data-research/sec-markets-data/form-d-data-sets) and each company's industry, listed tickers and former names from its bulk submissions file. [docs/roadmap.md](docs/roadmap.md) covers what comes next: ownership filings (13D/13G, 13F), corporate events (8-K) and links to public officials.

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

It covers the companies in the graph at that moment, so run it after `ingest` and `ingest-formd`, and again after loading more quarters.

Look up a company, person or fund by ticker, CIK or name:

```bash
uv run edgar-graph show AAPL        # roles, connected companies and recent transactions
uv run edgar-graph search "cook"    # find by any part of a name (former names too) or ticker
uv run edgar-graph stats            # what's loaded
```

Build the public site and preview it:

```console
$ uv run edgar-graph export public
Wrote 28,443 files (123.4 MB) to public
$ uv run edgar-graph serve public
Serving public at http://127.0.0.1:8000/  (Ctrl+C to stop)
```

Add open-data downloads to the site (optional):

```bash
uv run edgar-graph downloads public
```

This writes `public/downloads/`: a dated SQLite file, a CSV of each table, and a README that describes every column, the loaded period and the known limits. The site's About page links them once they exist. Run it again after loading more data; earlier days' files stay until you delete them.

Only the tables and columns in the `PUBLISHED` list in `downloads.py` are written: `entity`, `filing`, `role`, `txn` and `link`, plus `formd_filing` and `formd_issuer` once Form D data is loaded, and `company_detail`, `company_listing` and `former_name` once company details are. To publish another table, describe it as a `Table` and add it to that list. Free text typed by filers (remarks, officer titles, security names) and the people named on Form D notices are left out.

### Datasette

[Datasette](https://datasette.io) is a free program that lets people filter the tables and run queries in the browser. To try it on your computer:

```bash
uv run edgar-graph downloads public
uv run edgar-graph datasette public
uvx datasette -i data/datasette/edgar-graph.db -m data/datasette/metadata.json --setting sql_time_limit_ms 5000
```

Then open http://127.0.0.1:8001/. The setting gives a query 5 seconds instead of 1, which a graph of several years can need. The `datasette` command writes only those two files. The database is a copy of the latest file in `public/downloads/`, so remarks, officer titles, security names and the people named on Form D notices were never in it, and it refuses a file that holds anything off the `PUBLISHED` list. `metadata.json` describes every table and column and holds these example queries:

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

`public/` is plain static files, so any static host works: GitHub Pages, Netlify or a storage bucket. One quarter is about 28,000 files and 120 MB. Some free hosts cap the number of files (Cloudflare Pages allows 20,000), so check before loading many quarters.

### RSS feeds

Feeds are off by default. They need the site's public address, because a feed's links must be complete:

```bash
uv run edgar-graph export public --site-url https://example.org/insiders/ --feeds 200
```

A feed covers insider filings (Forms 3, 4 and 5), not Form D notices. Each feed is one more file (`feeds/<CIK>.xml`), so only a limited number of companies, people and funds get one: those with the most filings in the last 90 days of the loaded data, 500 unless `--feeds` says otherwise. A page with a feed links to it. A feed lists the entity's 30 latest filings, each linked to sec.gov, with amendments labeled. An item's ID is the filing's accession number, so exporting again doesn't bring back old filings as new. An entity that drops out of the busiest group loses its feed at the next export, so keep the limit steady or raise it once people subscribe.

## How it works

| Module | Job |
|---|---|
| `sec.py` | Checks the User-Agent, spaces requests (under 7 a second; the SEC allows 10), finds and downloads a quarter's zip |
| `load.py` | Reads the zip's tab-separated tables into SQLite in one transaction; reloading a quarter replaces it |
| `formd.py` | Downloads, loads and queries the Form D data sets, in their own `formd_*` tables |
| `submissions.py` | Streams the SEC's bulk `submissions.zip`, one company file at a time, without holding the file list in memory |
| `companies.py` | Picks former names, listed tickers and industry out of it for companies in the graph, and searches former names |
| `store.py` | Schema and graph queries: links, transactions, two-hop neighborhoods, directors on several boards, largest trades, price check |
| `names.py` | Readable names ("COOK TIMOTHY D" becomes "Timothy D Cook"), person or organization guess, ticker cleanup |
| `export.py` | Writes the site: the app files plus one JSON file per entity |
| `rss.py` | Writes the optional RSS feeds of recent insider filings |
| `downloads.py` | Writes the dated SQLite and CSV files from an explicit list of tables and columns |
| `datasette.py` | Copies the published SQLite file for Datasette, with table descriptions and example queries |
| `site/` | `index.html`, `app.js`, `style.css`, with no frameworks and no CDNs |

The graph: entities (company, person, organization) keyed by the SEC's CIK, filings, per-filing roles (director, officer, 10% owner, other), transactions, and a `link` table that rolls roles up per insider and company with first and last filing dates. Form D notices and company details sit in their own tables and add no links. `data/edgar-graph.db` is ordinary SQLite, so any SQLite tool can query it.

## Accuracy and privacy

- Facts are shown as filed, in neutral words. Transaction codes are explained, the 10b5-1 plan flag is shown, and amendments are labeled. An entity page lists an amended trade next to the original; the largest-trade lists use the amended figures only.
- Identity is the SEC's CIK only; people are never merged by name. Readable names are a heuristic, and each entity's own page also shows the filed name.
- Prices are typed by hand, so the largest-trade lists only include trades priced within 3× of the median price reported by at least three other filers at the same company. Each member of a joint filing counts as a filer, so this catches typing errors but isn't independent confirmation. Trades outside that range are marked "unusual price". Trades at one company with the same date, shares and price are listed once, with every filer. That is usually one block reported several times, but two separate identical trades would merge too.
- Industry, listed tickers and former names are the SEC's own record of a company. Only companies' entries are read, never those of people or funds. A former name that differs from the current one only in case or punctuation is stored but not shown. `show` accepts an old name only if one company alone has used it; `search` lists them all.
- Form D notices name executives, directors and promoters, but the data sets give no CIK for them. They are shown as text on the offering, never as people in the graph and never matched to anyone by name, and they are left out of the downloads.
- Notices of the same fundraise are shown as one offering with the latest notice's facts and links to the earlier ones. Notices are grouped when an amendment names the notice it amends (and they share an issuer), or when one issuer filed identical facts twice. An amendment that names no earlier notice is listed on its own.
- The Form D reader follows the SEC's published [field reference](https://www.sec.gov/files/Form_D.pdf). It has been tested on invented files in that layout, not yet on a real download.
- The filings' street address columns are never stored in the graph or published. The same goes for the addresses and phone numbers in the company file and on Form D notices. The downloaded zips in `data/raw/` still have them, and free-text remarks are kept in the database as filed but not exported to the site or the downloads.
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
