# Where the auditor and CEO pay data are

Checked on 30 December 2026 against public documentation only. No SEC data file or filing was opened.

| | Auditor | CEO pay versus performance |
|---|---|---|
| Filings | Annual reports: 10-K, 20-F and 40-F [1] | Proxy and information statements (Schedules 14A and 14C, such as DEF 14A), not the 10-K [6][7] |
| Tags | `dei:AuditorName`, `dei:AuditorLocation`, `dei:AuditorFirmId` [1] | `ecd:PeoTotalCompAmt`, `ecd:PeoActuallyPaidCompAmt`, `ecd:NonPeoNeoAvgTotalCompAmt`, `ecd:NonPeoNeoAvgCompActuallyPaidAmt`, and others for shareholder return and measures [8] |
| From | Periods ending after 15 December 2021, so filings from 2022 [1] | Fiscal years ending on or after 16 December 2022, so proxies from 2023 [6] |
| Who is missing | Reports for earlier periods | Foreign private issuers, registered investment companies and emerging growth companies. Smaller reporting companies tag it only from their third filing with the disclosure [6] |
| Kind of fact | Text, the firm ID included [2] | Numbers, one per fiscal year. With more than one CEO, `ecd:IndividualAxis` can tell them apart [8] |
| Bulk file | Financial Statement and Notes data sets, table TXT [4] | **Not confirmed** |
| Built | Yes: `edgar-graph auditors` | No |

## Auditor

- `AuditorFirmId` is "the auditor's Firm ID as assigned by the US PCAOB", digits with no leading zero [3]. The schema makes it a token, which is text [2]. The PCAOB calls its firm ID a unique identifier of five digits, padded with zeros [5]. So a firm can be identified without its name.
- The three facts must appear together in an annual report's own XBRL [3]. The guide mentions no dimensions for them.
- The company facts file groups facts by unit of measure, which text doesn't have [9]. It isn't documented as holding text, so it isn't used here.
- The Financial Statement and Notes data sets cover XBRL exhibits "to all forms other than 485BPOS, 497, SDR, SDR/A, SDR-A and SDR/W". Their TXT table is described as the plain text of each non-numeric fact, and its columns are documented: `adsh`, `tag`, `version`, `dimh`, `coreg`, `context`, `value` and others. SUB gives each submission's `cik`, `form`, `period` and `filed` [4].
- The reference doesn't name cover-page (`dei`) facts one way or the other. If a real TXT table turned out not to have them, `auditors` would stop with an error and store nothing.
- A file is published each month. After a year, months are joined into quarters [10].

## Pay versus performance

What the rows would hold is clear. Which bulk file has them isn't:

- **Company facts and the other XBRL APIs.** The SEC says they cover "forms 10-Q, 10-K, 8-K, 20-F, 40-F, 6-K, and their variants" and names `us-gaap`, `ifrs-full`, `dei` and `srt` as examples of taxonomies [9]. Neither proxies nor `ecd` are mentioned. One outside project reports no `ecd` facts there for 37 of 60 banks whose proxies should have them [11].
- **Financial Statement and Notes data sets.** Proxies aren't among the excluded forms, but the same reference describes the contents as data "from the financial statements", and the SEC's page speaks of "corporate financial reports" [4][10]. A pay table is neither, and nothing mentions proxies or `ecd`.

Building on either would be a guess, and a reader that found only some companies would look complete when it wasn't. So nothing is loaded.

**What would settle it:** one real file with April proxies, such as `2026_04_notes.zip` (170 MB). In an empty folder:

```bash
unzip -p 2026_04_notes.zip sub.tsv | grep -c 'DEF 14A'
unzip -p 2026_04_notes.zip num.tsv | grep -c 'PeoTotalCompAmt'
unzip -p 2026_04_notes.zip txt.tsv | grep -c 'AuditorFirmId'
```

- Thousands on the first two lines: the pay figures can be read from NUM, with the year from `ddate`, the filing from `adsh` and the CEO from `dimh`, joined to DIM.
- None: the figures would have to come from each proxy's own XBRL, one download per company and year.
- The third line checks the auditor reader against a real file.

## Sources

1. SEC, [announcement of 7 January 2022](https://www.sec.gov/structureddata/announcement/010722-taxonomy-compatibility)
2. SEC, [`dei` 2021Q4 schema](https://xbrl.sec.gov/dei/2021q4/dei-2021q4.xsd): `nonemptySequenceNumberItemType`, a restriction of `tokenItemType`
3. SEC staff, [EDGAR XBRL Guide](https://www.sec.gov/files/edgar/filer-information/specifications/xbrl-guide.pdf), section 3.1.16. It gives 31 December 2020 as the start, which differs from source 1. The later date is used here.
4. SEC, [The Financial Statement and Notes Data](https://www.sec.gov/files/aqfsn_1.pdf), sections 2, 3 and 5
5. PCAOB, [Form AP instructions](https://pcaobus.org/about/rules-rulemaking/rules/form-ap-instructions), general instruction 7
6. SEC, [fact sheet on pay versus performance](https://www.sec.gov/files/34-95607-fact-sheet.pdf)
7. SEC, [final rule, document 2022-18771](https://www.federalregister.gov/documents/2022/09/08/2022-18771/pay-versus-performance)
8. SEC, [`ecd` taxonomy guide, 2026](https://xbrl.sec.gov/ecd/2026/ecd-taxonomy-guide-2026-03-16.pdf), section 5.1
9. SEC, [EDGAR APIs](https://www.sec.gov/search-filings/edgar-application-programming-interfaces)
10. SEC, [Financial Statement and Notes data sets](https://www.sec.gov/data-research/financial-statement-notes-data-sets)
11. Outside the SEC and unchecked: [bank-valuation-dashboard, pull request 346](https://github.com/chriskskinvestors/bank-valuation-dashboard/pull/346)
