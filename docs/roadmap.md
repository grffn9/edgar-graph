# Roadmap

The goal: link SEC filings into a knowledge graph of people, companies and funds, where every fact cites its source, and publish it as a free, easy-to-explore public site.

## What EDGAR can tell us

| Source | What it reveals | Format | Phase |
|---|---|---|---|
| Forms 3/4/5 | Every director, officer and 10% owner, and each trade, grant, gift and option exercise (10b5-1 plan flag since 2023) | Quarterly data sets since 2006, about 10 MB each | 1 (done) |
| Daily index + filing XML | Same-day insider filings between quarterly releases | Index files, XML | 2 (done, not yet run live) |
| Schedules 13D/13G | Who owns 5%+, and activists' stated plans | XML since Dec 2024, text before | 2 |
| Form 13F | Holdings of every manager with $100M+ | Data sets keyed by CUSIP (a licensed ID: don't republish in bulk) | 2 |
| Form 144 | Insiders' notices of planned sales | XML since 2023 | 2 (done, not yet run live) |
| Form D | Private fundraises and the people behind them | Quarterly data sets since 2008; related persons have no CIK | 3 (done) |
| 8-K items | Officer departures and appointments (5.02), auditor changes (4.01), restatements (4.02), deals (2.01), bankruptcy (1.03) | Item codes in metadata (done); names and details need text parsing | 3 |
| 10-K Exhibit 21 | Subsidiaries (corporate family trees) | HTML/text parsing | 3 |
| Submissions bulk file | Former names, tickers, industry | Nightly zip of JSON, over 1 GB | 4 (done) |
| XBRL APIs | Financials (three annual figures done), auditor (done), CEO pay vs performance ([source not confirmed](auditor-and-pay-data.md)) | Nightly bulk zips; monthly and quarterly data sets for text facts such as the auditor | 4 |
| Wikidata, GLEIF (outside the SEC) | Links to other datasets, legal entity IDs, parent companies | Query result, daily zip of XML | 4 (done) |

Public figures: EDGAR covers anyone who is a corporate insider, large holder or fund manager. Members of Congress' own trades are not in EDGAR; they're in House and Senate STOCK Act reports. Wikidata records SEC CIKs (property P5531) next to other IDs, which makes it the natural bridge between datasets.

## Graph model

- Nodes: company, person, organization (funds, trusts, holding companies) and filing. Form D offerings, Form 144 notices, 8-K events, annual figures, auditors and facts from outside the SEC hang off their companies. Later: security.
- Edges: insider-of (role, title, first and last filing), reported transaction, issuer-of (Form D offering) and audited-by (a company and a PCAOB firm ID, never a name; its own table, not on the maps). Form D related persons have no CIK, so they are text on the offering, not nodes or edges between people. Later: owns-5%, holds (13F), subsidiary-of. Later, derived: board interlock (two companies share a director). Today's maps connect companies through any shared insider.
- Rules: the CIK is identity and people are never merged by name. Every reported role and transaction keeps its filing's accession number and date, so it links to sec.gov. The rolled-up insider-of edge keeps only its first and last filing dates.

## Phases

1. **Insiders (done).** Whole market from the quarterly data sets, SQLite graph, CLI, static site with entity pages, connections maps, largest trades and the directors on the most boards.
2. **Fresher and fuller ownership (started).** Done: a daily top-up from the EDGAR daily index and amended trades matched to the filings they correct, see [daily-top-up.md](daily-top-up.md), and Form 144 notices, see [form-144.md](form-144.md). None of it has been run against live sec.gov yet. Next: Schedules 13D/13G; Form 13F with an open identifier mapping (FIGI) instead of republished CUSIPs.
3. **Events and structure.** Form D raises and related persons (done); 8-K items next to insider activity (done, item codes only; reading names out of the filing text is a separate, later step); Exhibit 21 subsidiaries.
4. **Context.** Former names, listed tickers and industries from the submissions bulk file (done); annual revenue, net income and shares outstanding from the XBRL bulk file (done); auditors by PCAOB firm ID (done); pay-versus-performance data (waiting on one look at a real file, see [auditor-and-pay-data.md](auditor-and-pay-data.md)); legal entity IDs and parent companies from Wikidata and GLEIF (done, matched by CIK only).
5. **Public launch.** Hosting (GitHub Pages or a bucket, undecided; entity files are sharded to fit host file limits), publishing the open-data downloads (`edgar-graph downloads` builds the SQLite and CSV files), per-entity RSS (done, for a limited number of entities), an as-of-date view (done, on entity pages and in `show`), Datasette for journalists (`edgar-graph datasette` prepares it with example queries; where to run it is undecided), a corrections process (done: public error form and log), and a data license (the code is MIT). Optional: link House and Senate STOCK Act reports through Wikidata.

## Guardrails

- Facts as filed, in neutral words; no "suspicious" labels.
- No street addresses of individuals stored or published.
- Identity only by CIK; display names are a heuristic shown next to the filed name.
- Prices checked against other insiders' prices before a trade can headline a list.
- SEC fair access: a declared User-Agent, at most 10 requests per second, cached downloads, bulk files for volume.
- Not investment advice. Filing text is untrusted input and is rendered as text only.
