# Corrections

How to report an error in EDGAR Graph's data, what can be fixed here, and a public log of what was.

## Report an error

Use "Report an error" at the bottom of any page of the site, or [open a data error report](https://github.com/grffn9/edgar-graph/issues/new?template=data-error.yml). You need a free GitHub account. Reports are public, so leave out private details such as home addresses, phone numbers, email addresses and dates of birth.

## What can be fixed here

Anything this project does to a filing:

- **Reading it:** a date, share count, price, role or transaction code that differs from the filing on sec.gov.
- **Matching it:** a filing or trade that is missing, listed twice or on the wrong page, an amendment tied to the wrong trade, or a wrong link between two companies.
- **Names:** a readable name generated wrongly from the filed one, or a person shown as a fund (or the reverse).
- **Grouping:** Form D notices of different fundraises shown as one offering, or one fundraise shown as several.

## What needs an amended SEC filing

What the filing itself says. This site shows facts as filed, so if a filing has the wrong price, date or role, only the person or company that filed it can correct it, by filing an amendment (Form 3/A, 4/A, 5/A or D/A) with the SEC. The amendment appears here once the day or quarter that includes it is loaded.

Related cases:

- People and companies are identified by their SEC ID (CIK). Someone who files under two CIKs has two pages, and they are not merged by name.
- The data comes from the SEC's bulk data sets and, for newer filings, from the filings themselves. If a data set differs from the filing on sec.gov, report it here anyway; the cause may be on the SEC's side.
- A company's industry, listed tickers and former names are the SEC's own record of it. The company corrects them with the SEC, and the change appears here once a newer copy of that record is loaded.
- Facts marked "From outside the SEC" are Wikidata's or GLEIF's. Anyone can fix a Wikidata item on its own page, and a GLEIF record can be challenged with GLEIF. A CIK matched to the wrong item can be reported here too.

## Log

One row for each correction to published data, newest first. Rows are not removed; if a correction was itself wrong, a new row says so.

| Column | What it holds |
|---|---|
| Date | When the corrected site was published (YYYY-MM-DD) |
| Affected | The page, by name and CIK, or how many pages when a fix changed many |
| Was | What the site showed |
| Now | What it shows after the fix |
| Cause | Reading, matching, name or grouping |
| Links | The report, the fix and the SEC filing |

No corrections yet.

| Date | Affected | Was | Now | Cause | Links |
|---|---|---|---|---|---|
