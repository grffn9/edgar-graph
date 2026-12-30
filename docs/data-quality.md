# Repeated and malformed filings

`edgar-graph quality` counts each kind of case below in the loaded graph and lists a few accession numbers for each (`--examples 10` for more). It opens the database read-only and makes no requests.

**Not measured yet.** The command has only been run on invented filings. To measure a full quarter, in a database of its own:

```bash
uv run edgar-graph --db data/quality.db ingest 2026q3
uv run edgar-graph --db data/quality.db quality --examples 10
```

## Reading the numbers

- Each case gives its share of all purchase dollars (code P) and sale dollars (code S), outside derivatives, as filed. The figure in brackets leaves out unusual prices, so one mistyped price can't swamp it. Trades with too few other filers to compare are included in both.
- For repeats, only the extra copies count: a filing sent twice is one extra filing, with its dollars once. For malformed rows, all their dollars count.
- Cases can overlap, so don't add them up.
- Amendments are in the totals and the malformed cases. They are left out of the repeats, because an amendment is meant to repeat the filing it corrects.
- Rows that the loader leaves out never reach the graph, so they aren't counted: filings with no readable filing date or company CIK, and owners with no CIK.

## The cases

| Case | How it is found | What the site does today |
|---|---|---|
| Filing sent more than once | Same company, same filers, and every trade the same | Largest-trade lists show it once. Entity pages list both and count both |
| Filing without trades sent more than once | Same form, company, filers and period. Holdings aren't loaded, so they can't be compared | Both count in the number of filings |
| Trade repeated by the same filers | One trade the same in two filings that differ otherwise | As for a filing sent twice |
| Joint filers split across filings | Every trade the same, different filers, and at least one trade that is a purchase, sale, conversion or "other" (codes P, S, C, J) | Largest-trade lists show one trade with every filer. The company's page lists each filing |
| Fund and manager reporting the same shares | Same company, date, code, shares and price from different filers, codes P, S, C and J only | As for split joint filers |
| Trade date missing or unreadable | | Shown as a dash, last in the list |
| Trade dated after its filing | | Listed by filing date, with a note |
| Trade dated before 1934 | Before insiders had to report trades | Shown as filed, near the end of the list |
| Trade dated more than two years before its filing | Can be a real late report or a mistyped year | Shown as filed |
| Share count missing, zero or negative | | Shown as filed. Left out of the largest-trade lists |
| Transaction code missing or unknown | Unknown means not in `codes.py` | "Not reported". Left out of the largest-trade lists |
| Period of report missing or after the filing | | Not shown on the site |
| Owner is also the issuer | The company's CIK is among the filing's owners | No link from the company to itself. Its trades are listed on its page once. Search counts the filing twice for it |
| Company without a ticker | After "NONE" and "N/A" are cleaned away | No ticker shown |
| Odd ticker | Not one to five letters with an optional class, such as BRK.B. Foreign symbols count as odd | Shown as cleaned |

Two people can really make identical trades on one day, and grants to a whole board nearly always match, which is why grants, vesting and tax withholding are left out of the comparisons between different filers. Open the examples on sec.gov before trusting a count.

Each case has an invented filing in `tests/test_quality.py`.
